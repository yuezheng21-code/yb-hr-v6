"""Reading the department mailboxes (finance@, admin@, ops@, hr@) over IMAP — read-only.

· The mailbox stays the source of truth: we SELECT it read-only (EXAMINE), fetch with BODY.PEEK[] so nothing is
  marked as seen, and never delete or move anything. Outlook / the web mail keep working as before.
· Every mail becomes one InboundMail row: decoded headers, the plain text (html stripped when there is no text
  part), attachments saved as FileBlob when the type is allowed, and an automatic link to the customer / supplier /
  employee whose e-mail address matches the sender.
· sync_account never raises: the reason is written to MailAccount.imap_last_error and returned, so the admin sees
  "password wrong" or "host not found" on the account instead of a silent failure.
· A background loop syncs every enabled account every MAIL_SYNC_MINUTES (default 10); the 同步 button runs the same
  function right away."""
from __future__ import annotations

import email
import email.policy
import html as html_lib
import imaplib
import json
import os
import re
import socket
import ssl
import threading
import time
from datetime import datetime, timedelta, timezone
from email.header import decode_header, make_header
from email.utils import getaddresses, parseaddr, parsedate_to_datetime
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.models.mail import InboundMail, MailAccount
from backend.services import file_store
from backend.services.mail_service import decrypt

MAX_TEXT = 50_000
MAX_ATTACHMENT = 15 * 1024 * 1024
FIRST_SYNC_DAYS = 30
IMAP_TIMEOUT = 30
_IMAP_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_STARTED = False


# ── connection ───────────────────────────────────────────────────────────────
def _readable(exc: Exception) -> str:
    """One line the admin can act on, in the words of the settings form."""
    text = str(exc).strip() or type(exc).__name__
    if isinstance(exc, imaplib.IMAP4.error):
        low = text.lower()
        if "auth" in low or "login" in low or "credential" in low or "password" in low:
            return f"IMAP 登录失败（用户名或密码不对，Microsoft 365 / Google 需要应用密码）：{text}"
        return f"IMAP 服务器拒绝：{text}"
    if isinstance(exc, socket.gaierror):
        return f"找不到 IMAP 主机（检查「IMAP 主机」拼写）：{text}"
    if isinstance(exc, ConnectionRefusedError):
        return f"IMAP 端口拒绝连接（检查端口和加密方式：SSL 993 / STARTTLS 143）：{text}"
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return "连接 IMAP 超时（主机、端口或防火墙）"
    if isinstance(exc, ssl.SSLError):
        return f"IMAP 加密握手失败（SSL 用 993，STARTTLS 用 143）：{text}"
    return f"{type(exc).__name__}: {text}"[:500]


def _connect(a: MailAccount) -> imaplib.IMAP4:
    if not a.imap_host:
        raise RuntimeError("这个邮箱还没有填 IMAP 主机")
    security = (a.imap_security or "ssl").lower()
    if security == "ssl":
        # explicit default context: imaplib's own fallback does not verify the server certificate (CERT_NONE),
        # which would hand the mailbox password to anyone sitting between us and the IMAP host
        conn = imaplib.IMAP4_SSL(a.imap_host, int(a.imap_port or 993), ssl_context=ssl.create_default_context(), timeout=IMAP_TIMEOUT)
    else:
        conn = imaplib.IMAP4(a.imap_host, int(a.imap_port or 143), timeout=IMAP_TIMEOUT)
        if security == "starttls":
            conn.starttls(ssl.create_default_context())
    return conn


def _login(a: MailAccount) -> imaplib.IMAP4:
    password = decrypt(a.password_enc)
    if not password:
        raise RuntimeError("邮箱密码没有保存或无法解密，请在邮箱账号里重新填写")
    if (a.imap_security or "ssl").lower() == "none":
        raise RuntimeError("收信必须用 SSL 或 STARTTLS（密码不能明文走网络）")
    conn = _connect(a)
    conn.login(a.username or a.address, password)
    return conn


