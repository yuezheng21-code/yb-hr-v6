"""Payroll month: one run per month, late hours flow into the next month, salaried staff get their fixed
salary with the hours in the Zeitkonto and the variable pay one month later."""
import json
import unittest
from datetime import date
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.employee import Employee
from backend.models.finance import Payslip
from backend.models.hr_management import TimeAccountEntry
from backend.models.personnel import LeaveRecord
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.routers import finance as F
from backend.services import payroll_cycle as P
from backend.services.settlement_calc import calc_settlement, calc_shift_bonus_rate, compute_hours


class PayrollCycleTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.user = User(username="fin", password_hash="x", display_name="Fin", role="fin")
        self.hourly = Employee(emp_no="H1", name="Hourly", hourly_rate=15, status="active", source_type="own")
        self.salary = Employee(emp_no="S1", name="Salary", pay_type="salary", monthly_salary=3000, weekly_hours=40,
                               workdays_per_week=5, status="active", source_type="own")
        self.db.add_all([self.user, self.hourly, self.salary])
        self.db.commit()
        # the pay gate (0.1: worker + employer, our quantity confirmation of piece rows; never the client) is covered in
        # test_pay_gate; here every booked own row counts
        mock.patch.object(P, "_base_filter", lambda: (Timesheet.approval_status == "booked", Timesheet.source_type == "own")).start()
        mock.patch.object(F, "_unverified_payroll_count", lambda *a: 0).start()
        self.n = 0

    def tearDown(self):
        mock.patch.stopall()
        self.db.close()
        self.engine.dispose()

    def ts(self, emp, day, start="08:00", end="16:00", rate=15.0):
        self.n += 1
        hours = compute_hours(start, end)
        amounts = calc_settlement("hourly", hours, rate, shift_bonus_rate=calc_shift_bonus_rate(day, start, end))
        t = Timesheet(ts_no=f"T{self.n}", employee_id=emp.id, emp_no=emp.emp_no, emp_name=emp.name, work_date=day,
                      warehouse_code="W1", start_time=start, end_time=end, hours=hours, base_rate=rate,
                      settlement_type="hourly", approval_status="booked", source_type="own", **amounts)
        self.db.add(t)
        self.db.commit()
        return t

    def slip(self, emp, period):
        return self.db.scalar(select(Payslip).where(Payslip.employee_id == emp.id, Payslip.period == period))

    def test_late_hours_go_to_next_month_and_closed_month_is_frozen(self):
        self.ts(self.hourly, date(2026, 10, 5))
        F.generate_payslips("2026-10", self.user, self.db)
        self.assertEqual(self.slip(self.hourly, "2026-10").gross, 120.0)
        F.close_payroll("2026-10", self.user, self.db)
        with self.assertRaises(HTTPException):
            F.generate_payslips("2026-10", self.user, self.db)
        self.ts(self.hourly, date(2026, 10, 30))  # confirmed after the October run
        self.ts(self.hourly, date(2026, 11, 2))
        r = F.generate_payslips("2026-11", self.user, self.db)
        self.assertEqual(r["late_from_earlier_months"], 1)
        nov = self.slip(self.hourly, "2026-11")
        labels = [e["label"] for e in json.loads(nov.earnings)]
        self.assertTrue(any(l.startswith("Nachberechnung 10/2026") for l in labels))
        self.assertEqual(nov.gross, 240.0)
        self.assertEqual(nov.total_hours, 8.0)  # this month's hours only

    def test_salaried_fixed_pay_variable_next_month_and_zeitkonto(self):
        self.ts(self.salary, date(2026, 10, 4), "08:00", "16:00", rate=17.0)  # Sunday: 50 % bonus = 68 €
        for d in range(5, 10):
            self.ts(self.salary, date(2026, 10, d), "06:00", "16:00", rate=17.0)  # 10 h days
        F.generate_payslips("2026-10", self.user, self.db)
        octo = self.slip(self.salary, "2026-10")
        self.assertEqual(json.loads(octo.earnings), [{"label": "Festgehalt", "qty": None, "unit": "", "rate": None, "amount": 3000.0}])
        F.close_payroll("2026-10", self.user, self.db)
        # October: 22 working days × 8 h = 176 Soll; 58 h worked → −118 h
        entry = self.db.scalar(select(TimeAccountEntry).where(TimeAccountEntry.employee_id == self.salary.id))
        self.assertEqual(entry.hours_delta, -118.0)
        F.generate_payslips("2026-11", self.user, self.db)
        nov = json.loads(self.slip(self.salary, "2026-11").earnings)
        self.assertEqual(nov[0]["amount"], 3000.0)
        self.assertTrue(any("Variable Bezüge 10/2026" in e["label"] and "3b" in e["label"] for e in nov))
        # an October day confirmed late: posted to the Zeitkonto at the November close
        self.ts(self.salary, date(2026, 10, 12), rate=17.0)
        F.generate_payslips("2026-11", self.user, self.db)
        F.close_payroll("2026-11", self.user, self.db)
        late = self.db.scalar(select(TimeAccountEntry).where(TimeAccountEntry.entry_type == "late_hours"))
        self.assertEqual(late.hours_delta, 8.0)
        statement = F.zeitkonto_statement(self.salary.id, self.user, self.db)
        self.assertEqual(statement[-1]["balance"], round(-118 + 8 - P.target_hours(self.db, self.salary, "2026-11")["soll"], 2))

    def test_paid_leave_counts_and_joining_mid_month_is_pro_rata(self):
        self.db.add(LeaveRecord(employee_id=self.salary.id, leave_type="urlaub", start_date=date(2026, 10, 12),
                                end_date=date(2026, 10, 13), days=2, status="approved"))
        self.db.commit()
        t = P.target_hours(self.db, self.salary, "2026-10")
        self.assertEqual((t["soll"], t["credit"]), (176.0, 16.0))
        self.salary.join_date = date(2026, 10, 19)  # 10 working days left
        salary, t = P.salary_for_month(self.db, self.salary, "2026-10")
        self.assertEqual((t["soll"], salary), (80.0, round(3000 * 80 / 176, 2)))

    def test_contract_hours_win_over_pay_model_fields(self):
        from backend.models.personnel import EmployeeContract
        self.db.add(EmployeeContract(employee_id=self.salary.id, contract_no="C1", start_date=date(2026, 1, 1),
                                     weekly_hours=30, workdays_per_week=5, status="active"))
        self.db.commit()
        self.assertEqual(P.target_hours(self.db, self.salary, "2026-10")["soll"], 132.0)  # 22 days × 6 h

    def test_minimum_wage_top_up_for_low_salary_and_50_percent_cap(self):
        self.salary.monthly_salary = 1500
        self.db.commit()
        for d in [5, 6, 7, 8, 9, 12, 13, 14, 15, 16, 19, 20, 21, 22, 23, 26, 27, 28, 29, 30]:
            self.ts(self.salary, date(2026, 10, d))
        salary, target = P.salary_for_month(self.db, self.salary, "2026-10")
        top_up, info = P.salary_minimum_wage_top_up(self.db, self.salary, "2026-10", salary, target)
        self.assertGreater(top_up, 0)
        self.assertEqual(info["ist"], 160.0)
        warn = P.zeitkonto_checks(self.db, self.salary, "2026-10", delta=100, soll=176)
        self.assertTrue(any("50 %" in w for w in warn))

    def test_reopen_only_before_issue(self):
        self.ts(self.hourly, date(2026, 10, 5))
        F.generate_payslips("2026-10", self.user, self.db)
        F.close_payroll("2026-10", self.user, self.db)
        admin = User(username="adm", password_hash="x", display_name="A", role="admin")
        F.reopen_payroll("2026-10", admin, self.db)
        self.assertIsNone(self.db.scalar(select(Timesheet.paid_period)))
        F.close_payroll("2026-10", self.user, self.db)
        self.slip(self.hourly, "2026-10").status = "issued"
        self.db.commit()
        with self.assertRaises(HTTPException):
            F.reopen_payroll("2026-10", admin, self.db)


if __name__ == "__main__":
    unittest.main()
