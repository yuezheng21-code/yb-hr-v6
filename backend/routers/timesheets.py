"""
渊博579 HR V7 — Timesheets Router
/api/v1/timesheets
"""
from __future__ import annotations
from datetime import datetime, date
from typing import Optional, List
from fastapi import APIRouter, Depends, HTTPException, Query, Body, Header
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session
from sqlalchemy import select, func
import csv, io, re
from backend.database import get_db
from backend.models.timesheet import Timesheet
from backend.models.employee import Employee
from backend.models.user import User
from backend.models.verification import VerificationCase
from backend.schemas.timesheet import TimesheetCreate, TimesheetUpdate, TimesheetOut, TimesheetRejectIn
from backend.middleware.auth import get_current_user
from backend.services.settlement_calc import calc_settlement, calc_shift_bonus_rate, compute_hours
from backend.services.idempotency import existing_response, record_response
from backend.services.sequence import next_sequence_no, make_prefix
from backend.services.compliance import ARBZG
from backend.services.access import (effective_warehouse_codes, require_employee_access,
                                     require_employee_assignment_scope, require_permission,
                                     scoped_employee_related, scoped_employees)
from backend.services.verification_cases import (
    ensure_timesheet_verification_cases,
    fully_confirmed_reference_ids,
    timesheet_verification_kinds,
    timesheet_tripartite_verified_condition,
)

router = APIRouter(prefix="/api/v1/timesheets", tags=["timesheets"])


def _next_ts_no(db: Session) -> str:
    return next_sequence_no(db, Timesheet, Timesheet.ts_no, make_prefix("TS"))


def _apply_row_filter(stmt, user: User, db: Session):
    """Scope rows by both employee ownership and the row's actual warehouse."""
    stmt = scoped_employee_related(stmt, user, Timesheet.employee_id)
    visible = effective_warehouse_codes(db, user)
    if visible is not None:
        stmt = stmt.where(
            Timesheet.warehouse_code.in_(visible) if visible else Timesheet.id == -1
        )
    return stmt


def _get_scoped_timesheet(db: Session, ts_id: int, user: User) -> Timesheet:
    require_permission(user, "employees.read")
    ts = db.scalar(_apply_row_filter(select(Timesheet).where(Timesheet.id == ts_id), user, db))
    if ts is None:
        raise HTTPException(404, "Timesheet not found")
    return ts


def _compute_and_set_amounts(ts: Timesheet, emp: Employee, is_holiday: bool = False) -> None:
    """Recalculate hours and amounts for a timesheet row."""
    if ts.start_time and ts.end_time:
        computed_hours = compute_hours(ts.start_time, ts.end_time, ts.break_minutes)
        if ts.hours == 0.0:
            ts.hours = computed_hours

    shift_bonus_rate = calc_shift_bonus_rate(
        ts.work_date,
        ts.start_time or "08:00",
        ts.end_time or "16:00",
        is_holiday=is_holiday,
    )

    amounts = calc_settlement(
        settlement_type=ts.settlement_type,
        hours=ts.hours,
        base_rate=ts.base_rate,
        kpi_ratio=ts.kpi_ratio,
        pieces=ts.pieces,
        piece_rate=ts.piece_rate,
        shift_bonus_rate=shift_bonus_rate,
    )
    for k, v in amounts.items():
        setattr(ts, k, v)


def _timesheet_fully_confirmed(db: Session, ts: Timesheet) -> bool:
    return ts.id in fully_confirmed_reference_ids(
        db, "timesheet", {ts.id: timesheet_verification_kinds(ts)}
    )


