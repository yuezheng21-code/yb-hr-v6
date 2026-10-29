"""
Daily external anchor of the working-time journal head.

Once per business day the journal (services/time_audit.py) is verified and its head hash is
  · timestamped by an RFC 3161 Time Stamping Authority (env TSA_URL; use a qualified eIDAS
    provider for full evidential weight, optional TSA_USER / TSA_PASSWORD for basic auth), and/or
  · e-mailed to an independent recipient (env ANCHOR_EMAIL_TO, comma separated; SMTP_* settings).

Because the journal head is a SHA-256 digest, it is sent to the TSA as the message imprint
itself. Anyone can check a stored token offline:

    openssl ts -reply -in anchor.tsr -text
    openssl ts -verify -digest <head_hash> -in anchor.tsr -CAfile tsa-chain.pem

A rebuilt or shortened journal no longer contains the anchored head hashes, which
``verify_anchors`` reports.
"""
from __future__ import annotations

import base64
import os
import secrets
from datetime import datetime
from typing import Optional

from sqlalchemy import select

_SHA256_OID = bytes.fromhex("0609608648016503040201")  # DER OID 2.16.840.1.101.3.4.2.1


# ── minimal DER helpers (RFC 3161 request / response status) ────────────────

def _len(n: int) -> bytes:
    if n < 0x80:
        return bytes([n])
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(raw)]) + raw


def _tlv(tag: int, value: bytes) -> bytes:
    return bytes([tag]) + _len(len(value)) + value


