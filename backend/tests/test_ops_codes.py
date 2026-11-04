"""Returns / repair operation codes (docs/逆向处理与售后维修专项方案.md 4.0, 4.1, 8.2 H3) and what HR does with them.

· H3: the codes are created once by code, with Chinese and German names, category and unit, prices 0; HR edits are never
  overwritten; per-customer variants (REP_TEST_<品类>, REP_FLAT_<类别>) are not seeded.
· 4.0 op matching for our WMS (system 'wms' or a source a paired WmsInstance pushes with) and every ret_* / vas_* event:
  (a) our WMS's action map → (b) exact code → (c) exact name → (d) keyword, a keyword never overriding (a)–(c): 'relabel'
  is RELABEL (not LABEL through 'label'), return_* steps get their own codes (not all RET), the per-unit ret_* events
  (contract C1) their codes; a client's own type the earlier matching picked stays the client's.
· Every other source (customer files, other systems): exactly the results from before the returns codes — the list and
  the matcher of that time are compared over a broad corpus, clients and systems; a new code only takes a text nothing
  took before. Clients: own client's types, then generic ones; another customer's type never beats a generic hit.
· Default skill requirements per returns code (RET_GRADE / REP_TEST / BATT) are seeded once as suggestions; the
  component-level repair skills (REPAIR_BOARD, IPC_7711, SOLDER_FUME) start switched off.
· C1 per-unit key: work_ref 'ret:{unit}:{step}' with an op ret_… is the idempotency key (with the person), like
  'vas:' / 'vas_'; any other work_ref is a plain reference.
· C2: the downlink snapshot carries the current revision of every SOP bound to a package or an operation type used at
  the warehouse, with parsed steps — no names, files or acknowledgements — and its version changes with the revision."""
import json
import re
import unittest
from datetime import date, timedelta
from pathlib import Path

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
from backend.models.qualification import EmployeeSkill, Skill, SkillRequirement, SopBinding
from backend.models.warehouse import Warehouse
from backend.models.wms_link import WmsInstance, WmsOrderMapping
from backend.routers import operations
from backend.routers.operations import _hash_key
from backend.seed.init_data import OPERATION_TYPES, seed_operation_types
from backend.services import qualification as q
from backend.services import sop_revisions, wms_downlink
from backend.services.ops_ingest import (RETURNS_CODES, WMS_ACTION_CODES, Matcher, apply_match, ingest_records,
                                         is_wms_work_ref)

H3 =["RET_RECEIPT", "RET_UNKNOWN", "RET_INSPECT", "RET_GRADE", "RET_PHOTO", "RET_VIDEO", "REP_TEST", "REP_DIAG", "REP_LABOR",
      "REP_PARTS", "REP_SAFETY", "DATA_WIPE", "MEDIA_DESTROY", "RELABEL", "REPACK", "CLEAN", "RTV", "LIQ_PREP", "DESTROY",
      "BATT", "STORE_RET"]
C1 = {"ret_receipt": "RET_RECEIPT", "ret_inspect": "RET_INSPECT", "ret_grade": "RET_GRADE", "ret_photo": "RET_PHOTO",
      "ret_video": "RET_VIDEO", "ret_battery": "BATT", "ret_destroy": "DESTROY", "ret_relabel": "RELABEL",
      "ret_repack": "REPACK", "ret_clean": "CLEAN", "ret_test": "REP_TEST"}
KEY = "wms-key-ret"
# client-specific types HR had created before the returns codes (one customer's returns, another's picking)
CUSTOM = [{"code": "ZAL_RET", "name": "Zalando 退货", "category": "returns", "unit": "件", "client": "Zalando",
           "keywords": "return,retoure,退货"},
          {"code": "ACME_PICK", "name": "ACME 拣货", "category": "picking", "unit": "件", "client": "ACME", "keywords": "pick"}]
