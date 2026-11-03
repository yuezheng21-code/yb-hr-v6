"""阶段 2 WMS screens (docs/HR与WMS仓库打通方案.md 4.1 / 4.2 / 4.4 / 4.5; contract R1 / R3):

  · PDA › ERP 作业指令 (pda.html tasksFlow): a task HR dispatched to this worker is pinned under 「HR 派给你的」 with the tag
    「HR 派工」; a task made from a job HR created (hr:{作业号}) is tagged 「HR 作业」 and shows HR's title and codes; a task
    HR dispatched to someone else never reaches the page (the server filters it). The list has its flow block (W.guide).
    The PDA home names what HR dispatched to this person before the tiles.
  · 后台 › ERP 作业指令 (sys.js SYS.tasks): the same tags for admins plus the employee numbers HR named, and a flow block.
  · 后台 › 账号 (sys.js SYS.settings): the source of each account (HR 名单 / HR 单点登录 / 本地账号), HR's role, who
    switched it off; a roster account is managed by HR (no password here, no 「启用」 for one the roster switched off).
  · 后台 › HR 下发 (hrsync.js): roster count, roster accounts on / off, last sync, the stale warning, the HR jobs count;
    admins also see the roster and HR's jobs as stored. A worker never gets names from this page.
The page code runs under node (tests/ui_harness.js); every answer it gets is the real answer of this WMS for a tenant
with a stored HR snapshot (roster + dispatch + hr_jobs), so the keys the screens read are checked against the server."""
import json
import os
import re
import shutil
import subprocess
import tempfile
import uuid
from datetime import datetime, timedelta, timezone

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
SLUG = f"r11b-ui-{RUN}"
WH = f"U{RUN.upper()}"
PW = "Password-123456!"
STATE: dict = {}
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


# ── a warehouse with HR's phase-2 snapshot ───────────────────────────────────

def entry(emp, name, hr_id=None, role="worker"):
    return {"emp_no": emp, "display_name": name, "hr_user_id": hr_id, "role": role}


ROSTER = [entry("E-1", "Ann K.", 101), entry("E-2", "Bo L.", 102, "supervisor"), entry("E-3", "E-3")]
DUE = (datetime.now(timezone.utc) + timedelta(hours=3)).replace(microsecond=0).isoformat()
HR_JOBS = [
    {"ref": "hr:J-3", "job_no": "J-3", "title": "月台 3 卸柜", "status": "open", "work_package_code": None, "operation_code": "UNLOAD",
     "emp_nos": ["E-1"], "due_at": DUE},
    {"ref": "hr:J-4", "job_no": "J-4", "title": "盘点协助", "status": "in_progress", "work_package_code": None, "operation_code": None,
     "emp_nos": ["E-1", "E-2"], "due_at": None}]
DISPATCH = [  # HR's dispatch list: jobs this WMS pushed (external_ref) and jobs HR created (matched by hr:{作业号})
    {"job_no": "J-1", "external_ref": f"ERP-{RUN}-1", "work_package_code": None, "status": "open", "emp_nos": ["E-1"]},
    {"job_no": "J-2", "external_ref": f"ERP-{RUN}-2", "work_package_code": None, "status": "open", "emp_nos": ["E-2"]},
    {"job_no": "J-3", "external_ref": None, "work_package_code": None, "status": "open", "emp_nos": ["E-1"]},
    {"job_no": "J-4", "external_ref": None, "work_package_code": None, "status": "in_progress", "emp_nos": ["E-1", "E-2"]}]


def snapshot(roster=ROSTER):
    """What HR's /api/v1/wms/downlink answers (backend/services/wms_downlink.py) with the phase-2 keys."""
    return {"version": uuid.uuid4().hex[:32], "generated_at": datetime.now(timezone.utc).isoformat(), "schema": 1, "warehouse_code": WH,
            "day": HS.local_day().isoformat(), "work_packages": [], "mappings": [], "qualifications": {}, "dispatch": DISPATCH,
            "skill_names": {}, "roster": roster, "hr_jobs": HR_JOBS}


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
        tenant = main.Tenant(slug=SLUG, name="Roster UI WH", erp_warehouse_code=WH, wms_mode="labour")
        db.add(tenant)
        db.flush()
        for username, role, emp, hr_id, code in [("admin", "admin", "", "", ""), ("boss", "admin", "E-9", "109", ""),
                                                 ("ann", "worker", "E-1", "", ""), ("zed", "worker", "E-7", "", ""),
                                                 ("cli", "client", "", "", "OWN-U")]:
            db.add(main.User(tenant_id=tenant.id, username=username, display_name=username.title(), role=role, employee_no=emp,
                             hr_user_id=hr_id, client_code=code, password_hash=main.pwd.hash(PW)))
        for i in (1, 2, 3):  # ERP tasks: -1 dispatched to E-1, -2 to E-2, -3 not dispatched (everybody sees it)
            db.add(main.WorkTask(tenant_id=tenant.id, external_ref=f"ERP-{RUN}-{i}", client_code="OWN-U", kind="outbound",
                                 status="released", priority=10 * i, assigned_employee_no="", payload="{}"))
        db.commit()
        STATE["tenant_id"] = tenant.id
    out = feed(snapshot())
    assert out["roster"]["status"] == "applied" and out["hr_jobs"]["status"] == "applied", out
    assert out["hr_jobs"]["created"] == 2


