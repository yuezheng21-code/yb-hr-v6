"""SLA 月报 / Leistungsnachweis per customer warehouse and month.

Built only from data the system already has: crew jobs with a time limit (on-time rate), operation records
with error quantities (error rate), work sessions against clockings (utilization), the problem monitor and
quality events. Measured against the targets written on the work package (SLA annex KUNDE_SLA_ANLAGE):
sla_on_time_target, sla_error_target, min_monthly_volume. The monthly job only reminds operations that
the report can be generated — nothing is ever mailed to a customer without someone clicking 发给甲方.
"""
from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models.clock import ClockEvent
from backend.models.domain import CustomerWarehouseLink, WorkPackage
from backend.models.finance import Customer
from backend.models.mail import OutboundMail
from backend.models.operation import OperationLog, QualityEvent
from backend.models.warehouse import Warehouse
from backend.models.work_job import LiveIssue, WorkJob, WorkSession
from backend.services.live_issues import CATEGORY_LABELS, _clock_utc, _tz
from backend.services.work_jobs import PAUSE_REASONS, deadline, utcnow

# KPI names as the SLA annex (docs/甲方合同附件_SLA与变更单.md § 2.1) calls them
KPI_LABELS = {
    "on_time_rate": ("时效 · 准时完成率", "Termintreue"),
    "error_rate": ("准确率 · 错误率", "Fehlerquote"),
    "volume": ("作业量 · 最低承诺量", "Leistungsmenge / Mindestabnahme"),
    "utilization": ("人员 · 工时利用率", "Auslastung"),
    "issues": ("响应 · 问题监控", "Störungen"),
}
QUALITY_LABELS = {"mispick": "错拣", "damage": "破损", "missing_scan": "漏扫", "label_error": "标签错误",
                  "safety": "安全违规", "complaint": "客户投诉", "praise": "表扬"}
NOTICE_ROLES = ("mgr", "operations_director")
NOTICE_DAY = 2  # business day of the month (Europe/Berlin) from which last month's report is announced


def month_bounds(year: int, month: int) -> tuple[date, date, datetime, datetime]:
    """(first day, last day, UTC start, UTC end-exclusive) of a month in operational time."""
    first = date(year, month, 1)
    last = date(year, month, calendar.monthrange(year, month)[1])
    tz = _tz()
    start = datetime.combine(first, datetime.min.time(), tzinfo=tz).astimezone(timezone.utc).replace(tzinfo=None)
    end = datetime.combine(last + timedelta(days=1), datetime.min.time(), tzinfo=tz).astimezone(timezone.utc).replace(tzinfo=None)
    return first, last, start, end


def period_str(year: int, month: int) -> str:
    return f"{year}-{month:02d}"


def previous_month(today: date) -> tuple[int, int]:
    prev = today.replace(day=1) - timedelta(days=1)
    return prev.year, prev.month


def _client_match(client: Optional[str]):
    """None = everything at the site; '' = jobs without a client; else that client (case-insensitive)."""
    if client is None:
        return lambda value: True
    if client == "":
        return lambda value: not (value or "").strip()
    wanted = client.strip().lower()
    return lambda value: (value or "").strip().lower() == wanted


def _package_for(db: Session, warehouse_code: str, client: Optional[str], first: date, last: date) -> Optional[WorkPackage]:
    rows = db.scalars(select(WorkPackage).where(WorkPackage.warehouse_code == warehouse_code,
                                                WorkPackage.status.in_(("active", "paused", "completed")),
                                                WorkPackage.effective_from <= last)
                      .order_by(WorkPackage.effective_from.desc(), WorkPackage.id.desc())).all()
    rows = [p for p in rows if p.effective_until is None or p.effective_until >= first]
    if not rows:
        return None
    if client:
        wanted = client.strip().lower()
        for p in rows:
            c = db.get(Customer, p.customer_id)
            if c and (wanted in c.name.lower() or c.name.lower() in wanted):
                return p
        return None   # a named client that matches no package: never guess another customer's package
    if len({p.customer_id for p in rows}) > 1:
        return None   # several customers at the site: the whole-site report belongs to nobody — pick a client
    # prefer a package whose targets are filled in, then the newest
    return next((p for p in rows if p.sla_on_time_target is not None or p.sla_error_target is not None), rows[0])


