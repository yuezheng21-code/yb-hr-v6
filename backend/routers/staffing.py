"""Scoped employee placement management for warehouse work packages."""
from __future__ import annotations

from datetime import date
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.audit_log import AuditLog
from backend.models.clock import ClockEvent
from backend.models.container import ContainerRecord
from backend.models.domain import WorkAssignment, WorkPackage
from backend.models.employee import Employee
from backend.models.operation import OperationLog
from backend.models.supplier import Supplier
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.models.verification import VerificationCase
from backend.models.warehouse import Warehouse
from backend.services.access import (
    require_employee_assignment_scope,
    require_roles,
    scoped_employees,
)

router = APIRouter(prefix="/api/v1/staffing", tags=["staffing"])

READ_ROLES = {"admin", "hr", "mgr", "wh", "sup", "worker"}
WRITE_ROLES = {"admin", "hr", "mgr"}
EMPLOYER_TYPES = Literal["our_company", "subcontractor"]
PROJECT_DURATIONS = Literal["ongoing", "short_term"]
ASSIGNMENT_STATUSES = Literal["planned", "active", "completed", "cancelled"]


class AssignmentIn(BaseModel):
    employee_id: int = Field(gt=0)
    work_package_id: int = Field(gt=0)
    employer_type: EMPLOYER_TYPES = "our_company"
    supplier_id: Optional[int] = Field(default=None, gt=0)
    project_duration: PROJECT_DURATIONS = "ongoing"
    effective_from: date
    effective_until: Optional[date] = None
    planned_weekly_hours: float = Field(default=0, ge=0, le=168)
    status: ASSIGNMENT_STATUSES = "planned"
    notes: Optional[str] = Field(default=None, max_length=1000)


def _authorize(user: User, *, write: bool = False) -> None:
    require_roles(user, WRITE_ROLES if write else READ_ROLES)
    if user.role == "sup" and not getattr(user, "bound_supplier_id", None):
        raise HTTPException(403, "Supplier account is not bound")
    if user.role == "wh" and not getattr(user, "bound_warehouse", None):
        raise HTTPException(403, "Warehouse account is not bound")


def _visible_warehouse_codes(db: Session, user: User) -> Optional[set[str]]:
    warehouse = getattr(user, "bound_warehouse", None)
    zone = getattr(user, "bound_zone", None)
    biz_line = getattr(user, "bound_biz_line", None)
    if not (warehouse or zone or biz_line):
        return None
    stmt = select(Warehouse.code)
    if warehouse:
        stmt = stmt.where(Warehouse.code == warehouse.upper())
    if zone:
        stmt = stmt.where(Warehouse.zone == zone)
    if biz_line:
        stmt = stmt.where(Warehouse.biz_line == biz_line)
    return {code.upper() for code in db.scalars(stmt).all()}


def _employee_in_scope(db: Session, user: User, employee_id: int) -> Employee:
    stmt = scoped_employees(select(Employee).where(Employee.id == employee_id), user)
    employee = db.scalar(stmt)
    if employee is None:
        raise HTTPException(404, "Employee not found")
    return employee


def _assignment_rows(db: Session, user: User) -> list[tuple[WorkAssignment, Employee, WorkPackage]]:
    if user.role == "worker":
        employee = db.scalar(select(Employee).where(Employee.user_id == user.id))
        if employee is None:
            return []
        stmt = (
            select(WorkAssignment, Employee, WorkPackage)
            .join(Employee, Employee.id == WorkAssignment.employee_id)
            .join(WorkPackage, WorkPackage.id == WorkAssignment.work_package_id)
            .where(WorkAssignment.employee_id == employee.id)
            .order_by(WorkAssignment.effective_from.desc(), WorkAssignment.id.desc())
        )
        return list(db.execute(stmt).all())
    employee_scope = scoped_employees(select(Employee.id), user)
    stmt = (
        select(WorkAssignment, Employee, WorkPackage)
        .join(Employee, Employee.id == WorkAssignment.employee_id)
        .join(WorkPackage, WorkPackage.id == WorkAssignment.work_package_id)
        .where(WorkAssignment.employee_id.in_(employee_scope))
        .order_by(WorkAssignment.effective_from.desc(), WorkAssignment.id.desc())
    )
    if getattr(user, "bound_supplier_id", None):
        stmt = stmt.where(WorkAssignment.supplier_id == user.bound_supplier_id)
    visible_codes = _visible_warehouse_codes(db, user)
    if visible_codes is not None:
        stmt = stmt.where(
            WorkPackage.warehouse_code.in_(visible_codes) if visible_codes else WorkPackage.id == -1
        )
    return list(db.execute(stmt).all())


def _employee_payload(employee: Employee) -> dict:
    # Deliberately exclude address, immigration/tax identifiers, wage, bank, and health data.
    return {
        "id": employee.id,
        "emp_no": employee.emp_no,
        "name": employee.name,
        "source_type": employee.source_type,
        "supplier_id": employee.supplier_id,
        "primary_warehouse": employee.primary_warehouse,
        "status": employee.status,
    }


