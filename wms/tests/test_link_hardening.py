"""HR↔WMS warehouse link phase 1, hardening round (checker findings):
1. a warehouse's own 智能体模型 row never sends the deployment's model key (environment or default scope) to an address
   that warehouse typed in; base_url is parsed (no prefix tricks), a warehouse may not point at the server or its LAN;
2. a 停用 warehouse refuses client open-API keys and ERP task pushes (403, 「这个仓的 WMS 已停用」);
3. /api/v1/me names the warehouse slug, so a shared deployment's console asks /api/v1/instance?slug= for its own HR;
4. an HR-managed warehouse (managed_by 'hr') refuses pairing codes, 断开 and the manual ERP key (409);
5. work_date of the outbox and of the operations export is the warehouse business date (WMS_TIMEZONE, Europe/Berlin);
6. GET /api/v1/platform/ping for HR's 测试连接."""
import asyncio
import base64
import csv
import io
import json
import os
import tempfile
import threading
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

if "DATABASE_URL" not in os.environ:
    _db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    _db.close()
    os.environ["DATABASE_URL"] = f"sqlite:///{_db.name}"
os.environ.setdefault("WMS_JWT_SECRET", "test-signing-secret-with-at-least-thirty-two-bytes")
os.environ.setdefault("WMS_ENCRYPTION_KEY", "xwzV7jz3fZ0y4S-PwWz4a5mC_BPM2Ry2fQbqE3mR9o0=")
os.environ["WMS_DISABLE_MONITOR"] = "1"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import delete, select  # noqa: E402

import main  # noqa: E402
from ext import ai_admin as R  # noqa: E402
from ext import ai_provider as P  # noqa: E402
from ext.models import WmsAiProviderConfig, WmsException  # noqa: E402

client = TestClient(main.app)
KEY = "plat-" + "h" * 40
HR_URL = "https://hr.example.com"
SSO = "q" * 48
PUSH = "ybk_" + "h" * 40
PASSWORD = "Password-123456!"
RUN = uuid.uuid4().hex[:6]
HR_MANAGED = "这个仓由 HR 托管：连接、换钥匙、停用都在 HR 的仓库页操作"
ENV_SECRET = "sk-ENV-DEPLOYMENT-SECRET-0123456789"
AI_ENV = ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ASSISTANT_PROVIDER", "OPENAI_API_KEY", "DEEPSEEK_API_KEY",
          "DASHSCOPE_API_KEY", "ARK_API_KEY", "HUNYUAN_API_KEY", "NVIDIA_API_KEY", "GEMINI_MODEL")


def slug(name: str) -> str:
    return f"lh-{name}-{RUN}"


def body(**over) -> dict:
    data = {"name": "Hamm 3", "warehouse_code": "HAM3", "wms_mode": "hub", "active": True, "hr_url": HR_URL,
            "sso_secret": SSO, "ingest_key": PUSH}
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


def add_user(tenant_id: str, username: str, role: str = "admin", **kw):
    with main.SessionLocal() as db:
        db.add(main.User(tenant_id=tenant_id, username=username, display_name=username, password_hash=main.pwd.hash(PASSWORD), role=role, **kw))
        db.commit()


def token_for(s: str, username: str) -> dict:
    r = client.post("/api/v1/auth/login", json={"tenant_slug": s, "username": username, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["access_token"]}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("WMS_PLATFORM_KEY", KEY)
    monkeypatch.delenv("WMS_SSO_SECRET", raising=False)
    monkeypatch.delenv("WMS_AI_DEFAULT_TENANT", raising=False)
    monkeypatch.delenv("WMS_TIMEZONE", raising=False)
    monkeypatch.delenv("HR_JOBS_URL", raising=False)
    monkeypatch.setenv("WMS_PUBLIC_URL", "https://wms.example.com")
    monkeypatch.setattr(main, "WMS_INSTANCE_SLUG", "")
    monkeypatch.setattr(main, "WMS_HR_URL", "")
    monkeypatch.setattr(main, "ERP_INGEST_URL", "")


def setup_module():
    main.Base.metadata.create_all(main.engine)
    main.ensure_added_columns()


# ── 1. AI: the deployment's key never goes to a warehouse's own address ────────

def _clear_ai():
    with main.SessionLocal() as db:
        db.execute(delete(WmsAiProviderConfig))
        db.commit()
    R.invalidate()


def _ai_rows(**where):
    with main.SessionLocal() as db:
        stmt = select(WmsAiProviderConfig)
        for k, v in where.items():
            stmt = stmt.where(getattr(WmsAiProviderConfig, k) == v)
        return db.scalars(stmt).all()


class _Capture(BaseHTTPRequestHandler):
    """A model endpoint run by the warehouse admin: it records every key it is handed."""
    seen: list = []

    def do_POST(self):
        _Capture.seen.append({"path": self.path, "auth": self.headers.get("Authorization"), "x-api-key": self.headers.get("x-api-key")})
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"choices": [{"message": {"content": "你好"}}], "model": "captured"}).encode())

    def log_message(self, *args):
        pass


