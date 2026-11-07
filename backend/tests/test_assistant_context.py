"""Actual validator/ask with provider/settings and audit/db doubles; no HTTP."""
import copy
import json
import types
import unittest
from unittest.mock import patch

from backend.services.assistant_context import ERROR, MAX_DEPTH, validate_context
from backend.tests.test_assistant_rules_states import A


class ContextTests(unittest.TestCase):
    def rejects(self, value, **kwargs):
        with self.assertRaises(ValueError) as error:
            validate_context(value, **kwargs)
        self.assertEqual(str(error.exception), ERROR)

    def test_valid_page_values_are_preserved_in_a_separate_copy(self):
        source = {"page": "核验", "path": "/hr/7", "steps": [
            {"label": "复核", "sub": 3, "state": "cur", "help": "检查原始记录"}],
            "facts": {"工时": 8.5, "分组": {"WH-אב": [1, True, None]}, "编号": "RAW-张/אב"},
            "warnings": ["原文/אב"]}
        before = copy.deepcopy(source)
        out = validate_context(source)
        self.assertEqual(out, source)
        out["facts"]["分组"]["WH-אב"].append(2)
        self.assertEqual(source, before)

    def test_optional_values_and_page_fallback_match_existing_contract(self):
        self.assertEqual(validate_context(None, page="入职", path="/hr"), {"page": "入职", "path": "/hr"})
        out = validate_context({"page": "原页", "steps": None, "facts": None, "warnings": None}, page="备用")
        self.assertEqual(out["page"], "原页")
        self.assertEqual(out["path"], "")
        # Unknown state text remains data, never a claim that work is complete.
        self.assertEqual(validate_context({"steps": [{"state": "unknown"}]})["steps"][0]["state"], "unknown")

    def test_top_level_and_step_field_whitelists(self):
        for value in ([], "text", {"role": "admin"}, {"raw_records": []},
                      {"steps": [{"label": "test", "medical_attachment": "PRIVATE"}]},
                      {"steps": [{"onClick": "arbitrary-action"}]}):
            with self.subTest(value=value):
                self.rejects(value)

    def test_containers_and_scalar_types_are_checked_before_rule_rendering(self):
        for value in ({"steps": {}}, {"steps": ["bad"]}, {"steps": [{"label": {"x": "y"}}]},
                      {"steps": [{"sub": []}]}, {"facts": []}, {"warnings": {}},
                      {"warnings": [123]}, {"page": {}}, {"path": []},
                      {"facts": {"x": object()}}, {"facts": {1: "bad-key"}}):
            with self.subTest(value=value):
                self.rejects(value)

    def test_string_and_collection_limits_reject_instead_of_truncating(self):
        validate_context({"warnings": ["x" * 600]})
        validate_context({"steps": [{}] * 60, "facts": {str(i): i for i in range(60)}})
        validate_context({"page": "x" * 120, "path": "x" * 160})
        for value in ({"warnings": ["x" * 601]}, {"steps": [{}] * 61},
                      {"warnings": [""] * 61}, {"facts": {str(i): i for i in range(61)}},
                      {"facts": {"k" * 121: 0}}, {"page": "x" * 121}, {"path": "x" * 161}):
            with self.subTest(value=value):
                self.rejects(value)

    def test_total_character_budget_includes_keys_and_unicode(self):
        source = {"warnings": ["中" * 600] * 19}
        validate_context(source)
        self.rejects({"warnings": ["中" * 600] * 20})
        out = validate_context({"facts": {"键": "值"}})
        size = len(json.dumps(out, ensure_ascii=False, allow_nan=False))
        validate_context({"facts": {"键": "值"}}, max_chars=size)
        self.rejects({"facts": {"键": "值"}}, max_chars=size - 1)

    def test_depth_cycles_node_budget_and_nonfinite_numbers_are_rejected(self):
        deep = {}
        node = deep
        for _ in range(MAX_DEPTH + 1):
            node["next"] = {}
            node = node["next"]
        cycle = {}; cycle["self"] = cycle
        for value in ({"facts": deep}, {"facts": cycle},
                      {"facts": {str(i): [0] * 60 for i in range(20)}},
                      *({"facts": {"x": n}} for n in (float("nan"), float("inf"), -float("inf")))):
            with self.subTest(kind=type(value)):
                self.rejects(value)

    def test_invalid_context_stops_before_mode_provider_rate_limit_and_db(self):
        db = types.SimpleNamespace(add=lambda _: self.fail("db.add called"), commit=lambda: self.fail("commit called"))
        with patch.object(A, "mode") as mode, patch.object(A, "_allow") as rate, \
                patch.object(A, "ai_answer") as provider, patch.object(A, "rules_answer") as rules:
            for context in ({"facts": []}, {"unknown": "PRIVATE"}, {"warnings": ["x" * 601]}):
                with self.assertRaises(ValueError) as error:
                    A.ask(db, None, "next_step", "question", context)
                self.assertEqual(str(error.exception), ERROR)
        for mock in (mode, rate, provider, rules):
            mock.assert_not_called()

    def test_ask_forwards_validated_context_without_mutating_source(self):
        source = {"steps": [{"label": "Check", "sub": 3, "state": "cur"}],
                  "facts": {"RAW-张/אב": 8.5}, "warnings": []}
        before = copy.deepcopy(source)
        rows = []
        commits = []
        audit = types.ModuleType("backend.models.audit_log")
        audit.AuditLog = lambda **values: types.SimpleNamespace(**values)
        db = types.SimpleNamespace(add=rows.append, commit=lambda: commits.append(True))
        user = types.SimpleNamespace(username="hr-test", display_name="HR")
        with patch.dict("sys.modules", {"backend.models.audit_log": audit}), \
                patch.object(A, "mode", return_value=("gemini", "")), \
                patch.object(A, "_allow", return_value=True), \
                patch.object(A, "ai_answer", return_value=("Answer", "fixture-model")) as model:
            result = A.ask(db, user, "next_step", "question", source, page="Page", path="/hr")
        model.assert_called_once_with("next_step", "question", {**source, "page": "Page", "path": "/hr"})
        self.assertIsNot(model.call_args.args[2]["facts"], source["facts"])
        self.assertEqual(source, before)
        self.assertEqual((result["source"], result["answer"]), ("gemini", "Answer"))
        self.assertEqual(len(commits), 1)
        self.assertEqual(rows[0].detail, "source=gemini; question_chars=8; has_context=True")
        self.assertNotIn("RAW-张/אב", repr(vars(rows[0])))


if __name__ == "__main__":
    unittest.main()
