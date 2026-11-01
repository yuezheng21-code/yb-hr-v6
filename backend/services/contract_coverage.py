"""Contract coverage: which version of an employment / training contract is the contract on a given day.

Every revision of a contract is a new row whose parent_id points at the version it replaces (personnel.amend_contract
keeps the start date; staff_changes._amend_contract truncates the old version and starts the revision on the effective
date). Walking a chain newest-first, the newest version covers [its start, its end]; an older version covers only the
days before the start of the next newer version, and only inside its own range. So an 'amended' version covers nothing
after a revision with the same start, the days before a warehouse transfer stay under the old version, and the months a
shortened training (§ 8 BBiG) no longer has are covered by no version at all. Drafts and versions marked cancelled / void
never cover a day. Between separate contracts the latest start wins on a day both cover, then the newest row.

The one helper behind payroll_cycle.DayPay, labor_law.is_apprentice and services/ausbildung (training days, the
allowance of a month, who is an apprentice).
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Iterable, NamedTuple, Optional, Union

from sqlalchemy import select
from sqlalchemy.orm import Session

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
    rows = db.scalars(select(EmployeeContract).where(EmployeeContract.employee_id.in_(ids))).all()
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
