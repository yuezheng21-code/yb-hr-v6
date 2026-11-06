"""Pure, manual first-attendance case workflow; no database or external side effects.

An HTTP adapter must authenticate actors, scope employees/contracts and evidence,
and atomically persist the returned revision using an expected-version check.
This module neither determines pay entitlement nor changes employment status.
"""
from dataclasses import dataclass, replace
from datetime import datetime, timezone


class CaseError(ValueError):
    pass


class VersionConflict(CaseError):
    pass


STATES = frozenset({"verifying", "contacting", "awaiting_evidence", "hr_review", "resolved"})
OUTCOMES = frozenset({"attended", "later_attendance_agreed", "evidence_referred",
                      "absence_recorded", "termination_referred"})
TRANSITIONS = {
    "verifying": {"contacting", "awaiting_evidence", "hr_review"},
    "contacting": {"awaiting_evidence", "hr_review"},
    "awaiting_evidence": {"contacting", "hr_review"},
    "hr_review": {"contacting", "awaiting_evidence", "resolved"},
    "resolved": set(),
}


def _text(value: str, label: str, limit: int = 2000) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise CaseError(f"{label} must contain 1..{limit} characters")
    return value.strip()


def _instant(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise CaseError("timestamps must include a timezone")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True)
class Event:
    version: int
    action: str
    actor: str
    recorded_at: datetime
    note: str
    evidence_refs: tuple[str, ...] = ()
    outcome: str | None = None
    actual_attendance_at: datetime | None = None
    agreement_reference: str | None = None


@dataclass(frozen=True)
class AttendanceCase:
    employee_id: int
    contract_id: int
    employer_id: int
    scheduled_at: datetime
    location: str
    verification_basis: str
    instruction_reference: str
    source: str
    state: str
    version: int
    events: tuple[Event, ...]
    outcome: str | None = None
    actual_attendance_at: datetime | None = None
    agreement_reference: str | None = None


def _refs(values) -> tuple[str, ...]:
    if not isinstance(values, (tuple, list)) or len(values) > 20:
        raise CaseError("evidence references must be a list of at most 20 items")
    return tuple(_text(value, "evidence reference", 200) for value in values)


def open_case(*, employee_id: int, contract_id: int, employer_id: int,
              scheduled_at: datetime, location: str, verification_basis: str,
              instruction_reference: str, source: str, actor: str,
              recorded_at: datetime) -> AttendanceCase:
    """Only an explicit human report creates a case; missing punches are not evidence."""
    if any(type(value) is not int or value <= 0 for value in (employee_id, contract_id, employer_id)):
        raise CaseError("employee, contract and employer IDs must be positive integers")
    if source not in {"supervisor_report", "hr_report"}:
        raise CaseError("case creation requires a manual supervisor or HR report")
    scheduled, recorded = _instant(scheduled_at), _instant(recorded_at)
    if scheduled > recorded:
        raise CaseError("the scheduled start has not arrived")
    basis = _text(verification_basis, "manual verification basis")
    event = Event(1, "opened", _text(actor, "actor", 120), recorded, basis)
    return AttendanceCase(employee_id, contract_id, employer_id, scheduled,
                          _text(location, "location", 200), basis,
                          _text(instruction_reference, "work instructions reference", 500),
                          source, "verifying", 1, (event,))


def _event(case, expected_version, actor, recorded_at, action, note, evidence_refs=()):
    if type(expected_version) is not int or expected_version != case.version:
        raise VersionConflict("case version changed")
    recorded = _instant(recorded_at)
    if recorded < case.events[-1].recorded_at:
        raise CaseError("recorded time cannot precede the last event")
    return Event(case.version + 1, action, _text(actor, "actor", 120), recorded,
                 _text(note, "reason"), _refs(evidence_refs))


def add_note(case: AttendanceCase, *, expected_version: int, actor: str,
             recorded_at: datetime, kind: str, note: str, evidence_refs=()) -> AttendanceCase:
    if case.state == "resolved":
        raise CaseError("reopen before adding information to a resolved case")
    if kind not in {"contact_attempt", "employee_explanation", "evidence_received"}:
        raise CaseError("unknown note kind")
    event = _event(case, expected_version, actor, recorded_at, kind, note, evidence_refs)
    return replace(case, version=event.version, events=case.events + (event,))


def transition(case: AttendanceCase, *, expected_version: int, actor: str,
               recorded_at: datetime, target: str, reason: str,
               outcome: str | None = None, actual_attendance_at: datetime | None = None,
               agreement_reference: str | None = None) -> AttendanceCase:
    if target not in TRANSITIONS.get(case.state, set()):
        raise CaseError("invalid case transition")
    if target == "resolved":
        if outcome not in OUTCOMES:
            raise CaseError("resolution requires an operational outcome")
        if outcome == "attended":
            actual_attendance_at = _instant(actual_attendance_at)
            if actual_attendance_at > _instant(recorded_at):
                raise CaseError("actual attendance cannot be in the future")
        elif actual_attendance_at is not None:
            raise CaseError("actual attendance is only recorded for attended outcome")
        if outcome == "later_attendance_agreed":
            agreement_reference = _text(agreement_reference, "agreement reference", 500)
        elif agreement_reference is not None:
            raise CaseError("agreement reference is only for an agreed later attendance")
    elif outcome is not None or actual_attendance_at is not None or agreement_reference is not None:
        raise CaseError("resolution fields require resolved state")
    event = _event(case, expected_version, actor, recorded_at, target, reason)
    event = replace(event, outcome=outcome, actual_attendance_at=actual_attendance_at,
                    agreement_reference=agreement_reference)
    return replace(case, state=target, outcome=outcome, actual_attendance_at=actual_attendance_at,
                   agreement_reference=agreement_reference,
                   version=event.version, events=case.events + (event,))


def reopen(case: AttendanceCase, *, expected_version: int, actor: str,
           recorded_at: datetime, reason: str) -> AttendanceCase:
    if case.state != "resolved":
        raise CaseError("only resolved cases can be reopened")
    event = _event(case, expected_version, actor, recorded_at, "reopened", reason)
    # The old revision retains the previous outcome and actual attendance.
    return replace(case, state="hr_review", outcome=None, actual_attendance_at=None,
                   agreement_reference=None, version=event.version, events=case.events + (event,))
