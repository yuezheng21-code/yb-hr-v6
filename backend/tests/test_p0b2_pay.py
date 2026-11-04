"""Phase-0 batch 2, pay lane: 0.16 (PNR interim rule) and the recheck findings R-M1 … R-M9 of the batch-1 fix round.
Every finding test failed on 16d3799 and passes after the fix (R-M5 documents a rule, no fix: it passes on both).
One test per acceptance line of 0.16 (docs/实施总计划_打卡人员与WMS.md §3.1): 换过雇主的人，重新导出旧月份 → 就绪检查报出这个人，
确认前不能导出."""
import json
from datetime import date
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import select

from backend.models.audit_log import AuditLog
from backend.models.container import ContainerRecord
from backend.models.employee import Employee
from backend.models.group import LegalEntity
from backend.models.message import SystemMessage
from backend.models.pay_gate import PayQuantityConfirmation, PayrollBacklogRelease, PayrollPnrConfirmation
from backend.models.personnel import EmployeeContract
from backend.models.settlement import EmployeeSettlement
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.routers import finance as F
from backend.routers import settlements as S
from backend.routers import verifications as V
from backend.schemas.verification import EmployerDecisionIn
from backend.services import pay_gate
from backend.services import payroll_cycle as P
from backend.tests.test_pay_gate import PERIOD, PayGateFixture
from backend.tests.test_pay_gate_fixes import Helpers

ROOT = Path(__file__).resolve().parents[2]
SITE_ROLES = {"wh", "mgr", "warehouse_manager", "team_leader", "regional_manager"}   # on site (admin is not)
# the gap texts finance and the site read on the 工资闸门 tab (services/pay_gate.source_gaps)
ABOVE_JOBS = "数量高于作业记录"
ABOVE_SHARE = "金额高于柜记录的分摊"
NOT_ON_CREW = "柜记录的人员名单里没有这个人"
PIECES_ON_CONTAINER = "计件行只挂在柜记录上，柜记录没有件数，截止日核对不了：请现场确认数量"


class Base(Helpers):
    def staff(self, role, username, emp_no):
        """A staff account of this role that is also one of our employees."""
        u = User(username=username, password_hash="x", display_name=f"{role} {emp_no}", role=role)
        self.db.add(u)
        self.db.flush()
        e = Employee(emp_no=emp_no, name=f"{role} {emp_no}", hourly_rate=15, status="active", source_type="own",
                     user_id=u.id, primary_warehouse="W1")
        self.db.add(e)
        self.db.commit()
        return u, e

    def user(self, role, username):
        """A staff account; a site account is bound to warehouse W1 (the site of the fixture's rows)."""
        from backend.models.warehouse import Warehouse
        if role in SITE_ROLES and not self.db.scalar(select(Warehouse).where(Warehouse.code == "W1")):
            self.db.add(Warehouse(code="W1", name="Lager 1"))
        u = User(username=username, password_hash="x", display_name=username, role=role,
                 bound_warehouse="W1" if role in SITE_ROLES else None)
        self.db.add(u)
        self.db.commit()
        return u

    def decide_as(self, user, case, decision="resolve", comment="现场点数和记录一致"):
        return V.employer_decision(case.id, EmployerDecisionIn(decision=decision, payload={}, comment=comment), user, self.db)


