"""Visual console support: the admin's module layout (应用中心, drag & drop) and the
location map (库位架构图) with stock per bin."""
from __future__ import annotations

import json

from fastapi import APIRouter, Body, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from main import InventoryLot, User, WarehouseLocation, current_user, db_session, require_roles
from ext.common import bad
from ext.models import UiLayout

router = APIRouter(prefix="/api/v2", tags=["wms visual console"])

LAYOUT_KEYS = ("console", "floor", "sla")  # floor: {block: {x, y}} positions on the floor plan; sla: {lane: minutes}


@router.get("/ui-layout/{key}")
def get_layout(key: str, user: User = Depends(current_user), db: Session = Depends(db_session)):
    """Shared layout for this warehouse; null = built-in default."""
    if key not in LAYOUT_KEYS:
        bad(404, "Unknown layout")
    row = db.scalar(select(UiLayout).where(UiLayout.tenant_id == user.tenant_id, UiLayout.key == key))
    return {"layout": json.loads(row.value_json) if row else None, "updated_by": row.updated_by if row else None}


@router.put("/ui-layout/{key}")
def save_layout(key: str, body: dict = Body(...), user: User = Depends(require_roles("admin")),
                db: Session = Depends(db_session)):
    """Admin arranges the modules for everyone in the warehouse; {"layout": null} restores the default."""
    if key not in LAYOUT_KEYS:
        bad(404, "Unknown layout")
    layout = body.get("layout")
    row = db.scalar(select(UiLayout).where(UiLayout.tenant_id == user.tenant_id, UiLayout.key == key))
    if layout is None:
        if row:
            db.delete(row)
        db.commit()
        return {"layout": None, "updated_by": None}
    if key == "sla":
        from ext.livework import SLA_DEFAULTS
        if not isinstance(layout, dict):
            bad(400, "时效设置无效")
        clean = {}
        for lane, minutes in layout.items():
            if lane not in SLA_DEFAULTS or not isinstance(minutes, (int, float)) or not 5 <= minutes <= 7 * 24 * 60:
                bad(400, f"时效 {lane} 须为 5–10080 分钟")
            clean[lane] = int(minutes)
        return _store(db, user, key, row, clean)
    if key == "floor":
        if not isinstance(layout, dict) or len(layout) > 2000:
            bad(400, "平面图布局无效")
        clean = {}
        for block, pos in layout.items():
            try:
                x, y = float(pos["x"]), float(pos["y"])
            except (TypeError, KeyError, ValueError):
                bad(400, "平面图坐标无效")
            if not isinstance(block, str) or len(block) > 80 or not (0 <= x <= 5000 and 0 <= y <= 5000):
                bad(400, "平面图坐标无效")
            clean[block] = {"x": round(x), "y": round(y)}
        return _store(db, user, key, row, clean)
    if not isinstance(layout, list) or not 1 <= len(layout) <= 20:
        bad(400, "布局须为 1–20 个分组")
    seen, clean = set(), []
    for group in layout:
        name = str(group.get("group") or "").strip() if isinstance(group, dict) else ""
        items = group.get("items") if isinstance(group, dict) else None
        if not 1 <= len(name) <= 20 or not isinstance(items, list):
            bad(400, "每个分组需要 1–20 字的名称和功能列表")
        for item in items:
            if not isinstance(item, str) or not item or len(item) > 40 or item in seen:
                bad(400, "功能键无效或重复")
            seen.add(item)
        clean.append({"group": name, "items": items})
    return _store(db, user, key, row, clean)


def _store(db: Session, user: User, key: str, row, value) -> dict:
    if row is None:
        row = UiLayout(tenant_id=user.tenant_id, key=key)
        db.add(row)
    row.value_json, row.updated_by = json.dumps(value, ensure_ascii=False), user.display_name or user.username
    db.commit()
    return {"layout": value, "updated_by": row.updated_by}


@router.get("/location-map")
def location_map(user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    """Every bin with its stock, for the rack map: units, reserved, SKU count and held units."""
    stock = {loc_id: (int(qty or 0), int(res or 0), int(skus or 0), int(held or 0)) for loc_id, qty, res, skus, held in db.execute(
        select(InventoryLot.location_id, func.sum(InventoryLot.quantity), func.sum(InventoryLot.reserved_qty),
               func.count(func.distinct(InventoryLot.sku_id)),
               func.sum(InventoryLot.quantity).filter(InventoryLot.stock_status != "available"))
        .where(InventoryLot.tenant_id == user.tenant_id, InventoryLot.quantity > 0)
        .group_by(InventoryLot.location_id)).all()}
    rows = db.scalars(select(WarehouseLocation).where(WarehouseLocation.tenant_id == user.tenant_id)
                      .order_by(WarehouseLocation.code)).all()
    return [{"id": x.id, "code": x.code, "zone_type": x.zone_type, "capacity": x.capacity_units, "active": x.active,
             "frozen": bool(getattr(x, "frozen", False)), "qty": stock.get(x.id, (0, 0, 0, 0))[0],
             "reserved": stock.get(x.id, (0, 0, 0, 0))[1], "skus": stock.get(x.id, (0, 0, 0, 0))[2],
             "held": stock.get(x.id, (0, 0, 0, 0))[3]} for x in rows]
