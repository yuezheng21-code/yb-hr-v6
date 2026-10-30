"""Inbound booking (入仓预约) and dock scheduling (月台调度) — two different things, linked on the day.

Inbound booking is planning: a client, shipping line or haulier asks for a receiving slot; the
warehouse schedules it within its receiving capacity (slot rules per weekday window) and issues a
booking number; the requester confirms. A booking binds the ASN / transload container, the
container number and / or the plate. Parcels do not book slots: their tracking numbers are forecast
on the ASN and every parcel is scanned and checked against that list on arrival.

Dock scheduling is the live yard: today's confirmed bookings appear on the dock board; a vehicle that
checks in waits in the waiting area until the warehouse assigns a dock; the dock is occupied while
the vehicle is worked (with the ASN / container progress), the driver is told when the work is done
and the dock is released when the driver checks out. A dropped container (full or empty) keeps its
dock occupied (or is parked in the yard); a pickup driver is sent straight to that dock and the dock is
released when the driver checks out.

Error-proofing:
· slots never exceed the configured capacity (admin override with reason)
· a booking only binds the client's own ASN / container, one active booking per ASN and container
· check-in needs a confirmed booking for today (admin override), the container must match the
  booking; early / late arrivals and walk-ins are flagged
· one dock — one vehicle / container; frozen docks cannot be assigned; one active visit per vehicle
· parcels: duplicates refused, parcels not forecast flagged for the client, missing ones reported
· monitors: no-shows, long waits, done-but-not-checked-out, long-dropped containers
"""
from __future__ import annotations

import re
import secrets
from datetime import date, datetime, time, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

import main
from main import User, WarehouseLocation, current_user, db_session, require_roles, utcnow
from ext.common import as_dict, bad, client_scope, get_client, new_no, raise_exception
from ext.inbound import container_check_digit_ok
from ext.models import (InboundBooking, InboundOrder, InboundParcel, SlotRule, TransloadContainer, YardVisit)
from ext.outbound import WAREHOUSE_TZ

router = APIRouter(prefix="/api/v2", tags=["wms booking & yard"])

ACTIVE_BOOKING = ("requested", "scheduled", "confirmed", "arrived")
OCCUPYING = ("at_dock", "done", "dropped")
ON_SITE = ("waiting", "at_dock", "done")
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def norm(v: str) -> str:
    return re.sub(r"[\s\-]", "", (v or "")).upper()


def local_dt(day: date, hhmm: str) -> datetime:
    h, m = map(int, hhmm.split(":"))
    return datetime.combine(day, time(h, m), tzinfo=WAREHOUSE_TZ)


def local_today() -> date:
    return datetime.now(WAREHOUSE_TZ).date()


# ── slot capacity (作业能力) ───────────────────────────────────────────────────

class SlotRuleIn(BaseModel):
    weekday: int = Field(ge=0, le=6)
    start: str
    end: str
    cargo_type: str = Field(default="any", pattern=r"^(container|truck|any)$")
    capacity: int = Field(ge=0, le=100)
    active: bool = True


