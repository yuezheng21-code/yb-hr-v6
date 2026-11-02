"""费用标准与毛利测算 (docs/逆向处理与售后维修专项方案.md 4.3, contract C3): the assumptions behind the minimum price of an
operation code. Both tables are versioned by effective_from and only ever get new versions (a later start day), so a
calculation for a past day is always explained by the versions valid that day.

· CostParameterSet — wages per level (L1 / L2 / L3 / EFK), qualification allowance per level, employer cost rate,
  non-productive share, overhead per productive hour and target margin, per legal entity (Yuan Bo / CDW / Rental 579 may
  differ); the row without entity is the default for an entity that has none. L1 without an amount follows the statutory
  minimum wage of the day; no level wage is ever taken below the minimum wage of the day.
· OperationCostStandard — standard minutes, required level and materials per operation code (= fee code =
  WorkPackageRate.operation_code), per unit (piece codes) or per block of time (hourly codes such as REP_LABOR)."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import CheckConstraint, Date, ForeignKey, Index, Integer, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base

COST_LEVELS = ("L1", "L2", "L3", "EFK")
COST_BASES = ("unit", "hour")


class CostParameterSet(Base):
    __tablename__ = "cost_parameter_sets"
    __table_args__ = (
        CheckConstraint("employer_rate >= 0 AND employer_rate < 2", name="ck_cost_param_employer_rate"),
        CheckConstraint("non_productive_share >= 0 AND non_productive_share < 1", name="ck_cost_param_non_productive"),
        CheckConstraint("target_margin >= 0 AND target_margin < 1", name="ck_cost_param_margin"),
        CheckConstraint("overhead_per_hour >= 0", name="ck_cost_param_overhead"),
        Index("ix_cost_param_entity_from", "entity_id", "effective_from"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    entity_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("legal_entities.id"), nullable=True, index=True)  # NULL = 默认
    effective_from: Mapped[date] = mapped_column(Date, nullable=False)
    wage_l1: Mapped[Optional[Decimal]] = mapped_column(Numeric(8, 2), nullable=True)   # NULL = 当天法定最低工资
    wage_l2: Mapped[Decimal] = mapped_column(Numeric(8, 2), nullable=False)
    wage_l3: Mapped[Decimal] = mapped_column(Numeric(8, 2), nullable=False)
    wage_efk: Mapped[Decimal] = mapped_column(Numeric(8, 2), nullable=False)
    allowance_l1: Mapped[Decimal] = mapped_column(Numeric(8, 2), nullable=False, default=0)
    allowance_l2: Mapped[Decimal] = mapped_column(Numeric(8, 2), nullable=False, default=0)
    allowance_l3: Mapped[Decimal] = mapped_column(Numeric(8, 2), nullable=False, default=0)
    allowance_efk: Mapped[Decimal] = mapped_column(Numeric(8, 2), nullable=False, default=0)
    employer_rate: Mapped[Decimal] = mapped_column(Numeric(6, 4), nullable=False)          # 0.23 = 23 %
    non_productive_share: Mapped[Decimal] = mapped_column(Numeric(6, 4), nullable=False)   # 0.15 = 15 %
    overhead_per_hour: Mapped[Decimal] = mapped_column(Numeric(8, 2), nullable=False)      # € per productive hour
    target_margin: Mapped[Decimal] = mapped_column(Numeric(6, 4), nullable=False)          # 0.25 = 25 %
    note: Mapped[Optional[str]] = mapped_column(String(500))
    created_by: Mapped[Optional[str]] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())


class OperationCostStandard(Base):
    __tablename__ = "operation_cost_standards"
    __table_args__ = (
        CheckConstraint("minutes > 0", name="ck_cost_std_minutes"),
        CheckConstraint("materials >= 0", name="ck_cost_std_materials"),
        CheckConstraint("level IN ('L1', 'L2', 'L3', 'EFK')", name="ck_cost_std_level"),
        CheckConstraint("basis IN ('unit', 'hour')", name="ck_cost_std_basis"),
        Index("ix_cost_std_code_from", "operation_code", "effective_from"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    operation_code: Mapped[str] = mapped_column(String(30), nullable=False, index=True)   # upper case = OperationType.code
    effective_from: Mapped[date] = mapped_column(Date, nullable=False)
    # unit: minutes per unit (件 / 包裹 / 托 …); hour: minutes per billed block (REP_LABOR: 15 = one 15-minute block)
    basis: Mapped[str] = mapped_column(String(10), nullable=False, default="unit")
    minutes: Mapped[Decimal] = mapped_column(Numeric(8, 2), nullable=False)
    level: Mapped[str] = mapped_column(String(5), nullable=False, default="L1")
    unit_label: Mapped[Optional[str]] = mapped_column(String(20))   # 件 / 包裹 / 段视频 / 单 / 托 / 15 分钟
    materials: Mapped[Decimal] = mapped_column(Numeric(10, 4), nullable=False, default=0)   # € per unit / block
    note: Mapped[Optional[str]] = mapped_column(String(500))
    created_by: Mapped[Optional[str]] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
