"""Independent, multi-tenant warehouse service with an ERP event outbox."""
from __future__ import annotations

import asyncio
import base64
import csv
import hashlib
import hmac
import html
import io
import json
import math
import os
import re
import secrets
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

import httpx
import jwt
from cryptography.fernet import Fernet, InvalidToken
from fastapi import Depends, FastAPI, Header, HTTPException, Query, status
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from passlib.context import CryptContext
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import (BigInteger, Boolean, Date, DateTime, ForeignKey, Integer, String, Text,
                        UniqueConstraint, create_engine, func, inspect, or_, select, text, true, update)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def as_utc(value: datetime) -> datetime:
    """SQLite drops timezone metadata; treat naive persisted timestamps as UTC."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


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
# HR (account source) address: the login page offers "sign in with the group account" when set
WMS_HR_URL = os.getenv("WMS_HR_URL", "").strip().rstrip("/")
if WMS_HR_URL and not (WMS_HR_URL.startswith("https://") or WMS_HR_URL.startswith("http://localhost")):
    WMS_HR_URL = ""
# Explicit opt-out for local development/tests only; never set in a deployed warehouse.
WMS_ALLOW_INSECURE_DEV = os.getenv("WMS_ALLOW_INSECURE_DEV", "") == "1"
if len(JWT_SECRET.encode()) < 32 and not WMS_ALLOW_INSECURE_DEV:
    raise RuntimeError("WMS_JWT_SECRET must be set to at least 32 bytes (set WMS_ALLOW_INSECURE_DEV=1 only for local development)")
if FERNET_KEY:
    try:
        Fernet(FERNET_KEY.encode())
    except (ValueError, TypeError):
        raise RuntimeError("WMS_ENCRYPTION_KEY is not a valid Fernet key")
elif not WMS_ALLOW_INSECURE_DEV:
    raise RuntimeError("WMS_ENCRYPTION_KEY must be set (set WMS_ALLOW_INSECURE_DEV=1 only for local development)")
# event_id / external_ref prefixes the service writes itself; client scans may not use them.
RESERVED_EVENT_PREFIXES = ("flow-submit:", "task:", "oms-ship:", "replenish:")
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
    # 对接 HR 系统 (pairing code pasted in 系统设置): the HR address this warehouse pushes to and the
    # single-sign-on secret shared with it. Empty → the deployment-wide env values still apply.
    hr_url: Mapped[str] = mapped_column(String(300), default="")
    hr_sso_secret_ciphertext: Mapped[str] = mapped_column(Text, default="")
    hr_linked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # 平台开通 (contract P1, ext/platform.py — HR opens and updates the warehouse through the platform API):
    # wms_mode labour / hub / stock ('' = set up by hand before modes existed); active False = 停用 (logins, sign-on and
    # the background loops stop for this warehouse, every record is kept); managed_by 'hr' = created or adopted by HR,
    # '' or 'manual' = set up by hand (manage.py, WMS_BOOTSTRAP_*), which the platform API only takes over with adopt.
    wms_mode: Mapped[str] = mapped_column(String(10), default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    managed_by: Mapped[str] = mapped_column(String(10), default="")


TENANT_INACTIVE = "这个仓的 WMS 已停用"


def tenant_inactive(tenant: Optional["Tenant"]) -> bool:
    """停用 by the platform API (POST /api/v1/platform/tenants/{slug}/deactivate); None (a row from before the column) is active."""
    return tenant is not None and tenant.active is False


# ── 模式与自营开关（docs/实施总计划_打卡人员与WMS.md 0.10 / K14）─────────────────
# The WMS never bills: billing lives in HR only. Everything that faces sellers or keeps our own stock — fees and
# balances, storage accrual, carrier labels, shop platforms, seller webhooks, the client (seller) role, demo data, the
# stock leg of /api/v1/scans — runs only when own_stock_enabled(): mode 'stock' AND the deployment switch
# WMS_ALLOW_STOCK=1 (tests and demos; never set in production, Q13). tenant_mode(): an explicit wms_mode wins; an empty
# one (set up by hand before modes existed) takes the wms_mode of the HR snapshot (HR sends it since 0.10); without one
# (never paired, or an older HR) it counts as 'stock' only with WMS_ALLOW_STOCK, else 'hub' — so in production nothing
# bills, whatever is stored (billing may be too low or blocked, never too high). ext/hrsync.apply_hr_jobs keeps its
# literal check.
WMS_MODES = ("labour", "hub", "stock")
OWN_STOCK_OFF = "本仓是甲方仓作业模式：这项功能以仓库方为准（WMS 不计费、不面对卖家、不出面单）"
CLIENT_ROLE_OFF = "本仓是甲方仓作业模式：卖家账号已停用，请联系仓库方"


def allow_stock() -> bool:
    """Deployment switch for own-stock (自营仓) behaviour; read on every call so a test can switch it."""
    return os.getenv("WMS_ALLOW_STOCK", "").strip() == "1"


def tenant_mode(db: Session, tenant: Optional["Tenant"]) -> str:
    """labour / hub / stock — the mode this warehouse runs in (see the block comment above)."""
    mode = ((tenant.wms_mode if tenant is not None else "") or "").strip().lower()
    if mode in WMS_MODES:
        return mode
    if tenant is not None:
        from ext import hrsync  # late import: ext.hrsync imports main
        mode = str(hrsync.snapshot_payload(hrsync.current_snapshot(db, tenant.id)).get("wms_mode") or "").strip().lower()
        if mode in WMS_MODES:
            return mode
    return "stock" if allow_stock() else "hub"


def own_stock_enabled(db: Session, tenant: Any) -> bool:
    """Mode 'stock' AND WMS_ALLOW_STOCK=1. tenant: a Tenant or a tenant id. Off → no fees, no seller-facing functions."""
    if not allow_stock():
        return False
    if isinstance(tenant, str):
        tenant = db.get(Tenant, tenant)
    return tenant_mode(db, tenant) == "stock"


def require_own_stock(db: Session, tenant: Any) -> None:
    """409 for an own-stock-only endpoint (demo data, label purchase, seller functions) when the switch is off."""
    if not own_stock_enabled(db, tenant):
        raise HTTPException(409, OWN_STOCK_OFF)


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
    # set for accounts that come from the HR system by single sign-on (no own password)
    hr_user_id: Mapped[str] = mapped_column(String(40), default="", index=True)
    # 阶段 2 人员名单 (docs/HR与WMS仓库打通方案.md 4.1, ext/hrsync.apply_roster): managed_by 'hr_roster' = created or adopted
    # from HR's roster (key: warehouse + employee_no; password sign-in refused, HR is the way in); hr_role = the role on
    # HR's roster (worker / supervisor — both are WMS workers for now); deactivated_by = who switched the account off:
    # 'roster' (no longer on HR's fresh roster; only the roster switches it on again), 'hr' (revoked by HR), 'admin'.
    managed_by: Mapped[str] = mapped_column(String(20), default="")
    hr_role: Mapped[str] = mapped_column(String(20), default="")
    deactivated_by: Mapped[str] = mapped_column(String(20), default="")
    # sessions issued before this moment no longer count (current_user compares the token's iat): set when the roster
    # takes over a local password account and whenever the account is switched off (roster, admin, HR, merged), so a
    # session from before does not come back when the account is switched on again. NULL = no such cut.
    sessions_valid_after: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


ROSTER_MANAGED = "hr_roster"
ROSTER_LOGIN_REFUSED = "这个账号由 HR 管理：请从 HR 进入"
# one answer for an unknown user name, a wrong password and an HR roster account (no known password): no enumeration
LOGIN_FAILED = "用户名或密码不对；工人请从 HR 进入"
SESSION_ENDED = "登录已失效：请重新登录（工人请从 HR 进入）"


def end_sessions(user: "User") -> None:
    """Every session of this account issued until now stops working at its next request (current_user)."""
    user.sessions_valid_after = utcnow()


def unusable_password_hash() -> str:
    """The password hash of an account without a password of its own (HR roster / single sign-on): a fresh random
    secret per account, never kept anywhere."""
    return pwd.hash(secrets.token_urlsafe(32))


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
    # Product master (overseas-warehouse grade): dimensions drive storage fees and pack checks,
    # lot/expiry control drive receiving and FEFO allocation.
    weight_g: Mapped[int] = mapped_column(Integer, default=0)
    length_mm: Mapped[int] = mapped_column(Integer, default=0)
    width_mm: Mapped[int] = mapped_column(Integer, default=0)
    height_mm: Mapped[int] = mapped_column(Integer, default=0)
    lot_control: Mapped[bool] = mapped_column(Boolean, default=False)
    expiry_control: Mapped[bool] = mapped_column(Boolean, default=False)
    min_shelf_life_days: Mapped[int] = mapped_column(Integer, default=0)
    is_kit: Mapped[bool] = mapped_column(Boolean, default=False)
    hazmat: Mapped[bool] = mapped_column(Boolean, default=False)
    declared_value_minor: Mapped[int] = mapped_column(BigInteger, default=0)
    hs_code: Mapped[str] = mapped_column(String(20), default="")  # customs tariff number for non-EU labels
    origin_country: Mapped[str] = mapped_column(String(2), default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)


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


class DockAppointment(Base):
    """Inbound vehicle/container appointment and dock assignment timeline."""
    __tablename__ = "wms_dock_appointments"
    __table_args__ = (UniqueConstraint("tenant_id", "appointment_no", name="uq_wms_dock_appointment_no"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    appointment_no: Mapped[str] = mapped_column(String(80), index=True)
    vehicle_no: Mapped[str] = mapped_column(String(80), default="")
    container_no: Mapped[str] = mapped_column(String(80), default="")
    carrier_name: Mapped[str] = mapped_column(String(120), default="")
    cargo_type: Mapped[str] = mapped_column(String(40), default="container")
    expected_pallets: Mapped[int] = mapped_column(Integer, default=0)
    scheduled_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    scheduled_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    actual_arrival: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    arrived_by: Mapped[Optional[str]] = mapped_column(ForeignKey("wms_users.id"), nullable=True)
    dock_assigned_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    dock_assigned_by: Mapped[Optional[str]] = mapped_column(ForeignKey("wms_users.id"), nullable=True)
    actual_departure: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_by: Mapped[Optional[str]] = mapped_column(ForeignKey("wms_users.id"), nullable=True)
    dock_code: Mapped[str] = mapped_column(String(80), default="", index=True)
    status: Mapped[str] = mapped_column(String(24), default="scheduled", index=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(ForeignKey("wms_users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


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


class BulkImportJob(Base):
    """Preview/commit ledger for department-specific CSV task imports."""
    __tablename__ = "wms_bulk_import_jobs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    module_code: Mapped[str] = mapped_column(String(40), index=True)
    file_name: Mapped[str] = mapped_column(String(180), default="import.csv")
    status: Mapped[str] = mapped_column(String(24), default="previewed", index=True)
    total_rows: Mapped[int] = mapped_column(Integer, default=0)
    valid_rows: Mapped[int] = mapped_column(Integer, default=0)
    rejected_rows: Mapped[int] = mapped_column(Integer, default=0)
    valid_payload_json: Mapped[str] = mapped_column(Text, default="[]")
    row_results_json: Mapped[str] = mapped_column(Text, default="[]")
    created_by: Mapped[str] = mapped_column(ForeignKey("wms_users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    committed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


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
    # False = one SKU per bin (putaway into an occupied bin of another SKU is blocked).
    allow_mixed_sku: Mapped[bool] = mapped_column(Boolean, default=True)
    frozen: Mapped[bool] = mapped_column(Boolean, default=False)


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
    expiry_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True, index=True)
    hold_reason: Mapped[str] = mapped_column(String(240), default="")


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
    # b2c (一件代发) / b2b / fba / wfs / temu / transfer / self_pickup
    order_type: Mapped[str] = mapped_column(String(20), default="b2c", index=True)
    ship_to_street: Mapped[str] = mapped_column(String(240), default="")
    ship_to_city: Mapped[str] = mapped_column(String(120), default="")
    ship_to_zip: Mapped[str] = mapped_column(String(20), default="")
    ship_to_state: Mapped[str] = mapped_column(String(80), default="")
    ship_to_phone: Mapped[str] = mapped_column(String(40), default="")
    ship_to_email: Mapped[str] = mapped_column(String(160), default="")
    carrier_channel: Mapped[str] = mapped_column(String(60), default="")
    platform_shipment_id: Mapped[str] = mapped_column(String(120), default="")  # FBA / WFS shipment id
    priority: Mapped[int] = mapped_column(Integer, default=50)
    source_connection_id: Mapped[str] = mapped_column(String(36), default="", index=True)  # platform shop it came from
    platform_order_id: Mapped[str] = mapped_column(String(120), default="")  # order id on that platform
    platform_meta: Mapped[str] = mapped_column(Text, default="")  # platform line ids / marketplace for the shipment confirmation
    intercept_status: Mapped[str] = mapped_column(String(20), default="none", index=True)  # none/requested/intercepted
    hold_reason: Mapped[str] = mapped_column(String(240), default="")
    cancel_reason: Mapped[str] = mapped_column(String(240), default="")
    cutoff_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    packed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    shipped_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    expected_weight_g: Mapped[int] = mapped_column(Integer, default=0)
    actual_weight_g: Mapped[int] = mapped_column(Integer, default=0)
    box_count: Mapped[int] = mapped_column(Integer, default=0)


class OMSOrderLine(Base):
    __tablename__ = "wms_oms_order_lines"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    order_id: Mapped[str] = mapped_column(ForeignKey("wms_oms_orders.id"), index=True)
    sku_id: Mapped[str] = mapped_column(ForeignKey("wms_skus.id"), index=True)
    sku: Mapped[str] = mapped_column(String(120), index=True)
    quantity: Mapped[int] = mapped_column(Integer)
    picked_qty: Mapped[int] = mapped_column(Integer, default=0)
    packed_qty: Mapped[int] = mapped_column(Integer, default=0)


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
    # Inbound orders through this connector may only be created for this client.
    # Nullable for connectors created before the column existed; those reject inbound orders
    # until an administrator binds them (PUT /api/v1/connectors/{id}/client).
    client_code: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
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
    state: Mapped[str] = mapped_column(String(40), default="accepted", index=True)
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


class RequestDedupe(Base):
    """Client-supplied event IDs for retryable non-scan actions (pick confirm, replenishment)."""
    __tablename__ = "wms_request_dedupe"
    __table_args__ = (UniqueConstraint("tenant_id", "scope", "event_id", name="uq_wms_request_dedupe"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    scope: Mapped[str] = mapped_column(String(40))
    event_id: Mapped[str] = mapped_column(String(160))
    fingerprint: Mapped[str] = mapped_column(String(64), default="")
    result_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Inbound(BaseModel):
    tenant_slug: str = Field(min_length=2, max_length=80)
    username: str
    password: str


BULK_MODULES: dict[str, dict[str, Any]] = {
    "headhaul": {"department": "头程运输", "title": "头程运输作业", "kind": "transfer",
        "fields": ["container_no", "carrier", "service", "origin", "destination", "eta", "package_count", "weight_kg"],
        "required": ["container_no", "origin", "destination"]},
    "customs": {"department": "清关", "title": "清关协同作业", "kind": "service",
        "fields": ["container_no", "clearance_type", "broker_ref", "customs_status", "release_status", "planned_release_at", "package_count"],
        "required": ["container_no", "clearance_type"]},
    "inbound": {"department": "入库收货", "title": "入库收货作业", "kind": "inbound",
        "fields": ["appointment_no", "container_no", "expected_packages", "actual_packages", "dock_code"],
        "required": ["appointment_no"]},
    "putaway": {"department": "上架", "title": "上架作业", "kind": "inbound",
        "fields": ["sku", "lot_code", "quantity", "source_location", "target_location"],
        "required": ["sku", "quantity", "target_location"]},
    "inventory": {"department": "理库与盘点", "title": "理库/盘点作业", "kind": "service",
        "fields": ["sku", "location_code", "expected_qty", "counted_qty", "reason"],
        "required": ["sku", "location_code"]},
    "picking": {"department": "拣货", "title": "拣货作业", "kind": "outbound",
        "fields": ["order_ref", "sku", "quantity", "wave_no", "pick_zone"],
        "required": ["order_ref", "sku", "quantity"]},
    "outbound": {"department": "出库交运", "title": "出库交运作业", "kind": "outbound",
        "fields": ["order_ref", "carrier", "service", "package_count", "cutoff_at"],
        "required": ["order_ref"]},
    "returns": {"department": "退货逆向", "title": "退货逆向作业", "kind": "return",
        "fields": ["return_ref", "channel", "sku", "quantity", "condition", "disposition"],
        "required": ["return_ref", "sku", "quantity", "condition"]},
    "destruction": {"department": "销毁处理", "title": "销毁处理作业", "kind": "service",
        "fields": ["disposal_ref", "sku", "quantity", "reason", "approved_by", "scheduled_at"],
        "required": ["disposal_ref", "sku", "quantity", "reason", "approved_by"]},
    "claims": {"department": "售后理赔", "title": "售后理赔跟进", "kind": "service",
        "fields": ["claim_ref", "claim_type", "source_ref", "sku", "quantity", "claim_amount", "currency", "deadline", "reason"],
        "required": ["claim_ref", "claim_type", "source_ref", "reason"]},
}
BULK_COMMON_FIELDS = ["work_ref", "client_code", "priority", "due_at", "assigned_employee_no", "notes"]
BULK_OUTPUT_FIELDS = ["task_status", "created_at", "updated_at"]
BULK_DATA_EXPORTS = {
    "headhaul": [("appointments", "预约 / 垛口记录")],
    "customs": [],
    "inbound": [("operations_receipt", "收货扫描记录")],
    "putaway": [("operations_putaway", "上架扫描记录"), ("inventory_lots", "批次 / 库位库存")],
    "inventory": [("inventory", "产品库存"), ("inventory_lots", "批次 / 库位库存"), ("flow_pool", "盘点流转池")],
    "picking": [("pick_allocations", "波次拣货明细")],
    "outbound": [("oms_orders", "OMS 出库订单"), ("shipments", "发运 / 运单记录")],
    "returns": [("operations_returns", "退货扫描记录")],
    "destruction": [],
    "claims": [("billing_documents", "账单 / 费用记录")],
}


class BulkImportPreviewIn(BaseModel):
    module_code: str = Field(min_length=2, max_length=40)
    file_name: str = Field(default="import.csv", max_length=180)
    csv_text: str = Field(min_length=1, max_length=5_000_000)


class BulkImportCommitIn(BaseModel):
    confirm: bool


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

    @field_validator("event_id")
    @classmethod
    def event_id_not_reserved(cls, value: str) -> str:
        if value.lower().startswith(RESERVED_EVENT_PREFIXES):
            raise ValueError("event_id uses a prefix reserved for system events")
        return value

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


class HrLinkIn(BaseModel):
    """对接码 generated in HR (客户仓 WMS → 生成对接码): base64url JSON, pasted once."""
    code: str = Field(min_length=20, max_length=20000)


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


class DockAppointmentIn(BaseModel):
    vehicle_no: str = Field(min_length=1, max_length=80)
    container_no: str = Field(default="", max_length=80)
    carrier_name: str = Field(default="", max_length=120)
    cargo_type: str = Field(default="container", max_length=40)
    expected_pallets: int = Field(default=0, ge=0, le=10000)
    scheduled_start: datetime
    scheduled_end: datetime
    notes: str = Field(default="", max_length=1000)

    @field_validator("cargo_type")
    @classmethod
    def supported_cargo_type(cls, value: str) -> str:
        if value not in {"container", "truck", "parcel", "pallet", "other"}:
            raise ValueError("Unsupported inbound vehicle type")
        return value


class DockAssignmentIn(BaseModel):
    dock_code: str = Field(min_length=1, max_length=80)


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
    client_code: str = Field(min_length=1, max_length=100)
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
    # Optional but recommended: a client-generated ID that makes retries of the same pick safe.
    event_id: str = Field(default="", max_length=160)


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


# ── 对接 HR 系统: per-warehouse values pasted from the pairing code, env values as the fallback ──
_LOCALHOST_URL = re.compile(r"^http://localhost(:\d+)?(/|$)")


def _valid_hr_url(url: str) -> bool:
    """https anywhere; plain http only for a real localhost (not localhost.example.com)."""
    return url.startswith("https://") or bool(_LOCALHOST_URL.match(url))


def hr_base_url(tenant: Optional["Tenant"]) -> str:
    """HR address for this warehouse: pasted with the pairing code, else WMS_HR_URL (older deployments)."""
    return (tenant.hr_url if tenant and tenant.hr_url else WMS_HR_URL).rstrip("/")


def hr_ingest_url(tenant: Optional["Tenant"]) -> str:
    """Where this warehouse's work events go: the paired HR, else ERP_INGEST_URL (older deployments)."""
    if tenant and tenant.hr_url:
        return tenant.hr_url.rstrip("/") + "/api/v1/ext/operations"
    return ERP_INGEST_URL


