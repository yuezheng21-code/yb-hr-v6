"""阶段 2 人员名单 (docs/HR与WMS仓库打通方案.md 4.1 / 4.2, contract R1): HR's snapshot carries the roster of who may work
at the warehouse today; the WMS creates accounts for it (key: warehouse + emp_no, managed_by 'hr_roster', no password
sign-in), adopts a local worker account with the same emp_no instead of duplicating it, never touches admin accounts,
switches off accounts no longer on a FRESH roster (a stale one switches nobody off, it only raises an exception), and
single sign-on merges with the roster account and refuses a worker the fresh roster does not list. Client accounts
never see workers' names. Also: the 6.3 start-up warning and the start-up migration of the new user columns."""
import json
import os
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from unittest import mock

if "DATABASE_URL" not in os.environ:
    _db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    _db.close()
    os.environ["DATABASE_URL"] = f"sqlite:///{_db.name}"
os.environ.setdefault("WMS_JWT_SECRET", "test-signing-secret-with-at-least-thirty-two-bytes")
os.environ.setdefault("WMS_ENCRYPTION_KEY", "xwzV7jz3fZ0y4S-PwWz4a5mC_BPM2Ry2fQbqE3mR9o0=")
os.environ["WMS_DISABLE_MONITOR"] = "1"

import jwt as pyjwt  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, inspect, select, text  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

import main  # noqa: E402
from ext import hrsync as HS  # noqa: E402
from ext.models import HrSnapshot, WmsException  # noqa: E402

SLUG = "roster-wh"
WH = "RW1"
KEY = "ybk_" + "r" * 40
SSO = "q" * 48
PW = "Password-123456!"
LOGIN_FAILED = "用户名或密码不对；工人请从 HR 进入"
SESSION_ENDED = "登录已失效：请重新登录（工人请从 HR 进入）"
ADMIN_OFF = "这个账号被 WMS 管理员停用了：请找本仓管理员"
client = TestClient(main.app)
H: dict = {}
STATE: dict = {}


def api(method, path, who="admin", expect=200, **kw):
    r = client.request(method, path, headers=H[who], **kw)
    assert r.status_code == expect, (method, path, r.status_code, r.text)
    return r.json() if "json" in r.headers.get("content-type", "") else r.text


def login(username, password=PW):
    return client.post("/api/v1/auth/login", json={"tenant_slug": SLUG, "username": username, "password": password})


def setup_module():
    main.Base.metadata.create_all(main.engine)
    main.ensure_added_columns()
    with main.SessionLocal() as db:
        tenant = db.scalar(select(main.Tenant).where(main.Tenant.slug == SLUG))
        if tenant is None:
            tenant = main.Tenant(slug=SLUG, name="Roster WH", erp_warehouse_code=WH, wms_mode="labour")
            db.add(tenant)
            db.flush()
            for username, role, emp, hr_id, code in [
                    ("admin", "admin", "", "", ""),            # local admin: never touched
                    ("boss", "admin", "E-9", "109", ""),       # an HR appointment (signed on as admin): never touched
                    ("ann", "worker", "E-1", "", ""),          # local worker with a password: adopted, not duplicated
                    ("zed", "worker", "E-7", "", ""),          # local worker not on the roster: left alone
                    ("cli", "client", "", "", "OWN-R")]:
                db.add(main.User(tenant_id=tenant.id, username=username, display_name=username.title(), role=role, employee_no=emp,
                                 hr_user_id=hr_id, client_code=code, password_hash=main.pwd.hash(PW)))
        tenant.hr_url, tenant.erp_key_ciphertext = "https://hr.example.com", main.encrypt_key(KEY)
        tenant.hr_sso_secret_ciphertext = main.encrypt_key(SSO)
        db.commit()
        STATE["tenant_id"] = tenant.id
    for name in ("admin", "ann"):
        r = login(name)
        assert r.status_code == 200, r.text
        H[name] = {"Authorization": "Bearer " + r.json()["access_token"]}
    # 0.10 (docs/实施总计划_打卡人员与WMS.md): a labour warehouse has no client (seller) role — the password login is refused
    # and a session issued earlier ends at its next request (before 0.10 the client signed in here)
    assert login("cli").status_code == 403
    with main.SessionLocal() as db:
        cli = db.scalar(select(main.User).where(main.User.tenant_id == STATE["tenant_id"], main.User.username == "cli"))
        H["cli"] = {"Authorization": "Bearer " + main.make_token(cli)}


def teardown_module():
    """Unpair again (/api/v1/instance picks the first tenant with an HR address in other test files)."""
    with main.SessionLocal() as db:
        tenant = db.get(main.Tenant, STATE["tenant_id"])
        tenant.hr_url, tenant.erp_key_ciphertext = "", ""
        db.commit()


# ── helpers ──────────────────────────────────────────────────────────────────

def entry(emp, name, hr_id=None, role="worker", **extra):
    return {"emp_no": emp, "display_name": name, "hr_user_id": hr_id, "role": role, **extra}


ROSTER = [entry("E-1", "Ann K.", 101), entry("E-2", "Bo L.", 102, "supervisor"), entry("E-3", "E-3"), entry("E-9", "Max B.", 109)]


