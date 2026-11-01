"""邮件与信函 /api/v1/mail — send e-mail from a department mailbox with attachments taken from the system (invoices,
personnel documents, uploaded files), see what was sent against which record; register postal letters (plain,
Einschreiben, Bote) with tracking number and proof of delivery; hybrid-mail providers through one adapter interface."""
from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.audit_log import AuditLog
from backend.models.employee import Employee
from backend.models.finance import Customer, Invoice
from backend.models.mail import DEPTS, LETTER_KINDS, LETTER_STATUSES, MailAccount, OutboundMail, PostalLetter, PROVIDERS
from backend.models.personnel import EmployeeDocument, FileBlob
from backend.models.user import User
from backend.services import mail_service as M
from backend.services.file_store import file_response, store_bytes
from backend.services.sequence import make_prefix, next_sequence_no

router = APIRouter(prefix="/api/v1/mail", tags=["mail"])
SEND_ROLES = {"admin", "fin", "hr", "mgr", "operations_director", "regional_manager", "ceo", "chair"}
DEPT_OF_ROLE = {"fin": "fin", "hr": "hr", "admin": "admin", "mgr": "ops", "operations_director": "ops", "regional_manager": "ops", "ceo": "all", "chair": "all"}
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MAX_FILE = 15 * 1024 * 1024


def _can_send(user: User) -> None:
    if user.role not in SEND_ROLES:
        raise HTTPException(403, "只有财务、人事、行政、运营和管理层可以从系统发邮件 / 信函")


def _visible_accounts(db: Session, user: User) -> list[MailAccount]:
    rows = db.scalars(select(MailAccount).where(MailAccount.active.is_(True)).order_by(MailAccount.is_default.desc(), MailAccount.name)).all()
    if user.role == "admin":
        return rows
    dept = DEPT_OF_ROLE.get(user.role, "all")
    return [a for a in rows if a.owner_dept in ("all", dept)]


def _emails(raw: list[str]) -> list[str]:
    out = []
    for item in raw:
        for part in re.split(r"[;,]", item or ""):
            p = part.strip()
            if p:
                if not EMAIL.match(p):
                    raise HTTPException(400, f"邮箱地址不对：{p}")
                out.append(p)
    return out


@router.get("/meta")
def meta(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return {"can_send": user.role in SEND_ROLES, "is_admin": user.role == "admin", "depts": DEPTS, "letter_kinds": LETTER_KINDS,
            "letter_statuses": LETTER_STATUSES, "providers": {k: M.provider_status(k) for k in PROVIDERS},
            "accounts": [M.account_dict(a) for a in _visible_accounts(db, user)]}


# ── accounts (admin) ─────────────────────────────────────────────────────────
class AccountIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    address: str = Field(..., max_length=254)
    display_name: Optional[str] = Field(None, max_length=120)
    owner_dept: str = Field("all", pattern="^(fin|admin|ops|hr|all)$")
    smtp_host: str = Field(..., min_length=3, max_length=200)
    smtp_port: int = Field(587, ge=1, le=65535)
    smtp_security: str = Field("starttls", pattern="^(starttls|ssl|none)$")
    username: Optional[str] = Field(None, max_length=254)
    password: Optional[str] = Field(None, max_length=500)       # empty = keep the stored one
    imap_host: Optional[str] = Field(None, max_length=200)
    imap_port: Optional[int] = Field(None, ge=1, le=65535)
    signature: Optional[str] = Field(None, max_length=2000)
    reply_to: Optional[str] = Field(None, max_length=254)
    is_default: bool = False
    active: bool = True


@router.get("/accounts")
def accounts(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if user.role != "admin":
        raise HTTPException(403, "只有管理员维护邮箱账号")
    return [M.account_dict(a) for a in db.scalars(select(MailAccount).order_by(MailAccount.name)).all()]


@router.post("/accounts", status_code=201)
def create_account(body: AccountIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if user.role != "admin":
        raise HTTPException(403, "只有管理员维护邮箱账号")
    if not EMAIL.match(body.address):
        raise HTTPException(400, "邮箱地址不对")
    if db.scalar(select(MailAccount).where(MailAccount.address == body.address)):
        raise HTTPException(409, "这个邮箱已经登记")
    a = MailAccount(**{k: v for k, v in body.model_dump().items() if k != "password"}, created_by=user.username)
    if body.password:
        a.password_enc = M.encrypt(body.password)
    if a.is_default:
        for other in db.scalars(select(MailAccount).where(MailAccount.is_default.is_(True))).all():
            other.is_default = False
    db.add(a)
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="mail_account_created", target_table="mail_accounts", detail=a.address))
    db.commit()
    return M.account_dict(a)


@router.put("/accounts/{aid}")
def update_account(aid: int, body: AccountIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if user.role != "admin":
        raise HTTPException(403, "只有管理员维护邮箱账号")
    a = db.get(MailAccount, aid)
    if a is None:
        raise HTTPException(404, "邮箱不存在")
    for k, v in body.model_dump().items():
        if k == "password":
            if v:
                a.password_enc = M.encrypt(v)
        else:
            setattr(a, k, v)
    if a.is_default:
        for other in db.scalars(select(MailAccount).where(MailAccount.is_default.is_(True), MailAccount.id != aid)).all():
            other.is_default = False
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="mail_account_updated", target_table="mail_accounts", target_id=str(aid), detail=a.address))
    db.commit()
    return M.account_dict(a)


