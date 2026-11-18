"""到点必须下班 (owner, 2026-11-18: 「只能硬性要求工人到时必须下班，我们需要更多的临时工来替岗」).

The working time of a person's day, counted live from the punches (in → out pairs of the work date; a punched break is
not working time; without punched breaks the presence counts, which errs on the early side), against § 3 ArbZG (10 h a
day) and § 5 ArbZG (11 h rest before the day's first clock-in):

- one hour before the limit (9 h): the site leads are told to arrange the relief now (live_issues relief_due);
- half an hour before (9.5 h): the worker's phone says by when to clock out (long_shift, and the banner of 「我的任务」);
- the daily limit (10 h): alarm to the site leads and the operations director (long_shift_limit); nobody is dispatched
  or starts a job any more (dispatch_refusal);
- CASE_AFTER (15 min later, still clocked in): a case in the site manager's name, closed only with the written reason
  (overtime_case);
- a first clock-in less than 11 h after the last clock-out: recorded as it happened (short_rest finding), no dispatch
  until the rest is over.

The punches themselves are never refused or changed here: the record shows what really happened. The setting
``shift_limit_gate`` switches the dispatch refusal off (emergencies, § 14 ArbZG); the reminders stay."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.services import shifts
from backend.services.compliance import ARBZG

RELIEF_BEFORE = 1.0     # hours before the daily limit: arrange the relief
WARN_BEFORE = 0.5       # hours before the daily limit: the worker is told
CASE_AFTER = timedelta(minutes=15)


def daily_limit() -> float:
    return float(ARBZG["daily_hard_limit"])


def relief_at() -> float:
    return daily_limit() - RELIEF_BEFORE


def warn_at() -> float:
    return daily_limit() - WARN_BEFORE


def rest_minimum() -> float:
    return float(ARBZG["rest_min_hours"])


def gate_enabled() -> bool:
    from backend.services import settings_store
    return bool(settings_store.get("shift_limit_gate"))


def day_events(db: Session, employee_id: int, work_date: date) -> list:
    from backend.models.clock import ClockEvent
    return list(db.scalars(select(ClockEvent).where(ClockEvent.voided_at.is_(None), ClockEvent.employee_id == employee_id,
                                                    ClockEvent.work_date == work_date)
                           .order_by(ClockEvent.work_date, ClockEvent.order_key)).all())


def worked_seconds(events, now_utc: datetime) -> float:
    """Working time of one work date's events up to ``now_utc`` (naive UTC): every in → out stretch, the open one until
    now. A break (out with reason break) and the gap of a split shift are not counted."""
    total, opened = 0.0, None
    for event, at in zip(events, shifts.instants(events)):
        if event.clock_type == "in":
            opened = opened or at
        elif opened is not None:
            total += max(0.0, (at - opened).total_seconds())
            opened = None
    if opened is not None:
        total += max(0.0, (now_utc - opened).total_seconds())
    return total


def rest_before(db: Session, employee_id: int, events) -> Optional[tuple[datetime, float]]:
    """(end of the last shift before this work date, hours of rest until the day's first clock-in); None when there is
    no earlier clock-out to measure from (nothing recorded, or the earlier shift was never closed)."""
    from backend.models.clock import ClockEvent
    first_in = next((at for e, at in zip(events, shifts.instants(events)) if e.clock_type == "in"), None)
    if first_in is None:
        return None
    last = db.scalar(select(ClockEvent).where(ClockEvent.voided_at.is_(None), ClockEvent.employee_id == employee_id,
                                              ClockEvent.work_date < events[0].work_date)
                     .order_by(ClockEvent.work_date.desc(), ClockEvent.order_key.desc()).limit(1))
    if last is None or last.clock_type != "out" or shifts.is_break(last):
        return None
    ended = shifts.instants(day_events(db, employee_id, last.work_date))[-1]
    if first_in - ended > timedelta(hours=48):
        return None
    return ended, (first_in - ended).total_seconds() / 3600


def status(db: Session, employee_id: int, now_utc: datetime, work_date: Optional[date] = None, events=None) -> Optional[dict]:
    """Where the person's day stands against the limits, or None when nothing is recorded for the work date.
    ``now_utc`` naive UTC; ``work_date`` defaults to the date of the person's last event."""
    if events is None:
        if work_date is None:
            from backend.models.clock import ClockEvent
            last = db.scalar(select(ClockEvent).where(ClockEvent.voided_at.is_(None), ClockEvent.employee_id == employee_id)
                             .order_by(ClockEvent.work_date.desc(), ClockEvent.order_key.desc()).limit(1))
            if last is None:
                return None
            work_date = last.work_date
        events = day_events(db, employee_id, work_date)
    if not events:
        return None
    worked = worked_seconds(events, now_utc) / 3600
    working = events[-1].clock_type == "in"
    limit = daily_limit()
    left = max(0.0, limit - worked)
    rest = rest_before(db, employee_id, events)
    rest_short = rest is not None and rest[1] < rest_minimum()
    level = None
    if worked >= limit:
        level = "limit"
    elif worked >= warn_at():
        level = "warn"
    elif worked >= relief_at():
        level = "relief"
    return {"work_date": events[0].work_date, "worked_hours": round(worked, 2), "working": working, "level": level,
            "limit_hours": limit,
            # when the limit is reached if the person keeps working without another break
            "must_leave_at": (now_utc + timedelta(hours=left)) if working else None,
            "rest_hours": round(rest[1], 2) if rest else None, "rest_short": rest_short,
            "rest_ok_at": (rest[0] + timedelta(hours=rest_minimum())) if rest_short else None}


def local_hhmm(moment: Optional[datetime]) -> str:
    return moment.replace(tzinfo=timezone.utc).astimezone(shifts.TZ).strftime("%H:%M") if moment else ""


def dispatch_refusal(db: Session, employee, now_utc: datetime, *, to_worker: bool = False) -> Optional[str]:
    """Why this person gets no (new) job now, or None: the day's 10 h are reached, or the 11 h rest before today's first
    clock-in is not over yet. ``to_worker``: worded for the person's own phone."""
    if not gate_enabled():
        return None
    state = status(db, employee.id, now_utc)
    if state is None or not state["working"]:
        return None
    if state["level"] == "limit":
        if to_worker:
            return f"你今天已经工作满 {state['limit_hours']:g} 小时，不能再开始任务：请交接后打下班卡"
        return (f"{employee.name} 今天已经工作满 {state['limit_hours']:g} 小时（§ 3 ArbZG 每天上限），不能再派工："
                "请安排下班，活交给接班的人")
    if state["rest_short"] and now_utc < state["rest_ok_at"]:
        if to_worker:
            return (f"离上一班下班只有 {state['rest_hours']:g} 小时（至少要休息 {rest_minimum():g} 小时），"
                    f"{local_hhmm(state['rest_ok_at'])} 以后才能开工：请找驻仓经理")
        return (f"{employee.name} 离上一班下班只有 {state['rest_hours']:g} 小时（§ 5 ArbZG 至少 {rest_minimum():g} 小时），"
                f"{local_hhmm(state['rest_ok_at'])} 以后才能派工：请先让他下班休息")
    return None
