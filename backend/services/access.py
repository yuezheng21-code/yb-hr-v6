"""Permission and employee row-scope checks shared by personnel endpoints."""
from __future__ import annotations
from typing import Optional

import json
from datetime import date, datetime
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import aliased

from backend.models.employee import Employee
from backend.models.warehouse import Warehouse

ROLE_PERMISSIONS = {
    "admin": {"*"},
    "hr": {"employees.read", "employees.write", "employees.export", "personnel.read", "personnel.request", "personnel.approve", "changes.read", "changes.export",
           "hr.management.read", "hr.roster.read", "hr.setup.write", "hr.onboarding.read", "hr.onboarding.write", "hr.training.read", "hr.training.write",
           "hr.compensation.read", "hr.vacation.read", "hr.vacation.write", "hr.time.read", "hr.time.write", "hr.time.approve",
           "hr.feed.operations.read", "hr.feed.finance.read", "hr.aueg.read", "hr.aueg.write", "hr.minimum_wage.read", "hr.minimum_wage.write",
           "hr.overtime.read", "hr.overtime.configure", "hr.overtime.calculate", "hr.overtime.approve",
           "management.report.read", "management.report.write", "relationship.scorecard.read", "relationship.scorecard.write",
           "relationship.restriction.read", "relationship.restriction.write", "relationship.restriction.review",
           "relationship.documents.read", "relationship.documents.write", "relationship.documents.verify", "relationship.documents.archive"},
    "mgr": {"employees.read", "personnel.request", "personnel.approve", "changes.read", "changes.export", "hr.roster.read",
            "hr.onboarding.read", "hr.onboarding.write", "hr.training.read", "hr.training.write", "hr.time.read", "hr.time.write",
            "hr.feed.operations.read", "hr.overtime.read", "management.report.read", "management.report.write",
            "relationship.scorecard.read", "relationship.scorecard.write", "relationship.restriction.read", "relationship.restriction.write",
            "relationship.documents.read"},
    "wh": {"employees.read", "changes.read", "hr.roster.read", "hr.onboarding.read", "hr.onboarding.write", "hr.training.read",
           "hr.training.write", "hr.time.read", "hr.feed.operations.read", "hr.overtime.read", "management.report.read",
           "relationship.scorecard.read", "relationship.scorecard.write", "relationship.restriction.read"},
    "sup": {"employees.read", "employees.export", "changes.read", "changes.export", "hr.roster.read", "hr.onboarding.read",
            "hr.training.read", "hr.time.read", "hr.feed.operations.read", "management.report.read", "management.report.write",
            "relationship.documents.read", "relationship.documents.write"},
    "fin": {"employees.read", "hr.roster.read", "hr.compensation.read", "hr.vacation.read", "hr.time.read", "hr.feed.finance.read",
            "hr.minimum_wage.read", "management.report.read", "management.report.write", "relationship.scorecard.read",
            "relationship.restriction.read", "relationship.documents.read", "relationship.documents.verify"},
    "ceo": {"dashboard.read", "dashboard.finance.read", "management.report.read", "management.report.write",
            "executive.briefing.read", "executive.briefing.write", "relationship.scorecard.read",
            "relationship.restriction.read", "relationship.documents.read"},
    "chair": {"dashboard.read", "dashboard.finance.read", "management.report.read", "management.report.write",
              "executive.briefing.read", "executive.briefing.write", "relationship.scorecard.read",
              "relationship.restriction.read", "relationship.documents.read"},
    "operations_director": {"dashboard.read", "employees.read", "hr.roster.read", "hr.time.read",
            "management.report.read", "management.report.write", "executive.briefing.read", "relationship.scorecard.read",
            "relationship.scorecard.write", "relationship.restriction.read", "relationship.restriction.write",
            "relationship.documents.read"},
    "regional_manager": {"dashboard.read", "employees.read", "hr.roster.read", "hr.time.read",
            "management.report.read", "management.report.write", "relationship.scorecard.read", "relationship.scorecard.write",
            "relationship.restriction.read", "relationship.restriction.write", "relationship.documents.read"},
    "warehouse_manager": {"dashboard.read", "employees.read", "hr.roster.read", "hr.time.read",
            "management.report.read", "management.report.write", "hr.overtime.read", "relationship.scorecard.read",
            "relationship.scorecard.write", "relationship.restriction.read", "relationship.restriction.write",
            "relationship.documents.read"},
    "team_leader": {"dashboard.read", "employees.read", "hr.roster.read", "hr.time.read",
            "management.report.read", "management.report.write", "hr.overtime.read", "relationship.scorecard.read",
            "relationship.scorecard.write", "relationship.restriction.read"},
    # 行政 (office tier, services/org.py): 行政工作台, 部门流转, 合规与外部顾问, 邮件与信函, 集团公司资料 — no PII, payroll or accounts
    "office_admin": {"dashboard.read", "management.report.read", "management.report.write", "relationship.scorecard.read",
                     "relationship.restriction.read", "relationship.documents.read"},
    "worker": {"management.report.feedback", "management.report.read"},
    "client": set(),
}

