"""智能体模型（AI）密钥：one row per provider the admin configured in 系统设置 › 智能体模型. The key is Fernet-encrypted
(key derived from the server secret, seed 'ai:'), only the last 4 characters are kept readable as a hint, and the API
never returns the key. `active` marks the one provider in use (at most one row); `enabled` lets a row be parked
without deleting it. The last connection test is recorded so the admin sees at a glance whether a key works."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base


class AiProviderConfig(Base):
    __tablename__ = "ai_provider_configs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    provider: Mapped[str] = mapped_column(String(20), nullable=False, unique=True)   # key of ai_provider.PROVIDERS
    model: Mapped[Optional[str]] = mapped_column(String(80))                       # empty → provider default
    base_url: Mapped[Optional[str]] = mapped_column(String(300))                   # empty → provider default
    key_enc: Mapped[Optional[str]] = mapped_column(Text)                           # Fernet, never returned
    key_hint: Mapped[Optional[str]] = mapped_column(String(8))                     # last 4 characters
    active: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    updated_by: Mapped[Optional[str]] = mapped_column(String(100))
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.utcnow(), onupdate=lambda: datetime.utcnow())
    last_test_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    last_test_ok: Mapped[Optional[bool]] = mapped_column(Boolean)
    last_test_note: Mapped[Optional[str]] = mapped_column(String(300))
