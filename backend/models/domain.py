"""Normalized third-party warehouse service domain.

These tables are additive foundations. Existing employee, warehouse, and settlement
records remain in place while operational APIs migrate to these relationships.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import (
    CheckConstraint,
    Date,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    JSON,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base


DELIVERY_MODELS = ("aueg", "werkvertrag", "dienstvertrag")


class CustomerWarehouseLink(Base):
    """The client/site relation; one client can operate many warehouse sites."""

    __tablename__ = "customer_warehouse_links"
    __table_args__ = (
        UniqueConstraint("customer_id", "warehouse_code", name="uq_customer_warehouse"),
        Index("ix_customer_warehouse_code", "warehouse_code", "customer_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    customer_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("customers.id", ondelete="CASCADE"), nullable=False, index=True
    )
    warehouse_code: Mapped[str] = mapped_column(
        String(10), ForeignKey("warehouses.code", ondelete="CASCADE"), nullable=False, index=True
    )
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())


class CustomerContract(Base):
    """Commercial agreement with a client; delivery mode is explicit and auditable."""

    __tablename__ = "customer_contracts"
    __table_args__ = (
        UniqueConstraint("id", "customer_id", name="uq_customer_contract_id_customer"),
        CheckConstraint(
            "delivery_model IN ('aueg', 'werkvertrag', 'dienstvertrag')",
            name="ck_customer_contract_delivery_model",
        ),
        CheckConstraint(
            "settlement_cycle IN ('weekly', 'biweekly', 'monthly', 'custom')",
            name="ck_customer_contract_settlement_cycle",
        ),
        CheckConstraint(
            "effective_until IS NULL OR effective_until >= effective_from",
            name="ck_customer_contract_dates",
        ),
        Index("ix_customer_contract_customer_status", "customer_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    contract_no: Mapped[str] = mapped_column(String(30), nullable=False, unique=True)
    entity_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("legal_entities.id"), nullable=True, index=True)  # 签约的集团公司
    customer_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("customers.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    delivery_model: Mapped[str] = mapped_column(String(20), nullable=False)
    effective_from: Mapped[date] = mapped_column(Date, nullable=False)
    effective_until: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    settlement_cycle: Mapped[str] = mapped_column(String(20), nullable=False, default="monthly")
    payment_terms_days: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # 视为认可的期限（K12）：甲方指定签认人收到确认件 / 交付证明 / SLA 月报的第二天起，数 N 个 Werktage（周一到周六，
    # 不含现场所在州的法定节假日）内没有异议，就视为认可——只对开票有效，工资永远不等甲方。默认 5（合同模板写的是 fünf Werktage）
    deemed_acceptance_werktage: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="EUR")
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="draft", index=True)
    notes: Mapped[Optional[str]] = mapped_column(String(2000), nullable=True)
    created_by_user_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
    updated_at: Mapped[datetime] = mapped_column(
        default=lambda: datetime.utcnow(), onupdate=lambda: datetime.utcnow()
    )


class WorkPackage(Base):
    """Warehouse- and service-line-specific unit delivered under a client contract."""

    __tablename__ = "work_packages"
    __table_args__ = (
        UniqueConstraint("package_no", name="uq_work_package_no"),
        UniqueConstraint("id", "warehouse_code", name="uq_work_package_id_warehouse"),
        ForeignKeyConstraint(
            ["customer_contract_id", "customer_id"],
            ["customer_contracts.id", "customer_contracts.customer_id"],
            ondelete="RESTRICT",
            name="fk_work_package_contract_customer",
        ),
        ForeignKeyConstraint(
            ["customer_id", "warehouse_code"],
            ["customer_warehouse_links.customer_id", "customer_warehouse_links.warehouse_code"],
            ondelete="RESTRICT",
            name="fk_work_package_client_warehouse",
        ),
        CheckConstraint(
            "delivery_model IN ('aueg', 'werkvertrag', 'dienstvertrag')",
            name="ck_work_package_delivery_model",
        ),
        CheckConstraint(
            "status IN ('draft', 'active', 'paused', 'completed', 'cancelled')",
            name="ck_work_package_status",
        ),
        CheckConstraint(
            "effective_until IS NULL OR effective_until >= effective_from",
            name="ck_work_package_dates",
        ),
        Index("ix_work_package_client_site_status", "customer_id", "warehouse_code", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    package_no: Mapped[str] = mapped_column(String(30), nullable=False)
    customer_contract_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    customer_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    warehouse_code: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    service_line: Mapped[str] = mapped_column(String(40), nullable=False, default="warehouse_ops")
    # A contract may contain modules delivered under different legal/commercial models.
    delivery_model: Mapped[str] = mapped_column(String(20), nullable=False)
    effective_from: Mapped[date] = mapped_column(Date, nullable=False)
    effective_until: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="draft", index=True)
    # Versioned capture and client-disclosure behavior for warehouse-specific SOPs.
    capture_profile: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    client_reporting_profile: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    external_project_key: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(String(2000), nullable=True)
    # SLA annex (KUNDE_SLA_ANLAGE) targets the monthly SLA report is measured against:
    # on-time rate of jobs with a time limit (e.g. 0.95) and error rate error_qty / qty (e.g. 0.005)
    sla_on_time_target: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    sla_error_target: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # 最低承诺量 (Mindestabnahme) per month in the package unit, and the cancellation terms:
    # notice days before a booked shift / container can be cancelled free, else cancel_fee_pct of the committed volume
    min_monthly_volume: Mapped[Optional[Decimal]] = mapped_column(Numeric(12, 2), nullable=True)
    min_volume_unit: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    cancel_notice_days: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    cancel_fee_pct: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # warehouse-side SLA targets measured with the paired WMS's daily KPIs, JSON:
    # {receiving_accuracy, same_day_rate, inventory_accuracy} as ratios 0–1, damage_per_10k as a count per 10 000 units
    sla_targets_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
    updated_at: Mapped[datetime] = mapped_column(
        default=lambda: datetime.utcnow(), onupdate=lambda: datetime.utcnow()
    )


class WorkAssignment(Base):
    """An employee's dated placement in one work package and warehouse."""

    __tablename__ = "work_assignments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["work_package_id", "warehouse_code"],
            ["work_packages.id", "work_packages.warehouse_code"],
            ondelete="RESTRICT",
            name="fk_work_assignment_package_warehouse",
        ),
        CheckConstraint(
            "employer_type IN ('our_company', 'subcontractor')",
            name="ck_work_assignment_employer_type",
        ),
        CheckConstraint(
            "project_duration IN ('ongoing', 'short_term')",
            name="ck_work_assignment_project_duration",
        ),
        CheckConstraint(
            "status IN ('planned', 'active', 'completed', 'cancelled')",
            name="ck_work_assignment_status",
        ),
        CheckConstraint(
            "(employer_type = 'subcontractor' AND supplier_id IS NOT NULL) "
            "OR (employer_type = 'our_company' AND supplier_id IS NULL)",
            name="ck_work_assignment_supplier",
        ),
        CheckConstraint(
            "effective_until IS NULL OR effective_until >= effective_from",
            name="ck_work_assignment_dates",
        ),
        CheckConstraint(
            "planned_weekly_hours >= 0 AND planned_weekly_hours <= 168",
            name="ck_work_assignment_weekly_hours",
        ),
        Index("ix_work_assignment_package_status", "work_package_id", "status"),
        Index("ix_work_assignment_employee_dates", "employee_id", "effective_from", "effective_until"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    employee_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    work_package_id: Mapped[int] = mapped_column(Integer, nullable=False)
    warehouse_code: Mapped[str] = mapped_column(String(10), nullable=False)
    employer_type: Mapped[str] = mapped_column(String(20), nullable=False, default="our_company")
    supplier_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("suppliers.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    # Project duration is deliberately separate from a worker's legal employment category.
    project_duration: Mapped[str] = mapped_column(String(20), nullable=False, default="ongoing")
    effective_from: Mapped[date] = mapped_column(Date, nullable=False)
    effective_until: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    planned_weekly_hours: Mapped[float] = mapped_column(Numeric(6, 2), nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="planned", index=True)
    notes: Mapped[Optional[str]] = mapped_column(String(1000), nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())


# Which target column each scope type fills. A customer appointment may also carry region_code (甲方 ∩ 片区): that
# customer's linked warehouses (CustomerWarehouseLink) whose Warehouse.zone == region_code. This replaced the earlier
# ck_staff_scope_target, which forbade region_code on a customer appointment; database.relax_staff_scope_target swaps it
# on existing databases (PostgreSQL: drop + add; SQLite: table rebuild only while the old constraint is in the table).
STAFF_SCOPE_TARGET_CHECK_NAME = "ck_staff_scope_target_v2"
STAFF_SCOPE_TARGET_CHECK = (
    "(scope_type = 'region' AND region_code IS NOT NULL AND customer_id IS NULL "
    "AND warehouse_code IS NULL AND work_package_id IS NULL) OR "
    "(scope_type = 'customer' AND customer_id IS NOT NULL "
    "AND warehouse_code IS NULL AND work_package_id IS NULL) OR "
    "(scope_type = 'warehouse' AND warehouse_code IS NOT NULL AND region_code IS NULL "
    "AND customer_id IS NULL AND work_package_id IS NULL) OR "
    "(scope_type = 'work_package' AND work_package_id IS NOT NULL AND region_code IS NULL "
    "AND customer_id IS NULL AND warehouse_code IS NULL)"
)


class StaffScopeAssignment(Base):
    """Multi-role internal responsibilities scoped by region, client (optionally limited to one region), site, or package."""

    __tablename__ = "staff_scope_assignments"
    __table_args__ = (
        CheckConstraint(
            "staff_role IN ('regional_manager', 'warehouse_manager', 'team_leader')",
            name="ck_staff_scope_role",
        ),
        CheckConstraint(
            "scope_type IN ('region', 'customer', 'warehouse', 'work_package')",
            name="ck_staff_scope_type",
        ),
        CheckConstraint(STAFF_SCOPE_TARGET_CHECK, name=STAFF_SCOPE_TARGET_CHECK_NAME),
        CheckConstraint(
            "effective_until IS NULL OR effective_until >= effective_from",
            name="ck_staff_scope_dates",
        ),
        Index("ix_staff_scope_user_dates", "user_id", "effective_from", "effective_until"),
        Index("ix_staff_scope_region_role", "region_code", "staff_role"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    staff_role: Mapped[str] = mapped_column(String(30), nullable=False)
    scope_type: Mapped[str] = mapped_column(String(20), nullable=False)
    region_code: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    customer_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("customers.id", ondelete="CASCADE"), nullable=True, index=True
    )
    warehouse_code: Mapped[Optional[str]] = mapped_column(
        String(10), ForeignKey("warehouses.code", ondelete="CASCADE"), nullable=True, index=True
    )
    work_package_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("work_packages.id", ondelete="CASCADE"), nullable=True, index=True
    )
    effective_from: Mapped[date] = mapped_column(Date, nullable=False)
    effective_until: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="active")
    granted_by_user_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())