APPROVAL_TYPES = {"leave", "salary", "termination"}
# Deliberately small, low-risk set that department directors may delegate for a limited time.
# PII, payroll, approvals, exports and account administration stay with the administrator.
DELEGATABLE_PERMISSIONS = {
    "management.report.read",
    "management.report.write",
    "management.report.feedback",
    "hr.training.read",
    "hr.training.write",
    "personnel.request",
}

WAREHOUSE_SCOPED_ROLES = {"mgr", "wh", "regional_manager", "warehouse_manager", "team_leader"}

# The editable role matrix is persisted in system_settings. Keep immutable base
# permissions so validation can never introduce an unknown permission key.
_BASE_ROLE_PERMISSIONS = {role: set(values) for role, values in ROLE_PERMISSIONS.items()}
_PERMISSION_MATRIX_LOADED = False
_PERMISSION_MATRIX_KEY = "role_permission_matrix"


def _load_permission_matrix(db=None) -> None:
    global _PERMISSION_MATRIX_LOADED
    if _PERMISSION_MATRIX_LOADED:
        return
    _PERMISSION_MATRIX_LOADED = True
    own_session = db is None
    try:
        if own_session:
            from backend.database import SessionLocal
            db = SessionLocal()
        from backend.models.system_setting import SystemSetting
        row = db.get(SystemSetting, _PERMISSION_MATRIX_KEY)
        if row and row.value:
            _apply_permission_matrix(json.loads(row.value))
    except Exception:
        # If settings cannot be read, keep safe code defaults; never fail open.
        pass
    finally:
        if own_session and db is not None:
            db.close()


def _apply_permission_matrix(matrix: dict[str, list[str]]) -> None:
    for role, base in _BASE_ROLE_PERMISSIONS.items():
        if role == "admin":
            ROLE_PERMISSIONS[role] = {"*"}
        elif role in matrix:
            ROLE_PERMISSIONS[role] = set(matrix[role])
        else:
            ROLE_PERMISSIONS[role] = set(base)


def normalize_permission_matrix(matrix) -> dict[str, list[str]]:
    if not isinstance(matrix, dict):
        raise ValueError("权限矩阵格式错误")
    expected = set(_BASE_ROLE_PERMISSIONS) - {"admin"}
    if set(matrix) != expected:
        raise ValueError("角色列表与系统角色不一致，请刷新后重试")
    known = set().union(*_BASE_ROLE_PERMISSIONS.values()) - {"*"}
    clean = {}
    for role in sorted(expected):
        values = matrix[role]
        if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
            raise ValueError(f"{role} 权限必须是字符串列表")
        unique = set(values)
        if "*" in unique or not unique.issubset(known):
            raise ValueError(f"{role} 包含未知或禁止授予的权限")
        clean[role] = sorted(unique)
    return clean


def get_permission_matrix(db=None) -> dict:
    _load_permission_matrix(db)
    matrix = {role: sorted(values) for role, values in ROLE_PERMISSIONS.items()}
    matrix["admin"] = ["*"]
    keys = sorted(set().union(*_BASE_ROLE_PERMISSIONS.values()) - {"*"})
    return {"matrix": matrix, "permission_keys": keys}


def set_permission_matrix(matrix: dict) -> dict[str, list[str]]:
    clean = normalize_permission_matrix(matrix)
    _apply_permission_matrix(clean)
    global _PERMISSION_MATRIX_LOADED
    _PERMISSION_MATRIX_LOADED = True
    return clean