def snapshot(roster=ROSTER, *, day=None, **extra):
    """What HR's /api/v1/wms/downlink answers (backend/services/wms_downlink.py) with the phase-2 roster."""
    snap = {"version": uuid.uuid4().hex[:32], "generated_at": datetime.now(timezone.utc).isoformat(), "schema": 1,
            "warehouse_code": WH, "day": (day or HS.local_day()).isoformat(), "work_packages": [], "mappings": [],
            "qualifications": {}, "dispatch": [], "skill_names": {}, **extra}
    if roster is not None:
        snap["roster"] = roster
    return snap


def feed(snap, now=None):
    """Store a snapshot HR sent (as a 200 pull does) and run the phase-2 steps of the round."""
    with main.SessionLocal() as db:
        tenant = db.get(main.Tenant, STATE["tenant_id"])
        stored = HS.store_snapshot(db, tenant, snap, now=now)
        db.commit()
        return {**stored, **HS.apply_phase2(db, tenant)}


def age_snapshot(hours):
    """HR unreachable for that long: the snapshot held was last confirmed `hours` ago."""
    with main.SessionLocal() as db:
        snap = HS.current_snapshot(db, STATE["tenant_id"])
        snap.confirmed_at = datetime.now(timezone.utc) - timedelta(hours=hours)
        db.commit()


def rerun():
    """The phase-2 steps of the next round (no new snapshot)."""
    with main.SessionLocal() as db:
        return HS.apply_phase2(db, db.get(main.Tenant, STATE["tenant_id"]))


def users():
    with main.SessionLocal() as db:
        return {u.username: u for u in db.scalars(select(main.User).where(main.User.tenant_id == STATE["tenant_id"])).all()}


def by_emp(emp):
    return [u for u in users().values() if u.employee_no == emp]


def hr_token(sub, emp, *, role="worker", name="Someone Long", **kw):
    base = {"iss": "yb-hr", "aud": SLUG, "sub": str(sub), "jti": uuid.uuid4().hex, "iat": datetime.now(timezone.utc),
            "exp": datetime.now(timezone.utc) + timedelta(seconds=60), "name": name, "username": f"u{sub}", "role": role,
            "employee_no": emp, "target": "pda", **kw}
    return pyjwt.encode(base, SSO, algorithm="HS256")


def sso(sub, emp, **kw):
    return client.get("/sso", params={"t": hr_token(sub, emp, **kw)})


def session_of(response):
    return {"Authorization": "Bearer " + response.text.split("sessionStorage.setItem('segen_wms_session', \"")[1].split('"')[0]}


def open_exceptions(category):
    with main.SessionLocal() as db:
        return db.scalars(select(WmsException).where(WmsException.tenant_id == STATE["tenant_id"], WmsException.category == category,
                                                     WmsException.status == "open")).all()


# ── tests ────────────────────────────────────────────────────────────────────

def test_roster_creates_adopts_and_never_touches_admins(monkeypatch):
    monkeypatch.setattr(main, "WMS_INSTANCE_SLUG", "")
    before = users()
    assert login("ann").status_code == 200  # a local password account until HR's roster arrives
    out = feed(snapshot())
    assert out["counts"]["roster"] == 4 and out["roster"]["status"] == "applied"
    assert {k: out["roster"][k] for k in ("created", "adopted", "skipped", "deactivated")} == {"created": 2, "adopted": 1, "skipped": 1,
                                                                                               "deactivated": 0}
    now = users()
    ann = now["ann"]  # adopted: the same account, no second one for E-1
    assert ann.id == before["ann"].id and len(by_emp("E-1")) == 1
    assert (ann.managed_by, ann.role, ann.display_name, ann.hr_user_id, ann.hr_role, ann.active) == ("hr_roster", "worker", "Ann K.", "101",
                                                                                                    "worker", True)
    bo = now["E-2"]  # new: user name = emp_no, supervisor is a WMS worker for now (HR's role kept)
    assert (bo.role, bo.hr_role, bo.display_name, bo.hr_user_id, bo.managed_by, bo.active) == ("worker", "supervisor", "Bo L.", "102",
                                                                                               "hr_roster", True)
    assert (now["E-3"].display_name, now["E-3"].hr_user_id) == ("E-3", "")  # name setting 「只带工号」; no HR account
    for name in ("admin", "boss", "zed", "cli"):  # admins (local or HR-appointed), unlisted local worker, client: untouched
        b, a = before[name], now[name]
        assert (a.role, a.managed_by, a.display_name, a.employee_no, a.active, a.password_hash) == (
            b.role, b.managed_by, b.display_name, b.employee_no, b.active, b.password_hash), name
    assert "E-9" not in now  # boss holds HR user 109: no worker account next to the admin one
    # password sign-in is refused for every roster account, the adopted one included (its old password no longer counts),
    # with the answer an unknown user name gets (no enumeration of HR's workers)
    for name in ("ann", "E-2"):
        r = login(name)
        assert r.status_code == 401 and r.json()["detail"] == LOGIN_FAILED
    assert login("ann", "wrong-password-123").status_code == 401
    assert login("zed").status_code == 200 and login("admin").status_code == 200
    # idempotent: the next round changes nothing and creates nothing
    again = feed(snapshot())
    assert {k: again["roster"][k] for k in ("created", "adopted", "updated", "deactivated")} == dict.fromkeys(
        ("created", "adopted", "updated", "deactivated"), 0)
    assert len(users()) == len(now)
    # the users page says where each account comes from (staff only)
    rows = {u["username"]: u for u in api("GET", "/api/v2/users")}
    assert (rows["ann"]["source"], rows["ann"]["source_label"], rows["E-2"]["hr_role_label"]) == ("hr_roster", "HR 名单", "组长")
    assert (rows["boss"]["source"], rows["admin"]["source"], rows["zed"]["source"]) == ("hr_sso", "local", "local")


