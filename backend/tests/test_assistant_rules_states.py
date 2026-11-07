"""Exercise actual rule functions; provider/settings imports are inert test doubles.

No database, credentials or model calls are needed for deterministic state guidance.
This is not a router or real-provider integration test.
"""
import importlib.util
from pathlib import Path
import types
import unittest
from unittest.mock import patch


def load_rules():
    service = Path(__file__).resolve().parents[1] / "services" / "assistant.py"
    spec = importlib.util.spec_from_file_location("_assistant_rules_subject", service)
    module = importlib.util.module_from_spec(spec)
    doubles = {name: types.ModuleType(name) for name in
               ("backend.services.ai_provider", "backend.services.settings_store")}
    with patch.dict("sys.modules", doubles):
        spec.loader.exec_module(module)
    return module


A = load_rules()


class RulesStatesTests(unittest.TestCase):
    def answer(self, steps):
        return A.rules_answer("next_step", "", {"page": "入职", "steps": steps})

    def test_all_todo_names_first_action_without_claiming_completion(self):
        answer = self.answer([{"label": "核对证件", "state": "todo", "help": "请核对材料"},
                              {"label": "录入合同", "state": "todo"}])
        self.assertTrue(answer.startswith("现在做：核对证件"), answer)
        self.assertIn("怎么做：请核对材料", answer)
        self.assertIn("录入合同", answer)
        self.assertNotIn("已经走完", answer)
        self.assertEqual(answer.count("核对证件"), 1)

    def test_done_then_todo_still_has_work(self):
        answer = self.answer([{"label": "前一步", "state": "done"},
                              {"label": "下一步", "state": "todo"}])
        self.assertTrue(answer.startswith("现在做：下一步"), answer)
        self.assertNotIn("已经走完", answer)

    def test_only_explicit_all_done_claims_completion(self):
        self.assertIn("已经走完", self.answer([{"label": "完成", "state": "done"}]))
        for state in (None, "", "blocked", "future_state"):
            with self.subTest(state=state):
                self.assertNotIn("已经走完", self.answer([{"label": "未明状态", "state": state}]))
        self.assertNotIn("已经走完", self.answer([]))

    def test_unknown_alongside_done_does_not_claim_completion(self):
        self.assertNotIn("已经走完", self.answer([{"label": "已做", "state": "done"},
                                               {"label": "待核实", "state": "unknown"}]))

    def test_bad_jam_current_then_todo_priority_is_preserved(self):
        steps = [{"label": "待做", "state": "todo"}, {"label": "当前", "state": "cur"},
                 {"label": "积压", "state": "jam"}, {"label": "断点", "state": "bad"}]
        for expected in ("断点", "积压", "当前", "待做"):
            answer = self.answer(steps)
            self.assertTrue(answer.startswith("现在做：" + expected), answer)
            steps = [step for step in steps if step["label"] != expected]


