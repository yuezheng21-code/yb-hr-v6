"""Phase-0 batch-1 fix round, pay lane (checker findings money-1, -2, -4, -6, -7, -8, -11 and people-5).
Every test here failed on 3e40d31 and passes after the fix (money-5 is the UI: frontend/src/pages/PayrollMonth.jsx)."""
import json
from datetime import date, datetime
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import select

from backend.models.clock import ClockEvent
from backend.models.container import ContainerRecord
from backend.models.employee import Employee
from backend.models.group import LegalEntity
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
from backend.routers import verifications as V
from backend.schemas.verification import EmployerDecisionIn
from backend.services import pay_gate
from backend.services.verification_cases import ensure_timesheet_verification_cases
from backend.tests.test_pay_gate import PERIOD, PayGateFixture

BERLIN = ZoneInfo("Europe/Berlin")


class Helpers(PayGateFixture):
    def payable(self):
        return set(self.db.scalars(select(Timesheet.id).where(pay_gate.pay_verified_condition())).all())

    def piece_case(self, t):
        ensure_timesheet_verification_cases(self.db, t, created_by=self.admin.id)
        self.db.commit()
        return self.db.scalar(select(VerificationCase).where(
            VerificationCase.reference_id == t.id, VerificationCase.kind == "piece")
            .order_by(VerificationCase.revision_no.desc()))

    def decide(self, case, decision="resolve", payload=None, comment="现场点数和记录一致"):
        # F-M1: the office (admin, fin) decides a piece case only when the row's source is complete — the row gets the
        # job record of its pieces and the clock-in of its day first (as on a real site)
        self.give_source(self.db.get(Timesheet, case.reference_id))
        V.employer_decision(case.id, EmployerDecisionIn(decision=decision, payload=payload or {}, comment=comment),
                            self.admin, self.db)

    def give_source(self, t):
        emp = self.db.get(Employee, t.employee_id)
        if not self.db.scalar(select(OperationLog.id).where(OperationLog.employee_id == t.employee_id,
                                                            OperationLog.work_date == t.work_date).limit(1)):
            self.op(t.work_date, qty=float(t.pieces or 0), emp=emp)
        if not self.db.scalar(select(ClockEvent.id).where(ClockEvent.employee_id == t.employee_id,
                                                          ClockEvent.work_date == t.work_date).limit(1)):
            self.clock(t.work_date, emp=emp)

    def fin_employee(self, username="fin2", emp_no="F2"):
        u = User(username=username, password_hash="x", display_name=f"Fin {emp_no}", role="fin")
        self.db.add(u)
        self.db.flush()
        e = Employee(emp_no=emp_no, name=f"Fin {emp_no}", hourly_rate=15, status="active", source_type="own", user_id=u.id)
        self.db.add(e)
        self.db.commit()
        return u, e


