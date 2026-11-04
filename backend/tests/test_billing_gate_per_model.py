"""阶段 0.8 / 0.9 / 0.7（HR）：承揽 / 服务不再给甲方建逐人核验，计费闸门按交付模式同一次改；甲方账号按「甲方 ∩ 仓库」
限范围；承揽 / 服务的 SLA 月报和甲方看板不给劳动投入。

一条验收一个测试（docs/实施总计划_打卡人员与WMS.md §3.1）：
· 0.8 承揽甲方账号能看到的工时核验 = 0 条
· 0.8 承揽工作包 3 次拣货进 OperationLog → 甲方看不到任何 VerificationCase，任何甲方范围的接口里都没有 emp_name
· 0.8 上个月的承揽账单草稿照样生成卸柜和计件行，并列出每一行依据的交付证明和发送日期
· 0.8 SLA 月报写的期限 = 合同字段
· 0.9 共享仓里，A 甲方看不到 B 甲方的任何核验、BI 和报表记录
· 0.7 承揽甲方收到的 PDF 里没有 Anwesenheit，也没有工时；承揽甲方调 /client-bi 拿不到 headcount / hours / uph / absence
另外：计费闸门既不是「n/a 不算确认 → 账单全停」，也不是「n/a 算确认 → 不验收就开票」；Werktage 按 A§3.4 的例子数；
派遣保留逐人逐天的甲方一侧。日期固定，不依赖今天。"""
import io
import json
import unittest
from datetime import date, datetime, timedelta
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401 - register every table
from backend.database import Base, _backfill_client_side_not_applicable
from backend.models.clock import ClockEvent
from backend.models.container import ContainerRecord
from backend.models.domain import (
    ClientAccountCustomer, CustomerContract, CustomerWarehouseLink, DeliveryProof, WorkAssignment, WorkPackage,
    WorkPackageRate,
)
from backend.models.employee import Employee
from backend.models.finance import Customer
from backend.models.operation import OperationLog, OperationType, QualityEvent
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.models.verification import VerificationCase
from backend.models.warehouse import Warehouse
from backend.models.work_job import WorkJob, WorkSession
from backend.routers import client_bi as BI
from backend.routers import finance as F
from backend.routers import sla as SLA
from backend.routers import verifications as V
from backend.schemas.verification import EmployerDecisionIn, PartyConfirmationIn
from backend.services import sla_report as S
from backend.services.delivery_proofs import deemed_acceptance_date
from backend.services.labor_law import public_holidays
from backend.services.ops_ingest import ensure_operation_verification_cases
from backend.services.verification_cases import ensure_timesheet_verification_cases

OCT_1, OCT_31 = date(2026, 10, 1), date(2026, 10, 31)


def _pdf_text(data: bytes) -> str:
    from pypdf import PdfReader
    return "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(data)).pages)


