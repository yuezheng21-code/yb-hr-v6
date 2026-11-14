"""部门兼任 and 身份切换 (docs/组织架构与权限分级决策.md 5).

An account can hold appointments (DepartmentAssignment) to work for another department in one department function.
It switches to one of them; the session token then carries the appointment ("act"), and every request re-checks it:
while it is valid, the request runs with that function's role and that role's permission template only (not the
account's own custom permissions, delegated grants, warehouse / region bindings or delegation authority). An
appointment that has ended, expired or lost its department falls back to the account's own role on the next request.

Why a switch and not merged permissions: about 400 places decide by the account's role; merging two roles would mean
rewriting each of them. One identity at a time also keeps the separation of duties (never 调薪 and 发薪 at once), and
every audit row says in which function it was done (AuditLog.acting_as, journal actor role "hr@acting#12")."""
from __future__ import annotations

from datetime import date
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import event, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from backend.models.org_structure import Department, DepartmentAssignment
from backend.models.user import User
from backend.services.access import business_date

# Department functions an appointment can give (decision 5.3); never 管理员 / 董事长 / CEO / 总监 or a site appointment.
ACTING_ROLES = ("hr", "fin", "office_admin", "mgr")
OFFICE_ROLES = frozenset({"hr", "fin", "office_admin"})       # office tier: no warehouse / region binding
APPOINTER_ROLES = frozenset({"admin", "chair", "ceo"})
INCOMPATIBLE = frozenset({"hr", "fin"})                       # 人事 + 财务 on one person
OUTSIDE = frozenset({"client", "sup"})
MAX_DAYS = 365
_BINDINGS = ("bound_warehouse", "bound_zone", "bound_biz_line", "bound_supplier_id")


def is_current(row: DepartmentAssignment, today: Optional[date] = None) -> bool:
    today = today or business_date()
    return row.ended_at is None and row.start_date <= today <= row.end_date


def current_for(db: Session, user_id: int, today: Optional[date] = None) -> list[DepartmentAssignment]:
    today = today or business_date()
    return list(db.scalars(select(DepartmentAssignment).where(
        DepartmentAssignment.user_id == user_id, DepartmentAssignment.ended_at.is_(None),
        DepartmentAssignment.start_date <= today, DepartmentAssignment.end_date >= today,
    ).order_by(DepartmentAssignment.id)).all())


# ── the switch, per request ──

def primary_role(user) -> str:
    acting = getattr(user, "_acting", None)
    return acting["primary_role"] if acting else user.role


def acting_info(user) -> Optional[dict]:
    return dict(user._acting) if getattr(user, "_acting", None) else None


def apply(db: Session, user: User, assignment_id) -> bool:
    """Run this request in the appointment's function, when it is still valid for this account. Returns whether it
    did; an invalid one is ignored (the account works in its own role)."""
    try:
        row = db.get(DepartmentAssignment, int(assignment_id))
    except (TypeError, ValueError):
        return False
    if row is None or row.user_id != user.id or not is_current(row) or row.role not in ACTING_ROLES:
        return False
    department = db.get(Department, row.department_id)
    if department is None:
        return False
    values = {"role": row.role, "permissions": None, "permission_grants": None, "can_delegate_permissions": False}
    if row.role in OFFICE_ROLES:
        values.update({field: None for field in _BINDINGS})
    user._acting = {"id": row.id, "role": row.role, "department": department.name,
                    "department_id": department.id, "end_date": row.end_date.isoformat(), "primary_role": user.role}
    user._acting_values = values
    _set(user, values)
    db.info["acting_as"] = f"{row.role}@{department.name}#{row.id}"[:80]
    return True


def _set(user, values: dict, only=None) -> None:
    for field, value in values.items():
        if only is None or field in only:
            set_committed_value(user, field, value)


@event.listens_for(User, "refresh")
def _keep_acting(target, _context, attrs) -> None:
    """A commit expires the account; when its columns are loaded again the acting values come back on top."""
    values = getattr(target, "_acting_values", None)
    if values:
        _set(target, values, None if attrs is None else set(attrs))


@event.listens_for(Session, "before_flush")
def _mark_audit(session, _ctx, _instances) -> None:
    acting_as = session.info.get("acting_as")
    if not acting_as:
        return
    from backend.models.audit_log import AuditLog
    for obj in session.new:
        if isinstance(obj, AuditLog) and not obj.acting_as:
            obj.acting_as = acting_as


# ── appointments ──

