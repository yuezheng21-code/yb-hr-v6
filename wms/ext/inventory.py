"""In-warehouse operations: bin transfers, holds / releases, destruction, cycle counts with blind
first count and independent recount, and inventory reports (stock snapshot, age, expiry, ledger).

Error-proofing: reserved stock cannot be moved, held or destroyed; destruction only from held or
damaged stock and only with a client approval reference; a count variance is posted to the
review flow only after a second, independent count confirms it; counted bins are frozen until
their lines are settled; a returns B-stock lot (opened / used / refurbished returns, hold reason
「B 品 / …」 or a lot a b_stock return unit is booked on) is never released to available stock (UWG:
it would be picked and shipped as new goods) — B-stock is sold through its own channel. The same for
every lot a return unit is booked on (per unit or quick QC) unless all of them are sealed units decided
restock / repack_relabel: opened / used / refurbished returns and returns decided quarantine /
return_to_client … are handled per unit (regrade → B-stock, or return_to_client released with a handover
reference, which books them out), never through a release of the hold.
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

import main
from main import (SKU, FlowPool, InventoryLot, Operation, User, WarehouseLocation, current_user, db_session,
                  require_roles, utcnow)
from ext.common import (STOCK_ZONES, as_dict, bad, charge, client_scope, get_location, move_stock, new_no,
                        raise_exception, resolve_sku, stock_out_lot)
from ext.grading import DISPOSITIONS, NEW_GOODS_DISPOSITIONS, USE_STATES
from ext.models import CountLine, CountTask, InboundLine, InboundOrder, ReturnUnit

router = APIRouter(prefix="/api/v2", tags=["wms inventory"])


class MoveIn(BaseModel):
    event_id: str = Field(min_length=4, max_length=160)
    sku: str = Field(min_length=1, max_length=160)
    from_location: str = Field(min_length=1, max_length=80)
    to_location: str = Field(min_length=1, max_length=80)
    quantity: int = Field(gt=0, le=10**6)
    lot_code: str = Field(default="", max_length=120)


@router.post("/inventory/move")
def move(body: MoveIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    fingerprint = main.request_fingerprint(body.sku, body.from_location, body.to_location, body.quantity, body.lot_code)
    if main.find_dedupe(db, user.tenant_id, "move", body.event_id, fingerprint):
        return {"duplicate": True}
    sku = resolve_sku(db, user.tenant_id, body.sku)
    source = get_location(db, user.tenant_id, body.from_location, STOCK_ZONES)
    target = get_location(db, user.tenant_id, body.to_location, STOCK_ZONES)
    moves = move_stock(db, user, sku, source, target, body.quantity, lot_code=body.lot_code, action="transfer")
    db.add(main.RequestDedupe(tenant_id=user.tenant_id, scope="move", event_id=body.event_id, fingerprint=fingerprint))
    db.commit()
    return {"duplicate": False, "sku": sku.sku, "moves": moves, "to_location": target.code}


class HoldIn(BaseModel):
    sku: str = Field(min_length=1, max_length=160)
    location_code: str = Field(min_length=1, max_length=80)
    lot_code: str = Field(min_length=1, max_length=120)
    reason: str = Field(min_length=3, max_length=240)


def _lot(db: Session, user: User, body: HoldIn) -> tuple[SKU, InventoryLot]:
    sku = resolve_sku(db, user.tenant_id, body.sku)
    loc = get_location(db, user.tenant_id, body.location_code, STOCK_ZONES, allow_frozen=True)
    lot = db.scalar(select(InventoryLot).where(InventoryLot.tenant_id == user.tenant_id, InventoryLot.sku_id == sku.id,
        InventoryLot.location_id == loc.id, InventoryLot.lot_code == body.lot_code).with_for_update())
    if lot is None:
        bad(404, "Lot not found at this location")
    return sku, lot


@router.post("/inventory/hold")
def hold(body: HoldIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    sku, lot = _lot(db, user, body)
    if lot.reserved_qty:
        bad(409, "Part of this lot is reserved for picking; release or complete those picks first")
    lot.stock_status, lot.hold_reason = "hold", body.reason
    main_ledger(db, user, "hold", sku, lot, body.reason)
    db.commit()
    return main.lot_dict(lot, db)


B_STOCK_PREFIX = "B 品 /"  # hold reason of a returns B-stock lot (ext/return_units._hold_reason, ext/returns quick QC)


def b_stock_ref(db: Session, tenant_id: str, lot: InventoryLot) -> str:
    """'' unless the lot is returns B-stock: its hold reason starts with 「B 品 /」, or a return unit decided b_stock is booked
    on this lot (per unit: lot = unit number; quick QC: the legacy units carry the lot) — also after the hold reason was
    overwritten. Returns what identifies it (the hold reason, else the unit number)."""
    reason = (lot.hold_reason or "").strip()
    if reason.startswith(B_STOCK_PREFIX):
        return reason
    unit = db.scalar(select(ReturnUnit.unit_no).where(ReturnUnit.tenant_id == tenant_id, ReturnUnit.sku_id == lot.sku_id,
                                                      ReturnUnit.stock_lot_code == lot.lot_code, ReturnUnit.disposition == "b_stock")
                     .order_by(ReturnUnit.created_at).limit(1))
    return f"单件 {unit}" if unit else ""


def _units_not_new_goods(tenant_id: str, lot: InventoryLot):
    """Return units booked on this lot (same SKU + lot code, at any location: the lot may have been moved; per-unit and
    quick-QC legacy units alike) that are not a sealed unit decided restock / repack_relabel."""
    return select(ReturnUnit).where(ReturnUnit.tenant_id == tenant_id, ReturnUnit.sku_id == lot.sku_id,
                                    ReturnUnit.stock_lot_code == lot.lot_code,
                                    or_(func.coalesce(ReturnUnit.use_state, "") != "sealed",
                                        func.coalesce(ReturnUnit.disposition, "").not_in(NEW_GOODS_DISPOSITIONS)))


def return_lot_refusal(db: Session, tenant_id: str, lot: InventoryLot) -> str:
    """'' when the held lot may be released to available stock as far as returns go, else the Chinese reason (409).
    UWG: available stock is picked by normal outbound allocation and shipped as new goods, so a lot is refused when it is
    returns B-stock (b_stock_ref), or when ANY return unit is booked on it (same SKU + lot code, at any location: the lot
    may have been moved; per-unit and quick-QC legacy units alike) that is not a sealed unit decided restock /
    repack_relabel — opened / used / refurbished, use state not recorded, or decided quarantine / return_to_client / …
    Those go through the per-unit flow: regrade → B-stock, or return_to_client released with a handover reference."""
    ref = b_stock_ref(db, tenant_id, lot)
    if ref:
        return f"这是退货 B 品批次（{ref}），不能解冻成新品库存；B 品走单独渠道"
    blocking = _units_not_new_goods(tenant_id, lot)
    unit = db.scalar(blocking.order_by(ReturnUnit.created_at, ReturnUnit.id).limit(1))
    if unit is None:
        return ""
    count = db.scalar(select(func.count()).select_from(blocking.subquery())) or 1
    use = USE_STATES.get(unit.use_state or "", "使用状态没记")
    disposition = DISPOSITIONS.get(unit.disposition or "", unit.disposition or "没定处置")
    return (f"这是退货批次（单件 {unit.unit_no}：{use}，处置「{disposition}」" + (f"，共 {count} 件" if count > 1 else "") + "），"
            "不能解冻成新品库存：解冻后正常出库会把它当新品拣货发出（UWG 风险；只有未开封、定了上架的退货才能解冻）。"
            "请在「退货逐件处理」里按件处理：可卖的重新分级定处置（开封、用过、翻新的定「B 品」，按渠道冻结存放）；"
            "要退回货主的定「退回货主」，放行时填交接单号，系统按件出库")


@router.post("/inventory/release-hold")
def release_hold(body: HoldIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    sku, lot = _lot(db, user, body)
    problem = return_lot_refusal(db, user.tenant_id, lot)
    if problem:  # UWG: available stock is picked by normal outbound allocation and shipped as new goods
        bad(409, problem)
    if lot.stock_status == "available":
        bad(409, "Lot is already available")
    if lot.expiry_date and lot.expiry_date < utcnow().date():
        bad(409, "Expired stock cannot be released to available stock")
    lot.stock_status, lot.hold_reason = "available", ""
    main_ledger(db, user, "release_hold", sku, lot, body.reason)
    db.commit()
    return main.lot_dict(lot, db)


@router.get("/inventory/lots")
def list_lots(sku: str = "", location_code: str = "", status: str = "", user: User = Depends(current_user),
              db: Session = Depends(db_session)):
    """Lots with why they are held: hold_reason (staff only), b_stock (a returns B-stock lot) and release_blocked (a
    returns lot that release-hold refuses: B-stock, or return units on it that are not sealed restock units)."""
    stmt = select(InventoryLot).join(SKU, InventoryLot.sku_id == SKU.id).where(InventoryLot.tenant_id == user.tenant_id,
                                                                               InventoryLot.quantity > 0)
    if user.role == "client":
        stmt = stmt.where(SKU.client_code == user.client_code)
    if sku:
        stmt = stmt.where(SKU.sku == sku.strip())
    if location_code:
        loc = db.scalar(select(WarehouseLocation).where(WarehouseLocation.tenant_id == user.tenant_id,
                                                        WarehouseLocation.code == location_code.strip()))
        if loc is None:
            return []
        stmt = stmt.where(InventoryLot.location_id == loc.id)
    if status:
        stmt = stmt.where(InventoryLot.stock_status.in_([s for s in status.split(",") if s]))
    out = []
    for lot in db.scalars(stmt.order_by(InventoryLot.received_at, InventoryLot.lot_code).limit(2000)).all():
        b_stock = bool(b_stock_ref(db, user.tenant_id, lot))
        blocked = b_stock or db.scalar(_units_not_new_goods(user.tenant_id, lot).with_only_columns(ReturnUnit.id).limit(1)) is not None
        row = {**main.lot_dict(lot, db), "b_stock": b_stock, "release_blocked": blocked}
        if user.role != "client":
            row["hold_reason"] = lot.hold_reason or ""
        out.append(row)
    return out


def main_ledger(db: Session, user: User, action: str, sku: SKU, lot: InventoryLot, note: str) -> None:
    from ext.common import ledger
    loc = db.get(WarehouseLocation, lot.location_id)
    ledger(db, user, action, sku, 0, location=loc.code, notes=f"{lot.lot_code}: {note}")


class DestroyIn(HoldIn):
    quantity: int = Field(gt=0, le=10**6)
    client_approval_ref: str = Field(min_length=3, max_length=200)


@router.post("/inventory/destroy")
def destroy(body: DestroyIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    sku, lot = _lot(db, user, body)
    if lot.stock_status == "available":
        bad(409, "Put the stock on hold first; available stock is never destroyed directly")
    if body.quantity > lot.quantity - lot.reserved_qty:
        bad(409, f"Only {lot.quantity - lot.reserved_qty} units in this lot")
    stock_out_lot(db, user, sku, lot, body.quantity, action="destroy", doc_ref=body.client_approval_ref,
                  notes=body.reason)
    charge(db, user.tenant_id, sku.client_code, "destroy_unit", body.quantity,
           dedupe_key=f"destroy:{lot.id}:{body.client_approval_ref}", ref_type="lot", ref_id=lot.id,
           ref_no=body.client_approval_ref, actor_id=user.id)
    db.commit()
    return {"destroyed": body.quantity, "sku": sku.sku, "lot_code": lot.lot_code}


# ── Cycle counts ─────────────────────────────────────────────────────────────

class CountTaskIn(BaseModel):
    location_codes: list[str] = Field(min_length=1, max_length=500)
    blind: bool = True
    freeze: bool = True
    reason: str = Field(default="", max_length=300)


def count_dict(db: Session, task: CountTask, user: User) -> dict:
    d = as_dict(task)
    lines = []
    for line in db.scalars(select(CountLine).where(CountLine.task_id == task.id)).all():
        loc = db.get(WarehouseLocation, line.location_id)
        item = {**as_dict(line), "location_code": loc.code, "sku": db.get(SKU, line.sku_id).sku}
        if task.blind and user.role != "admin" and line.status in {"open", "recount"}:
            item["book_qty"] = None  # blind count: the counter does not see the book quantity
        lines.append(item)
    d["lines"] = lines
    return d


@router.post("/counts", status_code=201)
def create_count(body: CountTaskIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    task = CountTask(tenant_id=user.tenant_id, count_no=new_no("CNT"), blind=body.blind, reason=body.reason,
                     created_by=user.id)
    db.add(task)
    db.flush()
    for code in body.location_codes:
        loc = get_location(db, user.tenant_id, code, STOCK_ZONES, allow_frozen=True)
        for lot_sku in {x.sku_id for x in db.scalars(select(InventoryLot).where(InventoryLot.location_id == loc.id)).all()}:
            book = sum(x.quantity for x in db.scalars(select(InventoryLot).where(InventoryLot.location_id == loc.id,
                                                                                InventoryLot.sku_id == lot_sku)).all())
            db.add(CountLine(task_id=task.id, location_id=loc.id, sku_id=lot_sku, book_qty=book))
        if body.freeze:
            loc.frozen = True
    db.commit()
    return count_dict(db, task, user)


@router.get("/counts")
def list_counts(status: str = "", user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    stmt = select(CountTask).where(CountTask.tenant_id == user.tenant_id)
    if status:
        stmt = stmt.where(CountTask.status == status)
    return [count_dict(db, t, user) for t in db.scalars(stmt.order_by(CountTask.created_at.desc()).limit(200)).all()]


class CountIn(BaseModel):
    location_code: str = Field(min_length=1, max_length=80)
    sku: str = Field(min_length=1, max_length=160)
    counted_qty: int = Field(ge=0, le=10**7)


@router.post("/counts/{task_id}/count")
def count_line(task_id: str, body: CountIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    task = db.scalar(select(CountTask).where(CountTask.id == task_id, CountTask.tenant_id == user.tenant_id).with_for_update())
    if task is None or task.status != "open":
        bad(409, "Count task is not open")
    loc = get_location(db, user.tenant_id, body.location_code, STOCK_ZONES, allow_frozen=True)
    sku = resolve_sku(db, user.tenant_id, body.sku)
    line = db.scalar(select(CountLine).where(CountLine.task_id == task.id, CountLine.location_id == loc.id,
                                             CountLine.sku_id == sku.id))
    if line is None:
        # Found goods that the system does not expect at this bin.
        line = CountLine(task_id=task.id, location_id=loc.id, sku_id=sku.id, book_qty=0)
        db.add(line)
        db.flush()
    if line.status in {"matched", "posted"}:
        bad(409, "This line is already settled")
    if line.status == "open":
        line.counted_qty, line.counted_by = body.counted_qty, user.id
        line.status = "matched" if body.counted_qty == line.book_qty else "recount"
    elif line.status == "recount":
        if line.counted_by == user.id:
            bad(409, "The recount must be done by a different person")
        line.recount_qty = body.counted_qty
        if body.counted_qty == line.book_qty:
            line.status = "matched"  # the independent recount confirms the book: the first count was wrong
        elif body.counted_qty != line.counted_qty:
            # Two counts disagree: the latest becomes the first count of a new round.
            line.counted_qty, line.counted_by, line.recount_qty = body.counted_qty, user.id, None
        else:
            variance = body.counted_qty - line.book_qty
            flow = FlowPool(tenant_id=user.tenant_id, sku_id=sku.id, sku=sku.sku, client_code=sku.client_code,
                            location=loc.code, book_qty=line.book_qty, counted_qty=body.counted_qty, variance_qty=variance,
                            source_event_id=f"count:{line.id}", doc_ref=task.count_no, created_by=user.id,
                            reason=f"cycle count {task.count_no}, confirmed by two counts")
            db.add(flow)
            db.flush()
            line.flow_pool_id, line.status = flow.id, "posted"
            raise_exception(db, user.tenant_id, "count_variance", f"{task.count_no} {loc.code} {sku.sku}: book {line.book_qty}, "
                            f"counted {body.counted_qty} – review in the flow pool", dedupe_key=f"count-var:{line.id}",
                            ref_type="count", ref_id=task.id, ref_no=task.count_no, client_code=sku.client_code)
    db.flush()
    _maybe_unfreeze(db, task, loc)
    db.commit()
    return count_dict(db, task, user)


def _maybe_unfreeze(db: Session, task: CountTask, loc: WarehouseLocation) -> None:
    lines = db.scalars(select(CountLine).where(CountLine.task_id == task.id)).all()
    if all(x.status in {"matched", "posted"} for x in lines if x.location_id == loc.id):
        loc.frozen = False
    if all(x.status in {"matched", "posted"} for x in lines):
        task.status, task.closed_at = "closed", utcnow()


# ── Reports ──────────────────────────────────────────────────────────────────

AGE_BUCKETS = [(0, 30), (31, 60), (61, 90), (91, 180), (181, 365), (366, None)]


@router.get("/reports/stock")
def stock_snapshot(client_code: str = "", user: User = Depends(current_user), db: Session = Depends(db_session)):
    """Per SKU: book, available, reserved, held/damaged and still expected on open inbounds."""
    code = client_scope(user, client_code)
    stmt = select(SKU).where(SKU.tenant_id == user.tenant_id)
    if code:
        stmt = stmt.where(SKU.client_code == code)
    inbound_open = {}
    q = select(InboundLine, InboundOrder).join(InboundOrder, InboundOrder.id == InboundLine.inbound_id).where(
        InboundOrder.tenant_id == user.tenant_id, InboundOrder.status.in_(["submitted", "arrived", "receiving"]))
    for line, _ in db.execute(q).all():
        inbound_open[line.sku_id] = inbound_open.get(line.sku_id, 0) + max(0, line.expected_qty - line.received_qty - line.damaged_qty)
    out = []
    for sku in db.scalars(stmt.order_by(SKU.sku)).all():
        lots = db.scalars(select(InventoryLot).where(InventoryLot.sku_id == sku.id, InventoryLot.quantity > 0)).all()
        reserved = sum(x.reserved_qty for x in lots)
        held = sum(x.quantity for x in lots if x.stock_status != "available")
        out.append({"sku": sku.sku, "title": sku.title, "client_code": sku.client_code, "on_hand": sku.on_hand,
                    "available": max(0, sku.on_hand - reserved - held), "reserved": reserved, "held": held,
                    "inbound_expected": inbound_open.get(sku.id, 0)})
    return out


@router.get("/reports/inventory-age")
def inventory_age(client_code: str = "", user: User = Depends(current_user), db: Session = Depends(db_session)):
    code = client_scope(user, client_code)
    today = utcnow().date()
    stmt = select(InventoryLot, SKU).join(SKU, SKU.id == InventoryLot.sku_id).where(
        InventoryLot.tenant_id == user.tenant_id, InventoryLot.quantity > 0)
    if code:
        stmt = stmt.where(SKU.client_code == code)
    by_sku: dict[str, dict] = {}
    for lot, sku in db.execute(stmt).all():
        age = (today - main.as_utc(lot.received_at).date()).days
        row = by_sku.setdefault(sku.sku, {"sku": sku.sku, "client_code": sku.client_code, "total": 0,
                                          **{f"{a}-{b or '+'}": 0 for a, b in AGE_BUCKETS}})
        for a, b in AGE_BUCKETS:
            if age >= a and (b is None or age <= b):
                row[f"{a}-{b or '+'}"] += lot.quantity
        row["total"] += lot.quantity
    return sorted(by_sku.values(), key=lambda r: r["sku"])


@router.get("/reports/expiry")
def expiry_report(days: int = Query(60, ge=1, le=730), client_code: str = "", user: User = Depends(current_user),
                  db: Session = Depends(db_session)):
    code = client_scope(user, client_code)
    limit = utcnow().date() + timedelta(days=days)
    stmt = select(InventoryLot, SKU).join(SKU, SKU.id == InventoryLot.sku_id).where(
        InventoryLot.tenant_id == user.tenant_id, InventoryLot.quantity > 0,
        InventoryLot.expiry_date.is_not(None), InventoryLot.expiry_date <= limit)
    if code:
        stmt = stmt.where(SKU.client_code == code)
    today = utcnow().date()
    return [{"sku": sku.sku, "client_code": sku.client_code, "lot_code": lot.lot_code,
             "location": db.get(WarehouseLocation, lot.location_id).code, "quantity": lot.quantity,
             "expiry_date": lot.expiry_date.isoformat(), "days_left": (lot.expiry_date - today).days,
             "status": lot.stock_status} for lot, sku in db.execute(stmt.order_by(InventoryLot.expiry_date)).all()]


@router.get("/reports/ledger")
def stock_ledger(sku: str, date_from: Optional[date] = None, user: User = Depends(current_user), db: Session = Depends(db_session)):
    item = resolve_sku(db, user.tenant_id, sku, user.client_code if user.role == "client" else "")
    if user.role == "client" and item.client_code != user.client_code:
        bad(404, "SKU not found")
    stmt = select(Operation).where(Operation.tenant_id == user.tenant_id, Operation.sku == item.sku)
    if date_from:
        stmt = stmt.where(Operation.occurred_at >= date_from)
    rows = db.scalars(stmt.order_by(Operation.occurred_at.desc()).limit(2000)).all()
    return [{"occurred_at": r.occurred_at.isoformat(), "action": r.action, "quantity": r.quantity, "doc_ref": r.doc_ref,
             "location": r.location, "notes": r.notes if user.role != "client" else ""} for r in rows]
