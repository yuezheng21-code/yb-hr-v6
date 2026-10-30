"""Live work: jobs (from a manager, our WMS or a client system), the workers on them and the
time each worker spends on a job. Sessions are only appended and closed, never edited."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import Boolean, ForeignKey, Index, Integer, Numeric, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base


class WorkJob(Base):
    __tablename__ = "work_jobs"
    __table_args__ = (
        UniqueConstraint("source", "external_ref", name="uq_work_job_source_ref"),
        Index("ix_work_job_wh_status", "warehouse_code", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_no: Mapped[str] = mapped_column(String(30), unique=True, nullable=False)
    warehouse_code: Mapped[str] = mapped_column(String(10), ForeignKey("warehouses.code"), nullable=False, index=True)
    client: Mapped[Optional[str]] = mapped_column(String(100))
    operation_type_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("operation_types.id"), nullable=True)
    op_label: Mapped[str] = mapped_column(String(100), nullable=False, default="")
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    reference_no: Mapped[Optional[str]] = mapped_column(String(120))
    # manual = created by the site manager; wms = our WMS; client = a client's system
    source: Mapped[str] = mapped_column(String(20), nullable=False, default="manual")
    external_ref: Mapped[Optional[str]] = mapped_column(String(120))
    planned_qty: Mapped[Optional[Decimal]] = mapped_column(Numeric(12, 2))
    done_qty: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=0)
    unit: Mapped[str] = mapped_column(String(20), nullable=False, default="")
    sla_minutes: Mapped[Optional[int]] = mapped_column(Integer)
    due_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)  # UTC
    self_pick: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # open → in_progress ⇄ paused → done | cancelled
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="open", index=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
    started_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    finished_by: Mapped[Optional[str]] = mapped_column(String(100))


class WorkJobMember(Base):
    __tablename__ = "work_job_members"
    __table_args__ = (UniqueConstraint("job_id", "employee_id", name="uq_work_job_member"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[int] = mapped_column(Integer, ForeignKey("work_jobs.id"), nullable=False, index=True)
    employee_id: Mapped[int] = mapped_column(Integer, ForeignKey("employees.id"), nullable=False, index=True)
    assigned_by: Mapped[Optional[str]] = mapped_column(String(100))  # empty = picked by the worker
    assigned_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())


class WorkSession(Base):
    __tablename__ = "work_sessions"
    __table_args__ = (Index("ix_work_session_open", "employee_id", "ended_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[int] = mapped_column(Integer, ForeignKey("work_jobs.id"), nullable=False, index=True)
    employee_id: Mapped[int] = mapped_column(Integer, ForeignKey("employees.id"), nullable=False, index=True)
    started_at: Mapped[datetime] = mapped_column(nullable=False)
    ended_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    # pause / finish / switch / clock_out / closed (job finished by someone else or cancelled)
    end_kind: Mapped[Optional[str]] = mapped_column(String(20))
    pause_reason: Mapped[Optional[str]] = mapped_column(String(40))
    qty: Mapped[Optional[Decimal]] = mapped_column(Numeric(12, 2))
