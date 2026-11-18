"""部门主数据 (docs/组织架构与权限分级决策.md 4): the departments as a tree with a head and a co-head each.

An employee's primary department (employees.department) is the department's name: renaming a department rewrites the
records that carry the old name (services/departments.rename_records), so the name stays the one key everybody uses."""
from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from sqlalchemy import Boolean, Date, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base


class Department(Base):
    __tablename__ = "departments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(50), unique=True, nullable=False)
    parent_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("departments.id"), nullable=True, index=True)
    # 负责人 and 副职 / 共同负责人: accounts. No own head → the department is led by the first ancestor that has one
    # (services/departments.effective_heads).
    head_user_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    co_head_user_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 负责人角色 (services/departments.sync_head_roles): the account role the head / co-head should have, e.g. 运营 IT →
    # operations_director. NULL = not set yet (filled from SEED_ROLES at start-up); "" = none on purpose.
    head_role: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    co_head_role: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
    updated_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow(), onupdate=lambda: datetime.utcnow())


class DepartmentAssignment(Base):
    """部门兼任 (decision doc 5): an account also works for another department in one department function, for a
    period. The appointee switches to it (身份切换); while switched, the system judges by that function only."""
    __tablename__ = "department_assignments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    department_id: Mapped[int] = mapped_column(Integer, ForeignKey("departments.id"), nullable=False, index=True)
    role: Mapped[str] = mapped_column(String(20), nullable=False)          # hr / fin / office_admin / mgr
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)
    reason: Mapped[str] = mapped_column(String(300), nullable=False)
    # 不相容职能: 人事 and 财务 on one person (set own pay and pay it out) — appointed by admin / chair / CEO only
    incompatible: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_by_user_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
    ended_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    ended_by_user_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("users.id"), nullable=True)
    end_reason: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)


class Position(Base):
    """职位表 (docs/花名册主数据与出入口.md, decision A 2026-11-15): the positions a personnel record picks from. Each names
    the account role it gives (services/org.role_for_position; "" = 工人) and the 组织层级 (office / region / site).
    employees.position carries the name; renaming a position rewrites the records that carry the old one."""
    __tablename__ = "positions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(30), unique=True, nullable=False)
    # the German job title printed in contracts, payslips and documents (Tätigkeit); empty → the name
    name_de: Mapped[Optional[str]] = mapped_column(String(60), nullable=True)
    role: Mapped[str] = mapped_column(String(20), nullable=False, default="")
    tier: Mapped[str] = mapped_column(String(10), nullable=False, default="site")
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
    updated_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow(), onupdate=lambda: datetime.utcnow())


class RoleChangeRequest(Base):
    """账号角色确认 (docs/花名册主数据与出入口.md, decision B 2026-11-15): the roster changed a person's position and the
    linked account would move into or out of an office role — 管理员 or 董事长 confirms before it takes effect."""
    __tablename__ = "role_change_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    employee_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("employees.id"), nullable=True)
    position: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)
    reason: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    from_role: Mapped[str] = mapped_column(String(20), nullable=False)
    to_role: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False, default="pending", index=True)  # pending / approved / rejected / superseded
    requested_by_user_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
    decided_by_user_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("users.id"), nullable=True)
    decided_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