def session(username):
    with main.SessionLocal() as db:
        user = db.scalar(select(main.User).where(main.User.tenant_id == STATE["tenant_id"], main.User.username == username))
        return {"Authorization": "Bearer " + main.make_token(user)}


def api(path, who="admin", expect=200):
    r = client.get(path, headers=session(who))
    assert r.status_code == expect, (path, r.status_code, r.text)
    return r.json()


def pda_script() -> str:
    """The PDA page's own script as served, without its boot block (the test signs in by setting W.me)."""
    src = client.get("/pda").text
    code = re.findall(r"<script>(.*?)</script>", src, re.S)[-1]
    return code[:code.index("(async () => {\n  const me = await W.boot")]


PDA = """
const t = H.page({routes: D.routes});
t.load('v2.js'); t.load('icons.js');
const root = new t.El('div', {id: 'root'}); t.document.body.appendChild(root);
t.document.body.appendChild(new t.El('b', {id: 'ttl'})); t.document.body.appendChild(new t.El('button', {id: 'back'}));
t.run('W.me = ' + JSON.stringify(D.me) + ';');
t.run(D.code);
t.run("screen = function (title, html) { $('#ttl').textContent = title; root().innerHTML = html; };");
t.run('W.toast = (m, ok) => { (globalThis.__toasts = globalThis.__toasts || []).push(m); };');
await t.run(D.call); await t.settle();
const res = {html: root.innerHTML, title: t.$('#ttl').textContent};
if (D.click) {
  const before = t.calls.length;
  const b = t.document.querySelectorAll('[data-t]').find(x => x.dataset.t === D.click.id && x.dataset.s === D.click.s);
  await b.onclick(); await t.settle();
  res.after = t.calls.slice(before).map(c => [c.method, c.path, c.body]);
  res.toasts = t.ctx.__toasts || [];
}
return res;
"""


def task_routes(tasks, extra=()):
    return [{"method": "GET", "path": "/api/v1/tasks", "body": tasks}, {"method": "GET", "path": "/api/v2/dashboard", "body": {}}, *extra]


def me(username):
    with main.SessionLocal() as db:
        u = db.scalar(select(main.User).where(main.User.tenant_id == STATE["tenant_id"], main.User.username == username))
        return {"id": u.id, "role": u.role, "employee_no": u.employee_no, "display_name": u.display_name, "tenant_slug": SLUG}


def sections(html: str) -> tuple[str, str]:
    """(the 「HR 派给你的」 part, the rest) of the PDA task list."""
    if "HR 派给你的" not in html:
        return "", html
    head, tail = html.split("HR 派给你的", 1)
    mine, _, rest = tail.partition("其他作业")
    return mine, rest


# ── PDA › 作业指令 ─────────────────────────────────────────────────────────────

