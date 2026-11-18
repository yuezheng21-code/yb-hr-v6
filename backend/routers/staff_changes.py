"""HR-confirmed long-term staff changes initiated by operations: 长期调仓, 业务线, 调岗 (a position of the 职位表, F-38)."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.audit_log import AuditLog
from backend.models.employee import Employee
from backend.models.personnel import EmployeeContract, EmployeeEvent
from backend.models.staff_change import StaffChangeRequest
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.services.access import business_date, effective_warehouse_codes, scoped_employees
from backend.services.paid_months import paid_months_unchanged

router = APIRouter(prefix="/api/v1/staff-changes", tags=["staff-changes"])
REQUEST_ROLES = {"admin", "hr", "mgr", "wh", "operations_director", "regional_manager", "warehouse_manager"}
HR_ROLES = {"admin", "hr"}


class StaffChangeIn(BaseModel):
    employee_id: int = Field(gt=0)
    change_type: Literal["warehouse_transfer", "business_line", "position"]
    effective_date: date
    target_value: str = Field(min_length=1, max_length=100)
    reason: str = Field(min_length=3, max_length=1000)


class StaffChangeDecisionIn(BaseModel):
    decision: Literal["approved", "rejected"]
    note: Optional[str] = Field(None, max_length=1000)


def _name(user: User) -> str:
    return user.display_name or user.username


def _visible_employee(db: Session, employee_id: int, user: User) -> Employee:
    row = db.scalar(scoped_employees(select(Employee).where(Employee.id == employee_id), user))
    if row is None:
        raise HTTPException(404, "员工不在当前运营范围内")
    return row


def _allowed_warehouses(db: Session, user: User) -> Optional[set[str]]:
    return effective_warehouse_codes(db, user)


def _payload(row: StaffChangeRequest, employee: Employee) -> dict:
    return {
        "id": row.id,
        "employee_id": employee.id,
        "emp_no": employee.emp_no,
        "employee_name": employee.name,
        "change_type": row.change_type,
        "effective_date": row.effective_date.isoformat(),
        "from_value": row.from_value,
        "to_value": row.to_value,
        "reason": row.reason,
        "status": row.status,
        "requested_by_user_id": row.requested_by_user_id,
        "requested_by_name": row.requested_by_name,
        "requested_at": row.requested_at.isoformat() if row.requested_at else None,
        "decided_by_name": row.decided_by_name,
        "decided_at": row.decided_at.isoformat() if row.decided_at else None,
        "decision_note": row.decision_note,
        "contract_id": row.contract_id,
        "event_id": row.event_id,
        "executed_at": row.executed_at.isoformat() if row.executed_at else None,
    }


@router.post("", status_code=201)
def create_staff_change(body: StaffChangeIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if user.role not in REQUEST_ROLES:
        raise HTTPException(403, "仅运营、人事和管理员可发起调动申请")
    employee = _visible_employee(db, body.employee_id, user)
    if employee.status != "active":
        raise HTTPException(409, "只能为在职员工发起调动")
    if body.effective_date < business_date():
        raise HTTPException(400, "生效日期不能早于今天")

    target_value = body.target_value.strip()
    visible = _allowed_warehouses(db, user)
    if body.change_type == "warehouse_transfer":
        target = db.scalar(select(Warehouse).where(Warehouse.code == target_value.upper(), Warehouse.status == "active"))
        if target is None:
            raise HTTPException(404, "目标仓库不存在或未启用")
        if visible is not None and target.code.upper() not in {code.upper() for code in visible}:
            raise HTTPException(403, "目标仓库超出当前运营范围")
        if target.code.upper() == (employee.primary_warehouse or "").upper():
            raise HTTPException(400, "目标仓库与员工当前所属仓库相同")
        target_value = target.code.upper()
        from_value = employee.primary_warehouse
    elif body.change_type == "position":
        # 调岗: the new position comes from the 职位表 (decision A); the account role follows when HR confirms it
        from backend.services.positions import by_name, by_title
        listed = by_name(db, target_value) or by_title(db, target_value)
        if listed is None:
            raise HTTPException(422, "调岗的目标职位要从职位表里选（在 组织架构图 › 职位设置 里维护）")
        if listed.name == (employee.position or ""):
            raise HTTPException(400, "目标职位与员工当前职位相同")
        target_value = listed.name
        from_value = employee.position
    else:
        if len(target_value) > 10:
            raise HTTPException(400, "业务线编号最多 10 个字符")
        stmt = select(Warehouse).where(Warehouse.biz_line == target_value, Warehouse.status == "active")
        if visible is not None:
            stmt = stmt.where(Warehouse.code.in_(visible or {""}))
        if db.scalar(stmt) is None:
            raise HTTPException(404, "目标业务线没有当前范围内的启用仓库")
        if target_value == employee.biz_line:
            raise HTTPException(400, "目标业务线与员工当前业务线相同")
        from_value = employee.biz_line

    row = StaffChangeRequest(
        employee_id=employee.id,
        change_type=body.change_type,
        effective_date=body.effective_date,
        from_value=from_value,
        to_value=target_value,
        reason=body.reason.strip(),
        status="pending",
        requested_by_user_id=user.id,
        requested_by_name=_name(user),
    )
    db.add(row)
    db.flush()
    event = EmployeeEvent(
        employee_id=employee.id,
        event_type="contract" if body.change_type in ("business_line", "position") else "note",
        event_date=body.effective_date,
        title={"business_line": "业务线/合同变更申请待人事确认", "position": "调岗申请待人事确认"}.get(
            body.change_type, "长期调仓申请待人事确认"),
        details=json.dumps({"staff_change_request_id": row.id, "from": from_value, "to": target_value,
                            "reason": body.reason.strip(), "status": "pending"}, ensure_ascii=False),
        created_by=_name(user),
    )
    db.add(event)
    db.flush()
    row.event_id = event.id
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="staff_change_requested",
                    target_table="staff_change_requests", target_id=str(row.id),
                    detail=f"{row.change_type}: employee={employee.emp_no}, {from_value or '—'} -> {target_value}"))
    db.commit()
    db.refresh(row)
    return _payload(row, employee)


@router.get("")
def list_staff_changes(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if user.role not in REQUEST_ROLES:
        raise HTTPException(403, "Forbidden")
    stmt = select(StaffChangeRequest, Employee).join(Employee, Employee.id == StaffChangeRequest.employee_id)
    stmt = stmt.order_by(StaffChangeRequest.requested_at.desc(), StaffChangeRequest.id.desc())
    if user.role not in HR_ROLES:
        stmt = scoped_employees(stmt, user)
    rows = db.execute(stmt.limit(500)).all()
    return [_payload(change, employee) for change, employee in rows]


def _active_contract(db: Session, employee_id: int) -> Optional[EmployeeContract]:
    return db.scalar(select(EmployeeContract).where(
        EmployeeContract.employee_id == employee_id,
        EmployeeContract.status == "active",
    ).order_by(EmployeeContract.start_date.desc(), EmployeeContract.id.desc()))


def _amend_contract(db: Session, row: StaffChangeRequest, employee: Employee, actor: str) -> Optional[EmployeeContract]:
    active = _active_contract(db, employee.id)
    if active is None:
        return None
    effective_date = row.effective_date
    # The days before the change stay under the old version (services/contract_coverage.py); a contract signed ahead is
    # revised from its own start, never started early. A Berufsausbildungsvertrag keeps its start like any amendment
    # (§ 11 Abs. 1 Satz 2 Nr. 2 BBiG: training years, step-ups, probation and the end date count from it).
    start = active.start_date if active.contract_type == "ausbildung" else max(effective_date, active.start_date)
    data = {c.name: getattr(active, c.name) for c in EmployeeContract.__table__.columns
            if c.name not in ("id", "contract_no", "parent_id", "status", "created_at", "created_by", "change_summary")}
    # truncating the old version and starting the revision keeps the employer and pay basis of every day of a paid month
    # (services/paid_months: same check as every change of contracts in personnel; 409 and nothing kept otherwise —
    # the scheduled job then puts the request back to pending with the reason)
    # 0.3 (the fifth contract path): like personnel.create_contract / amend_contract, the revision must add no AÜG /
    # employer violation to the person's placements (e.g. it now wins over another company's contract on some days)
    from backend.services import may_work
    placements_before = may_work.employee_problems(db, employee.id)
    with paid_months_unchanged(db, employee):
        active.status = "amended"
        if start > active.start_date:
            active.end_date = start - timedelta(days=1)
        active.pay_switch_pending = False  # the revision carries a pay switch still due (personnel.apply_due_contract_pay)
        # The old contract keeps its historical warehouse; only the revision carries the new one.
        # Business line changes are recorded as a signed contract revision even if warehouse stays the same.
        # Every other term (a fixed-term end date, the Berufsausbildung fields) is carried over unchanged.
        data.update(start_date=start, signed_date=effective_date,
                    warehouse_code=row.to_value if row.change_type == "warehouse_transfer" else active.warehouse_code)
        if row.change_type == "position":
            data["position"] = row.to_value          # 调岗: the revision names the new position (Tätigkeit)
        revision = EmployeeContract(
            **data,
            contract_no=f"{active.contract_no[:19]}-S{row.id}",
            parent_id=active.id,
            status="active",
            change_summary=f"{row.change_type}: {row.from_value or '—'} → {row.to_value}；{row.reason}",
            created_by=actor,
        )
        db.add(revision)
        db.flush()
        added = may_work.new_problems(db, employee.id, placements_before)
        if added:
            raise HTTPException(409, may_work.placements_detail(
                added, "这次调动生成的合同修订会让下面的驻场违反派遣 / 雇主规则，请先结束或改派这些驻场，再确认调动"))
    return revision


def _execute_staff_change(db: Session, row: StaffChangeRequest, employee: Employee, actor: str,
                          actor_user: Optional[User] = None) -> None:
    if row.change_type == "position":
        from backend.services.positions import by_name
        if by_name(db, row.to_value) is None:
            raise HTTPException(409, "目标职位已不在职位表里，无法执行调岗")
        employee.position = row.to_value
    elif row.change_type == "warehouse_transfer":
        target = db.scalar(select(Warehouse).where(Warehouse.code == row.to_value, Warehouse.status == "active"))
        if target is None:
            raise HTTPException(409, "目标仓库已停用，无法执行调仓")
        previous = employee.primary_warehouse
        employee.primary_warehouse = target.code
        if target.biz_line:
            employee.biz_line = target.biz_line
        try:
            extra = json.loads(employee.secondary_warehouses or "[]")
        except (TypeError, json.JSONDecodeError):
            extra = []
        if isinstance(extra, list):
            keep = [str(code).upper() for code in extra if str(code).upper() not in {target.code.upper(), (previous or "").upper()}]
            employee.secondary_warehouses = json.dumps(keep, ensure_ascii=False)
        from backend.services.account_sync import follow_record
        follow_record(db, employee, actor_user, changed=["primary_warehouse"], why="调仓")   # 花名册 → 账号绑定仓库
    else:
        if not db.scalar(select(Warehouse.id).where(Warehouse.biz_line == row.to_value, Warehouse.status == "active")):
            raise HTTPException(409, "目标业务线已无启用仓库，无法执行变更")
        employee.biz_line = row.to_value
    revision = _amend_contract(db, row, employee, actor)
    row.contract_id = revision.id if revision else None
    row.status = "executed"
    row.executed_at = datetime.utcnow()
    if row.change_type == "position":
        # the account follows the new position (services/role_sync, decision B: an office role waits for 管理员 / 董事长;
        # the scheduled job counts as no confirmer)
        from backend.services.role_sync import follow_position
        follow_position(db, employee, actor_user)
    event = EmployeeEvent(
        employee_id=employee.id,
        event_type="amendment",
        event_date=row.effective_date,
        title={"warehouse_transfer": "长期调仓已确认生效", "position": "调岗已确认生效"}.get(
            row.change_type, "业务线及合同变更已确认生效"),
        details=json.dumps({"staff_change_request_id": row.id, "from": row.from_value, "to": row.to_value,
                            "reason": row.reason, "decision_note": row.decision_note,
                            "contract_id": row.contract_id, "status": "executed"}, ensure_ascii=False),
        contract_id=row.contract_id,
        created_by=actor,
    )
    db.add(event)
    db.flush()
    row.event_id = event.id


def _revoke_wms_after_transfer(db: Session, employees: list[Employee]) -> None:
    """A long-term warehouse transfer moved the home warehouse: client-WMS access follows it (services/wms_sso.access_for),
    so end the sessions in every WMS the person may no longer enter. Runs after the commit, in the background."""
    from backend.services.wms_sso import revoke_lost
    for employee in employees:
        if employee.user_id and (account := db.get(User, employee.user_id)) is not None:
            revoke_lost(db, account)


def apply_due_staff_changes(db: Session) -> int:
    """Execute HR-confirmed changes whose effective date has arrived (scheduled HR job)."""
    done = 0
    moved: list[Employee] = []
    for row in db.scalars(select(StaffChangeRequest).where(StaffChangeRequest.status == "scheduled",
                                                            StaffChangeRequest.effective_date <= business_date())).all():
        employee = db.get(Employee, row.employee_id)
        if employee is None:
            continue
        try:
            with db.begin_nested():
                _execute_staff_change(db, row, employee, "系统（定时生效）")
            if row.change_type == "warehouse_transfer" and row.status == "executed":
                moved.append(employee)
        except HTTPException as exc:  # e.g. target warehouse disabled meanwhile, or the revision would break a placement
            row.status = "pending"
            reason = exc.detail.get("message", exc.detail) if isinstance(exc.detail, dict) else exc.detail
            row.decision_note = ((row.decision_note + "；") if row.decision_note else "") + f"定时生效失败：{reason}"
        db.add(AuditLog(username="system", user_display="系统（定时生效）", action=f"staff_change_{row.status}",
                        target_table="staff_change_requests", target_id=str(row.id), detail=row.change_type))
        done += 1
    if done:
        db.commit()
        _revoke_wms_after_transfer(db, moved)
    return done


@router.post("/{request_id}/decision")
def decide_staff_change(request_id: int, body: StaffChangeDecisionIn,
                        user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if user.role not in HR_ROLES:
        raise HTTPException(403, "只有人事或系统管理员可以确认长期调动、调岗和合同变更")
    row = db.scalar(select(StaffChangeRequest).where(StaffChangeRequest.id == request_id).with_for_update())
    if row is None:
        raise HTTPException(404, "申请不存在")
    if row.status != "pending":
        raise HTTPException(409, "申请已处理")
    if row.requested_by_user_id == user.id:
        raise HTTPException(403, "申请人不能确认自己的申请")
    employee = db.get(Employee, row.employee_id)
    if employee is None:
        raise HTTPException(409, "员工档案不存在")
    if body.decision == "rejected" and not (body.note or "").strip():
        raise HTTPException(400, "驳回时必须填写意见")
    now = datetime.utcnow()
    row.decided_by_user_id = user.id
    row.decided_by_name = _name(user)
    row.decided_at = now
    row.decision_note = body.note.strip() if body.note else None
    if body.decision == "rejected":
        row.status = "rejected"
    elif row.effective_date > business_date():
        # Confirmed ahead of time: the scheduled HR job applies it on the effective date.
        row.status = "scheduled"
    else:
        _execute_staff_change(db, row, employee, _name(user), user)
    db.add(AuditLog(username=user.username, user_display=user.display_name, action=f"staff_change_{row.status}",
                    target_table="staff_change_requests", target_id=str(row.id),
                    detail=f"{row.change_type}: employee={employee.emp_no}; {row.decision_note or ''}"))
    db.commit()
    if row.change_type == "warehouse_transfer" and row.status == "executed":
        _revoke_wms_after_transfer(db, [employee])
    db.refresh(row)
    return _payload(row, employee)
