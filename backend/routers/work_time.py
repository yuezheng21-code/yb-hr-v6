"""
Employee access to their own working-time records and the monthly statements
(Arbeitszeitnachweis) they confirm or dispute.

/api/v1/work-time/my/...        the logged-in employee's own data (EuGH C-55/18: "zugänglich")
/api/v1/work-time/statements    HR overview, issuing and dispute handling
"""
from __future__ import annotations

import csv
import io
from datetime import date, datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.audit_log import AuditLog
from backend.models.clock import ClockEvent
from backend.models.employee import Employee
from backend.models.personnel import FileBlob
from backend.models.time_audit import WorkTimeStatement
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.services import login_guard
from backend.services.access import business_date, require_permission, scoped_employees
from backend.services.file_store import file_response
from backend.services.time_statements import issue_period, statement_dict

router = APIRouter(prefix="/api/v1/work-time", tags=["work time"])

ISSUE_ROLES = {"admin", "hr"}
STATUS_LABELS_DE = {"draft": "Entwurf", "wh_pending": "Prüfung Lager", "fin_pending": "Prüfung Lohnbüro",
                    "booked": "Freigegeben", "rejected": "Abgelehnt"}


def _own_employee(db: Session, user: User) -> Employee:
    employee = db.scalar(select(Employee).where(Employee.user_id == user.id))
    if employee is None:
        raise HTTPException(404, "账号未关联员工档案")
    return employee


def _range(date_from: Optional[date], date_to: Optional[date]) -> tuple[date, date]:
    end = date_to or business_date()
    start = date_from or end.replace(day=1)
    if start > end:
        raise HTTPException(400, "开始日期晚于结束日期")
    if (end - start).days > 400:
        raise HTTPException(400, "查询范围最长 400 天")
    return start, end


def _my_rows(db: Session, employee_id: int, start: date, end: date):
    timesheets = db.scalars(select(Timesheet).where(
        Timesheet.employee_id == employee_id, Timesheet.work_date >= start, Timesheet.work_date <= end)
        .order_by(Timesheet.work_date, Timesheet.start_time, Timesheet.id)).all()
    punches = db.scalars(select(ClockEvent).where(
        ClockEvent.voided_at.is_(None), ClockEvent.employee_id == employee_id,
        ClockEvent.work_date >= start, ClockEvent.work_date <= end)
        .order_by(ClockEvent.work_date, ClockEvent.order_key, ClockEvent.id)).all()
    return timesheets, punches


