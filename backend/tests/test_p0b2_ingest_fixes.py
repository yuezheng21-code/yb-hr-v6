"""实施总计划 0.12 / 0.6 第二批检查（接入线）的修正，一个发现一组测试，每个在 HEAD e3fbff1 上失败、修正后通过：

B2-I2  上线前（16d3799）按不规范工号入账的事件，WMS 规范化以后（2.1 / 2.2）用规范工号重推 → 仍是重复（SQLite 和 PostgreSQL，
       行和旧代码存的一模一样）
B2-I3  W2 账户的「重新匹配」不会把不在它数据范围内的 W1 员工挂到 W2 的导入行上（导入时同一行会被拒）
B2-P12 0.6 验收「开关之前、调仓之前的一条记录重新匹配 → 仍然成功」；已完成的驻场照样认；已经挂上人的行不被踢掉；
       调仓之前的记录晚推也收
B2-I4  0.12 以前建的、等于员工姓名的别名不再认人：两个同名 → 认不出、附 2 个候选人；HR 能列出这些别名
B2-I6  手工录入、改记录、卸柜分摊写进作业记录的工号都是规范写法
B2-I7  员工在 WMS 有按名单建的账号、又没有 HR 登录账号时，改工号写法 → 409（到 2.3 为止）

PostgreSQL：B2-I2 的迁移测试另在 HR_TEST_PG_URL（默认 postgresql://hr:hr@localhost/hrtest）的临时 schema 里跑，连不上就跳过。"""
import json
import os
import unittest
import uuid
from datetime import date, timedelta

from fastapi import HTTPException
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401 - register every table
from backend.database import Base, _migrate_operation_emp_no
from backend.models.container import ContainerRecord
from backend.models.domain import CustomerContract, CustomerWarehouseLink, WorkAssignment, WorkPackage
from backend.models.employee import Employee
from backend.models.finance import Customer
from backend.models.operation import IngestSource, OperationLog, OperationType, OperatorAlias
from backend.models.personnel import EmployeeContract
from backend.models.system_setting import SystemSetting
from backend.models.user import User
from backend.models.verification import VerificationCase
from backend.models.warehouse import Warehouse
from backend.models.wms_link import WmsInstance
from backend.routers import employees as E
from backend.routers import operations as O
from backend.routers.operations import _hash_key
from backend.schemas.operation import OperationLogIn, OperationLogUpdate, SyncContainersIn
from backend.seed.init_data import seed_operation_types
from backend.services import ops_ingest as I
from backend.services import sites as S
from backend.services import wms_downlink as D
from backend.services.access import business_date
from backend.tests.test_p0_ingest_emp_no import KEY, STEP, Base012

PG_URL = os.environ.get("HR_TEST_PG_URL", "postgresql://hr:hr@localhost/hrtest")
KEY_W2 = "wms-key-w2-b2"


def _pg(url: str) -> str:
    return "postgresql+psycopg2://" + url[len("postgresql://"):] if url.startswith("postgresql://") else url


