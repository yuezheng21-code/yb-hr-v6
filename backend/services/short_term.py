"""短期用工（kurzfristige Beschäftigung）70 天计数。

规则（§ 8 Abs. 1 Nr. 2 SGB IV，按日历年）：短期用工每年最多 70 个工作日；每周工作 5 天及以上的，适用 3 个月上限
（这时 3 个月比 70 天更早到）。其他雇主那里同一年的短期用工要合并计算（工人申报）；以此为生的人不能用这种形式。
超过上限后就不再是短期用工，要按正式雇佣交社保——所以系统在到达上限前提醒，到达后拒绝新一天的上班打卡和新的单次用工合同。

谁算短期用工：在那一天有一份 contract_type = "kurzfristig" 的合同（框架协议，期限不超过 1 年）。
工作日 = 当年有上班打卡的日期 ∪ 未被驳回的工时记录日期（按天去重）+ 申报的其他雇主天数。
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Iterable, Optional

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from backend.models.clock import ClockEvent
from backend.models.employee import Employee
from backend.models.personnel import EmployeeContract, ShortTermYear
from backend.models.timesheet import Timesheet

CONTRACT_TYPE = "kurzfristig"
LIMIT_DAYS = 70
MILESTONES = (50, 60, 65, 70)


def contract_on(db: Session, employee_id: int, day: date) -> Optional[EmployeeContract]:
    """The short-term framework covering the day — unless a later contract of another type has started since
    (the worker was switched to Minijob / a regular contract; older data may still carry the original end date)."""
    c = db.scalar(select(EmployeeContract).where(
        EmployeeContract.employee_id == employee_id, EmployeeContract.contract_type == CONTRACT_TYPE,
        EmployeeContract.status.in_(["active", "amended", "ended"]), EmployeeContract.start_date <= day,
        or_(EmployeeContract.end_date.is_(None), EmployeeContract.end_date >= day))
        .order_by(EmployeeContract.start_date.desc()).limit(1))
    if c is None:
        return None
    superseded = db.scalar(select(EmployeeContract.id).where(
        EmployeeContract.employee_id == employee_id, EmployeeContract.contract_type != CONTRACT_TYPE,
        EmployeeContract.status.in_(["active", "amended", "ended"]), EmployeeContract.start_date > c.start_date,
        EmployeeContract.start_date <= day).limit(1))
    return None if superseded else c


def short_term_employee_ids(db: Session, year: int) -> list[int]:
    start, end = date(year, 1, 1), date(year, 12, 31)
    return sorted(set(db.scalars(select(EmployeeContract.employee_id).where(
        EmployeeContract.contract_type == CONTRACT_TYPE, EmployeeContract.status.in_(["active", "amended", "ended"]),
        EmployeeContract.start_date <= end, or_(EmployeeContract.end_date.is_(None), EmployeeContract.end_date >= start))).all()))


def worked_days(db: Session, employee_id: int, year: int) -> set[date]:
    start, end = date(year, 1, 1), date(year, 12, 31)
    days = set(db.scalars(select(ClockEvent.work_date).where(ClockEvent.voided_at.is_(None),
        ClockEvent.employee_id == employee_id, ClockEvent.clock_type == "in",
        ClockEvent.work_date >= start, ClockEvent.work_date <= end)).all())
    days |= set(db.scalars(select(Timesheet.work_date).where(
        Timesheet.employee_id == employee_id, Timesheet.approval_status != "rejected",
        Timesheet.work_date >= start, Timesheet.work_date <= end)).all())
    return days


def _weeks(days: Iterable[date]) -> tuple[int, int]:
    """(weeks with work, weeks with at least five working days)."""
    weeks: dict[tuple, int] = {}
    for d in days:
        k = d.isocalendar()[:2]
        weeks[k] = weeks.get(k, 0) + 1
    return len(weeks), sum(1 for n in weeks.values() if n >= 5)


def three_month_end(first: date) -> date:
    """Last day of the three calendar months starting on the first working day."""
    y, m = divmod(first.month - 1 + 3, 12)
    year, month = first.year + y, m + 1
    try:
        return date(year, month, first.day) - timedelta(days=1)
    except ValueError:  # no such day in that month (e.g. 30.11. + 3 months): the period ends with the month (§ 188 BGB)
        ny, nm = divmod(month, 12)
        return date(year + ny, nm + 1, 1) - timedelta(days=1)


def status(db: Session, employee_id: int, year: int, extra_days: Iterable[date] = ()) -> dict:
    own = worked_days(db, employee_id, year) | set(extra_days)
    decl = db.scalar(select(ShortTermYear).where(ShortTermYear.employee_id == employee_id, ShortTermYear.year == year))
    prior = int(decl.prior_days) if decl else 0
    total = len(own) + prior
    first, last = (min(own), max(own)) if own else (None, None)
    weeks, five = _weeks(own)
    # "regelmäßig mindestens fünf Tage pro Woche": then three calendar months count instead of 70 days
    three_month = bool(five) and five * 2 >= weeks
    month_end = three_month_end(first) if (three_month and first) else None
    warnings = []
    if decl is None:
        warnings.append("还没有登记今年的申报（其他雇主短期用工天数、非以此为生）")
    elif not decl.not_professional:
        warnings.append("没有确认「不是以此为生」：以此为生的人不能按短期用工")
    if month_end:
        warnings.append(f"大多数周做满 5 天，适用 3 个月上限：从 {first:%d.%m.%Y} 起，最晚做到 {month_end:%d.%m.%Y}")
    month_left = (month_end - last).days if month_end else None
    level = ("limit" if total >= LIMIT_DAYS or (month_end and last >= month_end) else
             "critical" if total >= 65 or (month_left is not None and month_left <= 7) else
             "warn" if total >= 50 or (month_left is not None and month_left <= 21) else "ok")
    return {"year": year, "own_days": len(own), "prior_days": prior, "total": total, "remaining": max(0, LIMIT_DAYS - total),
            "level": level, "first_day": first, "last_day": last, "five_day_weeks": five, "three_month_end": month_end,
            "declared": decl is not None, "not_professional": bool(decl and decl.not_professional),
            "status_note": decl.status_note if decl else None, "declared_on": decl.declared_on if decl else None,
            "warnings": warnings}


def check_new_day(db: Session, employee: Employee, day: date) -> None:
    """Called before a clock-in: a short-term worker may not start a day beyond the limit."""
    if contract_on(db, employee.id, day) is None:
        return
    if day in worked_days(db, employee.id, day.year):
        return  # the day already counts (second clock-in, night shift)
    st = status(db, employee.id, day.year, extra_days=[day])
    if st["total"] > LIMIT_DAYS:
        raise HTTPException(409, f"{employee.name} 今年的短期用工已满 {LIMIT_DAYS} 个工作日（含其他雇主 {st['prior_days']} 天），"
                                 "不能再按短期用工上班。请人事改签其他合同（例如 Minijob 或正式合同）后再开工。")
    if st["three_month_end"] and day > st["three_month_end"]:
        raise HTTPException(409, f"{employee.name} 每周做满 5 天，短期用工最长 3 个月（到 {st['three_month_end']:%d.%m.%Y}），"
                                 "不能再按短期用工上班。请人事改签其他合同后再开工。")


_DATE = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})|(\d{4})-(\d{2})-(\d{2})")


def parse_day(text: str) -> Optional[date]:
    m = _DATE.search(text or "")
    if not m:
        return None
    if m.group(1):
        return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    return date(int(m.group(4)), int(m.group(5)), int(m.group(6)))


def assignment_check(db: Session, employee: Employee, start: date, end: date) -> dict:
    """For a single-assignment contract: the planned working days (Mon–Sat) on top of what is counted."""
    if end < start or (end - start).days > 120:
        raise HTTPException(400, "单次用工的日期范围无效")
    planned, d = [], start
    while d <= end:
        if d.weekday() < 6:
            planned.append(d)
        d += timedelta(days=1)
    st = status(db, employee.id, start.year, extra_days=[p for p in planned if p.year == start.year])
    return {**st, "planned": len(planned)}


def remind_due(db: Session) -> int:
    """Hourly job: one message per worker and milestone (50 / 60 / 65 / 70 days) in the current year."""
    from backend.models.message import SystemMessage
    from backend.services.access import business_date
    year = business_date().year
    sent = 0
    for emp_id in short_term_employee_ids(db, year):
        e = db.get(Employee, emp_id)
        if e is None or e.status != "active":
            continue
        st = status(db, emp_id, year)
        reached = [m for m in MILESTONES if st["total"] >= m]
        if not reached:
            continue
        m = reached[-1]
        subject = f"短期用工 {year}：{e.name}（{e.emp_no}）已到 {m} 天"
        if db.scalar(select(SystemMessage.id).where(SystemMessage.subject == subject[:200])):
            continue
        body = (f"{e.name} 今年短期用工已 {st['total']} 个工作日（本公司 {st['own_days']} 天 + 其他雇主 {st['prior_days']} 天），"
                f"上限 {LIMIT_DAYS} 天，还剩 {st['remaining']} 天。" +
                ("已满：系统会拒绝新的上班打卡，请改签其他合同（Minijob / 正式合同）。" if m >= LIMIT_DAYS else
                 "请提前安排：减少排班，或改签其他合同。") + " 详见「人事 › 临时用工」。")
        for role in ("hr", "admin"):
            db.add(SystemMessage(sender="system", sender_display="临时用工", recipient_role=role, subject=subject[:200], body=body,
                                 msg_type="notice", priority="high" if m >= 65 else "normal"))
        sent += 1
    if sent:
        db.commit()
    return sent
