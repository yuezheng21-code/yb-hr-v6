"""
渊博579 HR V7 — 甲方（仓库方）运营看板
/api/v1/client-bi

给仓库方（甲方）看的只读 BI：作业量、工时、效率、质量、装卸柜、预估结算额。
数据边界：
  · role=client 只能看 users.client_warehouses 中的仓库（后端强制，见 middleware/auth.py）
  · 仅统计已确认的作业记录（待确认的只给出条数）
  · 不返回员工姓名/工号、工资与计件单价、供应商及成本、扣款等内部信息，只给汇总
admin / hr / mgr 可选择任意仓库预览甲方看到的内容。
"""
from __future__ import annotations
import csv
import io
import json
from urllib.parse import quote
from collections import defaultdict
from datetime import date, timedelta
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy import select, func
from sqlalchemy.orm import Session
from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.user import User
from backend.models.audit_log import AuditLog
from backend.models.warehouse import Warehouse
from backend.models.container import ContainerRecord
from backend.models.operation import OperationLog, QualityEvent
from backend.services.performance import compute_performance
from backend.services.settlement_calc import compute_hours
from backend.services.warehouse_profiles import profile_settings
from backend.services.access import business_date

router = APIRouter(prefix="/api/v1/client-bi", tags=["client-bi"])

PREVIEW_ROLES = {"admin", "hr", "mgr"}
MAX_RANGE_DAYS = 366
EVENT_LABELS = {
    "mispick": "错拣", "damage": "破损", "missing_scan": "漏扫", "label_error": "贴错标",
    "safety": "安全", "absence": "缺勤/迟到", "complaint": "投诉", "praise": "表扬",
}


def _allowed_warehouses(user: User, db: Session) -> list[str]:
    if user.role == "client":
        return [c.strip().upper() for c in (user.client_warehouses or "").split(",") if c.strip()]
    if user.role in PREVIEW_ROLES:
        return [w for (w,) in db.execute(select(Warehouse.code).order_by(Warehouse.code)).all()]
    raise HTTPException(403, "Forbidden")


def _scope(user: User, db: Session, warehouse: Optional[str]) -> list[str]:
    allowed = _allowed_warehouses(user, db)
    if not allowed:
        raise HTTPException(403, "账号未绑定任何仓库，请联系服务方开通")
    if warehouse:
        if warehouse.upper() not in allowed:
            raise HTTPException(403, "无权查看该仓库")
        return [warehouse.upper()]
    if user.role == "client":
        return allowed
    raise HTTPException(400, "请选择仓库")


def _range(date_from: Optional[str], date_to: Optional[str]) -> tuple[date, date]:
    today = business_date()
    try:
        dt = date.fromisoformat(date_to) if date_to else today
        df = date.fromisoformat(date_from) if date_from else dt - timedelta(days=29)
    except ValueError:
        raise HTTPException(400, "日期格式错误")
    if df > dt:
        raise HTTPException(400, "开始日期晚于结束日期")
    if (dt - df).days > MAX_RANGE_DAYS:
        raise HTTPException(400, "查询范围最多一年")
    return df, dt


def _public_row(r: dict) -> dict:
    """Strip internal fields (pay, deductions, supplier/employee ids) from a performance row."""
    return {k: r.get(k) for k in (
        "key", "label", "code", "unit", "standard_uph", "headcount", "days", "records", "qty", "error_qty",
        "error_rate", "total_hours", "uph", "efficiency", "quality_events", "quality_score", "client_amount",
    ) if k in r}


