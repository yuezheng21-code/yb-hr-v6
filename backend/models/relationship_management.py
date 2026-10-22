"""Scoped relationship reviews, restrictions and partner document records."""
from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from sqlalchemy import (
    Boolean, Date, DateTime, Float, ForeignKey, Index, Integer, LargeBinary,
    String, Text, UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base


class EntityEvaluation(Base):
    __tablename__ = "entity_evaluations"
    __table_args__ = (
        Index("ix_entity_evaluation_subject_period", "entity_type", "entity_id", "period", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    entity_type: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    entity_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    period: Mapped[str] = mapped_column(String(7), nullable=False, index=True)
    criteria_json: Mapped[str] = mapped_column(Text, nullable=False)
    total_score: Mapped[float] = mapped_column(Float, nullable=False)
    recommendation: Mapped[str] = mapped_column(String(24), nullable=False)
    comments: Mapped[str] = mapped_column(Text, nullable=False)
    evidence_reference: Mapped[Optional[str]] = mapped_column(String(500))
    reviewer_user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    reviewer_name: Mapped[str] = mapped_column(String(100), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=lambda: datetime.utcnow())


class EntityRestriction(Base):
    __tablename__ = "entity_restrictions"
    __table_args__ = (
        Index("ix_entity_restriction_subject_status", "entity_type", "entity_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    entity_type: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    entity_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    reason_code: Mapped[str] = mapped_column(String(32), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    evidence_reference: Mapped[str] = mapped_column(String(500), nullable=False)
    effective_from: Mapped[date] = mapped_column(Date, nullable=False)
    expires_on: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending", index=True)
    requested_by_user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    requested_by: Mapped[str] = mapped_column(String(100), nullable=False)
    reviewed_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    reviewed_by: Mapped[Optional[str]] = mapped_column(String(100))
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    review_note: Mapped[Optional[str]] = mapped_column(Text)
    cleared_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    cleared_by: Mapped[Optional[str]] = mapped_column(String(100))
    cleared_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    clear_reason: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=lambda: datetime.utcnow())


class CustomerContractTerms(Base):
    __tablename__ = "customer_contract_terms"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    customer_contract_id: Mapped[int] = mapped_column(
        ForeignKey("customer_contracts.id", ondelete="CASCADE"), nullable=False, unique=True, index=True
    )
    co_reference: Mapped[Optional[str]] = mapped_column(String(120))
    sla_target: Mapped[Optional[str]] = mapped_column(String(500))
    sla_measurement: Mapped[Optional[str]] = mapped_column(String(500))
    service_window: Mapped[Optional[str]] = mapped_column(String(300))
    penalty_terms: Mapped[Optional[str]] = mapped_column(String(1000))
    operating_notes: Mapped[Optional[str]] = mapped_column(Text)
    updated_by: Mapped[str] = mapped_column(String(100), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=lambda: datetime.utcnow(), onupdate=lambda: datetime.utcnow())


class CustomerWarehouseProfile(Base):
    __tablename__ = "customer_warehouse_profiles"
    __table_args__ = (UniqueConstraint("customer_id", "warehouse_code", name="uq_customer_warehouse_profile"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"), nullable=False, index=True)
    warehouse_code: Mapped[str] = mapped_column(ForeignKey("warehouses.code", ondelete="CASCADE"), nullable=False, index=True)
    area_sqm: Mapped[Optional[float]] = mapped_column(Float)
    dock_doors: Mapped[Optional[int]] = mapped_column(Integer)
    daily_order_capacity: Mapped[Optional[int]] = mapped_column(Integer)
    active_workers: Mapped[Optional[int]] = mapped_column(Integer)
    scale_notes: Mapped[Optional[str]] = mapped_column(String(1000))
    updated_by: Mapped[str] = mapped_column(String(100), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=lambda: datetime.utcnow(), onupdate=lambda: datetime.utcnow())


class PartnerComplianceDocument(Base):
    __tablename__ = "partner_compliance_documents"
    __table_args__ = (
        Index("ix_partner_compliance_subject_valid", "entity_type", "entity_id", "valid_until"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    entity_type: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    entity_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str] = mapped_column(String(180), nullable=False)
    file_id: Mapped[int] = mapped_column(ForeignKey("file_blobs.id", ondelete="RESTRICT"), nullable=False, index=True)
    valid_until: Mapped[Optional[date]] = mapped_column(Date)
    verification_status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending", index=True)
    verified_by: Mapped[Optional[str]] = mapped_column(String(100))
    verified_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    verification_note: Mapped[Optional[str]] = mapped_column(Text)
    uploaded_by_user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    uploaded_by: Mapped[str] = mapped_column(String(100), nullable=False)
    archived_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    archived_by: Mapped[Optional[str]] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=lambda: datetime.utcnow())
