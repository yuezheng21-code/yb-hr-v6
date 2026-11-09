"""Regression tests for the full logic review: vacation proration, referral payouts, commission
validity, container approval order, quotation four-eyes, staff-change scheduling, messages,
webhooks, overnight clock hours and operation-log decisions."""
import json
import unittest
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.clock import ClockEvent
from backend.models.commission import CommissionRecord, CommissionMonthly
from backend.models.container import ContainerRecord
from backend.models.employee import Employee
from backend.models.operation import OperationLog
from backend.models.quotation import Quotation
from backend.models.referral import ReferralRecord
from backend.models.staff_change import StaffChangeRequest
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.routers import commissions, containers, integrations, messages, operations, quotations, referrals, staff_changes
from backend.routers.hr_management import _prorated_vacation
from backend.schemas.operation import IdsIn
from backend.services.performance import _clock_hours


class DbCase(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.admin = User(username="adm", password_hash="x", display_name="Admin", role="admin")
        self.hr = User(username="hr1", password_hash="x", display_name="HR", role="hr")
        self.mgr = User(username="mgr1", password_hash="x", display_name="Mgr", role="mgr")
        self.db.add_all([self.admin, self.hr, self.mgr, Warehouse(code="WH1", name="One", status="active"),
                         Warehouse(code="WH2", name="Two", status="active")])
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()


class VacationTests(unittest.TestCase):
    def test_burlg_proration(self):
        emp = lambda join=None, leave=None: SimpleNamespace(join_date=join, leave_date=leave)  # noqa: E731
        self.assertEqual(_prorated_vacation(30, emp(), 2026), 30)
        self.assertEqual(_prorated_vacation(30, emp(date(2026, 4, 1)), 2026), 23.0)     # 9/12 = 22.5 → 23
        self.assertEqual(_prorated_vacation(30, emp(date(2026, 4, 15)), 2026), 20.0)    # 8 full months
        self.assertEqual(_prorated_vacation(30, emp(date(2020, 1, 1), date(2026, 3, 31)), 2026), 8.0)
        self.assertEqual(_prorated_vacation(30, emp(date(2020, 1, 1), date(2026, 8, 31)), 2026), 30)
        self.assertEqual(_prorated_vacation(25, emp(date(2026, 11, 1)), 2026), 4.17)  # < 0.5 stays fractional


class ClockHoursTests(unittest.TestCase):
    def test_overnight_shift_counts(self):
        # T-09: the reader skips voided punches and orders by order_key (a backfilled punch keeps its place)
        events = [SimpleNamespace(id=1, order_key=1, voided_at=None, clock_type="in", clock_time="22:00:00"),
                  SimpleNamespace(id=2, order_key=2, voided_at=None, clock_type="out", clock_time="06:00:00")]
        self.assertEqual(_clock_hours(events), 8.0)


class ReferralTests(DbCase):
    def _referral(self, status="onboarded"):
        referee = Employee(emp_no="R1", name="Referee", status="active")
        referrer = Employee(emp_no="E1", name="Referrer", status="active", grade="P2")
        self.db.add_all([referee, referrer])
        self.db.flush()
        rec = ReferralRecord(referral_no="REF-1", referrer_emp_id=referrer.id, referrer_emp_no="E1", referrer_name="Referrer",
                             referrer_grade="P2", referee_name="Referee", referee_target_grade="P1", reward_tier="P1_P4",
                             status=status, onboard_date=date(2025, 1, 1), referee_emp_id=referee.id,
                             reward_onboard=60, reward_month1=40, reward_month3=80, reward_month6=50, reward_month12=70,
                             reward_special_bonus=50, reward_rank_multiplier=1.2, reward_total_pending=420)
        self.db.add(rec)
        self.db.commit()
        return rec, referee

    def test_milestones_in_order_and_payouts_sum_to_total(self):
        rec, _ = self._referral()
        with self.assertRaises(HTTPException):  # month3 before day14/month1
            referrals.confirm_milestone(rec.id, "month3", user=self.hr, db=self.db)
        referrals.confirm_day14(rec.id, user=self.hr, db=self.db)
        self.assertEqual(rec.reward_total_paid, 132.0)  # (60 + 50 special) × 1.2
        for m in ("month1", "month3", "month6", "month12"):
            referrals.confirm_milestone(rec.id, m, user=self.hr, db=self.db)
        self.assertEqual((rec.status, rec.reward_total_pending, rec.reward_total_paid), ("completed", 0.0, 420.0))

    def test_no_reward_after_referee_left(self):
        rec, referee = self._referral(status="day14_confirmed")
        referee.leave_date = date(2025, 1, 20)
        self.db.commit()
        with self.assertRaises(HTTPException) as err:
            referrals.confirm_milestone(rec.id, "month1", user=self.hr, db=self.db)
        self.assertEqual(err.exception.status_code, 409)


class CommissionTests(DbCase):
    def test_validity_window_is_set_and_enforced(self):
        rec = CommissionRecord(commission_no="COM-1", referrer_name="R", referrer_type="individual", client_name="C",
                               tier="bronze", commission_rate=3.0, validity_months=12, first_payout_delay=0)
        self.db.add(rec)
        self.db.commit()
        commissions.calculate_period("2026-01", {str(rec.id): 1000}, user=self.admin, db=self.db)
        self.assertEqual((rec.validity_start, rec.validity_end), (date(2026, 1, 1), date(2026, 12, 31)))
        out = commissions.calculate_period("2027-01", {str(rec.id): 1000}, user=self.admin, db=self.db)
        self.assertEqual(out["results"][0]["status"], "expired")
        self.assertEqual(self.db.query(CommissionMonthly).count(), 1)
        with self.assertRaises(HTTPException):
            commissions.calculate_period("2026-13", {}, user=self.admin, db=self.db)


class ContainerTests(DbCase):
    def test_split_requires_approval_and_edits_reset_it(self):
        cn = ContainerRecord(cn_no="CN-1", container_no="MSKU1", work_date=date(2026, 10, 1), warehouse_code="WH1",
                             group_pay=200.0, worker_ids="[]", approval_status="pending", start_time="08:00")
        self.db.add(cn)
        self.db.commit()
        with self.assertRaises(HTTPException) as err:
            containers.split_to_timesheets(cn.id, user=self.admin, db=self.db)
        self.assertEqual(err.exception.status_code, 409)
        with self.assertRaises(HTTPException):  # no end time yet
            containers.approve_container(cn.id, containers.ContainerApproveIn(), user=self.admin, db=self.db)
        containers.approve_container(cn.id, containers.ContainerApproveIn(end_time="11:00"), user=self.admin, db=self.db)
        self.assertEqual(cn.approval_status, "wh_approved")
        containers.update_container(cn.id, containers.ContainerUpdate(group_pay=250.0), user=self.admin, db=self.db)
        self.assertEqual(cn.approval_status, "pending")


class QuotationTests(DbCase):
    def test_creator_cannot_approve_and_status_not_settable(self):
        fin = User(username="fin1", password_hash="x", display_name="Fin", role="fin")
        self.db.add(fin)
        q = Quotation(quote_no="QT-1", client_name="Kunde", status="draft", created_by="fin1",
                      cost_total_per_hour=20.0, quote_hourly_rate=25.0)
        self.db.add(q)
        self.db.commit()
        with self.assertRaises(HTTPException):
            quotations.update_quotation(q.id, {"status": "accepted"}, user=fin, db=self.db)
        with self.assertRaises(HTTPException) as err:
            quotations.approve_quotation(q.id, user=fin, db=self.db)
        self.assertEqual(err.exception.status_code, 403)
        self.assertEqual(quotations.approve_quotation(q.id, user=self.admin, db=self.db).status, "accepted")
        with self.assertRaises(HTTPException):  # accepted quotations are locked for non-admins
            quotations.update_quotation(q.id, {"notes": "x"}, user=fin, db=self.db)


class StaffChangeTests(DbCase):
    def test_future_transfer_is_scheduled_then_applied(self):
        emp = Employee(emp_no="E9", name="Mover", status="active", primary_warehouse="WH1")
        self.db.add(emp)
        self.db.flush()
        future = date.today() + timedelta(days=5)
        row = StaffChangeRequest(employee_id=emp.id, change_type="warehouse_transfer", effective_date=future,
                                 from_value="WH1", to_value="WH2", reason="Kundenwechsel", status="pending",
                                 requested_by_user_id=self.mgr.id, requested_by_name="Mgr")
        self.db.add(row)
        self.db.commit()
        staff_changes.decide_staff_change(row.id, staff_changes.StaffChangeDecisionIn(decision="approved"),
                                          user=self.hr, db=self.db)
        self.assertEqual((row.status, emp.primary_warehouse), ("scheduled", "WH1"))
        self.assertEqual(staff_changes.apply_due_staff_changes(self.db), 0)
        with mock.patch("backend.routers.staff_changes.business_date", return_value=future):
            self.assertEqual(staff_changes.apply_due_staff_changes(self.db), 1)
        self.assertEqual((row.status, emp.primary_warehouse), ("executed", "WH2"))


class MessageAndWebhookTests(DbCase):
    def test_message_needs_a_target_and_role_messages_need_hr(self):
        with self.assertRaises(HTTPException):
            messages.send_message({"body": "hi"}, user=self.hr, db=self.db)
        with self.assertRaises(HTTPException) as err:
            messages.send_message({"body": "hi", "recipient_role": "worker"}, user=self.mgr, db=self.db)
        self.assertEqual(err.exception.status_code, 403)
        self.assertEqual(messages.send_message({"body": "hi", "recipient": "hr1"}, user=self.mgr, db=self.db)["recipient"], "hr1")

    def test_webhook_host_allow_list(self):
        self.assertTrue(integrations._checked_webhook("feishu", "https://open.feishu.cn/open-apis/bot/v2/hook/x"))
        for url in ("http://open.feishu.cn/x", "https://169.254.169.254/latest", "https://evil.example/x"):
            with self.assertRaises(HTTPException):
                integrations._checked_webhook("feishu", url)


class OperationDecisionTests(DbCase):
    def test_reject_needs_reason_and_confirmed_rows_cannot_be_deleted(self):
        emp = Employee(emp_no="E5", name="Picker", status="active", primary_warehouse="WH1")
        self.db.add(emp)
        self.db.flush()
        log = OperationLog(op_no="OP-1", employee_id=emp.id, emp_no="E5", emp_name="Picker", work_date=date(2026, 10, 1),
                           warehouse_code="WH1", qty=10, status="pending", source="manual", created_by="Someone")
        self.db.add(log)
        self.db.commit()
        with self.assertRaises(HTTPException):
            operations.reject_logs(IdsIn(ids=[log.id]), user=self.admin, db=self.db)
        operations.confirm_logs(IdsIn(ids=[log.id]), user=self.admin, db=self.db)
        self.assertEqual(log.status, "confirmed")
        with self.assertRaises(HTTPException) as err:
            operations.delete_log(log.id, user=self.admin, db=self.db)
        self.assertEqual(err.exception.status_code, 409)


if __name__ == "__main__":
    unittest.main()