def decode_pairing_code(code: str) -> dict:
    """base64url(JSON) from HR → checked dict; every problem is a 422 the admin can act on."""
    raw = "".join(str(code or "").split())
    try:
        data = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode())
    except Exception:
        raise HTTPException(422, "对接码不完整或被改动过：请回到 HR → 客户仓 WMS，点「生成对接码」重新复制整串")
    if not isinstance(data, dict) or data.get("v") != 1:
        raise HTTPException(422, "对接码版本不对：请在 HR 里重新生成一个")
    hr_url = str(data.get("hr_url") or "").strip().rstrip("/")
    if not _valid_hr_url(hr_url):
        raise HTTPException(422, "对接码里的 HR 地址不是 https://…：请在 HR 服务器设置 PUBLIC_URL 后重新生成")
    warehouse_code = str(data.get("warehouse_code") or "").strip()
    ingest_key = str(data.get("ingest_key") or "").strip()
    sso_secret = str(data.get("sso_secret") or "").strip()
    if not warehouse_code or len(ingest_key) < 20:
        raise HTTPException(422, "对接码缺少仓库代码或推送密钥：请在 HR 里重新生成")
    if len(sso_secret) < 32:
        raise HTTPException(422, "对接码里的单点登录密钥太短：请在 HR 里重新生成")
    tenant_slug = str(data.get("tenant_slug") or "").strip().lower()
    instance_name = str(data.get("instance_name") or "").strip()
    if len(hr_url) > 300 or len(warehouse_code) > 80 or len(tenant_slug) > 80 or len(instance_name) > 160 or len(ingest_key) > 200 or len(sso_secret) > 200:
        raise HTTPException(422, "对接码里的字段过长，不像是 HR 生成的：请在 HR 里重新生成")
    return {"hr_url": hr_url, "tenant_slug": tenant_slug, "warehouse_code": warehouse_code,
            "instance_name": instance_name, "ingest_key": ingest_key, "sso_secret": sso_secret,
            "issued_at": str(data.get("issued_at") or "")[:40]}


def hr_ping(hr_url: str, ingest_key: str) -> dict:
    """Try the key against HR once; a failure is reported to the admin, never raised."""
    try:
        response = httpx.get(f"{hr_url.rstrip('/')}/api/v1/ext/ping", headers={"X-API-Key": ingest_key}, timeout=10)
    except Exception as exc:
        return {"ok": False, "error": f"连不上 HR（{hr_url}）：{str(exc)[:200]}"}
    if response.status_code >= 300:
        detail = ""
        try:
            detail = str(response.json().get("detail") or "")
        except Exception:
            detail = response.text[:200]
        return {"ok": False, "error": f"HR 拒绝了这把密钥（{response.status_code}）{(': ' + detail) if detail else ''}"}
    try:
        body = response.json()
    except Exception:
        body = {}
    return {"ok": True, "source": body.get("source", ""), "scopes": sorted((body.get("scopes") or {}).keys())}


def _hr_link_status(db: Session, tenant: "Tenant") -> dict:
    counts = {state: db.scalar(select(func.count()).select_from(Outbox).where(Outbox.tenant_id == tenant.id, Outbox.state == state)) or 0
              for state in ("pending", "blocked")}
    # of the blocked ones: refused by HR inside a 200 (the person was not at this warehouse on the work date …)
    counts["rejected"] = db.scalar(select(func.count()).select_from(Outbox).where(
        Outbox.tenant_id == tenant.id, Outbox.state == "blocked", Outbox.last_error.startswith(HR_REJECTED))) or 0
    last = db.scalar(select(func.max(Outbox.sent_at)).where(Outbox.tenant_id == tenant.id, Outbox.state == "sent"))
    sso_env = len(os.getenv("WMS_SSO_SECRET", "")) >= 32
    # managed_by 'hr' = opened by HR through the platform API: pairing code, 断开 and the manual ERP key answer 409 here
    return {"linked": bool(tenant.hr_url), "managed_by": tenant.managed_by or "", "hr_url": hr_base_url(tenant),
            "warehouse_code": tenant.erp_warehouse_code or "",
            "instance_name": "", "linked_at": as_utc(tenant.hr_linked_at).isoformat() if tenant.hr_linked_at else None,
            "sso_ready": bool(tenant.hr_sso_secret_ciphertext) or sso_env, "ingest_url": hr_ingest_url(tenant),
            "ingest_key_set": bool(tenant.erp_key_ciphertext),
            "env_fallback": {"hr_url": not tenant.hr_url and bool(WMS_HR_URL), "sso": not tenant.hr_sso_secret_ciphertext and sso_env,
                             "ingest": not tenant.hr_url and bool(ERP_INGEST_URL)},
            "outbox": {"pending": counts["pending"], "blocked": counts["blocked"], "rejected": counts["rejected"],
                       "sent_last": last.isoformat() if last else None}}


def make_token(user: User) -> str:
    if not JWT_SECRET:
        raise HTTPException(503, "WMS_JWT_SECRET is not configured")
    now = utcnow()
    # iat to the microsecond (a JSON number): a session issued in the same second as a cut (User.sessions_valid_after)
    # is told apart from one issued after it
    return jwt.encode({"sub": user.id, "tenant": user.tenant_id, "role": user.role,
                       "iat": now.timestamp(), "exp": now + timedelta(hours=10)}, JWT_SECRET, algorithm="HS256")


def session_ended(user: User, payload: dict) -> bool:
    """True when the token was issued before the account's sessions_valid_after (adopted by the roster, switched off)."""
    if user.sessions_valid_after is None:
        return False
    try:
        issued = float(payload.get("iat"))
    except (TypeError, ValueError):
        return True
    return issued < as_utc(user.sessions_valid_after).timestamp()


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
    if session_ended(user, payload):  # issued before the roster took the account over, or before a switch-off
        raise HTTPException(401, SESSION_ENDED)
    tenant = db.get(Tenant, user.tenant_id)
    if tenant_inactive(tenant):  # 停用 ends open sessions at their next request, not after 10 h
        raise HTTPException(401, TENANT_INACTIVE)
    if user.role == "client" and not own_stock_enabled(db, tenant):  # 0.10: seller sessions end at their next request
        raise HTTPException(401, CLIENT_ROLE_OFF)
    return user


def tenant_query(db: Session, model, user: User):
    return db.scalars(select(model).where(model.tenant_id == user.tenant_id))


def require_roles(*roles: str):
    def check(user: User = Depends(current_user)):
        if user.role not in roles:
            raise HTTPException(403, "This action is not available for your role")
        return user
    return check


def zpl_safe(value: Any, limit: int = 100) -> str:
    """Strip ZPL command/control prefixes so data fields cannot inject printer commands."""
    return str(value).replace("^", " ").replace("~", " ")[:limit]


def keys_match(expected: str, supplied: str) -> bool:
    return hmac.compare_digest(expected.encode("utf-8"), (supplied or "").encode("utf-8"))


def adjust_lot_quantity(db: Session, lot_id: str, delta: int) -> None:
    """Atomic lot balance change; a decrease never goes below the reserved quantity."""
    statement = update(InventoryLot).where(InventoryLot.id == lot_id)
    if delta < 0:
        statement = statement.where(InventoryLot.quantity - InventoryLot.reserved_qty >= -delta)
    result = db.execute(statement.values(quantity=InventoryLot.quantity + delta))
    if result.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "Lot stock changed while this operation was running; retry it")


STOCK_ZONES = {"receiving", "storage", "pick", "returns", "quarantine"}
OPEN_FLOW_STATUSES = ("pending_review", "ready_to_submit")


def sku_has_lots(db: Session, tenant_id: str, sku_id: str) -> bool:
    return bool(db.scalar(select(InventoryLot.id).where(
        InventoryLot.tenant_id == tenant_id, InventoryLot.sku_id == sku_id).limit(1)))


def count_book(db: Session, tenant_id: str, sku: SKU, scope_location: str, lock: bool = False) -> int:
    """Book quantity a count is compared with: lots at the counted bin, or the SKU total."""
    if not scope_location:
        return sku.on_hand
    loc = db.scalar(select(WarehouseLocation).where(WarehouseLocation.tenant_id == tenant_id,
        WarehouseLocation.code == scope_location))
    if not loc:
        raise HTTPException(422, "Count location is not a known warehouse location")
    statement = select(InventoryLot).where(InventoryLot.tenant_id == tenant_id,
        InventoryLot.sku_id == sku.id, InventoryLot.location_id == loc.id)
    if lock:
        statement = statement.with_for_update()
    return sum(x.quantity for x in db.scalars(statement).all())


