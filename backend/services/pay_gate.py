"""The pay side of a time / quantity record (docs/实施总计划_打卡人员与WMS.md 0.1; A:0.1, B:0.9, K26).

Wages = worker confirmation + employer confirmation, never the client's. Nothing in this module reads the client's side
of a verification case (client_status / client_payload / client_comment, nor the combined ``status``, which turns
"disputed" when only the client disputes): what the client confirms, disputes or lets lapse decides only whether we
may invoice (backend/services/verification_cases.py, owned by billing).

Phase-0 rules (the full deemed-confirmation rules of both sides follow in 1.2 / 1.4 / 4.8):
· employer confirmation = the row is booked (Timesheet.approval_status == 'booked', i.e. site approval + finance booking)
  and it is our own staff (source_type == 'own'; a supplier's people are paid by the supplier);
· worker confirmation = the worker has not disputed the row. A worker who disputes does not hold his own wages: the
  row is paid as the employer recorded it and listed (worker_disputes), the difference is settled in a later month;
· a row whose pay depends on a quantity (piece, container, piece pay, an hourly_kpi row with pieces; quantity_row) also
  needs OUR confirmation of the quantity: a site confirmation by the Vorarbeiter / site manager, the warehouse approval of
  the container record the row was split from, our own employer decision in the verification ledger on the row's latest
  piece case (confirmed / resolved at exactly the row's quantity — only the employer side of the case is read), or — at
  the payroll cutoff — finance's cutoff confirmation of a row whose source is complete (source_gaps), paid as recorded and
  flagged for a later review. A row whose source is incomplete is listed, not paid and never dropped. A difference found
  in the review is corrected, never deducted from wages. Nobody confirms or reviews the quantity of their own row.
· hourly_kpi rows without pieces or piece pay are time rows, and so is an hourly row whose pieces are only informational
  (no piece pay): the KPI ratio is recorded by our managers on the booked row.
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import date, datetime
from typing import Iterable, Optional

from sqlalchemy import and_, func, not_, or_, select
from sqlalchemy.orm import Session, aliased

from backend.models.container import ContainerRecord
from backend.models.pay_gate import PayQuantityConfirmation, PayrollBacklogRelease
from backend.models.timesheet import Timesheet

QUANTITY_TYPES = ("piece", "container")
CONTAINER_APPROVED = ("wh_approved", "fin_approved")
OPERATION_LIVE = ("pending", "confirmed")
EMPLOYER_DECIDED = ("confirmed", "resolved")


# ── which rows need a quantity confirmation ────────────────────────────────────
def quantity_row_condition(t=Timesheet):
    """SQL: the row's pay depends on a quantity: piece / container rows, any row with piece pay, an hourly_kpi row with
    pieces. The pieces of a plain hourly row without piece pay are only information: its pay does not depend on them.
    NULLs read as 0 / hourly, so the negation never drops a row."""
    stype = func.coalesce(t.settlement_type, "hourly")
    return or_(
        stype.in_(QUANTITY_TYPES),
        func.coalesce(t.amount_piece, 0) > 0,
        and_(stype == "hourly_kpi", func.coalesce(t.pieces, 0) > 0),
    )


def is_quantity_row(t: Timesheet) -> bool:
    stype = t.settlement_type or "hourly"
    return (stype in QUANTITY_TYPES or float(t.amount_piece or 0) > 0
            or (stype == "hourly_kpi" and float(t.pieces or 0) > 0))


def _confirmation_matches(t=Timesheet):
    """SQL: a quantity confirmation of this row that still holds its current quantity and amount."""
    c = aliased(PayQuantityConfirmation)
    return select(c.id).where(
        c.timesheet_id == t.id,
        func.abs(c.qty - func.coalesce(t.pieces, 0)) < 0.005,
        func.abs(c.amount - func.coalesce(t.amount_total, 0)) < 0.005,
    ).exists()


def _container_no(column):
    """SQL: a container number compared the way source_gaps compares it (spaces trimmed, upper case)."""
    return func.upper(func.trim(column))


def _container_approved(t=Timesheet):
    """SQL: a container row whose container record our warehouse approved (the quantity is that container). The numbers
    are compared trimmed and upper case on both sides, as source_gaps does."""
    cr = aliased(ContainerRecord)
    return and_(
        func.coalesce(t.settlement_type, "hourly") == "container",
        t.container_no.is_not(None),
        select(cr.id).where(cr.warehouse_code == t.warehouse_code, _container_no(cr.container_no) == _container_no(t.container_no),
                            cr.work_date == t.work_date, cr.approval_status.in_(CONTAINER_APPROVED)).exists(),
    )


def _ledger_confirmed(t=Timesheet):
    """SQL: our employer side already decided the row's quantity in the verification ledger: the latest revision of the
    row's piece case has employer_status confirmed / resolved, and the quantity it decided — the employer's payable_qty
    when given, else the snapshot's reported_qty — is exactly the row's pieces. Only the employer side of the case is
    read (never the worker's or the client's columns, nor the combined state). A container row keeps its own path (the
    approved container record); a row without pieces has no quantity to have decided."""
    from backend.models.verification import VerificationCase
    vc = aliased(VerificationCase)
    latest = aliased(VerificationCase)
    latest_revision = (select(func.max(latest.revision_no))
                       .where(latest.reference_type == "timesheet", latest.reference_id == t.id, latest.kind == "piece")
                       .correlate_except(latest).scalar_subquery())
    decided = func.coalesce(vc.employer_payload["payable_qty"].as_float(), vc.source_snapshot["reported_qty"].as_float())
    return and_(
        func.coalesce(t.settlement_type, "hourly") != "container",
        func.coalesce(t.pieces, 0) > 0,
        select(vc.id).where(vc.reference_type == "timesheet", vc.reference_id == t.id, vc.kind == "piece",
                            vc.revision_no == latest_revision, vc.employer_status.in_(EMPLOYER_DECIDED),
                            func.abs(decided - func.coalesce(t.pieces, 0)) < 0.005).exists(),
    )


def quantity_confirmed_condition():
    """SQL: our side confirmed the row's quantity (site, cutoff, approved container record, or our employer decision on
    the row's latest piece case in the verification ledger)."""
    return or_(_confirmation_matches(), _container_approved(), _ledger_confirmed())


