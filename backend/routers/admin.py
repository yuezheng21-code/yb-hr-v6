"""
渊博579 HR V7 — Admin Management Router
/api/v1/admin/users           - User CRUD
/api/v1/admin/audit-logs      - Audit log viewer (uses legacy audit_logs table)
/api/v1/admin/system-config   - Business constants configuration
/api/v1/admin/overview        - Admin dashboard (users, activity, data, health checks)
"""
from __future__ import annotations
import bcrypt
import json
import os
from datetime import datetime, timedelta
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Body
from sqlalchemy.orm import Session
from sqlalchemy import or_, select, text, func
from backend.database import get_db
from backend.models.employee import Employee
from backend.models.user import User
from backend.schemas.user import UserCreate, UserUpdate
from backend.middleware.auth import get_current_user
import backend.config as cfg
import backend.database as database
from backend.models.audit_log import AuditLog
from backend.services import settings_store

router = APIRouter(prefix="/api/v1/admin", tags=["admin"])

ROLES_ALLOWED = {"admin", "hr", "fin", "wh", "sup", "mgr", "worker", "client", "chair", "ceo", "operations_director", "regional_manager", "warehouse_manager", "team_leader", "office_admin"}
DEPARTMENT_DELEGATOR_ROLES = {"hr", "fin", "operations_director"}


def _audit_account(db: Session, actor: User, action: str, target: User, detail: str = "") -> None:
    """Security-relevant account changes are always audit-logged (never the password itself)."""
    db.add(AuditLog(username=actor.username, user_display=actor.display_name, action=action,
                    target_table="users", target_id=str(target.id),
                    detail=f"{target.username}: {detail}"[:1000]))


def _admin_only(user: User):
    if user.role != "admin":
        raise HTTPException(403, "Admin only")


def _employee_link_id(db: Session, user_id: int) -> Optional[int]:
    return db.scalar(select(Employee.id).where(Employee.user_id == user_id))


def _set_employee_link(db: Session, target: User, employee_id: Optional[int]) -> None:
    """Make an employee-account association one-to-one without name matching."""
    db.execute(select(User.id).where(User.id == target.id).with_for_update())
    employee_filter = Employee.user_id == target.id
    if employee_id is not None:
        employee_filter = or_(employee_filter, Employee.id == employee_id)
    linked_employees = db.scalars(
        select(Employee)
        .where(employee_filter)
        .order_by(Employee.id)
        .with_for_update()
    ).all()
    current_links = [employee for employee in linked_employees if employee.user_id == target.id]
    if employee_id is None:
        for employee in current_links:
            employee.user_id = None
        return

    employee = next((employee for employee in linked_employees if employee.id == employee_id), None)
    if employee is None:
        raise HTTPException(404, "员工不存在")
    if employee.status != "active":
        raise HTTPException(400, "只能关联在职员工")
    if employee.user_id is not None and employee.user_id != target.id:
        raise HTTPException(409, "该员工已关联其他账号")

    for current in current_links:
        if current.id != employee.id:
            current.user_id = None
    employee.user_id = target.id
    if target.account_category in {"non_employee", "unassigned", "terminated"}:
        target.account_category = "employee"


