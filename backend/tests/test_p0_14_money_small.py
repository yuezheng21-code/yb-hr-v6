"""阶段 0 · 0.14 钱的几处小修（实施总计划 3.1 · 0.14；A:0.5、G05、G06、G16、G20；K6、K21；C§6.1 P0）。

Every acceptance line of 0.14 except the receipt → RECV line (lane INGEST) is a test here:
· 承揽包的暂停原因列表里没有「等指令」（派遣包保留）；
· split_method=hours 的柜点拆分 → 409 并说明（改成平均或手工拆）；
· 报表列出零计件的 WMS 作业和未匹配的 WMS 动作；
· 没挂工作包的作业记录不再出现在账单草稿里，而出现在待归属清单（人工归属后才计费）；
· 派遣工接没挂包的任务 → 403；
· Yuan Bo 的发票里混进一条 Rental 579 合同的行 → 开票被拒。
Dates of the billing fixtures are fixed; the live-work fixtures use today (Berlin) with open-ended placements."""
import json
import os
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401 - register every table
from backend.database import Base
from backend.models.audit_log import AuditLog
from backend.models.clock import ClockEvent
from backend.models.container import ContainerRecord
from backend.models.domain import CustomerContract, CustomerWarehouseLink, WorkAssignment, WorkPackage, WorkPackageRate
from backend.models.employee import Employee
from backend.models.finance import Customer, Invoice
from backend.models.group import LegalEntity
from backend.models.operation import IngestSource, OperationLog, OperationType
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.models.verification import VerificationCase
from backend.models.warehouse import Warehouse
from backend.models.work_job import WorkJob, WorkJobMember, WorkSession
from backend.routers import containers as C
from backend.routers import finance as F
from backend.routers import operations as O
from backend.routers import work_jobs as wj
from backend.services import record_gaps as RG
from backend.services import work_jobs as job_service
from backend.services.access import business_date

FRONTEND = Path(__file__).resolve().parents[2] / "frontend" / "src"
START, END = date(2026, 9, 1), date(2026, 9, 30)


PG_URL = os.environ.get("P014_PG_URL")   # e.g. postgresql+psycopg2://postgres@/p014?host=/var/tmp/ms14-pg&port=55434


class Base014(unittest.TestCase):
    def setUp(self):
        if PG_URL:   # the same tests on a throwaway PostgreSQL (schema dropped and created per test)
            self.engine = create_engine(PG_URL)
            Base.metadata.drop_all(self.engine)
        else:
            self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        db = self.db = sessionmaker(bind=self.engine, autoflush=False, autocommit=False)()
        self.admin = User(username="adm", password_hash="x", display_name="Admin", role="admin")
        self.fin = User(username="fin", password_hash="x", display_name="Finanz", role="fin")
        self.worker_user = User(username="w1", password_hash="x", display_name="Ann", role="worker")
        db.add_all([self.admin, self.fin, self.worker_user,
                    Warehouse(code="W1", name="Essen", status="active", rate_hourly=25.0),
                    Warehouse(code="W2", name="Köln", status="active", rate_hourly=25.0)])
        db.flush()
        self.yb = LegalEntity(code="YUANBO", name="Yuan Bo GmbH", roles=json.dumps(["werkvertrag"]))
        self.r579 = LegalEntity(code="RENTAL579", name="Rental 579 GmbH", roles=json.dumps(["aueg"]),
                                aueg_permit_no="AÜ-1", aueg_permit_unlimited=True)
        self.customer = Customer(name="Lager Kunde GmbH", address="Lagerweg 1\n45127 Essen", warehouse_codes="W1,W2",
                                 is_active=True)
        self.emp = Employee(emp_no="E1", name="Ann Muster", status="active", source_type="own", primary_warehouse="W1",
                            user_id=self.worker_user.id)
        self.emp2 = Employee(emp_no="E2", name="Ben Beispiel", status="active", source_type="own", primary_warehouse="W1")
        db.add_all([self.yb, self.r579, self.customer, self.emp, self.emp2])
        db.flush()
        db.add_all([CustomerWarehouseLink(customer_id=self.customer.id, warehouse_code="W1"),
                    CustomerWarehouseLink(customer_id=self.customer.id, warehouse_code="W2")])
        db.commit()
        self.n = 0

    def tearDown(self):
        self.db.close()
        if PG_URL:
            Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def package(self, model, code="W1", entity=None, start=date(2026, 1, 1), no=None):
        self.n += 1
        contract = CustomerContract(contract_no=f"C-{self.n}", customer_id=self.customer.id, title="Rahmenvertrag",
                                    delivery_model=model, effective_from=start, status="active",
                                    entity_id=entity.id if entity is not None else None)
        self.db.add(contract)
        self.db.flush()
        package = WorkPackage(package_no=no or f"WP-{self.n}", customer_contract_id=contract.id, customer_id=self.customer.id,
                              warehouse_code=code, name=f"Paket {self.n}", delivery_model=model, effective_from=start,
                              status="active")
        self.db.add(package)
        self.db.flush()
        return package

    def place(self, employee, package, start=date(2026, 1, 1), until=None, status="active"):
        a = WorkAssignment(employee_id=employee.id, work_package_id=package.id, warehouse_code=package.warehouse_code,
                           employer_type="our_company", project_duration="ongoing", effective_from=start,
                           effective_until=until, planned_weekly_hours=0, status=status)
        self.db.add(a)
        self.db.flush()
        return a

    def rate(self, package, basis="piece", amount=1.5, operation_code=None, unit_code="件"):
        r = WorkPackageRate(work_package_id=package.id, rate_kind="customer_receivable", rate_basis=basis, unit_code=unit_code,
                            operation_code=operation_code, rate_amount=amount, effective_from=date(2026, 1, 1), status="active")
        self.db.add(r)
        self.db.flush()
        return r

    def confirm(self, reference_type, row, kinds, revision=1):
        for kind in kinds:
            self.n += 1
            self.db.add(VerificationCase(
                case_no=f"VC{self.n}", reference_type=reference_type, reference_id=row.id, kind=kind, revision_no=revision,
                employee_id=self.emp.id, work_date=row.work_date, warehouse_code=row.warehouse_code, source_snapshot={},
                status="closed", worker_status="confirmed", client_status="confirmed", employer_status="confirmed"))
        self.db.flush()


