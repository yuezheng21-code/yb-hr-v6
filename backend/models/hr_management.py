"""
HR lifecycle extensions: source events, onboarding/training, compensation, leave/time
accounts, cross-department data access, and configurable compliance rules.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from sqlalchemy import (
    String, Integer, Float, Boolean, Text, Date, ForeignKey,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base


class TalentSourceEvent(Base):
    __tablename__ = "talent_source_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    candidate_id: Mapped[int] = mapped_column(Integer, ForeignKey("talent_pool.id"), nullable=False, index=True)
    channel: Mapped[str] = mapped_column(String(40), nullable=False, default="manual")
    source_detail: Mapped[Optional[str]] = mapped_column(String(200))
    action: Mapped[str] = mapped_column(String(40), nullable=False, default="registered")
    occurred_on: Mapped[date] = mapped_column(Date, nullable=False, default=date.today)
    next_action_on: Mapped[Optional[date]] = mapped_column(Date)
    consent_status: Mapped[str] = mapped_column(String(20), default="not_recorded")
    consent_recorded_on: Mapped[Optional[date]] = mapped_column(Date)
    consent_expires_on: Mapped[Optional[date]] = mapped_column(Date)
    notes: Mapped[Optional[str]] = mapped_column(Text)
    created_by: Mapped[Optional[str]] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())


class TalentDemandMatch(Base):
    __tablename__ = "talent_demand_matches"
    __table_args__ = (UniqueConstraint("candidate_id", "demand_id", name="uq_talent_demand_match"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    candidate_id: Mapped[int] = mapped_column(Integer, ForeignKey("talent_pool.id"), nullable=False, index=True)
    demand_id: Mapped[int] = mapped_column(Integer, ForeignKey("dispatch_demands.id"), nullable=False, index=True)
    match_score: Mapped[int] = mapped_column(Integer, default=0)
    factors_json: Mapped[str] = mapped_column(Text, default="[]")
    status: Mapped[str] = mapped_column(String(20), default="proposed", index=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
    updated_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow(), onupdate=lambda: datetime.utcnow())


class EmployeeOnboardingTask(Base):
    __tablename__ = "employee_onboarding_tasks"
    __table_args__ = (UniqueConstraint("employee_id", "task_code", name="uq_employee_onboarding_task"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    employee_id: Mapped[int] = mapped_column(Integer, ForeignKey("employees.id"), nullable=False, index=True)
    task_code: Mapped[str] = mapped_column(String(50), nullable=False)
    title: Mapped[str] = mapped_column(String(180), nullable=False)
    category: Mapped[str] = mapped_column(String(30), nullable=False, default="hr")
    required: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    due_date: Mapped[Optional[date]] = mapped_column(Date)
    completed_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    completed_by: Mapped[Optional[str]] = mapped_column(String(100))
    document_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("employee_documents.id"), nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())


class EmployeeTrainingRecord(Base):
    __tablename__ = "employee_training_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    employee_id: Mapped[int] = mapped_column(Integer, ForeignKey("employees.id"), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(180), nullable=False)
    category: Mapped[str] = mapped_column(String(40), nullable=False, default="onboarding")
    completed_on: Mapped[date] = mapped_column(Date, nullable=False)
    valid_until: Mapped[Optional[date]] = mapped_column(Date)
    trainer: Mapped[Optional[str]] = mapped_column(String(120))
    result: Mapped[str] = mapped_column(String(20), default="completed")
    document_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("employee_documents.id"), nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text)
    created_by: Mapped[Optional[str]] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())


class PositionGrade(Base):
    __tablename__ = "position_grades"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(30), unique=True, nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    career_track: Mapped[Optional[str]] = mapped_column(String(60))
    level: Mapped[int] = mapped_column(Integer, default=1)
    competencies: Mapped[Optional[str]] = mapped_column(Text)
    hourly_min: Mapped[Optional[float]] = mapped_column(Float)
    hourly_max: Mapped[Optional[float]] = mapped_column(Float)
    effective_from: Mapped[Optional[date]] = mapped_column(Date)
    effective_until: Mapped[Optional[date]] = mapped_column(Date)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    notes: Mapped[Optional[str]] = mapped_column(Text)
    created_by: Mapped[Optional[str]] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
    updated_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow(), onupdate=lambda: datetime.utcnow())


class CompensationStructure(Base):
    __tablename__ = "compensation_structures"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    grade_code: Mapped[Optional[str]] = mapped_column(String(30), index=True)
    employment_type: Mapped[str] = mapped_column(String(30), default="hourly")
    currency: Mapped[str] = mapped_column(String(3), default="EUR")
    base_hourly_rate: Mapped[float] = mapped_column(Float, nullable=False)
    components_json: Mapped[str] = mapped_column(Text, default="[]")
    tariff_reference: Mapped[Optional[str]] = mapped_column(String(160))
    effective_from: Mapped[date] = mapped_column(Date, nullable=False)
    effective_until: Mapped[Optional[date]] = mapped_column(Date)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    notes: Mapped[Optional[str]] = mapped_column(Text)
    created_by: Mapped[Optional[str]] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
    updated_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow(), onupdate=lambda: datetime.utcnow())


class EmployeeCompensation(Base):
    __tablename__ = "employee_compensations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    employee_id: Mapped[int] = mapped_column(Integer, ForeignKey("employees.id"), nullable=False, index=True)
    structure_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("compensation_structures.id"), nullable=True)
    approval_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("personnel_approvals.id"), nullable=True)
    grade_code: Mapped[Optional[str]] = mapped_column(String(30))
    effective_from: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    effective_until: Mapped[Optional[date]] = mapped_column(Date)
    base_hourly_rate: Mapped[float] = mapped_column(Float, nullable=False)
    components_json: Mapped[str] = mapped_column(Text, default="[]")
    status: Mapped[str] = mapped_column(String(20), default="active")
    notes: Mapped[Optional[str]] = mapped_column(Text)
    created_by: Mapped[Optional[str]] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())


class VacationBalanceAdjustment(Base):
    __tablename__ = "vacation_balance_adjustments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    employee_id: Mapped[int] = mapped_column(Integer, ForeignKey("employees.id"), nullable=False, index=True)
    year: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    days_delta: Mapped[float] = mapped_column(Float, nullable=False)
    reason: Mapped[str] = mapped_column(String(300), nullable=False)
    adjustment_type: Mapped[str] = mapped_column(String(30), default="correction")
    status: Mapped[str] = mapped_column(String(20), default="approved")
    approved_by: Mapped[Optional[str]] = mapped_column(String(100))
    created_by: Mapped[Optional[str]] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())


class TimeAccountEntry(Base):
    __tablename__ = "time_account_entries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    employee_id: Mapped[int] = mapped_column(Integer, ForeignKey("employees.id"), nullable=False, index=True)
    entry_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    entry_type: Mapped[str] = mapped_column(String(30), nullable=False, default="adjustment")
    hours_delta: Mapped[float] = mapped_column(Float, nullable=False)
    reason: Mapped[str] = mapped_column(String(300), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(100))
    approved_by: Mapped[Optional[str]] = mapped_column(String(100))
    approved_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())


class AuegComplianceRule(Base):
    __tablename__ = "aueg_compliance_rules"
    __table_args__ = (UniqueConstraint("customer_contract_id", name="uq_aueg_rule_contract"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    customer_contract_id: Mapped[int] = mapped_column(Integer, ForeignKey("customer_contracts.id"), nullable=False, index=True)
    max_assignment_months: Mapped[int] = mapped_column(Integer, default=18)
    # 0.3 / A§3.2：超过 18 个月只能凭甲方行业（Einsatzbranche）的劳资协议或基于它的企业协议放宽（§ 1 Abs. 1b S. 3 ff. AÜG）；
    # 依据的种类（tarifvertrag / betriebsvereinbarung）和存档的协议文件（file_blobs）。没有文件时上限按 18 算
    extension_basis: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)
    extension_document_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("file_blobs.id"), nullable=True)
    equal_pay_months: Mapped[int] = mapped_column(Integer, default=9)
    extended_equal_pay_months: Mapped[Optional[int]] = mapped_column(Integer)
    tariff_reference: Mapped[Optional[str]] = mapped_column(String(160))
    reviewed_on: Mapped[Optional[date]] = mapped_column(Date)
    notes: Mapped[Optional[str]] = mapped_column(Text)
    updated_by: Mapped[Optional[str]] = mapped_column(String(100))
    updated_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow(), onupdate=lambda: datetime.utcnow())


class MinimumWageRule(Base):
    __tablename__ = "minimum_wage_rules"
    __table_args__ = (UniqueConstraint("scope", "effective_from", name="uq_min_wage_scope_start"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scope: Mapped[str] = mapped_column(String(40), nullable=False, default="DE_GENERAL")
    # all = every employee (statutory MiLoG, scope enabled in minimum_wage_scopes);
    # aueg = only agency workers of the group's AÜG company (Rental 579), every day of that employment whatever the work
    # package of the day (labor_law.is_rental579_employee): the Lohnuntergrenze (DE_AUEG_LPUG) for all of them, a GVP
    # tariff grade (scope GVP_<grade>) only for the person whose grade it is (labor_law._aueg_rule_applies)
    applies_to: Mapped[Optional[str]] = mapped_column(String(10), default="all")
    hourly_rate: Mapped[float] = mapped_column(Float, nullable=False)
    effective_from: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    effective_until: Mapped[Optional[date]] = mapped_column(Date)
    source_url: Mapped[Optional[str]] = mapped_column(String(300))
    verified_on: Mapped[Optional[date]] = mapped_column(Date)
    notes: Mapped[Optional[str]] = mapped_column(Text)
    created_by: Mapped[Optional[str]] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())


class HRDataAccessLog(Base):
    __tablename__ = "hr_data_access_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    actor: Mapped[str] = mapped_column(String(100), nullable=False)
    department: Mapped[str] = mapped_column(String(30), nullable=False)
    purpose: Mapped[str] = mapped_column(String(160), nullable=False)
    record_count: Mapped[int] = mapped_column(Integer, default=0)
    fields_json: Mapped[str] = mapped_column(Text, default="[]")
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())


class OvertimeMonthlyRule(Base):
    """Employee-specific contract-hours and internal reward multiplier for one month."""
    __tablename__ = "overtime_monthly_rules"
    __table_args__ = (UniqueConstraint("employee_id", "period", name="uq_overtime_monthly_rule"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    employee_id: Mapped[int] = mapped_column(Integer, ForeignKey("employees.id"), nullable=False, index=True)
    period: Mapped[str] = mapped_column(String(7), nullable=False, index=True)
    contracted_hours: Mapped[float] = mapped_column(Float, nullable=False)
    conversion_base: Mapped[float] = mapped_column(Float, nullable=False)
    # Hours beyond the contract go either to the Zeitkonto or into reward points, never both.
    settlement: Mapped[str] = mapped_column(String(20), nullable=False, default="points")
    notes: Mapped[Optional[str]] = mapped_column(Text)
    created_by: Mapped[Optional[str]] = mapped_column(String(100))
    updated_by: Mapped[Optional[str]] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
    updated_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow(), onupdate=lambda: datetime.utcnow())


class MonthlyRewardPointAccrual(Base):
    """Approved-time snapshot converted to company-only reward points, never payroll."""
    __tablename__ = "monthly_reward_point_accruals"
    __table_args__ = (UniqueConstraint("employee_id", "period", name="uq_monthly_reward_points"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    employee_id: Mapped[int] = mapped_column(Integer, ForeignKey("employees.id"), nullable=False, index=True)
    period: Mapped[str] = mapped_column(String(7), nullable=False, index=True)
    contracted_hours: Mapped[float] = mapped_column(Float, nullable=False)
    approved_hours: Mapped[float] = mapped_column(Float, nullable=False)
    overtime_hours: Mapped[float] = mapped_column(Float, nullable=False)
    conversion_base: Mapped[float] = mapped_column(Float, nullable=False)
    reward_points: Mapped[float] = mapped_column(Float, nullable=False)
    source_timesheet_count: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending", index=True)
    calculated_by: Mapped[Optional[str]] = mapped_column(String(100))
    approved_by: Mapped[Optional[str]] = mapped_column(String(100))
    approved_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    decision_note: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
    updated_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow(), onupdate=lambda: datetime.utcnow())


class EmployeePPEIssue(Base):
    """Traceable issue and acknowledgement record for employee protective equipment."""
    __tablename__ = "employee_ppe_issues"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    employee_id: Mapped[int] = mapped_column(Integer, ForeignKey("employees.id"), nullable=False, index=True)
    item_code: Mapped[str] = mapped_column(String(40), nullable=False)
    item_name: Mapped[str] = mapped_column(String(120), nullable=False)
    size: Mapped[Optional[str]] = mapped_column(String(30))
    quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    warehouse_code: Mapped[Optional[str]] = mapped_column(String(10))
    issued_on: Mapped[date] = mapped_column(Date, nullable=False, default=date.today)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="issued", index=True)
    required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    acknowledged_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    acknowledged_by: Mapped[Optional[str]] = mapped_column(String(100))
    issued_by: Mapped[Optional[str]] = mapped_column(String(100))
    notes: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())


class StatutoryStep(Base):
    """A statutory step a person has taken for an employee (or, without one, for a company) — reported to the immigration
    office, 「BEM」 offered, night-work examination offered, mass-dismissal notice filed: which step, on which day, with what
    result, who recorded it. Append-only: the agents (services/statutory.py) read it to know that a duty is done. The BEM
    rows say that somebody was ill for long, so only HR and the administrator may see or write them; no diagnoses here."""
    __tablename__ = "statutory_steps"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    employee_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("employees.id"), nullable=True, index=True)
    step: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    ref: Mapped[Optional[str]] = mapped_column(String(160), index=True)      # what it is about when that is not a person
    done_on: Mapped[date] = mapped_column(Date, nullable=False)
    outcome: Mapped[str] = mapped_column(String(20), nullable=False)
    note: Mapped[Optional[str]] = mapped_column(String(500))
    created_by: Mapped[Optional[str]] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())


class AssignmentNotice(Base):
    """What an own employee was told in Textform before being lent out (§ 11 Abs. 2 / 2a AÜG): that they work as an agency
    worker, and the company name and address of the hirer — for one AÜG placement (work_assignments) or one nomination
    under an intra-group leasing contract. Append-only, with the text as sent: the latest row of a placement and person is
    what they know; a change of hirer, address, site or start is a new row (services/assignment_notice.py)."""
    __tablename__ = "assignment_notices"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String(12), nullable=False)          # assignment / nomination
    source_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    employee_id: Mapped[int] = mapped_column(Integer, ForeignKey("employees.id"), nullable=False, index=True)
    chain: Mapped[str] = mapped_column(String(60), nullable=False, unique=True)   # source:id:person:previous row — never sent twice
    kind: Mapped[str] = mapped_column(String(10), nullable=False, default="notice")   # notice / cancelled
    channel: Mapped[str] = mapped_column(String(10), nullable=False)         # app / paper
    hirer_ref: Mapped[str] = mapped_column(String(30), nullable=False)       # customer:<id> / entity:<id>
    hirer_name: Mapped[str] = mapped_column(String(300), nullable=False)
    hirer_address: Mapped[str] = mapped_column(String(500), nullable=False)
    site: Mapped[Optional[str]] = mapped_column(String(400))
    starts_on: Mapped[date] = mapped_column(Date, nullable=False)
    ends_on: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    message_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)     # system_messages.id, for the read receipt
    given_on: Mapped[date] = mapped_column(Date, nullable=False)             # sent, or handed over on paper
    created_by: Mapped[Optional[str]] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
