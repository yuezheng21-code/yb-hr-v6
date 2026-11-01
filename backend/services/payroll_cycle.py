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
from backend.services.labor_law import minimum_wage_floor, public_holidays
from backend.services.verification_cases import timesheet_tripartite_verified_condition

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


LIVE_CONTRACTS = ("active", "amended", "ended")
# the versions that pay a day: an 'amended' row was replaced by its new version (same start) and never pays a day nor
# keeps a pay switch due; a contract signed ahead is 'active' with pay_switch_pending until the HR job switches it
EFFECTIVE_CONTRACTS = ("active", "ended")


class DayPay:
    """How the hours of a day are paid for one employee: "allowance" (a training contract is the contract that day,
    § 17 BBiG), "salary" (fixed monthly salary) or "hourly". Without any training contract every day follows the current
    pay model. Otherwise each day follows the contract of that day: before a training by the hour (an Aushilfe whose pay
    was switched to the allowance on the training start; while that switch is still due, the current pay model), after it
    the current pay model (the Übernahme; by the hour while its switch back to hourly is still due). Only the effective
    versions count (EFFECTIVE_CONTRACTS), never the 'amended' ones."""

    def __init__(self, db: Session, e: Employee):
        self.contracts = db.scalars(select(EmployeeContract).where(
            EmployeeContract.employee_id == e.id, EmployeeContract.status.in_(EFFECTIVE_CONTRACTS),
        ).order_by(EmployeeContract.start_date.desc(), EmployeeContract.id.desc())).all()
        self.trainings = [c for c in self.contracts if c.contract_type == "ausbildung"]
        self.training = bool(self.trainings)
        self.current = "salary" if is_salaried(e) else "hourly"
        self._cache: dict[date, str] = {}

    def contract(self, day: date) -> Optional[EmployeeContract]:
        return next((c for c in self.contracts if c.start_date <= day and (c.end_date is None or c.end_date >= day)), None)

    def __call__(self, day: date) -> str:
        if not self.training:
            return self.current
        if day not in self._cache:
            c = self.contract(day)
            later = [t for t in self.trainings if t.start_date > day]
            if c is not None and c.contract_type == "ausbildung":
                kind = "allowance"
            elif later:
                kind = self.current if any(t.pay_switch_pending for t in later) else "hourly"
            elif any(x.pay_switch_pending and x.contract_type != "ausbildung" and x.start_date <= day for x in self.contracts):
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
    return (Timesheet.approval_status == "booked", Timesheet.source_type == "own", timesheet_tripartite_verified_condition())


def payroll_timesheets(db: Session, period: str) -> tuple[list[Timesheet], int]:
    """The timesheets this payroll month pays, and how many older unpaid ones fall outside the carry-over window.
    Closed month: exactly what it paid. Open month: everything confirmed and not yet paid up to its end
    (days covered by a fixed salary or a training allowance: only months before it — their variable pay always follows
    one month later; the days of such a month paid by the hour, e.g. an Aushilfe before the training start, are paid now)."""
    start, end = month_range(period)
    if is_closed(db, period):
        return db.scalars(select(Timesheet).where(Timesheet.paid_period == period)).all(), 0
    window_start = month_range(shift_month(period, -carry_months()))[0]
    rows = db.scalars(select(Timesheet).where(*_base_filter(), Timesheet.paid_period.is_(None),
                                              Timesheet.work_date >= window_start, Timesheet.work_date <= end)).all()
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
    too_old = len(db.scalars(select(Timesheet.id).where(*_base_filter(), Timesheet.paid_period.is_(None),
                                                        Timesheet.work_date < window_start)).all())
    return out, too_old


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


def target_hours(db: Session, e: Employee, period: str) -> dict:
    """Soll of the month for a salaried employee or apprentice, the part covered by paid leave and Berufsschule, and the
    full-month Soll. Berufsschule is training time (§ 15 BBiG, paid § 19 Abs. 1 Nr. 1 BBiG): on every Soll day of a
    training contract with s school days a week, s / workdays of the daily hours are credited, so school days never become
    minus hours. In a month in which training starts or ends, the days paid by the hour under the other contract are not
    part of the fixed pay and stay out of Soll and Zeitkonto."""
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
        allowance_days += kind == "allowance"
        if pay.training and kind == "hourly":
            d += timedelta(days=1)
            continue
        weekly, days_per_week = hours_on(e, contracts, d)
        daily = weekly / days_per_week
        if d.weekday() < days_per_week and d not in holidays:
            full += daily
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


def _fixed_rows(db: Session, e: Employee, period: str) -> list[Timesheet]:
    """Booked rows of the month toward the fixed pay (salary / allowance): without the days paid by the hour."""
    start, end = month_range(period)
    rows = db.scalars(select(Timesheet).where(*_base_filter(), Timesheet.employee_id == e.id, Timesheet.work_date >= start,
                                              Timesheet.work_date <= end)).all()
    pay = DayPay(db, e)
    return [t for t in rows if not (pay.training and pay(t.work_date) == "hourly")]


def worked_hours(db: Session, employee_id: int, period: str) -> float:
    e = db.get(Employee, employee_id)
    if e is None:
        return 0.0
    return round(sum(float(t.hours or 0) for t in _fixed_rows(db, e, period)), 2)


def salary_for_month(db: Session, e: Employee, period: str) -> tuple[float, dict]:
    """Fixed pay of the month. Salary: pro rata to the Soll when joining / leaving / unpaid leave. Apprentice: the training
    allowance (§ 17 BBiG) whatever the pay model says — by calendar day when training starts or ends in the month
    (§ 18 Abs. 1 Satz 2 BBiG, no Soll proration on top), reduced only by unpaid leave on training days; days after the
    training under a salaried contract (Übernahme) get the salary pro rata."""
    from backend.services.ausbildung import allowance_for_month
    t = target_hours(db, e, period)
    allowance = allowance_for_month(db, e.id, period)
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


def salary_minimum_wage_top_up(db: Session, e: Employee, period: str, salary: float, target: dict) -> tuple[float, dict]:
    """§ 1, § 2 MiLoG for a fixed salary: hours that must be paid this month = worked hours up to the target,
    plus whatever exceeds the target by more than 50 % (only up to 50 % may go to the Zeitkonto). The minimum is the floor
    of each working day (none on a training day, § 22 Abs. 3 MiLoG); a training allowance never pays for other days, and
    the hours paid by the hour in a month in which training starts or ends are checked on the hourly path."""
    rows = _fixed_rows(db, e, period)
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
        delta = round(ist + t["credit"] - t["soll"], 2)
        db.add(ZeitkontoMonth(employee_id=e.id, period=period, soll=t["soll"], absence_credit=t["credit"], ist_posted=ist, posted_delta=delta))
        if abs(delta) >= 0.01:
            db.add(TimeAccountEntry(employee_id=e.id, entry_date=end, entry_type="monthly", hours_delta=delta,
                                    reason=f"Monat {label_month(period)}: Ist {ist:.2f} + Abwesenheit {t['credit']:.2f} − Soll {t['soll']:.2f}",
                                    status="approved", created_by=user_name, approved_by=user_name, approved_at=datetime.utcnow()))
        out.append({"employee_id": e.id, "period": period, "delta": delta})
    db.flush()
    return out


def zeitkonto_checks(db: Session, e: Employee, period: str, delta: Optional[float] = None, soll: Optional[float] = None) -> list[str]:
    """§ 2 Abs. 2 MiLoG and the company limits."""
    _, end = month_range(period)
    warnings = []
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
