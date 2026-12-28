"""Statutory duties the agents watch (owner, 2026-12-27: 「hr的合规这块要继续加强」). Read-only, like every agent check: a
finding informs the person who has to act; nothing here refuses, changes or deletes a working-time record.

Working time (everybody who works on our sites — for temporary workers lent to us the working-time rules bind us as the
hirer too, § 11 Abs. 6 AÜG):
· average        § 3 S. 2 ArbZG: at most 8 h per working day on average over 24 weeks. Working days are Monday to Saturday
                 without public holidays; holidays and days of leave do not lower the average (BVerwG 09.05.2018 – 8 C 13.17).
· night average  § 6 Abs. 2 ArbZG: night workers the same within 4 weeks.
· rest day       § 11 Abs. 3 ArbZG: a work-free Werktag within 2 weeks (Sunday) / 8 weeks (holiday on a Werktag), before or
                 after. Any Werktag without work counts (also one that is free anyway, BAG 12.12.2001 – 5 AZR 294/00).
· free Sundays   § 11 Abs. 1 ArbZG: at least 15 a year.
Own employees:
· entry steps    Sofortmeldung (§ 28a Abs. 4 SGB IV), the written notice to carry ID (§ 2a Abs. 2 SchwarzArbG), the notice of
                 § 45c AufenthG, the leaflet of § 11 Abs. 2 AÜG — tasks of the onboarding list (hr_management.ENTRY_STEPS).
· leaver report  § 4a Abs. 5 S. 3 Nr. 3 AufenthG: 4 weeks; with a Duldung 2 weeks (§§ 60c Abs. 5, 60d Abs. 3 AufenthG).
· BEM            § 167 Abs. 2 SGB IX: more than 6 weeks of incapacity within a year (counted again after the last BEM).
· night exam     § 6 Abs. 3 ArbZG: before the work and every 3 years, from 50 every year.
· mass dismissal § 17 KSchG: the notice to the Agentur für Arbeit has to come before the letters of dismissal.
A shift belongs to its work date, as everywhere in this system."""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import date, timedelta
from typing import Optional

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from backend.models.employee import Employee
from backend.models.hr_management import EmployeeOnboardingTask, StatutoryStep
from backend.models.personnel import LeaveRecord, PersonnelApproval
from backend.models.timesheet import Timesheet
from backend.services.agents import Context, Finding
from backend.services.labor_law import public_holidays

AVERAGE_DAYS, AVERAGE_LIMIT, AVERAGE_MIN_WERKTAGE = 24 * 7, 8.0, 48
NIGHT_DAYS, NIGHT_MIN_WERKTAGE = 28, 12
NIGHT_WORKER_DAYS = 48                       # § 2 Abs. 5 Nr. 2 ArbZG
NIGHT_MINUTES = 120                          # § 2 Abs. 4 ArbZG: more than two hours of 23:00–06:00
SUNDAY_WINDOW, HOLIDAY_WINDOW = 13, 55       # days before / after the day itself (2 and 8 weeks including it)
FREE_SUNDAYS, FREE_SUNDAYS_WARN = 15, 3
BEM_DAYS = 42
LEAVER_LOOK_BACK, LEAVER_LOOK_AHEAD = 60, 14
ENTRY_LOOK_BACK = 30                         # as hr_management.ENTRY_NEW_DAYS


def _who(e: Employee) -> str:
    return f"{e.name}（{e.emp_no}）"


def _own(e: Employee) -> bool:
    return (e.source_type or "own") == "own"


def _active(db: Session, ids=None) -> dict[int, Employee]:
    stmt = select(Employee).where(Employee.status == "active")
    if ids is not None:
        if not ids:
            return {}
        stmt = stmt.where(Employee.id.in_(list(ids)))
    return {e.id: e for e in db.scalars(stmt).all()}


def _site(e: Employee, **kw) -> Finding:
    """Working time is planned on the site: its manager gets it; without a site HR does."""
    code = (e.primary_warehouse or "").upper()
    if not _own(e):
        kw["detail"] += "\n这个人由外部公司雇用：排班在我们仓库，请调整后也告诉对方公司。"
    if code:
        return Finding(agent="site", handoff="排班在现场定，交给现场智能体去找驻仓经理", route=f"site:{code}", warehouse=code,
                       employee=e.id, **kw)
    return Finding(route="role:hr", employee=e.id, **kw)


