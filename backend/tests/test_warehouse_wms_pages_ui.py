"""仓库 page, 客户仓 WMS and the appointment form (docs/HR与WMS仓库打通方案.md 3.a, 3.b, 3.f — HR frontend).

The pages are checked against the backend they call: the endpoints exist, every field a page sends is one the schema
accepts, the mode list and the scope rules are the backend's, and the texts the plan asks for are on the page."""
from __future__ import annotations

import re
import unittest
from pathlib import Path

from backend.models.warehouse import WMS_MODE_LABELS, WMS_MODES, Warehouse
from backend.routers import staffing, wms_links
from backend.routers import warehouses as warehouses_router
from backend.schemas.warehouse import WarehouseCreate, WarehouseUpdate

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "frontend" / "src"


def read(rel: str) -> str:
    return (SRC / rel).read_text(encoding="utf-8")


def routes(router) -> set[tuple[str, str]]:
    return {(method, route.path) for route in router.routes for method in route.methods}


def js_list(source: str, name: str) -> str:
    match = re.search(rf"const {name} = \[(.*?)\];", source, re.S)
    assert match, f"{name} not found"
    return match.group(1)


class WarehousePageTests(unittest.TestCase):
    page = read("pages/WarehouseRates.jsx")

    def test_menu_entry_is_called_仓库_and_keeps_route_and_key(self):
        nav = read("router/index.jsx")
        line = next(l for l in nav.splitlines() if "key: 'warehouses'" in l)
        self.assertIn("label: '仓库'", line)
        self.assertNotIn("labelKey", line)
        self.assertNotIn("labelKey: 'nav.warehouse_rates'", nav)  # the menu said 仓库价格配置
        app = read("App.jsx")
        self.assertIn('path="/warehouses"', app)
        self.assertIn("'/warehouses': 'warehouses'", app)

    def test_mode_choices_are_the_backend_modes_and_labels(self):
        found = re.findall(r"\['(\w+)', '([^']+)', '[^']*'\]", js_list(self.page, "WMS_MODES"))
        self.assertEqual(found, [(mode, WMS_MODE_LABELS[mode]) for mode in WMS_MODES])

    def test_flow_block_runs_from_building_the_warehouse_to_site_work(self):
        self.assertIn("import ProcessGuide from '../components/ProcessGuide.jsx'", self.page)
        self.assertIn("<ProcessGuide", self.page)
        labels = ["建仓库", "关联甲方", "设 WMS 模式", "开通 WMS", "派驻人员", "现场作业"]
        positions = [self.page.index(f"label: '{label}'") for label in labels]
        self.assertEqual(positions, sorted(positions), "the steps are out of order")

    def test_every_field_the_page_saves_is_accepted_by_the_backend(self):
        basic = re.findall(r"'(\w+)'", js_list(self.page, "BASIC_FIELDS"))
        self.assertEqual(set(basic), {"name", "zone", "biz_line", "status", "manager", "phone", "address",
                                      "latitude", "longitude", "clock_radius_m", "wms_mode"})
        self.assertNotIn("code", basic)  # the join key everywhere: never edited
        rates = re.findall(r"\['(rate_\w+)'", js_list(self.page, "RATE_FIELDS"))
        for field in basic + rates + ["capture_profile", "client_export_profile", "settlement_profile"]:
            self.assertIn(field, WarehouseUpdate.model_fields, field)
        create = re.search(r"const body = \{ code, (.*?) \};", self.page).group(1)
        for field in ["code", *re.findall(r"(\w+):", create), "name", "zone", "biz_line", "manager", "phone", "address"]:
            self.assertIn(field, WarehouseCreate.model_fields, field)

    def test_the_code_rule_fits_the_column_and_gives_a_valid_wms_warehouse_code(self):
        rule = re.search(r"export const CODE_RE = /(.+?)/;", self.page).group(1)
        self.assertEqual(rule, "^[A-Z0-9-]{2,10}$")
        self.assertEqual(Warehouse.__table__.c.code.type.length, 10)
        for code in ("DTM9", "QA1", "AMZ-DO1", "AB"):
            self.assertTrue(re.match(rule, code))
            self.assertTrue(wms_links.SLUG_RE.match(code.lower()), code)
        for bad in ("A", "AMZ_DO1", "TOOLONGCODE1", "dtm 9"):
            self.assertFalse(re.match(rule, bad), bad)

    def test_wms_buttons_call_the_provisioning_endpoints_with_fields_they_accept(self):
        have = routes(warehouses_router.router)
        for path in ("/api/v1/warehouses/{wh_ref}/wms/provision", "/api/v1/warehouses/{wh_ref}/wms/deactivate"):
            self.assertIn(("POST", path), have)
        self.assertIn(("GET", "/api/v1/warehouses/{wh_ref}/wms"), have)
        self.assertIn("/wms/provision`, { method: 'POST'", self.page)
        self.assertIn("/wms/deactivate`, { method: 'POST', body: { force: !!dialog.force }", self.page)
        for field in ("rotate", "adopt", "deployment_id"):
            self.assertIn(field, wms_links.ProvisionIn.model_fields)
            self.assertIn(f"body.{field}" if field == "deployment_id" else f"{field}", self.page)
        self.assertIn("force", wms_links.DeactivateIn.model_fields)
        for text in ("开通 WMS", "同步到 WMS", "停用 WMS", "会发生什么", "确认接管", "未配置 WMS 平台", "预置库位"):
            self.assertIn(text, self.page)

    def test_a_hand_made_wms_warehouse_is_offered_for_adoption(self):
        # the WMS answers 409 with this text (contract P1); HR passes it on as「WMS 拒绝了：…」with status 409
        wms_message = "这个 WMS 仓是手工建的，确认接管请加 adopt"
        self.assertIn(wms_message, (ROOT / "wms" / "ext" / "platform.py").read_text(encoding="utf-8"))
        self.assertIn('raise PlatformError(409, f"WMS 拒绝了：', (ROOT / "backend" / "routers" / "wms_links.py").read_text(encoding="utf-8"))
        rule = re.search(r"const isAdoptConflict = err => err\?\.status === 409 && /(.+?)/\.test\(err\.message \|\| ''\) && /(.+?)/\.test", self.page)
        self.assertTrue(rule)
        passed_on = "WMS 拒绝了：" + wms_message
        self.assertTrue(re.search(rule.group(1), passed_on) and re.search(rule.group(2), passed_on))
        self.assertIn("runProvision(true)", self.page)

    def test_legacy_prices_stay_but_are_labelled_as_a_fallback(self):
        self.assertIn("旧价格：只在没有工作包价时兜底，之后迁到合同价", self.page)
        self.assertIn("legacy_rates_hint", self.page)
        # shown only to the roles the backend gives the rates to
        self.assertEqual(set(re.findall(r"'(\w+)'", re.search(r"const RATE_ROLES = \[(.*?)\]", self.page).group(1))),
                         warehouses_router.RATE_READ_ROLES)

    def test_linked_customers_are_read_only_with_a_link_to_edit_them(self):
        self.assertIn("关联甲方（只读）", self.page)
        self.assertIn("navigate('/delivery-setup')", self.page)
        self.assertNotIn("customer-warehouse-links", self.page)  # never written from this page


