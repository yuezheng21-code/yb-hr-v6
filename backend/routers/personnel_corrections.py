"""Two-person HR review, with limited-scope operational and payroll checks."""
from datetime import date
import hashlib
import json
from pathlib import Path
from typing import Literal, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.employee import Employee
from backend.models.hr_management import HRDataAccessLog
from backend.models.personnel import PersonnelApproval, EmployeeContract, EmployeeDocument, FileBlob
from backend.models.personnel_correction import PersonnelCorrection as Case, CorrectionStep as Step
from backend.models.user import User
from backend.services import personnel_corrections as flow
from backend.services.access import (business_date, require_permission, require_approval_permission,
                                     scoped_employees)
from backend.services.file_store import MAX_BYTES, file_response, normalize_upload_filename

router = APIRouter(prefix="/api/v1/personnel-corrections", tags=["personnel corrections"])
HR = {"admin", "hr"}
CHECKS = {"fin": "finance", "mgr": "operations", "wh": "operations"}
BASES = {"contract": {"misactivated", "manual"}, "termination": {"entry_error", "continuation", "manual"},
         "archive": {"replacement", "manual"}}


BLOCK_LABELS = {
    "legacy": "缺少原始快照", "changed": "合同、员工或薪酬资料已有变更", "paid": "涉及已锁工资月",
    "ended": "离职已完成或离职日期不匹配", "roster": "影响在职信息或存在既有离职日期",
    "contract": "合同已签署、已经开始或类型不适用", "inactive": "员工已非在职",
    "linked": "存在关联凭证或文件类别不适用",
}


