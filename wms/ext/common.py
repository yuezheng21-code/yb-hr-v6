"""Shared helpers for the extension modules.

Every stock movement goes through ``stock_in`` / ``stock_out`` / ``move_stock`` so that the SKU
book total (SKU.on_hand), the lot/location balances (InventoryLot) and the ledger (Operation +
ERP outbox) always change together and negative or over-reserved stock is impossible.
"""
from __future__ import annotations

import json
import uuid
from datetime import date, datetime
from typing import Any, Optional

from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import main
from main import (SKU, InventoryLot, Operation, Outbox, User, WarehouseLocation, adjust_lot_quantity, utcnow)
from ext.models import BalanceTxn, Client, FeeEntry, PriceItem, SkuBarcode, WmsException

STOCK_ZONES = {"receiving", "storage", "pick", "returns", "quarantine"}
PUTAWAY_ZONES = {"storage", "pick"}


def bad(status: int, message: str):
    raise HTTPException(status, message)


def new_no(prefix: str) -> str:
    return f"{prefix}-{utcnow():%y%m%d}-{uuid.uuid4().hex[:6].upper()}"


# ── Scoping ──────────────────────────────────────────────────────────────────

def client_scope(user: User, client_code: str = "") -> str:
    """Clients only ever act for their own client code; staff may act for any."""
    if user.role == "client":
        if client_code and client_code != user.client_code:
            bad(403, "This client account can only manage its own goods")
        return user.client_code
    return client_code


def get_client(db: Session, tenant_id: str, code: str, *, required: bool = True) -> Optional[Client]:
    row = db.scalar(select(Client).where(Client.tenant_id == tenant_id, Client.code == code))
    if row is None and required:
        bad(404, f"Client {code} is not set up in this warehouse")
    return row


# ── Master data lookups ──────────────────────────────────────────────────────

def resolve_sku(db: Session, tenant_id: str, code: str, client_code: str = "") -> SKU:
    """Find a SKU by SKU code, barcode, FNSKU or an extra barcode; ambiguous codes are refused."""
    code = (code or "").strip()
    if not code:
        bad(422, "Scan a SKU / barcode")
    matches = {x.id: x for x in db.scalars(select(SKU).where(SKU.tenant_id == tenant_id,
        (SKU.sku == code) | (SKU.barcode == code) | (SKU.fnsku == code))).all()}
    extra = db.scalar(select(SkuBarcode).where(SkuBarcode.tenant_id == tenant_id, SkuBarcode.code == code))
    if extra:
        sku = db.get(SKU, extra.sku_id)
        if sku:
            matches[sku.id] = sku
    if client_code:
        matches = {k: v for k, v in matches.items() if v.client_code in ("", client_code)}
    if not matches:
        bad(404, f"Code {code} does not match any SKU" + (f" of client {client_code}" if client_code else ""))
    if len(matches) > 1:
        bad(409, f"Code {code} matches several SKUs; scan the SKU label instead")
    sku = next(iter(matches.values()))
    if sku.active is False:
        bad(409, f"SKU {sku.sku} is deactivated")
    return sku


def get_location(db: Session, tenant_id: str, code: str, zones: Optional[set[str]] = None,
                 *, allow_frozen: bool = False) -> WarehouseLocation:
    code = (code or "").strip().upper()
    loc = db.scalar(select(WarehouseLocation).where(WarehouseLocation.tenant_id == tenant_id,
        func.upper(WarehouseLocation.code) == code))
    if not loc or not loc.active:
        bad(404, f"Location {code} does not exist or is inactive")
    if zones and loc.zone_type not in zones:
        bad(422, f"Location {loc.code} is a {loc.zone_type} location; expected {', '.join(sorted(zones))}")
    if loc.frozen and not allow_frozen:
        bad(409, f"Location {loc.code} is frozen (count or investigation in progress)")
    return loc


