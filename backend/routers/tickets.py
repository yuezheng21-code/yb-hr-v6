"""工单 /api/v1/tickets — report a fault, an improvement, a feature or a data problem from the page where it happened;
IT (admin) takes it, works it, hands it back for verification; everyone sees the improvement board and can +1.

Also the bridge to the developer: GET /export.md gives the open tickets as Markdown to paste into the development
session, so the people who use the system drive what gets built next."""
from __future__ import annotations

import json
from datetime import date, datetime
from typing import Any, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.audit_log import AuditLog
from backend.models.message import SystemMessage
from backend.models.personnel import FileBlob
from backend.models.ticket import KINDS, OPEN_STATUSES, PRIORITIES, STATUSES, Ticket, TicketComment, TicketVote
from backend.models.user import User
from backend.routers.directory import clean_usernames, load_people, role_label
from backend.services.file_store import file_response, store_bytes
from backend.services.sequence import make_prefix, next_sequence_no

router = APIRouter(prefix="/api/v1/tickets", tags=["tickets"])
HANDLER_ROLES = {"admin"}
MAX_ASSIGNEES = 5
MAX_FILE = 10 * 1024 * 1024


def _is_handler(user: User) -> bool:
    return user.role in HANDLER_ROLES


def _assignees(t: Ticket) -> list[str]:
    """The handlers of a ticket: usernames stored comma-joined in the assignee column."""
    return [a.strip() for a in (t.assignee or "").split(",") if a.strip()]