@router.get("/warehouses")
def my_warehouses(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    codes = _allowed_warehouses(user, db)
    warehouses = db.scalars(select(Warehouse).where(Warehouse.code.in_(codes or [""]))).all()
    by_code = {w.code: w for w in warehouses}
    result = []
    for code in codes:
        wh = by_code.get(code)
        export_profile = profile_settings(wh.client_export_profile if wh else None, "client_export_profile")
        settlement_profile = profile_settings(wh.settlement_profile if wh else None, "settlement_profile")
        result.append({
            "code": code,
            "name": wh.name if wh else code,
            "allowed_granularities": export_profile["allowed_granularities"],
            "default_granularity": export_profile["default_granularity"],
            "settlement_detail_mode": settlement_profile["detail_mode"],
            "export_formats": export_profile["formats"],
            "settlement_formats": settlement_profile["formats"],
        })
    return result


def _warehouse_profiles(db: Session, codes: list[str]) -> list[Warehouse]:
    rows = db.scalars(select(Warehouse).where(Warehouse.code.in_(codes or [""]))).all()
    by_code = {w.code: w for w in rows}
    return [by_code[c] for c in codes if c in by_code]


def _safe_export_value(value):
    """Prevent spreadsheet formula execution in text imported from WMS/client labels."""
    if isinstance(value, str) and value[:1] in {"=", "+", "-", "@"}:
        return "'" + value
    return value


def _download_table(rows: list[dict], field_defs: list[tuple[str, str, str, bool]], title: str,
                    subtitle: str, export_format: str, user: User, filename: str) -> Response:
    if len(rows) > 20_000:
        raise HTTPException(413, "单次最多导出 20000 行，请缩小筛选范围")
    labels = {field: (label, kind, total) for field, label, kind, total in field_defs}
    selected = [field for field, _, _, _ in field_defs]
    headers = [labels[field][0] for field in selected]
    values = [[_safe_export_value(row.get(field)) for field in selected] for row in rows]
    safe_name = quote(filename, safe="")
    if export_format == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(headers)
        writer.writerows(values)
        data, media = buf.getvalue().encode("utf-8-sig"), "text/csv; charset=utf-8"
    else:
        # Reuse the existing renderer with rows built server-side from the caller's authorized warehouse scope.
        from backend.routers.exports import Column as ExportColumn, TableIn, _pdf, _xlsx
        columns = [ExportColumn(label=labels[field][0], type=labels[field][1], sum=labels[field][2])
                   for field in selected]
        body = TableIn(title=title, subtitle=subtitle, columns=columns, rows=values)
        if export_format == "xlsx":
            data, media = _xlsx(body, user), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        elif export_format == "pdf":
            data, media = _pdf(body, user), "application/pdf"
        else:
            raise HTTPException(400, "不支持的导出格式")
    return Response(data, media_type=media, headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{safe_name}",
        "Cache-Control": "private, no-store",
    })


_OPERATION_COLUMN_MAP = {
    "date": ("日期/期间", "text", False),
    "warehouse": ("仓库", "text", False),
    "operation": ("作业", "text", False),
    "unit": ("单位", "text", False),
    "qty": ("作业量", "num", True),
    "hours": ("统计工时(h)", "num", True),
    "uph": ("时产", "num", False),
    "efficiency": ("效率(%)", "pct", False),
    "error_qty": ("差错量", "num", True),
}
_SETTLEMENT_COLUMN_MAP = {
    "date": ("日期/期间", "text", False),
    "warehouse": ("仓库", "text", False),
    "operation": ("结算项目", "text", False),
    "unit": ("单位", "text", False),
    "qty": ("结算数量", "num", True),
    "hours": ("统计工时(h)", "num", True),
    "client_amount": ("按当前作业价估算金额(€)", "money", True),
}


def _operation_rows(db: Session, warehouse_codes: list[str], date_from: date, date_to: date,
                    granularity: str) -> list[dict]:
    rows: list[dict] = []
    for warehouse in warehouse_codes:
        if granularity == "summary":
            grouped = compute_performance(db, date_from, date_to, group_by="warehouse",
                                          warehouse_code=warehouse, confirmed_only=True)
            candidates = [("周期汇总", grouped[0] if grouped else {})]
        elif granularity == "operation":
            grouped = compute_performance(db, date_from, date_to, group_by="op_type",
                                          warehouse_code=warehouse, confirmed_only=True)
            candidates = [(r.get("label") or "未分类", r) for r in grouped]
        else:
            candidates = []
            day = date_from
            while day <= date_to:
                grouped = compute_performance(db, day, day, group_by="op_type",
                                              warehouse_code=warehouse, confirmed_only=True)
                candidates.extend((r.get("label") or "未分类", r, day) for r in grouped)
                day += timedelta(days=1)
        for candidate in candidates:
            label, record = candidate[0], candidate[1]
            day = candidate[2] if len(candidate) > 2 else None
            rows.append({
                "date": f"{date_from} – {date_to}" if granularity == "summary" else str(day or ""),
                "warehouse": warehouse,
                "operation": label,
                "unit": record.get("unit") or "",
                "qty": record.get("qty", 0),
                "hours": record.get("total_hours", 0),
                "uph": record.get("uph"),
                "efficiency": record.get("efficiency"),
                "error_qty": record.get("error_qty", 0),
            })
    return rows


