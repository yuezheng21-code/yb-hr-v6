"""组织层级 (docs/组织任命与现场链条.md 一): every account and employee sits on one of three tiers.

办公室 office — 行政、财务、人事、董事长、CEO、运营总监 (and the system administrator, IT): the company and a department,
    never a region or a warehouse. They clock in at an office clock point (a site of type office) or record home office /
    a business trip without a location check. 董事长 and CEO are not subject to time recording (decision 2026-11-04):
    they need not clock, and no time alert is raised for them when they do.
片区 region — the regional managers of the three regions: a region (account bound_zone or a region appointment), never a
    warehouse, and no fixed office: every warehouse of their region is their own place (外勤, never 待归属); a trip is
    recorded without a location check. 运营总监 is office tier and sees every region.
现场 site — 驻仓经理 → 组长 → 工人 (and the warehouse terminal account): warehouses (binding, appointment, home warehouse,
    placement) and the geofenced clock, as before.
Supplier and client accounts are outside the company (external).

The regions are a fixed list (system setting regions, default 鲁尔东 / 鲁尔西 / 南部): warehouses, account bindings and
region appointments use exactly these names."""
from __future__ import annotations

from datetime import date
from typing import Iterable, Optional

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

TIER_OFFICE, TIER_REGION, TIER_SITE, TIER_EXTERNAL = "office", "region", "site", "external"
TIERS = (TIER_OFFICE, TIER_REGION, TIER_SITE)
TIER_LABELS = {TIER_OFFICE: "办公室序列", TIER_REGION: "片区序列", TIER_SITE: "现场序列", TIER_EXTERNAL: "外部"}
ROLE_TIER = {
    "admin": TIER_OFFICE, "hr": TIER_OFFICE, "fin": TIER_OFFICE, "office_admin": TIER_OFFICE, "chair": TIER_OFFICE,
    "ceo": TIER_OFFICE, "operations_director": TIER_OFFICE,
    "regional_manager": TIER_REGION, "mgr": TIER_REGION,
    "warehouse_manager": TIER_SITE, "wh": TIER_SITE, "team_leader": TIER_SITE, "worker": TIER_SITE,
    "sup": TIER_EXTERNAL, "client": TIER_EXTERNAL,
}
EXEMPT_ROLES = frozenset({"chair", "ceo"})        # not subject to time recording
DEFAULT_REGIONS = ["鲁尔东", "鲁尔西", "南部"]
SITE_WAREHOUSE, SITE_OFFICE = "warehouse", "office"
SITE_TYPES = {SITE_WAREHOUSE: "仓库（客户现场）", SITE_OFFICE: "办公室打卡点"}
PLACE_OFFICE, PLACE_FIELD, PLACE_HOME, PLACE_TRIP = "office", "field", "home", "trip"
PLACE_LABELS = {PLACE_OFFICE: "办公室", PLACE_FIELD: "外勤（片区仓库）", PLACE_HOME: "居家办公", PLACE_TRIP: "出差"}
REMOTE_PLACES = (PLACE_HOME, PLACE_TRIP)          # recorded without a location check (and without a stored position)


def tier_of_role(role: Optional[str]) -> str:
    return ROLE_TIER.get(role or "", TIER_SITE)


def employee_tier(db: Session, employee) -> str:
    """HR's setting on the record, else the tier of the linked account's role, else site."""
    if employee is None:
        return TIER_SITE
    if (getattr(employee, "org_tier", None) or "") in TIERS:
        return employee.org_tier
    user = _account(db, employee)
    tier = tier_of_role(user.role) if user is not None else TIER_SITE
    return tier if tier in TIERS else TIER_SITE


def _account(db: Session, employee):
    from backend.models.user import User
    return db.get(User, employee.user_id) if getattr(employee, "user_id", None) else None


def time_recording_exempt(db: Session, employee) -> bool:
    user = _account(db, employee)
    return user is not None and user.role in EXEMPT_ROLES


def exempt_employee_ids(db: Session, employee_ids: Iterable[int]) -> set[int]:
    from backend.models.employee import Employee
    from backend.models.user import User
    ids = list(employee_ids)
    if not ids:
        return set()
    return set(db.scalars(select(Employee.id).join(User, User.id == Employee.user_id)
                          .where(Employee.id.in_(ids), User.role.in_(list(EXEMPT_ROLES)))).all())


