"""F-48 系统内智能体 — a few agents with their own areas that look at the system every hour, hand things to each other,
chase the right person, go up the line when nobody acts, close things themselves once the situation is gone, and bring
only real decisions to people (docs/系统内智能体.md).

Each agent is a set of checks. A check returns findings: what is the matter, which agent looks after it, whom it waits
for (a site, which means its site manager and then the line above, or a role) and how long that person has. The round
(run) turns findings into AgentItems:

- new finding → item, with "found" and, when the finding belongs to another agent, "handed" in its timeline;
- the person or role on the route is asked, all of a person's new things in one message per round, never before 8;
- not done by the due time → one step up the route (驻仓经理 → 区域经理 → 运营总监 → 管理员; 人事 / 财务 → 管理员);
- a level with nobody on it is skipped and the timeline says so;
- the check no longer finds it → the item closes itself ("情况已经不在了");
- a person may say 我来处理 (more time), 处理好了 (checked again at once) or 暂不处理 / 已决定 (with the reason, for 1 to 90
  days; found again after that, it opens again and says so).

What the agents may do on their own is limited on purpose (docs/德国海外仓用工管理Agent_研究设计V1.md § 9): find, explain,
hand over, ask, remind, escalate, close their own items. They never change a record: no hours, pay, contract, account,
permission or setting, and never a working-time record (that one is never refused, deleted or altered either)."""
from __future__ import annotations

import json
import os
import traceback
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.models.agents import AgentEvent, AgentItem, AgentRun
from backend.models.employee import Employee
from backend.models.message import SystemMessage
from backend.models.user import User
from backend.models.warehouse import Warehouse

BERLIN = ZoneInfo("Europe/Berlin")
QUIET_BEFORE_HOUR = 8          # nobody is written to before 8 in the morning (the round itself runs every hour)
REMIND_EVERY_DAYS = 2          # an open item is brought up again with its assignees this often
UP_DAYS = 2                    # time for each step above the first
SNOOZE_MAX_DAYS = 90
PAUSE_SETTING = "agents.paused"
RUN_RETENTION_DAYS = 30
SENDER = "智能体"

AGENTS = {
    "hr": {"name": "人事智能体", "color": "#2563eb",
           "watches": ["工作许可、证件快到期", "合同快到期：续签还是结束", "新人第一天上班前还缺什么", "新人没有登录账号",
                       "入职法定手续（即时申报、证件告知等）没登记", "有居留许可的人离职，要报外国人管理局", "长病假后要提出重返岗位谈话（BEM）",
                       "夜班员工的体检", "30 天内解约人数到了申报线"],
           "asks": "人事"},
    "site": {"name": "现场智能体", "color": "#ea580c",
             "watches": ["现场要办的岗前培训和安全用品（人事智能体交过来）", "作业记录多天没审批", "工资月截止前没审的工时（工时结算智能体交过来）",
                         "资质复训（合规智能体交过来）", "工时超平均、周日补休（合规智能体交过来）", "仓库没有驻仓经理"],
             "asks": "驻仓经理，没人管时区域经理、运营总监"},
    "pay": {"name": "工时结算智能体", "color": "#059669",
            "watches": ["工资月截止前等财务审批的工时", "上个工资月过了 10 号还没锁定", "工人对工时单的异议没人处理"],
            "asks": "财务、人事"},
    "law": {"name": "合规智能体", "color": "#7c3aed",
            "watches": ["派遣期限（18 个月）和同酬（9 个月）节点", "合规必须项过了期限没完成", "叉车证等资质快到期",
                        "平均每周超过 48 小时（24 周，夜班员工 4 周）", "周日、节假日上班后的补休", "每人每年至少 15 个不上班的周日"],
            "asks": "人事、行政，各部门负责的必须项给各部门"},
    "sys": {"name": "系统自检智能体", "color": "#64748b",
            "watches": ["后台任务出错", "在职的人账号却停用了、工人账号没有员工档案", "智能体自己的检查出错"],
            "asks": "管理员、人事"},
}
MAY = ["发现问题并说明是什么、为什么", "交给负责这件事的智能体", "找到该办的人，告诉他截止日期", "到期没人办就往上一级升级",
       "情况不在了就自己结束这件事"]