def location_units(db: Session, loc_id: str) -> int:
    return int(db.scalar(select(func.coalesce(func.sum(InventoryLot.quantity), 0)).where(
        InventoryLot.location_id == loc_id)) or 0)


def check_location_accepts(db: Session, loc: WarehouseLocation, sku: SKU, qty: int) -> None:
    """Capacity and single-SKU bins (库位混放规则)."""
    if loc.capacity_units and location_units(db, loc.id) + qty > loc.capacity_units:
        bad(409, f"Location {loc.code} capacity ({loc.capacity_units}) would be exceeded")
    if loc.allow_mixed_sku is False:
        other = db.scalar(select(InventoryLot.id).where(InventoryLot.location_id == loc.id,
            InventoryLot.sku_id != sku.id, InventoryLot.quantity > 0).limit(1))
        if other:
            bad(409, f"Location {loc.code} holds another SKU and does not allow mixed storage")


# ── Ledger ───────────────────────────────────────────────────────────────────

def ledger(db: Session, user: User, action: str, sku: Optional[SKU], quantity: int, *, doc_ref: str = "",
           location: str = "", notes: str = "", client_code: str = "", ref: str = "", to_hr: bool = True) -> Operation:
    """One ledger row; to_hr=False keeps it out of the ERP outbox (a stock movement that is not a unit of work, e.g.
    the out / in legs of a VAS order, whose work event is booked once per completion — 6.2 #11)."""
    event = Operation(tenant_id=user.tenant_id, external_ref=ref or f"ext:{action}:{uuid.uuid4()}",
        actor_id=user.id, employee_no=user.employee_no, action=action[:40], sku=sku.sku if sku else "",
        quantity=quantity, doc_ref=doc_ref[:160], client_code=client_code or (sku.client_code if sku else ""),
        location=location[:120], notes=notes[:2000])
    db.add(event)
    db.flush()
    if to_hr:
        db.add(Outbox(tenant_id=user.tenant_id, operation_id=event.id))
    return event


def _bump_on_hand(db: Session, sku: SKU, delta: int) -> None:
    result = db.execute(update(SKU).where(SKU.id == sku.id, SKU.on_hand + delta >= 0)
        .values(on_hand=SKU.on_hand + delta, updated_at=utcnow()).execution_options(synchronize_session=False))
    if result.rowcount != 1:
        db.rollback()
        bad(409, f"{sku.sku}: book stock would become negative")


def stock_in(db: Session, user: User, sku: SKU, loc: WarehouseLocation, qty: int, *, lot_code: str,
             action: str, doc_ref: str = "", expiry: Optional[date] = None, status: str = "available",
             hold_reason: str = "", notes: str = "", to_hr: bool = True) -> InventoryLot:
    if qty <= 0:
        bad(422, "Quantity must be positive")
    if loc.zone_type not in STOCK_ZONES:
        bad(422, f"{loc.code} is not a stock location")
    lot_code = (lot_code or doc_ref or "LOT")[:120]
    lot = db.scalar(select(InventoryLot).where(InventoryLot.tenant_id == user.tenant_id,
        InventoryLot.sku_id == sku.id, InventoryLot.location_id == loc.id, InventoryLot.lot_code == lot_code))
    if lot:
        if lot.stock_status != status:
            bad(409, f"Lot {lot_code} at {loc.code} is {lot.stock_status}; use a different lot or location")
        if expiry and lot.expiry_date and lot.expiry_date != expiry:
            bad(409, f"Lot {lot_code} at {loc.code} has expiry {lot.expiry_date}; one lot cannot carry two expiry dates")
        adjust_lot_quantity(db, lot.id, qty)
    else:
        lot = InventoryLot(tenant_id=user.tenant_id, sku_id=sku.id, location_id=loc.id, lot_code=lot_code,
            quantity=qty, stock_status=status, expiry_date=expiry, hold_reason=hold_reason[:240])
        db.add(lot)
        db.flush()
    _bump_on_hand(db, sku, qty)
    ledger(db, user, action, sku, qty, doc_ref=doc_ref, location=loc.code, notes=notes, to_hr=to_hr)
    return lot