# ── regions ──

def regions() -> list[str]:
    from backend.services import settings_store
    value = settings_store.get("regions")
    return list(value) if isinstance(value, list) and value else list(DEFAULT_REGIONS)


DEFAULT_DEPARTMENTS = ("行政", "人事", "财务", "运营", "IT")


def departments() -> list[str]:
    """The departments an employee can be assigned to (system setting departments)."""
    from backend.services import settings_store
    value = settings_store.get("departments")
    return list(value) if isinstance(value, list) and value else list(DEFAULT_DEPARTMENTS)


def validate_departments(value) -> list[str]:
    if not isinstance(value, list) or not 1 <= len(value) <= 30:
        raise ValueError("departments 须为 1–30 个部门名称的列表")
    names = [str(v).strip() for v in value]
    if any(not n or len(n) > 20 for n in names):
        raise ValueError("部门名称不能为空，最多 20 个字")
    if len(set(names)) != len(names):
        raise ValueError("部门名称不能重复")
    return names


def require_department(name: Optional[str], current: Optional[str] = None) -> Optional[str]:
    """None / '' → None; a name from the list, or the record's own current value (set before the list existed) → kept;
    anything else → 422 naming the list: one spelling per department, or the department scopes split ("财务" / "财务部")."""
    name = (name or "").strip()
    if not name:
        return None
    if name in departments() or (current and name == current.strip()):
        return name
    raise HTTPException(422, f"部门只能选：{'、'.join(departments())}（在 系统设置 › 部门 里维护）")


def validate_regions(value) -> list[str]:
    if not isinstance(value, list) or not 1 <= len(value) <= 20:
        raise ValueError("regions 须为 1–20 个片区名称的列表")
    names = [str(v).strip() for v in value]
    if any(not n or len(n) > 20 for n in names):
        raise ValueError("片区名称不能为空，最多 20 个字")
    if len(set(names)) != len(names):
        raise ValueError("片区名称不能重复")
    return names


def require_region(name: Optional[str], what: str = "片区") -> Optional[str]:
    """None / '' → None; a name not in the list → 422 naming the list."""
    name = (name or "").strip()
    if not name:
        return None
    if name not in regions():
        raise HTTPException(422, f"{what}「{name}」不在片区列表里：请选 {' / '.join(regions())}（系统设置 › 片区）")
    return name


# ── account bindings by tier ──

def check_account(role: Optional[str], bound_warehouse: Optional[str], bound_zone: Optional[str]) -> None:
    """办公室: no region, no warehouse. 片区: a region (from the list), never a warehouse. 现场: as before."""
    tier = tier_of_role(role)
    if tier == TIER_OFFICE and ((bound_warehouse or "").strip() or (bound_zone or "").strip()):
        raise HTTPException(422, "办公室序列（行政、财务、人事、董事长、CEO、运营总监）没有片区和仓库归属：请清空「绑定仓库」和「绑定片区」")
    if tier == TIER_REGION and (bound_warehouse or "").strip():
        raise HTTPException(422, "区域经理只归属片区，不归属仓库：请清空「绑定仓库」，用「绑定片区」或片区任命")
    if (bound_zone or "").strip():
        require_region(bound_zone, "绑定片区")


# ── sites ──

def is_office(warehouse) -> bool:
    return warehouse is not None and (getattr(warehouse, "site_type", None) or SITE_WAREHOUSE) == SITE_OFFICE


def office_codes(db: Session) -> set[str]:
    from backend.models.warehouse import Warehouse
    return {c.strip().upper() for c in db.scalars(select(Warehouse.code).where(
        Warehouse.site_type == SITE_OFFICE, Warehouse.status == "active")).all()}


def refuse_office(db: Session, code: Optional[str], what: str) -> None:
    """422 when ``code`` is an office clock point: it has no client, package, job or WMS."""
    from backend.models.warehouse import Warehouse
    if not code:
        return
    wh = db.scalar(select(Warehouse).where(Warehouse.code == code.strip().upper()))
    if is_office(wh):
        raise HTTPException(422, f"「{wh.name}」是办公室打卡点，不是仓库：不能{what}")