def may_appoint(db: Session, user, department: Department) -> bool:
    from backend.services import departments as dept
    return user.role in APPOINTER_ROLES or user.id in dept.effective_heads(db, department.name)


def _date(value, label: str) -> date:
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError):
        raise HTTPException(400, f"{label}格式为 YYYY-MM-DD")


def appoint(db: Session, user, body: dict) -> DepartmentAssignment:
    department = db.get(Department, body.get("department_id")) if body.get("department_id") else None
    if department is None:
        raise HTTPException(400, "请选择兼任的部门")
    if not may_appoint(db, user, department):
        raise HTTPException(403, "只有管理员、董事长、CEO 或这个部门的负责人可以任命兼任")
    username = str(body.get("username") or "").strip()
    target = db.scalar(select(User).where(User.username == username)) if username else (
        db.get(User, body.get("user_id")) if body.get("user_id") else None)
    if target is None or not target.is_active or target.role in OUTSIDE:
        raise HTTPException(400, "兼任人必须是启用的内部账号")
    role = str(body.get("role") or "")
    if role not in ACTING_ROLES:
        raise HTTPException(400, "兼任的职能只能是人事、财务、行政或运营经理")
    own_role = primary_role(target)
    if role == own_role:
        raise HTTPException(400, "兼任的职能不能和本人的主角色相同")
    start, end = _date(body.get("start_date"), "开始日期"), _date(body.get("end_date"), "结束日期")
    today = business_date()
    if end < start or end < today:
        raise HTTPException(400, "结束日期不能早于开始日期或今天")
    if start < today:
        raise HTTPException(400, "开始日期不能早于今天")
    if (end - start).days + 1 > MAX_DAYS:
        raise HTTPException(400, f"兼任期限最长 {MAX_DAYS} 天，到期可以续")
    reason = str(body.get("reason") or "").strip()
    if not reason or len(reason) > 300:
        raise HTTPException(400, "请填写不超过 300 字的任命理由")
    others = db.scalars(select(DepartmentAssignment).where(
        DepartmentAssignment.user_id == target.id, DepartmentAssignment.ended_at.is_(None),
        DepartmentAssignment.end_date >= start, DepartmentAssignment.start_date <= end)).all()
    if any(o.department_id == department.id and o.role == role for o in others):
        raise HTTPException(400, "这段时间里已经有同一部门、同一职能的兼任")
    held = {own_role} | {o.role for o in others}
    incompatible = role in INCOMPATIBLE and bool(held & (INCOMPATIBLE - {role}))
    if incompatible and user.role not in APPOINTER_ROLES:
        raise HTTPException(403, "人事和财务落在同一个人身上（不相容职能），只有管理员、董事长或 CEO 可以任命")
    if incompatible and len(reason) < 10:
        raise HTTPException(400, "不相容职能（人事 + 财务）要写明理由（至少 10 个字）")
    row = DepartmentAssignment(user_id=target.id, department_id=department.id, role=role, start_date=start, end_date=end,
                               reason=reason, incompatible=incompatible, created_by_user_id=user.id)
    db.add(row)
    db.flush()
    return row


def may_end(db: Session, user, row: DepartmentAssignment) -> bool:
    department = db.get(Department, row.department_id)
    return (row.user_id == user.id or row.created_by_user_id == user.id
            or (department is not None and may_appoint(db, user, department)) or user.role in APPOINTER_ROLES)


def out(db: Session, row: DepartmentAssignment, accounts: Optional[dict] = None) -> dict:
    accounts = accounts if accounts is not None else {}
    account = accounts.get(row.user_id) or db.get(User, row.user_id)
    creator = accounts.get(row.created_by_user_id) or (db.get(User, row.created_by_user_id) if row.created_by_user_id else None)
    department = db.get(Department, row.department_id)
    from backend.models.employee import Employee
    employee_id = db.scalar(select(Employee.id).where(Employee.user_id == row.user_id, Employee.status == "active"))
    return {"id": row.id, "user_id": row.user_id, "username": account.username if account else None,
            "display_name": account.display_name if account else None,
            "primary_role": primary_role(account) if account else None, "employee_id": employee_id,
            "department_id": row.department_id, "department": department.name if department else None,
            "role": row.role, "start_date": row.start_date.isoformat(), "end_date": row.end_date.isoformat(),
            "reason": row.reason, "incompatible": row.incompatible, "current": is_current(row),
            "created_by": creator.display_name if creator else None,
            "ended_at": row.ended_at.isoformat() if row.ended_at else None, "end_reason": row.end_reason}