# ── money-1: our employer decision in the verification ledger is our quantity confirmation ─────────────────────────────
class LedgerConfirmationTests(Helpers):
    def test_employer_resolved_piece_case_pays_the_row_without_a_pay_quantity_confirmation(self):
        day = date(2026, 10, 7)
        t = self.ts(day, stype="piece", pieces=200, piece_rate=0.5)
        self.assertNotIn(t.id, self.payable())
        self.decide(self.piece_case(t))
        self.assertIn(t.id, self.payable())
        out = F.generate_payslips(PERIOD, self.fin, self.db)
        self.assertIn(t.id, self.slip_ids())
        self.assertEqual(out["unverified_timesheets"], 0)
        self.assertEqual(self.db.scalars(select(PayQuantityConfirmation)).all(), [])
        self.assertEqual(pay_gate.pending_quantity_rows(self.db, date(2026, 10, 31)), [])
        self.assertEqual(F.payroll_backlog("2026-11", self.fin, self.db)["quantity_unconfirmed"], [])

    def test_only_a_decision_at_the_rows_quantity_on_the_latest_revision_counts(self):
        a = self.ts(date(2026, 10, 7), stype="piece", pieces=100, piece_rate=0.5)
        self.decide(self.piece_case(a), payload={"payable_qty": 60}, comment="系统重复记了 40 件")
        self.assertNotIn(a.id, self.payable())   # our side decided 60, the row still says 100: not paid at 100
        b = self.ts(date(2026, 10, 8), stype="piece", pieces=80, piece_rate=0.5)
        self.decide(self.piece_case(b), payload={"payable_qty": 80})
        self.assertIn(b.id, self.payable())
        b.pieces, b.amount_piece, b.amount_total = 95, 47.5, 47.5   # changed after the decision: new revision, pending
        self.db.commit()
        self.piece_case(b)
        self.assertNotIn(b.id, self.payable())

    def test_client_side_of_the_case_is_never_read(self):
        t = self.ts(date(2026, 10, 9), stype="piece", pieces=50, piece_rate=1.0)
        case = self.piece_case(t)
        case.employer_status, case.client_status, case.status = "confirmed", "disputed", "disputed"
        case.employer_user_id = self.admin.id   # who decided our side (R-M1: a site or finance user, not the worker)
        self.db.commit()
        self.assertIn(t.id, self.payable())
        case.employer_status, case.client_status, case.status = "pending", "confirmed", "pending"
        self.db.commit()
        self.assertNotIn(t.id, self.payable())

    def test_hourly_kpi_row_with_pieces_decided_in_the_ledger_is_paid(self):
        t = self.ts(date(2026, 10, 12), stype="hourly_kpi", pieces=40)
        self.assertTrue(pay_gate.is_quantity_row(t))
        self.assertNotIn(t.id, self.payable())
        self.decide(self.piece_case(t))
        F.generate_payslips(PERIOD, self.fin, self.db)
        self.assertIn(t.id, self.slip_ids())


# ── money-7: informational pieces on an hourly row ────────────────────────────────────────────────────────────────────
class InformationalPiecesTests(Helpers):
    def test_hourly_row_with_pieces_but_no_piece_pay_is_a_time_row(self):
        day = date(2026, 10, 8)
        t = self.ts(day, stype="hourly", pieces=30)
        self.assertFalse(pay_gate.is_quantity_row(t))
        self.assertEqual(pay_gate.pending_quantity_rows(self.db, date(2026, 10, 31)), [])
        F.generate_payslips(PERIOD, self.fin, self.db)
        self.assertIn(t.id, self.slip_ids())
        self.assertEqual(F.payroll_cutoff_confirm(PERIOD, None, self.fin, self.db)["incomplete"], [])

    def test_hourly_row_with_piece_pay_still_needs_the_quantity(self):
        t = self.ts(date(2026, 10, 8), stype="hourly", pieces=30)
        t.amount_piece, t.amount_total = 15.0, float(t.amount_total) + 15.0
        self.db.commit()
        self.assertTrue(pay_gate.is_quantity_row(t))
        self.assertNotIn(t.id, self.payable())


# ── money-8: container number compared the same way everywhere ────────────────────────────────────────────────────────
class ContainerNumberTests(Helpers):
    def test_container_row_with_lower_case_number_is_auto_confirmed_by_the_approved_record(self):
        day = date(2026, 10, 13)
        self.db.add(ContainerRecord(cn_no="CN1", container_no="MSKU1234567", work_date=day, warehouse_code="W1",
                                    approval_status="wh_approved", group_size=1, group_pay=80.0,
                                    worker_ids=json.dumps([self.emp.id])))
        self.db.commit()
        t = self.ts(day, stype="container", container_no=" msku1234567")
        F.generate_payslips(PERIOD, self.fin, self.db)
        self.assertIn(t.id, self.slip_ids())


