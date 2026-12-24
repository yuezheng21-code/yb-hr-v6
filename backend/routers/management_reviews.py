"""Management development: independent case assessments and monthly reviews."""
from calendar import monthrange
from collections import defaultdict
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.employee import Employee
from backend.models.management_review import ManagementReviewEvent as Event
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.services.access import (
    business_date, effective_warehouse_codes, permissions, require_permission, scoped_employees,
)
from backend.services.management_review_rules import DIMENSIONS, GRADES, rubric, summarize_review
from backend.services.verification_cases import timesheet_tripartite_verified_condition

router = APIRouter(prefix="/api/v1/management/reviews", tags=["management-reviews"])
SUPERVISORS = {"mgr", "warehouse_manager", "regional_manager", "operations_director",
               "chair", "ceo", "admin", "hr", "wh"}
EXTERNAL = {"supplier", "client", "prospective_client", "applicant", "terminated"}
Track = Literal["assessment", "monthly"]
Note = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=1200)]
Score = Annotated[int, Field(strict=True, ge=0, le=100)]


class Step(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(strict=True, ge=0)
    grade: Literal["P4", "P5", "P6", "P7", "P8", "P9"]
    action: Literal["plan", "answer", "reflect", "evaluate", "approve", "return",
                    "acknowledge", "dispute", "defer"]
    note: Note
    answers: list[Note] | None = Field(default=None, min_length=3, max_length=3)
    ratings: dict[str, Score] | None = None
    observations: dict[str, Note] | None = None


def period_bounds(period):
    try:
        start = date.fromisoformat(period + "-01")
    except ValueError:
        raise HTTPException(422, "Invalid month")
    if start.isoformat()[:7] != period or start.year < 2000 or start > business_date():
        raise HTTPException(422, "Invalid month")
    return start, start.replace(day=monthrange(start.year, start.month)[1])


def roster(db, actor, end, employee_id=None):
    if (actor.role in {"client", "sup"} or actor.account_category in EXTERNAL
            or actor.bound_supplier_id is not None or getattr(actor, "_acting", None)):
        raise HTTPException(403, "Use your own internal account")
    require_permission(actor, "management.report.read")
    keys = permissions(actor)
    hr = actor.role in {"hr", "admin"} and ("*" in keys or "personnel.approve" in keys)
    manager = actor.role in SUPERVISORS and ("*" in keys or "management.report.write" in keys)
    stmt = select(Employee, User).outerjoin(User, Employee.user_id == User.id).where(
        Employee.grade.in_(GRADES), Employee.status == "active",
        Employee.source_type == "own", Employee.supplier_id.is_(None), or_(Employee.join_date.is_(None), Employee.join_date <= end),
        or_(User.id.is_(None), ~User.role.in_(["client", "sup"])),
        or_(User.id.is_(None), ~User.account_category.in_(EXTERNAL)),
        User.bound_supplier_id.is_(None),
    )
    if employee_id is not None:
        stmt = stmt.where(Employee.id == employee_id)
    own = Employee.user_id == actor.id
    if hr or manager:
        scoped = scoped_employees(select(Employee.id), actor).correlate(None)
        access = Employee.id.in_(scoped)
        codes = effective_warehouse_codes(db, actor)
        if codes is not None:
            access = access & Employee.primary_warehouse.in_(codes)
        if not hr:
            access = access & (User.manager_user_id == actor.id)
        stmt = stmt.where(or_(own, access))
    else:
        stmt = stmt.where(own)
    for emp, account in db.execute(stmt.order_by(Employee.grade, Employee.emp_no)):
        mine = emp.user_id == actor.id
        supervisor = bool(not mine and manager and account and account.manager_user_id == actor.id)
        yield emp, account, mine, supervisor, hr and not mine


def scope(emp):
    return dict(subject=emp.user_id, site=emp.primary_warehouse, line=emp.biz_line,
                entity=emp.entity_id, grade=emp.grade)


def available(row, event, track, closed, actor):
    emp, account, mine, supervisor, hr = row
    if not account or not account.is_active:
        return [], "account"
    if event and event.snapshot["scope"] != scope(emp):
        return [], "scope"
    state = event.state if event else "new"
    if state == "locked":
        return [], None
    if state == "new":
        if track == "assessment":
            return (["answer"] if mine else []), None
        return (["plan"] if supervisor or hr else []), None
    if state == "planned":
        return (["reflect"] if mine and closed else []), None if closed else "open"
    if state == "manager":
        return (["evaluate", "defer"] if supervisor else []), None
    if state == "hr" and hr and event.actor_id != actor.id:
        return ["approve", "return"], None
    if state == "published" and mine:
        return ["acknowledge", "dispute"], None
    if state == "disputed" and hr and event.snapshot["evaluator"] != actor.id:
        return ["return"], None
    return [], None


def latest(db, period, ids):
    last = select(func.max(Event.id)).where(
        Event.period == period, Event.employee_id.in_(ids)
    ).group_by(Event.employee_id, Event.track)
    return {(e.employee_id, e.track): e for e in db.scalars(select(Event).where(Event.id.in_(last)))}


def public_view(event, mine):
    if not event:
        return {}
    data = dict(event.snapshot)
    for key in ("scope", "evaluator"):
        data.pop(key, None)
    if mine and event.state in {"hr", "manager"}:
        for key in ("evaluation", "returned", "approval"):
            data.pop(key, None)
    return data


@router.get("/{period}")
def board(period: str, response: Response, db=Depends(get_db), actor=Depends(get_current_user)):
    _, end = period_bounds(period)
    response.headers["Cache-Control"] = "private, no-store"
    rows = list(roster(db, actor, end))
    events = latest(db, period, [r[0].id for r in rows])
    history = defaultdict(list)
    ids = [r[0].id for r in rows]
    changes = select(Event.employee_id, Event.track, Event.version, Event.action, Event.created_at)
    changes = changes.where(Event.period == period, Event.employee_id.in_(ids)).order_by(Event.version)
    for eid, kind, version, action, when in db.execute(changes):
        history[eid, kind].append({"version": version, "action": action, "when": when.isoformat() + "Z"})
    result = []
    for row in rows:
        emp, account, mine, supervisor, hr = row
        item = dict(id=emp.id, name=emp.name, grade=emp.grade, site=emp.primary_warehouse,
                    mine=mine, no_manager=not (account and account.manager_user_id
                                               and account.manager_user_id != account.id))
        for track in ("assessment", "monthly"):
            ev = events.get((emp.id, track))
            actions, warning = available(row, ev, track, end < business_date(), actor)
            if warning in {"scope", "account"}:
                ev = None
            timeline = history[emp.id, track] if ev else []
            if mine and ev and ev.state in {"hr", "manager"}:
                timeline = [e for e in timeline if e["action"] in {"plan", "reflect", "answer", "dispute"}]
            item[track] = dict(history=timeline, state=ev.state if ev else "new", version=ev.version if ev else 0,
                               actions=actions, warning=warning, data=public_view(ev, mine))
        result.append(item)
    return {"period": period, "rows": result,
            "weights": {g: rubric(g)["weights"] for g in sorted(GRADES)}}


def time_evidence(db, emp, start, end):
    # Personal context only. No inference about team output or absence.
    if not emp.primary_warehouse:
        return None
    count, hours = db.execute(select(func.count(Timesheet.id), func.sum(Timesheet.hours)).where(
        Timesheet.employee_id == emp.id, Timesheet.warehouse_code == emp.primary_warehouse,
        Timesheet.biz_line == emp.biz_line, Timesheet.supplier_id.is_(None),
        Timesheet.work_date.between(start, end), Timesheet.approval_status == "booked",
        timesheet_tripartite_verified_condition(),
    )).one()
    return {"entries": count, "hours": round(hours, 2)} if count and hours is not None else None


def transition(db, emp, actor, ev, track, step, start, end):
    data = dict(ev.snapshot) if ev else {"scope": scope(emp), "policy": rubric(emp.grade)}
    act = step.action
    if act == "answer":
        if not step.answers:
            raise HTTPException(422, "Three case responses required")
        data.update(case_version="warehouse-v1", answers=step.answers, reflection=step.note)
        return "manager", data
    if act == "plan":
        data["goal"] = step.note
        return "planned", data
    if act == "reflect":
        data["reflection"] = step.note
        return "manager", data
    if act in ("evaluate", "defer"):
        evaluation = {"note": step.note, "deferred": act == "defer"}
        if track == "monthly" and act == "evaluate":
            if set(step.ratings or {}) != set(DIMENSIONS) or set(step.observations or {}) != set(DIMENSIONS):
                raise HTTPException(422, "Provide six ratings and six written observations")
            if data["policy"] != rubric(emp.grade):
                raise HTTPException(409, "Review policy has changed")
            # Evidence is embedded in this new version. Never accept arbitrary external IDs.
            refs = {k: [f"observation:{step.version + 1}:{k}"] for k in DIMENSIONS}
            score = summarize_review(emp.grade, step.ratings, refs)
            evaluation.update(total=score["weighted_summary"], ratings=step.ratings,
                              observations=step.observations, time=time_evidence(db, emp, start, end))
        data.update(evaluation=evaluation, evaluator=actor.id)
        return "hr", data
    if act == "return":
        data["returned"] = step.note
        for key in ("evaluation", "approval", "evaluator"):
            data.pop(key, None)
        return "manager", data
    if act == "approve":
        evaluation = data["evaluation"]
        if track == "monthly" and not evaluation["deferred"]:
            if evaluation["time"] != time_evidence(db, emp, start, end):
                raise HTTPException(409, "review_time_changed")
        data["approval"] = step.note
        return "published", data
    if act == "dispute":
        data["dispute"] = step.note
        return "disputed", data
    data["receipt"] = step.note
    return "locked", data


@router.post("/{period}/{employee_id}/{track}")
def submit(period: str, employee_id: int, track: Track, step: Step,
           db=Depends(get_db), actor=Depends(get_current_user)):
    start, end = period_bounds(period)
    row = next(roster(db, actor, end, employee_id), None)
    if row is None:
        raise HTTPException(404, "Review unavailable")
    emp = row[0]
    ev = latest(db, period, [employee_id]).get((employee_id, track))
    if step.grade != emp.grade or step.version != (ev.version if ev else 0):
        raise HTTPException(409, "Refresh the review before submitting")
    allowed, _ = available(row, ev, track, end < business_date(), actor)
    if step.action not in allowed:
        raise HTTPException(403, "Step unavailable for this account or month")
    extras = step.model_fields_set - {"action", "grade", "version", "note"}
    if step.action == "answer":
        extras.discard("answers")
    if track == "monthly" and step.action == "evaluate":
        extras -= {"ratings", "observations"}
    if extras:
        raise HTTPException(422, "Unexpected fields for this action")
    state, data = transition(db, emp, actor, ev, track, step, start, end)
    db.add(Event(employee_id=emp.id, actor_id=actor.id, actor_role=actor.role, period=period,
                 track=track, action=step.action, state=state, snapshot=data, version=step.version + 1))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        actual = latest(db, period, [employee_id]).get((employee_id, track))
        if actual and actual.version > step.version:
            raise HTTPException(409, "Concurrent submission. Refresh and retry.")
        raise
    return {"state": state, "version": step.version + 1}