# ── R-M1: our employer decision in the ledger — four-eyes and whose decision counts ───────────────────────────────────
class LedgerFourEyesTests(Base):
    def test_employer_decision_on_own_case_is_refused_and_the_row_is_not_paid(self):
        u, e = self.staff("fin", "fin_own", "SF")
        t = self.ts(date(2026, 10, 7), e, stype="piece", pieces=500, piece_rate=1.0)
        case = self.piece_case(t)
        with self.assertRaises(HTTPException) as ctx:
            self.decide_as(u, case)
        self.assertEqual(ctx.exception.status_code, 403)
        self.assertIn("四眼", ctx.exception.detail)
        self.db.refresh(case)
        self.assertEqual(case.employer_status, "pending")
        self.assertNotIn(t.id, self.payable())
        F.generate_payslips(PERIOD, self.fin, self.db)
        # 0.1b floor pay first: the unconfirmed row pays only its floor (8 h × the minimum), never its 500 pieces
        s = self.slip(emp=e)
        self.assertNotIn(t.id, set(json.loads(s.timesheet_ids or "[]")))
        self.assertEqual(s.gross, 111.2)

    def test_own_decision_already_in_the_ledger_never_counts_another_finance_decision_does(self):
        u, e = self.staff("mgr", "mgr_own", "SM")
        t = self.ts(date(2026, 10, 7), e, stype="piece", pieces=500, piece_rate=1.0)
        self.give_source(t)   # F-M1: finance decides only a row whose source is complete
        case = self.piece_case(t)
        # a decision recorded by the row's own employee (before the refusal existed)
        case.employer_status, case.employer_decision, case.employer_user_id, case.status = "resolved", "resolve", u.id, "closed"
        self.db.commit()
        self.assertNotIn(t.id, self.payable())
        case.employer_status, case.employer_user_id, case.status = "pending", None, "pending"
        self.db.commit()
        other = self.user("fin", "fin_other")
        self.decide_as(other, case)
        self.assertIn(t.id, self.payable())

    def test_hr_decision_closes_the_case_but_the_pay_side_waits_for_site_or_cutoff(self):
        hr = self.user("hr", "hr1")
        day = date(2026, 10, 8)
        t = self.ts(day, stype="piece", pieces=100, piece_rate=0.5)
        self.decide_as(hr, self.piece_case(t))
        self.assertNotIn(t.id, self.payable())
        self.assertEqual([r.id for r in pay_gate.pending_quantity_rows(self.db, date(2026, 10, 31))], [t.id])
        self.op(day, qty=100)
        self.clock(day)
        res = F.payroll_cutoff_confirm(PERIOD, None, self.fin, self.db)   # the cutoff checks the source and pays it
        self.assertEqual([r["ts_no"] for r in res["confirmed"]], [t.ts_no])
        self.assertIn(t.id, self.payable())


# ── R-M2: the site route is for the site; finance uses the cutoff ─────────────────────────────────────────────────────
class SiteRouteTests(Base):
    def row_above_its_source(self):
        day = date(2026, 10, 7)
        t = self.ts(day, stype="piece", pieces=5000, piece_rate=0.5)
        self.op(day, qty=1)
        self.clock(day)
        return t

    def test_finance_cannot_site_confirm_a_row_above_its_source(self):
        t = self.row_above_its_source()
        cut = F.payroll_cutoff_confirm(PERIOD, None, self.fin, self.db)
        self.assertTrue(cut["incomplete"][0]["gaps"][0].startswith(ABOVE_JOBS))
        gate = F.payroll_pay_gate(PERIOD, self.fin, self.db)
        with self.assertRaises(HTTPException) as ctx:
            F.confirm_pay_quantities(F.QuantityConfirmIn(timesheet_ids=[x["id"] for x in gate["quantity_pending"]]),
                                     self.fin, self.db)
        self.assertEqual(ctx.exception.status_code, 403)
        self.assertIn("截止日确认", ctx.exception.detail)
        self.assertIsNone(self.db.scalar(select(PayQuantityConfirmation)))
        F.generate_payslips(PERIOD, self.fin, self.db)
        self.assertNotIn(t.id, self.slip_ids())

    def test_admin_site_confirmation_refuses_rows_above_the_source_and_is_reviewed_later(self):
        t = self.row_above_its_source()
        r = F.confirm_pay_quantities(F.QuantityConfirmIn(timesheet_ids=[t.id]), self.admin, self.db)
        self.assertEqual(r["confirmed"], [])
        self.assertTrue(r["skipped"][0]["reason"].startswith(ABOVE_JOBS))
        self.assertNotIn(t.id, self.payable())
        unlinked = self.ts(date(2026, 10, 9), stype="piece", pieces=10, piece_rate=1.0)   # no job record: not above
        r = F.confirm_pay_quantities(F.QuantityConfirmIn(timesheet_ids=[unlinked.id]), self.admin, self.db)
        self.assertEqual([x["ts_no"] for x in r["confirmed"]], [unlinked.ts_no])
        c = self.db.scalar(select(PayQuantityConfirmation).where(PayQuantityConfirmation.timesheet_id == unlinked.id))
        self.assertTrue(c.needs_review)   # an office confirmation gets the later review

    def test_site_lead_confirms_what_was_counted_on_site(self):
        t = self.row_above_its_source()
        lead = self.user("team_leader", "vl1")
        r = F.confirm_pay_quantities(F.QuantityConfirmIn(timesheet_ids=[t.id], note="组长点数"), lead, self.db)
        self.assertEqual([x["ts_no"] for x in r["confirmed"]], [t.ts_no])
        c = self.db.scalar(select(PayQuantityConfirmation).where(PayQuantityConfirmation.timesheet_id == t.id))
        self.assertFalse(c.needs_review)
        self.assertIn(t.id, self.payable())

    def test_payroll_page_shows_site_confirmation_only_to_site_roles_and_select_all_takes_complete_rows(self):
        src = (ROOT / "frontend/src/pages/PayrollMonth.jsx").read_text(encoding="utf-8")
        self.assertIn("const SITE_QTY_ROLES = ['admin', 'wh', 'mgr', 'warehouse_manager', 'team_leader', 'regional_manager'];", src)
        self.assertEqual(sorted(pay_gate.SITE_QTY_ROLES),
                         sorted(['admin', 'wh', 'mgr', 'warehouse_manager', 'team_leader', 'regional_manager']))
        self.assertIn("{canSite && <button", src)
        self.assertIn("const selectable = pending.filter(r => r.complete);", src)
        self.assertIn("Object.fromEntries(selectable.map(", src)
        self.assertNotIn("Object.fromEntries(pending.map(", src)
        self.assertIn("<ProcessGuide", src)   # the flow block stays