def post_count_delta_to_lots(db: Session, tenant_id: str, sku: SKU, scope_location: str,
                             delta: int, lot_ref: str) -> None:
    """Keep lot balances consistent with an approved count adjustment of SKU.on_hand."""
    if not delta or not sku_has_lots(db, tenant_id, sku.id):
        return
    loc = db.scalar(select(WarehouseLocation).where(WarehouseLocation.tenant_id == tenant_id,
        WarehouseLocation.code == scope_location)) if scope_location else None
    if delta < 0:
        statement = select(InventoryLot).where(InventoryLot.tenant_id == tenant_id,
            InventoryLot.sku_id == sku.id, InventoryLot.quantity > InventoryLot.reserved_qty)
        if loc:
            statement = statement.where(InventoryLot.location_id == loc.id)
        lots = db.scalars(statement.order_by(InventoryLot.received_at, InventoryLot.lot_code).with_for_update()).all()
        if sum(x.quantity - x.reserved_qty for x in lots) < -delta:
            db.rollback()
            raise HTTPException(409, "Count loss exceeds unreserved lot stock at the counted location; release pick reservations first")
        remaining = -delta
        for lot in lots:
            used = min(remaining, lot.quantity - lot.reserved_qty)
            if used <= 0:
                continue
            adjust_lot_quantity(db, lot.id, -used)
            remaining -= used
            if not remaining:
                break
        return
    if not loc:
        loc = db.scalar(select(WarehouseLocation).where(WarehouseLocation.tenant_id == tenant_id,
            WarehouseLocation.code == sku.location, WarehouseLocation.zone_type.in_(STOCK_ZONES)))
    if not loc:
        newest = db.scalar(select(InventoryLot).where(InventoryLot.tenant_id == tenant_id,
            InventoryLot.sku_id == sku.id).order_by(InventoryLot.received_at.desc()).limit(1))
        loc = db.get(WarehouseLocation, newest.location_id)
    target = db.scalar(select(InventoryLot).where(InventoryLot.tenant_id == tenant_id,
        InventoryLot.sku_id == sku.id, InventoryLot.location_id == loc.id)
        .order_by(InventoryLot.received_at.desc()).limit(1))
    if target:
        adjust_lot_quantity(db, target.id, delta)
    else:
        db.add(InventoryLot(tenant_id=tenant_id, sku_id=sku.id, location_id=loc.id,
            lot_code=f"COUNT-{lot_ref}"[:120], quantity=delta))


def request_fingerprint(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()


def find_dedupe(db: Session, tenant_id: str, scope: str, event_id: str, fingerprint: str) -> Optional[RequestDedupe]:
    row = db.scalar(select(RequestDedupe).where(RequestDedupe.tenant_id == tenant_id,
        RequestDedupe.scope == scope, RequestDedupe.event_id == event_id))
    if row and row.fingerprint != fingerprint:
        raise HTTPException(409, "event_id was already used for a different request")
    return row


HR_REJECTED = "HR 拒收："  # last_error prefix of an outbox row HR refused inside a 2xx answer (state blocked, not resent by itself)


def _row_number(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return int(value) if isinstance(value, str) and value.strip().isdigit() else None


def hr_rejected_rows(body: Any, records: list[dict]) -> dict[int, str]:
    """{position in records: HR's reason} for the records HR refused inside a 2xx answer.

    HR's /api/v1/ext/operations (the same handler as /api/v1/ops/ingest, backend/routers/operations.py → ingest_records
    in backend/services/ops_ingest.py) answers 200 with {"created", "duplicates", "unmatched", "errors": [{"row", "error"}]}:
    row is the 1-based position in the request. An error that names an external_ref is matched by it (another record's
    ref is not ours). Created, duplicate and unmatched records are in HR — unmatched ones wait for a person there — and
    count as sent."""
    if not isinstance(body, dict) or not isinstance(body.get("errors"), list):
        return {}
    by_ref = {str(r.get("external_ref")): i for i, r in enumerate(records)}
    out: dict[int, str] = {}
    for err in body["errors"]:
        index: Optional[int] = None
        if isinstance(err, dict):
            reason = str(err.get("error") or err.get("detail") or err.get("message") or "")
            ref, row = err.get("external_ref"), _row_number(err.get("row"))
            if ref not in (None, ""):
                index = by_ref.get(str(ref))
            elif row is not None:
                index = row - 1 if 1 <= row <= len(records) else None
            elif len(records) == 1:
                index = 0
        else:
            reason = str(err or "")
            index = 0 if len(records) == 1 else None
        if index is not None:
            out.setdefault(index, " ".join(reason.split())[:500] or "HR 没有说明原因")
    return out


def report_hr_rejections(db: Session, tenant_id: str, rows: list[tuple[str, str, date, str]]) -> None:
    """One exception for the records of one flush round that HR refused: (outbox id, emp_no, work date, reason)."""
    from ext.common import raise_exception
    by_reason: dict[str, list[str]] = {}
    for _, emp_no, day, reason in rows:
        by_reason.setdefault(reason, []).append(f"工号 {emp_no or '（无）'} · {day:%d.%m.%Y}")
    parts = [f"{reason}（{len(items)} 条：{'、'.join(items[:5])}{' 等' if len(items) > 5 else ''}）" for reason, items in by_reason.items()]
    message = (f"HR 没有收下 {len(rows)} 条作业记录：" + "；".join(parts) + "。这些记录在「系统设置 › 对接 HR 系统」的同步队列里是"
               "「卡住」并写着 HR 的原因，不会自动重发：请 HR 核对这些工号在作业日期那天的家仓或驻场安排，改好后在队列里点「重试」。"
               "在 HR 确认之前，这些作业不会进 HR 的作业记录。")
    key = "hr-rejected:" + hashlib.sha256(",".join(sorted(r[0] for r in rows)).encode()).hexdigest()[:40]
    row = raise_exception(db, tenant_id, "hr_ingest_rejected", message, dedupe_key=key, ref_type="erp_outbox", ref_id=rows[0][0],
                          ref_no=f"{len(rows)} 条", severity="warning")
    if row.status != "open":  # the same records refused again after a retry: open the same exception again
        row.status, row.message, row.resolution, row.resolved_at, row.resolved_by = "open", message[:4000], "", None, ""


def _json_body(response: Any) -> Any:
    try:
        return response.json()
    except Exception:  # noqa: BLE001 - an empty or plain-text answer has no per-record errors
        return None


def business_date(value: datetime) -> date:
    """The warehouse's calendar day of an instant: WMS_TIMEZONE (IANA name, default Europe/Berlin; an unknown name falls
    back to Europe/Berlin). HR checks placements by this day, so a scan at 23:30 UTC in winter belongs to the next day."""
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    try:
        zone = ZoneInfo((os.getenv("WMS_TIMEZONE", "") or "Europe/Berlin").strip())
    except (ZoneInfoNotFoundError, ValueError):
        zone = ZoneInfo("Europe/Berlin")
    return as_utc(value).astimezone(zone).date()


async def flush_outbox_once() -> None:
    rejected: dict[str, list[tuple[str, str, date, str]]] = {}
    with SessionLocal() as db:
        # a 停用 warehouse's events wait (pending, kept) until it is active again
        due = db.scalars(select(Outbox).join(Tenant, Tenant.id == Outbox.tenant_id).where(
            Outbox.state == "pending", Outbox.next_attempt_at <= utcnow(), Tenant.active.is_not(False))
            .order_by(Outbox.next_attempt_at).limit(30)).all()
        for item in due:
            tenant = db.get(Tenant, item.tenant_id)
            op = db.get(Operation, item.operation_id)
            ingest_url = hr_ingest_url(tenant)  # paired HR, else ERP_INGEST_URL
            if not tenant or not op or not tenant.erp_key_ciphertext or not ingest_url:
                item.state = "blocked"
                item.last_error = "未连接 HR 系统：系统设置 → 对接 HR 系统 → 粘贴对接码（或填写 ERP 连接）"
                db.commit()
                continue
            try:
                api_key = decrypt_key(tenant.erp_key_ciphertext)
                # what HR gets for this row (ext.hrjobs.hr_work_event): a stock leg of a VAS order is not work and is
                # skipped; its work event is one per completion with the real quantity (6.2 #11)
                from ext.hrjobs import hr_work_event
                work = hr_work_event(op)
                if work is None:
                    item.state, item.last_error = "skipped", "库存流水（增值服务出 / 入库的一条腿），不是作业事件：按完成事件计件"
                    db.commit()
                    continue
                # Strict work-scope allowlist: never export customer, cargo, bin, shipment,
                # order, or free-text note fields from a partner WMS into the ERP.
                data = {"records": [{"external_ref": f"wms:{tenant.erp_warehouse_code}:{op.id}",
                    "emp_no": op.employee_no, "operator": op.employee_no or op.actor_id,
                    "work_date": business_date(op.occurred_at).isoformat(), "op": work["op"],
                    "qty": work["qty"], "error_qty": op.error_qty, "hours": 0,
                    "warehouse_code": tenant.erp_warehouse_code, **({"work_ref": work["work_ref"]} if work.get("work_ref") else {})}]}
                async with httpx.AsyncClient(timeout=15) as client:
                    response = await client.post(ingest_url, json=data, headers={"X-API-Key": api_key})
                if response.status_code < 300:
                    # 200 with per-record errors = HR did NOT take that record (e.g. the person is not at this warehouse
                    # on the work date): never 'sent', or the piece record is silently lost (docs/HR与WMS仓库打通方案.md 3.d)
                    refused = hr_rejected_rows(_json_body(response), data["records"]).get(0)
                    if refused is not None:
                        item.state, item.last_error = "blocked", (HR_REJECTED + refused)[:1000]
                        rejected.setdefault(tenant.id, []).append((item.id, op.employee_no, business_date(op.occurred_at), refused))
                    else:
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
        for tenant_id, rows in rejected.items():  # one exception per warehouse and round, never one per record
            try:
                report_hr_rejections(db, tenant_id, rows)
                db.commit()
            except Exception as exc:  # noqa: BLE001 - the rows are already blocked with HR's reason; the board is extra
                db.rollback()
                print(f"WMS outbox: could not open the HR rejection exception: {type(exc).__name__}: {exc}")


async def outbox_loop():
    while True:
        await flush_outbox_once()
        await asyncio.sleep(5)


@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(engine)
    ensure_added_columns()
    try:  # 6.3: deployment-wide HR_JOBS_URL / WMS_SSO_SECRET on a deployment with several warehouses (log + exception)
        from ext.hrsync import warn_shared_env_on_startup
        warn_shared_env_on_startup()
    except Exception as exc:  # noqa: BLE001 - a warning never stops the start
        print(f"WMS shared-deployment check failed: {type(exc).__name__}: {exc}")
    tasks = [asyncio.create_task(outbox_loop())]
    if os.getenv("WMS_DISABLE_MONITOR") != "1":
        import ext
        tasks.append(asyncio.create_task(ext.monitor_loop()))
        tasks.append(asyncio.create_task(ext.integration_loop()))
    yield
    for task in tasks:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


app = FastAPI(title="Segen WMS", version="0.1.0", lifespan=lifespan,
              strict_content_type=False,  # JSON without a Content-Type is read as before (the framework's newer default refuses it)
              description="Independent multi-tenant warehouse management with an ERP event connector.")
app.mount("/static", StaticFiles(directory="static"), name="static")


@app.get("/manifest.webmanifest", include_in_schema=False)
def web_manifest():
    """Install as an app (Android / desktop Chrome, iPhone via 添加到主屏幕)."""
    return FileResponse("static/manifest.webmanifest", media_type="application/manifest+json")


@app.get("/sw.js", include_in_schema=False)
def service_worker():
    # served from the root so it covers /pda, /console and /oms; never cached itself
    return FileResponse("static/sw.js", media_type="text/javascript", headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})


@app.get("/", include_in_schema=False)
def ui():
    """Single sign-in for the integrated system; each role is sent to its front end."""
    return FileResponse("static/home.html")


@app.get("/healthz")
def health():
    return {"status": "ok", "service": "standalone-wms"}


@app.get("/api/v1/instance")
def instance_info(slug: str = Query(default="", max_length=80), db: Session = Depends(db_session)):
    """Login-page facts: which warehouse this deployment is, and where HR is.

    One-warehouse deployment (WMS_INSTANCE_SLUG): that warehouse's HR link, as before (?slug is ignored).
    Shared deployment: only the warehouse the person is signing in to (?slug=) has its HR link shown — never another
    warehouse's; without a known slug only the deployment-wide WMS_HR_URL is offered. A 停用 warehouse offers none."""
    tenant = None
    if WMS_INSTANCE_SLUG:
        tenant = db.scalar(select(Tenant).where(Tenant.slug == WMS_INSTANCE_SLUG))
        if tenant is None:  # pinned to a warehouse that does not exist (yet): unchanged fallback of one-warehouse set-ups
            tenant = db.scalar(select(Tenant).where(Tenant.hr_url != "").order_by(
                (Tenant.hr_sso_secret_ciphertext == "").asc(), Tenant.created_at).limit(1))
    elif slug.strip():
        tenant = db.scalar(select(Tenant).where(Tenant.slug == slug.strip().lower()))
    if tenant_inactive(tenant):
        return {"service": "standalone-wms", "tenant_slug": WMS_INSTANCE_SLUG or "", "hr_login_url": "", "hr_ticket_url": "",
                "inactive": True}
    if tenant is None and not WMS_INSTANCE_SLUG:
        # shared deployment, no warehouse chosen yet: the deployment's own HR (WMS_HR_URL), nothing of any warehouse
        return {"service": "standalone-wms", "tenant_slug": "",
                "hr_login_url": f"{WMS_HR_URL}/login?entry=wms" if WMS_HR_URL else "", "hr_ticket_url": ""}
    hr_url = hr_base_url(tenant)
    sso_ready = bool(tenant and tenant.hr_sso_secret_ciphertext) or bool(os.getenv("WMS_SSO_SECRET"))
    linked = bool(tenant and tenant.hr_url)
    return {"service": "standalone-wms", "tenant_slug": WMS_INSTANCE_SLUG or "",
            "hr_login_url": f"{hr_url}/login?entry=wms" if hr_url and sso_ready else "",
            "hr_ticket_url": f"{hr_url}/tickets?from=wms" if linked else ""}


def _password_ok(password: str, password_hash: str) -> bool:
    try:
        return pwd.verify(password, password_hash)
    except (ValueError, TypeError):  # a hash passlib does not know (a row from an old import): never a match
        return False


@app.post("/api/v1/auth/login")
def login(body: Inbound, db: Session = Depends(db_session)):
    requested_slug = body.tenant_slug.strip().lower()
    if WMS_INSTANCE_SLUG and requested_slug != WMS_INSTANCE_SLUG:
        raise HTTPException(401, "This WMS instance is assigned to another warehouse")
    tenant = db.scalar(select(Tenant).where(Tenant.slug == requested_slug))
    users = db.scalars(select(User).where(User.username == body.username, User.active.is_(True), User.tenant_id == (tenant.id if tenant else ""))).all()
    user = next((u for u in users if _password_ok(body.password, u.password_hash)), None)
    if not users:
        pwd.dummy_verify()  # an unknown user name takes as long as a wrong password
    # Unknown user name, wrong password and an HR roster account (4.1: no password of its own, nobody knows the random
    # one) get the same answer, so the login does not tell which user names exist or which are HR's workers.
    if not user:
        raise HTTPException(401, LOGIN_FAILED)
    if (user.managed_by or "") == ROSTER_MANAGED:  # (cannot happen: the random password is never shown) HR is the way in
        raise HTTPException(403, ROSTER_LOGIN_REFUSED)
    if tenant_inactive(tenant):  # told only to someone with a valid password; nothing about other warehouses
        raise HTTPException(403, TENANT_INACTIVE + "：请联系 HR 或仓库主管")
    if user.role == "client" and not own_stock_enabled(db, tenant):  # 0.10: no seller sign-in outside own stock
        raise HTTPException(403, CLIENT_ROLE_OFF)
    return {"access_token": make_token(user), "token_type": "bearer", "user": {"username": user.username, "display_name": user.display_name, "role": user.role, "tenant": db.get(Tenant, user.tenant_id).name}}


@app.get("/api/v1/me")
def me(user: User = Depends(current_user), db: Session = Depends(db_session)):
    # tenant_slug: a shared deployment's console asks /api/v1/instance?slug=<this> for its own HR links
    tenant = db.get(Tenant, user.tenant_id)
    # wms_mode / own_stock (0.10): the console and the PDA hide fees, labels, platforms and seller pages when own_stock is off
    own_stock = own_stock_enabled(db, tenant)
    open_fees = 0
    if user.role == "admin" and not own_stock:  # old seller fees still to void (the console shows 待作废的卖家费用 while > 0)
        from ext.billing import unreconciled_fees_stmt  # late import: ext imports main
        open_fees = int(db.scalar(select(func.count()).select_from(unreconciled_fees_stmt(user.tenant_id).subquery())) or 0)
    return {"id": user.id, "username": user.username, "display_name": user.display_name, "role": user.role, "employee_no": user.employee_no,
            "client_code": user.client_code, "tenant": tenant.name, "tenant_slug": tenant.slug,
            "wms_mode": tenant_mode(db, tenant), "own_stock": own_stock, "open_fees": open_fees}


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
    # An approved item can still be rejected (e.g. stock moved before submission and it must be recounted).
    if item.status != "pending_review" and not (item.status == "ready_to_submit" and body.decision == "reject"):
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
                                           FlowPool.tenant_id == user.tenant_id).with_for_update())
    if not item:
        raise HTTPException(404, "Flow-pool item not found")
    if item.status != "ready_to_submit" or item.approved_qty is None:
        raise HTTPException(409, "Review and confirm this discrepancy before submitting")
    sku = db.scalar(select(SKU).where(SKU.id == item.sku_id, SKU.tenant_id == user.tenant_id).with_for_update())
    if not sku:
        raise HTTPException(409, "SKU no longer exists")
    # The approved variance is relative to the book quantity at count time. If the book
    # moved since then (another adjustment, receipt, pick...), posting it would not land
    # stock on the counted value, so the item must be rejected and recounted.
    current_book = count_book(db, user.tenant_id, sku, item.location, lock=True)
    if current_book != item.book_qty:
        db.rollback()
        raise HTTPException(409, f"Book stock changed since this count (was {item.book_qty}, now {current_book}); reject this item and recount")
    delta = item.approved_qty
    guard = [SKU.id == item.sku_id, SKU.tenant_id == user.tenant_id, SKU.on_hand + delta >= 0]
    if not item.location:
        guard.append(SKU.on_hand == item.book_qty)
    update_result = db.execute(update(SKU).where(*guard)
      .values(on_hand=SKU.on_hand + delta, updated_at=utcnow())
      .execution_options(synchronize_session=False))
    if update_result.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "Adjustment would make client stock negative or book stock changed; recount")
    post_count_delta_to_lots(db, user.tenant_id, sku, item.location, delta, item.id[:8])
    event = Operation(tenant_id=user.tenant_id,
        external_ref=f"flow-submit:{item.id}", actor_id=user.id,
        employee_no=user.employee_no, action="count_adjust", sku=item.sku,
        quantity=delta, doc_ref=item.doc_ref or item.id, client_code=item.client_code,
        location=item.location or sku.location, notes=f"Submitted count variance {item.source_event_id}; {item.reason}")
    db.add(event)
    item.status = "submitted"
    item.submitted_by = user.id
    item.submitted_at = utcnow()
    try:
        db.flush()
        db.add(Outbox(tenant_id=user.tenant_id, operation_id=event.id))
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


