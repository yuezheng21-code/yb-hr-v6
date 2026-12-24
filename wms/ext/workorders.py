"""作业中枢 · 标准工单 (canonical work orders) — P0-1 + P0-2 of docs/WMS作业中枢与仓库方系统对接方案.md.

The warehouse owner's WMS / ERP stays the stock and order master. Its work reaches this warehouse as files
(CSV / XLSX, the file channel below); the API / webhook / EDI adapters of P1 feed the same intake
(``receive_work_order``). Every document version becomes one WorkOrder per (external system, doc no, version):

    received ─ mapping found ─→ 待接单 ─ accept (scope + capacity) ─→ accepted ─ release ─→ released → in_progress → done
       └ no mapping → pending_mapping (异常中心) ─ mapping added (local or HR snapshot) ─→ 待接单        └ exception / cancelled
    待接单 / 待映射 / 已接单 ─ reject (reason code) ─→ rejected

Hard rules
· A work order describes the result; it never names our workers. On werkvertrag (Yuan Bo) and dienstvertrag
  (CDW) work packages an assignee sent by the owner is IGNORED and logged (WorkOrderEvent assignee_ignored);
  only aueg (Rental 579) packages keep it. The bulk import of main.py follows the same rule through
  ``bulk_assignee_policy`` / ``log_assignee_ignored``.
· Unmapped orders are neither accepted, dispatched nor billed: they wait in the pending-mapping pool and raise one
  exception per (system, doc type, owner, task type) in the exception centre.
· SKUs, serials, LPNs and customer data stay in this WMS (WorkOrderLine). The WorkTask made at release carries only
  codes and counts, so nothing item-level can leak towards HR (wms/EU_CROSS_BORDER_OPERATING_MODEL.md).
· Columns of an owner's export that are not in the whitelist (WO_COLUMNS) are dropped, never stored. The import job
  keeps the recognised columns of rejected rows only (for the error CSV); accepted rows are not kept there at all.
· The idempotency key is (tenant, system, doc no, version): importing the same file again creates nothing.
  A higher version supersedes an older one that was not released yet; after release it raises an exception
  for the dispatcher instead. A lower version than one already received is ignored as stale.
"""
from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import logging
import re
import zipfile
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

import main
from main import BulkImportJob, Tenant, User, WorkTask, db_session, require_roles, utcnow
from ext.common import as_dict, bad, ledger, raise_exception
from ext.models import (Client, ExternalIdMap, ExternalSystem, InboundOrder, ReturnOrder, VasOrder, WmsException,
                        WorkOrder, WorkOrderEvent, WorkOrderLine, WorkOrderMapping)

log = logging.getLogger("wms.workorders")
router = APIRouter(prefix="/api/v2", tags=["wms work hub (作业中枢)"])
WAREHOUSE_TZ = ZoneInfo("Europe/Berlin")

# ── vocabularies ─────────────────────────────────────────────────────────────

DELIVERY_MODELS = {"werkvertrag": "承揽（Yuan Bo）", "dienstvertrag": "服务合同（CDW）", "aueg": "派遣（Rental 579）"}
SYSTEM_KINDS = {"file": "文件（CSV / Excel）", "api": "接口", "edi": "EDI"}
SYSTEM_TYPES = {"generic_csv": "通用 CSV / Excel", "lingxing": "领星 WMS", "eccang": "易仓 WMS", "mabang": "马帮",
                "jtl": "JTL", "xentral": "Xentral", "plentymarkets": "plentymarkets", "sap": "SAP", "other": "其他 / 自研"}
TASK_TYPES = {"unload": "卸柜", "receive": "收货", "putaway": "上架", "pick": "拣货", "pack": "打包", "outbound": "出库交运",
              "return_inspection": "退货鉴定", "repair": "维修", "relabel": "换标", "kitting": "组套", "dekitting": "拆套",
              "photo": "拍照", "inspection": "质检", "repack": "重新包装", "destruction": "销毁", "count": "盘点",
              "transfer": "调拨 / 移库", "claims": "售后理赔", "customs": "清关协同", "other": "其他"}
STATUSES = {"received": "待接单", "pending_mapping": "待映射", "accepted": "已接单", "rejected": "已拒单",
            "released": "已放行", "in_progress": "执行中", "done": "已完成", "exception": "异常", "cancelled": "已取消"}
OPEN_STATUSES = ("received", "pending_mapping", "accepted")          # not released yet
LIVE_STATUSES = ("released", "in_progress", "exception")            # internal object exists, work may be running
CAPACITY_STATUSES = ("accepted", "released", "in_progress", "done", "exception")
REJECT_REASONS = {
    "out_of_scope": "超出合同范围（货主 / 库区 / 作业类型）",
    "capacity": "超出约定产能（请改期）",
    "incomplete": "资料不全（明细 / 时间 / 证据要求）",
    "no_mapping": "没有对应的工作包",
    "avv_missing": "含终端客户数据，但未签 AVV",
    "reschedule": "时间窗不可行，请改期",
    "duplicate": "重复单据",
    "other": "其他（必须写说明）",
}
RELEASE_TARGETS = {"auto": "自动", "task": "作业任务（WorkTask）", "return": "退货单", "vas": "增值单", "inbound": "入库单"}
CAPACITY_UNITS = {"orders": "单", "units": "件"}
# WorkTask.kind for a released work order
TASK_KIND = {"unload": "inbound", "receive": "inbound", "putaway": "inbound", "pick": "outbound", "pack": "outbound",
             "outbound": "outbound", "return_inspection": "return", "transfer": "transfer"}
VAS_SERVICES = {"relabel", "kitting", "dekitting", "photo", "inspection", "repack"}
# default task type for a document type when the file has no task_type column
DOC_TYPE_TASKS = {"asn": "receive", "inbound": "receive", "receipt": "receive", "return": "return_inspection",
                  "rma": "return_inspection", "outbound": "pick", "repair": "repair", "destruction": "destruction",
                  "relabel": "relabel", "count": "count"}
# bulk import module (main.BULK_MODULES) → task type, for the assignee rule of the bulk import
BULK_TASK_TYPES = {"headhaul": "transfer", "customs": "customs", "inbound": "receive", "putaway": "putaway",
                   "inventory": "count", "picking": "pick", "outbound": "outbound", "returns": "return_inspection",
                   "destruction": "destruction", "claims": "claims"}

# File-channel whitelist: canonical field → (Chinese label, accepted header aliases). Anything else is dropped.
WO_COLUMNS: dict[str, tuple[str, list[str]]] = {
    "doc_no": ("单号", ["external_doc_no", "单据号", "工单号", "订单号", "docno", "document_no", "order_no", "reference"]),
    "version": ("版本", ["external_version", "版本号", "sequence", "seq", "revision"]),
    "doc_type": ("单据类型", ["external_doc_type", "单据类型", "类型", "document_type", "order_type"]),
    "owner_code": ("货主代码", ["货主", "客户代码", "client_code", "customer_code", "owner"]),
    "warehouse_code": ("仓库代码", ["仓库", "warehouse"]),
    "task_type": ("作业类型", ["作业", "operation_type", "service_type"]),
    "priority": ("时效等级", ["加急", "时效", "优先级", "urgency"]),
    "earliest_start": ("最早开始", ["最早开始时间", "可作业时间", "start_after", "available_from"]),
    "due_at": ("截止时间", ["截止", "要求完成时间", "deadline", "due", "due_date"]),
    "result_spec": ("结果要求", ["要求", "作业要求", "result", "requirements"]),
    "required_evidence": ("证据要求", ["证据", "照片要求", "evidence"]),
    "contains_personal_data": ("含终端客户数据", ["含个人数据", "personal_data", "pii"]),
    "sku": ("SKU", ["商品编码", "产品编码", "item", "item_no"]),
    "fnsku": ("FNSKU", []),
    "lpn": ("LPN", ["license_plate_number", "箱号"]),
    "serial_no": ("序列号", ["serial", "sn", "imei"]),
    "qty": ("数量", ["quantity", "预计数量", "expected_qty"]),
    "disposition_hint": ("预处置", ["disposition", "处置", "处置建议"]),
    "target_sku": ("新 SKU（换标）", ["new_sku", "目标sku"]),
    "assigned_employee_no": ("指定工号（仅派遣）", ["工号", "作业员", "employee_no"]),
}
HEADER_FIELDS = ("doc_type", "owner_code", "warehouse_code", "task_type", "priority", "earliest_start", "due_at",
                 "result_spec", "required_evidence", "contains_personal_data", "assigned_employee_no")
LINE_FIELDS = ("sku", "fnsku", "lpn", "serial_no", "qty", "disposition_hint", "target_sku")
FIELD_LIMITS = {"doc_no": 120, "version": 40, "doc_type": 30, "owner_code": 100, "warehouse_code": 80, "sku": 120,
                "fnsku": 60, "lpn": 120, "serial_no": 120, "disposition_hint": 40, "target_sku": 120,
                "assigned_employee_no": 80, "result_spec": 4000, "required_evidence": 500}
MAX_ROWS = 5000
HEADER_SCAN_ROWS = 10  # the header may sit below a title / report row: the first of these rows with a doc no column
CLEAN_MARK = "recognised_only"  # import job (BulkImportJob 'wo:…') keeps recognised columns only (cleanup_legacy_data)
SECRET_HINT = re.compile(r"secret|passw|token|api[_-]?key|app[_-]?key|credential|private|signature", re.I)


def _norm(header: str) -> str:
    return re.sub(r"[\s_\-/.:：（）()\[\]]+", "", (header or "").strip().lower())


ALIASES: dict[str, str] = {}
for _field, (_label, _aliases) in WO_COLUMNS.items():
    for _name in (_field, _label, *_aliases):
        ALIASES.setdefault(_norm(_name), _field)
TASK_TYPE_BY_LABEL = {_norm(label): code for code, label in TASK_TYPES.items()} | {_norm(c): c for c in TASK_TYPES}

try:  # exception-centre labels for the categories raised here
    from ext.monitor import CATEGORY_LABELS
    CATEGORY_LABELS.update({"work_order_unmapped": "工单待映射（无工作包）", "work_order_amended": "已放行的工单收到新版本",
                            "work_order_cancelled_live": "作业中的工单被取消"})
except ImportError:  # pragma: no cover
    pass


# ── helpers ──────────────────────────────────────────────────────────────────

def _json(text: Optional[str], default: Any) -> Any:
    try:
        return json.loads(text) if text else default
    except (TypeError, ValueError):
        return default


def system_settings(system: ExternalSystem) -> dict:
    data = _json(system.settings_json, {})
    return data if isinstance(data, dict) else {}


def _check_no_secrets(obj: Any, path: str = "") -> None:
    if isinstance(obj, dict):
        for key, value in obj.items():
            if SECRET_HINT.search(str(key)):
                bad(422, f"设置里不能放密钥或口令（{path}{key}）：接口凭证以后在连接器里加密保存，不放在这里")
            _check_no_secrets(value, f"{path}{key}.")
    elif isinstance(obj, list):
        for value in obj:
            _check_no_secrets(value, path)


def _owner_scope(system: ExternalSystem) -> list[str]:
    return [x.strip() for x in re.split(r"[,;，；\s]+", system.owner_scope or "") if x.strip()]


def _scope_text(text: str) -> str:
    return ",".join(dict.fromkeys(x.strip() for x in re.split(r"[,;，；\s]+", text or "") if x.strip()))


def _version_key(version: str) -> tuple:
    parts = (version or "").strip().split(".")
    if parts and all(p.isdigit() for p in parts):
        return (0, tuple(int(p) for p in parts))
    return (1, (version or "").strip())


def _local_day(value: Optional[datetime]) -> date:
    return main.as_utc(value or utcnow()).astimezone(WAREHOUSE_TZ).date()


def _event(db: Session, tenant_id: str, wo: Optional[WorkOrder], event: str, detail: str = "", *,
           actor_id: str = "", ref_no: str = "") -> None:
    db.add(WorkOrderEvent(tenant_id=tenant_id, work_order_id=wo.id if wo else None,
                          ref_no=(ref_no or (f"{wo.external_doc_no}@{wo.external_version}" if wo else ""))[:160],
                          event=event[:40], detail=detail[:4000], actor_id=actor_id or ""))


def _id_map(db: Session, tenant_id: str, system_id: str, object_type: str, external_id: str, internal_id: str) -> None:
    exists = db.scalar(select(ExternalIdMap.id).where(ExternalIdMap.tenant_id == tenant_id, ExternalIdMap.system_id == system_id,
        ExternalIdMap.object_type == object_type, ExternalIdMap.external_id == external_id[:160]))
    if not exists:
        db.add(ExternalIdMap(tenant_id=tenant_id, system_id=system_id, object_type=object_type,
                             external_id=external_id[:160], internal_id=internal_id))


def _system(db: Session, tenant_id: str, system_id: str) -> ExternalSystem:
    row = db.scalar(select(ExternalSystem).where(ExternalSystem.id == system_id, ExternalSystem.tenant_id == tenant_id))
    if row is None:
        bad(404, "外部系统不存在：先在「工单映射 / 外部系统」登记")
    return row


def _wo(db: Session, user: User, wo_id: str, *, lock: bool = False) -> WorkOrder:
    stmt = select(WorkOrder).where(WorkOrder.id == wo_id, WorkOrder.tenant_id == user.tenant_id)
    if lock:  # the locked read refreshes an order this session already loaded (accept reads it first, unlocked)
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    row = db.scalar(stmt)
    if row is None:
        bad(404, "工单不存在")
    return row