# ── R-M3: the container auto path never pays above the share ──────────────────────────────────────────────────────────
class ContainerAutoPathTests(Base):
    def record(self, day, workers, group_pay=80.0, no="MSKU1234567", raw=None):
        self.db.add(ContainerRecord(cn_no=f"CN{no}{day.day}", container_no=no, work_date=day, warehouse_code="W1",
                                    approval_status="wh_approved", group_size=len(workers), group_pay=group_pay,
                                    worker_ids=raw if raw is not None else json.dumps(workers)))
        self.db.commit()

    def test_two_rows_for_one_share_are_not_auto_paid_and_are_listed(self):
        day = date(2026, 10, 13)
        self.record(day, [self.emp.id])
        a = self.ts(day, stype="container", container_no="MSKU1234567")      # 80 = the share
        b = self.ts(day, stype="container", container_no="msku1234567 ")     # a second row for the same container
        self.assertEqual(self.payable() & {a.id, b.id}, set())
        gaps = pay_gate.source_gaps(self.db, [a, b])
        self.assertTrue(gaps[a.id][0].startswith(ABOVE_SHARE))
        self.assertTrue(gaps[b.id][0].startswith(ABOVE_SHARE))
        F.generate_payslips(PERIOD, self.fin, self.db)
        self.assertEqual(self.slip_ids() & {a.id, b.id}, set())
        b.approval_status = "rejected"   # the duplicate is rejected: the split row is paid again by the record
        self.db.commit()
        self.assertIn(a.id, self.payable())

    def test_split_rows_of_a_crew_are_auto_paid_and_a_stranger_is_not(self):
        day = date(2026, 10, 14)
        ben = Employee(emp_no="E2", name="Ben", hourly_rate=15, status="active", source_type="own")
        cem = Employee(emp_no="E3", name="Cem", hourly_rate=15, status="active", source_type="own")
        self.db.add_all([ben, cem])
        self.db.commit()
        # quoted ids as some imports write them; 100 € for two: 50 € each
        self.record(day, [self.emp.id, ben.id], group_pay=100.0, raw=json.dumps([str(self.emp.id), str(ben.id)]))
        rows = []
        for emp in (self.emp, ben, cem):
            t = self.ts(day, emp, stype="container", container_no="MSKU1234567")
            t.amount_hourly = t.amount_total = 50.0
            rows.append(t)
        self.db.commit()
        self.assertEqual(self.payable() & {t.id for t in rows}, {rows[0].id, rows[1].id})
        self.assertIn(NOT_ON_CREW, pay_gate.source_gaps(self.db, [rows[2]])[rows[2].id])

    def test_row_above_the_share_of_an_approved_record_falls_back_to_the_cutoff(self):
        day = date(2026, 10, 15)
        self.record(day, [self.emp.id], group_pay=60.0)
        t = self.ts(day, stype="container", container_no="MSKU1234567")     # 80 against a share of 60
        self.assertNotIn(t.id, self.payable())
        self.assertEqual([r.id for r in pay_gate.pending_quantity_rows(self.db, date(2026, 10, 31))], [t.id])


