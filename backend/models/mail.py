"""邮件与信函：department mailboxes the system sends from (finance@, admin@, ops@ …), the outbox that records every
e-mail sent from the system against the record it belongs to, and postal letters (plain, Einschreiben) with the
provider that carried them, the tracking number and the proof of delivery."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base

DEPTS = {"fin": "财务", "admin": "行政", "ops": "运营", "hr": "人事", "all": "公共"}
LETTER_KINDS = {"standard": "普通信", "prio": "优先信（Prio）", "einschreiben_einwurf": "挂号信 · 投递证明（Einschreiben Einwurf）",
                "einschreiben_rueckschein": "挂号信 · 回执（Einschreiben Rückschein）", "einschreiben_eigenhaendig": "挂号信 · 本人签收（Eigenhändig）",
                "bote": "专人送达（Bote，带送达记录）"}
LETTER_STATUSES = {"draft": "草稿", "handed_over": "已交寄 / 已交厂商", "sent": "在途", "delivered": "已送达", "returned": "退回", "failed": "失败"}
PROVIDERS = {"manual": "自己寄（打印 → 邮局 / 专人），这里登记单号和回执", "epost": "Deutsche Post E-POST Business（混合信，待对接）",
             "letterxpress": "LetterXpress（混合信，待对接）", "binect": "Binect（Deutsche Post 合作方，待对接）"}


class MailAccount(Base):
    __tablename__ = "mail_accounts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False)             # 财务邮箱
    address: Mapped[str] = mapped_column(String(254), nullable=False, unique=True)
    display_name: Mapped[Optional[str]] = mapped_column(String(120))         # "Yuan Bo GmbH Buchhaltung"
    owner_dept: Mapped[str] = mapped_column(String(10), default="all")        # fin / admin / ops / hr / all
    smtp_host: Mapped[str] = mapped_column(String(200), nullable=False)
    smtp_port: Mapped[int] = mapped_column(Integer, default=587)
    smtp_security: Mapped[str] = mapped_column(String(10), default="starttls")  # starttls / ssl / none
    username: Mapped[Optional[str]] = mapped_column(String(254))
    password_enc: Mapped[Optional[str]] = mapped_column(Text)                  # Fernet, key derived from the server secret
    imap_host: Mapped[Optional[str]] = mapped_column(String(200))              # read the mailbox (IMAP, read-only)
    imap_port: Mapped[Optional[int]] = mapped_column(Integer)
    imap_security: Mapped[str] = mapped_column(String(10), default="ssl")      # ssl / starttls / none
    imap_enabled: Mapped[bool] = mapped_column(Boolean, default=False)         # the background sync reads this mailbox
    imap_last_uid: Mapped[Optional[int]] = mapped_column(Integer)              # highest IMAP UID already stored
    imap_uidvalidity: Mapped[Optional[int]] = mapped_column(Integer)           # UIDVALIDITY imap_last_uid belongs to; changes → re-scan
    imap_last_sync_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    imap_last_error: Mapped[Optional[str]] = mapped_column(Text)
    signature: Mapped[Optional[str]] = mapped_column(Text)
    reply_to: Mapped[Optional[str]] = mapped_column(String(254))
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    last_test_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    last_error: Mapped[Optional[str]] = mapped_column(Text)
    created_by: Mapped[Optional[str]] = mapped_column(String(50))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.utcnow())


class InboundMail(Base):
    """One mail read from a department mailbox (read-only IMAP sync). The mailbox keeps the original; this row carries
    the headers, the plain text, the attachments saved as FileBlob, the record it was linked to and what was made of it."""
    __tablename__ = "inbound_mails"
    __table_args__ = (UniqueConstraint("account_id", "message_id", name="uq_inbound_mail_account_message"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("mail_accounts.id", ondelete="CASCADE"), nullable=False, index=True)
    uid: Mapped[Optional[int]] = mapped_column(Integer)                        # IMAP UID in that mailbox
    message_id: Mapped[str] = mapped_column(String(300), nullable=False)
    from_address: Mapped[Optional[str]] = mapped_column(String(254), index=True)
    from_name: Mapped[Optional[str]] = mapped_column(String(200))
    to: Mapped[Optional[str]] = mapped_column(Text)
    cc: Mapped[Optional[str]] = mapped_column(Text)
    subject: Mapped[Optional[str]] = mapped_column(String(300))
    sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime, index=True)
    text: Mapped[Optional[str]] = mapped_column(Text)                          # plain text, ≤ 50 000 chars (html stripped)
    has_attachments: Mapped[bool] = mapped_column(Boolean, default=False)
    attachments_json: Mapped[Optional[str]] = mapped_column(Text)              # [{file_id, filename, size, content_type}]
    related_type: Mapped[Optional[str]] = mapped_column(String(30), index=True)  # customer / employee / supplier / invoice / ticket / letter
    related_id: Mapped[Optional[int]] = mapped_column(Integer, index=True)
    related_label: Mapped[Optional[str]] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(10), default="new", index=True)   # new / read / archived
    ticket_id: Mapped[Optional[int]] = mapped_column(Integer)
    request_id: Mapped[Optional[int]] = mapped_column(Integer)                 # admin workflow request
    finance_document_id: Mapped[Optional[int]] = mapped_column(Integer)        # 费用与票据 draft made from the attachments
    received_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.utcnow(), index=True)


class OutboundMail(Base):
    __tablename__ = "outbound_mails"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[Optional[int]] = mapped_column(ForeignKey("mail_accounts.id", ondelete="SET NULL"), index=True)
    from_address: Mapped[str] = mapped_column(String(254), nullable=False)
    to: Mapped[str] = mapped_column(Text, nullable=False)                       # comma separated
    cc: Mapped[Optional[str]] = mapped_column(Text)
    bcc: Mapped[Optional[str]] = mapped_column(Text)
    subject: Mapped[str] = mapped_column(String(300), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    attachments_json: Mapped[Optional[str]] = mapped_column(Text)              # [{file_id, filename, source}]
    related_type: Mapped[Optional[str]] = mapped_column(String(30), index=True)  # customer / employee / invoice / ticket / letter / supplier
    related_id: Mapped[Optional[int]] = mapped_column(Integer, index=True)
    related_label: Mapped[Optional[str]] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(10), default="queued", index=True)   # queued / sent / failed
    error: Mapped[Optional[str]] = mapped_column(Text)
    message_id: Mapped[Optional[str]] = mapped_column(String(300))
    sent_by: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    sent_by_display: Mapped[Optional[str]] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.utcnow(), index=True)
    sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime)


class PostalLetter(Base):
    __tablename__ = "postal_letters"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    letter_no: Mapped[str] = mapped_column(String(30), unique=True, nullable=False, index=True)
    recipient_name: Mapped[str] = mapped_column(String(200), nullable=False)
    recipient_address: Mapped[str] = mapped_column(Text, nullable=False)        # multi-line, last line country when abroad
    country: Mapped[str] = mapped_column(String(2), default="DE")
    subject: Mapped[str] = mapped_column(String(300), nullable=False)
    kind: Mapped[str] = mapped_column(String(30), default="einschreiben_einwurf")
    provider: Mapped[str] = mapped_column(String(20), default="manual")
    status: Mapped[str] = mapped_column(String(20), default="draft", index=True)
    file_id: Mapped[Optional[int]] = mapped_column(ForeignKey("file_blobs.id", ondelete="SET NULL"))     # the PDF
    proof_file_id: Mapped[Optional[int]] = mapped_column(ForeignKey("file_blobs.id", ondelete="SET NULL"))  # receipt / Einlieferungsbeleg / Rückschein
    tracking_no: Mapped[Optional[str]] = mapped_column(String(60))
    provider_ref: Mapped[Optional[str]] = mapped_column(String(100))
    cost_cents: Mapped[Optional[int]] = mapped_column(Integer)
    requires_wet_signature: Mapped[bool] = mapped_column(Boolean, default=False)  # § 623 BGB etc.: original only, no hybrid mail
    related_type: Mapped[Optional[str]] = mapped_column(String(30), index=True)
    related_id: Mapped[Optional[int]] = mapped_column(Integer, index=True)
    related_label: Mapped[Optional[str]] = mapped_column(String(200))
    notes: Mapped[Optional[str]] = mapped_column(Text)
    created_by: Mapped[str] = mapped_column(String(50), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.utcnow(), index=True)
    sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    delivered_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
