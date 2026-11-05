"""T-09a storage only. Does not claim T-10 workflow acceptance.

Exercises SQLite creation and the real startup schema reconciliation on an old
clock_events table. PostgreSQL coverage here is DDL compilation, not execution.
"""
import unittest
from datetime import date, datetime
from unittest.mock import patch

from sqlalchemy import create_engine, event, inspect, select, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateTable

import backend.models  # noqa: F401
from backend import database as D
from backend.models.clock import ClockCorrection, ClockEvent
from backend.models.employee import Employee


class ClockCorrectionSchemaTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")

        @event.listens_for(self.engine, "connect")
        def foreign_keys(conn, _):
            conn.execute("PRAGMA foreign_keys=ON")

        D.Base.metadata.create_all(self.engine)
        with Session(self.engine) as db:
            emp = Employee(emp_no="T09a", name="Original worker", status="active")
            db.add(emp)
            db.flush()
            self.employee_id = emp.id
            punch = ClockEvent(employee_id=emp.id, emp_name=emp.name,
                               work_date=date(2026, 11, 3), clock_type="in", clock_time="06:00:00")
            db.add(punch)
            db.commit()
            self.event_id = punch.id

    def tearDown(self):
        self.engine.dispose()

    def values(self, **changes):
        return dict(employee_id=self.employee_id, kind="add", clock_type="out",
                    work_date=date(2026, 11, 3), clock_time="14:30", warehouse_code="W1",
                    reason="Forgot to clock out", source="worker", requested_by="worker-1", **changes)

    def reconcile(self):
        # Same schema order as init_db, without unrelated backfills/seed/production access.
        with patch.object(D, "engine", self.engine), patch.object(D, "_is_sqlite", True):
            D._migrate_schema()
            D.Base.metadata.create_all(self.engine)
            D._sync_columns()

    def test_old_database_upgrade_is_idempotent_and_preserves_punch(self):
        with self.engine.begin() as conn:
            conn.execute(text("DROP TABLE clock_corrections"))
            conn.execute(text("ALTER TABLE clock_events DROP COLUMN voided_at"))
            conn.execute(text("ALTER TABLE clock_events DROP COLUMN voided_by"))
            conn.execute(text("ALTER TABLE clock_events DROP COLUMN sequence_position"))
            before = dict(conn.execute(text("SELECT * FROM clock_events")).mappings().one())
        self.reconcile()
        self.reconcile()
        with self.engine.connect() as conn:
            after = dict(conn.execute(text("SELECT * FROM clock_events")).mappings().one())
            self.assertEqual({k: after[k] for k in before}, before)
            self.assertIsNone(after["voided_at"])
            self.assertIsNone(after["voided_by"])
            self.assertIsNone(after["sequence_position"])
            self.assertEqual(conn.execute(text("SELECT COUNT(*) FROM clock_corrections")).scalar(), 0)
        self.assertIn("clock_corrections", inspect(self.engine).get_table_names())
        # Legacy readers selecting the original fields remain compatible.
        with self.engine.connect() as conn:
            self.assertEqual(conn.execute(text("SELECT clock_type, clock_time FROM clock_events")).one(),
                             ("in", "06:00:00"))

    def test_existing_correction_journal_upgrade_preserves_request(self):
        with Session(self.engine) as db:
            row = ClockCorrection(**self.values())
            db.add(row)
            db.commit()
            correction_id = row.id
        with self.engine.begin() as conn:
            for name in ("day_offset", "time_fold", "prior_findings"):
                conn.execute(text(f"ALTER TABLE clock_corrections DROP COLUMN {name}"))
        self.reconcile()
        self.reconcile()
        with Session(self.engine) as db:
            row = db.get(ClockCorrection, correction_id)
            self.assertEqual((row.status, row.reason), ("pending_approval", "Forgot to clock out"))
            self.assertEqual((row.day_offset, row.time_fold, row.prior_findings), (None, None, None))

    def test_new_request_roundtrip_does_not_modify_attendance(self):
        with Session(self.engine) as db:
            db.add(ClockCorrection(**self.values()))
            db.commit()
            row = db.scalar(select(ClockCorrection))
            self.assertEqual((row.status, row.worker_status, row.event_id, row.applied_at),
                             ("pending_approval", "n/a", None, None))
            self.assertIsNotNone(row.created_at)
            original = db.get(ClockEvent, self.event_id)
            self.assertEqual((original.clock_time, original.voided_at, original.voided_by),
                             ("06:00:00", None, None))

    def test_void_journal_can_retain_original_event_and_objection(self):
        values = self.values(event_id=self.event_id, approved_by="lead", status="applied",
                             worker_status="objected", worker_objection="Incorrect time",
                             applied_at=datetime(2026, 11, 4, 9))
        values.update(kind="void", source="leader")
        with Session(self.engine) as db:
            correction = ClockCorrection(**values)
            db.add(correction)
            db.flush()
            original = db.get(ClockEvent, self.event_id)
            original.voided_at, original.voided_by = correction.applied_at, correction.id
            db.commit()
            db.expire_all()
            self.assertEqual(db.get(ClockEvent, self.event_id).clock_time, "06:00:00")
            self.assertEqual(db.get(ClockEvent, self.event_id).voided_by, correction.id)
            self.assertEqual(db.scalar(select(ClockCorrection)).worker_objection, "Incorrect time")

    def test_database_rejects_invalid_states_and_missing_event(self):
        for field, value in (("kind", "delete"), ("clock_type", "other"), ("source", "unknown"),
                             ("status", "unknown"), ("worker_status", "unknown"), ("event_id", 99999)):
            with self.subTest(field=field), Session(self.engine) as db:
                values = self.values()
                values[field] = value
                db.add(ClockCorrection(**values))
                with self.assertRaises(IntegrityError):
                    db.commit()
                db.rollback()
                self.assertIsNotNone(db.get(ClockEvent, self.event_id))

    def test_postgresql_ddl_compiles_without_circular_fk(self):
        ddl = str(CreateTable(ClockCorrection.__table__).compile(dialect=postgresql.dialect()))
        self.assertIn("REFERENCES clock_events (id)", ddl)
        self.assertIn("ck_clock_correction_status", ddl)
        self.assertFalse(ClockEvent.__table__.c.voided_by.foreign_keys)


if __name__ == "__main__":
    unittest.main()
