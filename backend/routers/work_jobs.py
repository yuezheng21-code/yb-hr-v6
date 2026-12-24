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
from backend.models.operation import OperationLog, OperationType
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.models.work_job import LiveIssue, WorkJob, WorkJobMember, WorkSession
from backend.routers.clock import OPERATIONAL_TIMEZONE, _open_previous_day_in, _resolve_employee, employee_site_codes
from backend.services.access import (require_site_scope, require_team_member, require_warehouse_scope, site_warehouse_codes,
                                     team_leader_scope)
from backend.services.live_issues import invalidate
from backend.services.work_jobs import (PAUSE_REASONS, end_open_sessions, job_view, open_sessions, refresh_status,
                                        to_decimal, utcnow, worked_hours)
from backend.services.work_jobs import pause_reasons_for, pause_refusal, unpackaged_aueg_refusal   # 0.14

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


def _job_for(db: Session, user: User, job_id: int, lock: bool = False) -> WorkJob:
    """A job this account may run: its site in scope, and for a team leader one of their work packages."""
    job = _job(db, job_id, lock=lock)
    require_site_scope(db, user, job.warehouse_code)
    scope = team_leader_scope(db, user)
    if scope is not None and job.work_package_id not in scope["packages"]:
        raise HTTPException(403, "这个任务不属于你负责的工作包")
    return job


def _team_filter(db: Session, user: User):
    """(job filter, person filter) for lists and boards; both accept everything except for a team leader."""
    scope = team_leader_scope(db, user)
    if scope is None:
        return (lambda job: True), (lambda employee_id: True)
    return (lambda job: job.work_package_id in scope["packages"]), (lambda employee_id: employee_id in scope["employee_ids"])


def placement(db: Session, employee_id: int, package_id: Optional[int], day: Optional[date] = None):
    """The person's current placement (驻场编制) on this work package, or None. With `day`, the placement on that past
    day (a placement completed since still counts for work done while it ran)."""
    from backend.models.domain import WorkAssignment
    if not package_id:
        return None
    states = ["planned", "active"] if day is None else ["planned", "active", "completed"]
    day = day or datetime.now(OPERATIONAL_TIMEZONE).date()
    return db.scalar(select(WorkAssignment).where(
        WorkAssignment.employee_id == employee_id, WorkAssignment.work_package_id == package_id,
        WorkAssignment.status.in_(states), WorkAssignment.effective_from <= day,
        (WorkAssignment.effective_until.is_(None)) | (WorkAssignment.effective_until >= day)).order_by(WorkAssignment.id.desc()))


def _require_placed(db: Session, people, package_id: Optional[int], day: Optional[date] = None) -> None:
    """Work under a client contract is done by the people placed on it (AÜG and Werkvertrag must not mix)."""
    if not package_id:
        return
    missing = [e.name for e in people if placement(db, e.id, package_id, day) is None]
    if missing:
        raise HTTPException(400, f"{'、'.join(missing)} 没有派驻到这个任务的工作包，请先在「驻场编制」里派驻")


def _require_qualified(db: Session, people, operation_type_id: Optional[int], package_id: Optional[int],
                       day: Optional[date] = None, sop_revision_id: Optional[int] = None) -> list[dict]:
    """Skills, certificates and SOP acknowledgement of everyone dispatched (services.qualification.require_qualified):
    422 {message, problems} naming who, which skill / SOP and why; else the 30-day expiry warnings for the response
    (HR gets one message per assessment and expiry date). With the job's frozen SOP revision (sop_revision_id), that
    SOP must be acknowledged too when it is not one of the SOPs bound to the package / operation type."""
    from backend.services.qualification import check_qualified, require_qualified
    from backend.services.work_job_ingest import frozen_sop_problems
    people = list(people)
    day = day or datetime.now(OPERATIONAL_TIMEZONE).date()
    frozen = frozen_sop_problems(db, people, sop_revision_id, operation_type_id, package_id)
    if not frozen:
        return require_qualified(db, people, operation_type_id, package_id, day)
    warnings: list[dict] = []
    problems = check_qualified(db, people, operation_type_id, package_id, day, warnings) + frozen
    raise HTTPException(422, {"message": "资质检查未通过，不能派工：" + "；".join(p["message"] for p in problems), "problems": problems})


def _refuse_held(job: WorkJob) -> None:
    """A WMS job HR holds back as package work whose package it could not link (work_job_ingest.held_back) has no
    package to check placements against: nobody is assigned to it, run onto it by the crew or starts it — also not the
    people put on it before — until 更正 links the package (AÜG separation: no leased or unplaced worker on Werkvertrag /
    Dienstvertrag work). Pausing, finishing and reporting quantities stay possible."""
    from backend.services.work_job_ingest import HELD_REFUSAL, held_back
    if held_back(job):
        raise HTTPException(409, HELD_REFUSAL)


def _with_warnings(view: dict, warnings: list[dict]) -> dict:
    if warnings:
        view["qualification_warnings"] = warnings
    return view


def _job_people(db: Session, job: WorkJob) -> list[Employee]:
    """Everyone on the job (assigned, picked it themselves or recorded by the leader)."""
    return list(db.scalars(select(Employee).join(WorkJobMember, WorkJobMember.employee_id == Employee.id)
                           .where(WorkJobMember.job_id == job.id).order_by(Employee.id)).all())


def _employees_for(db: Session, warehouse_code: str, ids: list[int], user: Optional[User] = None,
                   package_id: Optional[int] = None) -> list[Employee]:
    if user is not None:
        require_team_member(db, user, ids)
    people = db.scalars(select(Employee).where(Employee.id.in_(ids or [-1]), Employee.status == "active")).all()
    if len(people) != len(set(ids)):
        raise HTTPException(404, "有员工不存在或已停用")
    for e in people:
        if warehouse_code not in employee_site_codes(db, e):
            raise HTTPException(400, f"{e.name} 未分配到仓库 {warehouse_code}，也没有派驻到这里的工作包")
    _require_placed(db, people, package_id)
    _refuse_aueg_unpackaged(db, package_id, people)   # 0.14
    _refuse_past_limit(db, people)
    return list(people)


def _refuse_aueg_unpackaged(db: Session, package_id: Optional[int], people, day: Optional[date] = None) -> None:
    """0.14 (A:D3 / G05, full version 7.6): nobody with an AÜG placement that day takes a job without a work package."""
    refusal = unpackaged_aueg_refusal(db, package_id, people, day or datetime.now(OPERATIONAL_TIMEZONE).date())
    if refusal:
        raise HTTPException(403, refusal)


def _refuse_past_limit(db: Session, people, *, to_worker: bool = False) -> None:
    """到点必须下班 (services/shift_limits): nobody who has reached the day's 10 h, or whose 11 h rest before today's
    first clock-in is not over, is dispatched or starts a job (off with the setting shift_limit_gate)."""
    from backend.services import shift_limits
    now = utcnow()
    refusals = [r for r in (shift_limits.dispatch_refusal(db, e, now, to_worker=to_worker) for e in people) if r]
    if refusals:
        raise HTTPException(409, {"code": "shift_limit", "message": "；".join(refusals)})


def _assign(db: Session, job: WorkJob, people: list[Employee], by: Optional[str]) -> None:
    have = {m.employee_id for m in db.scalars(select(WorkJobMember).where(WorkJobMember.job_id == job.id)).all()}
    for e in people:
        if e.id not in have:
            db.add(WorkJobMember(job_id=job.id, employee_id=e.id, assigned_by=by))


# ── managers ────────────────────────────────────────────────────────────────