def stock_out_lot(db: Session, user: User, sku: SKU, lot: InventoryLot, qty: int, *, action: str,
                  doc_ref: str = "", notes: str = "", from_reserved: bool = False, to_hr: bool = True) -> None:
    if from_reserved:
        result = db.execute(update(InventoryLot).where(InventoryLot.id == lot.id,
            InventoryLot.quantity >= qty, InventoryLot.reserved_qty >= qty).values(
            quantity=InventoryLot.quantity - qty, reserved_qty=InventoryLot.reserved_qty - qty))
        if result.rowcount != 1:
            db.rollback()
            bad(409, "Reserved stock changed; operation stopped")
    else:
        adjust_lot_quantity(db, lot.id, -qty)
    _bump_on_hand(db, sku, -qty)
    loc = db.get(WarehouseLocation, lot.location_id)
    ledger(db, user, action, sku, -qty, doc_ref=doc_ref, location=loc.code if loc else "", notes=notes, to_hr=to_hr)


def available_lots(db: Session, tenant_id: str, sku_id: str, *, location_id: Optional[str] = None,
                   zones: Optional[set[str]] = None, lock: bool = False) -> list[InventoryLot]:
    """Available, unreserved lots in FEFO order (expiry first, then oldest receipt)."""
    stmt = select(InventoryLot).join(WarehouseLocation, InventoryLot.location_id == WarehouseLocation.id).where(
        InventoryLot.tenant_id == tenant_id, InventoryLot.sku_id == sku_id,
        InventoryLot.stock_status == "available", InventoryLot.quantity > InventoryLot.reserved_qty,
        WarehouseLocation.frozen.is_not(True))
    if location_id:
        stmt = stmt.where(InventoryLot.location_id == location_id)
    if zones:
        stmt = stmt.where(WarehouseLocation.zone_type.in_(zones))
    stmt = stmt.order_by(InventoryLot.expiry_date.is_(None), InventoryLot.expiry_date,
                         InventoryLot.received_at, InventoryLot.lot_code)
    if lock:
        stmt = stmt.with_for_update(of=InventoryLot)
    return list(db.scalars(stmt).all())


def move_stock(db: Session, user: User, sku: SKU, source: WarehouseLocation, target: WarehouseLocation,
               qty: int, *, lot_code: str = "", action: str = "transfer", doc_ref: str = "") -> list[dict]:
    """Move available stock between bins (FEFO if no lot is given); the book total is unchanged."""
    if source.id == target.id:
        bad(422, "Source and target location are the same")
    if target.zone_type not in STOCK_ZONES:
        bad(422, f"{target.code} is not a stock location")
    check_location_accepts(db, target, sku, qty)
    lots = available_lots(db, user.tenant_id, sku.id, location_id=source.id, lock=True)
    if lot_code:
        lots = [x for x in lots if x.lot_code == lot_code]
    if sum(x.quantity - x.reserved_qty for x in lots) < qty:
        bad(409, f"Only {sum(x.quantity - x.reserved_qty for x in lots)} unreserved {sku.sku} at {source.code}")
    left, moves = qty, []
    for lot in lots:
        take = min(left, lot.quantity - lot.reserved_qty)
        if take <= 0:
            continue
        adjust_lot_quantity(db, lot.id, -take)
        dest = db.scalar(select(InventoryLot).where(InventoryLot.tenant_id == user.tenant_id,
            InventoryLot.sku_id == sku.id, InventoryLot.location_id == target.id, InventoryLot.lot_code == lot.lot_code))
        if dest:
            adjust_lot_quantity(db, dest.id, take)
        else:
            db.add(InventoryLot(tenant_id=user.tenant_id, sku_id=sku.id, location_id=target.id,
                lot_code=lot.lot_code, received_at=lot.received_at, quantity=take, stock_status=lot.stock_status,
                expiry_date=lot.expiry_date))
        moves.append({"lot_code": lot.lot_code, "quantity": take, "expiry_date": lot.expiry_date.isoformat() if lot.expiry_date else None})
        left -= take
        if not left:
            break
    db.execute(update(SKU).where(SKU.id == sku.id).values(location=target.code, updated_at=utcnow())
               .execution_options(synchronize_session=False))
    ledger(db, user, action, sku, qty, doc_ref=doc_ref, location=target.code,
           notes=f"from {source.code}: " + json.dumps(moves, ensure_ascii=False))
    return moves