def quantity_ok_condition():
    """SQL: no quantity to confirm, or our side confirmed it."""
    return or_(not_(quantity_row_condition()), quantity_confirmed_condition())


def pay_verified_condition():
    """SQL condition of a timesheet row payroll may pay: employer confirmation (booked, own staff) and, for a quantity
    row, our quantity confirmation. A worker dispute never holds the row (it is paid as recorded and listed); the
    client's state is never read."""
    return and_(Timesheet.approval_status == "booked", Timesheet.source_type == "own", quantity_ok_condition())


def pay_filter() -> tuple:
    """pay_verified_condition() as the tuple payroll_cycle._base_filter returns."""
    return (Timesheet.approval_status == "booked", Timesheet.source_type == "own", quantity_ok_condition())


def quantity_pending_condition():
    """SQL: a booked own quantity row still without our quantity confirmation (payroll cannot pay it yet)."""
    return and_(Timesheet.approval_status == "booked", Timesheet.source_type == "own", quantity_row_condition(),
                not_(quantity_confirmed_condition()))


# ── worker side ──────────────────────────────────────────────────────────────
def worker_disputes(db: Session, timesheet_ids: Iterable[int]) -> dict[int, dict]:
    """Open worker disputes of these rows: the latest revision of a verification case (time or piece) in which the
    worker disputed and the employer has not decided yet. Only the worker and employer sides are read."""
    from backend.models.verification import VerificationCase
    ids = sorted(set(timesheet_ids))
    if not ids:
        return {}
    out: dict[int, dict] = {}
    for chunk in (ids[i:i + 500] for i in range(0, len(ids), 500)):
        rows = db.execute(select(
            VerificationCase.reference_id, VerificationCase.kind, VerificationCase.revision_no,
            VerificationCase.worker_status, VerificationCase.worker_comment, VerificationCase.worker_payload,
            VerificationCase.employer_status, VerificationCase.worker_at, VerificationCase.case_no,
        ).where(VerificationCase.reference_type == "timesheet", VerificationCase.reference_id.in_(chunk))
          .order_by(VerificationCase.reference_id, VerificationCase.kind, VerificationCase.revision_no.desc(),
                    VerificationCase.id.desc())).all()
        latest: dict[tuple, tuple] = {}
        for r in rows:
            latest.setdefault((r.reference_id, r.kind), r)
        for (ref, kind), r in latest.items():
            if r.worker_status == "disputed" and r.employer_status not in EMPLOYER_DECIDED:
                d = out.setdefault(ref, {"kinds": [], "comment": None, "claimed": {}, "case_no": r.case_no,
                                         "disputed_at": r.worker_at})
                d["kinds"].append(kind)
                d["comment"] = d["comment"] or r.worker_comment
                d["claimed"].update(r.worker_payload or {})
    return out


