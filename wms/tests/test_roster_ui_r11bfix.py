"""Review R11b, WMS screens (docs/HR与WMS仓库打通方案.md 4.1 / 4.2 / 4.4 / 4.5):

  · v2.js / PDA: a session that came from HR's single sign-on (a roster account has no other way in) that ends with a
    401 — the roster switched the account off (placement ended, home warehouse changed), HR revoked it, the session was
    cut — does not fall back to the password form, which cannot help a worker: the page says 「你今天不在这个仓的 HR 名单里
    （驻场结束或改了家仓）：请从 HR「我的作业」进入，或找驻仓经理」 with a link back to HR「我的作业」, built from this
    warehouse's HR address. A session from the password form still gets the password form; 「我有本仓的 WMS 账号和密码」
    opens it on purpose; the next working session clears the notice.
  · PDA 作业指令: a worker's payload of an HR job carries hr_team_size / hr_mine (never the co-workers' numbers): the page
    says 「派给你和另外 N 人」 from the count.
  · 后台 › 账号: 新建账号 shows the server's 409 in the dialog (「工号 X 由 HR 名单管理：请从 HR 进入，不要建本地账号」, a taken
    user name in Chinese) instead of a toast that disappears; a local account the roster switched off because the same
    工号 has a roster account (managed_by 'merged') has no 「启用」 (the server answers 409).
  · 后台 › ERP 作业指令: a task of a job HR closed (payload.hr_status 'closed') says 「HR 已关闭」, never 「HR 状态 closed」.
The page code runs under node (tests/ui_harness.js); the answers it gets are this WMS's real answers."""
import json
import os
import shutil
import subprocess
import tempfile
import uuid
from datetime import datetime, timezone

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
from ext import hrsync as HS  # noqa: E402

client = TestClient(main.app)
HARNESS = os.path.join(os.path.dirname(__file__), "ui_harness.js")
RUN = uuid.uuid4().hex[:6]
SLUG = f"r11bfix-{RUN}"
WH = f"F{RUN.upper()}"
HR_URL = "https://hr.example.com"
PW = "Password-123456!"
STATE: dict = {}
needs_node = pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
HR_ENDED = "你今天不在这个仓的 HR 名单里（驻场结束或改了家仓）：请从 HR「我的作业」进入，或找驻仓经理"


def node(probe: str, data: dict) -> dict:
    script = (f"const H = require({json.dumps(HARNESS)});\nconst D = JSON.parse(process.argv[1]);\n"
              f"(async () => {{\n{probe}\n}})().then(r => {{ console.log('@@' + JSON.stringify(r)); }},"
              " e => { console.log('@@' + JSON.stringify({error: String(e && e.stack || e)})); });")
    r = subprocess.run(["node", "-e", script, json.dumps(data)], capture_output=True, text=True, timeout=60)
    line = next((x for x in r.stdout.splitlines()[::-1] if x.startswith("@@")), None)
    assert line, (r.stdout, r.stderr)
    out = json.loads(line[2:])
    assert "error" not in out, out["error"]
    return out


def entry(emp, name, hr_id=None, role="worker"):
    return {"emp_no": emp, "display_name": name, "hr_user_id": hr_id, "role": role}


ROSTER = [entry("E-1", "Ann K.", 201), entry("E-2", "Bo L.", 202)]
HR_JOBS = [
    {"ref": "hr:K-1", "job_no": "K-1", "title": "月台 1 卸柜", "status": "open", "work_package_code": None, "operation_code": "UNLOAD",
     "emp_nos": ["E-1", "E-2"], "due_at": None},
    {"ref": "hr:K-2", "job_no": "K-2", "title": "盘点", "status": "open", "work_package_code": None, "operation_code": None,
     "emp_nos": ["E-1"], "due_at": None}]


def snapshot(hr_jobs=HR_JOBS):
    return {"version": uuid.uuid4().hex[:32], "generated_at": datetime.now(timezone.utc).isoformat(), "schema": 1, "warehouse_code": WH,
            "day": HS.local_day().isoformat(), "work_packages": [], "mappings": [], "qualifications": {}, "dispatch": [],
            "skill_names": {}, "roster": ROSTER, "hr_jobs": hr_jobs}


def feed(snap):
    with main.SessionLocal() as db:
        tenant = db.get(main.Tenant, STATE["tenant_id"])
        stored = HS.store_snapshot(db, tenant, snap)
        db.commit()
        return {**stored, **HS.apply_phase2(db, tenant)}


