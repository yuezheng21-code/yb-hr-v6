"""Carrier labels, open API + webhooks, and platform shop connections — external HTTP is replaced by
httpx.MockTransport so request shapes, idempotency, signatures and retries are verified offline."""
import base64
import hashlib
import hmac
import json
import os
import tempfile
import uuid
from urllib.parse import parse_qs, urlparse

if "DATABASE_URL" not in os.environ:
    _db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    _db.close()
    os.environ["DATABASE_URL"] = f"sqlite:///{_db.name}"
os.environ.setdefault("WMS_JWT_SECRET", "test-signing-secret-with-at-least-thirty-two-bytes")
os.environ.setdefault("WMS_ENCRYPTION_KEY", "xwzV7jz3fZ0y4S-PwWz4a5mC_BPM2Ry2fQbqE3mR9o0=")
os.environ["WMS_DISABLE_MONITOR"] = "1"

import httpx  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

import main  # noqa: E402
from ext import openapi, platforms, shipping  # noqa: E402
from ext.carriers import ADAPTERS, Address, CarrierError, Parcel, ShipmentRequest  # noqa: E402
from ext.models import LabelPurchase, Package, PlatformTask  # noqa: E402

SLUG = "integration-warehouse"
client = TestClient(main.app)
H: dict[str, dict] = {}
CALLS: list[httpx.Request] = []


def api(method, path, who="admin", expect=200, **kw):
    r = client.request(method, path, headers=H[who], **kw)
    assert r.status_code == expect, (method, path, r.status_code, r.text)
    return r.json() if r.content and r.headers.get("content-type", "").startswith("application/json") else r


def mock(handler):
    def wrapped(request: httpx.Request):
        CALLS.append(request)
        return handler(request)
    return httpx.Client(transport=httpx.MockTransport(wrapped))


def setup_module():
    main.Base.metadata.create_all(main.engine)
    with main.SessionLocal() as db:
        if not db.scalar(select(main.Tenant).where(main.Tenant.slug == SLUG)):
            tenant = main.Tenant(slug=SLUG, name="Integration WH")
            db.add(tenant)
            db.flush()
            for username, role, emp, code in [("admin", "admin", "", ""), ("worker", "worker", "W-1", ""),
                                              ("client", "client", "", "IC1"), ("client2", "client", "", "IC2")]:
                db.add(main.User(tenant_id=tenant.id, username=username, display_name=username,
                                 password_hash=main.pwd.hash("Password-123456!"), role=role, employee_no=emp, client_code=code))
            for code, zone in [("RCV-01", "receiving"), ("P-01", "pick"), ("QUAR-01", "quarantine")]:
                db.add(main.WarehouseLocation(tenant_id=tenant.id, code=code, name=code, zone_type=zone, capacity_units=0, pick_sequence=1))
            db.commit()
    for name in ("admin", "worker", "client", "client2"):
        r = client.post("/api/v1/auth/login", json={"tenant_slug": SLUG, "username": name, "password": "Password-123456!"})
        H[name] = {"Authorization": "Bearer " + r.json()["access_token"]}
    for code in ("IC1", "IC2"):
        api("POST", "/api/v2/clients", json={"code": code, "name": code}, expect=201)
        api("POST", f"/api/v2/clients/{code}/recharge", json={"amount_minor": 100000, "reference": "init"})
    api("PUT", "/api/v2/skus", "client", json={"sku": "IC-A", "title": "Becher", "weight_g": 300, "length_mm": 100, "width_mm": 100,
                                               "height_mm": 100, "declared_value_minor": 1500})
    api("PUT", "/api/v2/price-items", json={"fee_code": "outbound_order", "price_minor": 100})
    with main.SessionLocal() as db:
        tenant = db.scalar(select(main.Tenant).where(main.Tenant.slug == SLUG))
        sku = db.scalar(select(main.SKU).where(main.SKU.tenant_id == tenant.id, main.SKU.sku == "IC-A"))
        loc = db.scalar(select(main.WarehouseLocation).where(main.WarehouseLocation.tenant_id == tenant.id, main.WarehouseLocation.code == "P-01"))
        user = db.scalar(select(main.User).where(main.User.tenant_id == tenant.id, main.User.username == "admin"))
        from ext.common import stock_in
        stock_in(db, user, sku, loc, 100, lot_code="L1", action="receipt", doc_ref="seed")
        db.commit()


