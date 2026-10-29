"""Regression tests for the October 2026 review fixes (clock, timesheets, auth, terminations)."""
import unittest
from datetime import date, datetime, timedelta
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from starlette.requests import Request

from backend.database import Base
from backend.middleware import auth as auth_mw
from backend.models.clock import ClockEvent
from backend.models.employee import Employee
from backend.models.personnel import EmployeeContract
from backend.models.timesheet import TimeText
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.routers import clock as clock_router
from backend.schemas.clock import ClockPunchIn
from backend.services.settlement_calc import calc_shift_bonus_rate, compute_hours
from backend.services.terminations import apply_due_terminations


def _db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine)()


class TimeValueTests(unittest.TestCase):
    def test_time_binding_accepts_common_inputs(self):
        t = TimeText()
        self.assertIsNone(t.process_bind_param("", None))
        self.assertEqual(t.process_bind_param(" 8:00", None).strftime("%H:%M"), "08:00")
        self.assertEqual(t.process_bind_param("16:30:00", None).strftime("%H:%M"), "16:30")
        with self.assertRaises(ValueError):
            t.process_bind_param("abc", None)

    def test_hours_with_seconds_and_identical_times(self):
        self.assertEqual(compute_hours("08:00:00", "16:30:00", 30), 8.0)
        self.assertEqual(compute_hours("22:00", "06:00", 0), 8.0)
        self.assertEqual(compute_hours("08:00", "08:00", 0), 0.0)

    def test_night_bonus_for_shift_starting_after_midnight(self):
        wed = date(2026, 10, 28)
        self.assertEqual(calc_shift_bonus_rate(wed, "00:00", "06:00"), 0.25)
        self.assertEqual(calc_shift_bonus_rate(wed, "08:00", "16:00"), 0.0)


class NightShiftClockTests(unittest.TestCase):
    def setUp(self):
        self.engine, self.db = _db()
        self.db.add(Warehouse(code="TEST", name="T", latitude=50.0, longitude=8.0, clock_radius_m=1000, status="active"))
        self.user = User(username="w", password_hash="h", display_name="W", role="worker",
                         account_category="employee", is_active=True)
        self.db.add(self.user)
        self.db.flush()
        self.emp = Employee(emp_no="E1", name="W", primary_warehouse="TEST", status="active", user_id=self.user.id)
        self.db.add(self.emp)
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def _punch_at(self, when, kind):
        class FakeDT(datetime):
            @classmethod
            def now(cls, tz=None):
                return when
        with mock.patch.object(clock_router, "datetime", FakeDT):
            return clock_router.clock_punch(
                ClockPunchIn(clock_type=kind, latitude=50.0, longitude=8.0, accuracy_m=10),
                user=self.user, db=self.db)

    def test_clock_out_after_midnight_closes_previous_day_shift(self):
        tz = clock_router.OPERATIONAL_TIMEZONE
        self._punch_at(datetime(2026, 10, 27, 22, 0, tzinfo=tz), "in")
        out = self._punch_at(datetime(2026, 10, 28, 6, 0, tzinfo=tz), "out")
        self.assertEqual(out["work_date"], "2026-10-27")
        # next evening a fresh clock-in is expected again
        self._punch_at(datetime(2026, 10, 28, 22, 0, tzinfo=tz), "in")

    def test_stale_open_shift_does_not_block_new_day(self):
        tz = clock_router.OPERATIONAL_TIMEZONE
        self._punch_at(datetime(2026, 10, 27, 6, 0, tzinfo=tz), "in")  # forgot to clock out
        self._punch_at(datetime(2026, 10, 28, 7, 0, tzinfo=tz), "in")  # 25h later: new shift
        self.assertEqual(self.db.query(ClockEvent).count(), 2)


class TerminationJobTests(unittest.TestCase):
    def test_due_termination_deactivates_employee_contract_and_login(self):
        engine, db = _db()
        user = User(username="w", password_hash="h", display_name="W", role="worker", is_active=True)
        db.add(user)
        db.flush()
        emp = Employee(emp_no="E1", name="W", status="active", user_id=user.id,
                       leave_date=date.today() - timedelta(days=1))
        future = Employee(emp_no="E2", name="F", status="active", leave_date=date.today() + timedelta(days=20))
        db.add_all([emp, future])
        db.flush()
        db.add(EmployeeContract(employee_id=emp.id, contract_no="C1", start_date=date(2026, 1, 1), status="active",
                                hourly_rate=14.0))
        db.commit()
        self.assertEqual(apply_due_terminations(db), 1)
        db.refresh(emp)
        db.refresh(user)
        self.assertEqual(emp.status, "inactive")
        self.assertFalse(user.is_active)
        self.assertEqual(db.query(EmployeeContract).one().status, "ended")
        self.assertEqual(future.status, "active")
        db.close()
        engine.dispose()


class SessionInvalidationTests(unittest.TestCase):
    def _request(self):
        return Request({"type": "http", "method": "GET", "path": "/api/v1/auth/me", "headers": [], "query_string": b""})

    def test_password_change_invalidates_existing_token(self):
        engine, db = _db()
        user = User(username="a", password_hash="hash-1", display_name="A", role="admin", is_active=True)
        db.add(user)
        db.commit()
        token = auth_mw.token_for(user)
        creds = mock.Mock(credentials=token)
        self.assertEqual(auth_mw.get_current_user(self._request(), creds, db).id, user.id)
        user.password_hash = "hash-2"
        db.commit()
        with self.assertRaises(HTTPException) as ctx:
            auth_mw.get_current_user(self._request(), creds, db)
        self.assertEqual(ctx.exception.status_code, 401)
        db.close()
        engine.dispose()


class ResetLinkTests(unittest.TestCase):
    def test_reset_link_never_uses_request_host(self):
        from backend.routers import auth as auth_router
        with mock.patch.dict("os.environ", {"PASSWORD_RESET_URL": ""}), \
                mock.patch.object(auth_router.cfg, "CORS_ORIGINS", ["*"]):
            self.assertIsNone(auth_router._reset_page_url())
        with mock.patch.dict("os.environ", {"PASSWORD_RESET_URL": ""}), \
                mock.patch.object(auth_router.cfg, "CORS_ORIGINS", ["https://hr.example.com"]):
            self.assertEqual(auth_router._reset_page_url(), "https://hr.example.com/reset-password")


if __name__ == "__main__":
    unittest.main()
