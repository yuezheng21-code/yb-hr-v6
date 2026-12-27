"""F-48 智能体 /api/v1/agents — what the agents watch, what they found, whom it waits for, and the three things a person
can do with an item (我来处理 / 处理好了 / 暂不处理 · 已决定). Everyone sees only the items of their own area and
scope (services/agents.may_see); the round can be started by hand and an agent paused by the administrator."""
from __future__ import annotations

from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.agents import AgentEvent, AgentItem, AgentRun
from backend.models.user import User
from backend.services import agents as A
from backend.services import statutory as S

router = APIRouter(prefix="/api/v1/agents", tags=["agents"])

# the company's own office and site staff; workers, customers and supplier accounts have no agent items
READ_ROLES = {"admin", "ceo", "chair", "hr", "fin", "office_admin", "mgr", "wh", "operations_director", "regional_manager",
              "warehouse_manager", "team_leader"}
VIEWS = ("mine", "decisions", "open", "closed")


def _reader(user: User) -> None:
    if user.role not in READ_ROLES:
        raise HTTPException(403, "智能体只给公司自己的办公室和现场同事看")


def _iso(value) -> Optional[str]:
    """Stored times are UTC without a zone: sent with the Z, so the page shows them in local time."""
    return value.isoformat() + "Z" if value else None


def _view(db: Session, item: AgentItem, user: User) -> dict:
    return {"id": item.id, "agent": item.agent, "agent_name": A.name(item.agent), "found_by": item.found_by,
            "found_by_name": A.name(item.found_by), "check": item.check, "kind": item.kind, "severity": item.severity,
            "title": item.title, "detail": item.detail, "href": item.href, "status": item.status,
            "waits_for": item.assigned_label, "level": item.level, "due_at": _iso(item.due_at),
            "claimed_by": item.claimed_by, "warehouse_code": item.warehouse_code,
            "first_seen": _iso(item.first_seen), "last_seen": _iso(item.last_seen), "resolved_at": _iso(item.resolved_at),
            "resolution": item.resolution, "snooze_until": item.snooze_until.isoformat() if item.snooze_until else None,
            "mine": A.is_mine(db, user, item),
            "overdue": bool(item.status == "open" and item.due_at and item.due_at < A.utcnow())}


def _item(db: Session, item_id: int, user: User) -> AgentItem:
    _reader(user)
    item = db.get(AgentItem, item_id)
    if item is None or not A.may_see(db, user, item):
        raise HTTPException(404, "没有这件事，或者不在你的范围内")
    return item


def _may_act(db: Session, user: User, item: AgentItem) -> None:
    if item.status != "open":
        raise HTTPException(409, "这件事已经结束了")
    if user.role not in A.TOP_ROLES and not A.is_mine(db, user, item) and user.role not in A.viewer_roles(item):
        raise HTTPException(403, "这件事不在你的范围内")


