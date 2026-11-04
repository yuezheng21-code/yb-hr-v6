"""Warehouse KPIs for the HR SLA report (SLA annex § 2.1: Wareneingang-Genauigkeit, Versand am selben Tag,
Bestandsgenauigkeit, Schadensquote) — one row per day and client code, plus an all-clients row (client '').

Only counts leave the warehouse: numbers of ASNs, boxes, orders, count lines, units and exceptions, and the
exception category labels. Never customer names, SKUs, addresses, notes or document numbers — the client code
is sent because HR's SLA reports are per client.

Every integration round (at most every few minutes) yesterday and today are recomputed and the rows whose
numbers changed are sent to HR's /api/v1/ext/kpis with the warehouse's ingest key; HR upserts by
(warehouse, client, day), so resending is harmless. Pushing never raises: a failed push is retried next round.

Rules (each one is a hint for people, not a legal assessment):
· receiving: ASNs whose receiving was finished that day (status received / closed); an ASN "with discrepancy"
  has a non-empty discrepancy report (short / over / damaged / unexpected lines). Supplier short deliveries are
  in there too — they are not necessarily our error, the SLA report says so.
· same-day dispatch: an order is due on the day of its carrier cutoff (OMSOrder.cutoff_at — the monitor's
  order_sla rule: shipped by the cutoff = on time). Orders without a cutoff: created before 14:00 Europe/Berlin
  → due the same day (shipped by the end of that day), later → due the next working day (Mon–Fri, like the
  carrier-channel cutoff); orders created on Saturday / Sunday are due on Monday whatever the time. An order only
  counts once it shipped or its deadline has passed; cancelled orders
  never count.
· inventory: count lines of count tasks closed that day; a line "with variance" was posted to the flow pool
  after two matching counts (status posted).
· damage: exceptions of the categories in DAMAGE_CATEGORIES; per 10 000 units handled (received + shipped).
"""
from __future__ import annotations

import hashlib
import json
import time
from collections import Counter
from datetime import date, datetime, time as dtime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

import main
from main import SKU, OMSOrder, OMSOrderLine, Tenant
from ext.models import CountLine, CountTask, InboundLine, InboundOrder, WmsException

WAREHOUSE_TZ = ZoneInfo("Europe/Berlin")
DEFAULT_CUTOFF = dtime(14, 0)          # orders without a carrier cutoff: created before 14:00 → ship the same day
DAMAGE_CATEGORIES = ("inbound_damaged",)  # 到货破损 — the only exception category in this WMS that means damage
MAX_ROWS = 60                          # HR accepts at most 60 rows per request
KPI_INTERVAL_SECONDS = 300             # recompute at most every 5 minutes per warehouse
TOP_CATEGORIES = 5

_sent: dict[tuple[str, str, str], str] = {}  # (tenant id, day, client) → fingerprint of the metrics HR accepted
_last_run: dict[str, float] = {}             # tenant id → monotonic time of the last computation


def hr_kpis_url(tenant: Optional[Tenant] = None) -> str:
    """The paired HR (对接码), else derived from ERP_INGEST_URL (older deployments); '' = not connected."""
    if tenant is not None and tenant.hr_url:
        return main.hr_base_url(tenant) + "/api/v1/ext/kpis"
    base = main.ERP_INGEST_URL
    for suffix in ("/ops/ingest", "/ext/operations"):
        if base.endswith(suffix):
            return base[: -len(suffix)] + "/ext/kpis"
    return ""


def _local_day(value: Optional[datetime]) -> Optional[date]:
    return main.as_utc(value).astimezone(WAREHOUSE_TZ).date() if value else None


def _window(day: date) -> tuple[datetime, datetime]:
    """UTC bounds a little wider than the local day; rows are then filtered by their local day in Python."""
    start = datetime.combine(day, dtime.min, WAREHOUSE_TZ).astimezone(timezone.utc) - timedelta(hours=3)
    end = datetime.combine(day + timedelta(days=1), dtime.min, WAREHOUSE_TZ).astimezone(timezone.utc) + timedelta(hours=3)
    return start, end


def order_deadline(order: OMSOrder) -> tuple[date, datetime]:
    """(due day, deadline in UTC) for the same-day dispatch rate."""
    if order.cutoff_at:
        cut = main.as_utc(order.cutoff_at)
        return cut.astimezone(WAREHOUSE_TZ).date(), cut
    created = main.as_utc(order.created_at).astimezone(WAREHOUSE_TZ)
    due = created.date()
    if created.time() >= DEFAULT_CUTOFF:
        due += timedelta(days=1)
    while due.weekday() >= 5:   # Saturday / Sunday are no shipping days: before or after 14:00 → the next working day
        due += timedelta(days=1)
    end_of_day = datetime.combine(due + timedelta(days=1), dtime.min, WAREHOUSE_TZ).astimezone(timezone.utc)
    return due, end_of_day


