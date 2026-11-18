"""花名册 → 账号 (owner, 2026-11-18: 「姓名、邮箱、仓库、在职状态可以从花名册自动同步到账号」, docs/花名册主数据与出入口.md 5.3).

The personnel record is where a person's name, e-mail, home warehouse and employment status are kept; the login account
linked to it follows:
- 姓名 → 显示名称; 邮箱 → 关联邮箱 (also when HR clears it).
- 主仓库 → 绑定仓库 for 驻仓经理 / 驻仓组长 (SCOPED_SITE_ROLES): the binding is their management scope. A worker account is
  not bound (a binding makes an account warehouse-scoped, services/access._has_warehouse_constraints, and a worker works
  at the record's home and secondary sites); one bound earlier (old account creation) follows the home warehouse so a
  transfer does not leave it on the old site. Office and region accounts have no warehouse (services/org.check_account).
- 在职状态: leaving closes the login as decided at approval (services/terminations.end_employment, unchanged); coming back
  (a contract on the same record) opens the login the leave closed. A login 用户管理 locked by hand while the person
  works stays locked: that is a security lock, not an employment status.

A write to a record syncs what it changed (follow_record with the changed fields). Accounts that already differ from
their record are not overwritten at start-up: 用户管理 lists them (differences) and 管理员 syncs them (reconcile) — where
the record is empty and the account has a value (an e-mail typed only in 用户管理), the value goes into the record instead
of being cleared. 用户管理 shows the three fields of a linked account read-only (routers/admin)."""
from __future__ import annotations

import json
from typing import Iterable, Optional

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

SCOPED_SITE_ROLES = frozenset({"warehouse_manager", "team_leader", "wh"})
LABELS = {"display_name": "姓名", "email": "邮箱", "bound_warehouse": "仓库", "is_active": "登录"}
RECORD_FIELD = {"display_name": "name", "email": "email", "bound_warehouse": "primary_warehouse"}
# which account field a changed record field (or the account's role: its tier decides the warehouse) moves
FOLLOWS = {"name": "display_name", "email": "email", "primary_warehouse": "bound_warehouse", "role": "bound_warehouse"}


def linked_account(db: Session, employee):
    from backend.models.user import User
    return db.get(User, employee.user_id) if getattr(employee, "user_id", None) else None


def record_of(db: Session, account):
    from backend.models.employee import Employee
    return db.scalar(select(Employee).where(Employee.user_id == account.id)) if account is not None else None


def _email_taken(db: Session, email: str, account_id: int) -> bool:
    """Another active login with the same e-mail (written before the one-person-per-e-mail rule): copying it would make
    e-mail login ambiguous for both, so the account keeps its own until HR corrects the record."""
    from backend.models.user import User
    return db.scalar(select(User.id).where(func.lower(User.email) == email.lower(), User.id != account_id,
                                           User.is_active.is_(True)).limit(1)) is not None


def record_values(db: Session, employee, account) -> dict:
    """What the account shows for this record (a field left out cannot be synced: see _email_taken)."""
    from backend.services.org import TIER_SITE, tier_of_role
    values = {}
    name = (employee.name or "").strip()
    if name:
        values["display_name"] = name[:100]
    email = (employee.email or "").strip().lower() or None   # account e-mails are kept in lower case (schemas/user)
    if email is None or not _email_taken(db, email, account.id):
        values["email"] = email
    if tier_of_role(account.role) != TIER_SITE:
        values["bound_warehouse"] = None
    elif account.role in SCOPED_SITE_ROLES or (account.bound_warehouse or "").strip():
        values["bound_warehouse"] = (employee.primary_warehouse or "").strip() or None
    return values


def _same(field: str, a, b) -> bool:
    a, b = (a or None), (b or None)
    if field == "email" and a and b:
        return a.strip().lower() == b.strip().lower()
    return a == b