def test_imap(a: MailAccount) -> dict:
    """Connect, log in, open INBOX read-only, count the mails. Raises with a readable reason."""
    try:
        conn = _login(a)
        try:
            typ, data = conn.select("INBOX", readonly=True)
            if typ != "OK":
                raise RuntimeError(f"打不开 INBOX：{data}")
            count = int(data[0]) if data and str(data[0] or b"0", "ascii", "ignore").strip().isdigit() else None
        finally:
            try:
                conn.logout()
            except Exception:
                pass
        return {"ok": True, "messages": count}
    except Exception as exc:
        raise RuntimeError(_readable(exc)) from exc


# ── parsing ──────────────────────────────────────────────────────────────────
def _decode_header(value) -> str:
    if value is None:
        return ""
    try:
        text = str(value)
        if "=?" in text:  # still encoded (a policy fallback left it raw)
            text = str(make_header(decode_header(text)))
    except Exception:
        text = str(value)
    return re.sub(r"[\r\n\t]+", " ", text).strip()


def _addresses(msg, header: str) -> str:
    try:
        pairs = getaddresses([_decode_header(v) for v in msg.get_all(header, [])])
    except Exception:
        return _decode_header(msg.get(header))
    return ", ".join(f"{n} <{a}>" if n else a for n, a in pairs if a or n)


def _sender(msg) -> tuple[str, str]:
    name, addr = parseaddr(_decode_header(msg.get("From")))
    return (name or "")[:200], (addr or "").strip().lower()[:254]


def _sent_at(msg) -> Optional[datetime]:
    raw = msg.get("Date")
    if not raw:
        return None
    try:
        dt = parsedate_to_datetime(str(raw))
    except Exception:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


MAX_HTML = 1_000_000  # html longer than this is cut before stripping (the text is cut to MAX_TEXT anyway)
_BLOCK_OPEN = re.compile(r"<(script|style|head)\b", re.I)
_BLOCK_CLOSE = {t: re.compile(rf"</{t}\s*>", re.I) for t in ("script", "style", "head")}
_BODY_OPEN = re.compile(r"<body\b", re.I)
_TAG_BR = re.compile(r"<\s*(br|/p|/div|/tr|/li|/h[1-6]|/table)\s*/?>", re.I)
_TAG = re.compile(r"<[^<>]*>")  # cannot run past the next "<": linear on "<<<<…" where "<[^>]+>" was quadratic


def _strip_blocks(s: str) -> str:
    """Drop <script>…</script>, <style>…</style> and <head>…</head> in one left-to-right pass.

    A lazy regex (`<(script|style|head)\\b.*?</\\1>`) re-scans to the end of the mail for every unclosed opener and
    stalls the sync thread (and, with the GIL, the whole process) for minutes on a crafted mail. Here every search
    starts where the last one stopped. An unclosed <script> / <style> swallows the rest, as a browser would; an
    unclosed <head> ends at <body>."""
    out, pos = [], 0
    while True:
        m = _BLOCK_OPEN.search(s, pos)
        if m is None:
            out.append(s[pos:])
            break
        out.append(s[pos:m.start()])
        out.append(" ")
        tag = m.group(1).lower()
        end = _BLOCK_CLOSE[tag].search(s, m.end())
        if end is not None:
            pos = end.end()
            continue
        body = _BODY_OPEN.search(s, m.end()) if tag == "head" else None
        if body is None:
            break
        pos = body.start()
    return "".join(out)


def html_to_text(src: str) -> str:
    """Rough html → text: drop scripts / styles, keep line breaks at block ends, unescape entities."""
    s = _strip_blocks((src or "")[:MAX_HTML])
    s = _TAG_BR.sub("\n", s)
    s = _TAG.sub(" ", s)
    s = html_lib.unescape(s)
    s = re.sub(r"[ \t\xa0]+", " ", s)
    s = re.sub(r" *\n *", "\n", s)
    return re.sub(r"\n{3,}", "\n\n", s).strip()


