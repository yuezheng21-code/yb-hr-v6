"""平台开通接口 (contract P1, ext/platform.py) and what phase 1 needs around it before several client warehouses share one
deployment: the switch and key check, create / update / adopt, default locations per mode, status without secrets,
停用 (logins, sign-on, open sessions, background loops) and reactivation, the stored link working for SSO, the HR
pushes and the downlink exactly as a pasted 对接码 does; the outbox no longer losing records HR refuses inside a 200
(docs/HR与WMS仓库打通方案.md 3.d); 智能体模型 keys per warehouse (no admin changes another warehouse's or the
deployment default) and the start-up migration of that table; the login page showing only the chosen warehouse's HR."""
import asyncio
import json
import os
import tempfile
import uuid
from datetime import datetime, timedelta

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
from sqlalchemy import create_engine, delete, inspect, select, text  # noqa: E402

import main  # noqa: E402
from ext import ai_admin as R  # noqa: E402
from ext import ai_provider as P  # noqa: E402
from ext import hrjobs, hrkpis, hrsync, monitor  # noqa: E402
from ext import platform as PL  # noqa: E402
from ext.models import WmsAiProviderConfig, WmsException  # noqa: E402

client = TestClient(main.app)
KEY = "plat-" + "k" * 40
HR_URL = "https://hr.example.com"
SSO_A, SSO_B = "s" * 48, "t" * 48
PUSH_A, PUSH_B = "ybk_" + "a" * 40, "ybk_" + "b" * 40
PASSWORD = "Password-123456!"
RUN = uuid.uuid4().hex[:6]


def slug(name: str) -> str:
    return f"pt-{name}-{RUN}"


def body(**over) -> dict:
    data = {"name": "Dortmund 9", "warehouse_code": "DTM9", "wms_mode": "hub", "active": True, "hr_url": HR_URL,
            "sso_secret": SSO_A, "ingest_key": PUSH_A}
    data.update(over)
    return data


def auth(key: str = KEY) -> dict:
    return {"Authorization": f"Bearer {key}"}


def put(s: str, expect: int = 200, **over):
    r = client.put(f"/api/v1/platform/tenants/{s}", headers=auth(), json=body(**over))
    assert r.status_code == expect, (r.status_code, r.text)
    return r.json()


def tenant(s: str):
    with main.SessionLocal() as db:
        return db.scalar(select(main.Tenant).where(main.Tenant.slug == s))


def locations(tenant_id: str) -> dict:
    with main.SessionLocal() as db:
        return {x.code: x.zone_type for x in db.scalars(select(main.WarehouseLocation).where(main.WarehouseLocation.tenant_id == tenant_id))}


def add_user(tenant_id: str, username: str, role: str = "admin", **kw):
    with main.SessionLocal() as db:
        db.add(main.User(tenant_id=tenant_id, username=username, display_name=username, password_hash=main.pwd.hash(PASSWORD), role=role, **kw))
        db.commit()


def login(s: str, username: str):
    return client.post("/api/v1/auth/login", json={"tenant_slug": s, "username": username, "password": PASSWORD})


def token_for(s: str, username: str) -> dict:
    r = login(s, username)
    assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["access_token"]}


def hr_token(secret: str, aud: str, **kw) -> str:
    claims = {"iss": "yb-hr", "aud": aud, "sub": "1043", "jti": uuid.uuid4().hex, "iat": datetime.utcnow(),
              "exp": datetime.utcnow() + timedelta(seconds=60), "name": "Ahmed K.", "username": "ahmed", "role": "worker",
              "employee_no": "1043", "target": "pda"}
    claims.update(kw)
    return pyjwt.encode(claims, secret, algorithm="HS256")


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("WMS_PLATFORM_KEY", KEY)
    monkeypatch.delenv("WMS_SSO_SECRET", raising=False)
    monkeypatch.delenv("WMS_AI_DEFAULT_TENANT", raising=False)
    monkeypatch.delenv("HR_JOBS_URL", raising=False)
    monkeypatch.setenv("WMS_PUBLIC_URL", "https://wms.example.com")
    monkeypatch.setattr(main, "WMS_INSTANCE_SLUG", "")
    monkeypatch.setattr(main, "WMS_HR_URL", "")
    monkeypatch.setattr(main, "ERP_INGEST_URL", "")


def setup_module():
    main.Base.metadata.create_all(main.engine)
    main.ensure_added_columns()


# ── switch and key ───────────────────────────────────────────────────────────

def test_off_without_key_looks_like_a_missing_path(monkeypatch):
    s = slug("off")
    for value in (None, "short-key"):
        if value is None:
            monkeypatch.delenv("WMS_PLATFORM_KEY", raising=False)
        else:
            monkeypatch.setenv("WMS_PLATFORM_KEY", value)  # shorter than 32 characters = off
        for method, path, kw in (("PUT", f"/api/v1/platform/tenants/{s}", {"json": body()}),
                                 ("PUT", f"/api/v1/platform/tenants/{s}", {"content": b"{not json"}),
                                 ("GET", f"/api/v1/platform/tenants/{s}", {}),
                                 ("POST", f"/api/v1/platform/tenants/{s}/deactivate", {})):
            r = client.request(method, path, headers=auth(value or KEY), **kw)
            assert r.status_code == 404 and r.json() == {"detail": "Not Found"}, (value, method, r.text)
    assert client.get("/api/v1/platform/nothing-here").json() == {"detail": "Not Found"}
    assert tenant(s) is None


