"""Jobs for the HR live board: what is being worked on in this warehouse, with the quantity
counted by our scans. HR decides who works on it (site manager, workers' phones) and for how long.

Every integration round the active work (and work finished in the last day) is sent to HR's
/api/v1/work-jobs/ingest with the warehouse's ERP key; HR upserts by external_ref, so resending is
harmless. Only work fields are sent — document numbers and quantities, never customer names,
SKUs, addresses or notes.

What becomes a job (P0-6, docs/WMS作业中枢与仓库方系统对接方案.md 6.2 #10): inbound orders, transload containers, pick
waves, return orders (receipt / inspection), VAS orders and WorkTasks (incl. those released from a canonical work
order). A job from a work order (P0-3) has the external_ref wms:{仓}:ext:{系统}:{单号} and carries, when known, the
work package code, the HR operation code, the delivery model, the SOP revision frozen at release
({id, code, no, sha256}) and the required skills — codes only. It never carries the owner's document number outside
the external_ref, SKUs, serial numbers, quantities per SKU or the result spec (EU_CROSS_BORDER_OPERATING_MODEL.md).
A worker the warehouse owner named is never sent: HR dispatches (AÜG rule, 3.5).

A task made from one of HR's own jobs (阶段 2, contract R3 / R4: external_ref hr:{作业号}, payload.source 'hr_job') is
pushed with exactly that ref, HR's title and the work package / operation codes; HR updates its own job. One the WMS
cancelled because HR closed the job is not sent again.

hr_work_event() decides what the ERP outbox (main.flush_outbox_once) sends HR for one ledger row (6.2 #11)."""
from __future__ import annotations

import hashlib
import json
import os
from datetime import timedelta
from typing import Any, Optional

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

import main
from main import Operation, PickAllocation, PickWave, Tenant, WorkTask, utcnow
from ext.models import (ExternalSystem, InboundLine, InboundOrder, ReturnLine, ReturnOrder, TransloadContainer, VasOrder,
                        WorkOrder, WorkOrderMapping)
from ext.transload import container_stats

_sent: dict[str, str] = {}  # external_ref → fingerprint of the last payload HR accepted

HR_REF_MAX = 120        # HR WorkJob.external_ref
BATCH = 200             # jobs per request (HR accepts at most 500)
VAS_LABELS = {"relabel": "换标", "kitting": "组套", "dekitting": "拆套", "photo": "拍照", "inspection": "质检", "repack": "重新包装"}
TASK_KIND_LABELS = {"inbound": "入库作业", "outbound": "出库作业", "return": "退货作业", "transfer": "移库作业", "service": "仓内作业"}
TASK_OPEN = ("released", "accepted", "in_progress", "exception")
CANCELLED_WINDOW = timedelta(days=14)  # VAS orders have no cancel time: cancelled ones created in the last 14 days are sent

# Stock-flow legs of one value-added service (vas.complete_vas books stock out and in). They are inventory, not work:
# the work event is one vas_<service> per completion with the real quantity (6.2 #11). For legs an older version put
# into the outbox before an upgrade, the leg that equals the work done is sent as that event, the other is skipped.
VAS_LEGS: dict[str, Optional[str]] = {"vas_relabel_out": None, "vas_relabel_in": "vas_relabel",
                                      "vas_kitting_out": None, "vas_kitting_in": "vas_kitting",
                                      "vas_dekitting_out": "vas_dekitting", "vas_dekitting_in": None}


def hr_work_event(op: Operation) -> Optional[dict]:
    """{op, qty[, work_ref]} the outbox sends HR for this ledger row, or None when it is not a work event (a stock
    leg of a VAS order). work_ref (vas:{order id}:{done after the step}) is shared by everything that describes the
    same completion step; HR uses it as the idempotency key."""
    action = op.action or ""
    if action in VAS_LEGS:
        base = VAS_LEGS[action]
        return None if base is None else {"op": base, "qty": abs(op.quantity or 0)}
    out: dict = {"op": action, "qty": op.quantity if action == "count_adjust" else abs(op.quantity or 0)}
    if action.startswith("vas_") and (op.external_ref or "").startswith("ext:vas:"):
        out["work_ref"] = op.external_ref[len("ext:"):]
    # 退货逐件作业事件（契约 C1，ext/return_units.py）：op ret_<步骤>，每件每步一条、数量 1，
    # work_ref = ret:{单件 id}:{步骤}（包裹收货是 ret:{退货单 id}:receipt），HR 按 work_ref + 工号去重
    if action.startswith("ret_") and (op.external_ref or "").startswith("ext:ret:"):
        out["work_ref"] = op.external_ref[len("ext:"):]
    return out


