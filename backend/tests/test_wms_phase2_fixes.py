"""Fixes after the review of HR ↔ WMS phase 2 (docs/HR与WMS仓库打通方案.md 1.4, 2.4–2.6, 4.x, 6.6) — HR backend.

1. GDPR (6.6): the roster is a new data flow, so it is OFF by default (setting wms_roster_enabled false): the snapshot
   carries no 'roster' key (phase-1 behaviour in the WMS). An admin switches it on with PUT /api/v1/wms/roster-sync only
   when the request confirms {vvt_updated: true, employees_informed: true}; who and when are stored and the change is
   audited; 系统设置 (PUT /api/v1/admin/system-config) cannot switch it. GET /api/v1/wms/roster-sync shows the state.
2. A team leader without an active employee record with an emp_no has no WMS access (the WMS refuses a PDA sign-on
   without an emp_no): launch answers 403 「组长账号没有关联员工档案，进不了 PDA：请 HR 先关联员工档案」 (the tree's
   can_pda follows access_for: test_warehouse_overview_tree).
3. hr_jobs: the key only for a warehouse in mode labour / hub — absent otherwise (an empty list would make the WMS cancel).
4. hr:{job_no} pushes are taken only from the paired WMS of that warehouse (active instance, same warehouse) in mode
   labour / hub; anything else, and a job of another warehouse, gets the 'missing' note and changes nothing.
5. The sign-on token's username is the emp_no (no employee record: hr{id}), never the HR login name (client accounts
   keep theirs).
6. sso_display_name applies short_name to a person's name only: 「系统管理员」 stays 「系统管理员」.
7. GET /api/v1/wms-links/mine carries no sign-on links (the card asks POST …/launch on the click); /mine and launch
   answer Cache-Control: no-store."""
import json
import os
import unittest
from datetime import timedelta
from unittest import mock

import jwt
from fastapi import Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base, get_db
from backend.middleware.auth import get_current_user
from backend.models.audit_log import AuditLog
from backend.models.domain import CustomerContract, StaffScopeAssignment, WorkPackage
from backend.models.employee import Employee
from backend.models.finance import Customer
from backend.models.operation import IngestSource
from backend.models.system_setting import SystemSetting
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.models.wms_link import WmsInstance, WmsUserLink
from backend.models.work_job import WorkJob
from backend.routers import admin as admin_api
from backend.routers import operations
from backend.routers import wms_downlink as wd
from backend.routers import wms_links as wl
from backend.routers import work_jobs as wj
from backend.services import settings_store
from backend.services import wms_downlink as dl
from backend.services import wms_sso
from backend.services.access import business_date
from backend.tests.test_wms_pairing import decode, fake_request
from backend.tests.test_wms_roster_downlink import keep_settings, restore_settings

SECRET = "s" * 40
TL_MESSAGE = "组长账号没有关联员工档案，进不了 PDA：请 HR 先关联员工档案"


