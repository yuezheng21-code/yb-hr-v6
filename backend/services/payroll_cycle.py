"""工资月节奏：每月固定一天出全部工资单，不等所有工时到齐。

· 按小时计薪的员工：截止时已确认的工时当月结算；之后才确认的（包括以前月份的），自动进下一个开放月份，
  工资条上写「Nachberechnung MM/JJJJ」。
· 固定月薪员工：每月发固定工资（入职 / 离职当月按应工作时数比例）；工时不影响工资，只进 Zeitkonto。
  变动部分（§3b 夜班/周日/节假日补贴、计件、KPI）一律在下个月发（Vormonatsprinzip）。
· 锁定（close）：这个月工资条结算了哪些工时就标记 paid_period，Zeitkonto 记账；之后的任何变化只会进下个月。

Zeitkonto（固定月薪员工）：
  应工作时数 = 合同周工时 / 每周工作日 × 工作日（不含法定节假日，入职前离职后不算）
  带薪假、病假等按应工作时数计为已完成；无薪假减少应工作时数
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
    (salaried staff: only months before it — their variable pay always follows one month later)."""
    start, end = month_range(period)
    if is_closed(db, period):
        return db.scalars(select(Timesheet).where(Timesheet.paid_period == period)).all(), 0
    window_start = month_range(shift_month(period, -carry_months()))[0]
    rows = db.scalars(select(Timesheet).where(*_base_filter(), Timesheet.paid_period.is_(None),
                                              Timesheet.work_date >= window_start, Timesheet.work_date <= end)).all()
    emps = {e.id: e for e in db.scalars(select(Employee).where(Employee.id.in_({t.employee_id for t in rows}))).all()} if rows else {}
    out = [t for t in rows if not (emps.get(t.employee_id) and is_salaried(emps[t.employee_id]) and t.work_date >= start)]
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
    """Soll of the month for a salaried employee, the part covered by paid leave, and the full-month Soll."""
    start, end = month_range(period)
    contracts = contracts_for(db, e.id, start, end)
    holidays = public_holidays(start.year)
    leaves = db.scalars(select(LeaveRecord).where(LeaveRecord.employee_id == e.id, LeaveRecord.status == "approved",
                                                  LeaveRecord.start_date <= end, LeaveRecord.end_date >= start)).all()
    soll = full = credit = 0.0
    d = start
    while d <= end:
        weekly, days_per_week = hours_on(e, contracts, d)
        daily = weekly / days_per_week
        if d.weekday() < days_per_week and d not in holidays:
            full += daily
            employed = (not e.join_date or d >= e.join_date) and (not e.leave_date or d <= e.leave_date)
            leave = next((l for l in leaves if l.start_date <= d <= l.end_date), None)
            if employed and not (leave and leave.leave_type in UNPAID_LEAVE):
                soll += daily
                if leave and leave.leave_type in PAID_LEAVE:
                    credit += daily
        d += timedelta(days=1)
    return {"soll": round(soll, 2), "credit": round(credit, 2), "full": round(full, 2)}


def worked_hours(db: Session, employee_id: int, period: str) -> float:
    start, end = month_range(period)
    return round(sum(float(h or 0) for h in db.scalars(select(Timesheet.hours).where(
        *_base_filter(), Timesheet.employee_id == employee_id, Timesheet.work_date >= start, Timesheet.work_date <= end)).all()), 2)


def salary_for_month(db: Session, e: Employee, period: str) -> tuple[float, dict]:
    from backend.services.ausbildung import allowance_for_month
    t = target_hours(db, e, period)
    salary = float(e.monthly_salary or 0)
    allowance = allowance_for_month(db, e.id, period)  # apprentice: the allowance of the training year (§ 17 BBiG)
    if allowance is not None:
        salary = allowance
        t["apprentice"] = True
    t["base"] = round(salary, 2)
    if t["full"] and t["soll"] < t["full"] - 0.01:  # joined / left / unpaid leave this month
        salary = salary * t["soll"] / t["full"]
    return round(salary, 2), t


def salary_minimum_wage_top_up(db: Session, e: Employee, period: str, salary: float, target: dict) -> tuple[float, dict]:
    """§ 1, § 2 MiLoG for a fixed salary: hours that must be paid this month = worked hours up to the target,
    plus whatever exceeds the target by more than 50 % (only up to 50 % may go to the Zeitkonto)."""
    _, end = month_range(period)
    ist = worked_hours(db, e.id, period)
    soll = target["soll"]
    overtime = max(0.0, ist + target["credit"] - soll)
    to_account = min(overtime, 0.5 * soll)
    must_pay_hours = max(0.0, ist - to_account)
    owed = must_pay_hours * minimum_wage_floor(db, end, e.id)
    top_up = round(owed - salary, 2) if owed - salary >= 0.01 else 0.0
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