def hr_jobs_url(tenant: Optional[Tenant] = None) -> str:
    """Where this warehouse's jobs go: HR_JOBS_URL, else the HR paired with the 对接码, else derived from ERP_INGEST_URL."""
    explicit = os.getenv("HR_JOBS_URL", "")
    if explicit:
        return explicit
    if tenant is not None and tenant.hr_url:
        return tenant.hr_url.rstrip("/") + "/api/v1/work-jobs/ingest"
    base = main.ERP_INGEST_URL
    return base.replace("/ops/ingest", "/work-jobs/ingest") if base.endswith("/ops/ingest") else ""


def _json(text: Optional[str], default: Any) -> Any:
    try:
        return json.loads(text) if text else default
    except (TypeError, ValueError):
        return default


def hr_ref(warehouse_code: str, system_code: str, doc_no: str) -> str:
    """wms:{仓}:ext:{系统}:{单号} (workorders.hr_external_ref), kept within HR's 120 characters by hashing the document
    number of an over-long reference."""
    from ext.workorders import hr_external_ref
    ref = hr_external_ref(warehouse_code, system_code, doc_no)
    if len(ref) <= HR_REF_MAX:
        return ref
    digest = hashlib.sha256(f"{system_code}:{doc_no}".encode()).hexdigest()
    short = f"wms:{warehouse_code}:ext:{system_code}:#{digest[:32]}"
    return short if len(short) <= HR_REF_MAX else f"wms:{warehouse_code}:ext:#{digest[:48]}"[:HR_REF_MAX]


def sop_revision_out(raw: Any) -> Optional[dict]:
    """The frozen SOP revision as HR reads it: {id, code, no, sha256} (work orders store {id, sop_code, version, hash})."""
    if not isinstance(raw, dict):
        return None
    out = {"id": raw.get("id", raw.get("revision_id")), "code": raw.get("code") or raw.get("sop_code"),
           "no": raw.get("no", raw.get("revision_no", raw.get("version"))),
           "sha256": raw.get("sha256") or raw.get("content_sha256") or raw.get("hash")}
    out = {k: v for k, v in out.items() if v not in (None, "")}
    return out or None


def skills_out(raw: Any) -> list[dict]:
    out = []
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, str):
            item = {"code": item}
        if isinstance(item, dict) and (item.get("code") or item.get("skill_code")):
            level = item.get("min_level", item.get("level", 1))
            out.append({"code": str(item.get("code") or item.get("skill_code"))[:40],
                        "min_level": int(level) if str(level).isdigit() else 1})
    return out[:20]


def _codes(package: Any = None, operation: Any = None, model: Any = None, sop: Any = None, skills: Any = None) -> dict:
    """The P0-3 fields of a job, only those that are known (an unknown field is left out, never sent empty)."""
    out: dict = {}
    if package:
        out["work_package_code"] = str(package)[:30]
    if operation:
        out["operation_code"] = str(operation)[:30]
    if model:
        out["delivery_model"] = str(model)[:20]
    sop = sop_revision_out(sop)
    if sop:
        out["sop_revision"] = sop
    skills = skills_out(skills)
    if skills:
        out["required_skills"] = skills
    return out


def _orders_for(db: Session, tenant_id: str, column, ids: list[str]) -> dict[str, WorkOrder]:
    """Work orders released into these internal objects, by internal id (the newest version first wins)."""
    if not ids:
        return {}
    out: dict[str, WorkOrder] = {}
    for wo in db.scalars(select(WorkOrder).where(WorkOrder.tenant_id == tenant_id, column.in_(ids))
                         .order_by(WorkOrder.received_at.desc())).all():
        out.setdefault(getattr(wo, column.key), wo)
    return out


def _hr_snapshot(db: Session, tenant_id: str) -> dict:
    """The HR snapshot this WMS holds (P0-8 downlink, ext.hrsync), or {} — it only adds the required skills."""
    try:
        from ext import hrsync
        return hrsync.snapshot_payload(hrsync.current_snapshot(db, tenant_id)) or {}
    except Exception:  # noqa: BLE001 - optional enrichment (no downlink here yet): skills stay unknown, the push goes on
        return {}


