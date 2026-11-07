"""HR-only manual first-attendance case intake; no payroll/termination execution."""
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.personnel import EmployeeContract, EmployeeDocument
from backend.models.user import User
from backend.models.first_attendance_case import FirstAttendanceCase
from backend.services.access import require_employee_access, require_permission
from backend.services import first_attendance_case as W, first_attendance_store as S

router = APIRouter(prefix="/api/v1/first-attendance", tags=["first-attendance"])


class IntakeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    employee_id: int = Field(gt=0)
    contract_id: int = Field(gt=0)
    scheduled_at: datetime
    location: str = Field(min_length=1, max_length=200)
    verification_basis: str = Field(min_length=1, max_length=2000)
    instruction_reference: str = Field(min_length=1, max_length=500)


class NoteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1)
    kind: Literal["contact_attempt", "employee_explanation", "evidence_received"]
    note: str = Field(min_length=1, max_length=2000)
    document_ids: list[int] = Field(default_factory=list, max_length=20)


class TransitionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1)
    target: Literal["contacting", "awaiting_evidence", "hr_review", "resolved"]
    reason: str = Field(min_length=1, max_length=2000)
    outcome: Literal["attended", "later_attendance_agreed", "evidence_referred",
                     "absence_recorded", "termination_referred"] | None = None
    actual_attendance_at: datetime | None = None
    agreement_reference: str | None = Field(default=None, max_length=500)


class ReopenIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1)
    reason: str = Field(min_length=1, max_length=2000)


def _employee(db, user, employee_id, *, write=False):
    if user.role not in {"admin", "hr"}:
        raise HTTPException(403, "This case intake is restricted to HR")
    require_permission(user, "personnel.read")
    return require_employee_access(db, employee_id, user,
                                   "employees.write" if write else "employees.read")


def _case(db, user, case_id, *, write=False):
    if user.role not in {"admin", "hr"}:
        raise HTTPException(403, "This case intake is restricted to HR")
    employee_id = db.scalar(select(FirstAttendanceCase.employee_id).where(FirstAttendanceCase.id == case_id))
    if employee_id is None:
        raise HTTPException(404, "Case not found")
    _employee(db, user, employee_id, write=write)
    return S.load_case(db, case_id)


def _result(case_id, case):
    return {"id": case_id, **asdict(case)}


def _error(db, exc):
    db.rollback()
    if isinstance(exc, (W.VersionConflict, S.DuplicateCase)):
        raise HTTPException(409, str(exc)) from exc
    raise HTTPException(400, str(exc)) from exc


@router.post("", status_code=201)
def create(body: IntakeIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _employee(db, user, body.employee_id, write=True)
    contract = db.get(EmployeeContract, body.contract_id)
    if contract is None or contract.employee_id != body.employee_id:
        raise HTTPException(404, "Contract not found")
    if body.scheduled_at.tzinfo is None or body.scheduled_at.utcoffset() is None:
        raise HTTPException(400, "Scheduled time requires a timezone")
    scheduled_date = body.scheduled_at.astimezone(ZoneInfo("Europe/Berlin")).date()
    if (not contract.employer_entity_id or contract.status not in {"active", "amended", "ended"}
            or scheduled_date < contract.start_date
            or (contract.end_date is not None and scheduled_date > contract.end_date)):
        raise HTTPException(409, "Contract does not cover the scheduled start")
    try:
        case = W.open_case(employee_id=body.employee_id, contract_id=contract.id,
                           employer_id=contract.employer_entity_id, scheduled_at=body.scheduled_at,
                           location=body.location, verification_basis=body.verification_basis,
                           instruction_reference=body.instruction_reference, source="hr_report",
                           actor=user.username, recorded_at=datetime.now(timezone.utc))
        case_id = S.create_case(db, case)
        db.commit()
        return _result(case_id, case)
    except W.CaseError as exc:
        _error(db, exc)
    except Exception:
        db.rollback()
        raise


@router.get("/employees/{employee_id}")
def employee_cases(employee_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _employee(db, user, employee_id)
    ids = db.scalars(select(FirstAttendanceCase.id).where(
        FirstAttendanceCase.employee_id == employee_id).order_by(FirstAttendanceCase.id)).all()
    return [_result(case_id, S.load_case(db, case_id)) for case_id in ids]


@router.get("/{case_id}")
def detail(case_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _result(case_id, _case(db, user, case_id))


@router.get("/{case_id}/revisions")
def history(case_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _case(db, user, case_id)
    return [asdict(case) for case in S.revisions(db, case_id)]


@router.post("/{case_id}/notes")
def note(case_id: int, body: NoteIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    case = _case(db, user, case_id, write=True)
    ids = set(body.document_ids)
    found = set(db.scalars(select(EmployeeDocument.id).where(
        EmployeeDocument.id.in_(ids), EmployeeDocument.employee_id == case.employee_id,
        EmployeeDocument.is_deleted.is_(False))).all()) if ids else set()
    if ids != found:
        raise HTTPException(404, "Document not found")
    try:
        updated = W.add_note(case, expected_version=body.expected_version, actor=user.username,
                             recorded_at=datetime.now(timezone.utc), kind=body.kind, note=body.note,
                             evidence_refs=tuple(f"document:{value}" for value in sorted(ids)))
        S.save_case(db, case_id, updated, expected_version=body.expected_version)
        db.commit()
        return _result(case_id, updated)
    except W.CaseError as exc:
        _error(db, exc)
    except Exception:
        db.rollback()
        raise


def _apply_command(db, case_id, expected_version, command):
    try:
        updated = command()
        S.save_case(db, case_id, updated, expected_version=expected_version)
        db.commit()
        return _result(case_id, updated)
    except W.CaseError as exc:
        _error(db, exc)
    except Exception:
        db.rollback()
        raise


@router.post("/{case_id}/transition")
def transition(case_id: int, body: TransitionIn, user: User = Depends(get_current_user),
               db: Session = Depends(get_db)):
    case = _case(db, user, case_id, write=True)
    require_permission(user, "personnel.approve")
    if case.version != body.expected_version:
        raise HTTPException(409, "case version changed")
    # Outcomes are operational case labels, never legal termination or pay decisions.
    return _apply_command(db, case_id, body.expected_version, lambda: W.transition(
        case, expected_version=body.expected_version, actor=user.username,
        recorded_at=datetime.now(timezone.utc), target=body.target, reason=body.reason,
        outcome=body.outcome, actual_attendance_at=body.actual_attendance_at,
        agreement_reference=body.agreement_reference))


@router.post("/{case_id}/reopen")
def reopen(case_id: int, body: ReopenIn, user: User = Depends(get_current_user),
           db: Session = Depends(get_db)):
    case = _case(db, user, case_id, write=True)
    require_permission(user, "personnel.approve")
    if case.version != body.expected_version:
        raise HTTPException(409, "case version changed")
    return _apply_command(db, case_id, body.expected_version, lambda: W.reopen(
        case, expected_version=body.expected_version, actor=user.username,
        recorded_at=datetime.now(timezone.utc), reason=body.reason))
