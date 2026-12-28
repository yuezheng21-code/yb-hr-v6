"""外部顾问与合规必须项：到期计算、提醒、向行政提问（行政流转单，带对应顾问的联系方式）。"""
from __future__ import annotations

import calendar
import json
from datetime import date, timedelta
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models.compliance import ComplianceObligation, ExternalAdvisor
from backend.seed.compliance import ADVISOR_CATEGORIES, OBLIGATIONS, SUPERSEDED

FREQUENCIES = {"once": "一次", "monthly": "每月", "quarterly": "每季度", "semiannual": "每半年", "yearly": "每年",
               "biennial": "每 2 年", "event": "按事件"}
MONTHS = {"monthly": 1, "quarterly": 3, "semiannual": 6, "yearly": 12, "biennial": 24}
OBLIGATION_FIELDS = ("code", "category", "title", "legal_basis", "frequency", "owner_dept", "advisor_category", "applies_if",
                     "how_to", "evidence", "sources")
DEPTS = {"admin": "行政", "hr": "人事", "fin": "财务", "ops": "运营"}
DEPT_ROLE = {"admin": "admin", "hr": "hr", "fin": "fin", "ops": "mgr"}
REMIND_DAYS = (30, 14, 7, 0)


def add_months(d: date, months: int) -> date:
    y, m = divmod(d.month - 1 + months, 12)
    year, month = d.year + y, m + 1
    return date(year, month, min(d.day, calendar.monthrange(year, month)[1]))


def first_due(due, today: date) -> Optional[date]:
    """Seed hint → the next date on or after today."""
    if not due:
        return None
    kind = due[0]
    if kind == "monthly":
        d = date(today.year, today.month, min(due[1], calendar.monthrange(today.year, today.month)[1]))
        return d if d >= today else add_months(d, 1)
    if kind == "yearly":
        d = date(today.year, due[1], due[2])
        return d if d >= today else date(today.year + 1, due[1], due[2])
    if kind == "date":       # a fixed first day; a system set up later starts today
        return max(date(*due[1:]), today)
    if kind == "semiannual":
        cands = sorted(date(today.year + k, m, dd) for k in (0, 1) for m, dd in due[1])
        return next(c for c in cands if c >= today)
    return None


def next_after(o: ComplianceObligation, done_on: date) -> Optional[date]:
    """After completing: the next due date. Fixed calendar items move to their next anchor; others by the interval."""
    if o.frequency in ("once", "event"):
        return None
    base = o.next_due or done_on
    nxt = add_months(base, MONTHS[o.frequency])
    while nxt <= done_on:
        nxt = add_months(nxt, MONTHS[o.frequency])
    return nxt


def seed(db: Session, today: date) -> int:
    """Create missing obligations (codes already present are never overwritten: 行政 may have edited them). Only a default
    text the law has overtaken is replaced, and only where the row still carries it word for word (SUPERSEDED)."""
    rows = {o.code: o for o in db.scalars(select(ComplianceObligation)).all()}
    have, n = set(rows), 0
    current = {o[0]: dict(zip(OBLIGATION_FIELDS, o)) for o in OBLIGATIONS}
    for (code, field), old in SUPERSEDED.items():
        if code in rows and getattr(rows[code], field) in old:
            setattr(rows[code], field, current[code][field])
    for (code, cat, title, basis, freq, dept, adv_cat, applies, how, evidence, sources, due) in OBLIGATIONS:
        if code in have:
            continue
        db.add(ComplianceObligation(code=code, category=cat, title=title, legal_basis=basis, frequency=freq, owner_dept=dept,
                                    advisor_category=adv_cat, applies_if=applies, how_to=how, evidence=evidence, sources=sources,
                                    next_due=first_due(due, today), status="open", updated_by="system"))
        n += 1
    return n


def primary_for(db: Session, category: str) -> Optional[ExternalAdvisor]:
    return db.scalar(select(ExternalAdvisor).where(ExternalAdvisor.category == category, ExternalAdvisor.is_primary == True,  # noqa: E712
                                                   ExternalAdvisor.status != "ended").limit(1))


def playbooks(db: Session) -> list[dict]:
    """Emergency and exception procedures, each step with the current primary advisor's contact."""
    from backend.seed.playbooks import PLAYBOOKS
    cards: dict[str, dict] = {}

    def card(cat: Optional[str]) -> Optional[dict]:
        if not cat:
            return None
        if cat not in cards:
            cards[cat] = contact_card(primary_for(db, cat), cat)
        return cards[cat]

    out = []
    for p in PLAYBOOKS:
        steps = [{"phase": ph, "who": who, "action": act, "advisor": card(cat),
                  "link": {"label": link[0], "path": link[1]} if link else None} for ph, who, act, cat, link in p["steps"]]
        contacts = list({c["category"]: c for c in (s["advisor"] for s in steps) if c}.values())
        out.append({**{k: v for k, v in p.items() if k != "steps"}, "steps": steps, "contacts": contacts})
    return out


def advisor_for(db: Session, o: ComplianceObligation) -> Optional[ExternalAdvisor]:
    """The firm responsible for an obligation: the one set on it, else the primary of its advisor category."""
    if o.advisor_id:
        a = db.get(ExternalAdvisor, o.advisor_id)
        if a and a.status != "ended":
            return a
    if not o.advisor_category:
        return None
    return primary_for(db, o.advisor_category)


