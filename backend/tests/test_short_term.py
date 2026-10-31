"""Short-term employment: 70 working days per calendar year incl. other employers, 3 months for 5-day weeks,
clock-in refused beyond the limit, framework at most one year, reminders at the milestones."""
import unittest
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.clock import ClockEvent
from backend.models.employee import Employee
from backend.models.message import SystemMessage
from backend.models.personnel import EmployeeContract
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.routers import short_term as R
from backend.services import short_term as S


class ShortTermTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        mock.patch("backend.services.access.business_date", return_value=date(2026, 10, 31)).start()
        self.hr = User(username="hr", password_hash="x", display_name="HR", role="hr")
        self.temp = Employee(emp_no="T1", name="Temp", status="active", source_type="own")
        self.perm = Employee(emp_no="P1", name="Perm", status="active", source_type="own")
        self.wh = Warehouse(code="W1", name="Lager", status="active")
        self.db.add_all([self.hr, self.temp, self.perm, self.wh])
        self.db.commit()
        self.db.add(EmployeeContract(employee_id=self.temp.id, contract_no="R1", contract_type="kurzfristig", status="active",
                                     start_date=date(2026, 1, 1), end_date=date(2026, 12, 31), weekly_hours=0, hourly_rate=14))
        self.db.commit()

    def tearDown(self):
        mock.patch.stopall()
        self.db.close()
        self.engine.dispose()

    def work(self, emp, days):
        for d in days:
            self.db.add(ClockEvent(employee_id=emp.id, emp_name=emp.name, work_date=d, clock_type="in", clock_time="08:00:00",
                                   warehouse_code="W1"))
        self.db.commit()

    @staticmethod
    def tuesdays_and_thursdays(n, start=date(2026, 1, 6)):
        out, d = [], start
        while len(out) < n:
            if d.weekday() in (1, 3):
                out.append(d)
            d += timedelta(days=1)
        return out

    def test_count_includes_timesheets_and_other_employers(self):
        days = self.tuesdays_and_thursdays(49)
        self.work(self.temp, days)
        self.db.add(Timesheet(ts_no="X", employee_id=self.temp.id, emp_no="T1", emp_name="Temp", work_date=days[0], warehouse_code="W1",
                              approval_status="booked"))  # same day as a clock-in: counted once
        self.db.add(Timesheet(ts_no="Y", employee_id=self.temp.id, emp_no="T1", emp_name="Temp", work_date=date(2026, 10, 3),
                              warehouse_code="W1", approval_status="booked"))
        self.db.commit()
        R.declare(self.temp.id, 2026, R.DeclarationIn(prior_days=10, not_professional=True, status_note="Student"), self.hr, self.db)
        st = S.status(self.db, self.temp.id, 2026)
        self.assertEqual((st["own_days"], st["prior_days"], st["total"], st["remaining"], st["level"]), (50, 10, 60, 10, "warn"))
        self.assertEqual(st["warnings"], [])

    def test_clock_in_refused_beyond_70_days_only_for_short_term(self):
        from backend.routers.clock import _punch
        self.work(self.temp, self.tuesdays_and_thursdays(70))
        kw = dict(latitude=None, longitude=None, accuracy_m=None, distance_m=None, method="qr")
        with self.assertRaises(HTTPException) as cm:
            _punch(self.db, self.temp, "in", self.wh, [], datetime(2026, 10, 31, 8, 0), **kw)
        self.assertEqual(cm.exception.status_code, 409)
        self.assertIn("70", cm.exception.detail)
        S.check_new_day(self.db, self.temp, self.tuesdays_and_thursdays(70)[-1])  # an already counted day is fine
        self.work(self.perm, self.tuesdays_and_thursdays(80))
        _punch(self.db, self.perm, "in", self.wh, [], datetime(2026, 10, 31, 8, 0), **kw)  # not short-term: no limit

    def test_five_day_weeks_hit_the_three_month_limit_first(self):
        days = [date(2026, 1, 5) + timedelta(days=i) for i in range(91) if (date(2026, 1, 5) + timedelta(days=i)).weekday() < 5]
        self.work(self.temp, days)
        st = S.status(self.db, self.temp.id, 2026)
        self.assertLess(st["total"], 70)
        self.assertEqual(st["three_month_end"], date(2026, 4, 4))  # 05.01. + 3 months − 1 day
        self.assertEqual(st["level"], "critical")                  # last day worked 03.04.: one day left
        self.assertTrue(any("3 个月" in w for w in st["warnings"]))
        with self.assertRaises(HTTPException) as cm:               # Monday 06.04. is beyond the three months
            S.check_new_day(self.db, self.temp, date(2026, 4, 6))
        self.assertIn("3 个月", cm.exception.detail)
        self.assertEqual(S.three_month_end(date(2026, 11, 30)), date(2027, 2, 28))
        self.assertEqual(S.three_month_end(date(2026, 10, 31)), date(2027, 1, 30))

    def test_assignment_planning_and_framework_length(self):
        self.work(self.temp, self.tuesdays_and_thursdays(66))
        st = S.assignment_check(self.db, self.temp, date(2026, 11, 2), date(2026, 11, 7))  # Mon–Sat = 6 days
        self.assertEqual((st["planned"], st["total"]), (6, 72))
        self.assertEqual(S.parse_day("02.11.2026"), date(2026, 11, 2))
        from backend.routers.personnel import _check_contract
        too_long = SimpleNamespace(contract_type="kurzfristig", start_date=date(2026, 1, 1), end_date=date(2027, 1, 2), hourly_rate=20)
        with self.assertRaises(HTTPException):
            _check_contract(too_long, self.db)
        _check_contract(SimpleNamespace(contract_type="kurzfristig", start_date=date(2026, 1, 1), end_date=date(2026, 12, 31),
                                        hourly_rate=20), self.db)

    def test_switch_to_minijob_lifts_the_limit(self):
        from backend.routers.personnel import create_contract, ContractIn
        self.work(self.temp, self.tuesdays_and_thursdays(70))
        self.temp.hourly_rate = 14.0  # same rate: no salary approval needed for the new contract
        self.db.commit()
        with self.assertRaises(HTTPException):
            S.check_new_day(self.db, self.temp, date(2026, 11, 3))
        body = ContractIn(contract_type="minijob", start_date=date(2026, 11, 1), hourly_rate=14, weekly_hours=8,
                          workdays_per_week=2, status="active", position="Lagerhelfer", warehouse_code="W1")
        with mock.patch("backend.routers.personnel._hr"), mock.patch("backend.routers.personnel.require_permission"), \
                mock.patch("backend.routers.personnel._scoped_emp", return_value=self.temp), \
                mock.patch("backend.routers.personnel.require_employee_assignment_scope"):
            create_contract(self.temp.id, body, self.hr, self.db)
        framework = self.db.scalar(select(EmployeeContract).where(EmployeeContract.contract_no == "R1"))
        self.assertEqual((framework.status, framework.end_date), ("ended", date(2026, 10, 31)))
        S.check_new_day(self.db, self.temp, date(2026, 11, 3))  # Minijob now: no short-term limit
        self.assertNotIn(self.temp.id, [r["employee_id"] for r in R.overview(2027, self.hr, self.db)["rows"]])

    def test_reminder_once_per_milestone(self):
        self.work(self.temp, self.tuesdays_and_thursdays(61))
        self.assertEqual(S.remind_due(self.db), 1)
        self.assertEqual(self.db.scalar(select(func.count(SystemMessage.id))), 2)  # hr + admin
        self.assertEqual(S.remind_due(self.db), 0)
        self.assertIn("60 天", self.db.scalar(select(SystemMessage.subject)))


if __name__ == "__main__":
    unittest.main()
