"""Warehouse supervisor task dispatch and worker task acceptance."""
from __future__ import annotations

import json
import secrets
from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.domain import WarehouseTask
from backend.models.employee import Employee
from backend.models.operation import OperationType
from backend.models.user import User
from backend.routers.clock import _resolve_employee
from backend.routers.operations import _new_log, _type_dict
from backend.services.access import require_warehouse_scope
from backend.services.ops_ingest import ensure_operation_verification_cases

router = APIRouter(prefix="/api/v1/worker-tasks", tags=["worker tasks"])
DISPATCH_ROLES = {"admin", "hr", "mgr", "wh"}


class TaskCreate(BaseModel):
    warehouse_code: str = Field(min_length=1, max_length=10)
    employee_id: int = Field(gt=0)
    operation_type_id: int = Field(gt=0)
    title: str = Field(min_length=2, max_length=140)
    instructions: Optional[str] = Field(default=None, max_length=2000)
    reference_no: Optional[str] = Field(default=None, max_length=120)
    work_date: date
    expected_qty: Optional[Decimal] = Field(default=None, gt=0)


class TaskDecision(BaseModel):
    note: Optional[str] = Field(default=None, max_length=1000)


class TaskComplete(BaseModel):
    actual_qty: Decimal = Field(gt=0)
    actual_hours: Decimal = Field(gt=0, le=24)
    worker_note: Optional[str] = Field(default=None, max_length=1000)


def _assigned_warehouses(employee: Employee) -> set[str]:
    codes = {employee.primary_warehouse.upper()} if employee.primary_warehouse else set()
    try:
        secondary = json.loads(employee.secondary_warehouses or "[]")
    except (TypeError, json.JSONDecodeError):
        secondary = []
    if isinstance(secondary, list):
        codes.update(str(code).strip().upper() for code in secondary if code)
    elif isinstance(secondary, str):
        codes.update(code.strip().upper() for code in secondary.split(",") if code.strip())
    return codes


def _task_dict(db: Session, task: WarehouseTask) -> dict:
    employee = db.get(Employee, task.employee_id)
    operation = db.get(OperationType, task.operation_type_id)
    creator = db.get(User, task.created_by_user_id)
    return {
        "id": task.id,
        "task_no": task.task_no,
        "title": task.title,
        "instructions": task.instructions,
        "warehouse_code": task.warehouse_code,
        "employee_id": task.employee_id,
        "employee_name": employee.name if employee else None,
        "emp_no": employee.emp_no if employee else None,
        "operation_type_id": task.operation_type_id,
        "operation_code": operation.code if operation else None,
        "operation_name": operation.name if operation else None,
        "reference_no": task.reference_no,
        "work_date": task.work_date.isoformat(),
        "expected_qty": float(task.expected_qty) if task.expected_qty is not None else None,
        "actual_qty": float(task.actual_qty) if task.actual_qty is not None else None,
        "actual_hours": float(task.actual_hours) if task.actual_hours is not None else None,
        "status": task.status,
        "worker_note": task.worker_note,
        "dispatcher": creator.display_name if creator else None,
        "operation_log_id": task.operation_log_id,
        "accepted_at": task.accepted_at.isoformat() if task.accepted_at else None,
        "completed_at": task.completed_at.isoformat() if task.completed_at else None,
        "created_at": task.created_at.isoformat() if task.created_at else None,
    }


