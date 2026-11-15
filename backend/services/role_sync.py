"""账号角色跟着花名册走 (docs/花名册主数据与出入口.md, decision B 2026-11-15).

The roster is where a person's position is kept; the linked account takes the role the position names (职位表). A move
into or out of an office role (人事, 财务, 行政, 董事长, CEO, 运营总监) is confirmed first by 管理员 or 董事长 — the roster is
HR's, and HR must not hand out (or take away) finance, HR or director rights by editing a position. A change among
site / region roles takes effect at once. 管理员 accounts are never changed, and no position gives 管理员.

The same rule covers the head appointment of a department (services/departments.sync_head_roles): an office role
given by the org chart is confirmed the same way unless 管理员 / 董事长 made the appointment."""
from __future__ import annotations

import json
from datetime import datetime
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models.org_structure import RoleChangeRequest
from backend.models.user import User

CONFIRMERS = frozenset({"admin", "chair"})
OFFICE_ROLES = frozenset({"admin", "hr", "fin", "office_admin", "chair", "ceo", "operations_director"})


def needs_confirmation(current: str, target: str, actor) -> bool:
    return (current in OFFICE_ROLES or target in OFFICE_ROLES) and getattr(actor, "role", None) not in CONFIRMERS


def _supersede(db: Session, user_id: int, actor) -> None:
    for row in db.scalars(select(RoleChangeRequest).where(RoleChangeRequest.user_id == user_id,
                                                          RoleChangeRequest.status == "pending")).all():
        row.status, row.decided_at = "superseded", datetime.utcnow()
        row.decided_by_user_id = getattr(actor, "id", None)


def _apply(db: Session, account: User, role: str, actor, why: str) -> None:
    from backend.services import departments
    departments._set_role(db, account, role, actor, why)
    db.flush()
    departments.claim_unique_head(db, account, actor)


def request_or_apply(db: Session, account: Optional[User], target: Optional[str], actor, *, why: str,
                     employee_id: Optional[int] = None, position: Optional[str] = None) -> Optional[dict]:
    """Move the account to `target` now, or file a request for 管理员 / 董事长. Returns what happened (None: nothing)."""
    if account is None or not account.is_active or not target or account.role == target:
        if account is not None and target and account.role == target:
            _supersede(db, account.id, actor)      # the roster agrees with the account again: nothing left to confirm
        return None
    if account.role == "admin" or target == "admin":
        return {"status": "kept", "user": account.display_name, "from": account.role, "to": target}
    _supersede(db, account.id, actor)
    if needs_confirmation(account.role, target, actor):
        row = RoleChangeRequest(user_id=account.id, employee_id=employee_id, position=position, reason=why[:120],
                                from_role=account.role, to_role=target, requested_by_user_id=getattr(actor, "id", None))
        db.add(row)
        db.flush()
        return {"status": "pending", "id": row.id, "user": account.display_name, "from": account.role, "to": target}
    before = account.role
    _apply(db, account, target, actor, why)
    return {"status": "applied", "user": account.display_name, "from": before, "to": target}


def follow_position(db: Session, employee, actor) -> Optional[dict]:
    """After the roster set a position: the linked account follows the role the 职位表 gives it (a position without a
    role, or one not in the list, changes nothing)."""
    from backend.services import positions
    if employee is None or not getattr(employee, "user_id", None) or getattr(employee, "status", "active") != "active":
        return None
    target = positions.role_of(db, employee.position)
    return request_or_apply(db, db.get(User, employee.user_id), target, actor, why=f"职位 {employee.position}",
                            employee_id=employee.id, position=employee.position)


# ── confirming ──

def out(db: Session, row: RoleChangeRequest) -> dict:
    names = {u.id: u for u in db.scalars(select(User).where(User.id.in_(
        [i for i in (row.user_id, row.requested_by_user_id, row.decided_by_user_id) if i]))).all()}
    who = lambda uid: names[uid].display_name if uid in names else None
    return {"id": row.id, "user_id": row.user_id, "user": who(row.user_id),
            "username": names[row.user_id].username if row.user_id in names else None,
            "employee_id": row.employee_id, "position": row.position, "reason": row.reason,
            "from_role": row.from_role, "to_role": row.to_role, "status": row.status,
            "requested_by": who(row.requested_by_user_id), "created_at": row.created_at.isoformat() + "Z",
            "decided_by": who(row.decided_by_user_id),
            "decided_at": row.decided_at.isoformat() + "Z" if row.decided_at else None}


def decide(db: Session, request_id: int, approve: bool, actor) -> RoleChangeRequest:
    if getattr(actor, "role", None) not in CONFIRMERS:
        raise HTTPException(403, "账号角色变更只能由管理员或董事长确认")
    row = db.scalar(select(RoleChangeRequest).where(RoleChangeRequest.id == request_id).with_for_update())
    if row is None:
        raise HTTPException(404, "这条角色变更不存在")
    if row.status != "pending":
        raise HTTPException(400, "这条角色变更已经处理过了")
    account = db.get(User, row.user_id)
    if approve:
        if account is None or not account.is_active:
            raise HTTPException(400, "账号已停用，不能改角色")
        if account.role != row.from_role:
            row.status, row.decided_at, row.decided_by_user_id = "superseded", datetime.utcnow(), actor.id
            db.flush()
            raise HTTPException(409, "账号的角色在这期间已经改过，这条变更作废了")
        _apply(db, account, row.to_role, actor, f"确认：{row.reason or ''}")
    row.status = "approved" if approve else "rejected"
    row.decided_at, row.decided_by_user_id = datetime.utcnow(), actor.id
    from backend.models.audit_log import AuditLog
    db.add(AuditLog(username=actor.username, user_display=actor.display_name,
                    action="role_change.approve" if approve else "role_change.reject", target_table="users",
                    target_id=str(row.user_id), detail=json.dumps({"request": row.id, "from": row.from_role,
                                                                   "to": row.to_role, "reason": row.reason},
                                                                  ensure_ascii=False)))
    db.flush()
    return row


def pending(db: Session) -> list[RoleChangeRequest]:
    return list(db.scalars(select(RoleChangeRequest).where(RoleChangeRequest.status == "pending")
                           .order_by(RoleChangeRequest.created_at)).all())