def _discrepancies(raw: Optional[str]) -> bool:
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return False
    return bool(value)


def _blank() -> dict:
    return {"asn_closed": 0, "asn_with_discrepancy": 0, "boxes_expected": 0, "boxes_received": 0,
            "orders_due": 0, "shipped_same_day": 0, "count_lines": 0, "lines_with_variance": 0,
            "exceptions": 0, "categories": Counter(), "damage": 0, "units": 0}


def _rate(numerator: int, denominator: int, digits: int = 4) -> Optional[float]:
    return round(numerator / denominator, digits) if denominator else None


def _metrics(b: dict) -> dict:
    from ext.monitor import CATEGORY_LABELS
    top = [{"category": k, "label": CATEGORY_LABELS.get(k, k), "count": n}
           for k, n in sorted(b["categories"].items(), key=lambda kv: (-kv[1], kv[0]))[:TOP_CATEGORIES]]
    return {
        "receiving": {"asn_closed": b["asn_closed"], "asn_with_discrepancy": b["asn_with_discrepancy"],
                      "boxes_expected": b["boxes_expected"], "boxes_received": b["boxes_received"],
                      "accuracy": _rate(b["asn_closed"] - b["asn_with_discrepancy"], b["asn_closed"])},
        "outbound": {"orders_due": b["orders_due"], "shipped_same_day": b["shipped_same_day"],
                     "same_day_rate": _rate(b["shipped_same_day"], b["orders_due"])},
        "inventory": {"count_lines": b["count_lines"], "lines_with_variance": b["lines_with_variance"],
                      "accuracy": _rate(b["count_lines"] - b["lines_with_variance"], b["count_lines"])},
        "exceptions": {"opened": b["exceptions"], "by_category": top},
        "damage": {"count": b["damage"], "categories": list(DAMAGE_CATEGORIES), "units_handled": b["units"],
                   "per_10k": round(b["damage"] / b["units"] * 10000, 2) if b["units"] else None},
    }


def daily_kpis(db: Session, tenant: Tenant, day: date, now: Optional[datetime] = None) -> list[dict]:
    """[{day, client, metrics}] for one local day: the all-clients row (client '') first, then each client code."""
    t = tenant.id
    now = main.as_utc(now) if now else datetime.now(timezone.utc)
    start, end = _window(day)
    buckets: dict[str, dict] = {"": _blank()}

    def add(client: Optional[str], key: str, value: int = 1) -> None:
        for code in {"", (client or "").strip()}:
            buckets.setdefault(code, _blank())[key] += value

    # receiving: ASNs finished that day
    asns = [a for a in db.scalars(select(InboundOrder).where(InboundOrder.tenant_id == t, InboundOrder.status.in_(["received", "closed"]),
                                                             InboundOrder.received_at >= start, InboundOrder.received_at < end)).all()
            if _local_day(a.received_at) == day]
    units_in = dict(db.execute(select(InboundLine.inbound_id, func.coalesce(func.sum(InboundLine.received_qty + InboundLine.damaged_qty), 0))
                               .where(InboundLine.inbound_id.in_([a.id for a in asns] or [""])).group_by(InboundLine.inbound_id)).all())
    for a in asns:
        add(a.client_code, "asn_closed")
        if _discrepancies(a.discrepancy_json):
            add(a.client_code, "asn_with_discrepancy")
        add(a.client_code, "boxes_expected", int(a.boxes_expected or 0))
        add(a.client_code, "boxes_received", int(a.boxes_received or 0))
        add(a.client_code, "units", int(units_in.get(a.id) or 0))

    # same-day dispatch: orders due that day (by carrier cutoff, else the 14:00 rule)
    candidates = db.scalars(select(OMSOrder).where(
        OMSOrder.tenant_id == t, OMSOrder.status != "cancelled",
        ((OMSOrder.cutoff_at >= start) & (OMSOrder.cutoff_at < end))
        | (OMSOrder.cutoff_at.is_(None) & (OMSOrder.created_at >= start - timedelta(days=4)) & (OMSOrder.created_at < end)))).all()
    for o in candidates:
        due, deadline = order_deadline(o)
        if due != day:
            continue
        shipped = main.as_utc(o.shipped_at) if o.shipped_at else None
        if shipped is None and deadline > now:
            continue  # still within its deadline: neither on time nor late yet
        add(o.client_code, "orders_due")
        if shipped is not None and shipped <= deadline:
            add(o.client_code, "shipped_same_day")
    # units shipped that day (denominator of the damage rate)
    shipped_orders = [o for o in db.scalars(select(OMSOrder).where(OMSOrder.tenant_id == t, OMSOrder.shipped_at >= start,
                                                                   OMSOrder.shipped_at < end)).all()
                      if _local_day(o.shipped_at) == day]
    units_out = dict(db.execute(select(OMSOrderLine.order_id, func.coalesce(func.sum(OMSOrderLine.quantity), 0))
                                .where(OMSOrderLine.order_id.in_([o.id for o in shipped_orders] or [""])).group_by(OMSOrderLine.order_id)).all())
    for o in shipped_orders:
        add(o.client_code, "units", int(units_out.get(o.id) or 0))

    # inventory accuracy: lines of count tasks closed that day
    tasks = [c.id for c in db.scalars(select(CountTask).where(CountTask.tenant_id == t, CountTask.status == "closed",
                                                              CountTask.closed_at >= start, CountTask.closed_at < end)).all()
             if _local_day(c.closed_at) == day]
    if tasks:
        for line, client in db.execute(select(CountLine, SKU.client_code).join(SKU, SKU.id == CountLine.sku_id)
                                       .where(CountLine.task_id.in_(tasks), CountLine.status.in_(["matched", "posted", "variance"]))).all():
            add(client, "count_lines")
            if line.status in ("posted", "variance"):
                add(client, "lines_with_variance")

    # exceptions opened that day, and the damage ones among them
    for x in db.scalars(select(WmsException).where(WmsException.tenant_id == t, WmsException.created_at >= start,
                                                   WmsException.created_at < end)).all():
        if _local_day(x.created_at) != day:
            continue
        add(x.client_code, "exceptions")
        for code in {"", (x.client_code or "").strip()}:
            buckets[code]["categories"][x.category] += 1
        if x.category in DAMAGE_CATEGORIES:
            add(x.client_code, "damage")

    clients = [""] + sorted(c for c in buckets if c)
    return [{"day": day.isoformat(), "client": c, "metrics": _metrics(buckets[c])} for c in clients]


