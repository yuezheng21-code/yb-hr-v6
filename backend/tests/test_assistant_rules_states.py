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


if __name__ == "__main__":
    unittest.main()
