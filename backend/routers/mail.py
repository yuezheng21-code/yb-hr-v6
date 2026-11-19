"""邮件与信函 /api/v1/mail — send e-mail from a department mailbox with attachments taken from the system (invoices,
personnel documents, uploaded files), see what was sent against which record; register postal letters (plain,
Einschreiben, Bote) with tracking number and proof of delivery; hybrid-mail providers through one adapter interface."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.audit_log import AuditLog
from backend.models.employee import Employee
from backend.models.finance import Customer, Invoice
from backend.models.mail import DEPTS, LETTER_KINDS, LETTER_STATUSES, InboundMail, MailAccount, OutboundMail, PostalLetter, PROVIDERS
from backend.models.personnel import EmployeeDocument, FileBlob
from backend.models.user import User
from backend.services import mail_service as M
from backend.services import mail_sync as SYNC
from backend.services.file_store import file_response, read_bytes, store_bytes
from backend.services.sequence import make_prefix, next_sequence_no

router = APIRouter(prefix="/api/v1/mail", tags=["mail"])
SEND_ROLES = {"admin", "fin", "hr", "mgr", "operations_director", "regional_manager", "ceo", "chair", "office_admin"}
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


def _account_out(acc: MailAccount) -> dict:
    """account_dict + the IMAP (收信) settings and state; the password is never returned."""
    return {**M.account_dict(acc), "imap_security": acc.imap_security or "ssl", "imap_enabled": bool(acc.imap_enabled),
            "imap_last_uid": acc.imap_last_uid, "imap_last_sync_at": acc.imap_last_sync_at, "imap_last_error": acc.imap_last_error}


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
    visible = _visible_accounts(db, user)
    unread = dict(db.execute(select(InboundMail.account_id, func.count(InboundMail.id)).where(InboundMail.status == "new")
                             .group_by(InboundMail.account_id)).all()) if visible else {}
    accounts = [{**_account_out(a), "inbox_unread": int(unread.get(a.id, 0))} for a in visible]
    return {"can_send": user.role in SEND_ROLES, "is_admin": user.role == "admin", "depts": DEPTS, "letter_kinds": LETTER_KINDS,
            "letter_statuses": LETTER_STATUSES, "providers": {k: M.provider_status(k) for k in PROVIDERS},
            "accounts": accounts, "inbox_unread": sum(a["inbox_unread"] for a in accounts),
            "inbox_enabled": any(a["imap_enabled"] and a["imap_host"] for a in accounts),
            "ticket_kinds": _ticket_kinds(), "flow_types": _flow_types_for(user), **_document_meta(db, user)}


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
    imap_security: str = Field("ssl", pattern="^(ssl|starttls|none)$")
    imap_enabled: bool = False
    signature: Optional[str] = Field(None, max_length=2000)
    reply_to: Optional[str] = Field(None, max_length=254)
    is_default: bool = False
    active: bool = True


@router.get("/accounts")
def accounts(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if user.role != "admin":
        raise HTTPException(403, "只有管理员维护邮箱账号")
    return [_account_out(a) for a in db.scalars(select(MailAccount).order_by(MailAccount.name)).all()]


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
    return _account_out(a)


@router.put("/accounts/{aid}")
def update_account(aid: int, body: AccountIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if user.role != "admin":
        raise HTTPException(403, "只有管理员维护邮箱账号")
    a = db.get(MailAccount, aid)
    if a is None:
        raise HTTPException(404, "邮箱不存在")
    if (body.imap_host or None) != (a.imap_host or None) or (body.username or None) != (a.username or None):
        # another mailbox: the stored UID high-water mark (and its UIDVALIDITY) belong to the old one — start over,
        # otherwise the sync asks for "UID n+1:*" in a mailbox whose UIDs never reach n and reports "0 new" forever
        a.imap_last_uid = None
        a.imap_uidvalidity = None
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
    return _account_out(a)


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


def _owned_file(db: Session, user: User, oid: int) -> FileBlob:
    """A 'file:<id>' attachment the user may send on: uploaded by themselves (upload, template PDF, SLA report, …) or
    found in a mail of a mailbox they can read. Every department's inbound attachments live in the same FileBlob table,
    so a bare id is not enough — admin excepted."""
    blob = db.get(FileBlob, oid)
    if blob is None:
        raise HTTPException(404, "附件文件不存在")
    if user.role == "admin" or blob.uploaded_by in (user.display_name, user.username):
        return blob
    ids = [a.id for a in _visible_accounts(db, user)]
    # attachments_json is '[{"file_id": 4, "filename": …}, …]' — the trailing comma keeps id 4 from matching 40
    if not ids or db.scalar(select(InboundMail.id).where(InboundMail.account_id.in_(ids),
                                                          InboundMail.attachments_json.like(f'%"file_id": {oid},%')).limit(1)) is None:
        raise HTTPException(403, "这个附件不是你上传的，也不在你部门的收件箱里")
    return blob


def _attachment_bytes(db: Session, user: User, ref: str) -> tuple[str, bytes, str, dict]:
    """'file:<id>' uploaded file · 'invoice:<id>' the invoice PDF · 'document:<id>' a personnel document."""
    kind, _, sid = ref.partition(":")
    try:
        oid = int(sid)
    except ValueError:
        raise HTTPException(400, f"附件引用不对：{ref}")
    if kind == "file":
        blob = _owned_file(db, user, oid)
        # B2-P8 / 0.15: the same rule as a letter's 'file:' attachment. A file this account uploaded itself (for example
        # a manager's attachment on a sick-leave request) that is filed as a sick note does not exist outside HR.
        from backend.routers.personnel import _is_hr
        if not _is_hr(user) and _sick_file_ids(db, [blob.id]):
            raise HTTPException(404, "附件文件不存在")
        return blob.filename, read_bytes(blob), blob.content_type, {"source": ref, "filename": blob.filename, "file_id": blob.id}
    if kind == "invoice":
        from backend.routers.finance import _company
        from backend.services.finance_pdf import invoice_pdf
        inv = db.get(Invoice, oid)
        if inv is None:
            raise HTTPException(404, "发票不存在")
        if inv.file_id:
            data = read_bytes(db.get(FileBlob, inv.file_id))
        else:
            data = invoice_pdf(_company(db, inv.entity_id), inv, json.loads(inv.lines or "[]"), db.get(Customer, inv.customer_id))
        name = f"{inv.invoice_no or f'Entwurf_{inv.id}'}.pdf"
        return name, data, "application/pdf", {"source": ref, "filename": name}
    if kind == "document":
        doc = _personnel_document(db, user, oid)
        blob = db.get(FileBlob, doc.file_id)
        return blob.filename, read_bytes(blob), blob.content_type, {"source": ref, "filename": blob.filename, "file_id": blob.id}
    raise HTTPException(400, f"不支持的附件类型：{kind}")


# ── R-P1 / 0.15: personnel documents leave the system by e-mail or letter only through HR ──────────────────────────────
# A personnel document (attachment 'document:<id>') is sent only by HR (admin / hr), and only inside the account's own
# scope (the same rule as the personnel file, personnel._scoped_document). A sick note / AU (personnel.is_sick_document:
# filed with a sick leave, its approval or one of its events) is health data (Art. 9 GDPR): outside HR such a file does
# not exist — not in the letter list, not as a letter file or proof, whoever registered the letter, and not as a 'file:'
# attachment of an e-mail or a letter, whoever uploaded the file (B2-P8).
def _personnel_document(db: Session, user: User, oid: int) -> EmployeeDocument:
    from backend.routers.personnel import _is_hr, _scoped_document

    if not _is_hr(user):   # no lookup first: the answer says nothing about the document
        raise HTTPException(403, "只有人事可以寄出或发送人事文件")
    try:
        return _scoped_document(db, oid, user)   # 404 outside the account's scope, deleted or missing
    except HTTPException:
        raise HTTPException(404, "人事文件不存在")


def _sick_file_ids(db: Session, file_ids) -> set[int]:
    """The FileBlob ids among ``file_ids`` that are the file of a sick-leave document (deleted ones included: the bytes
    are still a sick note). One query for the documents, one sick_leave_refs call for their employees."""
    from backend.routers.personnel import sick_leave_refs

    ids = {int(i) for i in file_ids if i}
    if not ids:
        return set()
    docs = db.scalars(select(EmployeeDocument).where(
        EmployeeDocument.file_id.in_(ids),
        (EmployeeDocument.approval_id.is_not(None)) | (EmployeeDocument.event_id.is_not(None)))).all()
    if not docs:
        return set()
    event_ids, approval_ids = sick_leave_refs(db, {d.employee_id for d in docs})
    return {d.file_id for d in docs if d.approval_id in approval_ids or d.event_id in event_ids}


def _hidden_letter_ids(db: Session, user: User, letters: list[PostalLetter]) -> set[int]:
    """Letters an account outside HR may not see: their file or their proof is a sick note."""
    from backend.routers.personnel import _is_hr

    if _is_hr(user) or not letters:
        return set()
    sick = _sick_file_ids(db, [i for l in letters for i in (l.file_id, l.proof_file_id)])
    return {l.id for l in letters if l.file_id in sick or l.proof_file_id in sick} if sick else set()


def _letter_for(db: Session, user: User, lid: int) -> PostalLetter:
    """The letter, or 404 — also when it carries a sick note and the account is not HR."""
    letter = db.get(PostalLetter, lid)
    if letter is None or _hidden_letter_ids(db, user, [letter]):
        raise HTTPException(404, "信函不存在")
    return letter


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
    rows = db.scalars(stmt.order_by(PostalLetter.created_at.desc()).limit(limit)).all()
    hidden = _hidden_letter_ids(db, user, rows)   # R-P1: a letter with a sick note does not exist outside HR
    return [M.letter_dict(l) for l in rows if l.id not in hidden]


@router.post("/letters", status_code=201)
def create_letter(body: LetterIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _can_send(user)
    file_id = None
    wet = body.requires_wet_signature
    if body.attachment:
        kind, _, sid = body.attachment.partition(":")
        if kind == "file":
            try:
                file_id = _owned_file(db, user, int(sid)).id   # same ownership rule as e-mail attachments
            except ValueError:
                raise HTTPException(400, f"附件引用不对：{body.attachment}")
            from backend.routers.personnel import _is_hr
            if not _is_hr(user) and _sick_file_ids(db, [file_id]):
                raise HTTPException(404, "附件文件不存在")   # R-P1: the file of a sick note, outside HR
        elif kind == "document":
            try:
                oid = int(sid)
            except ValueError:
                raise HTTPException(400, f"附件引用不对：{body.attachment}")
            doc = _personnel_document(db, user, oid)   # R-P1: HR only, inside its scope (as for e-mail)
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
    letter = _letter_for(db, user, lid)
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
    letter = _letter_for(db, user, lid)
    if body.proof_file_id:
        # R-P1: the receipt is a file this account uploaded or received (the attachment rule) — a bare FileBlob id
        # would turn 「看回执」 into a download of any stored file (personnel documents, other departments' mail)
        if db.get(FileBlob, body.proof_file_id) is None:
            raise HTTPException(404, "回执文件不存在")
        _owned_file(db, user, body.proof_file_id)
        from backend.routers.personnel import _is_hr
        if not _is_hr(user) and _sick_file_ids(db, [body.proof_file_id]):
            raise HTTPException(404, "回执文件不存在")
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
        letter.proof_file_id = body.proof_file_id
    db.commit()
    return M.letter_dict(letter)


@router.get("/letters/{lid}/file")
def letter_file(lid: int, proof: bool = False, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _can_send(user)
    letter = _letter_for(db, user, lid)   # R-P1: a sick note (as letter file or proof) is 404 outside HR
    blob = db.get(FileBlob, letter.proof_file_id if proof else letter.file_id) if (letter.proof_file_id if proof else letter.file_id) else None
    if blob is None:
        raise HTTPException(404, "没有文件")
    return file_response(blob, inline=True)


# ── 收件箱: the department mailboxes read over IMAP (read-only) ──────────────
def _ticket_kinds() -> dict:
    from backend.models.ticket import KINDS
    return dict(KINDS)


def _flow_types_for(user: User) -> dict:
    """Workflow request types this user may start from a mail (same rule as 行政流转台)."""
    from backend.routers.admin_flows import FLOW_TYPES, WORKFLOW_ROLES, _creator_types
    if user.role not in WORKFLOW_ROLES:
        return {}
    return {k: FLOW_TYPES[k] for k in _creator_types(user.role)}


def _inbox_account(db: Session, user: User, aid: int) -> MailAccount:
    _can_send(user)
    a = db.get(MailAccount, aid)
    if a is None:
        raise HTTPException(404, "邮箱不存在")
    if a not in _visible_accounts(db, user):
        raise HTTPException(403, "这个邮箱不属于你的部门")
    return a


def _inbox_row(db: Session, user: User, mid: int) -> InboundMail:
    _can_send(user)
    row = db.get(InboundMail, mid)
    if row is None or row.account_id not in {a.id for a in _visible_accounts(db, user)}:
        raise HTTPException(404, "邮件不存在或不属于你的部门")
    return row


def _inbox_list_dict(m: InboundMail, accounts: dict[int, MailAccount]) -> dict:
    a = accounts.get(m.account_id)
    return {"id": m.id, "account_id": m.account_id, "account": a.name if a else None, "account_address": a.address if a else None,
            "from_address": m.from_address, "from_name": m.from_name, "subject": m.subject, "sent_at": m.sent_at, "received_at": m.received_at,
            "has_attachments": m.has_attachments, "related_type": m.related_type, "related_id": m.related_id, "related_label": m.related_label,
            "status": m.status, "ticket_id": m.ticket_id, "request_id": m.request_id, "finance_document_id": m.finance_document_id}


def _inbox_dict(m: InboundMail, accounts: dict[int, MailAccount]) -> dict:
    return {**_inbox_list_dict(m, accounts), "to": m.to, "cc": m.cc, "message_id": m.message_id, "uid": m.uid, "text": m.text or "",
            "attachments": json.loads(m.attachments_json or "[]")}


def _related_label(db: Session, related_type: str, related_id: int) -> str:
    """The record must exist; returns the label shown on the mail (404 otherwise)."""
    if related_type == "customer":
        c = db.get(Customer, related_id)
        if c is None:
            raise HTTPException(404, "客户不存在")
        return c.name
    if related_type == "employee":
        e = db.get(Employee, related_id)
        if e is None:
            raise HTTPException(404, "员工不存在")
        return f"{e.name} {e.emp_no}"
    if related_type == "supplier":
        from backend.models.supplier import Supplier
        s_ = db.get(Supplier, related_id)
        if s_ is None:
            raise HTTPException(404, "供应商不存在")
        return s_.name
    if related_type == "invoice":
        inv = db.get(Invoice, related_id)
        if inv is None:
            raise HTTPException(404, "发票不存在")
        return inv.invoice_no or f"发票草稿 #{inv.id}"
    if related_type == "ticket":
        from backend.models.ticket import Ticket
        t = db.get(Ticket, related_id)
        if t is None:
            raise HTTPException(404, "工单不存在")
        return f"{t.ticket_no} {t.title}"
    if related_type == "letter":
        letter = db.get(PostalLetter, related_id)
        if letter is None:
            raise HTTPException(404, "信函不存在")
        return f"{letter.letter_no} {letter.subject}"
    raise HTTPException(400, "不支持的关联类型")


@router.post("/accounts/{aid}/sync")
def sync_account_now(aid: int, limit: int = Query(100, ge=1, le=500), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Read the new mails of this mailbox right now (admin or the account's department). Returns {fetched, new, skipped, error}."""
    a = _inbox_account(db, user, aid)
    if not a.imap_host:
        raise HTTPException(400, "这个邮箱还没有填 IMAP 主机——请管理员在「邮箱账号」里补上并勾选「启用收信」")
    result = SYNC.sync_account(db, a, limit=limit)
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="mail_synced", target_table="mail_accounts", target_id=str(aid),
                    detail=f"{a.address}: new={result['new']} fetched={result['fetched']}" + (f" error={result['error'][:120]}" if result["error"] else "")))
    db.commit()
    return result


