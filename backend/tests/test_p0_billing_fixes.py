"""阶段 0 第一批检查员结果（开票这条线）：money-3 / money-9 / money-10 / money-12，以及合同对话框的视为认可 Werktage、
qa_client 绑定它的甲方。

· money-3：公司（或承揽 / 服务里工人）确认的量 / 工时低于源记录 → 那一行不进账单草稿，草稿不会比确认的量高。
· money-9：甲方认可的日期不能是将来；已存的认可只从认可日起算。
· money-10：整份合同的新证明盖不过工作包级的异议；更宽范围、更新的异议也停住。
· money-12：供应商对账 / 结算、项目收入和供应商成本按 B2B 口径：派遣 = 甲方逐人确认；承揽 / 服务 = 计费闸门同样的交付证明认可。
日期固定（2026-10 的记录），不依赖今天之外的日期。"""
import json
import os
import unittest
from datetime import date, timedelta
from unittest import mock

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401 - register every table
from backend.database import Base
from backend.models.domain import ClientAccountCustomer, CustomerContract, DeliveryProof
from backend.models.employee import Employee
from backend.models.finance import Customer
from backend.models.settlement import ProjectSettlement, SupplierSettlement
from backend.models.supplier import Supplier
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.routers import delivery as D
from backend.routers import finance as F
from backend.routers import settlements as ST
from backend.routers import sla as SLA
from backend.routers import verifications as V
from backend.schemas.verification import EmployerDecisionIn, PartyConfirmationIn
from backend.services.delivery_proofs import proof_state
from backend.services.verification_cases import ensure_timesheet_verification_cases
from backend.tests import test_billing_gate_per_model as T

OCT_1, OCT_31 = T.OCT_1, T.OCT_31
PERIOD = "2026-10"


class BillingFixture(T.Base08):
    """The setting of test_billing_gate_per_model.BillingGateTests (a Werk container + 3 Werk picks of 100 the employer
    confirmed) without re-running that class's tests here."""

    def setUp(self):
        super().setUp()
        self.rate(self.werk, "container", 300.0, operation_code="CNT_U40", unit="柜")
        self.rate(self.werk, "piece", 0.5, operation_code="PICK")
        self.container = T.ContainerRecord(cn_no="CN-0001", container_no="MSKU1234567", work_date=date(2026, 10, 14),
                                           warehouse_code="W1", container_type="40GP", load_type="unload", group_size=1,
                                           worker_ids=json.dumps([self.ann.id]), approval_status="wh_approved",
                                           work_package_id=self.werk.id)
        self.db.add(self.container)
        self.db.flush()
        self.container_log = self.op(self.ann, None, 1.0, op_type=self.cnt, warehouse="W1", source="container",
                                     external_ref=f"container:CN-0001:{self.ann.id}", ref_no="MSKU1234567")
        self.picks = [self.op(self.ann, self.werk, 100) for _ in range(3)]
        for log in [self.container_log, *self.picks]:
            for case in self.cases("operation", log.id):
                V.employer_decision(case.id, EmployerDecisionIn(decision="confirm"), self.fin, self.db)
        self.db.commit()

    def record_proof(self, sent_on=date(2026, 11, 2), **extra):
        return SLA.record_delivery_proof(SLA.DeliveryProofIn(customer_contract_id=self.werk_contract.id, warehouse_code="W1",
                                                             period_from=OCT_1, period_to=OCT_31, kind="leistungsnachweis",
                                                             sent_on=sent_on, **extra), self.fin, self.db)


def _ops_qty(lines):
    return next((l["qty"] for l in lines if l["source"] == "operations"), 0.0)


