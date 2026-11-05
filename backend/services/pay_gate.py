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
  needs OUR confirmation of the quantity: a site confirmation by the Vorarbeiter / site manager (SITE_QTY_ROLES; finance
  uses the cutoff), the warehouse approval of the container record the row was split from (the worker on its crew, not
  above the share), our own employer decision in the verification ledger on the row's latest piece case (confirmed /
  resolved at exactly the row's quantity by a site or finance user who is not the row's employee — only the employer side
  of the case is read), or — at the payroll cutoff — finance's cutoff confirmation of a row whose source is complete
  (source_gaps), paid as recorded and flagged for a later review. A row whose source is incomplete is listed, not paid and
  never dropped. A difference found in the review is corrected, never deducted from wages. Nobody confirms or reviews the
  quantity of their own row.
· hourly_kpi rows without pieces or piece pay are time rows, and so is an hourly row whose pieces are only informational
  (no piece pay): the KPI ratio is recorded by our managers on the booked row.
· 0.1b floor pay first: a quantity row not payable yet still pays its floor at the payroll cutoff (clocked hours × the
  higher of its contract's guaranteed hourly rate and the day's minimum); the excess follows once the quantity is
  confirmed, each part paid once (pay_items). See the section at the end of this module.
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import date, datetime
from typing import Iterable, Optional

from sqlalchemy import String, and_, cast, func, literal, not_, or_, select
from sqlalchemy.orm import Session, aliased

from backend.models.container import ContainerRecord
from backend.models.pay_gate import PayQuantityConfirmation, PayrollBacklogRelease
from backend.models.timesheet import Timesheet

QUANTITY_TYPES = ("piece", "container")
CONTAINER_APPROVED = ("wh_approved", "fin_approved")
OPERATION_LIVE = ("pending", "confirmed")
EMPLOYER_DECIDED = ("confirmed", "resolved")
# Our site: the people who see the work and may confirm a quantity on site (routers/finance.confirm_pay_quantities).
# Finance confirms at the payroll cutoff instead, where the source is checked (R-M2).
SITE_QTY_ROLES = frozenset({"admin", "wh", "mgr", "warehouse_manager", "team_leader", "regional_manager"})
FIN_QTY_ROLES = frozenset({"admin", "fin"})
# Whose employer decision on a piece case in the verification ledger is our quantity confirmation (R-M1): the site and
# finance — not HR, which has no quantity route of its own — and never the row's own employee (four-eyes).
LEDGER_QTY_ROLES = SITE_QTY_ROLES | FIN_QTY_ROLES
# source_gaps texts that mean "more than the source holds": wages are never deducted later, so nobody pays such a row
# from the office (cutoff, or an admin's site confirmation); only the site that saw the work can confirm it
GAP_ABOVE_JOBS = "数量高于作业记录"
GAP_ABOVE_SHARE = "金额高于柜记录的分摊"
GAP_NOT_ON_CREW = "柜记录的人员名单里没有这个人"
GAP_PIECES_ON_CONTAINER = "计件行只挂在柜记录上，柜记录没有件数，截止日核对不了：请现场确认数量"
# B2-M7 / F-M2: one container, day and direction entered twice (any second record that is not rejected, whatever its
# crew — a record's workers cannot be edited, so a corrected crew is entered again): the container would be paid twice
GAP_DUPLICATE_RECORD = "同一个柜同一天同一装卸方向有两条没驳回的柜记录（录重了？）：先在「卸柜记录」驳回多余的一条"


def above_source(gaps: Iterable[str]) -> list[str]:
    """The gaps of a row that say it holds more than its source (or the worker is not on the container record, or the
    container was entered twice for the same day and direction)."""
    return [g for g in gaps if g.startswith((GAP_ABOVE_JOBS, GAP_ABOVE_SHARE)) or g in (GAP_NOT_ON_CREW,
                                                                                       GAP_DUPLICATE_RECORD)]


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


def _crew_list(column):
    """SQL: a container record's worker_ids JSON list ("[1, 2]", also with quoted ids) as ",1,2," — portable string
    functions only (SQLite and PostgreSQL), so membership is a LIKE '%,<id>,%' and the size is the number of commas − 1."""
    s = func.coalesce(column, "[]")
    for ch in (" ", '"', "[", "]"):
        s = func.replace(s, ch, "")
    return literal(",") + s + literal(",")


