"""
渊博579 HR V7 — Warehouses Router
Supports lookup by both integer ID and warehouse code string.
"""
from __future__ import annotations
import math
import json
from io import BytesIO
from typing import Optional, Union
from types import SimpleNamespace
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from backend.models.audit_log import AuditLog
from backend.services.warehouse_profiles import PROFILE_DEFAULTS, make_versioned_profile, validate_profile
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy import and_, func, or_, select
from backend.database import get_db
from backend.models.domain import CustomerWarehouseLink, WorkAssignment, WorkPackage
from backend.models.finance import Customer
from backend.models.warehouse import WMS_MODE_LABELS, Warehouse
from backend.models.employee import Employee
from backend.models.user import User
from backend.models.wms_link import WmsInstance
from backend.schemas.warehouse import WarehouseCreate, WarehouseUpdate, WarehouseOut
from backend.middleware.auth import get_current_user
from backend.services.access import business_date, effective_warehouse_codes
from backend.routers import wms_links

router = APIRouter(prefix="/api/v1/warehouses", tags=["warehouses"])

# 董事长 / CEO read the list too (owner, 2026-11-21): names, regions, addresses — the customer rates stay with
# RATE_READ_ROLES and the admin-only fields with the administrator (_warehouse_out). 关系网 groups by region with it.
WAREHOUSE_READ_ROLES = {"admin", "hr", "fin", "mgr", "wh", "sup", "worker", "ceo", "chair",
                        "operations_director", "regional_manager", "warehouse_manager", "team_leader"}
RATE_READ_ROLES = {"admin", "fin", "mgr"}


def _employee_warehouse_codes(db: Session, *, user_id: Optional[int] = None,
                              supplier_id: Optional[int] = None) -> set[str]:
    stmt = select(Employee).where(Employee.status == "active")
    if user_id is not None:
        stmt = stmt.where(Employee.user_id == user_id)
    if supplier_id is not None:
        stmt = stmt.where(Employee.supplier_id == supplier_id)
    codes: set[str] = set()
    for employee in db.scalars(stmt).all():
        if employee.primary_warehouse:
            codes.add(employee.primary_warehouse.upper())
        try:
            secondary = json.loads(employee.secondary_warehouses or "[]")
        except (TypeError, json.JSONDecodeError):
            secondary = []
        if isinstance(secondary, list):
            codes.update(str(code).strip().upper() for code in secondary if str(code).strip())
    return codes


def _warehouse_scope_stmt(db: Session, user: User):
    if user.role not in WAREHOUSE_READ_ROLES:
        raise HTTPException(403, "Forbidden")
    stmt = select(Warehouse)
    permitted_codes: Optional[set[str]] = None

    if user.role == "worker":
        permitted_codes = _employee_warehouse_codes(db, user_id=user.id)
    if user.role == "sup":
        if not user.bound_supplier_id:
            raise HTTPException(403, "Supplier account is not bound")
        permitted_codes = _employee_warehouse_codes(db, supplier_id=user.bound_supplier_id)
    elif user.bound_supplier_id:
        supplier_codes = _employee_warehouse_codes(db, supplier_id=user.bound_supplier_id)
        permitted_codes = supplier_codes if permitted_codes is None else permitted_codes & supplier_codes

    effective_codes = effective_warehouse_codes(db, user)
    if effective_codes is not None:
        permitted_codes = effective_codes if permitted_codes is None else permitted_codes & effective_codes

    if user.bound_warehouse:
        bound_code = user.bound_warehouse.upper()
        permitted_codes = {bound_code} if permitted_codes is None else permitted_codes & {bound_code}
    if permitted_codes is not None:
        stmt = stmt.where(Warehouse.code.in_(permitted_codes) if permitted_codes else Warehouse.id == -1)
    if user.bound_biz_line:
        stmt = stmt.where(Warehouse.biz_line == user.bound_biz_line)
    if user.bound_zone:
        stmt = stmt.where(Warehouse.zone == user.bound_zone)
    return stmt


# who sees the derived read-only block (linked customers, packages, people today, WMS); workers, supplier and client
# accounts do not
DERIVED_ROLES = {"admin", "hr", "fin", "mgr", "wh", "operations_director", "regional_manager", "warehouse_manager", "team_leader"}
LEGACY_RATES_HINT = ("这些是旧的仓库价（结算方式和 6 个费率）：只在工作包没有价格时兜底，账单里会告警；"
                     "以后改到客户合同价。本轮价格的计算方式不变。")