def _fill_record(db: Session, employee, field: str, value) -> bool:
    """The record is empty where the account has a value: may the value go into the record?"""
    if field == "email":
        from backend.services.login_id import check_employee_email
        try:
            check_employee_email(db, value, employee)
        except HTTPException:
            return False
        return len(value) <= 100
    if field == "bound_warehouse":
        from backend.services.org import TIER_SITE, employee_tier
        return employee_tier(db, employee) == TIER_SITE and len(value) <= 10
    return False


def differences(db: Session, employee, account) -> list[dict]:
    """Where the account differs from its record, and what syncing does: to_account (the account takes the record's
    value) or to_record (the record is empty, the account's value goes into it)."""
    out = []
    for field, value in record_values(db, employee, account).items():
        current = getattr(account, field) or None
        if _same(field, current, value):
            continue
        to_record = value is None and current is not None and _fill_record(db, employee, field, current)
        out.append({"field": field, "label": LABELS[field], "account": current, "record": value,
                    "action": "to_record" if to_record else "to_account"})
    if employee.status == "active" and account.account_category == "terminated":
        out.append({"field": "is_active", "label": LABELS["is_active"], "account": "已因离职关闭",
                    "record": "在职", "action": "to_account"})
    return out


def _audit(db: Session, actor, account, employee, why: str, changed: dict) -> None:
    from backend.models.audit_log import AuditLog
    db.add(AuditLog(username=getattr(actor, "username", None) or "system",
                    user_display=getattr(actor, "display_name", None) or "花名册同步",
                    action="account_follows_record", target_table="users", target_id=str(account.id),
                    detail=json.dumps({"employee_id": employee.id, "why": why, "changed": changed},
                                      ensure_ascii=False, default=str)))


def follow_record(db: Session, employee, actor=None, *, changed: Optional[Iterable[str]] = None,
                  why: str = "花名册") -> list[str]:
    """The linked account takes what changed on the record (`changed`: record fields name / email / primary_warehouse /
    status, or role for the account's own role; None = everything, for a new account). Returns the account fields that
    changed (audited)."""
    account = linked_account(db, employee)
    if account is None:
        return []
    wanted = None if changed is None else {FOLLOWS[f] for f in changed if f in FOLLOWS}
    done = {}
    for field, value in record_values(db, employee, account).items():
        if wanted is not None and field not in wanted:
            continue
        before = getattr(account, field)
        if not _same(field, before, value):
            done[field] = [before, value]
            setattr(account, field, value)
    if (changed is None or "status" in changed) and employee.status == "active" and account.account_category == "terminated":
        # back on the same record (a new contract): the login the leave closed opens again
        done["is_active"] = [account.is_active, True]
        account.account_category = "employee"
        account.is_active = True
    if done:
        _audit(db, actor, account, employee, why, done)
        db.flush()
    return list(done)


def reconcile(db: Session, employee, actor, *, why: str = "用户管理：按花名册同步") -> list[str]:
    """管理员 syncs an account that differs from its record (see differences): empty record fields take the account's
    value, everything else follows the record."""
    account = linked_account(db, employee)
    if account is None:
        return []
    filled = {}
    for row in differences(db, employee, account):
        if row["action"] == "to_record":
            column = RECORD_FIELD[row["field"]]
            filled[column] = [getattr(employee, column), row["account"]]
            setattr(employee, column, row["account"])
    if filled:
        from backend.models.audit_log import AuditLog
        db.add(AuditLog(username=getattr(actor, "username", None) or "system",
                        user_display=getattr(actor, "display_name", None), action="employee.update",
                        target_table="employees", target_id=str(employee.id),
                        detail=json.dumps({**filled, "why": "账号上有、员工档案上空着：写进员工档案（" + why + "）"},
                                          ensure_ascii=False, default=str)))
    return [f"花名册.{c}" for c in filled] + follow_record(db, employee, actor, why=why)


def differing(db: Session) -> list[tuple]:
    """Every linked account that differs from its record: [(employee, account, differences)]."""
    from backend.models.employee import Employee
    from backend.models.user import User
    out = []
    for employee, account in db.execute(select(Employee, User).join(User, Employee.user_id == User.id)
                                        .order_by(Employee.id)).all():
        rows = differences(db, employee, account)
        if rows:
            out.append((employee, account, rows))
    return out
