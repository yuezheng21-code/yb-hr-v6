"""F-28: which saved clock drafts carry a night / weekend bonus that the rules give differently.

The bonus rate weighs every minute of a shift by the calendar day it lies on (Saturday and Sunday +50 %, 22:00–06:00 +25 %,
on the nights of a clock change by the minutes that really pass). A draft whose segment began after midnight (a package switch,
a second warehouse in the second half of a night shift) used to take the weekday of its work date for its whole length — a
Sunday night's second half got the weekend bonus although it is Monday, a Friday night's missed it although it is Saturday —
and the weights on the nights of a clock change were counted on the wall clock. Rows saved since the fix are right; this lists
the older ones, read-only, so that payroll can correct them. A row that is still editable (draft, rejected) is corrected by
saving it again; a row that was submitted or booked is not touched (locked hours are only adjusted in the next financial
period, decision of 2026-11-07)."""
from __future__ import annotations

from datetime import date, timedelta
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.services.clock_drafts import segment_start
from backend.services.labor_law import is_public_holiday
from backend.services.settlement_calc import calc_settlement, calc_shift_bonus_rate
from backend.services.shifts import spans_clock_change

MAX_DAYS = 92
STATUS = {"draft": "草稿", "wh_pending": "待现场审批", "fin_pending": "待财务审批", "booked": "已入账", "rejected": "已拒绝",
          "submitted": "已提交", "approved": "已批准"}
EDITABLE = {"draft", "rejected"}
SEGMENT = "后半夜才开始的段，星期按实际所在的日子"
CHANGE = "换时间的夜晚，权重按实际经过的分钟"
RESAVE = "草稿或已拒绝，重新保存一次即可更新"
NEXT_PERIOD = "已提交或入账，不改原记录，在下一财务期另做修正"


def bonus_differences(db: Session, rows) -> list[dict]:
    """The clock drafts among ``rows`` whose stored bonus differs from what the rules give now (by one cent or more)."""
    out = []
    for ts in rows:
        if getattr(ts, "origin", None) != "clock" or not ts.start_time or not ts.end_time:
            continue
        if ts.work_date.weekday() not in (4, 6) and not spans_clock_change(ts.work_date):
            continue   # only a Friday night (its second half is Saturday), a Sunday night (Monday) or a night of a clock change can differ
        start_day, start_fold = segment_start(db, ts)
        rate = calc_shift_bonus_rate(ts.work_date, ts.start_time, ts.end_time, is_holiday=is_public_holiday(ts.work_date),
                                     start_day=start_day, start_fold=start_fold)
        right = calc_settlement(settlement_type=ts.settlement_type, hours=ts.hours, base_rate=ts.base_rate, kpi_ratio=ts.kpi_ratio,
                                pieces=ts.pieces, piece_rate=ts.piece_rate, shift_bonus_rate=rate)["amount_bonus"]
        stored = float(ts.amount_bonus or 0)
        difference = round(right - stored, 2)
        if abs(difference) < 0.01:
            continue
        out.append({"ts_no": ts.ts_no, "emp_no": ts.emp_no, "emp_name": ts.emp_name, "warehouse_code": ts.warehouse_code,
                    "work_date": ts.work_date.isoformat(), "start_time": ts.start_time, "end_time": ts.end_time, "hours": ts.hours,
                    "status": STATUS.get(ts.approval_status, ts.approval_status), "paid_period": ts.paid_period,
                    "stored_bonus": round(stored, 2), "correct_bonus": right, "difference": difference,
                    "reason": SEGMENT if start_day else (CHANGE if spans_clock_change(ts.work_date) else "—"),
                    "action": RESAVE if ts.approval_status in EDITABLE else NEXT_PERIOD})
    return out


def bonus_difference_rows(db: Session, base_stmt, date_from: Optional[date], date_to: Optional[date]) -> list[dict]:
    """``base_stmt``: a select of Timesheet already restricted to what the caller may see."""
    from backend.models.timesheet import Timesheet
    end = date_to or date.today()
    begin = date_from or end - timedelta(days=MAX_DAYS - 1)
    if begin > end or (end - begin).days >= MAX_DAYS:
        raise ValueError(f"最多一次查 {MAX_DAYS} 天")
    # (rows with no bonus at all too: a Friday night's second half after 06:00 got nothing and is a Saturday morning)
    stmt = base_stmt.where(Timesheet.origin == "clock", Timesheet.work_date >= begin, Timesheet.work_date <= end,
                           Timesheet.start_time.is_not(None), Timesheet.end_time.is_not(None))
    rows = db.scalars(stmt.order_by(Timesheet.work_date.desc(), Timesheet.id)).all()
    return bonus_differences(db, rows)