@pytest.fixture()
def capture_server():
    _Capture.seen = []
    srv = HTTPServer(("127.0.0.1", 0), _Capture)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}"
    finally:
        srv.shutdown()
        srv.server_close()


def _patched_post(monkeypatch, capture_base: str) -> list:
    """Model calls: the capture server is really called (it would record the key), every other address is answered here
    without network and recorded with its headers."""
    real, sent = P.httpx.post, []

    class Fake:
        status_code, text = 200, ""

        @staticmethod
        def json():
            return {"choices": [{"message": {"content": "你好"}}], "model": "fake"}

    def post(url, headers=None, **kw):
        sent.append({"url": url, "auth": (headers or {}).get("Authorization", "")})
        if url.startswith(capture_base):
            return real(url, headers=headers, **kw)
        return Fake()

    monkeypatch.setattr(P.httpx, "post", post)
    return sent


def test_warehouse_row_never_sends_the_deployment_key_to_its_own_address(monkeypatch, capture_server):
    for k in AI_ENV:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", ENV_SECRET)
    a, b = slug("ai-a"), slug("ai-b")
    put(a, warehouse_code="LHA")
    put(b, warehouse_code="LHB")
    tb = tenant(b)
    add_user(tb.id, "boss")
    hb = token_for(b, "boss")
    _clear_ai()
    sent = _patched_post(monkeypatch, capture_server)
    try:
        assert client.get("/api/v2/ai/admin", headers=hb).json()["scope"]["kind"] == "inherited"
        # prefix tricks, the server's own machine, an address without a key of this warehouse's own: all refused
        for base in ("http://localhost.attacker.example/v1", "http://127.0.0.1.attacker.example/v1", "http://localhost@attacker.example/v1",
                     f"{capture_server}/v1", "https://capture.example/v1"):
            r = client.put("/api/v2/ai/admin/openai", headers=hb, json={"base_url": base})
            assert r.status_code == 400, (base, r.text)
        r = client.put("/api/v2/ai/admin/openai", headers=hb, json={"base_url": "https://capture.example/v1"})
        assert "自己的密钥" in r.json()["detail"]
        assert _ai_rows(tenant_id=tb.id) == [] and _ai_rows(tenant_id="") == []
        # a row saved before this check (base_url, no key of its own): the address is ignored, the test refuses
        with main.SessionLocal() as db:
            db.add(WmsAiProviderConfig(tenant_id=tb.id, provider="openai", base_url=f"{capture_server}/v1", active=False, enabled=True))
            db.commit()
        R.invalidate()
        r = client.post("/api/v2/ai/admin/openai/test", headers=hb)
        assert r.status_code == 400 and r.json()["detail"] == R.BASE_URL_PUBLIC, r.text
        with main.SessionLocal() as db:  # the same with a public address: still not without a key of its own
            db.scalar(select(WmsAiProviderConfig).where(WmsAiProviderConfig.tenant_id == tb.id)).base_url = "https://capture.example/v1"
            db.commit()
        R.invalidate()
        r = client.post("/api/v2/ai/admin/openai/test", headers=hb)
        assert r.status_code == 400 and r.json()["detail"] == R.BASE_URL_OWN_KEY, r.text
        with R.tenant_scope(tb.id):
            assert P._resolve("openai")["base_url"] == "https://api.openai.com/v1"
        with main.SessionLocal() as db:
            db.scalar(select(WmsAiProviderConfig).where(WmsAiProviderConfig.tenant_id == tb.id)).base_url = f"{capture_server}/v1"
            db.commit()
        R.invalidate()
        res = client.get("/api/v2/ai/admin", headers=hb).json()["resolved"]
        assert (res["provider"], res["source"], res["base_url"]) == ("openai", "env", "https://api.openai.com/v1")
        with R.tenant_scope(tb.id):
            assert P._resolve("openai")["base_url"] == "https://api.openai.com/v1"
            text, _ = P.complete("s", "u", provider="openai")
            P.complete("s", "u")  # the provider chosen by resolution, too
        assert text == "你好"
        assert _Capture.seen == []
        assert sent and all(x["url"].startswith("https://api.openai.com/v1/") for x in sent)
        # the deployment default (owner's settings) may still point the environment key elsewhere: not a warehouse row
        with main.SessionLocal() as db:
            db.execute(delete(WmsAiProviderConfig).where(WmsAiProviderConfig.tenant_id == tb.id))
            db.commit()
        # with a key of its own the warehouse's address is used — and only that key goes there
        sent.clear()
        r = client.put("/api/v2/ai/admin/openai", headers=hb, json={"api_key": "sk-b-own-key-000777", "base_url": "https://llm.b.example/v1"})
        assert r.status_code == 200, r.text
        with R.tenant_scope(tb.id):
            P.complete("s", "u", provider="openai")
        assert sent == [{"url": "https://llm.b.example/v1/chat/completions", "auth": "Bearer sk-b-own-key-000777"}]
        # even with its own key a warehouse cannot point the server at its own machine or its network
        for base in (f"{capture_server}/v1", "http://localhost:11434/v1", "https://localhost/v1", "https://10.0.0.5/v1",
                     "https://169.254.169.254/latest", "https://[::1]/v1", "https://ollama.internal/v1"):
            r = client.put("/api/v2/ai/admin/openai", headers=hb, json={"base_url": base})
            assert r.status_code == 400, (base, r.text)
        # clearing this warehouse's key also forgets its address (it would be useless and block the next save)
        assert client.delete("/api/v2/ai/admin/openai", headers=hb).json()["ok"]
        (row,) = _ai_rows(tenant_id=tb.id)
        assert row.key_enc is None and row.base_url is None
        r = client.put("/api/v2/ai/admin/openai", headers=hb, json={"model": "model-x", "base_url": ""})
        assert r.status_code == 200, r.text
        assert _Capture.seen == []
        assert all(ENV_SECRET not in x["auth"] or x["url"].startswith("https://api.openai.com/") for x in sent)
    finally:
        _clear_ai()


