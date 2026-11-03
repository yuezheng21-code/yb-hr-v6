"""
Draft timesheets from clock bookings.

For every employee and day with complete Kommen/Gehen pairs and no timesheet yet, a draft
timesheet is created per warehouse: start = first clock-in, end = last clock-out, recorded
pauses = gaps between the pairs. Under the default break policy ("statutory") a shift whose
recorded pauses fall short of § 4 ArbZG (30 min > 6 h, 45 min > 9 h) is booked with the statutory
minimum and the draft says so, so the warehouse can correct it before submitting. Drafts are
never submitted automatically; ArbZG findings are recorded on the row, not enforced.
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import date, timedelta
from typing import Optional

from sqlalchemy import select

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


def _pairs(events) -> Optional[list[tuple[int, int]]]:
    """In/out pairs in booking order as minutes on a running timeline (a booking earlier than the
    previous one rolls over midnight). Returns None when the day is still open or the sequence is
    broken (two clock-ins or a clock-out without clock-in), which needs manual review."""
    pairs, start, offset, previous = [], None, 0, None
    for e in events:
        minute = _minutes(e.clock_time) + offset
        if previous is not None and minute < previous:
            offset += 24 * 60
            minute += 24 * 60
        previous = minute
        if e.clock_type == "in":
            if start is not None:
                return None
            start = minute
        elif e.clock_type == "out":
            if start is None:
                return None
            pairs.append((start, minute))
            start = None
    if start is not None or not pairs:
        return None
    return pairs


def day_package(events) -> Optional[int]:
    """The work package of a day's clock events at one warehouse — only when every event carries the same one.
    B2-M3: since K2 a person may hold placements on several packages (other clients) at one warehouse on one day; a day
    whose shifts carry different packages, or where some shift has none (待归属, not linked), gets no package on the draft
    timesheet: it then waits in the 0.14 待归属 list instead of billing the whole day to one client (never too high)."""
    packages = {getattr(e, "work_package_id", None) for e in events}
    return packages.pop() if len(packages) == 1 else None


def draft_from_clock(db, date_from: date, date_to: date, *, employee_ids=None, actor: str = "system") -> dict:
    from backend.models.clock import ClockEvent
    from backend.models.employee import Employee
    from backend.models.timesheet import Timesheet
    from backend.routers.timesheets import _compute_and_set_amounts, _next_ts_no
    from backend.services import settings_store
    from backend.services.labor_law import arbzg_violations, minimum_wage_floor

    policy = str(settings_store.get("auto_break_policy") or "statutory")
    stmt = select(ClockEvent).where(ClockEvent.work_date >= date_from, ClockEvent.work_date <= date_to)
    if employee_ids is not None:
        stmt = stmt.where(ClockEvent.employee_id.in_(list(employee_ids) or [-1]))
    groups: dict[tuple, list] = defaultdict(list)
    for event in db.scalars(stmt.order_by(ClockEvent.employee_id, ClockEvent.work_date, ClockEvent.id)).all():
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
        for warehouse_code, rows in by_warehouse.items():
            pairs = _pairs(rows)
            if pairs is None:
                incomplete += 1
                continue
            start, end = pairs[0][0], pairs[-1][1]
            gross = end - start
            recorded_break = gross - sum(b - a for a, b in pairs)
            brk = statutory_break(gross, recorded_break) if policy == "statutory" else recorded_break
            note = "Aus Stempelzeiten erzeugt / 由打卡记录自动生成"
            if brk > recorded_break:
                note += f"；未打卡记录休息，按 § 4 ArbZG 计 {brk} 分钟，请核实"
            package_id = day_package(rows)
            if package_id is None and any(e.work_package_id for e in rows):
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
                hours=round(max(0, gross - brk) / 60, 2), settlement_type=settlement,
                base_rate=rate, approval_status="draft", origin="clock", notes=note,
            )
            _compute_and_set_amounts(ts, employee)
            findings = arbzg_violations(db, employee_id=employee.id, work_date=work_date, start_time=ts.start_time,
                                        end_time=ts.end_time, hours=ts.hours, break_minutes=ts.break_minutes)
            ts.arbzg_flags = json.dumps(findings, ensure_ascii=False) if findings else None
            db.add(ts)
            db.flush()
            created += 1
    db.commit()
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
