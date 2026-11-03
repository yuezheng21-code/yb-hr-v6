"""Exception centre, background monitors (兜底) and dashboards.

The monitors run every few minutes and open exceptions for everything that silently goes wrong in
a warehouse: orders past carrier cutoff, unloaded containers not received, putaway left lying,
expiring and expired stock (expired stock is put on hold automatically), stale pick reservations,
clients below their credit line, book/lot mismatches (data integrity), over-full bins, unclaimed
returns, no-show trucks and ERP sync that stopped.
"""
from __future__ import annotations

import asyncio
from datetime import date, timedelta
from typing import Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

import main
from main import (SKU, DockAppointment, InventoryLot, OMSOrder, Outbox, PickWave, Tenant, User,
                  WarehouseLocation, current_user, db_session, require_roles, utcnow)
from ext.common import as_dict, bad, location_units, raise_exception
from ext.models import (Client, FeeEntry, InboundOrder, PutawayTask, ReturnOrder, VasOrder, WmsException)

router = APIRouter(prefix="/api/v2", tags=["wms exceptions & dashboards"])

CATEGORY_LABELS = {
    "inbound_box_count": "到货箱数不符", "inbound_seal": "封条异常", "inbound_over_receipt": "超收",
    "inbound_unexpected_sku": "预报外商品", "inbound_short_shelf_life": "效期不足", "inbound_damaged": "到货破损",
    "inbound_short": "到货短少", "inbound_sla": "收货超时", "putaway_sla": "上架超时", "order_address": "地址问题",
    "client_balance": "余额不足", "order_overweight": "超重", "order_out_of_stock": "缺货", "short_pick": "拣货短缺",
    "intercept_hit": "截单命中", "pack_weight": "称重偏差", "handover_incomplete": "交接不全",
    "restock_after_intercept": "截单回库", "order_sla": "发货超时", "unknown_return": "无主退件",
    "return_difference": "退货差异", "count_variance": "盘点差异", "expiry_warning": "临期",
    "expired_stock": "过期已冻结", "stale_reservation": "预占超时", "stock_mismatch": "账实不符(系统)",
    "location_over_capacity": "库位超容", "yard_no_show": "车辆未到", "erp_sync_blocked": "ERP 同步阻塞",
    "sku_dimensions_missing": "缺少尺寸(无法计费)", "unknown_return_overdue": "无主件超期",
    "transload_box_difference": "快拆箱数差异", "transload_unreceived": "结柜未收托盘", "transload_mixed": "快拆混货",
    "transload_sla": "快拆结柜超时", "loading_sla": "装车超时", "pallet_return_pending": "退回托盘未确认",
    "transload_free_days": "免堆期将满", "inbound_unplanned": "无预报来货", "carton_qty_mismatch": "箱唛数量不符",
    "label_reprint": "标签补打", "label_failed": "面单下单失败", "label_void_failed": "面单作废失败",
    "parcel_exception": "物流异常", "webhook_failing": "Webhook 推送失败", "platform_sku_unmapped": "平台 SKU 未匹配",
    "platform_order_rejected": "平台订单导入失败", "platform_sync_failed": "店铺同步失败", "platform_push_failed": "运单回传平台失败",
    "booking_off_slot": "未按预约时段到仓", "walk_in_no_booking": "无预约到仓", "yard_waiting": "等待月台超时",
    "yard_not_checked_out": "作业完成未签出", "container_dropped_long": "甩柜超时", "parcel_not_advised": "包裹不在预报内",
    "parcels_missing": "预报包裹未到", "hr_ingest_rejected": "HR 拒收作业记录",
    "client_named_worker": "仓库方指定作业人员（已忽略）", "mode_switch_open_items": "模式切换待决定事项",
}


