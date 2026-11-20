"""入职材料收集 (F-47, services/onboarding_docs): one case per new hire, one row per thing to hand in, and what happened
when. The data itself lives in the roster and the personnel file: an item keeps what the person typed or photographed
only until HR has checked it."""
from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from sqlalchemy import Boolean, Date, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base


class OnboardingCase(Base):
    __tablename__ = "onboarding_cases"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    employee_id: Mapped[int] = mapped_column(Integer, ForeignKey("employees.id"), nullable=False, unique=True, index=True)
    # collecting (the person still owes something) / checking (HR has something to check) / complete / cancelled
    status: Mapped[str] = mapped_column(String(20), default="collecting", index=True)
    due_date: Mapped[date] = mapped_column(Date, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1)            # +1 with every change (自动化中心 reads it)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
    created_by: Mapped[Optional[str]] = mapped_column(String(100))
    updated_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
    completed_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    closed_reason: Mapped[Optional[str]] = mapped_column(String(300))
    # what the follow-up has done so far (services/onboarding_docs.follow_up): one step a day at most
    reminders_sent: Mapped[int] = mapped_column(Integer, default=0)
    last_reminder_on: Mapped[Optional[date]] = mapped_column(Date)      # last day the person was written to
    hr_told_on: Mapped[Optional[date]] = mapped_column(Date)            # last day HR was told that items wait
    overdue_told_on: Mapped[Optional[date]] = mapped_column(Date)       # last day HR / the site were told it is late


class OnboardingItem(Base):
    __tablename__ = "onboarding_items"
    __table_args__ = (UniqueConstraint("case_id", "code", name="uq_onboarding_item"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    case_id: Mapped[int] = mapped_column(Integer, ForeignKey("onboarding_cases.id"), nullable=False, index=True)
    code: Mapped[str] = mapped_column(String(30), nullable=False)
    required: Mapped[bool] = mapped_column(Boolean, default=True)
    # pending / submitted / accepted / returned / not_applicable
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    data: Mapped[Optional[str]] = mapped_column(Text)                   # JSON of the typed values; emptied once accepted
    file_ids: Mapped[Optional[str]] = mapped_column(Text)               # JSON list of file_blobs ids not yet filed
    remark: Mapped[Optional[str]] = mapped_column(String(500))          # the person's note to HR
    return_reason: Mapped[Optional[str]] = mapped_column(String(500))   # HR's note when it goes back, or why it does not apply
    submitted_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    submitted_by: Mapped[Optional[str]] = mapped_column(String(100))
    checked_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    checked_by: Mapped[Optional[str]] = mapped_column(String(100))


class OnboardingEvent(Base):
    """The trail of a case: who did what and what the system did by itself (never a value of the data)."""
    __tablename__ = "onboarding_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    case_id: Mapped[int] = mapped_column(Integer, ForeignKey("onboarding_cases.id"), nullable=False, index=True)
    at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
    actor: Mapped[str] = mapped_column(String(100), nullable=False)     # a display name, or 系统
    kind: Mapped[str] = mapped_column(String(30), nullable=False)
    detail: Mapped[Optional[str]] = mapped_column(String(500))
