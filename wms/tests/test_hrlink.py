"""对接 HR 系统: the pairing code from HR is pasted once; address, warehouse, push key and SSO secret are
stored per warehouse (encrypted), the key is tried against HR, blocked sync events are re-queued, single
sign-on verifies with the pasted secret, and the outbox posts to the paired HR — env values stay the fallback."""
import asyncio
import base64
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
from sqlalchemy import select  # noqa: E402

import main  # noqa: E402
from ext import sso  # noqa: E402

SLUG = "hrlink-wh"
HR_URL = "https://hr.example.com"
KEY = "ybk_" + "k" * 40
SSO = "p" * 48
client = TestClient(main.app)
H: dict = {}


def api(method, path, who="admin", expect=200, **kw):
    r = client.request(method, path, headers=H[who], **kw)
    assert r.status_code == expect, (method, path, r.status_code, r.text)
    return r.json()


def make_code(**over) -> str:
    payload = {"v": 1, "hr_url": HR_URL, "tenant_slug": SLUG, "warehouse_code": "W1", "instance_name": "Kunde A Essen",
               "ingest_key": KEY, "sso_secret": SSO, "issued_at": "2026-11-01T10:00:00Z"}
    payload.update(over)
    return base64.urlsafe_b64encode(json.dumps(payload, ensure_ascii=False).encode()).decode()


class FakeResponse:
    def __init__(self, status_code=200, body=None, text=""):
        self.status_code, self._body, self.text = status_code, body, text

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


def ping_ok(url, headers, timeout):
    assert url == HR_URL + "/api/v1/ext/ping" and timeout == 10
    return FakeResponse(200, {"source": "WMS · Kunde A Essen", "system": "generic", "scopes": {"ops:write": "推送作业记录", "containers:write": "推送卸柜记录"}}) \
        if headers.get("X-API-Key") == KEY else FakeResponse(401, {"detail": "Invalid or disabled API key"})


def tenant():
    with main.SessionLocal() as db:
        return db.scalar(select(main.Tenant).where(main.Tenant.slug == SLUG))


def hr_token(secret, **kw):
    base = {"iss": "yb-hr", "aud": SLUG, "sub": "501", "jti": uuid.uuid4().hex, "iat": datetime.utcnow(),
            "exp": datetime.utcnow() + timedelta(seconds=60), "name": "Ann Worker", "username": "ann", "role": "worker",
            "employee_no": "E-501", "target": "pda"}
    base.update(kw)
    return pyjwt.encode(base, secret, algorithm="HS256")


def setup_module():
    main.Base.metadata.create_all(main.engine)
    main.ensure_added_columns()
    with main.SessionLocal() as db:
        for slug, name in ((SLUG, "HR-link WH"), (SLUG + "-2", "Other WH")):
            if not db.scalar(select(main.Tenant).where(main.Tenant.slug == slug)):
                t = main.Tenant(slug=slug, name=name)
                db.add(t)
                db.flush()
                db.add(main.User(tenant_id=t.id, username="admin", display_name="admin", password_hash=main.pwd.hash("Password-123456!"), role="admin"))
                db.add(main.User(tenant_id=t.id, username="worker", display_name="worker", password_hash=main.pwd.hash("Password-123456!"), role="worker", employee_no="W-9"))
        db.commit()
    for who, slug in (("admin", SLUG), ("worker", SLUG), ("admin2", SLUG + "-2")):
        r = client.post("/api/v1/auth/login", json={"tenant_slug": slug, "username": who.rstrip("2"), "password": "Password-123456!"})
        H[who] = {"Authorization": "Bearer " + r.json()["access_token"]}


def test_status_before_pairing_and_env_fallback(monkeypatch):
    monkeypatch.setattr(main, "WMS_HR_URL", "")
    monkeypatch.setattr(main, "ERP_INGEST_URL", "")
    monkeypatch.delenv("WMS_SSO_SECRET", raising=False)
    st = api("GET", "/api/v1/settings/hr-link")
    assert st["linked"] is False and st["hr_url"] == "" and st["sso_ready"] is False and st["ingest_url"] == ""
    assert st["env_fallback"] == {"hr_url": False, "sso": False, "ingest": False}
    monkeypatch.setattr(main, "WMS_HR_URL", "https://old-hr.example.com")
    monkeypatch.setattr(main, "ERP_INGEST_URL", "https://old-hr.example.com/api/v1/ops/ingest")
    monkeypatch.setenv("WMS_SSO_SECRET", "e" * 40)
    st = api("GET", "/api/v1/settings/hr-link")
    assert st["linked"] is False and st["hr_url"] == "https://old-hr.example.com" and st["sso_ready"] is True
    assert st["ingest_url"] == "https://old-hr.example.com/api/v1/ops/ingest"
    assert st["env_fallback"] == {"hr_url": True, "sso": True, "ingest": True}
    api("GET", "/api/v1/settings/hr-link", "worker", expect=403)


