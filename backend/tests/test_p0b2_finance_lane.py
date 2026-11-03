"""阶段 0 第二批 · 检查员发现（财务线）：B2-M1、B2-M2 = B2-I1、B2-M4、B2-I5、B2-M6、B2-M7。

Each test fails on e3fbff1 and passes after the fix (B2-M6 is UI: vite build, plus the 409 text checked here):
· B2-M1  改发票行文字不会丢掉工作包：Yuan Bo 的发票里的 Rental 579 派遣行改了文字照样开票被拒；
· B2-M2  只计工资的收货行（RECV，pay_only）：「生成核验记录」不给它建核验，草稿里永远没有它，也不能重开核验；
· B2-M4  财务 / 管理员在核验台账里不能按高于作业记录的件数结案（以前做的决定照样算）；
· B2-I5  法定扣款导入的工号按 0.12 规范化（小写、全角、档案里还没规范化的写法）；
· B2-M6  拆分方式不是「平均」时，409 指向「卸柜记录」页的「改成平均」；
· B2-M7  同一个柜同一天同一装卸方向只能有一条柜记录：重复的不能新建、不能审批、只读清单列出、可驳回；
         已有的重复记录上的卸柜行不自动放行工资，账单只计一条。
The probes these come from: scratchpad p0b2-check-money/probe_billing_b2.py (LineEditBypass, RecvPayOnlyBilled),
probe_pay_b2.py (LedgerAboveSource, DuplicateContainerRecord), p0b2-check-ingest/probe_recv_billing.py."""
import asyncio
import io
import json
from datetime import date
from unittest import mock

from fastapi import HTTPException, UploadFile
from sqlalchemy import select

from backend.models.audit_log import AuditLog
from backend.models.container import ContainerRecord
from backend.models.employee import Employee
from backend.models.finance import Invoice, Payslip
from backend.models.operation import OperationLog, OperationType
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.models.verification import VerificationCase
from backend.routers import containers as C
from backend.routers import finance as F
from backend.routers import sla as SLA
from backend.routers import verifications as V
from backend.schemas.container import ContainerApproveIn, ContainerCreate, ContainerUpdate
from backend.schemas.verification import EmployerDecisionIn, VerificationGenerateIn
from backend.services import pay_gate
from backend.services.verification_cases import ensure_timesheet_verification_cases
from backend.tests import test_p0_14_money_small as M
from backend.tests.test_pay_gate import PERIOD, PayGateFixture


# ── B2-M1: rewording an invoice line keeps its work package (0.14-f company check) ───────────────────────────────────

