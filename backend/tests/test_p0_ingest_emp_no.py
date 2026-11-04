"""实施总计划 0.12（HR 部分）、0.14 的 receipt → RECV 一行、复查 R-P3。一条验收一个测试（§3.1）：

0.12 · 先推工号 yb-2026-012 的事件，再以 YB-2026-012 和全角「ＹＢ－２０２６－０１２」各重推一次 → 每次 created=0、duplicates=1
     · 上线前用旧代码入账的事件原样重推 → 重复
     · operator 和 emp_no 都传 → 两个原值都留下
     · 迁移前入账、emp_no 是小写的一条记录，迁移后原样重推 → 重复（迁移顺序：先抄 emp_no_raw，再规范化）
     · 两个同名的人，推一条只有姓名的记录 → 认不出、附 2 个候选人
     · 一个同名 → 附 1 个候选人，HR 确认后入账，别名表没有新行
     · 建一个等于员工姓名的别名 → 422；改绑不填理由 → 409
     · employees.emp_no 存小写的员工在清单里，CHECK 约束加上后再存小写 → 拒绝
     · 新格式工号校验位（B 2.2 的测试向量）；合并留下的旧号的键（6.8 的查询位置）
0.14 · 生效日之后 WMS 推一条 receipt → 生成 RECV 计件行，承揽工作包上没有甲方核验，账单草稿里没有它，生效日之前的未匹配记录不变
R-P3 · 见 test_p0_recheck_rp3.py（只用 HEAD 上就有的接口，在 HEAD 上会失败）

PostgreSQL：迁移测试另在 HR_TEST_PG_URL（默认 postgresql://hr:hr@localhost/hrtest）的临时 schema 里跑一遍，连不上就跳过。"""
import json
import os
import unittest
import uuid
from datetime import date
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401 - register every table
from backend.database import Base, _migrate_operation_emp_no
from backend.models.audit_log import AuditLog
from backend.models.container import ContainerRecord
from backend.models.domain import CustomerContract, CustomerWarehouseLink, WorkAssignment, WorkPackage, WorkPackageRate
from backend.models.employee import Employee
from backend.models.finance import Customer
from backend.models.operation import IngestSource, OperationLog, OperationType, OperatorAlias
from backend.models.system_setting import SystemSetting
from backend.models.user import User
from backend.models.verification import VerificationCase
from backend.models.warehouse import Warehouse
from backend.routers import employees as E
from backend.routers import external as X
from backend.routers import finance as F
from backend.routers import operations as O
from backend.routers import sla as SLA
from backend.routers import verifications as V
from backend.routers.operations import _hash_key
from backend.schemas.operation import OperatorAliasIn
from backend.schemas.verification import EmployerDecisionIn
from backend.seed.init_data import seed_operation_types
from backend.services import emp_no as N
from backend.services import ops_ingest as I

KEY = "wms-key-0-12"
PG_URL = os.environ.get("HR_TEST_PG_URL", "postgresql://hr:hr@localhost/hrtest")


def _pg(url: str) -> str:
    return "postgresql+psycopg2://" + url[len("postgresql://"):] if url.startswith("postgresql://") else url


class Base012(unittest.TestCase):
    """W1 (Essen): a paired WMS pushes with system 'generic'. YB-2026-012 Ann; Anna Schmidt twice (W1); Ben Müller once."""

    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        db = self.db = sessionmaker(bind=self.engine, autoflush=False)()
        self.admin = User(username="adm", password_hash="x", display_name="Admin", role="admin")
        self.hr = User(username="hr1", password_hash="x", display_name="HR", role="hr")
        db.add_all([self.admin, self.hr, Warehouse(code="W1", name="Essen", status="active"),
                    Warehouse(code="W2", name="Köln", status="active")])
        self.ann = Employee(emp_no="YB-2026-012", name="Ann Werk", status="active", source_type="own", primary_warehouse="W1")
        self.anna1 = Employee(emp_no="YB-2026-020", name="Anna Schmidt", status="active", source_type="own", primary_warehouse="W1")
        self.anna2 = Employee(emp_no="YB-2026-021", name="Anna  Schmidt", status="active", source_type="own", primary_warehouse="W1")
        self.anna_w2 = Employee(emp_no="YB-2026-022", name="Anna Schmidt", status="active", source_type="own", primary_warehouse="W2")
        self.ben = Employee(emp_no="YB-2026-030", name="Ben Müller", status="active", source_type="own", primary_warehouse="W1")
        db.add_all([self.ann, self.anna1, self.anna2, self.anna_w2, self.ben])
        self.src = IngestSource(name="Segen WMS", system="generic", key_prefix="k", key_hash=_hash_key(KEY), default_warehouse="W1",
                                enabled=True, scopes="ops:write,containers:write")
        db.add(self.src)
        db.commit()
        seed_operation_types(db)
        db.commit()
        self.ns = f"{self.src.id}:generic:W1"

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def push(self, records):
        out = O.ingest(payload={"records": records}, x_api_key=KEY, dry_run=False, db=self.db)
        return out

    def counts(self, records):
        out = self.push(records)
        return out["created"], out["duplicates"]

    def logs(self):
        return self.db.scalars(select(OperationLog).order_by(OperationLog.id)).all()


STEP = {"external_ref": "wms:W1:101", "work_date": "2026-11-02", "op": "vas_relabel", "qty": 7, "warehouse_code": "W1",
        "work_ref": "vas:o-1:7"}


