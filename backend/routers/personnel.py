"""
渊博579 HR V7 — 人事档案 / 文书模板 / SOP
/api/v1/personnel

人事档案仅 admin / hr 可访问（含证件、合同、工资等敏感个人数据）。
SOP 学习资料：所有内部账号可阅读并确认学习；admin / hr / mgr 可维护。
"""
from __future__ import annotations
import io
import json
from datetime import date, datetime, timedelta
from typing import Optional
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response
from urllib.parse import quote
from pydantic import BaseModel, Field
from sqlalchemy import or_, select, func
from sqlalchemy.orm import Session
from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.user import User
from backend.models.employee import Employee
from backend.models.clock import ClockEvent
from backend.models.timesheet import Timesheet
from backend.models.dispatch import TalentPool, DispatchDemand
from backend.models.hr_management import (
    CompensationStructure, EmployeeCompensation, HRDataAccessLog,
    MinimumWageRule, TalentDemandMatch, VacationBalanceAdjustment,
)
from backend.models.personnel import (
    FileBlob, EmployeeDocument, EmployeeContract, LeaveRecord, EmployeeEvent, PersonnelApproval, PersonnelApprovalAudit, DocTemplate, SopDocument, SopAck, SopMedia,
)
from backend.models.audit_log import AuditLog
from backend.services.labor_law import minimum_wage_floor, public_holidays
from backend.services.doc_render import fields_of, build_context, fill, to_html, to_docx, to_pdf, AUTO_FIELDS
from backend.services.file_store import store_upload, store_bytes, file_response, blob_meta
from backend.services.sequence import next_sequence_no, make_prefix
from backend.services.performance import compute_performance
# A paid month (closed with a payslip of the employee, or with an issued one) keeps the employer and the pay basis of every
# day: every change of contracts here runs inside paid_months_unchanged (one check for all of them, 409 naming the month)
from backend.services.paid_months import (EMPLOYER_CHANGE_IN_PAID_MONTH, PAY_BASIS_CHANGE_IN_PAID_MONTH,  # noqa: F401
                                          paid_months_unchanged)
from backend.services.access import (
    business_date,
    approval_types,
    require_approval_permission,
    require_employee_access,
    require_employee_assignment_scope,
    require_permission,
    scoped_employees,
)
from backend.routers.exports import Column, TableIn, _pdf, _xlsx

router = APIRouter(prefix="/api/v1/personnel", tags=["personnel"])

SOP_EDIT_ROLES = {"admin", "hr", "mgr"}
DOC_CATEGORIES = ["id_doc", "work_permit", "application", "contract", "amendment", "salary", "performance",
                  "leave", "warning", "termination", "certificate", "training", "other"]
LEAVE_TYPES = ["urlaub", "krank", "kind_krank", "unbezahlt", "sonderurlaub", "elternzeit", "sonstiges"]
CONTRACT_TYPES = ["befristet", "unbefristet", "minijob", "werkstudent", "aushilfe", "kurzfristig", "ausbildung"]
# Berufsausbildungsvertrag fields (contract type "ausbildung"); cleared on every other contract type
TRAINING_INPUT_FIELDS = ("training_occupation", "training_months", "entry_year", "allowance_by_year", "school_days_per_week",
                         "ihk_registered_at", "trainer_username", "trainer_aevo", "health_exam_initial_at",
                         "credited_months", "tarif_bound", "tariff_name")
TERMINATION_TYPES = ["ordentlich", "fristlos", "aufhebung", "befristung_ende", "eigenkuendigung", "probezeit"]
TEMPLATE_CATEGORIES = ["contract", "amendment", "warning", "termination", "certificate", "other", "group"]  # group: 集团 / 客户合同，在「集团」页生成
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
SOP_CATEGORIES = ["safety", "process", "quality", "client", "onboarding", "other"]
SOP_TARGET_ROLES = {"worker", "team_leader", "warehouse_manager", "regional_manager", "operations_director", "wh", "sup", "mgr", "hr", "finance_director", "hr_director", "hr_assistant", "finance_assistant", "administrative_secretary", "technical_support", "ceo", "chair", "admin"}


def _hr(user: User) -> None:
    require_permission(user, "personnel.read")


def _emp(db: Session, emp_id: int) -> Employee:
    emp = db.get(Employee, emp_id)
    if emp is None:
        raise HTTPException(404, "员工不存在")
    return emp


def _scoped_emp(db: Session, emp_id: int, user: User, permission: str = "personnel.read") -> Employee:
    return require_employee_access(db, emp_id, user, permission)


def _row(obj) -> dict:
    return {c.name: getattr(obj, c.name) for c in obj.__table__.columns}


APPROVAL_LABELS = {"leave": "请假", "salary": "调薪", "termination": "离职"}
PENDING_APPROVAL_STATUSES = {"pending", "requested"}

# 实施总计划 0.15 (B:0.8, H07, K29). Personnel approvals: a site manager (any account outside HR that holds an approval
# right) decides ordinary leave only; terminations and pay changes are decided by HR — managers may still request them.
# A sick day is health data (Art. 9 GDPR): outside HR it reads 「缺勤」 — no leave type, no notes, no sick note.
# (The working-time day sign-off of plan 1.4 is a separate right.)
HR_DECIDER_ROLES = {"admin", "hr"}
HR_ONLY_APPROVAL_TYPES = {"salary", "termination"}
ORDINARY_LEAVE_TYPES = {"urlaub", "unbezahlt", "sonderurlaub", "sonstiges"}
SICK_LEAVE_TYPES = {"krank", "kind_krank"}
ABSENCE_LABEL = "缺勤"


def _is_hr(user) -> bool:
    return getattr(user, "role", None) in HR_DECIDER_ROLES


def _decidable_types(user) -> set[str]:
    """The approval types this account may decide: approval_types() less termination / pay change outside HR."""
    allowed = approval_types(user)
    return allowed if _is_hr(user) else allowed - HR_ONLY_APPROVAL_TYPES


def _is_sick_leave(approval_or_type) -> bool:
    if isinstance(approval_or_type, str):
        return approval_or_type in SICK_LEAVE_TYPES
    return (approval_or_type.approval_type == "leave"
            and str(_approval_payload(approval_or_type).get("leave_type") or "") in SICK_LEAVE_TYPES)


def _require_decision_right(user, approval) -> None:
    """403 unless this account may decide this approval (on top of require_approval_permission)."""
    if _is_hr(user):
        return
    if approval.approval_type in HR_ONLY_APPROVAL_TYPES:
        raise HTTPException(403, f"{APPROVAL_LABELS[approval.approval_type]}只能由 HR 审批；驻仓经理可以提交申请")
    if approval.approval_type == "leave":
        leave_type = str(_approval_payload(approval).get("leave_type") or "")
        if leave_type not in ORDINARY_LEAVE_TYPES:
            raise HTTPException(403, f"{ABSENCE_LABEL if leave_type in SICK_LEAVE_TYPES else '这类请假'}由 HR 处理；驻仓经理只审批普通请假")


def _mask_sick_text(text):
    """「请假（krank）…」→「请假（缺勤）…」 for viewers outside HR."""
    if not isinstance(text, str):
        return text
    for code in sorted(SICK_LEAVE_TYPES, key=len, reverse=True):
        text = text.replace(f"（{code}）", f"（{ABSENCE_LABEL}）").replace(code, ABSENCE_LABEL)
    return text


def _mask_leave_fields(row: dict) -> dict:
    """A leave row / payload as a viewer outside HR sees it: a sick leave becomes 「缺勤」 without notes or sick-note flag."""
    if str(row.get("leave_type") or "") in SICK_LEAVE_TYPES:
        row = {**row, "leave_type": ABSENCE_LABEL, "notes": None}
        if "certificate_required" in row:
            row["certificate_required"] = None
    return row


def sick_leave_refs(db: Session, employee_ids) -> tuple[set[int], set[int]]:
    """(event ids, approval ids) that belong to the sick leaves of these employees (0.15): the leave approvals with a sick
    leave type; every leave event of them — the request 「请假申请待审批」, the rejection 「请假申请被驳回」 (its note is HR's
    free text), the executed 「请假（krank）…」 — found by details.approval_id or the approval's own event links; the events of a
    sick LeaveRecord; and events titled 「…（krank）…」. One rule for the personnel file, its documents and the downloads."""
    ids = list(employee_ids)
    if not ids:
        return set(), set()
    approvals = [a for a in db.scalars(select(PersonnelApproval).where(
        PersonnelApproval.employee_id.in_(ids), PersonnelApproval.approval_type == "leave")).all() if _is_sick_leave(a)]
    approval_ids = {a.id for a in approvals}
    event_ids = {i for a in approvals for i in (a.request_event_id, a.event_id) if i}
    sick_leave_ids = set(db.scalars(select(LeaveRecord.id).where(
        LeaveRecord.employee_id.in_(ids), LeaveRecord.leave_type.in_(SICK_LEAVE_TYPES))).all())
    for e in db.scalars(select(EmployeeEvent).where(EmployeeEvent.employee_id.in_(ids), EmployeeEvent.event_type == "leave")).all():
        try:
            linked = (json.loads(e.details) if e.details else {}).get("approval_id")
        except (TypeError, ValueError, AttributeError):
            linked = None
        if (e.leave_id in sick_leave_ids or linked in approval_ids
                or any(f"（{code}）" in (e.title or "") for code in SICK_LEAVE_TYPES)):
            event_ids.add(e.id)
    return event_ids, approval_ids


def is_sick_document(db: Session, doc: EmployeeDocument) -> bool:
    """A file filed with a sick leave (sick note / AU, 0.15): attached to its approval or to one of its events. Outside HR
    such a file does not exist — every route that serves employee documents asks this."""
    if not doc.approval_id and not doc.event_id:
        return False
    event_ids, approval_ids = sick_leave_refs(db, [doc.employee_id])
    return doc.approval_id in approval_ids or doc.event_id in event_ids


def _actor(user: User) -> str:
    return user.display_name or user.username


def _approval_audit(db: Session, approval: PersonnelApproval, action: str, user: User, note: Optional[str] = None) -> None:
    """Write both a workflow audit entry and the shared administrator audit log."""
    actor = _actor(user)
    db.add(PersonnelApprovalAudit(approval_id=approval.id, action=action, actor=actor, note=note))
    db.add(AuditLog(
        username=user.username,
        user_display=user.display_name,
        action=f"personnel_{action}",
        target_table="personnel_approvals",
        target_id=str(approval.id),
        detail=f"{approval.approval_type}: {note or ''}".strip(),
    ))


def _approval_status_filter(status: str):
    return PersonnelApproval.status.in_(PENDING_APPROVAL_STATUSES) if status in PENDING_APPROVAL_STATUSES else PersonnelApproval.status == status


def _approval_payload(approval: PersonnelApproval) -> dict:
    try:
        return json.loads(approval.payload)
    except (TypeError, json.JSONDecodeError):
        return {}


def _event(db: Session, emp: Employee, event_type: str, title: str, user: User, event_date: Optional[date] = None,
           details: Optional[dict] = None, contract_id=None, leave_id=None) -> EmployeeEvent:
    ev = EmployeeEvent(employee_id=emp.id, event_type=event_type, event_date=event_date or business_date(), title=title[:200],
                       details=json.dumps(details, ensure_ascii=False, default=str) if details else None,
                       contract_id=contract_id, leave_id=leave_id, created_by=user.display_name)
    db.add(ev)
    db.flush()
    return ev


def _workdays(start: date, end: date, workdays_per_week: int = 5) -> float:
    days, d = 0, start
    workdays_per_week = max(1, min(6, int(workdays_per_week or 5)))
    while d <= end:
        if d.weekday() < workdays_per_week:
            days += 1
        d += timedelta(days=1)
    return float(days)


CHANGE_TYPES = {"hired", "contract", "amendment", "salary", "performance", "warning", "leave", "termination"}
GRADE_STANDARDS = {
    "P1": {"title": "新员工", "minimum_months": 0, "requirements": ["完成入职与安全培训", "连续 20 个排班日出勤率 ≥ 95%"]},
    "P2": {"title": "熟练工", "minimum_months": 3, "requirements": ["近 3 个月出勤率 ≥ 96%", "无有效纪律处分", "岗位技能核验通过"]},
    "P3": {"title": "高级熟练工", "minimum_months": 6, "requirements": ["近 3 个月出勤率 ≥ 97%", "质量/效率达到仓库目标", "可独立带教"]},
    "P4": {"title": "组长", "minimum_months": 9, "requirements": ["近 6 个月无重大安全事故", "带班与交接核验通过", "主管审批"]},
    "P5": {"title": "高级组长", "minimum_months": 12, "requirements": ["近 6 个月团队出勤率 ≥ 97%", "可处理异常与排班", "HR 与运营联合审批"]},
    "P6": {"title": "主管", "minimum_months": 18, "requirements": ["负责仓库 KPI 达标", "成本与工时核验通过", "区域经理审批"]},
    "P7": {"title": "高级主管", "minimum_months": 24, "requirements": ["跨仓调度能力核验", "连续两个季度 KPI 达标", "区域经理与 HR 审批"]},
    "P8": {"title": "区域经理", "minimum_months": 36, "requirements": ["区域成本与合规达标", "人才梯队与客户满意度核验", "管理层审批"]},
    "P9": {"title": "运营负责人", "minimum_months": 48, "requirements": ["年度经营目标达标", "全区域合规与风险核验", "管理员最终审批"]},
}


@router.get("/promotion-standards")
def promotion_standards(user: User = Depends(get_current_user)):
    require_permission(user, "personnel.read")
    return GRADE_STANDARDS