class InvoiceLineEditTests(M.Base014):
    draft = M.InvoiceCompanyTests.draft
    complete_companies = M.InvoiceCompanyTests.complete_companies

    def setUp(self):
        super().setUp()
        self.complete_companies()
        self.aueg = self.package("aueg", entity=self.r579, no="R579-AUEG")
        self.werk = self.package("werkvertrag", entity=self.yb, no="YB-WERK")

    def edit(self, inv, lines):
        F.update_invoice(inv.id, F.InvoiceUpdate(lines=lines), self.fin, self.db)
        return json.loads(self.db.get(Invoice, inv.id).lines)

    def issue(self, inv):
        with mock.patch.object(F, "invoice_pdf", return_value=b"%PDF"), mock.patch.object(F, "store_bytes") as sb:
            sb.return_value.id = 1
            return F.issue_invoice(inv.id, date(2026, 10, 2), self.fin, self.db)

    def assert_refused(self, inv):
        with self.assertRaises(HTTPException) as cm:
            self.issue(inv)
        self.assertEqual(cm.exception.status_code, 409)
        self.assertIn("Rental 579 GmbH", cm.exception.detail)
        self.db.rollback()
        self.assertEqual(self.db.get(Invoice, inv.id).status, "draft")
        self.assertIsNone(self.db.get(Invoice, inv.id).invoice_no)

    def test_editor_rewords_the_line_and_issue_is_still_refused(self):
        """probe LineEditBypass: the editor sends the whole line back with a reworded text, same qty / price."""
        inv = self.draft(self.yb, [self.aueg])
        line = json.loads(inv.lines)[0]
        after = self.edit(inv, [{**line, "description": line["description"] + " (Arbeitnehmerüberlassung Oktober)"}])
        self.assertEqual((after[0]["work_package_id"], after[0]["package_no"]), (self.aueg.id, "R579-AUEG"))
        self.assert_refused(inv)

    def test_reworded_line_without_keys_in_its_place_keeps_its_package(self):
        """an API client that sends only description / qty / unit / unit_price back"""
        inv = self.draft(self.yb, [self.werk, self.aueg])
        lines = json.loads(inv.lines)
        bare = [{k: l[k] for k in ("description", "qty", "unit", "unit_price")} for l in lines]
        bare[1]["description"] = "Personalgestellung Oktober"
        bare[1]["qty"] = 12     # a changed quantity too: the price trace goes, the package stays
        after = self.edit(inv, bare)
        self.assertEqual([l.get("work_package_id") for l in after], [self.werk.id, self.aueg.id])
        self.assertEqual(after[1]["description"], "Personalgestellung Oktober")
        self.assert_refused(inv)

    def test_reordered_reworded_line_is_matched_by_its_numbers(self):
        inv = self.draft(self.yb, [self.werk])
        stored = json.loads(inv.lines)
        inv.lines = json.dumps(stored + [{"description": "Leistung R579-AUEG", "qty": 7, "unit": "Std.", "unit_price": 31.0,
                                          "source": "hours", "work_package_id": self.aueg.id, "package_no": "R579-AUEG"}])
        self.db.commit()
        body = [{"description": "Stunden Oktober", "qty": 7, "unit": "Std.", "unit_price": 31.0},
                {"description": stored[0]["description"], "qty": 10, "unit": "Std.", "unit_price": 30.0}]
        after = self.edit(inv, body)
        self.assertEqual([l.get("work_package_id") for l in after], [self.aueg.id, self.werk.id])
        self.assert_refused(inv)

    def test_deleting_the_line_and_retyping_its_numbers_is_still_checked(self):
        inv = self.draft(self.yb, [self.aueg])
        after = self.edit(inv, [{"description": "Pauschale Oktober", "qty": 10, "unit": "Std.", "unit_price": 30.0,
                                 "source": "manual"}])
        self.assertEqual(after[0].get("work_package_id"), self.aueg.id)
        self.assert_refused(inv)

    def test_a_package_the_draft_never_had_is_not_taken_and_a_new_manual_line_issues(self):
        inv = self.draft(self.yb, [self.werk])
        line = json.loads(inv.lines)[0]
        after = self.edit(inv, [line,
                                {"description": "Fahrtkosten", "qty": 1, "unit": "pauschal", "unit_price": 50.0,
                                 "source": "manual", "work_package_id": self.aueg.id, "package_no": "R579-AUEG"}])
        self.assertEqual(after[0]["work_package_id"], self.werk.id)
        self.assertNotIn("work_package_id", after[1])
        self.assertNotIn("package_no", after[1])
        self.assertEqual(self.issue(inv)["status"], "issued")


# ── B2-M2 = B2-I1: a pay-only receipt (RECV) row is never on the invoice draft ───────────────────────────────────────