# ── B2-I2 ─────────────────────────────────────────────────────────────────────────────────────────────────────────────
class RepushNormalisedTests(Base012):
    def old_row(self, n, ref, *, emp_no, operator, employee_id=None, raw=None, qty=7):
        """A row exactly as the code before 0.12 booked it and the 0.12 migration left it: the key built with the string
        as received, emp_no normalised, emp_no_raw the old emp_no."""
        person = raw if raw is not None else (emp_no or operator)
        self.db.add(OperationLog(op_no=f"OP-OLD-{n}", emp_no=I.normalize_emp_no(emp_no) if emp_no else None,
                                 emp_no_raw=emp_no, operator_ref=operator or emp_no, employee_id=employee_id,
                                 op_label="vas_relabel", op_code="vas_relabel", work_date=date(2026, 11, 2), warehouse_code="W1",
                                 qty=qty, source="api", source_system="generic", ingest_source_id=self.src.id,
                                 status="pending" if employee_id else "unmatched",
                                 external_ref=I.build_external_reference(self.ns, f"work:{ref}:{person}")))
        self.db.commit()

    def test_pre_012_event_repushed_with_the_normalised_number_is_a_duplicate(self):
        """B2-I2（检查员探针 probe_repush_normalised）：旧代码按 yb-2026-012 入账，2.1 / 2.2 以后 WMS 用 YB-2026-012 重推 → 重复。"""
        self.old_row(1, "vas:o-1:7", emp_no="yb-2026-012", operator="yb-2026-012", employee_id=self.ann.id)
        self.assertEqual(self.counts([{**STEP, "emp_no": "yb-2026-012", "operator": "yb-2026-012"}]), (0, 1))
        self.assertEqual(self.counts([{**STEP, "emp_no": "YB-2026-012", "operator": "YB-2026-012", "external_ref": "wms:W1:101"}]),
                         (0, 1), "the same 7 pieces are booked a second time")
        self.assertEqual(self.counts([{**STEP, "emp_no": "YB-2026-012", "external_ref": "wms:W1:other-id"}]), (0, 1))
        self.assertEqual(self.db.scalar(select(func.sum(OperationLog.qty))), 7)

    def test_every_stored_spelling_counts_and_only_spellings_of_the_number(self):
        """Full-width and operator-only old rows (matched later by the re-match) count too; another person's number, and an
        operator account that is not a spelling of the number, never make a record a duplicate."""
        self.old_row(2, "vas:o-2:4", emp_no="ＹＢ－２０２６－０１２", operator="ＹＢ－２０２６－０１２", employee_id=self.ann.id)
        # an operator-only row (no emp_no then) that the 0.12 re-match attached to Ann: emp_no = YB-2026-012 since
        self.db.add(OperationLog(op_no="OP-OLD-3", emp_no="YB-2026-012", operator_ref="Yb–2026—012", employee_id=self.ann.id,
                                 op_label="vas_relabel", op_code="vas_relabel", work_date=date(2026, 11, 2), warehouse_code="W1",
                                 qty=3, source="api", source_system="generic", ingest_source_id=self.src.id, status="pending",
                                 external_ref=I.build_external_reference(self.ns, "work:vas:o-3:4:Yb–2026—012")))
        # Ben's old row on another reference, with a WMS account as operator
        self.old_row(4, "vas:o-4:4", emp_no="yb-2026-030", operator="wms-uuid-9", employee_id=self.ben.id, raw="yb-2026-030")
        self.db.commit()
        self.assertEqual(self.counts([{**STEP, "work_ref": "vas:o-2:4", "emp_no": "YB-2026-012", "external_ref": "n2"}]), (0, 1))
        self.assertEqual(self.counts([{**STEP, "work_ref": "vas:o-3:4", "emp_no": "YB-2026-012", "external_ref": "n3"}]), (0, 1))
        self.assertEqual(self.counts([{**STEP, "work_ref": "vas:o-4:4", "emp_no": "YB-2026-030", "external_ref": "n4"}]), (0, 1))
        # Ann on Ben's reference is another person's step: booked
        self.assertEqual(self.counts([{**STEP, "work_ref": "vas:o-4:4", "emp_no": "YB-2026-012", "external_ref": "n5"}]), (1, 0))
        # F-I3: the spellings come from the event's own keys (vas:o-9:1): Ben's old row there, and an operator-only row
        # of a WMS account on the same reference that is not a spelling of his number
        self.old_row(9, "vas:o-9:1", emp_no="yb-2026-030", operator="wms-uuid-9", employee_id=self.ben.id, raw="yb-2026-030")
        self.old_row(10, "vas:o-9:1", emp_no=None, operator="wms-uuid-9")
        keys = I.duplicate_keys(self.db, {**STEP, "work_ref": "vas:o-9:1", "emp_no": "YB-2026-030", "operator": "wms-uuid-9"},
                                "api", {"work_ref": "work_ref", "op": "op", "emp_no": "emp_no", "operator": "operator"}, self.ns)
        self.assertIn(I.build_external_reference(self.ns, "work:vas:o-9:1:yb-2026-030"), keys)
        self.assertNotIn(I.build_external_reference(self.ns, "work:vas:o-9:1:wms-uuid-9"), keys)
        # an old operator-only row nobody has matched yet: found by the operator of the new push when it spells the number
        self.db.add(OperationLog(op_no="OP-OLD-6", operator_ref="yb-2026-012", op_label="vas_relabel", op_code="vas_relabel",
                                 work_date=date(2026, 11, 2), warehouse_code="W1", qty=2, source="api", status="unmatched",
                                 ingest_source_id=self.src.id,
                                 external_ref=I.build_external_reference(self.ns, "work:vas:o-6:1:yb-2026-012")))
        self.db.commit()
        self.assertEqual(self.counts([{**STEP, "work_ref": "vas:o-6:1", "emp_no": "YB-2026-012", "operator": "yb-2026-012",
                                       "external_ref": "n6"}]), (0, 1))


