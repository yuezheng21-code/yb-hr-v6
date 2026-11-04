"""Transload / cross-dock (快拆 / 转运): forecast → pallet marks → gate-in photos → per-pallet receiving
(box count typed or scanned box by box) → putaway → outbound plan → photo-documented truck loading with
tail-pallet split → statistics per container × destination warehouse.

Stock here is counted in pallets and boxes per destination, not in SKUs. Pallet marks carry
``<container>|<destination>|P01`` in the QR (compatible with the standalone CDW tool's labels).

Error-proofing (all enforced server-side):
· receiving needs the gate-in photo; closing needs the empty-container photo; a closed container
  takes no more receipts; unreceived pallets on close need confirmation and become a client exception
· void pallet marks cannot be received or loaded; appended pallet numbers never repeat
· a box code can be scanned once per container; boxes not on the advised list or belonging to
  another destination are flagged (混货)
· only received, not yet loaded pallets can be planned; a pallet sits in at most one open plan and
  must match the plan's destination (admin override with reason)
· loading requires plate + dock photos and a plan; only planned pallets can be scanned on (temporary
  additions need a reason); a pallet taken off the truck must be confirmed back at its location
  before the loading can finish; finishing requires the full-truck photo
· a tail pallet split keeps the original receipt date on the remainder, so free storage days are
  not reset
· storage is charged per pallet per day after the client's free days (default 14)
"""
from __future__ import annotations

import csv
import io
import re
from datetime import date, datetime
from typing import Optional

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

import main
from main import User, WarehouseLocation, current_user, db_session, require_roles, utcnow
from ext.common import as_dict, bad, charge, client_scope, get_client, get_location, ledger, new_no, raise_exception
from ext.inbound import container_check_digit_ok
from ext.labels import label_response, record_print, render, resolve_output
from ext.models import (HandlingUnit, Loading, LoadingItem, OutboundPlan, PlanItem, TransloadBox, TransloadContainer,
                        TransloadDest)
from ext.photos import attach_photos, container_in_kinds, photo_list

router = APIRouter(prefix="/api/v2/transload", tags=["wms transload"])

PALLET_ZONES = {"storage", "pick", "shipping", "dock", "receiving"}
SIZES = {"", "20GP", "40GP", "40HQ", "45HQ"}


def norm(code: str) -> str:
    return re.sub(r"\s+", "", (code or "")).upper()


def _seq_num(seq: str) -> str:
    return re.sub(r"^P0*", "", seq.upper())


# ── lookups ──────────────────────────────────────────────────────────────────

def _container(db: Session, user: User, cid: str, *, lock: bool = False) -> TransloadContainer:
    stmt = select(TransloadContainer).where(TransloadContainer.id == cid, TransloadContainer.tenant_id == user.tenant_id)
    if lock:
        stmt = stmt.with_for_update()
    row = db.scalar(stmt)
    if row is None or (user.role == "client" and row.client_code != user.client_code):
        bad(404, "Container not found")
    return row


def find_pallet(db: Session, user: User, code: str, *, lock: bool = False) -> HandlingUnit:
    """Exact QR match first; then container|dest|number with P/leading zeros ignored, and the old
    container|pallet format when that is unique inside the container."""
    code = norm(code)
    base = select(HandlingUnit).where(HandlingUnit.tenant_id == user.tenant_id, HandlingUnit.container_type == "transload",
                                      HandlingUnit.hu_type == "pallet")
    hu = db.scalar((base.where(HandlingUnit.code == code)).with_for_update() if lock else base.where(HandlingUnit.code == code))
    if hu is None:
        parts = code.split("|")
        if len(parts) >= 2:
            container = db.scalar(select(TransloadContainer).where(TransloadContainer.tenant_id == user.tenant_id,
                func.upper(TransloadContainer.container_no) == parts[0], TransloadContainer.status != "cancelled")
                .order_by(TransloadContainer.created_at.desc()))
            if container:
                cands = db.scalars(base.where(HandlingUnit.container_id == container.id)).all()
                if len(parts) >= 3:
                    cands = [x for x in cands if x.dest.upper() == parts[1] and _seq_num(x.seq_no) == _seq_num(parts[2])]
                else:
                    cands = [x for x in cands if _seq_num(x.seq_no) == _seq_num(parts[1])]
                if len(cands) == 1:
                    hu = cands[0]
    if hu is None or (user.role == "client" and hu.client_code != user.client_code):
        bad(404, f"Pallet mark {code} not found")
    return hu


def pallet_dict(db: Session, hu: HandlingUnit, container: Optional[TransloadContainer] = None) -> dict:
    loc = db.get(WarehouseLocation, hu.location_id) if hu.location_id else None
    d = as_dict(hu, "id", "code", "dest", "seq_no", "cbm", "actual_boxes", "receive_mode", "status", "needs_return",
                "remainder_of", "print_count", "received_at", "putaway_at", "loaded_at", "client_code")
    d["location"] = loc.code if loc else None
    d["label"] = f"{hu.dest}-{hu.seq_no}"
    d["scanned_boxes"] = db.scalar(select(func.count(TransloadBox.id)).where(TransloadBox.pallet_id == hu.id)) or 0
    plan = db.scalar(select(OutboundPlan).join(PlanItem, PlanItem.plan_id == OutboundPlan.id).where(
        PlanItem.hu_id == hu.id, OutboundPlan.status.in_(["open", "loading"])))
    d["plan_no"] = plan.plan_no if plan else None
    if container is not None:
        d["container_no"] = container.container_no
    return d


def container_stats(db: Session, c: TransloadContainer) -> dict:
    dests = {d.dest: d for d in db.scalars(select(TransloadDest).where(TransloadDest.container_id == c.id)).all()}
    pallets = db.scalars(select(HandlingUnit).where(HandlingUnit.container_type == "transload",
                                                    HandlingUnit.container_id == c.id)).all()
    by: dict[str, dict] = {}
    for name in sorted(set(dests) | {p.dest for p in pallets}):
        f = dests.get(name)
        by[name] = {"dest": name, "pallets_forecast": f.pallets_forecast if f else 0, "boxes_forecast": f.boxes_forecast if f else 0,
                    "cbm_forecast": f.cbm_forecast if f else 0, "pallets": 0, "received": 0, "putaway": 0, "loaded": 0,
                    "void": 0, "boxes_received": 0, "boxes_loaded": 0}
    for p in pallets:
        row = by[p.dest]
        if p.status == "void":
            row["void"] += 1
            continue
        row["pallets"] += 1
        if p.status in ("received", "loaded"):
            row["received"] += 1
            row["boxes_received"] += p.actual_boxes
        if p.location_id or p.status == "loaded":
            row["putaway"] += 1
        if p.status == "loaded":
            row["loaded"] += 1
            row["boxes_loaded"] += p.actual_boxes
    for row in by.values():
        row["boxes_difference"] = row["boxes_received"] - row["boxes_forecast"]
    rows = list(by.values())
    total = {k: sum(r[k] for r in rows) for k in ("pallets_forecast", "boxes_forecast", "pallets", "received", "putaway",
                                                  "loaded", "void", "boxes_received", "boxes_loaded", "boxes_difference")}
    total["cbm_forecast"] = round(sum(r["cbm_forecast"] for r in rows), 3)
    return {"by_dest": rows, "total": total}


