"""Domain models for the overseas-warehouse extension (clients & billing, inbound/ASN,
packing & handover, returns, value-added services, counts, exceptions, carrier channels)."""
from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Optional

from sqlalchemy import event
from sqlalchemy import BigInteger, Boolean, Date, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from main import Base, utcnow


def _id() -> str:
    return str(uuid.uuid4())


# ── Clients (货主), prepaid balance and price plans ─────────────────────────────

class Client(Base):
    __tablename__ = "wms_clients"
    __table_args__ = (UniqueConstraint("tenant_id", "code", name="uq_wms_client_code"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    code: Mapped[str] = mapped_column(String(100), index=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    status: Mapped[str] = mapped_column(String(20), default="active")  # active / frozen
    currency: Mapped[str] = mapped_column(String(3), default="EUR")
    balance_minor: Mapped[int] = mapped_column(BigInteger, default=0)
    credit_limit_minor: Mapped[int] = mapped_column(BigInteger, default=0)
    contact_email: Mapped[str] = mapped_column(String(160), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PriceItem(Base):
    """Fee schedule; client_code '' is the warehouse default, a client row overrides it."""
    __tablename__ = "wms_price_items"
    __table_args__ = (UniqueConstraint("tenant_id", "client_code", "fee_code", name="uq_wms_price_item"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    client_code: Mapped[str] = mapped_column(String(100), default="", index=True)
    fee_code: Mapped[str] = mapped_column(String(40))
    unit: Mapped[str] = mapped_column(String(20), default="unit")
    price_minor: Mapped[int] = mapped_column(BigInteger, default=0)
    # storage age tiers: [{"from_day": 0, "price_minor": 30}, {"from_day": 91, "price_minor": 60}]
    tiers_json: Mapped[str] = mapped_column(Text, default="[]")
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class FeeEntry(Base):
    """Billable event; dedupe_key makes every automatic charge idempotent."""
    __tablename__ = "wms_fee_entries"
    __table_args__ = (UniqueConstraint("tenant_id", "dedupe_key", name="uq_wms_fee_dedupe"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    client_code: Mapped[str] = mapped_column(String(100), index=True)
    fee_code: Mapped[str] = mapped_column(String(40), index=True)
    ref_type: Mapped[str] = mapped_column(String(30), default="")
    ref_id: Mapped[str] = mapped_column(String(36), default="")
    ref_no: Mapped[str] = mapped_column(String(160), default="")
    quantity: Mapped[float] = mapped_column(Float, default=0)
    unit_price_minor: Mapped[int] = mapped_column(BigInteger, default=0)
    amount_minor: Mapped[int] = mapped_column(BigInteger, default=0)
    currency: Mapped[str] = mapped_column(String(3), default="EUR")
    occurred_on: Mapped[date] = mapped_column(Date, index=True)
    statement_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(12), default="posted", index=True)  # posted / voided
    dedupe_key: Mapped[str] = mapped_column(String(200))
    note: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class BalanceTxn(Base):
    __tablename__ = "wms_balance_txns"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    client_code: Mapped[str] = mapped_column(String(100), index=True)
    kind: Mapped[str] = mapped_column(String(20))  # recharge / fee / fee_void / adjust
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    balance_after_minor: Mapped[int] = mapped_column(BigInteger)
    ref: Mapped[str] = mapped_column(String(200), default="")
    created_by: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class Statement(Base):
    __tablename__ = "wms_statements"
    __table_args__ = (UniqueConstraint("tenant_id", "statement_no", name="uq_wms_statement_no"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    statement_no: Mapped[str] = mapped_column(String(80))
    client_code: Mapped[str] = mapped_column(String(100), index=True)
    period: Mapped[str] = mapped_column(String(7), index=True)
    currency: Mapped[str] = mapped_column(String(3), default="EUR")
    total_minor: Mapped[int] = mapped_column(BigInteger, default=0)
    summary_json: Mapped[str] = mapped_column(Text, default="{}")
    status: Mapped[str] = mapped_column(String(12), default="draft")  # draft / issued
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    issued_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


# ── Master data extras ───────────────────────────────────────────────────────

class SkuBarcode(Base):
    """Additional scan codes per SKU (EAN/UPC variants, old labels, platform codes)."""
    __tablename__ = "wms_sku_barcodes"
    __table_args__ = (UniqueConstraint("tenant_id", "code", name="uq_wms_sku_barcode"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    sku_id: Mapped[str] = mapped_column(ForeignKey("wms_skus.id"), index=True)
    code: Mapped[str] = mapped_column(String(160))


class KitComponent(Base):
    __tablename__ = "wms_kit_components"
    __table_args__ = (UniqueConstraint("kit_sku_id", "component_sku_id", name="uq_wms_kit_component"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    kit_sku_id: Mapped[str] = mapped_column(ForeignKey("wms_skus.id"), index=True)
    component_sku_id: Mapped[str] = mapped_column(ForeignKey("wms_skus.id"), index=True)
    quantity: Mapped[int] = mapped_column(Integer)


class CarrierChannel(Base):
    """Logistics channel (物流渠道): carrier service with cutoff time and limits."""
    __tablename__ = "wms_carrier_channels"
    __table_args__ = (UniqueConstraint("tenant_id", "code", name="uq_wms_carrier_channel"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    code: Mapped[str] = mapped_column(String(60))
    name: Mapped[str] = mapped_column(String(160), default="")
    carrier: Mapped[str] = mapped_column(String(60), default="")
    service: Mapped[str] = mapped_column(String(80), default="")
    cutoff_time: Mapped[str] = mapped_column(String(5), default="16:00")  # warehouse local time
    max_weight_g: Mapped[int] = mapped_column(Integer, default=31500)
    countries: Mapped[str] = mapped_column(String(400), default="")  # comma list, empty = any
    label_mode: Mapped[str] = mapped_column(String(20), default="upload")  # upload / generated / api
    active: Mapped[bool] = mapped_column(Boolean, default=True)


# ── Inbound: ASN (入库预报), receipts, putaway ────────────────────────────────

class InboundOrder(Base):
    __tablename__ = "wms_inbound_orders"
    __table_args__ = (UniqueConstraint("tenant_id", "asn_no", name="uq_wms_asn_no"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    asn_no: Mapped[str] = mapped_column(String(80), index=True)
    client_code: Mapped[str] = mapped_column(String(100), index=True)
    inbound_type: Mapped[str] = mapped_column(String(24), default="container")  # container / pallet / parcel / fba_return / transfer
    container_no: Mapped[str] = mapped_column(String(40), default="", index=True)
    container_size: Mapped[str] = mapped_column(String(10), default="")  # 20GP / 40GP / 40HQ / 45HQ
    carrier: Mapped[str] = mapped_column(String(80), default="")
    tracking_nos: Mapped[str] = mapped_column(Text, default="")
    expected_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    boxes_expected: Mapped[int] = mapped_column(Integer, default=0)
    boxes_received: Mapped[int] = mapped_column(Integer, default=0)
    pallets_expected: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(20), default="draft", index=True)
    # draft → submitted → arrived → receiving → received → closed ; cancelled
    notes: Mapped[str] = mapped_column(Text, default="")
    discrepancy_json: Mapped[str] = mapped_column(Text, default="[]")
    created_by: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    submitted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    arrived_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    received_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class InboundLine(Base):
    __tablename__ = "wms_inbound_lines"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    inbound_id: Mapped[str] = mapped_column(ForeignKey("wms_inbound_orders.id"), index=True)
    sku_id: Mapped[str] = mapped_column(ForeignKey("wms_skus.id"), index=True)
    sku: Mapped[str] = mapped_column(String(120))
    expected_qty: Mapped[int] = mapped_column(Integer, default=0)
    received_qty: Mapped[int] = mapped_column(Integer, default=0)
    damaged_qty: Mapped[int] = mapped_column(Integer, default=0)
    units_per_box: Mapped[int] = mapped_column(Integer, default=0)
    unexpected: Mapped[bool] = mapped_column(Boolean, default=False)  # not on the advice, found at receiving


class ReceiptRecord(Base):
    __tablename__ = "wms_receipt_records"
    __table_args__ = (UniqueConstraint("tenant_id", "event_id", name="uq_wms_receipt_event"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    inbound_id: Mapped[str] = mapped_column(ForeignKey("wms_inbound_orders.id"), index=True)
    line_id: Mapped[str] = mapped_column(ForeignKey("wms_inbound_lines.id"), index=True)
    sku_id: Mapped[str] = mapped_column(ForeignKey("wms_skus.id"))
    quantity: Mapped[int] = mapped_column(Integer)
    damaged_qty: Mapped[int] = mapped_column(Integer, default=0)
    lot_code: Mapped[str] = mapped_column(String(120), default="")
    expiry_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    box_no: Mapped[str] = mapped_column(String(80), default="")
    location_code: Mapped[str] = mapped_column(String(80), default="")
    event_id: Mapped[str] = mapped_column(String(160))
    actor_id: Mapped[str] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PutawayTask(Base):
    __tablename__ = "wms_putaway_tasks"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    source_type: Mapped[str] = mapped_column(String(20))  # inbound / return / restock / vas
    source_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    source_no: Mapped[str] = mapped_column(String(160), default="")
    sku_id: Mapped[str] = mapped_column(ForeignKey("wms_skus.id"), index=True)
    lot_code: Mapped[str] = mapped_column(String(120), default="")
    quantity: Mapped[int] = mapped_column(Integer)
    done_qty: Mapped[int] = mapped_column(Integer, default=0)
    from_location_id: Mapped[str] = mapped_column(ForeignKey("wms_locations.id"))
    suggested_location_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    status: Mapped[str] = mapped_column(String(12), default="open", index=True)  # open / done / cancelled
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    done_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


# ── Outbound: packing, packages, handover manifests ───────────────────────────

class PackScan(Base):
    __tablename__ = "wms_pack_scans"
    __table_args__ = (UniqueConstraint("tenant_id", "event_id", name="uq_wms_pack_scan_event"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("wms_oms_orders.id"), index=True)
    line_id: Mapped[str] = mapped_column(ForeignKey("wms_oms_order_lines.id"))
    quantity: Mapped[int] = mapped_column(Integer)
    event_id: Mapped[str] = mapped_column(String(160))
    actor_id: Mapped[str] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Package(Base):
    __tablename__ = "wms_packages"
    __table_args__ = (UniqueConstraint("tenant_id", "tracking_no", name="uq_wms_package_tracking"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("wms_oms_orders.id"), index=True)
    package_no: Mapped[str] = mapped_column(String(80))
    tracking_no: Mapped[str] = mapped_column(String(160))
    carrier: Mapped[str] = mapped_column(String(60), default="")
    weight_g: Mapped[int] = mapped_column(Integer, default=0)
    length_mm: Mapped[int] = mapped_column(Integer, default=0)
    width_mm: Mapped[int] = mapped_column(Integer, default=0)
    height_mm: Mapped[int] = mapped_column(Integer, default=0)
    box_label: Mapped[str] = mapped_column(String(160), default="")  # FBA/WFS carton label id
    status: Mapped[str] = mapped_column(String(16), default="packed", index=True)  # packed / handed_over / voided
    manifest_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Manifest(Base):
    """Carrier handover / truck loading list (交接单 / 装车单)."""
    __tablename__ = "wms_manifests"
    __table_args__ = (UniqueConstraint("tenant_id", "manifest_no", name="uq_wms_manifest_no"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    manifest_no: Mapped[str] = mapped_column(String(80))
    carrier: Mapped[str] = mapped_column(String(60))
    vehicle_no: Mapped[str] = mapped_column(String(60), default="")
    status: Mapped[str] = mapped_column(String(12), default="open", index=True)  # open / closed
    package_count: Mapped[int] = mapped_column(Integer, default=0)
    created_by: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    closed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


# ── Returns (退货) ────────────────────────────────────────────────────────────

class ReturnOrder(Base):
    __tablename__ = "wms_return_orders"
    __table_args__ = (UniqueConstraint("tenant_id", "rma_no", name="uq_wms_rma_no"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    rma_no: Mapped[str] = mapped_column(String(80))
    client_code: Mapped[str] = mapped_column(String(100), default="", index=True)  # '' = unknown parcel
    original_order_ref: Mapped[str] = mapped_column(String(160), default="")
    tracking_no: Mapped[str] = mapped_column(String(160), default="", index=True)
    source: Mapped[str] = mapped_column(String(16), default="advice")  # advice / unknown
    status: Mapped[str] = mapped_column(String(16), default="expected", index=True)
    # expected → received → inspected → completed ; unknown parcels: unclaimed → claimed
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    received_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class ReturnLine(Base):
    __tablename__ = "wms_return_lines"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    return_id: Mapped[str] = mapped_column(ForeignKey("wms_return_orders.id"), index=True)
    sku_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    sku: Mapped[str] = mapped_column(String(120), default="")
    expected_qty: Mapped[int] = mapped_column(Integer, default=0)
    received_qty: Mapped[int] = mapped_column(Integer, default=0)
    grade: Mapped[str] = mapped_column(String(12), default="")  # A sellable / B repack / C damaged / D scrap
    disposition: Mapped[str] = mapped_column(String(16), default="")  # restock / quarantine / destroy / return_to_client
    photos: Mapped[str] = mapped_column(Text, default="")
    inspected_by: Mapped[str] = mapped_column(String(36), default="")


# ── Value-added services (增值服务) ───────────────────────────────────────────

class VasOrder(Base):
    __tablename__ = "wms_vas_orders"
    __table_args__ = (UniqueConstraint("tenant_id", "vas_no", name="uq_wms_vas_no"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    vas_no: Mapped[str] = mapped_column(String(80))
    client_code: Mapped[str] = mapped_column(String(100), index=True)
    service_type: Mapped[str] = mapped_column(String(20))  # relabel / kitting / dekitting / photo / inspection / repack
    sku_id: Mapped[str] = mapped_column(ForeignKey("wms_skus.id"))
    target_sku_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)  # relabel to / kit produced
    quantity: Mapped[int] = mapped_column(Integer)
    done_qty: Mapped[int] = mapped_column(Integer, default=0)
    instructions: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(16), default="requested", index=True)
    # requested → in_progress → completed ; cancelled
    created_by: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


# ── Cycle counts (盘点) ───────────────────────────────────────────────────────

class CountTask(Base):
    __tablename__ = "wms_count_tasks"
    __table_args__ = (UniqueConstraint("tenant_id", "count_no", name="uq_wms_count_no"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    count_no: Mapped[str] = mapped_column(String(80))
    blind: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(String(12), default="open", index=True)  # open / counted / closed
    reason: Mapped[str] = mapped_column(String(300), default="")
    created_by: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    closed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class CountLine(Base):
    __tablename__ = "wms_count_lines"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    task_id: Mapped[str] = mapped_column(ForeignKey("wms_count_tasks.id"), index=True)
    location_id: Mapped[str] = mapped_column(ForeignKey("wms_locations.id"))
    sku_id: Mapped[str] = mapped_column(ForeignKey("wms_skus.id"))
    book_qty: Mapped[int] = mapped_column(Integer, default=0)
    counted_qty: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    recount_qty: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(14), default="open")  # open / matched / variance / recount / posted
    counted_by: Mapped[str] = mapped_column(String(36), default="")
    flow_pool_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)


# ── Exception centre (异常中心) ───────────────────────────────────────────────

class WmsException(Base):
    __tablename__ = "wms_exceptions"
    __table_args__ = (UniqueConstraint("tenant_id", "dedupe_key", name="uq_wms_exception_key"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    client_code: Mapped[str] = mapped_column(String(100), default="", index=True)
    category: Mapped[str] = mapped_column(String(40), index=True)
    severity: Mapped[str] = mapped_column(String(10), default="warning")  # info / warning / critical
    ref_type: Mapped[str] = mapped_column(String(30), default="")
    ref_id: Mapped[str] = mapped_column(String(36), default="")
    ref_no: Mapped[str] = mapped_column(String(160), default="")
    message: Mapped[str] = mapped_column(Text, default="")
    needs_client: Mapped[bool] = mapped_column(Boolean, default=False)  # client decision required
    status: Mapped[str] = mapped_column(String(12), default="open", index=True)  # open / resolved
    resolution: Mapped[str] = mapped_column(Text, default="")
    dedupe_key: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    resolved_by: Mapped[str] = mapped_column(String(36), default="")
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class ShortPick(Base):
    __tablename__ = "wms_short_picks"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    allocation_id: Mapped[str] = mapped_column(ForeignKey("wms_pick_allocations.id"), index=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("wms_oms_orders.id"), index=True)
    short_qty: Mapped[int] = mapped_column(Integer)
    reallocated_qty: Mapped[int] = mapped_column(Integer, default=0)
    location_code: Mapped[str] = mapped_column(String(80), default="")
    actor_id: Mapped[str] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


def _apply_scalar_defaults(target, args, kwargs):
    """Column defaults normally apply only at INSERT; fill scalar ones at construction so code can
    do `row.qty += n` on a freshly created row before the session flushes."""
    for column in target.__table__.columns:
        default = column.default
        if column.key not in kwargs and default is not None and default.is_scalar:
            kwargs[column.key] = default.arg


for _cls in list(Base.registry._class_registry.values()):
    if isinstance(_cls, type) and getattr(_cls, "__module__", "") == __name__ and hasattr(_cls, "__table__"):
        event.listen(_cls, "init", _apply_scalar_defaults)
