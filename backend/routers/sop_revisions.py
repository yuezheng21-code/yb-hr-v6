"""SOP revisions, bindings and paper acknowledgements (P0-5), next to the SOP library in /api/v1/personnel.

POST /sop/{id}/publish                 the working copy becomes the next immutable revision (minor / major / safety)
GET  /sop/{id}/revisions               history: number, label, SHA-256, class, who / when, acknowledgements per revision
GET  /sop/{id}/revisions/{rid}         one revision's snapshot (text, file, images)
GET|POST /sop/{id}/bindings            which work packages / operation types the SOP applies to (dispatch gate)
DELETE /sop/{id}/bindings/{bid}
GET  /sop/{id}/ack-status              who of the people concerned has acknowledged the revision that counts
POST /sop/{id}/paper-ack               a team leader records a signed paper sheet for a worker (with or without account)
GET  /sop/{id}/acks/{aid}/evidence     the signed sheet
"""
from __future__ import annotations

from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.audit_log import AuditLog
from backend.models.employee import Employee
from backend.models.personnel import FileBlob, SopAck, SopDocument
from backend.models.qualification import SopBinding, SopRevision
from backend.models.user import User
from backend.services import sop_revisions as sr
from backend.services.access import business_date, require_team_member, site_warehouse_codes, team_leader_scope
from backend.services.file_store import blob_meta, file_response, store_upload
from backend.services.qualification import qualification_changed

router = APIRouter(prefix="/api/v1/personnel", tags=["sop revisions"])

SOP_EDIT_ROLES = {"admin", "hr", "mgr"}   # same as routers.personnel
# who records a paper acknowledgement (signed sheet) for people on site
PAPER_ACK_ROLES = SOP_EDIT_ROLES | {"team_leader", "warehouse_manager", "wh", "sup", "operations_director", "regional_manager"}


def _actor(user: User) -> str:
    return user.display_name or user.username


def _editor(user: User) -> None:
    if user.role not in SOP_EDIT_ROLES:
        raise HTTPException(403, "只有人事、管理人员和管理员可以维护 SOP")


def _sop(db: Session, sop_id: int) -> SopDocument:
    s = db.get(SopDocument, sop_id)
    if s is None:
        raise HTTPException(404, "SOP 不存在")
    sr.backfill_legacy(db, [s.id])
    return s


class PublishIn(BaseModel):
    change_class: str = Field(pattern=r"^(minor|major|safety)$")
    note: Optional[str] = Field(default=None, max_length=500)