class RecvPayOnlyTests(M.Base014):
    START, END = date(2026, 10, 1), date(2026, 10, 31)

    def setUp(self):
        super().setUp()
        db = self.db
        self.hr = User(username="hr", password_hash="x", display_name="HR", role="hr")
        self.recv_type = OperationType(code="RECV", name="Wareneingang", unit="件", client_rate=0.25, is_active=True)
        self.pick_type = OperationType(code="PICK", name="Kommissionierung", unit="件", client_rate=0.4, is_active=True)
        db.add_all([self.hr, self.recv_type, self.pick_type])
        db.flush()
        self.werk = self.package("werkvertrag", entity=self.yb, no="AMZ-W")
        self.rate(self.werk, "piece", 0.3, operation_code="RECV")
        self.rate(self.werk, "piece", 0.5, operation_code="PICK")
        self.placement = self.place(self.emp, self.werk)
        self.receipt = self.op_log(self.recv_type, 40, pay_only=True)
        self.pick = self.op_log(self.pick_type, 100)
        db.commit()

    def op_log(self, op_type, qty, pay_only=False):
        self.n += 1
        log = OperationLog(op_no=f"OP-{self.n:04d}", employee_id=self.emp.id, emp_no=self.emp.emp_no, emp_name=self.emp.name,
                           op_type_id=op_type.id, op_code=op_type.code, work_date=date(2026, 10, 14), warehouse_code="W1",
                           qty=qty, source="wms", status="confirmed", work_package_id=self.werk.id,
                           work_assignment_id=self.placement.id, pay_only=pay_only)
        self.db.add(log)
        self.db.flush()
        return log

    def cases(self, log):
        return self.db.scalars(select(VerificationCase).where(VerificationCase.reference_type == "operation",
                                                              VerificationCase.reference_id == log.id)).all()

    def delivery_proof(self):
        SLA.record_delivery_proof(SLA.DeliveryProofIn(customer_contract_id=self.werk.customer_contract_id,
                                                      warehouse_code="W1", period_from=self.START, period_to=self.END,
                                                      kind="leistungsnachweis", sent_on=date(2026, 11, 2)), self.fin, self.db)

    def build(self):
        lines, _ = F.build_invoice_lines(self.db, ["W1"], self.START, self.END,
                                         {"hours": False, "containers": False, "operations": True},
                                         customer_id=self.customer.id, as_of=date(2026, 11, 20))
        return [(l["qty"], l["unit_price"]) for l in lines]

    def test_generate_with_the_defaults_makes_no_case_for_the_receipt_and_the_draft_bills_the_pick_only(self):
        """probe RecvPayOnlyBilled / probe_recv_billing.py: HR clicks 「生成核验记录」 (include_operations=True)."""
        out = V.generate_verification_cases(VerificationGenerateIn(date_from=self.START, date_to=self.END), self.hr, self.db)
        self.assertEqual(self.cases(self.receipt), [])
        self.assertEqual(len(self.cases(self.pick)), 1)
        self.assertEqual(out["created"], 1)
        for case in self.cases(self.pick):
            V.employer_decision(case.id, EmployerDecisionIn(decision="confirm"), self.fin, self.db)
        self.delivery_proof()
        self.assertEqual(self.build(), [(100.0, 0.5)])

    def test_a_closed_case_made_before_the_fix_does_not_put_the_receipt_on_the_draft(self):
        self.confirm("operation", self.receipt, ["piece"])
        self.confirm("operation", self.pick, ["piece"])
        self.db.commit()
        self.delivery_proof()
        self.assertEqual(self.build(), [(100.0, 0.5)])

    def test_no_new_revision_for_a_pay_only_row(self):
        self.confirm("operation", self.receipt, ["piece"])
        self.db.commit()
        case = self.cases(self.receipt)[0]
        with self.assertRaises(HTTPException) as cm:
            V.reopen_verification_case(case.id, self.fin, self.db)
        self.assertEqual(cm.exception.status_code, 409)
        self.assertIn("只计工资", cm.exception.detail)
        self.db.rollback()
        self.assertEqual(len(self.cases(self.receipt)), 1)


# ── B2-M4: finance does not pay an above-source quantity through the verification ledger ────────────────────────────

