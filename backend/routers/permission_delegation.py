"""Time-bound, department-scoped permission add-ons for designated directors."""
from __future__ import annotations

import json
from datetime import datetime, timedelta

from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.audit_log import AuditLog
from backend.models.employee import Employee
from backend.models.user import User
from backend.services.access import ROLE_PERMISSIONS, business_date, permissions

router = APIRouter(prefix="/api/v1/permission-delegation", tags=["permission delegation"])

# Deliberately small, low-risk set. PII, payroll, approvals, exports and account
# administration stay under the system administrator's control.
DELEGATABLE_PERMISSIONS = {
    "management.report.read",
    "management.report.write",
    "management.report.feedback",
    "hr.training.read",
    "hr.training.write",
    "personnel.request",
}
EMPLOYEE_CATEGORIES = {"employee", "probationary_worker"}


def _director_department(db: Session, user: User) -> str:
    if not user.is_active or not user.can_delegate_permissions:
        raise HTTPException(403, "该账号未被指定为部门权限负责人")
    employee = db.scalar(select(Employee).where(
        Employee.user_id == user.id, Employee.status == "active"
    ))
    department = (employee.department or "").strip() if employee else ""
    if not department:
        raise HTTPException(403, "权限负责人未关联有效员工部门")
    return department


def _managed_users(db: Session, director: User) -> list[tuple[User, Employee]]:
    """Return active employee accounts below this director in the explicit manager tree."""
    department = _director_department(db, director)
    users = db.scalars(select(User).where(User.is_active == True)).all()  # noqa: E712
    employees = db.scalars(select(Employee).where(Employee.status == "active")).all()
    employee_by_user = {employee.user_id: employee for employee in employees if employee.user_id is not None}
    users_by_id = {account.id: account for account in users}
    children: dict[int, list[int]] = {}
    for account in users:
        if account.manager_user_id is not None:
            children.setdefault(account.manager_user_id, []).append(account.id)

    visible_ids: set[int] = set()
    queue = list(children.get(director.id, []))
    while queue:
        user_id = queue.pop(0)
        if user_id in visible_ids:
            continue
        account = users_by_id.get(user_id)
        employee = employee_by_user.get(user_id)
        if (account is None or employee is None
                or (employee.department or "").strip() != department):
            continue
        visible_ids.add(user_id)
        queue.extend(children.get(user_id, []))

    result = []
    for user_id in visible_ids:
        account = users_by_id[user_id]
        employee = employee_by_user[user_id]
        if account.account_category in EMPLOYEE_CATEGORIES and account.role not in {"client", "sup"}:
            result.append((account, employee))
    return sorted(result, key=lambda pair: (pair[1].name.casefold(), pair[0].id))


def _active_grants(user: User) -> list[dict]:
    try:
        rows = json.loads(user.permission_grants or "[]")
    except (TypeError, json.JSONDecodeError):
        return []
    today = business_date().isoformat()
    return [row for row in rows if isinstance(row, dict) and not row.get("revoked_at")
            and isinstance(row.get("expires_at"), str) and row["expires_at"] >= today]


@router.get("")
def list_delegation_options(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _director_department(db, user)
    grantable = sorted(DELEGATABLE_PERMISSIONS.intersection(permissions(user)))
    managed = _managed_users(db, user)
    return {
        "department": _director_department(db, user),
        "permission_keys": grantable,
        "users": [{
            "id": account.id,
            "username": account.username,
            "display_name": account.display_name,
            "role": account.role,
            "employee_id": employee.id,
            "emp_no": employee.emp_no,
            "department": employee.department,
            "permissions": _active_grants(account),
        } for account, employee in managed],
    }


@router.put("/{target_user_id}")
def update_delegated_permissions(
    target_user_id: int,
    body: dict = Body(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _director_department(db, user)
    targets = {account.id: account for account, _ in _managed_users(db, user)}
    target = targets.get(target_user_id)
    if target is None:
        raise HTTPException(404, "员工不在你当前有效的部门管理范围内")

    requested = body.get("permissions")
    expires_at = body.get("expires_at")
    reason = str(body.get("reason") or "").strip()
    if not isinstance(requested, list) or any(not isinstance(value, str) for value in requested):
        raise HTTPException(400, "permissions 必须是权限键列表")
    requested_set = set(requested)
    if len(requested_set) != len(requested):
        raise HTTPException(400, "权限列表不能重复")
    grantable = DELEGATABLE_PERMISSIONS.intersection(permissions(user))
    role_ceiling = ROLE_PERMISSIONS.get(target.role, set())
    if target.permissions:
        try:
            target_legacy_permissions = set(json.loads(target.permissions))
        except (TypeError, json.JSONDecodeError):
            target_legacy_permissions = set()
    else:
        target_legacy_permissions = role_ceiling
    allowed = grantable.intersection(role_ceiling).intersection(target_legacy_permissions)
    if not requested_set.issubset(allowed):
        raise HTTPException(403, "只能授予你有权委派且员工岗位模板允许的权限")
    try:
        expiry = datetime.strptime(str(expires_at), "%Y-%m-%d").date()
    except (TypeError, ValueError):
        raise HTTPException(400, "请设置有效期，格式 YYYY-MM-DD")
    today = business_date()
    if expiry <= today or expiry > today + timedelta(days=180):
        raise HTTPException(400, "授权有效期须在明天至 180 天内")
    if not reason or len(reason) > 300:
        raise HTTPException(400, "请填写不超过 300 字的授权原因")

    target = db.scalar(select(User).where(User.id == target_user_id).with_for_update())
    if target is None or not target.is_active:
        raise HTTPException(404, "员工账号已停用或不存在")
    try:
        grants = json.loads(target.permission_grants or "[]")
        if not isinstance(grants, list):
            grants = []
    except (TypeError, json.JSONDecodeError):
        grants = []
    now = datetime.utcnow().isoformat(timespec="seconds") + "Z"
    for grant in grants:
        if (isinstance(grant, dict) and grant.get("granted_by_user_id") == user.id
                and grant.get("permission") in DELEGATABLE_PERMISSIONS and not grant.get("revoked_at")):
            grant["revoked_at"] = now
            grant["revoked_by_user_id"] = user.id
    for permission in sorted(requested_set):
        grants.append({
            "permission": permission,
            "expires_at": expiry.isoformat(),
            "granted_by_user_id": user.id,
            "granted_at": now,
            "reason": reason,
        })
    target.permission_grants = json.dumps(grants, ensure_ascii=False, separators=(",", ":"))
    db.add(AuditLog(
        username=user.username,
        user_display=user.display_name,
        action="update",
        target_table="user_permission_grants",
        target_id=str(target.id),
        detail=json.dumps({
            "department": _director_department(db, user),
            "permissions": sorted(requested_set),
            "expires_at": expiry.isoformat(),
            "reason": reason,
        }, ensure_ascii=False),
    ))
    db.commit()
    return {"user_id": target.id, "permissions": _active_grants(target)}
