"""P0-3 / P0-6: jobs pushed by our WMS carry the work package code, the HR operation code and the SOP revision.

Acceptance (docs/WMS作业中枢与仓库方系统对接方案.md 七 P0): a return work order imported in the WMS shows up in HR as a job
with its work package and SOP revision id; dispatching someone without the qualification is refused with the reason.
HR links the package only when it is a package of the source's warehouse (else unlinked + note), freezes the SOP
revision once (the source's, checked against HR's revision, else the current bound one), and the dispatch gate then
applies to these jobs — including the frozen SOP when it is not one of the bound SOPs. The clock is the live-work
tests' frozen clock."""
import asyncio
import json
import unittest
from datetime import date

from fastapi import HTTPException
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.employee import Employee
from backend.models.operation import IngestSource, OperationType
from backend.models.personnel import SopDocument
from backend.models.qualification import Skill
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.models.work_job import WorkJob
from backend.routers import clock, personnel, skills, sop_revisions as sop_api, work_jobs as wj
from backend.routers.operations import _hash_key
from backend.seed.init_data import OPERATION_TYPES, seed_operation_types
from backend.services import qualification as q
from backend.tests.test_live_work import DEFAULT_LOCAL_TIME, FrozenClock

KEY = "wms-key-p03"
WMS_CODES = ("WMS_RECEIVE", "WMS_UNLOAD", "WMS_TRANSLOAD", "WMS_PICK", "WMS_RETURN", "WMS_VAS", "WMS_TASK",
             "VAS_KITTING", "VAS_DEKITTING", "VAS_PHOTO", "VAS_INSPECTION", "VAS_REPACK")