def setup_module():
    main.Base.metadata.create_all(main.engine)
    main.ensure_added_columns()
    with main.SessionLocal() as db:
        tenant = main.Tenant(slug=SLUG, name="R11b fix WH", erp_warehouse_code=WH, wms_mode="labour", hr_url=HR_URL,
                             hr_sso_secret_ciphertext="sealed-for-the-test")
        db.add(tenant)
        db.flush()
        # two local password accounts of E-1: the roster takes one over and switches the other off (managed_by 'merged')
        for username, role, emp in [("admin", "admin", ""), ("ann", "worker", "E-1"), ("ann-old", "worker", "E-1")]:
            db.add(main.User(tenant_id=tenant.id, username=username, display_name=username.title(), role=role, employee_no=emp,
                             password_hash=main.pwd.hash(PW)))
        db.commit()
        STATE["tenant_id"] = tenant.id
    out = feed(snapshot())
    assert out["roster"]["status"] == "applied" and out["hr_jobs"]["status"] == "applied", out
    assert out["roster"].get("merged") == 1, out["roster"]


def user(username):
    with main.SessionLocal() as db:
        return db.scalar(select(main.User).where(main.User.tenant_id == STATE["tenant_id"], main.User.username == username))


def session(username):
    return {"Authorization": "Bearer " + main.make_token(user(username))}


def api(path, who="admin", expect=200):
    r = client.get(path, headers=session(who))
    assert r.status_code == expect, (path, r.status_code, r.text)
    return r.json()


def me(username):
    u = user(username)
    return {"id": u.id, "username": u.username, "role": u.role, "employee_no": u.employee_no, "display_name": u.display_name,
            "tenant_slug": SLUG}


# ── a session that came from HR ends with a 401 ─────────────────────────────

def ended_answer():
    """The real 401 of this WMS for a session of a roster account the roster switched off (E-2 left today's roster)."""
    token = session("E-2")["Authorization"]
    assert client.get("/api/v1/me", headers={"Authorization": token}).status_code == 200
    with main.SessionLocal() as db:
        u = db.scalar(select(main.User).where(main.User.tenant_id == STATE["tenant_id"], main.User.username == "E-2"))
        u.active, u.deactivated_by = False, "roster"
        main.end_sessions(u)
        db.commit()
    try:
        r = client.get("/api/v1/me", headers={"Authorization": token})
        assert r.status_code == 401, r.text
        return r.json()
    finally:
        with main.SessionLocal() as db:
            u = db.scalar(select(main.User).where(main.User.tenant_id == STATE["tenant_id"], main.User.username == "E-2"))
            u.active, u.deactivated_by = True, ""
            db.commit()


SESSION_PROBE = """
const t = H.page({routes: D.routes, pathname: '/pda'});
const box = () => { const r = new t.El('div', {id: 'root'}); t.document.body.appendChild(r); return r; };
for (const [k, v] of Object.entries(D.storage || {})) t.ctx.sessionStorage.setItem(k, v);
t.load('v2.js');
let root = box();
const first = await t.run("W.boot(document.getElementById('root'), ['admin', 'worker'], 'Segen WMS · PDA')");
const res = {first: first && first.role};
// the roster switches the account off: every request of this session now answers 401
for (const r of D.routes) if (r.path !== '/api/v1/instance') { r.status = 401; r.body = D.ended; }
try { await t.run("W.get('/api/v1/tasks')"); } catch (e) { res.said = e.message; }
res.stored = t.ctx.sessionStorage.getItem('segen_wms_session');
// the page reloads (location.reload): a new W from the same tab's sessionStorage, a new root
t.load('v2.js');
root.remove(); root = box();
t.run("globalThis.__boot = W.boot(document.getElementById('root'), ['admin', 'worker'], 'Segen WMS · PDA')");
await t.settle();
res.html = root.innerHTML;
const back = t.$('#lhrBack');
res.back = back ? {href: back.href, hidden: back.hidden} : null;
res.password = !!t.$('#lp');
if (D.form) {  // 「我有本仓的 WMS 账号和密码」
  await t.$('#lpw').onclick(); await t.settle();
  res.after = {password: !!t.$('#lp'), html: t.document.querySelectorAll('.login').pop().innerHTML};
}
return res;
"""