@needs_node
def test_pda_worker_sees_hr_dispatch_pinned_and_tagged_and_never_other_peoples_jobs():
    tasks = api("/api/v1/tasks", "ann")  # the adopted roster account of E-1 (a session HR's sign-on would give)
    refs = [t["external_ref"] for t in tasks]
    assert f"ERP-{RUN}-2" not in refs  # dispatched to E-2 only
    out = node(PDA, {"routes": task_routes(tasks), "me": me("ann"), "code": pda_script(), "call": "tasksFlow()"})
    html = out["html"]
    assert out["title"] == "ERP 作业指令"
    assert "作业指令的流程" in html and "wguide" in html  # the flow block
    mine, rest = sections(html)
    assert "HR 派给你的（3）" in html, html
    assert f"ERP-{RUN}-1" in mine and "月台 3 卸柜" in mine and "盘点协助" in mine
    assert mine.count(">HR 派工<") == 3 and mine.count(">HR 作业<") == 2
    assert f"ERP-{RUN}-3" in rest and ">HR 派工<" not in rest  # not dispatched: everybody sees it, unpinned
    assert html.index(f"ERP-{RUN}-1") < html.index(f"ERP-{RUN}-3")
    assert "作业号 J-3" in mine and "操作 UNLOAD" in mine
    # J-4 names E-1 and E-2: a worker's payload says how many and whether it is them (hr_team_size / hr_mine), never the
    # co-worker's number (review R11b). The page says 「派给你和另外 1 人」 once its taskWho reads hr_team_size; until
    # then it can only say 「派给你」.
    j4 = next(t for t in tasks if t["external_ref"] == "hr:J-4")
    assert "hr_emp_nos" not in j4["payload"] and (j4["payload"]["hr_team_size"], j4["payload"]["hr_mine"]) == (2, True)
    assert ("派给你和另外 1 人" in mine) if "hr_team_size" in pda_script() else ("派给你" in mine)
    assert "E-2" not in json.dumps(tasks)  # the worker gets no other person's numbers
    assert f"ERP-{RUN}-2" not in html and "E-2" not in html
    assert "Bo L." not in html


@needs_node
def test_pda_take_a_task_posts_the_transition_and_shows_the_refusal_of_the_server():
    tasks = api("/api/v1/tasks", "ann")
    task = next(t for t in tasks if t["external_ref"] == f"ERP-{RUN}-1")
    refusal = "作业 J-1 在 HR 里已派给 1 人，你不在派工名单里：请调度员在 HR「现场派工」里加人"
    routes = task_routes(tasks, [{"method": "POST", "path": f"/api/v1/tasks/{task['id']}/transition", "status": 403, "body": {"detail": refusal}}])
    out = node(PDA, {"routes": routes, "me": me("ann"), "code": pda_script(), "call": "tasksFlow()", "click": {"id": task["id"], "s": "accepted"}})
    assert out["after"][0][:2] == ["POST", f"/api/v1/tasks/{task['id']}/transition"] and out["after"][0][2]["status"] == "accepted"
    assert any(refusal in m for m in out["toasts"]), out["toasts"]


@needs_node
def test_pda_supervisor_sees_only_the_jobs_naming_them():
    tasks = api("/api/v1/tasks", "E-2")  # new roster account (supervisor on HR's roster, a WMS worker for now)
    out = node(PDA, {"routes": task_routes(tasks), "me": me("E-2"), "code": pda_script(), "call": "tasksFlow()"})
    mine, rest = sections(out["html"])
    assert f"ERP-{RUN}-2" in mine and "盘点协助" in mine
    assert f"ERP-{RUN}-1" not in out["html"] and "月台 3 卸柜" not in out["html"]


@needs_node
def test_pda_admin_sees_every_task_with_the_numbers_hr_named():
    tasks = api("/api/v1/tasks", "admin")
    out = node(PDA, {"routes": task_routes(tasks), "me": me("admin"), "code": pda_script(), "call": "tasksFlow()"})
    html = out["html"]
    assert "HR 派给你的" not in html  # the admin is on nobody's list
    assert f"ERP-{RUN}-2" in html and "派给 1 人：E-2" in html and "派给 2 人：E-1、E-2" in html
    assert html.count(">HR 派工<") == 4 and html.count(">HR 作业<") == 2


@needs_node
def test_pda_home_names_what_hr_dispatched_before_the_tiles():
    tasks = api("/api/v1/tasks", "ann")
    out = node(PDA, {"routes": task_routes(tasks), "me": me("ann"), "code": pda_script(), "call": "home()"})
    html = out["html"]
    assert "HR 派给你 3 条作业" in html and 'data-f="tasks"' in html
    assert html.index("HR 派给你") < html.index("pg-h")
    out = node(PDA, {"routes": task_routes(api("/api/v1/tasks", "zed")), "me": me("zed"), "code": pda_script(), "call": "home()"})
    assert "HR 派给你" not in out["html"]  # a local worker HR named for nothing


# ── 后台 › ERP 作业指令 ────────────────────────────────────────────────────────