class AuditPrivacyTests(unittest.TestCase):
    def setUp(self):
        self.rows = []
        self.commits = []
        self.db = types.SimpleNamespace(add=self.rows.append, commit=lambda: self.commits.append(True))
        self.user = types.SimpleNamespace(username="hr-test", display_name="HR")
        audit_module = types.ModuleType("backend.models.audit_log")
        audit_module.AuditLog = lambda **values: types.SimpleNamespace(**values)
        self.modules = patch.dict("sys.modules", {"backend.models.audit_log": audit_module})
        self.modules.start()
        self.addCleanup(self.modules.stop)
        self.canary = "PRIVATE-IBAN-DE123-MEDICAL-DETAIL"

    def call(self):
        return A.ask(self.db, self.user, "next_step", self.canary,
                     {"page": self.canary, "warnings": [self.canary]},
                     page=self.canary, path="/" + self.canary)

    def check_metadata_only(self, source):
        self.assertEqual(len(self.rows), 1)
        self.assertEqual(len(self.commits), 1)
        row = self.rows[0]
        self.assertEqual((row.username, row.target_id, row.action), ("hr-test", "next_step", "assistant_ask"))
        self.assertEqual(row.detail, f"source={source}; question_chars={len(self.canary)}; has_context=True")
        self.assertNotIn(self.canary, repr(vars(row)))

    def check_log(self, capture, reason, level):
        self.assertEqual(len(capture.records), 1)
        record = capture.records[0]
        self.assertEqual(record.getMessage(), f"assistant_fallback reason={reason}")
        self.assertEqual(record.levelname, level)
        self.assertEqual(record.args, ())
        self.assertIsNone(record.exc_info)
        self.assertIsNone(record.stack_info)
        self.assertNotIn(self.canary, repr(vars(record)))

    def test_rules_audit_excludes_question_page_context_and_reason(self):
        with self.assertLogs(A.__name__, level="INFO") as logs, \
                patch.object(A, "mode", return_value=("rules", self.canary)):
            self.call()
        self.check_log(logs, "rules_mode", "INFO")
        self.check_metadata_only("rules")

    def test_model_audit_excludes_answer_and_user_content(self):
        with self.assertNoLogs(A.__name__, level="INFO"), \
                patch.object(A, "mode", return_value=("gemini", "")), \
                patch.object(A, "_allow", return_value=True), \
                patch.object(A, "ai_answer", return_value=(self.canary, "test-model")):
            result = self.call()
        self.assertEqual(result["answer"], self.canary)
        self.assertEqual((result["source"], result["model"], result["note"]),
                         ("gemini", "test-model", ""))
        self.check_metadata_only("gemini")

    def test_fallback_audit_excludes_provider_error_detail(self):
        class ProviderFailure(Exception):
            pass
        with self.assertLogs(A.__name__, level="INFO") as logs, \
                patch.object(A, "mode", return_value=("gemini", "")), \
                patch.object(A, "_allow", return_value=True), \
                patch.object(A.ai_provider, "ProviderError", ProviderFailure, create=True), \
                patch.object(A, "ai_answer", side_effect=ProviderFailure(self.canary)):
            result = self.call()
        self.assertEqual(result["source"], "rules")
        self.check_log(logs, "model_error", "WARNING")
        self.assertIsNone(result["model"])
        self.assertNotIn(self.canary, repr(result))
        self.assertEqual(result["answer"], A.rules_answer("next_step", self.canary,
                         {"page": self.canary, "warnings": [self.canary], "path": "/" + self.canary}))
        self.check_metadata_only("rules")

    def test_unexpected_failure_classname_is_not_exposed(self):
        failure = type(self.canary, (Exception,), {})
        with self.assertLogs(A.__name__, level="INFO") as logs, \
                patch.object(A, "mode", return_value=("gemini", "")), \
                patch.object(A, "_allow", return_value=True), \
                patch.object(A.ai_provider, "ProviderError", RuntimeError, create=True), \
                patch.object(A, "ai_answer", side_effect=failure(self.canary)):
            result = self.call()
        self.assertNotIn(self.canary, repr(result))
        self.check_log(logs, "model_error", "WARNING")
        self.assertEqual(result["source"], "rules")
        self.check_metadata_only("rules")

    def test_failure_does_not_evaluate_untrusted_exception_formatting(self):
        class UnprintableError(Exception):
            def __str__(self):
                raise AssertionError("Exception details must not be formatted")
        with self.assertLogs(A.__name__, level="INFO") as logs, \
                patch.object(A, "mode", return_value=("gemini", "")), \
                patch.object(A, "_allow", return_value=True), \
                patch.object(A.ai_provider, "ProviderError", UnprintableError, create=True), \
                patch.object(A, "ai_answer", side_effect=UnprintableError()):
            result = self.call()
        self.assertEqual(result["source"], "rules")
        self.assertTrue(result["answer"])
        self.check_log(logs, "model_error", "WARNING")
        self.check_metadata_only("rules")

    def test_refusal_remains_distinct_from_provider_failure(self):
        with self.assertLogs(A.__name__, level="INFO") as logs, \
                patch.object(A, "mode", return_value=("gemini", "")), \
                patch.object(A, "_allow", return_value=True), \
                patch.object(A, "ai_answer", return_value=("", None)):
            result = self.call()
        self.assertEqual(result["source"], "rules")
        self.assertEqual(result["note"], "AI 拒绝了这个问题，改为规则回答")
        self.check_log(logs, "refused", "INFO")
        self.check_metadata_only("rules")

    def test_rate_limit_logs_fixed_reason_without_calling_model(self):
        with self.assertLogs(A.__name__, level="INFO") as logs, \
                patch.object(A, "mode", return_value=("gemini", "")), \
                patch.object(A, "_allow", return_value=False), \
                patch.object(A, "ai_answer") as model:
            result = self.call()
        model.assert_not_called()
        self.assertEqual(result["source"], "rules")
        self.assertIn("提问次数已达", result["note"])
        self.check_log(logs, "rate_limited", "WARNING")
        self.check_metadata_only("rules")


if __name__ == "__main__":
    unittest.main()