def test_only_agreed_roster_fields_are_kept():
    snap = snapshot([entry("E-1", "Ann K.", 101, address="Hauptstr. 1", iban="DE00", health="x"), entry("E-2", "Bo L.", 102, "supervisor"),
                     entry("E-3", "E-3"), entry("E-9", "Max B.", 109), {"display_name": "no emp"}, entry("E-1", "dup", 1),
                     entry("E-5", "Eve R.", "abc", "boss")])
    out = feed(snap)
    assert out["counts"]["roster_dropped"] == 2
    with main.SessionLocal() as db:
        stored = json.loads(db.scalar(select(HrSnapshot.payload_json).where(HrSnapshot.tenant_id == STATE["tenant_id"],
                                                                             HrSnapshot.version == snap["version"])))
    assert all(set(e) == {"emp_no", "display_name", "hr_user_id", "role"} for e in stored["roster"])
    assert "Hauptstr" not in json.dumps(stored) and "DE00" not in json.dumps(stored)
    assert next(e for e in stored["roster"] if e["emp_no"] == "E-5") == {"emp_no": "E-5", "display_name": "Eve R.", "hr_user_id": None,
                                                                         "role": "worker"}
    # a broken roster value is dropped: nobody is created or switched off
    broken = snapshot({"E-1": "Ann"})
    out = feed(broken)
    assert "roster" not in out["counts"] and out["roster"]["status"] == "no_roster"
    assert users()["E-5"].active and users()["ann"].active
    feed(snapshot())  # back to the four of ROSTER (E-5 is off again)
    assert not users()["E-5"].active


def test_off_the_fresh_roster_switches_off_and_a_stale_one_switches_nobody_off():
    bo = users()["E-2"]
    session = {"Authorization": "Bearer " + main.make_token(bo)}
    assert client.get("/api/v1/me", headers=session).status_code == 200
    out = feed(snapshot([e for e in ROSTER if e["emp_no"] != "E-2"]))
    assert out["roster"]["deactivated"] == 1
    bo = users()["E-2"]
    assert (bo.active, bo.deactivated_by) == (False, "roster")
    assert client.get("/api/v1/me", headers=session).status_code == 401  # the open session ends at its next request
    # an admin cannot switch it on by hand: the roster decides
    r = client.put(f"/api/v2/users/{bo.id}/active", headers=H["admin"], json={"active": True})
    assert r.status_code == 409 and "HR 人员名单" in r.json()["detail"]
    # stale (HR unreachable for 7 hours): a roster without E-3 switches nobody off, one exception says why
    feed(snapshot([e for e in ROSTER if e["emp_no"] != "E-2"]))
    age_snapshot(7)
    with main.SessionLocal() as db:  # the roster held now lacks E-3 too (as an older HR answer could)
        snap = HS.current_snapshot(db, STATE["tenant_id"])
        data = json.loads(snap.payload_json)
        data["roster"] = [e for e in data["roster"] if e["emp_no"] != "E-3"]
        snap.payload_json = json.dumps(data)
        HS._CACHE.pop(STATE["tenant_id"], None)
        db.commit()
    out = rerun()
    assert out["roster"] == {"status": "stale", "deactivated": 0}
    assert users()["E-3"].active
    stale = open_exceptions("hr_roster")
    assert len(stale) == 1 and "不停用任何人" in stale[0].message and "小时没有更新" in stale[0].message
    # not today's roster (HR's day is yesterday): nobody switched off either
    out = feed(snapshot([e for e in ROSTER if e["emp_no"] not in ("E-2", "E-3")], day=HS.local_day() - timedelta(days=1)))
    assert out["roster"]["status"] == "stale" and users()["E-3"].active
    assert "今天的还没收到" in open_exceptions("hr_roster")[0].message
    # fresh again: E-2 is back on (only the roster switches it on), the exception resolves itself
    out = feed(snapshot())
    assert out["roster"]["reactivated"] == 1 and users()["E-2"].active and users()["E-2"].deactivated_by == ""
    assert open_exceptions("hr_roster") == []