def test_wrong_or_missing_key_is_401_without_a_reason(monkeypatch):
    s = slug("auth")
    calls = []
    real = PL.hmac.compare_digest

    def spy(a, b):
        calls.append((len(a), len(b)))
        return real(a, b)

    monkeypatch.setattr(PL.hmac, "compare_digest", spy)
    for headers in ({}, auth("x" * 40), auth(KEY + "x"), auth(KEY[:-1]), {"Authorization": f"Basic {KEY}"}, {"Authorization": KEY}):
        for method, path, kw in (("PUT", f"/api/v1/platform/tenants/{s}", {"json": body()}),
                                 ("PUT", f"/api/v1/platform/tenants/{s}", {"content": b"{broken"}),  # key before body
                                 ("GET", f"/api/v1/platform/tenants/{s}", {}),
                                 ("POST", f"/api/v1/platform/tenants/{s}/deactivate", {})):
            r = client.request(method, path, headers=headers, **kw)
            assert r.status_code == 401 and r.json() == {"detail": "Unauthorized"}, (headers, method, r.text)
    # digests of equal length are compared, whatever the length of the key that was sent
    assert calls and all(pair == (32, 32) for pair in calls)
    assert tenant(s) is None
    assert client.get(f"/api/v1/platform/tenants/{s}", headers={"Authorization": f"bearer {KEY}"}).status_code == 404  # right key


# ── create / update / adopt ──────────────────────────────────────────────────

def test_put_creates_once_then_updates_without_new_rows():
    s = slug("dtm9")
    out = put(s, admin={"username": "lead", "display_name": "Site Lead"})
    assert out["created"] is True and out["slug"] == s and out["wms_mode"] == "hub" and out["active"] is True
    assert out["locations_seeded"] == 7 and out["admin_created"] is True
    assert out["console_url"] == f"https://wms.example.com/console?slug={s}" and out["pda_url"] == f"https://wms.example.com/pda?slug={s}"
    text_out = json.dumps(out)
    assert SSO_A not in text_out and PUSH_A not in text_out
    t = tenant(s)
    assert out["tenant_id"] == t.id
    assert (t.name, t.managed_by, t.wms_mode, t.active, t.erp_warehouse_code, t.hr_url, t.erp_client_code) == \
        ("Dortmund 9", "hr", "hub", True, "DTM9", HR_URL, "")
    assert t.hr_linked_at is not None
    # encrypted exactly where the 对接码 puts them
    assert SSO_A not in t.hr_sso_secret_ciphertext and main.decrypt_key(t.hr_sso_secret_ciphertext) == SSO_A
    assert PUSH_A not in t.erp_key_ciphertext and main.decrypt_key(t.erp_key_ciphertext) == PUSH_A
    locs = locations(t.id)
    assert locs == {"RCV-01": "receiving", "RES-A01": "storage", "PICK-A01": "pick", "RET-01": "returns", "QUAR-01": "quarantine",
                    "BATT-Q01": "quarantine", "DOCK-01": "dock"}
    # the flows find what they need: a non-battery quarantine for mode-A returns, the battery spot without a warning
    from ext import return_units
    with main.SessionLocal() as db:
        assert return_units._quarantine_location(db, t.id).code == "QUAR-01"
        lead = db.scalar(select(main.User).where(main.User.tenant_id == t.id, main.User.username == "lead"))
        assert lead.role == "admin" and lead.display_name == "Site Lead" and not main.pwd.verify("", lead.password_hash)
        assert return_units.battery_location(db, lead).code == "BATT-Q01"
        assert not db.scalar(select(WmsException.id).where(WmsException.tenant_id == t.id, WmsException.category == "battery_location_missing"))
    # the same request again: updated, nothing seeded twice, no second tenant or admin
    again = put(s, name="Dortmund 9 Nord", admin={"username": "lead", "display_name": "Someone else"})
    assert again["created"] is False and again["locations_seeded"] == 0 and again["admin_created"] is False
    assert locations(t.id) == locs and tenant(s).name == "Dortmund 9 Nord"
    with main.SessionLocal() as db:
        assert db.scalar(select(main.Tenant.id).where(main.Tenant.slug == s)) == t.id
        assert len(db.scalars(select(main.User).where(main.User.tenant_id == t.id)).all()) == 1
        assert db.scalar(select(main.User.display_name).where(main.User.tenant_id == t.id)) == "Site Lead"  # never changed


def test_labour_mode_gets_a_dock_only_and_existing_locations_are_kept():
    s = slug("labour")
    out = put(s, wms_mode="labour", warehouse_code="UNL1")
    assert out["created"] and out["locations_seeded"] == 1 and "admin_created" not in out
    t = tenant(s)
    assert locations(t.id) == {"DOCK-01": "dock"}
    # switching the mode later never adds or removes locations
    assert put(s, wms_mode="stock", warehouse_code="UNL1")["locations_seeded"] == 0
    assert locations(t.id) == {"DOCK-01": "dock"} and tenant(s).wms_mode == "stock"
    with main.SessionLocal() as db:
        assert PL.seed_locations(db, t.id, "hub") == 0  # a warehouse with any location is never seeded


