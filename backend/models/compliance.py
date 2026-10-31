"""外部顾问与合规义务

ExternalAdvisor      外部服务商：税务师、劳动法律师、外国人法律师、数据保护官、安全专员、企业医生、保险经纪、
                     工伤保险机构、GVP、举报渠道等。每一类可以有多家候选（筛选打分），其中一家是主责。
ComplianceObligation 必须项：法律依据、频率、负责部门、找哪一类顾问、要留存的凭证、官方文件去哪找、下次到期。
ComplianceEvent      必须项的处理记录（完成、沟通、凭证上传、改设置）：只增不改。
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from sqlalchemy import Boolean, Date, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base


class ExternalAdvisor(Base):
    __tablename__ = "external_advisors"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    category: Mapped[str] = mapped_column(String(30), nullable=False, index=True)
    firm: Mapped[str] = mapped_column(String(200), nullable=False)
    contact_person: Mapped[Optional[str]] = mapped_column(String(120))
    phone: Mapped[Optional[str]] = mapped_column(String(60))
    email: Mapped[Optional[str]] = mapped_column(String(160))
    address: Mapped[Optional[str]] = mapped_column(String(300))
    website: Mapped[Optional[str]] = mapped_column(String(200))
    languages: Mapped[Optional[str]] = mapped_column(String(100))  # 例如 de, zh, en
    status: Mapped[str] = mapped_column(String(16), default="candidate", index=True)  # candidate / quoted / contracted / ended
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    scope: Mapped[Optional[str]] = mapped_column(Text)        # 负责什么
    fee_note: Mapped[Optional[str]] = mapped_column(Text)     # 报价 / 计费方式
    contract_start: Mapped[Optional[date]] = mapped_column(Date)
    contract_end: Mapped[Optional[date]] = mapped_column(Date, index=True)
    notice_period: Mapped[Optional[str]] = mapped_column(String(100))
    screening: Mapped[Optional[str]] = mapped_column(Text)    # JSON: {question_key: {"answer": str, "score": 0-5}}
    score: Mapped[Optional[float]] = mapped_column()
    contract_file_ids: Mapped[Optional[str]] = mapped_column(Text)  # JSON list of file_blobs ids
    notes: Mapped[Optional[str]] = mapped_column(Text)
    created_by: Mapped[Optional[str]] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
    updated_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow(), onupdate=lambda: datetime.utcnow())


class ComplianceObligation(Base):
    __tablename__ = "compliance_obligations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, nullable=False)
    category: Mapped[str] = mapped_column(String(30), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    legal_basis: Mapped[Optional[str]] = mapped_column(String(300))
    frequency: Mapped[str] = mapped_column(String(16), nullable=False, default="yearly")
    owner_dept: Mapped[str] = mapped_column(String(10), nullable=False, default="admin")  # admin / hr / fin / ops
    advisor_category: Mapped[Optional[str]] = mapped_column(String(30))
    advisor_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("external_advisors.id"), nullable=True)
    applies_if: Mapped[Optional[str]] = mapped_column(String(300))   # 什么情况下才适用
    how_to: Mapped[Optional[str]] = mapped_column(Text)              # 怎么做
    evidence: Mapped[Optional[str]] = mapped_column(Text)            # 要留存哪些凭证
    sources: Mapped[Optional[str]] = mapped_column(Text)             # 官方文件 / 表格去哪找
    next_due: Mapped[Optional[date]] = mapped_column(Date, index=True)
    last_done: Mapped[Optional[date]] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(16), default="open", index=True)  # open / ok / na
    na_reason: Mapped[Optional[str]] = mapped_column(String(300))
    notes: Mapped[Optional[str]] = mapped_column(Text)
    updated_by: Mapped[Optional[str]] = mapped_column(String(100))
    updated_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow(), onupdate=lambda: datetime.utcnow())


class ComplianceEvent(Base):
    __tablename__ = "compliance_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    obligation_id: Mapped[int] = mapped_column(Integer, ForeignKey("compliance_obligations.id"), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # done / note / file / setup / ask
    event_date: Mapped[date] = mapped_column(Date, nullable=False)
    note: Mapped[Optional[str]] = mapped_column(Text)
    file_ids: Mapped[Optional[str]] = mapped_column(Text)  # JSON list
    workflow_request_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_by: Mapped[str] = mapped_column(String(100), nullable=False)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.utcnow())
