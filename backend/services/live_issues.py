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
- staff_gap (services/staffing_gap): at the present pace the site's jobs will not be done in time — how many people are
  short from now; the site leads are told at once (once a day per site), so the relief is called while it can still come
- 到点必须下班 (services/shift_limits, owner 2026-11-18), on the working time of the day (punched breaks are not
  counted): relief_due (9 h: the site leads arrange the relief, told at once) / long_shift (9.5 h: the worker's phone is
  told by when to clock out) / long_shift_limit (10 h, § 3 ArbZG: realtime, site leads and operations director told at
  once) / overtime_case (15 min past the limit and still clocked in: a case in the site manager's name, which stays
  open until the reason is written — STICKY) / short_rest (first clock-in less than 11 h after the last clock-out,
  § 5 ArbZG: realtime, told at once). This replaces 1.9's 「near the limit is not pushed within the shift」.
- no_show (services/relief): somebody accepted a relief shift and has not clocked in 15 min after its start (realtime,
  site leads told at once)
- no_break (6 h without a break pause, § 4 ArbZG; not at warehouses that run a WMS, where the work and its pauses are
  not recorded in HR)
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
    "staff_gap": "人手缺口", "no_show": "替岗未到",
    "relief_due": "安排接班", "long_shift": "工时接近上限", "long_shift_limit": "已到每日 10 小时上限",
    "overtime_case": "超时未下班", "short_rest": "休息不足 11 小时", "no_break": "超 6 小时未休息",
    "missing_clock_out": "漏打下班卡", "ops_unmatched": "作业记录未匹配员工", "feed_silent": "数据中断",
}
# 1.9: only blocking problems are pushed and escalated within the shift. The names reserved for the blocking rules of
# later items (not on the nomination letter, AÜG workers at a struck site, Werk shift without a lead, work without a
# placement, safety, no-show 15 min after the planned start) are listed so that they land in this tier when added.
REALTIME_CATEGORIES = {"long_shift_limit", "overtime_case", "short_rest", "not_nominated", "strike_aueg", "no_shift_lead",
                       "unplaced_work", "safety", "no_show"}
# told the moment they are found (scan → _announce), not after the escalation delay
ANNOUNCED_CATEGORIES = {"relief_due", "staff_gap", "long_shift", "long_shift_limit", "overtime_case", "short_rest", "no_show"}
# a case, not a state: it does not close itself when the person has clocked out — the site manager closes it with the
# written reason (routers/work_jobs.act_on_issue)
STICKY_CATEGORIES = {"overtime_case"}
CASE_ROLES = {"admin", "warehouse_manager", "wh", "mgr", "regional_manager", "operations_director"}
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
    today = datetime.now(_tz()).date()
    from backend.services import staffing_gap
    for site in staffing_gap.site_gaps(db, now):
        add(f"staff_gap:{site['warehouse_code']}:{today}", "staff_gap", "warn", site["warehouse_code"],
            f"人手缺口：还缺 {site['people_short']} 人",
            f"照现在的进度，{len(site['jobs'])} 个任务到 {hhmm(site['until'])} 干不完，还差 {site['short_hours']:g} 个工时：现在叫人还来得及")
    from backend.services import relief
    for request, offer, employee in relief.no_shows(db, now):
        add(f"no_show:relief:{offer.id}", "no_show", "bad", request.warehouse_code, "替岗的人没到",
            f"接了 {hhmm(request.start_at)}–{hhmm(request.end_at)} 的临时班，开始 15 分钟后还没有打上班卡：打电话问一下，来不了就再要人",
            person=employee.name, employee_id=employee.id)
    # people on site: last clock event per employee in the last two days
    last: dict[int, ClockEvent] = {}
    for e in db.scalars(select(ClockEvent).where(ClockEvent.voided_at.is_(None), ClockEvent.work_date >= today - timedelta(days=1))
                        .order_by(ClockEvent.employee_id, ClockEvent.work_date, ClockEvent.order_key)).all():
        last[e.employee_id] = e
    from backend.services.org import exempt_employee_ids
    for emp_id in exempt_employee_ids(db, list(last)):   # 组织层级: 董事长 / CEO are not subject to time recording
        last.pop(emp_id, None)
    on_site = {emp_id: e for emp_id, e in last.items() if e.clock_type == "in"}
    from backend.services import shift_limits, shifts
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
            # 到点必须下班: the day's working time (punched breaks not counted) against the daily limit. The key is the
            # shift's first clock-in, so a break or a 换包 does not make a new finding (and no second message).
            day = shift_limits.status(db, emp_id, now, e.work_date)
            worked = day["worked_hours"] if day else hours
            limit = shift_limits.daily_limit()
            anchor, began = (start.id, start.clock_time[:5]) if start is not None else (e.id, e.clock_time[:5])
            leave = shift_limits.local_hhmm(day["must_leave_at"]) if day else ""
            if worked >= limit:
                add(f"long_shift_limit:{anchor}", "long_shift_limit", "bad", e.warehouse_code, f"已到每日 {limit:g} 小时上限",
                    f"{began} 上班，已工作 {worked:.1f} 小时：现在必须下班，活交给接班的人", person=name, employee_id=emp_id)
                if worked >= limit + shift_limits.CASE_AFTER.total_seconds() / 3600:
                    add(f"overtime_case:{anchor}", "overtime_case", "bad", e.warehouse_code, "超时未下班",
                        f"{e.work_date} {began} 上班，已工作 {worked:.1f} 小时，过了 {limit:g} 小时上限还没有下班。"
                        "驻仓经理写明为什么没有按时换下来", person=name, employee_id=emp_id)
            elif worked >= shift_limits.warn_at():
                add(f"long_shift:{anchor}", "long_shift", "warn", e.warehouse_code, f"工时接近每日 {limit:g} 小时上限",
                    f"{began} 上班，已工作 {worked:.1f} 小时，最晚 {leave} 下班", person=name, employee_id=emp_id)
            elif worked >= shift_limits.relief_at():
                add(f"relief_due:{anchor}", "relief_due", "warn", e.warehouse_code, "安排接班",
                    f"{began} 上班，已工作 {worked:.1f} 小时，最晚 {leave} 必须下班：现在安排接班的人", person=name, employee_id=emp_id)
            if day and day["rest_short"] and now < day["rest_ok_at"]:
                add(f"short_rest:{anchor}", "short_rest", "bad", e.warehouse_code, f"休息不足 {shift_limits.rest_minimum():g} 小时就上班",
                    f"{began} 上班，离上一班下班只有 {day['rest_hours']:g} 小时（§ 5 ArbZG）："
                    f"{shift_limits.local_hhmm(day['rest_ok_at'])} 以前不能派工，请让他下班休息", person=name, employee_id=emp_id)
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