def _customer_for(db: Session, warehouse_code: str, client: Optional[str], package: Optional[WorkPackage]) -> Optional[Customer]:
    if package is not None:
        return db.get(Customer, package.customer_id)
    links = db.scalars(select(CustomerWarehouseLink).where(CustomerWarehouseLink.warehouse_code == warehouse_code)).all()
    customers = [db.get(Customer, l.customer_id) for l in links]
    customers = [c for c in customers if c is not None and c.is_active]
    if client:
        wanted = client.strip().lower()
        for c in customers:
            if wanted in c.name.lower() or c.name.lower() in wanted:
                return c
        for c in db.scalars(select(Customer).where(Customer.is_active.is_(True))).all():
            if wanted in c.name.lower() or c.name.lower() in wanted:
                return c
        return None   # unknown client: no customer rather than an arbitrary one (the report would be mailed to them)
    # whole site: only unambiguous when exactly one customer is linked to the warehouse
    return customers[0] if len(customers) == 1 else None


def _package_dict(p: Optional[WorkPackage]) -> dict:
    if p is None:
        return {"id": None, "package_no": None, "name": None, "sla_on_time_target": None, "sla_error_target": None,
                "min_monthly_volume": None, "min_volume_unit": None, "cancel_notice_days": None, "cancel_fee_pct": None}
    return {"id": p.id, "package_no": p.package_no, "name": p.name, "delivery_model": p.delivery_model,
            "sla_on_time_target": p.sla_on_time_target, "sla_error_target": p.sla_error_target,
            "min_monthly_volume": float(p.min_monthly_volume) if p.min_monthly_volume is not None else None,
            "min_volume_unit": p.min_volume_unit, "cancel_notice_days": p.cancel_notice_days, "cancel_fee_pct": p.cancel_fee_pct}


def _blank() -> dict:
    return {"jobs_done": 0, "on_time": 0, "with_limit": 0, "qty": 0.0, "op_qty": 0.0, "error_qty": 0.0,
            "job_hours": 0.0, "clock_hours": 0.0}


def _finish(v: dict) -> dict:
    out = {k: (round(x, 1) if isinstance(x, float) else x) for k, x in v.items()}
    out["on_time_rate"] = round(v["on_time"] / v["with_limit"], 3) if v["with_limit"] else None
    out["error_rate"] = round(v["error_qty"] / v["op_qty"], 4) if v["op_qty"] else None
    out["utilization"] = round(v["job_hours"] / v["clock_hours"], 3) if v["clock_hours"] else None
    return out


