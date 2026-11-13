"""
Draft timesheets from clock bookings.

For every employee and day with complete Kommen/Gehen pairs and no timesheet yet, a draft
timesheet is created per warehouse: start = first clock-in, end = last clock-out, recorded
pauses = gaps between the pairs. F-P6: when the day's pairs at a warehouse carry different work packages (a 「换包」 or
shifts on other packages), one draft per package segment instead (see ``segments``). 1.7 (A:A8, G09): the break is
what was clocked plus what the worker declared at the clock-out (「Pause genommen: 30 min? ja / nein / andere」, or the team
leader for the group, objectable within 48 h). There is no automatic § 4 ArbZG top-up any more: an answer 「nein」 or no
answer books the clocked breaks only, the hours are not cut, and a break short of § 4 ArbZG (30 min > 6 h, 45 min > 9 h)
is an ArbZG finding on the row. Drafts are never submitted automatically; findings are recorded, not enforced.
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from typing import NamedTuple, Optional

from sqlalchemy import select

from backend.services.shifts import instants, is_repeated, local_times, steps_back_in_repeated_hour, to_utc, to_utc_fold

AUTO_DRAFT_LOOKBACK_DAYS = 7


def _minutes(clock_time: str) -> int:
    h, m = str(clock_time).split(":")[:2]
    return int(h) * 60 + int(m)


def _hhmm(minutes: int) -> str:
    minutes %= 24 * 60
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def statutory_break(gross_minutes: int, recorded_break: int) -> int:
    """Smallest break ≥ recorded that satisfies § 4 ArbZG for the resulting working time."""
    brk = recorded_break
    if gross_minutes - brk > 6 * 60:
        brk = max(brk, 30)
    if gross_minutes - brk > 9 * 60:
        brk = max(brk, 45)
    return brk


def declared_break(rows, planned: int) -> tuple[Optional[str], int]:
    """1.7: (answer, minutes) declared at the day's clock-outs that end a shift (not break clock-outs): yes = the planned
    break, other = the minutes given; any yes / other wins (the longest), else no, else None (no answer)."""
    answers = [(e.break_declaration, e.declared_break_minutes) for e in rows
               if getattr(e, "voided_at", None) is None and e.clock_type == "out" and getattr(e, "reason", None) != "break" and getattr(e, "break_declaration", None)]
    minutes = [planned if a == "yes" else int(m or 0) for a, m in answers if a in ("yes", "other")]
    if minutes:
        return "yes", max(minutes)
    if any(a == "no" for a, _ in answers):
        return "no", 0
    return None, 0


def _pairs(events) -> Optional[list[tuple[int, int]]]:
    """In/out pairs in booking order as minutes on a running timeline (a booking earlier than the
    previous one rolls over midnight). Returns None when the day is still open or the sequence is
    broken (two clock-ins or a clock-out without clock-in), which needs manual review."""
    pairs = _pair_events(events)
    return None if pairs is None else [(a, b) for a, b, _, _ in pairs]


def day_timeline(events) -> dict:
    """F-23: id(event) → minutes on the wall clock since midnight of the work date, for a person's events of ONE work date
    (all warehouses, booking order). A time earlier than the one before rolls over midnight — except the wall clock stepping
    back inside the repeated hour of the October change (shifts.local_times). Taken over the whole day, the timeline of one
    warehouse's events is right even when they begin after midnight, where that warehouse's events alone know no date."""
    events = [e for e in events if getattr(e, "voided_at", None) is None]
    return {id(e): int((loc - datetime.combine(e.work_date, time(0, 0))).total_seconds() // 60)
            for e, loc in zip(events, local_times(events))}


def _repeated_hour(event, previous: int, minute: int) -> bool:
    """Is the step back from ``previous`` to ``minute`` (minutes on the running timeline of ``event``'s work date) the wall clock
    stepping back inside the repeated hour of the October change, and not midnight? Right when the events begin on the work
    date; a warehouse's events that begin after midnight need the day's ``timeline`` (day_timeline)."""
    day = getattr(event, "work_date", None)
    if day is None:
        return False
    midnight = datetime.combine(day, time(0, 0))
    return steps_back_in_repeated_hour(midnight + timedelta(minutes=previous), midnight + timedelta(minutes=minute))


def _pair_events(events, timeline: Optional[dict] = None) -> Optional[list[tuple]]:
    """_pairs with the clock-in and clock-out of each pair: [(start, end, in event, out event)]. Minutes run on a timeline
    where a booking earlier than the one before rolls over midnight; ``timeline`` (day_timeline of the whole day) gives them
    ready, which is what the draft needs when a person is at two warehouses on the night of a clock change. Every other
    caller only needs the pairing (and the minutes of a pair as a rough length), and does without."""
    pairs, start, first, offset, previous = [], None, None, 0, None
    for e in events:
        if getattr(e, "voided_at", None) is not None:
            continue
        minute = timeline[id(e)] if timeline is not None else _minutes(e.clock_time) + offset
        if timeline is None and previous is not None and minute < previous and not _repeated_hour(e, previous, minute):
            offset += 24 * 60
            minute += 24 * 60
        previous = minute
        if e.clock_type == "in":
            if start is not None:
                return None
            start, first = minute, e
        elif e.clock_type == "out":
            if start is None:
                return None
            pairs.append((start, minute, first, e))
            start = None
    if start is not None or not pairs:
        return None
    return pairs


# ── segments per package (F-P6; lead's decision on issue #128 topic 3, short term) ──────────────────────────────────────
# Since K2 one person may work on several packages (other clients) at one warehouse on one day. The tablet / phone punch
# names the package, and 「换包」 during the shift records a clock-out + clock-in at the same minute (routers/clock). The draft
# then follows the segments: consecutive pairs on the same package form one segment, and each segment gets its own draft
# timesheet with that package (a pair still 待归属 — no package — is a segment of its own and waits for HR). A pause between
# two segments stays with the earlier one, so the day's pauses are all on the rows (§ 4 ArbZG is checked over the day).
# The statutory minimum break is computed for the whole day, as before, and the part not covered by recorded pauses is
# booked on the longest segment. A day with one segment is drafted exactly as before.
# Round 4: every 换包 starts a segment, also between two 待归属 runs (R3-P4); the segments' hours add up to the day's hours
# (R3-P8); a 换包 after midnight keeps the work date of the night shift (R3-P2), and ArbZG is checked once over the day.

def _pair_package(pair) -> Optional[int]:
    """The package of one in/out pair: the clock-in's when the clock-out carries the same one, else None (unknown)."""
    _, _, first, last = pair
    package = getattr(first, "work_package_id", None)
    return package if package == getattr(last, "work_package_id", None) else None


def _is_switch(event) -> bool:
    """A clock-in recorded by 「换包」 (routers/clock.package_switch): always the start of a new segment (R3-P4)."""
    return getattr(event, "clock_type", None) == "in" and getattr(event, "clock_method", None) == "switch"


def segments(pairs) -> list[tuple[Optional[int], list]]:
    """[(package or None, [pairs…])]: runs of consecutive pairs on the same package, in booking order. R3-P4: every
    换包 starts a new segment, also when neither side has a package (two 待归属 segments never merge: each waits for
    HR with its own reason)."""
    out: list[tuple[Optional[int], list]] = []
    for pair in pairs:
        package = _pair_package(pair)
        if out and out[-1][0] == package and not _is_switch(pair[2]):
            out[-1][1].append(pair)
        else:
            out.append((package, [pair]))
    return out


def event_segments(events) -> list[list]:
    """The day's clock events at one warehouse (booking order) cut where ``segments`` cuts the drafts: at every 换包 and
    where the package of a clock-in changes. Works on an open day too. R3-P4: the 待归属 queue rows and HR's assignment
    follow these segments, so each draft has its own queue row."""
    out: list[list] = []
    package = None
    for e in events:
        if getattr(e, "voided_at", None) is not None:
            continue
        if e.clock_type == "in":
            pkg = getattr(e, "work_package_id", None)
            if not out or _is_switch(e) or pkg != package:
                out.append([])
            package = pkg
        elif not out:
            out.append([])
        out[-1].append(e)
    return out


def _share_hours(nets: list[int], total: float) -> list[float]:
    """R3-P8: the hours of the segments (net minutes each) so that they add up to the day's rounded hours ``total``
    (never more than one shift of the same length): each floored to 0.01 h, the rest to the largest remainders first."""
    hundredths = [n * 100 // 60 for n in nets]
    rest = int(round(total * 100)) - sum(hundredths)
    order = sorted(range(len(nets)), key=lambda i: (-((nets[i] * 100) % 60), i))
    for i in order[:max(0, rest)]:
        hundredths[i] += 1
    return [h / 100 for h in hundredths]


def clock_shifts(events) -> dict:
    """F-23: for every event of a day (id(event) → minutes): the UTC minutes since the day's first event minus the wall-clock
    minutes since it. 0 until a clock change; after it +60 (the repeated hour of October) or −60 (the missing hour of March).
    What lies between two events in real time is the wall-clock difference plus the difference of these."""
    events = [e for e in events if getattr(e, "voided_at", None) is None]
    if len(events) < 2:
        return {id(e): 0 for e in events}
    loc, utc = local_times(events), instants(events)
    return {id(e): int(round(((u - utc[0]) - (l - loc[0])).total_seconds() / 60)) for e, l, u in zip(events, loc, utc)}


def _real(a: int, b: int, first, last, shift) -> int:
    """Minutes that really passed between two events on the day's wall-clock timeline (a → b), ``shift`` from clock_shifts."""
    return (b - a) + shift.get(id(last), 0) - shift.get(id(first), 0)


def _windows(parts, shift=None) -> list[tuple[int, int, int, int]]:
    """(start, end, recorded pause, real length) per segment — start / end on the wall-clock timeline (they are shown as
    HH:MM), the length and the pause in minutes that really passed (F-23: a clock change inside the segment or inside a
    pause counts; with no ``shift`` the wall-clock difference is taken). A segment ends where the next one starts (the
    pause between stays with the earlier segment), the last one at its last clock-out."""
    shift = shift or {}
    out = []
    for k, (_, run) in enumerate(parts):
        start = run[0][0]
        end = parts[k + 1][1][0][0] if k + 1 < len(parts) else run[-1][1]
        last = parts[k + 1][1][0][2] if k + 1 < len(parts) else run[-1][3]
        length = _real(start, end, run[0][2], last, shift)
        out.append((start, end, length - sum(_real(a, b, i, o, shift) for a, b, i, o in run), length))
    return out


def _share_extra(windows, extra: int) -> list[int]:
    """The statutory break minutes not covered by recorded pauses, booked on the longest segment first."""
    shares = [0] * len(windows)
    for k in sorted(range(len(windows)), key=lambda i: -(windows[i][3] - windows[i][2])):
        if extra <= 0:
            break
        take = min(extra, windows[k][3] - windows[k][2])
        shares[k], extra = take, extra - take
    return shares


def draft_package(events, start_time: str, end_time: str) -> Optional[int]:
    """The package of the clock events behind a draft from ``start_time`` to ``end_time`` (HH:MM): the run of
    consecutive pairs that starts with a clock-in at ``start_time`` and ends with a clock-out at ``end_time`` (or right
    before the next clock-in at ``end_time``) — when all of them carry the same package (day_package). ``events`` in
    booking order. Used when HR assigns a 待归属 shift: only the draft of that segment gets the package."""
    behind = draft_events(events, start_time, end_time)
    return day_package(behind) if behind else None


def draft_events(events, start_time: str, end_time: str) -> Optional[list]:
    """The clock events behind a draft from ``start_time`` to ``end_time`` (see draft_package), or None when no run of
    pairs matches (a draft entered or changed by hand)."""
    pairs = _pair_events(events)
    if pairs is None:
        return None
    for i, pair in enumerate(pairs):
        if _hhmm(pair[0]) != (start_time or "")[:5]:
            continue
        for j in range(i, len(pairs)):
            ends = {_hhmm(pairs[j][1])} | ({_hhmm(pairs[j + 1][0])} if j + 1 < len(pairs) else set())
            if (end_time or "")[:5] in ends:
                return [e for run in pairs[i:j + 1] for e in run[2:]]
    return None


def punch_fold(work_date: date, minutes: int, event) -> int:
    """F-23: 1 when the punch ``event`` (at ``minutes`` since midnight of ``work_date``) was in the SECOND pass of the repeated hour
    of the October change (02:45 winter time), 0 for every other time. The live punch's recording time decides."""
    local = datetime.combine(work_date, time(0, 0)) + timedelta(minutes=minutes)
    if not is_repeated(local):
        return 0
    return 1 if to_utc(local, getattr(event, "created_at", None)) == to_utc_fold(local, 1) else 0


start_fold = punch_fold   # (the name the draft code used for the start only)


class SegmentInfo(NamedTuple):
    """Where a draft segment began and how it began and ended, read from the punches (see segment_info)."""
    day: int = 0          # 1: begins after midnight of the work date
    start_fold: int = 0   # 1: begins in the second pass of the repeated October hour
    end_fold: int = 0     # 1: ends in the second pass of it


def _circular_gap(a: int, b: int) -> int:
    """Minutes between two times of day (0–720), midnight being no border."""
    gap = abs(a - b) % (24 * 60)
    return min(gap, 24 * 60 - gap)


def segment_info(db, ts, was_start: Optional[str] = None, *, events=None, siblings=None) -> SegmentInfo:
    """F-23 / F-28: the day and the passes of the repeated hour of the draft ``ts`` (a timesheet made from the punches), read from
    the punches. ``day`` is 1 when the segment begins after midnight of its work date — a package switch or a second warehouse in
    the second half of a night shift — else 0. The row only holds HH:MM, so an edit would otherwise be counted from the work
    date: on the night of a clock change it would miss the change in front of the segment (settlement_calc.compute_hours), and
    on any night it would give the segment the weekday of the work date for the weekend bonus instead of the day it is on
    (settlement_calc.calc_shift_bonus_rate). ``start_fold`` / ``end_fold`` are 1 when the segment began / ended in the second
    pass of the repeated hour of October (a time of 02:45 is then winter time, which the wall clock cannot tell); they hold only
    while the start / end text is still the punched one.

    Read from the punches: the draft is the n-th of the person's drafts at that warehouse that day, and the n-th segment of
    the punches is where it began — also after HR changed its times. When the drafts and the segments do not match any more (a
    draft was deleted, a punch corrected, an assignment merged two segments), the clock-in that was at ``was_start`` (the row's
    start text before an edit), else the one nearest to the current start text; no punches at all: the reading from the work
    date. The day is the one the CURRENT start text is nearest to that clock-in (HR may move a start across midnight), so an
    edit of the start or of the end alone reads the same.

    ``events`` (the person's clock events of the day, all warehouses, in booking order) and ``siblings`` (the ids of the
    person's clock drafts of the day at this warehouse, by id) may be given when the caller has them already for many rows."""
    from backend.models.clock import ClockEvent
    from backend.models.timesheet import Timesheet

    if getattr(ts, "origin", None) != "clock":
        return SegmentInfo()
    if events is None:
        events = list(db.scalars(select(ClockEvent).where(
            ClockEvent.employee_id == ts.employee_id, ClockEvent.work_date == ts.work_date, ClockEvent.voided_at.is_(None))
            .order_by(ClockEvent.order_key)).all())
    rows = [e for e in events if e.warehouse_code == ts.warehouse_code]
    pairs = _pair_events(rows, day_timeline(events)) if rows else None
    if pairs is None:
        return SegmentInfo()
    parts = segments(pairs)
    if siblings is None:
        siblings = list(db.scalars(select(Timesheet.id).where(
            Timesheet.employee_id == ts.employee_id, Timesheet.work_date == ts.work_date, Timesheet.origin == "clock",
            Timesheet.warehouse_code == ts.warehouse_code).order_by(Timesheet.id)).all())
    try:
        text = _minutes(ts.start_time)
    except (AttributeError, ValueError):
        text = None
    end_text = str(ts.end_time or "")[:5]
    if ts.id in siblings and len(siblings) == len(parts):
        k = siblings.index(ts.id)
        first = parts[k][1][0]
        closing = (parts[k + 1][1][0][0], parts[k + 1][1][0][2]) if k + 1 < len(parts) else (parts[k][1][-1][1], parts[k][1][-1][3])
    else:
        # every pair counts, not only the first of a segment: an assignment of a 待归属 shift to the neighbour's package merges
        # two segments, and the draft of the second one began at that pair; a start HR has moved since matches none of them, then
        # the nearest one in time of day is where it began
        i = next((n for n, pair in enumerate(pairs) if was_start and _hhmm(pair[0]) == str(was_start)[:5]), None)
        if i is None and text is not None:
            i = min(range(len(pairs)), key=lambda n: (_circular_gap(pairs[n][0], text), n))
        if i is None:
            return SegmentInfo()
        first, closing = pairs[i], None
        for j in range(i, len(pairs)):   # the end of the draft: a clock-out, or the next clock-in (the pause stays with the earlier draft)
            options = [(pairs[j][1], pairs[j][3])] + ([(pairs[j + 1][0], pairs[j + 1][2])] if j + 1 < len(pairs) else [])
            hit = next((o for o in options if _hhmm(o[0]) == end_text), None)
            if hit:
                closing = hit
                break
    start = first[0]
    day = start // (24 * 60)
    if text is not None:
        near = [d for d in (day - 1, day, day + 1) if d >= 0]
        day = min(near, key=lambda d: (abs(d * 24 * 60 + text - start), d != day))
    fold = punch_fold(ts.work_date, start, first[2]) if text is not None and _hhmm(start) == str(ts.start_time)[:5] else 0
    end_fold = punch_fold(ts.work_date, closing[0], closing[1]) if closing is not None and _hhmm(closing[0]) == end_text else 0
    return SegmentInfo(day, fold, end_fold)


def segment_start(db, ts, was_start: Optional[str] = None) -> tuple[int, int]:
    """``(day, start_fold)`` of segment_info."""
    info = segment_info(db, ts, was_start)
    return info.day, info.start_fold


def segment_start_day(db, ts, was_start: Optional[str] = None) -> int:
    """The day part of ``segment_info``: 1 when the draft ``ts`` begins after midnight of its work date."""
    return segment_info(db, ts, was_start).day


def day_package(events) -> Optional[int]:
    """The work package of a day's clock events at one warehouse — only when every event carries the same one.
    B2-M3: since K2 a person may hold placements on several packages (other clients) at one warehouse on one day; a day
    whose shifts carry different packages, or where some shift has none (待归属, not linked), gets no package on the draft
    timesheet: it then waits in the 0.14 待归属 list instead of billing the whole day to one client (never too high)."""
    packages = {getattr(e, "work_package_id", None) for e in events if getattr(e, "voided_at", None) is None}
    return packages.pop() if len(packages) == 1 else None


def draft_from_clock(db, date_from: date, date_to: date, *, employee_ids=None, actor: str = "system", commit: bool = True) -> dict:
    from backend.models.clock import ClockEvent
    from backend.models.employee import Employee
    from backend.models.timesheet import Timesheet
    from backend.routers.timesheets import _compute_and_set_amounts, _next_ts_no
    from backend.services import settings_store
    from backend.services.labor_law import arbzg_violations, minimum_wage_floor

    policy = str(settings_store.get("auto_break_policy") or "declared")   # 1.7: "statutory" acts as "declared"
    planned = int(settings_store.get("planned_break_minutes") or 30)
    stmt = select(ClockEvent).where(ClockEvent.work_date >= date_from, ClockEvent.work_date <= date_to,
                                    ClockEvent.voided_at.is_(None))
    if employee_ids is not None:
        stmt = stmt.where(ClockEvent.employee_id.in_(list(employee_ids) or [-1]))
    groups: dict[tuple, list] = defaultdict(list)
    for event in db.scalars(stmt.order_by(ClockEvent.employee_id, ClockEvent.work_date, ClockEvent.order_key)).all():
        groups[(event.employee_id, event.work_date)].append(event)

    existing = {(row.employee_id, row.work_date) for row in db.execute(
        select(Timesheet.employee_id, Timesheet.work_date).where(
            Timesheet.work_date >= date_from, Timesheet.work_date <= date_to)).all()}
    created = skipped_existing = incomplete = 0
    for (employee_id, work_date), events in groups.items():
        if (employee_id, work_date) in existing:
            skipped_existing += 1
            continue
        employee = db.get(Employee, employee_id)
        if employee is None:
            continue
        by_warehouse: dict[Optional[str], list] = defaultdict(list)
        for event in events:
            by_warehouse[event.warehouse_code].append(event)
        timeline = day_timeline(events)   # F-23: of the whole day, so that every warehouse's events sit on the right calendar day
        for warehouse_code, rows in by_warehouse.items():
            pairs = _pair_events(rows, timeline)
            if pairs is None or getattr(rows[-1], "reason", None) == "break":
                incomplete += 1   # 1.1: a break without a return is a 「漏打下班卡」, not the end of the shift
                continue
            # F-23: the pairs and the pauses between them are measured in the time that really passed, not on the wall clock:
            # the missing hour of March / the repeated hour of October lies in a pair or in a pause. The shifts are those of the
            # person's whole day (not of this warehouse's events alone): the day's first event is always on the work date,
            # while a warehouse's first event may be after midnight, where a clock change would be placed on the wrong day
            shift = clock_shifts(events)
            dst = shift.get(id(rows[-1]), 0) - shift.get(id(rows[0]), 0)   # 1.1: durations in UTC (+60 over the October change, −60 in March)
            gross_day = pairs[-1][1] - pairs[0][0] + dst
            recorded_day = gross_day - sum(_real(a, b, i, o, shift) for a, b, i, o in pairs)
            answer, declared = declared_break(rows, planned)
            # 1.7: no automatic § 4 top-up any more — clocked breaks plus the worker's declaration; hours are not cut
            brk_day = max(recorded_day, declared) if (policy != "recorded" and answer in ("yes", "other")) else recorded_day
            parts = segments(pairs)            # F-P6: one draft per package segment (one segment = as before)
            windows = _windows(parts, shift)
            shares = _share_extra(windows, brk_day - recorded_day)
            # R3-P8: the segments' hours add up to the hours of the day as one shift (never more, each rounded alone
            # could); R3-P2: § 3 / § 4 / § 5 ArbZG are checked once for the whole day (a 换包 after midnight keeps the
            # work date, its segment starts on the next calendar day), before any of its drafts is added
            day_hours = round(max(0, gross_day - brk_day) / 60, 2)
            seg_hours = (_share_hours([max(0, length - (rb + x)) for (_, _, rb, length), x in zip(windows, shares)], day_hours)
                         if len(parts) > 1 else None)
            day_findings = (arbzg_violations(db, employee_id=employee.id, work_date=work_date, start_time=_hhmm(pairs[0][0]),
                                             end_time=_hhmm(pairs[-1][1]), hours=day_hours, break_minutes=brk_day)
                            if len(parts) > 1 else None)
            for k, ((package_id, _run), (start, end, recorded_break, gross), extra) in enumerate(zip(parts, windows, shares)):
                brk = recorded_break + extra
                note = "Aus Stempelzeiten erzeugt / 由打卡记录自动生成"
                if len(parts) > 1:
                    note += (f"；这一天在这个仓按工作包分成 {len(parts)} 段（换包或不同工作包的班），这是第 {k + 1} 段"
                             + ("；这一段还待归属，没挂工作包：HR 归属后挂上" if package_id is None else ""))
                    if extra:
                        note += f"；未打卡记录休息，按 § 4 ArbZG 全天要 {brk_day} 分钟，这一段计 {brk} 分钟，请核实"
                elif brk > recorded_break:
                    note += f"；工人申报休息 {brk} 分钟（打卡记录 {recorded_break} 分钟）"
                if k == 0 and gross_day > 6 * 60:
                    if answer == "no":
                        note += "；工人申报没有休息：工时不减，按 § 4 ArbZG 记一条工时法问题"
                    elif answer is None:
                        note += "；未申报休息：按打卡记录计，工时不减；工人或组长可在 48 小时内申报"
                if dst:
                    note += f"；这一班跨过夏令时 / 冬令时切换，时长按实际经过的时间计（{'+' if dst > 0 else ''}{dst} 分钟）"
                if len(parts) == 1 and package_id is None and any(e.work_package_id for e in rows):
                    note += "；这一天的班挂在不同的工作包上（或有的班还待归属），工时没挂工作包：请按班拆开，各自挂工作包"
                settlement = employee.settlement_type if employee.settlement_type in {"hourly", "hourly_kpi"} else "hourly"
                rate = float(employee.hourly_rate or 0)
                floor = minimum_wage_floor(db, work_date, employee.id)
                if employee.source_type == "own" and rate < floor:
                    rate = floor
                    note += f"；员工档案时薪缺失或低于最低工资，暂按 €{rate:.2f}/h 计，请补全档案"
                ts = Timesheet(
                    ts_no=_next_ts_no(db), employee_id=employee.id, emp_no=employee.emp_no, emp_name=employee.name,
                    emp_grade=employee.grade, source_type=employee.source_type, supplier_id=employee.supplier_id,
                    biz_line=employee.biz_line, work_date=work_date,
                    warehouse_code=warehouse_code or employee.primary_warehouse,
                    work_package_id=package_id,
                    start_time=_hhmm(start), end_time=_hhmm(end), break_minutes=brk,
                    hours=seg_hours[k] if seg_hours is not None else round(max(0, gross - brk) / 60, 2),
                    settlement_type=settlement,
                    base_rate=rate, approval_status="draft", origin="clock", notes=note,
                )
                _compute_and_set_amounts(ts, employee, keep_hours=True, start_day=start // (24 * 60),
                                         start_fold=punch_fold(work_date, start, _run[0][2]),
                                         end_fold=punch_fold(work_date, end, parts[k + 1][1][0][2] if k + 1 < len(parts) else _run[-1][3]))   # the hours are counted above, also when they are 0
                findings = day_findings if day_findings is not None else arbzg_violations(
                    db, employee_id=employee.id, work_date=work_date, start_time=ts.start_time,
                    end_time=ts.end_time, hours=ts.hours, break_minutes=ts.break_minutes)
                ts.arbzg_flags = json.dumps(findings, ensure_ascii=False) if findings else None
                db.add(ts)
                db.flush()
                created += 1
    if commit:
        db.commit()
    else:
        db.flush()
    return {"date_from": date_from.isoformat(), "date_to": date_to.isoformat(), "created": created,
            "skipped_existing": skipped_existing, "incomplete_days": incomplete, "actor": actor}


def draft_due_from_clock(db) -> int:
    """Hourly HR job: draft the completed days of the last week."""
    from backend.services import settings_store
    from backend.services.access import business_date

    if not settings_store.get("clock_auto_timesheets"):
        return 0
    yesterday = business_date() - timedelta(days=1)
    db.info["actor"] = ("system", None)
    return draft_from_clock(db, yesterday - timedelta(days=AUTO_DRAFT_LOOKBACK_DAYS - 1), yesterday)["created"]

