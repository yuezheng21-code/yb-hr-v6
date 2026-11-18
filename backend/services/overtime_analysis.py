"""超时分析 (owner, 2026-11-18, 「到点必须下班、缺口用临时工补」第一步): where long days come from, before deciding what to
change — which sites, which weekdays, which customer's work, which people; and a rough reading of the cause.

Counted from the recorded working time (timesheet rows that are not rejected: drafts from the punches included), per person
and day over all sites: > 8 h (beyond the regular day of § 3 ArbZG, to be evened out within 6 months), > 9 h, > 10 h (the
daily maximum). A person's day belongs to the site and the customer with most of its hours. Nothing here changes a
record.

Cause (a hint, not a finding) per site:
- 班次排得长: long days are the rule there (LONG_BY_DESIGN of all person-days are over 9 h);
- otherwise each day with somebody over 9 h is read against the usual headcount of that site on that weekday: fewer people
  than usual (SHORT_STAFFED of the median) → 人手少; as many or more → 活多或货来晚."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from statistics import median
from typing import Iterable, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

REGULAR_DAY = 8.0
WATCH_DAY = 9.0
LONG_BY_DESIGN = 0.4
SHORT_STAFFED = 0.85
WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
NO_CUSTOMER = "未归属客户"


def _bucket() -> dict:
    return {"person_days": 0, "over8": 0, "over9": 0, "over10": 0, "excess_hours": 0.0, "people": set(), "people_over9": set()}


def _add(bucket: dict, employee_id: int, hours: float, limit: float) -> None:
    bucket["person_days"] += 1
    bucket["people"].add(employee_id)
    if hours > REGULAR_DAY:
        bucket["over8"] += 1
        bucket["excess_hours"] += hours - REGULAR_DAY
    if hours > WATCH_DAY:
        bucket["over9"] += 1
        bucket["people_over9"].add(employee_id)
    if hours > limit:
        bucket["over10"] += 1


def _out(bucket: dict) -> dict:
    days = bucket["person_days"]
    return {"person_days": days, "over8": bucket["over8"], "over9": bucket["over9"], "over10": bucket["over10"],
            "excess_hours": round(bucket["excess_hours"], 1), "people": len(bucket["people"]),
            "people_over9": len(bucket["people_over9"]),
            "over9_share": round(bucket["over9"] / days, 3) if days else 0.0}


def _customers(db: Session, package_ids: Iterable[int], warehouse_codes: Iterable[str]) -> tuple[dict, dict]:
    """(package id → customer name, warehouse code → customer name where the site serves exactly one customer)."""
    from backend.models.domain import CustomerWarehouseLink, WorkPackage
    from backend.models.finance import Customer
    names = {c.id: c.name for c in db.scalars(select(Customer)).all()}
    by_package = {p.id: names.get(p.customer_id) for p in db.scalars(
        select(WorkPackage).where(WorkPackage.id.in_(list(package_ids) or [-1]))).all()}
    per_site: dict[str, set] = defaultdict(set)
    for link in db.scalars(select(CustomerWarehouseLink).where(
            CustomerWarehouseLink.warehouse_code.in_(list(warehouse_codes) or ["-"]))).all():
        per_site[link.warehouse_code].add(link.customer_id)
    by_site = {code: names.get(next(iter(ids))) for code, ids in per_site.items() if len(ids) == 1}
    return by_package, by_site


def analyse(db: Session, rows, date_from: date, date_to: date, *, daily_limit: float = 10.0, top: int = 25) -> dict:
    """``rows``: the timesheet rows in scope (already filtered by caller: range, not rejected, the user's sites)."""
    rows = list(rows)
    by_package, by_site = _customers(db, {r.work_package_id for r in rows if r.work_package_id}, {r.warehouse_code for r in rows})
    # one entry per person and day: hours, hours per site, hours per customer
    days: dict[tuple, dict] = {}
    for r in rows:
        hours = float(r.hours or 0)
        if hours <= 0:
            continue
        day = days.setdefault((r.employee_id, r.work_date), {"hours": 0.0, "sites": defaultdict(float),
                                                             "customers": defaultdict(float), "name": r.emp_name,
                                                             "emp_no": r.emp_no, "source_type": r.source_type or "own"})
        day["hours"] += hours
        day["sites"][r.warehouse_code] += hours
        day["customers"][by_package.get(r.work_package_id) or by_site.get(r.warehouse_code) or NO_CUSTOMER] += hours

    total = _bucket()
    sites: dict[str, dict] = defaultdict(_bucket)
    weekdays: dict[int, dict] = defaultdict(_bucket)
    customers: dict[str, dict] = defaultdict(_bucket)
    weeks: dict[str, dict] = defaultdict(_bucket)
    people: dict[int, dict] = {}
    site_days: dict[tuple, dict] = defaultdict(lambda: {"headcount": 0, "over9": 0})
    for (employee_id, work_date), day in days.items():
        hours = round(day["hours"], 2)
        site = max(day["sites"], key=day["sites"].get)
        customer = max(day["customers"], key=day["customers"].get)
        year, week, _ = work_date.isocalendar()
        for bucket in (total, sites[site], weekdays[work_date.weekday()], customers[customer], weeks[f"{year}-W{week:02d}"]):
            _add(bucket, employee_id, hours, daily_limit)
        cell = site_days[(site, work_date)]
        cell["headcount"] += 1
        cell["over9"] += hours > WATCH_DAY
        person = people.setdefault(employee_id, {"employee_id": employee_id, "name": day["name"], "emp_no": day["emp_no"],
                                                 "source_type": day["source_type"], "days": 0, "hours": 0.0, "over9": 0,
                                                 "over10": 0, "longest": 0.0, "sites": defaultdict(int),
                                                 "first": work_date, "last": work_date})
        person["days"] += 1
        person["hours"] += hours
        person["over9"] += hours > WATCH_DAY
        person["over10"] += hours > daily_limit
        person["longest"] = max(person["longest"], hours)
        person["sites"][site] += 1
        person["first"], person["last"] = min(person["first"], work_date), max(person["last"], work_date)

    # usual headcount of a site on a weekday (median over the days it worked) → the cause hint
    usual: dict[tuple, float] = {}
    grouped: dict[tuple, list] = defaultdict(list)
    for (site, work_date), cell in site_days.items():
        grouped[(site, work_date.weekday())].append(cell["headcount"])
    for key, counts in grouped.items():
        usual[key] = median(counts)
    causes: dict[str, dict] = defaultdict(lambda: {"days_long": 0, "days_short_staffed": 0, "days_full_staffed": 0})
    for (site, work_date), cell in site_days.items():
        if not cell["over9"]:
            continue
        cause = causes[site]
        cause["days_long"] += 1
        short = cell["headcount"] < SHORT_STAFFED * usual[(site, work_date.weekday())]
        cause["days_short_staffed" if short else "days_full_staffed"] += 1

    def site_row(code: str, bucket: dict) -> dict:
        row = {"warehouse_code": code, **_out(bucket), **causes[code]}
        if not row["over9"]:
            row["cause"], row["cause_label"] = "none", "没有超过 9 小时的"
        elif row["over9_share"] >= LONG_BY_DESIGN:
            row["cause"], row["cause_label"] = "design", "班次本身排得长"
        elif row["days_short_staffed"] > row["days_full_staffed"]:
            row["cause"], row["cause_label"] = "short_staffed", "多数是人手少的日子"
        else:
            row["cause"], row["cause_label"] = "volume", "多数是活多或货来晚的日子"
        return row

    def person_row(person: dict) -> dict:
        span_weeks = max(1.0, ((person["last"] - person["first"]).days + 1) / 7)
        return {"employee_id": person["employee_id"], "name": person["name"], "emp_no": person["emp_no"],
                "source_type": person["source_type"], "warehouse_code": max(person["sites"], key=person["sites"].get),
                "days": person["days"], "over9": person["over9"], "over10": person["over10"],
                "longest": round(person["longest"], 2), "hours": round(person["hours"], 1),
                # hours per week between the first and the last day worked in the range (48 h is the § 3 ArbZG average)
                "week_hours": round(person["hours"] / span_weeks, 1)}

    ranked = sorted((p for p in people.values() if p["over9"]), key=lambda p: (-p["over10"], -p["over9"], -p["hours"]))
    return {
        "date_from": date_from.isoformat(), "date_to": date_to.isoformat(), "daily_limit": daily_limit,
        "total": _out(total),
        "by_warehouse": sorted((site_row(code, b) for code, b in sites.items()), key=lambda r: (-r["over9"], -r["over8"], r["warehouse_code"])),
        "by_weekday": [{"weekday": n, "label": WEEKDAYS[n], **_out(weekdays[n])} for n in range(7) if weekdays[n]["person_days"]],
        "by_customer": sorted(({"customer": name, **_out(b)} for name, b in customers.items()), key=lambda r: (-r["over9"], -r["over8"], r["customer"])),
        "by_week": [{"week": key, **_out(weeks[key])} for key in sorted(weeks)],
        "people": [person_row(p) for p in ranked[:top]],
        "people_more": max(0, len(ranked) - top),
    }


def default_range(today: date, days: int = 91) -> tuple[date, date]:
    return today - timedelta(days=days), today
