"""Inbound: ASN (入库预报) → arrival → receiving (PDA) → discrepancy check → putaway tasks.

Error-proofing at receiving:
· container numbers are validated (ISO 6346 check digit)
· only SKUs of the ASN's client can be received; SKUs not on the ASN go to quarantine and open a
  client decision (unexpected goods)
· over-receipt beyond the advised quantity needs an admin override with a reason
· lot / expiry are mandatory for controlled SKUs; short shelf life is held in quarantine
· damaged units are booked to quarantine as damaged stock, never to available stock
· every scan carries an event_id, so a retried scan is never booked twice
· closing an ASN reports short / over / damaged quantities as exceptions for the client
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

import main
from main import SKU, InventoryLot, User, WarehouseLocation, current_user, db_session, require_roles, utcnow
from ext.common import (PUTAWAY_ZONES, as_dict, bad, charge, check_location_accepts, client_scope, get_client,
                        get_location, location_units, move_stock, new_no, raise_exception, resolve_exceptions,
                        resolve_sku, stock_in)
from ext.models import HandlingUnit, InboundLine, InboundOrder, PutawayTask, ReceiptRecord

router = APIRouter(prefix="/api/v2", tags=["wms inbound"])

INBOUND_TYPES = {"container", "pallet", "ltl", "parcel", "mixed_carton", "fba_return", "removal", "transfer", "walk_in"}
CONTAINER_SIZES = {"", "20GP", "40GP", "40HQ", "45HQ"}


def container_check_digit_ok(number: str) -> bool:
    """ISO 6346: 4 letters + 6 digits + check digit."""
    number = (number or "").strip().upper().replace(" ", "").replace("-", "")
    if len(number) != 11 or not number[:4].isalpha() or not number[4:].isdigit():
        return False
    values = {}
    v = 10
    for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        if v % 11 == 0:
            v += 1
        values[ch] = v
        v += 1
    total = sum((values[c] if c.isalpha() else int(c)) * (2 ** i) for i, c in enumerate(number[:10]))
    return (total % 11) % 10 == int(number[10])


class InboundLineIn(BaseModel):
    sku: str = Field(min_length=1, max_length=160)
    expected_qty: int = Field(gt=0, le=10**7)
    units_per_box: int = Field(default=0, ge=0, le=10**5)


class InboundIn(BaseModel):
    asn_no: str = Field(default="", max_length=80)
    client_code: str = Field(default="", max_length=100)
    inbound_type: str = "container"
    container_no: str = Field(default="", max_length=40)
    container_size: str = ""
    carrier: str = Field(default="", max_length=80)
    tracking_nos: str = Field(default="", max_length=5000)
    expected_at: Optional[datetime] = None
    boxes_expected: int = Field(default=0, ge=0, le=10**6)
    pallets_expected: int = Field(default=0, ge=0, le=10**5)
    notes: str = Field(default="", max_length=2000)
    lines: list[InboundLineIn] = Field(min_length=1, max_length=2000)

    @field_validator("inbound_type")
    @classmethod
    def _type(cls, v):
        if v not in INBOUND_TYPES:
            raise ValueError(f"inbound_type must be one of {', '.join(sorted(INBOUND_TYPES))}")
        return v

    @field_validator("container_size")
    @classmethod
    def _size(cls, v):
        if v.upper() not in CONTAINER_SIZES:
            raise ValueError("container_size must be 20GP, 40GP, 40HQ or 45HQ")
        return v.upper()


def _inbound(db: Session, user: User, inbound_id: str, *, lock: bool = False) -> InboundOrder:
    stmt = select(InboundOrder).where(InboundOrder.id == inbound_id, InboundOrder.tenant_id == user.tenant_id)
    if lock:
        stmt = stmt.with_for_update()
    row = db.scalar(stmt)
    if row is None or (user.role == "client" and row.client_code != user.client_code):
        bad(404, "Inbound order not found")
    return row


def inbound_dict(db: Session, row: InboundOrder, *, detail: bool = False) -> dict:
    lines = db.scalars(select(InboundLine).where(InboundLine.inbound_id == row.id)).all()
    d = as_dict(row)
    d["lines"] = [as_dict(x) for x in lines]
    d["totals"] = {"expected": sum(x.expected_qty for x in lines), "received": sum(x.received_qty for x in lines),
                   "damaged": sum(x.damaged_qty for x in lines)}
    if detail:
        d["receipts"] = [as_dict(x) for x in db.scalars(select(ReceiptRecord).where(ReceiptRecord.inbound_id == row.id)
                                                        .order_by(ReceiptRecord.created_at)).all()]
        tasks = db.scalars(select(PutawayTask).where(PutawayTask.source_type == "inbound", PutawayTask.source_id == row.id)).all()
        d["putaway"] = {"tasks": len(tasks), "open": sum(t.status == "open" for t in tasks),
                        "units_open": sum(t.quantity - t.done_qty for t in tasks if t.status == "open")}
        from ext.photos import photo_list
        d["photos"] = photo_list(db, "inbound", row.id)
        from ext.yard import parcel_status
        d["parcels"] = parcel_status(db, row)
        units = db.scalars(select(HandlingUnit).where(HandlingUnit.container_type == "inbound",
                                                      HandlingUnit.container_id == row.id, HandlingUnit.status != "void")).all()
        d["units"] = {"cartons": sum(u.hu_type == "carton" for u in units), "pallets": sum(u.hu_type == "pallet" for u in units),
                      "cartons_received": sum(u.hu_type == "carton" and u.status == "received" for u in units)}
    return d


def _apply_lines(db: Session, user: User, row: InboundOrder, lines: list[InboundLineIn]) -> None:
    merged: dict[str, tuple[SKU, int, int]] = {}
    for line in lines:
        sku = resolve_sku(db, user.tenant_id, line.sku, row.client_code)
        if sku.client_code != row.client_code:
            bad(403, f"SKU {sku.sku} belongs to another client")
        prev = merged.get(sku.id)
        merged[sku.id] = (sku, (prev[1] if prev else 0) + line.expected_qty, line.units_per_box or (prev[2] if prev else 0))
    for old in db.scalars(select(InboundLine).where(InboundLine.inbound_id == row.id)).all():
        db.delete(old)
    for sku, qty, per_box in merged.values():
        if per_box and qty % per_box:
            bad(422, f"{sku.sku}: {qty} units is not a whole number of boxes of {per_box}")
        db.add(InboundLine(inbound_id=row.id, sku_id=sku.id, sku=sku.sku, expected_qty=qty, units_per_box=per_box))


@router.get("/inbound")
def list_inbound(status: str = "", client_code: str = "", user: User = Depends(current_user), db: Session = Depends(db_session),
                 inbound_type: str = "", carrier: str = ""):
    stmt = select(InboundOrder).where(InboundOrder.tenant_id == user.tenant_id)
    code = client_scope(user, client_code)
    if code:
        stmt = stmt.where(InboundOrder.client_code == code)
    if status:
        stmt = stmt.where(InboundOrder.status == status)
    if inbound_type:
        stmt = stmt.where(InboundOrder.inbound_type == inbound_type)
    if carrier:
        stmt = stmt.where(InboundOrder.carrier == carrier)
    return [inbound_dict(db, x) for x in db.scalars(stmt.order_by(InboundOrder.created_at.desc()).limit(500)).all()]


@router.get("/inbound/{inbound_id}")
def get_inbound(inbound_id: str, user: User = Depends(current_user), db: Session = Depends(db_session)):
    return inbound_dict(db, _inbound(db, user, inbound_id), detail=True)


@router.get("/inbound/by-ref/{ref}")
def find_inbound(ref: str, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    """PDA: scan an ASN number or a container number."""
    ref = ref.strip().upper()
    row = db.scalar(select(InboundOrder).where(InboundOrder.tenant_id == user.tenant_id,
        (InboundOrder.asn_no == ref) | (InboundOrder.container_no == ref),
        InboundOrder.status.in_(["submitted", "arrived", "receiving"])).order_by(InboundOrder.created_at.desc()))
    if row is None and len(ref) >= 6:  # a parcel tracking number forecast on an ASN
        from ext.yard import advised_parcels
        for cand in db.scalars(select(InboundOrder).where(InboundOrder.tenant_id == user.tenant_id,
                InboundOrder.tracking_nos.contains(ref), InboundOrder.status.in_(["submitted", "arrived", "receiving"]))).all():
            if ref in advised_parcels(cand):
                row = cand
                break
    if row is None:
        bad(404, f"No open inbound order for {ref}")
    return inbound_dict(db, row, detail=True)


@router.post("/inbound", status_code=201)
def create_inbound(body: InboundIn, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    code = client_scope(user, body.client_code)
    if not code:
        bad(422, "client_code is required")
    client = get_client(db, user.tenant_id, code)
    if client.status != "active" and main.own_stock_enabled(db, user.tenant_id):  # 0.10: seller freeze is own-stock only
        bad(409, f"Client {code} is frozen")
    container_no = body.container_no.strip().upper().replace(" ", "")
    if body.inbound_type == "container":
        if not container_no:
            bad(422, "Container inbound needs the container number")
        if not container_check_digit_ok(container_no):
            bad(422, f"Container number {container_no} fails the ISO 6346 check digit; please re-check it")
        if not body.container_size:
            bad(422, "Container inbound needs the container size (20GP/40GP/40HQ/45HQ)")
        dup = db.scalar(select(InboundOrder.asn_no).where(InboundOrder.tenant_id == user.tenant_id,
            InboundOrder.container_no == container_no, InboundOrder.status.notin_(["cancelled", "closed"])))
        if dup:
            bad(409, f"Container {container_no} is already announced on {dup}")
    asn_no = (body.asn_no.strip().upper() or new_no("ASN"))
    if db.scalar(select(InboundOrder.id).where(InboundOrder.tenant_id == user.tenant_id, InboundOrder.asn_no == asn_no)):
        bad(409, f"ASN {asn_no} already exists")
    row = InboundOrder(tenant_id=user.tenant_id, asn_no=asn_no, client_code=code, inbound_type=body.inbound_type,
        container_no=container_no, container_size=body.container_size, carrier=body.carrier,
        tracking_nos=body.tracking_nos, expected_at=body.expected_at, boxes_expected=body.boxes_expected,
        pallets_expected=body.pallets_expected, notes=body.notes, created_by=user.id,
        status="submitted" if user.role == "admin" else "draft",
        submitted_at=utcnow() if user.role == "admin" else None)
    db.add(row)
    db.flush()
    _apply_lines(db, user, row, body.lines)
    db.commit()
    return inbound_dict(db, row)


@router.put("/inbound/{inbound_id}")
def update_inbound(inbound_id: str, body: InboundIn, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    row = _inbound(db, user, inbound_id, lock=True)
    if row.status not in {"draft", "submitted"}:
        bad(409, "The goods have arrived; the advice can no longer be changed (differences are handled at receiving)")
    row.carrier, row.tracking_nos, row.expected_at = body.carrier, body.tracking_nos, body.expected_at
    row.boxes_expected, row.pallets_expected, row.notes = body.boxes_expected, body.pallets_expected, body.notes
    _apply_lines(db, user, row, body.lines)
    db.commit()
    return inbound_dict(db, row)


@router.post("/inbound/{inbound_id}/submit")
def submit_inbound(inbound_id: str, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    row = _inbound(db, user, inbound_id, lock=True)
    if row.status != "draft":
        bad(409, "Only drafts can be submitted")
    row.status, row.submitted_at = "submitted", utcnow()
    db.commit()
    return inbound_dict(db, row)


@router.post("/inbound/{inbound_id}/cancel")
def cancel_inbound(inbound_id: str, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    row = _inbound(db, user, inbound_id, lock=True)
    if row.status not in {"draft", "submitted"}:
        bad(409, "Goods have arrived; an arrived inbound cannot be cancelled")
    row.status = "cancelled"
    db.commit()
    return inbound_dict(db, row)


class ArriveIn(BaseModel):
    boxes_received: int = Field(default=0, ge=0, le=10**6)
    photo_ids: list[str] = Field(default_factory=list, max_length=20)
    seal_no: str = Field(default="", max_length=60)
    seal_intact: bool = True
    notes: str = Field(default="", max_length=1000)


@router.post("/inbound/{inbound_id}/arrive")
def arrive_inbound(inbound_id: str, body: ArriveIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    row = _inbound(db, user, inbound_id, lock=True)
    if row.status != "submitted":
        bad(409, f"Inbound is {row.status}; only submitted advices can be checked in")
    if not row.client_code:
        bad(409, "Unplanned arrival: the client has to claim it first")
    from ext.hrsync import gate_inbound  # P0-4: an ASN released from a work-package work order needs a qualified worker
    gate_inbound(db, user, row, "arrive")
    if row.inbound_type == "container" or body.photo_ids:
        from ext.photos import attach_photos, container_in_kinds
        attach_photos(db, user, body.photo_ids, ref_type="inbound", ref_id=row.id, client_code=row.client_code,
                      required_kinds=container_in_kinds(db, user.tenant_id, row.client_code) if row.inbound_type == "container" else ())
    row.status, row.arrived_at, row.boxes_received = "arrived", utcnow(), body.boxes_received
    if body.notes:
        row.notes = (row.notes + "\n" if row.notes else "") + body.notes
    if row.boxes_expected and body.boxes_received and body.boxes_received != row.boxes_expected:
        raise_exception(db, user.tenant_id, "inbound_box_count",
            f"{row.asn_no}: {body.boxes_received} boxes arrived, {row.boxes_expected} announced",
            dedupe_key=f"inbound-box:{row.id}", ref_type="inbound", ref_id=row.id, ref_no=row.asn_no,
            client_code=row.client_code, needs_client=True)
    if row.inbound_type == "container" and not body.seal_intact:
        raise_exception(db, user.tenant_id, "inbound_seal", f"{row.asn_no}: seal {body.seal_no or '?'} broken on arrival",
            dedupe_key=f"inbound-seal:{row.id}", ref_type="inbound", ref_id=row.id, ref_no=row.asn_no,
            client_code=row.client_code, needs_client=True, severity="critical")
    from ext.openapi import emit
    emit(db, user.tenant_id, row.client_code, "inbound.arrived", {"asn_no": row.asn_no, "boxes_received": row.boxes_received})
    if row.inbound_type == "container":
        fee = {"20GP": "inbound_container_20", "45HQ": "inbound_container_45"}.get(row.container_size, "inbound_container_40")
        charge(db, user.tenant_id, row.client_code, fee, 1, dedupe_key=f"inbound-container:{row.id}",
               ref_type="inbound", ref_id=row.id, ref_no=row.asn_no, actor_id=user.id)
    db.commit()
    return inbound_dict(db, row)


class ReceiveIn(BaseModel):
    event_id: str = Field(min_length=4, max_length=160)
    sku: str = Field(min_length=1, max_length=160)
    quantity: int = Field(ge=0, le=10**6)
    damaged_qty: int = Field(default=0, ge=0, le=10**6)
    lot_code: str = Field(default="", max_length=120)
    expiry_date: Optional[date] = None
    box_no: str = Field(default="", max_length=80)
    location_code: str = Field(default="", max_length=80)
    override_reason: str = Field(default="", max_length=300)


def _first_location(db: Session, tenant_id: str, zone: str) -> WarehouseLocation:
    loc = db.scalar(select(WarehouseLocation).where(WarehouseLocation.tenant_id == tenant_id,
        WarehouseLocation.zone_type == zone, WarehouseLocation.active.is_(True), WarehouseLocation.frozen.is_not(True))
        .order_by(WarehouseLocation.priority.desc(), WarehouseLocation.code))
    if loc is None:
        bad(409, f"No active {zone} location is configured")
    return loc


def suggest_putaway(db: Session, tenant_id: str, sku: SKU, qty: int) -> Optional[WarehouseLocation]:
    """Consolidate into a bin already holding the SKU, else the best free storage/pick bin."""
    candidates = db.scalars(select(WarehouseLocation).where(WarehouseLocation.tenant_id == tenant_id,
        WarehouseLocation.zone_type.in_(PUTAWAY_ZONES), WarehouseLocation.active.is_(True),
        WarehouseLocation.frozen.is_not(True))).all()
    holding = {x.location_id for x in db.scalars(select(InventoryLot).where(InventoryLot.tenant_id == tenant_id,
               InventoryLot.sku_id == sku.id, InventoryLot.quantity > 0)).all()}
    scored = []
    for loc in candidates:
        used = location_units(db, loc.id)
        if loc.capacity_units and used + qty > loc.capacity_units:
            continue
        if loc.allow_mixed_sku is False and used and loc.id not in holding:
            continue
        scored.append(((loc.id in holding), loc.zone_type == "storage", used == 0, loc.priority, loc))
    if not scored:
        return None
    scored.sort(key=lambda s: (not s[0], not s[1], not s[2], -s[3], s[4].code))
    return scored[0][4]


@router.post("/inbound/{inbound_id}/receive")
def receive(inbound_id: str, body: ReceiveIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    prior = db.scalar(select(ReceiptRecord).where(ReceiptRecord.tenant_id == user.tenant_id, ReceiptRecord.event_id == body.event_id))
    if prior:
        return {"duplicate": True, "receipt": as_dict(prior)}
    if body.quantity + body.damaged_qty <= 0:
        bad(422, "Enter the received quantity")
    row = _inbound(db, user, inbound_id, lock=True)
    if not row.client_code:
        bad(409, "Unplanned arrival: the client has to claim it before it can be received")
    if row.status not in {"arrived", "receiving"}:
        bad(409, f"Inbound is {row.status}; check the vehicle in (arrive) before receiving")
    from ext.hrsync import gate_inbound  # P0-4 (see arrive_inbound); receive-carton books through here as well
    gate_inbound(db, user, row, "receive")
    sku = resolve_sku(db, user.tenant_id, body.sku, row.client_code)
    if sku.client_code != row.client_code:
        bad(403, f"{sku.sku} belongs to client {sku.client_code}, not to this ASN ({row.client_code})")
    if sku.lot_control and not body.lot_code.strip():
        bad(422, f"{sku.sku} is lot controlled: scan or enter the lot number")
    if sku.expiry_control and not body.expiry_date:
        bad(422, f"{sku.sku} is expiry controlled: enter the expiry date")
    if body.expiry_date and body.expiry_date < utcnow().date():
        bad(422, "Expiry date is in the past; check the date or receive as damaged")
    line = db.scalar(select(InboundLine).where(InboundLine.inbound_id == row.id, InboundLine.sku_id == sku.id))
    unexpected = line is None
    if unexpected:
        line = InboundLine(inbound_id=row.id, sku_id=sku.id, sku=sku.sku, expected_qty=0, unexpected=True)
        db.add(line)
        db.flush()
    total_after = line.received_qty + line.damaged_qty + body.quantity + body.damaged_qty
    if not unexpected and total_after > line.expected_qty:
        if user.role != "admin" or not body.override_reason.strip():
            bad(409, f"Over-receipt: {sku.sku} advised {line.expected_qty}, would be {total_after}. "
                     "Stop and ask a supervisor (admin override with reason)")
        raise_exception(db, user.tenant_id, "inbound_over_receipt",
            f"{row.asn_no} {sku.sku}: {total_after} received vs {line.expected_qty} advised ({body.override_reason})",
            dedupe_key=f"inbound-over:{row.id}:{sku.id}", ref_type="inbound", ref_id=row.id, ref_no=row.asn_no,
            client_code=row.client_code, needs_client=True)
    lot_code = body.lot_code.strip() or f"{row.asn_no}"
    short_life = bool(body.expiry_date and sku.min_shelf_life_days and
                      body.expiry_date < utcnow().date() + timedelta(days=sku.min_shelf_life_days))
    receiving = get_location(db, user.tenant_id, body.location_code, {"receiving"}) if body.location_code \
        else _first_location(db, user.tenant_id, "receiving")
    good = body.quantity
    created_task = None
    if good:
        if unexpected or short_life:
            quarantine = _first_location(db, user.tenant_id, "quarantine")
            reason = "not on ASN" if unexpected else f"shelf life below {sku.min_shelf_life_days} days"
            stock_in(db, user, sku, quarantine, good, lot_code=lot_code, action="receipt", doc_ref=row.asn_no,
                     expiry=body.expiry_date, status="hold", hold_reason=reason, notes=f"held: {reason}")
            raise_exception(db, user.tenant_id, "inbound_unexpected_sku" if unexpected else "inbound_short_shelf_life",
                f"{row.asn_no} {sku.sku}: {good} units held in quarantine ({reason}); client decision needed",
                dedupe_key=f"inbound-hold:{row.id}:{sku.id}", ref_type="inbound", ref_id=row.id, ref_no=row.asn_no,
                client_code=row.client_code, needs_client=True)
        else:
            stock_in(db, user, sku, receiving, good, lot_code=lot_code, action="receipt", doc_ref=row.asn_no,
                     expiry=body.expiry_date, notes=f"box {body.box_no}" if body.box_no else "")
            target = suggest_putaway(db, user.tenant_id, sku, good)
            created_task = PutawayTask(tenant_id=user.tenant_id, source_type="inbound", source_id=row.id,
                source_no=row.asn_no, sku_id=sku.id, lot_code=lot_code, quantity=good, from_location_id=receiving.id,
                suggested_location_id=target.id if target else None)
            db.add(created_task)
    if body.damaged_qty:
        quarantine = _first_location(db, user.tenant_id, "quarantine")
        stock_in(db, user, sku, quarantine, body.damaged_qty, lot_code=f"{lot_code}-DMG", action="receipt",
                 doc_ref=row.asn_no, expiry=body.expiry_date, status="damaged", hold_reason="damaged on receipt")
        raise_exception(db, user.tenant_id, "inbound_damaged", f"{row.asn_no} {sku.sku}: {line.damaged_qty + body.damaged_qty} damaged",
            dedupe_key=f"inbound-damaged:{row.id}:{sku.id}", ref_type="inbound", ref_id=row.id, ref_no=row.asn_no,
            client_code=row.client_code, needs_client=True)
    line.received_qty += good
    line.damaged_qty += body.damaged_qty
    row.status = "receiving"
    rec = ReceiptRecord(tenant_id=user.tenant_id, inbound_id=row.id, line_id=line.id, sku_id=sku.id, quantity=good,
        damaged_qty=body.damaged_qty, lot_code=lot_code, expiry_date=body.expiry_date, box_no=body.box_no,
        location_code=receiving.code, event_id=body.event_id, actor_id=user.id)
    db.add(rec)
    db.commit()
    return {"duplicate": False, "receipt": as_dict(rec), "line": as_dict(line), "unexpected": unexpected,
            "held": unexpected or short_life,
            "putaway_task": as_dict(created_task) if created_task else None,
            "suggested_location": db.get(WarehouseLocation, created_task.suggested_location_id).code
            if created_task and created_task.suggested_location_id else None}


class FinishIn(BaseModel):
    photo_ids: list[str] = Field(default_factory=list, max_length=20)


@router.post("/inbound/{inbound_id}/finish")
def finish_receiving(inbound_id: str, body: Optional[FinishIn] = None, user: User = Depends(require_roles("admin", "worker")),
                     db: Session = Depends(db_session)):
    """End of unloading: book discrepancies and receiving fees; the ASN closes once put away.
    A container needs the empty-container photo (空柜照) as proof that nothing was left inside."""
    row = _inbound(db, user, inbound_id, lock=True)
    if row.status != "receiving":
        bad(409, "Nothing has been received on this inbound yet")
    from ext.hrsync import gate_inbound  # P0-4 (see arrive_inbound)
    gate_inbound(db, user, row, "finish")
    if row.inbound_type == "container" or (body and body.photo_ids):
        from ext.photos import attach_photos
        attach_photos(db, user, body.photo_ids if body else [], ref_type="inbound", ref_id=row.id,
                      client_code=row.client_code, required_kinds=("empty",) if row.inbound_type == "container" else ())
    lines = db.scalars(select(InboundLine).where(InboundLine.inbound_id == row.id)).all()
    report = []
    for line in lines:
        diff = line.received_qty + line.damaged_qty - line.expected_qty
        if diff or line.damaged_qty or line.unexpected:
            report.append({"sku": line.sku, "expected": line.expected_qty, "received": line.received_qty,
                           "damaged": line.damaged_qty, "difference": diff, "unexpected": line.unexpected})
        if diff < 0:
            raise_exception(db, user.tenant_id, "inbound_short",
                f"{row.asn_no} {line.sku}: {-diff} units short ({line.received_qty + line.damaged_qty}/{line.expected_qty})",
                dedupe_key=f"inbound-short:{row.id}:{line.sku_id}", ref_type="inbound", ref_id=row.id,
                ref_no=row.asn_no, client_code=row.client_code, needs_client=True)
    row.discrepancy_json = json.dumps(report, ensure_ascii=False)
    row.status, row.received_at = "received", utcnow()
    units = sum(x.received_qty for x in lines)
    charge(db, user.tenant_id, row.client_code, "inbound_unit", units, dedupe_key=f"inbound-unit:{row.id}",
           ref_type="inbound", ref_id=row.id, ref_no=row.asn_no, actor_id=user.id)
    if row.boxes_received:
        charge(db, user.tenant_id, row.client_code, "inbound_box", row.boxes_received, dedupe_key=f"inbound-box:{row.id}",
               ref_type="inbound", ref_id=row.id, ref_no=row.asn_no, actor_id=user.id)
    _close_if_put_away(db, row)
    from ext.yard import report_missing_parcels
    report_missing_parcels(db, row)
    from ext.openapi import emit
    emit(db, user.tenant_id, row.client_code, "inbound.received", {"asn_no": row.asn_no, "discrepancies": report,
         "lines": [{"sku": x.sku, "expected": x.expected_qty, "received": x.received_qty, "damaged": x.damaged_qty} for x in lines]})
    db.commit()
    return {**inbound_dict(db, row, detail=True), "discrepancies": report}


def _close_if_put_away(db: Session, row: InboundOrder) -> None:
    if row.status != "received":
        return
    open_tasks = db.scalar(select(PutawayTask.id).where(PutawayTask.source_type == "inbound",
        PutawayTask.source_id == row.id, PutawayTask.status == "open").limit(1))
    if not open_tasks:
        row.status, row.closed_at = "closed", utcnow()
        from ext.openapi import emit
        emit(db, row.tenant_id, row.client_code, "inbound.closed", {"asn_no": row.asn_no})


# ── Putaway (上架) ────────────────────────────────────────────────────────────

def task_dict(db: Session, t: PutawayTask) -> dict:
    sku = db.get(SKU, t.sku_id)
    src = db.get(WarehouseLocation, t.from_location_id)
    sug = db.get(WarehouseLocation, t.suggested_location_id) if t.suggested_location_id else None
    return {**as_dict(t), "sku": sku.sku if sku else "", "title": sku.title if sku else "",
            "from_location": src.code if src else "", "suggested_location": sug.code if sug else None,
            "remaining": t.quantity - t.done_qty}


@router.get("/putaway/tasks")
def list_putaway(status: str = "open", user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    stmt = select(PutawayTask).where(PutawayTask.tenant_id == user.tenant_id)
    if status:
        stmt = stmt.where(PutawayTask.status == status)
    return [task_dict(db, t) for t in db.scalars(stmt.order_by(PutawayTask.created_at).limit(1000)).all()]


class PutawayIn(BaseModel):
    event_id: str = Field(min_length=4, max_length=160)
    sku: str = Field(min_length=1, max_length=160)        # scanned product
    location_code: str = Field(min_length=1, max_length=80)  # scanned target bin
    quantity: int = Field(gt=0, le=10**6)


@router.post("/putaway/tasks/{task_id}/confirm")
def confirm_putaway(task_id: str, body: PutawayIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    from main import RequestDedupe, find_dedupe, request_fingerprint
    fingerprint = request_fingerprint(task_id, body.sku, body.location_code, body.quantity)
    if find_dedupe(db, user.tenant_id, "putaway", body.event_id, fingerprint):
        t = db.get(PutawayTask, task_id)
        return {"duplicate": True, "task": task_dict(db, t) if t else None}
    task = db.scalar(select(PutawayTask).where(PutawayTask.id == task_id, PutawayTask.tenant_id == user.tenant_id).with_for_update())
    if task is None or task.status != "open":
        bad(409, "Putaway task is not open")
    if task.source_type == "inbound":  # P0-4: putaway of an ASN released from a work-package work order
        from ext.hrsync import gate_inbound
        gate_inbound(db, user, db.get(InboundOrder, task.source_id), "putaway")
    sku = resolve_sku(db, user.tenant_id, body.sku)
    if sku.id != task.sku_id:
        bad(409, f"Wrong product: scanned {sku.sku}, task is for {db.get(SKU, task.sku_id).sku}")
    if body.quantity > task.quantity - task.done_qty:
        bad(409, f"Only {task.quantity - task.done_qty} units remain on this task")
    target = get_location(db, user.tenant_id, body.location_code, PUTAWAY_ZONES)
    source = db.get(WarehouseLocation, task.from_location_id)
    check_location_accepts(db, target, sku, body.quantity)
    move_stock(db, user, sku, source, target, body.quantity, lot_code=task.lot_code, action="putaway",
               doc_ref=task.source_no)
    task.done_qty += body.quantity
    deviated = bool(task.suggested_location_id and task.suggested_location_id != target.id)
    if task.done_qty == task.quantity:
        task.status, task.done_at = "done", utcnow()
    db.add(RequestDedupe(tenant_id=user.tenant_id, scope="putaway", event_id=body.event_id, fingerprint=fingerprint))
    if task.source_type == "inbound":
        inbound = db.get(InboundOrder, task.source_id)
        if inbound:
            db.flush()
            _close_if_put_away(db, inbound)
    db.commit()
    return {"duplicate": False, "task": task_dict(db, task), "deviated_from_suggestion": deviated}


@router.get("/putaway/suggest")
def putaway_suggest(sku: str, quantity: int = 1, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    item = resolve_sku(db, user.tenant_id, sku)
    loc = suggest_putaway(db, user.tenant_id, item, max(1, quantity))
    return {"sku": item.sku, "location_code": loc.code if loc else None}


@router.post("/inbound/{inbound_id}/resolve-exceptions")
def resolve_inbound_exceptions(inbound_id: str, note: str = "", user: User = Depends(require_roles("admin")),
                               db: Session = Depends(db_session)):
    row = _inbound(db, user, inbound_id)
    resolve_exceptions(db, user.tenant_id, "inbound", row.id, note or "resolved", user.id)
    db.commit()
    return {"ok": True}