CONSOLE = """
const t = H.page({routes: D.routes, confirm: D.confirm});
t.load('v2.js'); t.load(D.file);
const mainEl = t.consoleGlobals();
t.run('W.me = ' + JSON.stringify(D.me) + ';');
await t.run(D.call); await t.settle();
const res = {html: mainEl.innerHTML, labels: t.acts.map(a => a.label), dialog: (t.$('#dlgBody') || {}).innerHTML || ''};
if (D.click) {
  const before = t.calls.length;
  const a = t.acts.filter(x => x.label === D.click).pop();
  await a.fn(); await t.settle();
  res.after = t.calls.slice(before).map(c => [c.method, c.path, c.body]);
  res.dialog = (t.$('#dlgBody') || {}).innerHTML || '';
}
return res;
"""


@needs_node
def test_console_task_list_tags_hr_dispatch_and_hr_jobs_with_a_flow_block():
    tasks = api("/api/v1/tasks", "admin")
    out = node(CONSOLE, {"file": "sys.js", "routes": [{"path": "/api/v1/tasks", "body": tasks}], "me": me("admin"), "call": "SYS.tasks()"})
    html = out["html"]
    assert "作业指令的流程" in html and "HR 派工 4 · HR 作业 2" in html
    assert "HR 派给 2 人：E-1、E-2" in html and "HR 派给 1 人：E-2" in html
    assert "月台 3 卸柜" in html and "操作 UNLOAD" in html and "HR 状态 待开始" in html
    assert "HR 作业号 J-1" in html  # a task this WMS pushed, dispatched in HR under its job number


# ── 后台 › 账号 ────────────────────────────────────────────────────────────────

def settings_routes():
    return [{"path": "/api/v2/users", "body": api("/api/v2/users")}, {"path": "/api/v1/erp-sync", "body": []},
            {"path": "/api/v1/settings/hr-link", "body": {"linked": False, "managed_by": "", "outbox": {}}},
            {"path": "/api/v2/hr-sync", "body": api("/api/v2/hr-sync")}]


def row_of(html: str, username: str) -> str:
    """The table row of one account (the cell with exactly that user name)."""
    for tr in html.split("<tr>")[1:]:
        if f"<td>{username}</td>" in tr:
            return tr
    raise AssertionError(f"no row for {username}")


@needs_node
def test_users_list_shows_the_source_and_that_roster_accounts_are_managed_by_hr():
    feed(snapshot([e for e in ROSTER if e["emp_no"] != "E-3"]))  # E-3 off today's roster: switched off by the roster
    try:
        out = node(CONSOLE, {"file": "sys.js", "routes": settings_routes(), "me": me("admin"), "call": "SYS.settings()"})
        html = out["html"]
        assert "来源：HR 名单 <b>3</b> · HR 单点登录 <b>1</b> · 本地账号 <b>3</b>" in html, html[:2000]
        assert "HR 名单的账号由 HR 管理" in html and "今天的 HR 名单 <b>2</b> 人" in html and "名单有效" in html
        ann, e3, boss, zed = row_of(html, "ann"), row_of(html, "E-3"), row_of(html, "boss"), row_of(html, "zed")
        assert "HR 名单" in ann and "没有密码，从 HR 进入" in ann and "Ann K." in ann
        assert "HR：组长" in row_of(html, "E-2")
        assert "HR 单点登录" in boss and "本地账号" in zed
        assert "不在今天的 HR 名单里" in e3 and "HR 名单里有他时自动启用" in e3 and "启用</button>" not in e3
        assert "启用" not in out["labels"]  # nobody switched off by an admin: no 「启用」 at all
        assert not [x for x in out["labels"] if "密码" in x]  # no password reset anywhere on the list
    finally:
        feed(snapshot())


@needs_node
def test_switching_off_a_roster_account_asks_first_and_new_account_says_hr_builds_worker_accounts():
    routes = settings_routes()
    ann = next(u for u in routes[0]["body"] if u["username"] == "ann")
    routes.append({"method": "PUT", "path": f"/api/v2/users/{ann['id']}/active", "body": {"id": ann["id"], "active": False}})
    probe = CONSOLE.replace("const a = t.acts.filter(x => x.label === D.click).pop();",
                            "const a = t.acts.filter(x => x.label === D.click)[D.nth];")
    labels = node(CONSOLE, {"file": "sys.js", "routes": routes, "me": me("admin"), "call": "SYS.settings()"})["labels"]
    users = routes[0]["body"]
    nth = [u["username"] for u in users if u["active"]].index("ann")  # 「停用」 buttons come in the list's order
    assert labels.count("停用") == sum(u["active"] for u in users)
    out = node(probe, {"file": "sys.js", "routes": routes, "me": me("admin"), "call": "SYS.settings()", "click": "停用", "nth": nth, "confirm": False})
    assert not [c for c in out["after"] if c[0] == "PUT"]  # declined: nothing sent
    out = node(probe, {"file": "sys.js", "routes": routes, "me": me("admin"), "call": "SYS.settings()", "click": "停用", "nth": nth})
    assert ["PUT", f"/api/v2/users/{ann['id']}/active", {"active": False}] in out["after"]
    out = node(CONSOLE, {"file": "sys.js", "routes": routes, "me": me("admin"), "call": "SYS.settings()", "click": "新建账号"})
    assert "HR 名单每轮同步按工号自动建号（今天 3 人）" in out["dialog"]


