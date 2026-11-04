"""
渊博579 HR V7 — 对外接口（ybkpi.com / 卸柜记录软件 / 其他系统）

鉴权：Header `X-API-Key`（在「作业记录 → WMS 接入」创建接入源，按需勾选权限范围）
  GET  /api/v1/ext/ping                         查看密钥所属接入源与权限
  POST /api/v1/ext/operations      ops:write     推送作业记录（同 /api/v1/ops/ingest）
  POST /api/v1/ext/containers      containers:write  推送装卸柜记录
  GET  /api/v1/ext/employees       employees:read    读取人员信息（json / csv，可增量）
  POST /api/v1/ext/kpis            ops:write     WMS 推送仓内日指标（SLA 月报用：收货准确率、当日发出率、
                                                 账实相符率、货损、异常数）；仓库固定为接入源绑定的仓库，
                                                 按（仓库、客户编码、日期）覆盖；单次 ≤ 60 行、每行 metrics ≤ 20 KB

人员接口只返回对接所需的最少字段（工号、姓名、状态、仓库、岗位、等级、入离职日期、
在该系统的操作员账号），不含电话、证件、税号、银行账户、薪资。
指标接口只保存已知的计数字段和异常类别，其他内容（客户名、SKU、地址等）一律丢弃、不入库。
"""
from __future__ import annotations
import csv
import io
import json
import re
from datetime import date, datetime
from typing import Optional
from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import select, or_
from sqlalchemy.orm import Session
from backend.database import get_db
from backend.models.employee import Employee
from backend.models.supplier import Supplier
from backend.models.container import ContainerRecord
from backend.models.operation import OperatorAlias
from backend.routers.operations import _placement_windows, authenticate_source, source_scopes, ingest, API_SCOPES
from backend.services.ops_ingest import Matcher, SYSTEM_PRESETS, _placed_on, build_external_reference, normalize_operator_mapping
from backend.services.sequence import next_sequence_no, make_prefix

router = APIRouter(prefix="/api/v1/ext", tags=["external"])
MAX_CONTAINERS = 500
_TIME = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)")


@router.get("/ping")
def ping(x_api_key: Optional[str] = Header(None), db: Session = Depends(get_db)):
    """连通性测试：返回密钥所属接入源与权限范围（任何有效密钥都可调用）。"""
    src = authenticate_source(db, x_api_key, None)
    return {"source": src.name, "system": src.system, "system_label": SYSTEM_PRESETS.get(src.system, {}).get("label"),
            "scopes": {s: API_SCOPES[s] for s in source_scopes(src)}, "server_time": datetime.utcnow().isoformat() + "Z"}


@router.post("/operations")
def push_operations(payload: dict | list = Body(...), x_api_key: Optional[str] = Header(None),
                    dry_run: bool = Query(False), db: Session = Depends(get_db)):
    """推送作业记录（与 /api/v1/ops/ingest 相同的格式与幂等规则）。"""
    return ingest(payload=payload, x_api_key=x_api_key, dry_run=dry_run, db=db)


# ── 装卸柜 ────────────────────────────────────────────────────────────
def _container_type(v) -> str:
    s = str(v or "").strip().upper().replace(" ", "").replace("'", "").replace("FT", "").replace("尺", "")
    if s in ("LKW", "TRUCK", "卡车", "货车"):
        return "LKW"
    if s.startswith("45"):
        return "45HC"
    if s.startswith("40") and ("HC" in s or "HQ" in s or "高" in s):
        return "40HC"
    if s.startswith("40"):
        return "40GP"
    if s.startswith("20"):
        return "20GP"
    raise ValueError(f"未知柜型：{v}（20GP / 40GP / 40HC / 45HC / LKW）")


def _load_type(v) -> str:
    s = str(v or "unload").strip().lower()
    if s in ("unload", "卸", "卸柜", "卸货", "entladen", "entladung", "u"):
        return "unload"
    if s in ("load", "装", "装柜", "装货", "beladen", "beladung", "l"):
        return "load"
    raise ValueError(f"未知装卸类型：{v}（unload / load）")


def _time(v) -> Optional[str]:
    if v in (None, ""):
        return None
    s = str(v).strip()
    if "T" in s or " " in s:  # ISO datetime → HH:MM
        s = s.replace("T", " ").split(" ")[1]
    m = _TIME.match(s)
    if not m:
        raise ValueError(f"时间格式应为 HH:MM：{v}")
    return f"{int(m.group(1)):02d}:{m.group(2)}"