@router.get("/exceptions")
def list_exceptions(status: str = "open", category: str = "", user: User = Depends(current_user), db: Session = Depends(db_session)):
    stmt = select(WmsException).where(WmsException.tenant_id == user.tenant_id)
    if user.role == "client":
        stmt = stmt.where(WmsException.client_code == user.client_code, WmsException.needs_client.is_(True))
    if status:
        stmt = stmt.where(WmsException.status == status)
    if category:
        stmt = stmt.where(WmsException.category == category)
    rows = db.scalars(stmt.order_by(WmsException.created_at.desc()).limit(2000)).all()
    return [{**as_dict(x), "label": CATEGORY_LABELS.get(x.category, x.category)} for x in rows]


class ResolveIn(BaseModel):
    resolution: str = Field(min_length=2, max_length=2000)


@router.post("/exceptions/{exception_id}/resolve")
def resolve(exception_id: str, body: ResolveIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    row = db.scalar(select(WmsException).where(WmsException.id == exception_id, WmsException.tenant_id == user.tenant_id))
    if row is None:
        bad(404, "Exception not found")
    if row.status == "resolved":
        bad(409, "Already resolved")
    if row.severity == "critical" and user.role != "admin":
        bad(403, "Critical exceptions are resolved by a supervisor")
    row.status, row.resolution, row.resolved_by, row.resolved_at = "resolved", body.resolution, user.id, utcnow()
    db.commit()
    return as_dict(row)


@router.post("/exceptions/{exception_id}/reply")
def client_reply(exception_id: str, body: ResolveIn, user: User = Depends(require_roles("client")), db: Session = Depends(db_session)):
    """Client decision on an exception (e.g. 'destroy', 'return to me', 'accept short delivery')."""
    row = db.scalar(select(WmsException).where(WmsException.id == exception_id, WmsException.tenant_id == user.tenant_id,
                                               WmsException.client_code == user.client_code))
    if row is None or not row.needs_client:
        bad(404, "Exception not found")
    row.resolution = (row.resolution + "\n" if row.resolution else "") + f"[客户 {utcnow():%Y-%m-%d %H:%M}] {body.resolution}"
    row.needs_client = False
    db.commit()
    return as_dict(row)


def run_monitors(db: Session, tenant_id: str) -> int:
    now = utcnow()
    today = now.date()
    opened = 0

    def flag(category, message, key, **kw):
        nonlocal opened
        before = db.scalar(select(WmsException.id).where(WmsException.tenant_id == tenant_id, WmsException.dedupe_key == key))
        raise_exception(db, tenant_id, category, message, dedupe_key=key, **kw)
        opened += 0 if before else 1

    for order in db.scalars(select(OMSOrder).where(OMSOrder.tenant_id == tenant_id, OMSOrder.cutoff_at.is_not(None),
            OMSOrder.status.notin_(["shipped", "cancelled"]))).all():
        if main.as_utc(order.cutoff_at) < now:
            flag("order_sla", f"{order.external_ref} ({order.status}) missed carrier cutoff {order.cutoff_at:%Y-%m-%d %H:%M}",
                 f"order-sla:{order.id}:{order.cutoff_at:%Y%m%d}", ref_type="order", ref_id=order.id,
                 ref_no=order.external_ref, client_code=order.client_code, severity="critical")
    for row in db.scalars(select(InboundOrder).where(InboundOrder.tenant_id == tenant_id,
            InboundOrder.status.in_(["arrived", "receiving"]))).all():
        if row.arrived_at and main.as_utc(row.arrived_at) < now - timedelta(hours=48):
            flag("inbound_sla", f"{row.asn_no} arrived {row.arrived_at:%Y-%m-%d} and is still not fully received",
                 f"inbound-sla:{row.id}", ref_type="inbound", ref_id=row.id, ref_no=row.asn_no, client_code=row.client_code)
    stale_putaway = db.scalar(select(func.count(PutawayTask.id)).where(PutawayTask.tenant_id == tenant_id,
        PutawayTask.status == "open", PutawayTask.created_at < now - timedelta(hours=24))) or 0
    if stale_putaway:
        flag("putaway_sla", f"{stale_putaway} putaway task(s) older than 24 h – goods are blocking the receiving area",
             f"putaway-sla:{today}")
    for lot, sku in db.execute(select(InventoryLot, SKU).join(SKU, SKU.id == InventoryLot.sku_id).where(
            InventoryLot.tenant_id == tenant_id, InventoryLot.quantity > 0, InventoryLot.expiry_date.is_not(None),
            InventoryLot.expiry_date <= today + timedelta(days=30))).all():
        loc = db.get(WarehouseLocation, lot.location_id)
        if lot.expiry_date < today and lot.stock_status == "available" and not lot.reserved_qty:
            lot.stock_status, lot.hold_reason = "hold", "expired"
            flag("expired_stock", f"{sku.sku} lot {lot.lot_code} at {loc.code} expired {lot.expiry_date}; put on hold",
                 f"expired:{lot.id}", ref_type="lot", ref_id=lot.id, ref_no=lot.lot_code, client_code=sku.client_code,
                 needs_client=True, severity="critical")
        elif lot.expiry_date >= today:
            flag("expiry_warning", f"{sku.sku} lot {lot.lot_code}: {lot.quantity} units expire {lot.expiry_date}",
                 f"expiry-warn:{lot.id}", ref_type="lot", ref_id=lot.id, ref_no=lot.lot_code, client_code=sku.client_code,
                 needs_client=True, severity="info")
    for wave in db.scalars(select(PickWave).where(PickWave.tenant_id == tenant_id, PickWave.status.in_(["released", "picking"]),
            PickWave.created_at < now - timedelta(hours=48))).all():
        flag("stale_reservation", f"Wave {wave.wave_no} is open for more than 48 h; its stock stays reserved",
             f"stale-wave:{wave.id}", ref_type="wave", ref_id=wave.id, ref_no=wave.wave_no)
    # 0.10: the seller balance monitor runs only where own stock is on (mode stock + WMS_ALLOW_STOCK)
    for client in (db.scalars(select(Client).where(Client.tenant_id == tenant_id)).all()
                   if main.own_stock_enabled(db, tenant_id) else []):
        if client.balance_minor + client.credit_limit_minor < 0:
            flag("client_balance", f"{client.code} balance {client.balance_minor / 100:.2f} {client.currency} is below the credit line",
                 f"balance:{client.code}:{today}", client_code=client.code, needs_client=True)
    # Data integrity: for lot-tracked SKUs the book total must equal the sum of lots.
    lot_totals = dict(db.execute(select(InventoryLot.sku_id, func.sum(InventoryLot.quantity)).where(
        InventoryLot.tenant_id == tenant_id).group_by(InventoryLot.sku_id)).all())
    for sku in db.scalars(select(SKU).where(SKU.tenant_id == tenant_id, SKU.id.in_(list(lot_totals) or [""]))).all():
        if int(lot_totals.get(sku.id) or 0) != sku.on_hand:
            flag("stock_mismatch", f"{sku.sku}: book {sku.on_hand} ≠ bins {lot_totals.get(sku.id)}",
                 f"mismatch:{sku.id}:{sku.on_hand}:{lot_totals.get(sku.id)}", ref_type="sku", ref_id=sku.id, ref_no=sku.sku,
                 severity="critical")
    for loc in db.scalars(select(WarehouseLocation).where(WarehouseLocation.tenant_id == tenant_id,
            WarehouseLocation.capacity_units > 0)).all():
        used = location_units(db, loc.id)
        if used > loc.capacity_units:
            flag("location_over_capacity", f"{loc.code}: {used}/{loc.capacity_units} units", f"over-cap:{loc.id}:{used}",
                 ref_type="location", ref_id=loc.id, ref_no=loc.code)
    for ret in db.scalars(select(ReturnOrder).where(ReturnOrder.tenant_id == tenant_id, ReturnOrder.status == "unclaimed",
            ReturnOrder.received_at < now - timedelta(days=30))).all():
        flag("unknown_return_overdue", f"Unknown parcel {ret.tracking_no} unclaimed for 30 days – decide on disposal",
             f"unknown-overdue:{ret.id}", ref_type="return", ref_id=ret.id, ref_no=ret.tracking_no)
    for apt in db.scalars(select(DockAppointment).where(DockAppointment.tenant_id == tenant_id,
            DockAppointment.status == "scheduled", DockAppointment.scheduled_end < now)).all():
        flag("yard_no_show", f"Appointment {apt.appointment_no} ({apt.vehicle_no}) did not arrive",
             f"no-show:{apt.id}", ref_type="appointment", ref_id=apt.id, ref_no=apt.appointment_no)
    blocked = db.scalar(select(func.count(Outbox.id)).where(Outbox.tenant_id == tenant_id, Outbox.state == "blocked")) or 0
    if blocked:
        flag("erp_sync_blocked", f"{blocked} ERP sync event(s) are blocked – check the ERP connection", f"erp-blocked:{today}")
    from ext.transload import transload_monitors
    from ext.yard import yard_monitors
    transload_monitors(db, tenant_id, now, flag)
    yard_monitors(db, tenant_id, now, flag)
    db.commit()
    return opened


@router.post("/monitors/run")
def run_now(user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    return {"opened": run_monitors(db, user.tenant_id)}


async def monitor_loop(interval_seconds: int = 600) -> None:
    from ext.billing import accrue_storage
    last_accrual: dict[str, date] = {}
    while True:
        try:
            with main.SessionLocal() as db:
                # a 停用 warehouse (platform API) is skipped: no monitors, no storage accrual; its data stays as it is
                for tenant in db.scalars(select(Tenant).where(Tenant.active.is_not(False))).all():
                    run_monitors(db, tenant.id)
                    yesterday = utcnow().date() - timedelta(days=1)
                    # 0.10: storage accrual only where own stock is on (accrue_storage also checks it itself)
                    if last_accrual.get(tenant.id) != yesterday and main.own_stock_enabled(db, tenant):
                        accrue_storage(db, tenant.id, yesterday)
                        last_accrual[tenant.id] = yesterday
        except Exception as exc:  # never stop the loop
            print(f"WMS monitor failed: {type(exc).__name__}: {exc}")
        await asyncio.sleep(interval_seconds)


def run_integrations_once(include_tracking: bool = False) -> None:
    """Webhook deliveries, shop order pull + shipment confirmations, jobs and daily KPIs for HR (live board, SLA report)
    and (less often) carrier tracking.
    Runs in a worker thread: these jobs call external HTTP APIs and must not block request handling."""
    from ext.hrjobs import push_jobs
    from ext.hrkpis import push_kpis
    from ext.hrsync import sync_round as hr_snapshot_round  # P0-8: pull HR's downlink snapshot, stale → gate stops
    from ext.openapi import deliver_webhooks
    from ext.platforms import sync_due
    from ext.shipping import poll_tracking
    with main.SessionLocal() as db:
        # a 停用 warehouse is skipped: no webhooks, shop sync, pushes to HR or HR snapshot pulls until it is active again
        for tenant in db.scalars(select(Tenant).where(Tenant.active.is_not(False))).all():
            # 0.10: seller webhooks, shop sync and carrier tracking only where own stock is on (each also checks itself)
            seller = main.own_stock_enabled(db, tenant)
            for job in (*([lambda: deliver_webhooks(db, tenant.id), lambda: sync_due(db, tenant.id)] if seller else []),
                        lambda: push_jobs(db, tenant), lambda: push_kpis(db, tenant), lambda: hr_snapshot_round(db, tenant),
                        *([lambda: poll_tracking(db, tenant.id)] if include_tracking and seller else [])):
                try:
                    job()
                except Exception as exc:  # one failing integration must not stop the others
                    db.rollback()
                    print(f"WMS integration job failed: {type(exc).__name__}: {exc}")


async def integration_loop(interval_seconds: int = 60) -> None:
    rounds = 0
    while True:
        try:
            await asyncio.to_thread(run_integrations_once, rounds % 30 == 0)
        except Exception as exc:  # never stop the loop
            print(f"WMS integration loop failed: {type(exc).__name__}: {exc}")
        rounds += 1
        await asyncio.sleep(interval_seconds)


# ── Dashboards ───────────────────────────────────────────────────────────────

def _count(db: Session, stmt) -> int:
    return int(db.scalar(stmt) or 0)


@router.get("/dashboard")
def dashboard(user: User = Depends(current_user), db: Session = Depends(db_session)):
    t = user.tenant_id
    client: Optional[str] = user.client_code if user.role == "client" else None

    def scoped(model, stmt):
        return stmt.where(model.client_code == client) if client else stmt

    today = utcnow().date()
    orders = dict(db.execute(scoped(OMSOrder, select(OMSOrder.status, func.count(OMSOrder.id)).where(
        OMSOrder.tenant_id == t)).group_by(OMSOrder.status)).all())
    inbound = dict(db.execute(scoped(InboundOrder, select(InboundOrder.status, func.count(InboundOrder.id)).where(
        InboundOrder.tenant_id == t)).group_by(InboundOrder.status)).all())
    returns = dict(db.execute(scoped(ReturnOrder, select(ReturnOrder.status, func.count(ReturnOrder.id)).where(
        ReturnOrder.tenant_id == t)).group_by(ReturnOrder.status)).all())
    vas = dict(db.execute(scoped(VasOrder, select(VasOrder.status, func.count(VasOrder.id)).where(
        VasOrder.tenant_id == t)).group_by(VasOrder.status)).all())
    exc_stmt = select(WmsException.category, func.count(WmsException.id)).where(WmsException.tenant_id == t,
                                                                               WmsException.status == "open")
    if client:
        exc_stmt = exc_stmt.where(WmsException.client_code == client, WmsException.needs_client.is_(True))
    exceptions = {CATEGORY_LABELS.get(k, k): v for k, v in db.execute(exc_stmt.group_by(WmsException.category)).all()}
    shipped_today = _count(db, scoped(OMSOrder, select(func.count(OMSOrder.id)).where(OMSOrder.tenant_id == t,
                           OMSOrder.status == "shipped", OMSOrder.shipped_at >= today)))
    data = {"orders": orders, "inbound": inbound, "returns": returns, "vas": vas, "exceptions_open": exceptions,
            "shipped_today": shipped_today}
    if user.role != "client":
        data["putaway_open"] = _count(db, select(func.count(PutawayTask.id)).where(PutawayTask.tenant_id == t,
                                                                                    PutawayTask.status == "open"))
        data["to_pack"] = orders.get("picked", 0) + orders.get("packing", 0)
        data["to_handover"] = orders.get("packed", 0)
        # 拼接图 on the data board: units in stock per client and per zone type
        data["stock_by_client"] = {k or "—": int(v or 0) for k, v in db.execute(
            select(SKU.client_code, func.sum(InventoryLot.quantity)).join(SKU, SKU.id == InventoryLot.sku_id)
            .where(InventoryLot.tenant_id == t, InventoryLot.quantity > 0).group_by(SKU.client_code)).all()}
        data["stock_by_zone"] = {k or "—": int(v or 0) for k, v in db.execute(
            select(WarehouseLocation.zone_type, func.sum(InventoryLot.quantity)).join(WarehouseLocation, WarehouseLocation.id == InventoryLot.location_id)
            .where(InventoryLot.tenant_id == t, InventoryLot.quantity > 0).group_by(WarehouseLocation.zone_type)).all()}
    else:
        c = db.scalar(select(Client).where(Client.tenant_id == t, Client.code == client))
        data["balance_minor"] = c.balance_minor if c else 0
        data["credit_limit_minor"] = c.credit_limit_minor if c else 0
        data["currency"] = c.currency if c else "EUR"
        month_start = today.replace(day=1)
        data["fees_this_month_minor"] = _count(db, select(func.coalesce(func.sum(FeeEntry.amount_minor), 0)).where(
            FeeEntry.tenant_id == t, FeeEntry.client_code == client, FeeEntry.status == "posted",
            FeeEntry.occurred_on >= month_start))
    return data