def contact_card(a: Optional[ExternalAdvisor], category: Optional[str]) -> dict:
    cat = ADVISOR_CATEGORIES.get(category or "", {})
    if a is None:
        return {"category": category, "category_label": cat.get("label"), "missing": True,
                "hint": f"还没有指定{cat.get('label', '对应顾问')}：请行政在「外部顾问与合规 › 服务商」里登记并设为主责"}
    return {"category": a.category, "category_label": cat.get("label"), "advisor_id": a.id, "firm": a.firm,
            "contact_person": a.contact_person, "phone": a.phone, "email": a.email, "address": a.address,
            "languages": a.languages, "status": a.status, "missing": False}


def remind_due(db: Session) -> int:
    """Hourly job: obligations due in 30 / 14 / 7 / 0 days (or overdue) → message to the owning department and 行政;
    advisor contracts ending within 60 days → 行政. One message per milestone."""
    from backend.models.message import SystemMessage
    from backend.services.access import business_date
    today = business_date()
    sent = 0

    def once(role: str, subject: str, body: str, high: bool) -> bool:
        if db.scalar(select(SystemMessage.id).where(SystemMessage.subject == subject[:200], SystemMessage.recipient_role == role)):
            return False
        db.add(SystemMessage(sender="system", sender_display="合规提醒", recipient_role=role, subject=subject[:200], body=body,
                             msg_type="task", priority="high" if high else "normal"))
        return True

    for o in db.scalars(select(ComplianceObligation).where(ComplianceObligation.status != "na",
                                                           ComplianceObligation.next_due.is_not(None))).all():
        left = (o.next_due - today).days
        milestone = next((m for m in sorted(REMIND_DAYS) if left <= m), None)
        if milestone is None:
            continue
        label = "已逾期" if left < 0 else ("今天到期" if left == 0 else f"{left} 天后到期")
        subject = f"合规必须项 {o.title}：{o.next_due:%d.%m.%Y} {('逾期' if left < 0 else f'≤{milestone}天')}"
        card = contact_card(advisor_for(db, o), o.advisor_category)
        who = card["hint"] if card["missing"] else f"{card['firm']} {card.get('contact_person') or ''} {card.get('phone') or ''} {card.get('email') or ''}".strip()
        body = (f"{o.title}（{FREQUENCIES.get(o.frequency, o.frequency)}，负责部门：{DEPTS.get(o.owner_dept, o.owner_dept)}）{label}。\n"
                f"怎么做：{o.how_to or '—'}\n要留存：{o.evidence or '—'}\n对接：{who}\n"
                "完成后在「行政 › 外部顾问与合规」点「完成」并上传凭证；有问题点「向行政提问」。")
        for role in {DEPT_ROLE.get(o.owner_dept, "admin"), "admin"}:
            if once(role, subject, body, left <= 7):
                sent += 1
    for a in db.scalars(select(ExternalAdvisor).where(ExternalAdvisor.status == "contracted", ExternalAdvisor.contract_end.is_not(None))).all():
        left = (a.contract_end - today).days
        if 0 <= left <= 60:
            subject = f"顾问合同到期：{a.firm}（{ADVISOR_CATEGORIES.get(a.category, {}).get('label', a.category)}）{a.contract_end:%d.%m.%Y}"
            if once("admin", subject, f"{a.firm} 的合同 {a.contract_end:%d.%m.%Y} 到期（解约期：{a.notice_period or '—'}）。请决定续约或更换。",
                    left <= 30):
                sent += 1
    if sent:
        db.commit()
    return sent


def ask_admin(db: Session, user, o: Optional[ComplianceObligation], category: str, title: str, question: str,
              priority: str = "normal", due: Optional[date] = None, handlers: Optional[list[str]] = None):
    """A question for an external advisor goes to 行政 as a workflow request carrying the advisor's contact.
    With `handlers` (行政 usernames) only those people are told; otherwise the whole 行政 role."""
    import secrets
    from datetime import datetime
    from backend.models.admin_workspace import AdminWorkflowRequest
    from backend.routers.admin_flows import _event, _notify, _resolve_handlers, _set_handlers

    picked = _resolve_handlers(db, handlers, "admin_processing")

    advisor = advisor_for(db, o) if o else db.scalar(select(ExternalAdvisor).where(
        ExternalAdvisor.category == category, ExternalAdvisor.is_primary == True, ExternalAdvisor.status != "ended").limit(1))  # noqa: E712
    card = contact_card(advisor, o.advisor_category if o else category)
    details = {"advisor": card, "obligation": {"id": o.id, "code": o.code, "title": o.title} if o else None,
               "question": question}
    source = {"wh": "warehouse", "mgr": "operations", "fin": "finance", "hr": "hr", "admin": "admin"}.get(user.role, "admin")
    row = AdminWorkflowRequest(
        request_no=f"ADM-{datetime.utcnow():%y%m%d}-{secrets.token_hex(3).upper()}", request_type="advisor_consultation",
        source_module=source, title=title.strip()[:200], summary=question.strip()[:8000],
        details_json=json.dumps(details, ensure_ascii=False, default=str), due_date=due, priority=priority,
        status="open", current_stage="admin_processing", current_owner_role="admin", requested_by=user.username)
    _set_handlers(row, picked)
    db.add(row)
    db.flush()
    _event(db, row, user, "created", None, "admin_processing", "向外部顾问咨询")
    _notify(db, user, "admin", row, "请对接对应的外部顾问：" + (card["hint"] if card["missing"] else f"{card['firm']} {card.get('contact_person') or ''}"))
    return row, card