# ── money-4: the cutoff never pays more than the source holds ─────────────────────────────────────────────────────────
class CutoffAgainstSourceTests(Helpers):
    def test_row_with_more_pieces_than_the_job_records_is_incomplete_not_paid(self):
        day = date(2026, 10, 7)
        t = self.ts(day, stype="piece", pieces=5000, piece_rate=0.5)
        self.op(day, qty=1)
        self.clock(day)
        res = F.payroll_cutoff_confirm(PERIOD, None, self.fin, self.db)
        self.assertEqual(res["confirmed"], [])
        self.assertEqual(len(res["incomplete"]), 1)
        self.assertTrue(res["incomplete"][0]["gaps"][0].startswith("数量高于作业记录"))
        F.generate_payslips(PERIOD, self.fin, self.db)
        self.assertNotIn(t.id, self.slip_ids())
        self.assertEqual(self.db.get(Timesheet, t.id).approval_status, "booked")   # kept, still listed
        self.assertEqual([r["ts_no"] for r in F.payroll_pay_gate(PERIOD, self.fin, self.db)["quantity_pending"]], [t.ts_no])

    def test_job_records_of_the_day_and_site_are_summed_and_shared_by_the_days_rows(self):
        day = date(2026, 10, 7)
        t = self.ts(day, stype="piece", pieces=300, piece_rate=0.5)
        self.op(day, qty=200)
        self.op(day, qty=100)
        self.clock(day)
        self.assertEqual(pay_gate.source_gaps(self.db, [t])[t.id], [])
        second = self.ts(day, stype="piece", pieces=50, piece_rate=0.5)   # 350 pieces against 300 recorded
        gaps = pay_gate.source_gaps(self.db, [t, second])
        self.assertTrue(gaps[t.id] and gaps[t.id][0].startswith("数量高于作业记录"))
        self.assertTrue(gaps[second.id] and gaps[second.id][0].startswith("数量高于作业记录"))

    def test_job_records_at_another_site_do_not_cover_the_row(self):
        day = date(2026, 10, 7)
        t = self.ts(day, stype="piece", pieces=100, piece_rate=0.5)
        self.op(day, qty=500)
        self.db.scalar(select(OperationLog)).warehouse_code = "W9"
        self.db.commit()
        self.clock(day)
        self.assertTrue(pay_gate.source_gaps(self.db, [t])[t.id][0].startswith("数量高于作业记录"))

    def test_container_row_above_its_share_or_not_on_the_crew_is_incomplete(self):
        day = date(2026, 10, 14)
        other = Employee(emp_no="E2", name="Ben", hourly_rate=15, status="active", source_type="own")
        self.db.add(other)
        self.db.flush()
        self.db.add(ContainerRecord(cn_no="CN2", container_no="TGHU7654321", work_date=day, warehouse_code="W1",
                                    approval_status="pending", group_size=2, group_pay=100.0,
                                    worker_ids=json.dumps([self.emp.id, other.id])))
        self.db.commit()
        self.clock(day)
        t = self.ts(day, stype="container", container_no="TGHU7654321")   # 80 € against a share of 50 €
        self.assertTrue(pay_gate.source_gaps(self.db, [t])[t.id][0].startswith("金额高于柜记录的分摊"))
        self.assertEqual(F.payroll_cutoff_confirm(PERIOD, None, self.fin, self.db)["confirmed"], [])
        t.amount_hourly = t.amount_total = 50.0
        self.db.commit()
        self.assertEqual(pay_gate.source_gaps(self.db, [t])[t.id], [])
        stranger = Employee(emp_no="E3", name="Cem", hourly_rate=15, status="active", source_type="own")
        self.db.add(stranger)
        self.db.commit()
        self.clock(day, emp=stranger)
        s = self.ts(day, stranger, stype="container", container_no="TGHU7654321")
        s.amount_hourly = s.amount_total = 50.0
        self.db.commit()
        self.assertIn("柜记录的人员名单里没有这个人", pay_gate.source_gaps(self.db, [s])[s.id])


