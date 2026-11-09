"""Personal workflow subscriptions and deduplicated follow-ups; no business data copies."""
from datetime import datetime
from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from backend.database import Base


class AutomationSubscription(Base):
    __tablename__ = 'automation_subscriptions'
    __table_args__ = (UniqueConstraint('user_id', 'template', name='uq_automation_user_template'),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'), index=True)
    template: Mapped[str] = mapped_column(String(40))
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    version: Mapped[int] = mapped_column(Integer, default=1)
    cursor: Mapped[int] = mapped_column(Integer, default=0)
    next_run_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_result: Mapped[str] = mapped_column(String(30), default='never')
    last_scanned: Mapped[int] = mapped_column(Integer, default=0)
    last_changed: Mapped[int] = mapped_column(Integer, default=0)


class AutomationFollowup(Base):
    __tablename__ = 'automation_followups'
    __table_args__ = (UniqueConstraint('subscription_id', 'source_id', name='uq_automation_followup_source'),)
    id: Mapped[int] = mapped_column(primary_key=True)
    subscription_id: Mapped[int] = mapped_column(ForeignKey('automation_subscriptions.id', ondelete='CASCADE'), index=True)
    source_id: Mapped[int] = mapped_column(Integer)
    fingerprint: Mapped[str] = mapped_column(String(64))
    first_seen_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    checked_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class AutomationRun(Base):
    """One check of one subscription (T-20 workflow canvas): counts only — no source ids, names or text. Rows older
    than RUN_RETENTION (services/automation) are removed when a new run is written."""
    __tablename__ = 'automation_runs'
    id: Mapped[int] = mapped_column(primary_key=True)
    subscription_id: Mapped[int] = mapped_column(ForeignKey('automation_subscriptions.id', ondelete='CASCADE'), index=True)
    trigger: Mapped[str] = mapped_column(String(12))            # manual / scheduled
    started_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    result: Mapped[str] = mapped_column(String(30))             # ok / failed / access_revoked
    visible_count: Mapped[int] = mapped_column(Integer, default=0)   # sources this account may see in the batch
    new_count: Mapped[int] = mapped_column(Integer, default=0)       # new follow-ups
    updated_count: Mapped[int] = mapped_column(Integer, default=0)   # tracked follow-ups whose state changed
    unchanged_count: Mapped[int] = mapped_column(Integer, default=0)
    closed_skipped: Mapped[int] = mapped_column(Integer, default=0)  # already-closed sources never tracked
    notified: Mapped[bool] = mapped_column(Boolean, default=False)