def _settlement_rows(db: Session, warehouse_codes: list[str], date_from: date, date_to: date,
                     detail_mode: str) -> list[dict]:
    rows: list[dict] = []
    for warehouse in warehouse_codes:
        if detail_mode == "summary":
            grouped = compute_performance(db, date_from, date_to, group_by="warehouse",
                                          warehouse_code=warehouse, confirmed_only=True)
            candidates = [("周期汇总", grouped[0] if grouped else {}, f"{date_from} – {date_to}")]
        else:
            candidates = []
            day = date_from
            while day <= date_to:
                grouped = compute_performance(db, day, day, group_by="op_type",
                                              warehouse_code=warehouse, confirmed_only=True)
                candidates.extend((r.get("label") or "未分类", r, str(day)) for r in grouped)
                day += timedelta(days=1)
        for label, record, period in candidates:
            rows.append({
                "date": period,
                "warehouse": warehouse,
                "operation": label,
                "unit": record.get("unit") or "",
                "qty": record.get("qty", 0),
                "hours": record.get("total_hours", 0),
                "client_amount": record.get("client_amount", 0),
            })
    return rows


def _performance_totals(rows: list[dict]) -> dict:
    totals = {
        "records": 0, "qty": 0.0, "error_qty": 0.0, "total_hours": 0.0,
        "earned_hours": 0.0, "measured_hours": 0.0, "client_amount": 0.0,
        "quality_events": 0,
    }
    for row in rows:
        for key in totals:
            totals[key] += float(row.get(key) or 0)
    totals["efficiency"] = round(totals["earned_hours"] / totals["measured_hours"] * 100, 1) \
        if totals["measured_hours"] > 0 else None
    totals["error_rate"] = round(totals["error_qty"] / totals["qty"] * 100, 2) if totals["qty"] > 0 else 0.0
    return totals


def _container_minutes(start: Optional[str], end: Optional[str]) -> Optional[float]:
    try:
        sh, sm = (int(part) for part in start.split(":"))
        eh, em = (int(part) for part in end.split(":"))
        minutes = (eh * 60 + em) - (sh * 60 + sm)
        if minutes < 0:
            minutes += 24 * 60
        return float(minutes) if 0 < minutes <= 12 * 60 else None
    except (AttributeError, TypeError, ValueError):
        return None


