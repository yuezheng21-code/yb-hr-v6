"""
渊博579 HR V7 — Container Records Router
/api/v1/containers
"""
from __future__ import annotations
import json
import logging
from datetime import datetime, date
from typing import Optional, List
from fastapi import APIRouter, Body, Depends, HTTPException, Query
from pydantic import Field
from sqlalchemy.orm import Session
from sqlalchemy import select, func, literal_column
from backend.database import get_db
from backend.services.labor_law import arbzg_violations
from backend.models.audit_log import AuditLog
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


# What the customer pays for a container is a commercial figure: for the roles that have the 柜量记录 page and for
# finance. The reads had no such limit, so a team leader, a site manager and a supplier account whose scope covers
# the warehouse got the customer's price through the interface (patrol 2026-11-20). They still get the record.
REVENUE_ROLES = {"admin", "hr", "fin", "mgr", "wh"}


def _revenue(cn: ContainerRecord, user: Optional[User]):
    return cn.client_revenue if user is not None and user.role in REVENUE_ROLES else None


def _enrich(cn: ContainerRecord, user: Optional[User] = None) -> dict:
    """Convert a ContainerRecord ORM object to a dict with computed total_hours and worker_count; the customer's
    price only for the roles it is for (no user = nobody)."""
    d = ContainerOut.model_validate(cn).model_dump()
    d["client_revenue"] = _revenue(cn, user)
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


# B2-M7: one physical container is one record per site, day and direction. Two records of it (entered twice) would both
# be paid automatically (services/pay_gate sums the shares) and both billed. The key compares the numbers trimmed and in
# upper case, as pay_gate does.
APPROVED = ("wh_approved", "fin_approved")


def _key_conditions(warehouse_code, container_no, work_date, load_type) -> tuple:
    return (func.upper(func.trim(ContainerRecord.warehouse_code)) == (warehouse_code or "").strip().upper(),
            func.upper(func.trim(ContainerRecord.container_no)) == (container_no or "").strip().upper(),
            ContainerRecord.work_date == work_date,
            func.coalesce(ContainerRecord.load_type, "unload") == (load_type or "unload"))


def _same_container(db: Session, cn: ContainerRecord, statuses: Optional[tuple] = None) -> Optional[ContainerRecord]:
    """Another record of the same container, site, day and direction: not rejected (or in one of `statuses`)."""
    stmt = select(ContainerRecord).where(*_key_conditions(cn.warehouse_code, cn.container_no, cn.work_date, cn.load_type))
    if cn.id is not None:
        stmt = stmt.where(ContainerRecord.id != cn.id)
    stmt = stmt.where(ContainerRecord.approval_status.in_(statuses) if statuses
                      else func.coalesce(ContainerRecord.approval_status, "pending") != "rejected")
    return db.scalar(stmt.order_by(ContainerRecord.id).limit(1))


def _duplicate_refusal(cn: ContainerRecord, other: ContainerRecord, approving: bool = False) -> HTTPException:
    direction = "装柜" if (cn.load_type or "unload") == "load" else "卸柜"
    state = {"pending": "待完成", "wh_approved": "仓库已确认", "fin_approved": "财务已确认"}.get(other.approval_status,
                                                                                         other.approval_status)
    what = "不能再审批这一条" if approving else "不能再建一条"
    fix = ("还没拆分，请在「卸柜记录」这一行点「改人员 / 组薪」直接改组员、人数和组薪（改了已确认的记录要重新点「完成」）"
           if not other.is_split_to_timesheet else
           "已经拆分成工时，不能再改：请先在「卸柜记录」驳回它（驳回按钮，写原因）；拆出的工时还没入账的，在「工时」里驳回，"
           "已经入账的请 HR 走工资更正（不能直接删）；再重新建一条")
    return HTTPException(409, f"柜 {cn.container_no}（{cn.warehouse_code}，{cn.work_date}，{direction}）已经有柜记录 "
                              f"{other.cn_no}（{state}），{what}：同一个柜同一天同一装卸方向只能有一条柜记录，"
                              f"否则组薪会发两次、客收会收两次。人员、时间或组薪不对：{other.cn_no} {fix}；两班人分开干的，"
                              "把所有组员记在同一条记录上；确实录重了，请在「卸柜记录」驳回多余的那一条")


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
    return [_enrich(cn, user) for cn in visible[skip:skip + limit]]


