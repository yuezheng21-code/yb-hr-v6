"""智能体模型密钥 on the warehouse side (/api/v2/ai/admin): keys stored encrypted and never returned (hint only),
one active provider at a time, the admin's row beats the environment, environment fallback without rows, the
connection test recorded on the row, the loader swallowing DB errors, admin only."""
import os
import tempfile
from unittest import mock

if "DATABASE_URL" not in os.environ:
    _db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    _db.close()
    os.environ["DATABASE_URL"] = f"sqlite:///{_db.name}"
os.environ.setdefault("WMS_JWT_SECRET", "test-signing-secret-with-at-least-thirty-two-bytes")
os.environ.setdefault("WMS_ENCRYPTION_KEY", "xwzV7jz3fZ0y4S-PwWz4a5mC_BPM2Ry2fQbqE3mR9o0=")
os.environ["WMS_DISABLE_MONITOR"] = "1"
for _k in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ASSISTANT_PROVIDER", "GEMINI_MODEL",
           "OPENAI_API_KEY", "DEEPSEEK_API_KEY", "DASHSCOPE_API_KEY", "ARK_API_KEY", "HUNYUAN_API_KEY", "NVIDIA_API_KEY"):
    os.environ.pop(_k, None)

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import delete, select  # noqa: E402

import main  # noqa: E402
from ext import ai_admin as R  # noqa: E402
from ext import ai_provider as P  # noqa: E402
from ext import assistant as A  # noqa: E402
from ext.models import WmsAiProviderConfig  # noqa: E402

SLUG = "ai-admin-wh"
BASE = "/api/v2/ai/admin"
client = TestClient(main.app)
H: dict = {}


def _clear_rows() -> None:
    with main.SessionLocal() as db:
        db.execute(delete(WmsAiProviderConfig))
        db.commit()
    R.invalidate()


def setup_module():
    # this module tests the deployment default (one-warehouse behaviour): other modules share the database, so name this
    # warehouse as the default's owner; per-warehouse isolation is tested in test_platform.py
    os.environ["WMS_AI_DEFAULT_TENANT"] = SLUG
    main.Base.metadata.create_all(main.engine)
    with main.SessionLocal() as db:
        if not db.scalar(select(main.Tenant).where(main.Tenant.slug == SLUG)):
            tenant = main.Tenant(slug=SLUG, name="AI admin WH")
            db.add(tenant)
            db.flush()
            db.add(main.User(tenant_id=tenant.id, username="admin", display_name="admin", password_hash=main.pwd.hash("Password-123456!"), role="admin"))
            db.add(main.User(tenant_id=tenant.id, username="worker", display_name="worker", password_hash=main.pwd.hash("Password-123456!"), role="worker", employee_no="W-1"))
            db.commit()
    _clear_rows()
    for name in ("admin", "worker"):
        r = client.post("/api/v1/auth/login", json={"tenant_slug": SLUG, "username": name, "password": "Password-123456!"})
        assert r.status_code == 200, r.text
        H[name] = {"Authorization": "Bearer " + r.json()["access_token"]}


def teardown_module():
    _clear_rows()   # the other test modules share this database and expect environment-only behaviour
    os.environ.pop("WMS_AI_DEFAULT_TENANT", None)
    R.invalidate()


def _row(provider: str):
    with main.SessionLocal() as db:
        return db.scalar(select(WmsAiProviderConfig).where(WmsAiProviderConfig.provider == provider))


