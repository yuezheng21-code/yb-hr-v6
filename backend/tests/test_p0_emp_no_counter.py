"""实施总计划 0.11 (B:0.7, H10): employee numbers come from a counter per series YB-{year}- (year of the business day,
Europe/Berlin), started at the highest number in use (compared as a number), with up to 3 retries on a unique
violation. The PostgreSQL test (10 threads filing at once) runs against HR_TEST_PG_URL, else
postgresql://hr:hr@localhost/hrtest, in a scratch schema; it is skipped when no PostgreSQL is reachable."""
import os
import threading
import unittest
import uuid
from datetime import date, datetime, timezone
from unittest import mock

from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.employee import Employee, NumberCounter
from backend.routers import employees as E
from backend.services import access

PG_URL = os.environ.get("HR_TEST_PG_URL", "postgresql://hr:hr@localhost/hrtest")


def _pg(url: str) -> str:
    return "postgresql+psycopg2://" + url[len("postgresql://"):] if url.startswith("postgresql://") else url


class EmpNoCounterTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        patcher = mock.patch.object(access, "business_date", return_value=date(2026, 11, 3))
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def add(self, emp_no):
        self.db.add(Employee(emp_no=emp_no, name=emp_no))
        self.db.commit()

    def new(self) -> Employee:
        emp = E._add_with_emp_no(self.db, lambda no: Employee(emp_no=no, name="Neu"))
        self.db.commit()
        return emp

    def test_number_after_999_and_1000_is_1001(self):
        """Acceptance: YB-2026-999 and YB-2026-1000 exist → the next is YB-2026-1001 (the string maximum was 999,
        so every new record drew 1000 and failed)."""
        self.add("YB-2026-999")
        self.add("YB-2026-1000")
        self.assertEqual(self.new().emp_no, "YB-2026-1001")
        self.assertEqual(self.new().emp_no, "YB-2026-1002")
        self.assertEqual(self.db.get(NumberCounter, "YB-2026-").value, 1002)

    def test_first_number_of_a_series_and_padding(self):
        self.add("EMP-001")   # other series are never touched
        self.assertEqual(self.new().emp_no, "YB-2026-001")
        self.assertEqual(self.new().emp_no, "YB-2026-002")

    def test_year_is_the_berlin_business_year(self):
        """Acceptance: filed at 00:30 on 1 January Berlin time (still 31 December in UTC) → the new year's series."""
        mock.patch.stopall()
        utc_now = datetime(2026, 12, 31, 23, 30, tzinfo=timezone.utc)

        class FakeDT(datetime):
            @classmethod
            def now(cls, tz=None):
                return utc_now.astimezone(tz) if tz else utc_now.replace(tzinfo=None)

        self.add("YB-2026-050")
        with mock.patch.object(access, "datetime", FakeDT):
            self.assertEqual(access.business_date(), date(2027, 1, 1))
            self.assertEqual(self.new().emp_no, "YB-2027-001")

    def test_numbers_taken_outside_the_counter_are_skipped(self):
        self.add("YB-2026-004")
        self.assertEqual(self.new().emp_no, "YB-2026-005")
        self.add("YB-2026-006")   # e.g. an import after the counter started
        self.assertEqual(self.new().emp_no, "YB-2026-007")

    def test_unique_violation_draws_again(self):
        """A number taken between the check and the insert: the insert fails on the unique key and a new number is
        drawn (at most 3 attempts)."""
        self.add("YB-2026-001")
        drawn = iter(["YB-2026-001", "YB-2026-002"])
        with mock.patch.object(E, "_next_emp_no", side_effect=lambda db: next(drawn)):
            emp = E._add_with_emp_no(self.db, lambda no: Employee(emp_no=no, name="Neu"))
        self.db.commit()
        self.assertEqual(emp.emp_no, "YB-2026-002")
        with mock.patch.object(E, "_next_emp_no", return_value="YB-2026-001"):
            from fastapi import HTTPException
            with self.assertRaises(HTTPException) as ctx:
                E._add_with_emp_no(self.db, lambda no: Employee(emp_no=no, name="Neu"))
        self.assertEqual(ctx.exception.status_code, 409)

    def test_create_employee_and_talent_hire_use_the_counter(self):
        import inspect
        from backend.routers import personnel
        self.assertIn("_add_with_emp_no", inspect.getsource(E.create_employee))
        self.assertIn("_next_emp_no(db)", inspect.getsource(personnel.hire_from_talent))
        self.assertNotIn("func.max(Employee.emp_no)", inspect.getsource(E))


class EmpNoCounterPostgresTests(unittest.TestCase):
    """Acceptance: 10 threads file a new record at the same moment → all succeed, no number twice."""

    @classmethod
    def setUpClass(cls):
        cls.schema = f"t_empno_{uuid.uuid4().hex[:10]}"
        try:
            cls.admin = create_engine(_pg(PG_URL), connect_args={"connect_timeout": 3})
            with cls.admin.begin() as c:
                c.execute(text(f'CREATE SCHEMA "{cls.schema}"'))
        except Exception as exc:  # noqa: BLE001 — no PostgreSQL here; the SQLite tests above remain
            raise unittest.SkipTest(f"PostgreSQL not reachable: {exc.__class__.__name__}")
        cls.engine = create_engine(_pg(PG_URL), pool_size=12, max_overflow=4,
                                   connect_args={"connect_timeout": 3, "options": f"-csearch_path={cls.schema}"})
        Base.metadata.create_all(cls.engine)

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()
        with cls.admin.begin() as c:
            c.execute(text(f'DROP SCHEMA "{cls.schema}" CASCADE'))
        cls.admin.dispose()

    def test_ten_threads_file_at_once(self):
        Session = sessionmaker(bind=self.engine)
        with Session() as db:
            db.add_all([Employee(emp_no="YB-2026-999", name="a"), Employee(emp_no="YB-2026-1000", name="b")])
            db.commit()
        start, results, errors = threading.Barrier(10), [], []

        def worker(i):
            try:
                with Session() as db:
                    start.wait(timeout=10)
                    emp = E._add_with_emp_no(db, lambda no: Employee(emp_no=no, name=f"T{i}"))
                    db.commit()
                    results.append(emp.emp_no)
            except Exception as exc:  # noqa: BLE001 — collected and asserted below
                errors.append(f"{type(exc).__name__}: {exc}")

        with mock.patch.object(access, "business_date", return_value=date(2026, 11, 3)):
            threads = [threading.Thread(target=worker, args=(i,)) for i in range(10)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=30)
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 10)
        self.assertEqual(len(set(results)), 10)
        self.assertEqual(sorted(results, key=lambda n: int(n.rsplit("-", 1)[1])),
                         [f"YB-2026-{n}" for n in range(1001, 1011)])
        with Session() as db:
            self.assertEqual(db.scalar(select(NumberCounter.value).where(NumberCounter.name == "YB-2026-")), 1010)


if __name__ == "__main__":
    unittest.main()
