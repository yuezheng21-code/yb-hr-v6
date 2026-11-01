"""Client-warehouse WMS deployments reachable from HR by single sign-on, and per-person access overrides."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base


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