def _packing_order(ref: str, country: str = "DE", channel: str = "SBX") -> dict:
    o = api("POST", "/api/v2/orders", "client", expect=201, json={"external_ref": ref, "carrier_channel": channel, "ship_to_name": "Max Muster",
            "ship_to_street": "Hauptstraße 5", "ship_to_city": "Köln" if country == "DE" else "Zürich",
            "ship_to_zip": "50667" if country == "DE" else "8001", "ship_to_country": country, "lines": [{"sku": "IC-A", "quantity": 1}]})
    assert api("POST", f"/api/v2/orders/{o['id']}/release")["status"] == "ready_to_wave"
    wave = api("POST", "/api/v1/oms/waves", json={"order_ids": [o["id"]]}, expect=201)
    a = wave["allocations"][0]
    api("POST", f"/api/v2/waves/{wave['id']}/scan-pick", "worker", json={"event_id": uuid.uuid4().hex, "allocation_id": a["id"],
        "location_code": "P-01", "sku": "IC-A", "quantity": 1})
    api("POST", f"/api/v2/orders/{o['id']}/pack-scan", "worker", json={"event_id": uuid.uuid4().hex, "sku": "IC-A"})
    return o


def test_live_labels_with_sandbox_carrier():
    api("PUT", "/api/v2/carrier-accounts", json={"code": "SBX", "adapter": "sandbox", "markup_pct": 10,
        "sender": {"name": "Segen Lager", "street": "Lagerweg", "house_no": "1", "postal_code": "41460", "city": "Neuss", "country": "DE"}})
    acct = next(a for a in api("GET", "/api/v2/carrier-accounts") if a["code"] == "SBX")
    assert api("POST", f"/api/v2/carrier-accounts/{acct['id']}/test")["ok"]
    api("PUT", "/api/v2/carrier-channels", expect=422, json={"code": "SBX", "carrier": "dhl", "label_mode": "api"})  # no account
    api("PUT", "/api/v2/carrier-channels", json={"code": "SBX", "carrier": "dhl", "label_mode": "api", "account_id": acct["id"],
                                                 "service_code": "V01PAK", "label_format": "zpl", "countries": ""})
    o = _packing_order("IC-LIVE-1")
    api("POST", f"/api/v2/orders/{o['id']}/packages", "worker", expect=409, json={"tracking_no": "TYPED123", "weight_g": 400})
    packed = api("POST", f"/api/v2/orders/{o['id']}/packages", "worker", expect=201, json={"weight_g": 400})
    pkg = packed["packages"][0]
    assert pkg["tracking_no"].startswith("SBX") and packed["status"] == "packed"
    label = api("GET", f"/api/v2/packages/{pkg['id']}/label", "worker")
    assert label.text.startswith("^XA") and pkg["tracking_no"] in label.text
    postage = [f for f in api("GET", "/api/v2/fees", "client") if f["fee_code"] == "carrier_postage"]
    assert postage and postage[0]["amount_minor"] == 495                                # 4.50 + 10 %
    # repack voids the bought label at the carrier
    api("POST", f"/api/v2/orders/{o['id']}/repack")
    with main.SessionLocal() as db:
        assert db.scalar(select(LabelPurchase).where(LabelPurchase.reference == "IC-LIVE-1-1")).status == "voided"
    # non-EU parcels need customs data in the product master
    o2 = _packing_order("IC-LIVE-CH", country="CH")
    r = api("POST", f"/api/v2/orders/{o2['id']}/packages", "worker", expect=409, json={"weight_g": 400})
    assert "HS code" in r["detail"]