@router.post("/accounts/{aid}/test")
def test_account(aid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if user.role != "admin":
        raise HTTPException(403, "只有管理员维护邮箱账号")
    a = db.get(MailAccount, aid)
    if a is None:
        raise HTTPException(404, "邮箱不存在")
    try:
        M.test_account(a)
        a.last_test_at, a.last_error = datetime.utcnow(), None
        db.commit()
        return {"ok": True}
    except Exception as exc:
        a.last_test_at, a.last_error = datetime.utcnow(), f"{type(exc).__name__}: {exc}"[:500]
        db.commit()
        return {"ok": False, "error": a.last_error}


# ── attachments ──────────────────────────────────────────────────────────────
@router.post("/files", status_code=201)
async def upload(file: UploadFile = File(...), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _can_send(user)
    data = await file.read()
    if not data or len(data) > MAX_FILE:
        raise HTTPException(400, "文件为空或超过 15 MB")
    blob = store_bytes(db, data, file.filename or "attachment", file.content_type, user.display_name or user.username)
    db.commit()
    return {"id": blob.id, "filename": blob.filename, "size": blob.size}


def _attachment_bytes(db: Session, user: User, ref: str) -> tuple[str, bytes, str, dict]:
    """'file:<id>' uploaded file · 'invoice:<id>' the invoice PDF · 'document:<id>' a personnel document."""
    kind, _, sid = ref.partition(":")
    try:
        oid = int(sid)
    except ValueError:
        raise HTTPException(400, f"附件引用不对：{ref}")
    if kind == "file":
        blob = db.get(FileBlob, oid)
        if blob is None:
            raise HTTPException(404, "附件文件不存在")
        return blob.filename, blob.data, blob.content_type, {"source": ref, "filename": blob.filename, "file_id": blob.id}
    if kind == "invoice":
        from backend.routers.finance import _company
        from backend.services.finance_pdf import invoice_pdf
        inv = db.get(Invoice, oid)
        if inv is None:
            raise HTTPException(404, "发票不存在")
        if inv.file_id:
            data = db.get(FileBlob, inv.file_id).data
        else:
            data = invoice_pdf(_company(db, inv.entity_id), inv, json.loads(inv.lines or "[]"), db.get(Customer, inv.customer_id))
        name = f"{inv.invoice_no or f'Entwurf_{inv.id}'}.pdf"
        return name, data, "application/pdf", {"source": ref, "filename": name}
    if kind == "document":
        if user.role not in ("admin", "hr"):
            raise HTTPException(403, "只有人事可以发人事文件")
        doc = db.get(EmployeeDocument, oid)
        if doc is None:
            raise HTTPException(404, "人事文件不存在")
        blob = db.get(FileBlob, doc.file_id)
        return blob.filename, blob.data, blob.content_type, {"source": ref, "filename": blob.filename, "file_id": blob.id}
    raise HTTPException(400, f"不支持的附件类型：{kind}")


# ── send ────────────────────────────────────────────────────────────────────
class SendIn(BaseModel):
    account_id: int
    to: list[str] = Field(..., min_length=1, max_length=20)
    cc: list[str] = Field(default_factory=list, max_length=20)
    bcc: list[str] = Field(default_factory=list, max_length=20)
    subject: str = Field(..., min_length=1, max_length=300)
    body: str = Field(..., min_length=1, max_length=20000)
    attachments: list[str] = Field(default_factory=list, max_length=10)   # file:<id> | invoice:<id> | document:<id>
    related_type: Optional[str] = Field(None, pattern="^(customer|employee|invoice|ticket|letter|supplier)$")
    related_id: Optional[int] = None
    related_label: Optional[str] = Field(None, max_length=200)


@router.post("/send")
def send(body: SendIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _can_send(user)
    account = db.get(MailAccount, body.account_id)
    if account is None or not account.active or account not in _visible_accounts(db, user):
        raise HTTPException(403, "这个邮箱不能用或不属于你的部门")
    to, cc, bcc = _emails(body.to), _emails(body.cc), _emails(body.bcc)
    files, meta_list = [], []
    for ref in body.attachments:
        name, data, mime, meta_ = _attachment_bytes(db, user, ref)
        files.append((name, data, mime))
        meta_list.append(meta_)
    row = M.send_mail(db, account, user, to=to, cc=cc, bcc=bcc, subject=body.subject.strip(), body=body.body, attachments=files,
                      attachment_meta=meta_list, related_type=body.related_type, related_id=body.related_id, related_label=body.related_label)
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="mail_sent" if row.status == "sent" else "mail_failed",
                    target_table="outbound_mails", target_id=str(row.id), detail=f"{account.address} → {row.to}: {row.subject[:80]}"))
    db.commit()
    return _mail_dict(row)


def _mail_dict(m: OutboundMail) -> dict:
    return {"id": m.id, "account_id": m.account_id, "from_address": m.from_address, "to": m.to, "cc": m.cc, "subject": m.subject, "body": m.body,
            "attachments": json.loads(m.attachments_json or "[]"), "related_type": m.related_type, "related_id": m.related_id,
            "related_label": m.related_label, "status": m.status, "error": m.error, "sent_by": m.sent_by, "sent_by_display": m.sent_by_display,
            "created_at": m.created_at, "sent_at": m.sent_at}


@router.get("/outbox")
def outbox(q: Optional[str] = None, related_type: Optional[str] = None, related_id: Optional[int] = None, limit: int = Query(200, le=1000),
           user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _can_send(user)
    stmt = select(OutboundMail)
    if user.role != "admin":
        ids = [a.id for a in _visible_accounts(db, user)]
        stmt = stmt.where((OutboundMail.sent_by == user.username) | OutboundMail.account_id.in_(ids or [-1]))
    if q:
        like = f"%{q}%"
        stmt = stmt.where(OutboundMail.subject.ilike(like) | OutboundMail.to.ilike(like) | OutboundMail.related_label.ilike(like))
    if related_type:
        stmt = stmt.where(OutboundMail.related_type == related_type)
    if related_id:
        stmt = stmt.where(OutboundMail.related_id == related_id)
    return [_mail_dict(m) for m in db.scalars(stmt.order_by(OutboundMail.created_at.desc()).limit(limit)).all()]


@router.get("/recipients")
def recipients(q: str = Query(..., min_length=1, max_length=80), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Address book from the records: customers and (for HR) employees with an e-mail."""
    _can_send(user)
    like = f"%{q}%"
    out = [{"type": "customer", "id": c.id, "name": c.name, "email": c.email, "label": f"{c.name} · 客户"}
           for c in db.scalars(select(Customer).where(Customer.email.is_not(None), Customer.name.ilike(like)).limit(10)).all()]
    if user.role in ("admin", "hr"):
        out += [{"type": "employee", "id": e.id, "name": e.name, "email": e.email, "label": f"{e.name} {e.emp_no} · 员工"}
                for e in db.scalars(select(Employee).where(Employee.email.is_not(None), Employee.name.ilike(like)).limit(10)).all()]
    return out


# ── postal letters ───────────────────────────────────────────────────────────
class LetterIn(BaseModel):
    recipient_name: str = Field(..., min_length=1, max_length=200)
    recipient_address: str = Field(..., min_length=5, max_length=600)
    country: str = Field("DE", min_length=2, max_length=2)
    subject: str = Field(..., min_length=1, max_length=300)
    kind: str = Field("einschreiben_einwurf", pattern="^(standard|prio|einschreiben_einwurf|einschreiben_rueckschein|einschreiben_eigenhaendig|bote)$")
    provider: str = Field("manual", pattern="^(manual|epost|letterxpress|binect)$")
    attachment: Optional[str] = Field(None, max_length=40)        # file:<id> | invoice:<id> | document:<id>
    requires_wet_signature: bool = False
    related_type: Optional[str] = Field(None, pattern="^(customer|employee|invoice|ticket|supplier)$")
    related_id: Optional[int] = None
    related_label: Optional[str] = Field(None, max_length=200)
    notes: Optional[str] = Field(None, max_length=2000)


@router.get("/letters")
def letters(status: Optional[str] = None, limit: int = Query(300, le=1000), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _can_send(user)
    stmt = select(PostalLetter)
    if status:
        stmt = stmt.where(PostalLetter.status.in_(status.split(",")))
    return [M.letter_dict(l) for l in db.scalars(stmt.order_by(PostalLetter.created_at.desc()).limit(limit)).all()]


@router.post("/letters", status_code=201)
def create_letter(body: LetterIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _can_send(user)
    file_id = None
    wet = body.requires_wet_signature
    if body.attachment:
        kind, _, sid = body.attachment.partition(":")
        if kind == "file":
            file_id = int(sid)
        elif kind == "document":
            doc = db.get(EmployeeDocument, int(sid))
            if doc is None:
                raise HTTPException(404, "人事文件不存在")
            file_id = doc.file_id
            if doc.category in ("termination", "contract") or any(doc.title.upper().startswith(c) for c in M.WET_SIGNATURE_CODES):
                wet = True
        else:
            name, data, mime, _m = _attachment_bytes(db, user, body.attachment)
            blob = store_bytes(db, data, name, mime, user.display_name or user.username)
            db.flush()
            file_id = blob.id
    letter = PostalLetter(letter_no=next_sequence_no(db, PostalLetter, PostalLetter.letter_no, make_prefix("BR"), width=4),
                          recipient_name=body.recipient_name.strip(), recipient_address=body.recipient_address.strip(), country=body.country.upper(),
                          subject=body.subject.strip(), kind=body.kind, provider=body.provider, file_id=file_id, requires_wet_signature=wet,
                          related_type=body.related_type, related_id=body.related_id, related_label=body.related_label, notes=body.notes,
                          created_by=user.username)
    if wet and letter.provider != "manual":
        letter.provider = "manual"
    db.add(letter)
    db.commit()
    return M.letter_dict(letter)


@router.post("/letters/{lid}/dispatch")
def dispatch(lid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Hand the letter to its provider (manual: you post it and then record the tracking number)."""
    _can_send(user)
    letter = db.get(PostalLetter, lid)
    if letter is None:
        raise HTTPException(404, "信函不存在")
    if letter.status != "draft":
        raise HTTPException(400, "只有草稿可以交寄")
    try:
        M.dispatch_letter(letter)
    except M.ProviderNotReady as exc:
        raise HTTPException(400, str(exc))
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="letter_dispatched", target_table="postal_letters",
                    target_id=str(lid), detail=f"{letter.letter_no} {letter.kind} via {letter.provider} → {letter.recipient_name}"))
    db.commit()
    return M.letter_dict(letter)


class TrackIn(BaseModel):
    status: Optional[str] = Field(None, pattern="^(handed_over|sent|delivered|returned|failed)$")
    tracking_no: Optional[str] = Field(None, max_length=60)
    cost_cents: Optional[int] = Field(None, ge=0)
    proof_file_id: Optional[int] = None
    delivered_at: Optional[datetime] = None
    notes: Optional[str] = Field(None, max_length=2000)


@router.put("/letters/{lid}")
def track(lid: int, body: TrackIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Record what happened to the letter: tracking number, delivery, the receipt / Rückschein as proof."""
    _can_send(user)
    letter = db.get(PostalLetter, lid)
    if letter is None:
        raise HTTPException(404, "信函不存在")
    if body.status:
        if letter.status == "draft" and body.status != "handed_over":
            raise HTTPException(400, "先「交寄」再登记状态")
        letter.status = body.status
        if body.status == "handed_over" and not letter.sent_at:
            letter.sent_at = datetime.utcnow()
        if body.status == "delivered":
            letter.delivered_at = body.delivered_at or datetime.utcnow()
    for field in ("tracking_no", "cost_cents", "notes"):
        v = getattr(body, field)
        if v is not None:
            setattr(letter, field, v)
    if body.proof_file_id:
        if db.get(FileBlob, body.proof_file_id) is None:
            raise HTTPException(404, "回执文件不存在")
        letter.proof_file_id = body.proof_file_id
    db.commit()
    return M.letter_dict(letter)


@router.get("/letters/{lid}/file")
def letter_file(lid: int, proof: bool = False, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _can_send(user)
    letter = db.get(PostalLetter, lid)
    if letter is None:
        raise HTTPException(404, "信函不存在")
    blob = db.get(FileBlob, letter.proof_file_id if proof else letter.file_id) if (letter.proof_file_id if proof else letter.file_id) else None
    if blob is None:
        raise HTTPException(404, "没有文件")
    return file_response(blob, inline=True)
