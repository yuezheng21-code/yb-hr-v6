"""问助手 on the warehouse pages: always answers (rules without a key), fixed skills, sanitized context."""
import os
import tempfile
from types import SimpleNamespace
from unittest import mock

if "DATABASE_URL" not in os.environ:
    _db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    _db.close()
    os.environ["DATABASE_URL"] = f"sqlite:///{_db.name}"
os.environ.setdefault("WMS_JWT_SECRET", "test-signing-secret-with-at-least-thirty-two-bytes")
os.environ.setdefault("WMS_ENCRYPTION_KEY", "xwzV7jz3fZ0y4S-PwWz4a5mC_BPM2Ry2fQbqE3mR9o0=")
os.environ["WMS_DISABLE_MONITOR"] = "1"
os.environ.pop("ANTHROPIC_API_KEY", None)
os.environ.pop("GEMINI_API_KEY", None)
os.environ.pop("ASSISTANT_PROVIDER", None)

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

import main  # noqa: E402
from ext import assistant as A  # noqa: E402

SLUG = "assistant-wh"
client = TestClient(main.app)
H: dict = {}
CTX = {"page": "订单", "steps": [{"label": "待审", "state": "done", "help": "批量审单"},
                                 {"label": "暂停", "state": "bad", "sub": "2 单", "help": "看暂停原因"},
                                 {"label": "待拣货", "state": "cur", "help": "生成波次"}],
       "facts": {"待审": 0, "ship_to_phone": "0171", "暂停": 2}, "warnings": ["2 单暂停，看「暂停原因」列"]}


def setup_module():
    main.Base.metadata.create_all(main.engine)
    with main.SessionLocal() as db:
        if not db.scalar(select(main.Tenant).where(main.Tenant.slug == SLUG)):
            tenant = main.Tenant(slug=SLUG, name="Assistant WH")
            db.add(tenant)
            db.flush()
            db.add(main.User(tenant_id=tenant.id, username="admin", display_name="admin", password_hash=main.pwd.hash("Password-123456!"), role="admin"))
            db.commit()
    r = client.post("/api/v1/auth/login", json={"tenant_slug": SLUG, "username": "admin", "password": "Password-123456!"})
    assert r.status_code == 200, r.text
    H["admin"] = {"Authorization": "Bearer " + r.json()["access_token"]}


def test_meta_rules_mode_without_key():
    r = client.get("/api/v2/assistant/meta", headers=H["admin"])
    assert r.status_code == 200
    body = r.json()
    assert body["mode"] == "rules" and "API_KEY" in body["reason"]
    assert [s["key"] for s in body["skills"]] == list(A.SKILLS)
    assert client.get("/api/v2/assistant/meta").status_code == 401


def test_rules_answers_and_validation():
    r = client.post("/api/v2/assistant/ask", headers=H["admin"], json={"skill": "next_step", "page": "订单", "context": CTX})
    assert r.status_code == 200
    body = r.json()
    assert body["source"] == "rules"
    assert body["answer"].startswith("现在做：暂停")      # the 断点 first
    assert "看暂停原因" in body["answer"] and "待拣货" in body["answer"]
    r = client.post("/api/v2/assistant/ask", headers=H["admin"], json={"skill": "explain", "question": "", "context": CTX})
    assert r.status_code == 400
    r = client.post("/api/v2/assistant/ask", headers=H["admin"], json={"skill": "checklist", "context": CTX})
    assert "☐ 待审" in r.json()["answer"]
    r = client.post("/api/v2/assistant/ask", headers=H["admin"], json={"skill": "draft_message", "question": "柜子明天 9 点到", "context": CTX})
    assert "Dear" in r.json()["answer"] and "Sehr geehrte" in r.json()["answer"]
    assert client.post("/api/v2/assistant/ask", headers=H["admin"], json={"skill": "bogus"}).status_code == 422


def test_sanitize_and_claude_path():
    clean = A.sanitize(CTX)
    assert "ship_to_phone" not in clean["facts"] and clean["facts"]["暂停"] == 2
    resp = SimpleNamespace(stop_reason="end_turn", model="claude-opus-5-5", content=[SimpleNamespace(type="text", text="现在做：处理暂停订单。")])
    fake = mock.Mock()
    fake.Anthropic.return_value.beta.messages.create.return_value = resp
    fake.BadRequestError = type("BadRequestError", (Exception,), {})
    fake.APIError = type("APIError", (Exception,), {})
    with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "k"}), mock.patch.dict("sys.modules", {"anthropic": fake}):
        A._recent.clear()
        r = client.post("/api/v2/assistant/ask", headers=H["admin"], json={"skill": "risk", "context": CTX})
        assert r.json()["source"] == "claude" and r.json()["answer"] == "现在做：处理暂停订单。"
        sent = fake.Anthropic.return_value.beta.messages.create.call_args.kwargs
        assert sent["fallbacks"] == "default" and "0171" not in sent["messages"][0]["content"]
        fake.Anthropic.return_value.beta.messages.create.side_effect = RuntimeError("down")
        r = client.post("/api/v2/assistant/ask", headers=H["admin"], json={"skill": "risk", "context": CTX})
        assert r.json()["source"] == "rules" and "RuntimeError" in r.json()["note"]
