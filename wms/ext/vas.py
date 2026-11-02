"""Value-added services (增值服务): relabel (换标), kitting (组套), de-kitting (拆套), photos,
inspection, repack. Stock-changing services move real stock FEFO from storage/pick bins and
book the result into a target bin; availability is checked again at completion."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from main import SKU, User, current_user, db_session, require_roles, utcnow
from ext.common import (as_dict, available_lots, bad, charge, client_scope, get_client, get_location, ledger, new_no,
                        resolve_sku, stock_in, stock_out_lot)
from ext.models import KitComponent, VasOrder

router = APIRouter(prefix="/api/v2", tags=["wms value-added services"])

SERVICES = {"relabel": "vas_relabel", "kitting": "vas_kitting", "dekitting": "vas_dekitting", "photo": "vas_photo",
            "inspection": "vas_inspection", "repack": "vas_repack"}
STOCK_SERVICES = {"relabel", "kitting", "dekitting"}


class VasIn(BaseModel):
    client_code: str = Field(default="", max_length=100)
    service_type: str
    sku: str = Field(min_length=1, max_length=160)
    target_sku: str = Field(default="", max_length=160)
    quantity: int = Field(gt=0, le=100000)
    instructions: str = Field(default="", max_length=4000)

    @field_validator("service_type")
    @classmethod
    def _svc(cls, v):
        if v not in SERVICES:
            raise ValueError(f"service_type must be one of {', '.join(SERVICES)}")
        return v


def _components(db: Session, kit: SKU) -> list[tuple[SKU, int]]:
    rows = db.scalars(select(KitComponent).where(KitComponent.kit_sku_id == kit.id)).all()
    if not rows:
        bad(422, f"{kit.sku} has no kit components defined")
    return [(db.get(SKU, r.component_sku_id), r.quantity) for r in rows]


def _sellable(db: Session, tenant_id: str, sku: SKU) -> int:
    return sum(x.quantity - x.reserved_qty for x in available_lots(db, tenant_id, sku.id, zones={"storage", "pick"}))


def _needs(db: Session, row: VasOrder, qty: int) -> list[tuple[SKU, int]]:
    sku = db.get(SKU, row.sku_id)
    if row.service_type == "kitting":
        return [(c, n * qty) for c, n in _components(db, sku)]
    return [(sku, qty)]


def vas_dict(db: Session, row: VasOrder) -> dict:
    d = as_dict(row)
    d["sku"] = db.get(SKU, row.sku_id).sku
    d["target_sku"] = db.get(SKU, row.target_sku_id).sku if row.target_sku_id else None
    return d


@router.post("/vas", status_code=201)
def create_vas(body: VasIn, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    code = client_scope(user, body.client_code)
    if not code:
        bad(422, "client_code is required")
    get_client(db, user.tenant_id, code)
    sku = resolve_sku(db, user.tenant_id, body.sku, code)
    if sku.client_code != code:
        bad(403, "SKU belongs to another client")
    target = None
    if body.service_type == "relabel":
        if not body.target_sku:
            bad(422, "Relabel needs the target SKU (new label)")
        target = resolve_sku(db, user.tenant_id, body.target_sku, code)
        if target.id == sku.id or target.client_code != code:
            bad(422, "Target SKU must be another SKU of the same client")
    if body.service_type in {"kitting", "dekitting"} and not sku.is_kit:
        bad(422, f"{sku.sku} is not defined as a kit")
    row = VasOrder(tenant_id=user.tenant_id, vas_no=new_no("VAS"), client_code=code, service_type=body.service_type,
                   sku_id=sku.id, target_sku_id=target.id if target else None, quantity=body.quantity,
                   instructions=body.instructions, created_by=user.id)
    db.add(row)
    db.flush()
    shortages = [f"{s.sku} {_sellable(db, user.tenant_id, s)}/{n}" for s, n in _needs(db, row, body.quantity)
                 if body.service_type in STOCK_SERVICES and _sellable(db, user.tenant_id, s) < n]
    db.commit()
    return {**vas_dict(db, row), "stock_warnings": shortages}


@router.get("/vas")
def list_vas(status: str = "", user: User = Depends(current_user), db: Session = Depends(db_session)):
    stmt = select(VasOrder).where(VasOrder.tenant_id == user.tenant_id)
    if user.role == "client":
        stmt = stmt.where(VasOrder.client_code == user.client_code)
    if status:
        stmt = stmt.where(VasOrder.status == status)
    return [vas_dict(db, x) for x in db.scalars(stmt.order_by(VasOrder.created_at.desc()).limit(1000)).all()]


def _vas(db: Session, user: User, vas_id: str) -> VasOrder:
    row = db.scalar(select(VasOrder).where(VasOrder.id == vas_id, VasOrder.tenant_id == user.tenant_id).with_for_update())
    if row is None or (user.role == "client" and row.client_code != user.client_code):
        bad(404, "VAS order not found")
    return row


@router.post("/vas/{vas_id}/start")
def start_vas(vas_id: str, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    row = _vas(db, user, vas_id)
    if row.status != "requested":
        bad(409, f"VAS order is {row.status}")
    from ext.hrsync import gate_vas  # P0-4: a VAS order of a work-package work order needs a qualified worker
    gate_vas(db, user, row, "start")
    row.status = "in_progress"
    db.commit()
    return vas_dict(db, row)


@router.post("/vas/{vas_id}/cancel")
def cancel_vas(vas_id: str, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    row = _vas(db, user, vas_id)
    if row.status not in {"requested", "in_progress"} or row.done_qty:
        bad(409, "Work has already been booked on this VAS order")
    row.status = "cancelled"
    db.commit()
    return vas_dict(db, row)


class VasCompleteIn(BaseModel):
    done_qty: int = Field(gt=0, le=100000)
    location_code: str = Field(min_length=1, max_length=80)  # bin where the result is stored
    verify_codes: list[str] = Field(default_factory=list, max_length=200)  # relabel: sample scans of applied labels


RELABEL_SAMPLE = 3


def verify_relabel(db: Session, user: User, row: VasOrder, body: VasCompleteIn) -> None:
    """Relabel error-proofing: new labels must have been printed for this order, and a sample of the
    applied labels must scan as the target SKU (never as the old one)."""
    from ext.models import LabelPrintJob
    if not db.scalar(select(LabelPrintJob.id).where(LabelPrintJob.tenant_id == user.tenant_id, LabelPrintJob.ref_type == "vas",
                                                    LabelPrintJob.ref_id == row.id).limit(1)):
        bad(409, "Print the new labels for this relabel order first (换标标签未打印)")
    need = min(body.done_qty, RELABEL_SAMPLE)
    if len(body.verify_codes) < need:
        bad(409, f"Scan {need} relabelled unit(s) to verify the new label before completing (抽检扫码)")
    target, source = db.get(SKU, row.target_sku_id), db.get(SKU, row.sku_id)
    for code in body.verify_codes:
        try:
            found = resolve_sku(db, user.tenant_id, code, row.client_code)
        except Exception:  # noqa: BLE001 - report as a failed verification
            found = None
        if found is None or found.id != target.id:
            what = "the OLD label" if found is not None and found.id == source.id else (found.sku if found else "nothing")
            bad(409, f"Verification failed: {code} scans as {what}, expected {target.sku}. Check the labels")


@router.post("/vas/{vas_id}/complete")
def complete_vas(vas_id: str, body: VasCompleteIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    row = _vas(db, user, vas_id)
    if row.status != "in_progress":
        bad(409, "Start the VAS order first")
    if row.done_qty + body.done_qty > row.quantity:
        bad(409, f"Only {row.quantity - row.done_qty} remain on this VAS order")
    from ext.hrsync import gate_vas  # P0-4 (see start_vas): checked before any stock or work is booked
    gate_vas(db, user, row, "complete")
    sku = db.get(SKU, row.sku_id)
    if row.service_type == "relabel":
        verify_relabel(db, user, row, body)
    if row.service_type in STOCK_SERVICES:
        target_loc = get_location(db, user.tenant_id, body.location_code, {"storage", "pick"})
        for need_sku, need_qty in _needs(db, row, body.done_qty):
            lots = available_lots(db, user.tenant_id, need_sku.id, zones={"storage", "pick"}, lock=True)
            if sum(x.quantity - x.reserved_qty for x in lots) < need_qty:
                bad(409, f"Not enough sellable {need_sku.sku} for this VAS step ({need_qty} needed)")
            left = need_qty
            for lot in lots:
                take = min(left, lot.quantity - lot.reserved_qty)
                if take <= 0:
                    continue
                stock_out_lot(db, user, need_sku, lot, take, action=f"vas_{row.service_type}_out", doc_ref=row.vas_no, to_hr=False)
                left -= take
                if not left:
                    break
        produced: list[tuple[SKU, int]]
        if row.service_type == "relabel":
            produced = [(db.get(SKU, row.target_sku_id), body.done_qty)]
        elif row.service_type == "kitting":
            produced = [(sku, body.done_qty)]
        else:
            produced = [(c, n * body.done_qty) for c, n in _components(db, sku)]
        for out_sku, qty in produced:
            stock_in(db, user, out_sku, target_loc, qty, lot_code=row.vas_no, action=f"vas_{row.service_type}_in",
                     doc_ref=row.vas_no, to_hr=False)
    # the unit of work for HR (piece rates): one event per completion step with the real quantity — relabelled units,
    # kits built / taken apart, units photographed / inspected / repacked. The stock legs above stay in the inventory
    # ledger only (they used to be sent too, so relabel counted twice: 6.2 #11). ref = the shared work_ref.
    # The work event carries no SKU: it is not a stock movement, and with the SKU the per-SKU stock ledger
    # (/reports/ledger) showed e.g. vas_relabel_out -5 and vas_relabel +5 as if the stock had come back. HR's record
    # never carried the SKU (main.flush_outbox_once sends op / qty / work_ref only), so the push is unchanged.
    ledger(db, user, f"vas_{row.service_type}", None, body.done_qty, doc_ref=row.vas_no, client_code=row.client_code,
           ref=f"ext:vas:{row.id}:{row.done_qty + body.done_qty}")
    row.done_qty += body.done_qty
    charge(db, user.tenant_id, row.client_code, SERVICES[row.service_type], body.done_qty,
           dedupe_key=f"vas:{row.id}:{row.done_qty}", ref_type="vas", ref_id=row.id, ref_no=row.vas_no, actor_id=user.id)
    if row.done_qty == row.quantity:
        row.status, row.completed_at = "completed", utcnow()
    db.commit()
    return vas_dict(db, row)
