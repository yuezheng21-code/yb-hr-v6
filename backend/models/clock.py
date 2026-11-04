from __future__ import annotations
from datetime import date, datetime
from typing import Optional
from sqlalchemy import Boolean, String, Integer, Float, Date, DateTime, ForeignKey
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
    # 1.1: 'break' on a clock-out that starts a break — the shift and the work timing go on (services/shifts.py)
    reason: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    # 1.7 break declaration on the clock-out that ends a shift: the worker's own record (or the team leader's for the
    # group, which the worker may object to within 48 h). answer yes (the planned break) / no / other (minutes)
    break_declaration: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    declared_break_minutes: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    break_declared_by: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)   # self / group
    break_declared_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    break_objection: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    # 0.6 / K3 待归属: recorded at an enabled warehouse that is not on the person's sites that day (services/sites.sites_on).
    # Never refused; HR assigns the shift to a placement (site_resolution 'assigned') or rejects it with a reason
    # ('rejected'). NULL resolution on an unassigned row = still in the queue. A clock-out takes its clock-in's state.
    unassigned_site: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    # 组织层级: where an office / region tier punch was made — office (办公室打卡点), field (片区仓库外勤), home (居家办公,
    # no position stored), trip (出差, no position stored); NULL = a site punch as before
    place: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    site_resolution: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    site_resolution_note: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    site_resolved_by: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    site_resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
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
