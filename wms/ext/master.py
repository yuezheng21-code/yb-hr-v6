"""Master data: clients (货主) with prepaid balance, price plans, carrier channels, product master
(dimensions, lot/expiry control, extra barcodes, kits)."""
from __future__ import annotations

import json
from typing import Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import main
from main import SKU, InventoryLot, User, WarehouseLocation, current_user, db_session, require_roles
from ext.common import FEE_CODES, as_dict, bad, client_scope, get_client, resolve_sku
from ext.models import BalanceTxn, CarrierChannel, Client, KitComponent, PriceItem, SkuBarcode

router = APIRouter(prefix="/api/v2", tags=["wms master data"])


class ClientIn(BaseModel):
    code: str = Field(min_length=1, max_length=100)
    name: str = Field(default="", max_length=200)
    currency: str = Field(default="EUR", min_length=3, max_length=3)
    credit_limit_minor: int = Field(default=0, ge=0, le=10**10)
    contact_email: str = Field(default="", max_length=160)
    notes: str = Field(default="", max_length=2000)


class ClientUpdate(BaseModel):
    name: Optional[str] = Field(default=None, max_length=200)
    status: Optional[str] = None
    credit_limit_minor: Optional[int] = Field(default=None, ge=0, le=10**10)
    contact_email: Optional[str] = Field(default=None, max_length=160)
    notes: Optional[str] = Field(default=None, max_length=2000)
    require_unload_video: Optional[bool] = None  # 开柜全过程视频

    @field_validator("status")
    @classmethod
    def _status(cls, v):
        if v is not None and v not in {"active", "frozen"}:
            raise ValueError("status must be active or frozen")
        return v


class RechargeIn(BaseModel):
    amount_minor: int = Field(ge=-10**10, le=10**10)
    reference: str = Field(min_length=2, max_length=200)

    @field_validator("amount_minor")
    @classmethod
    def _non_zero(cls, v):
        if v == 0:
            raise ValueError("amount must not be zero")
        return v


def client_dict(row: Client) -> dict:
    return {**as_dict(row), "available_minor": row.balance_minor + row.credit_limit_minor}


