"""人手缺口预测 (owner, 2026-11-18: 「需要更多的临时工来替岗，供应商的反应要迅速」): the relief has to be called while there is
still time to come, so the trigger is not 「somebody has worked 9 hours」 but 「the work will not be done」.

For every job with a quantity and a time limit that has been running for a while: what is left, at which pace
(the job's own so far: quantity per person-hour; before anything is reported, the standard of the operation type), how
many person-hours that needs — against the person-hours the people working on it can still give before the deadline
(each only until their own daily limit, services/shift_limits). What is missing, divided by the time left, is the number
of people short from now. Per site the jobs add up (they run at the same time).

A forecast, not a record: nothing is stored here. Jobs without a planned quantity or without a time limit, and sites
whose work runs in a WMS (no progress in HR), give no forecast — there the site manager asks for people by hand."""
from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models.work_job import WorkJob, WorkSession

WARM_UP = timedelta(minutes=30)      # a job younger than this has no pace of its own worth extrapolating
MIN_WINDOW = timedelta(minutes=20)   # with less time left nobody can be called in any more
MIN_SHORT_HOURS = 0.5                # less than half a person-hour missing is noise


def _person_hours(sessions, now: datetime) -> float:
    return sum(((s.ended_at or now) - s.started_at).total_seconds() for s in sessions) / 3600


def job_gap(db: Session, job: WorkJob, now: datetime, leave_at: Optional[dict] = None) -> Optional[dict]:
    """The forecast for one active job, or None when there is nothing to say (see the module text). ``leave_at``:
    employee id → when that person reaches the daily limit (naive UTC), cached by the caller."""
    from backend.models.operation import OperationType
    from backend.services import shift_limits
    from backend.services.work_jobs import deadline
    if job.status not in ("in_progress", "paused") or not job.planned_qty or not job.started_at:
        return None
    due = deadline(db, job)
    if due is None or due - now < MIN_WINDOW or now - job.started_at < WARM_UP:
        return None
    planned, done = float(job.planned_qty), float(job.done_qty or 0)
    remaining = planned - done
    if remaining <= 0:
        return None
    sessions = list(db.scalars(select(WorkSession).where(WorkSession.job_id == job.id)).all())
    spent = _person_hours(sessions, now)
    op = db.get(OperationType, job.operation_type_id) if job.operation_type_id else None
    if done > 0 and spent >= 0.25:
        pace, pace_from = done / spent, "own"
    elif op is not None and op.standard_uph:
        pace, pace_from = float(op.standard_uph), "standard"
    else:
        return None
    needed = remaining / pace
    window = (due - now).total_seconds() / 3600
    available, leaving = 0.0, []
    for s in sessions:
        if s.ended_at is not None:
            continue
        if leave_at is not None and s.employee_id in leave_at:
            leave = leave_at[s.employee_id]
        else:
            state = shift_limits.status(db, s.employee_id, now)
            leave = state["must_leave_at"] if state else None
            if leave_at is not None:
                leave_at[s.employee_id] = leave
        until = min(due, leave) if leave is not None else due
        available += max(0.0, (until - now).total_seconds() / 3600)
        if leave is not None and leave < due:
            leaving.append({"employee_id": s.employee_id, "at": leave})
    short = needed - available
    if short < MIN_SHORT_HOURS:
        return None
    return {"job_id": job.id, "job_no": job.job_no, "title": job.title, "warehouse_code": job.warehouse_code,
            "work_package_id": job.work_package_id, "operation_type_id": job.operation_type_id,
            "due_at": due, "remaining_qty": round(remaining, 2), "unit": job.unit,
            "pace": round(pace, 2), "pace_from": pace_from, "needed_hours": round(needed, 1),
            "available_hours": round(available, 1), "short_hours": round(short, 1),
            "people_short": max(1, math.ceil(short / window - 1e-9)), "crew_working": sum(1 for s in sessions if s.ended_at is None),
            "leaving": leaving}


def site_gaps(db: Session, now: datetime, codes: Optional[set] = None) -> list[dict]:
    """Per site with a gap: how many people are short from now until when, and the jobs behind it."""
    jobs = db.scalars(select(WorkJob).where(WorkJob.status.in_(["in_progress", "paused"])).order_by(WorkJob.id)).all()
    leave_at: dict[int, Optional[datetime]] = {}
    sites: dict[str, dict] = {}
    for job in jobs:
        if codes is not None and job.warehouse_code not in codes:
            continue
        gap = job_gap(db, job, now, leave_at)
        if gap is None:
            continue
        site = sites.setdefault(job.warehouse_code, {"warehouse_code": job.warehouse_code, "people_short": 0, "short_hours": 0.0,
                                                     "until": gap["due_at"], "jobs": []})
        site["people_short"] += gap["people_short"]
        site["short_hours"] = round(site["short_hours"] + gap["short_hours"], 1)
        site["until"] = max(site["until"], gap["due_at"])
        site["jobs"].append(gap)
    return sorted(sites.values(), key=lambda s: (-s["people_short"], s["warehouse_code"]))
