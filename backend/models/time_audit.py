"""
Append-only, hash-chained journal of every change to working-time records
(timesheets and clock events). See services/time_audit.py.
"""
from __future__ import annotations
from datetime import datetime
from typing import Optional

from sqlalchemy import Integer, String, Text, Index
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