def test_bad_codes_are_422_with_a_reason():
    for code, hint in ((" this is not base64 at all !!! ???? ", "不完整"), (make_code(v=2), "版本"), (make_code(hr_url="http://hr.example.com"), "https"),
                       (make_code(ingest_key="short"), "推送密钥"), (make_code(sso_secret="short"), "单点登录"),
                       (make_code(tenant_slug="another-wh"), "another-wh"),
                       (make_code(warehouse_code="W" * 81), "过长"), (make_code(hr_url="https://hr.example.com/" + "a" * 300), "过长"),
                       (make_code(hr_url="http://localhost.attacker.example/x"), "https")):
        r = client.put("/api/v1/settings/hr-link", headers=H["admin"], json={"code": code})
        assert r.status_code == 422, (code, r.text)
        assert hint in r.json()["detail"], (hint, r.json()["detail"])
    assert "当前登录的是 " + SLUG in client.put("/api/v1/settings/hr-link", headers=H["admin"], json={"code": make_code(tenant_slug="another-wh")}).json()["detail"]
    assert tenant().hr_url == ""  # nothing stored by a refused code
    assert client.put("/api/v1/settings/hr-link", headers=H["worker"], json={"code": make_code()}).status_code == 403


def test_paste_code_links_the_warehouse(monkeypatch):
    monkeypatch.setattr(main.httpx, "get", ping_ok)
    monkeypatch.setattr(main, "WMS_HR_URL", "")
    monkeypatch.setattr(main, "ERP_INGEST_URL", "")
    monkeypatch.delenv("WMS_SSO_SECRET", raising=False)
    # a blocked sync event from before the pairing gets another chance
    with main.SessionLocal() as db:
        t = db.scalar(select(main.Tenant).where(main.Tenant.slug == SLUG))
        worker = db.scalar(select(main.User).where(main.User.tenant_id == t.id, main.User.role == "worker"))
        op = main.Operation(tenant_id=t.id, external_ref="pre-pairing-1", actor_id=worker.id, employee_no="W-9", action="pick", quantity=3)
        db.add(op)
        db.flush()
        db.add(main.Outbox(tenant_id=t.id, operation_id=op.id, state="blocked", last_error="old"))
        db.commit()
    out = api("PUT", "/api/v1/settings/hr-link", json={"code": "  " + make_code() + "\n"})  # pasted with whitespace
    assert out["connected"] is True and out["hr_url"] == HR_URL and out["warehouse_code"] == "W1" and out["requeued"] == 1
    assert out["ping"] == {"ok": True, "source": "WMS · Kunde A Essen", "scopes": ["containers:write", "ops:write"]}
    assert "ingest_key" not in json.dumps(out) and KEY not in json.dumps(out) and SSO not in json.dumps(out)
    t = tenant()
    assert (t.erp_warehouse_code, t.hr_url, t.erp_client_code) == ("W1", HR_URL, "")
    assert main.decrypt_key(t.erp_key_ciphertext) == KEY and KEY not in t.erp_key_ciphertext
    assert main.decrypt_key(t.hr_sso_secret_ciphertext) == SSO and SSO not in t.hr_sso_secret_ciphertext
    assert t.hr_linked_at is not None
    st = api("GET", "/api/v1/settings/hr-link")
    assert st["linked"] is True and st["hr_url"] == HR_URL and st["warehouse_code"] == "W1" and st["sso_ready"] is True
    assert st["ingest_url"] == HR_URL + "/api/v1/ext/operations" and st["linked_at"] == out["linked_at"]
    assert st["env_fallback"] == {"hr_url": False, "sso": False, "ingest": False}
    assert st["outbox"]["pending"] == 1 and st["outbox"]["blocked"] == 0
    assert KEY not in json.dumps(st) and SSO not in json.dumps(st)