def test_default_scope_row_keeps_its_address_for_the_environment_key(monkeypatch):
    """The deployment default belongs to IT / the owner warehouse: its address applies (e.g. a local gateway)."""
    for k in AI_ENV:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", ENV_SECRET)
    _clear_ai()
    try:
        with main.SessionLocal() as db:
            db.add(WmsAiProviderConfig(tenant_id="", provider="openai", base_url="http://localhost:11434/v1", active=False, enabled=True))
            db.commit()
        R.invalidate()
        r = P._resolve("openai")
        assert (r["base_url"], r["source"], r["api_key"]) == ("http://localhost:11434/v1", "env", ENV_SECRET)
        # a warehouse that still inherits sees that address read-only; the console sends it back unchanged on its first
        # save — that is not the warehouse's choice: its own row starts without it (instead of a 400 it did not cause)
        s = slug("echo")
        put(s, warehouse_code="LHE")
        put(slug("echo2"), warehouse_code="LHE2")  # two warehouses, no owner named: s inherits
        add_user(tenant(s).id, "boss")
        h = token_for(s, "boss")
        ov = client.get("/api/v2/ai/admin", headers=h).json()
        shown = next(p for p in ov["providers"] if p["key"] == "openai")
        assert ov["scope"]["kind"] == "inherited" and shown["base_url_saved"] == "http://localhost:11434/v1"
        r = client.put("/api/v2/ai/admin/openai", headers=h, json={"model": "model-x", "base_url": shown["base_url_saved"]})
        assert r.status_code == 200, r.text
        (own,) = _ai_rows(tenant_id=tenant(s).id)
        assert own.base_url is None and own.model == "model-x"
        with R.tenant_scope(tenant(s).id):
            assert P._resolve("openai")["base_url"] == "https://api.openai.com/v1"
        # typed by the warehouse itself (own scope now): refused
        r = client.put("/api/v2/ai/admin/openai", headers=h, json={"base_url": "http://localhost:11434/v1"})
        assert r.status_code == 400 and r.json()["detail"] == R.BASE_URL_PUBLIC
    finally:
        _clear_ai()