class LedgerAboveSourceTests(PayGateFixture):
    def payable(self):
        return set(self.db.scalars(select(Timesheet.id).where(pay_gate.pay_verified_condition())).all())

    def piece_case(self, t):
        ensure_timesheet_verification_cases(self.db, t, created_by=self.admin.id)
        self.db.commit()
        return self.db.scalar(select(VerificationCase).where(
            VerificationCase.reference_id == t.id, VerificationCase.kind == "piece")
            .order_by(VerificationCase.revision_no.desc()))

    def above(self):
        day = date(2026, 10, 7)
        t = self.ts(day, stype="piece", pieces=5000, piece_rate=0.5)
        self.op(day, qty=1)
        self.clock(day)
        return t, self.piece_case(t)

    def test_fin_resolving_a_row_far_above_its_job_record_is_refused_and_not_paid(self):
        """probe LedgerAboveSource: 5000 pieces against a 1-piece job record, fin resolves with payload {}."""
        t, case = self.above()
        with self.assertRaises(HTTPException) as cm:
            V.employer_decision(case.id, EmployerDecisionIn(decision="resolve", payload={}, comment="Menge ok"),
                                self.fin, self.db)
        self.assertEqual(cm.exception.status_code, 409)
        self.assertIn(pay_gate.GAP_ABOVE_JOBS, cm.exception.detail)
        self.assertIn("不超过 1 件", cm.exception.detail)
        self.db.rollback()
        self.assertEqual(self.db.get(VerificationCase, case.id).employer_status, "pending")
        self.assertNotIn(t.id, self.payable())
        F.generate_payslips(PERIOD, self.fin, self.db)
        s = self.slip()
        self.assertNotEqual(s.gross if s else None, 2500.0)
        self.assertNotIn(t.id, set(json.loads(s.timesheet_ids or "[]")) if s else set())

    def test_admin_with_the_full_quantity_is_refused_too(self):
        _, case = self.above()
        with self.assertRaises(HTTPException) as cm:
            V.employer_decision(case.id, EmployerDecisionIn(decision="resolve", payload={"payable_qty": 5000}, comment="ok"),
                                self.admin, self.db)
        self.assertEqual(cm.exception.status_code, 409)

    def test_a_payable_qty_within_the_source_is_accepted_and_does_not_pay_the_higher_row(self):
        t, case = self.above()
        out = V.employer_decision(case.id, EmployerDecisionIn(decision="resolve", payload={"payable_qty": 1}, comment="1 Stück"),
                                  self.fin, self.db)
        self.assertEqual(out["employer_status"], "resolved")
        self.assertNotIn(t.id, self.payable())   # the ledger pays only a decision at exactly the row's pieces

    def test_the_site_still_decides_and_a_row_within_its_source_still_pays_through_finance(self):
        t, case = self.above()
        mgr = User(username="mgr", password_hash="x", display_name="Site", role="mgr")
        self.db.add(mgr)
        self.db.commit()
        with mock.patch.object(V, "effective_warehouse_codes", lambda db, user: None):
            V.employer_decision(case.id, EmployerDecisionIn(decision="resolve", payload={}, comment="vor Ort gesehen"),
                                mgr, self.db)
        self.assertIn(t.id, self.payable())
        day = date(2026, 10, 8)
        ok = self.ts(day, stype="piece", pieces=100, piece_rate=0.5)
        self.op(day, qty=100)
        self.clock(day)
        V.employer_decision(self.piece_case(ok).id, EmployerDecisionIn(decision="resolve", payload={}, comment="ok"),
                            self.fin, self.db)
        self.assertIn(ok.id, self.payable())

    def test_a_decision_made_before_this_release_keeps_counting(self):
        t, case = self.above()
        case.employer_status, case.employer_decision, case.employer_user_id, case.status = "resolved", "resolve", self.fin.id, "closed"
        self.db.commit()
        self.assertIn(t.id, self.payable())


# ── B2-I5: the statutory pay-result import normalises the employee number (0.12) ────────────────────────────────────

class StatutoryImportNumberTests(PayGateFixture):
    def setUp(self):
        super().setUp()
        self.emp.emp_no = "YB-2026-012"
        self.old = Employee(emp_no="yb-2026-099", name="Old Spelling", hourly_rate=15, status="active", source_type="own")
        self.db.add(self.old)
        self.db.flush()
        self.slips = {}
        for e in (self.emp, self.old):
            s = Payslip(slip_no=f"LA-{e.id}", period=PERIOD, employee_id=e.id, emp_no=e.emp_no, emp_name=e.name,
                        earnings="[]", statutory="{}", other_deductions="[]", gross=1000, net=1000, payout=1000, status="draft")
            self.db.add(s)
            self.slips[e.id] = s
        self.db.commit()

    def run_import(self, text):
        upload = UploadFile(io.BytesIO(text.encode("utf-8")), filename="abrechnung.csv")
        return asyncio.run(F.import_statutory(PERIOD, upload, None, self.fin, self.db))

    def lst(self, emp):
        self.db.refresh(self.slips[emp.id])
        return json.loads(self.slips[emp.id].statutory or "{}").get("lst")

    def test_lower_case_full_width_and_old_spellings_are_matched(self):
        out = self.run_import("emp_no;lst\nyb-2026-012;100,00\nＹＢ－２０２６－０９９;20\n")
        self.assertEqual((out["matched"], out["unmatched"], out["ambiguous"]), (2, [], []))
        self.assertEqual((self.lst(self.emp), self.lst(self.old)), (100.0, 20.0))

    def test_an_unknown_number_stays_unmatched(self):
        out = self.run_import("emp_no;lst\nYB-2026-777;5\n")
        self.assertEqual((out["matched"], out["unmatched"]), (0, ["YB-2026-777"]))