def _lines(db: Session, wo: WorkOrder) -> list[WorkOrderLine]:
    return list(db.scalars(select(WorkOrderLine).where(WorkOrderLine.work_order_id == wo.id).order_by(WorkOrderLine.line_no)).all())


# ── mapping (3.4) ────────────────────────────────────────────────────────────

def resolve_mapping(db: Session, tenant_id: str, system_id: Optional[str], doc_type: str, owner_code: str,
                    task_type: str) -> Optional[WorkOrderMapping]:
    """Most specific active mapping for (system, doc type, owner, task type); NULL / '' fields of a mapping match
    anything. system_id None (bulk import) only matches mappings valid for any system. On equal specificity the
    HR snapshot wins over a local row (HR is the master of mappings), then the newest row."""
    stmt = select(WorkOrderMapping).where(WorkOrderMapping.tenant_id == tenant_id, WorkOrderMapping.active.is_(True),
        WorkOrderMapping.external_doc_type.in_([doc_type or "", ""]), WorkOrderMapping.task_type.in_([task_type or "", ""]),
        (WorkOrderMapping.owner_code.is_(None)) | (WorkOrderMapping.owner_code.in_([owner_code or "", ""])))
    if system_id:
        stmt = stmt.where((WorkOrderMapping.external_system_id.is_(None)) | (WorkOrderMapping.external_system_id == system_id))
    else:
        stmt = stmt.where(WorkOrderMapping.external_system_id.is_(None))
    best, best_key = None, None
    for m in db.scalars(stmt).all():
        score = (8 if system_id and m.external_system_id == system_id else 0) + (4 if m.owner_code and m.owner_code == owner_code else 0) \
            + (2 if m.external_doc_type and m.external_doc_type == doc_type else 0) + (1 if m.task_type and m.task_type == task_type else 0)
        key = (score, m.source == "hr_snapshot", main.as_utc(m.updated_at or m.created_at or utcnow()))
        if best_key is None or key > best_key:
            best, best_key = m, key
    return best


def _apply_mapping(db: Session, wo: WorkOrder, m: Optional[WorkOrderMapping], actor_id: str = "") -> None:
    if m is None:
        wo.mapping_id = wo.work_package_code = wo.operation_code = None
        wo.delivery_model, wo.status = "", "pending_mapping"
    else:
        wo.mapping_id, wo.work_package_code = m.id, m.work_package_code
        wo.operation_code, wo.delivery_model, wo.status = m.operation_code or None, m.delivery_model, "received"
        if _json(wo.required_evidence_json, []) == [] and _json(m.required_evidence_json, []):
            wo.required_evidence_json = m.required_evidence_json
    if wo.requested_employee_no and wo.delivery_model != "aueg":
        log_assignee_ignored(db, wo.tenant_id, f"{wo.external_doc_no}@{wo.external_version}", wo.requested_employee_no,
                             wo.delivery_model, actor_id=actor_id, work_order_id=wo.id, source="mapping changed")
        wo.requested_employee_no = ""


def _unmapped_key(system_id: str, doc_type: str, owner_code: str, task_type: str) -> str:
    raw = f"{system_id}|{doc_type}|{owner_code}|{task_type}"
    return "wo-unmapped:" + hashlib.sha1(raw.encode()).hexdigest()[:24]


def _sync_unmapped_exception(db: Session, tenant_id: str, system_id: str, doc_type: str, owner_code: str, task_type: str) -> None:
    """One exception per mapping gap (not per order), message kept current, resolved when the gap is closed."""
    db.flush()
    pending_stmt = select(WorkOrder).where(WorkOrder.tenant_id == tenant_id, WorkOrder.status == "pending_mapping",
        WorkOrder.external_system_id == system_id, WorkOrder.external_doc_type == doc_type,
        WorkOrder.owner_code == owner_code, WorkOrder.task_type == task_type).order_by(WorkOrder.received_at)
    pending = db.scalars(pending_stmt).all()
    key = _unmapped_key(system_id, doc_type, owner_code, task_type)
    row = db.scalar(select(WmsException).where(WmsException.tenant_id == tenant_id, WmsException.dedupe_key == key))
    if pending:
        system = db.get(ExternalSystem, system_id)

        def message(n: int) -> str:
            return (f"{n} 张工单没有对应的工作包（待映射）：系统 {system.code if system else system_id} · 单据类型 {doc_type or '—'} · "
                    f"货主 {owner_code or '—'} · 作业类型 {TASK_TYPES.get(task_type, task_type)}。在「工单映射」补一条映射（或等 HR 下发映射表）；"
                    f"映射前不接单、不派工、不开票。")
        if row is None:
            try:  # two imports opening the same new gap at once (PostgreSQL): the unique key decides, the other one updates
                with db.begin_nested():
                    raise_exception(db, tenant_id, "work_order_unmapped", message(len(pending)), dedupe_key=key,
                                    ref_type="work_order", ref_id=pending[0].id, ref_no=pending[0].external_doc_no,
                                    severity="warning", client_code=owner_code)
            except IntegrityError:
                row = db.scalar(select(WmsException).where(WmsException.tenant_id == tenant_id, WmsException.dedupe_key == key))
                if row is None:
                    raise
                pending = db.scalars(pending_stmt).all()  # the other import's orders were committed with the row: count them too
        if row is not None:
            row.message = message(len(pending))
            if row.status == "resolved":
                row.status, row.resolution, row.resolved_at, row.resolved_by = "open", "", None, ""
    elif row is not None and row.status == "open":
        row.status, row.resolution, row.resolved_at = "resolved", "已映射到工作包（工单中枢自动关闭）", utcnow()


def remap_open_orders(db: Session, tenant_id: str, actor_id: str = "") -> int:
    """Re-resolve every order that is not accepted yet (待映射 and 待接单) after the mapping table changed.
    Returns how many orders changed their work package. Caller commits."""
    changed, gaps = 0, set()
    for wo in db.scalars(select(WorkOrder).where(WorkOrder.tenant_id == tenant_id,
                                                 WorkOrder.status.in_(["pending_mapping", "received"]))).all():
        before = (wo.status, wo.mapping_id, wo.work_package_code, wo.delivery_model)
        m = resolve_mapping(db, tenant_id, wo.external_system_id, wo.external_doc_type, wo.owner_code, wo.task_type)
        _apply_mapping(db, wo, m, actor_id)
        after = (wo.status, wo.mapping_id, wo.work_package_code, wo.delivery_model)
        if after != before:
            changed += 1
            _event(db, tenant_id, wo, "mapped" if m else "unmapped",
                   f"工作包 {wo.work_package_code} · 作业代码 {wo.operation_code or '—'} · {DELIVERY_MODELS.get(wo.delivery_model, '')}"
                   if m else "映射已删除或停用，回到待映射", actor_id=actor_id)
        gaps.add((wo.external_system_id, wo.external_doc_type, wo.owner_code, wo.task_type))
    # gaps of orders that left the pending state, plus every gap still open in the exception centre
    for exc in db.scalars(select(WmsException).where(WmsException.tenant_id == tenant_id,
                                                     WmsException.category == "work_order_unmapped", WmsException.status == "open")).all():
        wo = db.get(WorkOrder, exc.ref_id)
        if wo is not None:
            gaps.add((wo.external_system_id, wo.external_doc_type, wo.owner_code, wo.task_type))
    sync_mapping_gaps(db, tenant_id, gaps)
    return changed


def apply_hr_mapping_snapshot(db: Session, tenant_id: str, rows: list[dict], snapshot_version: str) -> dict:
    """Downlink (P0-8): replace this warehouse's source='hr_snapshot' mappings with HR's table, then re-resolve open
    orders. HR is the master; local rows stay as they are (HR rows win on equal specificity). Each row:
      external_system_code ('' / None = any system), external_doc_type ('' = any), owner_code (None / '' = any),
      task_type ('' = any), work_package_code, operation_code, delivery_model (werkvertrag / dienstvertrag / aueg),
      daily_capacity (0 = no limit), capacity_unit (orders / units), release_target (auto / task / return / vas /
      inbound), sop_revision (dict or None: {id, sop_code, version, hash}), required_evidence (list).
    Rows with an unknown system code or invalid values are skipped and reported. Caller commits."""
    systems = {s.code: s.id for s in db.scalars(select(ExternalSystem).where(ExternalSystem.tenant_id == tenant_id)).all()}
    # locked up front in id order, the order an accept locks a package's rows in (lock_package_mappings): updating them
    # one by one in the order of HR's table could deadlock with an accept on PostgreSQL
    existing = {(m.external_system_id, m.external_doc_type, m.owner_code, m.task_type): m for m in db.scalars(
        select(WorkOrderMapping).where(WorkOrderMapping.tenant_id == tenant_id, WorkOrderMapping.source == "hr_snapshot")
        .order_by(WorkOrderMapping.id).with_for_update()).all()}
    seen, skipped, upserted = set(), [], 0
    for i, r in enumerate(rows or []):
        code = (r.get("external_system_code") or "").strip()
        system_id = systems.get(code) if code else None
        model = (r.get("delivery_model") or "").strip().lower()
        task_type = (r.get("task_type") or "").strip()
        package = (r.get("work_package_code") or "").strip().upper()  # HR keeps package numbers in upper case too
        problem = ("unknown external_system_code" if code and not system_id else "delivery_model invalid" if model not in DELIVERY_MODELS
                   else "task_type invalid" if task_type and task_type not in TASK_TYPES else "work_package_code missing" if not package else "")
        if problem:
            skipped.append({"index": i, "reason": problem})
            continue
        key = (system_id, (r.get("external_doc_type") or "").strip().lower()[:30], (r.get("owner_code") or "").strip()[:100] or None, task_type)
        m = existing.get(key)
        if m is None:
            m = WorkOrderMapping(tenant_id=tenant_id, external_system_id=key[0], external_doc_type=key[1], owner_code=key[2],
                                 task_type=key[3], work_package_code=package, source="hr_snapshot")
            db.add(m)
            existing[key] = m
        m.work_package_code, m.operation_code, m.delivery_model = package[:80], (r.get("operation_code") or "")[:60], model
        m.daily_capacity = max(0, int(r.get("daily_capacity") or 0))
        m.capacity_unit = r.get("capacity_unit") if r.get("capacity_unit") in CAPACITY_UNITS else "orders"
        m.release_target = r.get("release_target") if r.get("release_target") in RELEASE_TARGETS else "auto"
        m.sop_revision_json = json.dumps(r["sop_revision"], ensure_ascii=False) if r.get("sop_revision") else None
        m.required_evidence_json = json.dumps(r.get("required_evidence") or [], ensure_ascii=False)
        m.snapshot_version, m.active, m.updated_at = str(snapshot_version)[:40], True, utcnow()
        seen.add(key)
        upserted += 1
    deactivated = 0
    for key, m in existing.items():
        if key not in seen and m.active:
            m.active, m.updated_at = False, utcnow()
            deactivated += 1
    db.flush()
    return {"upserted": upserted, "deactivated": deactivated, "skipped": skipped,
            "remapped": remap_open_orders(db, tenant_id, actor_id="hr_snapshot")}


# ── the assignee rule (3.5, AÜG) ─────────────────────────────────────────────

def log_assignee_ignored(db: Session, tenant_id: str, ref_no: str, employee_no: str, delivery_model: str, *,
                         actor_id: str = "", work_order_id: Optional[str] = None, source: str = "", note: str = "",
                         detail: str = "") -> None:
    """Record that a named worker sent by the warehouse owner was dropped (not an aueg work package). note is appended
    to the standard text; detail replaces it (a case the standard text would misdescribe)."""
    model = DELIVERY_MODELS.get(delivery_model, "未映射到工作包（按非派遣处理）")
    log.warning("assignee from %s ignored: tenant=%s ref=%s delivery_model=%s", source or "import", tenant_id, ref_no,
                delivery_model or "unmapped")
    text = detail or (f"指定工号 {employee_no} 已忽略，任务保持未指派。合同模式：{model}。"
                      "只有派遣（aueg，Rental 579）工作包可以由客户指定作业人员；承揽和服务合同由我方调度员派工。" + note)
    db.add(WorkOrderEvent(tenant_id=tenant_id, work_order_id=work_order_id, ref_no=ref_no[:160], event="assignee_ignored",
                          detail=f"{source + '：' if source else ''}{text}"[:4000], actor_id=actor_id or ""))
    # 0.7 / K19: the WorkOrderEvent above is the compliance record (指令留痕); the site manager gets one exception per
    # document. No employee number in the exception (it is in the event): exceptions are shown on more pages.
    raise_exception(db, tenant_id, "client_named_worker",
                    f"仓库方在单据 {ref_no} 里指定了作业人员，已忽略（{model}：只有派遣工作包可以由客户点名）。"
                    "任务由我方调度员派工；请驻仓经理和仓库方确认，以后不要在承揽 / 服务单据里指定人员。详细记录见工单事件。",
                    dedupe_key=f"client-named-worker:{ref_no}"[:200], ref_type="work_order", ref_id=work_order_id or "",
                    ref_no=ref_no, severity="warning")