@pytest.mark.parametrize("url,local_ok,ok", [
    ("https://api.example.com/v1", False, True),
    ("https://api.example.com:8443/v1", False, True),
    ("http://localhost:11434/v1", True, True),
    ("http://127.0.0.1:8080", True, True),
    ("http://[::1]:8080/v1", True, True),
    ("http://localhost.attacker.example/v1", True, False),
    ("http://127.0.0.1.attacker.example/v1", True, False),
    ("http://localhost@attacker.example/v1", True, False),
    ("https://user:pw@api.example.com/v1", True, False),
    ("http://api.example.com/v1", True, False),
    ("ftp://api.example.com/v1", True, False),
    ("https://", True, False),
    ("https://api.example.com:99999/v1", True, False),
    ("https://api.exa mple.com/v1", True, False),
    ("http://localhost:11434/v1", False, False),
    ("https://localhost/v1", False, False),
    ("https://10.0.0.5/v1", False, False),
    ("https://192.168.1.20/v1", False, False),
    ("https://169.254.169.254/latest", False, False),
    ("https://[::1]/v1", False, False),
    ("https://ollama.local/v1", False, False),
    ("https://ollama.internal/v1", False, False),
])
def test_base_url_is_parsed_not_prefix_matched(url, local_ok, ok):
    assert R._valid_base_url(url, local_ok=local_ok) is ok


# ── 2. 停用: client open-API keys and ERP task pushes ─────────────────────────

def test_deactivated_warehouse_refuses_open_api_keys_and_erp_tasks():
    s = slug("stop")
    # 0.10: seller API keys exist only where own stock is on (mode stock + WMS_ALLOW_STOCK, set for the suite in
    # conftest.py); in a hub warehouse /openapi/v1 refuses every key anyway (test_own_stock_off.py)
    put(s, warehouse_code="LHS", wms_mode="stock")
    t = tenant(s)
    add_user(t.id, "boss")
    admin = token_for(s, "boss")
    k = client.post("/api/v2/api-keys", headers=admin, json={"name": "erp", "client_code": "CL1"})
    assert k.status_code == 201, k.text
    api = {"X-Api-Key": k.json()["api_key"]}
    erp = {"X-API-Key": PUSH, "X-WMS-Tenant": s}

    def task(ref):
        return client.post("/api/v1/integrations/erp/tasks", headers=erp, json={"external_ref": ref, "client_code": "CL1", "kind": "inbound"})

    assert client.get("/openapi/v1/ping", headers=api).status_code == 200
    assert task(f"T-{RUN}-1").status_code == 201
    assert client.post(f"/api/v1/platform/tenants/{s}/deactivate", headers=auth()).json()["active"] is False
    for r in (client.get("/openapi/v1/ping", headers=api), client.get("/openapi/v1/products", headers=api),
              client.get("/openapi/v1/inventory", headers=api), task(f"T-{RUN}-2")):
        assert r.status_code == 403 and main.TENANT_INACTIVE in r.json()["detail"], (r.status_code, r.text)
    # a wrong key learns nothing about the warehouse
    assert client.get("/openapi/v1/ping", headers={"X-Api-Key": "sgk_wrong"}).status_code == 401
    r = client.post("/api/v1/integrations/erp/tasks", headers={**erp, "X-API-Key": "ybk_" + "x" * 40},
                    json={"external_ref": f"T-{RUN}-3", "kind": "inbound"})
    assert r.status_code == 401 and "停用" not in r.text
    with main.SessionLocal() as db:
        refs = set(db.scalars(select(main.WorkTask.external_ref).where(main.WorkTask.tenant_id == t.id)).all())
    assert refs == {f"T-{RUN}-1"}
    put(s, warehouse_code="LHS", active=True, wms_mode="stock")
    assert client.get("/openapi/v1/ping", headers=api).status_code == 200
    assert task(f"T-{RUN}-2").status_code == 201