@router.get("/people")
def site_people(warehouse_code: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Who can be assigned at this site, with today's attendance: name and number only (no personnel data)."""
    _dispatcher(user)
    code = require_site_scope(db, user, warehouse_code)
    _, person_ok = _team_filter(db, user)
    from backend.services import shift_limits
    now = utcnow()
    out = []
    for e in db.scalars(select(Employee).where(Employee.status == "active").order_by(Employee.name)).all():
        if code not in employee_site_codes(db, e) or not person_ok(e.id):
            continue
        clock = _on_site(db, e)
        # 到点必须下班: hours worked today, and by when the person has to clock out (services/shift_limits)
        day = shift_limits.status(db, e.id, now, clock.work_date) if clock else None
        out.append({"id": e.id, "name": e.name, "emp_no": e.emp_no, "source_type": e.source_type,
                    "on_site": bool(clock and clock.warehouse_code == code), "on_site_elsewhere": clock.warehouse_code if clock and clock.warehouse_code != code else None,
                    "since": clock.clock_time[:5] if clock else None, "recorded_by": clock.recorded_by if clock else None,
                    "worked_hours": day["worked_hours"] if day else None, "shift_level": day["level"] if day else None,
                    "must_leave_at": shift_limits.local_hhmm(day["must_leave_at"]) if day and day["must_leave_at"] else None,
                    "rest_ok_at": shift_limits.local_hhmm(day["rest_ok_at"]) if day and day["rest_short"] and now < day["rest_ok_at"] else None})
    return out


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
    work_package_id: Optional[int] = None  # the client contract's work package; a team leader's jobs always have one


def _package_for_job(db: Session, user: User, code: str, package_id: Optional[int]) -> Optional[int]:
    """The job's work package must be at the job's site; a team leader must use one of theirs (picked
    automatically when they have only one there)."""
    from backend.models.domain import WorkPackage
    scope = team_leader_scope(db, user)
    if scope is not None and package_id is None:
        mine = [pid for pid in scope["packages"] if (db.get(WorkPackage, pid).warehouse_code or "").upper() == code]
        if len(mine) != 1:
            raise HTTPException(400, "请选择这个任务属于你负责的哪个工作包")
        package_id = mine[0]
    if package_id is None:
        return None
    package = db.get(WorkPackage, package_id)
    if package is None or (package.warehouse_code or "").upper() != code:
        raise HTTPException(400, "工作包不存在或不在这个仓库")
    if package.status in ("completed", "cancelled"):
        raise HTTPException(409, "这个工作包已结束，不能再建任务")
    if scope is not None and package_id not in scope["packages"]:
        raise HTTPException(403, "这个工作包不是你负责的")
    return package_id


@router.get("/packages")
def site_packages(warehouse_code: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Work packages done at this site (a team leader: only theirs), to tie a job to its client contract: active and
    paused ones (a draft counts for no SLA month, so a job on it would count for nobody)."""
    from backend.models.domain import WorkPackage
    _dispatcher(user)
    code = require_site_scope(db, user, warehouse_code)
    scope = team_leader_scope(db, user)
    rows = db.scalars(select(WorkPackage).where(func.upper(WorkPackage.warehouse_code) == code).order_by(WorkPackage.package_no)).all()
    return [{"id": p.id, "package_no": p.package_no, "name": p.name} for p in rows
            if (scope is None or p.id in scope["packages"]) and p.status in ("active", "paused")]


@router.post("", status_code=201)
def create_job(body: JobIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _dispatcher(user)
    code = require_site_scope(db, user, body.warehouse_code)
    from backend.services.org import refuse_office
    refuse_office(db, code, "派工")
    package_id = _package_for_job(db, user, code, body.work_package_id)
    op = db.get(OperationType, body.operation_type_id) if body.operation_type_id else None
    if body.operation_type_id and (op is None or not op.is_active):
        raise HTTPException(400, "作业类型不存在或已停用")
    if op and op.warehouse_code and op.warehouse_code.strip().upper() != code:
        raise HTTPException(400, "作业类型不属于所选仓库")
    if op and _other_unit(body.unit, op):
        # The work record of a job is counted and paid in the unit of its operation type (it has no unit of its own).
        # A job "卸柜, 1200 箱" became a record of 1200 containers: pay and performance from a wrong number (patrol 2026-11-20).
        raise HTTPException(400, "单位和作业类型的计数单位不一致：选了作业类型，数量就按它的单位报")
    title = body.title.strip() or (f"{op.name} {body.reference_no or ''}".strip() if op else "")
    if not title:
        raise HTTPException(400, "请填写任务名称或选择作业类型")
    due = None
    if body.due_at:  # a time without zone is warehouse local time; stored as UTC
        local = body.due_at if body.due_at.tzinfo else body.due_at.replace(tzinfo=OPERATIONAL_TIMEZONE)
        due = local.astimezone(timezone.utc).replace(tzinfo=None)
    people = _employees_for(db, code, body.employee_ids, user, package_id)
    warnings = _require_qualified(db, people, op.id if op else None, package_id)
    job = WorkJob(work_package_id=package_id, job_no=f"JOB-{secrets.token_hex(4).upper()}", warehouse_code=code, client=body.client or (op.client if op else None),
                  operation_type_id=op.id if op else None, op_label=op.name if op else "", title=title,
                  reference_no=(body.reference_no or "").strip() or None, source="manual", planned_qty=body.planned_qty,
                  unit=body.unit or (op.unit if op and op.unit else ""), sla_minutes=body.sla_minutes, due_at=due,
                  self_pick=body.self_pick, status="open", created_by=_actor(user))
    db.add(job)
    db.flush()
    from backend.services.work_job_ingest import freeze_sop
    freeze_sop(db, job)  # P0-5: the SOP revision in force when the job is dispatched stays on the job
    _assign(db, job, people, _actor(user))
    db.commit()
    invalidate()
    return _with_warnings(job_view(db, job, with_names=True), warnings)


@router.get("")
def list_jobs(warehouse_code: str, status: str = Query("active"), days: int = Query(1, ge=1, le=31),
              user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Jobs of one warehouse for the site manager: active (not finished), or those finished in the last
    `days` days (so a finished job can still be checked and corrected)."""
    _dispatcher(user)
    code = require_site_scope(db, user, warehouse_code)
    stmt = select(WorkJob).where(WorkJob.warehouse_code == code)
    scope = team_leader_scope(db, user)
    if scope is not None:
        stmt = stmt.where(WorkJob.work_package_id.in_(scope["packages"] or [-1]))
    if status == "active":
        stmt = stmt.where(WorkJob.status.in_(["open", "in_progress", "paused"]))
    else:
        stmt = stmt.where(WorkJob.status.in_(["done", "cancelled"]), WorkJob.finished_at >= utcnow() - timedelta(days=days))
    now = utcnow()
    return [job_view(db, j, now, with_names=True) for j in db.scalars(stmt.order_by(WorkJob.created_at.desc()).limit(300)).all()]


class AssignIn(BaseModel):
    employee_ids: list[int] = Field(min_length=1)


@router.post("/{job_id}/assign")
def assign(job_id: int, body: AssignIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _dispatcher(user)
    job = _job_for(db, user, job_id, lock=True)
    if job.status in ("done", "cancelled"):
        raise HTTPException(409, "任务已结束")
    _refuse_held(job)
    people = _employees_for(db, job.warehouse_code, body.employee_ids, user, job.work_package_id)
    warnings = _require_qualified(db, people, job.operation_type_id, job.work_package_id, sop_revision_id=job.sop_revision_id)
    _assign(db, job, people, _actor(user))
    db.commit()
    invalidate()
    return _with_warnings(job_view(db, job, with_names=True), warnings)


@router.post("/{job_id}/unassign/{employee_id}")
def unassign(job_id: int, employee_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _dispatcher(user)
    job = _job_for(db, user, job_id, lock=True)
    for s in open_sessions(db, employee_id=employee_id, job_id=job.id):
        s.ended_at, s.end_kind = utcnow(), "closed"
    m = db.scalar(select(WorkJobMember).where(WorkJobMember.job_id == job.id, WorkJobMember.employee_id == employee_id))
    has_time = db.scalar(select(func.count(WorkSession.id)).where(WorkSession.job_id == job.id, WorkSession.employee_id == employee_id))
    if m and not has_time:  # people who already worked on it stay on record
        db.delete(m)
    refresh_status(db, job)
    db.commit()
    invalidate()
    return job_view(db, job, with_names=True)


class CancelIn(BaseModel):
    reason: str = Field(min_length=2, max_length=300)


@router.post("/{job_id}/cancel")
def cancel(job_id: int, body: CancelIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _dispatcher(user)
    job = _job_for(db, user, job_id, lock=True)
    if job.status in ("done", "cancelled"):
        raise HTTPException(409, "任务已结束")
    for s in open_sessions(db, job_id=job.id):
        s.ended_at, s.end_kind = utcnow(), "closed"
    job.status, job.finished_at, job.finished_by = "cancelled", utcnow(), f"{_actor(user)}：{body.reason.strip()}"
    db.commit()
    invalidate()
    return job_view(db, job, with_names=True)


class FinishIn(BaseModel):
    qty: Optional[float] = Field(default=None, ge=0, le=10_000_000)  # what this worker did in the last stretch
    finish_job: bool = False
    note: Optional[str] = Field(default=None, max_length=500)


def _complete(db: Session, job: WorkJob, user: Optional[User], actor: Optional[str] = None) -> None:
    """Close the job; each worker gets one operation record (hours on the job, their quantity) for pay and performance."""
    now = utcnow()
    for s in open_sessions(db, job_id=job.id):
        s.ended_at, s.end_kind = now, "closed"
    db.flush()
    actor = actor or _actor(user)
    job.status, job.finished_at, job.finished_by = "done", now, actor
    _relink_auto(db, job, user, actor)
    _write_logs(db, job, user, actor)


def _relink_auto(db: Session, job: WorkJob, user: Optional[User], actor: str) -> None:
    """An automatic link (package_auto: picked at WMS ingest for the push day) is re-resolved for the day the job
    finishes, the day the SLA month counts a quantity job: when that package does not count on the finish day (the
    contract year rolled over, the package ended), the job moves to its customer's one package that counts that day at
    the site — unless someone on the job is not placed on it that day (AÜG separation: the link stays, audit
    work_job_auto_relink_skipped) — or, with none or several such packages, is unlinked (the SLA month then attributes it
    by its client and day, and blocks when it cannot). A link made by hand (create / 更正) is never moved. Either way the
    SLA month never drops the work: on a day the automatic link does not count it is attributed by the link's customer."""
    from backend.models.audit_log import AuditLog
    from backend.models.domain import WorkPackage
    from backend.services.sla_report import job_day, package_counts_on
    old = db.get(WorkPackage, job.work_package_id) if job.package_auto and job.work_package_id else None
    day = job_day(job)
    if old is None or package_counts_on(old, day):
        return
    rows = [p for p in db.scalars(select(WorkPackage).where(WorkPackage.customer_id == old.customer_id,
                                                            func.upper(WorkPackage.warehouse_code) == (job.warehouse_code or "").upper())
                                  .order_by(WorkPackage.id)).all() if package_counts_on(p, day)]
    new = rows[0] if len(rows) == 1 else None
    unplaced = [e.name for e in _job_people(db, job) if new and placement(db, e.id, new.id, day) is None]
    if unplaced:
        detail = (f"{job.job_no}：推送那天自动挂的工作包 {old.package_no} 在完成那天（{day:%d.%m.%Y}）不生效；"
                  f"{'、'.join(unplaced)} 没有派驻到 {new.package_no}，没有自动改挂，请在「现场派工」更正")
    else:
        job.work_package_id, job.package_auto = (new.id, True) if new else (None, False)
        detail = (f"{job.job_no}：工作包 {old.package_no} → {new.package_no if new else '—（不挂，按客户和日期归属）'}"
                  f"（推送那天自动挂的工作包在完成那天（{day:%d.%m.%Y}）不生效，按完成那天重新选"
                  + ("" if new else f"：那天这个客户在本仓{'有不止一个' if rows else '没有'}有效的工作包") + "）")
    db.add(AuditLog(username=user.username if user else "system", user_display=actor, target_table="work_jobs",
                    action="work_job_auto_relink_skipped" if unplaced else "work_job_auto_relinked", target_id=str(job.id), detail=detail))


def _other_unit(unit: Optional[str], op: Optional[OperationType]) -> bool:
    """True when a job's unit is given and is not the unit its operation type is counted in."""
    mine, theirs = (unit or "").strip().casefold(), ((op.unit if op else "") or "").strip().casefold()
    return bool(mine and theirs and mine != theirs)


UNIT_MISMATCH_NOTE = "任务的单位和作业类型的计数单位不一致：数量要人工核对后再审批"


def _job_logs(db: Session, job: WorkJob) -> list[OperationLog]:
    return db.scalars(select(OperationLog).where(OperationLog.source == "work_job",
                                                 OperationLog.notes.like(f"作业任务 {job.job_no} %"))).all()


def _write_logs(db: Session, job: WorkJob, user: Optional[User], actor: str) -> None:
    from backend.routers.operations import _new_log
    from backend.services.ops_ingest import ensure_operation_verification_cases
    op = db.get(OperationType, job.operation_type_id) if job.operation_type_id else None
    # WMS jobs: every scan already reaches HR as an operation record (/ops/ingest), so closing the
    # job must not create pay records a second time; it only closes the time on it.
    if not op or job.source == "wms":
        return
    shares = worked_hours(db, job)
    reported = sum(q for _, q in shares.values())
    rest = max(0.0, float(job.done_qty or 0) - reported)
    total_hours = sum(h for h, _ in shares.values()) or 1.0
    # one record per worker; a correction updates the existing records (the verification cases get
    # a new revision) instead of deleting them, and zeroes the record of someone no longer on the job
    existing = {l.employee_id: l for l in _job_logs(db, job)}
    for employee_id, (hours, qty) in shares.items():
        employee = db.get(Employee, employee_id)
        qty_total = round(qty + rest * hours / total_hours, 2)
        if not employee or (qty_total <= 0 and hours < 0.01):
            continue
        log = existing.pop(employee_id, None)
        if log is not None:
            log.qty, log.hours, log.status = qty_total, round(hours, 2), "pending"
            db.flush()
        else:
            log = _new_log(db, employee, op, work_date=job.started_at.date() if job.started_at else date.today(), qty=qty_total,
                           hours=round(hours, 2), ref_no=job.reference_no or job.job_no, warehouse_code=job.warehouse_code,
                           client=job.client, user_name=actor, source="work_job",
                           notes=f"作业任务 {job.job_no} {job.title}")
        # ties the pay record to the client contract and the person's placement (settlement, customer billing)
        placed = placement(db, employee_id, job.work_package_id)
        log.work_package_id = job.work_package_id
        log.work_assignment_id = placed.id if placed else None
        if _other_unit(job.unit, op):   # a job created before the form and the interface refused this
            log.match_issue = UNIT_MISMATCH_NOTE
        db.flush()
        ensure_operation_verification_cases(db, log, created_by=user.id if user else None)
    for log in existing.values():
        log.qty, log.hours, log.status = 0, 0, "rejected"
        log.match_issue = "更正后不再参与该任务"
        db.flush()
        ensure_operation_verification_cases(db, log, created_by=user.id if user else None)


@router.post("/{job_id}/close")
def close_job(job_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Manager closes a job (e.g. the last worker forgot)."""
    _dispatcher(user)
    job = _job_for(db, user, job_id, lock=True)
    if job.status in ("done", "cancelled"):
        raise HTTPException(409, "任务已结束")
    _complete(db, job, user)
    db.commit()
    invalidate()
    return job_view(db, job, with_names=True)


# ── corrections: anything recorded can be put right later, with a reason ────

@router.get("/{job_id}/sessions")
def job_sessions(job_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Every work period on the job (who, from, to, quantity) for checking and correcting."""
    _dispatcher(user)
    job = _job_for(db, user, job_id)
    names = {e.id: e.name for e in db.scalars(select(Employee).join(WorkSession, WorkSession.employee_id == Employee.id)
                                               .where(WorkSession.job_id == job.id)).all()}
    local = lambda dt: dt.replace(tzinfo=timezone.utc).astimezone(OPERATIONAL_TIMEZONE).strftime("%H:%M") if dt else None  # noqa: E731
    return [{"id": s.id, "employee_id": s.employee_id, "name": names.get(s.employee_id, ""), "start": local(s.started_at),
             "end": local(s.ended_at), "end_kind": s.end_kind, "pause_reason": s.pause_reason, "qty": float(s.qty or 0)}
            for s in db.scalars(select(WorkSession).where(WorkSession.job_id == job.id).order_by(WorkSession.started_at)).all()]


class SessionFix(BaseModel):
    id: int
    qty: Optional[float] = Field(default=None, ge=0, le=10_000_000)
    start: Optional[str] = Field(default=None, pattern=r"^\d{2}:\d{2}$")  # warehouse local time on the session's day
    end: Optional[str] = Field(default=None, pattern=r"^\d{2}:\d{2}$")
    delete: bool = False


class CorrectIn(BaseModel):
    reason: str = Field(min_length=2, max_length=300)
    done_qty: Optional[float] = Field(default=None, ge=0, le=10_000_000)
    planned_qty: Optional[float] = Field(default=None, ge=0, le=10_000_000)
    title: Optional[str] = Field(default=None, min_length=1, max_length=160)
    sessions: list[SessionFix] = Field(default_factory=list, max_length=200)
    # link the job to its package later (e.g. a WMS job); sent as null explicitly: unlink it (left out: no change)
    work_package_id: Optional[int] = Field(default=None, ge=1)


def _package_for_fix(db: Session, user: User, job: WorkJob, package_id: int) -> int:
    """The package a job is linked to later (更正): at the job's site, one the SLA month counts on the job's day
    (active / paused / completed and valid that day — never a draft or a cancelled one, the job would count for
    nobody), everyone on the job placed on it that day (as create / assign require); a team leader only one of theirs.
    The day of an open job nobody has started yet is today: it will be worked from today on (e.g. a job the WMS released
    the day before its new package started is linked on the package's first day, not refused for its creation day)."""
    from backend.models.domain import WorkPackage
    from backend.services.sla_report import COUNTED_STATUSES, job_day, package_counts_on
    package = db.get(WorkPackage, package_id)
    if package is None or (package.warehouse_code or "").upper() != (job.warehouse_code or "").upper():
        raise HTTPException(400, "工作包不存在或不在这个仓库")
    if package.status not in COUNTED_STATUSES:
        raise HTTPException(409, f"工作包 {package.package_no} 还是草稿：先在「客户合同与工作包」启用，再挂任务" if package.status == "draft"
                            else f"工作包 {package.package_no} 已取消，不能再挂任务")
    unstarted = job.status == "open" and job.started_at is None
    day = datetime.now(OPERATIONAL_TIMEZONE).date() if unstarted else job_day(job)
    if not package_counts_on(package, day):
        state = "还不生效" if package.effective_from > day else "已经不生效"
        raise HTTPException(400, f"工作包 {package.package_no} {'今天' if unstarted else '在任务那天'}（{day:%d.%m.%Y}）{state}"
                                 + ("（任务还没人开始，按今天判断）" if unstarted else ""))
    scope = team_leader_scope(db, user)
    if scope is not None and package.id not in scope["packages"]:
        raise HTTPException(403, "这个工作包不是你负责的")
    _require_placed(db, _job_people(db, job), package.id, day)
    return package.id


def _unlink_package(db: Session, user: User, job: WorkJob) -> list[str]:
    """更正 without a package: the job is not tied to one package any more and the SLA month attributes it by its client
    and day (e.g. an hours job worked across a contract-year rollover, which a link can only cover on one side). It stays
    the package's customer's work: a client that names no customer becomes that customer's name. Never for a team
    leader (the job would leave their packages; the site manager decides)."""
    from backend.models.domain import WorkPackage
    from backend.models.finance import Customer
    from backend.services.sla_report import names_customer
    if user.role == "team_leader":
        raise HTTPException(403, "组长不能取消任务的工作包（取消后任务就不在你负责的工作包里了），请驻仓经理在「现场派工」更正")
    if job.status != "done":
        # an open job without a package drops the placement check (§ 1 AÜG separation of customers' crews): only a
        # finished job may be unlinked, for the SLA attribution of its hours / quantity
        raise HTTPException(409, "进行中的任务不能取消工作包：取消后没有派驻在这个工作包的人也能接这个任务。完工后再更正")
    old = db.get(WorkPackage, job.work_package_id)
    changes = [f"工作包 {old.package_no if old else '—'} → —（取消挂接，按客户和日期归属）"]
    customer = db.get(Customer, old.customer_id) if old else None
    # the job stays this customer's work: a client label that does not name THIS customer (empty, another customer,
    # an unknown short name) becomes the customer's name, so the month never moves its volume to someone else
    if customer is not None and not names_customer(job.client, customer.name):
        changes.append(f"客户 {job.client or '—'} → {customer.name}")
        job.client = (customer.name or "")[:100] or None
    job.work_package_id, job.package_auto = None, False
    return changes


@router.post("/{job_id}/correct")
def correct_job(job_id: int, body: CorrectIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Fix quantities, titles and work periods at any time; the reason and the before / after go to the
    audit log. A finished job's pay records are rebuilt, unless one was already confirmed (then the
    confirmed record is corrected in 作业记录, where its approval is undone). Linking a job that is still running to a
    package runs today's placement check and the dispatch gate for its people; a changed link drops the ingest notes
    about the old one."""
    from backend.models.audit_log import AuditLog
    from backend.services.work_job_ingest import drop_package_notes
    _dispatcher(user)
    job = _job_for(db, user, job_id, lock=True)
    logs = _job_logs(db, job) if job.status == "done" else []
    if any(l.status == "confirmed" for l in logs):
        raise HTTPException(409, "这个任务的作业记录已确认，请在「作业记录」里更正（需管理员或经理）")
    changes = []
    warnings: list[dict] = []
    linked_before = job.work_package_id
    if body.title is not None and body.title.strip() != job.title:
        changes.append(f"名称 {job.title} → {body.title.strip()}")
        job.title = body.title.strip()
    if body.planned_qty is not None and float(job.planned_qty or 0) != body.planned_qty:
        changes.append(f"计划 {float(job.planned_qty or 0):g} → {body.planned_qty:g}")
        job.planned_qty = to_decimal(body.planned_qty)
    if body.work_package_id is not None and body.work_package_id != job.work_package_id:
        from backend.models.domain import WorkPackage
        old = db.get(WorkPackage, job.work_package_id) if job.work_package_id else None
        package_id = _package_for_fix(db, user, job, body.work_package_id)
        if job.status in ("open", "in_progress", "paused"):
            # the people on a job that is still running go on working under this package: today's placement (AÜG /
            # Werkvertrag separation) and the dispatch gate (skills, certificates, SOPs incl. the job's frozen one) as for
            # create / assign — refused with who and why, nothing changed
            people = _job_people(db, job)
            _require_placed(db, people, package_id)
            warnings = _require_qualified(db, people, job.operation_type_id, package_id, sop_revision_id=job.sop_revision_id)
        held = job.held_self_pick
        job.work_package_id, job.package_auto = package_id, False   # by hand
        changes.append(f"工作包 {old.package_no if old else '—'} → {db.get(WorkPackage, job.work_package_id).package_no}")
        if held is not None:
            # HR held it back only because the package was missing (ingest): the source's own self_pick again (a job the
            # source sent as dispatcher-only stays so); self-pick is placement-checked
            job.self_pick, job.held_self_pick = held, None
            if held:
                changes.append("员工自己接单 否 → 是（只限派驻在这个工作包的人）")
    elif "work_package_id" in body.model_fields_set and body.work_package_id is None and job.work_package_id is not None:
        changes += _unlink_package(db, user, job)
    if job.work_package_id != linked_before:
        job.ingest_note = drop_package_notes(job.ingest_note)   # the warnings about the old link no longer apply
    for fix in body.sessions:
        s = db.get(WorkSession, fix.id)
        if s is None or s.job_id != job.id:
            raise HTTPException(404, f"作业时段 {fix.id} 不属于这个任务")
        who = db.get(Employee, s.employee_id)
        label = f"{who.name if who else s.employee_id} 时段#{s.id}"
        if fix.delete:
            changes.append(f"{label} 删除")
            db.delete(s)
            continue
        day = s.started_at.replace(tzinfo=timezone.utc).astimezone(OPERATIONAL_TIMEZONE)
        at = lambda hhmm: day.replace(hour=int(hhmm[:2]), minute=int(hhmm[3:]), second=0, microsecond=0).astimezone(timezone.utc).replace(tzinfo=None)  # noqa: E731
        start = at(fix.start) if fix.start else s.started_at
        end = at(fix.end) if fix.end else s.ended_at
        if end is not None and end <= start:
            raise HTTPException(400, f"{label}：结束须晚于开始")
        if end is not None and end > utcnow() + timedelta(minutes=5):
            raise HTTPException(400, f"{label}：结束时间不能在将来")
        if (start, end) != (s.started_at, s.ended_at):
            changes.append(f"{label} 时间更正")
            s.started_at, s.ended_at = start, end
            if end is not None and s.end_kind is None:
                s.end_kind = "finish"
        if fix.qty is not None and float(s.qty or 0) != fix.qty:
            changes.append(f"{label} 数量 {float(s.qty or 0):g} → {fix.qty:g}")
            s.qty = to_decimal(fix.qty)
    db.flush()
    if body.done_qty is not None and float(job.done_qty or 0) != body.done_qty:
        changes.append(f"完成量 {float(job.done_qty or 0):g} → {body.done_qty:g}")
        job.done_qty = to_decimal(body.done_qty)
    if not changes:
        raise HTTPException(400, "没有需要更正的内容")
    if job.status == "done":
        _write_logs(db, job, user, _actor(user))
    else:
        refresh_status(db, job)
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="work_job_corrected", target_table="work_jobs",
                    target_id=str(job.id), detail=f"{job.job_no}：{'；'.join(changes)}。原因：{body.reason.strip()}"))
    db.commit()
    invalidate()
    return _with_warnings({"changes": changes, "job": job_view(db, job, with_names=True)}, warnings)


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
    # P0-3 (from the WMS work order / its mapping, when known): codes only — never SKUs, serials or customer data
    work_package_code: Optional[str] = Field(default=None, max_length=30)
    operation_code: Optional[str] = Field(default=None, max_length=30)   # HR OperationType.code; wins over op_code
    delivery_model: Optional[str] = Field(default=None, max_length=20)   # the mapping's; HR's package decides
    sop_revision: Optional[dict] = None                                  # {id, code, no, sha256} (work_job_ingest.sop_ref_in)
    required_skills: Optional[list] = None                               # [{code, min_level}]: checked against HR's requirements


def _ingest_package(db: Session, code: str, client: Optional[str], day: date) -> Optional[int]:
    """The package a pushed job is linked to automatically (package_auto), only at a site where packages of several
    customers are valid (active / paused) on the push day — there AÜG and Werkvertrag must not mix: the job then needs
    people placed on the package (_require_placed, my_jobs / start) and is run by that package's team leader. The client
    (the operation type's, else the source's; the report's name rule) must name a customer with exactly one package
    valid that day at the site, and that package must be active (a paused one valid besides makes it ambiguous). Else
    None: without a client or with several candidates the SLA month attributes the job by client and day (it blocks
    when it cannot) and the site manager links it in 现场派工 (更正). At a one-customer site nothing is linked: the SLA
    month attributes unlinked jobs there anyway, and a link would lock out site staff the warehouse assigns without
    a placement."""
    from backend.models.domain import WorkPackage
    from backend.models.finance import Customer
    from backend.services.sla_report import names_customer
    rows = [p for p in db.scalars(select(WorkPackage).where(func.upper(WorkPackage.warehouse_code) == code,
                                                            WorkPackage.status.in_(("active", "paused")),
                                                            WorkPackage.effective_from <= day)).all()
            if p.effective_until is None or p.effective_until >= day]
    if len({p.customer_id for p in rows}) < 2 or not (client or "").strip():
        return None
    named = {c.id for c in db.scalars(select(Customer).where(Customer.id.in_({p.customer_id for p in rows}))).all()
             if names_customer(client, c.name)}
    rows = [p for p in rows if p.customer_id in named]
    return rows[0].id if len(rows) == 1 and rows[0].status == "active" else None


HR_REF_PREFIX = "hr:"   # = services.wms_downlink.HR_REF_PREFIX (contract R2 / R4)


def _paired_hr_jobs_wms(db: Session, src, code: str) -> bool:
    """R4 is accepted only from the WMS HR sends hr_jobs to: the source is the push key of an active WmsInstance of this
    warehouse (WmsInstance.ingest_source_id, set by the 对接码 / 开通 WMS), and the warehouse is in a mode that gets
    HR's jobs (labour / hub). Any other ops:write source of the warehouse (an unloading app, a client system) is not."""
    from backend.models.wms_link import WmsInstance
    from backend.services.wms_downlink import sends_hr_jobs
    inst = db.scalar(select(WmsInstance).where(WmsInstance.ingest_source_id == src.id))
    return (inst is not None and inst.active and (inst.warehouse_code or "").strip().upper() == code
            and sends_hr_jobs(db, code, inst))


def _ingest_hr_job(db: Session, item: ExternalJobIn, code: str, actor: str, src=None) -> tuple[str, Optional[dict]]:
    """Contract R4 (docs/HR与WMS仓库打通方案.md 4.5): the WMS ran an HR job as a task (hr_jobs in the downlink) and pushes
    it back with external_ref hr:{job_no}. HR UPDATES that job — never creates one: the pushed quantity (absolute, never
    below what HR's workers reported) and done → the job is closed as when a manager closes it (pay records from the time
    on it). Title, package, operation, SOP, people and self-pick stay HR's. A task cancelled in the WMS does not cancel the
    HR job: it is noted for 现场派工. Only the paired WMS of a labour / hub warehouse may do this (_paired_hr_jobs_wms),
    and only for an HR job of that warehouse: anything else — another source, another mode, an unknown job, a job of
    another warehouse, one a WMS pushed itself — gets the same 'missing' note and changes nothing (the answer never tells
    whether a job number exists elsewhere). Returns (outcome, notes entry or None)."""
    job_no = item.external_ref[len(HR_REF_PREFIX):].strip()
    missing = ("missing", {"external_ref": item.external_ref, "job_no": None,
                           "notes": [f"HR 里没有作业 {job_no or '（空）'}：hr: 引用只能指向 HR 建的作业，没有新建"]})
    if not job_no or src is None or not _paired_hr_jobs_wms(db, src, code):
        return missing
    job = db.scalar(select(WorkJob).where(WorkJob.job_no == job_no).with_for_update())
    if (job is None or job.source == "wms" or (job.external_ref or "").startswith("wms:")
            or (job.warehouse_code or "").strip().upper() != code):
        return missing
    if job.status in ("done", "cancelled"):
        return "skipped", None
    if item.done_qty is not None and to_decimal(item.done_qty) > to_decimal(job.done_qty or 0):
        job.done_qty = to_decimal(item.done_qty)
    if item.status == "done":
        job.ingest_note = None
        _complete(db, job, None, actor)
        return "closed", None
    if item.status == "cancelled":
        note = "WMS 里的对应任务已取消：HR 的作业没有跟着取消，请在「现场派工」决定继续还是取消"
        job.ingest_note = note
        return "updated", {"external_ref": item.external_ref, "job_no": job.job_no, "notes": [note]}
    job.ingest_note = None
    return "updated", None


@router.post("/ingest")
def ingest_jobs(payload: dict = Body(...), x_api_key: Optional[str] = Header(None), db: Session = Depends(get_db)):
    """Jobs pushed by our WMS (or a client system) with the warehouse's ingest key (scope ops:write).
    Upserts by external_ref; quantities come from the source's scans; done / cancelled closes the job.
    Who works on a job and for how long stays in HR (site manager assigns, workers start on their phone).
    A new job carries the client (the operation type's, else the source's). At a site with several customers it is
    linked to the package the client names when that is unambiguous on the push day (_ingest_package, package_auto;
    finishing re-resolves it for the finish day); otherwise it stays unlinked and the SLA month attributes it by client
    and day (sla_report._attribution) — an ambiguous one is linked by hand in 现场派工 (更正). A push never moves the
    link of an existing job.
    P0-3: a job from a WMS work order / its mapping names its work package (work_package_code: linked when it is a package
    of the source's warehouse that is active or paused and valid on the push day — or on the day the job is due, when that
    is later: a job released the day before its new package starts — else unlinked with a note — never the automatic
    guess; package work HR cannot link — a code, or a Werkvertrag / Dienstvertrag model — is dispatcher-only (self_pick
    false, on every later push too; held_self_pick keeps the source's own self_pick) until 更正 links the package and
    gives the source's value back, so nobody unplaced picks it up; nobody is assigned to it or starts it before either:
    _refuse_held), the HR
    operation code (operation_code, wins over op_code when HR has it) and the SOP revision (frozen once on the job;
    without one HR freezes the current revision of the SOP bound to the package / operation type). The dispatch gate
    (skills, certificates, SOP acknowledgement incl. the frozen SOP) then applies to these jobs like to any other.
    A row HR cannot read is skipped and reported (errors) instead of failing the whole push; what HR could not take over
    is reported per job (notes, also kept on the job as ingest_note: rewritten on every push with what is still open,
    None when nothing is). Both keys only appear when there is something.
    Phase 2 (contract R4): an external_ref hr:{job_no} is an HR job the WMS ran as a task (downlink hr_jobs): that job is
    updated (_ingest_hr_job), never a new one created."""
    from pydantic import ValidationError
    from backend.models.domain import WorkPackage
    from backend.routers.operations import authenticate_source
    from backend.services import work_job_ingest as ingest
    src = authenticate_source(db, x_api_key, "ops:write")
    code = src.default_warehouse.strip().upper()
    rows = payload.get("jobs") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or len(rows) > 500:
        raise HTTPException(400, "jobs must be a list of at most 500 objects")
    actor = f"接入源 {src.name}"
    src.last_used_at = utcnow()
    today = datetime.now(OPERATIONAL_TIMEZONE).date()
    created = updated = closed = 0
    errors: list[dict] = []
    from backend.routers import freight_training as ft
    manuals = None
    notes_out: list[dict] = []
    for index, raw in enumerate(rows):
        try:
            item = ExternalJobIn.model_validate(raw)
        except ValidationError as exc:
            ref = raw.get("external_ref") if isinstance(raw, dict) else None
            errors.append({"index": index, "external_ref": str(ref)[:120] if ref else None,
                           "error": "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors())[:300]})
            continue
        if item.external_ref.startswith(HR_REF_PREFIX):   # R4: an HR job the WMS ran as a task → update that job
            outcome, hr_note = _ingest_hr_job(db, item, code, actor, src)
            updated += outcome in ("updated", "closed")
            closed += outcome == "closed"
            notes_out += [hr_note] if hr_note else []
            continue
        job = db.scalar(select(WorkJob).where(WorkJob.source == "wms", WorkJob.external_ref == item.external_ref).with_for_update())
        notes: list[str] = []
        op = db.scalar(select(OperationType).where(OperationType.code == item.op_code.strip().upper())) if item.op_code else None
        if item.operation_code:
            mapped, note = ingest.operation_by_code(db, item.operation_code, code)
            op = mapped or op
            if note:
                notes.append(note + (f"；先按 {op.code} 记" if op else ""))
        due = due_day = None
        if item.due_at:
            local = item.due_at if item.due_at.tzinfo else item.due_at.replace(tzinfo=OPERATIONAL_TIMEZONE)
            due = local.astimezone(timezone.utc).replace(tzinfo=None)
            due_day = local.astimezone(OPERATIONAL_TIMEZONE).date()
        if job is None:
            if item.status != "open":
                continue  # finished before HR ever saw it: nothing to schedule
            client = (op.client if op else None) or src.default_client
            package, auto = None, False
            if item.work_package_code:
                package, note = ingest.package_by_code(db, item.work_package_code, code, today)
                if package is None and due_day is not None and due_day > today:
                    # released before its package starts (e.g. the day before): linked when the package is valid on the
                    # day the job is due; assigning / starting it still needs a placement on the package valid that day
                    package = ingest.package_by_code(db, item.work_package_code, code, due_day)[0]
                    note = "" if package is not None else note
                notes += [note] if note else []
                package_id = package.id if package else None
            else:
                package_id = _ingest_package(db, code, client, today)
                auto = package_id is not None
            if package is not None:  # the package names the customer (the SLA month counts the job by its package)
                from backend.models.finance import Customer
                customer = db.get(Customer, package.customer_id)
                client = (customer.name if customer else None) or client
            job = WorkJob(job_no=f"JOB-{secrets.token_hex(4).upper()}", warehouse_code=code, source="wms",
                          external_ref=item.external_ref, status="open", created_by=actor, client=client,
                          work_package_id=package_id, package_auto=auto)
            db.add(job)
            created += 1
        elif job.warehouse_code != code:
            raise HTTPException(403, "该任务属于其他仓库")
        else:
            updated += 1
            if job.status not in ("done", "cancelled") and job.work_package_id is None and item.work_package_code:
                notes.append(ingest.unlinked_note(db, item.work_package_code, code, today))   # still unlinked: why
        if job.status in ("done", "cancelled"):
            continue
        linked = db.get(WorkPackage, job.work_package_id) if job.work_package_id else None
        notes += [n for n in (ingest.delivery_model_note(item.delivery_model, linked),) if n]
        # fail closed (AÜG separation): package work HR could not link stays dispatcher-only — also on later pushes,
        # with or without the codes — until 更正 links the package; never self-pick work without the placement check
        dispatch_only = job.work_package_id is None and (ingest.needs_package(item.work_package_code, item.delivery_model)
                                                         or ingest.made_dispatch_only(job))
        if dispatch_only:
            notes.insert(0, ingest.DISPATCH_ONLY_NOTE)
        job.title, job.reference_no, job.unit = item.title.strip(), item.reference_no, item.unit
        job.self_pick = item.self_pick and not dispatch_only
        job.held_self_pick = item.self_pick if dispatch_only else None   # the source's own value, for 更正
        job.operation_type_id, job.op_label = (op.id, op.name) if op else (job.operation_type_id, job.op_label or "")
        job.planned_qty = item.planned_qty
        if item.done_qty is not None:
            job.done_qty = to_decimal(item.done_qty)
        job.due_at = due or job.due_at
        db.flush()
        note = ingest.freeze_sop(db, job, ingest.sop_ref_in(item.sop_revision))
        notes += [n for n in (note, ingest.skills_note(db, ingest.skills_in(item.required_skills), job.operation_type_id,
                                                       job.work_package_id)) if n]
        # what is still to report on this push (None when nothing is: a fixed mapping clears the note)
        # Advisory only, after the existing staffing/qualification decisions. Preserve the last
        # warning on quantity-only updates, never store the optional payload or its field values.
        if "freight" in raw:
            if manuals is None:
                manuals = ft.load_manuals(db, src.id, code)
            warning = ft.risk(raw["freight"], manuals, today)
        else:
            warning = (job.ingest_note or "").partition(ft.MARKER)[2]
        if warning:
            notes.append(ft.MARKER + warning)
        job.ingest_note = "；".join(notes)[:500] or None
        if notes:
            notes_out.append({"external_ref": item.external_ref, "job_no": job.job_no, "notes": notes})
        if item.status == "done":
            _complete(db, job, None, actor)
            closed += 1
        elif item.status == "cancelled":
            for s in open_sessions(db, job_id=job.id):
                s.ended_at, s.end_kind = utcnow(), "closed"
            job.status, job.finished_at, job.finished_by = "cancelled", utcnow(), actor
            closed += 1
    db.commit()
    invalidate()
    out: dict = {"created": created, "updated": updated, "closed": closed}
    if notes_out:
        out["notes"] = notes_out
    if errors:
        out["errors"] = errors
    return out


# ── workers (own phone, own account) ────────────────────────────────────────

def _on_site(db: Session, employee: Employee) -> Optional[ClockEvent]:
    now = datetime.now(OPERATIONAL_TIMEZONE)
    last = db.scalar(select(ClockEvent).where(ClockEvent.voided_at.is_(None), ClockEvent.employee_id == employee.id, ClockEvent.work_date == now.date())
                     .order_by(ClockEvent.work_date.desc(), ClockEvent.order_key.desc())) or _open_previous_day_in(db, employee.id, now)
    return last if last and last.clock_type == "in" else None


@router.get("/mine")
def my_jobs(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """What the worker can do now: jobs assigned to them plus open jobs at the site they clocked in at."""
    employee = _resolve_employee(user, db)
    clock = _on_site(db, employee)
    mine = {m.job_id for m in db.scalars(select(WorkJobMember).where(WorkJobMember.employee_id == employee.id)).all()}
    stmt = select(WorkJob).where(WorkJob.status.in_(["open", "in_progress", "paused"]))
    # 0.14: a person with an AÜG placement today is not offered jobs without a package to pick up
    aueg_today = unpackaged_aueg_refusal(db, None, [employee], datetime.now(OPERATIONAL_TIMEZONE).date()) is not None
    jobs = [j for j in db.scalars(stmt.order_by(WorkJob.created_at)).all()
            if j.id in mine or (clock and j.self_pick and j.warehouse_code == clock.warehouse_code
                                and (placement(db, employee.id, j.work_package_id) if j.work_package_id else not aueg_today))]
    active = db.scalar(select(WorkSession).where(WorkSession.employee_id == employee.id, WorkSession.ended_at.is_(None)))
    now = utcnow()
    from backend.services import shift_limits
    day = shift_limits.status(db, employee.id, now, clock.work_date) if clock else None
    return {"on_site": {"warehouse_code": clock.warehouse_code, "since": clock.clock_time} if clock else None,
            # 到点必须下班: hours worked today and by when to clock out (level relief / warn / limit once near the limit)
            "shift": {"worked_hours": day["worked_hours"], "limit_hours": day["limit_hours"], "level": day["level"],
                      "must_leave_at": day["must_leave_at"].isoformat() + "Z" if day["must_leave_at"] else None,
                      "rest_short": bool(day["rest_short"] and now < day["rest_ok_at"]),
                      "rest_ok_at": day["rest_ok_at"].isoformat() + "Z" if day["rest_ok_at"] else None} if day else None,
            "active_job_id": active.job_id if active else None,
            "active_since": active.started_at.isoformat() + "Z" if active else None,
            # 0.14: the reasons of the job being worked on (pause applies to it): AÜG 「等指令」, else 「等甲方放行 / 工单」
            "pause_reasons": pause_reasons_for(db, db.get(WorkJob, active.job_id) if active else None),
            "jobs": [{**job_view(db, j, now), "assigned": j.id in mine} for j in jobs]}


@router.post("/{job_id}/start")
def start(job_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Start or resume. Whatever the worker was doing before is paused as a switch."""
    employee = _resolve_employee(user, db, lock=True)
    job = _job(db, job_id, lock=True)
    if job.status in ("done", "cancelled"):
        raise HTTPException(409, "任务已结束")
    _refuse_held(job)   # also for people put on it before: no placement to check until 更正 links the package
    _refuse_aueg_unpackaged(db, job.work_package_id, [employee])   # 0.14: also for people put on it before
    clock = _on_site(db, employee)
    if not clock:
        raise HTTPException(409, "请先扫码上班打卡")
    if clock.warehouse_code != job.warehouse_code:
        raise HTTPException(409, f"你在 {clock.warehouse_code} 打卡，这个任务在 {job.warehouse_code}")
    if not any(s.job_id == job.id for s in open_sessions(db, employee_id=employee.id)):
        _refuse_past_limit(db, [employee], to_worker=True)   # the job being worked on can still be paused and finished
    member = db.scalar(select(WorkJobMember).where(WorkJobMember.job_id == job.id, WorkJobMember.employee_id == employee.id))
    if not member:
        if not job.self_pick:
            raise HTTPException(403, "这个任务需要驻仓经理分配")
        if job.work_package_id and placement(db, employee.id, job.work_package_id) is None:
            raise HTTPException(403, "这个任务属于别的客户合同，你没有派驻在这里")
    elif job.work_package_id and placement(db, employee.id, job.work_package_id) is None:
        # checked again at every start, like the qualification: the placement may have ended or moved to another package
        # since dispatch (AÜG and Werkvertrag must not mix)
        from backend.models.domain import WorkPackage
        package = db.get(WorkPackage, job.work_package_id)
        raise HTTPException(403, f"你现在没有派驻在这个任务的工作包（{package.package_no if package else job.work_package_id}）上，"
                                 "不能开工：请驻仓经理在「驻场编制」里派驻，或把任务改派给派驻在这里的人")
    # checked again at every start: an assessment may have expired or a new SOP revision been published since dispatch
    warnings = _require_qualified(db, [employee], job.operation_type_id, job.work_package_id, sop_revision_id=job.sop_revision_id)
    if not member:
        db.add(WorkJobMember(job_id=job.id, employee_id=employee.id, assigned_by=None))
    current = open_sessions(db, employee_id=employee.id)
    if any(s.job_id == job.id for s in current):
        return _with_warnings(job_view(db, job), warnings)
    end_open_sessions(db, employee.id, "switch", "other_job")
    now = utcnow()
    db.add(WorkSession(job_id=job.id, employee_id=employee.id, started_at=now))
    job.started_at = job.started_at or now
    job.status = "in_progress"
    db.commit()
    invalidate()
    return _with_warnings(job_view(db, job), warnings)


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
    if (refusal := pause_refusal(db, job, body.reason)):   # 0.14: 「等指令」 only on AÜG work
        raise HTTPException(400, refusal)
    session = _report(db, employee, job, body.qty)
    if session is None:
        raise HTTPException(409, "你当前没有在做这个任务")
    session.ended_at, session.end_kind, session.pause_reason = utcnow(), "pause", body.reason
    refresh_status(db, job)
    db.commit()
    invalidate()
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
    invalidate()
    return job_view(db, job)


# ── team leader runs a crew (workers without phones) ───────────────────────

class CrewIn(BaseModel):
    action: str = Field(pattern=r"^(start|pause|record|qty|finish)$")  # qty: report quantity, keep working; finish: stop for the day
    employee_ids: list[int] = Field(min_length=1, max_length=100)
    reason: Optional[str] = None          # pause
    qty: Optional[float] = Field(default=None, ge=0, le=10_000_000)  # total for the crew, split evenly
    start_at: Optional[str] = Field(default=None, pattern=r"^\d{2}:\d{2}$")  # record: warehouse local time today
    end_at: Optional[str] = Field(default=None, pattern=r"^\d{2}:\d{2}$")


def _attendance_intervals(db: Session, employee_id: int, code: str, day: date, now_utc: datetime) -> list[tuple[datetime, datetime]]:
    """Today's clocked periods at this site, in UTC; an open clock-in runs until now."""
    from backend.services.live_issues import _clock_utc
    events = db.scalars(select(ClockEvent).where(ClockEvent.voided_at.is_(None), ClockEvent.employee_id == employee_id, ClockEvent.work_date == day)
                        .order_by(ClockEvent.work_date, ClockEvent.order_key)).all()
    out, start = [], None
    for e in events:
        if e.clock_type == "in" and e.warehouse_code == code:
            start = _clock_utc(e)
        elif e.clock_type == "out" and start is not None:
            out.append((start, _clock_utc(e)))
            start = None
    if start is not None:
        out.append((start, now_utc))
    return out


@router.post("/{job_id}/crew")
def crew(job_id: int, body: CrewIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The team leader starts / pauses the job for several workers, or records finished work afterwards.
    Every worker must have attendance at this site today (own clock-in or the leader's roll call);
    for a recorded period it must cover the whole period. Each worker is checked on their own."""
    _dispatcher(user)
    job = _job_for(db, user, job_id, lock=True)
    code = job.warehouse_code
    require_team_member(db, user, body.employee_ids)
    warnings: list[dict] = []
    if body.action in ("start", "record"):
        _refuse_held(job)
        crew_people = db.scalars(select(Employee).where(Employee.id.in_(body.employee_ids))).all()
        _require_placed(db, crew_people, job.work_package_id)
        _refuse_aueg_unpackaged(db, job.work_package_id, crew_people)   # 0.14
        if body.action == "start":
            _refuse_past_limit(db, crew_people)   # recording finished work afterwards stays possible
        warnings = _require_qualified(db, crew_people, job.operation_type_id, job.work_package_id, sop_revision_id=job.sop_revision_id)
    if job.status in ("done", "cancelled"):
        raise HTTPException(409, "任务已结束")
    if body.action == "pause" and body.reason not in PAUSE_REASONS:
        raise HTTPException(400, "请选择暂停原因")
    if body.action == "pause" and (refusal := pause_refusal(db, job, body.reason)):   # 0.14: 「等指令」 only on AÜG work
        raise HTTPException(400, refusal)
    now = utcnow()
    local_now = datetime.now(OPERATIONAL_TIMEZONE)
    window = None
    if body.action == "record":
        if not body.start_at or not body.end_at:
            raise HTTPException(400, "补录需要开始和结束时间")
        to_utc = lambda hhmm: local_now.replace(hour=int(hhmm[:2]), minute=int(hhmm[3:]), second=0, microsecond=0).astimezone(timezone.utc).replace(tzinfo=None)  # noqa: E731
        window = (to_utc(body.start_at), to_utc(body.end_at))
        if window[1] <= window[0] or window[1] > now + timedelta(minutes=5):
            raise HTTPException(400, "补录时间段无效（结束须晚于开始，且不能在将来）")
    people = {e.id: e for e in db.scalars(select(Employee).where(Employee.id.in_(body.employee_ids), Employee.status == "active")).all()}
    done, failed = [], []
    for employee_id in dict.fromkeys(body.employee_ids):
        e = people.get(employee_id)
        if e is None:
            failed.append({"employee_id": employee_id, "error": "员工不存在或已停用"})
            continue
        intervals = _attendance_intervals(db, e.id, code, local_now.date(), now)
        if body.action == "start":
            if not any(end >= now - timedelta(minutes=1) for _, end in intervals):
                failed.append({"employee_id": e.id, "name": e.name, "error": "今天没有在本仓上班的记录，请先打卡或点名"})
                continue
            if not db.scalar(select(WorkJobMember.id).where(WorkJobMember.job_id == job.id, WorkJobMember.employee_id == e.id)):
                db.add(WorkJobMember(job_id=job.id, employee_id=e.id, assigned_by=_actor(user)))
            if not open_sessions(db, employee_id=e.id, job_id=job.id):
                end_open_sessions(db, e.id, "switch", "other_job")
                db.add(WorkSession(job_id=job.id, employee_id=e.id, started_at=now))
            job.started_at = job.started_at or now
            done.append({"employee_id": e.id, "name": e.name})
        elif body.action == "pause":
            sessions = open_sessions(db, employee_id=e.id, job_id=job.id)
            if not sessions:
                failed.append({"employee_id": e.id, "name": e.name, "error": "没有在做这个任务"})
                continue
            for s in sessions:
                s.ended_at, s.end_kind, s.pause_reason = now, "pause", body.reason
            done.append({"employee_id": e.id, "name": e.name})
        elif body.action in ("qty", "finish"):
            sessions = open_sessions(db, employee_id=e.id, job_id=job.id)
            if body.action == "finish":
                if not sessions:
                    failed.append({"employee_id": e.id, "name": e.name, "error": "没有在做这个任务"})
                    continue
                for s in sessions:
                    s.ended_at, s.end_kind = now, "finish"
            elif not sessions and not db.scalar(select(WorkSession.id).where(WorkSession.job_id == job.id, WorkSession.employee_id == e.id)):
                failed.append({"employee_id": e.id, "name": e.name, "error": "没有参与这个任务"})
                continue
            done.append({"employee_id": e.id, "name": e.name})
        else:
            if not any(a <= window[0] + timedelta(minutes=1) and b >= window[1] - timedelta(minutes=1) for a, b in intervals):
                failed.append({"employee_id": e.id, "name": e.name, "error": f"{body.start_at}–{body.end_at} 不在其今天的上班时间内"})
                continue
            if not db.scalar(select(WorkJobMember.id).where(WorkJobMember.job_id == job.id, WorkJobMember.employee_id == e.id)):
                db.add(WorkJobMember(job_id=job.id, employee_id=e.id, assigned_by=_actor(user)))
            db.add(WorkSession(job_id=job.id, employee_id=e.id, started_at=window[0], ended_at=window[1], end_kind="finish"))
            job.started_at = min(job.started_at, window[0]) if job.started_at else window[0]
            done.append({"employee_id": e.id, "name": e.name})
    db.flush()
    if body.action == "qty" and not body.qty:
        raise HTTPException(400, "请填写数量")
    if body.qty and done and body.action in ("pause", "record", "qty", "finish"):
        share = body.qty / len(done)
        ids = [d["employee_id"] for d in done]
        latest = {}
        for s in db.scalars(select(WorkSession).where(WorkSession.job_id == job.id, WorkSession.employee_id.in_(ids))
                            .order_by(WorkSession.id)).all():
            latest[s.employee_id] = s
        for s in latest.values():
            s.qty = to_decimal(float(s.qty or 0) + share)
        job.done_qty = to_decimal(float(job.done_qty or 0) + body.qty)
    refresh_status(db, job)
    db.commit()
    invalidate()
    return _with_warnings({"done": done, "failed": failed, "job": job_view(db, job, with_names=True)}, warnings)


# ── live board (task progress only) ─────────────────────────────────────────

PULSE_SLOTS = 18  # 3 hours of 10-minute slots


@router.get("/live")
def live_board(warehouse_code: Optional[str] = None, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Per warehouse: people on site / working / arrived without a job yet, and every active job with progress against
    its time limit. No names: the board can hang on a screen in the warehouse. 'idle' is a live count for dispatching
    (到岗未派活), not an activity metric; it is None at warehouses that run a WMS, where the work is not recorded in HR
    (1.9)."""
    if user.role not in BOARD_ROLES:
        raise HTTPException(403, "无权查看实时作业看板")
    visible = site_warehouse_codes(db, user)
    from backend.services.org import is_office
    codes = [w.code for w in db.scalars(select(Warehouse).where(Warehouse.status == "active").order_by(Warehouse.code)).all()
             if (visible is None or w.code in visible) and not is_office(w)]   # 组织层级: an office is no site
    if warehouse_code:
        code = warehouse_code.strip().upper()
        if code not in codes:
            raise HTTPException(403, "无权查看该仓库")
        codes = [code]
    now = utcnow()
    today = datetime.now(OPERATIONAL_TIMEZONE).date()
    events = db.scalars(select(ClockEvent).where(ClockEvent.voided_at.is_(None), ClockEvent.work_date >= today - timedelta(days=1), ClockEvent.warehouse_code.in_(codes or ["-"]))
                        .order_by(ClockEvent.employee_id, ClockEvent.work_date, ClockEvent.order_key)).all()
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
    site_rows = db.scalars(select(Warehouse).where(Warehouse.code.in_(codes or ["-"]))).all()
    names = {w.code: w.name for w in site_rows}
    wms_sites = {w.code for w in site_rows if (w.wms_mode or "none") != "none"}
    # 心电图: people working in each 10-minute slot of the last 3 hours (a flat line = work stopped)
    slots = [now - timedelta(minutes=10 * (PULSE_SLOTS - i)) for i in range(PULSE_SLOTS)]
    pulse: dict[str, list[set]] = {c: [set() for _ in slots] for c in codes}
    for emp_id, code, started, ended in db.execute(
            select(WorkSession.employee_id, WorkJob.warehouse_code, WorkSession.started_at, WorkSession.ended_at)
            .join(WorkJob, WorkJob.id == WorkSession.job_id)
            .where(WorkJob.warehouse_code.in_(codes or ["-"]), WorkSession.started_at < now,
                   (WorkSession.ended_at.is_(None)) | (WorkSession.ended_at > slots[0]))).all():
        for i, slot_start in enumerate(slots):
            if started < slot_start + timedelta(minutes=10) and (ended is None or ended > slot_start):
                pulse[code][i].add(emp_id)
    out = []
    job_ok, _ = _team_filter(db, user)
    jobs = [j for j in jobs if job_ok(j)]
    for code in codes:
        views = [job_view(db, j, now) for j in jobs if j.warehouse_code == code]
        active = [v for v in views if v["status"] in ("open", "in_progress", "paused")]
        out.append({"warehouse_code": code, "name": names.get(code, code),
                    "on_site": len(on_site.get(code, set())), "working": len(working.get(code, set())),
                    "idle": None if code in wms_sites else len(on_site.get(code, set()) - working.get(code, set())),
                    "jobs_active": len(active), "jobs_done": sum(1 for v in views if v["status"] == "done"),
                    "risk": {k: sum(1 for v in active if v["risk"] == k) for k in ("overdue", "risk", "stalled")},
                    "pulse": [len(x) for x in pulse.get(code, [])],
                    "jobs": views})
    return {"generated_at": now.isoformat() + "Z", "pulse_from": slots[0].isoformat() + "Z", "warehouses": out}


# ── 人手缺口 ────────────────────────────────────────────────────────────────

@router.get("/gaps")
def staffing_gaps(warehouse_code: Optional[str] = None, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """人手缺口预测 (services/staffing_gap): per site of the caller, how many people are short from now until when at the
    present pace, and the jobs behind it. A forecast from the live job data; nothing is stored."""
    from backend.services import shift_limits, staffing_gap
    _dispatcher(user)
    visible = site_warehouse_codes(db, user)
    codes = None if visible is None else set(visible)
    if warehouse_code:
        codes = {require_site_scope(db, user, warehouse_code)}
    job_ok, _ = _team_filter(db, user)
    names: dict[int, str] = {}
    out = []
    for site in staffing_gap.site_gaps(db, utcnow(), codes):
        jobs = [g for g in site["jobs"] if job_ok(db.get(WorkJob, g["job_id"]))]
        if not jobs:
            continue
        for g in jobs:
            for person in g["leaving"]:
                if person["employee_id"] not in names:
                    employee = db.get(Employee, person["employee_id"])
                    names[person["employee_id"]] = employee.name if employee else "?"
        out.append({"warehouse_code": site["warehouse_code"], "people_short": sum(g["people_short"] for g in jobs),
                    "short_hours": round(sum(g["short_hours"] for g in jobs), 1),
                    "until": max(g["due_at"] for g in jobs).isoformat() + "Z",
                    "jobs": [{**g, "due_at": g["due_at"].isoformat() + "Z",
                              "leaving": [{"name": names[p["employee_id"]], "at": shift_limits.local_hhmm(p["at"])} for p in g["leaving"]]}
                             for g in jobs]})
    return out


# ── problem monitor ─────────────────────────────────────────────────────────

def _issue_dict(row: LiveIssue, screen: bool) -> dict:
    from backend.services.live_issues import CATEGORY_LABELS, tier_of
    return {"id": row.id, "category": row.category, "category_label": CATEGORY_LABELS.get(row.category, row.category),
            "tier": tier_of(row.category),
            "severity": row.severity, "warehouse_code": row.warehouse_code, "title": row.title, "detail": row.detail,
            "person": None if screen else row.person, "job_id": row.job_id, "status": row.status, "owner": row.owner,
            "note": row.note, "escalation": row.escalation,
            "first_seen": row.first_seen.isoformat() + "Z", "last_seen": row.last_seen.isoformat() + "Z",
            "acked_by": row.acked_by, "closed_by": row.closed_by,
            "closed_at": row.closed_at.isoformat() + "Z" if row.closed_at else None}


def _issue_visible(db: Session, user: User, row: LiveIssue) -> bool:
    """A team leader sees problems of their packages' jobs and of the people placed on them; site-wide
    problems (data feed) stay with the site manager."""
    scope = team_leader_scope(db, user)
    if scope is None:
        return True
    if row.job_id:
        job = db.get(WorkJob, row.job_id)
        return bool(job and job.work_package_id in scope["packages"])
    return row.employee_id in scope["employee_ids"]


@router.get("/issues")
def list_issues(status: str = Query("open"), screen: bool = False, user: User = Depends(get_current_user),
                db: Session = Depends(get_db)):
    """Open problems (open + acknowledged) or today's closed ones. screen=1 hides names for a wall display."""
    from backend.services.live_issues import scan
    if user.role not in BOARD_ROLES:
        raise HTTPException(403, "无权查看问题监控")
    scan(db)
    visible = site_warehouse_codes(db, user)
    stmt = select(LiveIssue)
    if status == "open":
        stmt = stmt.where(LiveIssue.status.in_(["open", "acked"]))
    else:
        stmt = stmt.where(LiveIssue.status.in_(["resolved", "auto_closed"]), LiveIssue.closed_at >= utcnow() - timedelta(days=1))
    rows = [r for r in db.scalars(stmt.order_by(LiveIssue.first_seen.desc()).limit(500)).all()
            if (visible is None or r.warehouse_code in visible) and _issue_visible(db, user, r)]
    rank = {"bad": 0, "warn": 1}
    rows.sort(key=lambda r: (r.status != "open", rank.get(r.severity, 2), r.first_seen))
    return [_issue_dict(r, screen) for r in rows]


@router.get("/issues/weekly")
def weekly_issues(weeks: int = Query(8, ge=1, le=26), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """1.9 weekly tier: problem counts per week × warehouse × category. Trends only, no names."""
    from backend.services.live_issues import weekly_report
    if user.role not in BOARD_ROLES:
        raise HTTPException(403, "无权查看问题监控")
    visible = site_warehouse_codes(db, user)
    return weekly_report(db, weeks, None if visible is None else set(visible))


class IssueActionIn(BaseModel):
    action: str = Field(pattern=r"^(ack|assign|resolve)$")
    owner: Optional[str] = Field(default=None, max_length=100)          # free text (older clients)
    owners: Optional[list[str]] = Field(default=None, max_length=5)     # usernames picked from the directory; wins over owner
    note: Optional[str] = Field(default=None, max_length=500)


def _owner_text(names: list[str], limit: int = 100) -> str:
    """Display names joined by '、', cut to the column width without breaking a name in half."""
    text = "、".join(names)
    if len(text) <= limit:
        return text
    out = ""
    for n in names:
        candidate = f"{out}、{n}" if out else n
        if len(candidate) + 1 > limit:
            break
        out = candidate
    return (out or names[0][:limit - 1]) + "…"


@router.post("/issues/{issue_id}")
def act_on_issue(issue_id: int, body: IssueActionIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _dispatcher(user)
    row = db.get(LiveIssue, issue_id)
    if row is None:
        raise HTTPException(404, "问题不存在")
    if row.warehouse_code:
        require_site_scope(db, user, row.warehouse_code)
    if row.status in ("resolved", "auto_closed"):
        raise HTTPException(409, "问题已关闭")
    now = utcnow()
    if body.note:
        row.note = body.note.strip()
    if body.action in ("ack", "assign") and row.status == "open":
        row.status, row.acked_by, row.acked_at = "acked", _actor(user), now
    if body.action == "assign":
        if body.owners:
            from backend.models.message import SystemMessage
            from backend.routers.directory import clean_usernames, load_people
            people = load_people(db, clean_usernames(body.owners, 5))
            row.owner = _owner_text([p.display_name or p.username for p in people])
            where = " · ".join(x for x in (row.warehouse_code, row.detail) if x)
            for p in people:
                db.add(SystemMessage(sender=user.username, sender_display=_actor(user), recipient=p.username,
                                     subject=f"问题交给你处理：{row.title}"[:200],
                                     body=f"{_actor(user)} 把这个问题交给你：{row.title}\n{where}\n到「问题监控」处理，处理完点「处理完」。",
                                     msg_type="task", priority="high" if row.severity == "bad" else "normal"))
        elif (body.owner or "").strip():
            row.owner = body.owner.strip()
        else:
            raise HTTPException(400, "请选择负责人")
    if body.action == "resolve":
        from backend.services.live_issues import CASE_ROLES, STICKY_CATEGORIES
        if row.category in STICKY_CATEGORIES:
            # 超时未下班: in the site manager's name — closed by a manager, with the reason in writing
            if user.role not in CASE_ROLES:
                raise HTTPException(403, "这个案件要由驻仓经理（或区域经理、运营总监）写明原因后关闭")
            if len((body.note or "").strip()) < 10:
                raise HTTPException(400, "请写明为什么没有按时换下来、以后怎么避免（至少 10 个字）")
        if not (body.note or "").strip():
            raise HTTPException(400, "请写明处理结果")
        row.status, row.closed_by, row.closed_at = "resolved", _actor(user), now
    db.commit()
    return _issue_dict(row, False)


# ── statistics ──────────────────────────────────────────────────────────────

@router.get("/stats")
def work_stats(date_from: Optional[date] = None, date_to: Optional[date] = None, warehouse_code: Optional[str] = None,
               user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Team level, no individual ranking: jobs, on-time rate, quantity, units per hour vs standard,
    job hours vs clocked hours (utilization), pause reasons, per warehouse / operation / day."""
    from backend.services.live_issues import _clock_utc
    from backend.services.work_jobs import PAUSE_REASONS, deadline
    if user.role not in BOARD_ROLES:
        raise HTTPException(403, "无权查看统计看板")
    today = datetime.now(OPERATIONAL_TIMEZONE).date()
    date_to = date_to or today
    date_from = date_from or date_to
    if date_from > date_to or (date_to - date_from).days > 92:
        raise HTTPException(400, "日期范围无效（最多 93 天）")
    visible = site_warehouse_codes(db, user)
    codes = None if visible is None else set(visible)
    if warehouse_code:
        code = warehouse_code.strip().upper()
        if codes is not None and code not in codes:
            raise HTTPException(403, "无权查看该仓库")
        codes = {code}
    start = datetime.combine(date_from, datetime.min.time(), tzinfo=OPERATIONAL_TIMEZONE).astimezone(timezone.utc).replace(tzinfo=None)
    end = datetime.combine(date_to + timedelta(days=1), datetime.min.time(), tzinfo=OPERATIONAL_TIMEZONE).astimezone(timezone.utc).replace(tzinfo=None)
    local_day = lambda dt: dt.replace(tzinfo=timezone.utc).astimezone(OPERATIONAL_TIMEZONE).date().isoformat()  # noqa: E731
    in_scope = (lambda c: True) if codes is None else (lambda c: c in codes)  # noqa: E731

    job_ok, person_ok = _team_filter(db, user)
    jobs = [j for j in db.scalars(select(WorkJob).where(WorkJob.status == "done", WorkJob.finished_at >= start, WorkJob.finished_at < end)).all()
            if in_scope(j.warehouse_code) and job_ok(j)]
    sessions = db.execute(select(WorkSession, WorkJob).join(WorkJob, WorkJob.id == WorkSession.job_id)
                          .where(WorkSession.started_at < end, (WorkSession.ended_at.is_(None)) | (WorkSession.ended_at > start))).all()
    sessions = [(s, j) for s, j in sessions if in_scope(j.warehouse_code) and job_ok(j)]
    now = utcnow()
    hours_of = lambda s: max(0.0, (min(s.ended_at or now, end) - max(s.started_at, start)).total_seconds() / 3600)  # noqa: E731

    by_wh: dict[str, dict] = {}
    by_op: dict[str, dict] = {}
    by_day: dict[str, dict] = {}
    blank = lambda: {"jobs_done": 0, "on_time": 0, "with_limit": 0, "qty": 0.0, "job_hours": 0.0, "clock_hours": 0.0}  # noqa: E731
    std = {}
    for j in jobs:
        due = deadline(db, j)
        for bucket in (by_wh.setdefault(j.warehouse_code, blank()), by_op.setdefault(j.op_label or "其他作业", blank()),
                       by_day.setdefault(local_day(j.finished_at), blank())):
            bucket["jobs_done"] += 1
            bucket["qty"] += float(j.done_qty or 0)
            if due:
                bucket["with_limit"] += 1
                bucket["on_time"] += 1 if j.finished_at <= due else 0
        if j.operation_type_id and (j.op_label or "其他作业") not in std:
            op = db.get(OperationType, j.operation_type_id)
            std[j.op_label or "其他作业"] = op.standard_uph if op else 0
    for s, j in sessions:
        h = hours_of(s)
        by_wh.setdefault(j.warehouse_code, blank())["job_hours"] += h
        by_op.setdefault(j.op_label or "其他作业", blank())["job_hours"] += h
        by_day.setdefault(local_day(max(s.started_at, start)), blank())["job_hours"] += h
    # clocked hours: in → out pairs (an open shift counts up to now)
    events = db.scalars(select(ClockEvent).where(ClockEvent.voided_at.is_(None), ClockEvent.work_date >= date_from - timedelta(days=1), ClockEvent.work_date <= date_to)
                        .order_by(ClockEvent.employee_id, ClockEvent.work_date, ClockEvent.order_key)).all()
    open_in: dict[int, ClockEvent] = {}
    for e in events:
        if e.clock_type == "in":
            open_in[e.employee_id] = e
        elif e.employee_id in open_in:
            i = open_in.pop(e.employee_id)
            if in_scope(i.warehouse_code) and person_ok(i.employee_id) and date_from <= i.work_date <= date_to:
                h = max(0.0, (_clock_utc(e) - _clock_utc(i)).total_seconds() / 3600)
                by_wh.setdefault(i.warehouse_code, blank())["clock_hours"] += h
                by_day.setdefault(i.work_date.isoformat(), blank())["clock_hours"] += h
    for i in open_in.values():
        if in_scope(i.warehouse_code) and person_ok(i.employee_id) and date_from <= i.work_date <= date_to:
            h = max(0.0, (now - _clock_utc(i)).total_seconds() / 3600)
            by_wh.setdefault(i.warehouse_code, blank())["clock_hours"] += h
            by_day.setdefault(i.work_date.isoformat(), blank())["clock_hours"] += h
    # pause reasons: gap from a pause to the same worker's next session (capped at 4 h)
    pauses: dict[str, dict] = {}
    by_emp: dict[int, list] = {}
    for s, _ in sessions:
        by_emp.setdefault(s.employee_id, []).append(s)
    for items in by_emp.values():
        items.sort(key=lambda x: x.started_at)
        for a, b in zip(items, items[1:] + [None]):
            if a.end_kind == "pause" and a.ended_at:
                gap = ((b.started_at if b else min(now, a.ended_at + timedelta(hours=4))) - a.ended_at).total_seconds() / 60
                p = pauses.setdefault(a.pause_reason or "other", {"reason": PAUSE_REASONS.get(a.pause_reason or "other", a.pause_reason), "count": 0, "minutes": 0.0})
                p["count"] += 1
                p["minutes"] += max(0.0, min(gap, 240))

    def finish(d: dict, key_name: str, extra=None) -> list[dict]:
        rows = []
        for k, v in sorted(d.items()):
            row = {key_name: k, **{x: round(y, 1) if isinstance(y, float) else y for x, y in v.items()},
                   "on_time_rate": round(v["on_time"] / v["with_limit"], 3) if v["with_limit"] else None,
                   "utilization": round(v["job_hours"] / v["clock_hours"], 3) if v["clock_hours"] else None,
                   # under 6 minutes of recorded work a rate is noise (e.g. a job closed right after starting)
                   "uph": round(v["qty"] / v["job_hours"], 1) if v["job_hours"] >= 0.1 else None}
            if extra:
                row.update(extra(k))
            rows.append(row)
        return rows

    total = blank()
    for v in by_wh.values():
        for k in total:
            total[k] += v[k]
    return {"date_from": date_from.isoformat(), "date_to": date_to.isoformat(),
            "total": finish({"all": total}, "key")[0],
            "warehouses": finish(by_wh, "warehouse_code"),
            "operations": finish(by_op, "operation", lambda k: {"standard_uph": std.get(k) or None}),
            "days": finish(by_day, "day"),
            "pauses": sorted(({**p, "minutes": round(p["minutes"])} for p in pauses.values()), key=lambda p: -p["minutes"])}