# ── Exceptions ───────────────────────────────────────────────────────────────

def raise_exception(db: Session, tenant_id: str, category: str, message: str, *, dedupe_key: str,
                    ref_type: str = "", ref_id: str = "", ref_no: str = "", severity: str = "warning",
                    client_code: str = "", needs_client: bool = False) -> WmsException:
    """Open (or return the already open) exception for this key."""
    row = db.scalar(select(WmsException).where(WmsException.tenant_id == tenant_id,
        WmsException.dedupe_key == dedupe_key))
    if row:
        if row.status == "resolved" and severity == "critical":
            row.status, row.message = "open", message[:4000]
        return row
    row = WmsException(tenant_id=tenant_id, category=category, message=message[:4000], dedupe_key=dedupe_key[:200],
        ref_type=ref_type, ref_id=ref_id, ref_no=ref_no[:160], severity=severity, client_code=client_code,
        needs_client=needs_client)
    db.add(row)
    db.flush()
    if needs_client and client_code and main.own_stock_enabled(db, tenant_id):  # 0.10: never to sellers outside own stock
        from ext.openapi import emit
        emit(db, tenant_id, client_code, "exception.created", {"id": row.id, "category": category, "ref_no": ref_no,
             "message": message[:1000], "severity": severity})
    return row


def resolve_exceptions(db: Session, tenant_id: str, ref_type: str, ref_id: str, resolution: str, actor_id: str = "") -> None:
    for row in db.scalars(select(WmsException).where(WmsException.tenant_id == tenant_id,
            WmsException.ref_type == ref_type, WmsException.ref_id == ref_id, WmsException.status == "open")).all():
        row.status, row.resolution, row.resolved_by, row.resolved_at = "resolved", resolution[:2000], actor_id, utcnow()


# ── Billing ──────────────────────────────────────────────────────────────────

FEE_CODES = {
    "inbound_unit": "入库上架费 / 件", "inbound_box": "入库费 / 箱", "inbound_container_20": "20尺柜卸柜费",
    "inbound_container_40": "40尺柜卸柜费", "outbound_order": "出库操作费 / 单", "outbound_extra_unit": "出库续件费 / 件",
    "b2b_carton": "B2B/FBA 出库费 / 箱", "storage_m3_day": "仓储费 / 立方米·天", "return_unit": "退货处理费 / 件",
    "return_unknown": "无主件处理费 / 件", "vas_relabel": "换标费 / 件", "vas_kitting": "组套费 / 套",
    "vas_dekitting": "拆套费 / 套", "vas_photo": "拍照费 / 次", "vas_inspection": "质检费 / 件", "vas_repack": "重新包装费 / 件",
    "destroy_unit": "销毁费 / 件", "label_print": "面单打印费 / 张", "manual": "手工费用",
    "inbound_container_45": "45尺柜卸柜费", "transload_container_20": "快拆 20尺柜拆柜费",
    "transload_container_40": "快拆 40尺柜拆柜费", "transload_container_45": "快拆 45尺柜拆柜费",
    "transload_pallet_in": "快拆入库费 / 托", "transload_box": "快拆入库费 / 箱", "transload_pallet_out": "快拆装车费 / 托",
    "transload_pallet_day": "快拆仓租 / 托·天（超免堆期）", "vas_label": "贴标费 / 张",
    "carrier_postage": "物流运费（面单）",
    # 退货逐件计费（模式 A，专项方案 4.1 / W7）：按件、按步骤收；和 return_unit 二选一定价（见 ext/return_units.py）
    "return_inspect": "退货初检费 / 件", "return_grade": "退货分级费 / 件", "return_photo": "退货标准照片组 / 件",
    "return_video": "开箱视频 / 次", "return_test": "功能测试（CDW，由 HR 开票，WMS 不收）", "battery_handling": "锂电隔离和危险品包装 / 件",
    "return_relabel": "退货换标费 / 件", "return_repack": "退货重新包装费 / 件（材料另计）", "return_clean": "清洁 / 外观翻新费 / 件",
}