class Base08(unittest.TestCase):
    """W1 is shared: Amazon (Werkvertrag, package AMZ-W) and Temu (AÜG, package TMU-A). W2 belongs to Amazon only."""

    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        db = self.db = sessionmaker(bind=self.engine, autoflush=False, autocommit=False)()
        self.admin = User(username="adm", password_hash="x", display_name="Admin", role="admin")
        self.fin = User(username="fin", password_hash="x", display_name="Fin", role="fin")
        self.client_amz = User(username="amz", password_hash="x", display_name="Amazon Ops", role="client", client_warehouses="W1,W2")
        self.client_tmu = User(username="tmu", password_hash="x", display_name="Temu Ops", role="client", client_warehouses="W1")
        self.client_unbound = User(username="anon", password_hash="x", display_name="Anon", role="client", client_warehouses="W1")
        self.client_w2 = User(username="w2only", password_hash="x", display_name="W2 Ops", role="client", client_warehouses="W2")
        db.add_all([self.admin, self.fin, self.client_amz, self.client_tmu, self.client_unbound, self.client_w2,
                    Warehouse(code="W1", name="Essen", status="active"), Warehouse(code="W2", name="Dortmund", status="active")])
        self.amazon = Customer(name="Amazon EU", email="ops@amazon.example", warehouse_codes="W1,W2", is_active=True)
        self.temu = Customer(name="Temu DE", email="ops@temu.example", warehouse_codes="W1", is_active=True)
        db.add_all([self.amazon, self.temu])
        db.flush()
        db.add_all([CustomerWarehouseLink(customer_id=self.amazon.id, warehouse_code="W1"),
                    CustomerWarehouseLink(customer_id=self.temu.id, warehouse_code="W1"),
                    CustomerWarehouseLink(customer_id=self.amazon.id, warehouse_code="W2")])
        db.flush()
        self.werk_contract, self.werk = self.package(self.amazon, "werkvertrag", "AMZ-W", "W1")
        self.aueg_contract, self.aueg = self.package(self.temu, "aueg", "TMU-A", "W1")
        self.werk_w2_contract, self.werk_w2 = self.package(self.amazon, "werkvertrag", "AMZ-W2", "W2")
        self.ann = Employee(emp_no="YB-2026-001", name="Ann Werk", status="active", source_type="own", primary_warehouse="W1")
        self.bob = Employee(emp_no="YB-2026-002", name="Bob Leih", status="active", source_type="own", primary_warehouse="W1")
        db.add_all([self.ann, self.bob])
        db.flush()
        self.bob_placement = WorkAssignment(employee_id=self.bob.id, work_package_id=self.aueg.id, warehouse_code="W1",
                                            effective_from=date(2026, 1, 1), status="active")
        db.add(self.bob_placement)
        self.pick = OperationType(code="PICK", name="拣货", name_de="Kommissionierung", unit="件", standard_uph=100, client_rate=0.9)
        self.cnt = OperationType(code="CNT_U40", name="40 卸柜", unit="柜")
        db.add_all([self.pick, self.cnt])
        db.add_all([ClientAccountCustomer(user_id=self.client_amz.id, customer_id=self.amazon.id),
                    ClientAccountCustomer(user_id=self.client_tmu.id, customer_id=self.temu.id)])
        db.commit()
        self.n = 0

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    # ── fixtures ────────────────────────────────────────────────────────────────────────────────────────────────────
    def package(self, customer, model, no, code):
        contract = CustomerContract(contract_no=f"C-{no}", customer_id=customer.id, title=f"Vertrag {no}", delivery_model=model,
                                    effective_from=date(2026, 1, 1), status="active")
        self.db.add(contract)
        self.db.flush()
        package = WorkPackage(package_no=no, customer_contract_id=contract.id, customer_id=customer.id, warehouse_code=code,
                              name=f"Paket {no}", delivery_model=model, effective_from=date(2026, 1, 1), status="active")
        self.db.add(package)
        self.db.flush()
        return contract, package

    def rate(self, package, basis, amount, operation_code=None, unit="件"):
        self.db.add(WorkPackageRate(work_package_id=package.id, rate_kind="customer_receivable", rate_basis=basis, unit_code=unit,
                                    operation_code=operation_code, rate_amount=amount, effective_from=date(2026, 1, 1), status="active"))
        self.db.flush()

    def timesheet(self, emp, package, day=date(2026, 10, 14), hours=8.0, assignment=None):
        self.n += 1
        ts = Timesheet(ts_no=f"TS-{self.n:04d}", employee_id=emp.id, emp_no=emp.emp_no, emp_name=emp.name, work_date=day,
                       warehouse_code=package.warehouse_code, start_time="08:00", end_time="16:30", hours=hours, break_minutes=30,
                       settlement_type="hourly", approval_status="booked", source_type="own", work_package_id=package.id,
                       work_assignment_id=assignment.id if assignment else None)
        self.db.add(ts)
        self.db.flush()
        ensure_timesheet_verification_cases(self.db, ts, created_by=self.admin.id)
        return ts

    def op(self, emp, package, qty, day=date(2026, 10, 14), op_type=None, client="Amazon", **extra):
        self.n += 1
        t = op_type or self.pick
        log = OperationLog(op_no=f"OP-{self.n:04d}", employee_id=emp.id, emp_no=emp.emp_no, emp_name=emp.name, op_type_id=t.id,
                           op_code=t.code, work_date=day, warehouse_code=package.warehouse_code if package else extra.pop("warehouse"),
                           qty=qty, hours=extra.pop("hours", 0.0), ref_no=extra.pop("ref_no", f"ORD-{self.n}"), client=client,
                           source=extra.pop("source", "manual"), status="confirmed",
                           work_package_id=package.id if package else None, **extra)
        self.db.add(log)
        self.db.flush()
        ensure_operation_verification_cases(self.db, log, created_by=self.admin.id)
        return log

    def cases(self, reference_type, ref_id):
        return self.db.scalars(select(VerificationCase).where(VerificationCase.reference_type == reference_type,
                                                             VerificationCase.reference_id == ref_id)).all()

    def close(self, reference_type, ref_id, *, worker="confirmed", client=None):
        """Close the latest cases as the parties would; client=None keeps the client side as created."""
        for case in self.cases(reference_type, ref_id):
            case.worker_status = worker
            if client is not None:
                case.client_status = client
            case.employer_status, case.status = "confirmed", "closed"
        self.db.flush()

    def client_list(self, user):
        return V.list_verification_cases(date_from=None, date_to=None, status=None, kind=None, warehouse_code=None,
                                         user=user, db=self.db)

    def bi(self, user, warehouse=None, customer_id=None):
        return BI.overview(warehouse=warehouse, date_from="2026-10-01", date_to="2026-10-31", customer_id=customer_id,
                           user=user, db=self.db)

    def draft(self, as_of, include=None):
        return F.build_invoice_lines(self.db, ["W1"], OCT_1, OCT_31, include or {"hours": True, "containers": True, "operations": True},
                                     customer_id=self.amazon.id, as_of=as_of)