def _build(user: User, db: Session, warehouse: Optional[str],
           date_from: Optional[str], date_to: Optional[str]) -> dict:
    """Build a client-safe operational summary from authorized warehouses only."""
    warehouses = _scope(user, db, warehouse)
    date_start, date_end = _range(date_from, date_to)
    span_days = (date_end - date_start).days + 1

    by_warehouse = compute_performance(
        db, date_start, date_end, group_by="warehouse", warehouse_code=warehouses,
        confirmed_only=True, tripartite_verified_only=True,
    )
    by_operation = compute_performance(
        db, date_start, date_end, group_by="op_type", warehouse_code=warehouses,
        confirmed_only=True, tripartite_verified_only=True,
    )
    by_client = compute_performance(
        db, date_start, date_end, group_by="client", warehouse_code=warehouses,
        confirmed_only=True, tripartite_verified_only=True,
    )
    by_date = compute_performance(
        db, date_start, date_end, group_by="date", warehouse_code=warehouses,
        confirmed_only=True, tripartite_verified_only=True,
    )
    totals = _performance_totals(by_warehouse)

    # Count distinct people and workdays without returning employee IDs or names.
    from backend.services.verification_cases import operation_tripartite_verified_condition
    distinct_people = db.scalar(
        select(func.count(func.distinct(OperationLog.employee_id))).where(
            OperationLog.work_date >= date_start,
            OperationLog.work_date <= date_end,
            OperationLog.warehouse_code.in_(warehouses),
            OperationLog.status == "confirmed",
            OperationLog.employee_id.is_not(None),
            operation_tripartite_verified_condition(),
        )
    ) or 0
    working_days = db.scalar(
        select(func.count(func.distinct(OperationLog.work_date))).where(
            OperationLog.work_date >= date_start,
            OperationLog.work_date <= date_end,
            OperationLog.warehouse_code.in_(warehouses),
            OperationLog.status == "confirmed",
            OperationLog.employee_id.is_not(None),
            operation_tripartite_verified_condition(),
        )
    ) or 0

    pending_records = db.scalar(
        select(func.count(OperationLog.id)).where(
            OperationLog.work_date >= date_start,
            OperationLog.work_date <= date_end,
            OperationLog.warehouse_code.in_(warehouses),
            OperationLog.status.in_(("pending", "unmatched")),
        )
    ) or 0

    # Period comparison uses the immediately preceding interval with the same number of days.
    previous_end = date_start - timedelta(days=1)
    previous_start = previous_end - timedelta(days=span_days - 1)
    previous_totals = _performance_totals(compute_performance(
        db, previous_start, previous_end, group_by="warehouse", warehouse_code=warehouses,
        confirmed_only=True, tripartite_verified_only=True,
    ))

    day_totals = {str(row.get("key")): row for row in by_date}
    daily = []
    day = date_start
    while day <= date_end:
        row = day_totals.get(str(day), {})
        daily.append({
            "date": str(day),
            "hours": round(float(row.get("total_hours") or 0), 2),
            "efficiency": row.get("efficiency"),
            "headcount": int(row.get("headcount") or 0),
        })
        day += timedelta(days=1)

    containers_query = select(ContainerRecord).where(
        ContainerRecord.work_date >= date_start,
        ContainerRecord.work_date <= date_end,
        ContainerRecord.warehouse_code.in_(warehouses),
        ContainerRecord.approval_status.in_(("wh_approved", "fin_approved")),
    )
    container_groups: dict[tuple[str, str], dict] = {}
    for row in db.scalars(containers_query).all():
        key = (row.container_type or "其他", row.load_type or "unload")
        group = container_groups.setdefault(key, {"count": 0, "minutes": [], "team": []})
        group["count"] += 1
        duration = _container_minutes(row.start_time, row.end_time)
        if duration is not None:
            group["minutes"].append(duration)
        if row.group_size and row.group_size > 0:
            group["team"].append(row.group_size)
    containers = [{
        "type": f"{kind}（{'装' if load_type == 'load' else '卸'}）",
        "count": value["count"],
        "avg_minutes": round(sum(value["minutes"]) / len(value["minutes"]), 1) if value["minutes"] else None,
        "avg_team": round(sum(value["team"]) / len(value["team"]), 1) if value["team"] else None,
    } for (kind, load_type), value in sorted(container_groups.items())]

    quality_stmt = select(QualityEvent).where(
        QualityEvent.event_date >= date_start,
        QualityEvent.event_date <= date_end,
        QualityEvent.warehouse_code.in_(warehouses),
    ).order_by(QualityEvent.event_date.desc(), QualityEvent.id.desc())
    quality_rows = db.scalars(quality_stmt).all()
    quality = []
    for event in quality_rows[:500]:
        description = (event.description or "").strip()
        if event.emp_name:
            description = description.replace(event.emp_name, "员工")
        quality.append({
            "date": str(event.event_date),
            "type": EVENT_LABELS.get(event.event_type, event.event_type),
            "severity": event.severity,
            "client": event.client,
            "ref_no": event.ref_no,
            "description": description[:280] or None,
        })

    kpi = {
        "total_hours": totals["total_hours"],
        "working_days": int(working_days),
        "headcount": int(distinct_people),
        "efficiency": totals["efficiency"],
        "error_rate": totals["error_rate"],
        "quality_events": len(quality_rows),
        "containers": sum(item["count"] for item in containers),
        "client_amount": round(totals["client_amount"], 2),
        "records": int(totals["records"]),
        "pending_records": int(pending_records),
    }
    return {
        "period": {"from": str(date_start), "to": str(date_end)},
        "warehouses": warehouses,
        "kpi": kpi,
        "daily": daily,
        "by_operation": [_public_row(row) for row in by_operation],
        "by_client": [_public_row(row) for row in by_client],
        "containers": containers,
        "quality": quality,
        "comparison": {
            "period": {"from": str(previous_start), "to": str(previous_end)},
            "kpi": {
                "total_hours": previous_totals["total_hours"],
                "qty": previous_totals["qty"],
                "efficiency": previous_totals["efficiency"],
            },
        },
    }