def build(db: Session, year: int, month: int, warehouse_code: str, client: Optional[str] = None) -> dict:
    """The report for one warehouse (and optionally one client) and month. All numbers are team level."""
    code = (warehouse_code or "").strip().upper()
    warehouse = db.scalar(select(Warehouse).where(Warehouse.code == code))
    first, last, start, end = month_bounds(year, month)
    client = client.strip() if isinstance(client, str) and client.strip() else client
    match = _client_match(client)
    package = _package_for(db, code, client or None, first, last)
    customer = _customer_for(db, code, client or None, package)
    tz = _tz()
    local_day = lambda dt: dt.replace(tzinfo=timezone.utc).astimezone(tz).date().isoformat()  # noqa: E731

    total, by_day = _blank(), {}
    day = lambda key: by_day.setdefault(key, _blank())  # noqa: E731

    # jobs finished in the month → on-time rate against the job's time limit (same rule as the live board)
    jobs = [j for j in db.scalars(select(WorkJob).where(WorkJob.warehouse_code == code, WorkJob.status == "done",
                                                        WorkJob.finished_at >= start, WorkJob.finished_at < end)).all()
            if match(j.client)]
    job_ids = {j.id for j in jobs}
    late_jobs = []
    for j in jobs:
        due = deadline(db, j)
        for b in (total, day(local_day(j.finished_at))):
            b["jobs_done"] += 1
            b["qty"] += float(j.done_qty or 0)
            if due:
                b["with_limit"] += 1
                b["on_time"] += 1 if j.finished_at <= due else 0
        if due and j.finished_at > due:
            late_jobs.append({"job_no": j.job_no, "title": j.title, "reference_no": j.reference_no,
                              "late_minutes": round((j.finished_at - due).total_seconds() / 60)})

    # hours worked on jobs of this site / client in the month (sessions clipped to the month)
    sessions = db.execute(select(WorkSession, WorkJob).join(WorkJob, WorkJob.id == WorkSession.job_id)
                          .where(WorkJob.warehouse_code == code, WorkSession.started_at < end,
                                 (WorkSession.ended_at.is_(None)) | (WorkSession.ended_at > start))).all()
    sessions = [(s, j) for s, j in sessions if match(j.client)]
    now = utcnow()
    for s, _j in sessions:
        h = max(0.0, (min(s.ended_at or now, end) - max(s.started_at, start)).total_seconds() / 3600)
        total["job_hours"] += h
        day(local_day(max(s.started_at, start)))["job_hours"] += h

    # clocked hours at the site (in → out pairs; the site's attendance is not split by client)
    events = db.scalars(select(ClockEvent).where(ClockEvent.warehouse_code == code, ClockEvent.work_date >= first - timedelta(days=1),
                                                 ClockEvent.work_date <= last)
                        .order_by(ClockEvent.employee_id, ClockEvent.work_date, ClockEvent.id)).all()
    open_in: dict[int, ClockEvent] = {}
    for e in events:
        if e.clock_type == "in":
            open_in[e.employee_id] = e
        elif e.employee_id in open_in:
            i = open_in.pop(e.employee_id)
            if first <= i.work_date <= last:
                h = max(0.0, (_clock_utc(e) - _clock_utc(i)).total_seconds() / 3600)
                total["clock_hours"] += h
                day(i.work_date.isoformat())["clock_hours"] += h

    # operation records → quantity and error quantity (rejected records never count)
    logs = [l for l in db.scalars(select(OperationLog).where(OperationLog.warehouse_code == code, OperationLog.work_date >= first,
                                                             OperationLog.work_date <= last, OperationLog.status != "rejected")).all()
            if match(l.client)]
    for l in logs:
        for b in (total, day(l.work_date.isoformat())):
            b["op_qty"] += float(l.qty or 0)
            b["error_qty"] += float(l.error_qty or 0)

    # pauses by reason (waiting for goods / truck = the customer's waiting time the annex excludes)
    pauses: dict[str, dict] = {}
    by_emp: dict[int, list] = {}
    for s, _j in sessions:
        by_emp.setdefault(s.employee_id, []).append(s)
    for items in by_emp.values():
        items.sort(key=lambda x: x.started_at)
        for a, b in zip(items, items[1:] + [None]):
            if a.end_kind == "pause" and a.ended_at:
                gap = ((b.started_at if b else min(now, a.ended_at + timedelta(hours=4))) - a.ended_at).total_seconds() / 60
                p = pauses.setdefault(a.pause_reason or "other", {"reason": a.pause_reason or "other",
                                                                   "label": PAUSE_REASONS.get(a.pause_reason or "other", a.pause_reason), "count": 0, "minutes": 0.0})
                p["count"] += 1
                p["minutes"] += max(0.0, min(gap, 240))

    # problem monitor: issues first seen in the month at this site (job issues limited to this client's jobs)
    issues = db.scalars(select(LiveIssue).where(LiveIssue.warehouse_code == code, LiveIssue.first_seen >= start,
                                                LiveIssue.first_seen < end)).all()
    if client is not None:
        issues = [i for i in issues if i.job_id is None or i.job_id in job_ids]
    by_category: dict[str, int] = {}
    for i in issues:
        by_category[i.category] = by_category.get(i.category, 0) + 1

    # quality events (错拣 / 破损 / 投诉 …) and their deductions
    events_q = [q for q in db.scalars(select(QualityEvent).where(QualityEvent.warehouse_code == code, QualityEvent.event_date >= first,
                                                                 QualityEvent.event_date <= last)).all()
                if match(q.client) and q.severity != "positive"]
    q_by_type: dict[str, int] = {}
    for q in events_q:
        q_by_type[q.event_type] = q_by_type.get(q.event_type, 0) + 1

    kpis = _finish(total)
    kpis["issues"] = {"total": len(issues),
                      "by_category": [{"category": k, "label": CATEGORY_LABELS.get(k, k), "count": n} for k, n in sorted(by_category.items())]}
    kpis["quality_events"] = {"count": len(events_q), "deductions": round(sum(float(q.deduction or 0) for q in events_q), 2),
                              "by_type": [{"type": k, "label": QUALITY_LABELS.get(k, k), "count": n} for k, n in sorted(q_by_type.items())]}
    kpis["pauses"] = sorted(({**p, "minutes": round(p["minutes"])} for p in pauses.values()), key=lambda p: -p["minutes"])
    kpis["late_jobs"] = sorted(late_jobs, key=lambda x: -x["late_minutes"])[:20]

    pkg = _package_dict(package)
    verdict = _verdict(kpis, pkg)
    has_data = bool(jobs or logs)
    if not has_data:  # nothing happened (or nothing was recorded): no verdict, the page says to fill in the data first
        for v in verdict:
            v["state"] = "none"
    kpis["on_time_state"] = next((v["state"] for v in verdict if v["kpi"] == "on_time_rate"), "none")
    kpis["error_state"] = next((v["state"] for v in verdict if v["kpi"] == "error_rate"), "none")
    kpis["volume_state"] = next((v["state"] for v in verdict if v["kpi"] == "volume"), "none")
    unmet = [v for v in verdict if v["state"] == "bad"]
    days = [{"day": k, **_finish(v)} for k, v in sorted(by_day.items())]
    return {
        "period": period_str(year, month), "year": year, "month": month, "date_from": first.isoformat(), "date_to": last.isoformat(),
        "warehouse": {"code": code, "name": warehouse.name if warehouse else code, "address": warehouse.address if warehouse else None},
        "client": client, "client_label": client if client else ("（未标客户）" if client == "" else None),
        "customer": {"id": customer.id, "name": customer.name, "email": customer.email, "contact": customer.contact} if customer else None,
        "package": pkg, "kpis": kpis, "days": days, "verdict": verdict,
        "met": not unmet if any(v["state"] in ("ok", "bad") for v in verdict) else None, "unmet_count": len(unmet),
        "has_data": has_data, "generated_at": datetime.utcnow().isoformat(timespec="seconds") + "Z",
    }