NEVER = ["不改工时、工资、合同、账号、权限和设置", "不批准、不驳回任何申请", "不拒绝、不删除、不修改工时记录", "不替人做决定：需要决定的只交给人"]
TOP_ROLES = {"admin", "ceo", "chair"}
HEALTH_CHECKS = {"hr.bem"}     # says that somebody was ill for long (Art. 9 GDPR): only HR and the administrator, nobody else
HEALTH_ROLES = {"admin", "hr"}
SITE_ROLES = {"warehouse_manager", "team_leader", "wh", "mgr", "regional_manager", "operations_director"}
DOMAIN_ROLES = {"hr": {"hr"}, "site": {"warehouse_manager", "wh", "regional_manager", "operations_director"},
                "pay": {"fin", "hr"}, "law": {"hr", "fin"}, "sys": set()}
ROLE_LABELS = {"hr": "人事", "fin": "财务", "admin": "管理员", "office_admin": "行政", "operations_director": "运营总监",
               "regional_manager": "区域经理", "warehouse_manager": "驻仓经理", "wh": "仓库文员"}
ROLE_UP = {"hr": "admin", "fin": "admin", "office_admin": "admin", "operations_director": "admin", "mgr": "operations_director"}


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def local_now() -> datetime:
    return datetime.now(BERLIN)


@dataclass
class Finding:
    key: str
    title: str
    route: str                       # "site:<CODE>" or "role:<role>"
    detail: str = ""
    agent: Optional[str] = None      # who looks after it; default: the agent of the check
    handoff: str = ""                # why it went to that agent (when another one found it)
    kind: str = "task"               # task / decision
    severity: str = "medium"
    href: Optional[str] = None
    warehouse: Optional[str] = None
    employee: Optional[int] = None
    due_days: int = 3


@dataclass
class Context:
    today: date
    now: datetime                    # naive UTC
    reader: User                     # an unsaved admin account for helpers that need one; never stored
    job_failures: Optional[dict] = None


@dataclass
class Check:
    key: str
    agent: str
    label: str
    run: Callable[[Session, Context], Optional[list]]
    extra: dict = field(default_factory=dict)


# ── whom it waits for ─────────────────────────────────────────────────────────

def _active(db: Session, role: str) -> list[User]:
    return db.scalars(select(User).where(User.role == role, User.is_active.is_(True)).order_by(User.id)).all()


def _covering(db: Session, roles: tuple, code: str) -> list[User]:
    """Active accounts of these roles whose own scope includes the site (an unscoped one does not count: it would be
    everybody's and so nobody's)."""
    from backend.services.access import site_warehouse_codes
    out = []
    for u in db.scalars(select(User).where(User.role.in_(roles), User.is_active.is_(True)).order_by(User.id)).all():
        codes = site_warehouse_codes(db, u)
        if codes is not None and code in codes:
            out.append(u)
    return out


def _names(users: list[User]) -> str:
    return "、".join((u.display_name or u.username) for u in users[:4]) + (" 等" if len(users) > 4 else "")


def steps(db: Session, route: str) -> list[dict]:
    """The route from the first person up: [{ids, role, label}] with only the steps somebody is on."""
    kind, _, value = route.partition(":")
    out = []
    if kind == "site":
        code = value.upper()
        for step, roles, label in (("lead", ("warehouse_manager", "wh"), "驻仓经理"), ("region", ("regional_manager",), "区域经理")):
            people = _covering(db, roles, code)
            if people:
                out.append({"ids": [u.id for u in people], "role": None, "label": f"{label} {_names(people)}", "step": step})
        chain = ["operations_director", "admin"]
    else:
        chain, role = [], value
        while role:
            chain.append(role)
            role = ROLE_UP.get(role)
        if chain[-1] != "admin":
            chain.append("admin")
    for role in chain:
        if _active(db, role):
            out.append({"ids": [], "role": role, "label": ROLE_LABELS.get(role, role), "step": role})
    return out


def route_roles(route: str) -> set[str]:
    kind, _, value = route.partition(":")
    if kind == "site":
        return {"warehouse_manager", "wh", "regional_manager", "operations_director"}
    out, role = set(), value
    while role:
        out.add(role)
        role = ROLE_UP.get(role)
    return out


def skipped_label(route: str) -> str:
    kind, _, value = route.partition(":")
    return f"{value} 仓没有驻仓经理" if kind == "site" else f"没有在用的{ROLE_LABELS.get(value, value)}账号"