class IngestPackageSopTests(unittest.TestCase):
    def setUp(self):
        self.clock = FrozenClock(DEFAULT_LOCAL_TIME).start()
        self.addCleanup(self.clock.stop)
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        db = self.db = sessionmaker(bind=self.engine)()
        self.mgr = User(username="mgr", password_hash="x", display_name="Site Manager", role="admin")
        self.hr = User(username="hr1", password_hash="x", display_name="HR One", role="hr")
        self.u1 = User(username="w1", password_hash="x", display_name="Ann", role="worker")
        db.add_all([self.mgr, self.hr, self.u1, Warehouse(code="W1", name="Essen"), Warehouse(code="W2", name="Köln")])
        db.flush()
        self.e1 = Employee(emp_no="E1", name="Ann", status="active", source_type="own", primary_warehouse="W1", user_id=self.u1.id)
        db.add(self.e1)
        db.add(IngestSource(name="Segen WMS", system="wms", key_prefix="k", key_hash=_hash_key(KEY), default_warehouse="W1",
                            enabled=True, scopes="ops:write"))
        db.commit()
        self.assertEqual(seed_operation_types(db), len(OPERATION_TYPES))
        db.commit()
        q.seed_catalogue(db)
        db.commit()
        self.ret = db.scalar(select(OperationType).where(OperationType.code == "WMS_RETURN"))
        self.grade = db.scalar(select(OperationType).where(OperationType.code == "RET_GRADE"))
        self.skill = db.scalar(select(Skill).where(Skill.code == "FUNC_TEST"))
        self.qr = clock.create_qr_code(clock.QrCodeIn(warehouse_code="W1", label="门口"), self.mgr, db)["token"]

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    # ── helpers ──
    def push(self, *rows):
        return wj.ingest_jobs({"jobs": list(rows)}, KEY, self.db)

    def job(self, ref) -> WorkJob:
        self.db.expire_all()
        return self.db.scalar(select(WorkJob).where(WorkJob.external_ref == ref))

    def row(self, ref, **extra):
        return {"external_ref": ref, "op_code": "WMS_RETURN", "title": "退货收货 / 鉴定（LX 工单）", "planned_qty": 3, "unit": "件", **extra}

    def package(self, no, warehouse="W1", status="active", model="werkvertrag", employees=(), frm=date(2026, 1, 1), until=None):
        from backend.models.domain import CustomerContract, WorkAssignment, WorkPackage
        from backend.models.finance import Customer
        customer = Customer(name=f"Kunde {no}")
        self.db.add(customer)
        self.db.flush()
        contract = CustomerContract(contract_no=f"C-{no}", customer_id=customer.id, title=no, delivery_model=model,
                                    effective_from=date(2026, 1, 1))
        self.db.add(contract)
        self.db.flush()
        pkg = WorkPackage(package_no=no, customer_contract_id=contract.id, customer_id=customer.id, warehouse_code=warehouse,
                          name=no, delivery_model=model, effective_from=frm, effective_until=until, status=status)
        self.db.add(pkg)
        self.db.flush()
        for e in employees:
            self.db.add(WorkAssignment(employee_id=e.id, work_package_id=pkg.id, warehouse_code=warehouse, effective_from=date(2026, 1, 1)))
        self.db.commit()
        return pkg

    def new_sop(self, title="退货鉴定 SOP", text="1. 拍照 2. 分级", code="SOP-RET-01"):
        out = asyncio.run(personnel.create_sop(title=title, category="process", language="zh", warehouse_code=None, description=None,
                                               content=text, version="1.0", required=True, file=None, code=code,
                                               user=self.hr, db=self.db))
        return self.db.get(SopDocument, out["id"]), out["revision"]

    def blocked(self, fn, *args):
        with self.assertRaises(HTTPException) as ctx:
            fn(*args)
        self.assertEqual(ctx.exception.status_code, 422)
        return ctx.exception.detail

    # ── tests ──
    def test_wms_operation_codes_are_seeded_once_by_exact_code_only(self):
        codes = {c for (c,) in self.db.execute(select(OperationType.code))}
        self.assertTrue(set(WMS_CODES) <= codes)
        self.assertEqual(seed_operation_types(self.db), 0)   # idempotent
        self.assertEqual(self.db.scalar(select(func.count(OperationType.id)).where(OperationType.code == "WMS_TASK")), 1)
        # no keywords and no rates: they must never capture other systems' file imports, and pay nothing until set
        for t in self.db.scalars(select(OperationType).where(OperationType.code.in_(WMS_CODES))).all():
            self.assertEqual((t.keywords, t.piece_rate, t.client_rate, t.warehouse_code), (None, 0.0, 0.0, None), t.code)
        # an HR edit is never overwritten by the next seed run
        self.ret.name = "退货鉴定（自定义）"
        self.db.commit()
        seed_operation_types(self.db)
        self.assertEqual(self.db.get(OperationType, self.ret.id).name, "退货鉴定（自定义）")

    def test_package_by_code_operation_code_and_sop_are_taken_over(self):
        pkg = self.package("WP-RET-1", employees=[self.e1])
        sop, rev = self.new_sop()
        sent = {"id": rev["id"], "code": "SOP-RET-01", "no": 1, "sha256": rev["content_sha256"]}
        out = self.push(self.row("wms:W1:ext:LX:R-100", work_package_code="WP-RET-1", operation_code="ret_grade",
                                 delivery_model="werkvertrag", sop_revision=sent))
        self.assertEqual(out, {"created": 1, "updated": 0, "closed": 0})   # nothing to report
        job = self.job("wms:W1:ext:LX:R-100")
        self.assertEqual((job.work_package_id, job.package_auto, job.client), (pkg.id, False, "Kunde WP-RET-1"))
        self.assertEqual((job.operation_type_id, job.op_label), (self.grade.id, "退货分级"))  # operation_code wins over op_code
        self.assertEqual(job.sop_revision_id, rev["id"])
        ref = json.loads(job.sop_ref)
        self.assertEqual((ref["code"], ref["no"], ref["sha256"], ref["source"], ref["matched"]),
                         ("SOP-RET-01", 1, rev["content_sha256"], "wms", True))
        self.assertIsNone(job.ingest_note)
        view = wj.list_jobs("W1", "active", 1, self.mgr, self.db)[0]
        self.assertEqual((view["sop_revision_id"], view["sop_revision"]["code"], view["package_no"]), (rev["id"], "SOP-RET-01", "WP-RET-1 · WP-RET-1"))
        # the WMS's codes in the shape its work orders store them ({id, sop_code, version, hash}) match as well
        self.push(self.row("wms:W1:ext:LX:R-101", work_package_code="WP-RET-1",
                           sop_revision={"id": rev["id"], "sop_code": "SOP-RET-01", "version": 1, "hash": rev["content_sha256"]}))
        self.assertEqual(self.job("wms:W1:ext:LX:R-101").sop_revision_id, rev["id"])

    def test_unknown_or_foreign_package_stays_unlinked_with_a_note(self):
        self.package("WP-KOELN", warehouse="W2")
        self.package("WP-DONE", status="completed")
        self.package("WP-PAUSED", status="paused")
        out = self.push(self.row("wms:W1:ext:LX:A", work_package_code="WP-NOPE"),
                        self.row("wms:W1:ext:LX:B", work_package_code="WP-KOELN"),
                        self.row("wms:W1:ext:LX:C", work_package_code="WP-DONE"),
                        self.row("wms:W1:ext:LX:D", work_package_code="WP-PAUSED"))
        self.assertEqual(out["created"], 4)
        notes = {n["external_ref"]: "；".join(n["notes"]) for n in out["notes"]}
        self.assertIn("在 HR 里没有", notes["wms:W1:ext:LX:A"])
        self.assertIn("属于仓库 W2", notes["wms:W1:ext:LX:B"])
        self.assertIn("completed", notes["wms:W1:ext:LX:C"])
        self.assertNotIn("wms:W1:ext:LX:D", notes)          # a paused package is linked
        for ref in "ABC":
            job = self.job(f"wms:W1:ext:LX:{ref}")
            self.assertEqual((job.work_package_id, job.package_auto), (None, False))
            self.assertEqual(job.ingest_note, notes[f"wms:W1:ext:LX:{ref}"])
        self.assertIsNotNone(self.job("wms:W1:ext:LX:D").work_package_id)
        views = {j["external_ref"]: j for j in wj.list_jobs("W1", "active", 1, self.mgr, self.db)}
        self.assertIn("在 HR 里没有", views["wms:W1:ext:LX:A"]["ingest_note"])   # shown in 现场派工

    def test_unknown_operation_code_falls_back_with_a_note_and_model_mismatch_is_reported(self):
        self.package("WP-AUEG", model="aueg")
        out = self.push(self.row("wms:W1:ext:LX:X", operation_code="NOPE_99", work_package_code="WP-AUEG", delivery_model="werkvertrag"))
        job = self.job("wms:W1:ext:LX:X")
        self.assertEqual(job.operation_type_id, self.ret.id)        # op_code still links the WMS job type
        text = "；".join(out["notes"][0]["notes"])
        self.assertIn("作业代码 NOPE_99 在 HR 里没有", text)
        self.assertIn("先按 WMS_RETURN 记", text)
        self.assertIn("以 HR 为准", text)                          # the mapping says Werkvertrag, the package is AÜG

    def test_sop_mismatch_keeps_only_the_reference_and_is_never_replaced(self):
        sop, rev = self.new_sop()
        out = self.push(self.row("wms:W1:ext:LX:S1", sop_revision={"id": rev["id"], "code": "SOP-RET-01", "no": 1, "sha256": "0" * 64}),
                        self.row("wms:W1:ext:LX:S2", sop_revision={"id": 999, "code": "SOP-X", "no": 4}))
        s1, s2 = self.job("wms:W1:ext:LX:S1"), self.job("wms:W1:ext:LX:S2")
        self.assertIsNone(s1.sop_revision_id)
        self.assertEqual((json.loads(s1.sop_ref)["matched"], json.loads(s1.sop_ref)["sha256"]), (False, "0" * 64))
        self.assertIn("不一致", s1.ingest_note)
        self.assertIn("找不到", s2.ingest_note)
        self.assertEqual(len(out["notes"]), 2)
        # frozen once: a later push with the right reference does not replace what was frozen
        self.push(self.row("wms:W1:ext:LX:S1", sop_revision={"id": rev["id"], "sha256": rev["content_sha256"]}))
        self.assertIsNone(self.job("wms:W1:ext:LX:S1").sop_revision_id)

    def test_without_a_reference_hr_freezes_the_bound_revision_and_keeps_it_after_a_new_one(self):
        sop, rev = self.new_sop()
        sop_api.add_binding(sop.id, sop_api.BindingIn(operation_type_id=self.ret.id), self.hr, self.db)
        self.push(self.row("wms:W1:return:r1"))
        job = self.job("wms:W1:return:r1")
        self.assertEqual((job.sop_revision_id, json.loads(job.sop_ref)["source"]), (rev["id"], "hr"))
        # a new major revision later: the job keeps the revision frozen at ingest
        asyncio.run(personnel.update_sop(sop.id, title=sop.title, category=sop.category, language=sop.language, warehouse_code=None,
                                         description=None, content="1. 拍照 2. 分级 3. 贴标", version="2", required=True,
                                         is_active=True, file=None, code=None, user=self.hr, db=self.db))
        rev2 = sop_api.publish_sop(sop.id, sop_api.PublishIn(change_class="major", note="加贴标"), self.hr, self.db)
        self.push(self.row("wms:W1:return:r1", done_qty=1))
        self.assertEqual(self.job("wms:W1:return:r1").sop_revision_id, rev["id"])
        self.push(self.row("wms:W1:return:r2"))
        self.assertEqual(self.job("wms:W1:return:r2").sop_revision_id, rev2["id"])
        # a job created in HR freezes it too
        manual = wj.create_job(wj.JobIn(warehouse_code="W1", operation_type_id=self.ret.id, title="手工退货鉴定"), self.mgr, self.db)
        self.assertEqual((manual["sop_revision_id"], manual["sop_revision"]["no"]), (rev2["id"], 2))

    def test_dispatch_gate_applies_to_pushed_jobs(self):
        pkg = self.package("WP-RET-2", employees=[self.e1])
        skills.create_requirement(skills.RequirementIn(skill_id=self.skill.id, min_level=2, operation_type_id=self.grade.id), self.hr, self.db)
        self.push(self.row("wms:W1:ext:LX:G1", work_package_code="WP-RET-2", operation_code="RET_GRADE"))
        job = self.job("wms:W1:ext:LX:G1")
        detail = self.blocked(wj.assign, job.id, wj.AssignIn(employee_ids=[self.e1.id]), self.mgr, self.db)
        self.assertEqual(detail["problems"][0]["kind"], "missing_skill")
        self.assertIn("Ann（E1）", detail["message"])
        clock.qr_punch(clock.QrPunchIn(token=self.qr), self.u1, self.db)
        self.blocked(wj.start, job.id, self.u1, self.db)              # self-pick is checked too
        skills.assess(skills.AssessIn(employee_id=self.e1.id, skill_id=self.skill.id, level=2, assessed_by="Meister M"), self.hr, self.db)
        wj.assign(job.id, wj.AssignIn(employee_ids=[self.e1.id]), self.mgr, self.db)
        self.assertEqual(wj.start(job.id, self.u1, self.db)["status"], "in_progress")
        self.assertEqual(pkg.id, self.job("wms:W1:ext:LX:G1").work_package_id)

    def test_frozen_sop_that_is_not_bound_must_be_acknowledged(self):
        """The WMS mapping froze a SOP that HR has not bound to this package / operation type: the gate still asks for it."""
        sop, rev = self.new_sop(code="SOP-CUST-7")
        self.push(self.row("wms:W1:ext:LX:F1", sop_revision={"id": rev["id"], "sha256": rev["content_sha256"]}))
        job = self.job("wms:W1:ext:LX:F1")
        self.assertEqual(job.sop_revision_id, rev["id"])
        detail = self.blocked(wj.assign, job.id, wj.AssignIn(employee_ids=[self.e1.id]), self.mgr, self.db)
        self.assertEqual([(p["kind"], p["sop_code"]) for p in detail["problems"]], [("sop_not_acknowledged", "SOP-CUST-7")])
        self.assertIn("冻结的 SOP", detail["message"])
        personnel.ack_sop(sop.id, self.u1, self.db)
        wj.assign(job.id, wj.AssignIn(employee_ids=[self.e1.id]), self.mgr, self.db)
        # once bound, the qualification gate covers it (no double problem)
        sop_api.add_binding(sop.id, sop_api.BindingIn(operation_type_id=self.ret.id), self.hr, self.db)
        clock.qr_punch(clock.QrPunchIn(token=self.qr), self.u1, self.db)
        self.assertEqual(wj.start(job.id, self.u1, self.db)["status"], "in_progress")

    def test_required_skills_unknown_to_hr_are_reported_not_enforced(self):
        skills.create_requirement(skills.RequirementIn(skill_id=self.skill.id, min_level=1, operation_type_id=self.ret.id), self.hr, self.db)
        out = self.push(self.row("wms:W1:ext:LX:K1", required_skills=[{"code": "FUNC_TEST", "min_level": 1}]),
                        self.row("wms:W1:ext:LX:K2", required_skills=[{"code": "func_test", "min_level": 3}, {"code": "NO_SUCH"}]))
        notes = {n["external_ref"]: "；".join(n["notes"]) for n in out.get("notes", [])}
        self.assertNotIn("wms:W1:ext:LX:K1", notes)                   # same as HR's requirement
        self.assertIn("NO_SUCH", notes["wms:W1:ext:LX:K2"])
        self.assertIn("FUNC_TEST L3", notes["wms:W1:ext:LX:K2"])

    def test_a_bad_row_is_reported_and_the_rest_still_arrives(self):
        out = self.push({"external_ref": "wms:W1:task:t1", "title": ""},           # empty title
                        {"external_ref": "wms:W1:task:t2", "op_code": "WMS_TASK", "title": "仓内作业 · 退货入库", "status": "open"},
                        {"external_ref": "x" * 130, "title": "too long"})
        self.assertEqual(out["created"], 1)
        self.assertEqual([e["index"] for e in out["errors"]], [0, 2])
        self.assertEqual(self.job("wms:W1:task:t2").op_label, "仓内作业指令（WMS 任务）")

    def test_existing_link_and_frozen_revision_never_move(self):
        a = self.package("WP-A", employees=[self.e1])
        self.package("WP-B")
        self.push(self.row("wms:W1:ext:LX:M", work_package_code="WP-A"))
        self.push(self.row("wms:W1:ext:LX:M", work_package_code="WP-B"))
        self.assertEqual(self.job("wms:W1:ext:LX:M").work_package_id, a.id)

    # ── fail closed when the package cannot be linked (review findings) ──
    def leased_worker(self):
        u2 = User(username="w2", password_hash="x", display_name="Ben", role="worker")
        self.db.add(u2)
        self.db.flush()
        e2 = Employee(emp_no="E2", name="Ben", status="active", source_type="own", primary_warehouse="W1", user_id=u2.id)
        self.db.add(e2)
        self.db.commit()
        return u2, e2

    def refused(self, status, fn, *args):
        with self.assertRaises(HTTPException) as ctx:
            fn(*args)
        self.assertEqual(ctx.exception.status_code, status, ctx.exception.detail)
        return ctx.exception.detail

    def test_a_package_hr_cannot_link_makes_the_job_dispatcher_only(self):
        """A job the WMS sends as Werkvertrag / Dienstvertrag package work that HR cannot link (here a typo in the code) used
        to arrive unlinked and self-pick: without a package there is no placement check, so a leased (AÜG) worker clocked in
        at the site could start it. Now it only goes out through the site manager until 更正 links the package."""
        wv = self.package("WP-WV", employees=[self.e1])
        u2, e2 = self.leased_worker()
        self.package("WP-AU", model="aueg", employees=[e2])
        out = self.push(self.row("wms:W1:ext:LX:T1", work_package_code="WP-WV-TYPO", delivery_model="werkvertrag"),
                        self.row("wms:W1:ext:LX:T2", delivery_model="dienstvertrag"),   # a contract model but no package code
                        self.row("wms:W1:task:T3"))                                      # site work without codes: unchanged
        t1, t2, t3 = self.job("wms:W1:ext:LX:T1"), self.job("wms:W1:ext:LX:T2"), self.job("wms:W1:task:T3")
        self.assertEqual((t1.work_package_id, t1.self_pick), (None, False))
        self.assertEqual((t2.work_package_id, t2.self_pick), (None, False))
        self.assertEqual((t3.work_package_id, t3.self_pick), (None, True))
        self.assertIn("只能由驻仓经理分配", t1.ingest_note)
        self.assertIn("WP-WV-TYPO", t1.ingest_note)
        self.assertIn("只能由驻仓经理分配", "；".join(next(n["notes"] for n in out["notes"] if n["external_ref"] == t2.external_ref)))
        clock.qr_punch(clock.QrPunchIn(token=self.qr), u2, self.db)
        self.assertNotIn(t1.id, {j["id"] for j in wj.my_jobs(u2, self.db)["jobs"]})
        self.refused(409, wj.start, t1.id, u2, self.db)    # held until 更正 (test_a_held_job_is_not_dispatched_or_started)
        self.refused(409, wj.start, t2.id, u2, self.db)
        # later pushes never make it self-pick again while it is still unlinked (with the codes, or without them)
        self.push(self.row("wms:W1:ext:LX:T1", work_package_code="WP-WV-TYPO", delivery_model="werkvertrag", done_qty=1))
        self.assertFalse(self.job("wms:W1:ext:LX:T1").self_pick)
        self.push(self.row("wms:W1:ext:LX:T1", done_qty=2))
        self.assertFalse(self.job("wms:W1:ext:LX:T1").self_pick)
        # 更正 links the package: self-pick again, for the people placed on it only; the package warning is gone
        wj.correct_job(t1.id, wj.CorrectIn(reason="WMS 工单映射写错，挂 WP-WV", work_package_id=wv.id), self.mgr, self.db)
        t1 = self.job("wms:W1:ext:LX:T1")
        self.assertEqual((t1.work_package_id, t1.self_pick), (wv.id, True))
        self.assertNotIn("WP-WV-TYPO", t1.ingest_note or "")
        self.refused(403, wj.start, t1.id, u2, self.db)
        clock.qr_punch(clock.QrPunchIn(token=self.qr), self.u1, self.db)
        self.assertEqual(wj.start(t1.id, self.u1, self.db)["status"], "in_progress")
        self.push(self.row("wms:W1:ext:LX:T1", work_package_code="WP-WV-TYPO", delivery_model="werkvertrag", done_qty=3))
        t1 = self.job("wms:W1:ext:LX:T1")
        self.assertEqual((t1.work_package_id, t1.self_pick, t1.ingest_note), (wv.id, True, None))

    def test_correct_gives_back_the_sources_own_self_pick(self):
        """更正 made every held-back job self-pick, also one the source sent as dispatcher-only (self_pick false); the held
        state lived in a sentence of ingest_note. Now held_self_pick keeps the source's value and the state."""
        wv = self.package("WP-WV", employees=[self.e1])
        self.push(self.row("wms:W1:ext:LX:H1", work_package_code="WP-WV-TYPO", delivery_model="werkvertrag", self_pick=False),
                  self.row("wms:W1:ext:LX:H2", work_package_code="WP-WV-TYPO", delivery_model="werkvertrag"))
        h1, h2 = self.job("wms:W1:ext:LX:H1"), self.job("wms:W1:ext:LX:H2")
        self.assertEqual((h1.self_pick, h1.held_self_pick, h2.self_pick, h2.held_self_pick), (False, False, False, True))
        # the state is the column, not the note: a job whose note is gone stays held on a push without the codes
        h2.ingest_note = None
        self.db.commit()
        self.push(self.row("wms:W1:ext:LX:H2", done_qty=1))
        h2 = self.job("wms:W1:ext:LX:H2")
        self.assertEqual((h2.work_package_id, h2.self_pick, h2.held_self_pick), (None, False, True))
        for job, sent in ((h1, False), (h2, True)):
            out = wj.correct_job(job.id, wj.CorrectIn(reason="WMS 工单映射写错，挂 WP-WV", work_package_id=wv.id), self.mgr, self.db)
            job = self.job(job.external_ref)
            self.assertEqual((job.work_package_id, job.self_pick, job.held_self_pick), (wv.id, sent, None))
            self.assertEqual(any("员工自己接单" in c for c in out["changes"]), sent)
        # linked: the next push takes the source's self_pick as it is
        self.push(self.row("wms:W1:ext:LX:H1", work_package_code="WP-WV-TYPO", delivery_model="werkvertrag", self_pick=True))
        self.assertEqual((self.job("wms:W1:ext:LX:H1").self_pick, self.job("wms:W1:ext:LX:H1").held_self_pick), (True, None))

    def test_a_held_job_is_not_dispatched_or_started_until_correct_links_the_package(self):
        """A held job (package work whose package HR could not link) only lost self-pick: assign, the crew and start made no
        placement check (no package), so the site manager could put a leased (AÜG) or unplaced worker on Werkvertrag /
        Dienstvertrag work and it was done before 更正 linked the package. Now all of them are refused (409) until 更正 links
        it — also the next start of someone put on it before (they stay on it and can still stop). Jobs that were never
        package work (no package code; an AÜG model or none) run exactly as before."""
        from backend.models.work_job import WorkJobMember, WorkSession
        from backend.services.work_job_ingest import HELD_REFUSAL
        wv = self.package("WP-WV", employees=[self.e1])
        u2, e2 = self.leased_worker()
        self.package("WP-AU", model="aueg", employees=[e2])
        refs = ("wms:W1:ext:LX:P1", "wms:W1:ext:LX:P2", "wms:W1:ext:LX:P3", "wms:W1:task:P4")
        self.push(self.row(refs[0], work_package_code="WP-WV-TYPO", delivery_model="werkvertrag"),
                  self.row(refs[1], delivery_model="dienstvertrag"),
                  self.row(refs[2], delivery_model="aueg"),          # never package work
                  self.row(refs[3]))                                 # never package work
        p1, p2, p3, p4 = (self.job(r) for r in refs)
        self.assertEqual([j.held_self_pick for j in (p1, p2, p3, p4)], [True, True, None, None])
        clock.qr_punch(clock.QrPunchIn(token=self.qr), u2, self.db)
        clock.qr_punch(clock.QrPunchIn(token=self.qr), self.u1, self.db)
        for job in (p1, p2):
            for ids in ([e2.id], [self.e1.id]):
                self.assertEqual(self.refused(409, wj.assign, job.id, wj.AssignIn(employee_ids=ids), self.mgr, self.db), HELD_REFUSAL)
                self.assertEqual(self.refused(409, wj.crew, job.id, wj.CrewIn(action="start", employee_ids=ids), self.mgr, self.db),
                                 HELD_REFUSAL)
            self.assertEqual(self.refused(409, wj.crew, job.id, wj.CrewIn(action="record", employee_ids=[e2.id], start_at="12:00",
                                                                           end_at="13:00"), self.mgr, self.db), HELD_REFUSAL)
            self.assertEqual(self.refused(409, wj.start, job.id, u2, self.db), HELD_REFUSAL)
            self.assertEqual(self.refused(409, wj.start, job.id, self.u1, self.db), HELD_REFUSAL)
        self.db.rollback()
        self.assertEqual((self.db.scalar(select(func.count(WorkJobMember.id))), self.db.scalar(select(func.count(WorkSession.id)))), (0, 0))
        # put on it (and working) before: stays on it and can stop, but the next start is refused the same way
        self.db.add_all([WorkJobMember(job_id=p1.id, employee_id=e2.id, assigned_by="Site Manager"),
                         WorkSession(job_id=p1.id, employee_id=e2.id, started_at=self.clock.utc)])
        self.db.commit()
        self.assertIn(p1.id, {j["id"] for j in wj.my_jobs(u2, self.db)["jobs"]})
        wj.pause(p1.id, wj.PauseIn(reason="wait_goods", qty=1), u2, self.db)
        self.assertEqual(self.refused(409, wj.start, p1.id, u2, self.db), HELD_REFUSAL)
        self.db.rollback()
        self.assertEqual(self.db.scalar(select(func.count(WorkJobMember.id)).where(WorkJobMember.job_id == p1.id)), 1)
        # never package work: as before (the site manager assigns anyone at the site, the crew and the worker start) —
        # except, since 0.14, a person with an AÜG placement that day (e2 on WP-AU): no job without a package (403)
        self.assertIn("派遣驻场", self.refused(403, wj.assign, p3.id, wj.AssignIn(employee_ids=[e2.id]), self.mgr, self.db))
        self.db.rollback()
        wj.assign(p3.id, wj.AssignIn(employee_ids=[self.e1.id]), self.mgr, self.db)
        self.assertEqual(wj.start(p3.id, self.u1, self.db)["status"], "in_progress")
        self.assertEqual(wj.crew(p4.id, wj.CrewIn(action="start", employee_ids=[self.e1.id]), self.mgr, self.db)["done"],
                         [{"employee_id": self.e1.id, "name": "Ann"}])
        # 更正 links the package: dispatched like any package job (placement checked)
        wj.correct_job(p2.id, wj.CorrectIn(reason="WMS 工单映射没有工作包，挂 WP-WV", work_package_id=wv.id), self.mgr, self.db)
        self.assertIsNone(self.job(refs[1]).ingest_note)                 # the dispatcher-only note is gone as a whole
        self.assertIn("没有派驻", self.refused(400, wj.assign, p2.id, wj.AssignIn(employee_ids=[e2.id]), self.mgr, self.db))
        self.db.rollback()
        wj.assign(p2.id, wj.AssignIn(employee_ids=[self.e1.id]), self.mgr, self.db)
        self.assertEqual(wj.start(p2.id, self.u1, self.db)["status"], "in_progress")

    def test_jobs_held_back_before_the_column_existed_are_backfilled(self):
        """A database from before held_self_pick: the jobs marked only by the dispatcher-only sentence in ingest_note are
        held (SQLite migration adds the column and backfills; PostgreSQL does the same in its migration path)."""
        import inspect as pyinspect
        import re
        from unittest import mock
        from sqlalchemy import text
        from sqlalchemy.schema import CreateTable
        from backend import database
        from backend.services.work_job_ingest import DISPATCH_ONLY_NOTE
        old = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        ddl = re.sub(r"\s*held_self_pick BOOLEAN,", "", str(CreateTable(WorkJob.__table__).compile(old)))
        self.assertNotIn("held_self_pick", ddl)
        with old.begin() as conn:
            conn.execute(text(ddl))
            for i, (self_pick, status, package, note) in enumerate(((0, "open", None, DISPATCH_ONLY_NOTE + "；工作包 X 在 HR 里没有"),
                                                                     (0, "paused", None, DISPATCH_ONLY_NOTE),
                                                                     (0, "done", None, DISPATCH_ONLY_NOTE),
                                                                     (1, "open", None, None),
                                                                     (0, "open", None, "SOP 修订 X 找不到"),
                                                                     (0, "open", 7, DISPATCH_ONLY_NOTE)), start=1):
                conn.execute(text("INSERT INTO work_jobs (id, job_no, warehouse_code, op_label, title, source, done_qty, unit, "
                                  "self_pick, status, work_package_id, ingest_note, created_at) VALUES (:i, :no, 'W1', '', 't', 'wms', 0, '', "
                                  ":sp, :st, :pk, :note, '2026-05-11 08:00:00')"), {"i": i, "no": f"J{i}", "sp": self_pick, "st": status, "pk": package,
                                                             "note": note})
        with mock.patch.object(database, "engine", old), mock.patch.object(database, "_is_sqlite", True):
            database._migrate_schema()
        with old.connect() as conn:
            held = dict(conn.execute(text("SELECT id, held_self_pick FROM work_jobs")).all())
        self.assertEqual(held, {1: 1, 2: 1, 3: None, 4: None, 5: None, 6: None})
        source = pyinspect.getsource(database._migrate_schema)
        self.assertIn('_add_column_if_missing(conn, "work_jobs", "held_self_pick", "BOOLEAN")', source)
        self.assertIn("_backfill_held_self_pick(conn)", source.split('"held_self_pick", "BOOLEAN")')[-1])
        old.dispose()

    def test_a_job_released_the_day_before_its_package_starts(self):
        """The WMS releases a job the day before its new package starts: it was not linked (dispatcher-only) and the next
        day 更正 refused the link — the day of an unstarted job was its creation day. Now 更正 judges an open job nobody
        has started for today, and a job due on / after the package's first day is linked at the push already. The
        placement check stays: nobody is assigned before their placement on the package starts."""
        from backend.models.domain import WorkAssignment
        new = self.package("WP-NEW", frm=date(2026, 5, 13))
        self.db.add(WorkAssignment(employee_id=self.e1.id, work_package_id=new.id, warehouse_code="W1", effective_from=date(2026, 5, 13)))
        old = self.package("WP-ENDS", until=date(2026, 5, 12))
        self.db.commit()
        self.push(self.row("wms:W1:ext:LX:D1", work_package_code="WP-NEW"),
                  self.row("wms:W1:ext:LX:D2", work_package_code="WP-NEW", due_at="2026-05-13T10:00:00"),
                  self.row("wms:W1:ext:LX:D3", work_package_code="WP-ENDS", due_at="2026-05-20T10:00:00"))
        d1, d2, d3 = (self.job(f"wms:W1:ext:LX:{r}") for r in ("D1", "D2", "D3"))
        d1.created_at = self.clock.utc                 # created on the push day (the model's clock is not the frozen one)
        self.db.commit()
        self.assertEqual((d1.work_package_id, d1.self_pick, d1.held_self_pick), (None, False, True))
        self.assertEqual((d2.work_package_id, d2.self_pick, d2.held_self_pick, d2.ingest_note), (new.id, True, None, None))
        self.assertEqual(d3.work_package_id, old.id)  # valid on the push day: linked as before
        detail = self.refused(400, wj.correct_job, d1.id, wj.CorrectIn(reason="挂新工作包", work_package_id=new.id), self.mgr, self.db)
        self.assertEqual(detail, "工作包 WP-NEW 今天（12.05.2026）还不生效（任务还没人开始，按今天判断）")
        self.db.rollback()
        self.assertIn("没有派驻", self.refused(400, wj.assign, d2.id, wj.AssignIn(employee_ids=[self.e1.id]), self.mgr, self.db))
        self.db.rollback()
        # the package's first day: 更正 links the unstarted job; the people are placed now
        self.clock.set("09:00", date(2026, 5, 13))
        self.push(self.row("wms:W1:ext:LX:D1", work_package_code="WP-NEW"))
        self.assertIn("「现场派工 › 更正」", self.job("wms:W1:ext:LX:D1").ingest_note)
        self.assertEqual(self.refused(400, wj.correct_job, d1.id, wj.CorrectIn(reason="挂旧工作包", work_package_id=old.id), self.mgr, self.db),
                         "工作包 WP-ENDS 今天（13.05.2026）已经不生效（任务还没人开始，按今天判断）")
        self.db.rollback()
        wj.correct_job(d1.id, wj.CorrectIn(reason="工作包今天开始生效", work_package_id=new.id), self.mgr, self.db)
        d1 = self.job("wms:W1:ext:LX:D1")
        self.assertEqual((d1.work_package_id, d1.self_pick, d1.held_self_pick), (new.id, True, None))
        for job in (d1, d2):
            wj.assign(job.id, wj.AssignIn(employee_ids=[self.e1.id]), self.mgr, self.db)

    def test_a_package_outside_its_validity_is_not_linked(self):
        """package_by_code took the status only: an active package whose validity ended (or has not begun) was linked."""
        self.package("WP-OLD", until=date(2026, 3, 31))
        self.package("WP-NEXT", frm=date(2027, 1, 1))
        ok = self.package("WP-NOW", frm=date(2026, 5, 12), until=date(2026, 5, 12))    # the frozen day itself counts
        out = self.push(self.row("wms:W1:ext:LX:V1", work_package_code="WP-OLD"),
                        self.row("wms:W1:ext:LX:V2", work_package_code="WP-NEXT"),
                        self.row("wms:W1:ext:LX:V3", work_package_code="WP-NOW"))
        notes = {n["external_ref"]: "；".join(n["notes"]) for n in out["notes"]}
        for ref, no in (("V1", "WP-OLD"), ("V2", "WP-NEXT")):
            job = self.job(f"wms:W1:ext:LX:{ref}")
            self.assertEqual((job.work_package_id, job.self_pick), (None, False))
            self.assertIn(f"工作包 {no} 在 2026-05-12 不在有效期内", notes[f"wms:W1:ext:LX:{ref}"])
        self.assertEqual(self.job("wms:W1:ext:LX:V3").work_package_id, ok.id)
        self.assertNotIn("wms:W1:ext:LX:V3", notes)

    def test_ingest_note_follows_what_is_still_to_report(self):
        """ingest_note was only ever overwritten: the warning about a package HR does not have stayed after 更正 linked
        the package by hand, and a push with nothing to report left the old note. Now every push writes what is still
        open (a reference HR could not match stays reported) and None when nothing is; 更正 drops the package warnings."""
        pkg = self.package("WP-N", employees=[self.e1])
        self.push(self.row("wms:W1:ext:LX:N1", work_package_code="WP-N-TYPO", sop_revision={"id": 999, "code": "SOP-X", "no": 4}))
        note = self.job("wms:W1:ext:LX:N1").ingest_note
        self.assertIn("WP-N-TYPO", note)
        self.assertIn("SOP-X", note)
        out = self.push(self.row("wms:W1:ext:LX:N1", work_package_code="WP-N-TYPO", sop_revision={"id": 999, "code": "SOP-X", "no": 4},
                                 done_qty=1))
        note = self.job("wms:W1:ext:LX:N1").ingest_note
        self.assertIn("WP-N-TYPO", note)                       # nothing fixed yet: still reported
        self.assertIn("SOP-X", note)
        self.assertEqual("；".join(out["notes"][0]["notes"]), note)
        job = self.job("wms:W1:ext:LX:N1")
        wj.correct_job(job.id, wj.CorrectIn(reason="挂工作包", work_package_id=pkg.id), self.mgr, self.db)
        note = self.job("wms:W1:ext:LX:N1").ingest_note
        self.assertNotIn("WP-N-TYPO", note)                    # the package is linked now
        self.assertIn("SOP-X", note)                           # the frozen reference is still not HR's revision
        self.push(self.row("wms:W1:ext:LX:N1", work_package_code="WP-N-TYPO", sop_revision={"id": 999, "code": "SOP-X", "no": 4},
                           done_qty=2))
        note = self.job("wms:W1:ext:LX:N1").ingest_note
        self.assertNotIn("WP-N-TYPO", note)
        self.assertIn("SOP-X", note)
        # an operation code fixed in the WMS: the note goes away with the next push
        self.push(self.row("wms:W1:ext:LX:N2", operation_code="NOPE_99"))
        self.assertIn("NOPE_99", self.job("wms:W1:ext:LX:N2").ingest_note)
        out = self.push(self.row("wms:W1:ext:LX:N2", operation_code="RET_GRADE"))
        self.assertIsNone(self.job("wms:W1:ext:LX:N2").ingest_note)
        self.assertEqual(out, {"created": 0, "updated": 1, "closed": 0})

    def test_acceptance_return_file_in_the_wms_becomes_an_hr_job_with_package_and_sop(self):
        """七 P0 acceptance, end to end: the real WMS (subprocess, wms/tests/hr_jobs_scenario.py) imports a return file
        twice (one order), maps it with HR's snapshot (package + SOP revision), accepts and releases it; its job push
        lands here as a job with the package and the SOP revision id — and no item or customer data."""
        import os
        import subprocess
        import sys
        import tempfile
        from pathlib import Path
        pkg = self.package("WP-ACC-1", employees=[self.e1])
        sop, rev = self.new_sop(code="SOP-ACC")
        args = {"warehouse_code": "W1", "work_package_code": "WP-ACC-1", "operation_code": "RET_GRADE",
                "sop_revision": {"id": rev["id"], "sop_code": "SOP-ACC", "version": rev["revision_no"], "hash": rev["content_sha256"]}}
        with tempfile.TemporaryDirectory() as tmp:
            env = {**os.environ, "DATABASE_URL": f"sqlite:///{tmp}/wms.db", "WMS_DISABLE_MONITOR": "1",
                   "WMS_JWT_SECRET": "test-signing-secret-with-at-least-thirty-two-bytes",
                   "WMS_ENCRYPTION_KEY": "xwzV7jz3fZ0y4S-PwWz4a5mC_BPM2Ry2fQbqE3mR9o0="}
            done = subprocess.run([sys.executable, "tests/hr_jobs_scenario.py", json.dumps(args)], capture_output=True, text=True,
                                  cwd=Path(__file__).resolve().parents[2] / "wms", env=env, timeout=180)
        self.assertEqual(done.returncode, 0, done.stderr[-3000:])
        wms = json.loads(done.stdout.strip().splitlines()[-1])
        self.assertEqual((wms["second_import"]["created"], wms["second_import"]["duplicate"], wms["released"]), (0, 1, "return"))
        text = json.dumps(wms["jobs"], ensure_ascii=False)
        for secret in ("ACC-SKU", "SN-ACC-1", "Erika", "按 A-D 分级", "OWN-ACC"):
            self.assertNotIn(secret, text)
        self.assertEqual(self.push(*wms["jobs"]), {"created": 1, "updated": 0, "closed": 0})
        job = self.job("wms:W1:ext:LX:RMA-ACC-1")
        self.assertEqual((job.work_package_id, job.operation_type_id, job.sop_revision_id, job.planned_qty, job.reference_no),
                         (pkg.id, self.grade.id, rev["id"], 3, None))
        self.assertEqual(json.loads(job.sop_ref)["sha256"], rev["content_sha256"])


if __name__ == "__main__":
    unittest.main()
