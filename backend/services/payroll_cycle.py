"""工资月节奏：每月固定一天出全部工资单，不等所有工时到齐。

· 按小时计薪的员工：截止时已确认的工时当月结算；之后才确认的（包括以前月份的），自动进下一个开放月份，
  工资条上写「Nachberechnung MM/JJJJ」。
· 固定月薪员工：每月发固定工资（入职 / 离职当月按应工作时数比例）；工时不影响工资，只进 Zeitkonto。
  变动部分（§3b 夜班/周日/节假日补贴、计件、KPI）一律在下个月发（Vormonatsprinzip）。
· 锁定（close）：这个月工资条结算了哪些工时就标记 paid_period，Zeitkonto 记账；之后的任何变化只会进下个月。

Zeitkonto（固定月薪员工）：
  应工作时数 = 合同周工时 / 每周工作日 × 工作日（不含法定节假日，入职前离职后不算）
  带薪假、病假等按应工作时数计为已完成；无薪假减少应工作时数
  学徒：职业学校按「每周上学天数 ÷ 每周工作日」计为已完成（§ 15 BBiG，算培训时间），不会变成负工时
  学徒在月中开始 / 结束培训：培训日按 1/30 月津贴（§ 18 Abs. 1 Satz 2 BBiG），其余日子按另一份合同（例如按小时）结算
  每月记入：实际工时 + 假期抵扣 − 应工作时数；以前月份迟到的工时在锁定时按差额补记（Nachtrag）
  检查：§2 Abs. 2 MiLoG 每月记入不超过合同工时的 50 %，12 个月内结清；余额上下限

雇主跟着劳动合同走（contract_coverage.employer_on）：月中换雇主公司（例如 15.11 前 Yuan Bo、16.11 起 Rental 579）是两段劳动关系，
每家公司一张工资条，只算自己那几天（固定月薪按自己那几天的应工作时数折算，MiLoG 补差和 Zeitkonto 记入也按每段劳动关系分别算，
only = 这段劳动关系的日子）。
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Optional

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from backend.models.employee import Employee
from backend.models.finance import PayrollPeriod, Payslip, ZeitkontoMonth
from backend.models.hr_management import TimeAccountEntry
from backend.models.personnel import EmployeeContract, LeaveRecord
from backend.models.timesheet import Timesheet
from backend.services import settings_store
from backend.services.contract_coverage import COVERING, Employers, contract_on, coverage
from backend.services.labor_law import minimum_wage_floor, public_holidays
from backend.services import pay_gate

PAID_LEAVE = {"urlaub", "krank", "kind_krank", "sonderurlaub", "sonstiges"}  # counted as hours done
UNPAID_LEAVE = {"unbezahlt", "elternzeit"}                                    # reduce the target


def month_range(period: str) -> tuple[date, date]:
    y, m = map(int, period.split("-"))
    start = date(y, m, 1)
    end = (date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1))
    return start, end


def shift_month(period: str, n: int) -> str:
    y, m = map(int, period.split("-"))
    idx = y * 12 + (m - 1) + n
    return f"{idx // 12:04d}-{idx % 12 + 1:02d}"


def label_month(period: str) -> str:
    y, m = period.split("-")
    return f"{m}/{y}"


def is_salaried(e: Employee) -> bool:
    return (e.pay_type or "hourly") == "salary" and bool(e.monthly_salary)


LIVE_CONTRACTS = COVERING   # versions that can cover a day; which days each one covers: services/contract_coverage.py


class DayPay:
    """How the hours of a day are paid for one employee: "allowance" (a training contract is the contract that day,
    § 17 BBiG), "salary" (fixed monthly salary) or "hourly". Without any training contract every day follows the current
    pay model. Otherwise each day follows the contract of that day: before a training by the hour (an Aushilfe whose pay
    was switched to the allowance on the training start; while that switch is still due, the current pay model), after it
    the current pay model (the Übernahme; by the hour while its switch back to hourly is still due). Each version counts
    only for the days it covers (contract_coverage: an 'amended' version up to its revision, never a cancelled one).
    ``covers``: the employee's coverage already at hand (services/paid_months, before and after a change)."""

    def __init__(self, db: Session, e: Employee, covers: Optional[list] = None):
        self.covers = coverage(db, e.id) if covers is None else covers
        self.trainings = [x for x in self.covers if x.contract.contract_type == "ausbildung"]
        self.training = bool(self.trainings)
        self.current = "salary" if is_salaried(e) else "hourly"
        self._cache: dict[date, str] = {}

    def contract(self, day: date) -> Optional[EmployeeContract]:
        return contract_on(self.covers, day)

    def __call__(self, day: date) -> str:
        if not self.training:
            return self.current
        if day not in self._cache:
            c = self.contract(day)
            later = [t.contract for t in self.trainings if t.start > day]
            if c is not None and c.contract_type == "ausbildung":
                kind = "allowance"
            elif later:
                kind = self.current if any(t.pay_switch_pending for t in later) else "hourly"
            elif any(x.contract.pay_switch_pending and x.contract.contract_type != "ausbildung" and x.start <= day
                     for x in self.covers):
                kind = "hourly"
            else:
                kind = self.current
            self._cache[day] = kind
        return self._cache[day]