def client_task_dict(task: WorkTask) -> dict[str, Any]:
    """A task as a client account sees it (0.7): assigned 是 / 否 only — never the employee number, the payload (delivery
    model, work package, HR's people) or anything else about who works."""
    return {"id": task.id, "external_ref": task.external_ref, "client_code": task.client_code, "kind": task.kind,
            "status": task.status, "priority": task.priority, "assigned": bool(task.assigned_employee_no),
            "assigned_label": "已指派" if task.assigned_employee_no else "未指派",
            "due_at": task.due_at.isoformat() if task.due_at else None,
            "created_at": task.created_at.isoformat(), "updated_at": task.updated_at.isoformat()}


def bulk_module_headers(module_code: str) -> list[str]:
    return BULK_COMMON_FIELDS + BULK_MODULES[module_code]["fields"]


# assigned_employee_no is optional in an import file: only aueg (Rental 579) work packages may name our workers
# (ext/workorders.py · bulk_assignee_policy); Werkvertrag / Dienstvertrag templates do not offer the column.
BULK_OPTIONAL_FIELDS = {"assigned_employee_no"}


def bulk_template_headers(module_code: str, aueg: bool = False) -> list[str]:
    return [h for h in bulk_module_headers(module_code) if aueg or h not in BULK_OPTIONAL_FIELDS]


CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def csv_safe_cell(value: Any) -> Any:
    """Neutralize spreadsheet formula injection in exported text cells."""
    if isinstance(value, str) and value.startswith(CSV_FORMULA_PREFIXES):
        return "'" + value
    return value


def csv_unescape_cell(value: str) -> str:
    """Undo csv_safe_cell so an exported error file can be re-imported unchanged."""
    if value.startswith("'") and value[1:].startswith(CSV_FORMULA_PREFIXES):
        return value[1:]
    return value


