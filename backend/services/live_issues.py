"""Problem monitor: rules over the live data. Each finding is upserted by key; findings whose cause is
gone close themselves.

Three tiers (master plan 1.9, K7):
- realtime: blocking problems only (REALTIME_CATEGORIES). Unacknowledged ones are escalated by system message
  (15 min: site manager and team leader of the warehouse; 45 min: regional manager and operations director).
- shift_end: everything else. Listed in the monitor (the 收班清单); escalated to the site leads only when still
  open after two days (D+2), never within the shift.
- weekly: counts per week × warehouse × category, without names (weekly_report).

There is no person-level activity rule: being on site without a job is not a finding and nothing about it is
stored per person. The dispatch view shows who has arrived and has no job yet, live, without history.

Rules
- job_overdue (bad) / job_risk / job_stalled / job_unstaffed: active jobs against their time limit
- long_shift (9.5 h, warn) / long_shift_limit (10 h, § 3 ArbZG: realtime) / no_break (6 h without a break pause,
  § 4 ArbZG; not at warehouses that run a WMS, where the work and its pauses are not recorded in HR)
- missing_clock_out (bad): clocked in 14+ h ago and never out
- ops_unmatched: today's operation records that could not be matched to an employee (data break)
- feed_silent (bad): a WMS / client feed with open jobs sent nothing for 20 min (data break)"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from backend.models.clock import ClockEvent
from backend.models.employee import Employee
from backend.models.message import SystemMessage
from backend.models.operation import IngestSource, OperationLog
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.models.work_job import LiveIssue, WorkJob, WorkSession
from backend.services.work_jobs import job_view, utcnow

LOCAL_TZ = None  # set lazily from the clock router to avoid an import cycle
CATEGORY_LABELS = {
    "job_overdue": "任务超时", "job_risk": "任务有超时风险", "job_stalled": "任务停滞", "job_unstaffed": "任务无人开工",
    "long_shift": "工时接近上限", "long_shift_limit": "已到每日 10 小时上限", "no_break": "超 6 小时未休息",
    "missing_clock_out": "漏打下班卡", "ops_unmatched": "作业记录未匹配员工", "feed_silent": "数据中断",
}
# 1.9: only blocking problems are pushed and escalated within the shift. The names reserved for the blocking rules of
# later items (not on the nomination letter, AÜG workers at a struck site, Werk shift without a lead, work without a
# placement, safety, no-show 15 min after the planned start) are listed so that they land in this tier when added.
REALTIME_CATEGORIES = {"long_shift_limit", "not_nominated", "strike_aueg", "no_shift_lead", "unplaced_work", "safety",
                       "no_show"}
SHIFT_END_ESCALATION = timedelta(days=2)
RETIRED_CATEGORIES = ("idle",)  # person-level activity findings: removed with their stored rows


def tier_of(category: str) -> str:
    return "realtime" if category in REALTIME_CATEGORIES else "shift_end"
_last_scan: Optional[datetime] = None


def _tz():
    global LOCAL_TZ
    if LOCAL_TZ is None:
        from backend.routers.clock import OPERATIONAL_TIMEZONE
        LOCAL_TZ = OPERATIONAL_TIMEZONE
    return LOCAL_TZ


def _clock_utc(event: ClockEvent) -> datetime:
    local = datetime.combine(event.work_date, datetime.strptime(str(event.clock_time)[:8], "%H:%M:%S").time(), tzinfo=_tz())
    return local.astimezone(timezone.utc).replace(tzinfo=None)


def findings(db: Session, now: datetime) -> list[dict]:
    out: list[dict] = []

    def add(key, category, severity, warehouse, title, detail="", person=None, job_id=None, employee_id=None):
        out.append({"key": key, "category": category, "severity": severity, "warehouse_code": warehouse,
                    "title": title, "detail": detail, "person": person, "job_id": job_id, "employee_id": employee_id})

    hhmm = lambda dt: dt.replace(tzinfo=timezone.utc).astimezone(_tz()).strftime("%H:%M") if dt else ""  # noqa: E731
    active = db.scalars(select(WorkJob).where(WorkJob.status.in_(["open", "in_progress", "paused"]))).all()
    for job in active:
        v = job_view(db, job, now)
        name = f"{job.title}" + (f"（{job.reference_no}）" if job.reference_no and job.reference_no not in job.title else "")
        progress = f"进度 {int((v['progress'] or 0) * 100)}%" if v["progress"] is not None else f"已做 {v['done_qty']:g}"
        if v["risk"] == "overdue":
            add(f"job_overdue:{job.id}", "job_overdue", "bad", job.warehouse_code, f"超时：{name}", f"截止 {hhmm(datetime.fromisoformat(v['due_at'][:-1]))} · {progress} · {v['crew_working']} 人在做", job_id=job.id)
        elif v["risk"] == "risk":
            add(f"job_risk:{job.id}", "job_risk", "warn", job.warehouse_code, f"可能超时：{name}", f"{progress} · 已用时间 {int((v['time_used'] or 0) * 100)}%", job_id=job.id)
        elif v["risk"] == "stalled":
            add(f"job_stalled:{job.id}", "job_stalled", "warn", job.warehouse_code, f"停滞：{name}", f"已 {v['idle_minutes']} 分钟没人在做 · {progress}", job_id=job.id)
        if job.status == "open" and v["crew_working"] == 0 and v["due_at"]:
            due = datetime.fromisoformat(v["due_at"][:-1])
            if due - now < timedelta(minutes=30):
                add(f"job_unstaffed:{job.id}", "job_unstaffed", "bad" if due < now else "warn", job.warehouse_code,
                    f"还没人开工：{name}", f"截止 {hhmm(due)}", job_id=job.id)
    # people on site: last clock event per employee in the last two days
    today = datetime.now(_tz()).date()
    last: dict[int, ClockEvent] = {}
    for e in db.scalars(select(ClockEvent).where(ClockEvent.voided_at.is_(None), ClockEvent.work_date >= today - timedelta(days=1))
                        .order_by(ClockEvent.employee_id, ClockEvent.work_date, ClockEvent.order_key)).all():
        last[e.employee_id] = e
    from backend.services.org import exempt_employee_ids
    for emp_id in exempt_employee_ids(db, list(last)):   # 组织层级: 董事长 / CEO are not subject to time recording
        last.pop(emp_id, None)
    on_site = {emp_id: e for emp_id, e in last.items() if e.clock_type == "in"}
    from backend.services import shifts
    for emp_id, e in last.items():   # 1.1: a break that never ended is a 「漏打下班卡」
        if shifts.is_break(e) and shifts.state(db, emp_id, now.replace(tzinfo=timezone.utc))["state"] == "missing_clock_out":
            add(f"missing_clock_out:{e.id}", "missing_clock_out", "bad", e.warehouse_code, "漏打下班卡（休息后没回来）",
                f"{e.work_date} {e.clock_time[:5]} 开始休息后没有再打上班卡，也没有下班卡", employee_id=emp_id)
    if on_site:
        people = {p.id: p for p in db.scalars(select(Employee).where(Employee.id.in_(list(on_site)))).all()}
        wms_sites = {w.code for w in db.scalars(select(Warehouse).where(Warehouse.wms_mode.is_not(None),
                                                                        Warehouse.wms_mode != "none")).all()}
        sessions = db.scalars(select(WorkSession).where(WorkSession.employee_id.in_(list(on_site)),
                                                        WorkSession.started_at >= now - timedelta(hours=20))).all()
        for emp_id, e in on_site.items():
            start = shifts.shift_start(db, e)   # 1.1: the shift's own start (a break or 换包 does not restart it)
            since = shifts.started_at(db, e) or _clock_utc(start)
            name = people[emp_id].name if emp_id in people else f"#{emp_id}"
            mine = [s for s in sessions if s.employee_id == emp_id and s.started_at >= since - timedelta(minutes=1)]
            hours = (now - since).total_seconds() / 3600
            if hours >= 14:
                add(f"missing_clock_out:{e.id}", "missing_clock_out", "bad", e.warehouse_code, "漏打下班卡", f"{e.work_date} {e.clock_time[:5]} 上班后一直没有下班打卡", person=name, employee_id=emp_id)
                continue
            if hours >= 10:
                add(f"long_shift_limit:{e.id}", "long_shift_limit", "bad", e.warehouse_code, "已到每日 10 小时上限",
                    f"{e.clock_time[:5]} 上班，已 {hours:.1f} 小时", person=name, employee_id=emp_id)
            elif hours >= 9.5:
                add(f"long_shift:{e.id}", "long_shift", "warn", e.warehouse_code, "工时接近每日 10 小时上限",
                    f"{e.clock_time[:5]} 上班，已 {hours:.1f} 小时", person=name, employee_id=emp_id)
            # § 4 ArbZG reminder from HR's own job sessions: meaningless where the work runs in a WMS (1.9)
            if hours >= 6 and e.warehouse_code not in wms_sites and not any(s.pause_reason == "break" for s in mine):
                add(f"no_break:{e.id}", "no_break", "warn", e.warehouse_code, "超过 6 小时未登记休息", f"{e.clock_time[:5]} 上班，已 {hours:.1f} 小时", person=name, employee_id=emp_id)
    # data breaks
    for code, n in db.execute(select(OperationLog.warehouse_code, func.count(OperationLog.id)).where(
            OperationLog.status == "unmatched", OperationLog.work_date == today).group_by(OperationLog.warehouse_code)).all():
        add(f"ops_unmatched:{code}:{today}", "ops_unmatched", "warn", code, f"{n} 条作业记录未匹配到员工", "检查工号映射，否则这些作业不计入工资")
    wms_sites = {j.warehouse_code for j in active if j.source == "wms"}
    for src in db.scalars(select(IngestSource).where(IngestSource.enabled.is_(True))).all():
        code = (src.default_warehouse or "").strip().upper()
        if code in wms_sites and src.last_used_at and now - src.last_used_at > timedelta(minutes=20):
            add(f"feed_silent:{src.id}", "feed_silent", "bad", code, f"{src.name} 已 {int((now - src.last_used_at).total_seconds() // 60)} 分钟没有数据",
                "有进行中的 WMS 任务，但没有收到扫描或任务更新：检查网络或 WMS")
    return out


def site_leads(db: Session, issue: LiveIssue) -> list:
    """Who runs this site by appointment (or by the account's warehouse binding): its warehouse
    managers, and the team leaders whose work package the problem is about."""
    from backend.services.access import site_warehouse_codes, team_leader_scope
    out = []
    for u in db.scalars(select(User).where(User.is_active.is_(True), User.role.in_(["warehouse_manager", "team_leader"]))).all():
        codes = site_warehouse_codes(db, u)
        if codes is not None and issue.warehouse_code not in codes:
            continue
        scope = team_leader_scope(db, u)
        if scope is not None:
            job = db.get(WorkJob, issue.job_id) if issue.job_id else None
            if not ((job and job.work_package_id in scope["packages"]) or issue.employee_id in scope["employee_ids"]):
                continue
        out.append(u)
    return out


def _notify(db: Session, issue: LiveIssue, level: int) -> None:
    label = CATEGORY_LABELS.get(issue.category, issue.category)
    body = f"{issue.title}\n{issue.detail or ''}\n仓库 {issue.warehouse_code or '—'} · 发现于 {issue.first_seen:%H:%M} UTC，仍未处理。请到「问题监控」认领。"
    from backend.services.org import office_codes
    if (issue.warehouse_code or "").upper() in office_codes(db):
        # 组织层级: an office clock point has no site leads and is no region's business — HR follows office staff's time
        db.add(SystemMessage(sender="system", sender_display="问题监控", recipient_role="hr",
                             subject=f"[{'升级·' if level > 1 else ''}{label}] {issue.title}"[:200], body=body, msg_type="alert",
                             priority="urgent" if level > 1 else "high"))
    elif level == 1:
        for u in site_leads(db, issue):
            db.add(SystemMessage(sender="system", sender_display="问题监控", recipient=u.username, subject=f"[{label}] {issue.title}"[:200],
                                 body=body, msg_type="alert", priority="high"))
    else:
        for role in ("regional_manager", "operations_director"):
            db.add(SystemMessage(sender="system", sender_display="问题监控", recipient_role=role, subject=f"[升级·{label}] {issue.title}"[:200],
                                 body=body, msg_type="alert", priority="urgent"))
    # the team chat (飞书 / 企业微信) too: the site manager may not have the system open
    from backend.services.notify import push_channels
    push_channels(db, f"{'【升级】' if level > 1 else ''}【问题监控·{label}】{issue.title}\n{body}")


def invalidate() -> None:
    """A job or shift changed: the next look at the monitor recomputes instead of waiting for the 20 s cache."""
    global _last_scan
    _last_scan = None


def scan(db: Session, force: bool = False) -> None:
    """Upsert the current findings, close what is gone, escalate what nobody picked up. At most every 20 s."""
    global _last_scan
    now = utcnow()
    if not force and _last_scan and now - _last_scan < timedelta(seconds=20):
        return
    _last_scan = now
    # 1.9: no person-level activity history — retired rules' rows are deleted, not kept as closed history
    if db.scalar(select(func.count(LiveIssue.id)).where(LiveIssue.category.in_(RETIRED_CATEGORIES))):
        db.execute(delete(LiveIssue).where(LiveIssue.category.in_(RETIRED_CATEGORIES)))
    current = {f["key"]: f for f in findings(db, now)}
    rows = {r.key: r for r in db.scalars(select(LiveIssue).where(LiveIssue.key.in_(list(current) or ["-"]))).all()}
    for key, f in current.items():
        row = rows.get(key)
        if row is None:
            db.add(LiveIssue(**f, status="open", first_seen=now, last_seen=now))
            continue
        if row.status == "auto_closed":  # came back
            row.status, row.first_seen, row.escalation, row.closed_at, row.closed_by = "open", now, 0, None, None
        row.last_seen, row.severity, row.title, row.detail, row.person, row.employee_id = now, f["severity"], f["title"], f["detail"], f["person"], f["employee_id"]
    for row in db.scalars(select(LiveIssue).where(LiveIssue.status.in_(["open", "acked"]))).all():
        if row.key not in current:
            row.status, row.closed_at, row.closed_by = "auto_closed", now, "系统（原因已消失）"
        elif row.status == "open":
            age = now - row.first_seen
            if tier_of(row.category) == "realtime":
                if row.escalation < 1 and age >= timedelta(minutes=15):
                    row.escalation = 1
                    _notify(db, row, 1)
                if row.escalation < 2 and age >= timedelta(minutes=45):
                    row.escalation = 2
                    _notify(db, row, 2)
            elif row.escalation < 1 and age >= SHIFT_END_ESCALATION:  # 收班清单: D+2, site leads only
                row.escalation = 1
                _notify(db, row, 1)
    db.commit()


def weekly_report(db: Session, weeks: int, codes: Optional[set] = None) -> list[dict]:
    """1.9 weekly tier: how many problems per ISO week × warehouse × category, and how many stayed open longer than a
    day. Trends only — no names, no employee ids."""
    since = utcnow() - timedelta(weeks=weeks)
    out: dict[tuple, dict] = {}
    for r in db.scalars(select(LiveIssue).where(LiveIssue.first_seen >= since)).all():
        if codes is not None and r.warehouse_code not in codes:
            continue
        year, week, _ = r.first_seen.isocalendar()
        key = (f"{year}-W{week:02d}", r.warehouse_code or "", r.category)
        row = out.setdefault(key, {"week": key[0], "warehouse_code": key[1], "category": r.category,
                                   "category_label": CATEGORY_LABELS.get(r.category, r.category),
                                   "tier": tier_of(r.category), "count": 0, "open_over_a_day": 0})
        row["count"] += 1
        end = r.closed_at or utcnow()
        if end - r.first_seen > timedelta(days=1):
            row["open_over_a_day"] += 1
    return sorted(out.values(), key=lambda x: (x["week"], x["warehouse_code"], x["category"]), reverse=True)


_LOOP_STARTED = False


def start_monitor_loop(interval_seconds: int = 60) -> None:
    """Find problems and escalate unhandled ones every minute, whether or not anyone has the monitor open."""
    import threading
    import time
    global _LOOP_STARTED
    if _LOOP_STARTED:
        return
    _LOOP_STARTED = True

    def loop():
        from backend.database import SessionLocal
        while True:
            try:
                with SessionLocal() as db:
                    scan(db, force=True)
            except Exception as exc:  # never kill the process over the monitor
                print(f"⚠ problem monitor loop failed: {type(exc).__name__}: {exc}")
            time.sleep(interval_seconds)

    threading.Thread(target=loop, name="yb-live-issues", daemon=True).start()