class NormalizeTests(unittest.TestCase):
    def test_rules_in_order(self):
        for raw in ("yb-2026-012", "YB-2026-012", "ＹＢ－２０２６－０１２", " yb – 2026 — 012 ", "yb-\u00a02026\u2212012\u200b",
                    "Yb-2026-012\t", "yb‐2026‑012"):
            self.assertEqual(N.normalize_emp_no(raw), "YB-2026-012", repr(raw))
        self.assertIsNone(N.normalize_emp_no(None))
        self.assertIsNone(N.normalize_emp_no("   "))
        self.assertEqual(N.normalize_emp_no("emp-001"), "EMP-001")

    def test_check_digit_vectors_of_b_2_2(self):
        """ISO 7064 MOD 11,10 (B 2.2): 100000→2 (never issued), 100001→9 (P1000019, the first) … 999999→8."""
        for seq, digit in (("100000", 2), ("100001", 9), ("100002", 7), ("100003", 5), ("123456", 8), ("999999", 8)):
            self.assertEqual(N.check_digit(seq), digit, seq)
        self.assertEqual(N.new_format_emp_no(100001), "P1000019")
        with self.assertRaises(ValueError):
            N.new_format_emp_no(100000)
        self.assertIsNone(N.emp_no_problem("P1000019"))
        self.assertEqual(N.emp_no_problem("P1000018"), "工号校验位不对")
        self.assertEqual(N.emp_no_problem(N.normalize_emp_no("p 100 001 8")), "工号校验位不对")
        self.assertIsNotNone(N.emp_no_problem("P1000002"))      # sequence 100000 is never issued
        self.assertIsNone(N.emp_no_problem("YB-2026-012"))      # the old format has no check digit
        # every single-digit error is caught
        for pos in range(1, 8):
            for d in "0123456789":
                wrong = "P1234568"[:pos] + d + "P1234568"[pos + 1:]
                if wrong != "P1234568":
                    self.assertIsNotNone(N.emp_no_problem(wrong), wrong)

    def test_names(self):
        self.assertEqual(N.normalize_name("  Anna   SCHMIDT "), "anna schmidt")
        self.assertEqual(N.normalize_name("Ａｎｎａ Schmidt"), "anna schmidt")


