from __future__ import annotations
from datetime import date, datetime
from typing import Optional
from sqlalchemy import Boolean, String, Integer, Float, Date, DateTime, ForeignKey, CheckConstraint, Text, func
from sqlalchemy.ext.hybrid import hybrid_property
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

    # 1.2: retain the original punch; effective attendance readers exclude voids.
    # The correction service applies writes atomically. Logical back-reference avoids a
    # cyclic FK during create_all() followed by _sync_columns() on existing databases.
    voided_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    voided_by: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    # Backfills can occur between older bookings. Original ids/order are immutable.
    sequence_position: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    @hybrid_property
    def order_key(self):
        return self.sequence_position if self.sequence_position is not None else self.id

    @order_key.expression
    def order_key(cls):
        return func.coalesce(cls.sequence_position, cls.id)


class ClockCorrection(Base):
    """1.2 correction journal; application/approval lives in services/clock_corrections.py.

    requested_by / approved_by retain the account username, as other attendance
    audit fields do. Timestamps are naive UTC; work_date is the Berlin work day.
    New tables are created by create_all; nullable ClockEvent columns are added
    by the existing _sync_columns startup migration, without rewriting punches.
    """
    __tablename__ = "clock_corrections"
    __table_args__ = (
        CheckConstraint("kind IN ('add', 'void')", name="ck_clock_correction_kind"),
        CheckConstraint("clock_type IN ('in', 'out')", name="ck_clock_correction_type"),
        CheckConstraint("source IN ('leader', 'worker', 'paper')", name="ck_clock_correction_source"),
        CheckConstraint("status IN ('applied', 'pending_approval', 'rejected')", name="ck_clock_correction_status"),
        CheckConstraint("worker_status IN ('pending', 'confirmed', 'deemed', 'objected', 'n/a')",
                        name="ck_clock_correction_worker_status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    event_id: Mapped[Optional[int]] = mapped_column(ForeignKey("clock_events.id"), nullable=True, index=True)
    clock_type: Mapped[str] = mapped_column(String(10), nullable=False)
    work_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    clock_time: Mapped[str] = mapped_column(String(8), nullable=False)
    warehouse_code: Mapped[str] = mapped_column(String(10), nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    source: Mapped[str] = mapped_column(String(10), nullable=False)
    photo_file_id: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    requested_by: Mapped[str] = mapped_column(String(100), nullable=False)
    approved_by: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending_approval", index=True)
    worker_status: Mapped[str] = mapped_column(String(10), nullable=False, default="n/a")
    worker_objection: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=lambda: datetime.utcnow())
    applied_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    day_offset: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    time_fold: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    prior_findings: Mapped[Optional[str]] = mapped_column(Text, nullable=True)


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

