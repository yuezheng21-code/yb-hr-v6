"""Live work: jobs (from a manager, our WMS or a client system), the workers on them and the
time each worker spends on a job. Sessions are only appended and closed, never edited."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import Boolean, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint, false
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
    # which client contract's work package this belongs to: ties the job to the customer and limits a
    # team leader to their own package's jobs (None = site work not tied to one package)
    work_package_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("work_packages.id"), nullable=True, index=True)
    # True = the package was picked by the system at WMS ingest (at a site with several customers, the client names one
    # package valid on the push day), not by a person: finishing re-resolves it for the finish day, and on a day the
    # package does not count the SLA month attributes the work by that package's customer. A link made by hand (create /
    # 更正) never moves. Nullable with a default: a database whose column came from create_all of b2b9083 (NOT NULL, no
    # default) and one where the migration added it (DEFAULT 0 / FALSE) both take inserts; None reads as False.
    package_auto: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True, default=False, server_default=false())
    # P0-3 the SOP revision frozen on the job (immutable sop_revisions row): set once — from the source's work order
    # (WMS payload sop_revision, checked against HR's revision) or, without one, the current revision of the SOP bound to
    # the job's package / operation type when the job is created. sop_ref keeps the reference as JSON text
    # {id, code, no, sha256, source: 'wms' | 'hr', matched}; a reference HR cannot match keeps sop_revision_id NULL.
    sop_revision_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("sop_revisions.id"), nullable=True)
    sop_ref: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # what ingest could not take over (unknown work package / operation code, SOP mismatch …): shown in 现场派工
    ingest_note: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    # manual = created by the site manager; wms = our WMS; client = a client's system
    source: Mapped[str] = mapped_column(String(20), nullable=False, default="manual")
    external_ref: Mapped[Optional[str]] = mapped_column(String(120))
    planned_qty: Mapped[Optional[Decimal]] = mapped_column(Numeric(12, 2))
    done_qty: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=0)
    unit: Mapped[str] = mapped_column(String(20), nullable=False, default="")
    sla_minutes: Mapped[Optional[int]] = mapped_column(Integer)
    due_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)  # UTC
    self_pick: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # set only while HR holds a pushed job back as dispatcher-only (self_pick false) because the package work it was sent
    # as could not be linked (AÜG separation, routers.work_jobs.ingest_jobs): the self_pick the source itself sent, given
    # back when 更正 links the package. NULL = not held back.
    held_self_pick: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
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


class LiveIssue(Base):
    """A problem found on the live data (overdue job, idle worker, long shift, silent data feed…).
    Recomputed continuously: it closes itself when the cause is gone; people acknowledge, assign, resolve."""
    __tablename__ = "live_issues"
    __table_args__ = (Index("ix_live_issue_status", "status", "warehouse_code"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    category: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    severity: Mapped[str] = mapped_column(String(10), nullable=False, default="warn")  # warn / bad
    warehouse_code: Mapped[Optional[str]] = mapped_column(String(10), index=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    detail: Mapped[Optional[str]] = mapped_column(String(500))
    person: Mapped[Optional[str]] = mapped_column(String(100))  # hidden in screen mode
    job_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    employee_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)  # problems about one person (no screen display)
    # open → acked → resolved; auto_closed when the cause disappears
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="open")
    owner: Mapped[Optional[str]] = mapped_column(String(100))
    note: Mapped[Optional[str]] = mapped_column(String(500))
    escalation: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    first_seen: Mapped[datetime] = mapped_column(nullable=False)
    last_seen: Mapped[datetime] = mapped_column(nullable=False)
    acked_by: Mapped[Optional[str]] = mapped_column(String(100))
    acked_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    closed_by: Mapped[Optional[str]] = mapped_column(String(100))
    closed_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
