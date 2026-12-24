"""Phase 2 (docs/HR与WMS仓库打通方案.md 4.1 / 4.3, contract R1 + R5): the downlink snapshot carries the warehouse's
roster — who may work there today by the rule of the qualification snapshot (home + secondary warehouses + an active
placement covering today) plus the team leaders whose site scope includes the warehouse (role supervisor) — with a
display name by the setting wms_roster_name_policy (short 「Ahmed K.」 by default, or only the emp_no), the HR user id of
an active account, and nothing else about the person. A change of the roster or of the setting changes the version.
The roster is only sent while wms_roster_enabled is on (default off, test_wms_phase2_fixes): setUp switches it on with
the confirmations, as an admin does. GET /api/v1/wms-links/mine lists the WMS a person may enter today (the single
sign-on rule) — without sign-on links: the card asks POST …/launch on the click. Single sign-on carries the same display
name as the roster (an account without an employee record: its display name as it is, or hr{id})."""
import json
import os
import unittest
from datetime import timedelta
from unittest import mock

import jwt
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.domain import CustomerContract, StaffScopeAssignment, WorkAssignment, WorkPackage
from backend.models.employee import Employee
from backend.models.finance import Customer
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.models.wms_link import WmsInstance, WmsUserLink
from backend.routers import admin as admin_api
from backend.routers import wms_downlink as wd
from backend.routers import wms_links as wl
from backend.services import settings_store
from backend.services import wms_downlink as dl
from backend.services.access import business_date
from backend.tests.test_wms_pairing import SECRET, decode, fake_request

ROSTER_KEYS = {"emp_no", "display_name", "hr_user_id", "role"}
def keep_settings():
    """The process-wide settings cache as it was (other tests may rely on it)."""
    return dict(settings_store._cache), dict(settings_store._meta), settings_store._loaded


def restore_settings(saved):
    cache, meta, loaded = saved
    with settings_store._lock:
        settings_store._cache.clear()
        settings_store._cache.update(cache)
        settings_store._meta.update(meta)
        settings_store._loaded = loaded
        settings_store._apply_side_effects()


PRIVATE = ("Khan", "Ali", "Leih", "Yilmaz", "Hauptstr", "DE89370400440532013000", "+49 170", "ahmed@example.com", "12/345/67890")


class RosterDownlinkTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        db = self.db = sessionmaker(bind=self.engine)()
        self.env = mock.patch.dict(os.environ, {"PUBLIC_URL": "", "APP_URL": ""})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(restore_settings, keep_settings())
        settings_store.load(db)                     # this test's database (empty: defaults) in the process cache
        self.today = business_date()
        self.start = self.today - timedelta(days=60)
        db.add_all([Warehouse(code="W1", name="Essen", zone="鲁尔东", wms_mode="labour"),
                    Warehouse(code="W2", name="Dortmund", zone="鲁尔东", wms_mode="hub")])
        self.users = {}
        for name, role, active in (("adm", "admin", True), ("w_home", "worker", True), ("w_placed", "worker", True),
                                   ("w_off", "worker", False), ("w_other", "worker", True), ("tl", "team_leader", True),
                                   ("tl2", "team_leader", True), ("wm", "warehouse_manager", True), ("od", "operations_director", True)):
            self.users[name] = User(username=name, password_hash="x", display_name=f"{name} Full Name", role=role, is_active=active)
        db.add_all(self.users.values())
        db.flush()
        u = self.users
        self.emps = {
            "E1": Employee(emp_no="E1", name="Ahmed Ali Khan", status="active", source_type="own", primary_warehouse="W1",
                           user_id=u["w_home"].id, address="Hauptstr. 1, 45127 Essen", iban="DE89370400440532013000",
                           phone="+49 170 1234567", email="ahmed@example.com", tax_id="12/345/67890"),
            "E2": Employee(emp_no="E2", name="Bernd Leih", status="active", source_type="own", primary_warehouse="W2", user_id=u["w_placed"].id),
            "E3": Employee(emp_no="E3", name="Cem Yilmaz", status="active", source_type="own", primary_warehouse="W2",
                           secondary_warehouses='["W1"]'),
            "E4": Employee(emp_no="E4", name="Dana Ende", status="active", source_type="own", primary_warehouse="W2"),
            "E5": Employee(emp_no="E5", name="Eva Andere", status="active", source_type="own", primary_warehouse="W2", user_id=u["w_other"].id),
            "E6": Employee(emp_no="E6", name="Fritz Weg", status="terminated", source_type="own", primary_warehouse="W1"),
            "E7": Employee(emp_no="E7", name="Tina Lead", status="active", source_type="own", primary_warehouse="W2", user_id=u["tl"].id),
            "E8": Employee(emp_no="E8", name="Gerd Inaktiv", status="active", source_type="own", primary_warehouse="W1", user_id=u["w_off"].id),
            "E9": Employee(emp_no="E9", name="Wanda Manager", status="active", source_type="own", primary_warehouse="W2", user_id=u["wm"].id),
            "E10": Employee(emp_no="E10", name="Theo Zwei", status="active", source_type="own", primary_warehouse="W2", user_id=u["tl2"].id),
        }
        db.add_all(self.emps.values())
        db.flush()
        self.pkg1 = self.package("WP-W1", "W1")
        self.pkg2 = self.package("WP-W2", "W2")
        self.placed = self.place("E2", self.pkg1)                                                    # placed at W1 today
        self.place("E4", self.pkg1, until=self.today - timedelta(days=1))                          # ended yesterday
        db.add_all([
            StaffScopeAssignment(user_id=u["tl"].id, staff_role="team_leader", scope_type="work_package", work_package_id=self.pkg1.id,
                                 effective_from=self.start, status="active"),
            StaffScopeAssignment(user_id=u["tl2"].id, staff_role="team_leader", scope_type="work_package", work_package_id=self.pkg2.id,
                                 effective_from=self.start, status="active"),
            StaffScopeAssignment(user_id=u["wm"].id, staff_role="warehouse_manager", scope_type="warehouse", warehouse_code="W2",
                                 effective_from=self.start, status="active"),
        ])
        db.commit()
        self.inst1 = wl.create_instance(wl.InstanceIn(name="Kunde A Essen", warehouse_code="W1", base_url="https://wms.example.com",
                                                      tenant_slug="w1", secret=SECRET), u["adm"], db)
        self.inst2 = wl.create_instance(wl.InstanceIn(name="Kunde B Dortmund", warehouse_code="W2", base_url="https://wms.example.com",
                                                      tenant_slug="w2", secret=SECRET), u["adm"], db)
        paired = decode(wl.pairing_code(self.inst1["id"], fake_request(), u["adm"], db)["code"])   # rotates the SSO secret
        self.key1, self.sso1 = paired["ingest_key"], paired["sso_secret"]
        # the roster data flow is off by default (6.6): switched on with both confirmations, as an admin does
        wl.set_roster_sync(wl.RosterSyncIn(enabled=True, vvt_updated=True, employees_informed=True), u["adm"], db)

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    # ── helpers ──
    def package(self, no, wh):
        db = self.db
        customer = Customer(name=f"Kunde {no}")
        db.add(customer)
        db.flush()
        contract = CustomerContract(contract_no=f"C-{no}", customer_id=customer.id, title=no, delivery_model="werkvertrag", effective_from=self.start)
        db.add(contract)
        db.flush()
        pkg = WorkPackage(package_no=no, customer_contract_id=contract.id, customer_id=customer.id, warehouse_code=wh, name=f"Paket {no}",
                          delivery_model="werkvertrag", effective_from=self.start, status="active")
        db.add(pkg)
        db.flush()
        return pkg

    def place(self, emp_no, pkg, until=None):
        row = WorkAssignment(employee_id=self.emps[emp_no].id, work_package_id=pkg.id, warehouse_code=pkg.warehouse_code,
                             effective_from=self.start, effective_until=until, status="active")
        self.db.add(row)
        self.db.commit()
        return row

    def snap(self, inst=None):
        return dl.build_snapshot(self.db, self.db.get(WmsInstance, (inst or self.inst1)["id"]))

    def roster(self, inst=None):
        return {r["emp_no"]: r for r in self.snap(inst)["roster"]}

    def pull(self, etag=None):
        resp = wd.downlink(x_api_key=self.key1, if_none_match=etag, db=self.db)
        return resp.status_code, (json.loads(resp.body) if resp.status_code == 200 else None), resp.headers.get("etag")

    def set_policy(self, policy, user="adm"):
        return wd.set_roster_name_policy(wd.RosterNamePolicyIn(policy=policy), self.users[user], self.db)

    # ── R1: who is on the roster ──
    def test_roster_follows_the_qualification_rule_plus_supervisors(self):
        snap = self.snap()
        roster = {r["emp_no"]: r for r in snap["roster"]}
        # home (E1, E8), placed today (E2), secondary warehouse (E3), team leader of a package here (E7 → supervisor);
        # not: placement ended yesterday (E4), other warehouse only (E5), left the company (E6), other team leader (E10)
        self.assertEqual(set(roster), {"E1", "E2", "E3", "E7", "E8"})
        self.assertEqual([r["emp_no"] for r in snap["roster"]], sorted(roster))               # sorted by emp_no
        self.assertEqual({k for k, r in roster.items() if r["role"] == "worker"}, set(snap["qualifications"]))  # same rule
        self.assertEqual(roster["E7"]["role"], "supervisor")
        self.assertEqual({r["role"] for k, r in roster.items() if k != "E7"}, {"worker"})
        # HR user id only for an active account
        self.assertEqual((roster["E1"]["hr_user_id"], roster["E2"]["hr_user_id"], roster["E3"]["hr_user_id"], roster["E8"]["hr_user_id"]),
                         (self.users["w_home"].id, self.users["w_placed"].id, None, None))
        self.assertEqual(roster["E7"]["hr_user_id"], self.users["tl"].id)
        # the other warehouse: its own people; E7 works there as home staff (worker), E10 leads there (supervisor)
        other = self.roster(self.inst2)
        self.assertEqual(set(other), {"E2", "E3", "E4", "E5", "E7", "E9", "E10"})
        self.assertEqual((other["E7"]["role"], other["E10"]["role"]), ("worker", "supervisor"))
        self.assertEqual(dl.summary(snap)["roster"], 5)
        self.assertEqual(dl.summary(snap)["supervisors"], 1)

    def test_placement_dates_and_an_inactive_leader_decide(self):
        self.placed.effective_from = self.today + timedelta(days=1)          # starts tomorrow
        self.db.commit()
        self.assertNotIn("E2", self.roster())
        self.placed.effective_from, self.placed.status = self.start, "cancelled"
        self.db.commit()
        self.assertNotIn("E2", self.roster())
        self.users["tl"].is_active = False                                    # deactivated team leader: off the roster
        self.db.commit()
        self.assertNotIn("E7", self.roster())

    # ── R1: the display name ──
    def test_name_policy_short_by_default_and_emp_no_by_setting(self):
        roster = self.roster()
        self.assertEqual((roster["E1"]["display_name"], roster["E2"]["display_name"], roster["E7"]["display_name"]),
                         ("Ahmed K.", "Bernd L.", "Tina L."))
        view = wd.get_roster_name_policy(self.users["adm"], self.db)
        self.assertEqual((view["policy"], view["default"]), ("short", "short"))
        with self.assertRaises(HTTPException) as ctx:
            self.set_policy("emp_no", user="od")                              # reads it, cannot change it
        self.assertEqual(ctx.exception.status_code, 403)
        with self.assertRaises(HTTPException):
            wd.get_roster_name_policy(self.users["w_home"], self.db)
        with self.assertRaises(ValidationError):
            wd.RosterNamePolicyIn(policy="full")
        self.assertEqual(self.set_policy("emp_no")["policy"], "emp_no")
        self.assertEqual({k: r["display_name"] for k, r in self.roster().items()}, {k: k for k in ("E1", "E2", "E3", "E7", "E8")})
        # the same setting through 系统设置 (admin system-config), and back
        self.assertEqual(settings_store.get("wms_roster_name_policy"), "emp_no")
        with self.assertRaises(HTTPException) as ctx:
            admin_api.update_system_config({"wms_roster_name_policy": "full"}, self.users["adm"], self.db)
        self.assertEqual(ctx.exception.status_code, 400)
        admin_api.update_system_config({"wms_roster_name_policy": "short"}, self.users["adm"], self.db)
        self.assertEqual(self.roster()["E1"]["display_name"], "Ahmed K.")
        self.assertEqual(dl.roster_name_policy(self.db), "short")

    def test_short_name_rules(self):
        cases = {"Ahmed Ali Khan": "Ahmed K.", "Khan, Ahmed": "Ahmed K.", "  anna   schmidt ": "anna S.", "Jan van der Berg": "Jan B.",
                 "Mohammed": "Mohammed", "王小明": "小明 王.", "Özlem Çelik": "Özlem Ç.", "": "", None: ""}
        for raw, expected in cases.items():
            self.assertEqual(dl.short_name(raw), expected, raw)

    def test_single_sign_on_carries_the_same_name(self):
        inst = self.db.get(WmsInstance, self.inst1["id"])

        def claims(user):
            url = wl.launch_url(self.db, self.users[user], inst, "pda")
            return jwt.decode(url.split("?t=")[1], self.sso1, algorithms=["HS256"], audience="w1")

        self.assertEqual((claims("w_home")["name"], claims("w_home")["employee_no"], claims("w_home")["username"]),
                         ("Ahmed K.", "E1", "E1"))                    # named by emp_no, never the HR login name
        adm_ref = f"hr{self.users['adm'].id}"
        # no employee record: a 「First Last」 display name is shortened like a person's (data minimisation; a single
        # token such as 「系统管理员」 stays as it is), named hr{id}
        self.assertEqual((claims("adm")["name"], claims("adm")["username"]), ("adm N.", adm_ref))
        self.set_policy("emp_no")
        self.assertEqual(claims("w_home")["name"], "E1")
        self.assertEqual(claims("adm")["name"], adm_ref)              # no employee record: hr{id}, not the user name
        # a client account (OMS portal) keeps its own account name: it is no worker
        client = User(username="kunde", password_hash="x", display_name="Kunde A Einkauf", role="client")
        self.db.add(client)
        self.db.flush()
        self.db.add(WmsUserLink(instance_id=inst.id, user_id=client.id, role="client", client_code="OWN-A"))
        self.db.commit()
        url = wl.launch_url(self.db, client, inst, "oms")
        client_claims = jwt.decode(url.split("?t=")[1], self.sso1, algorithms=["HS256"], audience="w1")
        self.assertEqual((client_claims["name"], client_claims["username"]), ("Kunde A Einkauf", "kunde"))

    # ── data boundary ──
    def test_roster_carries_no_personal_data(self):
        _, snap, _ = self.pull()
        for row in snap["roster"]:
            self.assertEqual(set(row), ROSTER_KEYS)
        text = json.dumps(snap, ensure_ascii=False)
        for secret in PRIVATE:
            self.assertNotIn(secret, text)
        self.assertNotIn("Full Name", text)                            # never the HR account's display name

    # ── versioning ──
    def test_version_changes_when_the_roster_changes(self):
        status, a, etag = self.pull()
        self.assertEqual(status, 200)
        self.assertEqual(self.pull(etag)[0], 304)                      # unchanged → 304
        self.place("E5", self.pkg1)                                    # a new placement here today
        status, b, etag_b = self.pull(etag)
        self.assertEqual(status, 200)
        self.assertNotEqual(a["version"], b["version"])
        self.assertIn("E5", {r["emp_no"] for r in b["roster"]})
        self.set_policy("emp_no")                                      # the name setting changes every entry
        _, c, _ = self.pull(etag_b)
        self.assertNotEqual(c["version"], b["version"])
        self.set_policy("short")
        self.assertEqual(self.pull()[1]["version"], b["version"])     # same content → same version again
        self.users["tl"].is_active = False                            # a supervisor leaves
        self.db.commit()
        _, d, _ = self.pull()
        self.assertNotEqual(d["version"], b["version"])
        self.assertNotIn("E7", {r["emp_no"] for r in d["roster"]})

    # ── R5: GET /api/v1/wms-links/mine ──
    def test_mine_lists_the_wms_a_person_may_enter_today(self):
        def mine(name):
            return wl.my_wms_links(self.users[name], self.db)

        def token(url, secret=None):
            return jwt.decode(url.split("?t=")[1], secret or self.sso1, algorithms=["HS256"], options={"verify_aud": False})

        def launch(name, inst_id, target="pda"):
            return wl.launch(inst_id, wl.LaunchIn(target=target), self.users[name], self.db)["url"]

        home = mine("w_home")
        self.assertEqual([r["warehouse_code"] for r in home], ["W1"])
        row = home[0]
        self.assertEqual(row, {"instance_id": self.inst1["id"], "warehouse_code": "W1", "warehouse_name": "Essen", "wms_role": "worker",
                               "here_today": True, "can_pda": True, "can_console": False})   # no sign-on links in the list
        url = launch("w_home", row["instance_id"])                    # the card asks for the link on the click
        claims = token(url)
        self.assertEqual((claims["role"], claims["target"], claims["employee_no"], claims["name"]), ("worker", "pda", "E1", "Ahmed K."))
        self.assertTrue(url.startswith("https://wms.example.com/sso?t="))
        # placed at W1 today, home W2: both
        self.assertEqual({r["warehouse_code"] for r in mine("w_placed")}, {"W1", "W2"})
        self.assertEqual({r["warehouse_code"] for r in mine("w_other")}, {"W2"})
        # a team leader: the sites of their package (PDA), not their home warehouse's WMS when not appointed there
        lead = mine("tl")
        self.assertEqual([(r["warehouse_code"], r["wms_role"], r["here_today"]) for r in lead], [("W1", "worker", False)])
        # a warehouse manager: WMS admin of their warehouse, with the console link
        manager = mine("wm")
        self.assertEqual([(r["warehouse_code"], r["wms_role"], r["can_console"]) for r in manager], [("W2", "admin", True)])
        self.assertEqual(token(launch("wm", manager[0]["instance_id"], "console"), SECRET)["target"], "console")
        # no employee record → nothing (also for an admin); a deactivated account → nothing
        self.assertEqual(mine("adm"), [])
        self.assertEqual(mine("w_off"), [])
        # a client override is not a PDA entry; a 'none' override removes the WMS; a stopped WMS disappears
        self.db.add(WmsUserLink(instance_id=self.inst1["id"], user_id=self.users["w_home"].id, role="client", client_code="OWN-A"))
        self.db.commit()
        self.assertEqual(mine("w_home"), [])
        self.db.get(WmsInstance, self.inst2["id"]).active = False
        self.db.commit()
        self.assertEqual({r["warehouse_code"] for r in mine("w_placed")}, {"W1"})

    def test_mine_is_served_under_wms_links(self):
        from fastapi.routing import iter_route_contexts
        from backend.main import app
        paths = {r.path: r for r in iter_route_contexts(app.routes)}
        self.assertIn("/api/v1/wms-links/mine", paths)
        self.assertEqual(paths["/api/v1/wms-links/mine"].endpoint, wl.my_wms_links)


if __name__ == "__main__":
    unittest.main()
