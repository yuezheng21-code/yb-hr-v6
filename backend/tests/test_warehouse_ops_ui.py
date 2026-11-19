"""仓库作业, the worker's 仓库扫码作业 card, the 关系网 filters, the menu, the roster name setting and why /client-bi has
no 进入客户门户 yet (docs/HR与WMS仓库打通方案.md 1.4 第 5 条, 4.3, 4.6, 4.7 — HR frontend, phase 2).

The pages are checked against the backend they call: the endpoints exist, the menu roles are the backend's, every field
a page reads is in a real response of its endpoint (an in-memory database, the router functions called directly), and
the filter logic of the 关系网 runs in node on a small network."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.clock import ClockEvent
from backend.models.domain import CustomerWarehouseLink
from backend.models.employee import Employee
from backend.models.finance import Customer
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.models.wms_link import WmsInstance, WmsUserLink
from backend.models.work_job import WorkJob, WorkJobMember
from backend.routers import warehouses as wh_api
from backend.routers import wms_downlink as wd
from backend.routers import wms_links as wl
from backend.schemas.warehouse import WarehouseOut
from backend.services import wms_downlink as dl
from backend.services import wms_sso
from backend.services.access import business_date

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "frontend" / "src"
SECRET = "s" * 40


def read(rel: str) -> str:
    return (SRC / rel).read_text(encoding="utf-8")


def routes(router) -> set[tuple[str, str]]:
    return {(method, route.path) for route in router.routes for method in route.methods}


def nav_line(key: str) -> str:
    return next(line for line in read("router/index.jsx").splitlines() if f"key: '{key}'" in line)


def nav_roles(key: str) -> set[str]:
    return set(re.findall(r"'(\w+)'", re.search(r"roles: \[(.*?)\]", nav_line(key)).group(1)))


def js_block(source: str, start: str) -> str:
    """The text of a top-level JS function / const starting with `start`, up to the first line that is only '}' or '};'."""
    at = source.index(start)
    end = re.compile(r"^\};?$", re.M).search(source, at)
    return source[at:end.end()]


def reads(test: unittest.TestCase, page: str, key: str, *names: str) -> None:
    """The page reads `key` from one of these variables (e.g. r.code / row.code) — a short message, not the whole page."""
    if not any(f"{name}.{key}" in page for name in names):
        test.fail(f"the page never reads {key} (as {' / '.join(f'{n}.{key}' for n in names)})")


class Fixture(unittest.TestCase):
    """W1 (只记作业, 鲁尔东) shared by Amazon and TEMU with an open WMS pulled 2 minutes ago; W2 (不用 WMS, no zone, no
    customer → 自营 / 未挂甲方). A worker whose home is W1, an open HR job and a WMS job at W1, a clock-in today."""

    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        db = self.db = sessionmaker(bind=self.engine)()
        today = business_date()
        db.add_all([Warehouse(code="W1", name="Essen", zone="鲁尔东", wms_mode="labour"), Warehouse(code="W2", name="Eigenlager", wms_mode="none")])
        amazon, temu = Customer(name="Amazon"), Customer(name="TEMU")
        db.add_all([amazon, temu])
        self.users = {name: User(username=name, password_hash="x", display_name=f"{name} Full", role=role)
                      for name, role in (("adm", "admin"), ("w", "worker"), ("client", "client"), ("client2", "client"))}
        db.add_all(self.users.values())
        db.flush()
        db.add_all([CustomerWarehouseLink(customer_id=amazon.id, warehouse_code="W1"), CustomerWarehouseLink(customer_id=temu.id, warehouse_code="W1")])
        self.worker = Employee(emp_no="E1", name="Ahmed Ali Khan", status="active", source_type="own", primary_warehouse="W1", user_id=self.users["w"].id)
        db.add(self.worker)
        db.flush()
        self.inst = WmsInstance(name="WMS W1", warehouse_code="W1", base_url="https://wms.example.com", tenant_slug="w1",
                                secret_cipher=wms_sso.encrypt_secret(SECRET), active=True,
                                downlink_pulled_at=datetime.utcnow() - timedelta(minutes=2), downlink_version="v-w1")
        db.add(self.inst)
        hr_job = WorkJob(job_no="JOB-HR1", warehouse_code="W1", title="Sonderaktion", status="open", source="manual")
        db.add_all([hr_job, WorkJob(job_no="JOB-WMS1", warehouse_code="W1", title="收货", status="in_progress", source="wms",
                                    external_ref="wms:W1:inbound:4"),
                    ClockEvent(employee_id=self.worker.id, emp_name=self.worker.name, work_date=today, clock_type="in",
                               clock_time="06:01:00", warehouse_code="W1")])
        db.flush()
        db.add(WorkJobMember(job_id=hr_job.id, employee_id=self.worker.id))
        db.add(WmsUserLink(instance_id=self.inst.id, user_id=self.users["client"].id, role="client", client_code="AMZ"))
        db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def tree(self, user="adm"):
        return wh_api.warehouse_tree(False, self.users[user], self.db)

    def overview(self, code="W1", user="adm"):
        return wh_api.warehouse_overview(code, self.users[user], self.db)


class MenuTests(unittest.TestCase):
    def test_warehouse_ops_is_in_the_menu_for_the_backend_site_roles(self):
        self.assertIn("label: '仓库作业'", nav_line("warehouse_ops"))
        self.assertEqual(nav_roles("warehouse_ops"), wh_api.SITE_OPS_ROLES)
        page = read("pages/WarehouseOps.jsx")
        self.assertEqual(set(re.findall(r"'(\w+)'", re.search(r"export const OPS_ROLES = \[(.*?)\];", page).group(1))), wh_api.SITE_OPS_ROLES)
        app = read("App.jsx")
        self.assertIn("const WarehouseOps = lazyPage(() => import('./pages/WarehouseOps.jsx'));", app)   # fetched when first opened
        self.assertIn('<Route path="/warehouse-ops" element={<ProtectedRoute><WarehouseOps {...props} /></ProtectedRoute>} />', app)
        self.assertIn("'/warehouse-ops': 'warehouse_ops'", app)

    def test_client_warehouse_wms_is_admin_advanced_settings_without_worker_and_client(self):
        line, roles = nav_line("wms_links"), nav_roles("wms_links")
        self.assertIn("高级设置", line)
        self.assertNotIn("worker", roles)
        self.assertNotIn("client", roles)
        self.assertIn("admin", roles)
        # the only other role: the 工单映射 editors of the backend (they edit mappings on that page)
        self.assertLessEqual(roles - {"admin"}, set(wd.MAPPING_ROLES))
        self.assertIn('<Route path="/wms-links"', read("App.jsx"))  # the page itself stays (高级设置, deep links)

    def test_the_wms_entrance_opens_warehouse_ops(self):
        entrances = read("services/entrances.js")
        line = next(l for l in entrances.splitlines() if "id: 'wms'" in l)
        self.assertIn("path: '/warehouse-ops', key: 'warehouse_ops'", line)


class WarehouseOpsPageTests(Fixture):
    page = read("pages/WarehouseOps.jsx")

    def test_the_page_calls_existing_endpoints(self):
        have_wh, have_wl = routes(wh_api.router), routes(wl.router)
        self.assertIn(("GET", "/api/v1/warehouses/tree"), have_wh)
        self.assertIn(("GET", "/api/v1/warehouses/{wh_ref}/overview"), have_wh)
        self.assertIn(("POST", "/api/v1/wms/instances/{inst_id}/launch"), have_wl)
        self.assertIn("api(`/api/v1/warehouses/tree${inactive ? '?include_inactive=true' : ''}`", self.page)
        self.assertIn("api(`/api/v1/warehouses/${encodeURIComponent(code)}/overview`", self.page)
        self.assertIn("api(`/api/v1/wms/instances/${instanceId}/launch`, { method: 'POST', token, body: { target } })", self.page)
        for target in ("console", "pda"):
            self.assertEqual(wl.LaunchIn(target=target).target, target)   # the launch body accepts both doors
            self.assertIn(f"'{target}')", self.page)
        self.assertIn("include_inactive", wh_api.warehouse_tree.__code__.co_varnames)

    def test_lights_and_job_states_are_the_backend_ones(self):
        lights = set(re.findall(r"^\s+(\w+): \['", re.search(r"export const LIGHTS = \{(.*?)\n\};", self.page, re.S).group(1), re.M))
        self.assertEqual(lights, set(wh_api.WMS_LIGHTS))
        states = set(re.findall(r"(\w+): '", re.search(r"const JOB_STATUS = \{(.*?)\};", self.page).group(1)))
        self.assertEqual(states, set(wh_api.OPEN_JOB_STATES))

    def test_every_tree_field_the_page_reads_is_in_the_response(self):
        tree = self.tree()
        for key in ("groups", "shared_sites", "warehouse_count", "legend", "day"):
            self.assertIn(key, tree)
            reads(self, self.page, key, "tree")
        names = [g["name"] for g in tree["groups"]]
        self.assertEqual(names, ["Amazon", "TEMU", wh_api.OWN_GROUP_NAME])   # the shared site under both, own group last
        group = tree["groups"][0]
        for key in ("key", "kind", "name", "active", "zones"):
            self.assertIn(key, group)
            reads(self, self.page, key, "g")
        for key in ("warehouses", "people_today", "open_jobs", "lights"):
            self.assertIn(key, group["totals"])
            reads(self, self.page, key, "g.totals")
        self.assertIn("label", group["zones"][0])
        self.assertIn("z.label", self.page)
        row = group["zones"][0]["warehouses"][0]
        self.assertEqual(row["code"], "W1")
        for key in ("code", "name", "zone", "status", "wms_mode", "wms_mode_label", "my_wms_role", "can_console", "can_pda",
                    "people_today", "customers", "shared", "dispatch_path"):
            self.assertIn(key, row)
            reads(self, self.page, key, "r", "row")
        for key in ("light", "label", "opened", "instance_id", "sync_error", "last_pull_at"):
            self.assertIn(key, row["wms"])
            reads(self, self.page, key, "r.wms", "row.wms")
        for key in ("wms", "hr", "total"):
            self.assertIn(key, row["open_jobs"])
            reads(self, self.page, key, "r.open_jobs", "row.open_jobs")
        self.assertEqual((row["wms"]["light"], row["open_jobs"]["total"], row["shared"]), ("green", 2, True))
        self.assertTrue(row["can_console"] and row["can_pda"])

    def test_every_overview_field_the_drawer_reads_is_in_the_response(self):
        d = self.overview()
        for key in ("code", "name", "zone", "biz_line", "wms_mode_label"):
            self.assertIn(key, d["warehouse"])
            reads(self, self.page, key, "d.warehouse")
        self.assertEqual([c["name"] for c in d["customers"]], ["Amazon", "TEMU"])
        self.assertIn("d.customers", self.page)
        for key in ("light", "label", "mode_label", "opened", "managed", "open_instances", "last_pull_at", "last_pull_version",
                    "last_sync_at", "my_wms_role", "sync_error", "hr_jobs_sent", "instance_id"):
            self.assertIn(key, d["wms"])
            reads(self, self.page, key, "w")
        for key in ("wms_open", "hr_open", "wms", "hr"):
            self.assertIn(key, d["jobs"])
            reads(self, self.page, key, "d.jobs")
        job = d["jobs"]["hr"][0]
        for key in ("id", "job_no", "title", "status", "work_package_code", "due_at", "people", "wms_ref"):
            self.assertIn(key, job)
            reads(self, self.page, key, "j")
        self.assertEqual(job["wms_ref"], dl.hr_job_ref("JOB-HR1"))   # labour mode, opened: sent to the WMS
        for key in ("today", "on_site_now", "placed_today", "home", "clocked_in_today"):
            self.assertIn(key, d["people"])
            reads(self, self.page, key, "d.people")
        person = d["people"]["clocked_in_today"][0]
        for key in ("employee_id", "emp_no", "name", "first_in", "on_site"):
            self.assertIn(key, person)
            reads(self, self.page, key, "p")
        self.assertIn("secondary", d["people"]["home"][0])
        self.assertIn("p.secondary", self.page)
        self.assertIn("d.dispatch_path", self.page)
        self.assertIn("d.day", self.page)
        # first_in is the clock time (HH:MM:SS): when() shows it as HH:MM
        self.assertEqual(person["first_in"], "06:01:00")
        self.assertIn(r"if (/^\d\d:\d\d/.test(text)) return text.slice(0, 5);", self.page)

    def test_dispatch_and_overview_buttons(self):
        row = self.tree()["groups"][0]["zones"][0]["warehouses"][0]
        self.assertEqual(row["dispatch_path"], "/site-dispatch?warehouse=W1")
        self.assertIn(".get('warehouse')", read("pages/SiteDispatch.jsx"))   # 现场派工 opens on that warehouse
        self.assertIn("onDispatch={() => navigate(r.dispatch_path)}", self.page)
        for text in ("进入 WMS 后台", "PDA", "现场派工", "总览", "共用现场", "高级设置"):
            self.assertIn(text, self.page)
        # 进入 WMS 后台 only for a WMS admin, PDA for admin / worker (the backend's can_console / can_pda)
        self.assertIn("{r.can_console && <button", self.page)
        self.assertIn("{r.can_pda && <button", self.page)

    def test_flow_block_from_customer_site_to_piece_push(self):
        self.assertIn("import ProcessGuide from '../components/ProcessGuide.jsx'", self.page)
        self.assertIn("<ProcessGuide", self.page)
        labels = ["甲方 × 仓库", "设 WMS 模式", "开通", "人员名单自动同步", "派工", "现场作业", "回推计件"]
        positions = [self.page.index(f"{{ label: '{label}'") for label in labels]
        self.assertEqual(positions, sorted(positions), "the steps are out of order")
        self.assertIn("navigate('/delivery-setup#customer-warehouse-links')", self.page)

    def test_tree_and_overview_are_refused_to_workers_and_clients(self):
        from fastapi import HTTPException
        for name in ("w", "client"):
            with self.assertRaises(HTTPException) as ctx:
                self.tree(name)
            self.assertEqual(ctx.exception.status_code, 403)
        self.assertNotIn("worker", wh_api.SITE_OPS_ROLES)
        self.assertNotIn("client", wh_api.SITE_OPS_ROLES)

    def test_unique_rows_counts_a_shared_site_once(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        fn = js_block(self.page, "export function uniqueRows").replace("export ", "", 1)
        tree = json.loads(json.dumps(self.tree(), default=str))
        out = subprocess.run([node, "-e", f"{fn}\nconst t = {json.dumps(tree)};\nprocess.stdout.write(JSON.stringify(uniqueRows(t.groups).map(r => r.code).sort()));"],
                             capture_output=True, text=True, timeout=30, check=True)
        self.assertEqual(json.loads(out.stdout), ["W1", "W2"])


class WorkerCardTests(Fixture):
    page = read("pages/MyJobs.jsx")

    def test_the_card_reads_mine_and_the_list_carries_no_sign_on_links(self):
        # /mine lists the sites only (it may be kept by a cache or the service worker); the one-time link comes from
        # POST /api/v1/wms/instances/{id}/launch {target: 'pda'} on the click (both answers: Cache-Control no-store)
        self.assertIn(("GET", "/api/v1/wms-links/mine"), routes(wl.router))
        self.assertIn(("POST", "/api/v1/wms/instances/{inst_id}/launch"), routes(wl.router))
        self.assertIn("仓库扫码作业", self.page)
        self.assertIn("api('/api/v1/wms-links/mine', { token })", self.page)
        self.assertNotIn("console_launch_url", self.page)   # the worker card only opens the PDA
        rows = wl.my_wms_links(self.users["w"], self.db)
        self.assertEqual([r["warehouse_code"] for r in rows], ["W1"])
        for key in ("instance_id", "warehouse_code", "warehouse_name", "here_today"):
            self.assertIn(key, rows[0])
            reads(self, self.page, key, "site", "row")
        self.assertEqual([k for k in rows[0] if "url" in k], [])
        self.assertTrue(rows[0]["here_today"] and rows[0]["can_pda"])
        self.assertTrue(wl.launch(rows[0]["instance_id"], wl.LaunchIn(target="pda"), self.users["w"], self.db)["url"]
                        .startswith("https://wms.example.com/sso?t="))
        self.assertEqual(wl.my_wms_links(self.users["adm"], self.db), [])   # no employee record → no card
        self.assertIn("{sites.length > 0 && (", self.page)

    def test_the_card_is_in_the_worker_portal(self):
        portal = read("pages/WorkerMobilePortal.jsx")
        self.assertIn("import MyJobs from './MyJobs.jsx';", portal)
        self.assertIn("'/my-jobs', label: '我的作业'", portal)


class RelationNetworkTests(unittest.TestCase):
    page = read("pages/RelationNetwork.jsx")

    def test_filters_groupings_and_the_edit_link(self):
        for text in ("全部甲方", "全部片区", "按片区", "按甲方", "不分组", "清除筛选", "编辑「① 甲方 × 仓库」"):
            self.assertIn(text, self.page)
        self.assertIn(f"export const NO_ZONE = '{wh_api.NO_ZONE_LABEL}';", self.page)
        self.assertIn(f"export const OWN_GROUP = '{wh_api.OWN_GROUP_NAME}';", self.page)
        self.assertIn("api('/api/v1/warehouses', { token })", self.page)     # the zones, within the caller's scope
        self.assertIn("zone", WarehouseOut.model_fields)
        self.assertIn("navigate('/delivery-setup#customer-warehouse-links')", self.page)
        self.assertIn("canSee(user, nav('delivery_setup'))", self.page)     # only for those who may edit the links
        delivery = read("pages/DeliverySetup.jsx")
        self.assertIn('<section id="customer-warehouse-links" style={cardStyle}>', delivery)
        self.assertIn("window.location.hash === '#customer-warehouse-links'", delivery)

    def test_filter_logic(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        code = js_block(self.page, "export function customersByWarehouse").replace("export ", "", 1) + "\n" \
            + js_block(self.page, "export function filterNetwork").replace("export ", "", 1) + "\nconst NO_ZONE = '未分片区';\n"
        data = {"nodes": [{"id": "c:1", "kind": "customer", "label": "Amazon"}, {"id": "c:2", "kind": "customer", "label": "TEMU"},
                          {"id": "k:1", "kind": "contract", "label": "AMZ-K"}, {"id": "k:2", "kind": "contract", "label": "TEMU-K"},
                          {"id": "w:W1", "kind": "warehouse", "code": "W1", "label": "W1"},
                          {"id": "w:W2", "kind": "warehouse", "code": "W2", "label": "W2"},
                          {"id": "w:W3", "kind": "warehouse", "code": "W3", "label": "W3"},
                          {"id": "s:9", "kind": "supplier", "label": "Leih GmbH"}],
                "edges": [{"from": "c:1", "to": "k:1"}, {"from": "k:1", "to": "w:W1"}, {"from": "c:2", "to": "k:2"},
                          {"from": "k:2", "to": "w:W1"}, {"from": "k:2", "to": "w:W2"}, {"from": "c:1", "to": "w:W3"},
                          {"from": "s:9", "to": "w:W2"}]}
        zones = {"W1": "鲁尔东", "W2": "鲁尔东", "W3": ""}
        cases = {"amazon": ("", "c:1"), "ruhr": ("鲁尔东", ""), "nozone": ("未分片区", ""), "temu_ruhr": ("鲁尔东", "c:2"), "all": ("", "")}
        script = code + f"const d = {json.dumps(data)}, z = {json.dumps(zones, ensure_ascii=False)};\n" + \
            "const out = {};\n" + "".join(
                f"out[{json.dumps(k)}] = filterNetwork(d, z, {json.dumps(v[0], ensure_ascii=False)}, {json.dumps(v[1])}).nodes.map(n => n.id).sort();\n"
                for k, v in cases.items()) + "process.stdout.write(JSON.stringify(out));"
        out = json.loads(subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=30, check=True).stdout)
        # Amazon: its contract site W1 and its direct site W3; TEMU's contract at the shared W1 is left out
        self.assertEqual(out["amazon"], ["c:1", "k:1", "w:W1", "w:W3"])
        self.assertEqual(out["ruhr"], ["c:1", "c:2", "k:1", "k:2", "s:9", "w:W1", "w:W2"])
        self.assertEqual(out["nozone"], ["c:1", "w:W3"])
        self.assertEqual(out["temu_ruhr"], ["c:2", "k:2", "s:9", "w:W1", "w:W2"])
        self.assertEqual(len(out["all"]), len(data["nodes"]))


class RosterNameSettingTests(unittest.TestCase):
    page = read("pages/admin/Settings.jsx")

    def test_the_setting_uses_the_audited_endpoint_and_the_backend_options(self):
        have = routes(wd.router)
        self.assertIn(("GET", "/api/v1/wms/roster-name-policy"), have)
        self.assertIn(("PUT", "/api/v1/wms/roster-name-policy"), have)
        self.assertIn("api('/api/v1/wms/roster-name-policy', { method: 'PUT', token, body: { policy: code } })", self.page)
        self.assertEqual(set(wd.RosterNamePolicyIn.model_fields), {"policy"})
        examples = set(re.findall(r"(\w+): '", re.search(r"const ROSTER_NAME_EXAMPLE = \{(.*?)\};", self.page).group(1)))
        self.assertEqual(examples, set(dl.ROSTER_NAME_POLICIES))
        self.assertIn("policy.options.map(o =>", self.page)            # the choices come from the backend
        self.assertIn('id="wms-roster-name"', self.page)
        self.assertIn("navigate('/settings#wms-roster-name')", read("pages/WarehouseOps.jsx"))
        self.assertIn("{policy.note}", self.page)   # the backend's note (客户门户和甲方账号永远看不到工人姓名)


class ClientPortalButtonTests(Fixture):
    """4.7 asks for 「进入客户门户」 on /client-bi when the client account has a WMS client grant. The grant exists
    (WmsUserLink role client → targets ['oms']), but a client account may only call /api/v1/auth/, /api/v1/client-bi and
    /api/v1/verifications (middleware.auth.CLIENT_ALLOWED_PREFIXES): /api/v1/wms/instances and …/launch answer 403. So the
    page has no button yet (it would only log a 403 on every load); once the backend serves the grant under an allowed
    prefix, this test skips and the button can be added."""
    page = read("pages/ClientBI.jsx")

    def test_the_grant_exists_but_is_not_served_to_client_accounts(self):
        from backend.middleware.auth import CLIENT_ALLOWED_PREFIXES
        granted = wl.list_instances(self.users["client"], self.db)      # the router function itself, past the middleware
        self.assertEqual([(i["warehouse_code"], i["targets"]) for i in granted], [("W1", ["oms"])])
        served = any(prefix for prefix in CLIENT_ALLOWED_PREFIXES if "/api/v1/wms/instances".startswith(prefix))
        if served:
            self.skipTest("the backend now serves the WMS grant to client accounts: add 「进入客户门户」 on /client-bi")
        self.assertFalse("/api/v1/wms/" in self.page, "ClientBI calls /api/v1/wms/…, which a client account gets 403 for")

    def test_the_client_page_never_reads_worker_data(self):
        # the warehouse overview / tree (worker names) and the WMS roster are staff-only; the client sees its own BI only
        for call in ("/api/v1/warehouses/", "wms-links/mine", "/warehouses/tree", "roster"):
            self.assertFalse(call in self.page, f"{call} is read on the client page")


class HouseRulesTests(unittest.TestCase):
    def test_no_model_or_vendor_names_in_the_pages(self):
        for rel in ("pages/WarehouseOps.jsx", "pages/MyJobs.jsx", "pages/RelationNetwork.jsx", "pages/DeliverySetup.jsx",
                    "pages/admin/Settings.jsx", "router/index.jsx", "services/entrances.js"):
            text = read(rel).lower()
            for word in ("claude", "anthropic", "openai", "gpt-", "gemini", "sonnet", "opus"):
                self.assertNotIn(word, text, f"{word} in {rel}")

    def test_never_a_wage_deduction_wording(self):
        for rel in ("pages/WarehouseOps.jsx", "pages/MyJobs.jsx"):
            self.assertNotIn("扣工资", read(rel))
            self.assertNotIn("扣款", read(rel))


if __name__ == "__main__":
    unittest.main()
