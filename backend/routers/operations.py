"""
渊博579 HR V7 — 作业记录 & 绩效 Router
/api/v1/ops

独立模式：作业类型 / 手工录入 / 班组批量录入 / 工人自助报工 / 扫码工位 / Excel 导入
集成模式：WMS (马帮/领星/易仓/通用) API Key 推送 /api/v1/ops/ingest，卸柜记录同步
绩效：效率 / 质量 / 综合分 / 等级 / 计件金额，按员工·供应商·作业·客户·仓库·日期汇总
"""
from __future__ import annotations
import csv
import hashlib
import io
import json
import secrets
from datetime import date, datetime
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile, File, Form, Header, Body
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import select, func, or_
from sqlalchemy.orm import Session
from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.user import User
from backend.models.employee import Employee
from backend.models.warehouse import Warehouse
from backend.models.container import ContainerRecord
from backend.models.operation import OperationType, OperationLog, QualityEvent, OperatorAlias, IngestSource
from backend.schemas.operation import (
    OperationTypeIn, OperationTypeUpdate, OperationLogIn, OperationLogUpdate, OperationBatchIn, IdsIn,
    SelfReportIn, StationScanIn, SyncContainersIn, QualityEventIn, OperatorAliasIn, IngestSourceIn,
    IngestSourceUpdate,
)
from backend.services.ops_ingest import (
    SYSTEM_PRESETS, FIELD_ALIASES, Matcher, apply_match, build_header_map, ingest_records,
    next_op_no, normalize_record, parse_mapping, ensure_operation_verification_cases, normalize_operator_mapping,
    read_tabular_file,
)
from backend.services.emp_no import normalize_emp_no, normalize_name
from backend.services.performance import compute_performance, GROUP_BY_OPTIONS, QUALITY_POINTS
from backend.services.settlement_calc import compute_hours
from backend.services.idempotency import existing_response, record_response
from backend.routers.clock import _resolve_employee
from backend.services.access import (_active_staff_scope_filters, business_date, effective_warehouse_codes, require_employee_access,
                                     require_warehouse_scope, scoped_employee_related, scoped_employees)

router = APIRouter(prefix="/api/v1/ops", tags=["operations"])

READ_ROLES = {"admin", "hr", "mgr", "fin", "wh", "sup", "operations_director", "regional_manager", "warehouse_manager", "team_leader", "ceo", "chair"}
WRITE_ROLES = {"admin", "hr", "mgr", "wh"}
CONFIG_ROLES = {"admin", "hr", "mgr"}

CATEGORIES = ["inbound", "putaway", "picking", "packing", "labeling", "outbound", "returns", "inventory",
              "container", "project", "other"]
UNITS = ["件", "单", "行", "箱", "托", "柜", "m³", "小时"]
EVENT_TYPES = ["mispick", "damage", "missing_scan", "label_error", "safety", "absence", "complaint", "praise"]
SEVERITIES = list(QUALITY_POINTS.keys())
MAX_IMPORT_BYTES = 10 * 1024 * 1024
MAX_INGEST_RECORDS = 5000


def _require(user: User, roles: set) -> None:
    if user.role not in roles:
        raise HTTPException(403, "Forbidden")


def _scope_logs(stmt, user: User, db: Session):
    """Row-level security for operation logs / quality events."""
    model = stmt.column_descriptions[0]["entity"]
    if user.role == "worker":
        emp = _resolve_employee(user, db)
        stmt = stmt.where(model.employee_id == emp.id)
    else:
        stmt = scoped_employee_related(stmt, user, model.employee_id, getattr(model, "warehouse_code", None))
    if user.role == "team_leader":
        from backend.models.domain import StaffScopeAssignment
        scope_filters = _active_staff_scope_filters(user)
        assigned_packages = select(StaffScopeAssignment.work_package_id).where(
            *scope_filters,
            StaffScopeAssignment.staff_role == "team_leader",
            StaffScopeAssignment.scope_type == "work_package",
        )
        if hasattr(model, "work_package_id"):
            stmt = stmt.where(model.work_package_id.in_(assigned_packages))
        else:
            stmt = stmt.where(model.id == -1)
    visible_codes = effective_warehouse_codes(db, user)
    if visible_codes is not None and user.role != "team_leader":
        stmt = stmt.where(
            model.warehouse_code.in_(visible_codes) if visible_codes else model.id == -1
        )
    return stmt


def _get_scoped_log(db: Session, log_id: int, user: User) -> OperationLog:
    log = db.scalar(_scope_logs(select(OperationLog).where(OperationLog.id == log_id), user, db))
    if log is None:
        raise HTTPException(404, "Not found")
    return log


def _check_wh(user: User, warehouse_code: Optional[str], db: Session) -> Optional[str]:
    if not warehouse_code:
        if effective_warehouse_codes(db, user) is not None:
            raise HTTPException(403, "Warehouse-scoped account must specify its warehouse")
        return None
    return require_warehouse_scope(db, user, warehouse_code)


def _parse_date(s: Optional[str], default: date) -> date:
    if not s:
        return default
    try:
        return date.fromisoformat(s)
    except ValueError:
        raise HTTPException(400, f"日期格式错误: {s}")


def _type_dict(t: OperationType, *, include_client_rate: bool = True,
               include_piece_rate: bool = True) -> dict:
    data = {c.name: getattr(t, c.name) for c in OperationType.__table__.columns}
    if not include_client_rate:
        data.pop("client_rate", None)
    if not include_piece_rate:
        data.pop("piece_rate", None)
    return data


def _employee_warehouses(emp: Employee) -> set[str]:
    """Primary and secondary warehouses assigned to an employee."""
    allowed = {emp.primary_warehouse} if emp.primary_warehouse else set()
    try:
        secondary = json.loads(emp.secondary_warehouses or "[]")
    except (TypeError, json.JSONDecodeError):
        secondary = []
    if isinstance(secondary, list):
        allowed.update(str(code) for code in secondary if code)
    return allowed


def _log_dict(l: OperationLog, types: Optional[dict] = None, *, include_efficiency: bool = True) -> dict:
    d = {c.name: getattr(l, c.name) for c in OperationLog.__table__.columns}
    t = (types or {}).get(l.op_type_id)
    if t:
        d["op_name"] = t.name
        d["unit"] = t.unit
        if include_efficiency:
            d["uph"] = round(l.qty / l.hours, 1) if l.hours else None
            d["efficiency"] = round(l.qty / l.hours / t.standard_uph * 100, 1) if (l.hours and t.standard_uph) else None
    return d


def _types_map(db: Session) -> dict:
    return {t.id: t for t in db.scalars(select(OperationType)).all()}


def _new_log(db: Session, emp: Employee, t: OperationType, *, work_date: date, qty: float, user_name: str,
             source: str, hours: float = 0.0, error_qty: float = 0.0, start_time=None, end_time=None,
             warehouse_code=None, client=None, ref_no=None, notes=None) -> OperationLog:
    if not hours and start_time and end_time:
        hours = compute_hours(start_time, end_time)
    log = OperationLog(   # B2-I6: emp_no holds only the normalised number (0.12), also before HR fixes the spelling
        op_no=next_op_no(db), employee_id=emp.id, emp_no=normalize_emp_no(emp.emp_no), emp_name=emp.name,
        supplier_id=emp.supplier_id, op_type_id=t.id, op_code=t.code, op_label=t.name,
        work_date=work_date, warehouse_code=warehouse_code or t.warehouse_code or emp.primary_warehouse,
        client=client or t.client, ref_no=ref_no, qty=qty, error_qty=error_qty, hours=hours or 0.0,
        start_time=start_time, end_time=end_time, source=source, status="pending",
        created_by=user_name, notes=notes,
    )
    db.add(log)
    db.flush()
    return log


# ═════════════════════════════════════════════════════════════════════
#  Meta
# ═════════════════════════════════════════════════════════════════════
@router.get("/meta")
def meta(user: User = Depends(get_current_user)):
    return {
        "systems": {k: v["label"] for k, v in SYSTEM_PRESETS.items()},
        "fields": list(FIELD_ALIASES.keys()),
        "field_aliases": FIELD_ALIASES,
        "categories": CATEGORIES,
        "units": UNITS,
        "event_types": EVENT_TYPES,
        "severities": SEVERITIES,
        "group_by": list(GROUP_BY_OPTIONS),
        "api_scopes": API_SCOPES,
    }