@router.get("", response_model=list[TimesheetOut])
def list_timesheets(
    status: Optional[str] = Query(None),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    warehouse_code: Optional[str] = Query(None),
    employee_id: Optional[int] = Query(None),
    biz_line: Optional[str] = Query(None),
    skip: int = 0, limit: int = 200,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_permission(user, "employees.read")
    stmt = select(Timesheet).order_by(Timesheet.work_date.desc(), Timesheet.id.desc())
    stmt = _apply_row_filter(stmt, user, db)
    if status:
        stmt = stmt.where(Timesheet.approval_status == status)
    if date_from:
        stmt = stmt.where(Timesheet.work_date >= date_from)
    if date_to:
        stmt = stmt.where(Timesheet.work_date <= date_to)
    if warehouse_code:
        stmt = stmt.where(Timesheet.warehouse_code == warehouse_code)
    if employee_id:
        stmt = stmt.where(Timesheet.employee_id == employee_id)
    if biz_line:
        stmt = stmt.where(Timesheet.biz_line == biz_line)
    return db.scalars(stmt.offset(skip).limit(limit)).all()


@router.post("", response_model=TimesheetOut, status_code=201)
def create_timesheet(
    body: TimesheetCreate,
    idempotency_key: Optional[str] = Header(None, alias="X-Idempotency-Key"),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role not in {"admin", "hr", "wh", "mgr"}:
        raise HTTPException(403, "Forbidden")

    emp = require_employee_access(db, body.employee_id, user)
    warehouse_code = body.warehouse_code or emp.primary_warehouse
    require_employee_assignment_scope(
        db, user, supplier_id=emp.supplier_id, warehouse=warehouse_code, biz_line=emp.biz_line
    )
    payload = body.model_dump(mode="json")
    previous = existing_response(db, user.username, "timesheets.create", idempotency_key, payload)
    if previous is not None:
        return previous

    data = body.model_dump()
    data["warehouse_code"] = warehouse_code
    effective_rate = data.pop("base_rate", 0.0) or (emp.hourly_rate or 0.0)
    ts = Timesheet(
        **data,
        ts_no=_next_ts_no(db),
        emp_no=emp.emp_no,
        emp_name=emp.name,
        emp_grade=emp.grade,
        source_type=emp.source_type,
        supplier_id=emp.supplier_id,
        biz_line=emp.biz_line,
        base_rate=effective_rate,
        approval_status="draft",
    )
    _compute_and_set_amounts(ts, emp)
    db.add(ts)
    db.flush()
    response = TimesheetOut.model_validate(ts, from_attributes=True).model_dump(mode="json")
    record_response(db, user.username, "timesheets.create", idempotency_key, payload, response)
    db.commit()
    return response


@router.post("/batch", status_code=201)
def batch_create_timesheets(
    items: List[TimesheetCreate] = Body(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role not in {"admin", "hr"}:
        raise HTTPException(403, "Forbidden")
    created = []
    for body in items:
        try:
            emp = require_employee_access(db, body.employee_id, user)
        except HTTPException:
            continue
        bdata = body.model_dump()
        warehouse_code = body.warehouse_code or emp.primary_warehouse
        try:
            require_employee_assignment_scope(
                db, user, supplier_id=emp.supplier_id, warehouse=warehouse_code, biz_line=emp.biz_line
            )
        except HTTPException:
            continue
        bdata["warehouse_code"] = warehouse_code
        b_rate = bdata.pop("base_rate", 0.0) or (emp.hourly_rate or 0.0)
        ts = Timesheet(
            **bdata,
            ts_no=_next_ts_no(db),
            emp_no=emp.emp_no,
            emp_name=emp.name,
            emp_grade=emp.grade,
            source_type=emp.source_type,
            supplier_id=emp.supplier_id,
            biz_line=emp.biz_line,
            base_rate=b_rate,
            approval_status="draft",
        )
        _compute_and_set_amounts(ts, emp)
        db.add(ts)
        created.append(ts)
    db.commit()
    return {"created": len(created)}


@router.post("/batch-approve")
def batch_approve(
    ids: List[int] = Body(..., embed=True),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role not in {"admin", "wh", "fin", "mgr"}:
        raise HTTPException(403, "Forbidden")
    require_permission(user, "employees.read")
    count = 0
    blocked_unverified = 0
    verification_cases_created = 0
    stmt = _apply_row_filter(select(Timesheet).where(Timesheet.id.in_(ids or [-1])), user, db)
    for ts in db.scalars(stmt).all():
        now = datetime.utcnow()
        if ts.approval_status == "wh_pending" and user.role in {"admin", "wh", "mgr"}:
            ts.approval_status = "fin_pending"
            ts.wh_approver = user.display_name
            ts.wh_approved_at = now
            count += 1
        elif ts.approval_status == "fin_pending" and user.role in {"admin", "fin"}:
            verification_cases_created += ensure_timesheet_verification_cases(db, ts, created_by=user.id)
            if not _timesheet_fully_confirmed(db, ts):
                blocked_unverified += 1
                continue
            ts.approval_status = "booked"
            ts.fin_approver = user.display_name
            ts.fin_approved_at = now
            count += 1
    db.commit()
    return {"approved": count, "blocked_unverified": blocked_unverified,
            "verification_cases_created": verification_cases_created}


@router.get("/zeitkonto-summary")
def zeitkonto_summary(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    Compute Zeitkonto balance per employee from booked timesheets.
    Returns ArbZG compliance summary: plus_hours (overtime above 8h/day),
    minus_hours, daily_max, over10_days.
    """
    if user.role not in {"admin", "hr", "mgr", "wh", "fin"}:
        raise HTTPException(403, "Forbidden")
    require_permission(user, "employees.read")

    visible_warehouses = effective_warehouse_codes(db, user)
    stmt = (
        select(
            Employee.id.label("employee_id"),
            Employee.name.label("employee_name"),
            Employee.grade,
            Employee.biz_line,
            Employee.primary_warehouse.label("warehouse_code"),
            func.coalesce(func.sum(Timesheet.hours), 0).label("total_hours"),
            func.coalesce(func.max(Timesheet.hours), 0).label("daily_max"),
            func.count(Timesheet.id).label("shift_count"),
        )
        .outerjoin(
            Timesheet,
            (Timesheet.employee_id == Employee.id)
            & (Timesheet.approval_status == "booked")
            & timesheet_tripartite_verified_condition()
            & (
                Timesheet.warehouse_code.in_(visible_warehouses)
                if visible_warehouses is not None
                else True
            ),
        )
        .where(Employee.status == "active")
        .group_by(Employee.id, Employee.name, Employee.grade, Employee.biz_line, Employee.primary_warehouse)
        .order_by(Employee.name)
    )

    stmt = scoped_employees(stmt, user)

    rows = db.execute(stmt).mappings().all()

    standard_daily = ARBZG["daily_soft_limit"]   # 8h — standard shift hours
    hard_daily_limit = ARBZG["daily_hard_limit"]  # 10h — ArbZG §3 absolute maximum

    result = []
    for r in rows:
        total_hours = float(r["total_hours"] or 0)
        shift_count = int(r["shift_count"] or 0)
        daily_max = float(r["daily_max"] or 0)
        plus_hours = max(0, round(total_hours - shift_count * standard_daily, 1)) if shift_count > 0 else 0
        minus_hours = max(0, round(shift_count * standard_daily - total_hours, 1)) if shift_count > 0 and total_hours < shift_count * standard_daily else 0
        over10_days = 1 if daily_max > hard_daily_limit else 0

        result.append({
            "employee_id": r["employee_id"],
            "employee_name": r["employee_name"],
            "grade": r["grade"],
            "biz_line": r["biz_line"],
            "warehouse_code": r["warehouse_code"] or "",
            "plus_hours": plus_hours,
            "minus_hours": minus_hours,
            "daily_max": daily_max,
            "over10_days": over10_days,
        })

    return result


@router.get("/export")
def export_timesheets(
    status: Optional[str] = Query(None),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    warehouse_code: Optional[str] = Query(None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Export timesheets as CSV. Accessible by admin/hr/fin."""
    if user.role not in {"admin", "hr", "fin"}:
        raise HTTPException(403, "Forbidden")
    require_permission(user, "employees.read")

    stmt = select(Timesheet).order_by(Timesheet.work_date.desc())
    stmt = _apply_row_filter(stmt, user, db)
    if status:
        stmt = stmt.where(Timesheet.approval_status == status)
    if date_from:
        stmt = stmt.where(Timesheet.work_date >= date_from)
    if date_to:
        stmt = stmt.where(Timesheet.work_date <= date_to)
    if warehouse_code:
        stmt = stmt.where(Timesheet.warehouse_code == warehouse_code)

    rows = db.scalars(stmt.limit(5000)).all()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["ts_no", "emp_no", "emp_name", "work_date", "warehouse_code",
                     "settlement_type", "hours", "base_rate", "amount_bonus",
                     "amount_total", "approval_status", "biz_line", "source_type"])
    for r in rows:
        writer.writerow([r.ts_no, r.emp_no, r.emp_name, r.work_date, r.warehouse_code,
                         r.settlement_type, r.hours, r.base_rate, r.amount_bonus,
                         r.amount_total, r.approval_status, r.biz_line, r.source_type])

    output.seek(0)
    # Build a safe filename using only alphanumeric chars and hyphens to prevent header injection
    def _sanitize_filename(s: str) -> str:
        return re.sub(r"[^a-zA-Z0-9\-]", "", (s or "all"))[:20]
    filename = f"timesheets_{_sanitize_filename(date_from)}_{_sanitize_filename(date_to)}.csv"
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'}
    )


@router.get("/{ts_id}", response_model=TimesheetOut)
def get_timesheet(ts_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _get_scoped_timesheet(db, ts_id, user)


@router.put("/{ts_id}", response_model=TimesheetOut)
def update_timesheet(
    ts_id: int, body: TimesheetUpdate,
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    if user.role not in {"admin", "hr", "wh", "mgr"}:
        raise HTTPException(403, "Forbidden")
    ts = _get_scoped_timesheet(db, ts_id, user)
    if ts.approval_status not in {"draft", "rejected"}:
        raise HTTPException(400, "Only draft/rejected timesheets can be edited")
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(ts, k, v)
    emp = db.get(Employee, ts.employee_id)
    if emp:
        _compute_and_set_amounts(ts, emp)
    ts.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(ts)
    return ts


@router.put("/{ts_id}/submit", response_model=TimesheetOut)
def submit_timesheet(
    ts_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Submit a draft timesheet for warehouse approval."""
    if user.role not in {"admin", "hr", "wh", "mgr"}:
        raise HTTPException(403, "Only admin, hr, wh, and mgr roles can submit timesheets")
    ts = _get_scoped_timesheet(db, ts_id, user)
    if ts.approval_status not in {"draft", "rejected"}:
        raise HTTPException(400, "Only draft or rejected timesheets can be submitted")
    was_rejected = ts.approval_status == "rejected"
    ensure_timesheet_verification_cases(db, ts, created_by=user.id, force_revision=was_rejected)
    ts.approval_status = "wh_pending"
    ts.reject_reason = None
    ts.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(ts)
    return ts


@router.put("/{ts_id}/approve", response_model=TimesheetOut)
def approve_timesheet(
    ts_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    Approval flow: wh_pending → wh approves → fin_pending → fin approves → booked
    wh role: approves wh_pending
    fin role: approves fin_pending
    admin: can approve any step
    """
    ts = _get_scoped_timesheet(db, ts_id, user)

    now = datetime.utcnow()
    if ts.approval_status == "wh_pending":
        if user.role not in {"admin", "wh", "mgr"}:
            raise HTTPException(403, "Only warehouse manager can approve at this step")
        ts.approval_status = "fin_pending"
        ts.wh_approver = user.display_name
        ts.wh_approved_at = now
    elif ts.approval_status == "fin_pending":
        if user.role not in {"admin", "fin"}:
            raise HTTPException(403, "Only finance can approve at this step")
        verification_cases_created = ensure_timesheet_verification_cases(db, ts, created_by=user.id)
        if not _timesheet_fully_confirmed(db, ts):
            if verification_cases_created:
                db.commit()
            raise HTTPException(409, "工人、甲方、公司三方核验尚未全部确认，完成核验后才能入账")
        ts.approval_status = "booked"
        ts.fin_approver = user.display_name
        ts.fin_approved_at = now
    elif ts.approval_status == "draft":
        raise HTTPException(409, "请先提交工时记录；需要完成工人、甲方、公司三方核验后才能入账")
    else:
        raise HTTPException(400, f"Cannot approve from status '{ts.approval_status}'")

    ts.updated_at = now
    db.commit()
    db.refresh(ts)
    return ts


@router.put("/{ts_id}/reject", response_model=TimesheetOut)
def reject_timesheet(
    ts_id: int, body: TimesheetRejectIn,
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    ts = _get_scoped_timesheet(db, ts_id, user)
    if ts.approval_status not in {"wh_pending", "fin_pending"}:
        raise HTTPException(400, "Can only reject pending timesheets")
    if user.role not in {"admin", "wh", "fin", "mgr"}:
        raise HTTPException(403, "Forbidden")
    ts.approval_status = "rejected"
    ts.reject_reason = body.reason
    ts.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(ts)
    return ts
