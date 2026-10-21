import unittest
from types import SimpleNamespace

from backend.services.ops_ingest import build_external_reference, normalize_operator_mapping
from backend.models.operation import OperationLog
from backend.models.timesheet import Timesheet
from backend.services.verification_cases import (
    case_is_fully_confirmed,
    operation_tripartite_verified_condition,
    timesheet_tripartite_verified_condition,
    timesheet_verification_kinds,
)


class WarehouseIntegrationTests(unittest.TestCase):
    def test_external_ids_are_idempotent_per_source_and_warehouse(self):
        same = build_external_reference("source-1:generic:UNA", "task-007")
        self.assertEqual(same, build_external_reference("source-1:generic:UNA", "task-007"))
        self.assertNotEqual(same, build_external_reference("source-1:generic:BER", "task-007"))
        self.assertNotEqual(same, build_external_reference("source-2:generic:UNA", "task-007"))

    def test_long_external_ids_stay_within_column_limit(self):
        result = build_external_reference("source-123:generic:UNA", "X" * 1000, max_length=100)
        self.assertLessEqual(len(result), 100)
        self.assertIn("sha256:", result)

    def test_source_operator_mapping_normalizes_aliases_and_employee_numbers(self):
        result = normalize_operator_mapping({" WMS_01 ": " YB-001 "})
        self.assertEqual(result, {"wms_01": "YB-001"})

    def test_conflicting_case_insensitive_aliases_are_rejected(self):
        with self.assertRaises(ValueError):
            normalize_operator_mapping({"WMS_01": "YB-001", "wms_01": "YB-002"})


class TripartiteVerificationTests(unittest.TestCase):
    def test_piece_or_container_timesheets_require_both_evidence_kinds(self):
        piece = SimpleNamespace(pieces=24, settlement_type="piece")
        container = SimpleNamespace(pieces=1, settlement_type="container")
        hourly = SimpleNamespace(pieces=0, settlement_type="hourly")
        self.assertEqual(timesheet_verification_kinds(piece), {"time", "piece"})
        self.assertEqual(timesheet_verification_kinds(container), {"time", "piece"})
        self.assertEqual(timesheet_verification_kinds(hourly), {"time"})

    def test_dispute_resolution_does_not_count_as_three_party_confirmation(self):
        confirmed = SimpleNamespace(
            status="closed", worker_status="confirmed", client_status="confirmed", employer_status="confirmed"
        )
        resolved = SimpleNamespace(
            status="closed", worker_status="disputed", client_status="confirmed", employer_status="resolved"
        )
        self.assertTrue(case_is_fully_confirmed(confirmed))
        self.assertFalse(case_is_fully_confirmed(resolved))

    def test_sql_gate_uses_latest_verification_revision(self):
        from sqlalchemy import select

        statement = select(Timesheet.id).where(timesheet_tripartite_verified_condition())
        sql = str(statement.compile()).lower()
        self.assertIn("verification_cases", sql)
        self.assertIn("max(", sql)
        self.assertIn("worker_status", sql)
        self.assertIn("client_status", sql)
        self.assertIn("employer_status", sql)

    def test_operation_sql_gate_checks_required_time_and_piece_cases(self):
        from sqlalchemy import select

        statement = select(OperationLog.id).where(operation_tripartite_verified_condition())
        sql = str(statement.compile()).lower()
        self.assertIn("verification_cases", sql)
        self.assertIn("max(", sql)
        self.assertIn("worker_status", sql)
        self.assertIn("client_status", sql)
        self.assertIn("employer_status", sql)


if __name__ == "__main__":
    unittest.main()