def _holidays(start: date, end: date) -> set[date]:
    return {d for year in range(start.year, end.year + 1) for d in public_holidays(year)}


def _days(start: date, end: date):
    for n in range((end - start).days):
        yield start + timedelta(days=n)


def _leave_days(db: Session, ids, start: date, end: date, types: Optional[tuple] = None) -> dict[int, set[date]]:
    """Approved leave, day by day (start ≤ day < end)."""
    out: dict[int, set[date]] = defaultdict(set)
    if not ids:
        return out
    stmt = select(LeaveRecord.employee_id, LeaveRecord.start_date, LeaveRecord.end_date).where(
        LeaveRecord.employee_id.in_(list(ids)), LeaveRecord.status == "approved",
        LeaveRecord.start_date < end, LeaveRecord.end_date >= start)
    if types:
        stmt = stmt.where(LeaveRecord.leave_type.in_(types))
    for emp_id, first, last in db.execute(stmt).all():
        out[emp_id].update(_days(max(first, start), min(last + timedelta(days=1), end)))
    return out


def _worked(db: Session, start: date, end: date):
    """The conditions of recorded working time: rows not rejected, start ≤ day < end."""
    return (Timesheet.work_date >= start, Timesheet.work_date < end, Timesheet.approval_status != "rejected", Timesheet.hours > 0)


# ── working time ──────────────────────────────────────────────────────────────

def averages(db: Session, today: date, days: int, ids=None) -> dict[int, dict]:
    """employee id → {hours, werktage, average, full}: recorded hours per Werktag over the ``days`` before today, counted
    from the first recorded day when that is later; holidays and leave are left out of the working days."""
    start = today - timedelta(days=days)
    stmt = select(Timesheet.employee_id, func.sum(Timesheet.hours), func.min(Timesheet.work_date)).where(
        *_worked(db, start, today)).group_by(Timesheet.employee_id)
    if ids is not None:
        if not ids:
            return {}
        stmt = stmt.where(Timesheet.employee_id.in_(list(ids)))
    rows = [(i, float(h or 0), first) for i, h, first in db.execute(stmt).all() if i is not None]
    holidays = _holidays(start, today)
    werktage = [d for d in _days(start, today) if d.weekday() != 6 and d not in holidays]
    leave = _leave_days(db, [i for i, _h, _f in rows], start, today)
    out = {}
    for emp_id, hours, first in rows:
        count = sum(1 for d in werktage if d >= first and d not in leave[emp_id])
        if count:
            out[emp_id] = {"hours": round(hours, 1), "werktage": count, "average": hours / count,
                           "full": (first - start).days < 14}
    return out


def average_hours(db: Session, ctx: Context) -> list[Finding]:
    over = {i: a for i, a in averages(db, ctx.today, AVERAGE_DAYS).items()
            if a["average"] > AVERAGE_LIMIT + 0.005 and a["werktage"] >= AVERAGE_MIN_WERKTAGE}
    out = []
    for emp_id, e in _active(db, set(over)).items():
        a = over[emp_id]
        week = a["average"] * 6
        out.append(_site(
            e, key=f"law.average:{e.id}", title=f"{_who(e)}近 24 周平均每周工作超过 48 小时",
            detail=f"现在平均每周 {week:.1f} 小时（{a['hours']:g} 小时 ÷ {a['werktage']} 个工作日 × 6；周日、节假日和请假的天不算工作日）。"
                   "法律允许某天做到 10 小时，但 24 周平均下来每周不能超过 48 小时（ArbZG § 3）。"
                   "请从下周起少排几个小时或多排休息日，直到平均降下来。已经记录的工时照实保留，不要改。",
            severity="high" if a["full"] else "medium", href=f"/employees/{e.id}", due_days=3))
    return out


def _night_minutes(start: Optional[str], end: Optional[str]) -> int:
    """Minutes of a shift (HH:MM–HH:MM, over midnight when the end is not later) between 23:00 and 06:00."""
    try:
        a, b = (int(t[:2]) * 60 + int(t[3:5]) for t in (start, end))
    except (TypeError, ValueError):
        return 0
    if b <= a:
        b += 1440
    return sum(max(0, min(b, hi) - max(a, lo)) for lo, hi in ((0, 360), (1380, 1800), (2820, 3240)))


