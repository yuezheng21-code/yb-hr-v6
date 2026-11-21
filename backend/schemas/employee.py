from __future__ import annotations
import re
from datetime import date, datetime
from typing import Optional
from pydantic import BaseModel, field_validator

# F-29 personnel data kept for reference (not exported). Allowed values; an empty string from a form means "not given".
PERMIT_TYPES = ("not_required", "residence_permit", "blue_card", "settlement_permit", "visa", "fiktion", "toleration", "other")
PERMIT_WORK = ("yes", "restricted", "no")
EMPLOYMENT_KINDS = ("main", "secondary")


class PersonnelData(BaseModel):
    """Fields of the personnel file (人事档案 › 个人信息) beyond the roster card, with their checks."""
    id_valid_until: Optional[date] = None
    tax_class: Optional[str] = None
    tax_factor: Optional[str] = None
    child_allowances: Optional[str] = None
    church_tax: Optional[bool] = None
    bic: Optional[str] = None
    account_holder: Optional[str] = None
    employment_kind: Optional[str] = None
    sv_person_group: Optional[str] = None
    severe_disability: Optional[bool] = None
    permit_type: Optional[str] = None
    permit_number: Optional[str] = None
    permit_valid_until: Optional[date] = None
    permit_work_allowed: Optional[str] = None
    permit_restriction: Optional[str] = None

    @field_validator("tax_class", "tax_factor", "child_allowances", "bic", "account_holder", "employment_kind", "sv_person_group",
                     "permit_type", "permit_number", "permit_work_allowed", "permit_restriction", mode="before")
    @classmethod
    def _blank_is_none(cls, value):
        if isinstance(value, str):
            value = value.strip()
            return value or None
        return value

    @field_validator("tax_class")
    @classmethod
    def _tax_class(cls, value):
        if value is not None and value not in {"1", "2", "3", "4", "5", "6"}:
            raise ValueError("税级只能是 1 到 6")
        return value

    @field_validator("tax_factor")
    @classmethod
    def _tax_factor(cls, value):
        if value is None:
            return value
        value = value.replace(",", ".")
        if not re.fullmatch(r"0\.\d{3}", value) or value == "0.000":
            raise ValueError("系数（Faktor）写成 0.xxx，例如 0.912")
        return value

    @field_validator("child_allowances")
    @classmethod
    def _children(cls, value):
        if value is None:
            return value
        try:
            number = float(value.replace(",", "."))
        except ValueError:
            raise ValueError("子女免税额写数字，按 0.5 递增，例如 0、0.5、1、1.5") from None
        if number < 0 or number > 20 or (number * 2) != int(number * 2):
            raise ValueError("子女免税额写数字，按 0.5 递增，例如 0、0.5、1、1.5")
        return f"{number:g}"

    @field_validator("bic")
    @classmethod
    def _bic(cls, value):
        if value is None:
            return value
        value = value.replace(" ", "").upper()
        if not re.fullmatch(r"[A-Z]{6}[A-Z0-9]{2}([A-Z0-9]{3})?", value):
            raise ValueError("BIC 是 8 或 11 位字母数字，例如 COBADEFFXXX")
        return value

    @field_validator("employment_kind")
    @classmethod
    def _kind(cls, value):
        if value is not None and value not in EMPLOYMENT_KINDS:
            raise ValueError("主业 / 副业只能选 main 或 secondary")
        return value

    @field_validator("sv_person_group")
    @classmethod
    def _group(cls, value):
        if value is not None and not re.fullmatch(r"\d{3}", value):
            raise ValueError("人员组代码是 3 位数字，例如 101")
        return value

    @field_validator("permit_type")
    @classmethod
    def _permit_type(cls, value):
        if value is not None and value not in PERMIT_TYPES:
            raise ValueError("许可类型不在列表里")
        return value

    @field_validator("permit_work_allowed")
    @classmethod
    def _permit_work(cls, value):
        if value is not None and value not in PERMIT_WORK:
            raise ValueError("是否允许工作只能选 yes / restricted / no")
        return value


class EmployeeBase(PersonnelData):
    name: str
    phone: Optional[str] = None
    email: Optional[str] = None
    address: Optional[str] = None
    shoe_size: Optional[str] = None
    nationality: Optional[str] = None
    gender: Optional[str] = None
    birth_date: Optional[date] = None
    id_type: Optional[str] = None
    id_number: Optional[str] = None
    source_type: str = "own"
    supplier_id: Optional[int] = None
    biz_line: str = "渊博"
    department: Optional[str] = None
    org_tier: Optional[str] = None   # 组织层级 office / region / site; empty = from the account's role (services/org.py)
    primary_warehouse: Optional[str] = None
    secondary_warehouses: Optional[str] = None
    position: Optional[str] = None
    grade: str = "P1"
    settlement_type: str = "hourly"
    hourly_rate: Optional[float] = None
    languages: Optional[str] = None
    skills: Optional[str] = None
    status: str = "active"
    join_date: Optional[date] = None
    leave_date: Optional[date] = None
    health_insurance: Optional[str] = None
    whatsapp: Optional[str] = None
    wechat: Optional[str] = None
    referrer_emp_id: Optional[int] = None
    tax_mode: Optional[str] = None   # 我方报税 / 供应商报税
    notes: Optional[str] = None


class EmployeeCreate(EmployeeBase):
    account_username: Optional[str] = None
    account_password: Optional[str] = None
    account_lang: Optional[str] = None      # the language the account reads and gets its messages in


class EmployeeUpdate(PersonnelData):
    name: Optional[str] = None
    # the personnel file saves these too (they were dropped silently before F-29)
    id_type: Optional[str] = None
    id_number: Optional[str] = None
    health_insurance: Optional[str] = None
    whatsapp: Optional[str] = None
    wechat: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    address: Optional[str] = None
    shoe_size: Optional[str] = None
    nationality: Optional[str] = None
    gender: Optional[str] = None
    birth_date: Optional[date] = None
    source_type: Optional[str] = None
    supplier_id: Optional[int] = None
    biz_line: Optional[str] = None
    department: Optional[str] = None
    org_tier: Optional[str] = None
    primary_warehouse: Optional[str] = None
    position: Optional[str] = None
    grade: Optional[str] = None
    settlement_type: Optional[str] = None
    hourly_rate: Optional[float] = None
    status: Optional[str] = None
    join_date: Optional[date] = None
    leave_date: Optional[date] = None
    notes: Optional[str] = None
    tax_id: Optional[str] = None
    social_security_no: Optional[str] = None
    iban: Optional[str] = None
    datev_pnr: Optional[str] = None
    tax_mode: Optional[str] = None
    account_username: Optional[str] = None
    account_password: Optional[str] = None
    account_lang: Optional[str] = None


class EmployeeOut(EmployeeBase):
    id: int
    emp_no: str
    created_at: datetime
    updated_at: datetime
    tax_id: Optional[str] = None
    social_security_no: Optional[str] = None
    iban: Optional[str] = None
    datev_pnr: Optional[str] = None
    org_tier_effective: Optional[str] = None   # 组织层级 as used (HR's setting, else from the account's role)
    org_unit: Optional[str] = None             # 办公室: the department; 片区: the region(s); 现场: the home warehouse

    model_config = {"from_attributes": True}