class Fixture(unittest.TestCase):
    """W1 (labour) and W2 (hub). adm = 「系统管理员」 without an employee record; w = worker E1 「Ahmed Ali Khan」 at home
    in W1; tl = team leader of a W1 package, no employee record; od = operations director. Both WMS paired."""

    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine)
        db = self.db = self.Session()
        self.env = mock.patch.dict(os.environ, {"PUBLIC_URL": "", "APP_URL": ""})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(restore_settings, keep_settings())
        settings_store.load(db)
        self.today = business_date()
        start = self.today - timedelta(days=30)
        self.w1, self.w2 = Warehouse(code="W1", name="Essen", wms_mode="labour"), Warehouse(code="W2", name="Dortmund", wms_mode="hub")
        db.add_all([self.w1, self.w2])
        self.users = {}
        for name, role, display in (("adm", "admin", "系统管理员"), ("w", "worker", "Ahmed Khan (HR)"), ("tl", "team_leader", "Tina Lead"),
                                    ("od", "operations_director", "Olga Direktor"), ("kunde", "client", "Kunde A Einkauf")):
            self.users[name] = User(username=f"{name}.login", password_hash="x", display_name=display, role=role, is_active=True)
        db.add_all(self.users.values())
        db.flush()
        self.e1 = Employee(emp_no="E1", name="Ahmed Ali Khan", status="active", source_type="own", primary_warehouse="W1",
                           user_id=self.users["w"].id)
        db.add(self.e1)
        customer = Customer(name="Kunde A")
        db.add(customer)
        db.flush()
        contract = CustomerContract(contract_no="C-1", customer_id=customer.id, title="Retouren", delivery_model="werkvertrag", effective_from=start)
        db.add(contract)
        db.flush()
        self.pkg = WorkPackage(package_no="WP-W1", customer_contract_id=contract.id, customer_id=customer.id, warehouse_code="W1",
                               name="Retouren Essen", delivery_model="werkvertrag", effective_from=start, status="active")
        db.add(self.pkg)
        db.flush()
        db.add(StaffScopeAssignment(user_id=self.users["tl"].id, staff_role="team_leader", scope_type="work_package",
                                    work_package_id=self.pkg.id, effective_from=start, status="active"))
        self.hr1 = WorkJob(job_no="JOB-HR1", warehouse_code="W1", title="Sonderaktion", status="open", source="manual")
        self.w2job = WorkJob(job_no="JOB-W2", warehouse_code="W2", title="Dortmund", status="open", source="manual")
        db.add_all([self.hr1, self.w2job])
        db.commit()
        adm = self.users["adm"]
        self.inst1 = wl.create_instance(wl.InstanceIn(name="WMS Essen", warehouse_code="W1", base_url="https://wms.example.com",
                                                      tenant_slug="w1", secret=SECRET), adm, db)
        self.inst2 = wl.create_instance(wl.InstanceIn(name="WMS Dortmund", warehouse_code="W2", base_url="https://wms.example.com",
                                                      tenant_slug="w2", secret=SECRET), adm, db)
        paired = decode(wl.pairing_code(self.inst1["id"], fake_request(), adm, db)["code"])
        self.key1, self.sso1 = paired["ingest_key"], paired["sso_secret"]

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def snap(self, inst=None):
        return dl.build_snapshot(self.db, self.db.get(WmsInstance, (inst or self.inst1)["id"]))

    def refused(self, fn, *args, status=403):
        with self.assertRaises(HTTPException) as ctx:
            fn(*args)
        self.assertEqual(ctx.exception.status_code, status)
        self.db.rollback()
        return ctx.exception.detail

    def claims(self, name, target="pda", inst=None, secret=None):
        url = wl.launch((inst or self.inst1)["id"], wl.LaunchIn(target=target), self.users[name], self.db)["url"]
        return jwt.decode(url.split("?t=")[1], secret or self.sso1, algorithms=["HS256"], options={"verify_aud": False})


# ── 1. the roster switch ─────────────────────────────────────────────────────