# ── 1. pause reasons: Werk / Dienst 「等甲方放行 / 工单」, AÜG keeps 「等指令」 ──────────────────────────────────────────

class PauseReasonTests(Base014):
    def setUp(self):
        super().setUp()
        self.mgr = self.admin
        self.today = datetime.now(wj.OPERATIONAL_TIMEZONE).date()

    def job(self, package=None, **kw):
        job = WorkJob(job_no=f"JOB-{self.n}{len(kw)}", warehouse_code="W1", title="Kommissionierung", source="manual",
                      status="open", self_pick=True, work_package_id=package.id if package else None, **kw)
        self.n += 1
        self.db.add(job)
        self.db.flush()
        return job

    def clock_in(self, employee, code="W1"):
        self.db.add(ClockEvent(employee_id=employee.id, emp_name=employee.name, work_date=self.today, clock_type="in",
                               clock_time="00:00:01", warehouse_code=code))
        self.db.flush()

    def test_the_lists_per_delivery_model(self):
        werk, dienst, aueg = self.package("werkvertrag"), self.package("dienstvertrag"), self.package("aueg", entity=self.r579)
        for package in (werk, dienst, None):
            reasons = job_service.pause_reasons_for(self.db, self.job(package))
            self.assertNotIn("waiting_instruction", reasons)
            self.assertNotIn("等指令", reasons.values())
            self.assertEqual(reasons.get("waiting_release"), "等甲方放行 / 工单")
        reasons = job_service.pause_reasons_for(self.db, self.job(aueg))
        self.assertEqual(reasons.get("waiting_instruction"), "等指令")
        self.assertNotIn("waiting_release", reasons)
        # a package whose contract is AÜG counts as AÜG even when the package row says otherwise
        mixed = self.package("werkvertrag")
        self.db.get(CustomerContract, mixed.customer_contract_id).delivery_model = "aueg"
        self.assertIn("waiting_instruction", job_service.pause_reasons_for(self.db, self.job(mixed)))
        # old pauses keep their label for statistics
        self.assertEqual(job_service.PAUSE_REASONS["waiting_instruction"], "等指令")

    def test_the_job_view_carries_the_list(self):
        view = job_service.job_view(self.db, self.job(self.package("werkvertrag")))
        self.assertIn(["waiting_release", "等甲方放行 / 工单"], view["pause_reasons"])
        self.assertNotIn("waiting_instruction", [k for k, _ in view["pause_reasons"]])
        view = job_service.job_view(self.db, self.job(self.package("aueg", entity=self.r579)))
        self.assertIn(["waiting_instruction", "等指令"], view["pause_reasons"])

    def test_pausing_a_werkvertrag_job_with_waiting_instruction_is_refused(self):
        werk = self.package("werkvertrag")
        self.place(self.emp, werk)
        self.clock_in(self.emp)
        job = self.job(werk)
        self.db.commit()
        wj.start(job.id, self.worker_user, self.db)
        with self.assertRaises(HTTPException) as cm:
            wj.pause(job.id, wj.PauseIn(reason="waiting_instruction"), self.worker_user, self.db)
        self.assertEqual(cm.exception.status_code, 400)
        self.assertIn("等甲方放行 / 工单", cm.exception.detail)
        self.db.rollback()
        mine = wj.my_jobs(self.worker_user, self.db)
        self.assertNotIn("waiting_instruction", mine["pause_reasons"])
        self.assertIn("waiting_release", mine["pause_reasons"])
        view = wj.pause(job.id, wj.PauseIn(reason="waiting_release"), self.worker_user, self.db)
        self.assertEqual(view["status"], "paused")
        session = self.db.scalar(select(WorkSession).where(WorkSession.job_id == job.id))
        self.assertEqual(session.pause_reason, "waiting_release")

    def test_crew_pause_follows_the_package_model(self):
        werk, aueg = self.package("werkvertrag"), self.package("aueg", entity=self.r579)
        for package in (werk, aueg):
            self.place(self.emp2, package)
        self.clock_in(self.emp2)
        werk_job, aueg_job = self.job(werk), self.job(aueg)
        self.db.commit()
        wj.crew(werk_job.id, wj.CrewIn(action="start", employee_ids=[self.emp2.id]), self.mgr, self.db)
        with self.assertRaises(HTTPException) as cm:
            wj.crew(werk_job.id, wj.CrewIn(action="pause", employee_ids=[self.emp2.id], reason="waiting_instruction"),
                    self.mgr, self.db)
        self.assertEqual(cm.exception.status_code, 400)
        self.db.rollback()
        r = wj.crew(werk_job.id, wj.CrewIn(action="pause", employee_ids=[self.emp2.id], reason="waiting_release"),
                    self.mgr, self.db)
        self.assertEqual(len(r["done"]), 1)
        wj.crew(aueg_job.id, wj.CrewIn(action="start", employee_ids=[self.emp2.id]), self.mgr, self.db)
        r = wj.crew(aueg_job.id, wj.CrewIn(action="pause", employee_ids=[self.emp2.id], reason="waiting_instruction"),
                    self.mgr, self.db)
        self.assertEqual(len(r["done"]), 1)                       # AÜG keeps 「等指令」

    def test_the_tablet_and_dispatch_pages_take_the_jobs_own_list(self):
        for page in ("pages/SiteTablet.jsx", "pages/SiteDispatch.jsx"):
            text = (FRONTEND / page).read_text(encoding="utf-8")
            self.assertIn("pause_reasons", text, page)
            self.assertNotIn("'等指令'", text, page)                  # no hard-coded 「等指令」 left in the fallback lists
            self.assertIn("等甲方放行 / 工单", text, page)
        tablet = (FRONTEND / "pages/SiteTablet.jsx").read_text(encoding="utf-8")
        self.assertIn("pausesFor(job).map", tablet)