def session_routes(who):
    return [{"path": "/api/v1/me", "body": me(who)}, {"path": "/api/v1/tasks", "body": []},
            {"path": "/api/v1/instance", "body": client.get(f"/api/v1/instance?slug={SLUG}").json()}]


@needs_node
def test_an_hr_session_that_ends_shows_the_hr_notice_with_the_link_back_instead_of_the_password_form():
    ended = ended_answer()
    # the session HR's sign-on page wrote (ext/sso.py): only the token in sessionStorage, no password-form mark
    out = node(SESSION_PROBE, {"routes": session_routes("E-2"), "ended": ended, "storage": {"segen_wms_session": "tok-from-hr-sso"}})
    assert out["first"] == "worker"
    assert out["said"] == HR_ENDED and out["stored"] is None
    assert HR_ENDED in out["html"], out["html"]
    assert not out["password"], "the password form is shown to a worker who came from HR"
    assert out["back"] == {"href": HR_URL + "/my-jobs", "hidden": False}
    assert 'id="lhrBack" class="sso" hidden>回到 HR「我的作业」 →</a>' in out["html"]  # shown once the HR address is known
    assert "我有本仓的 WMS 账号和密码" in out["html"]


@needs_node
def test_the_notice_also_shows_when_the_session_is_already_dead_when_the_page_opens():
    ended = ended_answer()
    probe = SESSION_PROBE.replace(
        "const first = await t.run(\"W.boot(document.getElementById('root'), ['admin', 'worker'], 'Segen WMS · PDA')\");",
        "for (const r of D.routes) if (r.path !== '/api/v1/instance') { r.status = 401; r.body = D.ended; }\n"
        "const first = null; t.run(\"W.boot(document.getElementById('root'), ['admin', 'worker'], 'Segen WMS · PDA')\"); await t.settle();")
    # yesterday's working session in this tab left the warehouse and role (ctx), the token is dead now
    storage = {"segen_wms_session": "tok-from-hr-sso", "segen_wms_ctx": json.dumps({"slug": SLUG, "role": "worker"})}
    out = node(probe, {"routes": session_routes("E-2"), "ended": ended, "storage": storage})
    assert HR_ENDED in out["html"] and not out["password"]
    assert out["back"]["href"] == HR_URL + "/my-jobs" and not out["back"]["hidden"]


@needs_node
def test_a_password_session_still_gets_the_password_form_and_the_form_can_be_asked_for():
    ended = ended_answer()
    token = "tok-from-the-password-form-0123456789abcdef"
    storage = {"segen_wms_session": token, "segen_wms_pw": token[-24:]}  # what the password form notes (v2.js pwKey)
    out = node(SESSION_PROBE, {"routes": session_routes("admin"), "ended": ended, "storage": storage})
    assert out["password"] and HR_ENDED not in out["html"]
    assert out["said"] in (main.SESSION_ENDED, "登录已过期，请重新登录")
    # an HR session: the notice, and the password form only on purpose
    out = node(SESSION_PROBE, {"routes": session_routes("E-2"), "ended": ended, "storage": {"segen_wms_session": "tok-hr"}, "form": True})
    assert not out["password"] and out["after"]["password"]


@needs_node
def test_an_admin_from_hr_is_sent_back_to_warehouse_ops():
    ended = ended_answer()
    out = node(SESSION_PROBE, {"routes": session_routes("admin"), "ended": ended, "storage": {"segen_wms_session": "tok-hr-admin"}})
    assert "请从 HR「仓库作业」重新进入" in out["html"] and not out["password"]
    assert out["back"]["href"] == HR_URL + "/warehouse-ops"


@needs_node
def test_logout_and_a_new_session_clear_the_notice():
    probe = """
const t = H.page({routes: D.routes});
t.ctx.sessionStorage.setItem('segen_wms_hr_ended', JSON.stringify({hr: true, slug: D.slug, role: 'worker'}));
t.ctx.sessionStorage.setItem('segen_wms_session', 'tok-new-hr-sso');
t.load('v2.js');
const root = new t.El('div', {id: 'root'}); t.document.body.appendChild(root);
const me = await t.run("W.boot(document.getElementById('root'), ['admin', 'worker'], 'PDA')");
const res = {me: me.role, kept: t.ctx.sessionStorage.getItem('segen_wms_hr_ended'), ctx: JSON.parse(t.ctx.sessionStorage.getItem('segen_wms_ctx'))};
t.ctx.sessionStorage.setItem('segen_wms_hr_ended', JSON.stringify({hr: true, slug: D.slug, role: 'worker'}));
t.run('W.logout()');
res.afterLogout = ['segen_wms_session', 'segen_wms_hr_ended', 'segen_wms_ctx', 'segen_wms_pw'].map(k => t.ctx.sessionStorage.getItem(k));
return res;
"""
    out = node(probe, {"routes": session_routes("ann"), "slug": SLUG})
    assert out["me"] == "worker" and out["kept"] is None
    assert out["ctx"] == {"slug": SLUG, "role": "worker"}  # warehouse and role only, no name
    assert out["afterLogout"] == [None, None, None, None]


