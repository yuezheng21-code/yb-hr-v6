"""Three-party verification for employee time and warehouse output.

Worker, client and employer decisions are stored independently. This router never
rewrites the source timesheet or WMS operation row and never treats silence as consent.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.employee import Employee
from backend.models.operation import OperationLog, OperationType
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.models.verification import VerificationAction, VerificationCase
from backend.models.warehouse import Warehouse
from backend.schemas.verification import EmployerDecisionIn, PartyConfirmationIn, VerificationGenerateIn
from backend.services import pay_gate
from backend.services.access import effective_warehouse_codes
from backend.services.client_scope import (
    AUEG, CLIENT_NOT_APPLICABLE, ScopeResolver, client_side_applies, client_warehouses, hides_labour_input,
)
from backend.services.verification_rules import next_case_status, reconciliation_signals, validate_payload

router = APIRouter(prefix="/api/v1/verifications", tags=["three-party-verification"])
GENERATE_ROLES = {"admin", "hr", "mgr", "wh"}
EMPLOYER_ROLES = {"admin", "hr", "fin", "mgr"}
READ_ROLES = EMPLOYER_ROLES | {"wh", "sup", "worker", "client"}


def _employee_for_worker(db: Session, user: User) -> Employee:
    emp = db.scalar(select(Employee).where(Employee.user_id == user.id))
    if emp is None:
        raise HTTPException(403, "Worker account is not linked to an employee")
    return emp


def _case_scope(stmt, user: User, db: Session):
    if user.role == "worker":
        employee = _employee_for_worker(db, user)
        return stmt.where(VerificationCase.employee_id == employee.id)
    if user.role == "client":
        # SQL pre-filter only: the client's sites and never a case without a client side (Werk / Dienst, 0.8). Every
        # caller then keeps only the cases ScopeResolver.client_sees_case allows: the client's own customer at the site
        # (甲方 ∩ 仓库, 0.9) and a delivery model with a client side (AÜG / legacy).
        warehouses = client_warehouses(user)
        if not warehouses:
            raise HTTPException(403, "Client account has no warehouse scope")
        return stmt.where(VerificationCase.warehouse_code.in_(warehouses),
                          VerificationCase.client_status != CLIENT_NOT_APPLICABLE)
    if user.role not in READ_ROLES:
        raise HTTPException(403, "Forbidden")

    if user.role == "sup" and not user.bound_supplier_id:
        return stmt.where(VerificationCase.id == -1)
    if user.bound_supplier_id:
        stmt = stmt.where(VerificationCase.supplier_id == user.bound_supplier_id)
    if user.bound_biz_line:
        stmt = stmt.where(VerificationCase.biz_line == user.bound_biz_line)

    visible_codes = effective_warehouse_codes(db, user)
    if visible_codes is not None:
        stmt = stmt.where(
            VerificationCase.warehouse_code.in_(visible_codes) if visible_codes else VerificationCase.id == -1
        )
    return stmt


def _get_case(db: Session, case_id: int, user: User) -> VerificationCase:
    case = db.scalar(_case_scope(select(VerificationCase).where(VerificationCase.id == case_id), user, db))
    if case is None or (user.role == "client" and not ScopeResolver(db).client_sees_case(user, case)):
        raise HTTPException(404, "Verification case not found")
    return case


def _clean_payload(kind: str, side: str, payload: dict) -> dict:
    try:
        return validate_payload(kind, side, payload)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


# Source-snapshot fields a client may see: what was reported and where — never worker or
# supplier identity (employee_id, emp_no, supplier_id, biz_line) and never wage/cost data.
# work_assignment_id is never shown (it identifies one person's placement, B:0.6 / 0.8).
CLIENT_SNAPSHOT_KEYS = frozenset({
    "source_no", "source_event_id", "task_ref", "operation", "unit",
    "reported_qty", "reported_hours", "error_qty", "reported_start_time", "reported_end_time", "break_minutes",
    "qty", "hours",
    "work_date", "warehouse_code", "client_name", "work_package_id",
    "container_no", "container_type", "load_type",
})
# Werk / Dienst: no labour input either — no hours, no start / end, no breaks (0.8; the client side does not exist there,
# this is the second fence for older cases created before it)
LABOUR_INPUT_KEYS = frozenset({"reported_hours", "hours", "reported_start_time", "reported_end_time", "break_minutes"})


def _snapshot_for(case: VerificationCase, is_client: bool, model: Optional[str] = None) -> dict:
    snapshot = case.source_snapshot or {}
    if not is_client:
        return snapshot
    hidden = LABOUR_INPUT_KEYS if hides_labour_input(model) else frozenset()
    return {k: v for k, v in snapshot.items() if k in CLIENT_SNAPSHOT_KEYS and k not in hidden}


def _case_dict(case: VerificationCase, user: User, db: Session, actions: Optional[list[VerificationAction]] = None,
               resolver: Optional[ScopeResolver] = None) -> dict:
    is_client = user.role == "client"
    is_worker = user.role == "worker"
    internal = user.role in EMPLOYER_ROLES or user.role in {"wh", "sup"}
    resolver = resolver or ScopeResolver(db)
    model = resolver.case_model(case)
    result = {
        "id": case.id,
        "case_no": case.case_no,
        "reference_type": case.reference_type,
        "reference_id": case.reference_id,
        "revision_no": case.revision_no,
        "supersedes_id": case.supersedes_id,
        "kind": case.kind,
        "status": case.status,
        "work_date": case.work_date,
        "warehouse_code": case.warehouse_code,
        "client_name": case.client_name,
        "source_system": case.source_system,
        "source_event_id": case.source_event_id,
        "source_snapshot": _snapshot_for(case, is_client, model),
        "delivery_model": model,
        "client_side": client_side_applies(model) and case.client_status != CLIENT_NOT_APPLICABLE,
        "worker_status": case.worker_status,
        "client_status": case.client_status,
        "employer_status": case.employer_status,
        "worker_at": case.worker_at,
        "client_at": case.client_at,
        "employer_at": case.employer_at,
        "created_at": case.created_at,
        "updated_at": case.updated_at,
    }
    if not is_client:
        result.update({"employee_id": case.employee_id, "emp_no": case.emp_no, "emp_name": case.emp_name,
                       "biz_line": case.biz_line})
    elif model == AUEG:
        # AÜG: the client confirms the hours of the named workers it called off (K16); the full name only, never the
        # employee number (K17). Werk / Dienst cases never reach a client (client_sees_case).
        result["emp_name"] = case.emp_name
    # Worker sees client acceptance values; client does not see worker statements or identity.
    if not is_client:
        result.update({"worker_payload": case.worker_payload, "worker_comment": case.worker_comment})
    if not is_worker:
        result.update({"client_payload": case.client_payload, "client_comment": case.client_comment})
    if not is_client:
        result.update({
            "employer_decision": case.employer_decision,
            "employer_payload": case.employer_payload,
            "resolution_comment": case.resolution_comment,
        })
    if internal:
        result.update({"supplier_id": case.supplier_id})
    result["signals"] = reconciliation_signals(
        case.kind, case.source_snapshot or {}, case.worker_payload, case.client_payload, case.employer_payload,
        audience="client" if is_client else "worker" if is_worker else "internal",
    )

    if actions is None:
        actions = db.scalars(
            select(VerificationAction).where(VerificationAction.case_id == case.id)
            .order_by(VerificationAction.created_at, VerificationAction.id)
        ).all()
    visible_history = []
    for action in actions:
        item = {
            "id": action.id,
            "side": action.side,
            "decision": action.decision,
            "actor_role": action.actor_role,
            "actor_name": action.actor_name if internal or action.side == ("worker" if is_worker else "client" if is_client else "") else None,
            "created_at": action.created_at,
        }
        if internal or (is_worker and action.side != "employer") or (is_client and action.side == "client"):
            item["payload"] = action.payload
            item["comment"] = action.comment
        visible_history.append(item)
    result["history"] = visible_history
    return result


def _make_case(*, reference_type: str, reference_id: int, kind: str, employee_id: int, emp_no: Optional[str],
               emp_name: Optional[str], supplier_id: Optional[int], biz_line: Optional[str], warehouse_code: Optional[str], client_name: Optional[str],
               work_date: date, source_system: Optional[str], source_event_id: Optional[str], source_snapshot: dict,
               created_by: int, revision_no: int = 1, supersedes_id: Optional[int] = None,
               client_status: str = "pending", work_package_id: Optional[int] = None,
               work_assignment_id: Optional[int] = None) -> VerificationCase:
    prefix = "T" if reference_type == "timesheet" else "O"
    case_no = f"VFY-{work_date:%Y%m%d}-{prefix}{reference_id}-{kind.upper()}-R{revision_no}"
    return VerificationCase(
        case_no=case_no, reference_type=reference_type, reference_id=reference_id, kind=kind,
        revision_no=revision_no, supersedes_id=supersedes_id,
        employee_id=employee_id, emp_no=emp_no, emp_name=emp_name, supplier_id=supplier_id, biz_line=biz_line,
        warehouse_code=warehouse_code, client_name=client_name, work_date=work_date,
        work_package_id=work_package_id, work_assignment_id=work_assignment_id,
        source_system=source_system, source_event_id=source_event_id, source_snapshot=source_snapshot,
        client_status=client_status, created_by=created_by,
    )


# Office roles: their employer decision on a piece case pays the row (services/pay_gate._ledger_confirmed) without
# anybody on site having seen the work, so it is checked against the source first (B2-M4, the R-M2 rule in the ledger)
OFFICE_QTY_ROLES = frozenset({"fin", "admin"})


def _source_room(db: Session, row: Timesheet) -> float:
    """How many pieces the worker's live job records (作业记录) of the row's day and site still hold for this row: the
    job-record quantity minus the worker's other live quantity rows there that day (as pay_gate.source_gaps counts)."""
    have = db.scalar(select(func.coalesce(func.sum(OperationLog.qty), 0.0)).where(
        OperationLog.employee_id == row.employee_id, OperationLog.work_date == row.work_date,
        OperationLog.warehouse_code == row.warehouse_code, OperationLog.status.in_(pay_gate.OPERATION_LIVE),
        func.coalesce(OperationLog.qty, 0) > 0)) or 0.0
    others = db.scalar(select(func.coalesce(func.sum(Timesheet.pieces), 0.0)).where(
        Timesheet.employee_id == row.employee_id, Timesheet.work_date == row.work_date,
        Timesheet.warehouse_code == row.warehouse_code, Timesheet.id != row.id,
        func.coalesce(Timesheet.approval_status, "draft") != "rejected",
        func.coalesce(Timesheet.settlement_type, "hourly") != "container",
        pay_gate.quantity_row_condition())) or 0.0
    return max(float(have) - float(others), 0.0)