class BelowSourceTests(BillingFixture):
    """money-3：BillingGate._below_source 也看公司 payable_qty / payable_hours，承揽 / 服务还看工人的数。"""

    def setUp(self):
        super().setUp()
        self.record_proof(sent_on=date(2026, 10, 31))   # deemed long before 11-20

    def test_employer_resolved_lower_payable_qty_is_not_billed_at_the_source(self):
        """公司处理异议时把可付件数定成 60（源记录 100，系统重复记了 40 件）：草稿不能还按 100 开（检查员 400 → 360）。"""
        log = self.op(self.ann, self.werk, 100)
        self.db.commit()
        case = self.cases("operation", log.id)[0]
        V.confirm_party(case.id, PartyConfirmationIn(decision="dispute", comment="只拣了 60 件", payload={"completed_qty": 60}),
                        self.worker_user(), self.db)
        V.employer_decision(case.id, EmployerDecisionIn(decision="resolve", comment="系统重复记了 40 件",
                                                        payload={"payable_qty": 60}), self.fin, self.db)
        lines, warnings = self.draft(date(2026, 11, 20))
        qty = _ops_qty(lines)
        self.assertLessEqual(qty, 300.0 + 60.0)   # never above what the company confirmed
        self.assertEqual(qty, 300.0)              # the row waits for the corrected source record (blocked, not too high)
        self.assertTrue(any("低于源记录" in w for w in warnings), warnings)

    def test_employer_lower_payable_qty_on_a_confirmed_case_blocks_too(self):
        log = self.op(self.ann, self.werk, 100)
        self.db.commit()
        case = self.cases("operation", log.id)[0]
        V.employer_decision(case.id, EmployerDecisionIn(decision="confirm", payload={"payable_qty": 90}), self.fin, self.db)
        self.assertEqual(_ops_qty(self.draft(date(2026, 11, 20))[0]), 300.0)

    def test_werk_case_resolved_over_the_workers_lower_figure_blocks(self):
        """承揽：工人说只有 60，公司不填数就结案 → 不按源记录 100 开票，等更正源记录。"""
        log = self.op(self.ann, self.werk, 100)
        self.db.commit()
        case = self.cases("operation", log.id)[0]
        V.confirm_party(case.id, PartyConfirmationIn(decision="dispute", comment="只拣了 60 件", payload={"completed_qty": 60}),
                        self.worker_user(), self.db)
        V.employer_decision(case.id, EmployerDecisionIn(decision="resolve", comment="按现场记录"), self.fin, self.db)
        lines, warnings = self.draft(date(2026, 11, 20))
        self.assertEqual(_ops_qty(lines), 300.0)
        self.assertTrue(any("低于源记录" in w for w in warnings), warnings)

    def test_werk_hours_with_a_lower_payable_hours_are_not_billed(self):
        """时间：公司可付工时 6（源记录 8）→ 那一行工时不进草稿；另一行公司确认的 8 小时照开。"""
        self.rate(self.werk, "hour", 30.0, unit="h")
        lower = self.timesheet(self.ann, self.werk)
        normal = self.timesheet(self.ann, self.werk, day=date(2026, 10, 15))
        self.db.commit()
        V.employer_decision(self.cases("timesheet", lower.id)[0].id,
                            EmployerDecisionIn(decision="resolve", comment="中间离开 2 小时", payload={"payable_hours": 6}),
                            self.fin, self.db)
        V.employer_decision(self.cases("timesheet", normal.id)[0].id, EmployerDecisionIn(decision="confirm"), self.fin, self.db)
        lines, warnings = self.draft(date(2026, 11, 20), include={"hours": True, "containers": False, "operations": False})
        self.assertEqual([(l["source"], l["qty"]) for l in lines], [("hours", 8.0)])
        self.assertTrue(any("低于源记录" in w for w in warnings), warnings)

    def worker_user(self):
        user = self.db.scalar(select(User).where(User.username == "ann"))
        if user is None:
            user = User(username="ann", password_hash="x", display_name="Ann", role="worker")
            self.db.add(user)
            self.db.flush()
            self.ann.user_id = user.id
            self.db.commit()
        return user


