"""学徒 / Ausbildung /api/v1/ausbildung — apprentices of the group companies (first CDW Projekt GmbH).

GET  ""                              every apprentice (draft / active training contracts) with the computed checklist
GET  /mav  · PUT /mav (admin)        statutory minimum allowance by year of entry (§ 17 Abs. 2 BBiG), setting mav_table
PUT  /contracts/{id}                 dates and trainer: IHK registration, AEVO, exams, medical exams (no contract change)
POST /contracts/{id}/report-check    Ausbildungsnachweis of a month checked (§ 14 Abs. 2 BBiG)
POST /contracts/{id}/plan · GET      upload / open the betrieblicher Ausbildungsplan (stored in the personnel file too)
POST /contracts/{id}/sync-allowance  employee's monthly pay = allowance of the current training year
Read: admin / hr / fin / ceo / chair; write: admin / hr. Every change is audit-logged. Hints, not legal advice.
"""
from __future__ import annotations

import json
import re
from datetime import date
from typing import Optional

from fastapi import APIRouter, Body, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.audit_log import AuditLog
from backend.models.employee import Employee
from backend.models.group import LegalEntity
from backend.models.personnel import EmployeeContract, EmployeeDocument, EmployeeEvent, FileBlob
from backend.models.user import User
from backend.services import ausbildung as A
from backend.services import settings_store
from backend.services.access import business_date, require_global_roles, scoped_employees
from backend.services.file_store import file_response, store_upload

router = APIRouter(prefix="/api/v1/ausbildung", tags=["ausbildung"])
READ = {"admin", "hr", "fin", "ceo", "chair"}
WRITE = {"admin", "hr"}


def _audit(db: Session, user: User, action: str, c: EmployeeContract, detail: str) -> None:
    db.add(AuditLog(username=user.username, user_display=user.display_name, action=f"ausbildung_{action}",
                    target_table="employee_contracts", target_id=str(c.id), detail=f"{c.contract_no}: {detail}"[:2000]))


def _timeline(db: Session, emp: Employee, user: User, title: str, details: dict, contract_id: int) -> None:
    db.add(EmployeeEvent(employee_id=emp.id, event_type="note", event_date=business_date(), title=title[:200],
                         details=json.dumps(details, ensure_ascii=False, default=str), contract_id=contract_id,
                         created_by=user.display_name))


def _contract(db: Session, user: User, contract_id: int) -> tuple[EmployeeContract, Employee]:
    c = db.get(EmployeeContract, contract_id)
    if c is None or c.contract_type != "ausbildung":
        raise HTTPException(404, "培训合同不存在")
    if c.status not in ("draft", "active"):
        raise HTTPException(400, "这份培训合同已经结束或被修订，请在最新版本上登记")
    emp = db.scalar(scoped_employees(select(Employee).where(Employee.id == c.employee_id), user))
    if emp is None:
        raise HTTPException(404, "员工不存在")
    return c, emp