def _refuse_office_above_source(db: Session, case: VerificationCase, user: User, payload: dict) -> None:
    """B2-M4 / F-M1: finance or an admin closing the piece case of a timesheet row from the office pays the row
    (pay_gate._ledger_confirmed) without anybody on site having seen the work, and wages are never deducted later. So the
    office decides only a row whose source is complete — the cutoff's completeness rule (pay_gate.source_gaps), not only
    "above the source": a row without any job record (挂不上作业单或柜记录), a piece row only on a container record
    (GAP_PIECES_ON_CONTAINER, R-M4: the site confirms it), a row whose job record was rejected after a 409, no clock-in,
    … are all refused (409, naming the gaps). The worker's open dispute on this very piece case is what the decision
    settles, so it is not counted against it. The one exception: a decision with a payable_qty within what the worker's
    live job records still hold (_source_room; room 0 → only payable_qty 0 closes the case). Only the site that saw the
    work confirms such a row (routers/finance.confirm_pay_quantities). Decisions made before this check keep counting."""
    if case.reference_type != "timesheet" or case.kind != "piece" or user.role not in OFFICE_QTY_ROLES:
        return
    row = db.get(Timesheet, case.reference_id)
    if row is None or (row.settlement_type or "hourly") == "container" or not pay_gate.is_quantity_row(row):
        return
    disputes = pay_gate.worker_disputes(db, [row.id])
    mine = disputes.get(row.id)
    if mine is not None:   # the decision being made answers the worker's dispute of this piece case
        kinds = [k for k in mine["kinds"] if k != "piece"]
        if kinds:
            disputes[row.id] = {**mine, "kinds": kinds}
        else:
            disputes.pop(row.id)
    gaps = pay_gate.source_gaps(db, [row], disputes=disputes).get(row.id, [])
    if not gaps:
        return
    room = _source_room(db, row)
    payable = payload.get("payable_qty")
    if payable is not None and float(payable) <= room + 0.005:
        return
    over = pay_gate.above_source(gaps)
    raise HTTPException(409, f"{row.ts_no or '这一行'}：{'；'.join(gaps)}。财务 / 管理员在核验台账里只能给来源完整的行结案"
                             f"（{'不能按高于来源的数量结案，' if over else ''}工资发了就不能再扣）。请现场负责人在「工资闸门」"
                             f"做现场数量确认，或在雇主决定里把「合同工资计件数量」改成不超过 {room:g} 件（作业记录还剩的件数）")


