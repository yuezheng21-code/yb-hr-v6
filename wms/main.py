"""Independent, multi-tenant warehouse service with an ERP event outbox."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import html
import json
import os
import secrets
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

import httpx
import jwt
from cryptography.fernet import Fernet, InvalidToken
from fastapi import Depends, FastAPI, Header, HTTPException, Query, status
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from passlib.context import CryptContext
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import (BigInteger, Boolean, DateTime, ForeignKey, Integer, String, Text,
                        UniqueConstraint, create_engine, select, update)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./wms.db")
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql+psycopg://", 1)
elif DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+psycopg://", 1)
if DATABASE_URL.startswith("sqlite"):
    engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
else:
    engine = create_engine(DATABASE_URL, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)
JWT_SECRET = os.getenv("WMS_JWT_SECRET", "")
ERP_INGEST_URL = os.getenv("ERP_INGEST_URL", "")
FERNET_KEY = os.getenv("WMS_ENCRYPTION_KEY", "")
WMS_INSTANCE_SLUG = os.getenv("WMS_INSTANCE_SLUG", "").strip().lower()
pwd = CryptContext(schemes=["pbkdf2_sha256"], deprecated="auto")


class Base(DeclarativeBase):
    pass


class Tenant(Base):
    __tablename__ = "wms_tenants"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    slug: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(160))
    erp_warehouse_code: Mapped[str] = mapped_column(String(80), default="")
    erp_client_code: Mapped[str] = mapped_column(String(100), default="")
    erp_key_ciphertext: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class User(Base):
    __tablename__ = "wms_users"
    __table_args__ = (UniqueConstraint("tenant_id", "username", name="uq_wms_tenant_username"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    username: Mapped[str] = mapped_column(String(100))
    display_name: Mapped[str] = mapped_column(String(160))
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(20))  # admin, client, worker
    employee_no: Mapped[str] = mapped_column(String(80), default="")
    client_code: Mapped[str] = mapped_column(String(100), default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class SKU(Base):
    __tablename__ = "wms_skus"
    __table_args__ = (UniqueConstraint("tenant_id", "sku", name="uq_wms_tenant_sku"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    sku: Mapped[str] = mapped_column(String(120))
    title: Mapped[str] = mapped_column(String(240), default="")
    barcode: Mapped[str] = mapped_column(String(120), default="")
    fnsku: Mapped[str] = mapped_column(String(120), default="")
    client_code: Mapped[str] = mapped_column(String(100), default="")
    location: Mapped[str] = mapped_column(String(120), default="RECEIVING")
    on_hand: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Operation(Base):
    __tablename__ = "wms_operations"
    __table_args__ = (UniqueConstraint("tenant_id", "external_ref", name="uq_wms_event_ref"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    external_ref: Mapped[str] = mapped_column(String(160))
    actor_id: Mapped[str] = mapped_column(ForeignKey("wms_users.id"), index=True)
    employee_no: Mapped[str] = mapped_column(String(80), default="")
    action: Mapped[str] = mapped_column(String(40), index=True)
    sku: Mapped[str] = mapped_column(String(120), default="")
    quantity: Mapped[int] = mapped_column(Integer, default=0)
    error_qty: Mapped[int] = mapped_column(Integer, default=0)
    doc_ref: Mapped[str] = mapped_column(String(160), default="")
    client_code: Mapped[str] = mapped_column(String(100), default="")
    location: Mapped[str] = mapped_column(String(120), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class FlowPool(Base):
    """Unposted cycle-count variance; client book stock changes only on submit."""
    __tablename__ = "wms_flow_pool"
    __table_args__ = (UniqueConstraint("tenant_id", "source_event_id", name="uq_wms_flow_source_event"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    sku_id: Mapped[str] = mapped_column(ForeignKey("wms_skus.id"), index=True)
    sku: Mapped[str] = mapped_column(String(120), index=True)
    client_code: Mapped[str] = mapped_column(String(100), default="", index=True)
    location: Mapped[str] = mapped_column(String(120), default="")
    book_qty: Mapped[int] = mapped_column(Integer)
    counted_qty: Mapped[int] = mapped_column(Integer)
    variance_qty: Mapped[int] = mapped_column(Integer)
    approved_qty: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    source_event_id: Mapped[str] = mapped_column(String(160))
    doc_ref: Mapped[str] = mapped_column(String(160), default="")
    status: Mapped[str] = mapped_column(String(24), default="pending_review", index=True)
    reason: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(ForeignKey("wms_users.id"))
    reviewed_by: Mapped[Optional[str]] = mapped_column(ForeignKey("wms_users.id"), nullable=True)
    submitted_by: Mapped[Optional[str]] = mapped_column(ForeignKey("wms_users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    submitted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class Outbox(Base):
    __tablename__ = "wms_erp_outbox"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    operation_id: Mapped[str] = mapped_column(ForeignKey("wms_operations.id"), unique=True)
    state: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_error: Mapped[str] = mapped_column(Text, default="")
    sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class WorkTask(Base):
    """ERP-issued warehouse work; each deployed instance can serve one partner warehouse."""
    __tablename__ = "wms_work_tasks"
    __table_args__ = (UniqueConstraint("tenant_id", "external_ref", name="uq_wms_task_external_ref"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    external_ref: Mapped[str] = mapped_column(String(160))
    client_code: Mapped[str] = mapped_column(String(100), default="", index=True)
    kind: Mapped[str] = mapped_column(String(40), index=True)  # inbound, outbound, return, transfer, service
    status: Mapped[str] = mapped_column(String(24), default="released", index=True)
    priority: Mapped[int] = mapped_column(Integer, default=50)
    assigned_employee_no: Mapped[str] = mapped_column(String(80), default="")
    payload: Mapped[str] = mapped_column(Text, default="{}")
    due_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class WarehouseLocation(Base):
    """Physical bin master. Pick and reserve zones are intentionally distinct."""
    __tablename__ = "wms_locations"
    __table_args__ = (UniqueConstraint("tenant_id", "code", name="uq_wms_location_code"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    code: Mapped[str] = mapped_column(String(80), index=True)
    name: Mapped[str] = mapped_column(String(160), default="")
    zone_type: Mapped[str] = mapped_column(String(24), index=True)  # receiving, storage, pick, packing, shipping, returns, quarantine, dock
    pick_sequence: Mapped[int] = mapped_column(Integer, default=0)
    priority: Mapped[int] = mapped_column(Integer, default=50)
    capacity_units: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class InventoryLot(Base):
    """Lot/location stock with an explicit reservation balance for FIFO picking."""
    __tablename__ = "wms_inventory_lots"
    __table_args__ = (UniqueConstraint("tenant_id", "sku_id", "location_id", "lot_code", name="uq_wms_lot_location"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    sku_id: Mapped[str] = mapped_column(ForeignKey("wms_skus.id"), index=True)
    location_id: Mapped[str] = mapped_column(ForeignKey("wms_locations.id"), index=True)
    lot_code: Mapped[str] = mapped_column(String(120), index=True)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    quantity: Mapped[int] = mapped_column(Integer, default=0)
    reserved_qty: Mapped[int] = mapped_column(Integer, default=0)
    stock_status: Mapped[str] = mapped_column(String(24), default="available")


class ReplenishmentRule(Base):
    __tablename__ = "wms_replenishment_rules"
    __table_args__ = (UniqueConstraint("tenant_id", "sku_id", name="uq_wms_replenishment_sku"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    sku_id: Mapped[str] = mapped_column(ForeignKey("wms_skus.id"), index=True)
    pick_min: Mapped[int] = mapped_column(Integer, default=0)
    pick_max: Mapped[int] = mapped_column(Integer, default=0)


class OMSOrder(Base):
    __tablename__ = "wms_oms_orders"
    __table_args__ = (UniqueConstraint("tenant_id", "external_ref", name="uq_wms_oms_external_ref"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    external_ref: Mapped[str] = mapped_column(String(160), index=True)
    client_code: Mapped[str] = mapped_column(String(100), index=True)
    channel: Mapped[str] = mapped_column(String(40), default="manual")
    status: Mapped[str] = mapped_column(String(32), default="pending_review", index=True)
    ship_to_name: Mapped[str] = mapped_column(String(160), default="")
    ship_to_country: Mapped[str] = mapped_column(String(2), default="DE")
    tracking_no: Mapped[str] = mapped_column(String(160), default="")
    wave_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class OMSOrderLine(Base):
    __tablename__ = "wms_oms_order_lines"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    order_id: Mapped[str] = mapped_column(ForeignKey("wms_oms_orders.id"), index=True)
    sku_id: Mapped[str] = mapped_column(ForeignKey("wms_skus.id"), index=True)
    sku: Mapped[str] = mapped_column(String(120), index=True)
    quantity: Mapped[int] = mapped_column(Integer)
    picked_qty: Mapped[int] = mapped_column(Integer, default=0)


class OrderServiceProfile(Base):
    """Service and operation codes are warehouse-configurable, not channel aliases."""
    __tablename__ = "wms_order_service_profiles"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    order_id: Mapped[str] = mapped_column(ForeignKey("wms_oms_orders.id"), unique=True, index=True)
    platform_service: Mapped[str] = mapped_column(String(40), default="standard")
    operation_type: Mapped[str] = mapped_column(String(40), default="parcel_outbound")
    fulfillment_mode: Mapped[str] = mapped_column(String(40), default="warehouse")
    service_notes: Mapped[str] = mapped_column(Text, default="")


class ChannelConnector(Base):
    """Tenant-scoped platform connection metadata; credentials are encrypted at rest."""
    __tablename__ = "wms_channel_connectors"
    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_wms_connector_name"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    provider: Mapped[str] = mapped_column(String(60), index=True)
    service_types_json: Mapped[str] = mapped_column(Text, default="[]")
    sync_modes_json: Mapped[str] = mapped_column(Text, default='["pull","push"]')
    credential_ciphertext: Mapped[str] = mapped_column(Text, default="")
    config_json: Mapped[str] = mapped_column(Text, default="{}")
    state: Mapped[str] = mapped_column(String(24), default="configured", index=True)
    last_sync_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ChannelSyncEvent(Base):
    """Immutable-ish connector inbox/outbox record with idempotency per connector."""
    __tablename__ = "wms_channel_sync_events"
    __table_args__ = (UniqueConstraint("tenant_id", "connector_id", "idempotency_key", name="uq_wms_channel_event_key"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    connector_id: Mapped[str] = mapped_column(ForeignKey("wms_channel_connectors.id"), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(160))
    direction: Mapped[str] = mapped_column(String(12), index=True)
    event_type: Mapped[str] = mapped_column(String(40))
    external_ref: Mapped[str] = mapped_column(String(160), default="")
    state: Mapped[str] = mapped_column(String(24), default="accepted", index=True)
    payload_json: Mapped[str] = mapped_column(Text, default="{}")
    error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class ShipmentRecord(Base):
    __tablename__ = "wms_shipments"
    __table_args__ = (UniqueConstraint("tenant_id", "shipment_ref", name="uq_wms_shipment_ref"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("wms_oms_orders.id"), index=True)
    shipment_ref: Mapped[str] = mapped_column(String(160))
    carrier: Mapped[str] = mapped_column(String(60), default="manual")
    carrier_service: Mapped[str] = mapped_column(String(80), default="standard")
    state: Mapped[str] = mapped_column(String(24), default="label_ready", index=True)
    tracking_no: Mapped[str] = mapped_column(String(160), default="")
    label_format: Mapped[str] = mapped_column(String(12), default="zpl")
    label_content: Mapped[str] = mapped_column(Text, default="")
    print_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PrintRecord(Base):
    __tablename__ = "wms_print_records"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    shipment_id: Mapped[str] = mapped_column(ForeignKey("wms_shipments.id"), index=True)
    document_type: Mapped[str] = mapped_column(String(32), default="shipping_label")
    label_format: Mapped[str] = mapped_column(String(12), default="zpl")
    copies: Mapped[int] = mapped_column(Integer, default=1)
    actor_id: Mapped[str] = mapped_column(ForeignKey("wms_users.id"))
    printed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class BillingPrintRecord(Base):
    __tablename__ = "wms_billing_print_records"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    billing_document_id: Mapped[str] = mapped_column(ForeignKey("wms_billing_documents.id"), index=True)
    copies: Mapped[int] = mapped_column(Integer, default=1)
    actor_id: Mapped[str] = mapped_column(ForeignKey("wms_users.id"))
    printed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class BillingDocument(Base):
    __tablename__ = "wms_billing_documents"
    __table_args__ = (UniqueConstraint("tenant_id", "document_no", name="uq_wms_billing_doc_no"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("wms_oms_orders.id"), index=True)
    document_no: Mapped[str] = mapped_column(String(100))
    currency: Mapped[str] = mapped_column(String(3), default="EUR")
    subtotal_minor: Mapped[int] = mapped_column(BigInteger, default=0)
    tax_minor: Mapped[int] = mapped_column(BigInteger, default=0)
    total_minor: Mapped[int] = mapped_column(BigInteger, default=0)
    lines_json: Mapped[str] = mapped_column(Text, default="[]")
    state: Mapped[str] = mapped_column(String(20), default="draft", index=True)
    issued_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PickWave(Base):
    __tablename__ = "wms_pick_waves"
    __table_args__ = (UniqueConstraint("tenant_id", "wave_no", name="uq_wms_wave_no"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    wave_no: Mapped[str] = mapped_column(String(80), index=True)
    status: Mapped[str] = mapped_column(String(24), default="released", index=True)
    route_json: Mapped[str] = mapped_column(Text, default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PickAllocation(Base):
    __tablename__ = "wms_pick_allocations"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    wave_id: Mapped[str] = mapped_column(ForeignKey("wms_pick_waves.id"), index=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("wms_oms_orders.id"), index=True)
    order_line_id: Mapped[str] = mapped_column(ForeignKey("wms_oms_order_lines.id"), index=True)
    lot_id: Mapped[str] = mapped_column(ForeignKey("wms_inventory_lots.id"), index=True)
    location_id: Mapped[str] = mapped_column(ForeignKey("wms_locations.id"), index=True)
    quantity: Mapped[int] = mapped_column(Integer)
    picked_qty: Mapped[int] = mapped_column(Integer, default=0)


class Inbound(BaseModel):
    tenant_slug: str = Field(min_length=2, max_length=80)
    username: str
    password: str


class ScanIn(BaseModel):
    event_id: str = Field(min_length=4, max_length=160)
    action: str
    sku: str = ""
    quantity: int = 0
    error_qty: int = Field(default=0, ge=0)
    doc_ref: str = ""
    client_code: str = ""
    location: str = ""
    from_location: str = ""
    lot_code: str = ""
    notes: str = ""

    @field_validator("action")
    @classmethod
    def action_supported(cls, value: str) -> str:
        allowed = {"receipt", "putaway", "count", "count_adjust", "pick", "pack", "ship", "return", "transfer", "dock_in", "dock_out", "vehicle_checkin", "vehicle_dispatch", "exception"}
        if value not in allowed:
            raise ValueError("Unsupported warehouse action")
        return value


class SKUIn(BaseModel):
    sku: str = Field(min_length=1, max_length=120)
    title: str = ""
    barcode: str = ""
    fnsku: str = ""
    client_code: str = ""
    location: str = "RECEIVING"


class UserIn(BaseModel):
    username: str = Field(min_length=3, max_length=100)
    display_name: str
    password: str = Field(min_length=12, max_length=200)
    role: str
    employee_no: str = ""
    client_code: str = ""


class IntegrationIn(BaseModel):
    api_key: str = Field(min_length=20, max_length=500)
    warehouse_code: str = Field(min_length=1, max_length=80)
    client_code: str = ""


class TaskIn(BaseModel):
    external_ref: str = Field(min_length=1, max_length=160)
    client_code: str = Field(default="", max_length=100)
    kind: str
    priority: int = Field(default=50, ge=1, le=100)
    payload: dict[str, Any] = Field(default_factory=dict)
    due_at: Optional[datetime] = None

    @field_validator("kind")
    @classmethod
    def task_kind_supported(cls, value: str) -> str:
        allowed = {"inbound", "outbound", "return", "transfer", "service"}
        if value not in allowed:
            raise ValueError("kind must be inbound, outbound, return, transfer, or service")
        return value


class TaskTransitionIn(BaseModel):
    status: str
    note: str = Field(default="", max_length=2000)


class LocationIn(BaseModel):
    code: str = Field(min_length=1, max_length=80)
    name: str = Field(default="", max_length=160)
    zone_type: str
    pick_sequence: int = Field(default=0, ge=0)
    priority: int = Field(default=50, ge=1, le=100)
    capacity_units: int = Field(default=0, ge=0)
    active: bool = True

    @field_validator("zone_type")
    @classmethod
    def valid_zone_type(cls, value: str) -> str:
        allowed = {"receiving", "storage", "pick", "packing", "shipping", "returns", "quarantine", "dock"}
        if value not in allowed:
            raise ValueError("Unsupported warehouse zone type")
        return value


class LotIn(BaseModel):
    sku: str = Field(min_length=1, max_length=120)
    location_code: str = Field(min_length=1, max_length=80)
    lot_code: str = Field(min_length=1, max_length=120)
    quantity: int = Field(gt=0)
    received_at: Optional[datetime] = None
    stock_status: str = "available"

    @field_validator("stock_status")
    @classmethod
    def valid_stock_status(cls, value: str) -> str:
        if value not in {"available", "hold", "damaged"}:
            raise ValueError("stock_status must be available, hold, or damaged")
        return value


class ReplenishmentRuleIn(BaseModel):
    sku: str
    pick_min: int = Field(ge=0)
    pick_max: int = Field(gt=0)


class OMSLineIn(BaseModel):
    sku: str = Field(min_length=1, max_length=120)
    quantity: int = Field(gt=0)


class OMSOrderIn(BaseModel):
    external_ref: str = Field(min_length=1, max_length=160)
    client_code: str = Field(min_length=1, max_length=100)
    channel: str = "manual"
    ship_to_name: str = ""
    ship_to_country: str = Field(default="DE", min_length=2, max_length=2)
    platform_service: str = Field(default="standard", max_length=40)
    operation_type: str = Field(default="parcel_outbound", max_length=40)
    fulfillment_mode: str = Field(default="warehouse", max_length=40)
    service_notes: str = Field(default="", max_length=1000)
    lines: list[OMSLineIn] = Field(min_length=1, max_length=100)


class ConnectorIn(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    provider: str = Field(min_length=2, max_length=60)
    service_types: list[str] = Field(default_factory=list, max_length=40)
    sync_modes: list[str] = Field(default_factory=lambda: ["pull", "push"])
    credential: str = Field(default="", max_length=4000)
    config: dict[str, Any] = Field(default_factory=dict)

    @field_validator("sync_modes")
    @classmethod
    def supported_sync_modes(cls, value: list[str]) -> list[str]:
        if not value or any(x not in {"pull", "push", "webhook"} for x in value):
            raise ValueError("sync_modes supports pull, push, and webhook")
        return sorted(set(value))

    @field_validator("config")
    @classmethod
    def config_has_no_secrets(cls, value: dict[str, Any]) -> dict[str, Any]:
        blocked = ("secret", "password", "token", "api_key", "authorization")
        if any(any(fragment in key.lower() for fragment in blocked) for key in value):
            raise ValueError("Put credentials in the encrypted credential field, not config")
        return value


class ChannelInboundOrderIn(OMSOrderIn):
    idempotency_key: str = Field(min_length=4, max_length=160)


class ShipmentIn(BaseModel):
    shipment_ref: str = Field(min_length=1, max_length=160)
    carrier: str = Field(default="manual", max_length=60)
    carrier_service: str = Field(default="standard", max_length=80)
    tracking_no: str = Field(default="", max_length=160)
    label_format: str = Field(default="zpl", max_length=12)
    label_content: str = Field(default="", max_length=250000)

    @field_validator("label_format")
    @classmethod
    def supported_label_format(cls, value: str) -> str:
        if value.lower() not in {"zpl", "pdf", "png", "epl", "html"}:
            raise ValueError("label_format must be zpl, pdf, png, epl, or html")
        return value.lower()


class PrintIn(BaseModel):
    copies: int = Field(default=1, ge=1, le=20)


class InvoiceLineIn(BaseModel):
    description: str = Field(min_length=1, max_length=200)
    quantity: int = Field(gt=0, le=1000000)
    unit_price_minor: int = Field(ge=0, le=100000000)
    tax_rate_bps: int = Field(default=0, ge=0, le=10000)


class InvoiceIn(BaseModel):
    document_no: str = Field(min_length=1, max_length=100)
    currency: str = Field(default="EUR", min_length=3, max_length=3)
    lines: list[InvoiceLineIn] = Field(min_length=1, max_length=100)


class WaveIn(BaseModel):
    order_ids: list[str] = Field(min_length=1, max_length=500)
    wave_no: str = Field(default="", max_length=80)


class PickIn(BaseModel):
    allocation_id: str
    quantity: int = Field(gt=0)


class ShipOrderIn(BaseModel):
    tracking_no: str = Field(default="", max_length=160)


class FlowReviewIn(BaseModel):
    decision: str
    approved_qty: Optional[int] = None
    note: str = Field(default="", max_length=2000)

    @field_validator("decision")
    @classmethod
    def decision_supported(cls, value: str) -> str:
        if value not in {"approve", "reject"}:
            raise ValueError("decision must be approve or reject")
        return value


SERVICE_DEFAULTS = {
    "FBA": ("fba_inbound_prep", "warehouse_to_marketplace"),
    "FBC": ("external_fulfillment_order", "marketplace_fulfilled"),
    "FBE": ("external_fulfillment_order", "marketplace_fulfilled"),
    "MCF": ("mcf_fulfillment_request", "marketplace_fulfilled"),
    "VC": ("vendor_purchase_order", "vendor_direct"),
    "MSF": ("msf_last_mile_order", "partner_warehouse"),
    "VFLEX": ("seller_flex_order", "partner_warehouse"),
    "快转": ("cross_dock_transfer", "warehouse"),
}


def resolve_service_profile(service: str, operation: str, mode: str, notes: str = "") -> tuple[str, str, str]:
    """Apply conservative defaults while allowing a partner's explicit mapping to override them."""
    key = service.strip().upper()
    default_operation, default_mode = SERVICE_DEFAULTS.get(key, (operation, mode))
    if operation == "parcel_outbound" and mode == "warehouse" and key in SERVICE_DEFAULTS:
        return default_operation, default_mode, notes
    return operation, mode, notes


