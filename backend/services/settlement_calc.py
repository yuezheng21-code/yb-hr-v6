"""
渊博579 HR V7 — Settlement Calculation Engine

Business rules:
  hourly:      amount = base_rate × hours
  piece:       amount = piece_rate × pieces
  hourly_kpi:  amount = base_rate × hours × (1 + kpi_ratio)
  container:   amount = group_pay / group_size (equal) or by coefficient/hours

Shift bonuses (on top of base, pro rata for the minutes inside each window):
  Night   (22:00–06:00): +25%
  Weekend (Sat/Sun):     +50%
  Holiday:               +100%   (whole shift)
"""
from __future__ import annotations
from datetime import date, datetime, time, timedelta
from typing import Optional

from backend.services.shifts import spans_clock_change, to_utc


def _time_to_minutes(t: str) -> int:
    """'HH:MM' or 'HH:MM:SS' → minutes from midnight."""
    try:
        h, m = str(t).strip().split(":")[:2]  # accepts "HH:MM" and "HH:MM:SS"
        return int(h) * 60 + int(m)
    except Exception:
        return 0


NIGHT_BONUS = 0.25     # 22:00–06:00
WEEKEND_BONUS = 0.5    # Saturday / Sunday
HOLIDAY_BONUS = 1.0    # public holiday (replaces the other bonuses)


def calc_shift_bonus_rate(work_date: date, start_time: str = "08:00", end_time: str = "16:00",
                          is_holiday: bool = False) -> float:
    """
    Effective bonus rate for the whole shift, weighted by the minutes that actually fall into
    each bonus window (e.g. 18:00–02:00 → 4 of 8 hours at night → +12.5 %).
    Night and weekend bonuses stack minute by minute; a public holiday on the shift date
    returns +100 % for the shift.
    """
    if is_holiday:
        return HOLIDAY_BONUS
    start_m = _time_to_minutes(start_time)
    end_m = _time_to_minutes(end_time)
    if end_m == start_m:
        return 0.0
    if end_m < start_m:
        end_m += 24 * 60
    total = end_m - start_m
    weighted = 0.0
    # Walk the shift in segments split at 06:00, 22:00 and midnight.
    minute = start_m
    while minute < end_m:
        day_offset, clock = divmod(minute, 24 * 60)
        boundaries = [b for b in (6 * 60, 22 * 60, 24 * 60) if b > clock]
        segment_end = min(end_m, day_offset * 24 * 60 + boundaries[0])
        length = segment_end - minute
        rate = 0.0
        if clock < 6 * 60 or clock >= 22 * 60:
            rate += NIGHT_BONUS
        if (work_date.weekday() + day_offset) % 7 >= 5:
            rate += WEEKEND_BONUS
        weighted += rate * length
        minute = segment_end
    return round(weighted / total, 4)


def compute_hours(start_time: str, end_time: str, break_minutes: int = 0, work_date: Optional[date] = None) -> float:
    """Compute effective work hours from start/end times. With the ``work_date`` the shift starts on, the time that really
    passed is counted (F-23): the night of the March clock change is 7 hours between 22:00 and 06:00, the October one 9.
    A start after midnight that belongs to the shift of ``work_date`` (a segment of a night shift) is read on the work date
    itself, so a change in front of it is not seen — that case is the draft's, which knows the punches."""
    start_m = _time_to_minutes(start_time)
    end_m = _time_to_minutes(end_time)
    if end_m == start_m:
        return 0.0  # identical start/end is a data-entry error, not a 24h shift
    if end_m < start_m:
        end_m += 24 * 60  # overnight shift
    elapsed = end_m - start_m
    if work_date is not None and spans_clock_change(work_date):
        midnight = datetime.combine(work_date, time(0, 0))
        elapsed = int((to_utc(midnight + timedelta(minutes=end_m)) - to_utc(midnight + timedelta(minutes=start_m))).total_seconds() // 60)
    net_minutes = elapsed - break_minutes
    return round(max(0.0, net_minutes / 60), 2)


def calc_settlement(
    settlement_type: str,
    hours: float,
    base_rate: float,
    kpi_ratio: float = 0.0,
    pieces: int = 0,
    piece_rate: float = 0.0,
    group_pay: float = 0.0,
    group_size: int = 1,
    shift_bonus_rate: float = 0.0,
) -> dict:
    """
    Calculate all amount fields for a timesheet row.

    Returns dict with keys:
      amount_hourly, amount_piece, amount_kpi, amount_bonus, amount_deduction, amount_total
    """
    amount_hourly = 0.0
    amount_piece = 0.0
    amount_kpi = 0.0
    amount_bonus = 0.0
    amount_deduction = 0.0

    if settlement_type == "hourly":
        amount_hourly = round(base_rate * hours, 2)
        amount_bonus = round(amount_hourly * shift_bonus_rate, 2)

    elif settlement_type == "piece":
        amount_piece = round(piece_rate * pieces, 2)
        amount_bonus = round(amount_piece * shift_bonus_rate, 2)

    elif settlement_type == "hourly_kpi":
        base_pay = base_rate * hours
        amount_hourly = round(base_pay, 2)
        amount_kpi = round(base_pay * kpi_ratio, 2)
        amount_bonus = round((amount_hourly + amount_kpi) * shift_bonus_rate, 2)

    elif settlement_type == "container":
        group_size = max(1, group_size)
        amount_hourly = round(group_pay / group_size, 2)
        amount_bonus = round(amount_hourly * shift_bonus_rate, 2)

    amount_total = round(amount_hourly + amount_piece + amount_kpi + amount_bonus - amount_deduction, 2)
    return {
        "amount_hourly": amount_hourly,
        "amount_piece": amount_piece,
        "amount_kpi": amount_kpi,
        "amount_bonus": amount_bonus,
        "amount_deduction": amount_deduction,
        "amount_total": amount_total,
    }
