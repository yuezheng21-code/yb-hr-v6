"""
渊博579 HR V7 — 甲方（仓库方）运营看板
/api/v1/client-bi

给仓库方（甲方）看的只读 BI：作业量、工时、效率、质量、装卸柜、预估结算额。
数据边界：
  · role=client 只能看「自己的甲方 ∩ users.client_warehouses」（0.9 / K27）：账号属于哪个甲方登记在
    client_account_customers；没登记时只在只有一个甲方的仓里按那个甲方看，共享仓什么都看不到
  · 仅统计已确认的作业记录（待确认的只给出条数）
  · 不返回员工姓名/工号、工资与计件单价、供应商及成本、扣款等内部信息，只给汇总
  · 承揽 / 服务（只要范围里有承揽或服务的工作包）：不给人数、每柜人数、工时、时产（UPH）/ 效率、缺勤事件（0.7）；
    金额一律先不显示（只认工作包价 / 合同价，2.15 之后再按它显示）
admin / hr / mgr 可选择任意仓库（可再选甲方）预览甲方看到的内容。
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
from pydantic import BaseModel, Field
from sqlalchemy import select, func
from sqlalchemy.orm import Session
from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.user import User
from backend.models.audit_log import AuditLog
from backend.models.warehouse import Warehouse
from backend.models.container import ContainerRecord
from backend.models.operation import OperationLog, QualityEvent
from backend.services.performance import compute_performance, single_quantity_source_condition
from backend.services.settlement_calc import compute_hours
from backend.services.warehouse_profiles import profile_settings
from backend.services.access import business_date
from backend.services.client_scope import ScopeResolver, client_warehouses, hides_labour_input

router = APIRouter(prefix="/api/v1/client-bi", tags=["client-bi"])

PREVIEW_ROLES = {"admin", "hr", "mgr"}
MAX_RANGE_DAYS = 366
EVENT_LABELS = {
    "mispick": "错拣", "damage": "破损", "missing_scan": "漏扫", "label_error": "贴错标",
    "safety": "安全", "absence": "缺勤/迟到", "complaint": "投诉", "praise": "表扬",
}


def _allowed_warehouses(user: User, db: Session) -> list[str]:
    if user.role == "client":
        return client_warehouses(user)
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


# labour input a Werk / Dienst client never sees (0.7): headcount, hours, UPH, efficiency (and the standards behind it)
LABOUR_KEYS = ("headcount", "total_hours", "uph", "efficiency", "standard_uph", "earned_hours", "measured_hours")


def _public_row(r: dict, labour_visible: bool = True) -> dict:
    """Strip internal fields (pay, deductions, supplier/employee ids) from a performance row; amounts are never shown
    (an estimate from the operation type's client rate is not a package / contract price, K15)."""
    keys = ("key", "label", "code", "unit", "standard_uph", "headcount", "days", "records", "qty", "error_qty",
            "error_rate", "total_hours", "uph", "efficiency", "quality_events", "quality_score")
    return {k: r.get(k) for k in keys if k in r and (labour_visible or k not in LABOUR_KEYS)}


class ClientView:
    """What one client view covers: its sites, its customer(s) per site (甲方 ∩ 仓库), whether labour input may be shown
    (only when every package in scope is AÜG, or there is no package at all — legacy), and the operation logs it reads."""

    def __init__(self, user: User, db: Session, warehouses: list[str], start: date, end: date,
                 customer_id: Optional[int] = None):
        self.user, self.db, self.warehouses = user, db, warehouses
        self.resolver = r = ScopeResolver(db)
        if user.role == "client":
            self.wanted = {w: r.client_customers_at(user, w) for w in warehouses}
            # a site without any customer recorded is shared with nobody: the warehouse scope decides (legacy)
            self.open_sites = {w for w in warehouses if not r.site_customers(w) and not r.account_customers(user)}
        else:
            self.wanted = {w: ({customer_id} if customer_id else set(r.site_customers(w))) for w in warehouses}
            self.open_sites = {w for w in warehouses if not customer_id and not r.site_customers(w)}
        # every record at these sites belongs to the view's customers: the site-wide figures are the client's figures
        self.whole_sites = all(w in self.open_sites or (r.site_customers(w) and r.site_customers(w) <= self.wanted[w])
                               for w in warehouses)
        models: set = set()
        for w in warehouses:
            models |= r.client_scope_models(user, [w], start, end, customer_ids=self.wanted[w])
        self.models = models
        self.labour_visible = not any(hides_labour_input(m) for m in models)

    def owns(self, warehouse_code: Optional[str], **record) -> bool:
        code = (warehouse_code or "").upper()
        if code in self.open_sites:
            return True
        customer = self.resolver.record_customer(warehouse_code=code, **record)
        return customer is not None and customer in self.wanted.get(code, set())

    def owns_log(self, log: OperationLog) -> bool:
        return self.owns(log.warehouse_code, work_date=log.work_date, client_label=log.client,
                         work_package_id=log.work_package_id, work_assignment_id=log.work_assignment_id,
                         container_ref=log.external_ref if log.source == "container" else None)

    def logs(self, start: date, end: date, warehouses: Optional[list[str]] = None) -> list[OperationLog]:
        from backend.services.verification_cases import operation_tripartite_verified_condition
        statuses = ["confirmed"]
        rows = self.db.scalars(select(OperationLog).where(
            OperationLog.work_date >= start, OperationLog.work_date <= end,
            OperationLog.warehouse_code.in_(warehouses or self.warehouses or [""]),
            OperationLog.status.in_(statuses), OperationLog.employee_id.is_not(None),
            single_quantity_source_condition(statuses), operation_tripartite_verified_condition(),
        )).all()
        return [l for l in rows if self.owns_log(l)]

    def performance(self, start: date, end: date, group_by: str, warehouses: Optional[list[str]] = None) -> list[dict]:
        codes = warehouses or self.warehouses
        if self.whole_sites:
            rows = compute_performance(self.db, start, end, group_by=group_by, warehouse_code=codes,
                                       confirmed_only=True, tripartite_verified_only=True)
        else:
            rows = _aggregate(self.db, self.logs(start, end, codes), group_by)
        for row in rows:
            row["client_amount"] = None
            if not self.labour_visible:
                for k in LABOUR_KEYS:
                    row.pop(k, None)
        return rows


def _aggregate(db: Session, logs: list[OperationLog], group_by: str) -> list[dict]:
    """compute_performance's team-level figures over an already filtered set of logs (a shared site): quantity, errors,
    the logs' own hours and the efficiency of the logs that carry hours (no clock fallback — the clock is not split by
    customer)."""
    from backend.models.operation import OperationType
    types = {t.id: t for t in db.scalars(select(OperationType)).all()}
    groups: dict = {}
    for l in logs:
        t = types.get(l.op_type_id)
        key = {"op_type": l.op_type_id, "client": l.client or "-", "warehouse": l.warehouse_code or "-",
               "date": str(l.work_date)}.get(group_by, l.warehouse_code or "-")
        g = groups.setdefault(key, {"records": 0, "qty": 0.0, "error_qty": 0.0, "hours": 0.0, "earned": 0.0,
                                    "measured": 0.0, "employees": set(), "days": set(), "type": t})
        g["records"] += 1
        g["qty"] += float(l.qty or 0)
        g["error_qty"] += float(l.error_qty or 0)
        g["hours"] += float(l.hours or 0)
        if t is not None and (t.standard_uph or 0) > 0 and float(l.hours or 0) > 0:
            g["earned"] += float(l.qty or 0) / t.standard_uph
            g["measured"] += float(l.hours or 0)
        g["employees"].add(l.employee_id)
        g["days"].add(l.work_date)
    out = []
    for key, g in groups.items():
        t = g["type"] if group_by == "op_type" else None
        error_rate = g["error_qty"] / g["qty"] * 100 if g["qty"] > 0 else 0.0
        row = {"key": key, "label": (t.name if t else str(key)), "records": g["records"], "headcount": len(g["employees"]),
               "days": len(g["days"]), "qty": round(g["qty"], 2), "error_qty": round(g["error_qty"], 2),
               "error_rate": round(error_rate, 2), "earned_hours": round(g["earned"], 2), "measured_hours": round(g["measured"], 2),
               "total_hours": round(g["hours"], 2), "uph": round(g["qty"] / g["hours"], 1) if g["hours"] > 0 else None,
               "efficiency": round(g["earned"] / g["measured"] * 100, 1) if g["measured"] > 0 else None,
               "quality_events": 0, "quality_score": None, "client_amount": None}
        if group_by == "op_type":
            row.update({"code": t.code if t else None, "unit": t.unit if t else None,
                        "standard_uph": t.standard_uph if t else None})
        out.append(row)
    out.sort(key=lambda r: r["key"] if group_by == "date" else -r["qty"])
    return out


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


def _operation_rows(view: "ClientView", date_from: date, date_to: date, granularity: str) -> list[dict]:
    rows: list[dict] = []
    for warehouse in view.warehouses:
        if granularity == "summary":
            grouped = view.performance(date_from, date_to, "warehouse", [warehouse])
            candidates = [("周期汇总", grouped[0] if grouped else {})]
        elif granularity == "operation":
            grouped = view.performance(date_from, date_to, "op_type", [warehouse])
            candidates = [(r.get("label") or "未分类", r) for r in grouped]
        else:
            candidates = []
            day = date_from
            while day <= date_to:
                grouped = view.performance(day, day, "op_type", [warehouse])
                candidates.extend((r.get("label") or "未分类", r, day) for r in grouped)
                day += timedelta(days=1)
        for candidate in candidates:
            label, record = candidate[0], candidate[1]
            day = candidate[2] if len(candidate) > 2 else None
            row = {
                "date": f"{date_from} – {date_to}" if granularity == "summary" else str(day or ""),
                "warehouse": warehouse,
                "operation": label,
                "unit": record.get("unit") or "",
                "qty": record.get("qty", 0),
                "error_qty": record.get("error_qty", 0),
            }
            if view.labour_visible:
                row.update({"hours": record.get("total_hours", 0), "uph": record.get("uph"),
                            "efficiency": record.get("efficiency")})
            rows.append(row)
    return rows


def _settlement_rows(view: "ClientView", date_from: date, date_to: date, detail_mode: str) -> list[dict]:
    rows: list[dict] = []
    for warehouse in view.warehouses:
        if detail_mode == "summary":
            grouped = view.performance(date_from, date_to, "warehouse", [warehouse])
            candidates = [("周期汇总", grouped[0] if grouped else {}, f"{date_from} – {date_to}")]
        else:
            candidates = []
            day = date_from
            while day <= date_to:
                grouped = view.performance(day, day, "op_type", [warehouse])
                candidates.extend((r.get("label") or "未分类", r, str(day)) for r in grouped)
                day += timedelta(days=1)
        for label, record, period in candidates:
            row = {
                "date": period,
                "warehouse": warehouse,
                "operation": label,
                "unit": record.get("unit") or "",
                "qty": record.get("qty", 0),
            }
            if view.labour_visible:
                row["hours"] = record.get("total_hours", 0)
            rows.append(row)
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
           date_from: Optional[str], date_to: Optional[str], customer_id: Optional[int] = None) -> dict:
    """Build a client-safe operational summary from authorized warehouses and the account's customer only."""
    warehouses = _scope(user, db, warehouse)
    date_start, date_end = _range(date_from, date_to)
    span_days = (date_end - date_start).days + 1
    view = ClientView(user, db, warehouses, date_start, date_end, None if user.role == "client" else customer_id)
    labour = view.labour_visible

    by_warehouse = view.performance(date_start, date_end, "warehouse")
    by_operation = view.performance(date_start, date_end, "op_type")
    by_client = view.performance(date_start, date_end, "client")
    by_date = view.performance(date_start, date_end, "date")
    totals = _performance_totals(by_warehouse)

    # Count distinct people (AÜG only) and workdays without returning employee IDs or names.
    from backend.services.verification_cases import operation_tripartite_verified_condition
    if view.whole_sites:
        base = (OperationLog.work_date >= date_start, OperationLog.work_date <= date_end,
                OperationLog.warehouse_code.in_(warehouses), OperationLog.status == "confirmed",
                OperationLog.employee_id.is_not(None), operation_tripartite_verified_condition())
        distinct_people = db.scalar(select(func.count(func.distinct(OperationLog.employee_id))).where(*base)) or 0
        working_days = db.scalar(select(func.count(func.distinct(OperationLog.work_date))).where(*base)) or 0
        pending_records = db.scalar(select(func.count(OperationLog.id)).where(
            OperationLog.work_date >= date_start, OperationLog.work_date <= date_end,
            OperationLog.warehouse_code.in_(warehouses), OperationLog.status.in_(("pending", "unmatched")))) or 0
    else:
        own = view.logs(date_start, date_end)
        distinct_people = len({l.employee_id for l in own})
        working_days = len({l.work_date for l in own})
        pending_records = sum(1 for l in db.scalars(select(OperationLog).where(
            OperationLog.work_date >= date_start, OperationLog.work_date <= date_end,
            OperationLog.warehouse_code.in_(warehouses), OperationLog.status.in_(("pending", "unmatched")))).all()
            if view.owns_log(l))

    # Period comparison uses the immediately preceding interval with the same number of days.
    previous_end = date_start - timedelta(days=1)
    previous_start = previous_end - timedelta(days=span_days - 1)
    previous_totals = _performance_totals(view.performance(previous_start, previous_end, "warehouse"))

    day_totals = {str(row.get("key")): row for row in by_date}
    daily = []
    day = date_start
    while day <= date_end:
        row = day_totals.get(str(day), {})
        item = {"date": str(day), "qty": round(float(row.get("qty") or 0), 2)}
        if labour:
            item.update({"hours": round(float(row.get("total_hours") or 0), 2), "efficiency": row.get("efficiency"),
                         "headcount": int(row.get("headcount") or 0)})
        daily.append(item)
        day += timedelta(days=1)

    containers_query = select(ContainerRecord).where(
        ContainerRecord.work_date >= date_start,
        ContainerRecord.work_date <= date_end,
        ContainerRecord.warehouse_code.in_(warehouses),
        ContainerRecord.approval_status.in_(("wh_approved", "fin_approved")),
    )
    container_groups: dict[tuple[str, str], dict] = {}
    for row in db.scalars(containers_query).all():
        if not view.owns(row.warehouse_code, work_date=row.work_date, work_package_id=row.work_package_id):
            continue
        key = (row.container_type or "其他", row.load_type or "unload")
        group = container_groups.setdefault(key, {"count": 0, "minutes": [], "team": []})
        group["count"] += 1
        duration = _container_minutes(row.start_time, row.end_time)
        if duration is not None:
            group["minutes"].append(duration)
        if row.group_size and row.group_size > 0:
            group["team"].append(row.group_size)
    containers = []
    for (kind, load_type), value in sorted(container_groups.items()):
        item = {"type": f"{kind}（{'装' if load_type == 'load' else '卸'}）", "count": value["count"],
                "avg_minutes": round(sum(value["minutes"]) / len(value["minutes"]), 1) if value["minutes"] else None}
        if labour:   # people per container is labour input (0.7)
            item["avg_team"] = round(sum(value["team"]) / len(value["team"]), 1) if value["team"] else None
        containers.append(item)

    quality_stmt = select(QualityEvent).where(
        QualityEvent.event_date >= date_start,
        QualityEvent.event_date <= date_end,
        QualityEvent.warehouse_code.in_(warehouses),
    ).order_by(QualityEvent.event_date.desc(), QualityEvent.id.desc())
    quality_rows = [q for q in db.scalars(quality_stmt).all()
                    if (labour or q.event_type != "absence")   # absence / lateness is a person's attendance (0.7)
                    and view.owns(q.warehouse_code, work_date=q.event_date, client_label=q.client)]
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
        "qty": round(totals["qty"], 2),
        "working_days": int(working_days),
        "error_rate": totals["error_rate"],
        "quality_events": len(quality_rows),
        "containers": sum(item["count"] for item in containers),
        "records": int(totals["records"]),
        "pending_records": int(pending_records),
    }
    comparison_kpi = {"qty": previous_totals["qty"]}
    if labour:
        kpi.update({"total_hours": totals["total_hours"], "headcount": int(distinct_people), "efficiency": totals["efficiency"]})
        comparison_kpi.update({"total_hours": previous_totals["total_hours"], "efficiency": previous_totals["efficiency"]})
    return {
        "period": {"from": str(date_start), "to": str(date_end)},
        "warehouses": warehouses,
        "labour_visible": labour,
        "delivery_models": sorted(m for m in view.models if m),
        "amounts_visible": False,
        "kpi": kpi,
        "daily": daily,
        "by_operation": [_public_row(row, labour) for row in by_operation],
        "by_client": [_public_row(row, labour) for row in by_client],
        "containers": containers,
        "quality": quality,
        "comparison": {
            "period": {"from": str(previous_start), "to": str(previous_end)},
            "kpi": comparison_kpi,
        },
    }


