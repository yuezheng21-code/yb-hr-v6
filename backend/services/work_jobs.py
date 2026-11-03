"""Live work rules: who is on which job, job status, time limits and risk.

A job's time limit comes from its own due time, else from its time limit in minutes (or the
operation type's) counted from the first start. Without either, the operation type's standard
units per hour give an expected duration that is used for the risk forecast only."""
from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models.operation import OperationType
from backend.models.work_job import WorkJob, WorkJobMember, WorkSession

PAUSE_REASONS = {"wait_goods": "等货", "wait_truck": "等车 / 等柜", "equipment": "设备故障", "break": "休息",
                 "other_job": "调去别的任务", "waiting_instruction": "等指令", "waiting_release": "等甲方放行 / 工单",
                 "other": "其他"}
STALL_MINUTES = 15  # a started job with nobody working for this long is shown as stalled

# 0.14 (A:0.5, G20): 「等指令」 only on AÜG work — there the client directs the leased workers. On Werk / Dienst work the
# client never instructs our people; what is waited for is the work (the client's release or work order): 「等甲方放行 /
# 工单」. A job without a package counts as not AÜG (a worker with an AÜG placement that day may not take it, 0.14).
# PAUSE_REASONS keeps both labels for showing old pauses and statistics.
_AUEG_PAUSES = ("wait_goods", "wait_truck", "equipment", "break", "other_job", "waiting_instruction", "other")
_WERK_PAUSES = ("wait_goods", "wait_truck", "equipment", "break", "other_job", "waiting_release", "other")
PAUSE_REFUSED = {"waiting_instruction": "承揽 / 服务的活没有「等指令」：甲方不给我们的人下指令，等的是甲方放行或工单，请选「等甲方放行 / 工单」",
                 "waiting_release": "派遣的活由甲方指挥，等的是甲方的指令，请选「等指令」"}


def job_delivery_model(db: Session, job: WorkJob) -> Optional[str]:
    """aueg / werkvertrag / dienstvertrag of the job's work package (its contract's model when that differs: either AÜG
    counts as AÜG), None without a package."""
    if not job.work_package_id:
        return None
    from backend.models.domain import CustomerContract, WorkPackage
    package = db.get(WorkPackage, job.work_package_id)
    if package is None:
        return None
    contract = db.get(CustomerContract, package.customer_contract_id) if package.customer_contract_id else None
    models = {package.delivery_model, getattr(contract, "delivery_model", None)} - {None}
    return "aueg" if "aueg" in models else package.delivery_model


def pause_reasons_for(db: Session, job: Optional[WorkJob]) -> dict[str, str]:
    """The pause reasons offered on this job (ordered): AÜG keeps 「等指令」, everything else has 「等甲方放行 / 工单」."""
    keys = _AUEG_PAUSES if job is not None and job_delivery_model(db, job) == "aueg" else _WERK_PAUSES
    return {k: PAUSE_REASONS[k] for k in keys}


def pause_refusal(db: Session, job: WorkJob, reason: Optional[str]) -> Optional[str]:
    """Why ``reason`` is not a pause reason of this job (None = fine)."""
    if reason in pause_reasons_for(db, job):
        return None
    return PAUSE_REFUSED.get(reason or "", "请选择暂停原因")


def aueg_placements_on(db: Session, employee_id: int, day) -> list:
    """The person's AÜG placements (WorkAssignment, planned or active) covering ``day``: on a package whose own model or
    whose contract's model is aueg (any package status but cancelled). 0.14 (A:D3 / G05 smallest cut, full version in 7.6):
    such a person does not take a job without a package that day."""
    from sqlalchemy import or_
    from backend.models.domain import CustomerContract, WorkAssignment, WorkPackage
    rows = db.execute(select(WorkAssignment, WorkPackage)
                      .join(WorkPackage, WorkPackage.id == WorkAssignment.work_package_id)
                      .outerjoin(CustomerContract, CustomerContract.id == WorkPackage.customer_contract_id)
                      .where(WorkAssignment.employee_id == employee_id,
                             WorkAssignment.status.in_(("planned", "active")),
                             WorkAssignment.effective_from <= day,
                             or_(WorkAssignment.effective_until.is_(None), WorkAssignment.effective_until >= day),
                             WorkPackage.status != "cancelled",
                             or_(WorkPackage.delivery_model == "aueg", CustomerContract.delivery_model == "aueg"))
                      .order_by(WorkAssignment.id)).all()
    return [package for _, package in rows]


