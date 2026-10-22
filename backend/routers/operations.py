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
from backend.services.performance import compute_performance, GROUP_BY_OPTIONS, QUALITY_POINTS
from backend.services.settlement_calc import compute_hours
from backend.services.idempotency import existing_response, record_response
from backend.routers.clock import _resolve_employee
from backend.services.access import (effective_warehouse_codes, require_employee_access,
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
        stmt = scoped_employee_related(stmt, user, model.employee_id)
    visible_codes = effective_warehouse_codes(db, user)
    if visible_codes is not None:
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


def _log_dict(l: OperationLog, types: Optional[dict] = None) -> dict:
    d = {c.name: getattr(l, c.name) for c in OperationLog.__table__.columns}
    t = (types or {}).get(l.op_type_id)
    if t:
        d["op_name"] = t.name
        d["unit"] = t.unit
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
    log = OperationLog(
        op_no=next_op_no(db), employee_id=emp.id, emp_no=emp.emp_no, emp_name=emp.name,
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


@router.post("/types", status_code=201)
def create_type(body: OperationTypeIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require(user, CONFIG_ROLES)
    code = body.code.strip().upper()
    if db.scalar(select(OperationType).where(OperationType.code == code)):
        raise HTTPException(400, f"作业代码已存在: {code}")
    t = OperationType(**{**body.model_dump(), "code": code})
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
    for k, v in body.model_dump(exclude_unset=True).items():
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
        stmt = stmt.where(OperationLog.work_date >= _parse_date(date_from, date.today()))
    if date_to:
        stmt = stmt.where(OperationLog.work_date <= _parse_date(date_to, date.today()))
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
    _require(user, READ_ROLES | {"worker"})
    start = _parse_date(date_from, date.today().replace(day=1))
    end = _parse_date(date_to, date.today())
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
            row.pop("deductions", None)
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
    return {"total": total, "items": [_log_dict(l, types) for l in items]}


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
    w.writerow(["op_no", "work_date", "emp_no", "emp_name", "operator_ref", "op_code", "op_name", "unit", "qty",
                "error_qty", "hours", "uph", "efficiency_%", "warehouse_code", "client", "ref_no", "source",
                "source_system", "status", "notes"])
    for l in db.scalars(stmt.order_by(OperationLog.work_date, OperationLog.id)).all():
        d = _log_dict(l, types)
        w.writerow([l.op_no, l.work_date, l.emp_no, l.emp_name, l.operator_ref, l.op_code, d.get("op_name"),
                    d.get("unit"), l.qty, l.error_qty, l.hours, d.get("uph"), d.get("efficiency"),
                    l.warehouse_code, l.client, l.ref_no, l.source, l.source_system, l.status, l.notes])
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
    return _log_dict(log, {t.id: t})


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
        log.employee_id, log.emp_no, log.emp_name, log.supplier_id = emp.id, emp.emp_no, emp.name, emp.supplier_id
    if "op_type_id" in data:
        t = db.get(OperationType, data.pop("op_type_id"))
        if t is None:
            raise HTTPException(404, "作业类型不存在")
        log.op_type_id, log.op_code = t.id, t.code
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
    return _log_dict(log, _types_map(db))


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


def _validate_operator_mapping(db: Session, warehouse_code: str, mapping) -> dict[str, str]:
    try:
        normalized = normalize_operator_mapping(mapping)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if not normalized:
        return {}
    allowed_emp_nos = set(db.scalars(select(Employee.emp_no).where(
        Employee.emp_no.is_not(None),
        or_(
            Employee.primary_warehouse == warehouse_code,
            Employee.secondary_warehouses.like(f'%"{warehouse_code}"%'),
        ),
    )).all())
    invalid = sorted(set(normalized.values()) - allowed_emp_nos)
    if invalid:
        raise HTTPException(422, "操作员映射员工必须属于接入源绑定仓库：" + ", ".join(invalid[:20]))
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
        allowed_employee_ids=allowed_employee_ids,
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
            db, default_warehouse, data.get("operator_mapping", _source_operator_mapping(s))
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
