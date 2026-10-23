from __future__ import annotations

from datetime import datetime
import secrets
from typing import Any, Optional
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.models.wms import WMSDocument, WMSInventory, WMSEvent, WMSDock, WMSVehicle
from backend.services.access import effective_warehouse_codes, require_permission

router = APIRouter(prefix="/api/v1/wms", tags=["wms"])
WMS_ROLES = {"admin", "mgr", "wh", "operations_director", "regional_manager", "warehouse_manager", "team_leader"}
WRITE_ROLES = {"admin", "mgr", "wh", "operations_director", "regional_manager", "warehouse_manager", "team_leader"}
BUSINESS_TYPES = {"drop_ship", "fba", "temu", "tiktok", "shein", "fast_transfer", "general"}
DOC_TYPES = {"inbound", "outbound", "return", "count", "transfer", "fast_transfer"}
DOC_STATUSES = {"planned", "in_progress", "exception", "completed", "cancelled"}


class DocumentLine(BaseModel):
    sku: str = Field(min_length=1, max_length=120)
    quantity: float = Field(gt=0, le=10000000)
    fnsku: Optional[str] = None
    lot_no: Optional[str] = None
    bin_code: Optional[str] = None


class DocumentIn(BaseModel):
    doc_type: str
    business_type: str
    warehouse_code: str
    owner_code: Optional[str] = None
    source_channel: Optional[str] = None
    external_ref: Optional[str] = None
    lines: list[DocumentLine] = Field(default_factory=list)
    notes: Optional[str] = None


class TransitionIn(BaseModel):
    status: str
    note: Optional[str] = None


class ScanIn(BaseModel):
    action: str
    sku: Optional[str] = None
    quantity: float = Field(default=1, gt=0, le=10000000)
    lot_no: Optional[str] = None
    fnsku: Optional[str] = None
    from_bin: Optional[str] = None
    to_bin: Optional[str] = None
    event_key: Optional[str] = Field(default=None, max_length=100)
    expected_quantity: Optional[float] = None
    note: Optional[str] = None
    disposition: Optional[str] = None


class InventoryAdjustmentIn(BaseModel):
    warehouse_code: str
    sku: str = Field(min_length=1, max_length=120)
    owner_code: Optional[str] = None
    lot_no: Optional[str] = None
    bin_code: Optional[str] = None
    quantity_delta: float
    reason: str = Field(min_length=5, max_length=500)
    event_key: Optional[str] = Field(default=None, max_length=100)


class VehicleIn(BaseModel):
    warehouse_code: str
    plate_no: str
    carrier: Optional[str] = None
    driver_name: Optional[str] = None
    phone: Optional[str] = None
    appointment_ref: Optional[str] = None
    direction: str = "inbound"
    notes: Optional[str] = None


class DockIn(BaseModel):
    warehouse_code: str
    dock_code: str
    dock_type: str = "both"


class LabelIn(BaseModel):
    warehouse_code: str
    label_type: str = "carton"
    code: str = Field(min_length=1, max_length=120)
    title: Optional[str] = None
    sku: Optional[str] = None
    fnsku: Optional[str] = None
    quantity: Optional[float] = None
    owner_code: Optional[str] = None


def _actor(user: User) -> str:
    return user.display_name or user.username


def _require(user: User, write: bool = False) -> None:
    if user.role not in (WRITE_ROLES if write else WMS_ROLES):
        raise HTTPException(403, "无权访问仓储作业模块")
    require_permission(user, "wms.write" if write else "wms.read")


def _warehouse(db: Session, user: User, code: str) -> Warehouse:
    _require(user)
    code = code.strip().upper()
    wh = db.scalar(select(Warehouse).where(Warehouse.code == code, Warehouse.status == "active"))
    if not wh:
        raise HTTPException(404, "仓库不存在或未启用")
    allowed = effective_warehouse_codes(db, user)
    if allowed is not None and code not in {x.upper() for x in allowed}:
        raise HTTPException(404, "仓库不存在或无访问权限")
    if user.bound_warehouse and code != user.bound_warehouse.upper():
        raise HTTPException(404, "仓库不存在或无访问权限")
    if user.bound_biz_line and wh.biz_line != user.bound_biz_line:
        raise HTTPException(404, "仓库不存在或无访问权限")
    if user.bound_zone and wh.zone != user.bound_zone:
        raise HTTPException(404, "仓库不存在或无访问权限")
    return wh


