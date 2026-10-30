"""Hours beyond the contract go either to the Zeitkonto or into reward points, never both."""
import unittest
from datetime import date

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.employee import Employee
from backend.models.hr_management import MonthlyRewardPointAccrual, TimeAccountEntry
from backend.models.personnel import EmployeeContract
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.routers import hr_management as hr
from backend.routers import timesheets as ts_router

PERIOD = "2026-09"


class RewardPointSettlementTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.hr = User(username="hr1", password_hash="x", display_name="HR One", role="hr")
        self.admin = User(username="adm", password_hash="x", display_name="Admin", role="admin")
        self.db.add_all([self.hr, self.admin])
        self.db.flush()
        self.emp = Employee(emp_no="E1", name="Worker One", status="active", source_type="own", primary_warehouse="WH1")
        self.db.add(self.emp)
        self.db.flush()
        self.db.add(EmployeeContract(employee_id=self.emp.id, contract_no="C1", start_date=date(2026, 1, 1),
                                     weekly_hours=40, workdays_per_week=5, status="active"))
        # 20 working days of 9 h in September: 180 h against a 160 h contract month → 20 h beyond the contract
        workdays = [date(2026, 9, day) for day in range(1, 31) if date(2026, 9, day).weekday() < 5][:20]
        for work_date in workdays:
            self.db.add(Timesheet(ts_no=f"TS-{work_date.day}", employee_id=self.emp.id, emp_no="E1", emp_name="Worker One",
                                  work_date=work_date, warehouse_code="WH1", start_time="07:00", end_time="16:30",
                                  hours=9.0, break_minutes=30, approval_status="booked"))
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def rule(self, settlement, base=None):
        return hr.save_overtime_reward_rule(hr.OvertimeMonthlyRuleIn(
            employee_id=self.emp.id, period=PERIOD, contracted_hours=160, settlement=settlement,
            conversion_base=base), user=self.hr, db=self.db)

    def row(self):
        return hr.overtime_rewards(period=PERIOD, user=self.hr, db=self.db)[0]

    def zeitkonto(self):
        return ts_router.zeitkonto_summary(year=2026, user=self.hr, db=self.db)[0]["time_account_balance"]

    def test_points_move_hours_out_of_zeitkonto(self):
        before = self.zeitkonto()
        self.rule("points", 12)
        self.assertEqual(hr.calculate_overtime_reward_points(period=PERIOD, user=self.hr, db=self.db)["calculated"], 1)
        self.assertEqual((self.row()["overtime_hours"], self.row()["reward_points"]), (20.0, 240.0))
        with self.assertRaises(HTTPException):  # four eyes
            hr.decide_overtime_reward_points(self.emp.id, PERIOD, hr.OvertimeRewardDecisionIn(status="approved"),
                                             user=self.hr, db=self.db)
        hr.decide_overtime_reward_points(self.emp.id, PERIOD, hr.OvertimeRewardDecisionIn(status="approved"),
                                         user=self.admin, db=self.db)
        entry = self.db.scalar(select(TimeAccountEntry).where(TimeAccountEntry.entry_type == "points_conversion"))
        self.assertEqual((entry.hours_delta, entry.status, entry.entry_date), (-20.0, "approved", date(2026, 9, 30)))
        self.assertEqual(round(before - self.zeitkonto(), 2), 20.0)
        self.assertEqual(self.row()["lifetime_reward_points"], 240.0)
        with self.assertRaises(HTTPException):  # an approved month is locked, also against switching to Zeitkonto
            self.rule("zeitkonto")

    def test_zeitkonto_choice_gives_no_points(self):
        before = self.zeitkonto()
        self.rule("zeitkonto")
        self.assertEqual(self.row()["status"], "zeitkonto")
        self.assertIsNone(self.row()["reward_points"])
        self.assertEqual(hr.calculate_overtime_reward_points(period=PERIOD, user=self.hr, db=self.db)["calculated"], 0)
        self.assertEqual(self.zeitkonto(), before)
        # next month defaults to the same choice
        self.assertEqual(hr.overtime_rewards(period="2026-10", user=self.hr, db=self.db)[0]["default_settlement"], "zeitkonto")

    def test_switching_to_zeitkonto_cancels_pending_points(self):
        self.rule("points", 12)
        hr.calculate_overtime_reward_points(period=PERIOD, user=self.hr, db=self.db)
        self.rule("zeitkonto")
        self.assertEqual(self.db.scalar(select(MonthlyRewardPointAccrual.status)), "cancelled")
        with self.assertRaises(HTTPException):
            hr.decide_overtime_reward_points(self.emp.id, PERIOD, hr.OvertimeRewardDecisionIn(status="approved"),
                                             user=self.admin, db=self.db)
        self.assertIsNone(self.db.scalar(select(TimeAccountEntry.id)))

    def test_points_need_a_conversion_factor_and_conversions_are_not_manual(self):
        with self.assertRaises(HTTPException):
            self.rule("points")
        with self.assertRaises(ValidationError):
            hr.TimeAccountEntryIn(employee_id=self.emp.id, entry_date=date(2026, 9, 30),
                                  entry_type="points_conversion", hours_delta=-5, reason="manual try")


if __name__ == "__main__":
    unittest.main()