def is_closed(db: Session, period: str) -> bool:
    p = db.get(PayrollPeriod, period)
    return bool(p and p.status == "closed")


def carry_months() -> int:
    return int(settings_store.get("payroll_carryover_months") or 3)


def _base_filter() -> tuple:
    """Rows payroll may pay: worker + employer confirmation, never the client's (services/pay_gate.pay_filter —
    booked own-staff rows; a quantity row also needs our quantity confirmation; a worker dispute does not hold the row)."""
    return pay_gate.pay_filter()


def window_start(period: str) -> date:
    """First day the normal run of ``period`` still pays late rows from (payroll_carryover_months)."""
    return month_range(shift_month(period, -carry_months()))[0]


def payroll_timesheets(db: Session, period: str) -> tuple[list[Timesheet], int]:
    """The timesheets this payroll month pays, and how many older unpaid ones fall outside the carry-over window.
    Closed month: exactly what it paid. Open month: everything confirmed and not yet paid up to its end
    (days covered by a fixed salary or a training allowance: only months before it — their variable pay always follows
    one month later; the days of such a month paid by the hour, e.g. an Aushilfe before the training start, are paid now).
    The one-time back pay (pay_gate.released_ids, 0.1) adds its released rows to this month whatever their age, and so
    does 0.1b for a row whose floor is already paid (its excess is owed once the quantity is confirmed, pay_parts)."""
    start, end = month_range(period)
    if is_closed(db, period):
        return db.scalars(select(Timesheet).where(Timesheet.paid_period == period)).all(), 0
    window = window_start(period)
    rows = db.scalars(select(Timesheet).where(*_base_filter(), Timesheet.paid_period.is_(None),
                                              Timesheet.work_date >= window, Timesheet.work_date <= end)).all()
    # older unpaid rows: only those of the one-time back pay (and 0.1b rows whose floor is paid) are paid now, the rest
    # is counted as too old
    released = pay_gate.released_ids(db, period)
    older = db.scalars(select(Timesheet).where(*_base_filter(), Timesheet.paid_period.is_(None),
                                               Timesheet.work_date < window)).all()
    if older:
        released = released | pay_gate.floor_paid_ids(db, {t.employee_id for t in older})
    back_pay = [t for t in older if t.id in released]
    rows = list(rows) + back_pay
    ids = {t.employee_id for t in rows}
    emps = {e.id: e for e in db.scalars(select(Employee).where(Employee.id.in_(ids))).all()} if rows else {}
    trainees = set(db.scalars(select(EmployeeContract.employee_id).where(
        EmployeeContract.employee_id.in_(ids), EmployeeContract.contract_type == "ausbildung",
        EmployeeContract.status.in_(LIVE_CONTRACTS))).all()) if rows else set()
    pay: dict[int, DayPay] = {}
    out = []
    for t in rows:
        e = emps.get(t.employee_id)
        if e is not None and t.work_date >= start and (is_salaried(e) or e.id in trainees):
            if e.id not in pay:
                pay[e.id] = DayPay(db, e)
            if pay[e.id](t.work_date) != "hourly":
                continue
        out.append(t)
    too_old = len(older) - len(back_pay)
    return out, too_old