def business_date() -> date:
    """Use the operational calendar used by German warehouse teams."""
    return datetime.now(ZoneInfo("Europe/Berlin")).date()


def permissions(user) -> set[str]:
    _load_permission_matrix()
    if user.role == "admin":
        return {"*"}
    if user.permissions is None:
        configured_permissions = set(ROLE_PERMISSIONS.get(user.role, set()))
    else:
        try:
            configured = json.loads(user.permissions)
            configured_permissions = {p for p in configured if isinstance(p, str)}
        except (TypeError, json.JSONDecodeError):
            configured_permissions = set()
    try:
        grants = json.loads(getattr(user, "permission_grants", None) or "[]")
    except (TypeError, json.JSONDecodeError):
        grants = []
    today = business_date().isoformat()
    # Time-bound grants add role-template permissions, or one of the low-risk delegatable keys
    # a department director handed out (see routers/permission_delegation.py).
    allowed_by_role = ROLE_PERMISSIONS.get(user.role, set()) | DELEGATABLE_PERMISSIONS
    for grant in grants if isinstance(grants, list) else []:
        if not isinstance(grant, dict) or grant.get("revoked_at"):
            continue
        permission = grant.get("permission")
        expires_at = grant.get("expires_at")
        if (isinstance(permission, str) and permission in allowed_by_role
                and (not expires_at or (isinstance(expires_at, str) and expires_at >= today))):
            configured_permissions.add(permission)
    return configured_permissions


def require_permission(user, permission: str) -> None:
    allowed = permissions(user)
    if "*" not in allowed and permission not in allowed:
        raise HTTPException(403, "Permission denied")


def require_roles(user, allowed_roles: set[str], detail: str = "Forbidden") -> None:
    """Reject a request unless its account role is explicitly allowed."""
    if getattr(user, "role", None) not in allowed_roles:
        raise HTTPException(403, detail)


def _has_warehouse_constraints(user) -> bool:
    return getattr(user, "role", None) in WAREHOUSE_SCOPED_ROLES or any(
        getattr(user, field, None)
        for field in ("bound_warehouse", "bound_biz_line", "bound_zone")
    )


def _active_staff_scope_filters(user):
    from backend.models.domain import StaffScopeAssignment

    today = business_date()
    return (
        StaffScopeAssignment.user_id == getattr(user, "id", -1),
        StaffScopeAssignment.status == "active",
        StaffScopeAssignment.effective_from <= today,
        or_(StaffScopeAssignment.effective_until.is_(None), StaffScopeAssignment.effective_until >= today),
    )


def _bound_warehouse_filters(user):
    filters = []
    bound_warehouse = getattr(user, "bound_warehouse", None)
    bound_biz_line = getattr(user, "bound_biz_line", None)
    bound_zone = getattr(user, "bound_zone", None)
    if bound_warehouse:
        filters.append(Warehouse.code == bound_warehouse.strip().upper())
    if bound_biz_line:
        filters.append(Warehouse.biz_line == bound_biz_line)
    if bound_zone:
        filters.append(Warehouse.zone == bound_zone)
    return filters