# ── 2. container split: only equal is split automatically ───────────────────────────────────────────────────────────

class ContainerSplitTests(Base014):
    def container(self, method):
        self.n += 1
        c = ContainerRecord(cn_no=f"CN-{self.n:04d}", container_no=f"MSKU{self.n:07d}", work_date=date(2026, 9, 2),
                            warehouse_code="W1", container_type="40HC", load_type="unload", group_size=2,
                            worker_ids=json.dumps([self.emp.id, self.emp2.id]), start_time="08:00", end_time="12:00",
                            group_pay=200.0, split_method=method, approval_status="wh_approved")
        self.db.add(c)
        self.db.commit()
        return c

    def test_hours_or_coefficient_is_refused_with_an_explanation(self):
        for method, label in (("hours", "按工时"), ("coefficient", "按系数")):
            c = self.container(method)
            with self.assertRaises(HTTPException) as cm:
                C.split_to_timesheets(c.id, self.admin, self.db)
            self.assertEqual(cm.exception.status_code, 409)
            self.assertIn(label, cm.exception.detail)
            self.assertIn("平均", cm.exception.detail)
            self.assertIn("手工", cm.exception.detail)
            self.db.rollback()
            self.assertFalse(self.db.get(ContainerRecord, c.id).is_split_to_timesheet)
            self.assertEqual(self.db.scalar(select(Timesheet.id).where(Timesheet.container_no == c.container_no)), None)

    def test_equal_still_splits(self):
        c = self.container("equal")
        out = C.split_to_timesheets(c.id, self.admin, self.db)
        self.assertEqual(out["created_timesheets"], 2)
        amounts = [t.amount_total for t in self.db.scalars(select(Timesheet).where(Timesheet.container_no == c.container_no)).all()]
        self.assertEqual(amounts, [100.0, 100.0])