def _verdict(kpis: dict, pkg: dict) -> list[dict]:
    """One line per KPI: actual, target, state ok / bad / none (no target or no data)."""
    out = []
    t = pkg.get("sla_on_time_target")
    a = kpis.get("on_time_rate")
    state = "none" if t is None or a is None else ("ok" if a >= t else "bad")
    out.append({"kpi": "on_time_rate", "label": KPI_LABELS["on_time_rate"][0], "label_de": KPI_LABELS["on_time_rate"][1],
                "actual": a, "target": t, "state": state, "unit": "pct",
                "text": _pct(a) + (f" / 目标 {_pct(t)}" if t is not None else " / 未设目标") + (f"（{kpis['with_limit']} 个有时限任务）" if kpis.get("with_limit") else "（没有带时限的任务）")})
    t = pkg.get("sla_error_target")
    a = kpis.get("error_rate")
    state = "none" if t is None or a is None else ("ok" if a <= t else "bad")
    out.append({"kpi": "error_rate", "label": KPI_LABELS["error_rate"][0], "label_de": KPI_LABELS["error_rate"][1],
                "actual": a, "target": t, "state": state, "unit": "pct",
                "text": _pct(a, 2) + (f" / 目标 ≤ {_pct(t, 2)}" if t is not None else " / 未设目标") + f"（{_num(kpis.get('error_qty'))} 错 / {_num(kpis.get('op_qty'))} 作业量）"})
    t = pkg.get("min_monthly_volume")
    a = kpis.get("qty") or 0.0
    state = "none" if not t else ("ok" if a >= t else "bad")
    unit = pkg.get("min_volume_unit") or ""
    out.append({"kpi": "volume", "label": KPI_LABELS["volume"][0], "label_de": KPI_LABELS["volume"][1],
                "actual": a, "target": t, "state": state, "unit": unit,
                "text": f"{_num(a)} {unit}".strip() + (f" / 最低承诺 {_num(t)} {unit}".rstrip() if t else " / 未设最低承诺量")})
    a = kpis.get("utilization")
    out.append({"kpi": "utilization", "label": KPI_LABELS["utilization"][0], "label_de": KPI_LABELS["utilization"][1],
                "actual": a, "target": None, "state": "none", "unit": "pct",
                "text": f"作业 {_num(kpis.get('job_hours'))} h / 打卡 {_num(kpis.get('clock_hours'))} h = {_pct(a)}（仅参考，不是 SLA 指标）"})
    n = kpis.get("issues", {}).get("total", 0)
    out.append({"kpi": "issues", "label": KPI_LABELS["issues"][0], "label_de": KPI_LABELS["issues"][1],
                "actual": n, "target": None, "state": "none", "unit": "count",
                "text": f"{n} 个问题（问题监控），质量事件 {kpis.get('quality_events', {}).get('count', 0)} 件，扣款 {_num(kpis.get('quality_events', {}).get('deductions'))} €"})
    return out