def test_ping_failure_is_reported_not_fatal(monkeypatch):
    def down(url, headers, timeout):
        raise OSError("connection refused")
    monkeypatch.setattr(main.httpx, "get", down)
    out = api("PUT", "/api/v1/settings/hr-link", json={"code": make_code(ingest_key="ybk_" + "n" * 40)})
    assert out["connected"] is True and out["ping"]["ok"] is False and "连不上" in out["ping"]["error"]
    assert main.decrypt_key(tenant().erp_key_ciphertext) == "ybk_" + "n" * 40
    monkeypatch.setattr(main.httpx, "get", ping_ok)
    out = api("PUT", "/api/v1/settings/hr-link", json={"code": make_code(ingest_key="ybk_" + "w" * 40)})
    assert out["ping"]["ok"] is False and "401" in out["ping"]["error"] and "Invalid" in out["ping"]["error"]
    api("PUT", "/api/v1/settings/hr-link", json={"code": make_code()})  # back to the good key


def test_sso_verifies_with_the_pasted_secret(monkeypatch):
    monkeypatch.delenv("WMS_SSO_SECRET", raising=False)  # no deployment-wide secret: the tenant's one must do
    monkeypatch.setattr(main, "WMS_INSTANCE_SLUG", "")
    with main.SessionLocal() as db:
        assert sso._secret(db.scalar(select(main.Tenant).where(main.Tenant.slug == SLUG))) == SSO
    r = client.get("/sso", params={"t": hr_token(SSO)})
    assert r.status_code == 200 and "/pda" in r.text
    session = r.text.split("sessionStorage.setItem('segen_wms_session', \"")[1].split('"')[0]
    me = client.get("/api/v1/me", headers={"Authorization": "Bearer " + session}).json()
    assert (me["role"], me["employee_no"], me["display_name"]) == ("worker", "E-501", "Ann Worker")
    assert client.get("/sso", params={"t": hr_token("x" * 40)}).status_code == 401  # another secret: refused
    # a warehouse that was never paired still falls back to the env secret, and says so when there is none
    assert client.get("/sso", params={"t": hr_token(SSO, aud=SLUG + "-2")}).status_code == 503
    monkeypatch.setenv("WMS_SSO_SECRET", "e" * 40)
    assert client.get("/sso", params={"t": hr_token("e" * 40, aud=SLUG + "-2")}).status_code == 200
    assert client.get("/sso", params={"t": hr_token("e" * 40)}).status_code == 401  # paired warehouse ignores the env secret
    # revoke from HR is verified the same way
    assert client.post("/api/v2/sso/revoke", json={"token": hr_token(SSO, action="revoke")}).json() == {"revoked": 1}
    assert client.get("/api/v1/me", headers={"Authorization": "Bearer " + session}).status_code == 401


def test_outbox_posts_to_the_paired_hr(monkeypatch):
    captured = {}

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def post(self, url, json, headers):
            captured.update(url=url, payload=json, headers=headers)
            return FakeResponse(202, text="accepted")

    monkeypatch.setattr(main, "ERP_INGEST_URL", "")  # old env empty: the paired address must be enough
    monkeypatch.setattr(main.httpx, "AsyncClient", lambda **kwargs: FakeClient())
    with main.SessionLocal() as db:
        # other test modules share this database and may leave pending events behind; the flush takes
        # the 30 oldest, so park everything that is not ours before asserting on our two events
        for stale in db.scalars(select(main.Outbox).where(main.Outbox.state == "pending")).all():
            stale.state = "blocked"
        db.commit()
        t = db.scalar(select(main.Tenant).where(main.Tenant.slug == SLUG))
        worker = db.scalar(select(main.User).where(main.User.tenant_id == t.id, main.User.role == "worker"))
        op = main.Operation(tenant_id=t.id, external_ref="paired-1", actor_id=worker.id, employee_no="W-9", action="pick", quantity=5)
        db.add(op)
        db.flush()
        db.add(main.Outbox(tenant_id=t.id, operation_id=op.id))
        # the other warehouse has no link and no env: its event is blocked with a pointer to the settings page
        t2 = db.scalar(select(main.Tenant).where(main.Tenant.slug == SLUG + "-2"))
        w2 = db.scalar(select(main.User).where(main.User.tenant_id == t2.id, main.User.role == "worker"))
        op2 = main.Operation(tenant_id=t2.id, external_ref="unpaired-1", actor_id=w2.id, employee_no="W-9", action="pick", quantity=1)
        db.add(op2)
        db.flush()
        db.add(main.Outbox(tenant_id=t2.id, operation_id=op2.id))
        db.commit()
        op_id, op2_id = op.id, op2.id
    asyncio.run(main.flush_outbox_once())
    assert captured["url"] == HR_URL + "/api/v1/ext/operations" and captured["headers"]["X-API-Key"] == KEY
    assert captured["payload"]["records"][0]["warehouse_code"] == "W1" and captured["payload"]["records"][0]["external_ref"] == f"wms:W1:{op_id}"
    with main.SessionLocal() as db:
        sent = db.scalar(select(main.Outbox).where(main.Outbox.operation_id == op_id))
        blocked = db.scalar(select(main.Outbox).where(main.Outbox.operation_id == op2_id))
        assert sent.state == "sent" and blocked.state == "blocked" and "对接 HR 系统" in blocked.last_error
    # the old way still works for the unpaired warehouse: ERP_INGEST_URL + manual key
    monkeypatch.setattr(main, "ERP_INGEST_URL", "https://old-hr.example.com/api/v1/ops/ingest")
    api("PUT", "/api/v1/settings/erp", "admin2", json={"warehouse_code": "W2", "api_key": "manual-key-at-least-20-chars"})
    asyncio.run(main.flush_outbox_once())
    assert captured["url"] == "https://old-hr.example.com/api/v1/ops/ingest" and captured["headers"]["X-API-Key"] == "manual-key-at-least-20-chars"
    st = api("GET", "/api/v1/settings/hr-link")
    assert st["outbox"]["sent_last"] is not None