@router.get("/duplicates")
def list_duplicate_containers(
    date_from: Optional[date] = Query(None),
    date_to: Optional[date] = Query(None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Read-only check (B2-M7): container records that exist more than once for the same site, container (trimmed, upper
    case), day and direction, rejected ones left out. Records made before the duplicate guard can be such pairs; the
    rows split from them are not paid automatically (services/pay_gate) until the extra record is rejected."""
    if user.role in {"worker", "client"}:
        raise HTTPException(403, "Forbidden")
    wh = func.upper(func.trim(ContainerRecord.warehouse_code))
    no = func.upper(func.trim(ContainerRecord.container_no))
    lt = func.coalesce(ContainerRecord.load_type, literal_column("'unload'"))   # no bind parameter in GROUP BY (PostgreSQL)
    live = func.coalesce(ContainerRecord.approval_status, "pending") != "rejected"
    stmt = select(wh, no, ContainerRecord.work_date, lt).where(live)
    if date_from:
        stmt = stmt.where(ContainerRecord.work_date >= date_from)
    if date_to:
        stmt = stmt.where(ContainerRecord.work_date <= date_to)
    keys = db.execute(stmt.group_by(wh, no, ContainerRecord.work_date, lt).having(func.count(ContainerRecord.id) > 1)
                      .order_by(ContainerRecord.work_date.desc())).all()
    groups = []
    for w, c, d, load_type in keys:
        records = [cn for cn in db.scalars(select(ContainerRecord).where(*_key_conditions(w, c, d, load_type), live)
                                           .order_by(ContainerRecord.id)).all() if _container_in_scope(db, cn, user)]
        if len(records) < 2:
            continue
        groups.append({"warehouse_code": w, "container_no": c, "work_date": d.isoformat(), "load_type": load_type,
                       "records": [{"id": cn.id, "cn_no": cn.cn_no, "approval_status": cn.approval_status,
                                    "is_split_to_timesheet": bool(cn.is_split_to_timesheet), "group_pay": cn.group_pay,
                                    "client_revenue": _revenue(cn, user), "worker_count": len(_worker_ids(cn))}
                                   for cn in records]})
    return {"groups": groups, "total": len(groups),
            "hint": "同一个柜同一天同一装卸方向有多条柜记录（录重了）。这些柜拆出来的卸柜工时不会自动放行工资，"
                    "也可能重复进账单：核对后在「卸柜记录」驳回多余的一条；已经拆分出的多余工时，在「工时」里驳回"}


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
    if (other := _same_container(db, cn)) is not None:   # B2-M7: the same container entered twice
        raise _duplicate_refusal(cn, other)
    db.add(cn)
    db.commit()
    db.refresh(cn)
    return cn


@router.get("/{cn_id}")
def get_container(cn_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    cn = _get_scoped_container(db, cn_id, user)
    return _enrich(cn, user)


class ContainerEdit(ContainerUpdate):
    """PUT body: the editable fields, plus the crew (F-M5) — worker_ids (JSON list of employee ids) and group_size — on a
    record that is not split yet. A record entered without its crew (e.g. a WMS record whose workers were not matched)
    gets its crew here instead of a second record of the same container."""
    worker_ids: Optional[str] = None
    group_size: Optional[int] = Field(None, ge=1, le=100)


def _crew_ids(raw: str) -> list[int]:
    try:
        values = json.loads(raw)
    except (TypeError, ValueError, json.JSONDecodeError):
        values = None
    if not isinstance(values, list) or any(type(v) is not int or v <= 0 for v in values):
        raise HTTPException(422, "组员格式不对：worker_ids 要写成员工 ID 的 JSON 列表，例如 [12, 15]")
    if len(set(values)) != len(values):
        raise HTTPException(422, "组员名单里有重复的人")
    return values


@router.put("/{cn_id}", response_model=ContainerOut)
def update_container(
    cn_id: int, body: ContainerEdit,
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    if user.role not in {"admin", "hr", "wh", "mgr"}:
        raise HTTPException(403, "Forbidden")
    cn = _get_scoped_container(db, cn_id, user)
    if cn.is_split_to_timesheet:
        raise HTTPException(400, "Container already split to timesheets; cannot edit")
    data = body.model_dump(exclude_unset=True)
    if data.get("worker_ids") is not None:
        crew = _crew_ids(data["worker_ids"])
        data["worker_ids"] = json.dumps(crew)
        if "group_size" not in data:
            data["group_size"] = max(len(crew), 1)
    elif "worker_ids" in data:
        data.pop("worker_ids")   # null = unchanged
    if "group_size" in data and data["group_size"] is None:
        data.pop("group_size")
    changes = {k: v for k, v in data.items() if getattr(cn, k) != v}
    for k, v in changes.items():
        setattr(cn, k, v)
    if "worker_ids" in changes:
        # the existing validation of a new record: every worker must be in this account's scope, and so the record
        _validate_assigned_workers(db, cn, user)
        if not _container_in_scope(db, cn, user):
            raise HTTPException(403, "Container is outside the current account scope")
    if "container_no" in changes and (other := _same_container(db, cn)) is not None:   # B2-M7
        raise _duplicate_refusal(cn, other)
    if changes.keys() - {"notes"} and cn.approval_status in {"wh_approved", "fin_approved"}:
        # Approved figures changed: the warehouse has to approve the record again.
        cn.approval_status, cn.wh_approver, cn.wh_approved_at = "pending", None, None
    if changes.keys() & {"worker_ids", "group_size", "group_pay"}:
        db.add(AuditLog(username=user.username, user_display=user.display_name, action="container_crew_update",
                        target_table="container_records", target_id=str(cn.id),
                        detail=json.dumps({"cn_no": cn.cn_no, **{k: changes[k] for k in ("worker_ids", "group_size", "group_pay")
                                                                  if k in changes}}, ensure_ascii=False)))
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
    if (other := _same_container(db, cn, APPROVED)) is not None:   # B2-M7: a second approved record of one container
        raise _duplicate_refusal(cn, other, approving=True)
    cn.video_recorded = body.video_recorded
    cn.approval_status = "wh_approved"
    cn.wh_approver = user.display_name
    cn.wh_approved_at = datetime.utcnow()
    db.commit()
    db.refresh(cn)
    return cn


@router.put("/{cn_id}/reject", response_model=ContainerOut)
def reject_container(
    cn_id: int, reason: str = Body(..., embed=True, min_length=3, max_length=500),
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    """Reject a container record, e.g. the extra one of a container entered twice (B2-M7, /duplicates). A rejected
    record pays nobody automatically and is not billed; rows already split from it stay in 工时 and are rejected there.
    Audited; the reason is kept in the record's notes."""
    if user.role not in {"admin", "wh", "mgr"}:
        raise HTTPException(403, "Forbidden")
    cn = _get_scoped_container(db, cn_id, user)
    if cn.approval_status == "rejected":
        raise HTTPException(409, "这条柜记录已经驳回")
    reason = reason.strip()
    before = cn.approval_status
    cn.approval_status, cn.wh_approver, cn.wh_approved_at = "rejected", None, None
    stamp = f"[驳回 {datetime.utcnow():%Y-%m-%d} {user.display_name}] {reason}"
    cn.notes = f"{cn.notes}\n{stamp}" if cn.notes else stamp
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="container_reject",
                    target_table="container_records", target_id=str(cn.id),
                    detail=json.dumps({"cn_no": cn.cn_no, "container_no": cn.container_no, "before": before,
                                       "split": bool(cn.is_split_to_timesheet), "reason": reason}, ensure_ascii=False)))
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
                                 "请二选一：① 在「卸柜记录」这一行的「拆分方式」点「改成平均」（equal），"
                                 "再点「完成」重新审批，然后拆分；"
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