def _assign(db: Session, item: AgentItem, level: int, now: datetime, first_days: int) -> Optional[dict]:
    route = steps(db, item.route)
    if not route:
        item.assigned_ids, item.assigned_role, item.assigned_label = None, "admin", "管理员"
        item.level, item.due_at = level, now + timedelta(days=UP_DAYS)
        return None
    level = min(level, len(route) - 1)
    step = route[level]
    item.level = level
    item.assigned_ids = json.dumps(step["ids"]) if step["ids"] else None
    item.assigned_role = step["role"]
    item.assigned_label = step["label"]
    item.due_at = now + timedelta(days=first_days if level == 0 else UP_DAYS)
    item.told_on = None
    return step


def assigned_ids(item: AgentItem) -> list[int]:
    try:
        return [int(x) for x in json.loads(item.assigned_ids or "[]")]
    except (TypeError, ValueError):
        return []


def _event(db: Session, item: AgentItem, actor: str, kind: str, text: str, at: Optional[datetime] = None) -> None:
    db.add(AgentEvent(item_id=item.id, actor=actor[:100], kind=kind, text=text, at=at or utcnow()))


def name(agent: str) -> str:
    return AGENTS.get(agent, {}).get("name", agent)


def _due_text(when: Optional[datetime]) -> str:
    if when is None:
        return ""
    local = when.replace(tzinfo=timezone.utc).astimezone(BERLIN)
    return f"{local:%Y-%m-%d}"


# ── who sees what ─────────────────────────────────────────────────────────────

def viewer_roles(item: AgentItem) -> set[str]:
    try:
        return set(json.loads(item.viewer_roles or "[]"))
    except (TypeError, ValueError):
        return set()


def may_see(db: Session, user: User, item: AgentItem) -> bool:
    if item.check in HEALTH_CHECKS and user.role not in HEALTH_ROLES:
        return False
    if user.role in TOP_ROLES or user.id in assigned_ids(item):
        return True
    if user.role not in viewer_roles(item):
        return False
    if item.warehouse_code and user.role in SITE_ROLES:
        from backend.services.access import site_warehouse_codes
        codes = site_warehouse_codes(db, user)
        return codes is None or item.warehouse_code in codes
    return True


def is_mine(db: Session, user: User, item: AgentItem) -> bool:
    if item.status != "open":
        return False
    if user.id in assigned_ids(item):
        return True
    return bool(item.assigned_role) and item.assigned_role == user.role and may_see(db, user, item)


# ── the round ─────────────────────────────────────────────────────────────────

def paused(db: Session) -> set[str]:
    from backend.models.system_setting import SystemSetting
    row = db.get(SystemSetting, PAUSE_SETTING)
    try:
        return set(json.loads(row.value)) if row else set()
    except (TypeError, ValueError):
        return set()


def set_paused(db: Session, agents: set[str], actor: str) -> set[str]:
    from backend.models.system_setting import SystemSetting
    agents = {a for a in agents if a in AGENTS}
    row = db.get(SystemSetting, PAUSE_SETTING)
    if row is None:
        db.add(SystemSetting(key=PAUSE_SETTING, value=json.dumps(sorted(agents)), updated_by=actor))
    else:
        row.value, row.updated_by = json.dumps(sorted(agents)), actor
    return agents


def _reader() -> User:
    return User(id=0, username="agents", display_name=SENDER, role="admin", is_active=True, account_category="non_employee")


def _open_items(db: Session, check: str) -> dict[str, AgentItem]:
    return {i.key: i for i in db.scalars(select(AgentItem).where(AgentItem.check == check, AgentItem.status == "open")).all()}