def test_admin_switch_off_is_kept_and_duplicates_are_listed():
    e3 = users()["E-3"]
    api("PUT", f"/api/v2/users/{e3.id}/active", json={"active": False})
    assert users()["E-3"].deactivated_by == "admin"
    out = feed(snapshot())
    assert out["roster"]["kept_inactive"] == 1 and not users()["E-3"].active  # the roster does not undo an admin
    rows = {u["username"]: u for u in api("GET", "/api/v2/users")}
    assert rows["E-3"]["deactivated_label"] == "管理员停用"
    api("PUT", f"/api/v2/users/{e3.id}/active", json={"active": True})
    assert users()["E-3"].active and users()["E-3"].deactivated_by == ""
    # two more local accounts of one emp_no: the first is adopted, the other is switched off for good (it would bypass the
    # roster) and listed for the admin
    with main.SessionLocal() as db:
        for name in ("lea", "lea2"):
            db.add(main.User(tenant_id=STATE["tenant_id"], username=name, display_name=name, role="worker", employee_no="E-4",
                             password_hash=main.pwd.hash(PW)))
        db.commit()
    out = feed(snapshot(ROSTER + [entry("E-4", "Lea M.", 104)]))
    assert out["roster"]["merged"] == 1
    lea, lea2 = users()["lea"], users()["lea2"]
    assert (lea.managed_by, lea.display_name) == ("hr_roster", "Lea M.")
    assert (lea2.managed_by, lea2.active, lea2.deactivated_by) == ("merged", False, "roster")
    assert login("lea2").status_code == 401
    dup = [e for e in open_exceptions("hr_roster") if e.dedupe_key == "hr-roster-dup:E-4"]
    assert len(dup) == 1 and "lea2" in dup[0].message and "已停用" in dup[0].message
    rows = {u["username"]: u for u in api("GET", "/api/v2/users")}
    assert "已有 HR 名单账号" in rows["lea2"]["deactivated_label"]
    feed(snapshot())


def test_single_sign_on_merges_with_the_roster_and_refuses_the_unlisted(monkeypatch):
    monkeypatch.setattr(main, "WMS_INSTANCE_SLUG", "")
    monkeypatch.delenv("WMS_SSO_SECRET", raising=False)
    feed(snapshot())
    count = len(users())
    # found by HR user id (set by the roster): the same account, the roster's short name (HR's setting), not the claim's
    r = sso(102, "E-2", name="Bob Long")
    assert r.status_code == 200 and "/pda" in r.text
    me = client.get("/api/v1/me", headers=session_of(r)).json()
    assert (me["username"], me["display_name"], me["employee_no"], me["role"]) == ("E-2", "Bo L.", "E-2", "worker")
    # merged: E-3's roster account had no HR id yet — it gets this one, no second account
    r = sso(103, "E-3")
    assert r.status_code == 200
    e3 = users()["E-3"]
    assert e3.hr_user_id == "103" and len(users()) == count and len(by_emp("E-3")) == 1
    # not on the fresh roster: refused in Chinese, no account made
    r = sso(404, "E-404")
    assert r.status_code == 403 and "不在这个仓的 HR 人员名单里" in r.json()["detail"]
    assert len(users()) == count
    # the emp_no on the roster belongs to another HR account: refused
    r = sso(999, "E-1")
    assert r.status_code == 403 and "另一个 HR 账号" in r.json()["detail"]
    # off the roster: refused, and the account is not switched on by the sign-on
    feed(snapshot([e for e in ROSTER if e["emp_no"] != "E-2"]))
    r = sso(102, "E-2")
    assert r.status_code == 403 and not users()["E-2"].active
    # HR down for 7 hours (stale): the roster no longer refuses, but an account the roster switched off stays off
    age_snapshot(7)
    assert sso(101, "E-1").status_code == 200
    r = sso(102, "E-2")
    assert r.status_code == 403 and "HR 人员名单" in r.json()["detail"] and not users()["E-2"].active
    feed(snapshot())  # fresh again and listed: the roster switches E-2 on
    assert sso(102, "E-2").status_code == 200
    # a WMS admin switched the account off: a sign-on does not undo it
    api("PUT", f"/api/v2/users/{users()['E-3'].id}/active", json={"active": False})
    r = sso(103, "E-3")
    assert r.status_code == 403 and r.json()["detail"] == ADMIN_OFF
    api("PUT", f"/api/v2/users/{users()['E-3'].id}/active", json={"active": True})
    # revoked by HR: switched off at once; the next sign-on HR signs brings it back (as in phase 1)
    rv = client.post("/api/v2/sso/revoke", json={"token": hr_token(101, "", action="revoke")})
    assert rv.json() == {"revoked": 1} and users()["ann"].deactivated_by == "hr"
    assert sso(101, "E-1").status_code == 200 and users()["ann"].active
    # an HR appointment (admin) takes the account out of the roster's hands
    r = sso(103, "E-3", role="admin", target="console")
    assert r.status_code == 200
    e3 = users()["E-3"]
    assert (e3.role, e3.managed_by) == ("admin", "")
    out = feed(snapshot())
    assert users()["E-3"].role == "admin" and out["roster"]["skipped"] == 2  # boss and E-3: admin accounts, never touched
    with main.SessionLocal() as db:  # back to a worker roster account for the following tests
        u = db.get(main.User, e3.id)
        u.role, u.managed_by = "worker", "hr_roster"
        db.commit()