@needs_node
def test_the_pda_page_shows_the_notice_and_keeps_its_logout_hidden():
    html = client.get("/pda").text
    assert '<button id="logout" class="sm hide">退出</button>' in html
    body = html.split("<body>", 1)[1].split("<script", 1)[0]
    script = html.rsplit("<script>", 1)[1].split("</script>", 1)[0]
    probe = """
const t = H.page({routes: D.routes, pathname: '/pda'});
t.ctx.sessionStorage.setItem('segen_wms_hr_ended', JSON.stringify({hr: true, slug: D.slug, role: 'worker'}));
t.document.body.innerHTML = D.body;
t.load('v2.js'); t.load('icons.js');
t.run(D.script); await t.settle();
return {html: t.$('#root').innerHTML, logoutHidden: t.$('#logout').className.split(' ').includes('hide')};
"""
    out = node(probe, {"routes": session_routes("ann"), "slug": SLUG, "body": body, "script": script})
    assert HR_ENDED in out["html"] and 'id="lp"' not in out["html"]
    assert out["logoutHidden"]


# ── PDA 作业指令: the count, not the co-workers' numbers ──────────────────────

PDA = """
const t = H.page({routes: D.routes});
t.load('v2.js'); t.load('icons.js');
const root = new t.El('div', {id: 'root'}); t.document.body.appendChild(root);
t.document.body.appendChild(new t.El('b', {id: 'ttl'})); t.document.body.appendChild(new t.El('button', {id: 'back'}));
t.run('W.me = ' + JSON.stringify(D.me) + ';');
t.run(D.code);
t.run("screen = function (title, html) { $('#ttl').textContent = title; root().innerHTML = html; };");
await t.run('tasksFlow()'); await t.settle();
return {html: root.innerHTML};
"""


def pda_script() -> str:
    import re
    code = re.findall(r"<script>(.*?)</script>", client.get("/pda").text, re.S)[-1]
    return code[:code.index("(async () => {\n  const me = await W.boot")]


@needs_node
def test_pda_says_how_many_others_hr_named_from_the_count():
    tasks = api("/api/v1/tasks", "ann")
    k1 = next(t for t in tasks if t["external_ref"] == "hr:K-1")
    assert "hr_emp_nos" not in k1["payload"] and (k1["payload"]["hr_team_size"], k1["payload"]["hr_mine"]) == (2, True)
    routes = [{"path": "/api/v1/tasks", "body": tasks}, {"path": "/api/v2/dashboard", "body": {}}]
    html = node(PDA, {"routes": routes, "me": me("ann"), "code": pda_script()})["html"]
    assert "派给你和另外 1 人" in html and "派给你<" in html.replace("</div>", "<")  # K-1 (two people) and K-2 (only E-1)
    assert "E-2" not in html


# ── 后台 › 账号 ────────────────────────────────────────────────────────────────

CONSOLE = """
const t = H.page({routes: D.routes, confirm: D.confirm});
t.load('v2.js'); t.load('sys.js');
const mainEl = t.consoleGlobals();
t.run('W.me = ' + JSON.stringify(D.me) + ';');
t.run('W.toast = (m, ok) => { (globalThis.__toasts = globalThis.__toasts || []).push(m); };');
await t.run(D.call); await t.settle();
const res = {html: mainEl.innerHTML, labels: t.acts.map(a => a.label), dialog: (t.$('#dlgBody') || {}).innerHTML || ''};
if (D.go) {
  await t.$('#usGo').onclick(); await t.settle();
  const err = t.$('#usErr');
  res.err = err ? {text: err.textContent, hidden: err.hidden} : null;
  res.toasts = t.ctx.__toasts || [];
}
return res;
"""


