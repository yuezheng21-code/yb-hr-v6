"""0.1 (docs/实施总计划_打卡人员与WMS.md): pay = worker + employer confirmation, never the client's; one-time back pay
(Nachzahlung); piece / container rows need our quantity confirmation, at the cutoff finance confirms complete rows;
employee settlements per employee × employer of the work date (no emp_no / name in the grouping).
One test per acceptance line of 0.1, plus the guards around them."""
import inspect
import json
import unittest
from datetime import date, timedelta
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.audit_log import AuditLog
from backend.models.clock import ClockEvent
from backend.models.container import ContainerRecord
from backend.models.employee import Employee
from backend.models.finance import Payslip
from backend.models.group import LegalEntity
from backend.models.hr_management import TimeAccountEntry
from backend.models.message import SystemMessage
from backend.models.operation import OperationLog
from backend.models.pay_gate import PayQuantityConfirmation, PayrollBacklogRelease
from backend.models.personnel import EmployeeContract
from backend.models.settlement import EmployeeSettlement
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.models.verification import VerificationCase
from backend.routers import finance as F
from backend.routers import settlements as S
from backend.services import pay_gate, settings_store
from backend.services import payroll_cycle as P
from backend.services.labor_law import public_holidays
from backend.services.settlement_calc import calc_settlement, compute_hours

PERIOD = "2026-10"


