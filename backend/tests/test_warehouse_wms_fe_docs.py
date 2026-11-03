"""仓库 page, 客户仓 WMS and the HR ↔ WMS documents after the phase-1 review (docs/HR与WMS仓库打通方案.md 3.2, 3.f, 6.2).

Each test pins one finding: the page or the document said something the code does not do (or missed what it does). The
pages are checked as source text against the backend they call, the documents against the code they describe."""
from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

from backend.routers import wms_links

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "frontend" / "src"


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def section(text: str, start: str, end: str) -> str:
    """The part of a document from the heading `start` up to the next heading `end`."""
    begin = text.index(start)
    return text[begin:text.index(end, begin + len(start))]


WMS_LINKS_SRC = read(ROOT / "backend" / "routers" / "wms_links.py")
WAREHOUSES_SRC = read(ROOT / "backend" / "routers" / "warehouses.py")
PLATFORM_SRC = read(ROOT / "wms" / "ext" / "platform.py")


class NavLabelTests(unittest.TestCase):
    def test_the_warehouse_label_says_warehouses_not_warehouse_prices(self):
        # the menu became「仓库」; the same key still labels the warehouse count on the dashboard
        self.assertIn("t('nav.warehouse_rates')", read(SRC / "pages" / "Dashboard.jsx"))
        expected = {"zh": "仓库", "en": "Warehouses", "de": "Lager", "ar": "المستودعات"}
        for lang, text in expected.items():
            self.assertEqual(json.loads(read(SRC / "i18n" / f"{lang}.json"))["nav.warehouse_rates"], text, lang)
        price_words = {"hu": "díj", "pl": "stawk", "tr": "tarif", "vi": "giá"}
        for lang, word in price_words.items():
            self.assertNotIn(word, json.loads(read(SRC / "i18n" / f"{lang}.json"))["nav.warehouse_rates"].lower(), lang)


class WmsDeploymentTableTests(unittest.TestCase):
    page = read(SRC / "pages" / "WmsLinks.jsx")

    def test_last_check_cell_is_narrow_and_wraps(self):
        cell = re.search(r"<td style=\{\{ (maxWidth: \d+[^}]*) \}\}>\{d\.last_check_at", self.page)
        self.assertTrue(cell, "the 最近测试 cell has no width limit")
        self.assertIn("maxWidth: 280", cell.group(1))
        self.assertIn("whiteSpace: 'normal'", cell.group(1))
        self.assertIn("overflowWrap: 'anywhere'", cell.group(1))

    def test_last_check_shows_pass_or_fail_and_the_reason(self):
        # the backend stores「通过：…」/「失败：…」(last_check_result); the page splits it into the verdict and the reason
        self.assertIn('("通过：" if ok else "失败：")', WMS_LINKS_SRC)
        self.assertIn("export const checkVerdict = text =>", self.page)
        self.assertIn(r".replace(/^(通过|失败)[：:]\s*/, '')", self.page)
        self.assertIn("checkVerdict(d.last_check_result)", self.page)
        self.assertIn("{v.label}", self.page)
        self.assertIn("{v.reason}", self.page)

    def test_connection_test_toast_says_pass_or_fail(self):
        self.assertIn("toast(`${r.ok ? '通过' : '失败'}：${r.message}`, r.ok ? 'ok' : 'err')", self.page)

    def test_test_step_help_matches_the_ping(self):
        # GET /api/v1/platform/ping: a 404 (platform API off) is a failure now, not a pass
        self.assertIn("能连上，但平台接口没有开启（WMS 没配 WMS_PLATFORM_KEY）", WMS_LINKS_SRC)
        self.assertNotIn("平台密钥没被拒绝才算通过", self.page)
        help_text = re.search(r"label: '测试连接'.*?help: '([^']+)'", self.page, re.S).group(1)
        for part in ("平台接口", "WMS_PLATFORM_KEY", "平台密钥"):
            self.assertIn(part, help_text)

    def test_changing_the_address_asks_for_the_platform_key_again(self):
        moved = "改了 WMS 地址请重新填写平台密钥"
        self.assertIn(f'HTTPException(400, "{moved}")', WMS_LINKS_SRC)
        # the same comparison as the backend: trimmed, trailing slashes removed (body.base_url.strip().rstrip("/"))
        self.assertIn('body.base_url.strip().rstrip("/")', WMS_LINKS_SRC)
        self.assertIn(r"const normUrl = url => String(url || '').trim().replace(/\/+$/, '');", self.page)
        self.assertIn("const depMoved = !!depOrig && normUrl(depForm.base_url) !== normUrl(depOrig.base_url);", self.page)
        save = re.search(r"const saveDep = async \(\) => \{(.*?)\n  \};", self.page, re.S).group(1)
        self.assertIn(f"if (depMoved && !key) {{ toast('{moved}', 'err'); return; }}", save)
        self.assertLess(save.index("depMoved && !key"), save.index("await api("))
        self.assertIn("depMoved ? '平台密钥（改了地址，必须重新填写", self.page)

    def test_address_rule_is_the_backend_rule(self):
        self.assertIn(wms_links.DEPLOYMENT_URL_HINT, self.page)
        self.assertIn(r"/^https:\/\/[^\s/]+/.test(url) || /^http:\/\/localhost(:\d+)?(\/|$)/.test(url)", self.page)