class RosterSwitchTests(Fixture):
    def switch(self, user="adm", **body):
        return wl.set_roster_sync(wl.RosterSyncIn(**body), self.users[user], self.db)

    def audits(self):
        return list(self.db.scalars(select(AuditLog).where(AuditLog.action == "wms_roster_enabled").order_by(AuditLog.id)).all())

    def test_off_by_default_the_snapshot_has_no_roster_key(self):
        self.assertIs(settings_store.DEFAULTS["wms_roster_enabled"], False)
        self.assertFalse(dl.roster_enabled(self.db))
        snap = self.snap()
        self.assertNotIn("roster", snap)
        self.assertFalse(dl.summary(snap)["roster_sent"])
        self.assertNotIn("Ahmed", json.dumps(snap, ensure_ascii=False))       # no names at all
        state = wl.get_roster_sync(self.users["adm"], self.db)
        self.assertEqual((state["enabled"], state["default"], state["confirmed_by"]), (False, False, None))
        self.assertEqual({c["code"] for c in state["required_confirmations"]}, {"vvt_updated", "employees_informed"})

    def test_switch_on_only_with_both_confirmations_by_an_admin(self):
        off = self.snap()["version"]
        self.assertIn("管理员", self.refused(lambda: self.switch("od", enabled=True, vvt_updated=True, employees_informed=True)))
        self.assertEqual(wl.get_roster_sync(self.users["od"], self.db)["enabled"], False)            # the director may read it
        self.refused(wl.get_roster_sync, self.users["w"], self.db)
        detail = self.refused(lambda: self.switch(enabled=True), status=422)
        self.assertIn("处理活动记录", detail)
        self.assertIn("员工已被告知", detail)
        detail = self.refused(lambda: self.switch(enabled=True, vvt_updated=True), status=422)
        self.assertNotIn("处理活动记录", detail)
        self.assertIn("员工已被告知", detail)
        self.refused(lambda: self.switch(enabled=True, employees_informed=True, vvt_updated=False), status=422)
        with self.assertRaises(ValidationError):                                                     # JSON true only
            wl.RosterSyncIn(enabled=True, vvt_updated="true", employees_informed=1)
        self.assertFalse(dl.roster_enabled(self.db))
        self.assertNotIn("roster", self.snap())
        self.assertEqual(self.audits(), [])
        # both confirmed → on: stored with who / when, audited, the roster goes out
        state = self.switch(enabled=True, vvt_updated=True, employees_informed=True)
        self.assertEqual((state["enabled"], state["confirmed_by"], state["changed_by"], state["confirmations"]),
                         (True, "系统管理员", "系统管理员", {"vvt_updated": True, "employees_informed": True}))
        self.assertTrue(state["confirmed_at"].endswith("Z") and state["changed_at"].endswith("Z"))
        stored = json.loads(self.db.get(SystemSetting, "wms_roster_confirmation").value)
        self.assertEqual((stored["vvt_updated"], stored["employees_informed"], stored["confirmed_by"]), (True, True, "系统管理员"))
        self.assertEqual(json.loads(self.db.get(SystemSetting, "wms_roster_enabled").value), True)
        snap = self.snap()
        self.assertEqual(snap["roster"], [{"emp_no": "E1", "display_name": "Ahmed K.", "hr_user_id": self.users["w"].id, "role": "worker"}])
        self.assertNotEqual(snap["version"], off)
        self.assertTrue(dl.summary(snap)["roster_sent"])
        audits = self.audits()
        self.assertEqual(len(audits), 1)
        self.assertIn("关 → 开", audits[0].detail)
        self.assertIn("处理活动记录", audits[0].detail)
        self.switch(enabled=True, vvt_updated=True, employees_informed=True)                         # again: nothing new
        self.assertEqual(len(self.audits()), 1)
        # off needs no confirmation; the key goes away again, the last switch-on stays on record
        state = self.switch(enabled=False)
        self.assertEqual((state["enabled"], state["confirmed_by"]), (False, "系统管理员"))
        self.assertNotIn("roster", self.snap())
        self.assertEqual(self.snap()["version"], off)
        self.assertIn("开 → 关", self.audits()[-1].detail)

    def test_the_downlink_answer_follows_the_switch(self):
        def pull():
            return json.loads(wd.downlink(x_api_key=self.key1, if_none_match=None, db=self.db).body)

        self.assertNotIn("roster", pull())
        self.switch(enabled=True, vvt_updated=True, employees_informed=True)
        self.assertEqual([r["emp_no"] for r in pull()["roster"]], ["E1"])

    def test_system_settings_cannot_switch_it(self):
        adm = self.users["adm"]
        for body in ({"wms_roster_enabled": True}, {"wms_roster_enabled": False}, {"company_name": "Neu GmbH", "wms_roster_enabled": True}):
            detail = self.refused(admin_api.update_system_config, body, adm, self.db, status=400)
            self.assertIn("人员名单", detail)
        self.assertFalse(dl.roster_enabled(self.db))
        self.assertIsNone(self.db.get(SystemSetting, "wms_roster_enabled"))
        self.assertIsNone(self.db.get(SystemSetting, "company_name"))                                # nothing of the body saved
        with self.assertRaises(ValueError):
            settings_store.validate({"wms_roster_enabled": True})
        self.assertEqual(settings_store.validate({"wms_roster_enabled": True}, allow_guarded=True), {"wms_roster_enabled": True})
        self.assertIs(admin_api.get_system_config(adm, self.db)["wms_roster_enabled"], False)       # shown, read-only there

    def test_only_a_stored_true_is_on(self):
        for raw in ('"true"', "1", '"yes"', "null", "not json"):
            row = self.db.get(SystemSetting, "wms_roster_enabled")
            if row is None:
                self.db.add(SystemSetting(key="wms_roster_enabled", value=raw, updated_by="x"))
            else:
                row.value = raw
            self.db.commit()
            self.assertFalse(dl.roster_enabled(self.db), raw)
            self.assertNotIn("roster", self.snap(), raw)

    def test_routes(self):
        from fastapi.routing import iter_route_contexts
        from backend.main import app
        have = {(m, r.path) for r in iter_route_contexts(app.routes) for m in r.methods or ()}
        self.assertIn(("GET", "/api/v1/wms/roster-sync"), have)
        self.assertIn(("PUT", "/api/v1/wms/roster-sync"), have)