def pay_parts(db: Session, period: str, ts: Optional[list[Timesheet]] = None) -> dict:
    """0.1b floor pay first: how this payroll month pays its quantity rows (services/pay_gate, 先发保底).
    · full — the rows paid as before (payroll_timesheets ``ts``), minus the two kinds below;
    · floor — quantity rows our side has not confirmed yet (pay_gate.pending_quantity_rows up to the month's end, inside
      the carry-over window or released by the back pay), on a day paid by the hour, with clocked hours: their floor now
      (pay_gate.floor_parts). A row whose floor is already on an issued payslip of this month keeps that part;
    · excess — rows payable now whose floor an earlier payroll paid: max(0, base pay − floor) + the § 3b surcharge, split
      like a fully paid row (pay_gate.excess_part, R3-M5), its own pay item;
    · missing_hours — quantity rows not confirmed yet without clocked hours (工时缺失): nothing is estimated or paid;
    · floor_duplicates — candidates whose floor another row already pays (R3-M1, pay_gate.floor_once: the same container
      twice, or clocked time that is paid or floored already that day): no floor, listed 「与 Tx 是同一份活，保底只发一次」.
    A part already paid (pay_items, or a payslip that is not a draft) is never paid again; a row on a non-draft payslip's
    timesheet list is paid there. Days covered by a fixed salary / training allowance get no floor (the salary pays their
    hours; their variable pay waits for the quantity as before). Closed month: exactly what it paid (its pay_items; the
    excess rows are among its paid rows)."""
    from backend.models.pay_gate import PayItem
    if ts is None:
        ts, _ = payroll_timesheets(db, period)
    F_, X_ = pay_gate.FLOOR, pay_gate.EXCESS
    if is_closed(db, period):
        items = db.scalars(select(PayItem).where(PayItem.period == period).order_by(PayItem.id)).all()
        by_id = ({t.id: t for t in db.scalars(select(Timesheet).where(Timesheet.id.in_({c.timesheet_id for c in items}))).all()}
                 if items else {})
        done: dict[str, list] = {F_: [], X_: []}
        # R3-M5: an excess keeps the split its payslip carried (a part recorded before the split: all piece, as then)
        issued = {(int(x["id"]), part): x for s in (db.scalars(select(Payslip).where(
            Payslip.id.in_({c.payslip_id for c in items if c.payslip_id}))).all() if items else [])
            for part, xs in pay_gate.load_parts(s.pay_parts).items() for x in xs}
        for c in items:
            t = by_id.get(c.timesheet_id)
            if t is not None and c.part in done:
                x = issued.get((c.timesheet_id, c.part), {}) if c.part == X_ else {}
                done[c.part].append(pay_gate.part_brief(t, c.part, hours=c.hours, rate=c.rate, amount=c.amount,
                                                        full=c.full_amount, floor_paid=c.floor_paid, payslip_id=c.payslip_id,
                                                        **{k: x[k] for k in pay_gate.EXCESS_SPLIT if k in x}))
        excess_ids = {x["id"] for x in done[X_]}
        return {"full": [t for t in ts if t.id not in excess_ids], "floor": done[F_], "excess": done[X_], "missing_hours": [],
                "floor_duplicates": []}
    _, end = month_range(period)
    window = window_start(period)
    released = pay_gate.released_ids(db, period)
    pending = [t for t in pay_gate.pending_quantity_rows(db, end) if t.work_date >= window or t.id in released]
    emp_ids = {t.employee_id for t in list(ts) + pending}
    paid = pay_gate.paid_parts(db, emp_ids)
    held: set[int] = set()
    for raw in (db.scalars(select(Payslip.timesheet_ids).where(Payslip.employee_id.in_(emp_ids), Payslip.status != "draft",
                                                               Payslip.timesheet_ids.is_not(None))).all() if pending else []):
        held |= {int(i) for i in json.loads(raw or "[]")}

    def from_slip(t: Timesheet, part: str, p: dict) -> dict:   # a part an issued payslip of this month already carries
        split = {k: p[k] for k in pay_gate.EXCESS_SPLIT if k in p} if part == X_ else {}   # R3-M5: as it was issued
        return pay_gate.part_brief(t, part, hours=p.get("hours") or 0.0, rate=p.get("rate"), amount=p.get("amount") or 0.0,
                                   payslip_id=p.get("payslip_id"), **split)

    full, floor, excess, missing = [], [], [], []
    for t in ts:
        f, x = paid.get((t.id, F_)), paid.get((t.id, X_))
        if x is not None:
            if x["period"] == period:
                excess.append(from_slip(t, X_, x))
            continue   # paid on another payslip
        if f is None:
            full.append(t)
        elif f["period"] == period and not f["closed"]:
            floor.append(from_slip(t, F_, f))   # the floor is on this month's issued payslip; the excess follows next month
        else:
            excess.append(pay_gate.excess_part(t, f))
    emps = {e.id: e for e in db.scalars(select(Employee).where(Employee.id.in_({t.employee_id for t in pending})))} if pending else {}
    trainees = set(db.scalars(select(EmployeeContract.employee_id).where(
        EmployeeContract.employee_id.in_(set(emps)), EmployeeContract.contract_type == "ausbildung",
        EmployeeContract.status.in_(LIVE_CONTRACTS))).all()) if emps else set()
    pay: dict[int, DayPay] = {}
    candidates = []
    for t in pending:
        f = paid.get((t.id, F_))
        if f is not None:
            if f["period"] == period and not f["closed"]:
                floor.append(from_slip(t, F_, f))
            continue
        e = emps.get(t.employee_id)
        if t.id in held or e is None:
            continue
        if is_salaried(e) or e.id in trainees:
            if e.id not in pay:
                pay[e.id] = DayPay(db, e)
            if pay[e.id](t.work_date) != "hourly":
                continue
        if float(t.hours or 0) <= 0:
            missing.append({**pay_gate.row_brief(t), "reason": f"{pay_gate.MISSING_HOURS}：这一行没有工时，保底发不了，系统不估算；"
                                                                f"请现场负责人或 HR {pay_gate.CORRECT_HOURS_ACTION}"})
            continue
        candidates.append(t)
    # R3-M1: one floor per unit of work — a duplicate row (the same container twice, overlapping hours, hours already paid
    # that day) gets none, and is listed
    parts, duplicates = pay_gate.floor_once(db, candidates, paid=paid, held=held)
    floor += [p for p in parts if p["amount"] > 0]
    return {"full": full, "floor": floor, "excess": excess, "missing_hours": missing, "floor_duplicates": duplicates}