def test_switch_off_keeps_accounts_and_stops_the_roster(monkeypatch):
    monkeypatch.setattr(main, "WMS_INSTANCE_SLUG", "")
    monkeypatch.setenv("WMS_ROSTER_SYNC", "0")
    out = feed(snapshot([entry("E-1", "Ann K.", 101)]))
    assert out["roster"] == {"status": "disabled"}
    assert all(users()[n].active for n in ("ann", "E-2", "E-3"))  # nobody switched off, accounts kept
    assert sso(404, "E-404").status_code == 200  # and sign-on works as in phase 1
    assert login("ann").status_code == 401  # a roster account stays HR-managed (no password of its own)
    monkeypatch.delenv("WMS_ROSTER_SYNC")
    feed(snapshot())


def test_client_accounts_never_see_worker_names(monkeypatch):
    monkeypatch.setattr(main, "WMS_INSTANCE_SLUG", "")
    feed(snapshot([e for e in ROSTER if e["emp_no"] != "E-3"], day=HS.local_day()))
    # 0.10: the client role is off in this labour warehouse — every call ends the session (401), nothing is returned
    # (before 0.10: 403 on the lists, and exceptions / tasks / me without names)
    for path in ("/api/v2/users", "/api/v2/hr-sync", "/api/v2/hr-sync/snapshot", "/api/v2/exceptions", "/api/v1/tasks", "/api/v1/me"):
        r = client.get(path, headers=H["cli"])
        assert r.status_code == 401, (path, r.status_code)
        for name in ("Ann K.", "Bo L.", "Max B.", "Lea M."):
            assert name not in r.text
    # staff see them (console users page, snapshot view), and the 下发通道 card counts the roster accounts
    assert "Ann K." in json.dumps(api("GET", "/api/v2/users"), ensure_ascii=False)
    status = api("GET", "/api/v2/hr-sync")
    assert status["roster"]["sent_by_hr"] and status["roster"]["fresh"] and status["roster"]["listed"] == 3
    # on: ann, E-2 (E-9 is boss's admin account); off: E-3 (not listed now), E-5, lea (E-4)
    assert (status["roster"]["accounts_active"], status["roster"]["accounts_inactive"]) == (2, 3)
    feed(snapshot())


def test_the_integration_round_pulls_and_applies_the_roster(monkeypatch):
    snap = snapshot(ROSTER + [entry("E-6", "Kai P.", 106)])

    class Answer:
        status_code, text = 200, ""

        def json(self):
            return snap

    monkeypatch.setattr(HS.httpx, "get", lambda url, headers=None, timeout=None: Answer())
    with main.SessionLocal() as db:
        out = HS.sync_round(db, db.get(main.Tenant, STATE["tenant_id"]), now=datetime.now(timezone.utc) + timedelta(minutes=5))
    assert out["status"] == "updated" and out["roster"]["created"] == 1 and out["hr_jobs"] == {"status": "no_hr_jobs"}
    assert users()["E-6"].display_name == "Kai P."


# ── review round R11b: local duplicates, login answers, session cuts, admin switch-off, absent roster ──────────────

def add_local(username, emp, *, active=True, deactivated_by=""):
    """A local password worker account made directly in the database (as an admin could before the 409)."""
    with main.SessionLocal() as db:
        db.add(main.User(tenant_id=STATE["tenant_id"], username=username, display_name=username.title(), role="worker",
                         employee_no=emp, password_hash=main.pwd.hash(PW), active=active, deactivated_by=deactivated_by))
        db.commit()


def me_status(headers):
    r = client.get("/api/v1/me", headers=headers)
    return r.status_code, (r.json().get("detail") if r.status_code != 200 else "")


def bearer(response):
    assert response.status_code == 200, response.text
    return {"Authorization": "Bearer " + response.json()["access_token"]}


def test_no_local_password_account_for_an_emp_no_the_roster_manages(monkeypatch):
    monkeypatch.setattr(main, "WMS_INSTANCE_SLUG", "")
    feed(snapshot())  # listed: E-1 (ann), E-2, E-3; roster accounts off: E-4 (lea), E-5, E-6
    def create(emp, username):
        return client.post("/api/v1/users", headers=H["admin"], json={"username": username, "display_name": "Local", "password": PW,
                                                                      "role": "worker", "employee_no": emp})
    for emp in ("E-1", " E-5 "):  # listed today / a roster account that is off today: both are HR's
        r = create(emp, f"local-{emp.strip()}")
        assert r.status_code == 409 and r.json()["detail"] == f"工号 {emp.strip()} 由 HR 名单管理：请从 HR 进入，不要建本地账号"
    # listed on the fresh roster before the round made the account: refused too
    with main.SessionLocal() as db:
        HS.store_snapshot(db, db.get(main.Tenant, STATE["tenant_id"]), snapshot(ROSTER + [entry("E-12", "Neu N.")]))
        db.commit()
    assert create("E-12", "local-e12").status_code == 409
    assert create("E-70", "local-e70").status_code == 201  # a number HR does not manage: as before
    assert login("local-e70").status_code == 200
    # switching one on again: a local account of a roster number (made before) and one the roster merged away → 409
    add_local("eve-old", "E-5", active=False, deactivated_by="admin")
    for name in ("eve-old", "lea2"):
        r = client.put(f"/api/v2/users/{users()[name].id}/active", headers=H["admin"], json={"active": True})
        assert r.status_code == 409 and "由 HR 名单管理" in r.json()["detail"], name
        assert not users()[name].active
    assert not any(u.username.startswith("local-E") for u in users().values())
    # the next round takes eve-old out for good too (E-5 is not listed today, but its roster account is here)
    assert feed(snapshot())["roster"]["merged"] == 1
    eve = users()["eve-old"]
    assert (eve.active, eve.deactivated_by, eve.managed_by) == (False, "roster", "merged")
    assert users()["local-e70"].active and users()["local-e70"].managed_by == ""  # not HR's number: untouched


