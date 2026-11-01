"""Jobs for the HR live board: what is being worked on in this warehouse, with the quantity
counted by our scans. HR decides who works on it (site manager, workers' phones) and for how long.

Every integration round the active work (and work finished in the last day) is sent to HR's
/api/v1/work-jobs/ingest with the warehouse's ERP key; HR upserts by external_ref, so resending is
harmless. Only work fields are sent — document numbers and quantities, never customer names,
SKUs, addresses or notes."""
from __future__ import annotations

import hashlib
import json
import os
from datetime import timedelta
from typing import Optional

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

import main
from main import PickAllocation, PickWave, Tenant, utcnow
from ext.models import InboundLine, InboundOrder, TransloadContainer
from ext.transload import container_stats

_sent: dict[str, str] = {}  # external_ref → fingerprint of the last payload HR accepted


def hr_jobs_url(tenant: Optional[Tenant] = None) -> str:
    """Where this warehouse's jobs go: HR_JOBS_URL, else the HR paired with the 对接码, else derived from ERP_INGEST_URL."""
    explicit = os.getenv("HR_JOBS_URL", "")
    if explicit:
        return explicit
    if tenant is not None and tenant.hr_url:
        return tenant.hr_url.rstrip("/") + "/api/v1/work-jobs/ingest"
    base = main.ERP_INGEST_URL
    return base.replace("/ops/ingest", "/work-jobs/ingest") if base.endswith("/ops/ingest") else ""


def job_snapshot(db: Session, tenant: Tenant) -> list[dict]:
    t, wh = tenant.id, tenant.erp_warehouse_code or tenant.slug
    since = utcnow() - timedelta(days=1)
    jobs = []
    for a in db.scalars(select(InboundOrder).where(InboundOrder.tenant_id == t, (
            InboundOrder.status.in_(["arrived", "receiving"])) | (InboundOrder.received_at >= since))).all():
        planned, done = db.execute(select(func.coalesce(func.sum(InboundLine.expected_qty), 0), func.coalesce(func.sum(InboundLine.received_qty), 0))
                                   .where(InboundLine.inbound_id == a.id)).one()
        container = a.inbound_type == "container"
        jobs.append({"external_ref": f"wms:{wh}:inbound:{a.id}", "op_code": "WMS_UNLOAD" if container else "WMS_RECEIVE",
                     "title": f"{'卸柜收货' if container else '收货'} {a.container_no or a.asn_no}", "reference_no": a.container_no or a.asn_no,
                     "planned_qty": float(planned or 0) or None, "done_qty": float(done or 0), "unit": "件",
                     "status": "open" if a.status in ("arrived", "receiving") else "cancelled" if a.status == "cancelled" else "done"})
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
    return jobs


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
    response = httpx.post(url, json={"jobs": [j for j, _ in changed]}, headers={"X-API-Key": main.decrypt_key(tenant.erp_key_ciphertext)}, timeout=15)
    if response.status_code >= 300:
        raise RuntimeError(f"HR rejected jobs ({response.status_code}): {response.text[:300]}")
    for job, fingerprint in changed:
        _sent[job["external_ref"]] = fingerprint
    return {"sent": len(changed)}