def db_session():
    with SessionLocal() as db:
        yield db


def encrypt_key(value: str) -> str:
    if not FERNET_KEY:
        raise HTTPException(503, "WMS_ENCRYPTION_KEY is not configured")
    return Fernet(FERNET_KEY.encode()).encrypt(value.encode()).decode()


def decrypt_key(value: str) -> str:
    if not value:
        return ""
    try:
        return Fernet(FERNET_KEY.encode()).decrypt(value.encode()).decode()
    except (InvalidToken, ValueError):
        raise RuntimeError("ERP API key cannot be decrypted; check WMS_ENCRYPTION_KEY")


def make_token(user: User) -> str:
    if not JWT_SECRET:
        raise HTTPException(503, "WMS_JWT_SECRET is not configured")
    now = utcnow()
    return jwt.encode({"sub": user.id, "tenant": user.tenant_id, "role": user.role,
                       "iat": now, "exp": now + timedelta(hours=10)}, JWT_SECRET, algorithm="HS256")


def current_user(authorization: str | None = Header(default=None), db: Session = Depends(db_session)):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Sign in required", headers={"WWW-Authenticate": "Bearer"})
    try:
        payload = jwt.decode(authorization[7:], JWT_SECRET, algorithms=["HS256"])
    except (jwt.PyJWTError, Exception):
        raise HTTPException(401, "Invalid or expired session")
    user = db.get(User, payload.get("sub"))
    if not user or not user.active or user.tenant_id != payload.get("tenant"):
        raise HTTPException(401, "Session is no longer valid")
    return user


def tenant_query(db: Session, model, user: User):
    return db.scalars(select(model).where(model.tenant_id == user.tenant_id))


def require_roles(*roles: str):
    def check(user: User = Depends(current_user)):
        if user.role not in roles:
            raise HTTPException(403, "This action is not available for your role")
        return user
    return check


async def flush_outbox_once() -> None:
    if not ERP_INGEST_URL:
        return
    with SessionLocal() as db:
        due = db.scalars(select(Outbox).where(Outbox.state == "pending", Outbox.next_attempt_at <= utcnow()).order_by(Outbox.next_attempt_at).limit(30)).all()
        for item in due:
            tenant = db.get(Tenant, item.tenant_id)
            op = db.get(Operation, item.operation_id)
            if not tenant or not op or not tenant.erp_key_ciphertext:
                item.state = "blocked"
                item.last_error = "ERP connection is not configured for this warehouse"
                db.commit()
                continue
            try:
                api_key = decrypt_key(tenant.erp_key_ciphertext)
                data = {"records": [{"external_ref": f"wms:{tenant.slug}:{op.external_ref}",
                    "emp_no": op.employee_no, "operator": op.employee_no or op.actor_id,
                    "work_date": op.occurred_at.date().isoformat(), "op": op.action,
                    "qty": op.quantity if op.action == "count_adjust" else abs(op.quantity), "error_qty": op.error_qty, "hours": 0,
                    "warehouse_code": tenant.erp_warehouse_code,
                    "client": op.client_code or tenant.erp_client_code,
                    "ref_no": op.doc_ref, "notes": f"WMS event {op.id}; SKU={op.sku}; location={op.location}; {op.notes}"}]}
                async with httpx.AsyncClient(timeout=15) as client:
                    response = await client.post(ERP_INGEST_URL, json=data, headers={"X-API-Key": api_key})
                if response.status_code < 300:
                    item.state, item.sent_at, item.last_error = "sent", utcnow(), ""
                elif response.status_code in (401, 403, 422):
                    item.state, item.last_error = "blocked", f"ERP rejected event ({response.status_code}): {response.text[:400]}"
                else:
                    raise RuntimeError(f"ERP responded {response.status_code}: {response.text[:400]}")
            except Exception as exc:
                item.attempts += 1
                item.last_error = str(exc)[:1000]
                item.next_attempt_at = utcnow() + timedelta(seconds=min(3600, 15 * (2 ** min(item.attempts, 8))))
            db.commit()


async def outbox_loop():
    while True:
        await flush_outbox_once()
        await asyncio.sleep(5)


@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(engine)
    task = asyncio.create_task(outbox_loop())
    yield
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


app = FastAPI(title="Segen WMS", version="0.1.0", lifespan=lifespan,
              description="Independent multi-tenant warehouse management with an ERP event connector.")
app.mount("/static", StaticFiles(directory="static"), name="static")


@app.get("/", include_in_schema=False)
def ui():
    return FileResponse("static/index.html")


@app.get("/healthz")
def health():
    return {"status": "ok", "service": "standalone-wms"}


@app.get("/api/v1/instance")
def instance_info():
    return {"service": "standalone-wms", "tenant_slug": WMS_INSTANCE_SLUG or ""}


