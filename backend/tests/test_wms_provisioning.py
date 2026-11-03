"""开通 / 同步 / 停用 WMS from the HR warehouse (round 11a; docs/HR与WMS仓库打通方案.md 3.c; contract P1).

HR registers a WMS deployment (address + platform key, encrypted, key_hint only), then one click on the warehouse creates
or updates the WMS warehouse (tenant) through PUT /api/v1/platform/tenants/{slug} (slug = warehouse code lower case) with
the SSO secret and a push key, and saves the instance only after the WMS accepted — HR and WMS never hold different
secrets. Re-running is 同步: idempotent, nothing rotates unless rotate=true. 停用 calls the WMS deactivate and stops the
instance and its push key here. A fake WMS that implements the contract stands in for the real one.

Also: Warehouse.wms_mode (validated, audited, set once to hub for warehouses with an active WMS by the migration), the
read-only derived block on the warehouse API (linked customers, active packages, people today, WMS status, legacy rate
flag), HR 托管 instances refuse 对接码 and hand edits, and the 手工对接 path keeps working."""
import hmac
import json
import os
import re
import unittest
import uuid
from datetime import timedelta
from unittest import mock

import httpx
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend import database
from backend.database import Base
from backend.models.audit_log import AuditLog
from backend.models.domain import CustomerContract, CustomerWarehouseLink, WorkAssignment, WorkPackage
from backend.models.employee import Employee
from backend.models.finance import Customer
from backend.models.operation import IngestSource
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.models.wms_link import WmsDeployment, WmsInstance
from backend.routers import operations, warehouses
from backend.routers import wms_links as wl
from backend.schemas.warehouse import WarehouseUpdate
from backend.services import wms_sso
from backend.services.access import business_date
from backend.tests.test_wms_pairing import decode, fake_request

PLATFORM_KEY = "pk_" + "x" * 45
BASE = "https://wms.example.com"
PG_URL = os.environ.get("HR_TEST_PG_URL", "postgresql://hr:hr@localhost/hrtest")


class FakeWms:
    """The WMS side of contract P1, in memory: Bearer key compared in constant time, PUT upsert (409 for a tenant made
    by hand unless adopt), GET status without secrets, POST deactivate."""

    def __init__(self, key=PLATFORM_KEY, base=BASE):
        self.key, self.base, self.tenants, self.calls, self.fail = key, base, {}, [], None
        self.platform_off = False   # a WMS without WMS_PLATFORM_KEY: 404 for every platform path, before the key check

    def manual_tenant(self, slug, warehouse_code=""):
        self.tenants[slug] = {"slug": slug, "name": "Hand", "warehouse_code": warehouse_code, "wms_mode": "", "active": True,
                              "managed_by": "manual", "sso_secret": None, "ingest_key": None, "id": f"t-{slug}"}

    def __call__(self, method, url, json=None, headers=None, timeout=None, follow_redirects=None, **kw):
        self.calls.append({"method": method, "url": url, "json": json, "headers": dict(headers or {}), "timeout": timeout})
        req = httpx.Request(method, url)
        if self.fail == "network":
            raise httpx.ConnectError("refused", request=req)
        if self.fail == "timeout":
            raise httpx.ReadTimeout("slow", request=req)
        if isinstance(self.fail, int):
            return httpx.Response(self.fail, json={"detail": "kaputt"}, request=req)
        if isinstance(self.fail, tuple):            # (status, text): a proxy / HTML answer, not JSON
            return httpx.Response(self.fail[0], text=self.fail[1], request=req)
        if self.platform_off:
            return httpx.Response(404, json={"detail": "Not Found"}, request=req)
        if not hmac.compare_digest((headers or {}).get("Authorization", ""), f"Bearer {self.key}"):
            return httpx.Response(401, json={"detail": "Unauthorized"}, request=req)
        if url == self.base + "/api/v1/platform/ping" and method == "GET":
            return httpx.Response(200, json={"ok": True, "service": "wms"}, request=req)
        m = re.match(r"^/api/v1/platform/tenants/([a-z0-9-]{2,40})(/deactivate)?$", url[len(self.base):])
        if not url.startswith(self.base) or not m:
            return httpx.Response(404, json={"detail": "Not Found"}, request=req)
        slug, deactivate = m.group(1), bool(m.group(2))
        t = self.tenants.get(slug)
        if method == "GET":
            if t is None:
                return httpx.Response(404, json={"detail": "没有这个仓"}, request=req)
            return httpx.Response(200, json={k: t[k] for k in ("slug", "name", "warehouse_code", "wms_mode", "active", "managed_by")}
                                  | {"hr_linked": bool(t["sso_secret"]), "users": {"admin": 1}, "last_push_at": None,
                                     "last_downlink_at": None}, request=req)
        if deactivate:
            if t is None:
                return httpx.Response(404, json={"detail": "没有这个仓"}, request=req)
            t["active"] = False
            return httpx.Response(200, json={"slug": slug, "active": False}, request=req)
        body = json or {}
        created = t is None
        if t is not None and t["managed_by"] in ("", "manual") and not body.get("adopt"):
            return httpx.Response(409, json={"detail": "这个 WMS 仓是手工建的，确认接管请加 adopt"}, request=req)
        t = t or {"id": f"t-{slug}", "slug": slug}
        t.update({"name": body["name"], "warehouse_code": body["warehouse_code"], "wms_mode": body["wms_mode"], "active": body["active"],
                  "managed_by": "hr", "sso_secret": body["sso_secret"], "ingest_key": body["ingest_key"], "hr_url": body["hr_url"]})
        self.tenants[slug] = t
        return httpx.Response(200, json={"slug": slug, "tenant_id": t["id"], "created": created, "wms_mode": body["wms_mode"],
                                         "active": body["active"], "locations_seeded": 7 if created else 0,
                                         "console_url": f"{self.base}/console", "pda_url": f"{self.base}/pda"}, request=req)


class ProvisioningTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        db = self.db = sessionmaker(bind=self.engine)()
        self.env = mock.patch.dict(os.environ, {"PUBLIC_URL": "", "APP_URL": "", "WMS_PLATFORM_URL": "", "WMS_PLATFORM_KEY": ""})
        self.env.start()
        self.admin = User(username="adm", password_hash="x", display_name="Admin", role="admin")
        self.hr = User(username="hr1", password_hash="x", display_name="HR", role="hr")
        self.worker = User(username="w1", password_hash="x", display_name="Ann", role="worker")
        self.w1 = Warehouse(code="W1", name="Essen", zone="鲁尔东", rate_hourly=30.0)
        self.w2 = Warehouse(code="W2", name="Dortmund", zone="鲁尔东")
        db.add_all([self.admin, self.hr, self.worker, self.w1, self.w2])
        db.commit()
        self.wms = FakeWms()
        self.http = mock.patch.object(wl.httpx, "request", self.wms)
        self.http.start()
        self.dep = wl.create_deployment(wl.DeploymentIn(name="Segen WMS", base_url=BASE + "/", platform_key=PLATFORM_KEY,
                                                        is_default=True), self.admin, db)

    def tearDown(self):
        self.http.stop()
        self.env.stop()
        self.db.close()
        self.engine.dispose()

    def provision(self, code="W1", **body):
        return warehouses.provision_wms(code, wl.ProvisionIn(**body), fake_request(), self.admin, self.db)

    def refused(self, fn, *args, status):
        with self.assertRaises(HTTPException) as ctx:
            fn(*args)
        self.assertEqual(ctx.exception.status_code, status, ctx.exception.detail)
        return ctx.exception.detail

    def counts(self):
        return (self.db.scalar(select(func.count(WmsInstance.id))), self.db.scalar(select(func.count(IngestSource.id))),
                self.db.scalar(select(func.count(AuditLog.id)).where(AuditLog.action.in_(("wms_provision", "warehouse_wms_mode")))))

    # ── deployments ──
    def test_deployment_key_encrypted_and_never_returned(self):
        row = self.db.get(WmsDeployment, self.dep["id"])
        self.assertNotIn(PLATFORM_KEY, row.platform_key_cipher)
        self.assertEqual(wms_sso.decrypt_secret(row.platform_key_cipher), PLATFORM_KEY)
        self.assertEqual((row.base_url, self.dep["key_hint"]), (BASE, PLATFORM_KEY[-4:]))
        listed = wl.list_deployments(self.admin, self.db)
        blob = json.dumps(listed, default=str) + json.dumps(self.dep, default=str)
        self.assertNotIn(PLATFORM_KEY, blob)
        self.assertNotIn("cipher", blob)
        # edit without a key keeps it; a short key is refused; https only; admin only
        wl.update_deployment(row.id, wl.DeploymentIn(name="Segen WMS 1", base_url=BASE, is_default=True), self.admin, self.db)
        self.assertEqual(wms_sso.decrypt_secret(self.db.get(WmsDeployment, row.id).platform_key_cipher), PLATFORM_KEY)
        with self.assertRaises(ValidationError):
            wl.DeploymentIn(name="x1", base_url=BASE, platform_key="short")
        self.refused(wl.create_deployment, wl.DeploymentIn(name="http", base_url="http://wms.example.com", platform_key="k" * 40),
                     self.admin, self.db, status=400)
        self.refused(wl.create_deployment, wl.DeploymentIn(name="no key", base_url=BASE), self.admin, self.db, status=400)
        self.refused(wl.list_deployments, self.hr, self.db, status=403)
        # one default at a time
        other = wl.create_deployment(wl.DeploymentIn(name="Kunde B eigene", base_url="https://wms-b.example.com", platform_key="b" * 40,
                                                     is_default=True), self.admin, self.db)
        defaults = [d["id"] for d in wl.list_deployments(self.admin, self.db) if d["is_default"]]
        self.assertEqual(defaults, [other["id"]])

    def test_connection_check(self):
        """测试连接 calls GET /api/v1/platform/ping: 200 ok; 401 wrong key; 404 = reachable but the platform API is off
        (before: a 404 from the old tenant probe counted as ok, so a WMS without WMS_PLATFORM_KEY passed the check)."""
        out = wl.test_deployment(self.dep["id"], self.admin, self.db)
        self.assertEqual((out["ok"], out["message"]), (True, "连接正常，平台密钥有效"))
        probe = self.wms.calls[-1]
        self.assertEqual((probe["method"], probe["url"]), ("GET", BASE + "/api/v1/platform/ping"))
        self.assertEqual(probe["headers"]["Authorization"], "Bearer " + PLATFORM_KEY)
        self.wms.key = "another-key-" + "y" * 30
        out = wl.test_deployment(self.dep["id"], self.admin, self.db)
        self.assertFalse(out["ok"])
        self.assertTrue(out["message"].startswith("平台密钥不对"), out["message"])
        self.wms.key, self.wms.platform_off = PLATFORM_KEY, True
        out = wl.test_deployment(self.dep["id"], self.admin, self.db)
        self.assertEqual((out["ok"], out["message"]), (False, "能连上，但平台接口没有开启（WMS 没配 WMS_PLATFORM_KEY）"))
        self.assertEqual(self.db.get(WmsDeployment, self.dep["id"]).last_check_result,
                         "失败：能连上，但平台接口没有开启（WMS 没配 WMS_PLATFORM_KEY）")
        self.wms.platform_off, self.wms.fail = False, "network"
        message = wl.test_deployment(self.dep["id"], self.admin, self.db)["message"]
        self.assertIn("连不上", message)
        self.assertNotIn("本系统什么都没改", message)   # a check changes nothing anyway: the bare reason
        self.assertIn("失败", self.db.get(WmsDeployment, self.dep["id"]).last_check_result)

    def test_non_json_answers_are_not_echoed_or_stored(self):
        """A proxy / HTML error page is never copied into messages, last_check_result or last_sync_error: status only."""
        page = "<html><body>internal debug: db=postgres://admin:hunter2@10.0.0.5 trace…</body></html>"
        self.wms.fail = (502, page)
        out = wl.test_deployment(self.dep["id"], self.admin, self.db)
        self.assertFalse(out["ok"])
        self.assertIn("HTTP 502", out["message"])
        stored = self.db.get(WmsDeployment, self.dep["id"]).last_check_result
        for text in (out["message"], stored):
            self.assertNotIn("hunter2", text)
            self.assertNotIn("<html", text)
        self.wms.fail = (200, page)                      # 200 but not JSON: not that WMS
        detail = self.refused(lambda: self.provision("W1", wms_mode="hub"), status=502)
        self.assertNotIn("hunter2", str(detail))
        self.assertIn("不是 JSON（HTTP 200）", str(detail))
        self.assertEqual(self.db.scalar(select(func.count(WmsInstance.id))), 0)   # nothing saved
        # a JSON answer still says what the WMS objected to
        self.wms.fail = 500
        out = wl.test_deployment(self.dep["id"], self.admin, self.db)
        self.assertIn("HTTP 500：kaputt", out["message"])
        # 200 JSON from something that is not the WMS platform API (no ok: true): not passed
        self.wms.fail = None
        with mock.patch.object(wl, "platform_call", return_value=(200, {"status": "up"})):
            out = wl.test_deployment(self.dep["id"], self.admin, self.db)
        self.assertEqual(out["ok"], False)
        self.assertIn("不是 WMS 平台接口的回答", out["message"])

    def test_moving_a_deployment_needs_the_platform_key_again(self):
        """The stored platform key goes with every call to the deployment's address. Before: an edit could point the
        address elsewhere and keep the key, and the next 测试连接 sent the key there. Now the key must be typed again."""
        dep_id = self.dep["id"]
        detail = self.refused(wl.update_deployment, dep_id, wl.DeploymentIn(name="Segen WMS", base_url="https://elsewhere.example.com"),
                              self.admin, self.db, status=400)
        self.assertEqual(detail, "改了 WMS 地址请重新填写平台密钥")
        self.db.rollback()
        self.assertEqual(self.db.get(WmsDeployment, dep_id).base_url, BASE)
        wl.test_deployment(dep_id, self.admin, self.db)
        self.assertTrue(all(c["url"].startswith(BASE) for c in self.wms.calls))          # the key never left for the new host
        # same address (trailing slash only) without a key: fine; a new address with the key: fine, instances follow
        wl.update_deployment(dep_id, wl.DeploymentIn(name="Segen WMS", base_url=BASE + "/"), self.admin, self.db)
        self.provision(wms_mode="hub")
        moved = wl.update_deployment(dep_id, wl.DeploymentIn(name="Segen WMS", base_url="https://wms2.example.com",
                                                             platform_key="n" * 40), self.admin, self.db)
        self.assertEqual((moved["base_url"], moved["key_hint"]), ("https://wms2.example.com", "nnnn"))
        self.assertEqual(self.db.scalar(select(WmsInstance)).base_url, "https://wms2.example.com")

    def test_deployment_address_may_not_be_an_internal_ip(self):
        """IP literals that are private, loopback, link-local (cloud metadata) or otherwise not public are refused for a
        deployment — also in the spellings a resolver accepts. Names (and the plain http://localhost for development) pass."""
        for url in ("https://10.0.0.1:8443", "https://169.254.169.254", "https://127.0.0.1", "http://127.0.0.1:9", "https://[::1]",
                    "https://[fd00::1]", "https://[fe80::1]", "https://192.168.1.10/wms", "https://172.16.0.3", "https://127.1",
                    "https://2130706433", "https://0x7f000001", "https://[::ffff:10.0.0.1]", "https://100.64.0.1", "https://0.0.0.0"):
            detail = self.refused(wl.create_deployment, wl.DeploymentIn(name="intern", base_url=url, platform_key="k" * 40),
                                  self.admin, self.db, status=400)
            self.assertIn("内网", detail, url)
        for url in ("http://localhost:8001", "https://wms-c.example.com", "https://8.8.8.8"):
            self.assertEqual(wl.create_deployment(wl.DeploymentIn(name="ok " + url[-6:], base_url=url, platform_key="k" * 40),
                                                  self.admin, self.db)["base_url"], url)
        self.refused(wl.update_deployment, self.dep["id"], wl.DeploymentIn(name="Segen WMS", base_url="https://10.1.2.3",
                                                                          platform_key=PLATFORM_KEY), self.admin, self.db, status=400)
        # an address stored before this rule is not called
        self.db.rollback()
        self.db.get(WmsDeployment, self.dep["id"]).base_url = "https://169.254.169.254"
        self.db.commit()
        calls = len(self.wms.calls)
        out = wl.test_deployment(self.dep["id"], self.admin, self.db)
        self.assertFalse(out["ok"])
        self.assertEqual(len(self.wms.calls), calls)
        # nor registered from the environment
        for dep in self.db.scalars(select(WmsDeployment)).all():
            self.db.delete(dep)
        self.db.commit()
        with mock.patch.dict(os.environ, {"WMS_PLATFORM_URL": "https://10.0.0.7", "WMS_PLATFORM_KEY": PLATFORM_KEY}):
            self.assertEqual(wl.list_deployments(self.admin, self.db), [])

    def test_open_again_after_stop_is_called_reopen(self):
        first = self.provision(wms_mode="hub")
        self.assertEqual((first["what"], first["reopened"]), ("开通", False))
        synced = self.provision()
        self.assertEqual((synced["what"], synced["reopened"], synced["note"][:3]), ("同步", False, "已同步"))
        warehouses.deactivate_wms("W1", wl.DeactivateIn(), self.admin, self.db)
        again = self.provision()
        self.assertEqual((again["what"], again["reopened"], again["created_in_hr"]), ("重新开通", True, False))
        self.assertTrue(again["note"].startswith("已重新开通："), again["note"])
        log = self.db.scalars(select(AuditLog).where(AuditLog.action == "wms_provision").order_by(AuditLog.id.desc())).first()
        self.assertTrue(log.detail.startswith("W1：重新开通 WMS"), log.detail)
        later = self.provision()                                                   # open again: a sync
        self.assertEqual((later["what"], later["reopened"]), ("同步", False))

    def test_forced_stop_while_the_wms_is_down_does_not_say_nothing_changed(self):
        """停用 with 「WMS 连不上也停用」: HR does stop the instance, so its warnings, last_sync_error and audit carry the
        bare reason — not 「本系统什么都没改」, which the unforced refusal (rightly) says."""
        self.provision(wms_mode="hub")
        inst_id = self.db.scalar(select(WmsInstance.id))
        for fail, words in (("network", "连不上 WMS"), ("timeout", "秒内没有回应")):
            self.wms.fail = None
            self.provision()                                   # open again
            self.wms.fail = fail
            refused = self.refused(warehouses.deactivate_wms, "W1", wl.DeactivateIn(), self.admin, self.db, status=502 if fail == "network" else 504)
            self.assertIn("本系统什么都没改", refused)
            forced = warehouses.deactivate_wms("W1", wl.DeactivateIn(force=True), self.admin, self.db)
            inst = self.db.get(WmsInstance, inst_id)
            audit = self.db.scalars(select(AuditLog).where(AuditLog.action == "wms_deactivate").order_by(AuditLog.id.desc())).first()
            self.assertFalse(inst.active)
            for text_ in (*forced["warnings"], inst.last_sync_error, audit.detail):
                self.assertIn(words, text_)
                self.assertNotIn("本系统什么都没改", text_)

    def test_env_deployment_is_registered_once(self):
        self.db.delete(self.db.get(WmsDeployment, self.dep["id"]))
        self.db.commit()
        with mock.patch.dict(os.environ, {"WMS_PLATFORM_URL": BASE, "WMS_PLATFORM_KEY": PLATFORM_KEY}):
            listed = wl.list_deployments(self.admin, self.db)
            self.assertEqual([(d["base_url"], d["is_default"], d["key_hint"]) for d in listed], [(BASE, True, PLATFORM_KEY[-4:])])
            self.assertEqual(len(wl.list_deployments(self.admin, self.db)), 1)

    # ── warehouse mode and the derived block ──
    def test_wms_mode_validated_and_audited(self):
        with self.assertRaises(ValidationError):
            WarehouseUpdate(wms_mode="cloud")
        out = warehouses.update_warehouse("W1", WarehouseUpdate(wms_mode="labour"), self.admin, self.db)
        self.assertEqual((out["wms_mode"], out["wms_mode_label"]), ("labour", "只记作业"))
        log = self.db.scalar(select(AuditLog).where(AuditLog.action == "warehouse_wms_mode"))
        self.assertEqual((log.target_id, log.detail), ("W1", "WMS 模式 none → labour"))
        warehouses.update_warehouse("W1", WarehouseUpdate(wms_mode="labour", name="Essen 2"), self.admin, self.db)  # unchanged: no entry
        self.assertEqual(self.db.scalar(select(func.count(AuditLog.id)).where(AuditLog.action == "warehouse_wms_mode")), 1)
        self.refused(warehouses.update_warehouse, "W1", WarehouseUpdate(wms_mode="hub"), self.hr, self.db, status=403)
        self.assertEqual(self.db.get(Warehouse, self.w2.id).wms_mode, "none")

    def test_new_warehouse_code_is_checked_and_unique(self):
        """The code becomes the WMS warehouse code (lower case) and keys every lookup. Before: any text was stored as
        typed ('w 1', 'qa_2' — refused later at 开通), and a duplicate code surfaced as a database error (500)."""
        from backend.schemas.warehouse import WarehouseCreate
        made = warehouses.create_warehouse(WarehouseCreate(code="  esn-2 ", name="Essen 2"), self.admin, self.db)
        self.assertEqual(made["code"], "ESN-2")
        for bad in ("A", "ABCDEFGHIJK", "W 1", "W_1", "仓1", "ßß", "", None):
            with self.assertRaises(ValidationError, msg=repr(bad)) as ctx:
                WarehouseCreate(code=bad, name="x")
            self.assertIn("仓库代码只能用英文字母、数字和横线", str(ctx.exception))
        self.assertEqual(self.refused(warehouses.create_warehouse, WarehouseCreate(code="w1", name="Doppelt"), self.admin, self.db,
                                      status=409), "仓库代码 W1 已经有了")
        self.db.add(Warehouse(code="dor", name="Alt (klein geschrieben)"))           # a legacy lower-case code
        self.db.commit()
        self.assertEqual(self.refused(warehouses.create_warehouse, WarehouseCreate(code="DOR", name="Dortmund 2"), self.admin, self.db,
                                      status=409), "仓库代码 DOR 已经有了")
        # saved at the same moment by someone else: the unique index answers, still a 409
        with mock.patch.object(self.db, "scalar", return_value=None):
            detail = self.refused(warehouses.create_warehouse, WarehouseCreate(code="W2", name="Doppelt"), self.admin, self.db,
                                  status=409)
        self.assertEqual(detail, "仓库代码 W2 已经有了")
        self.assertEqual(self.db.scalar(select(func.count(Warehouse.id)).where(Warehouse.code == "W2")), 1)
        # existing odd codes are still read back as they are (the check is on create only)
        self.assertIn("dor", [w["code"] for w in warehouses.list_warehouses(None, None, self.admin, self.db)])

    def test_derived_block_on_the_warehouse_api(self):
        today = business_date()
        db = self.db
        amazon = Customer(name="Amazon")
        db.add(amazon)
        db.flush()
        db.add(CustomerWarehouseLink(customer_id=amazon.id, warehouse_code="W1"))
        contract = CustomerContract(contract_no="C-1", customer_id=amazon.id, title="FC", delivery_model="aueg", effective_from=today - timedelta(days=30))
        db.add(contract)
        db.flush()
        pkg = WorkPackage(package_no="WP-1", customer_contract_id=contract.id, customer_id=amazon.id, warehouse_code="W1", name="Inbound",
                          delivery_model="aueg", effective_from=today - timedelta(days=30), status="active")
        db.add(pkg)
        db.flush()
        home = Employee(emp_no="E1", name="Ann", status="active", source_type="own", primary_warehouse="W1", user_id=self.worker.id)
        second = Employee(emp_no="E2", name="Ben", status="active", source_type="own", primary_warehouse="W2", secondary_warehouses='["W1"]')
        placed = Employee(emp_no="E3", name="Cem", status="active", source_type="own", primary_warehouse="W2")
        old = Employee(emp_no="E4", name="Dana", status="active", source_type="own", primary_warehouse="W2")
        db.add_all([home, second, placed, old])
        db.flush()
        db.add_all([WorkAssignment(employee_id=placed.id, work_package_id=pkg.id, warehouse_code="W1", effective_from=today, status="active"),
                    WorkAssignment(employee_id=old.id, work_package_id=pkg.id, warehouse_code="W1", effective_from=today - timedelta(days=20),
                                   effective_until=today - timedelta(days=1), status="completed")])
        db.commit()
        out = {w["code"]: w for w in warehouses.list_warehouses(None, None, self.admin, db)}
        w1 = out["W1"]
        self.assertEqual(w1["linked_customers"], [{"id": amazon.id, "name": "Amazon"}])
        self.assertEqual(w1["active_work_packages"], 1)
        self.assertEqual(w1["people_today"], {"total": 3, "home": 2, "placed_only": 1})
        self.assertEqual((w1["wms"]["status"], w1["wms"]["instances"]), ("not_opened", []))
        self.assertTrue(w1["legacy_rates"])
        self.assertIn("旧的仓库价", w1["legacy_rates_hint"])
        self.assertEqual(w1["rate_hourly"], 30.0)                      # price fields unchanged
        self.assertEqual(out["W2"]["people_today"], {"total": 3, "home": 3, "placed_only": 0})
        # a worker sees their warehouse, without the derived block
        mine = warehouses.list_warehouses(None, None, self.worker, db)
        self.assertEqual([(w["code"], w["linked_customers"], w["people_today"], w["wms"]) for w in mine], [("W1", None, None, None)])

    # ── 开通 / 同步 ──
    def test_provision_creates_both_sides_with_the_same_secrets(self):
        out = self.provision(wms_mode="hub")
        self.assertEqual((out["tenant_slug"], out["wms_mode"], out["created_in_wms"], out["created_in_hr"]), ("w1", "hub", True, True))
        self.assertEqual((out["console_url"], out["locations_seeded"]), (BASE + "/console", 7))
        self.assertNotIn("secret", json.dumps({k: v for k, v in out.items() if k != "rotated"}, default=str))
        call = self.wms.calls[-1]
        self.assertEqual((call["method"], call["url"], call["timeout"]), ("PUT", BASE + "/api/v1/platform/tenants/w1", wl.PLATFORM_TIMEOUT))
        sent = call["json"]
        self.assertEqual({k: sent[k] for k in ("name", "warehouse_code", "wms_mode", "active", "hr_url", "adopt")},
                         {"name": "Essen", "warehouse_code": "W1", "wms_mode": "hub", "active": True, "hr_url": "https://hr.example.com",
                          "adopt": False})
        inst = self.db.scalar(select(WmsInstance))
        self.assertEqual((inst.warehouse_code, inst.tenant_slug, inst.base_url, inst.deployment_id, inst.wms_mode, inst.active),
                         ("W1", "w1", BASE, self.dep["id"], "hub", True))
        self.assertEqual(wms_sso.decrypt_secret(inst.secret_cipher), sent["sso_secret"])
        self.assertNotIn(sent["sso_secret"], inst.secret_cipher)
        self.assertNotIn(sent["ingest_key"], inst.ingest_key_cipher)
        src = operations.authenticate_source(self.db, sent["ingest_key"], "ops:write")      # the WMS's push key works here
        self.assertEqual((src.id, src.default_warehouse, src.enabled), (inst.ingest_source_id, "W1", True))
        self.assertEqual(self.db.get(Warehouse, self.w1.id).wms_mode, "hub")
        actions = self.db.scalars(select(AuditLog.action).order_by(AuditLog.id)).all()
        self.assertIn("warehouse_wms_mode", actions)
        log = self.db.scalar(select(AuditLog).where(AuditLog.action == "wms_provision"))
        self.assertNotIn(sent["sso_secret"], log.detail)
        self.assertNotIn(sent["ingest_key"], log.detail)
        # the warehouse page shows it
        w1 = warehouses.get_warehouse("W1", self.admin, self.db)
        self.assertEqual((w1["wms"]["status"], w1["wms"]["managed"], w1["wms"]["instances"][0]["link_kind"]), ("active", True, "HR 托管"))
        self.assertEqual(w1["wms"]["warnings"], [])
        # the managed instance is listed as such and signs people on with the shared secret
        view = wl.list_instances(self.admin, self.db)[0]
        self.assertEqual((view["managed"], view["link_kind"], view["no_warehouse"]), (True, "HR 托管", False))

    def test_sync_is_idempotent_and_rotate_changes_both_sides(self):
        self.provision(wms_mode="hub")
        first = self.wms.calls[-1]["json"]
        before = self.counts()
        again = self.provision()
        second = self.wms.calls[-1]["json"]
        self.assertEqual((again["created_in_wms"], again["created_in_hr"], again["rotated"]),
                         (False, False, {"sso_secret": False, "ingest_key": False}))
        self.assertEqual((second["sso_secret"], second["ingest_key"]), (first["sso_secret"], first["ingest_key"]))
        self.assertEqual(self.counts()[:2], before[:2])                      # no new instance, no new source
        operations.authenticate_source(self.db, first["ingest_key"], "ops:write")
        rotated = self.provision(rotate=True)
        third = self.wms.calls[-1]["json"]
        self.assertEqual(rotated["rotated"], {"sso_secret": True, "ingest_key": True})
        self.assertNotEqual((third["sso_secret"], third["ingest_key"]), (first["sso_secret"], first["ingest_key"]))
        self.refused(operations.authenticate_source, self.db, first["ingest_key"], "ops:write", status=401)
        operations.authenticate_source(self.db, third["ingest_key"], "ops:write")
        self.assertEqual(self.wms.tenants["w1"]["ingest_key"], third["ingest_key"])
        self.assertEqual(wms_sso.decrypt_secret(self.db.scalar(select(WmsInstance)).secret_cipher), third["sso_secret"])
        self.assertEqual(self.counts()[:2], before[:2])

    def test_mode_change_needs_sync_and_sync_sends_it(self):
        self.provision(wms_mode="labour")
        # 0.10 (docs/实施总计划_打卡人员与WMS.md, K14): changing to stock is refused now (自营仓暂不开放), so the mode change
        # this test syncs is labour → hub (it used to be labour → stock)
        self.assertIn("自营仓", self.refused(warehouses.update_warehouse, "W1", WarehouseUpdate(wms_mode="stock"), self.admin, self.db,
                                            status=422))
        warehouses.update_warehouse("W1", WarehouseUpdate(wms_mode="hub"), self.admin, self.db)
        w1 = warehouses.get_warehouse("W1", self.admin, self.db)
        self.assertTrue(any("同步 WMS" in w for w in w1["wms"]["warnings"]))
        self.provision()
        self.assertEqual(self.wms.tenants["w1"]["wms_mode"], "hub")
        self.assertEqual(warehouses.get_warehouse("W1", self.admin, self.db)["wms"]["warnings"], [])
        # 不用 WMS while it is open: stop it first
        self.assertIn("停用 WMS", self.refused(warehouses.update_warehouse, "W1", WarehouseUpdate(wms_mode="none"), self.admin, self.db,
                                              status=409))

    def test_failure_changes_nothing_in_hr(self):
        hub = wl.ProvisionIn(wms_mode="hub")
        for fail, status, words in ((500, 502, "HTTP 500"), ("network", 502, "连不上"), ("timeout", 504, "没有回应")):
            self.wms.fail = fail
            detail = self.refused(warehouses.provision_wms, "W1", hub, fake_request(), self.admin, self.db, status=status)
            self.assertIn(words, detail)
            self.assertEqual(self.counts(), (0, 0, 0))
            self.assertEqual(self.db.get(Warehouse, self.w1.id).wms_mode, "none")
        self.wms.fail = None
        self.wms.key = "rotated-on-the-wms-" + "z" * 30
        self.assertIn("不认这把平台密钥", self.refused(warehouses.provision_wms, "W1", hub, fake_request(), self.admin, self.db, status=502))
        self.assertEqual(self.counts(), (0, 0, 0))
        # a failed 同步并更换密钥 leaves the working secrets in place
        self.wms.key = PLATFORM_KEY
        self.provision(wms_mode="hub")
        good = self.wms.calls[-1]["json"]
        self.wms.fail = 503
        self.refused(warehouses.provision_wms, "W1", wl.ProvisionIn(rotate=True), fake_request(), self.admin, self.db, status=502)
        operations.authenticate_source(self.db, good["ingest_key"], "ops:write")
        self.assertEqual(wms_sso.decrypt_secret(self.db.scalar(select(WmsInstance)).secret_cipher), good["sso_secret"])
        # the WMS answered for another slug: refused, nothing saved
        self.wms.fail = None
        with mock.patch.object(wl, "platform_call", return_value=(200, {"slug": "evil"})):
            self.refused(warehouses.provision_wms, "W2", wl.ProvisionIn(wms_mode="hub"), fake_request(), self.admin, self.db, status=502)
        self.assertEqual(self.db.scalar(select(func.count(WmsInstance.id)).where(WmsInstance.warehouse_code == "W2")), 0)

    def test_preconditions(self):
        self.assertIn("不用 WMS", self.refused(self.provision, "W1", status=422))                     # mode none
        self.w1.status = "inactive"
        self.db.commit()
        self.assertIn("已停用", self.refused(warehouses.provision_wms, "W1", wl.ProvisionIn(wms_mode="hub"), fake_request(),
                                          self.admin, self.db, status=422))
        self.refused(warehouses.provision_wms, "W2", wl.ProvisionIn(wms_mode="hub"), fake_request(), self.hr, self.db, status=403)
        with self.assertRaises(ValidationError):
            wl.ProvisionIn(wms_mode="none")
        # a code that cannot be a WMS slug
        self.db.add(Warehouse(code="QA_2", name="QA", wms_mode="hub"))
        self.db.commit()
        self.assertIn("小写字母", self.refused(self.provision, "QA_2", status=422))
        # no usable deployment
        self.db.get(WmsDeployment, self.dep["id"]).active = False
        self.db.commit()
        self.assertIn("WMS 部署", self.refused(warehouses.provision_wms, "W2", wl.ProvisionIn(wms_mode="hub"), fake_request(),
                                             self.admin, self.db, status=422))
        self.assertEqual(self.wms.calls, [])

    def test_hand_made_wms_tenant_needs_adopt(self):
        self.wms.manual_tenant("w1", "W1")
        self.assertIn("确认接管请加 adopt", self.refused(warehouses.provision_wms, "W1", wl.ProvisionIn(wms_mode="hub"), fake_request(),
                                                    self.admin, self.db, status=409))
        self.assertEqual(self.counts(), (0, 0, 0))
        out = self.provision(wms_mode="hub", adopt=True)
        self.assertEqual((out["created_in_wms"], self.wms.tenants["w1"]["managed_by"]), (False, "hr"))

    def test_manual_instance_is_adopted_on_the_same_wms_and_kept_elsewhere(self):
        manual = wl.create_instance(wl.InstanceIn(name="Kunde A Essen", warehouse_code="W1", base_url=BASE, tenant_slug="kunde-a",
                                                  secret="s" * 40), self.admin, self.db)
        paired = decode(wl.pairing_code(manual["id"], fake_request(), self.admin, self.db)["code"])  # paired by hand: still works
        self.wms.manual_tenant("kunde-a", "W1")
        out = self.provision(wms_mode="hub", adopt=True)
        self.assertEqual((out["instance_id"], out["tenant_slug"], out["adopted_manual_instance"]), (manual["id"], "kunde-a", True))
        self.assertEqual(out["rotated"], {"sso_secret": False, "ingest_key": True})      # HR never kept the old push key's plain text
        self.assertEqual(wms_sso.decrypt_secret(self.db.get(WmsInstance, manual["id"]).secret_cipher), paired["sso_secret"])
        self.assertEqual(self.wms.calls[-1]["json"]["sso_secret"], paired["sso_secret"])         # sign-on keeps working
        self.refused(operations.authenticate_source, self.db, paired["ingest_key"], "ops:write", status=401)
        self.assertEqual(self.db.scalar(select(func.count(IngestSource.id))), 1)
        # now HR 托管: no 对接码, no hand edits of warehouse / address / slug
        self.assertIn("HR 托管", self.refused(wl.pairing_code, manual["id"], fake_request(), self.admin, self.db, status=409))
        self.refused(wl.update_instance, manual["id"], wl.InstanceIn(name="Kunde A Essen", warehouse_code="W2", base_url=BASE,
                                                                     tenant_slug="kunde-a"), self.admin, self.db, status=409)
        wl.update_instance(manual["id"], wl.InstanceIn(name="Kunde A Essen (neu)", warehouse_code="W1", base_url=BASE, tenant_slug="kunde-a"),
                           self.admin, self.db)                                          # the name is free
        # a manual instance on another WMS: refused, nothing changed
        wl.create_instance(wl.InstanceIn(name="Kunde B", warehouse_code="W2", base_url="https://other-wms.example.com", tenant_slug="kb",
                                         secret="t" * 40), self.admin, self.db)
        self.assertIn("另一套 WMS", self.refused(warehouses.provision_wms, "W2", wl.ProvisionIn(wms_mode="hub"), fake_request(),
                                              self.admin, self.db, status=409))

    def test_deactivate_and_open_again(self):
        self.provision(wms_mode="hub")
        sent = self.wms.calls[-1]["json"]
        inst = self.db.scalar(select(WmsInstance))
        out = warehouses.deactivate_wms("W1", wl.DeactivateIn(), self.admin, self.db)
        self.assertEqual(out["deactivated"], [inst.id])
        self.assertEqual((self.wms.calls[-1]["method"], self.wms.calls[-1]["url"]), ("POST", BASE + "/api/v1/platform/tenants/w1/deactivate"))
        self.assertFalse(self.wms.tenants["w1"]["active"])
        self.db.refresh(inst)
        self.assertFalse(inst.active)
        self.refused(operations.authenticate_source, self.db, sent["ingest_key"], "ops:write", status=401)
        self.refused(wl.launch, inst.id, wl.LaunchIn(target="console"), self.admin, self.db, status=404)
        self.assertEqual(warehouses.get_warehouse("W1", self.admin, self.db)["wms"]["status"], "inactive")
        self.refused(warehouses.deactivate_wms, "W1", wl.DeactivateIn(), self.admin, self.db, status=404)
        # 开通 again: the same row, the same slug, both sides active
        again = self.provision()
        self.assertEqual((again["instance_id"], again["created_in_hr"]), (inst.id, False))
        self.assertTrue(self.wms.tenants["w1"]["active"])
        self.assertEqual(self.db.scalar(select(func.count(WmsInstance.id))), 1)
        operations.authenticate_source(self.db, self.wms.calls[-1]["json"]["ingest_key"], "ops:write")
        # the WMS is down: refused unless forced; forced stops it here and says so
        self.wms.fail = "network"
        self.refused(warehouses.deactivate_wms, "W1", wl.DeactivateIn(), self.admin, self.db, status=502)
        self.assertTrue(self.db.get(WmsInstance, inst.id).active)
        forced = warehouses.deactivate_wms("W1", wl.DeactivateIn(force=True), self.admin, self.db)
        self.assertTrue(forced["warnings"])
        self.assertFalse(self.db.get(WmsInstance, inst.id).active)
        self.assertIn("只在本系统停用", self.db.get(WmsInstance, inst.id).last_sync_error)
        # a 手工对接 instance is stopped on the WMS links page
        wl.create_instance(wl.InstanceIn(name="Kunde B", warehouse_code="W2", base_url=BASE, tenant_slug="kb", secret="t" * 40),
                           self.admin, self.db)
        self.assertIn("手工对接", self.refused(warehouses.deactivate_wms, "W2", wl.DeactivateIn(), self.admin, self.db, status=409))

    def test_status_reads_the_wms_without_secrets(self):
        self.provision(wms_mode="hub")
        out = warehouses.wms_status("W1", self.admin, self.db)
        remote = out["instances"][0]["remote"]
        self.assertEqual((remote["slug"], remote["wms_mode"], remote["managed_by"], remote["hr_linked"]), ("w1", "hub", "hr", True))
        self.assertNotIn("secret", json.dumps(out, default=str))
        self.wms.fail = "network"
        self.assertIn("连不上", warehouses.wms_status("W1", self.admin, self.db)["instances"][0]["remote_error"])
        self.refused(warehouses.wms_status, "W1", self.hr, self.db, status=403)

    def test_instance_without_warehouse_is_flagged_and_source_follows_the_warehouse(self):
        bare = wl.create_instance(wl.InstanceIn(name="Alt", base_url="https://old.example.com", tenant_slug="alt", secret="s" * 40),
                                  self.admin, self.db)
        self.assertTrue(bare["no_warehouse"])
        self.assertIn("没有对应的本系统仓库", bare["warning"])
        manual = wl.create_instance(wl.InstanceIn(name="Kunde A", warehouse_code="W1", base_url="https://a.example.com", tenant_slug="ka",
                                                  secret="s" * 40), self.admin, self.db)
        wl.pairing_code(manual["id"], fake_request(), self.admin, self.db)
        wl.update_instance(manual["id"], wl.InstanceIn(name="Kunde A", warehouse_code="W2", base_url="https://a.example.com", tenant_slug="ka"),
                           self.admin, self.db)
        src = self.db.get(IngestSource, self.db.get(WmsInstance, manual["id"]).ingest_source_id)
        self.assertEqual(src.default_warehouse, "W2")


