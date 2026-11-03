"""Scoped employee placement management for warehouse work packages."""
from __future__ import annotations

from datetime import date
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select, true
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.audit_log import AuditLog
from backend.models.clock import ClockEvent
from backend.models.container import ContainerRecord
from backend.models.domain import CustomerWarehouseLink, StaffScopeAssignment, WorkAssignment, WorkPackage
from backend.models.employee import Employee
from backend.models.finance import Customer
from backend.models.operation import OperationLog
from backend.models.supplier import Supplier
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.models.relationship_management import EntityRestriction
from backend.models.verification import VerificationCase
from backend.models.warehouse import Warehouse
from backend.services.hr_readiness import employee_assignment_readiness
from backend.services.ausbildung import assignment_check
from backend.services.access import (
    business_date,
    effective_warehouse_codes,
    require_employee_assignment_scope,
    require_roles,
    scoped_employees,
)

router = APIRouter(prefix="/api/v1/staffing", tags=["staffing"])

READ_ROLES = {"admin", "hr", "mgr", "wh", "sup", "worker", "operations_director", "regional_manager", "warehouse_manager", "team_leader"}
WRITE_ROLES = {"admin", "hr", "mgr"}
EMPLOYER_TYPES = Literal["our_company", "subcontractor"]
PROJECT_DURATIONS = Literal["ongoing", "short_term"]
ASSIGNMENT_STATUSES = Literal["planned", "active", "completed", "cancelled"]
STAFF_SCOPE_ROLES = Literal["regional_manager", "warehouse_manager", "team_leader"]
STAFF_SCOPE_TYPES = Literal["region", "customer", "warehouse", "work_package"]
STAFF_SCOPE_STATUSES = Literal["active", "ended", "cancelled"]


class StaffScopeAssignmentIn(BaseModel):
    user_id: int = Field(gt=0)
    staff_role: STAFF_SCOPE_ROLES
    scope_type: STAFF_SCOPE_TYPES
    target: str = Field(min_length=1, max_length=100)
    # only with scope_type 'customer': limit the appointment to that customer's linked warehouses in this zone
    # (Warehouse.zone) — 甲方 ∩ 片区, e.g. Amazon ∩ 鲁尔东
    region_code: Optional[str] = Field(default=None, max_length=50)
    effective_from: date
    effective_until: Optional[date] = None


class StaffScopeAssignmentStatusIn(BaseModel):
    status: STAFF_SCOPE_STATUSES
    effective_until: Optional[date] = None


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
def _visible_warehouse_codes(db: Session, user: User) -> Optional[set[str]]:
    return effective_warehouse_codes(db, user)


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


def _revoke_lost_wms_access(db: Session, employee_id: int) -> None:
    """A placement ended, was cancelled, shortened or moved: end the person's sessions in every client-warehouse WMS
    they may no longer enter (a worker's WMS access follows employee_site_codes, services/wms_sso.access_for). The
    revoke runs in the background; an unreachable WMS never blocks the change."""
    employee = db.get(Employee, employee_id)
    account = db.get(User, employee.user_id) if employee is not None and employee.user_id else None
    if account is not None:
        from backend.services.wms_sso import revoke_lost
        revoke_lost(db, account)


def _last_recorded_day(db: Session, assignment_id: int) -> Optional[date]:
    """The last work day a timesheet, clock event or operation record names this placement for."""
    return max([d for d in (
        db.scalar(select(func.max(Timesheet.work_date)).where(Timesheet.work_assignment_id == assignment_id)),
        db.scalar(select(func.max(ClockEvent.work_date)).where(ClockEvent.work_assignment_id == assignment_id)),
        db.scalar(select(func.max(OperationLog.work_date)).where(OperationLog.work_assignment_id == assignment_id)),
    ) if d], default=None)


