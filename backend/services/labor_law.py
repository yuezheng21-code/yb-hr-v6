"""
Statutory checks applied when working time is recorded or paid.

· Mindestlohn (MiLoG): effective-dated floor from minimum_wage_rules. The general scope
  DE_GENERAL always applies; further scopes (e.g. a Zeitarbeit tariff floor) are added via
  the system setting ``minimum_wage_scopes`` and the highest applicable rate wins.
· ArbZG: §3 daily maximum (10 h), §4 breaks (30 min > 6 h, 45 min > 9 h), §5 rest period
  (11 h), §9 Sunday/public-holiday work (warning only; §10 exceptions are case-by-case).

Violations never silently change the hours: the record has to show what was really worked.
Errors must be acknowledged with a reason, are stored on the timesheet and show up in the
compliance overview so the cause can be addressed.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from typing import Optional

from sqlalchemy import or_, select

from backend.services import settings_store
from backend.services.compliance import ARBZG

# Used only until the effective-dated official rules have been seeded (Fünfte MiLoV).
_FALLBACK_MINIMUM_WAGE = ((date(2027, 1, 1), 14.60), (date(2026, 1, 1), 13.90), (date(2025, 1, 1), 12.82))


def statutory_minimum_wage(on_date: date) -> float:
    """General statutory minimum (MiLoV schedule) without a database lookup."""
    for effective_from, rate in _FALLBACK_MINIMUM_WAGE:
        if on_date >= effective_from:
            return rate
    return 0.0


def minimum_wage_scopes() -> list[str]:
    raw = str(settings_store.get("minimum_wage_scopes") or "")
    extra = [part.strip().upper() for part in raw.split(",") if part.strip()]
    return ["DE_GENERAL", *[scope for scope in extra if scope != "DE_GENERAL"]]


def is_rental579_employee(db, employee_id: Optional[int], on_date: date) -> bool:
    """Is the employee an agency worker of the group that day (实施总计划 0.2 / K23): the employer of the day
    (contract_coverage.employer_on — the contract in force, else the company recorded on the employee) is the group's
    temporary-work agency, the company with the AÜG role (Rental 579). Decides the AÜG wage floor (§ 3a AÜG
    Lohnuntergrenze) every day of the employment — on an AÜG placement, lent within the group to a Werkvertrag /
    Dienstvertrag package, and on days without any assignment (§ 8 Abs. 5 AÜG covers the periods between placements
    too). The work package model of the day plays no part; is_aueg_on (an AÜG placement that day) is the separate
    question of the mixing gates."""
    if employee_id is None:
        return False
    from backend.models.group import LegalEntity
    from backend.services.contract_coverage import employer_on
    from backend.services.group import roles_of

    entity_id = employer_on(db, employee_id, on_date)
    return entity_id is not None and "aueg" in roles_of(db.get(LegalEntity, entity_id))


def is_aueg_on(db, employee_id: int, on_date: date) -> bool:
    """Is the employee working as a temporary agency worker that day: assigned (驻场编制) to a work package
    whose delivery model is Arbeitnehmerüberlassung."""
    from backend.models.domain import WorkAssignment, WorkPackage

    return db.scalar(select(WorkAssignment.id).join(WorkPackage, WorkPackage.id == WorkAssignment.work_package_id).where(
        WorkAssignment.employee_id == employee_id, WorkPackage.delivery_model == "aueg",
        WorkAssignment.status.in_(["planned", "active", "completed"]),
        WorkAssignment.effective_from <= on_date,
        or_(WorkAssignment.effective_until.is_(None), WorkAssignment.effective_until >= on_date),
    ).limit(1)) is not None


def is_apprentice(db, employee_id: Optional[int], on_date: date) -> bool:
    """Is the employee in vocational training that day: the contract valid that day (contract_coverage: latest start,
    each version only for the days it covers; drafts and cancelled versions never count) is a Berufsausbildungsvertrag
    (contract type "ausbildung")."""
    if employee_id is None:
        return False
    from backend.models.personnel import EmployeeContract
    from backend.services.contract_coverage import COVERING, contract_on, coverage

    if db.scalar(select(EmployeeContract.id).where(   # cheap pre-check: no training version spans the day
        EmployeeContract.employee_id == employee_id, EmployeeContract.contract_type == "ausbildung",
        EmployeeContract.status.in_(COVERING), EmployeeContract.start_date <= on_date,
        or_(EmployeeContract.end_date.is_(None), EmployeeContract.end_date >= on_date),
    ).limit(1)) is None:
        return False
    c = contract_on(coverage(db, employee_id, on_date, on_date), on_date)
    return c is not None and c.contract_type == "ausbildung"


def minimum_wage_floor(db, on_date: date, employee_id: Optional[int] = None, *, apprentice_exempt: bool = True) -> float:
    """Highest hourly minimum that applies on ``on_date``.

    Without an employee: the floor for everyone (statutory minimum and any scope enabled in
    ``minimum_wage_scopes`` for all employees). With an employee of the group's agency company that day
    (is_rental579_employee: employer of the day, whatever the work package of the day is — lent to a Werkvertrag
    package, or no assignment at all), rules marked ``applies_to = "aueg"`` count as well: the AÜG Lohnuntergrenze
    (DE_AUEG_LPUG) for every one of them, a GVP tariff grade (GVP_<grade>) only for the person in that grade
    (_aueg_rule_applies), and the lowest GVP grade (the entry grade) for a person whose grade has no GVP rule
    (_aueg_rates, R-P4). So do they on a day the person is on an AÜG placement while the employer is recorded
    otherwise (legacy data): a floor never drops because a record is incomplete. Everyone else (Yuan Bo / CDW staff
    on Werkvertrag / Dienstvertrag work) gets the general floor (MiLoG).
    An apprentice that day has no hourly floor at all (§ 22 Abs. 3 MiLoG: the BBiG minimum allowance applies
    instead, see services/ausbildung.py) — every check, top-up and draft rate built on this function skips them.
    ``apprentice_exempt=False`` is for validating a new non-training contract (e.g. the Übernahme after the exam)."""
    from backend.models.hr_management import MinimumWageRule

    if apprentice_exempt and is_apprentice(db, employee_id, on_date):
        return 0.0
    active = (MinimumWageRule.effective_from <= on_date,
              or_(MinimumWageRule.effective_until.is_(None), MinimumWageRule.effective_until >= on_date))
    rates = list(db.scalars(select(MinimumWageRule.hourly_rate).where(
        MinimumWageRule.scope.in_(minimum_wage_scopes()),
        or_(MinimumWageRule.applies_to.is_(None), MinimumWageRule.applies_to == "all"), *active)).all())
    if not rates:  # official rules not seeded yet: the statutory schedule
        rates = [statutory_minimum_wage(on_date)]
    if employee_id is not None and (is_rental579_employee(db, employee_id, on_date) or is_aueg_on(db, employee_id, on_date)):
        rates.extend(_aueg_rates(db, employee_id, active))
    return float(max(rates))


def _aueg_rates(db, employee_id: int, active) -> list[float]:
    """The AÜG-only rates (applies_to = aueg, active on the day) that count for this agency worker: every non-GVP floor
    (DE_AUEG_LPUG); the GVP grade rule of the person's own grade (GVP_<grade>); and, R-P4, when the person's grade has
    no active GVP rule (empty, P1…P9, a typo), the lowest active GVP rule — the entry grade. An unclassified worker
    is never paid below the tariff entry grade (wage_policy.impact lists them as 「职级未对应 GVP 等级」 for HR to classify)."""
    from backend.models.hr_management import MinimumWageRule

    grade_scope = _gvp_grade_scope(db, employee_id)
    rates, own, gvp = [], [], []
    for scope, rate in db.execute(select(MinimumWageRule.scope, MinimumWageRule.hourly_rate).where(
            MinimumWageRule.applies_to == "aueg", *active)).all():
        if not _is_gvp_scope(scope):
            rates.append(rate)
        elif _aueg_rule_applies(scope, grade_scope):
            own.append(rate)
        else:
            gvp.append(rate)
    if own:
        rates.extend(own)
    elif gvp:
        rates.append(min(gvp))   # no rule for the person's grade: the entry grade, never the highest
    return rates


def gvp_grade_unmatched(db, on_date: date, employee_id: int) -> bool:
    """R-P4: an agency worker of the day whose grade has no active GVP_<grade> rule while GVP rules are registered — the
    floor falls back to the entry grade, so HR should set the person's EG grade (wage_policy.impact lists them)."""
    from backend.models.hr_management import MinimumWageRule

    if not (is_rental579_employee(db, employee_id, on_date) or is_aueg_on(db, employee_id, on_date)):
        return False
    active = (MinimumWageRule.effective_from <= on_date,
              or_(MinimumWageRule.effective_until.is_(None), MinimumWageRule.effective_until >= on_date))
    scopes = [s for s in db.scalars(select(MinimumWageRule.scope).where(MinimumWageRule.applies_to == "aueg", *active)).all()
              if _is_gvp_scope(s)]
    if not scopes:
        return False
    grade_scope = _gvp_grade_scope(db, employee_id)
    return not any(_aueg_rule_applies(s, grade_scope) for s in scopes)