# ── R-M4: a piece row linked only to a container record says why the cutoff cannot check it ───────────────────────────
class PieceOnContainerTests(Base):
    def test_explicit_gap_and_the_site_confirms_it(self):
        day = date(2026, 10, 14)
        self.db.add(ContainerRecord(cn_no="CN2", container_no="TGHU7654321", work_date=day, warehouse_code="W1",
                                    approval_status="wh_approved", group_size=1, group_pay=80.0,
                                    worker_ids=json.dumps([self.emp.id])))
        self.db.commit()
        t = self.ts(day, stype="piece", pieces=300, piece_rate=0.2, container_no="TGHU7654321")
        self.clock(day)
        res = F.payroll_cutoff_confirm(PERIOD, None, self.fin, self.db)
        self.assertEqual(res["confirmed"], [])
        self.assertEqual(res["incomplete"][0]["gaps"], [PIECES_ON_CONTAINER])
        lead = self.user("warehouse_manager", "wm1")
        F.confirm_pay_quantities(F.QuantityConfirmIn(timesheet_ids=[t.id]), lead, self.db)
        self.assertIn(t.id, self.payable())

    def test_a_job_record_of_the_day_is_still_compared(self):
        day = date(2026, 10, 15)
        self.db.add(ContainerRecord(cn_no="CN3", container_no="TGHU7654321", work_date=day, warehouse_code="W1",
                                    approval_status="wh_approved", group_size=1, group_pay=80.0,
                                    worker_ids=json.dumps([self.emp.id])))
        self.db.commit()
        t = self.ts(day, stype="piece", pieces=300, piece_rate=0.2, container_no="TGHU7654321")
        self.op(day, qty=100)
        self.clock(day)
        self.assertTrue(pay_gate.source_gaps(self.db, [t])[t.id][0].startswith(ABOVE_JOBS))


# ── R-M5: a quantity confirmation confirms the quantity; the rate is HR's contract decision ───────────────────────────
class LedgerRateTests(Base):
    def test_ledger_confirmed_row_is_paid_at_the_rate_it_carries_after_a_rate_change(self):
        """Documents the rule (no fix): the ledger's piece snapshot holds the quantity, not the rate. A later rate change
        by HR does not need a new quantity confirmation; the row is paid at its current rate."""
        t = self.ts(date(2026, 10, 8), stype="piece", pieces=100, piece_rate=0.5)
        self.decide(self.piece_case(t))
        self.assertIn(t.id, self.payable())
        t.piece_rate, t.amount_piece, t.amount_total = 5.0, 500.0, 500.0
        self.db.commit()
        self.piece_case(t)   # what the timesheet update path does: same quantity, no new revision
        self.assertIn(t.id, self.payable())
        F.generate_payslips(PERIOD, self.fin, self.db)
        self.assertIn(t.id, self.slip_ids())
        self.assertIn("R-M5", pay_gate._ledger_confirmed.__doc__)