def night_workers(db: Session, today: date) -> dict[int, int]:
    """employee id → days with night work in the last 12 months, for those with at least 48 of them."""
    start = today - timedelta(days=365)
    minutes: dict[tuple[int, date], int] = defaultdict(int)
    for emp_id, day, begin, finish in db.execute(select(
            Timesheet.employee_id, Timesheet.work_date, Timesheet.start_time, Timesheet.end_time).where(
            *_worked(db, start, today), Timesheet.start_time.is_not(None), Timesheet.end_time.is_not(None),
            or_(Timesheet.end_time <= Timesheet.start_time, Timesheet.start_time < "06:00", Timesheet.end_time > "23:00"))).all():
        minutes[(emp_id, day)] += _night_minutes(begin, finish)
    count: dict[int, int] = defaultdict(int)
    for (emp_id, _day), n in minutes.items():
        count[emp_id] += n > NIGHT_MINUTES
    return {i: n for i, n in count.items() if n >= NIGHT_WORKER_DAYS and i is not None}


def night_average(db: Session, ctx: Context) -> list[Finding]:
    workers = night_workers(db, ctx.today)
    over = {i: a for i, a in averages(db, ctx.today, NIGHT_DAYS, set(workers)).items()
            if a["average"] > AVERAGE_LIMIT + 0.005 and a["werktage"] >= NIGHT_MIN_WERKTAGE}
    return [_site(e, key=f"law.night_average:{e.id}", title=f"{_who(e)}是夜班员工，近 4 周平均每周工作超过 48 小时",
                  detail=f"现在平均每周 {over[i]['average'] * 6:.1f} 小时。近 12 个月有 {workers[i]} 天夜班，满 48 天就算夜班员工："
                         "他们只有 4 周的平均期，不是 24 周（ArbZG § 6 Abs. 2）。请在接下来两周少排或多休。已经记录的工时照实保留，不要改。",
                  severity="high", href=f"/employees/{e.id}", due_days=3)
            for i, e in _active(db, set(over)).items()]


def missing_rest_days(worked: set[date], spill: set[date], since: date, today: date) -> list[tuple[date, date]]:
    """(day worked, deadline) of the Sundays and holidays on a Werktag without a free Werktag of their own. ``worked`` are the
    work dates, ``spill`` the days a shift of the evening before still ran into; only past days can be free. Every free
    day serves the open day with the earliest deadline (that order finds a day for as many as possible)."""
    holidays = _holidays(since, today)
    waiting = []
    for d in sorted(worked):
        if d.weekday() == 6:
            waiting.append((d, d + timedelta(days=SUNDAY_WINDOW), SUNDAY_WINDOW))
        elif d in holidays:
            waiting.append((d, d + timedelta(days=HOLIDAY_WINDOW), HOLIDAY_WINDOW))
    for free in _days(since, today):
        if free.weekday() == 6 or free in holidays or free in worked or free in spill:
            continue
        fits = [w for w in waiting if abs((free - w[0]).days) <= w[2]]
        if fits:
            waiting.remove(min(fits, key=lambda w: w[1]))
    return [(d, deadline) for d, deadline, _window in waiting]


