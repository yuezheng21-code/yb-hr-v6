from __future__ import annotations
from datetime import date, datetime
from typing import Literal, Optional
from pydantic import BaseModel, field_validator


class SupplierBase(BaseModel):
    code: str
    name: str
    supplier_type: Optional[str] = None
    biz_line: Optional[str] = None
    contract_no: Optional[str] = None
    contract_start: Optional[date] = None
    contract_end: Optional[date] = None
    settlement_cycle: str = "monthly"
    contact_person: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    status: str = "active"
    rating: Optional[str] = None
    tax_handle: Optional[str] = None   # 供应商自行报税 / 我方代报税
    notes: Optional[str] = None
    # 实施总计划 0.17 (a): lent_to_us 借给我们 / subcontract 分包 / non_compliant 不合规; None = 未分类
    relationship: Optional[Literal["lent_to_us", "subcontract", "non_compliant"]] = None


class SupplierCreate(SupplierBase):
    pass


class SupplierUpdate(BaseModel):
    name: Optional[str] = None
    supplier_type: Optional[str] = None
    biz_line: Optional[str] = None
    contract_no: Optional[str] = None
    contract_start: Optional[date] = None
    contract_end: Optional[date] = None
    settlement_cycle: Optional[str] = None
    contact_person: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    status: Optional[str] = None
    rating: Optional[str] = None
    tax_handle: Optional[str] = None
    notes: Optional[str] = None
    relationship: Optional[Literal["lent_to_us", "subcontract", "non_compliant"]] = None


class SupplierOut(SupplierBase):
    id: int
    created_at: datetime

    @field_validator("settlement_cycle", mode="before")
    @classmethod
    def default_legacy_settlement_cycle(cls, value):
        # Legacy supplier rows may contain NULL despite the API default.
        return value or "monthly"

    model_config = {"from_attributes": True}