GVP_SCOPE_PREFIX = "GVP"


def _gvp_grade_scope(db, employee_id: int) -> Optional[str]:
    """The GVP grade scope of this employee, GVP_<grade> (grade as recorded on the employee, e.g. EG3 → GVP_EG3)."""
    from backend.models.employee import Employee

    grade = db.scalar(select(Employee.grade).where(Employee.id == employee_id))
    grade = str(grade or "").strip().upper()
    return f"{GVP_SCOPE_PREFIX}_{grade}" if grade else None


def _aueg_rule_applies(scope: Optional[str], grade_scope: Optional[str]) -> bool:
    """people-7: an AÜG-only rule (applies_to = aueg) for an agency worker of the day. A floor for every agency worker
    (the Lohnuntergrenze DE_AUEG_LPUG, any scope not starting with GVP) always counts; a GVP tariff grade rule
    (GVP_EG1 … GVP_EGn) only for the person in that grade (GVP_<employee.grade>) — never the highest grade for everyone,
    which would raise every rate to it (an overpayment that cannot be taken back)."""
    scope = str(scope or "").strip().upper()
    if not scope.startswith(GVP_SCOPE_PREFIX):
        return True
    return grade_scope is not None and scope == grade_scope


def _is_gvp_scope(scope: Optional[str]) -> bool:
    return str(scope or "").strip().upper().startswith(GVP_SCOPE_PREFIX)