def push_kpis(db: Session, tenant: Tenant, min_interval: float = KPI_INTERVAL_SECONDS, today: Optional[date] = None) -> dict:
    """Send yesterday's and today's rows that changed since HR last accepted them. Never raises."""
    try:
        url = hr_kpis_url(tenant)
        if not url or not tenant.erp_key_ciphertext:
            return {"skipped": "HR connection not configured"}
        clock = time.monotonic()
        last = _last_run.get(tenant.id)
        if min_interval and last is not None and clock - last < min_interval:
            return {"skipped": "computed recently"}
        _last_run[tenant.id] = clock
        today = today or datetime.now(WAREHOUSE_TZ).date()
        changed = []
        for day in (today - timedelta(days=1), today):
            for row in daily_kpis(db, tenant, day):
                key = (tenant.id, row["day"], row["client"])
                fingerprint = hashlib.sha256(json.dumps(row["metrics"], sort_keys=True).encode()).hexdigest()
                if _sent.get(key) != fingerprint:
                    changed.append((key, fingerprint, row))
        if not changed:
            return {"sent": 0}
        api_key = main.decrypt_key(tenant.erp_key_ciphertext)
        sent = 0
        for i in range(0, len(changed), MAX_ROWS):
            chunk = changed[i:i + MAX_ROWS]
            response = httpx.post(url, json={"warehouse_code": tenant.erp_warehouse_code or "", "rows": [r for _, _, r in chunk]},
                                  headers={"X-API-Key": api_key}, timeout=15)
            if response.status_code >= 300:
                _last_run.pop(tenant.id, None)  # try again next round
                print(f"WMS KPI push rejected by HR ({response.status_code})")
                return {"sent": sent, "error": f"HR rejected KPIs ({response.status_code}): {str(response.text)[:200]}"}
            for key, fingerprint, _ in chunk:
                _sent[key] = fingerprint
            sent += len(chunk)
        return {"sent": sent}
    except Exception as exc:  # an unreachable HR or a bad key must never stop the integration round
        _last_run.pop(getattr(tenant, "id", ""), None)
        try:
            db.rollback()
        except Exception:  # noqa: BLE001 — the session is only read here
            pass
        print(f"WMS KPI push failed: {type(exc).__name__}: {str(exc)[:200]}")
        return {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}