class WarehousePageTests(unittest.TestCase):
    page = read(SRC / "pages" / "WarehouseRates.jsx")

    def test_the_open_button_says_reopen_after_a_stop(self):
        self.assertIn("rates?.wms?.status === 'inactive'", self.page)
        self.assertIn(".filter(i => i.managed && !i.active)", self.page)
        self.assertIn("{managedInst ? '同步到 WMS' : reopenInst ? '重新开通 WMS' : '开通 WMS'}", self.page)
        # the confirm dialog opens on the stopped instance's deployment and WMS warehouse code
        self.assertIn("deployment_id: managedInst?.deployment_id || reopenInst?.deployment_id || def?.id || ''", self.page)
        self.assertIn("slug: managedInst?.tenant_slug || reopenInst?.tenant_slug || rates.code.toLowerCase()", self.page)

    def test_the_result_title_is_what_the_backend_did(self):
        self.assertIn('what = "开通" if created_here or adopting_manual else ("重新开通" if reopening else "同步")', WMS_LINKS_SRC)
        self.assertIn('"reopened": reopening, "what": what', WMS_LINKS_SRC)
        self.assertIn("const what = r.what || (syncing ? '同步' : reopening ? '重新开通' : '开通');", self.page)
        self.assertIn("title={`已${what} · ${rates.code}`}", self.page)
        self.assertNotIn("syncing ? '已同步' : '已开通'", self.page)

    def test_direct_links_are_the_wms_login_and_the_hr_entry_is_recommended(self):
        self.assertIn('"console_url": f"{base}/console?slug={slug}", "pda_url": f"{base}/pda?slug={slug}"', PLATFORM_SRC)
        result = self.page[self.page.index("if (dialog.step === 'result') {"):self.page.index("if (dialog.step === 'adopt') {")]
        self.assertIn("enter(r.instance_id, 'console')", result)
        self.assertIn("enter(r.instance_id, 'pda')", result)
        self.assertIn("进入 WMS 后台", result)
        self.assertIn("进入 PDA", result)
        self.assertIn("推荐", result)
        self.assertIn("WMS 登录页（后台）", result)
        self.assertIn("WMS 登录页（PDA）", result)
        self.assertIn("?slug=", result)
        self.assertNotIn(">WMS 后台地址<", result)
        self.assertNotIn(">PDA 地址<", result)

    def test_the_stop_dialog_points_to_reopen(self):
        self.assertIn("WMS 里的数据都保留，以后点「重新开通 WMS」即可恢复", self.page)

    def test_the_code_stays_upper_case_and_the_rule_is_the_backend_rule(self):
        schema = read(ROOT / "backend" / "schemas" / "warehouse.py")
        rule = "仓库代码只能用英文字母、数字和横线（-），2 到 10 位，例如 DO1 或 ESN-2"
        self.assertIn(rule, schema)
        self.assertIn(rule, self.page)
        self.assertIn(r"code: e.target.value.toUpperCase().replace(/\s/g, '')", self.page)
        self.assertIn("textTransform: 'uppercase'", self.page)
        # a 422 from the backend reads「code: Value error, 仓库代码只能…」: the page shows the rule only
        self.assertIn(r"String(message || '').replace(/(^|；)[\w.]*:? ?Value error, /g, '$1')", self.page)
        self.assertIn("toast(plainError(e.message), 'err')", self.page)