class WorkPackageRate(Base):
    """Versioned revenue, payroll, subcontractor, and referral price components."""

    __tablename__ = "work_package_rates"
    __table_args__ = (
        CheckConstraint(
            "rate_kind IN ('customer_receivable', 'employee_payable', "
            "'subcontractor_payable', 'referral_commission')",
            name="ck_work_package_rate_kind",
        ),
        CheckConstraint(
            "rate_basis IN ('hour', 'piece', 'container', 'shift', 'day', 'fixed')",
            name="ck_work_package_rate_basis",
        ),
        CheckConstraint(
            "wage_model IS NULL OR wage_model IN ('hourly', 'piece', 'guaranteed_piece', 'hourly_plus_piece')",
            name="ck_work_package_rate_wage_model",
        ),
        CheckConstraint("rate_amount >= 0", name="ck_work_package_rate_amount"),
        CheckConstraint(
            "guaranteed_hourly_floor IS NULL OR guaranteed_hourly_floor >= 0",
            name="ck_work_package_rate_guarantee",
        ),
        CheckConstraint(
            "effective_until IS NULL OR effective_until >= effective_from",
            name="ck_work_package_rate_dates",
        ),
        Index("ix_work_package_rate_effective", "work_package_id", "rate_kind", "effective_from"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    work_package_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("work_packages.id", ondelete="CASCADE"), nullable=False, index=True
    )
    rate_kind: Mapped[str] = mapped_column(String(30), nullable=False)
    rate_basis: Mapped[str] = mapped_column(String(20), nullable=False)
    unit_code: Mapped[str] = mapped_column(String(20), nullable=False, default="unit")
    operation_code: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    rate_amount: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="EUR")
    wage_model: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)
    guaranteed_hourly_floor: Mapped[Optional[Decimal]] = mapped_column(Numeric(12, 4), nullable=True)
    # 计费取整（分钟）, hourly prices only (rate_basis 'hour', never employee_payable): the time of each timesheet row / job is
    # rounded UP to a multiple of this many minutes before pricing (e.g. 15 = Abrechnung im 15-Minuten-Takt, CDW
    # KUNDE_DIENSTVERTRAG_SERVICE § 3 (1)); a divisor of 60; None = exact hours. Checked in delivery._clean_rate.
    billing_increment_minutes: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    effective_from: Mapped[date] = mapped_column(Date, nullable=False)
    effective_until: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="draft")
    created_by_user_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())


