"""外部顾问与合规 /api/v1/compliance-hub

必须项   /obligations           清单、负责部门、下次到期、对接的顾问；完成（带凭证）、记录、设置
服务商   /advisors              每类多家候选 → 筛选打分 → 指定主责；合同和到期
提问     /ask                   任何部门 → 行政流转单（自带对应顾问联系方式），行政直接对接
"""
from __future__ import annotations

import json
from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.audit_log import AuditLog
from backend.models.compliance import ComplianceEvent, ComplianceObligation, ExternalAdvisor
from backend.models.personnel import FileBlob
from backend.models.user import User
from backend.seed.compliance import ADVISOR_CATEGORIES
from backend.services import compliance_hub as H
from backend.services.access import business_date
from backend.services.file_store import file_response, store_upload

router = APIRouter(prefix="/api/v1/compliance-hub", tags=["compliance-hub"])

READ = {"admin", "hr", "fin", "mgr", "wh", "operations_director", "regional_manager", "warehouse_manager", "ceo", "chair", "office_admin"}
ASK = {"admin", "hr", "fin", "mgr", "wh"}
FEES = {"admin", "fin", "ceo", "chair"}


def _read(user: User) -> None:
    if user.role not in READ:
        raise HTTPException(403, "无权查看")


def _admin(user: User) -> None:
    if user.role not in {"admin", "office_admin"}:
        raise HTTPException(403, "只有行政（管理员）可以维护服务商")


def _can_edit(user: User, o: ComplianceObligation) -> bool:
    return user.role in {"admin", "office_admin"} or (user.role in {"hr", "fin", "mgr"} and H.DEPT_ROLE.get(o.owner_dept) == user.role)


def _get(db: Session, oid: int) -> ComplianceObligation:
    o = db.get(ComplianceObligation, oid)
    if o is None:
        raise HTTPException(404, "必须项不存在")
    return o


def _log(db: Session, user: User, o: ComplianceObligation, kind: str, note: Optional[str], on: Optional[date] = None,
         files: Optional[list[int]] = None, request_id: Optional[int] = None) -> None:
    db.add(ComplianceEvent(obligation_id=o.id, kind=kind, event_date=on or business_date(), note=(note or "").strip() or None,
                           file_ids=json.dumps(files or []), workflow_request_id=request_id, created_by=user.display_name))
    db.add(AuditLog(username=user.username, user_display=user.display_name, action=f"compliance_{kind}",
                    target_table="compliance_obligations", target_id=str(o.id), detail=f"{o.code}: {(note or '')[:300]}"))


def _obl_dict(db: Session, o: ComplianceObligation, today: date) -> dict:
    card = H.contact_card(H.advisor_for(db, o), o.advisor_category)
    last = db.scalar(select(ComplianceEvent).where(ComplianceEvent.obligation_id == o.id, ComplianceEvent.kind == "done")
                     .order_by(ComplianceEvent.event_date.desc(), ComplianceEvent.id.desc()).limit(1))
    return {"id": o.id, "code": o.code, "category": o.category, "category_label": ADVISOR_CATEGORIES.get(o.category, {}).get("label"),
            "title": o.title, "legal_basis": o.legal_basis, "frequency": o.frequency, "frequency_label": H.FREQUENCIES.get(o.frequency),
            "owner_dept": o.owner_dept, "owner_label": H.DEPTS.get(o.owner_dept), "advisor_category": o.advisor_category,
            "advisor_id": o.advisor_id, "advisor": card, "applies_if": o.applies_if, "how_to": o.how_to, "evidence": o.evidence,
            "sources": o.sources, "next_due": o.next_due, "days_left": (o.next_due - today).days if o.next_due else None,
            "last_done": o.last_done, "last_evidence": json.loads(last.file_ids or "[]") if last else [],
            "status": o.status, "na_reason": o.na_reason, "notes": o.notes}


@router.get("/meta")
def meta(user: User = Depends(get_current_user)):
    _read(user)
    return {"categories": ADVISOR_CATEGORIES, "frequencies": H.FREQUENCIES, "depts": H.DEPTS,
            "is_admin": user.role == "admin", "can_ask": user.role in ASK, "today": business_date()}


