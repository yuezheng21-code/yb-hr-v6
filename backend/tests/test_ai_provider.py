"""AI provider: Gemini (free tier, REST) and Anthropic behind one door; provider choice from the environment;
translation batches parse the model's JSON."""
import json
import os
import unittest
from types import SimpleNamespace
from unittest import mock

from backend.services import ai_provider as P


def _resp(status=200, payload=None):
    return SimpleNamespace(status_code=status, json=lambda: payload or {})


class ProviderTests(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {}, clear=False)
        self.env.start()
        for k in ("GEMINI_API_KEY", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ASSISTANT_PROVIDER", "GEMINI_MODEL"):
            os.environ.pop(k, None)

    def tearDown(self):
        self.env.stop()

    def test_provider_choice(self):
        self.assertEqual(P.provider()[0], None)
        os.environ["ANTHROPIC_API_KEY"] = "a"
        self.assertEqual(P.provider()[0], "anthropic")
        os.environ["GEMINI_API_KEY"] = "g"
        self.assertEqual(P.provider()[0], "gemini")          # free tier first when both are present
        self.assertEqual(P.model_name(), P.GEMINI_DEFAULT)
        os.environ["ASSISTANT_PROVIDER"] = "anthropic"
        self.assertEqual(P.provider()[0], "anthropic")
        os.environ["ASSISTANT_PROVIDER"] = "gemini"
        os.environ.pop("GEMINI_API_KEY")
        p, reason = P.provider()
        self.assertIsNone(p)
        self.assertIn("GEMINI_API_KEY", reason)

    def test_gemini_request_and_parse(self):
        os.environ["GEMINI_API_KEY"] = "g"
        payload = {"candidates": [{"content": {"parts": [{"text": "现在做：A。"}]}, "finishReason": "STOP"}], "modelVersion": "gemini-2.5-flash-001"}
        with mock.patch.object(P.httpx, "post", return_value=_resp(200, payload)) as post:
            text, model = P.complete("sys", "user text", max_tokens=100)
        self.assertEqual((text, model), ("现在做：A。", "gemini-2.5-flash-001"))
        kwargs = post.call_args.kwargs
        self.assertEqual(kwargs["params"], {"key": "g"})
        self.assertEqual(kwargs["json"]["systemInstruction"]["parts"][0]["text"], "sys")
        self.assertEqual(kwargs["json"]["contents"][0]["parts"][0]["text"], "user text")
        self.assertEqual(kwargs["json"]["generationConfig"]["maxOutputTokens"], 100)
        self.assertIn(P.GEMINI_DEFAULT, post.call_args.args[0])
        with mock.patch.object(P.httpx, "post", return_value=_resp(429, {"error": {"message": "quota"}})):
            with self.assertRaises(P.ProviderError) as cm:
                P.complete("s", "u")
            self.assertIn("429", str(cm.exception))
        with mock.patch.object(P.httpx, "post", return_value=_resp(200, {"promptFeedback": {"blockReason": "SAFETY"}})):
            with self.assertRaises(P.Refused):
                P.complete("s", "u")

    def test_translate_batch_parses_json_and_fences(self):
        os.environ["GEMINI_API_KEY"] = "g"
        answer = '```json\n{"保存": "Save", "取消": "Cancel", "多余": "x"}\n```'
        payload = {"candidates": [{"content": {"parts": [{"text": answer}]}}]}
        with mock.patch.object(P.httpx, "post", return_value=_resp(200, payload)) as post:
            out, model = P.translate_batch(["保存", "取消"], "en")
        self.assertEqual(out, {"保存": "Save", "取消": "Cancel"})     # only requested strings
        self.assertEqual(post.call_args.kwargs["json"]["generationConfig"]["responseMimeType"], "application/json")
        self.assertIn("English", post.call_args.kwargs["json"]["contents"][0]["parts"][0]["text"])
        self.assertEqual(P.parse_json('[1, 2]'), [1, 2])

    def test_anthropic_path_uses_sdk(self):
        os.environ["ANTHROPIC_API_KEY"] = "a"
        resp = SimpleNamespace(stop_reason="end_turn", model="claude-opus-5-5", content=[SimpleNamespace(type="text", text="ok")])
        fake = mock.Mock()
        fake.Anthropic.return_value.beta.messages.create.return_value = resp
        fake.BadRequestError = type("BadRequestError", (Exception,), {})
        fake.APIError = type("APIError", (Exception,), {})
        with mock.patch.dict("sys.modules", {"anthropic": fake}):
            text, model = P.complete("s", "u")
            self.assertEqual((text, model), ("ok", "claude-opus-5-5"))
            sent = fake.Anthropic.return_value.beta.messages.create.call_args.kwargs
            self.assertEqual(sent["fallbacks"], "default")
            fake.Anthropic.return_value.beta.messages.create.return_value = SimpleNamespace(stop_reason="refusal", model="m", content=[])
            with self.assertRaises(P.Refused):
                P.complete("s", "u")


if __name__ == "__main__":
    unittest.main()
