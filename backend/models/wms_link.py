"""Client-warehouse WMS deployments reachable from HR by single sign-on, the WMS services HR provisions warehouses on,
and per-person access overrides."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base


class WmsDeployment(Base):
    """One WMS service (base URL + platform key) that hosts the WMS warehouses (tenants) HR opens with 开通 WMS
    (docs/HR与WMS仓库打通方案.md 3.c, contract P1: /api/v1/platform/tenants/{slug}). Normally there is one; a client whose
    contract requires its own database gets its own deployment. The platform key is Fernet-encrypted
    (services/wms_sso.encrypt_secret) and never returned — only key_hint (last 4 characters)."""
    __tablename__ = "wms_deployments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    base_url: Mapped[str] = mapped_column(String(300), nullable=False)
    platform_key_cipher: Mapped[str] = mapped_column(Text, nullable=False)
    key_hint: Mapped[Optional[str]] = mapped_column(String(8))
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    notes: Mapped[Optional[str]] = mapped_column(String(500))
    last_check_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    last_check_result: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
    updated_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow(), onupdate=lambda: datetime.utcnow())


class WmsInstance(Base):
    __tablename__ = "wms_instances"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    warehouse_code: Mapped[Optional[str]] = mapped_column(String(10), ForeignKey("warehouses.code"), nullable=True, index=True)
    base_url: Mapped[str] = mapped_column(String(300), nullable=False)
    tenant_slug: Mapped[str] = mapped_column(String(80), nullable=False)
    secret_cipher: Mapped[str] = mapped_column(Text, nullable=False)  # shared WMS_SSO_SECRET, encrypted
    ingest_source_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)  # the IngestSource the 对接码 rotates
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    notes: Mapped[Optional[str]] = mapped_column(String(500))
    created_by: Mapped[Optional[str]] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
    # 下发通道 (P0-8): when this WMS last pulled /api/v1/wms/downlink and the snapshot version it got (shown in HR)
    downlink_pulled_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    downlink_version: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    # HR 托管 (开通 WMS from the warehouse page): the deployment that hosts the tenant; NULL = 手工对接 by 对接码. A managed
    # instance follows its warehouse (code, address and slug are not edited by hand) and keeps the ingest key it last
    # sent, encrypted like the SSO secret, so 同步 can resend the same values (idempotent) until rotate is asked for.
    deployment_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("wms_deployments.id"), nullable=True, index=True)
    ingest_key_cipher: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    wms_mode: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)  # the mode last sent to the WMS
    last_sync_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    last_sync_error: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)


class WmsOrderMapping(Base):
    """工单映射 (docs/WMS作业中枢与仓库方系统对接方案.md 3.4): which work package and operation code a warehouse owner's
    document maps to in one client-warehouse WMS — (external system, document type, owner, task type) → (work package,
    operation). Kept in HR because the work packages are here; sent to that WMS with the downlink snapshot (P0-8), where it
    becomes WorkOrderMapping rows with source 'hr_snapshot' (read-only there). NULL / '' fields match anything. The
    delivery model is always the work package's, never stored here."""
    __tablename__ = "wms_order_mappings"
    __table_args__ = (Index("ix_wms_order_mapping_instance", "instance_id", "active"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    instance_id: Mapped[int] = mapped_column(Integer, ForeignKey("wms_instances.id"), nullable=False, index=True)
    external_system_code: Mapped[Optional[str]] = mapped_column(String(60), nullable=True)  # the WMS's 外部系统 code; NULL = any
    external_doc_type: Mapped[str] = mapped_column(String(30), nullable=False, default="")  # lower case; '' = any
    owner_code: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)  # 货主 in the owner's system; NULL = any
    task_type: Mapped[str] = mapped_column(String(30), nullable=False, default="")  # WMS task type key; '' = any
    work_package_id: Mapped[int] = mapped_column(Integer, ForeignKey("work_packages.id"), nullable=False, index=True)
    operation_type_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("operation_types.id"), nullable=True)
    operation_code: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)  # = OperationType.code
    daily_capacity: Mapped[int] = mapped_column(Integer, nullable=False, default=0)  # 0 = no limit
    capacity_unit: Mapped[str] = mapped_column(String(10), nullable=False, default="orders")  # orders / units
    release_target: Mapped[str] = mapped_column(String(12), nullable=False, default="auto")  # auto / task / return / vas / inbound
    required_evidence_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # [{"type": "photo", "count": 2}]
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    notes: Mapped[Optional[str]] = mapped_column(String(300))
    created_by: Mapped[Optional[str]] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
    updated_by: Mapped[Optional[str]] = mapped_column(String(100))
    updated_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow(), onupdate=lambda: datetime.utcnow())


class WmsUserLink(Base):
    """Overrides the role derived from the HR role: grant (e.g. a client account with its client code) or block."""
    __tablename__ = "wms_user_links"
    __table_args__ = (UniqueConstraint("instance_id", "user_id", name="uq_wms_user_link"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    instance_id: Mapped[int] = mapped_column(Integer, ForeignKey("wms_instances.id"), nullable=False, index=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    role: Mapped[str] = mapped_column(String(10), nullable=False)  # admin / worker / client / none
    client_code: Mapped[Optional[str]] = mapped_column(String(100))
    updated_by: Mapped[Optional[str]] = mapped_column(String(100))