# ═════════════════════════════════════════════════════════════════════
#  作业类型
# ═════════════════════════════════════════════════════════════════════
@router.get("/types")
def list_types(active_only: bool = False, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require(user, READ_ROLES | {"worker"})
    stmt = select(OperationType).order_by(OperationType.category, OperationType.code)
    allowed_warehouses = None
    if user.role == "worker":
        allowed_warehouses = _employee_warehouses(_resolve_employee(user, db))
    elif user.role == "sup":
        employees = db.scalars(scoped_employees(select(Employee), user)).all()
        allowed_warehouses = set().union(*(_employee_warehouses(emp) for emp in employees)) if employees else set()
    else:
        allowed_warehouses = effective_warehouse_codes(db, user)
    if allowed_warehouses is not None:
        stmt = stmt.where(
            or_(OperationType.warehouse_code.is_(None), OperationType.warehouse_code.in_(allowed_warehouses or [""]))
        )
    if active_only or user.role in {"worker", "sup", "wh"}:
        stmt = stmt.where(OperationType.is_active == True)  # noqa: E712
    reveal_client_rate = user.role in {"admin", "hr", "mgr", "fin"}
    reveal_piece_rate = user.role != "wh"
    return [_type_dict(t, include_client_rate=reveal_client_rate,
                       include_piece_rate=reveal_piece_rate) for t in db.scalars(stmt).all()]


def _check_type_scope(db: Session, user: User, warehouse_code: Optional[str]) -> Optional[str]:
    """Warehouse-scoped managers may only configure types of their own warehouses (not global ones)."""
    code = (warehouse_code or "").strip().upper() or None
    if effective_warehouse_codes(db, user) is not None:
        if not code:
            raise HTTPException(403, "仓库账号只能配置本仓库的作业类型")
        require_warehouse_scope(db, user, code)
    return code


@router.post("/types", status_code=201)
def create_type(body: OperationTypeIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require(user, CONFIG_ROLES)
    warehouse_code = _check_type_scope(db, user, body.warehouse_code)
    code = body.code.strip().upper()
    if db.scalar(select(OperationType).where(OperationType.code == code)):
        raise HTTPException(400, f"作业代码已存在: {code}")
    t = OperationType(**{**body.model_dump(), "code": code, "warehouse_code": warehouse_code})
    db.add(t)
    db.commit()
    db.refresh(t)
    return _type_dict(t)


@router.put("/types/{type_id}")
def update_type(type_id: int, body: OperationTypeUpdate, user: User = Depends(get_current_user),
                db: Session = Depends(get_db)):
    _require(user, CONFIG_ROLES)
    t = db.get(OperationType, type_id)
    if t is None:
        raise HTTPException(404, "Not found")
    _check_type_scope(db, user, t.warehouse_code)
    data = body.model_dump(exclude_unset=True)
    if "warehouse_code" in data:
        data["warehouse_code"] = _check_type_scope(db, user, data["warehouse_code"])
    for k, v in data.items():
        setattr(t, k, v)
    db.commit()
    db.refresh(t)
    return _type_dict(t)


@router.delete("/types/{type_id}")
def delete_type(type_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require(user, CONFIG_ROLES)
    t = db.get(OperationType, type_id)
    if t is None:
        raise HTTPException(404, "Not found")
    _check_type_scope(db, user, t.warehouse_code)
    used = db.scalar(select(func.count(OperationLog.id)).where(OperationLog.op_type_id == type_id)) or 0
    if used:
        t.is_active = False  # keep history intact
        db.commit()
        return {"ok": True, "deactivated": True, "used_by": used}
    db.delete(t)
    db.commit()
    return {"ok": True, "deleted": True}


# ═════════════════════════════════════════════════════════════════════
#  作业记录
# ═════════════════════════════════════════════════════════════════════
def _filtered_logs_stmt(user, db, date_from, date_to, status, employee_id, op_type_id, warehouse_code, client,
                        source, supplier_id, q):
    stmt = select(OperationLog)
    stmt = _scope_logs(stmt, user, db)
    if date_from:
        stmt = stmt.where(OperationLog.work_date >= _parse_date(date_from, business_date()))
    if date_to:
        stmt = stmt.where(OperationLog.work_date <= _parse_date(date_to, business_date()))
    if status:
        stmt = stmt.where(OperationLog.status == status)
    if employee_id:
        stmt = stmt.where(OperationLog.employee_id == employee_id)
    if op_type_id:
        stmt = stmt.where(OperationLog.op_type_id == op_type_id)
    if warehouse_code:
        stmt = stmt.where(OperationLog.warehouse_code == warehouse_code)
    if client:
        stmt = stmt.where(OperationLog.client == client)
    if source:
        stmt = stmt.where(OperationLog.source == source)
    if supplier_id:
        stmt = stmt.where(OperationLog.supplier_id == supplier_id)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(OperationLog.emp_name.ilike(like) | OperationLog.ref_no.ilike(like)
                          | OperationLog.operator_ref.ilike(like) | OperationLog.op_no.ilike(like))
    return stmt


@router.get("/performance")
def performance_dashboard(
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    group_by: str = Query("employee", pattern="^(employee|supplier|op_type|client|warehouse|date)$"),
    warehouse_code: Optional[str] = None,
    client: Optional[str] = None,
    supplier_id: Optional[int] = None,
    employee_id: Optional[int] = None,
    confirmed_only: bool = False,
    w_efficiency: float = Query(0.7, ge=0, le=1),
    w_quality: float = Query(0.3, ge=0, le=1),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Internal productivity view uses employer-confirmed ops and booked hours, not client settlement verification."""
    _require(user, (READ_ROLES - {"hr"}) | {"worker"})
    start = _parse_date(date_from, business_date().replace(day=1))
    end = _parse_date(date_to, business_date())
    if end < start:
        raise HTTPException(400, "结束日期不能早于开始日期")
    if (end - start).days > 370:
        raise HTTPException(400, "单次绩效查询最多覆盖 371 天")

    visible = effective_warehouse_codes(db, user)
    if warehouse_code:
        code = _check_wh(user, warehouse_code.strip().upper(), db)
    else:
        code = visible
    employee_ids = None
    if user.role == "worker":
        employee = _resolve_employee(user, db)
        employee_ids = {employee.id}
    elif user.role == "sup" or user.role in {"mgr", "wh", "regional_manager", "warehouse_manager", "team_leader"} or getattr(user, "bound_supplier_id", None) or getattr(user, "bound_biz_line", None):
        employee_ids = set(db.scalars(scoped_employees(select(Employee.id), user)).all())

    if employee_id and user.role == "worker" and employee_id not in employee_ids:
        raise HTTPException(403, "员工数据超出账号范围")

    rows = compute_performance(
        db, start, end, group_by=group_by, warehouse_code=code, client=client,
        supplier_id=supplier_id, employee_id=employee_id, employee_ids=employee_ids,
        confirmed_only=confirmed_only, w_efficiency=w_efficiency, w_quality=w_quality,
        tripartite_verified_only=False,
    )
    total_qty = sum(float(row.get("qty") or 0) for row in rows)
    total_hours = sum(float(row.get("total_hours") or 0) for row in rows)
    total_error = sum(float(row.get("error_qty") or 0) for row in rows)
    measured_hours = sum(float(row.get("measured_hours") or 0) for row in rows)
    earned_hours = sum(float(row.get("earned_hours") or 0) for row in rows)
    scored = [float(row["score"]) for row in rows if row.get("score") is not None]
    grades = {grade: sum(1 for row in rows if row.get("grade") == grade) for grade in ("A", "B", "C", "D", "-")}
    money_access = user.role in {"admin", "fin", "ceo", "chair"}
    if not money_access:
        for row in rows:
            row.pop("client_amount", None)
            row.pop("piece_amount", None)
            row.pop("customer_chargebacks", None)
    total_piece_amount = round(sum(float(row.get("piece_amount") or 0) for row in rows), 2) if money_access else None
    rows.sort(key=lambda row: float(row.get("score") or -1), reverse=True)
    for rank, row in enumerate(rows, 1):
        row["rank"] = rank
    return {
        "date_from": start.isoformat(), "date_to": end.isoformat(), "group_by": group_by,
        "summary": {"groups": len(rows), "qty": round(total_qty, 2), "total_hours": round(total_hours, 2),
                    "uph": round(total_qty / total_hours, 2) if total_hours else None,
                    "avg_efficiency": round(earned_hours / measured_hours * 100, 1) if measured_hours else None,
                    "avg_score": round(sum(scored) / len(scored), 1) if scored else None,
                    "piece_amount": total_piece_amount, "grades": grades,
                    "error_qty": round(total_error, 2),
                    "error_rate": round(total_error / total_qty * 100, 2) if total_qty else 0},
        "rows": rows,
        "scope": sorted(visible) if visible is not None else "global",
        "hours_basis": "employer-approved timesheets / internally confirmed operation logs",
        "client_settlement_verification_required": False,
    }


@router.get("/logs")
def list_logs(
    date_from: Optional[str] = None, date_to: Optional[str] = None, status: Optional[str] = None,
    employee_id: Optional[int] = None, op_type_id: Optional[int] = None, warehouse_code: Optional[str] = None,
    client: Optional[str] = None, source: Optional[str] = None, supplier_id: Optional[int] = None,
    q: Optional[str] = None, skip: int = 0, limit: int = Query(300, le=2000),
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    stmt = _filtered_logs_stmt(user, db, date_from, date_to, status, employee_id, op_type_id, warehouse_code,
                               client, source, supplier_id, q)
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    items = db.scalars(stmt.order_by(OperationLog.work_date.desc(), OperationLog.id.desc())
                       .offset(skip).limit(limit)).all()
    types = _types_map(db)
    return {"total": total, "items": [_log_dict(l, types, include_efficiency=user.role != "hr") for l in items]}


@router.get("/logs/export")
def export_logs(
    date_from: Optional[str] = None, date_to: Optional[str] = None, status: Optional[str] = None,
    employee_id: Optional[int] = None, op_type_id: Optional[int] = None, warehouse_code: Optional[str] = None,
    client: Optional[str] = None, source: Optional[str] = None, supplier_id: Optional[int] = None,
    q: Optional[str] = None, user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    stmt = _filtered_logs_stmt(user, db, date_from, date_to, status, employee_id, op_type_id, warehouse_code,
                               client, source, supplier_id, q)
    types = _types_map(db)
    buf = io.StringIO()
    w = csv.writer(buf)
    headers = ["op_no", "work_date", "emp_no", "emp_name", "operator_ref", "op_code", "op_name", "unit", "qty",
               "error_qty", "hours"]
    if user.role != "hr":
        headers.extend(["uph", "efficiency_%"])
    headers.extend(["warehouse_code", "client", "ref_no", "source", "source_system", "status", "notes"])
    w.writerow(headers)
    for l in db.scalars(stmt.order_by(OperationLog.work_date, OperationLog.id)).all():
        d = _log_dict(l, types, include_efficiency=user.role != "hr")
        values = [l.op_no, l.work_date, l.emp_no, l.emp_name, l.operator_ref, l.op_code, d.get("op_name"),
                  d.get("unit"), l.qty, l.error_qty, l.hours]
        if user.role != "hr":
            values.extend([d.get("uph"), d.get("efficiency")])
        values.extend([l.warehouse_code, l.client, l.ref_no, l.source, l.source_system, l.status, l.notes])
        w.writerow(values)
    return StreamingResponse(io.BytesIO(buf.getvalue().encode("utf-8-sig")), media_type="text/csv",
                             headers={"Content-Disposition": "attachment; filename=operation_logs.csv"})


@router.post("/logs", status_code=201)
def create_log(body: OperationLogIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require(user, WRITE_ROLES)
    emp = require_employee_access(db, body.employee_id, user)
    t = db.get(OperationType, body.op_type_id)
    if t is None:
        raise HTTPException(404, "员工或作业类型不存在")
    wh = body.warehouse_code or user.bound_warehouse or emp.primary_warehouse
    wh = _check_wh(user, wh, db)
    if t.warehouse_code and t.warehouse_code != wh:
        raise HTTPException(400, "Operation type belongs to another warehouse")
    log = _new_log(db, emp, t, work_date=body.work_date, qty=body.qty, hours=body.hours, error_qty=body.error_qty,
                   start_time=body.start_time, end_time=body.end_time,
                   warehouse_code=wh,
                   client=body.client, ref_no=body.ref_no, notes=body.notes, user_name=user.display_name,
                   source="manual")
    ensure_operation_verification_cases(db, log, created_by=user.id)
    db.commit()
    return _log_dict(log, {t.id: t}, include_efficiency=user.role != "hr")


@router.post("/logs/batch", status_code=201)
def create_logs_batch(body: OperationBatchIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require(user, WRITE_ROLES)
    t = db.get(OperationType, body.op_type_id)
    if t is None:
        raise HTTPException(404, "作业类型不存在")
    created = []
    for e in body.entries:
        if e.qty <= 0 and e.hours <= 0:
            continue
        try:
            emp = require_employee_access(db, e.employee_id, user)
        except HTTPException:
            continue
        wh = body.warehouse_code or user.bound_warehouse or emp.primary_warehouse
        wh = _check_wh(user, wh, db)
        if t.warehouse_code and t.warehouse_code != wh:
            raise HTTPException(400, "Operation type belongs to another warehouse")
        log = _new_log(db, emp, t, work_date=body.work_date, qty=e.qty, hours=e.hours, error_qty=e.error_qty,
                       warehouse_code=wh, client=body.client, ref_no=body.ref_no, user_name=user.display_name,
                       source="manual")
        created.append(log)
    for log in created:
        ensure_operation_verification_cases(db, log, created_by=user.id)
    db.commit()
    return {"created": len(created), "op_nos": [log.op_no for log in created]}


@router.put("/logs/{log_id}")
def update_log(log_id: int, body: OperationLogUpdate, user: User = Depends(get_current_user),
               db: Session = Depends(get_db)):
    _require(user, WRITE_ROLES)
    log = _get_scoped_log(db, log_id, user)
    _check_wh(user, log.warehouse_code, db)
    if log.status == "confirmed" and user.role not in {"admin", "mgr"}:
        raise HTTPException(400, "已确认记录仅管理员/运营经理可修改")
    data = body.model_dump(exclude_unset=True)
    target_warehouse = _check_wh(user, data.get("warehouse_code", log.warehouse_code), db)
    if "employee_id" in data:
        emp = require_employee_access(db, data.pop("employee_id"), user)
        log.employee_id, log.emp_no, log.emp_name, log.supplier_id = (emp.id, normalize_emp_no(emp.emp_no), emp.name,
                                                                      emp.supplier_id)   # B2-I6: normalised
    if "op_type_id" in data:
        t = db.get(OperationType, data.pop("op_type_id"))
        if t is None:
            raise HTTPException(404, "作业类型不存在")
        log.op_type_id, log.op_code, log.op_label = t.id, t.code, t.name
    type_id = data.get("op_type_id", log.op_type_id)
    t_for_log = db.get(OperationType, type_id) if type_id else None
    if t_for_log and t_for_log.warehouse_code and t_for_log.warehouse_code != target_warehouse:
        raise HTTPException(400, "Operation type belongs to another warehouse")
    for k, v in data.items():
        setattr(log, k, v)
    if ("start_time" in data or "end_time" in data) and "hours" not in data and log.start_time and log.end_time:
        log.hours = compute_hours(log.start_time, log.end_time)
    if log.status == "unmatched" and log.employee_id and log.op_type_id:
        log.status, log.match_issue = "pending", None
    ensure_operation_verification_cases(db, log, created_by=user.id)
    db.commit()
    return _log_dict(log, _types_map(db), include_efficiency=user.role != "hr")


def _hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


API_SCOPES = {"ops:write": "推送作业记录", "containers:write": "推送卸柜记录", "employees:read": "读取人员信息"}


def source_scopes(s: IngestSource) -> list[str]:
    return [x for x in (s.scopes or "ops:write").split(",") if x]


def _source_operator_mapping(source: IngestSource) -> dict[str, str]:
    try:
        return normalize_operator_mapping(json.loads(source.operator_mapping or "{}"))
    except (json.JSONDecodeError, ValueError) as exc:
        raise HTTPException(422, "接入源的操作员映射无效，请修正后再推送") from exc


def _employee_name_keys(db: Session) -> set[str]:
    """Every employee's normalised name (services/emp_no.normalize_name)."""
    return {normalize_name(n) for n in db.scalars(select(Employee.name)).all() if n}


def _refuse_name_alias(db: Session, aliases) -> None:
    """0.12 (B 2.8): an alias is an external account ID (WMS account, the client system's login), never a name — a name
    alias would silently hand a later namesake's records to the first person (H03). 422 when one equals any employee's
    normalised name."""
    names = _employee_name_keys(db)
    named = sorted({str(a) for a in aliases if normalize_name(a) in names})
    if named:
        raise HTTPException(422, "别名不能是员工姓名（" + "、".join(named[:10]) + "）：只能填外部账号 ID（WMS 账号、甲方系统登录名）。"
                                 "只有姓名的记录请在「待确认的人」里按候选人逐条确认")


def _validate_operator_mapping(db: Session, warehouse_code: str, mapping, previous: Optional[dict] = None) -> dict[str, str]:
    try:
        normalized = normalize_operator_mapping(mapping)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if not normalized:
        return {}
    # 0.12: the employee numbers compared normalised on both sides; a new account key must not be a person's name
    allowed_emp_nos = {normalize_emp_no(n) for n in db.scalars(select(Employee.emp_no).where(
        Employee.emp_no.is_not(None),
        or_(
            Employee.primary_warehouse == warehouse_code,
            Employee.secondary_warehouses.like(f'%"{warehouse_code}"%'),
        ),
    )).all()}
    invalid = sorted(set(normalized.values()) - allowed_emp_nos)
    if invalid:
        raise HTTPException(422, "操作员映射员工必须属于接入源绑定仓库：" + ", ".join(invalid[:20]))
    _refuse_name_alias(db, set(normalized) - set(previous or {}))
    return normalized


def _scopes_str(scopes: list[str]) -> str:
    bad = [x for x in scopes if x not in API_SCOPES]
    if bad or not scopes:
        raise HTTPException(400, f"权限范围无效：{', '.join(bad) or '至少选择一项'}")
    return ",".join(dict.fromkeys(scopes))


def authenticate_source(db: Session, x_api_key: Optional[str], scope: Optional[str]) -> IngestSource:
    """校验 X-API-Key 并检查权限范围（供 /ops/ingest 与 /api/v1/ext/* 共用）。"""
    if not x_api_key:
        raise HTTPException(401, "Missing X-API-Key")
    src = db.scalar(select(IngestSource).where(IngestSource.key_hash == _hash_key(x_api_key)))
    if src is None or not src.enabled:
        raise HTTPException(401, "Invalid or disabled API key")
    if scope and scope not in source_scopes(src):
        raise HTTPException(403, f"API key 没有权限：{scope}")
    if scope:
        warehouse_code = (src.default_warehouse or "").strip().upper()
        if not warehouse_code or not db.scalar(select(Warehouse.code).where(Warehouse.code == warehouse_code)):
            raise HTTPException(403, "接入源必须绑定一个有效仓库")
    return src


CLOSED_PLACEMENT_STATES = ("completed", "cancelled")


def _berlin_day(moment: Optional[datetime]) -> Optional[date]:
    """A stored UTC timestamp (naive) as the operational day in Europe/Berlin (services/access.business_date)."""
    if moment is None:
        return None
    from datetime import timezone
    from zoneinfo import ZoneInfo
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(ZoneInfo("Europe/Berlin")).date()


def _closing_days(db: Session, rows: list) -> dict[int, date]:
    """The day each completed / cancelled placement without an end date was closed: the staffing audit entry that set
    the closed status (start of the last run of closed entries — a later edit of a closed placement does not move it),
    else, with no such entry (rows written before the audit or outside staffing), the day it was created. Europe/Berlin.
    WorkAssignment has no updated_at; staffing now always writes the end date when it closes a placement, so this only
    caps older rows."""
    if not rows:
        return {}
    from backend.models.audit_log import AuditLog
    ids = {str(row.id): row for row in rows}
    closed_since: dict[str, Optional[datetime]] = {}
    for target_id, detail, created_at in db.execute(select(AuditLog.target_id, AuditLog.detail, AuditLog.created_at).where(
            AuditLog.target_table == "work_assignments", AuditLog.target_id.in_(list(ids)),
            AuditLog.action.in_(("staffing.assignment.create", "staffing.assignment.update")))
            .order_by(AuditLog.created_at, AuditLog.id)).all():
        status = (detail or "").rsplit("status=", 1)[-1].strip() if "status=" in (detail or "") else ""
        if status in CLOSED_PLACEMENT_STATES:
            closed_since.setdefault(target_id, created_at)
        else:
            closed_since.pop(target_id, None)   # re-opened: a later close starts a new run
    return {row.id: _berlin_day(closed_since.get(key)) or _berlin_day(row.created_at) or row.effective_from
            for key, row in ids.items()}


def _placement_windows(db: Session, warehouse_code: str) -> dict[int, list[tuple[date, Optional[date], int, int]]]:
    """Placements (WorkAssignment) at this warehouse, per employee: (from, until, assignment id, work package id). A
    person placed here only through a work package — not home / secondary warehouse — passes the WMS gate (the downlink
    roster uses employee_site_codes), so their pushed records must be taken for the days the placement covers, not
    rejected inside an HTTP 200 (the WMS outbox treated them as sent: silent loss of piece records). A completed
    placement still covers its past days (late pushes); a cancelled one never did. A completed placement without an end
    date ends on the day it was completed (_closing_days), never open-ended."""
    from backend.models.domain import WorkAssignment
    rows = db.execute(select(
            WorkAssignment.id, WorkAssignment.employee_id, WorkAssignment.work_package_id, WorkAssignment.effective_from,
            WorkAssignment.effective_until, WorkAssignment.status, WorkAssignment.created_at).where(
            func.upper(WorkAssignment.warehouse_code) == warehouse_code.strip().upper(),
            WorkAssignment.status.in_(("planned", "active", "completed")))).all()
    closing = _closing_days(db, [r for r in rows if r.status in CLOSED_PLACEMENT_STATES and r.effective_until is None])
    windows: dict[int, list[tuple[date, Optional[date], int, int]]] = {}
    for row in rows:
        until = row.effective_until if row.effective_until is not None else closing.get(row.id)
        windows.setdefault(row.employee_id, []).append((row.effective_from, until, row.id, row.work_package_id))
    return windows


def _site_packages(db: Session, warehouse_code: str) -> list[tuple[int, date, Optional[date]]]:
    """Work packages that run or ran at this warehouse (not draft / cancelled): (id, from, until). A home worker of a
    site where another package runs may be doing that package's work, so their record is not tied to a placement."""
    from backend.models.domain import WorkPackage
    return [tuple(r) for r in db.execute(select(WorkPackage.id, WorkPackage.effective_from, WorkPackage.effective_until).where(
        func.upper(WorkPackage.warehouse_code) == warehouse_code.strip().upper(),
        WorkPackage.status.in_(("active", "paused", "completed")))).all()]


@router.post("/ingest")
def ingest(
    payload: dict | list = Body(...),
    x_api_key: Optional[str] = Header(None),
    dry_run: bool = Query(False),
    db: Session = Depends(get_db),
):
    """
    外部系统推送作业记录。Header: X-API-Key: <key>
    Body: {"records": [ {...}, ... ]} 或直接数组。字段名可用中/英/德常见列名，或在接入源上配置 field_mapping。
    以 external_ref（作业单号/任务ID）做幂等，重复推送自动跳过。
    """
    src = authenticate_source(db, x_api_key, "ops:write")
    records = payload.get("records") if isinstance(payload, dict) else payload
    if not isinstance(records, list) or not all(isinstance(r, dict) for r in records):
        raise HTTPException(400, "records must be a list of objects")
    if len(records) > MAX_INGEST_RECORDS:
        raise HTTPException(413, f"单次最多 {MAX_INGEST_RECORDS} 条")
    source_warehouse = src.default_warehouse.strip().upper()
    headers = []
    for record in records[:50]:
        for key in record:
            if key not in headers:
                headers.append(key)
    header_map = build_header_map(headers, src.system, parse_mapping(src.field_mapping))
    operator_mapping = _source_operator_mapping(src)
    matcher = Matcher(db, src.system, operator_mapping=operator_mapping)
    for index, record in enumerate(records, 1):
        normalized = normalize_record(record, header_map)
        if not normalized["external_ref"]:
            raise HTTPException(422, f"第 {index} 行缺少稳定的 external_ref，无法安全去重")
        record_warehouse = normalized["warehouse_code"]
        if record_warehouse and record_warehouse.strip().upper() != source_warehouse:
            raise HTTPException(400, f"第 {index} 行仓库与接入源绑定仓库不符")
        op_type = matcher.op_type(normalized["op"], normalized["client"])
        if op_type and op_type.warehouse_code and op_type.warehouse_code != source_warehouse:
            raise HTTPException(400, f"第 {index} 行作业类型不属于接入源绑定仓库")
    allowed_employee_ids = db.scalars(
        select(Employee.id).where(
            or_(
                Employee.primary_warehouse == source_warehouse,
                Employee.secondary_warehouses.like(f'%"{source_warehouse}"%'),
            )
        )
    ).all()
    result = ingest_records(
        db, records, source="api", system=src.system, field_mapping=parse_mapping(src.field_mapping),
        operator_mapping=operator_mapping, dedupe_namespace=f"{src.id}:{src.system}:{source_warehouse}",
        ingest_source_id=src.id, default_warehouse=source_warehouse, default_client=src.default_client,
        auto_confirm=False, created_by=f"API:{src.name}", dry_run=dry_run,
        allowed_employee_ids=allowed_employee_ids, placement_windows=_placement_windows(db, source_warehouse),
        site_packages=_site_packages(db, source_warehouse),
    )
    if dry_run:
        db.rollback()
    else:
        src.last_used_at = datetime.utcnow()
        src.total_received = (src.total_received or 0) + result["created"]
        db.commit()
    return result


def _source_dict(s: IngestSource) -> dict:
    return {
        "id": s.id, "name": s.name, "system": s.system, "key_prefix": s.key_prefix,
        "default_warehouse": s.default_warehouse, "default_client": s.default_client,
        "field_mapping": parse_mapping(s.field_mapping), "operator_mapping": _source_operator_mapping(s),
        "auto_confirm": False, "enabled": s.enabled,
        "last_used_at": s.last_used_at, "total_received": s.total_received, "created_at": s.created_at,
        "scopes": source_scopes(s),
    }


def _new_key() -> str:
    return "ybk_" + secrets.token_urlsafe(32)


@router.get("/sources")
def list_sources(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require(user, {"admin"})
    return [_source_dict(s) for s in db.scalars(select(IngestSource).order_by(IngestSource.id)).all()]


@router.post("/sources", status_code=201)
def create_source(body: IngestSourceIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require(user, {"admin"})
    if body.system not in SYSTEM_PRESETS:
        raise HTTPException(400, f"未知系统: {body.system}")
    default_warehouse = (body.default_warehouse or "").strip().upper()
    if not default_warehouse or not db.scalar(select(Warehouse.code).where(Warehouse.code == default_warehouse)):
        raise HTTPException(400, "接入源必须绑定一个有效仓库")
    if body.auto_confirm:
        raise HTTPException(422, "WMS 推送不能代替工人、甲方和公司三方核验")
    operator_mapping = _validate_operator_mapping(db, default_warehouse, body.operator_mapping)
    key = _new_key()
    data = body.model_dump()
    data["default_warehouse"] = default_warehouse
    data["field_mapping"] = json.dumps(body.field_mapping, ensure_ascii=False) if body.field_mapping else None
    data["operator_mapping"] = json.dumps(operator_mapping, ensure_ascii=False) if operator_mapping else None
    data["auto_confirm"] = False
    data["scopes"] = _scopes_str(body.scopes)
    s = IngestSource(**data, key_prefix=key[:10], key_hash=_hash_key(key))
    db.add(s)
    db.commit()
    db.refresh(s)
    return {**_source_dict(s), "api_key": key}


@router.put("/sources/{source_id}")
def update_source(source_id: int, body: IngestSourceUpdate, user: User = Depends(get_current_user),
                  db: Session = Depends(get_db)):
    _require(user, {"admin"})
    s = db.get(IngestSource, source_id)
    if s is None:
        raise HTTPException(404, "Not found")
    data = body.model_dump(exclude_unset=True)
    if "system" in data and data["system"] not in SYSTEM_PRESETS:
        raise HTTPException(400, f"未知系统: {data['system']}")
    has_history = bool(
        db.scalar(select(OperationLog.id).where(OperationLog.ingest_source_id == s.id).limit(1))
        or db.scalar(select(ContainerRecord.id).where(ContainerRecord.ingest_source_id == s.id).limit(1))
        or db.scalar(select(OperationLog.id).where(
            OperationLog.source == "api", OperationLog.source_system == s.system,
            OperationLog.warehouse_code == s.default_warehouse,
        ).limit(1))
        or db.scalar(select(ContainerRecord.id).where(
            ContainerRecord.source_system == s.system,
            ContainerRecord.warehouse_code == s.default_warehouse,
        ).limit(1))
    )
    if has_history and (
        data.get("system", s.system) != s.system
        or str(data.get("default_warehouse", s.default_warehouse) or "").strip().upper() != s.default_warehouse
    ):
        raise HTTPException(409, "已有历史记录，接入源的系统和默认仓库不可变；请为新仓库/系统另建接入源")
    if data.get("auto_confirm") is True:
        raise HTTPException(422, "WMS 推送不能代替工人、甲方和公司三方核验")
    default_warehouse = (data.get("default_warehouse", s.default_warehouse) or "").strip().upper()
    if data.get("enabled", s.enabled) and (
        not default_warehouse or not db.scalar(select(Warehouse.code).where(Warehouse.code == default_warehouse))
    ):
        raise HTTPException(400, "启用的接入源必须绑定一个有效仓库")
    if "default_warehouse" in data:
        data["default_warehouse"] = default_warehouse
    if "field_mapping" in data:
        data["field_mapping"] = json.dumps(data["field_mapping"], ensure_ascii=False) if data["field_mapping"] else None
    if "operator_mapping" in data or "default_warehouse" in data:
        operator_mapping = _validate_operator_mapping(
            db, default_warehouse, data.get("operator_mapping", _source_operator_mapping(s)), _source_operator_mapping(s)
        )
        data["operator_mapping"] = json.dumps(operator_mapping, ensure_ascii=False) if operator_mapping else None
    data["auto_confirm"] = False
    if "scopes" in data:
        data["scopes"] = _scopes_str(data["scopes"] or [])
    for k, v in data.items():
        setattr(s, k, v)
    db.commit()
    return _source_dict(s)


@router.post("/sources/{source_id}/rotate")
def rotate_source_key(source_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require(user, {"admin"})
    s = db.get(IngestSource, source_id)
    if s is None:
        raise HTTPException(404, "Not found")
    key = _new_key()
    s.key_prefix, s.key_hash = key[:10], _hash_key(key)
    db.commit()
    return {**_source_dict(s), "api_key": key}


@router.delete("/sources/{source_id}")
def delete_source(source_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require(user, {"admin"})
    s = db.get(IngestSource, source_id)
    if s is None:
        raise HTTPException(404, "Not found")
    has_operations = db.scalar(select(OperationLog.id).where(OperationLog.ingest_source_id == s.id).limit(1))
    has_containers = db.scalar(select(ContainerRecord.id).where(ContainerRecord.ingest_source_id == s.id).limit(1))
    has_legacy_operations = db.scalar(select(OperationLog.id).where(
        OperationLog.source == "api", OperationLog.source_system == s.system,
        OperationLog.warehouse_code == s.default_warehouse,
    ).limit(1))
    has_legacy_containers = db.scalar(select(ContainerRecord.id).where(
        ContainerRecord.source_system == s.system,
        ContainerRecord.warehouse_code == s.default_warehouse,
    ).limit(1))
    if has_operations or has_containers or has_legacy_operations or has_legacy_containers:
        raise HTTPException(409, "该接入源已有作业或卸柜记录，请停用而非删除，以保留历史映射")
    db.delete(s)
    db.commit()
    return {"ok": True}


# ═════════════════════════════════════════════════════════════════════
#  操作员账号映射
# ═════════════════════════════════════════════════════════════════════

# UI-backed workflows restored from the last complete operations router.
def _bulk_status(db: Session, user: User, ids: list[int], status: str, reason: Optional[str] = None) -> dict:
    """Confirm or reject operation logs. Unmatched rows cannot be decided; a confirmed row can only be
    rejected by admin/operations management and with a reason; nobody confirms rows they entered."""
    _require(user, WRITE_ROLES)
    if status == "rejected" and not (reason or "").strip():
        raise HTTPException(400, "驳回必须填写原因")
    stmt = _scope_logs(select(OperationLog).where(OperationLog.id.in_(ids or [-1])), user, db)
    n, skipped, blocked = 0, 0, 0
    for log in db.scalars(stmt).all():
        if log.status == "unmatched" or log.status == status:
            skipped += 1
            continue
        if log.status == "confirmed" and user.role not in {"admin", "mgr"}:
            blocked += 1
            continue
        if status == "confirmed" and log.created_by and log.created_by == user.display_name \
                and log.source in {"manual", "terminal_scan"}:
            blocked += 1  # four-eyes: the person who entered the row does not confirm it
            continue
        log.status = status
        log.confirmed_by = user.display_name
        log.confirmed_at = datetime.utcnow()
        if reason:
            log.notes = ((log.notes + " | ") if log.notes else "") + f"驳回: {reason.strip()}"
        n += 1
    db.commit()
    return {"updated": n, "skipped_unmatched": skipped, "blocked": blocked}



def _container_op_code(container_type: str, load_type: str) -> str:
    size = {"20GP": "20", "40GP": "40", "40HC": "40", "45HC": "45", "LKW": "LKW"}.get(container_type, container_type)
    return f"CNT_{'L' if load_type == 'load' else 'U'}{size}"



def _perf(user: User, db: Session, date_from, date_to, group_by, warehouse_code, client, supplier_id, employee_id,
          confirmed_only, w_efficiency, w_quality):
    _require(user, (READ_ROLES - {"hr"}) | {"worker"})
    today = business_date()
    df = _parse_date(date_from, today.replace(day=1))
    dt = _parse_date(date_to, today)
    allowed_warehouses = None
    if user.role == "worker":
        emp = _resolve_employee(user, db)
        employee_ids = [emp.id]
        allowed_warehouses = _employee_warehouses(emp)
    else:
        employee_ids = db.scalars(scoped_employees(select(Employee.id), user)).all()
        allowed_warehouses = effective_warehouse_codes(db, user)
    if allowed_warehouses is not None:
        if warehouse_code and warehouse_code not in allowed_warehouses:
            raise HTTPException(403, "Warehouse scope violation")
        warehouse_code = warehouse_code or list(allowed_warehouses)
    return compute_performance(
        db, df, dt, group_by=group_by, warehouse_code=warehouse_code, client=client, supplier_id=supplier_id,
        employee_id=employee_id, employee_ids=employee_ids, confirmed_only=confirmed_only,
        w_efficiency=w_efficiency, w_quality=w_quality,
    )



@router.delete("/logs/{log_id}")
def delete_log(log_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require(user, WRITE_ROLES)
    log = _get_scoped_log(db, log_id, user)
    _check_wh(user, log.warehouse_code, db)
    if log.status == "confirmed":
        raise HTTPException(409, "已确认记录不能删除，请驳回并注明原因（保留留痕）")
    db.delete(log)
    db.commit()
    return {"ok": True}



@router.post("/logs/confirm")
def confirm_logs(body: IdsIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _bulk_status(db, user, body.ids, "confirmed")



@router.post("/logs/reject")
def reject_logs(body: IdsIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _bulk_status(db, user, body.ids, "rejected", body.reason)



@router.post("/logs/rematch")
def rematch_logs(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """补充员工映射/作业类型后，重新匹配所有 unmatched 记录。

    A person this re-match attaches to a row that had none is admitted by the rule that row's way in applies:
      · a row of an ingest source (F-I1): that source's own admission rule, the one operations.ingest applied — the
        source's warehouse is the person's current primary or secondary warehouse (ingest's allowed_employee_ids), one of
        their placements there covers the work date (a completed one too, as the ingest takes late pushes), or it was
        their site that day by sites.match_sites (before the switch 「只凭驻场进场」 also the warehouse of that day's
        contract, so a record from before a transfer still matches — B2-P12 / plan 2.6); otherwise
        「员工映射不属于接入源绑定仓库」. The account's data scope is not applied to it: the ingest never did;
      · a row without an ingest source (file import, manual): the person is in the account's data scope or placed at the
        row's warehouse on the work date — the file import refuses exactly the others (B2-I3); otherwise
        「员工不在当前账户的数据范围内」.
    A refused row goes back to unmatched without a person. A row that already had its person keeps it: that was
    decided when it was booked (the ingest admitted it) or by HR."""
    from backend.services.ops_ingest import _placed_on, name_aliases, site_of_the_day, source_home
    _require(user, WRITE_ROLES)
    # 0.12: also the records without a person (in the account's warehouses) — they were never re-matched before
    logs = _open_rows(db, user, OperationLog.status == "unmatched")
    matchers: dict = {}
    shared: dict = {}   # F-I3: the employee-wide indexes of the matchers, read once for this request
    sources: dict[int, IngestSource] = {}
    windows: dict[str, dict] = {}
    scope_ids: Optional[set[int]] = None
    fixed = 0
    verification_cases_created = 0

    def placed_at(code: Optional[str], employee_id: int, day: date) -> bool:
        code = (code or "").strip().upper()
        if not code:
            return False
        if code not in windows:
            windows[code] = _placement_windows(db, code)
        return _placed_on(windows[code], employee_id, day)

    for log in logs:
        source_id = log.ingest_source_id
        if source_id and source_id not in sources:
            sources[source_id] = db.get(IngestSource, source_id)
        source_config = sources.get(source_id) if source_id else None
        operator_mapping = _source_operator_mapping(source_config) if source_config else None
        cache_key = (log.source_system or "generic", source_id)
        if cache_key not in matchers:
            matchers[cache_key] = Matcher(
                db, log.source_system or "generic", operator_mapping=operator_mapping, shared=shared
            )
        m = matchers[cache_key]
        before = (log.employee_id, log.emp_no, log.emp_name, log.supplier_id)
        apply_match(log, m)
        refusal = None
        if before[0] is None and log.employee_id is not None:
            if source_config is not None:
                source_warehouse = (source_config.default_warehouse or "").strip().upper()
                if not (source_home(db, log.employee_id, source_warehouse)
                        or placed_at(source_warehouse, log.employee_id, log.work_date)
                        or site_of_the_day(db, log.employee_id, log.work_date, source_warehouse)):
                    refusal = "员工映射不属于接入源绑定仓库"
            else:
                if scope_ids is None:
                    scope_ids = set(db.scalars(scoped_employees(select(Employee.id), user)).all())
                if log.employee_id not in scope_ids and not placed_at(log.warehouse_code, log.employee_id, log.work_date):
                    refusal = "员工不在当前账户的数据范围内"
        if refusal is not None:
            op_issue = log.match_issue if log.op_type_id is None and log.match_issue else None
            log.employee_id, log.emp_no, log.emp_name, log.supplier_id = before
            log.status = "unmatched"
            log.match_issue = (refusal + (f"; {op_issue}" if op_issue else ""))[:200]
        if log.status != "unmatched":
            fixed += 1
            verification_cases_created += ensure_operation_verification_cases(db, log, created_by=user.id)
    db.commit()
    # B2-I4: aliases that are an employee's name are no longer used to match; HR converts or deletes them (only the
    # aliases of the account's own employees, as in list_aliases)
    listed_aliases = []
    if user.role in CONFIG_ROLES:
        if scope_ids is None:
            scope_ids = set(db.scalars(scoped_employees(select(Employee.id), user)).all())
        listed_aliases = [a for a in name_aliases(db, shared) if a["employee_id"] in scope_ids]
    return {"checked": len(logs), "matched": fixed, "still_unmatched": len(logs) - fixed,
            "verification_cases_created": verification_cases_created, "name_aliases": listed_aliases}


# ═════════════════════════════════════════════════════════════════════
#  工人自助报工 / 扫码工位
# ═════════════════════════════════════════════════════════════════════

@router.post("/station", status_code=201)
def station_scan(
    body: StationScanIn,
    idempotency_key: Optional[str] = Header(None, alias="X-Idempotency-Key"),
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    """扫码工位（平板/扫码枪）：班组长终端登录后连续扫 工牌 → 作业条码 → 数量"""
    _require(user, WRITE_ROLES)
    payload = body.model_dump(mode="json")
    previous = existing_response(db, user.username, "ops.station", idempotency_key, payload)
    if previous is not None:
        return previous
    m = Matcher(db, "*")
    emp = m.employee(body.badge.strip(), body.badge.strip())
    if emp is None:
        raise HTTPException(404, f"工牌未识别: {body.badge}")
    emp = require_employee_access(db, emp.id, user)
    t = m.op_type(body.op_code)
    if t is None:
        raise HTTPException(404, f"作业条码未识别: {body.op_code}")
    wh = body.warehouse_code or user.bound_warehouse or emp.primary_warehouse
    wh = _check_wh(user, wh, db)
    if t.warehouse_code and t.warehouse_code != wh:
        raise HTTPException(400, "Operation type belongs to another warehouse")
    log = _new_log(db, emp, t, work_date=body.work_date or business_date(), qty=body.qty, ref_no=body.ref_no, warehouse_code=wh,
                   user_name=user.display_name, source="terminal_scan")
    ensure_operation_verification_cases(db, log, created_by=user.id)
    response = {"ok": True, "emp_name": emp.name, "op_name": t.name, "qty": log.qty, "op_no": log.op_no}
    record_response(db, user.username, "ops.station", idempotency_key, payload, response)
    db.commit()
    return response


# ═════════════════════════════════════════════════════════════════════
#  导入 (Excel/CSV) & 卸柜同步
# ═════════════════════════════════════════════════════════════════════

@router.get("/import/template")
def import_template(user: User = Depends(get_current_user)):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["日期", "工号", "操作员", "作业类型", "数量", "差错数", "开始时间", "结束时间", "工时", "仓库", "客户",
                "单号", "作业单号", "备注"])
    w.writerow([business_date().isoformat(), "", "张三", "PICK", "320", "0", "08:00", "12:00", "", "UNA", "Amazon",
                "WAVE-001", "T-0001", ""])
    return StreamingResponse(io.BytesIO(buf.getvalue().encode("utf-8-sig")), media_type="text/csv",
                             headers={"Content-Disposition": "attachment; filename=ops_import_template.csv"})



@router.post("/import")
async def import_file(
    file: UploadFile = File(...),
    system: str = Form("generic"),
    dry_run: bool = Form(True),
    default_warehouse: Optional[str] = Form(None),
    default_client: Optional[str] = Form(None),
    default_date: Optional[str] = Form(None),
    field_mapping: Optional[str] = Form(None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require(user, WRITE_ROLES)
    if system not in SYSTEM_PRESETS:
        raise HTTPException(400, f"未知系统: {system}")
    content = await file.read()
    if len(content) > MAX_IMPORT_BYTES:
        raise HTTPException(413, "文件过大（上限 10MB）")
    try:
        records = read_tabular_file(file.filename or "", content)
    except Exception as exc:
        raise HTTPException(400, f"文件解析失败: {exc}")
    if not records:
        raise HTTPException(400, "文件无数据行")
    wh = (default_warehouse or user.bound_warehouse or "").strip().upper() or None
    if wh:
        wh = _check_wh(user, wh, db)
    allowed_employee_ids = db.scalars(scoped_employees(select(Employee.id), user)).all()
    if effective_warehouse_codes(db, user) is not None:
        headers = []
        for record in records[:50]:
            for key in record:
                if key not in headers:
                    headers.append(key)
        header_map = build_header_map(headers, system, parse_mapping(field_mapping))
        matcher = Matcher(db, system)
        checked_warehouses = set()
        for index, record in enumerate(records, 1):
            normalized = normalize_record(record, header_map)
            row_warehouse = (normalized["warehouse_code"] or wh or "").strip().upper()
            if not row_warehouse:
                raise HTTPException(400, f"第 {index} 行缺少仓库")
            if row_warehouse not in checked_warehouses:
                _check_wh(user, row_warehouse, db)
                checked_warehouses.add(row_warehouse)
            op_type = matcher.op_type(normalized["op"], normalized["client"])
            if op_type and op_type.warehouse_code and op_type.warehouse_code != row_warehouse:
                raise HTTPException(400, f"第 {index} 行作业类型与仓库不匹配")
    result = ingest_records(
        db, records, source="import", system=system, field_mapping=parse_mapping(field_mapping),
        default_warehouse=wh, default_client=default_client,
        default_date=_parse_date(default_date, None) if default_date else None,
        created_by=user.display_name, dry_run=dry_run, allowed_employee_ids=allowed_employee_ids,
    )
    if dry_run:
        db.rollback()
    else:
        db.commit()
    return result



@router.post("/sync/containers")
def sync_containers(body: SyncContainersIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """把已审批的卸柜记录按人头分摊为作业记录（每人 1/n 柜），幂等可重复执行"""
    _require(user, WRITE_ROLES)
    stmt = select(ContainerRecord).where(
        ContainerRecord.work_date >= body.date_from, ContainerRecord.work_date <= body.date_to,
        ContainerRecord.approval_status.in_(["wh_approved", "fin_approved"]))
    visible_codes = effective_warehouse_codes(db, user)
    if visible_codes is not None:
        stmt = stmt.where(
            ContainerRecord.warehouse_code.in_(visible_codes) if visible_codes else ContainerRecord.id == -1
        )
    matcher = Matcher(db, "*")
    allowed_employee_ids = set(db.scalars(scoped_employees(select(Employee.id), user)).all())
    created, skipped, containers = 0, 0, 0
    incomplete_worker_mappings = 0
    verification_cases_created = 0
    next_no = None
    for cn in db.scalars(stmt).all():
        try:
            worker_ids = json.loads(cn.worker_ids or "[]")
        except json.JSONDecodeError:
            worker_ids = []
        if not worker_ids or len(worker_ids) != max(int(cn.group_size or 0), 1):
            incomplete_worker_mappings += 1
            continue
        if not set(worker_ids).issubset(allowed_employee_ids):
            continue
        containers += 1
        code = _container_op_code(cn.container_type, cn.load_type)
        t = matcher.op_type(code)
        hours = compute_hours(cn.start_time, cn.end_time) if (cn.start_time and cn.end_time) else 0.0
        for emp_id in worker_ids:
            ext = f"container:{cn.cn_no}:{emp_id}"
            if db.scalar(select(OperationLog.id).where(OperationLog.source == "container",
                                                       OperationLog.external_ref == ext)):
                skipped += 1
                continue
            emp = require_employee_access(db, emp_id, user)
            if next_no is None:
                next_no = next_op_no(db)
            prefix, seq = next_no.rsplit("-", 1)
            log = OperationLog(   # B2-I6: emp_no normalised, like every other OperationLog row
                op_no=next_no, employee_id=emp.id, emp_no=normalize_emp_no(emp.emp_no), emp_name=emp.name,
                supplier_id=emp.supplier_id, op_type_id=t.id if t else None, op_code=t.code if t else code,
                op_label=f"{cn.container_type} {'装柜' if cn.load_type == 'load' else '卸柜'}",
                work_date=cn.work_date, warehouse_code=cn.warehouse_code, ref_no=cn.container_no,
                client=t.client if t else None, qty=round(1 / len(worker_ids), 4), hours=hours,
                start_time=cn.start_time, end_time=cn.end_time, source="container", external_ref=ext,
                status="confirmed" if t else "unmatched",
                match_issue=None if t else f"作业类型未配置: {code}",
                confirmed_by=cn.wh_approver, confirmed_at=cn.wh_approved_at, created_by=user.display_name,
            )
            next_no = f"{prefix}-{int(seq) + 1:0{len(seq)}d}"
            db.add(log)
            db.flush()
            verification_cases_created += ensure_operation_verification_cases(db, log, created_by=user.id)
            created += 1
    db.commit()
    return {"containers": containers, "created": created, "skipped_existing": skipped,
            "incomplete_worker_mappings": incomplete_worker_mappings,
            "verification_cases_created": verification_cases_created}


# ═════════════════════════════════════════════════════════════════════
#  WMS 推送接口（API Key）
# ═════════════════════════════════════════════════════════════════════

@router.get("/aliases")
def list_aliases(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require(user, WRITE_ROLES)
    stmt = scoped_employees(
        select(OperatorAlias, Employee.name, Employee.emp_no)
        .join(Employee, Employee.id == OperatorAlias.employee_id)
        .order_by(OperatorAlias.system, OperatorAlias.alias),
        user,
    )
    rows = db.execute(stmt).all()
    # 0.12: an alias made before the rule that is a person's name — HR checks it (a namesake's records would go to this
    # person); new ones are refused (create_alias)
    names = _employee_name_keys(db)
    return [{"id": a.id, "system": a.system, "alias": a.alias, "employee_id": a.employee_id,
             "emp_name": name, "emp_no": no, "valid_until": a.valid_until, "is_name": normalize_name(a.alias) in names}
            for a, name, no in rows]



@router.get("/aliases/unmatched")
def unmatched_operators(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """未识别的操作员账号（便于逐个映射）"""
    _require(user, WRITE_ROLES)
    stmt = select(OperationLog).where(OperationLog.status == "unmatched", _personless_scope(user, db))
    counts: dict = {}
    for l in db.scalars(stmt).all():
        k = (l.source_system or "generic", l.operator_ref or l.emp_no_raw or l.emp_no or "")
        counts[k] = counts.get(k, 0) + 1
    # 0.12: a value that is an employee's name cannot become an alias (create_alias → 422); those records are confirmed
    # one by one in 「待确认的人」 (unmatched-people)
    names = _employee_name_keys(db)
    return [{"system": s, "alias": a, "records": n, "is_name": normalize_name(a) in names}
            for (s, a), n in sorted(counts.items(), key=lambda x: -x[1])]



class OperatorAliasBindIn(OperatorAliasIn):
    """0.12: re-binding an alias to another person needs a reason (kept in the audit log)."""
    reason: Optional[str] = None


def _audit_ops(db: Session, user: User, action: str, table: str, target_id, detail: str) -> None:
    from backend.models.audit_log import AuditLog
    db.add(AuditLog(username=user.username, user_display=user.display_name, action=action, target_table=table,
                    target_id=str(target_id), detail=detail[:2000]))


@router.post("/aliases", status_code=201)
def create_alias(body: OperatorAliasBindIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """0.12 (B 2.8): an alias is an external account ID — one equal to an employee's normalised name is refused (422);
    moving an existing alias to another person needs a reason (409 without) and is audited."""
    _require(user, CONFIG_ROLES)
    require_employee_access(db, body.employee_id, user)
    alias = body.alias.strip()
    if not alias:
        raise HTTPException(422, "请填写外部账号")
    existing = db.scalar(select(OperatorAlias).where(OperatorAlias.system == body.system,
                                                     OperatorAlias.alias == alias))
    if existing and existing.employee_id == body.employee_id:
        return {"ok": True, "unchanged": True}
    _refuse_name_alias(db, [alias])
    if existing:
        reason = (body.reason or "").strip()
        if not reason:
            raise HTTPException(409, f"账号 {alias} 已经映射给另一位员工：改绑必须填写理由")
        _audit_ops(db, user, "ops.alias.rebind", "operator_aliases", existing.id,
                   f"{body.system}:{alias} 员工 {existing.employee_id} → {body.employee_id}；理由：{reason}")
        existing.employee_id, existing.valid_until = body.employee_id, None
    else:
        db.add(OperatorAlias(system=body.system, alias=alias, employee_id=body.employee_id))
        db.flush()
        _audit_ops(db, user, "ops.alias.create", "operator_aliases", alias, f"{body.system}:{alias} → 员工 {body.employee_id}")
    db.commit()
    return {"ok": True}


# ── 0.12 待确认的人：姓名只给候选人建议，HR 逐条确认（B 2.8 第 3 条）──────────────────────────────────────────────────
CANDIDATE_ROLES = {"admin", "hr"}


def _personless_scope(user: User, db: Session):
    """Which records without a person (employee_id NULL: 员工未识别) this account may see and re-match. _scope_logs goes
    through the employee scope, so such a record was visible to nobody — the re-match and the 待映射账号 list never
    reached it. Now: by the record's warehouse (an unscoped account: every warehouse); an account bound to a supplier
    or business line, a team leader, a worker or a client: none (the record has no person to check that against)."""
    if user.role in {"worker", "client", "sup", "team_leader"} or getattr(user, "bound_supplier_id", None) \
            or getattr(user, "bound_biz_line", None):
        return OperationLog.id == -1
    codes = effective_warehouse_codes(db, user)
    condition = OperationLog.employee_id.is_(None)
    if codes is not None:
        condition = condition & OperationLog.warehouse_code.in_(sorted(codes) or [""])
    return condition


def _open_rows(db: Session, user: User, *where) -> list[OperationLog]:
    """The account's records matching ``where``: those of its employees (_scope_logs) and those without a person in its
    warehouses (_personless_scope)."""
    rows = {log.id: log for log in db.scalars(_scope_logs(select(OperationLog).where(*where), user, db)).all()}
    for log in db.scalars(select(OperationLog).where(*where, _personless_scope(user, db))).all():
        rows.setdefault(log.id, log)
    return [rows[i] for i in sorted(rows)]


class AssignEmployeeIn(BaseModel):
    employee_id: int
    reason: Optional[str] = None


def _candidate_dicts(matcher: Matcher, log: OperationLog) -> list[dict]:
    if log.employee_id is not None or not log.operator_ref:
        return []
    return [{"employee_id": e.id, "emp_no": e.emp_no, "name": e.name, "primary_warehouse": e.primary_warehouse}
            for e in matcher.name_candidates(log.operator_ref, log.work_date, log.warehouse_code)]


@router.get("/unmatched-people")
def unmatched_people(limit: int = Query(300, le=1000), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The records whose person HR has not been able to tell (status unmatched, no employee), with candidate suggestions:
    same normalised name, employed on the work date, at the record's site that day. Confirming one attaches only that
    record (assign_log_employee); no alias is made."""
    _require(user, CANDIDATE_ROLES)
    logs = db.scalars(select(OperationLog).where(OperationLog.status == "unmatched", _personless_scope(user, db))
                      .order_by(OperationLog.work_date.desc(), OperationLog.id.desc()).limit(limit)).all()
    matchers: dict[str, Matcher] = {}
    items = []
    for log in logs:
        m = matchers.setdefault(log.source_system or "generic", Matcher(db, log.source_system or "generic"))
        items.append({"id": log.id, "op_no": log.op_no, "work_date": log.work_date, "warehouse_code": log.warehouse_code,
                      "operator": log.operator_ref, "emp_no_raw": log.emp_no_raw, "op_label": log.op_label, "qty": log.qty,
                      "source": log.source, "source_system": log.source_system, "match_issue": log.match_issue,
                      "candidates": _candidate_dicts(m, log)})
    return {"total": len(items), "items": items}


@router.post("/logs/{log_id}/assign-employee")
def assign_log_employee(log_id: int, body: AssignEmployeeIn, user: User = Depends(get_current_user),
                        db: Session = Depends(get_db)):
    """HR attaches this one record to a person (0.12): only this record — no name alias is created, a later record with
    the same name is again a suggestion. A person who is not among the candidates, and re-binding a record that already
    has a person, need a reason (409 without); both are audited."""
    _require(user, CANDIDATE_ROLES)
    log = db.scalar(select(OperationLog).where(OperationLog.id == log_id, _personless_scope(user, db))) \
        or _get_scoped_log(db, log_id, user)
    reason = (body.reason or "").strip()
    if log.status == "confirmed":
        raise HTTPException(409, "已确认的记录不能改人，请先驳回并注明原因")
    emp = require_employee_access(db, body.employee_id, user)
    matcher = Matcher(db, log.source_system or "generic")
    if log.employee_id is not None and log.employee_id != emp.id and not reason:
        raise HTTPException(409, "这条记录已经挂在另一位员工名下：改绑必须填写理由")
    if log.employee_id is None and emp.id not in {c["employee_id"] for c in _candidate_dicts(matcher, log)} and not reason:
        raise HTTPException(409, "这位员工不在候选人里（同名、作业日有用工关系、当天在这个现场）：请填写理由")
    previous = log.employee_id
    log.employee_id, log.emp_no, log.emp_name, log.supplier_id = emp.id, normalize_emp_no(emp.emp_no), emp.name, emp.supplier_id
    log.status, log.match_issue = "pending", None
    apply_match(log, matcher)   # the operation type, if that is still open
    _audit_ops(db, user, "ops.log.assign_employee", "operation_logs", log.id,
               f"{log.op_no}：{log.operator_ref or log.emp_no_raw or '-'} → 员工 {emp.id}（原 {previous or '无'}）"
               + (f"；理由：{reason}" if reason else "；候选人确认"))
    db.flush()
    created = ensure_operation_verification_cases(db, log, created_by=user.id) if log.status != "unmatched" else 0
    db.commit()
    return {"ok": True, "status": log.status, "employee_id": emp.id, "match_issue": log.match_issue,
            "verification_cases_created": created}


@router.get("/receipt-recv-from")
def get_receipt_recv_from(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """0.14: from which work date our WMS's receipt becomes an RECV piece row (pay only, never billed)."""
    _require(user, CONFIG_ROLES | {"fin"})
    from backend.services.ops_ingest import receipt_recv_from
    day = receipt_recv_from(db)
    db.commit()
    return {"effective_from": day.isoformat()}


@router.put("/receipt-recv-from")
def put_receipt_recv_from(body: dict = Body(...), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Admin only. Records dated before the date stay as they are (unmatched, not paid by this rule); a later date never
    turns rows already made RECV back."""
    _require(user, {"admin"})
    from backend.models.system_setting import SystemSetting
    from backend.services.ops_ingest import RECEIPT_RECV_FROM_KEY
    try:
        day = date.fromisoformat(str(body.get("effective_from") or ""))
    except ValueError:
        raise HTTPException(422, "effective_from 应为 YYYY-MM-DD")
    row = db.get(SystemSetting, RECEIPT_RECV_FROM_KEY)
    if row is None:
        db.add(SystemSetting(key=RECEIPT_RECV_FROM_KEY, value=json.dumps(day.isoformat()), updated_by=user.display_name))
    else:
        row.value, row.updated_by = json.dumps(day.isoformat()), user.display_name
    _audit_ops(db, user, "ops.receipt_recv_from", "system_settings", RECEIPT_RECV_FROM_KEY, day.isoformat())
    db.commit()
    return {"effective_from": day.isoformat()}



@router.delete("/aliases/{alias_id}")
def delete_alias(alias_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require(user, CONFIG_ROLES)
    a = db.scalar(scoped_employees(
        select(OperatorAlias)
        .join(Employee, Employee.id == OperatorAlias.employee_id)
        .where(OperatorAlias.id == alias_id),
        user,
    ))
    if a is None:
        raise HTTPException(404, "Not found")
    db.delete(a)
    db.commit()
    return {"ok": True}


# ═════════════════════════════════════════════════════════════════════
#  质量事件
# ═════════════════════════════════════════════════════════════════════

@router.get("/quality")
def list_quality(date_from: Optional[str] = None, date_to: Optional[str] = None, employee_id: Optional[int] = None,
                 user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    stmt = _scope_logs(select(QualityEvent), user, db)
    if date_from:
        stmt = stmt.where(QualityEvent.event_date >= _parse_date(date_from, business_date()))
    if date_to:
        stmt = stmt.where(QualityEvent.event_date <= _parse_date(date_to, business_date()))
    if employee_id:
        stmt = stmt.where(QualityEvent.employee_id == employee_id)
    return [{c.name: getattr(q, c.name) for c in QualityEvent.__table__.columns}
            for q in db.scalars(stmt.order_by(QualityEvent.event_date.desc(), QualityEvent.id.desc())
                                .limit(500)).all()]



@router.post("/quality", status_code=201)
def create_quality(body: QualityEventIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require(user, WRITE_ROLES)
    if body.severity not in SEVERITIES:
        raise HTTPException(400, f"severity must be one of {SEVERITIES}")
    emp = require_employee_access(db, body.employee_id, user)
    wh = body.warehouse_code or user.bound_warehouse or emp.primary_warehouse
    wh = _check_wh(user, wh, db)
    q = QualityEvent(**{**body.model_dump(), "warehouse_code": wh}, emp_name=emp.name,
                     supplier_id=emp.supplier_id, created_by=user.display_name)
    db.add(q)
    db.commit()
    return {"ok": True, "id": q.id}



@router.delete("/quality/{event_id}")
def delete_quality(event_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require(user, CONFIG_ROLES)
    q = db.scalar(_scope_logs(select(QualityEvent).where(QualityEvent.id == event_id), user, db))
    if q is None:
        raise HTTPException(404, "Not found")
    db.delete(q)
    db.commit()
    return {"ok": True}


# ═════════════════════════════════════════════════════════════════════
#  绩效
# ═════════════════════════════════════════════════════════════════════

@router.get("/performance/export")
def performance_export(
    date_from: Optional[str] = None, date_to: Optional[str] = None, group_by: str = "employee",
    warehouse_code: Optional[str] = None, client: Optional[str] = None, supplier_id: Optional[int] = None,
    confirmed_only: bool = False,
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    rows = _perf(user, db, date_from, date_to, group_by, warehouse_code, client, supplier_id, None,
                 confirmed_only, 0.7, 0.3)
    hide_client_amount = user.role in {"worker", "sup", "wh"}
    hide_employee_pay = user.role == "wh"
    buf = io.StringIO()
    w = csv.writer(buf)
    headers = ["rank", "label", "emp_no", "supplier", "headcount", "days", "records", "qty", "error_qty",
               "error_rate_%", "total_hours", "earned_hours", "uph", "efficiency_%", "quality_events",
               "quality_score", "score", "grade"]
    if not hide_employee_pay:
        headers.append("piece_amount_€")
    if not hide_client_amount:
        headers.append("client_amount_€")
    if not hide_employee_pay:  # 客户扣款（公司承担）: empty on employee rows, never deducted from pay
        headers.append("customer_chargebacks_company_€")
    headers.append("ops")
    w.writerow(headers)
    for r in rows:
        values = [r["rank"], r.get("label"), r.get("emp_no", ""), r.get("supplier_name", ""), r["headcount"],
                  r["days"], r["records"], r["qty"], r["error_qty"], r["error_rate"], r["total_hours"],
                  r["earned_hours"], r["uph"], r["efficiency"], r["quality_events"], r["quality_score"],
                  r["score"], r["grade"]]
        if not hide_employee_pay:
            values.append(r["piece_amount"])
        if not hide_client_amount:
            values.append(r["client_amount"])
        if not hide_employee_pay:
            values.append("" if r.get("customer_chargebacks") is None else r["customer_chargebacks"])
        values.append("; ".join(f"{k}={v}" for k, v in r["ops"].items()))
        w.writerow(values)
    return StreamingResponse(io.BytesIO(buf.getvalue().encode("utf-8-sig")), media_type="text/csv",
                             headers={"Content-Disposition": f"attachment; filename=performance_{group_by}.csv"})

# 工人自助报工是单人产量与时效的主数据；仓库终端用于团体录入与补录。
@router.post("/report", status_code=201)
def self_report(body: SelfReportIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require(user, {"worker"})
    emp = _resolve_employee(user, db)
    t = db.get(OperationType, body.op_type_id)
    if t is None or not t.is_active:
        raise HTTPException(404, "作业类型不存在")
    warehouse_code = body.warehouse_code or emp.primary_warehouse
    if warehouse_code not in _employee_warehouses(emp):
        raise HTTPException(403, "Worker is not assigned to this warehouse")
    warehouse_code = _check_wh(user, warehouse_code, db)
    if t.warehouse_code and t.warehouse_code != warehouse_code:
        raise HTTPException(400, "Operation type belongs to another warehouse")
    log = _new_log(db, emp, t, work_date=business_date(), qty=body.qty, hours=body.hours, ref_no=body.ref_no,
                   warehouse_code=warehouse_code, user_name=user.display_name, source="worker_report",
                   notes="工人自助报工")
    ensure_operation_verification_cases(db, log, created_by=user.id)
    db.commit()
    return _log_dict(log, {t.id: t})


# Worker self-service summary route used by Clock.jsx.
@router.get("/my")
def my_summary(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require(user, {"worker"})
    emp = _resolve_employee(user, db)
    today = business_date()
    month_start = today.replace(day=1)
    types = _types_map(db)
    today_logs = db.scalars(select(OperationLog).where(
        OperationLog.employee_id == emp.id, OperationLog.work_date == today).order_by(OperationLog.id)).all()
    perf = compute_performance(db, month_start, today, group_by="employee", employee_id=emp.id)
    if perf:
        perf[0].pop("client_amount", None)
    return {
        "employee": {"id": emp.id, "name": emp.name, "emp_no": emp.emp_no, "primary_warehouse": emp.primary_warehouse},
        "today": [_log_dict(l, types) for l in today_logs],
        "month": perf[0] if perf else None,
    }




# ── 0.14：零计件的 WMS 作业、未匹配的 WMS 动作（只读报表）和待归属清单（services/record_gaps） ─────────────────────
GAP_REPORT_ROLES = {"admin", "hr", "mgr", "fin", "wh", "operations_director", "regional_manager", "warehouse_manager",
                    "team_leader", "ceo", "chair"}
UNASSIGNED_ROLES = {"admin", "hr", "fin", "mgr", "operations_director", "ceo", "chair"}
UNASSIGNED_ASSIGN_ROLES = {"admin", "hr", "fin"}


from pydantic import BaseModel as _GapModel, Field as _GapField   # noqa: E402 - this block's own imports (0.14)


class UnassignedAssignBody(_GapModel):
    kind: str = _GapField(pattern=r"^(timesheet|container|operation)$")
    id: int = _GapField(ge=1)
    work_package_id: int = _GapField(ge=1)
    reason: str = _GapField(min_length=1, max_length=300)


def _gap_call(fn, *args, **kwargs):
    from backend.services.record_gaps import GapError
    try:
        return fn(*args, **kwargs)
    except GapError as exc:
        raise HTTPException(exc.status, exc.detail)


@router.get("/gaps/zero-piece-jobs")
def gap_zero_piece_jobs(date_from: Optional[date] = Query(None), date_to: Optional[date] = Query(None),
                        warehouse_code: Optional[str] = Query(None), user: User = Depends(get_current_user),
                        db: Session = Depends(get_db)):
    """WMS 作业关闭时没有产生任何计件记录（K21、C§6.1 P0）：过渡期 Vorarbeiter 按这张表补录。"""
    from backend.services import record_gaps as RG
    from backend.services.access import site_warehouse_codes, team_leader_scope
    _require(user, GAP_REPORT_ROLES)
    start, end = _gap_call(RG.default_window, date_from, date_to)
    codes = site_warehouse_codes(db, user)
    if warehouse_code:
        code = warehouse_code.strip().upper()
        if codes is not None and code not in codes:
            raise HTTPException(403, "这个仓库不在你的数据范围内")
        codes = {code}
    scope = team_leader_scope(db, user)
    return RG.zero_piece_wms_jobs(db, start, end, codes=codes, packages=scope["packages"] if scope is not None else None,
                                  with_names=True)


@router.get("/gaps/unmatched-wms")
def gap_unmatched_wms(date_from: Optional[date] = Query(None), date_to: Optional[date] = Query(None),
                      warehouse_code: Optional[str] = Query(None), user: User = Depends(get_current_user),
                      db: Session = Depends(get_db)):
    """HR 接入里「未匹配」的 WMS 动作，按仓 × 动作 × 原因汇总（不列个人）。"""
    from backend.services import record_gaps as RG
    _require(user, GAP_REPORT_ROLES - {"team_leader"})
    start, end = _gap_call(RG.default_window, date_from, date_to)
    codes = effective_warehouse_codes(db, user)
    if warehouse_code:
        code = warehouse_code.strip().upper()
        if codes is not None and code not in codes:
            raise HTTPException(403, "这个仓库不在你的数据范围内")
        codes = {code}
    return RG.unmatched_wms_actions(db, start, end, codes=codes)


@router.get("/gaps/unassigned")
def gap_unassigned(date_from: Optional[date] = Query(None), date_to: Optional[date] = Query(None),
                   warehouse_code: Optional[str] = Query(None), user: User = Depends(get_current_user),
                   db: Session = Depends(get_db)):
    """待归属清单：没挂工作包、账单不再自动算到唯一工作包上的工时 / 柜记录 / 作业记录（0.14，G05）。"""
    from backend.services import record_gaps as RG
    _require(user, UNASSIGNED_ROLES)
    start, end = _gap_call(RG.default_window, date_from, date_to, 62)
    codes = effective_warehouse_codes(db, user)
    if warehouse_code:
        code = warehouse_code.strip().upper()
        if codes is not None and code not in codes:
            raise HTTPException(403, "这个仓库不在你的数据范围内")
        codes = {code}
    out = RG.unassigned_records(db, start, end, codes=codes)
    out["can_assign"] = user.role in UNASSIGNED_ASSIGN_ROLES
    return out


@router.post("/gaps/unassigned/assign")
def gap_assign(body: UnassignedAssignBody, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """把一条待归属的记录人工归到工作包（同仓、作业日生效、人当天派驻在上面），留审计，核验生成新版本。"""
    from backend.services import record_gaps as RG
    _require(user, UNASSIGNED_ASSIGN_ROLES)
    result = _gap_call(RG.assign_record, db, user, body.kind, body.id, body.work_package_id, body.reason)
    db.commit()
    return result