@router.post("/accounts/{aid}/test-imap")
def test_imap_account(aid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if user.role != "admin":
        raise HTTPException(403, "只有管理员维护邮箱账号")
    a = db.get(MailAccount, aid)
    if a is None:
        raise HTTPException(404, "邮箱不存在")
    try:
        info = SYNC.test_imap(a)
        a.imap_last_error = None
        db.commit()
        return {"ok": True, "messages": info.get("messages")}
    except Exception as exc:
        a.imap_last_error = str(exc)[:500]
        db.commit()
        return {"ok": False, "error": a.imap_last_error}


@router.get("/inbox")
def inbox(account_id: Optional[int] = None, status: Optional[str] = Query(None, pattern="^(new|read|archived|all)$"), q: Optional[str] = None,
          related_type: Optional[str] = None, related_id: Optional[int] = None, limit: int = Query(200, ge=1, le=1000),
          user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Mails of the mailboxes I may see, newest first, without the body. status: new (未读) · read · archived · all (= not archived)."""
    _can_send(user)
    accounts = {a.id: a for a in _visible_accounts(db, user)}
    if not accounts:
        return []
    stmt = select(InboundMail).where(InboundMail.account_id.in_(list(accounts)))
    if account_id:
        if account_id not in accounts:
            raise HTTPException(403, "这个邮箱不属于你的部门")
        stmt = stmt.where(InboundMail.account_id == account_id)
    if status in ("new", "read", "archived"):
        stmt = stmt.where(InboundMail.status == status)
    else:
        stmt = stmt.where(InboundMail.status != "archived")
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where(InboundMail.subject.ilike(like) | InboundMail.from_address.ilike(like) | InboundMail.from_name.ilike(like)
                          | InboundMail.related_label.ilike(like))
    if related_type:
        stmt = stmt.where(InboundMail.related_type == related_type)
    if related_id:
        stmt = stmt.where(InboundMail.related_id == related_id)
    rows = db.scalars(stmt.order_by(func.coalesce(InboundMail.sent_at, InboundMail.received_at).desc(), InboundMail.id.desc()).limit(limit)).all()
    return [_inbox_list_dict(m, accounts) for m in rows]


@router.get("/inbox/link-options")
def inbox_link_options(type: str = Query(..., pattern="^(customer|employee|supplier)$"), q: str = Query(..., min_length=1, max_length=80),
                       user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Records to link a mail to, by name (客户 / 员工 / 供应商) — for the 关联记录 picker."""
    _can_send(user)
    like = f"%{q.strip()}%"
    if type == "customer":
        return [{"type": "customer", "id": c.id, "label": c.name, "email": c.email}
                for c in db.scalars(select(Customer).where(Customer.name.ilike(like)).order_by(Customer.name).limit(15)).all()]
    if type == "supplier":
        from backend.models.supplier import Supplier
        return [{"type": "supplier", "id": s_.id, "label": f"{s_.name} {s_.code}", "email": s_.email}
                for s_ in db.scalars(select(Supplier).where(Supplier.name.ilike(like) | Supplier.code.ilike(like)).order_by(Supplier.name).limit(15)).all()]
    if user.role not in ("admin", "hr"):
        raise HTTPException(403, "只有人事可以把邮件关联到员工")
    return [{"type": "employee", "id": e.id, "label": f"{e.name} {e.emp_no}", "email": e.email}
            for e in db.scalars(select(Employee).where(Employee.name.ilike(like) | Employee.emp_no.ilike(like)).order_by(Employee.name).limit(15)).all()]


@router.get("/inbox/{mid}")
def inbox_detail(mid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = _inbox_row(db, user, mid)
    return _inbox_dict(row, {a.id: a for a in _visible_accounts(db, user)})


@router.post("/inbox/{mid}/read")
def inbox_read(mid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = _inbox_row(db, user, mid)
    if row.status == "new":
        row.status = "read"
        db.commit()
    return _inbox_dict(row, {a.id: a for a in _visible_accounts(db, user)})


@router.post("/inbox/{mid}/archive")
def inbox_archive(mid: int, undo: bool = False, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Archive = out of the list, still searchable under 已归档 (the mailbox itself is untouched). undo=true puts it back."""
    row = _inbox_row(db, user, mid)
    row.status = "read" if undo else "archived"
    db.commit()
    return _inbox_dict(row, {a.id: a for a in _visible_accounts(db, user)})


class LinkIn(BaseModel):
    # the same three kinds the 关联记录 picker (link-options) offers — invoice / ticket / letter labels would otherwise be
    # readable by roles that may not see those records
    related_type: Optional[str] = Field(None, pattern="^(customer|employee|supplier)$")
    related_id: Optional[int] = Field(None, ge=1)


@router.put("/inbox/{mid}/link")
def inbox_link(mid: int, body: LinkIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Attach the mail to a record (the record must exist); empty type = remove the link."""
    row = _inbox_row(db, user, mid)
    if body.related_type and body.related_id:
        if body.related_type == "employee" and user.role not in ("admin", "hr"):  # same rule as link-options
            raise HTTPException(403, "只有人事可以把邮件关联到员工")
        row.related_type, row.related_id = body.related_type, body.related_id
        row.related_label = _related_label(db, body.related_type, body.related_id)[:200]
    elif body.related_type or body.related_id:
        raise HTTPException(400, "关联要同时给类型和记录")
    else:
        row.related_type = row.related_id = row.related_label = None
    db.commit()
    return _inbox_dict(row, {a.id: a for a in _visible_accounts(db, user)})


def _mail_header(row: InboundMail) -> str:
    who = f"{row.from_name} <{row.from_address}>" if row.from_name else (row.from_address or "—")
    when = row.sent_at.strftime("%Y-%m-%d %H:%M") if row.sent_at else "—"
    return f"来自邮件 {who} {when}\n主题：{row.subject or '（无主题）'}\n\n"


class ToTicketIn(BaseModel):
    kind: str = Field("question", pattern="^(bug|optimization|feature|data|question)$")
    title: Optional[str] = Field(None, max_length=200)
    priority: str = Field("normal", pattern="^(low|normal|high|urgent)$")


@router.post("/inbox/{mid}/to-ticket", status_code=201)
def inbox_to_ticket(mid: int, body: ToTicketIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Turn the mail into an IT 工单: subject = title, text = description (with a 来自邮件 header), saved attachments carried over."""
    from backend.routers import tickets as T
    row = _inbox_row(db, user, mid)
    if row.ticket_id:
        raise HTTPException(409, f"这封邮件已经转成工单 #{row.ticket_id}")
    title = (body.title or row.subject or "").strip() or "邮件来件"
    if len(title) < 2:
        title = f"邮件：{title}"
    description = (_mail_header(row) + (row.text or "（无正文）"))[:8000]
    file_ids = [a["file_id"] for a in json.loads(row.attachments_json or "[]") if a.get("file_id")][:10]
    ticket = T.create(T.TicketIn(kind=body.kind, title=title[:200], description=description, page_path="/mail?tab=inbox", page_label="邮件收件箱",
                                 context={"mail_id": row.id, "from": row.from_address, "subject": row.subject}, priority=body.priority,
                                 attachment_ids=file_ids), user, db)
    row.ticket_id = ticket["id"]
    if row.status == "new":
        row.status = "read"
    db.commit()
    return {"ticket": ticket, "mail": _inbox_dict(row, {a.id: a for a in _visible_accounts(db, user)})}


class ToFlowIn(BaseModel):
    request_type: Optional[str] = Field(None, max_length=40)
    title: Optional[str] = Field(None, max_length=200)
    priority: str = Field("normal", pattern="^(low|normal|high|urgent)$")


@router.post("/inbox/{mid}/to-flow", status_code=201)
def inbox_to_flow(mid: int, body: ToFlowIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Turn the mail into a 跨部门流转 request (行政流转台). Allowed types follow the caller's role."""
    from backend.routers import admin_flows as F
    row = _inbox_row(db, user, mid)
    if row.request_id:
        raise HTTPException(409, f"这封邮件已经转成流转事项 #{row.request_id}")
    allowed = _flow_types_for(user)
    if not allowed:
        raise HTTPException(403, "当前账号不能发起跨部门流转")
    request_type = body.request_type or next((k for k in ("other_external_letter", "advisor_consultation") if k in allowed), next(iter(allowed)))
    if request_type not in allowed:
        raise HTTPException(403, "当前角色不能发起此类流转")
    title = (body.title or row.subject or "").strip() or "邮件来件"
    summary = (_mail_header(row) + (row.text or "（无正文）"))[:8000]
    details = {"mail_id": row.id, "from": row.from_address, "from_name": row.from_name, "subject": row.subject,
               "attachments": [a["filename"] for a in json.loads(row.attachments_json or "[]")][:20]}
    flow = F.create_workflow_request(F.WorkflowCreate(request_type=request_type, title=title[:200], summary=summary, details=details,
                                                      priority=body.priority), None, user, db)
    row.request_id = flow["id"]
    if row.status == "new":
        row.status = "read"
    db.commit()
    return {"request": flow, "mail": _inbox_dict(row, {a.id: a for a in _visible_accounts(db, user)})}


# ── 收件附件 → 费用与票据 ─────────────────────────────────────────────────────
# FinanceDocument types an incoming mail can become: payable vouchers whose original arrives by e-mail. 报销 needs an
# employee, 退款 a cancelled invoice and a 收据 is issued by us — those are created in 费用与票据 directly.
MAIL_DOC_TYPES = ("supplier_invoice", "expense_voucher", "commission_invoice")
# "Rechnung Nr. RE-2026-0042", "Rechnungs-Nr.: 12345", "Invoice #INV-77", "Inv. 2026/11", "Faktura 991"
_INVOICE_NO = re.compile(r"\b(?:rechnungs?(?:-?(?:nummer|nr))?|invoice|inv|faktura|beleg(?:-?(?:nummer|nr))?)\b\.?\s*"
                         r"(?:(?:nr|no|nummer|number)\b\.?|#)?\s*[:#]?\s*([A-Z0-9][A-Z0-9/_.\-]{1,39})", re.I)


def _may_create_documents(user: User) -> bool:
    """Same rule as POST /finance/documents (finance or admin, not a scoped account)."""
    from backend.routers.finance import FIN_ROLES, _need
    try:
        _need(user, FIN_ROLES)
        return True
    except HTTPException:
        return False


def _document_meta(db: Session, user: User) -> dict:
    if not _may_create_documents(user):
        return {"can_to_document": False, "document_types": {}, "entities": []}
    from backend.routers.finance import FINANCE_DOC_TYPES
    from backend.services.group import active_entities
    return {"can_to_document": True, "document_types": {k: FINANCE_DOC_TYPES[k] for k in MAIL_DOC_TYPES},
            "entities": [{"id": e.id, "name": e.short_name or e.name} for e in active_entities(db)]}


def invoice_no_from_subject(subject: Optional[str]) -> Optional[str]:
    """The sender's invoice number when the subject names one (Rechnung / Invoice …), else the subject cut to 100."""
    s = (subject or "").strip()
    if not s or s == "（无主题）":
        return None
    for m in _INVOICE_NO.finditer(s):
        no = m.group(1).rstrip("./-_")
        if len(no) >= 2 and re.search(r"\d", no):
            return no[:100]
    return s[:100]


def _party_from_mail(db: Session, row: InboundMail) -> dict:
    """Counterparty of the voucher: the linked supplier (or customer), else the sender."""
    if row.related_type == "supplier" and row.related_id:
        from backend.models.supplier import Supplier
        s_ = db.get(Supplier, row.related_id)
        if s_ is not None:
            return {"party_name": s_.name, "party_email": s_.email or row.from_address, "party_address": None, "party_country": "DE", "party_vat_id": None}
    if row.related_type == "customer" and row.related_id:
        c = db.get(Customer, row.related_id)
        if c is not None:
            country = (c.country or "DE").upper()
            return {"party_name": c.name, "party_email": c.email or row.from_address, "party_address": (c.address or "")[:500] or None,
                    "party_country": country if len(country) == 2 else "DE", "party_vat_id": c.vat_id}
    name = (row.from_name or "").strip()
    if len(name) < 2:
        name = row.from_address or "未知发件人"
    return {"party_name": name, "party_email": row.from_address, "party_address": None, "party_country": "DE", "party_vat_id": None}


class ToDocumentIn(BaseModel):
    file_ids: Optional[list[int]] = Field(None, max_length=10)   # empty / missing = every saved attachment
    doc_type: str = Field("supplier_invoice", max_length=32)
    entity_id: Optional[int] = Field(None, ge=1)


@router.post("/inbox/{mid}/to-document", status_code=201)
def inbox_to_document(mid: int, body: ToDocumentIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Turn the saved attachments of a mail into a draft in 费用与票据 (payable): counterparty from the linked supplier /
    customer or the sender, the invoice number from the subject, the mail date as Belegdatum. Amounts stay for finance
    to fill in — the draft is only booked when someone checks it and clicks 登记 there."""
    from backend.models.finance import FinanceDocument
    from backend.models.group import LegalEntity
    from backend.routers import finance as FIN
    if not _may_create_documents(user):
        raise HTTPException(403, "只有财务（和管理员）可以把邮件附件转成费用票据——请用「转流转」交给财务")
    row = _inbox_row(db, user, mid)
    if row.finance_document_id:
        raise HTTPException(409, f"这封邮件已经转成费用票据 #{row.finance_document_id}")
    # the same mail delivered to two mailboxes (finance@ and rechnung@) is two rows but one supplier invoice: once only
    # (synthetic ids of mails without a Message-ID carry the mailbox address, so they never match across mailboxes)
    other = db.scalar(select(InboundMail.finance_document_id).where(
        InboundMail.message_id == row.message_id, InboundMail.id != row.id, InboundMail.finance_document_id.is_not(None)).limit(1))
    if other:
        row.finance_document_id = other
        db.commit()
        raise HTTPException(409, f"这封邮件（同一 Message-ID，也收进了另一个部门邮箱）已经转成费用票据 #{other}，不再生成第二张")
    if body.doc_type not in MAIL_DOC_TYPES:
        raise HTTPException(400, "邮件附件只能转成：" + "、".join(FIN.FINANCE_DOC_TYPES[k] for k in MAIL_DOC_TYPES))
    if body.entity_id:
        entity = db.get(LegalEntity, body.entity_id)
        if entity is None or entity.status != "active":
            raise HTTPException(404, "所选公司不存在或已停用")
    saved = [a["file_id"] for a in json.loads(row.attachments_json or "[]") if a.get("file_id")]
    if body.file_ids:
        wrong = [f for f in body.file_ids if f not in saved]
        if wrong:
            raise HTTPException(400, "所选附件不属于这封邮件")
        file_ids = list(dict.fromkeys(body.file_ids))
    else:
        file_ids = saved[:10]
    if not file_ids:
        raise HTTPException(400, "这封邮件没有保存下来的附件——请到邮箱里取原件，在「费用与票据」新建后上传")
    who = f"{row.from_name} <{row.from_address}>" if row.from_name else (row.from_address or "—")
    when = row.sent_at or row.received_at
    when_local = when.replace(tzinfo=timezone.utc).astimezone(ZoneInfo("Europe/Berlin")) if when else None   # stored as naive UTC
    party = _party_from_mail(db, row)
    if party["party_email"] and len(party["party_email"]) > 120:
        party["party_email"] = None
    notes = f"来自邮件 {who} {when_local.strftime('%Y-%m-%d %H:%M') if when_local else '—'}" + (f"\n主题：{row.subject}" if row.subject else "")
    doc = FIN.create_finance_document(FIN.FinanceDocumentIn(
        doc_type=body.doc_type, entity_id=body.entity_id, direction="payable", party_name=party["party_name"][:150],
        party_address=party["party_address"], party_country=party["party_country"], party_vat_id=party["party_vat_id"],
        party_email=party["party_email"], source_doc_no=invoice_no_from_subject(row.subject),
        document_date=(when_local.date() if when_local else datetime.utcnow().date()), notes=notes[:2000]), user, db)
    item = db.get(FinanceDocument, doc["id"])
    item.attachment_ids = json.dumps(file_ids)
    row.finance_document_id = item.id
    if row.status == "new":
        row.status = "read"
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="mail_to_document", target_table="inbound_mails",
                    target_id=str(row.id), detail=f"→ finance_documents #{item.id} {item.doc_type} · {item.party_name} · {len(file_ids)} 个附件"[:500]))
    db.commit()
    return {"document": FIN._finance_doc_dict(item, db), "mail": _inbox_dict(row, {a.id: a for a in _visible_accounts(db, user)})}


# ── 往来记录: everything sent to / received from one record ────────────────────
_OUT_STATUS = {"queued": "排队中", "sent": "已发送", "failed": "发送失败"}
_IN_STATUS = {"new": "未读", "read": "已读", "archived": "已归档"}


def _count_json(raw: Optional[str]) -> int:
    try:
        return len(json.loads(raw or "[]"))
    except (TypeError, ValueError):
        return 0


@router.get("/history")
def history(related_type: str = Query(..., pattern="^(customer|employee|supplier)$"), related_id: int = Query(..., ge=1),
            limit: int = Query(200, ge=1, le=500), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """往来记录 of one customer / employee / supplier, newest first: e-mails sent from the system (same visibility as
    已发送), mails received in the department mailboxes I may read, postal letters. For a customer also what was sent
    about its invoices. Employees: HR / admin only."""
    _can_send(user)
    if related_type == "employee" and user.role not in ("admin", "hr"):
        raise HTTPException(403, "只有人事可以看员工的往来邮件")
    _related_label(db, related_type, related_id)   # 404 when the record does not exist

    def about(model):
        cond = (model.related_type == related_type) & (model.related_id == related_id)
        if related_type == "customer":
            cond = cond | ((model.related_type == "invoice") & model.related_id.in_(select(Invoice.id).where(Invoice.customer_id == related_id)))
        return cond

    accounts = {a.id: a for a in _visible_accounts(db, user)}
    out_stmt = select(OutboundMail).where(about(OutboundMail))
    if user.role != "admin":
        out_stmt = out_stmt.where((OutboundMail.sent_by == user.username) | OutboundMail.account_id.in_(list(accounts) or [-1]))
    items = [{"kind": "out", "id": m.id, "at": m.sent_at or m.created_at, "subject": m.subject, "counterpart": m.to, "via": m.from_address,
              "status": m.status, "status_label": _OUT_STATUS.get(m.status, m.status), "attachments": _count_json(m.attachments_json),
              "related_type": m.related_type, "related_label": m.related_label, "href": f"/mail?tab=outbox&open={m.id}"}
             for m in db.scalars(out_stmt.order_by(OutboundMail.created_at.desc()).limit(limit)).all()]
    if accounts:
        in_stmt = select(InboundMail).where(about(InboundMail), InboundMail.account_id.in_(list(accounts)))
        for m in db.scalars(in_stmt.order_by(func.coalesce(InboundMail.sent_at, InboundMail.received_at).desc()).limit(limit)).all():
            a = accounts.get(m.account_id)
            items.append({"kind": "in", "id": m.id, "at": m.sent_at or m.received_at, "subject": m.subject,
                          "counterpart": f"{m.from_name} <{m.from_address}>" if m.from_name else m.from_address, "via": a.address if a else None,
                          "status": m.status, "status_label": _IN_STATUS.get(m.status, m.status), "attachments": _count_json(m.attachments_json),
                          "related_type": m.related_type, "related_label": m.related_label, "href": f"/mail?tab=inbox&open={m.id}"})
    for l in db.scalars(select(PostalLetter).where(about(PostalLetter)).order_by(PostalLetter.created_at.desc()).limit(limit)).all():
        items.append({"kind": "letter", "id": l.id, "at": l.sent_at or l.created_at, "subject": f"{l.letter_no} {l.subject}",
                      "counterpart": l.recipient_name, "via": LETTER_KINDS.get(l.kind, l.kind), "status": l.status,
                      "status_label": LETTER_STATUSES.get(l.status, l.status), "attachments": int(bool(l.file_id)) + int(bool(l.proof_file_id)),
                      "related_type": l.related_type, "related_label": l.related_label, "href": f"/mail?tab=letters&open={l.id}"})
    items.sort(key=lambda x: (x["at"] or datetime.min, x["id"]), reverse=True)
    return items[:limit]


@router.get("/inbox/{mid}/attachments/{file_id}")
def inbox_attachment(mid: int, file_id: int, inline: bool = False, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = _inbox_row(db, user, mid)
    if file_id not in {a.get("file_id") for a in json.loads(row.attachments_json or "[]")}:
        raise HTTPException(404, "附件不属于这封邮件")
    blob = db.get(FileBlob, file_id)
    if blob is None:
        raise HTTPException(404, "附件文件不存在")
    return file_response(blob, inline=inline)
