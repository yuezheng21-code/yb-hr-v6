"""Creation and strict gating helpers for auditable three-party verification."""
from __future__ import annotations

import json
from typing import Optional

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, aliased

from backend.models.container import ContainerRecord
from backend.models.operation import OperationLog
from backend.models.timesheet import Timesheet
from backend.models.verification import VerificationCase


def timesheet_verification_kinds(row: Timesheet) -> set[str]:
    """Return the independent evidence types required before a timesheet can be booked."""
    kinds = {"time"}
    if row.pieces or row.settlement_type in {"piece", "hourly_kpi", "container"}:
        kinds.add("piece")
    return kinds


def ensure_timesheet_verification_cases(
    db: Session,
    row: Timesheet,
    *,
    created_by: Optional[int] = None,
    force_revision: bool = False,
) -> int:
    """Create or revise time/piece cases using the submitted timesheet as an immutable snapshot."""
    kinds = timesheet_verification_kinds(row)
    existing_rows = db.scalars(
        select(VerificationCase)
        .where(
            VerificationCase.reference_type == "timesheet",
            VerificationCase.reference_id == row.id,
            VerificationCase.kind.in_(kinds),
        )
        .order_by(
            VerificationCase.kind,
            VerificationCase.revision_no.desc(),
            VerificationCase.id.desc(),
        )
    ).all()
    latest: dict[str, VerificationCase] = {}
    for case in existing_rows:
        latest.setdefault(case.kind, case)

    piece_snapshot = {
        "source_no": row.ts_no,
        "reported_qty": float(row.pieces or 0),
        "unit": "柜" if row.settlement_type == "container" else "件",
    }
    if row.settlement_type == "container":
        piece_snapshot.update({
            "container_no": row.container_no,
            "container_type": row.container_type,
            "load_type": row.load_type,
        })
    snapshots: dict[str, dict] = {
        "time": {
            "source_no": row.ts_no,
            "reported_start_time": row.start_time,
            "reported_end_time": row.end_time,
            "reported_hours": float(row.hours or 0),
            "break_minutes": int(row.break_minutes or 0),
        },
        "piece": piece_snapshot,
    }
    created = []
    for kind in sorted(kinds):
        previous = latest.get(kind)
        same_scope = previous and (
            previous.employee_id == row.employee_id
            and previous.supplier_id == row.supplier_id
            and previous.biz_line == row.biz_line
            and previous.warehouse_code == row.warehouse_code
            and previous.work_date == row.work_date
            and previous.work_package_id == row.work_package_id
            and previous.work_assignment_id == row.work_assignment_id
        )
        if (previous and same_scope and not force_revision
                and (previous.source_snapshot or {}) == snapshots[kind]):
            continue
        revision_no = (previous.revision_no + 1) if previous else 1
        prefix = "T"
        created.append(VerificationCase(
            case_no=f"VFY-{row.work_date:%Y%m%d}-{prefix}{row.id}-{kind.upper()}-R{revision_no}",
            reference_type="timesheet",
            reference_id=row.id,
            kind=kind,
            revision_no=revision_no,
            supersedes_id=previous.id if previous else None,
            employee_id=row.employee_id,
            emp_no=row.emp_no,
            emp_name=row.emp_name,
            supplier_id=row.supplier_id,
            biz_line=row.biz_line,
            warehouse_code=row.warehouse_code,
            work_package_id=row.work_package_id,
            work_assignment_id=row.work_assignment_id,
            work_date=row.work_date,
            source_system="yb-hr-v6",
            source_event_id=row.ts_no,
            source_snapshot=snapshots[kind],
            created_by=created_by,
        ))
    if created:
        db.add_all(created)
        db.flush()
    return len(created)



def _latest_confirmed_case_exists(reference_type: str, reference_id, kind: str):
    case = aliased(VerificationCase)
    latest = aliased(VerificationCase)
    latest_revision = (
        select(func.max(latest.revision_no))
        .where(
            latest.reference_type == reference_type,
            latest.reference_id == reference_id,
            latest.kind == kind,
        )
        .correlate_except(latest)
        .scalar_subquery()
    )
    return select(case.id).where(
        case.reference_type == reference_type,
        case.reference_id == reference_id,
        case.kind == kind,
        case.revision_no == latest_revision,
        case.status == "closed",
        case.worker_status == "confirmed",
        case.client_status == "confirmed",
        case.employer_status == "confirmed",
    ).exists()


