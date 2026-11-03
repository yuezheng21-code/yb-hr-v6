"""HR↔WMS warehouse link phase 1, WMS screens (checker findings of the fix round):

  · 登录页 (W.boot, every WMS page): HR's 开通 hands out /console?slug=<warehouse>. The page reads ?slug=, asks
    /api/v1/instance?slug=<it> (a shared deployment answers HR links only for the warehouse named), fills 仓库代码 with it
    read-only and shows 「用集团账号登录」 from hr_login_url. A code typed by hand asks again for that warehouse. A 停用
    warehouse says so; a link that is not http(s) is never put on the page.
  · 异常中心 › 转 HR 工单 (console hrTicket): /api/v1/instance?slug=<W.me.tenant_slug>, so a shared deployment finds the
    signed-in warehouse's HR ticket address.
  · 系统设置 › 对接 HR 系统: an HR-managed warehouse (managed_by 'hr') gets 「这个仓由 HR 托管：…」 instead of the paste box,
    连接 / 断开 and the manual ERP key; the card's flow (W.guide) follows HR 开通 instead of 对接码. Records HR refused
    (「HR 拒收：…」) are counted, explained and can be sent again (重试).
  · 智能体模型（AI）: the scope note (default / own / inherited) is shown; a warehouse scope never pre-fills the address and
    sends base_url only together with its own api_key; the server's 400 detail reaches the admin.
The page code runs under node (tests/ui_harness.js: a minimal DOM, every fetch answered by the test), and the keys the
screens read are checked against the server (contract)."""
import json
import os
import re
import shutil
import subprocess
import tempfile
import uuid

if "DATABASE_URL" not in os.environ:
    _db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    _db.close()
    os.environ["DATABASE_URL"] = f"sqlite:///{_db.name}"
os.environ.setdefault("WMS_JWT_SECRET", "test-signing-secret-with-at-least-thirty-two-bytes")
os.environ.setdefault("WMS_ENCRYPTION_KEY", "xwzV7jz3fZ0y4S-PwWz4a5mC_BPM2Ry2fQbqE3mR9o0=")
os.environ["WMS_DISABLE_MONITOR"] = "1"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

import main  # noqa: E402

client = TestClient(main.app)
HARNESS = os.path.join(os.path.dirname(__file__), "ui_harness.js")
HR_MANAGED = "这个仓由 HR 托管：连接、换钥匙、停用都在 HR 的仓库页操作"
HR_URL = "https://hr.example.com"
RUN = uuid.uuid4().hex[:6]
PASSWORD = "Password-123456!"
KEY = "plat-" + "u" * 40
needs_node = pytest.mark.skipif(not shutil.which("node"), reason="node not installed")


def node(probe: str, data: dict) -> dict:
    """Run `probe` (an async function body: t = harness page, D = data) under node; returns what it returns."""
    script = (f"const H = require({json.dumps(HARNESS)});\nconst D = JSON.parse(process.argv[1]);\n"
              f"(async () => {{\n{probe}\n}})().then(r => {{ console.log('@@' + JSON.stringify(r)); }},"
              " e => { console.log('@@' + JSON.stringify({error: String(e && e.stack || e)})); });")
    r = subprocess.run(["node", "-e", script, json.dumps(data)], capture_output=True, text=True, timeout=60)
    line = next((x for x in r.stdout.splitlines()[::-1] if x.startswith("@@")), None)
    assert line, (r.stdout, r.stderr)
    out = json.loads(line[2:])
    assert "error" not in out, out["error"]
    return out


def block(src: str, start: str) -> str:
    """The source from `start` to the brace that closes the first '{' after it (function / arrow body)."""
    i = src.index(start)
    j = src.index("{", i)
    depth = 0
    for k in range(j, len(src)):
        if src[k] == "{":
            depth += 1
        elif src[k] == "}":
            depth -= 1
            if depth == 0:
                return src[i:k + 1]
    raise AssertionError("unbalanced: " + start)


# ── 登录页: ?slug= → /api/v1/instance?slug= ─────────────────────────────────────

