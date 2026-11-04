"""Clean start (PURGE_TEST_DATA): every test account and all test data go, the admin login and the reference data stay,
and the next boot seeds no demo / QA data again. The PostgreSQL path (backup schema, guarded journal tables, sequence
reset) was rehearsed on PostgreSQL 16; these tests run the same purge on SQLite."""
import json
import os
import unittest
from unittest import mock

from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base
from backend.models.clock import ClockEvent
from backend.models.employee import Employee
from backend.models.hr_management import MinimumWageRule
from backend.models.personnel import DocTemplate
from backend.models.supplier import Supplier
from backend.models.system_setting import SystemSetting
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.seed.init_data import SEED_PASSWORD_ENV, run_seed
from backend.services import clean_start as P

PASSWORDS = {name: "Rehearsal-pass-123" for name in set(SEED_PASSWORD_ENV.values()) | {"ADMIN_PASSWORD"}}


class PurgeTests(unittest.TestCase):
    def setUp(self):
        P._metadata()
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine)
        with mock.patch.dict(os.environ, PASSWORDS), self.Session() as db:
            run_seed(db)
            db.commit()

    def count(self, model):
        with self.Session() as db:
            return db.scalar(select(func.count()).select_from(model))

    def test_report_changes_nothing_and_lists_what_goes(self):
        users, employees = self.count(User), self.count(Employee)
        with self.engine.connect() as conn:
            report = P.plan(conn)
        self.assertEqual([u["username"] for u in report["kept_users"]], ["admin"])
        self.assertEqual(report["removed_users"], users - 1)
        self.assertIn("qa_admin", report["removed_user_sample"])
        self.assertEqual(report["tables"]["employees"], {"action": "purge", "delete": employees, "keep": 0})
        self.assertEqual(report["tables"]["doc_templates"]["action"], "keep")
        self.assertEqual((self.count(User), self.count(Employee)), (users, employees))

    def test_purge_keeps_admin_and_reference_data_and_the_next_boot_stays_clean(self):
        self.assertGreater(self.count(ClockEvent), 0)   # the QA activity seed booked clock events
        templates, wages = self.count(DocTemplate), self.count(MinimumWageRule)
        with self.engine.begin() as conn:
            done = P.purge(conn, "confirm-test")
        self.assertGreater(done["rows_to_delete"], 100)
        with self.Session() as db:
            self.assertEqual(db.scalars(select(User.username)).all(), ["admin"])
        for model in (Employee, Supplier, Warehouse, ClockEvent):
            self.assertEqual(self.count(model), 0, model.__tablename__)
        self.assertEqual((self.count(DocTemplate), self.count(MinimumWageRule)), (templates, wages))
        with self.Session() as db:
            self.assertFalse(P.demo_seed_enabled(db))
            marker = json.loads(db.get(SystemSetting, P.MARKER_KEY).value)
            self.assertEqual(marker["value"], "confirm-test")
        with mock.patch.dict(os.environ, PASSWORDS), self.Session() as db:   # the next boot
            run_seed(db)
            db.commit()
        with self.Session() as db:
            self.assertEqual(db.scalars(select(User.username)).all(), ["admin"])
        for model in (Employee, Supplier, Warehouse, ClockEvent):
            self.assertEqual(self.count(model), 0, model.__tablename__)
        with self.engine.connect() as conn:
            self.assertTrue(P.already_done(conn, "confirm-test"))
            self.assertFalse(P.already_done(conn, "confirm-other"))

    def test_without_an_admin_login_nothing_is_removed(self):
        with self.engine.begin() as conn:
            conn.execute(text("UPDATE users SET role = 'hr' WHERE username = 'admin'"))
        users = self.count(User)
        with self.assertRaises(RuntimeError), self.engine.begin() as conn:
            P.purge(conn, "confirm-test")
        self.assertEqual(self.count(User), users)

    def test_boot_value_must_be_report_or_confirm(self):
        with mock.patch.dict(os.environ, {P.ENV: "yes"}):
            self.assertIsNone(P.run_on_boot(self.engine))
        with mock.patch.dict(os.environ, {P.ENV: "report"}):
            self.assertEqual(P.run_on_boot(self.engine)["kept_users"][0]["username"], "admin")
        self.assertGreater(self.count(Employee), 0)
        with mock.patch.dict(os.environ, {P.ENV: "confirm-2026-11-04"}):
            self.assertIsNotNone(P.run_on_boot(self.engine))
            self.assertIsNone(P.run_on_boot(self.engine))   # once per value
        self.assertEqual(self.count(Employee), 0)


if __name__ == "__main__":
    unittest.main()
