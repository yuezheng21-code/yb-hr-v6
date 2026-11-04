"""Handling units for dropship inbound (一件代发来货): every ASN is a container; pallets and cartons
under it carry printed marks so receiving is scan-driven.

Arrival modes and how they map onto the container → pallet → carton model:
  · container (整柜拆柜)   — gate-in photo, pallet marks optional, carton marks, empty-container photo
  · pallet / ltl (散托/零担) — pallet marks ``ASN|CLIENT|P01`` printed by the client or at arrival
  · parcel (快递箱)         — each parcel is a carton; tracking numbers on the ASN
  · mixed_carton (混装箱)   — carton mark ``ASN|C001|MIX|n`` with a contents list; must be opened and counted
  · fba_return / removal / transfer / walk_in — same flow, source recorded on the ASN
  · unplanned (无预报来货)   — logged with photos, held until the client claims it with the reference

Carton marks ``ASN|C001|SKU|qty`` let one scan receive a full carton. Every 10th carton (stable per
code) is a sample: the PDA must open it and enter the counted quantity before it is accepted.
"""
from __future__ import annotations

import hashlib
import json
import math
from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from main import SKU, User, current_user, db_session, require_roles, utcnow
from ext.common import as_dict, bad, client_scope, get_client, new_no, raise_exception, resolve_exceptions, resolve_sku
from ext.inbound import ReceiveIn, _apply_lines, _inbound, inbound_dict, receive, InboundLineIn
from ext.labels import copies_with_spare, label_response, record_print, render, resolve_output
from ext.models import HandlingUnit, InboundLine, InboundOrder, VasOrder
from ext.photos import attach_photos, photo_list

router = APIRouter(prefix="/api/v2", tags=["wms handling units"])

SAMPLE_EVERY = 10


def sample_required(code: str) -> bool:
    return int(hashlib.sha256(code.encode()).hexdigest(), 16) % SAMPLE_EVERY == 0


def unit_dict(db: Session, hu: HandlingUnit) -> dict:
    d = as_dict(hu, "id", "code", "hu_type", "seq_no", "client_code", "dest", "expected_qty", "received_qty", "status",
                "print_count", "received_at", "parent_id")
    d["contents"] = json.loads(hu.contents_json or "[]")
    d["sample_check"] = hu.hu_type == "carton" and sample_required(hu.code)
    return d


def _next_seq(db: Session, row: InboundOrder, prefix: str) -> int:
    seqs = db.scalars(select(HandlingUnit.seq_no).where(HandlingUnit.container_type == "inbound",
                                                        HandlingUnit.container_id == row.id)).all()
    nums = [int(s[1:]) for s in seqs if s.startswith(prefix) and s[1:].isdigit()]
    return (max(nums) if nums else 0) + 1


def _editable(row: InboundOrder) -> None:
    if row.status in ("received", "closed", "cancelled"):
        bad(409, f"Inbound {row.asn_no} is {row.status}")


# ── carton & pallet marks ────────────────────────────────────────────────────

