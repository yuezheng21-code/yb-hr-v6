"""已发工资的月份不再变：a payroll month that paid the employee — closed with a payslip of theirs, or with an issued payslip of
theirs — keeps the employer and the pay basis of each of its days, whatever is done to the employee's contracts afterwards.

Every change that creates, cancels, ends, truncates or revises a contract (personnel.create_contract / amend_contract, the
termination approval, staff_changes._amend_contract) runs inside ``paid_months_unchanged``: the employee's contract rows and
the pay fields of the employee are copied before anything changes, the change runs in a SAVEPOINT, and before it is kept
every day of those months that the change touches (from the earliest affected day to the latest) is compared before and
after — its employer (contract_coverage: the employer of the contract of that day, else the company recorded on the
employee) and its pay basis (payroll_cycle.DayPay: hourly / fixed salary / training allowance). Any day that would change
→ 409 naming the month, and nothing is changed. Otherwise the payslips of that month (one per employer) and its LODAS
could no longer match what was paid: e.g. a backdated contract with the old employer that cancels a later contract whose
payslip is issued would hand that payslip's days back to the old employer, whose draft then pays them a second time.

Not a change: a day of an employee who does not work there any more after the change (after the leave date: nobody pays
it), and a day that had no employer company at all before (a record from before the group companies gets its first one;
the payslip without a company is that employer's, finance.generate_payslips). A mistake in a paid month goes through the
payroll correction: the admin revokes the payslip (finance.revoke_payslip) or the month is corrected next month.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date, timedelta
from types import SimpleNamespace
from typing import Iterator, Optional

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models.employee import Employee
from backend.models.finance import PayrollPeriod, Payslip
from backend.models.personnel import EmployeeContract
from backend.services.contract_coverage import COVERING, contract_on, covers_of
from backend.services.payroll_cycle import DayPay, label_month, month_range

EMPLOYER_CHANGE_IN_PAID_MONTH = "这个月的工资已签发 / 已锁定：换雇主只能从下一个还没发工资的月份开始；已发的月份如有错，按工资更正流程处理"
PAY_BASIS_CHANGE_IN_PAID_MONTH = ("这个月的工资已签发 / 已锁定：计薪方式（按小时 / 固定月薪 / 培训津贴）只能从下一个还没发工资的月份开始改；"
                                  "已发的月份如有错，按工资更正流程处理")
PAY_BASIS_LABELS = {"hourly": "按小时计薪", "salary": "固定月薪", "allowance": "培训津贴"}

_ROW = ("id", "employee_id", "parent_id", "status", "contract_type", "start_date", "end_date", "employer_entity_id",
        "pay_switch_pending")
_EMP = ("entity_id", "pay_type", "monthly_salary")   # what employer_on (days without a contract) and DayPay read


def frozen_months(db: Session, employee_id: int, start: Optional[date] = None, end: Optional[date] = None) -> list[str]:
    """The employee's payroll months from ``start``'s month to ``end``'s (open bounds: any) that never change again: a
    closed month in which they have a payslip (what it paid them), or one with a payslip of theirs that has left draft
    (issued). A closed month that paid them nothing has nothing to keep: a day of theirs confirmed late is paid by the next
    open month under the contract of that day."""
    closed = select(PayrollPeriod.period).where(PayrollPeriod.status == "closed")
    paid = select(Payslip.period).where(Payslip.employee_id == employee_id,
                                        (Payslip.status != "draft") | Payslip.period.in_(closed))
    if start is not None:
        paid = paid.where(Payslip.period >= start.strftime("%Y-%m"))
    if end is not None:
        paid = paid.where(Payslip.period <= end.strftime("%Y-%m"))
    return sorted(set(db.scalars(paid).all()))


class _Snapshot:
    """The employee's contract rows and pay fields as plain values (the change edits the ORM objects in place)."""

    def __init__(self, db: Session, emp: Employee):
        self.rows = {c.id: SimpleNamespace(**{f: getattr(c, f) for f in _ROW})
                     for c in db.scalars(select(EmployeeContract).where(EmployeeContract.employee_id == emp.id)).all()}
        self.emp = SimpleNamespace(id=emp.id, join_date=emp.join_date, leave_date=emp.leave_date,
                                   **{f: getattr(emp, f) for f in _EMP})
        self._covers: Optional[list] = None
        self._pay: Optional[DayPay] = None

    def employed(self, day: date) -> bool:
        return (not self.emp.join_date or day >= self.emp.join_date) and (not self.emp.leave_date or day <= self.emp.leave_date)

    def contract(self, day: date):
        if self._covers is None:
            self._covers = covers_of(self.rows.values())
            self._pay = DayPay(None, self.emp, self._covers)
        return contract_on(self._covers, day)

    def day(self, day: date) -> tuple[Optional[int], str]:
        """(employer, pay basis) of the day."""
        c = self.contract(day)
        return (c.employer_entity_id if c is not None and c.employer_entity_id else self.emp.entity_id), self._pay(day)


