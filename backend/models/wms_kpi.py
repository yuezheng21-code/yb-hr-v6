"""Daily warehouse KPIs pushed by the paired WMS (POST /api/v1/ext/kpis) for the SLA report: receiving accuracy,
same-day dispatch, inventory accuracy, damage and exceptions — counts only, per warehouse, client code and day."""
from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from sqlalchemy import Date, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base


class WmsKpiDaily(Base):
    __tablename__ = "wms_kpi_daily"
    __table_args__ = (
        UniqueConstraint("warehouse_code", "client", "day", name="uq_wms_kpi_daily"),
        Index("ix_wms_kpi_daily_site_day", "warehouse_code", "day"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    warehouse_code: Mapped[str] = mapped_column(String(10), nullable=False)
    client: Mapped[str] = mapped_column(String(100), nullable=False, default="")  # WMS client code; '' = all clients
    day: Mapped[date] = mapped_column(Date, nullable=False)
    metrics_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    ingest_source_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    received_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow(), onupdate=lambda: datetime.utcnow())