# ── B2-M6: the split refusal points at the page's 「改成平均」 ────────────────────────────────────────────────────────

class SplitRemedyTests(M.Base014):
    def test_the_refusal_names_the_button_on_the_containers_page(self):
        c = ContainerRecord(cn_no="CN-H", container_no="MSKU0000001", work_date=date(2026, 9, 2), warehouse_code="W1",
                            load_type="unload", group_size=1, worker_ids=json.dumps([self.emp.id]), start_time="08:00",
                            end_time="12:00", group_pay=100.0, split_method="hours", approval_status="wh_approved")
        self.db.add(c)
        self.db.commit()
        with self.assertRaises(HTTPException) as cm:
            C.split_to_timesheets(c.id, self.admin, self.db)
        self.assertEqual(cm.exception.status_code, 409)
        self.assertIn("「改成平均」", cm.exception.detail)
        page = (M.FRONTEND / "pages" / "Containers.jsx").read_text(encoding="utf-8")
        self.assertIn("改成平均", page)
        self.assertIn("split_method: 'equal'", page)
        self.assertIn("ProcessGuide", page)   # the flow block stays


# ── B2-M7: one container, day and direction is one record ───────────────────────────────────────────────────────────

class ContainerDuplicateRouteTests(M.Base014):
    def body(self, **kw):
        data = dict(container_no="MSKU7777777", work_date=date(2026, 9, 15), warehouse_code="W1", load_type="unload",
                    group_size=1, worker_ids=json.dumps([self.emp.id]), start_time="08:00", group_pay=80.0)
        data.update(kw)
        return ContainerCreate(**data)

    def legacy(self, cn_no, status="pending", **kw):
        c = ContainerRecord(cn_no=cn_no, container_no=kw.pop("container_no", "MSKU7777777"), work_date=date(2026, 9, 15),
                            warehouse_code="W1", load_type=kw.pop("load_type", "unload"), group_size=1,
                            worker_ids=json.dumps([self.emp.id]), start_time="08:00", end_time="10:00", group_pay=80.0,
                            approval_status=status, **kw)
        self.db.add(c)
        self.db.commit()
        return c

    def test_the_same_container_cannot_be_created_twice(self):
        first = C.create_container(self.body(), self.admin, self.db)
        for no in ("MSKU7777777", " msku7777777 "):
            with self.assertRaises(HTTPException) as cm:
                C.create_container(self.body(container_no=no), self.admin, self.db)
            self.assertEqual(cm.exception.status_code, 409)
            self.assertIn(first.cn_no, cm.exception.detail)
            self.db.rollback()
        # another direction or another day is another record
        C.create_container(self.body(load_type="load"), self.admin, self.db)
        C.create_container(self.body(work_date=date(2026, 9, 16)), self.admin, self.db)
        self.assertEqual(self.db.scalar(select(ContainerRecord.id).where(ContainerRecord.id > 3)), None)
        self.assertEqual(len(self.db.scalars(select(ContainerRecord)).all()), 3)

    def test_a_second_record_of_an_approved_container_cannot_be_approved_and_can_be_rejected(self):
        a = self.legacy("CN-A")
        b = self.legacy("CN-B")
        C.approve_container(a.id, ContainerApproveIn(), self.admin, self.db)
        with self.assertRaises(HTTPException) as cm:
            C.approve_container(b.id, ContainerApproveIn(), self.admin, self.db)
        self.assertEqual(cm.exception.status_code, 409)
        self.assertIn("CN-A", cm.exception.detail)
        self.db.rollback()
        self.assertEqual(self.db.get(ContainerRecord, b.id).approval_status, "pending")
        listed = C.list_duplicate_containers(None, None, self.admin, self.db)
        self.assertEqual(listed["total"], 1)
        self.assertEqual([r["cn_no"] for r in listed["groups"][0]["records"]], ["CN-A", "CN-B"])
        C.reject_container(b.id, "doppelt erfasst", self.admin, self.db)
        self.assertEqual(self.db.get(ContainerRecord, b.id).approval_status, "rejected")
        self.assertIn("doppelt erfasst", self.db.get(ContainerRecord, b.id).notes)
        self.assertTrue(self.db.scalar(select(AuditLog.id).where(AuditLog.action == "container_reject")))
        self.assertEqual(C.list_duplicate_containers(None, None, self.admin, self.db)["total"], 0)

    def test_renaming_a_record_into_another_containers_number_is_refused(self):
        self.legacy("CN-A")
        other = self.legacy("CN-B", container_no="TGHU1111111")
        with self.assertRaises(HTTPException) as cm:
            C.update_container(other.id, ContainerUpdate(container_no="MSKU7777777"), self.admin, self.db)
        self.assertEqual(cm.exception.status_code, 409)

    def test_billing_counts_a_duplicate_record_once(self):
        """two approved records of one container (entered before the guard): the draft bills one container"""
        for cn_no in ("CN-A", "CN-B"):
            c = self.legacy(cn_no, status="wh_approved", client_revenue=120.0, container_type="40HC")
            share = OperationLog(op_no=f"OP-{cn_no}", employee_id=self.emp.id, work_date=c.work_date, warehouse_code="W1",
                                 qty=1.0, source="container", external_ref=f"container:{cn_no}:{self.emp.id}",
                                 status="confirmed")
            self.db.add(share)
            self.db.flush()
            self.confirm("operation", share, ["piece"])
        self.db.commit()
        lines, warnings = F.build_invoice_lines(self.db, ["W1"], M.START, M.END,
                                                {"hours": False, "containers": True, "operations": False},
                                                customer_id=self.customer.id)
        self.assertEqual([l["qty"] for l in lines if l.get("source") == "containers"], [1])
        self.assertTrue(any("第二条" in w for w in warnings))


