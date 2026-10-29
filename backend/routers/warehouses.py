"""
渊博579 HR V7 — Warehouses Router
Supports lookup by both integer ID and warehouse code string.
"""
from __future__ import annotations
import math
import json
from io import BytesIO
from typing import Optional, Union
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from backend.models.audit_log import AuditLog
from backend.services.warehouse_profiles import PROFILE_DEFAULTS, make_versioned_profile, validate_profile
from sqlalchemy.orm import Session
from sqlalchemy import select
from backend.database import get_db
from backend.models.warehouse import Warehouse
from backend.models.employee import Employee
from backend.models.user import User
from backend.schemas.warehouse import WarehouseCreate, WarehouseUpdate, WarehouseOut
from backend.middleware.auth import get_current_user
from backend.services.access import effective_warehouse_codes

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


def _warehouse_out(warehouse: Warehouse, user: User) -> dict:
    data = {column.name: getattr(warehouse, column.name) for column in Warehouse.__table__.columns}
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
    return [_warehouse_out(warehouse, user) for warehouse in db.scalars(stmt).all()]


@router.post("", response_model=WarehouseOut, status_code=201)
def create_warehouse(
    body: WarehouseCreate,
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    if user.role != "admin":
        raise HTTPException(403, "Forbidden")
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
    db.commit()
    db.refresh(wh)
    return wh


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
    return _warehouse_out(wh, user)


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
    db.commit()
    db.refresh(wh)
    return wh
