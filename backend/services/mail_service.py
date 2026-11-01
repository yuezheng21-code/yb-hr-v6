"""Sending e-mail from a department mailbox and recording it; postal letters through a provider.

· Passwords are stored encrypted (Fernet, key derived from the server secret like the WMS link key) and never returned.
· Sending is synchronous SMTP (the user waits a second and sees the result); every attempt is recorded in the outbox.
· Postal providers: `manual` works today (print, post or hand over, record tracking number and proof). The hybrid-mail
  adapters (E-POST Business, LetterXpress, Binect) are declared with their configuration keys but refuse to send until
  credentials and the vendor's API contract are in place — honest, not a fake "sent"."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import smtplib
from datetime import datetime
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.orm import Session

import backend.config as cfg
from backend.models.mail import LETTER_KINDS, MailAccount, OutboundMail, PostalLetter, PROVIDERS

# documents that German law wants on paper with a wet signature — never through hybrid mail
WET_SIGNATURE_CODES = ("KUENDIGUNG", "AUFHEBUNG", "BEFRISTUNG", "AV_", "RAHMEN_", "EINSATZ_")


def _fernet() -> Fernet:
    seed = os.environ.get("MAIL_KEY") or os.environ.get("SECRET_KEY") or cfg.JWT_SECRET
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(("mail:" + seed).encode()).digest()))


def encrypt(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode()


def decrypt(value: Optional[str]) -> str:
    if not value:
        return ""
    try:
        return _fernet().decrypt(value.encode()).decode()
    except InvalidToken:
        return ""


def account_dict(a: MailAccount) -> dict:
    return {"id": a.id, "name": a.name, "address": a.address, "display_name": a.display_name, "owner_dept": a.owner_dept,
            "smtp_host": a.smtp_host, "smtp_port": a.smtp_port, "smtp_security": a.smtp_security, "username": a.username,
            "has_password": bool(a.password_enc), "imap_host": a.imap_host, "imap_port": a.imap_port, "signature": a.signature,
            "reply_to": a.reply_to, "is_default": a.is_default, "active": a.active, "last_test_at": a.last_test_at, "last_error": a.last_error}


def build_message(a: MailAccount, to: list[str], cc: list[str], bcc: list[str], subject: str, body: str,
                  attachments: list[tuple[str, bytes, str]]) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr((a.display_name or a.name, a.address))
    msg["To"] = ", ".join(to)
    if cc:
        msg["Cc"] = ", ".join(cc)
    if a.reply_to:
        msg["Reply-To"] = a.reply_to
    msg["Message-ID"] = make_msgid(domain=a.address.split("@")[-1])
    text = body + (f"\n\n--\n{a.signature}" if a.signature else "")
    msg.set_content(text)
    for filename, content, mime in attachments:
        maintype, _, subtype = (mime or "application/octet-stream").partition("/")
        msg.add_attachment(content, maintype=maintype, subtype=subtype or "octet-stream", filename=filename)
    return msg


def smtp_send(a: MailAccount, msg: EmailMessage, recipients: list[str]) -> None:
    """Deliver through the account's SMTP server. Raises on any failure (caller records it)."""
    password = decrypt(a.password_enc)
    if a.username and not password:
        raise RuntimeError("邮箱密码没有保存或无法解密，请在邮箱账号里重新填写")
    if a.username and a.smtp_security == "none":
        raise RuntimeError("有密码的邮箱必须用 SSL 或 STARTTLS")
    smtp_cls = smtplib.SMTP_SSL if a.smtp_security == "ssl" else smtplib.SMTP
    with smtp_cls(a.smtp_host, int(a.smtp_port or (465 if a.smtp_security == "ssl" else 587)), timeout=25) as smtp:
        if a.smtp_security == "starttls":
            smtp.starttls()
        if a.username:
            smtp.login(a.username, password)
        smtp.send_message(msg, from_addr=a.address, to_addrs=recipients)