# texts of customer files and other systems — incl. every text the first draft of 4.0 moved to a new code
CORPUS = ["收货", "入库", "上架", "拣货", "配货", "打包", "复核", "贴标", "换标", "贴标/换标", "出库", "发货", "退货", "退件", "退货处理",
          "盘点", "pick", "Pick", "picking", "pack", "packing", "putaway", "ship", "Ship", "return", "Return", "returns", "count",
          "count_adjust", "transload_receive", "receive", "inbound", "receipt", "transfer", "outbound picking", "inventory",
          "label", "Label", "labeling", "relabel", "Relabel", "RELABEL", "relabeling", "Relabeling", "re-label", "relabel_x",
          "Umetikettierung", "Etikettierung", "etikettieren", "repack", "Repack", "REPACK", "repacking", "Umverpackung", "重新包装",
          "退货重新包装", "Wareneingang", "Kommissionierung", "Verpackung", "Retoure", "Retourenbearbeitung", "Inventur",
          "退货初检", "退货分级", "退货换标", "开箱视频", "清洁", "clean", "cleaning", "Reinigung", "destroy", "Destroy", "DESTROY",
          "销毁", "Vernichtung", "rtv", "RTV", "battery", "BATT", "test", "Funktionstest", "photo", "video", "grading", "inspection",
          "return_receive", "return_receipt", "return_inspect", "return_inspection", "return_grade", "return_photo",
          "return_relabel", "return_repack", "return_destroy", "return_test", "return_out", "return_in", "return_complete",
          "fba 备货", "temu 分拣", "卸柜 20GP", "装柜 40GP/HC", "项目作业(计时)", "Projektarbeit", "RECV", "PICK", "PROJ",
          "WMS_RETURN", "WMS_TASK", "x", "hold", "release_hold", "exception", "task_cancel", "STORE_RET", "LIQ_PREP", "REP_TEST"]
CLIENTS = (None, "Zalando", "ACME", "Other")
# the seed before the returns round: the round only appended its codes (asserted below), so it is the list without them
PRE_ROUND_TYPES = [t for t in OPERATION_TYPES if t["code"] not in H3]


def type_db(types):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    db.add_all([OperationType(**t) for t in types])
    db.commit()
    return engine, db


