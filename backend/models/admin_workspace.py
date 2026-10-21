"""Administrative work register for tax, legal, government and company support."""
from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from sqlalchemy import Boolean, Date, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base


class AdminWorkspaceItem(Base):
    __tablename__ = "admin_workspace_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    category: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    organization: Mapped[Optional[str]] = mapped_column(String(200))
    reference_no: Mapped[Optional[str]] = mapped_column(String(120), index=True)
    owner: Mapped[Optional[str]] = mapped_column(String(100), index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="open", index=True)
    priority: Mapped[str] = mapped_column(String(16), nullable=False, default="normal")
    due_date: Mapped[Optional[date]] = mapped_column(Date, index=True)
    related_employee_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("employees.id", ondelete="SET NULL"), nullable=True, index=True
    )
    related_lead_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("leads.id", ondelete="SET NULL"), nullable=True, index=True
    )
    summary: Mapped[Optional[str]] = mapped_column(Text)
    details_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_by: Mapped[str] = mapped_column(String(100), nullable=False)
    completed_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow(), index=True)
    updated_at: Mapped[datetime] = mapped_column(
        default=lambda: datetime.utcnow(), onupdate=lambda: datetime.utcnow(), index=True
    )


class AdminWorkspaceAttachment(Base):
    __tablename__ = "admin_workspace_attachments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    item_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("admin_workspace_items.id", ondelete="CASCADE"), nullable=False, index=True
    )
    file_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("file_blobs.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    label: Mapped[Optional[str]] = mapped_column(String(200))
    uploaded_by: Mapped[str] = mapped_column(String(100), nullable=False)
    is_deleted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow(), index=True)


class AdminWorkspaceCommunication(Base):
    __tablename__ = "admin_workspace_communications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    item_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("admin_workspace_items.id", ondelete="CASCADE"), nullable=False, index=True
    )
    direction: Mapped[str] = mapped_column(String(16), nullable=False, default="outbound")
    channel: Mapped[str] = mapped_column(String(16), nullable=False, default="email")
    occurred_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow(), index=True)
    subject: Mapped[Optional[str]] = mapped_column(String(200))
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    next_action: Mapped[Optional[str]] = mapped_column(Text)
    created_by: Mapped[str] = mapped_column(String(100), nullable=False)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow(), index=True)