@router.get("/overview")
def overview(warehouse: Optional[str] = Query(None), date_from: Optional[str] = None, date_to: Optional[str] = None,
             user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _build(user, db, warehouse, date_from, date_to)


@router.get("/export")
def export(
    warehouse: Optional[str] = Query(None),
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    report: str = Query("operations", pattern="^(operations|settlement)$"),
    export_format: str = Query("csv", alias="format", pattern="^(xlsx|pdf|csv)$"),
    granularity: Optional[str] = Query(None, pattern="^(summary|operation|daily_operation)$"),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Download a client-safe, server-built reconciliation or settlement report."""
    data = _build(user, db, warehouse, date_from, date_to)
    date_start, date_end = date.fromisoformat(data["period"]["from"]), date.fromisoformat(data["period"]["to"])
    warehouse_codes = data["warehouses"]
    warehouses = _warehouse_profiles(db, warehouse_codes)
    if not warehouses:
        raise HTTPException(404, "没有可导出的仓库数据")

    if report == "operations":
        profiles = [profile_settings(w.client_export_profile, "client_export_profile") for w in warehouses]
        common_granularities = set(profiles[0]["allowed_granularities"])
        for profile in profiles[1:]:
            common_granularities &= set(profile["allowed_granularities"])
        if not common_granularities:
            raise HTTPException(403, "所选仓库没有共同允许的导出粒度，请分别导出")
        if granularity is None:
            defaults = {p["default_granularity"] for p in profiles}
            granularity = next(iter(defaults)) if len(defaults) == 1 else min(
                common_granularities, key=("summary", "operation", "daily_operation").index)
        if granularity not in common_granularities:
            raise HTTPException(403, "所选仓库未授权该核对明细粒度")
        formats = set(profiles[0]["formats"])
        visible_fields = set(profiles[0]["visible_fields"])
        for profile in profiles[1:]:
            formats &= set(profile["formats"])
            visible_fields &= set(profile["visible_fields"])
        rows = _operation_rows(db, warehouse_codes, date_start, date_end, granularity)
        column_map = _OPERATION_COLUMN_MAP
        visible_fields &= set(column_map)
        field_defs = [(field, column_map[field][0], column_map[field][1], column_map[field][2])
                      for field in column_map if field in visible_fields]
        versions = [w.client_export_profile.get("version", 0) if isinstance(w.client_export_profile, dict) else 0 for w in warehouses]
        title = "甲方履约核对表"
        subtitle = f"{date_start} — {date_end} · 粒度：{granularity} · 仅含已确认作业"
        filename = f"operations_{'-'.join(warehouse_codes)}_{date_start}_{date_end}.{export_format}"
        profile_note = f"granularity={granularity}; profiles={versions}"
    else:
        profiles = [profile_settings(w.settlement_profile, "settlement_profile") for w in warehouses]
        detail_mode = "line" if all(p["detail_mode"] == "line" for p in profiles) else "summary"
        formats = set(profiles[0]["formats"])
        visible_fields = set(profiles[0]["visible_fields"])
        for profile in profiles[1:]:
            formats &= set(profile["formats"])
            visible_fields &= set(profile["visible_fields"])
        rows = _settlement_rows(db, warehouse_codes, date_start, date_end, detail_mode)
        column_map = _SETTLEMENT_COLUMN_MAP
        visible_fields &= set(column_map)
        field_defs = [(field, column_map[field][0], column_map[field][1], column_map[field][2])
                      for field in column_map if field in visible_fields]
        versions = [w.settlement_profile.get("version", 0) if isinstance(w.settlement_profile, dict) else 0 for w in warehouses]
        title = "甲方结算参考表"
        subtitle = f"{date_start} — {date_end} · 披露模式：{'逐项估算' if detail_mode == 'line' else '周期汇总'} · 按当前作业价估算，不替代正式账单"
        filename = f"settlement_{'-'.join(warehouse_codes)}_{date_start}_{date_end}.{export_format}"
        profile_note = f"detail_mode={detail_mode}; profiles={versions}"

    if export_format not in formats:
        raise HTTPException(403, "该仓库档案未开放此下载格式")
    if not field_defs:
        raise HTTPException(422, "仓库导出档案没有可用字段")
    result = _download_table(rows, field_defs, title, subtitle, export_format, user, filename)
    db.add(AuditLog(
        username=user.username, user_display=user.display_name, action="export",
        target_table="client_bi", target_id=",".join(warehouse_codes)[:50],
        detail=f"report={report}; format={export_format}; period={date_start}..{date_end}; {profile_note}",
    ))
    db.commit()
    return result
