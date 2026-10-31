"""Steuerfreie Sonntags-, Feiertags- und Nachtzuschläge (§ 3b EStG, § 1 Abs. 1 Nr. 1 SvEV).

The shift bonus a worker is paid (amount_bonus, see settlement_calc: night 22–6 +25 %, Saturday/Sunday +50 %,
public holiday +100 %) is split here — without changing what anyone is paid — into
  · steuer- und beitragsfrei   (§ 3b-eligible rate, hourly base up to 25 €)
  · steuerfrei, beitragspflichtig (§ 3b-eligible rate, hourly base 25–50 €)
  · steuer- und beitragspflichtig (the rest: Saturday bonus, rates above the § 3b caps, base above 50 €)

§ 3b caps per minute actually worked (they add up: night + Sunday/holiday):
  night 20–6 Uhr 25 %; 0–4 Uhr 40 % when the work began before midnight;
  Sunday 50 %; public holiday and 24.12./31.12. from 14 Uhr 125 %; 25./26.12. and 1.5. 150 %;
  Sunday/holiday also covers 0–4 Uhr of the next day when the work began before midnight.
Without start and end time there is no proof of when the work was done: the whole bonus stays taxable.
Breaks are taken out proportionally across the shift.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Callable, Optional

from backend.services.labor_law import public_holidays, shift_window

GRUNDLOHN_TAX_CAP = 50.0  # € per hour, § 3b Abs. 2 S. 1 EStG
GRUNDLOHN_SV_CAP = 25.0   # € per hour, § 1 Abs. 1 Nr. 1 SvEV

# What the company pays today (settlement_calc) — needed to know which part of a minute's bonus is which.
PAID_NIGHT, PAID_WEEKEND, PAID_HOLIDAY = 0.25, 0.5, 1.0


def _holiday_rate(day: date, minute_of_day: int, holidays: set[date]) -> float:
    if (day.month, day.day) in {(12, 25), (12, 26), (5, 1)}:
        return 1.5
    if day in holidays:
        return 1.25
    if (day.month, day.day) in {(12, 24), (12, 31)} and minute_of_day >= 14 * 60:
        return 1.25
    return 0.0


def split_minutes(work_date: date, start_time, end_time, worked_hours: float,
                  holidays_for: Optional[Callable[[int], set[date]]] = None) -> Optional[dict]:
    """Rate-minutes of the shift: paid (as settlement_calc pays), § 3b-free part of it, and the
    hours per window for the report. None when the shift times are unknown."""
    window = shift_window(work_date, start_time, end_time)
    if window is None:
        return None
    begin, finish = window
    elapsed = (finish - begin).total_seconds() / 60
    if elapsed <= 0:
        return None
    scale = min(1.0, max(0.0, float(worked_hours or 0) * 60 / elapsed)) if worked_hours else 1.0
    cache: dict[int, set[date]] = {}
    hol = lambda y: cache.setdefault(y, (holidays_for or public_holidays)(y))  # noqa: E731
    shift_is_holiday = work_date in hol(work_date.year)

    paid = free = 0.0
    hours = {"night": 0.0, "night_unpaid_20_22": 0.0, "saturday": 0.0, "sunday": 0.0, "holiday": 0.0}
    m = begin
    while m < finish:
        day, mod = m.date(), m.hour * 60 + m.minute
        started_before_midnight = begin.date() < day
        # what is paid for this minute
        is_paid_night = mod < 6 * 60 or mod >= 22 * 60
        p_night = PAID_NIGHT if (is_paid_night and not shift_is_holiday) else 0.0
        p_weekend = PAID_WEEKEND if (day.weekday() >= 5 and not shift_is_holiday) else 0.0
        p_holiday = PAID_HOLIDAY if shift_is_holiday else 0.0
        p = p_night + p_weekend + p_holiday
        # § 3b cap for this minute
        night_cap = 0.0
        if mod >= 20 * 60 or mod < 6 * 60:
            night_cap = 0.40 if (mod < 4 * 60 and started_before_midnight) else 0.25
        days = [day] + ([day - timedelta(days=1)] if mod < 4 * 60 and started_before_midnight else [])
        special = 0.0
        for d in days:
            h = _holiday_rate(d, mod if d == day else 24 * 60, hol(d.year))
            special = max(special, h if h else (0.5 if d.weekday() == 6 else 0.0))
        # each paid component only against its own cap: a Saturday bonus never becomes "night"
        paid += p
        if shift_is_holiday:
            free += min(p_holiday, night_cap + special)
        else:
            free += min(p_night, night_cap) + min(p_weekend, special)
        if night_cap and is_paid_night:
            hours["night"] += 1
        if 20 * 60 <= mod < 22 * 60 and not shift_is_holiday:
            hours["night_unpaid_20_22"] += 1
        if special >= 1.25:
            hours["holiday"] += 1
        elif special:
            hours["sunday"] += 1
        elif day.weekday() == 5:
            hours["saturday"] += 1
        m += timedelta(minutes=1)
    return {"paid": paid * scale, "free": free * scale, "hours": {k: round(v * scale / 60, 2) for k, v in hours.items()}}


def split_bonus(t, holidays_for=None) -> dict:
    """Split one timesheet row's shift bonus. Returns tax_free, sv_free (part of tax_free), taxable, plus hours."""
    bonus = round(float(getattr(t, "amount_bonus", 0) or 0), 2)
    out = {"bonus": bonus, "tax_free": 0.0, "sv_free": 0.0, "taxable": bonus, "proof": False,
           "hours": {"night": 0.0, "night_unpaid_20_22": 0.0, "saturday": 0.0, "sunday": 0.0, "holiday": 0.0}, "base_rate": 0.0}
    hours = float(getattr(t, "hours", 0) or 0)
    mins = split_minutes(t.work_date, getattr(t, "start_time", None), getattr(t, "end_time", None), hours, holidays_for)
    if mins is None:
        return out
    out["hours"] = mins["hours"]
    out["proof"] = True
    # base per hour the bonus was calculated on (what settlement_calc multiplies by the rate)
    if t.settlement_type == "piece":
        base_total = float(t.amount_piece or 0)
    elif t.settlement_type == "hourly_kpi":
        base_total = float(t.amount_hourly or 0) + float(t.amount_kpi or 0)
    else:
        base_total = float(t.amount_hourly or 0)
    base_rate = base_total / hours if hours > 0 else 0.0
    out["base_rate"] = round(base_rate, 2)
    if bonus <= 0 or mins["paid"] <= 0 or base_rate <= 0:
        return out
    share = min(1.0, mins["free"] / mins["paid"])  # which part of the paid bonus falls under § 3b
    free_hours_rate = mins["free"] / 60             # Σ rate × hours that are free
    tax_free = min(bonus * share, free_hours_rate * min(base_rate, GRUNDLOHN_TAX_CAP))
    sv_free = min(tax_free, free_hours_rate * min(base_rate, GRUNDLOHN_SV_CAP))
    out.update(tax_free=round(tax_free, 2), sv_free=round(sv_free, 2), taxable=round(bonus - round(tax_free, 2), 2))
    return out


def summarize(rows) -> dict:
    total = {"bonus": 0.0, "tax_free": 0.0, "sv_free": 0.0, "taxable": 0.0, "unproven": 0.0,
             "hours": {"night": 0.0, "night_unpaid_20_22": 0.0, "saturday": 0.0, "sunday": 0.0, "holiday": 0.0},
             "unpaid_20_22_value": 0.0}
    for t in rows:
        s = split_bonus(t)
        for k in ("bonus", "tax_free", "sv_free", "taxable"):
            total[k] += s[k]
        if not s["proof"]:
            total["unproven"] += s["bonus"]
        for k, v in s["hours"].items():
            total["hours"][k] += v
        # 20–22 Uhr is § 3b night time but not paid today: what a 25 % bonus there would cost (fully tax/SV-free up to 25 €)
        total["unpaid_20_22_value"] += s["hours"]["night_unpaid_20_22"] * 0.25 * min(s["base_rate"], GRUNDLOHN_SV_CAP)
    for k in ("bonus", "tax_free", "sv_free", "taxable", "unproven", "unpaid_20_22_value"):
        total[k] = round(total[k], 2)
    total["hours"] = {k: round(v, 2) for k, v in total["hours"].items()}
    return total