def test_hand_made_warehouse_needs_adopt():
    for managed_by in ("", "manual"):
        s = slug("manual" + (managed_by or "x"))
        with main.SessionLocal() as db:  # what manage.py / WMS_BOOTSTRAP_* create
            t = main.Tenant(slug=s, name="By hand", managed_by=managed_by)
            db.add(t)
            db.flush()
            db.add(main.WarehouseLocation(tenant_id=t.id, code="OWN-01", zone_type="storage"))
            db.commit()
        r = client.put(f"/api/v1/platform/tenants/{s}", headers=auth(), json=body())
        assert r.status_code == 409 and r.json()["detail"] == "这个 WMS 仓是手工建的，确认接管请加 adopt"
        assert tenant(s).hr_url == "" and tenant(s).erp_key_ciphertext == ""  # nothing changed
        r = client.post(f"/api/v1/platform/tenants/{s}/deactivate", headers=auth())
        assert r.status_code == 409 and "adopt" in r.json()["detail"] and tenant(s).active is True
        out = put(s, adopt=True)
        assert out["created"] is False and out["locations_seeded"] == 0
        t = tenant(s)
        assert t.managed_by == "hr" and t.hr_url == HR_URL and locations(t.id) == {"OWN-01": "storage"}
        assert put(s)["created"] is False  # HR's own from now on: no adopt needed


def test_validation_says_what_is_wrong_but_never_echoes_a_value():
    s = slug("valid")
    leaky = "LEAKY-SECRET-" + "z" * 5
    cases = ((dict(sso_secret=leaky), "单点登录密钥"), (dict(ingest_key="short"), "推送密钥"), (dict(wms_mode="none"), "labour"),
             (dict(hr_url="http://hr.example.com"), "https"), (dict(hr_url="http://localhost.attacker.example"), "https"),
             (dict(active="yes"), "active"), (dict(name=""), "name"), (dict(ingest_key="ybk_ with space " + "x" * 20), "推送密钥"),
             (dict(admin={"display_name": "x"}), "admin"))
    for over, hint in cases:
        r = client.put(f"/api/v1/platform/tenants/{s}", headers=auth(), json=body(**over))
        assert r.status_code == 422 and hint in r.json()["detail"], (over, r.text)
        assert leaky not in r.text and "short" not in r.text and "input" not in r.json()
    missing = body()
    missing.pop("active")
    assert "active" in client.put(f"/api/v1/platform/tenants/{s}", headers=auth(), json=missing).json()["detail"]
    for raw in (b"{broken", b"[1, 2]"):
        assert client.put(f"/api/v1/platform/tenants/{s}", headers=auth(), content=raw).status_code == 422
    for bad in ("DTM9", "a", "x" * 41, "a_b", "dtm%209"):
        r = client.put(f"/api/v1/platform/tenants/{bad}", headers=auth(), json=body())
        assert r.status_code in (404, 422), (bad, r.status_code)
    assert client.put("/api/v1/platform/tenants/DTM9", headers=auth(), json=body()).json()["detail"].startswith("仓代码 slug")
    assert tenant(s) is None


def test_a_pinned_one_warehouse_deployment_refuses_other_warehouses(monkeypatch):
    s = slug("pinned")
    monkeypatch.setattr(main, "WMS_INSTANCE_SLUG", "the-only-one")
    r = client.put(f"/api/v1/platform/tenants/{s}", headers=auth(), json=body())
    assert r.status_code == 409 and "WMS_INSTANCE_SLUG" in r.json()["detail"]
    assert client.get(f"/api/v1/platform/tenants/{s}", headers=auth()).status_code == 404
    assert tenant(s) is None


def test_concurrent_first_create_runs_again_as_update(monkeypatch):
    from sqlalchemy.exc import IntegrityError
    s = slug("race")
    real, calls = PL._apply, []

    def flaky(db, *args):
        calls.append(1)
        if len(calls) == 1:
            raise IntegrityError("INSERT", {}, Exception("UNIQUE constraint failed: wms_tenants.slug"))
        return real(db, *args)

    monkeypatch.setattr(PL, "_apply", flaky)
    assert put(s)["created"] is True and len(calls) == 2


# ── the stored link is what the existing paths use ───────────────────────────

def test_sso_pushes_and_downlink_use_what_the_platform_stored(monkeypatch):
    s = slug("link")
    put(s, sso_secret=SSO_A, ingest_key=PUSH_A)
    r = client.get("/sso", params={"t": hr_token(SSO_A, s)})
    assert r.status_code == 200 and "/pda" in r.text
    # rotate both: the old sign-on secret is refused at once, the new one works
    put(s, sso_secret=SSO_B, ingest_key=PUSH_B)
    assert client.get("/sso", params={"t": hr_token(SSO_A, s)}).status_code == 401
    assert client.get("/sso", params={"t": hr_token(SSO_B, s)}).status_code == 200
    t = tenant(s)
    assert hrjobs.hr_jobs_url(t) == HR_URL + "/api/v1/work-jobs/ingest" and main.hr_ingest_url(t) == HR_URL + "/api/v1/ext/operations"
    assert hrsync.paired(t) and hrsync.downlink_url(t) == HR_URL + hrsync.DOWNLINK_PATH
    seen = {}

    class Down:
        status_code, text = 503, "maintenance"

        def json(self):
            raise ValueError

    def fake_get(url, headers, timeout):
        seen.update(url=url, key=headers.get("X-API-Key"))
        return Down()

    monkeypatch.setattr(hrsync.httpx, "get", fake_get)
    with main.SessionLocal() as db:
        hrsync.pull_snapshot(db, db.get(main.Tenant, t.id), force=True)
        db.commit()
    assert seen == {"url": HR_URL + hrsync.DOWNLINK_PATH, "key": PUSH_B}
    # the outbox posts with the new push key to the HR address
    _events(t.id, ["1043"])
    captured = _flush_with(monkeypatch, lambda record: {"created": 1, "duplicates": 0, "errors": []}, tenant_id=t.id)
    assert captured and all(c["key"] == PUSH_B and c["url"] == HR_URL + "/api/v1/ext/operations" for c in captured)