@router.get("/booking-slot-rules")
def list_rules(user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    return [as_dict(r) for r in db.scalars(select(SlotRule).where(SlotRule.tenant_id == user.tenant_id)
                                           .order_by(SlotRule.weekday, SlotRule.start)).all()]


@router.put("/booking-slot-rules")
def replace_rules(body: list[SlotRuleIn], user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    """Replace the whole capacity plan (e.g. Mon–Fri 08–10 / 10–12 / 13–15 / 15–17, 2 containers each)."""
    for r in body:
        if not (TIME_RE.match(r.start) and TIME_RE.match(r.end)) or r.start >= r.end:
            bad(422, f"Invalid window {r.start}–{r.end}")
    days: dict[tuple[int, str], list[SlotRuleIn]] = {}
    for r in body:
        days.setdefault((r.weekday, r.cargo_type), []).append(r)
    for (wd, cargo), rules in days.items():
        rules.sort(key=lambda x: x.start)
        for a, b2 in zip(rules, rules[1:]):
            if b2.start < a.end:
                bad(422, f"Overlapping windows on weekday {wd} ({cargo}): {a.start}–{a.end} / {b2.start}–{b2.end}")
    for old in db.scalars(select(SlotRule).where(SlotRule.tenant_id == user.tenant_id)).all():
        db.delete(old)
    for r in body:
        db.add(SlotRule(tenant_id=user.tenant_id, **r.model_dump()))
    db.commit()
    return list_rules(user, db)


def _cargo_class(cargo_type: str) -> str:
    return "container" if cargo_type == "container" else "truck"


def slots_for(db: Session, tenant_id: str, day: date, cargo_type: str, exclude_booking: str = "") -> list[dict]:
    cls = _cargo_class(cargo_type)
    rules = db.scalars(select(SlotRule).where(SlotRule.tenant_id == tenant_id, SlotRule.weekday == day.weekday(),
                                              SlotRule.active.is_(True), SlotRule.cargo_type.in_([cls, "any"]))
                       .order_by(SlotRule.start)).all()
    out = []
    for r in rules:
        start, end = local_dt(day, r.start), local_dt(day, r.end)
        used_stmt = select(func.count(InboundBooking.id)).where(InboundBooking.tenant_id == tenant_id,
            InboundBooking.status.in_(["scheduled", "confirmed", "arrived", "completed"]),
            InboundBooking.slot_start >= start, InboundBooking.slot_start < end, InboundBooking.id != exclude_booking)
        if r.cargo_type != "any":
            used_stmt = used_stmt.where(InboundBooking.cargo_type.in_(["container"] if cls == "container" else ["truck", "van"]))
        used = db.scalar(used_stmt) or 0
        out.append({"rule_id": r.id, "date": day.isoformat(), "start": r.start, "end": r.end, "cargo_type": r.cargo_type,
                    "capacity": r.capacity, "used": used, "free": max(0, r.capacity - used),
                    "past": end <= datetime.now(WAREHOUSE_TZ)})
    return out


@router.get("/booking-slots")
def available_slots(day: date, cargo_type: str = "container", days: int = Query(default=1, ge=1, le=14),
                    user: User = Depends(current_user), db: Session = Depends(db_session)):
    out = []
    for i in range(days):
        out += slots_for(db, user.tenant_id, day + timedelta(days=i), cargo_type)
    if user.role == "client":
        out = [{k: s[k] for k in ("date", "start", "end", "free", "past")} for s in out]
    return out


# ── bookings ────────────────────────────────────────────────────────────────

def booking_dict(db: Session, b: InboundBooking) -> dict:
    d = as_dict(b)
    if b.slot_start:
        d["slot_local"] = (f"{main.as_utc(b.slot_start).astimezone(WAREHOUSE_TZ):%Y-%m-%d %H:%M}–"
                           f"{main.as_utc(b.slot_end).astimezone(WAREHOUSE_TZ):%H:%M}")
    asn = db.get(InboundOrder, b.inbound_id) if b.inbound_id else None
    tl = db.get(TransloadContainer, b.transload_id) if b.transload_id else None
    d["asn_no"] = asn.asn_no if asn else ""
    d["transload_no"] = tl.container_no if tl else ""
    visit = db.scalar(select(YardVisit).where(YardVisit.booking_id == b.id).order_by(YardVisit.checked_in_at.desc()))
    d["visit"] = visit_dict(db, visit) if visit else None
    return d


def _booking(db: Session, user: User, bid: str, *, lock: bool = False) -> InboundBooking:
    stmt = select(InboundBooking).where(InboundBooking.id == bid, InboundBooking.tenant_id == user.tenant_id)
    b = db.scalar(stmt.with_for_update() if lock else stmt)
    if b is None or (user.role == "client" and b.client_code != user.client_code):
        bad(404, "Booking not found")
    return b


class BookingIn(BaseModel):
    client_code: str = Field(default="", max_length=100)
    requester_type: str = Field(default="client", pattern=r"^(client|shipping_line|trucker|warehouse)$")
    requester_name: str = Field(default="", max_length=160)
    requester_contact: str = Field(default="", max_length=200)
    cargo_type: str = Field(default="container", pattern=r"^(container|truck|van)$")
    container_no: str = Field(default="", max_length=60)
    container_size: str = Field(default="", max_length=10)
    vehicle_no: str = Field(default="", max_length=40)
    asn_no: str = Field(default="", max_length=80)
    transload_no: str = Field(default="", max_length=60)
    expected_pallets: int = Field(default=0, ge=0, le=1000)
    expected_boxes: int = Field(default=0, ge=0, le=100000)
    requested_date: date
    requested_window: str = Field(default="", max_length=20)
    notes: str = Field(default="", max_length=2000)


@router.post("/bookings", status_code=201)
def create_booking(body: BookingIn, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    code = client_scope(user, body.client_code)
    if not code:
        bad(422, "client_code is required")
    get_client(db, user.tenant_id, code)
    if body.requested_date < local_today():
        bad(422, "The requested date is in the past")
    container, plate = norm(body.container_no), norm(body.vehicle_no)
    asn = tl = None
    if body.asn_no:
        asn = db.scalar(select(InboundOrder).where(InboundOrder.tenant_id == user.tenant_id, InboundOrder.asn_no == body.asn_no.strip().upper()))
        if asn is None or asn.client_code != code:
            bad(404, f"ASN {body.asn_no} not found for client {code}")
        if asn.status not in ("draft", "submitted"):
            bad(409, f"ASN {asn.asn_no} is {asn.status}; only advised, not yet arrived ASNs can be booked")
        if asn.container_no:
            if container and container != asn.container_no:
                bad(409, f"Container {container} does not match ASN {asn.asn_no} ({asn.container_no})")
            container = asn.container_no
    if body.transload_no:
        tl = db.scalar(select(TransloadContainer).where(TransloadContainer.tenant_id == user.tenant_id,
                       func.upper(TransloadContainer.container_no) == norm(body.transload_no), TransloadContainer.status == "forecast"))
        if tl is None or tl.client_code != code:
            bad(404, f"Transload container {body.transload_no} not found (or already arrived) for client {code}")
        container = container or tl.container_no
    if body.cargo_type == "container":
        if not container:
            bad(422, "Container bookings need the container number (or a bound ASN / transload container)")
        if re.fullmatch(r"[A-Z]{4}\d{7}", container) and not container_check_digit_ok(container):
            bad(422, f"Container number {container} fails the ISO 6346 check digit")
    elif not (plate or asn or tl):
        bad(422, "Truck bookings need the plate number or a bound ASN")
    for field, value in (("inbound_id", asn.id if asn else None), ("transload_id", tl.id if tl else None), ("container_no", container)):
        if value and db.scalar(select(InboundBooking.booking_no).where(InboundBooking.tenant_id == user.tenant_id,
                getattr(InboundBooking, field) == value, InboundBooking.status.in_(ACTIVE_BOOKING))):
            bad(409, f"There is already an active booking for this {field.replace('_id', '').replace('_', ' ')}")
    b = InboundBooking(tenant_id=user.tenant_id, booking_no=new_no("BK"), client_code=code, requester_type=body.requester_type,
                       requester_name=body.requester_name or (code if body.requester_type == "client" else ""),
                       requester_contact=body.requester_contact, cargo_type=body.cargo_type, container_no=container,
                       container_size=body.container_size.upper() or (asn.container_size if asn else ""), vehicle_no=plate,
                       inbound_id=asn.id if asn else None, transload_id=tl.id if tl else None, expected_pallets=body.expected_pallets,
                       expected_boxes=body.expected_boxes or (asn.boxes_expected if asn else 0), requested_date=body.requested_date,
                       requested_window=body.requested_window, notes=body.notes, created_by=user.id)
    db.add(b)
    db.commit()
    return booking_dict(db, b)


@router.get("/bookings")
def list_bookings(day: Optional[date] = None, status: str = "", user: User = Depends(current_user), db: Session = Depends(db_session)):
    stmt = select(InboundBooking).where(InboundBooking.tenant_id == user.tenant_id)
    if user.role == "client":
        stmt = stmt.where(InboundBooking.client_code == user.client_code)
    if status:
        stmt = stmt.where(InboundBooking.status.in_(status.split(",")))
    if day:
        start = local_dt(day, "00:00")
        stmt = stmt.where(((InboundBooking.slot_start >= start) & (InboundBooking.slot_start < start + timedelta(days=1)))
                          | ((InboundBooking.slot_start.is_(None)) & (InboundBooking.requested_date == day)))
    rows = db.scalars(stmt.order_by(InboundBooking.slot_start.is_(None), InboundBooking.slot_start, InboundBooking.created_at.desc()).limit(500)).all()
    return [booking_dict(db, b) for b in rows]


class ScheduleIn(BaseModel):
    day: date
    start: str
    override_reason: str = Field(default="", max_length=300)


@router.post("/bookings/{bid}/schedule")
def schedule_booking(bid: str, body: ScheduleIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    """Assign a receiving slot within capacity; the requester then confirms it."""
    b = _booking(db, user, bid, lock=True)
    if b.status not in ("requested", "scheduled", "confirmed"):
        bad(409, f"Booking is {b.status}")
    slots = [s for s in slots_for(db, user.tenant_id, body.day, b.cargo_type, exclude_booking=b.id) if s["start"] == body.start]
    if not slots:
        bad(409, f"No receiving window starts at {body.start} on {body.day} for {b.cargo_type}; configure the slot plan first")
    slot = slots[0]
    if slot["past"]:
        bad(409, "This window is already over")
    if slot["free"] <= 0:
        if not body.override_reason.strip():
            bad(409, f"Window {slot['start']}–{slot['end']} is full ({slot['used']}/{slot['capacity']}); choose another or override with a reason")
        b.capacity_override = body.override_reason.strip()
    b.slot_start, b.slot_end = local_dt(body.day, slot["start"]), local_dt(body.day, slot["end"])
    b.status, b.scheduled_by, b.confirmed_at, b.confirmed_by = "scheduled", user.id, None, ""
    from ext.openapi import emit
    emit(db, user.tenant_id, b.client_code, "booking.scheduled", {"booking_no": b.booking_no, "slot": booking_dict(db, b)["slot_local"]})
    db.commit()
    return booking_dict(db, b)


class ConfirmIn(BaseModel):
    confirmed_by: str = Field(default="", max_length=120)  # staff confirming for a shipping line / haulier (phone, e-mail)


@router.post("/bookings/{bid}/confirm")
def confirm_booking(bid: str, body: ConfirmIn, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    b = _booking(db, user, bid, lock=True)
    if b.status != "scheduled":
        bad(409, "Only a scheduled slot can be confirmed" if b.status != "confirmed" else "Already confirmed")
    if user.role == "admin" and not body.confirmed_by.strip():
        bad(422, "Who confirmed the slot (name / channel)?")
    b.status, b.confirmed_at = "confirmed", utcnow()
    b.confirmed_by = body.confirmed_by.strip() if user.role == "admin" else f"client {user.username}"
    db.commit()
    return booking_dict(db, b)


class DeclineIn(BaseModel):
    reason: str = Field(min_length=2, max_length=300)
    requested_date: Optional[date] = None
    requested_window: str = Field(default="", max_length=20)


@router.post("/bookings/{bid}/decline")
def decline_slot(bid: str, body: DeclineIn, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    """The requester cannot make the offered slot: back to the planning queue with a new wish."""
    b = _booking(db, user, bid, lock=True)
    if b.status not in ("scheduled", "confirmed"):
        bad(409, f"Booking is {b.status}")
    b.status, b.slot_start, b.slot_end, b.confirmed_at = "requested", None, None, None
    if body.requested_date:
        b.requested_date = body.requested_date
    b.requested_window = body.requested_window or b.requested_window
    b.notes = (b.notes + "\n" if b.notes else "") + f"slot declined: {body.reason}"
    db.commit()
    return booking_dict(db, b)


class ReasonIn(BaseModel):
    reason: str = Field(min_length=2, max_length=300)


@router.post("/bookings/{bid}/cancel")
def cancel_booking(bid: str, body: ReasonIn, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    b = _booking(db, user, bid, lock=True)
    if b.status not in ("requested", "scheduled", "confirmed"):
        bad(409, f"Booking is {b.status}; it can no longer be cancelled")
    b.status, b.cancel_reason = ("rejected" if user.role == "admin" and b.status == "requested" else "cancelled"), body.reason
    db.commit()
    return booking_dict(db, b)


# ── parcels: forecast tracking numbers, scan check on arrival ────────────────

def advised_parcels(row: InboundOrder) -> list[str]:
    return [t for t in dict.fromkeys(norm(x) for x in re.split(r"[\s,;]+", row.tracking_nos or "")) if t]


def parcel_status(db: Session, row: InboundOrder) -> dict:
    advised = advised_parcels(row)
    scanned = db.scalars(select(InboundParcel).where(InboundParcel.inbound_id == row.id)).all()
    got = {p.tracking_no for p in scanned}
    return {"advised": len(advised), "scanned": len([p for p in scanned if p.advised]), "missing": [t for t in advised if t not in got],
            "not_advised": [p.tracking_no for p in scanned if not p.advised]}


class ParcelScanIn(BaseModel):
    tracking_no: str = Field(min_length=4, max_length=120)


@router.post("/inbound/{inbound_id}/parcel-scan")
def scan_parcel(inbound_id: str, body: ParcelScanIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    row = db.scalar(select(InboundOrder).where(InboundOrder.id == inbound_id, InboundOrder.tenant_id == user.tenant_id).with_for_update())
    if row is None:
        bad(404, "Inbound order not found")
    if not row.client_code:
        bad(409, "Unplanned arrival: the client has to claim it first")
    if row.status not in ("submitted", "arrived", "receiving"):
        bad(409, f"Inbound is {row.status}")
    tn = norm(body.tracking_no)
    if db.scalar(select(InboundParcel.id).where(InboundParcel.inbound_id == row.id, InboundParcel.tracking_no == tn)):
        bad(409, f"Parcel {tn} was already scanned on {row.asn_no} (duplicate)")
    advised = tn in advised_parcels(row)
    db.add(InboundParcel(inbound_id=row.id, tracking_no=tn, advised=advised, scanned_by=user.id))
    if row.status == "submitted":
        row.status, row.arrived_at = "arrived", utcnow()
    row.boxes_received = (row.boxes_received or 0) + 1
    if not advised:
        raise_exception(db, user.tenant_id, "parcel_not_advised", f"{row.asn_no}: parcel {tn} arrived but is not on the ASN",
                        dedupe_key=f"parcel-na:{row.id}:{tn}", ref_type="inbound", ref_id=row.id, ref_no=row.asn_no,
                        client_code=row.client_code, needs_client=True)
    db.commit()
    return {"is_advised": advised, "warning": "" if advised else f"Parcel {tn} is not on ASN {row.asn_no}", **parcel_status(db, row)}


@router.get("/inbound/{inbound_id}/parcels")
def list_parcels(inbound_id: str, user: User = Depends(current_user), db: Session = Depends(db_session)):
    row = db.scalar(select(InboundOrder).where(InboundOrder.id == inbound_id, InboundOrder.tenant_id == user.tenant_id))
    if row is None or (user.role == "client" and row.client_code != user.client_code):
        bad(404, "Inbound order not found")
    scanned = {p.tracking_no: p for p in db.scalars(select(InboundParcel).where(InboundParcel.inbound_id == row.id)).all()}
    out = [{"tracking_no": t, "advised": True, "scanned_at": scanned[t].scanned_at.isoformat() if t in scanned else None} for t in advised_parcels(row)]
    out += [{"tracking_no": p.tracking_no, "advised": False, "scanned_at": p.scanned_at.isoformat()} for p in scanned.values() if not p.advised]
    return {"asn_no": row.asn_no, "summary": parcel_status(db, row), "parcels": out}


def report_missing_parcels(db: Session, row: InboundOrder) -> None:
    """Called when receiving is finished: forecast parcels that never arrived are a client matter."""
    st = parcel_status(db, row)
    if st["advised"] and st["missing"]:
        raise_exception(db, row.tenant_id, "parcels_missing", f"{row.asn_no}: {len(st['missing'])} forecast parcel(s) did not arrive: "
                        + ", ".join(st["missing"][:30]), dedupe_key=f"parcels-missing:{row.id}", ref_type="inbound", ref_id=row.id,
                        ref_no=row.asn_no, client_code=row.client_code, needs_client=True)


# ── yard visits / docks ──────────────────────────────────────────────────────

def _docks(db: Session, tenant_id: str) -> list[WarehouseLocation]:
    return db.scalars(select(WarehouseLocation).where(WarehouseLocation.tenant_id == tenant_id, WarehouseLocation.zone_type == "dock",
                                                      WarehouseLocation.active.is_(True)).order_by(WarehouseLocation.pick_sequence,
                                                                                                   WarehouseLocation.code)).all()


def _occupant(db: Session, dock_id: str, exclude: str = "") -> Optional[YardVisit]:
    return db.scalar(select(YardVisit).where(YardVisit.dock_id == dock_id, YardVisit.status.in_(OCCUPYING), YardVisit.id != exclude)
                     .order_by(YardVisit.docked_at))


def _progress(db: Session, v: YardVisit) -> Optional[dict]:
    b = db.get(InboundBooking, v.booking_id) if v.booking_id else None
    if b and b.inbound_id:
        asn = db.get(InboundOrder, b.inbound_id)
        from ext.models import InboundLine
        lines = db.scalars(select(InboundLine).where(InboundLine.inbound_id == asn.id)).all()
        exp, rec = sum(x.expected_qty for x in lines), sum(x.received_qty + x.damaged_qty for x in lines)
        return {"ref": asn.asn_no, "status": asn.status, "done": rec, "total": exp, "unit": "pcs"}
    if b and b.transload_id:
        from ext.transload import container_stats
        tl = db.get(TransloadContainer, b.transload_id)
        t = container_stats(db, tl)["total"]
        return {"ref": tl.container_no, "status": tl.status, "done": t["received"], "total": t["pallets"], "unit": "pallets"}
    return None


def visit_dict(db: Session, v: YardVisit) -> dict:
    d = as_dict(v)
    d.pop("token", None)
    dock = db.get(WarehouseLocation, v.dock_id) if v.dock_id else None
    d["dock"] = dock.code if dock else None
    b = db.get(InboundBooking, v.booking_id) if v.booking_id else None
    d["booking_no"] = b.booking_no if b else ""
    d["progress"] = _progress(db, v)
    since = v.docked_at or v.checked_in_at
    d["minutes"] = int((utcnow() - main.as_utc(since)).total_seconds() // 60) if since else 0
    d["driver_link"] = f"/driver?t={v.token}"
    return d


def _visit(db: Session, user: User, vid: str) -> YardVisit:
    v = db.scalar(select(YardVisit).where(YardVisit.id == vid, YardVisit.tenant_id == user.tenant_id).with_for_update())
    if v is None:
        bad(404, "Visit not found")
    return v


class CheckInIn(BaseModel):
    booking_no: str = Field(default="", max_length=40)
    kind: str = Field(default="delivery", pattern=r"^(delivery|pickup|outbound)$")
    vehicle_no: str = Field(default="", max_length=40)
    container_no: str = Field(default="", max_length=60)
    description: str = Field(default="", max_length=300)
    driver_name: str = Field(default="", max_length=120)
    driver_phone: str = Field(default="", max_length=40)
    client_code: str = Field(default="", max_length=100)
    override_reason: str = Field(default="", max_length=300)
    notes: str = Field(default="", max_length=1000)


@router.post("/yard/check-in", status_code=201)
def check_in(body: CheckInIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    """Gate check-in (到仓报到). Deliveries come with their booking; pickups of a dropped container are
    sent straight to its dock."""
    plate, container = norm(body.vehicle_no), norm(body.container_no)
    if plate and db.scalar(select(YardVisit.visit_no).where(YardVisit.tenant_id == user.tenant_id, YardVisit.vehicle_no == plate,
                                                            YardVisit.status.in_(ON_SITE))):
        bad(409, f"Vehicle {plate} is already checked in")
    v = YardVisit(tenant_id=user.tenant_id, visit_no=new_no("YV"), token=secrets.token_urlsafe(24), kind=body.kind, vehicle_no=plate,
                  container_no=container, description=body.description, driver_name=body.driver_name, driver_phone=body.driver_phone,
                  notes=body.notes, client_code=body.client_code, created_by=user.id)
    message = "请在等待区等候分配月台 / Please wait in the waiting area"
    if body.kind == "pickup":
        dropped = db.scalar(select(YardVisit).where(YardVisit.tenant_id == user.tenant_id, YardVisit.status.in_(["dropped", "parked"]),
                            (YardVisit.container_no == container) if container else (YardVisit.description == body.description)))
        if dropped is None:
            bad(404, f"No dropped / parked container {container or body.description} to collect")
        v.pickup_of, v.client_code, v.container_no = dropped.id, dropped.client_code, dropped.container_no
        if dropped.status == "dropped" and dropped.dock_id:
            v.dock_id, v.status, v.docked_at = dropped.dock_id, "at_dock", utcnow()
            message = f"请直接到月台 {db.get(WarehouseLocation, dropped.dock_id).code} 提柜 / Go to dock {db.get(WarehouseLocation, dropped.dock_id).code}"
    elif body.kind == "delivery":
        b = None
        if body.booking_no:
            b = db.scalar(select(InboundBooking).where(InboundBooking.tenant_id == user.tenant_id,
                                                       InboundBooking.booking_no == body.booking_no.strip().upper()).with_for_update())
            if b is None:
                bad(404, f"Booking {body.booking_no} not found")
        elif container or plate:
            b = db.scalar(select(InboundBooking).where(InboundBooking.tenant_id == user.tenant_id,
                InboundBooking.status.in_(["scheduled", "confirmed"]),
                (InboundBooking.container_no == container) if container else (InboundBooking.vehicle_no == plate)).with_for_update())
        if b is None:
            if user.role != "admin" or not body.override_reason.strip():
                bad(409, "No booking for this vehicle / container. Walk-in deliveries need a supervisor (admin override with reason)")
            raise_exception(db, user.tenant_id, "walk_in_no_booking", f"Walk-in delivery {plate or container}: {body.override_reason}",
                            dedupe_key=f"walkin:{v.visit_no}", ref_type="yard", ref_no=v.visit_no, client_code=body.client_code)
        else:
            if b.status not in ("scheduled", "confirmed"):
                bad(409, f"Booking {b.booking_no} is {b.status}")
            today = local_today()
            slot_day = main.as_utc(b.slot_start).astimezone(WAREHOUSE_TZ).date() if b.slot_start else None
            problems = []
            if b.status != "confirmed":
                problems.append("slot not confirmed by the requester")
            if slot_day != today:
                problems.append(f"booked for {slot_day}, not today")
            if b.container_no and container and container != b.container_no:
                bad(409, f"Container {container} does not match booking {b.booking_no} ({b.container_no}) – wrong container?")
            if problems and (user.role != "admin" or not body.override_reason.strip()):
                bad(409, f"Booking {b.booking_no}: " + "; ".join(problems) + " (admin override with reason)")
            v.booking_id, v.client_code = b.id, b.client_code
            v.container_no, v.vehicle_no = container or b.container_no, plate or b.vehicle_no
            if b.slot_start:
                now = utcnow()
                if now > main.as_utc(b.slot_end):  # after the window: late; before it: early (negative); inside: on time
                    v.late_minutes = int((now - main.as_utc(b.slot_end)).total_seconds() // 60)
                elif now < main.as_utc(b.slot_start):
                    v.late_minutes = -int((main.as_utc(b.slot_start) - now).total_seconds() // 60)
                if v.late_minutes > 0 or v.late_minutes < -60:
                    raise_exception(db, user.tenant_id, "booking_off_slot", f"{b.booking_no} arrived {abs(v.late_minutes)} min "
                                    f"{'after' if v.late_minutes > 0 else 'before'} its slot", dedupe_key=f"offslot:{b.id}",
                                    ref_type="booking", ref_id=b.id, ref_no=b.booking_no, client_code=b.client_code, needs_client=True)
            b.status = "arrived"
    elif not (plate or container):
        bad(422, "Enter the plate or the container number")
    db.add(v)
    db.commit()
    return {**visit_dict(db, v), "message": message}


class AssignIn(BaseModel):
    dock_code: str = Field(min_length=1, max_length=80)


@router.post("/yard/visits/{vid}/assign")
def assign_dock(vid: str, body: AssignIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    v = _visit(db, user, vid)
    if v.status not in ("waiting", "at_dock", "parked"):
        bad(409, f"Visit is {v.status}")
    dock = db.scalar(select(WarehouseLocation).where(WarehouseLocation.tenant_id == user.tenant_id,
                                                     WarehouseLocation.code == body.dock_code.strip().upper()).with_for_update())
    if dock is None or dock.zone_type != "dock" or not dock.active:
        bad(404, f"{body.dock_code} is not a dock")
    if dock.frozen:
        bad(409, f"Dock {dock.code} is blocked")
    other = _occupant(db, dock.id, exclude=v.id)
    if other:
        bad(409, f"Dock {dock.code} is occupied by {other.vehicle_no or other.container_no} ({other.status})")
    v.dock_id, v.docked_at = dock.id, utcnow()
    v.status = "at_dock" if v.status != "parked" else "dropped"
    db.commit()
    return visit_dict(db, v)


@router.post("/yard/visits/{vid}/done")
def operation_done(vid: str, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    """Work finished: the driver is told (status link) to come and check out."""
    v = _visit(db, user, vid)
    if v.status != "at_dock":
        bad(409, f"Visit is {v.status}")
    v.status, v.done_at = "done", utcnow()
    warning = ""
    prog = _progress(db, v)
    if prog and prog["total"] and prog["done"] < prog["total"]:
        warning = f"{prog['ref']}: {prog['done']}/{prog['total']} {prog['unit']} recorded so far – finish receiving in the system"
    db.commit()
    return {**visit_dict(db, v), "warning": warning}


@router.post("/yard/visits/{vid}/check-out")
def check_out(vid: str, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    v = _visit(db, user, vid)
    if v.status != "done":
        bad(409, "Mark the work as done first" if v.status == "at_dock" else f"Visit is {v.status}")
    v.status, v.checked_out_at = "checked_out", utcnow()
    if v.booking_id:
        b = db.get(InboundBooking, v.booking_id)
        if b.status == "arrived":
            b.status = "completed"
    if v.pickup_of:
        dropped = db.get(YardVisit, v.pickup_of)
        dropped.status, dropped.checked_out_at = "collected", utcnow()
    db.commit()
    return visit_dict(db, v)


class DropIn(BaseModel):
    empty: bool = False
    description: str = Field(default="", max_length=300)


@router.post("/yard/visits/{vid}/drop")
def drop_container(vid: str, body: DropIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    """甩柜 / 空柜: the truck leaves, the container stays at the dock (dock stays occupied)."""
    v = _visit(db, user, vid)
    if v.status not in ("at_dock", "done"):
        bad(409, f"Visit is {v.status}")
    if not (v.container_no or body.description.strip()):
        bad(422, "Describe the container / trailer left behind (number, colour, plate of the trailer)")
    v.status, v.dropped_at, v.empty_container = "dropped", utcnow(), body.empty
    if body.description:
        v.description = body.description.strip()
    if v.booking_id:
        b = db.get(InboundBooking, v.booking_id)
        if b.status == "arrived":
            b.status = "completed"
    db.commit()
    return visit_dict(db, v)


class ParkIn(BaseModel):
    spot: str = Field(default="", max_length=60)


@router.post("/yard/visits/{vid}/park")
def park_container(vid: str, body: ParkIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    """Move a dropped container off the dock to a yard parking spot (frees the dock)."""
    v = _visit(db, user, vid)
    if v.status != "dropped":
        bad(409, "Only dropped containers can be parked")
    v.status, v.dock_id = "parked", None
    v.notes = (v.notes + "\n" if v.notes else "") + f"parked at {body.spot or 'yard'}"
    db.commit()
    return visit_dict(db, v)


@router.post("/yard/visits/{vid}/empty")
def mark_empty(vid: str, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    v = _visit(db, user, vid)
    if v.status not in ("dropped", "parked"):
        bad(409, "Only dropped / parked containers")
    v.empty_container = True
    db.commit()
    return visit_dict(db, v)


@router.post("/yard/visits/{vid}/cancel")
def cancel_visit(vid: str, body: ReasonIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    """Vehicle leaves without being worked (refused, wrong goods …)."""
    v = _visit(db, user, vid)
    if v.status not in ("waiting", "at_dock"):
        bad(409, f"Visit is {v.status}")
    v.status, v.checked_out_at = "cancelled", utcnow()
    v.notes = (v.notes + "\n" if v.notes else "") + f"left without service: {body.reason}"
    if v.booking_id:
        b = db.get(InboundBooking, v.booking_id)
        b.status, b.cancel_reason = "confirmed", f"vehicle sent away: {body.reason}"  # can come back within its booking
    db.commit()
    return visit_dict(db, v)


@router.get("/yard/board")
def yard_board(user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    today = local_today()
    start = local_dt(today, "00:00")
    expected = db.scalars(select(InboundBooking).where(InboundBooking.tenant_id == user.tenant_id,
        InboundBooking.status.in_(["scheduled", "confirmed"]), InboundBooking.slot_start >= start,
        InboundBooking.slot_start < start + timedelta(days=1)).order_by(InboundBooking.slot_start)).all()
    visits = db.scalars(select(YardVisit).where(YardVisit.tenant_id == user.tenant_id,
                                                YardVisit.status.in_(["waiting", "at_dock", "done", "dropped", "parked"]))
                        .order_by(YardVisit.checked_in_at)).all()
    by_dock: dict[str, list[YardVisit]] = {}
    for v in visits:
        if v.dock_id and v.status in OCCUPYING + ("at_dock",):
            by_dock.setdefault(v.dock_id, []).append(v)
    docks = []
    for d in _docks(db, user.tenant_id):
        occ = by_dock.get(d.id, [])
        state = "blocked" if d.frozen else ("free" if not occ else "occupied")
        docks.append({"dock": d.code, "name": d.name, "status": state, "visits": [visit_dict(db, v) for v in occ]})
    now_local = datetime.now(WAREHOUSE_TZ)
    exp = []
    for b in expected:
        bd = booking_dict(db, b)
        bd["late"] = main.as_utc(b.slot_end).astimezone(WAREHOUSE_TZ) < now_local
        exp.append(bd)
    left_today = db.scalar(select(func.count(YardVisit.id)).where(YardVisit.tenant_id == user.tenant_id,
                           YardVisit.status == "checked_out", YardVisit.checked_out_at >= start)) or 0
    return {"date": today.isoformat(), "expected": exp, "docks": docks,
            "waiting": [visit_dict(db, v) for v in visits if v.status == "waiting"],
            "done": [visit_dict(db, v) for v in visits if v.status == "done"],
            "dropped": [visit_dict(db, v) for v in visits if v.status in ("dropped", "parked")],
            "pickups_at_dock": [visit_dict(db, v) for v in visits if v.kind == "pickup" and v.status == "at_dock"],
            "checked_out_today": left_today}


@router.get("/yard/visits")
def list_visits(day: Optional[date] = None, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    day = day or local_today()
    start = local_dt(day, "00:00")
    rows = db.scalars(select(YardVisit).where(YardVisit.tenant_id == user.tenant_id, YardVisit.checked_in_at >= start,
                                              YardVisit.checked_in_at < start + timedelta(days=1)).order_by(YardVisit.checked_in_at)).all()
    return [visit_dict(db, v) for v in rows]


# ── driver status link (no login: the random token is the key) ──────────────

@router.get("/driver/{token}", include_in_schema=False)
def driver_status(token: str, db: Session = Depends(db_session)):
    v = db.scalar(select(YardVisit).where(YardVisit.token == token)) if len(token) >= 20 else None
    if v is None:
        bad(404, "Unknown visit")
    dock = db.get(WarehouseLocation, v.dock_id) if v.dock_id else None
    msg = {"waiting": ("请在等待区等候，仓库安排月台后此页会更新", "Please wait – this page updates when a dock is assigned"),
           "at_dock": (f"请到月台 {dock.code if dock else ''}", f"Please go to dock {dock.code if dock else ''}"),
           "done": ("作业完成，请到门卫处签出", "Work finished – please check out at the gate"),
           "dropped": ("货柜已甩在月台，车辆可离开", "Container dropped – you may leave"),
           "checked_out": ("已签出，祝一路顺风", "Checked out – safe journey"),
           "cancelled": ("本次到访已取消，请联系仓库", "Visit cancelled – please contact the warehouse")}.get(v.status, (v.status, v.status))
    return {"visit_no": v.visit_no, "status": v.status, "dock": dock.code if dock else None, "vehicle_no": v.vehicle_no,
            "container_no": v.container_no, "message_zh": msg[0], "message_en": msg[1]}


# ── monitors ─────────────────────────────────────────────────────────────────

def yard_monitors(db: Session, tenant_id: str, now: datetime, flag) -> None:
    for b in db.scalars(select(InboundBooking).where(InboundBooking.tenant_id == tenant_id,
                        InboundBooking.status.in_(["scheduled", "confirmed"]), InboundBooking.slot_end < now - timedelta(hours=1))).all():
        b.status = "no_show"
        flag("yard_no_show", f"Booking {b.booking_no} ({b.container_no or b.vehicle_no}) did not arrive in its slot",
             f"booking-noshow:{b.id}", ref_type="booking", ref_id=b.id, ref_no=b.booking_no, client_code=b.client_code, needs_client=True)
    for v in db.scalars(select(YardVisit).where(YardVisit.tenant_id == tenant_id, YardVisit.status.in_(["waiting", "done", "dropped"]))).all():
        ref = v.vehicle_no or v.container_no or v.visit_no
        if v.status == "waiting" and main.as_utc(v.checked_in_at) < now - timedelta(hours=2):
            flag("yard_waiting", f"{ref} has been waiting for a dock for more than 2 h", f"yard-wait:{v.id}", ref_type="yard", ref_no=v.visit_no)
        if v.status == "done" and v.done_at and main.as_utc(v.done_at) < now - timedelta(hours=1):
            flag("yard_not_checked_out", f"{ref} finished more than 1 h ago but has not checked out – the dock stays blocked",
                 f"yard-out:{v.id}", ref_type="yard", ref_no=v.visit_no)
        if v.status == "dropped" and v.dropped_at and main.as_utc(v.dropped_at) < now - timedelta(hours=48):
            flag("container_dropped_long", f"Container {ref} has been dropped at a dock for more than 48 h",
                 f"yard-drop:{v.id}", ref_type="yard", ref_no=v.visit_no, client_code=v.client_code, needs_client=bool(v.client_code))


@router.get("/yard/visits/{vid}/slip")
def driver_slip(vid: str, request: Request, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    """Printable gate slip with a QR code to the driver's status page."""
    import html
    from ext.barcode import qr_svg
    v = db.scalar(select(YardVisit).where(YardVisit.id == vid, YardVisit.tenant_id == user.tenant_id))
    if v is None:
        bad(404, "Visit not found")
    url = str(request.base_url).rstrip("/") + f"/driver?t={v.token}"
    qr = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 60 60" width="60mm" height="60mm"><g fill="#000">{qr_svg(url, 0, 0, 60)}</g></svg>'
    e = html.escape
    return HTMLResponse(f"""<!doctype html><html><head><meta charset="utf-8"><title>{e(v.visit_no)}</title><style>
@page{{size:80mm 120mm;margin:4mm}}body{{font-family:Arial,sans-serif;text-align:center}}h1{{font-size:20px;margin:4px}}p{{margin:3px;font-size:13px}}
</style></head><body onload="setTimeout(function(){{window.print()}},300)"><h1>{e(v.visit_no)}</h1><p><b>{e(v.vehicle_no)}</b> {e(v.container_no)}</p>
<p>{e(v.kind)} · {datetime.now(WAREHOUSE_TZ):%Y-%m-%d %H:%M}</p>{qr}<p>扫码查看月台安排 / Scan for your dock</p></body></html>""")