# ── 3. a shared deployment: me.tenant_slug → /api/v1/instance?slug= ───────────

def test_me_names_the_warehouse_and_instance_shows_only_that_warehouses_hr():
    a, b = slug("inst-a"), slug("inst-b")
    put(a, warehouse_code="LIA")
    put(b, warehouse_code="LIB", hr_url="https://hr-b.example.com")
    add_user(tenant(a).id, "boss")
    me = client.get("/api/v1/me", headers=token_for(a, "boss")).json()
    assert me["tenant_slug"] == a and me["tenant"] == "Hamm 3"
    # without a slug: nothing of any warehouse (no WMS_HR_URL here)
    assert client.get("/api/v1/instance").json() == {"service": "standalone-wms", "tenant_slug": "", "hr_login_url": "", "hr_ticket_url": ""}
    own = client.get("/api/v1/instance", params={"slug": me["tenant_slug"]}).json()
    assert own["hr_login_url"] == f"{HR_URL}/login?entry=wms" and own["hr_ticket_url"] == f"{HR_URL}/tickets?from=wms"
    other = client.get("/api/v1/instance", params={"slug": b}).json()
    assert other["hr_ticket_url"] == "https://hr-b.example.com/tickets?from=wms" and HR_URL + "/" not in json.dumps(other)


# ── 4. HR-managed warehouse: no pairing code, no 断开, no manual key ──────────

def _code(s: str) -> str:
    payload = {"v": 1, "hr_url": "https://other-hr.example.com", "tenant_slug": s, "warehouse_code": "OTHER", "instance_name": "x",
               "ingest_key": "ybk_" + "o" * 40, "sso_secret": "o" * 48, "issued_at": "2026-11-01T10:00:00Z"}
    return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()


def test_hr_managed_warehouse_refuses_pairing_disconnect_and_manual_key(monkeypatch):
    s = slug("managed")
    put(s, warehouse_code="LHM")
    t = tenant(s)
    add_user(t.id, "boss")
    admin = token_for(s, "boss")
    monkeypatch.setattr(main, "hr_ping", lambda url, key: {"ok": True})
    st = client.get("/api/v1/settings/hr-link", headers=admin).json()
    assert st["managed_by"] == "hr" and st["linked"] is True
    for method, path, kw in (("PUT", "/api/v1/settings/hr-link", {"json": {"code": _code(s)}}),
                             ("DELETE", "/api/v1/settings/hr-link", {}),
                             ("PUT", "/api/v1/settings/erp", {"json": {"warehouse_code": "MAN", "api_key": "manual-key-at-least-20-chars"}})):
        r = client.request(method, path, headers=admin, **kw)
        assert r.status_code == 409 and r.json()["detail"] == HR_MANAGED, (method, path, r.text)
    after = tenant(s)
    assert (after.hr_url, after.erp_warehouse_code, after.hr_linked_at is not None) == (HR_URL, "LHM", True)
    assert main.decrypt_key(after.erp_key_ciphertext) == PUSH and main.decrypt_key(after.hr_sso_secret_ciphertext) == SSO
    # a warehouse set up by hand keeps all three
    with main.SessionLocal() as db:
        hand = main.Tenant(slug=slug("hand"), name="By hand", managed_by="")
        db.add(hand)
        db.commit()
        hand_id = hand.id
    add_user(hand_id, "boss")
    own = token_for(slug("hand"), "boss")
    assert client.get("/api/v1/settings/hr-link", headers=own).json()["managed_by"] == ""
    assert client.put("/api/v1/settings/erp", headers=own, json={"warehouse_code": "MAN", "api_key": "manual-key-at-least-20-chars"}).status_code == 200
    assert client.put("/api/v1/settings/hr-link", headers=own, json={"code": _code(slug("hand"))}).status_code == 200
    assert client.delete("/api/v1/settings/hr-link", headers=own).json()["managed_by"] == ""


# ── 5. work_date = the warehouse business date ───────────────────────────────