class WerkHasNoClientSideTests(Base08):
    def test_werk_client_sees_zero_time_cases_while_aueg_keeps_the_per_person_side(self):
        """0.8：承揽甲方账号能看到的工时核验 = 0 条；派遣保留逐人逐天（带姓名，不带工号、不带驻场编号）。"""
        werk_ts = self.timesheet(self.ann, self.werk)
        aueg_ts = self.timesheet(self.bob, self.aueg, assignment=self.bob_placement)
        self.db.commit()
        self.assertEqual({c.client_status for c in self.cases("timesheet", werk_ts.id)}, {"not_applicable"})
        self.assertEqual({c.client_status for c in self.cases("timesheet", aueg_ts.id)}, {"pending"})
        amazon = self.client_list(self.client_amz)
        self.assertEqual((amazon["total"], amazon["items"]), (0, []))
        temu = self.client_list(self.client_tmu)
        self.assertEqual(temu["total"], 1)
        item = temu["items"][0]
        self.assertEqual((item["reference_id"], item["delivery_model"], item["emp_name"]), (aueg_ts.id, "aueg", "Bob Leih"))
        self.assertNotIn("emp_no", item)
        self.assertNotIn("employee_id", item)
        self.assertNotIn("work_assignment_id", item["source_snapshot"])
        self.assertEqual(item["source_snapshot"]["reported_hours"], 8.0)   # AÜG: the client confirms the hours
        # the Werk case cannot be reached or confirmed by any client
        werk_case = self.cases("timesheet", werk_ts.id)[0]
        with self.assertRaises(HTTPException) as cm:
            V.confirm_party(werk_case.id, PartyConfirmationIn(decision="confirm"), self.client_amz, self.db)
        self.assertEqual(cm.exception.status_code, 404)
        confirmed = V.confirm_party(temu["items"][0]["id"], PartyConfirmationIn(decision="confirm"), self.client_tmu, self.db)
        self.assertEqual(confirmed["client_status"], "confirmed")

    def test_three_werk_picks_leave_no_client_case_and_no_name_in_any_client_scope(self):
        """0.8：承揽工作包 3 次拣货进 OperationLog → 甲方看不到任何 VerificationCase，任何甲方范围的接口里都没有 emp_name。"""
        logs = [self.op(self.ann, self.werk, 100) for _ in range(3)]
        for log in logs:
            self.close("operation", log.id)
        self.db.commit()
        self.assertEqual({c.client_status for log in logs for c in self.cases("operation", log.id)}, {"not_applicable"})
        listed = self.client_list(self.client_amz)
        self.assertEqual(listed["total"], 0)
        board = self.bi(self.client_amz, "W1")
        self.assertEqual(board["kpi"]["qty"], 300.0)   # the quantities are there, the people are not
        blob = json.dumps([listed, board], default=str, ensure_ascii=False)
        for secret in ("Ann Werk", "YB-2026-001", "emp_name", "emp_no", "employee_id", "work_assignment_id"):
            self.assertNotIn(secret, blob)

    def test_client_snapshot_never_has_the_placement_and_werk_never_hours(self):
        case = VerificationCase(case_no="X", reference_type="operation", reference_id=1, kind="piece", employee_id=1,
                                work_date=OCT_1, source_snapshot={"reported_qty": 5, "reported_hours": 2.0, "reported_start_time": "08:00",
                                                                  "reported_end_time": "10:00", "work_assignment_id": 7, "emp_no": "E"})
        aueg = V._snapshot_for(case, True, "aueg")
        werk = V._snapshot_for(case, True, "werkvertrag")
        self.assertEqual(aueg, {"reported_qty": 5, "reported_hours": 2.0, "reported_start_time": "08:00", "reported_end_time": "10:00"})
        self.assertEqual(werk, {"reported_qty": 5})
        self.assertIn("work_assignment_id", V._snapshot_for(case, False, "aueg"))   # internal view unchanged

    def test_employer_confirms_a_werk_case_without_the_client_but_not_over_a_worker_dispute(self):
        log = self.op(self.ann, self.werk, 40)
        self.db.commit()
        case = self.cases("operation", log.id)[0]
        out = V.employer_decision(case.id, EmployerDecisionIn(decision="confirm"), self.fin, self.db)
        self.assertEqual((out["status"], out["employer_status"], out["client_status"]), ("closed", "confirmed", "not_applicable"))
        other = self.op(self.ann, self.werk, 10)
        self.db.commit()
        disputed = self.cases("operation", other.id)[0]
        disputed.worker_status = "disputed"
        self.db.commit()
        with self.assertRaises(HTTPException) as cm:
            V.employer_decision(disputed.id, EmployerDecisionIn(decision="confirm"), self.fin, self.db)
        self.assertEqual(cm.exception.status_code, 409)
        resolved = V.employer_decision(disputed.id, EmployerDecisionIn(decision="resolve", comment="按班组长记录"), self.fin, self.db)
        self.assertEqual(resolved["employer_status"], "resolved")

    def test_regenerated_and_revised_cases_follow_the_model(self):
        log = self.op(self.ann, self.werk, 10)
        self.db.query(VerificationCase).delete()
        self.db.commit()
        V.generate_verification_cases(V.VerificationGenerateIn(date_from=OCT_1, date_to=OCT_31, warehouse_code="W1"), self.admin, self.db)
        case = self.cases("operation", log.id)[0]
        self.assertEqual(case.client_status, "not_applicable")
        V.employer_decision(case.id, EmployerDecisionIn(decision="confirm"), self.fin, self.db)
        revised = V.reopen_verification_case(case.id, self.admin, self.db)
        self.assertEqual((revised["revision_no"], revised["client_status"]), (2, "not_applicable"))

    def test_backfill_marks_pending_werk_cases_not_applicable_and_keeps_aueg(self):
        werk_ts = self.timesheet(self.ann, self.werk)
        aueg_ts = self.timesheet(self.bob, self.aueg, assignment=self.bob_placement)
        for case in self.cases("timesheet", werk_ts.id):   # as made before 0.8
            case.client_status, case.worker_status, case.status = "pending", "confirmed", "pending"
        self.db.commit()
        with self.engine.begin() as conn:
            self.assertEqual(_backfill_client_side_not_applicable(conn), 1)
            self.assertEqual(_backfill_client_side_not_applicable(conn), 0)   # idempotent
        self.db.expire_all()
        werk_case = self.cases("timesheet", werk_ts.id)[0]
        self.assertEqual((werk_case.client_status, werk_case.status), ("not_applicable", "awaiting_employer"))
        self.assertEqual(self.cases("timesheet", aueg_ts.id)[0].client_status, "pending")


