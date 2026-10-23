"""Customer opportunity-to-delivery lifecycle orchestration."""
from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from sqlalchemy import Date, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base


class CustomerProject(Base):
    __tablename__ = "customer_projects"
    __table_args__ = (
        Index("ix_customer_project_stage_updated", "stage", "updated_at"),
        Index("ix_customer_project_warehouse_stage", "warehouse_code", "stage"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_no: Mapped[str] = mapped_column(String(30), unique=True, nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(180), nullable=False)
    lead_id: Mapped[Optional[int]] = mapped_column(ForeignKey("leads.id", ondelete="SET NULL"), nullable=True, index=True)
    customer_id: Mapped[Optional[int]] = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, index=True)
    quotation_id: Mapped[Optional[int]] = mapped_column(ForeignKey("quotations.id", ondelete="SET NULL"), nullable=True, index=True)
    customer_contract_id: Mapped[Optional[int]] = mapped_column(ForeignKey("customer_contracts.id", ondelete="SET NULL"), nullable=True, index=True)
    work_package_id: Mapped[Optional[int]] = mapped_column(ForeignKey("work_packages.id", ondelete="SET NULL"), nullable=True, index=True)
    client_name: Mapped[str] = mapped_column(String(150), nullable=False)
    site_name: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)
    warehouse_code: Mapped[Optional[str]] = mapped_column(String(10), nullable=True, index=True)
    service_line: Mapped[Optional[str]] = mapped_column(String(60), nullable=True)
    stage: Mapped[str] = mapped_column(String(24), nullable=False, default="qualifying", index=True)
    owner_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    delivery_model: Mapped[str] = mapped_column(String(24), nullable=False, default="unassessed")
    target_start_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    qualification_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    survey_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    pilot_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    commercial_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    legal_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    staffing_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    launch_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    review_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


class CustomerProjectEvent(Base):
    __tablename__ = "customer_project_events"
    __table_args__ = (Index("ix_customer_project_event_project_time", "project_id", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("customer_projects.id", ondelete="CASCADE"), nullable=False, index=True)
    actor_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    actor_name: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    from_stage: Mapped[Optional[str]] = mapped_column(String(24), nullable=True)
    to_stage: Mapped[Optional[str]] = mapped_column(String(24), nullable=True)
    detail_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