def code(matcher, op, client=None, source_id=None):
    t = matcher.op_type(op, client, source_id)
    return t.code if t else None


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

    def code_of(self, op, client=None, system="generic"):
        """generic = a customer file / another system; wms = our WMS; * = our own by-code input."""
        return code(Matcher(self.db, system), op, client)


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

    # ── 4.0 matching order (our WMS) ──
    def test_c1_events_and_return_steps_get_their_own_codes(self):
        for op, want in C1.items():
            for system in ("generic", "wms"):          # a ret_* event is our WMS's namespace, from any source
                self.assertEqual(self.code_of(op, system=system), want, (op, system))
            self.assertEqual(WMS_ACTION_CODES[op], want)
        self.assertEqual(self.code_of("ret_unknown"), "RET_UNKNOWN")
        for op, want in {"return_inspect": "RET_INSPECT", "return_receive": "RET_RECEIPT", "return_grade": "RET_GRADE",
                         "Return_Photo": "RET_PHOTO", "return_relabel": "RELABEL", "return_destroy": "DESTROY"}.items():
            self.assertEqual(self.code_of(op, system="wms"), want, op)
        # the same texts in a customer file keep their earlier codes (RET / RECV / LABEL through a keyword)
        for op, want in {"return_inspect": "RET", "return_receive": "RECV", "return_grade": "RET", "Return_Photo": "RET",
                         "return_relabel": "LABEL", "return_destroy": "RET"}.items():
            self.assertEqual(self.code_of(op), want, op)
        # the WMS stock-in of a return keeps its code; an unknown return_* text keeps the keyword match (as before)
        self.assertEqual(self.code_of("return", system="wms"), "RET")
        self.assertEqual(self.code_of("return_complete", system="wms"), "RET")

    def test_relabel_from_our_wms_is_relabel_and_a_file_keeps_label(self):
        self.assertEqual(old_op_type(self.db.scalars(select(OperationType)).all(), "relabeling").code, "LABEL")  # the old way
        for op in ("relabel", "RELABEL", "Relabeling", "relabel 10 Stück", "Umetikettierung", "退货换标"):
            self.assertEqual(self.code_of(op, system="wms"), "RELABEL", op)
            self.assertEqual(self.code_of(op), "LABEL", op)                    # a customer file: as before
        self.assertEqual(self.code_of("ret_relabel"), "RELABEL")
        self.assertEqual(self.code_of("RELABEL", system="*"), "RELABEL")       # our own barcode of the code
        # our WMS's value-added relabel stays on LABEL (its prices and piece rates are set there), now explicitly
        for system in ("generic", "wms"):
            self.assertEqual(self.code_of("vas_relabel", system=system), "LABEL")
            self.assertEqual(self.code_of("vas_relabel_in", system=system), "LABEL")
            # 贴标 / 换标 / label stays on LABEL as before
            for op in ("贴标", "换标", "label", "Etikettierung", "贴标/换标"):
                self.assertEqual(self.code_of(op, system=system), "LABEL", op)

    def test_a_keyword_never_overrides_the_map_an_exact_code_or_an_exact_name(self):
        self.db.add(OperationType(code="LABEL_CHECK", name="标签复核", unit="件", keywords="复核"))
        self.db.commit()
        for system in ("generic", "wms"):
            self.assertEqual(self.code_of("label_check", system=system), "LABEL_CHECK")   # (b) before 'label' / 'check'
            self.assertEqual(self.code_of("标签复核", system=system), "LABEL_CHECK")       # (c) before PACK's 复核
            self.assertEqual(self.code_of("重新包装", system=system), "VAS_REPACK")        # the existing name keeps its code
        self.assertEqual(self.code_of("退货初检", system="wms"), "RET_INSPECT")          # (c) before RET's 退货
        self.assertEqual(self.code_of("Retouren-Erstprüfung", system="wms"), "RET_INSPECT")
        self.assertEqual(self.code_of("退货重新包装", system="wms"), "REPACK")           # (c) before PACK's 包装
        # a mapped action whose code is switched off is not guessed by keyword
        t = self.db.scalar(select(OperationType).where(OperationType.code == "RET_INSPECT"))
        t.is_active = False
        self.db.commit()
        m = Matcher(self.db, "wms")
        self.assertIsNone(m.op_type("return_inspect"))                       # not RET through 'return'
        self.assertIn("RET_INSPECT", m.unmatched_reason("return_inspect"))
        # an unmapped event of our WMS stays unmatched for a person to look at, from any source
        for m in (Matcher(self.db, "wms"), Matcher(self.db)):
            self.assertIsNone(m.op_type("ret_wrap_label"))
            self.assertIn("没有对应的作业类型", m.unmatched_reason("ret_wrap_label"))
            self.assertIsNone(m.op_type("vas_gift_label"))
        # a customer file's text is no WMS action: the plain reason
        self.assertEqual(Matcher(self.db).unmatched_reason("Sonderwunsch"), "作业类型未识别: Sonderwunsch")

    def test_the_wms_stock_write_off_is_not_counted_as_destruction_work(self):
        m = Matcher(self.db)
        self.assertIsNone(m.op_type("destroy"))                              # unmatched, as before
        self.assertIn("ret_destroy", m.unmatched_reason("destroy"))
        self.assertEqual(self.code_of("DESTROY"), "DESTROY")                 # a file using the code
        self.assertEqual(self.code_of("ret_destroy"), "DESTROY")
        self.assertEqual(self.code_of("销毁处理（经审批）"), "DESTROY")

    # ── every other source: exactly as before the returns codes ──
    def test_files_and_other_systems_resolve_exactly_as_before_the_returns_codes(self):
        # the returns round only appended its codes, so the earlier seed is the list without them
        self.assertEqual(RETURNS_CODES, set(H3))
        self.assertEqual([t["code"] for t in OPERATION_TYPES[-len(H3):]], H3)
        engines = []
        e1, before = type_db(PRE_ROUND_TYPES + CUSTOM)          # before: the earlier list and the earlier matcher
        e2, after = type_db(PRE_ROUND_TYPES + CUSTOM)           # an upgraded installation: + the seed of the new codes
        engines += [(e1, before), (e2, after)]
        self.addCleanup(lambda: [(db.close(), e.dispose()) for e, db in engines])
        self.assertEqual(seed_operation_types(after), len(H3))
        after.commit()
        old_types = before.scalars(select(OperationType).order_by(OperationType.id)).all()
        newly_reached = set()
        for system in ("generic", "mabang", "lingxing", "eccang", "ybkpi", "container_app"):
            m = Matcher(after, system)
            for client in CLIENTS:
                for op in CORPUS:
                    old = old_op_type(old_types, op, client)
                    new = code(m, op, client)
                    if old is not None:
                        self.assertEqual(new, old.code, (system, client, op))
                    elif new is not None:   # nothing took the text before: only a new code may take it now
                        self.assertIn(new, RETURNS_CODES, (system, client, op))
                        newly_reached.add(op)
        self.assertEqual(newly_reached, {"clean", "Destroy", "DESTROY", "rtv", "RTV", "开箱视频", "BATT", "STORE_RET",
                                         "LIQ_PREP", "REP_TEST"})
        # the texts the first draft moved to new, unpriced codes — and the client's own type the map bypassed
        m = Matcher(after)
        for op, want in {"repack": "PACK", "Repack": "PACK", "REPACK": "PACK", "退货重新包装": "PACK", "退货初检": "RET",
                         "退货分级": "RET", "退货换标": "LABEL", "relabeling": "LABEL", "Umetikettierung": "LABEL",
                         "return_receive": "RECV", "return_inspect": "RET", "Retoure": "RET"}.items():
            self.assertEqual(code(m, op), want, op)
        for op in ("return", "Return", "Retoure", "退货初检", "退货分级", "退货换标", "return_receive", "return_inspect"):
            self.assertEqual(code(m, op, "Zalando"), "ZAL_RET", op)
        self.assertEqual(code(m, "picking", "ACME"), "ACME_PICK")
        self.assertEqual(code(m, "pick", "ACME"), "PICK")                    # an exact code still beats a keyword
        self.assertEqual(code(m, "picking"), "PICK")

    def test_a_customer_file_stores_the_earlier_codes(self):
        self.db.add_all([OperationType(**t) for t in CUSTOM] + [Employee(emp_no="E1", name="Ann", status="active", source_type="own",
                                                                         primary_warehouse="W1")])
        self.db.commit()
        rows = [{"工号": "E1", "日期": "2026-11-05", "作业类型": op, "数量": 1, "客户": client or "", "作业单号": f"f-{i}"}
                for i, (op, client) in enumerate([("repack", None), ("退货初检", None), ("退货分级", None), ("退货换标", None),
                                                  ("return_receive", None), ("Retoure", None), ("Retoure", "ACME"),
                                                  ("return", "Zalando"), ("退货初检", "Zalando")])]
        out = ingest_records(self.db, rows, source="import", system="generic", default_warehouse="W1")
        self.db.commit()
        self.assertEqual((out["created"], out["unmatched"]), (9, 0))
        got = self.db.execute(select(OperationLog.op_label, OperationLog.client, OperationLog.op_code)
                              .order_by(OperationLog.id)).all()
        self.assertEqual([tuple(r) for r in got], [
            ("repack", None, "PACK"), ("退货初检", None, "RET"), ("退货分级", None, "RET"), ("退货换标", None, "LABEL"),
            ("return_receive", None, "RECV"), ("Retoure", None, "RET"), ("Retoure", "ACME", "RET"),
            ("return", "Zalando", "ZAL_RET"), ("退货初检", "Zalando", "ZAL_RET")])

    def test_a_paired_wms_source_uses_the_map_an_unpaired_one_does_not(self):
        db = self.db
        db.add(Employee(emp_no="E1", name="Ann", status="active", source_type="own", primary_warehouse="W1"))
        paired = IngestSource(name="WMS · Kunde A", system="generic", key_prefix="p", key_hash="h-paired", default_warehouse="W1",
                              enabled=True, scopes="ops:write")
        other = IngestSource(name="Kunden-ERP", system="generic", key_prefix="o", key_hash="h-other", default_warehouse="W1",
                             enabled=True, scopes="ops:write")
        db.add_all([paired, other])
        db.flush()
        db.add(WmsInstance(name="Kunde A", warehouse_code="W1", base_url="https://wms-a.example.com", tenant_slug="kunde-a",
                           secret_cipher="x", ingest_source_id=paired.id))
        db.commit()
        m = Matcher(db, "generic")
        self.assertTrue(m.is_wms_source(paired.id))
        self.assertFalse(m.is_wms_source(other.id))
        self.assertFalse(m.is_wms_source(None))
        self.assertTrue(Matcher(db, "wms").is_wms_source(None))
        for op, ours, theirs in (("return_inspect", "RET_INSPECT", "RET"), ("return_receive", "RET_RECEIPT", "RECV"),
                                 ("relabel", "RELABEL", "LABEL"), ("退货初检", "RET_INSPECT", "RET"), ("return", "RET", "RET"),
                                 ("ret_grade", "RET_GRADE", "RET_GRADE")):
            self.assertEqual(code(m, op, None, paired.id), ours, op)
            self.assertEqual(code(m, op, None, other.id), theirs, op)
        # end to end, and a later re-match of a stored record keeps knowing its source
        base = {"emp_no": "E1", "operator": "E1", "work_date": "2026-11-06", "qty": 1, "warehouse_code": "W1", "op": "return_inspect"}
        for src, ref in ((paired, "p-1"), (other, "o-1")):
            ingest_records(db, [{**base, "external_ref": ref}], source="api", system="generic", ingest_source_id=src.id,
                           dedupe_namespace=f"{src.id}:generic:W1", default_warehouse="W1")
        db.commit()
        self.assertEqual(dict(db.execute(select(OperationLog.ingest_source_id, OperationLog.op_code)).all()),
                         {paired.id: "RET_INSPECT", other.id: "RET"})
        t = db.scalar(select(OperationType).where(OperationType.code == "RET_INSPECT"))
        t.is_active = False
        db.commit()
        ingest_records(db, [{**base, "external_ref": "p-2"}], source="api", system="generic", ingest_source_id=paired.id,
                       dedupe_namespace=f"{paired.id}:generic:W1", default_warehouse="W1")
        db.commit()
        log = db.scalar(select(OperationLog).where(OperationLog.source_event_id == "p-2"))
        self.assertEqual(log.status, "unmatched")                            # not RET through 'return'
        self.assertIn("RET_INSPECT", log.match_issue)
        t.is_active = True
        db.commit()
        apply_match(log, Matcher(db, log.source_system))                     # as 「重新匹配」 does
        self.assertEqual((log.status, log.op_code), ("pending", "RET_INSPECT"))

    # ── clients ──
    def test_another_customers_type_never_beats_a_generic_one(self):
        self.db.add_all([OperationType(**t) for t in CUSTOM])
        self.db.commit()
        for system in ("generic", "wms"):
            m = Matcher(self.db, system)
            self.assertEqual(code(m, "Retoure"), "RET", system)               # not ZAL_RET through the longer 'retoure'
            self.assertEqual(code(m, "Retoure", "ACME"), "RET", system)
            self.assertEqual(code(m, "Retoure", "Zalando"), "ZAL_RET", system)
            self.assertEqual(code(m, "picking", "ACME"), "ACME_PICK", system)
            self.assertEqual(code(m, "picking", "Zalando"), "PICK", system)
            self.assertEqual(code(m, "fba 备货"), "AMZ_FBA", system)          # nothing generic matches: as before
        # apply_match never attributes the record to another customer
        for client in (None, "ACME"):
            log = OperationLog(op_no="X", op_label="Retoure", op_code="Retoure", work_date=date(2026, 11, 5), client=client,
                               source="import", status="pending", employee_id=1)
            apply_match(log, Matcher(self.db))
            self.assertEqual((log.op_code, log.client), ("RET", client))
        # another customer's type created before a generic one with the same keyword does not take a generic text
        self.db.add(OperationType(code="ACME_SPEC", name="ACME 特检", unit="件", client="ACME", keywords="sonderprüfung"))
        self.db.commit()
        self.db.add(OperationType(code="SPEC", name="特检", unit="件", keywords="sonderprüf"))
        self.db.commit()
        old_types = self.db.scalars(select(OperationType).order_by(OperationType.id)).all()
        self.assertEqual(old_op_type(old_types, "Sonderprüfung 7").code, "ACME_SPEC")    # the earlier matcher did
        for system in ("generic", "wms"):
            m = Matcher(self.db, system)
            self.assertEqual(code(m, "Sonderprüfung 7"), "SPEC", system)
            self.assertEqual(code(m, "Sonderprüfung 7", "Zalando"), "SPEC", system)
            self.assertEqual(code(m, "Sonderprüfung 7", "ACME"), "ACME_SPEC", system)

    def test_our_wms_keeps_a_clients_own_type_and_its_ledger_actions(self):
        self.db.add_all([OperationType(**t) for t in CUSTOM])
        self.db.commit()
        old_types = self.db.scalars(select(OperationType).where(OperationType.code.not_in(H3)).order_by(OperationType.id)).all()
        m = Matcher(self.db, "wms")
        # the ledger actions our WMS sends resolve as before, with and without a client
        for op in ("receipt", "putaway", "pick", "ship", "return", "return_out", "transfer", "replenishment", "count",
                   "count_adjust", "transload_receive", "task_accept", "task_start", "task_complete", "task_cancel", "destroy"):
            for client in CLIENTS:
                old = old_op_type(old_types, op, client)
                self.assertEqual(code(m, op, client), old.code if old else None, (op, client))
        self.assertEqual(code(m, "return", "Zalando"), "ZAL_RET")            # the client's own type, not RET by the map
        self.assertEqual(code(m, "vas_relabel", "Zalando"), "LABEL")
        # a client's type whose keyword a value-added event contains keeps that event, as before; a per-unit returns
        # step never lands on a client's per-return type (one unit has up to eleven steps)
        self.db.add(OperationType(code="ZAL_CHECK", name="Zalando 检查（按退货单）", unit="单", client="Zalando",
                                  keywords="inspect,label"))
        self.db.commit()
        m = Matcher(self.db, "wms")
        self.assertEqual(code(m, "vas_relabel", "Zalando"), "ZAL_CHECK")
        self.assertEqual(old_op_type(self.db.scalars(select(OperationType).order_by(OperationType.id)).all(), "vas_relabel",
                                     "Zalando").code, "ZAL_CHECK")
        for op in ("ret_inspect", "ret_relabel"):
            self.assertEqual(code(m, op, "Zalando"), WMS_ACTION_CODES[op], op)
        self.assertEqual(code(m, "vas_relabel", "ACME"), "LABEL")