def _like_escape(value: str) -> str:
    """Usernames may contain _ (a one-character wildcard in LIKE); escape so it_a never matches it-a."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _assigned_to_me(username: str):
    """SQL filter: I am one of the comma-joined assignees (exact element match, not a substring)."""
    col, u = Ticket.assignee, _like_escape(username)
    return or_(col == username, col.like(f"{u},%", escape="\\"), col.like(f"%,{u}", escape="\\"), col.like(f"%,{u},%", escape="\\"))


def _dict(t: Ticket, votes_by_me: bool = False) -> dict:
    assignees = _assignees(t)
    return {"id": t.id, "ticket_no": t.ticket_no, "kind": t.kind, "kind_label": KINDS.get(t.kind, t.kind), "title": t.title,
            "description": t.description, "page_path": t.page_path, "page_label": t.page_label,
            "context": json.loads(t.context_json or "{}"), "attachments": json.loads(t.attachments_json or "[]"),
            "priority": t.priority, "priority_label": PRIORITIES.get(t.priority, t.priority), "status": t.status,
            "status_label": STATUSES.get(t.status, t.status), "requester": t.requester, "requester_display": t.requester_display,
            "requester_role": t.requester_role, "assignee": assignees[0] if assignees else None, "assignees": assignees,
            "resolution": t.resolution, "planned_for": t.planned_for,
            "due_date": t.due_date, "votes": t.votes, "voted": votes_by_me, "created_at": t.created_at, "accepted_at": t.accepted_at,
            "resolved_at": t.resolved_at, "updated_at": t.updated_at,
            "age_days": (datetime.utcnow() - t.created_at).days if t.created_at else 0}


def _notify(db: Session, *, to_user: Optional[str] = None, to_role: Optional[str] = None, subject: str, body: str, high: bool = False) -> None:
    db.add(SystemMessage(sender="system", sender_display="工单", recipient=to_user, recipient_role=to_role, subject=subject[:200], body=body,
                         msg_type="task", priority="high" if high else "normal"))


@router.get("/meta")
def meta(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return {"kinds": KINDS, "statuses": STATUSES, "priorities": PRIORITIES, "is_handler": _is_handler(user),
            "open_statuses": list(OPEN_STATUSES)}


@router.post("/files", status_code=201)
async def upload(file: UploadFile = File(...), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    data = await file.read()
    if not data or len(data) > MAX_FILE:
        raise HTTPException(400, "文件为空或超过 10 MB")
    blob = store_bytes(db, data, file.filename or "attachment", file.content_type, user.display_name or user.username)
    db.commit()
    return {"id": blob.id, "filename": blob.filename, "size": blob.size}


@router.get("/files/{file_id}")
def download(file_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    blob = db.get(FileBlob, file_id)
    if blob is None:
        raise HTTPException(404, "文件不存在")
    used = db.scalar(select(Ticket.id).where(Ticket.attachments_json.like(f'%"file_id": {file_id},%') | Ticket.attachments_json.like(f'%"file_id": {file_id}}}%')).limit(1))
    if used is None:
        raise HTTPException(404, "文件不属于任何工单")
    return file_response(blob, inline=True)


class TicketIn(BaseModel):
    kind: str = Field(..., pattern="^(bug|optimization|feature|data|question)$")
    title: str = Field(..., min_length=2, max_length=200)
    description: str = Field(..., min_length=2, max_length=8000)
    page_path: Optional[str] = Field(None, max_length=200)
    page_label: Optional[str] = Field(None, max_length=120)
    context: Optional[dict[str, Any]] = None
    priority: str = Field("normal", pattern="^(low|normal|high|urgent)$")
    attachment_ids: list[int] = Field(default_factory=list, max_length=10)


@router.post("", status_code=201)
def create(body: TicketIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    atts = []
    for fid in body.attachment_ids:
        blob = db.get(FileBlob, fid)
        if blob is not None:
            atts.append({"file_id": blob.id, "filename": blob.filename})
    ctx = {k: (str(v)[:500] if not isinstance(v, (int, float, bool, type(None))) else v) for k, v in (body.context or {}).items()}
    ctx["role"] = user.role
    t = Ticket(ticket_no=next_sequence_no(db, Ticket, Ticket.ticket_no, make_prefix("IT"), width=4), kind=body.kind, title=body.title.strip(),
               description=body.description.strip(), page_path=body.page_path, page_label=body.page_label,
               context_json=json.dumps(ctx, ensure_ascii=False), attachments_json=json.dumps(atts, ensure_ascii=False),
               priority=body.priority, requester=user.username, requester_display=user.display_name, requester_role=user.role)
    db.add(t)
    db.flush()
    _notify(db, to_role="admin", subject=f"新工单 {t.ticket_no}：{t.title}",
            body=f"{KINDS[t.kind]} · {PRIORITIES[t.priority]} · {user.display_name or user.username}（{user.role}）在「{t.page_label or t.page_path or '—'}」提出：\n{t.description[:600]}\n\n到「工单 / 改进建议」接单。",
            high=body.priority in ("high", "urgent"))
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="ticket_created", target_table="tickets", target_id=str(t.id),
                    detail=f"{t.ticket_no} {t.kind} {t.title[:80]}"))
    db.commit()
    return _dict(t)


@router.get("")
def list_tickets(scope: str = Query("mine", pattern="^(mine|all|board)$"), status: Optional[str] = None, kind: Optional[str] = None,
                 q: Optional[str] = None, limit: int = Query(300, le=1000), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    stmt = select(Ticket)
    if scope == "mine":  # what I reported, and what was handed to me
        stmt = stmt.where(or_(Ticket.requester == user.username, _assigned_to_me(user.username)))
    elif scope == "all":
        if not _is_handler(user):
            raise HTTPException(403, "只有 IT（管理员）能看全部工单")
    else:  # board: everyone sees what is planned, in progress or just shipped
        stmt = stmt.where(Ticket.status.in_(["accepted", "in_progress", "testing", "done"]))
    if status:
        stmt = stmt.where(Ticket.status.in_(status.split(",")))
    if kind:
        stmt = stmt.where(Ticket.kind == kind)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(Ticket.title.ilike(like), Ticket.description.ilike(like), Ticket.ticket_no.ilike(like)))
    rows = db.scalars(stmt.order_by(Ticket.status.in_(["done", "rejected", "duplicate"]), Ticket.priority.in_(["urgent", "high"]).desc(),
                                    Ticket.votes.desc(), Ticket.created_at.desc()).limit(limit)).all()
    mine = {tid for (tid,) in db.execute(select(TicketVote.ticket_id).where(TicketVote.username == user.username)).all()}
    out = [_dict(t, t.id in mine) for t in rows]
    if scope == "board":
        for d in out:  # the board shows what, not who or the whole story
            d.pop("context", None)
            d["description"] = d["description"][:200]
    return out


@router.get("/stats")
def stats(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    by_status = dict(db.execute(select(Ticket.status, func.count(Ticket.id)).group_by(Ticket.status)).all())
    by_kind = dict(db.execute(select(Ticket.kind, func.count(Ticket.id)).where(Ticket.status.in_(OPEN_STATUSES)).group_by(Ticket.kind)).all())
    open_rows = db.scalars(select(Ticket).where(Ticket.status.in_(OPEN_STATUSES))).all()
    unaccepted = [t for t in open_rows if t.status == "new"]
    stale = [t for t in unaccepted if (datetime.utcnow() - t.created_at).days >= 3]
    done_rows = db.scalars(select(Ticket).where(Ticket.resolved_at.is_not(None)).order_by(Ticket.resolved_at.desc()).limit(50)).all()
    cycle = [(t.resolved_at - t.created_at).days for t in done_rows if t.resolved_at and t.created_at]
    return {"by_status": by_status, "by_kind_open": by_kind, "open": len(open_rows), "new": len(unaccepted), "stale_new": len(stale),
            "testing": by_status.get("testing", 0), "median_cycle_days": sorted(cycle)[len(cycle) // 2] if cycle else None,
            "mine_open": db.scalar(select(func.count(Ticket.id)).where(Ticket.requester == user.username, Ticket.status.in_(OPEN_STATUSES))) or 0}


@router.get("/export.md", response_class=PlainTextResponse)
def export_markdown(status: str = Query("new,accepted,in_progress"), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The open tickets as Markdown — paste into the development session; the system's users set the backlog."""
    if not _is_handler(user):
        raise HTTPException(403, "只有 IT（管理员）能导出")
    rows = db.scalars(select(Ticket).where(Ticket.status.in_(status.split(","))).order_by(Ticket.priority.in_(["urgent", "high"]).desc(), Ticket.votes.desc(), Ticket.created_at)).all()
    lines = [f"# 工单导出 {date.today():%Y-%m-%d}（{len(rows)} 条，状态：{status}）", ""]
    for t in rows:
        ctx = json.loads(t.context_json or "{}")
        lines += [f"## {t.ticket_no} · {KINDS.get(t.kind, t.kind)} · {PRIORITIES.get(t.priority, t.priority)} · 👍 {t.votes}",
                  f"**{t.title}**", "", t.description.strip(), "",
                  f"- 页面：{t.page_label or ''} `{t.page_path or ''}` · 提出人：{t.requester_display or t.requester}（{t.requester_role}）· {t.created_at:%Y-%m-%d}",
                  f"- 环境：{ctx.get('browser', '')} · 最近接口错误：{ctx.get('last_error', '') or '—'}", ""]
        comments = db.scalars(select(TicketComment).where(TicketComment.ticket_id == t.id, TicketComment.kind == "comment").order_by(TicketComment.id)).all()
        if comments:
            lines.append("- 讨论：")
            lines += [f"  - {c.author_display or c.author}：{c.body.strip()[:400]}" for c in comments]
            lines.append("")
    return "\n".join(lines)


