"""Scope-aware management reports, upward notices and worker feedback."""
from __future__ import annotations

from datetime import date, datetime
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.domain import CustomerWarehouseLink, StaffScopeAssignment, WorkPackage
from backend.models.employee import Employee
from backend.models.management_reporting import ManagementReport, ManagementReportRecipient
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.services.access import business_date, effective_warehouse_codes, require_permission


router = APIRouter(prefix="/api/v1/management", tags=["management-reporting"])
MANAGEMENT_ROLES = {"admin", "hr", "fin", "mgr", "wh", "sup", "operations_director", "regional_manager", "warehouse_manager", "team_leader"}
LEADERSHIP_ROLES = {"admin", "ceo", "chair"}
REPORT_ROLES = MANAGEMENT_ROLES | LEADERSHIP_ROLES


class ManagementReportIn(BaseModel):
    report_type: Literal["weekly", "monthly", "ad_hoc", "notice", "feedback"]
    title: str = Field(..., min_length=2, max_length=180)
    content: str = Field(..., min_length=5, max_length=20000)
    recipient_user_ids: list[int] = Field(..., min_length=1, max_length=5000)
    priority: Literal["low", "normal", "high", "urgent"] = "normal"
    scope_label: Optional[str] = Field(None, max_length=120)
    period_start: Optional[date] = None
    period_end: Optional[date] = None


class ManagementReportStatusIn(BaseModel):
    status: Literal["read", "acknowledged", "in_progress", "resolved"]
    response: Optional[str] = Field(None, max_length=2000)


def _actor(user: User) -> str:
    return user.display_name or user.username


def _active_users_by_role(db: Session, roles: set[str], exclude_user_id: int) -> list[User]:
    if not roles:
        return []
    return db.scalars(select(User).where(
        User.is_active.is_(True),
        User.role.in_(roles),
        User.id != exclude_user_id,
    ).order_by(User.display_name, User.id)).all()


def _user_warehouses(db: Session, user: User) -> set[str]:
    if user.role == "worker":
        employee = db.scalar(select(Employee).where(Employee.user_id == user.id))
        return {employee.primary_warehouse.upper()} if employee and employee.primary_warehouse else set()
    if user.role == "sup" and user.bound_supplier_id:
        codes = db.scalars(select(Employee.primary_warehouse).where(
            Employee.supplier_id == user.bound_supplier_id,
            Employee.primary_warehouse.is_not(None),
        ).distinct()).all()
        return {str(code).strip().upper() for code in codes if str(code).strip()}
    visible = effective_warehouse_codes(db, user)
    return {str(code).strip().upper() for code in (visible or set())}


def _scope_assignment_users(
    db: Session,
    *,
    roles: set[str],
    warehouse_codes: set[str],
) -> list[int]:
    if not roles or not warehouse_codes:
        return []
    warehouses = db.scalars(select(Warehouse).where(Warehouse.code.in_(warehouse_codes))).all()
    regions = {row.zone for row in warehouses if row.zone}
    scope_filters = [
        and_(StaffScopeAssignment.scope_type == "warehouse",
             StaffScopeAssignment.warehouse_code.in_(warehouse_codes)),
        and_(StaffScopeAssignment.scope_type == "work_package",
             StaffScopeAssignment.work_package_id.in_(
                 select(WorkPackage.id).where(WorkPackage.warehouse_code.in_(warehouse_codes))
             )),
        and_(StaffScopeAssignment.scope_type == "customer",
             StaffScopeAssignment.region_code.is_(None),
             StaffScopeAssignment.customer_id.in_(
                 select(CustomerWarehouseLink.customer_id).where(CustomerWarehouseLink.warehouse_code.in_(warehouse_codes))
             )),
        # 甲方 ∩ 片区: responsible only for that customer's linked warehouses in the appointment's zone
        and_(StaffScopeAssignment.scope_type == "customer",
             StaffScopeAssignment.region_code.is_not(None),
             select(CustomerWarehouseLink.id)
             .join(Warehouse, Warehouse.code == CustomerWarehouseLink.warehouse_code)
             .where(CustomerWarehouseLink.customer_id == StaffScopeAssignment.customer_id,
                    CustomerWarehouseLink.warehouse_code.in_(warehouse_codes),
                    Warehouse.zone == StaffScopeAssignment.region_code)
             .correlate(StaffScopeAssignment)
             .exists()),
    ]
    if regions:
        scope_filters.append(and_(
            StaffScopeAssignment.scope_type == "region",
            StaffScopeAssignment.region_code.in_(regions),
        ))
    today = business_date()
    stmt = select(StaffScopeAssignment.user_id).where(
        StaffScopeAssignment.staff_role.in_(roles),
        StaffScopeAssignment.status == "active",
        StaffScopeAssignment.effective_from <= today,
        or_(StaffScopeAssignment.effective_until.is_(None), StaffScopeAssignment.effective_until >= today),
        or_(*scope_filters),
    ).distinct()
    return list(db.scalars(stmt).all())