def _package_payload(package: WorkPackage) -> dict:
    return {
        "id": package.id,
        "package_no": package.package_no,
        "name": package.name,
        "customer_id": package.customer_id,
        "warehouse_code": package.warehouse_code,
        "service_line": package.service_line,
        "delivery_model": package.delivery_model,
        "effective_from": package.effective_from,
        "effective_until": package.effective_until,
        "status": package.status,
    }


def _assignment_payload(
    assignment: WorkAssignment, employee: Employee, package: WorkPackage, user: User
) -> dict:
    return {
        "id": assignment.id,
        "employee_id": assignment.employee_id,
        "emp_no": employee.emp_no,
        "employee_name": employee.name,
        "work_package_id": assignment.work_package_id,
        "package_no": package.package_no,
        "package_name": package.name,
        "warehouse_code": assignment.warehouse_code,
        "service_line": package.service_line,
        "employer_type": assignment.employer_type,
        "supplier_id": assignment.supplier_id,
        "project_duration": assignment.project_duration,
        "effective_from": assignment.effective_from,
        "effective_until": assignment.effective_until,
        "planned_weekly_hours": float(assignment.planned_weekly_hours or 0),
        "status": assignment.status,
        "notes": assignment.notes if user.role in {"admin", "hr", "mgr"} else None,
    }


def _validate_employer_source(employee: Employee, employer_type: str, supplier_id: Optional[int]) -> None:
    if employer_type == "our_company":
        if supplier_id is not None or employee.source_type != "own" or employee.supplier_id is not None:
            raise HTTPException(422, "An internal assignment requires an own-company employee")
        return
    if supplier_id is None or employee.source_type != "supplier" or employee.supplier_id != supplier_id:
        raise HTTPException(422, "The employee must belong to the selected subcontractor")


def _validate_assignment_dates(
    package: WorkPackage, start: date, end: Optional[date], status: str, project_duration: str
) -> None:
    if project_duration == "short_term" and end is None:
        raise HTTPException(422, "A short-term assignment requires an end date")
    if end is not None and end < start:
        raise HTTPException(422, "Assignment end date must be on or after start date")
    if start < package.effective_from:
        raise HTTPException(422, "Assignment starts before the work package")
    if package.effective_until and (end is None or end > package.effective_until):
        raise HTTPException(422, "Assignment must end within the work package period")
    if package.status in {"completed", "cancelled"} and status in {"planned", "active"}:
        raise HTTPException(422, "Cannot plan or activate staff on a completed or cancelled work package")
    if status == "active" and package.status != "active":
        raise HTTPException(422, "Activate the work package before activating the assignment")


def _flush(db: Session) -> None:
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "A unique value or related record conflicts with this assignment") from exc


def _commit(db: Session) -> None:
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "A related record conflicts with this assignment") from exc


def _audit(db: Session, user: User, action: str, assignment: WorkAssignment) -> None:
    db.add(AuditLog(
        username=getattr(user, "username", "") or "",
        user_display=getattr(user, "display_name", None),
        action=action,
        target_table="work_assignments",
        target_id=str(assignment.id),
        detail=(
            f"employee_id={assignment.employee_id}; work_package_id={assignment.work_package_id}; "
            f"status={assignment.status}"
        ),
    ))


def _apply_assignment(
    db: Session, user: User, assignment: WorkAssignment, body: AssignmentIn
) -> None:
    employee = _employee_in_scope(db, user, body.employee_id)
    same_employee_record = bool(assignment.id) and assignment.employee_id == body.employee_id
    closing_existing = same_employee_record and body.status in {"completed", "cancelled"}
    if employee.status != "active" and not closing_existing:
        raise HTTPException(422, "Only active employees can receive or continue an assignment")
    package = db.get(WorkPackage, body.work_package_id)
    if package is None:
        raise HTTPException(404, "Work package not found")
    visible_codes = _visible_warehouse_codes(db, user)
    if visible_codes is not None and package.warehouse_code.upper() not in visible_codes:
        raise HTTPException(403, "Work package is outside the account's warehouse scope")

    same_employer_record = (
        same_employee_record
        and assignment.employer_type == body.employer_type
        and assignment.supplier_id == body.supplier_id
    )
    if not same_employer_record:
        _validate_employer_source(employee, body.employer_type, body.supplier_id)
    _validate_assignment_dates(package, body.effective_from, body.effective_until, body.status, body.project_duration)
    require_employee_assignment_scope(
        db,
        user,
        supplier_id=body.supplier_id,
        warehouse=package.warehouse_code,
        biz_line=employee.biz_line,
    )
    if body.employer_type == "subcontractor" and body.status in {"planned", "active"}:
        supplier = db.get(Supplier, body.supplier_id)
        if supplier is None or supplier.status != "active":
            raise HTTPException(422, "The selected subcontractor is inactive or missing")
    identity_changed = bool(assignment.id) and any((
        assignment.employee_id != body.employee_id,
        assignment.work_package_id != body.work_package_id,
        assignment.employer_type != body.employer_type,
        assignment.supplier_id != body.supplier_id,
        assignment.effective_from != body.effective_from,
        assignment.effective_until != body.effective_until,
        assignment.project_duration != body.project_duration,
        float(assignment.planned_weekly_hours or 0) != body.planned_weekly_hours,
    ))
    if identity_changed:
        referenced = any((
            db.scalar(select(Timesheet.id).where(Timesheet.work_assignment_id == assignment.id).limit(1)),
            db.scalar(select(ClockEvent.id).where(ClockEvent.work_assignment_id == assignment.id).limit(1)),
            db.scalar(select(OperationLog.id).where(OperationLog.work_assignment_id == assignment.id).limit(1)),
            db.scalar(select(ContainerRecord.id).where(ContainerRecord.work_assignment_id == assignment.id).limit(1)),
            db.scalar(select(VerificationCase.id).where(VerificationCase.work_assignment_id == assignment.id).limit(1)),
        ))
        if referenced:
            raise HTTPException(409, "Employee and work package are locked after operational records reference this assignment")

    active_statuses = {"planned", "active"}
    if body.status in active_statuses:
        end_boundary = body.effective_until or date.max
        overlap_stmt = select(WorkAssignment.id).where(
            WorkAssignment.employee_id == body.employee_id,
            WorkAssignment.status.in_(active_statuses),
            WorkAssignment.effective_from <= end_boundary,
            or_(WorkAssignment.effective_until.is_(None), WorkAssignment.effective_until >= body.effective_from),
        )
        if assignment.id:
            overlap_stmt = overlap_stmt.where(WorkAssignment.id != assignment.id)
        if db.scalar(overlap_stmt.limit(1)):
            raise HTTPException(409, "This employee already has an overlapping active or planned assignment")

    data = body.model_dump()
    data["warehouse_code"] = package.warehouse_code.upper()
    for key, value in data.items():
        setattr(assignment, key, value)