class DuplicateKeyTests(Base012):
    def test_lower_upper_and_full_width_repush_is_one_record(self):
        """0.12：先推 yb-2026-012，再以 YB-2026-012 和全角各重推一次 → 每次 created=0、duplicates=1（同一事件 id，或换了事件 id）。"""
        first = self.push([{**STEP, "emp_no": "yb-2026-012"}])
        self.assertEqual((first["created"], first["duplicates"], first["unmatched"]), (1, 0, 0))
        log = self.logs()[0]
        self.assertEqual((log.employee_id, log.emp_no, log.emp_no_raw), (self.ann.id, "YB-2026-012", "yb-2026-012"))
        self.assertEqual(log.external_ref, I.build_external_reference(self.ns, "work:vas:o-1:7:YB-2026-012"))
        for spelling in ("YB-2026-012", "ＹＢ－２０２６－０１２"):
            self.assertEqual(self.counts([{**STEP, "emp_no": spelling}]), (0, 1), spelling)
            self.assertEqual(self.counts([{**STEP, "emp_no": spelling, "external_ref": "wms:W1:999"}]), (0, 1), spelling)
        # in one batch as well
        self.assertEqual(self.counts([{**STEP, "work_ref": "vas:o-2:3", "emp_no": "yb-2026-012"},
                                      {**STEP, "work_ref": "vas:o-2:3", "emp_no": "ＹＢ－２０２６－０１２", "external_ref": "x2"}]), (1, 1))
        self.assertEqual(self.db.scalar(select(func.sum(OperationLog.qty))), 14)

    def test_event_booked_by_the_old_code_repushed_is_a_duplicate(self):
        """0.12：上线前用旧代码入账的事件原样重推 → 重复。旧代码的键是 work:{ref}:{收到的原样字符串}（只有 operator 时就是
        operator，新键是 op:{operator}），operator_ref = operator 或工号。"""
        for n, (emp_no, operator) in enumerate([(None, "zhang01"), ("yb-2026-012", "yb-2026-012"), ("YB-2026-030", "wms-uuid-9")]):
            ref = f"vas:old-{n}:5"
            person = emp_no or operator
            self.db.add(OperationLog(op_no=f"OP-OLD-{n}", emp_no=emp_no, operator_ref=operator or emp_no, op_label="vas_relabel",
                                     op_code="vas_relabel", work_date=date(2026, 10, 30), warehouse_code="W1", qty=5,
                                     source="api", source_system="generic", status="unmatched",
                                     external_ref=I.build_external_reference(self.ns, f"work:{ref}:{person}"),
                                     ingest_source_id=self.src.id))
            self.db.commit()
            record = {**STEP, "work_ref": ref, "external_ref": f"wms:W1:old-{n}", "work_date": "2026-10-30",
                      **({"emp_no": emp_no} if emp_no else {}), "operator": operator}
            self.assertEqual(self.counts([record]), (0, 1), (emp_no, operator))
        # the version before the person was part of the key (work:{ref}) as well — compared with emp_no_raw
        self.db.add(OperationLog(op_no="OP-OLD-9", emp_no="YB-2026-012", emp_no_raw="yb-2026-012", operator_ref="yb-2026-012",
                                 op_label="vas_relabel", work_date=date(2026, 10, 30), warehouse_code="W1", qty=5, source="api",
                                 status="unmatched", external_ref=I.build_external_reference(self.ns, "work:vas:older:5")))
        self.db.commit()
        self.assertEqual(self.counts([{**STEP, "work_ref": "vas:older:5", "emp_no": "ＹＢ－２０２６－０１２"}]), (0, 1))
        self.assertEqual(self.counts([{**STEP, "work_ref": "vas:older:5", "emp_no": "YB-2026-030"}]), (1, 0))   # another person

    def test_operator_and_emp_no_are_both_kept(self):
        """0.12：operator 和 emp_no 都传 → 两个原值都留下（operator_ref 只放 operator，emp_no_raw 原样，emp_no 规范化）。"""
        self.assertEqual(self.counts([{**STEP, "emp_no": " yb-2026-012 ", "operator": "wms-uuid-1"}]), (1, 0))
        log = self.logs()[0]
        self.assertEqual((log.operator_ref, log.emp_no_raw, log.emp_no, log.employee_id),
                         ("wms-uuid-1", "yb-2026-012", "YB-2026-012", self.ann.id))
        # only an emp_no: operator_ref stays empty (no longer filled with the number)
        self.assertEqual(self.counts([{**STEP, "work_ref": "vas:o-3:1", "emp_no": "YB-2026-030"}]), (1, 0))
        self.assertIsNone(self.logs()[-1].operator_ref)
        # without a number the new key is op:{operator}
        self.assertEqual(self.counts([{**STEP, "work_ref": "vas:o-4:1", "operator": "wms-uuid-1"}]), (1, 0))
        self.assertEqual(self.logs()[-1].external_ref, I.build_external_reference(self.ns, "work:vas:o-4:1:op:wms-uuid-1"))

    def test_an_over_long_number_is_a_row_error_not_a_500(self):
        out = self.push([{**STEP, "emp_no": "X" * 81}])
        self.assertEqual((out["created"], [e["error"] for e in out["errors"]]), (0, ["工号超过 80 个字符"]))

    def test_new_format_check_digit(self):
        p = Employee(emp_no="P1000019", name="Paul Neu", status="active", source_type="own", primary_warehouse="W1")
        self.db.add(p)
        self.db.commit()
        out = self.push([{**STEP, "emp_no": "p100 0019"}, {**STEP, "work_ref": "vas:o-5:1", "emp_no": "P1000018", "external_ref": "b"}])
        self.assertEqual((out["created"], out["unmatched"]), (2, 1))
        good, bad = self.logs()
        self.assertEqual(good.employee_id, p.id)
        self.assertIsNone(bad.employee_id)
        self.assertIn("工号校验位不对", bad.match_issue)
        self.assertEqual(out["unmatched_records"][0]["reason"], bad.match_issue)

    def test_keys_of_a_persons_other_numbers_are_checked(self):
        """B 2.3 rule 3, third spelling (the 6.8 hook): booked under an old number, re-pushed with the new one → duplicate."""
        self.assertEqual(self.counts([{**STEP, "emp_no": "YB-2025-777"}]), (1, 0))     # booked under the old number
        self.assertEqual(self.counts([{**STEP, "emp_no": "YB-2026-012", "external_ref": "n"}]), (1, 0))   # hook not wired
        self.db.query(OperationLog).filter(OperationLog.emp_no == "YB-2026-012").delete()
        self.db.commit()
        lookup = mock.Mock(side_effect=lambda db, number: ["yb-2025-777"] if number == "YB-2026-012" else [])
        with mock.patch.object(I, "OTHER_NUMBER_LOOKUPS", [lookup]):
            self.assertEqual(self.counts([{**STEP, "emp_no": "YB-2026-012", "external_ref": "n"}]), (0, 1))
        lookup.assert_called()