class BillingGateTests(Base08):
    def setUp(self):
        super().setUp()
        self.rate(self.werk, "container", 300.0, operation_code="CNT_U40", unit="柜")
        self.rate(self.werk, "piece", 0.5, operation_code="PICK")
        self.container = ContainerRecord(cn_no="CN-0001", container_no="MSKU1234567", work_date=date(2026, 10, 14),
                                         warehouse_code="W1", container_type="40GP", load_type="unload", group_size=1,
                                         worker_ids=json.dumps([self.ann.id]), approval_status="wh_approved",
                                         work_package_id=self.werk.id)
        self.db.add(self.container)
        self.db.flush()
        self.container_log = self.op(self.ann, None, 1.0, op_type=self.cnt, warehouse="W1", source="container",
                                     external_ref=f"container:CN-0001:{self.ann.id}", ref_no="MSKU1234567")
        self.picks = [self.op(self.ann, self.werk, 100) for _ in range(3)]
        # the employer confirms every case; the worker has not answered (pay and billing never wait for that here)
        for log in [self.container_log, *self.picks]:
            for case in self.cases("operation", log.id):
                V.employer_decision(case.id, EmployerDecisionIn(decision="confirm"), self.fin, self.db)
        self.db.commit()

    def record_proof(self, sent_on=date(2026, 11, 2), **extra):
        return SLA.record_delivery_proof(SLA.DeliveryProofIn(customer_contract_id=self.werk_contract.id, warehouse_code="W1",
                                                             period_from=OCT_1, period_to=OCT_31, kind="leistungsnachweis",
                                                             sent_on=sent_on, **extra), self.fin, self.db)

    def test_werk_cases_are_not_applicable_and_without_a_proof_nothing_is_billed(self):
        """不能是「n/a 算确认 → 不验收就开票」：没有交付证明就不进草稿，并说明原因。"""
        self.assertEqual({c.client_status for c in self.cases("operation", self.container_log.id)}, {"not_applicable"})
        lines, warnings = self.draft(date(2026, 11, 20))
        self.assertEqual(lines, [])
        self.assertTrue(any("工作包 AMZ-W（承揽）2026-10 没有登记交付证明" in w for w in warnings), warnings)

    def test_last_months_werk_draft_bills_containers_and_pieces_and_lists_the_proof_and_its_date(self):
        """0.8：上个月的承揽账单草稿照样生成卸柜和计件行，并列出每一行依据的交付证明和发送日期。"""
        proof = self.record_proof()
        self.assertEqual((proof["deemed_werktage"], str(proof["deemed_on"])), (5, "2026-11-08"))
        # before the 5 Werktage are over: waiting, nothing billed (not 'n/a blocks everything' either: it is a date)
        lines, warnings = self.draft(date(2026, 11, 5))
        self.assertEqual(lines, [])
        self.assertTrue(any("2026-11-08 起视为认可" in w for w in warnings), warnings)
        lines, warnings = self.draft(date(2026, 11, 9))
        by_source = {l["source"]: l for l in lines}
        self.assertEqual(set(by_source), {"containers", "operations"})
        self.assertEqual((by_source["containers"]["qty"], by_source["containers"]["unit_price"]), (1, 300.0))
        self.assertEqual((by_source["operations"]["qty"], by_source["operations"]["unit_price"]), (300.0, 0.5))
        for line in lines:
            self.assertEqual([(a["proof_id"], a["sent_on"], a["deemed_on"], a["state"]) for a in line["acceptance"]],
                             [(proof["id"], "2026-11-02", "2026-11-08", "deemed")])
            self.assertEqual(line["delivery_model"], "werkvertrag")
        self.assertEqual(sum("依据Leistungsnachweis（交付证明） #%d" % proof["id"] in w and "2026-11-02 发出" in w for w in warnings), 2)

    def test_an_objection_blocks_and_a_corrected_accepted_proof_bills(self):
        first = self.record_proof()
        SLA.decide_delivery_proof(first["id"], SLA.ProofDecisionIn(decision="object", on=date(2026, 11, 3), note="柜数不对"), self.fin, self.db)
        lines, warnings = self.draft(date(2026, 11, 20))
        self.assertEqual(lines, [])
        self.assertTrue(any("提了异议" in w for w in warnings), warnings)
        with self.assertRaises(HTTPException):
            SLA.decide_delivery_proof(first["id"], SLA.ProofDecisionIn(decision="object"), self.fin, self.db)   # no note
        second = self.record_proof(sent_on=date(2026, 11, 3), document_ref="Leistungsnachweis 10/2026 v2")
        SLA.decide_delivery_proof(second["id"], SLA.ProofDecisionIn(decision="accept", on=date(2026, 11, 3)), self.fin, self.db)
        lines, _ = self.draft(date(2026, 11, 3))   # explicit acceptance: billable the same day
        self.assertEqual({a["proof_id"] for l in lines for a in l["acceptance"]}, {second["id"]})

    def test_werk_rows_need_the_employers_confirmation(self):
        self.record_proof(sent_on=date(2026, 10, 31))
        extra = self.op(self.ann, self.werk, 50)   # not confirmed by the employer
        self.db.commit()
        lines, warnings = self.draft(date(2026, 11, 20))
        self.assertEqual(next(l for l in lines if l["source"] == "operations")["qty"], 300.0)
        self.assertTrue(any("公司一侧还没确认" in w for w in warnings), warnings)
        self.assertIsNotNone(extra.id)

    def test_billing_never_exceeds_a_lower_confirmed_quantity(self):
        self.record_proof(sent_on=date(2026, 10, 31))
        case = self.cases("operation", self.picks[0].id)[0]
        case.client_payload = {"accepted_qty": 80}   # an older client answer below the record
        self.db.commit()
        lines, warnings = self.draft(date(2026, 11, 20))
        self.assertEqual(next(l for l in lines if l["source"] == "operations")["qty"], 200.0)
        self.assertTrue(any("低于源记录" in w for w in warnings), warnings)

    def test_an_older_per_row_client_objection_is_never_billed_over(self):
        self.record_proof(sent_on=date(2026, 10, 31))
        case = self.cases("operation", self.picks[1].id)[0]
        case.client_status = "disputed"   # a case from before 0.8 that the client objected to
        self.db.commit()
        lines, warnings = self.draft(date(2026, 11, 20))
        self.assertEqual(next(l for l in lines if l["source"] == "operations")["qty"], 200.0)
        self.assertTrue(any("甲方在核验台账里提了异议" in w for w in warnings), warnings)

    def test_aueg_rows_never_bill_on_a_not_applicable_client_side(self):
        self.rate(self.aueg, "hour", 30.0, unit="h")
        ts = self.timesheet(self.bob, self.aueg, assignment=self.bob_placement)
        self.close("timesheet", ts.id, client="not_applicable")
        self.db.commit()
        lines, warnings = F.build_invoice_lines(self.db, ["W1"], OCT_1, OCT_31, {"hours": True}, customer_id=self.temu.id,
                                                as_of=date(2026, 11, 20))
        self.assertEqual(lines, [])
        self.assertTrue(any("（派遣 / 旧数据）未完成工人、甲方、公司三方确认" in w for w in warnings), warnings)
        self.close("timesheet", ts.id, client="confirmed")
        self.db.commit()
        lines, _ = F.build_invoice_lines(self.db, ["W1"], OCT_1, OCT_31, {"hours": True}, customer_id=self.temu.id,
                                         as_of=date(2026, 11, 20))
        self.assertEqual([(l["source"], l["qty"], l["delivery_model"]) for l in lines], [("hours", 8.0, "aueg")])
        self.assertNotIn("acceptance", lines[0])

    def test_werktage_are_counted_as_in_the_plan_example(self):
        """A§3.4：10-29（周四）收到；北威州 11-05 起视为认可，下萨克森州（10-31 节假日）11-06 起。"""
        received = date(2026, 10, 29)
        self.assertEqual(deemed_acceptance_date(received, 5, lambda y: public_holidays(y, "NW")), date(2026, 11, 5))
        self.assertEqual(deemed_acceptance_date(received, 5, lambda y: public_holidays(y, "NI")), date(2026, 11, 6))
        self.assertEqual(deemed_acceptance_date(date(2026, 11, 2), 5, lambda y: set()), date(2026, 11, 8))   # Saturday counts

    def test_only_finance_records_proofs_and_a_proof_cannot_be_in_the_future(self):
        with self.assertRaises(HTTPException) as cm:
            SLA.record_delivery_proof(SLA.DeliveryProofIn(customer_contract_id=self.werk_contract.id, period_from=OCT_1,
                                                          period_to=OCT_31, sent_on=OCT_31), self.client_amz, self.db)
        self.assertEqual(cm.exception.status_code, 403)
        with self.assertRaises(HTTPException):
            self.record_proof(sent_on=date.today() + timedelta(days=3))


