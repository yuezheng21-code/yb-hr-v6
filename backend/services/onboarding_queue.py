"""Scoped HR inbox. Only item states and draft flags are read, never blob contents or form values."""
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import and_, case, func, or_, select

from backend.models.employee import Employee as E
from backend.models.onboarding_docs import OnboardingCase as C, OnboardingItem as I
from backend.models.user import User
from backend.services import onboarding_docs as flow
from backend.services.access import business_date, scoped_employees


class QueueFilter(BaseModel):
    q: str = Field("", max_length=60)
    warehouse: str = Field("", max_length=100)
    code: str = Field("", max_length=30)
    stage: Literal["all", "missing", "draft", "returned", "waiting", "stale", "late", "assisted", "closed"] = "all"
    page: int = Field(1, ge=1, le=1000000)


def inbox(db, user, f: QueueFilter):
    if f.code and f.code not in flow.ITEMS:
        raise HTTPException(400, "没有这一项")
    today, cutoff = business_date(), flow.utcnow() - flow.HR_CHECK_AFTER
    # Inactive employees awaiting the hourly close job never appear in the work queue.
    active = and_(E.status == "active", or_(E.source_type.in_(["own", ""]), E.source_type.is_(None)))
    scope = scoped_employees(select(E.id).join(C, C.employee_id == E.id), user).where(
        or_(and_(C.status.in_(flow.OPEN), active), C.status.in_(["complete", "cancelled"])))
    sites = db.scalars(select(E.primary_warehouse).where(
        E.id.in_(scope), E.primary_warehouse.is_not(None), E.primary_warehouse != ""
    ).distinct().order_by(E.primary_warehouse)).all()
    if f.warehouse:
        scope = scope.where(E.primary_warehouse == f.warehouse)
    if f.q.strip():
        q = f.q.strip().lower()
        scope = scope.where(or_(func.lower(E.name).contains(q, autoescape=True),
                                func.lower(E.emp_no).contains(q, autoescape=True)))

    def flag(expr):
        return func.max(case((expr, 1), else_=0))

    owed = and_(I.required.is_(True), I.status.in_(["pending", "returned"]))
    draft = and_(I.status == "pending", I.file_ids.is_not(None), I.file_ids != "[]")
    pending = I.status == "submitted"
    flags = select(I.case_id, flag(owed).label("missing"), flag(draft).label("draft"),
                   flag(I.status == "returned").label("returned"), flag(pending).label("waiting"),
                   flag(and_(pending, I.submitted_at <= cutoff)).label("stale")
                   ).where(I.code.in_([f.code] if f.code else list(flow.ITEMS))).group_by(I.case_id).subquery()
    # A selected material must itself match the selected state, not just another item in the case.
    opened = C.status.in_(flow.OPEN)
    missing = and_(opened, flags.c.missing == 1)
    filters = {"all": opened, "missing": missing, "late": and_(missing, C.due_date < today),
               "assisted": and_(missing, User.is_active.is_not(True)), "closed": ~opened}
    for key in ("draft", "returned", "waiting", "stale"):
        filters[key] = and_(opened, flags.c[key] == 1)
    base = (select(C.id, C.due_date, C.status, User.is_active.label("login"),
                   *(case((value, 1), else_=0).label(key) for key, value in filters.items()))
            .join(E, E.id == C.employee_id).join(flags, flags.c.case_id == C.id)
            .outerjoin(User, User.id == E.user_id).where(E.id.in_(scope))).subquery()
    summary = dict(db.execute(select(*(func.coalesce(func.sum(base.c[k]), 0).label(k)
                                       for k in filters))).mappings().one())
    total, size = summary[f.stage], 50
    page = min(f.page, max(1, (total + size - 1) // size))
    stmt = (select(C, E.id, E.name, E.emp_no, E.primary_warehouse, E.join_date, base.c.login)
            .join(E, E.id == C.employee_id).join(base, base.c.id == C.id).where(base.c[f.stage] == 1)
            .order_by(base.c.stale.desc(), base.c.waiting.desc(), C.due_date, C.id)
            .offset((page - 1) * size).limit(size))
    rows = db.execute(stmt).all()
    groups = {c.id: [] for c, *_ in rows}
    if groups:
        for i in db.execute(select(I.case_id, I.code, I.status, I.required, draft.label("draft"))
                            .where(I.case_id.in_(groups), I.code.in_(list(flow.ITEMS))).order_by(I.id)):
            groups[i.case_id].append(i)
    result = []
    for c, emp_id, name, number, warehouse, joined, login in rows:
        items = groups[c.id]
        has_gap = c.status in flow.OPEN and bool(flow.missing(items))
        result.append(dict(id=c.id, employee_id=emp_id, name=name, emp_no=number, warehouse=warehouse,
                           join_date=joined, status=c.status, due_date=c.due_date, has_login=bool(login),
                           progress=flow.progress(items), overdue_days=max(0, (today-c.due_date).days) if has_gap else 0,
                           next_reminder=flow.next_reminder(c, today) if has_gap else None,
                           items=[dict(code=i.code, status=i.status, required=i.required, draft=i.draft) for i in items]))
    return dict(items=result, summary=summary, total=total, page=page, size=size, warehouses=sites,
                rules=dict(before=flow.REMIND_BEFORE, every=flow.REMIND_AFTER_EVERY, times=flow.REMIND_AFTER_TIMES),
                materials={key: spec["label"] for key, spec in flow.ITEMS.items()})
