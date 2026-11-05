"""SLA 月报 / Leistungsnachweis per customer warehouse and month.

Built only from data the system already has: crew jobs with a time limit (on-time rate), operation records
with error quantities (error rate), work sessions against clockings (utilization), the problem monitor and
quality events. Measured against the targets written on the work package (SLA annex KUNDE_SLA_ANLAGE):
sla_on_time_target, sla_error_target, min_monthly_volume. The monthly job only reminds operations that
the report can be generated — nothing is ever mailed to a customer without someone clicking 发给甲方.

Warehouse-side KPIs (receiving accuracy, same-day dispatch, inventory accuracy, damage per 10 000 units) come
from the daily rows the paired WMS pushes (WmsKpiDaily, POST /api/v1/ext/kpis); the month is aggregated by
summing numerators and denominators, never by averaging daily rates, and compared with sla_targets_json.

Minimum volume (Mindestabnahme): when the month's volume in the package unit stays below min_monthly_volume the
report shows the shortfall × the package's customer rate (Mindermengenausgleich). Finance can turn it into an
invoice draft; nothing is charged automatically. Cancellation terms are shown as contract facts only.
"""
from __future__ import annotations

import calendar
import json
from decimal import ROUND_HALF_UP, Decimal
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from backend.models.clock import ClockEvent
from backend.models.domain import CustomerContract, CustomerWarehouseLink, WorkPackage, WorkPackageRate
from backend.models.finance import Customer, Invoice
from backend.models.wms_kpi import WmsKpiDaily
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

# warehouse-side KPIs from the paired WMS (annex § 2.1): key, label, German label, how the target compares
WMS_KPIS = (
    ("receiving_accuracy", "收货 · 收货准确率", "Wareneingang-Genauigkeit", ">="),
    ("same_day_rate", "发货 · 当日发出率", "Versand am selben Tag", ">="),
    ("inventory_accuracy", "盘点 · 账实相符率", "Bestandsgenauigkeit", ">="),
    ("damage_per_10k", "货损 · 每万件损坏", "Schadensquote je 10.000", "<="),
)
WMS_NONE_TEXT = "本仓未对接 WMS 或本月没有 WMS 数据"
# package units: hours are measured as job hours, every other unit as the finished quantity
_UNIT_ALIASES = {
    "h": {"h", "std", "std.", "stunde", "stunden", "hour", "hours", "hr", "hrs", "小时", "工时"},
    "container": {"container", "containers", "ctr", "cntr", "柜", "个柜"},
    "carton": {"箱", "karton", "kartons", "carton", "cartons", "box", "boxes", "ktn"},
    "piece": {"件", "stk", "stk.", "stück", "pcs", "pc", "piece", "pieces", "unit", "units", "einheit"},
    "pallet": {"托", "托盘", "palette", "paletten", "pallet", "pallets", "plt"},
    "order": {"单", "订单", "auftrag", "aufträge", "order", "orders"},
}
SHORTFALL_SOURCE = "sla_shortfall"   # invoice line source of a Mindermengenausgleich draft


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


def names_customer(client: Optional[str], name: Optional[str]) -> bool:
    """A job's client label names this customer (the report's name rule): case-insensitive, one contains the other;
    an empty label or name never matches."""
    hint, n = (client or "").strip().lower(), (name or "").strip().lower()
    return bool(hint and n) and (hint in n or n in hint)


COUNTED_STATUSES = ("active", "paused", "completed")   # a package the SLA month counts (never draft / cancelled)


def package_counts_on(p: Optional[WorkPackage], day: date) -> bool:
    """A job on day `day` linked to package p counts for p's SLA month: p is active / paused / completed and valid that day."""
    return (p is not None and p.status in COUNTED_STATUSES and p.effective_from <= day
            and (p.effective_until is None or p.effective_until >= day))


def job_day(job: WorkJob) -> date:
    """The job's day in operational time: when it finished (the SLA month counts it then), else started / created."""
    at = job.finished_at or job.started_at or job.created_at
    return at.replace(tzinfo=timezone.utc).astimezone(_tz()).date()


def _site_packages(db: Session, warehouse_code: str, first: date, last: date) -> list[WorkPackage]:
    """The work packages of a site valid in [first, last] (active / paused / completed), newest first."""
    rows = db.scalars(select(WorkPackage).where(WorkPackage.warehouse_code == warehouse_code,
                                                WorkPackage.status.in_(COUNTED_STATUSES),
                                                WorkPackage.effective_from <= last)
                      .order_by(WorkPackage.effective_from.desc(), WorkPackage.id.desc())).all()
    return [p for p in rows if p.effective_until is None or p.effective_until >= first]


def _package_for(db: Session, warehouse_code: str, client: Optional[str], first: date, last: date) -> Optional[WorkPackage]:
    rows = _site_packages(db, warehouse_code, first, last)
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


def sla_targets(p: Optional[WorkPackage]) -> dict:
    """The WMS-side targets stored on the package (unknown keys and non-numbers dropped)."""
    try:
        raw = json.loads(p.sla_targets_json or "{}") if p is not None else {}
    except (TypeError, ValueError):
        raw = {}
    raw = raw if isinstance(raw, dict) else {}
    # rounded on read: the form sends 99.9 / 100 = 0.9990000000000001, which must not judge 99.9 % actual as 未达标
    return {k: round(float(raw[k]), 6) for k, *_ in WMS_KPIS if isinstance(raw.get(k), (int, float)) and not isinstance(raw.get(k), bool)}


def _package_dict(p: Optional[WorkPackage]) -> dict:
    if p is None:
        return {"id": None, "package_no": None, "name": None, "sla_on_time_target": None, "sla_error_target": None,
                "min_monthly_volume": None, "min_volume_unit": None, "cancel_notice_days": None, "cancel_fee_pct": None,
                "sla_targets": {}}
    return {"id": p.id, "package_no": p.package_no, "name": p.name, "delivery_model": p.delivery_model,
            "sla_on_time_target": p.sla_on_time_target, "sla_error_target": p.sla_error_target,
            "min_monthly_volume": float(p.min_monthly_volume) if p.min_monthly_volume is not None else None,
            "min_volume_unit": p.min_volume_unit, "cancel_notice_days": p.cancel_notice_days, "cancel_fee_pct": p.cancel_fee_pct,
            "sla_targets": sla_targets(p), "effective_from": p.effective_from.isoformat() if p.effective_from else None,
            "effective_until": p.effective_until.isoformat() if p.effective_until else None}


# ── WMS KPIs: monthly totals from the daily rows (numerators and denominators summed, never rates averaged) ──
def _int(value) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value or value < 0:
        return 0
    return int(min(value, 1e9))


def _ratio(numerator: int, denominator: int, digits: int = 4) -> Optional[float]:
    return round(numerator / denominator, digits) if denominator else None