@router.get("")
def overview(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    require_global_roles(user, READ)
    today = business_date()
    rows = db.execute(scoped_employees(
        select(EmployeeContract, Employee).join(Employee, Employee.id == EmployeeContract.employee_id)
        .where(EmployeeContract.contract_type == "ausbildung", EmployeeContract.status.in_(["draft", "active"]))
        .order_by(EmployeeContract.start_date, Employee.name), user)).all()
    apprentices = [A.summary(db, c, e, today) for c, e in rows]
    entities = [{"id": e.id, "name": e.name, "short_name": e.short_name, "ihk_training_registered": bool(e.ihk_training_registered),
                 "training_role": "ausbildung" in _roles(e)}
                for e in db.scalars(select(LegalEntity).where(LegalEntity.status == "active").order_by(LegalEntity.id)).all()]
    return {"today": today, "apprentices": apprentices, "entities": entities, "mav_table": A.mav_table(),
            "occupations": A.OCCUPATIONS, "can_write": user.role in WRITE, "can_edit_mav": user.role == "admin"}


def _roles(e: LegalEntity) -> list[str]:
    from backend.services.group import roles_of
    return roles_of(e)


@router.get("/mav")
def get_mav(user: User = Depends(get_current_user)):
    require_global_roles(user, READ)
    return {"table": A.mav_table(), "steps": [18, 35, 40], "occupations": A.OCCUPATIONS,
            "fulltime_hours": A.fulltime_hours()}  # below it = Teilzeit, minimum cut pro rata (§ 7a, § 17 Abs. 5 BBiG)


@router.put("/mav")
def put_mav(table: dict = Body(..., embed=True), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Admin keeps the table current (BIBB publishes the next year's amounts every autumn)."""
    if user.role != "admin":
        raise HTTPException(403, "只有管理员可以改最低津贴表")
    try:
        changed = settings_store.save(db, {"mav_table": table}, user.display_name or user.username)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if changed:
        old, new = changed["mav_table"]
        db.add(AuditLog(username=user.username, user_display=user.display_name, action="update", target_table="system_settings",
                        target_id="mav_table", detail=f"mav_table: {json.dumps(old, ensure_ascii=False)} → {json.dumps(new, ensure_ascii=False)}"))
    db.commit()
    settings_store.load(db)
    return {"table": A.mav_table()}


class ChecklistIn(BaseModel):
    ihk_registered_at: Optional[date] = None
    trainer_username: Optional[str] = Field(None, max_length=50)
    trainer_aevo: Optional[bool] = None
    interim_exam_registered_at: Optional[date] = None
    final_exam_registered_at: Optional[date] = None
    health_exam_initial_at: Optional[date] = None
    health_exam_followup_at: Optional[date] = None


LABELS = {"ihk_registered_at": "IHK 登记", "trainer_username": "带教人", "trainer_aevo": "AEVO", "interim_exam_registered_at": "中期考试报名",
          "final_exam_registered_at": "结业考试报名", "health_exam_initial_at": "入职体检", "health_exam_followup_at": "复查体检"}


@router.put("/contracts/{contract_id}")
def update_checklist(contract_id: int, body: ChecklistIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Facts HR records along the way (not contract terms): only the fields sent are changed; null clears a date."""
    require_global_roles(user, WRITE)
    c, emp = _contract(db, user, contract_id)
    data = body.model_dump(exclude_unset=True)
    today = business_date()
    for k, v in data.items():
        if isinstance(v, date) and v > today:
            raise HTTPException(422, f"{LABELS[k]}日期不能在今天之后")
    if "trainer_username" in data:
        name = (data["trainer_username"] or "").strip() or None
        if name:
            A.check_trainer(db, name, emp)
        data["trainer_username"] = name
    if data.get("trainer_aevo") is None and "trainer_aevo" in data:
        data["trainer_aevo"] = False
    diff = {k: {"from": getattr(c, k), "to": v} for k, v in data.items() if getattr(c, k) != v}
    for k, v in data.items():
        setattr(c, k, v)
    if diff:
        _audit(db, user, "update", c, "; ".join(f"{LABELS[k]}: {d['from']} → {d['to']}" for k, d in diff.items()))
        _timeline(db, emp, user, "学徒登记：" + "、".join(LABELS[k] for k in diff), {"changes": diff}, c.id)
    db.commit()
    return A.summary(db, c, emp, today)


class ReportCheckIn(BaseModel):
    month: Optional[str] = Field(None, pattern=r"^\d{4}-\d{2}$")
    checked: bool = True


@router.post("/contracts/{contract_id}/report-check")
def report_check(contract_id: int, body: ReportCheckIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The trainer / HR looked through the Ausbildungsnachweis of a month (default: this month)."""
    require_global_roles(user, WRITE)
    c, emp = _contract(db, user, contract_id)
    today = business_date()
    month = body.month or f"{today:%Y-%m}"
    if not re.match(r"^\d{4}-(0[1-9]|1[0-2])$", month) or month > f"{today:%Y-%m}" or month < f"{c.start_date:%Y-%m}":
        raise HTTPException(422, "月份要在培训开始之后、不晚于本月")
    months = set(A._months_list(c.report_checked_months))
    (months.add if body.checked else months.discard)(month)
    c.report_checked_months = json.dumps(sorted(months))
    _audit(db, user, "report_check", c, f"{month} {'已检查' if body.checked else '取消'}")
    db.commit()
    return A.summary(db, c, emp, today)


@router.post("/contracts/{contract_id}/plan", status_code=201)
async def upload_plan(contract_id: int, file: UploadFile = File(...), user: User = Depends(get_current_user),
                      db: Session = Depends(get_db)):
    """The betrieblicher Ausbildungsplan (part of the contract, § 11 Abs. 1 Nr. 1 BBiG) — also filed in the personnel file."""
    require_global_roles(user, WRITE)
    c, emp = _contract(db, user, contract_id)
    blob = await store_upload(db, file, user.display_name)
    title = f"Ausbildungsplan {c.training_occupation or ''} ({c.contract_no})".strip()[:200]
    db.add(EmployeeDocument(employee_id=emp.id, category="training", title=title, file_id=blob.id, source="upload",
                            uploaded_by=user.display_name, notes="学徒页上传的企业培训计划"))
    c.training_plan_file_id = blob.id
    _audit(db, user, "plan", c, f"培训计划 {blob.filename}（{blob.size} B）")
    _timeline(db, emp, user, f"上传企业培训计划：{blob.filename}", {"file_id": blob.id}, c.id)
    db.commit()
    return A.summary(db, c, emp, business_date())


@router.get("/contracts/{contract_id}/plan")
def open_plan(contract_id: int, inline: bool = False, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    require_global_roles(user, WRITE)
    c, _ = _contract(db, user, contract_id)
    blob = db.get(FileBlob, c.training_plan_file_id) if c.training_plan_file_id else None
    if blob is None:
        raise HTTPException(404, "还没有上传培训计划")
    return file_response(blob, inline=inline)


@router.post("/contracts/{contract_id}/sync-allowance")
def sync_allowance(contract_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Employee pay model = monthly allowance of the current training year (payroll already uses the contract)."""
    require_global_roles(user, WRITE)
    c, emp = _contract(db, user, contract_id)
    today = business_date()
    if c.start_date > today:  # the pay model changes on the start date (HR job), never before (§ 17 Abs. 1, § 18 Abs. 1 BBiG)
        raise HTTPException(422, f"培训合同 {c.start_date:%d.%m.%Y} 才开始：在那之前照旧按现在的合同发工资，"
                                 "到开始那天系统自动改成按月发津贴，不用手动同步")
    amount = A.allowance_on(c, today)
    if amount is None:
        raise HTTPException(422, "合同里没有津贴金额：请先修订合同填每个培训年的津贴")
    before = f"{emp.pay_type} {emp.monthly_salary}"
    emp.pay_type, emp.monthly_salary, c.monthly_allowance = "salary", amount, amount
    _audit(db, user, "sync_allowance", c, f"员工 {emp.emp_no}: {before} → salary {amount}")
    db.commit()
    return A.summary(db, c, emp, today)