def _part_text(part) -> str:
    try:
        return part.get_content()
    except Exception:
        payload = part.get_payload(decode=True) or b""
        charset = part.get_content_charset() or "utf-8"
        try:
            return payload.decode(charset, errors="replace")
        except LookupError:
            return payload.decode("utf-8", errors="replace")


def body_text(msg) -> str:
    """text/plain if there is one, else text/html stripped of tags; cut to MAX_TEXT."""
    text = ""
    try:
        part = msg.get_body(preferencelist=("plain", "html"))
    except Exception:
        part = None
    if part is not None:
        text = _part_text(part)
        if part.get_content_type() == "text/html":
            text = html_to_text(text)
    elif not msg.is_multipart() and msg.get_content_maintype() == "text":
        text = _part_text(msg)
        if msg.get_content_subtype() == "html":
            text = html_to_text(text)
    return text.replace("\r\n", "\n").strip()[:MAX_TEXT]


def _attachments(db: Session, msg, owner: str) -> list[dict]:
    """Save the attachments the file store accepts; note the others with file_id null (and why)."""
    out = []
    try:
        parts = list(msg.iter_attachments())
    except Exception:
        return out
    for part in parts:
        filename = _decode_header(part.get_filename()) or ""
        try:
            data = part.get_payload(decode=True) or b""
        except Exception:
            data = b""
        content_type = part.get_content_type() or "application/octet-stream"
        if not filename:
            ext = {"application/pdf": ".pdf", "image/png": ".png", "image/jpeg": ".jpg"}.get(content_type, "")
            filename = f"attachment-{len(out) + 1}{ext}"
        meta = {"file_id": None, "filename": filename[:200], "size": len(data), "content_type": content_type}
        ext = os.path.splitext(filename)[1].lower()
        if ext not in file_store.ALLOWED_EXT:
            meta["skipped"] = "不支持的文件类型（只收 PDF、图片、Office、CSV/TXT）"
        elif not data:
            meta["skipped"] = "空文件"
        elif len(data) > MAX_ATTACHMENT:
            meta["skipped"] = "超过 15 MB，请到邮箱里取"
        else:
            try:
                blob = file_store.store_bytes(db, data, filename, content_type, owner, max_bytes=MAX_ATTACHMENT)
                meta["file_id"], meta["filename"], meta["content_type"] = blob.id, blob.filename, blob.content_type
            except Exception as exc:  # magic mismatch etc. — keep the note, drop the bytes
                meta["skipped"] = getattr(exc, "detail", None) or str(exc)
        out.append(meta)
    return out


# ── linking ──────────────────────────────────────────────────────────────────
def auto_link(db: Session, address: str) -> tuple[Optional[str], Optional[int], Optional[str]]:
    """Sender address (case-insensitive) → customer / supplier / employee (own e-mail or the linked login's)."""
    addr = (address or "").strip().lower()
    if not addr or "@" not in addr:
        return None, None, None
    from backend.models.employee import Employee
    from backend.models.finance import Customer
    from backend.models.supplier import Supplier
    from backend.models.user import User

    c = db.scalar(select(Customer).where(func.lower(Customer.email) == addr).order_by(Customer.is_active.desc(), Customer.id))
    if c is not None:
        return "customer", c.id, c.name[:200]
    s = db.scalar(select(Supplier).where(func.lower(Supplier.email) == addr).order_by(Supplier.id))
    if s is not None:
        return "supplier", s.id, s.name[:200]
    e = db.scalar(select(Employee).where(func.lower(Employee.email) == addr).order_by(Employee.id))
    if e is None:
        u = db.scalar(select(User).where(func.lower(User.email) == addr))
        if u is not None:
            e = db.scalar(select(Employee).where(Employee.user_id == u.id))
    if e is not None:
        return "employee", e.id, f"{e.name} {e.emp_no}"[:200]
    return None, None, None


