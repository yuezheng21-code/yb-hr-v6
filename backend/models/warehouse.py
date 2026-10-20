from __future__ import annotations
from datetime import datetime
from typing import Any, Optional
from sqlalchemy import JSON, String, Integer, Float, Text
from sqlalchemy.orm import Mapped, mapped_column
from backend.database import Base


class Warehouse(Base):
    __tablename__ = "warehouses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(10), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    zone: Mapped[Optional[str]] = mapped_column(String(20))
    address: Mapped[Optional[str]] = mapped_column(String(200))
    latitude: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    longitude: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    clock_radius_m: Mapped[int] = mapped_column(Integer, nullable=False, default=1000)
    manager: Mapped[Optional[str]] = mapped_column(String(100))
    phone: Mapped[Optional[str]] = mapped_column(String(30))
    biz_line: Mapped[Optional[str]] = mapped_column(String(10))
    client_settlement_type: Mapped[Optional[str]] = mapped_column(String(20))
    rate_hourly: Mapped[Optional[float]] = mapped_column(Float)
    rate_load_20gp: Mapped[Optional[float]] = mapped_column(Float)
    rate_unload_20gp: Mapped[Optional[float]] = mapped_column(Float)
    rate_load_40gp: Mapped[Optional[float]] = mapped_column(Float)
    rate_unload_40gp: Mapped[Optional[float]] = mapped_column(Float)
    rate_45hc: Mapped[Optional[float]] = mapped_column(Float)

    # Versioned, warehouse-specific recording and disclosure profiles.
    capture_profile: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    client_export_profile: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    settlement_profile: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="active")
    notes: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
