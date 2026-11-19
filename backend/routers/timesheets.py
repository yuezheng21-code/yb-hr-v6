"""
渊博579 HR V7 — Timesheets Router
/api/v1/timesheets
"""
from __future__ import annotations
from datetime import datetime, date, timedelta
from typing import Optional, List
from fastapi import APIRouter, Depends, HTTPException, Query, Body, Header
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session
from pydantic import BaseModel
from sqlalchemy import select, func
import csv, io, json, os, re
from backend.database import get_db
from backend.models.timesheet import Timesheet
from backend.models.employee import Employee
from backend.models.personnel import EmployeeContract
from backend.models.hr_management import TimeAccountEntry
from backend.models.user import User
from backend.models.verification import VerificationCase
from backend.schemas.timesheet import TimesheetCreate, TimesheetUpdate, TimesheetOut, TimesheetRejectIn
from backend.middleware.auth import get_current_user
from backend.services import payroll_cycle
from backend.services.settlement_calc import calc_settlement, calc_shift_bonus_rate, compute_hours
from backend.services.bonus_audit import bonus_difference_rows
from backend.services.clock_drafts import SegmentInfo, segment_info
from backend.services.shifts import spans_clock_change
from backend.services.idempotency import existing_response, record_response
from backend.services.sequence import next_sequence_no, make_prefix
from backend.services import settings_store
from backend.services.compliance import ARBZG
from backend.services.labor_law import arbzg_violations, enforce_arbzg, is_public_holiday, minimum_wage_floor
from backend.services.access import (effective_warehouse_codes, require_employee_access,
                                     require_employee_assignment_scope, require_permission,
                                     scoped_employee_related, scoped_employees, business_date)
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
    stmt = scoped_employee_related(stmt, user, Timesheet.employee_id, Timesheet.warehouse_code)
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