def _derived(db: Session, warehouses: list[Warehouse], user: User) -> dict[str, dict]:
    """Read-only facts per warehouse, from existing data (nothing is stored): the customers linked to it
    (CustomerWarehouseLink), its active work packages, the people who may work there today (employee_site_codes:
    home or secondary warehouse, or an active placement there today) and its WMS instance(s), without secrets."""
    if user.role not in DERIVED_ROLES or not warehouses:
        return {}
    from backend.routers.clock import _assigned_warehouse_codes
    codes = [w.code.upper() for w in warehouses]
    out: dict[str, dict] = {c: {"linked_customers": [], "active_work_packages": 0,
                                "people_today": {"total": 0, "home": 0, "placed_only": 0}, "wms": None} for c in codes}
    for code, cid, name in db.execute(select(CustomerWarehouseLink.warehouse_code, Customer.id, Customer.name)
                                      .join(Customer, Customer.id == CustomerWarehouseLink.customer_id)
                                      .where(func.upper(CustomerWarehouseLink.warehouse_code).in_(codes))
                                      .order_by(Customer.name)).all():
        out[code.upper()]["linked_customers"].append({"id": cid, "name": name})
    for code, count in db.execute(select(func.upper(WorkPackage.warehouse_code), func.count(WorkPackage.id))
                                  .where(func.upper(WorkPackage.warehouse_code).in_(codes), WorkPackage.status == "active")
                                  .group_by(func.upper(WorkPackage.warehouse_code))).all():
        out[code]["active_work_packages"] = count
    today = business_date()
    home: dict[str, set[int]] = {c: set() for c in codes}
    for eid, primary, secondary in db.execute(select(Employee.id, Employee.primary_warehouse, Employee.secondary_warehouses).where(
            Employee.status == "active",
            or_(func.upper(Employee.primary_warehouse).in_(codes),
                and_(Employee.secondary_warehouses.is_not(None), Employee.secondary_warehouses != "",
                     Employee.secondary_warehouses != "[]")))).all():
        for code in _assigned_warehouse_codes(SimpleNamespace(primary_warehouse=primary, secondary_warehouses=secondary)):
            if code in home:
                home[code].add(eid)
    placed: dict[str, set[int]] = {c: set() for c in codes}
    for eid, code in db.execute(select(WorkAssignment.employee_id, func.upper(WorkAssignment.warehouse_code))
                                .join(Employee, Employee.id == WorkAssignment.employee_id).where(
            Employee.status == "active", func.upper(WorkAssignment.warehouse_code).in_(codes),
            WorkAssignment.status.in_(("planned", "active")), WorkAssignment.effective_from <= today,
            or_(WorkAssignment.effective_until.is_(None), WorkAssignment.effective_until >= today))).all():
        placed[code].add(eid)
    for code in codes:
        out[code]["people_today"] = {"total": len(home[code] | placed[code]), "home": len(home[code]),
                                     "placed_only": len(placed[code] - home[code])}
    admin = user.role == "admin"
    by_code = {w.code.upper(): w for w in warehouses}
    instances: dict[str, list[WmsInstance]] = {}
    for inst in db.scalars(select(WmsInstance).where(func.upper(WmsInstance.warehouse_code).in_(codes)).order_by(WmsInstance.id)).all():
        instances.setdefault(inst.warehouse_code.upper(), []).append(inst)
    for code, rows in instances.items():
        wh, active = by_code[code], [i for i in rows if i.active]
        warnings = []
        if len(active) > 1:
            warnings.append(f"这个仓有 {len(active)} 个开通中的 WMS：每个仓应该只有一个")
        if active and (wh.status or "active") != "active":
            warnings.append("仓库已停用，但 WMS 还开着：请点「停用 WMS」")
        if active and (wh.wms_mode or "none") == "none":
            warnings.append("仓库的 WMS 模式是「不用 WMS」，但 WMS 还开着")
        if any(i.deployment_id is not None and i.wms_mode and i.wms_mode != wh.wms_mode for i in active):
            warnings.append("仓库的 WMS 模式改过了，WMS 里还是旧模式：请点「同步 WMS」")
        listed = []
        for i in rows:
            item = {"id": i.id, "name": i.name, "active": i.active, "managed": i.deployment_id is not None,
                    "link_kind": "HR 托管" if i.deployment_id is not None else "手工对接",
                    "last_sync_at": i.last_sync_at, "downlink_pulled_at": i.downlink_pulled_at}
            if admin:
                item.update({"tenant_slug": i.tenant_slug, "base_url": i.base_url, "deployment_id": i.deployment_id,
                             "wms_mode": i.wms_mode, "last_sync_error": i.last_sync_error})
            listed.append(item)
        out[code]["wms"] = {"status": "active" if active else "inactive", "managed": any(i.deployment_id is not None for i in active),
                            "instances": listed, "warnings": warnings}
    for code in codes:
        if out[code]["wms"] is None:
            out[code]["wms"] = {"status": "not_opened", "managed": False, "instances": [], "warnings": []}
    return out


def _warehouse_out(warehouse: Warehouse, user: User, derived: Optional[dict] = None) -> dict:
    data = {column.name: getattr(warehouse, column.name) for column in Warehouse.__table__.columns}
    data["wms_mode"] = data.get("wms_mode") or "none"
    data["wms_mode_label"] = WMS_MODE_LABELS.get(data["wms_mode"])
    data["legacy_rates"], data["legacy_rates_hint"] = True, LEGACY_RATES_HINT
    data.update({"linked_customers": None, "active_work_packages": None, "people_today": None, "wms": None})
    data.update((derived or {}).get(warehouse.code.upper(), {}))
    if user.role not in RATE_READ_ROLES:
        for key in ("rate_hourly", "rate_load_20gp", "rate_unload_20gp", "rate_load_40gp",
                    "rate_unload_40gp", "rate_45hc", "client_settlement_type"):
            data[key] = None
    if user.role != "admin":
        data["client_export_profile"] = None
        data["settlement_profile"] = None
        data["notes"] = None
        data["manager"] = None
        data["phone"] = None
    if user.role not in {"admin", "wh"}:
        data["capture_profile"] = None
    if user.role in {"sup"}:
        data["latitude"] = None
        data["longitude"] = None
    return data