def test_account(a: MailAccount) -> None:
    password = decrypt(a.password_enc)
    smtp_cls = smtplib.SMTP_SSL if a.smtp_security == "ssl" else smtplib.SMTP
    with smtp_cls(a.smtp_host, int(a.smtp_port or 587), timeout=20) as smtp:
        if a.smtp_security == "starttls":
            smtp.starttls()
        if a.username:
            smtp.login(a.username, password)
        smtp.noop()


def send_mail(db: Session, account: MailAccount, user, *, to: list[str], cc: list[str], bcc: list[str], subject: str, body: str,
              attachments: list[tuple[str, bytes, str]], attachment_meta: list[dict], related_type: Optional[str] = None,
              related_id: Optional[int] = None, related_label: Optional[str] = None) -> OutboundMail:
    row = OutboundMail(account_id=account.id, from_address=account.address, to=", ".join(to), cc=", ".join(cc) or None,
                       bcc=", ".join(bcc) or None, subject=subject, body=body, attachments_json=json.dumps(attachment_meta, ensure_ascii=False),
                       related_type=related_type, related_id=related_id, related_label=related_label, sent_by=user.username,
                       sent_by_display=user.display_name)
    db.add(row)
    db.flush()
    msg = build_message(account, to, cc, bcc, subject, body, attachments)
    try:
        smtp_send(account, msg, to + cc + bcc)
        row.status, row.sent_at, row.message_id = "sent", datetime.utcnow(), msg["Message-ID"]
        account.last_error = None
    except Exception as exc:  # recorded, shown to the user, never swallowed
        row.status, row.error = "failed", f"{type(exc).__name__}: {exc}"[:1000]
        account.last_error = row.error
    return row


# ── postal letters ─────────────────────────────────────────────────────────
class ProviderNotReady(RuntimeError):
    pass


def provider_status(provider: str) -> dict:
    """What the provider can do right now. Hybrid-mail providers need an account + the vendor API contract."""
    if provider == "manual":
        return {"provider": provider, "label": PROVIDERS[provider], "ready": True, "needs": []}
    env = {"epost": ["EPOST_CLIENT_ID", "EPOST_CLIENT_SECRET"], "letterxpress": ["LETTERXPRESS_USER", "LETTERXPRESS_APIKEY"],
           "binect": ["BINECT_USER", "BINECT_APIKEY"]}.get(provider, [])
    missing = [k for k in env if not os.environ.get(k)]
    return {"provider": provider, "label": PROVIDERS.get(provider, provider), "ready": False,
            "needs": missing or ["厂商 API 对接（见设计文档 第四节）"]}


def letter_dict(l: PostalLetter) -> dict:
    return {"id": l.id, "letter_no": l.letter_no, "recipient_name": l.recipient_name, "recipient_address": l.recipient_address, "country": l.country,
            "subject": l.subject, "kind": l.kind, "kind_label": LETTER_KINDS.get(l.kind, l.kind), "provider": l.provider, "status": l.status,
            "file_id": l.file_id, "proof_file_id": l.proof_file_id, "tracking_no": l.tracking_no, "provider_ref": l.provider_ref,
            "cost_cents": l.cost_cents, "requires_wet_signature": l.requires_wet_signature, "related_type": l.related_type,
            "related_id": l.related_id, "related_label": l.related_label, "notes": l.notes, "created_by": l.created_by,
            "created_at": l.created_at, "sent_at": l.sent_at, "delivered_at": l.delivered_at}


def dispatch_letter(letter: PostalLetter) -> None:
    """Hand the letter to its provider. `manual` just marks it handed over (the user posts it and records the number);
    hybrid providers raise until they are configured and wired to the vendor API."""
    if letter.requires_wet_signature and letter.provider != "manual":
        raise ProviderNotReady("这类文书（解约、合同原件）需要亲笔签名原件，不能走混合信：请打印签字后挂号信或专人送达，在这里登记单号和回执")
    st = provider_status(letter.provider)
    if not st["ready"]:
        raise ProviderNotReady(f"{st['label']} 还没有接入：缺 {', '.join(st['needs'])}。先用「自己寄」登记。")
    letter.status, letter.sent_at = "handed_over", datetime.utcnow()
