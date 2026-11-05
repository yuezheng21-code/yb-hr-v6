"""Shifts without a clock-out — a pre-close check of the payroll month (docs/实施总计划_打卡人员与WMS.md 0.13 / people-5).

A clock-in with no clock-out after it produces no timesheet: services/clock_drafts._pairs returns None for that day (also
for an earlier complete pair the same day), so the shift is never paid until someone corrects it. The site leads get a
「漏打下班卡」 correction task for it (routers/clock._missing_clock_out_task; plan 1.2 replaces it with a ClockCorrection);
this list puts the same shifts in front of payroll before the month is closed. It warns, it never blocks the close: the
corrected hours are paid in the next open month (Nachberechnung), as every late row is.

A clock-in counts here when, in its own work day (a night shift's clock-out is booked on the clock-in's work date,
routers/clock._punch), no clock-out follows it before the next clock-in or the end of the day, it started more than
OPEN_AFTER_HOURS ago (terminations.SHIFT_CLOSE_MAX_HOURS: after that no scan closes it any more), and the day has no
timesheet yet (a timesheet for that day means its hours were entered another way).
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

BERLIN = ZoneInfo("Europe/Berlin")
OPEN_AFTER_HOURS = 16   # = terminations.SHIFT_CLOSE_MAX_HOURS / clock.NIGHT_SHIFT_MAX_HOURS


def _now() -> datetime:
    return datetime.now(BERLIN)


def _started(work_date, clock_time) -> Optional[datetime]:
    try:
        return datetime.combine(work_date, datetime.strptime(str(clock_time)[:8], "%H:%M:%S").time(), tzinfo=BERLIN)
    except ValueError:
        try:
            return datetime.combine(work_date, datetime.strptime(str(clock_time)[:5], "%H:%M").time(), tzinfo=BERLIN)
        except ValueError:
            return None


def open_clock_ins_missing_out(db: Session, period: str, now: Optional[datetime] = None) -> list[dict]:
    """The clock-ins of the payroll month ``period`` (YYYY-MM, by work date) older than OPEN_AFTER_HOURS without a
    clock-out: [{employee_id, emp_no, name, warehouse_code, clock_in_at, clock_event_id, work_date}], oldest first."""
    from backend.models.clock import ClockEvent
    from backend.models.employee import Employee
    from backend.models.timesheet import Timesheet
    from backend.services.payroll_cycle import month_range

    start, end = month_range(period)
    now = (now or _now()).astimezone(BERLIN)
    events = db.scalars(select(ClockEvent).where(ClockEvent.work_date >= start, ClockEvent.work_date <= end,
                                                ClockEvent.voided_at.is_(None))
                        .order_by(ClockEvent.employee_id, ClockEvent.work_date, ClockEvent.order_key)).all()
    open_ins: list = []
    day_key, pending = None, None
    for e in events:
        key = (e.employee_id, e.work_date)
        if key != day_key:
            if pending is not None:
                open_ins.append(pending)
            day_key, pending = key, None
        if e.clock_type == "in":
            if pending is not None:        # two clock-ins in a row: the first one has no clock-out
                open_ins.append(pending)
            pending = e
        elif e.clock_type == "out":
            pending = None
    if pending is not None:
        open_ins.append(pending)
    stale = []
    for e in open_ins:
        started = _started(e.work_date, e.clock_time)
        if started is not None and now - started > timedelta(hours=OPEN_AFTER_HOURS):
            stale.append((e, started))
    if not stale:
        return []
    emp_ids = {e.employee_id for e, _ in stale}
    with_rows = {(i, d) for i, d in db.execute(select(Timesheet.employee_id, Timesheet.work_date).where(
        Timesheet.employee_id.in_(emp_ids), Timesheet.work_date >= start, Timesheet.work_date <= end,
        Timesheet.approval_status != "rejected")).all()}
    emps = {x.id: x for x in db.scalars(select(Employee).where(Employee.id.in_(emp_ids))).all()}
    out = []
    for e, started in sorted(stale, key=lambda p: (p[1], p[0].id)):
        if (e.employee_id, e.work_date) in with_rows:
            continue
        emp = emps.get(e.employee_id)
        out.append({"employee_id": e.employee_id, "emp_no": emp.emp_no if emp else None,
                    "name": emp.name if emp else e.emp_name, "warehouse_code": e.warehouse_code,
                    "clock_in_at": started.replace(tzinfo=None).isoformat(timespec="minutes"),
                    "clock_event_id": e.id, "work_date": e.work_date.isoformat()})
    return out