# ── source completeness (cutoff confirmation) ───────────────────────────────────
def source_gaps(db: Session, rows: list[Timesheet], disputes: Optional[dict[int, dict]] = None) -> dict[int, list[str]]:
    """Why a quantity row's source is not complete (empty list = complete). Complete (master plan 0.1):
    · it links to a job record or a container record: a container row to a non-rejected container record of the same
      site, container and day; a piece row to a live operation record (作业记录) of the worker that day with a quantity,
      or to such a container record;
    · its quantity is > 0 (a container row's quantity is its container);
    · its quantity is not above the source (wages are never deducted, so an overpayment could not be taken back): a
      piece row's pieces — all of the worker's quantity rows of that day and site together — are not more than the
      worker's live job records (作业记录) there that day; a container row's pay is not more than its share of the
      container record (group_pay ÷ workers, as containers.split_to_timesheets splits it) and the worker is on it;
    · the worker clocked in that day, or has a booked time row with hours that day;
    · the row has no open worker dispute (an open correction of a booked row sends it back out of 'booked').
    """
    from backend.models.clock import ClockEvent
    from backend.models.operation import OperationLog
    if not rows:
        return {}
    disputes = worker_disputes(db, [t.id for t in rows]) if disputes is None else disputes
    emp_ids = {t.employee_id for t in rows}
    days = {t.work_date for t in rows}
    lo, hi = min(days), max(days)
    ops: set[tuple] = set()
    ops_qty: dict[tuple, float] = defaultdict(float)   # (employee, day, site) → live job-record quantity
    for e, d, w, q in db.execute(select(OperationLog.employee_id, OperationLog.work_date, OperationLog.warehouse_code,
                                        OperationLog.qty).where(
            OperationLog.employee_id.in_(emp_ids), OperationLog.work_date >= lo, OperationLog.work_date <= hi,
            OperationLog.status.in_(OPERATION_LIVE), func.coalesce(OperationLog.qty, 0) > 0)).all():
        ops.add((e, d))
        ops_qty[(e, d, w)] += float(q or 0)
    # every live quantity row of the worker that day and site counts against the same source (two rows of 150 against
    # 200 job pieces are 100 too many, whichever of them is confirmed first)
    t2 = aliased(Timesheet)
    row_qty: dict[tuple, float] = defaultdict(float)
    container_pay: dict[tuple, float] = defaultdict(float)
    for e, d, w, stype, pieces, c, pay in db.execute(select(
            t2.employee_id, t2.work_date, t2.warehouse_code, t2.settlement_type, t2.pieces, t2.container_no,
            func.coalesce(t2.amount_hourly, 0) + func.coalesce(t2.amount_piece, 0) + func.coalesce(t2.amount_kpi, 0)).where(
            t2.employee_id.in_(emp_ids), t2.work_date >= lo, t2.work_date <= hi,
            func.coalesce(t2.approval_status, "draft") != "rejected", quantity_row_condition(t2))).all():
        if (stype or "hourly") == "container":
            container_pay[(e, w, (c or "").strip().upper(), d)] += float(pay or 0)
        else:
            row_qty[(e, d, w)] += float(pieces or 0)
    containers: set[tuple] = set()
    shares: dict[tuple, list[tuple[float, set]]] = defaultdict(list)   # (site, container, day) → [(share, workers)]
    for w, c, d, group_pay, group_size, worker_ids in db.execute(select(
            ContainerRecord.warehouse_code, ContainerRecord.container_no, ContainerRecord.work_date,
            ContainerRecord.group_pay, ContainerRecord.group_size, ContainerRecord.worker_ids).where(
            ContainerRecord.work_date >= lo, ContainerRecord.work_date <= hi,
            func.coalesce(ContainerRecord.approval_status, "pending") != "rejected")).all():
        key = (w, (c or "").strip().upper(), d)
        containers.add(key)
        try:
            workers = {int(i) for i in json.loads(worker_ids or "[]")}
        except (TypeError, ValueError):
            workers = set()
        n = len(workers) or max(int(group_size or 1), 1)
        shares[key].append((float(group_pay or 0) / n, workers))
    clocked = {(e, d) for e, d in db.execute(select(ClockEvent.employee_id, ClockEvent.work_date).where(
        ClockEvent.employee_id.in_(emp_ids), ClockEvent.work_date >= lo, ClockEvent.work_date <= hi)).all()}
    booked_time = {(e, d) for e, d in db.execute(select(Timesheet.employee_id, Timesheet.work_date).where(
        Timesheet.employee_id.in_(emp_ids), Timesheet.work_date >= lo, Timesheet.work_date <= hi,
        Timesheet.approval_status == "booked", func.coalesce(Timesheet.hours, 0) > 0)).all()}
    out: dict[int, list[str]] = {}
    for t in rows:
        gaps: list[str] = []
        key = (t.employee_id, t.work_date)
        container = (t.warehouse_code, (t.container_no or "").strip().upper(), t.work_date)
        is_container = (t.settlement_type or "hourly") == "container"
        linked = (container in containers) if is_container else (key in ops or (bool(t.container_no) and container in containers))
        if not linked:
            gaps.append("挂不上柜记录" if is_container else "挂不上作业单或柜记录")
        if not is_container and float(t.pieces or 0) <= 0:
            gaps.append("数量为 0")
        if linked and not is_container and float(t.pieces or 0) > 0:
            have, claimed = ops_qty.get((t.employee_id, t.work_date, t.warehouse_code), 0.0), row_qty.get(
                (t.employee_id, t.work_date, t.warehouse_code), float(t.pieces or 0))
            if claimed > have + 0.005:
                gaps.append(f"数量高于作业记录（当天这个仓库的作业记录 {have:g} 件，工时行合计 {claimed:g} 件）")
        if linked and is_container:
            mine = [s for s, workers in shares.get(container, []) if not workers or t.employee_id in workers]
            if not mine:
                gaps.append("柜记录的人员名单里没有这个人")
            else:
                share = sum(mine)
                paid = container_pay.get((t.employee_id,) + container, 0.0)
                if paid > share + 0.01:
                    gaps.append(f"金额高于柜记录的分摊（每人 € {share:.2f}，工时行合计 € {paid:.2f}）")
        if key not in clocked and key not in booked_time:
            gaps.append("当天没有打卡，也没有已入账的工时")
        if t.id in disputes:
            gaps.append("工人提了异议，还没处理")
        out[t.id] = gaps
    return out