class MigrationTests(unittest.TestCase):
    """0.12 迁移：先把现有行的 emp_no 原样抄进 emp_no_raw，再规范化 emp_no；迁移后原样重推 → 重复。"""

    def make_old_schema(self, engine):
        Base.metadata.create_all(engine)
        with engine.begin() as conn:
            if conn.dialect.name == "sqlite":
                conn.execute(text("ALTER TABLE operation_logs DROP COLUMN emp_no_raw"))
                conn.execute(text("ALTER TABLE operation_logs DROP COLUMN pay_only"))
            else:
                conn.execute(text("ALTER TABLE operation_logs DROP COLUMN emp_no_raw, DROP COLUMN pay_only"))
                conn.execute(text("ALTER TABLE operation_logs ALTER COLUMN emp_no TYPE VARCHAR(20)"))

    def run_migration_case(self, engine):
        self.make_old_schema(engine)
        db = sessionmaker(bind=engine)()
        db.add_all([Warehouse(code="W1", name="Essen", status="active"),
                    Employee(emp_no="YB-2026-012", name="Ann Werk", status="active", source_type="own", primary_warehouse="W1"),
                    IngestSource(name="WMS", system="generic", key_prefix="k", key_hash=_hash_key(KEY), default_warehouse="W1",
                                 enabled=True, scopes="ops:write")])
        db.commit()
        src_id = db.scalar(select(IngestSource.id))
        ns = f"{src_id}:generic:W1"
        with engine.begin() as conn:   # rows as the old code booked them (no emp_no_raw / pay_only columns yet)
            for i, (emp_no, ref) in enumerate([("yb-2026-012", "work:vas:m-1:4:yb-2026-012"), ("yb-2026-012", "work:vas:m-2:4"),
                                               ("ＹＢ－２０２６－０１２", "wms:W1:77"), (None, "work:vas:m-3:4:zhang01")]):
                conn.execute(text("INSERT INTO operation_logs (op_no, emp_no, operator_ref, op_label, op_code, work_date, "
                                  "warehouse_code, qty, error_qty, hours, source, source_system, external_ref, status, created_at) "
                                  "VALUES (:no, :e, :o, 'vas_relabel', 'vas_relabel', '2026-10-30', 'W1', 4, 0, 0, 'api', "
                                  "'generic', :x, 'unmatched', CURRENT_TIMESTAMP)"),
                             {"no": f"OP-M{i}", "e": emp_no, "o": emp_no or "zhang01", "x": I.build_external_reference(ns, ref)})
            conn.execute(text("INSERT INTO system_settings (key, value, updated_at) VALUES ('other', '1', CURRENT_TIMESTAMP)"))
        with engine.begin() as conn:
            self.assertTrue(_migrate_operation_emp_no(conn))
        with engine.begin() as conn:
            self.assertFalse(_migrate_operation_emp_no(conn))   # once only
        db.expire_all()
        rows = db.execute(text("SELECT op_no, emp_no, emp_no_raw, pay_only FROM operation_logs ORDER BY op_no")).all()
        self.assertEqual([tuple(r) for r in rows],
                         [("OP-M0", "YB-2026-012", "yb-2026-012", False), ("OP-M1", "YB-2026-012", "yb-2026-012", False),
                          ("OP-M2", "YB-2026-012", "ＹＢ－２０２６－０１２", False), ("OP-M3", None, None, False)])
        self.assertIsNotNone(db.get(SystemSetting, I.RECEIPT_RECV_FROM_KEY))   # the release date of receipt → RECV
        seed_operation_types(db)
        db.commit()
        base = {"work_date": "2026-10-30", "op": "vas_relabel", "qty": 4, "warehouse_code": "W1"}
        for record in ({**base, "external_ref": "wms:W1:1", "work_ref": "vas:m-1:4", "emp_no": "yb-2026-012"},   # as it was
                       {**base, "external_ref": "wms:W1:2", "work_ref": "vas:m-2:4", "emp_no": "yb-2026-012"},   # earlier key
                       {**base, "external_ref": "wms:W1:77", "emp_no": "ＹＢ－２０２６－０１２"},                   # event id key
                       {**base, "external_ref": "wms:W1:3", "work_ref": "vas:m-3:4", "operator": "zhang01"}):  # operator only
            out = O.ingest(payload={"records": [record]}, x_api_key=KEY, dry_run=False, db=db)
            self.assertEqual((out["created"], out["duplicates"]), (0, 1), record)
        long_no = "YB-" + "9" * 40   # longer than the old VARCHAR(20)
        out = O.ingest(payload={"records": [{**base, "external_ref": "wms:W1:4", "emp_no": long_no}]}, x_api_key=KEY,
                       dry_run=False, db=db)
        self.assertEqual(out["created"], 1)
        db.close()

    def test_sqlite(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        try:
            self.run_migration_case(engine)
        finally:
            engine.dispose()

    def test_postgresql(self):
        schema = f"t_empno012_{uuid.uuid4().hex[:10]}"
        try:
            admin = create_engine(_pg(PG_URL), connect_args={"connect_timeout": 3})
            with admin.begin() as c:
                c.execute(text(f'CREATE SCHEMA "{schema}"'))
        except Exception as exc:  # noqa: BLE001 — no PostgreSQL here; the SQLite case above remains
            raise unittest.SkipTest(f"PostgreSQL not reachable: {exc.__class__.__name__}")
        engine = create_engine(_pg(PG_URL), connect_args={"connect_timeout": 3, "options": f"-csearch_path={schema}"})
        try:
            self.run_migration_case(engine)
            with engine.connect() as conn:
                length = conn.execute(text("SELECT character_maximum_length FROM information_schema.columns WHERE "
                                           "table_schema = :s AND table_name = 'operation_logs' AND column_name = 'emp_no'"),
                                      {"s": schema}).scalar()
            self.assertEqual(length, 80)
        finally:
            engine.dispose()
            with admin.begin() as c:
                c.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            admin.dispose()


class CandidateTests(Base012):
    def test_two_namesakes_give_two_candidates_and_no_match(self):
        """0.12：两个同名的人，推一条只有姓名的记录 → 认不出、附 2 个候选人（同名、作业日有用工关系、当天在这个现场；W2 的同名者不算）。"""
        out = self.push([{"external_ref": "n-1", "operator": "anna schmidt", "work_date": "2026-11-02", "op": "pick", "qty": 50}])
        self.assertEqual((out["created"], out["unmatched"]), (1, 1))
        self.assertEqual(out["unmatched_records"][0]["candidates"], 2)
        self.assertNotIn("Anna", json.dumps(out["unmatched_records"], ensure_ascii=False))   # no person data back to the WMS
        log = self.logs()[0]
        self.assertIsNone(log.employee_id)
        self.assertIn("2 个同名候选人", log.match_issue)
        queue = O.unmatched_people(limit=100, user=self.hr, db=self.db)
        self.assertEqual(sorted(c["employee_id"] for c in queue["items"][0]["candidates"]), sorted([self.anna1.id, self.anna2.id]))
        # not employed on the work date / not at the site that day → not a candidate
        self.anna2.leave_date = date(2026, 11, 1)
        self.anna2.status = "inactive"
        self.db.commit()
        self.assertEqual([c["employee_id"] for c in O.unmatched_people(limit=100, user=self.hr, db=self.db)["items"][0]["candidates"]],
                         [self.anna1.id])

    def test_one_namesake_confirmed_by_hr_attaches_only_this_record(self):
        """0.12：一个同名 → 附 1 个候选人，HR 确认后入账，别名表没有新行；下一条同名记录仍是建议。"""
        rec = {"operator": "BEN MÜLLER", "work_date": "2026-11-02", "op": "pick", "qty": 30}
        out = self.push([{**rec, "external_ref": "b-1"}])
        self.assertEqual(out["unmatched_records"][0]["candidates"], 1)
        log = self.logs()[0]
        queue = O.unmatched_people(limit=100, user=self.hr, db=self.db)
        self.assertEqual([c["employee_id"] for c in queue["items"][0]["candidates"]], [self.ben.id])
        done = O.assign_log_employee(log.id, O.AssignEmployeeIn(employee_id=self.ben.id), user=self.hr, db=self.db)
        self.assertEqual((done["status"], done["employee_id"]), ("pending", self.ben.id))
        self.db.refresh(log)
        self.assertEqual((log.employee_id, log.emp_no, log.status, log.match_issue), (self.ben.id, "YB-2026-030", "pending", None))
        self.assertEqual(self.db.scalar(select(func.count(OperatorAlias.id))), 0)
        self.assertGreater(self.db.scalar(select(func.count(VerificationCase.id)).where(VerificationCase.reference_id == log.id)), 0)
        self.assertTrue(self.db.scalar(select(AuditLog.id).where(AuditLog.action == "ops.log.assign_employee")))
        # the same name again: a suggestion again, never matched by itself
        self.push([{**rec, "external_ref": "b-2"}])
        self.assertIsNone(self.logs()[-1].employee_id)
        # someone who is not a candidate needs a reason; re-binding a matched record needs a reason
        with self.assertRaises(HTTPException) as cm:
            O.assign_log_employee(self.logs()[-1].id, O.AssignEmployeeIn(employee_id=self.ann.id), user=self.hr, db=self.db)
        self.assertEqual(cm.exception.status_code, 409)
        with self.assertRaises(HTTPException) as cm:
            O.assign_log_employee(log.id, O.AssignEmployeeIn(employee_id=self.ann.id), user=self.hr, db=self.db)
        self.assertEqual(cm.exception.status_code, 409)
        moved = O.assign_log_employee(log.id, O.AssignEmployeeIn(employee_id=self.ann.id, reason="班组长核对：是 Ann"),
                                      user=self.hr, db=self.db)
        self.assertEqual(moved["employee_id"], self.ann.id)
        # only HR decides
        with self.assertRaises(HTTPException) as cm:
            O.unmatched_people(limit=10, user=User(username="w", display_name="W", role="wh"), db=self.db)
        self.assertEqual(cm.exception.status_code, 403)

    def test_name_fallback_is_gone_from_rematch_too(self):
        log = OperationLog(op_no="OP-R1", operator_ref="Ben Müller", op_label="pick", work_date=date(2026, 11, 2),
                           warehouse_code="W1", qty=3, source="import", status="unmatched")
        self.db.add(log)
        self.db.commit()
        O.rematch_logs(user=self.admin, db=self.db)
        self.db.refresh(log)
        self.assertIsNone(log.employee_id)
        self.assertIn("1 个同名候选人", log.match_issue)


class AliasTests(Base012):
    def test_alias_equal_to_a_name_is_refused(self):
        """0.12：建一个等于员工姓名的别名 → 422（大小写、全角、多余空格都一样）；接入源的操作员映射也一样。"""
        for alias in ("Anna Schmidt", "ANNA  SCHMIDT", "Ｂｅｎ Müller"):
            with self.assertRaises(HTTPException) as cm:
                O.create_alias(O.OperatorAliasBindIn(system="*", alias=alias, employee_id=self.anna1.id), user=self.admin, db=self.db)
            self.assertEqual(cm.exception.status_code, 422, alias)
        self.assertEqual(self.db.scalar(select(func.count(OperatorAlias.id))), 0)
        self.assertEqual(O.create_alias(O.OperatorAliasBindIn(system="*", alias="wms-7", employee_id=self.ben.id),
                                        user=self.admin, db=self.db), {"ok": True})
        with self.assertRaises(HTTPException) as cm:
            O._validate_operator_mapping(self.db, "W1", {"ben müller": "YB-2026-030"})
        self.assertEqual(cm.exception.status_code, 422)
        # the values are employee numbers, compared normalised; an old name key already stored is kept on an update
        self.assertEqual(O._validate_operator_mapping(self.db, "W1", {"wms_01": "yb-2026-030"}), {"wms_01": "YB-2026-030"})
        self.assertEqual(O._validate_operator_mapping(self.db, "W1", {"ben müller": "YB-2026-030"}, {"ben müller": "YB-2026-030"}),
                         {"ben müller": "YB-2026-030"})
        # the old body shape (without reason) still parses
        self.assertIsInstance(O.OperatorAliasBindIn(**OperatorAliasIn(alias="x", employee_id=1).model_dump()), OperatorAliasIn)

    def test_rebinding_needs_a_reason(self):
        """0.12：改绑不填理由 → 409；填了理由就改，并留审计。"""
        O.create_alias(O.OperatorAliasBindIn(system="*", alias="wms-7", employee_id=self.ben.id), user=self.admin, db=self.db)
        with self.assertRaises(HTTPException) as cm:
            O.create_alias(O.OperatorAliasBindIn(system="*", alias="wms-7", employee_id=self.ann.id), user=self.admin, db=self.db)
        self.assertEqual(cm.exception.status_code, 409)
        self.assertEqual(self.db.scalar(select(OperatorAlias.employee_id)), self.ben.id)
        O.create_alias(O.OperatorAliasBindIn(system="*", alias="wms-7", employee_id=self.ann.id, reason="账号转给 Ann"),
                       user=self.admin, db=self.db)
        self.assertEqual(self.db.scalar(select(OperatorAlias.employee_id)), self.ann.id)
        audit = self.db.scalar(select(AuditLog).where(AuditLog.action == "ops.alias.rebind"))
        self.assertIn("账号转给 Ann", audit.detail)
        # an alias (external account) still matches, the name does not
        out = self.push([{"external_ref": "a-1", "operator": "wms-7", "work_date": "2026-11-02", "op": "pick", "qty": 1}])
        self.assertEqual(out["unmatched"], 0)
        self.assertEqual(self.logs()[-1].employee_id, self.ann.id)

    def test_unmatched_accounts_list_marks_names(self):
        self.push([{"external_ref": "u-1", "operator": "Ben Müller", "work_date": "2026-11-02", "op": "pick", "qty": 1},
                   {"external_ref": "u-2", "operator": "wms-uuid-x", "work_date": "2026-11-02", "op": "pick", "qty": 1}])
        listed = {r["alias"]: r["is_name"] for r in O.unmatched_operators(user=self.admin, db=self.db)}
        self.assertEqual(listed, {"Ben Müller": True, "wms-uuid-x": False})
        # an alias made before the rule that is a name is flagged for HR
        self.db.add(OperatorAlias(system="*", alias="anna schmidt", employee_id=self.anna1.id))
        self.db.commit()
        self.assertEqual([(a["alias"], a["is_name"]) for a in O.list_aliases(user=self.admin, db=self.db)], [("anna schmidt", True)])


class EmployeeNumberListTests(Base012):
    def test_lowercase_number_is_listed_and_the_check_refuses_it_once_added(self):
        """0.12：employees.emp_no 存小写的员工在清单里，CHECK 约束加上后再存小写 → 拒绝（SQLite 用触发器，PostgreSQL 见下）。"""
        low = Employee(emp_no="yb-2026-099", name="Lo Wer", status="active", source_type="own", primary_warehouse="W1")
        self.db.add(low)
        self.db.commit()
        listed = E.emp_no_spelling_list(user=self.hr, db=self.db)
        self.assertEqual([(i["emp_no"], i["normalized"]) for i in listed["items"]], [("yb-2026-099", "YB-2026-099")])
        self.assertFalse(listed["check_constraint"]["can_add"])
        self.assertFalse(listed["check_constraint"]["installed"])
        with self.engine.begin() as conn:
            with self.assertRaises(RuntimeError):
                N.add_check_constraint(conn)   # never while the list is not empty
        # the matcher already finds the person by the normalised number
        out = self.push([{**STEP, "emp_no": "YB-2026-099"}])
        self.assertEqual(out["unmatched"], 0)
        # HR fixes the spelling (same number), the list is empty, the operator adds the CHECK
        fixed = E.fix_emp_no_spelling(low.id, user=self.hr, db=self.db)
        self.assertEqual((fixed["emp_no"], fixed["changed"]), ("YB-2026-099", True))
        self.assertEqual(E.emp_no_spelling_list(user=self.hr, db=self.db)["count"], 0)
        with self.engine.begin() as conn:
            self.assertTrue(N.add_check_constraint(conn))
            self.assertFalse(N.add_check_constraint(conn))
        self.assertTrue(E.emp_no_spelling_list(user=self.hr, db=self.db)["check_constraint"]["installed"])
        self.db.add(Employee(emp_no="yb-2026-100", name="Neu", status="active", source_type="own"))
        with self.assertRaises(IntegrityError):
            self.db.commit()
        self.db.rollback()
        self.db.add(Employee(emp_no="YB 2026 101", name="Neu", status="active", source_type="own"))
        with self.assertRaises(IntegrityError):
            self.db.commit()
        self.db.rollback()
        self.db.get(Employee, low.id).emp_no = "yb-2026-099"
        with self.assertRaises(IntegrityError):
            self.db.commit()
        self.db.rollback()
        with self.assertRaises(HTTPException) as cm:
            E.emp_no_spelling_list(user=User(username="m", display_name="M", role="mgr"), db=self.db)
        self.assertEqual(cm.exception.status_code, 403)

    def test_a_spelling_another_record_holds_is_not_rewritten(self):
        twin = Employee(emp_no="yb-2026-012", name="Ann Zwei", status="active", source_type="own")
        self.db.add(twin)
        self.db.commit()
        item = next(i for i in E.emp_no_spelling_list(user=self.hr, db=self.db)["items"] if i["employee_id"] == twin.id)
        self.assertEqual(item["conflict_employee_ids"], [self.ann.id])
        with self.assertRaises(HTTPException) as cm:
            E.fix_emp_no_spelling(twin.id, user=self.hr, db=self.db)
        self.assertEqual(cm.exception.status_code, 409)

    def test_check_on_postgresql(self):
        schema = f"t_empck_{uuid.uuid4().hex[:10]}"
        try:
            admin = create_engine(_pg(PG_URL), connect_args={"connect_timeout": 3})
            with admin.begin() as c:
                c.execute(text(f'CREATE SCHEMA "{schema}"'))
        except Exception as exc:  # noqa: BLE001
            raise unittest.SkipTest(f"PostgreSQL not reachable: {exc.__class__.__name__}")
        engine = create_engine(_pg(PG_URL), connect_args={"connect_timeout": 3, "options": f"-csearch_path={schema}"})
        try:
            Base.metadata.create_all(engine)
            with engine.begin() as conn:
                conn.execute(text("INSERT INTO employees (emp_no, name, source_type, biz_line, grade, settlement_type, status, "
                                  "created_at, updated_at) VALUES ('yb-1', 'a', 'own', 'x', 'P1', 'hourly', 'active', now(), now())"))
            with engine.begin() as conn:
                with self.assertRaises(RuntimeError):
                    N.add_check_constraint(conn)
            with engine.begin() as conn:
                conn.execute(text("UPDATE employees SET emp_no = 'YB-1'"))
                self.assertTrue(N.add_check_constraint(conn))
            for bad in ("yb-2", "YB 3"):
                with self.assertRaises(IntegrityError):
                    with engine.begin() as conn:
                        conn.execute(text("INSERT INTO employees (emp_no, name, source_type, biz_line, grade, settlement_type, "
                                          "status, created_at, updated_at) VALUES (:n, 'b', 'own', 'x', 'P1', 'hourly', 'active', "
                                          "now(), now())"), {"n": bad})
        finally:
            engine.dispose()
            with admin.begin() as c:
                c.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            admin.dispose()


class ReceiptRecvTests(Base012):
    """0.14：生效日（默认上线日，这里 2026-10-10）之后 WMS 推一条 receipt → RECV 计件行（只进工资）；承揽工作包上没有甲方核验；
    账单草稿里没有它；生效日之前的未匹配记录不变。"""

    def setUp(self):
        super().setUp()
        db = self.db
        self.db.add(SystemSetting(key=I.RECEIPT_RECV_FROM_KEY, value=json.dumps("2026-10-10")))
        self.fin = User(username="fin", password_hash="x", display_name="Fin", role="fin")
        self.amazon = Customer(name="Amazon EU", email="ops@amazon.example", warehouse_codes="W1", is_active=True)
        db.add_all([self.fin, self.amazon])
        db.flush()
        db.add(CustomerWarehouseLink(customer_id=self.amazon.id, warehouse_code="W1"))
        self.contract = CustomerContract(contract_no="C-AMZ-W", customer_id=self.amazon.id, title="Werkvertrag",
                                         delivery_model="werkvertrag", effective_from=date(2026, 1, 1), status="active")
        db.add(self.contract)
        db.flush()
        self.werk = WorkPackage(package_no="AMZ-W", customer_contract_id=self.contract.id, customer_id=self.amazon.id,
                                warehouse_code="W1", name="Paket", delivery_model="werkvertrag", effective_from=date(2026, 1, 1),
                                status="active")
        db.add(self.werk)
        db.flush()
        db.add(WorkAssignment(employee_id=self.ann.id, work_package_id=self.werk.id, warehouse_code="W1",
                              effective_from=date(2026, 1, 1), status="active"))
        for code, amount in (("RECV", 0.3), ("PICK", 0.5)):
            db.add(WorkPackageRate(work_package_id=self.werk.id, rate_kind="customer_receivable", rate_basis="piece", unit_code="件",
                                   operation_code=code, rate_amount=amount, effective_from=date(2026, 1, 1), status="active"))
        recv = db.scalar(select(OperationType).where(OperationType.code == "RECV"))
        recv.client_rate, recv.piece_rate = 0.25, 0.05   # an old price source too: still never billed
        # pushed by our WMS: the source a paired WmsInstance pushes with
        from backend.models.wms_link import WmsInstance
        db.add(WmsInstance(name="Essen WMS", warehouse_code="W1", base_url="https://wms.example", tenant_slug="essen",
                           secret_cipher="x", ingest_source_id=self.src.id, active=True))
        db.commit()

    def test_receipt_after_the_date_is_a_pay_only_recv_row_without_cases_and_never_billed(self):
        base = {"emp_no": "YB-2026-012", "warehouse_code": "W1"}
        out = self.push([{**base, "external_ref": "wms:W1:1", "work_date": "2026-10-14", "op": "receipt", "qty": 40},
                         {**base, "external_ref": "wms:W1:2", "work_date": "2026-10-14", "op": "pick", "qty": 100},
                         {**base, "external_ref": "wms:W1:3", "work_date": "2026-10-05", "op": "receipt", "qty": 9}])
        self.assertEqual((out["created"], out["unmatched"]), (3, 1))
        receipt, pick, before = self.logs()
        self.assertEqual((receipt.op_code, receipt.pay_only, receipt.status, receipt.work_package_id),
                         ("RECV", True, "pending", self.werk.id))
        self.assertEqual((pick.op_code, pick.pay_only), ("PICK", False))
        # no verification case at all for the receipt row (no client side on the Werk package, and nothing to bill)
        cases = lambda log: self.db.scalars(select(VerificationCase).where(VerificationCase.reference_type == "operation",  # noqa: E731
                                                                         VerificationCase.reference_id == log.id)).all()
        self.assertEqual(cases(receipt), [])
        self.assertEqual({c.client_status for c in cases(pick)}, {"not_applicable"})
        # before the date: unmatched as before, and a re-match leaves it so
        self.assertEqual((before.status, before.op_type_id, before.pay_only), ("unmatched", None, False))
        self.assertIn("receipt", before.match_issue)
        O.rematch_logs(user=self.admin, db=self.db)
        self.db.refresh(before)
        self.assertEqual((before.status, before.op_type_id), ("unmatched", None))
        # the piece row counts for pay (the employer can confirm it); the draft bills the pick only
        O._bulk_status(self.db, self.admin, [receipt.id, pick.id], "confirmed")
        for case in cases(pick):
            V.employer_decision(case.id, EmployerDecisionIn(decision="confirm"), self.fin, self.db)
        SLA.record_delivery_proof(SLA.DeliveryProofIn(customer_contract_id=self.contract.id, warehouse_code="W1",
                                                      period_from=date(2026, 10, 1), period_to=date(2026, 10, 31),
                                                      kind="leistungsnachweis", sent_on=date(2026, 11, 2)), self.fin, self.db)
        lines, warnings = F.build_invoice_lines(self.db, ["W1"], date(2026, 10, 1), date(2026, 10, 31),
                                                {"hours": False, "containers": False, "operations": True},
                                                customer_id=self.amazon.id, as_of=date(2026, 11, 20))
        self.assertEqual([(l["qty"], l["unit_price"]) for l in lines], [(100.0, 0.5)])
        self.assertNotIn(40.0, [d["qty"] for l in lines for d in l.get("detail", [])])
        self.assertTrue(self.db.scalar(select(OperationLog.id).where(I.billable_operation_condition(),
                                                                     OperationLog.id == pick.id)))
        self.assertIsNone(self.db.scalar(select(OperationLog.id).where(I.billable_operation_condition(),
                                                                       OperationLog.id == receipt.id)))
        # the same row cannot get cases by a later edit either
        self.assertEqual(I.ensure_operation_verification_cases(self.db, receipt), 0)

    def test_a_receipt_of_another_source_and_the_date_setting(self):
        """Only our WMS's receipt is mapped (a client file keeps its old matching); the admin can set the date."""
        out = I.ingest_records(self.db, [{"工号": "YB-2026-012", "日期": "2026-10-14", "作业类型": "receipt", "数量": 5}],
                               source="import", system="generic", default_warehouse="W1")
        self.db.commit()
        self.assertEqual(out["unmatched"], 1)
        self.assertEqual(O.get_receipt_recv_from(user=self.admin, db=self.db), {"effective_from": "2026-10-10"})
        O.put_receipt_recv_from(body={"effective_from": "2026-10-20"}, user=self.admin, db=self.db)
        out = self.push([{"emp_no": "YB-2026-012", "external_ref": "wms:W1:9", "work_date": "2026-10-14", "op": "receipt", "qty": 2}])
        self.assertEqual(out["unmatched"], 1)
        with self.assertRaises(HTTPException) as cm:
            O.put_receipt_recv_from(body={"effective_from": "2026-10-20"}, user=self.fin, db=self.db)
        self.assertEqual(cm.exception.status_code, 403)

    def test_without_a_stored_date_the_first_use_is_the_release_date(self):
        self.db.query(SystemSetting).filter(SystemSetting.key == I.RECEIPT_RECV_FROM_KEY).delete()
        self.db.commit()
        with mock.patch("backend.services.access.business_date", return_value=date(2026, 11, 3)):
            self.assertEqual(I.receipt_recv_from(self.db), date(2026, 11, 3))
        self.db.commit()
        self.assertEqual(json.loads(self.db.get(SystemSetting, I.RECEIPT_RECV_FROM_KEY).value), "2026-11-03")


class ContainerPushTests(Base012):
    def container(self, workers, ext="C-1", day="2026-11-02"):
        return X.push_containers(payload={"records": [{"external_id": ext, "container_no": "MSKU1234567", "work_date": day,
                                                       "container_type": "40HC", "workers": workers}]},
                                 x_api_key=KEY, dry_run=False, db=self.db)

    def test_names_give_candidates_numbers_are_normalised(self):
        out = self.container([{"name": "Anna Schmidt"}, "ｙｂ－２０２６－０１２", {"emp_no": "yb-2026-030"}])
        self.assertEqual(out["created"], 1)
        self.assertEqual(out["warnings"], [{"row": 1, "external_id": out["warnings"][0]["external_id"],
                                            "unmatched_workers": ["Anna Schmidt"], "candidates": {"Anna Schmidt": 2}}])
        record = self.db.scalar(select(ContainerRecord))
        self.assertEqual((json.loads(record.worker_ids), record.group_size), ([self.ann.id, self.ben.id], 3))


if __name__ == "__main__":
    unittest.main()
