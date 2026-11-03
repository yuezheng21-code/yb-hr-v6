"""Live carrier labels at the pack station, label voiding, tracking and postage billing.

Error-proofing:
· a channel in ``api`` mode never accepts a hand-typed tracking number: the label is bought with the
  weighed parcel data, so weight / address on the label always match the parcel
· every purchase has a reference (``<order>-<parcel no>``); a retry after a failure reuses a label
  already bought instead of buying a second one, and a purchase still running blocks double clicks
· a carrier rejection stops packing with the carrier's message and opens a ``label_failed`` exception
· repack / cancel void the bought labels at the carrier; a failed void is flagged for follow-up
· postage is re-billed to the client (cost + markup) once per purchase
· tracking is polled for handed-over parcels and stored as events; delivered / exception states
  are visible on the order and reported upstream
"""
from __future__ import annotations

import base64
import json
from datetime import datetime, timedelta
from typing import Optional

import httpx
from fastapi import APIRouter, Depends
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

import main
from main import SKU, OMSOrder, OMSOrderLine, ShipmentRecord, User, current_user, db_session, require_roles, utcnow
from ext.carriers import (ADAPTERS, Address, CarrierAdapter, CarrierError, CustomsItem, LabelResult, Parcel, ShipmentRequest)
from ext.common import as_dict, bad, charge, raise_exception
from ext.models import CarrierAccount, CarrierChannel, LabelPurchase, Package, TrackingEvent

router = APIRouter(prefix="/api/v2", tags=["wms carriers"])

EU = {"AT", "BE", "BG", "CY", "CZ", "DE", "DK", "EE", "ES", "FI", "FR", "GR", "HR", "HU", "IE", "IT", "LT", "LU", "LV", "MT",
      "NL", "PL", "PT", "RO", "SE", "SI", "SK"}
HTTP_CLIENT: Optional[httpx.Client] = None  # tests inject a mock transport here


def adapter_for(acct: CarrierAccount) -> CarrierAdapter:
    cls = ADAPTERS.get(acct.adapter)
    if cls is None:
        bad(409, f"Carrier adapter {acct.adapter} is not available")
    creds = json.loads(main.decrypt_key(acct.credentials_enc) or "{}") if acct.credentials_enc else {}
    return cls(creds, json.loads(acct.settings_json or "{}"), sandbox=acct.environment != "production", client=HTTP_CLIENT)


def account_dict(a: CarrierAccount) -> dict:
    d = as_dict(a)
    d.pop("credentials_enc", None)
    d["has_credentials"] = bool(a.credentials_enc)
    d["settings"] = json.loads(a.settings_json or "{}")
    d["sender"] = json.loads(a.sender_json or "{}")
    d.pop("settings_json", None)
    d.pop("sender_json", None)
    return d


# ── carrier accounts ─────────────────────────────────────────────────────────

@router.get("/carriers/adapters")
def list_adapters(user: User = Depends(current_user)):
    return [{"code": c.code, "name": c.name, "credential_fields": c.credential_fields, "setting_fields": c.setting_fields,
             "cancel": c.supports_cancel, "tracking": c.supports_tracking} for c in ADAPTERS.values()]


class SenderIn(BaseModel):
    name: str = Field(default="", max_length=120)
    company: str = Field(default="", max_length=120)
    street: str = Field(default="", max_length=160)
    house_no: str = Field(default="", max_length=20)
    postal_code: str = Field(default="", max_length=20)
    city: str = Field(default="", max_length=80)
    country: str = Field(default="DE", max_length=2)
    phone: str = Field(default="", max_length=40)
    email: str = Field(default="", max_length=160)


class AccountIn(BaseModel):
    code: str = Field(min_length=1, max_length=60)
    name: str = Field(default="", max_length=120)
    adapter: str
    client_code: str = Field(default="", max_length=100)
    environment: str = Field(default="sandbox", pattern=r"^(sandbox|production)$")
    credentials: dict[str, str] = Field(default_factory=dict)  # empty = keep the stored ones
    settings: dict = Field(default_factory=dict)
    sender: SenderIn = Field(default_factory=SenderIn)
    bill_postage: bool = True
    markup_pct: float = Field(default=0, ge=0, le=200)
    active: bool = True


@router.get("/carrier-accounts")
def list_accounts(user: User = Depends(require_roles("admin", "worker", "client")), db: Session = Depends(db_session)):
    stmt = select(CarrierAccount).where(CarrierAccount.tenant_id == user.tenant_id)
    if user.role == "client":
        stmt = stmt.where(CarrierAccount.client_code == user.client_code)
    return [account_dict(a) for a in db.scalars(stmt.order_by(CarrierAccount.code)).all()]


