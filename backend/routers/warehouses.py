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

WAREHOUSE_READ_ROLES = {"admin", "hr", "fin", "mgr", "wh", "sup", "worker",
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
    _validate_geofence(body.latitude, body.longitude, body.clock_radius_m)
    values = body.model_dump()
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
    mode_change = None
    if "wms_mode" in updates and updates["wms_mode"] != (wh.wms_mode or "none"):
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
    here. rotate=true changes both secrets on both sides at once; otherwise nothing rotates."""
    return wms_links.provision(db, request, user, _admin_warehouse(db, user, wh_ref), body or wms_links.ProvisionIn())


@router.post("/{wh_ref}/wms/deactivate")
def deactivate_wms(wh_ref: str, body: Optional[wms_links.DeactivateIn] = None,
                   user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """停用 WMS: logins and sign-on into this warehouse's WMS end, its data is kept; 开通 again restores it."""
    return wms_links.deactivate(db, user, _admin_warehouse(db, user, wh_ref), body or wms_links.DeactivateIn())


@router.get("/{wh_ref}/wms")
def wms_status(wh_ref: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The warehouse's WMS: HR's instance(s) and, for HR 托管 ones, the WMS's own status (no secrets)."""
    return wms_links.instance_status(db, _admin_warehouse(db, user, wh_ref))