def _pct(v: Optional[float], digits: int = 1) -> str:
    return "—" if v is None else f"{v * 100:.{digits}f} %".replace(".", ",")


def _num(v: Optional[float], digits: int = 1) -> str:
    if v is None:
        return "—"
    s = f"{float(v):,.{digits}f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return s[:-2] if s.endswith(",0") else s


# ── overview: one row per warehouse (and per client where jobs carry a client) ────────────────────────────
def overview(db: Session, year: int, month: int, codes: Optional[set[str]] = None) -> dict:
    first, last, start, end = month_bounds(year, month)
    warehouses = db.scalars(select(Warehouse).where(Warehouse.status == "active").order_by(Warehouse.code)).all()
    rows = []
    for w in warehouses:
        if codes is not None and w.code not in codes:
            continue
        clients = {(c or "").strip() for c in db.scalars(select(WorkJob.client).distinct().where(
            WorkJob.warehouse_code == w.code, WorkJob.status == "done", WorkJob.finished_at >= start, WorkJob.finished_at < end)).all()}
        named = sorted(c for c in clients if c)
        if not named:
            variants: list[Optional[str]] = [None]
        else:
            variants = list(named) + ([""] if "" in clients else [])
        for client in variants:
            r = build(db, year, month, w.code, client)
            rows.append(_summary(db, r))
    unmet = sum(1 for r in rows if r["met"] is False)
    return {"period": period_str(year, month), "year": year, "month": month, "rows": rows,
            "warehouses": len({r["warehouse_code"] for r in rows}), "unmet": unmet,
            "sent": sum(1 for r in rows if r["sent"]), "with_data": sum(1 for r in rows if r["has_data"])}