@router.put("/carrier-accounts")
def save_account(body: AccountIn, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    """Clients may register their own carrier contracts (客户自有物流账号); credentials are stored encrypted."""
    if body.adapter not in ADAPTERS:
        bad(422, f"Unknown carrier adapter; choose one of {', '.join(ADAPTERS)}")
    client_code = user.client_code if user.role == "client" else body.client_code
    row = db.scalar(select(CarrierAccount).where(CarrierAccount.tenant_id == user.tenant_id, CarrierAccount.code == body.code))
    if row is not None and user.role == "client" and row.client_code != user.client_code:
        bad(403, "This account code belongs to someone else")
    if row is None:
        row = CarrierAccount(tenant_id=user.tenant_id, code=body.code)
        db.add(row)
    missing = [f for f in ADAPTERS[body.adapter].credential_fields if f not in body.credentials and not row.credentials_enc]
    if missing and body.adapter not in ("sandbox", "generic_rest"):
        bad(422, "Missing credentials: " + ", ".join(missing))
    if body.adapter == "generic_rest" and isinstance(body.settings.get("config"), str):
        try:
            json.loads(body.settings["config"])
        except ValueError:
            bad(422, "settings.config must be valid JSON")
    row.name, row.adapter, row.client_code, row.environment = body.name or body.code, body.adapter, client_code, body.environment
    if body.credentials:
        row.credentials_enc = main.encrypt_key(json.dumps(body.credentials))
    row.settings_json, row.sender_json = json.dumps(body.settings), body.sender.model_dump_json()
    row.bill_postage, row.markup_pct, row.active = body.bill_postage, body.markup_pct, body.active
    db.commit()
    return account_dict(row)


@router.post("/carrier-accounts/{account_id}/test")
def test_account(account_id: str, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    acct = _account(db, user, account_id)
    try:
        result, ok = adapter_for(acct).test(), True
    except (CarrierError, httpx.HTTPError) as exc:
        result, ok = str(exc)[:500], False
    acct.last_test_at, acct.last_test_result = utcnow(), ("OK " if ok else "FAILED ") + result
    db.commit()
    return {"ok": ok, "result": result}


def _account(db: Session, user: User, account_id: str) -> CarrierAccount:
    acct = db.scalar(select(CarrierAccount).where(CarrierAccount.id == account_id, CarrierAccount.tenant_id == user.tenant_id))
    if acct is None or (user.role == "client" and acct.client_code != user.client_code):
        bad(404, "Carrier account not found")
    return acct


# ── live labels ──────────────────────────────────────────────────────────────

def _shipment_request(db: Session, order: OMSOrder, acct: CarrierAccount, channel: CarrierChannel, reference: str,
                      parcel: Parcel) -> ShipmentRequest:
    sender = json.loads(acct.sender_json or "{}")
    if not sender.get("postal_code"):
        bad(409, f"Carrier account {acct.code} has no ship-from address")
    recipient = Address(name=order.ship_to_name, street=order.ship_to_street, city=order.ship_to_city, postal_code=order.ship_to_zip,
                        country=(order.ship_to_country or "").upper(), state=order.ship_to_state or "", phone=order.ship_to_phone or "",
                        email=order.ship_to_email or "")
    customs = []
    if recipient.country not in EU:
        for line in db.scalars(select(OMSOrderLine).where(OMSOrderLine.order_id == order.id)).all():
            sku = db.get(SKU, line.sku_id)
            if not sku.declared_value_minor or not sku.hs_code:
                bad(409, f"Non-EU parcel: {sku.sku} needs a declared value and HS code in the product master (报关信息)")
            customs.append(CustomsItem(description=(sku.title or sku.sku)[:60], quantity=line.quantity, value_minor=sku.declared_value_minor,
                                       weight_g=sku.weight_g or 1, hs_code=sku.hs_code, origin_country=sku.origin_country or "CN", sku=sku.sku))
    return ShipmentRequest(reference=reference, service=channel.service_code, sender=Address(**{k: sender.get(k, "") for k in (
        "name", "street", "city", "postal_code", "country", "house_no", "company", "phone", "email")}), recipient=recipient,
        parcels=[parcel], label_format=channel.label_format or "zpl", customs=customs)


def buy_label(db: Session, user: User, order: OMSOrder, channel: CarrierChannel, reference: str, parcel: Parcel) -> LabelPurchase:
    """Buy (or reuse) the live label for one parcel. Commits the purchase record around the carrier call.
    0.10: refused (409) outside own stock — labels come from the warehouse, we never buy them."""
    main.require_own_stock(db, user.tenant_id)
    acct = db.scalar(select(CarrierAccount).where(CarrierAccount.id == channel.account_id, CarrierAccount.tenant_id == user.tenant_id))
    if acct is None or not acct.active:
        bad(409, f"Channel {channel.code} has no active carrier account")
    if acct.client_code and acct.client_code != order.client_code:
        bad(409, f"Carrier account {acct.code} belongs to client {acct.client_code}")
    existing = db.scalar(select(LabelPurchase).where(LabelPurchase.tenant_id == user.tenant_id, LabelPurchase.reference == reference))
    if existing and existing.status == "bought" and not existing.package_id:
        return existing  # bought on an earlier attempt that failed afterwards: reuse, do not buy twice
    if existing and existing.status == "pending" and existing.created_at and main.as_utc(existing.created_at) > utcnow() - timedelta(minutes=2):
        bad(409, "A label for this parcel is being bought right now; wait a moment")
    req = _shipment_request(db, order, acct, channel, reference, parcel)
    if existing is None:
        existing = LabelPurchase(tenant_id=user.tenant_id, account_id=acct.id, order_id=order.id, reference=reference, created_by=user.id)
        db.add(existing)
    existing.status, existing.error, existing.created_at = "pending", "", utcnow()
    db.commit()
    try:
        result: LabelResult = adapter_for(acct).create_label(req)
    except (CarrierError, httpx.HTTPError, KeyError, ValueError) as exc:
        purchase = db.get(LabelPurchase, existing.id)
        purchase.status, purchase.error = "failed", str(exc)[:2000]
        raise_exception(db, user.tenant_id, "label_failed", f"{order.external_ref}: {exc}"[:3000], dedupe_key=f"label-failed:{order.id}",
                        ref_type="order", ref_id=order.id, ref_no=order.external_ref, client_code=order.client_code)
        db.commit()
        bad(409, f"Carrier rejected the label: {exc}")
    purchase = db.get(LabelPurchase, existing.id)
    purchase.status, purchase.tracking_no, purchase.carrier_shipment_id = "bought", result.tracking_no.strip().upper(), result.carrier_shipment_id
    purchase.label_format, purchase.cost_minor, purchase.currency = result.label_format, result.cost_minor, result.currency
    purchase._label_b64 = result.label_b64  # handed to the caller, stored on the shipment record
    if acct.bill_postage and result.cost_minor:
        price = int(round(result.cost_minor * (1 + (acct.markup_pct or 0) / 100)))
        charge(db, user.tenant_id, order.client_code, "carrier_postage", 1, unit_price_minor=price, dedupe_key=f"postage:{purchase.id}",
               ref_type="order", ref_id=order.id, ref_no=order.external_ref, actor_id=user.id, note=f"{acct.code} {result.tracking_no}")
    db.commit()
    return purchase


def label_from_record(db: Session, purchase: LabelPurchase) -> str:
    b64 = getattr(purchase, "_label_b64", None)
    if b64 is not None:
        return b64
    rec = db.scalar(select(ShipmentRecord).where(ShipmentRecord.order_id == purchase.order_id,
                                                 ShipmentRecord.tracking_no == purchase.tracking_no))
    return rec.label_content if rec else ""


def void_labels(db: Session, user: User, order: OMSOrder, packages: list[Package]) -> list[str]:
    """Void live labels of these parcels at the carrier; failures are flagged, never silently ignored."""
    problems = []
    for pkg in packages:
        purchase = db.scalar(select(LabelPurchase).where(LabelPurchase.tenant_id == user.tenant_id, LabelPurchase.package_id == pkg.id,
                                                         LabelPurchase.status == "bought"))
        if purchase is None:
            continue
        acct = db.get(CarrierAccount, purchase.account_id)
        try:
            adapter_for(acct).cancel(LabelResult(purchase.tracking_no, purchase.label_format, "", purchase.carrier_shipment_id))
            purchase.status = "voided"
        except (CarrierError, httpx.HTTPError) as exc:
            purchase.status, purchase.error = "void_failed", str(exc)[:2000]
            problems.append(f"{purchase.tracking_no}: {exc}")
            raise_exception(db, user.tenant_id, "label_void_failed", f"{order.external_ref} label {purchase.tracking_no} could not be voided "
                            f"at the carrier: {exc}"[:3000], dedupe_key=f"void-failed:{purchase.id}", ref_type="order",
                            ref_id=order.id, ref_no=order.external_ref)
    return problems


@router.get("/packages/{package_id}/label")
def package_label(package_id: str, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    pkg = db.scalar(select(Package).where(Package.id == package_id, Package.tenant_id == user.tenant_id))
    if pkg is None:
        bad(404, "Parcel not found")
    rec = db.scalar(select(ShipmentRecord).where(ShipmentRecord.order_id == pkg.order_id, ShipmentRecord.tracking_no == pkg.tracking_no))
    if rec is None or not rec.label_content:
        bad(404, "No label stored for this parcel")
    rec.print_count += 1
    db.commit()
    fmt = (rec.label_format or "zpl").lower()
    if fmt == "zpl" and rec.label_content.lstrip().startswith("^XA"):
        return Response(rec.label_content, media_type="text/plain; charset=utf-8")
    raw = base64.b64decode(rec.label_content)
    media = {"pdf": "application/pdf", "gif": "image/gif", "png": "image/png", "zpl": "text/plain; charset=utf-8"}.get(fmt, "application/octet-stream")
    return Response(raw, media_type=media, headers={"Content-Disposition": f'inline; filename="{pkg.tracking_no}.{fmt}"'})


# ── tracking ─────────────────────────────────────────────────────────────────

def poll_tracking(db: Session, tenant_id: str, limit: int = 200) -> int:
    """Refresh carrier tracking of handed-over parcels (at most every 4 h each). 0.10: own stock only."""
    if not main.own_stock_enabled(db, tenant_id):
        return 0
    cutoff = utcnow() - timedelta(hours=4)
    updated = 0
    rows = db.execute(select(Package, LabelPurchase).join(LabelPurchase, LabelPurchase.package_id == Package.id).where(
        Package.tenant_id == tenant_id, Package.status == "handed_over", Package.tracking_status.notin_(["delivered", "returned"]),
        (Package.tracked_at.is_(None)) | (Package.tracked_at < cutoff)).limit(limit)).all()
    for pkg, purchase in rows:
        acct = db.get(CarrierAccount, purchase.account_id)
        pkg.tracked_at = utcnow()
        try:
            events = adapter_for(acct).track(pkg.tracking_no, purchase.carrier_shipment_id)
        except (CarrierError, httpx.HTTPError):
            continue
        for e in events:
            if not db.scalar(select(TrackingEvent.id).where(TrackingEvent.package_id == pkg.id, TrackingEvent.at == e.at[:40],
                                                            TrackingEvent.description == e.description[:300])):
                db.add(TrackingEvent(tenant_id=tenant_id, package_id=pkg.id, at=e.at[:40], status=e.status, description=e.description[:300],
                                     location=e.location[:120]))
        if events:
            latest = sorted(events, key=lambda e: e.at)[-1]
            if latest.status != pkg.tracking_status:
                pkg.tracking_status = latest.status
                updated += 1
                order = db.get(OMSOrder, pkg.order_id)
                from ext.openapi import emit
                emit(db, tenant_id, order.client_code, "parcel.tracking", {"order_ref": order.external_ref, "tracking_no": pkg.tracking_no,
                     "status": latest.status, "description": latest.description, "at": latest.at})
                if latest.status in ("exception", "returned"):
                    raise_exception(db, tenant_id, "parcel_exception", f"{order.external_ref} parcel {pkg.tracking_no}: {latest.description}",
                                    dedupe_key=f"parcel-exc:{pkg.id}:{latest.status}", ref_type="order", ref_id=order.id,
                                    ref_no=order.external_ref, client_code=order.client_code, needs_client=True)
    db.commit()
    return updated


@router.post("/tracking/poll")
def run_tracking(user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    return {"updated": poll_tracking(db, user.tenant_id)}


@router.get("/packages/{package_id}/tracking")
def package_tracking(package_id: str, user: User = Depends(current_user), db: Session = Depends(db_session)):
    pkg = db.scalar(select(Package).where(Package.id == package_id, Package.tenant_id == user.tenant_id))
    if pkg is None:
        bad(404, "Parcel not found")
    order = db.get(OMSOrder, pkg.order_id)
    if user.role == "client" and order.client_code != user.client_code:
        bad(404, "Parcel not found")
    events = db.scalars(select(TrackingEvent).where(TrackingEvent.package_id == pkg.id).order_by(TrackingEvent.at.desc())).all()
    return {"tracking_no": pkg.tracking_no, "status": pkg.tracking_status, "events": [as_dict(e, "at", "status", "description", "location") for e in events]}


def purchase_summary(db: Session, tenant_id: str, since: Optional[datetime] = None) -> dict:
    stmt = select(LabelPurchase).where(LabelPurchase.tenant_id == tenant_id)
    if since:
        stmt = stmt.where(LabelPurchase.created_at >= since)
    rows = db.scalars(stmt).all()
    out: dict[str, int] = {}
    for r in rows:
        out[r.status] = out.get(r.status, 0) + 1
    return out


@router.get("/label-purchases")
def list_purchases(status: str = "", user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    stmt = select(LabelPurchase).where(LabelPurchase.tenant_id == user.tenant_id)
    if status:
        stmt = stmt.where(LabelPurchase.status == status)
    rows = db.scalars(stmt.order_by(LabelPurchase.created_at.desc()).limit(500)).all()
    return [{**as_dict(r), "order_ref": (db.get(OMSOrder, r.order_id).external_ref if db.get(OMSOrder, r.order_id) else "")} for r in rows]