# ── R-M6: the release never waits for the releasing user's own rows ───────────────────────────────────────────────────
class ReleaseOwnRowsTests(Base):
    def test_own_complete_old_piece_row_waits_with_the_release_and_another_finance_confirms_it(self):
        u, e = self.staff("fin", "fin_own", "FO")
        day = date(2026, 5, 12)
        hourly = self.ts(date(2026, 5, 11), e)
        piece = self.ts(day, e, stype="piece", pieces=100, piece_rate=0.5)
        self.op(day, emp=e)
        self.clock(day, emp=e)
        report = F.payroll_backlog(PERIOD, u, self.db)
        self.assertEqual(report["quantity_unconfirmed_complete"], 0)
        self.assertTrue(report["quantity_unconfirmed"][0]["own"])
        res = F.release_payroll_backlog(PERIOD, u, self.db)
        self.assertEqual(res["rows"], 1)
        self.assertEqual([r["ts_no"] for r in res["own_waiting"]], [piece.ts_no])
        self.assertIn("四眼", res["own_waiting"][0]["reason"])
        rel = self.db.scalar(select(PayrollBacklogRelease))
        self.assertEqual(json.loads(rel.waiting_ids), [piece.id])
        msg = self.db.scalar(select(SystemMessage).where(SystemMessage.recipient == "fin_own"))
        self.assertIn("你自己的记录", msg.body)
        F.payroll_cutoff_confirm(PERIOD, None, self.fin, self.db)   # another finance user
        F.generate_payslips(PERIOD, self.fin, self.db)
        ids = set(json.loads(self.slip(emp=e).timesheet_ids))
        self.assertEqual(ids, {hourly.id, piece.id})

    def test_cutoff_message_names_own_rows_when_others_still_block(self):
        u, e = self.staff("fin", "fin_own", "FO")
        for emp in (self.emp, e):
            day = date(2026, 5, 12)
            self.ts(date(2026, 5, 11), emp)
            self.ts(day, emp, stype="piece", pieces=100, piece_rate=0.5)
            self.op(day, emp=emp)
            self.clock(day, emp=emp)
        with self.assertRaises(HTTPException) as ctx:
            F.release_payroll_backlog(PERIOD, u, self.db)
        self.assertEqual(ctx.exception.detail["code"], "cutoff_confirm_first")
        self.assertEqual(len(ctx.exception.detail["rows"]), 1)
        self.assertEqual(len(ctx.exception.detail["own_rows"]), 1)
        self.assertIn("你自己的行", ctx.exception.detail["message"])


# ── R-M7: the release takes only rows before the earliest month that is not closed ────────────────────────────────────
class ReleaseIntoNextMonthTests(Base):
    def test_late_row_of_the_open_previous_month_is_a_normal_late_row_not_back_pay(self):
        old = self.ts(date(2026, 5, 11))
        cur = self.ts(date(2026, 10, 5))
        F.generate_payslips(PERIOD, self.fin, self.db)
        self.slip().status = "issued"
        self.db.commit()
        late = self.ts(date(2026, 10, 30))   # booked after the October slip was issued
        report = F.payroll_backlog("2026-11", self.fin, self.db)
        self.assertEqual(report["rows_before"], "2026-10-01")
        rel = F.release_payroll_backlog("2026-11", self.fin, self.db)
        ids = sorted(i for g in rel["groups"] for i in g["timesheet_ids"])
        self.assertEqual(ids, [old.id])
        self.assertEqual(json.loads(self.db.scalar(select(PayrollBacklogRelease)).timesheet_ids), [old.id])
        F.close_payroll(PERIOD, self.fin, self.db)
        F.generate_payslips("2026-11", self.fin, self.db)
        labels = [x["label"] for x in json.loads(self.slip("2026-11").earnings)]
        self.assertTrue(any(lb.startswith("Nachzahlung 05/2026") for lb in labels), labels)
        self.assertTrue(any(lb.startswith("Nachberechnung 10/2026") for lb in labels), labels)
        self.assertFalse(any(lb.startswith("Nachzahlung 10/2026") for lb in labels), labels)
        self.assertEqual(self.slip_ids("2026-11"), {old.id, late.id})
        self.assertNotIn(cur.id, self.slip_ids("2026-11"))

    def test_without_an_open_earlier_month_the_release_month_is_the_limit(self):
        self.assertEqual(pay_gate.release_before(self.db, date(2026, 11, 1)), date(2026, 11, 1))