def wms_section(db: Session, code: str, client: Optional[str], first: date, last: date, targets: dict) -> dict:
    """client None = the all-clients row (''); a named client = the WMS row with that client code (case-insensitive);
    '' (jobs without client) has no WMS counterpart."""
    rows = []
    if client != "":
        stmt = select(WmsKpiDaily).where(WmsKpiDaily.warehouse_code == code, WmsKpiDaily.day >= first, WmsKpiDaily.day <= last)
        stmt = stmt.where(WmsKpiDaily.client == "") if client is None else stmt.where(func.lower(WmsKpiDaily.client) == client.strip().lower())
        rows = db.scalars(stmt.order_by(WmsKpiDaily.day)).all()
    if not rows:
        return {"has_data": False, "text": WMS_NONE_TEXT, "kpis": [], "days": [], "totals": {}, "exceptions": {"opened": 0, "by_category": []},
                "damage_categories": [], "days_count": 0}
    t = dict.fromkeys(("asn_closed", "asn_with_discrepancy", "boxes_expected", "boxes_received", "orders_due", "shipped_same_day",
                       "count_lines", "lines_with_variance", "exceptions", "damage", "units"), 0)
    cats: dict[str, int] = {}
    labels: dict[str, str] = {}
    damage_categories: set[str] = set()
    days = []
    for r in rows:
        try:
            m = json.loads(r.metrics_json or "{}")
        except (TypeError, ValueError):
            m = {}
        m = m if isinstance(m, dict) else {}
        rec, out, inv, exc, dmg =((m.get(k) if isinstance(m.get(k), dict) else {}) for k in ("receiving", "outbound", "inventory", "exceptions", "damage"))
        d = {"asn_closed": _int(rec.get("asn_closed")), "boxes_expected": _int(rec.get("boxes_expected")), "boxes_received": _int(rec.get("boxes_received")),
             "orders_due": _int(out.get("orders_due")), "count_lines": _int(inv.get("count_lines")),
             "exceptions": _int(exc.get("opened")), "damage": _int(dmg.get("count")), "units": _int(dmg.get("units_handled"))}
        d["asn_with_discrepancy"] = min(_int(rec.get("asn_with_discrepancy")), d["asn_closed"])
        d["shipped_same_day"] = min(_int(out.get("shipped_same_day")), d["orders_due"])
        d["lines_with_variance"] = min(_int(inv.get("lines_with_variance")), d["count_lines"])
        for k, v in d.items():
            t[k] += v
        for c in exc.get("by_category") or []:
            if isinstance(c, dict) and isinstance(c.get("category"), str):
                cats[c["category"]] = cats.get(c["category"], 0) + _int(c.get("count"))
                labels[c["category"]] = str(c.get("label") or c["category"])[:60]
        damage_categories.update(x for x in (dmg.get("categories") or []) if isinstance(x, str))
        days.append({"day": r.day.isoformat(),
                     "receiving_accuracy": _ratio(d["asn_closed"] - d["asn_with_discrepancy"], d["asn_closed"]),
                     "same_day_rate": _ratio(d["shipped_same_day"], d["orders_due"]),
                     "inventory_accuracy": _ratio(d["count_lines"] - d["lines_with_variance"], d["count_lines"]),
                     "asn_closed": d["asn_closed"], "orders_due": d["orders_due"], "count_lines": d["count_lines"],
                     "exceptions": d["exceptions"], "damage": d["damage"]})
    actual = {"receiving_accuracy": _ratio(t["asn_closed"] - t["asn_with_discrepancy"], t["asn_closed"]),
              "same_day_rate": _ratio(t["shipped_same_day"], t["orders_due"]),
              "inventory_accuracy": _ratio(t["count_lines"] - t["lines_with_variance"], t["count_lines"]),
              "damage_per_10k": round(t["damage"] / t["units"] * 10000, 2) if t["units"] else None}
    basis = {"receiving_accuracy": f"{t['asn_closed'] - t['asn_with_discrepancy']} / {t['asn_closed']} 张入库单无差异",
             "same_day_rate": f"{t['shipped_same_day']} / {t['orders_due']} 单按截单时间当日发出",
             "inventory_accuracy": f"{t['count_lines'] - t['lines_with_variance']} / {t['count_lines']} 个盘点行账实相符",
             "damage_per_10k": f"{t['damage']} 次货损异常 / {_num(t['units'])} 件"}
    kpis = []
    for key, label, label_de, cmp in WMS_KPIS:
        a, target = actual[key], targets.get(key)
        # exactly at target is met (1e-9 absorbs float noise in the stored target)
        state = "none" if a is None or target is None else ("ok" if (a >= target - 1e-9 if cmp == ">=" else a <= target + 1e-9) else "bad")
        if key == "damage_per_10k":
            shown = "—" if a is None else f"{_num(a, 2)} / 万件"
            goal = f" / 目标 ≤ {_num(target, 2)} / 万件" if target is not None else " / 未设目标"
        else:
            shown, goal = _pct(a), (f" / 目标 ≥ {_pct(target)}" if target is not None else " / 未设目标")
        kpis.append({"kpi": f"wms_{key}", "key": key, "label": label, "label_de": label_de, "actual": a, "target": target, "state": state,
                     "unit": "/万件" if key == "damage_per_10k" else "pct", "basis": basis[key],
                     "text": shown + goal + f"（{basis[key]}）"})
    top = sorted(cats.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
    return {"has_data": True, "text": f"WMS 已推送 {len(rows)} 天的数据（{rows[0].day.isoformat()} – {rows[-1].day.isoformat()}）",
            "kpis": kpis, "days": days, "totals": t, "days_count": len(rows),
            "exceptions": {"opened": t["exceptions"], "by_category": [{"category": k, "label": labels.get(k, k), "count": n} for k, n in top]},
            "damage_categories": sorted(damage_categories)}


# ── minimum volume shortfall (Mindermengenausgleich) ─────────────────────────────────────────────────
def unit_key(unit: Optional[str]) -> str:
    s = (unit or "").strip().lower()
    return next((k for k, names in _UNIT_ALIASES.items() if s in names), s)


def _report_volume(kpis: dict, unit: Optional[str]) -> dict:
    """Display only, when there is no minimum to judge: the report's own figures (client filter, every unit)."""
    if unit_key(unit) == "h":
        return {"actual": round(float(kpis.get("job_hours") or 0), 2), "basis": "hours", "label": "作业工时（现场派工任务的工作时段）", "problem": None}
    if kpis.get("jobs_done"):
        return {"actual": float(kpis.get("qty") or 0), "basis": "qty", "label": "任务完成量", "problem": None}
    return {"actual": float(kpis.get("op_qty") or 0), "basis": "op_qty", "label": "作业记录量", "problem": None}


def _job_list(jobs: list, limit: int = 5, units: bool = True) -> str:
    text = "、".join(f"{j.job_no}（{(j.unit or '').strip() or '没填单位'}）" if units else j.job_no for j in jobs[:limit])
    return text + (f" 等 {len(jobs)} 个" if len(jobs) > limit else "")


UNLINKED_JOBS_SHOWN = 50   # rows of unlinked_jobs in the report (unlinked_total says how many there are)


# why a job's work cannot be attributed (see _attribution), as the SLA page lists it next to the job
BLOCK_REASONS = {"ambiguous": "当天有不止一个可能所属的工作包", "nopkg": "当天没有有效的工作包", "mislinked": "挂的工作包当天不生效"}


def _job_refs(db: Session, jobs: list, reasons: Optional[dict] = None) -> list[dict]:
    """The jobs without a usable package that block the volume (the first UNLINKED_JOBS_SHOWN), for the SLA page to link
    them in 现场派工 (更正 → 工作包); reasons = {job id: ambiguous | nopkg | mislinked} (reason / reason_text)."""
    tz, out, reasons = _tz(), [], reasons or {}
    for j in jobs[:UNLINKED_JOBS_SHOWN]:
        at = j.finished_at or j.started_at or j.created_at
        p = db.get(WorkPackage, j.work_package_id) if j.work_package_id else None
        out.append({"id": j.id, "job_no": j.job_no, "title": j.title, "warehouse_code": j.warehouse_code, "source": j.source,
                    "day": at.replace(tzinfo=timezone.utc).astimezone(tz).date().isoformat() if at else None,
                    "planned_qty": float(j.planned_qty) if j.planned_qty is not None else None, "done_qty": float(j.done_qty or 0),
                    "unit": j.unit or "", "work_package_id": j.work_package_id, "package_no": p.package_no if p else None,
                    "client": j.client, "reason": reasons.get(j.id), "reason_text": BLOCK_REASONS.get(reasons.get(j.id))})
    return out


def _blocking(db: Session, blocked: dict, label: dict) -> dict:
    """The volume cannot be attributed (see _attribution). blocked = {job id: (job, kind)}: a job without a usable package
    that could belong to several packages on its day (ambiguous), a job of this customer (or of an unknown client) on
    a day no package of its customer is valid (nopkg), or a job linked by hand to a package that does not count on its
    day (mislinked: ended / not started yet that day, draft, cancelled). All of them block and are listed."""
    when = "作业那天" if label.get("basis") == "hours" else "完成那天"
    by_kind = {k: [j for j, kind in blocked.values() if kind == k] for k in BLOCK_REASONS}
    parts = []
    if by_kind["ambiguous"]:
        jobs = by_kind["ambiguous"]
        parts.append(f"有 {len(jobs)} 个任务没有挂工作包（或推送时自动挂的工作包那天不生效），任务{when}这个仓库有不止一个可能所属的有效工作包"
                     f"（同一客户的几个工作包同时有效，或任务没写客户、几个客户的工作包同时有效）：{_job_list(jobs, units=False)}。")
    if by_kind["nopkg"]:
        jobs = by_kind["nopkg"]
        parts.append(f"有 {len(jobs)} 个任务在任务{when}没有有效的工作包（任务所属客户在这个仓库的工作包那天还没开始 / 已经结束，"
                     f"或两期合同之间有空档；任务没写客户或写的客户对不上时，算这个仓库每个客户的）：{_job_list(jobs, units=False)}。")
    if by_kind["mislinked"]:
        jobs = by_kind["mislinked"]
        parts.append(f"有 {len(jobs)} 个任务挂的工作包在任务{when}不生效（已结束 / 还没开始 / 草稿 / 已取消）："
                     f"{_job_list(jobs, units=False)}。")
    jobs = sorted((j for j, _kind in blocked.values()), key=lambda j: (j.finished_at or j.started_at or j.created_at, j.id))
    fix = f"怎么办：在「现场派工」打开这些任务点「更正」选任务{when}有效的所属工作包（或取消挂接，按客户和日期自动归属）"
    if by_kind["nopkg"]:
        fix += ("；「当天没有有效的工作包」的任务：先在「客户合同与工作包」核对工作包的生效日期（合同那天其实已生效 / 还没结束就改正日期），"
                "任务确实不在合同期内的，这个月的补差请按合同手工核算")
    return {**label, "actual": None, "problem": "".join(parts) + "系统不知道它们算哪个工作包的作业量，不判定、不算补差。" + fix
            + "，改好后重新打开这份月报",
            "unlinked_jobs": _job_refs(db, jobs, {jid: kind for jid, (_j, kind) in blocked.items()}), "unlinked_total": len(jobs)}


def _day_pieces(a: datetime, b: datetime) -> list[tuple[date, float]]:
    """[a, b) (naive UTC) split at midnight in operational time: (local day, hours) per day."""
    tz, out = _tz(), []
    while a < b:
        local = a.replace(tzinfo=timezone.utc).astimezone(tz)
        midnight = datetime.combine(local.date() + timedelta(days=1), datetime.min.time(), tzinfo=tz).astimezone(timezone.utc).replace(tzinfo=None)
        cut = min(b, midnight)
        out.append((local.date(), (cut - a).total_seconds() / 3600))
        a = cut
    return out


def _attribution(db: Session, month_packages: list[WorkPackage]):
    """owner(job, day) for one site and month (month_packages = _site_packages): which package the job's work on that
    day counts for — ("count", package id) — or why it cannot be attributed, with the customer ids whose month it
    blocks: ("ambiguous", ids) several packages could own it that day, ("nopkg", ids) no package of its customer is
    valid that day, ("mislinked", ids) linked by hand to a package that does not count that day. None only when the
    job's customer has no package at the site this month (nobody's minimum volume to judge).

    A job linked to a package counts for it on the days the package counts (package_counts_on). On other days a link
    made by hand blocks that package's customer; an automatic link (package_auto: picked at WMS ingest by the client's
    name) only tells whose work it is, and the day is attributed like an unlinked job of that customer. A job without a
    package belongs to the customer its client names (same name rule as the report's package; a client that names no
    customer is no hint): it counts for that customer's one package valid on the day; with several valid it blocks
    them. Without a hint the day's packages of every customer at the site are candidates: one → it counts there,
    several → it blocks each of their customers. When no candidate is valid that day it blocks every candidate
    customer that has a package at the site this month (each of them without a hint): such work never counts for
    nobody, since the month's minimum stays the full month and dropping it would over-bill the shortfall. A job
    linked to / named for another customer never blocks this customer's package."""
    customers = db.scalars(select(Customer)).all()
    named: dict[str, set[int]] = {}

    def customers_named(client: Optional[str]) -> set[int]:
        hint = (client or "").strip().lower()
        if hint and hint not in named:
            named[hint] = {c.id for c in customers if names_customer(hint, c.name)}
        return named.get(hint, set())

    def owner(job: WorkJob, day: date):
        linked = db.get(WorkPackage, job.work_package_id) if job.work_package_id else None
        if linked is not None:
            if package_counts_on(linked, day):
                return ("count", linked.id)
            if not job.package_auto:
                return ("mislinked", {linked.customer_id})
            hint = {linked.customer_id}   # picked by the system for another day: it only says whose work it is
        else:
            hint = customers_named(job.client)
        candidates = [p for p in month_packages if not hint or p.customer_id in hint]
        pool = [p for p in candidates if p.effective_from <= day and (p.effective_until is None or p.effective_until >= day)]
        if len(pool) == 1:
            return ("count", pool[0].id)
        if pool:
            return ("ambiguous", {p.customer_id for p in pool})
        return ("nopkg", {p.customer_id for p in candidates}) if candidates else None
    return owner


def _volume(db: Session, package: WorkPackage, first: date, last: date, start: datetime, end: datetime) -> dict:
    """The month's volume of the package in the package unit — the number the volume verdict and the shortfall share.

    Taken from the package itself, never from the report's client filter: the work at the package's site that
    _attribution counts for the package — done jobs finished in the month by their finish day; for hours (h / Std) the
    jobs' work sessions in the month, split at midnight and attributed day by day (a night shift across a contract-year
    rollover counts its hours before midnight for the old package and after it for the new one). A job counts only in
    the package unit (aliases: 箱 = Karton). Returns {actual, basis, label, problem}; when the volume cannot be measured
    in the package unit — a job in another or no unit, work of this customer that could belong to several packages on
    its day, work of this customer (or of an unknown client) on a day no package of its customer is valid, a job of
    this customer linked by hand to a package that does not count on its day, or only operation records (they carry
    no unit) — problem says why, actual is None and nothing is judged or billed: dropping such work would understate
    the volume and over-bill the customer. Work of another customer never blocks. A done job with no
    quantity adds nothing in any unit and is ignored (its unit and package do not matter). Without a unit on the
    package nothing can be measured. With blocking jobs, unlinked_jobs lists the first UNLINKED_JOBS_SHOWN of them and
    unlinked_total counts them all."""
    unit = (package.min_volume_unit or "").strip()
    key = unit_key(unit)
    if not unit:   # the package's own data is missing, not the jobs': say so (never blame the jobs' units)
        return {"actual": None, "basis": "qty", "label": "任务完成量", "problem": (
            "工作包没有填最低承诺量的单位：系统不知道本月作业量按什么单位算，不判定、不算补差。"
            "怎么办：在「客户合同与工作包 › ③ 仓库工作包」编辑这个工作包，填「承诺量单位」（如 箱 / 柜 / 小时），再重新打开这份月报")}
    code = package.warehouse_code
    owner = _attribution(db, _site_packages(db, code, first, last))
    blocked: dict[int, tuple[WorkJob, str]] = {}   # job id → (job, ambiguous | nopkg | mislinked), first reason seen

    def mine(job: WorkJob, day: date) -> bool:
        """The job's work on `day` counts for this package; work of this customer that cannot be attributed is noted."""
        o = owner(job, day)
        if o is not None and o[0] != "count" and package.customer_id in o[1]:
            blocked.setdefault(job.id, (job, o[0]))
        return o == ("count", package.id)
    if key == "h":
        rows = db.execute(select(WorkSession, WorkJob).join(WorkJob, WorkJob.id == WorkSession.job_id).where(
            WorkJob.warehouse_code == code,
            WorkSession.started_at < end, or_(WorkSession.ended_at.is_(None), WorkSession.ended_at > start))
            .order_by(WorkSession.started_at, WorkSession.id)).all()
        now = utcnow()
        hours = sum(h for s, j in rows for day, h in _day_pieces(max(s.started_at, start), min(s.ended_at or now, end)) if mine(j, day))
        if blocked:
            return _blocking(db, blocked, {"basis": "hours", "label": "作业工时"})
        return {"actual": round(hours, 2), "basis": "hours", "label": "作业工时（本工作包派工任务在本月的工作时段，按作业那天归属）", "problem": None}
    done = (WorkJob.warehouse_code == code, WorkJob.status == "done", WorkJob.finished_at >= start, WorkJob.finished_at < end)
    adds = lambda rows: [j for j in rows if j.done_qty]   # noqa: E731 — a job with done_qty 0 adds nothing: ignored
    site_jobs = adds(db.scalars(select(WorkJob).where(*done).order_by(WorkJob.finished_at, WorkJob.id)).all())
    jobs = [j for j in site_jobs if mine(j, job_day(j))]
    if blocked:
        return _blocking(db, blocked, {"basis": "qty", "label": "任务完成量"})
    if not jobs:
        logs = db.scalar(select(func.count(OperationLog.id)).where(
            OperationLog.warehouse_code == code, OperationLog.work_date >= first, OperationLog.work_date <= last,
            OperationLog.status != "rejected", OperationLog.qty > 0,
            or_(OperationLog.work_package_id == package.id, OperationLog.work_package_id.is_(None))))
        if logs:
            return {"actual": None, "basis": "op_qty", "label": "作业记录量", "problem": (
                f"本月这个工作包没有已完成的派工任务，只有 {logs} 条作业记录：作业记录没有单位，不能当作「{unit or '—'}」的作业量，"
                f"不判定、不算补差。怎么办：在「现场派工」按工作包录入本月完成的任务（单位填「{unit or '—'}」），再重新打开这份月报")}
        return {"actual": 0.0, "basis": "qty", "label": "任务完成量", "problem": None}
    wrong = [j for j in jobs if not (j.unit or "").strip() or unit_key(j.unit) != key]
    if wrong:
        return {"actual": None, "basis": "qty", "label": "任务完成量", "problem": (
            f"本月有 {len(wrong)} 个已完成任务的单位不是工作包的承诺量单位「{unit or '—'}」：{_job_list(wrong)}。"
            "不同单位的数量不能相加，系统不判定作业量、不算补差。"
            f"怎么办：在「现场派工」核对这些任务的单位和所属工作包（单位不是「{unit or '—'}」的作业请挂到单独的工作包），改好后重新打开这份月报")}
    total = sum((Decimal(str(j.done_qty or 0)) for j in jobs), Decimal("0"))
    return {"actual": float(total), "basis": "qty", "label": "任务完成量", "problem": None}


def rate_basis_for_unit(unit: Optional[str]) -> str:
    """The price basis a package unit is billed with: hour for h / Std / 小时, container for 柜, piece otherwise."""
    key = unit_key(unit)
    return "hour" if key == "h" else "container" if key == "container" else "piece"


def customer_rate(db: Session, package: WorkPackage, first: date, last: date) -> Optional[WorkPackageRate]:
    """The active customer rate of the package valid in the month whose basis matches the package unit
    (an hourly rate for hours, a container rate for containers, a piece rate in the same counting unit otherwise —
    never an hourly / shift / day rate for pieces); only package-wide rates (a price for one operation, e.g. relabel,
    never prices the shortfall); the one valid at month end wins."""
    key = unit_key(package.min_volume_unit)
    basis = rate_basis_for_unit(package.min_volume_unit)
    rows = db.scalars(select(WorkPackageRate).where(
        WorkPackageRate.work_package_id == package.id, WorkPackageRate.rate_kind == "customer_receivable",
        WorkPackageRate.status == "active", WorkPackageRate.effective_from <= last,
        or_(WorkPackageRate.effective_until.is_(None), WorkPackageRate.effective_until >= first))).all()
    matches = [r for r in rows if not (r.operation_code or "").strip() and r.rate_basis == basis
               and (basis != "piece" or unit_key(r.unit_code) == key)]
    if not matches:
        return None
    at_end = [r for r in matches if r.effective_until is None or r.effective_until >= last]
    return sorted(at_end or matches, key=lambda r: (r.effective_from, r.id))[-1]


def _qty(value: Optional[float]) -> str:
    """German number with up to two decimals, trailing zeros dropped (1.000 · 12,5 · 0,25)."""
    if value is None:
        return "—"
    s = f"{float(value):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return s.rstrip("0").rstrip(",") if "," in s else s


def _eur(value: Optional[float]) -> str:
    if value is None:
        return "—"
    return f"{float(value):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".") + " €"


def shortfall_line_description(report: dict) -> str:
    s, pkg = report["shortfall"], report["package"]
    if hours_shortfall_hidden(report):
        # 0.7: a Werk / Dienst invoice never states the hours worked (min − actual would give them away): a lump sum
        return (f"Mindermengenausgleich {report['period']} (pauschal gemäß Mindestabnahme des Vertrags)"
                f" · Leistungspaket {pkg['package_no']} · {report['warehouse']['code']}")
    return (f"Mindermengenausgleich {report['period']} ({_qty(s['min'])} − {_qty(s['actual'])} {s['unit']} × {_eur(s['price'])})"
            f" · Leistungspaket {pkg['package_no']} · {report['warehouse']['code']}")


def shortfall_invoice_for(db: Session, report: dict) -> Optional[Invoice]:
    """A live (not cancelled) invoice that already bills this package's shortfall for this month."""
    if not report.get("customer") or not report["package"].get("package_no"):
        return None
    first, last = date.fromisoformat(report["date_from"]), date.fromisoformat(report["date_to"])
    marker = f"Mindermengenausgleich {report['period']} ("
    tag = f"· Leistungspaket {report['package']['package_no']} ·"
    for inv in db.scalars(select(Invoice).where(Invoice.customer_id == report["customer"]["id"], Invoice.kind == "invoice",
                                                Invoice.status != "cancelled", Invoice.period_from == first, Invoice.period_to == last)
                          .order_by(Invoice.id.desc())).all():
        try:
            lines = json.loads(inv.lines or "[]")
        except (TypeError, ValueError):
            continue
        if any(isinstance(l, dict) and str(l.get("description") or "").startswith(marker) and tag in str(l.get("description") or "")
               for l in lines):
            return inv
    return None


def _shortfall(db: Session, package: Optional[WorkPackage], pkg: dict, vol: dict, first: date, last: date, has_data: bool) -> dict:
    """vol = _volume() of the package (the same number the volume verdict uses)."""
    unit = (pkg.get("min_volume_unit") or "").strip()
    out = {"state": "none", "min": pkg.get("min_monthly_volume"), "actual": None, "unit": unit, "basis": None, "basis_label": None,
           "shortfall": None, "price": None, "currency": "EUR", "rate_id": None, "amount": None, "entity_id": None, "notes": [],
           "cancel_notice_days": pkg.get("cancel_notice_days"), "cancel_fee_pct": pkg.get("cancel_fee_pct"),
           "unlinked_jobs": [], "unlinked_total": 0, "text": "工作包没有填最低承诺量：不计算补差"}
    minimum = pkg.get("min_monthly_volume")
    if package is None:
        out["text"] = "没有找到这个仓库 / 客户本月有效的工作包：不计算补差"
        return out
    contract = db.get(CustomerContract, package.customer_contract_id)
    out["entity_id"] = contract.entity_id if contract else None
    if not minimum:
        return out
    actual, basis, label = vol["actual"], vol["basis"], vol["label"]
    out.update(actual=actual, basis=basis, basis_label=label)
    if vol.get("problem"):   # the volume cannot be measured in the package unit: never billed on a guess
        out.update(state="no_volume", text=vol["problem"], unlinked_jobs=vol.get("unlinked_jobs") or [],
                   unlinked_total=vol.get("unlinked_total") or 0)
        return out
    if actual >= minimum:
        out.update(state="ok", shortfall=0.0, text=f"达到最低承诺量（{label} {_qty(actual)} / 承诺 {_qty(minimum)} {unit}），不需要补差".replace("  ", " "))
        return out
    short = float((Decimal(str(minimum)) - Decimal(str(actual))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    out["shortfall"] = short
    rate = customer_rate(db, package, first, last)
    if rate is None:
        out.update(state="no_price", text=f"差 {_qty(short)} {unit}（承诺 {_qty(minimum)} − 实际 {_qty(actual)}），缺单价：工作包没有本月有效、"
                                          f"单位为「{unit or '—'}」、不限作业的甲方单价，不能算补差金额")
    else:
        price = Decimal(str(rate.rate_amount))
        amount = (Decimal(str(short)) * price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        out.update(state="short", price=float(price), currency=rate.currency or "EUR", rate_id=rate.id, amount=float(amount),
                   text=f"差 {_qty(short)} {unit} × {_eur(float(price))} = {_eur(float(amount))}（承诺 {_qty(minimum)} − 实际 {_qty(actual)} {unit}，{label}）")
    if not has_data:
        out["notes"].append("本月没有任何任务 / 作业记录：先确认是甲方真的没有来货，而不是现场漏录——漏录先补录，再生成补差")
    if package.effective_from > first or (package.effective_until is not None and package.effective_until < last):
        out["notes"].append("工作包在本月中途开始或结束：最低承诺量是否按天折算看合同（需确认）；系统按整月计算")
    if basis == "hours":
        out["notes"].append("按作业工时计；如果合同按打卡工时 / 工时单结算，开票前请核对（需确认）")
    out["notes"].append("补差的增值税处理（服务对价还是损害赔偿，参见 UStAE 1.3）请与税务师确认（需确认）；草稿按客户默认税务处理生成")
    return out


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
    events = db.scalars(select(ClockEvent).where(ClockEvent.voided_at.is_(None), ClockEvent.warehouse_code == code, ClockEvent.work_date >= first - timedelta(days=1),
                                                 ClockEvent.work_date <= last)
                        .order_by(ClockEvent.employee_id, ClockEvent.work_date, ClockEvent.order_key)).all()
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
    # QualityEvent.deduction = 客户扣款（公司承担）: what the customer charged the company; reported as customer
    # chargebacks (a company cost), never as a deduction from anyone's pay. 'deductions' kept for older readers.
    chargebacks = round(sum(float(q.deduction or 0) for q in events_q), 2)
    kpis["quality_events"] = {"count": len(events_q), "customer_chargebacks": chargebacks, "deductions": chargebacks,
                              "by_type": [{"type": k, "label": QUALITY_LABELS.get(k, k), "count": n} for k, n in sorted(q_by_type.items())]}
    kpis["pauses"] = sorted(({**p, "minutes": round(p["minutes"])} for p in pauses.values()), key=lambda p: -p["minutes"])
    kpis["late_jobs"] = sorted(late_jobs, key=lambda x: -x["late_minutes"])[:20]

    pkg = _package_dict(package)
    # volume of the package in its unit (hours → job hours, else the finished quantity), measured on the package itself
    # whatever the client filter — the same number the shortfall uses; without a minimum only the report's figures
    vol = (_volume(db, package, first, last, start, end) if package is not None and package.min_monthly_volume
           else _report_volume(kpis, pkg.get("min_volume_unit")))
    kpis["volume_actual"], kpis["volume_basis"], kpis["volume_basis_label"], kpis["volume_problem"] = (
        vol["actual"], vol["basis"], vol["label"], vol["problem"])
    verdict = _verdict(kpis, pkg)
    has_data = bool(jobs or logs)
    if not has_data:  # nothing happened (or nothing was recorded): no verdict, the page says to fill in the data first
        for v in verdict:
            v["state"] = "none"
    kpis["on_time_state"] = next((v["state"] for v in verdict if v["kpi"] == "on_time_rate"), "none")
    kpis["error_state"] = next((v["state"] for v in verdict if v["kpi"] == "error_rate"), "none")
    kpis["volume_state"] = next((v["state"] for v in verdict if v["kpi"] == "volume"), "none")
    # warehouse-side KPIs pushed by the paired WMS: judged on their own data, also when HR has no jobs
    wms = wms_section(db, code, client, first, last, pkg.get("sla_targets") or {})
    verdict += wms["kpis"] if wms["has_data"] else [{"kpi": "wms", "label": "WMS 仓内指标", "label_de": "Lagerkennzahlen (WMS)",
                                                    "actual": None, "target": None, "state": "none", "unit": "", "text": WMS_NONE_TEXT}]
    shortfall = _shortfall(db, package, pkg, vol, first, last, has_data)
    unmet = [v for v in verdict if v["state"] == "bad"]
    days = [{"day": k, **_finish(v)} for k, v in sorted(by_day.items())]
    from backend.services.access import business_date
    report = {
        "period": period_str(year, month), "year": year, "month": month, "date_from": first.isoformat(), "date_to": last.isoformat(),
        "month_complete": last < business_date(),
        "warehouse": {"code": code, "name": warehouse.name if warehouse else code, "address": warehouse.address if warehouse else None},
        "client": client, "client_label": client if client else ("（未标客户）" if client == "" else None),
        "customer": {"id": customer.id, "name": customer.name, "email": customer.email, "contact": customer.contact} if customer else None,
        "package": pkg, "kpis": kpis, "days": days, "verdict": verdict, "wms": wms, "shortfall": shortfall,
        "met": not unmet if any(v["state"] in ("ok", "bad") for v in verdict) else None, "unmet_count": len(unmet),
        "has_data": has_data, "generated_at": datetime.utcnow().isoformat(timespec="seconds") + "Z",
    }
    invoice = shortfall_invoice_for(db, report) if shortfall["state"] == "short" else None
    shortfall["invoice"] = {"id": invoice.id, "invoice_no": invoice.invoice_no, "status": invoice.status, "gross": invoice.gross} if invoice else None
    # 0.7 / 0.8: what the customer's copy may show, and the deemed-acceptance deadline of its contract
    from backend.services.delivery_proofs import report_deadlines, report_werktage
    model = report_delivery_model(db, package, customer, first, last)
    report["delivery_model"] = model
    report["labour_input_hidden"] = model not in (None, "aueg")
    report["deemed_werktage"] = report_werktage(db, report)
    # topic 4: Werk = 「Abnahme verlangt」, Dienst = the objection period; the last day as if sent today (the day the
    # system mails it and records the proof). R3-M9: only the copy send_report mails prints that date (deadline_dated,
    # set there: its proof is recorded the same day); a downloaded PDF / Markdown may be sent later (proof entered by hand
    # with a later sent_on), so it prints 「innerhalb von N Werktagen … nach Zugang」 without a date. The internal page shows
    # the date as if sent today (deadline_text_zh).
    report["deadline_sent_on"] = business_date().isoformat()
    report["deadlines"] = {m: {"werktage": d["werktage"], "until": d["until"].isoformat()}
                           for m, d in report_deadlines(db, report, business_date()).items()}
    report["deadline_dated"] = False
    report["deadline_text_zh"] = deemed_text_zh(report, dated=True)
    return report


def report_delivery_model(db: Session, package: Optional[WorkPackage], customer, first: date, last: date) -> Optional[str]:
    """The delivery model the report is sent under: its package's contract; without a package the customer's contracts
    running in the month (one model → that one; several → 'mixed'); None = no package and no contract (legacy)."""
    from backend.models.domain import CustomerContract
    if package is not None:
        contract = db.get(CustomerContract, package.customer_contract_id)
        return (contract.delivery_model if contract is not None else None) or package.delivery_model
    if customer is None:
        return None
    models = set(db.scalars(select(CustomerContract.delivery_model).where(
        CustomerContract.customer_id == customer.id, CustomerContract.status.in_(["draft", "active", "expired"]),
        CustomerContract.effective_from <= last,
        (CustomerContract.effective_until.is_(None)) | (CustomerContract.effective_until >= first))).all())
    if not models:
        return None
    return models.pop() if len(models) == 1 else "mixed"


# 0.7: a Werk / Dienst customer's copy (PDF, Markdown, cover letter) never shows attendance or job hours — no
# Anwesenheit, no Auftrag-Stunden, no utilisation, no daily hours; a volume measured in hours is not shown either.
# The internal page keeps them (utilisation is an internal reference only).
HIDDEN_KPIS = ("utilization",)


def hides_hours(report: dict) -> bool:
    return bool(report.get("labour_input_hidden"))


WERKTAGE_DE = "Werktagen (Montag bis Samstag, ohne gesetzliche Feiertage am Standort)"
WERKTAGE_ZH = "个 Werktage（周一到周六，不含现场所在州的法定节假日）"


def _de_day(iso: str) -> str:
    return date.fromisoformat(iso).strftime("%d.%m.%Y")


def _dated(report: dict, dated: Optional[bool]) -> bool:
    """R3-M9: print the last day only in the mailed copy (send_report sets deadline_dated; its proof is recorded that
    day); a download prints the period from receipt (「innerhalb von N Werktagen … nach Zugang」)."""
    return bool(report.get("deadline_dated")) if dated is None else dated


def deemed_text_de(report: dict, dated: Optional[bool] = None) -> str:
    """The deadline sentence of the customer's copy (PDF, Markdown, mail text) by delivery model (topic 4):
    Werkvertrag 「Abnahme verlangt」 (deemed acceptance after the contract's Werktage, § 640 Abs. 2 BGB); Dienstvertrag
    the objection period (the invoice does not wait for it; a justified objection is settled by correction or credit
    note); no Werk / Dienst contract: the general sentence. The mailed copy adds the last day (「— Frist bis …」 /
    「Einwandfrist bis …」); a download states only the Werktage from receipt (R3-M9)."""
    deadlines = report.get("deadlines") or {}
    dated = _dated(report, dated)
    out = []
    if (w := deadlines.get("werkvertrag")):
        head = f"Abnahme verlangt — Frist bis {_de_day(w['until'])}" if dated and w.get("until") else "Abnahme verlangt"
        out.append(f"{head}: Bitte nehmen Sie die Leistung ab oder verweigern "
                   f"Sie die Abnahme unter Angabe mindestens eines Mangels innerhalb von {w['werktage']} {WERKTAGE_DE} nach "
                   "Zugang; danach gilt die Leistung als abgenommen (§ 640 Abs. 2 BGB)")
    if (d := deadlines.get("dienstvertrag")):
        head = f"Einwandfrist bis {_de_day(d['until'])}" if dated and d.get("until") else "Einwandfrist"
        out.append(f"{head}: Einwände gegen diesen Leistungsnachweis bitte innerhalb von "
                   f"{d['werktage']} {WERKTAGE_DE} nach Zugang; die Abrechnung erfolgt auf Grundlage dieses Nachweises, "
                   "berechtigte Einwände gleichen wir durch Korrektur oder Gutschrift aus")
    if out:
        return ". ".join(out)
    n = int(report.get("deemed_werktage") or 5)
    return f"Einwände bitte innerhalb von {n} {WERKTAGE_DE} nach Zugang; danach gilt der Nachweis als anerkannt"


def deemed_text_zh(report: dict, dated: Optional[bool] = None) -> str:
    deadlines = report.get("deadlines") or {}
    dated = _dated(report, dated)
    out = []
    if (w := deadlines.get("werkvertrag")):
        head = (f"要求验收（Abnahme verlangt — Frist bis {_de_day(w['until'])}）" if dated and w.get("until")
                else "要求验收（Abnahme verlangt）")
        out.append(f"{head}：甲方收到后 {w['werktage']} {WERKTAGE_ZH}"
                   "内没有写明至少一处缺陷拒绝验收的，视为验收")
    if (d := deadlines.get("dienstvertrag")):
        period = (f"服务证明的异议期到 {_de_day(d['until'])}（收到后 {d['werktage']} {WERKTAGE_ZH}）" if dated and d.get("until")
                  else f"服务证明的异议期为收到后 {d['werktage']} {WERKTAGE_ZH}")
        out.append(f"{period}：按这份证明开票，异议成立的走更正或贷记单")
    if out:
        return "；".join(out)
    n = int(report.get("deemed_werktage") or 5)
    return f"甲方收到后 {n} {WERKTAGE_ZH}内无异议，视为认可"


def _hours_volume(report: dict) -> bool:
    return report["kpis"].get("volume_basis") == "hours" or unit_key((report.get("package") or {}).get("min_volume_unit")) == "h"


def hours_shortfall_hidden(report: dict) -> bool:
    """A Werk / Dienst copy whose minimum commitment is in hours: the customer's copy never states the actual or the
    missing hours (they are labour input, 0.7) — only the settlement amount."""
    return hides_hours(report) and _hours_volume(report)


def client_shortfall_de(report: dict) -> str:
    """The shortfall as the customer's copy (PDF, mail text) states it; hours-based Werk / Dienst: the amount only."""
    s = report.get("shortfall") or {"state": "none"}
    if not hours_shortfall_hidden(report):
        return _shortfall_de(s)
    if s["state"] == "short":
        return f"Ausgleichsbetrag {_eur(s['amount'])} gemäß Mindestabnahme des Vertrags (gesonderte Abrechnung) · 补差金额，按合同另行结算"
    if s["state"] == "ok":
        return "kein Ausgleich · 无需补差"
    if s["state"] == "none":
        return "keine Mindestabnahme vereinbart · 未设最低承诺量"
    return "gesonderte Abrechnung gemäß Vertrag · 按合同另行结算"


def client_shortfall_zh(report: dict) -> str:
    s = report.get("shortfall") or {"state": "none"}
    if s["state"] == "short":
        return f"补差金额 {_eur(s['amount'])}，按合同另行结算（承揽 / 服务月报不列工时）"
    if s["state"] == "ok":
        return "无需补差"
    return "按合同另行结算（承揽 / 服务月报不列工时）"


def cover_kpi_lines_de(report: dict) -> list[str]:
    """The KPI lines of the mail text sent with the report: built from the customer's copy (client_verdict, the WMS
    table, the client shortfall) — the same filtered model as the PDF / Markdown, never the internal verdict (a Werk /
    Dienst volume in hours would show the actual hours there)."""
    word = {"ok": "erreicht", "bad": "verfehlt"}
    out = []
    for v in client_verdict(report):
        if v["kpi"] in ("on_time_rate", "error_rate", "volume"):
            target = f" · Ziel {_cell(v, 'target')}" if v.get("target") is not None else ""
            out.append(f"- {v['label_de']}: Ist {_cell(v, 'actual')}{target}" + (f" ({word[v['state']]})" if v["state"] in word else ""))
    w = report.get("wms") or {}
    for v in (w.get("kpis") or []) if w.get("has_data") else []:
        if v.get("actual") is not None:
            target = f" · Ziel {_cell(v, 'target')}" if v.get("target") is not None else ""
            out.append(f"- {v['label_de']}: Ist {_cell(v, 'actual')}{target}" + (f" ({word[v['state']]})" if v["state"] in word else ""))
    s = report.get("shortfall") or {"state": "none"}
    if s["state"] != "none":
        out.append(f"- Mindermengenausgleich: {client_shortfall_de(report)}")
    return out


def client_verdict(report: dict) -> list[dict]:
    """The verdict lines the customer's copy prints (WMS lines are printed in their own table)."""
    out = []
    for v in report["verdict"]:
        if v["kpi"].startswith("wms"):
            continue
        if hides_hours(report):
            if v["kpi"] in HIDDEN_KPIS:
                continue
            if v["kpi"] == "volume" and _hours_volume(report):
                v = {**v, "actual": None, "state": "none", "text": "—（承揽 / 服务月报不列工时）"}
        out.append(v)
    return out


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
    unit = pkg.get("min_volume_unit") or ""
    if t and kpis.get("volume_problem"):   # not measurable in the package unit (details in the shortfall section)
        out.append({"kpi": "volume", "label": KPI_LABELS["volume"][0], "label_de": KPI_LABELS["volume"][1],
                    "actual": None, "target": t, "state": "none", "unit": unit,
                    "text": f"— / 最低承诺 {_qty(t)} {unit}".rstrip() + ("（作业量单位不一致或无法归到工作包，无法判定）" if unit.strip()
                                                                        else "（工作包没有填最低承诺量的单位，无法判定）")})
    else:
        a = kpis.get("volume_actual", kpis.get("qty")) or 0.0
        state = "none" if not t else ("ok" if a >= t else "bad")
        basis = f"（{kpis['volume_basis_label']}）" if kpis.get("volume_basis") in ("hours", "op_qty") else ""
        out.append({"kpi": "volume", "label": KPI_LABELS["volume"][0], "label_de": KPI_LABELS["volume"][1],
                    "actual": a, "target": t, "state": state, "unit": unit,
                    "text": f"{_qty(a)} {unit}".strip() + (f" / 最低承诺 {_qty(t)} {unit}".rstrip() if t else " / 未设最低承诺量") + basis})
    a = kpis.get("utilization")
    out.append({"kpi": "utilization", "label": KPI_LABELS["utilization"][0], "label_de": KPI_LABELS["utilization"][1],
                "actual": a, "target": None, "state": "none", "unit": "pct",
                "text": f"作业 {_num(kpis.get('job_hours'))} h / 打卡 {_num(kpis.get('clock_hours'))} h = {_pct(a)}（仅参考，不是 SLA 指标）"})
    n = kpis.get("issues", {}).get("total", 0)
    out.append({"kpi": "issues", "label": KPI_LABELS["issues"][0], "label_de": KPI_LABELS["issues"][1],
                "actual": n, "target": None, "state": "none", "unit": "count",
                "text": f"{n} 个问题（问题监控），质量事件 {kpis.get('quality_events', {}).get('count', 0)} 件，"
                        f"客户扣款（公司承担）{_num(kpis.get('quality_events', {}).get('customer_chargebacks', kpis.get('quality_events', {}).get('deductions')))} €"})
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
        # a row per client label that names a customer (the row can be sent / invoiced to it); a label that names no
        # customer (e.g. a WMS source's 'AMZ') gets no row of its own — it is grouped under the whole-site row, which
        # then replaces the row of jobs without a client
        named = sorted(c for c in clients if c and _customer_for(db, w.code, c, None) is not None)
        unknown = any(c and c not in named for c in clients)
        if not named:
            variants: list[Optional[str]] = [None]
        else:
            variants = list(named) + ([None] if unknown else [""] if "" in clients else [])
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
            "wms_has_data": r["wms"]["has_data"], "shortfall_state": r["shortfall"]["state"], "shortfall_amount": r["shortfall"]["amount"],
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


def _cell(v: dict, key: str) -> str:
    """A verdict value as the tables show it: percent, or number + unit."""
    value = v.get(key)
    if value is None:
        return "—"
    if v["unit"] == "pct":
        return _pct(value)
    if v["unit"] == "/万件":
        return f"{_num(value, 2)} /万件"
    return _qty(value) + (" " + v["unit"] if v["unit"] not in ("count", "") else "")


def _shortfall_de(s: dict) -> str:
    unit = s.get("unit") or ""
    if s["state"] == "short":
        return (f"{_qty(s['shortfall'])} {unit} × {_eur(s['price'])} = {_eur(s['amount'])} "
                f"(Mindestabnahme {_qty(s['min'])} {unit}, Ist {_qty(s['actual'])} {unit})")
    if s["state"] == "no_price":
        return f"{_qty(s['shortfall'])} {unit} unter der Mindestabnahme ({_qty(s['min'])} {unit}) – Preis fehlt · 缺单价"
    if s["state"] == "ok":
        return f"Mindestabnahme erreicht ({_qty(s['actual'])} / {_qty(s['min'])} {unit}) · 无需补差"
    if s["state"] == "no_volume" and not unit.strip():
        return ("Einheit der Mindestabnahme im Leistungspaket nicht hinterlegt – kein Ausgleich berechnet · "
                "工作包没有填最低承诺量的单位，不算补差")
    if s["state"] == "no_volume":
        return (f"Leistungsmenge nicht eindeutig in {unit or '—'} messbar (Einheiten oder Leistungspaket uneinheitlich) – "
                "kein Ausgleich berechnet · 作业量无法按承诺量单位计算，不算补差")
    return "keine Mindestabnahme vereinbart · 未设最低承诺量"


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
    for v in client_verdict(r):   # WMS lines in the WMS table below
        lines.append(f"| {v['label']} ({v['label_de']}) | {_cell(v, 'actual')} | {_cell(v, 'target')} | {_state_word(v['state'])} |")
    hours = "" if hides_hours(r) else f" · 作业工时 {_num(k['job_hours'])} h · 打卡工时 {_num(k['clock_hours'])} h"
    lines += ["", f"完成任务 {k['jobs_done']}（有时限 {k['with_limit']}，准时 {k['on_time']}）· 完成量 {_num(k['qty'])} · 作业记录量 {_num(k['op_qty'])}（错 {_num(k['error_qty'])}）"
              + hours, ""]
    w = r.get("wms") or {"has_data": False}
    lines += ["## WMS 仓内指标 / Lagerkennzahlen (WMS)", ""]
    if w["has_data"]:
        lines += ["| 指标 | 依据（分子 / 分母） | 实际 | 目标 | 结果 |", "|---|---|---|---|---|"]
        lines += [f"| {v['label']} ({v['label_de']}) | {v['basis']} | {_cell(v, 'actual')} | {_cell(v, 'target')} | {_state_word(v['state'])} |" for v in w["kpis"]]
        lines += ["", f"- {w['text']}；月度值 = 各天分子之和 ÷ 分母之和（不是日比率的平均）",
                  f"- WMS 异常 {w['exceptions']['opened']} 个" + ("：" + "、".join(f"{c['label']} {c['count']}" for c in w["exceptions"]["by_category"]) if w["exceptions"]["by_category"] else ""),
                  f"- 货损按这些 WMS 异常类别计：{', '.join(w['damage_categories']) or '—'}", ""]
    else:
        lines += [WMS_NONE_TEXT, ""]
    s = r.get("shortfall")
    if s and hours_shortfall_hidden(r):   # hours-based Werk / Dienst commitment: the settlement amount only, no hours
        lines += ["## 最低承诺量补差 / Mindermengenausgleich", "", f"- {client_shortfall_zh(r)}",
                  f"- {client_shortfall_de(r)}", ""]
        s = None
    if s:
        lines += ["## 最低承诺量补差 / Mindermengenausgleich", "", f"- {s['text']}"] + [f"- {n}" for n in s.get("notes") or []]
        if s.get("cancel_notice_days") is not None or s.get("cancel_fee_pct") is not None:
            lines.append(f"- 取消条款（合同约定，仅列出，系统不会自动收取消费）：提前 {s.get('cancel_notice_days') if s.get('cancel_notice_days') is not None else '—'} 天取消，"
                         f"否则收承诺量的 {_num(s.get('cancel_fee_pct')) if s.get('cancel_fee_pct') is not None else '—'} %")
        lines.append("")
    if k["pauses"]:
        lines += ["## 等待 / 暂停（排除事项依据）", ""] + [f"- {p['label']}：{p['count']} 次，{p['minutes']} 分钟" for p in k["pauses"]] + [""]
    if k["issues"]["by_category"]:
        lines += ["## 问题监控", ""] + [f"- {c['label']}：{c['count']}" for c in k["issues"]["by_category"]] + [""]
    if k["quality_events"]["by_type"]:
        lines += ["## 质量事件", ""] + [f"- {c['label']}：{c['count']}" for c in k["quality_events"]["by_type"]] + [f"- 客户扣款（公司承担）合计：{_num(k['quality_events'].get('customer_chargebacks', k['quality_events'].get('deductions')))} €", ""]
    if k["late_jobs"]:
        lines += ["## 超时任务", ""] + [f"- {j['job_no']} {j['title']}{(' · ' + j['reference_no']) if j.get('reference_no') else ''}：超时 {j['late_minutes']} 分钟" for j in k["late_jobs"]] + [""]
    if hides_hours(r):
        lines += ["## 每日 / Tageswerte", "", "| 日期 | 完成任务 | 准时率 | 完成量 | 作业量 | 错误 |", "|---|---|---|---|---|---|"]
        for d in r["days"]:
            lines.append(f"| {d['day']} | {d['jobs_done']} | {_pct(d['on_time_rate'])} | {_num(d['qty'])} | {_num(d['op_qty'])} | {_num(d['error_qty'])} |")
        source = "Auftrags- und Leistungsdaten"
    else:
        lines += ["## 每日 / Tageswerte", "", "| 日期 | 完成任务 | 准时率 | 完成量 | 作业量 | 错误 | 作业工时 | 打卡工时 |", "|---|---|---|---|---|---|---|---|"]
        for d in r["days"]:
            lines.append(f"| {d['day']} | {d['jobs_done']} | {_pct(d['on_time_rate'])} | {_num(d['qty'])} | {_num(d['op_qty'])} | {_num(d['error_qty'])} | {_num(d['job_hours'])} | {_num(d['clock_hours'])} |")
        source = "Auftrags-, Leistungs- und Zeitdaten"
    lines += ["", f"_Automatisch erstellt am {r['generated_at'][:10]} aus {source} des Systems. "
              f"{deemed_text_de(r)} (SLA-Anlage)._", "", f"_{deemed_text_zh(r)}。_", ""]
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
    result = lambda v: {"ok": "erreicht · 达标", "bad": "verfehlt · 未达标"}.get(v["state"], "—")  # noqa: E731
    rows = [[f"{v['label_de']}\n{v['label']}", _cell(v, "actual"), _cell(v, "target"), result(v)]
            for v in client_verdict(r)]
    d.table(["Kennzahl / 指标", "Ist / 实际", "Ziel / 目标", "Ergebnis / 结果"], rows, [70, 35, 35, 40], right_cols=(1, 2))
    s = r.get("shortfall") or {"state": "none"}
    facts = [("Aufträge / 完成任务", f"{k['jobs_done']} (mit Frist {k['with_limit']}, pünktlich {k['on_time']})"),
             ("Menge / 完成量", _num(k["qty"])), ("Leistungsmenge / 作业量", f"{_num(k['op_qty'])} (Fehler {_num(k['error_qty'])})"),
             *([] if hides_hours(r) else [("Stunden / 工时", f"Auftrag {_num(k['job_hours'])} h · Anwesenheit {_num(k['clock_hours'])} h")]),
             ("Wartezeiten / 等待", ", ".join(f"{p['label']} {p['minutes']} min" for p in k["pauses"]) or "—"),
             ("Störungen / 问题", ", ".join(f"{c['label']} {c['count']}" for c in k["issues"]["by_category"]) or "—"),
             ("Qualitätsereignisse / 质量事件", ", ".join(f"{c['label']} {c['count']}" for c in k["quality_events"]["by_type"]) or "—"),
             ("Mindermengenausgleich / 最低承诺量补差", client_shortfall_de(r))]
    if s.get("cancel_notice_days") is not None or s.get("cancel_fee_pct") is not None:
        facts.append(("Stornierung / 取消条款", f"Frist {s.get('cancel_notice_days') if s.get('cancel_notice_days') is not None else '—'} Tage, "
                                               f"Gebühr {_num(s.get('cancel_fee_pct')) if s.get('cancel_fee_pct') is not None else '—'} % "
                                               "(Vertragsangabe, keine automatische Berechnung · 仅为合同约定)"))
    d.kv(facts)
    w = r.get("wms") or {"has_data": False}
    d.para("Lagerkennzahlen (WMS) / WMS 仓内指标", "h", 1)
    if w["has_data"]:
        d.table(["Kennzahl / 指标", "Basis / 依据", "Ist / 实际", "Ziel / 目标", "Ergebnis / 结果"],
                [[f"{v['label_de']}\n{v['label']}", v["basis"], _cell(v, "actual"), _cell(v, "target"), result(v)] for v in w["kpis"]],
                [46, 62, 24, 24, 24], right_cols=(2, 3))
        d.para(f"Monatswerte = Summe der Tageszähler ÷ Summe der Tagesnenner ({w['days_count']} Tage aus dem WMS). "
               f"WMS-Störungen {w['exceptions']['opened']}" + (": " + ", ".join(f"{c['label']} {c['count']}" for c in w["exceptions"]["by_category"]) if w["exceptions"]["by_category"] else "")
               + ". 月度值 = 各天分子之和 ÷ 分母之和。", "small")
    else:
        d.para("Kein WMS angebunden oder keine WMS-Daten in diesem Monat. " + WMS_NONE_TEXT, "base", 2)
    if k["late_jobs"]:
        d.para("Verspätete Aufträge / 超时任务", "h", 1)
        d.table(["Auftrag", "Bezeichnung", "Referenz", "Verspätung (min)"],
                [[j["job_no"], j["title"], j.get("reference_no") or "", str(j["late_minutes"])] for j in k["late_jobs"]], [35, 70, 45, 30], right_cols=(3,))
    d.para("Tageswerte / 每日", "h", 1)
    if hides_hours(r):
        d.table(["Tag", "Aufträge", "pünktlich", "Menge", "Leistung", "Fehler"],
                [[de_date(x["day"]), str(x["jobs_done"]), _pct(x["on_time_rate"]), _num(x["qty"]), _num(x["op_qty"]), _num(x["error_qty"])]
                 for x in r["days"]] or [["—", "", "", "", "", ""]],
                [30, 28, 28, 30, 30, 34], right_cols=(1, 2, 3, 4, 5))
        sources_de, sources_zh = "Auftrags- und Leistungsdaten", "派工与作业记录"
    else:
        d.table(["Tag", "Aufträge", "pünktlich", "Menge", "Leistung", "Fehler", "Std. Auftrag", "Std. Anwes."],
                [[de_date(x["day"]), str(x["jobs_done"]), _pct(x["on_time_rate"]), _num(x["qty"]), _num(x["op_qty"]), _num(x["error_qty"]),
                  _num(x["job_hours"]), _num(x["clock_hours"])] for x in r["days"]] or [["—", "", "", "", "", "", "", ""]],
                [24, 20, 22, 22, 22, 18, 26, 26], right_cols=(1, 2, 3, 4, 5, 6, 7))
        sources_de, sources_zh = "Auftrags-, Leistungs- und Zeitdaten", "派工、作业记录与打卡"
    d.para(f"Automatisch erstellt am {de_date(r['generated_at'][:10])} aus den {sources_de} des Systems "
           f"({company.get('company_name') or ''}). {deemed_text_de(r)} (SLA-Anlage, Ziff. 2.1).", "small")
    d.story.append(P(f"自动生成，数据来自系统的{sources_zh}；{deemed_text_zh(r)}。", "small"))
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
