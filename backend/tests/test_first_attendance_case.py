"""Real pure-workflow tests; no HTTP, database, payroll or legal-effect claims."""
import unittest
from dataclasses import FrozenInstanceError, asdict
from datetime import datetime, timedelta, timezone

from backend.services.first_attendance_case import (
    CaseError, VersionConflict, add_note, open_case, reopen, transition,
)

NOW = datetime(2026, 11, 6, 9, tzinfo=timezone.utc)


class FirstAttendanceTests(unittest.TestCase):
    def create(self, **overrides):
        values = dict(employee_id=1, contract_id=2, employer_id=3,
                      scheduled_at=NOW - timedelta(hours=1), location="WH-1",
                      verification_basis="Supervisor checked the entrance and team",
                      instruction_reference="Shift notice REF-1", source="supervisor_report",
                      actor="supervisor-1", recorded_at=NOW)
        values.update(overrides)
        return open_case(**values)

    def move(self, case, target, **overrides):
        values = dict(expected_version=case.version, actor="hr-1", recorded_at=NOW,
                      target=target, reason="Reviewed case facts")
        values.update(overrides)
        return transition(case, **values)

    def test_explicit_manual_source_and_verification_required(self):
        for source in ("missing_punch", "scheduler", "", "clock_scan"):
            with self.assertRaises(CaseError):
                self.create(source=source)
        for field in ("verification_basis", "instruction_reference", "actor", "location"):
            with self.assertRaises(CaseError):
                self.create(**{field: "  "})
        self.assertEqual(self.create(source="hr_report").state, "verifying")

    def test_identity_and_start_validation(self):
        for value in (0, -1, True, "1"):
            with self.assertRaises(CaseError):
                self.create(employee_id=value)
        with self.assertRaises(CaseError):
            self.create(scheduled_at=NOW + timedelta(seconds=1))
        with self.assertRaises(CaseError):
            self.create(scheduled_at=NOW.replace(tzinfo=None))

    def test_contact_explanation_evidence_keep_verbatim_and_versions(self):
        original = self.create()
        case = original
        for kind in ("contact_attempt", "employee_explanation", "evidence_received"):
            case = add_note(case, expected_version=case.version, actor="hr-1", recorded_at=NOW,
                            kind=kind, note="员工说明 RAW/אב", evidence_refs=["FILE-42"])
        self.assertEqual(case.version, 4)
        self.assertEqual(case.events[-1].note, "员工说明 RAW/אב")
        self.assertEqual(case.events[-1].evidence_refs, ("FILE-42",))
        self.assertEqual(len(original.events), 1)

    def test_stale_commands_rejected(self):
        original = self.create()
        changed = self.move(original, "contacting")
        with self.assertRaises(VersionConflict):
            self.move(changed, "hr_review", expected_version=original.version)
        with self.assertRaises(VersionConflict):
            add_note(changed, expected_version=1, actor="hr", recorded_at=NOW,
                     kind="contact_attempt", note="Called employee")
        self.assertEqual(changed.version, 2)

    def test_hr_review_required_before_resolution(self):
        with self.assertRaises(CaseError):
            self.move(self.create(), "resolved", outcome="absence_recorded")
        review = self.move(self.create(), "hr_review")
        with self.assertRaises(CaseError):
            self.move(review, "resolved", outcome="auto_terminated")
        for outcome in ("absence_recorded", "termination_referred", "evidence_referred"):
            result = self.move(review, "resolved", outcome=outcome)
            self.assertEqual(result.state, "resolved")
            self.assertEqual(result.contract_id, review.contract_id)
            self.assertFalse(any(key in asdict(result) for key in
                                 ("payable", "termination_date", "employee_status", "account_enabled")))

    def test_actual_attendance_does_not_change_scheduled_start(self):
        review = self.move(self.create(), "hr_review")
        with self.assertRaises(CaseError):
            self.move(review, "resolved", outcome="attended")
        with self.assertRaises(CaseError):
            self.move(review, "resolved", outcome="attended", actual_attendance_at=NOW + timedelta(days=1))
        result = self.move(review, "resolved", outcome="attended", actual_attendance_at=NOW)
        self.assertEqual(result.scheduled_at, NOW - timedelta(hours=1))
        self.assertEqual(result.actual_attendance_at, NOW)

    def test_agreed_later_attendance_needs_reference(self):
        review = self.move(self.create(), "hr_review")
        with self.assertRaises(CaseError):
            self.move(review, "resolved", outcome="later_attendance_agreed")
        result = self.move(review, "resolved", outcome="later_attendance_agreed",
                           agreement_reference="HR arrangement REF-2")
        self.assertEqual(result.agreement_reference, "HR arrangement REF-2")

    def test_reopening_preserves_old_snapshot_and_requires_reason(self):
        review = self.move(self.create(), "hr_review")
        closed = self.move(review, "resolved", outcome="absence_recorded")
        with self.assertRaises(CaseError):
            reopen(closed, expected_version=closed.version, actor="hr", recorded_at=NOW, reason=" ")
        revised = reopen(closed, expected_version=closed.version, actor="hr", recorded_at=NOW,
                         reason="Late evidence submitted")
        self.assertEqual(revised.state, "hr_review")
        self.assertIsNone(revised.outcome)
        self.assertEqual(closed.outcome, "absence_recorded")
        self.assertEqual(revised.events[:-1], closed.events)
        self.assertEqual(revised.events[-2].outcome, "absence_recorded")
        with self.assertRaises(FrozenInstanceError):
            closed.state = "verifying"

    def test_closed_case_cannot_accept_silent_edits(self):
        closed = self.move(self.move(self.create(), "hr_review"), "resolved", outcome="evidence_referred")
        with self.assertRaises(CaseError):
            add_note(closed, expected_version=closed.version, actor="hr", recorded_at=NOW,
                     kind="evidence_received", note="Late proof")
        with self.assertRaises(CaseError):
            self.move(closed, "contacting")

    def test_recorded_time_and_evidence_bounds(self):
        case = self.create()
        with self.assertRaises(CaseError):
            self.move(case, "contacting", recorded_at=NOW - timedelta(seconds=1))
        for refs in (["x"] * 21, [""], "FILE-1"):
            with self.assertRaises(CaseError):
                add_note(case, expected_version=1, actor="hr", recorded_at=NOW,
                         kind="evidence_received", note="Proof received", evidence_refs=refs)


if __name__ == "__main__":
    unittest.main()