def row_brief(t: Timesheet) -> dict:
    return {"id": t.id, "ts_no": t.ts_no, "employee_id": t.employee_id, "emp_no": t.emp_no, "emp_name": t.emp_name,
            "work_date": t.work_date.isoformat() if t.work_date else None, "warehouse_code": t.warehouse_code,
            "settlement_type": t.settlement_type, "pieces": float(t.pieces or 0), "container_no": t.container_no,
            "hours": float(t.hours or 0), "amount": round(float(t.amount_total or 0), 2)}


def pending_quantity_rows(db: Session, end: date, start: Optional[date] = None) -> list[Timesheet]:
    """Booked own quantity rows up to ``end`` (from ``start``) not yet paid and without our quantity confirmation."""
    stmt = select(Timesheet).where(quantity_pending_condition(), Timesheet.paid_period.is_(None), Timesheet.work_date <= end)
    if start is not None:
        stmt = stmt.where(Timesheet.work_date >= start)
    return db.scalars(stmt.order_by(Timesheet.work_date, Timesheet.id)).all()


def confirm_quantities(db: Session, rows: list[Timesheet], *, method: str, by: str, user_id: Optional[int] = None,
                       period: Optional[str] = None, note: Optional[str] = None) -> list[PayQuantityConfirmation]:
    """Record our quantity confirmation of these rows at their current quantity and amount. ``cutoff`` confirmations
    are flagged for a later review."""
    now = datetime.utcnow()
    out = []
    for t in rows:
        c = PayQuantityConfirmation(timesheet_id=t.id, method=method, qty=float(t.pieces or 0),
                                    amount=round(float(t.amount_total or 0), 2), period=period,
                                    needs_review=method == "cutoff", confirmed_by=by, confirmed_by_user_id=user_id,
                                    confirmed_at=now, note=(note or "").strip()[:500] or None)
        db.add(c)
        out.append(c)
    db.flush()
    return out


