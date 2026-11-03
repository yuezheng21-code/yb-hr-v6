"""
渊博579 HR V7 — Container Records Router
/api/v1/containers
"""
from __future__ import annotations
import json
import logging
from datetime import datetime, date
from typing import Optional, List
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from sqlalchemy import select, func
from backend.database import get_db
from backend.services.labor_law import arbzg_violations
from backend.models.container import ContainerRecord
from backend.models.timesheet import Timesheet
from backend.models.employee import Employee
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.schemas.container import ContainerCreate, ContainerUpdate, ContainerOut, ContainerApproveIn
from backend.middleware.auth import get_current_user
from backend.services.settlement_calc import compute_hours
from backend.services.sequence import next_sequence_no, make_prefix
from backend.services.access import effective_warehouse_codes, require_employee_access, scoped_employees

router = APIRouter(prefix="/api/v1/containers", tags=["containers"])
_logger = logging.getLogger(__name__)
SPLIT_METHOD_LABELS = {"equal": "平均", "hours": "按工时", "coefficient": "按系数"}   # 0.14: only equal is split automatically


def _enrich(cn: ContainerRecord) -> dict:
    """Convert a ContainerRecord ORM object to a dict with computed total_hours and worker_count."""
    d = ContainerOut.model_validate(cn).model_dump()
    if cn.start_time and cn.end_time:
        d["total_hours"] = compute_hours(cn.start_time, cn.end_time)
    worker_ids = []
    if cn.worker_ids:
        try:
            worker_ids = json.loads(cn.worker_ids)
        except json.JSONDecodeError:
            _logger.warning("ContainerRecord id=%s has malformed worker_ids JSON", cn.id)
    d["worker_count"] = len(worker_ids)
    return d


def _next_cn_no(db: Session) -> str:
    return next_sequence_no(db, ContainerRecord, ContainerRecord.cn_no, make_prefix("CN"))


def _next_ts_no(db: Session) -> str:
    return next_sequence_no(db, Timesheet, Timesheet.ts_no, make_prefix("TS"))


def _worker_ids(cn: ContainerRecord) -> list[int]:
    try:
        values = json.loads(cn.worker_ids or "[]")
        return [int(value) for value in values if str(value).isdigit()]
    except (TypeError, ValueError, json.JSONDecodeError):
        return []


def _container_in_scope(db: Session, cn: ContainerRecord, user: User) -> bool:
    """Container records inherit scope from their warehouse/business line and assigned workers."""
    if user.role in {"worker", "client"}:
        return False
    supplier_id = getattr(user, "bound_supplier_id", None)
    warehouse = getattr(user, "bound_warehouse", None)
    biz_line = getattr(user, "bound_biz_line", None)
    zone = getattr(user, "bound_zone", None)
    if user.role == "sup" and not supplier_id:
        return False
    effective_codes = effective_warehouse_codes(db, user)
    if effective_codes is not None and cn.warehouse_code.upper() not in effective_codes:
        return False
    if warehouse and cn.warehouse_code != warehouse:
        return False
    if biz_line and cn.biz_line != biz_line:
        return False
    if zone and not db.scalar(select(Warehouse.code).where(Warehouse.code == cn.warehouse_code, Warehouse.zone == zone)):
        return False
    if supplier_id:
        worker_ids = _worker_ids(cn)
        allowed_ids = set(db.scalars(scoped_employees(select(Employee.id), user)).all())
        if not worker_ids or not set(worker_ids).issubset(allowed_ids):
            return False
    return True


def _get_scoped_container(db: Session, cn_id: int, user: User) -> ContainerRecord:
    cn = db.get(ContainerRecord, cn_id)
    if cn is None or not _container_in_scope(db, cn, user):
        raise HTTPException(404, "Container record not found")
    return cn


def _validate_assigned_workers(db: Session, cn: ContainerRecord, user: User) -> None:
    for employee_id in _worker_ids(cn):
        require_employee_access(db, employee_id, user)