def _bound_to_site(db: Session, roles: set[str], warehouse_codes: set[str]) -> list[User]:
    """Active accounts of these roles whose own warehouse binding is one of the sites."""
    codes = {code.upper() for code in warehouse_codes}
    rows = db.scalars(select(User).where(User.role.in_(roles), User.is_active.is_(True), User.bound_warehouse.is_not(None))).all()
    return [row for row in rows if (row.bound_warehouse or "").strip().upper() in codes]


def _direct_recipients(db: Session, user: User) -> list[tuple[User, str]]:
    recipients: dict[int, tuple[User, str]] = {}
    if user.role == "worker":
        warehouse_codes = _user_warehouses(db, user)
        assigned_ids = _scope_assignment_users(
            db, roles={"team_leader", "warehouse_manager"}, warehouse_codes=warehouse_codes
        )
        assigned = db.scalars(select(User).where(User.id.in_(assigned_ids or [-1]), User.is_active.is_(True))).all()
        for target in assigned:
            recipients[target.id] = (target, "supervisor")
        if not recipients and warehouse_codes:
            # No appointment covers the site: the accounts bound to it (docs/组织任命与现场链条.md: 没有有效任命时用账号绑定).
            # Until 2026-11-20 only the old role wh was looked up here, so on a site run by a 组长 / 驻仓经理 account
            # without appointments the worker's 反馈组长 had nobody to send to.
            for target in _bound_to_site(db, {"team_leader", "warehouse_manager", "wh"}, warehouse_codes):
                recipients[target.id] = (target, "supervisor")
        return list(recipients.values())

    if user.role == "regional_manager":
        targets = _active_users_by_role(db, {"operations_director"}, user.id)
        for target in targets:
            recipients[target.id] = (target, "supervisor")
        return list(recipients.values())

    if user.role in {"wh", "sup", "team_leader", "warehouse_manager"}:
        warehouse_codes = _user_warehouses(db, user)
        target_roles = {"warehouse_manager"} if user.role == "team_leader" else {"regional_manager"}
        assigned_ids = _scope_assignment_users(
            db, roles=target_roles, warehouse_codes=warehouse_codes
        )
        assigned = db.scalars(select(User).where(User.id.in_(assigned_ids or [-1]), User.is_active.is_(True))).all()
        for target in assigned:
            recipients[target.id] = (target, "supervisor")
        if not recipients and warehouse_codes and user.role == "team_leader":
            # the same fallback one step up: the site manager account bound to the leader's site
            for target in _bound_to_site(db, {"warehouse_manager", "wh"}, warehouse_codes):
                recipients[target.id] = (target, "supervisor")
        if not recipients and warehouse_codes:
            zones = db.scalars(select(Warehouse.zone).where(
                Warehouse.code.in_(warehouse_codes), Warehouse.zone.is_not(None)
            ).distinct()).all()
            fallback = db.scalars(select(User).where(
                User.role.in_(("mgr", "regional_manager")), User.is_active.is_(True), User.bound_zone.in_(zones or [""])
            )).all()
            for target in fallback:
                recipients[target.id] = (target, "supervisor")
    return list(recipients.values())