class SlaReportTests(Base08):
    def setUp(self):
        super().setUp()
        db = self.db
        for i, (client, emp) in enumerate((("Amazon", self.ann), ("Temu", self.bob)), start=1):
            started = datetime(2026, 10, 14, 8, 0)
            job = WorkJob(job_no=f"J{i}", warehouse_code="W1", client=client, title=f"Job {i}", status="done", sla_minutes=120,
                          done_qty=100, unit="件", started_at=started, finished_at=started + timedelta(minutes=90))
            db.add(job)
            db.flush()
            db.add(WorkSession(job_id=job.id, employee_id=emp.id, started_at=started, ended_at=started + timedelta(minutes=90), end_kind="finish"))
            db.add_all([ClockEvent(employee_id=emp.id, emp_name=emp.name, work_date=date(2026, 10, 14), clock_type="in", clock_time="08:00:00", warehouse_code="W1"),
                        ClockEvent(employee_id=emp.id, emp_name=emp.name, work_date=date(2026, 10, 14), clock_type="out", clock_time="16:30:00", warehouse_code="W1")])
        db.commit()

    def test_sla_deadline_is_the_contract_field(self):
        """0.8：SLA 月报写的期限 = 合同字段（不再是「10 Tagen」）。"""
        SLA.set_contract_werktage(self.werk_contract.id, SLA.ContractWerktageIn(deemed_acceptance_werktage=7), self.fin, self.db)
        r = S.build(self.db, 2026, 10, "W1", "Amazon")
        self.assertEqual(r["deemed_werktage"], 7)
        md, letter, pdf = S.to_markdown(r), SLA._cover_letter(r, None), _pdf_text(S.to_pdf(r))
        for text in (md, letter):
            self.assertIn("innerhalb von 7 Werktagen", text)
            self.assertNotIn("10 Tagen", text)
        self.assertIn("7 个 Werktage", md)
        self.assertIn("7 Werktagen", pdf.replace("\n", " "))
        self.assertNotIn("10 Tagen", pdf)
        # a contract without a value: the default 5
        self.assertEqual(S.build(self.db, 2026, 10, "W1", "Temu")["deemed_werktage"], 5)

    def test_werk_copy_has_no_attendance_or_hours_and_aueg_keeps_them(self):
        """0.7：承揽甲方收到的 PDF / Markdown 里没有 Anwesenheit、没有工时；派遣照旧。"""
        werk = S.build(self.db, 2026, 10, "W1", "Amazon")
        self.assertTrue(werk["labour_input_hidden"])
        md, pdf = S.to_markdown(werk), _pdf_text(S.to_pdf(werk))
        for word in ("打卡工时", "作业工时", "利用率"):
            self.assertNotIn(word, md)
        for word in ("Anwesenheit", "Anwes.", "Std. Auftrag", "Stunden"):
            self.assertNotIn(word, pdf)
        self.assertNotIn(" h ", md.replace("|", " "))
        self.assertGreater(werk["kpis"]["clock_hours"], 0)   # the internal page still has them
        aueg = S.build(self.db, 2026, 10, "W1", "Temu")
        self.assertFalse(aueg["labour_input_hidden"])
        self.assertIn("打卡工时", S.to_markdown(aueg))
        self.assertIn("Anwesenheit", _pdf_text(S.to_pdf(aueg)))

    def test_a_report_mailed_from_the_system_records_the_delivery_proof(self):
        from backend.routers import mail as R
        from backend.services import mail_service as M
        R.create_account(R.AccountIn(name="运营邮箱", address="ops@yuanbo.example", owner_dept="ops", smtp_host="smtp.example.com",
                                     username="ops@yuanbo.example", password="s3cret", is_default=True), self.admin, self.db)
        with mock.patch.object(M, "smtp_send"):
            out = SLA.send_report(SLA.SendReportIn(year=2026, month=10, warehouse_code="W1", client="Amazon"), self.admin, self.db)
        self.assertEqual(out["status"], "sent")
        proof = self.db.get(DeliveryProof, out["delivery_proofs"][0])
        self.assertEqual((proof.customer_contract_id, proof.kind, proof.source, proof.period_from, proof.period_to,
                          proof.work_package_id, proof.deemed_werktage),
                         (self.werk_contract.id, "sla_report", "sla_mail", OCT_1, OCT_31, self.werk.id, 5))
        listed = SLA.list_delivery_proofs(date_from=OCT_1, date_to=OCT_31, customer_id=None, user=self.fin, db=self.db)
        self.assertEqual([p["id"] for p in listed["items"]], [proof.id])
        self.assertEqual(listed["items"][0]["state"], "waiting" if date.today() < listed["items"][0]["deemed_on"] else "deemed")