class WarehouseTask(Base):
    """A warehouse supervisor's task offer to one worker."""

    __tablename__ = "warehouse_tasks"
    __table_args__ = (
        CheckConstraint(
            "status IN ('offered', 'accepted', 'declined', 'completed', 'cancelled')",
            name="ck_warehouse_task_status",
        ),
        Index("ix_warehouse_task_worker_status_date", "employee_id", "status", "work_date"),
        Index("ix_warehouse_task_warehouse_date", "warehouse_code", "work_date"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_no: Mapped[str] = mapped_column(String(30), unique=True, nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(140), nullable=False)
    instructions: Mapped[Optional[str]] = mapped_column(String(2000), nullable=True)
    warehouse_code: Mapped[str] = mapped_column(
        String(10), ForeignKey("warehouses.code", ondelete="RESTRICT"), nullable=False, index=True
    )
    employee_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    operation_type_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("operation_types.id", ondelete="RESTRICT"), nullable=False
    )
    reference_no: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    work_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    expected_qty: Mapped[Optional[Decimal]] = mapped_column(Numeric(12, 2), nullable=True)
    actual_qty: Mapped[Optional[Decimal]] = mapped_column(Numeric(12, 2), nullable=True)
    actual_hours: Mapped[Optional[Decimal]] = mapped_column(Numeric(8, 2), nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="offered", index=True)
    created_by_user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    operation_log_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("operation_logs.id", ondelete="RESTRICT"), nullable=True, unique=True
    )
    worker_note: Mapped[Optional[str]] = mapped_column(String(1000), nullable=True)
    accepted_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())


