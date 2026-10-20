import unittest

from backend.services.verification_rules import next_case_status, reconciliation_signals, validate_payload


class VerificationRulesTests(unittest.TestCase):
    def test_no_reply_stays_pending_and_is_not_consent(self):
        self.assertEqual(next_case_status("pending", "pending"), "pending")

    def test_any_party_dispute_routes_to_review(self):
        self.assertEqual(next_case_status("disputed", "confirmed"), "disputed")
        self.assertEqual(next_case_status("confirmed", "disputed"), "disputed")

    def test_both_parties_confirm_then_waits_for_employer(self):
        self.assertEqual(next_case_status("confirmed", "confirmed"), "awaiting_employer")

    def test_employer_close_does_not_change_party_confirmation_statuses(self):
        self.assertEqual(next_case_status("pending", "disputed", "resolved"), "closed")

    def test_time_claims_are_separate_by_party(self):
        self.assertEqual(validate_payload("time", "worker", {"actual_hours": 8, "break_minutes": 30}), {
            "actual_hours": 8, "break_minutes": 30,
        })
        with self.assertRaises(ValueError):
            validate_payload("time", "worker", {"billable_hours": 8})

    def test_piece_claims_reject_unknown_or_negative_fields(self):
        self.assertEqual(validate_payload("piece", "client", {"accepted_qty": 90, "rejected_qty": 10}), {
            "accepted_qty": 90, "rejected_qty": 10,
        })
        with self.assertRaises(ValueError):
            validate_payload("piece", "client", {"payable_qty": 90})
        with self.assertRaises(ValueError):
            validate_payload("piece", "worker", {"completed_qty": -1})

    def test_boolean_is_not_accepted_as_a_numeric_quantity(self):
        with self.assertRaises(ValueError):
            validate_payload("piece", "worker", {"completed_qty": True})

    def test_agent_flags_differences_without_exposing_worker_values_to_client(self):
        signals = reconciliation_signals(
            "time", {"reported_hours": 8}, {"actual_hours": 7.5}, {"billable_hours": 8},
            {"payable_hours": 8.5}, audience="client",
        )
        self.assertEqual(len(signals), 0)
        internal = reconciliation_signals(
            "time", {"reported_hours": 8}, {"actual_hours": 7.5}, {"billable_hours": 8},
            {"payable_hours": 8.5}, audience="internal",
        )
        self.assertEqual(len(internal), 2)


if __name__ == "__main__":
    unittest.main()
