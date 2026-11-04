"""
渊博579 HR V7 — 财务：工资条、甲方客户与账单

Payslip   员工工资条（Entgeltabrechnung）：由已入账工时汇总；法定扣款（税/社保）由工资核算（DATEV）
          计算后录入或导入，系统不自行计算税额。签发后锁定并存入员工档案。
Customer  甲方客户主数据（开票抬头、税号、付款期限、DATEV 债务人科目、关联仓库）
Invoice   甲方账单（Rechnung）：草稿可编辑，开具后分配连续编号并锁定；作废通过红字发票（Storno）。
供应商结算单直接基于 settlements.SupplierSettlement + 工时明细生成，无单独表。
"""
from __future__ import annotations
from datetime import date, datetime
from typing import Optional
from sqlalchemy import String, Integer, Float, Boolean, Text, Date, ForeignKey, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from backend.database import Base


class Payslip(Base):
    """One payslip per month, employee and employer (entity_id = the group company of the employment relationship: an
    employee who changes employer during a month gets one payslip from each company, each with only its own days).
    PostgreSQL also has a unique index on (period, employee_id, COALESCE(entity_id, 0)) (database.py). SQLite databases
    created before keep their old one-per-employee constraint in the table definition (see payroll_cycle.legacy_payslip_unique)."""
    __tablename__ = "payslips"
    __table_args__ = (UniqueConstraint("period", "employee_id", "entity_id", name="uq_payslip_period_emp_entity"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    slip_no: Mapped[str] = mapped_column(String(25), unique=True, nullable=False, index=True)
    period: Mapped[str] = mapped_column(String(7), nullable=False, index=True)  # "2026-10"
    employee_id: Mapped[int] = mapped_column(Integer, ForeignKey("employees.id"), nullable=False, index=True)
    entity_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("legal_entities.id"), nullable=True, index=True)  # 雇主公司
    emp_no: Mapped[str] = mapped_column(String(20), nullable=False)
    emp_name: Mapped[str] = mapped_column(String(100), nullable=False)
    # [{label, qty, unit, rate, amount}]
    earnings: Mapped[Optional[str]] = mapped_column(Text)
    gross: Mapped[float] = mapped_column(Float, default=0.0)
    # 法定扣款 {lst, soli, kist, kv, rv, av, pv}（工资核算结果）
    statutory: Mapped[Optional[str]] = mapped_column(Text)
    statutory_total: Mapped[float] = mapped_column(Float, default=0.0)
    statutory_source: Mapped[Optional[str]] = mapped_column(String(20))  # manual / import / none
    # 其他扣款 [{label, amount}]：工时单扣款、预支、实物…
    other_deductions: Mapped[Optional[str]] = mapped_column(Text)
    net: Mapped[float] = mapped_column(Float, default=0.0)
    payout: Mapped[float] = mapped_column(Float, default=0.0)
    total_hours: Mapped[float] = mapped_column(Float, default=0.0)
    work_days: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(20), default="draft", index=True)  # draft / issued
    issued_by: Mapped[Optional[str]] = mapped_column(String(100))
    issued_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    document_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)  # employee_documents.id
    notes: Mapped[Optional[str]] = mapped_column(Text)
    timesheet_ids: Mapped[Optional[str]] = mapped_column(Text)  # JSON：这张工资条结算了哪些工时
    # 0.1b 先发保底：JSON {"floor": [{id, hours, rate, amount, …}], "excess": [{id, amount, floor_paid, …}]}——这张工资条
    # 付的计件 / 卸柜行的保底部分（数量还没确认，行不在 timesheet_ids 里）和超出部分（数量确认后，行在 timesheet_ids 里）；
    # 锁定时写进 pay_items（每行每部分一条，services/pay_gate）
    pay_parts: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
    updated_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow(), onupdate=lambda: datetime.utcnow())