# ── R-M8: LODAS / Lohn-CSV of an open month never lists rows of another month's issued payslip ────────────────────────
class LodasHeldRowsTests(Base):
    def test_november_export_while_october_is_open_leaves_out_rows_on_the_issued_october_slip(self):
        a = self.ts(date(2026, 10, 5))
        self.ts(date(2026, 10, 6))
        F.generate_payslips(PERIOD, self.fin, self.db)
        self.slip().status = "issued"
        self.db.commit()
        nov = self.ts(date(2026, 11, 3))
        rows, _ = F._payroll_rows(self.db, "2026-11")
        self.assertEqual([(r["pnr"], r["hours"]) for r in rows], [("101", 8.0)])
        csv_text = F.payroll_csv("2026-11", None, self.fin, self.db).body.decode("utf-8")
        self.assertIn("8,00", csv_text)
        self.assertNotIn("24,00", csv_text)
        # the October file still has its own rows (paid on its issued slip)
        self.assertEqual([r["hours"] for r in F._payroll_rows(self.db, PERIOD)[0]], [16.0])
        self.assertTrue(nov.id and a.id)


# ── R-M9: the legacy settlement note only when the month really splits ───────────────────────────────────────────────
class LegacySettlementNoteTests(Base):
    def test_no_note_and_no_new_row_with_one_employer_all_month(self):
        yb = LegalEntity(code="YB", name="Yuan Bo GmbH", status="active")
        self.db.add(yb)
        self.db.flush()
        self.db.add(EmployeeContract(employee_id=self.emp.id, contract_no="V1", contract_type="unbefristet",
                                     start_date=date(2026, 1, 1), status="active", employer_entity_id=yb.id))
        for d in (5, 6, 20):
            self.ts(date(2026, 10, d))
        self.db.add(EmployeeSettlement(settle_no="ES-OLD", period=PERIOD, employee_id=self.emp.id, emp_no="E1",
                                       emp_name="Anna", warehouse_code="W1", biz_line=None, settlement_type="hourly",
                                       status="confirmed", timesheet_count=3, gross_pay=360.0))
        self.db.commit()
        out = S.generate_employee_settlements(period=PERIOD, overwrite=False, user=self.admin, db=self.db)
        self.assertEqual(out["notes"], [])
        self.assertEqual(out["generated"], 0)
        rows = self.db.scalars(select(EmployeeSettlement)).all()
        self.assertEqual([(r.settle_no, r.entity_id, r.status, r.gross_pay) for r in rows],
                         [("ES-OLD", None, "confirmed", 360.0)])

    def test_settlements_page_shows_the_notes(self):
        src = (ROOT / "frontend/src/pages/Settlements.jsx").read_text(encoding="utf-8")
        self.assertIn("setNotes(r.notes || [])", src)
        self.assertIn("notes.map(", src)
        self.assertIn("<ProcessGuide", src)