def _validate_user_org_settings(db: Session, target: User) -> None:
    """Keep manager links inside the department tree and reject cycles; bindings follow the account's tier
    (services/org.py: office → no region / warehouse, region → a listed region and no warehouse)."""
    from backend.services.org import check_account
    check_account(target.role, target.bound_warehouse, target.bound_zone)
    target_employee = db.scalar(select(Employee).where(
        Employee.user_id == target.id, Employee.status == "active"
    ))
    from backend.services import departments as dept
    if target.can_delegate_permissions:
        if target.role not in DEPARTMENT_DELEGATOR_ROLES:
            raise HTTPException(400, "仅人事、财务和运营总监账号可被指定为部门权限负责人")
        if ((target_employee is None or not (target_employee.department or "").strip())
                and not (target.id and dept.headed(db, target.id))):
            raise HTTPException(400, "权限负责人必须关联在职员工并维护所属部门，或是某个部门的负责人")

    manager_id = target.manager_user_id
    if manager_id is None:
        return
    if manager_id == target.id:
        raise HTTPException(400, "员工不能将自己设为直属负责人")
    manager = db.get(User, manager_id)
    if manager is None or not manager.is_active or manager.role in {"client", "sup", "worker"}:
        raise HTTPException(400, "直属负责人必须是启用的内部管理账号")
    manager_employee = db.scalar(select(Employee).where(
        Employee.user_id == manager.id, Employee.status == "active"
    ))
    # 部门树 (services/departments.may_lead): the same department, a department above it, or the head / co-head of
    # the department or one above it (财务总监 leads 财务 and 行政).
    if (target_employee is None or not (target_employee.department or "").strip()
            or not dept.may_lead(db, manager.id, manager_employee.department if manager_employee else None,
                                 target_employee.department)):
        raise HTTPException(400, "直属负责人须在员工的部门或上级部门，或是这些部门的负责人；员工须关联在职档案并有部门")
    seen = {target.id}
    ancestor_id = manager.manager_user_id
    while ancestor_id is not None:
        if ancestor_id in seen:
            raise HTTPException(400, "直属负责人关系不能形成循环")
        seen.add(ancestor_id)
        ancestor = db.get(User, ancestor_id)
        if ancestor is None:
            break
        ancestor_id = ancestor.manager_user_id


# ─── User Management ─────────────────────────────────────────────────────────

