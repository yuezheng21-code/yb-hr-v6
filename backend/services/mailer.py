"""SMTP email delivery helpers."""
from __future__ import annotations

import os
import smtplib
from email.message import EmailMessage


def send_email(to_email: str | None, subject: str, body: str,
               attachments: list[tuple[str, bytes, str]] | None = None) -> None:
    """Send a plain-text e-mail; attachments are (filename, content, mime type)."""
    host = os.environ.get("SMTP_HOST", "").strip()
    sender = os.environ.get("SMTP_FROM", "").strip() or os.environ.get("SMTP_USER", "").strip()
    if not host or not sender or not to_email:
        raise RuntimeError("SMTP_HOST, SMTP_FROM, and a recipient email must be configured")
    port = int(os.environ.get("SMTP_PORT", "587"))
    username = os.environ.get("SMTP_USER", "").strip()
    password = os.environ.get("SMTP_PASSWORD", "")
    use_ssl = os.environ.get("SMTP_USE_SSL", "").strip().lower() in {"1", "true", "yes"}
    use_starttls = os.environ.get("SMTP_STARTTLS", "true").strip().lower() in {"1", "true", "yes"}
    if username and password and not (use_ssl or use_starttls):
        raise RuntimeError("SMTP authentication requires SSL or STARTTLS")
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = sender
    message["To"] = to_email
    message.set_content(body)
    for filename, content, mime in attachments or []:
        maintype, _, subtype = mime.partition("/")
        message.add_attachment(content, maintype=maintype, subtype=subtype or "octet-stream", filename=filename)
    smtp_cls = smtplib.SMTP_SSL if use_ssl else smtplib.SMTP
    with smtp_cls(host, port, timeout=20) as smtp:
        if use_starttls and not use_ssl:
            smtp.starttls()
        if username:
            smtp.login(username, password)
        smtp.send_message(message)


def send_password_reset_email(to_email: str | None, reset_url: str) -> None:
    send_email(
        to_email,
        "HR 系统管理员密码重置",
        "您好，\n\n"
        "我们收到了 HR 系统密码重置请求。请在 30 分钟内打开以下链接设置新密码：\n"
        f"{reset_url}\n\n"
        "如果这不是您发起的请求，请忽略此邮件。\n",
    )