class ContainerDuplicatePayTests(PayGateFixture):
    def payable(self):
        return set(self.db.scalars(select(Timesheet.id).where(pay_gate.pay_verified_condition())).all())

    def record(self, cn_no, load_type="unload", status="wh_approved"):
        self.db.add(ContainerRecord(cn_no=cn_no, container_no="MSKU7777777", work_date=date(2026, 10, 15), warehouse_code="W1",
                                    load_type=load_type, approval_status=status, group_size=1, group_pay=80.0,
                                    worker_ids=json.dumps([self.emp.id])))
        self.db.commit()

    def test_two_approved_records_of_one_container_are_not_paid_automatically(self):
        """probe DuplicateContainerRecord: both rows were payable and source_gaps was empty."""
        self.record("CNA")
        self.record("CNB")
        day = date(2026, 10, 15)
        self.clock(day)
        a = self.ts(day, stype="container", container_no="MSKU7777777")
        b = self.ts(day, stype="container", container_no="MSKU7777777")
        self.assertEqual(self.payable() & {a.id, b.id}, set())
        gaps = pay_gate.source_gaps(self.db, [a, b])
        self.assertIn(pay_gate.GAP_DUPLICATE_RECORD, gaps[a.id])
        self.assertTrue(pay_gate.above_source(gaps[a.id]))
        # the extra record and the extra row rejected: the remaining row is paid automatically again
        extra = self.db.scalar(select(ContainerRecord).where(ContainerRecord.cn_no == "CNB"))
        extra.approval_status = "rejected"
        self.db.get(Timesheet, b.id).approval_status = "rejected"
        self.db.commit()
        self.assertIn(a.id, self.payable())
        self.assertEqual(pay_gate.source_gaps(self.db, [a])[a.id], [])

    def test_an_unloaded_and_reloaded_container_is_still_paid_twice(self):
        self.record("CNU", "unload")
        self.record("CNL", "load")
        day = date(2026, 10, 15)
        self.clock(day)
        a = self.ts(day, stype="container", container_no="MSKU7777777")
        b = self.ts(day, stype="container", container_no="MSKU7777777")
        self.assertEqual(self.payable() & {a.id, b.id}, {a.id, b.id})
        self.assertNotIn(pay_gate.GAP_DUPLICATE_RECORD, pay_gate.source_gaps(self.db, [a])[a.id])


if __name__ == "__main__":
    import unittest
    unittest.main()