def _get_scoped_by_id_or_code(db: Session, user: User, wh_ref: str) -> Optional[Warehouse]:
    stmt = _warehouse_scope_stmt(db, user)
    try:
        return db.scalar(stmt.where(Warehouse.id == int(wh_ref)))
    except ValueError:
        return db.scalar(stmt.where(Warehouse.code == wh_ref.upper()))


def _validate_geofence(latitude: Optional[float], longitude: Optional[float], radius_m: Optional[int]) -> None:
    if (latitude is None) != (longitude is None):
        raise HTTPException(400, "仓库纬度和经度必须同时填写或同时清空")
    if latitude is not None and (not math.isfinite(latitude) or not -90 <= latitude <= 90):
        raise HTTPException(400, "仓库纬度无效")
    if longitude is not None and (not math.isfinite(longitude) or not -180 <= longitude <= 180):
        raise HTTPException(400, "仓库经度无效")
    if radius_m is None or not 50 <= radius_m <= 10_000:
        raise HTTPException(400, "打卡半径必须在 50 到 10000 米之间")


def _get_by_id_or_code(db: Session, id_or_code: str) -> Optional[Warehouse]:
    """Resolve warehouse by integer ID or string code."""
    try:
        wh_id = int(id_or_code)
        return db.get(Warehouse, wh_id)
    except ValueError:
        return db.scalar(select(Warehouse).where(Warehouse.code == id_or_code.upper()))