def container_dict(db: Session, c: TransloadContainer, *, detail: bool = False) -> dict:
    d = as_dict(c)
    d["stats"] = container_stats(db, c)
    if detail:
        pallets = db.scalars(select(HandlingUnit).where(HandlingUnit.container_type == "transload",
            HandlingUnit.container_id == c.id).order_by(HandlingUnit.dest, HandlingUnit.created_at)).all()
        d["pallets"] = [pallet_dict(db, p) for p in pallets]
        d["photos"] = photo_list(db, "transload", c.id)
        d["box_list_count"] = db.scalar(select(func.count(TransloadBox.id)).where(TransloadBox.container_id == c.id,
                                                                                  TransloadBox.advised.is_(True))) or 0
    return d


def _new_pallet(db: Session, c: TransloadContainer, dest: str, cbm: float = 0, *, seq: str = "") -> HandlingUnit:
    if not seq:
        nums = [int(m.group(1)) for x in db.scalars(select(HandlingUnit.seq_no).where(
            HandlingUnit.container_type == "transload", HandlingUnit.container_id == c.id, HandlingUnit.dest == dest)).all()
            for m in [re.match(r"^P(\d+)$", x)] if m]
        seq = f"P{(max(nums) if nums else 0) + 1:02d}"
    hu = HandlingUnit(tenant_id=c.tenant_id, code=f"{c.container_no}|{dest}|{seq}", hu_type="pallet",
                      container_type="transload", container_id=c.id, client_code=c.client_code, dest=dest, seq_no=seq,
                      cbm=cbm or 0)
    db.add(hu)
    db.flush()
    return hu


# ── forecast (预报) ──────────────────────────────────────────────────────────

class DestIn(BaseModel):
    dest: str = Field(min_length=1, max_length=60)
    pallets: int = Field(default=0, ge=0, le=500)
    boxes: int = Field(default=0, ge=0, le=100000)
    cbm: float = Field(default=0, ge=0, le=1000)
    cbm_per_pallet: float = Field(default=0, ge=0, le=10)


class BoxListLine(BaseModel):
    code: str = Field(min_length=1, max_length=120)
    dest: str = Field(default="", max_length=60)


class ContainerIn(BaseModel):
    container_no: str = Field(min_length=3, max_length=60)
    client_code: str = Field(default="", max_length=100)
    container_size: str = ""
    arrival_date: Optional[date] = None
    notes: str = Field(default="", max_length=2000)
    dests: list[DestIn] = Field(min_length=1, max_length=200)
    box_list: list[BoxListLine] = Field(default_factory=list, max_length=20000)