def snapshot_skills(snap: dict, package_code: Optional[str], task_type: str = "", operation_code: Optional[str] = None) -> list[dict]:
    """[{code, min_level}] HR requires for this work package (+ operation), from the HR snapshot; [] when unknown."""
    package = next((p for p in snap.get("work_packages") or [] if isinstance(p, dict) and p.get("package_no") == package_code), None)
    if not package_code or package is None:
        return []
    try:
        from ext.hrsync import required_skills
        req = required_skills(snap, package, package_code, task_type or "", operation_code or None)
    except Exception:  # noqa: BLE001 - optional enrichment: never stop the push
        return []
    return [{"code": code, "min_level": level} for code, level in sorted(req.items())]


def _from_order(db: Session, wh: str, wo: WorkOrder, ctx: dict) -> dict:
    """external_ref + codes of a job made from a canonical work order. The owner's document number appears only
    inside the external_ref (design P0-3), so reference_no is left empty. Required skills: the order's / mapping's
    when they carry them, else HR's requirements for the package (+ operation) from the HR snapshot."""
    systems = ctx["systems"]
    if wo.external_system_id not in systems:
        system = db.get(ExternalSystem, wo.external_system_id)
        systems[wo.external_system_id] = system.code if system else "unknown"
    mapping = db.get(WorkOrderMapping, wo.mapping_id) if wo.mapping_id else None
    skills = _json(getattr(wo, "required_skills_json", None), None) or _json(getattr(mapping, "required_skills_json", None), None) \
        or snapshot_skills(ctx["hr"], wo.work_package_code, wo.task_type, wo.operation_code)
    return {"external_ref": hr_ref(wh, systems[wo.external_system_id], wo.external_doc_no), "reference_no": None,
            "system": systems[wo.external_system_id],
            **_codes(wo.work_package_code, wo.operation_code, wo.delivery_model, _json(wo.sop_revision_json, None), skills)}


# 阶段 2 (contract R3 / R4, docs/HR与WMS仓库打通方案.md 4.5): a job HR created at a labour / hub warehouse comes down in the
# snapshot (hr_jobs) and becomes a WorkTask with external_ref hr:{作业号} and payload.source 'hr_job' (ext.hrsync.
# apply_hr_jobs). It is pushed back with exactly that ref, so HR updates its own job instead of creating a new one. A task
# with an hr: ref that the sync did not create (an ERP task, a bulk-import row) is an ordinary task: wms:{仓}:task:{id}.
HR_TASK_SOURCE = "hr_job"


def task_payload(task: WorkTask) -> dict:
    payload = _json(task.payload, {})
    return payload if isinstance(payload, dict) else {}


def is_hr_task(task: WorkTask, payload: Optional[dict] = None) -> bool:
    """A WorkTask the HR snapshot created from one of HR's own jobs (hr:{作业号})."""
    ref = task.external_ref or ""
    if not ref.startswith("hr:") or len(ref) <= 3:
        return False
    return (task_payload(task) if payload is None else payload).get("source") == HR_TASK_SOURCE


def task_push_refs(db: Session, tenant: Tenant, tasks: list[WorkTask]) -> dict[str, str]:
    """task id → the external_ref the job push gives HR for it (_task_jobs): hr:{作业号} for a task made from an HR job,
    wms:{仓}:ext:{系统}:{单号} when a work order released it, else wms:{仓}:task:{id}. One query for the whole list."""
    wh = tenant.erp_warehouse_code or tenant.slug
    out: dict[str, str] = {}
    rest = []
    for task in tasks:
        if is_hr_task(task):
            out[task.id] = task.external_ref
        else:
            rest.append(task)
    orders = _orders_for(db, tenant.id, WorkOrder.work_task_id, [t.id for t in rest])
    systems: dict[str, str] = {}
    for task in rest:
        wo = orders.get(task.id)
        if wo is None:
            out[task.id] = f"wms:{wh}:task:{task.id}"
            continue
        if wo.external_system_id not in systems:
            system = db.get(ExternalSystem, wo.external_system_id)
            systems[wo.external_system_id] = system.code if system else "unknown"
        out[task.id] = hr_ref(wh, systems[wo.external_system_id], wo.external_doc_no)
    return out