# ── 应工作时数 / 实际工时 ───────────────────────────────────────────────────
def contracts_for(db: Session, employee_id: int, start: date, end: date) -> list[EmployeeContract]:
    return db.scalars(select(EmployeeContract).where(
        EmployeeContract.employee_id == employee_id, EmployeeContract.status.in_(["active", "amended", "ended"]),
        EmployeeContract.start_date <= end, or_(EmployeeContract.end_date.is_(None), EmployeeContract.end_date >= start),
    ).order_by(EmployeeContract.start_date.desc(), EmployeeContract.id.desc())).all()


def hours_on(e: Employee, contracts: list[EmployeeContract], day: date) -> tuple[float, int]:
    """Weekly hours and workdays valid on a day: the employment contract first, else the pay-model fields."""
    c = next((c for c in contracts if c.start_date <= day and (c.end_date is None or c.end_date >= day) and c.weekly_hours), None)
    if c:
        return float(c.weekly_hours), max(1, min(6, int(c.workdays_per_week or 5)))
    return float(e.weekly_hours or 40), max(1, min(6, int(e.workdays_per_week or 5)))


def employed_days(e: Employee, period: str) -> list[date]:
    """The calendar days of the month between the employee's join and leave date."""
    start, end = month_range(period)
    days = [start + timedelta(days=n) for n in range((end - start).days + 1)]
    return [d for d in days if (not e.join_date or d >= e.join_date) and (not e.leave_date or d <= e.leave_date)]


