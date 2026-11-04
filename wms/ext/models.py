"""Domain models for the overseas-warehouse extension (clients & billing, inbound/ASN,
packing & handover, returns, value-added services, counts, exceptions, carrier channels)."""
from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Optional

from sqlalchemy import event
from sqlalchemy import (BigInteger, Boolean, Date, DateTime, Float, ForeignKey, Index, Integer, LargeBinary, String, Text,
                        UniqueConstraint, text)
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
    transload_free_days: Mapped[int] = mapped_column(Integer, default=14)  # 快拆免堆期（天）
    require_unload_video: Mapped[bool] = mapped_column(Boolean, default=False)  # 开柜全过程视频（客户要求时必录）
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
    account_id: Mapped[str] = mapped_column(String(36), default="")  # carrier account used for live labels
    service_code: Mapped[str] = mapped_column(String(80), default="")  # carrier product / service for that account
    label_format: Mapped[str] = mapped_column(String(8), default="zpl")  # zpl / pdf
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
    source: Mapped[str] = mapped_column(String(16), default="asn")  # asn / unplanned (无预报来货)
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
    tracking_status: Mapped[str] = mapped_column(String(20), default="")  # carrier status (in_transit / delivered …)
    tracked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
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



# ── Photos (收柜/结柜/装车/异常照片) ─────────────────────────────────────────────

class Photo(Base):
    __tablename__ = "wms_photos"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    client_code: Mapped[str] = mapped_column(String(100), default="", index=True)
    ref_type: Mapped[str] = mapped_column(String(30), default="", index=True)
    ref_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    kind: Mapped[str] = mapped_column(String(30), default="")  # gate_in / empty / plate / dock / full / damage / unplanned
    content_type: Mapped[str] = mapped_column(String(40), default="image/jpeg")
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    data: Mapped[bytes] = mapped_column(LargeBinary)
    created_by: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    status: Mapped[str] = mapped_column(String(12), default="ready")  # videos: uploading → ready