def _date(v) -> date:
    if isinstance(v, date):
        return v
    s = str(v or "").strip()
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(s[:10], fmt).date()
        except ValueError:
            pass
    raise ValueError(f"日期格式无效：{v}")


def _g(r: dict, *keys):
    for k in keys:
        if r.get(k) not in (None, ""):
            return r[k]
    return None


def _employee_assigned_to_warehouse(emp: Employee, warehouse_code: str) -> bool:
    if emp.primary_warehouse == warehouse_code:
        return True
    try:
        secondary = json.loads(emp.secondary_warehouses or "[]")
    except (TypeError, json.JSONDecodeError):
        secondary = []
    return isinstance(secondary, list) and warehouse_code in secondary


@router.post("/containers")
def push_containers(payload: dict | list = Body(...), x_api_key: Optional[str] = Header(None),
                    dry_run: bool = Query(False), db: Session = Depends(get_db)):
    """
    推送装卸柜记录。Body: {"records":[{...}]} 或数组。每条：
      external_id*  对方系统的记录 ID（幂等键；同一 ID 再次推送时，未审批的记录会被更新）
      container_no* 柜号     work_date* 作业日期     warehouse_code（默认取接入源默认仓库）
      container_type 20GP/40GP/40HC/45HC/LKW    load_type unload/load（默认 unload）
      start_time / end_time  HH:MM     workers  工号或该系统操作员账号的数组
      seal_no 封条号     video_recorded 是否录像     notes 备注
    外部推送始终进入待审批；之后由工人、甲方和公司分别核对工时与计件。
    同一个仓、同一个柜、同一天、同一装卸方向已经有一条没驳回的柜记录（比如现场已经录了）时，不再建第二条：
    这一行进 errors，existing_cn_no 写明已有的柜记录号，组员在那一条上补（「卸柜记录 › 改人员 / 组薪」）。
    """
    from types import SimpleNamespace
    from backend.routers.containers import _duplicate_refusal, _same_container   # R3-M3: the B2-M7 key check
    src = authenticate_source(db, x_api_key, "containers:write")
    records = payload.get("records") if isinstance(payload, dict) else payload
    if not isinstance(records, list) or not all(isinstance(r, dict) for r in records):
        raise HTTPException(400, "records must be a list of objects")
    if len(records) > MAX_CONTAINERS:
        raise HTTPException(413, f"单次最多 {MAX_CONTAINERS} 条")
    try:
        operator_mapping = normalize_operator_mapping(json.loads(src.operator_mapping or "{}"))
    except (json.JSONDecodeError, ValueError) as exc:
        raise HTTPException(422, "接入源的操作员映射无效，请修正后再推送") from exc
    matcher = Matcher(db, src.system, operator_mapping=operator_mapping)
    created, updated, skipped, errors, warnings = 0, 0, 0, [], []
    # the same people the WMS gate and /ops/ingest admit: home / secondary warehouse, or a placement there on the day
    windows = _placement_windows(db, src.default_warehouse) if (src.default_warehouse or "").strip() else {}
    for idx, r in enumerate(records, 1):
        try:
            raw_ext = str(_g(r, "external_id", "id", "record_id") or "").strip()
            cno = str(_g(r, "container_no", "柜号", "container") or "").strip()[:30]
            if not raw_ext or not cno:
                raise ValueError("缺少 external_id 或 container_no")
            requested_wh = str(_g(r, "warehouse_code", "warehouse") or "").strip().upper()[:10]
            wh = (src.default_warehouse or "").strip().upper()
            if not wh:
                raise ValueError("接入源未绑定默认仓库")
            if requested_wh and requested_wh != wh:
                raise ValueError("记录仓库与接入源绑定仓库不符")
            ext = build_external_reference(f"{src.id}:{src.system}:{wh}", raw_ext, max_length=100)
            fields = dict(
                ingest_source_id=src.id,
                container_no=cno, work_date=_date(_g(r, "work_date", "date")), warehouse_code=wh,
                container_type=_container_type(_g(r, "container_type", "type") or "20GP"),
                load_type=_load_type(_g(r, "load_type")), start_time=_time(_g(r, "start_time", "start")),
                end_time=_time(_g(r, "end_time", "end")),
                seal_no=(str(r["seal_no"])[:50] if r.get("seal_no") else None),
                video_recorded=bool(r.get("video_recorded", False)),
                notes=(str(r["notes"])[:2000] if r.get("notes") else None),
            )
            workers = r.get("workers") or []
            if not isinstance(workers, list):
                raise ValueError("workers 应为数组")
            ids, unknown, suggested = [], [], {}
            for w in workers:
                key = (w.get("emp_no") or w.get("operator") or w.get("name")) if isinstance(w, dict) else w
                text = str(key).strip() if key not in (None, "") else ""
                # 0.12: the same matching as /ops/ingest — normalised number, aliases (external account IDs), no name
                # fallback — on the record's work date (R-P3: an alias of a leaver still stands for the last day)
                emp = matcher.employee(text, text, fields["work_date"]) if text else None
                if emp is None:
                    unknown.append(str(key))
                    # a name only gives candidate suggestions (same name, employed that day, at this site): HR adds the
                    # person to the container record by hand — nobody is attached automatically, no alias is made
                    n = len(matcher.name_candidates(text, fields["work_date"], wh)) if text else 0
                    if n:
                        suggested[str(key)] = n
                elif not (_employee_assigned_to_warehouse(emp, wh) or _placed_on(windows, emp.id, fields["work_date"])):
                    raise ValueError(f"员工 {key} 不属于接入源绑定仓库，作业日也没有派驻到这个仓")
                elif emp.id not in ids:
                    ids.append(emp.id)
            if unknown:
                warnings.append({"row": idx, "external_id": ext, "unmatched_workers": unknown,
                                 # how many candidates HR has per unknown worker (no other person's data goes back)
                                 "candidates": suggested})
            fields["worker_ids"] = json.dumps(ids)
            fields["group_size"] = max(len(ids) + len(unknown), 1)

            existing = db.scalar(select(ContainerRecord).where(
                ContainerRecord.source_system == src.system,
                ContainerRecord.warehouse_code == wh,
                ContainerRecord.external_ref == ext,
            ))
            if existing is None:
                # Adopt an older unqualified key once, preserving idempotency during rollout.
                legacy = db.scalar(select(ContainerRecord).where(
                    ContainerRecord.source_system == src.system,
                    ContainerRecord.warehouse_code == wh,
                    ContainerRecord.external_ref == raw_ext,
                ))
                if legacy is not None:
                    legacy.external_ref = ext
                    existing = legacy
            if existing is not None and existing.approval_status != "pending":
                skipped += 1  # 已审批的记录不被外部覆盖
                continue
            # R3-M3 (B2-M7): one physical container is one record per site, day and direction. A second, crew-less record
            # of a container the site already recorded would hold that crew's container pay (pay_gate, F-M2). Not created
            # (and a pending record of ours is not moved onto that key); the row names the record to complete instead.
            key = SimpleNamespace(id=existing.id if existing is not None else None, container_no=cno, warehouse_code=wh,
                                  work_date=fields["work_date"], load_type=fields["load_type"])
            if (other := _same_container(db, key)) is not None:
                errors.append({"row": idx, "external_id": ext, "existing_cn_no": other.cn_no,
                               "error": _duplicate_refusal(key, other).detail})
                continue
            if existing is not None:
                for k, v in fields.items():
                    setattr(existing, k, v)
                updated += 1
            else:
                cn = ContainerRecord(**fields, cn_no=next_sequence_no(db, ContainerRecord, ContainerRecord.cn_no, make_prefix("CN")),
                                     source_system=src.system, external_ref=ext,
                                     approval_status="pending")
                db.add(cn)
                db.flush()
                created += 1
        except (ValueError, TypeError) as e:
            errors.append({"row": idx, "error": str(e)})
    if dry_run:
        db.rollback()
    else:
        src.last_used_at = datetime.utcnow()
        src.total_received = (src.total_received or 0) + created
        db.commit()
    return {"received": len(records), "created": created, "updated": updated, "skipped_approved": skipped,
            "errors": errors, "warnings": warnings, "dry_run": dry_run}


