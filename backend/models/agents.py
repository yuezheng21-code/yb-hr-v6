"""F-48 系统内智能体 (owner, 2026-11-20/21: 「整几个智能体，自己去沟通安排有些事他们内部解决一下，不要等我们一个个去发现」,
「在这个系统内部整」).

An AgentItem is one thing an agent found that somebody has to do or decide: who found it, which agent looks after it
now (an agent hands a thing to another when it belongs there), whom it waits for, until when, how far up it went, and
how it ended. The agents close an item themselves once the situation is gone. AgentEvent is the item's timeline;
AgentRun one round of one check (services/agents.py). Items carry names and what is missing, never pay data, tax or
bank numbers."""
from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base


class AgentItem(Base):
    __tablename__ = "agent_items"
    __table_args__ = (Index("ix_agent_items_key_status", "key", "status"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(160), nullable=False, index=True)       # what it is about, stable across rounds
    check: Mapped[str] = mapped_column(String(40), nullable=False, index=True)      # the check that finds it
    agent: Mapped[str] = mapped_column(String(10), nullable=False, index=True)      # looks after it now
    found_by: Mapped[str] = mapped_column(String(10), nullable=False)               # found it (another one when handed over)
    kind: Mapped[str] = mapped_column(String(10), nullable=False, default="task")   # task: to do · decision: to decide
    severity: Mapped[str] = mapped_column(String(10), nullable=False, default="medium")   # low / medium / high
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    detail: Mapped[Optional[str]] = mapped_column(Text)
    href: Mapped[Optional[str]] = mapped_column(String(300))                        # where it is done
    status: Mapped[str] = mapped_column(String(12), nullable=False, default="open", index=True)  # open / resolved / dismissed
    # whom it waits for: the route (site:<code> / role:<role>) and the step on it (0 first, then up)
    route: Mapped[str] = mapped_column(String(60), nullable=False)
    level: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    assigned_role: Mapped[Optional[str]] = mapped_column(String(30))                 # role-wide (人事, 财务 ...)
    assigned_ids: Mapped[Optional[str]] = mapped_column(String(500))                 # JSON user ids, when people by name
    assigned_label: Mapped[Optional[str]] = mapped_column(String(200))
    viewer_roles: Mapped[Optional[str]] = mapped_column(String(300))                 # JSON roles that may see it
    warehouse_code: Mapped[Optional[str]] = mapped_column(String(10), index=True)
    employee_id: Mapped[Optional[int]] = mapped_column(Integer, index=True)
    due_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    claimed_by: Mapped[Optional[str]] = mapped_column(String(100))
    claimed_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    first_seen: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.utcnow())
    last_seen: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.utcnow())
    told_on: Mapped[Optional[date]] = mapped_column(Date)                            # last day the assignees were written to
    snooze_until: Mapped[Optional[date]] = mapped_column(Date)                       # dismissed until (not found again before)
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    resolution: Mapped[Optional[str]] = mapped_column(String(500))


class AgentEvent(Base):
    __tablename__ = "agent_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    item_id: Mapped[int] = mapped_column(Integer, ForeignKey("agent_items.id", ondelete="CASCADE"), nullable=False, index=True)
    at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.utcnow())
    actor: Mapped[str] = mapped_column(String(100), nullable=False)    # an agent's name or a person's
    kind: Mapped[str] = mapped_column(String(20), nullable=False)      # found / handed / asked / reminded / escalated / claimed /
    text: Mapped[str] = mapped_column(Text, nullable=False)            # done / still_there / dismissed / reopened / resolved


class AgentRun(Base):
    __tablename__ = "agent_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.utcnow(), index=True)
    agent: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    check: Mapped[str] = mapped_column(String(40), nullable=False)
    ok: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    found: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    new: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    resolved: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error: Mapped[Optional[str]] = mapped_column(String(300))