def _summary(db: Session, r: dict) -> dict:
    k = r["kpis"]
    return {"warehouse_code": r["warehouse"]["code"], "warehouse_name": r["warehouse"]["name"], "client": r["client"],
            "client_label": r["client_label"], "customer": r["customer"], "package": r["package"],
            "jobs_done": k["jobs_done"], "with_limit": k["with_limit"], "on_time_rate": k["on_time_rate"], "on_time_state": k["on_time_state"],
            "error_rate": k["error_rate"], "error_state": k["error_state"], "qty": k["qty"], "op_qty": k["op_qty"], "error_qty": k["error_qty"],
            "job_hours": k["job_hours"], "clock_hours": k["clock_hours"], "utilization": k["utilization"],
            "issues": k["issues"]["total"], "quality_events": k["quality_events"]["count"],
            "met": r["met"], "unmet_count": r["unmet_count"], "has_data": r["has_data"],
            "sent": sent_mail(db, r) is not None}


def mail_subject(report: dict) -> str:
    who = report["customer"]["name"] if report.get("customer") else (report.get("client_label") or "")
    return f"SLA-Report {report['period']} · {report['warehouse']['code']} {report['warehouse']['name']}" + (f" · {who}" if who else "")


def sent_mail(db: Session, report: dict) -> Optional[OutboundMail]:
    """The outbox record that sent this report (period · warehouse · customer) to its customer, if any (status sent only).
    Matched on the customer the mail was recorded against, never on the client name alone — a report without a resolved
    customer was never sent to anybody, and another customer's mail at the same site must not light up the flag."""
    if not report.get("customer"):
        return None
    return db.scalar(select(OutboundMail)
                     .where(OutboundMail.related_type == "customer", OutboundMail.related_id == report["customer"]["id"],
                            OutboundMail.status == "sent",
                            OutboundMail.subject.like(f"SLA-Report {report['period']} · {report['warehouse']['code']} %"))  # "· W1 Essen": W1 never matches W10
                     .order_by(OutboundMail.created_at.desc(), OutboundMail.id.desc()).limit(1))


# ── renderings ──────────────────────────────────────────────────────────────────────────────────────────
def _state_word(state: str) -> str:
    return {"ok": "达标", "bad": "未达标", "none": "—"}.get(state, "—")


def to_markdown(report: dict) -> str:
    r, k = report, report["kpis"]
    who = r["customer"]["name"] if r.get("customer") else (r.get("client_label") or "—")
    lines = [f"# SLA-Report / Leistungsnachweis {r['period']}", "",
             f"- 仓库 / Standort: {r['warehouse']['code']} {r['warehouse']['name']}",
             f"- 甲方 / Auftraggeber: {who}",
             f"- 期间 / Zeitraum: {r['date_from']} – {r['date_to']}",
             f"- 工作包 / Leistungspaket: {r['package']['package_no'] or '—'} {r['package']['name'] or ''}".rstrip(),
             f"- 结论 / Ergebnis: {'全部达标' if r['met'] else ('有 %d 项未达标' % r['unmet_count'] if r['met'] is False else '未设目标（工作包上填 SLA 目标后自动比对）')}", "",
             "## 指标 / Kennzahlen", "", "| 指标 | 实际 | 目标 | 结果 |", "|---|---|---|---|"]
    for v in r["verdict"]:
        actual = _pct(v["actual"]) if v["unit"] == "pct" else (_num(v["actual"]) + (" " + v["unit"] if v["unit"] not in ("count", "") else ""))
        target = ("—" if v["target"] is None else (_pct(v["target"]) if v["unit"] == "pct" else _num(v["target"]) + (" " + v["unit"] if v["unit"] not in ("count", "") else "")))
        lines.append(f"| {v['label']} ({v['label_de']}) | {actual} | {target} | {_state_word(v['state'])} |")
    lines += ["", f"完成任务 {k['jobs_done']}（有时限 {k['with_limit']}，准时 {k['on_time']}）· 完成量 {_num(k['qty'])} · 作业记录量 {_num(k['op_qty'])}（错 {_num(k['error_qty'])}）· "
              f"作业工时 {_num(k['job_hours'])} h · 打卡工时 {_num(k['clock_hours'])} h", ""]
    if k["pauses"]:
        lines += ["## 等待 / 暂停（排除事项依据）", ""] + [f"- {p['label']}：{p['count']} 次，{p['minutes']} 分钟" for p in k["pauses"]] + [""]
    if k["issues"]["by_category"]:
        lines += ["## 问题监控", ""] + [f"- {c['label']}：{c['count']}" for c in k["issues"]["by_category"]] + [""]
    if k["quality_events"]["by_type"]:
        lines += ["## 质量事件", ""] + [f"- {c['label']}：{c['count']}" for c in k["quality_events"]["by_type"]] + [f"- 扣款合计：{_num(k['quality_events']['deductions'])} €", ""]
    if k["late_jobs"]:
        lines += ["## 超时任务", ""] + [f"- {j['job_no']} {j['title']}{(' · ' + j['reference_no']) if j.get('reference_no') else ''}：超时 {j['late_minutes']} 分钟" for j in k["late_jobs"]] + [""]
    lines += ["## 每日 / Tageswerte", "", "| 日期 | 完成任务 | 准时率 | 完成量 | 作业量 | 错误 | 作业工时 | 打卡工时 |", "|---|---|---|---|---|---|---|---|"]
    for d in r["days"]:
        lines.append(f"| {d['day']} | {d['jobs_done']} | {_pct(d['on_time_rate'])} | {_num(d['qty'])} | {_num(d['op_qty'])} | {_num(d['error_qty'])} | {_num(d['job_hours'])} | {_num(d['clock_hours'])} |")
    lines += ["", f"_Automatisch erstellt am {r['generated_at'][:10]} aus Auftrags-, Leistungs- und Zeitdaten des Systems. "
              "Einwände bitte innerhalb von 10 Tagen; danach gilt der Nachweis als anerkannt (SLA-Anlage)._", ""]
    return "\n".join(lines)


