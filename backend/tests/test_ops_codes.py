"""Returns / repair operation codes (docs/逆向处理与售后维修专项方案.md 4.0, 4.1, 8.2 H3) and what HR does with them.

· H3: the codes are created once by code, with Chinese and German names, category and unit, prices 0; HR edits are never
  overwritten; per-customer variants (REP_TEST_<品类>, REP_FLAT_<类别>) are not seeded.
· 4.0 op matching: (a) our WMS's action map → (b) exact code → (c) exact name → (d) keyword, a keyword never overriding
  (a)–(c): 'relabel' is RELABEL (not LABEL through 'label'), return_* steps get their own codes (not all RET), the
  per-unit ret_* events (contract C1) their codes. Inputs that resolved correctly before resolve the same now.
· C1 per-unit key: work_ref 'ret:{unit}:{step}' with an op ret_… is the idempotency key (with the person), like
  'vas:' / 'vas_'; any other work_ref is a plain reference.
· C2: the downlink snapshot carries the current revision of every SOP bound to a package or an operation type used at
  the warehouse, with parsed steps — no names, files or acknowledgements — and its version changes with the revision."""
import json
import unittest
from datetime import date, timedelta

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.domain import CustomerContract, WorkPackage, WorkPackageRate
from backend.models.employee import Employee
from backend.models.finance import Customer
from backend.models.operation import IngestSource, OperationLog, OperationType
from backend.models.personnel import SopAck, SopDocument
from backend.models.qualification import SopBinding
from backend.models.warehouse import Warehouse
from backend.models.wms_link import WmsInstance, WmsOrderMapping
from backend.routers import operations
from backend.routers.operations import _hash_key
from backend.seed.init_data import OPERATION_TYPES, seed_operation_types
from backend.services import sop_revisions, wms_downlink
from backend.services.ops_ingest import WMS_ACTION_CODES, Matcher, ingest_records, is_wms_work_ref

H3 = ["RET_RECEIPT", "RET_UNKNOWN", "RET_INSPECT", "RET_GRADE", "RET_PHOTO", "RET_VIDEO", "REP_TEST", "REP_DIAG", "REP_LABOR",
      "REP_PARTS", "REP_SAFETY", "DATA_WIPE", "MEDIA_DESTROY", "RELABEL", "REPACK", "CLEAN", "RTV", "LIQ_PREP", "DESTROY",
      "BATT", "STORE_RET"]
C1 = {"ret_receipt": "RET_RECEIPT", "ret_inspect": "RET_INSPECT", "ret_grade": "RET_GRADE", "ret_photo": "RET_PHOTO",
      "ret_video": "RET_VIDEO", "ret_battery": "BATT", "ret_destroy": "DESTROY", "ret_relabel": "RELABEL",
      "ret_repack": "REPACK", "ret_clean": "CLEAN", "ret_test": "REP_TEST"}
KEY = "wms-key-ret"


def old_op_type(types, op, client=None):
    """The matcher as it was before 4.0 (code → name → first keyword), to prove unchanged results."""
    s = op.strip().lower()
    cands = sorted(types, key=lambda t: 0 if (client and t.client and t.client.lower() == client.lower()) else 1)
    for t in cands:
        if t.code.lower() == s:
            return t
    for t in cands:
        if t.name.lower() == s or (t.name_de and t.name_de.lower() == s):
            return t
    for t in cands:
        for kw in (t.keywords or "").split(","):
            kw = kw.strip().lower()
            if kw and kw in s:
                return t
    return None


