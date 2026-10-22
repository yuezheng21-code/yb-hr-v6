"""Curated industry and labor-market briefings for executive decisions."""
from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base


class ExecutiveBriefing(Base):
    __tablename__ = "executive_briefings"
    __table_args__ = (Index("ix_executive_briefings_active_date", "is_active", "published_on"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(180), nullable=False)
    category: Mapped[str] = mapped_column(String(24), nullable=False, default="trend")
    source_url: Mapped[str] = mapped_column(String(500), nullable=False)
    published_on: Mapped[Optional[date]] = mapped_column(Date)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    business_impact: Mapped[Optional[str]] = mapped_column(Text)
    created_by_user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True)
    created_by: Mapped[str] = mapped_column(String(100), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=lambda: datetime.utcnow())
    archived_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    archived_by: Mapped[Optional[str]] = mapped_column(String(100))
