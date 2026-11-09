"""F-21 (T-17): on a fresh database the very first start links each seeded test account to its employee record.
The boot session does not autoflush (backend/database.py), so the fallback-login step used to see those links as
missing in SQL and overwrote them with auto-made logins until a restart repaired them."""
import os
import unittest
from unittest import mock

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base
from backend.models.employee import Employee
from backend.models.user import User
from backend.seed.init_data import run_seed

PASSWORDS = {"ADMIN_PASSWORD": "Seed-admin-123", "TEST_PASSWORD_WORKER": "Seed-worker-123",
             "TEST_PASSWORD_WAREHOUSE_MANAGER": "Seed-wm-123", "QA_PASSWORD_EMPLOYEE": "Seed-qa-123"}


class SeedFirstStartLinkTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.boot = sessionmaker(bind=self.engine, autoflush=False)   # as backend.database.SessionLocal

    def linked(self, db, emp_no):
        emp = db.scalar(select(Employee).where(Employee.emp_no == emp_no))
        return db.get(User, emp.user_id).username if emp.user_id else None

    def test_first_start_links_the_named_accounts(self):
        with mock.patch.dict(os.environ, PASSWORDS), self.boot() as db:
            run_seed(db)
            db.commit()
        with self.boot() as db:
            self.assertEqual(self.linked(db, "TEST-QA-ROLE-13"), "test_worker")
            self.assertEqual(self.linked(db, "TEST-QA-ROLE-02"), "test_warehouse_manager")
            self.assertEqual(self.linked(db, "TEST-QA-001"), "qa_employee")
            # an employee without a named account still gets its own fallback login
            self.assertIsNotNone(self.linked(db, "TEST-QA-ROLE-03"))
        with mock.patch.dict(os.environ, PASSWORDS), self.boot() as db:   # a restart changes nothing
            run_seed(db)
            db.commit()
        with self.boot() as db:
            self.assertEqual(self.linked(db, "TEST-QA-ROLE-13"), "test_worker")
            self.assertEqual(db.scalar(select(User).where(User.username == "test_worker")).account_category, "employee")


if __name__ == "__main__":
    unittest.main()
