"""P0-4 qualification gate (HR side) and P0-5 immutable SOP revisions.

Acceptance (docs/WMS作业中枢与仓库方系统对接方案.md 七 P0): dispatching a worker without the qualification, or with an
expired one, is refused with the reason; a published SOP revision cannot be changed — changes only become a new
revision, and the revision id / hash frozen earlier stay the same. The clock is the live-work tests' frozen clock."""
import asyncio
import io
import unittest
from datetime import date, timedelta

from fastapi import HTTPException, UploadFile
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.datastructures import Headers

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.employee import Employee
from backend.models.message import SystemMessage
from backend.models.operation import OperationType
from backend.models.personnel import SopAck, SopDocument
from backend.models.qualification import EmployeeSkill, ImmutableRevisionError, Skill, SopRevision
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.routers import clock, personnel, skills, sop_revisions as sop_api, work_jobs as wj
from backend.services import qualification as q
from backend.services import sop_revisions as sr
from backend.tests.test_live_work import DEFAULT_LOCAL_TIME, FROZEN_DAY, FrozenClock

PDF = b"%PDF-1.4 signed sheet"


def upload(name="sheet.pdf", data=PDF, ctype="application/pdf"):
    return UploadFile(filename=name, file=io.BytesIO(data), headers=Headers({"content-type": ctype}))