def to_pdf(report: dict, company: Optional[dict] = None) -> bytes:
    """A4 PDF in the finance document style: head with customer address, KPI table, daily table, footer."""
    from backend.services import settings_store
    from backend.services.finance_pdf import DocBuilder, P, de_date
    r, k = report, report["kpis"]
    company = company or settings_store.get_all()
    who = r["customer"]["name"] if r.get("customer") else (r.get("client_label") or "")
    d = DocBuilder(company, f"SLA-Report / Leistungsnachweis {r['period']}")
    address = (r["customer"]["name"] if r.get("customer") else who) or "—"
    d.head([address], [("Standort / 仓库", f"{r['warehouse']['code']} {r['warehouse']['name']}"),
                       ("Zeitraum / 期间", f"{de_date(r['date_from'])} – {de_date(r['date_to'])}"),
                       ("Leistungspaket", r["package"]["package_no"] or ""),
                       ("Erstellt am", de_date(r["generated_at"][:10])),
                       ("Ergebnis / 结论", "alle Ziele erreicht · 全部达标" if r["met"] else (f"{r['unmet_count']} Ziel(e) verfehlt · 未达标" if r["met"] is False else "ohne Zielwerte · 未设目标"))])
    d.para("Kennzahlen des Monats gegen die Zielwerte der SLA-Anlage. 本月各项指标与 SLA 附件目标的对比。", "base", 3)
    rows = []
    for v in r["verdict"]:
        actual = _pct(v["actual"]) if v["unit"] == "pct" else (_num(v["actual"]) + (" " + v["unit"] if v["unit"] not in ("count", "") else ""))
        target = ("—" if v["target"] is None else (_pct(v["target"]) if v["unit"] == "pct" else _num(v["target"]) + (" " + v["unit"] if v["unit"] not in ("count", "") else "")))
        rows.append([f"{v['label_de']}\n{v['label']}", actual, target, {"ok": "erreicht · 达标", "bad": "verfehlt · 未达标"}.get(v["state"], "—")])
    d.table(["Kennzahl / 指标", "Ist / 实际", "Ziel / 目标", "Ergebnis / 结果"], rows, [70, 35, 35, 40], right_cols=(1, 2))
    d.kv([("Aufträge / 完成任务", f"{k['jobs_done']} (mit Frist {k['with_limit']}, pünktlich {k['on_time']})"),
          ("Menge / 完成量", _num(k["qty"])), ("Leistungsmenge / 作业量", f"{_num(k['op_qty'])} (Fehler {_num(k['error_qty'])})"),
          ("Stunden / 工时", f"Auftrag {_num(k['job_hours'])} h · Anwesenheit {_num(k['clock_hours'])} h"),
          ("Wartezeiten / 等待", ", ".join(f"{p['label']} {p['minutes']} min" for p in k["pauses"]) or "—"),
          ("Störungen / 问题", ", ".join(f"{c['label']} {c['count']}" for c in k["issues"]["by_category"]) or "—"),
          ("Qualitätsereignisse / 质量事件", ", ".join(f"{c['label']} {c['count']}" for c in k["quality_events"]["by_type"]) or "—")])
    if k["late_jobs"]:
        d.para("Verspätete Aufträge / 超时任务", "h", 1)
        d.table(["Auftrag", "Bezeichnung", "Referenz", "Verspätung (min)"],
                [[j["job_no"], j["title"], j.get("reference_no") or "", str(j["late_minutes"])] for j in k["late_jobs"]], [35, 70, 45, 30], right_cols=(3,))
    d.para("Tageswerte / 每日", "h", 1)
    d.table(["Tag", "Aufträge", "pünktlich", "Menge", "Leistung", "Fehler", "Std. Auftrag", "Std. Anwes."],
            [[de_date(x["day"]), str(x["jobs_done"]), _pct(x["on_time_rate"]), _num(x["qty"]), _num(x["op_qty"]), _num(x["error_qty"]),
              _num(x["job_hours"]), _num(x["clock_hours"])] for x in r["days"]] or [["—", "", "", "", "", "", "", ""]],
            [24, 20, 22, 22, 22, 18, 26, 26], right_cols=(1, 2, 3, 4, 5, 6, 7))
    d.para(f"Automatisch erstellt am {de_date(r['generated_at'][:10])} aus den Auftrags-, Leistungs- und Zeitdaten des Systems "
           f"({company.get('company_name') or ''}). Einwände bitte innerhalb von 10 Tagen nach Zugang; danach gilt der Nachweis als anerkannt (SLA-Anlage, Ziff. 2.1).", "small")
    d.story.append(P("自动生成，数据来自系统的派工、作业记录与打卡；甲方 10 天内无异议视为认可。", "small"))
    return d.build()