@router.post("/containers", status_code=201)
def create_container(body: ContainerIn, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    code = client_scope(user, body.client_code)
    if not code:
        bad(422, "client_code is required")
    client = get_client(db, user.tenant_id, code)
    if client.status != "active" and main.own_stock_enabled(db, user.tenant_id):  # 0.10: seller freeze is own-stock only
        bad(409, f"Client {code} is frozen")
    number = norm(body.container_no)
    if "|" in number:
        bad(422, "Container number cannot contain '|'")
    if re.fullmatch(r"[A-Z]{4}\d{7}", number) and not container_check_digit_ok(number):
        bad(422, f"Container number {number} fails the ISO 6346 check digit; please re-check it")
    if body.container_size.upper() not in SIZES:
        bad(422, "container_size must be 20GP, 40GP, 40HQ or 45HQ")
    if db.scalar(select(TransloadContainer.id).where(TransloadContainer.tenant_id == user.tenant_id,
            func.upper(TransloadContainer.container_no) == number, TransloadContainer.status.in_(["forecast", "gated_in"]))):
        bad(409, f"Container {number} is already forecast and not yet closed")
    dests = [norm(d.dest) for d in body.dests]
    if len(set(dests)) != len(dests):
        bad(422, "Each destination warehouse may appear only once; add the quantities together")
    if any("|" in d for d in dests):
        bad(422, "Destination codes cannot contain '|'")
    c = TransloadContainer(tenant_id=user.tenant_id, container_no=number, client_code=code,
                           container_size=body.container_size.upper(), arrival_date=body.arrival_date, notes=body.notes,
                           created_by=user.id)
    db.add(c)
    db.flush()
    for d in body.dests:
        dest = norm(d.dest)
        db.add(TransloadDest(container_id=c.id, dest=dest, pallets_forecast=d.pallets, boxes_forecast=d.boxes,
                             cbm_forecast=d.cbm))
        per = d.cbm_per_pallet or (round(d.cbm / d.pallets, 3) if d.pallets and d.cbm else 0)
        for _ in range(d.pallets):
            _new_pallet(db, c, dest, per)
    _import_boxes(db, c, body.box_list)
    db.commit()
    return container_dict(db, c, detail=True)


def _import_boxes(db: Session, c: TransloadContainer, lines: list[BoxListLine]) -> dict:
    added = updated = 0
    for line in lines:
        code, dest = line.code.strip(), norm(line.dest)
        row = db.scalar(select(TransloadBox).where(TransloadBox.container_id == c.id, TransloadBox.box_code == code))
        if row:
            row.advised, row.advised_dest = True, dest or row.advised_dest
            updated += 1
        else:
            db.add(TransloadBox(container_id=c.id, box_code=code, advised_dest=dest, advised=True))
            added += 1
        db.flush()
    return {"added": added, "updated": updated}


@router.get("/containers")
def list_containers(status: str = "", user: User = Depends(current_user), db: Session = Depends(db_session)):
    stmt = select(TransloadContainer).where(TransloadContainer.tenant_id == user.tenant_id)
    if user.role == "client":
        stmt = stmt.where(TransloadContainer.client_code == user.client_code)
    if status:
        stmt = stmt.where(TransloadContainer.status == status)
    return [container_dict(db, c) for c in db.scalars(stmt.order_by(TransloadContainer.created_at.desc()).limit(500)).all()]


@router.get("/containers/{cid}")
def get_container(cid: str, user: User = Depends(current_user), db: Session = Depends(db_session)):
    return container_dict(db, _container(db, user, cid), detail=True)


class AppendIn(BaseModel):
    dest: str = Field(min_length=1, max_length=60)
    count: int = Field(gt=0, le=200)
    cbm_per_pallet: float = Field(default=0, ge=0, le=10)


@router.post("/containers/{cid}/append")
def append_pallets(cid: str, body: AppendIn, user: User = Depends(require_roles("admin", "client", "worker")), db: Session = Depends(db_session)):
    """Forecast pallet counts are estimates: add marks at any time; numbers continue, never repeat."""
    c = _container(db, user, cid, lock=True)
    if c.status in ("closed", "cancelled"):
        bad(409, f"Container is {c.status}")
    dest = norm(body.dest)
    if "|" in dest:
        bad(422, "Destination codes cannot contain '|'")
    if not db.scalar(select(TransloadDest.id).where(TransloadDest.container_id == c.id, TransloadDest.dest == dest)):
        db.add(TransloadDest(container_id=c.id, dest=dest))
    created = [_new_pallet(db, c, dest, body.cbm_per_pallet) for _ in range(body.count)]
    db.commit()
    return {"created": [pallet_dict(db, p) for p in created], "container": container_dict(db, c)}


@router.put("/containers/{cid}/dests")
def update_dest(cid: str, body: DestIn, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    c = _container(db, user, cid, lock=True)
    if c.status in ("closed", "cancelled"):
        bad(409, f"Container is {c.status}; the forecast is frozen")
    dest = norm(body.dest)
    row = db.scalar(select(TransloadDest).where(TransloadDest.container_id == c.id, TransloadDest.dest == dest))
    if row is None:
        row = TransloadDest(container_id=c.id, dest=dest)
        db.add(row)
    row.pallets_forecast, row.boxes_forecast, row.cbm_forecast = body.pallets, body.boxes, body.cbm
    db.commit()
    return container_dict(db, c)


class BoxListIn(BaseModel):
    lines: list[BoxListLine] = Field(min_length=1, max_length=20000)


@router.post("/containers/{cid}/box-list")
def import_box_list(cid: str, body: BoxListIn, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    c = _container(db, user, cid, lock=True)
    if c.status in ("closed", "cancelled"):
        bad(409, f"Container is {c.status}")
    result = _import_boxes(db, c, body.lines)
    db.commit()
    return result


@router.post("/pallets/{code}/void")
def void_pallet(code: str, user: User = Depends(require_roles("admin", "client", "worker")), db: Session = Depends(db_session)):
    hu = find_pallet(db, user, code, lock=True)
    if hu.status != "created":
        bad(409, f"Only unreceived pallet marks can be voided (this one is {hu.status})")
    hu.status = "void"
    db.commit()
    return pallet_dict(db, hu)


@router.post("/pallets/{code}/unvoid")
def unvoid_pallet(code: str, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    hu = find_pallet(db, user, code, lock=True)
    c = db.get(TransloadContainer, hu.container_id)
    if hu.status != "void" or c.status == "closed":
        bad(409, "Only a void mark of an open container can be restored")
    hu.status = "created"
    db.commit()
    return pallet_dict(db, hu)


@router.post("/containers/{cid}/void-unused")
def void_unused(cid: str, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    c = _container(db, user, cid, lock=True)
    rows = db.scalars(select(HandlingUnit).where(HandlingUnit.container_type == "transload", HandlingUnit.container_id == c.id,
                                                 HandlingUnit.status == "created")).all()
    for hu in rows:
        hu.status = "void"
    db.commit()
    return {"voided": len(rows)}


@router.post("/containers/{cid}/cancel")
def cancel_container(cid: str, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    c = _container(db, user, cid, lock=True)
    if c.status != "forecast":
        bad(409, "The container has arrived; it can no longer be cancelled")
    c.status = "cancelled"
    for hu in db.scalars(select(HandlingUnit).where(HandlingUnit.container_type == "transload", HandlingUnit.container_id == c.id)).all():
        hu.status = "void"
    db.commit()
    return container_dict(db, c)


# ── labels (托唛) ─────────────────────────────────────────────────────────────

def print_pallets(db: Session, user: User, c: TransloadContainer, pallets: list[HandlingUnit], *, language: str, dpi: int,
                  profile_id: str, reason: str) -> Response:
    if not pallets:
        bad(422, "No pallet marks to print (all printed already or void); choose pallets to reprint with a reason")
    if any(p.print_count for p in pallets) and not reason.strip():
        bad(409, "Some of these pallet marks were printed before; give a reason for the reprint (补打原因)")
    lang, dpi_, dark = resolve_output(db, user.tenant_id, profile_id, language, dpi)
    items = [{"code": p.code, "dest": p.dest, "container": c.container_no, "pallet": f"{p.dest}-{p.seq_no}",
              "date": c.arrival_date.isoformat() if c.arrival_date else "", "cbm": p.cbm or "",
              "boxes": f"{p.actual_boxes} CTNS" if p.status in ("received", "loaded") else "", "client": c.client_code}
             for p in pallets]
    content, media = render("pallet", items, lang, dpi_, 1, dark, title=f"{c.container_no} pallet marks")
    job = record_print(db, user, "transload", c.id, "pallet", lang, dpi_, len(items), reason=reason, require_reason=False)
    for p in pallets:
        p.print_count += 1
    db.commit()
    return label_response(content, media, job, f"{c.container_no}-pallets")


@router.get("/containers/{cid}/labels")
def container_labels(cid: str, codes: str = "", language: str = "", dpi: int = 0, profile_id: str = "", reason: str = "",
                     user: User = Depends(current_user), db: Session = Depends(db_session)):
    """Without ``codes``: every not yet printed, non-void mark. With ``codes`` (comma list): those marks."""
    c = _container(db, user, cid)
    if codes:
        pallets = [find_pallet(db, user, x) for x in codes.split(",") if x.strip()]
        if any(p.container_id != c.id or p.status == "void" for p in pallets):
            bad(409, "A selected mark is void or belongs to another container")
    else:
        pallets = db.scalars(select(HandlingUnit).where(HandlingUnit.container_type == "transload", HandlingUnit.container_id == c.id,
            HandlingUnit.status != "void", HandlingUnit.print_count == 0).order_by(HandlingUnit.dest, HandlingUnit.created_at)).all()
    return print_pallets(db, user, c, list(pallets), language=language, dpi=dpi, profile_id=profile_id, reason=reason)


# ── gate-in / close (收柜 / 结柜) ──────────────────────────────────────────────

class GateInIn(BaseModel):
    photo_ids: list[str] = Field(min_length=1, max_length=20)
    seal_no: str = Field(default="", max_length=60)
    seal_intact: bool = True
    notes: str = Field(default="", max_length=1000)


@router.post("/containers/{cid}/gate-in")
def gate_in(cid: str, body: GateInIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    c = _container(db, user, cid, lock=True)
    if c.status != "forecast":
        bad(409, f"Container is already {c.status}")
    attach_photos(db, user, body.photo_ids, ref_type="transload", ref_id=c.id, client_code=c.client_code,
                  required_kinds=container_in_kinds(db, user.tenant_id, c.client_code))
    c.status, c.gate_in_at, c.gate_in_by, c.seal_no = "gated_in", utcnow(), user.id, body.seal_no
    if body.notes:
        c.notes = (c.notes + "\n" if c.notes else "") + body.notes
    if not body.seal_intact:
        raise_exception(db, user.tenant_id, "inbound_seal", f"{c.container_no}: seal {body.seal_no or '?'} broken on arrival",
                        dedupe_key=f"tl-seal:{c.id}", ref_type="transload", ref_id=c.id, ref_no=c.container_no,
                        client_code=c.client_code, needs_client=True, severity="critical")
    size = {"20GP": "20", "45HQ": "45"}.get(c.container_size, "40")
    charge(db, user.tenant_id, c.client_code, f"transload_container_{size}", 1, dedupe_key=f"tl-container:{c.id}",
           ref_type="transload", ref_id=c.id, ref_no=c.container_no, actor_id=user.id)
    db.commit()
    return container_dict(db, c, detail=True)


class CloseIn(BaseModel):
    photo_ids: list[str] = Field(min_length=1, max_length=20)
    confirm_incomplete: bool = False


@router.post("/containers/{cid}/close")
def close_container(cid: str, body: CloseIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    c = _container(db, user, cid, lock=True)
    if c.status != "gated_in":
        bad(409, "Gate the container in first" if c.status == "forecast" else f"Container is {c.status}")
    pending = db.scalars(select(HandlingUnit).where(HandlingUnit.container_type == "transload", HandlingUnit.container_id == c.id,
                                                    HandlingUnit.status == "created")).all()
    if pending and not body.confirm_incomplete:
        bad(409, f"{len(pending)} pallet mark(s) not received: {', '.join(f'{p.dest}-{p.seq_no}' for p in pending[:20])}. "
                 "Receive them, void unused marks, or confirm closing anyway (结柜后不能再收货)")
    attach_photos(db, user, body.photo_ids, ref_type="transload", ref_id=c.id, client_code=c.client_code,
                  required_kinds=("empty",))
    stats = container_stats(db, c)
    for row in stats["by_dest"]:
        if row["boxes_forecast"] and row["boxes_difference"]:
            raise_exception(db, user.tenant_id, "transload_box_difference",
                f"{c.container_no} → {row['dest']}: {row['boxes_received']} boxes received vs {row['boxes_forecast']} forecast "
                f"({row['boxes_difference']:+d})", dedupe_key=f"tl-diff:{c.id}:{row['dest']}", ref_type="transload",
                ref_id=c.id, ref_no=c.container_no, client_code=c.client_code, needs_client=True)
    if pending:
        raise_exception(db, user.tenant_id, "transload_unreceived",
            f"{c.container_no} closed with {len(pending)} unreceived mark(s): {', '.join(f'{p.dest}-{p.seq_no}' for p in pending[:30])}",
            dedupe_key=f"tl-unreceived:{c.id}", ref_type="transload", ref_id=c.id, ref_no=c.container_no,
            client_code=c.client_code, needs_client=True)
        for p in pending:
            p.status = "void"
    c.status, c.closed_at, c.closed_by = "closed", utcnow(), user.id
    t = stats["total"]
    from ext.openapi import emit
    emit(db, user.tenant_id, c.client_code, "transload.closed", {"container_no": c.container_no, "by_dest": stats["by_dest"]})
    charge(db, user.tenant_id, c.client_code, "transload_pallet_in", t["received"], dedupe_key=f"tl-pallet-in:{c.id}",
           ref_type="transload", ref_id=c.id, ref_no=c.container_no, actor_id=user.id)
    charge(db, user.tenant_id, c.client_code, "transload_box", t["boxes_received"], dedupe_key=f"tl-box:{c.id}",
           ref_type="transload", ref_id=c.id, ref_no=c.container_no, actor_id=user.id)
    db.commit()
    return container_dict(db, c, detail=True)


# ── receiving (扫码收货 / 上架) ────────────────────────────────────────────────

def _open_for_receipt(db: Session, hu: HandlingUnit) -> TransloadContainer:
    c = db.get(TransloadContainer, hu.container_id)
    if hu.status == "void":
        bad(409, "This pallet mark is void and cannot be received")
    if c.status == "forecast":
        bad(409, "Gate the container in (收柜拍照) before receiving")
    if c.status in ("closed", "cancelled"):
        bad(409, f"Container {c.container_no} is {c.status}; no more receipts")
    return c


@router.get("/pallets/{code}")
def get_pallet(code: str, user: User = Depends(current_user), db: Session = Depends(db_session)):
    hu = find_pallet(db, user, code)
    c = db.get(TransloadContainer, hu.container_id)
    d = pallet_dict(db, hu, c)
    d["container"] = {"id": c.id, "status": c.status, "container_no": c.container_no}
    d["boxes"] = [as_dict(b, "box_code", "advised", "advised_dest", "scanned_at") for b in db.scalars(
        select(TransloadBox).where(TransloadBox.pallet_id == hu.id).order_by(TransloadBox.scanned_at)).all()]
    d["progress"] = container_stats(db, c)
    return d


class BoxScanIn(BaseModel):
    box_code: str = Field(min_length=1, max_length=120)


@router.post("/pallets/{code}/boxes")
def scan_box(code: str, body: BoxScanIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    """Box-by-box counting (逐箱扫码): each box code once per container; list / destination mismatches flagged."""
    hu = find_pallet(db, user, code, lock=True)
    c = _open_for_receipt(db, hu)
    if hu.status != "created":
        bad(409, "This pallet is already received; edit its box count instead of scanning more boxes")
    box_code = body.box_code.strip()
    if norm(box_code) == hu.code or "|" in box_code:
        bad(422, "That is a pallet mark, not a box label")
    row = db.scalar(select(TransloadBox).where(TransloadBox.container_id == c.id, TransloadBox.box_code == box_code).with_for_update())
    if row and row.pallet_id:
        other = db.get(HandlingUnit, row.pallet_id)
        bad(409, f"Box {box_code} was already scanned " + ("on this pallet" if other.id == hu.id else f"on {other.dest}-{other.seq_no}")
            + " (not counted again)")
    has_list = bool(db.scalar(select(TransloadBox.id).where(TransloadBox.container_id == c.id, TransloadBox.advised.is_(True)).limit(1)))
    if row is None:
        row = TransloadBox(container_id=c.id, box_code=box_code, advised=False)
        db.add(row)
    row.pallet_id, row.scanned_at, row.scanned_by = hu.id, utcnow(), user.id
    db.flush()
    warning = ""
    if has_list and not row.advised:
        warning = f"Box {box_code} is not on the advised box list"
    elif row.advised_dest and row.advised_dest != hu.dest:
        warning = f"Mixed pallet! Box {box_code} belongs to {row.advised_dest}, not {hu.dest}"
    count = db.scalar(select(func.count(TransloadBox.id)).where(TransloadBox.pallet_id == hu.id)) or 0
    db.commit()
    return {"scanned_boxes": count, "warning": warning, "pallet": f"{hu.dest}-{hu.seq_no}"}


@router.post("/pallets/{code}/boxes/undo")
def undo_box(code: str, clear: bool = False, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    hu = find_pallet(db, user, code, lock=True)
    if hu.status != "created":
        bad(409, "The pallet is received; scanned boxes can no longer be removed")
    rows = db.scalars(select(TransloadBox).where(TransloadBox.pallet_id == hu.id).order_by(TransloadBox.scanned_at.desc())).all()
    for row in rows if clear else rows[:1]:
        if row.advised:
            row.pallet_id, row.scanned_at = None, None
        else:
            db.delete(row)
    db.commit()
    return {"scanned_boxes": db.scalar(select(func.count(TransloadBox.id)).where(TransloadBox.pallet_id == hu.id)) or 0}


class PalletReceiveIn(BaseModel):
    boxes: Optional[int] = Field(default=None, ge=1, le=10000)
    use_scanned: bool = False
    location_code: str = Field(default="", max_length=80)


@router.post("/pallets/{code}/receive")
def receive_pallet(code: str, body: PalletReceiveIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    hu = find_pallet(db, user, code, lock=True)
    c = _open_for_receipt(db, hu)
    if hu.status != "created":
        bad(409, f"Pallet {hu.dest}-{hu.seq_no} is already received ({hu.actual_boxes} boxes); use edit to correct it")
    scanned = db.scalar(select(func.count(TransloadBox.id)).where(TransloadBox.pallet_id == hu.id)) or 0
    if body.use_scanned:
        if not scanned:
            bad(422, "No boxes scanned on this pallet yet; scan boxes or enter the count")
        boxes, mode = scanned, "scan"
    else:
        if not body.boxes:
            bad(422, "Enter the number of boxes actually on this pallet (本托实收箱数)")
        if scanned and scanned != body.boxes:
            bad(409, f"{scanned} boxes were scanned on this pallet but {body.boxes} entered; use the scanned count or clear the scans")
        boxes, mode = body.boxes, "manual"
    loc = get_location(db, user.tenant_id, body.location_code, PALLET_ZONES) if body.location_code else None
    now = utcnow()
    hu.status, hu.actual_boxes, hu.receive_mode, hu.received_at, hu.received_by = "received", boxes, mode, now, user.id
    if loc:
        hu.location_id, hu.putaway_at = loc.id, now
    mixed = db.scalars(select(TransloadBox).where(TransloadBox.pallet_id == hu.id, TransloadBox.advised_dest != "",
                                                  TransloadBox.advised_dest != hu.dest)).all()
    if mixed:
        raise_exception(db, user.tenant_id, "transload_mixed",
            f"{c.container_no} pallet {hu.dest}-{hu.seq_no} holds {len(mixed)} box(es) advised for other destinations: "
            + ", ".join(f"{b.box_code}→{b.advised_dest}" for b in mixed[:10]), dedupe_key=f"tl-mixed:{hu.id}",
            ref_type="transload", ref_id=c.id, ref_no=c.container_no, client_code=c.client_code)
    ledger(db, user, "transload_receive", None, boxes, doc_ref=c.container_no, location=loc.code if loc else "",
           notes=f"{hu.code} {mode}", client_code=c.client_code)
    db.commit()
    return pallet_dict(db, hu, c)


class EditBoxesIn(BaseModel):
    boxes: int = Field(ge=1, le=10000)
    reason: str = Field(min_length=2, max_length=300)


@router.post("/pallets/{code}/edit-boxes")
def edit_boxes(code: str, body: EditBoxesIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    hu = find_pallet(db, user, code, lock=True)
    if hu.status != "received" or hu.loading_id:
        bad(409, "Only received pallets that are not on a truck can be corrected")
    old = hu.actual_boxes
    hu.actual_boxes = body.boxes
    ledger(db, user, "transload_box_edit", None, body.boxes - old, doc_ref=hu.code, notes=f"{old} → {body.boxes}: {body.reason}",
           client_code=hu.client_code)
    db.commit()
    return pallet_dict(db, hu)


class PutawayIn(BaseModel):
    location_code: str = Field(min_length=1, max_length=80)


@router.post("/pallets/{code}/putaway")
def putaway_pallet(code: str, body: PutawayIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    hu = find_pallet(db, user, code, lock=True)
    if hu.status != "received":
        bad(409, "Receive the pallet first" if hu.status == "created" else f"Pallet is {hu.status}")
    if hu.loading_id and not hu.needs_return:
        bad(409, "The pallet is bound to an active loading")
    loc = get_location(db, user.tenant_id, body.location_code, PALLET_ZONES)
    hu.location_id, hu.putaway_at = loc.id, utcnow()
    if hu.needs_return:
        hu.needs_return = False
    db.commit()
    return pallet_dict(db, hu)


# ── outbound plans (计划出库) ──────────────────────────────────────────────────

def _plan(db: Session, user: User, pid: str, *, lock: bool = False) -> OutboundPlan:
    stmt = select(OutboundPlan).where(OutboundPlan.id == pid, OutboundPlan.tenant_id == user.tenant_id)
    row = db.scalar(stmt.with_for_update() if lock else stmt)
    if row is None or (user.role == "client" and row.client_code != user.client_code):
        bad(404, "Outbound plan not found")
    return row


def plan_dict(db: Session, p: OutboundPlan) -> dict:
    items = db.scalars(select(PlanItem).where(PlanItem.plan_id == p.id)).all()
    pallets = []
    for it in items:
        hu = db.get(HandlingUnit, it.hu_id)
        c = db.get(TransloadContainer, hu.container_id)
        pallets.append({**pallet_dict(db, hu, c), "temp_added": it.temp_added, "reason": it.reason})
    loading = db.scalar(select(Loading).where(Loading.plan_id == p.id).order_by(Loading.started_at.desc()))
    return {**as_dict(p), "pallets": pallets, "pallet_count": len(pallets), "boxes": sum(x["actual_boxes"] for x in pallets),
            "loading": as_dict(loading, "id", "load_no", "status", "dock") if loading else None}


def _plannable(db: Session, user: User, hu: HandlingUnit, plan: OutboundPlan, override_reason: str) -> None:
    label = f"{hu.dest}-{hu.seq_no}"
    if hu.status != "received":
        bad(409, f"{label} cannot be planned: it is {hu.status}" + (" (not received yet)" if hu.status == "created" else ""))
    if hu.needs_return:
        bad(409, f"{label} was taken off a truck; confirm it is back at its location first")
    if plan.client_code and hu.client_code != plan.client_code:
        bad(409, f"{label} belongs to client {hu.client_code}; one plan serves one client")
    other = db.scalar(select(OutboundPlan.plan_no).join(PlanItem, PlanItem.plan_id == OutboundPlan.id).where(
        PlanItem.hu_id == hu.id, OutboundPlan.status.in_(["open", "loading"]), OutboundPlan.id != plan.id))
    if other:
        bad(409, f"{label} is already in plan {other}")
    if hu.dest != plan.dest:
        if user.role != "admin" or not override_reason.strip():
            bad(409, f"{label} is for {hu.dest}, the plan goes to {plan.dest}. Wrong pallet? (admin override with reason)")


class PlanIn(BaseModel):
    dest: str = Field(min_length=1, max_length=60)
    pallet_codes: list[str] = Field(min_length=1, max_length=500)
    notes: str = Field(default="", max_length=1000)
    override_reason: str = Field(default="", max_length=300)


@router.post("/plans", status_code=201)
def create_plan(body: PlanIn, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    pallets = [find_pallet(db, user, c, lock=True) for c in dict.fromkeys(body.pallet_codes)]
    clients = {p.client_code for p in pallets}
    if len(clients) != 1:
        bad(409, "A plan can only contain pallets of one client")
    plan = OutboundPlan(tenant_id=user.tenant_id, plan_no=new_no("OP"), client_code=clients.pop(), dest=norm(body.dest),
                        notes=body.notes, created_by=user.id)
    db.add(plan)
    db.flush()
    for hu in pallets:
        _plannable(db, user, hu, plan, body.override_reason)
        db.add(PlanItem(plan_id=plan.id, hu_id=hu.id, added_by=user.id, reason=body.override_reason))
    db.commit()
    return plan_dict(db, plan)


@router.get("/plans")
def list_plans(status: str = "", user: User = Depends(current_user), db: Session = Depends(db_session)):
    stmt = select(OutboundPlan).where(OutboundPlan.tenant_id == user.tenant_id)
    if user.role == "client":
        stmt = stmt.where(OutboundPlan.client_code == user.client_code)
    if status:
        stmt = stmt.where(OutboundPlan.status.in_(status.split(",")))
    return [plan_dict(db, p) for p in db.scalars(stmt.order_by(OutboundPlan.created_at.desc()).limit(300)).all()]


@router.get("/plannable")
def plannable_pallets(dest: str = "", container_id: str = "", user: User = Depends(current_user), db: Session = Depends(db_session)):
    stmt = select(HandlingUnit).where(HandlingUnit.tenant_id == user.tenant_id, HandlingUnit.container_type == "transload",
                                      HandlingUnit.hu_type == "pallet", HandlingUnit.status == "received",
                                      HandlingUnit.needs_return.is_(False))
    if user.role == "client":
        stmt = stmt.where(HandlingUnit.client_code == user.client_code)
    if dest:
        stmt = stmt.where(HandlingUnit.dest == norm(dest))
    if container_id:
        stmt = stmt.where(HandlingUnit.container_id == container_id)
    planned = set(db.scalars(select(PlanItem.hu_id).join(OutboundPlan, OutboundPlan.id == PlanItem.plan_id).where(
        OutboundPlan.tenant_id == user.tenant_id, OutboundPlan.status.in_(["open", "loading"]))).all())
    out = []
    for hu in db.scalars(stmt.order_by(HandlingUnit.received_at)).all():
        if hu.id not in planned:
            out.append(pallet_dict(db, hu, db.get(TransloadContainer, hu.container_id)))
    return out


class CodesIn(BaseModel):
    codes: list[str] = Field(min_length=1, max_length=500)
    override_reason: str = Field(default="", max_length=300)


@router.post("/plans/{pid}/add")
def plan_add(pid: str, body: CodesIn, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    plan = _plan(db, user, pid, lock=True)
    if plan.status not in ("open", "loading"):
        bad(409, f"Plan is {plan.status}")
    for code in dict.fromkeys(body.codes):
        hu = find_pallet(db, user, code, lock=True)
        if db.scalar(select(PlanItem.id).where(PlanItem.plan_id == plan.id, PlanItem.hu_id == hu.id)):
            continue
        _plannable(db, user, hu, plan, body.override_reason)
        db.add(PlanItem(plan_id=plan.id, hu_id=hu.id, added_by=user.id, reason=body.override_reason))
    db.commit()
    return plan_dict(db, plan)


def _unbind(db: Session, loading: Loading, hu: HandlingUnit) -> None:
    """Take a pallet off the truck: it must be confirmed back at its location afterwards.
    A split tail pallet is merged back with its untouched remainder first."""
    item = db.scalar(select(LoadingItem).where(LoadingItem.loading_id == loading.id, LoadingItem.hu_id == hu.id))
    if item is None:
        return
    if item.split_from_boxes:
        rem = db.get(HandlingUnit, item.remainder_hu_id)
        if rem.status != "received" or rem.loading_id or db.scalar(select(PlanItem.id).join(
                OutboundPlan, OutboundPlan.id == PlanItem.plan_id).where(PlanItem.hu_id == rem.id,
                OutboundPlan.status.in_(["open", "loading"]))):
            bad(409, f"The remainder pallet {rem.dest}-{rem.seq_no} is already planned or moved; unbind is not possible")
        hu.actual_boxes = item.split_from_boxes
        db.delete(rem)
    db.delete(item)
    hu.needs_return, hu.loading_id = True, loading.id


@router.post("/plans/{pid}/remove")
def plan_remove(pid: str, body: CodesIn, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    """Removing a pallet that is already on the truck sends it back: it must be confirmed at its location."""
    plan = _plan(db, user, pid, lock=True)
    if plan.status not in ("open", "loading"):
        bad(409, f"Plan is {plan.status}")
    loading = db.scalar(select(Loading).where(Loading.plan_id == plan.id, Loading.status == "active"))
    for code in dict.fromkeys(body.codes):
        hu = find_pallet(db, user, code, lock=True)
        item = db.scalar(select(PlanItem).where(PlanItem.plan_id == plan.id, PlanItem.hu_id == hu.id))
        if item is None:
            continue
        if loading:
            _unbind(db, loading, hu)
        db.delete(item)
    db.commit()
    return plan_dict(db, plan)


@router.post("/plans/{pid}/cancel")
def cancel_plan(pid: str, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    plan = _plan(db, user, pid, lock=True)
    if plan.status != "open":
        bad(409, "Only plans that are not being loaded can be cancelled")
    plan.status = "cancelled"
    db.commit()
    return plan_dict(db, plan)


# ── loading (装车出库) ─────────────────────────────────────────────────────────

def _loading(db: Session, user: User, lid: str, *, lock: bool = False) -> Loading:
    stmt = select(Loading).where(Loading.id == lid, Loading.tenant_id == user.tenant_id)
    row = db.scalar(stmt.with_for_update() if lock else stmt)
    if row is None:
        bad(404, "Loading not found")
    return row


def loading_dict(db: Session, ld: Loading) -> dict:
    items = db.scalars(select(LoadingItem).where(LoadingItem.loading_id == ld.id).order_by(LoadingItem.scanned_at)).all()
    plan = db.get(OutboundPlan, ld.plan_id)
    planned = db.scalars(select(PlanItem.hu_id).where(PlanItem.plan_id == plan.id)).all()
    bound = {i.hu_id for i in items}
    returns = db.scalars(select(HandlingUnit).where(HandlingUnit.loading_id == ld.id, HandlingUnit.needs_return.is_(True))).all()
    return {**as_dict(ld), "plan_no": plan.plan_no, "client_code": plan.client_code,
            "items": [{**pallet_dict(db, db.get(HandlingUnit, i.hu_id)), "boxes": i.boxes, "split_from_boxes": i.split_from_boxes,
                       "remainder": (db.get(HandlingUnit, i.remainder_hu_id).code if i.remainder_hu_id else None)} for i in items],
            "not_loaded": [pallet_dict(db, db.get(HandlingUnit, h)) for h in planned if h not in bound],
            "pending_returns": [pallet_dict(db, h) for h in returns],
            "pallets": len(items), "boxes": sum(i.boxes for i in items), "photos": photo_list(db, "loading", ld.id)}


class LoadingIn(BaseModel):
    plan_id: str
    dock: str = Field(min_length=1, max_length=40)
    vehicle_no: str = Field(default="", max_length=40)
    photo_ids: list[str] = Field(min_length=2, max_length=10)


@router.post("/loadings", status_code=201)
def start_loading(body: LoadingIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    plan = _plan(db, user, body.plan_id, lock=True)
    if plan.status != "open":
        bad(409, "This plan is " + ("already being loaded" if plan.status == "loading" else plan.status))
    if not db.scalar(select(PlanItem.id).where(PlanItem.plan_id == plan.id).limit(1)):
        bad(409, "The plan has no pallets")
    ld = Loading(tenant_id=user.tenant_id, load_no=new_no("LD"), plan_id=plan.id, dest=plan.dest, dock=body.dock.strip().upper(),
                 vehicle_no=body.vehicle_no.strip().upper(), started_by=user.id)
    db.add(ld)
    db.flush()
    attach_photos(db, user, body.photo_ids, ref_type="loading", ref_id=ld.id, client_code=plan.client_code,
                  required_kinds=("plate", "dock"))
    plan.status = "loading"
    db.commit()
    return loading_dict(db, ld)


@router.get("/loadings")
def list_loadings(status: str = "", user: User = Depends(current_user), db: Session = Depends(db_session)):
    stmt = select(Loading).where(Loading.tenant_id == user.tenant_id)
    if status:
        stmt = stmt.where(Loading.status == status)
    rows = db.scalars(stmt.order_by(Loading.started_at.desc()).limit(300)).all()
    out = [loading_dict(db, x) for x in rows]
    return [x for x in out if user.role != "client" or x["client_code"] == user.client_code]


@router.get("/loadings/{lid}")
def get_loading(lid: str, user: User = Depends(current_user), db: Session = Depends(db_session)):
    d = loading_dict(db, _loading(db, user, lid))
    if user.role == "client" and d["client_code"] != user.client_code:
        bad(404, "Loading not found")
    return d


def _active(db: Session, user: User, lid: str) -> Loading:
    ld = _loading(db, user, lid, lock=True)
    if ld.status != "active":
        bad(409, f"Loading {ld.load_no} is {ld.status}")
    return ld


class ScanIn(BaseModel):
    code: str = Field(min_length=3, max_length=200)
    reason: str = Field(default="", max_length=300)


def _bind(db: Session, user: User, ld: Loading, hu: HandlingUnit) -> None:
    label = f"{hu.dest}-{hu.seq_no}"
    if hu.status == "void":
        bad(409, f"{label} is a void mark – do not load it")
    if hu.status == "created":
        bad(409, f"{label} has not been received; receive it (box count) before loading")
    if hu.status == "loaded":
        bad(409, f"{label} has already left on {hu.loaded_at:%Y-%m-%d}")
    if hu.needs_return:
        bad(409, f"{label} was taken off a truck; confirm it is back first")
    if db.scalar(select(LoadingItem.id).where(LoadingItem.hu_id == hu.id).join(Loading, Loading.id == LoadingItem.loading_id)
                 .where(Loading.status == "active")):
        bad(409, f"{label} is already loaded on an active truck")
    db.add(LoadingItem(loading_id=ld.id, hu_id=hu.id, boxes=hu.actual_boxes, scanned_by=user.id))
    hu.loading_id = ld.id


@router.post("/loadings/{lid}/scan")
def loading_scan(lid: str, body: ScanIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    ld = _active(db, user, lid)
    hu = find_pallet(db, user, body.code, lock=True)
    if not db.scalar(select(PlanItem.id).where(PlanItem.plan_id == ld.plan_id, PlanItem.hu_id == hu.id)):
        plan = db.get(OutboundPlan, ld.plan_id)
        bad(409, f"{hu.dest}-{hu.seq_no} is not in plan {plan.plan_no} ({plan.dest}) – do not load. "
                 "If it must go, add it as a temporary addition with a reason (临时增补)")
    _bind(db, user, ld, hu)
    db.commit()
    return loading_dict(db, ld)


@router.post("/loadings/{lid}/temp-add")
def loading_temp_add(lid: str, body: ScanIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    ld = _active(db, user, lid)
    if not body.reason.strip():
        bad(422, "Give the reason for the temporary addition")
    plan = db.get(OutboundPlan, ld.plan_id)
    hu = find_pallet(db, user, body.code, lock=True)
    if not db.scalar(select(PlanItem.id).where(PlanItem.plan_id == plan.id, PlanItem.hu_id == hu.id)):
        _plannable(db, user, hu, plan, body.reason if user.role == "admin" else "")
        db.add(PlanItem(plan_id=plan.id, hu_id=hu.id, temp_added=True, reason=body.reason, added_by=user.id))
        db.flush()
    _bind(db, user, ld, hu)
    db.commit()
    return loading_dict(db, ld)


@router.post("/loadings/{lid}/unbind")
def loading_unbind(lid: str, body: ScanIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    ld = _active(db, user, lid)
    hu = find_pallet(db, user, body.code, lock=True)
    if not db.scalar(select(LoadingItem.id).where(LoadingItem.loading_id == ld.id, LoadingItem.hu_id == hu.id)):
        bad(404, "This pallet is not on this truck")
    _unbind(db, ld, hu)
    db.commit()
    return loading_dict(db, ld)


class SplitIn(BaseModel):
    code: str = Field(min_length=3, max_length=200)
    loaded_boxes: int = Field(ge=1, le=10000)


@router.post("/loadings/{lid}/split")
def loading_split(lid: str, body: SplitIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    """Tail pallet (尾托): only part of the boxes fit. The rest becomes a remainder pallet ``P01R``
    at the original location, keeping the original receipt date; print its new mark."""
    ld = _active(db, user, lid)
    hu = find_pallet(db, user, body.code, lock=True)
    item = db.scalar(select(LoadingItem).where(LoadingItem.loading_id == ld.id, LoadingItem.hu_id == hu.id))
    if item is None:
        bad(404, "Scan the pallet onto this truck first")
    if item.split_from_boxes:
        bad(409, "This pallet was already split; unbind it to split again")
    if not 1 <= body.loaded_boxes < item.boxes:
        bad(422, f"Loaded boxes must be between 1 and {item.boxes - 1}")
    c = db.get(TransloadContainer, hu.container_id)
    seq, k = f"{hu.seq_no}R", 1
    while db.scalar(select(HandlingUnit.id).where(HandlingUnit.container_type == "transload", HandlingUnit.container_id == c.id,
                                                  HandlingUnit.dest == hu.dest, HandlingUnit.seq_no == seq)):
        k += 1
        seq = f"{hu.seq_no}R{k}"
    rem = _new_pallet(db, c, hu.dest, hu.cbm, seq=seq)
    rem.status, rem.actual_boxes, rem.receive_mode = "received", item.boxes - body.loaded_boxes, "split"
    rem.received_at, rem.received_by, rem.location_id, rem.remainder_of = hu.received_at, user.id, hu.location_id, hu.id
    rem.putaway_at = utcnow() if hu.location_id else None
    item.split_from_boxes, item.boxes, item.remainder_hu_id = item.boxes, body.loaded_boxes, rem.id
    hu.actual_boxes = body.loaded_boxes
    db.commit()
    loc = db.get(WarehouseLocation, rem.location_id) if rem.location_id else None
    return {**loading_dict(db, ld), "remainder": {"code": rem.code, "label": f"{rem.dest}-{rem.seq_no}", "boxes": rem.actual_boxes,
                                                 "location": loc.code if loc else None}}


class ReturnIn(BaseModel):
    code: str = Field(min_length=3, max_length=200)
    location_code: str = Field(default="", max_length=80)


@router.post("/pallets/confirm-return")
def confirm_return(body: ReturnIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    hu = find_pallet(db, user, body.code, lock=True)
    if not hu.needs_return:
        bad(409, "This pallet does not need a return confirmation")
    if body.location_code:
        hu.location_id = get_location(db, user.tenant_id, body.location_code, PALLET_ZONES).id
    hu.needs_return, hu.loading_id, hu.putaway_at = False, None, utcnow()
    db.commit()
    return pallet_dict(db, hu)


class FinishIn(BaseModel):
    photo_ids: list[str] = Field(min_length=1, max_length=10)


@router.post("/loadings/{lid}/finish")
def finish_loading(lid: str, body: FinishIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    ld = _active(db, user, lid)
    items = db.scalars(select(LoadingItem).where(LoadingItem.loading_id == ld.id)).all()
    if not items:
        bad(409, "No pallets are bound to this truck")
    pending = db.scalars(select(HandlingUnit).where(HandlingUnit.loading_id == ld.id, HandlingUnit.needs_return.is_(True))).all()
    if pending:
        bad(409, f"{len(pending)} pallet(s) taken off this truck must be confirmed back at their location first: "
                 + ", ".join(f"{p.dest}-{p.seq_no}" for p in pending))
    plan = db.get(OutboundPlan, ld.plan_id)
    attach_photos(db, user, body.photo_ids, ref_type="loading", ref_id=ld.id, client_code=plan.client_code,
                  required_kinds=("full",))
    now = utcnow()
    for it in items:
        hu = db.get(HandlingUnit, it.hu_id)
        hu.status, hu.loaded_at, hu.location_id = "loaded", now, None
        ledger(db, user, "transload_load", None, -it.boxes, doc_ref=ld.load_no, notes=f"{hu.code} → {ld.dest} dock {ld.dock}",
               client_code=hu.client_code)
    bound = {i.hu_id for i in items}
    left = [pi for pi in db.scalars(select(PlanItem).where(PlanItem.plan_id == plan.id)).all() if pi.hu_id not in bound]
    for pi in left:
        db.delete(pi)  # not loaded: free again for a later plan
    ld.status, ld.ended_at = "done", now
    plan.status, plan.done_at = "done", now
    from ext.openapi import emit
    emit(db, user.tenant_id, plan.client_code, "transload.loaded", {"load_no": ld.load_no, "plan_no": plan.plan_no, "dest": ld.dest,
         "dock": ld.dock, "vehicle_no": ld.vehicle_no, "pallets": [db.get(HandlingUnit, i.hu_id).code for i in items],
         "boxes": sum(i.boxes for i in items)})
    charge(db, user.tenant_id, plan.client_code, "transload_pallet_out", len(items), dedupe_key=f"tl-out:{ld.id}",
           ref_type="loading", ref_id=ld.id, ref_no=ld.load_no, actor_id=user.id)
    db.commit()
    return {**loading_dict(db, ld), "left_in_warehouse": len(left)}


@router.post("/loadings/{lid}/cancel")
def cancel_loading(lid: str, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    ld = _active(db, user, lid)
    for it in db.scalars(select(LoadingItem).where(LoadingItem.loading_id == ld.id)).all():
        _unbind(db, ld, db.get(HandlingUnit, it.hu_id))
    ld.status, ld.ended_at = "cancelled", utcnow()
    db.get(OutboundPlan, ld.plan_id).status = "open"
    db.commit()
    return loading_dict(db, ld)


# ── statistics / export (统计对比) ─────────────────────────────────────────────

@router.get("/stats")
def transload_stats(user: User = Depends(current_user), db: Session = Depends(db_session)):
    stmt = select(TransloadContainer).where(TransloadContainer.tenant_id == user.tenant_id, TransloadContainer.status != "cancelled")
    if user.role == "client":
        stmt = stmt.where(TransloadContainer.client_code == user.client_code)
    out = []
    for c in db.scalars(stmt.order_by(TransloadContainer.created_at.desc()).limit(500)).all():
        for row in container_stats(db, c)["by_dest"]:
            out.append({"container_no": c.container_no, "client_code": c.client_code, "status": c.status, **row})
    in_stock = db.scalars(select(HandlingUnit).where(HandlingUnit.tenant_id == user.tenant_id, HandlingUnit.container_type == "transload",
        HandlingUnit.status == "received", *([HandlingUnit.client_code == user.client_code] if user.role == "client" else []))).all()
    return {"rows": out, "in_stock": {"pallets": len(in_stock), "boxes": sum(x.actual_boxes for x in in_stock)}}


@router.get("/pallets.csv")
def export_pallets(user: User = Depends(current_user), db: Session = Depends(db_session)):
    stmt = select(HandlingUnit, TransloadContainer).join(TransloadContainer, TransloadContainer.id == HandlingUnit.container_id).where(
        HandlingUnit.tenant_id == user.tenant_id, HandlingUnit.container_type == "transload")
    if user.role == "client":
        stmt = stmt.where(HandlingUnit.client_code == user.client_code)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["container", "client", "dest", "pallet", "code", "status", "boxes", "mode", "location", "received_at",
                "loaded_at", "remainder_of"])
    for hu, c in db.execute(stmt.order_by(TransloadContainer.created_at, HandlingUnit.dest, HandlingUnit.seq_no)).all():
        loc = db.get(WarehouseLocation, hu.location_id) if hu.location_id else None
        w.writerow([main.csv_safe_cell(x) for x in (c.container_no, c.client_code, hu.dest, hu.seq_no, hu.code, hu.status,
                    hu.actual_boxes, hu.receive_mode, loc.code if loc else "", hu.received_at or "", hu.loaded_at or "",
                    "yes" if hu.remainder_of else "")])
    return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="transload-pallets.csv"'})


# ── storage after free days (超免堆期仓租) ──────────────────────────────────────

def accrue_transload_storage(db: Session, tenant_id: str, day: date) -> int:
    """One pallet-day for every pallet still in the warehouse beyond the client's free days.
    Day 1 is the receipt day; with 14 free days, charging starts on day 15."""
    from ext.models import Client
    counts: dict[str, int] = {}
    for hu in db.scalars(select(HandlingUnit).where(HandlingUnit.tenant_id == tenant_id, HandlingUnit.container_type == "transload",
                                                    HandlingUnit.status == "received")).all():
        if not hu.received_at or main.as_utc(hu.received_at).date() > day:
            continue
        client = db.scalar(select(Client).where(Client.tenant_id == tenant_id, Client.code == hu.client_code))
        free = client.transload_free_days if client and client.transload_free_days is not None else 14
        if (day - main.as_utc(hu.received_at).date()).days + 1 > free:
            counts[hu.client_code] = counts.get(hu.client_code, 0) + 1
    posted = 0
    for client_code, n in counts.items():
        if charge(db, tenant_id, client_code, "transload_pallet_day", n, dedupe_key=f"tl-storage:{client_code}:{day.isoformat()}",
                  ref_type="storage", ref_no=day.isoformat(), on=day, note=f"{n} pallet(s) beyond free days"):
            posted += 1
    return posted


def transload_monitors(db: Session, tenant_id: str, now: datetime, flag) -> None:
    from datetime import timedelta
    for c in db.scalars(select(TransloadContainer).where(TransloadContainer.tenant_id == tenant_id,
                                                        TransloadContainer.status == "gated_in")).all():
        if c.gate_in_at and main.as_utc(c.gate_in_at) < now - timedelta(hours=24):
            flag("transload_sla", f"{c.container_no} gated in {c.gate_in_at:%Y-%m-%d %H:%M} and still not closed",
                 f"tl-sla:{c.id}", ref_type="transload", ref_id=c.id, ref_no=c.container_no, client_code=c.client_code)
    for ld in db.scalars(select(Loading).where(Loading.tenant_id == tenant_id, Loading.status == "active")).all():
        if main.as_utc(ld.started_at) < now - timedelta(hours=12):
            flag("loading_sla", f"Loading {ld.load_no} at dock {ld.dock} started {ld.started_at:%Y-%m-%d %H:%M} and is not finished",
                 f"ld-sla:{ld.id}", ref_type="loading", ref_id=ld.id, ref_no=ld.load_no)
    stuck = db.scalars(select(HandlingUnit).where(HandlingUnit.tenant_id == tenant_id, HandlingUnit.needs_return.is_(True))).all()
    if stuck:
        flag("pallet_return_pending", f"{len(stuck)} pallet(s) taken off trucks are not confirmed back: "
             + ", ".join(f"{h.dest}-{h.seq_no}" for h in stuck[:20]), f"tl-return:{now.date()}")
    if not main.own_stock_enabled(db, tenant_id):  # 0.10: free storage days are seller billing, own stock only
        return
    from ext.models import Client
    soon: dict[str, int] = {}
    for hu in db.scalars(select(HandlingUnit).where(HandlingUnit.tenant_id == tenant_id, HandlingUnit.container_type == "transload",
                                                    HandlingUnit.status == "received")).all():
        client = db.scalar(select(Client).where(Client.tenant_id == tenant_id, Client.code == hu.client_code))
        free = client.transload_free_days if client else 14
        age = (now.date() - main.as_utc(hu.received_at).date()).days + 1
        if age >= free - 2:
            soon[hu.client_code] = soon.get(hu.client_code, 0) + 1
    for client_code, n in soon.items():
        flag("transload_free_days", f"{n} pallet(s) are within 2 days of the end of free storage or already charged; plan their outbound",
             f"tl-free:{client_code}:{now.date()}", client_code=client_code, needs_client=True)