class PlanDocumentTests(unittest.TestCase):
    doc = read(ROOT / "docs" / "HR与WMS仓库打通方案.md")

    def test_key_leak_procedure_rotates_the_keys(self):
        leak = section(self.doc, "### 6.2 平台密钥", "### 6.3")
        self.assertIn("对所有 HR 托管的仓各点一次「同步并更换密钥」（只点「同步」不换钥匙）", leak)
        self.assertNotIn("每次同步都会换推送密钥和单点登录密钥", self.doc)

    def test_sync_resends_the_same_keys_as_the_code_does(self):
        # the code: a sync re-sends the stored keys; only rotate makes new ones
        self.assertIn("_decrypt_or_none(inst.ingest_key_cipher)", WMS_LINKS_SRC)
        self.assertIn("sso_secret = None if body.rotate or inst is None", WMS_LINKS_SRC)
        part = section(self.doc, "### 3.f", "### 3.g")
        self.assertIn("`WmsInstance.ingest_key_cipher`", part)
        self.assertIn("同步把同一套钥匙再发一次", part)
        self.assertIn("同步并更换密钥", part)
        for stale in ("HR 只存推送密钥的哈希，没法重发旧的", "每次同步都换一次"):
            self.assertNotIn(stale, self.doc)

    def test_only_admins_open_sync_and_stop(self):
        self.assertIn('raise HTTPException(403, "只有管理员可以开通、同步或停用 WMS")', WAREHOUSES_SRC)
        self.assertNotIn("admin 和运营总监", self.doc)
        self.assertIn("**开通 / 同步 / 停用**（只有 admin", section(self.doc, "### 3.f", "### 3.g"))

    def test_a_stopped_warehouse_is_stopped_with_the_stop_button(self):
        self.assertIn('raise HTTPException(422, "仓库已停用，不能开通 WMS")', WMS_LINKS_SRC)
        self.assertIn("仓库已停用，但 WMS 还开着：请点「停用 WMS」", WAREHOUSES_SRC)
        for stale in ("仓库停用后点同步", "仓库停用，点同步", "`active` = 仓库是不是启用"):
            self.assertNotIn(stale, self.doc)
        self.assertIn("仓库停用，点「停用 WMS」", self.doc)

    def test_status_table_is_filled_in_from_the_code(self):
        self.assertNotIn("不表示已经做完", self.doc)
        table = section(self.doc, "### 3.2 阶段 1 状态表", "### 3.3")
        rows = {m.group(1): m.group(2) for m in re.finditer(r"^\| ([a-g]) [^|]*\|[^|]*\| (.*)$", table, re.M)}
        self.assertEqual(sorted(rows), list("abcdefg"))
        for item, rest in rows.items():
            status, files = [c.strip() for c in rest.split("|")[:2]]
            self.assertTrue(status.startswith("已完成"), f"{item}: {status}")
            paths = re.findall(r"`([\w./-]+\.(?:py|jsx|json|md))`", files)
            self.assertTrue(paths, f"{item}: no files listed")
            for rel in paths:
                self.assertTrue((ROOT / rel).exists(), f"{item}: {rel} does not exist")
            if item != "g":
                self.assertTrue(any("/tests/" in p for p in paths), f"{item}: no test listed")
        self.assertNotIn("实施中", table)
        self.assertIn("还没做", table)  # what is left is listed honestly, next to what is done

    def test_phase_table_and_deployment_sentences_follow(self):
        self.assertNotIn("| 实施中 |", section(self.doc, "### 3.1 三个阶段", "### 3.2"))
        self.assertNotIn("里的说法要跟着改", self.doc)


class PairingDocumentTests(unittest.TestCase):
    doc = read(ROOT / "docs" / "WMS对接HR说明.md")

    def test_new_warehouses_are_opened_with_one_click(self):
        self.assertIn("一键开通", self.doc)
        self.assertIn("「仓库」页", self.doc)
        self.assertIn("开通 WMS", self.doc)
        self.assertIn("手工对接", self.doc)  # the pairing code stays for hand-made instances
        self.assertLess(self.doc.index("一键开通"), self.doc.index("## 三、三步") if "## 三、三步" in self.doc else len(self.doc))

    def test_the_login_page_rule_is_the_current_one(self):
        self.assertNotIn("没指定就取第一个已对接的仓库", self.doc)
        self.assertIn("WMS_HR_URL", self.doc)


class WmsDeploymentModelTests(unittest.TestCase):
    def test_default_is_one_shared_multi_warehouse_deployment_managed_from_hr(self):
        for rel in ("wms/README.md", "wms/PARTNER_WMS_TEMPLATE.md"):
            text = read(ROOT / rel)
            intro = text.split("\n\n")[1]
            self.assertIn("one shared multi-warehouse deployment", intro, rel)
            self.assertIn("from HR", intro, rel)
            self.assertIn("only when a client contract requires it", intro, rel)
            for stale in ("for each partner warehouse;", "one independent WMS instance per partner warehouse"):
                self.assertNotIn(stale, text, rel)
        readme = read(ROOT / "wms" / "README.md")
        self.assertNotIn("For every partner warehouse, create a **new Web Service", readme)
        self.assertIn("WMS_PLATFORM_KEY", readme)
        template = read(ROOT / "wms" / "PARTNER_WMS_TEMPLATE.md")
        self.assertNotIn("1. A deployment has one partner warehouse and a separately provisioned database.", template)


if __name__ == "__main__":
    unittest.main()
