"""Tests for the statutory follow-ups: MiLoG floor, ArbZG checks, pro-rata bonuses, scheduled salary
changes, advance-invoice deduction, login source detection and the working-time journal."""
import json
import unittest
from datetime import date, timedelta
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.requests import Request

import backend.models  # noqa: F401  (register every table)
from backend.database import Base
from backend.models.employee import Employee
from backend.models.finance import Customer, Invoice
from backend.models.hr_management import MinimumWageRule
from backend.models.personnel import PersonnelApproval
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.routers import finance, personnel
from backend.services import login_guard, time_audit
from backend.services.labor_law import arbzg_violations, enforce_arbzg, minimum_wage_floor, public_holidays
from backend.services.settlement_calc import calc_shift_bonus_rate


class DbCase(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.emp = Employee(emp_no="E1", name="Worker", status="active", source_type="own", hourly_rate=14.0)
        self.db.add(self.emp)
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def ts(self, day, start, end, hours, brk=0, **kw):
        row = Timesheet(ts_no=f"TS{day}{start}", employee_id=self.emp.id, emp_no="E1", emp_name="Worker",
                        work_date=day, warehouse_code="WH1", start_time=start, end_time=end, hours=hours,
                        break_minutes=brk, **kw)
        self.db.add(row)
        self.db.commit()
        return row


class MinimumWageTests(DbCase):
    def test_floor_uses_highest_configured_scope(self):
        self.assertEqual(minimum_wage_floor(self.db, date(2026, 10, 1)), 13.90)  # statutory fallback
        self.db.add(MinimumWageRule(scope="DE_GENERAL", hourly_rate=13.90, effective_from=date(2026, 1, 1)))
        self.db.add(MinimumWageRule(scope="ZEITARBEIT", hourly_rate=15.33, effective_from=date(2026, 9, 1)))
        self.db.commit()
        self.assertEqual(minimum_wage_floor(self.db, date(2026, 10, 1)), 13.90)
        with mock.patch("backend.services.labor_law.settings_store.get", return_value="zeitarbeit"):
            self.assertEqual(minimum_wage_floor(self.db, date(2026, 10, 1)), 15.33)

    def test_payslip_tops_up_piece_pay_but_not_surcharges(self):
        row = self.ts(date(2026, 10, 5), "22:00", "06:00", 8.0, 30, amount_piece=80.0, amount_bonus=40.0)
        # 8 h × 13.90 = 111.20 owed; piece pay 80 counts, the night surcharge does not.
        self.assertAlmostEqual(finance._minimum_wage_top_up(self.db, [row]), 31.20)


class ArbZGTests(DbCase):
    def test_daily_limit_break_and_rest_period(self):
        day = date(2026, 10, 6)  # Tuesday
        found = {v["code"] for v in arbzg_violations(self.db, employee_id=self.emp.id, work_date=day,
                                                       start_time="06:00", end_time="17:30", hours=11.0,
                                                       break_minutes=30)}
        self.assertEqual(found, {"daily_max", "break"})
        self.ts(day, "14:00", "22:00", 7.5, 30)
        rest = arbzg_violations(self.db, employee_id=self.emp.id, work_date=day + timedelta(days=1),
                                start_time="06:00", end_time="14:00", hours=7.5, break_minutes=30)
        self.assertEqual([v["code"] for v in rest], ["rest"])
        with self.assertRaises(HTTPException) as err:
            enforce_arbzg(rest, None)
        self.assertEqual(err.exception.detail["code"], "arbzg")
        self.assertEqual(json.loads(enforce_arbzg(rest, "Inventur, vom Kunden angeordnet"))[0]["law"], "ArbZG §5")

    def test_sunday_and_public_holiday_are_warnings(self):
        self.assertIn(date(2026, 11, 1), public_holidays(2026, "NW"))
        self.assertNotIn(date(2026, 11, 1), public_holidays(2026, "BE"))
        found = arbzg_violations(self.db, employee_id=self.emp.id, work_date=date(2026, 10, 4),
                                 start_time="08:00", end_time="12:00", hours=4.0, break_minutes=0)
        self.assertEqual([(v["code"], v["severity"]) for v in found], [("sunday_holiday", "warning")])


class BonusTests(unittest.TestCase):
    def test_night_and_weekend_bonus_are_pro_rata(self):
        wed, fri = date(2026, 10, 28), date(2026, 10, 30)
        self.assertEqual(calc_shift_bonus_rate(wed, "18:00", "02:00"), 0.125)
        self.assertEqual(calc_shift_bonus_rate(wed, "22:00", "06:00"), 0.25)
        # Friday 20:00–Saturday 04:00: 6 of 8 h at night, 4 of 8 h on Saturday.
        self.assertEqual(calc_shift_bonus_rate(fri, "20:00", "04:00"), 0.4375)
        self.assertEqual(calc_shift_bonus_rate(wed, "08:00", "16:00", is_holiday=True), 1.0)


class SalaryScheduleTests(DbCase):
    def test_future_salary_change_waits_for_effective_date(self):
        hr = User(username="hr1", password_hash="x", display_name="HR", role="hr")
        self.db.add(hr)
        future = date.today() + timedelta(days=10)
        approval = PersonnelApproval(employee_id=self.emp.id, approval_type="salary", status="pending",
                                     requested_by="someone else",
                                     payload=json.dumps({"new_rate": 15.0, "effective_date": future.isoformat()}))
        self.db.add(approval)
        self.db.commit()
        personnel.decide_approval(approval.id, personnel.ApprovalDecisionIn(status="approved"), user=hr, db=self.db)
        self.db.refresh(approval)
        self.assertEqual(approval.status, "scheduled")
        self.assertEqual(self.db.get(Employee, self.emp.id).hourly_rate, 14.0)
        self.assertEqual(personnel.apply_due_salary_changes(self.db), 0)
        with mock.patch("backend.routers.personnel.business_date", return_value=future):
            self.assertEqual(personnel.apply_due_salary_changes(self.db), 1)
        self.db.refresh(approval)
        self.assertEqual((approval.status, self.db.get(Employee, self.emp.id).hourly_rate), ("executed", 15.0))

    def test_reviewer_can_set_effective_date(self):
        hr = User(username="hr2", password_hash="x", display_name="HR2", role="hr")
        self.db.add(hr)
        approval = PersonnelApproval(employee_id=self.emp.id, approval_type="salary", status="pending",
                                     requested_by="someone else",
                                     payload=json.dumps({"new_rate": 15.0, "effective_date": "2026-01-01"}))
        self.db.add(approval)
        self.db.commit()
        later = date.today() + timedelta(days=30)
        personnel.decide_approval(approval.id, personnel.ApprovalDecisionIn(status="approved", effective_date=later),
                                  user=hr, db=self.db)
        self.db.refresh(approval)
        payload = json.loads(approval.payload)
        self.assertEqual((approval.status, payload["effective_date"], payload["requested_effective_date"]),
                         ("scheduled", later.isoformat(), "2026-01-01"))


class AdvanceInvoiceTests(DbCase):
    def test_final_invoice_deducts_each_advance_once(self):
        customer = Customer(name="Kunde GmbH")
        self.db.add(customer)
        self.db.flush()
        adv = Invoice(invoice_no="RE-1", customer_id=customer.id, customer_name="Kunde GmbH", document_type="advance_invoice",
                      period_from=date(2026, 10, 1), period_to=date(2026, 10, 31), issue_date=date(2026, 10, 2),
                      net=1000.0, vat=190.0, gross=1190.0, status="issued")
        final = Invoice(customer_id=customer.id, customer_name="Kunde GmbH", document_type="final_invoice",
                        period_from=date(2026, 10, 1), period_to=date(2026, 10, 31), status="draft", vat_rate=0.19)
        self.db.add_all([adv, final])
        self.db.commit()
        lines = finance._apply_advance_deductions(self.db, final, [
            {"description": "Personaldienstleistung", "qty": 100, "unit_price": 30, "source": "hours"},
            {"description": "fake", "qty": -1, "unit_price": 5000, "source": "advance_deduction"}])
        finance._totals(final, lines)
        self.assertEqual((final.net, final.vat), (2000.0, 380.0))
        self.db.commit()
        second = Invoice(customer_id=customer.id, customer_name="Kunde GmbH", document_type="final_invoice",
                         period_from=date(2026, 10, 1), period_to=date(2026, 10, 31), status="draft", vat_rate=0.19)
        self.db.add(second)
        self.db.flush()
        # a draft that holds the deduction does not use the advance up (r7c) — the first one issued deducts it
        self.assertEqual([l["advance_invoice_id"] for l in finance._apply_advance_deductions(self.db, second, [])], [adv.id])
        final.status, final.invoice_no, final.issue_date = "issued", "RE-2", date(2026, 10, 31)
        self.db.flush()
        self.assertEqual(finance._apply_advance_deductions(self.db, second, []), [])


class LoginSourceTests(unittest.TestCase):
    def _request(self, xff):
        return Request({"type": "http", "headers": [(b"x-forwarded-for", xff.encode())], "client": ("10.0.0.5", 1)})

    def test_spoofed_forwarded_for_entries_are_ignored(self):
        with mock.patch.dict("os.environ", {"TRUSTED_PROXY_HOPS": "1"}):
            self.assertEqual(login_guard.client_ip(self._request("1.1.1.1, 203.0.113.9")), "203.0.113.9")
        with mock.patch.dict("os.environ", {"TRUSTED_PROXY_HOPS": "0"}):
            self.assertEqual(login_guard.client_ip(self._request("1.1.1.1")), "10.0.0.5")

    def test_account_limit_applies_across_sources(self):
        for _ in range(login_guard.MAX_FAILURES_PER_ACCOUNT):
            login_guard.fail("acct:victim")
        with self.assertRaises(HTTPException):
            login_guard.check_account("victim")
        login_guard.success("acct:victim")


class TimeJournalTests(DbCase):
    def setUp(self):
        super().setUp()
        time_audit.register()

    def test_changes_are_chained_and_tampering_is_detected(self):
        self.db.info["actor"] = ("hr1", "hr")
        row = self.ts(date(2026, 10, 7), "08:00", "16:30", 8.0, 30)
        row.end_time = "17:00"
        row.hours = 8.5
        self.db.commit()
        hist = time_audit.history(self.db, "timesheet", row.id)
        self.assertEqual([h["action"] for h in hist], ["create", "update"])
        self.assertEqual(hist[1]["changes"]["end_time"], ["16:30", "17:00"])
        self.assertEqual(hist[1]["actor"], "hr1")
        self.assertTrue(time_audit.verify_chain(self.db)["ok"])

        # Direct database edit that bypasses the application.
        with self.engine.begin() as conn:
            conn.execute(text("UPDATE timesheets SET hours = 12 WHERE id = :id"), {"id": row.id})
        self.db.expire_all()
        problems = {i["problem"] for i in time_audit.verify_chain(self.db)["issues"]}
        self.assertIn("record_differs", problems)

        # Rewriting a journal entry breaks its hash.
        with self.engine.begin() as conn:
            conn.execute(text("UPDATE time_record_audit SET actor = 'someone' WHERE id = 1"))
        problems = {i["problem"] for i in time_audit.verify_chain(self.db)["issues"]}
        self.assertIn("entry_modified", problems)


if __name__ == "__main__":
    unittest.main()
