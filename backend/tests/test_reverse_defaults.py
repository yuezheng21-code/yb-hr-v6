"""Default standards for returns / after-sales repair (docs/逆向处理默认标准.md, owner decisions 2026-11).

· The R01–R14 SOPs (module swap only, plus the lithium battery SOP) are seeded into the SOP library once, as templates:
  not published, not visible or acknowledgeable to workers, not bindable, never gating dispatch, never published by the
  legacy backfill — until a QA lead reviews, adjusts and publishes one; then it is an ordinary SOP.
· A fresh skill catalogue has component-level repair (REPAIR_BOARD) switched off with the module-swap note.
· The defaults document is in the knowledge catalogue and its worked cost examples are the C3 formula's numbers."""
import asyncio
import json
import re
import unittest
from datetime import date
from decimal import ROUND_CEILING, Decimal
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.employee import Employee
from backend.models.operation import OperationType
from backend.models.personnel import SopAck, SopDocument
from backend.models.qualification import Skill, SopBinding, SopRevision
from backend.models.system_setting import SystemSetting
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.routers import clock, knowledge, personnel, skills, sop_revisions as sop_api, work_jobs as wj
from backend.seed import reverse_sops as rs
from backend.services import qualification as q
from backend.services import sop_revisions as sr
from backend.tests.test_live_work import DEFAULT_LOCAL_TIME, FrozenClock

DOC = Path(__file__).resolve().parents[2] / "docs" / "逆向处理默认标准.md"
PLAN = Path(__file__).resolve().parents[2] / "docs" / "逆向处理与售后维修专项方案.md"