# ── 人员信息 ──────────────────────────────────────────────────────────
EMP_FIELDS = ["emp_no", "name", "status", "warehouse_code", "position", "grade", "biz_line", "source_type",
              "supplier", "join_date", "leave_date", "operator_accounts", "updated_at"]


@router.get("/employees")
def export_employees(
    status: str = Query("all", pattern="^(active|inactive|all)$"),
    warehouse: Optional[str] = Query(None),
    updated_since: Optional[datetime] = Query(None, description="增量同步：只返回此时间后变更的人员（UTC）"),
    format: str = Query("json", pattern="^(json|csv)$"),
    x_api_key: Optional[str] = Header(None),
    db: Session = Depends(get_db),
):
    src = authenticate_source(db, x_api_key, "employees:read")
    bound_warehouse = (src.default_warehouse or "").strip().upper()
    if not bound_warehouse:
        raise HTTPException(403, "接入源必须绑定一个有效仓库")
    if warehouse and warehouse.strip().upper() != bound_warehouse:
        raise HTTPException(403, "接入源不能读取其他仓库人员")
    stmt = select(Employee).where(
        or_(
            Employee.primary_warehouse == bound_warehouse,
            Employee.secondary_warehouses.like(f'%"{bound_warehouse}"%'),
        )
    ).order_by(Employee.emp_no)
    if status != "all":
        stmt = stmt.where(Employee.status == status)
    if updated_since:
        stmt = stmt.where(Employee.updated_at >= updated_since.replace(tzinfo=None))
    emps = db.scalars(stmt).all()
    suppliers = {s.id: s.name for s in db.scalars(select(Supplier)).all()}
    aliases: dict[int, list[str]] = {}
    for a in db.scalars(select(OperatorAlias).where(OperatorAlias.system.in_([src.system, "*"]))).all():
        aliases.setdefault(a.employee_id, []).append(a.alias)
    rows = [{
        "emp_no": e.emp_no, "name": e.name, "status": e.status, "warehouse_code": bound_warehouse,
        "position": e.position, "grade": e.grade, "biz_line": e.biz_line, "source_type": e.source_type,
        "supplier": suppliers.get(e.supplier_id) if e.supplier_id else None,
        "join_date": e.join_date.isoformat() if e.join_date else None,
        "leave_date": e.leave_date.isoformat() if e.leave_date else None,
        "operator_accounts": aliases.get(e.id, []),
        "updated_at": e.updated_at.isoformat() + "Z" if e.updated_at else None,
    } for e in emps]
    src.last_used_at = datetime.utcnow()
    db.commit()
    if format == "csv":
        buf = io.StringIO()
        buf.write("﻿")  # Excel 识别 UTF-8
        w = csv.DictWriter(buf, fieldnames=EMP_FIELDS)
        w.writeheader()
        for r in rows:
            w.writerow({**r, "operator_accounts": "|".join(r["operator_accounts"])})
        return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv; charset=utf-8",
                                 headers={"Content-Disposition": "attachment; filename=employees.csv"})
    return {"count": len(rows), "generated_at": datetime.utcnow().isoformat() + "Z", "employees": rows}