@router.get("/attendance-cost")
def attendance_cost(month: str = Query(..., pattern=r"^\d{4}-\d{2}$"), warehouse: Optional[str] = Query(None),
                    user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Monthly attendance, no-show and paid-absence cost; restricted to the caller's employee scope."""
    require_permission(user, "changes.read")
    try:
        month_start = date.fromisoformat(month + "-01")
    except ValueError:
        raise HTTPException(400, "月份格式应为 YYYY-MM")
    next_month = (month_start.replace(day=28) + timedelta(days=4)).replace(day=1)
    employees = db.scalars(scoped_employees(select(Employee).where(Employee.status == "active"), user)).all()
    if warehouse:
        employees = [emp for emp in employees if emp.primary_warehouse == warehouse]
    employee_ids = [emp.id for emp in employees]
    if not employee_ids:
        return {"month": month, "employees": [], "summary": {"scheduled_days": 0, "attended_days": 0, "no_show_days": 0, "paid_absence_cost": 0, "late_paperwork_days": 0}}
    clocked = {(row.employee_id, row.work_date) for row in db.scalars(select(ClockEvent).where(ClockEvent.voided_at.is_(None),
        ClockEvent.employee_id.in_(employee_ids), ClockEvent.clock_type == "in", ClockEvent.work_date >= month_start, ClockEvent.work_date < next_month)).all()}
    documented = {(row.employee_id, row.work_date) for row in db.scalars(select(Timesheet).where(
        Timesheet.employee_id.in_(employee_ids), Timesheet.work_date >= month_start, Timesheet.work_date < next_month)).all()}
    approved_leave = {(row.employee_id, day) for row in db.scalars(select(LeaveRecord).where(
        LeaveRecord.employee_id.in_(employee_ids), LeaveRecord.status == "approved", LeaveRecord.start_date < next_month, LeaveRecord.end_date >= month_start)).all()
        for day in (row.start_date + timedelta(days=n) for n in range((row.end_date - row.start_date).days + 1))}
    # Only days that have already ended count: future days cannot be attended or missed yet.
    cutoff = min(next_month, business_date())
    holidays = public_holidays(month_start.year)
    workdays = [day for day in (month_start + timedelta(days=n) for n in range(max(0, (cutoff - month_start).days)))
                if day.weekday() < 5 and day not in holidays]
    output, totals = [], {"scheduled_days": 0, "attended_days": 0, "no_show_days": 0, "paid_absence_cost": 0.0, "late_paperwork_days": 0}
    for emp in employees:
        scheduled = [day for day in workdays if (not emp.join_date or day >= emp.join_date)
                     and (not emp.leave_date or day <= emp.leave_date)]
        attended = sum((emp.id, day) in clocked for day in scheduled)
        no_show = sum((emp.id, day) not in clocked and (emp.id, day) not in approved_leave for day in scheduled)
        late = sum((emp.id, day) in clocked and (emp.id, day) not in documented for day in scheduled)
        cost = round(no_show * 8 * (emp.hourly_rate or 0), 2)
        row = {"employee_id": emp.id, "employee": emp.name, "emp_no": emp.emp_no, "warehouse": emp.primary_warehouse,
               "grade": emp.grade, "scheduled_days": len(scheduled), "attended_days": attended, "no_show_days": no_show,
               "attendance_rate": round(attended / len(scheduled) * 100, 1) if scheduled else 0, "paid_absence_cost": cost,
               "late_paperwork_days": late}
        output.append(row)
        for key in ("scheduled_days", "attended_days", "no_show_days", "late_paperwork_days"): totals[key] += row[key]
        totals["paid_absence_cost"] += cost
    totals["paid_absence_cost"] = round(totals["paid_absence_cost"], 2)
    return {"month": month, "counted_until": (cutoff - timedelta(days=1)).isoformat() if workdays else None,
            "employees": output, "summary": totals}


def _change_rows(db: Session, user: User, employee_id: Optional[int] = None, warehouse: Optional[str] = None,
                 supplier_id: Optional[int] = None, biz_line: Optional[str] = None, event_type: Optional[str] = None,
                 date_from: Optional[date] = None, date_to: Optional[date] = None,
                 approval_status: Optional[str] = None) -> list[dict]:
    stmt = scoped_employees(
        select(EmployeeEvent, Employee, PersonnelApproval)
        .join(Employee, Employee.id == EmployeeEvent.employee_id)
        .outerjoin(
            PersonnelApproval,
            or_(
               PersonnelApproval.request_event_id == EmployeeEvent.id,
               PersonnelApproval.event_id == EmployeeEvent.id,
            ),
        ),
        user,
    )
    stmt = stmt.where(EmployeeEvent.event_type.in_(CHANGE_TYPES))
    if employee_id: stmt = stmt.where(Employee.id == employee_id)
    if warehouse: stmt = stmt.where(Employee.primary_warehouse == warehouse)
    if supplier_id: stmt = stmt.where(Employee.supplier_id == supplier_id)
    if biz_line: stmt = stmt.where(Employee.biz_line == biz_line)
    if event_type: stmt = stmt.where(EmployeeEvent.event_type == event_type)
    if date_from: stmt = stmt.where(EmployeeEvent.event_date >= date_from)
    if date_to: stmt = stmt.where(EmployeeEvent.event_date <= date_to)
    if approval_status:
        stmt = stmt.where(_approval_status_filter(approval_status))
    rows = []
    hr_view = _is_hr(user)
    for event, emp, approval in db.execute(stmt.order_by(EmployeeEvent.event_date.desc(), EmployeeEvent.id.desc())).all():
        details = json.loads(event.details) if event.details else None
        title = event.title
        if not hr_view and event.event_type == "leave" and (
                (approval is not None and _is_sick_leave(approval))
                or any(f"（{code}）" in (title or "") for code in SICK_LEAVE_TYPES)):
            # 0.15: outside HR a sick leave reads 「缺勤」
            title = _mask_sick_text(title)
            details = {k: v for k, v in (details or {}).items() if k not in ("notes", "leave_type", "note")} or None
        rows.append({
            "id": event.id,
            "date": event.event_date,
            "type": event.event_type,
            "title": title,
            "employee_id": emp.id,
            "employee": emp.name,
            "emp_no": emp.emp_no,
            "warehouse": emp.primary_warehouse,
            "supplier_id": emp.supplier_id,
            "biz_line": emp.biz_line,
            "created_by": event.created_by,
            "approval_status": "pending" if approval and approval.status == "requested" else (approval.status if approval else None),
            "details": details,
        })
    return rows


@router.get("/changes")
def change_summary(employee_id: Optional[int] = Query(None), warehouse: Optional[str] = Query(None),
                   supplier_id: Optional[int] = Query(None), biz_line: Optional[str] = Query(None),
                   event_type: Optional[str] = Query(None), date_from: Optional[date] = Query(None),
                   date_to: Optional[date] = Query(None), approval_status: Optional[str] = Query(None),
                   user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    require_permission(user, "changes.read")
    return _change_rows(db, user, employee_id, warehouse, supplier_id, biz_line, event_type, date_from, date_to, approval_status)


@router.get("/changes/export")
def export_changes(format: str = Query("xlsx", pattern="^(xlsx|pdf)$"), employee_id: Optional[int] = Query(None),
                   warehouse: Optional[str] = Query(None), supplier_id: Optional[int] = Query(None),
                   biz_line: Optional[str] = Query(None), event_type: Optional[str] = Query(None),
                   date_from: Optional[date] = Query(None), date_to: Optional[date] = Query(None),
                   approval_status: Optional[str] = Query(None),
                   user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    require_permission(user, "changes.export")
    rows = _change_rows(db, user, employee_id, warehouse, supplier_id, biz_line, event_type, date_from, date_to, approval_status)
    table = TableIn(title="工人变更汇总", subtitle="服务端按当前账户授权范围生成",
                   columns=[Column(label=x) for x in ["日期", "员工", "工号", "类别", "审批状态", "变更内容", "仓库", "供应商", "业务线", "操作人"]],
                   rows=[[str(r["date"]), r["employee"], r["emp_no"], r["type"], r["approval_status"], r["title"], r["warehouse"], r["supplier_id"], r["biz_line"], r["created_by"]] for r in rows])
    data = _xlsx(table, user) if format == "xlsx" else _pdf(table, user)
    media = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" if format == "xlsx" else "application/pdf"
    ext = "xlsx" if format == "xlsx" else "pdf"
    return Response(data, media_type=media, headers={"Content-Disposition": f'attachment; filename="employee_changes.{ext}"', "Cache-Control": "private, no-store"})


def _active_contract(db: Session, emp_id: int) -> Optional[EmployeeContract]:
    return db.scalar(select(EmployeeContract).where(EmployeeContract.employee_id == emp_id,
                                                    EmployeeContract.status == "active")
                     .order_by(EmployeeContract.start_date.desc(), EmployeeContract.id.desc()))


def _contract_before(db: Session, emp_id: int, start: date) -> Optional[EmployeeContract]:
    """The contract a new one starting on ``start`` takes over from (services/contract_coverage: drafts and cancelled
    versions never count, an amended one only up to its revision): the one in force on the day before ``start``, across
    a gap the last one in force before it. A contract that starts on ``start`` or later is replaced, not followed."""
    from backend.services.contract_coverage import contract_on, coverage
    day = start - timedelta(days=1)
    covers = coverage(db, emp_id, end=day)
    last = max((min(x.end or day, day) for x in covers), default=None)
    return contract_on(covers, last) if last else None


def _replaced_before_start(old: EmployeeContract, start: date, today: date) -> bool:
    """An active contract that a new active one from ``start`` replaces before its first day (e.g. a training or an
    Übernahme signed ahead): create_contract cancels it, so it never takes effect, never covers a day and its pay switch
    never runs. Every other active contract is superseded ('ended')."""
    return old.status == "active" and today < old.start_date and start <= old.start_date


def _contract_in_force(db: Session, emp_id: int, day: date, skip: set[int]) -> Optional[EmployeeContract]:
    """The contract in force on ``day`` (services/contract_coverage) before a new contract is added, without the versions
    in ``skip`` (the ones the new contract cancels). Unlike _contract_before it also finds a training that has started on
    ``day`` itself, i.e. the training a new contract replaces from its own first day (HR correcting the contract type)."""
    from backend.services.contract_coverage import contract_on, coverage
    return contract_on([x for x in coverage(db, emp_id, start=day, end=day) if x.contract.id not in skip], day)


def _rate_set_by_salary_approval(db: Session, c: EmployeeContract) -> bool:
    """Was the rate of this contract (any version of its chain) set by an executed salary approval (_apply_salary)."""
    ids, cur, seen = [], c, set()
    while cur is not None and cur.id not in seen:
        seen.add(cur.id)
        ids.append(cur.id)
        cur = db.get(EmployeeContract, cur.parent_id) if cur.parent_id else None
    for raw in db.scalars(select(EmployeeEvent.details).where(EmployeeEvent.contract_id.in_(ids),
                                                              EmployeeEvent.event_type == "salary")).all():
        try:
            d = json.loads(raw or "{}")
        except (TypeError, ValueError):
            continue
        if d.get("approval_id") and d.get("approval_status") == "executed":
            return True
    return False


def _doc_dict(d: EmployeeDocument, blob: Optional[FileBlob]) -> dict:
    return {**_row(d), "file": blob_meta(blob)}


def _scoped_document(db: Session, doc_id: int, user: User) -> EmployeeDocument:
    doc = db.scalar(scoped_employees(
        select(EmployeeDocument)
        .join(Employee, Employee.id == EmployeeDocument.employee_id)
        .where(EmployeeDocument.id == doc_id),
        user,
    ))
    if doc is None or doc.is_deleted:
        raise HTTPException(404, "文件不存在")
    return doc


# ═════════════════════════════════════════════════════════════════════
#  档案总览
# ═════════════════════════════════════════════════════════════════════
@router.get("/meta")
def meta(user: User = Depends(get_current_user)):
    return {"doc_categories": DOC_CATEGORIES, "leave_types": LEAVE_TYPES, "contract_types": CONTRACT_TYPES,
            "termination_types": TERMINATION_TYPES, "template_categories": TEMPLATE_CATEGORIES,
            "sop_categories": SOP_CATEGORIES, "auto_fields": AUTO_FIELDS}


@router.get("/employees/{emp_id}")
def employee_file(emp_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _hr(user)
    emp = _scoped_emp(db, emp_id, user)
    docs = db.execute(select(EmployeeDocument, FileBlob).join(FileBlob, FileBlob.id == EmployeeDocument.file_id)
                      .where(EmployeeDocument.employee_id == emp_id, EmployeeDocument.is_deleted == False)  # noqa: E712
                      .order_by(EmployeeDocument.created_at.desc())).all()
    contracts = db.scalars(select(EmployeeContract).where(EmployeeContract.employee_id == emp_id)
                           .order_by(EmployeeContract.start_date.desc(), EmployeeContract.id.desc())).all()
    events = db.scalars(select(EmployeeEvent).where(EmployeeEvent.employee_id == emp_id)
                        .order_by(EmployeeEvent.event_date.desc(), EmployeeEvent.id.desc())).all()
    leaves = db.scalars(select(LeaveRecord).where(LeaveRecord.employee_id == emp_id)
                        .order_by(LeaveRecord.start_date.desc())).all()
    year = business_date().year
    active = _active_contract(db, emp_id)
    used = sum(l.days for l in leaves if l.leave_type == "urlaub" and l.status == "approved" and l.start_date.year == year)
    pending_vacation = sum(l.days for l in leaves if l.leave_type == "urlaub" and l.status == "pending" and l.start_date.year == year)
    sick = sum(l.days for l in leaves if l.leave_type in ("krank", "kind_krank") and l.status == "approved" and l.start_date.year == year)
    vacation_adjustments = db.scalar(select(func.coalesce(func.sum(VacationBalanceAdjustment.days_delta), 0)).where(
        VacationBalanceAdjustment.employee_id == emp_id,
        VacationBalanceAdjustment.year == year,
        VacationBalanceAdjustment.status == "approved",
    )) or 0
    month_start = business_date().replace(day=1)
    perf = compute_performance(db, month_start, business_date(), group_by="employee", employee_id=emp_id)
    events_by_id = {}
    for d, b in docs:
        if d.event_id:
            events_by_id.setdefault(d.event_id, []).append({"id": d.id, "title": d.title})
    if not _is_hr(user):
        # 0.15: outside HR a sick day reads 「缺勤」 — leave rows, their events (request, rejection with HR's note,
        # execution) and the sick notes filed with them
        sick_event_ids, sick_approval_ids = sick_leave_refs(db, [emp_id])
        docs = [(d, b) for d, b in docs if d.event_id not in sick_event_ids and d.approval_id not in sick_approval_ids]
        for event_id in sick_event_ids:
            events_by_id.pop(event_id, None)
    else:
        sick_event_ids = set()

    def _event_row(e):
        row = {**_row(e), "details": json.loads(e.details) if e.details else None, "documents": events_by_id.get(e.id, [])}
        if e.id in sick_event_ids:
            row["title"] = _mask_sick_text(row["title"])
            row["details"] = {k: v for k, v in (row["details"] or {}).items() if k not in ("notes", "leave_type", "note")} or None
        return row

    employee = _row(emp)
    if not _is_hr(user):
        # F-29: health and belief data (Art. 9 GDPR) only for HR, also when another account was given personnel.read
        employee["severe_disability"] = employee["church_tax"] = None
    return {
        "employee": employee,
        "active_contract": _row(active) if active else None,
        "contracts": [_row(c) for c in contracts],
        "documents": [_doc_dict(d, b) for d, b in docs],
        "events": [_event_row(e) for e in events],
        "leaves": [_row(l) if _is_hr(user) else _mask_leave_fields(_row(l)) for l in leaves],
        "leave_summary": {
            "year": year,
            "vacation_entitlement": active.vacation_days if active else None,
            "vacation_adjustment": float(vacation_adjustments),
            "vacation_used": used,
            "vacation_pending": pending_vacation,
            "vacation_remaining": float(active.vacation_days + vacation_adjustments - used) if active else None,
            # 0.15: outside HR only the absence days (「缺勤」), not that they were sick days
            **({"sick_days": sick} if _is_hr(user) else {"sick_days": None, "absence_days": sick}),
        },
        "performance_month": perf[0] if perf else None,
    }


@router.get("/reminders")
def reminders(days: int = Query(60, ge=1, le=365), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """即将到期：合同结束、试用期结束、证件/工作许可到期。"""
    _hr(user)
    today = business_date()
    horizon = today + timedelta(days=days)
    employees = db.scalars(scoped_employees(select(Employee), user)).all()
    names = {e.id: (e.name, e.emp_no) for e in employees}
    employee_ids = list(names)
    if not employee_ids:
        return []
    out = []
    for c in db.scalars(select(EmployeeContract).where(
        EmployeeContract.employee_id.in_(employee_ids),
        EmployeeContract.status == "active",
    )).all():
        for kind, d in (("contract_end", c.end_date), ("probation_end", c.probation_end)):
            if d and today - timedelta(days=7) <= d <= horizon:
                out.append({"kind": kind, "date": d, "employee_id": c.employee_id,
                            "employee": names.get(c.employee_id, ("?", ""))[0], "ref": c.contract_no})
    for d in db.scalars(select(EmployeeDocument).where(
        EmployeeDocument.employee_id.in_(employee_ids),
        EmployeeDocument.is_deleted == False,  # noqa: E712
        EmployeeDocument.valid_until.is_not(None),
        EmployeeDocument.valid_until <= horizon,
    )).all():
        out.append({"kind": "document_expiry", "date": d.valid_until, "employee_id": d.employee_id,
                    "employee": names.get(d.employee_id, ("?", ""))[0], "ref": d.title})
    return sorted(out, key=lambda r: r["date"])


# ═════════════════════════════════════════════════════════════════════
#  档案文件
# ═════════════════════════════════════════════════════════════════════
@router.post("/employees/{emp_id}/documents", status_code=201)
async def upload_document(
    emp_id: int,
    file: UploadFile = File(...),
    category: str = Form("other"),
    title: Optional[str] = Form(None),
    valid_until: Optional[str] = Form(None),
    notes: Optional[str] = Form(None),
    event_id: Optional[int] = Form(None),
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    _hr(user)
    require_permission(user, "employees.write")
    emp = _scoped_emp(db, emp_id, user)
    if category not in DOC_CATEGORIES:
        raise HTTPException(400, f"未知文件类别 {category}")
    if event_id:
        ev = db.get(EmployeeEvent, event_id)
        if ev is None or ev.employee_id != emp.id:
            raise HTTPException(400, "关联的事件不属于该员工")
    blob = await store_upload(db, file, user.display_name)
    doc = EmployeeDocument(employee_id=emp.id, category=category, title=(title or blob.filename)[:200], file_id=blob.id,
                           source="upload", event_id=event_id, notes=notes, uploaded_by=user.display_name,
                           valid_until=date.fromisoformat(valid_until) if valid_until else None)
    db.add(doc)
    db.flush()
    if not event_id:
        _event(db, emp, "document", f"上传文件：{doc.title}", user, details={"category": category, "document_id": doc.id})
    db.commit()
    return _doc_dict(doc, blob)


@router.get("/documents/{doc_id}/file")
def download_document(doc_id: int, inline: bool = False, user: User = Depends(get_current_user),
                      db: Session = Depends(get_db)):
    _hr(user)
    doc = _scoped_document(db, doc_id, user)
    if not _is_hr(user) and is_sick_document(db, doc):
        raise HTTPException(404, "文件不存在")   # 0.15: a sick note stays with HR, whichever route asks for it
    blob = db.get(FileBlob, doc.file_id)
    if blob is None:
        raise HTTPException(404, "文件内容不存在")
    db.add(HRDataAccessLog(
        actor=user.display_name or user.username, department="personnel",
        purpose=f"document_download:{doc.category}", record_count=1,
        fields_json=json.dumps(["employee_document_id", "category", "title"], ensure_ascii=False),
    ))
    db.commit()
    return file_response(blob, inline=inline)


@router.delete("/documents/{doc_id}")
def delete_document(doc_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """软删除：文件仍保留在数据库中以备审计，档案中不再显示。"""
    _hr(user)
    require_permission(user, "employees.write")
    doc = _scoped_document(db, doc_id, user)
    if not _is_hr(user) and is_sick_document(db, doc):
        raise HTTPException(404, "文件不存在")   # 0.15
    doc.is_deleted, doc.deleted_by, doc.deleted_at = True, user.display_name, datetime.utcnow()
    _event(db, db.get(Employee, doc.employee_id), "note", f"删除文件：{doc.title}", user, details={"document_id": doc.id})
    db.commit()
    return {"ok": True}


# ═════════════════════════════════════════════════════════════════════
#  录用 / 合同 / 修订 / 调薪 / 绩效 / 请假 / 警告 / 离职 / 备注
# ═════════════════════════════════════════════════════════════════════
class HireIn(BaseModel):
    join_date: date
    position: Optional[str] = None
    primary_warehouse: Optional[str] = None
    department: Optional[str] = None
    # the first login, as for a new employee in the roster (routers/employees.create_employee)
    account_username: Optional[str] = None
    account_password: Optional[str] = None
    account_lang: Optional[str] = None      # the language the account reads and gets its messages in
    grade: str = "P1"
    hourly_rate: Optional[float] = None
    source_type: str = "own"
    supplier_id: Optional[int] = None
    biz_line: str = "渊博"


@router.post("/talent/{talent_id}/hire", status_code=201)
def hire_from_talent(talent_id: int, body: HireIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """人才库候选人 → 员工档案（招聘与人事打通）。"""
    _hr(user)
    require_permission(user, "employees.write")
    # The same first password as 花名册 › 新增员工 asks for. Without one the account got a random password nobody
    # knew, while the system counted the person as reachable: the 入职材料 list and its reminders went to a login
    # that could not be used (patrol 2026-11-20).
    if (body.account_username or "").strip():
        from backend.services.login_id import clean_username
        clean_username(body.account_username)
    if not body.account_password or len(body.account_password) < 8:
        raise HTTPException(422, "新员工必须设置至少 8 位初始密码")
    if len(body.account_password.encode("utf-8")) > 72:
        raise HTTPException(422, "初始密码不能超过 72 个 UTF-8 字节")
    require_employee_assignment_scope(
        db,
        user,
        supplier_id=body.supplier_id,
        warehouse=body.primary_warehouse,
        biz_line=body.biz_line,
    )
    t = db.get(TalentPool, talent_id)
    if t is None:
        raise HTTPException(404, "候选人不存在")
    if t.pool_status == "hired" and "→ 员工" in (t.notes or ""):
        raise HTTPException(400, "该候选人已转为员工")
    from backend.routers.employees import _create_employee_account, _next_emp_no
    from backend.services import positions
    # 职位表 (decision A): the position HR picks; else the candidate's wished one only when it is a listed position
    position = (positions.require_position(db, body.position) if body.position
                else (t.position if positions.by_name(db, t.position) is not None else None))
    rate = body.hourly_rate or t.expected_rate
    if (body.source_type or "own") == "own":
        floor = minimum_wage_floor(db, max(body.join_date or business_date(), business_date()))
        if rate is None:
            rate = floor
        elif rate < floor:
            raise HTTPException(400, f"时薪 €{rate:.2f} 低于适用的最低工资 €{floor:.2f}/h（MiLoG）")
    from backend.services.departments import require_department
    emp = Employee(emp_no=_next_emp_no(db), name=t.name, phone=t.phone, nationality=t.nationality,
                   languages=t.languages, skills=t.skills, position=position,
                   primary_warehouse=(body.primary_warehouse or "").strip().upper() or None, grade=body.grade,
                   department=require_department(db, body.department),
                   # 组织层级 from the 职位表, as in the roster: the person is on the site's lists from the first day
                   org_tier=positions.by_name(db, position).tier if position else None,
                   hourly_rate=rate, source_type=body.source_type,
                   supplier_id=body.supplier_id, biz_line=body.biz_line, status="active", join_date=body.join_date)
    if emp.org_tier:
        from backend.services.org import check_employee
        check_employee(db, emp)   # office / region tier records have no warehouse
    db.add(emp)
    db.flush()
    _create_employee_account(db, emp, username=body.account_username, initial_secret=body.account_password, actor=user,
                             lang=body.account_lang)
    from backend.services.role_sync import follow_position
    follow_position(db, emp, user)          # the position's role (an office role: confirmed by 管理员 / 董事长)
    from backend.services.hr_management import ensure_onboarding_tasks
    ensure_onboarding_tasks(db, emp, user.display_name)
    t.pool_status = "hired"
    match = db.scalar(select(TalentDemandMatch).where(
        TalentDemandMatch.candidate_id == t.id,
        TalentDemandMatch.status.in_(["proposed", "accepted"]),
    ).order_by(TalentDemandMatch.created_at.desc()))
    if match:
        match.status = "hired"
        demand = db.get(DispatchDemand, match.demand_id)
        if demand:
            hired_matches = db.scalar(select(func.count(TalentDemandMatch.id)).where(
                TalentDemandMatch.demand_id == demand.id,
                TalentDemandMatch.status == "hired",
            )) or 0
            demand.matched_count = int(hired_matches)
            demand.status = "filled" if hired_matches >= demand.headcount else "recruiting"
    t.notes = ((t.notes + "\n") if t.notes else "") + f"→ 员工 {emp.emp_no}（{business_date():%Y-%m-%d} {user.display_name}）"
    ev = _event(db, emp, "hired", "录用入职", user, event_date=body.join_date,
                details={"from_talent_id": t.id, "referrer": t.referrer, "position": emp.position, "source": t.source})
    if t.cv_file_id:  # 官网投递的简历归入员工档案
        db.add(EmployeeDocument(employee_id=emp.id, category="application", title="简历 / Lebenslauf",
                                file_id=t.cv_file_id, event_id=ev.id, uploaded_by=user.display_name))
    if not emp.email and t.email:   # the e-mail logs in (services/login_id): only when it is nobody else's
        from backend.services.login_id import check_employee_email
        try:
            check_employee_email(db, t.email, emp)
            emp.email = t.email
        except HTTPException:
            t.notes = ((t.notes + "\n") if t.notes else "") + f"邮箱 {t.email} 已经用在别人身上，没有写进员工档案"
    from backend.services.account_sync import follow_record
    follow_record(db, emp, user, why="人才库转正")   # 花名册 → 账号: name, e-mail, warehouse
    from backend.services.onboarding_docs import open_on_hire
    open_on_hire(db, emp, user.display_name)          # 入职材料 (F-47): the list goes out with the hire
    db.commit()
    return {"employee_id": emp.id, "emp_no": emp.emp_no}


class ContractIn(BaseModel):
    contract_type: str = "befristet"
    # Arbeitgeber: the group company that signs this contract (required with several active companies; default = the
    # employee's current employer). Another employer = a new employment relationship = a new contract (never an amendment)
    employer_entity_id: Optional[int] = None
    position: Optional[str] = None
    warehouse_code: Optional[str] = None
    start_date: date
    end_date: Optional[date] = None
    probation_end: Optional[date] = None
    weekly_hours: float = Field(40.0, gt=0, le=60)
    workdays_per_week: int = Field(5, ge=1, le=6)
    hourly_rate: Optional[float] = Field(None, gt=0)  # required except for "ausbildung" (paid a monthly allowance)
    vacation_days: Optional[int] = Field(None, ge=0, le=60)
    notice_period: Optional[str] = None
    signed_date: Optional[date] = None
    status: str = "active"  # draft / active
    notes: Optional[str] = None
    # Berufsausbildung only (BBiG); checked in services/ausbildung.check_contract
    training_occupation: Optional[str] = Field(None, max_length=120)
    training_months: Optional[int] = Field(None, ge=1, le=63)  # Teilzeit up to 1.5 × 42 (§ 7a Abs. 2 BBiG)
    entry_year: Optional[int] = Field(None, ge=2000, le=2100)
    allowance_by_year: Optional[list[float]] = Field(None, max_length=6)  # one per training year, Teilzeit up to 6
    school_days_per_week: Optional[float] = Field(None, ge=0, le=5)
    ihk_registered_at: Optional[date] = None
    trainer_username: Optional[str] = Field(None, max_length=50)
    trainer_aevo: Optional[bool] = None
    health_exam_initial_at: Optional[date] = None
    credited_months: Optional[int] = Field(None, ge=0, le=47)    # already done elsewhere / credited (§§ 7, 8 BBiG)
    tarif_bound: Optional[bool] = None                          # binding collective agreement (§ 17 Abs. 3 BBiG)
    tariff_name: Optional[str] = Field(None, max_length=120)
    # 0.4: a contract with another group company that overlaps the current one is refused (409) unless HR confirms this
    # is a change of employer — then the old contract ends the day before and the employer-change checklist is created
    employer_change: bool = False


EMPLOYER_CHANGE_BY_AMENDMENT = "换雇主公司是新的劳动关系：请签一份新的劳动合同（或书面转移协议），从新公司开始的那天起"


def _contract_employer(db: Session, emp: Employee, wanted: Optional[int]) -> Optional[int]:
    """The employer (Arbeitgeber) a new contract names: the company chosen, else the employee's current employer, else the
    only active group company. With more than one active company the contract must name one (422), and it must be an
    active company: a closed GmbH signs no new contracts. None only while no company is set up at all."""
    from backend.models.group import LegalEntity
    from backend.services.group import active_entities
    actives = active_entities(db)
    eid = wanted if wanted is not None else (emp.entity_id or (actives[0].id if len(actives) == 1 else None))
    if eid is None:
        if len(actives) > 1:
            raise HTTPException(422, "请选「雇主公司」：集团有几家公司，劳动合同必须写明是哪家公司雇用（Arbeitgeber），"
                                     "这份合同期间的工资条、LODAS 和集团内派遣都按这家公司算")
        return None
    e = db.get(LegalEntity, eid)
    if e is None:
        raise HTTPException(422, "雇主公司不存在：请从下拉框里选一家集团公司")
    if e.status != "active":
        raise HTTPException(422, f"{e.name} 已停用，不能再签新的劳动合同：请选一家在用的集团公司")
    return eid


def _employer_label(db: Session, entity_id: Optional[int]) -> str:
    from backend.models.group import LegalEntity
    e = db.get(LegalEntity, entity_id) if entity_id else None
    return (e.short_name or e.name) if e else "—"


def _guard_unrecorded_employment(db: Session, emp: Employee, new_employer: Optional[int], start: date,
                                 reference: Optional[EmployeeContract], skip: set[int]) -> None:
    """An employee without any contract whose recorded company already has days of theirs (timesheets before ``start``)
    first gets that contract recorded before a contract with another company (409), also in a month nobody has paid yet:
    otherwise those days would follow the new company once the cached company switches on the new start
    (apply_due_employers). After a gap between contracts (a rehire) nothing moves. Paid months: paid_months_unchanged."""
    from backend.services.contract_coverage import coverage
    if reference is not None or any(x.contract.id not in skip for x in coverage(db, emp.id)):
        return
    current = emp.entity_id
    if not new_employer or not current or current == new_employer:
        return
    if db.scalar(select(Timesheet.id).where(
            Timesheet.employee_id == emp.id, Timesheet.work_date < start, Timesheet.approval_status != "rejected").limit(1)):
        old = _employer_label(db, current)
        raise HTTPException(409, f"这位员工记在「{old}」名下、已经有工时，但系统里还没有劳动合同：请先把和「{old}」现有的劳动合同补录进来"
                                 f"（雇主公司选「{old}」，从入职那天起），再签和「{_employer_label(db, new_employer)}」的新合同——"
                                 f"这样 {start:%d.%m.%Y} 之前的天数仍归「{old}」，工资条和 LODAS 不会被挪到新公司")


def _minimum_wage_floor(db, effective_date: date, employee_id: Optional[int] = None) -> float:
    return minimum_wage_floor(db, effective_date, employee_id)


def _check_contract(body, db: Session, employee_id: Optional[int] = None) -> tuple[list[str], dict]:
    """422/400 on a statutory problem → (warnings, values to store). An apprenticeship is checked against the BBiG /
    JArbSchG (minimum allowance instead of MiLoG); every other type clears the training fields."""
    if body.contract_type not in CONTRACT_TYPES:
        raise HTTPException(400, f"未知合同类型 {body.contract_type}")
    if body.end_date and body.end_date < body.start_date:
        raise HTTPException(400, "结束日期早于开始日期")
    if body.contract_type == "ausbildung":
        from backend.services import ausbildung
        return ausbildung.check_contract(db, body, employee_id)
    if getattr(body, "hourly_rate", None) is None:
        raise HTTPException(422, "请填写时薪")
    if body.contract_type == "befristet" and not body.end_date:
        raise HTTPException(400, "定期合同需填写结束日期")
    if body.contract_type == "kurzfristig":
        # framework agreement for short-term assignments: at most one year, otherwise the
        # assignments are no longer treated as short-term employment
        if not body.end_date:
            raise HTTPException(400, "短期用工框架协议需填写结束日期（最长 1 年）")
        if (body.end_date - body.start_date).days >= 366:
            raise HTTPException(400, "短期用工框架协议最长 1 年；到期后重新签")
    # a worker contract (also the Übernahme after the exam) always has the MiLoG floor, even while training still runs
    floor = minimum_wage_floor(db, body.start_date, employee_id, apprentice_exempt=False)
    if body.hourly_rate < floor:
        raise HTTPException(400, f"合同起始日适用的工资底线（法定最低工资；派遣期间含集体合同工资）为 €{floor:.2f}/h，请核对适用工资规则")
    return [], {k: None for k in TRAINING_INPUT_FIELDS if hasattr(body, k)}


def _apply_contract_pay(emp: Employee, c: EmployeeContract, from_training: bool, today: date) -> list[str]:
    """Pay model of a contract that has started (on signing, or by the HR job on its start date): a training contract
    pays the monthly allowance (§ 17 BBiG, payroll never pays hours × rate); the contract after a training goes back
    to hourly pay. Other contracts only set the hourly rate."""
    emp.hourly_rate = c.hourly_rate
    c.pay_switch_pending = False
    if c.contract_type == "ausbildung":
        from backend.services.ausbildung import allowance_on
        amount = allowance_on(c, max(today, c.start_date))
        c.monthly_allowance = amount if amount is not None else c.monthly_allowance
        emp.pay_type, emp.monthly_salary = "salary", c.monthly_allowance
        return []
    if from_training and emp.pay_type == "salary":
        emp.pay_type, emp.monthly_salary = "hourly", None
        return ["学徒转正式合同：薪资方式已改回按小时计薪。如果签的是固定月薪合同，请在员工档案改成固定月薪并填月薪"]
    return []


@router.post("/employees/{emp_id}/contracts", status_code=201)
def create_contract(emp_id: int, body: ContractIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _hr(user)
    require_permission(user, "employees.write")
    emp = _scoped_emp(db, emp_id, user, "employees.write")
    from backend.services.positions import require_position
    body.position = require_position(db, body.position, emp.position)   # 职位表 (decision A): the contract's position too
    db.flush()
    db.refresh(emp, with_for_update=True)
    home_before = emp.primary_warehouse
    body.employer_entity_id = _contract_employer(db, emp, body.employer_entity_id)
    warnings, checked = _check_contract(body, db, emp.id)
    if body.status not in ("draft", "active"):
        raise HTTPException(400, "status 只能是 draft 或 active")
    require_employee_assignment_scope(
        db,
        user,
        supplier_id=emp.supplier_id,
        warehouse=body.warehouse_code or emp.primary_warehouse,
        biz_line=emp.biz_line,
    )
    active_contract = _active_contract(db, emp.id)
    # the contract in force up to the new start, not one this contract replaces before its first day (cancelled below)
    previous = _contract_before(db, emp.id, body.start_date)
    training = body.contract_type == "ausbildung"
    today = business_date()
    replaced_ahead = [] if body.status != "active" else [
        o for o in db.scalars(select(EmployeeContract).where(EmployeeContract.employee_id == emp.id,
                                                             EmployeeContract.status == "active")).all()
        if _replaced_before_start(o, body.start_date, today)]
    skip = {o.id for o in replaced_ahead}
    # what this contract replaces from its first day (a training that has started, corrected from its own start date),
    # else the one it follows without a gap; across a gap (a rehire) neither
    in_force = _contract_in_force(db, emp.id, body.start_date, skip)
    reference = in_force or _contract_in_force(db, emp.id, body.start_date - timedelta(days=1), skip)
    # a rate set through a salary approval is only changed through one, even on a contract that has not started yet
    approved = next((o for o in replaced_ahead if o.contract_type != "ausbildung" and _rate_set_by_salary_approval(db, o)), None)
    # another employer than the contract it follows: a new employment relationship; the old one ends the day before (below).
    # Its rate is no exception to the salary approval (a round trip through another group company would bypass it)
    old_employer = (reference.employer_entity_id or emp.entity_id) if reference is not None else None
    employer_change = bool(body.employer_entity_id and old_employer and old_employer != body.employer_entity_id)
    # 0.4: contracts with another group company covering a day of the new one (one employer per person and day); 0.3: the
    # violations of the person's placements before this contract, so that only the ones it adds block it (below)
    from backend.services import may_work
    from backend.services.employer_contracts import (correct_stale_other_employer, employer_change_checklist,
                                                     employer_change_detail, other_employer_overlaps)
    other_employers = other_employer_overlaps(db, emp, body.employer_entity_id, body.start_date, body.end_date) \
        if body.status == "active" else []
    # B2-P5 / F-P5: a contract of another company that has already ended or was revised and still covers a day of the new
    # one is corrected with the employer change too (below, inside the paid-month guard): it ends on D−1, or is cancelled
    # when it starts on or after D — otherwise two employers would cover the same days
    stale = [o for o in other_employers if o["status"] != "active"]
    corrected: list[dict] = []
    placements_before = may_work.employee_problems(db, emp.id) if body.status == "active" else {}
    if body.status == "active":
        _guard_unrecorded_employment(db, emp, body.employer_entity_id, body.start_date, reference, skip)
    if body.status == "active" and not training:
        if approved and body.hourly_rate != approved.hourly_rate:
            raise HTTPException(409, f"被替换的合同 {approved.contract_no} 还没开始，但它的时薪 €{approved.hourly_rate:.2f} 是经调薪审批定的："
                                     "改成别的时薪必须先提交并执行调薪审批。未经调薪审批的转正合同（培训期间签的）由合同本身定首份工资，"
                                     "可以直接换成新时薪")
        # an apprenticeship is paid its allowance and the contract after it (or replacing it) sets the first wage
        # (MiLoG floor checked above); a rehire after a gap sets a new first wage
        if (active_contract and reference and reference.contract_type != "ausbildung"
                and body.hourly_rate != emp.hourly_rate):
            raise HTTPException(409, "合同起始日有在用合同（或紧接着上一份合同）时，改时薪必须先提交并执行调薪审批"
                                     "（换到另一家集团公司的新合同也一样：同样的时薪可以直接签，新时薪先走调薪审批）。"
                                     "不需要调薪审批的：培训合同之后或替换培训合同的合同（定首份工资），中断后重新入职的合同")
    data = {**body.model_dump(exclude={"employer_change"}), **checked}
    data["vacation_days"] = data["vacation_days"] if data["vacation_days"] is not None else round(24 * body.workdays_per_week / 6)
    data["probation_end"] = data["probation_end"] or (body.start_date + timedelta(days=182))  # default: 6 months
    c = EmployeeContract(employee_id=emp.id, created_by=user.display_name,
                         contract_no=next_sequence_no(db, EmployeeContract, EmployeeContract.contract_no, make_prefix("AV")),
                         **data)
    from backend.services.personnel_corrections import snapshot, capture
    prior = snapshot(db, emp) if (c.status == "active" and c.start_date > today and not c.signed_date
                                  and not employer_change and not other_employers and not training and not stale) else None
    # everything below that ends, cancels or truncates a contract (and the pay fields that go with it) is one change:
    # refused with 409, and nothing kept, when it would move a day of a paid month to another employer or pay basis —
    # e.g. a backdated contract with the old employer that cancels a later contract whose payslip is issued
    with paid_months_unchanged(db, emp):
        if c.status == "active":
            for old in db.scalars(select(EmployeeContract).where(EmployeeContract.employee_id == emp.id,
                                                                 EmployeeContract.status == "active")).all():
                if old.id in skip:
                    # replaced before its first day (e.g. a training signed ahead, then a contract that starts earlier):
                    # it never takes effect, never covers a day and its pay switch never runs
                    old.status, old.pay_switch_pending = "cancelled", False
                    continue
                if old.start_date > c.start_date:
                    # the new contract starts before this one and replaces it entirely (e.g. backdated from 01.10 over a
                    # training that starts 02.11): it covers no day and its pay switch never runs
                    old.status, old.pay_switch_pending = "cancelled", False
                    continue
                old.status = "ended"
                if old.start_date >= c.start_date:
                    # replaced from its own first day once it has started (e.g. HR correcting a training entered with the
                    # wrong type): a pay switch still due today must not run after this one
                    old.pay_switch_pending = False
                # a superseded contract ends the day before the new one starts (e.g. framework → Minijob mid-year); one
                # replaced from its own first day then covers no day at all (contract_coverage), also not after a shorter
                # replacement ends
                if old.start_date <= c.start_date and (old.end_date is None or old.end_date >= c.start_date):
                    old.end_date = c.start_date - timedelta(days=1)
            if stale:
                # F-P5: the ended / revised contracts of another company inside the new one's days (audited; rolled back
                # with everything else on any 409 below, and refused by the paid-month guard when a paid month would change)
                corrected = correct_stale_other_employer(db, stale, c, user)
                if emp.leave_date is not None and emp.leave_date >= c.start_date and (
                        c.end_date is None or c.end_date > emp.leave_date):
                    # the leave date of the employment that ended with the old company: the person keeps working under the
                    # new contract after it (a later day would otherwise be hidden from payroll and the paid-month guard)
                    warnings.append(f"员工档案上的离职日 {emp.leave_date:%d.%m.%Y} 是和旧公司那段劳动关系的，新合同在那以后仍然有效："
                                    "离职日已清空。旧公司的离职申报照常办（见换公司清单）")
                    emp.leave_date = None
            if c.position and c.position != emp.position:
                emp.position = c.position
                from backend.services.role_sync import follow_position
                follow_position(db, emp, user)
            sites_status_before = (emp.primary_warehouse, emp.status)
            emp.primary_warehouse = c.warehouse_code or emp.primary_warehouse
            emp.join_date = emp.join_date or c.start_date
            emp.status = "active"
            if (emp.primary_warehouse, emp.status) != sites_status_before:
                # 花名册 → 账号: the contract's warehouse; back on the same record: the login the leave closed opens again
                from backend.services.account_sync import follow_record
                follow_record(db, emp, user, changed=["primary_warehouse", "status"], why="劳动合同生效")
            if emp.leave_date is not None and c.start_date > emp.leave_date:
                # rehired on the same record: the old leave date no longer ends the employment (it would otherwise hide
                # every later day from payroll and from the paid-month guard)
                emp.leave_date = None
            # Employee.entity_id caches the employer of the contract in force today; a contract that starts later switches
            # it on its start date (apply_due_employers, HR job)
            if c.employer_entity_id and c.start_date <= today and (c.end_date is None or c.end_date >= today):
                emp.entity_id = c.employer_entity_id
            if employer_change:
                old_name, new_name = _employer_label(db, old_employer), _employer_label(db, c.employer_entity_id)
                warnings.append(
                    f"这是新的劳动关系：{old_name} 的合同到 {c.start_date - timedelta(days=1):%d.%m.%Y} 结束，"
                    f"{c.start_date:%d.%m.%Y} 起由 {new_name} 雇用。工资按天分开：之前的天数进 {old_name} 的工资条和 LODAS，"
                    f"之后的进 {new_name} 的。{old_name} 要办离职申报（Abmeldung，§ 28a SGB IV）、出 Urlaubsbescheinigung"
                    f"（§ 6 Abs. 2 BUrlG），没休的年假折现（§ 7 Abs. 4 BUrlG）、Zeitkonto 最晚在下个月结清（§ 2 Abs. 2 MiLoG）——"
                    f"书面转移协议约定由 {new_name} 接管的除外（需确认）；{new_name} 办入职申报（Anmeldung）。"
                    "公司整体或部门转过去属于企业转让（§ 613a BGB，劳动关系自动转移，要书面告知员工），请先和律师确认（需确认）")
            # coming from a training when a training is in force up to the new start (a cancelled one never paid an
            # allowance; a running one does until the new start even when its signed-ahead follow-up is replaced), or when
            # it replaces a training that has started from that training's own first day (HR correcting the contract type)
            from_training = any(x is not None and x.contract_type == "ausbildung" for x in (previous, in_force))
            if c.start_date > today:
                # signed ahead: the current contract keeps paying until the start date (for a training § 17 Abs. 1, § 18
                # Abs. 1 BBiG); the scheduled HR job (apply_due_contract_pay) switches pay model and rate on that day, so a
                # new rate never reaches hours worked before the contract starts
                c.pay_switch_pending = True
                warnings.append(
                    f"培训合同 {c.start_date:%d.%m.%Y} 才开始：在那之前照旧按现在的合同和时薪发工资；到开始那天系统自动改成按月发培训津贴"
                    "（§ 17 Abs. 1、§ 18 Abs. 1 BBiG）" if training else
                    f"正式合同 {c.start_date:%d.%m.%Y} 才开始：培训结束前照发培训津贴（§ 17 Abs. 1、§ 18 Abs. 1 BBiG，上职业学校的时间照付，"
                    "§ 15 BBiG）；到开始那天系统自动改回按小时计薪。签的是固定月薪的，请在那天以后到员工档案改成固定月薪" if from_training else
                    f"新合同 {c.start_date:%d.%m.%Y} 才开始：在那之前照旧按现在的合同和时薪 €{emp.hourly_rate or 0:.2f} 发工资；"
                    f"到开始那天系统自动启用新时薪 €{c.hourly_rate:.2f}")
            else:
                warnings += _apply_contract_pay(emp, c, from_training, today)
        db.add(c)
        db.flush()
        if c.status == "active":
            # 0.3 (contract create is one of the four entry points of the AÜG / employer rules) and 0.4: refused with 409 and
            # nothing kept (the savepoint is rolled back) — the other company's contract stays as it was
            added = may_work.new_problems(db, emp.id, placements_before)
            placements = may_work.placements_detail(
                added, "这份合同会让下面的驻场违反派遣 / 雇主规则，请先结束或改派这些驻场，再签合同") if added else None
            if other_employers and not body.employer_change:
                raise HTTPException(409, employer_change_detail(db, other_employers, c.employer_entity_id, c.start_date, placements))
            if placements:
                raise HTTPException(409, placements)
    checklist = []
    if c.status == "active" and (employer_change or other_employers):
        # the employer-change checklist (B§3.4): tasks on the person's checklist, not only a hint
        checklist = employer_change_checklist(
            db, emp, c, old_employer if employer_change else other_employers[0]["employer_entity_id"], user.display_name)
    if c.status == "active":
        for old_comp in db.scalars(select(EmployeeCompensation).where(
            EmployeeCompensation.employee_id == emp.id,
            EmployeeCompensation.status == "active",
        )).all():
            old_comp.status = "ended"
            old_comp.effective_until = c.start_date - timedelta(days=1)
        db.add(EmployeeCompensation(
            employee_id=emp.id, grade_code=emp.grade, effective_from=c.start_date,
            base_hourly_rate=c.hourly_rate, components_json="[]", status="active",
            notes="由生效劳动合同初始化", created_by=user.display_name,
        ))
    if prior is not None:
        capture(db, emp, "contract", c.id, prior)
    details = {"type": c.contract_type, "start": c.start_date, "end": c.end_date, "hourly_rate": c.hourly_rate,
               "weekly_hours": c.weekly_hours, "employer": _employer_label(db, c.employer_entity_id) if c.employer_entity_id else None}
    if training:
        details = {**details, "hourly_rate": None, "occupation": c.training_occupation, "months": c.training_months,
                   "allowance_by_year": c.allowance_by_year, "trainer": c.trainer_username}
    if corrected:
        details = {**details, "corrected_contracts": corrected}   # F-P5: the other company's contracts it ended / cancelled
        warnings.append("另一家公司已经结束 / 已被修订的合同也一并更正（换公司确认）："
                        + "；".join(x["text"] for x in corrected) + "。已写入审计")
    ev = _event(db, emp, "contract", f"签订{'（草稿）' if c.status == 'draft' else ''}{'培训' if training else '劳动'}合同 {c.contract_no}", user,
                event_date=c.signed_date or c.start_date, contract_id=c.id, details=details)
    db.commit()
    if emp.primary_warehouse != home_before and emp.user_id and (account := db.get(User, emp.user_id)) is not None:
        # the contract moved the home warehouse: client-WMS access follows it (services/wms_sso.access_for), so end the
        # sessions in every WMS the person may no longer enter (in the background; an unreachable WMS never blocks)
        from backend.services.wms_sso import revoke_lost
        revoke_lost(db, account)
    out = {**_row(c), "event_id": ev.id, "warnings": warnings, "employer_change_checklist": checklist,
           "corrected_contracts": corrected}
    if training:
        from backend.services.ausbildung import template_values
        out["template_values"] = template_values(db, c)
    return out


class AmendIn(BaseModel):
    effective_date: date
    change_summary: str
    employer_entity_id: Optional[int] = None   # never changed by an amendment (422): another employer = a new contract
    position: Optional[str] = None
    warehouse_code: Optional[str] = None
    end_date: Optional[date] = None
    weekly_hours: Optional[float] = Field(None, gt=0, le=60)
    workdays_per_week: Optional[int] = Field(None, ge=1, le=6)
    hourly_rate: Optional[float] = Field(None, gt=0)
    vacation_days: Optional[int] = Field(None, ge=0, le=60)
    notice_period: Optional[str] = None
    # Berufsausbildung only (e.g. extension § 8 Abs. 2 / § 21 Abs. 3 BBiG, higher allowance, new trainer)
    training_occupation: Optional[str] = Field(None, max_length=120)
    training_months: Optional[int] = Field(None, ge=1, le=63)
    allowance_by_year: Optional[list[float]] = Field(None, max_length=6)
    school_days_per_week: Optional[float] = Field(None, ge=0, le=5)
    trainer_username: Optional[str] = Field(None, max_length=50)
    trainer_aevo: Optional[bool] = None
    credited_months: Optional[int] = Field(None, ge=0, le=47)
    tarif_bound: Optional[bool] = None
    tariff_name: Optional[str] = Field(None, max_length=120)


@router.post("/contracts/{contract_id}/amend", status_code=201)
def amend_contract(contract_id: int, body: AmendIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """合同修改：生成新版本（parent_id 指向原合同），原合同标记为已修订。"""
    _hr(user)
    require_permission(user, "employees.write")
    old = db.get(EmployeeContract, contract_id)
    if old is None:
        raise HTTPException(404, "合同不存在")
    if old.status != "active":
        raise HTTPException(400, "只能修改生效中的合同")
    emp = _scoped_emp(db, old.employee_id, user, "employees.write")
    if body.position:
        from backend.services.positions import require_position
        body.position = require_position(db, body.position, old.position)   # 职位表 (decision A)
    if body.employer_entity_id is not None and body.employer_entity_id != (old.employer_entity_id or emp.entity_id):
        # the employer is a party to the contract: another one is a new employment relationship (new contract or a
        # written transfer agreement; a Betriebsübergang § 613a BGB moves it by law — 需确认 with the lawyer)
        raise HTTPException(422, EMPLOYER_CHANGE_BY_AMENDMENT)
    if body.hourly_rate is not None and body.hourly_rate != old.hourly_rate:
        raise HTTPException(409, "调薪必须先提交并执行调薪审批")
    require_employee_assignment_scope(
        db,
        user,
        supplier_id=emp.supplier_id,
        warehouse=body.warehouse_code or emp.primary_warehouse,
        biz_line=emp.biz_line,
    )
    changes = body.model_dump(exclude_unset=True, exclude={"effective_date", "change_summary", "employer_entity_id"})
    training = old.contract_type == "ausbildung"
    if not training:
        changes = {k: v for k, v in changes.items() if k not in TRAINING_INPUT_FIELDS}
    data = {c.name: getattr(old, c.name) for c in EmployeeContract.__table__.columns
            if c.name not in ("id", "contract_no", "parent_id", "status", "created_at", "created_by", "change_summary",
                              "signed_date")}
    data.update({k: v for k, v in changes.items() if v is not None})
    if body.workdays_per_week is not None and (
        body.vacation_days is None or body.vacation_days == old.vacation_days
    ):
        old_days = max(1, int(old.workdays_per_week or 5))
        data["vacation_days"] = round(float(old.vacation_days or 0) * body.workdays_per_week / old_days)
    warnings: list[str] = []
    # 0.3: a revision is one of the four entry points of the AÜG / employer rules (e.g. a training extended into the days of
    # an AÜG placement): only the violations it adds to the person's placements block it
    from backend.services import may_work
    placements_before = may_work.employee_problems(db, emp.id)
    # a revision with another end date, training period or allowance must not change a paid month either (e.g. a training
    # shortened into a month whose allowance is issued): same check as create_contract, 409 and nothing kept
    with paid_months_unchanged(db, emp):
        if training:  # the amended version must still meet BBiG / JArbSchG (allowance, hours, vacation, period)
            from types import SimpleNamespace
            # the entry year follows start − credited months: re-derived (and the rule checked) only when the credited
            # months are part of the amendment (start and entry year cannot be amended); otherwise the stored value is
            # kept — a contract saved before the rule is checked against its own row, with a warning
            rederive = "credited_months" in changes
            if rederive:
                data["entry_year"] = None
            warnings, checked = _check_contract(SimpleNamespace(**data, keep_entry_year=not rederive), db, emp.id)
            data.update(checked)
            # pay follows the contract only once it has started; before that the HR job applies it on the start date
            if data["start_date"] <= business_date() and not data.get("pay_switch_pending"):
                emp.hourly_rate = data["hourly_rate"]
                if emp.pay_type == "salary":
                    emp.monthly_salary = data["monthly_allowance"]
        new = EmployeeContract(**data, contract_no=f"{old.contract_no}-N{db.scalar(select(func.count(EmployeeContract.id)).where(EmployeeContract.parent_id == old.id)) + 1}",
                               parent_id=old.id, status="active", change_summary=body.change_summary,
                               created_by=user.display_name)
        old.status = "amended"
        old.pay_switch_pending = False  # the new version carries the switch still due; the HR job only runs active / ended rows
        if new.position and new.position != emp.position:
            emp.position = new.position
            from backend.services.role_sync import follow_position
            follow_position(db, emp, user)
        db.add(new)
        db.flush()
        added = may_work.new_problems(db, emp.id, placements_before)
        if added:
            raise HTTPException(409, may_work.placements_detail(
                added, "这次修订会让下面的驻场违反派遣 / 雇主规则，请先结束或改派这些驻场，再修订合同"))
    diff ={k: {"from": getattr(old, k), "to": v} for k, v in changes.items() if v is not None and getattr(old, k) != v}
    ev = _event(db, emp, "amendment", f"合同修订 {new.contract_no}：{body.change_summary[:80]}", user,
                event_date=body.effective_date, contract_id=new.id, details={"changes": diff, "parent": old.contract_no})
    db.commit()
    return {**_row(new), "event_id": ev.id, "warnings": warnings}


class SalaryIn(BaseModel):
    new_rate: float = Field(..., gt=0)
    effective_date: date
    reason: Optional[str] = None
    structure_id: Optional[int] = None


def _request_approval(db: Session, emp: Employee, approval_type: str, payload: dict, user: User) -> PersonnelApproval:
    approval = PersonnelApproval(
        employee_id=emp.id,
        approval_type=approval_type,
        status="pending",
        payload=json.dumps(payload, ensure_ascii=False),
        requested_by=_actor(user),
    )
    db.add(approval)
    db.flush()
    request_event = _event(
        db,
        emp,
        approval_type,
        f"{APPROVAL_LABELS[approval_type]}申请待审批",
        user,
        details={"approval_id": approval.id, "approval_status": "pending"},
    )
    approval.request_event_id = request_event.id
    _approval_audit(db, approval, "requested", user)
    return approval


def _scoped_approval_row(db: Session, approval_id: int, user: User):
    stmt = scoped_employees(
        select(PersonnelApproval, Employee)
        .join(Employee, Employee.id == PersonnelApproval.employee_id)
        .where(PersonnelApproval.id == approval_id),
        user,
    )
    return db.execute(stmt).first()


def _require_approval_view(user: User, approval: PersonnelApproval) -> None:
    if approval.approval_type in _decidable_types(user):
        return
    require_permission(user, "personnel.request")
    if approval.requested_by != _actor(user):
        raise HTTPException(404, "审批不存在")


def _approval_documents(db: Session, approval_ids: list[int]) -> dict[int, list[dict]]:
    if not approval_ids:
        return {}
    documents: dict[int, list[dict]] = {}
    rows = db.execute(
        select(EmployeeDocument, FileBlob)
        .join(FileBlob, FileBlob.id == EmployeeDocument.file_id)
        .where(EmployeeDocument.approval_id.in_(approval_ids), EmployeeDocument.is_deleted == False)  # noqa: E712
        .order_by(EmployeeDocument.created_at)
    ).all()
    for document, blob in rows:
        documents.setdefault(document.approval_id, []).append(_doc_dict(document, blob))
    return documents


def _approval_dict(
    approval: PersonnelApproval,
    employee: Employee,
    *,
    attachments: Optional[list[dict]] = None,
    audits: Optional[list[PersonnelApprovalAudit]] = None,
    viewer: Optional[User] = None,
) -> dict:
    out = {
        **_row(approval),
        "status": "pending" if approval.status == "requested" else approval.status,
        "payload": _approval_payload(approval),
        "employee_name": employee.name,
        "emp_no": employee.emp_no,
        "attachments": attachments or [],
        "audit": [{**_row(audit)} for audit in (audits or [])],
    }
    if viewer is None:
        return out
    try:
        _require_decision_right(viewer, approval)
        # the approval page shows 批准 / 驳回 only when this is true (decide_approval refuses the requester too)
        out["can_decide"] = (approval.approval_type in _decidable_types(viewer)
                             and approval.requested_by != _actor(viewer))
    except HTTPException:
        out["can_decide"] = False
    if not _is_hr(viewer) and _is_sick_leave(approval):
        # 0.15: outside HR a sick leave is 「缺勤」 — no type, notes, sick note or comments about it
        out["payload"] = _mask_leave_fields(out["payload"])
        out["decision_note"] = None
        out["attachments"] = []
        out["audit"] = [{**a, "note": None} for a in out["audit"]]
    return out


@router.post("/employees/{emp_id}/salary", status_code=201)
def salary_change(emp_id: int, body: SalaryIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    emp = _scoped_emp(db, emp_id, user, "personnel.request")
    floor = _minimum_wage_floor(db, body.effective_date, emp.id)
    if body.new_rate < floor:
        raise HTTPException(400, f"生效日期适用的工资底线（法定最低工资；派遣期间含集体合同工资）为 €{floor:.2f}/h")
    payload = body.model_dump(mode="json")
    if body.structure_id:
        structure = db.get(CompensationStructure, body.structure_id)
        if structure is None or not structure.is_active:
            raise HTTPException(404, "薪酬结构不存在或已停用")
        if body.effective_date < structure.effective_from or (structure.effective_until and body.effective_date > structure.effective_until):
            raise HTTPException(400, "生效日期不在薪酬结构适用期间内")
        if round(body.new_rate, 2) != round(structure.base_hourly_rate, 2):
            raise HTTPException(409, "调薪时薪必须与所选薪酬结构一致")
        payload["structure_components"] = json.loads(structure.components_json or "[]")
        payload["grade_code"] = structure.grade_code
    approval = _request_approval(db, emp, "salary", payload, user)
    db.commit()
    return {"ok": True, "approval_id": approval.id, "status": approval.status}


class ReviewIn(BaseModel):
    period_from: date
    period_to: date
    rating: int = Field(..., ge=1, le=5)
    summary: Optional[str] = None
    strengths: Optional[str] = None
    improvements: Optional[str] = None
    goals: Optional[str] = None
    include_ops: bool = True


@router.post("/employees/{emp_id}/reviews", status_code=201)
def performance_review(emp_id: int, body: ReviewIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _hr(user)
    require_permission(user, "employees.write")
    emp = _scoped_emp(db, emp_id, user, "employees.write")
    ops = None
    if body.include_ops:
        rows = compute_performance(db, body.period_from, body.period_to, group_by="employee", employee_id=emp_id)
        if rows:
            r = rows[0]
            ops = {k: r.get(k) for k in ("efficiency", "quality_score", "score", "grade", "total_hours", "qty", "error_rate", "days")}
    ev = _event(db, emp, "performance", f"绩效评估 {body.period_from:%Y-%m-%d}—{body.period_to:%Y-%m-%d}：{body.rating}/5", user,
                event_date=body.period_to, details={**body.model_dump(exclude={"include_ops"}), "ops": ops})
    db.commit()
    return {"ok": True, "event_id": ev.id, "ops": ops}


class LeaveIn(BaseModel):
    leave_type: str
    start_date: date
    end_date: date
    days: Optional[float] = Field(None, ge=0)
    status: str = "pending"
    notes: Optional[str] = None


@router.post("/employees/{emp_id}/leaves", status_code=201)
def create_leave(emp_id: int, body: LeaveIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    emp = _scoped_emp(db, emp_id, user, "personnel.request")
    if body.leave_type not in LEAVE_TYPES:
        raise HTTPException(400, f"未知请假类型 {body.leave_type}")
    if body.end_date < body.start_date:
        raise HTTPException(400, "结束日期早于开始日期")
    if body.status not in PENDING_APPROVAL_STATUSES:
        raise HTTPException(400, "状态无效")
    overlap = db.scalar(select(LeaveRecord.id).where(
        LeaveRecord.employee_id == emp_id, LeaveRecord.status != "rejected",
        LeaveRecord.start_date <= body.end_date, LeaveRecord.end_date >= body.start_date))
    if overlap:
        raise HTTPException(409, "与已有请假时间重叠")
    pending_leaves = db.scalars(select(PersonnelApproval).where(
        PersonnelApproval.employee_id == emp_id,
        PersonnelApproval.approval_type == "leave",
        PersonnelApproval.status.in_(PENDING_APPROVAL_STATUSES),
    )).all()
    for pending in pending_leaves:
        pending_payload = _approval_payload(pending)
        try:
            pending_start = date.fromisoformat(pending_payload["start_date"])
            pending_end = date.fromisoformat(pending_payload["end_date"])
        except (KeyError, TypeError, ValueError):
            continue
        if pending_start <= body.end_date and pending_end >= body.start_date:
            raise HTTPException(409, "与待审批请假申请时间重叠")
    payload = body.model_dump(mode="json")
    payload.pop("status", None)
    active = _active_contract(db, emp.id)
    workdays_per_week = int(active.workdays_per_week or 5) if active else 5
    payload["days"] = body.days if body.days is not None else _workdays(body.start_date, body.end_date, workdays_per_week)
    approval = _request_approval(db, emp, "leave", payload, user)
    db.commit()
    return {"ok": True, "approval_id": approval.id, "status": approval.status}


class LeaveStatusIn(BaseModel):
    status: str


@router.put("/leaves/{leave_id}")
def update_leave(leave_id: int, body: LeaveStatusIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    raise HTTPException(410, "请通过审批中心处理请假申请")


class WarningIn(BaseModel):
    incident_date: date
    reason: str
    description: Optional[str] = None


@router.post("/employees/{emp_id}/warnings", status_code=201)
def create_warning(emp_id: int, body: WarningIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _hr(user)
    require_permission(user, "employees.write")
    emp = _scoped_emp(db, emp_id, user, "employees.write")
    prior = db.scalar(select(func.count(EmployeeEvent.id)).where(EmployeeEvent.employee_id == emp_id,
                                                                 EmployeeEvent.event_type == "warning")) or 0
    ev = _event(db, emp, "warning", f"Abmahnung #{prior + 1}：{body.reason[:80]}", user, event_date=body.incident_date,
                details={**body.model_dump(), "count": prior + 1})
    db.commit()
    return {"ok": True, "event_id": ev.id, "warning_count": prior + 1}


class TerminateIn(BaseModel):
    last_day: date
    termination_type: str
    notice_date: Optional[date] = None
    reason: Optional[str] = None
    deactivate_login: bool = True


@router.post("/employees/{emp_id}/terminate", status_code=201)
def terminate(emp_id: int, body: TerminateIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    emp = _scoped_emp(db, emp_id, user, "personnel.request")
    if body.termination_type not in TERMINATION_TYPES:
        raise HTTPException(400, f"未知离职类型 {body.termination_type}")
    approval = _request_approval(db, emp, "termination", body.model_dump(mode="json"), user)
    db.commit()
    return {"ok": True, "approval_id": approval.id, "status": approval.status}


class ApprovalDecisionIn(BaseModel):
    status: str
    note: Optional[str] = None
    # Salary approvals only: the reviewer may fix a different effective date than requested.
    effective_date: Optional[date] = None


@router.get("/approvals")
def list_approvals(status: Optional[str] = Query(None), employee_id: Optional[int] = Query(None),
                   user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    allowed_types = _decidable_types(user)   # 0.15: outside HR no terminations / pay changes to decide (own requests stay)
    stmt = scoped_employees(select(PersonnelApproval, Employee).join(Employee, Employee.id == PersonnelApproval.employee_id), user)
    if allowed_types:
        stmt = stmt.where(or_(PersonnelApproval.approval_type.in_(allowed_types), PersonnelApproval.requested_by == _actor(user)))
    else:
        require_permission(user, "personnel.request")
        stmt = stmt.where(PersonnelApproval.requested_by == _actor(user))
    if status:
        stmt = stmt.where(_approval_status_filter(status))
    if employee_id:
        stmt = stmt.where(PersonnelApproval.employee_id == employee_id)
    rows = db.execute(stmt.order_by(PersonnelApproval.requested_at.desc())).all()
    attachments = _approval_documents(db, [approval.id for approval, _ in rows])
    return [_approval_dict(approval, employee, attachments=attachments.get(approval.id), viewer=user) for approval, employee in rows]


@router.get("/approvals/{approval_id}")
def get_approval(approval_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = _scoped_approval_row(db, approval_id, user)
    if row is None:
        raise HTTPException(404, "审批不存在")
    approval, employee = row
    _require_approval_view(user, approval)
    audits = db.scalars(
        select(PersonnelApprovalAudit)
        .where(PersonnelApprovalAudit.approval_id == approval.id)
        .order_by(PersonnelApprovalAudit.created_at, PersonnelApprovalAudit.id)
    ).all()
    return _approval_dict(
        approval,
        employee,
        attachments=_approval_documents(db, [approval.id]).get(approval.id),
        audits=audits,
        viewer=user,
    )


@router.post("/approvals/{approval_id}/attachments", status_code=201)
async def upload_approval_attachment(
    approval_id: int,
    file: UploadFile = File(...),
    category: Optional[str] = Form(None),
    title: Optional[str] = Form(None),
    notes: Optional[str] = Form(None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_permission(user, "personnel.request")
    row = _scoped_approval_row(db, approval_id, user)
    if row is None:
        raise HTTPException(404, "审批不存在")
    approval, employee = row
    if approval.status not in PENDING_APPROVAL_STATUSES:
        raise HTTPException(409, "只能为待审批申请添加附件")
    if approval.requested_by != _actor(user):
        raise HTTPException(403, "只有申请人可以添加附件")
    document_category = category or approval.approval_type
    if document_category not in DOC_CATEGORIES:
        raise HTTPException(400, f"未知文件类别 {document_category}")
    blob = await store_upload(db, file, _actor(user))
    document = EmployeeDocument(
        employee_id=employee.id,
        approval_id=approval.id,
        category=document_category,
        title=(title or blob.filename)[:200],
        file_id=blob.id,
        source="upload",
        event_id=approval.request_event_id,
        notes=notes,
        uploaded_by=_actor(user),
    )
    db.add(document)
    db.flush()
    _approval_audit(db, approval, "attachment_added", user, document.title)
    db.commit()
    return _doc_dict(document, blob)


@router.get("/approvals/{approval_id}/attachments/{doc_id}/file")
def download_approval_attachment(
    approval_id: int,
    doc_id: int,
    inline: bool = False,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    row = _scoped_approval_row(db, approval_id, user)
    if row is None:
        raise HTTPException(404, "审批不存在")
    approval, _ = row
    _require_approval_view(user, approval)
    if not _is_hr(user) and _is_sick_leave(approval):
        raise HTTPException(404, "文件不存在")   # 0.15: a sick note stays with HR
    document = db.scalar(select(EmployeeDocument).where(
        EmployeeDocument.id == doc_id,
        EmployeeDocument.approval_id == approval.id,
        EmployeeDocument.is_deleted == False,  # noqa: E712
    ))
    if document is None:
        raise HTTPException(404, "文件不存在")
    return file_response(db.get(FileBlob, document.file_id), inline=inline)


def _apply_salary(db: Session, approval: PersonnelApproval, emp: Employee, user: User) -> EmployeeEvent:
    p = _approval_payload(approval)
    old, new = emp.hourly_rate, float(p["new_rate"])
    effective_date = date.fromisoformat(p["effective_date"])
    emp.hourly_rate = new
    active = _active_contract(db, emp.id)
    if active:
        active.hourly_rate = new
        active.change_summary = ((active.change_summary + "；") if active.change_summary else "") + f"调薪审批 {effective_date.isoformat()}"
    old_rows = db.scalars(select(EmployeeCompensation).where(
        EmployeeCompensation.employee_id == emp.id,
        EmployeeCompensation.status == "active",
    )).all()
    for old_row in old_rows:
        old_row.status = "ended"
        old_row.effective_until = effective_date - timedelta(days=1)
    structure_id = p.get("structure_id")
    structure = db.get(CompensationStructure, int(structure_id)) if structure_id else None
    if structure_id and structure is None:
        raise HTTPException(409, "薪酬结构已不存在，不能执行调薪")
    if structure and structure.grade_code:
        emp.grade = structure.grade_code
    db.add(EmployeeCompensation(
        employee_id=emp.id,
        structure_id=structure.id if structure else None,
        approval_id=approval.id,
        grade_code=(structure.grade_code if structure else emp.grade),
        effective_from=effective_date,
        base_hourly_rate=new,
        components_json=(structure.components_json if structure else json.dumps(p.get("structure_components", []), ensure_ascii=False)),
        status="active",
        notes=p.get("reason"),
        created_by=_actor(user),
    ))
    pct = round((new - old) / old * 100, 1) if old else None
    return _event(db, emp, "salary", f"调薪：{old or '—'} → {new} €/h", user,
                  event_date=effective_date, contract_id=active.id if active else None,
                  details={"from": old, "to": new, "percent": pct, "reason": p.get("reason"),
                           "structure_id": structure.id if structure else None,
                           "approval_id": approval.id, "approval_status": "executed"})


def _execute_approval(db: Session, approval: PersonnelApproval, emp: Employee, user: User) -> EmployeeEvent:
    p = _approval_payload(approval)
    if approval.approval_type == "salary":
        effective_date = date.fromisoformat(p["effective_date"])
        if effective_date > business_date():
            # Approved now, applied by the scheduled HR job on the effective date.
            approval.status = "scheduled"
            return _event(db, emp, "salary", f"调薪已批准：{emp.hourly_rate or '—'} → {float(p['new_rate'])} €/h，"
                          f"{effective_date:%Y-%m-%d} 生效", user, event_date=effective_date,
                          details={"to": float(p["new_rate"]), "reason": p.get("reason"), "approval_id": approval.id,
                                   "approval_status": "scheduled"})
        return _apply_salary(db, approval, emp, user)
    if approval.approval_type == "leave":
        start, end = date.fromisoformat(p["start_date"]), date.fromisoformat(p["end_date"])
        overlap = db.scalar(select(LeaveRecord.id).where(LeaveRecord.employee_id == emp.id, LeaveRecord.status != "rejected",
                            LeaveRecord.start_date <= end, LeaveRecord.end_date >= start))
        if overlap:
            raise HTTPException(409, "与已有请假时间重叠")
        leave = LeaveRecord(employee_id=emp.id, leave_type=p["leave_type"], start_date=start, end_date=end, days=float(p["days"]),
                            status="approved", notes=p.get("notes"), created_by=approval.requested_by, decided_by=user.display_name,
                            certificate_required=p["leave_type"] in ("krank", "kind_krank") and (end - start).days >= 3)
        db.add(leave); db.flush()
        return _event(db, emp, "leave", f"请假（{p['leave_type']}）{start:%m-%d}—{end:%m-%d}，{float(p['days']):g} 天", user,
                      event_date=start, leave_id=leave.id, details={"status": "approved", "approval_id": approval.id,
                                                                      "approval_status": "executed", "notes": p.get("notes")})
    if approval.approval_type == "termination":
        last_day = date.fromisoformat(p["last_day"])
        # 实施总计划 0.5 (K4): the last day itself is an ordinary working day — only a last day already over ends the
        # employment now (and only when no shift of that day is still open; otherwise the hourly job does it after the
        # clock-out). The end runs through services/terminations.end_employment: login, WMS, badge, placements, aliases.
        from backend.services.terminations import end_employment, termination_due
        # the contracts end on the last day: the days up to it keep their employer and pay basis in every paid month
        # (same check as every other change of contracts; the days after it nobody pays)
        from backend.services.personnel_corrections import snapshot, capture
        prior = snapshot(db, emp)
        with paid_months_unchanged(db, emp):
            emp.leave_date = last_day
            # During the notice period the contract keeps running until the last day; the hourly
            # termination job (services/terminations.py) ends it and the login once the day has passed.
            for contract in db.scalars(select(EmployeeContract).where(EmployeeContract.employee_id == emp.id, EmployeeContract.status == "active")):
                if not contract.end_date or contract.end_date > last_day:
                    contract.end_date = last_day
            if last_day < business_date() and termination_due(db, emp):
                # people-10: the WMS revoke waits for decide_approval's commit and runs in the background
                # (start_pending_wms_revokes), so the request never waits N × 10 s for unreachable WMS
                end_employment(db, emp, deactivate_login=bool(p.get("deactivate_login", True)), actor=_actor(user),
                               commit=False, revoke_wms="after_commit")
        capture(db, emp, "termination", approval.id, prior)
        return _event(db, emp, "termination", f"离职（{p['termination_type']}），最后工作日 {last_day:%Y-%m-%d}", user,
                      event_date=date.fromisoformat(p["notice_date"]) if p.get("notice_date") else business_date(),
                      details={**p, "approval_id": approval.id, "approval_status": "executed"})
    raise HTTPException(400, "未知审批类型")


def _override_salary_effective_date(db: Session, approval: PersonnelApproval, effective_date: date) -> None:
    p = _approval_payload(approval)
    if p.get("effective_date") == effective_date.isoformat():
        return
    floor = _minimum_wage_floor(db, effective_date, approval.employee_id)
    if float(p["new_rate"]) < floor:
        raise HTTPException(400, f"所定生效日期适用的工资底线（法定最低工资；派遣期间含集体合同工资）为 €{floor:.2f}/h")
    if p.get("structure_id"):
        structure = db.get(CompensationStructure, int(p["structure_id"]))
        if structure and (effective_date < structure.effective_from
                          or (structure.effective_until and effective_date > structure.effective_until)):
            raise HTTPException(400, "所定生效日期不在薪酬结构适用期间内")
    p.setdefault("requested_effective_date", p.get("effective_date"))
    p["effective_date"] = effective_date.isoformat()
    approval.payload = json.dumps(p, ensure_ascii=False)


class _SystemActor:
    username = "system"
    display_name = "系统（定时生效）"


def apply_due_salary_changes(db: Session) -> int:
    """Execute approved salary changes whose effective date has arrived (called by the HR scheduled job)."""
    today = business_date()
    done = 0
    for approval in db.scalars(select(PersonnelApproval).where(PersonnelApproval.approval_type == "salary",
                                                                PersonnelApproval.status == "scheduled")).all():
        p = _approval_payload(approval)
        if date.fromisoformat(p["effective_date"]) > today:
            continue
        emp = db.get(Employee, approval.employee_id)
        if emp is None:
            continue
        actor = _SystemActor()
        event = _apply_salary(db, approval, emp, actor)
        approval.event_id = event.id
        approval.status, approval.executed_by, approval.executed_at = "executed", actor.display_name, datetime.utcnow()
        _approval_audit(db, approval, "executed", actor)
        done += 1
    if done:
        db.commit()
    return done


def apply_due_contract_pay(db: Session) -> int:
    """Switch the pay model of contracts signed before they start, on the start date (called by the HR scheduled job):
    a training contract → monthly allowance, the contract after a training → hourly (§ 17 Abs. 1, § 18 Abs. 1 BBiG).
    Idempotent: each contract is switched once (pay_switch_pending is cleared); a contract superseded or over before
    its turn only loses the flag."""
    today = business_date()
    rows = db.scalars(select(EmployeeContract).where(
        EmployeeContract.pay_switch_pending == True,  # noqa: E712
        EmployeeContract.status.in_(("active", "ended")), EmployeeContract.start_date <= today,
    ).order_by(EmployeeContract.start_date, EmployeeContract.id)).all()
    done = 0
    for c in rows:
        c.pay_switch_pending = False
        emp = db.get(Employee, c.employee_id)
        if emp is None or (c.end_date is not None and c.end_date < today):
            continue
        before = f"{emp.pay_type or 'hourly'} {emp.monthly_salary or emp.hourly_rate or '—'}"
        # back to hourly only when this contract follows a training (a fixed-salary employee's ordinary follow-up
        # contract keeps the salary pay model; it only brings its hourly rate)
        prev = _contract_in_force(db, emp.id, c.start_date - timedelta(days=1), {c.id})
        from_training = c.contract_type != "ausbildung" and prev is not None and prev.contract_type == "ausbildung"
        _apply_contract_pay(emp, c, from_training, today)
        after = (f"每月培训津贴 {emp.monthly_salary} €" if c.contract_type == "ausbildung" else
                 f"按小时计薪 {emp.hourly_rate} €/h" if emp.pay_type != "salary" else f"固定月薪 {emp.monthly_salary} €")
        _event(db, emp, "salary", f"合同 {c.contract_no} 开始，薪资方式自动生效：{after}", _SystemActor(),
               event_date=c.start_date, contract_id=c.id, details={"before": before, "after": after, "contract": c.contract_no})
        done += 1
    if rows:
        db.commit()
    return done


def apply_due_employers(db: Session) -> int:
    """Employee.entity_id caches the employer of the contract in force today (called by the HR scheduled job, run at startup
    and hourly): on the first day of a contract with another employer — a new employment relationship signed ahead — the
    employee's company switches to it. Idempotent: only employees whose contract today names another employer than the
    cached one. Payroll never reads the cache for a day with a contract (contract_coverage.employer_on)."""
    from backend.services.contract_coverage import contract_on, coverage
    today = business_date()
    ids = set(db.scalars(select(EmployeeContract.employee_id).where(
        EmployeeContract.employer_entity_id.is_not(None), EmployeeContract.status.in_(("active", "amended", "ended")),
        EmployeeContract.start_date <= today,
        or_(EmployeeContract.end_date.is_(None), EmployeeContract.end_date >= today))).all())
    if not ids:
        return 0
    covers = coverage(db, ids, today, today)
    done = 0
    for emp in db.scalars(select(Employee).where(Employee.id.in_(ids)).order_by(Employee.id)).all():
        c = contract_on([x for x in covers if x.contract.employee_id == emp.id], today)
        if c is None or not c.employer_entity_id or c.employer_entity_id == emp.entity_id:
            continue
        before = emp.entity_id
        emp.entity_id = c.employer_entity_id
        _event(db, emp, "contract", f"合同 {c.contract_no} 开始：雇主公司 {_employer_label(db, before)} → {_employer_label(db, c.employer_entity_id)}",
               _SystemActor(), event_date=c.start_date, contract_id=c.id,
               details={"from_entity_id": before, "to_entity_id": c.employer_entity_id, "contract": c.contract_no})
        done += 1
    if done:
        db.commit()
    return done


@router.post("/approvals/{approval_id}/decision")
def decide_approval(approval_id: int, body: ApprovalDecisionIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = _scoped_approval_row(db, approval_id, user)
    if row is None:
        raise HTTPException(404, "审批不存在")
    approval, emp = row
    require_approval_permission(user, approval.approval_type)
    _require_decision_right(user, approval)   # 0.15: managers decide ordinary leave only
    if approval.approval_type == "termination":
        db.flush()
        db.refresh(emp, with_for_update=True)
        db.refresh(approval, with_for_update=True)
    # A salary change approved for a future date can still be withdrawn until it takes effect.
    revoking_scheduled = approval.status == "scheduled" and body.status == "rejected"
    if approval.status not in PENDING_APPROVAL_STATUSES and not revoking_scheduled:
        raise HTTPException(409, "该申请已处理")
    if approval.requested_by == _actor(user):
        raise HTTPException(403, "申请人不能审批自己的申请")
    if body.status not in {"approved", "rejected"}:
        raise HTTPException(400, "状态只能是 approved 或 rejected")
    if body.status == "rejected" and not (body.note or "").strip():
        raise HTTPException(400, "驳回时必须填写审批意见")
    now = datetime.utcnow()
    approval.decided_by, approval.decided_at, approval.decision_note = _actor(user), now, body.note
    if body.status == "approved":
        if body.effective_date and approval.approval_type == "salary":
            _override_salary_effective_date(db, approval, body.effective_date)
        approval.status, approval.approved_by, approval.approved_at = "approved", _actor(user), now
        _approval_audit(db, approval, "approved", user, body.note)
        event = _execute_approval(db, approval, emp, user)
        approval.event_id = event.id
        if approval.status == "scheduled":
            _approval_audit(db, approval, "scheduled", user, f"生效日期 {_approval_payload(approval)['effective_date']}")
        else:
            approval.status, approval.executed_by, approval.executed_at = "executed", _actor(user), datetime.utcnow()
            _approval_audit(db, approval, "executed", user)
    else:
        approval.status = "rejected"
        event = _event(
            db,
            emp,
            approval.approval_type,
            f"{APPROVAL_LABELS[approval.approval_type]}申请被驳回",
            user,
            details={"approval_id": approval.id, "approval_status": "rejected", "note": body.note},
        )
        approval.event_id = event.id
        _approval_audit(db, approval, "rejected", user, body.note)
    db.commit()
    from backend.services.terminations import start_pending_wms_revokes
    start_pending_wms_revokes(db)   # a termination ended now: WMS revoke after the commit, in the background
    return _approval_dict(approval, emp, attachments=_approval_documents(db, [approval.id]).get(approval.id), viewer=user)


class NoteIn(BaseModel):
    title: str
    text: Optional[str] = None
    event_date: Optional[date] = None


@router.post("/employees/{emp_id}/notes", status_code=201)
def add_note(emp_id: int, body: NoteIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _hr(user)
    require_permission(user, "employees.write")
    ev = _event(db, _scoped_emp(db, emp_id, user, "employees.write"), "note", body.title, user, event_date=body.event_date, details={"text": body.text})
    db.commit()
    return {"ok": True, "event_id": ev.id}


# ═════════════════════════════════════════════════════════════════════
#  文书模板
# ═════════════════════════════════════════════════════════════════════
class TemplateIn(BaseModel):
    code: str
    name: str
    category: str = "other"
    language: str = "de"
    description: Optional[str] = None
    body: str
    is_active: bool = True


class TemplateUpdate(BaseModel):
    name: Optional[str] = None
    category: Optional[str] = None
    language: Optional[str] = None
    description: Optional[str] = None
    body: Optional[str] = None
    is_active: Optional[bool] = None


def _tpl_dict(t: DocTemplate) -> dict:
    return {**_row(t), "fields": fields_of(t.body)}


@router.get("/templates")
def list_templates(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _hr(user)
    return [_tpl_dict(t) for t in db.scalars(select(DocTemplate).order_by(DocTemplate.category, DocTemplate.name)).all()]


@router.post("/templates", status_code=201)
def create_template(body: TemplateIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _hr(user)
    require_permission(user, "employees.write")
    if body.category not in TEMPLATE_CATEGORIES:
        raise HTTPException(400, "未知模板类别")
    code = body.code.strip().upper()
    if db.scalar(select(DocTemplate).where(DocTemplate.code == code)):
        raise HTTPException(409, f"模板代码已存在：{code}")
    t = DocTemplate(**{**body.model_dump(), "code": code}, updated_by=user.display_name)
    db.add(t)
    db.commit()
    return _tpl_dict(t)


@router.put("/templates/{tpl_id}")
def update_template(tpl_id: int, body: TemplateUpdate, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _hr(user)
    require_permission(user, "employees.write")
    t = db.get(DocTemplate, tpl_id)
    if t is None:
        raise HTTPException(404, "模板不存在")
    data = body.model_dump(exclude_unset=True)
    if "category" in data and data["category"] not in TEMPLATE_CATEGORIES:
        raise HTTPException(400, "未知模板类别")
    if "body" in data and data["body"] != t.body:
        t.version = (t.version or 1) + 1
    for k, v in data.items():
        setattr(t, k, v)
    t.updated_by = user.display_name
    db.commit()
    return _tpl_dict(t)


def _employee_email(db: Session, emp: Employee) -> Optional[str]:
    """E-mail from the employee record, else from the linked login account."""
    if emp.email:
        return emp.email
    if emp.user_id:
        u = db.get(User, emp.user_id)
        return u.email if u is not None else None
    return None


class RenderIn(BaseModel):
    employee_id: int
    contract_id: Optional[int] = None
    values: dict = {}
    mode: str = "preview"  # preview / docx / pdf (download) / save / save_pdf (store into the employee's documents)
    title: Optional[str] = None
    event_id: Optional[int] = None


# Letters that never go into the general personnel file (health data belong in a BEM file of its own, § 167 Abs. 2 SGB IX).
NOT_FILED = {"BEM_EINLADUNG": "这封信只下载寄给本人，不存进人事档案：回执和谈话内容涉及健康信息，要单独放 BEM 档案，只有负责 BEM 的人能看。"
                              "寄出后，在智能体「长病假后的重返岗位谈话」那件事里登记「已发出邀请」"}


def _vacation_values(db: Session, user: User, emp: Employee, values: dict) -> list[str]:
    """Fill the numbers of URLAUBSHINWEIS from the vacation account of the year (what HR typed wins); returns what to check."""
    from backend.routers.hr_management import vacation_balances
    values.setdefault("urlaubsjahr", str(business_date().year))
    year = values["urlaubsjahr"].strip()
    if not (year.isdigit() and 2000 <= int(year) <= 2100):
        return ["年份要写四位数字，例如 2027"]
    account = vacation_balances(year=int(year), employee_id=emp.id, user=user, db=db)
    row = account[0] if account else None
    if row is None or row["entitlement"] is None:
        return ["没有生效的劳动合同，系统算不出年假天数：请自己填，发出前核对"]

    def german(n: float) -> str:
        return f"{round(n, 2):g}".replace(".", ",")

    def number(key: str) -> Optional[float]:
        try:
            return float(values[key].replace(",", "."))
        except ValueError:
            return None

    out, adjusted = [], row["adjustments"]
    values.setdefault("urlaub_anspruch", german(row["entitlement"] + min(adjusted, 0)))
    values.setdefault("urlaub_uebertrag", german(max(adjusted, 0)))
    values.setdefault("urlaub_genommen", german(row["used"]))
    parts = [number(k) for k in ("urlaub_anspruch", "urlaub_uebertrag", "urlaub_genommen")]
    if None in parts:
        out.append("天数只能写数字，例如 24 或 4,5")
    else:
        values.setdefault("urlaub_offen", german(parts[0] + parts[1] - parts[2]))
    if adjusted:
        out.append(f"年假账户今年有手工调整 {adjusted:+g} 天：" + ("系统先算作「从上年结转」，" if adjusted > 0 else "系统已从今年的天数里减掉，") + "发出前请核对")
    if row["pending"]:
        out.append(f"还有 {row['pending']:g} 天年假申请没批，没有算进「已休或已批」")
    if emp.severe_disability:
        out.append("本人登记为重度残疾：每年另有 5 天附加假（§ 208 SGB IX），请确认天数里已经包括")
    return out


@router.post("/templates/{tpl_id}/render")
def render_template(tpl_id: int, body: RenderIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """按模板为员工生成文书：preview 返回 HTML；docx / pdf 直接下载；save / save_pdf 生成 DOCX / PDF 存入员工档案。"""
    _hr(user)
    t = db.get(DocTemplate, tpl_id)
    if t is None:
        raise HTTPException(404, "模板不存在")
    emp = _scoped_emp(db, body.employee_id, user)
    contract = db.get(EmployeeContract, body.contract_id) if body.contract_id else (
        _active_contract(db, emp.id) or db.scalar(  # 离职员工：用最近一份合同
            select(EmployeeContract).where(EmployeeContract.employee_id == emp.id)
            .order_by(EmployeeContract.start_date.desc(), EmployeeContract.id.desc())))
    if contract is not None and contract.employee_id != emp.id:
        raise HTTPException(400, "合同不属于该员工")
    # company data of the employer that is party to the contract (falls back to the employee's employer / global settings)
    from backend.services.group import company_for
    settings = company_for(db, (contract.employer_entity_id if contract is not None else None) or emp.entity_id)
    ctx = build_context(emp, contract, settings)
    values = {k: str(v) for k, v in (body.values or {}).items() if v not in (None, "")}
    warnings: list[str] = []
    if t.code == "EINSATZ_KURZFRISTIG":
        from backend.services import short_term
        von, bis = short_term.parse_day(values.get("einsatz_von", "")), short_term.parse_day(values.get("einsatz_bis", ""))
        if von and bis:
            st = short_term.assignment_check(db, emp, von, bis)
            values.setdefault("tage_bisher", str(st["total"]))
            warnings += st["warnings"]
            if st["total"] > short_term.LIMIT_DAYS:
                msg = (f"加上这次（{st['planned']} 个工作日）今年短期用工共 {st['total']} 天，超过 {short_term.LIMIT_DAYS} 天上限："
                       "不能再签单次用工合同，请改用其他合同。")
                if body.mode != "preview":
                    raise HTTPException(400, msg)
                warnings.insert(0, msg)
        else:
            warnings.append("填好第一个和最后一个用工日后，系统自动计算今年累计天数")
    elif t.code == "URLAUBSHINWEIS":
        warnings += _vacation_values(db, user, emp, values)
    elif t.code == "AUSWEISHINWEIS":
        values.setdefault("branche", "Speditions-, Transport- und damit verbundenes Logistikgewerbe (§ 2a Abs. 1 Nr. 4 SchwarzArbG)")
    not_filed = NOT_FILED.get(t.code)
    if not_filed:
        warnings.append(not_filed)
        if body.mode in ("save", "save_pdf"):
            raise HTTPException(400, not_filed)
    text, missing = fill(t.body, ctx, values)
    title = (body.title or f"{t.name.split('（')[0]} – {emp.name}")[:200]
    if body.mode == "preview":
        return {"html": to_html(text), "missing": missing, "title": title, "warnings": warnings, "can_file": not not_filed,
                "fields": [{**f, "value": values.get(f["key"]) or ctx.get(f["key"], "")} for f in fields_of(t.body)]}
    if body.mode not in ("docx", "pdf", "save", "save_pdf"):
        raise HTTPException(400, "mode 只能是 preview / docx / pdf / save / save_pdf")
    as_pdf = body.mode in ("pdf", "save_pdf")
    if as_pdf:
        data = to_pdf(text, title, letterhead={"name": settings.get("company_name"), "address": settings.get("company_address"),
                                               "register": settings.get("company_register")})
        mime = "application/pdf"
    else:
        data, mime = to_docx(text, title), DOCX_MIME
    fname = f"{t.code}_{emp.emp_no}_{business_date():%Y%m%d}.{'pdf' if as_pdf else 'docx'}"
    if body.mode in ("docx", "pdf"):
        return Response(content=data, media_type=mime,
                        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}",
                                 "Cache-Control": "private, no-store"})
    require_permission(user, "employees.write")
    if missing:
        raise HTTPException(400, f"还有未填写的字段：{', '.join(missing)}")
    blob = store_bytes(db, data, fname, None, user.display_name)
    category = t.category if t.category in DOC_CATEGORIES else "other"
    event_id = body.event_id
    if event_id:
        ev = db.get(EmployeeEvent, event_id)
        if ev is None or ev.employee_id != emp.id:
            raise HTTPException(400, "关联的事件不属于该员工")
    doc = EmployeeDocument(employee_id=emp.id, category=category, title=title, file_id=blob.id, source="generated",
                           template_id=t.id, event_id=event_id, uploaded_by=user.display_name,
                           notes=f"模板 {t.code} v{t.version}")
    db.add(doc)
    db.flush()
    if not event_id:
        _event(db, emp, "document", f"生成文书：{title}", user, details={"template": t.code, "version": t.version, "document_id": doc.id})
    db.commit()
    out = _doc_dict(doc, blob)
    if body.mode == "save_pdf":  # one-click flows need the document ref + where to send it
        out.update({"document_id": doc.id, "filename": blob.filename, "title": title, "employee_email": _employee_email(db, emp),
                    "employee_name": emp.name, "employee_address": emp.address})
    return out


# ═════════════════════════════════════════════════════════════════════
#  SOP 学习资料
# ═════════════════════════════════════════════════════════════════════
def _sop_reader(user: User) -> None:
    if user.role == "client":
        raise HTTPException(403, "Forbidden")


def _sop_body(s: SopDocument) -> dict:
    try:
        body = json.loads(s.content or "")
        return body if isinstance(body, dict) and body.get("format") == "shenyisop-v1" else {}
    except (TypeError, json.JSONDecodeError):
        return {}


def _freight_visible(db, user, rev):
    from backend.routers.freight_training import visible
    return visible(db, user, rev)


def _sop_visible_to(s: SopDocument, user: User) -> bool:
    body = _sop_body(s)
    # Legacy SOPs had no audience field and remain visible to all internal users.
    # SOP editors can review all documents so they can maintain assignments.
    if not body or user.role in SOP_EDIT_ROLES:
        return True
    roles = body.get("audience_roles")
    return isinstance(roles, list) and user.role in roles


def _sop_published(db: Session, s: SopDocument, rev) -> dict:
    """What readers see: the current published revision (P0-5), never the working copy."""
    from types import SimpleNamespace
    from backend.services.sop_revisions import revision_media
    body = _sop_body(SimpleNamespace(content=rev.content))
    media = [{**m, "sop_id": s.id, "file": blob_meta(db.get(FileBlob, m.get("file_id"))) if m.get("file_id") else None}
             for m in revision_media(rev)]
    return {"title": rev.title, "category": rev.category, "language": rev.language, "warehouse_code": rev.warehouse_code,
            "description": rev.description, "content": rev.content, "file_id": rev.file_id, "version": rev.version_label,
            "code": rev.sop_code, "file": blob_meta(db.get(FileBlob, rev.file_id)) if rev.file_id else None, "media": media,
            "audience_roles": body.get("audience_roles", []), "steps": body.get("steps", []),
            "flowchart": body.get("flowchart", []), "intro": body.get("intro", ""), "handbook": body.get("handbook")}


def _sop_draft(db: Session, s: SopDocument) -> dict:
    body = _sop_body(s)
    media = [{**_row(item), "file": blob_meta(db.get(FileBlob, item.file_id))}
             for item in db.scalars(select(SopMedia).where(SopMedia.sop_id == s.id).order_by(SopMedia.created_at)).all()]
    return {"title": s.title, "category": s.category, "language": s.language, "warehouse_code": s.warehouse_code,
            "description": s.description, "content": s.content, "file_id": s.file_id, "code": s.code, "required": s.required,
            "is_active": s.is_active, "file": blob_meta(db.get(FileBlob, s.file_id)) if s.file_id else None, "media": media,
            "audience_roles": body.get("audience_roles", []), "steps": body.get("steps", []),
            "flowchart": body.get("flowchart", []), "intro": body.get("intro", ""), "handbook": body.get("handbook")}


@router.get("/sop")
def list_sop(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """SOPs as published (current immutable revision). Editors also get the working copy (draft), whether it has
    unpublished changes, the revision count and how many people acknowledged the revision that counts."""
    from types import SimpleNamespace
    from backend.services import sop_revisions as sr
    _sop_reader(user)
    if sr.backfill_legacy(db):
        db.commit()
    editor = user.role in SOP_EDIT_ROLES
    stmt = select(SopDocument).order_by(SopDocument.required.desc(), SopDocument.category, SopDocument.title)
    if not editor:
        stmt = stmt.where(SopDocument.is_active == True)  # noqa: E712
    me = db.scalar(select(Employee).where(Employee.user_id == user.id))
    rows, unpublished = [], []
    for s in db.scalars(stmt).all():
        rev = sr.current_revision(db, s.id)
        if rev is None and editor:
            unpublished.append(s)   # a seeded template (never published): only editors see it, to review and publish
            continue
        if rev is None or not _freight_visible(db, user, rev) or not _sop_visible_to(SimpleNamespace(content=rev.content), user):
            continue
        rows.append((s, rev))
    counts = sr.ack_counts(db, [s.id for s, _ in rows]) if editor else {}
    out = []
    for s, rev in rows:
        base = sr.ack_baseline(db, s.id)
        item = {**_row(s), **_sop_published(db, s, rev), "revision": sr.revision_dict(rev),
                "ack_revision_no": base.revision_no if base else rev.revision_no,
                "acked": sr.has_acknowledged(db, s.id, me, user.id),
                "ack_count": counts.get(s.id, 0) if editor else None}
        if editor:
            item.update({"draft": _sop_draft(db, s), "draft_dirty": sr.draft_hash(db, s) != rev.content_sha256,
                         "revision_count": rev.revision_no, "binding_count": sr.binding_count(db, s.id)})
        out.append(item)
    for s in unpublished:
        draft = _sop_draft(db, s)
        out.append({**_row(s), **draft, "version": "—", "revision": None, "unpublished": True, "template": sr.is_template(s),
                    "ack_revision_no": None, "acked": False, "ack_count": 0, "draft": draft, "draft_dirty": True,
                    "revision_count": 0, "binding_count": sr.binding_count(db, s.id)})
    return out


async def _sop_save(db: Session, user: User, s: SopDocument, title, category, language, warehouse_code, description,
                    content, version, required, file: Optional[UploadFile]) -> None:
    if category not in SOP_CATEGORIES:
        raise HTTPException(400, "未知 SOP 类别")
    s.title, s.category, s.language = title.strip()[:200], category, language
    s.warehouse_code = (warehouse_code or "").strip().upper() or None
    s.description, s.content, s.version, s.required = description, content, (version or "1.0")[:20], required
    if file is not None and file.filename:
        s.file_id = (await store_upload(db, file, user.display_name)).id
    body = _sop_body(s)
    if body:
        roles = body.get("audience_roles")
        steps = body.get("steps")
        if not isinstance(roles, list) or not roles or any(not isinstance(role, str) or role not in SOP_TARGET_ROLES for role in roles):
            raise HTTPException(400, "请选择至少一个有效适用岗位")
        if not isinstance(steps, list) or not steps or len(steps) > 100:
            raise HTTPException(400, "SOP 需要 1 至 100 个操作步骤")
        for item in steps:
            if not isinstance(item, dict) or not str(item.get("title", "")).strip() or not str(item.get("instruction", "")).strip():
                raise HTTPException(400, "每个步骤都必须填写名称和具体操作")
        nodes = body.get("flowchart", [])
        if not isinstance(nodes, list) or len(nodes) > 100:
            raise HTTPException(400, "流程图节点不能超过 100 个")
        for node in nodes:
            if not isinstance(node, dict) or node.get("type") not in {"start", "action", "decision", "end"} or not str(node.get("label", "")).strip():
                raise HTTPException(400, "流程图节点类型和名称无效")
        if body.get("handbook") is not None:   # 教材格式 (backend/seed/handbook_sops.py): rendered blocks beside the steps
            from backend.seed.handbook_sops import validate_handbook
            problem = validate_handbook(body["handbook"])
            if problem:
                raise HTTPException(400, problem)
    if not s.file_id and not (s.content or "").strip():
        raise HTTPException(400, "请填写 SOP 正文")


@router.post("/sop", status_code=201)
async def create_sop(
    title: str = Form(...), category: str = Form("process"), language: str = Form("zh"),
    warehouse_code: Optional[str] = Form(None), description: Optional[str] = Form(None),
    content: Optional[str] = Form(None), version: str = Form("1.0"), required: bool = Form(False),
    file: Optional[UploadFile] = File(None), code: Optional[str] = Form(None),
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    if user.role not in SOP_EDIT_ROLES:
        raise HTTPException(403, "Forbidden")
    from backend.services import sop_revisions as sr
    s = SopDocument(created_by=user.display_name)
    await _sop_save(db, user, s, title, category, language, warehouse_code, description, content, version, required, file)
    db.add(s)
    db.flush()
    s.code = _sop_code_checked(db, s, code)
    # a new SOP is published right away as revision 1 (the free-text version field is no longer used: numbers count up)
    rev = sr.publish(db, s, user.display_name, "major", "首次发布")
    db.commit()
    return {**_row(s), "revision": sr.revision_dict(rev)}


def _sop_code_checked(db: Session, s: SopDocument, code: Optional[str]) -> Optional[str]:
    """Optional short code (A–Z, 0–9, - _; 2–40), unique across SOPs; None keeps the automatic SOP-<id>."""
    import re
    value = (code or "").strip().upper()
    if not value:
        return None
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9_-]{1,39}", value):
        raise HTTPException(400, "SOP 代码只能用字母、数字、- 和 _（2–40 位），例如 SOP-RET-01")
    clash = db.scalar(select(SopDocument.id).where(func.upper(SopDocument.code) == value, SopDocument.id != s.id))
    if clash or (value.startswith("SOP-") and value[4:].isdigit() and int(value[4:]) != s.id):
        raise HTTPException(409, f"SOP 代码 {value} 已被别的 SOP 使用")
    return value


@router.put("/sop/{sop_id}")
async def update_sop(
    sop_id: int,
    title: str = Form(...), category: str = Form("process"), language: str = Form("zh"),
    warehouse_code: Optional[str] = Form(None), description: Optional[str] = Form(None),
    content: Optional[str] = Form(None), version: str = Form("1.0"), required: bool = Form(False),
    is_active: bool = Form(True), file: Optional[UploadFile] = File(None), code: Optional[str] = Form(None),
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    """Edits the working copy (草稿) only: published revisions never change (P0-5). Readers, acknowledgements and the
    dispatch gate keep using the current revision until POST /sop/{id}/publish makes the draft the next revision.
    Active / required take effect at once (they are not part of the content)."""
    if user.role not in SOP_EDIT_ROLES:
        raise HTTPException(403, "Forbidden")
    from backend.services import sop_revisions as sr
    s = db.get(SopDocument, sop_id)
    if s is None:
        raise HTTPException(404, "SOP 不存在")
    sr.backfill_legacy(db, [s.id])   # a SOP from before revisions keeps what readers saw as revision 1
    label = s.version
    await _sop_save(db, user, s, title, category, language, warehouse_code, description, content, version, required, file)
    s.version = label                # the version label belongs to the published revision, not to the draft
    s.code = _sop_code_checked(db, s, code) if code is not None else s.code
    s.is_active = is_active
    db.flush()
    rev = sr.current_revision(db, s.id)
    dirty = rev is None or sr.draft_hash(db, s) != rev.content_sha256
    db.commit()
    return {**_row(s), "revision": sr.revision_dict(rev), "draft_dirty": dirty,
            "message": "草稿已保存。点「发布新版本」后员工才能看到，并按改版类别决定是否需要重新确认" if dirty else "已保存（内容和当前版本一样）"}


@router.get("/sop/{sop_id}/file")
def sop_file(sop_id: int, inline: bool = False, draft: bool = False, revision_id: Optional[int] = None,
             user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The attachment of the current published revision; editors may also open the draft's (draft=1) or an older
    revision's (revision_id)."""
    from types import SimpleNamespace
    from backend.models.qualification import SopRevision
    from backend.services import sop_revisions as sr
    _sop_reader(user)
    s = db.get(SopDocument, sop_id)
    editor = user.role in SOP_EDIT_ROLES
    if s is None or (not s.is_active and not editor):
        raise HTTPException(404, "文件不存在")
    if draft and editor:
        file_id = s.file_id
    else:
        rev = db.get(SopRevision, revision_id) if revision_id and editor else sr.current_revision(db, s.id)
        if rev is None and editor:
            file_id = s.file_id   # a SOP not migrated yet: its row is what readers saw
        elif rev is None or rev.sop_id != s.id or not _sop_visible_to(SimpleNamespace(content=rev.content), user):
            raise HTTPException(404, "文件不存在")
        else:
            file_id = rev.file_id
    if not file_id:
        raise HTTPException(404, "文件不存在")
    return file_response(db.get(FileBlob, file_id), inline=inline)


@router.post("/sop/{sop_id}/media", status_code=201)
async def upload_sop_media(
    sop_id: int,
    step_key: Optional[str] = Form(None),
    caption: Optional[str] = Form(None),
    file: UploadFile = File(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role not in SOP_EDIT_ROLES:
        raise HTTPException(403, "Forbidden")
    sop = db.get(SopDocument, sop_id)
    if sop is None:
        raise HTTPException(404, "SOP 不存在")
    if not file.content_type or not file.content_type.startswith("image/"):
        raise HTTPException(400, "这里只能上传图片")
    if step_key:
        keys = {str(step.get("key")) for step in _sop_body(sop).get("steps", []) if isinstance(step, dict)}
        if step_key not in keys:
            raise HTTPException(400, "图片关联的步骤不存在")
    blob = await store_upload(db, file, user.display_name)
    media = SopMedia(sop_id=sop_id, file_id=blob.id, step_key=step_key or None,
                     caption=(caption or "").strip()[:200] or None, uploaded_by=user.display_name)
    db.add(media)
    db.commit()
    return {**_row(media), "file": blob_meta(blob)}


@router.delete("/sop/{sop_id}/media/{media_id}")
def delete_sop_media(
    sop_id: int,
    media_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role not in SOP_EDIT_ROLES:
        raise HTTPException(403, "Forbidden")
    media = db.scalar(select(SopMedia).where(SopMedia.id == media_id, SopMedia.sop_id == sop_id))
    if media is None:
        raise HTTPException(404, "图片不存在")
    db.delete(media)
    db.commit()
    return {"ok": True}


@router.get("/sop/{sop_id}/media/{media_id}")
def get_sop_media(
    sop_id: int,
    media_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    from types import SimpleNamespace
    from backend.services import sop_revisions as sr
    _sop_reader(user)
    sop = db.get(SopDocument, sop_id)
    media = db.scalar(select(SopMedia).where(SopMedia.id == media_id, SopMedia.sop_id == sop_id))
    editor = user.role in SOP_EDIT_ROLES
    if sop is None or not sop.is_active and not editor:
        raise HTTPException(404, "图片不存在")
    file_id = None
    if editor:
        # the draft's image, or one kept in a published revision (deleted from the draft since)
        file_id = media.file_id if media else next((m.get("file_id") for r in sr.revisions(db, sop.id) for m in sr.revision_media(r)
                                                    if m.get("id") == media_id), None)
    else:
        # readers see the images of the current published revision only
        rev = sr.current_revision(db, sop.id)
        if rev is not None and _sop_visible_to(SimpleNamespace(content=rev.content), user):
            file_id = next((m.get("file_id") for m in sr.revision_media(rev) if m.get("id") == media_id), None)
        elif rev is None and media is not None and not sr.is_template(sop) and _sop_visible_to(sop, user):
            file_id = media.file_id   # a SOP not migrated yet (never a seeded template: readers see nothing of it)
    blob = db.get(FileBlob, file_id) if file_id else None
    if blob is None:
        raise HTTPException(404, "图片不存在")
    return file_response(blob, inline=True)


@router.post("/sop/{sop_id}/ack")
def ack_sop(sop_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """确认已学习当前发布的版本（按修订版本记录；大改 / 安全相关的新版本需重新确认，小改不需要）。"""
    from types import SimpleNamespace
    from backend.services import sop_revisions as sr
    from backend.services.qualification import qualification_changed
    _sop_reader(user)
    s = db.get(SopDocument, sop_id)
    if s is None or not s.is_active:
        raise HTTPException(404, "SOP 不存在")
    sr.backfill_legacy(db, [s.id])
    rev = sr.current_revision(db, s.id)
    if rev is None or not _freight_visible(db, user, rev) or not _sop_visible_to(SimpleNamespace(content=rev.content), user):
        raise HTTPException(404, "SOP 不存在")
    # only the account's own employee record (never a name match: that could acknowledge for someone else)
    emp = db.scalar(select(Employee).where(Employee.user_id == user.id))
    _, created = sr.record_ack(db, s, rev, display_name=user.display_name, user_id=user.id, employee=emp, method="self")
    db.commit()
    if created and emp is not None:
        qualification_changed(db, [emp.id])
    return {"ok": True, "revision": sr.revision_dict(rev)}


@router.get("/sop/{sop_id}/acks")
def sop_acks(sop_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Every acknowledgement, newest first, with the revision it was for (revision_no None = an older legacy version)."""
    from backend.models.qualification import SopRevision
    if user.role not in SOP_EDIT_ROLES:
        raise HTTPException(403, "Forbidden")
    numbers = {r.id: r.revision_no for r in db.scalars(select(SopRevision).where(SopRevision.sop_id == sop_id)).all()}
    return [{**_row(a), "revision_no": numbers.get(a.revision_id), "method": a.method or "self",
             "has_evidence": bool(a.evidence_file_id)}
            for a in db.scalars(select(SopAck).where(SopAck.sop_id == sop_id).order_by(SopAck.acked_at.desc())).all()]