def rest_days(db: Session, ctx: Context) -> list[Finding]:
    today = ctx.today
    load, look = today - timedelta(days=2 * HOLIDAY_WINDOW + 28), today - timedelta(days=HOLIDAY_WINDOW + 14)
    holidays = _holidays(load, today)
    special = [d for d in _days(look, today + timedelta(days=1)) if d.weekday() == 6 or d in holidays]
    ids = set(db.scalars(select(Timesheet.employee_id).where(*_worked(db, look, today + timedelta(days=1)),
                                                             Timesheet.work_date.in_(special)).distinct()).all())
    people = _active(db, ids)
    worked, spill = defaultdict(set), defaultdict(set)
    if people:
        for emp_id, day, begin, finish in db.execute(select(
                Timesheet.employee_id, Timesheet.work_date, Timesheet.start_time, Timesheet.end_time).where(
                Timesheet.employee_id.in_(list(people)), *_worked(db, load, today + timedelta(days=1)))).all():
            worked[emp_id].add(day)
            if begin and finish and finish <= begin and finish != "00:00":
                spill[emp_id].add(day + timedelta(days=1))
    out = []
    for emp_id, e in people.items():
        since = max(load, min(worked[emp_id]), e.join_date or load)   # before that nothing is known: no free day either
        rows = []
        for day, deadline in missing_rest_days(worked[emp_id], spill[emp_id], since, today):
            sunday = day.weekday() == 6
            left = (deadline - today).days
            if -14 <= left <= (6 if sunday else 14):
                rows.append((day, deadline, left, sunday))
        if not rows:
            continue
        late = [r for r in rows if r[2] < 0]
        first = min(rows, key=lambda r: r[1])
        title = (f"{_who(e)}周日 / 节假日上班后没有补休，期限已过" if late
                 else f"{_who(e)}周日 / 节假日上过班，{first[1].isoformat()} 前要补休一天")
        out.append(_site(
            e, key=f"law.rest_day:{e.id}", title=title,
            detail="\n".join(f"· {d.isoformat()}（{'周日' if s else '节假日'}）：补休期限 {due.isoformat()}" for d, due, _l, s in rows)
                   + "\n周日上班，前后两周内要有一个完全不上班的工作日（周一到周六）；节假日上班是八周（ArbZG § 11 Abs. 3）。"
                   + ("过期了也要尽快补一天，并记下原因。" if late else "请现在就在排班里空出一天。") + "已经记录的工时照实保留，不要改。",
            severity="high" if late else "medium", href=f"/employees/{e.id}", due_days=2))
    return out


def free_sundays(db: Session, ctx: Context) -> list[Finding]:
    year = ctx.today.year
    sundays = [d for d in _days(date(year, 1, 1), date(year + 1, 1, 1)) if d.weekday() == 6]
    limit = len(sundays) - FREE_SUNDAYS
    past = [d for d in sundays if d <= ctx.today]
    if len(past) < limit - FREE_SUNDAYS_WARN:
        return []
    counts = {i: n for i, n in db.execute(select(Timesheet.employee_id, func.count(func.distinct(Timesheet.work_date))).where(
        *_worked(db, date(year, 1, 1), ctx.today + timedelta(days=1)), Timesheet.work_date.in_(past))
        .group_by(Timesheet.employee_id)).all() if n >= limit - FREE_SUNDAYS_WARN}
    return [_site(e, key=f"law.free_sundays:{e.id}:{year}",
                  title=f"{_who(e)}{year} 年已经有 {counts[i]} 个周日上班" + ("，超过上限" if counts[i] > limit else "，快到上限"),
                  detail=f"每人每年至少 15 个周日不能上班（ArbZG § 11 Abs. 1），{year} 年最多 {limit} 个周日可以上班。剩下的周日请换人。"
                         "多班制仓库周日晚上才开工的，能不能算成周一的班（ArbZG § 9 Abs. 2），请问劳动法律师。",
                  severity="high" if counts[i] >= limit else "medium", href=f"/employees/{e.id}", due_days=3)
            for i, e in _active(db, set(counts)).items()]


# ── people coming and going ───────────────────────────────────────────────────

def entry_steps(db: Session, ctx: Context) -> list[Finding]:
    """New people whose statutory entry steps are not recorded: from the day before they start; a step that stands open in
    the list is kept in view however long ago the person started."""
    from backend.services.hr_management import ENTRY_STEPS, entry_step_codes, joined_on
    tasks: dict[int, dict[str, str]] = defaultdict(dict)
    for emp_id, code, status in db.execute(select(
            EmployeeOnboardingTask.employee_id, EmployeeOnboardingTask.task_code, EmployeeOnboardingTask.status).where(
            EmployeeOnboardingTask.task_code.in_(list(ENTRY_STEPS)))).all():
        tasks[emp_id][code] = status
    open_ids = [i for i, box in tasks.items() if "pending" in box.values()]
    out = []
    joined = func.coalesce(Employee.join_date, func.date(Employee.created_at))
    for e in db.scalars(select(Employee).where(Employee.status == "active", joined <= ctx.today + timedelta(days=1),
                                               or_(joined >= ctx.today - timedelta(days=ENTRY_LOOK_BACK),
                                                   Employee.id.in_(open_ids)))).all():
        have = tasks.get(e.id, {})
        codes = {code for code, _title, _how in entry_step_codes(db, e, ctx.today)} | set(have)
        missing = [ENTRY_STEPS[code] for code in ENTRY_STEPS
                   if code in codes and have.get(code) not in ("completed", "not_applicable")]
        if not missing or not _own(e):
            continue
        started = joined_on(e) <= ctx.today
        out.append(Finding(
            key=f"hr.entry:{e.id}", title=f"{_who(e)}{'已经入职' if started else '明天入职'}，还有 {len(missing)} 项法定手续没登记",
            detail="\n".join(f"· {title}：{how}" for title, how in missing)
                   + ("" if e.join_date else "\n档案里没有入职日期，先按建档日期算：请补填。")
                   + "\n办好后在「人事管理」这个人的「入职任务」里逐项选「已完成」；清单里没有这几项的，先点「初始化入职清单」。"
                     "证件告知签收后，驻仓经理也可以在「岗前准备」里登记。即时申报或证件告知没登记，第一次上班打卡会被拒。",
            route="role:hr", severity="high", employee=e.id, href="/hr-management", due_days=1))
    return out