def test_status_has_no_secrets_and_counts_accounts():
    s = slug("status")
    put(s)
    t = tenant(s)
    add_user(t.id, "boss")
    add_user(t.id, "w1", role="worker", employee_no="1043")
    add_user(t.id, "w2", role="worker", employee_no="1050", active=False)
    with main.SessionLocal() as db:
        hrsync.sync_state(db, t.id).last_success_at = main.utcnow()
        db.commit()
    r = client.get(f"/api/v1/platform/tenants/{s}", headers=auth())
    assert r.status_code == 200
    st = r.json()
    assert set(st) == {"slug", "name", "warehouse_code", "wms_mode", "active", "managed_by", "hr_linked", "users", "last_push_at",
                       "last_downlink_at"}
    assert (st["slug"], st["warehouse_code"], st["wms_mode"], st["active"], st["managed_by"], st["hr_linked"]) == (s, "DTM9", "hub", True, "hr", True)
    assert st["users"] == {"admin": 1, "worker": 1, "client": 0} and st["last_downlink_at"] and st["last_push_at"] is None
    for secret in (SSO_A, PUSH_A, KEY):
        assert secret not in r.text
    assert client.get(f"/api/v1/platform/tenants/{slug('nope')}", headers=auth()).status_code == 404


# ── 停用 and back ────────────────────────────────────────────────────────────

def test_deactivate_stops_logins_sessions_sso_and_loops_and_keeps_data(monkeypatch):
    s = slug("stop")
    put(s)
    t = tenant(s)
    add_user(t.id, "boss")
    session = token_for(s, "boss")
    assert client.get("/api/v1/me", headers=session).status_code == 200
    sso_session = client.get("/sso", params={"t": hr_token(SSO_A, s)})
    assert sso_session.status_code == 200
    r = client.post(f"/api/v1/platform/tenants/{s}/deactivate", headers=auth(), json={})
    assert r.status_code == 200 and r.json()["active"] is False and tenant(s).active is False
    assert client.post(f"/api/v1/platform/tenants/{s}/deactivate", headers=auth()).json()["active"] is False  # idempotent
    # logins and HR sign-on are refused in Chinese, an open session ends at its next request
    r = login(s, "boss")
    assert r.status_code == 403 and "这个仓的 WMS 已停用" in r.json()["detail"]
    assert login(s, "nobody").status_code == 401  # a wrong password learns nothing about the warehouse
    r = client.get("/api/v1/me", headers=session)
    assert r.status_code == 401 and "已停用" in r.json()["detail"]
    r = client.get("/sso", params={"t": hr_token(SSO_A, s)})
    assert r.status_code == 403 and "这个仓的 WMS 已停用" in r.json()["detail"]
    assert client.post("/api/v2/sso/revoke", json={"token": hr_token(SSO_A, s, action="revoke")}).json() == {"revoked": 1}
    assert client.get("/api/v1/instance", params={"slug": s}).json()["hr_login_url"] == ""
    # the background loops skip it
    seen = []
    monkeypatch.setattr(hrjobs, "push_jobs", lambda db, tenant: seen.append(("jobs", tenant.id)))
    monkeypatch.setattr(hrkpis, "push_kpis", lambda db, tenant: seen.append(("kpis", tenant.id)))
    monkeypatch.setattr(hrsync, "sync_round", lambda db, tenant: seen.append(("sync_round", tenant.id)))
    from ext import openapi, platforms
    monkeypatch.setattr(openapi, "deliver_webhooks", lambda db, tenant_id: seen.append(("webhooks", tenant_id)))
    monkeypatch.setattr(platforms, "sync_due", lambda db, tenant_id: seen.append(("shops", tenant_id)))
    monitor.run_integrations_once()
    assert seen and all(tid != t.id for _, tid in seen)
    _loop_once(monkeypatch, seen)
    assert ("monitor", t.id) not in seen and any(k == "monitor" for k, _ in seen)
    # the outbox leaves its events pending (kept), not blocked or sent
    with main.SessionLocal() as db:
        op = main.Operation(tenant_id=t.id, external_ref=f"stop-{RUN}", actor_id=_actor(db, t.id), employee_no="1043", action="pick", quantity=2)
        db.add(op)
        db.flush()
        db.add(main.Outbox(tenant_id=t.id, operation_id=op.id))
        db.commit()
        op_id = op.id
    captured = _flush_with(monkeypatch, lambda record: {"created": 1, "errors": []}, tenant_id=t.id)
    assert captured == []
    with main.SessionLocal() as db:
        assert db.scalar(select(main.Outbox.state).where(main.Outbox.operation_id == op_id)) == "pending"
        assert db.scalar(select(main.User.id).where(main.User.tenant_id == t.id, main.User.username == "boss"))  # data kept
    assert len(locations(t.id)) == 7
    # PUT active true starts it again
    assert put(s, active=True)["active"] is True
    assert login(s, "boss").status_code == 200
    captured = _flush_with(monkeypatch, lambda record: {"created": 1, "errors": []}, tenant_id=t.id)
    assert [c["record"]["external_ref"] for c in captured] == [f"wms:DTM9:{op_id}"]
    # and PUT active false stops it the same way
    assert put(s, active=False)["active"] is False and login(s, "boss").status_code == 403
    put(s, active=True)