# ── money-2: the one-time back pay never loses a row ──────────────────────────────────────────────────────────────────
class BacklogReleaseTests(Helpers):
    def test_release_refused_while_an_affected_payslip_of_the_month_is_issued(self):
        self.ts(date(2026, 5, 11))
        self.ts(date(2026, 10, 5))
        F.generate_payslips(PERIOD, self.fin, self.db)
        self.slip().status = "issued"
        self.db.commit()
        with self.assertRaises(HTTPException) as ctx:
            F.release_payroll_backlog(PERIOD, self.fin, self.db)
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(ctx.exception.detail["code"], "payslip_issued")
        self.assertIn("签发", ctx.exception.detail["message"])
        self.assertIsNone(self.db.scalar(select(PayrollBacklogRelease)))
        res = F.release_payroll_backlog("2026-11", self.fin, self.db)   # the next open month takes it
        self.assertEqual(res["rows"], 1)

    def test_complete_old_piece_rows_are_cutoff_confirmed_first_then_released(self):
        day = date(2026, 5, 12)
        self.ts(date(2026, 5, 11))
        piece = self.ts(day, stype="piece", pieces=100, piece_rate=0.5)
        self.op(day, qty=100)
        self.clock(day)
        with self.assertRaises(HTTPException) as ctx:
            F.release_payroll_backlog(PERIOD, self.fin, self.db)
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(ctx.exception.detail["code"], "cutoff_confirm_first")
        self.assertEqual([r["ts_no"] for r in ctx.exception.detail["rows"]], [piece.ts_no])
        self.assertIn("截止日确认", ctx.exception.detail["message"])
        F.payroll_cutoff_confirm(PERIOD, None, self.fin, self.db)
        res = F.release_payroll_backlog(PERIOD, self.fin, self.db)
        self.assertEqual(res["rows"], 2)
        out = F.generate_payslips(PERIOD, self.fin, self.db)
        self.assertIn(piece.id, self.slip_ids())
        self.assertEqual(out["too_old_unpaid"], 0)

    def test_released_row_not_paid_in_the_release_month_carries_forward_until_paid(self):
        old = self.ts(date(2026, 5, 11))
        self.ts(date(2026, 10, 5))
        F.generate_payslips(PERIOD, self.fin, self.db)      # the draft was cut before the release
        F.release_payroll_backlog(PERIOD, self.fin, self.db)
        self.slip().status = "issued"                         # issued without regenerating
        self.db.commit()
        F.close_payroll(PERIOD, self.fin, self.db)
        self.assertIsNone(self.db.get(Timesheet, old.id).paid_period)
        nov = F.generate_payslips("2026-11", self.fin, self.db)
        self.assertIn(old.id, self.slip_ids("2026-11"))
        self.assertEqual(nov["too_old_unpaid"], 0)
        self.assertEqual(nov["backlog_rows"], 1)
        labels = [e["label"] for e in json.loads(self.slip("2026-11").earnings)]
        self.assertTrue(any(lb.startswith("Nachzahlung 05/2026") for lb in labels))
        F.close_payroll("2026-11", self.fin, self.db)
        self.assertEqual(self.db.get(Timesheet, old.id).paid_period, "2026-11")
        F.generate_payslips("2026-12", self.fin, self.db)
        self.assertNotIn(old.id, self.slip_ids("2026-12"))   # paid once, never again

    def test_incomplete_old_piece_row_waits_with_the_release_and_is_paid_once_confirmed(self):
        self.ts(date(2026, 5, 11))
        piece = self.ts(date(2026, 5, 12), stype="piece", pieces=100, piece_rate=0.5)   # no job record: incomplete
        report = F.payroll_backlog(PERIOD, self.fin, self.db)
        self.assertEqual([(r["ts_no"], r["complete"]) for r in report["quantity_unconfirmed"]], [(piece.ts_no, False)])
        res = F.release_payroll_backlog(PERIOD, self.fin, self.db)
        self.assertEqual([r["ts_no"] for r in res["waiting"]], [piece.ts_no])
        msg = self.db.scalar(select(SystemMessage).where(SystemMessage.recipient == "w1"))
        self.assertIn("还在等我们核对数量", msg.body)
        F.generate_payslips(PERIOD, self.fin, self.db)
        self.assertNotIn(piece.id, self.slip_ids())
        F.close_payroll(PERIOD, self.fin, self.db)
        F.confirm_pay_quantities(F.QuantityConfirmIn(timesheet_ids=[piece.id], note="补了作业单"), self.admin, self.db)
        nov = F.generate_payslips("2026-11", self.fin, self.db)
        self.assertIn(piece.id, self.slip_ids("2026-11"))
        self.assertEqual(nov["too_old_unpaid"], 0)
        self.assertEqual(F.payroll_backlog("2026-11", self.fin, self.db)["release"]["waiting"], 1)