@router.get("/users/employee-options")
def list_employee_account_options(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role not in {"admin", "hr"}:
        raise HTTPException(403, "仅管理员或人事可访问")
    rows = db.scalars(
        select(Employee)
        .where(Employee.status == "active", Employee.user_id.is_(None))
        .order_by(Employee.emp_no)
        .limit(5000)
    ).all()
    return [
        {"id": employee.id, "emp_no": employee.emp_no, "name": employee.name,
         "primary_warehouse": employee.primary_warehouse, "email": employee.email}
        for employee in rows
    ]


def _record_dict(employee: Employee) -> dict:
    return {"id": employee.id, "emp_no": employee.emp_no, "name": employee.name, "email": employee.email,
            "primary_warehouse": employee.primary_warehouse, "status": employee.status}


@router.get("/users/record-sync")
def list_record_differences(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """花名册 → 账号 (services/account_sync): linked accounts that differ from their personnel record, with what 「按花名册同步」
    does for each field."""
    _admin_only(user)
    from backend.services.account_sync import differing
    return [{"user_id": account.id, "username": account.username, "display_name": account.display_name,
             "record": _record_dict(employee), "differences": rows}
            for employee, account, rows in differing(db)]


def _reconcile_and_commit(db: Session, user: User, pairs: list) -> list[dict]:
    from backend.services.account_sync import reconcile
    done = []
    for employee, account in pairs:
        before = (account.bound_warehouse, account.is_active)
        changed = reconcile(db, employee, user)
        if changed:
            done.append({"user_id": account.id, "changed": changed, "wms": (account.bound_warehouse, account.is_active) != before})
    db.commit()
    from backend.services.wms_sso import revoke_lost
    for row in done:
        if row.pop("wms"):
            revoke_lost(db, db.get(User, row["user_id"]))   # a lost warehouse ends the WMS sessions there too
    return done


@router.post("/users/follow-record")
def follow_record_all(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """按花名册同步 every linked account that differs from its record."""
    _admin_only(user)
    from backend.services.account_sync import differing
    done = _reconcile_and_commit(db, user, [(employee, account) for employee, account, _ in differing(db)])
    return {"synced": len(done), "accounts": done}


@router.post("/users/{user_id}/follow-record")
def follow_record_one(user_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _admin_only(user)
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(404, "User not found")
    from backend.services.account_sync import record_of
    employee = record_of(db, target)
    if employee is None:
        raise HTTPException(409, "这个账号没有关联员工档案")
    done = _reconcile_and_commit(db, user, [(employee, target)])
    db.refresh(target)
    return {**_user_dict(target, employee.id), "changed": done[0]["changed"] if done else []}


@router.get("/users")
def list_users(
    role: Optional[str] = Query(None),
    active_only: bool = Query(True),
    q: Optional[str] = Query(None),
    skip: int = 0, limit: int = 200,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _admin_only(user)
    stmt = select(User).order_by(User.created_at.desc())
    if active_only:
        stmt = stmt.where(User.is_active == True)  # noqa: E712
    if role:
        stmt = stmt.where(User.role == role)
    if q:
        stmt = stmt.where(User.username.ilike(f"%{q}%") | User.display_name.ilike(f"%{q}%"))
    rows = db.scalars(stmt.offset(skip).limit(limit)).all()
    records = {e.user_id: e for e in db.scalars(select(Employee).where(Employee.user_id.in_([u.id for u in rows]))).all()} if rows else {}
    from backend.services.account_sync import differences
    out = []
    for u in rows:
        employee = records.get(u.id)
        row = _user_dict(u, employee.id if employee else None)
        if employee is not None:   # 花名册 → 账号: the record's values and where the account still differs
            row["record"] = _record_dict(employee)
            row["record_diff"] = differences(db, employee, u)
        out.append(row)
    return out


@router.post("/users", status_code=201)
def create_user(
    body: UserCreate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    is_admin = user.role == "admin"
    employee = None
    if not is_admin:
        if user.role != "hr":
            raise HTTPException(403, "仅管理员或人事可创建账号")
        if body.role != "worker" or body.account_category not in {"employee", "temporary_worker", "probationary_worker"}:
            raise HTTPException(403, "人事只能创建员工、临时工或试用工账号")
        if not body.employee_id:
            raise HTTPException(400, "员工账号必须关联在职员工档案")
        employee = db.get(Employee, body.employee_id)
        if employee is None or employee.status != "active":
            raise HTTPException(400, "只能为在职员工档案创建登录账号")
        if employee.user_id is not None:
            raise HTTPException(409, "该员工已经关联登录账号")
    elif body.role not in ROLES_ALLOWED:
        raise HTTPException(400, f"Invalid role: {body.role}")
    linked_record = db.get(Employee, body.employee_id) if body.employee_id else None
    if linked_record is not None:
        # 花名册 → 账号: a linked account shows the record's name and e-mail (an e-mail typed here fills an empty record)
        body.display_name = linked_record.name or body.display_name
        if (linked_record.email or "").strip():
            body.email = linked_record.email.strip().lower()
    from backend.services.login_id import clean_username, username_taken
    body.username = clean_username(body.username)   # letters and digits only (workers type it on a phone)
    if username_taken(db, body.username):
        raise HTTPException(409, f"用户名「{body.username}」已被使用")
    password_length = len(body.password.encode("utf-8"))
    if len(body.password) < (12 if not is_admin else 8):
        raise HTTPException(400, "人事创建的初始密码至少 12 位" if not is_admin else "密码至少 8 位")
    if password_length > 72:
        raise HTTPException(400, "密码不能超过 72 个 UTF-8 字节")
    if body.email and db.scalar(select(User.id).where(func.lower(User.email) == body.email)):
        raise HTTPException(409, "该邮箱已关联其他账号")
    from backend.services.login_id import check_account_email
    if body.email:   # the e-mail logs in: not another person's employee record either
        linked = db.get(Employee, body.employee_id) if body.employee_id else None
        if linked is None or (linked.email or "").strip().lower() != body.email:
            check_account_email(db, body.email)
    hashed = bcrypt.hashpw(body.password.encode(), bcrypt.gensalt()).decode()
    new_user = User(
        username=body.username,
        password_hash=hashed,
        display_name=body.display_name,
        email=body.email,
        role=body.role,
        account_category=body.account_category,
        lang=body.lang,
        avatar_color=body.avatar_color,
        bound_supplier_id=body.bound_supplier_id if is_admin else None,
        bound_warehouse=body.bound_warehouse if is_admin else (employee.primary_warehouse if employee else None),
        bound_biz_line=body.bound_biz_line if is_admin else None,
        bound_zone=body.bound_zone if is_admin else None,
        client_warehouses=body.client_warehouses if is_admin else None,
        permissions=json.dumps(body.permissions) if is_admin and body.permissions is not None else None,
        manager_user_id=body.manager_user_id if is_admin else None,
        can_delegate_permissions=body.can_delegate_permissions if is_admin else False,
        is_active=body.is_active if is_admin else True,
    )
    db.add(new_user)
    db.flush()
    _set_employee_link(db, new_user, body.employee_id)
    if linked_record is not None:
        from backend.services.account_sync import reconcile
        reconcile(db, linked_record, user, why="用户管理新建账号")
    _validate_user_org_settings(db, new_user)
    from backend.services.departments import claim_unique_head
    claim_unique_head(db, new_user, user)    # 董事长 / CEO / 运营总监 fill their empty slot in the org chart
    _audit_account(db, user, "user_created", new_user, f"role={new_user.role}")
    db.commit()
    db.refresh(new_user)
    return _user_dict(new_user, _employee_link_id(db, new_user.id))


@router.put("/users/{user_id}")
def update_user(
    user_id: int,
    body: UserUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _admin_only(user)
    target = db.get(User, user_id)
    if not target:
        raise HTTPException(404, "User not found")
    if body.role is not None and body.role not in ROLES_ALLOWED:
        raise HTTPException(400, f"Invalid role: {body.role}")
    if user_id == user.id and (body.is_active is False or (body.role is not None and body.role != "admin")):
        raise HTTPException(400, "不能停用自己或修改自己的管理员角色")
    update_data = body.model_dump(exclude_unset=True)
    employee_id_marker = object()
    employee_id = update_data.pop("employee_id", employee_id_marker)
    from backend.services.account_sync import record_of
    record = (db.get(Employee, employee_id) if employee_id is not None else None) \
        if employee_id is not employee_id_marker else record_of(db, target)
    if record is not None:
        # 花名册 → 账号: name, e-mail and warehouse of a linked account follow the record (read-only in the drawer)
        for field in ("display_name", "email", "bound_warehouse"):
            update_data.pop(field, None)
    if update_data.get("email"):
        duplicate_email = db.scalar(select(User.id).where(
            func.lower(User.email) == update_data["email"], User.id != user_id
        ))
        if duplicate_email:
            raise HTTPException(409, "该邮箱已关联其他账号")
    raw_password = update_data.pop("password", None)
    new_email = update_data.get("email")
    # the drawer always sends employee_id (null or the current link): only a different link counts as a change
    link_changed = employee_id is not employee_id_marker and employee_id != _employee_link_id(db, user_id)
    if new_email and (new_email != (target.email or "").strip().lower() or link_changed):
        # the e-mail logs in: not on another person's employee record. Checked only when it changes (or the link does),
        # against the record this request links (its own record may carry the same e-mail)
        from backend.services.login_id import check_account_email
        linking = db.get(Employee, employee_id) if link_changed and employee_id is not None else None
        if linking is None or (linking.email or "").strip().lower() != new_email:
            check_account_email(db, new_email, user_id)
    if raw_password and (len(raw_password) < 8 or len(raw_password.encode()) > 72):
        raise HTTPException(400, "密码须为 8–72 字节")
    if "permissions" in update_data:
        update_data["permissions"] = json.dumps(update_data["permissions"]) if update_data["permissions"] is not None else None
    for k, v in update_data.items():
        setattr(target, k, v)
    if raw_password:
        target.password_hash = bcrypt.hashpw(raw_password.encode(), bcrypt.gensalt()).decode()
    if employee_id is not employee_id_marker:
        _set_employee_link(db, target, employee_id)
    synced = []
    if record is not None:
        from backend.services.account_sync import follow_record, reconcile
        bound_before = target.bound_warehouse
        synced = (reconcile(db, record, user, why="用户管理关联员工档案") if link_changed
                  else follow_record(db, record, user, changed=["role"] if "role" in update_data else [], why="用户管理改角色"))
        if target.bound_warehouse != bound_before:
            update_data["bound_warehouse"] = target.bound_warehouse   # validated and WMS-checked below like a typed change
    if ("manager_user_id" in update_data or "can_delegate_permissions" in update_data or employee_id is not employee_id_marker
            or {"role", "bound_warehouse", "bound_zone"} & set(update_data)):
        _validate_user_org_settings(db, target)
    if "role" in update_data:
        from backend.services.departments import claim_unique_head
        claim_unique_head(db, target, user)  # 董事长 / CEO / 运营总监 fill their empty slot in the org chart
    changed_fields = sorted(update_data) + (["password"] if raw_password else []) + \
        (["employee_id"] if employee_id is not employee_id_marker else []) + [f"花名册→{f}" for f in synced]
    _audit_account(db, user, "user_updated", target, "fields=" + ",".join(changed_fields)
                   + (f"; role={target.role}" if "role" in update_data else ""))
    db.commit()
    db.refresh(target)
    if {"is_active", "role", "bound_warehouse", "bound_zone"} & set(update_data):
        from backend.services.wms_sso import revoke_lost
        revoke_lost(db, target)  # lost WMS access ends there too
    return _user_dict(target, _employee_link_id(db, target.id))


@router.delete("/users/{user_id}", status_code=204)
def deactivate_user(
    user_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _admin_only(user)
    if user_id == user.id:
        raise HTTPException(400, "Cannot deactivate yourself")
    target = db.get(User, user_id)
    if not target:
        raise HTTPException(404, "User not found")
    target.is_active = False
    _audit_account(db, user, "user_deactivated", target)
    db.commit()
    from backend.services.wms_sso import revoke_everywhere
    revoke_everywhere(db, target.id)  # client-warehouse WMS accounts end with the HR account


@router.post("/users/{user_id}/reset-password")
def reset_password(
    user_id: int,
    body: dict = Body(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _admin_only(user)
    target = db.get(User, user_id)
    if not target:
        raise HTTPException(404, "User not found")
    new_pwd = body.get("new_password", "")
    if not isinstance(new_pwd, str) or len(new_pwd) < 8 or len(new_pwd.encode()) > 72:
        raise HTTPException(400, "Password must be 8–72 bytes")
    target.password_hash = bcrypt.hashpw(new_pwd.encode(), bcrypt.gensalt()).decode()
    _audit_account(db, user, "password_reset_by_admin", target)
    db.commit()
    return {"message": "密码已重置"}


# ─── Audit Logs ───────────────────────────────────────────────────────────────

@router.get("/audit-logs")
def get_audit_logs(
    action: Optional[str] = Query(None),
    username: Optional[str] = Query(None),
    table: Optional[str] = Query(None),
    skip: int = Query(0, ge=0), limit: int = Query(500, ge=1, le=5000),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _admin_only(user)
    # Use raw SQL to support both SQLite and PostgreSQL backends
    where_clauses = []
    params: dict = {}
    if action:
        where_clauses.append("action = :action")
        params["action"] = action
    if username:
        where_clauses.append("username LIKE :username")
        params["username"] = f"%{username}%"
    if table:
        where_clauses.append("target_table = :table")
        params["table"] = table
    where_sql = "WHERE " + " AND ".join(where_clauses) if where_clauses else ""
    params["limit"] = limit
    params["skip"] = skip
    try:
        result = db.execute(
            text(f"SELECT * FROM audit_logs {where_sql} ORDER BY created_at DESC LIMIT :limit OFFSET :skip"),
            params,
        ).mappings().all()
        return [dict(r) for r in result]
    except Exception:
        return []


# ─── System Config ────────────────────────────────────────────────────────────

@router.get("/system-config")
def get_system_config(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _admin_only(user)
    values = settings_store.load(db)
    m = settings_store.meta()
    return {**values, "_updated_at": m["updated_at"], "_updated_by": m["updated_by"]}


@router.put("/system-config")
def update_system_config(
    body: dict = Body(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _admin_only(user)
    try:
        changed = settings_store.save(db, body, user.display_name or user.username)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if changed:
        db.add(AuditLog(
            username=user.username, user_display=user.display_name, action="update",
            target_table="system_settings", target_id=",".join(changed.keys())[:50],
            detail="; ".join(f"{k}: {old} → {new}" for k, (old, new) in changed.items()),
        ))
    db.commit()
    settings_store.load(db)
    return {"updated": {k: new for k, (_, new) in changed.items()}, "config": settings_store.get_all()}


# ─── Menu layout (groups and order of the sidebar / app center) ───────────────

# v2 (2026-11-16): the menu was regrouped into 13 smaller groups; a layout saved for the old 7 groups is not applied
NAV_LAYOUT_KEY = "nav_layout_v2"


@router.get("/nav-layout")
def get_nav_layout(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Shared menu layout set by the admin; null = built-in default. Visibility stays per role."""
    from backend.models.system_setting import SystemSetting
    row = db.get(SystemSetting, NAV_LAYOUT_KEY)
    try:
        layout = json.loads(row.value) if row else None
    except (TypeError, ValueError):
        layout = None
    return {"layout": layout, "updated_by": row.updated_by if row else None,
            "updated_at": row.updated_at.isoformat() if row and row.updated_at else None}


def _clean_nav_layout(layout) -> list[dict]:
    if not isinstance(layout, list) or not 1 <= len(layout) <= 20:
        raise HTTPException(400, "菜单布局须为 1–20 个分组")
    seen, groups = set(), []
    for group in layout:
        name = str((group or {}).get("group") or "").strip() if isinstance(group, dict) else ""
        items = group.get("items") if isinstance(group, dict) else None
        if not 1 <= len(name) <= 20 or not isinstance(items, list):
            raise HTTPException(400, "每个分组需要 1–20 字的名称和功能列表")
        keys = []
        for key in items:
            if not isinstance(key, str) or not key or len(key) > 60 or key in seen:
                raise HTTPException(400, "功能键无效或重复")
            seen.add(key)
            keys.append(key)
        groups.append({"group": name, "items": keys})
    return groups


@router.put("/nav-layout")
def save_nav_layout(body: dict = Body(...), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Admin arranges the menu for everyone; {"layout": null} restores the default."""
    from backend.models.system_setting import SystemSetting
    _admin_only(user)
    layout = body.get("layout")
    row = db.get(SystemSetting, NAV_LAYOUT_KEY)
    if layout is None:
        if row:
            db.delete(row)
    else:
        value = json.dumps(_clean_nav_layout(layout), ensure_ascii=False)
        if row is None:
            db.add(SystemSetting(key=NAV_LAYOUT_KEY, value=value, updated_by=user.display_name or user.username))
        else:
            row.value, row.updated_by = value, user.display_name or user.username
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="update",
                    target_table="system_settings", target_id=NAV_LAYOUT_KEY,
                    detail="菜单布局已恢复默认" if layout is None else "菜单布局已更新"))
    db.commit()
    return get_nav_layout(user, db)


# ─── Admin Dashboard ──────────────────────────────────────────────────────────

def _count(db: Session, stmt) -> int:
    try:
        return int(db.scalar(stmt) or 0)
    except Exception:
        db.rollback()
        return 0


@router.get("/overview")
def admin_overview(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """后台看板：账号概况、活跃度、数据概况、待办、系统健康检查。"""
    _admin_only(user)
    from backend.models.employee import Employee
    from backend.models.supplier import Supplier
    from backend.models.warehouse import Warehouse
    from backend.models.timesheet import Timesheet
    from backend.models.operation import OperationLog, IngestSource

    now = datetime.utcnow()
    week_ago = now - timedelta(days=7)
    users = db.scalars(select(User)).all()
    active = [u for u in users if u.is_active]

    by_role: dict = {}
    for u in active:
        by_role[u.role] = by_role.get(u.role, 0) + 1

    recent_logins = sorted((u for u in users if u.last_login), key=lambda u: u.last_login, reverse=True)[:8]

    # Audit activity: last 7 days per day + latest entries
    activity = {(now.date() - timedelta(days=i)).isoformat(): 0 for i in range(6, -1, -1)}
    recent_actions: list = []
    try:
        rows = db.execute(text(
            "SELECT username, user_display, action, target_table, target_id, detail, created_at "
            "FROM audit_logs ORDER BY created_at DESC LIMIT 300"
        )).mappings().all()
        for r in rows:
            ts = r["created_at"]
            d = (ts if isinstance(ts, datetime) else datetime.fromisoformat(str(ts)[:19])).date().isoformat() if ts else None
            if d in activity:
                activity[d] += 1
        recent_actions = [{**dict(r), "created_at": str(r["created_at"])[:19]} for r in rows[:8]]
    except Exception:
        db.rollback()

    # Configuration issues
    employee_names = {n for (n,) in db.execute(select(Employee.name).where(Employee.status == "active")).all()}
    sup_unbound = [u.username for u in active if u.role == "sup" and not u.bound_supplier_id]
    wh_unbound = [u.username for u in active if u.role == "wh" and not u.bound_warehouse]
    worker_unlinked = [u.username for u in active if u.role == "worker" and u.display_name not in employee_names]
    never_logged = [u.username for u in active if not u.last_login]

    admin_default_pw = False
    admin = next((u for u in users if u.username == "admin"), None)
    if admin and admin.is_active:
        try:
            admin_default_pw = bcrypt.checkpw(b"admin123", admin.password_hash.encode())
        except ValueError:
            pass

    checks = [
        {"key": "database", "ok": not database._is_sqlite,
         "label": "生产数据库", "detail": "PostgreSQL" if not database._is_sqlite else "当前为 SQLite，仅适合本地开发"},
        {"key": "jwt", "ok": bool(os.environ.get("JWT_SECRET")),
         "label": "JWT 密钥", "detail": "已配置" if os.environ.get("JWT_SECRET") else "未设置 JWT_SECRET，重启后所有登录失效"},
        {"key": "cors", "ok": cfg.CORS_ORIGINS != ["*"],
         "label": "跨域限制", "detail": ", ".join(cfg.CORS_ORIGINS) if cfg.CORS_ORIGINS != ["*"] else "CORS_ORIGINS 为 *（允许任意来源）"},
        {"key": "admin_pw", "ok": not admin_default_pw,
         "label": "管理员密码", "detail": "admin 仍在使用默认密码 admin123" if admin_default_pw else "已修改默认密码"},
        {"key": "sup_bind", "ok": not sup_unbound,
         "label": "供应商账号绑定", "detail": f"未绑定供应商：{', '.join(sup_unbound)}" if sup_unbound else "全部已绑定"},
        {"key": "wh_bind", "ok": not wh_unbound,
         "label": "仓管账号绑定", "detail": f"未绑定仓库：{', '.join(wh_unbound)}" if wh_unbound else "全部已绑定"},
        {"key": "worker_link", "ok": not worker_unlinked,
         "label": "工人账号关联员工", "detail": f"显示名称未匹配到在职员工：{', '.join(worker_unlinked)}" if worker_unlinked else "全部已关联"},
    ]

    data = {
        "employees": _count(db, select(func.count(Employee.id)).where(Employee.status == "active")),
        "suppliers": _count(db, select(func.count(Supplier.id)).where(Supplier.status == "active")),
        "warehouses": _count(db, select(func.count(Warehouse.id)).where(Warehouse.status == "active")),
        "timesheets_pending": _count(db, select(func.count(Timesheet.id)).where(
            Timesheet.approval_status.in_(["wh_pending", "fin_pending"]))),
        "ops_pending": _count(db, select(func.count(OperationLog.id)).where(OperationLog.status == "pending")),
        "ops_unmatched": _count(db, select(func.count(OperationLog.id)).where(OperationLog.status == "unmatched")),
        "ingest_sources": _count(db, select(func.count(IngestSource.id)).where(IngestSource.enabled == True)),  # noqa: E712
    }

    return {
        "users": {
            "total": len(users),
            "active": len(active),
            "inactive": len(users) - len(active),
            "active_7d": sum(1 for u in active if u.last_login and u.last_login >= week_ago),
            "never_logged_in": len(never_logged),
            "by_role": by_role,
        },
        "recent_logins": [{"id": u.id, "username": u.username, "display_name": u.display_name, "role": u.role,
                           "avatar_color": u.avatar_color, "last_login": u.last_login.isoformat()}
                          for u in recent_logins],
        "activity": [{"date": d, "count": c} for d, c in activity.items()],
        "recent_actions": recent_actions,
        "data": data,
        "checks": checks,
        "system": {"version": "7.0.0", "database": "SQLite" if database._is_sqlite else "PostgreSQL",
                   "company": settings_store.get("company_name"), "server_time": now.isoformat()},
    }


# ─── Helper ───────────────────────────────────────────────────────────────────

def _user_dict(u: User, employee_id: Optional[int] = None) -> dict:
    return {
        "id": u.id,
        "username": u.username,
        "display_name": u.display_name,
        "email": u.email,
        "role": u.role,
        "account_category": u.account_category,
        "manager_user_id": u.manager_user_id,
        "can_delegate_permissions": u.can_delegate_permissions,
        "lang": u.lang,
        "avatar_color": u.avatar_color,
        "bound_supplier_id": u.bound_supplier_id,
        "bound_warehouse": u.bound_warehouse,
        "bound_biz_line": u.bound_biz_line,
        "bound_zone": u.bound_zone,
        "client_warehouses": u.client_warehouses,
        "permissions": json.loads(u.permissions) if u.permissions else None,
        "is_active": u.is_active,
        "employee_id": employee_id,
        "created_at": u.created_at.isoformat() if u.created_at else None,
        "last_login": u.last_login.isoformat() if u.last_login else None,
    }

# ─── Editable Role Permission Matrix ─────────────────────────────────────────

@router.get("/permission-matrix")
def read_permission_matrix(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _admin_only(user)
    from backend.services.access import get_permission_matrix
    return get_permission_matrix(db)


@router.put("/permission-matrix")
def write_permission_matrix(
    body: dict = Body(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _admin_only(user)
    from backend.services.access import get_permission_matrix, normalize_permission_matrix, set_permission_matrix
    try:
        clean = normalize_permission_matrix(body.get("matrix"))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    previous = get_permission_matrix(db)["matrix"]
    from backend.models.system_setting import SystemSetting
    key = "role_permission_matrix"
    row = db.get(SystemSetting, key)
    encoded = json.dumps(clean, ensure_ascii=False, sort_keys=True)
    now = datetime.utcnow()
    if row is None:
        db.add(SystemSetting(key=key, value=encoded, updated_by=user.username, updated_at=now))
    else:
        row.value = encoded
        row.updated_by = user.username
        row.updated_at = now
    changed = {
        role: {"before": previous.get(role, []), "after": clean[role]}
        for role in clean if previous.get(role, []) != clean[role]
    }
    if changed:
        db.add(AuditLog(
            username=user.username, user_display=user.display_name, action="update",
            target_table="role_permission_matrix", target_id="roles",
            detail=json.dumps(changed, ensure_ascii=False)[:4000],
        ))
    db.commit()
    set_permission_matrix(clean)
    return {"matrix": get_permission_matrix(db)["matrix"], "changed_roles": sorted(changed)}
