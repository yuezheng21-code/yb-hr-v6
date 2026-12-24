"""Phase 2 (docs/HR与WMS仓库打通方案.md 4.6 / 4.7): 按仓总览 GET /api/v1/warehouses/{code}/overview and the 「仓库作业」
tree GET /api/v1/warehouses/tree.

· overview: only for our site managers (require_site_scope: a manager of another warehouse → 403; workers, clients,
  HR → 403); WMS status (mode, HR 托管, last pull time and version, sync error — its text for admins only), open WMS and
  HR jobs (counts + latest), people placed here today, home staff, who clocked in today; a team leader sees their
  package's jobs and people only.
· tree: 甲方 → 片区 → 仓 from CustomerWarehouseLink within the account's scope; a site shared by two customers appears
  under both; the last group is 自营 / 未挂甲方; per warehouse the mode, the WMS light (green = pulled within 10 min,
  yellow = stale, grey = not opened, red = sync error), people today, open jobs and the caller's WMS role."""
import unittest
from datetime import datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.clock import ClockEvent
from backend.models.domain import CustomerContract, CustomerWarehouseLink, StaffScopeAssignment, WorkAssignment, WorkPackage
from backend.models.employee import Employee
from backend.models.finance import Customer
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.models.wms_link import WmsInstance
from backend.models.work_job import WorkJob, WorkJobMember
from backend.routers import warehouses as wh_api
from backend.services import wms_sso
from backend.services.access import business_date

SECRET = "s" * 40


class WarehouseOverviewTreeTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        db = self.db = sessionmaker(bind=self.engine)()
        self.today = business_date()
        self.start = self.today - timedelta(days=30)
        now = datetime.utcnow()
        db.add_all([Warehouse(code="W1", name="Essen", zone="鲁尔东", wms_mode="labour"),
                    Warehouse(code="W2", name="Dortmund", zone="鲁尔东", wms_mode="hub"),
                    Warehouse(code="W3", name="München", zone="南部", wms_mode="stock"),
                    Warehouse(code="W4", name="Eigenlager", wms_mode="none"),
                    Warehouse(code="W5", name="Alt", zone="南部", status="inactive")])
        self.amazon, self.temu = Customer(name="Amazon"), Customer(name="TEMU")
        db.add_all([self.amazon, self.temu])
        db.flush()
        db.add_all([CustomerWarehouseLink(customer_id=self.amazon.id, warehouse_code="W1"),
                    CustomerWarehouseLink(customer_id=self.amazon.id, warehouse_code="W3"),
                    CustomerWarehouseLink(customer_id=self.temu.id, warehouse_code="W1"),     # shared site
                    CustomerWarehouseLink(customer_id=self.temu.id, warehouse_code="W2")])
        self.users = {}
        for name, role in (("adm", "admin"), ("wm1", "warehouse_manager"), ("rm", "regional_manager"), ("tl", "team_leader"),
                           ("od", "operations_director"), ("w", "worker"), ("hr", "hr"), ("client", "client")):
            self.users[name] = User(username=name, password_hash="x", display_name=name, role=role)
        db.add_all(self.users.values())
        db.flush()
        self.pkg1 = self.package("WP-W1", "W1", self.amazon)
        self.pkg2 = self.package("WP-W2", "W2", self.temu)
        u = self.users
        db.add_all([
            StaffScopeAssignment(user_id=u["wm1"].id, staff_role="warehouse_manager", scope_type="warehouse", warehouse_code="W1",
                                 effective_from=self.start, status="active"),
            StaffScopeAssignment(user_id=u["rm"].id, staff_role="regional_manager", scope_type="region", region_code="南部",
                                 effective_from=self.start, status="active"),
            StaffScopeAssignment(user_id=u["tl"].id, staff_role="team_leader", scope_type="work_package", work_package_id=self.pkg2.id,
                                 effective_from=self.start, status="active"),
        ])
        e = self.emps = {
            "E1": Employee(emp_no="E1", name="Anna Home", status="active", source_type="own", primary_warehouse="W1"),
            "E2": Employee(emp_no="E2", name="Bernd Placed", status="active", source_type="own", primary_warehouse="W2"),
            "E3": Employee(emp_no="E3", name="Cem Second", status="active", source_type="own", primary_warehouse="W2", secondary_warehouses='["W1"]'),
            "E4": Employee(emp_no="E4", name="Dana Ended", status="active", source_type="own", primary_warehouse="W2"),
            "E5": Employee(emp_no="E5", name="Eva Gone", status="terminated", source_type="own", primary_warehouse="W1"),
            "E6": Employee(emp_no="E6", name="Fritz Team", status="active", source_type="own", primary_warehouse="W2"),
        }
        db.add_all(e.values())
        db.flush()
        db.add_all([
            WorkAssignment(employee_id=e["E2"].id, work_package_id=self.pkg1.id, warehouse_code="W1", effective_from=self.start, status="active"),
            WorkAssignment(employee_id=e["E4"].id, work_package_id=self.pkg1.id, warehouse_code="W1", effective_from=self.start,
                           effective_until=self.today - timedelta(days=1), status="active"),
            WorkAssignment(employee_id=e["E6"].id, work_package_id=self.pkg2.id, warehouse_code="W2", effective_from=self.start, status="active"),
            ClockEvent(employee_id=e["E1"].id, emp_name="Anna Home", work_date=self.today, clock_type="in", clock_time="06:01:00", warehouse_code="W1"),
            ClockEvent(employee_id=e["E2"].id, emp_name="Bernd Placed", work_date=self.today, clock_type="in", clock_time="06:05:00", warehouse_code="W1"),
            ClockEvent(employee_id=e["E2"].id, emp_name="Bernd Placed", work_date=self.today, clock_type="out", clock_time="10:00:00", warehouse_code="W1"),
            ClockEvent(employee_id=e["E3"].id, emp_name="Cem Second", work_date=self.today - timedelta(days=1), clock_type="in",
                       clock_time="06:00:00", warehouse_code="W1"),                                                 # yesterday
        ])
        self.inst1 = self.instance("W1", pulled=now - timedelta(minutes=2), version="v-w1", managed=True)      # green
        self.inst2 = self.instance("W2", pulled=now - timedelta(minutes=30), version="v-w2")                    # yellow
        self.inst3 = self.instance("W3", pulled=now - timedelta(minutes=1), version="v-w3",
                                   error="连不上 WMS「Süd」（https://wms-sued.example.com，ConnectError）")        # red
        db.flush()
        self.job_hr = self.job("JOB-HR1", "W1", "Sonderaktion", members=[e["E1"]])
        self.job_wms = self.job("JOB-WMS1", "W1", "收货（LX 工单）", source="wms", external_ref="wms:W1:inbound:4")
        self.job("JOB-DONE", "W1", "fertig", status="done")
        self.job("JOB-W2A", "W2", "Team job", work_package_id=self.pkg2.id, members=[e["E6"]])
        self.job("JOB-W2B", "W2", "Fremder Auftrag")                                                          # no package
        db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    # ── helpers ──
    def package(self, no, wh, customer):
        contract = CustomerContract(contract_no=f"C-{no}", customer_id=customer.id, title=no, delivery_model="werkvertrag", effective_from=self.start)
        self.db.add(contract)
        self.db.flush()
        pkg = WorkPackage(package_no=no, customer_contract_id=contract.id, customer_id=customer.id, warehouse_code=wh, name=no,
                          delivery_model="werkvertrag", effective_from=self.start, status="active")
        self.db.add(pkg)
        self.db.flush()
        return pkg

    def instance(self, code, pulled=None, version=None, error=None, managed=False):
        inst = WmsInstance(name=f"WMS {code}", warehouse_code=code, base_url="https://wms.example.com", tenant_slug=code.lower(),
                           secret_cipher=wms_sso.encrypt_secret(SECRET), active=True, downlink_pulled_at=pulled, downlink_version=version,
                           last_sync_error=error, last_sync_at=datetime.utcnow() if managed else None)
        self.db.add(inst)
        return inst

    def job(self, job_no, wh, title, status="open", members=(), source="manual", **kw):
        row = WorkJob(job_no=job_no, warehouse_code=wh, title=title, status=status, source=source, **kw)
        self.db.add(row)
        self.db.flush()
        for emp in members:
            self.db.add(WorkJobMember(job_id=row.id, employee_id=emp.id))
        return row

    def overview(self, code, user="adm"):
        return wh_api.warehouse_overview(code, self.users[user], self.db)

    def tree(self, user="adm", include_inactive=False):
        return wh_api.warehouse_tree(include_inactive, self.users[user], self.db)

    def refused(self, fn, *args, status=403):
        with self.assertRaises(HTTPException) as ctx:
            fn(*args)
        self.assertEqual(ctx.exception.status_code, status, ctx.exception.detail)

    @staticmethod
    def layout(tree):
        return [(g["name"], [(z["label"], [w["code"] for w in z["warehouses"]]) for z in g["zones"]]) for g in tree["groups"]]

    # ── 4.6 overview ──
    def test_overview_shows_wms_jobs_and_people_of_the_site(self):
        o = self.overview("W1")
        self.assertEqual((o["warehouse"]["code"], o["warehouse"]["wms_mode"], o["warehouse"]["wms_mode_label"]), ("W1", "labour", "只记作业"))
        self.assertEqual([c["name"] for c in o["customers"]], ["Amazon", "TEMU"])
        wms = o["wms"]
        self.assertEqual((wms["light"], wms["mode"], wms["opened"], wms["instance_id"], wms["last_pull_version"], wms["sync_error"]),
                         ("green", "labour", True, self.inst1.id, "v-w1", None))
        self.assertTrue(wms["last_pull_at"].endswith("Z"))
        self.assertEqual((wms["my_wms_role"], wms["hr_jobs_sent"]), ("admin", True))
        jobs = o["jobs"]
        self.assertEqual((jobs["wms_open"], jobs["hr_open"]), (1, 1))
        self.assertEqual([(j["job_no"], j["wms_ref"], j["people"]) for j in jobs["hr"]], [("JOB-HR1", "hr:JOB-HR1", 1)])
        self.assertEqual([(j["job_no"], j["wms_ref"]) for j in jobs["wms"]], [("JOB-WMS1", None)])
        people = o["people"]
        self.assertEqual([(p["emp_no"], p["packages"], p["home"]) for p in people["placed_today"]], [("E2", ["WP-W1"], False)])
        self.assertEqual([(p["emp_no"], p["secondary"]) for p in people["home"]], [("E1", False), ("E3", True)])
        self.assertEqual([(p["emp_no"], p["first_in"], p["on_site"]) for p in people["clocked_in_today"]],
                         [("E1", "06:01:00", True), ("E2", "06:05:00", False)])
        self.assertEqual((people["today"], people["on_site_now"]), (3, 1))
        self.assertEqual(set(people["home"][0]), {"employee_id", "emp_no", "name", "secondary"})       # no personnel data
        self.assertEqual(o["dispatch_path"], "/site-dispatch?warehouse=W1")
        # by id as well
        warehouse_id = self.db.query(Warehouse).filter_by(code="W1").one().id
        self.assertEqual(self.overview(str(warehouse_id))["warehouse"]["code"], "W1")

    def test_overview_is_limited_to_the_site_scope(self):
        self.assertEqual(self.overview("W1", "wm1")["warehouse"]["code"], "W1")
        self.refused(self.overview, "W2", "wm1")                       # a manager of another warehouse
        self.refused(self.overview, "W1", "rm")                        # region 南部 only
        self.assertEqual(self.overview("W3", "rm")["wms"]["light"], "red")
        for user in ("w", "client", "hr"):
            self.refused(self.overview, "W1", user)
        self.refused(self.overview, "W1", "tl")                        # team leader: their package's site only
        self.refused(self.overview, "W9", status=404)

    def link_team_leader(self):
        """The team leader's own employee record (no warehouse: not counted anywhere) — needed for the PDA."""
        self.db.add(Employee(emp_no="E7", name="Tina Lead", status="active", source_type="own", user_id=self.users["tl"].id))
        self.db.commit()

    def test_overview_for_a_team_leader_shows_their_team_only(self):
        self.link_team_leader()
        o = self.overview("W2", "tl")
        self.assertEqual([j["job_no"] for j in o["jobs"]["hr"]], ["JOB-W2A"])          # not JOB-W2B (no package of theirs)
        self.assertEqual([p["emp_no"] for p in o["people"]["placed_today"]], ["E6"])
        self.assertEqual([p["emp_no"] for p in o["people"]["home"]], ["E6"])           # E2 / E3 / E4 are not their team
        self.assertEqual((o["wms"]["light"], o["wms"]["my_wms_role"]), ("yellow", "worker"))

    def test_sync_error_text_only_for_admins(self):
        self.assertIn("wms-sued.example.com", self.overview("W3")["wms"]["sync_error"])
        hidden = self.overview("W3", "rm")["wms"]["sync_error"]
        self.assertNotIn("example.com", hidden)
        self.assertIn("同步出错", hidden)

    # ── 4.7 tree ──
    def test_tree_customer_zone_warehouse_with_shared_site_under_both(self):
        tree = self.tree()
        self.assertEqual(self.layout(tree), [
            ("Amazon", [("南部", ["W3"]), ("鲁尔东", ["W1"])]),
            ("TEMU", [("鲁尔东", ["W1", "W2"])]),
            ("自营 / 未挂甲方", [("未分片区", ["W4"])]),
        ])
        self.assertEqual(tree["shared_sites"], ["W1"])
        self.assertEqual(tree["warehouse_count"], 4)                   # the inactive W5 is left out
        rows = {w["code"]: w for g in tree["groups"] for z in g["zones"] for w in z["warehouses"]}
        self.assertEqual({c: r["wms"]["light"] for c, r in rows.items()}, {"W1": "green", "W2": "yellow", "W3": "red", "W4": "grey"})
        w1 = rows["W1"]
        self.assertEqual((w1["shared"], w1["customers"], w1["wms_mode"], w1["people_today"], w1["open_jobs"]),
                         (True, ["Amazon", "TEMU"], "labour", 3, {"wms": 1, "hr": 1, "total": 2}))
        self.assertEqual((w1["my_wms_role"], w1["can_console"], w1["can_pda"], w1["dispatch_path"], w1["overview_url"]),
                         ("admin", True, True, "/site-dispatch?warehouse=W1", "/api/v1/warehouses/W1/overview"))
        self.assertEqual((rows["W4"]["my_wms_role"], rows["W4"]["can_pda"], rows["W4"]["wms"]["label"]), (None, False, "没开通 WMS"))
        temu = tree["groups"][1]
        self.assertEqual((temu["kind"], temu["customer_id"], temu["totals"]["warehouses"], temu["totals"]["open_jobs"]),
                         ("customer", self.temu.id, 2, 4))
        self.assertEqual(temu["totals"]["lights"], {"green": 1, "yellow": 1, "grey": 0, "red": 0})
        self.assertEqual(tree["groups"][-1]["kind"], "own")
        # inactive warehouses on request
        self.assertEqual(self.layout(self.tree(include_inactive=True))[-1], ("自营 / 未挂甲方", [("南部", ["W5"]), ("未分片区", ["W4"])]))

    def test_tree_follows_the_scope(self):
        # a warehouse manager of the shared site sees it under both customers, nothing else
        self.assertEqual(self.layout(self.tree("wm1")), [("Amazon", [("鲁尔东", ["W1"])]), ("TEMU", [("鲁尔东", ["W1"])])])
        w1 = self.tree("wm1")["groups"][0]["zones"][0]["warehouses"][0]
        self.assertEqual((w1["my_wms_role"], w1["can_console"]), ("admin", True))
        # a regional manager of 南部
        self.assertEqual(self.layout(self.tree("rm")), [("Amazon", [("南部", ["W3"])])])
        # a team leader: the site of their package; job and people counts of their team; the PDA only with their own
        # employee record (without one the WMS refuses the sign-on, so the row offers no PDA)
        tl = self.tree("tl")
        self.assertEqual(self.layout(tl), [("TEMU", [("鲁尔东", ["W2"])])])
        w2 = tl["groups"][0]["zones"][0]["warehouses"][0]
        self.assertEqual((w2["open_jobs"]["total"], w2["people_today"], w2["my_wms_role"], w2["can_console"], w2["can_pda"]),
                         (1, 1, None, False, False))
        self.link_team_leader()
        w2 = self.tree("tl")["groups"][0]["zones"][0]["warehouses"][0]
        self.assertEqual((w2["open_jobs"]["total"], w2["people_today"], w2["my_wms_role"], w2["can_console"], w2["can_pda"]),
                         (1, 1, "worker", False, True))
        # an unscoped operations director sees everything
        self.assertEqual(self.tree("od")["warehouse_count"], 4)
        for user in ("w", "client", "hr"):
            self.refused(self.tree, user)

    def test_tree_route_comes_before_the_warehouse_lookup(self):
        from fastapi.routing import iter_route_contexts
        from backend.main import app
        paths = [r.path for r in iter_route_contexts(app.routes)]
        self.assertLess(paths.index("/api/v1/warehouses/tree"), paths.index("/api/v1/warehouses/{wh_ref}"))
        self.assertIn("/api/v1/warehouses/{wh_ref}/overview", paths)


if __name__ == "__main__":
    unittest.main()