def _source_client_status(db: Session, reference_type: str, source, resolver: ScopeResolver) -> str:
    """The client side of a new case / revision from its source record (0.8: none for Werk / Dienst)."""
    from backend.services.verification_cases import operation_client_status, timesheet_client_status
    if reference_type == "timesheet":
        return timesheet_client_status(db, source, resolver)
    return operation_client_status(db, source, resolver)


@router.get("")
def list_verification_cases(
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    status: Optional[str] = None,
    kind: Optional[str] = None,
    warehouse_code: Optional[str] = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role not in READ_ROLES:
        raise HTTPException(403, "Forbidden")
    stmt = _case_scope(select(VerificationCase), user, db)
    if date_from:
        stmt = stmt.where(VerificationCase.work_date >= date_from)
    if date_to:
        stmt = stmt.where(VerificationCase.work_date <= date_to)
    if status:
        stmt = stmt.where(VerificationCase.status == status)
    if kind in {"time", "piece"}:
        stmt = stmt.where(VerificationCase.kind == kind)
    if warehouse_code:
        stmt = stmt.where(VerificationCase.warehouse_code == warehouse_code)
    resolver = ScopeResolver(db)
    ordered = stmt.order_by(VerificationCase.work_date.desc(), VerificationCase.id.desc())
    if user.role == "client":
        # 甲方 ∩ 仓库 and only cases with a client side: filtered per case (the customer and the delivery model come
        # from the case's package / placement / site on its work date)
        visible = [c for c in db.scalars(ordered).all() if resolver.client_sees_case(user, c)]
        total, cases = len(visible), visible[:500]
    else:
        total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        cases = db.scalars(ordered.limit(500)).all()
    case_ids = [c.id for c in cases]
    actions_by_case: dict[int, list[VerificationAction]] = {}
    if case_ids:
        actions = db.scalars(
            select(VerificationAction).where(VerificationAction.case_id.in_(case_ids))
            .order_by(VerificationAction.created_at, VerificationAction.id)
        ).all()
        for action in actions:
            actions_by_case.setdefault(action.case_id, []).append(action)
    return {
        "total": total,
        "items": [_case_dict(c, user, db, actions_by_case.get(c.id, []), resolver) for c in cases],
    }


@router.post("/generate", status_code=201)
def generate_verification_cases(
    body: VerificationGenerateIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role not in GENERATE_ROLES:
        raise HTTPException(403, "Only company operations roles can generate cases")
    if body.date_to < body.date_from:
        raise HTTPException(422, "date_to must not be earlier than date_from")
    if (body.date_to - body.date_from).days > 92:
        raise HTTPException(422, "Generate at most 93 days at a time")
    warehouse = body.warehouse_code.strip().upper() if body.warehouse_code else None
    visible_codes = effective_warehouse_codes(db, user)
    if visible_codes is not None:
        if warehouse and warehouse not in visible_codes:
            raise HTTPException(403, "Warehouse scope violation")
        if warehouse is None and len(visible_codes) == 1:
            warehouse = next(iter(visible_codes))

    existing = {
        (r[0], r[1], r[2])
        for r in db.execute(select(VerificationCase.reference_type, VerificationCase.reference_id, VerificationCase.kind)).all()
    }
    created = 0
    skipped_existing = 0
    skipped_unmatched = 0
    new_cases: list[VerificationCase] = []
    resolver = ScopeResolver(db)

    if body.include_timesheets:
        stmt = select(Timesheet).where(Timesheet.work_date.between(body.date_from, body.date_to))
        if warehouse:
            stmt = stmt.where(Timesheet.warehouse_code == warehouse)
        elif visible_codes is not None:
            stmt = stmt.where(
                Timesheet.warehouse_code.in_(visible_codes) if visible_codes else Timesheet.id == -1
            )
        if user.role != "admin":
            if user.bound_supplier_id:
                stmt = stmt.where(Timesheet.supplier_id == user.bound_supplier_id)
            if user.bound_biz_line:
                stmt = stmt.where(Timesheet.biz_line == user.bound_biz_line)
            if user.bound_zone:
                stmt = stmt.where(Timesheet.warehouse_code.in_(select(Warehouse.code).where(Warehouse.zone == user.bound_zone)))
        for row in db.scalars(stmt).all():
            keys = [("timesheet", row.id, "time")]
            if row.pieces or row.settlement_type in {"piece", "hourly_kpi"}:
                keys.append(("timesheet", row.id, "piece"))
            for ref_type, ref_id, case_kind in keys:
                if (ref_type, ref_id, case_kind) in existing:
                    skipped_existing += 1
                    continue
                if case_kind == "time":
                    snapshot = {
                        "source_no": row.ts_no,
                        "reported_start_time": row.start_time,
                        "reported_end_time": row.end_time,
                        "reported_hours": float(row.hours or 0),
                        "break_minutes": int(row.break_minutes or 0),
                    }
                else:
                    snapshot = {"source_no": row.ts_no, "reported_qty": float(row.pieces or 0), "unit": "件"}
                new_cases.append(_make_case(
                    reference_type=ref_type, reference_id=ref_id, kind=case_kind, employee_id=row.employee_id,
                    emp_no=row.emp_no, emp_name=row.emp_name, supplier_id=row.supplier_id,
                    biz_line=row.biz_line,
                    warehouse_code=row.warehouse_code, client_name=None, work_date=row.work_date,
                    source_system="yb-hr-v7", source_event_id=row.ts_no, source_snapshot=snapshot, created_by=user.id,
                    client_status=_source_client_status(db, "timesheet", row, resolver),
                    work_package_id=row.work_package_id, work_assignment_id=row.work_assignment_id,
                ))
                existing.add((ref_type, ref_id, case_kind))

    if body.include_operations:
        # 0.14 receipt → RECV (B2-M2 / B2-I1): a pay-only row gets no case — a closed case is what lets a row onto the
        # invoice draft, and the receipt is paid to the worker but never billed
        stmt = select(OperationLog).where(OperationLog.work_date.between(body.date_from, body.date_to),
                                          OperationLog.pay_only.is_not(True))
        if warehouse:
            stmt = stmt.where(OperationLog.warehouse_code == warehouse)
        elif visible_codes is not None:
            stmt = stmt.where(
                OperationLog.warehouse_code.in_(visible_codes) if visible_codes else OperationLog.id == -1
            )
        if user.role != "admin":
            if user.bound_supplier_id:
                stmt = stmt.where(OperationLog.supplier_id == user.bound_supplier_id)
            if user.bound_biz_line:
                stmt = stmt.where(OperationLog.employee_id.in_(select(Employee.id).where(Employee.biz_line == user.bound_biz_line)))
            if user.bound_zone:
                stmt = stmt.where(OperationLog.warehouse_code.in_(select(Warehouse.code).where(Warehouse.zone == user.bound_zone)))
        type_rows = db.scalars(select(OperationType)).all()
        type_by_id = {t.id: t for t in type_rows}
        for row in db.scalars(stmt).all():
            if row.employee_id is None:
                skipped_unmatched += 1
                continue
            employee = db.get(Employee, row.employee_id)
            op_type = type_by_id.get(row.op_type_id)
            required_kinds = []
            if float(row.qty or 0) > 0 or float(row.hours or 0) <= 0:
                required_kinds.append("piece")
            if float(row.hours or 0) > 0:
                required_kinds.append("time")
            snapshot = {
                "source_no": row.op_no,
                "task_ref": row.ref_no,
                "operation": (op_type.name if op_type else row.op_label) or row.op_code,
                "reported_qty": float(row.qty or 0),
                "reported_hours": float(row.hours or 0),
                "unit": op_type.unit if op_type else None,
                "error_qty": float(row.error_qty or 0),
            }
            for case_kind in required_kinds:
                key = ("operation", row.id, case_kind)
                if key in existing:
                    skipped_existing += 1
                    continue
                new_cases.append(_make_case(
                    reference_type="operation", reference_id=row.id, kind=case_kind, employee_id=row.employee_id,
                    emp_no=row.emp_no, emp_name=row.emp_name, supplier_id=row.supplier_id,
                    biz_line=employee.biz_line if employee else None,
                    warehouse_code=row.warehouse_code, client_name=row.client, work_date=row.work_date,
                    source_system=row.source_system or row.source, source_event_id=row.external_ref or row.op_no,
                    source_snapshot=snapshot, created_by=user.id,
                    client_status=_source_client_status(db, "operation", row, resolver),
                    work_package_id=row.work_package_id, work_assignment_id=row.work_assignment_id,
                ))
                existing.add(key)

    db.add_all(new_cases)
    db.commit()
    created = len(new_cases)
    return {"created": created, "skipped_existing": skipped_existing, "skipped_unmatched": skipped_unmatched}


@router.get("/{case_id}")
def get_verification_case(case_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _case_dict(_get_case(db, case_id, user), user, db)


@router.post("/{case_id}/reopen", status_code=201)
def reopen_verification_case(case_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    previous = _get_case(db, case_id, user)
    if user.role not in EMPLOYER_ROLES:
        if user.role != "sup" or not user.bound_supplier_id or previous.supplier_id != user.bound_supplier_id:
            raise HTTPException(403, "Only the employer or responsible subcontractor can create a revision")
    if previous.status != "closed":
        raise HTTPException(409, "Only a closed case can be revised")

    if previous.reference_type == "timesheet":
        source = db.get(Timesheet, previous.reference_id)
        if source is None:
            raise HTTPException(409, "Source timesheet no longer exists")
        if previous.kind == "time":
            snapshot = {
                "source_no": source.ts_no, "reported_start_time": source.start_time,
                "reported_end_time": source.end_time, "reported_hours": float(source.hours or 0),
                "break_minutes": int(source.break_minutes or 0),
            }
        else:
            snapshot = {"source_no": source.ts_no, "reported_qty": float(source.pieces or 0), "unit": "件"}
        employee_id, emp_no, emp_name, supplier_id, biz_line = source.employee_id, source.emp_no, source.emp_name, source.supplier_id, source.biz_line
        warehouse_code, client_name, work_date = source.warehouse_code, None, source.work_date
        source_system, source_event_id = "yb-hr-v7", source.ts_no
    else:
        source = db.get(OperationLog, previous.reference_id)
        if source is None or source.employee_id is None:
            raise HTTPException(409, "Source operation is missing an employee match")
        if source.pay_only:
            # 0.14 receipt → RECV (B2-M2): a pay-only row is never billed, so it gets no new revision either
            raise HTTPException(409, "这条作业记录只计工资、不进账单（收货 RECV），不再生成核验新版本")
        employee = db.get(Employee, source.employee_id)
        op_type = db.get(OperationType, source.op_type_id) if source.op_type_id else None
        snapshot = {
            "source_no": source.op_no, "task_ref": source.ref_no,
            "operation": (op_type.name if op_type else source.op_label) or source.op_code,
            "reported_qty": float(source.qty or 0), "reported_hours": float(source.hours or 0),
            "unit": op_type.unit if op_type else None, "error_qty": float(source.error_qty or 0),
        }
        employee_id, emp_no, emp_name, supplier_id = source.employee_id, source.emp_no, source.emp_name, source.supplier_id
        biz_line = employee.biz_line if employee else None
        warehouse_code, client_name, work_date = source.warehouse_code, source.client, source.work_date
        source_system, source_event_id = source.source_system or source.source, source.external_ref or source.op_no

    revised = _make_case(
        reference_type=previous.reference_type, reference_id=previous.reference_id, kind=previous.kind,
        employee_id=employee_id, emp_no=emp_no, emp_name=emp_name, supplier_id=supplier_id, biz_line=biz_line,
        warehouse_code=warehouse_code, client_name=client_name, work_date=work_date,
        source_system=source_system, source_event_id=source_event_id, source_snapshot=snapshot,
        created_by=user.id, revision_no=previous.revision_no + 1, supersedes_id=previous.id,
        client_status=_source_client_status(db, previous.reference_type, source, ScopeResolver(db)),
        work_package_id=source.work_package_id, work_assignment_id=source.work_assignment_id,
    )
    db.add(revised)
    db.flush()
    db.add(VerificationAction(
        case_id=revised.id, actor_user_id=user.id, actor_name=user.display_name, actor_role=user.role,
        side="employer", decision="reopen", payload={}, comment=f"Revises {previous.case_no}",
    ))
    db.commit()
    db.refresh(revised)
    return _case_dict(revised, user, db)


@router.post("/{case_id}/confirm")
def confirm_party(
    case_id: int,
    body: PartyConfirmationIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    case = _get_case(db, case_id, user)
    if case.status == "closed":
        raise HTTPException(409, "Case is closed; create a new revision after correcting the source record")
    if body.decision == "dispute" and not (body.comment or "").strip():
        raise HTTPException(422, "A dispute requires a comment")

    if user.role == "worker":
        employee = _employee_for_worker(db, user)
        if employee.id != case.employee_id:
            raise HTTPException(404, "Verification case not found")
        side = "worker"
    elif user.role == "client":
        # _get_case already applied 甲方 ∩ 仓库 and the delivery model; a case without a client side is never confirmed
        # by a client (Werk / Dienst, 0.8)
        if case.client_status == CLIENT_NOT_APPLICABLE or not ScopeResolver(db).client_sees_case(user, case):
            raise HTTPException(404, "Verification case not found")
        side = "client"
    else:
        raise HTTPException(403, "Only the worker or client can use this confirmation endpoint")

    payload = _clean_payload(case.kind, side, body.payload)
    now = datetime.utcnow()
    if side == "worker":
        case.worker_status = "disputed" if body.decision == "dispute" else "confirmed"
        case.worker_payload = payload
        case.worker_comment = (body.comment or "").strip() or None
        case.worker_user_id = user.id
        case.worker_at = now
    else:
        case.client_status = "disputed" if body.decision == "dispute" else "confirmed"
        case.client_payload = payload
        case.client_comment = (body.comment or "").strip() or None
        case.client_user_id = user.id
        case.client_at = now
    case.status = next_case_status(case.worker_status, case.client_status, case.employer_status)
    case.updated_at = now
    db.add(VerificationAction(
        case_id=case.id, actor_user_id=user.id, actor_name=user.display_name, actor_role=user.role,
        side=side, decision=body.decision, payload=payload, comment=(body.comment or "").strip() or None,
    ))
    db.commit()
    db.refresh(case)
    return _case_dict(case, user, db)


@router.post("/{case_id}/employer-decision")
def employer_decision(
    case_id: int,
    body: EmployerDecisionIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    case = _get_case(db, case_id, user)
    if case.status == "closed":
        raise HTTPException(409, "Case is already closed")
    # four-eyes (R-M1): nobody decides the employer side of their own record — the decision on a piece case pays the
    # row (services/pay_gate._ledger_confirmed), and a decision on their own hours would confirm their own time
    if user.id is not None and db.scalar(select(Employee.id).where(Employee.id == case.employee_id,
                                                                    Employee.user_id == user.id)):
        raise HTTPException(403, "这是你自己的记录，不能由你做雇主确认（四眼），请另一位负责人处理")
    if user.role not in EMPLOYER_ROLES:
        if user.role != "sup" or not user.bound_supplier_id or case.supplier_id != user.bound_supplier_id:
            raise HTTPException(403, "Only the employer or the responsible subcontractor can decide")
    no_client_side = (case.client_status == CLIENT_NOT_APPLICABLE
                      or not client_side_applies(ScopeResolver(db).case_model(case)))
    if no_client_side:
        # Werk / Dienst (0.8): no client side. The employer confirms unless the worker disputed (then resolve with a
        # reason); the worker's silence does not hold the employer's confirmation (pay = worker + employer, Y7)
        if body.decision == "confirm" and case.worker_status == "disputed":
            raise HTTPException(409, "工人对这条记录有异议：请填写理由后用「处理」结案，或先更正源记录")
    elif body.decision == "confirm" and (case.worker_status != "confirmed" or case.client_status != "confirmed"):
        raise HTTPException(409, "Worker and client confirmations are both required; use resolve with a reason to process available evidence")
    if body.decision == "resolve" and not (body.comment or "").strip():
        raise HTTPException(422, "A manual resolution requires a reason")

    payload = _clean_payload(case.kind, "employer", body.payload)
    _refuse_office_above_source(db, case, user, payload)
    now = datetime.utcnow()
    case.employer_status = "confirmed" if body.decision == "confirm" else "resolved"
    case.employer_decision = body.decision
    case.employer_payload = payload
    case.resolution_comment = (body.comment or "").strip() or None
    case.employer_user_id = user.id
    case.employer_at = now
    if no_client_side and case.client_status == "pending":
        case.client_status = CLIENT_NOT_APPLICABLE   # a case made before 0.8 for a Werk / Dienst record
    case.status = "closed"
    case.updated_at = now
    db.add(VerificationAction(
        case_id=case.id, actor_user_id=user.id, actor_name=user.display_name, actor_role=user.role,
        side="employer", decision=body.decision, payload=payload, comment=(body.comment or "").strip() or None,
    ))
    db.commit()
    db.refresh(case)
    return _case_dict(case, user, db)
