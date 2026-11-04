"""Administrative work register for tax, legal, government and company support."""
from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from sqlalchemy import Boolean, Date, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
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


class AdminWorkflowRequest(Base):
    """Cross-department requests with explicit, auditable hand-offs."""
    __tablename__ = "admin_workflow_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    request_no: Mapped[str] = mapped_column(String(32), unique=True, nullable=False, index=True)
    request_type: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    source_module: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    summary: Mapped[Optional[str]] = mapped_column(Text)
    details_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    related_employee_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("employees.id", ondelete="SET NULL"), nullable=True, index=True
    )
    warehouse_code: Mapped[Optional[str]] = mapped_column(String(10), index=True)
    due_date: Mapped[Optional[date]] = mapped_column(Date, index=True)
    priority: Mapped[str] = mapped_column(String(16), nullable=False, default="normal")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="open", index=True)
    current_stage: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    current_owner_role: Mapped[Optional[str]] = mapped_column(String(20), index=True)
    current_owner_username: Mapped[Optional[str]] = mapped_column(String(50), index=True)
    # JSON list of usernames picked for the current stage ("交给这几个人"); empty = the whole role.
    handlers_json: Mapped[Optional[str]] = mapped_column(Text, default="[]")
    requested_by: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    # Idempotency keys are scoped by username and endpoint in IdempotencyRecord.
    idempotency_key: Mapped[Optional[str]] = mapped_column(String(80), index=True)
    document_subject: Mapped[Optional[str]] = mapped_column(String(200))
    document_body: Mapped[Optional[str]] = mapped_column(Text)
    recipient: Mapped[Optional[str]] = mapped_column(String(200))
    sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow(), index=True)
    updated_at: Mapped[datetime] = mapped_column(
        default=lambda: datetime.utcnow(), onupdate=lambda: datetime.utcnow(), index=True
    )


class AdminWorkflowEvent(Base):
    """Append-only workflow decisions and hand-off history."""
    __tablename__ = "admin_workflow_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    request_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("admin_workflow_requests.id", ondelete="CASCADE"), nullable=False, index=True
    )
    action: Mapped[str] = mapped_column(String(24), nullable=False)
    stage_from: Mapped[Optional[str]] = mapped_column(String(40))
    stage_to: Mapped[Optional[str]] = mapped_column(String(40))
    actor_username: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    actor_display: Mapped[str] = mapped_column(String(100), nullable=False)
    actor_role: Mapped[str] = mapped_column(String(20), nullable=False)
    note: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow(), index=True)


class AdminWorkflowAttachment(Base):
    __tablename__ = "admin_workflow_attachments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    request_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("admin_workflow_requests.id", ondelete="CASCADE"), nullable=False, index=True
    )
    file_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("file_blobs.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    label: Mapped[Optional[str]] = mapped_column(String(200))
    uploaded_by: Mapped[str] = mapped_column(String(100), nullable=False)
    is_deleted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow(), index=True)


class AdminManagedAsset(Base):
    """Registry for company vehicles, fuel cards, connectivity and shared assets."""
    __tablename__ = "admin_managed_assets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    asset_type: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    asset_code: Mapped[Optional[str]] = mapped_column(String(80), index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    provider: Mapped[Optional[str]] = mapped_column(String(200))
    warehouse_code: Mapped[Optional[str]] = mapped_column(String(10), index=True)
    assigned_to: Mapped[Optional[str]] = mapped_column(String(100), index=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="active", index=True)
    monthly_cost: Mapped[Optional[float]] = mapped_column(Float)
    start_date: Mapped[Optional[date]] = mapped_column(Date)
    end_date: Mapped[Optional[date]] = mapped_column(Date, index=True)
    next_action_date: Mapped[Optional[date]] = mapped_column(Date, index=True)
    # 所属公司 (legal owner, books the asset) / 使用公司 (the group company that uses it). When they differ the owner rents
    # it to the user at arm's length: intercompany_rent_monthly (net €) goes into the monthly intercompany statement.
    owner_entity_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("legal_entities.id"), nullable=True, index=True)
    user_entity_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("legal_entities.id"), nullable=True, index=True)
    intercompany_rent_monthly: Mapped[Optional[float]] = mapped_column(Float)
    details_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    notes: Mapped[Optional[str]] = mapped_column(Text)
    created_by: Mapped[str] = mapped_column(String(100), nullable=False)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow(), index=True)
    updated_at: Mapped[datetime] = mapped_column(
        default=lambda: datetime.utcnow(), onupdate=lambda: datetime.utcnow(), index=True
    )


class IdempotencyRecord(Base):
    """Deduplicates safe retries for offline warehouse submissions."""
    __tablename__ = "idempotency_records"
    __table_args__ = (UniqueConstraint("username", "endpoint", "key", name="uq_idempotency_actor_endpoint_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    endpoint: Mapped[str] = mapped_column(String(100), nullable=False)
    key: Mapped[str] = mapped_column(String(80), nullable=False)
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    response_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow(), index=True)


class AdminBackupRun(Base):
    __tablename__ = "admin_backup_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    destination: Mapped[str] = mapped_column(String(40), nullable=False)
    filename: Mapped[Optional[str]] = mapped_column(String(255))
    size_bytes: Mapped[Optional[int]] = mapped_column(Integer)
    sha256: Mapped[Optional[str]] = mapped_column(String(64))
    verified_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    started_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow(), index=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    error_summary: Mapped[Optional[str]] = mapped_column(String(500))
