from __future__ import annotations
from datetime import datetime
from typing import Optional
from sqlalchemy import String, Boolean, Integer, ForeignKey, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship
from backend.database import Base

ACCOUNT_CATEGORIES = {
    "non_employee",
    "employee",
    "client",
    "prospective_client",
    "supplier",
    "applicant",
    "probationary_worker",
    "temporary_worker",
    "unassigned",
    "terminated",
}


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(50), unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String(200), nullable=False)
    display_name: Mapped[str] = mapped_column(String(100), nullable=False)
    email: Mapped[Optional[str]] = mapped_column(String(254), nullable=True, index=True)
    role: Mapped[str] = mapped_column(String(20), nullable=False, default="worker")
    account_category: Mapped[str] = mapped_column(String(30), nullable=False, default="non_employee")
    # Admin-managed reporting line. Permission delegation only follows this explicit tree.
    manager_user_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    can_delegate_permissions: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    lang: Mapped[str] = mapped_column(String(5), default="zh")
    avatar_color: Mapped[str] = mapped_column(String(20), default="#4f6ef7")
    bound_supplier_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("suppliers.id"), nullable=True)
    bound_warehouse: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    bound_biz_line: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    bound_zone: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    # role=client (warehouse operator / 甲方): comma-separated warehouse codes it may view
    client_warehouses: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    # JSON array of permission keys. NULL keeps the role's safe default permissions.
    permissions: Mapped[Optional[str]] = mapped_column(String(2000), nullable=True)
    # Additive, time-bound grants. Kept separate from the legacy role-override field above.
    permission_grants: Mapped[Optional[str]] = mapped_column(String(8000), nullable=True)
    # Legacy PIN data is retained for backward-compatible migrations but is not used for authentication.
    pin: Mapped[Optional[str]] = mapped_column(String(4), nullable=True, index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Sessions ended by a logout, JSON {session key: unix time after which no token of it can be valid any more}
    # (middleware/auth.end_session). One device's logout ends that device's session only.
    revoked_sessions: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
    last_login: Mapped[Optional[datetime]] = mapped_column(nullable=True)
