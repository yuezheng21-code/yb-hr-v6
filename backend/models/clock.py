from __future__ import annotations
from datetime import date, datetime
from typing import Optional
from sqlalchemy import Boolean, String, Integer, Float, Date, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column
from backend.database import Base


class ClockEvent(Base):
    __tablename__ = "clock_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    employee_id: Mapped[int] = mapped_column(Integer, ForeignKey("employees.id"), nullable=False, index=True)
    emp_name: Mapped[str] = mapped_column(String(100), nullable=False)
    work_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    clock_type: Mapped[str] = mapped_column(String(10), nullable=False)   # in/out
    clock_time: Mapped[str] = mapped_column(String(8), nullable=False)    # HH:MM:SS
    warehouse_code: Mapped[Optional[str]] = mapped_column(String(10))
    work_package_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("work_packages.id"), nullable=True, index=True
    )
    work_assignment_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("work_assignments.id"), nullable=True, index=True
    )
    latitude: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    longitude: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    accuracy_m: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    distance_m: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # gps = geofence; qr = fixed site QR (qr_gps with a position inside the fence); leader = recorded by the team leader
    clock_method: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    recorded_by: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)  # set when someone else recorded it
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())


class ClockQrCode(Base):
    """Fixed QR code posted at a site; scanning it with the logged-in phone clocks in or out there."""
    __tablename__ = "clock_qr_codes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    warehouse_code: Mapped[str] = mapped_column(String(10), ForeignKey("warehouses.code"), nullable=False, index=True)
    label: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    token: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