def hr_job_ref(db: Session, tenant: Tenant, kind: str, obj: Any) -> str:
    """The external_ref HR knows the job of this WMS object by (kind: inbound | transload | wave | return | vas | task):
    hr:{作业号} for a task made from an HR job, wms:{仓}:ext:{系统}:{单号} when a work order released it, else
    wms:{仓}:{kind}:{id}. For matching HR's dispatch list."""
    if kind == "task" and is_hr_task(obj):
        return obj.external_ref
    wh = tenant.erp_warehouse_code or tenant.slug
    column = {"inbound": WorkOrder.inbound_order_id, "return": WorkOrder.return_order_id, "vas": WorkOrder.vas_order_id,
              "task": WorkOrder.work_task_id}.get(kind)
    wo = _orders_for(db, tenant.id, column, [obj.id]).get(obj.id) if column is not None else None
    if wo is not None:
        system = db.get(ExternalSystem, wo.external_system_id)
        return hr_ref(wh, system.code if system else "unknown", wo.external_doc_no)
    return f"wms:{wh}:{kind}:{obj.id}"


def _one_per_ref(jobs: list[dict]) -> list[dict]:
    """One job per external_ref: two versions of a work order share it (wms:…:ext:…:单号); the live one wins."""
    rank = {"open": 0, "done": 1, "cancelled": 2}
    best: dict[str, dict] = {}
    for job in jobs:
        have = best.get(job["external_ref"])
        if have is None or rank[job["status"]] < rank[have["status"]]:
            best[job["external_ref"]] = job
    return [j for j in jobs if best.get(j["external_ref"]) is j]


def job_snapshot(db: Session, tenant: Tenant) -> list[dict]:
    t, wh = tenant.id, tenant.erp_warehouse_code or tenant.slug
    since = utcnow() - timedelta(days=1)
    ctx = {"systems": {}, "hr": _hr_snapshot(db, t)}  # system codes by id; the HR snapshot (required skills)
    jobs = []
    inbound = db.scalars(select(InboundOrder).where(InboundOrder.tenant_id == t, (
        InboundOrder.status.in_(["arrived", "receiving"])) | (InboundOrder.received_at >= since))).all()
    inbound_orders = _orders_for(db, t, WorkOrder.inbound_order_id, [a.id for a in inbound])
    for a in inbound:
        planned, done = db.execute(select(func.coalesce(func.sum(InboundLine.expected_qty), 0), func.coalesce(func.sum(InboundLine.received_qty), 0))
                                   .where(InboundLine.inbound_id == a.id)).one()
        container = a.inbound_type == "container"
        wo = inbound_orders.get(a.id)
        job = {"external_ref": f"wms:{wh}:inbound:{a.id}", "op_code": "WMS_UNLOAD" if container else "WMS_RECEIVE",
               "title": f"{'卸柜收货' if container else '收货'} {a.container_no or a.asn_no}", "reference_no": a.container_no or a.asn_no,
               "planned_qty": float(planned or 0) or None, "done_qty": float(done or 0), "unit": "件",
               "status": "open" if a.status in ("arrived", "receiving") else "cancelled" if a.status == "cancelled" else "done"}
        if wo is not None:  # the ASN number of a released work order is the owner's document number
            extra = _from_order(db, wh, wo, ctx)
            system = extra.pop("system")
            job.update(extra, title=f"{'卸柜收货' if container else '收货'}（{system} 工单）")
        jobs.append(job)
    for c in db.scalars(select(TransloadContainer).where(TransloadContainer.tenant_id == t, (
            TransloadContainer.status == "gated_in") | (TransloadContainer.closed_at >= since))).all():
        total = container_stats(db, c)["total"]
        jobs.append({"external_ref": f"wms:{wh}:transload:{c.id}", "op_code": "WMS_TRANSLOAD", "title": f"快拆卸柜 {c.container_no}",
                     "reference_no": c.container_no, "planned_qty": float(total.get("pallets_forecast") or 0) or None,
                     "done_qty": float(total.get("received") or 0), "unit": "托",
                     "status": "open" if c.status == "gated_in" else "cancelled" if c.status == "cancelled" else "done"})
    for w in db.scalars(select(PickWave).where(PickWave.tenant_id == t, (
            PickWave.status.in_(["released", "picking"])) | (PickWave.created_at >= since))).all():
        planned, done = db.execute(select(func.coalesce(func.sum(PickAllocation.quantity), 0), func.coalesce(func.sum(PickAllocation.picked_qty), 0))
                                   .where(PickAllocation.wave_id == w.id)).one()
        jobs.append({"external_ref": f"wms:{wh}:wave:{w.id}", "op_code": "WMS_PICK", "title": f"波次拣货 {w.wave_no}", "reference_no": w.wave_no,
                     "planned_qty": float(planned or 0) or None, "done_qty": float(done or 0), "unit": "件",
                     "status": "open" if w.status in ("released", "picking") else "cancelled" if w.status == "cancelled" else "done"})
    jobs += _return_jobs(db, t, wh, since, ctx) + _vas_jobs(db, t, wh, since, ctx) + _task_jobs(db, t, wh, since, ctx)
    return _one_per_ref(jobs)