def test_admin_only_and_overview_shape():
    assert client.get(BASE).status_code == 401
    assert client.get(BASE, headers=H["worker"]).status_code == 403
    assert client.put(BASE + "/gemini", headers=H["worker"], json={"api_key": "AIzaSy-worker-key-0001"}).status_code == 403
    assert client.post(BASE + "/gemini/test", headers=H["worker"]).status_code == 403
    assert client.delete(BASE + "/gemini", headers=H["worker"]).status_code == 403
    assert _row("gemini") is None
    r = client.get(BASE, headers=H["admin"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert [p["key"] for p in body["providers"]] == list(P.PROVIDERS)
    assert all(not p["configured"] and p["key_hint"] is None and not p["active"] for p in body["providers"])
    assert body["resolved"]["provider"] is None and "API_KEY" in body["resolved"]["reason"]
    assert P.config_loader is R.cached_loader


def test_key_stored_encrypted_hint_only_and_validation():
    r = client.put(BASE + "/gemini", headers=H["admin"], json={"api_key": "AIzaSy-secret-key-1234", "model": "gemini-2.5-flash-lite"})
    assert r.status_code == 200, r.text
    view = r.json()["provider"]
    assert view["configured"] and view["key_hint"] == "1234" and view["model"] == "gemini-2.5-flash-lite" and not view["active"]
    assert "api_key" not in view and "key_enc" not in view and "secret" not in r.text
    row = _row("gemini")
    assert "secret" not in row.key_enc and main.decrypt_key(row.key_enc) == "AIzaSy-secret-key-1234"
    assert row.key_hint == "1234" and row.updated_by == "admin" and not row.active
    assert "secret" not in client.get(BASE, headers=H["admin"]).text
    # an empty key keeps the stored one; a model change alone is fine
    r = client.put(BASE + "/gemini", headers=H["admin"], json={"api_key": "", "model": "gemini-2.5-flash"})
    assert r.status_code == 200
    row = _row("gemini")
    assert main.decrypt_key(row.key_enc) == "AIzaSy-secret-key-1234" and row.model == "gemini-2.5-flash"
    # validation
    assert client.put(BASE + "/nope", headers=H["admin"], json={"api_key": "x" * 20}).status_code == 404
    assert client.put(BASE + "/openai", headers=H["admin"], json={"api_key": "short"}).status_code == 400
    r = client.put(BASE + "/custom", headers=H["admin"], json={"api_key": "sk-custom-key-0001", "base_url": "http://evil.example/v1", "model": "m"})
    assert r.status_code == 400 and "https://" in r.json()["detail"]
    assert client.put(BASE + "/custom", headers=H["admin"], json={"api_key": "sk-custom-key-0001", "model": "llama3"}).status_code == 400
    r = client.put(BASE + "/doubao", headers=H["admin"], json={"api_key": "ark-key-000000001"})
    assert r.status_code == 400 and "模型" in r.json()["detail"]
    r = client.put(BASE + "/custom", headers=H["admin"], json={"api_key": "sk-custom-key-0001", "base_url": "http://localhost:11434/v1/", "model": "llama3"})
    assert r.status_code == 200 and r.json()["provider"]["base_url"] == "http://localhost:11434/v1"
    r = client.put(BASE + "/openai", headers=H["admin"], json={"active": True})     # activating without a key
    assert r.status_code == 400 and "密钥" in r.json()["detail"]


def test_activate_switches_and_db_beats_env():
    with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "env-gemini"}):
        R.invalidate()
        assert P.provider() == ("gemini", "") and P.resolved()["source"] == "db"   # the row saved above has a key
        client.delete(BASE + "/gemini", headers=H["admin"])
        assert P.provider() == ("gemini", "") and P.resolved()["source"] == "env"
        r = client.put(BASE + "/deepseek", headers=H["admin"], json={"api_key": "sk-deepseek-00001", "active": True})
        assert r.status_code == 200, r.text
        assert P.provider() == ("deepseek", "")
        res = P.resolved()
        assert (res["provider"], res["model"], res["source"], res["base_url"]) == ("deepseek", "deepseek-chat", "db", "https://api.deepseek.com/v1")
        assert "api_key" not in res
        r = client.put(BASE + "/openai", headers=H["admin"], json={"api_key": "sk-openai-000001", "model": "gpt-4o", "active": True})
        assert r.status_code == 200, r.text
        assert {x.provider: x.active for x in [_row("deepseek"), _row("openai")]} == {"deepseek": False, "openai": True}
        assert P.provider()[0] == "openai" and P.model_name() == "gpt-4o"
        ov = client.get(BASE, headers=H["admin"]).json()
        assert [p["key"] for p in ov["providers"] if p["active"]] == ["openai"]
        assert ov["resolved"]["label"] == "OpenAI ChatGPT" and ov["resolved"]["source"] == "db"
        assert next(p for p in ov["providers"] if p["key"] == "gemini")["env_key"]
        # the assistant maps anything but gemini / anthropic to 'ai' and reports the provider
        assert A.mode() == ("ai", "")
        m = client.get("/api/v2/assistant/meta", headers=H["worker"]).json()
        assert (m["mode"], m["provider"], m["provider_label"], m["model"], m["source"]) == ("ai", "openai", "OpenAI ChatGPT", "gpt-4o", "db")
        # a key saved but not active does not change the choice; clearing the active one falls back to env
        assert client.put(BASE + "/openai", headers=H["admin"], json={"active": False}).status_code == 200
        assert P.provider()[0] == "gemini" and P.resolved()["source"] == "env"
    # without environment keys and no active row → rules
    assert P.provider()[0] is None and A.mode()[0] == "rules"
    assert client.get("/api/v2/assistant/meta", headers=H["worker"]).json()["mode"] == "rules"


