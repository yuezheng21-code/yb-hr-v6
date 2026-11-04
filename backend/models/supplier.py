from __future__ import annotations
from datetime import date, datetime
from typing import Optional
from sqlalchemy import String, Integer, Text, Date
from sqlalchemy.orm import Mapped, mapped_column
from backend.database import Base

# 实施总计划 0.17 (a) / K25 / B§3.6: what the supplier is to us, as HR, the operations director and the lawyer classified it.
# None = not classified yet (its people clocking in raise a red alert, routers/clock._supplier_punch_alert).
SUPPLIER_RELATIONSHIPS = {
    "lent_to_us": "借给我们（派遣给我方：有许可、AÜV、点名书）",
    "subcontract": "分包（供应商自己指挥、按结果结算）",
    "non_compliant": "不合规（停止安排，按律师意见处理）",
}


class Supplier(Base):
    __tablename__ = "suppliers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(20), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    supplier_type: Mapped[Optional[str]] = mapped_column(String(30))
    biz_line: Mapped[Optional[str]] = mapped_column(String(10))
    contract_no: Mapped[Optional[str]] = mapped_column(String(50))
    contract_start: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    contract_end: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    settlement_cycle: Mapped[Optional[str]] = mapped_column(String(20), default="monthly")
    contact_person: Mapped[Optional[str]] = mapped_column(String(100))
    phone: Mapped[Optional[str]] = mapped_column(String(30))
    email: Mapped[Optional[str]] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(20), default="active")
    rating: Mapped[Optional[str]] = mapped_column(String(5))
    tax_handle: Mapped[Optional[str]] = mapped_column(String(50))  # 供应商自行报税 / 我方代报税
    relationship: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)  # SUPPLIER_RELATIONSHIPS key; None = 未分类
    notes: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