# ── money-6: a confirmed settlement without a company is never doubled ────────────────────────────────────────────────
class LegacySettlementTests(Helpers):
    def employer_change(self):
        yb = LegalEntity(code="YB", name="Yuan Bo GmbH", status="active")
        r579 = LegalEntity(code="R579", name="Rental 579 GmbH", status="active")
        self.db.add_all([yb, r579])
        self.db.flush()
        self.db.add_all([
            EmployeeContract(employee_id=self.emp.id, contract_no="V1", contract_type="unbefristet", start_date=date(2026, 1, 1),
                             end_date=date(2026, 10, 15), status="ended", employer_entity_id=yb.id),
            EmployeeContract(employee_id=self.emp.id, contract_no="V2", contract_type="unbefristet", start_date=date(2026, 10, 16),
                             status="active", employer_entity_id=r579.id)])
        for d in (5, 6, 20):
            self.ts(date(2026, 10, d))
        return yb, r579

    def legacy(self, status):
        self.db.add(EmployeeSettlement(settle_no="ES-OLD", period=PERIOD, employee_id=self.emp.id, emp_no="E1",
                                       emp_name="Anna", warehouse_code="W1", biz_line="渊博", settlement_type="hourly",
                                       status=status, timesheet_count=3, gross_pay=360.0))
        self.db.commit()

    def test_confirmed_legacy_row_blocks_new_rows_for_every_employer_and_asks_for_a_correction(self):
        self.employer_change()
        self.legacy("confirmed")
        out = S.generate_employee_settlements(period=PERIOD, overwrite=False, user=self.admin, db=self.db)
        rows = self.db.scalars(select(EmployeeSettlement)).all()
        self.assertEqual([(r.settle_no, r.entity_id, r.gross_pay) for r in rows], [("ES-OLD", None, 360.0)])
        self.assertEqual(out["generated"], 0)
        self.assertEqual(len(out["notes"]), 1)
        self.assertIn("ES-OLD", out["notes"][0])
        self.assertIn("更正", out["notes"][0])

    def test_draft_legacy_row_is_taken_over_by_one_employer_and_the_month_adds_up(self):
        yb, r579 = self.employer_change()
        self.legacy("draft")
        S.generate_employee_settlements(period=PERIOD, overwrite=False, user=self.admin, db=self.db)
        rows = {r.entity_id: (r.settle_no, r.gross_pay) for r in self.db.scalars(select(EmployeeSettlement)).all()}
        self.assertEqual(rows[yb.id], ("ES-OLD", 240.0))
        self.assertEqual(rows[r579.id][1], 120.0)
        self.assertEqual(sum(v[1] for v in rows.values()), 360.0)