def test_label_purchase_is_reused_not_bought_twice():
    seen = []

    def handler(req):
        seen.append(json.loads(req.content))
        return httpx.Response(200, json={"data": {"tracking": "GEN0001", "label": "^XA^FDtest^FS^XZ", "id": "g-1"}})
    cfg = {"create": {"method": "POST", "url": "https://carrier.example/labels", "auth": "bearer",
                      "body": {"ref": "{{reference}}", "to": {"zip": "{{recipient.postal_code}}", "name": "{{recipient.name}}"},
                               "kg": "{{weight_kg}}"},
                      "map": {"tracking_no": "data.tracking", "label": "data.label", "label_encoding": "text", "carrier_shipment_id": "data.id"}}}
    api("PUT", "/api/v2/carrier-accounts", json={"code": "GEN", "adapter": "generic_rest", "credentials": {"token": "t0k"},
        "settings": {"config": json.dumps(cfg)},
        "sender": {"name": "Lager", "street": "Weg 1", "postal_code": "41460", "city": "Neuss", "country": "DE"}})
    acct = next(a for a in api("GET", "/api/v2/carrier-accounts") if a["code"] == "GEN")
    api("PUT", "/api/v2/carrier-channels", json={"code": "GEN", "carrier": "gen", "label_mode": "api", "account_id": acct["id"]})
    o = _packing_order("IC-GEN-1", channel="GEN")
    shipping.HTTP_CLIENT = mock(handler)
    try:
        with main.SessionLocal() as db:
            tenant = db.scalar(select(main.Tenant).where(main.Tenant.slug == SLUG))
            user = db.scalar(select(main.User).where(main.User.tenant_id == tenant.id, main.User.username == "worker"))
            order = db.get(main.OMSOrder, o["id"])
            channel = db.scalar(select(shipping.CarrierChannel).where(shipping.CarrierChannel.code == "GEN",
                                                                      shipping.CarrierChannel.tenant_id == user.tenant_id))
            first = shipping.buy_label(db, user, order, channel, "IC-GEN-1-1", Parcel(400))
            second = shipping.buy_label(db, user, order, channel, "IC-GEN-1-1", Parcel(400))
            assert first.id == second.id and first.tracking_no == "GEN0001"
        assert len(seen) == 1                                                         # carrier called once
        assert seen[0] == {"ref": "IC-GEN-1-1", "to": {"zip": "50667", "name": "Max Muster"}, "kg": 0.4}
        assert CALLS[-1].headers["Authorization"] == "Bearer t0k"
        packed = api("POST", f"/api/v2/orders/{o['id']}/packages", "worker", expect=201, json={"weight_g": 400})
        assert packed["packages"][0]["tracking_no"] == "GEN0001" and len(seen) == 1  # the bought label was reused
    finally:
        shipping.HTTP_CLIENT = None


SENDER = Address("Segen Lager", "Lagerweg 1", "Neuss", "41460", "DE", phone="0211", email="a@b.de")
RECIPIENT = Address("Max Muster", "Hauptstraße 5", "Köln", "50667", "DE", email="max@example.com")
REQ = ShipmentRequest("REF-1", "", SENDER, RECIPIENT, [Parcel(1200, 300, 200, 100)], label_format="pdf")
PDF = base64.b64encode(b"%PDF-1.4 label").decode()


