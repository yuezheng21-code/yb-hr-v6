"""Live work: site managers create and assign jobs, workers start / pause / finish them on their
phone, the live board shows job progress against the time limit (never individual progress)."""
from __future__ import annotations

import secrets
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.clock import ClockEvent
from backend.models.employee import Employee
from backend.models.operation import OperationType
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.models.work_job import WorkJob, WorkJobMember, WorkSession
from backend.routers.clock import OPERATIONAL_TIMEZONE, _assigned_warehouse_codes, _open_previous_day_in, _resolve_employee
from backend.services.access import effective_warehouse_codes, require_warehouse_scope
from backend.services.work_jobs import (PAUSE_REASONS, end_open_sessions, job_view, open_sessions, refresh_status,
                                        to_decimal, utcnow, worked_hours)

router = APIRouter(prefix="/api/v1/work-jobs", tags=["live work"])

DISPATCH_ROLES = {"admin", "hr", "mgr", "wh", "warehouse_manager", "team_leader", "operations_director", "regional_manager"}
BOARD_ROLES = DISPATCH_ROLES | {"ceo", "chair", "fin"}


def _actor(user: User) -> str:
    return user.display_name or user.username


def _dispatcher(user: User) -> None:
    if user.role not in DISPATCH_ROLES:
        raise HTTPException(403, "只有驻仓经理、组长及授权管理人员可以派工")


def _job(db: Session, job_id: int, lock: bool = False) -> WorkJob:
    stmt = select(WorkJob).where(WorkJob.id == job_id)
    job = db.scalar(stmt.with_for_update() if lock else stmt)
    if job is None:
        raise HTTPException(404, "作业任务不存在")
    return job


def _employees_for(db: Session, warehouse_code: str, ids: list[int]) -> list[Employee]:
    people = db.scalars(select(Employee).where(Employee.id.in_(ids or [-1]), Employee.status == "active")).all()
    if len(people) != len(set(ids)):
        raise HTTPException(404, "有员工不存在或已停用")
    for e in people:
        if warehouse_code not in _assigned_warehouse_codes(e):
            raise HTTPException(400, f"{e.name} 未分配到仓库 {warehouse_code}")
    return list(people)


def _assign(db: Session, job: WorkJob, people: list[Employee], by: Optional[str]) -> None:
    have = {m.employee_id for m in db.scalars(select(WorkJobMember).where(WorkJobMember.job_id == job.id)).all()}
    for e in people:
        if e.id not in have:
            db.add(WorkJobMember(job_id=job.id, employee_id=e.id, assigned_by=by))


# ── managers ────────────────────────────────────────────────────────────────