@router.post("", status_code=201)
def create_task(body: TaskCreate, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if user.role not in DISPATCH_ROLES:
        raise HTTPException(403, "只有仓库主管及授权管理人员可以派发任务")
    warehouse_code = require_warehouse_scope(db, user, body.warehouse_code)
    employee = db.scalar(select(Employee).where(Employee.id == body.employee_id, Employee.status == "active"))
    if employee is None:
        raise HTTPException(404, "员工不存在或已停用")
    if warehouse_code not in _assigned_warehouses(employee):
        raise HTTPException(400, "该员工未分配到所选仓库")
    operation = db.get(OperationType, body.operation_type_id)
    if operation is None or not operation.is_active:
        raise HTTPException(400, "作业类型不存在或已停用")
    if operation.warehouse_code and operation.warehouse_code.strip().upper() != warehouse_code:
        raise HTTPException(400, "作业类型不属于所选仓库")

    task = WarehouseTask(
        task_no=f"WT-{secrets.token_hex(5).upper()}",
        title=body.title.strip(),
        instructions=body.instructions.strip() if body.instructions else None,
        warehouse_code=warehouse_code,
        employee_id=employee.id,
        operation_type_id=operation.id,
        reference_no=body.reference_no.strip() if body.reference_no else None,
        work_date=body.work_date,
        expected_qty=body.expected_qty,
        status="offered",
        created_by_user_id=user.id,
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    return _task_dict(db, task)


@router.get("")
def list_warehouse_tasks(
    warehouse_code: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role not in DISPATCH_ROLES:
        raise HTTPException(403, "仅仓库主管及授权管理人员可查看派工列表")
    code = require_warehouse_scope(db, user, warehouse_code)
    rows = db.scalars(
        select(WarehouseTask)
        .where(WarehouseTask.warehouse_code == code)
        .order_by(WarehouseTask.work_date.desc(), WarehouseTask.id.desc())
        .limit(200)
    ).all()
    return [_task_dict(db, row) for row in rows]


@router.get("/mine")
def list_my_tasks(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if user.role != "worker":
        raise HTTPException(403, "仅工人账号可查看个人任务")
    employee = _resolve_employee(user, db)
    rows = db.scalars(
        select(WarehouseTask)
        .where(WarehouseTask.employee_id == employee.id)
        .order_by(WarehouseTask.work_date.desc(), WarehouseTask.id.desc())
        .limit(100)
    ).all()
    return [_task_dict(db, row) for row in rows]


def _own_task(db: Session, user: User, task_id: int) -> WarehouseTask:
    employee = _resolve_employee(user, db)
    task = db.scalar(select(WarehouseTask).where(
        WarehouseTask.id == task_id, WarehouseTask.employee_id == employee.id
    ))
    if task is None:
        raise HTTPException(404, "任务不存在")
    return task


@router.post("/{task_id}/accept")
def accept_task(task_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if user.role != "worker":
        raise HTTPException(403, "仅工人账号可领取任务")
    task = _own_task(db, user, task_id)
    result = db.execute(
        update(WarehouseTask)
        .where(WarehouseTask.id == task.id, WarehouseTask.status == "offered")
        .values(status="accepted", accepted_at=datetime.utcnow())
    )
    if result.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "任务状态已变化，请刷新后重试")
    db.commit()
    db.refresh(task)
    return _task_dict(db, task)


@router.post("/{task_id}/decline")
def decline_task(task_id: int, body: TaskDecision, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if user.role != "worker":
        raise HTTPException(403, "仅工人账号可处理任务")
    task = _own_task(db, user, task_id)
    result = db.execute(
        update(WarehouseTask)
        .where(WarehouseTask.id == task.id, WarehouseTask.status == "offered")
        .values(status="declined", worker_note=body.note)
    )
    if result.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "任务状态已变化，请刷新后重试")
    db.commit()
    db.refresh(task)
    return _task_dict(db, task)


@router.post("/{task_id}/complete")
def complete_task(task_id: int, body: TaskComplete, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if user.role != "worker":
        raise HTTPException(403, "仅工人账号可提交任务结果")
    task = _own_task(db, user, task_id)
    if task.status != "accepted":
        raise HTTPException(409, "请先接受任务，且任务只能完成一次")
    # Lock the row so a double tap / offline retry waits and then sees "completed" instead of
    # creating a second paid operation log.
    task = db.scalar(select(WarehouseTask).where(WarehouseTask.id == task.id).with_for_update())
    if task.status != "accepted":
        raise HTTPException(409, "请先接受任务，且任务只能完成一次")
    employee = _resolve_employee(user, db)
    operation = db.get(OperationType, task.operation_type_id)
    if operation is None:
        raise HTTPException(409, "关联作业类型已不存在")

    log = _new_log(
        db,
        employee,
        operation,
        work_date=task.work_date,
        qty=float(body.actual_qty),
        hours=float(body.actual_hours),
        ref_no=task.reference_no,
        warehouse_code=task.warehouse_code,
        user_name=user.display_name or user.username,
        source="worker_task",
        notes=(body.worker_note or "").strip() or f"任务 {task.task_no} 完成",
    )
    ensure_operation_verification_cases(db, log, created_by=user.id)
    task.actual_qty = body.actual_qty
    task.actual_hours = body.actual_hours
    task.worker_note = body.worker_note
    task.operation_log_id = log.id
    task.status = "completed"
    task.completed_at = datetime.utcnow()
    db.commit()
    db.refresh(task)
    result = _task_dict(db, task)
    result["operation_log_no"] = log.op_no
    return result