# ── 3. reports: WMS jobs closed without pieces, unmatched WMS actions ─────────────────────────────────────────────────

class ReportTests(Base014):
    def wms_job(self, *, people=(), status="done", op=None, day=date(2026, 9, 3), source="wms", ref=None):
        self.n += 1
        at = datetime(day.year, day.month, day.day, 8, 0)
        job = WorkJob(job_no=f"JOB-W{self.n}", warehouse_code="W1", title="Pick Welle 7", source=source, status=status,
                      external_ref=f"wms:W1:task:{self.n}", operation_type_id=op.id if op else None, op_label="PICK",
                      reference_no=ref, done_qty=120, unit="件", started_at=at, finished_at=at + timedelta(hours=3))
        self.db.add(job)
        self.db.flush()
        for e in people:
            self.db.add(WorkJobMember(job_id=job.id, employee_id=e.id))
            self.db.add(WorkSession(job_id=job.id, employee_id=e.id, started_at=at, ended_at=at + timedelta(hours=3),
                                    end_kind="finish"))
        self.db.flush()
        return job

    def log(self, *, employee=None, op=None, day=date(2026, 9, 3), qty=10, status="confirmed", source="api", ref=None,
            system=None, ingest_source_id=None, label=None):
        self.n += 1
        row = OperationLog(op_no=f"OP-{self.n:04d}", employee_id=employee.id if employee else None, op_type_id=op.id if op else None,
                           op_code=(op.code if op else label), op_label=label or (op.code if op else None), work_date=day,
                           warehouse_code="W1", qty=qty, source=source, status=status, ref_no=ref, source_system=system,
                           ingest_source_id=ingest_source_id,
                           match_issue=None if status != "unmatched" else ("员工未识别: op7" if employee is None else "作业类型未识别: receipt"))
        self.db.add(row)
        self.db.flush()
        return row

    def test_wms_jobs_closed_without_any_piece_record_are_listed(self):
        pick = OperationType(code="PICK", name="Pick", unit="件", is_active=True)
        self.db.add(pick)
        self.db.flush()
        silent = self.wms_job(people=[self.emp], op=pick)                    # nothing came back: listed
        scanned = self.wms_job(people=[self.emp2], op=pick)                  # the person's PICK scans that day: fine
        self.log(employee=self.emp2, op=pick)
        corrected = self.wms_job(people=[self.emp], op=pick, ref="WELLE-9")  # the Vorarbeiter entered it by wave number
        self.log(employee=self.emp2, op=pick, ref="WELLE-9", source="manual")
        rejected_only = self.wms_job(people=[self.emp2], op=pick, day=date(2026, 9, 4))
        self.log(employee=self.emp2, op=pick, day=date(2026, 9, 4), status="rejected")
        self.wms_job(people=[self.emp], op=pick, status="in_progress")      # not closed yet
        self.wms_job(people=[self.emp], op=pick, source="manual")           # HR's own job writes its own records
        self.db.commit()
        out = RG.zero_piece_wms_jobs(self.db, START, END, with_names=True)
        self.assertEqual([r["job_no"] for r in out["rows"]], [silent.job_no, rejected_only.job_no])
        row = out["rows"][0]
        self.assertEqual((row["done_qty"], row["unit"], row["crew"], row["warehouse_code"]), (120.0, "件", 1, "W1"))
        self.assertEqual(row["people"], ["Ann Muster（E1）"])
        self.assertIn("补录", out["hint"])
        self.assertNotIn(scanned.job_no, [r["job_no"] for r in out["rows"]])
        self.assertNotIn(corrected.job_no, [r["job_no"] for r in out["rows"]])
        # the endpoint: scoped, and a worker never sees it
        api = O.gap_zero_piece_jobs(START, END, None, self.admin, self.db)
        self.assertEqual(len(api["rows"]), 2)
        with self.assertRaises(HTTPException) as cm:
            O.gap_zero_piece_jobs(START, END, None, self.worker_user, self.db)
        self.assertEqual(cm.exception.status_code, 403)

    def test_unmatched_wms_actions_are_grouped_without_people(self):
        src = IngestSource(name="WMS W1", system="wms", key_prefix="ybk_x", key_hash="h", default_warehouse="W1", enabled=True)
        other = IngestSource(name="Mabang", system="mabang", key_prefix="ybk_y", key_hash="h2", default_warehouse="W1", enabled=True)
        self.db.add_all([src, other])
        self.db.flush()
        for _ in range(3):
            self.log(employee=self.emp, label="receipt", status="unmatched", system="wms", ingest_source_id=src.id, qty=5)
        self.log(employee=None, label="pick", status="unmatched", system="generic", ingest_source_id=src.id, qty=2)
        self.log(employee=self.emp, label="Verpacken", status="unmatched", system="mabang", ingest_source_id=other.id)
        self.log(employee=self.emp, label="putaway", status="confirmed", system="wms", ingest_source_id=src.id)
        self.db.commit()
        out = RG.unmatched_wms_actions(self.db, START, END)
        rows = {(r["action"], r["reason"]): r for r in out["rows"]}
        self.assertEqual(set(rows), {("receipt", "operation"), ("pick", "person")})
        self.assertEqual((rows[("receipt", "operation")]["records"], rows[("receipt", "operation")]["qty"]), (3, 15.0))
        self.assertEqual(out["records"], 4)
        dumped = json.dumps(out, ensure_ascii=False)
        self.assertNotIn("Ann Muster", dumped)
        self.assertNotIn("E1", dumped)
        self.assertEqual(len(O.gap_unmatched_wms(START, END, None, self.admin, self.db)["rows"]), 2)
        with self.assertRaises(HTTPException):
            O.gap_unmatched_wms(START, END, None, self.worker_user, self.db)

    def test_the_report_page_has_its_route_and_flow_block(self):
        page = (FRONTEND / "pages/RecordGaps.jsx").read_text(encoding="utf-8")
        self.assertIn("<ProcessGuide", page)
        for path in ("/zero-piece-jobs", "/unmatched-wms", "/unassigned", "/unassigned/assign"):
            self.assertIn(path, page)
        app = (FRONTEND / "App.jsx").read_text(encoding="utf-8")
        self.assertIn('<Route path="/record-gaps"', app)
        self.assertIn("'/record-gaps': 'record_gaps'", app)
        self.assertIn("key: 'record_gaps'", (FRONTEND / "router/index.jsx").read_text(encoding="utf-8"))