@router.get("/clients")
def list_clients(user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    stmt = select(Client).where(Client.tenant_id == user.tenant_id)
    if user.role == "client":
        stmt = stmt.where(Client.code == user.client_code)
    return [client_dict(x) for x in db.scalars(stmt.order_by(Client.code)).all()]


@router.post("/clients", status_code=201)
def create_client(body: ClientIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    row = Client(tenant_id=user.tenant_id, code=body.code.strip(), name=body.name.strip(), currency=body.currency.upper(),
                 credit_limit_minor=body.credit_limit_minor, contact_email=body.contact_email, notes=body.notes)
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        bad(409, "Client code already exists")
    return client_dict(row)


@router.put("/clients/{code}")
def update_client(code: str, body: ClientUpdate, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    row = get_client(db, user.tenant_id, code)
    for key, value in body.model_dump(exclude_unset=True).items():
        setattr(row, key, value)
    db.commit()
    return client_dict(row)


@router.post("/clients/{code}/recharge")
def recharge(code: str, body: RechargeIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    """Record a prepayment (positive) or a manual correction (negative, with reference)."""
    row = db.scalar(select(Client).where(Client.tenant_id == user.tenant_id, Client.code == code).with_for_update())
    if row is None:
        bad(404, "Client not found")
    row.balance_minor += body.amount_minor
    db.add(BalanceTxn(tenant_id=user.tenant_id, client_code=code, kind="recharge" if body.amount_minor > 0 else "adjust",
        amount_minor=body.amount_minor, balance_after_minor=row.balance_minor, ref=body.reference, created_by=user.id))
    db.commit()
    return client_dict(row)


@router.get("/clients/{code}/balance-txns")
def balance_txns(code: str, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    code = client_scope(user, code)
    rows = db.scalars(select(BalanceTxn).where(BalanceTxn.tenant_id == user.tenant_id, BalanceTxn.client_code == code)
                      .order_by(BalanceTxn.created_at.desc()).limit(500)).all()
    return [as_dict(x) for x in rows]


# ── Price plans ──────────────────────────────────────────────────────────────

class PriceItemIn(BaseModel):
    client_code: str = Field(default="", max_length=100)
    fee_code: str
    unit: str = Field(default="unit", max_length=20)
    price_minor: int = Field(ge=0, le=10**9)
    tiers: list[dict] = Field(default_factory=list, max_length=10)
    active: bool = True

    @field_validator("fee_code")
    @classmethod
    def _known(cls, v):
        if v not in FEE_CODES:
            raise ValueError("unknown fee_code")
        return v

    @field_validator("tiers")
    @classmethod
    def _tiers(cls, v):
        for tier in v:
            if not isinstance(tier.get("from_day"), int) or not isinstance(tier.get("price_minor"), int) \
                    or tier["from_day"] < 0 or tier["price_minor"] < 0:
                raise ValueError("tiers need integer from_day and price_minor ≥ 0")
        return sorted(v, key=lambda t: t["from_day"])


@router.get("/fee-codes")
def fee_codes(user: User = Depends(current_user)):
    return [{"code": k, "label": v} for k, v in FEE_CODES.items()]


@router.get("/price-items")
def list_price_items(user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    stmt = select(PriceItem).where(PriceItem.tenant_id == user.tenant_id)
    if user.role == "client":
        stmt = stmt.where(PriceItem.client_code.in_(["", user.client_code]))
    return [{**as_dict(x), "tiers": json.loads(x.tiers_json or "[]"), "label": FEE_CODES.get(x.fee_code, x.fee_code)}
            for x in db.scalars(stmt.order_by(PriceItem.client_code, PriceItem.fee_code)).all()]


@router.put("/price-items")
def save_price_item(body: PriceItemIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    if body.client_code:
        get_client(db, user.tenant_id, body.client_code)
    row = db.scalar(select(PriceItem).where(PriceItem.tenant_id == user.tenant_id,
        PriceItem.client_code == body.client_code, PriceItem.fee_code == body.fee_code))
    if row is None:
        row = PriceItem(tenant_id=user.tenant_id, client_code=body.client_code, fee_code=body.fee_code)
        db.add(row)
    row.unit, row.price_minor, row.active = body.unit, body.price_minor, body.active
    row.tiers_json = json.dumps(body.tiers)
    db.commit()
    return as_dict(row)


# ── Carrier channels ─────────────────────────────────────────────────────────

class ChannelIn(BaseModel):
    code: str = Field(min_length=1, max_length=60)
    name: str = Field(default="", max_length=160)
    carrier: str = Field(min_length=1, max_length=60)
    service: str = Field(default="", max_length=80)
    cutoff_time: str = Field(default="16:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    max_weight_g: int = Field(default=31500, ge=1, le=10**7)
    countries: str = Field(default="", max_length=400)
    label_mode: str = "upload"
    account_id: str = Field(default="", max_length=36)
    service_code: str = Field(default="", max_length=80)
    label_format: str = Field(default="zpl", pattern=r"^(zpl|pdf)$")
    active: bool = True

    @field_validator("label_mode")
    @classmethod
    def _mode(cls, v):
        if v not in {"upload", "generated", "api"}:
            raise ValueError("label_mode must be upload, generated or api")
        return v


@router.get("/carrier-channels")
def list_channels(user: User = Depends(current_user), db: Session = Depends(db_session)):
    return [as_dict(x) for x in db.scalars(select(CarrierChannel).where(CarrierChannel.tenant_id == user.tenant_id)
                                           .order_by(CarrierChannel.code)).all()]


@router.put("/carrier-channels")
def save_channel(body: ChannelIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    row = db.scalar(select(CarrierChannel).where(CarrierChannel.tenant_id == user.tenant_id, CarrierChannel.code == body.code))
    if row is None:
        row = CarrierChannel(tenant_id=user.tenant_id, code=body.code)
        db.add(row)
    if body.label_mode == "api":
        from ext.models import CarrierAccount
        acct = db.scalar(select(CarrierAccount).where(CarrierAccount.id == body.account_id, CarrierAccount.tenant_id == user.tenant_id))
        if acct is None:
            bad(422, "Live labels (api) need a carrier account for this channel")
    for key, value in body.model_dump().items():
        setattr(row, key, value.upper() if key == "countries" else value)
    db.commit()
    return as_dict(row)


# ── Product master ───────────────────────────────────────────────────────────

class SkuMasterIn(BaseModel):
    sku: str = Field(min_length=1, max_length=120)
    title: str = Field(default="", max_length=240)
    client_code: str = Field(default="", max_length=100)
    barcode: str = Field(default="", max_length=120)
    fnsku: str = Field(default="", max_length=120)
    weight_g: int = Field(default=0, ge=0, le=10**7)
    length_mm: int = Field(default=0, ge=0, le=10**5)
    width_mm: int = Field(default=0, ge=0, le=10**5)
    height_mm: int = Field(default=0, ge=0, le=10**5)
    lot_control: bool = False
    expiry_control: bool = False
    min_shelf_life_days: int = Field(default=0, ge=0, le=3650)
    hazmat: bool = False
    declared_value_minor: int = Field(default=0, ge=0, le=10**10)
    hs_code: str = Field(default="", max_length=20)
    origin_country: str = Field(default="", max_length=2)
    extra_barcodes: list[str] = Field(default_factory=list, max_length=20)
    kit_components: list[dict] = Field(default_factory=list, max_length=50)  # [{"sku": "...", "quantity": 2}]


def sku_dict(db: Session, sku: SKU) -> dict:
    d = {k: getattr(sku, k) for k in ("id", "sku", "title", "client_code", "barcode", "fnsku", "location", "on_hand",
         "weight_g", "length_mm", "width_mm", "height_mm", "lot_control", "expiry_control", "min_shelf_life_days",
         "is_kit", "hazmat", "declared_value_minor", "hs_code", "origin_country", "active")}
    d["volume_m3"] = round((sku.length_mm or 0) * (sku.width_mm or 0) * (sku.height_mm or 0) / 1e9, 6)
    d["extra_barcodes"] = [x.code for x in db.scalars(select(SkuBarcode).where(SkuBarcode.sku_id == sku.id)).all()]
    comps = db.scalars(select(KitComponent).where(KitComponent.kit_sku_id == sku.id)).all()
    d["kit_components"] = [{"sku": db.get(SKU, c.component_sku_id).sku, "quantity": c.quantity} for c in comps]
    reserved = sum(x.reserved_qty for x in db.scalars(select(InventoryLot).where(InventoryLot.sku_id == sku.id)).all())
    hold = sum(x.quantity for x in db.scalars(select(InventoryLot).where(InventoryLot.sku_id == sku.id,
               InventoryLot.stock_status != "available")).all())
    d.update(reserved_qty=reserved, hold_qty=hold, available_qty=max(0, sku.on_hand - reserved - hold))
    return d


@router.get("/skus")
def list_skus(q: str = "", user: User = Depends(current_user), db: Session = Depends(db_session)):
    stmt = select(SKU).where(SKU.tenant_id == user.tenant_id)
    if user.role == "client":
        stmt = stmt.where(SKU.client_code == user.client_code)
    if q:
        stmt = stmt.where(SKU.sku.ilike(f"%{q}%") | SKU.title.ilike(f"%{q}%") | SKU.barcode.ilike(f"%{q}%"))
    return [sku_dict(db, x) for x in db.scalars(stmt.order_by(SKU.sku).limit(2000)).all()]


@router.put("/skus")
def save_sku(body: SkuMasterIn, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    """Create or update a product. Clients maintain their own products; stock fields are never set here."""
    client_code = client_scope(user, body.client_code)
    if not client_code:
        bad(422, "client_code is required")
    get_client(db, user.tenant_id, client_code)
    sku = db.scalar(select(SKU).where(SKU.tenant_id == user.tenant_id, SKU.sku == body.sku))
    if sku is None:
        sku = SKU(tenant_id=user.tenant_id, sku=body.sku, client_code=client_code)
        db.add(sku)
    elif sku.client_code and sku.client_code != client_code:
        bad(403, "SKU belongs to another client")
    # Switching lot/expiry control on applies to future receipts; existing stock keeps its lots.
    for key in ("title", "barcode", "fnsku", "weight_g", "length_mm", "width_mm", "height_mm", "lot_control",
                "expiry_control", "min_shelf_life_days", "hazmat", "declared_value_minor", "hs_code", "origin_country"):
        setattr(sku, key, getattr(body, key))
    sku.client_code = client_code
    db.flush()
    # Extra barcodes must not collide with another SKU's code.
    for code in {c.strip() for c in body.extra_barcodes if c.strip()}:
        clash = db.scalar(select(SKU.id).where(SKU.tenant_id == user.tenant_id, SKU.id != sku.id,
            (SKU.sku == code) | (SKU.barcode == code) | (SKU.fnsku == code)))
        other = db.scalar(select(SkuBarcode).where(SkuBarcode.tenant_id == user.tenant_id, SkuBarcode.code == code))
        if clash or (other and other.sku_id != sku.id):
            db.rollback()
            bad(409, f"Barcode {code} already identifies another SKU")
        if not other:
            db.add(SkuBarcode(tenant_id=user.tenant_id, sku_id=sku.id, code=code))
    if body.kit_components:
        for old in db.scalars(select(KitComponent).where(KitComponent.kit_sku_id == sku.id)).all():
            db.delete(old)
        for comp in body.kit_components:
            component = resolve_sku(db, user.tenant_id, str(comp.get("sku", "")), client_code)
            qty = int(comp.get("quantity", 0))
            if component.id == sku.id or qty <= 0:
                db.rollback()
                bad(422, "Kit components need other SKUs and positive quantities")
            db.add(KitComponent(tenant_id=user.tenant_id, kit_sku_id=sku.id, component_sku_id=component.id, quantity=qty))
        sku.is_kit = True
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        bad(409, "SKU or barcode already exists")
    return sku_dict(db, sku)


class LocationFlagsIn(BaseModel):
    allow_mixed_sku: Optional[bool] = None
    frozen: Optional[bool] = None


@router.put("/locations/{code}/flags")
def location_flags(code: str, body: LocationFlagsIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    loc = db.scalar(select(WarehouseLocation).where(WarehouseLocation.tenant_id == user.tenant_id, WarehouseLocation.code == code))
    if loc is None:
        bad(404, "Location not found")
    if body.allow_mixed_sku is False:
        skus = {x.sku_id for x in db.scalars(select(InventoryLot).where(InventoryLot.location_id == loc.id,
                InventoryLot.quantity > 0)).all()}
        if len(skus) > 1:
            bad(409, "Location already holds several SKUs; empty it before forbidding mixed storage")
    for key, value in body.model_dump(exclude_unset=True).items():
        setattr(loc, key, value)
    db.commit()
    return {"code": loc.code, "allow_mixed_sku": loc.allow_mixed_sku, "frozen": loc.frozen}


# ── Users (账号管理) ───────────────────────────────────────────────────────────

# source: where the account comes from — 'hr_roster' (HR's roster of who works here today, docs/HR与WMS仓库打通方案.md 4.1;
# switched on / off by the roster, no password), 'hr_sso' (single sign-on from HR), 'local' (made here with a password).
USER_SOURCE_LABELS = {"hr_roster": "HR 名单", "hr_sso": "HR 单点登录", "local": "本地账号"}
DEACTIVATED_BY_LABELS = {"roster": "不在今天的 HR 名单里", "hr": "HR 已收回", "admin": "管理员停用"}
MERGED_LABEL = "同一工号已有 HR 名单账号：本地账号已停用，请从 HR 进入"  # managed_by 'merged' (ext/hrsync.apply_roster)
HR_ROLE_LABELS = {"worker": "工人", "supervisor": "组长"}


def deactivated_label(u: User) -> str:
    if u.active:
        return ""
    if (u.managed_by or "") == "merged":
        return MERGED_LABEL
    return DEACTIVATED_BY_LABELS.get(u.deactivated_by or "", "")


def user_source(u: User) -> str:
    if (u.managed_by or "") == "hr_roster":
        return "hr_roster"
    return "hr_sso" if u.hr_user_id else "local"


@router.get("/users")
def list_users(user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    """账号管理 (staff only: the client portal never lists accounts or workers' names)."""
    rows = db.scalars(select(User).where(User.tenant_id == user.tenant_id).order_by(User.role, User.username)).all()
    return [{"id": u.id, "username": u.username, "display_name": u.display_name, "role": u.role, "employee_no": u.employee_no,
             "client_code": u.client_code, "active": u.active, "source": user_source(u),
             "source_label": USER_SOURCE_LABELS[user_source(u)], "hr_role": u.hr_role or "",
             "hr_role_label": HR_ROLE_LABELS.get(u.hr_role or "", ""), "deactivated_by": "" if u.active else (u.deactivated_by or ""),
             "deactivated_label": deactivated_label(u)} for u in rows]


class UserActiveIn(BaseModel):
    active: bool


@router.put("/users/{user_id}/active")
def set_user_active(user_id: str, body: UserActiveIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    row = db.scalar(select(User).where(User.id == user_id, User.tenant_id == user.tenant_id))
    if row is None:
        bad(404, "User not found")
    if row.id == user.id and not body.active:
        bad(409, "You cannot deactivate your own account")
    if not body.active and row.role == "admin" and not db.scalar(select(User.id).where(
            User.tenant_id == user.tenant_id, User.role == "admin", User.active.is_(True), User.id != row.id).limit(1)):
        bad(409, "At least one active administrator is required")
    if body.active and not row.active and (row.managed_by or "") == "hr_roster" and (row.deactivated_by or "") == "roster":
        from ext.hrsync import roster_state  # only while HR sends a roster; HR switched it off → an admin may switch it on
        state = roster_state(db, db.get(main.Tenant, user.tenant_id))
        enforced = state["present"] and state["enabled"]
    else:
        enforced = False
    if enforced:
        bad(409, "这个账号由 HR 人员名单管理，今天不在名单里：请在 HR 里安排驻场或改家仓，下一轮同步（约 1 分钟）会自动启用")
    if body.active and not row.active and row.role == "worker" and (row.managed_by or "") != "hr_roster":
        # 4.1: a second, local password account of a worker HR's roster manages is not switched on again here
        from ext.hrsync import roster_local_refusal
        refusal = roster_local_refusal(db, db.get(main.Tenant, user.tenant_id), row.employee_no, account=row)
        if refusal:
            bad(409, refusal)
    if row.active != body.active:
        row.deactivated_by = "" if body.active else "admin"  # an admin's switch-off: neither the roster nor a sign-on undoes it
        if not body.active:
            main.end_sessions(row)  # its open sessions end now and do not come back when it is switched on again
    row.active = body.active
    db.commit()
    return {"id": row.id, "active": row.active}