def _loop_once(monkeypatch, seen):
    """One round of monitor_loop (it sleeps at the end of each round: stop there)."""
    class Stop(Exception):
        pass

    async def stop(_):
        raise Stop

    from ext import billing
    monkeypatch.setattr(monitor, "run_monitors", lambda db, tenant_id: seen.append(("monitor", tenant_id)))
    monkeypatch.setattr(billing, "accrue_storage", lambda db, tenant_id, day: None)
    monkeypatch.setattr(monitor.asyncio, "sleep", stop)
    with pytest.raises(Stop):
        asyncio.run(monitor.monitor_loop())


# ── outbox: HR refusing records inside a 200 ─────────────────────────────────

def _flush_with(monkeypatch, answer, *, tenant_id, status_code=200):
    """Run one outbox round against a fake HR for one warehouse (other modules share the database: their due events are
    parked first). answer(record) → JSON body, or None for a plain-text answer."""
    captured = []

    class Resp:
        def __init__(self, data):
            self.status_code, self._data = status_code, data
            self.text = json.dumps(data) if data is not None else "accepted"

        def json(self):
            if self._data is None:
                raise ValueError("no json")
            return self._data

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def post(self, url, json, headers):
            record = json["records"][0]
            captured.append({"url": url, "key": headers.get("X-API-Key"), "record": record})
            return Resp(answer(record))

    monkeypatch.setattr(main.httpx, "AsyncClient", lambda **kwargs: FakeClient())
    with main.SessionLocal() as db:
        for item in db.scalars(select(main.Outbox).where(main.Outbox.state == "pending", main.Outbox.tenant_id != tenant_id)).all():
            item.state = "blocked"
        db.commit()
    asyncio.run(main.flush_outbox_once())
    return captured


def _actor(db, tenant_id: str) -> str:
    """A real account to book operations on (PostgreSQL checks the actor's foreign key)."""
    row = db.scalar(select(main.User).where(main.User.tenant_id == tenant_id, main.User.username == "scanner"))
    if row is None:
        row = main.User(tenant_id=tenant_id, username="scanner", display_name="scanner", password_hash="x", role="worker", employee_no="9999")
        db.add(row)
        db.flush()
    return row.id


def _events(tenant_id: str, emp_nos: list[str]) -> list[str]:
    with main.SessionLocal() as db:
        ids, actor = [], _actor(db, tenant_id)
        for i, emp in enumerate(emp_nos):
            op = main.Operation(tenant_id=tenant_id, external_ref=f"rej-{RUN}-{uuid.uuid4().hex[:6]}-{i}", actor_id=actor, employee_no=emp,
                                action="pick", quantity=1)
            db.add(op)
            db.flush()
            db.add(main.Outbox(tenant_id=tenant_id, operation_id=op.id))
            ids.append(op.id)
        db.commit()
        return ids


def _outbox(op_id: str):
    with main.SessionLocal() as db:
        return db.scalar(select(main.Outbox).where(main.Outbox.operation_id == op_id))


def test_records_hr_refuses_inside_a_200_are_blocked_with_the_reason_not_lost(monkeypatch):
    s = slug("reject")
    put(s, warehouse_code="DTM9")
    t = tenant(s)
    add_user(t.id, "boss")
    placed, gone, home, twice, other = _events(t.id, ["1043", "1050", "1001", "1002", "1003"])
    refused = {f"wms:DTM9:{placed}": "员工不在当前账户的数据范围内", f"wms:DTM9:{gone}": "员工不在当前账户的数据范围内"}

    def hr(record):
        ref = record["external_ref"]
        if ref in refused:  # HR's ingest_records: 200, created 0, the row in errors (row = position in the request)
            return {"total": 1, "created": 0, "duplicates": 0, "unmatched": 0, "errors": [{"row": 1, "error": refused[ref]}]}
        if ref == f"wms:DTM9:{twice}":
            return {"total": 1, "created": 0, "duplicates": 1, "errors": []}
        if ref == f"wms:DTM9:{other}":  # an error about somebody else's record is not ours
            return {"total": 1, "created": 1, "errors": [{"external_ref": "wms:DTM9:not-this-one", "error": "x"}]}
        return None if record["emp_no"] == "1001" else {"total": 1, "created": 1, "duplicates": 0, "errors": []}

    captured = _flush_with(monkeypatch, hr, tenant_id=t.id)
    assert len(captured) == 5
    for op_id in (placed, gone):
        row = _outbox(op_id)
        assert row.state == "blocked" and row.sent_at is None and row.last_error == "HR 拒收：员工不在当前账户的数据范围内"
    for op_id in (home, twice, other):
        assert _outbox(op_id).state == "sent"
    with main.SessionLocal() as db:
        exc = db.scalars(select(WmsException).where(WmsException.tenant_id == t.id, WmsException.category == "hr_ingest_rejected")).all()
    assert len(exc) == 1, [e.message for e in exc]  # one per round, not one per record
    msg = exc[0].message
    assert msg.startswith("HR 没有收下 2 条作业记录：员工不在当前账户的数据范围内（2 条：")
    assert "工号 1043" in msg and "工号 1050" in msg and exc[0].status == "open"
    assert monitor.CATEGORY_LABELS["hr_ingest_rejected"] == "HR 拒收作业记录"
    # the settings page counts them; they are not resent by themselves, nor by an HR sync
    admin = token_for(s, "boss")
    st = client.get("/api/v1/settings/hr-link", headers=admin).json()
    assert st["outbox"]["rejected"] == 2 and st["outbox"]["blocked"] == 2
    assert _flush_with(monkeypatch, hr, tenant_id=t.id) == []
    put(s, warehouse_code="DTM9")
    assert _outbox(placed).state == "blocked" and _outbox(gone).state == "blocked"
    # a person fixes the placement in HR and presses 重试: accepted now → sent
    refused.pop(f"wms:DTM9:{placed}")
    for op_id in (placed, gone):
        assert client.post(f"/api/v1/erp-sync/{_outbox(op_id).id}/retry", headers=admin).status_code == 200
    _flush_with(monkeypatch, hr, tenant_id=t.id)
    assert _outbox(placed).state == "sent" and _outbox(gone).state == "blocked"
    with main.SessionLocal() as db:
        assert len(db.scalars(select(WmsException).where(WmsException.tenant_id == t.id, WmsException.category == "hr_ingest_rejected")).all()) == 2
    # refused again after the exception was resolved: the same exception opens again
    with main.SessionLocal() as db:
        for e in db.scalars(select(WmsException).where(WmsException.tenant_id == t.id, WmsException.category == "hr_ingest_rejected")).all():
            e.status = "resolved"
        db.commit()
    client.post(f"/api/v1/erp-sync/{_outbox(gone).id}/retry", headers=admin)
    _flush_with(monkeypatch, hr, tenant_id=t.id)
    with main.SessionLocal() as db:
        rows = db.scalars(select(WmsException).where(WmsException.tenant_id == t.id, WmsException.category == "hr_ingest_rejected")).all()
    assert len(rows) == 2 and sum(1 for e in rows if e.status == "open") == 1