# ── monthly reminder (never mails the customer) ──────────────────────────────────────────────────────────
def monthly_notice(db: Session, today: Optional[date] = None) -> int:
    """Hourly job: from the 2nd of each month tell operations that last month's SLA reports can be generated.
    One message per role and period; off when the setting sla_report_auto is false."""
    from backend.models.message import SystemMessage
    from backend.services import settings_store
    from backend.services.access import business_date
    if not settings_store.get("sla_report_auto"):
        return 0
    today = today or business_date()
    if today.day < NOTICE_DAY:
        return 0
    year, month = previous_month(today)
    period = period_str(year, month)
    subject = f"上月 SLA 月报已可生成：{period}"
    roles = [role for role in NOTICE_ROLES
             if not db.scalar(select(SystemMessage.id).where(SystemMessage.subject == subject, SystemMessage.recipient_role == role).limit(1))]
    if not roles:
        return 0
    ov = overview(db, year, month)
    body = (f"上月 SLA 月报已可生成：{ov['warehouses']} 个仓库，{ov['unmet']} 个未达标 → 运营 › SLA 月报。\n"
            f"怎么做：打开「SLA 月报」，选 {period}，逐个仓库核对未达标项（准时率、错误率、最低承诺量），确认无误后点「发给甲方」。"
            "系统不会自动发给客户。")
    for role in roles:
        db.add(SystemMessage(sender="system", sender_display="SLA 月报", recipient_role=role, subject=subject[:200], body=body,
                             msg_type="task", priority="high" if ov["unmet"] else "normal"))
    db.commit()
    return len(roles)