def _carrier_handler(req: httpx.Request):
    u, p = req.url, req.url.path
    body = json.loads(req.content) if req.content and req.headers.get("content-type", "").startswith("application/") and req.method != "GET" \
        and b"=" not in req.content[:1] and req.content[:1] in (b"{", b"[") else {}
    if "oauth" in p or p.endswith("/token"):
        return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
    if u.host == "api-sandbox.dhl.com":
        sh = body["shipments"][0]
        assert sh["consignee"]["country"] == "DEU" and sh["consignee"]["addressStreet"] == "Hauptstraße" and sh["consignee"]["addressHouse"] == "5"
        assert sh["details"]["weight"] == {"uom": "g", "value": 1200} and req.headers["dhl-api-key"] == "k"
        return httpx.Response(200, json={"items": [{"shipmentNo": "00340434161094042557", "label": {"b64": PDF, "fileFormat": "PDF"}}]})
    if u.host == "wwwcie.ups.com":
        sr = body["ShipmentRequest"]["Shipment"]
        assert sr["Shipper"]["ShipperNumber"] == "A1B2C3" and sr["Package"][0]["PackageWeight"]["Weight"] == "1.2"
        return httpx.Response(200, json={"ShipmentResponse": {"ShipmentResults": {"ShipmentIdentificationNumber": "1Z999",
            "PackageResults": {"TrackingNumber": "1Z999AA10123456784", "ShippingLabel": {"GraphicImage": PDF}},
            "ShipmentCharges": {"TotalCharges": {"MonetaryValue": "7.90", "CurrencyCode": "EUR"}}}}})
    if u.host == "apis-sandbox.fedex.com":
        assert body["requestedShipment"]["recipients"][0]["address"]["postalCode"] == "50667"
        return httpx.Response(200, json={"output": {"transactionShipments": [{"masterTrackingNumber": "7946",
            "pieceResponses": [{"trackingNumber": "794699999999", "packageDocuments": [{"encodedLabel": PDF}]}]}]}})
    if u.host == "panel.sendcloud.sc":
        if p.endswith("/parcels"):
            assert body["parcel"]["house_number"] == "5" and body["parcel"]["shipment"] == {"id": 8}
            return httpx.Response(200, json={"parcel": {"id": 99, "tracking_number": "JVGL0001", "carrier": {"code": "dhl"}}})
        return httpx.Response(200, content=b"%PDF-1.4 sc")
    if u.host == "api.easypost.com":
        if p.endswith("/shipments"):
            return httpx.Response(200, json={"id": "shp_1", "rates": [{"id": "r1", "carrier": "UPS", "service": "Ground", "rate": "9.10", "currency": "USD"},
                                                                      {"id": "r2", "carrier": "USPS", "service": "Priority", "rate": "7.00"}]})
        if p.endswith("/buy"):
            assert body == {"rate": {"id": "r1"}}
            return httpx.Response(200, json={"tracking_code": "1ZEP", "postage_label": {"label_pdf_url": "https://files.example/l.pdf"}})
    if u.host == "files.example":
        return httpx.Response(200, content=b"%PDF-1.4 file")
    if u.host == "express.api.dhl.com":
        assert body["productCode"] == "P" and body["customerDetails"]["receiverDetails"]["postalAddress"]["countryCode"] == "DE"
        return httpx.Response(200, json={"shipmentTrackingNumber": "1234567890", "documents": [{"typeCode": "label", "content": PDF}],
                                         "shipmentCharges": [{"price": 25.5, "currency": "EUR"}]})
    if u.host == "gls.example":
        assert req.headers["content-type"] == "application/glsVersion1+json"
        return httpx.Response(200, json={"CreatedShipment": {"ParcelData": [{"TrackID": "ZZ1", "ParcelNumber": "51234"}],
                                                             "PrintData": [{"Data": PDF}]}})
    if u.host == "api-sandbox.postnl.nl":
        if "barcode" in p:
            return httpx.Response(200, json={"Barcode": "3SABCD1234567"})
        assert body["Shipments"][0]["Barcode"] == "3SABCD1234567"
        return httpx.Response(200, json={"ResponseShipments": [{"Barcode": "3SABCD1234567", "Labels": [{"Content": PDF}]}]})
    if u.host == "api.goshippo.com":
        return httpx.Response(200, json={"status": "SUCCESS", "object_id": "tx1", "tracking_number": "SH1", "label_url": "https://files.example/s.pdf",
                                         "rate": {"amount": "5.00", "currency": "EUR"}})
    if u.host == "ssapi.shipstation.com":
        return httpx.Response(200, json={"shipmentId": 7, "trackingNumber": "SS1", "labelData": PDF, "shipmentCost": 6.2})
    return httpx.Response(404, json={"error": f"unexpected {req.method} {u}"})