@router.get("/overview")
def overview(warehouse: Optional[str] = Query(None), date_from: Optional[str] = None, date_to: Optional[str] = None,
             customer_id: Optional[int] = Query(None), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """customer_id: preview roles only (what this customer's account would see at the warehouse); ignored for a client."""
    return _build(user, db, warehouse, date_from, date_to, customer_id)


@router.get("/export")
def export(
    warehouse: Optional[str] = Query(None),
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    report: str = Query("operations", pattern="^(operations|settlement)$"),
    export_format: str = Query("csv", alias="format", pattern="^(xlsx|pdf|csv)$"),
    granularity: Optional[str] = Query(None, pattern="^(summary|operation|daily_operation)$"),
    customer_id: Optional[int] = Query(None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Download a client-safe, server-built reconciliation or settlement report."""
    data = _build(user, db, warehouse, date_from, date_to, customer_id)
    date_start, date_end = date.fromisoformat(data["period"]["from"]), date.fromisoformat(data["period"]["to"])
    warehouse_codes = data["warehouses"]
    warehouses = _warehouse_profiles(db, warehouse_codes)
    if not warehouses:
        raise HTTPException(404, "没有可导出的仓库数据")
    view = ClientView(user, db, warehouse_codes, date_start, date_end, None if user.role == "client" else customer_id)
    # Werk / Dienst: no hours / UPH / efficiency columns; no amount column for anyone yet (0.7)
    hidden = {"client_amount"} | (set() if view.labour_visible else {"hours", "uph", "efficiency"})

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
        rows = _operation_rows(view, date_start, date_end, granularity)
        column_map = {k: v for k, v in _OPERATION_COLUMN_MAP.items() if k not in hidden}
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
        rows = _settlement_rows(view, date_start, date_end, detail_mode)
        column_map = {k: v for k, v in _SETTLEMENT_COLUMN_MAP.items() if k not in hidden}
        visible_fields &= set(column_map)
        field_defs = [(field, column_map[field][0], column_map[field][1], column_map[field][2])
                      for field in column_map if field in visible_fields]
        versions = [w.settlement_profile.get("version", 0) if isinstance(w.settlement_profile, dict) else 0 for w in warehouses]
        title = "甲方结算参考表"
        subtitle = f"{date_start} — {date_end} · 披露模式：{'逐项' if detail_mode == 'line' else '周期汇总'} · 只列数量，不替代正式账单"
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


# ── 甲方账号属于哪个甲方（0.9：范围 = 甲方 ∩ 仓库）────────────────────────────────────────────────────────────────
ACCOUNT_ROLES = {"admin", "hr"}


class AccountCustomersIn(BaseModel):
    customer_ids: list[int] = Field(default_factory=list, max_length=20)


def _account_dict(db: Session, resolver: ScopeResolver, u: User) -> dict:
    from backend.models.finance import Customer
    from backend.services.client_scope import bound_customer_ids
    bound = bound_customer_ids(db, u.id)
    names = {c.id: c.name for c in db.scalars(select(Customer).where(Customer.id.in_(bound or [-1]))).all()}
    sites = []
    for code in client_warehouses(u):
        site = resolver.site_customers(code)
        seen = resolver.client_customers_at(u, code)
        sites.append({"warehouse_code": code, "site_customers": len(site),
                      "sees": sorted(seen), "shared_unbound": len(site) > 1 and not bound})
    choices = sorted({cid for code in client_warehouses(u) for cid in resolver.site_customers(code)} | set(bound))
    choice_names = {c.id: c.name for c in db.scalars(select(Customer).where(Customer.id.in_(choices or [-1]))).all()}
    return {"id": u.id, "username": u.username, "display_name": u.display_name, "is_active": u.is_active,
            "warehouses": client_warehouses(u), "customers": [{"id": cid, "name": names.get(cid)} for cid in bound],
            "choices": [{"id": cid, "name": choice_names.get(cid)} for cid in choices], "sites": sites}


@router.get("/accounts")
def client_accounts(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The client accounts with their warehouses and customer binding; a shared site without a binding shows nothing."""
    if user.role not in ACCOUNT_ROLES:
        raise HTTPException(403, "只有管理员或 HR 可以管理甲方账号的范围")
    resolver = ScopeResolver(db)
    users = db.scalars(select(User).where(User.role == "client").order_by(User.username)).all()
    return [_account_dict(db, resolver, u) for u in users]


@router.put("/accounts/{user_id}")
def bind_client_account(user_id: int, body: AccountCustomersIn, user: User = Depends(get_current_user),
                        db: Session = Depends(get_db)):
    """Set which customer(s) a client account belongs to (replaces the list; empty = only single-customer sites)."""
    if user.role not in ACCOUNT_ROLES:
        raise HTTPException(403, "只有管理员或 HR 可以管理甲方账号的范围")
    from backend.models.domain import ClientAccountCustomer
    from backend.models.finance import Customer
    target = db.get(User, user_id)
    if target is None or target.role != "client":
        raise HTTPException(404, "甲方账号不存在")
    wanted = sorted(set(body.customer_ids))
    found = set(db.scalars(select(Customer.id).where(Customer.id.in_(wanted or [-1]))).all())
    if set(wanted) - found:
        raise HTTPException(422, "有的甲方不存在")
    for row in db.scalars(select(ClientAccountCustomer).where(ClientAccountCustomer.user_id == target.id)).all():
        db.delete(row)
    db.flush()
    for cid in wanted:
        db.add(ClientAccountCustomer(user_id=target.id, customer_id=cid, granted_by_user_id=user.id))
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="client_account.customers",
                    target_table="users", target_id=str(target.id), detail=f"customers={wanted}"[:1000]))
    db.commit()
    return _account_dict(db, ScopeResolver(db), target)