@router.post("/inbound/{inbound_id}/cartons/generate")
def generate_cartons(inbound_id: str, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    """One single-SKU carton mark per box, from each line's units_per_box (last box takes the rest)."""
    row = _inbound(db, user, inbound_id, lock=True)
    _editable(row)
    created, skipped = [], []
    seq = _next_seq(db, row, "C")
    for line in db.scalars(select(InboundLine).where(InboundLine.inbound_id == row.id).order_by(InboundLine.sku)).all():
        if not line.units_per_box:
            skipped.append(f"{line.sku}: no units per box")
            continue
        if db.scalar(select(HandlingUnit.id).where(HandlingUnit.container_type == "inbound", HandlingUnit.container_id == row.id,
                                                   HandlingUnit.sku_id == line.sku_id, HandlingUnit.status != "void").limit(1)):
            skipped.append(f"{line.sku}: marks already exist")
            continue
        boxes = math.ceil(line.expected_qty / line.units_per_box)
        for k in range(boxes):
            qty = min(line.units_per_box, line.expected_qty - k * line.units_per_box)
            hu = HandlingUnit(tenant_id=user.tenant_id, code=f"{row.asn_no}|C{seq:03d}|{line.sku}|{qty}", hu_type="carton",
                              container_type="inbound", container_id=row.id, client_code=row.client_code, dest="STOCK",
                              seq_no=f"C{seq:03d}", sku_id=line.sku_id, expected_qty=qty,
                              contents_json=json.dumps([{"sku": line.sku, "quantity": qty}]))
            db.add(hu)
            created.append(hu)
            seq += 1
    db.flush()
    if not row.boxes_expected:
        row.boxes_expected = len(created)
    db.commit()
    return {"created": len(created), "skipped": skipped, "units": [unit_dict(db, x) for x in created]}


class MixedItem(BaseModel):
    sku: str = Field(min_length=1, max_length=160)
    quantity: int = Field(gt=0, le=100000)


class MixedCartonIn(BaseModel):
    items: list[MixedItem] = Field(min_length=1, max_length=200)
    count: int = Field(default=1, ge=1, le=500)


@router.post("/inbound/{inbound_id}/cartons/mixed", status_code=201)
def mixed_cartons(inbound_id: str, body: MixedCartonIn, user: User = Depends(require_roles("admin", "client")),
                  db: Session = Depends(db_session)):
    """混装箱: identical mixed cartons; each is opened and counted at receiving."""
    row = _inbound(db, user, inbound_id, lock=True)
    _editable(row)
    contents = []
    for item in body.items:
        sku = resolve_sku(db, user.tenant_id, item.sku, row.client_code)
        if sku.client_code != row.client_code:
            bad(403, f"{sku.sku} does not belong to client {row.client_code}")
        if not db.scalar(select(InboundLine.id).where(InboundLine.inbound_id == row.id, InboundLine.sku_id == sku.id)):
            bad(422, f"{sku.sku} is not on this ASN; add it to the ASN lines first")
        contents.append({"sku": sku.sku, "quantity": item.quantity})
    total = sum(x["quantity"] for x in contents)
    seq = _next_seq(db, row, "C")
    created = []
    for k in range(body.count):
        hu = HandlingUnit(tenant_id=user.tenant_id, code=f"{row.asn_no}|C{seq + k:03d}|MIX|{total}", hu_type="carton",
                          container_type="inbound", container_id=row.id, client_code=row.client_code, dest="STOCK",
                          seq_no=f"C{seq + k:03d}", expected_qty=total, contents_json=json.dumps(contents))
        db.add(hu)
        created.append(hu)
    db.commit()
    return {"created": len(created), "units": [unit_dict(db, x) for x in created]}


class PalletMarksIn(BaseModel):
    count: int = Field(gt=0, le=200)


@router.post("/inbound/{inbound_id}/pallets", status_code=201)
def pallet_marks(inbound_id: str, body: PalletMarksIn, user: User = Depends(require_roles("admin", "client", "worker")),
                 db: Session = Depends(db_session)):
    row = _inbound(db, user, inbound_id, lock=True)
    _editable(row)
    seq = _next_seq(db, row, "P")
    created = []
    for k in range(body.count):
        hu = HandlingUnit(tenant_id=user.tenant_id, code=f"{row.asn_no}|{row.client_code}|P{seq + k:02d}", hu_type="pallet",
                          container_type="inbound", container_id=row.id, client_code=row.client_code,
                          dest=row.client_code, seq_no=f"P{seq + k:02d}")
        db.add(hu)
        created.append(hu)
    db.commit()
    return {"created": len(created), "units": [unit_dict(db, x) for x in created]}


@router.get("/inbound/{inbound_id}/units")
def list_units(inbound_id: str, user: User = Depends(current_user), db: Session = Depends(db_session)):
    row = _inbound(db, user, inbound_id)
    rows = db.scalars(select(HandlingUnit).where(HandlingUnit.container_type == "inbound", HandlingUnit.container_id == row.id)
                      .order_by(HandlingUnit.hu_type, HandlingUnit.seq_no)).all()
    return [unit_dict(db, x) for x in rows]


def _unit(db: Session, user: User, code: str, *, lock: bool = False) -> HandlingUnit:
    code = (code or "").strip()
    stmt = select(HandlingUnit).where(HandlingUnit.tenant_id == user.tenant_id, HandlingUnit.container_type == "inbound")
    hu = db.scalar((stmt.where(HandlingUnit.code == code)).with_for_update() if lock else stmt.where(HandlingUnit.code == code))
    if hu is None:
        hu = db.scalar(stmt.where(func.upper(HandlingUnit.code) == code.upper()))
    if hu is None or (user.role == "client" and hu.client_code != user.client_code):
        bad(404, f"Mark {code} not found")
    return hu


@router.get("/units/{code}")
def get_unit(code: str, user: User = Depends(current_user), db: Session = Depends(db_session)):
    hu = _unit(db, user, code)
    row = db.get(InboundOrder, hu.container_id)
    return {**unit_dict(db, hu), "asn": {"id": row.id, "asn_no": row.asn_no, "status": row.status}}


@router.post("/units/{code}/void")
def void_unit(code: str, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    hu = _unit(db, user, code, lock=True)
    if hu.status != "created":
        bad(409, "Only unreceived marks can be voided")
    hu.status = "void"
    db.commit()
    return unit_dict(db, hu)


@router.get("/inbound/{inbound_id}/labels")
def inbound_labels(inbound_id: str, kind: str = "carton", codes: str = "", language: str = "", dpi: int = 0,
                   profile_id: str = "", reason: str = "", user: User = Depends(current_user), db: Session = Depends(db_session)):
    row = _inbound(db, user, inbound_id)
    if kind not in ("carton", "pallet"):
        bad(422, "kind must be carton or pallet")
    stmt = select(HandlingUnit).where(HandlingUnit.container_type == "inbound", HandlingUnit.container_id == row.id,
                                      HandlingUnit.hu_type == kind, HandlingUnit.status != "void")
    if codes:
        stmt = stmt.where(HandlingUnit.code.in_([x.strip() for x in codes.split(",") if x.strip()]))
    else:
        stmt = stmt.where(HandlingUnit.print_count == 0)
    units = db.scalars(stmt.order_by(HandlingUnit.seq_no)).all()
    if not units:
        bad(422, "Nothing to print (all marks printed already); select marks to reprint with a reason")
    if any(u.print_count for u in units) and not reason.strip():
        bad(409, "Some of these marks were printed before; give a reason for the reprint (补打原因)")
    lang, dpi_, dark = resolve_output(db, user.tenant_id, profile_id, language, dpi)
    total = db.scalar(select(func.count(HandlingUnit.id)).where(HandlingUnit.container_type == "inbound",
        HandlingUnit.container_id == row.id, HandlingUnit.hu_type == kind, HandlingUnit.status != "void")) or 0
    items = []
    for u in units:
        parts = u.code.split("|")
        if kind == "carton":
            items.append({"code": u.code, "asn": row.asn_no, "client": row.client_code, "carton": u.seq_no,
                          "sku": parts[2] if len(parts) > 2 else "", "qty": str(u.expected_qty), "of": f"{int(u.seq_no[1:])}/{total}"})
        else:
            items.append({"code": u.code, "dest": row.client_code, "container": row.container_no or row.asn_no,
                          "pallet": u.seq_no, "date": row.expected_at.date().isoformat() if row.expected_at else "",
                          "client": row.client_code})
    content, media = render(kind, items, lang, dpi_, 1, dark, title=f"{row.asn_no} {kind} marks")
    job = record_print(db, user, "inbound", row.id, kind, lang, dpi_, len(items), reason=reason, require_reason=False)
    for u in units:
        u.print_count += 1
    db.commit()
    return label_response(content, media, job, f"{row.asn_no}-{kind}s")


# ── receive by carton mark (扫箱唛收货) ─────────────────────────────────────────

class CartonReceiveIn(BaseModel):
    code: str = Field(min_length=3, max_length=200)
    event_id: str = Field(default="", max_length=160)  # receipts are keyed by the carton itself
    counted_qty: Optional[int] = Field(default=None, ge=0, le=100000)  # sample / doubt: opened and counted
    damaged_qty: int = Field(default=0, ge=0, le=100000)
    lot_code: str = Field(default="", max_length=120)
    expiry_date: Optional[date] = None
    pallet_code: str = Field(default="", max_length=200)
    items: list[MixedItem] = Field(default_factory=list, max_length=200)  # mixed carton: counted contents
    override_reason: str = Field(default="", max_length=300)


@router.post("/inbound/receive-carton")
def receive_carton(body: CartonReceiveIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    hu = _unit(db, user, body.code, lock=True)
    if hu.hu_type != "carton":
        bad(422, "That is a pallet mark; scan the carton mark")
    if hu.status == "void":
        bad(409, "This carton mark is void")
    if hu.status == "received":
        bad(409, f"Carton {hu.seq_no} was already received at {hu.received_at:%Y-%m-%d %H:%M} (duplicate scan, not counted)")
    row = db.get(InboundOrder, hu.container_id)
    from ext.hrsync import gate_inbound  # P0-4: check the worker before a carton difference is raised (a refusal commits)
    gate_inbound(db, user, row, "receive")
    parent = None
    if body.pallet_code:
        parent = _unit(db, user, body.pallet_code)
        if parent.hu_type != "pallet" or parent.container_id != row.id:
            bad(409, "The pallet mark belongs to another inbound order")
    contents = json.loads(hu.contents_json or "[]")
    mixed = len(hu.code.split("|")) > 2 and hu.code.split("|")[2] == "MIX"
    if mixed:
        if not body.items:
            bad(409, "Mixed carton: open it and scan / count every SKU inside (混装箱必须开箱逐一清点)")
        counted = {}
        for item in body.items:
            sku = resolve_sku(db, user.tenant_id, item.sku, row.client_code)
            counted[sku.sku] = counted.get(sku.sku, 0) + item.quantity
    else:
        if sample_required(hu.code) and body.counted_qty is None:
            bad(409, f"Sample carton (抽检箱): open carton {hu.seq_no} and enter the counted quantity")
        counted = {contents[0]["sku"]: hu.expected_qty if body.counted_qty is None else body.counted_qty}
    advised = {c["sku"]: c["quantity"] for c in contents}
    diffs = {s: counted.get(s, 0) - advised.get(s, 0) for s in set(counted) | set(advised) if counted.get(s, 0) != advised.get(s, 0)}
    for sku_code in counted:
        sku = resolve_sku(db, user.tenant_id, sku_code, row.client_code)
        if sku.lot_control and not body.lot_code.strip():
            bad(422, f"{sku.sku} is lot controlled: scan or enter the lot number")
        if sku.expiry_control and not body.expiry_date:
            bad(422, f"{sku.sku} is expiry controlled: enter the expiry date")
    if diffs:
        raise_exception(db, user.tenant_id, "carton_qty_mismatch",
            f"{row.asn_no} carton {hu.seq_no}: " + ", ".join(f"{s} {d:+d}" for s, d in diffs.items()),
            dedupe_key=f"carton-diff:{hu.id}", ref_type="inbound", ref_id=row.id, ref_no=row.asn_no,
            client_code=row.client_code, needs_client=True)
    results = []
    damaged_left = body.damaged_qty
    for sku_code, qty in sorted(counted.items()):
        damaged = min(damaged_left, qty)
        damaged_left -= damaged
        if qty <= 0:
            continue
        # receive() commits per item; the event id is derived from the carton, so a retry after a
        # failure part-way through never books an item twice
        results.append(receive(row.id, ReceiveIn(event_id=f"carton:{hu.id}:{sku_code}"[:160], sku=sku_code,
                                                 quantity=qty - damaged, damaged_qty=damaged, lot_code=body.lot_code,
                                                 expiry_date=body.expiry_date, box_no=hu.seq_no,
                                                 override_reason=body.override_reason), user, db))
    hu = db.get(HandlingUnit, hu.id)
    hu.status, hu.received_at, hu.received_by, hu.receive_mode = "received", utcnow(), user.id, "label"
    hu.received_qty = sum(counted.values())
    if parent:
        parent = db.get(HandlingUnit, parent.id)
        hu.parent_id = parent.id
        if parent.status == "created":
            parent.status, parent.received_at, parent.received_by = "received", utcnow(), user.id
    db.commit()
    return {"unit": unit_dict(db, hu), "differences": diffs, "receipts": results}


# ── unplanned arrivals (无预报来货) ────────────────────────────────────────────

class UnplannedIn(BaseModel):
    reference: str = Field(min_length=3, max_length=200)  # tracking / container / B/L number on the goods
    carrier: str = Field(default="", max_length=80)
    boxes: int = Field(default=0, ge=0, le=100000)
    pallets: int = Field(default=0, ge=0, le=1000)
    notes: str = Field(default="", max_length=2000)
    photo_ids: list[str] = Field(min_length=1, max_length=20)


@router.post("/inbound/unplanned", status_code=201)
def register_unplanned(body: UnplannedIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    ref = body.reference.strip().upper()
    open_asn = db.scalar(select(InboundOrder).where(InboundOrder.tenant_id == user.tenant_id,
        (InboundOrder.container_no == ref) | (InboundOrder.asn_no == ref) | InboundOrder.tracking_nos.contains(ref),
        InboundOrder.status.in_(["draft", "submitted"])))
    if open_asn:
        bad(409, f"This reference matches ASN {open_asn.asn_no} of {open_asn.client_code}; check it in there instead")
    row = InboundOrder(tenant_id=user.tenant_id, asn_no=new_no("UNP"), client_code="", inbound_type="walk_in", source="unplanned",
                       carrier=body.carrier, tracking_nos=ref, boxes_received=body.boxes, pallets_expected=body.pallets,
                       notes=body.notes, status="arrived", arrived_at=utcnow(), created_by=user.id)
    db.add(row)
    db.flush()
    attach_photos(db, user, body.photo_ids, ref_type="inbound", ref_id=row.id, client_code="", required_kinds=("unplanned",))
    raise_exception(db, user.tenant_id, "inbound_unplanned",
        f"Unplanned goods {ref} ({body.boxes} boxes, {body.pallets} pallets) held in receiving until a client claims them",
        dedupe_key=f"unplanned:{row.id}", ref_type="inbound", ref_id=row.id, ref_no=row.asn_no)
    db.commit()
    return inbound_dict(db, row, detail=True)


@router.get("/inbound/unplanned/list")
def list_unplanned(user: User = Depends(current_user), db: Session = Depends(db_session)):
    rows = db.scalars(select(InboundOrder).where(InboundOrder.tenant_id == user.tenant_id, InboundOrder.source == "unplanned",
                                                 InboundOrder.client_code == "").order_by(InboundOrder.created_at.desc())).all()
    if user.role == "client":  # clients see enough to recognise their goods, not other clients' details
        return [{"id": r.id, "asn_no": r.asn_no, "reference": r.tracking_nos, "carrier": r.carrier, "boxes": r.boxes_received,
                 "arrived_at": r.arrived_at.isoformat() if r.arrived_at else None} for r in rows]
    return [{**inbound_dict(db, r), "photos": photo_list(db, "inbound", r.id)} for r in rows]


class ClaimIn(BaseModel):
    reference: str = Field(min_length=3, max_length=200)
    client_code: str = Field(default="", max_length=100)
    lines: list[InboundLineIn] = Field(min_length=1, max_length=2000)


@router.post("/inbound/unplanned/{inbound_id}/claim")
def claim_unplanned(inbound_id: str, body: ClaimIn, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    """The client proves ownership with the full reference and declares the contents."""
    row = db.scalar(select(InboundOrder).where(InboundOrder.id == inbound_id, InboundOrder.tenant_id == user.tenant_id,
                                               InboundOrder.source == "unplanned").with_for_update())
    if row is None or row.client_code:
        bad(404, "Unplanned arrival not found or already claimed")
    if body.reference.strip().upper() != row.tracking_nos.strip().upper():
        bad(403, "The reference does not match the goods; enter the full tracking / container number")
    code = client_scope(user, body.client_code)
    if not code:
        bad(422, "client_code is required")
    get_client(db, user.tenant_id, code)
    row.client_code = code
    _apply_lines(db, user, row, body.lines)
    from ext.models import Photo
    for p in db.scalars(select(Photo).where(Photo.ref_type == "inbound", Photo.ref_id == row.id)).all():
        p.client_code = code
    resolve_exceptions(db, user.tenant_id, "inbound", row.id, f"claimed by {code}", user.id)
    db.commit()
    return inbound_dict(db, row, detail=True)


# ── product / location labels (商品标 / 库位标) ───────────────────────────────

class SkuLabelIn(BaseModel):
    sku: str = Field(min_length=1, max_length=160)
    template: str = "fnsku"
    quantity: int = Field(default=1, ge=1, le=5000)
    language: str = ""
    dpi: int = 0
    profile_id: str = ""
    origin: str = Field(default="", max_length=40)


TEMPLATE_CODE = {"fnsku": "fnsku", "ean13": "barcode", "upca": "barcode", "wfs": "barcode", "temu": "sku", "sku": "sku"}


def sku_label_item(sku: SKU, template: str, origin: str = "") -> dict:
    field = TEMPLATE_CODE.get(template)
    if field is None:
        bad(422, f"Template {template} is not a product label")
    code = getattr(sku, field) or ""
    if not code:
        bad(422, f"{sku.sku} has no {'FNSKU' if field == 'fnsku' else 'barcode'} in the product master; add it before printing")
    return {"code": code, "title": sku.title, "sku": sku.sku, "origin": origin or ("Made in China" if template == "temu" else "")}


@router.post("/labels/sku")
def print_sku_labels(body: SkuLabelIn, user: User = Depends(current_user), db: Session = Depends(db_session)):
    sku = resolve_sku(db, user.tenant_id, body.sku, user.client_code if user.role == "client" else "")
    if user.role == "client" and sku.client_code != user.client_code:
        bad(404, "SKU not found")
    item = sku_label_item(sku, body.template, body.origin)
    lang, dpi, dark = resolve_output(db, user.tenant_id, body.profile_id, body.language, body.dpi)
    content, media = render(body.template, [item], lang, dpi, body.quantity, dark, title=f"{sku.sku} labels")
    job = record_print(db, user, "sku", sku.id, body.template, lang, dpi, body.quantity, code=item["code"], require_reason=False)
    db.commit()
    return label_response(content, media, job, f"{sku.sku}-{body.template}")


class LocationLabelIn(BaseModel):
    codes: list[str] = Field(min_length=1, max_length=2000)
    language: str = ""
    dpi: int = 0
    profile_id: str = ""


@router.post("/labels/locations")
def print_location_labels(body: LocationLabelIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    from main import WarehouseLocation
    items = []
    for code in body.codes:
        loc = db.scalar(select(WarehouseLocation).where(WarehouseLocation.tenant_id == user.tenant_id,
                                                        WarehouseLocation.code == code.strip().upper()))
        if loc is None:
            bad(404, f"Location {code} not found")
        items.append({"code": loc.code})
    lang, dpi, dark = resolve_output(db, user.tenant_id, body.profile_id, body.language, body.dpi)
    content, media = render("location", items, lang, dpi, 1, dark, title="locations")
    return label_response(content, media, None, "locations")


# ── relabel VAS labels (换标打印) ──────────────────────────────────────────────

class VasLabelIn(BaseModel):
    template: str = "fnsku"
    spare_pct: float = Field(default=2, ge=0, le=50)
    language: str = ""
    dpi: int = 0
    profile_id: str = ""
    reason: str = Field(default="", max_length=300)
    origin: str = Field(default="", max_length=40)


@router.post("/vas/{vas_id}/labels")
def print_vas_labels(vas_id: str, body: VasLabelIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    """New labels for a relabel order: quantity still to do + spare; reprints need a reason."""
    vas = db.scalar(select(VasOrder).where(VasOrder.id == vas_id, VasOrder.tenant_id == user.tenant_id))
    if vas is None:
        bad(404, "VAS order not found")
    if vas.service_type != "relabel" or not vas.target_sku_id:
        bad(409, "Label printing belongs to relabel orders with a target SKU")
    if vas.status not in ("requested", "in_progress"):
        bad(409, f"VAS order is {vas.status}")
    target = db.get(SKU, vas.target_sku_id)
    item = sku_label_item(target, body.template, body.origin)
    labels = copies_with_spare(vas.quantity - vas.done_qty, body.spare_pct)
    lang, dpi, dark = resolve_output(db, user.tenant_id, body.profile_id, body.language, body.dpi)
    content, media = render(body.template, [item], lang, dpi, labels, dark, title=f"{vas.vas_no} labels")
    job = record_print(db, user, "vas", vas.id, body.template, lang, dpi, labels, code=item["code"], reason=body.reason)
    db.commit()
    return label_response(content, media, job, f"{vas.vas_no}-{body.template}")