def warehouse_scope_query(user):
    """Return the effective warehouse codes, combining appointments and legacy bindings.

    Active organizational appointments define a manager's warehouse scope. Legacy account
    bindings are intersected with those appointments. If there is no active appointment,
    legacy bindings remain the fallback; managers without either fail closed.
    """
    from backend.models.domain import CustomerWarehouseLink, StaffScopeAssignment

    scope_filters = _active_staff_scope_filters(user)
    has_active_appointment = select(StaffScopeAssignment.id).where(*scope_filters).exists()

    region_codes = select(StaffScopeAssignment.region_code).where(
        *scope_filters, StaffScopeAssignment.scope_type == "region"
    )
    # a plain customer appointment: every warehouse linked to that customer
    customer_ids = select(StaffScopeAssignment.customer_id).where(
        *scope_filters, StaffScopeAssignment.scope_type == "customer", StaffScopeAssignment.region_code.is_(None)
    )
    # 甲方 ∩ 片区: a customer appointment with region_code covers that customer's linked warehouses in that zone only —
    # matched per appointment (Amazon ∩ 鲁尔东 and TEMU ∩ 南部 never give Amazon's 南部 sites)
    zoned_site = aliased(Warehouse)
    customer_region_codes = (
        select(CustomerWarehouseLink.warehouse_code)
        .join(StaffScopeAssignment, StaffScopeAssignment.customer_id == CustomerWarehouseLink.customer_id)
        .join(zoned_site, zoned_site.code == CustomerWarehouseLink.warehouse_code)
        .where(*scope_filters, StaffScopeAssignment.scope_type == "customer",
               StaffScopeAssignment.region_code.is_not(None), zoned_site.zone == StaffScopeAssignment.region_code)
    )
    direct_warehouses = select(StaffScopeAssignment.warehouse_code).where(
        *scope_filters, StaffScopeAssignment.scope_type == "warehouse"
    )
    assigned_codes = select(Warehouse.code).where(
        or_(
            Warehouse.zone.in_(region_codes),
            Warehouse.code.in_(direct_warehouses),
            Warehouse.code.in_(
                select(CustomerWarehouseLink.warehouse_code).where(
                    CustomerWarehouseLink.customer_id.in_(customer_ids)
                )
            ),
            and_(Warehouse.zone.is_not(None), Warehouse.code.in_(customer_region_codes)),
        ),
        *_bound_warehouse_filters(user),
    )

    legacy_codes = select(Warehouse.code)
    legacy_filters = _bound_warehouse_filters(user)
    if legacy_filters:
        legacy_codes = legacy_codes.where(*legacy_filters)
    else:
        # No appointment and no legacy warehouse binding must never mean global access
        # for warehouse or management accounts.
        legacy_codes = legacy_codes.where(Warehouse.id == -1)

    return select(Warehouse.code).where(
        or_(
            and_(has_active_appointment, Warehouse.code.in_(assigned_codes)),
            and_(~has_active_appointment, Warehouse.code.in_(legacy_codes)),
        )
    )


def effective_warehouse_codes(db, user) -> set[str] | None:
    """Resolve a caller's effective warehouse scope; None means an unscoped global account."""
    if not _has_warehouse_constraints(user):
        return None
    return {str(code).strip().upper() for code in db.scalars(warehouse_scope_query(user)).all()}


def require_global_roles(user, allowed_roles: set[str]) -> None:
    """Guard endpoints whose results are not filtered by warehouse/supplier/business line."""
    require_roles(user, allowed_roles)
    if user.role != "admin" and (
        user.role in WAREHOUSE_SCOPED_ROLES
        or any(
            getattr(user, field, None)
            for field in ("bound_supplier_id", "bound_warehouse", "bound_biz_line", "bound_zone")
        )
    ):
        raise HTTPException(403, "Scoped account cannot access an unfiltered global endpoint")


def require_warehouse_scope(db, user, warehouse_code: str) -> str:
    """Validate a record warehouse against the caller's effective appointment and bindings."""
    if not warehouse_code:
        raise HTTPException(400, "Warehouse is required")
    code = warehouse_code.strip().upper()
    warehouse = db.scalar(select(Warehouse).where(Warehouse.code == code))
    if warehouse is None:
        raise HTTPException(400, "Unknown warehouse")

    bound_warehouse = getattr(user, "bound_warehouse", None)
    bound_zone = getattr(user, "bound_zone", None)
    bound_biz_line = getattr(user, "bound_biz_line", None)
    if bound_warehouse and code != bound_warehouse.strip().upper():
        raise HTTPException(403, "Warehouse scope violation")
    if bound_zone and warehouse.zone != bound_zone:
        raise HTTPException(403, "Zone scope violation")
    if bound_biz_line and warehouse.biz_line != bound_biz_line:
        raise HTTPException(403, "Business-line scope violation")

    if _has_warehouse_constraints(user) and not db.scalar(
        select(Warehouse.code).where(
            Warehouse.code == code,
            Warehouse.code.in_(warehouse_scope_query(user)),
        )
    ):
        raise HTTPException(403, "Warehouse scope violation")
    return code


# ── site operations (现场) ─────────────────────────────────────────────────────
# A team leader is appointed to a work package, not to a warehouse. Their data scope stays the people
# placed on that package (see scoped_employees), but they run the site where the package is done:
# roll call, jobs, the site tablet, badges, the live board. These helpers give that site scope while
# keeping people and jobs limited to the package.