class QualificationTests(unittest.TestCase):
    def setUp(self):
        self.clock = FrozenClock(DEFAULT_LOCAL_TIME).start()
        self.addCleanup(self.clock.stop)
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        db = self.db = sessionmaker(bind=self.engine)()
        self.mgr = User(username="mgr", password_hash="x", display_name="Site Manager", role="admin")
        self.hr = User(username="hr1", password_hash="x", display_name="HR One", role="hr")
        self.u1 = User(username="w1", password_hash="x", display_name="Ann", role="worker")
        self.u2 = User(username="w2", password_hash="x", display_name="Ben", role="worker")
        db.add_all([self.mgr, self.hr, self.u1, self.u2, Warehouse(code="W1", name="Essen")])
        db.flush()
        self.e1 = Employee(emp_no="E1", name="Ann", status="active", source_type="own", primary_warehouse="W1", user_id=self.u1.id)
        self.e2 = Employee(emp_no="E2", name="Ben", status="active", source_type="own", primary_warehouse="W1", user_id=self.u2.id)
        self.e3 = Employee(emp_no="E3", name="Cem", status="active", source_type="own", primary_warehouse="W1")  # no account
        self.op = OperationType(code="RET_INSPECT", name="退货鉴定", unit="件", is_active=True)
        db.add_all([self.e1, self.e2, self.e3, self.op])
        db.commit()
        q.seed_catalogue(db)
        db.commit()
        self.skill = db.scalar(select(Skill).where(Skill.code == "FUNC_TEST"))
        self.forklift = db.scalar(select(Skill).where(Skill.code == "FORKLIFT"))
        self.qr = clock.create_qr_code(clock.QrCodeIn(warehouse_code="W1", label="门口"), self.mgr, db)["token"]

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    # ── helpers ──
    def today(self):
        return FROZEN_DAY

    def require(self, skill, level=2, op=True, package=None):
        return skills.create_requirement(skills.RequirementIn(skill_id=skill.id, min_level=level,
                                                              operation_type_id=self.op.id if op else None,
                                                              work_package_id=package.id if package else None), self.hr, self.db)

    def assess(self, emp, skill, level=2, **kw):
        return skills.assess(skills.AssessIn(employee_id=emp.id, skill_id=skill.id, level=level, assessed_by="Meister M", **kw), self.hr, self.db)

    def create(self, ids, **kw):
        return wj.create_job(wj.JobIn(warehouse_code="W1", operation_type_id=self.op.id, employee_ids=ids, **kw), self.mgr, self.db)

    def blocked(self, fn, *args):
        with self.assertRaises(HTTPException) as ctx:
            fn(*args)
        self.assertEqual(ctx.exception.status_code, 422)
        return ctx.exception.detail

    def new_sop(self, title="退货鉴定 SOP", text="1. 拍照 2. 测试", code="SOP-RET-01"):
        out = asyncio.run(personnel.create_sop(title=title, category="process", language="zh", warehouse_code=None, description=None,
                                               content=text, version="1.0", required=True, file=None, code=code,
                                               user=self.hr, db=self.db))
        return self.db.get(SopDocument, out["id"]), out

    def edit_sop(self, sop, text):
        return asyncio.run(personnel.update_sop(sop.id, title=sop.title, category=sop.category, language=sop.language,
                                                warehouse_code=None, description=None, content=text, version="9.9",
                                                required=True, is_active=True, file=None, code=None, user=self.hr, db=self.db))

    def _package(self, no, employee_ids, model="werkvertrag"):
        from backend.models.domain import CustomerContract, WorkAssignment, WorkPackage
        from backend.models.finance import Customer
        customer = Customer(name=f"Kunde {no}")
        self.db.add(customer)
        self.db.flush()
        contract = CustomerContract(contract_no=f"C-{no}", customer_id=customer.id, title=no, delivery_model=model, effective_from=date(2026, 1, 1))
        self.db.add(contract)
        self.db.flush()
        pkg = WorkPackage(package_no=no, customer_contract_id=contract.id, customer_id=customer.id, warehouse_code="W1", name=no,
                          delivery_model=model, effective_from=date(2026, 1, 1), status="active")
        self.db.add(pkg)
        self.db.flush()
        for eid in employee_ids:
            self.db.add(WorkAssignment(employee_id=eid, work_package_id=pkg.id, warehouse_code="W1", effective_from=date(2026, 1, 1)))
        self.db.commit()
        return pkg

    # ── catalogue ──
    def test_a_supplier_account_sees_the_qualifications_of_its_own_people_only(self):
        """Patrol 2026-11-20: the rule had no branch for a supplier and fell through to "everyone": a supplier login
        read name, number, site and qualifications of the whole workforce, other suppliers' people included."""
        from backend.models.supplier import Supplier
        mine, other = Supplier(code="S1", name="One"), Supplier(code="S2", name="Two")
        self.db.add_all([mine, other])
        self.db.flush()
        own = Employee(emp_no="S1-1", name="Dana", status="active", source_type="supplier", supplier_id=mine.id, primary_warehouse="W1")
        theirs = Employee(emp_no="S2-1", name="Emil", status="active", source_type="supplier", supplier_id=other.id, primary_warehouse="W1")
        sup = User(username="sup1", password_hash="x", display_name="Sup One", role="sup", bound_supplier_id=mine.id)
        unbound = User(username="sup0", password_hash="x", display_name="Sup None", role="sup")
        self.db.add_all([own, theirs, sup, unbound])
        self.db.commit()
        names = lambda user: sorted(row["name"] for row in skills.matrix(None, None, None, user, self.db)["employees"])
        self.assertEqual(names(sup), ["Dana"])
        self.assertEqual(names(unbound), [])
        self.assertEqual(len(names(self.hr)), 5)                                         # HR still sees everybody
        self.assertEqual(skills.employee_skills(own.id, sup, self.db)["employee"]["name"], "Dana")
        for outsider in (self.e1.id, theirs.id):
            with self.assertRaises(HTTPException) as refused:
                skills.employee_skills(outsider, sup, self.db)
            self.assertEqual(refused.exception.status_code, 404)
        with self.assertRaises(HTTPException) as refused:                                # the dry run of the dispatch gate too
            skills.check(skills.CheckIn(employee_ids=[own.id, self.e1.id], operation_type_id=self.op.id), sup, self.db)
        self.assertEqual(refused.exception.status_code, 403)
        self.assertEqual(skills._visible_ids(self.db, sup), {own.id})

    def test_starter_catalogue_is_seeded_once_and_never_overwritten(self):
        n = self.db.scalar(select(func.count(Skill.id)))
        self.assertGreaterEqual(n, 15)
        codes = {s["code"] for s in skills.catalogue(False, self.hr, self.db)}
        self.assertTrue({"RET_RECEIVE", "FUNC_TEST", "DATA_WIPE", "ESD", "BATTERY", "FORKLIFT", "EUP", "EFK"} <= codes)
        self.skill.name = "功能测试（客户版）"
        self.db.commit()
        self.assertEqual(skills.seed(self.hr, self.db), {"added": 0})
        self.assertEqual(self.db.get(Skill, self.skill.id).name, "功能测试（客户版）")
        with self.assertRaises(HTTPException):   # the code is what the WMS snapshot and requirements refer to
            skills.update_skill(self.skill.id, skills.SkillIn(code="OTHER", name="x"), self.hr, self.db)
        with self.assertRaises(HTTPException):   # workers do not maintain the catalogue
            skills.create_skill(skills.SkillIn(code="NEW", name="x"), self.u1, self.db)

    def test_two_first_visits_at_once_do_not_fail_when_the_other_one_seeded_first(self):
        """The skills page loads several lists at once; on an empty catalogue each request seeds. Here the other
        request commits first, so this request's insert hits the unique code: it is rolled back, not a 500."""
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        db = sessionmaker(bind=engine)()
        hr = User(username="hr9", password_hash="x", display_name="HR", role="hr")
        db.add(hr)
        db.commit()
        real = q.seed_catalogue

        def racing_seed(session, actor="系统"):
            other = sessionmaker(bind=engine)()
            real(other, "other request")
            other.commit()
            other.close()
            session.add(Skill(code="RET_RECEIVE", name="dup", family="returns", max_level=3))   # stale view of the table
            session.flush()

        q.seed_catalogue = racing_seed
        try:
            rows = skills.catalogue(False, hr, db)
        finally:
            q.seed_catalogue = real
        self.assertIn("RET_RECEIVE", {s["code"] for s in rows})
        self.assertEqual(db.scalar(select(func.count(Skill.id)).where(Skill.code == "RET_RECEIVE")), 1)
        db.close()
        engine.dispose()

    # ── dispatch gate ──
    def test_dispatch_is_refused_without_the_skill_with_a_low_level_or_expired_and_says_why(self):
        self.require(self.skill, level=2)
        detail = self.blocked(self.create, [self.e1.id])
        self.assertEqual(detail["problems"][0]["kind"], "missing_skill")
        self.assertIn("Ann（E1）", detail["message"])
        self.assertIn("功能测试", detail["message"])
        self.assertIn("L2", detail["message"])
        self.assertEqual(self.db.scalar(select(func.count()).select_from(backend.models.WorkJob)), 0)
        self.assess(self.e1, self.skill, level=1)
        self.assertEqual(self.blocked(self.create, [self.e1.id])["problems"][0]["kind"], "level_too_low")
        # expired yesterday
        self.assess(self.e1, self.skill, level=2, valid_from=FROZEN_DAY - timedelta(days=400), valid_until=FROZEN_DAY - timedelta(days=1))
        detail = self.blocked(self.create, [self.e1.id])
        self.assertEqual(detail["problems"][0]["kind"], "expired")
        self.assertIn("已于", detail["message"])
        # a fresh assessment replaces the old one (history kept)
        self.assess(self.e1, self.skill, level=2)
        job = self.create([self.e1.id])
        self.assertNotIn("qualification_warnings", job)
        statuses = sorted(es.status for es in self.db.scalars(select(EmployeeSkill).where(EmployeeSkill.employee_id == self.e1.id)).all())
        self.assertEqual(statuses, ["active", "superseded", "superseded"])
        # assigning someone unqualified later is refused too; nobody is added
        detail = self.blocked(wj.assign, job["id"], wj.AssignIn(employee_ids=[self.e2.id]), self.mgr, self.db)
        self.assertIn("Ben（E2）", detail["message"])
        self.assertEqual([m["name"] for m in wj.job_view(self.db, self.db.get(backend.models.WorkJob, job["id"]), with_names=True)["members"]], ["Ann"])

    def test_a_certificate_skill_counts_only_with_the_certificate_on_file(self):
        self.require(self.forklift, level=1)
        es = self.assess(self.e1, self.forklift, level=1)
        self.assertTrue(es["needs_certificate"])
        self.assertEqual(es["valid_until"], (date(FROZEN_DAY.year + 1, FROZEN_DAY.month, FROZEN_DAY.day)).isoformat())  # 12 months
        self.assertEqual(self.blocked(self.create, [self.e1.id])["problems"][0]["kind"], "no_certificate")
        asyncio.run(skills.upload_evidence(es["id"], upload("fahrauftrag.pdf"), self.hr, self.db))
        self.create([self.e1.id])
        from backend.models.personnel import EmployeeDocument
        doc = self.db.scalar(select(EmployeeDocument).where(EmployeeDocument.employee_id == self.e1.id))
        self.assertEqual(doc.category, "certificate")   # filed in the personnel file as well

    def test_expiring_within_30_days_warns_and_tells_hr_once(self):
        self.require(self.skill, level=2)
        self.assess(self.e1, self.skill, level=2, valid_until=FROZEN_DAY + timedelta(days=10))
        job = self.create([self.e1.id])
        self.assertEqual(job["qualification_warnings"][0]["kind"], "expiring")
        self.assertEqual(job["qualification_warnings"][0]["days_left"], 10)
        self.create([self.e1.id])
        msgs = self.db.scalars(select(SystemMessage).where(SystemMessage.recipient_role == "hr")).all()
        self.assertEqual(len(msgs), 1)
        self.assertIn("Ann", msgs[0].subject)
        self.assertEqual([r["skill_code"] for r in skills.expiring(30, self.hr, self.db)], ["FUNC_TEST"])
        self.assertEqual(skills.notify_expiring(self.hr, self.db), {"sent": 0})   # already told

    def test_worker_start_self_pick_and_crew_are_gated(self):
        job = wj.create_job(wj.JobIn(warehouse_code="W1", operation_type_id=self.op.id, title="鉴定"), self.mgr, self.db)
        self.require(self.skill, level=2)
        clock.qr_punch(clock.QrPunchIn(token=self.qr), self.u1, self.db)
        detail = self.blocked(wj.start, job["id"], self.u1, self.db)       # self-pick
        self.assertIn("Ann（E1）", detail["message"])
        # refused before anything is added (the count autoflushes whatever the request left pending)
        self.assertEqual(self.db.scalar(select(func.count()).select_from(backend.models.WorkJobMember)), 0)
        clock.roll_call(clock.RollCallIn(warehouse_code="W1", employee_ids=[self.e3.id], clock_type="in"), self.mgr, self.db)
        detail = self.blocked(wj.crew, job["id"], wj.CrewIn(action="start", employee_ids=[self.e3.id]), self.mgr, self.db)
        self.assertIn("Cem（E3）", detail["message"])
        self.assess(self.e1, self.skill, level=3)
        self.assess(self.e3, self.skill, level=2)
        self.assertEqual(wj.start(job["id"], self.u1, self.db)["status"], "in_progress")
        out = wj.crew(job["id"], wj.CrewIn(action="start", employee_ids=[self.e3.id]), self.mgr, self.db)
        self.assertEqual([d["name"] for d in out["done"]], ["Cem"])

    def test_package_and_operation_requirements_add_up(self):
        pkg = self._package("WP-R", [self.e1.id])
        self.require(self.skill, level=1)                      # the operation type
        self.require(self.skill, level=3, op=False, package=pkg)  # the package wants more
        self.assess(self.e1, self.skill, level=2)
        reqs = q.requirements_for(self.db, self.op.id, pkg.id)
        self.assertEqual([(r["skill"].code, r["min_level"]) for r in reqs], [("FUNC_TEST", 3)])
        detail = self.blocked(lambda ids: self.create(ids, work_package_id=pkg.id), [self.e1.id])
        self.assertIn("是 L2，这个作业要求至少 L3", detail["message"])
        # without the package only the operation type's L1 applies
        self.create([self.e1.id])
        res = skills.check(skills.CheckIn(employee_ids=[self.e1.id], operation_type_id=self.op.id, work_package_id=pkg.id), self.mgr, self.db)
        self.assertFalse(res["ok"])
        with self.assertRaises(HTTPException):   # one requirement per skill and target
            self.require(self.skill, level=2)

    def test_assessor_rules(self):
        with self.assertRaises(HTTPException):   # not oneself
            self.assess(self.e1, self.skill, level=2, assessor_employee_id=self.e1.id)
        with self.assertRaises(HTTPException):   # the assessor needs L3 themselves
            self.assess(self.e1, self.skill, level=2, assessor_employee_id=self.e2.id)
        self.assess(self.e2, self.skill, level=3)
        self.assertEqual(self.assess(self.e1, self.skill, level=2, assessor_employee_id=self.e2.id)["level"], 2)
        with self.assertRaises(HTTPException):   # only HR / admin assess
            skills.assess(skills.AssessIn(employee_id=self.e1.id, skill_id=self.skill.id, level=2), self.u1, self.db)

    # ── snapshot for the WMS ──
    def test_snapshot_lists_valid_skills_placements_and_no_names(self):
        aueg = self._package("WP-AUEG", [self.e1.id], model="aueg")
        self.assess(self.e1, self.skill, level=2, valid_until=FROZEN_DAY + timedelta(days=60))
        self.assess(self.e1, self.forklift, level=1)            # no certificate: not listed
        self.assess(self.e2, self.skill, level=3, valid_from=FROZEN_DAY - timedelta(days=500), valid_until=FROZEN_DAY - timedelta(days=5))
        snap = q.snapshot_for_warehouse(self.db, "w1")
        self.assertEqual(snap["E1"], {"skills": {"FUNC_TEST": 2}, "valid_until": (FROZEN_DAY + timedelta(days=60)).isoformat(),
                                      "allowed_packages": [aueg.package_no], "delivery_models": ["aueg"],
                                      "skills_valid_until": {"FUNC_TEST": (FROZEN_DAY + timedelta(days=60)).isoformat()}})
        self.assertEqual(snap["E2"]["skills"], {})              # expired
        self.assertEqual(snap["E3"]["allowed_packages"], [])
        self.assertNotIn("Ann", repr(snap))
        out = skills.qualification_snapshot("W1", self.hr, self.db)
        self.assertEqual(out["warehouse_code"], "W1")
        self.assertIn("E1", out["employees"])

    def test_team_leader_reads_only_the_people_of_their_packages(self):
        from backend.models.domain import StaffScopeAssignment
        pkg = self._package("WP-TL", [self.e1.id])
        leader = User(username="lead", password_hash="x", display_name="Leader", role="team_leader")
        self.db.add(leader)
        self.db.flush()
        self.db.add(StaffScopeAssignment(user_id=leader.id, staff_role="team_leader", scope_type="work_package", work_package_id=pkg.id,
                                         effective_from=date(2026, 1, 1), status="active", granted_by_user_id=self.mgr.id))
        self.db.commit()
        self.assess(self.e1, self.skill, level=2)
        self.assess(self.e2, self.skill, level=2)
        self.assertEqual([e["name"] for e in skills.matrix(None, None, None, leader, self.db)["employees"]], ["Ann"])
        with self.assertRaises(HTTPException):
            skills.employee_skills(self.e2.id, leader, self.db)
        with self.assertRaises(HTTPException):   # reading is not assessing
            skills.assess(skills.AssessIn(employee_id=self.e1.id, skill_id=self.skill.id, level=3), leader, self.db)
        with self.assertRaises(HTTPException):   # nor certificate files
            skills.get_evidence(1, leader, self.db)

    def test_listener_is_called_after_a_change(self):
        seen = []
        fn = q.on_qualification_change(lambda db, ids: seen.append(set(ids)))
        self.addCleanup(lambda: q.QUALIFICATION_LISTENERS.remove(fn))
        self.assess(self.e1, self.skill, level=2)
        self.assertEqual(seen, [{self.e1.id}])

    # ── SOP revisions ──
    def test_published_revision_is_immutable_and_edits_become_a_new_revision(self):
        sop, out = self.new_sop()
        r1 = out["revision"]
        self.assertEqual((r1["revision_no"], r1["sop_code"], len(r1["content_sha256"])), (1, "SOP-RET-01", 64))
        # PUT edits the draft only: readers still see revision 1, its hash is unchanged
        res = self.edit_sop(sop, "1. 拍照 2. 测试 3. 贴标")
        self.assertTrue(res["draft_dirty"])
        reader = next(s for s in personnel.list_sop(self.u1, self.db) if s["id"] == sop.id)
        self.assertEqual((reader["content"], reader["version"], reader["revision"]["id"]), ("1. 拍照 2. 测试", "1", r1["id"]))
        self.assertNotIn("draft", reader)
        editor = next(s for s in personnel.list_sop(self.hr, self.db) if s["id"] == sop.id)
        self.assertEqual(editor["draft"]["content"], "1. 拍照 2. 测试 3. 贴标")
        # the ORM refuses to change or delete a published revision
        rev = self.db.get(SopRevision, r1["id"])
        rev.content = "悄悄改掉"
        with self.assertRaises(ImmutableRevisionError):
            self.db.flush()
        self.db.rollback()
        with self.assertRaises(ImmutableRevisionError):
            self.db.delete(self.db.get(SopRevision, r1["id"]))
            self.db.flush()
        self.db.rollback()
        # publish → revision 2; revision 1 keeps its content and hash
        r2 = sop_api.publish_sop(sop.id, sop_api.PublishIn(change_class="major", note="加贴标步骤"), self.hr, self.db)
        self.assertEqual(r2["revision_no"], 2)
        self.assertNotEqual(r2["content_sha256"], r1["content_sha256"])
        old = self.db.get(SopRevision, r1["id"])
        self.assertEqual((old.content, old.content_sha256), ("1. 拍照 2. 测试", r1["content_sha256"]))
        with self.assertRaises(HTTPException):   # nothing changed since: no empty revision
            sop_api.publish_sop(sop.id, sop_api.PublishIn(change_class="minor"), self.hr, self.db)
        with self.assertRaises(HTTPException):   # a major change needs a note
            self.edit_sop(sop, "v3")
            sop_api.publish_sop(sop.id, sop_api.PublishIn(change_class="major"), self.hr, self.db)
        hist = sop_api.list_revisions(sop.id, self.hr, self.db)
        self.assertEqual([r["revision_no"] for r in hist["revisions"]], [2, 1])
        self.assertTrue(hist["draft_dirty"])

    def test_bound_sop_must_be_acknowledged_minor_keeps_major_resets_paper_for_no_account(self):
        sop, out = self.new_sop()
        binding = sop_api.add_binding(sop.id, sop_api.BindingIn(operation_type_id=self.op.id), self.hr, self.db)
        self.assertEqual(binding["operation_code"], "RET_INSPECT")
        self.assertEqual(sr.current_revision_for(self.db, None, self.op.id),
                         (out["revision"]["id"], "SOP-RET-01", 1, out["revision"]["content_sha256"]))
        detail = self.blocked(self.create, [self.e1.id, self.e3.id])
        kinds = {(p["name"], p["kind"]) for p in detail["problems"]}
        self.assertEqual(kinds, {("Ann", "sop_not_acknowledged"), ("Cem", "sop_not_acknowledged")})
        self.assertIn("纸面签字", next(p["message"] for p in detail["problems"] if p["name"] == "Cem"))
        personnel.ack_sop(sop.id, self.u1, self.db)              # Ann reads it on her phone
        personnel.ack_sop(sop.id, self.u1, self.db)              # idempotent
        self.assertEqual(self.db.scalar(select(func.count(SopAck.id)).where(SopAck.user_id == self.u1.id)), 1)
        # Cem has no account: his team leader records the signed sheet
        res = asyncio.run(sop_api.paper_ack(sop.id, employee_id=self.e3.id, revision_id=None, note="班前会签字",
                                            file=upload(), user=self.mgr, db=self.db))
        self.assertEqual((res["method"], res["recorded_by"]), ("paper", "Site Manager"))
        ack = self.db.get(SopAck, res["id"])
        self.assertIsNone(ack.user_id)
        self.create([self.e1.id, self.e3.id])
        # a minor revision keeps the acknowledgements valid
        self.edit_sop(sop, "1. 拍照 2. 测试（措辞）")
        sop_api.publish_sop(sop.id, sop_api.PublishIn(change_class="minor"), self.hr, self.db)
        self.create([self.e1.id, self.e3.id])
        # a safety revision needs everyone to acknowledge again
        self.edit_sop(sop, "1. 拍照 2. 测试 3. 锂电池隔离")
        r3 = sop_api.publish_sop(sop.id, sop_api.PublishIn(change_class="safety", note="锂电池"), self.hr, self.db)
        detail = self.blocked(self.create, [self.e1.id])
        self.assertIn("第 3 版", detail["message"])
        personnel.ack_sop(sop.id, self.u1, self.db)
        self.create([self.e1.id])
        status = sop_api.ack_status(sop.id, self.hr, self.db)
        rows = {p["name"]: p for p in status["people"]}
        self.assertEqual((status["ack_revision_no"], rows["Ann"]["acked"], rows["Cem"]["acked"], rows["Cem"]["has_account"]),
                         (3, True, False, False))
        # a sheet for an old revision does not count any more
        with self.assertRaises(HTTPException):
            asyncio.run(sop_api.paper_ack(sop.id, employee_id=self.e3.id, revision_id=out["revision"]["id"], note=None,
                                          file=upload(), user=self.mgr, db=self.db))
        self.assertEqual(r3["revision_no"], 3)
        acks = personnel.sop_acks(sop.id, self.hr, self.db)
        self.assertEqual(sorted((a["display_name"], a["revision_no"], a["method"]) for a in acks),
                         [("Ann", 1, "self"), ("Ann", 3, "self"), ("Cem", 1, "paper")])

    def test_most_specific_binding_is_frozen_and_inactive_sops_do_not_count(self):
        pkg = self._package("WP-S", [self.e1.id])
        general, _ = self.new_sop(title="通用", code="SOP-GEN")
        special, out = self.new_sop(title="客户专用", code="SOP-CUST")
        sop_api.add_binding(general.id, sop_api.BindingIn(operation_type_id=self.op.id), self.hr, self.db)
        sop_api.add_binding(special.id, sop_api.BindingIn(operation_type_id=self.op.id, work_package_id=pkg.id), self.hr, self.db)
        self.assertEqual(sr.current_revision_for(self.db, pkg.id, self.op.id)[1], "SOP-CUST")
        self.assertEqual(sr.current_revision_for(self.db, None, self.op.id)[1], "SOP-GEN")
        self.assertIsNone(sr.current_revision_for(self.db, None, None))
        self.assertEqual(len(sr.current_revisions_for(self.db, pkg.id, self.op.id)), 2)
        with self.assertRaises(HTTPException):
            sop_api.add_binding(general.id, sop_api.BindingIn(operation_type_id=self.op.id), self.hr, self.db)
        special.is_active = False
        self.db.commit()
        self.assertEqual(sr.current_revision_for(self.db, pkg.id, self.op.id)[1], "SOP-GEN")
        self.assertEqual(skills.sop_revision_for(pkg.id, self.op.id, self.hr, self.db)["sop_code"], "SOP-GEN")

    # ── review findings: placement at start, 更正 runs the gate, database-level SOP immutability ──
    def test_member_whose_placement_moved_off_the_package_cannot_start(self):
        """start() re-checked the qualification of an existing member but not the placement: a member moved from the
        Werkvertrag package to an AÜG one still started the Werkvertrag job."""
        from backend.models.domain import WorkAssignment
        wv = self._package("WP-WV3", [self.e1.id, self.e2.id], model="werkvertrag")
        job = self.create([self.e1.id, self.e2.id], work_package_id=wv.id)
        wa = self.db.scalar(select(WorkAssignment).where(WorkAssignment.employee_id == self.e1.id))
        wa.status, wa.effective_until = "completed", FROZEN_DAY - timedelta(days=1)
        self.db.commit()
        self._package("WP-AU3", [self.e1.id], model="aueg")
        clock.qr_punch(clock.QrPunchIn(token=self.qr), self.u1, self.db)
        with self.assertRaises(HTTPException) as ctx:
            wj.start(job["id"], self.u1, self.db)
        self.assertEqual(ctx.exception.status_code, 403)
        self.assertIn("WP-WV3", ctx.exception.detail)
        self.assertIn("驻场编制", ctx.exception.detail)
        self.assertEqual(self.db.scalar(select(func.count()).select_from(backend.models.WorkSession)), 0)
        # the colleague still placed on the package starts as before
        clock.qr_punch(clock.QrPunchIn(token=self.qr), self.u2, self.db)
        self.assertEqual(wj.start(job["id"], self.u2, self.db)["status"], "in_progress")

    def test_correct_linking_an_open_job_to_a_package_runs_the_dispatch_gate(self):
        """更正 linked an open job to a package with skill requirements without the qualification gate (start checked it
        later, but the job and its people were already on the package)."""
        pkg = self._package("WP-GATED", [self.e1.id])
        self.require(self.skill, level=2, op=False, package=pkg)
        job = self.create([self.e1.id])                       # no package, no requirement: dispatched
        detail = self.blocked(wj.correct_job, job["id"], wj.CorrectIn(reason="挂工作包", work_package_id=pkg.id), self.mgr, self.db)
        self.assertEqual(detail["problems"][0]["kind"], "missing_skill")
        self.assertIn("Ann（E1）", detail["message"])
        self.db.rollback()
        self.assertIsNone(self.db.get(backend.models.WorkJob, job["id"]).work_package_id)
        # someone on the job without a placement on the package is refused as well (AÜG / Werkvertrag separation)
        self.assess(self.e1, self.skill, level=2)
        self.assess(self.e2, self.skill, level=2)
        wj.assign(job["id"], wj.AssignIn(employee_ids=[self.e2.id]), self.mgr, self.db)
        with self.assertRaises(HTTPException) as ctx:
            wj.correct_job(job["id"], wj.CorrectIn(reason="挂工作包", work_package_id=pkg.id), self.mgr, self.db)
        self.assertEqual(ctx.exception.status_code, 400)     # as create / assign refuse an unplaced person
        self.assertIn("Ben 没有派驻", ctx.exception.detail)
        self.db.rollback()
        wj.unassign(job["id"], self.e2.id, self.mgr, self.db)
        out = wj.correct_job(job["id"], wj.CorrectIn(reason="挂工作包", work_package_id=pkg.id), self.mgr, self.db)
        self.assertEqual(out["job"]["work_package_id"], pkg.id)
        # the job's frozen SOP must be acknowledged too
        _, frozen = self.new_sop(code="SOP-FROZEN")
        other = self._package("WP-GATED-2", [self.e1.id])
        job2 = self.create([self.e1.id])
        row = self.db.get(backend.models.WorkJob, job2["id"])
        row.sop_revision_id = frozen["revision"]["id"]
        self.db.commit()
        detail = self.blocked(wj.correct_job, job2["id"], wj.CorrectIn(reason="挂工作包", work_package_id=other.id), self.mgr, self.db)
        self.assertEqual(detail["problems"][0]["kind"], "sop_not_acknowledged")
        self.db.rollback()

    def test_published_revisions_are_immutable_in_the_database_too(self):
        """The guard was ORM-only: a Core UPDATE changed published content. A trigger now refuses UPDATE / DELETE of a
        sop_revisions row (SQLite here; the PostgreSQL DDL is checked below). Publishing and acknowledging keep working."""
        from sqlalchemy import delete, update
        from sqlalchemy.exc import DBAPIError
        from backend.database import install_sop_revision_guards
        with self.engine.begin() as conn:
            install_sop_revision_guards(conn)
            install_sop_revision_guards(conn)                 # idempotent
        sop, out = self.new_sop()
        r1 = out["revision"]
        with self.assertRaises(DBAPIError) as ctx:
            self.db.execute(update(SopRevision).where(SopRevision.id == r1["id"]).values(content="悄悄改掉"))
        self.assertIn("不能修改", str(ctx.exception))
        self.db.rollback()
        with self.assertRaises(DBAPIError):
            self.db.execute(delete(SopRevision).where(SopRevision.id == r1["id"]))
        self.db.rollback()
        self.db.expire_all()
        self.assertEqual(self.db.get(SopRevision, r1["id"]).content, "1. 拍照 2. 测试")
        # the normal flow only inserts revisions and acknowledgement rows
        sop_api.add_binding(sop.id, sop_api.BindingIn(operation_type_id=self.op.id), self.hr, self.db)
        personnel.ack_sop(sop.id, self.u1, self.db)
        self.edit_sop(sop, "1. 拍照 2. 测试 3. 贴标")
        r2 = sop_api.publish_sop(sop.id, sop_api.PublishIn(change_class="major", note="加贴标"), self.hr, self.db)
        personnel.ack_sop(sop.id, self.u1, self.db)
        self.create([self.e1.id])
        self.assertEqual(r2["revision_no"], 2)

        # PostgreSQL: CREATE OR REPLACE FUNCTION on every start; CREATE TRIGGER only when pg_trigger has none, never a DROP
        # TRIGGER (ACCESS EXCLUSIVE behind open readers); all under a lock timeout (live PostgreSQL: test_sop_guard_pg)
        import contextlib

        class Result:
            def __init__(self, row):
                self.row = row

            def scalar(self):
                return self.row[0] if self.row else None

            def first(self):
                return self.row

        class Recorder:
            class dialect:
                name = "postgresql"

            def __init__(self, has_trigger):
                self.sql, self.has_trigger = [], has_trigger

            def begin_nested(self):
                return contextlib.nullcontext()

            def execute(self, stmt, *a, **k):
                sql = " ".join(str(stmt).split())
                self.sql.append(sql)
                return Result(((1,) if self.has_trigger else None) if "FROM pg_trigger" in sql else ("0",))

        for has_trigger in (False, True):
            pg = Recorder(has_trigger)
            install_sop_revision_guards(pg)
            joined = "\n".join(pg.sql)
            self.assertIn("CREATE OR REPLACE FUNCTION sop_revisions_immutable() RETURNS trigger", joined)
            self.assertIn("set_config('lock_timeout'", joined)
            self.assertNotIn("DROP TRIGGER", joined)
            self.assertEqual("BEFORE UPDATE OR DELETE ON sop_revisions FOR EACH ROW EXECUTE FUNCTION sop_revisions_immutable()" in joined,
                             not has_trigger)

    def test_a_sop_from_before_revisions_becomes_revision_1_with_its_acknowledgements(self):
        legacy = SopDocument(title="旧 SOP", category="safety", language="zh", content="老内容", version="2.1", required=True,
                             is_active=True, created_by="HR")
        self.db.add(legacy)
        self.db.flush()
        self.db.add(SopAck(sop_id=legacy.id, user_id=self.u1.id, employee_id=self.e1.id, display_name="Ann", version="2.1"))
        self.db.commit()
        rows = personnel.list_sop(self.u1, self.db)
        row = next(s for s in rows if s["id"] == legacy.id)
        self.assertEqual((row["version"], row["revision"]["revision_no"], row["acked"]), ("2.1", 1, True))
        rev = sr.current_revision(self.db, legacy.id)
        self.assertEqual(self.db.scalar(select(SopAck.revision_id).where(SopAck.sop_id == legacy.id)), rev.id)
        self.assertEqual(sr.backfill_legacy(self.db), 0)   # idempotent
        # the next revision gets the next number as its label
        self.edit_sop(legacy, "新内容")
        r2 = sop_api.publish_sop(legacy.id, sop_api.PublishIn(change_class="minor"), self.hr, self.db)
        self.assertEqual((r2["revision_no"], r2["version_label"]), (2, "2"))
        self.assertTrue(sr.has_acknowledged(self.db, legacy.id, self.e1))   # minor: the old acknowledgement counts


if __name__ == "__main__":
    unittest.main()