def _container_approved(t=Timesheet):
    """SQL: a container row whose container record our warehouse approved (the quantity is that container), the worker
    is on that record's crew (worker_ids), and the worker's live container rows of that site, container and day together
    pay no more than the worker's share of the approved records (group_pay ÷ crew size, as containers.split_to_timesheets
    splits it; 1 cent rounding). A second row for the same container (an exact or near-duplicate number) or a row above
    the share is not auto-confirmed: it falls back to the cutoff, which lists it with the gap (R-M3). The numbers are
    compared trimmed and upper case on both sides, as source_gaps does.
    F-M2 / F-M4: a second record of the same site, container, day and direction that is not rejected — whatever its crew
    or approval — holds every row of that container (GAP_DUPLICATE_RECORD); the check reads only the container records
    (correlated to the matched record, no timesheet scan)."""
    cr = aliased(ContainerRecord)
    t2 = aliased(Timesheet)
    crew = _crew_list(cr.worker_ids)
    on_crew = crew.like(literal("%,") + cast(t.employee_id, String) + literal(",%"))
    crew_size = func.nullif(func.length(crew) - func.length(func.replace(crew, ",", "")) - 1, 0)
    same = (cr.warehouse_code == t.warehouse_code, _container_no(cr.container_no) == _container_no(t.container_no),
            cr.work_date == t.work_date, cr.approval_status.in_(CONTAINER_APPROVED), on_crew)
    share = select(func.sum(func.coalesce(cr.group_pay, 0.0) / crew_size)).where(*same).scalar_subquery()
    # B2-M7 / F-M2: the same container, day and direction recorded twice (entered twice before create / approve refused
    # it, or entered again with a corrected crew): two group pays for one container, so nothing is auto-confirmed; the
    # cutoff lists it (GAP_DUPLICATE_RECORD) until the extra record is rejected. F-M4: correlated to the matched record
    # only — never to the outer timesheet — so no timesheets table is scanned inside it
    twin = aliased(ContainerRecord)
    doubled = (select(twin.id).where(
        twin.warehouse_code == cr.warehouse_code, _container_no(twin.container_no) == _container_no(cr.container_no),
        twin.work_date == cr.work_date, func.coalesce(twin.load_type, "unload") == func.coalesce(cr.load_type, "unload"),
        twin.id != cr.id, func.coalesce(twin.approval_status, "pending") != "rejected")
        .correlate(cr).exists())
    paid = select(func.sum(func.coalesce(t2.amount_hourly, 0) + func.coalesce(t2.amount_piece, 0)
                           + func.coalesce(t2.amount_kpi, 0))).where(
        t2.employee_id == t.employee_id, t2.warehouse_code == t.warehouse_code, t2.work_date == t.work_date,
        _container_no(t2.container_no) == _container_no(t.container_no),
        func.coalesce(t2.settlement_type, "hourly") == "container",
        func.coalesce(t2.approval_status, "draft") != "rejected").scalar_subquery()
    return and_(
        func.coalesce(t.settlement_type, "hourly") == "container",
        t.container_no.is_not(None),
        select(cr.id).where(*same).exists(),
        not_(select(cr.id).where(*same, doubled).exists()),
        func.coalesce(paid, 0) <= func.coalesce(share, -1) + 0.01,
    )