def _doc_out(doc: WMSDocument) -> dict:
    return {k: getattr(doc, k) for k in ("id","doc_no","doc_type","business_type","warehouse_code","owner_code","source_channel","external_ref","status","lines","notes","created_by","created_at","updated_at")}


@router.get("/meta")
def meta(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require(user)
    codes = effective_warehouse_codes(db, user)
    stmt = select(Warehouse).where(Warehouse.status == "active")
    if codes is not None:
        stmt = stmt.where(Warehouse.code.in_(codes) if codes else Warehouse.id == -1)
    if user.bound_warehouse:
        stmt = stmt.where(Warehouse.code == user.bound_warehouse.upper())
    if user.bound_biz_line:
        stmt = stmt.where(Warehouse.biz_line == user.bound_biz_line)
    return {"warehouses": [{"code": x.code, "name": x.name, "zone": x.zone} for x in db.scalars(stmt).all()],
            "business_types": sorted(BUSINESS_TYPES), "document_types": sorted(DOC_TYPES)}


@router.get("/summary")
def summary(warehouse_code: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _warehouse(db, user, warehouse_code)
    return {
        "documents_open": db.scalar(select(func.count()).select_from(WMSDocument).where(WMSDocument.warehouse_code == warehouse_code.upper(), WMSDocument.status.in_(["planned","in_progress","exception"]))) or 0,
        "exceptions": db.scalar(select(func.count()).select_from(WMSEvent).where(WMSEvent.warehouse_code == warehouse_code.upper(), WMSEvent.event_type == "discrepancy")) or 0,
        "sku_count": db.scalar(select(func.count(func.distinct(WMSInventory.sku))).where(WMSInventory.warehouse_code == warehouse_code.upper(), WMSInventory.quantity > 0)) or 0,
        "vehicle_waiting": db.scalar(select(func.count()).select_from(WMSVehicle).where(WMSVehicle.warehouse_code == warehouse_code.upper(), WMSVehicle.status.in_(["reported","waiting","at_dock"]))) or 0,
    }


@router.get("/documents")
def list_documents(warehouse_code: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _warehouse(db, user, warehouse_code)
    rows = db.scalars(select(WMSDocument).where(WMSDocument.warehouse_code == warehouse_code.upper()).order_by(WMSDocument.created_at.desc()).limit(300)).all()
    return [_doc_out(x) for x in rows]


@router.post("/documents", status_code=201)
def create_document(body: DocumentIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require(user, True)
    wh = _warehouse(db, user, body.warehouse_code)
    if body.doc_type not in DOC_TYPES or body.business_type not in BUSINESS_TYPES:
        raise HTTPException(422, "业务类型或单据类型无效")
    if not body.lines and body.doc_type != "count":
        raise HTTPException(422, "至少添加一个商品行")
    doc = WMSDocument(doc_no=f"W{datetime.utcnow():%y%m%d%H%M%S}{secrets.token_hex(3).upper()}",
                      doc_type=body.doc_type, business_type=body.business_type, warehouse_code=wh.code,
                      owner_code=body.owner_code, source_channel=body.source_channel, external_ref=body.external_ref,
                      lines=[line.model_dump() for line in body.lines], notes=body.notes, created_by=_actor(user))
    db.add(doc)
    try:
        db.flush()
        db.add(WMSEvent(warehouse_code=wh.code, document_id=doc.id, event_type="document_created",
                        reference=doc.doc_no, details={"doc_type": doc.doc_type, "business_type": doc.business_type},
                        actor=_actor(user)))
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "单号冲突，请重试")
    db.refresh(doc)
    return _doc_out(doc)


@router.post("/documents/{doc_id}/transition")
def transition(doc_id: int, body: TransitionIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require(user, True)
    doc = db.get(WMSDocument, doc_id)
    if not doc:
        raise HTTPException(404, "单据不存在")
    _warehouse(db, user, doc.warehouse_code)
    transitions = {"planned": {"in_progress","cancelled"}, "in_progress": {"exception","completed","cancelled"}, "exception": {"in_progress","completed"}}
    if body.status not in transitions.get(doc.status, set()):
        raise HTTPException(409, f"不允许从 {doc.status} 流转到 {body.status}")
    previous = doc.status
    doc.status = body.status
    db.add(WMSEvent(warehouse_code=doc.warehouse_code, document_id=doc.id,
                    event_type="status_changed", reference=doc.doc_no,
                    details={"from": previous, "to": body.status, "note": body.note},
                    actor=_actor(user)))
    db.commit()
    db.refresh(doc)
    return _doc_out(doc)


@router.post("/documents/{doc_id}/scan", status_code=201)
def scan(doc_id: int, body: ScanIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require(user, True)
    doc = db.get(WMSDocument, doc_id)
    if not doc:
        raise HTTPException(404, "单据不存在")
    _warehouse(db, user, doc.warehouse_code)
    if doc.status not in {"planned","in_progress","exception"}:
        raise HTTPException(409, "单据已结束，不能继续扫码")
    action = body.action.lower()
    if action not in {"receive","putaway","pick","pack","ship","inspect","count","label","transfer"}:
        raise HTTPException(422, "扫码动作无效")
    if body.event_key:
        old = db.scalar(select(WMSEvent).where(WMSEvent.event_key == body.event_key))
        if old:
            return {"ok": True, "duplicate": True, "event_id": old.id}
    if action in {"receive","putaway","pick","transfer","inspect"} and not body.sku:
        raise HTTPException(422, "此扫码动作需要 SKU")
    if body.sku and action in {"receive","putaway","pick","transfer","inspect"} and doc.lines:
        line_skus = {str(line.get("sku", "")).strip().casefold() for line in doc.lines if line.get("sku")}
        if line_skus and body.sku.strip().casefold() not in line_skus:
            raise HTTPException(409, "扫描 SKU 不在当前单据明细中")
    if body.sku and action in {"receive","putaway","pick","transfer","inspect"}:
        inv = db.scalar(select(WMSInventory).where(
            WMSInventory.warehouse_code == doc.warehouse_code,
            WMSInventory.owner_code == doc.owner_code, WMSInventory.sku == body.sku,
            WMSInventory.lot_no == body.lot_no, WMSInventory.bin_code == (body.to_bin if action == "receive" else body.from_bin),
        ).with_for_update())
        if action == "receive":
            if inv: inv.quantity += body.quantity
            else:
                inv = WMSInventory(warehouse_code=doc.warehouse_code, owner_code=doc.owner_code, sku=body.sku,
                                   lot_no=body.lot_no, fnsku=body.fnsku, bin_code=body.to_bin, quantity=body.quantity)
                db.add(inv)
        elif action == "pick":
            if not inv or inv.quantity - inv.reserved < body.quantity:
                raise HTTPException(409, "可用库存不足，已阻止负库存出库")
            inv.quantity -= body.quantity
        elif action == "putaway":
            if not inv or inv.quantity - inv.reserved < body.quantity:
                raise HTTPException(409, "来源库位库存不足")
            inv.quantity -= body.quantity
            target = db.scalar(select(WMSInventory).where(
                WMSInventory.warehouse_code == doc.warehouse_code, WMSInventory.owner_code == doc.owner_code,
                WMSInventory.sku == body.sku, WMSInventory.lot_no == body.lot_no, WMSInventory.bin_code == body.to_bin,
            ).with_for_update())
            if target: target.quantity += body.quantity
            else: db.add(WMSInventory(warehouse_code=doc.warehouse_code, owner_code=doc.owner_code, sku=body.sku,
                                      lot_no=body.lot_no, fnsku=body.fnsku, bin_code=body.to_bin, quantity=body.quantity))
        elif action == "inspect":
            if body.disposition not in {"restock","quarantine","damaged","dispose"}:
                raise HTTPException(422, "退货质检必须选择上架、待处理、破损或报废去向")
            if body.disposition in {"restock","quarantine"}:
                bin_code = body.to_bin or ("RETURNS-RESTOCK" if body.disposition == "restock" else "RETURNS-HOLD")
                target = db.scalar(select(WMSInventory).where(
                    WMSInventory.warehouse_code == doc.warehouse_code, WMSInventory.owner_code == doc.owner_code,
                    WMSInventory.sku == body.sku, WMSInventory.lot_no == body.lot_no, WMSInventory.bin_code == bin_code,
                ).with_for_update())
                if target: target.quantity += body.quantity
                else: db.add(WMSInventory(warehouse_code=doc.warehouse_code, owner_code=doc.owner_code, sku=body.sku,
                                          lot_no=body.lot_no, fnsku=body.fnsku, bin_code=bin_code, quantity=body.quantity))
        elif action == "transfer":
            if not inv or inv.quantity - inv.reserved < body.quantity:
                raise HTTPException(409, "来源库位库存不足")
            inv.quantity -= body.quantity
            target = db.scalar(select(WMSInventory).where(
                WMSInventory.warehouse_code == doc.warehouse_code, WMSInventory.owner_code == doc.owner_code,
                WMSInventory.sku == body.sku, WMSInventory.lot_no == body.lot_no, WMSInventory.bin_code == body.to_bin,
            ).with_for_update())
            if target: target.quantity += body.quantity
            else: db.add(WMSInventory(warehouse_code=doc.warehouse_code, owner_code=doc.owner_code, sku=body.sku,
                                      lot_no=body.lot_no, fnsku=body.fnsku, bin_code=body.to_bin, quantity=body.quantity))
    discrepancy = body.expected_quantity is not None and body.expected_quantity != body.quantity
    if action == "inspect" and body.disposition not in {"restock","quarantine","damaged","dispose"}:
        raise HTTPException(422, "退货质检必须选择货物去向")
    db.add(WMSEvent(warehouse_code=doc.warehouse_code, document_id=doc.id, event_key=body.event_key,
                    event_type="discrepancy" if discrepancy else action, sku=body.sku, quantity=body.quantity,
                    from_bin=body.from_bin, to_bin=body.to_bin, reference=doc.doc_no,
                    details={"expected_quantity": body.expected_quantity, "lot_no": body.lot_no, "fnsku": body.fnsku, "note": body.note, "disposition": body.disposition, "action": action},
                    actor=_actor(user)))
    if doc.status == "planned": doc.status = "in_progress"
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "重复扫描事件")
    return {"ok": True, "discrepancy": discrepancy}


@router.get("/inventory")
def inventory(warehouse_code: str, q: Optional[str] = None, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _warehouse(db, user, warehouse_code)
    stmt = select(WMSInventory).where(WMSInventory.warehouse_code == warehouse_code.upper(), WMSInventory.quantity != 0)
    if q:
        stmt = stmt.where(WMSInventory.sku.ilike(f"%{q}%"))
    return [{"id": x.id, "sku": x.sku, "fnsku": x.fnsku, "owner_code": x.owner_code, "lot_no": x.lot_no,
             "bin_code": x.bin_code, "quantity": x.quantity, "reserved": x.reserved, "available": x.quantity-x.reserved}
            for x in db.scalars(stmt.order_by(WMSInventory.sku).limit(1000)).all()]


@router.post("/inventory/adjust")
def adjust_inventory(body: InventoryAdjustmentIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require(user, True)
    require_permission(user, "wms.inventory.adjust")
    wh = _warehouse(db, user, body.warehouse_code)
    if not body.quantity_delta:
        raise HTTPException(422, "调整数量不能为零")
    if body.event_key:
        previous = db.scalar(select(WMSEvent).where(WMSEvent.event_key == body.event_key))
        if previous:
            return {"ok": True, "duplicate": True, "event_id": previous.id}
    inv = db.scalar(select(WMSInventory).where(
        WMSInventory.warehouse_code == wh.code, WMSInventory.owner_code == body.owner_code,
        WMSInventory.sku == body.sku, WMSInventory.lot_no == body.lot_no, WMSInventory.bin_code == body.bin_code,
    ).with_for_update())
    if body.quantity_delta < 0 and (not inv or inv.quantity + body.quantity_delta < inv.reserved):
        raise HTTPException(409, "调整后库存会低于已预占数量")
    if inv:
        inv.quantity += body.quantity_delta
    elif body.quantity_delta > 0:
        inv = WMSInventory(warehouse_code=wh.code, owner_code=body.owner_code, sku=body.sku,
                           lot_no=body.lot_no, bin_code=body.bin_code, quantity=body.quantity_delta)
        db.add(inv)
    db.add(WMSEvent(warehouse_code=wh.code, event_key=body.event_key, event_type="inventory_adjustment", sku=body.sku,
                    quantity=body.quantity_delta, to_bin=body.bin_code if body.quantity_delta > 0 else None,
                    from_bin=body.bin_code if body.quantity_delta < 0 else None,
                    details={"reason": body.reason, "lot_no": body.lot_no, "owner_code": body.owner_code}, actor=_actor(user)))
    db.commit()
    return {"ok": True, "quantity": inv.quantity if inv else 0}


@router.get("/events")
def events(warehouse_code: str, document_id: Optional[int] = None, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _warehouse(db, user, warehouse_code)
    stmt = select(WMSEvent).where(WMSEvent.warehouse_code == warehouse_code.upper())
    if document_id:
        stmt = stmt.where(WMSEvent.document_id == document_id)
    return [{"id": x.id, "document_id": x.document_id, "event_type": x.event_type, "sku": x.sku, "quantity": x.quantity,
             "from_bin": x.from_bin, "to_bin": x.to_bin, "reference": x.reference, "details": x.details,
             "actor": x.actor, "occurred_at": x.occurred_at} for x in db.scalars(stmt.order_by(WMSEvent.occurred_at.desc()).limit(500)).all()]


@router.get("/yard")
def yard(warehouse_code: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _warehouse(db, user, warehouse_code)
    docks = db.scalars(select(WMSDock).where(WMSDock.warehouse_code == warehouse_code.upper()).order_by(WMSDock.dock_code)).all()
    vehicles = db.scalars(select(WMSVehicle).where(WMSVehicle.warehouse_code == warehouse_code.upper(), WMSVehicle.status != "dispatched").order_by(WMSVehicle.reported_at)).all()
    return {"docks": [{"id": d.id, "dock_code": d.dock_code, "dock_type": d.dock_type, "status": d.status, "current_vehicle_id": d.current_vehicle_id} for d in docks],
            "vehicles": [{"id": v.id, "plate_no": v.plate_no, "carrier": v.carrier, "driver_name": v.driver_name, "phone": v.phone,
                          "appointment_ref": v.appointment_ref, "direction": v.direction, "status": v.status, "dock_id": v.dock_id,
                          "reported_at": v.reported_at} for v in vehicles]}


@router.post("/yard/docks", status_code=201)
def create_dock(body: DockIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require(user, True)
    require_permission(user, "wms.yard.manage")
    _warehouse(db, user, body.warehouse_code)
    if body.dock_type not in {"inbound","outbound","both"}: raise HTTPException(422, "月台类型无效")
    dock = WMSDock(warehouse_code=body.warehouse_code.upper(), dock_code=body.dock_code.strip().upper(), dock_type=body.dock_type)
    db.add(dock)
    try: db.commit()
    except IntegrityError: db.rollback(); raise HTTPException(409, "月台编号已存在")
    db.refresh(dock)
    return {"id": dock.id, "dock_code": dock.dock_code, "status": dock.status}


@router.post("/yard/vehicles", status_code=201)
def report_vehicle(body: VehicleIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require(user, True)
    require_permission(user, "wms.yard.manage")
    wh = _warehouse(db, user, body.warehouse_code)
    if body.direction not in {"inbound","outbound"}: raise HTTPException(422, "车辆方向无效")
    v = WMSVehicle(warehouse_code=wh.code, plate_no=body.plate_no.strip().upper(), carrier=body.carrier,
                   driver_name=body.driver_name, phone=body.phone, appointment_ref=body.appointment_ref,
                   direction=body.direction, status="reported", notes=body.notes)
    db.add(v)
    db.add(WMSEvent(warehouse_code=wh.code, event_type="vehicle_reported", reference=body.plate_no,
                    details={"direction": body.direction, "appointment_ref": body.appointment_ref}, actor=_actor(user)))
    db.commit()
    db.refresh(v)
    return {"id": v.id, "plate_no": v.plate_no, "status": v.status}


@router.post("/yard/vehicles/{vehicle_id}/assign/{dock_id}")
def assign_dock(vehicle_id: int, dock_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require(user, True)
    require_permission(user, "wms.yard.manage")
    vehicle = db.scalar(select(WMSVehicle).where(WMSVehicle.id == vehicle_id).with_for_update())
    dock = db.scalar(select(WMSDock).where(WMSDock.id == dock_id).with_for_update())
    if not vehicle or not dock or vehicle.warehouse_code != dock.warehouse_code: raise HTTPException(404, "车辆或月台不存在")
    _warehouse(db, user, vehicle.warehouse_code)
    if vehicle.status not in {"reported","waiting"}: raise HTTPException(409, "车辆当前状态不能分配月台")
    if dock.status != "available": raise HTTPException(409, "月台已被占用")
    if dock.dock_type not in {vehicle.direction, "both"}: raise HTTPException(409, "月台类型与车辆任务不匹配")
    dock.status = "occupied"
    dock.current_vehicle_id = vehicle.id
    vehicle.dock_id = dock.id
    vehicle.status = "at_dock"
    db.add(WMSEvent(warehouse_code=vehicle.warehouse_code, event_type="dock_assigned", reference=vehicle.plate_no,
                    details={"dock_code": dock.dock_code, "vehicle_id": vehicle.id}, actor=_actor(user)))
    db.commit()
    return {"ok": True, "dock_code": dock.dock_code, "vehicle_status": vehicle.status}


@router.post("/yard/vehicles/{vehicle_id}/dispatch")
def dispatch_vehicle(vehicle_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require(user, True)
    require_permission(user, "wms.yard.manage")
    vehicle = db.get(WMSVehicle, vehicle_id)
    if not vehicle: raise HTTPException(404, "车辆不存在")
    _warehouse(db, user, vehicle.warehouse_code)
    if vehicle.status not in {"reported","waiting","at_dock"}: raise HTTPException(409, "车辆状态不能调度")
    if vehicle.dock_id:
        dock = db.get(WMSDock, vehicle.dock_id)
        if dock: dock.status = "available"; dock.current_vehicle_id = None
    vehicle.status = "dispatched"; vehicle.dispatched_at = datetime.utcnow()
    db.add(WMSEvent(warehouse_code=vehicle.warehouse_code, event_type="vehicle_dispatched", reference=vehicle.plate_no,
                    details={"dock_id": vehicle.dock_id}, actor=_actor(user)))
    db.commit()
    return {"ok": True, "status": vehicle.status, "dispatched_at": vehicle.dispatched_at}


@router.post("/labels/generate")
def generate_label(body: LabelIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _warehouse(db, user, body.warehouse_code)
    require_permission(user, "wms.labels.generate")
    if body.label_type not in {"sku","carton","pallet","return","fba","shipment"}:
        raise HTTPException(422, "标签类型无效")
    def clean(value: Optional[str]) -> str:
        return (value or "").replace("^", " ").replace("~", " ").replace("\\", " ")[:80]
    lines = [
        "^XA", "^CI28", "^PW600", "^LL400",
        "^FO30,25^A0N,32,32^FD" + clean(body.title or body.label_type.upper()) + "^FS",
        "^FO30,75^A0N,26,26^FD" + clean(body.code) + "^FS",
        "^FO30,120^BCN,90,Y,N,N^FD" + clean(body.code) + "^FS",
    ]
    if body.sku: lines.append("^FO30,245^A0N,22,22^FDSKU: " + clean(body.sku) + "^FS")
    if body.fnsku: lines.append("^FO30,280^A0N,22,22^FDFNSKU: " + clean(body.fnsku) + "^FS")
    if body.quantity is not None: lines.append("^FO30,315^A0N,22,22^FDQTY: " + clean(str(body.quantity)) + "^FS")
    if body.owner_code: lines.append("^FO320,315^A0N,22,22^FDOWNER: " + clean(body.owner_code) + "^FS")
    lines.append("^XZ")
    return {"label_type": body.label_type, "code": body.code, "format": "ZPL", "zpl": "\n".join(lines)}