# ── 后台 › HR 下发 ─────────────────────────────────────────────────────────────

def hrsync_routes(who="admin"):
    routes = [{"path": "/api/v2/hr-sync", "body": api("/api/v2/hr-sync", who)}]
    if who == "admin":
        routes.append({"path": "/api/v2/hr-sync/snapshot", "body": api("/api/v2/hr-sync/snapshot")})
    return routes


@needs_node
def test_hr_sync_page_shows_roster_and_hr_jobs_stats_and_the_lists_to_admins():
    out = node(CONSOLE, {"file": "hrsync.js", "routes": hrsync_routes(), "me": me("admin"), "call": "HRS.page()"})
    html = out["html"]
    assert "人员名单与 HR 作业" in html and "名单有效" in html
    assert "<b>3</b> 人（家仓 + 今天驻场的" in html and "启用 <b>3</b> · 停用 <b>0</b>" in html
    assert "<b>2</b> 条未关闭，已建成任务" in html and "名单 3 人 · HR 作业 2" in html
    assert "最近同步" in html and "看账号" in out["labels"] and "看作业指令" in out["labels"]
    assert "人员名单（3）" in html and "Ann K." in html and "组长" in html and "还进不了 PDA" in html  # E-3 has no HR account
    assert "HR 作业（2）" in html and "月台 3 卸柜" in html and "UNLOAD" in html and "E-1、E-2" in html
    assert "地址" not in html.split("名单只带")[0].split("人员名单与 HR 作业")[1]  # no other field of a person


@needs_node
def test_hr_sync_page_warns_when_the_roster_is_stale_and_gives_workers_no_names():
    with main.SessionLocal() as db:
        snap = HS.current_snapshot(db, STATE["tenant_id"])
        kept = snap.confirmed_at
        snap.confirmed_at = datetime.now(timezone.utc) - timedelta(hours=8)
        db.commit()
    try:
        out = node(CONSOLE, {"file": "hrsync.js", "routes": hrsync_routes(), "me": me("admin"), "call": "HRS.page()"})
        html = out["html"]
        assert "名单过期" in html and "名单过期或不是今天的：不停用任何人，也不新建账号" in html
        assert re.search(r'wf-node bad[^"]*"[^>]*>\s*<div class="wf-dot">[^<]*</div>\s*<div class="wf-l">人员名单', html), "人员名单 node not marked"
        out = node(CONSOLE, {"file": "hrsync.js", "routes": hrsync_routes("ann"), "me": me("ann"), "call": "HRS.page()"})
        html = out["html"]
        assert "人员名单与 HR 作业" in html and "看账号" not in out["labels"]
        assert "Ann K." not in html and "Bo L." not in html  # counts only: the roster itself is admin only
    finally:
        with main.SessionLocal() as db:
            HS.current_snapshot(db, STATE["tenant_id"]).confirmed_at = kept
            db.commit()


def test_client_accounts_get_neither_the_lists_nor_workers_names():
    # 0.10 (docs/实施总计划_打卡人员与WMS.md): this is a labour warehouse — the client (seller) role is off there, so a client
    # session ends at its next request (401) and gets nothing at all. Before 0.10 it got 403 on the lists and its tasks
    # without names; the client view of tasks (assigned 是 / 否 only) is tested on a stock warehouse in test_own_stock_off.
    for path in ("/api/v2/users", "/api/v2/hr-sync", "/api/v2/hr-sync/snapshot", "/api/v1/tasks"):
        api(path, "cli", expect=401)


def test_changed_scripts_parse():
    for name in ("sys.js", "hrsync.js"):
        r = subprocess.run(["node", "--check", os.path.join(os.path.dirname(HARNESS), "..", "static", name)], capture_output=True, text=True)
        assert r.returncode == 0, (name, r.stderr)
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
        f.write(re.findall(r"<script>(.*?)</script>", client.get("/pda").text, re.S)[-1])
    try:
        r = subprocess.run(["node", "--check", f.name], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
    finally:
        os.unlink(f.name)