# ── 4. unlinked records: out of the draft, onto the 待归属 list, assigned by hand ─────────────────────────────────────

class UnlinkedRecordTests(Base014):
    def setUp(self):
        super().setUp()
        self.op = OperationType(code="RET_INSPECT", name="Retourenprüfung", name_de="Retourenprüfung", unit="件",
                                client_rate=9.99, is_active=True)
        self.db.add(self.op)
        self.db.flush()
        self.only = self.package("aueg", entity=self.r579, no="WP-AUEG")
        self.rate(self.only, "piece", 1.2, operation_code="RET_INSPECT")

    def op_log(self, package=None, qty=20, source="manual", employee=None):
        self.n += 1
        employee = employee or self.emp
        log = OperationLog(op_no=f"OP-{self.n:04d}", employee_id=employee.id, emp_no=employee.emp_no, emp_name=employee.name,
                           op_type_id=self.op.id, op_code=self.op.code, work_date=date(2026, 9, 3), warehouse_code="W1",
                           qty=qty, source=source, status="confirmed", work_package_id=package.id if package else None)
        self.db.add(log)
        self.db.flush()
        self.confirm("operation", log, ["piece"])
        return log

    def build(self):
        self.db.commit()
        return F.build_invoice_lines(self.db, ["W1"], START, END, {"hours": False, "containers": False, "operations": True},
                                     customer_id=self.customer.id)

    def test_an_unlinked_operation_log_is_not_billed_on_the_only_package_but_listed(self):
        linked = self.op_log(self.only, qty=100)
        unlinked = self.op_log(None, qty=20)
        lines, warnings = self.build()
        self.assertEqual([(l["work_package_id"], l["qty"]) for l in lines], [(self.only.id, 100.0)])   # HEAD: 120 on WP-AUEG
        self.assertTrue(any("1" in w and "没挂工作包，未计入本账单" in w and "待归属" in w and "WP-AUEG" in w for w in warnings), warnings)
        self.assertFalse([l for l in lines if l.get("price_source") == "operation_type"], lines)   # no old-price fallback either
        out = RG.unassigned_records(self.db, START, END)
        self.assertEqual([(r["kind"], r["id"]) for r in out["rows"]], [("operation", unlinked.id)])
        row = out["rows"][0]
        self.assertEqual(row["people"], ["Ann Muster（E1）"])
        self.assertEqual([(c["package_no"], c["placed"]) for c in row["candidates"]], [("WP-AUEG", False)])
        self.assertNotIn(linked.id, [r["id"] for r in out["rows"]])
        api = O.gap_unassigned(START, END, None, self.fin, self.db)
        self.assertTrue(api["can_assign"])
        self.assertEqual(api["count"], 1)

    def test_assignment_needs_a_placement_then_bills_at_the_package_price(self):
        unlinked = self.op_log(None, qty=20)
        self.db.commit()
        body = O.UnassignedAssignBody(kind="operation", id=unlinked.id, work_package_id=self.only.id, reason="Welle 7 laut Schichtplan")
        with self.assertRaises(HTTPException) as cm:                        # not placed on the AÜG package that day
            O.gap_assign(body, self.fin, self.db)
        self.assertEqual(cm.exception.status_code, 409)
        self.assertIn("没有派驻", cm.exception.detail)
        self.db.rollback()
        placed = self.place(self.emp, self.only)
        self.db.commit()
        with self.assertRaises(HTTPException) as cm:                        # a site lead may read the list, not assign
            O.gap_assign(body, User(username="m", password_hash="x", display_name="M", role="warehouse_manager"), self.db)
        self.assertEqual(cm.exception.status_code, 403)
        out = O.gap_assign(body, self.fin, self.db)
        self.assertEqual((out["package_no"], out["verification_revisions"]), ("WP-AUEG", 1))
        log = self.db.get(OperationLog, unlinked.id)
        self.assertEqual((log.work_package_id, log.work_assignment_id), (self.only.id, placed.id))
        audit = self.db.scalar(select(AuditLog).where(AuditLog.action == "unlinked_record_assigned"))
        self.assertIn("Welle 7 laut Schichtplan", audit.detail)
        self.assertEqual(RG.unassigned_records(self.db, START, END)["rows"], [])
        lines, _ = self.build()
        self.assertEqual(lines, [])          # the new revision waits for its confirmations (AÜG: all three parties)
        new = self.db.scalar(select(VerificationCase).where(VerificationCase.reference_type == "operation",
                                                            VerificationCase.reference_id == log.id,
                                                            VerificationCase.revision_no == 2))
        new.status, new.worker_status, new.client_status, new.employer_status = "closed", "confirmed", "confirmed", "confirmed"
        lines, _ = self.build()
        self.assertEqual([(l["work_package_id"], l["qty"], l["unit_price"]) for l in lines], [(self.only.id, 20.0, 1.2)])

    def test_assignment_refusals(self):
        job_log = self.op_log(None, source="work_job")
        other_site = self.package("werkvertrag", code="W2", entity=self.yb, no="WP-W2")
        plain = self.op_log(None)
        self.db.commit()
        cases = [
            (O.UnassignedAssignBody(kind="operation", id=job_log.id, work_package_id=self.only.id, reason="laut Plan"), 409, "现场派工"),
            (O.UnassignedAssignBody(kind="operation", id=plain.id, work_package_id=other_site.id, reason="laut Plan"), 400, "不在这条记录的仓库"),
            (O.UnassignedAssignBody(kind="operation", id=plain.id, work_package_id=self.only.id, reason="x"), 422, "归属依据"),
        ]
        for body, status, text in cases:
            with self.subTest(text=text):
                with self.assertRaises(HTTPException) as cm:
                    O.gap_assign(body, self.fin, self.db)
                self.assertEqual(cm.exception.status_code, status)
                self.assertIn(text, cm.exception.detail)
                self.db.rollback()
        # the list sends a work job's record to 现场派工
        rows = {r["id"]: r for r in RG.unassigned_records(self.db, START, END)["rows"]}
        self.assertTrue(rows[job_log.id].get("via_job"))
        self.assertFalse(rows[plain.id].get("via_job"))

    def test_a_timesheet_and_a_container_are_listed_and_assigned_too(self):
        self.place(self.emp, self.only)
        ts = Timesheet(ts_no="TS-1", employee_id=self.emp.id, emp_no="E1", emp_name="Ann Muster", work_date=date(2026, 9, 3),
                       warehouse_code="W1", hours=8, settlement_type="hourly", approval_status="booked")
        cn = ContainerRecord(cn_no="CN-1", container_no="MSKU1", work_date=date(2026, 9, 3), warehouse_code="W1",
                             container_type="40HC", load_type="unload", group_size=1, worker_ids=json.dumps([self.emp.id]),
                             approval_status="wh_approved")
        self.db.add_all([ts, cn])
        self.db.flush()
        share = OperationLog(op_no="OP-C1", employee_id=self.emp.id, work_date=date(2026, 9, 3), warehouse_code="W1", qty=1.0,
                             source="container", external_ref=f"container:{cn.cn_no}:{self.emp.id}", status="confirmed")
        self.db.add(share)
        self.db.commit()
        rows = RG.unassigned_records(self.db, START, END)["rows"]
        self.assertEqual(sorted(r["kind"] for r in rows), ["container", "timesheet"])
        self.assertTrue(all(r["candidates"][0]["placed"] for r in rows))
        O.gap_assign(O.UnassignedAssignBody(kind="timesheet", id=ts.id, work_package_id=self.only.id, reason="Schichtplan"), self.fin, self.db)
        O.gap_assign(O.UnassignedAssignBody(kind="container", id=cn.id, work_package_id=self.only.id, reason="Schichtplan"), self.fin, self.db)
        self.assertEqual(self.db.get(Timesheet, ts.id).work_package_id, self.only.id)
        self.assertEqual(self.db.get(ContainerRecord, cn.id).work_package_id, self.only.id)
        self.assertEqual(self.db.get(OperationLog, share.id).work_package_id, self.only.id)
        self.assertEqual(RG.unassigned_records(self.db, START, END)["rows"], [])

    def test_a_site_without_any_package_keeps_its_old_fallback_and_is_not_listed(self):
        self.only.status = "cancelled"
        self.op_log(None, qty=20)
        lines, warnings = self.build()
        self.assertEqual([(l["qty"], l["price_source"]) for l in lines], [(20.0, "operation_type")])   # 5.4 removes that
        self.assertEqual(RG.unassigned_records(self.db, START, END)["rows"], [])