@router.get("/my/records")
def my_records(date_from: Optional[date] = Query(None), date_to: Optional[date] = Query(None),
               user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """All of the caller's own shifts and clock bookings in a period (default: current month)."""
    employee = _own_employee(db, user)
    start, end = _range(date_from, date_to)
    timesheets, punches = _my_rows(db, employee.id, start, end)
    # "recorded by" is a login name for some ways of recording (a correction keeps who asked or approved): the
    # worker reads the person's name, not a login (patrol 2026-11-20)
    logins = {e.recorded_by for e in punches if e.recorded_by}
    names = dict(db.execute(select(User.username, User.display_name).where(User.username.in_(logins))).all()) if logins else {}
    return {
        "employee": {"emp_no": employee.emp_no, "name": employee.name},
        "date_from": start.isoformat(), "date_to": end.isoformat(),
        "total_hours": round(sum(float(t.hours or 0) for t in timesheets if t.approval_status != "rejected"), 2),
        "timesheets": [{"id": t.id, "ts_no": t.ts_no, "work_date": t.work_date.isoformat(),
                        "warehouse_code": t.warehouse_code, "start_time": t.start_time, "end_time": t.end_time,
                        "break_minutes": t.break_minutes, "hours": t.hours, "approval_status": t.approval_status,
                        "reject_reason": t.reject_reason} for t in timesheets],
        "clock_events": [{"id": e.id, "work_date": e.work_date.isoformat(), "clock_type": e.clock_type,
                          "clock_time": e.clock_time, "warehouse_code": e.warehouse_code,
                          # how it was recorded, so the worker sees bookings made for them (组长代打 / 平板)
                          "clock_method": e.clock_method, "recorded_by": names.get(e.recorded_by) or e.recorded_by} for e in punches],
    }


@router.get("/my/records.csv")
def my_records_csv(date_from: Optional[date] = Query(None), date_to: Optional[date] = Query(None),
                   user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """CSV export of the caller's own records (German column names, Excel-compatible)."""
    employee = _own_employee(db, user)
    start, end = _range(date_from, date_to)
    timesheets, punches = _my_rows(db, employee.id, start, end)
    buf = io.StringIO()
    buf.write("﻿")
    writer = csv.writer(buf, delimiter=";")
    writer.writerow(["Art", "Datum", "Lager", "Beginn / Buchung", "Ende", "Pause (min)", "Stunden", "Status", "Beleg"])
    for t in timesheets:
        writer.writerow(["Arbeitszeit", t.work_date.isoformat(), t.warehouse_code, t.start_time or "", t.end_time or "",
                         t.break_minutes or 0, f"{float(t.hours or 0):.2f}".replace(".", ","),
                         STATUS_LABELS_DE.get(t.approval_status, t.approval_status), t.ts_no])
    for e in punches:
        writer.writerow(["Kommen" if e.clock_type == "in" else "Gehen", e.work_date.isoformat(), e.warehouse_code or "",
                         e.clock_time, "", "", "", "", ""])
    name = f"Arbeitszeiten_{employee.emp_no}_{start:%Y%m%d}-{end:%Y%m%d}.csv"
    return Response(buf.getvalue().encode("utf-8"), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "private, no-store"})


@router.get("/my/statements")
def my_statements(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    employee = _own_employee(db, user)
    rows = db.scalars(select(WorkTimeStatement).where(WorkTimeStatement.employee_id == employee.id)
                      .order_by(WorkTimeStatement.period.desc(), WorkTimeStatement.revision.desc()).limit(60)).all()
    return [statement_dict(s) for s in rows]


# ── HR side ────────────────────────────────────────────────────────────────

class IssueIn(BaseModel):
    period: str = Field(..., pattern=r"^\d{4}-\d{2}$")
    employee_ids: Optional[list[int]] = None


@router.get("/statements")
def list_statements(period: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}$"), status: Optional[str] = Query(None),
                    include_superseded: bool = False,
                    user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    require_permission(user, "employees.read")
    stmt = scoped_employees(select(WorkTimeStatement, Employee).join(Employee, Employee.id == WorkTimeStatement.employee_id), user)
    if period:
        stmt = stmt.where(WorkTimeStatement.period == period)
    if status:
        stmt = stmt.where(WorkTimeStatement.status == status)
    elif not include_superseded:
        stmt = stmt.where(WorkTimeStatement.status != "superseded")
    rows = db.execute(stmt.order_by(WorkTimeStatement.period.desc(), Employee.emp_no).limit(5000)).all()
    return [statement_dict(s, e) for s, e in rows]


@router.post("/statements/generate")
def generate_statements(body: IssueIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Issue statements for a month; unchanged ones are kept, changed ones get a new revision."""
    if user.role not in ISSUE_ROLES:
        raise HTTPException(403, "Forbidden")
    current = business_date().strftime("%Y-%m")
    if body.period > current:
        raise HTTPException(400, "不能为未来月份出具工时单")
    if body.period == current and not body.employee_ids:
        # A running month is allowed (e.g. at termination) but only for named employees.
        raise HTTPException(400, "本月尚未结束；如需提前出具（例如离职），请指定员工")
    ids = None
    if body.employee_ids is not None:
        ids = list(db.scalars(scoped_employees(select(Employee.id).where(Employee.id.in_(body.employee_ids or [-1])), user)))
    return issue_period(db, body.period, user.display_name or user.username, ids)


def _statement_for(db: Session, statement_id: int, user: User, *, owner_only: bool = False):
    statement = db.get(WorkTimeStatement, statement_id)
    if statement is None:
        raise HTTPException(404, "工时单不存在")
    employee = db.get(Employee, statement.employee_id)
    is_owner = employee is not None and employee.user_id == user.id
    if owner_only:
        if not is_owner:
            raise HTTPException(403, "只有员工本人可以确认或提出异议")
    elif not is_owner:
        require_permission(user, "employees.read")
        if db.scalar(scoped_employees(select(Employee.id).where(Employee.id == statement.employee_id), user)) is None:
            raise HTTPException(404, "工时单不存在")
    return statement, employee


@router.get("/statements/{statement_id}")
def get_statement(statement_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    statement, employee = _statement_for(db, statement_id, user)
    return statement_dict(statement, employee, include_lines=True)


@router.get("/statements/{statement_id}/pdf")
def statement_pdf(statement_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    statement, _ = _statement_for(db, statement_id, user)
    blob = db.get(FileBlob, statement.file_id) if statement.file_id else None
    if blob is None:
        raise HTTPException(404, "PDF 不存在")
    return file_response(blob, inline=True)


def _audit(db: Session, user: User, statement: WorkTimeStatement, action: str, note: Optional[str]) -> None:
    db.add(AuditLog(username=user.username, user_display=user.display_name, action=f"time_statement_{action}",
                    target_table="work_time_statements", target_id=str(statement.id),
                    detail=f"{statement.statement_no} v{statement.revision} pdf={statement.pdf_sha256} {note or ''}".strip()))


class NoteIn(BaseModel):
    note: str = Field(..., min_length=3, max_length=2000)


@router.post("/statements/{statement_id}/confirm")
def confirm_statement(statement_id: int, request: Request, user: User = Depends(get_current_user),
                      db: Session = Depends(get_db)):
    statement, _ = _statement_for(db, statement_id, user, owner_only=True)
    if statement.status != "issued":
        raise HTTPException(409, "该工时单当前不能确认（已处理或已有新版本）")
    statement.status, statement.worker_action_at = "confirmed", datetime.utcnow()
    statement.worker_ip = login_guard.client_ip(request)[:64]
    _audit(db, user, statement, "confirmed", None)
    db.commit()
    return statement_dict(statement)


@router.post("/statements/{statement_id}/dispute")
def dispute_statement(statement_id: int, body: NoteIn, request: Request, user: User = Depends(get_current_user),
                      db: Session = Depends(get_db)):
    statement, _ = _statement_for(db, statement_id, user, owner_only=True)
    if statement.status != "issued":
        raise HTTPException(409, "该工时单当前不能提出异议（已处理或已有新版本）")
    statement.status, statement.worker_action_at = "disputed", datetime.utcnow()
    statement.worker_note = body.note.strip()
    statement.worker_ip = login_guard.client_ip(request)[:64]
    _audit(db, user, statement, "disputed", body.note.strip())
    db.commit()
    return statement_dict(statement)


@router.post("/statements/{statement_id}/resolve")
def resolve_statement(statement_id: int, body: NoteIn, user: User = Depends(get_current_user),
                      db: Session = Depends(get_db)):
    """HR answers a dispute without changing the records; the employee decides again.
    If records were corrected, issue the month again instead (a new revision supersedes this one)."""
    if user.role not in ISSUE_ROLES:
        raise HTTPException(403, "Forbidden")
    statement, _ = _statement_for(db, statement_id, user)
    if statement.status != "disputed":
        raise HTTPException(409, "只有提出异议的工时单需要处理")
    statement.status = "issued"
    statement.resolved_by, statement.resolution_note = user.display_name or user.username, body.note.strip()
    _audit(db, user, statement, "resolved", body.note.strip())
    db.commit()
    return statement_dict(statement)