LEAVER_PERMITS = {"residence_permit", "blue_card", "visa", "fiktion", "toleration", "other"}


def leaver_reports(db: Session, ctx: Context) -> list[Finding]:
    out = []
    for e in db.scalars(select(Employee).where(
            Employee.permit_type.in_(LEAVER_PERMITS), func.coalesce(Employee.source_type, "own") == "own",
            Employee.leave_date.is_not(None), Employee.leave_date >= ctx.today - timedelta(days=LEAVER_LOOK_BACK),
            Employee.leave_date <= ctx.today + timedelta(days=LEAVER_LOOK_AHEAD))).all():
        if _planned_end(db, e.id) or db.scalar(select(StatutoryStep.id).where(
                StatutoryStep.employee_id == e.id, StatutoryStep.step == "authority_report",
                StatutoryStep.done_on >= e.leave_date - timedelta(days=90)).limit(1)):
            continue
        weeks = 2 if e.permit_type == "toleration" else 4
        deadline = e.leave_date + timedelta(weeks=weeks)
        left = (deadline - ctx.today).days
        out.append(Finding(
            key=f"hr.leaver_report:{e.id}:{e.leave_date.isoformat()}",
            title=f"{_who(e)}离职（{e.leave_date.isoformat()}）：{deadline.isoformat()} 前要向外国人管理局报告",
            detail=f"许可是为工作发的、工作又提前结束的，雇主要在知道后 {weeks} 周内书面或在线告诉外国人管理局"
                   + ("（AufenthG § 60c Abs. 5、§ 60d Abs. 3）" if weeks == 2 else "（AufenthG § 4a Abs. 5）")
                   + "：姓名、国籍、哪天结束。许可不是为工作发的（例如家庭团聚、难民、学生）不用报。"
                     "报好了或确认不用报，在这里点「登记已办」。",
            route="role:hr", severity="high" if left <= 7 else "medium", employee=e.id, href=f"/employees/{e.id}",
            due_days=max(1, min(7, left))))
    return out


def _terminations(db: Session, *where) -> list[tuple[PersonnelApproval, dict]]:
    out = []
    for row in db.scalars(select(PersonnelApproval).where(PersonnelApproval.approval_type == "termination", *where)
                          .order_by(PersonnelApproval.id)).all():
        try:
            payload = json.loads(row.payload)
        except (TypeError, ValueError):
            continue
        if isinstance(payload, dict):
            out.append((row, payload))
    return out


def _planned_end(db: Session, employee_id: int) -> bool:
    """The employment ended as the fixed-term contract said — that is no early end."""
    rows = _terminations(db, PersonnelApproval.employee_id == employee_id, PersonnelApproval.executed_at.is_not(None))
    return bool(rows) and rows[-1][1].get("termination_type") == "befristung_ende"


