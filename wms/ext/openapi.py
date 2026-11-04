"""Open API for clients' ERPs (领星 / 易仓 / 马帮 / 积加 / 通途 / 店小秘 … or their own systems) and
outbound webhooks.

· one API key per client (header ``X-Api-Key``); only its SHA-256 is stored; calls run as a service
  user of that client, so every client-scope rule of the portal applies unchanged
· resources: products, inbound orders (ASN), outbound orders (all order types), cancellation,
  address change, stock, returns, tracking — the same business logic and error-proofing as the
  portal (no second code path)
· webhooks: the client registers HTTPS endpoints and event types; deliveries are signed
  (``X-Segen-Signature: sha256=HMAC(secret, timestamp.body)``), retried with backoff, and a failing
  endpoint is reported as an exception
· ERP-specific formats are mapped on the ERP side (their "third-party warehouse" connectors call a
  warehouse API like this one); the OpenAPI document is at /docs
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import secrets
import socket
import time
from datetime import timedelta
from typing import Optional
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

import main
from main import OMSOrder, User, current_user, db_session, require_roles, utcnow
from ext.common import as_dict, bad, client_scope, raise_exception
from ext.models import ApiKey, Package, WebhookDelivery, WebhookSubscription
from ext.inbound import InboundIn
from ext.master import SkuMasterIn
from ext.outbound import AddressIn, CancelIn, OrderBatchIn, OrderIn
from ext.returns import ReturnIn

router = APIRouter(prefix="/api/v2", tags=["wms open api management"])
open_router = APIRouter(prefix="/openapi/v1", tags=["open api (ERP / client systems)"])

EVENTS = {
    "order.created": "订单已创建", "order.on_hold": "订单暂停（地址/余额/库存等）", "order.released": "订单已审核",
    "order.packed": "订单已打包（含运单号）", "order.shipped": "订单已出库交接", "order.cancelled": "订单已取消/拦截",
    "parcel.tracking": "物流轨迹更新", "inbound.arrived": "入库单到货", "inbound.received": "入库收货完成（含差异）",
    "inbound.closed": "入库单已上架关闭", "return.received": "退件签收", "return.completed": "退货质检完成",
    "booking.scheduled": "入仓预约已排期（待确认）", "transload.closed": "快拆柜已结柜", "transload.loaded": "快拆装车出库", "exception.created": "需要客户处理的异常",
    # 退货逐件（ext/return_units.py）：载荷只有单件号、单号、SKU、等级 / 状态和处置，没有序列号、终端客户信息和我方工号；
    # return.destroy_approval_needed 带结构化原因 reason_code / reason_label（+ 故障代码 fault_code），不带处置原因原文
    # （原文只留在 WMS 单件记录里）
    "return.unit_graded": "退货逐件分级完成", "return.unit_dispositioned": "退货逐件处置已定 / 已审批 / 已执行",
    "return.unit_battery_quarantine": "锂电隔离（电池损坏或鼓包，流程已停）", "return.destroy_approval_needed": "销毁 / 拆件 / 回收等处置等待客户审批",
}
BACKOFF = [60, 300, 1800, 7200, 21600, 86400]
HTTP_CLIENT: Optional[httpx.Client] = None  # tests inject a mock transport


def service_user(db: Session, tenant_id: str, client_code: str, label: str) -> User:
    """A login-less user of the client; integrations act through it so client scoping applies."""
    username = f"svc:{label}"[:100]
    row = db.scalar(select(User).where(User.tenant_id == tenant_id, User.username == username))
    if row is None:
        row = User(tenant_id=tenant_id, username=username, display_name=f"Integration {label}"[:160],
                   password_hash="!" + secrets.token_hex(16), role="client", client_code=client_code, active=True)
        db.add(row)
        db.flush()
    return row


# ── events ───────────────────────────────────────────────────────────────────

def emit(db: Session, tenant_id: str, client_code: str, event: str, payload: dict) -> int:
    """Queue the event for every matching subscription of the client (caller commits).
    0.10: the subscriptions are the sellers' — outside own stock (mode stock + WMS_ALLOW_STOCK) nothing is queued."""
    if not client_code or not main.own_stock_enabled(db, tenant_id):
        return 0
    subs = db.scalars(select(WebhookSubscription).where(WebhookSubscription.tenant_id == tenant_id,
        WebhookSubscription.client_code == client_code, WebhookSubscription.active.is_(True))).all()
    n = 0
    for sub in subs:
        wanted = {e.strip() for e in sub.events.split(",")}
        if "*" in wanted or event in wanted:
            body = {"event": event, "client_code": client_code, "occurred_at": utcnow().isoformat(), "data": payload}
            db.add(WebhookDelivery(tenant_id=tenant_id, subscription_id=sub.id, event=event, payload_json=json.dumps(body, ensure_ascii=False, default=str)))
            n += 1
    return n