# ── WMS 仓内日指标（SLA 月报）────────────────────────────────────────────
MAX_KPI_ROWS = 60
MAX_KPI_METRICS_BYTES = 20 * 1024
# the counters the SLA report reads; everything else in metrics is dropped (never stored)
KPI_FIELDS = {
    "receiving": ("asn_closed", "asn_with_discrepancy", "boxes_expected", "boxes_received", "accuracy"),
    "outbound": ("orders_due", "shipped_same_day", "same_day_rate"),
    "inventory": ("count_lines", "lines_with_variance", "accuracy"),
    "exceptions": ("opened",),
    "damage": ("count", "units_handled", "per_10k"),
}


def _kpi_number(value):
    import math
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) and 0 <= value <= 1e9 else None


def clean_kpi_metrics(raw: dict) -> dict:
    """Known counters (numbers ≥ 0) and exception category codes / labels only."""
    out: dict = {}
    for section, keys in KPI_FIELDS.items():
        part = raw.get(section)
        if isinstance(part, dict):
            out[section] = {k: _kpi_number(part.get(k)) for k in keys}
    exc = raw.get("exceptions")
    if isinstance(exc, dict) and isinstance(exc.get("by_category"), list):
        cats = []
        for c in exc["by_category"][:20]:
            if isinstance(c, dict) and isinstance(c.get("category"), str) and _kpi_number(c.get("count")) is not None:
                cats.append({"category": c["category"][:40], "label": str(c.get("label") or c["category"])[:60], "count": int(c["count"])})
        out.setdefault("exceptions", {})["by_category"] = cats
    dmg = raw.get("damage")
    if isinstance(dmg, dict) and isinstance(dmg.get("categories"), list):
        out.setdefault("damage", {})["categories"] = [x[:40] for x in dmg["categories"][:20] if isinstance(x, str)]
    return out