def employers_in_month(db: Session, e: Employee, period: str, employers: Optional[Employers] = None) -> list[Optional[int]]:
    """The employers (group companies) of the employee's days in the month, each once, first day first: more than one =
    the employer changed during the month (two employment relationships, one payslip each)."""
    return (employers or Employers(db, [e.id])).over(e.id, employed_days(e, period))


def legacy_payslip_unique(db: Session) -> bool:
    """A SQLite database created before payslips per employer still has UNIQUE(period, employee_id) in its table definition
    (SQLite cannot drop it in place): only one payslip per employee and month fits. PostgreSQL (production) gets the
    per-employer unique index at startup (database._payslip_unique_per_employer)."""
    from sqlalchemy import inspect
    conn = db.connection()
    if conn.dialect.name != "sqlite":
        return False
    insp = inspect(conn)
    pair = ["employee_id", "period"]
    return (any(sorted(u.get("column_names") or []) == pair for u in insp.get_unique_constraints("payslips"))
            or any(ix.get("unique") and sorted(ix.get("column_names") or []) == pair for ix in insp.get_indexes("payslips")))


def target_hours(db: Session, e: Employee, period: str, only=None) -> dict:
    """Soll of the month for a salaried employee or apprentice, the part covered by paid leave and Berufsschule, and the
    full-month Soll. Berufsschule is training time (§ 15 BBiG, paid § 19 Abs. 1 Nr. 1 BBiG): on every Soll day of a
    training contract with s school days a week, s / workdays of the daily hours are credited, so school days never become
    minus hours. In a month in which training starts or ends, the days paid by the hour under the other contract are not
    part of the fixed pay and stay out of Soll and Zeitkonto.
    only(day) → bool: count just these days (one employment relationship when the employer changes during the month);
    "full" stays the Soll of the whole month, so a fixed salary is split by each relationship's share of it."""
    start, end = month_range(period)
    contracts = contracts_for(db, e.id, start, end)
    pay = DayPay(db, e)
    holidays = public_holidays(start.year)
    leaves = db.scalars(select(LeaveRecord).where(LeaveRecord.employee_id == e.id, LeaveRecord.status == "approved",
                                                  LeaveRecord.start_date <= end, LeaveRecord.end_date >= start)).all()
    soll = full = credit = school = 0.0
    allowance_soll = allowance_unpaid = salary_soll = 0.0
    allowance_days = 0
    d = start
    while d <= end:
        kind = pay(d)
        mine = only is None or bool(only(d))
        allowance_days += kind == "allowance" and mine
        if pay.training and kind == "hourly":
            d += timedelta(days=1)
            continue
        weekly, days_per_week = hours_on(e, contracts, d)
        daily = weekly / days_per_week
        if d.weekday() < days_per_week and d not in holidays:
            full += daily
        if mine and d.weekday() < days_per_week and d not in holidays:
            employed = (not e.join_date or d >= e.join_date) and (not e.leave_date or d <= e.leave_date)
            leave = next((l for l in leaves if l.start_date <= d <= l.end_date), None)
            unpaid = bool(leave and leave.leave_type in UNPAID_LEAVE)
            if employed and kind == "allowance":
                allowance_soll += daily
                allowance_unpaid += daily if unpaid else 0.0
            if employed and not unpaid:
                soll += daily
                salary_soll += daily if kind == "salary" else 0.0
                if leave and leave.leave_type in PAID_LEAVE:
                    credit += daily
                elif kind == "allowance":
                    c = pay.contract(d)
                    s = float(c.school_days_per_week or 0) if c is not None else 0.0
                    if s > 0:
                        school += daily * min(s, days_per_week) / days_per_week
        d += timedelta(days=1)
    school = min(school, max(0.0, soll - credit))  # credit never above the Soll
    return {"soll": round(soll, 2), "credit": round(credit + school, 2), "full": round(full, 2), "school": round(school, 2),
            "allowance_soll": round(allowance_soll, 2), "allowance_unpaid": round(allowance_unpaid, 2),
            "salary_soll": round(salary_soll, 2), "allowance_days": allowance_days, "month_days": (end - start).days + 1}


