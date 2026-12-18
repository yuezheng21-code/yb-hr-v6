"""Outbound for every order type: B2C one-piece dropshipping (一件代发), B2B / FBA / WFS / TEMU
transfers, self pickup — order intake, release checks, scan-verified picking with short-pick
handling, pack check (复核), packages & labels, carrier handover (交接), intercept / cancel.

Error-proofing:
· addresses are checked per country (postcode pattern, mandatory fields) before release
· release is blocked for intercepted orders, frozen clients and clients without balance/credit
· parcels heavier than the carrier channel allows are stopped before picking
· picking requires scanning the allocated bin and product; a wrong bin/product is refused
· a short pick reallocates from other bins (FEFO) or puts the order on exception and opens a
  count of the bin; the order never continues with missing units
· pack check scans every unit: wrong or surplus products are refused, the parcel can only be
  closed when every line is complete
· parcel weight is compared with the product master; a deviation stops the parcel
· tracking numbers are unique; a parcel can be on one manifest only; carrier must match
· intercept requests are checked at release, pick, pack and handover
"""
from __future__ import annotations

import base64
import re
import uuid
from datetime import datetime, time, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import main
from main import (SKU, InventoryLot, OMSOrder, OMSOrderLine, OrderServiceProfile, PickAllocation, PickWave,
                  ShipmentRecord, User, WarehouseLocation, current_user, db_session, require_roles, utcnow, zpl_safe)
from ext.common import (as_dict, available_lots, bad, balance_ok, charge, client_scope, get_client,
                        ledger, new_no, raise_exception, resolve_exceptions, resolve_sku)
from ext.models import CarrierChannel, CountLine, CountTask, Manifest, Package, PackScan, ShortPick

router = APIRouter(prefix="/api/v2", tags=["wms outbound"])

ORDER_TYPES = {"b2c", "b2b", "fba", "wfs", "temu", "transfer", "self_pickup"}
PLATFORM_TYPES = {"fba", "wfs", "temu"}
WAREHOUSE_TZ = ZoneInfo("Europe/Berlin")
WEIGHT_TOLERANCE_PCT = 15
WEIGHT_TOLERANCE_G = 150
# 0.10 「待面单」: a parcel packed without the warehouse's label (打包后出单 is the normal flow outside own stock)
AWAITING_LABEL = "awaiting_label"
AWAITING_LABEL_PREFIX = "#AWAIT-"
LABEL_STATES = {"label_ready": "面单已就绪", "tracking_only": "已扫运单号（面单不在本系统）", AWAITING_LABEL: "待面单"}


def awaiting(pkg: "Package") -> bool:
    return pkg.status == AWAITING_LABEL


POSTCODE_PATTERNS = {
    "DE": r"^\d{5}$", "AT": r"^\d{4}$", "CH": r"^\d{4}$", "FR": r"^\d{5}$", "IT": r"^\d{5}$", "ES": r"^\d{5}$",
    "NL": r"^\d{4}\s?[A-Z]{2}$", "BE": r"^\d{4}$", "PL": r"^\d{2}-\d{3}$", "CZ": r"^\d{3}\s?\d{2}$",
    "DK": r"^\d{4}$", "SE": r"^\d{3}\s?\d{2}$", "LU": r"^\d{4}$", "PT": r"^\d{4}-\d{3}$", "IE": r"^[A-Z0-9]{3}\s?[A-Z0-9]{4}$",
    "GB": r"^[A-Z]{1,2}\d[A-Z\d]?\s?\d[A-Z]{2}$", "US": r"^\d{5}(-\d{4})?$", "CA": r"^[A-Z]\d[A-Z]\s?\d[A-Z]\d$",
}


def address_problems(order: OMSOrder) -> list[str]:
    problems = []
    if order.order_type == "self_pickup":
        return problems
    if not (order.ship_to_name or "").strip():
        problems.append("recipient name missing")
    if order.order_type in PLATFORM_TYPES:
        if not (order.platform_shipment_id or "").strip():
            problems.append(f"{order.order_type.upper()} shipment ID missing")
        return problems
    for field, label in (("ship_to_street", "street"), ("ship_to_city", "city"), ("ship_to_zip", "postcode")):
        if not (getattr(order, field) or "").strip():
            problems.append(f"{label} missing")
    pattern = POSTCODE_PATTERNS.get((order.ship_to_country or "").upper())
    if pattern and order.ship_to_zip and not re.match(pattern, order.ship_to_zip.strip().upper()):
        problems.append(f"postcode {order.ship_to_zip} is not valid for {order.ship_to_country}")
    if order.ship_to_street and not re.search(r"\d", order.ship_to_street) and order.ship_to_country in {"DE", "AT", "NL", "BE", "CH"}:
        problems.append("house number missing in street")
    return problems


def expected_weight(db: Session, order: OMSOrder) -> int:
    total = 0
    for line in db.scalars(select(OMSOrderLine).where(OMSOrderLine.order_id == order.id)).all():
        sku = db.get(SKU, line.sku_id)
        total += (sku.weight_g or 0) * line.quantity if sku else 0
    return total


# 0.7 / C§5.5: the end customer's phone and e-mail are never shown to a worker (the label carries what the carrier needs)
WORKER_HIDDEN_ORDER_FIELDS = ("ship_to_phone", "ship_to_email")


def order_view(db: Session, order: OMSOrder, viewer: Optional[User] = None) -> dict:
    d = main.order_dict(order, db)
    hidden = WORKER_HIDDEN_ORDER_FIELDS if viewer is not None and viewer.role == "worker" else ()
    for key in ("order_type", "ship_to_street", "ship_to_city", "ship_to_zip", "ship_to_state", "ship_to_phone",
                "ship_to_email", "carrier_channel", "platform_shipment_id", "priority", "intercept_status",
                "hold_reason", "cancel_reason", "expected_weight_g", "actual_weight_g", "box_count"):
        if key not in hidden:
            d[key] = getattr(order, key)
    for key in ("cutoff_at", "packed_at", "shipped_at"):
        value = getattr(order, key)
        d[key] = value.isoformat() if value else None
    lines = db.scalars(select(OMSOrderLine).where(OMSOrderLine.order_id == order.id)).all()
    d["lines"] = [{"id": x.id, "sku": x.sku, "quantity": x.quantity, "picked_qty": x.picked_qty,
                   "packed_qty": x.packed_qty} for x in lines]
    labelled = labelled_tracking_nos(db, order.id)
    d["packages"] = [package_view(p, labelled) for p in db.scalars(select(Package).where(Package.order_id == order.id)).all()]
    d["address_problems"] = address_problems(order)
    return d


def labelled_tracking_nos(db: Session, order_id: str) -> set[str]:
    """Tracking numbers of the order that have a stored label (what GET /packages/{id}/label would print)."""
    return set(db.scalars(select(ShipmentRecord.tracking_no).where(ShipmentRecord.order_id == order_id,
                                                                   ShipmentRecord.tracking_no != "",
                                                                   ShipmentRecord.label_content != "")).all())