BOOT = """
const t = H.page({search: D.search, routes: D.routes});
t.load('v2.js');
const root = new t.El('div', {id: 'root'}); t.document.body.appendChild(root);
let me = null;
t.ctx.W.boot(root, ['admin', 'worker'], 'Segen WMS 管理后台').then(m => { me = m; });
await t.settle();
const lt = t.$('#lt'), lhr = t.$('#lhr'), lm = t.$('#lm');
const first = {calls: t.calls.map(c => c.method + ' ' + c.path), lt: lt.value, readOnly: lt.readOnly, lhrHidden: lhr.hidden,
  lhrHref: lhr.href, lm: lm.textContent, ticket: (lhr.after_[0] || {}).href || ''};
if (D.type !== undefined && !lt.readOnly) {
  lt.value = D.type; if (lt.onchange) lt.onchange(); if (lt.oninput) lt.oninput();
  await t.settle();
}
const second = {calls: t.calls.map(c => c.method + ' ' + c.path), lhrHidden: lhr.hidden, lhrHref: lhr.href};
let login = null;
if (D.login) {
  t.$('#lu').value = 'boss'; t.$('#lp').value = 'pw';
  t.$('#lb').onclick(); await t.settle();
  login = (t.calls.find(c => c.path === '/api/v1/auth/login') || {}).body || null;
}
return {first, second, login, me};
"""


def instance(**over) -> dict:
    data = {"service": "standalone-wms", "tenant_slug": "", "hr_login_url": "", "hr_ticket_url": ""}
    data.update(over)
    return data


def boot_routes(by_slug: dict, plain: dict) -> list:
    routes = [{"method": "GET", "path": f"/api/v1/instance?slug={s}", "body": b} for s, b in by_slug.items()]
    routes.append({"method": "GET", "path": "/api/v1/instance", "body": plain})
    routes += [{"method": "POST", "path": "/api/v1/auth/login", "body": {"access_token": "tok", "token_type": "bearer"}},
               {"method": "GET", "path": "/api/v1/me", "body": {"role": "admin", "tenant_slug": "qa1", "display_name": "Boss"}}]
    return routes


@needs_node
def test_login_page_reads_the_slug_of_the_address_and_asks_for_that_warehouse():
    own = instance(hr_login_url=f"{HR_URL}/login?entry=wms", hr_ticket_url=f"{HR_URL}/tickets?from=wms")
    out = node(BOOT, {"search": "?slug=QA1", "routes": boot_routes({"qa1": own}, instance()), "login": True})
    first = out["first"]
    assert first["calls"] == ["GET /api/v1/instance?slug=qa1"], first["calls"]  # never the slug-less question
    assert first["lt"] == "qa1" and first["readOnly"] is True
    assert first["lhrHidden"] is False and first["lhrHref"] == f"{HR_URL}/login?entry=wms"
    assert first["ticket"] == f"{HR_URL}/tickets?from=wms"
    assert out["login"]["tenant_slug"] == "qa1" and out["me"]["tenant_slug"] == "qa1"


@needs_node
def test_login_page_without_slug_asks_again_for_a_code_typed_by_hand():
    deployment = instance(hr_login_url="https://group-hr.example.com/login?entry=wms")
    typed = instance(hr_login_url=f"{HR_URL}/login?entry=wms")
    out = node(BOOT, {"search": "", "routes": boot_routes({"hand-wh": typed}, deployment), "type": "Hand-WH"})
    first, second = out["first"], out["second"]
    assert first["calls"] == ["GET /api/v1/instance"] and first["lt"] == "" and first["readOnly"] is False
    assert first["lhrHref"] == "https://group-hr.example.com/login?entry=wms"  # the deployment's HR (WMS_HR_URL)
    assert second["calls"][-1] == "GET /api/v1/instance?slug=hand-wh", second["calls"]
    assert second["lhrHidden"] is False and second["lhrHref"] == f"{HR_URL}/login?entry=wms"


@needs_node
def test_login_page_ignores_a_bad_slug_and_unsafe_links_and_says_when_a_warehouse_is_stopped():
    out = node(BOOT, {"search": "?slug=%3Cscript%3E", "routes": boot_routes({}, instance(hr_login_url="javascript:alert(1)"))})
    first = out["first"]
    assert first["calls"] == ["GET /api/v1/instance"] and first["lt"] == "" and first["readOnly"] is False
    assert first["lhrHidden"] is True and "javascript" not in first["lhrHref"]
    stopped = instance(inactive=True)
    out = node(BOOT, {"search": "?slug=esn", "routes": boot_routes({"esn": stopped}, instance())})
    assert out["first"]["lt"] == "esn" and out["first"]["lhrHidden"] is True
    assert main.TENANT_INACTIVE in out["first"]["lm"]


# ── 异常中心 › 转 HR 工单 ───────────────────────────────────────────────────────