@pytest.mark.parametrize("code,creds,settings,service,tracking", [
    ("dhl_parcel_de", {"api_key": "k", "username": "u", "password": "p"}, {"billing_number": "33333333330102"}, "V01PAK", "00340434161094042557"),
    ("ups", {"client_id": "c", "client_secret": "s"}, {"account_number": "A1B2C3"}, "11", "1Z999AA10123456784"),
    ("fedex", {"client_id": "c", "client_secret": "s"}, {"account_number": "740561073"}, "FEDEX_REGIONAL_ECONOMY", "794699999999"),
    ("sendcloud", {"public_key": "a", "secret_key": "b"}, {}, "8", "JVGL0001"),
    ("easypost", {"api_key": "ek"}, {}, "UPS:Ground", "1ZEP"),
    ("dhl_express", {"username": "u", "password": "p"}, {"account_number": "123"}, "P", "1234567890"),
    ("gls", {"username": "u", "password": "p"}, {"base_url": "https://gls.example/backend/rs", "shipper_id": "276"}, "PARCEL", "51234"),
    ("postnl", {"api_key": "k"}, {"customer_code": "DEVC", "customer_number": "11223344"}, "3085", "3SABCD1234567"),
    ("shippo", {"api_token": "t"}, {"carrier_account": "ca1"}, "dhl_express_worldwide", "SH1"),
    ("shipstation", {"api_key": "k", "api_secret": "s"}, {}, "ups:ups_ground", "SS1"),
])
def test_carrier_adapters_request_and_parse(code, creds, settings, service, tracking):
    adapter = ADAPTERS[code](creds, settings, sandbox=True, client=mock(_carrier_handler))
    req = ShipmentRequest(**{**REQ.__dict__, "service": service})
    result = adapter.create_label(req)
    assert result.tracking_no == tracking and result.label_b64


def test_carrier_error_is_reported():
    adapter = ADAPTERS["dhl_parcel_de"]({"api_key": "k"}, {}, sandbox=True,
                                        client=mock(lambda r: httpx.Response(400, json={"detail": "Invalid postcode"})))
    with pytest.raises(CarrierError, match="Invalid postcode"):
        adapter.create_label(ShipmentRequest(**{**REQ.__dict__, "service": "V01PAK"}))