_WORKER_TEXT = {   # the worker reads the message in the language of the account (others: English)
    "zh": ("请在 {leave} 前下班", "你今天已经工作 {worked} 小时。法律规定每天最多工作 {limit} 小时：请在 {leave} 前交接并打下班卡。"),
    "de": ("Bitte bis {leave} ausstempeln", "Du hast heute schon {worked} Stunden gearbeitet. Gesetzlich sind höchstens {limit} Stunden am Tag erlaubt: bitte bis {leave} übergeben und ausstempeln."),
    "en": ("Please clock out by {leave}", "You have worked {worked} hours today. The law allows at most {limit} hours a day: please hand over and clock out by {leave}."),
    "ar": ("يرجى تسجيل الخروج قبل {leave}", "لقد عملت اليوم {worked} ساعة. يسمح القانون بـ {limit} ساعات في اليوم كحد أقصى: يرجى تسليم العمل وتسجيل الخروج قبل {leave}."),
}


def _site_managers(db: Session, issue: LiveIssue) -> list:
    return [u for u in site_leads(db, issue) if u.role == "warehouse_manager"]


def _tell_leads(db: Session, issue: LiveIssue, extra: str = "", urgent: bool = False) -> None:
    """The site leads now (HR for an office clock point), naming the person; the team chat too."""
    label = CATEGORY_LABELS.get(issue.category, issue.category)
    who = f"{issue.person}（{issue.warehouse_code or '—'}）" if issue.person else f"{issue.warehouse_code or '—'}：{issue.title}"
    body = f"{issue.person + '：' if issue.person else ''}{issue.detail or ''}。" + (f"\n{extra}" if extra else "")
    message = dict(sender="system", sender_display="问题监控", subject=f"[{label}] {who}"[:200], body=body, msg_type="alert",
                   priority="urgent" if urgent else "high")
    from backend.services.org import office_codes
    if (issue.warehouse_code or "").upper() in office_codes(db):
        db.add(SystemMessage(recipient_role="hr", **message))
    else:
        for u in site_leads(db, issue):
            db.add(SystemMessage(recipient=u.username, **message))
    from backend.services.notify import push_channels
    push_channels(db, f"【问题监控·{label}】{who}\n{body}")