def package_view(pkg: Package, labelled: Optional[set] = None) -> dict:
    """A parcel; one 待面单 (0.10) shows no tracking number (its key is internal) and label_status 「待面单」.
    has_label: a label is stored for it (the console / PDA print only then). labelled: labelled_tracking_nos of the order
    (looked up when not given)."""
    d = as_dict(pkg)
    d["awaiting_label"] = awaiting(pkg)
    d["label_status"] = LABEL_STATES[AWAITING_LABEL] if awaiting(pkg) else ""
    if labelled is None:
        from sqlalchemy.orm import object_session
        session = object_session(pkg)
        labelled = labelled_tracking_nos(session, pkg.order_id) if session is not None else set()
    d["has_label"] = not awaiting(pkg) and pkg.status != "voided" and pkg.tracking_no in labelled
    if awaiting(pkg):
        d["tracking_no"] = ""
    return d


def _order(db: Session, user: User, order_id: str, *, lock: bool = False) -> OMSOrder:
    stmt = select(OMSOrder).where(OMSOrder.id == order_id, OMSOrder.tenant_id == user.tenant_id)
    if lock:
        stmt = stmt.with_for_update()
    order = db.scalar(stmt)
    if order is None or (user.role == "client" and order.client_code != user.client_code):
        bad(404, "Order not found")
    return order


# ── Intake ───────────────────────────────────────────────────────────────────

class OrderLineIn(BaseModel):
    sku: str = Field(min_length=1, max_length=160)
    quantity: int = Field(gt=0, le=100000)


class OrderIn(BaseModel):
    external_ref: str = Field(min_length=1, max_length=160)
    client_code: str = Field(default="", max_length=100)
    order_type: str = "b2c"
    channel: str = Field(default="manual", max_length=40)
    carrier_channel: str = Field(default="", max_length=60)
    ship_to_name: str = Field(default="", max_length=160)
    ship_to_street: str = Field(default="", max_length=240)
    ship_to_city: str = Field(default="", max_length=120)
    ship_to_zip: str = Field(default="", max_length=20)
    ship_to_state: str = Field(default="", max_length=80)
    ship_to_country: str = Field(default="DE", min_length=2, max_length=2)
    ship_to_phone: str = Field(default="", max_length=40)
    ship_to_email: str = Field(default="", max_length=160)
    platform_shipment_id: str = Field(default="", max_length=120)
    priority: int = Field(default=50, ge=1, le=100)
    notes: str = Field(default="", max_length=1000)
    lines: list[OrderLineIn] = Field(min_length=1, max_length=500)

    @field_validator("order_type")
    @classmethod
    def _type(cls, v):
        if v not in ORDER_TYPES:
            raise ValueError(f"order_type must be one of {', '.join(sorted(ORDER_TYPES))}")
        return v


def _channel(db: Session, tenant_id: str, code: str) -> Optional[CarrierChannel]:
    if not code:
        return None
    row = db.scalar(select(CarrierChannel).where(CarrierChannel.tenant_id == tenant_id, CarrierChannel.code == code))
    if row is None or not row.active:
        bad(422, f"Carrier channel {code} does not exist or is inactive")
    return row


def _cutoff(channel: Optional[CarrierChannel], now: Optional[datetime] = None) -> Optional[datetime]:
    """The carrier cutoff an order has to ship by: today's, or the next one once today's has passed — always on a
    working day (Mon–Fri): orders on Saturday / Sunday are due at Monday's cutoff."""
    if channel is None:
        return None
    now = (now or datetime.now(WAREHOUSE_TZ)).astimezone(WAREHOUSE_TZ)
    h, m = (int(x) for x in channel.cutoff_time.split(":"))
    day = now.date()
    if now > datetime.combine(day, time(h, m), WAREHOUSE_TZ):
        day += timedelta(days=1)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return datetime.combine(day, time(h, m), WAREHOUSE_TZ)