@app.post("/api/v1/auth/login")
def login(body: Inbound, db: Session = Depends(db_session)):
    requested_slug = body.tenant_slug.strip().lower()
    if WMS_INSTANCE_SLUG and requested_slug != WMS_INSTANCE_SLUG:
        raise HTTPException(401, "This WMS instance is assigned to another warehouse")
    tenant = db.scalar(select(Tenant).where(Tenant.slug == requested_slug))
    users = db.scalars(select(User).where(User.username == body.username, User.active.is_(True), User.tenant_id == (tenant.id if tenant else ""))).all()
    user = next((u for u in users if pwd.verify(body.password, u.password_hash)), None)
    if not user:
        raise HTTPException(401, "Username or password is incorrect")
    return {"access_token": make_token(user), "token_type": "bearer", "user": {"username": user.username, "display_name": user.display_name, "role": user.role, "tenant": db.get(Tenant, user.tenant_id).name}}


@app.get("/api/v1/me")
def me(user: User = Depends(current_user), db: Session = Depends(db_session)):
    return {"id": user.id, "username": user.username, "display_name": user.display_name, "role": user.role, "employee_no": user.employee_no, "tenant": db.get(Tenant, user.tenant_id).name}


@app.get("/api/v1/dashboard")
def dashboard(user: User = Depends(current_user), db: Session = Depends(db_session)):
    sku_query = select(SKU).where(SKU.tenant_id == user.tenant_id)
    event_query = select(Operation).where(Operation.tenant_id == user.tenant_id)
    if user.role == "client":
        sku_query = sku_query.where(SKU.client_code == user.client_code)
        event_query = event_query.where(Operation.client_code == user.client_code)
    elif user.role == "worker":
        event_query = event_query.where(Operation.actor_id == user.id)
    skus = db.scalars(sku_query).all()
    events = db.scalars(event_query).all()
    pending = 0 if user.role == "client" else len(db.scalars(select(Outbox).where(Outbox.tenant_id == user.tenant_id, Outbox.state == "pending")).all())
    return {"sku_count": len(skus), "units_on_hand": sum(s.on_hand for s in skus), "today_scans": sum(e.occurred_at.date() == utcnow().date() for e in events), "pending_erp_sync": pending, "recent": [{"id": e.id, "action": e.action, "sku": e.sku, "quantity": e.quantity, "ref": e.doc_ref, "occurred_at": e.occurred_at.isoformat()} for e in sorted(events, key=lambda x: x.occurred_at, reverse=True)[:8]]}


@app.get("/api/v1/inventory")
def inventory(q: str = "", user: User = Depends(current_user), db: Session = Depends(db_session)):
    statement = select(SKU).where(SKU.tenant_id == user.tenant_id)
    if user.role == "client":
        statement = statement.where(SKU.client_code == user.client_code)
    if q:
        pattern = f"%{q}%"
        statement = statement.where((SKU.sku.ilike(pattern)) | (SKU.title.ilike(pattern)) | (SKU.barcode.ilike(pattern)) | (SKU.fnsku.ilike(pattern)))
    return [{"id": x.id, "sku": x.sku, "title": x.title, "barcode": x.barcode, "fnsku": x.fnsku, "client_code": x.client_code, "location": x.location, "on_hand": x.on_hand} for x in db.scalars(statement.order_by(SKU.sku))]


@app.post("/api/v1/inventory", status_code=201)
def create_sku(body: SKUIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    sku = SKU(tenant_id=user.tenant_id, **body.model_dump())
    db.add(sku)
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise HTTPException(409, "SKU already exists in this warehouse")
    return {"id": sku.id, "sku": sku.sku, "on_hand": sku.on_hand}


@app.get("/api/v1/clients")
def clients(user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    return sorted({s.client_code for s in tenant_query(db, SKU, user).all() if s.client_code})


def flow_pool_dict(item: FlowPool) -> dict[str, Any]:
    return {"id": item.id, "sku": item.sku, "client_code": item.client_code,
            "location": item.location, "book_qty": item.book_qty,
            "counted_qty": item.counted_qty, "variance_qty": item.variance_qty,
            "approved_qty": item.approved_qty, "status": item.status,
            "source_event_id": item.source_event_id, "doc_ref": item.doc_ref,
            "reason": item.reason, "created_at": item.created_at.isoformat(),
            "reviewed_at": item.reviewed_at.isoformat() if item.reviewed_at else None,
            "submitted_at": item.submitted_at.isoformat() if item.submitted_at else None}


@app.get("/api/v1/flow-pool")
def list_flow_pool(status_filter: str = Query(default="", alias="status"),
                   user: User = Depends(require_roles("admin", "client")),
                   db: Session = Depends(db_session)):
    statement = select(FlowPool).where(FlowPool.tenant_id == user.tenant_id)
    if user.role == "client":
        statement = statement.where(FlowPool.client_code == user.client_code)
    if status_filter:
        statement = statement.where(FlowPool.status == status_filter)
    rows = db.scalars(statement.order_by(FlowPool.created_at.desc()).limit(500)).all()
    return [flow_pool_dict(row) for row in rows]


@app.post("/api/v1/flow-pool/{flow_id}/review")
def review_flow_pool(flow_id: str, body: FlowReviewIn,
                     user: User = Depends(require_roles("admin")),
                     db: Session = Depends(db_session)):
    item = db.scalar(select(FlowPool).where(FlowPool.id == flow_id,
                                           FlowPool.tenant_id == user.tenant_id))
    if not item:
        raise HTTPException(404, "Flow-pool item not found")
    if item.status != "pending_review":
        raise HTTPException(409, "Only pending discrepancies can be reviewed")
    if body.decision == "reject":
        item.status = "rejected"
        item.reason = body.note.strip() or "Discrepancy rejected after review"
    else:
        approved_qty = item.variance_qty if body.approved_qty is None else body.approved_qty
        if approved_qty == 0:
            raise HTTPException(422, "An approved adjustment cannot be zero; reject it if no change is needed")
        if approved_qty != item.variance_qty and not body.note.strip():
            raise HTTPException(422, "A reason is required when changing the counted variance")
        item.approved_qty = approved_qty
        item.reason = body.note.strip() or "Count variance verified"
        item.status = "ready_to_submit"
    item.reviewed_by = user.id
    item.reviewed_at = utcnow()
    db.commit()
    db.refresh(item)
    return flow_pool_dict(item)


@app.post("/api/v1/flow-pool/{flow_id}/submit")
def submit_flow_pool(flow_id: str, user: User = Depends(require_roles("admin")),
                     db: Session = Depends(db_session)):
    item = db.scalar(select(FlowPool).where(FlowPool.id == flow_id,
                                           FlowPool.tenant_id == user.tenant_id))
    if not item:
        raise HTTPException(404, "Flow-pool item not found")
    if item.status != "ready_to_submit" or item.approved_qty is None:
        raise HTTPException(409, "Review and confirm this discrepancy before submitting")
    delta = item.approved_qty
    update_result = db.execute(update(SKU).where(
        SKU.id == item.sku_id, SKU.tenant_id == user.tenant_id,
        SKU.on_hand + delta >= 0
    ).values(on_hand=SKU.on_hand + delta, updated_at=utcnow())
      .execution_options(synchronize_session=False))
    if update_result.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "Adjustment would make client stock negative or SKU no longer exists")
    event = Operation(tenant_id=user.tenant_id,
        external_ref=f"flow-submit:{item.id}", actor_id=user.id,
        employee_no=user.employee_no, action="count_adjust", sku=item.sku,
        quantity=delta, doc_ref=item.doc_ref or item.id, client_code=item.client_code,
        location=item.location, notes=f"Submitted count variance {item.source_event_id}; {item.reason}")
    db.add(event)
    item.status = "submitted"
    item.submitted_by = user.id
    item.submitted_at = utcnow()
    db.flush()
    db.add(Outbox(tenant_id=user.tenant_id, operation_id=event.id))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "This discrepancy was already submitted")
    db.refresh(item)
    return {**flow_pool_dict(item), "inventory_delta": delta}


def task_dict(task: WorkTask) -> dict[str, Any]:
    try:
        payload = json.loads(task.payload or "{}")
    except json.JSONDecodeError:
        payload = {}
    return {"id": task.id, "external_ref": task.external_ref, "client_code": task.client_code,
            "kind": task.kind, "status": task.status, "priority": task.priority,
            "assigned_employee_no": task.assigned_employee_no, "payload": payload,
            "due_at": task.due_at.isoformat() if task.due_at else None,
            "created_at": task.created_at.isoformat(), "updated_at": task.updated_at.isoformat()}


@app.post("/api/v1/integrations/erp/tasks", status_code=201)
def create_erp_task(body: TaskIn, x_api_key: str | None = Header(default=None),
                    x_wms_tenant: str | None = Header(default=None), db: Session = Depends(db_session)):
    """Accept an idempotent task from ERP into this warehouse's work queue."""
    if not x_api_key or not x_wms_tenant:
        raise HTTPException(401, "Warehouse API credentials required")
    slug = x_wms_tenant.strip().lower()
    if WMS_INSTANCE_SLUG and slug != WMS_INSTANCE_SLUG:
        raise HTTPException(403, "Tenant does not match this WMS instance")
    tenant = db.scalar(select(Tenant).where(Tenant.slug == slug))
    if not tenant or not tenant.erp_key_ciphertext:
        raise HTTPException(401, "Warehouse integration is not configured")
    expected = decrypt_key(tenant.erp_key_ciphertext)
    if not hmac.compare_digest(expected, x_api_key):
        raise HTTPException(401, "Invalid warehouse API key")
    existing = db.scalar(select(WorkTask).where(WorkTask.tenant_id == tenant.id,
                                               WorkTask.external_ref == body.external_ref))
    if existing:
        return {**task_dict(existing), "duplicate": True}
    task = WorkTask(tenant_id=tenant.id, external_ref=body.external_ref,
                    client_code=body.client_code, kind=body.kind, priority=body.priority,
                    payload=json.dumps(body.payload, ensure_ascii=False), due_at=body.due_at)
    db.add(task)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.scalar(select(WorkTask).where(WorkTask.tenant_id == tenant.id,
                                                   WorkTask.external_ref == body.external_ref))
        if existing:
            return {**task_dict(existing), "duplicate": True}
        raise
    db.refresh(task)
    return {**task_dict(task), "duplicate": False}


@app.get("/api/v1/tasks")
def list_tasks(status_filter: str = Query(default="", alias="status"),
               user: User = Depends(current_user), db: Session = Depends(db_session)):
    statement = select(WorkTask).where(WorkTask.tenant_id == user.tenant_id)
    if user.role == "client":
        statement = statement.where(WorkTask.client_code == user.client_code)
    elif user.role == "worker":
        statement = statement.where((WorkTask.assigned_employee_no == "") |
                                   (WorkTask.assigned_employee_no == user.employee_no))
    if status_filter:
        statement = statement.where(WorkTask.status == status_filter)
    rows = db.scalars(statement.order_by(WorkTask.priority.asc(), WorkTask.created_at.asc()).limit(500)).all()
    return [task_dict(row) for row in rows]


@app.post("/api/v1/tasks/{task_id}/transition")
def transition_task(task_id: str, body: TaskTransitionIn,
                    user: User = Depends(require_roles("admin", "worker")),
                    db: Session = Depends(db_session)):
    task = db.scalar(select(WorkTask).where(WorkTask.id == task_id, WorkTask.tenant_id == user.tenant_id))
    if not task:
        raise HTTPException(404, "Task not found")
    if user.role == "worker" and task.assigned_employee_no and task.assigned_employee_no != user.employee_no:
        raise HTTPException(403, "Task is assigned to another worker")
    transitions = {"released": {"accepted", "cancelled"}, "accepted": {"in_progress", "cancelled"},
                   "in_progress": {"completed", "exception"}, "exception": {"in_progress", "cancelled"}}
    if body.status not in transitions.get(task.status, set()):
        raise HTTPException(409, f"Transition {task.status} → {body.status} is not allowed")
    if body.status == "accepted" and user.role == "worker":
        task.assigned_employee_no = user.employee_no
    task.status = body.status
    task.updated_at = utcnow()
    action = {"accepted": "task_accept", "in_progress": "task_start", "completed": "task_complete",
              "exception": "task_exception", "cancelled": "task_cancel"}[body.status]
    event = Operation(tenant_id=user.tenant_id, external_ref=f"task:{task.external_ref}:{uuid.uuid4()}",
        actor_id=user.id, employee_no=user.employee_no, action=action, doc_ref=task.external_ref,
        client_code=task.client_code, notes=body.note[:2000])
    db.add(event)
    db.flush()
    db.add(Outbox(tenant_id=user.tenant_id, operation_id=event.id))
    db.commit()
    db.refresh(task)
    return task_dict(task)