class FutureAcceptanceTests(BillingFixture):
    """money-9：认可日期不能是将来；认可只从认可日起算。"""

    def test_an_acceptance_dated_in_the_future_is_refused(self):
        proof = self.record_proof(sent_on=date(2026, 11, 2))
        with self.assertRaises(HTTPException) as cm:
            SLA.decide_delivery_proof(proof["id"], SLA.ProofDecisionIn(decision="accept", on=date.today() + timedelta(days=30)),
                                      self.fin, self.db)
        self.assertEqual(cm.exception.status_code, 422)
        self.assertIn("将来", cm.exception.detail)
        self.assertEqual(self.db.get(DeliveryProof, proof["id"]).status, "sent")
        with self.assertRaises(HTTPException):
            SLA.decide_delivery_proof(proof["id"], SLA.ProofDecisionIn(decision="object", on=date.today() + timedelta(days=3),
                                                                       note="柜数不对"), self.fin, self.db)

    def test_a_stored_acceptance_counts_only_from_its_date(self):
        """已存的一条「甲方认可」日期在 as_of 之后：as_of 那天按「已发出」判断（等期限），不能当天就开票。"""
        proof = self.record_proof(sent_on=date(2026, 11, 2))   # deemed on 11-08
        row = self.db.get(DeliveryProof, proof["id"])
        row.status, row.accepted_on = "accepted", date(2026, 11, 6)   # e.g. recorded before the date check existed
        self.db.commit()
        self.assertEqual(self.draft(date(2026, 11, 5))[0], [])
        self.assertEqual(proof_state(row, date(2026, 11, 5))["state"], "waiting")
        lines, _ = self.draft(date(2026, 11, 6))
        self.assertEqual({a["state"] for l in lines for a in l["acceptance"]}, {"accepted"})


class ProofScopeTests(BillingFixture):
    """money-10：哪条交付证明说了算。"""

    def package_proof(self, sent_on):
        return SLA.record_delivery_proof(SLA.DeliveryProofIn(customer_contract_id=self.werk_contract.id, warehouse_code="W1",
                                                             work_package_id=self.werk.id, period_from=OCT_1, period_to=OCT_31,
                                                             kind="leistungsnachweis", sent_on=sent_on), self.fin, self.db)

    def contract_proof(self, sent_on, kind="sla_report"):
        return SLA.record_delivery_proof(SLA.DeliveryProofIn(customer_contract_id=self.werk_contract.id, period_from=OCT_1,
                                                             period_to=OCT_31, kind=kind, sent_on=sent_on), self.fin, self.db)

    def decide(self, proof, decision, on, note=None):
        return SLA.decide_delivery_proof(proof["id"], SLA.ProofDecisionIn(decision=decision, on=on, note=note), self.fin, self.db)

    def test_a_newer_contract_wide_proof_does_not_lift_a_package_objection(self):
        package = self.package_proof(date(2026, 11, 2))
        self.decide(package, "object", date(2026, 11, 3), "柜数不对")
        self.contract_proof(date(2026, 11, 3))   # the month's SLA report for the whole contract, sent a day later
        lines, warnings = self.draft(date(2026, 11, 20))
        self.assertEqual(lines, [])
        self.assertTrue(any(f"#{package['id']}" in w and "提了异议" in w for w in warnings), warnings)
        # the contract-wide report is the correction: withdraw the objected package proof → billed on the report
        self.decide(package, "withdraw", date(2026, 11, 3), "已被整份合同的月报取代")
        lines, _ = self.draft(date(2026, 11, 20))
        self.assertEqual({l["source"] for l in lines}, {"containers", "operations"})

    def test_a_corrected_package_proof_after_a_contract_objection_bills(self):
        contract = self.contract_proof(date(2026, 11, 2))
        self.decide(contract, "object", date(2026, 11, 2), "件数不对")
        package = self.package_proof(date(2026, 11, 3))
        self.decide(package, "accept", date(2026, 11, 3))
        lines, _ = self.draft(date(2026, 11, 20))
        self.assertEqual({a["proof_id"] for l in lines for a in l["acceptance"]}, {package["id"]})

    def test_a_newer_contract_objection_blocks_an_accepted_package_proof(self):
        package = self.package_proof(date(2026, 11, 2))
        self.decide(package, "accept", date(2026, 11, 2))
        contract = self.contract_proof(date(2026, 11, 3))
        self.decide(contract, "object", date(2026, 11, 3), "整月的柜数不对")
        lines, warnings = self.draft(date(2026, 11, 20))
        self.assertEqual(lines, [])
        self.assertTrue(any(f"#{contract['id']}" in w and "提了异议" in w for w in warnings), warnings)


