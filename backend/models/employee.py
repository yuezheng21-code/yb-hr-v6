from __future__ import annotations
from datetime import date, datetime
from typing import Optional
from sqlalchemy import String, Integer, Float, Boolean, Text, Date, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column
from backend.database import Base


class Employee(Base):
    __tablename__ = "employees"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    emp_no: Mapped[str] = mapped_column(String(20), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    phone: Mapped[Optional[str]] = mapped_column(String(30))
    email: Mapped[Optional[str]] = mapped_column(String(100))
    address: Mapped[Optional[str]] = mapped_column(String(300))
    shoe_size: Mapped[Optional[str]] = mapped_column(String(12))  # PPE 配发；如 EU 42
    # 工牌: random code printed as QR on the card (not the employee number, which is guessable);
    # a new card replaces the code, so a lost card stops working at once
    badge_code: Mapped[Optional[str]] = mapped_column(String(24), index=True)
    badge_issued_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    badge_seq: Mapped[Optional[int]] = mapped_column(Integer)  # how many cards this person has had
    # when the card stopped working because the employment ended (services/terminations): badge_code is cleared then,
    # so a later re-hire never brings an old card back to life
    badge_voided_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    nationality: Mapped[Optional[str]] = mapped_column(String(50))
    gender: Mapped[Optional[str]] = mapped_column(String(10))
    birth_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    id_type: Mapped[Optional[str]] = mapped_column(String(30))
    id_number: Mapped[Optional[str]] = mapped_column(String(50))
    source_type: Mapped[str] = mapped_column(String(10), nullable=False, default="own")
    supplier_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("suppliers.id"), nullable=True, index=True)
    biz_line: Mapped[str] = mapped_column(String(10), default="渊博")
    department: Mapped[Optional[str]] = mapped_column(String(50))
    # 组织层级 office / region / site set by HR; NULL = from the linked account's role (services/org.employee_tier)
    org_tier: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    primary_warehouse: Mapped[Optional[str]] = mapped_column(String(10))
    secondary_warehouses: Mapped[Optional[str]] = mapped_column(Text)  # JSON array
    position: Mapped[Optional[str]] = mapped_column(String(30))
    grade: Mapped[str] = mapped_column(String(5), default="P1")
    settlement_type: Mapped[str] = mapped_column(String(20), default="hourly")
    hourly_rate: Mapped[Optional[float]] = mapped_column(Float)
    # 薪资方式：hourly 按小时计薪（派遣/计时）；salary 固定月薪（工时只进 Zeitkonto）
    entity_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("legal_entities.id"), nullable=True, index=True)  # 雇主公司
    pay_type: Mapped[Optional[str]] = mapped_column(String(10), default="hourly")
    monthly_salary: Mapped[Optional[float]] = mapped_column(Float)
    weekly_hours: Mapped[Optional[float]] = mapped_column(Float)       # 合同周工时，默认 40
    workdays_per_week: Mapped[Optional[int]] = mapped_column(Integer)  # 默认 5（周一到周五）
    languages: Mapped[Optional[str]] = mapped_column(String(100))
    skills: Mapped[Optional[str]] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(20), default="active")
    join_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    leave_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    tax_id: Mapped[Optional[str]] = mapped_column(String(30))
    social_security_no: Mapped[Optional[str]] = mapped_column(String(30))
    iban: Mapped[Optional[str]] = mapped_column(String(40))
    datev_pnr: Mapped[Optional[str]] = mapped_column(String(10))  # DATEV 工资系统人员编号（LODAS PNR）
    health_insurance: Mapped[Optional[str]] = mapped_column(String(50))
    # F-29 personnel data kept for reference (not exported; DATEV gets them from the tax adviser / ELStAM). HR sees all of
    # them, finance the tax and bank part (routers/employees._FINANCE_EMPLOYEE_FIELDS); lists show identifiers masked.
    id_valid_until: Mapped[Optional[date]] = mapped_column(Date)              # 证件有效期至
    tax_class: Mapped[Optional[str]] = mapped_column(String(1))               # Steuerklasse 1–6
    tax_factor: Mapped[Optional[str]] = mapped_column(String(6))              # Faktor (only with class 4), e.g. 0.912
    child_allowances: Mapped[Optional[str]] = mapped_column(String(4))        # Kinderfreibeträge, steps of 0.5
    church_tax: Mapped[Optional[bool]] = mapped_column(Boolean)               # kirchensteuerpflichtig (no denomination stored)
    bic: Mapped[Optional[str]] = mapped_column(String(11))
    account_holder: Mapped[Optional[str]] = mapped_column(String(120))
    employment_kind: Mapped[Optional[str]] = mapped_column(String(10))        # main / secondary (Haupt- / Nebenbeschäftigung)
    sv_person_group: Mapped[Optional[str]] = mapped_column(String(3))         # Personengruppenschlüssel, e.g. 101
    severe_disability: Mapped[Optional[bool]] = mapped_column(Boolean)        # only for the additional leave (§ 208 SGB IX)
    permit_type: Mapped[Optional[str]] = mapped_column(String(20))            # see schemas.employee.PERMIT_TYPES
    permit_number: Mapped[Optional[str]] = mapped_column(String(40))
    permit_valid_until: Mapped[Optional[date]] = mapped_column(Date)
    permit_work_allowed: Mapped[Optional[str]] = mapped_column(String(10))    # yes / restricted / no
    permit_restriction: Mapped[Optional[str]] = mapped_column(String(300))    # Nebenbestimmung (e.g. only for employer X)
    whatsapp: Mapped[Optional[str]] = mapped_column(String(30))
    wechat: Mapped[Optional[str]] = mapped_column(String(50))
    # 替岗 (services/relief): the person said they take extra shifts at short notice — only then are they offered one.
    # Voluntary (§ 12 TzBfG); set by the worker on the phone or by HR / the site lead on their word. NULL = no.
    relief_available: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True, default=False)
    user_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("users.id"), nullable=True, unique=True)
    tax_mode: Mapped[Optional[str]] = mapped_column(String(50))   # 我方报税 / 供应商报税
    referrer_emp_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("employees.id"), nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
    updated_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow(), onupdate=lambda: datetime.utcnow())


class NumberCounter(Base):
    """The last number issued in a number series, one row per series (实施总计划 0.11): employee numbers YB-{year}-NNN
    are drawn from the row named by their prefix ("YB-2026-"), never from MAX(emp_no) — a string maximum stays at
    YB-2026-999 once YB-2026-1000 exists, and two people filed at once got the same number. The first draw of a series
    starts the row at the highest number already in use (numerically); see routers/employees._next_emp_no."""
    __tablename__ = "number_counters"

    name: Mapped[str] = mapped_column(String(40), primary_key=True)
    value: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow(), onupdate=lambda: datetime.utcnow())
