"""Returns (退货): client pre-advice (RMA) or unknown parcels (无主件), receiving by tracking
number, item inspection with grading and disposition, restock via putaway tasks.

Error-proofing: grade C/D goods can never be restocked as sellable; unknown parcels stay
unclaimed (no stock, contents hidden) until a client claims them by tracking number; items not
on the advice are recorded and reported; every inspected unit has a disposition.

Per-unit records (one ReturnUnit per piece: serial / IMEI, use state, test, grade by a configurable standard, approvals,
evidence) are in ext/return_units.py (/api/v2/return-units). The SKU + grade + quantity inspection below keeps working and
leaves one closed ReturnUnit per piece; completing a return is refused while any unit is still open. Receiving a parcel
sends the HR work event ret_receipt (work_ref ret:{return id}:receipt).
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from main import OMSOrder, OMSOrderLine, User, current_user, db_session, require_roles, utcnow
from ext.common import (as_dict, bad, charge, client_scope, get_client, get_location, new_no, raise_exception,
                        resolve_exceptions, resolve_sku, stock_in)
from ext.inbound import _first_location, suggest_putaway
from ext.models import PutawayTask, ReturnLine, ReturnOrder

router = APIRouter(prefix="/api/v2", tags=["wms returns"])

GRADES = {"A": "完好可售", "B": "需重新包装", "C": "损坏", "D": "报废"}
DISPOSITIONS = {"restock", "quarantine", "destroy", "return_to_client"}


class ReturnLineIn(BaseModel):
    sku: str = Field(min_length=1, max_length=160)
    expected_qty: int = Field(gt=0, le=100000)


class ReturnIn(BaseModel):
    rma_no: str = Field(default="", max_length=80)
    client_code: str = Field(default="", max_length=100)
    original_order_ref: str = Field(default="", max_length=160)
    tracking_no: str = Field(default="", max_length=160)
    notes: str = Field(default="", max_length=1000)
    lines: list[ReturnLineIn] = Field(default_factory=list, max_length=200)


def return_dict(db: Session, row: ReturnOrder, *, for_client: bool = False) -> dict:
    d = as_dict(row)
    if for_client and row.source == "unknown" and row.status == "unclaimed":
        return {k: d[k] for k in ("id", "rma_no", "tracking_no", "status", "received_at", "created_at")}
    d["lines"] = [as_dict(x) for x in db.scalars(select(ReturnLine).where(ReturnLine.return_id == row.id)).all()]
    return d


def _return(db: Session, user: User, return_id: str, *, lock: bool = False) -> ReturnOrder:
    stmt = select(ReturnOrder).where(ReturnOrder.id == return_id, ReturnOrder.tenant_id == user.tenant_id)
    if lock:
        stmt = stmt.with_for_update()
    row = db.scalar(stmt)
    if row is None or (user.role == "client" and row.client_code != user.client_code):
        bad(404, "Return not found")
    return row


@router.post("/returns", status_code=201)
def create_return(body: ReturnIn, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    code = client_scope(user, body.client_code)
    if not code:
        bad(422, "client_code is required")
    get_client(db, user.tenant_id, code)
    tracking = body.tracking_no.strip().upper()
    if tracking and db.scalar(select(ReturnOrder.id).where(ReturnOrder.tenant_id == user.tenant_id,
                                                          ReturnOrder.tracking_no == tracking)):
        bad(409, f"A return with tracking number {tracking} already exists")
    shipped: dict[str, int] = {}
    if body.original_order_ref:
        order = db.scalar(select(OMSOrder).where(OMSOrder.tenant_id == user.tenant_id,
                                                 OMSOrder.external_ref == body.original_order_ref))
        if order is None or order.client_code != code:
            bad(404, "Original order not found for this client")
        if order.status != "shipped":
            bad(409, "The original order was not shipped; cancel it instead")
        for line in db.scalars(select(OMSOrderLine).where(OMSOrderLine.order_id == order.id)).all():
            shipped[line.sku_id] = shipped.get(line.sku_id, 0) + line.quantity
    row = ReturnOrder(tenant_id=user.tenant_id, rma_no=body.rma_no.strip().upper() or new_no("RMA"), client_code=code,
                      original_order_ref=body.original_order_ref, tracking_no=tracking, source="advice",
                      status="expected", notes=body.notes)
    db.add(row)
    db.flush()
    for line in body.lines:
        sku = resolve_sku(db, user.tenant_id, line.sku, code)
        if shipped and line.expected_qty > shipped.get(sku.id, 0):
            bad(422, f"{sku.sku}: only {shipped.get(sku.id, 0)} were shipped on {body.original_order_ref}")
        db.add(ReturnLine(return_id=row.id, sku_id=sku.id, sku=sku.sku, expected_qty=line.expected_qty, received_qty=0))
    db.commit()
    return return_dict(db, row)


@router.get("/returns")
def list_returns(status: str = "", user: User = Depends(current_user), db: Session = Depends(db_session)):
    stmt = select(ReturnOrder).where(ReturnOrder.tenant_id == user.tenant_id)
    if user.role == "client":
        stmt = stmt.where(ReturnOrder.client_code == user.client_code)
    if status:
        stmt = stmt.where(ReturnOrder.status == status)
    return [return_dict(db, x) for x in db.scalars(stmt.order_by(ReturnOrder.created_at.desc()).limit(1000)).all()]


@router.get("/returns/unknown")
def unknown_returns(user: User = Depends(current_user), db: Session = Depends(db_session)):
    """Unclaimed parcels: clients see tracking number and date only, to recognise and claim them."""
    rows = db.scalars(select(ReturnOrder).where(ReturnOrder.tenant_id == user.tenant_id, ReturnOrder.source == "unknown",
                                                ReturnOrder.status == "unclaimed").order_by(ReturnOrder.received_at)).all()
    return [return_dict(db, x, for_client=user.role == "client") for x in rows]


class ReceiveReturnIn(BaseModel):
    code: str = Field(min_length=3, max_length=160)  # tracking number or RMA number
    carrier: str = Field(default="", max_length=60)


def _receipt_work_event(db: Session, user: User, row: ReturnOrder) -> None:
    """HR work event of the parcel receipt (contract C1: op ret_receipt, qty 1, work_ref ret:{return id}:receipt), once
    per parcel — also for an unknown parcel, whose receipt is the same work."""
    from ext.return_units import work_event
    work_event(db, user, "receipt", f"{row.id}:receipt", doc_ref=row.rma_no, client_code=row.client_code)


@router.post("/returns/receive")
def receive_return(body: ReceiveReturnIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    code = body.code.strip().upper()
    row = db.scalar(select(ReturnOrder).where(ReturnOrder.tenant_id == user.tenant_id,
        (ReturnOrder.tracking_no == code) | (ReturnOrder.rma_no == code)).with_for_update())
    if row is None:
        row = ReturnOrder(tenant_id=user.tenant_id, rma_no=new_no("UNK"), client_code="", tracking_no=code,
                          source="unknown", status="unclaimed", received_at=utcnow(), notes=body.carrier)
        db.add(row)
        db.flush()
        raise_exception(db, user.tenant_id, "unknown_return", f"Unknown return parcel {code} received; waiting for a claim",
                        dedupe_key=f"unknown-return:{row.id}", ref_type="return", ref_id=row.id, ref_no=code, severity="info")
        _receipt_work_event(db, user, row)
        db.commit()
        return {"matched": False, "return": return_dict(db, row)}
    if row.status not in {"expected"}:
        bad(409, f"Return {row.rma_no} is already {row.status}")
    from ext.hrsync import gate_return  # P0-4: receiving a return of a work-package work order is work of that package
    gate_return(db, user, row, "receive")
    row.status, row.received_at = "received", utcnow()
    _receipt_work_event(db, user, row)
    from ext.openapi import emit
    emit(db, user.tenant_id, row.client_code, "return.received", {"rma_no": row.rma_no, "tracking_no": row.tracking_no})
    db.commit()
    return {"matched": True, "return": return_dict(db, row)}


class ClaimIn(BaseModel):
    tracking_no: str = Field(min_length=3, max_length=160)
    original_order_ref: str = Field(default="", max_length=160)


@router.post("/returns/claim")
def claim_unknown(body: ClaimIn, user: User = Depends(require_roles("client", "admin")), db: Session = Depends(db_session)):
    code = client_scope(user, user.client_code if user.role == "client" else "")
    if not code:
        bad(422, "Only a client account can claim a parcel")
    row = db.scalar(select(ReturnOrder).where(ReturnOrder.tenant_id == user.tenant_id, ReturnOrder.source == "unknown",
                    ReturnOrder.status == "unclaimed", ReturnOrder.tracking_no == body.tracking_no.strip().upper()).with_for_update())
    if row is None:
        bad(404, "No unclaimed parcel with this tracking number")
    row.client_code, row.status, row.original_order_ref = code, "received", body.original_order_ref
    resolve_exceptions(db, user.tenant_id, "return", row.id, f"claimed by {code}", user.id)
    charge(db, user.tenant_id, code, "return_unknown", 1, dedupe_key=f"return-unknown:{row.id}", ref_type="return",
           ref_id=row.id, ref_no=row.rma_no, actor_id=user.id)
    db.commit()
    return return_dict(db, row)


class InspectIn(BaseModel):
    sku: str = Field(min_length=1, max_length=160)
    quantity: int = Field(gt=0, le=10000)
    grade: str
    disposition: str
    photos: str = Field(default="", max_length=4000)
    location_code: str = Field(default="", max_length=80)

    @field_validator("grade")
    @classmethod
    def _grade(cls, v):
        if v not in GRADES:
            raise ValueError("grade must be A, B, C or D")
        return v

    @field_validator("disposition")
    @classmethod
    def _disp(cls, v):
        if v not in DISPOSITIONS:
            raise ValueError("disposition must be restock, quarantine, destroy or return_to_client")
        return v


@router.post("/returns/{return_id}/inspect")
def inspect_return(return_id: str, body: InspectIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    row = _return(db, user, return_id, lock=True)
    if row.status not in {"received", "inspected"}:
        bad(409, "Receive (or have the client claim) the parcel before inspecting it")
    from ext.hrsync import gate_return  # P0-4: a return of a work-package work order needs a qualified worker
    gate_return(db, user, row, "inspect")
    if body.disposition == "restock" and body.grade in {"C", "D"}:
        bad(409, f"Grade {body.grade} ({GRADES[body.grade]}) cannot be restocked as sellable stock")
    sku = resolve_sku(db, user.tenant_id, body.sku, row.client_code)
    if sku.client_code != row.client_code:
        bad(403, f"{sku.sku} does not belong to client {row.client_code}")
    line = db.scalar(select(ReturnLine).where(ReturnLine.return_id == row.id, ReturnLine.sku_id == sku.id,
                                              ReturnLine.grade.in_(["", body.grade])))
    if line is None:
        line = ReturnLine(return_id=row.id, sku_id=sku.id, sku=sku.sku, expected_qty=0, received_qty=0)
        db.add(line)
    line.received_qty += body.quantity
    line.grade, line.disposition, line.inspected_by = body.grade, body.disposition, user.id
    if body.photos:
        line.photos = (line.photos + "\n" if line.photos else "") + body.photos
    lot = f"{row.rma_no}-{body.grade}"
    task = None
    if body.disposition == "restock":
        loc = get_location(db, user.tenant_id, body.location_code, {"returns"}) if body.location_code \
            else _first_location(db, user.tenant_id, "returns")
        stock_in(db, user, sku, loc, body.quantity, lot_code=lot, action="return", doc_ref=row.rma_no,
                 notes=f"grade {body.grade}")
        target = suggest_putaway(db, user.tenant_id, sku, body.quantity)
        task = PutawayTask(tenant_id=user.tenant_id, source_type="return", source_id=row.id, source_no=row.rma_no,
                           sku_id=sku.id, lot_code=lot, quantity=body.quantity, from_location_id=loc.id,
                           suggested_location_id=target.id if target else None)
        db.add(task)
    elif body.disposition in {"quarantine", "return_to_client"}:
        loc = _first_location(db, user.tenant_id, "quarantine")
        stock_in(db, user, sku, loc, body.quantity, lot_code=lot, action="return", doc_ref=row.rma_no,
                 status="hold" if body.grade in {"A", "B"} else "damaged",
                 hold_reason="return to client" if body.disposition == "return_to_client" else f"return grade {body.grade}")
    else:
        charge(db, user.tenant_id, row.client_code, "destroy_unit", body.quantity,
               dedupe_key=f"return-destroy:{row.id}:{sku.id}:{line.received_qty}", ref_type="return", ref_id=row.id,
               ref_no=row.rma_no, actor_id=user.id)
    # traceability (专项方案 W1): one closed ReturnUnit per inspected piece (no serial); the per-unit flow is /return-units
    from ext.return_units import record_legacy_units
    booked = body.disposition in {"restock", "quarantine", "return_to_client"}
    record_legacy_units(db, user, row, sku, body.quantity, body.grade, body.disposition,
                        stock_state=("available" if body.disposition == "restock" else "hold" if body.grade in {"A", "B"} else "damaged")
                        if booked else "out", location_id=loc.id if booked else None, lot_code=lot if booked else "",
                        putaway_task_id=task.id if task else None)
    row.status = "inspected"
    db.commit()
    return {"return": return_dict(db, row), "putaway_task_id": task.id if task else None}


@router.post("/returns/{return_id}/complete")
def complete_return(return_id: str, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    row = _return(db, user, return_id, lock=True)
    from ext.return_units import STATUS_LABELS, open_units, units_charged_per_step, units_summary_for
    pending = open_units(db, row.id)
    if pending:  # per-unit records (专项方案 W1): every unit released, cancelled or handed to the repair queue first
        listed = "、".join(f"{u.unit_no}（{STATUS_LABELS.get(u.status, u.status)}）" for u in pending[:10])
        bad(409, f"退货单 {row.rma_no} 还有 {len(pending)} 件没处理完，不能完成：{listed}"
                 + ("……" if len(pending) > 10 else "") + "。等客户审批的请催客户；锂电隔离的由持证的人处理")
    if row.status != "inspected":
        bad(409, "Inspect the items before completing the return")
    from ext.hrsync import gate_return  # P0-4 (see inspect_return)
    gate_return(db, user, row, "complete")
    lines = db.scalars(select(ReturnLine).where(ReturnLine.return_id == row.id)).all()
    expected: dict[str, int] = {}
    received: dict[str, int] = {}
    for line in lines:
        expected[line.sku] = expected.get(line.sku, 0) + line.expected_qty
        received[line.sku] = received.get(line.sku, 0) + line.received_qty
    diffs = [f"{sku}: {received.get(sku, 0)}/{qty}" for sku, qty in expected.items() if qty and received.get(sku, 0) != qty]
    diffs += [f"{sku}: {qty} not advised" for sku, qty in received.items() if not expected.get(sku)] if any(expected.values()) else []
    if diffs:
        raise_exception(db, user.tenant_id, "return_difference", f"{row.rma_no}: " + "; ".join(diffs),
                        dedupe_key=f"return-diff:{row.id}", ref_type="return", ref_id=row.id, ref_no=row.rma_no,
                        client_code=row.client_code, needs_client=True)
    # a client priced per step (return_inspect …) pays those per unit; return_unit is only for units not charged that way,
    # so no unit pays both (专项方案 W7: price either return_unit or the per-step codes)
    per_step = units_charged_per_step(db, user.tenant_id, row.id)
    billable = max(0, sum(received.values()) - per_step)
    billing_note = f"已按件收初检费的 {per_step} 件不再收退货处理费（return_unit）" if per_step else ""
    charge(db, user.tenant_id, row.client_code, "return_unit", billable, dedupe_key=f"return-unit:{row.id}",
           ref_type="return", ref_id=row.id, ref_no=row.rma_no, actor_id=user.id, note=billing_note)
    row.status, row.completed_at = "completed", utcnow()
    from ext.openapi import emit
    emit(db, user.tenant_id, row.client_code, "return.completed", {"rma_no": row.rma_no, "differences": diffs,
         "lines": [as_dict(x, "sku", "expected_qty", "received_qty", "grade", "disposition") for x in
                   db.scalars(select(ReturnLine).where(ReturnLine.return_id == row.id)).all()],
         "units": units_summary_for(db, row.id)})
    db.commit()
    return {**return_dict(db, row), "differences": diffs, **({"billing_note": billing_note} if billing_note else {})}


@router.get("/returns/{return_id}")
def get_return(return_id: str, user: User = Depends(current_user), db: Session = Depends(db_session)):
    row = _return(db, user, return_id)
    return return_dict(db, row)