def own_row_ids(db: Session, rows: Iterable[Timesheet], user_id: Optional[int]) -> set[int]:
    """The rows among these that belong to the employee record of this user account (four-eyes: nobody confirms or
    reviews the quantity of their own row)."""
    from backend.models.employee import Employee
    rows = list(rows)
    if user_id is None or not rows:
        return set()
    mine = set(db.scalars(select(Employee.id).where(Employee.user_id == user_id,
                                                     Employee.id.in_({t.employee_id for t in rows}))).all())
    return {t.id for t in rows if t.employee_id in mine}


OWN_ROW_REASON = "这是你自己的工时行，不能由你确认数量（四眼），请另一位财务或现场负责人处理"


def cutoff_confirm(db: Session, period_end: date, *, by: str, user_id: Optional[int], period: str,
                   timesheet_ids: Optional[Iterable[int]] = None) -> dict:
    """The finance cutoff confirmation of a payroll month: every pending quantity row up to the month's end whose source
    is complete gets a cutoff confirmation (paid as recorded, flagged for review); incomplete rows are listed with the
    reasons and left as they are (not paid, not dropped). The acting user's own rows are left out and listed under
    ``own_rows`` (four-eyes, as for the site confirmation)."""
    rows = pending_quantity_rows(db, period_end)
    if timesheet_ids is not None:
        wanted = set(timesheet_ids)
        rows = [t for t in rows if t.id in wanted]
    own = own_row_ids(db, rows, user_id)
    rows, own_rows = [t for t in rows if t.id not in own], [t for t in rows if t.id in own]
    gaps = source_gaps(db, rows)
    complete = [t for t in rows if not gaps.get(t.id)]
    confirmations = confirm_quantities(db, complete, method="cutoff", by=by, user_id=user_id, period=period,
                                       note="工资截止日确认：来源完整，照发，事后复核")
    return {"confirmed": [{**row_brief(t), "confirmation_id": c.id} for t, c in zip(complete, confirmations)],
            "incomplete": [{**row_brief(t), "gaps": gaps[t.id]} for t in rows if gaps.get(t.id)],
            "own_rows": [{**row_brief(t), "reason": OWN_ROW_REASON} for t in own_rows]}


def review_queue(db: Session) -> list[dict]:
    """Cutoff confirmations still waiting for their later review."""
    out = []
    for c, t in db.execute(select(PayQuantityConfirmation, Timesheet).join(Timesheet, Timesheet.id == PayQuantityConfirmation.timesheet_id)
                           .where(PayQuantityConfirmation.needs_review.is_(True))
                           .order_by(PayQuantityConfirmation.confirmed_at, PayQuantityConfirmation.id)).all():
        out.append({**row_brief(t), "confirmation_id": c.id, "period": c.period, "confirmed_by": c.confirmed_by,
                    "confirmed_at": c.confirmed_at.isoformat() if c.confirmed_at else None, "paid_period": t.paid_period})
    return out


