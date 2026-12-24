"""Returns (退货): client pre-advice (RMA) or unknown parcels (无主件), receiving by tracking
number, item inspection with grading and disposition, restock via putaway tasks.

Error-proofing: grade C/D goods can never be restocked as sellable; unknown parcels stay
unclaimed (no stock, contents hidden) until a client claims them by tracking number; items not
on the advice are recorded and reported; every inspected unit has a disposition.

Per-unit records (one ReturnUnit per piece: serial / IMEI, use state, test, grade by a configurable standard, approvals,
evidence) are in ext/return_units.py (/api/v2/return-units). The SKU + grade + quantity inspection below («快速质检») is
only for returns outside a work package and never destroys:
  · a return of a work order with a work package is refused (409): it would skip the per-step skills (RET_GRADE), the
    required photos and the function test — those returns go through the per-unit flow;
  · destroy is refused (409): it needs the client's approver per unit (KrWG § 23 / ESPR), only in the per-unit flow;
  · the use state is required and stored on the legacy units; only a sealed unit goes back into the original SKU's sellable
    stock (UWG): restock of an opened / used / refurbished piece is booked as B-stock on hold (channel in the hold reason,
    never picked by normal outbound allocation), as in the per-unit flow;
  · 退回货主 (return_to_client) is held in quarantine and leaves per piece through the unit release with a handover
    reference (退回货主出库, POST /return-units/{id}/release), never through a release of the hold (UWG: release-hold refuses
    every returns lot that is not sealed restock stock, ext/inventory.return_lot_refusal).
It leaves one ReturnUnit per piece (closed, except 退回货主 until its release); completing a return is refused while any
unit is still open. Receiving a parcel sends the HR work event ret_receipt (work_ref ret:{return id}:receipt). Status
changes of the return are compare-and-set (UPDATE … WHERE status = expected), so two simultaneous receipts / completions
never both go through.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from main import OMSOrder, OMSOrderLine, User, current_user, db_session, require_roles, utcnow
from ext.common import (as_dict, bad, charge, client_scope, get_client, get_location, new_no, raise_exception,
                        resolve_exceptions, resolve_sku, stock_in)
from ext.inbound import _first_location, suggest_putaway
from ext.models import PutawayTask, ReturnLine, ReturnOrder, WorkOrder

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
    """work_order_id / work_package_code: the work order the return was released from (the one with a work package first);
    per_unit_only: it belongs to a work package, so the quick QC (SKU + quantity) is refused (inspect_return) and the
    screens offer the per-unit flow only."""
    d = as_dict(row)
    if for_client and row.source == "unknown" and row.status == "unclaimed":
        return {k: d[k] for k in ("id", "rma_no", "tracking_no", "status", "received_at", "created_at")}
    d["lines"] = [as_dict(x) for x in db.scalars(select(ReturnLine).where(ReturnLine.return_id == row.id)).all()]
    # one query per return (the list endpoint calls this for up to 1000 returns): the same rule as _package_order
    orders = db.scalars(select(WorkOrder).where(WorkOrder.tenant_id == row.tenant_id, WorkOrder.return_order_id == row.id)
                        .order_by(WorkOrder.received_at.desc())).all()
    pkg = next((w for w in orders if (w.work_package_code or "") != ""), None)
    wo = pkg or (orders[0] if orders else None)
    d.update(work_order_id=wo.id if wo is not None else None, work_package_code=(pkg.work_package_code or "") if pkg is not None else "",
             per_unit_only=pkg is not None)
    return d


def _set_status(db: Session, row: ReturnOrder, expected: str, new: str, **values) -> None:
    """Compare-and-set of the return's status: one row or 409 (SQLite has no row locks; on PostgreSQL the row is locked
    already). The ORM object gets the new values without a second UPDATE."""
    from sqlalchemy.orm.attributes import set_committed_value
    res = db.execute(update(ReturnOrder).where(ReturnOrder.id == row.id, ReturnOrder.status == expected)
                     .values(status=new, **values).execution_options(synchronize_session=False))
    if res.rowcount != 1:
        db.rollback()
        bad(409, f"退货单 {row.rma_no} 刚被另一个操作改过（同时提交了两次？）：请刷新后再看")
    set_committed_value(row, "status", new)
    for k, v in values.items():
        set_committed_value(row, k, v)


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
def list_returns(status: str = "", user: User = Depends(current_user), db: Session = Depends(db_session),
                 source: str = ""):
    stmt = select(ReturnOrder).where(ReturnOrder.tenant_id == user.tenant_id)
    if user.role == "client":
        stmt = stmt.where(ReturnOrder.client_code == user.client_code)
    if status:
        stmt = stmt.where(ReturnOrder.status == status)
    if source:
        stmt = stmt.where(ReturnOrder.source == source)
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
    _set_status(db, row, "expected", "received", received_at=utcnow())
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
    use_state: str = Field(default="", max_length=20)  # required (checked below): sealed / opened_unused / used / refurbished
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


def _package_order(db: Session, row: ReturnOrder) -> Optional[WorkOrder]:
    """The work order with a work package this return was released from (None: an ordinary return)."""
    from sqlalchemy import func
    return db.scalar(select(WorkOrder).where(WorkOrder.tenant_id == row.tenant_id, WorkOrder.return_order_id == row.id,
                                             func.coalesce(WorkOrder.work_package_code, "") != "").limit(1))


@router.post("/returns/{return_id}/inspect")
def inspect_return(return_id: str, body: InspectIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    """快速质检 (SKU + grade + quantity, no serials) for returns outside a work package. Destroy never here (per unit with the
    client's approver); the use state decides the channel (only sealed goes back into the original SKU's sellable stock)."""
    from ext import grading as G
    G.ensure_default(db, user.tenant_id)
    row = _return(db, user, return_id, lock=True)
    if row.status not in {"received", "inspected"}:
        bad(409, "Receive (or have the client claim) the parcel before inspecting it")
    wo = _package_order(db, row)
    if wo is not None:
        bad(409, f"这张退货单属于工作包，请用逐件处理（工作包 {wo.work_package_code}）：快速质检跳过了分级资质、必拍照片和功能测试")
    if body.disposition == "destroy":
        bad(409, "销毁要逐件走客户审批：请用「逐件处理」（每件写原因，由客户审批人批准，判定产品还是废物）")
    if body.disposition == "restock" and body.grade in {"C", "D"}:
        bad(409, f"Grade {body.grade} ({GRADES[body.grade]}) cannot be restocked as sellable stock")
    if body.use_state not in G.USE_STATES:
        bad(422, "请选使用状态（未开封 / 开封未使用 / 已使用 / 已翻新）：它决定能上哪个渠道，只有未开封的能回原 SKU 当新品卖")
    from ext.hrsync import gate_return  # P0-4: a return of a work-package work order needs a qualified worker
    gate_return(db, user, row, "inspect")
    sku = resolve_sku(db, user.tenant_id, body.sku, row.client_code)
    if sku.client_code != row.client_code:
        bad(403, f"{sku.sku} does not belong to client {row.client_code}")
    std = G.resolve(db, user.tenant_id, row.client_code, "")
    cont = G.content(std)
    disposition, warning = body.disposition, ""
    channel = G.channel_for(cont, body.use_state)
    if disposition == "restock" and not G.sold_as_new_ok(cont, body.use_state):
        # UWG: an opened / used / refurbished piece is not new goods — B-stock on hold, held apart by channel (W1a rule)
        disposition = "b_stock"
        code = (channel.get("channel") if body.use_state != "sealed" else "") or "b_stock"
        warning = (f"「{G.USE_STATES[body.use_state]}」的不能回原 SKU 当新品上架（UWG）：已按 B 品冻结在隔离位（渠道 {code}），"
                   "正常出库不会拣到；按渠道卖之前请逐件核对")
    line = db.scalar(select(ReturnLine).where(ReturnLine.return_id == row.id, ReturnLine.sku_id == sku.id,
                                              ReturnLine.grade.in_(["", body.grade])))
    if line is None:
        line = ReturnLine(return_id=row.id, sku_id=sku.id, sku=sku.sku, expected_qty=0, received_qty=0)
        db.add(line)
    line.received_qty += body.quantity
    line.grade, line.disposition, line.inspected_by = body.grade, disposition, user.id
    if body.photos:
        line.photos = (line.photos + "\n" if line.photos else "") + body.photos
    lot = f"{row.rma_no}-{body.grade}"
    task = None
    from ext.return_units import _quarantine_location, record_legacy_units
    if disposition == "restock":
        loc = get_location(db, user.tenant_id, body.location_code, {"returns"}) if body.location_code \
            else _first_location(db, user.tenant_id, "returns")
        stock_in(db, user, sku, loc, body.quantity, lot_code=lot, action="return", doc_ref=row.rma_no,
                 notes=f"grade {body.grade}")
        target = suggest_putaway(db, user.tenant_id, sku, body.quantity)
        task = PutawayTask(tenant_id=user.tenant_id, source_type="return", source_id=row.id, source_no=row.rma_no,
                           sku_id=sku.id, lot_code=lot, quantity=body.quantity, from_location_id=loc.id,
                           suggested_location_id=target.id if target else None)
        db.add(task)
        stock_state = "available"
    elif disposition == "b_stock":
        code = (channel.get("channel") if body.use_state != "sealed" else "") or "b_stock"
        lot = f"{row.rma_no}-{body.grade}-{code}"[:120]
        loc = _quarantine_location(db, user.tenant_id)
        stock_in(db, user, sku, loc, body.quantity, lot_code=lot, action="return", doc_ref=row.rma_no, status="hold",
                 hold_reason=f"B 品 / {G.USE_STATE_SHORT.get(body.use_state, 'B 品')}：渠道 {code} · {row.rma_no}"[:240])
        stock_state = "hold"
    else:
        loc = _quarantine_location(db, user.tenant_id)
        stock_state = "hold" if body.grade in {"A", "B"} else "damaged"
        stock_in(db, user, sku, loc, body.quantity, lot_code=lot, action="return", doc_ref=row.rma_no, status=stock_state,
                 hold_reason="return to client" if disposition == "return_to_client" else f"return grade {body.grade}")
    # traceability (专项方案 W1): one ReturnUnit per inspected piece (no serial), closed except 退回货主 (open until its
    # release books it out); the per-unit flow is /return-units
    units = record_legacy_units(db, user, row, sku, body.quantity, body.grade, disposition, stock_state=stock_state,
                                location_id=loc.id, lot_code=lot, putaway_task_id=task.id if task else None,
                                use_state=body.use_state, standard=std, note="请求的是上架，按 UWG 改为 B 品（冻结）" if warning else "")
    if disposition == "return_to_client":  # 退回货主出库 per piece through the unit release, never through a release of the hold
        waiting = units and units[0].disposition_status == "awaiting_approval"
        warning = (f"退回货主：{body.quantity} 件冻结在隔离位 {loc.code}（批次 {lot}）。"
                   + ("按等级标准要先等客户审批；批准后" if waiting else "")
                   + "每件在「逐件处理」里放行并填交接单号（送货单 / 运单号），系统才出库；都放行后这张退货单才能完成")
    row.status = "inspected"
    db.commit()
    return {"return": return_dict(db, row), "putaway_task_id": task.id if task else None, "booked_as": disposition,
            "warning": warning, "unit_ids": [u.id for u in units]}


@router.post("/returns/{return_id}/complete")
def complete_return(return_id: str, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    row = _return(db, user, return_id, lock=True)
    from ext.return_units import STATUS_LABELS, open_units, priced_per_return, units_charged_per_step, units_summary_for
    pending = open_units(db, row.id)
    if pending:  # per-unit records (专项方案 W1): every unit released, cancelled or handed to the repair queue first
        listed = "、".join(f"{u.unit_no}（{STATUS_LABELS.get(u.status, u.status)}）" for u in pending[:10])
        bad(409, f"退货单 {row.rma_no} 还有 {len(pending)} 件没处理完，不能完成：{listed}"
                 + ("……" if len(pending) > 10 else "") + "。等客户审批的请催客户；锂电隔离的由持证的人处理")
    if row.status != "inspected":
        bad(409, "Inspect the items before completing the return")
    from ext.hrsync import gate_return  # P0-4 (see inspect_return)
    gate_return(db, user, row, "complete")
    _set_status(db, row, "inspected", "completed", completed_at=utcnow())  # before any fee: a second completion gets 409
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
    # decided per client (专项方案 W7): with a return_unit price the core steps (inspect / grade / photo set / video) are
    # included and were not charged per unit; a unit that was charged any core step anyway (e.g. priced before the
    # return_unit price existed) is left out of return_unit, so no unit pays both
    per_return = priced_per_return(db, user.tenant_id, row.client_code)
    per_step = units_charged_per_step(db, user.tenant_id, row.id)
    billable = max(0, sum(received.values()) - per_step)
    billing_note = "；".join(x for x in (
        "退货处理费（return_unit）含初检、分级、照片组、开箱视频；锂电包装、换标、重包、清洁、销毁按件另收" if per_return and billable else "",
        f"已按步骤收过初检 / 分级等费用的 {per_step} 件不再收退货处理费（return_unit）" if per_step else "") if x)
    charge(db, user.tenant_id, row.client_code, "return_unit", billable, dedupe_key=f"return-unit:{row.id}",
           ref_type="return", ref_id=row.id, ref_no=row.rma_no, actor_id=user.id, note=billing_note)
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