@router.get("/{tid}")
def detail(tid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    t = db.get(Ticket, tid)
    if t is None:
        raise HTTPException(404, "工单不存在")
    if not _is_handler(user) and t.requester != user.username and user.username not in _assignees(t) \
            and t.status not in ("accepted", "in_progress", "testing", "done"):
        raise HTTPException(403, "只能看自己的工单和改进看板上的工单")
    comments = db.scalars(select(TicketComment).where(TicketComment.ticket_id == tid).order_by(TicketComment.id)).all()
    voted = db.scalar(select(TicketVote.id).where(TicketVote.ticket_id == tid, TicketVote.username == user.username)) is not None
    return {**_dict(t, voted), "comments": [{"id": c.id, "author": c.author, "author_display": c.author_display, "body": c.body,
                                             "kind": c.kind, "created_at": c.created_at} for c in comments]}


class CommentIn(BaseModel):
    body: str = Field(..., min_length=1, max_length=4000)


@router.post("/{tid}/comments", status_code=201)
def comment(tid: int, body: CommentIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    t = db.get(Ticket, tid)
    if t is None:
        raise HTTPException(404, "工单不存在")
    if not _is_handler(user) and t.requester != user.username:
        raise HTTPException(403, "只能评论自己的工单")
    db.add(TicketComment(ticket_id=tid, author=user.username, author_display=user.display_name, body=body.body.strip()))
    if _is_handler(user) and t.requester != user.username:
        _notify(db, to_user=t.requester, subject=f"工单 {t.ticket_no} 有新回复", body=f"{user.display_name or user.username}：{body.body.strip()[:500]}")
        if t.status == "waiting":
            pass
    elif t.status == "waiting":  # the requester answered what IT asked
        t.status = "accepted"
        db.add(TicketComment(ticket_id=tid, author="system", author_display="工单", body="提出人已补充，回到「IT 已接单」", kind="status"))
    db.commit()
    return {"ok": True}


@router.post("/{tid}/vote")
def vote(tid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    t = db.get(Ticket, tid)
    if t is None:
        raise HTTPException(404, "工单不存在")
    row = db.scalar(select(TicketVote).where(TicketVote.ticket_id == tid, TicketVote.username == user.username))
    if row:
        db.delete(row)
        t.votes = max(0, (t.votes or 0) - 1)
        voted = False
    else:
        db.add(TicketVote(ticket_id=tid, username=user.username))
        t.votes = (t.votes or 0) + 1
        voted = True
    db.commit()
    return {"votes": t.votes, "voted": voted}


class UpdateIn(BaseModel):
    status: Optional[str] = Field(None, pattern="^(new|accepted|in_progress|waiting|testing|done|rejected|duplicate)$")
    priority: Optional[str] = Field(None, pattern="^(low|normal|high|urgent)$")
    assignee: Optional[str] = Field(None, max_length=50)                       # one handler (older clients)
    assignees: Optional[list[str]] = Field(None, max_length=MAX_ASSIGNEES)      # the handlers (IT accounts), wins over assignee
    resolution: Optional[str] = Field(None, max_length=4000)
    planned_for: Optional[str] = Field(None, max_length=40)
    due_date: Optional[date] = None
    note: Optional[str] = Field(None, max_length=2000)


@router.put("/{tid}")
def update(tid: int, body: UpdateIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    t = db.get(Ticket, tid)
    if t is None:
        raise HTTPException(404, "工单不存在")
    handler = _is_handler(user)
    if not handler:
        # the requester may only verify (testing → done) or reopen (testing / done → accepted)
        if t.requester != user.username or body.status not in ("done", "accepted") or t.status not in ("testing", "done"):
            raise HTTPException(403, "提出人只能在「待验证」时确认完成或退回")
        if body.status == "done" and t.status != "testing":
            raise HTTPException(400, "只有待验证的工单可以确认完成")
    old = t.status
    if body.status and body.status != t.status:
        t.status = body.status
        if body.status == "accepted" and not t.accepted_at:
            t.accepted_at = datetime.utcnow()
            t.assignee = t.assignee or user.username
        if body.status in ("done", "rejected", "duplicate"):
            t.resolved_at = datetime.utcnow()
            if body.status != "done" and not (body.resolution or t.resolution):
                raise HTTPException(400, "不做或重复要写明原因")
        db.add(TicketComment(ticket_id=tid, author=user.username, author_display=user.display_name,
                             body=f"{STATUSES.get(old, old)} → {STATUSES.get(t.status, t.status)}" + (f"：{body.note}" if body.note else ""), kind="status"))
        if handler and t.requester != user.username:
            msgs = {"accepted": "IT 已接单，开始处理。", "in_progress": "正在处理。", "waiting": f"IT 需要你补充信息：{body.note or '请看工单评论'}",
                    "testing": "已改好，请到「工单」验证：没问题点「确认完成」，不对就「退回」。",
                    "done": "已完成。", "rejected": f"这次不做：{body.resolution or body.note or ''}", "duplicate": "和已有工单重复，已合并。"}
            _notify(db, to_user=t.requester, subject=f"工单 {t.ticket_no}：{STATUSES[t.status]}", body=msgs.get(t.status, ""), high=t.status == "testing")
        if not handler:
            _notify(db, to_role="admin", subject=f"工单 {t.ticket_no} 提出人{'确认完成' if t.status == 'done' else '退回'}", body=body.note or "")
    if handler:
        for field in ("priority", "resolution", "planned_for", "due_date"):
            v = getattr(body, field)
            if v is not None:
                setattr(t, field, v)
        picked = body.assignees if body.assignees is not None else ([body.assignee] if body.assignee is not None else None)
        if picked is not None:
            names = clean_usernames(picked, MAX_ASSIGNEES)
            people = load_people(db, names, roles=HANDLER_ROLES, role_hint="IT（" + "、".join(role_label(r) for r in sorted(HANDLER_ROLES)) + "）")
            before = set(_assignees(t))
            t.assignee = ",".join(names) or None
            for p in people:
                if p.username not in before and p.username != user.username:
                    _notify(db, to_user=p.username, subject=f"工单 {t.ticket_no} 交给你处理：{t.title}",
                            body=f"{user.display_name or user.username} 把这张工单交给你：{KINDS.get(t.kind, t.kind)} · {PRIORITIES.get(t.priority, t.priority)}\n"
                                 f"{t.description[:400]}\n\n到「工单 / 改进建议 › 我的工单」处理。", high=t.priority in ("high", "urgent"))
    elif body.note and not body.status:
        db.add(TicketComment(ticket_id=tid, author=user.username, author_display=user.display_name, body=body.note))
    db.commit()
    return _dict(t)