def _due(value) -> dict:
    return {"due_at": main.as_utc(value).isoformat()} if value else {}


def _return_jobs(db: Session, t: str, wh: str, since, ctx: dict) -> list[dict]:
    """Return orders: receipt and inspection work. Open while received / inspected; an expected return only when a work
    order released it (dispatchable work, 3.3 可派工); unclaimed parcels are not work yet (no owner, no inspection)."""
    recent_cancel = utcnow() - CANCELLED_WINDOW
    released = select(WorkOrder.return_order_id).where(WorkOrder.tenant_id == t, WorkOrder.return_order_id.is_not(None),
                                                       (WorkOrder.status != "cancelled") | (WorkOrder.cancelled_at >= recent_cancel))
    rows = db.scalars(select(ReturnOrder).where(ReturnOrder.tenant_id == t, ReturnOrder.status.in_(["received", "inspected"])
                                                | (ReturnOrder.completed_at >= since)
                                                | ((ReturnOrder.status == "expected") & ReturnOrder.id.in_(released)))).all()
    orders = _orders_for(db, t, WorkOrder.return_order_id, [r.id for r in rows])
    out = []
    for r in rows:
        expected, inspected = db.execute(select(func.coalesce(func.sum(ReturnLine.expected_qty), 0), func.coalesce(func.sum(ReturnLine.received_qty), 0))
                                         .where(ReturnLine.return_id == r.id)).one()
        wo = orders.get(r.id)
        status = "done" if r.status == "completed" else "open"
        if wo is not None and wo.status == "cancelled" and r.status == "expected":
            status = "cancelled"  # withdrawn before the parcel arrived (a return order has no cancelled state of its own)
        job = {"external_ref": f"wms:{wh}:return:{r.id}", "op_code": "WMS_RETURN", "title": f"退货收货 / 鉴定 {r.rma_no}",
               "reference_no": r.rma_no, "planned_qty": float(expected or 0) or None, "done_qty": float(inspected or 0), "unit": "件",
               "status": status}
        if wo is not None:  # the RMA number of a released work order is the owner's document number
            extra = _from_order(db, wh, wo, ctx)
            system = extra.pop("system")
            job.update(extra, **_due(wo.due_at), title=f"退货收货 / 鉴定（{system} 工单）")
        out.append(job)
    return out


def _vas_jobs(db: Session, t: str, wh: str, since, ctx: dict) -> list[dict]:
    rows = db.scalars(select(VasOrder).where(VasOrder.tenant_id == t, VasOrder.status.in_(["requested", "in_progress"])
                                             | (VasOrder.completed_at >= since)
                                             | ((VasOrder.status == "cancelled") & (VasOrder.created_at >= utcnow() - CANCELLED_WINDOW)))).all()
    orders = _orders_for(db, t, WorkOrder.vas_order_id, [v.id for v in rows])
    out = []
    for v in rows:
        label = VAS_LABELS.get(v.service_type, v.service_type)
        job = {"external_ref": f"wms:{wh}:vas:{v.id}", "op_code": "WMS_VAS", "title": f"增值服务 · {label} {v.vas_no}",
               "reference_no": v.vas_no, "planned_qty": float(v.quantity or 0) or None, "done_qty": float(v.done_qty or 0),
               "unit": "套" if v.service_type in ("kitting", "dekitting") else "件",
               "status": {"completed": "done", "cancelled": "cancelled"}.get(v.status, "open")}
        wo = orders.get(v.id)
        if wo is not None:  # VAS numbers are our own: kept as the reference
            extra = _from_order(db, wh, wo, ctx)
            system = extra.pop("system")
            job.update(extra, **_due(wo.due_at), reference_no=v.vas_no, title=f"增值服务 · {label}（{system} 工单）")
        out.append(job)
    return out