def _new_item(db: Session, chk: Check, f: Finding, ctx: Context, earlier: Optional[AgentItem]) -> AgentItem:
    owner = f.agent or chk.agent
    item = AgentItem(key=f.key[:160], check=chk.key, agent=owner, found_by=chk.agent, kind=f.kind, severity=f.severity,
                     title=f.title[:300], detail=f.detail or None, href=f.href, status="open", route=f.route,
                     warehouse_code=(f.warehouse or "").upper() or None, employee_id=f.employee,
                     viewer_roles=json.dumps(sorted(DOMAIN_ROLES.get(owner, set()) | DOMAIN_ROLES.get(chk.agent, set())
                                                    | route_roles(f.route))),
                     first_seen=ctx.now, last_seen=ctx.now)
    db.add(item)
    db.flush()
    _event(db, item, name(chk.agent), "found", f"{name(chk.agent)} 发现：{f.title}", ctx.now)
    if earlier is not None:
        _event(db, item, name(owner), "reopened",
               f"之前（{earlier.resolved_at:%Y-%m-%d}）{earlier.resolution or '暂不处理'}；到期后情况还在，重新打开。", ctx.now)
    if owner != chk.agent:
        _event(db, item, name(chk.agent), "handed", f"{name(chk.agent)} → {name(owner)}：{f.handoff or '这件事归它管'}", ctx.now)
    route = steps(db, f.route)
    if route and f.route.startswith("site:") and route[0]["step"] != "lead":
        _event(db, item, name(owner), "skipped", f"{skipped_label(f.route)}，直接交给{route[0]['label']}。", ctx.now)
    step = _assign(db, item, 0, ctx.now, f.due_days)
    if step is None:
        _event(db, item, name(owner), "skipped", f"{skipped_label(f.route)}，路线上没有人，交给管理员。", ctx.now)
    _event(db, item, name(owner), "asked", f"{name(owner)} 交给{item.assigned_label}，{_due_text(item.due_at)} 前处理。", ctx.now)
    return item


def run_check(db: Session, chk: Check, ctx: Context) -> dict:
    result = {"check": chk.key, "agent": chk.agent, "ok": True, "found": 0, "new": 0, "resolved": 0}
    try:
        findings = chk.run(db, ctx)
    except Exception as exc:   # one failing check must not stop the others; the system agent reports it
        db.rollback()
        result.update(ok=False, error=f"{type(exc).__name__}: {exc}"[:300])
        _check_failed(db, chk, ctx, result["error"], traceback.format_exc(limit=3))
        db.add(AgentRun(agent=chk.agent, check=chk.key, ok=False, error=result["error"], at=ctx.now))
        db.commit()
        return result
    _check_ok(db, chk, ctx)
    if findings is None:       # the check has nothing to say this time (e.g. no job results in this process)
        db.commit()
        return result
    seen: set[str] = set()
    current = _open_items(db, chk.key)
    for f in findings:
        key = f.key[:160]
        if key in seen:
            continue
        seen.add(key)
        result["found"] += 1
        item = current.get(key)
        if item is not None:
            item.last_seen = ctx.now
            if item.title != f.title[:300]:
                _event(db, item, name(item.agent), "changed", f"情况有变：{f.title}", ctx.now)
                item.title = f.title[:300]
            item.detail, item.severity = f.detail or None, f.severity
            continue
        earlier = db.scalar(select(AgentItem).where(AgentItem.key == key, AgentItem.status == "dismissed")
                            .order_by(AgentItem.id.desc()).limit(1))
        if earlier is not None and earlier.snooze_until and earlier.snooze_until >= ctx.today:
            continue           # a person decided to leave it until then
        _new_item(db, chk, f, ctx, earlier)
        result["new"] += 1
    for key, item in current.items():
        if key not in seen:
            item.status, item.resolved_at = "resolved", ctx.now
            item.resolution = "情况已经不在了"
            _event(db, item, name(item.agent), "resolved", f"{name(item.agent)} 复查：情况已经不在了，这件事结束。", ctx.now)
            result["resolved"] += 1
    db.add(AgentRun(agent=chk.agent, check=chk.key, ok=True, found=result["found"], new=result["new"],
                    resolved=result["resolved"], at=ctx.now))
    db.commit()
    return result


def _check_failed(db: Session, chk: Check, ctx: Context, error: str, trace: str) -> None:
    key = f"sys.check:{chk.key}"
    item = db.scalar(select(AgentItem).where(AgentItem.key == key, AgentItem.status == "open"))
    if item is not None:
        item.last_seen, item.detail = ctx.now, error
        return
    sys_check = Check("sys.checks", "sys", "智能体检查出错", lambda db, ctx: None)
    _new_item(db, sys_check, Finding(key=key, title=f"{name(chk.agent)}的检查「{chk.label}」出错，这项暂时没人看着",
                                     detail=f"{error}\n{trace[-600:]}", route="role:admin", severity="high", due_days=1,
                                     href="/agents"), ctx, None)