def test_a_later_local_duplicate_is_switched_off_by_the_roster(monkeypatch):
    monkeypatch.setattr(main, "WMS_INSTANCE_SLUG", "")
    feed(snapshot())
    add_local("ann2", "E-1")  # next to ann, HR's roster account of E-1 (listed today)
    add_local("eve2", "E-5")  # next to E-5's roster account, which is off today
    assert login("ann2").status_code == 200
    session = bearer(login("ann2"))
    out = feed(snapshot())
    assert out["roster"]["merged"] == 2
    for name in ("ann2", "eve2"):
        u = users()[name]
        assert (u.active, u.deactivated_by, u.managed_by) == (False, "roster", "merged"), name
    assert login("ann2").status_code == 401 and login("eve2").status_code == 401 and me_status(session)[0] == 401
    dup = [e for e in open_exceptions("hr_roster") if e.dedupe_key == "hr-roster-dup:E-1"]
    assert len(dup) == 1 and "ann2" in dup[0].message and "HR 名单账号 ann，" in dup[0].message
    # it stays off: the next round changes nothing, an admin cannot switch it on, and when E-1 leaves the roster no
    # account of E-1 is left working
    assert feed(snapshot())["roster"]["merged"] == 0
    assert client.put(f"/api/v2/users/{users()['ann2'].id}/active", headers=H["admin"], json={"active": True}).status_code == 409
    feed(snapshot([e for e in ROSTER if e["emp_no"] != "E-1"]))
    assert [u.username for u in by_emp("E-1") if u.active] == []
    feed(snapshot())
    assert [u.username for u in by_emp("E-1") if u.active] == ["ann"]


def test_login_answers_alike_for_roster_accounts_unknown_names_and_wrong_passwords():
    answers = [login("E-2"), login("ann"), login(f"nobody-{uuid.uuid4().hex[:6]}"), login("zed", "wrong-password-123")]
    assert [r.status_code for r in answers] == [401] * 4
    assert {r.json()["detail"] for r in answers} == {LOGIN_FAILED}
    assert login("zed").status_code == 200  # a local account with its password: as before


def test_adoption_and_switch_offs_end_the_sessions_opened_before(monkeypatch):
    monkeypatch.setattr(main, "WMS_INSTANCE_SLUG", "")
    monkeypatch.delenv("WMS_SSO_SECRET", raising=False)
    add_local("kim", "E-14")
    password_session = bearer(login("kim"))
    assert me_status(password_session) == (200, "")
    with_kim = ROSTER + [entry("E-14", "Kim S.", 114)]
    out = feed(snapshot(with_kim))
    assert out["roster"]["adopted"] == 1 and users()["kim"].managed_by == "hr_roster"
    assert me_status(password_session) == (401, SESSION_ENDED)  # the password session ends with the adoption (same second)
    sso_session = session_of(sso(114, "E-14"))
    assert me_status(sso_session) == (200, "")  # a sign-on right after the adoption works
    # off the roster and listed again: the session from before the switch-off does not come back
    feed(snapshot())
    feed(snapshot(with_kim))
    assert users()["kim"].active and me_status(sso_session) == (401, SESSION_ENDED)
    # an admin's switch-off and switch-on: the same
    sso_session = session_of(sso(114, "E-14"))
    kim = users()["kim"].id
    api("PUT", f"/api/v2/users/{kim}/active", json={"active": False})
    api("PUT", f"/api/v2/users/{kim}/active", json={"active": True})
    assert me_status(sso_session) == (401, SESSION_ENDED)
    assert me_status(session_of(sso(114, "E-14"))) == (200, "")
    # HR's revoke: the same, and the sign-on HR signs next brings the account back
    sso_session = session_of(sso(114, "E-14"))
    client.post("/api/v2/sso/revoke", json={"token": hr_token(114, "", action="revoke")})
    api("PUT", f"/api/v2/users/{kim}/active", json={"active": True})
    assert me_status(sso_session) == (401, SESSION_ENDED)
    feed(snapshot())