class OldCodeRepushMigrationTests(unittest.TestCase):
    """B2-I2 with the rows exactly as the code of 16d3799 booked them (taken from a database that code filled: the checker's
    phase_a_old.py), an old-schema database migrated by init_db's 0.12 step, then every event re-pushed with the
    normalised number (what the WMS sends after 2.1 / 2.2) → each a duplicate, no piece booked twice."""

    # (op_no, emp_no, operator_ref, employee, status, key after the namespace, op_code, op_label, qty) as 16d3799 stored them
    OLD_ROWS = [
        ("OP-202611-000001", "yb-2026-012", "yb-2026-012", None, "unmatched", "work:vas:o-1:7:yb-2026-012", "LABEL", "vas_relabel", 7),
        ("OP-202611-000002", "YB-2026-030", "YB-2026-030", "ben", "pending", "work:vas:o-2:5:YB-2026-030", "LABEL", "vas_relabel", 5),
        ("OP-202611-000003", None, "zhang01", None, "unmatched", "work:vas:o-3:5:zhang01", "LABEL", "vas_relabel", 5),
        ("OP-202611-000004", "ｙｂ－２０２６－０１２", "ｙｂ－２０２６－０１２", None, "unmatched", "wms:W1:4", "PICK", "pick", 11),
        ("OP-202611-000005", "YB-2026-040", "Cara Nam", "cara", "pending", "wms:W1:5", "PICK", "pick", 13),
        ("OP-202611-000006", "yb-2026-099", "yb-2026-099", "lo", "pending", "work:vas:o-6:3:yb-2026-099", "LABEL", "vas_relabel", 3),
        ("OP-202611-000007", "YB-2026-030", "YB-2026-030", "ben", "unmatched", "wms:W1:7", "receipt", "receipt", 40),
        ("OP-202611-000008", "yb-2026-030", "yb-2026-030", None, "unmatched", "work:vas:o-8:2:yb-2026-030", "LABEL", "vas_relabel", 2),
    ]
    EVENTS = [   # what the WMS pushed then (phase_a_old.py)
        {"external_ref": "wms:W1:1", "work_ref": "vas:o-1:7", "emp_no": "yb-2026-012", "operator": "yb-2026-012", "op": "vas_relabel", "qty": 7},
        {"external_ref": "wms:W1:2", "work_ref": "vas:o-2:5", "emp_no": "YB-2026-030", "operator": "YB-2026-030", "op": "vas_relabel", "qty": 5},
        {"external_ref": "wms:W1:3", "work_ref": "vas:o-3:5", "operator": "zhang01", "op": "vas_relabel", "qty": 5},
        {"external_ref": "wms:W1:4", "emp_no": "ｙｂ－２０２６－０１２", "operator": "ｙｂ－２０２６－０１２", "op": "pick", "qty": 11},
        {"external_ref": "wms:W1:5", "operator": "Cara Nam", "op": "pick", "qty": 13},
        {"external_ref": "wms:W1:6", "work_ref": "vas:o-6:3", "emp_no": "yb-2026-099", "operator": "yb-2026-099", "op": "vas_relabel", "qty": 3},
        {"external_ref": "wms:W1:7", "emp_no": "YB-2026-030", "operator": "YB-2026-030", "op": "receipt", "qty": 40},
        {"external_ref": "wms:W1:8", "work_ref": "vas:o-8:2", "emp_no": "yb-2026-030", "operator": "yb-2026-030", "op": "vas_relabel", "qty": 2},
    ]

    def run_case(self, engine):
        Base.metadata.create_all(engine)
        with engine.begin() as conn:   # the operation_logs table of 16d3799: no emp_no_raw / pay_only, emp_no VARCHAR(20)
            if conn.dialect.name == "sqlite":
                conn.execute(text("ALTER TABLE operation_logs DROP COLUMN emp_no_raw"))
                conn.execute(text("ALTER TABLE operation_logs DROP COLUMN pay_only"))
            else:
                conn.execute(text("ALTER TABLE operation_logs DROP COLUMN emp_no_raw, DROP COLUMN pay_only"))
                conn.execute(text("ALTER TABLE operation_logs ALTER COLUMN emp_no TYPE VARCHAR(20)"))
        db = sessionmaker(bind=engine)()
        people = {"ann": Employee(emp_no="YB-2026-012", name="Ann Werk", status="active", source_type="own", primary_warehouse="W1"),
                  "ben": Employee(emp_no="YB-2026-030", name="Ben Müller", status="active", source_type="own", primary_warehouse="W1"),
                  "lo": Employee(emp_no="yb-2026-099", name="Lo Wer", status="active", source_type="own", primary_warehouse="W1"),
                  "cara": Employee(emp_no="YB-2026-040", name="Cara Nam", status="active", source_type="own", primary_warehouse="W1"),
                  "cara2": Employee(emp_no="YB-2026-041", name="Cara Nam", status="active", source_type="own", primary_warehouse="W1")}
        db.add(Warehouse(code="W1", name="Essen", status="active"))
        db.flush()
        db.add_all(list(people.values()))
        src = IngestSource(name="Essen WMS", system="generic", key_prefix="k", key_hash=_hash_key(KEY), default_warehouse="W1",
                           enabled=True, scopes="ops:write,containers:write")
        db.add(src)
        db.commit()
        ns = f"{src.id}:generic:W1"
        with engine.begin() as conn:
            for no, emp_no, operator, who, status, key, code, label, qty in self.OLD_ROWS:
                conn.execute(text(
                    "INSERT INTO operation_logs (op_no, employee_id, emp_no, emp_name, operator_ref, op_code, op_label, work_date, "
                    "warehouse_code, qty, error_qty, hours, source, source_system, external_ref, source_event_id, ingest_source_id, "
                    "status, match_issue, created_by, created_at) VALUES (:no, :emp, :e, :name, :o, :code, :label, '2026-10-30', "
                    "'W1', :qty, 0, 0, 'api', 'generic', :x, :event, :src, :status, :issue, 'API:Essen WMS', CURRENT_TIMESTAMP)"),
                    {"no": no, "emp": people[who].id if who else None, "e": emp_no, "name": people[who].name if who else None,
                     "o": operator, "code": code, "label": label, "qty": qty, "x": I.build_external_reference(ns, key),
                     "event": f"wms:W1:{int(no[-1])}", "src": src.id, "status": status,
                     "issue": None if status == "pending" else f"员工未识别: {emp_no or operator}"})
        with engine.begin() as conn:
            self.assertTrue(_migrate_operation_emp_no(conn))
        seed_operation_types(db)
        db.commit()
        base = {"work_date": "2026-10-30", "warehouse_code": "W1"}
        pieces = db.scalar(select(func.sum(OperationLog.qty)))
        normalised = []
        for event in self.EVENTS:
            record = {**base, **event}
            if record.get("emp_no"):
                record["emp_no"] = I.normalize_emp_no(record["emp_no"])
                record["operator"] = I.normalize_emp_no(record["operator"])
            out = O.ingest(payload={"records": [record]}, x_api_key=KEY, dry_run=False, db=db)
            normalised.append((event["external_ref"], out["created"], out["duplicates"]))
        self.assertEqual([n for n in normalised if n[1:] != (0, 1)], [], "re-pushed with the normalised number: booked again")
        # as received, in one batch, still duplicates too
        out = O.ingest(payload={"records": [{**base, **e} for e in self.EVENTS]}, x_api_key=KEY, dry_run=False, db=db)
        self.assertEqual((out["created"], out["duplicates"]), (0, len(self.EVENTS)))
        self.assertEqual(db.scalar(select(func.sum(OperationLog.qty))), pieces)
        self.assertEqual(db.scalar(select(func.count(OperationLog.id))), len(self.OLD_ROWS))
        db.close()

    def test_sqlite(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        try:
            self.run_case(engine)
        finally:
            engine.dispose()

    def test_postgresql(self):
        schema = f"t_b2i2_{uuid.uuid4().hex[:10]}"
        try:
            admin = create_engine(_pg(PG_URL), connect_args={"connect_timeout": 3})
            with admin.begin() as c:
                c.execute(text(f'CREATE SCHEMA "{schema}"'))
        except Exception as exc:  # noqa: BLE001 — no PostgreSQL here; the SQLite case above remains
            raise unittest.SkipTest(f"PostgreSQL not reachable: {exc.__class__.__name__}")
        engine = create_engine(_pg(PG_URL), connect_args={"connect_timeout": 3, "options": f"-csearch_path={schema}"})
        try:
            self.run_case(engine)
        finally:
            engine.dispose()
            with admin.begin() as c:
                c.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            admin.dispose()


# ── B2-I3 ─────────────────────────────────────────────────────────────────────────────────────────────────────────────
class RematchScopeTests(Base012):
    def setUp(self):
        super().setUp()
        self.w2 = User(username="w2", password_hash="x", display_name="W2 Lager", role="wh", bound_warehouse="W2")
        self.db.add(self.w2)
        self.db.commit()

    def personless_w2_row(self, no="OP-X1"):
        """A W2 file-import row of Ann's number that the exact match before 0.12 could not resolve (lower case)."""
        log = OperationLog(op_no=no, emp_no="YB-2026-012", emp_no_raw="yb-2026-012", op_label="pick", work_date=date(2026, 11, 2),
                           warehouse_code="W2", qty=5, source="import", status="unmatched", match_issue="员工未识别: yb-2026-012")
        self.db.add(log)
        self.db.commit()
        return log

    def test_w2_account_rematch_does_not_attach_a_w1_person(self):
        """B2-I3（检查员探针 probe_rematch_scope）：W2 账户导入 Ann 的号会被拒；它的「重新匹配」也不能把 Ann 挂到 W2 的行上。"""
        from backend.services.access import scoped_employee_related
        allowed = set(self.db.scalars(scoped_employee_related(select(Employee.id), self.w2, Employee.id, None)).all())
        out = I.ingest_records(self.db, [{"工号": "YB-2026-012", "日期": "2026-11-02", "作业类型": "pick", "数量": 5}],
                               source="import", system="generic", default_warehouse="W2", allowed_employee_ids=allowed)
        self.assertEqual((out["created"], [e["error"] for e in out["errors"]]), (0, ["员工不在当前账户的数据范围内"]))
        self.db.rollback()
        log = self.personless_w2_row()
        res = O.rematch_logs(user=self.w2, db=self.db)
        self.db.refresh(log)
        self.assertEqual((res["checked"], res["matched"]), (1, 0))
        self.assertEqual((log.employee_id, log.status, log.emp_no, log.emp_name), (None, "unmatched", "YB-2026-012", None))
        self.assertEqual(log.match_issue, "员工不在当前账户的数据范围内")
        self.assertEqual(self.db.scalar(select(func.count(VerificationCase.id))), 0)
        # HR (every employee in scope) re-matches the same row: Ann, with her cases
        res = O.rematch_logs(user=self.hr, db=self.db)
        self.db.refresh(log)
        self.assertEqual((res["matched"], log.employee_id, log.status), (1, self.ann.id, "pending"))
        self.assertGreater(res["verification_cases_created"], 0)

    def test_placed_at_the_rows_warehouse_that_day_is_admitted(self):
        """The import admits a person placed at the row's warehouse that day (placement windows); so does the re-match."""
        customer = Customer(name="Kunde W2")
        self.db.add(customer)
        self.db.flush()
        self.db.add(CustomerWarehouseLink(customer_id=customer.id, warehouse_code="W2"))
        self.db.flush()
        contract = CustomerContract(contract_no="C-W2", customer_id=customer.id, title="W2", delivery_model="werkvertrag",
                                    effective_from=date(2026, 10, 1))
        self.db.add(contract)
        self.db.flush()
        pkg = WorkPackage(package_no="WV-W2", customer_contract_id=contract.id, customer_id=customer.id, warehouse_code="W2",
                          name="Paket W2", delivery_model="werkvertrag", effective_from=date(2026, 10, 1), status="active")
        self.db.add(pkg)
        self.db.flush()
        self.db.add(WorkAssignment(employee_id=self.ann.id, work_package_id=pkg.id, warehouse_code="W2",
                                   effective_from=date(2026, 11, 1), effective_until=date(2026, 11, 2), status="completed"))
        self.db.commit()
        log = self.personless_w2_row()
        O.rematch_logs(user=self.w2, db=self.db)
        self.db.refresh(log)
        self.assertEqual((log.employee_id, log.status), (self.ann.id, "pending"))


# ── B2-P12 ────────────────────────────────────────────────────────────────────────────────────────────────────────────
class RematchSiteOfTheDayTests(Base012):
    """Ann worked at W2 until two weeks ago (contract V-1, W2), then moved to W1 (contract V-2; home warehouse now W1). The
    switch 「只凭驻场进场」 is on from today. W2's WMS pushes with its own ingest source."""

    def setUp(self):
        super().setUp()
        self.today = business_date()
        self.moved = self.today - timedelta(days=14)
        self.db.add_all([
            EmployeeContract(contract_no="V-1", employee_id=self.ann.id, contract_type="unbefristet",
                             start_date=self.today - timedelta(days=200), end_date=self.moved - timedelta(days=1),
                             warehouse_code="W2", status="ended"),
            EmployeeContract(contract_no="V-2", employee_id=self.ann.id, contract_type="unbefristet", start_date=self.moved,
                             warehouse_code="W1", status="active")])
        self.src2 = IngestSource(name="Köln WMS", system="generic", key_prefix="k2", key_hash=_hash_key(KEY_W2),
                                 default_warehouse="W2", enabled=True, scopes="ops:write")
        self.db.add(self.src2)
        self.db.add(SystemSetting(key=S.PLACEMENT_ONLY_KEY, updated_by="Admin", value=json.dumps({
            "enabled": True, "effective_from": self.today.isoformat(), "confirmed_by": "Admin",
            "confirmations": {k: True for k in S.SWITCH_CONFIRMATIONS}, "override": None})))
        self.db.commit()
        self.record_day = self.moved - timedelta(days=3)

    def w2_row(self, day, *, no="OP-W2-1", emp_no_raw="yb-2026-012", employee_id=None, op_label="pick"):
        log = OperationLog(op_no=no, emp_no=I.normalize_emp_no(emp_no_raw), emp_no_raw=emp_no_raw, employee_id=employee_id,
                           op_label=op_label, op_code=op_label, work_date=day, warehouse_code="W2", qty=5, source="api",
                           source_system="generic", ingest_source_id=self.src2.id, status="unmatched",
                           external_ref=f"{self.src2.id}:generic:W2:wms:W2:{no}", match_issue="员工未识别: yb-2026-012")
        self.db.add(log)
        self.db.commit()
        return log

    def test_record_from_before_the_switch_and_the_transfer_rematches(self):
        """0.6 验收：开关之前、调仓之前的一条记录重新匹配 → 仍然成功（sites.match_sites：那天合同上的仓是 W2）。"""
        self.assertTrue(S.placement_only_on(self.db, self.today))
        log = self.w2_row(self.record_day)
        res = O.rematch_logs(user=self.hr, db=self.db)
        self.db.refresh(log)
        self.assertEqual((res["matched"], log.employee_id, log.status, log.match_issue), (1, self.ann.id, "pending", None))
        # a W2 record from after the transfer is not Ann's site of that day: still refused, as before
        later = self.w2_row(self.moved + timedelta(days=2), no="OP-W2-2")
        O.rematch_logs(user=self.hr, db=self.db)
        self.db.refresh(later)
        self.assertEqual((later.employee_id, later.status, later.match_issue), (None, "unmatched", "员工映射不属于接入源绑定仓库"))

    def test_late_push_of_a_record_from_before_the_transfer_is_taken(self):
        """B2-P12 (the ingest admission): the W2 WMS pushes the pre-transfer record only now → booked, not a row error."""
        rec = {"external_ref": "wms:W2:late", "emp_no": "YB-2026-012", "op": "pick", "qty": 9,
               "work_date": self.record_day.isoformat(), "warehouse_code": "W2"}
        out = O.ingest(payload={"records": [rec]}, x_api_key=KEY_W2, dry_run=False, db=self.db)
        self.assertEqual((out["created"], out["errors"]), (1, []))
        log = self.db.scalar(select(OperationLog).where(OperationLog.source_event_id == "wms:W2:late"))
        self.assertEqual(log.employee_id, self.ann.id)
        # after the transfer: still the same per-record error
        out = O.ingest(payload={"records": [{**rec, "external_ref": "wms:W2:after", "work_date": self.today.isoformat()}]},
                       x_api_key=KEY_W2, dry_run=False, db=self.db)
        self.assertEqual((out["created"], [e["error"] for e in out["errors"]]), (0, ["员工不在当前账户的数据范围内"]))

    def test_completed_placement_and_an_attached_person_stay(self):
        """A completed placement at the source warehouse still covers its past days (the ingest takes those late pushes),
        and a row whose person was attached when it was booked keeps that person on the re-match (only its operation
        type was open)."""
        ben_day = self.today - timedelta(days=5)
        customer = Customer(name="Kunde Köln")
        self.db.add(customer)
        self.db.flush()
        self.db.add(CustomerWarehouseLink(customer_id=customer.id, warehouse_code="W2"))
        self.db.flush()
        contract = CustomerContract(contract_no="C-K", customer_id=customer.id, title="K", delivery_model="werkvertrag",
                                    effective_from=ben_day - timedelta(days=30))
        self.db.add(contract)
        self.db.flush()
        pkg = WorkPackage(package_no="WV-K", customer_contract_id=contract.id, customer_id=customer.id, warehouse_code="W2",
                          name="Köln", delivery_model="werkvertrag", effective_from=ben_day - timedelta(days=30), status="active")
        self.db.add(pkg)
        self.db.flush()
        self.db.add(WorkAssignment(employee_id=self.ben.id, work_package_id=pkg.id, warehouse_code="W2",
                                   effective_from=ben_day - timedelta(days=10), effective_until=ben_day, status="completed"))
        self.db.commit()
        placed = self.w2_row(ben_day, no="OP-W2-3", emp_no_raw="yb-2026-030")
        typed = OperationType(code="KOELN_X", name="Köln Sonder", category="other", unit="件", is_active=True)
        attached = self.w2_row(ben_day, no="OP-W2-4", emp_no_raw="YB-2026-030", employee_id=self.ben.id, op_label="koeln_x")
        attached.match_issue = "作业类型未识别: koeln_x"
        self.db.add(typed)
        self.db.commit()
        O.rematch_logs(user=self.hr, db=self.db)
        self.db.refresh(placed)
        self.db.refresh(attached)
        self.assertEqual((placed.employee_id, placed.status), (self.ben.id, "pending"))
        self.assertEqual((attached.employee_id, attached.status, attached.op_code), (self.ben.id, "pending", "KOELN_X"))


# ── B2-I4 ─────────────────────────────────────────────────────────────────────────────────────────────────────────────
class LegacyNameAliasTests(Base012):
    def test_an_old_alias_equal_to_a_name_no_longer_matches(self):
        """B2-I4（检查员探针 probe_misc (a)）：0.12 以前建的别名「Anna Schmidt」，两个同名 → 认不出、附 2 个候选人，别名不再认人。"""
        self.db.add(OperatorAlias(system="*", alias="Anna Schmidt", employee_id=self.anna1.id))   # made before 0.12
        self.db.add(OperatorAlias(system="*", alias="wms-77", employee_id=self.ben.id))           # an external account
        self.db.commit()
        out = self.push([{"external_ref": "n-90", "operator": "Anna Schmidt", "work_date": "2026-11-02", "op": "pick", "qty": 4}])
        self.assertEqual((out["created"], out["unmatched"]), (1, 1))
        self.assertEqual(out["unmatched_records"][0]["candidates"], 2)
        log = self.logs()[-1]
        self.assertEqual((log.employee_id, log.status), (None, "unmatched"))
        self.assertIn("2 个同名候选人", log.match_issue)
        self.assertIn("别名是员工姓名", log.match_issue)
        queue = O.unmatched_people(limit=100, user=self.hr, db=self.db)
        self.assertEqual(sorted(c["employee_id"] for c in queue["items"][0]["candidates"]), sorted([self.anna1.id, self.anna2.id]))
        # the re-match does not use it either; HR gets the list of these aliases
        res = O.rematch_logs(user=self.hr, db=self.db)
        self.db.refresh(log)
        self.assertIsNone(log.employee_id)
        self.assertEqual([(a["alias"], a["employee_id"]) for a in res["name_aliases"]], [("Anna Schmidt", self.anna1.id)])
        self.assertEqual([a["alias"] for a in I.name_aliases(self.db)], ["Anna Schmidt"])
        self.assertEqual({a["alias"]: a["is_name"] for a in O.list_aliases(user=self.hr, db=self.db)},
                         {"Anna Schmidt": True, "wms-77": False})
        # an external account alias still matches
        out = self.push([{"external_ref": "n-91", "operator": "wms-77", "work_date": "2026-11-02", "op": "pick", "qty": 1}])
        self.assertEqual((out["unmatched"], self.logs()[-1].employee_id), (0, self.ben.id))

    def test_an_old_name_key_in_a_source_mapping_no_longer_matches(self):
        """The same for a source's operator mapping: an old key that is a name (kept on an update) is not used."""
        self.src.operator_mapping = json.dumps({"ben müller": "YB-2026-030", "wms_01": "YB-2026-030"})
        self.db.commit()
        out = self.push([{"external_ref": "m-1", "operator": "Ben Müller", "work_date": "2026-11-02", "op": "pick", "qty": 2},
                         {"external_ref": "m-2", "operator": "WMS_01", "work_date": "2026-11-02", "op": "pick", "qty": 3}])
        self.assertEqual(out["unmatched"], 1)
        by_ref = {log.source_event_id: log for log in self.logs()}
        self.assertIsNone(by_ref["m-1"].employee_id)
        self.assertIn("1 个同名候选人", by_ref["m-1"].match_issue)
        self.assertEqual(by_ref["m-2"].employee_id, self.ben.id)


# ── B2-I6 ─────────────────────────────────────────────────────────────────────────────────────────────────────────────
class NormalisedEmpNoOnEveryRowTests(Base012):
    def setUp(self):
        super().setUp()
        self.low = Employee(emp_no="yb-2026-099", name="Lo Wer", status="active", source_type="own", primary_warehouse="W1")
        self.db.add(self.low)
        self.db.commit()
        self.pick = self.db.scalar(select(OperationType).where(OperationType.code == "PICK"))

    def test_manual_entry_update_and_container_split_store_the_normalised_number(self):
        """B2-I6：employees.emp_no 还是 yb-2026-099 时，手工录入、改记录换人、卸柜分摊写进作业记录的都是 YB-2026-099。"""
        made = O.create_log(OperationLogIn(employee_id=self.low.id, op_type_id=self.pick.id, work_date=date(2026, 11, 2), qty=3,
                                           warehouse_code="W1"), user=self.hr, db=self.db)
        self.assertEqual(made["emp_no"], "YB-2026-099")
        other = O.create_log(OperationLogIn(employee_id=self.ben.id, op_type_id=self.pick.id, work_date=date(2026, 11, 2), qty=2,
                                            warehouse_code="W1"), user=self.hr, db=self.db)
        moved = O.update_log(other["id"], OperationLogUpdate(employee_id=self.low.id), user=self.hr, db=self.db)
        self.assertEqual((moved["employee_id"], moved["emp_no"]), (self.low.id, "YB-2026-099"))
        self.db.add(ContainerRecord(cn_no="CN-1", container_no="MSKU1234567", work_date=date(2026, 11, 2), warehouse_code="W1",
                                    container_type="20GP", load_type="unload", group_size=1, worker_ids=json.dumps([self.low.id]),
                                    approval_status="wh_approved"))
        self.db.commit()
        res = O.sync_containers(SyncContainersIn(date_from=date(2026, 11, 2), date_to=date(2026, 11, 2)), user=self.hr, db=self.db)
        self.assertEqual(res["created"], 1)
        split = self.db.scalar(select(OperationLog).where(OperationLog.source == "container"))
        self.assertEqual((split.employee_id, split.emp_no), (self.low.id, "YB-2026-099"))
        self.assertEqual(self.db.scalar(select(func.count(OperationLog.id)).where(OperationLog.emp_no == "yb-2026-099")), 0)


# ── B2-I7 ─────────────────────────────────────────────────────────────────────────────────────────────────────────────
class SpellingFixWmsRosterTests(Base012):
    def setUp(self):
        super().setUp()
        self.low = Employee(emp_no="yb-2026-099", name="Lo Wer", status="active", source_type="own", primary_warehouse="W1")
        self.db.add(self.low)
        self.db.add(WmsInstance(name="Essen WMS", warehouse_code="W1", base_url="https://wms.example", tenant_slug="essen",
                                secret_cipher="x", ingest_source_id=self.src.id, active=True))
        self.db.commit()

    def roster(self, on: bool, confirmed: bool = True):
        self.db.merge(SystemSetting(key=D.ROSTER_ENABLED_KEY, value=json.dumps(on), updated_by="Admin"))
        if confirmed:
            self.db.merge(SystemSetting(key=D.ROSTER_CONFIRMATION_KEY, value=json.dumps({"confirmed_by": "Admin"}),
                                        updated_by="Admin"))
        self.db.commit()

    def fix(self):
        return E.fix_emp_no_spelling(self.low.id, user=self.hr, db=self.db)

    def test_refused_while_a_roster_account_without_hr_login_exists(self):
        """B2-I7：W1 的 WMS 按名单给他建了账号、他又没有 HR 登录账号 → 改写法 409（中文原因），工号不变。"""
        self.roster(True)
        self.assertIn("yb-2026-099", D.build_snapshot(self.db, self.db.scalar(select(WmsInstance)))["qualifications"])
        with self.assertRaises(HTTPException) as cm:
            self.fix()
        self.assertEqual(cm.exception.status_code, 409)
        self.assertIn("WMS", cm.exception.detail)
        self.assertIn("HR 登录账号", cm.exception.detail)
        self.db.refresh(self.low)
        self.assertEqual(self.low.emp_no, "yb-2026-099")
        # the roster switched off again: the accounts it made stay in the WMS → still refused
        self.roster(False)
        with self.assertRaises(HTTPException):
            self.fix()
        # an inactive HR login does not count (the roster sends no hr_user_id for it)
        account = User(username="lo", password_hash="x", display_name="Lo", role="worker", is_active=False)
        self.db.add(account)
        self.db.flush()
        self.low.user_id = account.id
        self.db.commit()
        with self.assertRaises(HTTPException):
            self.fix()
        # with an active HR login the WMS adopts the account by the HR user id: the spelling may be fixed
        account.is_active = True
        self.db.commit()
        self.assertEqual(self.fix()["emp_no"], "YB-2026-099")

    def test_allowed_without_roster_or_without_a_wms_at_the_persons_sites(self):
        self.assertEqual(self.fix()["emp_no"], "YB-2026-099")          # the roster was never sent
        other = Employee(emp_no="yb-2026-098", name="Ka Pe", status="active", source_type="own", primary_warehouse="W2")
        self.db.add(other)
        self.db.commit()
        self.roster(True)
        self.assertEqual(E.fix_emp_no_spelling(other.id, user=self.hr, db=self.db)["emp_no"], "YB-2026-098")   # W2: no WMS


if __name__ == "__main__":
    unittest.main()
