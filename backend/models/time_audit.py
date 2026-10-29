"""
Append-only, hash-chained journal of every change to working-time records
(timesheets and clock events). See services/time_audit.py.
"""
from __future__ import annotations
from datetime import date, datetime
from typing import Optional

from sqlalchemy import Boolean, Date, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base


class TimeRecordAudit(Base):
    __tablename__ = "time_record_audit"
    __table_args__ = (Index("ix_time_record_audit_record", "record_type", "record_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    record_type: Mapped[str] = mapped_column(String(20), nullable=False)    # timesheet / clock_event
    record_id: Mapped[int] = mapped_column(Integer, nullable=False)
    action: Mapped[str] = mapped_column(String(20), nullable=False)         # create / update / delete
    actor: Mapped[Optional[str]] = mapped_column(String(100))
    actor_role: Mapped[Optional[str]] = mapped_column(String(30))
    recorded_at: Mapped[datetime] = mapped_column(nullable=False)            # UTC, server clock
    changes: Mapped[Optional[str]] = mapped_column(Text)                     # {"field": [old, new]} for updates
    snapshot: Mapped[str] = mapped_column(Text, nullable=False)              # canonical JSON of the record after the change
    prev_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    entry_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)


class TimeAuditAnchor(Base):
    """Daily external anchor of the journal head (RFC 3161 timestamp and/or e-mail)."""
    __tablename__ = "time_audit_anchors"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    anchor_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    head_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    entries: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    chain_ok: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    issues: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tsa_url: Mapped[Optional[str]] = mapped_column(String(300))
    tsa_token: Mapped[Optional[str]] = mapped_column(Text)        # base64 DER TimeStampResp
    tsa_gen_time: Mapped[Optional[str]] = mapped_column(String(40))
    emailed_to: Mapped[Optional[str]] = mapped_column(String(300))
    error: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())


class WorkTimeStatement(Base):
    """Monthly Arbeitszeitnachweis per employee, confirmed or disputed by the employee."""
    __tablename__ = "work_time_statements"
    __table_args__ = (UniqueConstraint("employee_id", "period", "revision", name="uq_work_time_statement_rev"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    statement_no: Mapped[str] = mapped_column(String(30), nullable=False, unique=True)
    employee_id: Mapped[int] = mapped_column(Integer, ForeignKey("employees.id"), nullable=False, index=True)
    period: Mapped[str] = mapped_column(String(7), nullable=False, index=True)   # YYYY-MM
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    lines: Mapped[str] = mapped_column(Text, nullable=False)                    # JSON list of daily rows
    total_hours: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    work_days: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    journal_head: Mapped[Optional[str]] = mapped_column(String(64))
    file_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    pdf_sha256: Mapped[Optional[str]] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="issued", index=True)  # issued/confirmed/disputed/superseded
    generated_by: Mapped[Optional[str]] = mapped_column(String(100))
    generated_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
    worker_action_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    worker_note: Mapped[Optional[str]] = mapped_column(Text)
    worker_ip: Mapped[Optional[str]] = mapped_column(String(64))
    resolved_by: Mapped[Optional[str]] = mapped_column(String(100))
    resolution_note: Mapped[Optional[str]] = mapped_column(Text)