def bulk_csv_response(rows: list[dict[str, Any]], headers: list[str], filename: str) -> Response:
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=headers, extrasaction="ignore", lineterminator="\r\n")
    writer.writeheader()
    writer.writerows([{key: csv_safe_cell(value) for key, value in row.items()} for row in rows])
    return Response(content="\ufeff" + stream.getvalue(), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'})


def bulk_job_dict(job: BulkImportJob) -> dict[str, Any]:
    return {"id": job.id, "module_code": job.module_code, "file_name": job.file_name,
        "status": job.status, "total_rows": job.total_rows, "valid_rows": job.valid_rows,
        "rejected_rows": job.rejected_rows, "created_at": job.created_at.isoformat(),
        "committed_at": job.committed_at.isoformat() if job.committed_at else None,
        "row_results": json.loads(job.row_results_json or "[]")}


@app.get("/api/v1/bulk/modules")
def list_bulk_modules(user: User = Depends(require_roles("admin"))):
    return [{"code": code, "department": spec["department"], "title": spec["title"],
        "kind": spec["kind"], "headers": bulk_template_headers(code),
        "optional": sorted(BULK_OPTIONAL_FIELDS),
        "required": ["work_ref", "client_code", *spec["required"]],
        "exports": [{"dataset": dataset, "title": title} for dataset, title in BULK_DATA_EXPORTS.get(code, [])]}
        for code, spec in BULK_MODULES.items()]


@app.get("/api/v1/bulk/templates/{module_code}.csv")
def download_bulk_template(module_code: str, aueg: bool = False, user: User = Depends(require_roles("admin"))):
    """Template for the warehouse owner. Without ?aueg=1 (派遣 work packages only) there is no named-worker column."""
    if module_code not in BULK_MODULES:
        raise HTTPException(404, "Bulk module was not found")
    return bulk_csv_response([], bulk_template_headers(module_code, aueg),
                             f"{module_code}_template{'_aueg' if aueg else ''}.csv")


@app.get("/api/v1/bulk/exports/{module_code}.csv")
def export_bulk_module(module_code: str, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    if module_code not in BULK_MODULES:
        raise HTTPException(404, "Bulk module was not found")
    tasks = db.scalars(select(WorkTask).where(WorkTask.tenant_id == user.tenant_id)
        .order_by(WorkTask.created_at.desc()).limit(10000)).all()
    headers = bulk_module_headers(module_code) + BULK_OUTPUT_FIELDS
    output = []
    for task in tasks:
        try:
            payload = json.loads(task.payload or "{}")
        except json.JSONDecodeError:
            payload = {}
        if payload.get("department_code") != module_code:
            continue
        custom = payload.get("custom_fields") or {}
        output.append({"work_ref": task.external_ref, "client_code": task.client_code,
            "priority": task.priority, "due_at": task.due_at.isoformat() if task.due_at else "",
            "assigned_employee_no": task.assigned_employee_no, "notes": payload.get("notes", ""),
            **{field: custom.get(field, "") for field in BULK_MODULES[module_code]["fields"]},
            "task_status": task.status, "created_at": task.created_at.isoformat(),
            "updated_at": task.updated_at.isoformat()})
    return bulk_csv_response(output, headers, f"{module_code}_work_tasks.csv")


@app.get("/api/v1/bulk/data-exports/{dataset}.csv")
def export_bulk_dataset(dataset: str, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    headers: list[str]
    output: list[dict[str, Any]] = []
    if dataset == "inventory":
        headers = ["sku", "title", "client_code", "location", "on_hand", "barcode", "fnsku", "updated_at"]
        for x in db.scalars(select(SKU).where(SKU.tenant_id == user.tenant_id).order_by(SKU.sku).limit(10000)).all():
            output.append({"sku": x.sku, "title": x.title, "client_code": x.client_code, "location": x.location,
                "on_hand": x.on_hand, "barcode": x.barcode, "fnsku": x.fnsku, "updated_at": as_utc(x.updated_at).isoformat()})
    elif dataset == "inventory_lots":
        headers = ["sku", "client_code", "location_code", "lot_code", "received_at", "quantity", "reserved_qty", "stock_status"]
        rows = db.execute(select(InventoryLot, SKU, WarehouseLocation)
            .join(SKU, SKU.id == InventoryLot.sku_id).join(WarehouseLocation, WarehouseLocation.id == InventoryLot.location_id)
            .where(InventoryLot.tenant_id == user.tenant_id).order_by(InventoryLot.received_at).limit(10000)).all()
        for lot, sku, loc in rows:
            output.append({"sku": sku.sku, "client_code": sku.client_code, "location_code": loc.code,
                "lot_code": lot.lot_code, "received_at": as_utc(lot.received_at).isoformat(),
                "quantity": lot.quantity, "reserved_qty": lot.reserved_qty, "stock_status": lot.stock_status})
    elif dataset.startswith("operations_"):
        action_map = {"operations_receipt": ["receipt"], "operations_putaway": ["putaway"],
            "operations_returns": ["return"], "operations_inventory": ["count", "count_adjust", "transfer"],
            "operations_picking": ["pick"], "operations_outbound": ["pack", "ship"]}
        if dataset not in action_map:
            raise HTTPException(404, "Bulk data export was not found")
        headers = ["event_id", "work_date", "employee_no", "action", "sku", "quantity", "error_qty",
            "client_code", "document_ref", "location", "notes", "occurred_at"]
        rows = db.scalars(select(Operation).where(Operation.tenant_id == user.tenant_id,
            Operation.action.in_(action_map[dataset])).order_by(Operation.occurred_at.desc()).limit(10000)).all()
        output = [{"event_id": x.external_ref, "work_date": business_date(x.occurred_at).isoformat(),
            "employee_no": x.employee_no, "action": x.action, "sku": x.sku, "quantity": x.quantity,
            "error_qty": x.error_qty, "client_code": x.client_code, "document_ref": x.doc_ref,
            "location": x.location, "notes": x.notes, "occurred_at": as_utc(x.occurred_at).isoformat()} for x in rows]
    elif dataset == "flow_pool":
        headers = ["sku", "client_code", "location", "book_qty", "counted_qty", "variance_qty",
            "approved_qty", "status", "source_event_id", "reason", "created_at"]
        rows = db.scalars(select(FlowPool).where(FlowPool.tenant_id == user.tenant_id)
            .order_by(FlowPool.created_at.desc()).limit(10000)).all()
        output = [{"sku": x.sku, "client_code": x.client_code, "location": x.location,
            "book_qty": x.book_qty, "counted_qty": x.counted_qty, "variance_qty": x.variance_qty,
            "approved_qty": x.approved_qty if x.approved_qty is not None else "",
            "status": x.status, "source_event_id": x.source_event_id, "reason": x.reason,
            "created_at": as_utc(x.created_at).isoformat()} for x in rows]
    elif dataset == "appointments":
        headers = ["appointment_no", "vehicle_no", "container_no", "carrier_name", "cargo_type",
            "expected_pallets", "scheduled_start", "scheduled_end", "actual_arrival", "actual_departure",
            "dock_code", "status", "notes"]
        rows = db.scalars(select(DockAppointment).where(DockAppointment.tenant_id == user.tenant_id)
            .order_by(DockAppointment.scheduled_start.desc()).limit(10000)).all()
        output = [{"appointment_no": x.appointment_no, "vehicle_no": x.vehicle_no, "container_no": x.container_no,
            "carrier_name": x.carrier_name, "cargo_type": x.cargo_type, "expected_pallets": x.expected_pallets,
            "scheduled_start": as_utc(x.scheduled_start).isoformat(), "scheduled_end": as_utc(x.scheduled_end).isoformat(),
            "actual_arrival": as_utc(x.actual_arrival).isoformat() if x.actual_arrival else "",
            "actual_departure": as_utc(x.actual_departure).isoformat() if x.actual_departure else "",
            "dock_code": x.dock_code, "status": x.status, "notes": x.notes} for x in rows]
    elif dataset == "pick_allocations":
        headers = ["wave_no", "wave_status", "order_ref", "client_code", "sku", "lot_code",
            "location_code", "quantity", "picked_qty"]
        allocations = db.scalars(select(PickAllocation).join(PickWave, PickWave.id == PickAllocation.wave_id)
            .where(PickWave.tenant_id == user.tenant_id).order_by(PickWave.created_at.desc()).limit(10000)).all()
        for x in allocations:
            wave, order, line = db.get(PickWave, x.wave_id), db.get(OMSOrder, x.order_id), db.get(OMSOrderLine, x.order_line_id)
            lot, loc = db.get(InventoryLot, x.lot_id), db.get(WarehouseLocation, x.location_id)
            output.append({"wave_no": wave.wave_no, "wave_status": wave.status, "order_ref": order.external_ref,
                "client_code": order.client_code, "sku": line.sku, "lot_code": lot.lot_code,
                "location_code": loc.code, "quantity": x.quantity, "picked_qty": x.picked_qty})
    elif dataset == "oms_orders":
        headers = ["order_ref", "client_code", "channel", "platform_service", "operation_type",
            "fulfillment_mode", "status", "destination_country", "tracking_no", "lines_json", "created_at"]
        orders = db.scalars(select(OMSOrder).where(OMSOrder.tenant_id == user.tenant_id)
            .order_by(OMSOrder.created_at.desc()).limit(10000)).all()
        for x in orders:
            profile = db.scalar(select(OrderServiceProfile).where(OrderServiceProfile.order_id == x.id))
            lines = db.scalars(select(OMSOrderLine).where(OMSOrderLine.order_id == x.id)).all()
            output.append({"order_ref": x.external_ref, "client_code": x.client_code, "channel": x.channel,
                "platform_service": profile.platform_service if profile else "standard",
                "operation_type": profile.operation_type if profile else "parcel_outbound",
                "fulfillment_mode": profile.fulfillment_mode if profile else "warehouse", "status": x.status,
                "destination_country": x.ship_to_country, "tracking_no": x.tracking_no,
                "lines_json": json.dumps([{"sku": row.sku, "quantity": row.quantity} for row in lines], ensure_ascii=False),
                "created_at": as_utc(x.created_at).isoformat()})
    elif dataset == "shipments":
        headers = ["shipment_ref", "order_ref", "client_code", "carrier", "carrier_service", "state",
            "tracking_no", "label_format", "print_count", "created_at"]
        rows = db.execute(select(ShipmentRecord, OMSOrder).join(OMSOrder, OMSOrder.id == ShipmentRecord.order_id)
            .where(ShipmentRecord.tenant_id == user.tenant_id).order_by(ShipmentRecord.created_at.desc()).limit(10000)).all()
        output = [{"shipment_ref": s.shipment_ref, "order_ref": o.external_ref, "client_code": o.client_code,
            "carrier": s.carrier, "carrier_service": s.carrier_service, "state": s.state,
            "tracking_no": s.tracking_no, "label_format": s.label_format, "print_count": s.print_count,
            "created_at": as_utc(s.created_at).isoformat()} for s, o in rows]
    elif dataset == "billing_documents":
        headers = ["document_no", "order_ref", "client_code", "currency", "subtotal_minor",
            "tax_minor", "total_minor", "state", "issued_at", "lines_json"]
        rows = db.execute(select(BillingDocument, OMSOrder).join(OMSOrder, OMSOrder.id == BillingDocument.order_id)
            .where(BillingDocument.tenant_id == user.tenant_id).order_by(BillingDocument.created_at.desc()).limit(10000)).all()
        output = [{"document_no": b.document_no, "order_ref": o.external_ref, "client_code": o.client_code,
            "currency": b.currency, "subtotal_minor": b.subtotal_minor, "tax_minor": b.tax_minor,
            "total_minor": b.total_minor, "state": b.state,
            "issued_at": as_utc(b.issued_at).isoformat() if b.issued_at else "",
            "lines_json": b.lines_json} for b, o in rows]
    else:
        raise HTTPException(404, "Bulk data export was not found")
    return bulk_csv_response(output, headers, f"{dataset}.csv")


def _parse_bulk_datetime(value: str) -> datetime:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        parsed_date = date.fromisoformat(value)
        return datetime.combine(parsed_date, datetime.min.time(), tzinfo=timezone.utc)


@app.post("/api/v1/bulk/imports/preview")
def preview_bulk_import(body: BulkImportPreviewIn, user: User = Depends(require_roles("admin")),
                        db: Session = Depends(db_session)):
    module_code = body.module_code.strip().lower()
    if module_code not in BULK_MODULES:
        raise HTTPException(422, "Unknown department import module")
    if len(body.csv_text.encode("utf-8")) > 5_000_000:
        raise HTTPException(413, "CSV file exceeds the 5 MB limit")
    try:
        reader = csv.DictReader(io.StringIO(body.csv_text.lstrip("\ufeff")))
        if not reader.fieldnames:
            raise ValueError("CSV header row is missing")
        headers = [x.strip() for x in reader.fieldnames]
        required_headers = bulk_module_headers(module_code)
        if len(headers) != len(set(headers)):
            raise ValueError("CSV has duplicate column names")
        missing = sorted(set(required_headers) - set(headers) - BULK_OPTIONAL_FIELDS)
        allowed_output = set(BULK_OUTPUT_FIELDS) | {"import_result"}
        unexpected = sorted(set(headers) - set(required_headers) - allowed_output)
        if missing or unexpected:
            raise ValueError(f"Column mismatch; missing={missing}; unexpected={unexpected}")
        parsed_rows = []
        for raw in reader:
            if None in raw:
                raise ValueError(f"line {reader.line_num} has more columns than the header row")
            if not raw or all(not (value or "").strip() for value in raw.values()):
                continue
            parsed_rows.append({(key or "").strip(): csv_unescape_cell((value or "").strip())
                for key, value in raw.items() if (key or "").strip() in required_headers})
    except (csv.Error, ValueError) as exc:
        raise HTTPException(422, f"CSV cannot be read: {exc}")
    if not parsed_rows:
        raise HTTPException(422, "CSV contains no data rows")
    if len(parsed_rows) > 5000:
        raise HTTPException(413, "A single import is limited to 5,000 rows")

    all_refs = list({row.get("work_ref", "") for row in parsed_rows if row.get("work_ref", "")})
    existing_refs = set()
    for offset in range(0, len(all_refs), 500):
        existing_refs.update(db.scalars(select(WorkTask.external_ref).where(
            WorkTask.tenant_id == user.tenant_id,
            WorkTask.external_ref.in_(all_refs[offset:offset + 500]))).all())
    # AÜG rule: a named worker is kept only on aueg work packages; otherwise it is ignored (logged at commit)
    from ext.workorders import bulk_assignee_policy
    policies: dict[str, dict[str, Any]] = {}
    for row in parsed_rows:
        if row.get("client_code", "") not in policies:
            policies[row.get("client_code", "")] = bulk_assignee_policy(db, user.tenant_id, module_code, row.get("client_code", ""))
    ignored_assignees: dict[int, str] = {}
    for row_num, row in enumerate(parsed_rows, start=2):
        policy = policies.get(row.get("client_code", ""))
        if row.get("assigned_employee_no", "") and not (policy and policy["allowed"]):
            ignored_assignees[row_num] = policy["delivery_model"] if policy else ""
    employee_nos = {row.get("assigned_employee_no", "") for row_num, row in enumerate(parsed_rows, start=2)
                    if row.get("assigned_employee_no", "") and row_num not in ignored_assignees}
    active_employees = set()
    if employee_nos:
        active_employees.update(db.scalars(select(User.employee_no).where(
            User.tenant_id == user.tenant_id, User.role == "worker", User.active.is_(True),
            User.employee_no.in_(list(employee_nos)))).all())

    integer_fields = {"package_count", "expected_packages", "actual_packages", "quantity", "expected_qty", "counted_qty"}
    decimal_fields = {"weight_kg", "claim_amount"}
    datetime_fields = {"due_at", "eta", "planned_release_at", "scheduled_at", "cutoff_at", "deadline"}
    valid_rows, row_results, seen_refs = [], [], set()
    for row_num, row in enumerate(parsed_rows, start=2):
        problems = []
        work_ref = row.get("work_ref", "")
        if not work_ref:
            problems.append("work_ref is required")
        elif len(work_ref) > 160:
            problems.append("work_ref exceeds 160 characters")
        if not row.get("client_code", ""):
            problems.append("client_code is required")
        elif len(row["client_code"]) > 100:
            problems.append("client_code exceeds 100 characters")
        if work_ref in seen_refs:
            problems.append("work_ref is duplicated in this file")
        if work_ref in existing_refs:
            problems.append("work_ref already exists in this warehouse")
        seen_refs.add(work_ref)
        for field in BULK_MODULES[module_code]["required"]:
            if not row.get(field, ""):
                problems.append(f"{field} is required")
        try:
            priority = int(row.get("priority") or "50")
            if not 1 <= priority <= 100:
                problems.append("priority must be between 1 and 100")
        except ValueError:
            priority = 50
            problems.append("priority must be an integer")
        employee_no = row.get("assigned_employee_no", "")
        notes_out = []
        if row_num in ignored_assignees:
            notes_out.append("assigned_employee_no ignored: only aueg (派遣) work packages may name a worker; "
                             "the task stays unassigned (logged)")
        elif len(employee_no) > 80:
            problems.append("assigned_employee_no exceeds 80 characters")
        elif employee_no and employee_no not in active_employees:
            problems.append("assigned_employee_no is not an active worker in this warehouse")
        for field in integer_fields & set(BULK_MODULES[module_code]["fields"]):
            value = row.get(field, "")
            if value:
                try:
                    if int(value) < 0:
                        problems.append(f"{field} cannot be negative")
                except ValueError:
                    problems.append(f"{field} must be an integer")
        for field in decimal_fields & set(BULK_MODULES[module_code]["fields"]):
            value = row.get(field, "")
            if value:
                try:
                    numeric_value = float(value)
                    if not math.isfinite(numeric_value):
                        problems.append(f"{field} must be a finite number")
                    elif numeric_value < 0:
                        problems.append(f"{field} cannot be negative")
                except ValueError:
                    problems.append(f"{field} must be numeric")
        for field in datetime_fields & (set(BULK_MODULES[module_code]["fields"]) | {"due_at"}):
            value = row.get(field, "")
            if value:
                try:
                    _parse_bulk_datetime(value)
                except ValueError:
                    problems.append(f"{field} must use ISO date/time format")
        for field, value in row.items():
            if len(value) > 1000:
                problems.append(f"{field} exceeds 1,000 characters")
        result = {"row": row_num, "work_ref": work_ref,
            "result": "rejected" if problems else "ready", "message": "; ".join(problems or notes_out), "source": row}
        row_results.append(result)
        if not problems:
            normalized = dict(row)
            normalized["priority"] = str(priority)
            policy = policies.get(row.get("client_code", "")) or {}
            normalized["_work_package"] = {k: policy.get(k) for k in ("work_package_code", "operation_code", "delivery_model")} \
                if policy.get("work_package_code") else None
            if row_num in ignored_assignees:
                normalized["_ignored_assignee"] = employee_no
                normalized["assigned_employee_no"] = ""
            valid_rows.append(normalized)

    job = BulkImportJob(tenant_id=user.tenant_id, module_code=module_code,
        file_name=body.file_name.rsplit("/", 1)[-1].rsplit("\\", 1)[-1][:180] or "import.csv",
        total_rows=len(parsed_rows), valid_rows=len(valid_rows), rejected_rows=len(parsed_rows) - len(valid_rows),
        valid_payload_json=json.dumps(valid_rows, ensure_ascii=False),
        row_results_json=json.dumps(row_results, ensure_ascii=False), created_by=user.id)
    db.add(job)
    db.commit()
    db.refresh(job)
    return bulk_job_dict(job)


@app.post("/api/v1/bulk/imports/{job_id}/commit")
def commit_bulk_import(job_id: str, body: BulkImportCommitIn,
                       user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    if not body.confirm:
        raise HTTPException(422, "Explicit confirmation is required to create the work tasks")
    job = db.scalar(select(BulkImportJob).where(
        BulkImportJob.id == job_id, BulkImportJob.tenant_id == user.tenant_id).with_for_update())
    if not job or job.module_code not in BULK_MODULES:  # work-order file imports (wo:…) have their own endpoints
        raise HTTPException(404, "Bulk import job not found")
    if job.status != "previewed":
        raise HTTPException(409, "This import job has already been committed")
    rows = json.loads(job.valid_payload_json or "[]")
    if not rows:
        raise HTTPException(409, "There are no valid rows to import")
    spec = BULK_MODULES[job.module_code]
    result_by_ref = {x["work_ref"]: x for x in json.loads(job.row_results_json or "[]") if x["result"] == "ready"}
    from ext.workorders import bulk_assignee_policy, log_assignee_ignored
    policies: dict[str, dict[str, Any]] = {}
    for row in rows:
        due_at = _parse_bulk_datetime(row["due_at"]) if row.get("due_at") else None
        assignee, ignored = row.get("assigned_employee_no", ""), row.get("_ignored_assignee", "")
        # the work package as mapped now, not at preview: a mapping changed or removed since then must not leave a stale
        # package (or a stale aueg model) on the task
        if row["client_code"] not in policies:
            policies[row["client_code"]] = bulk_assignee_policy(db, user.tenant_id, job.module_code, row["client_code"])
        policy = policies[row["client_code"]]
        package = {k: policy[k] for k in ("work_package_code", "operation_code", "delivery_model")} \
            if policy["work_package_code"] else {}
        if assignee and not policy["allowed"]:  # only an aueg package at commit time keeps the named worker
            assignee, ignored = "", assignee
        if ignored:
            # dropped at preview (not aueg then) while the package is aueg now: the name was never checked → still unassigned
            late_aueg = policy["allowed"]
            log_assignee_ignored(db, user.tenant_id, row["work_ref"], ignored, package.get("delivery_model") or "",
                                 actor_id=user.id, source=f"批量导入 {job.module_code} · {job.file_name}",
                                 note=policy.get("note", ""),
                                 detail=f"指定工号 {ignored}：预览时不是派遣工作包，指定工号已忽略；提交时映射已改为派遣，仍不指派，"
                                        "请调度员派人。" if late_aueg else "")
        payload = {"department_code": job.module_code, "department": spec["department"],
            "work_type": spec["title"],
            "custom_fields": {field: row.get(field, "") for field in spec["fields"]},
            "notes": row.get("notes", ""),
            "import_job_id": job.id, "source_file": job.file_name,
            "source_row": result_by_ref.get(row["work_ref"], {}).get("row")}
        if package.get("work_package_code"):
            payload.update(work_package_code=package["work_package_code"], operation_code=package.get("operation_code"),
                           delivery_model=package.get("delivery_model"))
        if ignored:
            payload["assignee_ignored"] = True
        db.add(WorkTask(tenant_id=user.tenant_id, external_ref=row["work_ref"],
            client_code=row["client_code"], kind=spec["kind"], priority=int(row["priority"]),
            assigned_employee_no=assignee,
            payload=json.dumps(payload, ensure_ascii=False), due_at=due_at, status="released"))
    job.status = "committed"
    job.committed_at = utcnow()
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "A work reference was created after preview; preview the file again")
    db.refresh(job)
    return bulk_job_dict(job)


@app.get("/api/v1/bulk/imports/{job_id}/errors.csv")
def export_bulk_import_errors(job_id: str, user: User = Depends(require_roles("admin")),
                              db: Session = Depends(db_session)):
    job = db.scalar(select(BulkImportJob).where(
        BulkImportJob.id == job_id, BulkImportJob.tenant_id == user.tenant_id))
    if not job or job.module_code not in BULK_MODULES:  # work-order imports: /api/v2/work-orders/imports/{id}/errors.csv
        raise HTTPException(404, "Bulk import job not found")
    failed = [x for x in json.loads(job.row_results_json or "[]") if x["result"] == "rejected"]
    headers = bulk_module_headers(job.module_code) + ["import_result"]
    rows = [{**x["source"], "import_result": f"row {x['row']}: {x['message']}"} for x in failed]
    return bulk_csv_response(rows, headers, f"{job.module_code}_import_errors.csv")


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
    try:
        expected = decrypt_key(tenant.erp_key_ciphertext)
    except RuntimeError as exc:
        raise HTTPException(503, str(exc))
    if not keys_match(expected, x_api_key):
        raise HTTPException(401, "Invalid warehouse API key")
    if tenant_inactive(tenant):  # 停用 (platform API): told only to a caller with the right key
        raise HTTPException(403, TENANT_INACTIVE)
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
        # F-I2: normalised numbers — a task assigned to yb-2026-099 is still this worker's once HR wrote YB-2026-099
        from ext.hrsync import assignee_spellings
        spellings = assignee_spellings(db, user.tenant_id, user.employee_no, status_filter)
        statement = statement.where((WorkTask.assigned_employee_no == "") |
                                   (WorkTask.assigned_employee_no.in_(spellings or [""])))
    if status_filter:
        statement = statement.where(WorkTask.status == status_filter)
    rows = db.scalars(statement.order_by(WorkTask.priority.asc(), WorkTask.created_at.asc()).limit(500)).all()
    if user.role == "client":  # 0.7 / K17, every mode: only whether someone is assigned — no employee number, no payload
        return [client_task_dict(row) for row in rows]
    # 4.4 HR 派工 on the PDA: a task HR dispatched to named people is shown to them only, pinned on top (hr_dispatched)
    from ext.hrsync import dispatch_view
    return dispatch_view(db, user, rows)


@app.post("/api/v1/tasks/{task_id}/transition")
def transition_task(task_id: str, body: TaskTransitionIn,
                    user: User = Depends(require_roles("admin", "worker")),
                    db: Session = Depends(db_session)):
    task = db.scalar(select(WorkTask).where(WorkTask.id == task_id, WorkTask.tenant_id == user.tenant_id))
    if not task:
        raise HTTPException(404, "Task not found")
    if user.role == "worker" and not user.employee_no:
        raise HTTPException(403, "Worker account has no employee number; ask an administrator to assign one")
    if user.role == "worker" and task.assigned_employee_no and task.assigned_employee_no != user.employee_no:
        # F-I2: another spelling of the worker's own number is not another worker — R3-P7: unless another active account
        # here has exactly that spelling (撞号 pair: exact matching, one 'hr_roster' exception, committed before the 403)
        from ext.hrsync import assignee_spellings
        if task.assigned_employee_no not in assignee_spellings(db, user.tenant_id, user.employee_no,
                                                               among=[task.assigned_employee_no]):
            raise HTTPException(403, "Task is assigned to another worker")
    transitions = {"released": {"accepted", "cancelled"}, "accepted": {"in_progress", "cancelled"},
                   "in_progress": {"completed", "exception"}, "exception": {"in_progress", "cancelled"}}
    if body.status not in transitions.get(task.status, set()):
        raise HTTPException(409, f"Transition {task.status} → {body.status} is not allowed")
    # Cancelling work and resuming a task from exception are supervisor (admin) decisions.
    if user.role != "admin" and (body.status == "cancelled" or task.status == "exception"):
        raise HTTPException(403, "Only a warehouse administrator can cancel a task or resume it from exception")
    if body.status == "completed":  # mode B returns / repair: every unit released, cancelled or queued for repair first
        from ext.return_units import task_open_units_message
        open_units = task_open_units_message(db, task)
        if open_units:
            raise HTTPException(409, open_units)
    # A worker's completion is gated too: an admin may have started the task while it was unassigned, so the worker who
    # finishes it was never checked (an admin completing is a supervisor action, as before).
    if body.status in ("accepted", "in_progress") or (body.status == "completed" and user.role == "worker"):
        from ext.hrsync import gate_task  # P0-4 WMS 侧资质门禁: tasks of a work package only (403 + logged when refused)
        gate_task(db, user, task, body.status)
    if user.role == "worker":  # 4.4: a task HR dispatched to named people is theirs only (also without a work package)
        from ext.hrsync import dispatch_refusal
        refusal = dispatch_refusal(db, user, task)
        if refusal:
            raise HTTPException(403, refusal)
    if user.role == "worker" and not task.assigned_employee_no and body.status in ("accepted", "in_progress", "completed"):
        task.assigned_employee_no = user.employee_no  # the worker who takes on or finishes an unassigned task is its assignee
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
    row = task_dict(task)
    if user.role == "worker":  # a worker never gets the co-workers' employee numbers of an HR job (hr_team_size / hr_mine)
        from ext.hrsync import worker_task_payload
        row["payload"] = worker_task_payload(row["payload"], user)
    return row


@app.post("/api/v1/scans", status_code=201)
def scan(body: ScanIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    prior = db.scalar(select(Operation).where(Operation.tenant_id == user.tenant_id, Operation.external_ref == body.event_id))
    if prior:
        return {"id": prior.id, "duplicate": True, "inventory_delta": 0}
    if body.doc_ref.strip():
        from ext.hrsync import gate_scan  # P0-4: a scan on a work-package task passes the qualification gate first
        gate_scan(db, user, body.doc_ref, body.action)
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
    count_scope, book = "", sku.on_hand if sku else 0
    if sku and body.action in {"count", "count_adjust"}:
        # Serialize counts per SKU so two open variances cannot be created concurrently.
        db.execute(select(SKU.id).where(SKU.id == sku.id).with_for_update())
        # A bin count of a lot-tracked SKU is compared with that bin's lots; otherwise with the SKU total.
        if body.location.strip() and sku_has_lots(db, user.tenant_id, sku.id):
            count_scope = body.location.strip()[:120]
        book = count_book(db, user.tenant_id, sku, count_scope)
        overlap = or_(FlowPool.location == "", FlowPool.location == count_scope) if count_scope else true()
        open_item = db.scalar(select(FlowPool.id).where(FlowPool.tenant_id == user.tenant_id,
            FlowPool.sku_id == sku.id, FlowPool.status.in_(OPEN_FLOW_STATUSES), overlap).limit(1))
        if open_item:
            raise HTTPException(409, "This SKU/location already has a count variance awaiting review or submission; submit or reject it before counting again")
    count_value = body.quantity if body.action == "count" else book + body.quantity if sku and body.action == "count_adjust" else None
    variance = count_value - book if sku and count_value is not None else 0
    if body.action == "count_adjust" and count_value is not None and count_value < 0:
        raise HTTPException(422, "The proposed physical count cannot be negative")
    # A scan records the physical observation only. The client book balance is
    # adjusted later through the reviewed and submitted flow-pool item.
    event_action = "count" if body.action == "count_adjust" else body.action
    event_quantity = count_value if body.action == "count_adjust" and count_value is not None else body.quantity
    delta = body.quantity if body.action in {"receipt", "return"} else -body.quantity if body.action == "ship" else 0
    # 0.10: outside own stock (mode stock + WMS_ALLOW_STOCK) a scan only records — the Operation and the outbox row for
    # HR; no lot, no SKU.on_hand, no SKU location changes (the warehouse's own system holds the stock)
    record_only = not own_stock_enabled(db, user.tenant_id)
    if record_only:
        delta = 0
    tracked_lots = bool(sku and db.scalar(select(InventoryLot.id).where(
        InventoryLot.tenant_id == user.tenant_id, InventoryLot.sku_id == sku.id).limit(1)))
    movement_location = body.location.strip()
    if sku and body.action in {"receipt", "return"} and not record_only:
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
                adjust_lot_quantity(db, lot.id, body.quantity)
            else:
                db.add(InventoryLot(tenant_id=user.tenant_id, sku_id=sku.id, location_id=target_loc.id,
                    lot_code=lot_code, quantity=body.quantity))
            tracked_lots = True
            movement_location = target_loc.code
    if sku and body.action in {"putaway", "transfer"} and tracked_lots and not record_only:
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
            adjust_lot_quantity(db, source_lot.id, -moved_qty)
            dest_lot = db.scalar(select(InventoryLot).where(InventoryLot.tenant_id == user.tenant_id,
                InventoryLot.sku_id == sku.id, InventoryLot.location_id == target_loc.id,
                InventoryLot.lot_code == source_lot.lot_code))
            if dest_lot:
                adjust_lot_quantity(db, dest_lot.id, moved_qty)
            else:
                db.add(InventoryLot(tenant_id=user.tenant_id, sku_id=sku.id, location_id=target_loc.id,
                    lot_code=source_lot.lot_code, received_at=source_lot.received_at,
                    quantity=moved_qty, stock_status=source_lot.stock_status))
            remaining -= moved_qty
            if remaining == 0:
                break
        movement_location = target_loc.code
    if sku and body.action == "ship" and tracked_lots and not record_only:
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
            adjust_lot_quantity(db, lot.id, -used)
            remaining -= used
            if not remaining:
                break
    event = Operation(tenant_id=user.tenant_id, external_ref=body.event_id, actor_id=user.id,
        employee_no=user.employee_no, action=event_action, sku=sku.sku if sku else "", quantity=event_quantity,
        error_qty=body.error_qty, doc_ref=body.doc_ref[:160], client_code=body.client_code or (sku.client_code if sku else ""),
        location=movement_location or (sku.location if sku else ""), notes=body.notes[:2000])
    flow_item = None
    if body.action in {"count", "count_adjust"} and sku:
        event.notes = (event.notes + f"; book={book}; counted={count_value}; variance={variance}; client balance unchanged pending flow-pool submission").strip("; ")
        if variance:
            # location is the count scope: a bin for lot-tracked bin counts, "" for the SKU total.
            flow_item = FlowPool(tenant_id=user.tenant_id, sku_id=sku.id, sku=sku.sku,
                client_code=sku.client_code or body.client_code, location=count_scope,
                book_qty=book, counted_qty=count_value, variance_qty=variance,
                source_event_id=body.event_id, doc_ref=body.doc_ref[:160], created_by=user.id,
                reason=body.notes[:2000])
            db.add(flow_item)
    db.add(event)
    location_change = sku and body.action in {"putaway", "transfer"} and body.location.strip() and not record_only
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
    return {"id": event_id, "duplicate": False, "inventory_delta": delta, "record_only": record_only,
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
    if user.role == "client":  # 0.7 / K17, every mode: who scanned is never shown to a client (no employee_no)
        return [{"id": r.id, "event_id": r.external_ref, "action": r.action, "sku": r.sku, "quantity": r.quantity,
                 "error_qty": r.error_qty, "doc_ref": r.doc_ref, "client_code": r.client_code, "location": r.location,
                 "occurred_at": r.occurred_at.isoformat()} for r in rows]
    return [{"id": r.id, "event_id": r.external_ref, "employee_no": r.employee_no, "action": r.action, "sku": r.sku, "quantity": r.quantity, "error_qty": r.error_qty, "doc_ref": r.doc_ref, "client_code": r.client_code, "location": r.location, "notes": r.notes, "occurred_at": r.occurred_at.isoformat()} for r in rows]


@app.get("/api/v1/yard")
def yard(user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    """Current dock state combines appointments with ad-hoc arrival/departure scans."""
    statement = select(Operation).where(Operation.tenant_id == user.tenant_id,
        Operation.action.in_(["dock_in", "dock_out", "vehicle_checkin", "vehicle_dispatch"]))
    if user.role == "worker":
        statement = statement.where(Operation.actor_id == user.id)
    events = db.scalars(statement
        .order_by(Operation.occurred_at.desc())).all()
    latest_dock_events, vehicles = {}, {}
    for event in events:
        if event.action in {"dock_in", "dock_out"} and event.location and event.location not in latest_dock_events:
            latest_dock_events[event.location] = event
        if event.doc_ref and event.doc_ref not in vehicles:
            if event.action in {"vehicle_checkin", "vehicle_dispatch"}:
                vehicles[event.doc_ref] = {"vehicle": event.doc_ref, "status": "on_site" if event.action == "vehicle_checkin" else "departed", "dock": event.location, "last_event": event.occurred_at.isoformat()}
    appointments = db.scalars(select(DockAppointment).where(
        DockAppointment.tenant_id == user.tenant_id,
        DockAppointment.status.in_(["scheduled", "arrived", "unloading"])
    ).order_by(DockAppointment.scheduled_start)).all()
    for appointment in appointments:
        if appointment.status in {"arrived", "unloading"} and appointment.vehicle_no:
            vehicles[appointment.vehicle_no] = {"vehicle": appointment.vehicle_no,
                "status": "on_site" if appointment.status == "arrived" else "at_dock",
                "dock": appointment.dock_code, "last_event": (appointment.actual_arrival or appointment.updated_at).isoformat()}
    locations = db.scalars(select(WarehouseLocation).where(
        WarehouseLocation.tenant_id == user.tenant_id,
        WarehouseLocation.zone_type == "dock", WarehouseLocation.active.is_(True)
    ).order_by(WarehouseLocation.pick_sequence, WarehouseLocation.code)).all()
    assigned = {a.dock_code: a for a in appointments if a.status == "unloading" and a.dock_code}
    docks = []
    for loc in locations:
        appointment = assigned.get(loc.code)
        scan = latest_dock_events.get(loc.code)
        scan_occupied = bool(scan and scan.action == "dock_in")
        docks.append({"dock": loc.code, "name": loc.name,
            "status": "occupied" if appointment or scan_occupied else "free",
            "vehicle": appointment.vehicle_no if appointment else (scan.doc_ref if scan_occupied else ""),
            "container": appointment.container_no if appointment else "",
            "appointment_no": appointment.appointment_no if appointment else "",
            "since": appointment.actual_arrival.isoformat() if appointment and appointment.actual_arrival else (scan.occurred_at.isoformat() if scan_occupied else "")})
    return {"docks": docks, "vehicles": list(vehicles.values()),
        "appointments": [_dock_appointment_dict(a) for a in appointments]}


def _dock_appointment_dict(item: DockAppointment) -> dict[str, Any]:
    return {"id": item.id, "appointment_no": item.appointment_no, "vehicle_no": item.vehicle_no,
        "container_no": item.container_no, "carrier_name": item.carrier_name, "cargo_type": item.cargo_type,
        "expected_pallets": item.expected_pallets, "scheduled_start": as_utc(item.scheduled_start).isoformat(),
        "scheduled_end": as_utc(item.scheduled_end).isoformat(),
        "actual_arrival": as_utc(item.actual_arrival).isoformat() if item.actual_arrival else None,
        "dock_assigned_at": as_utc(item.dock_assigned_at).isoformat() if item.dock_assigned_at else None,
        "actual_departure": as_utc(item.actual_departure).isoformat() if item.actual_departure else None,
        "dock_code": item.dock_code, "status": item.status, "notes": item.notes}


@app.get("/api/v1/yard/appointments")
def list_dock_appointments(from_at: datetime = Query(...), to_at: datetime = Query(...),
    user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    if from_at >= to_at:
        raise HTTPException(422, "to_at must be later than from_at")
    rows = db.scalars(select(DockAppointment).where(
        DockAppointment.tenant_id == user.tenant_id,
        DockAppointment.scheduled_start < to_at,
        DockAppointment.scheduled_end > from_at
    ).order_by(DockAppointment.scheduled_start)).all()
    return [_dock_appointment_dict(x) for x in rows]


@app.post("/api/v1/yard/appointments", status_code=201)
def create_dock_appointment(body: DockAppointmentIn,
    user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    if body.scheduled_start >= body.scheduled_end:
        raise HTTPException(422, "scheduled_end must be later than scheduled_start")
    if body.scheduled_end - body.scheduled_start > timedelta(hours=24):
        raise HTTPException(422, "An appointment cannot reserve more than 24 hours")
    if not body.vehicle_no.strip():
        raise HTTPException(422, "vehicle_no is required")
    appointment_no = f"APT-{body.scheduled_start:%Y%m%d}-{uuid.uuid4().hex[:6].upper()}"
    item = DockAppointment(tenant_id=user.tenant_id, appointment_no=appointment_no,
        vehicle_no=body.vehicle_no.strip().upper(), container_no=body.container_no.strip().upper(),
        carrier_name=body.carrier_name.strip(), cargo_type=body.cargo_type,
        expected_pallets=body.expected_pallets, scheduled_start=body.scheduled_start,
        scheduled_end=body.scheduled_end, notes=body.notes.strip(), created_by=user.id)
    active_docks = db.scalars(select(WarehouseLocation).where(
        WarehouseLocation.tenant_id == user.tenant_id, WarehouseLocation.zone_type == "dock",
        WarehouseLocation.active.is_(True)).with_for_update()).all()
    if not active_docks:
        raise HTTPException(409, "Configure at least one active dock before booking inbound appointments")
    overlapping = db.scalars(select(DockAppointment).where(
        DockAppointment.tenant_id == user.tenant_id,
        DockAppointment.status.in_(["scheduled", "arrived", "unloading"]),
        DockAppointment.scheduled_start < body.scheduled_end,
        DockAppointment.scheduled_end > body.scheduled_start)).all()
    points = [(body.scheduled_start, 1), (body.scheduled_end, -1)]
    for existing in overlapping:
        existing_start, existing_end = as_utc(existing.scheduled_start), as_utc(existing.scheduled_end)
        points.extend(((max(body.scheduled_start, existing_start), 1),
            (min(body.scheduled_end, existing_end), -1)))
    concurrent = peak = 0
    for _, delta in sorted(points, key=lambda point: (point[0], point[1])):
        concurrent += delta
        peak = max(peak, concurrent)
    if peak > len(active_docks):
        raise HTTPException(409, f"This time window exceeds active dock capacity ({len(active_docks)})")
    db.add(item)
    db.commit()
    db.refresh(item)
    return _dock_appointment_dict(item)


@app.post("/api/v1/yard/appointments/{appointment_id}/arrive")
def confirm_dock_arrival(appointment_id: str,
    user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    item = db.scalar(select(DockAppointment).where(
        DockAppointment.id == appointment_id, DockAppointment.tenant_id == user.tenant_id).with_for_update())
    if not item:
        raise HTTPException(404, "Inbound appointment not found")
    if item.status != "scheduled":
        raise HTTPException(409, "Only scheduled appointments can be checked in")
    item.status = "arrived"
    item.actual_arrival = utcnow()
    item.arrived_by = user.id
    db.commit()
    db.refresh(item)
    return _dock_appointment_dict(item)


@app.post("/api/v1/yard/appointments/{appointment_id}/assign-dock")
def assign_appointment_dock(appointment_id: str, body: DockAssignmentIn,
    user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    item = db.scalar(select(DockAppointment).where(
        DockAppointment.id == appointment_id, DockAppointment.tenant_id == user.tenant_id).with_for_update())
    if not item:
        raise HTTPException(404, "Inbound appointment not found")
    if item.status != "arrived":
        raise HTTPException(409, "Confirm actual arrival before assigning a dock")
    dock = db.scalar(select(WarehouseLocation).where(
        WarehouseLocation.tenant_id == user.tenant_id, WarehouseLocation.code == body.dock_code.strip(),
        WarehouseLocation.zone_type == "dock", WarehouseLocation.active.is_(True)).with_for_update())
    if not dock:
        raise HTTPException(404, "Active dock was not found")
    occupied_appointment = db.scalar(select(DockAppointment).where(
        DockAppointment.tenant_id == user.tenant_id, DockAppointment.dock_code == dock.code,
        DockAppointment.status == "unloading", DockAppointment.id != item.id).limit(1))
    latest_scan = db.scalar(select(Operation).where(
        Operation.tenant_id == user.tenant_id, Operation.location == dock.code,
        Operation.action.in_(["dock_in", "dock_out"])).order_by(Operation.occurred_at.desc()).limit(1))
    if occupied_appointment or (latest_scan and latest_scan.action == "dock_in"):
        raise HTTPException(409, "Dock is currently occupied")
    item.dock_code = dock.code
    item.status = "unloading"
    item.dock_assigned_at = utcnow()
    item.dock_assigned_by = user.id
    db.commit()
    db.refresh(item)
    return _dock_appointment_dict(item)


@app.post("/api/v1/yard/appointments/{appointment_id}/complete")
def complete_dock_appointment(appointment_id: str,
    user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    item = db.scalar(select(DockAppointment).where(
        DockAppointment.id == appointment_id, DockAppointment.tenant_id == user.tenant_id).with_for_update())
    if not item:
        raise HTTPException(404, "Inbound appointment not found")
    if item.status != "unloading":
        raise HTTPException(409, "Only an assigned active unload can be completed")
    item.status = "completed"
    item.actual_departure = utcnow()
    item.completed_by = user.id
    db.commit()
    db.refresh(item)
    return _dock_appointment_dict(item)


@app.post("/api/v1/yard/appointments/{appointment_id}/cancel")
def cancel_dock_appointment(appointment_id: str,
    user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    item = db.scalar(select(DockAppointment).where(
        DockAppointment.id == appointment_id, DockAppointment.tenant_id == user.tenant_id).with_for_update())
    if not item:
        raise HTTPException(404, "Inbound appointment not found")
    if item.status not in {"scheduled", "arrived"}:
        raise HTTPException(409, "Only a scheduled or arrived appointment can be cancelled")
    item.status = "cancelled"
    db.commit()
    db.refresh(item)
    return _dock_appointment_dict(item)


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


HR_MANAGED = "这个仓由 HR 托管：连接、换钥匙、停用都在 HR 的仓库页操作"


def refuse_if_hr_managed(tenant: Tenant) -> None:
    """A warehouse HR opened or adopted through the platform API (managed_by 'hr'): its link (HR address, push key, SSO
    secret) is HR's to change — a pasted 对接码, 断开 or a manual ERP key here would break sign-on and the pushes."""
    if (tenant.managed_by or "") == "hr":
        raise HTTPException(409, HR_MANAGED)


@app.put("/api/v1/settings/erp")
def configure_erp(body: IntegrationIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    tenant = db.get(Tenant, user.tenant_id)
    refuse_if_hr_managed(tenant)
    tenant.erp_warehouse_code = body.warehouse_code
    # ERP scope is a warehouse/worksite only. Do not bind a partner client here.
    tenant.erp_client_code = ""
    tenant.erp_key_ciphertext = encrypt_key(body.api_key)
    blocked = db.scalars(select(Outbox).where(Outbox.tenant_id == user.tenant_id, Outbox.state == "blocked")).all()
    for item in blocked:
        item.state, item.next_attempt_at, item.last_error = "pending", utcnow(), ""
    db.commit()
    return {"connected": True, "warehouse_code": tenant.erp_warehouse_code, "scope": "warehouse_workforce_only", "ingest_url_configured": bool(hr_ingest_url(tenant))}


def _requeue_blocked(db: Session, tenant_id: str) -> int:
    blocked = db.scalars(select(Outbox).where(Outbox.tenant_id == tenant_id, Outbox.state == "blocked")).all()
    for item in blocked:
        item.state, item.next_attempt_at, item.last_error = "pending", utcnow(), ""
    return len(blocked)


@app.get("/api/v1/settings/hr-link")
def hr_link_status(user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    """对接 HR 系统: is this warehouse paired, with which HR, and is the sync queue flowing (never the secrets)."""
    return _hr_link_status(db, db.get(Tenant, user.tenant_id))


@app.put("/api/v1/settings/hr-link")
def hr_link_connect(body: HrLinkIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    """Paste the 对接码 from HR: stores address, warehouse, push key and SSO secret (encrypted) for this
    warehouse, re-queues blocked events and tries the key against HR once."""
    tenant = db.get(Tenant, user.tenant_id)
    refuse_if_hr_managed(tenant)
    data = decode_pairing_code(body.code)
    if data["tenant_slug"] and data["tenant_slug"] != tenant.slug:
        raise HTTPException(422, f"对接码是给仓库 {data['tenant_slug']} 的，当前登录的是 {tenant.slug}")
    tenant.erp_warehouse_code = data["warehouse_code"]
    tenant.erp_client_code = ""  # work scope only: never bind a partner client here
    tenant.erp_key_ciphertext = encrypt_key(data["ingest_key"])
    tenant.hr_url = data["hr_url"]
    tenant.hr_sso_secret_ciphertext = encrypt_key(data["sso_secret"])
    tenant.hr_linked_at = utcnow()
    requeued = _requeue_blocked(db, tenant.id)
    db.commit()
    ping = hr_ping(data["hr_url"], data["ingest_key"])
    return {"connected": True, "hr_url": tenant.hr_url, "warehouse_code": tenant.erp_warehouse_code, "instance_name": data["instance_name"],
            "linked_at": as_utc(tenant.hr_linked_at).isoformat(), "requeued": requeued, "ping": ping}


@app.delete("/api/v1/settings/hr-link")
def hr_link_disconnect(user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    """断开: forget the HR address, push key and SSO secret (the warehouse code stays for a later re-link)."""
    tenant = db.get(Tenant, user.tenant_id)
    refuse_if_hr_managed(tenant)
    tenant.hr_url, tenant.hr_sso_secret_ciphertext, tenant.hr_linked_at, tenant.erp_key_ciphertext = "", "", None, ""
    db.commit()
    return _hr_link_status(db, tenant)


@app.post("/api/v1/users", status_code=201)
def add_user(body: UserIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    if body.role not in {"admin", "client", "worker"}:
        raise HTTPException(422, "role must be admin, client, or worker")
    if body.role == "client" and not body.client_code.strip():
        raise HTTPException(422, "client_code is required for client portal users")
    if body.role == "worker" and not body.employee_no.strip():
        raise HTTPException(422, "employee_no is required for worker accounts")
    if body.role == "worker":  # 4.1: a worker HR's roster manages comes in from HR, never with a second, local password
        from ext.hrsync import roster_local_refusal
        refusal = roster_local_refusal(db, db.get(Tenant, user.tenant_id), body.employee_no)
        if refusal:
            raise HTTPException(409, refusal)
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
    safe = zpl_safe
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
    db.execute(update(SKU).where(SKU.id == sku.id, SKU.tenant_id == user.tenant_id)
        .values(on_hand=SKU.on_hand + body.quantity, location=loc.code, updated_at=utcnow()))
    db.add(lot)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Lot already exists at this location; use a stock movement")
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
    source_location: str = "", target_location: str = "", event_id: str = Query(default="", max_length=160),
    user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    fingerprint = request_fingerprint(sku_code, quantity, source_location, target_location)
    if event_id:
        prior = find_dedupe(db, user.tenant_id, "replenish", event_id, fingerprint)
        if prior:
            return {**json.loads(prior.result_json or "{}"), "duplicate": True}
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
        adjust_lot_quantity(db, lot.id, -qty)
        target_lot = db.scalar(select(InventoryLot).where(InventoryLot.tenant_id == user.tenant_id,
            InventoryLot.sku_id == sku.id, InventoryLot.location_id == pick_target.id, InventoryLot.lot_code == lot.lot_code))
        if target_lot:
            adjust_lot_quantity(db, target_lot.id, qty)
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
    result = {"sku": sku.sku, "quantity": quantity, "target_location": pick_target.code, "fifo_moves": moves}
    if event_id:
        db.add(RequestDedupe(tenant_id=user.tenant_id, scope="replenish", event_id=event_id,
            fingerprint=fingerprint, result_json=json.dumps(result, ensure_ascii=False)))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        prior = find_dedupe(db, user.tenant_id, "replenish", event_id, fingerprint) if event_id else None
        if prior:
            return {**json.loads(prior.result_json or "{}"), "duplicate": True}
        raise
    return {**result, "duplicate": False}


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
    return {"id": row.id, "name": row.name, "provider": row.provider, "client_code": row.client_code,
        "needs_client_binding": not row.client_code,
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
    if not body.client_code.strip():
        raise HTTPException(422, "client_code is required: a connector may only create orders for one client")
    ciphertext = encrypt_key(body.credential) if body.credential else ""
    row = ChannelConnector(tenant_id=user.tenant_id, name=body.name.strip(), provider=body.provider.lower().strip(),
        client_code=body.client_code.strip(),
        service_types_json=json.dumps(sorted({x.strip().upper() for x in body.service_types if x.strip()})),
        sync_modes_json=json.dumps(body.sync_modes), credential_ciphertext=ciphertext,
        config_json=json.dumps(body.config, ensure_ascii=False))
    db.add(row)
    db.commit()
    db.refresh(row)
    return connector_dict(row)


class ConnectorClientIn(BaseModel):
    client_code: str = Field(min_length=1, max_length=100)


@app.put("/api/v1/connectors/{connector_id}/client")
def bind_channel_connector_client(connector_id: str, body: ConnectorClientIn, user: User = Depends(require_roles("admin")),
        db: Session = Depends(db_session)):
    """Bind a legacy connector to its client once; a bound connector's client cannot be changed."""
    row = db.scalar(select(ChannelConnector).where(ChannelConnector.id == connector_id,
        ChannelConnector.tenant_id == user.tenant_id).with_for_update())
    if not row:
        raise HTTPException(404, "Connector not found")
    code = body.client_code.strip()
    if row.client_code and row.client_code != code:
        raise HTTPException(409, "Connector is already bound to another client; create a new connector instead")
    row.client_code = code
    db.commit()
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
    if not keys_match(expected, x_connector_key):
        raise HTTPException(401, "Invalid connector key")
    if tenant_inactive(db.get(Tenant, connector.tenant_id)):  # 停用 warehouse: no orders pile up where nobody can sign in
        raise HTTPException(403, TENANT_INACTIVE)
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
    if not connector.client_code:
        # Connectors created before client binding existed must be bound before they may create orders.
        raise HTTPException(409, "Connector is not bound to a client; an administrator must set its client_code first")
    if body.client_code != connector.client_code:
        raise HTTPException(403, "This connector is not authorized to create orders for that client")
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
    # 0.7 / C§5.5: the list never carries the label itself (end-customer data); a label is printed per shipment / parcel
    return [{**{k: v for k, v in shipment_dict(x).items() if k != "label_content"}, "has_label": bool(x.label_content)} for x in rows]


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
    own_stock = own_stock_enabled(db, user.tenant_id)
    if not content and body.label_format == "zpl" and own_stock:  # placeholder label: own stock only (0.10)
        content = f"^XA^PW800^LL400^FO40,40^A0N,38,38^FD{zpl_safe(order.external_ref, 38)}^FS^FO40,110^A0N,28,28^FD{zpl_safe(order.ship_to_name, 38)}^FS^FO40,160^A0N,24,24^FD{zpl_safe(order.ship_to_country)}^FS^FO40,230^BY3^BCN,90,Y,N,N^FD{zpl_safe(body.tracking_no or body.shipment_ref, 160)}^FS^XZ"
    # outside own stock, as v2 add_package: a tracking number without a label = 'tracking_only' (the label is not in this
    # system); neither = 「待面单」 until the warehouse's label comes
    state = "label_ready" if content or own_stock else "tracking_only" if body.tracking_no.strip() else "awaiting_label"
    row = ShipmentRecord(tenant_id=user.tenant_id, order_id=order.id, shipment_ref=body.shipment_ref,
        carrier=body.carrier.lower(), carrier_service=body.carrier_service, tracking_no=body.tracking_no,
        label_format=body.label_format, label_content=content, state=state)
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
    if not wave:
        raise HTTPException(404, "Pick wave is not open")
    fingerprint = request_fingerprint(wave.id, body.allocation_id, body.quantity)
    if body.event_id and find_dedupe(db, user.tenant_id, "pick", body.event_id, fingerprint):
        return {**wave_dict(wave, db), "duplicate": True}
    if wave.status not in {"released", "picking"}:
        raise HTTPException(409, "Pick wave is not open")
    allocation = db.scalar(select(PickAllocation).where(PickAllocation.id == body.allocation_id,
        PickAllocation.wave_id == wave.id))
    if not allocation:
        raise HTTPException(404, "Pick allocation not found in this wave")
    picked = db.execute(update(PickAllocation).where(PickAllocation.id == allocation.id,
        PickAllocation.picked_qty + body.quantity <= PickAllocation.quantity)
        .values(picked_qty=PickAllocation.picked_qty + body.quantity))
    if picked.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "Picked quantity exceeds the reserved allocation")
    db.execute(update(OMSOrderLine).where(OMSOrderLine.id == allocation.order_line_id)
        .values(picked_qty=OMSOrderLine.picked_qty + body.quantity))
    if body.event_id:
        db.add(RequestDedupe(tenant_id=user.tenant_id, scope="pick", event_id=body.event_id, fingerprint=fingerprint))
    wave.status = "picking"
    db.flush()
    allocations = db.scalars(select(PickAllocation).where(PickAllocation.wave_id == wave.id)).all()
    if all(x.picked_qty == x.quantity for x in allocations):
        wave.status = "picked"
        for order in db.scalars(select(OMSOrder).where(OMSOrder.wave_id == wave.id)).all():
            # An order is picked only when every line is complete (a short-picked order stays in exception).
            lines = db.scalars(select(OMSOrderLine).where(OMSOrderLine.order_id == order.id)).all()
            if order.status == "picking" and all(line.picked_qty >= line.quantity for line in lines):
                order.status = "picked"
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if body.event_id and find_dedupe(db, user.tenant_id, "pick", body.event_id, fingerprint):
            db.refresh(wave)
            return {**wave_dict(wave, db), "duplicate": True}
        raise
    db.refresh(wave)
    return {**wave_dict(wave, db), "duplicate": False}


@app.post("/api/v1/oms/orders/{order_id}/ship")
def ship_oms_order(order_id: str, body: ShipOrderIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    order = db.scalar(select(OMSOrder).where(OMSOrder.id == order_id, OMSOrder.tenant_id == user.tenant_id).with_for_update())
    if not order:
        raise HTTPException(404, "OMS order not found")
    if order.status != "picked":
        raise HTTPException(409, "All wave allocations must be picked before shipment")
    if (order.intercept_status or "none") != "none":
        raise HTTPException(409, "The client asked to intercept this order; do not ship it")
    # Claim the order atomically so two concurrent ship requests cannot both post stock.
    claimed = db.execute(update(OMSOrder).where(OMSOrder.id == order.id, OMSOrder.status == "picked")
        .values(status="shipped", tracking_no=body.tracking_no))
    if claimed.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "All wave allocations must be picked before shipment")
    allocations = db.scalars(select(PickAllocation).where(PickAllocation.order_id == order.id).with_for_update()).all()
    for allocation in allocations:
        if allocation.picked_qty != allocation.quantity:
            db.rollback()
            raise HTTPException(409, "Order has unpicked items")
    for allocation in allocations:
        line = db.get(OMSOrderLine, allocation.order_line_id)
        posted = db.execute(update(InventoryLot).where(InventoryLot.id == allocation.lot_id,
            InventoryLot.tenant_id == user.tenant_id, InventoryLot.quantity >= allocation.quantity,
            InventoryLot.reserved_qty >= allocation.quantity).values(
            quantity=InventoryLot.quantity - allocation.quantity,
            reserved_qty=InventoryLot.reserved_qty - allocation.quantity))
        if posted.rowcount != 1:
            db.rollback()
            raise HTTPException(409, "Reserved FIFO stock changed; shipment stopped")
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
        result = db.execute(update(SKU).where(SKU.id == line.sku_id, SKU.on_hand >= line.quantity)
            .values(on_hand=SKU.on_hand - line.quantity, updated_at=utcnow()))
        if result.rowcount != 1:
            db.rollback()
            raise HTTPException(409, f"Insufficient total stock for {line.sku}")
    # Same downstream effects as the v2 handover: outbound fee, upstream event, platform tracking push.
    from ext.common import charge
    from ext.openapi import emit
    from ext.platforms import queue_shipment_confirmation
    charge(db, user.tenant_id, order.client_code, "outbound_order", 1, dedupe_key=f"outbound-order:{order.id}",
           ref_type="order", ref_id=order.id, ref_no=order.external_ref, actor_id=user.id)
    emit(db, user.tenant_id, order.client_code, "order.shipped", {"order_ref": order.external_ref, "status": "shipped",
         "parcels": [{"tracking_no": body.tracking_no, "carrier": ""}] if body.tracking_no else []})
    queue_shipment_confirmation(db, order)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "This order was already shipped")
    return {**order_dict(order, db), "shipped_units": total}


@app.post("/api/v1/admin/demo-data")
def seed_demo_data(user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    """Idempotently add clearly named, removable WMS/OMS exercise data to this tenant."""
    require_own_stock(db, user.tenant_id)  # 0.10: demo sellers, balances and stock only where own stock is on (409 else)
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
    demo_appointment = db.scalar(select(DockAppointment).where(
        DockAppointment.tenant_id == tenant_id, DockAppointment.appointment_no == "DEMO-APT-001"))
    if not demo_appointment:
        slot_start = utcnow() + timedelta(hours=2)
        demo_appointment = DockAppointment(tenant_id=tenant_id, appointment_no="DEMO-APT-001",
            vehicle_no="DEMO-TRUCK-01", container_no="DEMO-CNTR-001", carrier_name="演示承运商",
            cargo_type="container", expected_pallets=16, scheduled_start=slot_start,
            scheduled_end=slot_start + timedelta(hours=2), status="scheduled", notes="DEMO test appointment",
            created_by=user.id)
        db.add(demo_appointment)
    elif demo_appointment.status == "scheduled" and as_utc(demo_appointment.scheduled_end) < utcnow():
        demo_appointment.scheduled_start = utcnow() + timedelta(hours=2)
        demo_appointment.scheduled_end = demo_appointment.scheduled_start + timedelta(hours=2)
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
            db.add(ChannelConnector(tenant_id=tenant_id, name=name, provider=provider, client_code="DEMO-CLIENT",
                service_types_json=json.dumps(service_types, ensure_ascii=False),
                sync_modes_json=json.dumps(["pull", "push", "webhook"]), state="demo_unconnected",
                config_json=json.dumps({"demo": True, "mapping_review_required": True}, ensure_ascii=False)))
    db.commit()
    return {"created": True, "demo_prefix": "DEMO-", "sku": sku.sku,
        "appointment": demo_appointment.appointment_no,
        "orders": [order.external_ref, *service_orders], "locations": list(locations),
        "demo_connectors": [x[0] for x in connector_specs],
        "service_codes": ["快转", "FBA", "FBC", "FBE", "MSF", "MCF", "VC", "VFLEX"],
        "instructions": ["释放 DEMO-OMS-10001；6 件拣选库存会提示补货。",
            "执行补货建议，将最早批次从 RES-A01 补到 PICK-A01。",
            "再次释放订单、生成波次、按路径拣货并出库。",
            "DEMO connectors are templates only; add each provider's real credentials and mapping before live sync."]}


def _sql_default(column, dialect_name: str) -> str:
    default = column.default
    if default is None or not getattr(default, "is_scalar", False):
        return ""
    value = default.arg
    if isinstance(value, bool):
        literal = ("1" if value else "0") if dialect_name == "sqlite" else ("TRUE" if value else "FALSE")
    elif isinstance(value, (int, float)):
        literal = str(value)
    elif isinstance(value, str):
        literal = "'" + value.replace("'", "''") + "'"
    else:
        return ""
    return f" DEFAULT {literal}"


def ensure_added_columns() -> None:
    """create_all does not alter existing tables: add every column introduced later as a
    nullable column with its scalar default, so existing warehouses upgrade in place."""
    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())
    for table in Base.metadata.sorted_tables:
        if table.name not in existing_tables:
            continue
        present = {x["name"]: x for x in inspector.get_columns(table.name)}
        for column in table.columns:
            if column.name in present:
                # Widen VARCHAR columns the model has since enlarged (only ever grows; SQLite ignores lengths).
                old_len = getattr(present[column.name]["type"], "length", None)
                new_len = getattr(column.type, "length", None)
                if engine.dialect.name == "postgresql" and isinstance(column.type, String) and old_len and new_len and new_len > old_len:
                    with engine.begin() as connection:
                        connection.execute(text(f'ALTER TABLE {table.name} ALTER COLUMN {column.name} TYPE VARCHAR({new_len})'))
                continue
            column_type = column.type.compile(dialect=engine.dialect)
            ddl = f'ALTER TABLE {table.name} ADD COLUMN {column.name} {column_type}{_sql_default(column, engine.dialect.name)}'
            with engine.begin() as connection:
                connection.execute(text(ddl))
    # 智能体模型 keys per warehouse: provider stops being unique on its own (tenant_id + provider is), SQLite and PostgreSQL
    from ext.ai_admin import migrate_tenant_scope
    migrate_tenant_scope(engine)
    # one-off data clean-ups of earlier releases (SQLite and PostgreSQL alike; idempotent, a cheap no-op once done)
    from ext.workorders import cleanup_legacy_data
    cleanup_legacy_data(engine)


def bootstrap() -> None:
    """Create the first isolated warehouse admin once, only when explicitly configured."""
    Base.metadata.create_all(engine)
    ensure_added_columns()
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



def reset_admin_password_on_boot() -> None:
    """Recovery: set a warehouse admin's password from the environment while WMS_ADMIN_RESET_ONCE=1.

    Remove both variables after logging in; while they stay set, every restart puts this password back.
    """
    if os.getenv("WMS_ADMIN_RESET_ONCE") != "1":
        return
    password = os.getenv("WMS_ADMIN_RESET_PASSWORD", "")
    username = (os.getenv("WMS_ADMIN_RESET_USER") or os.getenv("WMS_BOOTSTRAP_ADMIN", "")).strip()
    slug = (WMS_INSTANCE_SLUG or os.getenv("WMS_BOOTSTRAP_TENANT", "")).strip().lower()
    if len(password) < 12 or not username or not slug:
        print("Admin password not reset: WMS_ADMIN_RESET_PASSWORD (12+ characters), the admin username and the warehouse slug are required.")
        return
    with SessionLocal() as db:
        tenant = db.scalar(select(Tenant).where(Tenant.slug == slug))
        user = tenant and db.scalar(select(User).where(
            User.tenant_id == tenant.id, User.username == username, User.role == "admin"))
        if not user:
            print(f"Admin password not reset: no admin '{username}' in warehouse '{slug}'.")
            return
        if not pwd.verify(password, user.password_hash) or not user.active:
            user.password_hash, user.active = pwd.hash(password), True
            db.commit()
            print(f"Admin password reset for '{username}' in warehouse '{slug}'. Remove WMS_ADMIN_RESET_ONCE and WMS_ADMIN_RESET_PASSWORD now.")


def seed_qa_data_on_boot() -> None:
    """Load the isolated TEST WMS exercise set once when explicitly enabled."""
    if os.getenv("WMS_SEED_DEMO_DATA_ON_BOOT") != "1":
        return
    slug = (WMS_INSTANCE_SLUG or os.getenv("WMS_BOOTSTRAP_TENANT", "")).strip().lower()
    if not slug:
        print("TEST WMS data not loaded: set WMS_INSTANCE_SLUG to target one tenant.")
        return
    from ext.clean_start import marker
    with engine.connect() as conn:
        if marker(conn, slug):
            print(f"TEST WMS data not loaded: tenant '{slug}' had a clean start (test data purged); remove WMS_SEED_DEMO_DATA_ON_BOOT.")
            return
    with SessionLocal() as db:
        tenant = db.scalar(select(Tenant).where(Tenant.slug == slug))
        if tenant is None:
            print(f"TEST WMS data not loaded: tenant '{slug}' does not exist.")
            return
        admin = db.scalar(select(User).where(
            User.tenant_id == tenant.id, User.role == "admin"
        ).limit(1))
        if admin is None:
            print(f"TEST WMS data not loaded: tenant '{slug}' has no admin.")
            return
        if not own_stock_enabled(db, tenant):  # seed_demo_data answers 409 there; at import time that stopped the start
            print(f"TEST WMS data not loaded: own stock is off in tenant '{slug}' (needs mode stock and WMS_ALLOW_STOCK=1).")
            return
        result = seed_demo_data(admin, db)
        print(f"TEST WMS demo data seeded for tenant '{slug}': {len(result['orders'])} orders, {len(result['locations'])} locations.")

import ext  # noqa: E402  (overseas-warehouse extension: /api/v2, PDA, console, client portal)
ext.register(app)

# WMS_SKIP_BOOTSTRAP=1: import without touching the database (no create_all / added columns / clean-ups, no admin
# bootstrap, no password reset, no demo seed) — the read-only mode switch report (scripts/mode_switch_report.py) sets it
if os.getenv("WMS_SKIP_BOOTSTRAP", "").strip() != "1":
    bootstrap()
    from ext.clean_start import run_on_boot as _purge_test_data
    _purge_test_data(engine)   # WMS_PURGE_TEST_DATA=report | confirm-<date>: clean start, admin + HR pairing only
    reset_admin_password_on_boot()
    seed_qa_data_on_boot()
