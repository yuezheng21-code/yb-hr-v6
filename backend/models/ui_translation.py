"""界面翻译：the Chinese strings the interface shows (collected from the source and at run time) and their
translations per language — produced by the AI provider in batches, edited and approved by 行政 / 人事."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base


class UiSource(Base):
    __tablename__ = "ui_sources"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    text: Mapped[str] = mapped_column(String(500), unique=True, nullable=False)   # Chinese, numbers as {0} {1}
    origin: Mapped[str] = mapped_column(String(20), default="runtime")           # source / runtime / seed
    page: Mapped[Optional[str]] = mapped_column(String(120))                        # first page it was seen on
    hits: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.utcnow())


class UiTranslation(Base):
    __tablename__ = "ui_translations"
    __table_args__ = (UniqueConstraint("source_id", "lang", name="uq_ui_translation"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("ui_sources.id", ondelete="CASCADE"), nullable=False, index=True)
    lang: Mapped[str] = mapped_column(String(5), nullable=False, index=True)
    text: Mapped[str] = mapped_column(String(800), nullable=False)
    provider: Mapped[str] = mapped_column(String(40), default="ai")                # ai:<model> / human / seed
    approved: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_by: Mapped[Optional[str]] = mapped_column(String(50))
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.utcnow(), onupdate=lambda: datetime.utcnow())