def _recipient_options(db: Session, user: User, report_type: str) -> list[dict]:
    if user.role == "worker":
        if report_type != "feedback":
            return []
        candidates = _direct_recipients(db, user)
    elif user.role in LEADERSHIP_ROLES and report_type == "notice":
        users = db.scalars(select(User).where(
            User.is_active.is_(True), User.id != user.id
        ).order_by(User.role, User.display_name)).all()
        candidates = [(row, "broadcast") for row in users]
    else:
        candidates = _direct_recipients(db, user)
        if report_type != "feedback":
            leadership = _active_users_by_role(db, LEADERSHIP_ROLES, user.id)
            candidates.extend((row, "leadership") for row in leadership)

    unique = {}
    for target, kind in candidates:
        if target.id == user.id:
            continue
        previous = unique.get(target.id)
        if previous is None or (previous[1] != "leadership" and kind == "leadership"):
            unique[target.id] = (target, kind)
    return [
        {"id": row.id, "display_name": row.display_name, "role": row.role, "kind": kind}
        for row, kind in sorted(unique.values(), key=lambda item: (item[1], item[0].display_name or ""))
    ]


def _report_type_allowed(user: User, report_type: str) -> None:
    if user.role == "worker":
        if report_type != "feedback":
            raise HTTPException(403, "员工账号只能提交反馈")
        require_permission(user, "management.report.feedback")
        return
    if user.role not in REPORT_ROLES:
        raise HTTPException(403, "Forbidden")
    if report_type == "feedback":
        raise HTTPException(400, "反馈类型仅供工人账号使用")
    require_permission(user, "management.report.write")


def _report_payload(db: Session, report: ManagementReport, status: Optional[str] = None,
                    recipient_rows: Optional[list[ManagementReportRecipient]] = None,
                    response: Optional[str] = None) -> dict:
    author = db.get(User, report.author_user_id)
    payload = {
        "id": report.id,
        "report_type": report.report_type,
        "title": report.title,
        "content": report.content,
        "priority": report.priority,
        "scope_label": report.scope_label,
        "period_start": report.period_start.isoformat() if report.period_start else None,
        "period_end": report.period_end.isoformat() if report.period_end else None,
        "author_name": report.author_name,
        "author_role": report.author_role,
        "created_at": report.created_at.isoformat() if report.created_at else None,
        "status": status,
        "response": response,
    }
    if recipient_rows is not None:
        ids = [row.user_id for row in recipient_rows]
        users = {row.id: row for row in db.scalars(select(User).where(User.id.in_(ids or [-1]))).all()}
        payload["recipients"] = [{
            "user_id": row.user_id,
            "display_name": users[row.user_id].display_name if row.user_id in users else "已停用账号",
            "role": users[row.user_id].role if row.user_id in users else None,
            "status": row.status,
            "read_at": row.read_at.isoformat() if row.read_at else None,
            "acknowledged_at": row.acknowledged_at.isoformat() if row.acknowledged_at else None,
            "response": row.response,
        } for row in recipient_rows]
    return payload


