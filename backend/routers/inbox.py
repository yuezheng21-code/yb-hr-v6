"""待办中心 /api/v1/inbox — one place that shows what waits for the signed-in person across the channels
that already exist: 部门流转, 工单, 问题监控, 合规必须项, 邮件 / 信函, 消息.

Nothing is copied into a new table. Every group is computed with the visibility rules of the router that
owns the channel (their helpers are imported, not re-implemented) and links back to that page, where the
work is actually done. GET '' is the page; GET /count is the cheap number for the sidebar badge."""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.admin_workspace import AdminWorkflowRequest
from backend.models.compliance import ComplianceObligation
from backend.models.mail import LETTER_STATUSES, OutboundMail, PostalLetter
from backend.models.ticket import KINDS, PRIORITIES, STATUSES, Ticket
from backend.models.user import User
from backend.models.work_job import LiveIssue
from backend.routers import admin_flows as F
from backend.routers import compliance_hub as C
from backend.routers import mail as ML
from backend.routers import messages as MS
from backend.routers import tickets as T
from backend.routers import work_jobs as W
from backend.routers.directory import role_label
from backend.services import compliance_hub as CH
from backend.services.access import business_date, site_warehouse_codes
from backend.services.live_issues import CATEGORY_LABELS

router = APIRouter(prefix="/api/v1/inbox", tags=["inbox"])

LIMIT = 20                      # newest items shown per group; count is always the full number
RETURNED_DAYS = 14              # a returned / rejected request of mine stays listed this long
MAIL_FAILED_DAYS = 7
LETTER_STALE_DAYS = 10
COMPLIANCE_DUE_DAYS = 30
COMPLIANCE_EDIT_ROLES = {"admin", "hr", "fin", "mgr"}   # the roles that can mark an obligation done (compliance_hub._can_edit)
STAGE_LABELS = {
    "regional_review": "大区运营经理审批", "operations_forward": "运营转交行政", "operations_review": "运营审核",
    "hr_review": "人事审核", "finance_review": "财务确认", "admin_draft": "行政起草并发出", "admin_processing": "行政处理",
}


def _iso(value) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat() + ("" if value.tzinfo else "Z")
    return value.isoformat()


def _item(id_, kind, title, sub, href, at, sev) -> dict:
    return {"id": id_, "kind": kind, "title": title[:200], "sub": sub, "href": href, "at": _iso(at), "sev": sev}


def _group(key: str, label: str, href: str, items: list[dict], hint: str, count: Optional[int] = None) -> dict:
    return {"key": key, "label": label, "count": len(items) if count is None else count, "href": href,
            "hint": hint, "items": items[:LIMIT]}


