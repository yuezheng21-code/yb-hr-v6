"""入职材料 /api/v1/onboarding-docs (services/onboarding_docs): the items are handed in by the person on the phone, or for
the person by the manager of their site or by HR; HR checks them. The values and files are personnel data: only HR (the
roles that read the personnel file) gets them back — who hands in for someone types them and does not see them again."""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path
from typing import Optional

from fastapi import Response, APIRouter, Depends, File, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.employee import Employee
from backend.models.onboarding_docs import OnboardingCase
from backend.models.user import User
from backend.routers.clock import _resolve_employee
from backend.services import onboarding_docs as flow
from backend.services.access import business_date, require_permission, scoped_employees
from backend.models.personnel import FileBlob
from backend.services.file_store import MAX_BYTES, file_response, normalize_upload_filename, store_bytes
from backend.services.onboarding_queue import QueueFilter, inbox

router = APIRouter(prefix="/api/v1/onboarding-docs", tags=["onboarding documents"])


class SubmitIn(BaseModel):
    values: dict = Field(default_factory=dict)
    remark: Optional[str] = Field(default=None, max_length=500)


class AcceptIn(BaseModel):
    values: Optional[dict] = None                     # HR's corrections, or the whole entry when HR does it for the person
    work_allowed: Optional[str] = None                # permit only: yes / restricted / no
    restriction: Optional[str] = Field(default=None, max_length=300)


class NoteIn(BaseModel):
    note: str = Field(min_length=1, max_length=500)


class StartIn(BaseModel):
    employee_id: int = Field(gt=0)


async def _attach(db, case, code, files, actor):
    """Validate the entire selection before any storage writes. Scope deduplication to this item."""
    item = flow._open_item(db, case, code)
    if not flow.ITEMS[code].get("files"):
        raise HTTPException(400, "这一项不需要上传文件")
    if item.status in flow.DONE:
        raise HTTPException(409, "这一项已经办完，不能再改")
    ids = flow._load(item.file_ids, [])
    if len(files) + len(ids) > flow.MAX_FILES:
        raise HTTPException(400, f"每一项最多 {flow.MAX_FILES} 个文件")
    seen = set(db.scalars(select(FileBlob.sha256).where(FileBlob.id.in_(ids)))) if ids else set()
    signatures = {".pdf": b"%PDF", ".jpg": b"\xff\xd8\xff", ".jpeg": b"\xff\xd8\xff", ".png": b"\x89PNG"}
    batch = []
    for upload in files:
        name = normalize_upload_filename(upload.filename or "file")
        ext = Path(name).suffix.lower()
        if ext not in flow.FILE_EXT:
            raise HTTPException(400, "请上传照片或 PDF")
        data = await upload.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise HTTPException(413, "单个文件不能超过 15 MB")
        if not data or not data.startswith(signatures.get(ext, b"")) or (
            ext == ".webp" and (data[:4] != b"RIFF" or data[8:12] != b"WEBP")
        ) or (ext == ".heic" and (data[4:8] != b"ftyp" or not any(
                brand in data[8:64] for brand in (b"heic", b"heix", b"hevc", b"hevx")))):
            raise HTTPException(400, "文件为空或与格式不符")
        digest = sha256(data).hexdigest()
        if digest in seen:
            raise HTTPException(409, "同一项材料中有重复文件")
        seen.add(digest)
        batch.append((data, name, upload.content_type))
    for data, name, mime in batch:
        flow.add_file(db, case, code, store_bytes(db, data, name, mime, actor), actor)
        db.flush()
    flow._event(db, case, actor, "files_added", f"{flow.ITEMS[code]['label']} × {len(batch)}")


# ── the person ──────────────────────────────────────────────────────────────

def _mine(db: Session, user: User, *, lock: bool = False) -> tuple[Employee, OnboardingCase]:
    employee = _resolve_employee(user, db, lock=lock)
    stmt = select(OnboardingCase).where(OnboardingCase.employee_id == employee.id)
    case = db.scalar(stmt.with_for_update() if lock else stmt)
    if case is None or case.status == "cancelled":
        raise HTTPException(404, "你没有要交的入职材料")
    return employee, case