@router.get("/report-recipients")
def report_recipients(
    report_type: str = Query("weekly"),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _report_type_allowed(user, report_type)
    return _recipient_options(db, user, report_type)


@router.post("/reports", status_code=201)
def create_management_report(
    body: ManagementReportIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _report_type_allowed(user, body.report_type)
    if body.report_type in {"weekly", "monthly"}:
        if not body.period_start or not body.period_end:
            raise HTTPException(400, "周报和月报需要填写统计周期")
        if body.period_end < body.period_start:
            raise HTTPException(400, "统计周期结束日期不能早于开始日期")
    allowed = {row["id"] for row in _recipient_options(db, user, body.report_type)}
    recipient_ids = list(dict.fromkeys(body.recipient_user_ids))
    if not recipient_ids or any(user_id not in allowed for user_id in recipient_ids):
        raise HTTPException(403, "收件人超出当前组织范围")
    scope_label = body.scope_label.strip() if body.scope_label else None
    if user.role == "worker" and body.report_type == "feedback":
        employee = db.scalar(select(Employee).where(Employee.user_id == user.id))
        if employee is None:
            raise HTTPException(409, "工人账号未关联员工档案，无法创建异常工单")
        scope_label = f"工号 {employee.emp_no} · {employee.name} · 仓库 {employee.primary_warehouse or '未分配'}"
    report = ManagementReport(
        author_user_id=user.id,
        author_name=_actor(user),
        author_role=user.role,
        report_type=body.report_type,
        title=body.title.strip(),
        content=body.content.strip(),
        priority=body.priority,
        scope_label=scope_label,
        period_start=body.period_start,
        period_end=body.period_end,
    )
    db.add(report)
    db.flush()
    for recipient_id in recipient_ids:
        db.add(ManagementReportRecipient(report_id=report.id, user_id=recipient_id, status="unread"))
    db.commit()
    db.refresh(report)
    return {"id": report.id, "recipient_count": len(recipient_ids), "created_at": report.created_at.isoformat()}


@router.get("/reports")
def list_management_reports(
    folder: Literal["inbox", "outbox"] = "inbox",
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role == "worker":
        require_permission(user, "management.report.read")
    elif user.role in REPORT_ROLES:
        require_permission(user, "management.report.read")
    else:
        raise HTTPException(403, "Forbidden")

    if folder == "inbox":
        recipient_rows = db.scalars(select(ManagementReportRecipient).where(
            ManagementReportRecipient.user_id == user.id
        ).order_by(ManagementReportRecipient.id.desc()).limit(100)).all()
        report_ids = [row.report_id for row in recipient_rows]
        reports = db.scalars(select(ManagementReport).where(
            ManagementReport.id.in_(report_ids or [-1])
        ).order_by(ManagementReport.created_at.desc())).all()
        row_by_report = {row.report_id: row for row in recipient_rows}
        return [_report_payload(db, report, row_by_report[report.id].status, response=row_by_report[report.id].response)
                for report in reports if report.id in row_by_report]

    reports = db.scalars(select(ManagementReport).where(
        ManagementReport.author_user_id == user.id
    ).order_by(ManagementReport.created_at.desc()).limit(100)).all()
    ids = [row.id for row in reports]
    rows = db.scalars(select(ManagementReportRecipient).where(
        ManagementReportRecipient.report_id.in_(ids or [-1])
    )).all()
    rows_by_report: dict[int, list[ManagementReportRecipient]] = {}
    for row in rows:
        rows_by_report.setdefault(row.report_id, []).append(row)
    return [_report_payload(db, report, recipient_rows=rows_by_report.get(report.id, [])) for report in reports]


@router.post("/reports/{report_id}/status")
def update_management_report_status(
    report_id: int,
    body: ManagementReportStatusIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    row = db.scalar(select(ManagementReportRecipient).where(
        ManagementReportRecipient.report_id == report_id,
        ManagementReportRecipient.user_id == user.id,
    ))
    if row is None:
        raise HTTPException(404, "报告不存在")
    if row.status == "resolved" and body.status not in {"resolved", "read"}:
        raise HTTPException(409, "工单已解决，不能退回其他状态")
    if body.status in {"in_progress", "resolved"}:
        report = db.get(ManagementReport, report_id)
        if report is None or report.report_type != "feedback":
            raise HTTPException(400, "只有异常反馈可以进入工单状态")
        if body.status == "resolved" and not (body.response or row.response or "").strip():
            raise HTTPException(400, "解决工单时请填写处理结果")
        row.status = body.status
        row.read_at = row.read_at or datetime.utcnow()
        row.acknowledged_at = datetime.utcnow() if body.status == "resolved" else row.acknowledged_at
        stamp = datetime.utcnow().isoformat(timespec="seconds")
        entry = f"[{stamp}] {_actor(user)} · {'处理中' if body.status == 'in_progress' else '已解决'}"
        if body.response and body.response.strip():
            entry += f"：{body.response.strip()}"
        row.response = ((row.response + "\n") if row.response else "") + entry
        row.response = row.response[-2000:]
    elif body.status == "read":
        if row.status == "unread":
            row.status = "read"
            row.read_at = datetime.utcnow()
    else:
        row.status = "acknowledged"
        row.read_at = row.read_at or datetime.utcnow()
        row.acknowledged_at = datetime.utcnow()
        if body.response and body.response.strip():
            # Append like the work-order states; never discard earlier responses.
            stamp = datetime.utcnow().isoformat(timespec="seconds")
            entry = f"[{stamp}] {_actor(user)} · 已确认：{body.response.strip()}"
            row.response = (((row.response + "\n") if row.response else "") + entry)[-2000:]
    db.commit()
    return {"ok": True, "report_id": report_id, "status": row.status}