def price_for(db: Session, tenant_id: str, client_code: str, fee_code: str) -> Optional[PriceItem]:
    for code in (client_code, ""):
        row = db.scalar(select(PriceItem).where(PriceItem.tenant_id == tenant_id, PriceItem.client_code == code,
            PriceItem.fee_code == fee_code, PriceItem.active.is_(True)))
        if row:
            return row
    return None


def charge(db: Session, tenant_id: str, client_code: str, fee_code: str, quantity: float, *, dedupe_key: str,
           ref_type: str = "", ref_id: str = "", ref_no: str = "", on: Optional[date] = None, note: str = "",
           unit_price_minor: Optional[int] = None, actor_id: str = "") -> Optional[FeeEntry]:
    """Post a fee and deduct it from the client's prepaid balance (idempotent per dedupe_key).
    0.10 / K14: the WMS never bills — outside own stock (mode stock + WMS_ALLOW_STOCK) this returns None and posts
    nothing, whatever price list exists (also a default one). The dedupe keys stay the keys of the billing units HR
    gets later (3.2), so nothing is lost by not posting here."""
    if not main.own_stock_enabled(db, tenant_id):
        return None
    if not client_code or quantity <= 0:
        return None
    if db.scalar(select(FeeEntry.id).where(FeeEntry.tenant_id == tenant_id, FeeEntry.dedupe_key == dedupe_key)):
        return None
    if unit_price_minor is None:
        item = price_for(db, tenant_id, client_code, fee_code)
        if item is None or not item.price_minor:
            return None
        unit_price_minor = item.price_minor
    client = get_client(db, tenant_id, client_code, required=False)
    amount = int(round(quantity * unit_price_minor))
    entry = FeeEntry(tenant_id=tenant_id, client_code=client_code, fee_code=fee_code, ref_type=ref_type,
        ref_id=ref_id, ref_no=ref_no[:160], quantity=quantity, unit_price_minor=unit_price_minor,
        amount_minor=amount, currency=client.currency if client else "EUR", occurred_on=on or utcnow().date(),
        dedupe_key=dedupe_key[:200], note=note[:300])
    db.add(entry)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        return None
    if client:
        client.balance_minor -= amount
        db.add(BalanceTxn(tenant_id=tenant_id, client_code=client_code, kind="fee", amount_minor=-amount,
            balance_after_minor=client.balance_minor, ref=f"{fee_code}:{ref_no}"[:200], created_by=actor_id))
    return entry


def balance_ok(db: Session, tenant_id: str, client_code: str) -> tuple[bool, str]:
    if not main.own_stock_enabled(db, tenant_id):  # 0.10: no seller balance, no freeze outside own stock — always passes
        return True, ""
    client = get_client(db, tenant_id, client_code, required=False)
    if client is None:
        return True, ""
    if client.status != "active":
        return False, f"Client {client_code} is frozen"
    if client.balance_minor + client.credit_limit_minor < 0:
        return False, (f"Client {client_code} balance {client.balance_minor / 100:.2f} {client.currency} is below "
                       f"the credit limit; recharge before shipping")
    return True, ""


def as_dict(row, *fields: str) -> dict[str, Any]:
    out = {}
    for f in fields or [c.name for c in row.__table__.columns]:
        v = getattr(row, f)
        out[f] = v.isoformat() if isinstance(v, (datetime, date)) else v
    return out