DELIVERY_PROOF_KINDS = ("sla_report", "leistungsnachweis", "abnahmeprotokoll", "service_proof")
DELIVERY_PROOF_STATUSES = ("sent", "accepted", "objected", "withdrawn")


class DeliveryProof(Base):
    """承揽 / 服务的月度交付证明（SLA 月报、Leistungsnachweis、Abnahmeprotokoll、服务证明）发给甲方的登记。

    阶段 0.8 的计费闸门过渡规则读它：承揽 / 服务的行 = 雇主已确认 + 这里登记了覆盖作业日的交付证明 + 甲方明确认可，或者
    收到后 N 个 Werktage（合同字段 deemed_acceptance_werktage，登记时抄进 deemed_werktage）没有异议。4.2 的甲方确认单
    （ClientStatement）上线之前由财务手工登记发送日期、认可和异议；SLA 月报从系统发出时自动登记一条。只影响开票，不影响工资。"""

    __tablename__ = "delivery_proofs"
    __table_args__ = (
        CheckConstraint("kind IN ('sla_report', 'leistungsnachweis', 'abnahmeprotokoll', 'service_proof')",
                        name="ck_delivery_proof_kind"),
        CheckConstraint("status IN ('sent', 'accepted', 'objected', 'withdrawn')", name="ck_delivery_proof_status"),
        CheckConstraint("period_to >= period_from", name="ck_delivery_proof_period"),
        CheckConstraint("deemed_werktage >= 1 AND deemed_werktage <= 30", name="ck_delivery_proof_werktage"),
        Index("ix_delivery_proof_contract_period", "customer_contract_id", "period_from", "period_to"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    customer_contract_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("customer_contracts.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    customer_id: Mapped[int] = mapped_column(Integer, ForeignKey("customers.id", ondelete="RESTRICT"), nullable=False, index=True)
    # 空 = 合同在这个仓（或所有仓）的全部工作包
    work_package_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("work_packages.id", ondelete="SET NULL"), nullable=True, index=True
    )
    warehouse_code: Mapped[Optional[str]] = mapped_column(String(10), nullable=True, index=True)
    period_from: Mapped[date] = mapped_column(Date, nullable=False)
    period_to: Mapped[date] = mapped_column(Date, nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False, default="sla_report")
    document_ref: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    recipient: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    sent_on: Mapped[date] = mapped_column(Date, nullable=False)
    # 指定签认人收到的日期（K12 从第二天起数）；空 = 按发送日期
    received_on: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    deemed_werktage: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="sent", index=True)
    accepted_on: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    objected_on: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    objection_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    source: Mapped[str] = mapped_column(String(20), nullable=False, default="manual")   # manual / sla_mail
    outbound_mail_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(String(2000), nullable=True)
    recorded_by_user_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
    updated_at: Mapped[datetime] = mapped_column(
        default=lambda: datetime.utcnow(), onupdate=lambda: datetime.utcnow()
    )


class ClientAccountCustomer(Base):
    """甲方账号（role=client）属于哪个甲方：账号能看的范围 = 这里的甲方 ∩ users.client_warehouses（K27 / 0.9）。
    没有登记时，只在「这个仓只有一个甲方」的仓里按那个甲方看；共享仓什么都看不到，直到登记。"""

    __tablename__ = "client_account_customers"
    __table_args__ = (UniqueConstraint("user_id", "customer_id", name="uq_client_account_customer"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    customer_id: Mapped[int] = mapped_column(Integer, ForeignKey("customers.id", ondelete="CASCADE"), nullable=False, index=True)
    granted_by_user_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())


# ── 集团内派遣合同（集团内 AÜV，实施总计划 0.3 / B§3.8「承揽、服务包的人」）──────────────────────────────────────
# Rental 579（有派遣许可）按集团内 AÜV 把自己的员工借给 Yuan Bo 或 CDW：借来的人可以上借入公司的承揽 / 服务包，前提是
# AÜV 在第一天前用 Textform 签好、这个人被点名（BAG 05.03.2024, 9 AZR 204/23）。services/may_work 每天按这两张表判断。
class IntraGroupLeasingAgreement(Base):
    """一份集团内派遣合同：出借公司（必须是有派遣许可的公司）→ 借入公司，有效期，Textform 签署日，合同文件。"""

    __tablename__ = "intragroup_leasing_agreements"
    __table_args__ = (
        CheckConstraint("valid_until IS NULL OR valid_until >= valid_from", name="ck_intragroup_leasing_dates"),
        CheckConstraint("status IN ('active', 'ended', 'cancelled')", name="ck_intragroup_leasing_status"),
        CheckConstraint("lender_entity_id <> borrower_entity_id", name="ck_intragroup_leasing_parties"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    agreement_no: Mapped[str] = mapped_column(String(40), nullable=False, unique=True)
    lender_entity_id: Mapped[int] = mapped_column(Integer, ForeignKey("legal_entities.id"), nullable=False, index=True)
    borrower_entity_id: Mapped[int] = mapped_column(Integer, ForeignKey("legal_entities.id"), nullable=False, index=True)
    valid_from: Mapped[date] = mapped_column(Date, nullable=False)
    valid_until: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    signed_on: Mapped[date] = mapped_column(Date, nullable=False)        # Textform 签署日（§ 12 Abs. 1 AÜG）
    document_file_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("file_blobs.id"), nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="active", index=True)
    notes: Mapped[Optional[str]] = mapped_column(String(2000), nullable=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())


class IntraGroupLeasingNomination(Base):
    """集团内 AÜV 的点名：哪个员工、从哪天到哪天按这份合同借出，点名书哪天发出。"""

    __tablename__ = "intragroup_leasing_nominations"
    __table_args__ = (
        CheckConstraint("valid_until IS NULL OR valid_until >= valid_from", name="ck_intragroup_nomination_dates"),
        CheckConstraint("status IN ('active', 'cancelled')", name="ck_intragroup_nomination_status"),
        Index("ix_intragroup_nomination_employee", "employee_id", "valid_from"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    agreement_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("intragroup_leasing_agreements.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    employee_id: Mapped[int] = mapped_column(Integer, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=False)
    valid_from: Mapped[date] = mapped_column(Date, nullable=False)
    valid_until: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    named_on: Mapped[date] = mapped_column(Date, nullable=False)         # 点名书发出日（Textform 存档）
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="active", index=True)
    notes: Mapped[Optional[str]] = mapped_column(String(1000), nullable=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