def _fixed_rows(db: Session, e: Employee, period: str, only=None) -> list[Timesheet]:
    """Booked rows of the month toward the fixed pay (salary / allowance): without the days paid by the hour (only: just
    the days of one employment relationship)."""
    start, end = month_range(period)
    rows = db.scalars(select(Timesheet).where(*_base_filter(), Timesheet.employee_id == e.id, Timesheet.work_date >= start,
                                              Timesheet.work_date <= end)).all()
    pay = DayPay(db, e)
    return [t for t in rows if not (pay.training and pay(t.work_date) == "hourly") and (only is None or only(t.work_date))]


def worked_hours(db: Session, employee_id: int, period: str, only=None) -> float:
    e = db.get(Employee, employee_id)
    if e is None:
        return 0.0
    return round(sum(float(t.hours or 0) for t in _fixed_rows(db, e, period, only)), 2)


def salary_for_month(db: Session, e: Employee, period: str, only=None) -> tuple[float, dict]:
    """Fixed pay of the month. Salary: pro rata to the Soll when joining / leaving / unpaid leave. Apprentice: the training
    allowance (§ 17 BBiG) whatever the pay model says — by calendar day when training starts or ends in the month
    (§ 18 Abs. 1 Satz 2 BBiG, no Soll proration on top), reduced only by unpaid leave on training days; days after the
    training under a salaried contract (Übernahme) get the salary pro rata. only: one employment relationship's days (its
    share of the month's Soll, its training days by 1/30)."""
    from backend.services.ausbildung import allowance_for_month
    t = target_hours(db, e, period, only)
    allowance = allowance_for_month(db, e.id, period, only)
    if allowance is None:
        salary = float(e.monthly_salary or 0)
        t["base"] = round(salary, 2)
        if t["full"] and t["soll"] < t["full"] - 0.01:  # joined / left / unpaid leave this month
            salary = salary * t["soll"] / t["full"]
        return round(salary, 2), t
    t["apprentice"], t["allowance_month"] = True, allowance
    if t["allowance_soll"] and t["allowance_unpaid"]:
        allowance = allowance * (1 - t["allowance_unpaid"] / t["allowance_soll"])
    t["allowance"] = round(allowance, 2)
    salary_part = float(e.monthly_salary or 0) * t["salary_soll"] / t["full"] if t["salary_soll"] and t["full"] else 0.0
    t["salary_part"] = round(salary_part, 2)
    t["base"] = round(float(e.monthly_salary or 0), 2)
    return round(t["allowance"] + t["salary_part"], 2), t