def sign(secret: str, timestamp: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()


def _safe_url(url: str) -> None:
    """Webhooks only to public HTTPS endpoints (no internal network / metadata services)."""
    p = urlparse(url)
    if p.scheme != "https" or not p.hostname:
        bad(422, "Webhook URL must be https://")
    host = p.hostname
    if host in ("localhost",) or host.endswith(".local") or host.endswith(".internal"):
        bad(422, "Webhook URL must be a public address")
    try:
        addrs = {ai[4][0] for ai in socket.getaddrinfo(host, None)}
    except socket.gaierror:
        addrs = set()
    for a in addrs:
        ip = ipaddress.ip_address(a)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            bad(422, "Webhook URL resolves to a private address")


def deliver_webhooks(db: Session, tenant_id: str, limit: int = 200) -> dict:
    if not main.own_stock_enabled(db, tenant_id):  # 0.10: no seller webhooks outside own stock (queued ones stay unsent)
        return {"sent": 0, "failed": 0, "skipped": "own_stock_off"}
    now = utcnow()
    sent = failed = 0
    client = HTTP_CLIENT or httpx.Client(timeout=httpx.Timeout(10.0, connect=5.0), follow_redirects=False)
    for d in db.scalars(select(WebhookDelivery).where(WebhookDelivery.tenant_id == tenant_id, WebhookDelivery.status == "pending",
                                                      WebhookDelivery.next_attempt_at <= now).order_by(WebhookDelivery.created_at).limit(limit)).all():
        sub = db.get(WebhookSubscription, d.subscription_id)
        if sub is None or not sub.active:
            d.status, d.last_error = "failed", "subscription removed or disabled"
            continue
        body = d.payload_json.encode()
        ts = str(int(time.time()))
        headers = {"Content-Type": "application/json", "X-Segen-Event": d.event, "X-Segen-Delivery": d.id, "X-Segen-Timestamp": ts,
                   "X-Segen-Signature": sign(main.decrypt_key(sub.secret_enc), ts, body)}
        d.attempts += 1
        try:
            r = client.post(sub.url, content=body, headers=headers)
            d.response_code = r.status_code
            ok = 200 <= r.status_code < 300
            err = "" if ok else f"HTTP {r.status_code}: {r.text[:300]}"
        except httpx.HTTPError as exc:
            ok, err = False, str(exc)[:300]
        if ok:
            d.status, d.sent_at, d.last_error = "sent", utcnow(), ""
            sub.consecutive_failures = 0
            sent += 1
        else:
            d.last_error = err
            sub.consecutive_failures += 1
            if d.attempts > len(BACKOFF):
                d.status = "failed"
                failed += 1
            else:
                d.next_attempt_at = utcnow() + timedelta(seconds=BACKOFF[d.attempts - 1])
            if sub.consecutive_failures in (5, 50):
                raise_exception(db, tenant_id, "webhook_failing", f"Webhook {sub.url} failed {sub.consecutive_failures} times in a row: {err}",
                                dedupe_key=f"webhook-failing:{sub.id}:{sub.consecutive_failures}", client_code=sub.client_code, needs_client=True)
    db.commit()
    return {"sent": sent, "failed": failed}


# ── key & webhook management (portal / console) ─────────────────────────────

class KeyIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    client_code: str = Field(default="", max_length=100)


@router.post("/api-keys", status_code=201)
def create_key(body: KeyIn, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    code = client_scope(user, body.client_code)
    if not code:
        bad(422, "client_code is required")
    raw = "sgk_" + secrets.token_urlsafe(32)
    row = ApiKey(tenant_id=user.tenant_id, client_code=code, name=body.name, prefix=raw[:12],
                 key_hash=hashlib.sha256(raw.encode()).hexdigest(), created_by=user.id, service_user_id="")
    db.add(row)
    db.flush()
    row.service_user_id = service_user(db, user.tenant_id, code, f"api:{row.prefix}").id
    db.commit()
    return {**as_dict(row, "id", "client_code", "name", "prefix", "created_at"), "api_key": raw,
            "note": "Shown only once – store it in the ERP now"}


@router.get("/api-keys")
def list_keys(user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    stmt = select(ApiKey).where(ApiKey.tenant_id == user.tenant_id)
    if user.role == "client":
        stmt = stmt.where(ApiKey.client_code == user.client_code)
    return [as_dict(k, "id", "client_code", "name", "prefix", "active", "last_used_at", "created_at") for k in db.scalars(stmt).all()]


@router.post("/api-keys/{key_id}/revoke")
def revoke_key(key_id: str, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    row = db.scalar(select(ApiKey).where(ApiKey.id == key_id, ApiKey.tenant_id == user.tenant_id))
    if row is None or (user.role == "client" and row.client_code != user.client_code):
        bad(404, "API key not found")
    row.active = False
    db.commit()
    return {"revoked": True}


class WebhookIn(BaseModel):
    url: str = Field(min_length=10, max_length=500)
    events: list[str] = Field(default_factory=lambda: ["*"])
    client_code: str = Field(default="", max_length=100)


def _create_webhook(db: Session, tenant_id: str, client_code: str, body: WebhookIn) -> dict:
    unknown = [e for e in body.events if e != "*" and e not in EVENTS]
    if unknown:
        bad(422, "Unknown events: " + ", ".join(unknown))
    _safe_url(body.url)
    secret = "whsec_" + secrets.token_urlsafe(24)
    sub = WebhookSubscription(tenant_id=tenant_id, client_code=client_code, url=body.url, events=",".join(body.events) or "*",
                              secret_enc=main.encrypt_key(secret))
    db.add(sub)
    db.commit()
    return {**as_dict(sub, "id", "url", "events", "active", "created_at"), "secret": secret,
            "note": "Verify X-Segen-Signature = sha256=HMAC_SHA256(secret, X-Segen-Timestamp + '.' + body); secret shown once"}


@router.get("/webhooks/events")
def list_events(user: User = Depends(current_user)):
    return [{"event": k, "description": v} for k, v in EVENTS.items()]


@router.post("/webhooks", status_code=201)
def add_webhook(body: WebhookIn, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    code = client_scope(user, body.client_code)
    if not code:
        bad(422, "client_code is required")
    return _create_webhook(db, user.tenant_id, code, body)


def _subs_query(user: User):
    stmt = select(WebhookSubscription).where(WebhookSubscription.tenant_id == user.tenant_id)
    return stmt.where(WebhookSubscription.client_code == user.client_code) if user.role == "client" else stmt


@router.get("/webhooks")
def list_webhooks(user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    out = []
    for s in db.scalars(_subs_query(user)).all():
        recent = db.scalars(select(WebhookDelivery).where(WebhookDelivery.subscription_id == s.id)
                            .order_by(WebhookDelivery.created_at.desc()).limit(20)).all()
        out.append({**as_dict(s, "id", "client_code", "url", "events", "active", "consecutive_failures", "created_at"),
                    "deliveries": [as_dict(d, "id", "event", "status", "attempts", "response_code", "last_error", "created_at", "sent_at") for d in recent]})
    return out


@router.post("/webhooks/{sub_id}/disable")
def disable_webhook(sub_id: str, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    sub = db.scalar(_subs_query(user).where(WebhookSubscription.id == sub_id))
    if sub is None:
        bad(404, "Webhook not found")
    sub.active = False
    db.commit()
    return {"disabled": True}


@router.post("/webhooks/{sub_id}/test")
def test_webhook(sub_id: str, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    sub = db.scalar(_subs_query(user).where(WebhookSubscription.id == sub_id))
    if sub is None:
        bad(404, "Webhook not found")
    db.add(WebhookDelivery(tenant_id=user.tenant_id, subscription_id=sub.id, event="ping",
                           payload_json=json.dumps({"event": "ping", "client_code": sub.client_code, "occurred_at": utcnow().isoformat(), "data": {}})))
    db.commit()
    return deliver_webhooks(db, user.tenant_id)


@router.post("/webhooks/deliver")
def deliver_now(user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    return deliver_webhooks(db, user.tenant_id)


# ── the open API itself ──────────────────────────────────────────────────────

def api_user(x_api_key: str = Header(default=""), db: Session = Depends(db_session)) -> User:
    if not x_api_key:
        bad(401, "Missing X-Api-Key header")
    row = db.scalar(select(ApiKey).where(ApiKey.key_hash == hashlib.sha256(x_api_key.encode()).hexdigest(), ApiKey.active.is_(True)))
    if row is None:
        bad(401, "Invalid or revoked API key")
    user = db.get(User, row.service_user_id)
    if user is None or not user.active:
        bad(401, "API key has no active service user")
    if main.tenant_inactive(db.get(main.Tenant, user.tenant_id)):  # 停用 (platform API): told only to a valid key
        bad(403, main.TENANT_INACTIVE)
    if not main.own_stock_enabled(db, user.tenant_id):  # 0.10: the seller open API is part of the client role
        bad(403, main.CLIENT_ROLE_OFF)
    if not row.last_used_at or main.as_utc(row.last_used_at) < utcnow() - timedelta(minutes=5):
        row.last_used_at = utcnow()
        db.commit()
    return user


def _order_by_ref(db: Session, user: User, ref: str) -> OMSOrder:
    order = db.scalar(select(OMSOrder).where(OMSOrder.tenant_id == user.tenant_id, OMSOrder.client_code == user.client_code,
                                             OMSOrder.external_ref == ref))
    if order is None:
        bad(404, f"Order {ref} not found")
    return order


@open_router.get("/ping")
def ping(user: User = Depends(api_user)):
    return {"ok": True, "client_code": user.client_code, "time": utcnow().isoformat()}


@open_router.put("/products")
def put_products(items: list[SkuMasterIn], user: User = Depends(api_user), db: Session = Depends(db_session)):
    from ext.master import save_sku
    if not 1 <= len(items) <= 500:
        bad(422, "Send 1–500 products per call")
    results = []
    for item in items:
        try:
            results.append({"sku": item.sku, "ok": True, "product": save_sku(item, user, db)})
        except Exception as exc:  # noqa: BLE001 - report per item
            db.rollback()
            results.append({"sku": item.sku, "ok": False, "error": str(getattr(exc, "detail", exc))})
    return {"results": results}


@open_router.get("/products")
def get_products(q: str = "", user: User = Depends(api_user), db: Session = Depends(db_session)):
    from ext.master import list_skus
    return list_skus(q, user, db)


@open_router.post("/inbound-orders", status_code=201)
def post_inbound(body: InboundIn, submit: bool = True, user: User = Depends(api_user), db: Session = Depends(db_session)):
    from ext.inbound import create_inbound, submit_inbound
    row = create_inbound(body, user, db)
    return submit_inbound(row["id"], user, db) if submit else row


@open_router.get("/inbound-orders/{asn_no}")
def get_inbound_by_no(asn_no: str, user: User = Depends(api_user), db: Session = Depends(db_session)):
    from ext.inbound import inbound_dict
    from ext.models import InboundOrder
    row = db.scalar(select(InboundOrder).where(InboundOrder.tenant_id == user.tenant_id, InboundOrder.client_code == user.client_code,
                                               InboundOrder.asn_no == asn_no.upper()))
    if row is None:
        bad(404, f"Inbound order {asn_no} not found")
    return inbound_dict(db, row, detail=True)


@open_router.post("/orders", status_code=201)
def post_order(body: OrderIn, user: User = Depends(api_user), db: Session = Depends(db_session)):
    from ext.outbound import create_order
    return create_order(body, user, db)


@open_router.post("/orders/batch")
def post_orders(body: OrderBatchIn, user: User = Depends(api_user), db: Session = Depends(db_session)):
    from ext.outbound import create_orders_batch
    return create_orders_batch(body, user, db)


@open_router.get("/orders/{external_ref}")
def get_order_by_ref(external_ref: str, user: User = Depends(api_user), db: Session = Depends(db_session)):
    from ext.outbound import order_view
    return order_view(db, _order_by_ref(db, user, external_ref), user)


@open_router.post("/orders/{external_ref}/cancel")
def cancel_by_ref(external_ref: str, body: CancelIn, user: User = Depends(api_user), db: Session = Depends(db_session)):
    from ext.outbound import cancel_order
    return cancel_order(_order_by_ref(db, user, external_ref).id, body, user, db)


@open_router.put("/orders/{external_ref}/address")
def address_by_ref(external_ref: str, body: AddressIn, user: User = Depends(api_user), db: Session = Depends(db_session)):
    from ext.outbound import update_address
    return update_address(_order_by_ref(db, user, external_ref).id, body, user, db)


@open_router.get("/orders/{external_ref}/tracking")
def tracking_by_ref(external_ref: str, user: User = Depends(api_user), db: Session = Depends(db_session)):
    from ext.models import TrackingEvent
    order = _order_by_ref(db, user, external_ref)
    out = []
    for p in db.scalars(select(Package).where(Package.order_id == order.id, Package.status != "voided")).all():
        events = db.scalars(select(TrackingEvent).where(TrackingEvent.package_id == p.id).order_by(TrackingEvent.at.desc())).all()
        out.append({"tracking_no": p.tracking_no, "carrier": p.carrier, "status": p.tracking_status or p.status,
                    "events": [as_dict(e, "at", "status", "description", "location") for e in events]})
    return {"order_ref": order.external_ref, "status": order.status, "parcels": out}


@open_router.get("/inventory")
def get_inventory(user: User = Depends(api_user), db: Session = Depends(db_session)):
    from ext.inventory import stock_snapshot
    return stock_snapshot("", user, db)


@open_router.post("/returns", status_code=201)
def post_return(body: ReturnIn, user: User = Depends(api_user), db: Session = Depends(db_session)):
    from ext.returns import create_return
    return create_return(body, user, db)


@open_router.get("/webhooks")
def api_list_webhooks(user: User = Depends(api_user), db: Session = Depends(db_session)):
    return list_webhooks(user, db)


@open_router.post("/webhooks", status_code=201)
def api_add_webhook(body: WebhookIn, user: User = Depends(api_user), db: Session = Depends(db_session)):
    return _create_webhook(db, user.tenant_id, user.client_code, body)
