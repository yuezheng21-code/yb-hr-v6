"""智能体模型密钥: keys stored encrypted and never returned (hint only), one active provider at a time, the admin's row
beats the environment, environment fallback without rows, the connection test recorded on the row, and the
OpenAI-compatible call (parsing, 400 → retry without response_format, 401 → readable error)."""
import os
import unittest
from types import SimpleNamespace
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.ai_config import AiProviderConfig
from backend.models.audit_log import AuditLog
from backend.models.user import User
from backend.routers import ai_admin as R
from backend.services import ai_config as C
from backend.services import ai_provider as P


def _resp(status=200, payload=None, text=""):
    return SimpleNamespace(status_code=status, json=lambda: payload or {}, text=text)


class AiAdminTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.admin = User(username="adm", password_hash="x", display_name="行政", role="admin")
        self.fin = User(username="fin", password_hash="x", display_name="Fin", role="fin")
        self.db.add_all([self.admin, self.fin])
        self.db.commit()
        mock.patch.dict(os.environ, {}, clear=False).start()
        for k in ("GEMINI_API_KEY", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ASSISTANT_PROVIDER", "GEMINI_MODEL",
                  "OPENAI_API_KEY", "DEEPSEEK_API_KEY", "DASHSCOPE_API_KEY", "ARK_API_KEY", "HUNYUAN_API_KEY", "NVIDIA_API_KEY"):
            os.environ.pop(k, None)
        self._loader = P.config_loader
        P.config_loader = lambda: C.load_configs(self.db)   # the router's own session, no process cache
        C.invalidate()

    def tearDown(self):
        P.config_loader = self._loader
        mock.patch.stopall()
        self.db.close()
        self.engine.dispose()

    # ── storage ────────────────────────────────────────────────────────────
    def test_key_encrypted_hint_only_and_admin_only(self):
        with self.assertRaises(HTTPException):
            R.overview(self.fin, self.db)
        with self.assertRaises(HTTPException):
            R.save("gemini", R.ProviderIn(api_key="AIzaSy-secret-key-1234"), self.fin, self.db)
        r = R.save("gemini", R.ProviderIn(api_key="AIzaSy-secret-key-1234", model="gemini-2.5-flash-lite"), self.admin, self.db)
        row = self.db.scalar(select(AiProviderConfig).where(AiProviderConfig.provider == "gemini"))
        self.assertNotIn("secret", row.key_enc)
        self.assertEqual(C.decrypt(row.key_enc), "AIzaSy-secret-key-1234")
        self.assertEqual(row.key_hint, "1234")
        self.assertEqual(row.model, "gemini-2.5-flash-lite")
        self.assertFalse(row.active)
        view = r["provider"]
        self.assertTrue(view["configured"])
        self.assertEqual(view["key_hint"], "1234")
        self.assertNotIn("api_key", view)
        self.assertNotIn("key_enc", view)
        self.assertNotIn("secret", str(R.overview(self.admin, self.db)))
        log = self.db.scalar(select(AuditLog).where(AuditLog.action == "ai_provider_update"))
        self.assertIn("····1234", log.detail)
        self.assertNotIn("secret", log.detail)
        # an empty key keeps the stored one; a model change alone is fine
        R.save("gemini", R.ProviderIn(api_key="", model="gemini-2.5-flash"), self.admin, self.db)
        row = self.db.scalar(select(AiProviderConfig).where(AiProviderConfig.provider == "gemini"))
        self.assertEqual(C.decrypt(row.key_enc), "AIzaSy-secret-key-1234")
        self.assertEqual(row.model, "gemini-2.5-flash")
        with self.assertRaises(HTTPException):
            R.save("nope", R.ProviderIn(api_key="x" * 20), self.admin, self.db)
        with self.assertRaises(HTTPException):
            R.save("openai", R.ProviderIn(api_key="short"), self.admin, self.db)
        # DELETE forgets the key and active
        R.save("gemini", R.ProviderIn(active=True), self.admin, self.db)
        R.clear_key("gemini", self.admin, self.db)
        row = self.db.scalar(select(AiProviderConfig).where(AiProviderConfig.provider == "gemini"))
        self.assertIsNone(row.key_enc)
        self.assertFalse(row.active)
        self.assertEqual(row.model, "gemini-2.5-flash")   # the model stays for next time

    def test_validation_base_url_and_needs_model(self):
        with self.assertRaises(HTTPException) as cm:
            R.save("custom", R.ProviderIn(api_key="sk-custom-key-0001", base_url="http://evil.example/v1", model="m"), self.admin, self.db)
        self.assertIn("https://", cm.exception.detail)
        with self.assertRaises(HTTPException):          # custom needs a base_url
            R.save("custom", R.ProviderIn(api_key="sk-custom-key-0001", model="llama3"), self.admin, self.db)
        with self.assertRaises(HTTPException) as cm:    # doubao needs a model id
            R.save("doubao", R.ProviderIn(api_key="ark-key-000000001"), self.admin, self.db)
        self.assertIn("模型", cm.exception.detail)
        r = R.save("custom", R.ProviderIn(api_key="sk-custom-key-0001", base_url="http://localhost:11434/v1/", model="llama3"), self.admin, self.db)
        self.assertEqual(r["provider"]["base_url"], "http://localhost:11434/v1")
        with self.assertRaises(HTTPException) as cm:    # activating without a key
            R.save("openai", R.ProviderIn(active=True), self.admin, self.db)
        self.assertIn("密钥", cm.exception.detail)

    def test_activate_one_deactivates_others_and_db_beats_env(self):
        os.environ["GEMINI_API_KEY"] = "env-gemini"
        self.assertEqual(P.provider(), ("gemini", ""))
        self.assertEqual(P.resolved()["source"], "env")
        R.save("deepseek", R.ProviderIn(api_key="sk-deepseek-00001", active=True), self.admin, self.db)
        self.assertEqual(P.provider(), ("deepseek", ""))
        res = P.resolved()
        self.assertEqual((res["provider"], res["model"], res["source"], res["base_url"]), ("deepseek", "deepseek-chat", "db", "https://api.deepseek.com/v1"))
        self.assertNotIn("api_key", res)
        R.save("openai", R.ProviderIn(api_key="sk-openai-000001", model="gpt-4o", active=True), self.admin, self.db)
        rows = {r.provider: r.active for r in self.db.scalars(select(AiProviderConfig)).all()}
        self.assertEqual(rows, {"deepseek": False, "openai": True})
        self.assertEqual(P.provider()[0], "openai")
        self.assertEqual(P.model_name(), "gpt-4o")
        ov = R.overview(self.admin, self.db)
        self.assertEqual([p["key"] for p in ov["providers"] if p["active"]], ["openai"])
        self.assertEqual(ov["resolved"]["label"], "OpenAI ChatGPT")
        self.assertTrue(next(p for p in ov["providers"] if p["key"] == "gemini")["env_key"])
        # a key saved but not active does not change the choice; clearing the active one falls back to env
        R.save("openai", R.ProviderIn(active=False), self.admin, self.db)
        self.assertEqual(P.provider()[0], "gemini")
        # the assistant maps anything but gemini / anthropic to 'ai'
        from backend.services import assistant as A
        with mock.patch("backend.services.settings_store.get", side_effect=lambda k: {"assistant_enabled": True}.get(k)):
            R.save("openai", R.ProviderIn(active=True), self.admin, self.db)
            self.assertEqual(A.mode(), ("ai", ""))
            m = A.meta()
            self.assertEqual((m["mode"], m["provider"], m["provider_label"], m["model"], m["source"]), ("ai", "openai", "OpenAI ChatGPT", "gpt-4o", "db"))

    def test_env_fallback_without_rows(self):
        self.assertIsNone(P.provider()[0])
        self.assertIn("API_KEY", P.provider()[1])
        self.assertEqual(P.resolved()["source"], None)
        os.environ["DASHSCOPE_API_KEY"] = "sk-dash"
        self.assertEqual(P.provider()[0], "dashscope")
        self.assertEqual(P.resolved()["source"], "env")
        os.environ["ASSISTANT_PROVIDER"] = "deepseek"
        p, reason = P.provider()
        self.assertIsNone(p)
        self.assertIn("DEEPSEEK_API_KEY", reason)
        os.environ.pop("ASSISTANT_PROVIDER")
        # a loader that raises is the same as no rows; the real cached loader without the table yields []
        P.config_loader = lambda: 1 / 0
        self.assertEqual(P.provider()[0], "dashscope")
        P.config_loader = C.cached_loader
        with mock.patch("backend.database.SessionLocal", side_effect=RuntimeError("no db")):
            C.invalidate()
            self.assertEqual(C.cached_loader(), [])
        self.assertEqual(P.provider()[0], "dashscope")

    # ── connection test ────────────────────────────────────────────────────
    def test_connection_test_records_result(self):
        with self.assertRaises(HTTPException):        # no key yet
            R.test_connection("openai", self.admin, self.db)
        R.save("openai", R.ProviderIn(api_key="sk-openai-000001"), self.admin, self.db)
        with mock.patch("backend.services.ai_provider.complete", return_value=("你好", "gpt-4o-mini")) as complete:
            r = R.test_connection("openai", self.admin, self.db)
        self.assertTrue(r["ok"])
        self.assertEqual((r["model"], r["answer"]), ("gpt-4o-mini", "你好"))
        self.assertEqual(complete.call_args.kwargs["provider"], "openai")
        row = self.db.scalar(select(AiProviderConfig).where(AiProviderConfig.provider == "openai"))
        self.assertTrue(row.last_test_ok)
        self.assertIn("gpt-4o-mini", row.last_test_note)
        self.assertIsNotNone(row.last_test_at)
        with mock.patch("backend.services.ai_provider.complete", side_effect=P.ProviderError("OpenAI ChatGPT：密钥无效或没有权限")):
            r = R.test_connection("openai", self.admin, self.db)
        self.assertFalse(r["ok"])
        self.assertIn("密钥无效", r["error"])
        row = self.db.scalar(select(AiProviderConfig).where(AiProviderConfig.provider == "openai"))
        self.assertFalse(row.last_test_ok)
        self.assertIn("密钥无效", row.last_test_note)
        self.assertEqual(self.db.scalar(select(AuditLog).where(AuditLog.action == "ai_provider_test").order_by(AuditLog.id.desc())).target_id, "openai")
        # a key only in the environment can be tested too; the row is created to hold the result
        os.environ["NVIDIA_API_KEY"] = "nvapi-env"
        with mock.patch("backend.services.ai_provider.complete", return_value=("hi", "meta/llama-3.3-70b-instruct")):
            self.assertTrue(R.test_connection("nvidia", self.admin, self.db)["ok"])
        self.assertTrue(self.db.scalar(select(AiProviderConfig).where(AiProviderConfig.provider == "nvidia")).last_test_ok)

    # ── OpenAI-compatible call ─────────────────────────────────────────────
    def test_openai_family_call(self):
        R.save("deepseek", R.ProviderIn(api_key="sk-deepseek-00001", active=True), self.admin, self.db)
        payload = {"model": "deepseek-chat-v3", "choices": [{"message": {"role": "assistant", "content": " 现在做：A。 "}, "finish_reason": "stop"}]}
        with mock.patch.object(P.httpx, "post", return_value=_resp(200, payload)) as post:
            text, model = P.complete("sys", "user text", max_tokens=100)
        self.assertEqual((text, model), ("现在做：A。", "deepseek-chat-v3"))
        self.assertEqual(post.call_args.args[0], "https://api.deepseek.com/v1/chat/completions")
        kw = post.call_args.kwargs
        self.assertEqual(kw["headers"]["Authorization"], "Bearer sk-deepseek-00001")
        self.assertEqual(kw["json"]["model"], "deepseek-chat")
        self.assertEqual(kw["json"]["messages"][0], {"role": "system", "content": "sys"})
        self.assertEqual(kw["json"]["messages"][1]["role"], "user")
        self.assertEqual((kw["json"]["max_tokens"], kw["json"]["temperature"]), (100, 0.2))
        self.assertNotIn("response_format", kw["json"])
        # json_mode: response_format sent; a 400 is retried once without it
        with mock.patch.object(P.httpx, "post", side_effect=[_resp(400, {"error": {"message": "response_format unsupported"}}), _resp(200, payload)]) as post:
            text, _ = P.complete("sys", "u", json_mode=True)
        self.assertEqual(text, "现在做：A。")
        self.assertEqual(post.call_count, 2)
        self.assertEqual(post.call_args_list[0].kwargs["json"]["response_format"], {"type": "json_object"})
        self.assertNotIn("response_format", post.call_args_list[1].kwargs["json"])
        # 401 → readable error; 429 → quota; other → status + message; content_filter → Refused
        with mock.patch.object(P.httpx, "post", return_value=_resp(401, {"error": {"message": "Incorrect API key"}})):
            with self.assertRaises(P.ProviderError) as cm:
                P.complete("s", "u")
            self.assertIn("密钥无效", str(cm.exception))
        with mock.patch.object(P.httpx, "post", return_value=_resp(429, {"error": {"message": "rate"}})):
            with self.assertRaises(P.ProviderError) as cm:
                P.complete("s", "u")
            self.assertIn("429", str(cm.exception))
        with mock.patch.object(P.httpx, "post", return_value=_resp(500, {"error": {"message": "boom " * 100}})):
            with self.assertRaises(P.ProviderError) as cm:
                P.complete("s", "u")
            self.assertIn("500", str(cm.exception))
            self.assertLess(len(str(cm.exception)), 260)
        with mock.patch.object(P.httpx, "post", return_value=_resp(200, {"choices": [{"message": {"content": ""}, "finish_reason": "content_filter"}]})):
            with self.assertRaises(P.Refused):
                P.complete("s", "u")
        # explicit provider= tests a non-active provider with its own key, model and base_url
        R.save("custom", R.ProviderIn(api_key="sk-custom-key-0001", base_url="https://api.groq.com/openai/v1", model="llama-3.3-70b"), self.admin, self.db)
        with mock.patch.object(P.httpx, "post", return_value=_resp(200, {"choices": [{"message": {"content": "ok"}}]})) as post:
            text, model = P.complete("s", "u", provider="custom")
        self.assertEqual((text, model), ("ok", "llama-3.3-70b"))
        self.assertEqual(post.call_args.args[0], "https://api.groq.com/openai/v1/chat/completions")
        self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer sk-custom-key-0001")
        self.assertEqual(P.provider()[0], "deepseek")    # still the active one

    def test_gemini_and_anthropic_use_db_key_and_model(self):
        R.save("gemini", R.ProviderIn(api_key="AIza-db-key-00001", model="gemini-2.5-flash-lite", active=True), self.admin, self.db)
        payload = {"candidates": [{"content": {"parts": [{"text": "ok"}]}}]}
        with mock.patch.object(P.httpx, "post", return_value=_resp(200, payload)) as post:
            self.assertEqual(P.complete("s", "u")[0], "ok")
        self.assertEqual(post.call_args.kwargs["params"], {"key": "AIza-db-key-00001"})
        self.assertIn("gemini-2.5-flash-lite:generateContent", post.call_args.args[0])
        R.save("anthropic", R.ProviderIn(api_key="sk-ant-db-key-0001", active=True), self.admin, self.db)
        resp = SimpleNamespace(stop_reason="end_turn", model="claude-opus-5-5", content=[SimpleNamespace(type="text", text="ok")])
        fake = mock.Mock()
        fake.Anthropic.return_value.beta.messages.create.return_value = resp
        fake.BadRequestError = type("BadRequestError", (Exception,), {})
        fake.APIError = type("APIError", (Exception,), {})
        with mock.patch.dict("sys.modules", {"anthropic": fake}):
            self.assertEqual(P.complete("s", "u"), ("ok", "claude-opus-5-5"))
        self.assertEqual(fake.Anthropic.call_args.kwargs["api_key"], "sk-ant-db-key-0001")
        self.assertNotIn("base_url", fake.Anthropic.call_args.kwargs)     # default endpoint → not passed


if __name__ == "__main__":
    unittest.main()