# ── one-time back pay (Nachzahlung) ───────────────────────────────────────────
def release_for(db: Session, period: str) -> Optional[PayrollBacklogRelease]:
    return db.scalar(select(PayrollBacklogRelease).where(PayrollBacklogRelease.period == period))


def released_ids(db: Session, period: str) -> set[int]:
    """The rows the one-time back pay pays regardless of payroll_carryover_months: in the release's own payroll month
    and in every later one, until each row is paid (the callers only read rows of an open month with paid_period still
    empty). A released row the release month did not pay therefore carries forward to the next open month instead of
    falling out as too old. Also the release's waiting rows: quantity rows that at release time still waited for our
    quantity confirmation (source incomplete) — they are paid as part of the back pay once our side confirms them."""
    out: set[int] = set()
    for r in db.scalars(select(PayrollBacklogRelease).where(PayrollBacklogRelease.period <= period)).all():
        for raw in (r.timesheet_ids, r.waiting_ids):
            try:
                out |= {int(i) for i in json.loads(raw or "[]")}
            except (TypeError, ValueError):
                continue
    return out


def backlog_rows(db: Session, before: date) -> tuple[list[Timesheet], list[Timesheet]]:
    """Booked, unpaid own-staff rows of the months before ``before``: (payable now under the pay gate, quantity rows still
    without our quantity confirmation)."""
    from backend.models.finance import PayrollPeriod, Payslip
    base = (Timesheet.approval_status == "booked", Timesheet.source_type == "own", Timesheet.paid_period.is_(None),
            Timesheet.work_date < before)
    payable = db.scalars(select(Timesheet).where(*base, quantity_ok_condition())
                         .order_by(Timesheet.employee_id, Timesheet.work_date, Timesheet.id)).all()
    held = db.scalars(select(Timesheet).where(*base, not_(quantity_ok_condition()))
                      .order_by(Timesheet.employee_id, Timesheet.work_date, Timesheet.id)).all()
    # a row already on an issued payslip of a month not closed yet is paid there (the close sets paid_period): no back pay
    emp_ids = {t.employee_id for t in payable + held}
    closed = select(PayrollPeriod.period).where(PayrollPeriod.status == "closed")
    on_slip: set[int] = set()
    for raw in (db.scalars(select(Payslip.timesheet_ids).where(
            Payslip.status != "draft", Payslip.employee_id.in_(emp_ids), Payslip.period.not_in(closed))).all()
            if emp_ids else []):
        try:
            on_slip |= {int(i) for i in json.loads(raw or "[]")}
        except (TypeError, ValueError):
            continue
    return [t for t in payable if t.id not in on_slip], [t for t in held if t.id not in on_slip]