# ── 5. a worker with an AÜG placement that day does not take a job without a package ─────────────────────────────────

class AuegUnpackagedTests(Base014):
    def setUp(self):
        super().setUp()
        self.today = datetime.now(wj.OPERATIONAL_TIMEZONE).date()
        self.aueg = self.package("aueg", entity=self.r579, no="WP-AUEG")
        self.werk = self.package("werkvertrag", entity=self.yb, no="WP-WERK")
        self.db.add(ClockEvent(employee_id=self.emp.id, emp_name=self.emp.name, work_date=self.today, clock_type="in",
                               clock_time="00:00:01", warehouse_code="W1"))
        self.db.commit()

    def unpackaged_job(self):
        self.n += 1
        job = WorkJob(job_no=f"JOB-U{self.n}", warehouse_code="W1", title="Aufräumen", source="manual", status="open",
                      self_pick=True)
        self.db.add(job)
        self.db.commit()
        return job

    def test_an_aueg_placed_worker_cannot_start_an_unpackaged_job(self):
        self.place(self.emp, self.aueg)
        job = self.unpackaged_job()
        with self.assertRaises(HTTPException) as cm:
            wj.start(job.id, self.worker_user, self.db)
        self.assertEqual(cm.exception.status_code, 403)
        self.assertIn("派遣驻场", cm.exception.detail)
        self.assertIn("WP-AUEG", cm.exception.detail)
        self.db.rollback()
        self.assertNotIn(job.id, [j["id"] for j in wj.my_jobs(self.worker_user, self.db)["jobs"]])   # not offered either
        self.assertIsNone(self.db.scalar(select(WorkSession.id).where(WorkSession.job_id == job.id)))

    def test_also_with_the_placement_at_another_site_and_when_assigned_by_the_manager(self):
        self.place(self.emp, self.package("aueg", code="W2", entity=self.r579, no="WP-AUEG-W2"))
        job = self.unpackaged_job()
        for call in (lambda: wj.assign(job.id, wj.AssignIn(employee_ids=[self.emp.id]), self.admin, self.db),
                     lambda: wj.create_job(wj.JobIn(warehouse_code="W1", title="Aufräumen", employee_ids=[self.emp.id]),
                                           self.admin, self.db),
                     lambda: wj.crew(job.id, wj.CrewIn(action="start", employee_ids=[self.emp.id]), self.admin, self.db),
                     lambda: wj.start(job.id, self.worker_user, self.db)):
            with self.assertRaises(HTTPException) as cm:
                call()
            self.assertEqual(cm.exception.status_code, 403)
            self.assertIn("WP-AUEG-W2", cm.exception.detail)
            self.db.rollback()

    def test_others_still_take_it(self):
        self.place(self.emp, self.werk)                                           # a Werk placement only
        self.place(self.emp, self.aueg, start=self.today + timedelta(days=1))      # AÜG from tomorrow
        self.place(self.emp, self.aueg, start=date(2026, 1, 1), until=self.today - timedelta(days=1), status="completed")
        job = self.unpackaged_job()
        self.assertIn(job.id, [j["id"] for j in wj.my_jobs(self.worker_user, self.db)["jobs"]])
        view = wj.start(job.id, self.worker_user, self.db)
        self.assertEqual(view["status"], "in_progress")

    def test_a_packaged_aueg_job_is_unaffected(self):
        self.place(self.emp, self.aueg)
        self.n += 1
        job = WorkJob(job_no="JOB-P1", warehouse_code="W1", title="Einlagerung", source="manual", status="open",
                      self_pick=True, work_package_id=self.aueg.id)
        self.db.add(job)
        self.db.commit()
        self.assertEqual(wj.start(job.id, self.worker_user, self.db)["status"], "in_progress")