def test_link_problems_are_requeued_by_a_sync_hr_refusals_are_not(monkeypatch):
    s = slug("requeue")
    put(s)
    t = tenant(s)
    link, refused = _events(t.id, ["1043", "1050"])
    with main.SessionLocal() as db:
        for op_id, error in ((link, "ERP rejected event (401): Invalid or disabled API key"), (refused, "HR 拒收：缺少日期")):
            row = db.scalar(select(main.Outbox).where(main.Outbox.operation_id == op_id))
            row.state, row.last_error = "blocked", error
        db.commit()
    put(s, ingest_key=PUSH_B)
    assert _outbox(link).state == "pending" and _outbox(refused).state == "blocked"


def test_hr_rejected_rows_reads_the_hr_answer():
    one = [{"external_ref": "wms:W:1"}]
    two = [{"external_ref": "wms:W:1"}, {"external_ref": "wms:W:2"}]
    assert main.hr_rejected_rows({"created": 1, "errors": []}, one) == {}
    assert main.hr_rejected_rows(None, one) == {} and main.hr_rejected_rows("text", one) == {} and main.hr_rejected_rows({"errors": "x"}, one) == {}
    assert main.hr_rejected_rows({"errors": [{"row": 1, "error": "缺少日期"}]}, one) == {0: "缺少日期"}
    assert main.hr_rejected_rows({"errors": [{"row": "2", "error": "a\n b"}]}, two) == {1: "a b"}
    assert main.hr_rejected_rows({"errors": [{"row": 9, "error": "x"}]}, two) == {}
    assert main.hr_rejected_rows({"errors": [{"row": True, "error": "x"}]}, two) == {}
    assert main.hr_rejected_rows({"errors": [{"external_ref": "wms:W:2", "error": "y"}]}, two) == {1: "y"}
    assert main.hr_rejected_rows({"errors": [{"external_ref": "other", "error": "y"}]}, one) == {}
    assert main.hr_rejected_rows({"errors": ["kaputt"]}, one) == {0: "kaputt"}
    assert main.hr_rejected_rows({"errors": [{}]}, one) == {0: "HR 没有说明原因"}
    assert main.hr_rejected_rows({"errors": [{"error": "z"}]}, two) == {}  # cannot tell which: not guessed for a batch


# ── 智能体模型 keys per warehouse ─────────────────────────────────────────────

def _ai_rows(**where):
    with main.SessionLocal() as db:
        stmt = select(WmsAiProviderConfig)
        for k, v in where.items():
            stmt = stmt.where(getattr(WmsAiProviderConfig, k) == v)
        return db.scalars(stmt).all()