class Decision(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    action: Literal["withdraw", "reject", "operations", "finance", "apply", "confirm_manual"]
    revision: int = Field(ge=1)
    note: str = Field(min_length=3, max_length=500)
    verified: bool = False


def access(user, *, hr=False):
    if user.role in HR:
        require_permission(user, "personnel.read")
        require_permission(user, "employees.write")
    elif not hr and user.role in CHECKS:
        require_permission(user, "hr.feed.finance.read" if user.role == "fin" else "changes.read")
    else:
        raise HTTPException(403, "无纠错权限")


def employee(db, user, eid, lock=False):
    stmt = scoped_employees(select(Employee).where(Employee.id == eid), user)
    emp = db.scalar(stmt.with_for_update() if lock else stmt)
    if emp is None:
        raise HTTPException(404, "没有这份记录")
    return emp


def view(c, emp, steps, user):
    completed = {step.action for step in steps}
    due = [] if c.kind == "archive" else [s for s in ("finance", "operations") if s not in completed]
    data = dict(id=c.id, employee_id=c.employee_id, name=emp.name, number=emp.emp_no, kind=c.kind,
                effective_date=c.effective_date, state=c.state, revision=c.revision, due=due,
                source_day=json.loads(c.preview).get("day"), subject=emp.user_id == user.id,
                created_at=c.created_at, mine=user.id == c.requested_by)
    if user.role not in HR:
        return {**data, "check": CHECKS[user.role]}
    return {**data, "basis": c.basis, "target": c.target_id, "reason": c.reason, "evidence": c.evidence,
            "preview": json.loads(c.preview), "attachment": bool(c.replacement_id), "new_document": c.new_document_id,
            "steps": [dict(action=s.action, at=s.at, actor=s.actor, note=s.note) for s in steps]}


@router.get("/targets/{employee_id}")
def targets(employee_id: int, response: Response, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    access(user, hr=True)
    response.headers["Cache-Control"] = "private, no-store"
    emp = employee(db, user, employee_id)
    used = select(Case.target_id).where(Case.employee_id == emp.id, Case.kind == "termination", Case.state == "applied")
    approvals = db.scalars(select(PersonnelApproval).where(
        PersonnelApproval.employee_id == emp.id, PersonnelApproval.approval_type == "termination",
        PersonnelApproval.status == "executed", ~PersonnelApproval.id.in_(used)).order_by(PersonnelApproval.id.desc()))
    contracts = db.scalars(select(EmployeeContract).where(EmployeeContract.employee_id == emp.id,
                          EmployeeContract.status == "active").order_by(EmployeeContract.id.desc()))
    documents = db.scalars(select(EmployeeDocument).where(EmployeeDocument.employee_id == emp.id,
                          EmployeeDocument.is_deleted.is_(False)).order_by(EmployeeDocument.id.desc()))
    return dict(today=business_date(),
                termination=[dict(id=a.id, label=json.loads(a.payload).get("last_day")) for a in approvals],
                contract=[dict(id=c.id, label=c.contract_no + " · " + str(c.start_date)) for c in contracts],
                archive=[dict(id=d.id, label=d.title) for d in documents])


@router.get("")
def inbox(response: Response, employee_id: Optional[int] = None, closed: bool = False, page: int = Query(1, ge=1),
          user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    access(user)
    response.headers["Cache-Control"] = "private, no-store"
    stmt = scoped_employees(select(Case, Employee).join(Employee, Employee.id == Case.employee_id), user)
    if employee_id is not None:
        stmt = stmt.where(Case.employee_id == employee_id)
    if user.role not in HR:
        stmt = stmt.where(Case.kind != "archive", Case.state == "pending",
                          ~select(Step.id).where(Step.case_id == Case.id, Step.action == CHECKS[user.role]).exists())
    else:
        stmt = stmt.where(Case.state != "pending" if closed else Case.state == "pending")
    rows = db.execute(stmt.order_by(Case.id.desc() if closed else Case.id).offset(25*(page-1)).limit(26)).all()
    grouped = {c.id: [] for c, _ in rows[:25]}
    if grouped:
        for step in db.scalars(select(Step).where(Step.case_id.in_(grouped)).order_by(Step.id)):
            grouped[step.case_id].append(step)
    return {"items": [view(c, emp, grouped[c.id], user) for c, emp in rows[:25]], "more": len(rows) > 25}


def record(db, c, user, action, note):
    db.add(Step(case_id=c.id, actor_id=user.id, actor=user.username, action=action, note=note))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "操作重复，请刷新")
    return dict(id=c.id, state=c.state)


@router.post("", status_code=201)
async def request_change(employee_id: int = Form(...), kind: str = Form(...), target: int = Form(...),
                         basis: str = Form(...), reason: str = Form(...), evidence: str = Form(...),
                         effective_date: date = Form(...), file: Optional[UploadFile] = File(None),
                         user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    access(user, hr=True)
    if basis not in BASES.get(kind, set()) or not 3 <= len(reason.strip()) <= 500 or not 3 <= len(evidence.strip()) <= 160:
        raise HTTPException(422, "请核对纠错类型、原因和凭证编号")
    if (file is not None) != (basis == "replacement"):
        raise HTTPException(422, "仅替换档案时需要一份新附件")
    emp = employee(db, user, employee_id, True)
    row = flow.target_row(db, emp, kind, target)
    preview = flow.preview(db, emp, kind, row, basis)
    if preview["blocks"] and basis != "manual":
        raise HTTPException(409, {"code": "manual_required", "reasons": preview["blocks"],
                                  "message": "、".join(BLOCK_LABELS[b] for b in preview["blocks"])})
    c = Case(employee_id=emp.id, target_id=target, kind=kind, basis=basis, reason=reason.strip(),
             evidence=evidence.strip(), requested_by=user.id, open_key=f"{kind}:{target}",
             effective_date=effective_date, preview=flow.pack(preview))
    if file:
        data = await file.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise HTTPException(413, "文件超过 15 MB")
        name = normalize_upload_filename(file.filename or "")
        ext = Path(name).suffix.lower()
        typ = {".pdf": (b"%PDF-", "application/pdf"), ".png": (b"\x89PNG\r\n\x1a\n", "image/png"),
               ".jpg": (b"\xff\xd8\xff", "image/jpeg"), ".jpeg": (b"\xff\xd8\xff", "image/jpeg")}.get(ext)
        if not typ or not data.startswith(typ[0]):
            raise HTTPException(422, "请上传格式正确的 PDF、PNG 或 JPEG")
        digest = hashlib.sha256(data).hexdigest()
        if db.get(FileBlob, row.file_id).sha256 == digest:
            raise HTTPException(409, "与原文件相同")
        # Never publish a proposed copy to the personnel file before review.
        blob = FileBlob(data=data, sha256=digest, size=len(data), filename=name,
                        content_type=typ[1], uploaded_by=user.username)
        db.add(blob)
        db.flush()
        c.replacement_id = blob.id
    db.add(c)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "该记录已有纠错单")
    return record(db, c, user, "request", c.reason)


@router.get("/{case_id}/attachment")
def attachment(case_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    access(user, hr=True)
    c = db.get(Case, case_id)
    if not c or not c.replacement_id or c.state != "pending":
        raise HTTPException(404, "附件不可用")
    employee(db, user, c.employee_id)
    blob = db.get(FileBlob, c.replacement_id)
    response = file_response(blob, inline=False)
    response.headers["Cache-Control"] = "private, no-store"
    db.add(HRDataAccessLog(actor=user.display_name or user.username, department="personnel",
                           purpose=f"correction_download:{case_id}", record_count=1,
                           fields_json=json.dumps(["replacement_id"])))
    db.commit()
    return response


@router.post("/{case_id}/decision")
def decide(case_id: int, body: Decision, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    access(user)
    eid = db.scalar(select(Case.employee_id).where(Case.id == case_id))
    emp = employee(db, user, eid, True)
    c = db.scalar(select(Case).where(Case.id == case_id).with_for_update())
    action = body.action
    if user.role not in HR and (action != CHECKS[user.role] or c.kind == "archive"):
        raise HTTPException(403, "无权办理")
    if c.state != "pending" or c.revision != body.revision:
        raise HTTPException(409, "记录已变化，请刷新")
    if (action == "withdraw") != (user.id == c.requested_by):
        raise HTTPException(403, "申请人只能撤回，不能复核")
    if action != "withdraw" and user.id == emp.user_id:
        raise HTTPException(403, "不能复核本人的档案")
    if action not in ("withdraw", "reject") and not body.verified:
        raise HTTPException(422, "请确认已核实相关凭证")
    if action in ("apply", "confirm_manual", "reject"):
        if c.kind == "termination":
            require_approval_permission(user, "termination")
        else:
            require_permission(user, "personnel.approve")
    if action in ("finance", "operations") and user.role not in ("admin", "fin", "wh", "mgr"):
        raise HTTPException(403, "请对应部门复核")
    # Also serialize SQLite submissions, where SELECT FOR UPDATE is ignored.
    changed = db.execute(update(Case).where(Case.id == c.id, Case.revision == body.revision,
                         Case.state == "pending").values(revision=Case.revision+1))
    if changed.rowcount != 1:
        raise HTTPException(409, "已有人办理，请刷新")
    done = set(db.scalars(select(Step.action).where(Step.case_id == c.id)))
    if action in ("reject", "withdraw"):
        c.state, c.open_key = ("rejected" if action == "reject" else "withdrawn"), None
        if c.replacement_id:
            blob = db.get(FileBlob, c.replacement_id)
            c.replacement_id = None
            db.flush()
            db.delete(blob)
    elif action in ("operations", "finance"):
        if action in done or c.kind == "archive":
            raise HTTPException(409, "没有这项复核任务")
    else:
        if c.kind != "archive" and not {"finance", "operations"} <= done:
            raise HTTPException(409, "请先完成财务和运营复核")
        if action == "confirm_manual":
            if c.basis != "manual":
                raise HTTPException(409, "仅人工单可登记外部处理结果")
            c.state, c.open_key = "confirmed", None
        else:
            target = flow.target_row(db, emp, c.kind, c.target_id)
            latest = flow.preview(db, emp, c.kind, target, c.basis)
            if latest["blocks"] or latest != json.loads(c.preview):
                raise HTTPException(409, "依据已变化或需要人工办理，请重新核对")
            flow.restore(db, emp, c, target, user)
            c.state = "applied"
        flow.log_outcome(db, emp, c, user)
    return record(db, c, user, action, body.note)