# ── ArbZG ───────────────────────────────────────────────────────────────────

def _parse_time(value) -> Optional[tuple[int, int]]:
    if not value:
        return None
    try:
        h, m = str(value).strip().split(":")[:2]
        return int(h), int(m)
    except (TypeError, ValueError):
        return None


def shift_window(work_date: date, start_time, end_time) -> Optional[tuple[datetime, datetime]]:
    start, end = _parse_time(start_time), _parse_time(end_time)
    if start is None or end is None or start == end:
        return None
    begin = datetime.combine(work_date, datetime.min.time()).replace(hour=start[0], minute=start[1])
    finish = datetime.combine(work_date, datetime.min.time()).replace(hour=end[0], minute=end[1])
    if finish <= begin:
        finish += timedelta(days=1)
    return begin, finish


def _easter(year: int) -> date:
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    return date(year, month, (h + l - 7 * m + 114) % 31 + 1)


# State-specific public holidays (Bundesland codes); nationwide ones are always included.
_STATE_FIXED = {"BW": [(1, 6), (11, 1)], "BY": [(1, 6), (8, 15), (11, 1)], "BE": [(3, 8)], "BB": [(10, 31)],
                "HB": [(10, 31)], "HH": [(10, 31)], "MV": [(3, 8), (10, 31)], "NI": [(10, 31)], "NW": [(11, 1)],
                "RP": [(11, 1)], "SL": [(8, 15), (11, 1)], "SN": [(10, 31)], "ST": [(1, 6), (10, 31)],
                "SH": [(10, 31)], "TH": [(9, 20), (10, 31)]}
_CORPUS_CHRISTI = {"BW", "BY", "HE", "NW", "RP", "SL"}