def timesheet_tripartite_verified_condition():
    """SQL condition for a latest, fully confirmed time case and required piece case."""
    piece_required = or_(
        Timesheet.pieces > 0,
        Timesheet.settlement_type.in_({"piece", "hourly_kpi", "container"}),
    )
    return and_(
        _latest_confirmed_case_exists("timesheet", Timesheet.id, "time"),
        or_(
            ~piece_required,
            _latest_confirmed_case_exists("timesheet", Timesheet.id, "piece"),
        ),
    )


def operation_tripartite_verified_condition():
    """SQL condition for the latest required time/piece confirmations on an operation row."""
    piece_required = or_(OperationLog.qty > 0, OperationLog.hours <= 0)
    time_required = OperationLog.hours > 0
    return and_(
        or_(
            ~piece_required,
            _latest_confirmed_case_exists("operation", OperationLog.id, "piece"),
        ),
        or_(
            ~time_required,
            _latest_confirmed_case_exists("operation", OperationLog.id, "time"),
        ),
    )


def fully_confirmed_container_record_ids(db: Session, rows: list[ContainerRecord]) -> set[int]:
    """Return approved container records with a mapped, confirmed, fully verified record for every worker."""
    if not rows:
        return set()
    expected_refs_by_container: dict[int, list[str]] = {}
    all_refs: set[str] = set()
    for row in rows:
        try:
            worker_ids = json.loads(row.worker_ids or "[]")
        except (TypeError, json.JSONDecodeError):
            worker_ids = []
        expected_count = max(int(row.group_size or 0), 1)
        refs = [f"container:{row.cn_no}:{worker_id}" for worker_id in worker_ids]
        if not refs or len(refs) != expected_count:
            expected_refs_by_container[row.id] = []
            continue
        expected_refs_by_container[row.id] = refs
        all_refs.update(refs)
    if not all_refs:
        return set()

    logs = db.scalars(select(OperationLog).where(
        OperationLog.source == "container",
        OperationLog.external_ref.in_(all_refs),
        OperationLog.status == "confirmed",
    )).all()
    logs_by_ref = {log.external_ref: log for log in logs if log.external_ref}
    required_kinds: dict[int, set[str]] = {}
    for log in logs:
        kinds = set()
        if float(log.qty or 0) > 0 or float(log.hours or 0) <= 0:
            kinds.add("piece")
        if float(log.hours or 0) > 0:
            kinds.add("time")
        required_kinds[log.id] = kinds or {"piece"}
    verified_logs = fully_confirmed_reference_ids(db, "operation", required_kinds)
    return {
        container_id
        for container_id, refs in expected_refs_by_container.items()
        if refs and all(
            ref in logs_by_ref and logs_by_ref[ref].id in verified_logs
            for ref in refs
        )
    }

def case_is_fully_confirmed(case: VerificationCase) -> bool:
    """A resolved dispute is auditable, but is not the same as three explicit confirmations."""
    return (
        case.status == "closed"
        and case.worker_status == "confirmed"
        and case.client_status == "confirmed"
        and case.employer_status == "confirmed"
    )


def fully_confirmed_reference_ids(
    db: Session,
    reference_type: str,
    required_kinds_by_id: dict[int, set[str]],
) -> set[int]:
    """Return references whose latest case for every required kind has three explicit confirmations."""
    if not required_kinds_by_id:
        return set()
    reference_ids = list(required_kinds_by_id)
    kinds = set().union(*required_kinds_by_id.values())
    rows = db.scalars(
        select(VerificationCase)
        .where(
            VerificationCase.reference_type == reference_type,
            VerificationCase.reference_id.in_(reference_ids),
            VerificationCase.kind.in_(kinds),
        )
        .order_by(
            VerificationCase.reference_id,
            VerificationCase.kind,
            VerificationCase.revision_no.desc(),
            VerificationCase.id.desc(),
        )
    ).all()
    latest: dict[tuple[int, str], VerificationCase] = {}
    for case in rows:
        latest.setdefault((case.reference_id, case.kind), case)

    confirmed = set()
    for reference_id, required_kinds in required_kinds_by_id.items():
        if all(
            (case := latest.get((reference_id, kind))) is not None
            and case_is_fully_confirmed(case)
            for kind in required_kinds
        ):
            confirmed.add(reference_id)
    return confirmed