def test_open_api_and_signed_webhooks():
    key = api("POST", "/api/v2/api-keys", "client", expect=201, json={"name": "Lingxing"})["api_key"]
    other = api("POST", "/api/v2/api-keys", "client2", expect=201, json={"name": "own ERP"})["api_key"]
    k = {"X-Api-Key": key}
    assert client.get("/openapi/v1/ping").status_code == 401
    assert client.get("/openapi/v1/ping", headers={"X-Api-Key": "sgk_wrong"}).status_code == 401
    assert client.get("/openapi/v1/ping", headers=k).json()["client_code"] == "IC1"
    r = client.put("/openapi/v1/products", headers=k, json=[{"sku": "IC-API", "title": "via API", "weight_g": 100}, {"sku": ""}])
    assert r.status_code == 422                                                       # invalid item rejected by validation
    r = client.put("/openapi/v1/products", headers=k, json=[{"sku": "IC-API", "title": "via API", "weight_g": 100}])
    assert r.json()["results"][0]["ok"]
    hook = client.post("/openapi/v1/webhooks", headers=k, json={"url": "https://erp.example.com/hooks/segen", "events": ["order.created", "order.cancelled"]})
    assert hook.status_code == 201, hook.text
    secret = hook.json()["secret"]
    assert client.post("/openapi/v1/webhooks", headers=k, json={"url": "http://erp.example.com/x"}).status_code == 422
    assert client.post("/openapi/v1/webhooks", headers=k, json={"url": "https://127.0.0.1/x"}).status_code == 422
    order = client.post("/openapi/v1/orders", headers=k, json={"external_ref": "API-1", "ship_to_name": "A B", "ship_to_street": "Ring 3",
                        "ship_to_city": "Köln", "ship_to_zip": "50667", "ship_to_country": "DE", "lines": [{"sku": "IC-A", "quantity": 2}]})
    assert order.status_code == 201, order.text
    assert client.post("/openapi/v1/orders", headers=k, json={"external_ref": "API-1", "ship_to_name": "A B",
                       "lines": [{"sku": "IC-A", "quantity": 2}]}).json()["duplicate"] is True
    assert client.get("/openapi/v1/orders/API-1", headers={"X-Api-Key": other}).status_code == 404   # other client
    assert client.post("/openapi/v1/orders/API-1/cancel", headers=k, json={"reason": "buyer cancelled"}).json()["status"] == "cancelled"
    assert client.get("/openapi/v1/inventory", headers=k).status_code == 200
    received = []

    def handler(req):
        received.append(req)
        return httpx.Response(500 if len(received) == 1 else 200)
    openapi.HTTP_CLIENT = mock(handler)
    try:
        with main.SessionLocal() as db:
            tenant = db.scalar(select(main.Tenant).where(main.Tenant.slug == SLUG))
            first = openapi.deliver_webhooks(db, tenant.id)
            assert first["sent"] == 1                                                 # one failed (retry later), one sent
            d = db.scalars(select(openapi.WebhookDelivery).where(openapi.WebhookDelivery.tenant_id == tenant.id,   # other tests leave theirs in the same database
                                                                openapi.WebhookDelivery.status == "pending")).all()
            assert len(d) == 1 and d[0].attempts == 1 and d[0].response_code == 500
    finally:
        openapi.HTTP_CLIENT = None
    req = received[-1]
    expected = "sha256=" + hmac.new(secret.encode(), req.headers["X-Segen-Timestamp"].encode() + b"." + req.content, hashlib.sha256).hexdigest()
    assert req.headers["X-Segen-Signature"] == expected
    assert json.loads(received[0].content)["event"] in ("order.created", "order.cancelled")