def test_every_account_the_roster_creates_or_adopts_gets_its_own_random_password():
    add_local("uma", "E-15")
    add_local("vic", "E-16")
    out = feed(snapshot(ROSTER + [entry("E-15", "Uma A."), entry("E-16", "Vic B."), entry("E-17", "Wen C."), entry("E-18", "Xia D.")]))
    assert (out["roster"]["created"], out["roster"]["adopted"]) == (2, 2)
    hashes = [users()[n].password_hash for n in ("uma", "vic", "E-17", "E-18")]
    assert len(set(hashes)) == 4
    assert not any(main.pwd.verify(PW, h) for h in hashes)
    feed(snapshot())


def test_an_admin_switch_off_outside_the_roster_is_not_undone_by_a_sign_on(monkeypatch):
    monkeypatch.setattr(main, "WMS_INSTANCE_SLUG", "")
    monkeypatch.delenv("WMS_SSO_SECRET", raising=False)
    feed(snapshot())
    boss = users()["boss"]  # HR appointment (admin by sign-on): not run by the roster
    assert boss.managed_by == "" and sso(109, "E-9", role="admin", target="console").status_code == 200
    api("PUT", f"/api/v2/users/{boss.id}/active", json={"active": False})
    r = sso(109, "E-9", role="admin", target="console")
    assert r.status_code == 403 and r.json()["detail"] == ADMIN_OFF and not users()["boss"].active
    # HR revoking it afterwards keeps it the admin's switch-off
    assert client.post("/api/v2/sso/revoke", json={"token": hr_token(109, "", action="revoke")}).json() == {"revoked": 1}
    assert users()["boss"].deactivated_by == "admin"
    assert sso(109, "E-9", role="admin", target="console").status_code == 403
    # switched on by an admin, then revoked by HR: the next sign-on HR signs brings it back (as in phase 1)
    api("PUT", f"/api/v2/users/{boss.id}/active", json={"active": True})
    client.post("/api/v2/sso/revoke", json={"token": hr_token(109, "", action="revoke")})
    assert users()["boss"].deactivated_by == "hr"
    assert sso(109, "E-9", role="admin", target="console").status_code == 200 and users()["boss"].active


def test_a_snapshot_without_the_roster_key_keeps_phase_1(monkeypatch):
    monkeypatch.setattr(main, "WMS_INSTANCE_SLUG", "")
    monkeypatch.delenv("WMS_SSO_SECRET", raising=False)
    feed(snapshot())
    before = {u.username: (u.active, u.deactivated_by, u.managed_by) for u in users().values()}
    out = feed(snapshot(None))  # HR omits the key (an older HR, or the roster switched off in HR)
    assert "roster" not in out["counts"] and out["roster"] == {"status": "no_roster"}
    assert out["hr_jobs"] == {"status": "no_hr_jobs"}
    assert rerun()["roster"] == {"status": "no_roster"}
    assert {u.username: (u.active, u.deactivated_by, u.managed_by) for u in users().values()} == before  # nobody switched off
    r = sso(405, "E-405")  # phase 1: a sign-on is not checked against a roster
    assert r.status_code == 200 and client.get("/api/v1/me", headers=session_of(r)).json()["employee_no"] == "E-405"
    assert login("ann").status_code == 401  # a roster account stays HR's
    feed(snapshot())
    assert users()["E-2"].active


# ── 6.3 start-up warning ─────────────────────────────────────────────────────

def test_shared_deployment_warning(monkeypatch, caplog):
    eng = create_engine("sqlite://")
    main.Base.metadata.create_all(eng)
    with sessionmaker(bind=eng)() as db:
        one = main.Tenant(slug="only", name="Only")
        db.add(one)
        db.commit()
        monkeypatch.setenv("HR_JOBS_URL", "https://hr.example.com/api/v1/work-jobs/ingest")
        monkeypatch.delenv("WMS_SSO_SECRET", raising=False)
        assert HS.shared_env_warning(db) is None  # one warehouse: a classic deployment, no warning
        two = main.Tenant(slug="second", name="Second")
        db.add(two)
        db.commit()
        with caplog.at_level("WARNING", logger="wms.hrsync"):
            message = HS.shared_env_warning(db)
        db.commit()
        assert "HR_JOBS_URL" in message and "必须留空" in message and "second" not in message
        assert any("shared deployment" in r.message for r in caplog.records)
        rows = db.scalars(select(WmsException).where(WmsException.dedupe_key == HS.SHARED_ENV_KEY)).all()
        assert sorted(r.tenant_id for r in rows) == sorted([one.id, two.id]) and {r.severity for r in rows} == {"critical"}
        HS.shared_env_warning(db)  # once: a restart does not add a second one
        db.commit()
        assert len(db.scalars(select(WmsException).where(WmsException.dedupe_key == HS.SHARED_ENV_KEY)).all()) == 2
        monkeypatch.delenv("HR_JOBS_URL")
        monkeypatch.setenv("WMS_SSO_SECRET", "s" * 40)
        assert "WMS_SSO_SECRET" in HS.shared_env_warning(db)
        monkeypatch.delenv("WMS_SSO_SECRET")
        assert HS.shared_env_warning(db) is None
        db.commit()
        assert {r.status for r in db.scalars(select(WmsException).where(WmsException.dedupe_key == HS.SHARED_ENV_KEY)).all()} == {"resolved"}
    eng.dispose()
    # the start-up hook (main.lifespan) runs it on the deployment's own database and never fails the start
    monkeypatch.setenv("HR_JOBS_URL", "https://hr.example.com/api/v1/work-jobs/ingest")

    async def idle():  # no outbox flushes against other test files' events while the app is up
        return None

    monkeypatch.setattr(main, "outbox_loop", idle)
    with main.SessionLocal() as db:  # a second warehouse on this deployment (also when this file runs alone)
        if db.scalar(select(main.Tenant).where(main.Tenant.slug == SLUG + "-2")) is None:
            db.add(main.Tenant(slug=SLUG + "-2", name="Second WH"))
            db.commit()
    with mock.patch.object(HS, "shared_env_warning", side_effect=RuntimeError("boom")):
        with TestClient(main.app) as started:  # a failing check: logged, the app starts anyway
            assert started.get("/healthz").status_code == 200
    with TestClient(main.app):  # the check runs (several warehouses in the test database)
        pass
    with main.SessionLocal() as db:
        row = db.scalar(select(WmsException).where(WmsException.tenant_id == STATE["tenant_id"], WmsException.dedupe_key == HS.SHARED_ENV_KEY))
        assert row is not None and row.status == "open" and row.category == "deployment_config"
    monkeypatch.delenv("HR_JOBS_URL")
    with main.SessionLocal() as db:
        HS.shared_env_warning(db)
        db.commit()