class WmsLinksPageTests(unittest.TestCase):
    page = read("pages/WmsLinks.jsx")

    def test_deployment_registry_uses_the_admin_endpoints(self):
        have = routes(wms_links.router)
        for method, path in (("GET", "/api/v1/wms/deployments"), ("POST", "/api/v1/wms/deployments"),
                             ("PUT", "/api/v1/wms/deployments/{dep_id}"), ("DELETE", "/api/v1/wms/deployments/{dep_id}"),
                             ("POST", "/api/v1/wms/deployments/{dep_id}/test")):
            self.assertIn((method, path), have)
        for call in ("'/api/v1/wms/deployments'", "`/api/v1/wms/deployments/${depForm.id}`",
                     "`/api/v1/wms/deployments/${dep.id}/test`", "method: 'DELETE'"):
            self.assertIn(call, self.page)
        body = re.search(r"const body = \{ (name: depForm\.name.*?) \};", self.page, re.S).group(1)
        for field in re.findall(r"(\w+):", body):
            self.assertIn(field, wms_links.DeploymentIn.model_fields, field)

    def test_the_platform_key_is_write_only(self):
        self.assertRegex(self.page, r"(?s)df\('platform_key'.*?\{ type: 'password', autoComplete: 'new-password' \}")
        self.assertIn("platform_key: ''", self.page)        # editing starts empty: leaving it empty keeps the key
        self.assertIn("key_hint", self.page)
        self.assertNotRegex(self.page, r"\bd\.platform_key\b")   # a listed deployment never carries the key

    def test_instances_show_where_they_came_from_and_managed_ones_have_no_pairing_code(self):
        self.assertIn("inst.managed ? '自动开通 · HR 托管' : '手工对接'", self.page)
        managed_branch = self.page.index("{inst.managed\n")
        self.assertLess(managed_branch, self.page.index("生成对接码</button>"))
        self.assertIn("lockedForm", self.page)
        self.assertIn("disabled: lockedForm", self.page)
        self.assertIn("mz-btn-p", self.page)
        self.assertNotIn("mz-btn-primary", self.page)  # that class does not exist

    def test_flow_block_for_admins(self):
        self.assertIn("<ProcessGuide", self.page)
        for label in ("登记 WMS 部署", "测试连接", "在仓库页开通", "谁能进入", "一键进入"):
            self.assertIn(f"label: '{label}'", self.page)


class AppointmentFormTests(unittest.TestCase):
    page = read("pages/StaffingAssignments.jsx")

    def test_scope_types_per_role_are_the_backend_rules(self):
        block = re.search(r"export const SCOPE_TYPES_BY_ROLE = \{(.*?)\n\};", self.page, re.S).group(1)
        parsed = {role: set(re.findall(r"\['(\w+)'", rest)) for role, rest in re.findall(r"(\w+): \[(.*?)\],?\n", block + "\n")}
        self.assertEqual(parsed, {role: set(types) for role, types in staffing.SCOPE_TARGET_TYPES.items()})

    def test_customer_scope_may_be_limited_to_one_region(self):
        self.assertIn("region_code", staffing.StaffScopeAssignmentIn.model_fields)
        self.assertIn("region_code: form.scope_type === 'customer' && form.region_code ? form.region_code : null", self.page)
        self.assertIn("只管这个甲方在该片区的仓", self.page)
        self.assertIn("?.zones", self.page)  # the choices: the zones of this customer's linked sites
        self.assertIn("'甲方 ∩ 片区'", self.page)

    def test_flow_block(self):
        self.assertIn("<ProcessGuide", self.page)


class HouseRulesTests(unittest.TestCase):
    def test_no_model_or_vendor_names_in_the_pages(self):
        for rel in ("pages/WarehouseRates.jsx", "pages/WmsLinks.jsx", "pages/StaffingAssignments.jsx"):
            text = read(rel).lower()
            for word in ("claude", "anthropic", "openai", "gpt-", "gemini", "sonnet", "opus"):
                self.assertNotIn(word, text, f"{word} in {rel}")


if __name__ == "__main__":
    unittest.main()