@router.get("/people")
def site_people(warehouse_code: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Who can be assigned at this site: name and number only (dispatchers need no personnel data)."""
    _dispatcher(user)
    code = require_warehouse_scope(db, user, warehouse_code)
    return [{"id": e.id, "name": e.name, "emp_no": e.emp_no, "source_type": e.source_type}
            for e in db.scalars(select(Employee).where(Employee.status == "active").order_by(Employee.name)).all()
            if code in _assigned_warehouse_codes(e)]


class JobIn(BaseModel):
    warehouse_code: str = Field(min_length=1, max_length=10)
    operation_type_id: Optional[int] = None
    title: str = Field(default="", max_length=160)
    reference_no: Optional[str] = Field(default=None, max_length=120)
    client: Optional[str] = Field(default=None, max_length=100)
    planned_qty: Optional[float] = Field(default=None, gt=0, le=10_000_000)
    unit: str = Field(default="", max_length=20)
    sla_minutes: Optional[int] = Field(default=None, gt=0, le=7 * 24 * 60)
    due_at: Optional[datetime] = None
    self_pick: bool = True
    employee_ids: list[int] = []


@router.post("", status_code=201)
def create_job(body: JobIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _dispatcher(user)
    code = require_warehouse_scope(db, user, body.warehouse_code)
    op = db.get(OperationType, body.operation_type_id) if body.operation_type_id else None
    if body.operation_type_id and (op is None or not op.is_active):
        raise HTTPException(400, "作业类型不存在或已停用")
    if op and op.warehouse_code and op.warehouse_code.strip().upper() != code:
        raise HTTPException(400, "作业类型不属于所选仓库")
    title = body.title.strip() or (f"{op.name} {body.reference_no or ''}".strip() if op else "")
    if not title:
        raise HTTPException(400, "请填写任务名称或选择作业类型")
    due = None
    if body.due_at:  # a time without zone is warehouse local time; stored as UTC
        local = body.due_at if body.due_at.tzinfo else body.due_at.replace(tzinfo=OPERATIONAL_TIMEZONE)
        due = local.astimezone(timezone.utc).replace(tzinfo=None)
    people = _employees_for(db, code, body.employee_ids)
    job = WorkJob(job_no=f"JOB-{secrets.token_hex(4).upper()}", warehouse_code=code, client=body.client or (op.client if op else None),
                  operation_type_id=op.id if op else None, op_label=op.name if op else "", title=title,
                  reference_no=(body.reference_no or "").strip() or None, source="manual", planned_qty=body.planned_qty,
                  unit=body.unit or (op.unit if op and op.unit else ""), sla_minutes=body.sla_minutes, due_at=due,
                  self_pick=body.self_pick, status="open", created_by=_actor(user))
    db.add(job)
    db.flush()
    _assign(db, job, people, _actor(user))
    db.commit()
    return job_view(db, job, with_names=True)


@router.get("")
def list_jobs(warehouse_code: str, status: str = Query("active"), user: User = Depends(get_current_user),
              db: Session = Depends(get_db)):
    """Jobs of one warehouse for the site manager: active (not finished) or today's finished ones."""
    _dispatcher(user)
    code = require_warehouse_scope(db, user, warehouse_code)
    stmt = select(WorkJob).where(WorkJob.warehouse_code == code)
    if status == "active":
        stmt = stmt.where(WorkJob.status.in_(["open", "in_progress", "paused"]))
    else:
        stmt = stmt.where(WorkJob.status.in_(["done", "cancelled"]), WorkJob.finished_at >= utcnow() - timedelta(days=1))
    now = utcnow()
    return [job_view(db, j, now, with_names=True) for j in db.scalars(stmt.order_by(WorkJob.created_at.desc()).limit(300)).all()]


class AssignIn(BaseModel):
    employee_ids: list[int] = Field(min_length=1)


@router.post("/{job_id}/assign")
def assign(job_id: int, body: AssignIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _dispatcher(user)
    job = _job(db, job_id, lock=True)
    require_warehouse_scope(db, user, job.warehouse_code)
    if job.status in ("done", "cancelled"):
        raise HTTPException(409, "任务已结束")
    _assign(db, job, _employees_for(db, job.warehouse_code, body.employee_ids), _actor(user))
    db.commit()
    return job_view(db, job, with_names=True)


@router.post("/{job_id}/unassign/{employee_id}")
def unassign(job_id: int, employee_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _dispatcher(user)
    job = _job(db, job_id, lock=True)
    require_warehouse_scope(db, user, job.warehouse_code)
    for s in open_sessions(db, employee_id=employee_id, job_id=job.id):
        s.ended_at, s.end_kind = utcnow(), "closed"
    m = db.scalar(select(WorkJobMember).where(WorkJobMember.job_id == job.id, WorkJobMember.employee_id == employee_id))
    has_time = db.scalar(select(func.count(WorkSession.id)).where(WorkSession.job_id == job.id, WorkSession.employee_id == employee_id))
    if m and not has_time:  # people who already worked on it stay on record
        db.delete(m)
    refresh_status(db, job)
    db.commit()
    return job_view(db, job, with_names=True)


class CancelIn(BaseModel):
    reason: str = Field(min_length=2, max_length=300)


@router.post("/{job_id}/cancel")
def cancel(job_id: int, body: CancelIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _dispatcher(user)
    job = _job(db, job_id, lock=True)
    require_warehouse_scope(db, user, job.warehouse_code)
    if job.status in ("done", "cancelled"):
        raise HTTPException(409, "任务已结束")
    for s in open_sessions(db, job_id=job.id):
        s.ended_at, s.end_kind = utcnow(), "closed"
    job.status, job.finished_at, job.finished_by = "cancelled", utcnow(), f"{_actor(user)}：{body.reason.strip()}"
    db.commit()
    return job_view(db, job, with_names=True)


class FinishIn(BaseModel):
    qty: Optional[float] = Field(default=None, ge=0, le=10_000_000)  # what this worker did in the last stretch
    finish_job: bool = False
    note: Optional[str] = Field(default=None, max_length=500)


def _complete(db: Session, job: WorkJob, user: Optional[User], actor: Optional[str] = None) -> None:
    """Close the job; each worker gets one operation record (hours on the job, their quantity) for pay and performance."""
    from backend.routers.operations import _new_log
    from backend.services.ops_ingest import ensure_operation_verification_cases
    now = utcnow()
    for s in open_sessions(db, job_id=job.id):
        s.ended_at, s.end_kind = now, "closed"
    db.flush()
    actor = actor or _actor(user)
    job.status, job.finished_at, job.finished_by = "done", now, actor
    op = db.get(OperationType, job.operation_type_id) if job.operation_type_id else None
    # WMS jobs: every scan already reaches HR as an operation record (/ops/ingest), so closing the
    # job must not create pay records a second time; it only closes the time on it.
    if not op or job.source == "wms":
        return
    shares = worked_hours(db, job)
    reported = sum(q for _, q in shares.values())
    rest = max(0.0, float(job.done_qty or 0) - reported)
    total_hours = sum(h for h, _ in shares.values()) or 1.0
    for employee_id, (hours, qty) in shares.items():
        employee = db.get(Employee, employee_id)
        qty_total = round(qty + rest * hours / total_hours, 2)
        if not employee or (qty_total <= 0 and hours < 0.01):
            continue
        log = _new_log(db, employee, op, work_date=job.started_at.date() if job.started_at else date.today(), qty=qty_total,
                       hours=round(hours, 2), ref_no=job.reference_no or job.job_no, warehouse_code=job.warehouse_code,
                       client=job.client, user_name=actor, source="work_job",
                       notes=f"作业任务 {job.job_no} {job.title}")
        ensure_operation_verification_cases(db, log, created_by=user.id if user else None)


@router.post("/{job_id}/close")
def close_job(job_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Manager closes a job (e.g. the last worker forgot)."""
    _dispatcher(user)
    job = _job(db, job_id, lock=True)
    require_warehouse_scope(db, user, job.warehouse_code)
    if job.status in ("done", "cancelled"):
        raise HTTPException(409, "任务已结束")
    _complete(db, job, user)
    db.commit()
    return job_view(db, job, with_names=True)


# ── jobs from our WMS / a client system ─────────────────────────────────────

class ExternalJobIn(BaseModel):
    external_ref: str = Field(min_length=1, max_length=120)
    op_code: Optional[str] = Field(default=None, max_length=30)
    title: str = Field(min_length=1, max_length=160)
    reference_no: Optional[str] = Field(default=None, max_length=120)
    planned_qty: Optional[float] = Field(default=None, ge=0, le=10_000_000)
    done_qty: Optional[float] = Field(default=None, ge=0, le=10_000_000)  # absolute, as counted by the source
    unit: str = Field(default="", max_length=20)
    due_at: Optional[datetime] = None
    status: str = Field(default="open", pattern=r"^(open|done|cancelled)$")
    self_pick: bool = True


@router.post("/ingest")
def ingest_jobs(payload: dict = Body(...), x_api_key: Optional[str] = Header(None), db: Session = Depends(get_db)):
    """Jobs pushed by our WMS (or a client system) with the warehouse's ingest key (scope ops:write).
    Upserts by external_ref; quantities come from the source's scans; done / cancelled closes the job.
    Who works on a job and for how long stays in HR (site manager assigns, workers start on their phone)."""
    from backend.routers.operations import authenticate_source
    src = authenticate_source(db, x_api_key, "ops:write")
    code = src.default_warehouse.strip().upper()
    rows = payload.get("jobs") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or len(rows) > 500:
        raise HTTPException(400, "jobs must be a list of at most 500 objects")
    actor = f"接入源 {src.name}"
    created = updated = closed = 0
    for raw in rows:
        item = ExternalJobIn.model_validate(raw)
        job = db.scalar(select(WorkJob).where(WorkJob.source == "wms", WorkJob.external_ref == item.external_ref).with_for_update())
        op = db.scalar(select(OperationType).where(OperationType.code == item.op_code.strip().upper())) if item.op_code else None
        due = None
        if item.due_at:
            local = item.due_at if item.due_at.tzinfo else item.due_at.replace(tzinfo=OPERATIONAL_TIMEZONE)
            due = local.astimezone(timezone.utc).replace(tzinfo=None)
        if job is None:
            if item.status != "open":
                continue  # finished before HR ever saw it: nothing to schedule
            job = WorkJob(job_no=f"JOB-{secrets.token_hex(4).upper()}", warehouse_code=code, source="wms",
                          external_ref=item.external_ref, status="open", created_by=actor)
            db.add(job)
            created += 1
        elif job.warehouse_code != code:
            raise HTTPException(403, "该任务属于其他仓库")
        else:
            updated += 1
        if job.status in ("done", "cancelled"):
            continue
        job.title, job.reference_no, job.unit, job.self_pick = item.title.strip(), item.reference_no, item.unit, item.self_pick
        job.operation_type_id, job.op_label = (op.id, op.name) if op else (job.operation_type_id, job.op_label or "")
        job.planned_qty = item.planned_qty
        if item.done_qty is not None:
            job.done_qty = to_decimal(item.done_qty)
        job.due_at = due or job.due_at
        db.flush()
        if item.status == "done":
            _complete(db, job, None, actor)
            closed += 1
        elif item.status == "cancelled":
            for s in open_sessions(db, job_id=job.id):
                s.ended_at, s.end_kind = utcnow(), "closed"
            job.status, job.finished_at, job.finished_by = "cancelled", utcnow(), actor
            closed += 1
    db.commit()
    return {"created": created, "updated": updated, "closed": closed}


# ── workers (own phone, own account) ────────────────────────────────────────

def _on_site(db: Session, employee: Employee) -> Optional[ClockEvent]:
    now = datetime.now(OPERATIONAL_TIMEZONE)
    last = db.scalar(select(ClockEvent).where(ClockEvent.employee_id == employee.id, ClockEvent.work_date == now.date())
                     .order_by(ClockEvent.id.desc())) or _open_previous_day_in(db, employee.id, now)
    return last if last and last.clock_type == "in" else None


@router.get("/mine")
def my_jobs(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """What the worker can do now: jobs assigned to them plus open jobs at the site they clocked in at."""
    employee = _resolve_employee(user, db)
    clock = _on_site(db, employee)
    mine = {m.job_id for m in db.scalars(select(WorkJobMember).where(WorkJobMember.employee_id == employee.id)).all()}
    stmt = select(WorkJob).where(WorkJob.status.in_(["open", "in_progress", "paused"]))
    jobs = [j for j in db.scalars(stmt.order_by(WorkJob.created_at)).all()
            if j.id in mine or (clock and j.self_pick and j.warehouse_code == clock.warehouse_code)]
    active = db.scalar(select(WorkSession).where(WorkSession.employee_id == employee.id, WorkSession.ended_at.is_(None)))
    now = utcnow()
    return {"on_site": {"warehouse_code": clock.warehouse_code, "since": clock.clock_time} if clock else None,
            "active_job_id": active.job_id if active else None,
            "active_since": active.started_at.isoformat() + "Z" if active else None,
            "pause_reasons": PAUSE_REASONS,
            "jobs": [{**job_view(db, j, now), "assigned": j.id in mine} for j in jobs]}


@router.post("/{job_id}/start")
def start(job_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Start or resume. Whatever the worker was doing before is paused as a switch."""
    employee = _resolve_employee(user, db, lock=True)
    job = _job(db, job_id, lock=True)
    if job.status in ("done", "cancelled"):
        raise HTTPException(409, "任务已结束")
    clock = _on_site(db, employee)
    if not clock:
        raise HTTPException(409, "请先扫码上班打卡")
    if clock.warehouse_code != job.warehouse_code:
        raise HTTPException(409, f"你在 {clock.warehouse_code} 打卡，这个任务在 {job.warehouse_code}")
    member = db.scalar(select(WorkJobMember).where(WorkJobMember.job_id == job.id, WorkJobMember.employee_id == employee.id))
    if not member:
        if not job.self_pick:
            raise HTTPException(403, "这个任务需要驻仓经理分配")
        db.add(WorkJobMember(job_id=job.id, employee_id=employee.id, assigned_by=None))
    current = open_sessions(db, employee_id=employee.id)
    if any(s.job_id == job.id for s in current):
        return job_view(db, job)
    end_open_sessions(db, employee.id, "switch", "other_job")
    now = utcnow()
    db.add(WorkSession(job_id=job.id, employee_id=employee.id, started_at=now))
    job.started_at = job.started_at or now
    job.status = "in_progress"
    db.commit()
    return job_view(db, job)


class PauseIn(BaseModel):
    reason: str
    qty: Optional[float] = Field(default=None, ge=0, le=10_000_000)


def _report(db: Session, employee: Employee, job: WorkJob, qty: Optional[float]) -> Optional[WorkSession]:
    sessions = open_sessions(db, employee_id=employee.id, job_id=job.id)
    if not sessions:
        return None
    session = sessions[0]
    if qty:
        session.qty = to_decimal(qty)
        job.done_qty = to_decimal(float(job.done_qty or 0) + qty)
    return session


@router.post("/{job_id}/pause")
def pause(job_id: int, body: PauseIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if body.reason not in PAUSE_REASONS:
        raise HTTPException(400, "请选择暂停原因")
    employee = _resolve_employee(user, db, lock=True)
    job = _job(db, job_id, lock=True)
    session = _report(db, employee, job, body.qty)
    if session is None:
        raise HTTPException(409, "你当前没有在做这个任务")
    session.ended_at, session.end_kind, session.pause_reason = utcnow(), "pause", body.reason
    refresh_status(db, job)
    db.commit()
    return job_view(db, job)


class ProgressIn(BaseModel):
    qty: float = Field(gt=0, le=10_000_000)


@router.post("/{job_id}/progress")
def progress(job_id: int, body: ProgressIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Add quantity while working (e.g. every pallet), without stopping."""
    employee = _resolve_employee(user, db, lock=True)
    job = _job(db, job_id, lock=True)
    sessions = open_sessions(db, employee_id=employee.id, job_id=job.id)
    if not sessions:
        raise HTTPException(409, "请先开工")
    sessions[0].qty = to_decimal(float(sessions[0].qty or 0) + body.qty)
    job.done_qty = to_decimal(float(job.done_qty or 0) + body.qty)
    db.commit()
    return job_view(db, job)


@router.post("/{job_id}/finish")
def finish(job_id: int, body: FinishIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """End my part (others keep working) or, with finish_job, close the whole job."""
    employee = _resolve_employee(user, db, lock=True)
    job = _job(db, job_id, lock=True)
    if job.status in ("done", "cancelled"):
        raise HTTPException(409, "任务已结束")
    session = _report(db, employee, job, body.qty)
    if session is None and not body.finish_job:
        raise HTTPException(409, "你当前没有在做这个任务")
    if session:
        session.ended_at, session.end_kind = utcnow(), "finish"
    if body.finish_job:
        if not db.scalar(select(WorkJobMember.id).where(WorkJobMember.job_id == job.id, WorkJobMember.employee_id == employee.id)):
            raise HTTPException(403, "只有参与这个任务的人可以完结它")
        _complete(db, job, user)
    else:
        refresh_status(db, job)
    db.commit()
    return job_view(db, job)


# ── live board (task progress only) ─────────────────────────────────────────

@router.get("/live")
def live_board(warehouse_code: Optional[str] = None, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Per warehouse: people on site / working / idle and every active job with progress against its time limit.
    No names: the board can hang on a screen in the warehouse."""
    if user.role not in BOARD_ROLES:
        raise HTTPException(403, "无权查看实时作业看板")
    visible = effective_warehouse_codes(db, user)
    codes = [w.code for w in db.scalars(select(Warehouse).where(Warehouse.status == "active").order_by(Warehouse.code)).all()
             if visible is None or w.code in visible]
    if warehouse_code:
        code = warehouse_code.strip().upper()
        if code not in codes:
            raise HTTPException(403, "无权查看该仓库")
        codes = [code]
    now = utcnow()
    today = datetime.now(OPERATIONAL_TIMEZONE).date()
    events = db.scalars(select(ClockEvent).where(ClockEvent.work_date >= today - timedelta(days=1), ClockEvent.warehouse_code.in_(codes or ["-"]))
                        .order_by(ClockEvent.employee_id, ClockEvent.work_date, ClockEvent.id)).all()
    last: dict[int, ClockEvent] = {}
    for e in events:
        last[e.employee_id] = e
    on_site: dict[str, set[int]] = {}
    for emp_id, e in last.items():
        if e.clock_type == "in":
            on_site.setdefault(e.warehouse_code, set()).add(emp_id)
    working_rows = db.execute(select(WorkSession.employee_id, WorkJob.warehouse_code).join(WorkJob, WorkJob.id == WorkSession.job_id)
                              .where(WorkSession.ended_at.is_(None), WorkJob.warehouse_code.in_(codes or ["-"]))).all()
    working: dict[str, set[int]] = {}
    for emp_id, code in working_rows:
        working.setdefault(code, set()).add(emp_id)
    jobs = db.scalars(select(WorkJob).where(WorkJob.warehouse_code.in_(codes or ["-"]),
                                            (WorkJob.status.in_(["open", "in_progress", "paused"])) |
                                            (WorkJob.finished_at >= now - timedelta(hours=12)))
                      .order_by(WorkJob.created_at)).all()
    names = {w.code: w.name for w in db.scalars(select(Warehouse).where(Warehouse.code.in_(codes or ["-"]))).all()}
    out = []
    for code in codes:
        views = [job_view(db, j, now) for j in jobs if j.warehouse_code == code]
        active = [v for v in views if v["status"] in ("open", "in_progress", "paused")]
        out.append({"warehouse_code": code, "name": names.get(code, code),
                    "on_site": len(on_site.get(code, set())), "working": len(working.get(code, set())),
                    "idle": len(on_site.get(code, set()) - working.get(code, set())),
                    "jobs_active": len(active), "jobs_done": sum(1 for v in views if v["status"] == "done"),
                    "risk": {k: sum(1 for v in active if v["risk"] == k) for k in ("overdue", "risk", "stalled")},
                    "jobs": views})
    return {"generated_at": now.isoformat() + "Z", "warehouses": out}