class MediaChunk(Base):
    """A video is uploaded in pieces (progress, retry of one piece on a weak signal) and kept in the
    database like the photos, so evidence needs no extra storage service."""
    __tablename__ = "wms_media_chunks"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    photo_id: Mapped[str] = mapped_column(ForeignKey("wms_photos.id"), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    data: Mapped[bytes] = mapped_column(LargeBinary)


# ── Handling units: the container → pallet → carton hierarchy (托唛 / 箱唛) ─────

class HandlingUnit(Base):
    """A pallet or carton with a printed mark. ``code`` is exactly what the QR / barcode carries:
    pallet ``<container>|<destination>|P01`` and carton ``<ASN>|C001|<SKU or MIX>|<qty>``."""
    __tablename__ = "wms_handling_units"
    __table_args__ = (UniqueConstraint("tenant_id", "code", name="uq_wms_hu_code"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    code: Mapped[str] = mapped_column(String(200))
    hu_type: Mapped[str] = mapped_column(String(12))  # pallet / carton
    container_type: Mapped[str] = mapped_column(String(12))  # transload / inbound
    container_id: Mapped[str] = mapped_column(String(36), index=True)
    client_code: Mapped[str] = mapped_column(String(100), default="", index=True)
    dest: Mapped[str] = mapped_column(String(60), default="")  # 目的仓 (transload) / client or STOCK (dropship)
    seq_no: Mapped[str] = mapped_column(String(20), default="")  # P01 / P01R / C001
    parent_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)
    sku_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    contents_json: Mapped[str] = mapped_column(Text, default="[]")  # carton: [{"sku":..,"quantity":..}]
    expected_qty: Mapped[int] = mapped_column(Integer, default=0)  # carton units on the label
    cbm: Mapped[float] = mapped_column(Float, default=0)
    actual_boxes: Mapped[int] = mapped_column(Integer, default=0)  # pallet: boxes received
    received_qty: Mapped[int] = mapped_column(Integer, default=0)  # carton: units received
    receive_mode: Mapped[str] = mapped_column(String(12), default="")  # manual / scan / label
    status: Mapped[str] = mapped_column(String(16), default="created", index=True)
    # created → received → (putaway) → loaded ; void ; carton: created → received
    location_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    needs_return: Mapped[bool] = mapped_column(Boolean, default=False)  # taken off a truck, must be confirmed back
    remainder_of: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    loading_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)
    print_count: Mapped[int] = mapped_column(Integer, default=0)
    received_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    received_by: Mapped[str] = mapped_column(String(36), default="")
    putaway_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    loaded_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# ── Transload / cross-dock (快拆 / 转运) ──────────────────────────────────────

class TransloadContainer(Base):
    __tablename__ = "wms_transload_containers"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    container_no: Mapped[str] = mapped_column(String(60), index=True)  # container / B/L / seal number
    client_code: Mapped[str] = mapped_column(String(100), index=True)
    container_size: Mapped[str] = mapped_column(String(10), default="")
    arrival_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="forecast", index=True)  # forecast / gated_in / closed / cancelled
    seal_no: Mapped[str] = mapped_column(String(60), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    gate_in_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    gate_in_by: Mapped[str] = mapped_column(String(36), default="")
    closed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_by: Mapped[str] = mapped_column(String(36), default="")
    created_by: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class TransloadDest(Base):
    """Forecast per destination warehouse; totals (boxes) are the comparison basis."""
    __tablename__ = "wms_transload_dests"
    __table_args__ = (UniqueConstraint("container_id", "dest", name="uq_wms_tl_dest"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    container_id: Mapped[str] = mapped_column(ForeignKey("wms_transload_containers.id"), index=True)
    dest: Mapped[str] = mapped_column(String(60))
    pallets_forecast: Mapped[int] = mapped_column(Integer, default=0)
    boxes_forecast: Mapped[int] = mapped_column(Integer, default=0)
    cbm_forecast: Mapped[float] = mapped_column(Float, default=0)


class TransloadBox(Base):
    """Advised box list (箱号清单) and boxes scanned onto pallets; a box code is unique per container."""
    __tablename__ = "wms_transload_boxes"
    __table_args__ = (UniqueConstraint("container_id", "box_code", name="uq_wms_tl_box"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    container_id: Mapped[str] = mapped_column(ForeignKey("wms_transload_containers.id"), index=True)
    box_code: Mapped[str] = mapped_column(String(120))
    advised_dest: Mapped[str] = mapped_column(String(60), default="")  # from the box list ('' = not advised)
    advised: Mapped[bool] = mapped_column(Boolean, default=False)
    pallet_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)
    scanned_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    scanned_by: Mapped[str] = mapped_column(String(36), default="")


class OutboundPlan(Base):
    __tablename__ = "wms_outbound_plans"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    plan_no: Mapped[str] = mapped_column(String(40), index=True)
    client_code: Mapped[str] = mapped_column(String(100), default="", index=True)
    dest: Mapped[str] = mapped_column(String(60))  # target warehouse
    status: Mapped[str] = mapped_column(String(12), default="open", index=True)  # open / loading / done / cancelled
    notes: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    done_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class PlanItem(Base):
    __tablename__ = "wms_outbound_plan_items"
    __table_args__ = (UniqueConstraint("plan_id", "hu_id", name="uq_wms_plan_item"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    plan_id: Mapped[str] = mapped_column(ForeignKey("wms_outbound_plans.id"), index=True)
    hu_id: Mapped[str] = mapped_column(String(36), index=True)
    temp_added: Mapped[bool] = mapped_column(Boolean, default=False)  # 临时增补 at the truck
    reason: Mapped[str] = mapped_column(String(300), default="")
    added_by: Mapped[str] = mapped_column(String(36), default="")


class Loading(Base):
    __tablename__ = "wms_loadings"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    load_no: Mapped[str] = mapped_column(String(40), index=True)
    plan_id: Mapped[str] = mapped_column(String(36), index=True)
    dest: Mapped[str] = mapped_column(String(60), default="")
    dock: Mapped[str] = mapped_column(String(40))
    vehicle_no: Mapped[str] = mapped_column(String(40), default="")
    status: Mapped[str] = mapped_column(String(12), default="active", index=True)  # active / done / cancelled
    started_by: Mapped[str] = mapped_column(String(36), default="")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    ended_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class LoadingItem(Base):
    __tablename__ = "wms_loading_items"
    __table_args__ = (UniqueConstraint("loading_id", "hu_id", name="uq_wms_loading_item"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    loading_id: Mapped[str] = mapped_column(ForeignKey("wms_loadings.id"), index=True)
    hu_id: Mapped[str] = mapped_column(String(36), index=True)
    boxes: Mapped[int] = mapped_column(Integer, default=0)
    split_from_boxes: Mapped[int] = mapped_column(Integer, default=0)  # >0: tail pallet split (尾托)
    remainder_hu_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    scanned_by: Mapped[str] = mapped_column(String(36), default="")
    scanned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# ── Label printing (标签 / 打印机) ────────────────────────────────────────────

class PrinterProfile(Base):
    __tablename__ = "wms_printer_profiles"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    name: Mapped[str] = mapped_column(String(80))
    brand: Mapped[str] = mapped_column(String(30))
    model: Mapped[str] = mapped_column(String(80), default="")
    language: Mapped[str] = mapped_column(String(10))  # zpl / tspl / epl / dpl / html
    dpi: Mapped[int] = mapped_column(Integer, default=203)
    darkness: Mapped[int] = mapped_column(Integer, default=0)  # 0 = printer default
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class LabelPrintJob(Base):
    __tablename__ = "wms_label_print_jobs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    ref_type: Mapped[str] = mapped_column(String(30), index=True)
    ref_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    template: Mapped[str] = mapped_column(String(30))
    code: Mapped[str] = mapped_column(String(200), default="")  # barcode value printed
    language: Mapped[str] = mapped_column(String(10))
    dpi: Mapped[int] = mapped_column(Integer, default=203)
    labels: Mapped[int] = mapped_column(Integer, default=1)
    reprint: Mapped[bool] = mapped_column(Boolean, default=False)
    reason: Mapped[str] = mapped_column(String(300), default="")
    created_by: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# ── Carrier integration (物流商对接) ────────────────────────────────────────────

class CarrierAccount(Base):
    __tablename__ = "wms_carrier_accounts"
    __table_args__ = (UniqueConstraint("tenant_id", "code", name="uq_wms_carrier_account"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    code: Mapped[str] = mapped_column(String(60))
    name: Mapped[str] = mapped_column(String(120), default="")
    adapter: Mapped[str] = mapped_column(String(30))
    client_code: Mapped[str] = mapped_column(String(100), default="")  # '' = warehouse account; else the client's own contract
    environment: Mapped[str] = mapped_column(String(12), default="sandbox")  # sandbox / production
    credentials_enc: Mapped[str] = mapped_column(Text, default="")
    settings_json: Mapped[str] = mapped_column(Text, default="{}")
    sender_json: Mapped[str] = mapped_column(Text, default="{}")  # ship-from address
    bill_postage: Mapped[bool] = mapped_column(Boolean, default=True)  # re-bill postage to the client
    markup_pct: Mapped[float] = mapped_column(Float, default=0)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    last_test_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_test_result: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class LabelPurchase(Base):
    """One live label request; the reference makes retries reuse a bought label instead of buying again."""
    __tablename__ = "wms_label_purchases"
    __table_args__ = (UniqueConstraint("tenant_id", "reference", name="uq_wms_label_ref"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    account_id: Mapped[str] = mapped_column(String(36), index=True)
    order_id: Mapped[str] = mapped_column(String(36), index=True)
    package_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    reference: Mapped[str] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(12), default="pending", index=True)  # pending / bought / voided / failed / void_failed
    tracking_no: Mapped[str] = mapped_column(String(160), default="")
    carrier_shipment_id: Mapped[str] = mapped_column(String(160), default="")
    label_format: Mapped[str] = mapped_column(String(8), default="")
    cost_minor: Mapped[int] = mapped_column(BigInteger, default=0)
    currency: Mapped[str] = mapped_column(String(3), default="")
    error: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class TrackingEvent(Base):
    __tablename__ = "wms_tracking_events"
    __table_args__ = (UniqueConstraint("package_id", "at", "description", name="uq_wms_track_event"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    package_id: Mapped[str] = mapped_column(String(36), index=True)
    at: Mapped[str] = mapped_column(String(40), default="")
    status: Mapped[str] = mapped_column(String(20), default="")
    description: Mapped[str] = mapped_column(String(300), default="")
    location: Mapped[str] = mapped_column(String(120), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# ── Open API for ERPs / webhooks (开放 API) ───────────────────────────────────

class ApiKey(Base):
    """Per-client API key; only a SHA-256 hash is stored. Calls run as the key's service user."""
    __tablename__ = "wms_api_keys"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    client_code: Mapped[str] = mapped_column(String(100), index=True)
    name: Mapped[str] = mapped_column(String(120), default="")
    prefix: Mapped[str] = mapped_column(String(16), index=True)
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    service_user_id: Mapped[str] = mapped_column(String(36))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    last_used_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class WebhookSubscription(Base):
    __tablename__ = "wms_webhook_subscriptions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    client_code: Mapped[str] = mapped_column(String(100), index=True)
    url: Mapped[str] = mapped_column(String(500))
    events: Mapped[str] = mapped_column(String(1000), default="*")  # comma list or *
    secret_enc: Mapped[str] = mapped_column(Text, default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class WebhookDelivery(Base):
    __tablename__ = "wms_webhook_deliveries"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    subscription_id: Mapped[str] = mapped_column(String(36), index=True)
    event: Mapped[str] = mapped_column(String(60))
    payload_json: Mapped[str] = mapped_column(Text, default="{}")
    status: Mapped[str] = mapped_column(String(12), default="pending", index=True)  # pending / sent / failed
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    response_code: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


# ── Marketplace / shop connections (平台店铺授权) ──────────────────────────────

class PlatformConnection(Base):
    __tablename__ = "wms_platform_connections"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    client_code: Mapped[str] = mapped_column(String(100), index=True)
    platform: Mapped[str] = mapped_column(String(30))
    shop_name: Mapped[str] = mapped_column(String(160), default="")
    region: Mapped[str] = mapped_column(String(40), default="")  # marketplace / site / shop domain
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending / active / error / disabled
    credentials_enc: Mapped[str] = mapped_column(Text, default="")  # app keys, tokens (encrypted JSON)
    settings_json: Mapped[str] = mapped_column(Text, default="{}")  # channel code, order types, sync options
    oauth_state: Mapped[str] = mapped_column(String(80), default="", index=True)
    token_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_sync_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    sync_cursor: Mapped[str] = mapped_column(String(80), default="")
    last_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PlatformTask(Base):
    """Outbound sync to a platform (shipment confirmation with tracking), retried with backoff."""
    __tablename__ = "wms_platform_tasks"
    __table_args__ = (UniqueConstraint("connection_id", "kind", "order_id", name="uq_wms_platform_task"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    connection_id: Mapped[str] = mapped_column(String(36), index=True)
    kind: Mapped[str] = mapped_column(String(30))  # confirm_shipment / cancel
    order_id: Mapped[str] = mapped_column(String(36), index=True)
    status: Mapped[str] = mapped_column(String(12), default="pending", index=True)  # pending / done / failed
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# ── Inbound booking (入仓预约) ────────────────────────────────────────────────

class SlotRule(Base):
    """Receiving capacity per weekday time window (warehouse local time)."""
    __tablename__ = "wms_slot_rules"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    weekday: Mapped[int] = mapped_column(Integer)  # 0 = Monday
    start: Mapped[str] = mapped_column(String(5))  # "08:00"
    end: Mapped[str] = mapped_column(String(5))
    cargo_type: Mapped[str] = mapped_column(String(12), default="any")  # container / truck / any
    capacity: Mapped[int] = mapped_column(Integer, default=1)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class InboundBooking(Base):
    __tablename__ = "wms_inbound_bookings"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    booking_no: Mapped[str] = mapped_column(String(40), index=True)
    client_code: Mapped[str] = mapped_column(String(100), index=True)
    requester_type: Mapped[str] = mapped_column(String(16), default="client")  # client / shipping_line / trucker / warehouse
    requester_name: Mapped[str] = mapped_column(String(160), default="")
    requester_contact: Mapped[str] = mapped_column(String(200), default="")
    cargo_type: Mapped[str] = mapped_column(String(12), default="container")  # container / truck / van
    container_no: Mapped[str] = mapped_column(String(60), default="", index=True)
    container_size: Mapped[str] = mapped_column(String(10), default="")
    vehicle_no: Mapped[str] = mapped_column(String(40), default="", index=True)
    inbound_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)
    transload_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)
    expected_pallets: Mapped[int] = mapped_column(Integer, default=0)
    expected_boxes: Mapped[int] = mapped_column(Integer, default=0)
    requested_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    requested_window: Mapped[str] = mapped_column(String(20), default="")  # wish, e.g. "08:00-10:00" or "AM"
    slot_start: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    slot_end: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="requested", index=True)
    # requested → scheduled (waiting for confirmation) → confirmed → arrived → completed ; rejected / cancelled / no_show
    capacity_override: Mapped[str] = mapped_column(String(300), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    confirmed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    confirmed_by: Mapped[str] = mapped_column(String(120), default="")
    scheduled_by: Mapped[str] = mapped_column(String(36), default="")
    cancel_reason: Mapped[str] = mapped_column(String(300), default="")
    created_by: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class InboundParcel(Base):
    """Parcel arrival check (包裹入仓扫描核实) against the tracking numbers forecast on the ASN."""
    __tablename__ = "wms_inbound_parcels"
    __table_args__ = (UniqueConstraint("inbound_id", "tracking_no", name="uq_wms_inbound_parcel"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    inbound_id: Mapped[str] = mapped_column(ForeignKey("wms_inbound_orders.id"), index=True)
    tracking_no: Mapped[str] = mapped_column(String(120))
    advised: Mapped[bool] = mapped_column(Boolean, default=True)
    scanned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    scanned_by: Mapped[str] = mapped_column(String(36), default="")


# ── Yard / dock scheduling (月台调度) ──────────────────────────────────────────

class YardVisit(Base):
    """A vehicle or container on site: waiting area → dock → done → checked out; or dropped at a dock /
    parked in the yard and later collected by a pickup visit."""
    __tablename__ = "wms_yard_visits"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    visit_no: Mapped[str] = mapped_column(String(40), index=True)
    token: Mapped[str] = mapped_column(String(64), unique=True)  # driver status link
    booking_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)
    client_code: Mapped[str] = mapped_column(String(100), default="", index=True)
    kind: Mapped[str] = mapped_column(String(12), default="delivery")  # delivery / pickup / outbound
    vehicle_no: Mapped[str] = mapped_column(String(40), default="", index=True)
    container_no: Mapped[str] = mapped_column(String(60), default="", index=True)
    description: Mapped[str] = mapped_column(String(300), default="")  # trailer / empty container description
    driver_name: Mapped[str] = mapped_column(String(120), default="")
    driver_phone: Mapped[str] = mapped_column(String(40), default="")
    status: Mapped[str] = mapped_column(String(14), default="waiting", index=True)
    # waiting / at_dock / done / dropped / parked / checked_out / collected / cancelled
    dock_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)
    empty_container: Mapped[bool] = mapped_column(Boolean, default=False)
    pickup_of: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)  # pickup visit → dropped visit
    late_minutes: Mapped[int] = mapped_column(Integer, default=0)  # vs. booked slot (negative = early)
    checked_in_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    docked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    done_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    dropped_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    checked_out_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(36), default="")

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


# ── UI layout (应用中心 / menu arrangement chosen by the warehouse admin) ─────────

class UiLayout(Base):
    __tablename__ = "wms_ui_layouts"
    __table_args__ = (UniqueConstraint("tenant_id", "key", name="uq_wms_ui_layout"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    key: Mapped[str] = mapped_column(String(40))
    value_json: Mapped[str] = mapped_column(Text, default="[]")
    updated_by: Mapped[str] = mapped_column(String(100), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class SsoNonce(Base):
    """One-time HR sign-on tokens already used (replay protection). client_hash: SHA-256 of the IP and browser that used
    it (never the raw values), so the same browser opening the link twice within seconds gets in again (ext/sso.py)."""
    __tablename__ = "wms_sso_nonces"
    jti: Mapped[str] = mapped_column(String(64), primary_key=True)
    used_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    client_hash: Mapped[str] = mapped_column(String(64), default="")


# ── 智能体模型（AI）密钥: one row per provider and scope configured in 系统设置 › 智能体模型 ─────────
# tenant_id '' = the deployment default (every row saved before keys were kept per warehouse is one); a warehouse's id =
# that warehouse's own settings. Several warehouses (several clients) can share one deployment, so a warehouse admin
# changes only their own rows; the default is edited only by the admin of the warehouse that owns it (ext/ai_admin.py
# default_owner: WMS_AI_DEFAULT_TENANT, else the pinned WMS_INSTANCE_SLUG, else the only warehouse of the deployment).
# The key is Fernet-encrypted with WMS_ENCRYPTION_KEY, only the last 4 characters stay readable as a hint and the API
# never returns the key. `active` marks the one provider in use within a scope.

class WmsAiProviderConfig(Base):
    __tablename__ = "wms_ai_provider_configs"
    __table_args__ = (UniqueConstraint("tenant_id", "provider", name="uq_wms_ai_provider_tenant"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(36), default="", nullable=False)  # '' = deployment default
    provider: Mapped[str] = mapped_column(String(20), nullable=False)                 # key of ai_provider.PROVIDERS
    model: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)          # empty → provider default
    base_url: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)      # empty → provider default
    key_enc: Mapped[Optional[str]] = mapped_column(Text, nullable=True)              # Fernet, never returned
    key_hint: Mapped[Optional[str]] = mapped_column(String(8), nullable=True)        # last 4 characters
    active: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    updated_by: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    last_test_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_test_ok: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    last_test_note: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)


# ── 作业中枢 (work hub): external systems, ID map, cursors, canonical work orders (标准工单) ──────────
# docs/WMS作业中枢与仓库方系统对接方案.md 3.3–3.5 · wms/OUTSOURCED_OPERATIONS.md 第 8 节. The warehouse owner's
# WMS / ERP stays the stock master; it sends work (file / API / EDI) that becomes one WorkOrder per
# (system, doc no, version). A work order describes the result only and never names our workers, except on
# aueg (Rental 579) work packages. Logic: ext/workorders.py.

class ExternalSystem(Base):
    """A warehouse owner's system this warehouse takes work from (连接器登记). No secrets in here:
    settings_json holds the column template, AVV flag and defaults only."""
    __tablename__ = "wms_external_systems"
    __table_args__ = (UniqueConstraint("tenant_id", "code", name="uq_wms_external_system_code"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    code: Mapped[str] = mapped_column(String(60))
    name: Mapped[str] = mapped_column(String(160), default="")
    kind: Mapped[str] = mapped_column(String(12), default="file")  # file / api / edi
    system_type: Mapped[str] = mapped_column(String(30), default="generic_csv")  # lingxing / eccang / mabang / jtl / xentral / generic_csv …
    owner_scope: Mapped[str] = mapped_column(Text, default="")  # comma list of owner codes (货主) in our contract; '' = any
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    settings_json: Mapped[str] = mapped_column(Text, default="{}")
    created_by: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class ExternalIdMap(Base):
    """External ID ↔ local ID (we never rename the owner's codes)."""
    __tablename__ = "wms_external_id_map"
    __table_args__ = (UniqueConstraint("tenant_id", "system_id", "object_type", "external_id", name="uq_wms_external_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    system_id: Mapped[str] = mapped_column(ForeignKey("wms_external_systems.id"), index=True)
    object_type: Mapped[str] = mapped_column(String(30))  # work_order / return_order / vas_order / inbound_order / work_task …
    external_id: Mapped[str] = mapped_column(String(160))
    internal_id: Mapped[str] = mapped_column(String(36), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SyncCursor(Base):
    """Pull progress per external system and stream (updated_at / sequence of the last message read)."""
    __tablename__ = "wms_sync_cursors"
    __table_args__ = (UniqueConstraint("tenant_id", "system_id", "stream", name="uq_wms_sync_cursor"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    system_id: Mapped[str] = mapped_column(ForeignKey("wms_external_systems.id"), index=True)
    stream: Mapped[str] = mapped_column(String(60))
    cursor: Mapped[str] = mapped_column(String(300), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class WorkOrder(Base):
    """Canonical work order (标准工单, design 3.3). (tenant, system, doc no, version) is the idempotency key.
    status: received (mapped, 待接单) / pending_mapping (待映射) / accepted (已接单, SLA runs from accepted_at) /
    rejected / released (internal object created, 可派工) / in_progress / done / exception / cancelled."""
    __tablename__ = "wms_work_orders"
    __table_args__ = (UniqueConstraint("tenant_id", "external_system_id", "external_doc_no", "external_version",
                                       name="uq_wms_work_order_version"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    external_system_id: Mapped[str] = mapped_column(ForeignKey("wms_external_systems.id"), index=True)
    external_doc_type: Mapped[str] = mapped_column(String(30), default="")  # asn / outbound / return / vas / repair / destruction …
    external_doc_no: Mapped[str] = mapped_column(String(120), index=True)
    external_version: Mapped[str] = mapped_column(String(40), default="1")
    owner_code: Mapped[str] = mapped_column(String(100), default="", index=True)  # 货主 in the owner's system
    warehouse_code: Mapped[str] = mapped_column(String(80), default="")  # our (HR) warehouse code
    work_package_code: Mapped[Optional[str]] = mapped_column(String(80), nullable=True, index=True)
    task_type: Mapped[str] = mapped_column(String(30), index=True)
    operation_code: Mapped[Optional[str]] = mapped_column(String(60), nullable=True)
    delivery_model: Mapped[str] = mapped_column(String(20), default="")  # werkvertrag / dienstvertrag / aueg; '' = not mapped
    mapping_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    priority: Mapped[str] = mapped_column(String(10), default="standard")  # standard / rush (contract SLA class, not a ranking)
    earliest_start: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    due_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    result_spec: Mapped[str] = mapped_column(Text, default="")  # the result required, never instructions to people
    required_evidence_json: Mapped[str] = mapped_column(Text, default="[]")  # [{"type": "photo", "count": 2}]
    contains_personal_data: Mapped[bool] = mapped_column(Boolean, default=False)
    sop_revision_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # frozen at release: {id, sop_code, version, hash}
    requested_employee_no: Mapped[str] = mapped_column(String(80), default="")  # kept only on aueg packages
    status: Mapped[str] = mapped_column(String(20), default="received", index=True)
    reject_reason_code: Mapped[str] = mapped_column(String(40), default="")
    reject_note: Mapped[str] = mapped_column(String(500), default="")
    source_channel: Mapped[str] = mapped_column(String(12), default="file")  # file / api / manual
    import_job_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    accepted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)  # SLA start
    accepted_by: Mapped[str] = mapped_column(String(36), default="")
    work_day: Mapped[Optional[date]] = mapped_column(Date, nullable=True, index=True)  # capacity day (due date, else acceptance day)
    rejected_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    released_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    released_by: Mapped[str] = mapped_column(String(36), default="")
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    cancelled_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    cancel_reason: Mapped[str] = mapped_column(String(500), default="")
    # the internal object made at release: inbound / return / vas / task, and its id and number
    internal_type: Mapped[str] = mapped_column(String(12), default="")
    internal_no: Mapped[str] = mapped_column(String(160), default="")
    inbound_order_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    return_order_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    vas_order_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    work_task_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class WorkOrderLine(Base):
    """Goods on a work order. Stays in this WMS: SKUs, serials and LPNs never go to HR."""
    __tablename__ = "wms_work_order_lines"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    work_order_id: Mapped[str] = mapped_column(ForeignKey("wms_work_orders.id"), index=True)
    line_no: Mapped[int] = mapped_column(Integer, default=1)
    sku: Mapped[str] = mapped_column(String(120), default="")
    fnsku: Mapped[str] = mapped_column(String(60), default="")
    lpn: Mapped[str] = mapped_column(String(120), default="")
    serial_no: Mapped[str] = mapped_column(String(120), default="")
    qty: Mapped[int] = mapped_column(Integer, default=0)
    disposition_hint: Mapped[str] = mapped_column(String(40), default="")  # platform pre-disposition (e.g. Amazon removal)
    target_sku: Mapped[str] = mapped_column(String(120), default="")  # relabel: the new label's SKU


class WorkOrderMapping(Base):
    """(system, doc type, owner, task type) → work package + operation code + delivery model (design 3.4).
    source 'hr_snapshot' rows come from HR over the downlink (HR is the master); 'local' rows are entered
    here until the downlink exists. NULL system / owner = any. daily_capacity 0 = no limit."""
    __tablename__ = "wms_work_order_mappings"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    external_system_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)
    external_doc_type: Mapped[str] = mapped_column(String(30), default="")  # '' = any
    owner_code: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    task_type: Mapped[str] = mapped_column(String(30), default="")  # '' = any
    work_package_code: Mapped[str] = mapped_column(String(80))
    operation_code: Mapped[str] = mapped_column(String(60), default="")
    delivery_model: Mapped[str] = mapped_column(String(20), default="werkvertrag")  # werkvertrag / dienstvertrag / aueg
    source: Mapped[str] = mapped_column(String(16), default="local", index=True)  # hr_snapshot / local
    snapshot_version: Mapped[str] = mapped_column(String(40), default="")
    daily_capacity: Mapped[int] = mapped_column(Integer, default=0)
    capacity_unit: Mapped[str] = mapped_column(String(10), default="orders")  # orders / units
    release_target: Mapped[str] = mapped_column(String(12), default="auto")  # auto / task / return / vas / inbound
    sop_revision_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    required_evidence_json: Mapped[str] = mapped_column(Text, default="[]")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    notes: Mapped[str] = mapped_column(String(300), default="")
    updated_by: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class WorkOrderEvent(Base):
    """Audit trail of the work hub (指令留痕): received, mapped, accepted, rejected, released, cancelled,
    superseded, assignee_ignored … work_order_id is NULL for bulk-import rows (ref_no = work_ref)."""
    __tablename__ = "wms_work_order_events"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    work_order_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)
    ref_no: Mapped[str] = mapped_column(String(160), default="", index=True)
    event: Mapped[str] = mapped_column(String(40), index=True)
    detail: Mapped[str] = mapped_column(Text, default="")
    actor_id: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


for _cls in (ExternalSystem, ExternalIdMap, SyncCursor, WorkOrder, WorkOrderLine, WorkOrderMapping, WorkOrderEvent):
    event.listen(_cls, "init", _apply_scalar_defaults)


# ── HR → WMS 下发通道 (P0-8) and the WMS-side qualification gate (P0-4). Logic: ext/hrsync.py ──────────────────
# HR serves one versioned snapshot per warehouse at /api/v1/wms/downlink (work packages, 工单映射, qualifications
# emp_no → skill codes / levels / allowed packages / delivery models, dispatch lists of open HR jobs). No names, no SKUs.

class HrSnapshot(Base):
    """One version of HR's downlink snapshot for this warehouse. confirmed_at = the last time HR said this version is
    still current (a 304 counts); the gate refuses qualification-gated work once that is older than the setting."""
    __tablename__ = "wms_hr_snapshots"
    __table_args__ = (UniqueConstraint("tenant_id", "version", name="uq_wms_hr_snapshot_version"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    version: Mapped[str] = mapped_column(String(64))
    generated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)  # HR's clock
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    confirmed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    payload_json: Mapped[str] = mapped_column(Text, default="{}")
    summary_json: Mapped[str] = mapped_column(Text, default="{}")  # counts, mapping apply result


class HrSyncState(Base):
    """Per warehouse: the staleness setting (max_age_hours, default 6) and the last pull's outcome (no secrets)."""
    __tablename__ = "wms_hr_sync_state"
    __table_args__ = (UniqueConstraint("tenant_id", name="uq_wms_hr_sync_state"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    max_age_hours: Mapped[int] = mapped_column(Integer, default=6)
    current_version: Mapped[str] = mapped_column(String(64), default="")
    last_attempt_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_success_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_status: Mapped[str] = mapped_column(String(20), default="")  # updated / not_modified / error / not_paired
    last_error: Mapped[str] = mapped_column(Text, default="")
    updated_by: Mapped[str] = mapped_column(String(36), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


for _cls in (HrSnapshot, HrSyncState):
    event.listen(_cls, "init", _apply_scalar_defaults)


# ── 退货与售后逐件记录 (docs/逆向处理与售后维修专项方案.md W1 / W2 / W4 / W12). Logic: ext/return_units.py, ext/grading.py ──
# One ReturnUnit per physical piece, in both modes: A = our stock (ReturnOrder; stock moves when the disposition is
# executed), B = the warehouse owner's stock (a WorkTask released from a WorkOrder; no stock, results kept for write-back).
# End-customer data (names, addresses, device contents) is never stored here; serial / IMEI stay in the WMS.

class GradeStandard(Base):
    """A grading standard (等级标准) per tenant; client_code '' = any client, work_package_code '' = any package; the most
    specific current version wins. Never edited in place: an edit adds version + 1 and the old row is kept (current=False),
    so a unit keeps the version it was handled with. content_json: grades, channels by use state, required photos per
    step, approval list, test rule, video threshold (ext/grading.py DEFAULT_CONTENT)."""
    __tablename__ = "wms_grade_standards"
    __table_args__ = (UniqueConstraint("tenant_id", "client_code", "work_package_code", "version", name="uq_wms_grade_standard_version"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    client_code: Mapped[str] = mapped_column(String(100), default="", index=True)
    work_package_code: Mapped[str] = mapped_column(String(80), default="", index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    name: Mapped[str] = mapped_column(String(160), default="")
    current: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    content_json: Mapped[str] = mapped_column(Text, default="{}")
    change_note: Mapped[str] = mapped_column(String(500), default="")
    created_by: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    superseded_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class ReturnUnit(Base):
    """One physical returned unit. status: received → inspecting → inspected → graded → dispositioned → released;
    awaiting_repair (handed to the module-swap repair queue); battery_quarantine (damaged / swollen battery: the flow
    stops); cancelled. disposition_status: proposed / awaiting_approval / approved / rejected / done."""
    __tablename__ = "wms_return_units"
    __table_args__ = (UniqueConstraint("tenant_id", "unit_no", name="uq_wms_return_unit_no"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    unit_no: Mapped[str] = mapped_column(String(40))
    mode: Mapped[str] = mapped_column(String(1), default="A")  # A = our stock (return order) / B = owner's stock (work task)
    return_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)
    work_order_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)
    task_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)
    work_package_code: Mapped[str] = mapped_column(String(80), default="")
    client_code: Mapped[str] = mapped_column(String(100), default="", index=True)
    sku_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    sku: Mapped[str] = mapped_column(String(120), default="")
    serial_no: Mapped[str] = mapped_column(String(120), default="", index=True)
    imei: Mapped[str] = mapped_column(String(40), default="", index=True)
    category: Mapped[str] = mapped_column(String(40), default="")
    return_reason: Mapped[str] = mapped_column(String(60), default="")
    declared_value_minor: Mapped[int] = mapped_column(BigInteger, default=0)
    platform_disposition_code: Mapped[str] = mapped_column(String(60), default="")
    lock_state: Mapped[str] = mapped_column(String(20), default="unknown")  # none / activation_lock / frp / mdm / blacklist / unknown
    use_state: Mapped[str] = mapped_column(String(20), default="")  # sealed / opened_unused / used / refurbished
    accessories_complete: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    function_result: Mapped[str] = mapped_column(String(12), default="untested")  # untested / pass / ntf / fail
    fault_code: Mapped[str] = mapped_column(String(60), default="")
    test_tool: Mapped[str] = mapped_column(String(120), default="")
    battery_state: Mapped[str] = mapped_column(String(12), default="")  # '' not checked / none / ok / damaged / swollen
    battery_health_pct: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    data_state: Mapped[str] = mapped_column(String(20), default="")  # no_storage / pending_wipe / wiped / media_destroyed
    data_certificate_ref: Mapped[str] = mapped_column(String(120), default="")
    has_defect: Mapped[bool] = mapped_column(Boolean, default=False)
    grade: Mapped[str] = mapped_column(String(12), default="")
    grade_label: Mapped[str] = mapped_column(String(80), default="")
    grade_sellable: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    grade_standard_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    grade_standard_version: Mapped[int] = mapped_column(Integer, default=0)
    channel: Mapped[str] = mapped_column(String(20), default="")
    channel_label: Mapped[str] = mapped_column(String(120), default="")
    disposition: Mapped[str] = mapped_column(String(20), default="")
    disposition_status: Mapped[str] = mapped_column(String(20), default="")
    disposition_reason: Mapped[str] = mapped_column(String(500), default="")
    approver_name: Mapped[str] = mapped_column(String(160), default="")  # the client's person who approved (not our staff)
    approval_reason: Mapped[str] = mapped_column(String(500), default="")
    waste_decision: Mapped[str] = mapped_column(String(10), default="")  # product / waste (KrWG: 产品还是废物)
    approved_by: Mapped[str] = mapped_column(String(36), default="")  # user who recorded the approval / rejection
    approved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    approval_ref: Mapped[str] = mapped_column(String(160), default="")  # the client's written approval (mail / letter id); admin entries
    espr_exemption: Mapped[str] = mapped_column(String(40), default="")  # ESPR Art. 25 ground for destroying apparel / footwear (grading.ESPR_EXEMPTIONS)
    dispositioned_by_id: Mapped[str] = mapped_column(String(36), default="")  # account that set the disposition (four eyes on approval)
    handover_ref: Mapped[str] = mapped_column(String(160), default="")
    warranty_repair: Mapped[bool] = mapped_column(Boolean, default=False)
    return_to_consumer_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    sop_revision_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # {id, code, no, sha256} frozen on the order / task
    status: Mapped[str] = mapped_column(String(20), default="received", index=True)
    status_before_quarantine: Mapped[str] = mapped_column(String(20), default="")
    # packed as dangerous goods by the BATTERY holder (battery result 'packed'): every later handling (process, evidence,
    # release / handover) needs the BATTERY qualification (ADR 1.3)
    battery_handled: Mapped[bool] = mapped_column(Boolean, default=False)
    # compare-and-set counter: every step claims the unit with UPDATE … WHERE id AND row_version AND status (no double booking)
    row_version: Mapped[int] = mapped_column(Integer, default=0)
    legacy: Mapped[bool] = mapped_column(Boolean, default=False)  # made by the old POST /returns/{id}/inspect (one per piece)
    # stock booked for this unit (mode A only): '' none / hold / damaged / available / out
    stock_state: Mapped[str] = mapped_column(String(12), default="")
    stock_location_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    stock_lot_code: Mapped[str] = mapped_column(String(120), default="")
    putaway_task_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    # who did each step (employee no from the WMS account; user id kept for accounts without one), when, minutes
    received_by: Mapped[str] = mapped_column(String(80), default="")
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    inspected_by: Mapped[str] = mapped_column(String(80), default="")
    inspected_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    inspect_minutes: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    tested_by: Mapped[str] = mapped_column(String(80), default="")
    tested_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    test_minutes: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    graded_by: Mapped[str] = mapped_column(String(80), default="")
    graded_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    grade_minutes: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    dispositioned_by: Mapped[str] = mapped_column(String(80), default="")
    dispositioned_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    released_by: Mapped[str] = mapped_column(String(80), default="")
    released_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    release_minutes: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    battery_by: Mapped[str] = mapped_column(String(80), default="")
    battery_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    battery_minutes: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    processes_json: Mapped[str] = mapped_column(Text, default="{}")  # relabel / repack / clean → {by, at, minutes}
    evidence_json: Mapped[str] = mapped_column(Text, default="{}")  # {photo_set_complete, video}
    notes: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class ReturnUnitEvent(Base):
    """Append-only trail of a unit: every change writes one row (step, who, when, what, photos with their SHA-256)."""
    __tablename__ = "wms_return_unit_events"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    unit_id: Mapped[str] = mapped_column(String(36), index=True)
    step: Mapped[str] = mapped_column(String(30), index=True)
    actor_id: Mapped[str] = mapped_column(String(36), default="")
    actor_employee_no: Mapped[str] = mapped_column(String(80), default="")
    # detail = the structured result written by the system (labels, codes, references); never free text, never an employee
    # number: it is what client accounts see of the trail
    detail: Mapped[str] = mapped_column(Text, default="")
    notes: Mapped[str] = mapped_column(Text, default="")  # free text typed by staff (notes, reasons): staff only
    staff_note: Mapped[str] = mapped_column(Text, default="")  # staff / qualification text (BATTERY checked for employee no …): staff only
    sop_revision_id: Mapped[str] = mapped_column(String(40), default="")  # the unit's frozen SOP revision when the step was done
    photos_json: Mapped[str] = mapped_column(Text, default="[]")  # [{id, kind, sha256, size_bytes}]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


# One open unit per device: a serial / IMEI may be in process only once per tenant (a released or cancelled unit may come back
# as a new return). Partial unique indexes (SQLite and PostgreSQL) close the check-then-insert race of two registrations at
# once; the API answers 409 「这个序列号已经有一件在处理」.
_OPEN_UNIT_SQL = "status NOT IN ('released', 'cancelled')"
RETURN_UNIT_OPEN_INDEXES = (
    Index("uq_wms_return_unit_open_serial", ReturnUnit.tenant_id, ReturnUnit.serial_no, unique=True,
          sqlite_where=text(f"serial_no <> '' AND {_OPEN_UNIT_SQL}"), postgresql_where=text(f"serial_no <> '' AND {_OPEN_UNIT_SQL}")),
    Index("uq_wms_return_unit_open_imei", ReturnUnit.tenant_id, ReturnUnit.imei, unique=True,
          sqlite_where=text(f"imei <> '' AND {_OPEN_UNIT_SQL}"), postgresql_where=text(f"imei <> '' AND {_OPEN_UNIT_SQL}")),
)


def ensure_return_unit_indexes(connection) -> list[str]:
    """Migration helper: create_all creates the indexes with a new table, an existing table gets them here (idempotent,
    SQLite and PostgreSQL). Open duplicates left by an earlier release would make CREATE UNIQUE INDEX fail: that index is
    skipped and reported (the API check still refuses new duplicates); clean them up (cancel one unit) and restart."""
    from sqlalchemy import inspect as sa_inspect
    if ReturnUnit.__tablename__ not in sa_inspect(connection).get_table_names():
        return []
    present = {i["name"] for i in sa_inspect(connection).get_indexes(ReturnUnit.__tablename__)}
    problems = []
    for idx, col in zip(RETURN_UNIT_OPEN_INDEXES, ("serial_no", "imei")):
        if idx.name in present:
            continue
        dupes = connection.execute(text(
            f"SELECT tenant_id, {col}, COUNT(*) FROM {ReturnUnit.__tablename__} WHERE {col} <> '' AND {_OPEN_UNIT_SQL} "
            f"GROUP BY tenant_id, {col} HAVING COUNT(*) > 1")).all()
        if dupes:
            problems.append(f"{idx.name}: {len(dupes)} open duplicate {col} value(s), e.g. {dupes[0][1]}")
            continue
        idx.create(connection, checkfirst=True)
    for p in problems:
        print(f"WMS migration: unique index not created, {p}; cancel the duplicate return units and restart")
    return problems


@event.listens_for(Base.metadata, "after_create")
def _return_unit_indexes_after_create(target, connection, **kw):  # runs on every create_all (also when no table was new)
    ensure_return_unit_indexes(connection)


for _cls in (GradeStandard, ReturnUnit, ReturnUnitEvent):
    event.listen(_cls, "init", _apply_scalar_defaults)


@event.listens_for(ReturnUnitEvent, "before_update")
def _return_unit_event_append_only(mapper, connection, target):  # pragma: no cover - guard
    raise ValueError("ReturnUnitEvent rows are append-only")