def bulk_assignee_policy(db: Session, tenant_id: str, module_code: str, client_code: str) -> dict:
    """For main.py's bulk import: may the file name a worker for (module, client)? Only when the work package the
    row maps to (WorkOrderMapping valid for any system, doc type = module code) is aueg — in HR's snapshot, which is the
    master of a package's model; the mapping's own model only when the snapshot does not list the package. Unmapped =
    not allowed. Returns {"allowed", "delivery_model", "work_package_code", "operation_code", "mapping_id", "note"};
    note names HR's model when the local mapping says otherwise (for the assignee_ignored log)."""
    m = resolve_mapping(db, tenant_id, None, module_code, client_code, BULK_TASK_TYPES.get(module_code, ""))
    hr_model = _hr_snapshot_model(db, tenant_id, m.work_package_code) if m else None
    model = hr_model or (m.delivery_model if m else "")
    note = ""
    if m and hr_model and hr_model != m.delivery_model:
        note = (f"按 HR 快照核对：工作包 {m.work_package_code} 在 HR 里是{DELIVERY_MODELS.get(hr_model, hr_model)}，本地映射写的是"
                f"{DELIVERY_MODELS.get(m.delivery_model, m.delivery_model or '未填')}（请改正本地映射）。")
    return {"allowed": model == "aueg", "delivery_model": model, "work_package_code": m.work_package_code if m else None,
            "operation_code": (m.operation_code or None) if m else None, "mapping_id": m.id if m else None, "note": note}


# ── intake (shared by the file channel and later API adapters) ───────────────

def receive_work_order(db: Session, tenant_id: str, system: ExternalSystem, header: dict, lines: list[dict], *,
                       actor_id: str = "", channel: str = "file", import_job_id: Optional[str] = None,
                       gaps: Optional[set] = None) -> tuple[str, Optional[WorkOrder]]:
    """Idempotent intake of one document version. header: doc_no, version, doc_type, owner_code, warehouse_code,
    task_type, priority, earliest_start, due_at (aware datetimes), result_spec, required_evidence (list),
    contains_personal_data (bool), assigned_employee_no. lines: [{sku, fnsku, lpn, serial_no, qty, disposition_hint,
    target_sku}]. Returns (outcome, order) with outcome created / duplicate / stale. Caller commits.
    gaps: pass a set to collect mapping gaps and call sync_mapping_gaps() once after a batch (else synced here)."""
    own_gaps = gaps is None
    gaps = set() if gaps is None else gaps
    doc_no, version = header["doc_no"], header.get("version") or "1"
    same_doc = _same_doc(db, tenant_id, system.id, doc_no)
    for other in same_doc:
        if other.external_version == version:
            return "duplicate", other
    newer = [o for o in same_doc if _version_key(o.external_version) > _version_key(version)]
    if newer:
        return "stale", max(newer, key=lambda o: _version_key(o.external_version))
    wo = WorkOrder(tenant_id=tenant_id, external_system_id=system.id, external_doc_type=header.get("doc_type") or "",
                   external_doc_no=doc_no, external_version=version, owner_code=header.get("owner_code") or "",
                   warehouse_code=header.get("warehouse_code") or "", task_type=header["task_type"],
                   priority=header.get("priority") or "standard", earliest_start=header.get("earliest_start"),
                   due_at=header.get("due_at"), result_spec=header.get("result_spec") or "",
                   required_evidence_json=json.dumps(header.get("required_evidence") or [], ensure_ascii=False),
                   contains_personal_data=bool(header.get("contains_personal_data")), source_channel=channel,
                   import_job_id=import_job_id, status="received")
    try:  # two imports of the same file at once (PostgreSQL): both checks above saw nothing; the unique key decides
        with db.begin_nested():
            db.add(wo)
            db.flush()
    except IntegrityError:
        winner = db.scalar(select(WorkOrder).where(WorkOrder.tenant_id == tenant_id, WorkOrder.external_system_id == system.id,
                                                   WorkOrder.external_doc_no == doc_no, WorkOrder.external_version == version))
        if winner is None:
            raise
        return "duplicate", winner
    m = resolve_mapping(db, tenant_id, system.id, wo.external_doc_type, wo.owner_code, wo.task_type)
    _apply_mapping(db, wo, m, actor_id)
    for n, line in enumerate(lines, start=1):
        db.add(WorkOrderLine(work_order_id=wo.id, line_no=n, sku=line.get("sku") or "", fnsku=line.get("fnsku") or "",
                             lpn=line.get("lpn") or "", serial_no=line.get("serial_no") or "", qty=int(line.get("qty") or 0),
                             disposition_hint=line.get("disposition_hint") or "", target_sku=line.get("target_sku") or ""))
    ref = f"{doc_no}@{version}"
    _event(db, tenant_id, wo, "received", f"{SYSTEM_KINDS.get(system.kind, system.kind)} · {system.code} · {len(lines)} 行"
           + (f" · 工作包 {wo.work_package_code}" if m else " · 待映射"), actor_id=actor_id)
    employee_no = (header.get("assigned_employee_no") or "").strip()
    if employee_no:
        if wo.delivery_model == "aueg":
            wo.requested_employee_no = employee_no[:80]
            _event(db, tenant_id, wo, "assignee_kept", f"派遣（aueg）工作包：保留客户指定的工号 {employee_no}", actor_id=actor_id)
        else:
            log_assignee_ignored(db, tenant_id, ref, employee_no, wo.delivery_model, actor_id=actor_id,
                                 work_order_id=wo.id, source=f"{system.code} 导入")
    _id_map(db, tenant_id, system.id, "work_order", ref, wo.id)
    for older in same_doc:  # lower versions of the same document
        if older.status in OPEN_STATUSES:
            older.status, older.cancelled_at = "cancelled", utcnow()
            older.cancel_reason = f"被新版本 {version} 取代"
            _event(db, tenant_id, older, "superseded", f"新版本 {version} 已收到，这一版自动取消", actor_id=actor_id)
            gaps.add((system.id, older.external_doc_type, older.owner_code, older.task_type))
        elif older.status in LIVE_STATUSES:
            raise_exception(db, tenant_id, "work_order_amended",
                            f"工单 {doc_no} 已放行（版本 {older.external_version}，{older.internal_type} {older.internal_no}）后收到新版本 {version}："
                            "请调度员核对改动；需要按新版本做的，先取消旧版本作业，再接新版本。",
                            dedupe_key=f"wo-amended:{wo.id}", ref_type="work_order", ref_id=wo.id, ref_no=doc_no,
                            client_code=wo.owner_code)
    if wo.status == "pending_mapping":
        gaps.add((system.id, wo.external_doc_type, wo.owner_code, wo.task_type))
    if own_gaps:
        sync_mapping_gaps(db, tenant_id, gaps)
    return "created", wo


def _same_doc(db: Session, tenant_id: str, system_id: str, doc_no: str) -> list[WorkOrder]:
    """Every version of one document of one external system (the duplicate / stale / supersede check of the intake)."""
    return list(db.scalars(select(WorkOrder).where(WorkOrder.tenant_id == tenant_id, WorkOrder.external_system_id == system_id,
                                                   WorkOrder.external_doc_no == doc_no)).all())


def sync_mapping_gaps(db: Session, tenant_id: str, gaps: set) -> None:
    """Open / update / close the 待映射 exception of each (system id, doc type, owner, task type) gap."""
    for gap in gaps:
        _sync_unmapped_exception(db, tenant_id, *gap)


# ── status of the internal object (lazy sync) ────────────────────────────────

_TASK_STATUS = {"released": "released", "accepted": "in_progress", "in_progress": "in_progress", "completed": "done",
                "exception": "exception", "cancelled": "cancelled"}
_RETURN_STATUS = {"expected": "released", "received": "in_progress", "inspected": "in_progress", "completed": "done"}
_VAS_STATUS = {"requested": "released", "in_progress": "in_progress", "completed": "done", "cancelled": "cancelled"}
_INBOUND_STATUS = {"draft": "released", "submitted": "released", "arrived": "in_progress", "receiving": "in_progress",
                   "received": "done", "closed": "done", "cancelled": "cancelled"}


def refresh_status(db: Session, wo: WorkOrder) -> bool:
    """Follow the released internal object (WorkTask / return / VAS / inbound) into the work order's status.
    Returns True when the status changed (caller commits)."""
    if wo.status not in LIVE_STATUSES:
        return False
    target = None
    if wo.work_task_id:
        t = db.get(WorkTask, wo.work_task_id)
        target = _TASK_STATUS.get(t.status) if t else None
    elif wo.return_order_id:
        r = db.get(ReturnOrder, wo.return_order_id)
        target = _RETURN_STATUS.get(r.status) if r else None
    elif wo.vas_order_id:
        v = db.get(VasOrder, wo.vas_order_id)
        target = _VAS_STATUS.get(v.status) if v else None
    elif wo.inbound_order_id:
        i = db.get(InboundOrder, wo.inbound_order_id)
        target = _INBOUND_STATUS.get(i.status) if i else None
    if not target or target == wo.status:
        return False
    old, wo.status = wo.status, target
    if target == "done":
        wo.completed_at = utcnow()
    if target == "cancelled" and not wo.cancelled_at:
        wo.cancelled_at, wo.cancel_reason = utcnow(), wo.cancel_reason or f"{wo.internal_type} {wo.internal_no} 已取消"
    _event(db, wo.tenant_id, wo, "status", f"{STATUSES.get(old, old)} → {STATUSES.get(target, target)}（跟随 {wo.internal_type} {wo.internal_no}）")
    return True


# ── views ────────────────────────────────────────────────────────────────────

def _line_stats(db: Session, ids: list[str]) -> dict[str, tuple[int, int]]:
    out: dict[str, tuple[int, int]] = {}
    for offset in range(0, len(ids), 500):
        for wid, n, qty in db.execute(select(WorkOrderLine.work_order_id, func.count(WorkOrderLine.id),
                                             func.coalesce(func.sum(WorkOrderLine.qty), 0))
                                      .where(WorkOrderLine.work_order_id.in_(ids[offset:offset + 500]))
                                      .group_by(WorkOrderLine.work_order_id)).all():
            out[wid] = (int(n), int(qty or 0))
    return out


def wo_dict(db: Session, wo: WorkOrder, *, systems: Optional[dict] = None, stats: Optional[dict] = None, detail: bool = False) -> dict:
    d = as_dict(wo)
    system = (systems or {}).get(wo.external_system_id) or db.get(ExternalSystem, wo.external_system_id)
    if stats is not None:
        n, qty = stats.get(wo.id, (0, 0))
    else:
        ls = _lines(db, wo)
        n, qty = len(ls), sum(x.qty for x in ls)
    d.update({"system_code": system.code if system else "", "system_name": system.name if system else "",
              "status_label": STATUSES.get(wo.status, wo.status), "task_type_label": TASK_TYPES.get(wo.task_type, wo.task_type),
              "delivery_model_label": DELIVERY_MODELS.get(wo.delivery_model, ""),
              "reject_reason_label": REJECT_REASONS.get(wo.reject_reason_code, ""),
              "required_evidence": _json(wo.required_evidence_json, []), "sop_revision": _json(wo.sop_revision_json, None),
              "line_count": n, "total_qty": qty,
              "can": {"accept": wo.status == "received", "reject": wo.status in OPEN_STATUSES,
                      "release": wo.status == "accepted", "cancel": wo.status not in ("done", "cancelled", "rejected")}})
    if detail:
        d["lines"] = [as_dict(x) for x in _lines(db, wo)]
        d["events"] = [as_dict(e, "event", "detail", "actor_id", "created_at") for e in db.scalars(
            select(WorkOrderEvent).where(WorkOrderEvent.work_order_id == wo.id).order_by(WorkOrderEvent.created_at)).all()]
        d["versions"] = [as_dict(o, "id", "external_version", "status", "received_at") for o in db.scalars(
            select(WorkOrder).where(WorkOrder.tenant_id == wo.tenant_id, WorkOrder.external_system_id == wo.external_system_id,
                                    WorkOrder.external_doc_no == wo.external_doc_no).order_by(WorkOrder.received_at)).all()]
    return d


def mapping_dict(m: WorkOrderMapping, systems: dict) -> dict:
    d = as_dict(m)
    s = systems.get(m.external_system_id) if m.external_system_id else None
    d.update({"system_code": s.code if s else "", "delivery_model_label": DELIVERY_MODELS.get(m.delivery_model, m.delivery_model),
              "task_type_label": TASK_TYPES.get(m.task_type, m.task_type or "任意"),
              "source_label": "HR 下发" if m.source == "hr_snapshot" else "本地", "required_evidence": _json(m.required_evidence_json, []),
              "sop_revision": _json(m.sop_revision_json, None)})
    return d


def system_dict(s: ExternalSystem) -> dict:
    d = as_dict(s)
    d["settings"] = system_settings(s)
    d.pop("settings_json", None)
    d.update({"kind_label": SYSTEM_KINDS.get(s.kind, s.kind), "system_type_label": SYSTEM_TYPES.get(s.system_type, s.system_type),
              "owners": _owner_scope(s)})
    return d


def _systems(db: Session, tenant_id: str) -> dict[str, ExternalSystem]:
    return {s.id: s for s in db.scalars(select(ExternalSystem).where(ExternalSystem.tenant_id == tenant_id)).all()}


@router.get("/work-orders/meta")
def meta(user: User = Depends(require_roles("admin", "worker"))):
    return {"statuses": STATUSES, "task_types": TASK_TYPES, "delivery_models": DELIVERY_MODELS, "reject_reasons": REJECT_REASONS,
            "system_kinds": SYSTEM_KINDS, "system_types": SYSTEM_TYPES, "release_targets": RELEASE_TARGETS,
            "capacity_units": CAPACITY_UNITS,
            "columns": [{"field": f, "label": label, "aliases": aliases, "line": f in LINE_FIELDS,
                         "aueg_only": f == "assigned_employee_no"} for f, (label, aliases) in WO_COLUMNS.items()]}