@router.get("/mine")
def mine(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """My list: what is still owed, what waits for HR, what came back and why. An account without an employee record
    (or without a case) simply has nothing to hand in."""
    employee = db.scalar(select(Employee).where(Employee.user_id == user.id, Employee.status == "active"))
    return flow.mine_view(db, employee) if employee is not None else {"case": None, "items": []}


@router.put("/mine/items/{code}")
def submit_mine(code: str, body: SubmitIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    employee, case = _mine(db, user, lock=True)
    flow.submit(db, case, employee, code, body.values, body.remark, user.display_name or user.username)
    db.commit()
    return flow.mine_view(db, employee)


@router.post("/mine/items/{code}/files", status_code=201)
async def upload_mine(code: str, file: list[UploadFile] = File(...), user: User = Depends(get_current_user),
                      db: Session = Depends(get_db)):
    employee, case = _mine(db, user, lock=True)
    await _attach(db, case, code, file, user.display_name or user.username)
    db.commit()
    return flow.mine_view(db, employee)


@router.delete("/mine/items/{code}/files/{file_id}")
def remove_mine(code: str, file_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    employee, case = _mine(db, user, lock=True)
    flow.remove_file(db, case, code, file_id)
    flow._event(db, case, user.display_name or user.username, "file_removed", flow.ITEMS[code]["label"])
    db.commit()
    return flow.mine_view(db, employee)


@router.get("/mine/files/{file_id}")
def my_file(file_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _employee, case = _mine(db, user)
    return file_response(flow.item_file(db, case, file_id), inline=True)


# ── for the person: the manager of the site that takes them on, or HR ───────
# (owner, 2026-11-20: 「不一定是本人提交，可以由用人仓库的驻仓或者人事专员提交」)

SITE_ROLES = frozenset({"warehouse_manager", "wh"})        # as in 岗前准备 (routers/hr_management.PRESTART_SITE_ROLES)


def _for_person(db: Session, user: User, employee_id: int, *, lock: bool = False) -> tuple[Employee, OnboardingCase]:
    """A site manager for the people of their sites, HR for the people of its scope."""
    if user.role not in SITE_ROLES:
        _hr(db, user, write=True)
    employee = db.scalar(scoped_employees(select(Employee).where(Employee.id == employee_id), user))
    if employee is None:
        raise HTTPException(404, "员工不存在")
    stmt = select(OnboardingCase).where(OnboardingCase.employee_id == employee.id)
    case = db.scalar(stmt.with_for_update() if lock else stmt)
    if case is None or case.status == "cancelled":
        raise HTTPException(404, "这个人没有在收入职材料：需要的话请人事在「入职材料」里发起")
    return employee, case


def _not_someone_elses(db: Session, case: OnboardingCase, code: str, actor: str) -> None:
    """What somebody else handed in is waiting for HR unseen: it is not changed from here."""
    row = next((r for r in flow._items(db, case) if r.code == code), None)
    if row is not None and row.status == "submitted" and row.submitted_by != actor:
        raise HTTPException(409, "这一项已经有人交了，正在等人事核对：要改请联系人事")


@router.get("/for/{employee_id}")
def for_person(employee_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The list of one person for whoever hands in for them: states, file names, HR's notes — no values."""
    employee, case = _for_person(db, user, employee_id)
    return flow.site_view(db, case, employee, user.display_name or user.username)


@router.put("/for/{employee_id}/items/{code}")
def submit_for_person(employee_id: int, code: str, body: SubmitIn, user: User = Depends(get_current_user),
                      db: Session = Depends(get_db)):
    employee, case = _for_person(db, user, employee_id, lock=True)
    flow.submit(db, case, employee, code, body.values, body.remark, user.display_name or user.username, for_person=True)
    db.commit()
    return flow.site_view(db, case, employee, user.display_name or user.username)


@router.post("/for/{employee_id}/items/{code}/files", status_code=201)
async def upload_for(employee_id: int, code: str, file: list[UploadFile] = File(...), user: User = Depends(get_current_user),
                     db: Session = Depends(get_db)):
    employee, case = _for_person(db, user, employee_id, lock=True)
    _not_someone_elses(db, case, code, user.display_name or user.username)
    await _attach(db, case, code, file, user.display_name or user.username)
    db.commit()
    return flow.site_view(db, case, employee, user.display_name or user.username)


@router.delete("/for/{employee_id}/items/{code}/files/{file_id}")
def remove_for(employee_id: int, code: str, file_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    employee, case = _for_person(db, user, employee_id, lock=True)
    _not_someone_elses(db, case, code, user.display_name or user.username)
    flow.remove_file(db, case, code, file_id)
    flow._event(db, case, user.display_name or user.username, "file_removed", flow.ITEMS[code]["label"])
    db.commit()
    return flow.site_view(db, case, employee, user.display_name or user.username)


# ── HR ──────────────────────────────────────────────────────────────────────

def _hr(db: Session, user: User, *, write: bool) -> None:
    """Who reads the personnel file may read this; who edits the roster may check it."""
    require_permission(user, "personnel.read")
    require_permission(user, "employees.write" if write else "employees.read")


def _case(db: Session, user: User, case_id: int, *, write: bool) -> tuple[OnboardingCase, Employee]:
    _hr(db, user, write=write)
    stmt = select(OnboardingCase).where(OnboardingCase.id == case_id)
    case = db.scalar(stmt.with_for_update() if write else stmt)
    employee = db.scalar(scoped_employees(select(Employee).where(Employee.id == case.employee_id), user)) if case else None
    if case is None or employee is None:
        raise HTTPException(404, "没有这份入职材料")
    return case, employee


@router.post("/queue")
def queue(body: QueueFilter, response: Response, user: User = Depends(get_current_user),
          db: Session = Depends(get_db)):
    """Read-only. Keep search terms out of request URLs."""
    _hr(db, user, write=False)
    response.headers["Cache-Control"] = "private, no-store"
    return inbox(db, user, body)


@router.get("/cases")
def list_cases(closed: int = Query(0, ge=0, le=1), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Everyone whose documents are being collected (closed=1: also the finished and cancelled ones), the ones HR has to
    act on first, then by date."""
    _hr(db, user, write=False)
    stmt = select(OnboardingCase, Employee).join(Employee, Employee.id == OnboardingCase.employee_id)
    if not closed:
        stmt = stmt.where(OnboardingCase.status.in_(flow.OPEN))
    rows = db.execute(scoped_employees(stmt, user).order_by(OnboardingCase.due_date, OnboardingCase.id).limit(500)).all()
    # a person set inactive by another way than a termination (the roster) since the last hourly step: closed now
    if any([flow.close_when_gone(db, employee, flow.SYSTEM) for _, employee in rows]):
        db.commit()
        rows = [(case, employee) for case, employee in rows if closed or case.status in flow.OPEN]
    today = business_date()
    items = [flow.case_view(db, case, employee, today) for case, employee in rows]
    order = {"checking": 0, "collecting": 1, "complete": 2, "cancelled": 3}
    items.sort(key=lambda row: (order.get(row["status"], 9), row["due_date"]))
    return {"items": items,
            "summary": {"open": sum(r["status"] in flow.OPEN for r in items),
                        "to_check": sum(r["progress"]["waiting"] > 0 for r in items),
                        "overdue": sum(r["overdue_days"] > 0 for r in items)},
            "rules": {"due_before_start": flow.DUE_BEFORE_START, "remind_before": list(flow.REMIND_BEFORE),
                      "remind_after_every": flow.REMIND_AFTER_EVERY, "remind_after_times": flow.REMIND_AFTER_TIMES}}


@router.get("/candidates")
def candidates(q: str = Query("", max_length=60), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Own active employees without an open case, to start one by hand (people hired before this existed, or whose
    roster data is still incomplete)."""
    _hr(db, user, write=True)
    busy = select(OnboardingCase.employee_id).where(OnboardingCase.status.in_(flow.OPEN))
    stmt = select(Employee).where(Employee.status == "active", Employee.id.not_in(busy))
    if q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.where(Employee.name.ilike(like) | Employee.emp_no.ilike(like))
    people = db.scalars(scoped_employees(stmt, user).order_by(Employee.join_date.desc().nullslast(), Employee.id.desc()).limit(200)).all()
    from backend.services.personnel_data import profile_missing
    out = []
    for person in people:
        if not flow.applies(person):
            continue
        lacking = profile_missing(person) or []
        out.append({"employee_id": person.id, "name": person.name, "emp_no": person.emp_no, "warehouse": person.primary_warehouse,
                    "join_date": person.join_date.isoformat() if person.join_date else None, "missing": lacking})
    return out[:50]


@router.post("/cases", status_code=201)
def start_case(body: StartIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _hr(db, user, write=True)
    employee = db.scalar(scoped_employees(select(Employee).where(Employee.id == body.employee_id), user).with_for_update())
    if employee is None:
        raise HTTPException(404, "员工不存在")
    if not flow.applies(employee):
        raise HTTPException(400, "只对在职的自有员工收入职材料（供应商员工的材料由供应商保管）")
    case = flow.open_case(db, employee, user.display_name or user.username, restart=True)
    db.commit()
    return flow.detail_view(db, case, employee)


@router.get("/cases/{case_id}")
def case_detail(case_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    case, employee = _case(db, user, case_id, write=False)
    return flow.detail_view(db, case, employee)


@router.post("/cases/{case_id}/items/{code}/accept")
def accept_item(case_id: int, code: str, body: AcceptIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    case, employee = _case(db, user, case_id, write=True)
    flow.accept(db, case, employee, code, user, values=body.values, work_allowed=body.work_allowed, restriction=body.restriction)
    db.commit()
    return flow.detail_view(db, case, employee)


@router.post("/cases/{case_id}/items/{code}/return")
def return_item(case_id: int, code: str, body: NoteIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    case, employee = _case(db, user, case_id, write=True)
    flow.send_back(db, case, employee, code, body.note, user.display_name or user.username)
    db.commit()
    return flow.detail_view(db, case, employee)


@router.post("/cases/{case_id}/items/{code}/not-applicable")
def item_not_applicable(case_id: int, code: str, body: NoteIn, user: User = Depends(get_current_user),
                        db: Session = Depends(get_db)):
    case, employee = _case(db, user, case_id, write=True)
    flow.not_applicable(db, case, employee, code, body.note, user.display_name or user.username)
    db.commit()
    return flow.detail_view(db, case, employee)


@router.post("/cases/{case_id}/items/{code}/files", status_code=201)
async def upload_for_person(case_id: int, code: str, file: list[UploadFile] = File(...), user: User = Depends(get_current_user),
                            db: Session = Depends(get_db)):
    """HR adds the copy the person brought along (the person has no phone at hand, or no login)."""
    case, employee = _case(db, user, case_id, write=True)
    await _attach(db, case, code, file, user.display_name or user.username)
    db.commit()
    return flow.detail_view(db, case, employee)


@router.delete("/cases/{case_id}/items/{code}/files/{file_id}")
def remove_for_person(case_id: int, code: str, file_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    case, employee = _case(db, user, case_id, write=True)
    flow.remove_file(db, case, code, file_id)
    flow._event(db, case, user.display_name or user.username, "file_removed", flow.ITEMS[code]["label"])
    db.commit()
    return flow.detail_view(db, case, employee)


@router.get("/cases/{case_id}/files/{file_id}")
def case_file(case_id: int, file_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    case, _employee = _case(db, user, case_id, write=False)
    return file_response(flow.item_file(db, case, file_id), inline=True)


@router.post("/cases/{case_id}/remind")
def remind_now(case_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """One more reminder to the person now (the automatic ones go on by their dates)."""
    case, employee = _case(db, user, case_id, write=True)
    if case.status not in flow.OPEN:
        raise HTTPException(409, "这份入职材料已经结束")
    if flow.account_of(db, employee) is None:
        raise HTTPException(409, "本人没有能用的登录账号，收不到提醒：请代为录入")
    if not flow.remind(db, case, employee, business_date(), actor=user.display_name or user.username):
        raise HTTPException(409, "本人要交的都交了，没有可提醒的")
    db.commit()
    return flow.detail_view(db, case, employee)


@router.post("/cases/{case_id}/cancel")
def cancel_case(case_id: int, body: NoteIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    case, employee = _case(db, user, case_id, write=True)
    if len(body.note.strip()) < 3:
        raise HTTPException(400, "请写明为什么取消")
    flow.cancel(db, case, user.display_name or user.username, body.note)
    db.commit()
    return flow.detail_view(db, case, employee)