class PayrollPeriod(Base):
    """工资月：open（可以反复生成草稿）→ closed（锁定：工时标记已结算、Zeitkonto 记账，之后的变化进下个月）。"""
    __tablename__ = "payroll_periods"

    period: Mapped[str] = mapped_column(String(7), primary_key=True)
    status: Mapped[str] = mapped_column(String(10), default="open")
    closed_by: Mapped[Optional[str]] = mapped_column(String(100))
    closed_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    summary: Mapped[Optional[str]] = mapped_column(Text)  # JSON：锁定时的统计


class ZeitkontoMonth(Base):
    """固定工资员工每月的应工作时数 / 实际工时，以及已经记进 Zeitkonto 的部分（迟到工时据此补记差额）。"""
    __tablename__ = "zeitkonto_months"
    __table_args__ = (UniqueConstraint("employee_id", "period", name="uq_zeitkonto_month"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    employee_id: Mapped[int] = mapped_column(Integer, ForeignKey("employees.id"), nullable=False, index=True)
    period: Mapped[str] = mapped_column(String(7), nullable=False, index=True)
    soll: Mapped[float] = mapped_column(Float, default=0.0)
    absence_credit: Mapped[float] = mapped_column(Float, default=0.0)  # 带薪假 / 病假按应工作时数计
    ist_posted: Mapped[float] = mapped_column(Float, default=0.0)
    posted_delta: Mapped[float] = mapped_column(Float, default=0.0)
    updated_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow(), onupdate=lambda: datetime.utcnow())


class Customer(Base):
    __tablename__ = "customers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    address: Mapped[Optional[str]] = mapped_column(Text)            # 多行：街道 / 邮编 城市 / 国家
    country: Mapped[str] = mapped_column(String(2), default="DE")
    vat_id: Mapped[Optional[str]] = mapped_column(String(30))
    phone: Mapped[Optional[str]] = mapped_column(String(30))
    company_number: Mapped[Optional[str]] = mapped_column(String(80))
    legal_form: Mapped[Optional[str]] = mapped_column(String(80))
    registry_source: Mapped[Optional[str]] = mapped_column(String(80))
    email: Mapped[Optional[str]] = mapped_column(String(120))
    contact: Mapped[Optional[str]] = mapped_column(String(100))
    payment_days: Mapped[Optional[int]] = mapped_column(Integer)
    reverse_charge: Mapped[bool] = mapped_column(Boolean, default=False)  # 欧盟其他国家 B2B：§ 13b 反向征收
    buyer_reference: Mapped[Optional[str]] = mapped_column(String(100))   # XRechnung BT-10 / Leitweg-ID
    warehouse_codes: Mapped[Optional[str]] = mapped_column(String(200))   # 逗号分隔
    datev_account: Mapped[Optional[str]] = mapped_column(String(10))      # 债务人科目（Debitor）
    group_entity_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("legal_entities.id"), nullable=True)  # 本集团公司作为客户（内部结算）
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    notes: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())