def backlog_report(db: Session, period_start: date, window_start: date) -> dict:
    """The back-pay list: booked, unpaid own rows of earlier months, summed per employee and employer company
    (contract_coverage.employer_on of each work date). ``outside_window`` = rows the normal run never pays any more
    (older than payroll_carryover_months), only the one-time release pays them."""
    from backend.models.employee import Employee
    from backend.models.group import LegalEntity
    from backend.services.contract_coverage import Employers
    payable, held = backlog_rows(db, period_start)
    employer = Employers(db, {t.employee_id for t in payable + held})
    names = {x.id: x.short_name or x.name for x in db.scalars(select(LegalEntity)).all()}
    emps = {e.id: e for e in db.scalars(select(Employee).where(Employee.id.in_({t.employee_id for t in payable + held} or {-1}))).all()}
    groups: dict[tuple, dict] = {}
    for t in payable:
        x = employer(t.employee_id, t.work_date)
        e = emps.get(t.employee_id)
        g = groups.setdefault((t.employee_id, x), {
            "employee_id": t.employee_id, "emp_no": e.emp_no if e else t.emp_no, "emp_name": e.name if e else t.emp_name,
            "entity_id": x, "entity": names.get(x) or ("未指定公司" if x is None else f"公司 #{x}"),
            "rows": 0, "amount": 0.0, "hours": 0.0, "earliest": None, "outside_window": 0, "timesheet_ids": []})
        g["rows"] += 1
        g["amount"] += float(t.amount_total or 0)
        g["hours"] += float(t.hours or 0)
        g["earliest"] = min(g["earliest"], t.work_date) if g["earliest"] else t.work_date
        g["outside_window"] += t.work_date < window_start
        g["timesheet_ids"].append(t.id)
    out = sorted(groups.values(), key=lambda g: (g["emp_no"] or "", g["entity_id"] or 0))
    for g in out:
        g["amount"], g["hours"] = round(g["amount"], 2), round(g["hours"], 2)
        g["earliest"] = g["earliest"].isoformat() if g["earliest"] else None
    # quantity rows still without our quantity confirmation: complete source → finance does the cutoff confirmation
    # first (the release refuses until then); incomplete → listed with what is missing, kept as waiting rows of the release
    gaps = source_gaps(db, held)
    unconfirmed = [{**row_brief(t), "complete": not gaps.get(t.id), "gaps": gaps.get(t.id, []),
                    "outside_window": t.work_date < window_start} for t in held]
    return {
        "groups": out,
        "rows": len(payable), "employees": len({t.employee_id for t in payable}),
        "amount": round(sum(float(t.amount_total or 0) for t in payable), 2),
        "outside_window": sum(1 for t in payable if t.work_date < window_start),
        "window_start": window_start.isoformat(),
        "quantity_unconfirmed": unconfirmed,
        "quantity_unconfirmed_complete": sum(1 for r in unconfirmed if r["complete"]),
    }


def notify_backlog(db: Session, period: str, groups: list[dict], sender_display: str = "工资补发",
                   waiting: Optional[dict[int, int]] = None) -> tuple[int, list[str]]:
    """Tell every affected worker with a login (SystemMessage, direct): which earlier rows the back pay of ``period``
    pays and how much; ``waiting`` (employee id → rows) = their quantity rows that still wait for our quantity
    confirmation and follow once confirmed. Returns (sent, emp_no of the workers without a login: HR tells them another
    way)."""
    waiting = waiting or {}
    from backend.models.employee import Employee
    from backend.models.message import SystemMessage
    from backend.models.user import User
    per_emp: dict[int, list[dict]] = defaultdict(list)
    for g in groups:
        per_emp[g["employee_id"]].append(g)
    sent, missing = 0, []
    for emp_id, gs in per_emp.items():
        e = db.get(Employee, emp_id)
        u = db.get(User, e.user_id) if e is not None and e.user_id else None
        if u is None:
            missing.append(e.emp_no if e is not None else str(emp_id))
            continue
        rows = sum(g["rows"] for g in gs)
        amount = round(sum(g["amount"] for g in gs), 2)
        earliest = min(g["earliest"] for g in gs if g["earliest"])
        y, m = period.split("-")
        db.add(SystemMessage(
            sender="system", sender_display=sender_display, recipient=u.username,
            subject=f"工资补发：{m}/{y} 的工资里补发 {rows} 条以前的工时"[:200],
            body=(f"你有 {rows} 条已经入账、但还没发的工时（最早 {earliest}，合计 € {amount:.2f}，税前）。"
                  f"这些工时以前要等甲方确认才能发；现在工资只看你和公司的确认，不再等甲方，"
                  f"会在 {m}/{y} 的工资条里作为补发（Nachzahlung）一起发给你。"
                  "工资条上逐月列出。对金额有疑问，请在工时页面对相应的记录提异议，或者联系人事。"
                  + (f"另有 {waiting[emp_id]} 条计件 / 卸柜记录还在等我们核对数量，核对后在下一次工资里补发，不会作废。"
                     if waiting.get(emp_id) else "")),
            msg_type="notice", priority="high"))
        sent += 1
    return sent, missing
