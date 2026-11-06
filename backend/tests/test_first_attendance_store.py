"""Actual SQLite storage tests with isolated metadata and minimal FK target tables.

Loads production model/store code; the application Base is replaced to avoid
initializing the full server. No HTTP/permission or PostgreSQL claims.
"""
import importlib.util
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import patch

from sqlalchemy import Column, Integer, Table, create_engine, event, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Session

from backend.services import first_attendance_case as W


class StorageBase(DeclarativeBase):
    pass


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ROOT = Path(__file__).resolve().parents[1]
fake_database = types.ModuleType("backend.database")
fake_database.Base = StorageBase
with patch.dict("sys.modules", {"backend.database": fake_database}):
    M = load_module("_first_attendance_model_test", ROOT / "models/first_attendance_case.py")
with patch.dict("sys.modules", {"backend.models.first_attendance_case": M}):
    S = load_module("_first_attendance_store_test", ROOT / "services/first_attendance_store.py")
for name in ("employees", "employee_contracts", "legal_entities"):
    Table(name, StorageBase.metadata, Column("id", Integer, primary_key=True))
NOW = datetime(2026, 11, 6, 10, tzinfo=timezone(timedelta(hours=1)))


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.engine = create_engine("sqlite:///" + self.temp.name + "/cases.db")
        @event.listens_for(self.engine, "connect")
        def foreign_keys(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")
        StorageBase.metadata.create_all(self.engine)
        with self.engine.begin() as connection:
            for name in ("employees", "employee_contracts", "legal_entities"):
                connection.execute(text(f"INSERT INTO {name} (id) VALUES (1)"))
        self.db = Session(self.engine)

    def tearDown(self):
        self.db.close()
        self.engine.dispose()
        self.temp.cleanup()

    def opened(self):
        return W.open_case(employee_id=1, contract_id=1, employer_id=1, scheduled_at=NOW,
                           recorded_at=NOW, location="WH-אב", verification_basis="Manual entrance check",
                           instruction_reference="SHIFT-1", source="hr_report", actor="HR-1")

    def created(self):
        case = self.opened()
        case_id = S.create_case(self.db, case)
        self.db.commit()
        return case_id, case

    def moved(self, case, target="hr_review", **kwargs):
        return W.transition(case, expected_version=case.version, actor="HR-2", recorded_at=NOW,
                            target=target, reason="Verified facts", **kwargs)

    def test_roundtrip_and_schema_rerun_preserve_data(self):
        case_id, original = self.created()
        StorageBase.metadata.create_all(self.engine)
        self.assertEqual(S.load_case(self.db, case_id), original)
        self.assertEqual(S.revisions(self.db, case_id), (original,))

    def test_duplicate_same_employee_contract_is_rejected_without_extra_revision(self):
        case_id, case = self.created()
        with self.assertRaises(S.DuplicateCase):
            S.create_case(self.db, replace(case, scheduled_at=case.scheduled_at + timedelta(hours=1)))
        self.assertEqual(len(S.revisions(self.db, case_id)), 1)
        self.assertEqual(S.load_case(self.db, case_id), case)

    def test_create_rollback_does_not_commit_savepoint(self):
        case_id = S.create_case(self.db, self.opened())
        self.db.rollback()
        with self.assertRaises(W.CaseError):
            S.load_case(self.db, case_id)

    def test_update_rollback_restores_snapshot_and_history(self):
        case_id, original = self.created()
        S.save_case(self.db, case_id, self.moved(original), expected_version=1)
        self.db.rollback()
        self.assertEqual(S.load_case(self.db, case_id), original)
        self.assertEqual(S.revisions(self.db, case_id), (original,))

    def test_reopen_keeps_all_historical_resolutions(self):
        case_id, original = self.created()
        review = self.moved(original)
        closed = self.moved(review, "resolved", outcome="absence_recorded")
        reopened = W.reopen(closed, expected_version=3, actor="HR-2", recorded_at=NOW, reason="Late proof")
        for before, after in ((original, review), (review, closed), (closed, reopened)):
            S.save_case(self.db, case_id, after, expected_version=before.version)
        self.db.commit()
        self.assertEqual(S.revisions(self.db, case_id), (original, review, closed, reopened))
        self.assertEqual(S.revisions(self.db, case_id)[2].outcome, "absence_recorded")
        self.assertEqual(S.load_case(self.db, case_id), reopened)

    def test_stale_second_session_cannot_overwrite(self):
        case_id, original = self.created()
        with Session(self.engine) as other:
            stale = S.load_case(other, case_id)
            S.save_case(self.db, case_id, self.moved(original), expected_version=1)
            self.db.commit()
            with self.assertRaises(W.VersionConflict):
                S.save_case(other, case_id, self.moved(stale, "contacting"), expected_version=1)
        self.assertEqual(S.load_case(self.db, case_id).state, "hr_review")

    def test_database_compare_and_swap_rejects_race_after_read(self):
        case_id, original = self.created()
        # Another committed revision now exists. Simulate an earlier stale read
        # so only the conditional SQL UPDATE can prevent overwriting it.
        S.save_case(self.db, case_id, self.moved(original), expected_version=1)
        self.db.commit()
        with patch.object(S, "load_case", return_value=original):
            with self.assertRaises(W.VersionConflict):
                S.save_case(self.db, case_id, self.moved(original, "contacting"), expected_version=1)
        self.assertEqual(S.load_case(self.db, case_id).state, "hr_review")
        self.assertEqual(len(S.revisions(self.db, case_id)), 2)

    def test_revision_insert_failure_rolls_back_current_update(self):
        case_id, original = self.created()
        def fail_insert(_mapper, connection, _target):
            # This hook fires after the conditional UPDATE, before revision INSERT.
            self.assertEqual(connection.scalar(select(M.FirstAttendanceCase.version).where(
                M.FirstAttendanceCase.id == case_id)), 2)
            raise RuntimeError("fixture revision insert failure")
        event.listen(M.FirstAttendanceRevision, "before_insert", fail_insert)
        try:
            with self.assertRaises(RuntimeError):
                S.save_case(self.db, case_id, self.moved(original), expected_version=1)
        finally:
            event.remove(M.FirstAttendanceRevision, "before_insert", fail_insert)
        self.assertEqual(S.load_case(self.db, case_id), original)
        self.assertEqual(len(S.revisions(self.db, case_id)), 1)

    def test_identity_and_history_tampering_rejected(self):
        case_id, original = self.created()
        updated = self.moved(original)
        for invalid in (replace(updated, employer_id=2), replace(updated, location="OTHER"),
                        replace(updated, events=(replace(original.events[0], note="changed"), updated.events[-1]))):
            with self.assertRaises(W.CaseError):
                S.save_case(self.db, case_id, invalid, expected_version=1)
        self.assertEqual(S.load_case(self.db, case_id), original)

    def test_foreign_keys_restrict_missing_and_deleted_targets(self):
        with self.assertRaises(IntegrityError):
            S.create_case(self.db, replace(self.opened(), contract_id=99))
        self.db.rollback()
        self.created()
        with self.assertRaises(IntegrityError):
            self.db.execute(text("DELETE FROM employee_contracts WHERE id=1"))
        self.db.rollback()


if __name__ == "__main__":
    unittest.main()
