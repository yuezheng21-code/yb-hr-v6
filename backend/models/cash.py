"""
现金账（Kassenbuch）

CashBox    一个现金箱（公司保险柜、某个仓库的备用金）：保管人、DATEV 现金科目、期初余额
CashEntry  现金流水：只增不改（GoBD）。记错了用冲销（Storno）产生一笔反向流水，原记录保留并标记。
           每个现金箱连续编号；余额任何时刻不能为负。
CashCount  点钞 / 日结（Kassensturz）：清点金额与账面余额比较，差额必须写原因并自动记一笔差异；
           日结后当天及之前不能再补记。
工人预支（Vorschuss）是 category=advance 的现金支出；归还是 advance_return 的现金收入；
从工资扣回写在工资条的其他扣款里（带 advance 标记），三者合计就是未结清金额。
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from sqlalchemy import Date, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base


class CashBox(Base):
    __tablename__ = "cash_boxes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(20), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    warehouse_code: Mapped[Optional[str]] = mapped_column(String(20), index=True)
    entity_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("legal_entities.id"), nullable=True, index=True)
    custodian_username: Mapped[Optional[str]] = mapped_column(String(100), index=True)
    datev_account: Mapped[Optional[str]] = mapped_column(String(8))  # SKR03 1000 / SKR04 1600
    opening_balance: Mapped[float] = mapped_column(Float, default=0.0)
    opening_date: Mapped[date] = mapped_column(Date, nullable=False)
    max_balance: Mapped[Optional[float]] = mapped_column(Float)  # 超过提醒存银行
    status: Mapped[str] = mapped_column(String(10), default="active")  # active / closed
    created_by: Mapped[Optional[str]] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())


class CashEntry(Base):
    __tablename__ = "cash_entries"
    __table_args__ = (UniqueConstraint("box_id", "seq", name="uq_cash_entry_seq"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    box_id: Mapped[int] = mapped_column(Integer, ForeignKey("cash_boxes.id"), nullable=False, index=True)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    entry_no: Mapped[str] = mapped_column(String(40), unique=True, nullable=False)
    entry_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    direction: Mapped[str] = mapped_column(String(3), nullable=False)  # in / out
    amount: Mapped[float] = mapped_column(Float, nullable=False)  # always > 0
    category: Mapped[str] = mapped_column(String(30), nullable=False, index=True)
    description: Mapped[str] = mapped_column(String(300), nullable=False)
    counterparty: Mapped[Optional[str]] = mapped_column(String(150))
    employee_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("employees.id"), nullable=True, index=True)
    finance_document_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("finance_documents.id"), nullable=True, index=True)
    vat_rate: Mapped[float] = mapped_column(Float, default=0.0)
    receipt_file_ids: Mapped[Optional[str]] = mapped_column(Text)  # JSON list of file_blobs ids
    no_receipt_reason: Mapped[Optional[str]] = mapped_column(String(300))  # Eigenbeleg
    storno_of_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("cash_entries.id"), nullable=True)
    cancelled_by_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    storno_reason: Mapped[Optional[str]] = mapped_column(String(300))
    created_by: Mapped[Optional[str]] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())


class CashCount(Base):
    __tablename__ = "cash_counts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    box_id: Mapped[int] = mapped_column(Integer, ForeignKey("cash_boxes.id"), nullable=False, index=True)
    count_date: Mapped[date] = mapped_column(Date, nullable=False)
    book_balance: Mapped[float] = mapped_column(Float, nullable=False)
    counted: Mapped[float] = mapped_column(Float, nullable=False)
    difference: Mapped[float] = mapped_column(Float, default=0.0)
    denominations: Mapped[Optional[str]] = mapped_column(Text)  # {"50": 3, "0.5": 4}
    note: Mapped[Optional[str]] = mapped_column(String(300))
    difference_entry_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    counted_by: Mapped[Optional[str]] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