def salary_minimum_wage_top_up(db: Session, e: Employee, period: str, salary: float, target: dict, only=None) -> tuple[float, dict]:
    """§ 1, § 2 MiLoG for a fixed salary: hours that must be paid this month = worked hours up to the target,
    plus whatever exceeds the target by more than 50 % (only up to 50 % may go to the Zeitkonto). The minimum is the floor
    of each working day (none on a training day, § 22 Abs. 3 MiLoG); a training allowance never pays for other days, and
    the hours paid by the hour in a month in which training starts or ends are checked on the hourly path.
    only: one employment relationship (its own salary, Soll, hours and 50 % cap — each employer owes the minimum wage for its
    own hours)."""
    rows = _fixed_rows(db, e, period, only)
    ist = round(sum(float(t.hours or 0) for t in rows), 2)
    soll = target["soll"]
    overtime = max(0.0, ist + target["credit"] - soll)
    to_account = min(overtime, 0.5 * soll)
    must_pay_hours = max(0.0, ist - to_account)
    floors: dict[date, float] = {}
    owed_all = 0.0
    for t in rows:
        if t.work_date not in floors:
            floors[t.work_date] = minimum_wage_floor(db, t.work_date, e.id)
        owed_all += float(t.hours or 0) * floors[t.work_date]
    owed = owed_all * must_pay_hours / ist if ist else 0.0
    paid = salary - float(target.get("allowance") or 0)
    top_up = round(owed - paid, 2) if owed - paid >= 0.01 else 0.0
    return top_up, {"ist": ist, "overtime": round(overtime, 2), "to_account": round(to_account, 2),
                    "over_cap": round(overtime - to_account, 2)}


# ── Zeitkonto ───────────────────────────────────────────────────────────────
def balance(db: Session, employee_id: int, upto: Optional[date] = None) -> float:
    stmt = select(TimeAccountEntry.hours_delta).where(TimeAccountEntry.employee_id == employee_id, TimeAccountEntry.status == "approved")
    if upto:
        stmt = stmt.where(TimeAccountEntry.entry_date <= upto)
    return round(sum(float(x or 0) for x in db.scalars(stmt).all()), 2)


def post_zeitkonto(db: Session, period: str, user_name: str) -> list[dict]:
    """At close: post this month's Soll/Ist for every salaried employee, and the late hours of earlier months."""
    _, end = month_range(period)
    out = []
    salaried = [e for e in db.scalars(select(Employee).where(Employee.pay_type == "salary")).all() if is_salaried(e)]
    for e in salaried:
        if e.join_date and e.join_date > end:
            continue
        # late hours of months already posted
        for zm in db.scalars(select(ZeitkontoMonth).where(ZeitkontoMonth.employee_id == e.id, ZeitkontoMonth.period < period)).all():
            ist = worked_hours(db, e.id, zm.period)
            diff = round(ist - zm.ist_posted, 2)
            if abs(diff) >= 0.01:
                db.add(TimeAccountEntry(employee_id=e.id, entry_date=end, entry_type="late_hours", hours_delta=diff,
                                        reason=f"Nachtrag {label_month(zm.period)}: später bestätigte Stunden", status="approved",
                                        created_by=user_name, approved_by=user_name, approved_at=datetime.utcnow()))
                zm.ist_posted, zm.posted_delta = ist, round(zm.posted_delta + diff, 2)
                out.append({"employee_id": e.id, "period": zm.period, "late": diff})
        zm = db.scalar(select(ZeitkontoMonth).where(ZeitkontoMonth.employee_id == e.id, ZeitkontoMonth.period == period))
        if zm is not None:
            continue
        t = target_hours(db, e, period)
        ist = worked_hours(db, e.id, period)
        res = Employers(db, [e.id])
        employers = employers_in_month(db, e, period, res)
        if len(employers) > 1:
            # the employer changed during the month: each employment relationship posts its own Soll / Ist
            parts = []
            for x in employers:
                only = (lambda d, x=x: res(e.id, d) == x)
                tx, ix = target_hours(db, e, period, only), worked_hours(db, e.id, period, only)
                parts.append((_entity_label(db, x), tx, ix, round(ix + tx["credit"] - tx["soll"], 2)))
        else:
            parts = [(None, t, ist, round(ist + t["credit"] - t["soll"], 2))]
        delta = round(sum(p[3] for p in parts), 2)
        db.add(ZeitkontoMonth(employee_id=e.id, period=period, soll=t["soll"], absence_credit=t["credit"], ist_posted=ist, posted_delta=delta))
        for label, tx, ix, dx in parts:
            if abs(dx) >= 0.01:
                db.add(TimeAccountEntry(employee_id=e.id, entry_date=end, entry_type="monthly", hours_delta=dx,
                                        reason=(f"{label}: " if label else "") +
                                               f"Monat {label_month(period)}: Ist {ix:.2f} + Abwesenheit {tx['credit']:.2f} − Soll {tx['soll']:.2f}",
                                        status="approved", created_by=user_name, approved_by=user_name, approved_at=datetime.utcnow()))
        out.append({"employee_id": e.id, "period": period, "delta": delta,
                    **({"by_employer": [{"employer": p[0], "delta": p[3]} for p in parts]} if len(parts) > 1 else {})})
    db.flush()
    return out