class WmsModeMigrationTests(unittest.TestCase):
    """warehouses.wms_mode on an existing database: added once with default none; warehouses that already had an
    active WMS instance become hub; a later start never overwrites a mode."""

    OLD = ["CREATE TABLE warehouses (id INTEGER PRIMARY KEY, code VARCHAR(10) NOT NULL UNIQUE, name VARCHAR(100) NOT NULL)",
           "CREATE TABLE wms_instances (id INTEGER PRIMARY KEY, name VARCHAR(120) NOT NULL, warehouse_code VARCHAR(10), "
           "base_url VARCHAR(300) NOT NULL, tenant_slug VARCHAR(80) NOT NULL, secret_cipher TEXT NOT NULL, active BOOLEAN NOT NULL)",
           "INSERT INTO warehouses (id, code, name) VALUES (1, 'W1', 'Essen'), (2, 'W2', 'Dortmund'), (3, 'W3', 'Bochum')",
           "INSERT INTO wms_instances (id, name, warehouse_code, base_url, tenant_slug, secret_cipher, active) VALUES "
           "(1, 'A', 'W1', 'https://a', 'a', 'x', TRUE), (2, 'B', 'W2', 'https://b', 'b', 'x', FALSE), (3, 'C', NULL, 'https://c', 'c', 'x', TRUE)"]

    def check(self, engine):
        with engine.begin() as conn:
            for sql in self.OLD:
                conn.execute(text(sql))
        with engine.begin() as conn:
            self.assertTrue(database._add_warehouse_wms_mode(conn))
        with engine.begin() as conn:
            rows = dict(conn.execute(text("SELECT code, wms_mode FROM warehouses ORDER BY code")).all())
            self.assertEqual(rows, {"W1": "hub", "W2": "none", "W3": "none"})
            conn.execute(text("UPDATE warehouses SET wms_mode = 'stock' WHERE code = 'W2'"))
        with engine.begin() as conn:
            self.assertFalse(database._add_warehouse_wms_mode(conn))
            self.assertEqual(conn.execute(text("SELECT wms_mode FROM warehouses WHERE code = 'W2'")).scalar(), "stock")
            conn.execute(text("INSERT INTO warehouses (id, code, name) VALUES (4, 'W4', 'Neu')"))
            self.assertEqual(conn.execute(text("SELECT wms_mode FROM warehouses WHERE code = 'W4'")).scalar(), "none")

    def test_sqlite(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        self.check(engine)
        engine.dispose()

    def test_postgres(self):
        url = PG_URL.replace("postgresql://", "postgresql+psycopg2://", 1)
        name = f"t_wmsmode_{uuid.uuid4().hex[:10]}"
        try:
            admin = create_engine(url, connect_args={"connect_timeout": 3}, isolation_level="AUTOCOMMIT")
            with admin.connect() as c:
                c.execute(text(f'CREATE DATABASE "{name}"'))
        except Exception as exc:  # noqa: BLE001
            self.skipTest(f"PostgreSQL not reachable: {exc.__class__.__name__}")
        engine = create_engine(url.rsplit("/", 1)[0] + "/" + name, connect_args={"connect_timeout": 3})
        try:
            self.check(engine)
        finally:
            engine.dispose()
            with admin.connect() as c:
                c.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
            admin.dispose()


if __name__ == "__main__":
    unittest.main()