class B2BRuleTests(BillingFixture):
    """money-12：供应商对账 / 结算、项目收入和供应商成本只算甲方认可的行（派遣 = 甲方逐人确认；承揽 / 服务 = 交付证明）。"""

    def setUp(self):
        super().setUp()
        self.sup = Supplier(code="S1", name="Subunternehmer GmbH", status="active")
        self.db.add(self.sup)
        self.db.flush()
        self.sven = Employee(emp_no="S-001", name="Sven Sub", status="active", source_type="supplier", supplier_id=self.sup.id,
                             primary_warehouse="W1")
        self.db.add(self.sven)
        self.db.flush()
        self.werk_row = self.supplier_ts(self.werk, date(2026, 10, 14), 100.0)
        self.aueg_row = self.supplier_ts(self.aueg, date(2026, 10, 15), 80.0)
        self.close("timesheet", self.werk_row.id)                       # worker + employer; client side not applicable
        self.close("timesheet", self.aueg_row.id, client="confirmed")   # AÜG: the client confirmed this person's hours
        self.container.client_revenue = 300.0
        for case in self.cases("operation", self.container_log.id):
            case.worker_status = "confirmed"                            # every party but the (n/a) client confirmed
        self.db.commit()

    def supplier_ts(self, package, day, amount):
        self.n += 1
        ts = Timesheet(ts_no=f"TS-S{self.n:03d}", employee_id=self.sven.id, emp_no=self.sven.emp_no, emp_name=self.sven.name,
                       work_date=day, warehouse_code=package.warehouse_code, start_time="08:00", end_time="16:30", hours=8.0,
                       break_minutes=30, settlement_type="hourly", approval_status="booked", source_type="supplier",
                       supplier_id=self.sup.id, work_package_id=package.id, amount_total=amount)
        self.db.add(ts)
        self.db.flush()
        ensure_timesheet_verification_cases(self.db, ts, created_by=self.admin.id)
        return ts

    def supplier_settlement(self):
        ST.generate_supplier_settlements(period=PERIOD, overwrite=True, user=self.admin, db=self.db)
        return self.db.scalar(select(SupplierSettlement).where(SupplierSettlement.supplier_id == self.sup.id))

    def project(self):
        ST.generate_project_settlements(period=PERIOD, user=self.admin, db=self.db)
        row = self.db.scalar(select(ProjectSettlement).where(ProjectSettlement.warehouse_code == "W1"))
        return (row.client_revenue, row.supplier_labor_cost) if row is not None else (0.0, 0.0)   # nothing to analyse

    def test_werk_rows_without_client_acceptance_are_not_in_supplier_or_project_figures(self):
        ss = self.supplier_settlement()
        self.assertEqual((ss.timesheet_count, ss.total_amount), (1, 80.0))   # only the client-confirmed AÜG row
        self.assertEqual([w["amount"] for w in F._supplier_workers(self.db, ss, self.fin)], [80.0])
        self.assertEqual(self.project(), (0.0, 80.0))                        # no Werk container revenue without the proof

    def test_an_accepted_delivery_proof_lets_the_werk_rows_count(self):
        proof = self.record_proof(sent_on=date(2026, 11, 2))
        SLA.decide_delivery_proof(proof["id"], SLA.ProofDecisionIn(decision="accept", on=date(2026, 11, 2)), self.fin, self.db)
        ss = self.supplier_settlement()
        self.assertEqual((ss.timesheet_count, ss.total_amount), (2, 180.0))
        self.assertEqual(self.project(), (300.0, 180.0))

    def test_an_objected_proof_keeps_the_werk_rows_out_and_aueg_needs_the_clients_own_confirmation(self):
        proof = self.record_proof(sent_on=date(2026, 11, 2))
        SLA.decide_delivery_proof(proof["id"], SLA.ProofDecisionIn(decision="object", on=date(2026, 11, 2), note="件数不对"),
                                  self.fin, self.db)
        self.close("timesheet", self.aueg_row.id, client="not_applicable")   # an AÜG row never counts on an n/a client side
        self.db.commit()
        self.assertIsNone(self.supplier_settlement())
        self.assertEqual(self.project(), (0.0, 0.0))