class QualificationDefaultsTests(Base_):
    """The per-step skill gates bite out of the box: default requirements for RET_GRADE / REP_TEST / BATT, suggestions HR
    can change; the skills only soldering needs start switched off (module swap only)."""

    def setUp(self):
        super().setUp()
        q.seed_catalogue(self.db)
        self.db.commit()

    def reqs(self):
        rows = self.db.execute(select(OperationType.code, Skill.code, SkillRequirement.min_level, SkillRequirement.work_package_id)
                               .join(OperationType, OperationType.id == SkillRequirement.operation_type_id)
                               .join(Skill, Skill.id == SkillRequirement.skill_id)).all()
        return sorted(tuple(r) for r in rows)

    def op_id(self, op):
        return self.db.scalar(select(OperationType.id).where(OperationType.code == op))

    def skill(self, code):
        return self.db.scalar(select(Skill).where(Skill.code == code))

    def test_default_requirements_are_seeded_once_and_bite(self):
        self.assertEqual(self.reqs(), [])                                   # nothing gated before
        self.assertEqual(q.seed_default_requirements(self.db), 3)
        self.db.commit()
        self.assertEqual(self.reqs(), [("BATT", "BATTERY", 1, None), ("REP_TEST", "FUNC_TEST", 2, None),
                                       ("RET_GRADE", "RET_GRADING", 2, None)])
        req = self.db.scalar(select(SkillRequirement).where(SkillRequirement.operation_type_id == self.op_id("RET_GRADE")))
        self.assertIn("HR 可以改或删", req.notes)
        # the gate bites: nobody without a valid RET_GRADING L2 is dispatched to grading
        emp = Employee(emp_no="E9", name="Cem", status="active", source_type="own", primary_warehouse="W1")
        self.db.add(emp)
        self.db.commit()
        day = date(2026, 11, 2)
        problems = q.check_qualified(self.db, [emp], self.op_id("RET_GRADE"), None, day)
        self.assertEqual([(p["kind"], p["skill_code"], p["required_level"]) for p in problems], [("missing_skill", "RET_GRADING", 2)])
        self.db.add(EmployeeSkill(employee_id=emp.id, skill_id=self.skill("RET_GRADING").id, level=1, valid_from=day,
                                  assessed_by="QA", status="active"))
        self.db.commit()
        self.assertEqual([p["kind"] for p in q.check_qualified(self.db, [emp], self.op_id("RET_GRADE"), None, day)], ["level_too_low"])
        self.assertEqual([p["skill_code"] for p in q.check_qualified(self.db, [emp], self.op_id("REP_TEST"), None, day)], ["FUNC_TEST"])
        self.assertEqual([p["skill_code"] for p in q.check_qualified(self.db, [emp], self.op_id("BATT"), None, day)], ["BATTERY"])
        self.assertEqual(q.check_qualified(self.db, [emp], self.op_id("RET_INSPECT"), None, day), [])   # no default there
        # HR's changes stay: a raised level, a removed requirement is not put back
        req.min_level = 3
        self.db.delete(self.db.scalar(select(SkillRequirement).where(SkillRequirement.operation_type_id == self.op_id("BATT"))))
        self.db.commit()
        self.assertEqual(q.seed_default_requirements(self.db), 0)
        self.db.commit()
        self.assertEqual(self.reqs(), [("REP_TEST", "FUNC_TEST", 2, None), ("RET_GRADE", "RET_GRADING", 3, None)])

    def test_an_operation_type_with_requirements_is_left_alone_and_a_missing_skill_is_tried_later(self):
        # HR already requires something else for grading; the battery skill is missing in this catalogue
        self.db.add(SkillRequirement(skill_id=self.skill("RET_RECEIVE").id, min_level=1, operation_type_id=self.op_id("RET_GRADE")))
        self.db.delete(self.skill("BATTERY"))
        self.db.commit()
        self.assertEqual(q.seed_default_requirements(self.db), 1)           # REP_TEST only
        self.db.commit()
        self.assertEqual(self.reqs(), [("REP_TEST", "FUNC_TEST", 2, None), ("RET_GRADE", "RET_RECEIVE", 1, None)])
        self.assertEqual(q.seed_catalogue(self.db), 1)                      # BATTERY back
        self.assertEqual(q.seed_default_requirements(self.db), 1)           # now BATT
        self.db.commit()
        self.assertIn(("BATT", "BATTERY", 1, None), self.reqs())
        self.assertEqual(q.seed_default_requirements(self.db), 0)

    def test_startup_seed_creates_the_default_requirements(self):
        from backend.seed.init_data import run_seed
        engine, db = type_db([])
        self.addCleanup(engine.dispose)
        self.addCleanup(db.close)
        run_seed(db)
        db.commit()
        run_seed(db)
        db.commit()
        rows = db.execute(select(OperationType.code, Skill.code, SkillRequirement.min_level)
                          .join(OperationType, OperationType.id == SkillRequirement.operation_type_id)
                          .join(Skill, Skill.id == SkillRequirement.skill_id)).all()
        self.assertEqual(sorted(tuple(r) for r in rows), [("BATT", "BATTERY", 1), ("REP_TEST", "FUNC_TEST", 2),
                                                          ("RET_GRADE", "RET_GRADING", 2)])

    def test_the_skills_only_soldering_needs_start_switched_off(self):
        inactive = set(self.db.scalars(select(Skill.code).where(Skill.is_active.is_(False))).all())
        self.assertEqual(inactive, {"REPAIR_BOARD", "IPC_7711", "SOLDER_FUME"})
        for c in ("IPC_7711", "SOLDER_FUME"):
            s = self.skill(c)
            self.assertTrue(s.legal_note.startswith(q.REPAIR_DEPTH_NOTE), c)   # the module-swap note
            self.assertIn("默认停用", s.description)
        self.assertIn("CIS 证书 24 个月", self.skill("IPC_7711").legal_note)
        self.assertIn("TRGS 528", self.skill("SOLDER_FUME").legal_note)
        self.assertTrue(self.skill("ESD").is_active)                        # module swap still needs ESD
        # an existing catalogue is never changed by the seed
        s = self.skill("IPC_7711")
        s.is_active = True
        self.db.commit()
        self.assertEqual(q.seed_catalogue(self.db), 0)
        self.assertTrue(self.skill("IPC_7711").is_active)