def bem(db: Session, ctx: Context) -> list[Finding]:
    start = ctx.today - timedelta(days=364)
    end = ctx.today + timedelta(days=1)
    ill = {i: days for i, days in _leave_days(db, [e.id for e in _active(db).values() if _own(e)], start, end, ("krank",)).items()
           if len(days) > BEM_DAYS}
    last = dict(db.execute(select(StatutoryStep.employee_id, func.max(StatutoryStep.done_on)).where(
        StatutoryStep.step == "bem", StatutoryStep.employee_id.in_(list(ill))).group_by(StatutoryStep.employee_id)).all()) if ill else {}
    out = []
    for emp_id, e in _active(db, set(ill)).items():
        since = last.get(emp_id)
        if sum(1 for d in ill[emp_id] if since is None or d > since) <= BEM_DAYS:
            continue
        out.append(Finding(
            key=f"hr.bem:{e.id}", title=f"{_who(e)}：要书面提出「重返岗位谈话」（BEM）",
            detail="近 12 个月病假合计超过 6 周（42 个日历日，含周末）。雇主必须主动提出 BEM，本人可以不接受（SGB IX § 167 Abs. 2）。"
                   "邀请信用文书模板「BEM_EINLADUNG」，只下载寄给本人。"
                   "没提过就因病解约，在法庭上基本站不住。邀请里要写明目的、自愿、会用到哪些数据。不要问诊断，也不要在这里写病情。"
                   "发出邀请后在这里点「登记已办」；之后再病满 6 周会重新提醒。",
            route="role:hr", severity="medium", employee=e.id, href=f"/employees/{e.id}", due_days=7))
    return out


def night_exam_due(db: Session, today: date) -> list[Employee]:
    """Own night workers whose examination was never offered, or longer ago than § 6 Abs. 3 ArbZG allows."""
    workers = night_workers(db, today)
    people = [e for e in _active(db, set(workers)).values() if _own(e)]
    last = dict(db.execute(select(StatutoryStep.employee_id, func.max(StatutoryStep.done_on)).where(
        StatutoryStep.step == "night_exam").group_by(StatutoryStep.employee_id)).all())
    out = []
    for e in people:
        b = e.birth_date
        from_50 = b is not None and today.year - b.year - ((today.month, today.day) < (b.month, b.day)) >= 50
        offered = last.get(e.id)
        if offered is None or offered <= today - timedelta(days=365 if from_50 else 3 * 365):
            out.append(e)
    return sorted(out, key=lambda e: (e.emp_no or "", e.id))


def night_exams(db: Session, ctx: Context) -> list[Finding]:
    people = night_exam_due(db, ctx.today)
    if not people:
        return []
    return [Finding(
        key="hr.night_exam", title=f"{len(people)} 名夜班员工还没登记夜班体检",
        detail="一年里有 48 天以上夜班的员工，有权在开始前和之后每 3 年（满 50 岁每年）做一次免费的夜班体检（ArbZG § 6 Abs. 3）。"
               "请联系企业医生提供体检，本人可以不去。书面通知后在这里点「登记已办」。不要写体检结果。\n"
               + "、".join(_who(e) for e in people[:60]) + (f" …… 共 {len(people)} 人" if len(people) > 60 else ""),
        route="role:hr", severity="medium", href="/hr-management", due_days=14)]


# ── § 17 KSchG ────────────────────────────────────────────────────────────────

EMPLOYER_ENDS = {"ordentlich", "probezeit", "aufhebung"}       # without fristlos (§ 17 Abs. 4) and eigenkuendigung