class ContractWerktageFieldTests(unittest.TestCase):
    """合同对话框可以填视为认可 Werktage（1–30）；不填就保留原来的值。"""

    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.admin = User(username="adm", password_hash="x", display_name="Admin", role="admin")
        self.customer = Customer(name="Amazon EU", is_active=True)
        self.db.add_all([self.admin, self.customer])
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def body(self, **extra):
        return D.ContractIn(contract_no="k-1", customer_id=self.customer.id, title="Werkvertrag Lager", delivery_model="werkvertrag",
                            effective_from=date(2026, 1, 1), status="active", **extra)

    def test_create_and_update_set_the_deemed_acceptance_werktage(self):
        created = D.create_contract(self.body(deemed_acceptance_werktage=9), user=self.admin, db=self.db)
        self.assertEqual(created["deemed_acceptance_werktage"], 9)
        updated = D.update_contract(created["id"], self.body(deemed_acceptance_werktage=12), user=self.admin, db=self.db)
        self.assertEqual(updated["deemed_acceptance_werktage"], 12)
        kept = D.update_contract(created["id"], self.body(notes="ohne Feld"), user=self.admin, db=self.db)
        self.assertEqual(kept["deemed_acceptance_werktage"], 12)
        self.assertEqual(D.create_contract(D.ContractIn(**{**self.body().model_dump(), "contract_no": "K-2"}), user=self.admin,
                                           db=self.db)["deemed_acceptance_werktage"], 5)
        for bad in (0, 31):
            with self.assertRaises(ValidationError):
                self.body(deemed_acceptance_werktage=bad)


class QaClientSeedTests(unittest.TestCase):
    """种子：qa_client 绑定 TEST Amazon DE（共享 QA 仓里才看得到它自己的记录）；再跑一次不重复，管理员改过的绑定不动。"""

    def test_qa_client_is_bound_to_its_customer(self):
        from backend.seed import init_data as I
        env = {name: "pw-" + user for user, name in I.SEED_PASSWORD_ENV.items()}
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        db = sessionmaker(bind=engine)()
        try:
            with mock.patch.dict(os.environ, env):
                I.run_seed(db)
                db.commit()
                client = db.scalar(select(User).where(User.username == "qa_client"))
                bound = db.scalars(select(ClientAccountCustomer).where(ClientAccountCustomer.user_id == client.id)).all()
                self.assertEqual([db.get(Customer, b.customer_id).name for b in bound], ["TEST Amazon DE"])
                zalando = db.scalar(select(Customer).where(Customer.name == "TEST Zalando DE"))
                bound[0].customer_id = zalando.id   # an admin rebinds the account
                db.commit()
                I.run_seed(db)
                db.commit()
                again = db.scalars(select(ClientAccountCustomer).where(ClientAccountCustomer.user_id == client.id)).all()
                self.assertEqual([b.customer_id for b in again], [zalando.id])
        finally:
            db.close()
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