@router.post("/sop/{sop_id}/publish", status_code=201)
def publish_sop(sop_id: int, body: PublishIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The draft becomes the next revision. minor: earlier acknowledgements stay valid; major / safety: everyone
    concerned must acknowledge again before they can be dispatched to bound work (safety: a new written
    Unterweisung — record the signed sheet with paper-ack)."""
    _editor(user)
    s = _sop(db, sop_id)
    if body.change_class != "minor" and not (body.note or "").strip():
        raise HTTPException(400, "大改 / 安全相关的版本请写明改了什么（员工重新确认时会看到）")
    rev = sr.publish(db, s, _actor(user), body.change_class, body.note)
    db.add(AuditLog(username=user.username, user_display=_actor(user), action="sop_revision_published", target_table="sop_documents",
                    target_id=str(s.id), detail=f"{rev.sop_code} 第 {rev.revision_no} 版（{sr.CHANGE_CLASS_LABELS[rev.change_class]}）"
                                                f" SHA-256 {rev.content_sha256[:16]}…" + (f"：{rev.change_note}" if rev.change_note else "")))
    db.commit()
    if rev.change_class in sr.REACK_CLASSES:
        qualification_changed(db, _people_concerned(db, s, None))
    return sr.revision_dict(rev)


@router.get("/sop/{sop_id}/revisions")
def list_revisions(sop_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _editor(user)
    s = _sop(db, sop_id)
    db.commit()
    revs = sr.revisions(db, s.id)
    base = sr.ack_baseline(db, s.id)
    acks = dict(db.execute(select(SopAck.revision_id, func.count(SopAck.id)).where(SopAck.sop_id == s.id)
                           .group_by(SopAck.revision_id)).all())
    current = revs[-1] if revs else None
    return {"sop_id": s.id, "sop_code": sr.sop_code(s), "draft_sha256": sr.draft_hash(db, s),
            "draft_dirty": current is None or sr.draft_hash(db, s) != current.content_sha256,
            "ack_revision_no": base.revision_no if base else None,
            "bindings": [_binding_dict(db, b) for b in db.scalars(select(SopBinding).where(SopBinding.sop_id == s.id)).all()],
            "revisions": [{**sr.revision_dict(r), "ack_count": acks.get(r.id, 0), "is_current": current is not None and r.id == current.id,
                           "file": blob_meta(db.get(FileBlob, r.file_id)) if r.file_id else None}
                          for r in reversed(revs)]}


@router.get("/sop/{sop_id}/revisions/{revision_id}")
def get_revision(sop_id: int, revision_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _editor(user)
    rev = db.get(SopRevision, revision_id)
    if rev is None or rev.sop_id != sop_id:
        raise HTTPException(404, "版本不存在")
    out = sr.revision_dict(rev, with_content=True)
    out["file"] = blob_meta(db.get(FileBlob, rev.file_id)) if rev.file_id else None
    return out


# ── bindings ────────────────────────────────────────────────────────────────

def _binding_dict(db: Session, b: SopBinding) -> dict:
    from backend.models.domain import WorkPackage
    from backend.models.operation import OperationType
    pkg = db.get(WorkPackage, b.work_package_id) if b.work_package_id else None
    op = db.get(OperationType, b.operation_type_id) if b.operation_type_id else None
    return {"id": b.id, "sop_id": b.sop_id, "work_package_id": b.work_package_id, "operation_type_id": b.operation_type_id,
            "package_no": pkg.package_no if pkg else None, "package_name": pkg.name if pkg else None,
            "warehouse_code": pkg.warehouse_code if pkg else None, "delivery_model": pkg.delivery_model if pkg else None,
            "operation_code": op.code if op else None, "operation_name": op.name if op else None,
            "created_by": b.created_by, "created_at": b.created_at.isoformat() if b.created_at else None}


class BindingIn(BaseModel):
    work_package_id: Optional[int] = Field(default=None, ge=1)
    operation_type_id: Optional[int] = Field(default=None, ge=1)


@router.get("/sop/{sop_id}/bindings")
def list_bindings(sop_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _editor(user)
    return [_binding_dict(db, b) for b in db.scalars(select(SopBinding).where(SopBinding.sop_id == sop_id).order_by(SopBinding.id)).all()]


@router.post("/sop/{sop_id}/bindings", status_code=201)
def add_binding(sop_id: int, body: BindingIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Bind to a work package, an operation type, or both (then it applies only to that operation in that package).
    From then on dispatching to such work needs the acknowledgement of the current revision."""
    from backend.models.domain import WorkPackage
    from backend.models.operation import OperationType
    _editor(user)
    s = _sop(db, sop_id)
    if not s.is_active:
        raise HTTPException(409, "停用的 SOP 不能绑定")
    if not body.work_package_id and not body.operation_type_id:
        raise HTTPException(400, "请选择工作包或作业类型")
    if body.work_package_id and db.get(WorkPackage, body.work_package_id) is None:
        raise HTTPException(404, "工作包不存在")
    if body.operation_type_id and db.get(OperationType, body.operation_type_id) is None:
        raise HTTPException(404, "作业类型不存在")
    if sr.current_revision(db, s.id) is None:
        raise HTTPException(409, "这份 SOP 还没有发布的版本，先发布再绑定")
    dup = db.scalar(select(SopBinding).where(SopBinding.sop_id == s.id,
                                             SopBinding.work_package_id.is_(None) if not body.work_package_id else SopBinding.work_package_id == body.work_package_id,
                                             SopBinding.operation_type_id.is_(None) if not body.operation_type_id else SopBinding.operation_type_id == body.operation_type_id))
    if dup is not None:
        raise HTTPException(409, "已经绑定过了")
    b = SopBinding(sop_id=s.id, work_package_id=body.work_package_id, operation_type_id=body.operation_type_id, created_by=_actor(user))
    db.add(b)
    db.flush()
    out = _binding_dict(db, b)
    db.add(AuditLog(username=user.username, user_display=_actor(user), action="sop_bound", target_table="sop_documents", target_id=str(s.id),
                    detail=f"{sr.sop_code(s)} 绑定到 {out['package_no'] or '所有工作包'} / {out['operation_name'] or '所有作业类型'}"))
    db.commit()
    qualification_changed(db, _people_concerned(db, s, None))
    return out


@router.delete("/sop/{sop_id}/bindings/{binding_id}")
def remove_binding(sop_id: int, binding_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _editor(user)
    b = db.get(SopBinding, binding_id)
    if b is None or b.sop_id != sop_id:
        raise HTTPException(404, "绑定不存在")
    out = _binding_dict(db, b)
    db.delete(b)
    db.add(AuditLog(username=user.username, user_display=_actor(user), action="sop_unbound", target_table="sop_documents", target_id=str(sop_id),
                    detail=f"解除绑定 {out['package_no'] or '所有工作包'} / {out['operation_name'] or '所有作业类型'}"))
    db.commit()
    return {"ok": True}


# ── acknowledgement status and paper acknowledgements ───────────────────────

def _people_concerned(db: Session, s: SopDocument, user: Optional[User], day: Optional[date] = None) -> list[int]:
    """Employees the SOP applies to: placed today on a bound work package; with a binding to an operation type (or no
    binding at all) everyone active. Limited to what the account may see (team leader: their people; a site-bound
    account: people of its sites)."""
    from backend.models.domain import WorkAssignment
    from backend.routers.clock import employee_site_codes
    day = day or business_date()
    bindings = db.scalars(select(SopBinding).where(SopBinding.sop_id == s.id)).all()
    package_ids = {b.work_package_id for b in bindings if b.work_package_id and not b.operation_type_id}
    everyone = not bindings or any(b.operation_type_id for b in bindings)
    stmt = select(Employee).where(Employee.status == "active")
    if not everyone:
        placed = select(WorkAssignment.employee_id).where(
            WorkAssignment.work_package_id.in_(package_ids or [-1]), WorkAssignment.status.in_(("planned", "active")),
            WorkAssignment.effective_from <= day, or_(WorkAssignment.effective_until.is_(None), WorkAssignment.effective_until >= day))
        stmt = stmt.where(Employee.id.in_(placed))
    people = db.scalars(stmt.order_by(Employee.name)).all()
    if user is None:
        return [e.id for e in people]
    scope = team_leader_scope(db, user)
    if scope is not None:
        return [e.id for e in people if e.id in scope["employee_ids"]]
    sites = site_warehouse_codes(db, user)
    if sites is None:
        return [e.id for e in people]
    return [e.id for e in people if employee_site_codes(db, e, day) & set(sites)]


def _require_may_record(db: Session, user: User, employee: Employee) -> None:
    from backend.routers.clock import employee_site_codes
    if user.role not in PAPER_ACK_ROLES:
        raise HTTPException(403, "只有组长、驻仓经理、人事和管理人员可以录入纸面确认")
    require_team_member(db, user, [employee.id])
    sites = site_warehouse_codes(db, user)
    if sites is not None and team_leader_scope(db, user) is None and not (employee_site_codes(db, employee) & set(sites)):
        raise HTTPException(403, "这个员工不在你负责的仓库")


@router.get("/sop/{sop_id}/ack-status")
def ack_status(sop_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Per person concerned: acknowledged the revision that counts (or a later one)? how (own account / paper)?"""
    if user.role not in PAPER_ACK_ROLES:
        raise HTTPException(403, "无权查看确认情况")
    s = _sop(db, sop_id)
    db.commit()
    rev = sr.current_revision(db, s.id)
    base = sr.ack_baseline(db, s.id)
    rows = []
    for emp_id in _people_concerned(db, s, user):
        e = db.get(Employee, emp_id)
        nos = sr.acked_revision_nos(db, s.id, e)
        last = db.scalar(select(SopAck).where(SopAck.sop_id == s.id, SopAck.revision_id.is_not(None),
                                              or_(SopAck.employee_id == e.id, SopAck.user_id == (e.user_id or -1)))
                         .order_by(SopAck.acked_at.desc()).limit(1))
        rows.append({"employee_id": e.id, "emp_no": e.emp_no, "name": e.name, "has_account": bool(e.user_id),
                     "acked": bool(base) and any(n >= base.revision_no for n in nos),
                     "acked_revision_no": max(nos) if nos else None,
                     "last_method": (last.method or "self") if last else None,
                     "last_at": last.acked_at.isoformat() if last and last.acked_at else None})
    return {"sop_id": s.id, "sop_code": sr.sop_code(s), "revision": sr.revision_dict(rev),
            "ack_revision_no": base.revision_no if base else None,
            "people": sorted(rows, key=lambda r: (r["acked"], r["name"]))}


@router.post("/sop/{sop_id}/paper-ack", status_code=201)
async def paper_ack(sop_id: int, employee_id: int = Form(...), revision_id: Optional[int] = Form(None),
                    note: Optional[str] = Form(None), file: UploadFile = File(...),
                    user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """A worker signed the SOP on paper (no system account, or a safety Unterweisung): the leader uploads the signed
    sheet; it counts like the worker's own acknowledgement of that revision."""
    s = _sop(db, sop_id)
    if not s.is_active:
        raise HTTPException(409, "SOP 已停用")
    e = db.get(Employee, employee_id)
    if e is None or e.status != "active":
        raise HTTPException(404, "员工不存在或已停用")
    _require_may_record(db, user, e)
    rev = db.get(SopRevision, revision_id) if revision_id else sr.current_revision(db, s.id)
    if rev is None or rev.sop_id != s.id:
        raise HTTPException(404, "版本不存在")
    base = sr.ack_baseline(db, s.id)
    if base is not None and rev.revision_no < base.revision_no:
        raise HTTPException(409, f"第 {rev.revision_no} 版已经不算数：请让员工签第 {base.revision_no} 版或之后的版本")
    if not file or not file.filename:
        raise HTTPException(400, "请上传签字页的照片或扫描件")
    blob = await store_upload(db, file, _actor(user))
    ack, created = sr.record_ack(db, s, rev, display_name=e.name, user_id=e.user_id, employee=e, method="paper",
                                 recorded_by=_actor(user), evidence_file_id=blob.id)
    db.add(AuditLog(username=user.username, user_display=_actor(user), action="sop_paper_ack", target_table="sop_acks", target_id=str(ack.id),
                    detail=f"{e.name}（{e.emp_no}）纸面确认 {rev.sop_code} 第 {rev.revision_no} 版" + (f"：{note.strip()[:200]}" if note and note.strip() else "")
                           + ("" if created else "（已有确认，补充签字页）")))
    db.commit()
    qualification_changed(db, [e.id])
    return {"id": ack.id, "created": created, "employee_id": e.id, "revision": sr.revision_dict(rev), "method": ack.method,
            "recorded_by": ack.recorded_by, "evidence": blob_meta(blob)}


@router.get("/sop/{sop_id}/acks/{ack_id}/evidence")
def ack_evidence(sop_id: int, ack_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if user.role not in PAPER_ACK_ROLES:
        raise HTTPException(403, "无权查看签字页")
    ack = db.get(SopAck, ack_id)
    if ack is None or ack.sop_id != sop_id or not ack.evidence_file_id:
        raise HTTPException(404, "签字页不存在")
    if ack.employee_id and user.role not in SOP_EDIT_ROLES:
        e = db.get(Employee, ack.employee_id)
        if e is not None:
            _require_may_record(db, user, e)
    return file_response(db.get(FileBlob, ack.evidence_file_id), inline=True)