@app.post("/api/v1/scans", status_code=201)
def scan(body: ScanIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    prior = db.scalar(select(Operation).where(Operation.tenant_id == user.tenant_id, Operation.external_ref == body.event_id))
    if prior:
        return {"id": prior.id, "duplicate": True, "inventory_delta": 0}
    if body.quantity < 0 and body.action not in {"count_adjust"}:
        raise HTTPException(422, "Use count adjustment for negative quantity")
    if body.action in {"receipt", "return", "ship", "count_adjust"} and body.quantity == 0:
        raise HTTPException(422, "Inventory-changing events require a non-zero quantity")
    if body.action in {"dock_in", "dock_out"} and not body.location.strip():
        raise HTTPException(422, "Dock events require a dock/location code")
    if body.action in {"dock_in", "dock_out", "vehicle_checkin", "vehicle_dispatch"} and not body.doc_ref.strip():
        raise HTTPException(422, "Vehicle/dock events require a vehicle or reference number")
    if body.action in {"receipt", "putaway", "count", "count_adjust", "pick", "pack", "ship", "return", "transfer"} and not body.sku.strip():
        raise HTTPException(422, "This operation requires a scanned SKU/barcode/FNSKU")
    if body.action in {"putaway", "transfer"} and not body.location.strip():
        raise HTTPException(422, "Putaway/transfer requires the destination location")
    if body.action in {"pick", "pack", "transfer"} and body.quantity <= 0:
        raise HTTPException(422, "This operation requires a positive quantity")
    if body.action == "count" and body.quantity < 0:
        raise HTTPException(422, "A physical count cannot be negative")
    sku = None
    if body.sku:
        matches = db.scalars(select(SKU).where(SKU.tenant_id == user.tenant_id,
            (SKU.sku == body.sku) | (SKU.barcode == body.sku) | (SKU.fnsku == body.sku))).all()
        if len(matches) > 1:
            raise HTTPException(409, "Scanned code matches more than one SKU; ask an admin to resolve duplicate barcodes")
        sku = matches[0] if matches else None
        if not sku:
            raise HTTPException(404, "SKU not found in this warehouse")
        if body.client_code and sku.client_code and body.client_code != sku.client_code:
            raise HTTPException(403, "Client code does not match this SKU")
    count_value = body.quantity if body.action == "count" else sku.on_hand + body.quantity if sku and body.action == "count_adjust" else None
    variance = count_value - sku.on_hand if sku and count_value is not None else 0
    if body.action == "count_adjust" and count_value is not None and count_value < 0:
        raise HTTPException(422, "The proposed physical count cannot be negative")
    # A scan records the physical observation only. The client book balance is
    # adjusted later through the reviewed and submitted flow-pool item.
    event_action = "count" if body.action == "count_adjust" else body.action
    event_quantity = count_value if body.action == "count_adjust" and count_value is not None else body.quantity
    delta = body.quantity if body.action in {"receipt", "return"} else -body.quantity if body.action == "ship" else 0
    tracked_lots = bool(sku and db.scalar(select(InventoryLot.id).where(
        InventoryLot.tenant_id == user.tenant_id, InventoryLot.sku_id == sku.id).limit(1)))
    movement_location = body.location.strip()
    if sku and body.action in {"receipt", "return"}:
        default_code = "RCV-01" if body.action == "receipt" else "RET-01"
        if not movement_location:
            movement_location = default_code if db.scalar(select(WarehouseLocation.id).where(
                WarehouseLocation.tenant_id == user.tenant_id, WarehouseLocation.code == default_code)) else sku.location
        target_loc = db.scalar(select(WarehouseLocation).where(WarehouseLocation.tenant_id == user.tenant_id,
            WarehouseLocation.code == movement_location, WarehouseLocation.active.is_(True)))
        if target_loc and target_loc.zone_type in {"receiving", "returns", "storage", "pick", "quarantine"}:
            lot_code = body.lot_code.strip()[:120] or body.doc_ref.strip()[:120] or body.event_id[:120]
            lot = db.scalar(select(InventoryLot).where(InventoryLot.tenant_id == user.tenant_id,
                InventoryLot.sku_id == sku.id, InventoryLot.location_id == target_loc.id,
                InventoryLot.lot_code == lot_code))
            if lot:
                lot.quantity += body.quantity
            else:
                db.add(InventoryLot(tenant_id=user.tenant_id, sku_id=sku.id, location_id=target_loc.id,
                    lot_code=lot_code, quantity=body.quantity))
            tracked_lots = True
            movement_location = target_loc.code
    if sku and body.action in {"putaway", "transfer"} and tracked_lots:
        source_loc = db.scalar(select(WarehouseLocation).where(WarehouseLocation.tenant_id == user.tenant_id,
            WarehouseLocation.code == body.from_location.strip(), WarehouseLocation.active.is_(True))) if body.from_location.strip() else None
        target_loc = db.scalar(select(WarehouseLocation).where(WarehouseLocation.tenant_id == user.tenant_id,
            WarehouseLocation.code == movement_location, WarehouseLocation.active.is_(True)))
        if not source_loc or not target_loc or source_loc.id == target_loc.id:
            raise HTTPException(422, "Tracked stock movement requires different active source and target locations")
        if source_loc.zone_type not in {"receiving", "storage", "pick", "returns", "quarantine"} or target_loc.zone_type not in {"storage", "pick", "returns", "quarantine"}:
            raise HTTPException(422, "Stock movement source/target must be physical stock locations")
        if target_loc.capacity_units:
            occupied = sum(x.quantity for x in db.scalars(select(InventoryLot).where(
                InventoryLot.tenant_id == user.tenant_id, InventoryLot.location_id == target_loc.id)))
            if occupied + body.quantity > target_loc.capacity_units:
                raise HTTPException(409, "Target location capacity would be exceeded")
        source_lots = db.scalars(select(InventoryLot).where(InventoryLot.tenant_id == user.tenant_id,
            InventoryLot.sku_id == sku.id, InventoryLot.location_id == source_loc.id,
            InventoryLot.stock_status == "available", InventoryLot.quantity > InventoryLot.reserved_qty
        ).order_by(InventoryLot.received_at, InventoryLot.lot_code).with_for_update()).all()
        if sum(x.quantity - x.reserved_qty for x in source_lots) < body.quantity:
            raise HTTPException(409, "Insufficient unreserved stock at the source location")
        remaining = body.quantity
        for source_lot in source_lots:
            moved_qty = min(remaining, source_lot.quantity - source_lot.reserved_qty)
            if moved_qty <= 0:
                continue
            source_lot.quantity -= moved_qty
            dest_lot = db.scalar(select(InventoryLot).where(InventoryLot.tenant_id == user.tenant_id,
                InventoryLot.sku_id == sku.id, InventoryLot.location_id == target_loc.id,
                InventoryLot.lot_code == source_lot.lot_code))
            if dest_lot:
                dest_lot.quantity += moved_qty
            else:
                db.add(InventoryLot(tenant_id=user.tenant_id, sku_id=sku.id, location_id=target_loc.id,
                    lot_code=source_lot.lot_code, received_at=source_lot.received_at,
                    quantity=moved_qty, stock_status=source_lot.stock_status))
            remaining -= moved_qty
            if remaining == 0:
                break
        movement_location = target_loc.code
    if sku and body.action == "ship" and tracked_lots:
        pick_locations = db.scalars(select(WarehouseLocation).where(WarehouseLocation.tenant_id == user.tenant_id,
            WarehouseLocation.zone_type == "pick", WarehouseLocation.active.is_(True))).all()
        pick_ids = [x.id for x in pick_locations]
        pick_lots = db.scalars(select(InventoryLot).where(InventoryLot.tenant_id == user.tenant_id,
            InventoryLot.sku_id == sku.id, InventoryLot.location_id.in_(pick_ids or ["other"]),
            InventoryLot.stock_status == "available", InventoryLot.quantity > InventoryLot.reserved_qty
        ).order_by(InventoryLot.received_at, InventoryLot.lot_code).with_for_update()).all()
        if sum(x.quantity - x.reserved_qty for x in pick_lots) < body.quantity:
            raise HTTPException(409, "Shipment requires sufficient unreserved stock in the pick zone")
        remaining = body.quantity
        for lot in pick_lots:
            used = min(remaining, lot.quantity - lot.reserved_qty)
            lot.quantity -= used
            remaining -= used
            if not remaining:
                break
    event = Operation(tenant_id=user.tenant_id, external_ref=body.event_id, actor_id=user.id,
        employee_no=user.employee_no, action=event_action, sku=sku.sku if sku else "", quantity=event_quantity,
        error_qty=body.error_qty, doc_ref=body.doc_ref[:160], client_code=body.client_code or (sku.client_code if sku else ""),
        location=movement_location or (sku.location if sku else ""), notes=body.notes[:2000])
    flow_item = None
    if body.action in {"count", "count_adjust"} and sku:
        event.notes = (event.notes + f"; book={sku.on_hand}; counted={count_value}; variance={variance}; client balance unchanged pending flow-pool submission").strip("; ")
        if variance:
            flow_item = FlowPool(tenant_id=user.tenant_id, sku_id=sku.id, sku=sku.sku,
                client_code=sku.client_code or body.client_code, location=body.location or sku.location,
                book_qty=sku.on_hand, counted_qty=count_value, variance_qty=variance,
                source_event_id=body.event_id, doc_ref=body.doc_ref[:160], created_by=user.id,
                reason=body.notes[:2000])
            db.add(flow_item)
    db.add(event)
    location_change = sku and body.action in {"putaway", "transfer"} and body.location.strip()
    if sku and (delta or location_change):
        values = {"on_hand": SKU.on_hand + delta, "updated_at": utcnow()}
        if location_change:
            values["location"] = body.location.strip()[:120]
        result = db.execute(update(SKU).where(SKU.id == sku.id, SKU.tenant_id == user.tenant_id,
            SKU.on_hand + delta >= 0).values(**values).execution_options(synchronize_session=False))
        if result.rowcount != 1:
            db.rollback()
            raise HTTPException(409, "Insufficient stock; negative inventory is blocked")
    db.flush()
    db.add(Outbox(tenant_id=user.tenant_id, operation_id=event.id))
    event_id = event.id
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        prior = db.scalar(select(Operation).where(Operation.tenant_id == user.tenant_id, Operation.external_ref == body.event_id))
        if prior:
            return {"id": prior.id, "duplicate": True, "inventory_delta": 0}
        raise
    if sku:
        db.refresh(sku)
    return {"id": event_id, "duplicate": False, "inventory_delta": delta,
            "on_hand": sku.on_hand if sku else None,
            "pending_variance": variance,
            "flow_pool_id": flow_item.id if flow_item else None,
            "flow_pool_status": flow_item.status if flow_item else None}


@app.get("/api/v1/operations")
def operations(limit: int = Query(100, ge=1, le=500), user: User = Depends(current_user), db: Session = Depends(db_session)):
    statement = select(Operation).where(Operation.tenant_id == user.tenant_id)
    if user.role == "client":
        statement = statement.where(Operation.client_code == user.client_code)
    elif user.role == "worker":
        statement = statement.where(Operation.actor_id == user.id)
    rows = db.scalars(statement.order_by(Operation.occurred_at.desc()).limit(limit)).all()
    return [{"id": r.id, "event_id": r.external_ref, "employee_no": r.employee_no, "action": r.action, "sku": r.sku, "quantity": r.quantity, "error_qty": r.error_qty, "doc_ref": r.doc_ref, "client_code": r.client_code, "location": r.location, "notes": r.notes, "occurred_at": r.occurred_at.isoformat()} for r in rows]


@app.get("/api/v1/yard")
def yard(user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    """Current dock/vehicle state is derived from immutable arrival/departure scans."""
    statement = select(Operation).where(Operation.tenant_id == user.tenant_id,
        Operation.action.in_(["dock_in", "dock_out", "vehicle_checkin", "vehicle_dispatch"]))
    if user.role == "worker":
        statement = statement.where(Operation.actor_id == user.id)
    events = db.scalars(statement
        .order_by(Operation.occurred_at.desc())).all()
    docks, vehicles = {}, {}
    for event in events:
        if event.action in {"dock_in", "dock_out"} and event.location and event.location not in docks:
            docks[event.location] = {"dock": event.location, "status": "occupied" if event.action == "dock_in" else "free", "vehicle": event.doc_ref, "last_event": event.occurred_at.isoformat()}
        if event.doc_ref and event.doc_ref not in vehicles:
            if event.action in {"vehicle_checkin", "vehicle_dispatch"}:
                vehicles[event.doc_ref] = {"vehicle": event.doc_ref, "status": "on_site" if event.action == "vehicle_checkin" else "departed", "dock": event.location, "last_event": event.occurred_at.isoformat()}
    return {"docks": list(docks.values()), "vehicles": list(vehicles.values())}


@app.get("/api/v1/erp-sync")
def erp_sync(user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    rows = db.scalars(select(Outbox).where(Outbox.tenant_id == user.tenant_id).order_by(Outbox.next_attempt_at.desc()).limit(100)).all()
    return [{"id": x.id, "operation_id": x.operation_id, "state": x.state, "attempts": x.attempts, "last_error": x.last_error, "sent_at": x.sent_at.isoformat() if x.sent_at else None} for x in rows]


@app.post("/api/v1/erp-sync/{outbox_id}/retry")
def retry_erp_sync(outbox_id: str, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    item = db.scalar(select(Outbox).where(Outbox.id == outbox_id, Outbox.tenant_id == user.tenant_id))
    if not item:
        raise HTTPException(404, "Sync event not found")
    if item.state == "sent":
        raise HTTPException(409, "This event was already accepted by ERP")
    item.state, item.next_attempt_at, item.last_error = "pending", utcnow(), ""
    db.commit()
    return {"state": item.state}


@app.put("/api/v1/settings/erp")
def configure_erp(body: IntegrationIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    tenant = db.get(Tenant, user.tenant_id)
    tenant.erp_warehouse_code = body.warehouse_code
    tenant.erp_client_code = body.client_code
    tenant.erp_key_ciphertext = encrypt_key(body.api_key)
    blocked = db.scalars(select(Outbox).where(Outbox.tenant_id == user.tenant_id, Outbox.state == "blocked")).all()
    for item in blocked:
        item.state, item.next_attempt_at, item.last_error = "pending", utcnow(), ""
    db.commit()
    return {"connected": True, "warehouse_code": tenant.erp_warehouse_code, "client_code": tenant.erp_client_code, "ingest_url_configured": bool(ERP_INGEST_URL)}


@app.post("/api/v1/users", status_code=201)
def add_user(body: UserIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    if body.role not in {"admin", "client", "worker"}:
        raise HTTPException(422, "role must be admin, client, or worker")
    if body.role == "client" and not body.client_code.strip():
        raise HTTPException(422, "client_code is required for client portal users")
    record = User(tenant_id=user.tenant_id, username=body.username.strip(), display_name=body.display_name.strip(), password_hash=pwd.hash(body.password), role=body.role, employee_no=body.employee_no.strip(), client_code=body.client_code.strip())
    db.add(record)
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise HTTPException(409, "Username already exists for this warehouse")
    return {"id": record.id, "username": record.username, "role": record.role, "employee_no": record.employee_no}


@app.get("/api/v1/labels/{sku}")
def label(sku: str, user: User = Depends(current_user), db: Session = Depends(db_session)):
    item = db.scalar(select(SKU).where(SKU.tenant_id == user.tenant_id, SKU.sku == sku))
    if user.role == "client" and item and item.client_code != user.client_code:
        item = None
    if not item:
        raise HTTPException(404, "SKU not found")
    # Basic ZPL label (SKU, barcode/FNSKU, location). Barcode payload remains scanner-readable.
    code = item.fnsku or item.barcode or item.sku
    safe = lambda value: str(value).replace("^", " ").replace("~", " ")[:100]
    zpl = f"^XA^PW600^LL320^FO30,25^A0N,36,36^FD{safe(item.title or item.sku)}^FS^FO30,80^A0N,28,28^FDSKU: {safe(item.sku)}^FS^FO30,125^A0N,24,24^FDLOC: {safe(item.location)}^FS^FO30,175^BY2,2,80^BCN,80,Y,N,N^FD{safe(code)}^FS^XZ"
    return {"format": "ZPL", "label": zpl}


@app.get("/api/v1/clients/overview")
def client_overview(user: User = Depends(require_roles("client", "admin")), db: Session = Depends(db_session)):
    if user.role == "client":
        rows = db.scalars(select(SKU).where(SKU.tenant_id == user.tenant_id, SKU.client_code == user.client_code)).all()
        return [{"sku": x.sku, "title": x.title, "location": x.location, "on_hand": x.on_hand, "client_code": x.client_code} for x in rows]
    return inventory(user=user, db=db)


def location_dict(row: WarehouseLocation) -> dict[str, Any]:
    return {"id": row.id, "code": row.code, "name": row.name, "zone_type": row.zone_type,
            "pick_sequence": row.pick_sequence, "priority": row.priority,
            "capacity_units": row.capacity_units, "active": row.active}


@app.get("/api/v1/locations")
def list_locations(zone_type: str = "", user: User = Depends(current_user), db: Session = Depends(db_session)):
    statement = select(WarehouseLocation).where(WarehouseLocation.tenant_id == user.tenant_id)
    if zone_type:
        statement = statement.where(WarehouseLocation.zone_type == zone_type)
    return [location_dict(x) for x in db.scalars(statement.order_by(WarehouseLocation.zone_type, WarehouseLocation.pick_sequence, WarehouseLocation.code))]


@app.post("/api/v1/locations", status_code=201)
def create_location(body: LocationIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    row = WarehouseLocation(tenant_id=user.tenant_id, **body.model_dump())
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Location code already exists in this warehouse")
    db.refresh(row)
    return location_dict(row)


@app.put("/api/v1/locations/{location_id}")
def update_location(location_id: str, body: LocationIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    row = db.scalar(select(WarehouseLocation).where(WarehouseLocation.id == location_id,
        WarehouseLocation.tenant_id == user.tenant_id))
    if not row:
        raise HTTPException(404, "Location not found")
    duplicate = db.scalar(select(WarehouseLocation.id).where(WarehouseLocation.tenant_id == user.tenant_id,
        WarehouseLocation.code == body.code, WarehouseLocation.id != row.id))
    if duplicate:
        raise HTTPException(409, "Location code already exists in this warehouse")
    occupied = sum(x.quantity for x in db.scalars(select(InventoryLot).where(
        InventoryLot.tenant_id == user.tenant_id, InventoryLot.location_id == row.id)))
    if body.capacity_units and occupied > body.capacity_units:
        raise HTTPException(409, "New capacity is below current stock at this location")
    if occupied and body.zone_type not in {"receiving", "storage", "pick", "returns", "quarantine"}:
        raise HTTPException(409, "A location containing stock cannot be changed to a non-stock zone")
    for key, value in body.model_dump().items():
        setattr(row, key, value)
    db.commit()
    db.refresh(row)
    return location_dict(row)


@app.get("/api/v1/putaway/suggestions")
def putaway_suggestions(sku: str, quantity: int = Query(default=1, gt=0),
    user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    item = db.scalar(select(SKU).where(SKU.tenant_id == user.tenant_id, SKU.sku == sku))
    if not item:
        raise HTTPException(404, "SKU not found")
    locations = db.scalars(select(WarehouseLocation).where(WarehouseLocation.tenant_id == user.tenant_id,
        WarehouseLocation.zone_type == "storage", WarehouseLocation.active.is_(True))).all()
    suggestions = []
    for loc in locations:
        used = sum(x.quantity for x in db.scalars(select(InventoryLot).where(
            InventoryLot.tenant_id == user.tenant_id, InventoryLot.location_id == loc.id)))
        remaining_capacity = max(0, loc.capacity_units - used) if loc.capacity_units else quantity
        if remaining_capacity >= quantity:
            suggestions.append({"location_code": loc.code, "name": loc.name, "priority": loc.priority,
                "capacity_remaining": remaining_capacity, "suggested": True})
    return sorted(suggestions, key=lambda x: (-x["priority"], x["location_code"]))


def lot_dict(lot: InventoryLot, db: Session) -> dict[str, Any]:
    loc = db.get(WarehouseLocation, lot.location_id)
    return {"id": lot.id, "sku_id": lot.sku_id, "sku": db.get(SKU, lot.sku_id).sku,
            "location_code": loc.code if loc else "", "zone_type": loc.zone_type if loc else "unknown",
            "lot_code": lot.lot_code, "received_at": lot.received_at.isoformat(),
            "quantity": lot.quantity, "reserved_qty": lot.reserved_qty,
            "available_qty": lot.quantity - lot.reserved_qty, "stock_status": lot.stock_status}


@app.get("/api/v1/inventory/lots")
def list_inventory_lots(sku: str = "", location_code: str = "", user: User = Depends(current_user), db: Session = Depends(db_session)):
    statement = select(InventoryLot).join(SKU, InventoryLot.sku_id == SKU.id).where(InventoryLot.tenant_id == user.tenant_id)
    if user.role == "client":
        statement = statement.where(SKU.client_code == user.client_code)
    if sku:
        item = db.scalar(select(SKU).where(SKU.tenant_id == user.tenant_id, SKU.sku == sku))
        if not item:
            return []
        statement = statement.where(InventoryLot.sku_id == item.id)
        if user.role == "client" and item.client_code != user.client_code:
            return []
    if location_code:
        loc = db.scalar(select(WarehouseLocation).where(WarehouseLocation.tenant_id == user.tenant_id, WarehouseLocation.code == location_code))
        if not loc:
            return []
        statement = statement.where(InventoryLot.location_id == loc.id)
    return [lot_dict(x, db) for x in db.scalars(statement.order_by(InventoryLot.received_at, InventoryLot.lot_code))]


@app.post("/api/v1/inventory/lots", status_code=201)
def receive_lot(body: LotIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    sku = db.scalar(select(SKU).where(SKU.tenant_id == user.tenant_id, SKU.sku == body.sku))
    loc = db.scalar(select(WarehouseLocation).where(WarehouseLocation.tenant_id == user.tenant_id,
        WarehouseLocation.code == body.location_code, WarehouseLocation.active.is_(True)))
    if not sku or not loc:
        raise HTTPException(404, "SKU or active location not found")
    if loc.zone_type not in {"receiving", "storage", "pick", "returns", "quarantine"}:
        raise HTTPException(422, "Stock can only be received into a stock-bearing location")
    existing = db.scalar(select(InventoryLot).where(InventoryLot.tenant_id == user.tenant_id,
        InventoryLot.sku_id == sku.id, InventoryLot.location_id == loc.id, InventoryLot.lot_code == body.lot_code))
    if existing:
        raise HTTPException(409, "Lot already exists at this location; use a stock movement")
    if loc.capacity_units:
        current = sum(x.quantity for x in db.scalars(select(InventoryLot).where(
            InventoryLot.location_id == loc.id, InventoryLot.tenant_id == user.tenant_id)))
        if current + body.quantity > loc.capacity_units:
            raise HTTPException(409, "Location capacity would be exceeded")
    lot = InventoryLot(tenant_id=user.tenant_id, sku_id=sku.id, location_id=loc.id,
        lot_code=body.lot_code, received_at=body.received_at or utcnow(), quantity=body.quantity,
        stock_status=body.stock_status)
    sku.on_hand += body.quantity
    sku.location = loc.code
    db.add(lot)
    db.commit()
    db.refresh(lot)
    return lot_dict(lot, db)


@app.post("/api/v1/replenishment/rules", status_code=201)
def save_replenishment_rule(body: ReplenishmentRuleIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    if body.pick_max < body.pick_min:
        raise HTTPException(422, "Pick maximum must be greater than or equal to pick minimum")
    sku = db.scalar(select(SKU).where(SKU.tenant_id == user.tenant_id, SKU.sku == body.sku))
    if not sku:
        raise HTTPException(404, "SKU not found")
    rule = db.scalar(select(ReplenishmentRule).where(ReplenishmentRule.tenant_id == user.tenant_id,
        ReplenishmentRule.sku_id == sku.id))
    if not rule:
        rule = ReplenishmentRule(tenant_id=user.tenant_id, sku_id=sku.id)
        db.add(rule)
    rule.pick_min, rule.pick_max = body.pick_min, body.pick_max
    db.commit()
    return {"sku": sku.sku, "pick_min": rule.pick_min, "pick_max": rule.pick_max}


@app.get("/api/v1/replenishment/suggestions")
def replenishment_suggestions(user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    rules = db.scalars(select(ReplenishmentRule).where(ReplenishmentRule.tenant_id == user.tenant_id)).all()
    output = []
    for rule in rules:
        sku = db.get(SKU, rule.sku_id)
        if not sku:
            continue
        lots = db.scalars(select(InventoryLot).where(InventoryLot.tenant_id == user.tenant_id,
            InventoryLot.sku_id == sku.id, InventoryLot.stock_status == "available")).all()
        loc_by_id = {loc.id: loc for loc in db.scalars(select(WarehouseLocation).where(WarehouseLocation.tenant_id == user.tenant_id))}
        pick_qty = sum(x.quantity - x.reserved_qty for x in lots if loc_by_id.get(x.location_id) and loc_by_id[x.location_id].zone_type == "pick")
        reserve_qty = sum(x.quantity - x.reserved_qty for x in lots if loc_by_id.get(x.location_id) and loc_by_id[x.location_id].zone_type == "storage")
        if pick_qty < rule.pick_min and reserve_qty:
            output.append({"sku": sku.sku, "client_code": sku.client_code, "pick_available": pick_qty,
                "storage_available": reserve_qty, "pick_min": rule.pick_min, "pick_max": rule.pick_max,
                "suggested_qty": min(max(0, rule.pick_max - pick_qty), reserve_qty)})
    return output


@app.post("/api/v1/replenishment/{sku_code}/execute")
def execute_replenishment(sku_code: str, quantity: int = Query(gt=0),
    source_location: str = "", target_location: str = "", user: User = Depends(require_roles("admin", "worker")),
    db: Session = Depends(db_session)):
    sku = db.scalar(select(SKU).where(SKU.tenant_id == user.tenant_id, SKU.sku == sku_code))
    if not sku:
        raise HTTPException(404, "SKU not found")
    pick_target = db.scalar(select(WarehouseLocation).where(WarehouseLocation.tenant_id == user.tenant_id,
        WarehouseLocation.code == target_location, WarehouseLocation.zone_type == "pick", WarehouseLocation.active.is_(True)))
    if not pick_target:
        raise HTTPException(422, "Target must be an active pick location")
    if source_location:
        source = db.scalar(select(WarehouseLocation).where(WarehouseLocation.tenant_id == user.tenant_id,
            WarehouseLocation.code == source_location, WarehouseLocation.zone_type == "storage"))
        if not source:
            raise HTTPException(422, "Source must be a storage location")
    else:
        source = None
    target_used = sum(x.quantity for x in db.scalars(select(InventoryLot).where(
        InventoryLot.tenant_id == user.tenant_id, InventoryLot.location_id == pick_target.id)))
    if pick_target.capacity_units and target_used + quantity > pick_target.capacity_units:
        raise HTTPException(409, "Replenishment would exceed pick-location capacity")
    statement = select(InventoryLot).join(WarehouseLocation, InventoryLot.location_id == WarehouseLocation.id).where(
        InventoryLot.tenant_id == user.tenant_id, InventoryLot.sku_id == sku.id,
        InventoryLot.stock_status == "available", WarehouseLocation.zone_type == "storage",
        InventoryLot.quantity > InventoryLot.reserved_qty)
    if source:
        statement = statement.where(InventoryLot.location_id == source.id)
    source_lots = db.scalars(statement.order_by(InventoryLot.received_at, InventoryLot.lot_code).with_for_update()).all()
    if sum(x.quantity - x.reserved_qty for x in source_lots) < quantity:
        raise HTTPException(409, "Insufficient unreserved storage stock for replenishment")
    left, moves = quantity, []
    for lot in source_lots:
        qty = min(left, lot.quantity - lot.reserved_qty)
        if qty <= 0:
            continue
        lot.quantity -= qty
        target_lot = db.scalar(select(InventoryLot).where(InventoryLot.tenant_id == user.tenant_id,
            InventoryLot.sku_id == sku.id, InventoryLot.location_id == pick_target.id, InventoryLot.lot_code == lot.lot_code))
        if target_lot:
            target_lot.quantity += qty
        else:
            target_lot = InventoryLot(tenant_id=user.tenant_id, sku_id=sku.id, location_id=pick_target.id,
                lot_code=lot.lot_code, received_at=lot.received_at, quantity=qty, stock_status=lot.stock_status)
            db.add(target_lot)
        moves.append({"lot_code": lot.lot_code, "quantity": qty})
        left -= qty
        if left == 0:
            break
    event = Operation(tenant_id=user.tenant_id, external_ref=f"replenish:{uuid.uuid4()}", actor_id=user.id,
        employee_no=user.employee_no, action="replenishment", sku=sku.sku, quantity=quantity,
        client_code=sku.client_code, location=pick_target.code,
        notes=json.dumps(moves, ensure_ascii=False))
    db.add(event)
    db.flush()
    db.add(Outbox(tenant_id=user.tenant_id, operation_id=event.id))
    db.commit()
    return {"sku": sku.sku, "quantity": quantity, "target_location": pick_target.code, "fifo_moves": moves}


def order_dict(order: OMSOrder, db: Session) -> dict[str, Any]:
    lines = db.scalars(select(OMSOrderLine).where(OMSOrderLine.order_id == order.id)).all()
    service = db.scalar(select(OrderServiceProfile).where(OrderServiceProfile.order_id == order.id))
    return {"id": order.id, "external_ref": order.external_ref, "client_code": order.client_code,
        "channel": order.channel, "status": order.status, "ship_to_name": order.ship_to_name,
        "ship_to_country": order.ship_to_country, "tracking_no": order.tracking_no,
        "platform_service": service.platform_service if service else "standard",
        "operation_type": service.operation_type if service else "parcel_outbound",
        "fulfillment_mode": service.fulfillment_mode if service else "warehouse",
        "service_notes": service.service_notes if service else "",
        "wave_id": order.wave_id, "created_at": order.created_at.isoformat(),
        "lines": [{"id": x.id, "sku": x.sku, "quantity": x.quantity, "picked_qty": x.picked_qty} for x in lines]}


@app.get("/api/v1/oms/orders")
def list_oms_orders(status_filter: str = Query(default="", alias="status"), user: User = Depends(current_user), db: Session = Depends(db_session)):
    statement = select(OMSOrder).where(OMSOrder.tenant_id == user.tenant_id)
    if user.role == "client":
        statement = statement.where(OMSOrder.client_code == user.client_code)
    if status_filter:
        statement = statement.where(OMSOrder.status == status_filter)
    rows = db.scalars(statement.order_by(OMSOrder.created_at.desc()).limit(500)).all()
    return [order_dict(x, db) for x in rows]


@app.post("/api/v1/oms/orders", status_code=201)
def create_oms_order(body: OMSOrderIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    existing = db.scalar(select(OMSOrder).where(OMSOrder.tenant_id == user.tenant_id, OMSOrder.external_ref == body.external_ref))
    if existing:
        return {**order_dict(existing, db), "duplicate": True}
    sku_by_code = {}
    for line in body.lines:
        item = db.scalar(select(SKU).where(SKU.tenant_id == user.tenant_id, SKU.sku == line.sku))
        if not item:
            raise HTTPException(404, f"SKU {line.sku} was not found")
        if item.client_code and item.client_code != body.client_code:
            raise HTTPException(403, f"SKU {line.sku} belongs to another client")
        sku_by_code[line.sku] = item
    order = OMSOrder(tenant_id=user.tenant_id, external_ref=body.external_ref, client_code=body.client_code,
        channel=body.channel[:40], ship_to_name=body.ship_to_name[:160], ship_to_country=body.ship_to_country.upper())
    db.add(order)
    db.flush()
    for line in body.lines:
        db.add(OMSOrderLine(order_id=order.id, sku_id=sku_by_code[line.sku].id,
            sku=line.sku, quantity=line.quantity))
    operation_type, fulfillment_mode, service_notes = resolve_service_profile(body.platform_service,
        body.operation_type, body.fulfillment_mode, body.service_notes)
    db.add(OrderServiceProfile(order_id=order.id, platform_service=body.platform_service.upper()[:40],
        operation_type=operation_type[:40], fulfillment_mode=fulfillment_mode[:40],
        service_notes=service_notes[:1000]))
    db.commit()
    db.refresh(order)
    return {**order_dict(order, db), "duplicate": False}


def connector_dict(row: ChannelConnector) -> dict[str, Any]:
    return {"id": row.id, "name": row.name, "provider": row.provider,
        "service_types": json.loads(row.service_types_json or "[]"),
        "sync_modes": json.loads(row.sync_modes_json or "[]"), "has_credential": bool(row.credential_ciphertext),
        "config": json.loads(row.config_json or "{}"), "state": row.state,
        "last_sync_at": row.last_sync_at.isoformat() if row.last_sync_at else None}


def channel_event_dict(row: ChannelSyncEvent) -> dict[str, Any]:
    return {"id": row.id, "connector_id": row.connector_id, "idempotency_key": row.idempotency_key,
        "direction": row.direction, "event_type": row.event_type, "external_ref": row.external_ref,
        "state": row.state, "error": row.error, "created_at": row.created_at.isoformat(),
        "payload": json.loads(row.payload_json or "{}")}


def shipment_dict(row: ShipmentRecord) -> dict[str, Any]:
    return {"id": row.id, "order_id": row.order_id, "shipment_ref": row.shipment_ref,
        "carrier": row.carrier, "carrier_service": row.carrier_service, "state": row.state,
        "tracking_no": row.tracking_no, "label_format": row.label_format,
        "label_content": row.label_content, "print_count": row.print_count,
        "created_at": row.created_at.isoformat()}


def invoice_dict(row: BillingDocument) -> dict[str, Any]:
    return {"id": row.id, "order_id": row.order_id, "document_no": row.document_no,
        "currency": row.currency, "subtotal_minor": row.subtotal_minor, "tax_minor": row.tax_minor,
        "total_minor": row.total_minor, "lines": json.loads(row.lines_json or "[]"),
        "state": row.state, "issued_at": row.issued_at.isoformat() if row.issued_at else None}


@app.get("/api/v1/connectors")
def list_channel_connectors(user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    rows = db.scalars(select(ChannelConnector).where(ChannelConnector.tenant_id == user.tenant_id)
        .order_by(ChannelConnector.provider, ChannelConnector.name)).all()
    return [connector_dict(x) for x in rows]


@app.post("/api/v1/connectors", status_code=201)
def create_channel_connector(body: ConnectorIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    existing = db.scalar(select(ChannelConnector).where(ChannelConnector.tenant_id == user.tenant_id,
        ChannelConnector.name == body.name))
    if existing:
        raise HTTPException(409, "Connector name already exists in this warehouse")
    ciphertext = encrypt_key(body.credential) if body.credential else ""
    row = ChannelConnector(tenant_id=user.tenant_id, name=body.name.strip(), provider=body.provider.lower().strip(),
        service_types_json=json.dumps(sorted({x.strip().upper() for x in body.service_types if x.strip()})),
        sync_modes_json=json.dumps(body.sync_modes), credential_ciphertext=ciphertext,
        config_json=json.dumps(body.config, ensure_ascii=False))
    db.add(row)
    db.commit()
    db.refresh(row)
    return connector_dict(row)


@app.delete("/api/v1/connectors/{connector_id}")
def disable_channel_connector(connector_id: str, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    row = db.scalar(select(ChannelConnector).where(ChannelConnector.id == connector_id,
        ChannelConnector.tenant_id == user.tenant_id))
    if not row:
        raise HTTPException(404, "Connector not found")
    row.state = "disabled"
    row.credential_ciphertext = ""
    db.commit()
    return {"id": row.id, "state": row.state}


@app.get("/api/v1/connectors/events")
def list_channel_events(user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    rows = db.scalars(select(ChannelSyncEvent).where(ChannelSyncEvent.tenant_id == user.tenant_id)
        .order_by(ChannelSyncEvent.created_at.desc()).limit(300)).all()
    return [channel_event_dict(x) for x in rows]


@app.post("/api/v1/connectors/{connector_id}/orders/inbound", status_code=201)
def receive_channel_order(connector_id: str, body: ChannelInboundOrderIn,
        x_connector_key: str = Header(default=""), db: Session = Depends(db_session)):
    """Normalized platform push/pull ingestion endpoint; each vendor adapter maps its payload here."""
    connector = db.get(ChannelConnector, connector_id)
    if not connector or connector.state != "configured" or not connector.credential_ciphertext:
        raise HTTPException(404, "Active connector with an inbound credential was not found")
    if "pull" not in json.loads(connector.sync_modes_json or "[]") and "webhook" not in json.loads(connector.sync_modes_json or "[]"):
        raise HTTPException(409, "Inbound order sync is not enabled for this connector")
    try:
        expected = decrypt_key(connector.credential_ciphertext)
    except RuntimeError as exc:
        raise HTTPException(503, str(exc))
    if not hmac.compare_digest(expected, x_connector_key):
        raise HTTPException(401, "Invalid connector key")
    existing_event = db.scalar(select(ChannelSyncEvent).where(ChannelSyncEvent.tenant_id == connector.tenant_id,
        ChannelSyncEvent.connector_id == connector.id, ChannelSyncEvent.idempotency_key == body.idempotency_key))
    if existing_event:
        order = db.scalar(select(OMSOrder).where(OMSOrder.tenant_id == connector.tenant_id,
            OMSOrder.external_ref == existing_event.external_ref))
        return {"duplicate": True, "event": channel_event_dict(existing_event),
            "order": order_dict(order, db) if order else None}
    tenant_user = db.scalar(select(User).where(User.tenant_id == connector.tenant_id, User.role == "admin", User.active.is_(True)))
    if not tenant_user:
        raise HTTPException(409, "Connector tenant has no active warehouse administrator")
    if connector.provider and body.channel.lower() not in {connector.provider, "manual"}:
        raise HTTPException(422, "Order channel does not match this connector provider")
    configured_services = {str(x).upper() for x in json.loads(connector.service_types_json or "[]")}
    if configured_services and body.platform_service.upper() not in configured_services:
        raise HTTPException(422, "Order service code is not enabled on this connector")
    order_body = OMSOrderIn(**body.model_dump(exclude={"idempotency_key"}))
    event = ChannelSyncEvent(tenant_id=connector.tenant_id, connector_id=connector.id,
        idempotency_key=body.idempotency_key, direction="inbound", event_type="order.created",
        external_ref=body.external_ref, state="accepted", payload_json=json.dumps(body.model_dump(exclude={"idempotency_key"}), ensure_ascii=False))
    db.add(event)
    db.flush()
    # Use the same validation and tenant rules as the admin order entry without an HTTP round trip.
    existing = db.scalar(select(OMSOrder).where(OMSOrder.tenant_id == connector.tenant_id,
        OMSOrder.external_ref == order_body.external_ref))
    if existing:
        event.state = "duplicate_order_ref"
        db.commit()
        return {"duplicate": True, "event": channel_event_dict(event), "order": order_dict(existing, db)}
    sku_by_code = {}
    for line in order_body.lines:
        item = db.scalar(select(SKU).where(SKU.tenant_id == connector.tenant_id, SKU.sku == line.sku))
        if not item:
            db.rollback()
            raise HTTPException(404, f"SKU {line.sku} was not found")
        if item.client_code and item.client_code != order_body.client_code:
            db.rollback()
            raise HTTPException(403, f"SKU {line.sku} belongs to another client")
        sku_by_code[line.sku] = item
    order = OMSOrder(tenant_id=connector.tenant_id, external_ref=order_body.external_ref,
        client_code=order_body.client_code, channel=connector.provider[:40], ship_to_name=order_body.ship_to_name[:160],
        ship_to_country=order_body.ship_to_country.upper())
    db.add(order)
    db.flush()
    for line in order_body.lines:
        db.add(OMSOrderLine(order_id=order.id, sku_id=sku_by_code[line.sku].id, sku=line.sku, quantity=line.quantity))
    operation_type, fulfillment_mode, service_notes = resolve_service_profile(order_body.platform_service,
        order_body.operation_type, order_body.fulfillment_mode, order_body.service_notes)
    db.add(OrderServiceProfile(order_id=order.id, platform_service=order_body.platform_service.upper()[:40],
        operation_type=operation_type[:40], fulfillment_mode=fulfillment_mode[:40],
        service_notes=service_notes[:1000]))
    connector.last_sync_at = utcnow()
    db.commit()
    db.refresh(order)
    return {"duplicate": False, "event": channel_event_dict(event), "order": order_dict(order, db)}


@app.post("/api/v1/connectors/{connector_id}/orders/{order_id}/push", status_code=202)
def queue_channel_order_push(connector_id: str, order_id: str, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    connector = db.scalar(select(ChannelConnector).where(ChannelConnector.id == connector_id,
        ChannelConnector.tenant_id == user.tenant_id, ChannelConnector.state == "configured"))
    order = db.scalar(select(OMSOrder).where(OMSOrder.id == order_id, OMSOrder.tenant_id == user.tenant_id))
    if not connector or not order:
        raise HTTPException(404, "Connector or order not found in this warehouse")
    if "push" not in json.loads(connector.sync_modes_json or "[]"):
        raise HTTPException(409, "Outbound order sync is not enabled for this connector")
    key = f"push:{order.external_ref}:{order.status}"
    event = db.scalar(select(ChannelSyncEvent).where(ChannelSyncEvent.tenant_id == user.tenant_id,
        ChannelSyncEvent.connector_id == connector.id, ChannelSyncEvent.idempotency_key == key))
    if event:
        return {"duplicate": True, "event": channel_event_dict(event), "adapter_state": "queued_for_provider_adapter"}
    event = ChannelSyncEvent(tenant_id=user.tenant_id, connector_id=connector.id, idempotency_key=key,
        direction="outbound", event_type="order.status", external_ref=order.external_ref,
        state="queued_for_provider_adapter", payload_json=json.dumps(order_dict(order, db), ensure_ascii=False))
    db.add(event)
    db.commit()
    db.refresh(event)
    return {"duplicate": False, "event": channel_event_dict(event), "adapter_state": "queued_for_provider_adapter"}


@app.get("/api/v1/shipments")
def list_shipments(user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    rows = db.scalars(select(ShipmentRecord).where(ShipmentRecord.tenant_id == user.tenant_id)
        .order_by(ShipmentRecord.created_at.desc()).limit(300)).all()
    return [shipment_dict(x) for x in rows]


@app.post("/api/v1/oms/orders/{order_id}/shipments", status_code=201)
def create_shipment(order_id: str, body: ShipmentIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    order = db.scalar(select(OMSOrder).where(OMSOrder.id == order_id, OMSOrder.tenant_id == user.tenant_id))
    if not order:
        raise HTTPException(404, "OMS order not found")
    if order.status not in {"picked", "shipped"}:
        raise HTTPException(409, "Shipment label can be created after picking is complete")
    duplicate = db.scalar(select(ShipmentRecord).where(ShipmentRecord.tenant_id == user.tenant_id,
        ShipmentRecord.shipment_ref == body.shipment_ref))
    if duplicate:
        if duplicate.order_id != order.id:
            raise HTTPException(409, "Shipment reference is already assigned to another order")
        return {**shipment_dict(duplicate), "duplicate": True}
    content = body.label_content
    if not content and body.label_format == "zpl":
        content = f"^XA^PW800^LL400^FO40,40^A0N,38,38^FD{order.external_ref[:38]}^FS^FO40,110^A0N,28,28^FD{order.ship_to_name[:38]}^FS^FO40,160^A0N,24,24^FD{order.ship_to_country}^FS^FO40,230^BY3^BCN,90,Y,N,N^FD{body.tracking_no or body.shipment_ref}^FS^XZ"
    row = ShipmentRecord(tenant_id=user.tenant_id, order_id=order.id, shipment_ref=body.shipment_ref,
        carrier=body.carrier.lower(), carrier_service=body.carrier_service, tracking_no=body.tracking_no,
        label_format=body.label_format, label_content=content, state="label_ready")
    db.add(row)
    if body.tracking_no:
        order.tracking_no = body.tracking_no
    db.commit()
    db.refresh(row)
    return {**shipment_dict(row), "duplicate": False}


@app.post("/api/v1/shipments/{shipment_id}/print")
def print_shipment_label(shipment_id: str, body: PrintIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    row = db.scalar(select(ShipmentRecord).where(ShipmentRecord.id == shipment_id,
        ShipmentRecord.tenant_id == user.tenant_id))
    if not row:
        raise HTTPException(404, "Shipment not found")
    if not row.label_content:
        raise HTTPException(409, "Carrier label content is not available")
    row.print_count += body.copies
    db.add(PrintRecord(tenant_id=user.tenant_id, shipment_id=row.id, document_type="shipping_label",
        label_format=row.label_format, copies=body.copies, actor_id=user.id))
    db.commit()
    return {"shipment": shipment_dict(row), "print_job": {"format": row.label_format,
        "copies": body.copies, "content": row.label_content, "printer_submission": "client_print_required"}}


@app.get("/api/v1/print-records")
def list_print_records(user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    rows = db.scalars(select(PrintRecord).where(PrintRecord.tenant_id == user.tenant_id)
        .order_by(PrintRecord.printed_at.desc()).limit(300)).all()
    records = [{"id": x.id, "shipment_id": x.shipment_id, "document_type": x.document_type,
        "label_format": x.label_format, "copies": x.copies, "actor": db.get(User, x.actor_id).display_name,
        "printed_at": x.printed_at.isoformat()} for x in rows]
    billing_rows = db.scalars(select(BillingPrintRecord).where(BillingPrintRecord.tenant_id == user.tenant_id)
        .order_by(BillingPrintRecord.printed_at.desc()).limit(300)).all()
    records.extend({"id": x.id, "shipment_id": x.billing_document_id, "document_type": "billing_document",
        "label_format": "html", "copies": x.copies, "actor": db.get(User, x.actor_id).display_name,
        "printed_at": x.printed_at.isoformat()} for x in billing_rows)
    return sorted(records, key=lambda x: x["printed_at"], reverse=True)[:300]


@app.get("/api/v1/billing/documents")
def list_billing_documents(user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    rows = db.scalars(select(BillingDocument).where(BillingDocument.tenant_id == user.tenant_id)
        .order_by(BillingDocument.created_at.desc()).limit(300)).all()
    return [invoice_dict(x) for x in rows]


@app.post("/api/v1/oms/orders/{order_id}/billing-documents", status_code=201)
def create_billing_document(order_id: str, body: InvoiceIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    order = db.scalar(select(OMSOrder).where(OMSOrder.id == order_id, OMSOrder.tenant_id == user.tenant_id))
    if not order:
        raise HTTPException(404, "OMS order not found")
    if db.scalar(select(BillingDocument).where(BillingDocument.tenant_id == user.tenant_id,
        BillingDocument.document_no == body.document_no)):
        raise HTTPException(409, "Billing document number already exists")
    lines = []
    subtotal = tax = 0
    for line in body.lines:
        net = line.quantity * line.unit_price_minor
        tax_amount = (net * line.tax_rate_bps + 5000) // 10000
        subtotal += net
        tax += tax_amount
        lines.append({**line.model_dump(), "net_minor": net, "tax_minor": tax_amount})
    row = BillingDocument(tenant_id=user.tenant_id, order_id=order.id, document_no=body.document_no,
        currency=body.currency.upper(), subtotal_minor=subtotal, tax_minor=tax,
        total_minor=subtotal + tax, lines_json=json.dumps(lines, ensure_ascii=False), state="draft")
    db.add(row)
    db.commit()
    db.refresh(row)
    return invoice_dict(row)


@app.post("/api/v1/billing/documents/{document_id}/issue")
def issue_billing_document(document_id: str, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    row = db.scalar(select(BillingDocument).where(BillingDocument.id == document_id,
        BillingDocument.tenant_id == user.tenant_id))
    if not row:
        raise HTTPException(404, "Billing document not found")
    if row.state != "draft":
        raise HTTPException(409, "Only draft billing documents can be issued")
    order = db.get(OMSOrder, row.order_id)
    if not order or order.status != "shipped":
        raise HTTPException(409, "Issue billing document after the order ships")
    row.state, row.issued_at = "issued", utcnow()
    db.commit()
    return invoice_dict(row)


@app.post("/api/v1/billing/documents/{document_id}/print")
def print_billing_document(document_id: str, body: PrintIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    row = db.scalar(select(BillingDocument).where(BillingDocument.id == document_id,
        BillingDocument.tenant_id == user.tenant_id))
    if not row:
        raise HTTPException(404, "Billing document not found")
    if row.state not in {"draft", "issued"}:
        raise HTTPException(409, "Billing document cannot be printed in its current state")
    order = db.get(OMSOrder, row.order_id)
    items = json.loads(row.lines_json or "[]")
    line_html = "".join(f"<tr><td>{html.escape(str(x['description']))}</td><td>{int(x['quantity'])}</td><td>{int(x['net_minor']) / 100:.2f}</td><td>{int(x['tax_minor']) / 100:.2f}</td></tr>" for x in items)
    content = ("<!doctype html><meta charset='utf-8'><title>Billing document</title>"
        "<style>body{font:14px sans-serif;margin:32px;color:#182a3c}table{width:100%;border-collapse:collapse}td,th{padding:10px;border-bottom:1px solid #ddd;text-align:left}</style>"
        f"<h1>{'Invoice' if row.state == 'issued' else 'Billing draft'}</h1><p>{html.escape(row.document_no)} · {row.currency}</p>"
        f"<p>Order: {html.escape(order.external_ref if order else '')}</p>"
        f"<table><thead><tr><th>Item</th><th>Qty</th><th>Net</th><th>Tax</th></tr></thead><tbody>{line_html}</tbody></table>"
        f"<h2>Total: {row.total_minor / 100:.2f} {row.currency}</h2>")
    db.add(BillingPrintRecord(tenant_id=user.tenant_id, billing_document_id=row.id,
        copies=body.copies, actor_id=user.id))
    db.commit()
    return {"document": invoice_dict(row), "print_job": {"format": "html", "copies": body.copies,
        "content": content, "printer_submission": "client_print_required"}}


@app.get("/api/v1/oms/analytics")
def oms_analytics(user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    orders = db.scalars(select(OMSOrder).where(OMSOrder.tenant_id == user.tenant_id)).all()
    services = {}
    statuses = {}
    for order in orders:
        profile = db.scalar(select(OrderServiceProfile).where(OrderServiceProfile.order_id == order.id))
        key = profile.platform_service if profile else "standard"
        services[key] = services.get(key, 0) + 1
        statuses[order.status] = statuses.get(order.status, 0) + 1
    connector_counts = {state: len(db.scalars(select(ChannelConnector).where(ChannelConnector.tenant_id == user.tenant_id,
        ChannelConnector.state == state)).all()) for state in ("configured", "disabled")}
    pending_events = len(db.scalars(select(ChannelSyncEvent).where(ChannelSyncEvent.tenant_id == user.tenant_id,
        ChannelSyncEvent.state.in_(["queued_for_provider_adapter", "failed"]))).all())
    return {"orders_total": len(orders), "services": services, "statuses": statuses,
        "connectors": connector_counts, "pending_adapter_events": pending_events,
        "shipments_total": len(db.scalars(select(ShipmentRecord).where(ShipmentRecord.tenant_id == user.tenant_id)).all()),
        "invoices_draft": len(db.scalars(select(BillingDocument).where(BillingDocument.tenant_id == user.tenant_id,
            BillingDocument.state == "draft")).all())}


@app.post("/api/v1/oms/orders/{order_id}/release")
def release_oms_order(order_id: str, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    order = db.scalar(select(OMSOrder).where(OMSOrder.id == order_id, OMSOrder.tenant_id == user.tenant_id))
    if not order:
        raise HTTPException(404, "OMS order not found")
    if order.status not in {"pending_review", "awaiting_replenishment"}:
        raise HTTPException(409, "Only unreleased orders can be checked and released")
    service_profile = db.scalar(select(OrderServiceProfile).where(OrderServiceProfile.order_id == order.id))
    if service_profile and service_profile.fulfillment_mode not in {"warehouse", "partner_warehouse"}:
        raise HTTPException(409, f"{service_profile.platform_service} / {service_profile.operation_type} routes to {service_profile.fulfillment_mode}; use its inbound/vendor/platform workflow instead of a warehouse pick wave")
    pick_locs = db.scalars(select(WarehouseLocation).where(WarehouseLocation.tenant_id == user.tenant_id,
        WarehouseLocation.zone_type == "pick", WarehouseLocation.active.is_(True))).all()
    pick_ids = [x.id for x in pick_locs]
    lines = db.scalars(select(OMSOrderLine).where(OMSOrderLine.order_id == order.id)).all()
    shortages = []
    for line in lines:
        lots = db.scalars(select(InventoryLot).where(InventoryLot.tenant_id == user.tenant_id,
            InventoryLot.sku_id == line.sku_id, InventoryLot.location_id.in_(pick_ids or [""]),
            InventoryLot.stock_status == "available")).all()
        available = sum(x.quantity - x.reserved_qty for x in lots)
        if available < line.quantity:
            shortages.append({"sku": line.sku, "required": line.quantity, "pick_available": available,
                "shortage": line.quantity - available})
    if shortages:
        order.status = "awaiting_replenishment"
        db.commit()
        return {**order_dict(order, db), "shortages": shortages}
    order.status = "ready_to_wave"
    db.commit()
    return {**order_dict(order, db), "shortages": []}


def wave_dict(wave: PickWave, db: Session) -> dict[str, Any]:
    route = json.loads(wave.route_json or "[]")
    allocations = db.scalars(select(PickAllocation).where(PickAllocation.wave_id == wave.id)).all()
    return {"id": wave.id, "wave_no": wave.wave_no, "status": wave.status, "route": route,
        "allocations": [{"id": x.id, "order_id": x.order_id,
            "order_ref": db.get(OMSOrder, x.order_id).external_ref,
            "sku": db.get(OMSOrderLine, x.order_line_id).sku,
            "location": db.get(WarehouseLocation, x.location_id).code,
            "lot_code": db.get(InventoryLot, x.lot_id).lot_code,
            "quantity": x.quantity, "picked_qty": x.picked_qty} for x in allocations]}


@app.post("/api/v1/oms/waves", status_code=201)
def create_pick_wave(body: WaveIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    orders = db.scalars(select(OMSOrder).where(OMSOrder.tenant_id == user.tenant_id,
        OMSOrder.id.in_(body.order_ids), OMSOrder.status == "ready_to_wave").order_by(OMSOrder.created_at, OMSOrder.external_ref).with_for_update()).all()
    if len(orders) != len(set(body.order_ids)):
        raise HTTPException(409, "Every order must exist in this warehouse and be ready to wave")
    by_id = {x.id: x for x in orders}
    all_lines = {o.id: db.scalars(select(OMSOrderLine).where(OMSOrderLine.order_id == o.id)).all() for o in orders}
    plans, planned_by_lot = [], {}
    for order in orders:
        for line in all_lines[order.id]:
            lots = db.scalars(select(InventoryLot).join(WarehouseLocation, InventoryLot.location_id == WarehouseLocation.id).where(
                InventoryLot.tenant_id == user.tenant_id, InventoryLot.sku_id == line.sku_id,
                InventoryLot.stock_status == "available", InventoryLot.quantity > InventoryLot.reserved_qty,
                WarehouseLocation.zone_type == "pick").order_by(InventoryLot.received_at, InventoryLot.lot_code).with_for_update()).all()
            remaining = line.quantity
            for lot in lots:
                available = lot.quantity - lot.reserved_qty - planned_by_lot.get(lot.id, 0)
                qty = min(remaining, available)
                if qty:
                    plans.append((order, line, lot, qty))
                    planned_by_lot[lot.id] = planned_by_lot.get(lot.id, 0) + qty
                    remaining -= qty
                if not remaining:
                    break
            if remaining:
                raise HTTPException(409, f"Pick stock for {line.sku} changed; release/replenish the order again")
    wave_no = body.wave_no.strip() or f"W-{datetime.now(timezone.utc):%Y%m%d}-{uuid.uuid4().hex[:6].upper()}"
    wave = PickWave(tenant_id=user.tenant_id, wave_no=wave_no, status="released")
    db.add(wave)
    db.flush()
    route_ids = {loc.id for _, _, lot, _ in plans for loc in [db.get(WarehouseLocation, lot.location_id)]}
    route = [location_dict(x) for x in sorted((db.get(WarehouseLocation, x) for x in route_ids), key=lambda x: (x.pick_sequence, x.code))]
    wave.route_json = json.dumps(route, ensure_ascii=False)
    for order, line, lot, qty in plans:
        lot.reserved_qty += qty
        db.add(PickAllocation(wave_id=wave.id, order_id=order.id, order_line_id=line.id,
            lot_id=lot.id, location_id=lot.location_id, quantity=qty))
        order.status, order.wave_id = "picking", wave.id
    db.commit()
    db.refresh(wave)
    return wave_dict(wave, db)


@app.get("/api/v1/oms/waves")
def list_pick_waves(user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    rows = db.scalars(select(PickWave).where(PickWave.tenant_id == user.tenant_id).order_by(PickWave.created_at.desc()).limit(200)).all()
    return [wave_dict(x, db) for x in rows]


@app.post("/api/v1/oms/waves/{wave_id}/pick")
def confirm_pick(wave_id: str, body: PickIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    wave = db.scalar(select(PickWave).where(PickWave.id == wave_id, PickWave.tenant_id == user.tenant_id))
    if not wave or wave.status not in {"released", "picking"}:
        raise HTTPException(404 if not wave else 409, "Pick wave is not open")
    allocation = db.scalar(select(PickAllocation).where(PickAllocation.id == body.allocation_id,
        PickAllocation.wave_id == wave.id))
    if not allocation:
        raise HTTPException(404, "Pick allocation not found in this wave")
    if allocation.picked_qty + body.quantity > allocation.quantity:
        raise HTTPException(409, "Picked quantity exceeds the reserved allocation")
    allocation.picked_qty += body.quantity
    line = db.get(OMSOrderLine, allocation.order_line_id)
    line.picked_qty += body.quantity
    wave.status = "picking"
    db.flush()
    allocations = db.scalars(select(PickAllocation).where(PickAllocation.wave_id == wave.id)).all()
    if all(x.picked_qty == x.quantity for x in allocations):
        wave.status = "picked"
        for order in db.scalars(select(OMSOrder).where(OMSOrder.wave_id == wave.id)).all():
            order.status = "picked"
    db.commit()
    db.refresh(wave)
    return wave_dict(wave, db)


@app.post("/api/v1/oms/orders/{order_id}/ship")
def ship_oms_order(order_id: str, body: ShipOrderIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    order = db.scalar(select(OMSOrder).where(OMSOrder.id == order_id, OMSOrder.tenant_id == user.tenant_id).with_for_update())
    if not order:
        raise HTTPException(404, "OMS order not found")
    if order.status != "picked":
        raise HTTPException(409, "All wave allocations must be picked before shipment")
    allocations = db.scalars(select(PickAllocation).where(PickAllocation.order_id == order.id).with_for_update()).all()
    for allocation in allocations:
        if allocation.picked_qty != allocation.quantity:
            raise HTTPException(409, "Order has unpicked items")
    for allocation in allocations:
        lot = db.scalar(select(InventoryLot).where(InventoryLot.id == allocation.lot_id,
            InventoryLot.tenant_id == user.tenant_id).with_for_update())
        line = db.get(OMSOrderLine, allocation.order_line_id)
        if not lot or lot.quantity < allocation.quantity or lot.reserved_qty < allocation.quantity:
            raise HTTPException(409, "Reserved FIFO stock changed; shipment stopped")
        lot.quantity -= allocation.quantity
        lot.reserved_qty -= allocation.quantity
        event = Operation(tenant_id=user.tenant_id, external_ref=f"oms-ship:{order.id}:{allocation.id}",
            actor_id=user.id, employee_no=user.employee_no, action="ship", sku=line.sku,
            quantity=-allocation.quantity, doc_ref=order.external_ref, client_code=order.client_code,
            location=db.get(WarehouseLocation, allocation.location_id).code,
            notes=f"OMS {order.channel}; tracking={body.tracking_no}")
        db.add(event)
        db.flush()
        db.add(Outbox(tenant_id=user.tenant_id, operation_id=event.id))
    total = sum(db.get(OMSOrderLine, x.order_line_id).quantity for x in allocations)
    for line in db.scalars(select(OMSOrderLine).where(OMSOrderLine.order_id == order.id)).all():
        sku = db.get(SKU, line.sku_id)
        if sku.on_hand < line.quantity:
            raise HTTPException(409, f"Insufficient total stock for {line.sku}")
        sku.on_hand -= line.quantity
    order.status, order.tracking_no = "shipped", body.tracking_no
    db.commit()
    return {**order_dict(order, db), "shipped_units": total}


@app.post("/api/v1/admin/demo-data")
def seed_demo_data(user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    """Idempotently add clearly named, removable WMS/OMS exercise data to this tenant."""
    tenant_id = user.tenant_id
    locations_data = [
        ("RCV-01", "收货暂存位", "receiving", 0), ("RES-A01", "储存区 A 01", "storage", 0),
        ("RES-A02", "储存区 A 02", "storage", 0), ("PICK-A01", "拣选区 A 01", "pick", 10),
        ("PICK-A02", "拣选区 A 02", "pick", 20), ("PACK-01", "复核打包位", "packing", 0),
        ("SHIP-01", "出库交接位", "shipping", 0), ("RET-01", "退货待检位", "returns", 0),
        ("QUAR-01", "质检隔离位", "quarantine", 0), ("DOCK-01", "车辆泊位 01", "dock", 0)]
    locations = {}
    for code, name, zone, sequence in locations_data:
        row = db.scalar(select(WarehouseLocation).where(WarehouseLocation.tenant_id == tenant_id, WarehouseLocation.code == code))
        if not row:
            row = WarehouseLocation(tenant_id=tenant_id, code=code, name=name, zone_type=zone,
                pick_sequence=sequence, priority=50, capacity_units=500)
            db.add(row)
            db.flush()
        locations[code] = row
    sku = db.scalar(select(SKU).where(SKU.tenant_id == tenant_id, SKU.sku == "DEMO-FIFO-001"))
    if not sku:
        sku = SKU(tenant_id=tenant_id, sku="DEMO-FIFO-001", title="演示咖啡滤纸 100 片",
            barcode="DEMO-1000001", fnsku="DEMO-FNSKU-001", client_code="DEMO-CLIENT",
            location="PICK-A01", on_hand=0)
        db.add(sku)
        db.flush()
        for code, lot_code, received, qty in [
            ("PICK-A01", "DEMO-LOT-PICK-OLD", utcnow() - timedelta(days=32), 6),
            ("RES-A01", "DEMO-LOT-2026-09", utcnow() - timedelta(days=40), 20),
            ("RES-A02", "DEMO-LOT-2026-10", utcnow() - timedelta(days=12), 35)]:
            db.add(InventoryLot(tenant_id=tenant_id, sku_id=sku.id, location_id=locations[code].id,
                lot_code=lot_code, received_at=received, quantity=qty))
            sku.on_hand += qty
    rule = db.scalar(select(ReplenishmentRule).where(ReplenishmentRule.tenant_id == tenant_id, ReplenishmentRule.sku_id == sku.id))
    if not rule:
        db.add(ReplenishmentRule(tenant_id=tenant_id, sku_id=sku.id, pick_min=10, pick_max=20))
    order = db.scalar(select(OMSOrder).where(OMSOrder.tenant_id == tenant_id, OMSOrder.external_ref == "DEMO-OMS-10001"))
    if not order:
        order = OMSOrder(tenant_id=tenant_id, external_ref="DEMO-OMS-10001", client_code="DEMO-CLIENT",
            channel="amazon", ship_to_name="Demo Customer", ship_to_country="DE")
        db.add(order)
        db.flush()
        db.add(OMSOrderLine(order_id=order.id, sku_id=sku.id, sku=sku.sku, quantity=8))
    demo_profile = db.scalar(select(OrderServiceProfile).where(OrderServiceProfile.order_id == order.id))
    if not demo_profile:
        demo_profile = OrderServiceProfile(order_id=order.id, platform_service="standard")
        db.add(demo_profile)
    demo_profile.platform_service, demo_profile.operation_type, demo_profile.fulfillment_mode = "standard", "parcel_outbound", "warehouse"
    demo_profile.service_notes = "DEMO warehouse pick-wave exercise"
    service_orders = []
    for service in ["FBA", "快转", "FBC", "FBE", "MSF", "MCF", "VC", "VFLEX"]:
        ref = f"DEMO-SVC-{service.upper()}-001"
        sample = db.scalar(select(OMSOrder).where(OMSOrder.tenant_id == tenant_id, OMSOrder.external_ref == ref))
        if not sample:
            sample = OMSOrder(tenant_id=tenant_id, external_ref=ref, client_code="DEMO-CLIENT",
                channel="manual", ship_to_name="Demo Recipient", ship_to_country="DE")
            db.add(sample)
            db.flush()
            db.add(OMSOrderLine(order_id=sample.id, sku_id=sku.id, sku=sku.sku, quantity=1))
        profile = db.scalar(select(OrderServiceProfile).where(OrderServiceProfile.order_id == sample.id))
        if not profile:
            profile = OrderServiceProfile(order_id=sample.id, platform_service=service.upper()[:40])
            db.add(profile)
        operation_type, fulfillment_mode, _ = resolve_service_profile(service, "parcel_outbound", "warehouse")
        profile.operation_type, profile.fulfillment_mode = operation_type, fulfillment_mode
        profile.service_notes = "DEMO only; confirm exact platform/service mapping before live use"
        service_orders.append(ref)
    connector_specs = [
        ("DEMO Amazon", "amazon", ["FBA", "MCF", "VC", "VFLEX"]),
        ("DEMO Marketplace Services", "generic_marketplace", ["FBC", "FBE", "MSF"]),
        ("DEMO Parcel Carrier", "generic_carrier", ["快转", "parcel", "return"]),
    ]
    for name, provider, service_types in connector_specs:
        connector = db.scalar(select(ChannelConnector).where(ChannelConnector.tenant_id == tenant_id,
            ChannelConnector.name == name))
        if not connector:
            db.add(ChannelConnector(tenant_id=tenant_id, name=name, provider=provider,
                service_types_json=json.dumps(service_types, ensure_ascii=False),
                sync_modes_json=json.dumps(["pull", "push", "webhook"]), state="demo_unconnected",
                config_json=json.dumps({"demo": True, "mapping_review_required": True}, ensure_ascii=False)))
    db.commit()
    return {"created": True, "demo_prefix": "DEMO-", "sku": sku.sku,
        "orders": [order.external_ref, *service_orders], "locations": list(locations),
        "demo_connectors": [x[0] for x in connector_specs],
        "service_codes": ["快转", "FBA", "FBC", "FBE", "MSF", "MCF", "VC", "VFLEX"],
        "instructions": ["释放 DEMO-OMS-10001；6 件拣选库存会提示补货。",
            "执行补货建议，将最早批次从 RES-A01 补到 PICK-A01。",
            "再次释放订单、生成波次、按路径拣货并出库。",
            "DEMO connectors are templates only; add each provider's real credentials and mapping before live sync."]}


def bootstrap() -> None:
    """Create the first isolated warehouse admin once, only when explicitly configured."""
    Base.metadata.create_all(engine)
    slug, username, password = (os.getenv(k, "") for k in ("WMS_BOOTSTRAP_TENANT", "WMS_BOOTSTRAP_ADMIN", "WMS_BOOTSTRAP_PASSWORD"))
    if not (slug and username and password):
        return
    if len(password) < 12:
        raise RuntimeError("WMS_BOOTSTRAP_PASSWORD must be at least 12 characters")
    if WMS_INSTANCE_SLUG and slug.strip().lower() != WMS_INSTANCE_SLUG:
        raise RuntimeError("WMS_BOOTSTRAP_TENANT must match WMS_INSTANCE_SLUG for this warehouse instance")
    with SessionLocal() as db:
        if db.scalar(select(Tenant).where(Tenant.slug == slug.strip().lower())):
            return
        tenant = Tenant(slug=slug.strip().lower(), name=os.getenv("WMS_BOOTSTRAP_TENANT_NAME", slug))
        db.add(tenant)
        db.flush()
        db.add(User(tenant_id=tenant.id, username=username, display_name="Warehouse administrator", password_hash=pwd.hash(password), role="admin"))
        db.commit()


bootstrap()