def user_regions(db: Session, user) -> set[str]:
    """The regions of an account: its bound_zone plus its active region appointments (and 甲方 ∩ 片区 appointments)."""
    from backend.models.domain import StaffScopeAssignment
    from backend.services.access import _active_staff_scope_filters
    if user is None:
        return set()
    out = {user.bound_zone.strip()} if (getattr(user, "bound_zone", None) or "").strip() else set()
    out |= {r for r in db.scalars(select(StaffScopeAssignment.region_code).where(
        *_active_staff_scope_filters(user), StaffScopeAssignment.region_code.is_not(None))).all() if r}
    return out


def clock_codes(db: Session, employee, day: Optional[date] = None) -> set[str]:
    """Where an office or region tier person clocks besides their sites: office → the office clock points; region → the
    warehouses of their regions and the office clock points. Site tier → nothing extra."""
    from backend.models.warehouse import Warehouse
    tier = employee_tier(db, employee)
    if tier == TIER_OFFICE:
        return office_codes(db)
    if tier != TIER_REGION:
        return set()
    zones = user_regions(db, _account(db, employee))
    codes = set(office_codes(db))
    if zones:
        codes |= {c.strip().upper() for c in db.scalars(select(Warehouse.code).where(
            Warehouse.zone.in_(sorted(zones)), Warehouse.status == "active",
            or_(Warehouse.site_type.is_(None), Warehouse.site_type != SITE_OFFICE))).all()}
    return codes


def remote_site(db: Session, closing_code: Optional[str]) -> Optional[str]:
    """The site a home office / trip punch is booked on: the warehouse of the shift it continues or closes, else the first
    office clock point (timesheets need a site; the place says where the person really was)."""
    if closing_code:
        return closing_code.strip().upper()
    codes = sorted(office_codes(db))
    return codes[0] if codes else None


def place_of(db: Session, employee, warehouse, explicit: Optional[str] = None) -> Optional[str]:
    if explicit in REMOTE_PLACES:
        return explicit
    if is_office(warehouse):
        return PLACE_OFFICE
    if employee_tier(db, employee) == TIER_REGION:
        return PLACE_FIELD
    return None


# ── employees ──

def check_employee(db: Session, employee) -> None:
    """HR's tier is one of the three; an office or region tier record has no home or secondary warehouse."""
    value = (getattr(employee, "org_tier", None) or "").strip()
    if value and value not in TIERS:
        raise HTTPException(422, "层级须为 office（办公室序列）、region（片区序列）或 site（现场序列）")
    employee.org_tier = value or None
    tier = employee_tier(db, employee)
    if tier in (TIER_OFFICE, TIER_REGION) and ((employee.primary_warehouse or "").strip()
                                               or (getattr(employee, "secondary_warehouses", None) or "").strip("[] ")):
        raise HTTPException(422, f"{TIER_LABELS[tier]}没有仓库归属：请清空主仓库和辅仓库"
                                 + ("（区域经理的仓库按片区任命走）" if tier == TIER_REGION else ""))


def describe(db: Session, employees: list) -> dict[int, tuple[str, str]]:
    """{employee id: (tier as used, unit)} — 办公室: department (or 办公室); 片区: the region(s); 现场: home warehouse."""
    from backend.models.user import User
    user_ids = [e.user_id for e in employees if getattr(e, "user_id", None)]
    users = {u.id: u for u in db.scalars(select(User).where(User.id.in_(user_ids or [-1]))).all()}
    out = {}
    for e in employees:
        user = users.get(e.user_id) if e.user_id else None
        tier = e.org_tier if (e.org_tier or "") in TIERS else (tier_of_role(user.role) if user is not None else TIER_SITE)
        tier = tier if tier in TIERS else TIER_SITE
        if tier == TIER_OFFICE:
            unit = (e.department or "").strip() or "办公室"
        elif tier == TIER_REGION:
            unit = "、".join(sorted(user_regions(db, user))) or "未分配片区"
        else:
            unit = (e.primary_warehouse or "").strip() or "未分配仓库"
        out[e.id] = (tier, unit)
    return out