@router.get("")
def list_containers(
    warehouse_code: Optional[str] = Query(None),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    skip: int = 0, limit: int = 200,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    stmt = select(ContainerRecord).order_by(ContainerRecord.work_date.desc(), ContainerRecord.id.desc())
    if warehouse_code:
        stmt = stmt.where(ContainerRecord.warehouse_code == warehouse_code)
    if date_from:
        stmt = stmt.where(ContainerRecord.work_date >= date_from)
    if date_to:
        stmt = stmt.where(ContainerRecord.work_date <= date_to)
    visible = [cn for cn in db.scalars(stmt).all() if _container_in_scope(db, cn, user)]
    return [_enrich(cn) for cn in visible[skip:skip + limit]]


@router.post("", response_model=ContainerOut, status_code=201)
def create_container(
    body: ContainerCreate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role not in {"admin", "hr", "wh", "mgr"}:
        raise HTTPException(403, "Forbidden")
    cn = ContainerRecord(**body.model_dump(), cn_no=_next_cn_no(db))
    _validate_assigned_workers(db, cn, user)
    if not _container_in_scope(db, cn, user):
        raise HTTPException(403, "Container is outside the current account scope")
    db.add(cn)
    db.commit()
    db.refresh(cn)
    return cn


@router.get("/{cn_id}")
def get_container(cn_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    cn = _get_scoped_container(db, cn_id, user)
    return _enrich(cn)


@router.put("/{cn_id}", response_model=ContainerOut)
def update_container(
    cn_id: int, body: ContainerUpdate,
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    if user.role not in {"admin", "hr", "wh", "mgr"}:
        raise HTTPException(403, "Forbidden")
    cn = _get_scoped_container(db, cn_id, user)
    if cn.is_split_to_timesheet:
        raise HTTPException(400, "Container already split to timesheets; cannot edit")
    changes = {k: v for k, v in body.model_dump(exclude_unset=True).items() if getattr(cn, k) != v}
    for k, v in changes.items():
        setattr(cn, k, v)
    if changes.keys() - {"notes"} and cn.approval_status in {"wh_approved", "fin_approved"}:
        # Approved figures changed: the warehouse has to approve the record again.
        cn.approval_status, cn.wh_approver, cn.wh_approved_at = "pending", None, None
    db.commit()
    db.refresh(cn)
    return cn


@router.put("/{cn_id}/approve", response_model=ContainerOut)
def approve_container(
    cn_id: int, body: ContainerApproveIn,
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    """Warehouse approval: mark video recorded + approve."""
    if user.role not in {"admin", "wh", "mgr"}:
        raise HTTPException(403, "Forbidden")
    cn = _get_scoped_container(db, cn_id, user)
    if cn.approval_status not in {"pending", "rejected"}:
        raise HTTPException(409, "Container record is already approved")
    if body.end_time:
        cn.end_time = body.end_time
    if not cn.end_time:
        raise HTTPException(422, "Record the end time before approving the container")
    cn.video_recorded = body.video_recorded
    cn.approval_status = "wh_approved"
    cn.wh_approver = user.display_name
    cn.wh_approved_at = datetime.utcnow()
    db.commit()
    db.refresh(cn)
    return cn


@router.post("/{cn_id}/split")
def split_to_timesheets(
    cn_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    Split a container record into individual timesheet rows for each worker.
    Uses split_method: equal (equal share) / hours (proportional to hours) / coefficient
    """
    if user.role not in {"admin", "hr", "wh", "mgr"}:
        raise HTTPException(403, "Forbidden")
    cn = _get_scoped_container(db, cn_id, user)
    if cn.is_split_to_timesheet:
        raise HTTPException(400, "Already split")
    if cn.approval_status not in {"wh_approved", "fin_approved"}:
        raise HTTPException(409, "Approve the container record before splitting it into timesheets")
    method = (cn.split_method or "equal").strip().lower()
    if method != "equal":
        # 0.14 (K6, G48): only the equal split exists; a record that says hours / coefficient was silently split equally
        # before. Splitting by each worker's clocked hours on the crew window comes in 3.5.
        label = SPLIT_METHOD_LABELS.get(method, method)
        raise HTTPException(409, f"这条柜记录的拆分方式是「{label}」（{method}），系统现在只能平均拆分，不会再悄悄按平均分。"
                                 "请二选一：① 在柜记录里把拆分方式改成「平均」（equal），重新审批后再拆分；"
                                 "② 不用自动拆分，在「工时」里给每个组员手工录这个柜的卸柜工时（结算方式「卸柜」）。"
                                 "按工时拆分要等计划 3.5（按班次打卡工时拆柜）")

    worker_ids = _worker_ids(cn)

    if not worker_ids:
        raise HTTPException(400, "No workers assigned to this container")

    group_size = len(worker_ids)
    per_worker_pay = round(cn.group_pay / group_size, 2) if group_size > 0 else 0.0

    created_ts = []
    for emp_id in worker_ids:
        emp = require_employee_access(db, emp_id, user)

        ts_no = _next_ts_no(db)
        ts = Timesheet(
            ts_no=ts_no,
            employee_id=emp.id,
            emp_no=emp.emp_no,
            emp_name=emp.name,
            source_type=emp.source_type,
            supplier_id=emp.supplier_id,
            biz_line=cn.biz_line,
            work_date=cn.work_date,
            warehouse_code=cn.warehouse_code,
            start_time=cn.start_time,
            end_time=cn.end_time,
            hours=compute_hours(cn.start_time or "08:00", cn.end_time or "16:00") if cn.end_time else 0.0,
            settlement_type="container",
            base_rate=per_worker_pay,
            container_no=cn.container_no,
            container_type=cn.container_type,
            load_type=cn.load_type,
            group_no=cn.group_no,
            amount_hourly=per_worker_pay,
            amount_total=per_worker_pay,
            approval_status="wh_pending",
            origin="container",
        )
        # Record (not block) ArbZG findings: the container was already worked.
        findings = arbzg_violations(db, employee_id=emp.id, work_date=ts.work_date, start_time=ts.start_time,
                                    end_time=ts.end_time, hours=ts.hours, break_minutes=0)
        ts.arbzg_flags = json.dumps(findings, ensure_ascii=False) if findings else None
        db.add(ts)
        db.flush()
        created_ts.append(ts_no)

    cn.is_split_to_timesheet = True
    db.commit()
    return {"created_timesheets": len(created_ts), "ts_nos": created_ts}