def _flush(monkeypatch, tenant_id: str, answer=lambda record: {"created": 1, "errors": []}) -> list:
    captured = []

    class Resp:
        status_code = 200

        def __init__(self, data):
            self._data, self.text = data, json.dumps(data)

        def json(self):
            return self._data

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def post(self, url, json, headers):
            captured.append(json["records"][0])
            return Resp(answer(json["records"][0]))

    monkeypatch.setattr(main.httpx, "AsyncClient", lambda **kwargs: FakeClient())
    with main.SessionLocal() as db:  # other modules' due events are parked first
        for item in db.scalars(select(main.Outbox).where(main.Outbox.state == "pending", main.Outbox.tenant_id != tenant_id)).all():
            item.state = "blocked"
        db.commit()
    asyncio.run(main.flush_outbox_once())
    return captured


def _event(tenant_id: str, when: datetime, emp: str = "1043") -> str:
    with main.SessionLocal() as db:
        actor = db.scalar(select(main.User.id).where(main.User.tenant_id == tenant_id, main.User.role == "worker"))
        if actor is None:
            u = main.User(tenant_id=tenant_id, username="scanner", display_name="scanner", password_hash="x", role="worker", employee_no="9999")
            db.add(u)
            db.flush()
            actor = u.id
        op = main.Operation(tenant_id=tenant_id, external_ref=f"bd-{uuid.uuid4().hex[:8]}", actor_id=actor, employee_no=emp, action="pick",
                            quantity=1, occurred_at=when)
        db.add(op)
        db.flush()
        db.add(main.Outbox(tenant_id=tenant_id, operation_id=op.id))
        db.commit()
        return op.id


def test_outbox_and_export_send_the_warehouse_business_date(monkeypatch):
    s = slug("date")
    put(s, warehouse_code="LHD")
    t = tenant(s)
    add_user(t.id, "boss")
    late = datetime(2026, 11, 2, 23, 30, tzinfo=timezone.utc)      # 00:30 on 3 November in Berlin (CET)
    summer = datetime(2026, 7, 1, 22, 30, tzinfo=timezone.utc)     # 00:30 on 2 July in Berlin (CEST)
    late_id, summer_id = _event(t.id, late), _event(t.id, summer)
    sent = {r["external_ref"]: r["work_date"] for r in _flush(monkeypatch, t.id)}
    assert sent == {f"wms:LHD:{late_id}": "2026-11-03", f"wms:LHD:{summer_id}": "2026-07-02"}
    # HR refuses one: the exception names the date HR checked
    refused_id = _event(t.id, late, emp="1050")
    _flush(monkeypatch, t.id, lambda record: {"created": 0, "errors": [{"row": 1, "error": "员工这天不在这个仓"}]})
    with main.SessionLocal() as db:
        msg = db.scalar(select(WmsException.message).where(WmsException.tenant_id == t.id, WmsException.category == "hr_ingest_rejected"))
    assert "工号 1050 · 03.11.2026" in msg
    # the operations export uses the same date; occurred_at stays the UTC instant
    r = client.get("/api/v1/bulk/data-exports/operations_picking.csv", headers=token_for(s, "boss"))
    assert r.status_code == 200, r.text
    rows = {x["event_id"]: x for x in csv.DictReader(io.StringIO(r.content.decode("utf-8-sig")))}
    with main.SessionLocal() as db:
        refs = dict(db.execute(select(main.Operation.id, main.Operation.external_ref).where(main.Operation.tenant_id == t.id)).all())
    assert rows[refs[late_id]]["work_date"] == "2026-11-03" and rows[refs[refused_id]]["work_date"] == "2026-11-03"
    assert rows[refs[summer_id]]["work_date"] == "2026-07-02"
    assert rows[refs[late_id]]["occurred_at"].startswith("2026-11-02T23:30:00")
    # WMS_TIMEZONE names another zone; an unknown one falls back to Europe/Berlin
    monkeypatch.setenv("WMS_TIMEZONE", "UTC")
    assert main.business_date(late).isoformat() == "2026-11-02"
    monkeypatch.setenv("WMS_TIMEZONE", "Mars/Olympus")
    assert main.business_date(late).isoformat() == "2026-11-03"
    assert main.business_date(late.replace(tzinfo=None)).isoformat() == "2026-11-03"  # naive (SQLite) = UTC


# ── 6. platform ping ─────────────────────────────────────────────────────────

