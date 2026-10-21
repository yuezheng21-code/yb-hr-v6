"""Auditable worker/client/employer confirmations for time and piece records."""
from __future__ import annotations

from datetime import date, datetime
from typing import Any, Optional

from sqlalchemy import Date, DateTime, ForeignKey, Index, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base


class VerificationCase(Base):
    __tablename__ = "verification_cases"
    __table_args__ = (
        UniqueConstraint("reference_type", "reference_id", "kind", "revision_no", name="uq_verification_source_revision"),
        Index("ix_verification_work_date_warehouse", "work_date", "warehouse_code"),
        Index("ix_verification_employee_status", "employee_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    case_no: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    reference_type: Mapped[str] = mapped_column(String(20), nullable=False)  # timesheet / operation
    reference_id: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(10), nullable=False)  # time / piece
    revision_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    supersedes_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("verification_cases.id"), nullable=True, index=True)

    employee_id: Mapped[int] = mapped_column(Integer, ForeignKey("employees.id"), nullable=False, index=True)
    emp_no: Mapped[Optional[str]] = mapped_column(String(20))
    emp_name: Mapped[Optional[str]] = mapped_column(String(100))
    supplier_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("suppliers.id"), nullable=True, index=True)
    biz_line: Mapped[Optional[str]] = mapped_column(String(20), index=True)
    warehouse_code: Mapped[Optional[str]] = mapped_column(String(20), index=True)
    work_package_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("work_packages.id"), nullable=True, index=True
    )
    work_assignment_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("work_assignments.id"), nullable=True, index=True
    )
    client_name: Mapped[Optional[str]] = mapped_column(String(100))
    work_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    source_system: Mapped[Optional[str]] = mapped_column(String(40))
    source_event_id: Mapped[Optional[str]] = mapped_column(String(120), index=True)
    source_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)

    worker_status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    worker_payload: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON)
    worker_comment: Mapped[Optional[str]] = mapped_column(Text)
    worker_user_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("users.id"), nullable=True)
    worker_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    client_status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    client_payload: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON)
    client_comment: Mapped[Optional[str]] = mapped_column(Text)
    client_user_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("users.id"), nullable=True)
    client_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    employer_status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    employer_decision: Mapped[Optional[str]] = mapped_column(String(20))
    employer_payload: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON)
    resolution_comment: Mapped[Optional[str]] = mapped_column(Text)
    employer_user_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("users.id"), nullable=True)
    employer_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    # closed means the employer processed this case. Party statuses remain independent;
    # a closed case with a pending party is not treated as that party's consent.
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending", index=True)
    created_by: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.utcnow(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.utcnow(), onupdate=lambda: datetime.utcnow(), nullable=False)


class VerificationAction(Base):
    """Append-only evidence of each confirmation, dispute, and employer decision."""
    __tablename__ = "verification_actions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    case_id: Mapped[int] = mapped_column(Integer, ForeignKey("verification_cases.id", ondelete="CASCADE"), nullable=False, index=True)
    actor_user_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("users.id"), nullable=True)
    actor_name: Mapped[str] = mapped_column(String(100), nullable=False)
    actor_role: Mapped[str] = mapped_column(String(20), nullable=False)
    side: Mapped[str] = mapped_column(String(20), nullable=False)  # worker / client / employer
    decision: Mapped[str] = mapped_column(String(20), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    comment: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.utcnow(), nullable=False)