class PayGateFixture(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.settings = dict(settings_store.DEFAULTS, payroll_carryover_months=3, datev_berater_nr="4711",
                             datev_mandant_nr="9999", lodas_la_hours="100", lodas_la_piece="200", lodas_la_bonus="300")
        mock.patch.object(settings_store, "get_all", lambda: dict(self.settings)).start()
        mock.patch.object(settings_store, "get", lambda k: self.settings.get(k, settings_store.DEFAULTS.get(k))).start()
        self.addCleanup(mock.patch.stopall)
        self.fin = User(username="fin", password_hash="x", display_name="Fin", role="fin")
        self.admin = User(username="adm", password_hash="x", display_name="Admin", role="admin")
        self.wu = User(username="w1", password_hash="x", display_name="Worker One", role="worker")
        self.db.add_all([self.fin, self.admin, self.wu])
        self.db.flush()
        self.emp = Employee(emp_no="E1", name="Anna", hourly_rate=15, status="active", source_type="own", datev_pnr="101",
                            user_id=self.wu.id, primary_warehouse="W1")
        self.db.add(self.emp)
        self.db.commit()
        self.n = 0

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    # ── helpers ────────────────────────────────────────────────────────────
    def ts(self, day, emp=None, *, stype="hourly", pieces=0, piece_rate=0.0, name=None, container_no=None, status="booked"):
        emp = emp or self.emp
        self.n += 1
        hours = compute_hours("08:00", "16:00")
        amounts = calc_settlement(stype if stype != "container" else "container", hours, 15.0, pieces=pieces,
                                  piece_rate=piece_rate, group_pay=80.0)
        t = Timesheet(ts_no=f"T{self.n}", employee_id=emp.id, emp_no=emp.emp_no, emp_name=name or emp.name, work_date=day,
                      warehouse_code="W1", start_time="08:00", end_time="16:00", hours=hours, base_rate=15.0,
                      settlement_type=stype, pieces=pieces, piece_rate=piece_rate, container_no=container_no,
                      approval_status=status, source_type="own", **amounts)
        self.db.add(t)
        self.db.commit()
        return t

    def case(self, t, kind="time", *, worker="confirmed", client="confirmed", employer="pending", payload=None, comment=None):
        self.db.add(VerificationCase(
            case_no=f"C{t.id}{kind}{self.n}", reference_type="timesheet", reference_id=t.id, kind=kind, revision_no=1,
            employee_id=t.employee_id, work_date=t.work_date, warehouse_code=t.warehouse_code, source_snapshot={},
            status="pending", worker_status=worker, client_status=client, employer_status=employer,
            worker_payload=payload, worker_comment=comment))
        self.db.commit()

    def clock(self, day, emp=None):
        emp = emp or self.emp
        self.db.add_all([ClockEvent(employee_id=emp.id, emp_name=emp.name, work_date=day, clock_type="in", clock_time="08:00:00"),
                         ClockEvent(employee_id=emp.id, emp_name=emp.name, work_date=day, clock_type="out", clock_time="16:00:00")])
        self.db.commit()

    def op(self, day, qty=100, emp=None):
        emp = emp or self.emp
        self.n += 1
        self.db.add(OperationLog(op_no=f"OP{self.n}", employee_id=emp.id, emp_no=emp.emp_no, work_date=day, warehouse_code="W1",
                                 qty=qty, status="pending", op_code="PICK"))
        self.db.commit()

    def slip(self, period=PERIOD, emp=None):
        return self.db.scalar(select(Payslip).where(Payslip.employee_id == (emp or self.emp).id, Payslip.period == period))

    def slip_ids(self, period=PERIOD):
        s = self.slip(period)
        return set(json.loads(s.timesheet_ids or "[]")) if s else set()


class ClientStateNeverGatesPayTests(PayGateFixture):
    def test_client_pending_or_disputed_hours_reach_payslip_and_lodas(self):
        """验收：甲方「待确认 / 有异议」的工时照样进工资单和 LODAS。"""
        a = self.ts(date(2026, 10, 5))
        b = self.ts(date(2026, 10, 6))
        self.case(a, client="pending")
        self.case(b, client="disputed")
        out = F.generate_payslips(PERIOD, self.fin, self.db)
        self.assertEqual(self.slip_ids(), {a.id, b.id})
        self.assertEqual(self.slip().gross, 240.0)
        self.assertEqual(out["unverified_timesheets"], 0)
        rows, _ = F._payroll_rows(self.db, PERIOD)
        self.assertEqual([(r["pnr"], r["hours"]) for r in rows], [("101", 16.0)])
        lodas = F.datev_lodas(PERIOD, None, self.fin, self.db).body.decode("cp1252")
        self.assertIn("101", lodas)

    def test_pay_condition_never_reads_the_client_side(self):
        """甲方状态在工资这一侧一律不读：条件的 SQL 和模块源码里都没有甲方字段；甲方确认 / 有异议 / 待确认结果一样。"""
        from sqlalchemy.dialects import sqlite
        sql = str(pay_gate.pay_verified_condition().compile(dialect=sqlite.dialect()))
        self.assertNotIn("client", sql)
        # the ledger is read only for our own employer decision on the piece case (money-1), never another side
        import re
        read = set(re.findall(r"verification_cases(?:_\d+)?\.(\w+)", sql))
        self.assertTrue(read)
        # employer_user_id: who decided our side (four-eyes and the decider's role, R-M1)
        self.assertLessEqual(read, {"id", "reference_type", "reference_id", "kind", "revision_no", "employer_status",
                                    "employer_payload", "source_snapshot", "employer_user_id"})
        code = inspect.getsource(pay_gate).split('"""', 2)[2]   # the code below the module docstring
        for field in ("client_status", "client_payload", "client_comment", "VerificationCase.status"):
            self.assertNotIn(field, code)
        rows = [self.ts(date(2026, 10, d)) for d in (5, 6, 7)]
        for t, c in zip(rows, ("confirmed", "disputed", "pending")):
            self.case(t, client=c)
        payable = set(self.db.scalars(select(Timesheet.id).where(pay_gate.pay_verified_condition())).all())
        self.assertEqual(payable, {t.id for t in rows})

    def test_salaried_zeitkonto_has_no_minus_from_client_pending_hours(self):
        """验收：月薪员工因为甲方未确认而出现的工时账户负数消失。"""
        sal = Employee(emp_no="S1", name="Salary", pay_type="salary", monthly_salary=3000, weekly_hours=40, workdays_per_week=5,
                       status="active", source_type="own")
        self.db.add(sal)
        self.db.commit()
        holidays = public_holidays(2026)
        d = date(2026, 10, 1)
        while d.month == 10:
            if d.weekday() < 5 and d not in holidays:
                self.case(self.ts(d, sal), client="pending")
            d += timedelta(days=1)
        soll = P.target_hours(self.db, sal, PERIOD)["soll"]
        self.assertEqual(P.worked_hours(self.db, sal.id, PERIOD), soll)
        F.generate_payslips(PERIOD, self.fin, self.db)
        F.close_payroll(PERIOD, self.fin, self.db)
        entries = self.db.scalars(select(TimeAccountEntry).where(TimeAccountEntry.employee_id == sal.id)).all()
        self.assertTrue(all(e.hours_delta >= 0 for e in entries))
        self.assertEqual(P.balance(self.db, sal.id), 0.0)


class WorkerDisputeTests(PayGateFixture):
    def test_worker_dispute_is_paid_as_employer_record_and_listed(self):
        """验收：工人提了异议的行按雇主记录发、并列出。"""
        t = self.ts(date(2026, 10, 5))
        self.case(t, worker="disputed", client="pending", payload={"actual_hours": 9.0}, comment="我干到 17 点")
        out = F.generate_payslips(PERIOD, self.fin, self.db)
        self.assertIn(t.id, self.slip_ids())
        self.assertEqual(self.slip().gross, 120.0)   # the employer's record: 8 h
        self.assertEqual([(r["ts_no"], r["paid_as"], r["claimed"]) for r in out["worker_disputed"]],
                         [(t.ts_no, "雇主记录", {"actual_hours": 9.0})])
        report = F.payroll_pay_gate(PERIOD, self.fin, self.db)
        self.assertEqual([r["ts_no"] for r in report["worker_disputed"]], [t.ts_no])
        self.assertEqual(F.payroll_overview(PERIOD, self.fin, self.db)["worker_disputed"], 1)

    def test_decided_dispute_is_no_longer_listed(self):
        t = self.ts(date(2026, 10, 5))
        self.case(t, worker="disputed", employer="resolved")
        self.assertEqual(F.generate_payslips(PERIOD, self.fin, self.db)["worker_disputed"], [])


class PieceRowTests(PayGateFixture):
    def test_piece_row_without_quantity_confirmation_is_paid_after_cutoff_confirmation_flagged(self):
        """验收：没有数量确认的计件行在截止日经财务确认后照发、带「事后复核」。"""
        day = date(2026, 10, 7)
        t = self.ts(day, stype="piece", pieces=200, piece_rate=0.5)
        self.case(t, "piece", client="pending")
        self.op(day, qty=200)   # the job record holds the row's 200 pieces (more pieces than recorded: money-4)
        self.clock(day)
        out = F.generate_payslips(PERIOD, self.fin, self.db)
        self.assertNotIn(t.id, self.slip_ids())
        self.assertEqual(out["unverified_timesheets"], 1)
        res = F.payroll_cutoff_confirm(PERIOD, None, self.fin, self.db)
        self.assertEqual([r["ts_no"] for r in res["confirmed"]], [t.ts_no])
        self.assertEqual(res["incomplete"], [])
        c = self.db.scalar(select(PayQuantityConfirmation).where(PayQuantityConfirmation.timesheet_id == t.id))
        self.assertEqual((c.method, c.needs_review, c.period, c.qty), ("cutoff", True, PERIOD, 200.0))
        self.assertTrue(self.db.scalar(select(AuditLog).where(AuditLog.action == "payroll_cutoff_confirmed")))
        F.generate_payslips(PERIOD, self.fin, self.db)
        self.assertIn(t.id, self.slip_ids())
        labels = [e["label"] for e in json.loads(self.slip().earnings)]
        self.assertTrue(any(l.startswith("Stücklohn") for l in labels))
        queue = F.payroll_pay_gate(PERIOD, self.fin, self.db)["cutoff_review"]
        self.assertEqual([(r["ts_no"], r["confirmation_id"]) for r in queue], [(t.ts_no, c.id)])
        # the later review never touches the money: a difference goes to a correction, never a deduction
        with self.assertRaises(HTTPException):
            F.review_cutoff_confirmation(c.id, F.CutoffReviewIn(result="difference"), self.fin, self.db)
        F.review_cutoff_confirmation(c.id, F.CutoffReviewIn(result="difference", note="现场数 190"), self.fin, self.db)
        self.assertFalse(self.db.get(PayQuantityConfirmation, c.id).needs_review)
        self.assertEqual(F.payroll_pay_gate(PERIOD, self.fin, self.db)["cutoff_review"], [])
        F.generate_payslips(PERIOD, self.fin, self.db)
        self.assertIn(t.id, self.slip_ids())

    def test_incomplete_piece_row_is_listed_not_paid_not_dropped(self):
        """验收：来源不完整的计件行（比如挂不上作业单）出现在不完整清单里，没有被发出。"""
        day = date(2026, 10, 8)
        t = self.ts(day, stype="piece", pieces=150, piece_rate=0.5)   # no job record that day
        self.clock(day)
        res = F.payroll_cutoff_confirm(PERIOD, None, self.fin, self.db)
        self.assertEqual(res["confirmed"], [])
        self.assertEqual([(r["ts_no"], r["gaps"]) for r in res["incomplete"]], [(t.ts_no, ["挂不上作业单或柜记录"])])
        F.generate_payslips(PERIOD, self.fin, self.db)
        self.assertNotIn(t.id, self.slip_ids())
        report = F.payroll_pay_gate(PERIOD, self.fin, self.db)
        self.assertEqual([(r["ts_no"], r["complete"]) for r in report["quantity_pending"]], [(t.ts_no, False)])
        kept = self.db.get(Timesheet, t.id)
        self.assertEqual((kept.approval_status, kept.paid_period), ("booked", None))   # still there, still unpaid

    def test_source_gaps_name_every_missing_piece(self):
        day = date(2026, 10, 9)
        t = self.ts(day, stype="piece", pieces=0, piece_rate=0.5)
        t.amount_piece = 1.0   # a piece row with pay but no quantity
        self.db.commit()
        self.case(t, "piece", worker="disputed")
        gaps = pay_gate.source_gaps(self.db, [t])[t.id]
        # no clock gap: the row itself is a booked time row with hours that day
        self.assertEqual(gaps, ["挂不上作业单或柜记录", "数量为 0", "工人提了异议，还没处理"])
        t.hours = 0
        self.db.commit()
        self.assertIn("当天没有打卡，也没有已入账的工时", pay_gate.source_gaps(self.db, [t])[t.id])

    def test_site_quantity_confirmation_pays_and_goes_stale_when_the_quantity_changes(self):
        day = date(2026, 10, 12)
        t = self.ts(day, stype="piece", pieces=80, piece_rate=0.5)
        with self.assertRaises(HTTPException):   # a worker account never confirms quantities
            F.confirm_pay_quantities(F.QuantityConfirmIn(timesheet_ids=[t.id]), self.wu, self.db)
        res = F.confirm_pay_quantities(F.QuantityConfirmIn(timesheet_ids=[t.id], note="组长点数"), self.admin, self.db)
        self.assertEqual([r["ts_no"] for r in res["confirmed"]], [t.ts_no])
        F.generate_payslips(PERIOD, self.fin, self.db)
        self.assertIn(t.id, self.slip_ids())
        t.pieces, t.amount_piece, t.amount_total = 90, 45.0, 45.0   # the quantity changed after the confirmation
        self.db.commit()
        self.assertEqual([x.id for x in pay_gate.pending_quantity_rows(self.db, date(2026, 10, 31))], [t.id])

    def test_site_manager_cannot_confirm_own_row(self):
        mgr_user = User(username="m1", password_hash="x", display_name="Mgr", role="admin")
        self.db.add(mgr_user)
        self.db.flush()
        mgr = Employee(emp_no="M1", name="Mgr", status="active", source_type="own", user_id=mgr_user.id)
        self.db.add(mgr)
        self.db.commit()
        t = self.ts(date(2026, 10, 12), mgr, stype="piece", pieces=10, piece_rate=1.0)
        res = F.confirm_pay_quantities(F.QuantityConfirmIn(timesheet_ids=[t.id]), mgr_user, self.db)
        self.assertEqual(res["confirmed"], [])
        self.assertIn("四眼", res["skipped"][0]["reason"])

    def test_container_row_from_an_approved_container_record_needs_no_extra_confirmation(self):
        day = date(2026, 10, 13)
        # the record's group pay is the row's share (R-M3: the auto path never pays above the share)
        self.db.add(ContainerRecord(cn_no="CN1", container_no="MSKU1234567", work_date=day, warehouse_code="W1",
                                    approval_status="wh_approved", group_size=1, group_pay=80.0,
                                    worker_ids=json.dumps([self.emp.id])))
        self.db.commit()
        t = self.ts(day, stype="container", container_no="MSKU1234567")
        self.case(t, "piece", client="pending")
        F.generate_payslips(PERIOD, self.fin, self.db)
        self.assertIn(t.id, self.slip_ids())

    def test_hourly_kpi_row_without_pieces_is_a_time_row(self):
        t = self.ts(date(2026, 10, 14), stype="hourly_kpi")
        self.assertFalse(pay_gate.is_quantity_row(t))
        F.generate_payslips(PERIOD, self.fin, self.db)
        self.assertIn(t.id, self.slip_ids())


class BacklogTests(PayGateFixture):
    def test_row_five_months_old_still_pending_with_client_is_paid_in_next_run_as_nachzahlung(self):
        """验收：5 个月前、甲方仍然「待确认」的一行在下一次工资里付掉。"""
        old = self.ts(date(2026, 5, 11))
        self.case(old, client="pending")
        current = self.ts(date(2026, 10, 5))
        out = F.generate_payslips(PERIOD, self.fin, self.db)
        self.assertEqual(out["too_old_unpaid"], 1)   # the normal window (3 months) no longer reaches it
        self.assertEqual(self.slip_ids(), {current.id})
        report = F.payroll_backlog(PERIOD, self.fin, self.db)
        self.assertEqual((report["rows"], report["outside_window"], report["amount"]), (1, 1, 120.0))
        self.assertEqual([(g["emp_no"], g["rows"], g["earliest"]) for g in report["groups"]], [("E1", 1, "2026-05-11")])
        res = F.release_payroll_backlog(PERIOD, self.fin, self.db)
        self.assertEqual((res["rows"], res["notified"], res["not_notified"]), (1, 1, []))
        msg = self.db.scalar(select(SystemMessage).where(SystemMessage.recipient == "w1"))
        self.assertIn("Nachzahlung", msg.body)
        self.assertIn("不再等甲方", msg.body)
        audit = self.db.scalar(select(AuditLog).where(AuditLog.action == "payroll_backlog_released"))
        self.assertIn("payroll_carryover_months", audit.detail)
        out = F.generate_payslips(PERIOD, self.fin, self.db)
        self.assertEqual(out["too_old_unpaid"], 0)
        self.assertEqual(out["backlog_rows"], 1)
        self.assertEqual(self.slip_ids(), {current.id, old.id})
        labels = [e["label"] for e in json.loads(self.slip().earnings)]
        self.assertTrue(any(l.startswith("Nachzahlung 05/2026") for l in labels))
        self.assertEqual(self.slip().gross, 240.0)
        rows, _ = F._payroll_rows(self.db, PERIOD)   # LODAS gets the back pay too
        self.assertEqual(rows[0]["hours"], 16.0)
        F.close_payroll(PERIOD, self.fin, self.db)
        self.assertEqual(self.db.get(Timesheet, old.id).paid_period, PERIOD)

    def test_release_is_one_time_only_and_only_into_an_open_month(self):
        self.ts(date(2026, 4, 6))
        F.release_payroll_backlog(PERIOD, self.fin, self.db)
        with self.assertRaises(HTTPException) as again:
            F.release_payroll_backlog("2026-11", self.fin, self.db)
        self.assertEqual(again.exception.status_code, 409)
        self.assertEqual(self.db.scalar(select(PayrollBacklogRelease.period)), PERIOD)
        self.assertEqual(F.payroll_backlog("2026-11", self.fin, self.db)["release"]["period"], PERIOD)

    def test_backlog_keeps_unconfirmed_piece_rows_out_and_lists_them(self):
        self.ts(date(2026, 3, 2))
        piece = self.ts(date(2026, 3, 3), stype="piece", pieces=10, piece_rate=1.0)
        report = F.payroll_backlog(PERIOD, self.fin, self.db)
        self.assertEqual(report["rows"], 1)
        self.assertEqual([r["ts_no"] for r in report["quantity_unconfirmed"]], [piece.ts_no])

    def test_worker_without_login_is_reported_for_another_way_of_telling(self):
        self.emp.user_id = None
        self.db.commit()
        self.ts(date(2026, 4, 6))
        res = F.release_payroll_backlog(PERIOD, self.fin, self.db)
        self.assertEqual((res["notified"], res["not_notified"]), (0, ["E1"]))


class SettlementGroupingTests(PayGateFixture):
    def test_rename_mid_month_total_is_the_sum_of_both_parts(self):
        """验收：月中改名 → 当月合计 = 两段之和。"""
        self.ts(date(2026, 10, 5), name="Anna Alt")
        self.emp.name = "Anna Neu"
        self.db.commit()
        self.ts(date(2026, 10, 20), name="Anna Neu")
        for _ in range(2):   # regenerating never overwrites one part with the other
            S.generate_employee_settlements(period=PERIOD, overwrite=False, user=self.admin, db=self.db)
        rows = self.db.scalars(select(EmployeeSettlement)).all()
        self.assertEqual([(r.emp_name, r.timesheet_count, r.gross_pay) for r in rows], [("Anna Neu", 2, 240.0)])

    def test_employer_change_mid_month_gives_two_rows_each_with_its_own_total(self):
        """验收：月中换雇主 → 两行，各自合计正确。"""
        yb = LegalEntity(code="YB", name="Yuan Bo GmbH", status="active")
        r579 = LegalEntity(code="R579", name="Rental 579 GmbH", status="active")
        self.db.add_all([yb, r579])
        self.db.flush()
        self.db.add_all([
            EmployeeContract(employee_id=self.emp.id, contract_no="V1", contract_type="unbefristet", start_date=date(2026, 1, 1),
                             end_date=date(2026, 10, 15), status="ended", employer_entity_id=yb.id),
            EmployeeContract(employee_id=self.emp.id, contract_no="V2", contract_type="unbefristet", start_date=date(2026, 10, 16),
                             status="active", employer_entity_id=r579.id),
        ])
        self.db.commit()
        self.ts(date(2026, 10, 5))
        self.ts(date(2026, 10, 6))
        self.ts(date(2026, 10, 20))
        for _ in range(2):
            S.generate_employee_settlements(period=PERIOD, overwrite=False, user=self.admin, db=self.db)
        rows = {r.entity_id: (r.timesheet_count, r.gross_pay)
                for r in self.db.scalars(select(EmployeeSettlement)).all()}
        self.assertEqual(rows, {yb.id: (2, 240.0), r579.id: (1, 120.0)})

    def test_settlement_pays_client_pending_rows_and_holds_unconfirmed_pieces(self):
        a = self.ts(date(2026, 10, 5))
        self.case(a, client="pending")
        self.ts(date(2026, 10, 6), stype="piece", pieces=10, piece_rate=1.0)   # no quantity confirmation yet
        S.generate_employee_settlements(period=PERIOD, overwrite=False, user=self.admin, db=self.db)
        rows = [(r.settlement_type, r.gross_pay) for r in self.db.scalars(select(EmployeeSettlement)).all()]
        self.assertEqual(rows, [("hourly", 120.0)])

    def test_legacy_settlement_without_company_is_taken_over_not_doubled(self):
        yb = LegalEntity(code="YB", name="Yuan Bo GmbH", status="active")
        self.db.add(yb)
        self.db.flush()
        self.emp.entity_id = yb.id
        self.db.add(EmployeeSettlement(settle_no="ES-OLD", period=PERIOD, employee_id=self.emp.id, emp_no="E1", emp_name="Anna",
                                       warehouse_code="W1", biz_line="渊博", settlement_type="hourly", status="confirmed",
                                       gross_pay=120.0))
        self.db.commit()
        self.ts(date(2026, 10, 5))
        S.generate_employee_settlements(period=PERIOD, overwrite=False, user=self.admin, db=self.db)
        self.assertEqual(len(self.db.scalars(select(EmployeeSettlement)).all()), 1)


if __name__ == "__main__":
    unittest.main()