@router.post("/kpis")
def push_kpis(payload: dict = Body(...), x_api_key: Optional[str] = Header(None), db: Session = Depends(get_db)):
    """
    WMS 推送仓内日指标（SLA 月报 › WMS 指标）。Body:
      {"warehouse_code": "W1"（可空，必须是接入源绑定的仓库）,
       "rows": [{"day": "2026-10-31", "client": "KC1"（WMS 客户编码；"" = 全部客户合计）,
                 "metrics": {"receiving": {...}, "outbound": {...}, "inventory": {...}, "exceptions": {...}, "damage": {...}}}]}
    同一（仓库、客户编码、日期）再次推送时覆盖；只保存计数，不保存客户名、SKU、地址。
    """
    from sqlalchemy.exc import IntegrityError
    from datetime import timedelta
    from backend.models.wms_kpi import WmsKpiDaily
    src = authenticate_source(db, x_api_key, "ops:write")
    wh = (src.default_warehouse or "").strip().upper()
    rows = payload.get("rows")
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise HTTPException(422, "rows 应为对象数组")
    if len(rows) > MAX_KPI_ROWS:
        raise HTTPException(413, f"单次最多 {MAX_KPI_ROWS} 行")
    requested = str(payload.get("warehouse_code") or "").strip().upper()
    if requested and requested != wh:
        raise HTTPException(422, f"仓库 {requested} 与接入源绑定的仓库 {wh} 不符")
    latest = datetime.utcnow().date() + timedelta(days=1)  # the WMS's local day may be ahead of UTC
    items: dict[tuple[str, date], dict] = {}
    for idx, r in enumerate(rows, 1):
        row_wh = str(r.get("warehouse_code") or "").strip().upper()
        if row_wh and row_wh != wh:
            raise HTTPException(422, f"第 {idx} 行的仓库 {row_wh} 与接入源绑定的仓库 {wh} 不符")
        try:
            day = date.fromisoformat(str(r.get("day") or "")[:10])
        except ValueError:
            raise HTTPException(422, f"第 {idx} 行 day 应为 YYYY-MM-DD")
        if day > latest:
            raise HTTPException(422, f"第 {idx} 行的日期 {day} 在未来")
        client = r.get("client") if r.get("client") is not None else ""
        if not isinstance(client, str) or len(client.strip()) > 100:
            raise HTTPException(422, f"第 {idx} 行 client 应为不超过 100 个字符的客户编码")
        metrics = r.get("metrics")
        if not isinstance(metrics, dict):
            raise HTTPException(422, f"第 {idx} 行 metrics 应为对象")
        if len(json.dumps(metrics, ensure_ascii=False).encode()) > MAX_KPI_METRICS_BYTES:
            raise HTTPException(413, f"第 {idx} 行 metrics 超过 20 KB")
        items[(client.strip(), day)] = clean_kpi_metrics(metrics)
    now = datetime.utcnow()
    created = updated = 0
    for (client, day), metrics in items.items():
        text = json.dumps(metrics, ensure_ascii=False, sort_keys=True)
        row = db.scalar(select(WmsKpiDaily).where(WmsKpiDaily.warehouse_code == wh, WmsKpiDaily.client == client, WmsKpiDaily.day == day))
        if row is None:
            db.add(WmsKpiDaily(warehouse_code=wh, client=client, day=day, metrics_json=text, ingest_source_id=src.id, received_at=now))
            created += 1
        else:
            row.metrics_json, row.ingest_source_id, row.received_at = text, src.id, now
            updated += 1
    src.last_used_at = now
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "同一天的指标正在被另一次推送写入，请稍后重试")
    return {"received": len(rows), "created": created, "updated": updated, "warehouse_code": wh}