def unpackaged_aueg_refusal(db: Session, package_id: Optional[int], people, day) -> Optional[str]:
    """403 text when the job has no work package (``package_id`` None) and one of ``people`` has an AÜG placement on
    ``day`` (None = fine)."""
    if package_id:
        return None
    hits = []
    for e in people:
        packages = aueg_placements_on(db, e.id, day)
        if packages:
            hits.append(f"{e.name}（{'、'.join(dict.fromkeys(p.package_no for p in packages))}）")
    if not hits:
        return None
    return (f"{'、'.join(hits)} {day:%d.%m.%Y} 有派遣驻场，不能接没挂工作包的任务：派遣工只做派遣工作包里的活（派遣和承揽不混用，"
            "§ 1 AÜG）。请先在「现场派工 › 更正」把任务挂到对应的工作包，或者派给当天没有派遣驻场的人")


def utcnow() -> datetime:
    return datetime.utcnow()


def open_sessions(db: Session, *, employee_id: Optional[int] = None, job_id: Optional[int] = None) -> list[WorkSession]:
    stmt = select(WorkSession).where(WorkSession.ended_at.is_(None))
    if employee_id is not None:
        stmt = stmt.where(WorkSession.employee_id == employee_id)
    if job_id is not None:
        stmt = stmt.where(WorkSession.job_id == job_id)
    return list(db.scalars(stmt.with_for_update()).all())


def refresh_status(db: Session, job: WorkJob) -> None:
    if job.status in ("done", "cancelled"):
        return
    db.flush()
    if open_sessions(db, job_id=job.id):
        job.status = "in_progress"
    elif job.started_at:
        job.status = "paused"
    else:
        job.status = "open"


def end_open_sessions(db: Session, employee_id: int, kind: str, reason: Optional[str] = None) -> list[WorkSession]:
    """Close what this worker is doing (pause, switch to another job, clock-out)."""
    now = utcnow()
    closed = open_sessions(db, employee_id=employee_id)
    for session in closed:
        session.ended_at, session.end_kind, session.pause_reason = now, kind, reason
    for job_id in {s.job_id for s in closed}:
        refresh_status(db, db.get(WorkJob, job_id))
    return closed


def deadline(db: Session, job: WorkJob) -> Optional[datetime]:
    if job.due_at:
        return job.due_at
    minutes = job.sla_minutes
    if minutes is None and job.operation_type_id:
        op = db.get(OperationType, job.operation_type_id)
        minutes = op.sla_minutes if op else None
    if minutes and job.started_at:
        return job.started_at + timedelta(minutes=minutes)
    return None


def expected_minutes(db: Session, job: WorkJob, crew: int) -> Optional[float]:
    """Standard duration from the operation type's units per hour, for the planned quantity and crew."""
    op = db.get(OperationType, job.operation_type_id) if job.operation_type_id else None
    if not op or not op.standard_uph or not job.planned_qty:
        return None
    return float(job.planned_qty) / (float(op.standard_uph) * max(1, crew)) * 60


def _package_no(db, package_id):
    if not package_id:
        return None
    from backend.models.domain import WorkPackage
    package = db.get(WorkPackage, package_id)
    return f"{package.package_no} · {package.name}" if package else None


def _sop_ref(job: WorkJob) -> Optional[dict]:
    from backend.services.work_job_ingest import sop_ref_view
    return sop_ref_view(job)