# ── 6. issuing: every line's contract company = the invoicing company ────────────────────────────────────────────────

class InvoiceCompanyTests(Base014):
    def draft(self, entity, packages):
        lines = [{"description": f"Leistung {p.package_no}", "qty": 10, "unit": "Std.", "unit_price": 30.0, "source": "hours",
                  "work_package_id": p.id, "package_no": p.package_no} for p in packages]
        inv = Invoice(entity_id=entity.id, customer_id=self.customer.id, customer_name=self.customer.name,
                      customer_address=self.customer.address, period_from=START, period_to=END, lines=json.dumps(lines),
                      net=300.0 * len(lines), vat=0, gross=300.0 * len(lines), status="draft")
        self.db.add(inv)
        self.db.commit()
        return inv

    def complete_companies(self):
        for e in (self.yb, self.r579):
            e.address, e.tax_number = "Hafenstr. 1\n45127 Essen", "112/5"
        self.db.commit()

    def test_a_rental_579_line_on_a_yuan_bo_invoice_is_refused(self):
        self.complete_companies()
        werk = self.package("werkvertrag", entity=self.yb, no="YB-WERK")
        aueg = self.package("aueg", entity=self.r579, no="R579-AUEG")
        inv = self.draft(self.yb, [werk, aueg])
        with self.assertRaises(HTTPException) as cm:
            F.issue_invoice(inv.id, date(2026, 10, 2), self.fin, self.db)
        self.assertEqual(cm.exception.status_code, 409)
        self.assertIn("R579-AUEG", cm.exception.detail)
        self.assertIn("Rental 579 GmbH", cm.exception.detail)
        self.assertIn("Yuan Bo GmbH", cm.exception.detail)
        self.db.rollback()
        self.assertEqual(self.db.get(Invoice, inv.id).status, "draft")
        self.assertIsNone(self.db.get(Invoice, inv.id).invoice_no)

    def test_a_contract_without_a_company_is_refused_while_companies_exist(self):
        bare = self.package("werkvertrag", entity=None, no="NO-ENTITY")
        inv = self.draft(self.yb, [bare])
        with self.assertRaises(HTTPException) as cm:
            F.issue_invoice(inv.id, date(2026, 10, 2), self.fin, self.db)
        self.assertEqual(cm.exception.status_code, 409)
        self.assertIn("没有登记签约公司", cm.exception.detail)

    def test_matching_lines_are_issued(self):
        self.complete_companies()
        werk = self.package("werkvertrag", entity=self.yb, no="YB-WERK")
        inv = self.draft(self.yb, [werk])
        inv.lines = json.dumps(json.loads(inv.lines) + [{"description": "Pauschale", "qty": 1, "unit": "pauschal", "unit_price": 50.0}])
        self.db.commit()
        self.assertEqual(F._line_contract_problems(self.db, inv, json.loads(inv.lines)), [])
        with mock.patch.object(F, "invoice_pdf", return_value=b"%PDF"), mock.patch.object(F, "store_bytes") as sb:
            sb.return_value.id = 1
            out = F.issue_invoice(inv.id, date(2026, 10, 2), self.fin, self.db)
        self.assertEqual(out["status"], "issued")


if __name__ == "__main__":
    unittest.main()