def notice_threshold(staff: int) -> Optional[int]:
    """How many dismissals within 30 days need the notice to the Agentur für Arbeit (§ 17 Abs. 1 KSchG)."""
    if staff <= 20:
        return None
    if staff < 60:
        return 6
    if staff < 500:
        return min(26, -(-staff // 10))
    return 30


def mass_dismissals(db: Session, ctx: Context) -> list[Finding]:
    from backend.models.group import LegalEntity
    since = ctx.today - timedelta(days=29)
    ends = {}
    for row, payload in _terminations(db, PersonnelApproval.status.not_in(("rejected", "cancelled"))):
        if payload.get("termination_type") not in EMPLOYER_ENDS:
            continue
        try:
            noticed = date.fromisoformat(str(payload.get("notice_date"))[:10])
        except ValueError:
            noticed = row.requested_at.date()
        if row.executed_at is None:
            noticed = max(noticed, ctx.today)        # the letter is still to be sent
        if noticed >= since:
            ends[row.employee_id] = noticed
    if len(ends) < 6:
        return []
    names = dict(db.execute(select(LegalEntity.id, LegalEntity.name)).all())
    groups: dict[tuple, dict] = {}
    for e in db.scalars(select(Employee).where(func.coalesce(Employee.source_type, "own") == "own",
                                               or_(Employee.status == "active", Employee.id.in_(list(ends))))).all():
        code = (e.primary_warehouse or "").upper()
        for key in {(e.entity_id, ""), (e.entity_id, code)}:
            box = groups.setdefault(key, {"staff": 0, "days": []})
            box["staff"] += 1
            if e.id in ends:
                box["days"].append(ends[e.id])
    out, whole = [], set()                  # a company that is over the line as a whole gets one item, not one per site too
    for (entity, code), box in sorted(groups.items(), key=lambda g: (g[0][0] or 0, g[0][1])):
        threshold = notice_threshold(box["staff"])
        days = sorted(box["days"])
        most = max((sum(1 for d in days if a <= d <= a + timedelta(days=29)) for a in days), default=0)
        if threshold is None or most < threshold or entity in whole:
            continue
        if not code:
            whole.add(entity)
        where = names.get(entity) or "没有登记公司的员工"
        ref = f"{entity or 0}:{code}:{most}"
        if db.scalar(select(StatutoryStep.id).where(StatutoryStep.step == "mass_dismissal", StatutoryStep.ref == ref,
                                                    StatutoryStep.done_on >= ctx.today - timedelta(days=90)).limit(1)):
            continue
        out.append(Finding(
            key=f"hr.mass_dismissal:{ref}", kind="decision", severity="high", route="role:hr", warehouse=None,
            title=f"{where}{f'（{code} 仓）' if code else ''} 30 天内有 {most} 人由公司解约：发解约信之前要先向劳动局申报",
            detail=f"现有约 {box['staff']} 名员工，30 天内满 {threshold} 人就要先申报（Massenentlassungsanzeige，KSchG § 17）；"
                   "公司提出的协商解除、还没批的解约申请都算在内，立即解雇和员工自己辞职不算。"
                   "没有先申报，解约全部无效，事后补报也救不回来（BAG 01.04.2026 – 6 AZR 157/22）。"
                   "一个仓库是不是单独算一个企业，请劳动法律师判断。现在先停发解约信，问律师；有员工委员会的要先协商。"
                   "申报好了或律师确认不用报，在这里点「登记已办」。",
            href="/hr-management", due_days=1))
    return out


# ── before every Überlassung (§ 11 Abs. 2, 2a AÜG) ─────────────────────────────

def _notice_severity(starts: list[date], today: date) -> str:
    return "high" if min(starts) <= today + timedelta(days=3) else "medium"


def hirer_addresses(db: Session, ctx: Context) -> list[Finding]:
    """Hirers without a complete address: nobody lent to them can be told where they go."""
    from backend.services import assignment_notice as N
    box: dict[str, list] = defaultdict(list)
    for p, _last, obstacle in N.due(db, ctx.today):
        if obstacle == N.NO_ADDRESS:
            box[p.hirer_ref].append(p)
    out = []
    for ref, rows in box.items():
        entity = ref.startswith("entity:")
        out.append(Finding(
            key=f"hr.hirer_address:{ref}", title=f"{rows[0].hirer} 没有完整的地址，{len(rows)} 名派遣员工的派遣通知发不出",
            detail="每次派遣前要用文字告诉员工客户的公司名称和地址（AÜG § 11 Abs. 2 / 2a，漏一次最多罚 2,000 €）。"
                   + ("在「集团公司与内部结算」里补上这家公司的地址" if entity else "在「财务 › 客户」里补上地址（街道、门牌、邮编、城市）")
                   + "，保存后一小时内系统自动发给本人。",
            route="role:admin" if entity else "role:fin", severity=_notice_severity([p.start for p in rows], ctx.today),
            href="/group" if entity else "/finance?tab=customers", due_days=1))
    return out


def assignment_notices(db: Session, ctx: Context) -> list[Finding]:
    """People who go to a hirer and cannot be told in the app: HR hands the printed notice over."""
    from backend.services import assignment_notice as N
    return [Finding(
        key=f"hr.assignment_notice:{p.source}:{p.source_id}:{p.employee.id}",
        title=f"{_who(p.employee)} {p.start.isoformat()} 起派到 {p.hirer}，派遣通知发不出：没有能用的登录账号",
        detail="每次派遣前要用文字告诉员工客户的公司名称和地址（AÜG § 11 Abs. 2 / 2a，漏一次最多罚 2,000 €）。"
               "给他开账号，系统一小时内自动发；或者在「驻场编制 › 派遣通知」打印德文通知，开工前交给本人签收，再点「登记已办」。",
        route="role:hr", severity=_notice_severity([p.start], ctx.today), employee=p.employee.id,
        href="/staffing", due_days=1) for p, _last, obstacle in N.due(db, ctx.today) if obstacle == N.NO_ACCOUNT]


# ── what a person records ─────────────────────────────────────────────────────

RECORD_ROLES = {"admin", "hr"}
RECORDS = {
    "hr.leaver_report": {"step": "authority_report", "outcomes": {"reported": "已向外国人管理局报告", "not_needed": "确认不用报"}},
    "hr.bem": {"step": "bem", "outcomes": {"offered": "已发出邀请", "declined": "本人不接受", "finished": "已谈完"}},
    "hr.assignment_notice": {"step": "assignment_notice", "outcomes": {"handed": "已书面交给本人并签收"}},
    "hr.night_exam": {"step": "night_exam", "outcomes": {"offered": "已书面提供体检", "done": "已做体检"}},
    "hr.mass_dismissal": {"step": "mass_dismissal", "outcomes": {"reported": "已向劳动局申报", "not_needed": "律师确认不用报"}},
}
NEEDS_NOTE = {"not_needed"}          # why not, for the inspector who asks later


def record_form(db: Session, item, today: date) -> Optional[dict]:
    """What the page offers to record for this item; ``people`` only when the item is about several."""
    spec = RECORDS.get(item.check)
    if spec is None:
        return None
    people = [{"id": e.id, "name": _who(e)} for e in night_exam_due(db, today)] if item.check == "hr.night_exam" else None
    return {"outcomes": [{"key": k, "label": v, "note_required": k in NEEDS_NOTE} for k, v in spec["outcomes"].items()],
            "people": people}


def record(db: Session, item, *, done_on: date, outcome: str, note: str, employee_ids: list[int], actor: str, today: date) -> str:
    """Store the step; returns the line for the item's history. Raises ValueError with the reason when it cannot."""
    spec = RECORDS.get(item.check)
    if spec is None:
        raise ValueError("这件事没有要登记的手续")
    if outcome not in spec["outcomes"]:
        raise ValueError("请选择结果")
    if outcome in NEEDS_NOTE and len(note) < 5:
        raise ValueError("不用报的要写明原因")
    if not today - timedelta(days=365) <= done_on <= today:
        raise ValueError("日期只能是今天或最近一年内的日子")
    names = ""
    if item.check == "hr.assignment_notice":       # kept with its text in a register of its own
        from backend.services import assignment_notice as N
        _check, source, source_id, _person = item.key.split(":")
        p = N.find(db, source, int(source_id), today)
        if p is None or p.employee.id != item.employee_id:
            raise ValueError("这次派遣已经取消或结束，不用再通知")
        N.record_paper(db, p, done_on, actor, today)
        return f"{spec['outcomes'][outcome]}，{done_on.isoformat()}" + (f"。说明：{note}" if note else "")
    if item.check == "hr.night_exam":
        due = {e.id: e for e in night_exam_due(db, today)}
        chosen = [due[i] for i in dict.fromkeys(employee_ids) if i in due]
        if not chosen:
            raise ValueError("请勾选员工")
        ids = [e.id for e in chosen]
        names = "（" + "、".join(_who(e) for e in chosen[:20]) + (f" 等 {len(chosen)} 人" if len(chosen) > 20 else "") + "）"
    else:
        ids = [item.employee_id]
    ref = item.key.partition(":")[2] if item.check == "hr.mass_dismissal" else None
    for emp_id in ids:
        db.add(StatutoryStep(employee_id=emp_id, step=spec["step"], ref=ref, done_on=done_on, outcome=outcome,
                             note=note[:500] or None, created_by=actor[:100]))
    return f"{spec['outcomes'][outcome]}，{done_on.isoformat()}{names}" + (f"。说明：{note}" if note else "")