def job_view(db: Session, job: WorkJob, now: Optional[datetime] = None, *, with_names: bool = False) -> dict:
    """Progress, time used against the limit and a risk level. Names only for managers, never for the big screen."""
    from backend.models.employee import Employee
    now = now or utcnow()
    sessions = list(db.scalars(select(WorkSession).where(WorkSession.job_id == job.id)).all())
    members = list(db.scalars(select(WorkJobMember).where(WorkJobMember.job_id == job.id)).all())
    working = [s for s in sessions if s.ended_at is None]
    planned = float(job.planned_qty) if job.planned_qty is not None else None
    done = float(job.done_qty or 0)
    progress = min(1.0, done / planned) if planned else None
    due = deadline(db, job)
    started = job.started_at
    expected = expected_minutes(db, job, len(working) or len(members))
    elapsed_min = (now - started).total_seconds() / 60 if started else 0.0
    time_used = None
    if due and started:
        total = max(1.0, (due - started).total_seconds() / 60)
        time_used = min(1.5, elapsed_min / total)
    elif expected and started:
        time_used = min(1.5, elapsed_min / max(1.0, expected))
    last_end = max((s.ended_at for s in sessions if s.ended_at), default=None)
    idle_min = (now - last_end).total_seconds() / 60 if not working and last_end else 0.0
    projected = None
    if started and progress and progress > 0 and job.status not in ("done", "cancelled"):
        projected = started + (now - started) / progress
    if job.status == "done":
        risk = "late" if due and job.finished_at and job.finished_at > due else "done"
    elif job.status == "cancelled":
        risk = "cancelled"
    elif due and now > due:
        risk = "overdue"
    elif job.status == "paused" and idle_min >= STALL_MINUTES:
        risk = "stalled"
    elif (due and projected and projected > due) or (time_used is not None and time_used > 0.5 and (progress or 0) < time_used * 0.6):
        risk = "risk"
    elif job.status == "open" and due and (due - now) < timedelta(minutes=30):
        risk = "risk"
    else:
        risk = "ok" if started else "waiting"
    view = {
        "id": job.id, "job_no": job.job_no, "warehouse_code": job.warehouse_code, "client": job.client,
        "operation_type_id": job.operation_type_id, "op_label": job.op_label, "title": job.title,
        "reference_no": job.reference_no, "source": job.source, "external_ref": job.external_ref,
        "work_package_id": job.work_package_id, "package_no": _package_no(db, job.work_package_id),
        "planned_qty": planned, "done_qty": done, "unit": job.unit, "status": job.status,
        "sla_minutes": job.sla_minutes, "due_at": due.isoformat() + "Z" if due else None,
        "self_pick": job.self_pick, "created_at": job.created_at.isoformat() + "Z" if job.created_at else None,
        "started_at": started.isoformat() + "Z" if started else None,
        "finished_at": job.finished_at.isoformat() + "Z" if job.finished_at else None,
        "progress": round(progress, 3) if progress is not None else None,
        "time_used": round(time_used, 3) if time_used is not None else None,
        "expected_minutes": round(expected) if expected else None,
        "projected_finish": projected.isoformat() + "Z" if projected else None,
        "crew_working": len(working), "crew_total": len(members), "idle_minutes": round(idle_min),
        "risk": risk,
        # P0-3 / P0-5: the SOP revision frozen on the job ({id, code, no, sha256, source, matched}) and what ingest could
        # not take over (unknown package / operation code …)
        "sop_revision_id": job.sop_revision_id, "sop_revision": _sop_ref(job), "ingest_note": job.ingest_note,
        # 0.14: the pause reasons this job offers ([key, label], ordered) — AÜG 「等指令」, otherwise 「等甲方放行 / 工单」
        "pause_reasons": [[k, label] for k, label in pause_reasons_for(db, job).items()],
    }
    if with_names:
        people = {e.id: e for e in db.scalars(select(Employee).where(Employee.id.in_([m.employee_id for m in members] or [-1]))).all()}
        work_min: dict[int, float] = {}
        for s in sessions:
            work_min[s.employee_id] = work_min.get(s.employee_id, 0.0) + ((s.ended_at or now) - s.started_at).total_seconds() / 60
        view["members"] = [{"employee_id": m.employee_id, "name": people[m.employee_id].name if m.employee_id in people else "?",
                            "emp_no": people[m.employee_id].emp_no if m.employee_id in people else "",
                            "working": any(s.employee_id == m.employee_id for s in working),
                            "minutes": round(work_min.get(m.employee_id, 0.0)), "assigned_by": m.assigned_by} for m in members]
    return view


def worked_hours(db: Session, job: WorkJob) -> dict[int, tuple[float, float]]:
    """Per worker: (hours on this job, quantity they reported)."""
    out: dict[int, tuple[float, float]] = {}
    for s in db.scalars(select(WorkSession).where(WorkSession.job_id == job.id)).all():
        hours, qty = out.get(s.employee_id, (0.0, 0.0))
        end = s.ended_at or utcnow()
        out[s.employee_id] = (hours + (end - s.started_at).total_seconds() / 3600, qty + float(s.qty or 0))
    return out


def to_decimal(value) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"))


def migrate_worker_tasks(db) -> int:
    """The old one-person task offers (仓库终端 · 派发任务) become crew jobs: one job per open offer,
    its worker assigned. The offer is closed with a note pointing to the job. Safe to run repeatedly."""
    import secrets
    from sqlalchemy import select
    from backend.models.domain import WarehouseTask
    from backend.models.operation import OperationType
    from backend.models.work_job import WorkJob, WorkJobMember
    moved = 0
    for t in db.scalars(select(WarehouseTask).where(WarehouseTask.status.in_(["offered", "accepted"]))).all():
        op = db.get(OperationType, t.operation_type_id)
        job = WorkJob(job_no=f"JOB-{secrets.token_hex(4).upper()}", warehouse_code=t.warehouse_code, client=op.client if op else None,
                      operation_type_id=t.operation_type_id, op_label=op.name if op else "", title=t.title,
                      reference_no=t.reference_no, source="manual", planned_qty=t.expected_qty,
                      unit=op.unit if op and op.unit else "", self_pick=False, status="open", created_by=f"转自 {t.task_no}")
        db.add(job)
        db.flush()
        db.add(WorkJobMember(job_id=job.id, employee_id=t.employee_id, assigned_by=f"转自 {t.task_no}"))
        t.status = "cancelled"
        t.worker_note = ((t.worker_note or "") + f" 已转入作业任务 {job.job_no}").strip()[:1000]
        moved += 1
    db.commit()
    return moved
