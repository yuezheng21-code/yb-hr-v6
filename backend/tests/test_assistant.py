"""智能助手: the 问助手 button always answers — rules from the flow's own step texts without a key,
Claude with one; sensitive keys never leave the server; every question is audited; one cost factor everywhere."""
import os
import unittest
from types import SimpleNamespace
from unittest import mock

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.audit_log import AuditLog
from backend.models.user import User
from backend.routers import assistant as R
from backend.services import assistant as A
from backend.services.cost_calculator import employer_cost_factor

SETTINGS = {"assistant_enabled": True, "social_rate": 0.21, "vacation_rate": 0.10, "sick_rate": 0.05, "mgmt_overhead": 0.08}
CONTEXT = {"page": "工资月", "path": "/finance?tab=payroll",
           "steps": [{"label": "工时确认", "state": "done", "help": "审批工时"},
                     {"label": "核对", "state": "bad", "sub": "1 项要处理", "help": "补月薪"},
                     {"label": "锁定本月", "state": "cur", "help": "点锁定"},
                     {"label": "签发", "state": "todo", "help": "录入扣款"}],
           "facts": {"工资条": 12, "iban": "DE12", "员工": {"phone": "0171", "name": "A"}},
           "warnings": ["固定月薪未填月薪：Li"]}


class AssistantTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        mock.patch("backend.services.settings_store.get", side_effect=lambda k: SETTINGS.get(k)).start()
        mock.patch("backend.services.settings_store.get_all", return_value=SETTINGS).start()
        mock.patch.dict(os.environ, {}, clear=False).start()
        os.environ.pop("ANTHROPIC_API_KEY", None)
        os.environ.pop("ANTHROPIC_AUTH_TOKEN", None)
        A._recent.clear()
        self.user = User(username="fin", password_hash="x", display_name="Fin", role="fin")
        self.db.add(self.user)
        self.db.commit()

    def tearDown(self):
        mock.patch.stopall()
        self.db.close()
        self.engine.dispose()

    def test_rules_mode_without_key(self):
        m = A.meta()
        self.assertEqual(m["mode"], "rules")
        self.assertIn("ANTHROPIC_API_KEY", m["reason"])
        self.assertEqual([s["key"] for s in m["skills"]], list(A.SKILLS))
        r = A.ask(self.db, self.user, "next_step", "", CONTEXT, page="工资月")
        self.assertEqual(r["source"], "rules")
        self.assertTrue(r["answer"].startswith("现在做：核对"))  # the 断点 wins over the current step
        self.assertIn("补月薪", r["answer"])
        self.assertIn("锁定本月", r["answer"])
        log = self.db.scalar(select(AuditLog).where(AuditLog.action == "assistant_ask"))
        self.assertEqual((log.target_id, log.username), ("next_step", "fin"))
        self.assertIn("rules", log.detail)

    def test_rules_other_skills(self):
        self.assertIn("☐ 工时确认", A.rules_answer("checklist", "", CONTEXT))
        risk = A.rules_answer("risk", "", CONTEXT)
        self.assertIn("[断点] 核对", risk)
        self.assertIn("固定月薪未填月薪", risk)
        self.assertIn("这条提示的意思", A.rules_answer("explain", "固定月薪未填月薪", CONTEXT))
        msg = A.rules_answer("draft_message", "工资 10 号发", CONTEXT)
        self.assertIn("Sehr geehrte", msg)
        self.assertIn("工资 10 号发", msg)
        self.assertIn("已经走完", A.rules_answer("next_step", "", {"steps": [{"label": "a", "state": "done"}]}))

    def test_sanitize_drops_personal_and_bank_keys(self):
        clean = A.sanitize(CONTEXT)
        self.assertNotIn("iban", clean["facts"])
        self.assertNotIn("phone", clean["facts"]["员工"])
        self.assertEqual(clean["facts"]["工资条"], 12)
        self.assertNotIn("DE12", A._context_text(CONTEXT))

    def test_disabled_by_setting(self):
        with mock.patch.dict(SETTINGS, {"assistant_enabled": False}), mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "k"}):
            self.assertEqual(A.mode()[0], "rules")
            self.assertIn("关闭", A.mode()[1])

    def test_claude_path_and_fallbacks(self):
        resp = SimpleNamespace(stop_reason="end_turn", model="claude-opus-5-5",
                               content=[SimpleNamespace(type="thinking", text=""), SimpleNamespace(type="text", text="现在做：补月薪。")])
        client = mock.Mock()
        client.beta.messages.create.return_value = resp
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "k"}), mock.patch.object(A, "_client", return_value=client):
            self.assertEqual(A.mode()[0], "claude")
            r = A.ask(self.db, self.user, "next_step", "", CONTEXT, page="工资月")
            self.assertEqual((r["source"], r["model"], r["answer"]), ("claude", "claude-opus-5-5", "现在做：补月薪。"))
            kwargs = client.beta.messages.create.call_args.kwargs
            self.assertEqual(kwargs["model"], A.MODEL)
            self.assertEqual(kwargs["fallbacks"], "default")
            self.assertNotIn("DE12", kwargs["messages"][0]["content"])  # sanitized context
            self.assertIn("工资条", kwargs["messages"][0]["content"])
            # a refusal falls back to the rules answer
            client.beta.messages.create.return_value = SimpleNamespace(stop_reason="refusal", model="m", content=[])
            r = A.ask(self.db, self.user, "risk", "", CONTEXT)
            self.assertEqual(r["source"], "rules")
            self.assertIn("拒绝", r["note"])
            # an API error too — the page must still answer
            client.beta.messages.create.side_effect = RuntimeError("boom")
            r = A.ask(self.db, self.user, "checklist", "", CONTEXT)
            self.assertEqual(r["source"], "rules")
            self.assertIn("RuntimeError", r["note"])

    def test_rate_limit_falls_back_to_rules(self):
        client = mock.Mock()
        client.beta.messages.create.return_value = SimpleNamespace(stop_reason="end_turn", model="m", content=[SimpleNamespace(type="text", text="ok")])
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "k"}), mock.patch.object(A, "_client", return_value=client), \
                mock.patch.object(A, "RATE_LIMIT", (2, 3600)):
            self.assertEqual(A.ask(self.db, self.user, "next_step", "", CONTEXT)["source"], "claude")
            self.assertEqual(A.ask(self.db, self.user, "next_step", "", CONTEXT)["source"], "claude")
            r = A.ask(self.db, self.user, "next_step", "", CONTEXT)
            self.assertEqual(r["source"], "rules")
            self.assertIn("次", r["note"])

    def test_router_validation(self):
        from fastapi import HTTPException
        with self.assertRaises(HTTPException):
            R.ask(R.AskIn(skill="explain", question=""), self.user, self.db)
        r = R.ask(R.AskIn(skill="checklist", page="x", context=CONTEXT), self.user, self.db)
        self.assertEqual(r["skill"], "checklist")
        self.assertEqual(R.meta(self.user)["mode"], "rules")

    def test_one_employer_cost_factor(self):
        self.assertAlmostEqual(employer_cost_factor(), 1.36)
        self.assertAlmostEqual(employer_cost_factor(include_mgmt=True), 1.44)


if __name__ == "__main__":
    unittest.main()