def _entity_label(db: Session, entity_id: Optional[int]) -> str:
    from backend.models.group import LegalEntity
    x = db.get(LegalEntity, entity_id) if entity_id else None
    return (x.short_name or x.name) if x else "未指定公司"


def zeitkonto_checks(db: Session, e: Employee, period: str, delta: Optional[float] = None, soll: Optional[float] = None) -> list[str]:
    """§ 2 Abs. 2 MiLoG and the company limits."""
    start, end = month_range(period)
    warnings = []
    res = Employers(db, [e.id])
    employers = employers_in_month(db, e, period, res)
    before = res(e.id, start - timedelta(days=1)) if not e.join_date or e.join_date < start else None
    if len(employers) > 1 or (employers and before is not None and before != employers[0]):
        chain = [before] + employers if before is not None and before != employers[0] else employers
        warnings.append(f"本月换了雇主公司（{' → '.join(_entity_label(db, x) for x in chain)}）：这是新的劳动关系。"
                        f"旧劳动关系的 Zeitkonto 余额最晚要在它结束后的下一个月结清（付钱或补休，§ 2 Abs. 2 Satz 2 MiLoG）；"
                        "书面转移协议约定由新公司接管的除外（需确认）。下面的余额是这个人所有劳动关系合在一起的")
    bal = balance(db, e.id, end)
    if delta is not None and soll and delta > 0.5 * soll + 0.01:
        warnings.append(f"本月记入 {delta:.1f} h，超过合同工时的 50 %（{0.5 * soll:.1f} h）：超出部分必须当月按工资支付（MiLoG §2）")
    hi, lo = float(settings_store.get("zeitkonto_max_positive") or 120), float(settings_store.get("zeitkonto_max_negative") or -40)
    if bal > hi:
        warnings.append(f"余额 {bal:.1f} h 超过上限 {hi:.0f} h：请安排补休或付钱结清")
    if bal < lo:
        warnings.append(f"余额 {bal:.1f} h 低于下限 {lo:.0f} h")
    if bal > 0:
        # oldest plus hours still open (FIFO): must be balanced within 12 months
        remaining, oldest = bal, None
        for x in db.scalars(select(TimeAccountEntry).where(TimeAccountEntry.employee_id == e.id, TimeAccountEntry.status == "approved",
                                                           TimeAccountEntry.hours_delta > 0, TimeAccountEntry.entry_date <= end)
                            .order_by(TimeAccountEntry.entry_date.desc())).all():
            oldest = x.entry_date
            remaining -= float(x.hours_delta)
            if remaining <= 0.001:
                break
        if oldest and (end - oldest).days > 330:
            warnings.append(f"有加班小时从 {oldest:%m/%Y} 起还没结清：MiLoG 要求 12 个月内用补休或付钱结清")
    if e.leave_date and e.leave_date <= end and abs(bal) >= 0.01:
        warnings.append(f"已离职（{e.leave_date:%d.%m.%Y}），Zeitkonto 余额 {bal:.1f} h 要在最后一次工资里结清")
    return warnings


def close_summary(db: Session, period: str) -> dict:
    slips = db.scalars(select(Payslip).where(Payslip.period == period)).all()
    return {"payslips": len(slips), "timesheets": sum(len(json.loads(s.timesheet_ids or "[]")) for s in slips)}