@needs_node
def test_console_hr_ticket_asks_instance_for_the_signed_in_warehouse():
    src = client.get("/console").text
    code = "let hrTicketUrl = null;\n" + block(src, "const hrTicket = async () =>") + ";\n"
    probe = """
const t = H.page({routes: D.routes});
t.load('v2.js');
t.run('W.me = {role: "admin", tenant_slug: "qa1"};');
t.run(D.code + 'globalThis.hrTicket = hrTicket;');
const url = await t.ctx.hrTicket();
return {url, calls: t.calls.map(c => c.path)};
"""
    routes = [{"path": "/api/v1/instance?slug=qa1", "body": instance(hr_ticket_url=f"{HR_URL}/tickets?from=wms")},
              {"path": "/api/v1/instance", "body": instance()}]
    out = node(probe, {"code": code, "routes": routes})
    assert out["calls"] == ["/api/v1/instance?slug=qa1"] and out["url"] == f"{HR_URL}/tickets?from=wms"


# ── 系统设置 › 对接 HR 系统 ─────────────────────────────────────────────────────

SETTINGS = """
const t = H.page({routes: D.routes});
t.load('v2.js'); t.load('sys.js');
const mainEl = t.consoleGlobals();
t.run('W.me = {role: "admin", tenant_slug: "qa1"};');
await t.ctx.SYS.settings();
await t.settle();
const labels = t.acts.map(a => a.label);
const res = {html: mainEl.innerHTML, labels, ai: (t.$('#aiCard') || {}).innerHTML || ''};
if (D.click) {
  const before = t.calls.length;
  const a = t.acts.filter(x => x.label === D.click).pop();
  await a.fn(); await t.settle();
  res.after = t.calls.slice(before).map(c => c.method + ' ' + c.path);
}
return res;
"""


def hr_status(**over) -> dict:
    data = {"linked": True, "managed_by": "", "hr_url": HR_URL, "warehouse_code": "QA1", "instance_name": "",
            "linked_at": "2026-11-01T10:00:00+00:00", "sso_ready": True, "ingest_url": HR_URL + "/api/v1/ext/operations",
            "ingest_key_set": True, "env_fallback": {"hr_url": False, "sso": False, "ingest": False},
            "outbox": {"pending": 0, "blocked": 0, "rejected": 0, "sent_last": None}}
    data.update(over)
    return data


def settings_routes(hr: dict, sync: list | None = None, ai: dict | None = None) -> list:
    routes = [{"path": "/api/v2/users", "body": []}, {"path": "/api/v1/erp-sync", "body": sync or []},
              {"path": "/api/v1/settings/hr-link", "body": hr}]
    if ai:
        routes.append({"path": "/api/v2/ai/admin", "body": ai})
    return routes


@needs_node
def test_hr_managed_warehouse_card_has_no_paste_box_disconnect_or_manual_key():
    out = node(SETTINGS, {"routes": settings_routes(hr_status(managed_by="hr"))})
    html = out["html"]
    assert HR_MANAGED in html
    assert 'id="hrCode"' not in html and 'id="erpF"' not in html and "生成对接码" not in html
    assert not {"连接", "断开", "保存 ERP 连接"} & set(out["labels"]), out["labels"]
    # the card's flow follows HR 开通, not the 对接码 steps
    assert 'class="card wguide"' in html and "HR 开通" in html and "粘贴对接码" not in html


@needs_node
def test_warehouse_set_up_by_hand_keeps_pairing_code_disconnect_and_manual_key():
    for managed_by in ("", "manual"):
        out = node(SETTINGS, {"routes": settings_routes(hr_status(managed_by=managed_by))})
        html = out["html"]
        assert HR_MANAGED not in html
        assert 'id="hrCode"' in html and 'id="erpF"' in html
        assert {"连接", "断开", "保存 ERP 连接"} <= set(out["labels"]), out["labels"]
        assert 'class="card wguide"' in html and "粘贴对接码" in html
    out = node(SETTINGS, {"routes": settings_routes(hr_status(linked=False, hr_url="", warehouse_code="", linked_at=None))})
    assert "断开" not in out["labels"] and "连接" in out["labels"]


