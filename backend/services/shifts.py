"""The shift as one object over a person's clock events (实施总计划 1.1, A:A1, A§2.6, G37, K4).

States
    off ──clock-in──▶ on ──clock-out reason 'break'──▶ break ──clock-in──▶ on
    on ──clock-out──▶ closing ──clock-in within CLOSING_WINDOW──▶ on (the same shift) / after it ──▶ closed (off)
A break without a return within CLOSING_WINDOW, or a shift open longer than MAX_SHIFT, is a 「漏打下班卡」.

Every punch of an open shift inherits the shift's work_date (the clock-in after a break at 02:30 belongs to the night
shift that began at 22:00 the day before), so one shift gives one draft timesheet. Durations are measured in UTC: the
night of the October clock change, 22:00–06:00, is 9 hours, not 8.

The events of one shift are the person's events of one work_date, chained: a clock-in continues the shift when the
event before it is a break clock-out, a 换包 clock-out (clock_method 'switch'), or a clock-out less than CLOSING_WINDOW
earlier."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

TZ = ZoneInfo("Europe/Berlin")
CLOSING_WINDOW = timedelta(hours=2)
MAX_SHIFT = timedelta(hours=16)
BREAK = "break"


def _clock(event) -> time:
    return datetime.strptime(str(event.clock_time)[:8], "%H:%M:%S").time()


def steps_back_in_repeated_hour(previous: datetime, moment: datetime) -> bool:
    """Does the wall clock go from ``previous`` back to ``moment`` because the hour of the October change (03:00 → 02:00)
    happens twice — a summer-time 02:30 followed by a winter-time 02:15 — and not because midnight passed? True for a step
    back of at most an hour onto a wall time that exists twice (the first and the second time lie apart in UTC, the first one
    earlier: the missing hour of March is no repeated hour)."""
    if not timedelta(0) < previous - moment <= timedelta(hours=1):
        return False
    return (moment.replace(tzinfo=TZ, fold=0).astimezone(timezone.utc)
            < moment.replace(tzinfo=TZ, fold=1).astimezone(timezone.utc))


def is_repeated(moment: datetime) -> bool:
    """Does this wall-clock time exist twice (02:00–02:59 on the day of the October change)?"""
    return (moment.replace(tzinfo=TZ, fold=0).astimezone(timezone.utc)
            < moment.replace(tzinfo=TZ, fold=1).astimezone(timezone.utc))


def inside_repeated_hour(start: datetime, end: datetime) -> bool:
    """A pair that lies wholly inside the repeated hour of the October change: both wall times exist twice and the end is
    not later than the start (02:30 → 02:10, or 02:30 → 02:30 an hour later). Such a pair is night throughout and at most an
    hour long, whatever the wall clock suggests."""
    return end <= start and is_repeated(start) and is_repeated(end)


def to_utc_fold(local: datetime, fold: int = 0) -> datetime:
    """Naive UTC of a naive Berlin wall-clock time; ``fold`` 1 picks the second time of a repeated one."""
    return local.replace(tzinfo=TZ, fold=1 if fold else 0).astimezone(timezone.utc).replace(tzinfo=None)


def repeated_hour_minutes(start: datetime, end: datetime) -> Optional[int]:
    """Minutes that really passed from ``start`` (the first time of its wall clock time) to ``end`` when the wall clock steps
    back between them inside the repeated hour of the October change (a pair 02:30 → 02:10 is 40 minutes, not 23 h 40). None
    when ``end`` is no such step back, or when the two times do not lie in that order (a start that exists only once, after
    the repeated hour: 03:30 → 02:45 is a step back of the clock but no pair)."""
    if not steps_back_in_repeated_hour(start, end):
        return None
    real = (end.replace(tzinfo=TZ, fold=1).astimezone(timezone.utc)
            - start.replace(tzinfo=TZ, fold=0).astimezone(timezone.utc))
    minutes = int(real.total_seconds() // 60)
    return minutes if 0 < minutes <= 60 else None


def local_times(events) -> list[datetime]:
    """Naive local wall-clock times of a person's events of one work date, in booking order; a time earlier than the
    previous one rolls over midnight (a night shift's events after 00:00 keep the shift's work date) — unless it is the
    wall clock stepping back inside the repeated hour of the October change (F-23), which is no new day."""
    out: list[datetime] = []
    for e in events:
        moment = datetime.combine(e.work_date, _clock(e))
        while out and moment < out[-1] and not steps_back_in_repeated_hour(out[-1], moment):
            moment += timedelta(days=1)
        out.append(moment)
    return out


def spans_clock_change(work_date: date) -> bool:
    """Can a shift of this work date lie across a clock change (the last Sunday of March and of October)? Its events run
    from the work date into the next day, so the Saturday before the change counts (a night shift, or a segment that begins
    after midnight, crosses it) and so does the Sunday itself; the Friday does not."""
    start = datetime.combine(work_date, time(0)).replace(tzinfo=TZ).utcoffset()
    end = datetime.combine(work_date + timedelta(days=2), time(0)).replace(tzinfo=TZ).utcoffset()
    return start != end


def to_utc(local: datetime, created_at: Optional[datetime] = None) -> datetime:
    """Naive UTC of a naive Berlin wall-clock time. In the repeated hour of the October change the live punch's own
    recording time (created_at, UTC) decides which of the two it was; without it the first (summer time) is taken."""
    first = local.replace(tzinfo=TZ, fold=0).astimezone(timezone.utc).replace(tzinfo=None)
    second = local.replace(tzinfo=TZ, fold=1).astimezone(timezone.utc).replace(tzinfo=None)
    if first == second or created_at is None:
        return first
    return min((first, second), key=lambda u: abs((u - created_at).total_seconds()))


def instants(events) -> list[datetime]:
    """UTC instants (naive) of a person's events of one work date, in booking order."""
    return [to_utc(loc, getattr(e, "created_at", None)) for loc, e in zip(local_times(events), events)]