# ── 2. a team leader without an employee record ──────────────────────────────

class TeamLeaderWithoutEmployeeTests(Fixture):
    def test_no_access_and_a_clear_403_on_launch(self):
        inst = self.db.get(WmsInstance, self.inst1["id"])
        tl = self.users["tl"]
        self.assertEqual(wms_sso.access_for(self.db, tl, inst), (None, None))
        for target in ("pda", "console"):
            self.assertEqual(self.refused(wl.launch, self.inst1["id"], wl.LaunchIn(target=target), tl, self.db), TL_MESSAGE)
        self.assertEqual(wl.my_wms_links(tl, self.db), [])
        # an explicit 'worker' override does not help either (the WMS would refuse the PDA sign-on)
        self.db.add(WmsUserLink(instance_id=inst.id, user_id=tl.id, role="worker"))
        self.db.commit()
        self.assertEqual(wms_sso.access_for(self.db, tl, inst), (None, None))
        # an inactive record, or one without an emp_no, is no record
        emp = Employee(emp_no="E7", name="Tina Lead", status="terminated", source_type="own", user_id=tl.id)
        self.db.add(emp)
        self.db.commit()
        self.assertEqual(self.refused(wl.launch, self.inst1["id"], wl.LaunchIn(target="pda"), tl, self.db), TL_MESSAGE)
        emp.status, emp.emp_no = "active", " "
        self.db.commit()
        self.assertIsNone(wms_sso.access_for(self.db, tl, inst)[0])
        # linked: the PDA as the person of the record
        emp.emp_no = "E7"
        self.db.commit()
        self.assertEqual(wms_sso.access_for(self.db, tl, inst), ("worker", None))
        claims = self.claims("tl")
        self.assertEqual((claims["role"], claims["employee_no"], claims["username"]), ("worker", "E7", "E7"))

    def test_without_the_override_too(self):
        tl = self.users["tl"]
        self.db.add(Employee(emp_no="E7", name="Tina Lead", status="active", source_type="own", user_id=tl.id))
        self.db.commit()
        self.assertEqual(wms_sso.access_for(self.db, tl, self.db.get(WmsInstance, self.inst1["id"])), ("worker", None))
        self.assertIsNone(wms_sso.access_for(self.db, tl, self.db.get(WmsInstance, self.inst2["id"]))[0])   # not their site
        # another site and no access: the generic answer, not the employee one
        detail = self.refused(wl.launch, self.inst2["id"], wl.LaunchIn(target="pda"), tl, self.db)
        self.assertNotEqual(detail, TL_MESSAGE)


# ── 3. hr_jobs only in labour / hub ──────────────────────────────────────────

class HrJobsKeyTests(Fixture):
    def test_absent_outside_labour_and_hub(self):
        self.assertEqual([j["ref"] for j in self.snap()["hr_jobs"]], ["hr:JOB-HR1"])
        sent = self.snap()["version"]
        self.hr1.status = "done"
        self.db.commit()
        self.assertEqual(self.snap()["hr_jobs"], [])                   # labour, nothing open: [] (the WMS cancels its tasks)
        self.hr1.status = "open"
        for mode in ("none", "stock"):
            self.w1.wms_mode = mode
            self.db.commit()
            snap = self.snap()
            self.assertNotIn("hr_jobs", snap, mode)                    # not [] — the WMS leaves its tasks alone
            self.assertNotEqual(snap["version"], sent)
        self.w1.wms_mode = "labour"
        self.db.commit()
        self.assertEqual(self.snap()["version"], sent)