@router.get("")
def overview(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The agents: what each one watches, how many things it has open, how its last round went."""
    _reader(user)
    stopped = A.paused(db)
    visible = [i for i in db.scalars(select(AgentItem).where(AgentItem.status == "open")).all() if A.may_see(db, user, i)]
    last = {}
    for run in db.scalars(select(AgentRun).order_by(AgentRun.id.desc()).limit(400)).all():
        box = last.setdefault(run.agent, {"at": run.at, "failed": []})
        if run.at == box["at"] and not run.ok:
            box["failed"].append(run.check)
    checks_of = {}
    for chk in A.checks():
        checks_of.setdefault(chk.agent, []).append({"key": chk.key, "label": chk.label})
    agents = []
    for key, meta in A.AGENTS.items():
        mine = [i for i in visible if i.agent == key]
        agents.append({"key": key, "name": meta["name"], "color": meta["color"], "watches": meta["watches"], "asks": meta["asks"],
                       "checks": checks_of.get(key, []), "paused": key in stopped,
                       "open": len(mine), "decisions": sum(i.kind == "decision" for i in mine),
                       "overdue": sum(bool(i.due_at and i.due_at < A.utcnow()) for i in mine),
                       "last_run": _iso(last.get(key, {}).get("at")), "failed_checks": last.get(key, {}).get("failed", [])})
    return {"agents": agents, "may": A.MAY, "never": A.NEVER, "can_manage": user.role == "admin",
            "summary": {"mine": sum(A.is_mine(db, user, i) for i in visible), "open": len(visible),
                        "decisions": sum(i.kind == "decision" for i in visible)}}


@router.get("/items")
def items(view: str = Query("mine"), agent: Optional[str] = Query(None), limit: int = Query(200, ge=1, le=500),
          user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _reader(user)
    if view not in VIEWS:
        raise HTTPException(422, "view 只能是 mine / decisions / open / closed")
    stmt = select(AgentItem)
    stmt = stmt.where(AgentItem.status.in_(("resolved", "dismissed"))) if view == "closed" else stmt.where(AgentItem.status == "open")
    if agent:
        stmt = stmt.where(AgentItem.agent == agent)
    rows = db.scalars(stmt.order_by(AgentItem.id.desc()).limit(2000)).all()
    rows = [i for i in rows if A.may_see(db, user, i)]
    if view == "mine":
        rows = [i for i in rows if A.is_mine(db, user, i)]
    elif view == "decisions":
        rows = [i for i in rows if i.kind == "decision"]
    rank = {"high": 0, "medium": 1, "low": 2}
    if view != "closed":
        rows.sort(key=lambda i: (rank.get(i.severity, 1), i.due_at or A.utcnow(), i.id))
    return [_view(db, i, user) for i in rows[:limit]]


@router.get("/items/{item_id}")
def item(item_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = _item(db, item_id, user)
    events = db.scalars(select(AgentEvent).where(AgentEvent.item_id == row.id).order_by(AgentEvent.at, AgentEvent.id)).all()
    form = S.record_form(db, row, A.local_now().date()) if row.status == "open" and user.role in S.RECORD_ROLES else None
    return {**_view(db, row, user), "record": form, "events": [{"at": _iso(e.at), "actor": e.actor, "kind": e.kind, "text": e.text} for e in events]}


class NoteIn(BaseModel):
    note: str = Field("", max_length=500)


class DismissIn(BaseModel):
    reason: str = Field(..., min_length=2, max_length=300)
    days: int = Field(14, ge=1, le=A.SNOOZE_MAX_DAYS)


@router.post("/items/{item_id}/claim")
def claim(item_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = _item(db, item_id, user)
    _may_act(db, user, row)
    A.claim(db, row, user)
    db.commit()
    return _view(db, row, user)


@router.post("/items/{item_id}/done")
def done(item_id: int, body: NoteIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = _item(db, item_id, user)
    _may_act(db, user, row)
    A.done(db, row, user, body.note.strip())
    db.refresh(row)
    return _view(db, row, user)


class RecordIn(BaseModel):
    done_on: date
    outcome: str = Field(..., min_length=2, max_length=20)
    note: str = Field("", max_length=500)
    employee_ids: list[int] = Field(default_factory=list, max_length=500)


@router.post("/items/{item_id}/record")
def record(item_id: int, body: RecordIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Record the statutory step behind an item (reported, offered, not needed because …); HR and the administrator."""
    row = _item(db, item_id, user)
    if user.role not in S.RECORD_ROLES:
        raise HTTPException(403, "法定手续由人事或管理员登记")
    _may_act(db, user, row)
    try:
        A.record(db, row, user, done_on=body.done_on, outcome=body.outcome, note=body.note.strip(), employee_ids=body.employee_ids)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(422, str(exc)) from None
    db.refresh(row)
    return _view(db, row, user)


@router.post("/items/{item_id}/dismiss")
def dismiss(item_id: int, body: DismissIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = _item(db, item_id, user)
    _may_act(db, user, row)
    A.dismiss(db, row, user, body.reason.strip(), body.days)
    db.commit()
    return _view(db, row, user)


@router.post("/run")
def run_now(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """A round now (admin): every check, follow-up and messages, as the hourly round does."""
    if user.role != "admin":
        raise HTTPException(403, "只有管理员可以让智能体马上巡一遍")
    summary = A.run(db)
    return {k: v for k, v in summary.items() if k != "checks"} | {"checks": len(summary["checks"])}


class PauseIn(BaseModel):
    paused: bool


@router.put("/{agent}/pause")
def pause(agent: str, body: PauseIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if user.role != "admin":
        raise HTTPException(403, "只有管理员可以暂停或恢复智能体")
    if agent not in A.AGENTS:
        raise HTTPException(404, "没有这个智能体")
    stopped = A.paused(db)
    stopped = (stopped | {agent}) if body.paused else (stopped - {agent})
    A.set_paused(db, stopped, user.display_name or user.username)
    db.commit()
    return {"agent": agent, "paused": agent in stopped}