@router.get("", response_model=list[WarehouseOut])
def list_warehouses(
    status: Optional[str] = Query(None),
    biz_line: Optional[str] = Query(None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    stmt = _warehouse_scope_stmt(db, user)
    if status:
        stmt = stmt.where(Warehouse.status == status)
    if biz_line:
        stmt = stmt.where(Warehouse.biz_line == biz_line)
    warehouses = db.scalars(stmt).all()
    derived = _derived(db, warehouses, user)
    return [_warehouse_out(warehouse, user, derived) for warehouse in warehouses]


# 0.10 / K14 (docs/实施总计划_打卡人员与WMS.md): we have no warehouse of our own (Q13) — 自营仓 (stock) is not open.
# Only a NEW or CHANGED stock mode is refused: HR re-sends the current mode on every sync and key rotation, so a
# warehouse that already is stock keeps syncing (it is listed in the WMS mode switch report and turned into hub).
# HR_ALLOW_OWN_STOCK=1 (tests, demos) opens it, like WMS_ALLOW_STOCK on the WMS side.
STOCK_NOT_OPEN = "自营仓（暂不开放）：我们没有自己的仓，请选「只记作业」或「作业中枢」"


def own_stock_allowed() -> bool:
    import os
    return os.getenv("HR_ALLOW_OWN_STOCK", "").strip() == "1"


def refuse_new_stock(new_mode: Optional[str], current_mode: Optional[str] = None) -> None:
    if (new_mode or "") == "stock" and (current_mode or "none") != "stock" and not own_stock_allowed():
        raise HTTPException(422, STOCK_NOT_OPEN)


def _check_site(db: Session, values: dict, wh: Optional[Warehouse] = None) -> None:
    """组织层级 (services/org.py): a warehouse's region is one of the listed regions; an office clock point has no region,
    no WMS, and — when an existing warehouse becomes one — no client link, work package or WMS registration."""
    from backend.models.domain import CustomerWarehouseLink, WorkPackage
    from backend.services import org
    site_type = values.get("site_type") or (getattr(wh, "site_type", None) if wh is not None else None) or org.SITE_WAREHOUSE
    if site_type not in org.SITE_TYPES:
        raise HTTPException(422, "地点类型须为 warehouse（仓库）或 office（办公室打卡点）")
    if "site_type" in values or wh is None:
        values["site_type"] = site_type
    zone = values["zone"] if "zone" in values else (wh.zone if wh is not None else None)
    if site_type == org.SITE_OFFICE:
        if (zone or "").strip():
            raise HTTPException(422, "办公室打卡点不属于任何片区：请清空片区")
        mode = values.get("wms_mode") or (wh.wms_mode if wh is not None else "none") or "none"
        if mode != "none":
            raise HTTPException(422, "办公室打卡点不用 WMS：WMS 模式请选「不用 WMS」")
        if wh is not None and not org.is_office(wh):
            code = wh.code.upper()
            used = [what for what, query in (
                ("甲方关联", select(CustomerWarehouseLink.id).where(func.upper(CustomerWarehouseLink.warehouse_code) == code)),
                ("工作包", select(WorkPackage.id).where(func.upper(WorkPackage.warehouse_code) == code)),
                ("WMS 登记", select(WmsInstance.id).where(func.upper(WmsInstance.warehouse_code) == code)),
            ) if db.scalar(query.limit(1)) is not None]
            if used:
                raise HTTPException(409, f"这个仓库还有{'、'.join(used)}，不能改成办公室打卡点")
    elif "zone" in values:
        values["zone"] = org.require_region(zone, "片区")


@router.post("", response_model=WarehouseOut, status_code=201)
def create_warehouse(
    body: WarehouseCreate,
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    if user.role != "admin":
        raise HTTPException(403, "Forbidden")
    code = body.code  # trimmed, upper case, checked (WarehouseCreate)
    if db.scalar(select(Warehouse.id).where(func.upper(func.trim(Warehouse.code)) == code).limit(1)) is not None:
        raise HTTPException(409, f"仓库代码 {code} 已经有了")
    refuse_new_stock(body.wms_mode)  # 0.10: a new warehouse is never stock
    _validate_geofence(body.latitude, body.longitude, body.clock_radius_m)
    values = body.model_dump()
    _check_site(db, values)
    try:
        for field in PROFILE_DEFAULTS:
            settings = validate_profile(field, values.get(field))
            values[field] = make_versioned_profile(None, field, settings, user.display_name)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    wh = Warehouse(**values)
    db.add(wh)
    if wh.wms_mode != "none":
        db.add(AuditLog(username=user.username, user_display=user.display_name, action="warehouse_wms_mode",
                        target_table="warehouses", target_id=wh.code, detail=f"新建仓库，WMS 模式 {wh.wms_mode}"))
    try:
        db.commit()
    except IntegrityError:  # the same code saved at the same moment by someone else (unique warehouses.code)
        db.rollback()
        raise HTTPException(409, f"仓库代码 {code} 已经有了")
    db.refresh(wh)
    return _warehouse_out(wh, user, _derived(db, [wh], user))


# ── 仓库作业 (docs/HR与WMS仓库打通方案.md 4.6 按仓总览, 4.7 甲方 → 片区 → 仓). Read-only summaries of existing data; ──
# nothing is stored. Both endpoints are for our own staff (never client or supplier accounts: worker names are shown).

from datetime import datetime as _datetime, timedelta as _timedelta  # noqa: E402

from backend.models.clock import ClockEvent  # noqa: E402
from backend.models.work_job import WorkJob, WorkJobMember  # noqa: E402

SITE_OPS_ROLES = {"admin", "operations_director", "regional_manager", "warehouse_manager", "mgr", "wh", "team_leader"}
WMS_FRESH = _timedelta(minutes=10)
WMS_LIGHTS = {"green": "WMS 正常：10 分钟内拉过快照", "yellow": "WMS 快照已过期：超过 10 分钟没有拉取",
              "grey": "没开通 WMS", "red": "WMS 同步出错"}
OPEN_JOB_STATES = ("open", "in_progress", "paused")
OVERVIEW_LIST_LIMIT = 20
OWN_GROUP_NAME = "自营 / 未挂甲方"
NO_ZONE_LABEL = "未分片区"


def _site_ops(user: User) -> None:
    if user.role not in SITE_OPS_ROLES:
        raise HTTPException(403, "只有管理员、运营总监、区域经理、仓库经理、驻仓经理和组长可以看仓库作业")


def _utc(value) -> Optional[str]:
    return value.isoformat() + "Z" if value else None


def _wms_state(mode: Optional[str], instances: list[WmsInstance], admin: bool, now: _datetime) -> dict:
    """The WMS status light of one warehouse: grey = no open WMS, red = an open one has a sync error, green = every open
    one pulled its snapshot within 10 minutes, yellow = otherwise (stale or never pulled). The error text (it can name the
    WMS address) only for admins."""
    active = [i for i in instances if i.active]
    pulled = [i for i in active if i.downlink_pulled_at]
    errors = [i.last_sync_error for i in active if i.last_sync_error]
    if not active:
        light = "grey"
    elif errors:
        light = "red"
    elif len(pulled) == len(active) and all(now - i.downlink_pulled_at <= WMS_FRESH for i in active):
        light = "green"
    else:
        light = "yellow"
    latest = max(pulled, key=lambda i: i.downlink_pulled_at) if pulled else None
    synced = [i.last_sync_at for i in active if i.last_sync_at]
    mode = mode or "none"
    return {"light": light, "label": WMS_LIGHTS[light], "mode": mode, "mode_label": WMS_MODE_LABELS.get(mode, mode),
            "opened": bool(active), "managed": any(i.deployment_id is not None for i in active),
            "instance_id": active[0].id if active else None, "open_instances": len(active),
            "last_pull_at": _utc(latest.downlink_pulled_at) if latest else None,
            "last_pull_version": latest.downlink_version if latest else None,
            "last_sync_at": _utc(max(synced)) if synced else None,
            "sync_error": (errors[0] if admin else "WMS 同步出错：请管理员在仓库页点「同步 WMS」查看") if errors else None}


def _instances_by_code(db: Session, codes: list[str]) -> dict[str, list[WmsInstance]]:
    out: dict[str, list[WmsInstance]] = {}
    for inst in db.scalars(select(WmsInstance).where(func.upper(WmsInstance.warehouse_code).in_(codes or [""])).order_by(WmsInstance.id)).all():
        out.setdefault(inst.warehouse_code.upper(), []).append(inst)
    return out


def _my_wms_role(db: Session, user: User, instances: list[WmsInstance]) -> Optional[str]:
    from backend.services.wms_sso import access_for
    for inst in instances:
        if inst.active:
            return access_for(db, user, inst)[0]
    return None


def _people_today(db: Session, codes: list[str], today) -> tuple[dict[str, set[int]], dict[str, dict[int, set[int]]]]:
    """(home, placed) per warehouse code — the rule of employee_site_codes: home = active people whose primary or
    secondary warehouse it is; placed = active people with a placement there (planned / active) covering today, with the
    work packages."""
    from backend.routers.clock import _assigned_warehouse_codes
    home: dict[str, set[int]] = {c: set() for c in codes}
    for eid, primary, secondary in db.execute(select(Employee.id, Employee.primary_warehouse, Employee.secondary_warehouses).where(
            Employee.status == "active",
            or_(func.upper(Employee.primary_warehouse).in_(codes or [""]),
                and_(Employee.secondary_warehouses.is_not(None), Employee.secondary_warehouses != "",
                     Employee.secondary_warehouses != "[]")))).all():
        for code in _assigned_warehouse_codes(SimpleNamespace(primary_warehouse=primary, secondary_warehouses=secondary)):
            if code in home:
                home[code].add(eid)
    placed: dict[str, dict[int, set[int]]] = {c: {} for c in codes}
    for eid, code, pkg_id in db.execute(select(WorkAssignment.employee_id, func.upper(WorkAssignment.warehouse_code), WorkAssignment.work_package_id)
                                        .join(Employee, Employee.id == WorkAssignment.employee_id).where(
            Employee.status == "active", func.upper(WorkAssignment.warehouse_code).in_(codes or [""]),
            WorkAssignment.status.in_(("planned", "active")), WorkAssignment.effective_from <= today,
            or_(WorkAssignment.effective_until.is_(None), WorkAssignment.effective_until >= today))).all():
        placed[code].setdefault(eid, set()).add(pkg_id)
    return home, placed


def _visible_employee_ids(db: Session, user: User) -> Optional[set[int]]:
    """The people this account may see by name (services.access.scoped_employees: a team leader only their team,
    bound accounts their supplier / business line); None = everyone (admin)."""
    if user.role == "admin":
        return None
    from backend.services.access import scoped_employees
    return set(db.scalars(scoped_employees(select(Employee.id), user)).all())


def _open_jobs(db: Session, user: User, codes: list[str]) -> list[WorkJob]:
    """Open jobs at these warehouses; a team leader sees the jobs of their work packages only (as in 现场派工)."""
    from backend.services.access import team_leader_scope
    stmt = select(WorkJob).where(func.upper(WorkJob.warehouse_code).in_(codes or [""]), WorkJob.status.in_(OPEN_JOB_STATES))
    scope = team_leader_scope(db, user)
    if scope is not None:
        stmt = stmt.where(WorkJob.work_package_id.in_(scope["packages"] or [-1]))
    return list(db.scalars(stmt.order_by(WorkJob.created_at.desc(), WorkJob.id.desc())).all())


@router.get("/tree")
def warehouse_tree(include_inactive: bool = False, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """「仓库作业」 (4.7): 甲方 → 片区 → 仓, within the account's site scope (site_warehouse_codes: warehouse_scope_query
    of the appointments and bindings, plus a team leader's package sites). The customers' warehouses come from
    CustomerWarehouseLink — a site shared by two customers appears under each —, the zone is Warehouse.zone; the last
    group is 「自营 / 未挂甲方」. Per warehouse: mode, WMS status light (green / yellow / grey / red), people today, open
    jobs (from the WMS / created in HR), the caller's WMS role (console / PDA buttons) and the 现场派工 / 总览 links."""
    from backend.services.access import site_warehouse_codes
    from backend.services.wms_downlink import from_wms
    _site_ops(user)
    scope = site_warehouse_codes(db, user)
    stmt = select(Warehouse).order_by(Warehouse.code)
    if scope is not None:
        stmt = stmt.where(func.upper(Warehouse.code).in_({c.strip().upper() for c in scope} or {""}))
    if not include_inactive:
        stmt = stmt.where(or_(Warehouse.status.is_(None), Warehouse.status == "active"))
    warehouses = list(db.scalars(stmt).all())
    codes = [w.code.upper() for w in warehouses]
    today, now, admin = business_date(), _datetime.utcnow(), user.role == "admin"
    instances = _instances_by_code(db, codes)
    home, placed = _people_today(db, codes, today)
    visible = _visible_employee_ids(db, user)
    jobs: dict[str, dict[str, int]] = {c: {"wms": 0, "hr": 0} for c in codes}
    for job in _open_jobs(db, user, codes):
        jobs[job.warehouse_code.upper()]["wms" if from_wms(job) else "hr"] += 1
    customers: dict[int, dict] = {}
    linked: dict[str, list[str]] = {c: [] for c in codes}
    for code, cid, name, active in db.execute(select(CustomerWarehouseLink.warehouse_code, Customer.id, Customer.name, Customer.is_active)
                                              .join(Customer, Customer.id == CustomerWarehouseLink.customer_id)
                                              .where(func.upper(CustomerWarehouseLink.warehouse_code).in_(codes or [""]))
                                              .order_by(Customer.name, Customer.id)).all():
        customers.setdefault(cid, {"name": name, "active": active is not False, "codes": []})["codes"].append(code.upper())
        linked[code.upper()].append(name)
    rows: dict[str, dict] = {}
    for w in warehouses:
        code = w.code.upper()
        people = home[code] | set(placed[code])
        role = _my_wms_role(db, user, instances.get(code, []))
        rows[code] = {"code": code, "name": w.name, "zone": w.zone, "status": w.status or "active", "biz_line": w.biz_line,
                      "wms_mode": w.wms_mode or "none", "wms_mode_label": WMS_MODE_LABELS.get(w.wms_mode or "none"),
                      "wms": _wms_state(w.wms_mode, instances.get(code, []), admin, now), "my_wms_role": role,
                      "can_console": role == "admin", "can_pda": role in ("admin", "worker"),
                      "people_today": len(people if visible is None else people & visible),
                      "open_jobs": {**jobs[code], "total": jobs[code]["wms"] + jobs[code]["hr"]},
                      "customers": linked[code], "shared": len(linked[code]) > 1,
                      "dispatch_path": f"/site-dispatch?warehouse={code}",
                      "overview_url": f"/api/v1/warehouses/{code}/overview"}

    def group(key: str, kind: str, name: str, group_codes: list[str], customer_id: Optional[int] = None, active: bool = True) -> dict:
        zones: dict[Optional[str], list[dict]] = {}
        for code in sorted(set(group_codes)):
            zones.setdefault(rows[code]["zone"] or None, []).append(rows[code])
        ordered = sorted(zones.items(), key=lambda z: (z[0] is None, z[0] or ""))
        members = [rows[c] for c in sorted(set(group_codes))]
        lights = {k: sum(1 for r in members if r["wms"]["light"] == k) for k in WMS_LIGHTS}
        return {"key": key, "kind": kind, "customer_id": customer_id, "name": name, "active": active,
                "zones": [{"zone": z, "label": z or NO_ZONE_LABEL, "warehouses": rs} for z, rs in ordered],
                "totals": {"warehouses": len(members), "people_today": sum(r["people_today"] for r in members),
                           "open_jobs": sum(r["open_jobs"]["total"] for r in members), "lights": lights}}

    groups = [group(f"customer:{cid}", "customer", c["name"], c["codes"], cid, c["active"])
              for cid, c in sorted(customers.items(), key=lambda kv: (kv[1]["name"].lower(), kv[0]))]
    own = [c for c in codes if not linked[c]]
    if own:
        groups.append(group("own", "own", OWN_GROUP_NAME, own))
    return {"groups": groups, "warehouse_count": len(codes), "shared_sites": sorted(c for c in codes if len(linked[c]) > 1),
            "legend": WMS_LIGHTS, "day": today.isoformat(), "generated_at": _utc(now.replace(microsecond=0))}


@router.get("/{wh_ref}/overview")
def warehouse_overview(wh_ref: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """按仓总览 (4.6), for the managers of this site (require_site_scope: a manager of another site → 403): the WMS status
    (mode, HR 托管 or not, last snapshot pull and its version, sync error), the open jobs from the WMS and those created in
    HR (counts + the latest ones), the people placed here today, the home staff and who clocked in here today. People by
    emp_no and name, within the account's employee scope (a team leader: their team)."""
    from backend.services.access import require_site_scope
    from backend.services.wms_downlink import HR_JOB_MODES, from_wms, hr_job_ref
    _site_ops(user)
    wh = _get_by_id_or_code(db, wh_ref)
    if wh is None:
        raise HTTPException(404, "Warehouse not found")
    code = require_site_scope(db, user, wh.code)
    today, now, admin = business_date(), _datetime.utcnow(), user.role == "admin"
    instances = _instances_by_code(db, [code]).get(code, [])
    wms = _wms_state(wh.wms_mode, instances, admin, now)
    wms["my_wms_role"] = _my_wms_role(db, user, instances)
    sent_to_wms = wms["opened"] and (wh.wms_mode or "none") in HR_JOB_MODES
    wms["hr_jobs_sent"] = sent_to_wms
    # jobs
    open_jobs = _open_jobs(db, user, [code])
    packages = {p.id: p.package_no for p in db.scalars(select(WorkPackage).where(
        WorkPackage.id.in_({j.work_package_id for j in open_jobs if j.work_package_id} or {-1}))).all()}
    crew: dict[int, int] = dict(db.execute(select(WorkJobMember.job_id, func.count(WorkJobMember.id)).where(
        WorkJobMember.job_id.in_([j.id for j in open_jobs] or [-1])).group_by(WorkJobMember.job_id)).all())

    def job_row(j: WorkJob, hr: bool) -> dict:
        return {"id": j.id, "job_no": j.job_no, "title": j.title, "status": j.status, "source": j.source,
                "work_package_code": packages.get(j.work_package_id), "due_at": _utc(j.due_at), "people": crew.get(j.id, 0),
                "wms_ref": hr_job_ref(j.job_no) if hr and sent_to_wms else None}

    wms_jobs = [j for j in open_jobs if from_wms(j)]
    hr_jobs = [j for j in open_jobs if not from_wms(j)]
    # people
    home, placed = _people_today(db, [code], today)
    visible = _visible_employee_ids(db, user)

    def shown(ids) -> list[int]:
        return sorted(i for i in ids if visible is None or i in visible)

    home_ids, placed_map = home[code], placed[code]
    clock_rows = db.execute(select(ClockEvent.employee_id, ClockEvent.clock_type, ClockEvent.clock_time).where(
        ClockEvent.voided_at.is_(None), ClockEvent.work_date == today,
        func.upper(ClockEvent.warehouse_code) == code).order_by(ClockEvent.order_key, ClockEvent.id)).all()
    clocked: dict[int, dict] = {}
    for eid, kind, at in clock_rows:
        entry = clocked.setdefault(eid, {"first_in": None, "on_site": False})
        if kind == "in" and entry["first_in"] is None:
            entry["first_in"] = at
        entry["on_site"] = kind == "in"
    wanted = set(shown(home_ids)) | set(shown(placed_map)) | set(shown(clocked))
    people = {e.id: e for e in db.scalars(select(Employee).where(Employee.id.in_(wanted or {-1}))).all()}
    package_nos = {p.id: p.package_no for p in db.scalars(select(WorkPackage).where(
        WorkPackage.id.in_({p for pkgs in placed_map.values() for p in pkgs} or {-1}))).all()}

    def person(eid: int, **extra) -> dict:
        e = people[eid]
        return {"employee_id": e.id, "emp_no": e.emp_no, "name": e.name, **extra}

    placed_rows = [person(eid, packages=sorted(package_nos.get(p, "") for p in placed_map[eid]), home=eid in home_ids)
                   for eid in shown(placed_map) if eid in people]
    home_rows = [person(eid, secondary=(people[eid].primary_warehouse or "").strip().upper() != code)
                 for eid in shown(home_ids) if eid in people]
    clocked_rows = [person(eid, first_in=clocked[eid]["first_in"], on_site=clocked[eid]["on_site"])
                    for eid in shown(clocked) if eid in people]
    by_emp_no = lambda r: r["emp_no"]  # noqa: E731
    customers = [{"id": cid, "name": name} for cid, name in db.execute(
        select(Customer.id, Customer.name).join(CustomerWarehouseLink, CustomerWarehouseLink.customer_id == Customer.id)
        .where(func.upper(CustomerWarehouseLink.warehouse_code) == code).order_by(Customer.name)).all()]
    return {"warehouse": {"code": code, "name": wh.name, "zone": wh.zone, "biz_line": wh.biz_line, "status": wh.status or "active",
                          "wms_mode": wh.wms_mode or "none", "wms_mode_label": WMS_MODE_LABELS.get(wh.wms_mode or "none")},
            "customers": customers, "wms": wms,
            "jobs": {"wms_open": len(wms_jobs), "hr_open": len(hr_jobs),
                     "wms": [job_row(j, False) for j in wms_jobs[:OVERVIEW_LIST_LIMIT]],
                     "hr": [job_row(j, True) for j in hr_jobs[:OVERVIEW_LIST_LIMIT]]},
            "people": {"today": len(set(shown(home_ids)) | set(shown(placed_map))),
                       "placed_today": sorted(placed_rows, key=by_emp_no), "home": sorted(home_rows, key=by_emp_no),
                       "clocked_in_today": sorted(clocked_rows, key=by_emp_no),
                       "on_site_now": sum(1 for r in clocked_rows if r["on_site"])},
            "dispatch_path": f"/site-dispatch?warehouse={code}", "day": today.isoformat(),
            "generated_at": _utc(now.replace(microsecond=0))}


@router.get("/{wh_ref}/clock-qr")
def warehouse_clock_qr(wh_ref: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Return a printable non-secret QR; attendance still requires assignment and live GPS."""
    wh = _get_scoped_by_id_or_code(db, user, wh_ref)
    if wh is None:
        raise HTTPException(404, "Warehouse not found")
    if wh.latitude is None or wh.longitude is None:
        raise HTTPException(409, "请先根据仓库地址配置打卡坐标")
    import qrcode
    image = qrcode.make(f"YBHR_CLOCK:{wh.code.upper()}")
    output = BytesIO()
    image.save(output, format="PNG")
    return Response(content=output.getvalue(), media_type="image/png", headers={"Cache-Control": "private, no-store"})


@router.get("/{wh_ref}", response_model=WarehouseOut)
def get_warehouse(
    wh_ref: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Look up a warehouse by integer ID or warehouse code (e.g. 'UNA')."""
    wh = _get_scoped_by_id_or_code(db, user, wh_ref)
    if wh is None:
        raise HTTPException(404, "Warehouse not found")
    return _warehouse_out(wh, user, _derived(db, [wh], user))


@router.put("/{wh_ref}", response_model=WarehouseOut)
def update_warehouse(
    wh_ref: str,
    body: WarehouseUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Update a warehouse identified by integer ID or warehouse code."""
    if user.role != "admin":
        raise HTTPException(403, "Forbidden")
    wh = _get_by_id_or_code(db, wh_ref)
    if wh is None:
        raise HTTPException(404, "Warehouse not found")
    updates = body.model_dump(exclude_unset=True)
    if "wms_mode" in updates and updates["wms_mode"] is None:
        updates.pop("wms_mode")
    if "site_type" in updates and updates["site_type"] is None:
        updates.pop("site_type")
    if {"site_type", "zone", "wms_mode"} & set(updates):
        _check_site(db, updates, wh)
    mode_change = None
    if "wms_mode" in updates and updates["wms_mode"] != (wh.wms_mode or "none"):
        refuse_new_stock(updates["wms_mode"], wh.wms_mode)  # 0.10: changing to stock → 422; stock kept as it is passes
        mode_change = (wh.wms_mode or "none", updates["wms_mode"])
        if updates["wms_mode"] == "none" and db.scalar(select(WmsInstance.id).where(
                func.upper(WmsInstance.warehouse_code) == wh.code.upper(), WmsInstance.active.is_(True)).limit(1)) is not None:
            raise HTTPException(409, "这个仓的 WMS 还开着：请先点「停用 WMS」，再把模式改成「不用 WMS」")
    _validate_geofence(
        updates.get("latitude", wh.latitude),
        updates.get("longitude", wh.longitude),
        updates.get("clock_radius_m", wh.clock_radius_m),
    )
    changed_profiles = []
    try:
        for field in PROFILE_DEFAULTS:
            if field not in updates:
                continue
            settings = validate_profile(field, updates[field])
            updates[field] = make_versioned_profile(getattr(wh, field), field, settings, user.display_name)
            changed_profiles.append(field)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    for k, v in updates.items():
        setattr(wh, k, v)
    if changed_profiles:
        versions = [str(field) + " v" + str(updates[field]["version"]) for field in changed_profiles]
        db.add(AuditLog(username=user.username, user_display=user.display_name, action="profile_update",
                        target_table="warehouses", target_id=wh.code,
                        detail="Updated warehouse profiles: " + ", ".join(versions)))
    if mode_change:
        managed = db.scalar(select(WmsInstance.id).where(func.upper(WmsInstance.warehouse_code) == wh.code.upper(),
                                                         WmsInstance.active.is_(True), WmsInstance.deployment_id.is_not(None)).limit(1))
        db.add(AuditLog(username=user.username, user_display=user.display_name, action="warehouse_wms_mode",
                        target_table="warehouses", target_id=wh.code,
                        detail=f"WMS 模式 {mode_change[0]} → {mode_change[1]}" + ("（WMS 里要点「同步 WMS」才生效）" if managed else "")))
    db.commit()
    db.refresh(wh)
    return _warehouse_out(wh, user, _derived(db, [wh], user))


# ── 开通 / 同步 / 停用 WMS (docs/HR与WMS仓库打通方案.md 3.c; contract P1). Admin only. ──

def _admin_warehouse(db: Session, user: User, wh_ref: str) -> Warehouse:
    if user.role != "admin":
        raise HTTPException(403, "只有管理员可以开通、同步或停用 WMS")
    wh = _get_by_id_or_code(db, wh_ref)
    if wh is None:
        raise HTTPException(404, "Warehouse not found")
    return wh


@router.post("/{wh_ref}/wms/provision")
def provision_wms(wh_ref: str, body: Optional[wms_links.ProvisionIn] = None, request: Request = None,
                  user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """开通 WMS, or 同步 when it is open already: creates / updates the WMS warehouse (slug = code lower case) with this
    warehouse's name, code, mode, HR address and the SSO / push secrets, and only after the WMS accepted saves the same
    here. rotate=true changes both secrets on both sides at once; otherwise nothing rotates.
    0.10: a change to stock is refused (422) here too; a warehouse that already is stock keeps syncing and rotating."""
    wh = _admin_warehouse(db, user, wh_ref)
    body = body or wms_links.ProvisionIn()
    refuse_new_stock(body.wms_mode, wh.wms_mode)
    return wms_links.provision(db, request, user, wh, body)


@router.post("/{wh_ref}/wms/deactivate")
def deactivate_wms(wh_ref: str, body: Optional[wms_links.DeactivateIn] = None,
                   user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """停用 WMS: logins and sign-on into this warehouse's WMS end, its data is kept; 开通 again restores it."""
    return wms_links.deactivate(db, user, _admin_warehouse(db, user, wh_ref), body or wms_links.DeactivateIn())


@router.get("/{wh_ref}/wms")
def wms_status(wh_ref: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The warehouse's WMS: HR's instance(s) and, for HR 托管 ones, the WMS's own status (no secrets)."""
    return wms_links.instance_status(db, _admin_warehouse(db, user, wh_ref))