class ClientScopeTests(Base08):
    """0.9：共享仓里，A 甲方看不到 B 甲方的任何核验、BI 和报表记录。"""

    def setUp(self):
        super().setUp()
        self.amz_logs = [self.op(self.ann, self.werk, 100, client="Amazon") for _ in range(2)]
        self.tmu_log = self.op(self.bob, self.aueg, 50, client="Temu", hours=4.0, work_assignment_id=self.bob_placement.id)
        for log in self.amz_logs:
            self.close("operation", log.id)
        self.close("operation", self.tmu_log.id, client="confirmed")
        self.tmu_open = self.op(self.bob, self.aueg, 7, client="Temu", work_assignment_id=self.bob_placement.id)   # pending AÜG case
        self.amz_w2 = self.op(self.ann, self.werk_w2, 20, client="Amazon")
        self.close("operation", self.amz_w2.id)
        self.db.add_all([QualityEvent(employee_id=self.bob.id, emp_name="Bob Leih", event_date=date(2026, 10, 14), warehouse_code="W1",
                                      client="Temu", event_type="mispick", severity="minor", qty=1),
                         QualityEvent(employee_id=self.ann.id, emp_name="Ann Werk", event_date=date(2026, 10, 14), warehouse_code="W1",
                                      client="Amazon", event_type="absence", severity="minor"),
                         QualityEvent(employee_id=self.ann.id, emp_name="Ann Werk", event_date=date(2026, 10, 15), warehouse_code="W1",
                                      client="Amazon", event_type="damage", severity="minor", qty=2)])
        self.db.commit()

    def test_shared_site_each_client_sees_only_its_own_cases(self):
        temu = self.client_list(self.client_tmu)
        self.assertEqual({i["reference_id"] for i in temu["items"]}, {self.tmu_log.id, self.tmu_open.id})
        self.assertEqual(self.client_list(self.client_amz)["total"], 0)   # Amazon's are Werk: none; Temu's: not Amazon's
        self.assertEqual(self.client_list(self.client_unbound)["total"], 0)   # shared site, no customer bound: nothing
        with self.assertRaises(HTTPException):
            V.get_verification_case(temu["items"][0]["id"], self.client_amz, self.db)
        with self.assertRaises(HTTPException):
            V.confirm_party(self.cases("operation", self.tmu_open.id)[0].id, PartyConfirmationIn(decision="confirm"),
                            self.client_amz, self.db)

    def test_shared_site_bi_and_exports_hold_only_the_own_customers_records(self):
        amazon, temu = self.bi(self.client_amz, "W1"), self.bi(self.client_tmu, "W1")
        self.assertEqual((amazon["kpi"]["qty"], temu["kpi"]["qty"]), (200.0, 50.0))
        self.assertEqual([r["key"] for r in amazon["by_client"]], ["Amazon"])
        self.assertEqual([r["key"] for r in temu["by_client"]], ["Temu"])
        self.assertEqual(temu["kpi"]["pending_records"], 0)
        self.assertEqual([q["type"] for q in temu["quality"]], ["错拣"])
        self.assertNotIn("Temu", json.dumps(amazon, ensure_ascii=False))
        self.assertNotIn("Amazon", json.dumps(temu, ensure_ascii=False))
        resp = BI.export(warehouse="W1", date_from="2026-10-01", date_to="2026-10-31", report="operations", export_format="csv",
                         granularity="operation", customer_id=None, user=self.client_tmu, db=self.db)
        csv_text = resp.body.decode("utf-8-sig")
        self.assertIn("拣货", csv_text)
        self.assertIn(",50", csv_text)
        self.assertNotIn(",200", csv_text)
        unbound = self.bi(self.client_unbound, "W1")
        self.assertEqual(unbound["kpi"]["qty"], 0)
        # an unbound account at a single-customer site still sees that customer's figures (legacy accounts keep working)
        self.assertEqual(self.bi(self.client_w2, "W2")["kpi"]["qty"], 20.0)

    def test_admin_binds_a_client_account_to_its_customer(self):
        accounts = {a["username"]: a for a in BI.client_accounts(self.admin, self.db)}
        self.assertEqual(accounts["anon"]["sites"][0]["shared_unbound"], True)
        out = BI.bind_client_account(self.client_unbound.id, BI.AccountCustomersIn(customer_ids=[self.temu.id]), self.admin, self.db)
        self.assertEqual([c["name"] for c in out["customers"]], ["Temu DE"])
        self.assertEqual(self.bi(self.client_unbound, "W1")["kpi"]["qty"], 50.0)
        with self.assertRaises(HTTPException):
            BI.bind_client_account(self.client_unbound.id, BI.AccountCustomersIn(customer_ids=[self.temu.id]), self.client_tmu, self.db)

    def test_werk_client_bi_has_no_labour_input_and_aueg_keeps_it(self):
        """0.7：承揽甲方调 /client-bi 拿不到 headcount / hours / uph / absence；金额一律不显示；派遣有工时和人数。"""
        self.db.add(ContainerRecord(cn_no="CN-9", container_no="MSKU9", work_date=date(2026, 10, 14), warehouse_code="W1",
                                    container_type="40GP", load_type="unload", group_size=3, worker_ids="[]", start_time="08:00",
                                    end_time="10:00", approval_status="wh_approved", work_package_id=self.werk.id))
        self.db.commit()
        amazon = self.bi(self.client_amz, "W1")
        self.assertFalse(amazon["labour_visible"])
        blob = json.dumps(amazon, ensure_ascii=False)
        for key in ("headcount", "total_hours", "\"hours\"", "uph", "efficiency", "avg_team", "client_amount", "缺勤"):
            self.assertNotIn(key, blob)
        self.assertEqual(amazon["containers"], [{"type": "40GP（卸）", "count": 1, "avg_minutes": 120.0}])
        self.assertEqual([q["type"] for q in amazon["quality"]], ["破损"])
        resp = BI.export(warehouse="W1", date_from="2026-10-01", date_to="2026-10-31", report="operations", export_format="csv",
                         granularity="operation", customer_id=None, user=self.client_amz, db=self.db)
        header = resp.body.decode("utf-8-sig").splitlines()[0]
        self.assertEqual(header, "日期/期间,仓库,作业,单位,作业量,差错量")
        settle = BI.export(warehouse="W1", date_from="2026-10-01", date_to="2026-10-31", report="settlement", export_format="csv",
                           granularity=None, customer_id=None, user=self.client_amz, db=self.db)
        self.assertNotIn("金额", settle.body.decode("utf-8-sig").splitlines()[0])
        temu = self.bi(self.client_tmu, "W1")
        self.assertTrue(temu["labour_visible"])
        self.assertEqual((temu["kpi"]["headcount"], temu["kpi"]["total_hours"]), (1, 4.0))
        self.assertNotIn("client_amount", json.dumps(temu))


if __name__ == "__main__":
    unittest.main()
