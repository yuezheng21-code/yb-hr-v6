"""Contract coverage: which version of an employment / training contract is the contract on a given day.

Every revision of a contract is a new row whose parent_id points at the version it replaces (personnel.amend_contract
keeps the start date; staff_changes._amend_contract truncates the old version and starts the revision on the effective
date). Walking a chain newest-first, the newest version covers [its start, its end]; an older version covers only the
days before the start of the next newer version, and only inside its own range. So an 'amended' version covers nothing
after a revision with the same start, the days before a warehouse transfer stay under the old version, and the months a
shortened training (§ 8 BBiG) no longer has are covered by no version at all. Drafts and versions marked cancelled / void
never cover a day. Between separate contracts the latest start wins on a day both cover, then the newest row.

The one helper behind payroll_cycle.DayPay, labor_law.is_apprentice and services/ausbildung (training days, the
allowance of a month, who is an apprentice), and behind employer_on: the employer (Arbeitgeber) of a day is the group
company named by the contract of that day, so payroll, payslips, LODAS and intra-group leasing follow the contract.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from typing import Iterable, NamedTuple, Optional, Union

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models.employee import Employee
from backend.models.personnel import EmployeeContract

COVERING = ("active", "amended", "ended")   # draft / cancelled / void never cover a day


class Cover(NamedTuple):
    contract: EmployeeContract
    start: date
    end: Optional[date]   # None = open-ended

    def covers(self, day: date) -> bool:
        return self.start <= day and (self.end is None or day <= self.end)


def coverage(db: Session, employee_ids: Union[int, Iterable[int]], start: Optional[date] = None, end: Optional[date] = None,
             contract_type: Optional[str] = None) -> list[Cover]:
    """The covered range of every version of the employees' contracts that covers at least one day of [start, end]
    (open bounds: any day), latest start / newest row first. ``contract_type`` filters the result; the chains are always
    walked over every version of the employee."""
    ids = [employee_ids] if isinstance(employee_ids, int) else sorted(set(employee_ids))
    if not ids:
        return []
    return covers_of(db.scalars(select(EmployeeContract).where(EmployeeContract.employee_id.in_(ids))).all(),
                     start, end, contract_type)


def covers_of(rows: Iterable, start: Optional[date] = None, end: Optional[date] = None,
              contract_type: Optional[str] = None) -> list[Cover]:
    """coverage() of contract rows already at hand: every version of each employee's contracts (the chains are walked over
    all of them), as ORM rows or as plain copies of their id / parent_id / status / contract_type / start_date / end_date
    (services/paid_months compares the coverage before and after a change)."""
    rows = list(rows)
    by_id = {c.id: c for c in rows}
    newer: dict[int, date] = {}   # version id → first day of a newer version anywhere above it in its chain
    for c in rows:
        p, seen = c.parent_id, set()
        while p in by_id and p not in seen:
            seen.add(p)
            if p not in newer or c.start_date < newer[p]:
                newer[p] = c.start_date
            p = by_id[p].parent_id
    out = []
    for c in rows:
        if c.status not in COVERING or (contract_type and c.contract_type != contract_type):
            continue
        last = c.end_date
        if c.id in newer:
            cut = newer[c.id] - timedelta(days=1)
            last = cut if last is None or cut < last else last
        if last is not None and last < c.start_date:
            continue   # replaced from its first day (or an empty range)
        if (end is not None and c.start_date > end) or (start is not None and last is not None and last < start):
            continue
        out.append(Cover(c, c.start_date, last))
    out.sort(key=lambda x: (x.start, x.contract.id), reverse=True)
    return out


def contract_on(covers: list[Cover], day: date) -> Optional[EmployeeContract]:
    """The contract of ``day`` from a coverage list (latest start / newest row first); None = no contract that day."""
    return next((x.contract for x in covers if x.covers(day)), None)


def employer_on(db: Session, employee_id: int, day: date, covers: Optional[list[Cover]] = None) -> Optional[int]:
    """The employer (legal_entities.id) of the employee on ``day``: the employer named by the contract in force that day
    (in Germany each employer is its own employment relationship with its own contract, so the employer belongs to the
    contract, not to the person). Without a contract that day, or a contract that names none (legacy): the employer recorded
    on the employee (Employee.entity_id). None = no employer company recorded."""
    c = contract_on(coverage(db, employee_id, day, day) if covers is None else covers, day)
    if c is not None and c.employer_entity_id:
        return c.employer_entity_id
    emp = db.get(Employee, employee_id)
    return emp.entity_id if emp is not None else None


class Employers:
    """employer_on for many employees and days, with every contract loaded once: ``Employers(db, ids)(employee_id, day)``."""

    def __init__(self, db: Session, employee_ids: Iterable[int]):
        ids = sorted(set(employee_ids))
        self.covers: dict[int, list[Cover]] = defaultdict(list)
        for x in coverage(db, ids):   # latest start / newest row first, also per employee
            self.covers[x.contract.employee_id].append(x)
        self.recorded: dict[int, Optional[int]] = dict(db.execute(
            select(Employee.id, Employee.entity_id).where(Employee.id.in_(ids))).all()) if ids else {}
        self._cache: dict[tuple[int, date], Optional[int]] = {}

    def __call__(self, employee_id: int, day: date) -> Optional[int]:
        key = (employee_id, day)
        if key not in self._cache:
            c = contract_on(self.covers.get(employee_id, []), day)
            self._cache[key] = c.employer_entity_id if c is not None and c.employer_entity_id else self.recorded.get(employee_id)
        return self._cache[key]

    def over(self, employee_id: int, days: Iterable[date]) -> list[Optional[int]]:
        """The employers of these days, each once, in the order of their first day."""
        out: list[Optional[int]] = []
        for d in sorted(days):
            e = self(employee_id, d)
            if e not in out:
                out.append(e)
        return out
