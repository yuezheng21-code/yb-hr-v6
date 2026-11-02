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
                 "other_job": "调去别的任务", "waiting_instruction": "等指令", "other": "其他"}
STALL_MINUTES = 15  # a started job with nobody working for this long is shown as stalled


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