def test_shopify_connection_import_and_tracking_push(monkeypatch):
    monkeypatch.setenv("WMS_PUBLIC_URL", "https://wms.example.com")
    conn = api("POST", "/api/v2/platform-connections", "client", expect=201, json={"platform": "shopify", "settings": {"shop": "teststore.myshopify.com"},
                                                                                   "credentials": {"client_id": "cid", "client_secret": "shh"}})
    url = api("POST", f"/api/v2/platform-connections/{conn['id']}/authorize", "client")["url"]
    q = parse_qs(urlparse(url).query)
    assert urlparse(url).netloc == "teststore.myshopify.com" and q["redirect_uri"] == ["https://wms.example.com/api/v2/platform-oauth/callback"]
    state = q["state"][0]
    params = {"code": "abc", "shop": "teststore.myshopify.com", "state": state, "timestamp": "1700000000"}
    params["hmac"] = hmac.new(b"shh", "&".join(f"{k}={v}" for k, v in sorted(params.items())).encode(), hashlib.sha256).hexdigest()
    pushed = []

    def handler(req):
        p = req.url.path
        if p.endswith("/oauth/access_token"):
            return httpx.Response(200, json={"access_token": "shpat_x"})
        if p.endswith("/orders.json"):
            assert req.headers["X-Shopify-Access-Token"] == "shpat_x"
            return httpx.Response(200, json={"orders": [
                {"id": 5001, "name": "#1001", "email": "b@x.de", "shipping_address": {"name": "Bea Buyer", "address1": "Allee 7", "city": "Bonn",
                 "zip": "53111", "country_code": "DE"}, "line_items": [{"id": 77, "sku": "IC-A", "quantity": 1}]},
                {"id": 5002, "name": "#1002", "shipping_address": {"name": "N", "address1": "X 1", "city": "Bonn", "zip": "53111", "country_code": "DE"},
                 "line_items": [{"id": 78, "sku": "", "quantity": 1}]}]})
        if p.endswith("/fulfillment_orders.json"):
            return httpx.Response(200, json={"fulfillment_orders": [{"id": 9, "status": "open"}]})
        if p.endswith("/fulfillments.json"):
            pushed.append(json.loads(req.content))
            return httpx.Response(201, json={"fulfillment": {"id": 1}})
        return httpx.Response(404)
    platforms.HTTP_CLIENT = mock(handler)
    try:
        bad_state = client.get("/api/v2/platform-oauth/callback", params={**params, "state": "x" * 30}, follow_redirects=False)
        assert "error=state" in bad_state.headers["location"]
        ok = client.get("/api/v2/platform-oauth/callback", params=params, follow_redirects=False)
        assert "connected=1" in ok.headers["location"]
        first = api("POST", f"/api/v2/platform-connections/{conn['id']}/sync", "client")
        assert first["created"] == 1 and first["failed"] == 1                        # line without SKU → exception, not a partial order
        assert api("POST", f"/api/v2/platform-connections/{conn['id']}/sync", "client")["duplicates"] == 1
        orders = [o for o in api("GET", "/api/v2/orders?q=SHOPIFY", "client") if o["external_ref"] == "SHOPIFY-#1001"]
        assert orders and orders[0]["ship_to_city"] == "Bonn"
        cats = {e["category"] for e in api("GET", "/api/v2/exceptions", "client")}
        assert "platform_sku_unmapped" in cats
        with main.SessionLocal() as db:
            order = db.get(main.OMSOrder, orders[0]["id"])
            assert order.platform_order_id == "5001"
            db.add(Package(tenant_id=order.tenant_id, order_id=order.id, package_no="p1", tracking_no="TRK1", carrier="dhl", status="handed_over"))
            platforms.queue_shipment_confirmation(db, order)
            db.commit()
            assert platforms.run_platform_tasks(db, order.tenant_id) == {"done": 1, "failed": 0}
            assert db.scalar(select(PlatformTask).where(PlatformTask.order_id == order.id)).status == "done"
        assert pushed[0]["fulfillment"]["tracking_info"] == {"number": "TRK1", "company": "DHL"}
    finally:
        platforms.HTTP_CLIENT = None


def test_key_based_platforms_and_signatures():
    seen = []

    def handler(req):
        seen.append(req)
        if req.url.host == "shop.example.com":
            return httpx.Response(200, json=[])
        return httpx.Response(404)
    platforms.HTTP_CLIENT = mock(handler)
    try:
        api("POST", "/api/v2/platform-connections", "client", expect=422, json={"platform": "woocommerce", "settings": {"site": "https://shop.example.com"}})
        conn = api("POST", "/api/v2/platform-connections", "client", expect=201, json={"platform": "woocommerce",
                   "settings": {"site": "https://shop.example.com"}, "credentials": {"consumer_key": "ck_1", "consumer_secret": "cs_1"}})
        assert conn["status"] == "active" and seen[-1].url.path == "/wp-json/wc/v3/orders"
        assert seen[-1].headers["Authorization"] == "Basic " + base64.b64encode(b"ck_1:cs_1").decode()
    finally:
        platforms.HTTP_CLIENT = None
    temu = platforms.TemuAdapter({"app_key": "k", "app_secret": "s", "access_token": "t"}, {})
    params = {"type": "bg.order.list.v2.get", "app_key": "k", "timestamp": 1, "pageSize": 1}
    flat = "".join(f"{k}{v}" for k, v in sorted(params.items()))
    assert temu.sign(params) == hashlib.md5(f"s{flat}s".encode()).hexdigest().upper()
    tt = platforms.TiktokAdapter({"app_key": "k", "app_secret": "s"}, {})
    expected = hmac.new(b"s", b"s/order/202309/orders/searchapp_keyktimestamp1{}s", hashlib.sha256).hexdigest()
    assert tt.sign("/order/202309/orders/search", {"app_key": "k", "timestamp": 1, "access_token": "x"}, "{}") == expected