def team_leader_scope(db, user) -> Optional[dict]:
    """For a team leader appointed to work packages: those packages, their warehouses and the people
    placed on them today. None for every other role, and for a team leader without a package
    appointment (then the account's warehouse binding applies, no extra limit)."""
    if getattr(user, "role", None) != "team_leader":
        return None
    from backend.models.domain import StaffScopeAssignment, WorkAssignment, WorkPackage
    package_ids = select(StaffScopeAssignment.work_package_id).where(
        *_active_staff_scope_filters(user),
        StaffScopeAssignment.staff_role == "team_leader",
        StaffScopeAssignment.scope_type == "work_package",
    )
    packages = db.execute(select(WorkPackage.id, WorkPackage.warehouse_code).where(WorkPackage.id.in_(package_ids))).all()
    if not packages:
        # not appointed to a package (yet): the account's warehouse binding applies, as for every
        # manager without an active appointment
        return None
    bound = (getattr(user, "bound_warehouse", None) or "").strip().upper()
    packages = [(pid, code.strip().upper()) for pid, code in packages if code and (not bound or code.strip().upper() == bound)]
    ids = {pid for pid, _ in packages}
    today = business_date()
    members = set(db.scalars(select(WorkAssignment.employee_id).where(
        WorkAssignment.work_package_id.in_(ids or [-1]),
        WorkAssignment.status.in_(["planned", "active"]),
        WorkAssignment.effective_from <= today,
        or_(WorkAssignment.effective_until.is_(None), WorkAssignment.effective_until >= today),
    )).all())
    return {"packages": ids, "warehouses": {code for _, code in packages}, "employee_ids": members}


def site_warehouse_codes(db, user) -> Optional[set[str]]:
    """Warehouses where this account may run site work; None means every warehouse."""
    base = effective_warehouse_codes(db, user)
    scope = team_leader_scope(db, user)
    if scope is None:
        return base
    return (base or set()) | scope["warehouses"]


def require_site_scope(db, user, warehouse_code: str) -> str:
    """Like require_warehouse_scope, but a team leader may also act at their work packages' sites."""
    scope = team_leader_scope(db, user)
    code = (warehouse_code or "").strip().upper()
    if scope is not None and code in scope["warehouses"]:
        if db.scalar(select(Warehouse.code).where(Warehouse.code == code)) is None:
            raise HTTPException(400, "Unknown warehouse")
        return code
    return require_warehouse_scope(db, user, warehouse_code)


def require_team_member(db, user, employee_ids) -> None:
    """A team leader acts only for the people placed on their work packages."""
    scope = team_leader_scope(db, user)
    if scope is None:
        return
    outside = set(employee_ids) - scope["employee_ids"]
    if outside:
        raise HTTPException(403, "只能操作派驻到你负责工作包的人员")


def approval_types(user) -> set[str]:
    """Return the personnel approval types this account may decide."""
    allowed = permissions(user)
    if "*" in allowed or "personnel.approve" in allowed:
        return set(APPROVAL_TYPES)
    return {approval_type for approval_type in APPROVAL_TYPES if f"personnel.approve.{approval_type}" in allowed}


def require_approval_permission(user, approval_type: str) -> None:
    if approval_type not in APPROVAL_TYPES or approval_type not in approval_types(user):
        raise HTTPException(403, "Permission denied")


def require_any_approval_permission(user) -> set[str]:
    allowed_types = approval_types(user)
    if not allowed_types:
        raise HTTPException(403, "Permission denied")
    return allowed_types