# ── start-up migration of the new user columns ───────────────────────────────

OLD_USERS = """CREATE TABLE wms_users (id VARCHAR(36) NOT NULL, tenant_id VARCHAR(36), username VARCHAR(100), display_name VARCHAR(160),
 password_hash VARCHAR(255), role VARCHAR(20), employee_no VARCHAR(80), client_code VARCHAR(100), active BOOLEAN,
 hr_user_id VARCHAR(40), PRIMARY KEY (id))"""


def _migrate_users(monkeypatch, engine):
    with engine.begin() as conn:
        conn.execute(text(OLD_USERS))
        conn.execute(text("INSERT INTO wms_users (id, tenant_id, username, display_name, password_hash, role, employee_no, client_code, "
                          "active, hr_user_id) VALUES ('u-old', 't-old', 'old', 'Old', 'x', 'worker', 'E-1', '', TRUE, '')"))
    monkeypatch.setattr(main, "engine", engine)
    for _ in range(2):  # idempotent
        main.ensure_added_columns()
    cols = {c["name"] for c in inspect(engine).get_columns("wms_users")}
    assert {"managed_by", "hr_role", "deactivated_by", "sessions_valid_after"} <= cols
    with engine.connect() as conn:
        assert tuple(conn.execute(text("SELECT managed_by, hr_role, deactivated_by, sessions_valid_after FROM wms_users")).one()) == (
            "", "", "", None)  # no session cut for existing accounts
    with sessionmaker(bind=engine)() as db:  # the ORM reads and writes the new column on the upgraded table
        user = db.get(main.User, "u-old")
        assert user.sessions_valid_after is None and not main.session_ended(user, {"iat": 0})
        main.end_sessions(user)
        db.commit()
        cut = main.as_utc(db.get(main.User, "u-old").sessions_valid_after).timestamp()
        assert main.session_ended(user, {"iat": cut - 1}) and not main.session_ended(user, {"iat": cut + 1})


def test_user_columns_migrate_sqlite(monkeypatch, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    try:
        _migrate_users(monkeypatch, engine)
    finally:
        engine.dispose()


@pytest.mark.skipif(not os.getenv("WMS_TEST_POSTGRES_URL"), reason="set WMS_TEST_POSTGRES_URL to an empty scratch PostgreSQL database")
def test_user_columns_migrate_postgresql(monkeypatch):
    url = os.environ["WMS_TEST_POSTGRES_URL"].replace("postgresql://", "postgresql+psycopg://", 1)
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS wms_users"))
    try:
        _migrate_users(monkeypatch, engine)
    finally:
        with engine.begin() as conn:
            conn.execute(text("DROP TABLE IF EXISTS wms_users"))
        engine.dispose()


def test_roster_switched_off_in_hr_lets_a_roster_stopped_worker_in_again(monkeypatch):
    """Before: with the roster switched off in HR, a worker the roster had switched off stayed locked out (403) although
    HR placed him again and signed his launch; the HR switch-off was no rollback to phase 1."""
    monkeypatch.setattr(main, "WMS_INSTANCE_SLUG", "")
    feed(snapshot())                                                       # E-1 listed → active
    feed(snapshot([e for e in ROSTER if e["emp_no"] != "E-1"]))            # placement ended → switched off by the roster
    acct = by_emp("E-1")[0]
    assert not acct.active and acct.deactivated_by == "roster"
    assert sso(101, "E-1").status_code == 403                              # roster enforced: refused
    out = feed(snapshot(None))                                             # HR switched the roster off: no 'roster' key
    assert out["roster"]["status"] != "applied"
    r = sso(101, "E-1")                                                    # HR's signed launch decides, as in phase 1
    assert r.status_code == 200, r.text
    assert by_emp("E-1")[0].active
    feed(snapshot())