def _announce(db: Session, issue: LiveIssue) -> None:
    """到点必须下班 / 替岗: who is told the moment the finding appears (once per finding)."""
    from backend.services import shift_limits
    label = CATEGORY_LABELS.get(issue.category, issue.category)
    who = f"{issue.person or ''}（{issue.warehouse_code or '—'}）"
    if issue.category in ("relief_due", "staff_gap"):
        _tell_leads(db, issue, "在「现场派工」里点「要人」：系统先问愿意接临时班的自有员工。")
    elif issue.category == "long_shift":
        employee = db.get(Employee, issue.employee_id) if issue.employee_id else None
        account = db.get(User, employee.user_id) if employee is not None and employee.user_id else None
        state = shift_limits.status(db, employee.id, utcnow()) if employee is not None else None
        if account is not None and account.is_active and state is not None and state["must_leave_at"] is not None:
            subject, body = _WORKER_TEXT.get(account.lang or "zh") or _WORKER_TEXT["en"]
            values = {"leave": shift_limits.local_hhmm(state["must_leave_at"]), "worked": f"{state['worked_hours']:.1f}",
                      "limit": f"{state['limit_hours']:g}"}
            db.add(SystemMessage(sender="system", sender_display="问题监控", recipient=account.username, msg_type="alert",
                                 priority="high", subject=subject.format(**values)[:200], body=body.format(**values)))
    elif issue.category in ("long_shift_limit", "short_rest", "no_show"):
        _tell_leads(db, issue, urgent=True)      # now, not after 15 minutes
        issue.escalation = 1
        from backend.services.org import office_codes
        if issue.category == "long_shift_limit" and (issue.warehouse_code or "").upper() not in office_codes(db):
            db.add(SystemMessage(sender="system", sender_display="问题监控", recipient_role="operations_director", msg_type="alert",
                                 priority="urgent", subject=f"[{label}] {who}"[:200], body=f"{issue.person or ''}：{issue.detail or ''}"))
    elif issue.category == "overtime_case":
        managers = _site_managers(db, issue)
        issue.escalation = 1                     # told now; unanswered after 45 minutes it goes up (scan)
        issue.owner = "、".join(u.display_name or u.username for u in managers)[:100] or None
        body = (f"{issue.person or ''}：{issue.detail or ''}。\n这个案件记在你名下：到「问题监控」点「处理完」，"
                "写明为什么没有按时换下来、以后怎么避免。写了原因才能关闭。")
        for u in managers:
            db.add(SystemMessage(sender="system", sender_display="问题监控", recipient=u.username, msg_type="task", priority="urgent",
                                 subject=f"[{label}] {who}：请写明原因"[:200], body=body))
        if not managers:   # a site without a manager: the operations director takes it
            db.add(SystemMessage(sender="system", sender_display="问题监控", recipient_role="operations_director", msg_type="task",
                                 priority="urgent", subject=f"[{label}] {who}：这个仓库没有驻仓经理"[:200], body=body))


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
    from backend.services import relief
    relief.expire(db, now)     # relief requests whose shift is over
    current = {f["key"]: f for f in findings(db, now)}
    rows = {r.key: r for r in db.scalars(select(LiveIssue).where(LiveIssue.key.in_(list(current) or ["-"]))).all()}
    for key, f in current.items():
        row = rows.get(key)
        if row is None:
            row = LiveIssue(**f, status="open", first_seen=now, last_seen=now)
            db.add(row)
            if row.category in ANNOUNCED_CATEGORIES:
                _announce(db, row)
            continue
        if row.status == "auto_closed":  # came back
            row.status, row.first_seen, row.escalation, row.closed_at, row.closed_by = "open", now, 0, None, None
        row.last_seen, row.severity, row.title, row.detail, row.person, row.employee_id = now, f["severity"], f["title"], f["detail"], f["person"], f["employee_id"]
    for row in db.scalars(select(LiveIssue).where(LiveIssue.status.in_(["open", "acked"]))).all():
        if row.key not in current and row.category not in STICKY_CATEGORIES:   # a sticky case stays until closed with the reason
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


_LIVE_ISSUES_LOCK_ID = 497782013


def start_monitor_loop(interval_seconds: int = 60, stop_event=None):
    """Find problems and escalate unhandled ones every minute, whether or not anyone has the monitor open."""
    import threading
    global _LOOP_STARTED
    stop = stop_event or threading.Event()
    if _LOOP_STARTED:
        return stop
    _LOOP_STARTED = True

    def loop():
        from backend.database import SessionLocal
        from backend.services.pg_lock import try_advisory_lock
        while not stop.is_set():
            try:
                with try_advisory_lock(_LIVE_ISSUES_LOCK_ID) as acquired:
                    if acquired:
                        with SessionLocal() as db:
                            scan(db, force=True)
            except Exception as exc:  # never kill the process over the monitor
                print(f"⚠ problem monitor loop failed: {type(exc).__name__}: {exc}")
            stop.wait(interval_seconds)

    threading.Thread(target=loop, name="yb-live-issues", daemon=True).start()
    return stop
