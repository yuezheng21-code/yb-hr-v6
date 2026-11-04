"""Pay side of the time / quantity records (docs/实施总计划_打卡人员与WMS.md 0.1).

Wages = worker + employer confirmation, never the client's. Two records live here:

· PayQuantityConfirmation — our own confirmation of the quantity on a piece / container / KPI timesheet row:
  ``site`` = the Vorarbeiter or site manager confirmed it; ``cutoff`` = at the payroll cutoff finance confirmed a row
  whose source is complete (services/pay_gate.source_gaps), paid as recorded and flagged for a later review
  (needs_review until someone reviews it). The confirmation holds the quantity and amount it confirmed: when the row
  changes it no longer counts.
· PayItem — 0.1b floor pay first: which part (floor / excess) of a quantity row was paid in which payroll month; one
  per (timesheet, part), so neither part is paid twice.
· PayrollBacklogRelease — the one-time back pay (Nachzahlung) of the rows that waited for the client before 0.1: the
  rows released (a snapshot), the payroll month that pays them regardless of payroll_carryover_months (a row that month
  did not pay carries forward to every later open month until it is paid), the quantity rows still waiting for our
  quantity confirmation (paid once confirmed), who did it and how many workers were told.
· PayrollPnrConfirmation — the PNR interim rule (master plan 0.16, B:0.10 / H11): one PNR per person is on file today
  (Employee.datev_pnr), but each company is its own DATEV Mandant. Re-exporting LODAS / the payroll CSV of a closed
  month for a person whose employer that month is not the current file employer, or who had two employers that month,
  could write today's PNR into the old Mandant's file. Finance confirms the PNR to use for (month, person, company)
  first; the export of that closed month then uses it. A new table (create_all on SQLite and PostgreSQL), replaced by
  payroll_numbers in 6.5.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from sqlalchemy import Boolean, Date, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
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


class PayItem(Base):
    """0.1b floor pay first: the record that one part of a quantity row (piece / container) was paid. A quantity row that
    is not payable through the pay gate yet still pays its FLOOR at the payroll cutoff (clocked hours × max(the package's
    guaranteed hourly rate, the row's own hourly base rate, the day's minimum: MiLoG or the AÜG floor)); the EXCESS
    (max(0, the row's full amount − the floor paid)) follows once our side confirms the quantity, as its own pay item in
    that or a later payroll. The Timesheet stays one row; this table proves which part of it was paid where.
    One row per (timesheet, part): the unique key is the idempotency key, so neither part is ever paid twice — a second
    close that tries to pay a part again fails on it (routers/finance.close_payroll refuses before that with a 409).
    Written when the payroll month is closed (with Timesheet.paid_period, the same moment the full rows are marked paid);
    until then the part lives on the payslip's earnings line (part / items). A reopened month (admin, nothing issued)
    deletes its rows again. A new table: create_all on SQLite and PostgreSQL (backend/database.init_db)."""
    __tablename__ = "pay_items"
    __table_args__ = (UniqueConstraint("timesheet_id", "part", name="uq_pay_item_timesheet_part"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    timesheet_id: Mapped[int] = mapped_column(Integer, ForeignKey("timesheets.id"), nullable=False, index=True)
    part: Mapped[str] = mapped_column(String(10), nullable=False)                  # floor / excess
    period: Mapped[str] = mapped_column(String(7), nullable=False, index=True)     # the payroll month that paid it
    payslip_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("payslips.id"), nullable=True, index=True)
    employee_id: Mapped[int] = mapped_column(Integer, ForeignKey("employees.id"), nullable=False, index=True)
    entity_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("legal_entities.id"), nullable=True)
    hours: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)       # floor: the clocked hours paid
    rate: Mapped[Optional[float]] = mapped_column(Float)                           # floor: € per hour
    amount: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)      # € paid for this part
    full_amount: Mapped[Optional[float]] = mapped_column(Float)                    # the row's amount_total at the time
    floor_paid: Mapped[Optional[float]] = mapped_column(Float)                     # excess: the floor it came on top of
    created_by: Mapped[str] = mapped_column(String(100), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=lambda: datetime.utcnow())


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


class PayrollPnrConfirmation(Base):
    __tablename__ = "payroll_pnr_confirmations"
    __table_args__ = (UniqueConstraint("period", "employee_id", "entity_id", name="uq_payroll_pnr_confirmation"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    period: Mapped[str] = mapped_column(String(7), nullable=False, index=True)            # the closed payroll month
    employee_id: Mapped[int] = mapped_column(Integer, ForeignKey("employees.id"), nullable=False, index=True)
    entity_id: Mapped[int] = mapped_column(Integer, ForeignKey("legal_entities.id"), nullable=False)   # the Mandant
    pnr: Mapped[str] = mapped_column(String(10), nullable=False)          # the PNR this company's file uses for the month
    file_pnr: Mapped[Optional[str]] = mapped_column(String(10))           # Employee.datev_pnr when it was confirmed
    reason: Mapped[Optional[str]] = mapped_column(String(300))            # why it had to be confirmed
    note: Mapped[Optional[str]] = mapped_column(String(500))
    confirmed_by: Mapped[str] = mapped_column(String(100), nullable=False)
    confirmed_by_user_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("users.id"), nullable=True)
    confirmed_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=lambda: datetime.utcnow())