@router.get("/work-orders/template.csv")
def template(system_id: str = "", aueg: bool = False, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    """列模板 for the warehouse owner: their header names when the system has a column template. The named-worker
    column is only in the aueg (派遣) template; Werkvertrag / Dienstvertrag templates do not offer it."""
    columns = system_settings(_system(db, user.tenant_id, system_id)).get("columns", {}) if system_id else {}
    headers = [columns.get(f) or f for f in WO_COLUMNS if f != "assigned_employee_no" or aueg]
    stream = io.StringIO(newline="")
    csv.writer(stream, lineterminator="\r\n").writerow(headers)
    return Response(content="\ufeff" + stream.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="work_orders_template{"_aueg" if aueg else ""}.csv"'})


@router.get("/work-orders")
def list_work_orders(status: str = "", system_id: str = "", owner_code: str = "", q: str = "", limit: int = 500,
                     task_type: str = "", delivery_model: str = "", priority: str = "",
                     user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    stmt = select(WorkOrder).where(WorkOrder.tenant_id == user.tenant_id)
    if status:
        stmt = stmt.where(WorkOrder.status.in_([s for s in status.split(",") if s]))
    if system_id:
        stmt = stmt.where(WorkOrder.external_system_id == system_id)
    if owner_code:
        stmt = stmt.where(WorkOrder.owner_code == owner_code)
    if task_type:
        stmt = stmt.where(WorkOrder.task_type == task_type)
    if delivery_model:
        stmt = stmt.where(WorkOrder.delivery_model == delivery_model)
    if priority:
        stmt = stmt.where(WorkOrder.priority == priority)
    if q.strip():
        stmt = stmt.where(WorkOrder.external_doc_no.contains(q.strip()))
    rows = list(db.scalars(stmt.order_by(WorkOrder.received_at.desc()).limit(max(1, min(limit, 2000)))).all())
    if any([refresh_status(db, w) for w in rows if w.status in LIVE_STATUSES]):  # list, not generator: refresh all
        db.commit()
    systems, stats = _systems(db, user.tenant_id), _line_stats(db, [w.id for w in rows])
    return [wo_dict(db, wo, systems=systems, stats=stats) for wo in rows]


@router.get("/work-orders/summary")
def summary(user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    counts = {s: 0 for s in STATUSES}
    for status_, n in db.execute(select(WorkOrder.status, func.count(WorkOrder.id)).where(WorkOrder.tenant_id == user.tenant_id)
                                 .group_by(WorkOrder.status)).all():
        counts[status_] = int(n)
    return {"counts": counts, "pending_groups": len(pending_mapping_pool(user, db)),
            "systems": int(db.scalar(select(func.count(ExternalSystem.id)).where(ExternalSystem.tenant_id == user.tenant_id)) or 0),
            "mappings": int(db.scalar(select(func.count(WorkOrderMapping.id)).where(WorkOrderMapping.tenant_id == user.tenant_id,
                                                                                    WorkOrderMapping.active.is_(True))) or 0)}


@router.get("/work-orders/pending-mapping")
def pending_mapping_pool(user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    """待映射池: one row per mapping gap, so one new mapping clears a whole group."""
    systems = _systems(db, user.tenant_id)
    groups: dict[tuple, dict] = {}
    for wo in db.scalars(select(WorkOrder).where(WorkOrder.tenant_id == user.tenant_id, WorkOrder.status == "pending_mapping")
                         .order_by(WorkOrder.received_at)).all():
        key = (wo.external_system_id, wo.external_doc_type, wo.owner_code, wo.task_type)
        g = groups.get(key)
        if g is None:
            s = systems.get(wo.external_system_id)
            g = groups[key] = {"external_system_id": wo.external_system_id, "system_code": s.code if s else "",
                               "external_doc_type": wo.external_doc_type, "owner_code": wo.owner_code, "task_type": wo.task_type,
                               "task_type_label": TASK_TYPES.get(wo.task_type, wo.task_type), "count": 0,
                               "oldest_received_at": main.as_utc(wo.received_at).isoformat(), "doc_nos": []}
        g["count"] += 1
        if len(g["doc_nos"]) < 5:
            g["doc_nos"].append(wo.external_doc_no)
    return list(groups.values())


@router.get("/work-orders/{wo_id}")
def get_work_order(wo_id: str, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    wo = _wo(db, user, wo_id)
    if refresh_status(db, wo):
        db.commit()
    return wo_dict(db, wo, detail=True)


# ── accept / reject (3.3 接单) ───────────────────────────────────────────────

def scope_problems(db: Session, wo: WorkOrder) -> list[tuple[str, str]]:
    """Contract scope checks before an order may be accepted: [(reject reason code, message)]."""
    out: list[tuple[str, str]] = []
    system = db.get(ExternalSystem, wo.external_system_id)
    if system is None or not system.active:
        out.append(("out_of_scope", "外部系统已停用"))
    elif _owner_scope(system) and wo.owner_code not in _owner_scope(system):
        out.append(("out_of_scope", f"货主 {wo.owner_code} 不在这个系统的合同范围（{', '.join(_owner_scope(system))}）里"))
    tenant = db.get(Tenant, wo.tenant_id)
    if tenant and tenant.erp_warehouse_code and wo.warehouse_code and wo.warehouse_code != tenant.erp_warehouse_code:
        out.append(("out_of_scope", f"仓库代码 {wo.warehouse_code} 不是本仓（{tenant.erp_warehouse_code}）"))
    if wo.contains_personal_data and not (system and system_settings(system).get("avv_signed")):
        out.append(("avv_missing", "工单含终端客户数据，但这个系统还没登记已签 AVV（委托处理合同）"))
    if wo.due_at and main.as_utc(wo.due_at) < utcnow():
        out.append(("reschedule", f"截止时间 {main.as_utc(wo.due_at).astimezone(WAREHOUSE_TZ):%Y-%m-%d %H:%M} 已过"))
    return out


def lock_package_mappings(db: Session, tenant_id: str, work_package_code: Optional[str]) -> None:
    """Row-lock every mapping of a work package (stable order) so two accepts on the same package count one after the
    other (PostgreSQL; the order lock alone lets both see the same free capacity). SQLite ignores FOR UPDATE."""
    db.scalars(select(WorkOrderMapping.id).where(WorkOrderMapping.tenant_id == tenant_id,
                                                 WorkOrderMapping.work_package_code == work_package_code)
               .order_by(WorkOrderMapping.id).with_for_update()).all()


def capacity_problem(db: Session, wo: WorkOrder, day: date) -> Optional[str]:
    """Daily capacity of the work package (from the order's mapping row; 0 = no limit). Orders accepted on a package code
    of an earlier release ('wp-w', before codes were upper-cased) count toward the same package."""
    m = db.get(WorkOrderMapping, wo.mapping_id) if wo.mapping_id else None
    if m is None or not m.daily_capacity:
        return None
    lock_package_mappings(db, wo.tenant_id, wo.work_package_code)
    others = list(db.scalars(select(WorkOrder.id).where(WorkOrder.tenant_id == wo.tenant_id, WorkOrder.id != wo.id,
        func.upper(WorkOrder.work_package_code) == (wo.work_package_code or "").upper(), WorkOrder.work_day == day,
        WorkOrder.status.in_(CAPACITY_STATUSES))).all())
    if m.capacity_unit == "units":
        used = sum(qty for _, qty in _line_stats(db, others).values())  # one grouped query for all counted orders
        need = sum(x.qty for x in _lines(db, wo))
    else:
        used, need = len(others), 1
    if used + need > m.daily_capacity:
        unit = CAPACITY_UNITS.get(m.capacity_unit, m.capacity_unit)
        return (f"超出约定产能：工作包 {wo.work_package_code} 在 {day} 已接 {used} {unit}（日产能 {m.daily_capacity} {unit}），"
                f"这张单需要 {need} {unit}。请拒单（原因代码 capacity）或请仓库方改期")
    return None


def accept_order(db: Session, user: User, wo: WorkOrder) -> None:
    if wo.status == "pending_mapping":
        bad(409, "这张工单还没有对应的工作包：先在「工单映射」补映射（或等 HR 下发），再接单")
    if wo.status != "received":
        bad(409, f"工单是「{STATUSES.get(wo.status, wo.status)}」，只有待接单的工单可以接单")
    problems = scope_problems(db, wo)
    if problems:
        bad(409, "不能接单：" + "；".join(msg for _, msg in problems) + f"。请拒单（原因代码 {problems[0][0]}）或先修正")
    day = _local_day(wo.due_at)  # due date's day, else today (warehouse time)
    cap = capacity_problem(db, wo, day)
    if cap:
        bad(409, cap)
    wo.status, wo.accepted_at, wo.accepted_by, wo.work_day = "accepted", utcnow(), user.id, day
    _event(db, user.tenant_id, wo, "accepted", f"已接单（SLA 从现在起算）· 产能日 {day}", actor_id=user.id)


CONCURRENT_EDIT = "有人同时在接单或改映射，请再试一次"


def _lock_for_accept(db: Session, user: User, wo_id: str) -> WorkOrder:
    """Lock order of an accept: the package's mapping rows first, then the order — the order a mapping edit or the HR
    snapshot takes them in (mapping rows, then the open orders they remap). The other way round the two deadlock on
    PostgreSQL. An order remapped between the two reads gets 409 (its new package is not locked)."""
    package = _wo(db, user, wo_id).work_package_code  # unlocked: only to know which package to lock
    if package:
        lock_package_mappings(db, user.tenant_id, package)
    wo = _wo(db, user, wo_id, lock=True)
    if wo.work_package_code != package:
        bad(409, CONCURRENT_EDIT)
    return wo


def _is_deadlock(exc: OperationalError) -> bool:
    orig = getattr(exc, "orig", None)
    return "40P01" in (getattr(orig, "sqlstate", None), getattr(orig, "pgcode", None)) or "deadlock" in str(orig).lower()


def _deadlock_409(db: Session, exc: OperationalError) -> None:
    """PostgreSQL broke a lock cycle and aborted this transaction: roll back and say so (409), never a 500."""
    db.rollback()
    if _is_deadlock(exc):
        log.warning("deadlock on work orders / mappings, answered 409: %s", str(exc.orig)[:200])
        bad(409, CONCURRENT_EDIT)
    raise exc


@router.post("/work-orders/{wo_id}/accept")
def accept(wo_id: str, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    try:
        wo = _lock_for_accept(db, user, wo_id)
        accept_order(db, user, wo)
        db.commit()
    except OperationalError as exc:
        _deadlock_409(db, exc)
    return wo_dict(db, wo)


class BatchIn(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=500)


@router.post("/work-orders/accept-batch")
def accept_batch(body: BatchIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    """批量接单: each order is checked on its own; one refusal does not stop the others."""
    results = []
    for wo_id in body.ids:
        try:
            try:
                wo = _lock_for_accept(db, user, wo_id)
                accept_order(db, user, wo)
                db.commit()
            except OperationalError as exc:
                _deadlock_409(db, exc)
            results.append({"id": wo_id, "ok": True, "doc_no": wo.external_doc_no})
        except HTTPException as exc:
            db.rollback()
            results.append({"id": wo_id, "ok": False, "error": exc.detail})
    return {"accepted": sum(r["ok"] for r in results), "refused": sum(not r["ok"] for r in results), "results": results}


class RejectIn(BaseModel):
    reason_code: str
    note: str = Field(default="", max_length=500)

    @field_validator("reason_code")
    @classmethod
    def _code(cls, v):
        if v not in REJECT_REASONS:
            raise ValueError("reason_code must be one of " + ", ".join(REJECT_REASONS))
        return v


@router.post("/work-orders/{wo_id}/reject")
def reject(wo_id: str, body: RejectIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    wo = _wo(db, user, wo_id, lock=True)
    if wo.status not in OPEN_STATUSES:
        bad(409, f"工单是「{STATUSES.get(wo.status, wo.status)}」：已放行的工单不能拒单，只能取消")
    if body.reason_code == "other" and len(body.note.strip()) < 2:
        bad(422, "原因选「其他」时必须写说明")
    was_pending = wo.status == "pending_mapping"
    wo.status, wo.reject_reason_code, wo.reject_note, wo.rejected_at = "rejected", body.reason_code, body.note.strip(), utcnow()
    _event(db, user.tenant_id, wo, "rejected", f"{body.reason_code} · {REJECT_REASONS[body.reason_code]}" + (f" · {body.note.strip()}" if body.note.strip() else ""),
           actor_id=user.id)
    if was_pending:
        _sync_unmapped_exception(db, user.tenant_id, wo.external_system_id, wo.external_doc_type, wo.owner_code, wo.task_type)
    db.commit()
    return wo_dict(db, wo)


# ── release: create the internal object (可派工) ─────────────────────────────

class ReleaseIn(BaseModel):
    target: str = "auto"

    @field_validator("target")
    @classmethod
    def _target(cls, v):
        if v not in RELEASE_TARGETS:
            raise ValueError("target must be auto, task, return, vas or inbound")
        return v


def _release_target(db: Session, wo: WorkOrder, requested: str) -> str:
    if requested != "auto":
        return requested
    m = db.get(WorkOrderMapping, wo.mapping_id) if wo.mapping_id else None
    if m and m.release_target and m.release_target != "auto":
        return m.release_target
    natural = ("return" if wo.task_type == "return_inspection" else "vas" if wo.task_type in VAS_SERVICES
               else "inbound" if wo.task_type in ("receive", "unload") else "task")
    if natural != "task":  # documents in this WMS need the owner as a client with master data (模式 A); else a WorkTask
        if not db.scalar(select(Client.id).where(Client.tenant_id == wo.tenant_id, Client.code == wo.owner_code)):
            return "task"
    return natural


def _task_payload(db: Session, wo: WorkOrder, system: ExternalSystem) -> dict:
    lines = _lines(db, wo)
    return {"source": "work_order", "work_order_id": wo.id, "work_package_code": wo.work_package_code,
            "operation_code": wo.operation_code, "delivery_model": wo.delivery_model, "task_type": wo.task_type,
            "work_type": TASK_TYPES.get(wo.task_type, wo.task_type), "priority_class": wo.priority,
            "external": {"system": system.code, "doc_type": wo.external_doc_type, "doc_no": wo.external_doc_no,
                         "version": wo.external_version},
            "line_count": len(lines), "total_qty": sum(x.qty for x in lines),
            "required_evidence": _json(wo.required_evidence_json, []), "sop_revision": _json(wo.sop_revision_json, None),
            "earliest_start": main.as_utc(wo.earliest_start).isoformat() if wo.earliest_start else None}


def task_external_ref(system: ExternalSystem, wo: WorkOrder) -> str:
    """WorkTask.external_ref of a released work order (unique per tenant)."""
    return f"wo:{system.code}:{wo.external_doc_no}:{wo.external_version}"[:160]


def hr_external_ref(warehouse_code: str, system_code: str, doc_no: str) -> str:
    """external_ref for HR's /work-jobs/ingest when a work order is forwarded (design P0-3): wms:{仓}:ext:{系统}:{单号}.
    One HR job per document; a new version updates it."""
    return f"wms:{warehouse_code}:ext:{system_code}:{doc_no}"[:160]


_RETURN_LABELS = {"expected": "待到货", "received": "已收货", "inspected": "已鉴定", "completed": "已完成",
                  "unclaimed": "无主包裹待认领", "claimed": "已认领"}


def return_rma_no(db: Session, user: User, wo: WorkOrder) -> str:
    """RMA number for the return order of a released work order: the owner's document number (the parcel arrives with
    it and receiving scans it). When a return order already holds the number:
    · it belongs to an earlier version of this document that was cancelled before the parcel arrived (still 'expected')
      → that old return order gives the number up (renamed {number}-V{old version}) and the new version takes it, so
      the scan finds the live version;
    · anything else (an earlier version still running or already received, another document, a return entered by hand)
      → 409 with the reason. Caller commits (create_return does) or rolls back."""
    rma = wo.external_doc_no.strip().upper()[:80]
    held = db.scalar(select(ReturnOrder).where(ReturnOrder.tenant_id == wo.tenant_id, ReturnOrder.rma_no == rma).with_for_update())
    if held is None:
        return rma
    owner = db.scalar(select(WorkOrder).where(WorkOrder.tenant_id == wo.tenant_id, WorkOrder.return_order_id == held.id)
                      .order_by(WorkOrder.received_at.desc()).limit(1))
    if owner is None:
        bad(409, f"退货单号 {rma} 已被另一张退货单占用（不是工单放行建的，{_RETURN_LABELS.get(held.status, held.status)}）：请核对单号；"
                 "如果就是这件退货，直接在退货模块处理那张退货单")
    same_doc = owner.external_system_id == wo.external_system_id and owner.external_doc_no == wo.external_doc_no
    if not same_doc:
        other = db.get(ExternalSystem, owner.external_system_id)
        bad(409, f"退货单号 {rma} 已被系统 {other.code if other else '?'} 的工单 {owner.external_doc_no}（版本 {owner.external_version}）"
                 "使用：两个单据同号，不能共用一张退货单")
    if owner.status != "cancelled":
        bad(409, f"退货单 {rma} 还属于这张单的版本 {owner.external_version}（{STATUSES.get(owner.status, owner.status)}）："
                 "先取消旧版本，再放行新版本")
    if held.status != "expected":
        bad(409, f"退货单 {rma} 已按版本 {owner.external_version} 收货（{_RETURN_LABELS.get(held.status, held.status)}），不能为版本 {wo.external_version} "
                 "再建同号退货单：请调度员在这张退货单上按新版本处理")
    renamed = f"{rma}-V{owner.external_version}".upper()[:80]
    if db.scalar(select(ReturnOrder.id).where(ReturnOrder.tenant_id == wo.tenant_id, ReturnOrder.rma_no == renamed)):
        bad(409, f"退货单 {rma} 属于已取消的版本 {owner.external_version}，但改名用的单号 {renamed} 也已被占用：请调度员手工处理")
    held.rma_no = renamed
    owner.internal_no = renamed
    _event(db, wo.tenant_id, owner, "return_renamed", f"退货单号 {rma} 让给新版本 {wo.external_version}：这张已取消版本的退货单"
           f"（包裹还没到）改为 {renamed}", actor_id=user.id)
    db.flush()  # the old row gives the number up before create_return inserts the new one
    return rma


def _create_internal(db: Session, user: User, wo: WorkOrder, system: ExternalSystem, target: str) -> tuple[str, str]:
    """Make the internal object through the existing creators (same checks as the console). Returns (id, number)."""
    lines = _lines(db, wo)
    goods = [x for x in lines if x.sku and x.qty > 0]
    if target == "task":
        from ext.hrsync import gate_requested_assignee  # P0-4: the named aueg worker only when the HR snapshot clears them
        assignee = gate_requested_assignee(db, user, wo)
        task = WorkTask(tenant_id=wo.tenant_id, external_ref=task_external_ref(system, wo), client_code=wo.owner_code,
                        kind=TASK_KIND.get(wo.task_type, "service"), priority=20 if wo.priority == "rush" else 50,
                        assigned_employee_no=assignee,
                        payload=json.dumps(_task_payload(db, wo, system), ensure_ascii=False), due_at=wo.due_at, status="released")
        db.add(task)
        db.flush()
        wo.work_task_id = task.id
        return task.id, task.external_ref
    if target == "return":
        from ext.returns import ReturnIn, ReturnLineIn, create_return
        r = create_return(ReturnIn(rma_no=return_rma_no(db, user, wo), client_code=wo.owner_code, notes=wo.result_spec[:1000],
                                   lines=[ReturnLineIn(sku=x.sku, expected_qty=x.qty) for x in goods][:200]), user=user, db=db)
        wo.return_order_id = r["id"]
        return r["id"], r["rma_no"]
    if target == "vas":
        from ext.vas import VasIn, create_vas
        if wo.task_type not in VAS_SERVICES:
            bad(422, f"作业类型「{TASK_TYPES.get(wo.task_type, wo.task_type)}」不是增值服务")
        if len(goods) != 1:
            bad(409, "增值单一次只做一个 SKU：这张工单有 " + str(len(goods)) + " 行商品")
        v = create_vas(VasIn(client_code=wo.owner_code, service_type=wo.task_type, sku=goods[0].sku, target_sku=goods[0].target_sku,
                             quantity=goods[0].qty, instructions=wo.result_spec[:4000]), user=user, db=db)
        wo.vas_order_id = v["id"]
        return v["id"], v["vas_no"]
    from ext.inbound import InboundIn, InboundLineIn, create_inbound
    if not goods:
        bad(409, "入库单需要明细（SKU + 数量）")
    i = create_inbound(InboundIn(asn_no=wo.external_doc_no[:80], client_code=wo.owner_code, inbound_type="pallet",
                                 expected_at=wo.earliest_start, notes=wo.result_spec[:2000],
                                 lines=[InboundLineIn(sku=x.sku, expected_qty=x.qty) for x in goods]), user=user, db=db)
    wo.inbound_order_id = i["id"]
    return i["id"], i["asn_no"]


@router.post("/work-orders/{wo_id}/release")
def release(wo_id: str, body: ReleaseIn = ReleaseIn(), user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    """放行: create the inbound order / return / VAS order / WorkTask and freeze the SOP revision on the order."""
    wo = _wo(db, user, wo_id, lock=True)
    if wo.status != "accepted":
        bad(409, f"工单是「{STATUSES.get(wo.status, wo.status)}」：先接单，再放行")
    system = _system(db, user.tenant_id, wo.external_system_id)
    target = _release_target(db, wo, body.target)
    m = db.get(WorkOrderMapping, wo.mapping_id) if wo.mapping_id else None
    if m and m.sop_revision_json and not wo.sop_revision_json:
        wo.sop_revision_json = m.sop_revision_json  # frozen before the WorkTask payload is built (payload.sop_revision)
    wo_key, doc_no = wo.id, wo.external_doc_no
    hint = "" if target == "task" else "；也可以改为「作为作业任务放行」"
    try:
        internal_id, internal_no = _create_internal(db, user, wo, system, target)
    except HTTPException as exc:
        db.rollback()
        raise HTTPException(exc.status_code, f"放行失败（{RELEASE_TARGETS[target]}）：{exc.detail}{hint}")
    except IntegrityError:  # the number was taken in the meantime (another release / entry at the same moment)
        db.rollback()
        raise HTTPException(409, f"放行失败（{RELEASE_TARGETS[target]}）：单号 {doc_no} 刚被另一张单据占用，工单仍是已接单："
                                 f"刷新后再放行{hint}")
    wo = db.get(WorkOrder, wo_key)  # the document creators commit; same identity, reloaded
    wo.status, wo.released_at, wo.released_by = "released", utcnow(), user.id
    wo.internal_type, wo.internal_no = target, internal_no[:160]
    _id_map(db, user.tenant_id, system.id, {"task": "work_task", "return": "return_order", "vas": "vas_order",
                                             "inbound": "inbound_order"}[target], f"{wo.external_doc_no}@{wo.external_version}", internal_id)
    _event(db, user.tenant_id, wo, "released", f"已放行为{RELEASE_TARGETS[target]} {internal_no}"
           + (f" · 指派 {wo.requested_employee_no}（派遣工作包）" if target == "task" and wo.delivery_model == "aueg" and wo.requested_employee_no else "")
           + (" · SOP 修订已冻结" if wo.sop_revision_json else ""), actor_id=user.id)
    db.commit()
    return wo_dict(db, wo)


# ── cancel (admin) ───────────────────────────────────────────────────────────

class CancelIn(BaseModel):
    reason: str = Field(min_length=2, max_length=500)


@router.post("/work-orders/{wo_id}/cancel")
def cancel(wo_id: str, body: CancelIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    """取消 (the owner withdrew the order). Not started → the internal object is cancelled too; already running →
    the order is cancelled and the dispatcher gets an exception (finished parts are billed normally, § 648 BGB)."""
    wo = _wo(db, user, wo_id, lock=True)
    refresh_status(db, wo)
    if wo.status in ("done", "cancelled", "rejected"):
        bad(409, f"工单已是「{STATUSES.get(wo.status, wo.status)}」，不能再取消")
    was_pending, live_note = wo.status == "pending_mapping", ""
    if wo.status in LIVE_STATUSES:
        stopped = False
        if wo.work_task_id:
            t = db.get(WorkTask, wo.work_task_id)
            if t and t.status in ("released", "accepted"):
                t.status, t.updated_at = "cancelled", utcnow()
                ledger(db, user, "task_cancel", None, 0, doc_ref=t.external_ref, client_code=t.client_code,
                       notes=f"工单取消：{body.reason}", ref=f"task:{t.external_ref}:cancel"[:160])
                stopped = True
        elif wo.vas_order_id:
            v = db.get(VasOrder, wo.vas_order_id)
            if v and v.status in ("requested", "in_progress") and not v.done_qty:
                v.status, stopped = "cancelled", True
        elif wo.inbound_order_id:
            i = db.get(InboundOrder, wo.inbound_order_id)
            if i and i.status in ("draft", "submitted"):
                i.status, stopped = "cancelled", True
        if not stopped:
            live_note = f"{wo.internal_type} {wo.internal_no} 已开始作业，需要调度员处理"
            raise_exception(db, user.tenant_id, "work_order_cancelled_live",
                            f"工单 {wo.external_doc_no} 在作业中被取消（{body.reason}）：{live_note}。已完成的部分照常计费；"
                            "未完成部分按合同（§ 648 BGB 或约定的取消费）处理。",
                            dedupe_key=f"wo-cancel-live:{wo.id}", ref_type="work_order", ref_id=wo.id, ref_no=wo.external_doc_no,
                            client_code=wo.owner_code)
    wo.status, wo.cancelled_at, wo.cancel_reason = "cancelled", utcnow(), body.reason.strip()
    _event(db, user.tenant_id, wo, "cancelled", body.reason.strip() + (f" · {live_note}" if live_note else ""), actor_id=user.id)
    if was_pending:
        _sync_unmapped_exception(db, user.tenant_id, wo.external_system_id, wo.external_doc_type, wo.owner_code, wo.task_type)
    db.commit()
    return wo_dict(db, wo)


# ── mappings and external systems ────────────────────────────────────────────

class MappingIn(BaseModel):
    external_system_id: Optional[str] = Field(default=None, max_length=36)
    external_doc_type: str = Field(default="", max_length=30)
    owner_code: Optional[str] = Field(default=None, max_length=100)
    task_type: str = Field(default="", max_length=30)
    work_package_code: str = Field(min_length=1, max_length=80)
    operation_code: str = Field(default="", max_length=60)
    delivery_model: str
    daily_capacity: int = Field(default=0, ge=0, le=1_000_000)
    capacity_unit: str = "orders"
    release_target: str = "auto"
    required_evidence: list[dict] = Field(default_factory=list, max_length=20)
    notes: str = Field(default="", max_length=300)

    @field_validator("delivery_model")
    @classmethod
    def _model(cls, v):
        if v not in DELIVERY_MODELS:
            raise ValueError("delivery_model must be werkvertrag, dienstvertrag or aueg")
        return v

    @field_validator("task_type")
    @classmethod
    def _task(cls, v):
        if v and v not in TASK_TYPES:
            raise ValueError("unknown task_type")
        return v

    @field_validator("capacity_unit")
    @classmethod
    def _unit(cls, v):
        if v not in CAPACITY_UNITS:
            raise ValueError("capacity_unit must be orders or units")
        return v

    @field_validator("release_target")
    @classmethod
    def _rt(cls, v):
        if v not in RELEASE_TARGETS:
            raise ValueError("release_target must be auto, task, return, vas or inbound")
        return v


@router.get("/work-order-mappings")
def list_mappings(include_inactive: bool = False, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    stmt = select(WorkOrderMapping).where(WorkOrderMapping.tenant_id == user.tenant_id)
    if not include_inactive:
        stmt = stmt.where(WorkOrderMapping.active.is_(True))
    systems = _systems(db, user.tenant_id)
    return [mapping_dict(m, systems) for m in db.scalars(stmt.order_by(WorkOrderMapping.source, WorkOrderMapping.work_package_code)).all()]


HR_MODEL_LABELS = {"werkvertrag": "承揽合同（Yuan Bo）", "dienstvertrag": "服务合同（CDW）", "aueg": "派遣合同（Rental 579）"}


def _hr_snapshot_model(db: Session, tenant_id: str, work_package_code: Optional[str]) -> Optional[str]:
    """HR's delivery model of a work package in the stored snapshot (hrsync.snapshot_package_model), package numbers
    compared without case ('wp-w' is HR's WP-W: HR keeps them in upper case). None = the snapshot does not list it."""
    from ext.hrsync import snapshot_package_model
    return snapshot_package_model(db, tenant_id, work_package_code)


def hr_package_model(db: Session, tenant_id: str, work_package_code: str) -> Optional[str]:
    """The delivery model HR gives this work package: the stored HR snapshot's work package, else an active mapping row
    HR sent for it (codes compared without case). None = HR does not know the package (not paired yet, or not in the
    snapshot)."""
    code = (work_package_code or "").strip()
    if not code:
        return None
    model = _hr_snapshot_model(db, tenant_id, code)
    if model:
        return model
    return db.scalar(select(WorkOrderMapping.delivery_model).where(WorkOrderMapping.tenant_id == tenant_id,
        WorkOrderMapping.source == "hr_snapshot", WorkOrderMapping.active.is_(True),
        func.upper(WorkOrderMapping.work_package_code) == code.upper()).order_by(WorkOrderMapping.updated_at.desc()).limit(1)) or None


def _save_mapping(db: Session, user: User, m: WorkOrderMapping, body: MappingIn) -> None:
    if body.external_system_id:
        _system(db, user.tenant_id, body.external_system_id)
    if not body.external_doc_type.strip() and not body.task_type:
        bad(422, "单据类型和作业类型至少填一个（不能一条映射吃掉所有工单）")
    package = body.work_package_code.strip().upper()  # HR's package numbers are upper case: 'wp-w' is HR's WP-W
    if not package:
        bad(422, "工作包代码必填")
    hr_model = hr_package_model(db, user.tenant_id, package)
    if hr_model and hr_model != body.delivery_model:  # AÜG: the contract model of a package is HR's, never a local choice
        bad(409, f"工作包 {package} 在 HR 是{HR_MODEL_LABELS.get(hr_model, hr_model)}，本地映射不能改成"
                 f"{DELIVERY_MODELS.get(body.delivery_model, body.delivery_model)}：合同模式以 HR 的工作包为准，要改请在 HR 里改")
    m.external_system_id = body.external_system_id or None
    m.external_doc_type, m.owner_code = body.external_doc_type.strip().lower(), (body.owner_code or "").strip() or None
    m.task_type, m.work_package_code, m.operation_code = body.task_type, package, body.operation_code.strip()
    m.delivery_model, m.daily_capacity, m.capacity_unit = body.delivery_model, body.daily_capacity, body.capacity_unit
    m.release_target, m.notes, m.updated_by, m.updated_at = body.release_target, body.notes, user.id, utcnow()
    m.required_evidence_json = json.dumps(body.required_evidence, ensure_ascii=False)
    m.active = True


@router.post("/work-order-mappings", status_code=201)
def create_mapping(body: MappingIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    """本地映射 (until HR sends its table): same key as an existing local row → that row is updated."""
    owner = (body.owner_code or "").strip() or None
    m = db.scalar(select(WorkOrderMapping).where(WorkOrderMapping.tenant_id == user.tenant_id, WorkOrderMapping.source == "local",
        (WorkOrderMapping.external_system_id == body.external_system_id) if body.external_system_id else WorkOrderMapping.external_system_id.is_(None),
        WorkOrderMapping.external_doc_type == body.external_doc_type.strip().lower(), WorkOrderMapping.task_type == body.task_type,
        (WorkOrderMapping.owner_code == owner) if owner else WorkOrderMapping.owner_code.is_(None)))
    if m is None:
        m = WorkOrderMapping(tenant_id=user.tenant_id, source="local", work_package_code=body.work_package_code)
        db.add(m)
    remapped = _save_and_remap(db, user, m, body)
    return {**mapping_dict(m, _systems(db, user.tenant_id)), "remapped": remapped}


def _save_and_remap(db: Session, user: User, m: WorkOrderMapping, body: Optional[MappingIn]) -> int:
    """Save (body) or deactivate (None) a local mapping and re-resolve the open orders: the mapping row is locked first,
    then the orders (the accept's order too). A deadlock PostgreSQL breaks anyway → 409, not 500."""
    try:
        if body is None:
            m.active, m.updated_by, m.updated_at = False, user.id, utcnow()
        else:
            _save_mapping(db, user, m, body)
        db.flush()
        remapped = remap_open_orders(db, user.tenant_id, user.id)
        db.commit()
    except OperationalError as exc:
        _deadlock_409(db, exc)
    return remapped


def _local_mapping(db: Session, user: User, mapping_id: str) -> WorkOrderMapping:
    m = db.scalar(select(WorkOrderMapping).where(WorkOrderMapping.id == mapping_id, WorkOrderMapping.tenant_id == user.tenant_id))
    if m is None:
        bad(404, "映射不存在")
    if m.source != "local":
        bad(409, "这条映射是 HR 下发的：在 HR 的工作包里改，下次同步自动更新")
    return m


@router.put("/work-order-mappings/{mapping_id}")
def update_mapping(mapping_id: str, body: MappingIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    m = _local_mapping(db, user, mapping_id)
    remapped = _save_and_remap(db, user, m, body)
    return {**mapping_dict(m, _systems(db, user.tenant_id)), "remapped": remapped}


@router.delete("/work-order-mappings/{mapping_id}")
def delete_mapping(mapping_id: str, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    """停用 (kept for history); not yet accepted orders on it go back to 待映射 unless another mapping fits."""
    m = _local_mapping(db, user, mapping_id)
    return {"ok": True, "remapped": _save_and_remap(db, user, m, None)}


class SystemIn(BaseModel):
    code: str = Field(min_length=1, max_length=60, pattern=r"^[A-Za-z0-9_.\-]+$")
    name: str = Field(default="", max_length=160)
    kind: str = "file"
    system_type: str = "generic_csv"
    owner_scope: str = Field(default="", max_length=4000)
    active: bool = True
    settings: dict = Field(default_factory=dict)

    @field_validator("kind")
    @classmethod
    def _kind(cls, v):
        if v not in SYSTEM_KINDS:
            raise ValueError("kind must be file, api or edi")
        return v

    @field_validator("system_type")
    @classmethod
    def _type(cls, v):
        if v not in SYSTEM_TYPES:
            raise ValueError("system_type must be one of " + ", ".join(SYSTEM_TYPES))
        return v


def _clean_system_settings(raw: dict) -> dict:
    _check_no_secrets(raw)
    settings = dict(raw)
    columns = settings.get("columns") or {}
    if not isinstance(columns, dict) or any(k not in WO_COLUMNS or not isinstance(v, str) for k, v in columns.items()):
        bad(422, "列模板格式：{\"标准字段\": \"对方表头\"}，标准字段见 /api/v2/work-orders/meta")
    settings["columns"] = {k: v.strip()[:120] for k, v in columns.items() if v.strip()}
    if settings.get("delimiter") not in (None, "", ",", ";", "\t", "|"):
        bad(422, "分隔符只能是 , ; | 或制表符")
    if settings.get("encoding") not in (None, "", "auto", "utf-8", "gb18030", "cp1252"):
        bad(422, "编码只能是 auto / utf-8 / gb18030 / cp1252")
    if settings.get("default_task_type") and settings["default_task_type"] not in TASK_TYPES:
        bad(422, "default_task_type 不是已知的作业类型")
    settings["avv_signed"] = bool(settings.get("avv_signed"))
    if len(json.dumps(settings, ensure_ascii=False)) > 20000:
        bad(422, "设置太长")
    return settings


@router.get("/external-systems")
def list_systems(user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    return [system_dict(s) for s in db.scalars(select(ExternalSystem).where(ExternalSystem.tenant_id == user.tenant_id)
                                               .order_by(ExternalSystem.code)).all()]


@router.post("/external-systems", status_code=201)
def create_system(body: SystemIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    if db.scalar(select(ExternalSystem.id).where(ExternalSystem.tenant_id == user.tenant_id, ExternalSystem.code == body.code)):
        bad(409, f"系统代码 {body.code} 已存在")
    s = ExternalSystem(tenant_id=user.tenant_id, code=body.code, name=body.name or body.code, kind=body.kind,
                       system_type=body.system_type, owner_scope=_scope_text(body.owner_scope),
                       active=body.active, settings_json=json.dumps(_clean_system_settings(body.settings), ensure_ascii=False),
                       created_by=user.id)
    db.add(s)
    db.commit()
    return system_dict(s)


@router.put("/external-systems/{system_id}")
def update_system(system_id: str, body: SystemIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    s = _system(db, user.tenant_id, system_id)
    if body.code != s.code:
        orders = int(db.scalar(select(func.count(WorkOrder.id)).where(WorkOrder.tenant_id == user.tenant_id,
                                                                     WorkOrder.external_system_id == s.id)) or 0)
        if orders:  # HR knows the jobs (wms:{仓}:ext:{系统}:{单号}) and its mapping rows by this code
            bad(409, f"系统代码已有工单，不能改：{s.code} 下已有 {orders} 张工单，HR 的作业和映射表按这个代码对应。"
                     "要换代码，请另登记一个新系统")
        if db.scalar(select(ExternalSystem.id).where(ExternalSystem.tenant_id == user.tenant_id, ExternalSystem.code == body.code)):
            bad(409, f"系统代码 {body.code} 已存在")
    s.code, s.name, s.kind, s.system_type, s.active = body.code, body.name or body.code, body.kind, body.system_type, body.active
    s.owner_scope = _scope_text(body.owner_scope)
    s.settings_json, s.updated_at = json.dumps(_clean_system_settings(body.settings), ensure_ascii=False), utcnow()
    db.commit()
    return system_dict(s)


# ── file channel (P0-2): CSV / XLSX → canonical work orders ─────────────────

_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_PKG = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_DATE_FORMAT_IDS = set(range(14, 23)) | {45, 46, 47}


def _col_index(ref: str) -> int:
    n = 0
    for ch in ref:
        if not ch.isalpha():
            break
        n = n * 26 + (ord(ch.upper()) - 64)
    return n - 1


def _excel_serial(text: str) -> str:
    try:
        value = float(text)
    except ValueError:
        return text
    moment = datetime(1899, 12, 30) + timedelta(days=value)
    return moment.date().isoformat() if value == int(value) else moment.replace(second=0, microsecond=0).isoformat(timespec="minutes")


def _number_text(text: str) -> str:
    try:
        value = float(text)
    except ValueError:
        return text
    return str(int(value)) if value == int(value) and abs(value) < 1e15 else text


def read_xlsx(data: bytes) -> list[tuple[int, list[str]]]:
    """First worksheet of an .xlsx as (sheet row number, cells as text) for every row with content (stdlib only: zip +
    XML), so error messages name the row the owner sees. Date-formatted numbers become ISO dates (naive, warehouse
    local time); whole numbers lose the '.0'. The row limit counts rows with content: a note far below the data
    (row 7000) is one more row, not 7000."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        bad(422, "Excel 文件读不了（不是 .xlsx）：请在 Excel 里另存为 .xlsx 或 CSV 再导入")
    with zf:
        if sum(i.file_size for i in zf.infolist()) > 80_000_000:
            bad(413, "Excel 文件解压后太大")
        names = set(zf.namelist())
        try:
            shared = []
            if "xl/sharedStrings.xml" in names:
                for si in ET.fromstring(zf.read("xl/sharedStrings.xml")).iter(_NS + "si"):
                    shared.append("".join(t.text or "" for t in si.iter(_NS + "t")))
            date_styles: set[int] = set()
            if "xl/styles.xml" in names:
                styles = ET.fromstring(zf.read("xl/styles.xml"))
                custom = {}
                fmts = styles.find(_NS + "numFmts")
                for f in (fmts.findall(_NS + "numFmt") if fmts is not None else []):
                    code = re.sub(r'"[^"]*"|\[[^\]]*\]|\\.', "", f.get("formatCode", "")).lower()
                    custom[int(f.get("numFmtId", "0"))] = bool(re.search(r"[dymh]", code))
                xfs = styles.find(_NS + "cellXfs")
                for i, xf in enumerate(xfs.findall(_NS + "xf") if xfs is not None else []):
                    fid = int(xf.get("numFmtId", "0"))
                    if fid in _DATE_FORMAT_IDS or custom.get(fid):
                        date_styles.add(i)
            sheet = _first_sheet(zf, names)
            rows: list[tuple[int, list[str]]] = []
            last_no = 0
            for row in ET.fromstring(zf.read(sheet)).iter(_NS + "row"):
                number = row.get("r") or ""
                last_no = int(number) if number.isdigit() else last_no + 1
                cells: dict[int, str] = {}
                for pos, c in enumerate(row.findall(_NS + "c")):
                    ref = c.get("r")
                    col = _col_index(ref) if ref else pos
                    kind, v = c.get("t", "n"), c.find(_NS + "v")
                    text = v.text if v is not None and v.text is not None else ""
                    if kind == "s":
                        value = shared[int(text)] if text.isdigit() and int(text) < len(shared) else ""
                    elif kind == "inlineStr":
                        value = "".join(t.text or "" for t in c.iter(_NS + "t"))
                    elif kind == "b":
                        value = "1" if text == "1" else "0"
                    elif kind in ("str", "e"):
                        value = text if kind == "str" else ""
                    elif text and int(c.get("s") or 0) in date_styles:
                        value = _excel_serial(text)
                    else:
                        value = _number_text(text) if text else ""
                    if 0 <= col < 200:
                        cells[col] = value
                if not any(v.strip() for v in cells.values()):  # empty or only formatted cells
                    continue
                if len(rows) >= MAX_ROWS + HEADER_SCAN_ROWS + 1:  # title rows + header + MAX_ROWS data rows
                    bad(413, f"一次最多导入 {MAX_ROWS} 行")
                rows.append((last_no, [cells.get(i, "") for i in range(max(cells) + 1)]))
        except (ET.ParseError, KeyError, ValueError) as exc:
            bad(422, f"Excel 文件内容读不了：{exc}")
        return rows


def _first_sheet(zf: zipfile.ZipFile, names: set[str]) -> str:
    try:
        first = ET.fromstring(zf.read("xl/workbook.xml")).find(f"{_NS}sheets/{_NS}sheet")
        rid = first.get(_REL + "id") if first is not None else None
        if rid and "xl/_rels/workbook.xml.rels" in names:
            for rel in ET.fromstring(zf.read("xl/_rels/workbook.xml.rels")).iter(_PKG + "Relationship"):
                if rel.get("Id") == rid:
                    target = rel.get("Target", "").lstrip("/")
                    path = target if target.startswith("xl/") else "xl/" + target
                    if path in names:
                        return path
    except (KeyError, ET.ParseError):
        pass
    if "xl/worksheets/sheet1.xml" in names:
        return "xl/worksheets/sheet1.xml"
    bad(422, "Excel 里没有找到工作表")


def _decode(data: bytes, encoding: str) -> str:
    for enc in ([encoding] if encoding and encoding != "auto" else ["utf-8-sig", "gb18030", "cp1252"]):
        try:
            return data.decode("utf-8-sig" if enc == "utf-8" else enc)
        except UnicodeDecodeError:
            continue
    bad(422, f"文件编码不是 {encoding}：请在外部系统设置里改编码，或另存为 UTF-8 CSV")


DELIMITERS = (",", ";", "\t", "|")


def sniff_delimiter(text: str, field_of=None) -> str:
    """Delimiter of a CSV whose header may sit below a title row (German Excel / JTL / Xentral exports use ; or tab):
    over the first HEADER_SCAN_ROWS non-empty lines, the first line where a delimiter splits out a doc no column (an
    alias or the system's own header name) decides: an earlier real header wins over a later data cell that happens
    to equal an alias; else the line with the most delimiters; else a comma."""
    lines = [line for line in text.splitlines() if line.strip()][:HEADER_SCAN_ROWS]
    if field_of is not None:
        for line in lines:
            for delim in sorted(DELIMITERS, key=line.count, reverse=True):
                try:
                    cells = next(csv.reader([line], delimiter=delim), []) if line.count(delim) else []
                except csv.Error:
                    continue
                if any(field_of(c) == "doc_no" for c in cells):
                    return delim
    best, most = ",", 0
    for line in lines:
        for delim in DELIMITERS:
            if line.count(delim) > most:
                best, most = delim, line.count(delim)
    return best


def read_csv(text: str, delimiter: str = "", field_of=None) -> list[list[str]]:
    text = text.lstrip("\ufeff")
    delim = delimiter or sniff_delimiter(text, field_of)
    try:
        return [[main.csv_unescape_cell(c) for c in row] for row in csv.reader(io.StringIO(text), delimiter=delim)]
    except csv.Error as exc:
        bad(422, f"CSV 读不了：{exc}")


def _parse_when(value: str, *, end_of_day: bool = False) -> datetime:
    """ISO date / time (as the bulk import), also 03.11.2026 [14:00] and 2026/11/03. Times without an offset are
    warehouse local time; a date without a time is the start of that day, or its end (23:59) for a deadline."""
    value = value.strip().replace("/", "-")
    m = re.fullmatch(r"(\d{1,2})\.(\d{1,2})\.(\d{4})(?:[ T](\d{1,2}):(\d{2}))?", value)
    if m:
        d, mo, y, hh, mm = m.groups()
        parsed, date_only = datetime(int(y), int(mo), int(d), int(hh or 0), int(mm or 0)), hh is None
    else:
        date_only = bool(re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}", value))
        if date_only:
            y, mo, d = (int(x) for x in value.split("-"))
            parsed = datetime(y, mo, d)
        else:
            parsed = main._parse_bulk_datetime(value)
            if parsed.tzinfo is not None:
                return parsed.astimezone(timezone.utc)
    if date_only and end_of_day:
        parsed = parsed.replace(hour=23, minute=59)
    return parsed.replace(tzinfo=WAREHOUSE_TZ).astimezone(timezone.utc)


_TRUE = {"1", "y", "yes", "true", "ja", "x", "是", "有", "含"}
_FALSE = {"", "0", "n", "no", "false", "nein", "否", "无", "不含"}
_RUSH = {"rush", "urgent", "express", "加急", "急", "1", "yes", "true", "是"}
_STANDARD = {"", "standard", "normal", "标准", "普通", "0", "no", "false", "否"}


def _evidence(value: str) -> list[dict]:
    value = value.strip()
    if not value:
        return []
    if value.startswith("["):
        data = json.loads(value)
        if not isinstance(data, list):
            raise ValueError("not a list")
        return [{"type": str(x.get("type", ""))[:30], "count": int(x.get("count", 1))} for x in data if isinstance(x, dict)][:20]
    out = []
    for part in re.split(r"[;,|，；]+", value):
        if not part.strip():
            continue
        kind, _, count = part.strip().partition(":")
        out.append({"type": kind.strip()[:30], "count": int(count) if count.strip() else 1})
    return out[:20]


def _parse_row(raw: dict[str, str]) -> tuple[dict, dict, list[str]]:
    problems: list[str] = []
    for field, value in raw.items():
        if len(value) > FIELD_LIMITS.get(field, 1000):
            problems.append(f"{field} 超过 {FIELD_LIMITS.get(field, 1000)} 个字符")
    header: dict[str, Any] = {}
    header["doc_type"] = (raw.get("doc_type") or "").strip().lower()  # defaults are applied per order (_finish_header)
    header["owner_code"] = raw.get("owner_code", "").strip()
    header["warehouse_code"] = raw.get("warehouse_code", "").strip()
    task = raw.get("task_type", "").strip()
    task_code = TASK_TYPE_BY_LABEL.get(_norm(task)) if task else ""
    if task and not task_code:
        problems.append(f"作业类型「{task}」不认识（可用：{'、'.join(TASK_TYPES.values())}）")
    header["task_type"] = task_code or ""
    pr = raw.get("priority", "").strip().lower()
    header["priority"] = "rush" if pr in _RUSH else "standard"
    if pr not in _RUSH and pr not in _STANDARD:
        problems.append(f"时效等级「{raw.get('priority')}」只能是 标准 / 加急")
    for field in ("earliest_start", "due_at"):
        value = raw.get(field, "").strip()
        header[field] = None
        if value:
            try:
                header[field] = _parse_when(value, end_of_day=field == "due_at")
            except ValueError:
                problems.append(f"{field} 时间格式不对（用 2026-11-03 14:00 或 03.11.2026）")
    header["result_spec"] = raw.get("result_spec", "").strip()
    try:
        header["required_evidence"] = _evidence(raw.get("required_evidence", ""))
    except (ValueError, TypeError, AttributeError):
        header["required_evidence"] = []
        problems.append("证据要求格式：photo:2;video:1")
    pii = raw.get("contains_personal_data", "").strip().lower()
    header["contains_personal_data"] = pii in _TRUE
    if pii not in _TRUE and pii not in _FALSE:
        problems.append("含终端客户数据 只能填 是 / 否")
    header["assigned_employee_no"] = raw.get("assigned_employee_no", "").strip()
    line = {f: raw.get(f, "").strip() for f in LINE_FIELDS}
    qty_text = line.get("qty", "")
    line["qty"] = 0
    if qty_text:
        try:
            qty = float(qty_text.replace(",", "."))
            if qty < 0 or qty != int(qty) or qty > 10_000_000:
                raise ValueError
            line["qty"] = int(qty)
        except ValueError:
            problems.append(f"数量「{qty_text}」必须是 0 或正整数")
    header["_task_unknown"] = bool(task and not task_code)
    return header, line, problems


def _finish_header(header: dict, settings: dict, owners: list[str]) -> None:
    """Defaults of the external system, applied once per order after its rows were merged."""
    header["doc_type"] = header.get("doc_type") or (settings.get("default_doc_type") or "").strip().lower()[:30]
    header["owner_code"] = header.get("owner_code") or settings.get("default_owner_code") or (owners[0] if len(owners) == 1 else "")
    if not header.get("task_type") and not header.get("_task_unknown"):
        header["task_type"] = settings.get("default_task_type") or _doc_task(header["doc_type"])


def _doc_task(doc_type: str) -> str:
    """Task type implied by a document type (asn → receive, return → return_inspection, pick → pick …)."""
    return DOC_TYPE_TASKS.get(doc_type) or (doc_type if doc_type in TASK_TYPES else "")


def _required_problems(header: dict) -> list[str]:
    """Checked per order after the rows of one document were merged (later rows may leave header fields empty)."""
    out = []
    if not header.get("doc_type"):
        out.append("单据类型必填（或在外部系统设置里填默认单据类型）")
    if not header.get("owner_code"):
        out.append("货主代码必填")
    if not header.get("task_type") and not header.get("_task_unknown"):
        out.append("作业类型必填（或在外部系统设置里填默认作业类型）")
    return out


class ImportIn(BaseModel):
    system_id: str = Field(min_length=1, max_length=36)
    file_name: str = Field(default="import.csv", max_length=180)
    csv_text: Optional[str] = Field(default=None, max_length=5_000_000)
    file_base64: Optional[str] = Field(default=None, max_length=7_000_000)
    dry_run: bool = False


def _custom_columns(settings: dict) -> dict[str, str]:
    """The system's column template ({field: their header}) as {normalised header: field}."""
    columns = settings.get("columns") or {}
    return {_norm(v): k for k, v in columns.items() if isinstance(v, str) and v} if isinstance(columns, dict) else {}


def _field_of(custom: dict[str, str], cell: str) -> Optional[str]:
    """Canonical field of a header cell: the system's own header name first, then the aliases of WO_COLUMNS."""
    key = _norm(cell or "")
    return (custom.get(key) or ALIASES.get(key)) if key else None


def _table_from_upload(body: ImportIn, settings: dict, field_of) -> tuple[list[tuple[int, list[str]]], bool]:
    """([(row number in the owner's file, cells)], is CSV)."""
    def csv_rows(text: str) -> list[tuple[int, list[str]]]:
        return list(enumerate(read_csv(text, settings.get("delimiter") or "", field_of), start=1))

    if body.file_base64:
        try:
            data = base64.b64decode(body.file_base64.split(",", 1)[-1] if body.file_base64.startswith("data:") else body.file_base64, validate=True)
        except (ValueError, TypeError):
            bad(422, "文件内容不是有效的 base64")
        if len(data) > 5_000_000:
            bad(413, "文件超过 5 MB")
        if data[:2] == b"PK" or body.file_name.lower().endswith((".xlsx", ".xlsm")):
            return read_xlsx(data), False
        return csv_rows(_decode(data, settings.get("encoding") or "auto")), True
    if body.csv_text:
        return csv_rows(body.csv_text), True
    bad(422, "请上传 CSV 或 Excel 文件")


@router.post("/work-orders/import")
def import_work_orders(body: ImportIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    """文件通道: CSV / XLSX of the warehouse owner → canonical work orders. One row = one line; rows with the same
    doc no + version form one order. dry_run=true only checks (预览). Idempotent: a file imported twice creates
    nothing the second time. Rejected rows come back as an error CSV (errors_csv_url)."""
    system = _system(db, user.tenant_id, body.system_id)
    if not system.active:
        bad(409, f"外部系统 {system.code} 已停用")
    settings = system_settings(system)
    custom = _custom_columns(settings)

    def field_of(cell: str) -> Optional[str]:
        return _field_of(custom, cell)

    table, is_csv = _table_from_upload(body, settings, field_of)  # [(row number in the owner's file, cells)]
    filled = [i for i, (_, r) in enumerate(table) if any((c or "").strip() for c in r)]
    if not filled:
        bad(422, "文件是空的")
    # the header is the first row (of the first few) with a doc no column; title / report rows above it are skipped
    head = next((i for i in filled[:HEADER_SCAN_ROWS] if any(field_of(c) == "doc_no" for c in table[i][1])), filled[0])
    raw_headers = [(h or "").strip() for h in table[head][1]]
    index: dict[int, str] = {}
    used: dict[str, str] = {}
    ignored: list[str] = []
    for i, h in enumerate(raw_headers):
        if not _norm(h):
            continue
        field = field_of(h)
        if field is None:
            ignored.append(h)
            continue
        if field in used:
            bad(422, f"「{h}」和「{used[field]}」都对应字段 {field}：删掉其中一列再导入")
        used[field], index[i] = h, field
    if "doc_no" not in used:
        bad(422, f"文件前 {HEADER_SCAN_ROWS} 行里没有单号列（doc_no / 单号）：检查表头，或在外部系统设置里配列模板"
                 + ("；如果文件用的不是逗号分隔（分号 ; 、制表符或 |），也可以在外部系统设置里指定分隔符" if is_csv else ""))
    # n = the row number in the owner's file, so error rows name the row they see
    data_rows = [table[i] for i in filled if i > head]
    if not data_rows:
        bad(422, "文件里没有数据行")
    if len(data_rows) > MAX_ROWS:
        bad(413, f"一次最多导入 {MAX_ROWS} 行")
    owners = _owner_scope(system)
    parsed: list[dict] = []
    for n, r in data_rows:
        raw = {index[i]: (r[i] if i < len(r) else "").strip() for i in index}
        # recognised columns only, in the owner's header names: kept for a rejected row (error CSV), never for others
        source = {raw_headers[i]: (r[i] if i < len(r) else "") for i in sorted(index)}
        header, line, problems = _parse_row(raw)
        if len(r) > len(raw_headers) and any((c or "").strip() for c in r[len(raw_headers):]):
            problems.append("这一行的列比表头多")
        doc_no = raw.get("doc_no", "").strip()
        if not doc_no:
            problems.append("单号必填")
        header.update(doc_no=doc_no, version=raw.get("version", "").strip() or "1")
        parsed.append({"row": n, "header": header, "line": line, "problems": problems, "source": source})
    groups: dict[tuple[str, str], list[dict]] = {}
    for p in parsed:
        groups.setdefault((p["header"]["doc_no"], p["header"]["version"]), []).append(p)

    job = BulkImportJob(tenant_id=user.tenant_id, module_code=f"wo:{system.code}"[:40],
                        file_name=body.file_name.rsplit("/", 1)[-1].rsplit("\\", 1)[-1][:180] or "import.csv",
                        status="dry_run" if body.dry_run else "imported", total_rows=len(parsed), created_by=user.id,
                        valid_payload_json=json.dumps({"headers": [raw_headers[i] for i in sorted(index)], CLEAN_MARK: True},
                                                      ensure_ascii=False))
    db.add(job)
    db.flush()
    counts = {"created": 0, "duplicate": 0, "stale": 0, "rejected": 0, "pending_mapping": 0, "would_create": 0,
              "assignee_ignored": 0}
    results: list[dict] = []
    gaps: set = set()
    for (doc_no, version), rows in groups.items():
        problems = [f"第 {p['row']} 行：{x}" for p in rows for x in p["problems"]]
        header = dict(rows[0]["header"])
        if doc_no:
            for p in rows[1:]:  # later rows may leave header fields empty; filled values must agree
                for f in HEADER_FIELDS:
                    a, b = header.get(f), p["header"].get(f)
                    if b in (None, "", [], False) or f == "priority" and b == "standard":
                        continue
                    if a in (None, "", [], False) or f == "priority" and a == "standard":
                        header[f] = b
                    elif a != b:
                        problems.append(f"第 {p['row']} 行：同一单号的 {WO_COLUMNS[f][0]} 和前面的行不一致")
            if any(p["header"].get("_task_unknown") for p in rows):
                header["_task_unknown"] = True
            _finish_header(header, settings, owners)
            problems += _required_problems(header)
        lines = [p["line"] for p in rows if any(p["line"].get(f) for f in LINE_FIELDS)]
        outcome, wo, message = "rejected", None, "；".join(dict.fromkeys(problems))
        if not problems:
            if body.dry_run:
                existing = db.scalars(select(WorkOrder).where(WorkOrder.tenant_id == user.tenant_id,
                    WorkOrder.external_system_id == system.id, WorkOrder.external_doc_no == doc_no)).all()
                if any(o.external_version == version for o in existing):
                    outcome, message = "duplicate", "已导入过（同单号同版本），不会重复建单"
                elif any(_version_key(o.external_version) > _version_key(version) for o in existing):
                    outcome, message = "stale", "已有更新的版本，这一版会被忽略"
                else:
                    m = resolve_mapping(db, user.tenant_id, system.id, header["doc_type"], header["owner_code"], header["task_type"])
                    outcome = "would_create"
                    message = (f"将建单 · 工作包 {m.work_package_code}" if m else "将建单 · 没有对应的工作包，会进入待映射") + (
                        "" if not header.get("assigned_employee_no") or (m and m.delivery_model == "aueg")
                        else " · 指定工号会被忽略（非派遣工作包）")
            else:
                outcome, wo = receive_work_order(db, user.tenant_id, system, header, lines, actor_id=user.id,
                                                 channel="file", import_job_id=job.id, gaps=gaps)
                message = {"created": "已建单" + (" · 待映射" if wo.status == "pending_mapping" else f" · 工作包 {wo.work_package_code}"),
                           "duplicate": f"已导入过（{STATUSES.get(wo.status, wo.status)}），没有重复建单",
                           "stale": f"已有更新的版本 {wo.external_version}，这一版忽略"}[outcome]
                if outcome == "created" and header.get("assigned_employee_no") and wo.delivery_model != "aueg":
                    message += " · 指定工号已忽略（非派遣工作包，已记日志）"
                    counts["assignee_ignored"] += 1
                if outcome == "created" and wo.status == "pending_mapping":
                    counts["pending_mapping"] += 1
        counts[outcome] += 1
        for p in rows:
            results.append({"row": p["row"], "work_ref": f"{doc_no}@{version}", "doc_no": doc_no, "version": version,
                            "result": outcome, "message": message, "work_order_id": wo.id if wo else None,
                            "status": wo.status if wo else None, **({"source": p["source"]} if outcome == "rejected" else {})})
    sync_mapping_gaps(db, user.tenant_id, gaps)
    results.sort(key=lambda x: x["row"])
    rejected_rows = sum(r["result"] == "rejected" for r in results)
    job.valid_rows, job.rejected_rows = len(results) - rejected_rows, rejected_rows
    job.row_results_json = json.dumps(results, ensure_ascii=False, default=str)
    job.committed_at = None if body.dry_run else utcnow()
    try:
        db.commit()
    except IntegrityError:  # another import of the same file committed the same rows a moment ago
        db.rollback()
        bad(409, "同一文件正在导入，请稍后再试：另一个导入刚建了同样的单据，过一会儿再导一次（已建的单不会重复建）")
    return {"job_id": job.id, "dry_run": body.dry_run, "system_code": system.code, "file_name": job.file_name,
            "total_rows": len(results), "orders": len(groups), "rejected_rows": rejected_rows, "counts": counts,
            "ignored_columns": ignored, "recognised_columns": used,
            "errors_csv_url": f"/api/v2/work-orders/imports/{job.id}/errors.csv" if rejected_rows else None,
            "rows": [{k: v for k, v in r.items() if k != "source"} for r in results[:1000]]}


@router.get("/work-orders/imports/{job_id}/errors.csv")
def import_errors(job_id: str, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    """错误行 CSV: the rejected rows in the recognised columns (the owner's header names) plus import_result; fix and
    import again. Columns that were not recognised were never stored, so they are not in it."""
    job = db.scalar(select(BulkImportJob).where(BulkImportJob.id == job_id, BulkImportJob.tenant_id == user.tenant_id,
                                                BulkImportJob.module_code.startswith("wo:")))
    if job is None:
        bad(404, "导入记录不存在")
    headers = [h for h in _json(job.valid_payload_json, {}).get("headers", []) if h]
    rows = [{**(x.get("source") or {}), "import_result": f"row {x['row']}: {x['message']}"} for x in _json(job.row_results_json, [])
            if x.get("result") == "rejected"]
    return main.bulk_csv_response(rows, headers + ["import_result"], f"work_orders_import_errors_{job.created_at:%Y%m%d}.csv")


# ── one-off clean-ups of data written by earlier releases (run at every start, a cheap no-op once done) ─────

def cleanup_legacy_data(engine) -> dict:
    """Called by main.ensure_added_columns at start-up; idempotent. Never stops the start: a failure is logged and the
    clean-up runs again at the next start.
    · Work-order import jobs written before an import kept only the recognised columns (02d62f8) still hold every column
      of every row (收件人 / 买家姓名 / 买家地址 …). The row copy of accepted, duplicate and dry-run rows is dropped;
      rejected rows keep the recognised columns only (WO_COLUMNS fields and aliases, the system's column template — the
      import's own rule), and the headers are cut to those. A cleaned job is marked (valid_payload_json.recognised_only,
      as new imports are), so later starts read only the small headers of each job.
      Jobs of the release after it (ca46720, before the mark) already hold only the columns recognised on the day of
      the import, and a row copy on rejected rows only (02d62f8 kept one on every row): they keep their own headers
      and are only marked, since today's template may no longer recognise them; a key outside the job's own headers is
      still cut to what is recognised today. A job whose rows were all rejected cannot be told apart and is cut.
    · Mapping package codes saved before codes were upper-cased ('wp-w', HR's WP-W) are upper-cased the way a save
      does it, and the open orders of the tenant are remapped (accepted orders keep the code they were accepted on;
      capacity_problem counts them without case).
    · VAS work events (action vas_<service>, ref ext:vas:<order>:<done>) booked with the order's SKU: the SKU is
      cleared, so the per-SKU stock ledger (/reports/ledger) stops showing them as stock movements. The stock legs
      (vas_<service>_in / _out, refs ext:vas_<service>_in:… / _out:…) are not touched."""
    from ext.vas import SERVICES as VAS_SERVICES_BOOKED
    try:
        with Session(engine) as db:
            codes, tenants = 0, set()
            for m in db.scalars(select(WorkOrderMapping).where(WorkOrderMapping.work_package_code
                                != func.upper(func.trim(WorkOrderMapping.work_package_code))).order_by(WorkOrderMapping.id)).all():
                upper = (m.work_package_code or "").strip().upper()[:80]
                if upper and upper != m.work_package_code:
                    m.work_package_code, codes = upper, codes + 1
                    tenants.add(m.tenant_id)
            db.flush()
            remapped = sum(remap_open_orders(db, t, actor_id="startup_cleanup") for t in sorted(tenants))
            todo = [job_id for job_id, payload in db.execute(
                select(BulkImportJob.id, BulkImportJob.valid_payload_json).where(BulkImportJob.module_code.startswith("wo:"))
                .order_by(BulkImportJob.id)).all() if not (isinstance(p := _json(payload, {}), dict) and p.get(CLEAN_MARK))]
            templates: dict[tuple[str, str], dict[str, str]] = {}
            for job_id in todo:
                job = db.get(BulkImportJob, job_id)
                key = (job.tenant_id, job.module_code)
                if key not in templates:  # module_code is f"wo:{system code}"[:40]
                    code = job.module_code[3:]
                    same = ExternalSystem.code.startswith(code, autoescape=True) if len(job.module_code) >= 40 else ExternalSystem.code == code
                    found = db.scalars(select(ExternalSystem).where(ExternalSystem.tenant_id == job.tenant_id, same)).all()
                    templates[key] = _custom_columns(system_settings(found[0])) if len(found) == 1 else {}
                custom = templates[key]
                rows, kept = _json(job.row_results_json, None), []
                rows = [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
                payload = _json(job.valid_payload_json, {})
                headers = payload.get("headers") if isinstance(payload, dict) else None
                headers = headers if isinstance(headers, list) else []
                # ca46720: no row copy on a row that was not rejected → its headers are the columns recognised that day
                done = [r for r in rows if r.get("result") != "rejected"]
                own = {h for h in headers if isinstance(h, str) and h} if done and not any("source" in r for r in done) else set()
                for r in rows:
                    source = r.pop("source", None)
                    if r.get("result") == "rejected" and isinstance(source, dict):
                        r["source"] = {k: v for k, v in source.items() if k in own or _field_of(custom, k)}
                    kept.append(r)
                job.row_results_json = json.dumps(kept, ensure_ascii=False, default=str)
                job.valid_payload_json = json.dumps({"headers": [h for h in headers if isinstance(h, str)
                                                                 and (h in own or _field_of(custom, h))], CLEAN_MARK: True},
                                                    ensure_ascii=False)
            Op = main.Operation
            events = db.execute(update(Op).where(Op.action.in_([f"vas_{s}" for s in VAS_SERVICES_BOOKED]),
                                                 Op.external_ref.like("ext:vas:%"), Op.sku != "")
                                .values(sku="").execution_options(synchronize_session=False)).rowcount or 0
            db.commit()
    except Exception:  # noqa: BLE001 — never block the start
        log.exception("legacy data clean-up failed; it runs again at the next start")
        return {"error": True}
    if todo or events or codes:
        log.info("legacy data clean-up: %d work-order import jobs cut to / marked as recognised columns, %d VAS work events "
                 "without SKU, %d mapping package codes upper-cased (%d open orders remapped)", len(todo), events, codes, remapped)
    return {"import_jobs": len(todo), "vas_events": events, "mapping_codes": codes}