# ── 4. hr: refs only from the paired WMS ─────────────────────────────────────

class HrRefSourceTests(Fixture):
    def other_source(self, warehouse="W1"):
        key = operations._new_key()
        self.db.add(IngestSource(name="Entlade-App", system="generic", key_prefix=key[:10], key_hash=operations._hash_key(key),
                                 scopes="ops:write", default_warehouse=warehouse, enabled=True, total_received=0))
        self.db.commit()
        return key

    def push(self, key, *rows):
        return wj.ingest_jobs({"jobs": list(rows)}, key, self.db)

    @staticmethod
    def task(job_no, **kw):
        return {"external_ref": f"hr:{job_no}", "op_code": "WMS_TASK", "title": "仓内作业", "status": "done", "done_qty": 9, **kw}

    def unchanged(self, job):
        self.db.expire_all()
        row = self.db.get(WorkJob, job.id)
        self.assertEqual((row.status, float(row.done_qty or 0), row.finished_at), ("open", 0.0, None))

    def assert_missing(self, out, job_no):
        self.assertEqual((out["created"], out["updated"], out["closed"]), (0, 0, 0))
        self.assertEqual(out["notes"], [{"external_ref": f"hr:{job_no}", "job_no": None,
                                         "notes": [f"HR 里没有作业 {job_no}：hr: 引用只能指向 HR 建的作业，没有新建"]}])

    def test_another_ops_source_of_the_warehouse_cannot_close_an_hr_job(self):
        self.assert_missing(self.push(self.other_source(), self.task("JOB-HR1")), "JOB-HR1")
        self.unchanged(self.hr1)

    def test_not_in_a_mode_that_gets_hr_jobs(self):
        for mode in ("none", "stock"):
            self.w1.wms_mode = mode
            self.db.commit()
            self.assert_missing(self.push(self.key1, self.task("JOB-HR1")), "JOB-HR1")
            self.unchanged(self.hr1)

    def test_an_inactive_or_moved_instance_is_not_the_paired_wms(self):
        inst = self.db.get(WmsInstance, self.inst1["id"])
        inst.active = False                     # the source itself still enabled (e.g. stopped directly in the table)
        self.db.commit()
        self.assert_missing(self.push(self.key1, self.task("JOB-HR1")), "JOB-HR1")
        inst.active, inst.warehouse_code = True, "W2"
        self.db.commit()
        self.assert_missing(self.push(self.key1, self.task("JOB-HR1")), "JOB-HR1")
        self.unchanged(self.hr1)

    def test_a_job_of_another_warehouse_reads_exactly_like_an_unknown_one(self):
        self.assert_missing(self.push(self.key1, self.task("JOB-W2")), "JOB-W2")
        self.assert_missing(self.push(self.key1, self.task("JOB-NOPE")), "JOB-NOPE")
        self.unchanged(self.w2job)

    def test_the_paired_wms_still_closes_its_hr_job(self):
        self.assertEqual(self.push(self.key1, self.task("JOB-HR1")), {"created": 0, "updated": 1, "closed": 1})
        self.db.expire_all()
        self.assertEqual(self.db.get(WorkJob, self.hr1.id).status, "done")


# ── 5. / 6. what the sign-on token says about the person ─────────────────────