def _closing_day(db: Session, assignment: WorkAssignment, package: WorkPackage, start: date) -> date:
    """The end date a placement gets when it is completed or cancelled without one: today (Europe/Berlin), never before
    its start, not past a work package end, and not before a day already recorded on it. Without an end date a closed
    placement would read as open-ended (the WMS push window, routers/operations._placement_windows)."""
    day = max(business_date(), start)
    if package.effective_until and package.effective_until >= start:
        day = min(day, package.effective_until)
    last_used = _last_recorded_day(db, assignment.id) if assignment.id else None
    return max(day, last_used) if last_used else day


def end_placements_at_leave(db: Session, employee_id: int, leave_date: date, actor: str = "系统任务") -> list[int]:
    """The employment ended (实施总计划 0.5, services/terminations.end_employment): every planned or active placement of
    the person ends on the last day of the employment — effective_until = leave_date (the AÜG 18-month count and the
    WMS push window stop there), an active one becomes completed. A placement that was to start only after the last
    day never begins: cancelled (its end set to its start, the earliest end the date check allows). Placements already
    ending by the last day keep their dates. No commit here; the caller ends everything in one transaction and then
    revokes the WMS sessions itself. Returns the ids changed."""
    changed = []
    for assignment in db.scalars(select(WorkAssignment).where(
            WorkAssignment.employee_id == employee_id, WorkAssignment.status.in_(("planned", "active"))).order_by(WorkAssignment.id)).all():
        before = (assignment.status, assignment.effective_until)
        if assignment.effective_from > leave_date:
            assignment.status = "cancelled"
            assignment.effective_until = assignment.effective_from
        elif assignment.effective_until is None or assignment.effective_until > leave_date:
            assignment.effective_until = leave_date
            if assignment.status == "active":
                assignment.status = "completed"
        if (assignment.status, assignment.effective_until) != before:
            changed.append(assignment.id)
            db.add(AuditLog(username="system", user_display=actor, action="staffing.assignment.end_at_leave",
                            target_table="work_assignments", target_id=str(assignment.id),
                            detail=f"employee_id={employee_id}; 离职（最后一天 {leave_date.isoformat()}）：驻场"
                                   f"{'取消（尚未开始）' if assignment.status == 'cancelled' else '结束于最后一天'}；"
                                   f"原状态 {before[0]}，原结束日 {before[1].isoformat() if before[1] else '无'}"))
    return changed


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
) -> list[str]:
    employee = _employee_in_scope(db, user, body.employee_id)
    same_employee_record = bool(assignment.id) and assignment.employee_id == body.employee_id
    closing_existing = same_employee_record and body.status in {"completed", "cancelled"}
    if employee.status != "active" and not closing_existing:
        raise HTTPException(422, "Only active employees can receive or continue an assignment")
    activating = body.status == "active" and (
        assignment.status != "active"
        or assignment.employee_id != body.employee_id
        or assignment.work_package_id != body.work_package_id
        or assignment.effective_from != body.effective_from
    )
    if activating and not closing_existing:
        readiness = employee_assignment_readiness(db, employee.id, body.effective_from)
        if not readiness["ready"]:
            raise HTTPException(422, {"message": "员工尚未满足上岗条件", "blockers": readiness["blockers"]})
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
    if body.status in {"completed", "cancelled"} and body.effective_until is None:
        body.effective_until = _closing_day(db, assignment, package, body.effective_from)
    _validate_assignment_dates(package, body.effective_from, body.effective_until, body.status, body.project_duration)
    # apprentices (BBiG): never on an AÜG work package (422); elsewhere only training-related work (warning)
    warnings = [] if closing_existing or body.status not in {"planned", "active"} else assignment_check(
        db, employee.id, package, body.effective_from, body.effective_until)
    require_employee_assignment_scope(
        db,
        user,
        supplier_id=body.supplier_id,
        warehouse=package.warehouse_code,
        biz_line=employee.biz_line,
    )
    if body.status in {"planned", "active"} and not closing_existing:
        today = business_date()
        customer_hold = db.scalar(select(EntityRestriction.id).where(
            EntityRestriction.entity_type == "customer",
            EntityRestriction.entity_id == package.customer_id,
            EntityRestriction.status == "active",
            EntityRestriction.effective_from <= today,
            EntityRestriction.expires_on >= today,
        ))
        employee_hold = db.scalar(select(EntityRestriction.id).where(
            EntityRestriction.entity_type == "employee",
            EntityRestriction.entity_id == employee.id,
            EntityRestriction.status == "active",
            EntityRestriction.effective_from <= today,
            EntityRestriction.expires_on >= today,
        ))
        supplier_hold = None
        if body.employer_type == "subcontractor":
            supplier_hold = db.scalar(select(EntityRestriction.id).where(
                EntityRestriction.entity_type == "supplier",
                EntityRestriction.entity_id == body.supplier_id,
                EntityRestriction.status == "active",
                EntityRestriction.effective_from <= today,
                EntityRestriction.expires_on >= today,
            ))
        if customer_hold or employee_hold or supplier_hold:
            raise HTTPException(409, "Active reviewed restriction prevents a new or continuing assignment; HR must clear the hold first")
    if body.employer_type == "subcontractor" and body.status in {"planned", "active"}:
        supplier = db.get(Supplier, body.supplier_id)
        if supplier is None or supplier.status != "active":
            raise HTTPException(422, "The selected subcontractor is inactive or missing")
    # Who/what/from-when is fixed once operational records point at the assignment; the end date,
    # duration and planned hours stay editable so an assignment can be ended or extended.
    identity_changed = bool(assignment.id) and any((
        assignment.employee_id != body.employee_id,
        assignment.work_package_id != body.work_package_id,
        assignment.employer_type != body.employer_type,
        assignment.supplier_id != body.supplier_id,
        assignment.effective_from != body.effective_from,
    ))
    if assignment.id and body.effective_until and body.effective_until != assignment.effective_until:
        last_used = _last_recorded_day(db, assignment.id)
        if last_used and body.effective_until < last_used:
            raise HTTPException(409, f"End date cannot be before the last recorded work day ({last_used.isoformat()})")
    if identity_changed:
        referenced = any((
            db.scalar(select(Timesheet.id).where(Timesheet.work_assignment_id == assignment.id).limit(1)),
            db.scalar(select(ClockEvent.id).where(ClockEvent.work_assignment_id == assignment.id).limit(1)),
            db.scalar(select(OperationLog.id).where(OperationLog.work_assignment_id == assignment.id).limit(1)),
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
    return warnings



SCOPE_MANAGED_ACCOUNT_ROLES = {"mgr", "wh", "regional_manager", "warehouse_manager", "team_leader"}
SCOPE_TARGET_TYPES = {
    # a regional manager may also hold one client's sites, usually limited to a region (甲方 ∩ 片区)
    "regional_manager": {"region", "customer"},
    "warehouse_manager": {"customer", "warehouse"},
    "team_leader": {"work_package"},
}
SCOPE_TARGET_COLUMNS = {
    "region": "region_code",
    "customer": "customer_id",
    "warehouse": "warehouse_code",
    "work_package": "work_package_id",
}


def _scope_authorize(user: User, *, write: bool = False) -> None:
    roles = {"admin", "hr"} if write else {"admin", "hr", "mgr", "wh", "operations_director", "regional_manager", "warehouse_manager", "team_leader"}
    require_roles(user, roles)
    if user.role in {"admin", "hr"} and getattr(user, "bound_supplier_id", None):
        raise HTTPException(403, "Supplier-scoped accounts cannot manage staff appointments")


def _scope_target_codes(db: Session, scope_type: str, target, region_code: Optional[str] = None) -> set[str]:
    """The warehouses an appointment covers (the same rule as access.warehouse_scope_query)."""
    if scope_type == "region":
        return {
            code.upper()
            for code in db.scalars(select(Warehouse.code).where(Warehouse.zone == target)).all()
        }
    if scope_type == "customer":
        stmt = select(CustomerWarehouseLink.warehouse_code).where(CustomerWarehouseLink.customer_id == target)
        if region_code is not None:  # 甲方 ∩ 片区
            stmt = stmt.join(Warehouse, Warehouse.code == CustomerWarehouseLink.warehouse_code).where(Warehouse.zone == region_code)
        return {code.upper() for code in db.scalars(stmt).all()}
    if scope_type == "warehouse":
        return {str(target).strip().upper()}
    if scope_type == "work_package":
        package = db.get(WorkPackage, target)
        return {package.warehouse_code.upper()} if package else set()
    return set()


def _scope_target_label(db: Session, assignment: StaffScopeAssignment) -> str:
    if assignment.scope_type == "region":
        return "区域 " + str(assignment.region_code)
    if assignment.scope_type == "customer":
        customer = db.get(Customer, assignment.customer_id)
        label = customer.name if customer else "客户 #" + str(assignment.customer_id)
        return label + " · 片区 " + str(assignment.region_code) if assignment.region_code else label
    if assignment.scope_type == "warehouse":
        warehouse = db.scalar(select(Warehouse).where(Warehouse.code == assignment.warehouse_code))
        return (warehouse.name + " · " + warehouse.code) if warehouse else str(assignment.warehouse_code)
    package = db.get(WorkPackage, assignment.work_package_id)
    return (package.package_no + " · " + package.name) if package else "工作包 #" + str(assignment.work_package_id)


def _scope_payload(db: Session, assignment: StaffScopeAssignment) -> dict:
    assigned_user = db.get(User, assignment.user_id)
    return {
        "id": assignment.id,
        "user_id": assignment.user_id,
        "user_name": assigned_user.display_name if assigned_user else "已停用账号",
        "user_role": assigned_user.role if assigned_user else None,
        "staff_role": assignment.staff_role,
        "scope_type": assignment.scope_type,
        "target": (
            assignment.region_code if assignment.scope_type == "region"
            else assignment.customer_id if assignment.scope_type == "customer"
            else assignment.warehouse_code if assignment.scope_type == "warehouse"
            else assignment.work_package_id
        ),
        "region_code": assignment.region_code if assignment.scope_type == "customer" else None,
        "target_label": _scope_target_label(db, assignment),
        "effective_from": assignment.effective_from,
        "effective_until": assignment.effective_until,
        "status": assignment.status,
    }


def _scope_write_target(db: Session, user: User, body: StaffScopeAssignmentIn) -> tuple[dict, set[str]]:
    if body.scope_type not in SCOPE_TARGET_TYPES[body.staff_role]:
        raise HTTPException(422, "This appointment role cannot use the selected scope type")
    if body.effective_until and body.effective_until < body.effective_from:
        raise HTTPException(422, "Appointment end date must be on or after its start date")
    region_limit = (body.region_code or "").strip() or None
    if region_limit and body.scope_type != "customer":
        raise HTTPException(422, "只有按甲方任命时才能再限定一个片区（甲方 ∩ 片区）")
    target_value = body.target.strip()
    target_fields = {
        "region_code": None,
        "customer_id": None,
        "warehouse_code": None,
        "work_package_id": None,
    }
    if body.scope_type == "region":
        region = target_value
        codes = _scope_target_codes(db, "region", region)
        if not codes:
            raise HTTPException(422, "The selected region has no warehouses")
        target_fields["region_code"] = region
    elif body.scope_type == "customer":
        try:
            customer_id = int(target_value)
        except ValueError as exc:
            raise HTTPException(422, "Customer target must be a numeric id") from exc
        customer = db.get(Customer, customer_id)
        if customer is None:
            raise HTTPException(404, "Customer not found")
        if region_limit:
            codes = _scope_target_codes(db, "customer", customer_id, region_limit)
            if not codes:
                raise HTTPException(422, f"这个甲方在片区「{region_limit}」没有关联仓库：请先在「客户合同与工作包 › ① 甲方 × 仓库」关联，"
                                         "或检查仓库的片区")
            target_fields["region_code"] = region_limit
        else:
            codes = _scope_target_codes(db, "customer", customer_id)
            if not codes:
                raise HTTPException(422, "Customer is not linked to a warehouse")
        target_fields["customer_id"] = customer_id
    elif body.scope_type == "warehouse":
        warehouse_code = target_value.upper()
        warehouse = db.scalar(select(Warehouse).where(Warehouse.code == warehouse_code))
        if warehouse is None:
            raise HTTPException(404, "Warehouse not found")
        codes = {warehouse_code}
        target_fields["warehouse_code"] = warehouse_code
    else:
        try:
            package_id = int(target_value)
        except ValueError as exc:
            raise HTTPException(422, "Work package target must be a numeric id") from exc
        package = db.get(WorkPackage, package_id)
        if package is None:
            raise HTTPException(404, "Work package not found")
        codes = {package.warehouse_code.upper()}
        target_fields["work_package_id"] = package_id

    visible = effective_warehouse_codes(db, user)
    if visible is not None and (not codes or not codes.issubset(visible)):
        raise HTTPException(403, "Appointment target is outside the account's warehouse scope")
    return target_fields, codes


def _scope_duplicate(
    db: Session,
    *,
    user_id: int,
    staff_role: str,
    scope_type: str,
    target_value,
    start: date,
    end: Optional[date],
    exclude_id: Optional[int] = None,
    region_code: Optional[str] = None,
) -> bool:
    target_column = getattr(StaffScopeAssignment, SCOPE_TARGET_COLUMNS[scope_type])
    end_boundary = end or date.max
    # a customer appointment limited to a region is its own target (Amazon ∩ 鲁尔东 ≠ Amazon ∩ 南部 ≠ all of Amazon)
    same_region = (StaffScopeAssignment.region_code.is_(None) if region_code is None
                   else StaffScopeAssignment.region_code == region_code) if scope_type == "customer" else true()
    stmt = select(StaffScopeAssignment.id).where(
        StaffScopeAssignment.user_id == user_id,
        StaffScopeAssignment.staff_role == staff_role,
        StaffScopeAssignment.scope_type == scope_type,
        target_column == target_value,
        same_region,
        StaffScopeAssignment.status == "active",
        StaffScopeAssignment.effective_from <= end_boundary,
        or_(
            StaffScopeAssignment.effective_until.is_(None),
            StaffScopeAssignment.effective_until >= start,
        ),
    )
    if exclude_id:
        stmt = stmt.where(StaffScopeAssignment.id != exclude_id)
    return db.scalar(stmt.limit(1)) is not None


def _audit_scope(db: Session, user: User, action: str, assignment: StaffScopeAssignment) -> None:
    db.add(AuditLog(
        username=getattr(user, "username", "") or "",
        user_display=getattr(user, "display_name", None),
        action=action,
        target_table="staff_scope_assignments",
        target_id=str(assignment.id),
        detail=(
            f"user_id={assignment.user_id}; staff_role={assignment.staff_role}; "
            f"scope_type={assignment.scope_type}; status={assignment.status}"
            + (f"; region_code={assignment.region_code}" if assignment.scope_type == "customer" and assignment.region_code else "")
        ),
    ))


@router.get("/scope-master-data")
def get_staff_scope_master_data(
    user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    _scope_authorize(user)
    visible = effective_warehouse_codes(db, user)
    scope_stmt = select(StaffScopeAssignment).order_by(
        StaffScopeAssignment.effective_from.desc(), StaffScopeAssignment.id.desc()
    )
    if user.role in {"mgr", "wh"}:
        scope_stmt = scope_stmt.where(StaffScopeAssignment.user_id == user.id)
    assignments = db.scalars(scope_stmt).all()
    if visible is not None and user.role not in {"mgr", "wh"}:
        assignments = [
            item for item in assignments
            if (codes := _scope_target_codes(
                db,
                item.scope_type,
                item.region_code if item.scope_type == "region"
                else item.customer_id if item.scope_type == "customer"
                else item.warehouse_code if item.scope_type == "warehouse"
                else item.work_package_id,
                item.region_code if item.scope_type == "customer" else None,
            )) and codes.issubset(visible)
        ]

    if user.role in {"admin", "hr"}:
        staff_users = db.scalars(
            select(User).where(User.is_active.is_(True), User.role.in_(SCOPE_MANAGED_ACCOUNT_ROLES))
            .order_by(User.display_name)
        ).all()
        users_payload = [
            {"id": item.id, "display_name": item.display_name, "role": item.role}
            for item in staff_users
        ]
    else:
        users_payload = []

    warehouse_stmt = select(Warehouse).order_by(Warehouse.name)
    if visible is not None:
        warehouse_stmt = warehouse_stmt.where(
            Warehouse.code.in_(visible) if visible else Warehouse.id == -1
        )
    warehouses = db.scalars(warehouse_stmt).all()
    codes = {item.code.upper() for item in warehouses}

    link_stmt = select(CustomerWarehouseLink).where(CustomerWarehouseLink.warehouse_code.in_(codes))
    links = db.scalars(link_stmt).all() if codes else []
    customer_ids = {item.customer_id for item in links}
    customers = db.scalars(
        select(Customer).where(Customer.id.in_(customer_ids)).order_by(Customer.name)
    ).all() if customer_ids else []

    package_stmt = select(WorkPackage).order_by(WorkPackage.package_no)
    if visible is not None:
        package_stmt = package_stmt.where(
            WorkPackage.warehouse_code.in_(visible) if visible else WorkPackage.id == -1
        )
    packages = db.scalars(package_stmt).all()

    zones = sorted({item.zone for item in warehouses if item.zone})
    zone_of = {item.code.upper(): item.zone for item in warehouses}
    customer_zones: dict[int, set[str]] = {}
    for link in links:
        if zone_of.get(link.warehouse_code.upper()):
            customer_zones.setdefault(link.customer_id, set()).add(zone_of[link.warehouse_code.upper()])
    return {
        "staff_users": users_payload,
        "warehouses": [{"code": item.code, "name": item.name, "zone": item.zone} for item in warehouses],
        # zones: the regions this customer's linked sites are in (the choices for 甲方 ∩ 片区)
        "customers": [{"id": item.id, "name": item.name, "zones": sorted(customer_zones.get(item.id, ()))} for item in customers],
        "work_packages": [
            {"id": item.id, "package_no": item.package_no, "name": item.name, "warehouse_code": item.warehouse_code}
            for item in packages
        ],
        "regions": [{"code": zone, "name": zone} for zone in zones],
        "assignments": [_scope_payload(db, item) for item in assignments],
        "can_manage": user.role in {"admin", "hr"},
    }


@router.post("/scope-assignments", status_code=201)
def create_staff_scope_assignment(
    body: StaffScopeAssignmentIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _scope_authorize(user, write=True)
    assigned_user = db.get(User, body.user_id)
    if assigned_user is None or not assigned_user.is_active or assigned_user.role not in SCOPE_MANAGED_ACCOUNT_ROLES:
        raise HTTPException(422, "Select an active management account")
    compatible_roles = {
        "regional_manager": {"mgr", "regional_manager"},
        "warehouse_manager": {"wh", "warehouse_manager"},
        "team_leader": {"wh", "team_leader"},
    }
    if assigned_user.role not in compatible_roles[body.staff_role]:
        raise HTTPException(422, "Appointment role must match the account's management role")
    target_fields, _ = _scope_write_target(db, user, body)
    target_value = target_fields[SCOPE_TARGET_COLUMNS[body.scope_type]]
    if _scope_duplicate(
        db, user_id=body.user_id, staff_role=body.staff_role, scope_type=body.scope_type,
        target_value=target_value, start=body.effective_from, end=body.effective_until,
        region_code=target_fields["region_code"],
    ):
        raise HTTPException(409, "An overlapping active appointment already exists")
    assignment = StaffScopeAssignment(
        user_id=body.user_id,
        staff_role=body.staff_role,
        scope_type=body.scope_type,
        **target_fields,
        effective_from=body.effective_from,
        effective_until=body.effective_until,
        status="active",
        granted_by_user_id=user.id,
    )
    db.add(assignment)
    _flush(db)
    _audit_scope(db, user, "staffing.scope.create", assignment)
    _commit(db)
    db.refresh(assignment)
    from backend.services.wms_sso import revoke_lost
    revoke_lost(db, db.get(User, assignment.user_id))  # a narrower scope ends client-WMS access it no longer covers
    return _scope_payload(db, assignment)


@router.put("/scope-assignments/{assignment_id}")
def update_staff_scope_assignment(
    assignment_id: int,
    body: StaffScopeAssignmentStatusIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _scope_authorize(user, write=True)
    assignment = db.get(StaffScopeAssignment, assignment_id)
    if assignment is None:
        raise HTTPException(404, "Appointment not found")
    visible = effective_warehouse_codes(db, user)
    target_value = getattr(assignment, SCOPE_TARGET_COLUMNS[assignment.scope_type])
    region_limit = assignment.region_code if assignment.scope_type == "customer" else None
    target_codes = _scope_target_codes(db, assignment.scope_type, target_value, region_limit)
    if visible is not None and (not target_codes or not target_codes.issubset(visible)):
        raise HTTPException(403, "Appointment is outside the account's warehouse scope")
    if body.status in {"ended", "cancelled"} and body.effective_until is None:
        raise HTTPException(422, "An end date is required to close an appointment")
    if body.effective_until and body.effective_until < assignment.effective_from:
        raise HTTPException(422, "Appointment end date must be on or after its start date")
    if body.status == "ended" and body.effective_until and body.effective_until > business_date():
        raise HTTPException(422, "An ended appointment cannot have a future end date")
    if body.status == "active" and _scope_duplicate(
        db, user_id=assignment.user_id, staff_role=assignment.staff_role,
        scope_type=assignment.scope_type, target_value=target_value,
        start=assignment.effective_from, end=body.effective_until, exclude_id=assignment.id,
        region_code=region_limit,
    ):
        raise HTTPException(409, "An overlapping active appointment already exists")
    assignment.status = body.status
    assignment.effective_until = body.effective_until
    _audit_scope(db, user, "staffing.scope.update", assignment)
    _commit(db)
    db.refresh(assignment)
    from backend.services.wms_sso import revoke_lost
    revoke_lost(db, db.get(User, assignment.user_id))  # a narrower scope ends client-WMS access it no longer covers
    return _scope_payload(db, assignment)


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
    warnings = _apply_assignment(db, user, assignment, body)
    db.add(assignment)
    _flush(db)
    _audit(db, user, "staffing.assignment.create", assignment)
    _commit(db)
    db.refresh(assignment)
    return {"id": assignment.id, "status": assignment.status, "warnings": warnings}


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
    warnings = _apply_assignment(db, user, assignment, body)
    _audit(db, user, "staffing.assignment.update", assignment)
    _commit(db)
    db.refresh(assignment)
    _revoke_lost_wms_access(db, assignment.employee_id)
    return {"id": assignment.id, "status": assignment.status, "warnings": warnings}