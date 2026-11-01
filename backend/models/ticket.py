"""工单：anyone who uses the system reports a fault, an improvement, a feature request or a data problem from the
page where it happened; IT (admin) takes it, works it, hands it back for verification. Votes show what matters."""
from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from sqlalchemy import Date, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base

KINDS = {"bug": "系统故障", "optimization": "优化建议", "feature": "新功能需求", "data": "数据问题", "question": "使用问题"}
STATUSES = {"new": "新提交", "accepted": "IT 已接单", "in_progress": "处理中", "waiting": "等提出人补充", "testing": "待提出人验证",
            "done": "已完成", "rejected": "不做（已说明）", "duplicate": "重复"}
OPEN_STATUSES = ("new", "accepted", "in_progress", "waiting", "testing")
PRIORITIES = {"low": "低", "normal": "普通", "high": "高", "urgent": "紧急（影响工作）"}


class Ticket(Base):
    __tablename__ = "tickets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ticket_no: Mapped[str] = mapped_column(String(30), unique=True, nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    page_path: Mapped[Optional[str]] = mapped_column(String(200))          # where it was reported from
    page_label: Mapped[Optional[str]] = mapped_column(String(120))
    context_json: Mapped[Optional[str]] = mapped_column(Text)              # browser, role, last API error … (auto-captured)
    attachments_json: Mapped[Optional[str]] = mapped_column(Text)          # [{file_id, filename}]
    priority: Mapped[str] = mapped_column(String(10), default="normal", index=True)
    status: Mapped[str] = mapped_column(String(20), default="new", index=True)
    requester: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    requester_display: Mapped[Optional[str]] = mapped_column(String(100))
    requester_role: Mapped[Optional[str]] = mapped_column(String(30))
    assignee: Mapped[Optional[str]] = mapped_column(String(300), index=True)   # usernames joined by ','
    resolution: Mapped[Optional[str]] = mapped_column(Text)                # what was done / why not
    planned_for: Mapped[Optional[str]] = mapped_column(String(40))         # version or month, e.g. 2026-11
    due_date: Mapped[Optional[date]] = mapped_column(Date)
    votes: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.utcnow(), index=True)
    accepted_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.utcnow(), onupdate=lambda: datetime.utcnow())


class TicketComment(Base):
    __tablename__ = "ticket_comments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("tickets.id", ondelete="CASCADE"), nullable=False, index=True)
    author: Mapped[str] = mapped_column(String(50), nullable=False)
    author_display: Mapped[Optional[str]] = mapped_column(String(100))
    body: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(String(20), default="comment")        # comment / status
    created_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.utcnow())


class TicketVote(Base):
    __tablename__ = "ticket_votes"
    __table_args__ = (UniqueConstraint("ticket_id", "username", name="uq_ticket_vote"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("tickets.id", ondelete="CASCADE"), nullable=False, index=True)
    username: Mapped[str] = mapped_column(String(50), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.utcnow())