def test_ai_keys_are_per_warehouse_and_the_default_is_not_any_warehouse_admins(monkeypatch):
    for k in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ASSISTANT_PROVIDER", "OPENAI_API_KEY", "DEEPSEEK_API_KEY",
              "DASHSCOPE_API_KEY", "ARK_API_KEY", "HUNYUAN_API_KEY", "NVIDIA_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    a, b = slug("ai-a"), slug("ai-b")
    put(a, warehouse_code="AIA")
    put(b, warehouse_code="AIB")
    ta, tb = tenant(a), tenant(b)
    add_user(ta.id, "boss")
    add_user(tb.id, "boss")
    add_user(tb.id, "picker", role="worker", employee_no="2001")
    ha, hb, hw = token_for(a, "boss"), token_for(b, "boss"), token_for(b, "picker")
    with main.SessionLocal() as db:  # a row from before keys were per warehouse = the deployment default
        db.execute(delete(WmsAiProviderConfig))
        db.add(WmsAiProviderConfig(provider="openai", key_enc=main.encrypt_key("sk-company-key-0001"), key_hint="0001", active=True, enabled=True))
        db.commit()
    R.invalidate()
    try:
        # several warehouses, no owner named: both see the default read-only and use it
        for h in (ha, hb):
            ov = client.get("/api/v2/ai/admin", headers=h).json()
            assert ov["scope"]["kind"] == "inherited" and ov["scope"]["default_editable"] is False
            openai = next(p for p in ov["providers"] if p["key"] == "openai")
            assert openai["configured"] and openai["key_hint"] == "0001" and openai["active"]
            assert ov["resolved"]["provider"] == "openai" and ov["resolved"]["source"] == "db"
            assert "sk-company-key" not in json.dumps(ov)
        # warehouse A's admin points "their" model somewhere else: only A changes, the default and B do not
        r = client.put("/api/v2/ai/admin/custom", headers=ha, json={"api_key": "sk-a-own-key-0002", "base_url": "https://llm.a.example/v1",
                                                                     "model": "m-a", "active": True})
        assert r.status_code == 200, r.text
        assert r.json()["scope"]["kind"] == "own" and r.json()["resolved"]["provider"] == "custom"
        (default,) = _ai_rows(tenant_id="")
        assert (default.provider, default.active, main.decrypt_key(default.key_enc)) == ("openai", True, "sk-company-key-0001")
        (own,) = _ai_rows(tenant_id=ta.id)
        assert own.provider == "custom" and own.active and own.base_url == "https://llm.a.example/v1"
        assert client.get("/api/v2/ai/admin", headers=hb).json()["resolved"]["provider"] == "openai"
        meta_b = client.get("/api/v2/assistant/meta", headers=hw).json()
        assert (meta_b["provider"], meta_b["source"]) == ("openai", "db")
        assert client.get("/api/v2/assistant/meta", headers=ha).json()["provider"] == "custom"
        # A's view no longer shows the default; clearing a key there never reaches the default
        ov_a = client.get("/api/v2/ai/admin", headers=ha).json()
        assert not next(p for p in ov_a["providers"] if p["key"] == "openai")["configured"]
        assert client.delete("/api/v2/ai/admin/openai", headers=ha).json()["ok"]
        assert client.delete("/api/v2/ai/admin/openai", headers=hb).json()["ok"]  # B (inherited): nothing of its own to clear
        assert main.decrypt_key(_ai_rows(tenant_id="")[0].key_enc) == "sk-company-key-0001"
        # testing the inherited default records nothing and does not start own rows for B
        from unittest import mock
        with mock.patch("ext.ai_provider.complete", return_value=("你好", "gpt-4o-mini")) as complete:
            r = client.post("/api/v2/ai/admin/openai/test", headers=hb)
        assert r.status_code == 200 and r.json()["ok"] and r.json()["recorded"] is False
        assert complete.call_args.kwargs["provider"] == "openai"
        assert _ai_rows(tenant_id=tb.id) == [] and _ai_rows(tenant_id="")[0].last_test_at is None
        # outside a request: the default; a warehouse's own scope on request
        R.invalidate()
        assert P.provider()[0] == "openai"
        with R.tenant_scope(ta.id):
            assert P.provider()[0] == "custom"
        with R.tenant_scope(tb.id):
            assert P.provider()[0] == "openai"
        # a forged session token does not switch the scope
        forged = pyjwt.encode({"sub": "x", "tenant": ta.id, "role": "admin", "exp": datetime.utcnow() + timedelta(hours=1)}, "w" * 40,
                              algorithm="HS256")
        assert R._session_tenant([(b"authorization", f"Bearer {forged}".encode())]) is None
        assert R._session_tenant([(b"authorization", f"Bearer {KEY}".encode())]) is None
        # IT names the owner of the default: that admin (and only that one) edits it
        monkeypatch.setenv("WMS_AI_DEFAULT_TENANT", b)
        R.invalidate()
        ov = client.get("/api/v2/ai/admin", headers=hb).json()
        assert ov["scope"]["kind"] == "default" and ov["scope"]["default_editable"]
        assert client.put("/api/v2/ai/admin/openai", headers=hb, json={"model": "gpt-4o"}).status_code == 200
        assert _ai_rows(tenant_id="")[0].model == "gpt-4o" and _ai_rows(tenant_id=tb.id) == []
        assert client.get("/api/v2/ai/admin", headers=ha).json()["scope"]["kind"] == "own"
        assert client.put("/api/v2/ai/admin/openai", headers=ha, json={"model": "x"}).status_code == 200
        assert _ai_rows(tenant_id="")[0].model == "gpt-4o"  # A's change went to A's own rows
    finally:
        with main.SessionLocal() as db:
            db.execute(delete(WmsAiProviderConfig))
            db.commit()
        R.invalidate()