def is_break(event) -> bool:
    return event is not None and event.clock_type == "out" and getattr(event, "reason", None) == BREAK


def _is_switch(event) -> bool:
    return (event.clock_method or "") == "switch"


def _continues(prev, prev_at: datetime, event, at: datetime) -> bool:
    """Does the clock-in ``event`` continue the shift whose last event is the clock-out ``prev``?"""
    return prev.clock_type == "out" and event.clock_type == "in" and (
        is_break(prev) or _is_switch(prev) or at - prev_at <= CLOSING_WINDOW)


def split(events) -> list[list]:
    """A person's events of one work date (booking order) as shifts."""
    events = [e for e in events if getattr(e, "voided_at", None) is None]
    shifts: list[list] = []
    times = instants(events)
    for k, e in enumerate(events):
        if not shifts or (e.clock_type == "in" and k and not _continues(events[k - 1], times[k - 1], e, times[k])):
            shifts.append([e])
        else:
            shifts[-1].append(e)
    return shifts


def shift_events(db: Session, event) -> list:
    """All events of the shift ``event`` belongs to."""
    from backend.models.clock import ClockEvent
    if event is None or getattr(event, "voided_at", None) is not None:
        return []
    day = db.scalars(select(ClockEvent).where(ClockEvent.voided_at.is_(None),
                                              ClockEvent.employee_id == event.employee_id,
                                              ClockEvent.work_date == event.work_date).order_by(ClockEvent.work_date, ClockEvent.order_key)).all()
    for chunk in split(day):
        if any(e.id == event.id for e in chunk):
            return chunk
    return [event]


def shift_start(db: Session, event):
    """The clock-in that started the shift ``event`` belongs to (the event itself when it starts one)."""
    if event is None or getattr(event, "voided_at", None) is not None:
        return None
    first = next((e for e in shift_events(db, event) if e.clock_type == "in"), None)
    return first or event


def started_at(db: Session, event) -> Optional[datetime]:
    """UTC start (naive) of the shift ``event`` belongs to."""
    chunk = shift_events(db, event)
    times = instants(chunk)
    return next((t for e, t in zip(chunk, times) if e.clock_type == "in"), None)


def state(db: Session, employee_id: int, now: datetime) -> dict:
    """{"state": off | on | break | closing | missing_clock_out, "event": last event, "work_date": the shift's date,
    "since": UTC start of the shift}. ``now`` is aware (any zone)."""
    from backend.models.clock import ClockEvent
    last = db.scalar(select(ClockEvent).where(ClockEvent.employee_id == employee_id, ClockEvent.voided_at.is_(None))
                     .order_by(ClockEvent.work_date.desc(), ClockEvent.order_key.desc()).limit(1))
    if last is None:
        return {"state": "off", "event": None, "work_date": None, "since": None}
    chunk = shift_events(db, last)
    times = instants(chunk)
    now_utc = now.astimezone(timezone.utc).replace(tzinfo=None)
    since = next((t for e, t in zip(chunk, times) if e.clock_type == "in"), None)
    base = {"event": last, "work_date": last.work_date, "since": since}
    if since is not None and now_utc - since > MAX_SHIFT and (last.clock_type == "in" or is_break(last)):
        return {**base, "state": "missing_clock_out"}
    if last.clock_type == "in":
        return {**base, "state": "on"}
    gap = now_utc - times[-1]
    if is_break(last):
        return {**base, "state": "break" if gap <= CLOSING_WINDOW else "missing_clock_out"}
    return {**base, "state": "closing" if gap <= CLOSING_WINDOW else "off"}


def continue_date(db: Session, employee_id: int, now: datetime) -> Optional[date]:
    """The work date a clock-in now continues (after a break, or within CLOSING_WINDOW of the shift's clock-out), or
    None when it starts a new shift."""
    st = state(db, employee_id, now)
    if st["state"] not in ("break", "closing"):
        return None
    since = st["since"]
    now_utc = now.astimezone(timezone.utc).replace(tzinfo=None)
    if since is not None and now_utc - since > MAX_SHIFT:
        return None
    return st["work_date"]


def dst_minutes(events) -> int:
    """UTC minutes minus wall-clock minutes between the first and the last of ``events`` (one work date): +60 over the
    October change, −60 over the March change, else 0."""
    events = [e for e in events if getattr(e, "voided_at", None) is None]
    if len(events) < 2:
        return 0
    loc, utc = local_times(events), instants(events)
    return int(round(((utc[-1] - utc[0]) - (loc[-1] - loc[0])).total_seconds() / 60))

