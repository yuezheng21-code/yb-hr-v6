from __future__ import annotations

from datetime import datetime
from typing import Any, Optional
from sqlalchemy import DateTime, Float, ForeignKey, Index, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from backend.database import Base


class WMSDocument(Base):
    __tablename__ = "wms_documents"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    doc_no: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    doc_type: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    business_type: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    warehouse_code: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    owner_code: Mapped[Optional[str]] = mapped_column(String(80), index=True)
    source_channel: Mapped[Optional[str]] = mapped_column(String(40))
    external_ref: Mapped[Optional[str]] = mapped_column(String(120), index=True)
    status: Mapped[str] = mapped_column(String(20), default="planned", nullable=False, index=True)
    lines: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    notes: Mapped[Optional[str]] = mapped_column(Text)
    created_by: Mapped[str] = mapped_column(String(100), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


class WMSInventory(Base):
    __tablename__ = "wms_inventory"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    warehouse_code: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    owner_code: Mapped[Optional[str]] = mapped_column(String(80), index=True)
    sku: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    lot_no: Mapped[Optional[str]] = mapped_column(String(80))
    bin_code: Mapped[Optional[str]] = mapped_column(String(80), index=True)
    fnsku: Mapped[Optional[str]] = mapped_column(String(80), index=True)
    quantity: Mapped[float] = mapped_column(Float, default=0, nullable=False)
    reserved: Mapped[float] = mapped_column(Float, default=0, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)
    __table_args__ = (UniqueConstraint("warehouse_code", "owner_code", "sku", "lot_no", "bin_code", name="uq_wms_inventory_position"),)


class WMSEvent(Base):
    __tablename__ = "wms_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    warehouse_code: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    document_id: Mapped[Optional[int]] = mapped_column(ForeignKey("wms_documents.id", ondelete="SET NULL"), index=True)
    event_key: Mapped[Optional[str]] = mapped_column(String(100), unique=True)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    sku: Mapped[Optional[str]] = mapped_column(String(120), index=True)
    quantity: Mapped[Optional[float]] = mapped_column(Float)
    from_bin: Mapped[Optional[str]] = mapped_column(String(80))
    to_bin: Mapped[Optional[str]] = mapped_column(String(80))
    reference: Mapped[Optional[str]] = mapped_column(String(120), index=True)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    actor: Mapped[str] = mapped_column(String(100), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False, index=True)


class WMSDock(Base):
    __tablename__ = "wms_docks"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    warehouse_code: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    dock_code: Mapped[str] = mapped_column(String(40), nullable=False)
    dock_type: Mapped[str] = mapped_column(String(16), default="both", nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="available", nullable=False)
    current_vehicle_id: Mapped[Optional[int]] = mapped_column(ForeignKey("wms_vehicles.id", ondelete="SET NULL"))
    __table_args__ = (UniqueConstraint("warehouse_code", "dock_code", name="uq_wms_dock_code"),)


class WMSVehicle(Base):
    __tablename__ = "wms_vehicles"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    warehouse_code: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    plate_no: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    carrier: Mapped[Optional[str]] = mapped_column(String(100))
    driver_name: Mapped[Optional[str]] = mapped_column(String(80))
    phone: Mapped[Optional[str]] = mapped_column(String(32))
    appointment_ref: Mapped[Optional[str]] = mapped_column(String(120), index=True)
    direction: Mapped[str] = mapped_column(String(12), default="inbound")
    status: Mapped[str] = mapped_column(String(20), default="reported", index=True)
    dock_id: Mapped[Optional[int]] = mapped_column(ForeignKey("wms_docks.id", ondelete="SET NULL"))
    reported_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    dispatched_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    notes: Mapped[Optional[str]] = mapped_column(Text)


Index("ix_wms_inventory_lookup", WMSInventory.warehouse_code, WMSInventory.sku)