class Base_(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.db.add_all([Warehouse(code="W1", name="Essen"), Warehouse(code="W2", name="Köln")])
        self.db.commit()
        self.assertEqual(seed_operation_types(self.db), len(OPERATION_TYPES))
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def code_of(self, op, client=None):
        t = Matcher(self.db).op_type(op, client)
        return t.code if t else None


class OperationCodeTests(Base_):
    # ── H3 seed ──
    def test_h3_codes_are_seeded_once_with_names_and_zero_prices(self):
        types = {t.code: t for t in self.db.scalars(select(OperationType)).all()}
        for code in H3 + ["LABEL", "PROJ"]:
            self.assertIn(code, types)
        for code in H3:
            t = types[code]
            self.assertTrue(t.name and t.name_de, code)
            self.assertNotEqual(t.name, t.name_de, code)
            self.assertTrue(t.category and t.unit, code)
            self.assertEqual((t.piece_rate, t.client_rate, t.client, t.warehouse_code), (0.0, 0.0, None, None), code)
        # names never collide with an existing name (exact-name matching stays unambiguous)
        names = [t.name.lower() for t in types.values()] + [t.name_de.lower() for t in types.values() if t.name_de]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(types["REP_LABOR"].unit, "小时")
        self.assertEqual(types["RET_RECEIPT"].unit, "单")
        # safety steps are not paced (方案 5.5)
        self.assertEqual((types["REP_SAFETY"].standard_uph, types["BATT"].standard_uph), (0.0, 0.0))
        # no keywords except RELABEL's own
        self.assertEqual({c for c in H3 if types[c].keywords}, {"RELABEL"})
        # per-customer variants are not seeded
        self.assertFalse([c for c in types if c.startswith(("REP_TEST_", "REP_FLAT_"))])
        # idempotent; an HR edit stays
        types["RET_INSPECT"].client_rate = 1.8
        types["RET_INSPECT"].name = "退货初检（客户 A 标准）"
        self.db.commit()
        self.assertEqual(seed_operation_types(self.db), 0)
        self.db.commit()
        t = self.db.scalar(select(OperationType).where(OperationType.code == "RET_INSPECT"))
        self.assertEqual((t.client_rate, t.name), (1.8, "退货初检（客户 A 标准）"))
        self.assertEqual(self.db.scalar(select(func.count(OperationType.id)).where(OperationType.code == "RET_INSPECT")), 1)

    # ── 4.0 matching order ──
    def test_c1_events_and_return_steps_get_their_own_codes(self):
        for op, code in C1.items():
            self.assertEqual(self.code_of(op), code, op)
            self.assertEqual(WMS_ACTION_CODES[op], code)
        self.assertEqual(self.code_of("ret_unknown"), "RET_UNKNOWN")
        for op, code in {"return_inspect": "RET_INSPECT", "return_receive": "RET_RECEIPT", "return_grade": "RET_GRADE",
                         "Return_Photo": "RET_PHOTO", "return_relabel": "RELABEL", "return_destroy": "DESTROY"}.items():
            self.assertEqual(self.code_of(op), code, op)
        # the WMS stock-in of a return keeps its code; an unknown return_* text keeps the keyword match (as before)
        self.assertEqual(self.code_of("return"), "RET")
        self.assertEqual(self.code_of("return_complete"), "RET")

    def test_relabel_no_longer_lands_on_label(self):
        self.assertEqual(old_op_type(self.db.scalars(select(OperationType)).all(), "relabeling").code, "LABEL")  # the old way
        for op in ("relabel", "RELABEL", "Relabeling", "relabel 10 Stück", "Umetikettierung", "退货换标", "ret_relabel"):
            self.assertEqual(self.code_of(op), "RELABEL", op)
        # our WMS's value-added relabel stays on LABEL (its prices and piece rates are set there), now explicitly
        self.assertEqual(self.code_of("vas_relabel"), "LABEL")
        self.assertEqual(self.code_of("vas_relabel_in"), "LABEL")
        # a file's 贴标 / 换标 / label stays on LABEL as before
        for op in ("贴标", "换标", "label", "Etikettierung", "贴标/换标"):
            self.assertEqual(self.code_of(op), "LABEL", op)

    def test_a_keyword_never_overrides_the_map_an_exact_code_or_an_exact_name(self):
        self.db.add(OperationType(code="LABEL_CHECK", name="标签复核", unit="件", keywords="复核"))
        self.db.commit()
        self.assertEqual(self.code_of("label_check"), "LABEL_CHECK")      # (b) before 'label' / 'check'
        self.assertEqual(self.code_of("标签复核"), "LABEL_CHECK")          # (c) before PACK's 复核
        self.assertEqual(self.code_of("退货初检"), "RET_INSPECT")          # (c) before RET's 退货
        self.assertEqual(self.code_of("Retouren-Erstprüfung"), "RET_INSPECT")
        self.assertEqual(self.code_of("退货重新包装"), "REPACK")           # (c) before PACK's 包装
        self.assertEqual(self.code_of("重新包装"), "VAS_REPACK")           # the existing name keeps its code
        # a mapped action whose code is switched off is not guessed by keyword
        t = self.db.scalar(select(OperationType).where(OperationType.code == "RET_INSPECT"))
        t.is_active = False
        self.db.commit()
        m = Matcher(self.db)
        self.assertIsNone(m.op_type("return_inspect"))                       # not RET through 'return'
        self.assertIn("RET_INSPECT", m.unmatched_reason("return_inspect"))
        # an unmapped event of our WMS stays unmatched for a person to look at
        self.assertIsNone(m.op_type("ret_wrap_label"))
        self.assertIn("没有对应的作业类型", m.unmatched_reason("ret_wrap_label"))
        self.assertIsNone(m.op_type("vas_gift_label"))

    def test_the_wms_stock_write_off_is_not_counted_as_destruction_work(self):
        m = Matcher(self.db)
        self.assertIsNone(m.op_type("destroy"))                              # unmatched, as before
        self.assertIn("ret_destroy", m.unmatched_reason("destroy"))
        self.assertEqual(self.code_of("DESTROY"), "DESTROY")                 # a file using the code
        self.assertEqual(self.code_of("ret_destroy"), "DESTROY")
        self.assertEqual(self.code_of("销毁处理（经审批）"), "DESTROY")

    def test_inputs_that_resolved_before_resolve_the_same(self):
        types = self.db.scalars(select(OperationType).where(OperationType.is_active.is_(True))).all()
        corpus = ["收货", "入库", "上架", "拣货", "配货", "打包", "复核", "贴标", "换标", "出库", "发货", "退货", "退件", "盘点",
                  "pick", "pack", "putaway", "ship", "return", "count", "count_adjust", "transload_receive", "inbound",
                  "outbound picking", "Wareneingang", "Kommissionierung", "Verpackung", "Etikettierung", "Retoure",
                  "Inventur", "fba 备货", "temu 分拣", "卸柜 20GP", "装柜 40GP/HC", "项目作业(计时)", "Projektarbeit",
                  "RECV", "PICK", "PROJ", "VAS_KITTING", "vas_kitting", "vas_dekitting", "vas_photo", "vas_inspection",
                  "vas_repack", "vas_relabel", "WMS_RETURN", "WMS_TASK", "label", "relabel_x", "x", "receipt", "transfer",
                  "hold", "release_hold", "exception", "task_cancel", "vas_kitting_out"]
        changed = {op: (old_op_type(types, op).code if old_op_type(types, op) else None, self.code_of(op)) for op in corpus}
        changed = {op: v for op, v in changed.items() if v[0] != v[1]}
        # only the relabel text moves (the 4.0 fix); everything else is as before
        self.assertEqual(changed, {"relabel_x": ("LABEL", "RELABEL")})
        # client-specific types still win among equal matches
        self.db.add(OperationType(code="PICK_TEMU", name="TEMU 拣货", unit="件", client="TEMU", keywords="pick"))
        self.db.commit()
        types = self.db.scalars(select(OperationType).where(OperationType.is_active.is_(True))).all()
        self.assertEqual(self.code_of("picking", "TEMU"), "PICK_TEMU")
        self.assertEqual(self.code_of("picking"), "PICK")
        self.assertEqual(old_op_type(types, "picking", "TEMU").code, "PICK_TEMU")
        self.assertEqual(self.code_of("pick", "TEMU"), "PICK")              # an exact code still beats a keyword


class PerUnitKeyTests(Base_):
    def setUp(self):
        super().setUp()
        db = self.db
        db.add_all([Employee(emp_no="E1", name="Ann", status="active", source_type="own", primary_warehouse="W1"),
                    Employee(emp_no="E2", name="Ben", status="active", source_type="own", primary_warehouse="W1")])
        self.src = IngestSource(name="Segen WMS", system="generic", key_prefix="k", key_hash=_hash_key(KEY),
                                default_warehouse="W1", enabled=True, scopes="ops:write")
        db.add(self.src)
        db.commit()

    def push(self, records):
        out = operations.ingest(payload={"records": records}, x_api_key=KEY, dry_run=False, db=self.db)
        return out["created"], out["duplicates"]

    def booked(self) -> dict:
        rows = self.db.execute(select(OperationLog.emp_no, OperationLog.op_code, func.sum(OperationLog.qty))
                               .where(OperationLog.status != "unmatched").group_by(OperationLog.emp_no, OperationLog.op_code)).all()
        return {(e, c): q for e, c, q in rows}

    def test_format_rule(self):
        self.assertTrue(is_wms_work_ref("ret:U-77:inspect", "ret_inspect"))
        self.assertTrue(is_wms_work_ref("ret:R-9:receipt", "RET_RECEIPT"))
        self.assertTrue(is_wms_work_ref("vas:A1:10", "vas_relabel"))
        for ref, op in (("ret:U-77:inspect", "vas_relabel"), ("vas:A1:10", "ret_inspect"), ("RET:U-77:inspect", "ret_inspect"),
                        ("ret:U 77:inspect", "ret_inspect"), ("ret:U-77", "ret_inspect"), ("ret:U-77:inspect:2", "ret_inspect"),
                        ("ret:U-77:inspect", "inspect"), ("AUFTRAG-1", "ret_inspect")):
            self.assertFalse(is_wms_work_ref(ref, op), (ref, op))

    def test_one_completed_step_per_unit_and_person_counts_once(self):
        step = {"emp_no": "E1", "operator": "E1", "work_date": "2026-11-02", "op": "ret_inspect", "qty": 1,
                "warehouse_code": "W1", "work_ref": "ret:U-1:inspect"}
        self.assertEqual(self.push([{**step, "external_ref": "wms:W1:1"}]), (1, 0))
        self.assertEqual(self.push([{**step, "external_ref": "wms:W1:1"}]), (0, 1))     # resent
        self.assertEqual(self.push([{**step, "external_ref": "wms:W1:2"}]), (0, 1))     # same step, another event id
        # the next step of the same unit, the same step of another unit, another person on this unit: own records
        self.assertEqual(self.push([{**step, "external_ref": "wms:W1:3", "op": "ret_grade", "work_ref": "ret:U-1:grade"},
                                    {**step, "external_ref": "wms:W1:4", "work_ref": "ret:U-2:inspect"},
                                    {**step, "external_ref": "wms:W1:5", "emp_no": "E2", "operator": "E2"}]), (3, 0))
        # the parcel receipt: ret:{return id}:receipt
        receipt = {**step, "op": "ret_receipt", "work_ref": "ret:R-9:receipt"}
        self.assertEqual(self.push([{**receipt, "external_ref": "wms:W1:6"}, {**receipt, "external_ref": "wms:W1:7"}]), (1, 1))
        self.assertEqual(self.booked(), {("E1", "RET_INSPECT"): 2, ("E1", "RET_GRADE"): 1, ("E2", "RET_INSPECT"): 1,
                                         ("E1", "RET_RECEIPT"): 1})
        log = self.db.scalar(select(OperationLog).where(OperationLog.op_code == "RET_RECEIPT"))
        self.assertEqual((log.status, log.qty, log.emp_no), ("pending", 1.0, "E1"))

    def test_any_other_work_ref_is_only_a_reference(self):
        base = {"emp_no": "E1", "operator": "E1", "work_date": "2026-11-03", "qty": 1, "warehouse_code": "W1"}
        # the ret: shape with a non-ret op, a ret op with a client's order number: two records each
        self.assertEqual(self.push([{**base, "external_ref": "c-1", "op": "退货初检", "work_ref": "ret:U-5:inspect"},
                                    {**base, "external_ref": "c-2", "op": "退货初检", "work_ref": "ret:U-5:inspect"},
                                    {**base, "external_ref": "c-3", "op": "ret_inspect", "work_ref": "RMA-4711"},
                                    {**base, "external_ref": "c-4", "op": "ret_inspect", "work_ref": "RMA-4711"}]), (4, 0))
        refs = self.db.scalars(select(OperationLog.ref_no).where(OperationLog.work_date == date(2026, 11, 3))
                               .order_by(OperationLog.id)).all()
        self.assertEqual(refs, ["ret:U-5:inspect", "ret:U-5:inspect", "RMA-4711", "RMA-4711"])
        # in a file the ret: format is only a reference too
        rows = [{"工号": "E2", "日期": "2026-11-04", "作业类型": "ret_inspect", "数量": 1, "work_ref": "ret:U-6:inspect"},
                {"工号": "E2", "日期": "2026-11-04", "作业类型": "ret_inspect", "数量": 1, "work_ref": "ret:U-6:inspect"}]
        out = ingest_records(self.db, rows, source="import", system="generic", default_warehouse="W1")
        self.db.commit()
        self.assertEqual((out["created"], out["duplicates"], out["unmatched"]), (2, 0, 0))


class DownlinkSopStepsTests(Base_):
    STEPS = {"format": "shenyisop-v1", "intro": "退货初检的标准做法。负责人：Anna Publisher",
             "steps": [{"key": "s1", "title": "开箱", "instruction": "沿封口开箱，不划伤内容。", "check": "外箱照片已拍\n封口照片已拍；配件已清点",
                        "evidence": "外箱照片；封口照片"},
                       {"key": "s2", "title": "判定使用状态", "instruction": "未开封 / 开封未使用 / 已使用", "check": "", "evidence": ""}],
             "flowchart": [{"key": "f1", "label": "开始"}], "audience_roles": ["worker"]}

    def setUp(self):
        super().setUp()
        db = self.db
        self.today = wms_downlink._today()
        self.pkg = self.package("WP-W1-RET", "W1")
        self.pkg2 = self.package("WP-W2-RET", "W2")
        self.inspect = db.scalar(select(OperationType).where(OperationType.code == "RET_INSPECT"))
        self.grade = db.scalar(select(OperationType).where(OperationType.code == "RET_GRADE"))
        self.clean = db.scalar(select(OperationType).where(OperationType.code == "CLEAN"))
        self.inst = WmsInstance(name="Kunde A Essen", warehouse_code="W1", base_url="https://wms-a.example.com", tenant_slug="kunde-a",
                                secret_cipher="x")
        db.add(self.inst)
        db.commit()
        # RET_GRADE is used at W1 through a mapping, RET_INSPECT through a price of the package; CLEAN is not used there
        db.add(WmsOrderMapping(instance_id=self.inst.id, external_doc_type="return", work_package_id=self.pkg.id,
                               operation_type_id=self.grade.id, operation_code="RET_GRADE"))
        db.add(WorkPackageRate(work_package_id=self.pkg.id, rate_kind="customer_receivable", rate_basis="piece", unit_code="件",
                               operation_code="ret_inspect", rate_amount=1.8, effective_from=self.today - timedelta(days=30),
                               status="active"))
        db.commit()

    def package(self, no, wh):
        db = self.db
        customer = Customer(name=f"Kunde {no}")
        db.add(customer)
        db.flush()
        contract = CustomerContract(contract_no=f"C-{no}", customer_id=customer.id, title=no, delivery_model="werkvertrag",
                                    effective_from=date(2026, 1, 1))
        db.add(contract)
        db.flush()
        pkg = WorkPackage(package_no=no, customer_contract_id=contract.id, customer_id=customer.id, warehouse_code=wh,
                          name=f"Retouren {no}", delivery_model="werkvertrag", effective_from=date(2026, 1, 1), status="active")
        db.add(pkg)
        db.commit()
        return pkg

    def sop(self, code, content, *, package=None, op=None, active=True, description=None):
        sop = SopDocument(title=f"SOP {code}", code=code, category="process", content=content, description=description,
                          is_active=active, created_by="Anna Publisher")
        self.db.add(sop)
        self.db.flush()
        rev = sop_revisions.publish(self.db, sop, "Anna Publisher", "major")
        self.db.add(SopBinding(sop_id=sop.id, work_package_id=package.id if package else None,
                               operation_type_id=op.id if op else None, created_by="Anna Publisher"))
        self.db.add(SopAck(sop_id=sop.id, user_id=None, display_name="Bernd Worker", version=rev.version_label, revision_id=rev.id))
        self.db.commit()
        return sop, rev

    def snap(self):
        return wms_downlink.build_snapshot(self.db, self.inst, self.today)

    def test_bound_revisions_with_steps_and_nothing_personal(self):
        _, r1 = self.sop("SOP-RET-01", json.dumps(self.STEPS, ensure_ascii=False), package=self.pkg)
        _, r2 = self.sop("SOP-INSPECT", "<p>初检：开箱 &amp; 清点。</p>\n" + "细节 " * 600, op=self.inspect)
        self.sop("SOP-GRADE", "按等级标准判定。", op=self.grade, package=self.pkg)   # package + operation
        self.sop("SOP-CLEAN", "清洁做法", op=self.clean)                             # operation not used at W1
        self.sop("SOP-W2", "别的仓", package=self.pkg2)                                # another warehouse's package
        self.sop("SOP-OLD", "停用的", package=self.pkg, active=False)                  # inactive SOP
        snap = self.snap()
        sent = {r["sop_code"]: r for r in snap["sop_revisions"]}
        self.assertEqual(sorted(sent), ["SOP-GRADE", "SOP-INSPECT", "SOP-RET-01"])
        ret = sent["SOP-RET-01"]
        self.assertEqual(set(ret), {"id", "sop_code", "revision_no", "version_label", "title", "sha256", "change_class", "steps", "summary"})
        self.assertEqual((ret["id"], ret["revision_no"], ret["sha256"], ret["change_class"]), (r1.id, 1, r1.content_sha256, "major"))
        self.assertEqual(ret["steps"], [
            {"key": "s1", "title": "开箱", "how": "沿封口开箱，不划伤内容。", "checks": ["外箱照片已拍", "封口照片已拍", "配件已清点"],
             "evidence": ["外箱照片", "封口照片"]},
            {"key": "s2", "title": "判定使用状态", "how": "未开封 / 开封未使用 / 已使用", "checks": [], "evidence": []}])
        plain = sent["SOP-INSPECT"]
        self.assertEqual(plain["steps"], [])
        self.assertTrue(plain["summary"].startswith("初检：开箱 & 清点。"))
        self.assertEqual(len(plain["summary"]), 1500)
        self.assertNotIn("<p>", plain["summary"])
        self.assertEqual(plain["sha256"], r2.content_sha256)
        # no publisher, no acknowledgements, no files / images, no flowchart or audience
        text = json.dumps(snap["sop_revisions"], ensure_ascii=False)
        for secret in ("Bernd Worker", "published_by", "file_id", "media", "audience_roles", "flowchart", "acks"):
            self.assertNotIn(secret, text)
        found = {k for r in snap["sop_revisions"] for k in r} | {k for r in snap["sop_revisions"] for s in r["steps"] for k in s}
        self.assertFalse(found & {"name", "published_by", "published_at", "file_id", "media", "display_name"})
        self.assertEqual(wms_downlink.summary(snap)["sop_revisions"], 3)

    def test_the_snapshot_version_changes_with_the_bound_revision(self):
        sop, _ = self.sop("SOP-RET-01", json.dumps(self.STEPS, ensure_ascii=False), package=self.pkg)
        v1 = self.snap()["version"]
        self.assertEqual(self.snap()["version"], v1)                        # unchanged data → same version (304)
        sop.content = json.dumps({**self.STEPS, "intro": "第二版"}, ensure_ascii=False)
        self.db.commit()
        self.assertEqual(self.snap()["version"], v1)                        # a draft is not sent
        rev2 = sop_revisions.publish(self.db, sop, "Anna Publisher", "minor")
        self.db.commit()
        snap = self.snap()
        self.assertNotEqual(snap["version"], v1)
        self.assertEqual((snap["sop_revisions"][0]["id"], snap["sop_revisions"][0]["revision_no"], snap["sop_revisions"][0]["summary"]),
                         (rev2.id, 2, "第二版"))
        # binding an operation type used here adds that SOP and changes the version again
        v2 = snap["version"]
        self.sop("SOP-INSPECT", "初检", op=self.inspect)
        self.assertNotEqual(self.snap()["version"], v2)

    def test_parser_reads_lists_and_falls_back_to_the_description(self):
        steps, summary = wms_downlink.sop_steps(json.dumps({"format": "shenyisop-v1", "intro": "",
                                                            "steps": [{"title": "测试", "how": "跑脚本", "checks": ["通过", " ", "NTF"],
                                                                       "evidence": ["测试记录"]}]}), "简介")
        self.assertEqual(steps, [{"key": "step-1", "title": "测试", "how": "跑脚本", "checks": ["通过", "NTF"], "evidence": ["测试记录"]}])
        self.assertEqual(summary, "简介")
        self.assertEqual(wms_downlink.sop_steps(None, "只有附件的 SOP"), ([], "只有附件的 SOP"))
        self.assertEqual(wms_downlink.sop_steps('{"format": "other"}'), ([], '{"format": "other"}'))


if __name__ == "__main__":
    unittest.main()