def _ledger_confirmed(t=Timesheet):
    """SQL: our employer side already decided the row's quantity in the verification ledger: the latest revision of the
    row's piece case has employer_status confirmed / resolved, and the quantity it decided — the employer's payable_qty
    when given, else the snapshot's reported_qty — is exactly the row's pieces. Only the employer side of the case is
    read (never the worker's or the client's columns, nor the combined state). A container row keeps its own path (the
    approved container record); a row without pieces has no quantity to have decided.
    Four-eyes (R-M1): a decision by the row's own employee never counts (routers/verifications.employer_decision also
    refuses it), and only a decision by our site or finance (LEDGER_QTY_ROLES) is a quantity confirmation — HR may close
    the case, but the pay side then waits for the site or the cutoff.
    The ledger confirms the quantity only (R-M5): the snapshot holds reported_qty, not the piece rate, and a later rate
    change does not open a new revision or stop the row from being paid. The rate is HR's contract decision (pay model,
    piece rate of the package), not something the site or the ledger confirms; the row is paid at the rate it carries."""
    from backend.models.employee import Employee
    from backend.models.user import User
    from backend.models.verification import VerificationCase
    vc = aliased(VerificationCase)
    latest = aliased(VerificationCase)
    owner = aliased(Employee)
    decider = aliased(User)
    latest_revision = (select(func.max(latest.revision_no))
                       .where(latest.reference_type == "timesheet", latest.reference_id == t.id, latest.kind == "piece")
                       .correlate_except(latest).scalar_subquery())
    decided = func.coalesce(vc.employer_payload["payable_qty"].as_float(), vc.source_snapshot["reported_qty"].as_float())
    own_decision = select(owner.id).where(owner.id == t.employee_id, owner.user_id.is_not(None),
                                          owner.user_id == vc.employer_user_id).correlate_except(owner).exists()
    by_site_or_finance = select(decider.id).where(decider.id == vc.employer_user_id,
                                                  decider.role.in_(sorted(LEDGER_QTY_ROLES))).correlate_except(decider).exists()
    return and_(
        func.coalesce(t.settlement_type, "hourly") != "container",
        func.coalesce(t.pieces, 0) > 0,
        select(vc.id).where(vc.reference_type == "timesheet", vc.reference_id == t.id, vc.kind == "piece",
                            vc.revision_no == latest_revision, vc.employer_status.in_(EMPLOYER_DECIDED),
                            func.abs(decided - func.coalesce(t.pieces, 0)) < 0.005,
                            by_site_or_finance, not_(own_decision)).exists(),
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
      site, container and day; a piece row to a live operation record (作业记录) of the worker that day with a quantity.
      A piece row linked only to such a container record (no job record of the worker there that day) is linked, but
      its pieces cannot be checked at the cutoff — container records carry no pieces — so it gets the explicit gap
      GAP_PIECES_ON_CONTAINER and waits for the site's quantity confirmation (R-M4);
    · its quantity is > 0 (a container row's quantity is its container);
    · its quantity is not above the source (wages are never deducted, so an overpayment could not be taken back): a
      piece row's pieces — all of the worker's quantity rows of that day and site together — are not more than the
      worker's live job records (作业记录) there that day; a container row's pay is not more than its share of the
      container record (group_pay ÷ workers, as containers.split_to_timesheets splits it) and the worker is on it; the
      container is not recorded twice for the same day and direction (B2-M7, F-M2: any two records not rejected,
      whatever their crews);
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
    directions: dict[tuple, list[tuple[str, set]]] = defaultdict(list)   # (site, container, day) → [(load_type, workers)]
    for w, c, d, group_pay, group_size, worker_ids, load_type in db.execute(select(
            ContainerRecord.warehouse_code, ContainerRecord.container_no, ContainerRecord.work_date,
            ContainerRecord.group_pay, ContainerRecord.group_size, ContainerRecord.worker_ids,
            ContainerRecord.load_type).where(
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
        directions[key].append((load_type or "unload", workers))
    clocked = {(e, d) for e, d in db.execute(select(ClockEvent.employee_id, ClockEvent.work_date).where(ClockEvent.voided_at.is_(None),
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
        on_container_only = (linked and not is_container and bool(t.container_no) and container in containers
                             and ops_qty.get((t.employee_id, t.work_date, t.warehouse_code), 0.0) <= 0)
        if on_container_only and float(t.pieces or 0) > 0:
            gaps.append(GAP_PIECES_ON_CONTAINER)
        elif linked and not is_container and float(t.pieces or 0) > 0:
            have, claimed = ops_qty.get((t.employee_id, t.work_date, t.warehouse_code), 0.0), row_qty.get(
                (t.employee_id, t.work_date, t.warehouse_code), float(t.pieces or 0))
            if claimed > have + 0.005:
                gaps.append(f"{GAP_ABOVE_JOBS}（当天这个仓库的作业记录 {have:g} 件，工时行合计 {claimed:g} 件）")
        if linked and is_container:
            mine = [s for s, workers in shares.get(container, []) if not workers or t.employee_id in workers]
            # B2-M7 / F-M2: entered twice for the same day and direction, whatever the crews of the two records
            all_directions = [lt for lt, _ in directions.get(container, [])]
            if len(all_directions) != len(set(all_directions)):
                gaps.append(GAP_DUPLICATE_RECORD)
            if not mine:
                gaps.append(GAP_NOT_ON_CREW)
            else:
                share = sum(mine)
                paid = container_pay.get((t.employee_id,) + container, 0.0)
                if paid > share + 0.01:
                    gaps.append(f"{GAP_ABOVE_SHARE}（每人 € {share:.2f}，工时行合计 € {paid:.2f}）")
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
                       period: Optional[str] = None, note: Optional[str] = None,
                       needs_review: Optional[bool] = None) -> list[PayQuantityConfirmation]:
    """Record our quantity confirmation of these rows at their current quantity and amount. ``cutoff`` confirmations
    are flagged for a later review (needs_review overrides it, e.g. an admin's site confirmation from the office)."""
    now = datetime.utcnow()
    out = []
    review = (method == "cutoff") if needs_review is None else bool(needs_review)
    for t in rows:
        c = PayQuantityConfirmation(timesheet_id=t.id, method=method, qty=float(t.pieces or 0),
                                    amount=round(float(t.amount_total or 0), 2), period=period,
                                    needs_review=review, confirmed_by=by, confirmed_by_user_id=user_id,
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
    # 0.1b: a row whose floor is already paid is not back pay — its excess follows on its own once confirmed
    on_slip |= floor_paid_ids(db, emp_ids) if emp_ids else set()
    return [t for t in payable if t.id not in on_slip], [t for t in held if t.id not in on_slip]


def release_before(db: Session, period_start: date) -> date:
    """Where the back-pay snapshot ends (R-M7): the start of the release month, or — when an earlier payroll month with
    payslips of this process (timesheet list on them) is not closed yet — the start of the earliest such month. The
    rows of a still-open month are its own normal rows (paid there or, booked late, as Nachberechnung in the next run);
    they never waited for the client and are not part of the one-time back pay."""
    from backend.models.finance import PayrollPeriod, Payslip
    closed = select(PayrollPeriod.period).where(PayrollPeriod.status == "closed")
    first_open = db.scalar(select(func.min(Payslip.period)).where(
        Payslip.period < f"{period_start:%Y-%m}", Payslip.timesheet_ids.is_not(None), Payslip.period.not_in(closed)))
    if not first_open:
        return period_start
    y, m = map(int, first_open.split("-"))
    return min(period_start, date(y, m, 1))


def backlog_report(db: Session, period_start: date, window_start: date) -> dict:
    """The back-pay list: booked, unpaid own rows of earlier months, summed per employee and employer company
    (contract_coverage.employer_on of each work date). ``outside_window`` = rows the normal run never pays any more
    (older than payroll_carryover_months), only the one-time release pays them. Only rows before release_before (the
    earliest month not closed yet): the rows of an open month are that month's normal rows."""
    from backend.models.employee import Employee
    from backend.models.group import LegalEntity
    from backend.services.contract_coverage import Employers
    before = release_before(db, period_start)
    payable, held = backlog_rows(db, before)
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
        "rows_before": before.isoformat(),
        "quantity_unconfirmed": unconfirmed,
        "quantity_unconfirmed_complete": sum(1 for r in unconfirmed if r["complete"]),
    }


def notify_backlog(db: Session, period: str, groups: list[dict], sender_display: str = "工资补发",
                   waiting: Optional[dict[int, int]] = None,
                   own_waiting: Optional[dict[int, int]] = None) -> tuple[int, list[str]]:
    """Tell every affected worker with a login (SystemMessage, direct): which earlier rows the back pay of ``period``
    pays and how much; ``waiting`` (employee id → rows) = their quantity rows that still wait for our quantity
    confirmation and follow once confirmed; ``own_waiting`` = those of them that are the releasing user's own rows
    (four-eyes: another person confirms them, R-M6). Returns (sent, emp_no of the workers without a login: HR tells them
    another way)."""
    waiting = waiting or {}
    own_waiting = own_waiting or {}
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
                     if waiting.get(emp_id) else "")
                  + (f"其中 {own_waiting[emp_id]} 条是你自己的记录：你不能自己确认数量（四眼），"
                     "要由另一位财务做截止日确认或由现场负责人确认。" if own_waiting.get(emp_id) else "")),
            msg_type="notice", priority="high"))
        sent += 1
    return sent, missing


# ── 0.1b floor pay first (先发保底) ─────────────────────────────────────────────
# A quantity row (piece / container) that the pay gate does not pay yet still pays its FLOOR at the payroll cutoff:
# floor = the row's clocked hours × max(the guaranteed hourly rate of its contract, the minimum of that day — MiLoG or
# the AÜG floor, labor_law.minimum_wage_floor). The EXCESS = max(0, the row's full amount − the floor paid) follows when
# our side confirms the quantity, in that or a later payroll, as its own pay item. The Timesheet stays one row; the
# payslip carries the parts (Payslip.pay_parts) and the close writes them to pay_items, one per (timesheet, part): the
# idempotency key, so neither part is paid twice. A piece total below the floor pays only the floor, never clawed back. A
# row without clocked hours is never estimated: it is listed as 工时缺失, and the site leads and HR are reminded from
# MISSING_HOURS_REMIND_DAYS days before the payroll cutoff (the last day of the payroll month). Rows payable in full
# before their first payroll pay as before (no split). Only days paid by the hour: a fixed salary / training allowance
# already pays the hours of its days, the variable pay of those days waits for the quantity as before.
FLOOR, EXCESS = "floor", "excess"
PAY_PARTS = (FLOOR, EXCESS)
MISSING_HOURS = "工时缺失"
MISSING_HOURS_REMIND_DAYS = 5
MISSING_HOURS_SUBJECT = "[工时缺失] 计件 / 卸柜行没有工时，发不了保底"
# R3-M4: where the hours of such a row are entered (routers/timesheets.correct_booked_hours)
CORRECT_HOURS_ACTION = ("在「工时」里找到这一行，点「更正工时」填上下班时间和休息（必须写原因；件数和金额不变，改动留审计，"
                        "本人可以在「我的工时」对新的工时提异议）")
FLOOR_RULE = ("先发保底（0.1b）：计件 / 卸柜行到工资截止日还没有我方数量确认的，先发保底 = 这一行打卡的工时 × max(合同保底时薪, "
              "当天适用的最低工资：MiLoG 或派遣工资下限)；数量确认后，超出保底的部分（计件 / 卸柜 / KPI 工资 − 已发保底，不低于 0，"
              "再加这一行的夜班 / 周日 / 节假日补贴：和全额发的行一样按 § 3b 拆成免税 / 应税）在当月或以后的工资里单独发。"
              "计件总额低于保底只发保底（补贴照发），绝不扣回。每行的保底、超出各只发一次（锁定时记进付款记录）。"
              "同一份活只发一次保底：同一个柜（同一天、同一装卸方向）录了两行的，只有一行发保底；同一个人同一天时间重叠的行，"
              "重叠的时间只发一次保底，已经发了工资的时间也不再发保底。"
              "没有工时的行不估算，列在「工时缺失」，工资截止日（工资月最后一天）前 5 天起每天提醒现场负责人和 HR，"
              "在「工时」里点「更正工时」补录。数量在第一次发工资前就确认了的行照旧全额发，不拆。")


def _cents(v) -> float:
    from decimal import ROUND_HALF_UP, Decimal
    return float(Decimal(str(float(v or 0))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def load_parts(raw: Optional[str]) -> dict[str, list[dict]]:
    """Payslip.pay_parts → {"floor": [...], "excess": [...]} (empty lists for a payslip without parts)."""
    try:
        data = json.loads(raw or "{}") or {}
    except (TypeError, ValueError):
        data = {}
    return {p: [x for x in (data.get(p) or []) if isinstance(x, dict) and x.get("id") is not None] for p in PAY_PARTS}


def guaranteed_hourly(db: Session, rows: list[Timesheet]) -> dict[int, float]:
    """The contract's guaranteed hourly rate of each row (0 = none): the guaranteed_hourly_floor of the employee wage of
    the row's work package valid on its day (计件 + 保底时薪, an active employee_payable price version); for an hourly /
    hourly_kpi row with piece pay on top also its own hourly base rate (that hourly part never depended on the
    quantity). Several versions valid that day (e.g. per operation): the highest."""
    from backend.models.domain import WorkPackageRate
    packages = {t.work_package_id for t in rows if t.work_package_id}
    versions = db.scalars(select(WorkPackageRate).where(
        WorkPackageRate.work_package_id.in_(packages), WorkPackageRate.rate_kind == "employee_payable",
        WorkPackageRate.status == "active", WorkPackageRate.guaranteed_hourly_floor.is_not(None))).all() if packages else []
    out: dict[int, float] = {}
    for t in rows:
        best = 0.0
        for r in versions:
            if (r.work_package_id == t.work_package_id and r.effective_from <= t.work_date
                    and (r.effective_until is None or r.effective_until >= t.work_date)):
                best = max(best, float(r.guaranteed_hourly_floor or 0))
        if (t.settlement_type or "hourly") in ("hourly", "hourly_kpi") and float(t.amount_hourly or 0) > 0:
            best = max(best, float(t.base_rate or 0))
        out[t.id] = best
    return out


def part_brief(t: Timesheet, part: str, **kw) -> dict:
    """One floor / excess part of a row, JSON-ready (what Payslip.pay_parts stores and the pay-gate list shows)."""
    return {**row_brief(t), "part": part, "full": _cents(t.amount_total), **kw}


def floor_parts(db: Session, rows: list[Timesheet], hours_of: Optional[dict[int, float]] = None) -> list[dict]:
    """The floor of each of these rows (each with clocked hours > 0): hours × max(guaranteed, minimum of the day).
    hours_of: the floor hours of a row whose clocked time is partly paid already (floor_once, R3-M1)."""
    from backend.services.labor_law import minimum_wage_floor
    guaranteed = guaranteed_hourly(db, rows)
    minimum: dict[tuple, float] = {}
    out = []
    for t in rows:
        key = (t.work_date, t.employee_id)
        if key not in minimum:
            minimum[key] = float(minimum_wage_floor(db, t.work_date, t.employee_id))
        rate = round(max(guaranteed.get(t.id, 0.0), minimum[key]), 4)
        hours = round(float(t.hours or 0) if hours_of is None or t.id not in hours_of else hours_of[t.id], 2)
        out.append(part_brief(t, FLOOR, hours=hours, rate=rate, amount=_cents(hours * rate), minimum=minimum[key],
                              guaranteed=guaranteed.get(t.id) or None))
    return out


# R3-M1: one floor per unit of work. The pay gate holds a duplicate (the same container recorded twice, two piece rows
# for the same hours) so that the work is not paid twice; its floor must not pay it twice either.
DUPLICATE_FLOOR = "与 {} 是同一份活，保底只发一次"
OVERLAP_FLOOR = "和 {} 的时间重叠：保底只按没有重叠的 {:g} h 发（原来 {:g} h）"


def _minute(v) -> Optional[int]:
    if v is None:
        return None
    if hasattr(v, "hour") and hasattr(v, "minute"):
        return int(v.hour) * 60 + int(v.minute)
    try:
        h, m = str(v).strip().split(":")[:2]
        return int(h) * 60 + int(m)
    except ValueError:
        return None


def _window(t: Timesheet) -> Optional[tuple[int, int]]:
    """The row's start–end in minutes of its work day (an end before the start is on the next day); None without both."""
    s, e = _minute(t.start_time), _minute(t.end_time)
    if s is None or e is None or s == e:
        return None
    return s, (e + 1440 if e < s else e)


def _work_key(t: Timesheet) -> Optional[tuple]:
    """A container row's unit of work: the worker, site, container (trimmed, upper case), day and direction."""
    if (t.settlement_type or "hourly") != "container" or not (t.container_no or "").strip():
        return None
    return (t.employee_id, t.warehouse_code, t.container_no.strip().upper(), t.work_date, t.load_type or "unload")


def _uncovered(w: tuple[int, int], spans: list[tuple]) -> tuple[int, Optional[str]]:
    """Minutes of the window w no span covers, and the row number of the span that overlaps it most."""
    s, e = w
    cuts = sorted((max(s, a), min(e, b), no) for a, b, no, _ in spans if min(e, b) > max(s, a))
    covered, cur, most = 0, s, defaultdict(int)
    for a, b, no in cuts:
        most[no] += b - a
        a = max(a, cur)
        if b > a:
            covered += b - a
            cur = b
    return (e - s) - covered, (max(most, key=most.get) if most else None)


def floor_once(db: Session, candidates: list[Timesheet], *, paid: dict, held: set[int]) -> tuple[list[dict], list[dict]]:
    """R3-M1: the floors of these candidate rows, at most one per unit of work, and the duplicates that get none.
    · container rows: one floor per (worker, site, container, day, direction) — the lowest row id, unless another row of
      that key is paid, payable or has its floor paid already;
    · per worker and day, a floor pays only the clocked time no other row pays: the row's hours × the share of its
      start–end window that is not covered by a paid / payable row of that day, a row whose floor is paid (pay_items or
      a payslip that is not a draft), or a candidate with a lower id. A row without both times is taken to overlap the
      day's other work (nothing to tell them apart): it pays only the hours above those already paid that day.
    paid: pay_gate.paid_parts of the candidates' employees; held: rows on a payslip that is not a draft.
    Returns (floor parts, duplicates — row_brief + duplicate_of + reason 「与 Tx 是同一份活，保底只发一次」)."""
    if not candidates:
        return [], []
    pairs = {(t.employee_id, t.work_date) for t in candidates}
    cand_ids = {t.id for t in candidates}
    others = [t for t in db.scalars(select(Timesheet).where(
        Timesheet.employee_id.in_({e for e, _ in pairs}), Timesheet.work_date.in_({d for _, d in pairs}),
        Timesheet.approval_status == "booked", Timesheet.source_type == "own",
        Timesheet.id.not_in(cand_ids))).all() if (t.employee_id, t.work_date) in pairs]
    payable = set(db.scalars(select(Timesheet.id).where(Timesheet.id.in_([t.id for t in others]),
                                                        pay_verified_condition())).all()) if others else set()
    state: dict[tuple, dict] = {}
    first: dict[tuple, Timesheet] = {}

    def day(t: Timesheet) -> dict:
        return state.setdefault((t.employee_id, t.work_date), {"spans": [], "loose": 0.0, "loose_by": []})

    for t in sorted(others, key=lambda r: r.id):
        if t.id in payable or t.paid_period or t.id in held:
            hours = float(t.hours or 0)
        elif (t.id, FLOOR) in paid:
            hours = float(paid[(t.id, FLOOR)].get("hours") or 0)
        else:
            continue   # not paid and not payable (e.g. still without our quantity confirmation and no floor yet)
        key = _work_key(t)
        if key is not None:
            first.setdefault(key, t)
        w, st = _window(t), day(t)
        if w is not None:
            st["spans"].append((w[0], w[1], t.ts_no, hours))
        elif hours > 0:
            st["loose"] += hours
            st["loose_by"].append(t.ts_no)
    hours_of: dict[int, float] = {}
    notes: dict[int, str] = {}
    duplicates: list[dict] = []
    granted: list[Timesheet] = []
    for t in sorted(candidates, key=lambda r: r.id):
        key = _work_key(t)
        if key is not None and key in first:
            duplicates.append({**row_brief(t), "duplicate_of": first[key].ts_no,
                               "reason": DUPLICATE_FLOOR.format(first[key].ts_no)})
            continue
        if key is not None:
            first[key] = t
        hours, w, st = float(t.hours or 0), _window(t), day(t)
        loose_by = st["loose_by"][-1] if st["loose_by"] else None
        if w is not None:
            free, by = _uncovered(w, st["spans"])
            h = hours * free / (w[1] - w[0])
            if st["loose"] > 0 and h > 0:   # paid time of the day without times: taken to be this time (once)
                take = min(h, st["loose"])
                h, st["loose"] = h - take, st["loose"] - take
                by = by or loose_by
        else:   # no times: taken to overlap all the time of the day paid or floored so far
            done = sum(x[3] for x in st["spans"]) + st["loose"]
            h, by = max(0.0, hours - done), (loose_by or (st["spans"][-1][2] if st["spans"] else None))
            st["loose"] = max(0.0, st["loose"] - hours)
        h = round(max(0.0, h), 2)
        if w is not None:
            st["spans"].append((w[0], w[1], t.ts_no, h))
        else:
            st["loose"] += h
            st["loose_by"].append(t.ts_no)
        if h <= 0:
            duplicates.append({**row_brief(t), "duplicate_of": by, "reason": DUPLICATE_FLOOR.format(by or "当天别的行")})
            continue
        if h < round(hours, 2):
            hours_of[t.id] = h
            notes[t.id] = OVERLAP_FLOOR.format(by or "当天别的行", h, round(hours, 2))
        granted.append(t)
    parts = floor_parts(db, granted, hours_of)
    for p in parts:
        if p["id"] in notes:
            p["overlap"] = notes[p["id"]]
    return parts, duplicates


EXCESS_SPLIT = ("piece", "kpi", "taxable_bonus", "tax_free", "sv_free")


def excess_part(t: Timesheet, floor: dict) -> dict:
    """The excess of a row whose floor was paid, split like a fully paid row (R3-M5). The floor is base wage: it counts
    against the row's hourly / piece / container pay and then its KPI premium (what counts towards the minimum), never
    against its § 3b surcharge, which a fully paid row gets on top of its MiLoG difference. So the excess =
    max(0, base − floor paid) + the surcharge: a base below the floor pays nothing more of the base and is never clawed
    back; the surcharge keeps its SFN split (sfn.split_bonus: tax-free, of it SV-free, taxable) and goes on the same
    payslip lines and LODAS wage types as on a fully paid row. piece = the rest of the hourly / piece / container pay
    (piece wage type), kpi = the rest of the KPI premium, taxable_bonus / tax_free / sv_free = the surcharge."""
    from backend.services.sfn import split_bonus
    paid = _cents(floor.get("amount"))
    kpi = float(t.amount_kpi or 0)
    base = float(t.amount_hourly or 0) + float(t.amount_piece or 0) + kpi - float(t.amount_deduction or 0)
    rest = max(0.0, base - paid)
    kpi_rest = _cents(min(kpi, rest))
    sfn = split_bonus(t)
    tax_free, taxable = _cents(sfn["tax_free"]), _cents(sfn["taxable"])
    amount = _cents(rest + tax_free + taxable)
    return part_brief(t, EXCESS, hours=0.0, rate=None, amount=amount, floor_paid=paid, floor_period=floor.get("period"),
                      piece=_cents(max(0.0, amount - kpi_rest - tax_free - taxable)), kpi=kpi_rest, taxable_bonus=taxable,
                      tax_free=tax_free, sv_free=_cents(sfn["sv_free"]))


def excess_for(t: Timesheet, floor: dict, paid: Optional[dict] = None) -> dict:
    """The excess of a row whose floor was paid: as paid (``paid``: its pay record — pay_items or an issued payslip; a
    record without its split gets the row's split when the amount is the same, else all piece pay, as it was paid then),
    or, not paid yet, as owed now (excess_part)."""
    now = excess_part(t, floor)
    if paid is None:
        return now
    amount = _cents(paid.get("amount"))
    if all(k in paid for k in EXCESS_SPLIT):
        return {**now, **{k: _cents(paid[k]) for k in EXCESS_SPLIT}, "amount": amount}
    if abs(amount - now["amount"]) < 0.005:
        return now
    return {**now, **{k: 0.0 for k in EXCESS_SPLIT}, "piece": amount, "amount": amount}


def excess_split(p: dict) -> dict:
    """The lines of an excess part: its own split, or — a part recorded before R3-M5 (no split stored) — all of it on the
    piece wage type, as it was paid then (a closed or issued month never changes on a re-export)."""
    amount = _cents(p.get("amount"))
    if all(k in p for k in EXCESS_SPLIT) and abs(sum(float(p[k] or 0) for k in EXCESS_SPLIT if k != "sv_free") - amount) < 0.005:
        return {k: _cents(p[k]) for k in EXCESS_SPLIT}
    return {"piece": amount, "kpi": 0.0, "taxable_bonus": 0.0, "tax_free": 0.0, "sv_free": 0.0}


def paid_parts(db: Session, employee_ids: Iterable[int]) -> dict[tuple[int, str], dict]:
    """The parts of these employees' rows already paid: pay_items (written at the close), and the parts on a payslip that
    is not a draft any more (issued, its month not closed yet). (timesheet id, part) → {amount, hours, rate, period,
    payslip_id, closed}."""
    from backend.models.finance import PayrollPeriod, Payslip
    from backend.models.pay_gate import PayItem
    ids = sorted(set(employee_ids))
    out: dict[tuple[int, str], dict] = {}
    if not ids:
        return out
    for c in db.scalars(select(PayItem).where(PayItem.employee_id.in_(ids))).all():
        out[(c.timesheet_id, c.part)] = {"amount": c.amount, "hours": c.hours, "rate": c.rate, "period": c.period,
                                         "payslip_id": c.payslip_id, "closed": True}
    closed = select(PayrollPeriod.period).where(PayrollPeriod.status == "closed")
    for s in db.scalars(select(Payslip).where(Payslip.employee_id.in_(ids), Payslip.status != "draft",
                                              Payslip.pay_parts.is_not(None), Payslip.period.not_in(closed))).all():
        for part, items in load_parts(s.pay_parts).items():
            for x in items:
                out.setdefault((int(x["id"]), part), {"amount": x.get("amount"), "hours": x.get("hours"),
                                                      "rate": x.get("rate"), "period": s.period, "payslip_id": s.id,
                                                      "closed": False, **{k: x[k] for k in EXCESS_SPLIT if k in x}})
    return out


def floor_paid_ids(db: Session, employee_ids: Optional[Iterable[int]] = None) -> set[int]:
    """Rows whose floor is paid (pay_items, or on a payslip that is not a draft): their excess is owed whatever their age
    (payroll_cycle.payroll_timesheets pays it outside the carry-over window too)."""
    from backend.models.finance import PayrollPeriod, Payslip
    from backend.models.pay_gate import PayItem
    stmt = select(PayItem.timesheet_id).where(PayItem.part == FLOOR)
    slips = select(Payslip.pay_parts).where(Payslip.status != "draft", Payslip.pay_parts.is_not(None),
                                            Payslip.period.not_in(select(PayrollPeriod.period)
                                                                  .where(PayrollPeriod.status == "closed")))
    if employee_ids is not None:
        ids = sorted(set(employee_ids))
        if not ids:
            return set()
        stmt, slips = stmt.where(PayItem.employee_id.in_(ids)), slips.where(Payslip.employee_id.in_(ids))
    out = set(db.scalars(stmt).all())
    for raw in db.scalars(slips).all():
        out |= {int(x["id"]) for x in load_parts(raw)[FLOOR]}
    return out


def record_paid_parts(db: Session, slip, by: str) -> list:
    """At the close of the payslip's month: one pay_items row per part on it (Payslip.pay_parts). Refuses (ValueError,
    the caller answers 409) a part that is already recorded — the unique key (timesheet, part) is the last guard."""
    from backend.models.pay_gate import PayItem
    made = []
    for part, items in load_parts(slip.pay_parts).items():
        for x in items:
            done = db.scalar(select(PayItem).where(PayItem.timesheet_id == int(x["id"]), PayItem.part == part))
            if done is not None:
                raise ValueError(f"{x.get('ts_no') or x['id']} 的{'保底' if part == FLOOR else '超出部分'}已在 {done.period} 发过")
            c = PayItem(timesheet_id=int(x["id"]), part=part, period=slip.period, payslip_id=slip.id,
                        employee_id=slip.employee_id, entity_id=slip.entity_id, hours=float(x.get("hours") or 0),
                        rate=x.get("rate"), amount=_cents(x.get("amount")), full_amount=x.get("full"),
                        floor_paid=x.get("floor_paid"), created_by=by)
            db.add(c)
            made.append(c)
    db.flush()
    return made


def remind_missing_hours(db: Session, today: Optional[date] = None, period: Optional[str] = None) -> int:
    """Hourly HR job (registered in services/terminations._run_due_jobs): from MISSING_HOURS_REMIND_DAYS days before
    the payroll cutoff (the last day of the payroll month) until that month is closed, once a day: the quantity rows
    without clocked hours (工时缺失 — their floor cannot be paid, nothing is estimated) go to the site leads of their
    warehouse (one message each) and to HR (one message with all of them). ``period``: that payroll month now, whatever
    the date (the 「提醒」 button on the payroll page). At most one message per recipient and day. Returns the number of
    messages."""
    from backend.models.message import SystemMessage
    from backend.models.work_job import LiveIssue
    from backend.services import payroll_cycle
    from backend.services.access import business_date
    from backend.services.live_issues import site_leads
    today = today or business_date()
    periods = [] if period is None or payroll_cycle.is_closed(db, period) else [period]
    for p in ((payroll_cycle.shift_month(f"{today:%Y-%m}", -1), f"{today:%Y-%m}") if period is None else ()):
        _, end = payroll_cycle.month_range(p)
        if (end - today).days <= MISSING_HOURS_REMIND_DAYS and not payroll_cycle.is_closed(db, p):
            periods.append(p)
    rows: dict[int, dict] = {}
    for p in periods:
        for r in payroll_cycle.pay_parts(db, p)["missing_hours"]:
            rows.setdefault(r["id"], {**r, "period": p})
    if not rows:
        return 0
    marker = f"#{today:%Y-%m-%d}"
    subject = f"{MISSING_HOURS_SUBJECT} {marker}"

    def line(r: dict) -> str:
        what = f"柜 {r['container_no']}" if r.get("settlement_type") == "container" else f"{r.get('pieces') or 0:g} 件"
        return f"· {r['ts_no']} {r['emp_name']}（{r['emp_no']}）{r['work_date']} {r['warehouse_code']}：{what}，€ {r['amount']:.2f}"

    def body(items: list[dict]) -> str:
        cutoff = sorted({r["period"] for r in items})
        return (f"下面 {len(items)} 条计件 / 卸柜行没有工时（工资月 {'、'.join(cutoff)}）。数量还没确认的行先按工时发保底"
                "（工时 × 合同保底时薪或最低工资），没有工时就发不了，系统也不估算。请和本人核对实际上下班时间，"
                f"{CORRECT_HOURS_ACTION}。工资截止日是工资月的最后一天。\n" + "\n".join(line(r) for r in items[:60])
                + (f"\n…… 共 {len(items)} 条" if len(items) > 60 else ""))

    sent = 0
    by_lead: dict[str, list[dict]] = defaultdict(list)
    for r in rows.values():
        for u in site_leads(db, LiveIssue(warehouse_code=r["warehouse_code"], employee_id=r["employee_id"], job_id=None)):
            by_lead[u.username].append(r)
    for username, items in by_lead.items():
        if db.scalar(select(SystemMessage.id).where(SystemMessage.subject == subject,
                                                    SystemMessage.recipient == username).limit(1)):
            continue
        db.add(SystemMessage(sender="system", sender_display="工资", recipient=username, subject=subject[:200],
                             body=body(items), msg_type="task", priority="high"))
        sent += 1
    if not db.scalar(select(SystemMessage.id).where(SystemMessage.subject == subject,
                                                    SystemMessage.recipient_role == "hr").limit(1)):
        db.add(SystemMessage(sender="system", sender_display="工资", recipient_role="hr", subject=subject[:200],
                             body=body(sorted(rows.values(), key=lambda r: (r["work_date"], r["ts_no"]))),
                             msg_type="task", priority="high"))
        sent += 1
    if sent:
        db.commit()
    return sent