class ReverseDefaultsTests(unittest.TestCase):
    def setUp(self):
        self.clock = FrozenClock(DEFAULT_LOCAL_TIME).start()
        self.addCleanup(self.clock.stop)
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        db = self.db = sessionmaker(bind=self.engine)()
        self.mgr = User(username="mgr", password_hash="x", display_name="Site Manager", role="admin")
        self.qa = User(username="qa", password_hash="x", display_name="QA Lead", role="hr")
        self.u1 = User(username="w1", password_hash="x", display_name="Ann", role="worker")
        self.lead = User(username="tl", password_hash="x", display_name="Lea", role="team_leader")
        db.add_all([self.mgr, self.qa, self.u1, self.lead, Warehouse(code="W1", name="Essen")])
        db.flush()
        self.e1 = Employee(emp_no="E1", name="Ann", status="active", source_type="own", primary_warehouse="W1", user_id=self.u1.id)
        self.e3 = Employee(emp_no="E3", name="Cem", status="active", source_type="own", primary_warehouse="W1")  # no account
        self.op = OperationType(code="RET_INSPECT", name="退货初检", unit="件", is_active=True)
        db.add_all([self.e1, self.e3, self.op])
        db.commit()
        self.added = rs.seed_reverse_sop_templates(db)
        db.commit()
        clock.create_qr_code(clock.QrCodeIn(warehouse_code="W1", label="门口"), self.mgr, db)

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    # ── helpers ──
    def template(self, code="SOP-R03") -> SopDocument:
        return self.db.scalar(select(SopDocument).where(SopDocument.code == code))

    def save(self, sop, content=None, is_active=None, category=None, code=None, user=None):
        return asyncio.run(personnel.update_sop(sop.id, title=sop.title, category=category or sop.category, language=sop.language,
                                                warehouse_code=None, description=sop.description,
                                                content=content if content is not None else sop.content, version="1.0",
                                                required=True, is_active=sop.is_active if is_active is None else is_active,
                                                file=None, code=code, user=user or self.qa, db=self.db))

    def revisions(self, sop_id=None) -> int:
        stmt = select(func.count(SopRevision.id))
        if sop_id is not None:
            stmt = stmt.where(SopRevision.sop_id == sop_id)
        return self.db.scalar(stmt)

    def create_job(self, ids):
        return wj.create_job(wj.JobIn(warehouse_code="W1", operation_type_id=self.op.id, employee_ids=ids), self.mgr, self.db)

    # ── seeding ──
    def test_templates_are_seeded_once_unpublished_inactive_and_never_overwritten(self):
        codes = [t["code"] for t in rs.TEMPLATES]
        self.assertEqual(self.added, len(codes))
        self.assertEqual(len(codes), 15)
        self.assertIn("SOP-R05A", codes)
        self.assertNotIn("SOP-R05B", codes)   # electronic fault diagnosis is not offered
        rows = self.db.scalars(select(SopDocument).where(SopDocument.code.in_(codes))).all()
        self.assertEqual(len(rows), len(codes))
        self.assertTrue(all(sr.is_template(s) and not s.is_active and not s.required for s in rows))
        self.assertEqual(self.revisions(), 0)
        # a second startup adds nothing and changes nothing
        r03 = self.template("SOP-R03")
        self.save(r03, content=r03.content.replace("开箱清点", "开箱清点（客户版）"))
        edited = self.template("SOP-R03").content
        self.assertEqual(rs.seed_reverse_sop_templates(self.db), 0)
        self.db.commit()
        self.assertEqual(self.template("SOP-R03").content, edited)
        # a renamed template is not created again under its old code
        r01 = self.template("SOP-R01")
        self.save(r01, code="SOP-RET-01")
        self.assertEqual(rs.seed_reverse_sop_templates(self.db), 0)
        self.db.commit()
        self.assertIsNone(self.template("SOP-R01"))
        self.assertEqual(self.db.scalar(select(func.count(SopDocument.id)).where(SopDocument.created_by == sr.TEMPLATE_AUTHOR)), len(codes))
        marker = json.loads(self.db.get(SystemSetting, rs.MARKER_KEY).value)
        self.assertEqual(sorted(marker), sorted(codes))

    def test_an_existing_document_with_the_code_is_never_touched(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        db = sessionmaker(bind=engine)()
        try:
            own = SopDocument(title="我们自己的初检 SOP", category="process", content="自己写的", code="sop-r03", created_by="HR")
            db.add(own)
            db.commit()
            added = rs.seed_reverse_sop_templates(db)
            db.commit()
            self.assertEqual(added, len(rs.TEMPLATES) - 1)
            self.assertEqual(db.scalar(select(func.count(SopDocument.id)).where(func.upper(SopDocument.code) == "SOP-R03")), 1)
            self.assertEqual(db.get(SopDocument, own.id).content, "自己写的")
        finally:
            db.close()
            engine.dispose()

    def test_startup_seed_creates_the_templates_once(self):
        from backend.seed.init_data import run_seed
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        db = sessionmaker(bind=engine)()
        try:
            run_seed(db)
            db.commit()
            run_seed(db)
            db.commit()
            n = db.scalar(select(func.count(SopDocument.id)).where(SopDocument.created_by == sr.TEMPLATE_AUTHOR))
            from backend.seed.handbook_sops import template_codes   # 教材模板 are seeded by the same startup
            self.assertEqual(n, len(rs.TEMPLATES) + len(template_codes()))
            self.assertEqual(db.scalar(select(func.count(SopRevision.id))), 0)
            self.assertFalse(db.scalar(select(Skill.is_active).where(Skill.code == "REPAIR_BOARD")))
        finally:
            db.close()
            engine.dispose()

    # ── invisible to workers, never gating ──
    def test_workers_never_see_acknowledge_or_get_bound_to_a_template(self):
        codes = {t["code"] for t in rs.TEMPLATES}
        for active in (False, True):   # also after a QA lead switched it on but did not publish yet
            sop = self.template("SOP-R03")
            self.save(sop, is_active=active)
            self.assertFalse({s["code"] for s in personnel.list_sop(self.u1, self.db)} & codes)
            self.assertFalse({s.get("code") for s in personnel.list_sop(self.lead, self.db)} & codes)
            with self.assertRaises(HTTPException) as ctx:
                personnel.ack_sop(sop.id, self.u1, self.db)
            self.assertEqual(ctx.exception.status_code, 404)
            with self.assertRaises(HTTPException):
                personnel.sop_file(sop.id, False, False, None, self.u1, self.db)
            with self.assertRaises(HTTPException) as ctx:
                sop_api.add_binding(sop.id, sop_api.BindingIn(operation_type_id=self.op.id), self.qa, self.db)
            self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(self.db.scalar(select(func.count(SopAck.id))), 0)
        self.assertEqual(self.db.scalar(select(func.count(SopBinding.id))), 0)
        self.assertEqual(self.revisions(), 0)

    def test_a_template_never_gates_dispatch(self):
        sop = self.template("SOP-R03")
        self.save(sop, is_active=True)
        self.assertEqual(sr.current_revisions_for(self.db, None, self.op.id), [])
        self.assertIsNone(sr.current_revision_for(self.db, None, self.op.id))
        self.assertEqual(q.check_qualified(self.db, [self.e1, self.e3], self.op.id, None, date(2026, 11, 2)), [])
        job = self.create_job([self.e1.id, self.e3.id])   # nobody acknowledged anything: still dispatched
        self.assertTrue(job)
        self.assertEqual(self.revisions(), 0)

    def test_editors_see_templates_as_unpublished_and_the_legacy_backfill_never_publishes_them(self):
        rows = {s["code"]: s for s in personnel.list_sop(self.qa, self.db)}
        r10 = rows["SOP-R10"]
        self.assertTrue(r10["unpublished"] and r10["template"])
        self.assertIsNone(r10["revision"])
        self.assertEqual(r10["draft"]["steps"][0]["title"], "开测前")
        self.assertEqual(sr.backfill_legacy(self.db), 0)
        # editing the draft — even changing category, code and switching it on — never publishes it
        sop = self.template("SOP-R10")
        out = self.save(sop, category="quality", is_active=True)
        self.assertTrue(out["draft_dirty"])
        self.assertIsNone(out["revision"])
        personnel.list_sop(self.qa, self.db)
        personnel.list_sop(self.u1, self.db)
        sop_api.list_revisions(sop.id, self.qa, self.db)
        self.assertEqual(self.revisions(sop.id), 0)
        # a real SOP from before revisions (not a template) is still migrated as before
        legacy = SopDocument(title="旧 SOP", category="safety", language="zh", content="老内容", version="2.1", is_active=True, created_by="HR")
        self.db.add(legacy)
        self.db.commit()
        personnel.list_sop(self.u1, self.db)
        self.assertEqual(self.revisions(legacy.id), 1)
        self.assertEqual(self.revisions(sop.id), 0)

    def test_qa_lead_reviews_adjusts_and_publishes_then_it_is_an_ordinary_sop(self):
        sop = self.template("SOP-R03")
        body = json.loads(sop.content)
        body["steps"][1]["check"] += "；客户 X：充电器单独拍一张"
        self.save(sop, content=json.dumps(body, ensure_ascii=False), is_active=True)
        rev = sop_api.publish_sop(sop.id, sop_api.PublishIn(change_class="major", note="质量负责人审核后首次发布"), self.qa, self.db)
        self.assertEqual((rev["revision_no"], rev["change_class"], rev["sop_code"]), (1, "major", "SOP-R03"))
        self.assertEqual(self.revisions(sop.id), 1)
        self.assertIn("客户 X", self.db.get(SopRevision, rev["id"]).content)
        mine = {s["code"]: s for s in personnel.list_sop(self.u1, self.db)}
        self.assertIn("SOP-R03", mine)
        self.assertFalse(mine["SOP-R03"].get("unpublished", False))
        self.assertEqual(len(mine["SOP-R03"]["steps"]), 7)
        # bound now: dispatch checks the acknowledgement like for any SOP
        sop_api.add_binding(sop.id, sop_api.BindingIn(operation_type_id=self.op.id), self.qa, self.db)
        with self.assertRaises(HTTPException) as ctx:
            self.create_job([self.e1.id])
        self.assertEqual(ctx.exception.status_code, 422)
        personnel.ack_sop(sop.id, self.u1, self.db)
        self.create_job([self.e1.id])
        # the other templates are still unpublished
        self.assertEqual(self.db.scalar(select(func.count(func.distinct(SopRevision.sop_id)))), 1)

    def test_template_images_are_never_served_to_workers(self):
        import io
        from fastapi import UploadFile
        from starlette.datastructures import Headers
        sop = self.template("SOP-R04")
        self.save(sop, is_active=True)
        png = b"\x89PNG\r\n\x1a\n" + b"0" * 32
        media = asyncio.run(personnel.upload_sop_media(sop.id, step_key="r04-2", caption="示例", user=self.qa, db=self.db,
                                                       file=UploadFile(filename="a.png", file=io.BytesIO(png),
                                                                       headers=Headers({"content-type": "image/png"}))))
        with self.assertRaises(HTTPException):
            personnel.get_sop_media(sop.id, media["id"], self.u1, self.db)
        self.assertEqual(personnel.get_sop_media(sop.id, media["id"], self.qa, self.db).status_code, 200)

    # ── content ──
    def test_templates_are_valid_module_swap_only_with_the_battery_stop_rule(self):
        for t in rs.TEMPLATES:
            body = json.loads(rs.content_json(t))
            self.assertEqual(body["format"], "shenyisop-v1")
            self.assertTrue(1 <= len(body["steps"]) <= 100, t["code"])
            keys = [s["key"] for s in body["steps"]]
            self.assertEqual(len(keys), len(set(keys)), t["code"])
            for step in body["steps"]:
                self.assertTrue(step["title"].strip() and step["instruction"].strip(), (t["code"], step["key"]))
            self.assertIn(rs.BATTERY_STOP, body["intro"], t["code"])
            self.assertIn("元件级维修、焊接、电子故障诊断（R05b）不做", body["intro"], t["code"])
            self.assertIn("不扣钱", body["intro"])
            self.assertIn("派遣（AÜ）员工不做", body["intro"])
            for node in body["flowchart"]:
                self.assertIn(node["type"], {"start", "action", "decision", "end"})
            # what the SOP editor would refuse is refused here too: the template saves as it is
            doc = SopDocument(title=t["title"], content=rs.content_json(t))
            asyncio.run(personnel._sop_save(self.db, self.qa, doc, t["title"], t["category"], "zh", None, t["description"],
                                            rs.content_json(t), "1.0", False, None))
        r09 = json.loads(rs.content_json(next(t for t in rs.TEMPLATES if t["code"] == "SOP-R09")))
        text = r09["intro"] + json.dumps(r09["steps"], ensure_ascii=False)
        self.assertIn("不焊接", text)
        self.assertIn("没批准不开工", text)
        self.assertIn("CDW Projekt GmbH", r09["intro"])
        r06 = json.loads(rs.content_json(next(t for t in rs.TEMPLATES if t["code"] == "SOP-R06")))
        self.assertIn("Yuan Bo GmbH", r06["intro"])
        self.assertIn("「客户合同与工作包」里按客户改", r06["intro"])   # the split is a default, not hard-coded

    def test_the_wms_downlink_reads_steps_checks_and_evidence_as_lists(self):
        from backend.services import wms_downlink
        if not hasattr(wms_downlink, "sop_steps"):
            self.skipTest("downlink without SOP steps")
        steps, summary = wms_downlink.sop_steps(rs.content_json(rs.TEMPLATES[0]), None)
        self.assertEqual(len(steps), len(rs.TEMPLATES[0]["steps"]))
        self.assertTrue(summary.startswith("目的："))
        third = next(s for s in steps if s["key"] == "r01-3")
        self.assertGreaterEqual(len(third["checks"]), 2)
        fourth = next(s for s in steps if s["key"] == "r01-4")
        self.assertEqual(fourth["evidence"], ["外箱照（含面单）", "封口 / 胶带照"])

    # ── skill catalogue ──
    def test_component_level_repair_is_inactive_in_a_fresh_catalogue(self):
        q.seed_catalogue(self.db)
        self.db.commit()
        board = self.db.scalar(select(Skill).where(Skill.code == "REPAIR_BOARD"))
        self.assertIsNotNone(board)                    # kept, never deleted
        self.assertFalse(board.is_active)
        self.assertEqual(board.legal_note, "当前只做换模块维修；元件级维修、焊接、电子故障诊断（R05b）不做，要做须先取得 HWK/IHK 书面定性")
        self.assertTrue(self.db.scalar(select(Skill.is_active).where(Skill.code == "REPAIR_MODULE")))
        active = {s["code"] for s in skills.catalogue(False, self.qa, self.db)}
        everything = {s["code"] for s in skills.catalogue(True, self.qa, self.db)}
        self.assertNotIn("REPAIR_BOARD", active)
        self.assertIn("REPAIR_BOARD", everything)
        self.assertEqual(len(everything), len(q.STARTER_CATALOGUE))
        # an existing catalogue is not changed by the seed
        board.is_active = True
        self.db.commit()
        self.assertEqual(q.seed_catalogue(self.db), 0)
        self.assertTrue(self.db.get(Skill, board.id).is_active)

    # ── documents ──
    def test_defaults_doc_is_in_the_knowledge_catalogue(self):
        entry = next(d for d in knowledge.catalogue(None, self.qa)["docs"] if d["file"] == DOC.name)
        self.assertTrue(entry["available"])
        page = knowledge.document(entry["key"], self.qa)
        self.assertIn("建议最低价", page["html"])

    def test_defaults_doc_numbers_follow_the_cost_formula(self):
        text = DOC.read_text(encoding="utf-8")

        def up(x: Decimal) -> Decimal:
            return x.quantize(Decimal("0.01"), rounding=ROUND_CEILING)

        def de(x: Decimal) -> str:
            return f"{x:.2f}".replace(".", ",")

        rate, idle, overhead, margin = Decimal("0.23"), Decimal("0.15"), Decimal("4.00"), Decimal("0.25")
        loaded = {lv: up(w * (1 + rate) / (1 - idle) + overhead)
                  for lv, w in {"L1": Decimal("13.90"), "L2": Decimal("15.50"), "EFK": Decimal("19.50")}.items()}
        self.assertEqual((loaded["L1"], loaded["L2"], loaded["EFK"]), (Decimal("24.12"), Decimal("26.43"), Decimal("32.22")))
        for lv in loaded:
            self.assertIn(de(loaded[lv]), text)
        minutes = {"RET_RECEIPT": ("1.5", "L1"), "RET_INSPECT": ("3", "L1"), "RET_GRADE": ("2", "L2"), "REP_TEST": ("12", "L2"),
                   "REP_LABOR": ("15", "L2"), "REP_SAFETY": ("10", "EFK"), "DATA_WIPE": ("6", "L2"), "BATT": ("10", "L2")}
        for code, (m, lv) in minutes.items():
            unit_cost = up(Decimal(m) * loaded[lv] / 60)
            minimum = up(unit_cost / (1 - margin))
            rows = [line for line in text.splitlines() if line.startswith(f"| {code} |")]
            self.assertTrue(any(de(unit_cost) in r and de(minimum) in r for r in rows), (code, unit_cost, minimum))
        # the SOP chapter is the seeded templates, word for word
        for t in rs.TEMPLATES:
            self.assertIn(t["code"], text)
            for step in t["steps"]:
                self.assertIn(step["instruction"], text, (t["code"], step["key"]))
        self.assertNotRegex(text, re.compile(r"R05b[^|\n]*\|[^|\n]*可做"))
        plan = PLAN.read_text(encoding="utf-8")
        self.assertIn("2026-11 决定", plan)
        self.assertIn("逆向处理默认标准.md", plan)


if __name__ == "__main__":
    unittest.main()