def test_ai_default_owner_rules(monkeypatch):
    one, two = slug("owner1"), slug("owner2")
    put(one, warehouse_code="OW1")
    put(two, warehouse_code="OW2")
    with main.SessionLocal() as db:
        many = R.default_owner(db)
        monkeypatch.setattr(main, "WMS_INSTANCE_SLUG", one)  # pinned one-warehouse deployment: that warehouse
        assert R.default_owner(db) == tenant(one).id
        monkeypatch.setenv("WMS_AI_DEFAULT_TENANT", two)  # named explicitly: wins
        assert R.default_owner(db) == tenant(two).id
        monkeypatch.setenv("WMS_AI_DEFAULT_TENANT", "no-such-wh")
        assert R.default_owner(db) == ""
    assert many == ""  # several warehouses, nothing named: nobody edits the default through the API
    rows = [{"tenant_id": "", "provider": "openai"}, {"tenant_id": "t1", "provider": "custom"}]
    assert R.rows_for(rows, "", None) == rows[:1] and R.rows_for(rows, "", "t1") == rows[1:]
    assert R.rows_for(rows, "", "t2") == rows[:1] and R.rows_for(rows, "t1", "t1") == rows[:1]


# ── start-up migration (SQLite here; PostgreSQL when WMS_TEST_POSTGRES_URL is set) ──

OLD_AI_TABLE = """CREATE TABLE wms_ai_provider_configs (id INTEGER NOT NULL, provider VARCHAR(20) NOT NULL, model VARCHAR(80),
 base_url VARCHAR(300), key_enc TEXT, key_hint VARCHAR(8), active BOOLEAN NOT NULL, enabled BOOLEAN NOT NULL, updated_by VARCHAR(100),
 updated_at {ts}, last_test_at {ts}, last_test_ok BOOLEAN, last_test_note VARCHAR(300), PRIMARY KEY (id), UNIQUE (provider))"""
OLD_TENANTS = """CREATE TABLE wms_tenants (id VARCHAR(36) NOT NULL, slug VARCHAR(80), name VARCHAR(160), erp_warehouse_code VARCHAR(80),
 erp_client_code VARCHAR(100), erp_key_ciphertext TEXT, hr_url VARCHAR(300), hr_sso_secret_ciphertext TEXT, hr_linked_at {ts},
 created_at {ts}, PRIMARY KEY (id))"""


def _migrate_old_schema(monkeypatch, engine, ts: str):
    with engine.begin() as conn:
        conn.execute(text(OLD_TENANTS.format(ts=ts)))
        conn.execute(text(OLD_AI_TABLE.format(ts=ts)))
        conn.execute(text("INSERT INTO wms_tenants (id, slug, name) VALUES ('t-old', 'old-wh', 'Old')"))
        for i, p in enumerate(("openai", "gemini"), 1):
            conn.execute(text(f"INSERT INTO wms_ai_provider_configs (id, provider, key_hint, active, enabled) VALUES ({i}, '{p}', '000{i}', "
                              f"{'TRUE' if i == 1 else 'FALSE'}, TRUE)"))
    monkeypatch.setattr(main, "engine", engine)
    for _ in range(2):  # idempotent
        main.ensure_added_columns()
    insp = inspect(engine)
    cols = {c["name"] for c in insp.get_columns("wms_tenants")}
    assert {"wms_mode", "active", "managed_by"} <= cols
    with engine.connect() as conn:
        assert tuple(conn.execute(text("SELECT wms_mode, active, managed_by FROM wms_tenants")).one()) == ("", True, "")
        rows = conn.execute(text("SELECT id, tenant_id, provider, key_hint, active FROM wms_ai_provider_configs ORDER BY id")).all()
    assert [tuple(r) for r in rows] == [(1, "", "openai", "0001", True), (2, "", "gemini", "0002", False)]
    uniques = [sorted(u["column_names"]) for u in insp.get_unique_constraints("wms_ai_provider_configs")]
    uniques += [sorted(i["column_names"]) for i in insp.get_indexes("wms_ai_provider_configs") if i.get("unique")]
    assert ["provider"] not in uniques and ["provider", "tenant_id"] in uniques
    with engine.begin() as conn:  # a warehouse's own openai row next to the default one
        conn.execute(text("INSERT INTO wms_ai_provider_configs (id, tenant_id, provider, active, enabled, updated_at) "
                          "VALUES (3, 't-old', 'openai', FALSE, TRUE, CURRENT_TIMESTAMP)"))
    with pytest.raises(Exception):
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO wms_ai_provider_configs (id, tenant_id, provider, active, enabled, updated_at) "
                              "VALUES (4, 't-old', 'openai', FALSE, TRUE, CURRENT_TIMESTAMP)"))


def test_startup_migration_sqlite(monkeypatch, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    _migrate_old_schema(monkeypatch, engine, "DATETIME")
    with engine.connect() as conn:
        names = {r[0] for r in conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'table'"))}
    assert "wms_ai_provider_configs_pre_scope" not in names


@pytest.mark.skipif(not os.getenv("WMS_TEST_POSTGRES_URL"), reason="set WMS_TEST_POSTGRES_URL to an empty scratch PostgreSQL database")
def test_startup_migration_postgresql(monkeypatch):
    url = os.environ["WMS_TEST_POSTGRES_URL"].replace("postgresql://", "postgresql+psycopg://", 1)
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS wms_ai_provider_configs"))
        conn.execute(text("DROP TABLE IF EXISTS wms_tenants"))
    try:
        _migrate_old_schema(monkeypatch, engine, "TIMESTAMP WITH TIME ZONE")
    finally:
        with engine.begin() as conn:
            conn.execute(text("DROP TABLE IF EXISTS wms_ai_provider_configs"))
            conn.execute(text("DROP TABLE IF EXISTS wms_tenants"))
        engine.dispose()