def test_delete_clears_key_and_active():
    assert client.put(BASE + "/deepseek", headers=H["admin"], json={"active": True}).status_code == 200
    assert P.provider()[0] == "deepseek"
    r = client.delete(BASE + "/deepseek", headers=H["admin"])
    assert r.status_code == 200 and r.json()["ok"] and not r.json()["provider"]["configured"]
    row = _row("deepseek")
    assert row.key_enc is None and row.key_hint is None and not row.active
    assert P.provider()[0] is None
    assert client.delete(BASE + "/nope", headers=H["admin"]).status_code == 404
    assert client.delete(BASE + "/hunyuan", headers=H["admin"]).json()["ok"]     # never configured → fine


def test_connection_test_records_result():
    r = client.post(BASE + "/nvidia/test", headers=H["admin"])
    assert r.status_code == 400 and "密钥" in r.json()["detail"]
    with mock.patch("ext.ai_provider.complete", return_value=("你好", "gpt-4o-mini")) as complete:
        r = client.post(BASE + "/openai/test", headers=H["admin"])
    assert r.status_code == 200, r.text
    assert r.json()["ok"] and (r.json()["model"], r.json()["answer"]) == ("gpt-4o-mini", "你好")
    assert complete.call_args.kwargs["provider"] == "openai"
    row = _row("openai")
    assert row.last_test_ok and "gpt-4o-mini" in row.last_test_note and row.last_test_at is not None
    with mock.patch("ext.ai_provider.complete", side_effect=P.ProviderError("OpenAI ChatGPT：密钥无效或没有权限")):
        r = client.post(BASE + "/openai/test", headers=H["admin"])
    assert r.status_code == 200 and not r.json()["ok"] and "密钥无效" in r.json()["error"]
    row = _row("openai")
    assert row.last_test_ok is False and "密钥无效" in row.last_test_note
    view = next(p for p in client.get(BASE, headers=H["admin"]).json()["providers"] if p["key"] == "openai")
    assert view["last_test_ok"] is False and "密钥无效" in view["last_test_note"]
    # an unexpected exception is reported too, never a 500
    with mock.patch("ext.ai_provider.complete", side_effect=RuntimeError("boom")):
        r = client.post(BASE + "/openai/test", headers=H["admin"])
    assert r.status_code == 200 and "RuntimeError" in r.json()["error"]
    # a key only in the environment can be tested; the row is created to hold the result
    with mock.patch.dict(os.environ, {"NVIDIA_API_KEY": "nvapi-env"}), \
            mock.patch("ext.ai_provider.complete", return_value=("hi", "meta/llama-3.3-70b-instruct")):
        assert client.post(BASE + "/nvidia/test", headers=H["admin"]).json()["ok"]
    assert _row("nvidia").last_test_ok and not _row("nvidia").key_enc


def test_loader_swallows_db_errors_and_caches():
    with mock.patch.object(main, "SessionLocal", side_effect=RuntimeError("no db")):
        R.invalidate()
        assert R.cached_loader() == []
        assert P.provider()[0] is None
    R.invalidate()
    rows = R.cached_loader()
    assert {r["provider"] for r in rows} >= {"openai", "deepseek"} and all("api_key" in r for r in rows)
    # a row written behind the cache's back is only seen after invalidate()
    with main.SessionLocal() as db:
        db.add(WmsAiProviderConfig(provider="dashscope", key_enc=main.encrypt_key("sk-dash-direct-0001"), key_hint="0001", active=True, enabled=True))
        db.commit()
    assert P.provider()[0] is None
    R.invalidate()
    assert P.provider() == ("dashscope", "") and P.resolved()["source"] == "db"
    # a damaged ciphertext behaves like "no key"
    with main.SessionLocal() as db:
        row = db.scalar(select(WmsAiProviderConfig).where(WmsAiProviderConfig.provider == "dashscope"))
        row.key_enc = "not-a-token"
        db.commit()
    R.invalidate()
    assert P.provider()[0] is None and "API_KEY" in P.provider()[1]
    assert client.get(BASE, headers=H["admin"]).json()["resolved"]["provider"] is None
