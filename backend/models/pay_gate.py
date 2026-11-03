"""Pay side of the time / quantity records (docs/实施总计划_打卡人员与WMS.md 0.1).

Wages = worker + employer confirmation, never the client's. Two records live here:

· PayQuantityConfirmation — our own confirmation of the quantity on a piece / container / KPI timesheet row:
  ``site`` = the Vorarbeiter or site manager confirmed it; ``cutoff`` = at the payroll cutoff finance confirmed a row
  whose source is complete (services/pay_gate.source_gaps), paid as recorded and flagged for a later review
  (needs_review until someone reviews it). The confirmation holds the quantity and amount it confirmed: when the row
  changes it no longer counts.
· PayrollBacklogRelease — the one-time back pay (Nachzahlung) of the rows that waited for the client before 0.1: the
  rows released (a snapshot), the payroll month that pays them regardless of payroll_carryover_months (a row that month
  did not pay carries forward to every later open month until it is paid), the quantity rows still waiting for our
  quantity confirmation (paid once confirmed), who did it and how many workers were told.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from sqlalchemy import Boolean, Date, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base


class PayQuantityConfirmation(Base):
    __tablename__ = "pay_quantity_confirmations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    timesheet_id: Mapped[int] = mapped_column(Integer, ForeignKey("timesheets.id"), nullable=False, index=True)
    method: Mapped[str] = mapped_column(String(10), nullable=False, default="site")   # site / cutoff
    qty: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)            # Timesheet.pieces confirmed
    amount: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)         # Timesheet.amount_total confirmed
    period: Mapped[Optional[str]] = mapped_column(String(7), index=True)              # payroll month of a cutoff confirmation
    needs_review: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    reviewed_by: Mapped[Optional[str]] = mapped_column(String(100))
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    review_note: Mapped[Optional[str]] = mapped_column(String(500))
    confirmed_by: Mapped[str] = mapped_column(String(100), nullable=False)
    confirmed_by_user_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("users.id"), nullable=True)
    confirmed_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=lambda: datetime.utcnow())
    note: Mapped[Optional[str]] = mapped_column(String(500))


class PayrollBacklogRelease(Base):
    __tablename__ = "payroll_backlog_releases"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    period: Mapped[str] = mapped_column(String(7), nullable=False, unique=True, index=True)  # the payroll month that pays it
    timesheet_ids: Mapped[str] = mapped_column(Text, nullable=False, default="[]")            # JSON list, the snapshot
    # JSON list: quantity rows of the backlog that at release time still waited for our quantity confirmation (source
    # incomplete). Not paid now; paid as part of this back pay once our side confirms them (pay_gate.released_ids).
    # Added after the table: backend/database._sync_columns adds it on SQLite and PostgreSQL (nullable, no default)
    waiting_ids: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    row_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    employee_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_amount: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    earliest_work_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    window_start: Mapped[Optional[date]] = mapped_column(Date, nullable=True)   # where payroll_carryover_months would start
    outside_window: Mapped[int] = mapped_column(Integer, nullable=False, default=0)  # rows only this release pays
    notified: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    not_notified: Mapped[Optional[str]] = mapped_column(Text)   # JSON list of emp_no without a login to send to
    created_by: Mapped[str] = mapped_column(String(100), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=lambda: datetime.utcnow())