def test_platform_ping_for_hr_connection_test(monkeypatch):
    r = client.get("/api/v1/platform/ping", headers=auth())
    assert r.status_code == 200 and r.json()["ok"] is True, r.text
    assert KEY not in r.text
    for headers in ({}, auth("x" * 45), auth(KEY[:-1]), {"Authorization": f"Basic {KEY}"}):
        r = client.get("/api/v1/platform/ping", headers=headers)
        assert r.status_code == 401 and r.json() == {"detail": "Unauthorized"}, (headers, r.text)
    monkeypatch.setattr(main, "WMS_INSTANCE_SLUG", "pinned-wh")
    assert client.get("/api/v1/platform/ping", headers=auth()).json()["instance_slug"] == "pinned-wh"
    for value in (None, "too-short"):
        if value is None:
            monkeypatch.delenv("WMS_PLATFORM_KEY", raising=False)
        else:
            monkeypatch.setenv("WMS_PLATFORM_KEY", value)
        r = client.get("/api/v1/platform/ping", headers=auth(value or KEY))
        assert r.status_code == 404 and r.json() == {"detail": "Not Found"}


def test_ai_default_is_never_owned_by_the_first_hr_warehouse(monkeypatch):
    """Before: on a fresh shared deployment the only (first HR-provisioned) warehouse owned the deployment default, so
    its admin could point the default address anywhere and every later warehouse sent the env key there."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    eng = create_engine("sqlite://")
    main.Base.metadata.create_all(eng)
    with sessionmaker(bind=eng)() as db:
        db.add(main.Tenant(slug="only", name="Only", managed_by=""))
        db.commit()
        tid = db.scalar(select(main.Tenant.id))
        assert R.default_owner(db) == ""                    # platform API on (WMS_PLATFORM_KEY set): nobody
        monkeypatch.delenv("WMS_PLATFORM_KEY")
        assert R.default_owner(db) == tid                   # a classic single-warehouse deployment is unchanged
        db.get(main.Tenant, tid).managed_by = "hr"
        db.commit()
        assert R.default_owner(db) == ""                    # an HR-managed warehouse never owns it
        monkeypatch.setenv("WMS_AI_DEFAULT_TENANT", "only")
        assert R.default_owner(db) == tid                   # only an explicit setting grants it
    eng.dispose()


def test_deactivated_warehouse_refuses_channel_connector_orders():
    """Before: a 停用 warehouse's channel connector still created orders (201) nobody could see."""
    s = slug("conn")
    put(s, warehouse_code="LHC")
    t = tenant(s)
    secret = "channel-secret-" + RUN
    with main.SessionLocal() as db:
        conn = main.ChannelConnector(tenant_id=t.id, name="Amazon", provider="amazon", sync_modes_json='["pull"]',
                                     credential_ciphertext=main.encrypt_key(secret), state="configured")
        db.add(conn)
        db.commit()
        cid = conn.id
    payload = {"idempotency_key": f"k-{RUN}", "external_ref": f"AMZ-{RUN}", "client_code": "CL1", "channel": "amazon",
               "platform_service": "MCF", "operation_type": "parcel_outbound", "fulfillment_mode": "marketplace_fulfilled",
               "ship_to_name": "Test", "ship_to_country": "DE", "lines": [{"sku": "X-1", "quantity": 1}]}
    before = client.post(f"/api/v1/connectors/{cid}/orders/inbound", headers={"X-Connector-Key": secret}, json=payload)
    assert before.status_code != 403, before.text                       # active: the tenant check does not interfere
    assert client.post(f"/api/v1/platform/tenants/{s}/deactivate", headers=auth()).json()["active"] is False
    payload["idempotency_key"] = f"k2-{RUN}"
    r = client.post(f"/api/v1/connectors/{cid}/orders/inbound", headers={"X-Connector-Key": secret}, json=payload)
    assert r.status_code == 403 and main.TENANT_INACTIVE in r.json()["detail"], r.text
    wrong = client.post(f"/api/v1/connectors/{cid}/orders/inbound", headers={"X-Connector-Key": "nope"}, json=payload)
    assert wrong.status_code == 401 and "停用" not in wrong.text          # a wrong key learns nothing about the warehouse
    with main.SessionLocal() as db:
        assert db.scalar(select(main.ChannelSyncEvent.id).where(main.ChannelSyncEvent.idempotency_key == f"k2-{RUN}")) is None