# ── sync ─────────────────────────────────────────────────────────────────────
# one sync per account at a time: the 10-minute loop and the 同步 button run in the same process, and two syncs of the
# same mailbox race on the (account_id, message_id) unique key (SELECT-then-INSERT) and surface a spurious 收信失败
_sync_locks: dict[int, threading.Lock] = {}
_sync_locks_guard = threading.Lock()


def _uidvalidity(conn: imaplib.IMAP4) -> Optional[int]:
    """UIDVALIDITY of the selected mailbox (None when the server did not send one)."""
    try:
        data = conn.response("UIDVALIDITY")[1]
        return int(data[0]) if data and data[0] else None
    except Exception:
        return None


def _search_uids(conn: imaplib.IMAP4, last_uid: Optional[int]) -> list[int]:
    if last_uid:
        # "UID n:*" always includes the highest UID even when it is ≤ n — filter on the client
        typ, data = conn.uid("SEARCH", None, f"UID {int(last_uid) + 1}:*")
    else:
        d = datetime.utcnow() - timedelta(days=FIRST_SYNC_DAYS)
        since = f"{d.day:02d}-{_IMAP_MONTHS[d.month - 1]}-{d.year}"  # RFC 3501 date, English month whatever the locale
        typ, data = conn.uid("SEARCH", None, f"SINCE {since}")
    if typ != "OK":
        raise RuntimeError(f"IMAP SEARCH 失败：{data}")
    raw = b" ".join(d for d in (data or []) if isinstance(d, (bytes, bytearray)))
    uids = sorted({int(x) for x in raw.split() if x.isdigit()})
    if last_uid:
        uids = [u for u in uids if u > int(last_uid)]
    return uids


def _fetch_raw(conn: imaplib.IMAP4, uid: int) -> Optional[bytes]:
    typ, data = conn.uid("FETCH", str(uid), "(BODY.PEEK[])")
    if typ != "OK":
        raise RuntimeError(f"IMAP FETCH {uid} 失败：{data}")
    for item in data or []:
        if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], (bytes, bytearray)):
            return bytes(item[1])
    return None


def store_message(db: Session, account: MailAccount, uid: Optional[int], raw: bytes) -> Optional[InboundMail]:
    """Parse one RFC 822 message and store it; None when the same Message-ID is already there (dedupe)."""
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    message_id = _decode_header(msg.get("Message-ID"))[:300] or f"<no-id-uid-{uid}@{account.address}>"
    if db.scalar(select(InboundMail.id).where(InboundMail.account_id == account.id, InboundMail.message_id == message_id)) is not None:
        return None
    from_name, from_address = _sender(msg)
    atts = _attachments(db, msg, f"收件箱 {account.address}")
    related_type, related_id, related_label = auto_link(db, from_address)
    row = InboundMail(account_id=account.id, uid=uid, message_id=message_id, from_address=from_address or None, from_name=from_name or None,
                      to=_addresses(msg, "To")[:5000] or None, cc=_addresses(msg, "Cc")[:5000] or None,
                      subject=_decode_header(msg.get("Subject"))[:300] or "（无主题）", sent_at=_sent_at(msg), text=body_text(msg),
                      has_attachments=bool(atts), attachments_json=json.dumps(atts, ensure_ascii=False),
                      related_type=related_type, related_id=related_id, related_label=related_label, status="new")
    db.add(row)
    db.flush()
    return row