@router.get("/playbooks")
def playbooks(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """应急流程: what to do in an inspection, accident, strike, late wages, extra workload, a claim, late customer payments."""
    _read(user)
    return H.playbooks(db)


@router.get("/obligations")
def obligations(category: Optional[str] = None, dept: Optional[str] = None, user: User = Depends(get_current_user),
                db: Session = Depends(get_db)):
    _read(user)
    stmt = select(ComplianceObligation).order_by(ComplianceObligation.category, ComplianceObligation.id)
    if category:
        stmt = stmt.where(ComplianceObligation.category == category)
    if dept:
        stmt = stmt.where(ComplianceObligation.owner_dept == dept)
    today = business_date()
    rows = [{**_obl_dict(db, o, today), "can_edit": _can_edit(user, o)} for o in db.scalars(stmt).all()]
    summary = {"total": len(rows), "na": sum(r["status"] == "na" for r in rows),
               "overdue": sum(1 for r in rows if r["status"] != "na" and r["days_left"] is not None and r["days_left"] < 0),
               "due_30": sum(1 for r in rows if r["status"] != "na" and r["days_left"] is not None and 0 <= r["days_left"] <= 30),
               "not_set_up": sum(1 for r in rows if r["status"] == "open" and r["last_done"] is None),
               "no_advisor": sum(1 for r in rows if r["status"] != "na" and r["advisor"]["missing"] and r["advisor_category"])}
    return {"summary": summary, "rows": rows}


class ObligationUpdate(BaseModel):
    owner_dept: Optional[str] = Field(None, pattern=r"^(admin|hr|fin|ops)$")
    next_due: Optional[date] = None
    clear_due: bool = False
    advisor_id: Optional[int] = None
    clear_advisor: bool = False
    status: Optional[str] = Field(None, pattern=r"^(open|ok|na)$")
    na_reason: Optional[str] = Field(None, max_length=300)
    notes: Optional[str] = Field(None, max_length=4000)
    how_to: Optional[str] = Field(None, max_length=4000)
    evidence: Optional[str] = Field(None, max_length=2000)
    sources: Optional[str] = Field(None, max_length=2000)


@router.put("/obligations/{oid}")
def update_obligation(oid: int, body: ObligationUpdate, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    o = _get(db, oid)
    if not _can_edit(user, o):
        raise HTTPException(403, "只有行政或负责部门可以修改")
    if body.owner_dept and user.role != "admin":
        raise HTTPException(403, "负责部门只能由行政调整")
    if body.status == "na" and not (body.na_reason or o.na_reason):
        raise HTTPException(400, "标记为「不适用」请写明原因（例如：没有派遣业务）")
    changes = []
    for k in ("owner_dept", "next_due", "status", "na_reason", "notes", "how_to", "evidence", "sources"):
        v = getattr(body, k)
        if v is not None and v != getattr(o, k):
            setattr(o, k, v.strip() if isinstance(v, str) else v)
            changes.append(k)
    if body.clear_due:
        o.next_due = None
        changes.append("next_due")
    if body.advisor_id is not None:
        a = db.get(ExternalAdvisor, body.advisor_id)
        if a is None:
            raise HTTPException(404, "服务商不存在")
        o.advisor_id = a.id
        changes.append("advisor")
    if body.clear_advisor:
        o.advisor_id = None
        changes.append("advisor")
    o.updated_by = user.display_name
    _log(db, user, o, "setup", "修改：" + "、".join(changes) if changes else "无变化")
    db.commit()
    return _obl_dict(db, o, business_date())


@router.post("/files", status_code=201)
async def upload(file: UploadFile = File(...), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Evidence or contract file; referenced afterwards by a completion or an advisor."""
    if user.role not in ASK:
        raise HTTPException(403, "无权上传")
    blob = await store_upload(db, file, user.display_name)
    db.commit()
    return {"id": blob.id, "filename": blob.filename}


def _check_files(db: Session, user: User, ids: list[int]) -> None:
    for fid in ids:
        blob = db.get(FileBlob, fid)
        if blob is None or blob.uploaded_by != user.display_name:
            raise HTTPException(400, "凭证文件无效，请重新上传")


class DoneIn(BaseModel):
    done_on: Optional[date] = None
    note: Optional[str] = Field(None, max_length=4000)
    file_ids: list[int] = Field(default_factory=list, max_length=20)


@router.post("/obligations/{oid}/done")
def mark_done(oid: int, body: DoneIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Completed (with evidence): recurring items move to their next due date; one-off items are fulfilled."""
    o = _get(db, oid)
    if not _can_edit(user, o):
        raise HTTPException(403, "只有行政或负责部门可以登记完成")
    on = body.done_on or business_date()
    if on > business_date():
        raise HTTPException(400, "完成日期不能是以后")
    _check_files(db, user, body.file_ids)
    if not body.file_ids and not (body.note or "").strip():
        raise HTTPException(400, "请上传凭证，或写明完成情况（例如回执号）")
    o.last_done = on
    o.next_due = H.next_after(o, on)
    o.status = "ok"
    o.updated_by = user.display_name
    _log(db, user, o, "done", body.note, on, body.file_ids)
    db.commit()
    return _obl_dict(db, o, business_date())


class NoteIn(BaseModel):
    note: str = Field(min_length=1, max_length=4000)
    file_ids: list[int] = Field(default_factory=list, max_length=20)


@router.post("/obligations/{oid}/notes", status_code=201)
def add_note(oid: int, body: NoteIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Contact with the advisor, a letter from an authority, an interim step."""
    o = _get(db, oid)
    if user.role not in ASK:
        raise HTTPException(403, "无权记录")
    _check_files(db, user, body.file_ids)
    _log(db, user, o, "note", body.note, files=body.file_ids)
    db.commit()
    return {"ok": True}


@router.get("/obligations/{oid}/events")
def events(oid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _read(user)
    _get(db, oid)
    rows = db.scalars(select(ComplianceEvent).where(ComplianceEvent.obligation_id == oid)
                      .order_by(ComplianceEvent.created_at.desc(), ComplianceEvent.id.desc()).limit(200)).all()
    out = []
    for e in rows:
        ids = json.loads(e.file_ids or "[]")
        names = {b.id: b.filename for b in db.scalars(select(FileBlob).where(FileBlob.id.in_(ids))).all()} if ids else {}
        out.append({"id": e.id, "kind": e.kind, "date": e.event_date, "note": e.note, "by": e.created_by,
                    "workflow_request_id": e.workflow_request_id, "files": [{"id": i, "name": names.get(i, str(i))} for i in ids]})
    return out


@router.get("/files/{file_id}")
def get_file(file_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Only files attached to an obligation record or an advisor contract."""
    _read(user)
    token = f"{file_id}"
    used = any(file_id in json.loads(x or "[]") for x in db.scalars(select(ComplianceEvent.file_ids).where(
        ComplianceEvent.file_ids.contains(token))).all())
    if not used and user.role in FEES:
        used = any(file_id in json.loads(x or "[]") for x in db.scalars(select(ExternalAdvisor.contract_file_ids).where(
            ExternalAdvisor.contract_file_ids.contains(token))).all())
    blob = db.get(FileBlob, file_id) if used else None
    if blob is None:
        raise HTTPException(404, "文件不存在")
    return file_response(blob, inline=True)


# ── 服务商 ────────────────────────────────────────────────────────────────
def _adv_dict(a: ExternalAdvisor, user: User) -> dict:
    d = {"id": a.id, "category": a.category, "category_label": ADVISOR_CATEGORIES.get(a.category, {}).get("label"),
         "firm": a.firm, "contact_person": a.contact_person, "phone": a.phone, "email": a.email, "address": a.address,
         "website": a.website, "languages": a.languages, "status": a.status, "is_primary": a.is_primary, "scope": a.scope,
         "contract_start": a.contract_start, "contract_end": a.contract_end, "notice_period": a.notice_period,
         "screening": json.loads(a.screening or "{}"), "score": a.score, "notes": a.notes}
    if user.role in FEES:
        d["fee_note"] = a.fee_note
        d["contract_file_ids"] = json.loads(a.contract_file_ids or "[]")
    return d


@router.get("/advisors")
def advisors(category: Optional[str] = None, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _read(user)
    stmt = select(ExternalAdvisor).order_by(ExternalAdvisor.category, ExternalAdvisor.is_primary.desc(), ExternalAdvisor.score.desc())
    if category:
        stmt = stmt.where(ExternalAdvisor.category == category)
    return [_adv_dict(a, user) for a in db.scalars(stmt).all()]


class AdvisorIn(BaseModel):
    category: str
    firm: str = Field(min_length=2, max_length=200)
    contact_person: Optional[str] = Field(None, max_length=120)
    phone: Optional[str] = Field(None, max_length=60)
    email: Optional[str] = Field(None, max_length=160)
    address: Optional[str] = Field(None, max_length=300)
    website: Optional[str] = Field(None, max_length=200)
    languages: Optional[str] = Field(None, max_length=100)
    status: str = Field("candidate", pattern=r"^(candidate|quoted|contracted|ended)$")
    scope: Optional[str] = Field(None, max_length=4000)
    fee_note: Optional[str] = Field(None, max_length=4000)
    contract_start: Optional[date] = None
    contract_end: Optional[date] = None
    notice_period: Optional[str] = Field(None, max_length=100)
    screening: dict = Field(default_factory=dict)
    contract_file_ids: list[int] = Field(default_factory=list, max_length=20)
    notes: Optional[str] = Field(None, max_length=4000)


def _apply(db: Session, a: ExternalAdvisor, body: AdvisorIn, user: User) -> None:
    if body.category not in ADVISOR_CATEGORIES:
        raise HTTPException(400, "未知的服务商类别")
    questions = {k for k, _ in ADVISOR_CATEGORIES[body.category]["questions"]}
    clean, scores = {}, []
    for k, v in (body.screening or {}).items():
        if k not in questions or not isinstance(v, dict):
            continue
        answer = str(v.get("answer") or "").strip()[:1000]
        score = v.get("score")
        score = int(score) if isinstance(score, (int, float)) and 0 <= score <= 5 else None
        clean[k] = {"answer": answer, "score": score}
        if score is not None:
            scores.append(score)
    _check_files(db, user, [f for f in body.contract_file_ids if f not in json.loads(a.contract_file_ids or "[]")])
    for k in ("category", "firm", "contact_person", "phone", "email", "address", "website", "languages", "status", "scope",
              "fee_note", "contract_start", "contract_end", "notice_period", "notes"):
        v = getattr(body, k)
        setattr(a, k, v.strip() if isinstance(v, str) else v)
    a.screening = json.dumps(clean, ensure_ascii=False)
    a.score = round(sum(scores) / len(scores), 2) if scores else None
    a.contract_file_ids = json.dumps(body.contract_file_ids)
    if a.status == "ended":
        a.is_primary = False


@router.post("/advisors", status_code=201)
def create_advisor(body: AdvisorIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _admin(user)
    a = ExternalAdvisor(created_by=user.display_name)
    _apply(db, a, body, user)
    db.add(a)
    db.flush()
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="advisor_created",
                    target_table="external_advisors", target_id=str(a.id), detail=f"{a.category} {a.firm}"))
    db.commit()
    return _adv_dict(a, user)


@router.put("/advisors/{aid}")
def update_advisor(aid: int, body: AdvisorIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _admin(user)
    a = db.get(ExternalAdvisor, aid)
    if a is None:
        raise HTTPException(404, "服务商不存在")
    _apply(db, a, body, user)
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="advisor_updated",
                    target_table="external_advisors", target_id=str(a.id), detail=f"{a.category} {a.firm} {a.status}"))
    db.commit()
    return _adv_dict(a, user)


@router.post("/advisors/{aid}/primary")
def set_primary(aid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The responsible firm of its category: every obligation of the category routes to it (unless set otherwise)."""
    _admin(user)
    a = db.get(ExternalAdvisor, aid)
    if a is None:
        raise HTTPException(404, "服务商不存在")
    if a.status != "contracted":
        raise HTTPException(400, "只有已签约的服务商可以设为主责（先把状态改为「已签约」）")
    for other in db.scalars(select(ExternalAdvisor).where(ExternalAdvisor.category == a.category, ExternalAdvisor.id != a.id)).all():
        other.is_primary = False
    a.is_primary = True
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="advisor_primary",
                    target_table="external_advisors", target_id=str(a.id), detail=f"{a.category} → {a.firm}"))
    db.commit()
    return _adv_dict(a, user)


# ── 向行政提问 ─────────────────────────────────────────────────────────────
class AskIn(BaseModel):
    obligation_id: Optional[int] = None
    playbook: Optional[str] = Field(None, max_length=40)
    category: Optional[str] = None
    title: str = Field(min_length=2, max_length=200)
    question: str = Field(min_length=2, max_length=8000)
    priority: str = Field("normal", pattern=r"^(low|normal|high|urgent)$")
    due_date: Optional[date] = None
    handlers: Optional[list[str]] = Field(None, max_length=10)   # 行政 accounts to hand it to; empty = the whole 行政 role


@router.post("/ask", status_code=201)
def ask(body: AskIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Any department → a 行政 workflow request with the responsible advisor's contact; 行政 contacts them directly."""
    if user.role not in ASK:
        raise HTTPException(403, "当前账号不能发起行政流转")
    o = _get(db, body.obligation_id) if body.obligation_id else None
    category = (o.advisor_category if o else body.category) or ""
    if category not in ADVISOR_CATEGORIES:
        raise HTTPException(400, "请选择问题类别（税务、劳动法、保险……）")
    question = body.question
    if body.playbook:
        from backend.seed.playbooks import PLAYBOOKS
        p = next((x for x in PLAYBOOKS if x["key"] == body.playbook), None)
        if p is None:
            raise HTTPException(400, "未知的应急流程")
        question = f"【应急流程：{p['title']}】\n{question}"
    row, card = H.ask_admin(db, user, o, category, body.title, question, body.priority, body.due_date, body.handlers)
    if o:
        _log(db, user, o, "ask", f"向行政提问 {row.request_no}：{body.title}", request_id=row.id)
    db.commit()
    return {"request_id": row.id, "request_no": row.request_no, "advisor": card}