class DefaultsDocLegalMarkersTests(unittest.TestCase):
    """docs/逆向处理默认标准.md states no legal point as settled fact: AVV, § 632 Abs. 3, § 476 Abs. 2 and the destruction rules
    are marked 需确认, the ESPR / KrWG scope is an open item for a Rechtsanwalt, and the client CSV export's serial / IMEI
    is flagged for the data protection advisor."""
    DOC = Path(__file__).resolve().parents[2] / "docs" / "逆向处理默认标准.md"
    MARK = "需确认：数据保护顾问 / Rechtsanwalt"

    def setUp(self):
        self.text = self.DOC.read_text(encoding="utf-8")
        self.sections = {part.split("\n", 1)[0].split("、")[0]: part for part in re.split(r"(?m)^## ", self.text)[1:]}

    def test_legal_statements_are_marked_to_be_confirmed(self):
        self.assertNotIn("这是法律要求", self.text)
        # the SOP chapter (五) is the seeded templates word for word; everywhere else a legal reference carries the mark
        rest = [line for name, part in self.sections.items() if name != "五" for line in part.splitlines()]
        stated = [line for line in rest if any(k in line for k in ("§ 476 Abs. 2", "§ 632 Abs. 3", "Art. 28 DSGVO", "AVV 不开工"))]
        self.assertGreaterEqual(len(stated), 6)
        for line in stated:
            self.assertIn(self.MARK, line, line[:80])
        # the destruction rules: the hard rule, the unknown-owner rule and the decision point
        for start in ("**硬规则**", "| 无主件识别窗口 |", "| 销毁 |"):
            line = next(x for x in rest if x.startswith(start))
            self.assertIn(self.MARK, line, start)

    def test_open_items_name_the_espr_scope_and_the_csv_identifiers(self):
        todo = self.sections["八"]
        row = next(line for line in todo.splitlines() if "ESPR / KrWG 销毁禁令的适用范围和例外" in line)
        self.assertTrue(row.startswith("| 15 |"))
        self.assertIn("Rechtsanwalt", row.split("|")[4])                        # the owner column
        csv_line = next(line for line in todo.splitlines() if "CSV" in line)
        for word in ("序列号", "IMEI", "需确认：数据保护顾问"):
            self.assertIn(word, csv_line)
        # the catalogue statement follows the code: the soldering-only skills start switched off too
        self.assertIn("「焊接烟尘安全指导」只有焊接才用得到，同样默认**停用**", self.sections["一"])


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
