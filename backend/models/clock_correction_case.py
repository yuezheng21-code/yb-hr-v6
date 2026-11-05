"""Operations cases preserve evidence without changing attendance or payroll."""
from datetime import date, datetime
from typing import Optional
from sqlalchemy import CheckConstraint, Date, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column
from backend.database import Base


class ClockCorrectionCase(Base):
    __tablename__ = 'clock_correction_cases'
    __table_args__ = (CheckConstraint("status IN ('open','waiting_policy','rejected','withdrawn')",
                                     name='ck_clock_case_status'),)
    id: Mapped[int] = mapped_column(primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey('employees.id'), index=True)
    work_date: Mapped[date] = mapped_column(Date, index=True)
    warehouse_code: Mapped[str] = mapped_column(String(10), index=True)
    # One active case per employee/day, including days spanning several sites.
    active_key: Mapped[Optional[str]] = mapped_column(String(80), unique=True, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default='open')
    reason: Mapped[str] = mapped_column(String(500))
    evidence: Mapped[str] = mapped_column(Text)
    proposal: Mapped[str] = mapped_column(Text)
    original_snapshot: Mapped[str] = mapped_column(Text)
    created_by: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=datetime.utcnow)
    version: Mapped[int] = mapped_column(Integer, default=1)


class ClockCorrectionCaseEvent(Base):
    __tablename__ = 'clock_correction_case_events'
    id: Mapped[int] = mapped_column(primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey('clock_correction_cases.id'), index=True)
    action: Mapped[str] = mapped_column(String(30))
    actor: Mapped[str] = mapped_column(String(100))
    note: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=datetime.utcnow)