class Invoice(Base):
    __tablename__ = "invoices"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    invoice_no: Mapped[Optional[str]] = mapped_column(String(30), unique=True, index=True)  # 开具时分配
    kind: Mapped[str] = mapped_column(String(10), default="invoice")  # invoice / storno
    document_type: Mapped[str] = mapped_column(String(30), default="service_invoice")  # invoice template, independent of tax treatment
    supply_type: Mapped[str] = mapped_column(String(20), default="service")  # service / goods; controls cross-border tax checks
    tax_treatment: Mapped[str] = mapped_column(String(30), default="domestic_standard")
    tax_explanation: Mapped[Optional[str]] = mapped_column(Text)
    delivery_country: Mapped[Optional[str]] = mapped_column(String(2))
    export_reference: Mapped[Optional[str]] = mapped_column(String(120))  # customs / delivery evidence reference
    purchase_order: Mapped[Optional[str]] = mapped_column(String(120))
    service_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    cancels_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("invoices.id"), nullable=True)
    entity_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("legal_entities.id"), nullable=True, index=True)  # 开票公司
    customer_id: Mapped[int] = mapped_column(Integer, ForeignKey("customers.id"), nullable=False, index=True)
    # 开具时的客户抬头快照（主数据之后修改不影响已开发票）
    customer_name: Mapped[str] = mapped_column(String(150), nullable=False)
    customer_address: Mapped[Optional[str]] = mapped_column(Text)
    customer_vat_id: Mapped[Optional[str]] = mapped_column(String(30))
    period_from: Mapped[date] = mapped_column(Date, nullable=False)
    period_to: Mapped[date] = mapped_column(Date, nullable=False)
    issue_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True, index=True)
    due_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    # [{description, qty, unit, unit_price, amount, source, warehouse}]
    lines: Mapped[Optional[str]] = mapped_column(Text)
    net: Mapped[float] = mapped_column(Float, default=0.0)
    vat_rate: Mapped[float] = mapped_column(Float, default=0.19)
    vat: Mapped[float] = mapped_column(Float, default=0.0)
    gross: Mapped[float] = mapped_column(Float, default=0.0)
    reverse_charge: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(20), default="draft", index=True)  # draft / issued / paid / cancelled
    paid_at: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    paid_amount: Mapped[float] = mapped_column(Float, default=0.0)
    file_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)  # 开具时的 PDF 存档（file_blobs）
    notes: Mapped[Optional[str]] = mapped_column(Text)        # 发票上显示的备注
    created_by: Mapped[Optional[str]] = mapped_column(String(100))
    issued_by: Mapped[Optional[str]] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
    updated_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow(), onupdate=lambda: datetime.utcnow())



class FinanceDocument(Base):
    """Internal accounting vouchers and payment receipts; kept separate from customer invoices."""
    __tablename__ = "finance_documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    document_no: Mapped[Optional[str]] = mapped_column(String(35), unique=True, index=True)
    entity_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("legal_entities.id"), nullable=True, index=True)
    doc_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    direction: Mapped[str] = mapped_column(String(16), default="payable")  # payable / receivable / internal
    party_name: Mapped[str] = mapped_column(String(150), nullable=False)
    party_address: Mapped[Optional[str]] = mapped_column(Text)
    party_country: Mapped[str] = mapped_column(String(2), default="DE")
    party_vat_id: Mapped[Optional[str]] = mapped_column(String(30))
    party_email: Mapped[Optional[str]] = mapped_column(String(120))
    employee_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("employees.id"), nullable=True, index=True)
    related_invoice_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("invoices.id"), nullable=True, index=True)
    # 更正凭证: the recorded voucher this one corrects (recorded vouchers are locked; a correction is a voucher of its own)
    corrects_document_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("finance_documents.id"), nullable=True, index=True)
    source_doc_no: Mapped[Optional[str]] = mapped_column(String(100))
    document_date: Mapped[date] = mapped_column(Date, nullable=False)
    service_from: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    service_to: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    due_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    paid_at: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    category: Mapped[Optional[str]] = mapped_column(String(80))
    payment_method: Mapped[Optional[str]] = mapped_column(String(30))
    tax_treatment: Mapped[str] = mapped_column(String(30), default="standard")
    lines: Mapped[Optional[str]] = mapped_column(Text)  # [{description, qty, unit, unit_price, vat_rate, amount, vat}]
    net: Mapped[float] = mapped_column(Float, default=0.0)
    vat: Mapped[float] = mapped_column(Float, default=0.0)
    gross: Mapped[float] = mapped_column(Float, default=0.0)
    notes: Mapped[Optional[str]] = mapped_column(Text)
    proof_explanation: Mapped[Optional[str]] = mapped_column(Text)
    attachment_ids: Mapped[Optional[str]] = mapped_column(Text)  # JSON list of file_blobs IDs
    file_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)  # generated voucher PDF
    status: Mapped[str] = mapped_column(String(20), default="draft", index=True)  # draft / recorded / paid / cancelled
    created_by: Mapped[Optional[str]] = mapped_column(String(100))
    recorded_by: Mapped[Optional[str]] = mapped_column(String(100))
    recorded_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
    updated_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow(), onupdate=lambda: datetime.utcnow())