def _compute_and_set_amounts(ts: Timesheet, emp: Employee, is_holiday: bool = False, keep_hours: bool = False,
                             start_day: int = 0, start_fold: int = 0, end_fold: int = 0) -> None:
    """Recalculate hours (when they are 0, unless ``keep_hours``: a draft from the punches has counted them already — a segment
    the break consumed whole really has none) and amounts for a timesheet row. ``start_day`` is 1 for a segment that begins
    after midnight of its work date (clock_drafts.segment_info): on the night of a clock change its hours and its bonus
    rate are counted from the day after; ``start_fold`` / ``end_fold`` are 1 when it began / ended in the second pass of the
    repeated October hour."""
    if ts.start_time and ts.end_time and not keep_hours:
        computed_hours = compute_hours(ts.start_time, ts.end_time, ts.break_minutes, getattr(ts, "work_date", None), start_day, start_fold, end_fold)
        if ts.hours == 0.0:
            ts.hours = computed_hours

    shift_bonus_rate = calc_shift_bonus_rate(
        ts.work_date,
        ts.start_time or "08:00",
        ts.end_time or "16:00",
        is_holiday=is_holiday or is_public_holiday(ts.work_date),
        start_day=start_day,
        start_fold=start_fold,
        end_fold=end_fold,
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


def _refresh_clock_amounts(db: Session, ts: Timesheet) -> None:
    """A clock draft that is submitted (or sent again) is counted under the rules of NOW: the night / weekend bonus of a draft saved
    under an earlier reading (F-28: the weekday of a segment after midnight; the weights on the nights of a clock change) is
    corrected here, since the page has no way to save a draft again. The hours are kept as they were counted."""
    if ts.origin != "clock" or not ts.start_time or not ts.end_time:
        return
    emp = db.get(Employee, ts.employee_id)
    if emp is None:
        return
    info = segment_info(db, ts, ts.start_time)
    _compute_and_set_amounts(ts, emp, keep_hours=True, start_day=info.day, start_fold=info.start_fold, end_fold=info.end_fold)


def _check_statutory(db: Session, ts: Timesheet, ack_reason: Optional[str]) -> None:
    """MiLoG floor for own employees' hourly rates and ArbZG limits for every recorded shift."""
    if ts.source_type == "own" and ts.settlement_type in {"hourly", "hourly_kpi"}:
        floor = minimum_wage_floor(db, ts.work_date, ts.employee_id)
        if float(ts.base_rate or 0) < floor:
            raise HTTPException(400, f"{ts.work_date} 适用的最低工资为 €{floor:.2f}/h，时薪 €{float(ts.base_rate or 0):.2f} 不合规")
    violations = arbzg_violations(db, employee_id=ts.employee_id, work_date=ts.work_date, start_time=ts.start_time,
                                  end_time=ts.end_time, hours=ts.hours, break_minutes=ts.break_minutes,
                                  exclude_id=ts.id)
    ts.arbzg_flags = enforce_arbzg(violations, ack_reason)
    ts.arbzg_ack_reason = (ack_reason or "").strip()[:500] or None if ts.arbzg_flags else None


def _timesheet_fully_confirmed(db: Session, ts: Timesheet) -> bool:
    return ts.id in fully_confirmed_reference_ids(
        db, "timesheet", {ts.id: timesheet_verification_kinds(ts)}
    )


@router.get("/bonus-differences")
def bonus_differences_list(
    date_from: Optional[date] = Query(None), date_to: Optional[date] = Query(None),
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    """F-28: saved clock drafts whose night / weekend bonus differs from what the rules give now (see services/bonus_audit.py).
    Read-only; at most 92 days at a time (default: the last 92 days)."""
    require_permission(user, "employees.read")
    if user.role not in {"admin", "hr", "fin"}:
        raise HTTPException(403, "Forbidden")
    base = _apply_row_filter(select(Timesheet), user, db)
    try:
        return bonus_difference_rows(db, base, date_from, date_to)
    except ValueError as error:
        raise HTTPException(400, str(error))


@router.get("", response_model=list[TimesheetOut])
def list_timesheets(
    status: Optional[str] = Query(None),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    warehouse_code: Optional[str] = Query(None),
    employee_id: Optional[int] = Query(None),
    biz_line: Optional[str] = Query(None),
    skip: int = Query(0, ge=0), limit: int = Query(200, ge=1, le=5000),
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


class FromClockIn(BaseModel):
    date_from: date
    date_to: date


@router.post("/from-clock")
def drafts_from_clock(body: FromClockIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Create draft timesheets from complete clock-in/out days (employees in the caller's scope)."""
    if user.role not in {"admin", "hr", "wh", "mgr"}:
        raise HTTPException(403, "Forbidden")
    if body.date_to < body.date_from or (body.date_to - body.date_from).days > 62:
        raise HTTPException(400, "日期范围无效（最长 62 天）")
    if body.date_to >= business_date():
        raise HTTPException(400, "只能为已结束的日期生成（截至昨天）")
    from backend.services.clock_drafts import draft_from_clock
    ids = list(db.scalars(scoped_employees(select(Employee.id), user)).all())
    return draft_from_clock(db, body.date_from, body.date_to, employee_ids=ids, actor=user.username)


@router.get("/audit/verify")
def verify_time_journal(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Recompute the working-time journal hash chain and compare every record with its last entry."""
    if user.role not in {"admin", "hr", "fin"}:
        raise HTTPException(403, "Forbidden")
    from backend.services.time_anchor import verify_anchors
    from backend.services.time_audit import verify_chain
    result = verify_chain(db)
    result["anchors_missing"] = verify_anchors(db)
    result["ok"] = result["ok"] and not result["anchors_missing"]
    return result


@router.get("/audit/anchors")
def list_time_anchors(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Daily external anchors of the journal head (RFC 3161 timestamp / e-mail)."""
    if user.role not in {"admin", "hr", "fin"}:
        raise HTTPException(403, "Forbidden")
    from backend.models.time_audit import TimeAuditAnchor
    from backend.services.time_anchor import anchor_dict
    rows = db.scalars(select(TimeAuditAnchor).order_by(TimeAuditAnchor.anchor_date.desc()).limit(400)).all()
    return {"configured": {"tsa": bool(os.getenv("TSA_URL")), "email": bool(os.getenv("ANCHOR_EMAIL_TO"))},
            "anchors": [anchor_dict(a) for a in rows]}


@router.post("/audit/anchors")
def create_time_anchor(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Anchor the current journal head now (new anchor if the head moved since the last one)."""
    if user.role != "admin":
        raise HTTPException(403, "Forbidden")
    from backend.services.time_anchor import anchor_dict, create_anchor
    return anchor_dict(create_anchor(db, manual=True))


@router.get("/audit/anchors/{anchor_id}/token")
def download_time_anchor_token(anchor_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """RFC 3161 reply (.tsr) for offline verification with `openssl ts -verify`."""
    if user.role not in {"admin", "hr", "fin"}:
        raise HTTPException(403, "Forbidden")
    import base64
    from backend.models.time_audit import TimeAuditAnchor
    anchor = db.get(TimeAuditAnchor, anchor_id)
    if anchor is None or not anchor.tsa_token:
        raise HTTPException(404, "No timestamp token for this anchor")
    name = f"journal-{anchor.anchor_date:%Y%m%d}-{anchor.head_hash[:12]}.tsr"
    return StreamingResponse(io.BytesIO(base64.b64decode(anchor.tsa_token)), media_type="application/timestamp-reply",
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/{ts_id}/history")
def timesheet_history(ts_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Who changed what and when (from the append-only journal)."""
    _get_scoped_timesheet(db, ts_id, user)
    from backend.services.time_audit import history
    return history(db, "timesheet", ts_id)


# R3-M4: the 0.1b 工时缺失 rows (booked piece / container rows without clocked hours get no floor) need their hours
# entered, and a booked row cannot be edited (update_timesheet) or sent back (reject_timesheet). HR and the site leads
# correct its clock times here; its pieces and amounts stay as booked.
HOURS_CORRECTION_ROLES = frozenset({"admin", "hr", "warehouse_manager", "team_leader", "wh", "mgr"})
from pydantic import Field  # noqa: E402 — kept next to the correction endpoint


class HoursCorrectionIn(BaseModel):
    start_time: str = Field(..., pattern=r"^\d{2}:\d{2}$")
    end_time: str = Field(..., pattern=r"^\d{2}:\d{2}$")
    break_minutes: int = Field(0, ge=0, le=720)
    reason: str = Field(..., min_length=2, max_length=300)
    arbzg_ack_reason: Optional[str] = Field(None, max_length=500)


@router.post("/{ts_id}/correct-hours", response_model=TimesheetOut)
def correct_booked_hours(ts_id: int, body: HoursCorrectionIn, user: User = Depends(get_current_user),
                         db: Session = Depends(get_db)):
    """更正已入账计件 / 卸柜行的上下班时间和休息（R3-M4，0.1b「工时缺失」的补录入口）：HR 和现场负责人（驻仓经理、组长），
    必须写原因。只改开始、结束、休息，工时按它们重算；件数和金额不变。只限还没发工资的行（没有 paid_period、没有付款记录、
    不在已签发的工资条上）。不能更正自己的行（四眼）。改动写审计和工时日志，并给这一行开一版新的工时核验，本人可以在
    「我的工时」确认或提异议。违反 ArbZG 的照样记录（这是实际干的活），原因进合规清单。"""
    from backend.models.audit_log import AuditLog
    from backend.models.finance import Payslip
    from backend.models.pay_gate import PayItem
    from backend.services import pay_gate
    if user.role not in HOURS_CORRECTION_ROLES:
        raise HTTPException(403, "只有 HR 和现场负责人（驻仓经理、组长）可以更正工时")
    ts = _get_scoped_timesheet(db, ts_id, user)
    if ts.approval_status != "booked" or (ts.settlement_type or "hourly") not in ("piece", "container"):
        raise HTTPException(409, "这里只更正已入账的计件 / 卸柜行的上下班时间；草稿和被拒的直接编辑，按小时计薪的行按原来的流程更正")
    emp = db.get(Employee, ts.employee_id)
    if emp is not None and emp.user_id is not None and emp.user_id == user.id:
        raise HTTPException(403, "这是你自己的工时行，不能由你更正（四眼），请另一位 HR 或现场负责人处理")
    issued = any(ts.id in {int(i) for i in json.loads(raw or "[]")} for raw in db.scalars(select(Payslip.timesheet_ids).where(
        Payslip.employee_id == ts.employee_id, Payslip.status != "draft", Payslip.timesheet_ids.is_not(None))).all())
    parts = [k for k in pay_gate.paid_parts(db, [ts.employee_id]) if k[0] == ts.id]
    if ts.paid_period or issued or parts or db.scalar(select(PayItem.id).where(PayItem.timesheet_id == ts.id).limit(1)):
        raise HTTPException(409, f"{ts.ts_no} 已经发过工资（{ts.paid_period or '已签发的工资条 / 付款记录'}），工时不能再改：差额走工资更正")
    start, end, brk = body.start_time, body.end_time, int(body.break_minutes)
    if (ts.start_time, ts.end_time, int(ts.break_minutes or 0)) == (start, end, brk):
        raise HTTPException(400, "上下班时间和休息都没有变")
    hours = compute_hours(start, end, brk, ts.work_date)
    if hours <= 0:
        raise HTTPException(400, "按这个上下班时间和休息算出来没有工时：请检查时间")
    before = f"{ts.start_time or '—'}–{ts.end_time or '—'}，休息 {int(ts.break_minutes or 0)} 分钟，{float(ts.hours or 0):g} h"
    violations = arbzg_violations(db, employee_id=ts.employee_id, work_date=ts.work_date, start_time=start, end_time=end,
                                  hours=hours, break_minutes=brk, exclude_id=ts.id)
    ack = (body.arbzg_ack_reason or "").strip() or body.reason.strip()
    ts.start_time, ts.end_time, ts.break_minutes, ts.hours = start, end, brk, hours
    ts.arbzg_flags = enforce_arbzg(violations, ack)
    ts.arbzg_ack_reason = ack[:500] if ts.arbzg_flags else ts.arbzg_ack_reason
    ts.updated_at = datetime.utcnow()
    # the worker confirms or disputes the corrected time (a new revision of the row's time case; its pieces are unchanged)
    revisions = ensure_timesheet_verification_cases(db, ts, created_by=user.id)
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="timesheet_hours_correction",
                    target_table="timesheets", target_id=str(ts.id),
                    detail=(f"{ts.ts_no} {ts.emp_name}（{ts.emp_no}）{ts.work_date}：{before} → {start}–{end}，休息 {brk} 分钟，"
                            f"{hours:g} h；件数和金额不变；新核验 {revisions} 条；原因：{body.reason.strip()}")[:500]))
    db.commit()
    db.refresh(ts)
    return ts


@router.get("/arbzg-findings")
def arbzg_findings(
    date_from: Optional[date] = Query(None), date_to: Optional[date] = Query(None),
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    """Timesheets saved with ArbZG findings (compliance follow-up list)."""
    require_permission(user, "employees.read")
    stmt = _apply_row_filter(select(Timesheet).where(Timesheet.arbzg_flags.is_not(None)), user, db)
    if date_from:
        stmt = stmt.where(Timesheet.work_date >= date_from)
    if date_to:
        stmt = stmt.where(Timesheet.work_date <= date_to)
    rows = db.scalars(stmt.order_by(Timesheet.work_date.desc()).limit(2000)).all()
    return [{"id": t.id, "ts_no": t.ts_no, "emp_no": t.emp_no, "emp_name": t.emp_name, "warehouse_code": t.warehouse_code,
             "work_date": t.work_date.isoformat(), "start_time": t.start_time, "end_time": t.end_time, "hours": t.hours,
             "findings": json.loads(t.arbzg_flags or "[]"), "ack_reason": t.arbzg_ack_reason} for t in rows]


OVERTIME_ANALYSIS_ROLES = {"admin", "hr", "fin", "mgr", "wh", "operations_director", "regional_manager", "warehouse_manager",
                           "ceo", "chair"}


@router.get("/overtime-analysis")
def overtime_analysis(
    date_from: Optional[date] = Query(None), date_to: Optional[date] = Query(None),
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    """超时分析 (services/overtime_analysis): long days by site, weekday, customer and person over a period (default: the
    last 13 weeks, at most a year), from the recorded working time of the caller's sites."""
    from backend.services import overtime_analysis as analysis
    if user.role not in OVERTIME_ANALYSIS_ROLES:
        raise HTTPException(403, "无权查看超时分析")
    start, end = analysis.default_range(business_date())
    date_from, date_to = date_from or start, date_to or end
    if date_from > date_to or (date_to - date_from).days > 366:
        raise HTTPException(400, "日期范围无效（最多一年）")
    stmt = _apply_row_filter(select(Timesheet).where(
        Timesheet.work_date >= date_from, Timesheet.work_date <= date_to, Timesheet.approval_status != "rejected"), user, db)
    return analysis.analyse(db, db.scalars(stmt).all(), date_from, date_to, daily_limit=float(ARBZG["daily_hard_limit"]))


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
    ack_reason = data.pop("arbzg_ack_reason", None)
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
    _check_statutory(db, ts, ack_reason)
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
    skipped: list[dict] = []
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
        b_ack = bdata.pop("arbzg_ack_reason", None)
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
        try:
            _check_statutory(db, ts, b_ack)
        except HTTPException as exc:
            detail = exc.detail.get("message") if isinstance(exc.detail, dict) else exc.detail
            skipped.append({"employee_id": body.employee_id, "work_date": body.work_date.isoformat(), "reason": detail})
            continue
        db.add(ts)
        db.flush()  # later rows of the same batch see this shift in the ArbZG check
        created.append(ts)
    db.commit()
    return {"created": len(created), "skipped": skipped}


def _four_eyes_violation(db: Session, ts: Timesheet, user: User) -> Optional[str]:
    """Separation of duties for approvals (GoBD / evidential value): nobody approves hours they
    entered themselves or their own hours, and the two approval levels are different people."""
    from backend.models.time_audit import TimeRecordAudit
    from backend.services import settings_store
    if not settings_store.get("timesheet_four_eyes"):
        return None
    employee = db.get(Employee, ts.employee_id)
    if employee is not None and employee.user_id == user.id:
        return "不能审批自己的工时"
    creator = db.scalar(select(TimeRecordAudit.actor).where(
        TimeRecordAudit.record_type == "timesheet", TimeRecordAudit.record_id == ts.id,
        TimeRecordAudit.action == "create").order_by(TimeRecordAudit.id).limit(1))
    if creator and creator == user.username:
        return "录入人不能审批自己录入的工时（四眼原则）"
    if ts.approval_status == "fin_pending" and ts.wh_approver and ts.wh_approver == user.display_name:
        return "仓库审批与财务审批须由不同人员完成（四眼原则）"
    return None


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
    blocked_four_eyes = 0
    for ts in db.scalars(stmt).all():
        now = datetime.utcnow()
        if ts.approval_status in {"wh_pending", "fin_pending"} and _four_eyes_violation(db, ts, user):
            blocked_four_eyes += 1
            continue
        if ts.approval_status == "wh_pending" and user.role in {"admin", "wh", "mgr"}:
            ts.approval_status = "fin_pending"
            ts.wh_approver = user.display_name
            ts.wh_approved_at = now
            count += 1
        elif ts.approval_status == "fin_pending" and user.role in {"admin", "fin"}:
            # Client confirmation cases are maintained for settlement; they do not block
            # employer approval of hours for the company's own payroll.
            verification_cases_created += ensure_timesheet_verification_cases(db, ts, created_by=user.id)
            ts.approval_status = "booked"
            ts.fin_approver = user.display_name
            ts.fin_approved_at = now
            count += 1
    db.commit()
    return {"approved": count, "blocked_unverified": blocked_unverified, "blocked_four_eyes": blocked_four_eyes,
            "verification_cases_created": verification_cases_created}


@router.get("/zeitkonto-summary")
def zeitkonto_summary(
    year: Optional[int] = Query(None, ge=2000, le=2100),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    Contract-based Zeitkonto for employer-approved hours.
    Customer-side verification is a separate settlement workflow and does not gate payroll hours.
    """
    require_permission(user, "hr.time.read")
    selected_year = year or business_date().year
    period_start = date(selected_year, 1, 1)
    period_end = date(selected_year + 1, 1, 1)
    today = business_date()
    query_end = min(period_end, today + timedelta(days=1))

    employee_stmt = select(Employee).where(
        Employee.status == "active",
        Employee.source_type == "own",
    ).order_by(Employee.name, Employee.id)
    employees = db.scalars(scoped_employees(employee_stmt, user)).all()
    employee_ids = [employee.id for employee in employees]
    if not employee_ids:
        return []

    visible_warehouses = effective_warehouse_codes(db, user)
    daily_stmt = select(
        Timesheet.employee_id,
        Timesheet.work_date,
        func.sum(Timesheet.hours),
    ).where(
        Timesheet.employee_id.in_(employee_ids),
        Timesheet.approval_status == "booked",
        Timesheet.work_date >= period_start,
        Timesheet.work_date < query_end,
    )
    if visible_warehouses is not None:
        daily_stmt = daily_stmt.where(Timesheet.warehouse_code.in_(visible_warehouses))
    daily_rows = db.execute(
        daily_stmt.group_by(Timesheet.employee_id, Timesheet.work_date)
                  .order_by(Timesheet.employee_id, Timesheet.work_date)
    ).all()
    hours_by_employee = {}
    for employee_id, work_date, hours in daily_rows:
        hours_by_employee.setdefault(employee_id, []).append((work_date, float(hours or 0)))

    contracts = db.scalars(select(EmployeeContract).where(
        EmployeeContract.employee_id.in_(employee_ids),
        EmployeeContract.status.in_(["active", "amended", "ended"]),
        EmployeeContract.start_date < query_end,
        (EmployeeContract.end_date.is_(None) | (EmployeeContract.end_date >= period_start)),
    ).order_by(EmployeeContract.employee_id, EmployeeContract.start_date.desc(), EmployeeContract.id.desc())).all()
    contracts_by_employee = {}
    for contract in contracts:
        contracts_by_employee.setdefault(contract.employee_id, []).append(contract)

    adjustments = db.scalars(select(TimeAccountEntry).where(
        TimeAccountEntry.employee_id.in_(employee_ids),
        TimeAccountEntry.status == "approved",
        TimeAccountEntry.entry_date >= period_start,
        TimeAccountEntry.entry_date < query_end,
    )).all()
    adjustment_by_employee = {}
    for entry in adjustments:
        adjustment_by_employee[entry.employee_id] = adjustment_by_employee.get(entry.employee_id, 0.0) + float(entry.hours_delta or 0)

    hard_daily_limit = float(ARBZG["daily_hard_limit"])
    limit_plus = float(settings_store.get("zeitkonto_max_positive") or 0)
    limit_minus = float(settings_store.get("zeitkonto_max_negative") or 0)
    result = []
    for employee in employees:
        days = hours_by_employee.get(employee.id, [])
        contract_rows = contracts_by_employee.get(employee.id, [])
        total_hours = sum(hours for _, hours in days)
        contract_target = 0.0
        daily_balance = 0.0
        daily_max = max((hours for _, hours in days), default=0.0)
        over10_days = sum(1 for _, hours in days if hours > hard_daily_limit)
        needs_contract_review = False

        for work_date, hours in days:
            contract = next((
                row for row in contract_rows
                if row.start_date <= work_date and (row.end_date is None or row.end_date >= work_date)
            ), None)
            if contract is None or not contract.weekly_hours:
                needs_contract_review = True
                continue
            workdays = max(1, min(6, int(contract.workdays_per_week or 5)))
            daily_target = float(contract.weekly_hours) / workdays
            contract_target += daily_target
            daily_balance += hours - daily_target

        approved_adjustments = adjustment_by_employee.get(employee.id, 0.0)
        balance = daily_balance + approved_adjustments
        source = "contracted_hours" if contract_target > 0 else "manual_only"
        if payroll_cycle.is_salaried(employee):
            # Salaried staff: the monthly payroll close posts Ist − Soll into the account itself, so the
            # balance is the ledger — adding the daily comparison again would count every hour twice.
            balance = payroll_cycle.balance(db, employee.id, query_end - timedelta(days=1))
            source, needs_contract_review = "payroll_ledger", False
        if source == "manual_only":
            needs_contract_review = True
        # one verdict for every page that shows the account (系统设置 zeitkonto_max_positive / _negative, § 3 ArbZG)
        if over10_days:
            zk_status, zk_label = "arbzg", f"{over10_days} 天超过 {hard_daily_limit:g} 小时（§ 3 ArbZG）"
        elif limit_plus and balance > limit_plus:
            zk_status, zk_label = "over", f"超过时间账户上限 +{limit_plus:g} h，安排补休"
        elif limit_minus and balance < limit_minus:
            zk_status, zk_label = "minus", f"低于时间账户下限 {limit_minus:g} h"
        elif limit_plus and balance > limit_plus * 0.75:
            zk_status, zk_label = "warn", f"接近上限（+{limit_plus:g} h），开始安排补休"
        else:
            zk_status, zk_label = "ok", "合规"
        result.append({
            "limit_plus": limit_plus, "limit_minus": limit_minus, "daily_hard_limit": hard_daily_limit,
            "zk_status": zk_status, "zk_label": zk_label,
            "employee_id": employee.id,
            "employee_name": employee.name,
            "grade": employee.grade,
            "biz_line": employee.biz_line,
            "source_type": employee.source_type,
            "warehouse_code": employee.primary_warehouse or "",
            "period_year": selected_year,
            "total_hours": round(total_hours, 2),
            "contract_target_hours": round(contract_target, 2),
            "approved_adjustment_hours": round(approved_adjustments, 2),
            "time_account_balance": round(balance, 2),
            "plus_hours": round(max(0.0, balance), 2),
            "minus_hours": round(max(0.0, -balance), 2),
            "daily_max": round(daily_max, 2),
            "over10_days": over10_days,
            "booked_days": len(days),
            "balance_source": source,
            "needs_contract_review": needs_contract_review,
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
    # one edit of a row at a time: two saves that change different fields (start / break) would each recount the hours from the
    # row as they read it and leave hours that match neither (and a journal that reports a change made behind the system's back)
    db.execute(select(Timesheet.id).where(Timesheet.id == ts_id).with_for_update())
    ts = _get_scoped_timesheet(db, ts_id, user)
    if ts.approval_status not in {"draft", "rejected"}:
        raise HTTPException(400, "Only draft/rejected timesheets can be edited")
    changes = body.model_dump(exclude_unset=True)
    ack_reason = changes.pop("arbzg_ack_reason", None)
    was = (ts.start_time, ts.end_time, int(ts.break_minutes or 0), float(ts.hours or 0))
    for k, v in changes.items():
        setattr(ts, k, v)
    touches_times = bool({"start_time", "end_time", "break_minutes"} & changes.keys())
    # F-23 / F-28: a draft from the punches: did its segment begin after midnight of the work date (the hours on the night of a
    # clock change and the weekday of the weekend bonus depend on it)
    start_day, start_fold, end_fold = segment_info(db, ts, was[0]) if ts.origin == "clock" else SegmentInfo()
    delta_rule = False
    if "hours" not in changes and touches_times:
        if (ts.start_time, ts.end_time) == was[:2] and was[3] > 0 and spans_clock_change(ts.work_date):
            # only the break changed on a shift that may cross a clock change: the hours were counted in the time that
            # really passed (a draft from the punches), so they move by the difference of the break — recomputed from start and
            # end on the wall clock they would be an hour off. A change of start or end is recomputed below, in real time
            # from the day the segment began on.
            ts.hours = round(max(0.0, was[3] + (was[2] - int(ts.break_minutes or 0)) / 60), 2)
            delta_rule = True   # a result of 0.0 is a segment the break consumed whole, not the signal to count it again
        else:
            ts.hours = 0.0  # recomputed from the new clock times below
    emp = db.get(Employee, ts.employee_id)
    if emp:
        # a draft's hours were counted from the punches (a segment the break consumed whole has none): an edit that touches
        # neither its times nor its break (notes, rate…) leaves them, instead of counting them again from start and end
        keep = ts.origin == "clock" and "hours" not in changes and (not touches_times or delta_rule)
        _compute_and_set_amounts(ts, emp, keep_hours=keep, start_day=start_day, start_fold=start_fold, end_fold=end_fold)
    _check_statutory(db, ts, ack_reason or ts.arbzg_ack_reason)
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
    # the same row lock as an edit: submit recounts the bonus of a clock draft from the row it reads, so it must not read the
    # row while an edit of it is still open (it would write amounts of the old start next to the hours of the new one)
    db.execute(select(Timesheet.id).where(Timesheet.id == ts_id).with_for_update())
    ts = _get_scoped_timesheet(db, ts_id, user)
    if ts.approval_status not in {"draft", "rejected"}:
        raise HTTPException(400, "Only draft or rejected timesheets can be submitted")
    was_rejected = ts.approval_status == "rejected"
    _refresh_clock_amounts(db, ts)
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
    fin role: approves fin_pending and books employer-approved payable hours
    customer-side verification remains a separate settlement gate
    admin: can approve any step
    """
    ts = _get_scoped_timesheet(db, ts_id, user)
    if ts.approval_status in {"wh_pending", "fin_pending"}:
        violation = _four_eyes_violation(db, ts, user)
        if violation:
            raise HTTPException(403, violation)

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
        ensure_timesheet_verification_cases(db, ts, created_by=user.id)
        # Payroll depends on employer approval. Client confirmation is enforced only by
        # customer settlement queries, so a late client response cannot hold wages.
        ts.approval_status = "booked"
        ts.fin_approver = user.display_name
        ts.fin_approved_at = now
    elif ts.approval_status == "draft":
        raise HTTPException(409, "请先提交工时记录并完成公司内部审批")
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
