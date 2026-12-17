"""Read-only close diagnostics. Reuse payroll and B2B rules independently."""
from collections import Counter
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session, load_only

from backend.models.supplier import Supplier
from backend.models.timesheet import Timesheet as T
from backend.services import pay_gate
from backend.services.verification_cases import (
    b2b_unaccepted_timesheet_ids, timesheet_tripartite_verified_condition,
)


def check_month(db: Session, source: str, start: date, end: date, *, site=None, offset=0, limit=50):
    own = source == "employee"
    where = [T.work_date >= start, T.work_date < end,
             T.source_type == ("own" if own else "supplier")]
    if site:
        where.append(T.warehouse_code == site)
    gate = pay_gate.pay_verified_condition() if own else timesheet_tripartite_verified_condition()
    stmt = (select(T, gate.label("eligible")).options(load_only(
        T.id, T.ts_no, T.employee_id, T.work_date, T.warehouse_code, T.biz_line,
        T.approval_status, T.supplier_id, T.hours, T.pieces, T.settlement_type,
        T.work_package_id, T.work_assignment_id, T.container_no,
    )).where(*where).order_by(T.work_date, T.id))
    suppliers = set() if own else set(db.scalars(select(Supplier.id)))
    counts, sites, details = Counter(), set(), []
    affected = total = disputes = 0
    # Keep batches below SQLite's parameter limit, with no row-by-row proof lookups.
    for batch in db.execute(stmt.execution_options(yield_per=400)).partitions(400):
        booked = [row for row, _ in batch if row.approval_status == "booked"]
        rejected_by_gate = [row for row, ok in batch if row.approval_status == "booked" and not ok]
        floors = pay_gate.floor_paid_ids(db, {t.employee_id for t in rejected_by_gate}) if own and rejected_by_gate else set()
        contested = pay_gate.worker_disputes(db, [t.id for t in booked]) if own else {}
        candidates = [row for row, ok in batch if ok and row.approval_status == "booked"
                      and row.supplier_id in suppliers]
        unaccepted = b2b_unaccepted_timesheet_ids(db, candidates) if candidates else set()
        for row, ok in batch:
            total += 1
            sites.add(row.warehouse_code)
            disputed = row.id in contested
            disputes += int(disputed)
            if row.approval_status != "booked":
                reason = row.approval_status if row.approval_status in {
                    "draft", "wh_pending", "fin_pending", "rejected"} else "unknown"
            elif own:
                reason = "ready" if ok else ("floor" if row.id in floors else "quantity")
            elif row.supplier_id not in suppliers:
                reason = "supplier_missing"
            elif not ok:
                reason = "verification"
            elif row.id in unaccepted:
                reason = "acceptance"
            else:
                reason = "ready"
            counts[reason] += 1
            if reason == "ready" and not disputed:
                continue
            if offset <= affected < offset + limit:
                details.append({"id": row.id, "number": row.ts_no, "day": row.work_date, "site": row.warehouse_code,
                                "line": row.biz_line, "reason": reason, "disputed": disputed})
            affected += 1
    return {"source": source, "period": start.isoformat()[:7], "total": total,
            "counts": dict(counts), "worker_disputes": disputes, "affected": affected,
            "sites": sorted(sites), "details": details, "offset": offset, "limit": limit}


def prior_months(db: Session, start: date, *, offset=0, limit=50):
    """Same cutoff as payroll's backlog. Supply no salary, name, or authority to pay."""
    before = pay_gate.release_before(db, start)
    payable, held = pay_gate.backlog_rows(db, before)
    ordered = sorted([(t, "prior") for t in payable] + [(t, "quantity") for t in held],
                     key=lambda pair: (pair[0].work_date, pair[0].id))
    return {"before": before, "prior": len(payable), "quantity": len(held), "offset": offset,
            "limit": limit, "total": len(ordered),
            "details": [{"id": t.id, "number": t.ts_no, "day": t.work_date,
                         "site": t.warehouse_code, "line": t.biz_line, "reason": reason}
                        for t, reason in ordered[offset:offset + limit]]}