def settings_routes():
    return [{"path": "/api/v2/users", "body": api("/api/v2/users")}, {"path": "/api/v1/erp-sync", "body": []},
            {"path": "/api/v1/settings/hr-link", "body": {"linked": False, "managed_by": "", "outbox": {}}},
            {"path": "/api/v2/hr-sync", "body": api("/api/v2/hr-sync")}]


def row_of(html: str, username: str) -> str:
    for tr in html.split("<tr>")[1:]:
        if f"<td>{username}</td>" in tr:
            return tr
    raise AssertionError(f"no row for {username}")


@needs_node
def test_new_account_shows_the_409_of_the_server_in_the_dialog():
    body = {"username": f"e1-local-{RUN}", "display_name": "Ann again", "password": PW, "role": "worker", "employee_no": "E-1", "client_code": ""}
    refused = client.post("/api/v1/users", json=body, headers=session("admin"))
    assert refused.status_code == 409 and refused.json()["detail"] == HS.ROSTER_LOCAL_REFUSED.format(emp="E-1")
    taken = client.post("/api/v1/users", json={**body, "username": "admin", "role": "admin", "employee_no": ""}, headers=session("admin"))
    assert taken.status_code == 409
    for answer, shown in ((refused.json(), "工号 E-1 由 HR 名单管理：请从 HR 进入，不要建本地账号"),
                          (taken.json(), "这个用户名本仓已经有了：换一个用户名")):
        routes = settings_routes() + [{"method": "POST", "path": "/api/v1/users", "status": 409, "body": answer}]
        out = node(CONSOLE, {"routes": routes, "me": me("admin"), "call": "SYS.settings().then(() => SYS.newUser())", "go": True})
        assert out["err"] == {"text": shown, "hidden": False}, out
        assert "已创建" not in out["toasts"]
    assert "不能再建本地密码账号" in out["dialog"] and "会被名单接管" not in out["dialog"]


@needs_node
def test_a_merged_local_account_has_no_switch_on():
    users = api("/api/v2/users")
    old = next(u for u in users if u["username"] == "ann-old")
    assert (old["active"], old["source"], old["deactivated_by"]) == (False, "local", "roster")
    r = client.put(f"/api/v2/users/{old['id']}/active", json={"active": True}, headers=session("admin"))
    assert r.status_code == 409  # the server refuses it, so the page offers no button
    out = node(CONSOLE, {"routes": settings_routes(), "me": me("admin"), "call": "SYS.settings()"})
    row = row_of(out["html"], "ann-old")
    assert old["deactivated_label"] in row and "不能再启用：这个人从 HR 进入" in row and "启用</button>" not in row
    assert "启用" not in out["labels"]


# ── 后台 › ERP 作业指令: a task of a job HR closed ─────────────────────────────

@needs_node
def test_a_task_of_a_job_hr_closed_says_hr_closed_not_the_raw_status():
    with main.SessionLocal() as db:  # K-1 started in the WMS, K-2 not
        task = db.scalar(select(main.WorkTask).where(main.WorkTask.tenant_id == STATE["tenant_id"], main.WorkTask.external_ref == "hr:K-1"))
        task.status = "in_progress"
        db.commit()
    feed(snapshot([]))  # HR closed both jobs: K-2 cancelled, K-1 kept (started) with hr_status 'closed'
    try:
        tasks = api("/api/v1/tasks")
        by_ref = {t["external_ref"]: t for t in tasks}
        assert by_ref["hr:K-1"]["payload"]["hr_status"] == "closed" and by_ref["hr:K-1"]["status"] == "in_progress"
        assert by_ref["hr:K-2"]["status"] == "cancelled" and by_ref["hr:K-2"]["payload"]["hr_closed"] is True
        out = node(CONSOLE, {"routes": [{"path": "/api/v1/tasks", "body": tasks}], "me": me("admin"), "call": "SYS.tasks()"})
        html = out["html"]
        assert "HR 状态 closed" not in html and "HR 状态 已关闭" not in html
        assert html.count("HR 已关闭") == 2, html
        assert "HR 已关闭 · HR 已关闭" not in html
    finally:
        feed(snapshot())


def test_changed_scripts_parse():
    for name in ("v2.js", "sys.js"):
        r = subprocess.run(["node", "--check", os.path.join(os.path.dirname(HARNESS), "..", "static", name)], capture_output=True, text=True)
        assert r.returncode == 0, (name, r.stderr)