# ── money-11: four-eyes on finance's own rows ─────────────────────────────────────────────────────────────────────────
class FourEyesTests(Helpers):
    def test_finance_user_cannot_cutoff_confirm_or_review_their_own_row(self):
        fin2, mine = self.fin_employee()
        day = date(2026, 10, 12)
        t = self.ts(day, mine, stype="piece", pieces=10, piece_rate=1.0)
        self.op(day, qty=10, emp=mine)
        self.clock(day, emp=mine)
        res = F.payroll_cutoff_confirm(PERIOD, None, fin2, self.db)
        self.assertEqual(res["confirmed"], [])
        self.assertEqual([r["ts_no"] for r in res["own_rows"]], [t.ts_no])
        self.assertIn("四眼", res["own_rows"][0]["reason"])
        self.assertEqual(self.db.scalars(select(PayQuantityConfirmation)).all(), [])
        res = F.payroll_cutoff_confirm(PERIOD, None, self.fin, self.db)   # another finance user does it
        cid = res["confirmed"][0]["confirmation_id"]
        with self.assertRaises(HTTPException) as ctx:
            F.review_cutoff_confirmation(cid, F.CutoffReviewIn(result="ok"), fin2, self.db)
        self.assertEqual(ctx.exception.status_code, 403)
        self.assertTrue(self.db.get(PayQuantityConfirmation, cid).needs_review)
        F.review_cutoff_confirmation(cid, F.CutoffReviewIn(result="ok"), self.fin, self.db)
        self.assertFalse(self.db.get(PayQuantityConfirmation, cid).needs_review)


# ── people-5: shifts without a clock-out before the payroll close ─────────────────────────────────────────────────────
class MissingClockOutTests(Helpers):
    @staticmethod
    def open_ins(*args, **kw):
        from backend.services.open_shifts import open_clock_ins_missing_out   # new in this fix round
        return open_clock_ins_missing_out(*args, **kw)

    def add_in(self, day, at, emp=None, warehouse="W1"):
        emp = emp or self.emp
        e = ClockEvent(employee_id=emp.id, emp_name=emp.name, work_date=day, clock_type="in", clock_time=at,
                       warehouse_code=warehouse)
        self.db.add(e)
        self.db.commit()
        return e

    def test_open_clock_ins_older_than_16_hours_are_listed_and_shown_in_the_overview(self):
        self.clock(date(2026, 10, 19))                                  # a complete shift
        stale = self.add_in(date(2026, 10, 20), "22:00:00")              # never clocked out
        self.add_in(date(2026, 10, 21), "06:00:00")                      # corrected by hand: a timesheet that day
        self.ts(date(2026, 10, 21))
        recent = self.add_in(date(2026, 10, 31), "20:00:00")             # still within 16 h at `now`
        now = datetime(2026, 11, 1, 6, 0, tzinfo=BERLIN)
        got = self.open_ins(self.db, PERIOD, now=now)
        self.assertEqual([(r["employee_id"], r["emp_no"], r["name"], r["warehouse_code"], r["clock_in_at"]) for r in got],
                         [(self.emp.id, "E1", "Anna", "W1", "2026-10-20T22:00")])
        self.assertEqual(got[0]["clock_event_id"], stale.id)
        later = self.open_ins(self.db, PERIOD, now=datetime(2026, 11, 2, 6, 0, tzinfo=BERLIN))
        self.assertEqual([r["clock_event_id"] for r in later], [stale.id, recent.id])
        from unittest import mock
        from backend.services import open_shifts
        with mock.patch.object(open_shifts, "_now", lambda: datetime(2026, 11, 2, 6, 0, tzinfo=BERLIN)):
            ov = F.payroll_overview(PERIOD, self.fin, self.db)   # both are open > 16 h by then
        self.assertEqual(ov["missing_clock_out_count"], 2)
        self.assertEqual([r["clock_event_id"] for r in ov["missing_clock_out"]], [stale.id, recent.id])
        F.generate_payslips(PERIOD, self.fin, self.db)
        F.close_payroll(PERIOD, self.fin, self.db)   # a warning, never a block

    def test_a_second_clock_in_leaves_the_first_one_open(self):
        self.add_in(date(2026, 10, 20), "08:00:00")
        self.add_in(date(2026, 10, 20), "13:00:00")
        self.db.add(ClockEvent(employee_id=self.emp.id, emp_name="Anna", work_date=date(2026, 10, 20), clock_type="out",
                               clock_time="17:00:00", warehouse_code="W1"))
        self.db.commit()
        got = self.open_ins(self.db, PERIOD, now=datetime(2026, 11, 1, tzinfo=BERLIN))
        self.assertEqual([r["clock_in_at"] for r in got], ["2026-10-20T08:00"])
