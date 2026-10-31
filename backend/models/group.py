"""集团法人实体（Konzerngesellschaften）

一个集团、多家 GmbH，各自有不同的业务模式和法律边界：
  Yuan Bo GmbH        项目承揽（Werkvertrag）：按件 / 按柜对客户交付，由自己的组长指挥
  Rental 579 GmbH     派遣（AÜG，有派遣许可）和租车业务
  CDW Projekt GmbH    产品售后维修服务（Dienstvertrag），以后带双元制学徒
每家公司有自己的抬头、税号、银行账户、发票编号序列、DATEV 客户号。员工属于一家公司（雇主）；客户合同、发票、
财务凭证、现金箱也各归一家。员工被派到另一家公司的工作包上 = 集团内派遣（出借方要有派遣许可），按月结算。
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from sqlalchemy import Boolean, Date, Float, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base

ROLES = {
    "werkvertrag": "项目承揽（Werkvertrag）",
    "aueg": "派遣（AÜG）",
    "rental": "租车",
    "dienstvertrag": "服务合同（Dienstvertrag）",
    "ausbildung": "双元制学徒培训",
    "shared_services": "集团共享服务（行政 / 人事 / 财务 / IT）",
    "holding": "控股",
}


class LegalEntity(Base):
    __tablename__ = "legal_entities"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(20), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    short_name: Mapped[Optional[str]] = mapped_column(String(60))
    legal_form: Mapped[Optional[str]] = mapped_column(String(40), default="GmbH")
    roles: Mapped[Optional[str]] = mapped_column(Text)  # JSON list of ROLES keys
    address: Mapped[Optional[str]] = mapped_column(Text)
    register: Mapped[Optional[str]] = mapped_column(String(120))  # Amtsgericht … HRB …
    representative: Mapped[Optional[str]] = mapped_column(String(120))  # Geschäftsführer
    tax_number: Mapped[Optional[str]] = mapped_column(String(30))
    vat_id: Mapped[Optional[str]] = mapped_column(String(30))
    email: Mapped[Optional[str]] = mapped_column(String(120))
    phone: Mapped[Optional[str]] = mapped_column(String(40))
    bank: Mapped[Optional[str]] = mapped_column(String(120))
    iban: Mapped[Optional[str]] = mapped_column(String(40))
    bic: Mapped[Optional[str]] = mapped_column(String(20))
    invoice_prefix: Mapped[Optional[str]] = mapped_column(String(10))  # own consecutive series per GmbH
    datev_mandant_nr: Mapped[Optional[str]] = mapped_column(String(10))
    aueg_permit_no: Mapped[Optional[str]] = mapped_column(String(60))
    aueg_permit_until: Mapped[Optional[date]] = mapped_column(Date)  # None + permit_no = unbefristet
    aueg_permit_unlimited: Mapped[bool] = mapped_column(Boolean, default=False)
    shared_service_fee_monthly: Mapped[Optional[float]] = mapped_column(Float)  # paid to the shared-services company
    ihk_training_registered: Mapped[bool] = mapped_column(Boolean, default=False)
    gewerbesteuer_hebesatz: Mapped[Optional[int]] = mapped_column(Integer)  # % of the municipality of the seat
    status: Mapped[str] = mapped_column(String(10), default="active")
    notes: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
    updated_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow(), onupdate=lambda: datetime.utcnow())