@router.post("/orders", status_code=201)
def create_order(body: OrderIn, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    code = client_scope(user, body.client_code)
    if not code:
        bad(422, "client_code is required")
    client = get_client(db, user.tenant_id, code)
    if client.status != "active" and main.own_stock_enabled(db, user.tenant_id):  # 0.10: seller freeze is own-stock only
        bad(409, f"Client {code} is frozen")
    existing = db.scalar(select(OMSOrder).where(OMSOrder.tenant_id == user.tenant_id, OMSOrder.external_ref == body.external_ref))
    if existing:
        if existing.client_code != code:
            bad(409, "Order reference is already used")
        return {**order_view(db, existing, user), "duplicate": True}
    channel = _channel(db, user.tenant_id, body.carrier_channel)
    if channel and channel.countries and body.ship_to_country.upper() not in {c.strip() for c in channel.countries.split(",")}:
        bad(422, f"Channel {channel.code} does not deliver to {body.ship_to_country.upper()}")
    merged: dict[str, list] = {}
    for line in body.lines:
        sku = resolve_sku(db, user.tenant_id, line.sku, code)
        if sku.client_code != code:
            bad(403, f"SKU {sku.sku} belongs to another client")
        merged.setdefault(sku.id, [sku, 0])[1] += line.quantity
    order = OMSOrder(tenant_id=user.tenant_id, external_ref=body.external_ref, client_code=code, channel=body.channel,
        order_type=body.order_type, carrier_channel=body.carrier_channel, ship_to_name=body.ship_to_name.strip(),
        ship_to_street=body.ship_to_street.strip(), ship_to_city=body.ship_to_city.strip(),
        ship_to_zip=body.ship_to_zip.strip().upper(), ship_to_state=body.ship_to_state.strip(),
        ship_to_country=body.ship_to_country.upper(), ship_to_phone=body.ship_to_phone.strip(),
        ship_to_email=body.ship_to_email.strip(), platform_shipment_id=body.platform_shipment_id.strip(),
        priority=body.priority, cutoff_at=_cutoff(channel), status="pending_review")
    db.add(order)
    db.flush()
    for sku, qty in merged.values():
        db.add(OMSOrderLine(order_id=order.id, sku_id=sku.id, sku=sku.sku, quantity=qty))
    db.add(OrderServiceProfile(order_id=order.id, platform_service=body.order_type.upper(),
        operation_type="b2b_transfer" if body.order_type != "b2c" else "parcel_outbound",
        fulfillment_mode="warehouse", service_notes=body.notes))
    db.flush()
    order.expected_weight_g = expected_weight(db, order)
    _emit(db, order, "order.created")
    db.commit()
    return {**order_view(db, order, user), "duplicate": False}


class OrderBatchIn(BaseModel):
    orders: list[OrderIn] = Field(min_length=1, max_length=1000)


@router.post("/orders/batch")
def create_orders_batch(body: OrderBatchIn, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    """Bulk import (e.g. CSV converted in the portal); each order succeeds or fails on its own."""
    results = []
    for item in body.orders:
        try:
            out = create_order(item, user, db)
            results.append({"external_ref": item.external_ref, "ok": True, "duplicate": out["duplicate"], "id": out["id"]})
        except Exception as exc:  # noqa: BLE001 - report the row and continue
            db.rollback()
            detail = getattr(exc, "detail", str(exc))
            results.append({"external_ref": item.external_ref, "ok": False, "error": str(detail)})
    return {"created": sum(r["ok"] and not r.get("duplicate") for r in results),
            "failed": sum(not r["ok"] for r in results), "results": results}


def _order_dimensions():
    fields = {
        "order_type": OMSOrder.order_type,
        "sales_channel": OMSOrder.channel,
        "platform_service": func.coalesce(OrderServiceProfile.platform_service, "standard"),
        "carrier_channel": OMSOrder.carrier_channel,
        "fulfillment_mode": func.coalesce(OrderServiceProfile.fulfillment_mode, "warehouse"),
        "operation_type": func.coalesce(OrderServiceProfile.operation_type, "parcel_outbound"),
        "label_mode": func.coalesce(CarrierChannel.label_mode, ""),
    }
    return fields


def _order_scope(user, client_code, dimensions=False):
    code = client_scope(user, client_code)
    stmt = select(OMSOrder).where(OMSOrder.tenant_id == user.tenant_id)
    if code or user.role == "client":
        stmt = stmt.where(OMSOrder.client_code == code)
    if dimensions:
        stmt = stmt.outerjoin(OrderServiceProfile, OrderServiceProfile.order_id == OMSOrder.id)
        stmt = stmt.outerjoin(CarrierChannel, (CarrierChannel.tenant_id == OMSOrder.tenant_id)
                              & (CarrierChannel.code == OMSOrder.carrier_channel) & (OMSOrder.carrier_channel != ""))
    return stmt


@router.get("/order-facets")
def order_facets(client_code: str = "", user: User = Depends(current_user), db: Session = Depends(db_session)):
    """Only combinations in the caller's own orders, independent of the order list's row limit."""
    fields = _order_dimensions()
    stmt = _order_scope(user, client_code, True).with_only_columns(
        *(column.label(key) for key, column in fields.items())).distinct()
    return {"rows": [dict(row) for row in db.execute(stmt).mappings()]}


@router.get("/orders")
def list_orders(status: str = "", order_type: str = "", q: str = "", client_code: str = "",
                user: User = Depends(current_user), db: Session = Depends(db_session),
                sales_channel: str = "", platform_service: str = "", carrier_channel: str = "",
                fulfillment_mode: str = "", operation_type: str = "", label_mode: str = "",
                unassigned_carrier: bool = False):
    filters = dict(order_type=order_type, sales_channel=sales_channel, platform_service=platform_service,
                   carrier_channel=carrier_channel, fulfillment_mode=fulfillment_mode,
                   operation_type=operation_type, label_mode=label_mode)
    stmt = _order_scope(user, client_code, bool(platform_service or fulfillment_mode or operation_type or label_mode))
    if status:
        stmt = stmt.where(OMSOrder.status == status)
    if unassigned_carrier:
        stmt = stmt.where(OMSOrder.carrier_channel == "")
    for key, field in _order_dimensions().items():
        if filters[key]:
            stmt = stmt.where(field == filters[key])
    if q:
        stmt = stmt.where(OMSOrder.external_ref.ilike(f"%{q}%") | OMSOrder.tracking_no.ilike(f"%{q}%")
                          | OMSOrder.ship_to_name.ilike(f"%{q}%"))
    rows = db.scalars(stmt.order_by(OMSOrder.priority.desc(), OMSOrder.created_at.desc()).limit(1000)).all()
    return [order_view(db, x, user) for x in rows]


@router.get("/orders/{order_id}")
def get_order(order_id: str, user: User = Depends(current_user), db: Session = Depends(db_session)):
    order = _order(db, user, order_id)
    d = order_view(db, order, user)
    allocations = db.scalars(select(PickAllocation).where(PickAllocation.order_id == order.id)).all()
    d["allocations"] = [{"id": a.id, "location": db.get(WarehouseLocation, a.location_id).code,
                         "lot_code": db.get(InventoryLot, a.lot_id).lot_code, "quantity": a.quantity,
                         "picked_qty": a.picked_qty} for a in allocations] if user.role != "client" else []
    return d


class AddressIn(BaseModel):
    ship_to_name: Optional[str] = Field(default=None, max_length=160)
    ship_to_street: Optional[str] = Field(default=None, max_length=240)
    ship_to_city: Optional[str] = Field(default=None, max_length=120)
    ship_to_zip: Optional[str] = Field(default=None, max_length=20)
    ship_to_state: Optional[str] = Field(default=None, max_length=80)
    ship_to_country: Optional[str] = Field(default=None, min_length=2, max_length=2)
    ship_to_phone: Optional[str] = Field(default=None, max_length=40)
    carrier_channel: Optional[str] = Field(default=None, max_length=60)
    platform_shipment_id: Optional[str] = Field(default=None, max_length=120)


@router.put("/orders/{order_id}/address")
def update_address(order_id: str, body: AddressIn, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    order = _order(db, user, order_id, lock=True)
    if order.status not in {"pending_review", "on_hold", "awaiting_replenishment"}:
        bad(409, "The order is already in the warehouse process; ask the warehouse to intercept instead")
    for key, value in body.model_dump(exclude_unset=True).items():
        if key == "carrier_channel":
            channel = _channel(db, user.tenant_id, value)
            order.cutoff_at = _cutoff(channel)
        setattr(order, key, value.upper() if key in {"ship_to_country", "ship_to_zip"} and value else value)
    if order.status == "on_hold" and order.hold_reason.startswith("address"):
        order.status, order.hold_reason = "pending_review", ""
    db.commit()
    return order_view(db, order, user)


# ── Release ──────────────────────────────────────────────────────────────────

def _emit(db: Session, order: OMSOrder, event: str, **extra) -> None:
    from ext.openapi import emit
    emit(db, order.tenant_id, order.client_code, event, {"order_ref": order.external_ref, "status": order.status,
         "platform_order_id": order.platform_order_id or "", **extra})


def _hold(db: Session, order: OMSOrder, category: str, reason: str, needs_client: bool = True) -> dict:
    order.status, order.hold_reason = "on_hold", reason[:240]
    _emit(db, order, "order.on_hold", reason=reason)
    raise_exception(db, order.tenant_id, category, f"{order.external_ref}: {reason}", dedupe_key=f"{category}:{order.id}",
        ref_type="order", ref_id=order.id, ref_no=order.external_ref, client_code=order.client_code,
        needs_client=needs_client)
    db.commit()
    return {"released": False, "status": "on_hold", "reason": reason}


@router.post("/orders/{order_id}/release")
def release_order(order_id: str, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    order = _order(db, user, order_id, lock=True)
    if order.status not in {"pending_review", "on_hold", "awaiting_replenishment"}:
        bad(409, f"Order is {order.status}; only unreleased orders can be released")
    if order.intercept_status != "none":
        bad(409, "Client asked to intercept this order")
    problems = address_problems(order)
    if problems:
        return {**_hold(db, order, "order_address", "address: " + "; ".join(problems)), "order": order_view(db, order, user)}
    ok, reason = balance_ok(db, user.tenant_id, order.client_code)
    if not ok:
        return {**_hold(db, order, "client_balance", reason), "order": order_view(db, order, user)}
    channel = _channel(db, user.tenant_id, order.carrier_channel) if order.carrier_channel else None
    order.expected_weight_g = expected_weight(db, order)
    if channel and order.order_type == "b2c" and order.expected_weight_g > channel.max_weight_g:
        return {**_hold(db, order, "order_overweight",
                        f"weight {order.expected_weight_g} g exceeds channel {channel.code} limit {channel.max_weight_g} g; split or change channel"),
                "order": order_view(db, order, user)}
    # Total stock check (any zone) before the pick-zone check, so a true stock-out reaches the client.
    shortages = []
    for line in db.scalars(select(OMSOrderLine).where(OMSOrderLine.order_id == order.id)).all():
        sellable = sum(x.quantity - x.reserved_qty for x in available_lots(db, user.tenant_id, line.sku_id,
                       zones={"storage", "pick"}))
        if sellable < line.quantity:
            shortages.append(f"{line.sku} {sellable}/{line.quantity}")
    if shortages:
        return {**_hold(db, order, "order_out_of_stock", "out of stock: " + ", ".join(shortages)), "order": order_view(db, order, user)}
    order.status, order.hold_reason = "pending_review", ""
    db.flush()
    result = main.release_oms_order(order.id, user, db)
    resolve_exceptions(db, user.tenant_id, "order", order.id, "released", user.id)
    _emit(db, order, "order.released")
    db.commit()
    return {"released": result["status"] == "ready_to_wave", "status": result["status"],
            "shortages": result.get("shortages", []), "order": order_view(db, order, user)}


# ── Picking with scan verification and short pick ────────────────────────────

class ScanPickIn(BaseModel):
    event_id: str = Field(min_length=4, max_length=160)
    allocation_id: str
    location_code: str = Field(min_length=1, max_length=80)
    sku: str = Field(min_length=1, max_length=160)
    quantity: int = Field(gt=0, le=100000)


@router.post("/waves/{wave_id}/scan-pick")
def scan_pick(wave_id: str, body: ScanPickIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    allocation = db.scalar(select(PickAllocation).where(PickAllocation.id == body.allocation_id, PickAllocation.wave_id == wave_id))
    if allocation is None:
        bad(404, "Pick line not found in this wave")
    loc = db.get(WarehouseLocation, allocation.location_id)
    if loc.code.upper() != body.location_code.strip().upper():
        bad(409, f"Wrong bin: scanned {body.location_code}, pick from {loc.code}")
    line = db.get(OMSOrderLine, allocation.order_line_id)
    sku = resolve_sku(db, user.tenant_id, body.sku)
    if sku.id != line.sku_id:
        bad(409, f"Wrong product: scanned {sku.sku}, pick {line.sku}")
    order = db.get(OMSOrder, allocation.order_id)
    if order.intercept_status != "none" or order.status == "cancelled":
        bad(409, f"Order {order.external_ref} was intercepted/cancelled: put the goods back to {loc.code}")
    return main.confirm_pick(wave_id, main.PickIn(allocation_id=body.allocation_id, quantity=body.quantity,
                                                  event_id=body.event_id), user, db)


class ShortPickIn(BaseModel):
    allocation_id: str
    location_code: str = Field(min_length=1, max_length=80)
    found_qty: int = Field(ge=0, le=100000)  # what is physically in the bin for this pick


@router.post("/waves/{wave_id}/short-pick")
def short_pick(wave_id: str, body: ShortPickIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    allocation = db.scalar(select(PickAllocation).where(PickAllocation.id == body.allocation_id,
        PickAllocation.wave_id == wave_id).with_for_update())
    if allocation is None:
        bad(404, "Pick line not found in this wave")
    loc = db.get(WarehouseLocation, allocation.location_id)
    if loc.code.upper() != body.location_code.strip().upper():
        bad(409, f"Report the shortage at the allocated bin {loc.code}")
    open_qty = allocation.quantity - allocation.picked_qty
    if body.found_qty >= open_qty:
        bad(422, "Found quantity covers the pick; pick it normally")
    short = open_qty - body.found_qty
    lot = db.get(InventoryLot, allocation.lot_id)
    # Release the reservation for the missing units and take them out of available stock pending a count.
    db.execute(update(InventoryLot).where(InventoryLot.id == lot.id).values(reserved_qty=InventoryLot.reserved_qty - short))
    allocation.quantity -= short
    line = db.get(OMSOrderLine, allocation.order_line_id)
    order = db.get(OMSOrder, allocation.order_id)
    sku = db.get(SKU, line.sku_id)
    db.flush()
    # Try to cover the shortage from other pick bins (FEFO).
    reallocated = 0
    for other in available_lots(db, user.tenant_id, line.sku_id, zones={"pick"}, lock=True):
        if other.id == lot.id:
            continue
        take = min(short - reallocated, other.quantity - other.reserved_qty)
        if take <= 0:
            continue
        other.reserved_qty += take
        db.add(PickAllocation(wave_id=wave_id, order_id=order.id, order_line_id=line.id, lot_id=other.id,
                              location_id=other.location_id, quantity=take))
        reallocated += take
        if reallocated == short:
            break
    db.add(ShortPick(tenant_id=user.tenant_id, allocation_id=allocation.id, order_id=order.id, short_qty=short,
                     reallocated_qty=reallocated, location_code=loc.code, actor_id=user.id))
    # The bin is suspected wrong: freeze nothing, but open a blind count of it.
    task = CountTask(tenant_id=user.tenant_id, count_no=new_no("CNT"), blind=True, reason=f"short pick {order.external_ref}",
                     created_by=user.id)
    db.add(task)
    db.flush()
    db.add(CountLine(task_id=task.id, location_id=loc.id, sku_id=sku.id, book_qty=lot.quantity))
    raise_exception(db, user.tenant_id, "short_pick", f"{order.external_ref} {sku.sku}: {short} missing at {loc.code}"
                    + (f", {reallocated} reallocated" if reallocated else ""), dedupe_key=f"short-pick:{allocation.id}:{short}",
                    ref_type="order", ref_id=order.id, ref_no=order.external_ref, client_code=order.client_code,
                    severity="critical" if reallocated < short else "warning")
    if reallocated < short:
        order.status, order.hold_reason = "short_pick", f"{sku.sku}: {short - reallocated} units missing"
    db.flush()
    refresh_wave(db, wave_id)
    db.commit()
    return {"short_qty": short, "reallocated_qty": reallocated, "count_task": task.count_no,
            "order_status": order.status, "wave": main.wave_dict(db.get(PickWave, wave_id), db)}


def refresh_wave(db: Session, wave_id: str) -> None:
    """Re-evaluate a wave after allocations changed outside a pick confirmation."""
    wave = db.get(PickWave, wave_id)
    allocations = db.scalars(select(PickAllocation).where(PickAllocation.wave_id == wave_id)).all()
    if wave and allocations and all(x.picked_qty == x.quantity for x in allocations):
        wave.status = "picked"
    elif wave and wave.status == "picked":
        wave.status = "picking"
    for order in db.scalars(select(OMSOrder).where(OMSOrder.wave_id == wave_id)).all():
        lines = db.scalars(select(OMSOrderLine).where(OMSOrderLine.order_id == order.id)).all()
        if order.status == "picking" and all(line.picked_qty >= line.quantity for line in lines):
            order.status = "picked"


@router.post("/orders/{order_id}/reallocate")
def reallocate(order_id: str, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    """After replenishment, allocate the missing units of a short-picked order in its wave."""
    order = _order(db, user, order_id, lock=True)
    if order.status != "short_pick" or not order.wave_id:
        bad(409, "Only short-picked orders can be reallocated")
    missing_total = 0
    for line in db.scalars(select(OMSOrderLine).where(OMSOrderLine.order_id == order.id)).all():
        allocated = sum(a.quantity for a in db.scalars(select(PickAllocation).where(PickAllocation.order_line_id == line.id)).all())
        missing = line.quantity - allocated
        for lot in available_lots(db, user.tenant_id, line.sku_id, zones={"pick"}, lock=True):
            if missing <= 0:
                break
            take = min(missing, lot.quantity - lot.reserved_qty)
            lot.reserved_qty += take
            db.add(PickAllocation(wave_id=order.wave_id, order_id=order.id, order_line_id=line.id, lot_id=lot.id,
                                  location_id=lot.location_id, quantity=take))
            missing -= take
        missing_total += max(0, missing)
    if missing_total:
        db.rollback()
        bad(409, f"Still {missing_total} units short in the pick zone; replenish first")
    order.status, order.hold_reason = "picking", ""
    wave = db.get(PickWave, order.wave_id)
    wave.status = "picking"
    resolve_exceptions(db, user.tenant_id, "order", order.id, "reallocated", user.id)
    db.commit()
    return order_view(db, order, user)


# ── Pack check (复核打包) ─────────────────────────────────────────────────────

class PackScanIn(BaseModel):
    event_id: str = Field(min_length=4, max_length=160)
    sku: str = Field(min_length=1, max_length=160)
    quantity: int = Field(default=1, gt=0, le=10000)


def _check_not_intercepted(db: Session, order: OMSOrder) -> None:
    if order.intercept_status != "none" or order.status == "cancelled":
        raise_exception(db, order.tenant_id, "intercept_hit", f"{order.external_ref}: intercepted order reached packing",
                        dedupe_key=f"intercept-hit:{order.id}", ref_type="order", ref_id=order.id,
                        ref_no=order.external_ref, client_code=order.client_code, severity="critical")
        db.commit()
        bad(409, f"STOP: order {order.external_ref} is intercepted/cancelled – do not pack, return goods to stock")


@router.get("/pack/order/{code}")
def pack_lookup(code: str, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    """PDA/packing table: scan the order number, tracking number or wave tote label."""
    code = code.strip()
    order = db.scalar(select(OMSOrder).where(OMSOrder.tenant_id == user.tenant_id,
        (OMSOrder.external_ref == code) | (OMSOrder.tracking_no == code)))
    if order is None:
        pkg = db.scalar(select(Package).where(Package.tenant_id == user.tenant_id, Package.tracking_no == code))
        order = db.get(OMSOrder, pkg.order_id) if pkg else None
    if order is None:
        bad(404, f"No order for {code}")
    _check_not_intercepted(db, order)
    if order.status not in {"picked", "packing", "packed"}:
        bad(409, f"Order is {order.status}; it can be packed after picking is complete")
    return order_view(db, order, user)


@router.post("/orders/{order_id}/pack-scan")
def pack_scan(order_id: str, body: PackScanIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    if db.scalar(select(PackScan.id).where(PackScan.tenant_id == user.tenant_id, PackScan.event_id == body.event_id)):
        return {"duplicate": True, "order": order_view(db, _order(db, user, order_id), user)}
    order = _order(db, user, order_id, lock=True)
    _check_not_intercepted(db, order)
    if order.status not in {"picked", "packing"}:
        bad(409, f"Order is {order.status}; scan products after picking and before the parcel is closed")
    sku = resolve_sku(db, user.tenant_id, body.sku)
    line = db.scalar(select(OMSOrderLine).where(OMSOrderLine.order_id == order.id, OMSOrderLine.sku_id == sku.id))
    if line is None:
        bad(409, f"WRONG ITEM: {sku.sku} is not on order {order.external_ref}")
    if line.packed_qty + body.quantity > line.quantity:
        bad(409, f"TOO MANY: {sku.sku} needs {line.quantity}, already {line.packed_qty} scanned")
    if line.packed_qty + body.quantity > line.picked_qty:
        bad(409, f"{sku.sku}: only {line.picked_qty} were picked")
    line.packed_qty += body.quantity
    order.status = "packing"
    db.add(PackScan(tenant_id=user.tenant_id, order_id=order.id, line_id=line.id, quantity=body.quantity,
                    event_id=body.event_id, actor_id=user.id))
    db.commit()
    lines = db.scalars(select(OMSOrderLine).where(OMSOrderLine.order_id == order.id)).all()
    return {"duplicate": False, "complete": all(x.packed_qty == x.quantity for x in lines), "order": order_view(db, order, user)}


class PackageIn(BaseModel):
    tracking_no: str = Field(default="", max_length=160)  # empty on live-label channels: the label is bought here
    carrier: str = Field(default="", max_length=60)
    weight_g: int = Field(gt=0, le=10**7)
    length_mm: int = Field(default=0, ge=0, le=10**5)
    width_mm: int = Field(default=0, ge=0, le=10**5)
    height_mm: int = Field(default=0, ge=0, le=10**5)
    box_label: str = Field(default="", max_length=160)
    label_content: str = Field(default="", max_length=250000)
    label_format: str = Field(default="zpl", max_length=12)
    last_package: bool = True
    weight_override_reason: str = Field(default="", max_length=300)


@router.post("/orders/{order_id}/packages", status_code=201)
def add_package(order_id: str, body: PackageIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    order = _order(db, user, order_id, lock=True)
    _check_not_intercepted(db, order)
    if order.status != "packing":
        bad(409, "Scan the products into the parcel first (pack check)")
    lines = db.scalars(select(OMSOrderLine).where(OMSOrderLine.order_id == order.id)).all()
    if body.last_package and not all(x.packed_qty == x.quantity for x in lines):
        missing = [f"{x.sku} {x.packed_qty}/{x.quantity}" for x in lines if x.packed_qty != x.quantity]
        bad(409, "Parcel incomplete: " + ", ".join(missing))
    tracking = body.tracking_no.strip().upper()
    if order.order_type in PLATFORM_TYPES and not body.box_label.strip():
        bad(422, f"{order.order_type.upper()} cartons need the platform carton label (box label) scanned")
    channel = _channel(db, user.tenant_id, order.carrier_channel) if order.carrier_channel else None
    own_stock = main.own_stock_enabled(db, user.tenant_id)
    # 0.10: labels are bought live only where own stock is on; elsewhere the warehouse's label comes later (打包后出单)
    live = bool(channel and channel.label_mode == "api" and own_stock)
    if live and tracking:
        bad(409, f"Channel {channel.code} buys labels live; do not type a tracking number (the label is created with the weighed parcel)")
    # 0.10 「待面单」: outside own stock a parcel without a tracking number and without a label is packed all the same and
    # waits for the warehouse's label (POST /packages/{id}/label); it cannot be handed over until then
    awaiting_label = not own_stock and not tracking and not body.label_content.strip()
    if not live and not awaiting_label and len(tracking) < 3:
        bad(422, "Scan the tracking number of the parcel label")
    if tracking:
        other = db.scalar(select(Package).where(Package.tenant_id == user.tenant_id, Package.tracking_no == tracking))
        if other:
            bad(409, f"Tracking number {tracking} is already used on {'this' if other.order_id == order.id else 'another'} order")
    carrier = (body.carrier or (channel.carrier if channel else "")).strip().lower()
    if not carrier:
        bad(422, "Carrier is required")
    if channel and body.weight_g > channel.max_weight_g:
        bad(409, f"Parcel {body.weight_g} g exceeds the channel limit {channel.max_weight_g} g")
    previous = db.scalars(select(Package).where(Package.order_id == order.id, Package.status != "voided")).all()
    if body.last_package and order.order_type == "b2c" and order.expected_weight_g:
        actual = body.weight_g + sum(p.weight_g for p in previous)
        tolerance = max(WEIGHT_TOLERANCE_G, order.expected_weight_g * WEIGHT_TOLERANCE_PCT // 100)
        if abs(actual - order.expected_weight_g) > tolerance:
            if user.role != "admin" or not body.weight_override_reason.strip():
                bad(409, f"WEIGHT CHECK: {actual} g vs expected {order.expected_weight_g} g (±{tolerance}); "
                         "re-check contents or ask a supervisor")
            raise_exception(db, user.tenant_id, "pack_weight", f"{order.external_ref}: {actual} g vs {order.expected_weight_g} g "
                            f"({body.weight_override_reason})", dedupe_key=f"pack-weight:{order.id}", ref_type="order",
                            ref_id=order.id, ref_no=order.external_ref, client_code=order.client_code)
    purchase = None
    if live:
        from ext.carriers import Parcel
        from ext.shipping import buy_label, label_from_record
        purchase = buy_label(db, user, order, channel, f"{order.external_ref}-{len(previous) + 1}"[:120],
                             Parcel(body.weight_g, body.length_mm, body.width_mm, body.height_mm))
        order = _order(db, user, order_id, lock=True)  # buy_label committed; take the lock again
        if order.status != "packing":
            bad(409, f"Order changed to {order.status} while the label was bought; the label stays reusable")
        tracking = purchase.tracking_no
        live_label, live_format = label_from_record(db, purchase), purchase.label_format
    if awaiting_label:  # an internal key (the unique tracking column), never a scannable number: '#' as in '#VOID-'
        tracking = f"{AWAITING_LABEL_PREFIX}{uuid.uuid4().hex[:10].upper()}"
    pkg = Package(tenant_id=user.tenant_id, order_id=order.id, package_no=f"{order.external_ref}-{len(previous) + 1}"[:80],
                  tracking_no=tracking, carrier=carrier, weight_g=body.weight_g, length_mm=body.length_mm,
                  width_mm=body.width_mm, height_mm=body.height_mm, box_label=body.box_label.strip(),
                  status=AWAITING_LABEL if awaiting_label else "packed")
    db.add(pkg)
    label = body.label_content
    label_format = body.label_format.lower()
    if purchase is not None:
        label_format = live_format
        label = base64.b64decode(live_label).decode("utf-8", "replace") if live_format == "zpl" else live_label
        db.flush()
        purchase.package_id = pkg.id
    elif not label and body.label_format == "zpl" and own_stock:  # placeholder label: own stock only (0.10)
        label = (f"^XA^PW800^LL600^FO40,40^A0N,36,36^FD{zpl_safe(order.ship_to_name, 38)}^FS"
                 f"^FO40,90^A0N,28,28^FD{zpl_safe(order.ship_to_street, 45)}^FS"
                 f"^FO40,130^A0N,28,28^FD{zpl_safe(order.ship_to_zip)} {zpl_safe(order.ship_to_city, 30)} {zpl_safe(order.ship_to_country)}^FS"
                 f"^FO40,190^A0N,24,24^FD{zpl_safe(carrier)} {zpl_safe(order.external_ref, 40)}^FS"
                 f"^FO40,240^BY3^BCN,120,Y,N,N^FD{zpl_safe(tracking, 60)}^FS^XZ")
    db.add(ShipmentRecord(tenant_id=user.tenant_id, order_id=order.id, shipment_ref=f"{order.external_ref}:{tracking}"[:160],
        carrier=carrier, tracking_no="" if awaiting_label else tracking, label_format=label_format, label_content=label,
        state=AWAITING_LABEL if awaiting_label else "label_ready" if label or own_stock else "tracking_only"))
    if not awaiting_label:
        order.tracking_no = order.tracking_no or tracking
    if body.last_package:
        order.status, order.packed_at = "packed", utcnow()
        order.actual_weight_g = body.weight_g + sum(p.weight_g for p in previous)
        order.box_count = len(previous) + 1
        _emit(db, order, "order.packed", tracking_nos=[p.tracking_no for p in previous + [pkg] if not awaiting(p)], carrier=carrier)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        bad(409, "Tracking number already used")
    return order_view(db, order, user)


@router.get("/packages/awaiting-label")
def awaiting_label_packages(user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    """0.10 「待面单」 parcels of this warehouse (packed without the warehouse's label): the 「补登面单」 lists of the console
    (打包复核 / 出库交接) and the PDA (打包复核 / 装车交接). No end-customer data, no internal key."""
    rows = db.execute(select(Package, OMSOrder.external_ref).join(OMSOrder, OMSOrder.id == Package.order_id).where(
        Package.tenant_id == user.tenant_id, Package.status == AWAITING_LABEL, OMSOrder.status != "cancelled")
        .order_by(Package.created_at).limit(500)).all()
    return [{"id": p.id, "package_no": p.package_no, "order_id": p.order_id, "order_ref": ref, "carrier": p.carrier,
             "weight_g": p.weight_g, "box_label": p.box_label, "created_at": p.created_at.isoformat() if p.created_at else None}
            for p, ref in rows]


class LabelAttachIn(BaseModel):
    tracking_no: str = Field(min_length=3, max_length=160)
    label_content: str = Field(default="", max_length=250000)
    label_format: str = Field(default="zpl", max_length=12)


@router.post("/packages/{package_id}/label")
def attach_label(package_id: str, body: LabelAttachIn, user: User = Depends(require_roles("admin", "worker")),
                 db: Session = Depends(db_session)):
    """0.10 「待面单」→ the warehouse's label arrived: the parcel gets its tracking number (and the label, if uploaded)
    and can be handed over. Never a generated label."""
    pkg = db.scalar(select(Package).where(Package.id == package_id, Package.tenant_id == user.tenant_id).with_for_update())
    if pkg is None:
        bad(404, "Parcel not found")
    if not awaiting(pkg):
        bad(409, f"这个包裹不是「待面单」（状态 {pkg.status}）")
    order = _order(db, user, pkg.order_id, lock=True)
    _check_not_intercepted(db, order)
    tracking = body.tracking_no.strip().upper()
    if db.scalar(select(Package.id).where(Package.tenant_id == user.tenant_id, Package.tracking_no == tracking)):
        bad(409, f"Tracking number {tracking} is already used")
    rec = db.scalar(select(ShipmentRecord).where(ShipmentRecord.tenant_id == user.tenant_id, ShipmentRecord.order_id == order.id,
                                                 ShipmentRecord.shipment_ref == f"{order.external_ref}:{pkg.tracking_no}"[:160]))
    if rec is None:
        rec = ShipmentRecord(tenant_id=user.tenant_id, order_id=order.id, carrier=pkg.carrier)
        db.add(rec)
    rec.shipment_ref, rec.tracking_no = f"{order.external_ref}:{tracking}"[:160], tracking
    rec.label_format, rec.label_content = body.label_format.lower(), body.label_content
    rec.state = "label_ready" if body.label_content else "tracking_only"
    pkg.tracking_no, pkg.status = tracking, "packed"
    order.tracking_no = order.tracking_no or tracking
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        bad(409, "Tracking number already used")
    return order_view(db, order, user)


@router.post("/orders/{order_id}/repack")
def repack(order_id: str, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    """Start the pack check again (e.g. wrong label): voids parcels that are not handed over."""
    order = _order(db, user, order_id, lock=True)
    if order.status not in {"packing", "packed"}:
        bad(409, "Only packing/packed orders can be repacked")
    if db.scalar(select(Package.id).where(Package.order_id == order.id, Package.status == "handed_over").limit(1)):
        bad(409, "A parcel was already handed to the carrier")
    from ext.shipping import void_labels
    packed = db.scalars(select(Package).where(Package.order_id == order.id, Package.status.in_(["packed", AWAITING_LABEL]))).all()
    void_labels(db, user, order, list(packed))
    for pkg in packed:
        pkg.status = "voided"
        pkg.tracking_no = f"{pkg.tracking_no}#VOID-{pkg.id[:6]}"
    for line in db.scalars(select(OMSOrderLine).where(OMSOrderLine.order_id == order.id)).all():
        line.packed_qty = 0
    order.status, order.packed_at, order.box_count, order.tracking_no = "picked", None, 0, ""
    db.commit()
    return order_view(db, order, user)


# ── Shipping (stock out) & handover ───────────────────────────────────────────

def ship_order(db: Session, user: User, order: OMSOrder) -> int:
    """Post the reserved FEFO stock out and charge the outbound fees (order must be packed)."""
    claimed = db.execute(update(OMSOrder).where(OMSOrder.id == order.id, OMSOrder.status == "packed",
        OMSOrder.intercept_status == "none").values(status="shipped", shipped_at=utcnow()))
    if claimed.rowcount != 1:
        db.rollback()
        bad(409, f"Order {order.external_ref} is not packed or was intercepted")
    units = 0
    for allocation in db.scalars(select(PickAllocation).where(PickAllocation.order_id == order.id).with_for_update()).all():
        if allocation.picked_qty != allocation.quantity:
            db.rollback()
            bad(409, f"Order {order.external_ref} has unpicked lines")
        if not allocation.quantity:
            continue
        posted = db.execute(update(InventoryLot).where(InventoryLot.id == allocation.lot_id,
            InventoryLot.quantity >= allocation.quantity, InventoryLot.reserved_qty >= allocation.quantity).values(
            quantity=InventoryLot.quantity - allocation.quantity, reserved_qty=InventoryLot.reserved_qty - allocation.quantity))
        if posted.rowcount != 1:
            db.rollback()
            bad(409, "Reserved stock changed; shipment stopped")
        line = db.get(OMSOrderLine, allocation.order_line_id)
        sku = db.get(SKU, line.sku_id)
        result = db.execute(update(SKU).where(SKU.id == sku.id, SKU.on_hand >= allocation.quantity)
            .values(on_hand=SKU.on_hand - allocation.quantity, updated_at=utcnow()))
        if result.rowcount != 1:
            db.rollback()
            bad(409, f"Insufficient book stock for {sku.sku}")
        ledger(db, user, "ship", sku, -allocation.quantity, doc_ref=order.external_ref,
               location=db.get(WarehouseLocation, allocation.location_id).code,
               notes=f"{order.order_type} {order.carrier_channel} {order.tracking_no}", client_code=order.client_code,
               ref=f"oms-ship:{order.id}:{allocation.id}")
        units += allocation.quantity
    if order.order_type == "b2c":
        charge(db, user.tenant_id, order.client_code, "outbound_order", 1, dedupe_key=f"outbound-order:{order.id}",
               ref_type="order", ref_id=order.id, ref_no=order.external_ref, actor_id=user.id)
        if units > 1:
            charge(db, user.tenant_id, order.client_code, "outbound_extra_unit", units - 1,
                   dedupe_key=f"outbound-extra:{order.id}", ref_type="order", ref_id=order.id,
                   ref_no=order.external_ref, actor_id=user.id)
    else:
        charge(db, user.tenant_id, order.client_code, "b2b_carton", max(1, order.box_count),
               dedupe_key=f"outbound-carton:{order.id}", ref_type="order", ref_id=order.id,
               ref_no=order.external_ref, actor_id=user.id)
    parcels = db.scalars(select(Package).where(Package.order_id == order.id, Package.status != "voided")).all()
    _emit(db, order, "order.shipped", parcels=[{"tracking_no": p.tracking_no, "carrier": p.carrier, "weight_g": p.weight_g} for p in parcels])
    from ext.platforms import queue_shipment_confirmation
    queue_shipment_confirmation(db, order)
    return units


class ManifestIn(BaseModel):
    carrier: str = Field(min_length=1, max_length=60)
    vehicle_no: str = Field(default="", max_length=60)


def manifest_dict(db: Session, m: Manifest) -> dict:
    pkgs = db.scalars(select(Package).where(Package.manifest_id == m.id)).all()
    waiting = db.scalars(select(Package).where(Package.tenant_id == m.tenant_id, Package.carrier == m.carrier,
                                               Package.status == "packed")).all()
    return {**as_dict(m), "packages": [as_dict(p) for p in pkgs],
            "not_yet_scanned": [{"tracking_no": p.tracking_no, "order_id": p.order_id} for p in waiting]}


@router.post("/manifests", status_code=201)
def open_manifest(body: ManifestIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    m = Manifest(tenant_id=user.tenant_id, manifest_no=new_no("MF"), carrier=body.carrier.strip().lower(),
                 vehicle_no=body.vehicle_no, created_by=user.id)
    db.add(m)
    db.commit()
    return manifest_dict(db, m)


@router.get("/manifests")
def list_manifests(status: str = "", user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    stmt = select(Manifest).where(Manifest.tenant_id == user.tenant_id)
    if status:
        stmt = stmt.where(Manifest.status == status)
    return [manifest_dict(db, m) for m in db.scalars(stmt.order_by(Manifest.created_at.desc()).limit(200)).all()]


class ManifestScanIn(BaseModel):
    tracking_no: str = Field(min_length=3, max_length=160)


@router.post("/manifests/{manifest_id}/scan")
def manifest_scan(manifest_id: str, body: ManifestScanIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    m = db.scalar(select(Manifest).where(Manifest.id == manifest_id, Manifest.tenant_id == user.tenant_id).with_for_update())
    if m is None or m.status != "open":
        bad(409, "Manifest is not open")
    tracking = body.tracking_no.strip().upper()
    pkg = db.scalar(select(Package).where(Package.tenant_id == user.tenant_id, Package.tracking_no == tracking).with_for_update())
    if pkg is None:
        bad(404, f"UNKNOWN PARCEL {tracking}: not packed in this warehouse")
    if pkg.manifest_id == m.id:
        return {"duplicate": True, "manifest": manifest_dict(db, m)}
    if pkg.status != "packed" or pkg.manifest_id:
        bad(409, f"Parcel {tracking} is {pkg.status}" + (" on another manifest" if pkg.manifest_id else ""))
    if pkg.carrier != m.carrier:
        bad(409, f"WRONG CARRIER: parcel is for {pkg.carrier}, this truck is {m.carrier}")
    order = db.get(OMSOrder, pkg.order_id)
    if order.intercept_status != "none" or order.status == "cancelled":
        raise_exception(db, user.tenant_id, "intercept_hit", f"{order.external_ref}: intercepted parcel at handover",
                        dedupe_key=f"intercept-handover:{order.id}", ref_type="order", ref_id=order.id,
                        ref_no=order.external_ref, client_code=order.client_code, severity="critical")
        db.commit()
        bad(409, f"STOP: order {order.external_ref} is intercepted – take the parcel off the truck")
    if order.status != "packed":
        bad(409, f"Order {order.external_ref} is {order.status}")
    pkg.manifest_id, pkg.status = m.id, "handed_over"
    m.package_count += 1
    db.commit()
    return {"duplicate": False, "manifest": manifest_dict(db, m)}


@router.post("/manifests/{manifest_id}/close")
def close_manifest(manifest_id: str, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    """Truck leaves: every order whose parcels are all handed over is shipped (stock out + fees)."""
    m = db.scalar(select(Manifest).where(Manifest.id == manifest_id, Manifest.tenant_id == user.tenant_id).with_for_update())
    if m is None or m.status != "open":
        bad(409, "Manifest is not open")
    if not m.package_count:
        bad(409, "No parcel scanned on this manifest")
    shipped, waiting = [], []
    order_ids = {p.order_id for p in db.scalars(select(Package).where(Package.manifest_id == m.id)).all()}
    for order_id in order_ids:
        order = db.get(OMSOrder, order_id)
        # a parcel still 待面单 (no label yet) keeps the order waiting too (0.10)
        pending = db.scalar(select(func.count(Package.id)).where(Package.order_id == order.id,
                                                                 Package.status.in_(["packed", AWAITING_LABEL])))
        if pending:
            waiting.append(order.external_ref)
            raise_exception(db, user.tenant_id, "handover_incomplete",
                            f"{order.external_ref}: {pending} parcel(s) not on manifest {m.manifest_no}",
                            dedupe_key=f"handover-incomplete:{order.id}:{m.id}", ref_type="order", ref_id=order.id,
                            ref_no=order.external_ref, client_code=order.client_code)
            continue
        ship_order(db, user, order)
        shipped.append(order.external_ref)
    m.status, m.closed_at = "closed", utcnow()
    db.commit()
    return {**manifest_dict(db, m), "shipped_orders": shipped, "incomplete_orders": waiting}


# ── Cancel / intercept ───────────────────────────────────────────────────────

class CancelIn(BaseModel):
    reason: str = Field(min_length=2, max_length=240)


@router.post("/orders/{order_id}/cancel")
def cancel_order(order_id: str, body: CancelIn, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    """Before picking the order is simply cancelled; once in the warehouse process it is
    intercepted: reservations are released and the picked goods must go back to their bins."""
    order = _order(db, user, order_id, lock=True)
    if order.status in {"shipped", "cancelled"}:
        bad(409, f"Order is already {order.status}" + ("; create a return instead" if order.status == "shipped" else ""))
    allocations = db.scalars(select(PickAllocation).where(PickAllocation.order_id == order.id).with_for_update()).all()
    restock = []
    for allocation in allocations:
        if allocation.quantity:
            db.execute(update(InventoryLot).where(InventoryLot.id == allocation.lot_id)
                       .values(reserved_qty=InventoryLot.reserved_qty - allocation.quantity))
        if allocation.picked_qty:
            loc = db.get(WarehouseLocation, allocation.location_id)
            restock.append(f"{db.get(OMSOrderLine, allocation.order_line_id).sku} × {allocation.picked_qty} → {loc.code}")
        allocation.quantity = allocation.picked_qty = 0
    in_process = order.status in {"picking", "picked", "packing", "packed", "short_pick"}
    from ext.shipping import void_labels
    packed = db.scalars(select(Package).where(Package.order_id == order.id, Package.status.in_(["packed", AWAITING_LABEL]))).all()
    void_labels(db, user, order, list(packed))
    for pkg in packed:
        pkg.status = "voided"
        pkg.tracking_no = f"{pkg.tracking_no}#VOID-{pkg.id[:6]}"
    order.intercept_status = "intercepted" if in_process else "none"
    order.status, order.cancel_reason = "cancelled", body.reason
    _emit(db, order, "order.cancelled", reason=body.reason, intercepted=in_process)
    if restock:
        raise_exception(db, user.tenant_id, "restock_after_intercept",
                        f"{order.external_ref} intercepted: put back " + "; ".join(restock),
                        dedupe_key=f"restock:{order.id}", ref_type="order", ref_id=order.id, ref_no=order.external_ref,
                        client_code=order.client_code)
    db.commit()
    return {**order_view(db, order, user), "restock": restock}


# ── Universal scan lookup (PDA) ───────────────────────────────────────────────

@router.get("/scan/{code}")
def what_is(code: str, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    """Identify any scanned code: bin, product, order, parcel, ASN / container, return."""
    from ext.models import HandlingUnit, InboundOrder, ReturnOrder
    code = code.strip()
    up = code.upper()
    if "|" in code:  # pallet mark (托唛) or carton mark (箱唛)
        hu = db.scalar(select(HandlingUnit).where(HandlingUnit.tenant_id == user.tenant_id,
                                                  func.upper(HandlingUnit.code) == up))
        if hu is None and up.count("|") >= 1:
            from ext.transload import find_pallet
            try:
                hu = find_pallet(db, user, code)
            except HTTPException:
                hu = None
        if hu is None:
            bad(404, f"Unknown mark {code}")
        return {"type": f"{hu.container_type}_{hu.hu_type}", "code": hu.code, "status": hu.status,
                "container_id": hu.container_id, "dest": hu.dest, "seq_no": hu.seq_no, "boxes": hu.actual_boxes,
                "expected_qty": hu.expected_qty}
    loc = db.scalar(select(WarehouseLocation).where(WarehouseLocation.tenant_id == user.tenant_id,
                                                    func.upper(WarehouseLocation.code) == up))
    if loc:
        lots = db.scalars(select(InventoryLot).where(InventoryLot.location_id == loc.id, InventoryLot.quantity > 0)).all()
        return {"type": "location", "code": loc.code, "zone_type": loc.zone_type, "frozen": loc.frozen,
                "stock": [{"sku": db.get(SKU, x.sku_id).sku, "lot_code": x.lot_code, "quantity": x.quantity,
                           "reserved": x.reserved_qty, "status": x.stock_status,
                           "expiry_date": x.expiry_date.isoformat() if x.expiry_date else None} for x in lots]}
    order = db.scalar(select(OMSOrder).where(OMSOrder.tenant_id == user.tenant_id,
        (OMSOrder.external_ref == code) | (OMSOrder.tracking_no == up)))
    pkg = db.scalar(select(Package).where(Package.tenant_id == user.tenant_id, Package.tracking_no == up))
    if order or pkg:
        order = order or db.get(OMSOrder, pkg.order_id)
        return {"type": "order", "order": order_view(db, order, user)}
    inbound = db.scalar(select(InboundOrder).where(InboundOrder.tenant_id == user.tenant_id,
        (InboundOrder.asn_no == up) | (InboundOrder.container_no == up)).order_by(InboundOrder.created_at.desc()))
    if inbound:
        return {"type": "inbound", "id": inbound.id, "asn_no": inbound.asn_no, "status": inbound.status}
    ret = db.scalar(select(ReturnOrder).where(ReturnOrder.tenant_id == user.tenant_id,
        (ReturnOrder.rma_no == up) | (ReturnOrder.tracking_no == up)))
    if ret:
        return {"type": "return", "id": ret.id, "rma_no": ret.rma_no, "status": ret.status}
    try:
        sku = resolve_sku(db, user.tenant_id, code)
    except Exception:  # noqa: BLE001
        bad(404, f"Unknown code {code}")
    lots = db.scalars(select(InventoryLot).where(InventoryLot.sku_id == sku.id, InventoryLot.quantity > 0)).all()
    return {"type": "sku", "sku": sku.sku, "title": sku.title, "client_code": sku.client_code, "on_hand": sku.on_hand,
            "lot_control": sku.lot_control, "expiry_control": sku.expiry_control,
            "stock": [{"location": db.get(WarehouseLocation, x.location_id).code, "lot_code": x.lot_code,
                       "quantity": x.quantity, "reserved": x.reserved_qty, "status": x.stock_status,
                       "expiry_date": x.expiry_date.isoformat() if x.expiry_date else None} for x in lots]}