@needs_node
def test_records_hr_refused_are_counted_explained_and_can_be_sent_again():
    sync = [{"id": "r1", "operation_id": "op1", "state": "blocked", "attempts": 0, "last_error": "HR 拒收：工号 E1 在 02.11.2026 不在这个仓", "sent_at": None},
            {"id": "r2", "operation_id": "op2", "state": "blocked", "attempts": 0, "last_error": "HR 拒收：工号 E2 没有驻场安排", "sent_at": None},
            {"id": "b1", "operation_id": "op3", "state": "blocked", "attempts": 0, "last_error": "未连接 HR 系统：…", "sent_at": None},
            {"id": "s1", "operation_id": "op4", "state": "sent", "attempts": 1, "last_error": "", "sent_at": "2026-11-02T10:00:00+00:00"}]
    hr = hr_status(managed_by="hr", outbox={"pending": 0, "blocked": 3, "rejected": 2, "sent_last": None})
    routes = settings_routes(hr, sync) + [{"method": "POST", "prefix": "/api/v1/erp-sync/", "body": {"state": "pending"}}]
    out = node(SETTINGS, {"routes": routes, "click": "重试 HR 拒收的 2 条"})
    html = out["html"]
    assert "HR 拒收 2" in html and "不会自动重发" in html
    assert html.count('<span class="badge bad">HR 拒收</span>') == 2  # the two refused rows, not the other blocked one
    assert out["after"][:2] == ["POST /api/v1/erp-sync/r1/retry", "POST /api/v1/erp-sync/r2/retry"], out["after"]
    assert "POST /api/v1/erp-sync/b1/retry" not in out["after"]
    # the HR 收下 step of the card's flow is a 断点 while HR refuses records
    assert "wf-node bad" in html
    clean = node(SETTINGS, {"routes": settings_routes(hr_status(managed_by="hr"), sync[3:])})
    assert "HR 拒收" not in clean["html"] and "重试 HR 拒收" not in " ".join(clean["labels"])


# ── 智能体模型（AI）: scope note, no pre-filled address in a warehouse scope ─────

AI = """
const t = H.page({routes: D.routes});
t.load('v2.js'); t.load('sys.js');
t.consoleGlobals();
const box = new t.El('div', {id: 'aiCard'}); t.document.body.appendChild(box);
t.run('W.me = {role: "admin", tenant_slug: "qa1"};');
await t.ctx.SYS.aiCard(); await t.settle();
const res = {html: box.innerHTML, base: t.$('.aiBase[data-p="openai"]').value, labels: t.acts.map(a => a.label), puts: []};
const save = async (k, b, m) => {  // the card renders again after a save: always the inputs on screen now
  t.$('.aiKey[data-p="openai"]').value = k; t.$('.aiBase[data-p="openai"]').value = b;
  if (m != null) t.$('.aiModel[data-p="openai"]').value = m;
  const before = t.calls.length;
  await t.acts.filter(a => a.label === '保存').pop().fn(); await t.settle();
  const put = t.calls.slice(before).find(c => c.method === 'PUT');
  const toast = t.$('#toast');
  res.puts.push({body: put ? put.body : null, toast: toast ? toast.textContent : ''});
};
for (const s of D.saves || []) await save(s[0], s[1], s[2]);
return res;
"""


def provider(**over) -> dict:
    data = {"key": "openai", "label": "OpenAI", "free": False, "help": "", "needs_model": False, "default_model": "gpt-mini",
            "base_url": "https://default.example/v1", "base_url_saved": "https://default.example/v1", "configured": True,
            "key_hint": "abcd", "env_key": False, "model": "gpt-x", "active": True, "enabled": True, "last_test_at": None,
            "last_test_ok": None, "last_test_note": None}
    data.update(over)
    return data


def overview(kind: str, **over) -> dict:
    from ext import ai_admin as R
    return {"providers": [provider(**over)], "resolved": {"provider": "openai", "label": "OpenAI", "model": "gpt-x", "source": "db"},
            "assistant_enabled": True, "scope": {"kind": kind, "default_editable": kind == "default", "note": R.SCOPE_NOTES[kind]}}