def _check_ok(db: Session, chk: Check, ctx: Context) -> None:
    item = db.scalar(select(AgentItem).where(AgentItem.key == f"sys.check:{chk.key}", AgentItem.status == "open"))
    if item is not None:
        item.status, item.resolved_at, item.resolution = "resolved", ctx.now, "检查又正常了"
        _event(db, item, name("sys"), "resolved", f"「{chk.label}」又正常运行了，这件事结束。", ctx.now)


def follow_up(db: Session, ctx: Context) -> int:
    """Open items past their time go one step up the route."""
    moved = 0
    for item in db.scalars(select(AgentItem).where(AgentItem.status == "open", AgentItem.due_at.is_not(None),
                                                   AgentItem.due_at < ctx.now)).all():
        route = steps(db, item.route)
        before, was_due = item.assigned_label, item.due_at
        if item.level + 1 >= len(route):
            continue           # the top of the route: stays there, reminded every few days
        _assign(db, item, item.level + 1, ctx.now, UP_DAYS)
        item.claimed_by = item.claimed_at = None
        _event(db, item, name(item.agent), "escalated",
               f"{before} 到 {_due_text(was_due)} 没处理，{name(item.agent)} 往上交给{item.assigned_label}，"
               f"{_due_text(item.due_at)} 前处理。", ctx.now)
        moved += 1
    db.commit()
    return moved


def notify(db: Session, ctx: Context) -> int:
    """One message per person (or role) and round with everything new, gone up, or due for a reminder."""
    buckets: dict[tuple[str, object], list[AgentItem]] = {}
    rank = {"high": 0, "medium": 1, "low": 2}
    open_items = sorted(db.scalars(select(AgentItem).where(AgentItem.status == "open")).all(),
                        key=lambda i: (rank.get(i.severity, 1), i.kind != "decision", i.id))
    for item in open_items:
        if item.told_on is not None and (ctx.today - item.told_on).days < REMIND_EVERY_DAYS:
            continue
        reminder = item.told_on is not None
        targets = [("user", i) for i in assigned_ids(item)] or ([("role", item.assigned_role)] if item.assigned_role else [])
        for target in targets:
            buckets.setdefault(target, []).append(item)
        item.told_on = ctx.today
        if reminder:
            _event(db, item, name(item.agent), "reminded", f"{name(item.agent)} 再次提醒{item.assigned_label}。", ctx.now)
    sent = 0
    for (kind, who), items in buckets.items():
        lines = []
        for item in items[:30]:
            mark = "【要你决定】" if item.kind == "decision" else ""
            lines.append(f"· {mark}{name(item.agent)}：{item.title}（{_due_text(item.due_at)} 前）")
        if len(items) > 30:
            lines.append(f"…… 还有 {len(items) - 30} 件")
        body = "\n".join(lines) + "\n\n到「智能体」页面看每件事的来龙去脉，办好了点「处理好了」，智能体会马上复查。"
        subject = f"智能体：{len(items)} 件事等你处理"
        priority = "high" if any(i.severity == "high" for i in items) else "normal"
        if kind == "user":
            user = db.get(User, who)
            if user is None or not user.is_active:
                continue
            db.add(SystemMessage(sender="system", sender_display=SENDER, recipient=user.username, msg_type="task",
                                 priority=priority, subject=subject, body=body))
        else:
            db.add(SystemMessage(sender="system", sender_display=SENDER, recipient_role=who, msg_type="task",
                                 priority=priority, subject=subject, body=body))
        sent += 1
    db.commit()
    return sent


def checks() -> list[Check]:
    from backend.services import agent_checks
    return agent_checks.CHECKS


def run(db: Session, *, now: Optional[datetime] = None, hour: Optional[int] = None, only: Optional[set[str]] = None,
        job_failures: Optional[dict] = None, quiet: bool = False) -> dict:
    """One round: every check of every agent that is not paused, then follow-up and messages. Returns a summary."""
    now = now or utcnow()
    local = now.replace(tzinfo=timezone.utc).astimezone(BERLIN)
    ctx = Context(today=local.date(), now=now, reader=_reader(), job_failures=job_failures)
    stopped = paused(db)
    results = [run_check(db, chk, ctx) for chk in checks()
               if chk.agent not in stopped and (only is None or chk.key in only)]
    moved = follow_up(db, ctx)
    told = 0 if quiet or (local.hour if hour is None else hour) < QUIET_BEFORE_HOUR else notify(db, ctx)
    db.execute(AgentRun.__table__.delete().where(AgentRun.at < now - timedelta(days=RUN_RETENTION_DAYS)))
    db.commit()
    return {"checks": results, "escalated": moved, "messages": told,
            "new": sum(r["new"] for r in results), "resolved": sum(r["resolved"] for r in results),
            "failed": [r["check"] for r in results if not r["ok"]]}