def _task_jobs(db: Session, t: str, wh: str, since, ctx: dict) -> list[dict]:
    """WorkTasks (ERP tasks, bulk-import instructions, released work orders). Only whitelisted payload keys are read:
    the payload of an import also holds its custom fields (SKUs, notes), which never go to HR."""
    rows = db.scalars(select(WorkTask).where(WorkTask.tenant_id == t, WorkTask.status.in_(TASK_OPEN) | (WorkTask.updated_at >= since))).all()
    orders = _orders_for(db, t, WorkOrder.work_task_id, [x.id for x in rows])
    out = []
    for task in rows:
        payload = task_payload(task)
        status = "open" if task.status in TASK_OPEN else "done" if task.status == "completed" else "cancelled" if task.status == "cancelled" else None
        if status is None:
            continue
        if is_hr_task(task, payload):  # R4: HR's own job, pushed back with exactly its ref (HR updates that job)
            if status == "cancelled" and payload.get("hr_closed"):
                continue  # cancelled here because HR closed the job: HR knows, nothing to tell it
            out.append(_hr_task_job(task, payload, status))
            continue
        qty = payload.get("total_qty")
        qty = float(qty) if isinstance(qty, (int, float)) and not isinstance(qty, bool) and qty > 0 else None
        kind = TASK_KIND_LABELS.get(task.kind, "仓内作业")
        known = payload.get("source") == "work_order" or bool(payload.get("department_code"))  # our own fixed labels
        work_type = str(payload.get("work_type") or "")[:60] if known else ""
        ref = f"T-{task.id[:8].upper()}"
        job = {"external_ref": f"wms:{wh}:task:{task.id}", "op_code": "WMS_TASK", "title": f"{kind} · {work_type}" if work_type else kind,
               "reference_no": ref, "planned_qty": qty, "unit": "件" if qty else "", "status": status,
               **({"done_qty": qty} if status == "done" and qty else {}), **_due(task.due_at),
               **_codes(payload.get("work_package_code"), payload.get("operation_code"), payload.get("delivery_model"),
                        payload.get("sop_revision"), payload.get("required_skills")
                        or snapshot_skills(ctx["hr"], payload.get("work_package_code"), str(payload.get("task_type") or ""),
                                           payload.get("operation_code")))}
        wo = orders.get(task.id)
        if wo is not None:
            extra = _from_order(db, wh, wo, ctx)
            system = extra.pop("system")
            job.update(extra, reference_no=ref, title=f"{work_type or kind}（{system} 工单）")
        out.append(job)
    return out


def _hr_task_job(task: WorkTask, payload: dict, status: str) -> dict:
    """The push of a task made from HR's own job (R4): exactly its hr:{作业号} ref, HR's own title and codes, our status.
    HR's ingest recognises the hr: ref and updates that job (status progress / done, members as for every job)."""
    title = str(payload.get("title") or "").strip()[:200] or f"HR 作业 {payload.get('hr_job_no') or task.external_ref[3:]}"
    return {"external_ref": task.external_ref[:HR_REF_MAX], "op_code": "WMS_TASK", "title": title,
            "reference_no": f"T-{task.id[:8].upper()}", "planned_qty": None, "unit": "", "status": status, **_due(task.due_at),
            **_codes(payload.get("work_package_code"), payload.get("operation_code"))}


def push_jobs(db: Session, tenant: Tenant) -> dict:
    url = hr_jobs_url(tenant)
    if not url or not tenant.erp_key_ciphertext:
        return {"skipped": "HR connection not configured"}
    changed = []
    for job in job_snapshot(db, tenant):
        fingerprint = hashlib.sha256(json.dumps(job, sort_keys=True).encode()).hexdigest()
        if _sent.get(job["external_ref"]) != fingerprint:
            changed.append((job, fingerprint))
    if not changed:
        return {"sent": 0}
    key, notes = main.decrypt_key(tenant.erp_key_ciphertext), []
    for start in range(0, len(changed), BATCH):  # HR takes at most 500 jobs per request
        batch = changed[start:start + BATCH]
        response = httpx.post(url, json={"jobs": [j for j, _ in batch]}, headers={"X-API-Key": key}, timeout=15)
        if response.status_code >= 300:
            raise RuntimeError(f"HR rejected jobs ({response.status_code}): {response.text[:300]}")
        for job, fingerprint in batch:
            _sent[job["external_ref"]] = fingerprint
        try:
            body = response.json()
        except Exception:  # noqa: BLE001 - an older HR answers without notes
            body = {}
        if isinstance(body, dict):
            notes += [*body.get("notes", []), *body.get("errors", [])]
            for error in body.get("errors", []):  # a row HR could not read is sent again next round
                _sent.pop((error or {}).get("external_ref"), None)
    return {"sent": len(changed), **({"hr_notes": notes[:50]} if notes else {})}