# ── 0.16: PNR interim rule ────────────────────────────────────────────────────────────────────────────────────────────
class PnrRuleTests(PayGateFixture):
    """Yuan Bo until 31.10., Rental 579 from 01.11. (the file employer today); October closed."""

    def setUp(self):
        super().setUp()
        self.yb = LegalEntity(code="YUANBO", name="Yuan Bo GmbH", short_name="Yuan Bo", datev_mandant_nr="1001", status="active")
        self.r579 = LegalEntity(code="RENTAL579", name="Rental 579 GmbH", short_name="Rental 579", datev_mandant_nr="2002",
                                status="active")
        self.db.add_all([self.yb, self.r579])
        self.db.flush()
        self.emp.join_date = date(2026, 1, 1)
        self.emp.entity_id = self.r579.id
        self.db.add_all([
            EmployeeContract(employee_id=self.emp.id, contract_no="V1", contract_type="unbefristet", start_date=date(2026, 1, 1),
                             end_date=date(2026, 10, 31), status="ended", employer_entity_id=self.yb.id),
            EmployeeContract(employee_id=self.emp.id, contract_no="V2", contract_type="unbefristet", start_date=date(2026, 11, 1),
                             status="active", employer_entity_id=self.r579.id)])
        # a colleague who stayed with Yuan Bo all along: never asked about
        self.stay = Employee(emp_no="E9", name="Bea", hourly_rate=15, status="active", source_type="own", datev_pnr="109",
                             entity_id=self.yb.id, join_date=date(2026, 1, 1))
        self.db.add(self.stay)
        self.db.flush()
        self.db.add(EmployeeContract(employee_id=self.stay.id, contract_no="V9", contract_type="unbefristet",
                                     start_date=date(2026, 1, 1), status="active", employer_entity_id=self.yb.id))
        self.db.commit()
        self.ts(date(2026, 10, 5))
        self.ts(date(2026, 10, 6), self.stay)

    def close_october(self):
        F.generate_payslips(PERIOD, self.fin, self.db)
        F.close_payroll(PERIOD, self.fin, self.db)

    def moves(self, entity_id, period=PERIOD):
        text = F.datev_lodas(period, entity_id, self.fin, self.db).body.decode("cp1252")
        return [x for x in text.splitlines() if x.startswith("10;") and x[3:4].isdigit()]

    def block(self, check, entity_id):
        return next(b for b in check["blocks"] if b["entity"] and b["entity"]["id"] == entity_id)

    def test_acceptance_changed_employer_is_listed_and_the_export_is_refused_until_finance_confirms(self):
        """验收：换过雇主的人，重新导出旧月份 → 就绪检查报出这个人，确认前不能导出。"""
        self.close_october()
        check = F.datev_check(PERIOD, None, self.fin, self.db)
        listed = self.block(check, self.yb.id)["pnr_confirm"]
        self.assertEqual([(x["emp_no"], x["entity"], x["confirmed"]) for x in listed], [("E1", "Yuan Bo", False)])
        self.assertIn("档案上现在的雇主是 Rental 579", listed[0]["reason"])
        self.assertIn("0.16", check["pnr_rule"])
        for export in (lambda: F.datev_lodas(PERIOD, self.yb.id, self.fin, self.db),
                       lambda: F.payroll_csv(PERIOD, self.yb.id, self.fin, self.db)):
            with self.assertRaises(HTTPException) as ctx:
                export()
            self.assertEqual(ctx.exception.status_code, 409)
            self.assertEqual(ctx.exception.detail["code"], "pnr_confirm_first")
            self.assertEqual([x["emp_no"] for x in ctx.exception.detail["people"]], ["E1"])
        # finance confirms the PNR the Yuan Bo Mandant knows this person by (not today's Rental 579 one)
        F.confirm_datev_pnr(F.PnrConfirmIn(period=PERIOD, employee_id=self.emp.id, entity_id=self.yb.id, pnr="555"),
                            self.fin, self.db)
        self.assertEqual(self.moves(self.yb.id), ["10;01/10/2026;109;100;1;8,00;W1;", "10;01/10/2026;555;100;1;8,00;W1;"])
        self.assertIn("555", F.payroll_csv(PERIOD, self.yb.id, self.fin, self.db).body.decode("utf-8"))
        confirmed = self.block(F.datev_check(PERIOD, None, self.fin, self.db), self.yb.id)["pnr_confirm"][0]
        self.assertEqual((confirmed["confirmed"], confirmed["confirmed_pnr"], confirmed["confirmed_by"]), (True, "555", "Fin"))
        audit = self.db.scalar(select(AuditLog).where(AuditLog.action == "datev_pnr_confirmed"))
        self.assertIn("PNR 555", audit.detail)
        self.assertIn("档案上现在 101", audit.detail)

    def test_two_employers_in_the_month_each_company_confirms_its_own(self):
        c1, c2 = self.db.scalars(select(EmployeeContract).where(EmployeeContract.employee_id == self.emp.id)
                                 .order_by(EmployeeContract.id)).all()
        c1.end_date, c2.start_date = date(2026, 10, 15), date(2026, 10, 16)
        self.db.commit()
        self.ts(date(2026, 10, 20))
        self.close_october()
        check = F.datev_check(PERIOD, None, self.fin, self.db)
        for eid in (self.yb.id, self.r579.id):
            (x,) = self.block(check, eid)["pnr_confirm"]
            self.assertIn("当月有两个雇主（Yuan Bo → Rental 579）", x["reason"])
        F.confirm_datev_pnr(F.PnrConfirmIn(period=PERIOD, employee_id=self.emp.id, entity_id=self.r579.id, pnr="101"),
                            self.fin, self.db)
        self.assertEqual(self.moves(self.r579.id), ["10;01/10/2026;101;100;1;8,00;W1;"])
        with self.assertRaises(HTTPException) as ctx:
            self.moves(self.yb.id)
        self.assertEqual(ctx.exception.status_code, 409)

    def test_open_month_and_unchanged_people_are_not_asked(self):
        F.generate_payslips(PERIOD, self.fin, self.db)   # October open
        self.assertEqual(self.block(F.datev_check(PERIOD, None, self.fin, self.db), self.yb.id)["pnr_confirm"], [])
        self.assertEqual(len(self.moves(self.yb.id)), 2)
        F.close_payroll(PERIOD, self.fin, self.db)
        rows, _ = F._payroll_rows(self.db, PERIOD, F._datev_scope(self.db, self.yb.id))
        self.assertEqual([(r["emp_no"], "pnr_check" in r) for r in sorted(rows, key=lambda r: r["emp_no"])],
                         [("E1", True), ("E9", False)])

    def test_confirmation_guards(self):
        body = F.PnrConfirmIn(period=PERIOD, employee_id=self.emp.id, entity_id=self.yb.id, pnr="555")
        with self.assertRaises(HTTPException) as open_month:
            F.confirm_datev_pnr(body, self.fin, self.db)
        self.assertEqual(open_month.exception.status_code, 409)
        self.close_october()
        hr = User(username="hr", password_hash="x", display_name="HR", role="hr")
        self.db.add(hr)
        self.db.commit()
        with self.assertRaises(HTTPException) as not_fin:
            F.confirm_datev_pnr(body, hr, self.db)
        self.assertEqual(not_fin.exception.status_code, 403)
        with self.assertRaises(HTTPException) as not_listed:
            F.confirm_datev_pnr(F.PnrConfirmIn(period=PERIOD, employee_id=self.stay.id, entity_id=self.yb.id, pnr="109"),
                                self.fin, self.db)
        self.assertEqual(not_listed.exception.status_code, 404)
        with self.assertRaises(HTTPException) as taken:
            F.confirm_datev_pnr(F.PnrConfirmIn(period=PERIOD, employee_id=self.emp.id, entity_id=self.yb.id, pnr="109"),
                                self.fin, self.db)
        self.assertEqual(taken.exception.status_code, 409)
        self.assertIn("Bea", taken.exception.detail)
        self.assertIsNone(self.db.scalar(select(PayrollPnrConfirmation)))
        F.confirm_datev_pnr(body, self.fin, self.db)
        F.confirm_datev_pnr(F.PnrConfirmIn(period=PERIOD, employee_id=self.emp.id, entity_id=self.yb.id, pnr="556"),
                            self.fin, self.db)   # corrected: one row, two audit entries
        (c,) = self.db.scalars(select(PayrollPnrConfirmation)).all()
        self.assertEqual((c.pnr, c.file_pnr), ("556", "101"))
        audits = self.db.scalars(select(AuditLog).where(AuditLog.action == "datev_pnr_confirmed")).all()
        self.assertEqual(len(audits), 2)
        self.assertIn("之前确认 555", audits[1].detail)

    def test_readiness_page_lets_finance_confirm_the_pnr(self):
        src = (ROOT / "frontend/src/pages/Finance.jsx").read_text(encoding="utf-8")
        self.assertIn("/datev/pnr-confirm", src)
        self.assertIn("b.pnr_confirm", src)
        self.assertIn("<ProcessGuide", src)


if __name__ == "__main__":
    import unittest
    unittest.main()