# ── people act on an item ─────────────────────────────────────────────────────

def claim(db: Session, item: AgentItem, user: User) -> None:
    now = utcnow()
    item.claimed_by, item.claimed_at = user.display_name or user.username, now
    item.due_at = max(item.due_at or now, now + timedelta(days=UP_DAYS))
    _event(db, item, item.claimed_by, "claimed", f"{item.claimed_by} 说：我来处理。{_due_text(item.due_at)} 前不往上交。")


def done(db: Session, item: AgentItem, user: User, note: str = "") -> dict:
    """The person says it is done: the check runs again at once and closes it, or says it is still there."""
    who = user.display_name or user.username
    _event(db, item, who, "done", f"{who} 说处理好了。" + (f"说明：{note}" if note else ""))
    db.commit()
    return _recheck(db, item)


def _recheck(db: Session, item: AgentItem) -> dict:
    chk = next((c for c in checks() if c.key == item.check), None)
    if chk is None:
        return {"status": item.status}
    ctx = Context(today=local_now().date(), now=utcnow(), reader=_reader())
    run_check(db, chk, ctx)
    db.refresh(item)
    if item.status == "open":
        _event(db, item, name(item.agent), "still_there", f"{name(item.agent)} 马上复查了：情况还在（{item.title}）。")
        db.commit()
    return {"status": item.status}


def record(db: Session, item: AgentItem, user: User, *, done_on: date, outcome: str, note: str, employee_ids: list[int]) -> dict:
    """The person records the statutory step that was taken (services/statutory.py): kept in the register, then the check
    runs again. ValueError with the reason when the entry is not complete."""
    from backend.services import statutory
    who = user.display_name or user.username
    text = statutory.record(db, item, done_on=done_on, outcome=outcome, note=note, employee_ids=employee_ids, actor=who,
                            today=local_now().date())
    _event(db, item, who, "recorded", f"{who} 登记：{text}")
    db.commit()
    result = _recheck(db, item)
    if item.status == "resolved":
        item.resolution = f"{who} 登记：{text}"[:500]
        db.commit()
    return result


def dismiss(db: Session, item: AgentItem, user: User, reason: str, days: int) -> None:
    who = user.display_name or user.username
    days = max(1, min(SNOOZE_MAX_DAYS, int(days)))
    until = local_now().date() + timedelta(days=days)
    item.status, item.resolved_at, item.snooze_until = "dismissed", utcnow(), until
    what = "已决定" if item.kind == "decision" else "暂不处理"
    item.resolution = f"{who} {what}：{reason}"[:500]
    _event(db, item, who, "dismissed", f"{who} {what}（到 {until:%Y-%m-%d}）：{reason}")


# ── the system agent's view of the hourly jobs ───────────────────────────────

_JOB_RESULTS: dict[str, Optional[str]] = {}


def record_job(label: str, error: Optional[str]) -> None:
    """Called by the hourly job loop (services/terminations._run_due_jobs) for every job: None = it worked."""
    _JOB_RESULTS[label] = error


def job_results() -> Optional[dict]:
    return dict(_JOB_RESULTS) if _JOB_RESULTS else None


def backup_off() -> bool:
    """Only for a PostgreSQL database (the live system); a local copy or a test database has no backup to keep."""
    if not os.getenv("DATABASE_URL", "").startswith("postgres"):
        return False
    from backend.services.backup import configuration
    return not configuration()["enabled"]


def counts(db: Session) -> dict:
    rows = db.execute(select(AgentItem.agent, AgentItem.status, AgentItem.kind, func.count(AgentItem.id))
                      .group_by(AgentItem.agent, AgentItem.status, AgentItem.kind)).all()
    out = {key: {"open": 0, "decisions": 0, "resolved": 0, "dismissed": 0} for key in AGENTS}
    for agent, status, kind, n in rows:
        box = out.setdefault(agent, {"open": 0, "decisions": 0, "resolved": 0, "dismissed": 0})
        if status == "open":
            box["open"] += n
            if kind == "decision":
                box["decisions"] += n
        elif status in box:
            box[status] += n
    return out