def sync_account(db: Session, account: MailAccount, limit: int = 100) -> dict:
    """Read the new mails of one mailbox. Never raises: {fetched, new, skipped, error}; {…, busy: True} when another
    sync of the same account is still running (nothing was done)."""
    result = {"fetched": 0, "new": 0, "skipped": 0, "error": None}
    with _sync_locks_guard:
        lock = _sync_locks.setdefault(account.id, threading.Lock())
    if not lock.acquire(blocking=False):
        return {**result, "busy": True}
    conn = None
    try:
        conn = _login(account)
        typ, data = conn.select("INBOX", readonly=True)
        if typ != "OK":
            raise RuntimeError(f"打不开 INBOX：{data}")
        uv = _uidvalidity(conn)
        if uv and account.imap_uidvalidity and uv != account.imap_uidvalidity:
            # the mailbox was rebuilt / migrated: its UIDs start over, so the stored high-water mark would hide every
            # new mail ("0 new" forever). Re-scan; the Message-ID dedupe keeps already stored mails from doubling.
            account.imap_last_uid = None
        if uv:
            account.imap_uidvalidity = uv
        uids = _search_uids(conn, account.imap_last_uid)[: max(1, int(limit))]
        for uid in uids:
            raw = _fetch_raw(conn, uid)
            if raw:
                result["fetched"] += 1
                if store_message(db, account, uid, raw) is not None:
                    result["new"] += 1
                else:
                    result["skipped"] += 1
            account.imap_last_uid = max(int(account.imap_last_uid or 0), uid)
            account.imap_last_sync_at = datetime.utcnow()
            account.imap_last_error = None
            db.commit()  # progress survives a failure later in the batch
        account.imap_last_sync_at = datetime.utcnow()
        account.imap_last_error = None
        db.commit()
    except Exception as exc:
        db.rollback()
        result["error"] = _readable(exc)
        try:
            account.imap_last_error = result["error"][:1000]
            account.imap_last_sync_at = datetime.utcnow()
            db.commit()
        except Exception:
            db.rollback()
    finally:
        if conn is not None:
            try:
                conn.logout()
            except Exception:
                pass
        lock.release()
    return result


def sync_enabled_accounts(db: Session, limit: int = 100) -> dict[int, dict]:
    out = {}
    for a in db.scalars(select(MailAccount).where(MailAccount.active.is_(True), MailAccount.imap_enabled.is_(True))).all():
        if a.imap_host:
            out[a.id] = sync_account(db, a, limit=limit)
    return out


_MAIL_SYNC_LOCK_ID = 497782014


def _loop(minutes: int, stop_event: threading.Event | None = None) -> None:
    from backend.database import SessionLocal
    from backend.services.pg_lock import try_advisory_lock
    stop = stop_event or threading.Event()
    while not stop.is_set():
        try:
            with try_advisory_lock(_MAIL_SYNC_LOCK_ID) as acquired:
                if acquired:
                    with SessionLocal() as db:
                        res = sync_enabled_accounts(db)
                    new = sum(r["new"] for r in res.values())
                    errors = [f"{aid}: {r['error']}" for aid, r in res.items() if r["error"]]
                    if new or errors:
                        print(f"   mail sync: {new} new mail(s)" + (f"; errors: {'; '.join(errors)}" if errors else ""))
        except Exception as exc:  # never kill the process over a mailbox
            print(f"⚠ mail sync loop failed: {type(exc).__name__}: {exc}")
        stop.wait(max(60, minutes * 60))


def start_mail_sync(stop_event: threading.Event | None = None) -> threading.Event:
    """Background IMAP sync every MAIL_SYNC_MINUTES (default 10). Skipped under tests or DISABLE_MAIL_SYNC=1."""
    global _STARTED
    stop = stop_event or threading.Event()
    if _STARTED or os.environ.get("DISABLE_MAIL_SYNC") == "1" or os.environ.get("PYTEST_CURRENT_TEST"):
        return stop
    _STARTED = True
    try:
        minutes = int(os.environ.get("MAIL_SYNC_MINUTES") or 10)
    except ValueError:
        minutes = 10
    threading.Thread(target=_loop, args=(minutes, stop), name="yb-mail-sync", daemon=True).start()
    return stop