def _window(before: _Snapshot, after: _Snapshot) -> Optional[tuple[Optional[date], Optional[date]]]:
    """The days the change can touch (None = it changes nothing; open bounds = any day): the ranges of the contract versions
    it adds or edits, before and after. The company recorded on the employee and the pay model reach every day (days
    without a contract, DayPay's current pay model), and so does a training contract (DayPay pays the days before it by
    the hour)."""
    changed = [r for i in before.rows.keys() | after.rows.keys()
               for r in (before.rows.get(i), after.rows.get(i))
               if r is not None and before.rows.get(i) != after.rows.get(i) and r.status in COVERING]
    widen = any(getattr(before.emp, f) != getattr(after.emp, f) for f in _EMP)
    if not changed and not widen:
        return None
    if widen or any(r.contract_type == "ausbildung" for r in changed):
        return None, None
    return (min(r.start_date for r in changed),
            None if any(r.end_date is None for r in changed) else max(r.end_date for r in changed))


def _label(db: Session, entity_id: Optional[int]) -> str:
    from backend.models.group import LegalEntity
    e = db.get(LegalEntity, entity_id) if entity_id else None
    return (e.short_name or e.name) if e else "没有雇主公司"


def check(db: Session, emp: Employee, before: _Snapshot, after: _Snapshot) -> Optional[str]:
    """The 409 message for the first paid month in which a day changes employer or pay basis; None = none does."""
    window = _window(before, after)
    if window is None:
        return None
    lo, hi = window
    for period in frozen_months(db, emp.id, lo, hi):
        first, last = month_range(period)
        employer, basis = [], []
        for n in range((last - first).days + 1):
            d = first + timedelta(days=n)
            if (lo is not None and d < lo) or (hi is not None and d > hi) or not after.employed(d):
                continue
            (e0, p0), (e1, p1) = before.day(d), after.day(d)
            if e0 is not None and e0 != e1:
                employer.append((d, e0, e1))
            elif p0 != p1:
                basis.append((d, p0, p1))
        if employer or basis:
            days = employer or basis
            span = (f"{days[0][0]:%d.%m.%Y}" if len(days) == 1 else f"{days[0][0]:%d.%m.}–{days[-1][0]:%d.%m.%Y}")
            d0, a, b = days[0]
            if employer:
                hint = ""
                if before.contract(d0) is None and after.contract(d0) is None:
                    # a day without any contract follows the company recorded on the employee, which this change switches
                    hint = (f"。这些天没有劳动合同，按员工档案上的公司算：请先把那段时间和「{_label(db, a)}」的劳动合同补录进来"
                            f"（雇主公司选「{_label(db, a)}」），再签新合同")
                return (f"{EMPLOYER_CHANGE_IN_PAID_MONTH}（{label_month(period)}：{span} 的雇主会从「{_label(db, a)}」变成"
                        f"「{_label(db, b)}」{hint}）")
            return (f"{PAY_BASIS_CHANGE_IN_PAID_MONTH}（{label_month(period)}：{span} 会从{PAY_BASIS_LABELS.get(a, a)}"
                    f"变成{PAY_BASIS_LABELS.get(b, b)}）")
    return None


@contextmanager
def paid_months_unchanged(db: Session, emp: Employee) -> Iterator[None]:
    """Run a change of the employee's contracts (and of the pay fields that go with them) so that no paid month changes:
    the state before is copied first, the change runs in a SAVEPOINT, and a day of a paid month that would change employer
    or pay basis rolls it back → 409 naming the month. Any other error inside also rolls the change back."""
    db.flush()
    before = _Snapshot(db, emp)
    with db.begin_nested():
        yield
        db.flush()
        problem = check(db, emp, before, _Snapshot(db, emp))
        if problem:
            raise HTTPException(409, problem)