def test_instance_info_and_disconnect(monkeypatch):
    monkeypatch.setattr(main, "WMS_INSTANCE_SLUG", SLUG)
    monkeypatch.setattr(main, "WMS_HR_URL", "")
    monkeypatch.delenv("WMS_SSO_SECRET", raising=False)
    info = client.get("/api/v1/instance").json()
    assert info["hr_login_url"] == HR_URL + "/login?entry=wms" and info["hr_ticket_url"] == HR_URL + "/tickets?from=wms"
    # shared deployment (no WMS_INSTANCE_SLUG): never another warehouse's HR link — only the one being signed in to (?slug=)
    monkeypatch.setattr(main, "WMS_INSTANCE_SLUG", "")
    assert client.get("/api/v1/instance").json() == {"service": "standalone-wms", "tenant_slug": "", "hr_login_url": "", "hr_ticket_url": ""}
    info = client.get("/api/v1/instance", params={"slug": SLUG}).json()
    assert info["hr_login_url"] == HR_URL + "/login?entry=wms" and info["hr_ticket_url"] == HR_URL + "/tickets?from=wms"
    assert client.get("/api/v1/instance", params={"slug": SLUG + "-2"}).json()["hr_login_url"] == ""   # unpaired one: nothing
    assert client.get("/api/v1/instance", params={"slug": "no-such-wh"}).json()["hr_login_url"] == ""
    monkeypatch.setattr(main, "WMS_HR_URL", "https://group-hr.example.com")   # the deployment's own HR may be offered
    assert client.get("/api/v1/instance").json()["hr_login_url"] == "https://group-hr.example.com/login?entry=wms"
    assert client.get("/api/v1/instance", params={"slug": SLUG}).json()["hr_login_url"] == HR_URL + "/login?entry=wms"
    monkeypatch.setattr(main, "WMS_HR_URL", "")
    monkeypatch.setattr(main, "WMS_INSTANCE_SLUG", SLUG)  # one-warehouse deployment: exactly as before, ?slug ignored
    assert client.get("/api/v1/instance", params={"slug": SLUG + "-2"}).json()["hr_login_url"] == HR_URL + "/login?entry=wms"
    monkeypatch.setattr(main, "WMS_INSTANCE_SLUG", "")
    st = api("DELETE", "/api/v1/settings/hr-link")
    assert st["linked"] is False and st["sso_ready"] is False and st["ingest_url"] == ""
    t = tenant()
    assert (t.hr_url, t.hr_sso_secret_ciphertext, t.hr_linked_at, t.erp_key_ciphertext) == ("", "", None, "")
    assert t.erp_warehouse_code == "W1"  # kept for a later re-link
    info = client.get("/api/v1/instance").json()
    assert info["hr_login_url"] == "" and info["hr_ticket_url"] == ""
    assert client.get("/sso", params={"t": hr_token(SSO)}).status_code == 503  # nothing to verify with any more
    monkeypatch.setattr(main, "WMS_HR_URL", "https://old-hr.example.com")
    monkeypatch.setenv("WMS_SSO_SECRET", "e" * 40)
    monkeypatch.setattr(main, "WMS_INSTANCE_SLUG", SLUG)
    info = client.get("/api/v1/instance").json()
    assert info["hr_login_url"] == "https://old-hr.example.com/login?entry=wms" and info["hr_ticket_url"] == ""