@needs_node
def test_ai_card_shows_the_scope_note_and_never_prefills_the_address_in_a_warehouse_scope():
    from ext import ai_admin as R
    put_ok = {"method": "PUT", "path": "/api/v2/ai/admin/openai", "body": {"provider": provider(), "resolved": {}}}
    ov = overview("inherited")
    saves = [["", "", "gpt-y"],                                  # only the model: no base_url, no api_key
             ["", "https://own.example/v1", None],               # an address without the warehouse's own key: not sent
             ["sk-own-key-123456", "https://own.example/v1", None]]  # together with its own key: sent
    out = node(AI, {"routes": [{"path": "/api/v2/ai/admin", "body": ov}, put_ok], "saves": saves})
    assert R.SCOPE_NOTES["inherited"] in out["html"]
    assert out["base"] == "" and 'value="https://default.example/v1"' not in out["html"]
    assert "清除密钥" not in out["labels"]  # the default's key is not this warehouse's to clear
    only_model, no_key, with_key = out["puts"]
    assert only_model["body"] == {"model": "gpt-y"}, only_model
    assert no_key["body"] is None and "密钥一起保存" in no_key["toast"], no_key
    assert with_key["body"] == {"model": "gpt-x", "api_key": "sk-own-key-123456", "base_url": "https://own.example/v1"}, with_key
    # a warehouse's own row: the saved address is shown, not put into the field; clearing the key is offered
    out = node(AI, {"routes": [{"path": "/api/v2/ai/admin", "body": overview("own", base_url_saved="https://own.example/v1")}, put_ok],
                    "saves": [["", "", None]]})
    assert R.SCOPE_NOTES["own"] in out["html"] and out["base"] == "" and "https://own.example/v1" in out["html"]
    assert "清除密钥" in out["labels"] and out["puts"][0]["body"] == {"model": "gpt-x"}


@needs_node
def test_ai_card_default_scope_keeps_the_address_and_shows_the_servers_400_detail():
    from ext import ai_admin as R
    refused = {"method": "PUT", "path": "/api/v2/ai/admin/openai", "status": 400, "body": {"detail": R.BASE_URL_HTTPS}}
    out = node(AI, {"routes": [{"path": "/api/v2/ai/admin", "body": overview("default", base_url_saved="http://localhost:11434/v1")}, refused],
                    "saves": [["", "ftp://x.example/v1", None]]})
    assert R.SCOPE_NOTES["default"] in out["html"] and out["base"] == "http://localhost:11434/v1"
    put = out["puts"][0]
    assert put["body"] == {"model": "gpt-x", "base_url": "ftp://x.example/v1"} and put["toast"] == R.BASE_URL_HTTPS


# ── contract: what the screens read, as the server answers it ──────────────────

def test_server_answers_the_keys_the_screens_read(monkeypatch):
    monkeypatch.setenv("WMS_PLATFORM_KEY", KEY)
    for name in ("WMS_INSTANCE_SLUG", "WMS_HR_URL"):
        monkeypatch.setattr(main, name, "", raising=False)
    s = f"ui-{RUN}"
    r = client.put(f"/api/v1/platform/tenants/{s}", headers={"Authorization": f"Bearer {KEY}"},
                   json={"name": "UI 仓", "warehouse_code": "UIW", "wms_mode": "hub", "active": True, "hr_url": HR_URL,
                         "sso_secret": "s" * 48, "ingest_key": "ybk_" + "u" * 40})
    assert r.status_code == 200, r.text
    assert r.json()["console_url"].endswith(f"/console?slug={s}")  # the address the login page reads ?slug= from
    with main.SessionLocal() as db:
        t = db.scalar(select(main.Tenant).where(main.Tenant.slug == s))
        db.add(main.User(tenant_id=t.id, username="boss", display_name="Boss", role="admin", password_hash=main.pwd.hash(PASSWORD)))
        db.commit()
    token = client.post("/api/v1/auth/login", json={"tenant_slug": s, "username": "boss", "password": PASSWORD}).json()["access_token"]
    h = {"Authorization": "Bearer " + token}
    assert client.get("/api/v1/me", headers=h).json()["tenant_slug"] == s
    inst = client.get("/api/v1/instance", params={"slug": s}).json()
    assert inst["hr_login_url"] == f"{HR_URL}/login?entry=wms" and inst["hr_ticket_url"] == f"{HR_URL}/tickets?from=wms"
    st = client.get("/api/v1/settings/hr-link", headers=h).json()
    assert st["managed_by"] == "hr" and set(st["outbox"]) >= {"pending", "blocked", "rejected", "sent_last"}
    assert main.HR_REJECTED == "HR 拒收："  # the prefix sys.js recognises refused rows by
    sync = client.get("/api/v1/erp-sync", headers=h).json()
    assert isinstance(sync, list)
    ov = client.get("/api/v2/ai/admin", headers=h).json()
    assert ov["scope"]["kind"] in ("default", "own", "inherited") and ov["scope"]["note"]
    assert {"base_url_saved", "configured", "key_hint"} <= set(ov["providers"][0])
    # the texts the screens repeat are the server's
    sys_js = client.get("/static/sys.js").text
    assert HR_MANAGED in sys_js and main.HR_MANAGED == HR_MANAGED and "'HR 拒收：'" in sys_js
    assert re.search(r"W\.instanceUrl\(", client.get("/console").text)