# ── 部门流转 ────────────────────────────────────────────────────────────────
def _flows_mine(db: Session, user: User) -> dict:
    """Requests whose current stage is mine to act on: my role holds the stage, or I was named for it."""
    stmt = select(AdminWorkflowRequest).where(
        AdminWorkflowRequest.status.not_in(["completed", "rejected", "returned"]),
        or_(AdminWorkflowRequest.current_owner_role == user.role,
            AdminWorkflowRequest.current_owner_username == user.username,
            AdminWorkflowRequest.handlers_json.like("%" + json.dumps(user.username).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%", escape="\\")),
    ).order_by(AdminWorkflowRequest.updated_at.desc()).limit(300)
    rows = [r for r in db.scalars(stmt).all() if F._flow_can_view(r, user, db) and F._allowed_actions(r, user)]
    today = business_date()
    items = []
    for r in rows:
        overdue = bool(r.due_date and r.due_date < today)
        bits = [r.request_no, STAGE_LABELS.get(r.current_stage, r.current_stage), f"发起人 {r.requested_by}"]
        if r.due_date:
            bits.append(("已过期限 " if overdue else "期限 ") + r.due_date.isoformat())
        items.append(_item(r.id, "flow", f"{F.FLOW_TYPES.get(r.request_type, r.request_type)}：{r.title}", " · ".join(bits),
                           f"/admin-flows?open={r.id}", r.updated_at, "bad" if overdue or r.priority in ("high", "urgent") else "warn"))
    return _group("flows_mine", "流转待我处理", "/admin-flows", items,
                  "到「部门流转 / 行政协调」打开这一条，看完说明后点「处理」：通过 / 退回 / 驳回，或指定下一步处理人。")


def _flows_requested(db: Session, user: User) -> dict:
    """What I asked for and got back: returned or rejected in the last two weeks — fix it and resubmit."""
    since = datetime.utcnow() - timedelta(days=RETURNED_DAYS)
    stmt = select(AdminWorkflowRequest).where(
        AdminWorkflowRequest.requested_by == user.username,
        AdminWorkflowRequest.status.in_(["returned", "rejected"]),
        AdminWorkflowRequest.updated_at >= since,
    ).order_by(AdminWorkflowRequest.updated_at.desc()).limit(300)
    items = [_item(r.id, "flow", f"{'已退回' if r.status == 'returned' else '已驳回'}：{r.title}",
                   f"{r.request_no} · {F.FLOW_TYPES.get(r.request_type, r.request_type)} · 看流转记录里的说明",
                   f"/admin-flows?open={r.id}", r.updated_at, "warn") for r in db.scalars(stmt).all()]
    return _group("flows_requested", "我发起的流转被退回 / 驳回", "/admin-flows", items,
                  "到「部门流转 / 行政协调」打开，读流转记录里对方写的原因；补齐后重新发起。")


# ── 工单 ────────────────────────────────────────────────────────────────────
def _tickets_handle(db: Session, user: User) -> dict:
    """IT: tickets nobody took yet, and the ones handed to me, until the requester has verified them."""
    stmt = select(Ticket).where(
        Ticket.status.in_(["new", "accepted", "in_progress", "testing"]),
        or_(Ticket.assignee.is_(None), Ticket.assignee == "", T._assigned_to_me(user.username)),
    ).order_by(Ticket.created_at.desc()).limit(300)
    now = datetime.utcnow()
    items = []
    for t in db.scalars(stmt).all():
        age = (now - t.created_at).days if t.created_at else 0
        stale = t.status == "new" and age >= 3
        sev = "bad" if stale or t.priority in ("high", "urgent") else ("ok" if t.status == "testing" else "warn")
        sub = f"{t.ticket_no} · {KINDS.get(t.kind, t.kind)} · {STATUSES.get(t.status, t.status)} · {t.requester_display or t.requester}"
        if stale:
            sub += f" · {age} 天没人接"
        elif t.priority in ("high", "urgent"):
            sub += f" · {PRIORITIES.get(t.priority, t.priority)}"
        items.append(_item(t.id, "ticket", t.title, sub, f"/tickets?tab=all&open={t.id}", t.updated_at or t.created_at, sev))
    return _group("tickets_handle", "工单待 IT 处理", "/tickets?tab=all", items,
                  "到「工单 / 改进建议 › 全部」打开：新的点「接单」，做完点「交验证」；3 天没人接的会标红。")


def _tickets_mine(db: Session, user: User) -> dict:
    """My tickets that wait for me: IT asked for more (waiting) or wants my verification (testing)."""
    stmt = select(Ticket).where(Ticket.requester == user.username, Ticket.status.in_(["waiting", "testing"])) \
        .order_by(Ticket.updated_at.desc()).limit(300)
    items = [_item(t.id, "ticket", f"{'请补充' if t.status == 'waiting' else '请验收'}：{t.title}",
                   f"{t.ticket_no} · {KINDS.get(t.kind, t.kind)} · {STATUSES.get(t.status, t.status)}",
                   f"/tickets?open={t.id}", t.updated_at or t.created_at, "warn") for t in db.scalars(stmt).all()]
    return _group("tickets_mine", "我的工单需要我补充 / 验收", "/tickets", items,
                  "到「工单 / 改进建议 › 我的工单」打开：「等提出人补充」就在评论里回答；「待提出人验证」就点「确认完成」或「退回」。")


# ── 问题监控 ────────────────────────────────────────────────────────────────
def _issues(db: Session, user: User) -> dict:
    """Unresolved site problems at the sites I may dispatch (open = nobody claimed it, acked = being handled).
    The monitor loop refreshes the findings every minute; this is a read, it never re-scans or commits."""
    visible = site_warehouse_codes(db, user)
    stmt = select(LiveIssue).where(LiveIssue.status.in_(["open", "acked"])).order_by(LiveIssue.first_seen.desc()).limit(500)
    rows = [r for r in db.scalars(stmt).all() if (visible is None or r.warehouse_code in visible) and W._issue_visible(db, user, r)]
    rank = {"bad": 0, "warn": 1}
    rows.sort(key=lambda r: (r.status != "open", rank.get(r.severity, 2), -r.first_seen.timestamp()))
    items = []
    for r in rows:
        bits = [CATEGORY_LABELS.get(r.category, r.category), r.warehouse_code, r.detail]
        if r.status == "acked":
            bits.append(f"处理中 · 负责人 {r.owner or r.acked_by or '—'}")
        else:
            bits.append("没人认领")
        if r.escalation:
            bits.append("已升级")
        items.append(_item(r.id, "issue", r.title, " · ".join(b for b in bits if b), "/issue-monitor", r.first_seen,
                           "bad" if r.severity == "bad" else "warn"))
    return _group("issues", "现场问题（问题监控）", "/issue-monitor", items,
                  "到「问题监控」：先点「认领」，交给别人点「指派」，解决了点「处理完」并写一句结果。是系统本身的毛病就点「转工单」交给 IT。")


# ── 合规必须项 ──────────────────────────────────────────────────────────────
def _compliance(db: Session, user: User) -> dict:
    """Obligations overdue or due within 30 days. Those who can mark them done (行政 and the owning department)
    see their own; other management roles see only what is already overdue."""
    today = business_date()
    stmt = select(ComplianceObligation).where(
        ComplianceObligation.status != "na", ComplianceObligation.next_due.is_not(None),
        ComplianceObligation.next_due <= today + timedelta(days=COMPLIANCE_DUE_DAYS),
    ).order_by(ComplianceObligation.next_due.asc(), ComplianceObligation.id.asc()).limit(300)
    rows = db.scalars(stmt).all()
    if user.role in COMPLIANCE_EDIT_ROLES:
        rows = [o for o in rows if C._can_edit(user, o)]
    else:
        rows = [o for o in rows if o.next_due < today]
    items = []
    for o in rows:
        left = (o.next_due - today).days
        when = f"已逾期 {-left} 天" if left < 0 else ("今天到期" if left == 0 else f"{left} 天后到期")
        items.append(_item(o.id, "compliance", o.title,
                           f"{when} · {o.next_due.isoformat()} · 负责 {CH.DEPTS.get(o.owner_dept, o.owner_dept)} · {CH.FREQUENCIES.get(o.frequency, o.frequency)}",
                           f"/compliance-hub?open={o.id}", o.next_due, "bad" if left < 0 else "warn"))
    return _group("compliance", "合规必须项到期", "/compliance-hub", items,
                  "到「外部顾问与合规 › 必须项」找到这一条：做完点「完成」并上传凭证；不会做点「向行政提问」。")


# ── 资产到期 ────────────────────────────────────────────────────────────────
def _assets(db: Session, user: User) -> dict:
    """Company assets (vehicles: TÜV / HU, insurance; fuel cards, contracts …) whose 下次续约 / 检查 date is overdue or
    within 30 days. Only 行政 keeps the asset register (admin_flows: assets are admin-only), so only admin sees this."""
    from backend.models.admin_workspace import AdminManagedAsset
    labels = {"vehicle": "车辆", "fuel_card": "油卡", "internet": "网络", "mobile": "手机 / 通讯", "office": "办公物料",
              "equipment": "设备", "insurance": "保险", "other": "资产"}
    today = business_date()
    stmt = select(AdminManagedAsset).where(
        AdminManagedAsset.status != "ended", AdminManagedAsset.next_action_date.is_not(None),
        AdminManagedAsset.next_action_date <= today + timedelta(days=COMPLIANCE_DUE_DAYS),
    ).order_by(AdminManagedAsset.next_action_date.asc(), AdminManagedAsset.id.asc()).limit(300)
    items = []
    for a in db.scalars(stmt).all():
        left = (a.next_action_date - today).days
        when = f"已逾期 {-left} 天" if left < 0 else ("今天到期" if left == 0 else f"{left} 天后到期")
        bits = [when, a.next_action_date.isoformat(), a.asset_code, f"保管 {a.assigned_to}" if a.assigned_to else None]
        items.append(_item(a.id, "asset", f"{labels.get(a.asset_type, '资产')}：{a.name}", " · ".join(b for b in bits if b),
                           "/admin-flows?tab=assets", a.next_action_date, "bad" if left < 0 else "warn"))
    return _group("assets", "资产到期（车辆 TÜV / 保险 / 合同）", "/admin-flows?tab=assets", items,
                  "到「部门流转 / 行政协调 › 车辆 / 油卡 / 网络」点这项资产：办完（TÜV、保险续保、合同续约）后把「下次续约 / 检查」改成下一次的日期并保存。")


# ── 邮件 / 信函 ─────────────────────────────────────────────────────────────
def _mail(db: Session, user: User) -> dict:
    """E-mails that failed to send in the last week (the recipient never got them) and letters handed over
    more than 10 days ago that nobody marked delivered (the proof of delivery is still missing)."""
    now = datetime.utcnow()
    stmt = select(OutboundMail).where(OutboundMail.status == "failed", OutboundMail.created_at >= now - timedelta(days=MAIL_FAILED_DAYS))
    if user.role != "admin":
        ids = [a.id for a in ML._visible_accounts(db, user)]
        stmt = stmt.where((OutboundMail.sent_by == user.username) | OutboundMail.account_id.in_(ids or [-1]))
    items = [_item(m.id, "mail", f"邮件发送失败：{m.subject}", f"{m.to} · {(m.error or '')[:80]} · 修好邮箱后重新发",
                   f"/mail?tab=outbox&open={m.id}", m.created_at, "bad")
             for m in db.scalars(stmt.order_by(OutboundMail.created_at.desc()).limit(300)).all()]
    cutoff = now - timedelta(days=LETTER_STALE_DAYS)
    stmt = select(PostalLetter).where(
        PostalLetter.status.in_(["handed_over", "sent"]),
        or_(PostalLetter.sent_at <= cutoff, (PostalLetter.sent_at.is_(None)) & (PostalLetter.created_at <= cutoff)),
    ).order_by(PostalLetter.created_at.desc()).limit(300)
    for l in db.scalars(stmt).all():
        since = l.sent_at or l.created_at
        items.append(_item(l.id, "letter", f"信函还没有送达记录：{l.subject}",
                           f"{l.letter_no} · {l.recipient_name} · {LETTER_STATUSES.get(l.status, l.status)} {(now - since).days} 天 · 查单号，登记送达并上传回执",
                           f"/mail?tab=letters&open={l.id}", since, "warn"))
    return _group("mail", "邮件发送失败 / 信函未送达", "/mail?tab=outbox", items,
                  "到「邮件与信函」：「已发送」里失败的重发（先让管理员在「邮箱账号」点测试连接）；「信函 / 挂号信」里登记送达状态和回执。")


# ── 消息 ────────────────────────────────────────────────────────────────────
def _role_requests(db: Session, user: User) -> dict:
    """账号角色确认 (decision B): office roles the roster or the org chart asked for, waiting for 管理员 / 董事长."""
    from backend.services import role_sync
    from backend.routers.directory import role_label as label
    rows = role_sync.pending(db)
    items = []
    for r in rows:
        o = role_sync.out(db, r)
        items.append(_item(f"role{r.id}", "role", f"{o['user']}：{label(r.from_role)} → {label(r.to_role)}",
                           f"{r.reason or ''} · {o['requested_by'] or ''}", "/role-confirm", r.created_at, "high"))
    return _group("role_requests", "待确认的账号角色", "/role-confirm", items,
                  "花名册或组织架构图要把账号改成办公室角色（或从办公室角色改走）：到「账号角色确认」点确认或驳回。")


def _messages(db: Session, user: User) -> dict:
    n = MS.unread_count(user, db)["unread"]
    return _group("messages", "未读消息", "/messages", [], "到「消息」打开未读的；看完会自动标为已读。", count=n)


# ── 智能体交给我的 (F-48) ───────────────────────────────────────────────────
def _agents(db: Session, user: User) -> dict:
    from backend.models.agents import AgentItem
    from backend.services import agents as AG
    rows = [i for i in db.scalars(select(AgentItem).where(AgentItem.status == "open").order_by(AgentItem.id.desc()).limit(2000)).all()
            if AG.is_mine(db, user, i)]
    rank = {"high": 0, "medium": 1, "low": 2}
    rows.sort(key=lambda i: (rank.get(i.severity, 1), i.due_at or datetime.utcnow()))
    now = datetime.utcnow()
    items = [_item(i.id, "agent", ("【要你决定】" if i.kind == "decision" else "") + i.title,
                   f"{AG.name(i.agent)} · {AG._due_text(i.due_at)} 前" + (" · 已到期" if i.due_at and i.due_at < now else ""),
                   f"/agents?open={i.id}", i.due_at, "bad" if i.severity == "high" or (i.due_at and i.due_at < now) else "warn")
             for i in rows]
    return _group("agents", "智能体交给我的", "/agents", items,
                  "智能体发现的、等你办或等你决定的事。办好了在「智能体」页面点「处理好了」，智能体会马上复查。")


# ── assembly ────────────────────────────────────────────────────────────────
def _groups(db: Session, user: User) -> list[dict]:
    """Only the groups that mean something for this role, in the order a person should work through them."""
    out: list[dict] = []
    from backend.routers.agents import READ_ROLES as AGENT_ROLES
    if user.role in AGENT_ROLES:
        out.append(_agents(db, user))
    if user.role in F.WORKFLOW_ROLES:
        out += [_flows_mine(db, user), _flows_requested(db, user)]
    if T._is_handler(user):
        out.append(_tickets_handle(db, user))
    if user.role not in ("worker", "client"):
        out.append(_tickets_mine(db, user))
    if user.role in W.DISPATCH_ROLES:
        out.append(_issues(db, user))
    if user.role in C.READ:
        out.append(_compliance(db, user))
    if user.role == "admin":
        out.append(_assets(db, user))
    if user.role in ("admin", "chair"):
        out.append(_role_requests(db, user))
    if user.role in ML.SEND_ROLES:
        out.append(_mail(db, user))
    if user.role != "client":
        out.append(_messages(db, user))
    return out


@router.get("")
def inbox(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    groups = _groups(db, user)
    return {"groups": groups, "total": sum(g["count"] for g in groups), "generated_at": datetime.utcnow().isoformat() + "Z",
            "role_label": role_label(user.role)}


@router.get("/count")
def count(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The badge number: the same groups, same rules, no item building beyond what the counts need."""
    return {"total": sum(g["count"] for g in _groups(db, user))}
