"""替岗 (owner, 2026-11-18): a request for people at a site for some hours, and the offers it makes to our own staff who
said they take such shifts. Voluntary on the worker's side (§ 12 TzBfG): an offer is accepted or declined, never
ordered."""
from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from sqlalchemy import Date, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base


class ReliefRequest(Base):
    __tablename__ = "relief_requests"
    __table_args__ = (Index("ix_relief_request_site_day", "warehouse_code", "work_date"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    request_no: Mapped[str] = mapped_column(String(30), unique=True, nullable=False)
    warehouse_code: Mapped[str] = mapped_column(String(10), ForeignKey("warehouses.code"), nullable=False, index=True)
    work_date: Mapped[date] = mapped_column(Date, nullable=False)          # the local day the shift starts on
    start_at: Mapped[datetime] = mapped_column(nullable=False)             # UTC
    end_at: Mapped[datetime] = mapped_column(nullable=False)               # UTC
    headcount: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # optional: the work package (only people placed on it are asked) and the operation type (skills are checked)
    work_package_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("work_packages.id"), nullable=True)
    operation_type_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("operation_types.id"), nullable=True)
    note: Mapped[Optional[str]] = mapped_column(String(300))
    # manual = asked by the site lead; forecast = from the staffing gap card
    source: Mapped[str] = mapped_column(String(20), nullable=False, default="manual")
    # open → filled | cancelled | expired (the shift is over)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="open", index=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(100))
    created_by_username: Mapped[Optional[str]] = mapped_column(String(50))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
    closed_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    closed_by: Mapped[Optional[str]] = mapped_column(String(100))


class ReliefOffer(Base):
    __tablename__ = "relief_offers"
    __table_args__ = (UniqueConstraint("request_id", "employee_id", name="uq_relief_offer"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    request_id: Mapped[int] = mapped_column(Integer, ForeignKey("relief_requests.id"), nullable=False, index=True)
    employee_id: Mapped[int] = mapped_column(Integer, ForeignKey("employees.id"), nullable=False, index=True)
    # offered → accepted | declined | withdrawn (the worker took the acceptance back) | closed (filled by others, the
    # request cancelled or over)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="offered", index=True)
    offered_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
    answered_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