class SignOnNameTests(Fixture):
    def set_policy(self, policy):
        wd.set_roster_name_policy(wd.RosterNamePolicyIn(policy=policy), self.users["adm"], self.db)

    def test_username_is_the_emp_no_or_hr_id_never_the_login_name(self):
        adm_ref = f"hr{self.users['adm'].id}"
        worker, admin = self.claims("w"), self.claims("adm", "console")
        self.assertEqual((worker["username"], worker["employee_no"], worker["name"]), ("E1", "E1", "Ahmed K."))
        self.assertEqual((admin["username"], admin["employee_no"]), (adm_ref, ""))
        for c in (worker, admin):
            self.assertNotIn(".login", json.dumps(c, ensure_ascii=False))
        # a client account (OMS portal) keeps its own account name
        kunde = self.users["kunde"]
        self.db.add(WmsUserLink(instance_id=self.inst1["id"], user_id=kunde.id, role="client", client_code="OWN-A"))
        self.db.commit()
        client = self.claims("kunde", "oms")
        self.assertEqual((client["username"], client["name"]), ("kunde.login", "Kunde A Einkauf"))

    def test_short_name_is_for_person_names_only(self):
        adm = self.users["adm"]
        self.assertEqual(dl.sso_display_name(self.db, adm, None), "系统管理员")       # not 「统管理员 系.」
        self.assertEqual(self.claims("adm", "console")["name"], "系统管理员")
        self.assertEqual(dl.sso_display_name(self.db, self.users["w"], self.e1), "Ahmed K.")
        chinese = Employee(emp_no="E8", name="王小明", status="active", source_type="own")
        self.assertEqual(dl.sso_display_name(self.db, adm, chinese), "小明 王.")         # a person's name: still shortened
        adm.display_name = ""
        self.assertEqual(dl.sso_display_name(self.db, adm, None), f"hr{adm.id}")
        adm.display_name = "系统管理员"
        self.set_policy("emp_no")
        self.assertEqual(dl.sso_display_name(self.db, adm, None), f"hr{adm.id}")         # never the login name
        self.assertEqual(self.claims("adm", "console")["name"], f"hr{adm.id}")
        self.assertEqual(self.claims("w")["name"], "E1")

    def test_an_office_account_with_a_person_name_is_shortened_too(self):
        """A manager's account without an employee record carries the person's own name: it follows the short policy
        like a worker's (data minimisation), while a single token such as 「系统管理员」 stays as it is."""
        adm = self.users["adm"]
        adm.display_name = "Wanda Manager"
        self.assertEqual(dl.sso_display_name(self.db, adm, None), "Wanda M.")
        adm.display_name = "  Hans   Peter  Müller "
        self.assertEqual(dl.sso_display_name(self.db, adm, None), "Hans M.")
        adm.display_name = "系统管理员"
        self.assertEqual(dl.sso_display_name(self.db, adm, None), "系统管理员")


# ── 7. /mine carries no sign-on links; no-store ──────────────────────────────

class MineNoLinksTests(Fixture):
    def client_as(self, name):
        app = FastAPI()
        app.include_router(wl.router)
        uid = self.users[name].id

        def db_dep():
            session = self.Session()
            try:
                yield session
            finally:
                session.close()

        def user_dep(db: Session = Depends(get_db)):
            return db.get(User, uid)

        app.dependency_overrides[get_db] = db_dep
        app.dependency_overrides[get_current_user] = user_dep
        client = TestClient(app)
        self.addCleanup(client.close)
        return client

    def test_mine_lists_sites_only(self):
        rows = wl.my_wms_links(self.users["w"], self.db)
        self.assertEqual(rows, [{"instance_id": self.inst1["id"], "warehouse_code": "W1", "warehouse_name": "Essen", "wms_role": "worker",
                                 "here_today": True, "can_pda": True, "can_console": False}])

    def test_no_store_on_mine_and_launch_and_the_link_only_from_launch(self):
        client = self.client_as("w")
        mine = client.get("/api/v1/wms-links/mine")
        self.assertEqual(mine.status_code, 200, mine.text)
        self.assertEqual(mine.headers.get("cache-control"), "no-store")
        self.assertNotIn("sso?t=", mine.text)
        self.assertNotIn("url", mine.text)
        site = mine.json()[0]
        launch = client.post(f"/api/v1/wms/instances/{site['instance_id']}/launch", json={"target": "pda"})
        self.assertEqual(launch.status_code, 200, launch.text)
        self.assertEqual(launch.headers.get("cache-control"), "no-store")
        token = launch.json()["url"].split("?t=")[1]
        self.assertEqual(jwt.decode(token, self.sso1, algorithms=["HS256"], audience="w1")["target"], "pda")

    def test_a_secret_that_cannot_be_used_is_a_503_not_a_crash(self):
        inst = self.db.get(WmsInstance, self.inst1["id"])
        inst.secret_cipher = "not-a-fernet-token"
        self.db.commit()
        self.assertIn("单点登录", self.refused(wl.launch, inst.id, wl.LaunchIn(target="pda"), self.users["w"], self.db, status=503))


if __name__ == "__main__":
    unittest.main()