def _int(n: int) -> bytes:
    raw = n.to_bytes(max(1, (n.bit_length() + 8) // 8), "big", signed=False)
    return _tlv(0x02, raw)


def build_timestamp_query(digest: bytes, nonce: Optional[int] = None) -> bytes:
    """TimeStampReq ::= SEQUENCE { version 1, messageImprint, nonce, certReq TRUE }"""
    algorithm = _tlv(0x30, _SHA256_OID + b"\x05\x00")
    imprint = _tlv(0x30, algorithm + _tlv(0x04, digest))
    nonce = nonce if nonce is not None else secrets.randbits(63)
    return _tlv(0x30, _int(1) + imprint + _int(nonce) + _tlv(0x01, b"\xff"))


def _read(data: bytes, pos: int) -> tuple[int, int, int]:
    """Return (tag, value_start, value_end) of the element at ``pos``."""
    tag = data[pos]
    length = data[pos + 1]
    pos += 2
    if length & 0x80:
        count = length & 0x7F
        length = int.from_bytes(data[pos:pos + count], "big")
        pos += count
    return tag, pos, pos + length


def parse_timestamp_reply(reply: bytes, digest: bytes) -> str:
    """Check PKIStatus (granted / grantedWithMods) and the imprint; return genTime as text."""
    tag, start, end = _read(reply, 0)
    if tag != 0x30:
        raise ValueError("TSA reply is not a DER sequence")
    tag, s_start, s_end = _read(reply, start)          # PKIStatusInfo
    tag, i_start, i_end = _read(reply, s_start)        # status INTEGER
    status = int.from_bytes(reply[i_start:i_end], "big")
    if status not in (0, 1):
        raise ValueError(f"TSA rejected the request (PKIStatus {status})")
    if s_end >= end:
        raise ValueError("TSA reply contains no timestamp token")
    token = reply[s_end:end]
    if digest not in token:
        raise ValueError("TSA token does not contain the requested hash")
    # genTime is the first GeneralizedTime inside TSTInfo (signingTime attributes use UTCTime).
    marker = token.find(b"\x18")
    while marker != -1:
        size = token[marker + 1]
        value = token[marker + 2:marker + 2 + size]
        if 13 <= size <= 24 and value[:1].isdigit() and value.endswith(b"Z"):
            return value.decode("ascii")
        marker = token.find(b"\x18", marker + 1)
    return ""


def request_timestamp(url: str, digest: bytes) -> tuple[bytes, str]:
    import httpx

    auth = None
    if os.getenv("TSA_USER"):
        auth = (os.getenv("TSA_USER", ""), os.getenv("TSA_PASSWORD", ""))
    response = httpx.post(url, content=build_timestamp_query(digest), auth=auth, timeout=30,
                          headers={"Content-Type": "application/timestamp-query",
                                   "Accept": "application/timestamp-reply"})
    response.raise_for_status()
    return response.content, parse_timestamp_reply(response.content, digest)


# ── anchoring ─────────────────────────────────────────────────────────────

def create_anchor(db, manual: bool = False):
    """Verify the journal and anchor its head.

    The daily job anchors once per business day (retrying a failed attempt); a manual run adds
    another anchor whenever the journal head has moved since the latest one.
    """
    from backend.models.time_audit import TimeAuditAnchor
    from backend.services.access import business_date
    from backend.services.time_audit import verify_chain

    today = business_date()
    latest = db.scalar(select(TimeAuditAnchor).where(TimeAuditAnchor.anchor_date == today)
                       .order_by(TimeAuditAnchor.id.desc()))
    result = verify_chain(db)
    if latest and not latest.error and (not manual or latest.head_hash == result["head_hash"]):
        return latest
    anchor = latest if latest and latest.error else TimeAuditAnchor(anchor_date=today)
    anchor.head_hash, anchor.entries = result["head_hash"], result["entries"]
    anchor.chain_ok, anchor.issues = result["ok"], len(result["issues"]) + result["untracked_records"]
    errors: list[str] = []
    reply: Optional[bytes] = None
    url = os.getenv("TSA_URL", "").strip()
    if url:
        anchor.tsa_url = url[:300]
        try:
            reply, anchor.tsa_gen_time = request_timestamp(url, bytes.fromhex(anchor.head_hash))
            anchor.tsa_token = base64.b64encode(reply).decode("ascii")
        except Exception as exc:  # recorded on the anchor; retried on the next run
            errors.append(f"TSA: {type(exc).__name__}: {exc}"[:500])
    recipients = os.getenv("ANCHOR_EMAIL_TO", "").strip()
    if recipients:
        try:
            from backend.services.mailer import send_email
            body = (f"Arbeitszeitnachweis-Journal – Anker {today:%d.%m.%Y}\n\n"
                    f"Kopf-Hash (SHA-256): {anchor.head_hash}\nEinträge: {anchor.entries}\n"
                    f"Integritätsprüfung: {'OK' if anchor.chain_ok else 'AUFFÄLLIG – bitte prüfen'}\n"
                    f"Zeitstempel (TSA): {anchor.tsa_gen_time or '—'}\n\n"
                    "Diese E-Mail dient als unabhängiger Nachweis des Datenstands. Bitte nicht löschen.")
            attachments = [(f"journal-{today:%Y%m%d}.tsr", reply, "application/timestamp-reply")] if reply else []
            send_email(recipients, f"Zeiterfassung Journal-Anker {today:%Y-%m-%d}", body, attachments)
            anchor.emailed_to = recipients[:300]
        except Exception as exc:
            errors.append(f"E-Mail: {type(exc).__name__}: {exc}"[:500])
    anchor.error = "; ".join(errors) or None
    anchor.created_at = datetime.utcnow()
    db.add(anchor)
    db.commit()
    return anchor


def anchor_if_due(db) -> bool:
    """Called from the hourly HR job; anchors once per day, retries a failed anchor."""
    if not (os.getenv("TSA_URL") or os.getenv("ANCHOR_EMAIL_TO")):
        return False
    create_anchor(db)
    return True


def anchor_dict(anchor) -> dict:
    return {"id": anchor.id, "anchor_date": anchor.anchor_date.isoformat(), "head_hash": anchor.head_hash,
            "entries": anchor.entries, "chain_ok": anchor.chain_ok, "issues": anchor.issues,
            "tsa_url": anchor.tsa_url, "tsa_gen_time": anchor.tsa_gen_time, "has_token": bool(anchor.tsa_token),
            "emailed_to": anchor.emailed_to, "error": anchor.error,
            "created_at": anchor.created_at.isoformat() + "Z" if anchor.created_at else None}


def verify_anchors(db) -> list[dict]:
    """Anchored head hashes that no longer exist in the journal (journal rebuilt or truncated)."""
    from backend.models.time_audit import TimeAuditAnchor, TimeRecordAudit
    from backend.services.time_audit import GENESIS

    missing = []
    for anchor in db.scalars(select(TimeAuditAnchor).order_by(TimeAuditAnchor.anchor_date)).all():
        if anchor.head_hash == GENESIS:
            continue
        if db.scalar(select(TimeRecordAudit.id).where(TimeRecordAudit.entry_hash == anchor.head_hash)) is None:
            missing.append({"anchor_date": anchor.anchor_date.isoformat(), "head_hash": anchor.head_hash})
    return missing
