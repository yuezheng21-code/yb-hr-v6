"""实时作业看板 for this warehouse: every document being worked on, its progress against a time limit,
and how many operators scanned on it in the last 10 minutes (counts only, never names).

Time limits: outbound uses the orders' cut-off times; the other lanes use per-warehouse minutes
(ui-layout key "sla", defaults below) counted from when the work started (arrival, gate-in, task created)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

import main
from main import OMSOrder, Operation, PickAllocation, PickWave, User, db_session, require_roles, utcnow
from ext.models import (HandlingUnit, InboundLine, InboundOrder, PutawayTask, ReturnOrder, TransloadContainer, UiLayout,
                        VasOrder)
from ext.outbound import WAREHOUSE_TZ
from ext.transload import container_stats

router = APIRouter(prefix="/api/v2", tags=["wms live work"])

SLA_DEFAULTS = {"receive": 240, "unload": 180, "transload": 180, "putaway": 120, "pick": 120, "vas": 480, "returns": 1440}
SLA_LABELS = {"receive": "包裹 / 托盘收货", "unload": "整柜卸柜收货", "transload": "快拆卸柜", "putaway": "上架",
              "pick": "波次拣货（无截单时间时）", "vas": "增值服务", "returns": "退件质检"}
ACTIVE_MIN, STALL_MIN = 10, 15
PULSE_SLOTS = 18
PULSE_GROUPS = {"in": "收货", "put": "上架 / 移库", "out": "拣货 / 打包 / 发货", "vas": "增值服务"}


def _group(action: str) -> str:
    """Scans count on the card of their own step: a receipt on an ASN is not putaway work on it."""
    a = action or ""
    if a.startswith("putaway") or a == "transfer":
        return "put"
    if a.startswith(("pick", "pack", "ship")) or a == "transload_load":
        return "out"
    if a.startswith("vas"):
        return "vas"
    return "in"


def sla_minutes(db: Session, tenant_id: str) -> dict[str, int]:
    import json
    row = db.scalar(select(UiLayout).where(UiLayout.tenant_id == tenant_id, UiLayout.key == "sla"))
    saved = json.loads(row.value_json) if row else {}
    return {k: int(saved.get(k, v)) for k, v in SLA_DEFAULTS.items()}


def _aware(dt: Optional[datetime]) -> Optional[datetime]:
    return None if dt is None else (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc))


def card(lane: str, ref: str, title: str, planned, done, unit: str, started, deadline, now, activity: dict, refs: list[str], **extra) -> dict:
    started, deadline = _aware(started), _aware(deadline)
    planned = float(planned or 0) or None
    done = float(done or 0)
    progress = min(1.0, done / planned) if planned else None
    time_used = None
    if deadline and started and deadline > started:
        time_used = min(1.5, (now - started).total_seconds() / (deadline - started).total_seconds())
    ops = set()
    last = None
    for r in refs:
        a = activity.get(r)
        if a:
            ops |= a["ops"]
            last = max(last, a["last"]) if last else a["last"]
    projected = started + (now - started) / progress if started and progress and progress > 0 else None
    if deadline and now > deadline:
        risk = "overdue"
    elif last and (now - last) > timedelta(minutes=STALL_MIN) and done > 0:
        risk = "stalled"
    elif (deadline and projected and projected > deadline) or (time_used is not None and time_used > 0.5 and (progress or 0) < time_used * 0.6):
        risk = "risk"
    else:
        risk = "ok" if done > 0 or ops else "waiting"
    return {"lane": lane, "ref": ref, "title": title, "planned_qty": planned, "done_qty": done, "unit": unit,
            "progress": round(progress, 3) if progress is not None else None, "time_used": round(time_used, 3) if time_used is not None else None,
            "started_at": started.isoformat() if started else None, "due_at": deadline.isoformat() if deadline else None,
            "projected_finish": projected.isoformat() if projected else None,
            "operators": len(ops), "last_scan_at": last.isoformat() if last else None, "risk": risk, **extra}


@router.get("/live-work")
def live_work(user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    t, now = user.tenant_id, utcnow()
    sla = sla_minutes(db, t)
    # scans of the last 12 hours by document: who (counted, not named) and when
    activity: dict[str, dict] = {}
    # 心电图: scans per 10-minute slot over the last 3 hours, per process group
    pulse_start = now - timedelta(minutes=10 * PULSE_SLOTS)
    pulse = {g: [0] * PULSE_SLOTS for g in PULSE_GROUPS}
    for doc, action, who, at in db.execute(select(Operation.doc_ref, Operation.action, func.coalesce(func.nullif(Operation.employee_no, ""), Operation.actor_id),
                                                  Operation.occurred_at).where(Operation.tenant_id == t, Operation.occurred_at >= now - timedelta(hours=12))).all():
        at = _aware(at)
        if at >= pulse_start:
            pulse[_group(action)][min(PULSE_SLOTS - 1, int((at - pulse_start).total_seconds() // 600))] += 1
        a = activity.setdefault(f"{_group(action)}:{doc or ''}", {"ops": set(), "last": at})
        a["last"] = max(a["last"], at)
        if now - at <= timedelta(minutes=ACTIVE_MIN):
            a["ops"].add(who)
    cards = []
    for a in db.scalars(select(InboundOrder).where(InboundOrder.tenant_id == t, InboundOrder.status.in_(["arrived", "receiving"]))).all():
        planned, done = db.execute(select(func.coalesce(func.sum(InboundLine.expected_qty), 0), func.coalesce(func.sum(InboundLine.received_qty), 0))
                                   .where(InboundLine.inbound_id == a.id)).one()
        lane = "unload" if a.inbound_type == "container" else "receive"
        start = _aware(a.arrived_at) or _aware(a.created_at)
        cards.append(card(lane, a.asn_no, f"{a.container_no or a.asn_no}", planned, done, "件", start, start + timedelta(minutes=sla[lane]),
                          now, activity, [f"in:{a.asn_no}", f"in:{a.container_no or ''}"], client=a.client_code, doc_id=a.id, doc_type="inbound"))
    for c in db.scalars(select(TransloadContainer).where(TransloadContainer.tenant_id == t, TransloadContainer.status == "gated_in")).all():
        total = container_stats(db, c)["total"]
        start = _aware(c.gate_in_at) or _aware(c.created_at)
        # transload receipts are pallet scans, not ledger lines: use the pallets received on this container
        hus = db.execute(select(HandlingUnit.received_by, HandlingUnit.received_at).where(HandlingUnit.container_type == "transload",
                                                                                          HandlingUnit.container_id == c.id, HandlingUnit.received_at.is_not(None))).all()
        if hus:
            activity[f"tl:{c.id}"] = {"ops": {who for who, at in hus if now - _aware(at) <= timedelta(minutes=ACTIVE_MIN)},
                                      "last": max(_aware(at) for _, at in hus)}
        cards.append(card("transload", c.container_no, c.container_no, total.get("pallets_forecast"), total.get("received"), "托",
                          start, start + timedelta(minutes=sla["transload"]), now, activity, [f"tl:{c.id}"],
                          client=c.client_code, doc_id=c.id, doc_type="transload"))
    putaway: dict[str, dict] = {}
    for p in db.scalars(select(PutawayTask).where(PutawayTask.tenant_id == t, PutawayTask.status == "open")).all():
        g = putaway.setdefault(p.source_no or "—", {"qty": 0, "done": 0, "start": _aware(p.created_at)})
        g["qty"] += p.quantity or 0
        g["done"] += p.done_qty or 0
        g["start"] = min(g["start"], _aware(p.created_at))
    for ref, g in putaway.items():
        cards.append(card("putaway", ref, ref, g["qty"], g["done"], "件", g["start"], g["start"] + timedelta(minutes=sla["putaway"]),
                          now, activity, [f"put:{ref}"]))
    for w in db.scalars(select(PickWave).where(PickWave.tenant_id == t, PickWave.status.in_(["released", "picking"]))).all():
        planned, done = db.execute(select(func.coalesce(func.sum(PickAllocation.quantity), 0), func.coalesce(func.sum(PickAllocation.picked_qty), 0))
                                   .where(PickAllocation.wave_id == w.id)).one()
        orders = db.scalars(select(OMSOrder).where(OMSOrder.tenant_id == t, OMSOrder.wave_id == w.id)).all()
        cutoffs = [_aware(o.cutoff_at) for o in orders if o.cutoff_at]
        start = _aware(w.created_at)
        cards.append(card("pick", w.wave_no, w.wave_no, planned, done, "件", start, min(cutoffs) if cutoffs else start + timedelta(minutes=sla["pick"]),
                          now, activity, [f"out:{w.wave_no}"] + [f"out:{o.external_ref}" for o in orders], orders=len(orders)))
    # outbound by cut-off: how far today's orders of each cut-off have come (picked → packed → handed over)
    open_status = ["pending", "on_hold", "ready_to_wave", "picking", "picked", "packing", "packed", "short_pick"]
    by_cut: dict[str, dict] = {}
    day_start = datetime.now(WAREHOUSE_TZ).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    for o in db.scalars(select(OMSOrder).where(OMSOrder.tenant_id == t, (OMSOrder.status.in_(open_status)) |
                                               ((OMSOrder.status == "shipped") & (OMSOrder.shipped_at >= day_start)))).all():
        cut = _aware(o.cutoff_at)
        key = cut.astimezone(WAREHOUSE_TZ).strftime("%m-%d %H:%M") if cut else "无截单时间"
        g = by_cut.setdefault(key, {"cut": cut, "orders": 0, "shipped": 0, "stages": {}, "refs": [], "start": None})
        g["orders"] += 1
        g["refs"].append(f"out:{o.external_ref}")
        stage = {"pending": "待审", "on_hold": "暂停", "short_pick": "缺货", "ready_to_wave": "待拣", "picking": "拣货中", "picked": "待打包",
                 "packing": "打包中", "packed": "待交接", "shipped": "已发"}.get(o.status, o.status)
        g["stages"][stage] = g["stages"].get(stage, 0) + 1
        g["shipped"] += 1 if o.status == "shipped" else 0
        created = _aware(o.created_at)
        g["start"] = min(g["start"], created) if g["start"] else created
    for key, g in sorted(by_cut.items(), key=lambda kv: (kv[1]["cut"] is None, kv[1]["cut"] or now)):
        if g["shipped"] == g["orders"] and g["cut"] and g["cut"] < now - timedelta(hours=2):
            continue  # finished cut-offs leave the board after two hours
        blocked = g["stages"].get("暂停", 0) + g["stages"].get("缺货", 0)
        cards.append(card("outbound", key, f"截单 {key}", g["orders"], g["shipped"], "单", g["start"], g["cut"], now, activity, g["refs"],
                          stages=g["stages"], blocked=blocked))
    for v in db.scalars(select(VasOrder).where(VasOrder.tenant_id == t, VasOrder.status.in_(["requested", "in_progress"]))).all():
        start = _aware(v.created_at)
        cards.append(card("vas", v.vas_no, f"增值 {v.vas_no}", None, 0, "", start,
                          start + timedelta(minutes=sla["vas"]), now, activity, [f"vas:{v.vas_no}"]))
    pending_returns = db.scalars(select(ReturnOrder).where(ReturnOrder.tenant_id == t, ReturnOrder.status == "received")).all()
    if pending_returns:
        start = min(_aware(r.received_at) or _aware(r.created_at) for r in pending_returns)
        cards.append(card("returns", "returns", f"待质检退件 {len(pending_returns)} 件", None, 0, "件", start,
                          start + timedelta(minutes=sla["returns"]), now, activity, []))
    active_ops = set()
    for a in activity.values():
        active_ops |= a["ops"]
    scans_hour = db.scalar(select(func.count(Operation.id)).where(Operation.tenant_id == t, Operation.occurred_at >= now - timedelta(hours=1))) or 0
    return {"generated_at": now.isoformat(), "sla": sla, "sla_labels": SLA_LABELS,
            "pulse": [{"group": g, "label": PULSE_GROUPS[g], "points": pts} for g, pts in pulse.items()],
            "kpi": {"active_operators": len(active_ops), "scans_last_hour": scans_hour,
                    "in_progress": sum(1 for c in cards if c["risk"] != "waiting"),
                    "overdue": sum(1 for c in cards if c["risk"] == "overdue"),
                    "risk": sum(1 for c in cards if c["risk"] in ("risk", "stalled"))},
            "cards": cards}