@router.get("/master-data")
def get_staffing_master_data(
    user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    _authorize(user)
    rows = _assignment_rows(db, user)

    if user.role == "worker":
        return {"employees": [], "work_packages": [], "suppliers": [],
                "assignments": [_assignment_payload(*row, user) for row in rows]}

    employees = db.scalars(
        scoped_employees(select(Employee).where(Employee.status == "active"), user)
        .order_by(Employee.name)
    ).all()
    employee_map = {employee.id: employee for employee in employees}
    for _, employee, _ in rows:
        employee_map.setdefault(employee.id, employee)
    employees = sorted(employee_map.values(), key=lambda employee: employee.name.casefold())
    visible_codes = _visible_warehouse_codes(db, user)

    package_stmt = select(WorkPackage).where(WorkPackage.status.in_({"draft", "active"}))
    if visible_codes is not None:
        package_stmt = package_stmt.where(
            WorkPackage.warehouse_code.in_(visible_codes) if visible_codes else WorkPackage.id == -1
        )
    if user.role == "sup":
        package_ids = {package.id for _, _, package in rows}
        package_stmt = package_stmt.where(
            WorkPackage.id.in_(package_ids) if package_ids else WorkPackage.id == -1
        )
    packages = db.scalars(package_stmt.order_by(WorkPackage.package_no)).all()

    supplier_ids = {employee.supplier_id for employee in employees if employee.supplier_id}
    suppliers = []
    if user.role in {"admin", "hr", "mgr"} and supplier_ids:
        suppliers = db.scalars(
            select(Supplier).where(Supplier.id.in_(supplier_ids), Supplier.status == "active")
            .order_by(Supplier.name)
        ).all()

    return {
        "employees": [_employee_payload(employee) for employee in employees],
        "work_packages": [_package_payload(package) for package in packages],
        "suppliers": [{"id": supplier.id, "name": supplier.name} for supplier in suppliers],
        "assignments": [_assignment_payload(*row, user) for row in rows],
    }


@router.post("/assignments", status_code=201)
def create_assignment(
    body: AssignmentIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _authorize(user, write=True)
    assignment = WorkAssignment()
    _apply_assignment(db, user, assignment, body)
    db.add(assignment)
    _flush(db)
    _audit(db, user, "staffing.assignment.create", assignment)
    _commit(db)
    db.refresh(assignment)
    return {"id": assignment.id, "status": assignment.status}


@router.put("/assignments/{assignment_id}")
def update_assignment(
    assignment_id: int,
    body: AssignmentIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _authorize(user, write=True)
    assignment = db.get(WorkAssignment, assignment_id)
    if assignment is None:
        raise HTTPException(404, "Assignment not found")
    _employee_in_scope(db, user, assignment.employee_id)
    package = db.get(WorkPackage, assignment.work_package_id)
    if package is None:
        raise HTTPException(404, "Work package not found")
    visible_codes = _visible_warehouse_codes(db, user)
    if visible_codes is not None and package.warehouse_code.upper() not in visible_codes:
        raise HTTPException(403, "Assignment is outside the account's warehouse scope")
    _apply_assignment(db, user, assignment, body)
    _audit(db, user, "staffing.assignment.update", assignment)
    _commit(db)
    db.refresh(assignment)
    return {"id": assignment.id, "status": assignment.status}
