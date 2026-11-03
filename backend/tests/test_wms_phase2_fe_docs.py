"""Review R11b, HR frontend and documents (docs/HR与WMS仓库打通方案.md 4.0, 4.3, 4.7, 6.6, 6.7):

1. 仓库扫码作业 (MyJobs.jsx): the card asks POST /api/v1/wms/instances/{id}/launch {target: 'pda'} on the click and
   opens the link it gets; it never reads a sign-on link from the list (GET /api/v1/wms-links/mine carries none).
2. Service worker (vite.config.js): /api/v1/wms-links/mine and …/instances/{id}/launch are NetworkOnly, matched before
   the generic NetworkFirst /api/v1/ rule (Workbox takes the first match), so neither is ever answered from a cache.
3. 系统设置 › 客户仓 WMS：人员名单同步 (Settings.jsx): GET / PUT /api/v1/wms/roster-sync, the two confirmation boxes
   「已更新处理活动记录（VVT）」「已告知员工」 whose codes are the backend's, an explanation of what is sent and to whom,
   and a link to the VVT / employee-notice draft in the 知识库.
4. 仓库作业 (WarehouseOps.jsx): 「人员名单同步未开启」 with a link to the setting while the switch is off (the default).
5. Documents: the roster row and data table in the work-hub design §4; the VVT draft and the employee notice (Chinese and
   German), marked as a draft for the data protection adviser; the phase-2 status table of the integration plan; the
   knowledge catalogue (the new document; operators' WMS documents point to 仓库作业)."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.user import User
from backend.routers import knowledge as K
from backend.routers import wms_links as wl
from backend.services import settings_store
from backend.services import wms_downlink as dl
from backend.tests.test_wms_roster_downlink import keep_settings, restore_settings

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "frontend" / "src"
DOCS = ROOT / "docs"
ROSTER_DOC = "人员名单下发_处理活动记录与员工告知.md"


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def section(text: str, start: str, end: str) -> str:
    at = text.index(start)
    return text[at:text.index(end, at + len(start))]


def node() -> str:
    exe = shutil.which("node")
    if not exe:
        raise unittest.SkipTest("node not installed")
    return exe


# ── 1. the worker card asks for the link on the click ────────────────────────

class WorkerCardLaunchTests(unittest.TestCase):
    page = read(SRC / "pages" / "MyJobs.jsx")

    def test_the_click_asks_launch_for_a_one_time_link_and_opens_it(self):
        body = self.page[self.page.index("const openPda = async"):self.page.index("const act = async")]
        self.assertIn("api(`/api/v1/wms/instances/${site.instance_id}/launch`, { method: 'POST', token, body: { target: 'pda' } })", body)
        self.assertIn("window.location.assign(url)", body)
        self.assertEqual(wl.LaunchIn(target="pda").target, "pda")
        self.assertIn(("POST", "/api/v1/wms/instances/{inst_id}/launch"),
                      {(m, r.path) for r in wl.router.routes for m in r.methods})

    def test_no_link_is_ever_taken_from_the_list(self):
        for stale in ("pda_launch_url", "console_launch_url", "launch_expires_in", "_launch_url"):
            self.assertNotIn(stale, self.page)
        # a refusal (placement ended, WMS stopped) re-reads the list, so the card drops the site
        self.assertIn("if (e.status === 403 || e.status === 404) loadWms();", self.page)


# ── 2. the service worker never keeps them ───────────────────────────────────

class ServiceWorkerRuleTests(unittest.TestCase):
    config = read(ROOT / "frontend" / "vite.config.js")

    def first_rule(self, url: str, method: str = "GET") -> str:
        """The handler of the first runtimeCaching rule Workbox would use for this request (evaluated by node)."""
        start = self.config.index("runtimeCaching: [")
        array = self.config[start + len("runtimeCaching: "):self.config.index("\n        ],", start) + len("\n        ]")]
        script = (f"const rc = {array};\nconst url = {json.dumps(url)}, method = {json.dumps(method)};\n"
                  "const hit = rc.find(r => r.urlPattern.test(url) && (r.method || 'GET') === method);\n"
                  "process.stdout.write(hit ? hit.handler : 'none');")
        return subprocess.run([node(), "-e", script], capture_output=True, text=True, timeout=30, check=True).stdout

    def test_mine_and_launch_are_network_only_before_the_generic_rule(self):
        self.assertEqual(self.first_rule("https://hr.example.com/api/v1/wms-links/mine"), "NetworkOnly")
        self.assertEqual(self.first_rule("https://hr.example.com/api/v1/wms-links/mine?x=1"), "NetworkOnly")
        self.assertEqual(self.first_rule("https://hr.example.com/api/v1/wms/instances/7/launch", "POST"), "NetworkOnly")
        self.assertEqual(self.first_rule("https://hr.example.com/api/v1/wms/instances/7/launch"), "NetworkOnly")
        # everything else of the API keeps the cache for offline use
        self.assertEqual(self.first_rule("https://hr.example.com/api/v1/work-jobs/mine"), "NetworkFirst")
        self.assertEqual(self.first_rule("https://hr.example.com/api/v1/wms/instances"), "NetworkFirst")


# ── 3. the switch in 系统设置 ──────────────────────────────────────────────────

class RosterSwitchPageTests(unittest.TestCase):
    page = read(SRC / "pages" / "admin" / "Settings.jsx")

    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.addCleanup(restore_settings, keep_settings())
        settings_store.load(self.db)
        self.adm = User(username="adm", password_hash="x", display_name="Admin", role="admin", is_active=True)
        self.db.add(self.adm)
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_the_box_uses_the_endpoint_and_the_backend_codes(self):
        have = {(m, r.path) for r in wl.router.routes for m in r.methods}
        self.assertIn(("GET", "/api/v1/wms/roster-sync"), have)
        self.assertIn(("PUT", "/api/v1/wms/roster-sync"), have)
        self.assertIn("api('/api/v1/wms/roster-sync', { token })", self.page)
        self.assertIn("api('/api/v1/wms/roster-sync', { method: 'PUT', token, body })", self.page)
        self.assertIn("<RosterSyncBox token={token} />", self.page)
        self.assertIn('id="wms-roster-sync"', self.page)
        checks = dict(re.findall(r"(\w+): '([^']+)'", re.search(r"export const ROSTER_SYNC_CHECKS = \{(.*?)\};", self.page).group(1)))
        self.assertEqual(checks, {"vvt_updated": "已更新处理活动记录（VVT）", "employees_informed": "已告知员工"})
        self.assertEqual(set(checks), set(dl.ROSTER_CONFIRMATIONS))
        self.assertEqual(set(checks), set(wl.RosterSyncIn.model_fields) - {"enabled"})
        self.assertIn("const required = state?.required_confirmations || [];", self.page)

    def test_the_body_the_box_sends_switches_it_on_and_one_box_missing_is_refused(self):
        state = wl.get_roster_sync(self.adm, self.db)
        self.assertFalse(state["enabled"])          # off by default: the page shows the boxes and 「打开人员名单同步」
        # the page sends {enabled: true, <each required code>: checks[code] === true}
        self.assertIn("{ enabled: true, ...Object.fromEntries(required.map(c => [c.code, checks[c.code] === true])) }", self.page)
        codes = [c["code"] for c in state["required_confirmations"]]
        with self.assertRaises(HTTPException) as ctx:
            wl.set_roster_sync(wl.RosterSyncIn(enabled=True, **{codes[0]: True}), self.adm, self.db)
        self.assertEqual(ctx.exception.status_code, 422)
        self.db.rollback()
        self.assertIn("disabled={!ready || saving}", self.page)   # the button waits for both boxes
        on = wl.set_roster_sync(wl.RosterSyncIn(enabled=True, **{c: True for c in codes}), self.adm, self.db)
        self.assertTrue(on["enabled"] and all(on["confirmations"].values()))
        for key in ("enabled", "default", "changed_by", "changed_at", "confirmed_by", "confirmed_at", "confirmations", "note"):
            self.assertIn(key, on)
            self.assertIn(f"state.{key}", self.page)
        off = wl.set_roster_sync(wl.RosterSyncIn(enabled=False), self.adm, self.db)
        self.assertFalse(off["enabled"])
        self.assertIn("{ enabled: false }", self.page)

    def test_the_box_explains_what_goes_to_whom_and_links_the_draft(self):
        box = self.page[self.page.index("function RosterSyncBox"):self.page.index("function RosterNamePolicyBox")]
        for text in ("工号、显示名", "HR 账号号", "工人 / 组长", "客户门户和甲方账号永远看不到", "没有地址、证件、工资",
                     "处理活动记录（VVT，Art. 30 DSGVO）", "告知员工（Art. 13 DSGVO）", "已经建的账号保留"):
            self.assertIn(text, box)
        self.assertIn("export const ROSTER_SYNC_DOC = '/research?doc=wms_roster_vvt';", self.page)
        self.assertIn("navigate(ROSTER_SYNC_DOC)", box)
        self.assertIn("wms_roster_vvt", {c[0] for c in K.CATALOG})


# ── 4. 仓库作业 says when the switch is off ───────────────────────────────────

class WarehouseOpsRosterOffTests(unittest.TestCase):
    page = read(SRC / "pages" / "WarehouseOps.jsx")

    def test_the_hint_and_the_link_to_the_setting(self):
        self.assertIn("export const ROSTER_OFF = '人员名单同步未开启';", self.page)
        self.assertIn("api('/api/v1/wms/roster-sync', { token }).then(setRosterSync)", self.page)
        self.assertIn("const rosterOff = !!rosterSync && rosterSync.enabled !== true;", self.page)
        self.assertIn("{rosterOff && (", self.page)
        self.assertIn("navigate('/settings#wms-roster-sync')", self.page)
        self.assertIn("window.location.hash === '#wms-roster-sync'", read(SRC / "pages" / "admin" / "Settings.jsx"))
        # the readers of the switch are the page's POLICY_READERS
        readers = set(re.findall(r"'(\w+)'", re.search(r"const POLICY_READERS = \[(.*?)\];", self.page).group(1)))
        self.assertEqual(readers, wl.ROSTER_SYNC_READERS)

    def test_the_flow_step_does_not_claim_accounts_are_made_while_off(self):
        step = self.page[self.page.index("{ label: '人员名单自动同步'"):self.page.index("{ label: '派工'")]
        self.assertIn("rosterOff ? ROSTER_OFF", step)
        self.assertIn("工人第一次从 HR 进入时才建号", step)
        self.assertIn("rosterOff ? '' : `今天能在这个仓干活的人", step)   # the auto-account sentence only when on


# ── 5. documents ──────────────────────────────────────────────────────────────

class RosterDocumentTests(unittest.TestCase):
    doc = read(DOCS / ROSTER_DOC)

    def test_marked_as_a_draft_for_the_adviser(self):
        head = self.doc.split("\n## ", 1)[0]
        self.assertIn("草稿，需数据保护顾问确认", head)
        self.assertIn("默认关", head)

    def test_vvt_entry_has_the_parts_of_art_30(self):
        vvt = section(self.doc, "## 2. 处理活动记录", "## 3.")
        self.assertIn("Art. 30 Abs. 1 DSGVO", vvt)
        for part in ("a) 负责人", "b) 目的", "c) 涉及的人", "c) 数据类别", "d) 接收方", "e) 第三国传输", "f) 删除期限",
                     "g) 技术和组织措施（Art. 32）", "法律依据"):
            self.assertIn(f"| {part}", vvt)
        self.assertIn("**需确认：数据保护顾问。**", vvt)
        self.assertIn(f"`KEEP_SNAPSHOTS`（现在 {self.keep()}）", vvt)

    def keep(self) -> int:
        return int(re.search(r"^KEEP_SNAPSHOTS = (\d+)", read(ROOT / "wms" / "ext" / "hrsync.py"), re.M).group(1))

    def test_employee_notice_in_chinese_and_german(self):
        notice = section(self.doc, "## 3. 员工告知（Art. 13 DSGVO）", "## 4.")
        zh, de = section(notice, "### 3.1 中文", "### 3.2"), notice[notice.index("### 3.2 Deutsch"):]
        for text in ("工号", "名 + 姓的首字母", "甲方、卖家和客户门户**看不到**", "Art. 15", "Art. 77"):
            self.assertIn(text, zh)
        for text in ("Information nach Art. 13 DSGVO", "Personalnummer", "Kundenportal", "Art. 15 DSGVO", "Art. 77"):
            self.assertIn(text, de)

    def test_the_fields_are_the_roster_fields(self):
        flow = section(self.doc, "## 1.", "## 2.")
        for text in ("工号", "显示名", "HR 账号号", "角色（工人 / 组长）", "永远不带"):
            self.assertIn(text, flow)
        self.assertIn("已更新处理活动记录（VVT）", self.doc)
        self.assertIn("已告知员工", self.doc)


class WorkHubDataTableTests(unittest.TestCase):
    doc = read(DOCS / "WMS作业中枢与仓库方系统对接方案.md")

    def test_section_four_has_the_roster_row_and_its_data_table(self):
        four = section(self.doc, "## 四、功能分工表", "## 五、")
        self.assertRegex(four, r"\n\| 人员名单（今天谁能在这个仓干活） \| \*\*HR\*\*")
        table = section(four, "**人员名单这条数据流**", "\n\n---")
        rows = dict(re.findall(r"^\| (字段|谁在名单里|用途|接收方|保存期|开关|法律依据) \| (.*) \|$", table, re.M))
        self.assertEqual(set(rows), {"字段", "谁在名单里", "用途", "接收方", "保存期", "开关", "法律依据"})
        for field in ("`emp_no`", "`display_name`", "`wms_roster_name_policy`", "`hr_user_id`", "`role`"):
            self.assertIn(field, rows["字段"])
        self.assertIn("永远不给客户账号", rows["接收方"])
        self.assertIn("只给 WMS 里我们员工用的界面", rows["接收方"])
        keep = int(re.search(r"^KEEP_SNAPSHOTS = (\d+)", read(ROOT / "wms" / "ext" / "hrsync.py"), re.M).group(1))
        self.assertIn(f"最近 {keep} 份快照", rows["保存期"])
        self.assertIn("WMS 账号行", rows["保存期"])
        self.assertIn("需确认：数据保护顾问", rows["法律依据"])
        self.assertIn(f"`docs/{ROSTER_DOC}`", table)


class PhaseTwoStatusTests(unittest.TestCase):
    doc = read(DOCS / "HR与WMS仓库打通方案.md")

    def test_status_table_lists_built_files_and_tests(self):
        table = section(self.doc, "### 4.0 阶段 2 状态表", "### 4.1")
        rows = {m.group(1): m.group(2) for m in re.finditer(r"^\| (4\.[1-7]) [^|]*\|[^|]*\| (.*)$", table, re.M)}
        self.assertEqual(sorted(rows), [f"4.{i}" for i in range(1, 8)])
        for item, rest in rows.items():
            status, files = [c.strip() for c in rest.split("|")[:2]]
            self.assertTrue(status.startswith("已完成"), f"{item}: {status}")
            paths = re.findall(r"`([\w./-]+\.(?:py|jsx|js|json|md|html))`", files)
            self.assertTrue(paths, f"{item}: no files listed")
            for rel in paths:
                self.assertTrue((ROOT / rel).exists(), f"{item}: {rel} does not exist")
            self.assertTrue(any("/tests/" in p for p in paths), f"{item}: no test listed")
        self.assertIn("**开关默认关**", rows["4.1"])
        self.assertIn("还没做", table)
        self.assertIn("「人员名单同步未开启」", table)

    def test_the_switch_and_the_draft_are_named_where_the_plan_asked_for_them(self):
        self.assertNotIn("阶段 2、3 还没开始", self.doc)
        self.assertNotIn("全部未开始。阶段 1 上线", self.doc)
        phases = section(self.doc, "### 3.1 三个阶段", "### 3.2")
        self.assertNotRegex(phases, r"\| 阶段 2 \|[^\n]*\| 未开始 \|")
        for part in (section(self.doc, "### 6.6 数据保护", "### 6.7"), section(self.doc, "### 2.6", "## 3.")):
            self.assertIn(f"`docs/{ROSTER_DOC}`", part)
        self.assertIn("「系统设置 › 客户仓 WMS：人员名单同步」（默认关）", section(self.doc, "### 6.7 回滚", "## 7."))


class KnowledgeCatalogueTests(unittest.TestCase):
    def test_the_draft_is_in_the_catalogue(self):
        entry = {c[0]: c for c in K.CATALOG}["wms_roster_vvt"]
        self.assertEqual(entry[4], ROSTER_DOC)
        self.assertTrue((DOCS / entry[4]).exists())
        self.assertIn(("系统设置 › 人员名单同步", "/settings#wms-roster-sync"), entry[5])
        self.assertIn("草稿，需数据保护顾问确认", entry[3])

    def test_operators_wms_documents_point_to_warehouse_ops(self):
        by_key = {c[0]: c for c in K.CATALOG}
        for key in ("wms_work_hub", "wms_warehouse_link", "reverse_repair", "reverse_defaults"):
            pages = dict((path, label) for label, path in by_key[key][5])
            self.assertEqual(pages.get("/warehouse-ops"), "仓库作业", key)
            if "/wms-links" in pages:   # kept only as the admin's advanced settings
                self.assertEqual(pages["/wms-links"], "客户仓 WMS（高级设置）", key)

    def test_every_linked_page_is_a_route_of_the_app(self):
        app = read(SRC / "App.jsx")
        routes = set(re.findall(r'<Route path="([^"]+)"', app))
        for c in K.CATALOG:
            for label, path in c[5]:
                bare = re.split(r"[?#]", path)[0]
                self.assertIn(bare, routes, f"{c[0]}: {label} → {path}")


class HouseRuleTests(unittest.TestCase):
    def test_no_model_or_vendor_names_in_what_this_round_wrote(self):
        texts = {ROSTER_DOC: read(DOCS / ROSTER_DOC), "vite.config.js": read(ROOT / "frontend" / "vite.config.js"),
                 "wms_roster_vvt": json.dumps({c[0]: c for c in K.CATALOG}["wms_roster_vvt"], ensure_ascii=False)}
        settings = read(SRC / "pages" / "admin" / "Settings.jsx")
        texts["RosterSyncBox"] = settings[settings.index("function RosterSyncBox"):settings.index("function RosterNamePolicyBox")]
        for name, text in texts.items():
            for word in ("claude", "anthropic", "openai", "gpt-", "gemini", "sonnet", "opus"):
                self.assertNotIn(word, text.lower(), f"{word} in {name}")


if __name__ == "__main__":
    unittest.main()
