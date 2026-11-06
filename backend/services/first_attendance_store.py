"""Transactional storage for the manual workflow; callers own commit/rollback.

No routes or background jobs call this yet. Authenticate and authorize the actor,
employee/contract/employer relationship and evidence before using this adapter.
"""
from dataclasses import asdict
from contextlib import contextmanager
from datetime import datetime
import json

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from backend.models.first_attendance_case import FirstAttendanceCase, FirstAttendanceRevision
from backend.services.first_attendance_case import AttendanceCase, CaseError, Event, VersionConflict


class DuplicateCase(CaseError):
    pass


@contextmanager
def _write(db):
    connection = db.connection()
    # sqlite3's legacy transaction mode does not BEGIN for SELECT/SAVEPOINT.
    # Ensure releasing our savepoint cannot commit ahead of the caller.
    if connection.dialect.name == "sqlite" and not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql("BEGIN")
    with db.begin_nested():
        yield


def _encode(case):
    return json.dumps(asdict(case), ensure_ascii=False, default=lambda value: value.isoformat())


def _decode(text):
    values = json.loads(text)
    for key in ("scheduled_at", "actual_attendance_at"):
        if values.get(key) is not None:
            values[key] = datetime.fromisoformat(values[key])
    events = []
    for value in values.pop("events"):
        value["recorded_at"] = datetime.fromisoformat(value["recorded_at"])
        if value.get("actual_attendance_at"):
            value["actual_attendance_at"] = datetime.fromisoformat(value["actual_attendance_at"])
        value["evidence_refs"] = tuple(value["evidence_refs"])
        events.append(Event(**value))
    return AttendanceCase(**values, events=tuple(events))


def load_case(db, case_id):
    # Scalar columns bypass possibly stale ORM identity-map objects after a CAS update.
    snapshot = db.scalar(select(FirstAttendanceCase.snapshot).where(FirstAttendanceCase.id == case_id))
    if snapshot is None:
        raise CaseError("case not found")
    return _decode(snapshot)


def revisions(db, case_id):
    return tuple(_decode(text) for text in db.scalars(select(FirstAttendanceRevision.snapshot).where(
        FirstAttendanceRevision.case_id == case_id).order_by(FirstAttendanceRevision.version)))


def create_case(db, case):
    if case.version != 1 or case.state != "verifying" or len(case.events) != 1 or case.events[0].action != "opened":
        raise CaseError("only a newly opened manual case can be stored")
    payload = _encode(case)
    try:
        with _write(db):
            row = FirstAttendanceCase(employee_id=case.employee_id, contract_id=case.contract_id,
                                      employer_id=case.employer_id, version=1, snapshot=payload)
            db.add(row)
            db.flush()
            db.add(FirstAttendanceRevision(case_id=row.id, version=1, action="opened", snapshot=payload))
            db.flush()
    except IntegrityError:
        if db.scalar(select(FirstAttendanceCase.id).where(
                FirstAttendanceCase.employee_id == case.employee_id,
                FirstAttendanceCase.contract_id == case.contract_id)) is not None:
            raise DuplicateCase("a first-attendance case already exists for this employee/contract") from None
        raise
    return row.id


def save_case(db, case_id, case, *, expected_version):
    if type(expected_version) is not int or case.version != expected_version + 1:
        raise VersionConflict("exactly one workflow command is required")
    current = load_case(db, case_id)
    if current.version != expected_version:
        raise VersionConflict("case version changed")
    identity = ("employee_id", "contract_id", "employer_id", "scheduled_at", "location",
                "verification_basis", "instruction_reference", "source")
    if any(getattr(current, key) != getattr(case, key) for key in identity):
        raise CaseError("case identity and opening facts cannot be overwritten")
    if case.events[:-1] != current.events or case.events[-1].version != case.version:
        raise CaseError("case history must be append-only")
    payload = _encode(case)
    with _write(db):
        changed = db.execute(update(FirstAttendanceCase).where(
            FirstAttendanceCase.id == case_id, FirstAttendanceCase.version == expected_version
        ).values(version=case.version, snapshot=payload).execution_options(synchronize_session=False))
        if changed.rowcount != 1:
            raise VersionConflict("case changed during update")
        db.add(FirstAttendanceRevision(case_id=case_id, version=case.version,
                                      action=case.events[-1].action, snapshot=payload))
        db.flush()
