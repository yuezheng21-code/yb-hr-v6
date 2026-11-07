"""Validator/ask and isolated real HR HTTP router; auth/provider/ORM/db doubles.

Not full app startup, production authentication, database or WMS validation.
"""
import copy
import importlib.util
import json
from pathlib import Path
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


class RouterContextTests(unittest.TestCase):
    def setUp(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        import backend.services

        self.rows, self.commits = [], []
        self.db = types.SimpleNamespace(add=self.rows.append, commit=lambda: self.commits.append(True))
        self.user = types.SimpleNamespace(username="hr-fixture", display_name="HR")
        self.authenticate = lambda: self.user

        def module(name, **values):
            result = types.ModuleType(name)
            result.__dict__.update(values)
            return result

        orm = module("sqlalchemy.orm", Session=object)
        # The router only uses Session/User as annotations. No ORM behavior is
        # substituted for a claimed database test; all writes use the fake db.
        subjects = {
            "sqlalchemy": module("sqlalchemy", orm=orm), "sqlalchemy.orm": orm,
            "backend.database": module("backend.database", get_db=lambda: self.db),
            "backend.middleware.auth": module("backend.middleware.auth", get_current_user=self.authenticate),
            "backend.models.user": module("backend.models.user", User=object),
            "backend.models.audit_log": module("backend.models.audit_log", AuditLog=lambda **v: types.SimpleNamespace(**v)),
            "backend.services.assistant": A,
        }
        path = Path(__file__).resolve().parents[1] / "routers" / "assistant.py"
        spec = importlib.util.spec_from_file_location("_assistant_router_subject", path)
        self.router = importlib.util.module_from_spec(spec)
        subjects[spec.name] = self.router
        patches = [patch.dict("sys.modules", subjects),
                   patch.object(backend.services, "assistant", A, create=True)]
        for item in patches:
            item.start(); self.addCleanup(item.stop)
        spec.loader.exec_module(self.router)
        self.app = FastAPI()
        self.app.include_router(self.router.router)
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)
        self.mode = patch.object(A, "mode", return_value=("rules", "fixture"))
        self.mode_mock = self.mode.start(); self.addCleanup(self.mode.stop)
        self.model = patch.object(A, "ai_answer")
        self.model_mock = self.model.start(); self.addCleanup(self.model.stop)

    def post(self, **values):
        return self.client.post("/api/v1/assistant/ask", json={"skill": "next_step", **values})

    def test_hr_payload_accepts_numeric_subtitle_and_returns_rules_answer(self):
        result = self.post(page="入职", path="/hr/7", context={"steps": [
            {"label": "核实", "sub": 3, "state": "cur", "help": "联系核实"}], "facts": {"数量": 3}})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["source"], "rules")
        self.assertIn("现在做：核实（3）", result.json()["answer"])
        self.assertEqual((len(self.rows), len(self.commits)), (1, 1))
        self.model_mock.assert_not_called()

    def test_invalid_context_is_fixed_400_not_500_and_has_no_side_effects(self):
        invalid = [{"role": "admin"}, {"facts": []}, {"path": "/hr#" + "x" * 161},
                   {"warnings": ["PRIVATE" * 100]}, {"steps": [{}] * 61}]
        invalid += [{"steps": [{field: 3}]} for field in ("label", "state", "help")]
        for context in invalid:
            with self.subTest(context=context):
                response = self.post(context=context)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json(), {"detail": ERROR})
        self.mode_mock.assert_not_called()
        self.model_mock.assert_not_called()
        self.assertEqual((self.rows, self.commits), ([], []))

    def test_outer_schema_limits_remain_422(self):
        for values in ({"page": "x" * 121}, {"path": "x" * 161},
                       {"question": "x" * 2001}, {"context": []}):
            with self.subTest(values=values):
                self.assertEqual(self.post(**values).status_code, 422)
        self.mode_mock.assert_not_called()
        self.assertEqual((self.rows, self.commits), ([], []))

    def test_unauthenticated_fixture_stops_before_service(self):
        from fastapi import HTTPException
        def reject():
            raise HTTPException(401, "Authentication required")
        self.app.dependency_overrides[self.authenticate] = reject
        self.assertEqual(self.post().status_code, 401)
        self.mode_mock.assert_not_called()
        self.model_mock.assert_not_called()
        self.assertEqual((self.rows, self.commits), ([], []))


if __name__ == "__main__":
    unittest.main()