def public_holidays(year: int, state: Optional[str] = None) -> set[date]:
    state = (state or str(settings_store.get("holiday_state") or "NW")).upper()
    easter = _easter(year)
    days = {date(year, 1, 1), date(year, 5, 1), date(year, 10, 3), date(year, 12, 25), date(year, 12, 26),
            easter - timedelta(days=2), easter + timedelta(days=1), easter + timedelta(days=39),
            easter + timedelta(days=50)}
    if state in _CORPUS_CHRISTI:
        days.add(easter + timedelta(days=60))
    days.update(date(year, m, d) for m, d in _STATE_FIXED.get(state, []))
    return days


def is_public_holiday(day: date) -> bool:
    return day in public_holidays(day.year)


def arbzg_violations(db, *, employee_id: int, work_date: date, start_time, end_time, hours: float,
                     break_minutes: int, exclude_id: Optional[int] = None) -> list[dict]:
    """Check one shift against the employee's other recorded shifts (rejected rows are ignored)."""
    from backend.models.timesheet import Timesheet

    others = db.scalars(select(Timesheet).where(
        Timesheet.employee_id == employee_id,
        Timesheet.work_date >= work_date - timedelta(days=1),
        Timesheet.work_date <= work_date + timedelta(days=1),
        Timesheet.approval_status != "rejected",
        *( [Timesheet.id != exclude_id] if exclude_id else [] ),
    )).all()
    same_day = [row for row in others if row.work_date == work_date]
    day_hours = round(float(hours or 0) + sum(float(row.hours or 0) for row in same_day), 2)
    day_breaks = int(break_minutes or 0) + sum(int(row.break_minutes or 0) for row in same_day)
    limit = float(ARBZG["daily_hard_limit"])
    out: list[dict] = []
    if day_hours > limit:
        out.append({"code": "daily_max", "severity": "error", "law": "ArbZG §3",
                    "message": f"{work_date}: 当日工时 {day_hours}h 超过上限 {limit:g}h"})
    required_break = 45 if day_hours > 9 else 30 if day_hours > 6 else 0
    if day_breaks < required_break:
        out.append({"code": "break", "severity": "error", "law": "ArbZG §4",
                    "message": f"{work_date}: 工作 {day_hours}h 至少需休息 {required_break} 分钟，已记录 {day_breaks} 分钟"})

    window = shift_window(work_date, start_time, end_time)
    if window:
        begin, finish = window
        min_rest = timedelta(hours=float(ARBZG["rest_min_hours"]))
        for row in others:
            other = shift_window(row.work_date, row.start_time, row.end_time)
            if not other:
                continue
            if other[0] < finish and begin < other[1]:
                out.append({"code": "overlap", "severity": "error", "law": "Arbeitszeitnachweis",
                            "message": f"与 {row.ts_no}（{row.work_date} {row.start_time}–{row.end_time}）时间重叠"})
                continue
            gap = begin - other[1] if other[1] <= begin else other[0] - finish
            # Several entries on the same day (e.g. split shift, two warehouses) are not a rest period.
            if row.work_date != work_date and timedelta(0) <= gap < min_rest:
                out.append({"code": "rest", "severity": "error", "law": "ArbZG §5",
                            "message": f"与 {row.ts_no}（{row.work_date}）之间休息 {gap.total_seconds() / 3600:.1f}h，不足 {min_rest.total_seconds() / 3600:g}h"})
    if work_date.weekday() == 6 or is_public_holiday(work_date):
        out.append({"code": "sunday_holiday", "severity": "warning", "law": "ArbZG §9/§10/§11",
                    "message": f"{work_date} 为周日/法定节假日：须有 §10 例外依据，并在两周（节假日八周）内安排补休日"})
    return out


def enforce_arbzg(violations: list[dict], ack_reason: Optional[str]) -> Optional[str]:
    """Raise unless every error is acknowledged; returns the JSON to store on the record."""
    from fastapi import HTTPException

    if not violations:
        return None
    errors = [v for v in violations if v["severity"] == "error"]
    if errors and not (ack_reason or "").strip():
        raise HTTPException(422, {"code": "arbzg", "message": "；".join(v["message"] for v in errors)
                                  + "。如实际确实如此，请填写原因后确认保存（记录将进入合规清单）。",
                                  "violations": violations})
    return json.dumps(violations, ensure_ascii=False)