def scoped_employees(stmt, user):
    """Apply every configured account dimension; manager accounts fail closed without a scope."""
    if user.role in {"worker", "client"}:
        return stmt.where(Employee.id == -1)

    supplier_id = getattr(user, "bound_supplier_id", None)
    biz_line = getattr(user, "bound_biz_line", None)

    if user.role == "sup" and not supplier_id:
        return stmt.where(Employee.id == -1)

    if supplier_id:
        stmt = stmt.where(Employee.supplier_id == supplier_id)
    # Team leaders are scoped to the employees assigned to their work package
    # below. Turning that package into a warehouse grant would expose unrelated
    # work in the same building.
    if _has_warehouse_constraints(user) and user.role != "team_leader":
        from backend.models.domain import WorkAssignment
        scope_codes = warehouse_scope_query(user)
        today = business_date()
        # Cross-warehouse support: the host warehouse also manages employees currently
        # placed there, while their records stay filtered to the host's own warehouse rows.
        placed_here = select(WorkAssignment.employee_id).where(
            WorkAssignment.warehouse_code.in_(scope_codes),
            WorkAssignment.status.in_(["planned", "active"]),
            WorkAssignment.effective_from <= today,
            or_(WorkAssignment.effective_until.is_(None), WorkAssignment.effective_until >= today),
        )
        stmt = stmt.where(or_(Employee.primary_warehouse.in_(scope_codes), Employee.id.in_(placed_here)))
    if biz_line:
        stmt = stmt.where(Employee.biz_line == biz_line)
    if user.role == "team_leader":
        from backend.models.domain import StaffScopeAssignment, WorkAssignment
        scope_filters = _active_staff_scope_filters(user)
        work_packages = select(StaffScopeAssignment.work_package_id).where(
            *scope_filters,
            StaffScopeAssignment.staff_role == "team_leader",
            StaffScopeAssignment.scope_type == "work_package",
        )
        today = business_date()
        assigned_employee_ids = select(WorkAssignment.employee_id).where(
            WorkAssignment.work_package_id.in_(work_packages),
            WorkAssignment.status.in_(["planned", "active"]),
            WorkAssignment.effective_from <= today,
            or_(WorkAssignment.effective_until.is_(None), WorkAssignment.effective_until >= today),
        )
        stmt = stmt.where(Employee.id.in_(assigned_employee_ids))
    return stmt


def scoped_employee_related(stmt, user, employee_id_column, warehouse_column=None):
    """Restrict an employee-linked resource through the canonical employee scope.

    With ``warehouse_column`` a warehouse-scoped manager also sees rows recorded in one of
    their warehouses by visiting (cross-warehouse support) employees, still limited by the
    account's supplier and business-line bindings.
    """
    in_scope = employee_id_column.in_(scoped_employees(select(Employee.id), user))
    if warehouse_column is None or user.role in {"worker", "client", "team_leader"} \
            or not _has_warehouse_constraints(user):
        return stmt.where(in_scope)
    visitors = select(Employee.id)
    supplier_id = getattr(user, "bound_supplier_id", None)
    biz_line = getattr(user, "bound_biz_line", None)
    if user.role == "sup" and not supplier_id:
        return stmt.where(in_scope)
    if supplier_id:
        visitors = visitors.where(Employee.supplier_id == supplier_id)
    if biz_line:
        visitors = visitors.where(Employee.biz_line == biz_line)
    hosted = and_(warehouse_column.in_(warehouse_scope_query(user)), employee_id_column.in_(visitors))
    return stmt.where(or_(in_scope, hosted))


def require_employee_assignment_scope(
    db,
    user,
    *,
    supplier_id: int | None,
    warehouse: str | None,
    biz_line: str | None,
) -> None:
    """Reject writes that assign an employee outside the caller's configured scope."""
    if user.role in {"worker", "client"}:
        raise HTTPException(403, "Permission denied")

    bound_supplier_id = getattr(user, "bound_supplier_id", None)
    bound_biz_line = getattr(user, "bound_biz_line", None)

    if user.role == "sup" and not bound_supplier_id:
        raise HTTPException(403, "Supplier account is not bound")
    if bound_supplier_id and supplier_id != bound_supplier_id:
        raise HTTPException(403, "Supplier scope violation")
    if bound_biz_line and biz_line != bound_biz_line:
        raise HTTPException(403, "Business-line scope violation")
    if warehouse:
        require_warehouse_scope(db, user, warehouse)
    elif _has_warehouse_constraints(user):
        raise HTTPException(403, "Warehouse is outside the account's scope")


def require_employee_access(db, employee_id: int, user, permission: str = "employees.read"):
    require_permission(user, permission)
    employee = db.scalar(scoped_employees(select(Employee).where(Employee.id == employee_id), user))
    if employee is None:
        raise HTTPException(404, "Employee not found")
    return employee
