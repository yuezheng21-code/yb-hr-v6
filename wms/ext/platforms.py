"""Marketplace / shop connections (平台店铺授权): authorise a shop, pull its orders into the OMS, and
push shipment confirmations with tracking numbers back after carrier handover.

Platforms: Amazon (SP-API, MFN orders), Shopify, eBay, Walmart, TEMU, TikTok Shop, WooCommerce.
One adapter interface (authorize_url / exchange / fetch_orders / confirm_shipment); orders enter
through the same create_order logic as the portal and the open API, so address checks, SKU scoping,
duplicates and holds behave identically.

Error-proofing:
· OAuth ``state`` binds the callback to the connection that started it (and Shopify's HMAC is checked)
· imported orders are keyed by platform + platform order id, so re-polling never duplicates them
· platform SKUs that do not exist in the product master stop that order and raise a client
  exception (no silent partial orders)
· shipment confirmations are queued and retried with backoff; repeated failure is an exception
· tokens are stored encrypted and refreshed before they expire

App credentials (client id / secret of the developer app) come from the connection or from the
environment (``WMS_APP_<PLATFORM>_CLIENT_ID`` / ``_CLIENT_SECRET``); the OAuth redirect is
``<WMS_PUBLIC_URL>/api/v2/platform-oauth/callback``. Method names / API versions of TEMU and TikTok
Shop can be overridden in the connection settings when the platform changes them.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

import main
from main import OMSOrder, OMSOrderLine, User, current_user, db_session, require_roles, utcnow
from ext.common import as_dict, bad, client_scope, raise_exception
from ext.models import Package, PlatformConnection, PlatformTask

router = APIRouter(prefix="/api/v2", tags=["wms platforms"])
HTTP_CLIENT: Optional[httpx.Client] = None  # tests inject a mock transport
BACKOFF = [300, 900, 3600, 10800, 43200]
TIMEOUT = httpx.Timeout(30.0, connect=10.0)


class PlatformError(Exception):
    pass


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class PlatformAdapter:
    code = ""
    name = ""
    oauth = True
    credential_fields: list[str] = []  # fields the user enters (key-based platforms / own app)
    setting_fields: list[str] = []

    def __init__(self, creds: dict, settings: dict, client: Optional[httpx.Client] = None):
        self.creds, self.settings = creds, settings
        self.http = client or httpx.Client(timeout=TIMEOUT)
        self.changed = False  # creds were refreshed and must be saved

    def app(self, key: str) -> str:
        return self.creds.get(key) or os.getenv(f"WMS_APP_{self.code.upper()}_{key.upper()}", "")

    def _json(self, r: httpx.Response, what: str) -> Any:
        try:
            data = r.json()
        except ValueError:
            data = {"text": r.text[:500]}
        if r.status_code >= 400:
            raise PlatformError(f"{self.name} {what} failed ({r.status_code}): {json.dumps(data, ensure_ascii=False)[:500]}")
        return data

    def authorize_url(self, state: str, redirect_uri: str) -> str:
        raise PlatformError(f"{self.name} uses API keys; no authorisation link")

    def exchange(self, params: dict, redirect_uri: str) -> None:
        raise PlatformError(f"{self.name} uses API keys")

    def fetch_orders(self, since: datetime) -> list[dict]:
        raise NotImplementedError

    def confirm_shipment(self, order: dict, parcels: list[dict]) -> None:
        raise NotImplementedError

    def test(self) -> str:
        self.fetch_orders(datetime.now(timezone.utc) - timedelta(hours=1))
        return "ok"


def _addr(name="", street="", street2="", city="", zip_="", state="", country="", phone="", email="") -> dict:
    return {"ship_to_name": (name or "")[:160], "ship_to_street": " ".join(x for x in (street, street2) if x)[:200],
            "ship_to_city": city or "", "ship_to_zip": zip_ or "", "ship_to_state": state or "", "ship_to_country": (country or "").upper()[:2],
            "ship_to_phone": phone or "", "ship_to_email": email or ""}


# ── Shopify ──────────────────────────────────────────────────────────────────

class ShopifyAdapter(PlatformAdapter):
    code, name = "shopify", "Shopify"
    credential_fields = ["client_id", "client_secret"]
    setting_fields = ["shop"]  # mystore.myshopify.com
    API = "2024-10"
    SCOPES = "read_orders,write_fulfillments,read_merchant_managed_fulfillment_orders,write_merchant_managed_fulfillment_orders"

    @property
    def shop(self) -> str:
        shop = (self.settings.get("shop") or "").strip().lower().removeprefix("https://").rstrip("/")
        if not shop.endswith(".myshopify.com"):
            raise PlatformError("Shopify shop must be the *.myshopify.com domain")
        return shop

    def authorize_url(self, state: str, redirect_uri: str) -> str:
        return f"https://{self.shop}/admin/oauth/authorize?" + urlencode({"client_id": self.app("client_id"), "scope": self.SCOPES,
                                                                          "redirect_uri": redirect_uri, "state": state})

    def verify_hmac(self, params: dict) -> bool:
        given = params.get("hmac", "")
        msg = "&".join(f"{k}={v}" for k, v in sorted(params.items()) if k not in ("hmac", "signature"))
        return hmac.compare_digest(hmac.new(self.app("client_secret").encode(), msg.encode(), hashlib.sha256).hexdigest(), given)

    def exchange(self, params: dict, redirect_uri: str) -> None:
        if not self.verify_hmac(params):
            raise PlatformError("Shopify callback signature (hmac) is invalid")
        data = self._json(self.http.post(f"https://{self.shop}/admin/oauth/access_token", json={
            "client_id": self.app("client_id"), "client_secret": self.app("client_secret"), "code": params.get("code", "")}), "token")
        self.creds["access_token"], self.changed = data["access_token"], True

    def _h(self):
        return {"X-Shopify-Access-Token": self.creds.get("access_token", "")}

    def fetch_orders(self, since: datetime) -> list[dict]:
        data = self._json(self.http.get(f"https://{self.shop}/admin/api/{self.API}/orders.json", headers=self._h(), params={
            "status": "open", "fulfillment_status": "unfulfilled", "financial_status": "paid", "updated_at_min": _iso(since), "limit": 250}), "orders")
        out = []
        for o in data.get("orders", []):
            a = o.get("shipping_address") or {}
            out.append({"platform_order_id": str(o["id"]), "order_no": o.get("name", ""), **_addr(a.get("name"), a.get("address1"), a.get("address2"),
                        a.get("city"), a.get("zip"), a.get("province_code"), a.get("country_code"), a.get("phone"), o.get("email")),
                        "lines": [{"sku": li.get("sku") or "", "quantity": li.get("quantity", 0), "line_id": str(li.get("id"))}
                                  for li in o.get("line_items", []) if li.get("requires_shipping", True)]})
        return out

    def confirm_shipment(self, order: dict, parcels: list[dict]) -> None:
        fos = self._json(self.http.get(f"https://{self.shop}/admin/api/{self.API}/orders/{order['platform_order_id']}/fulfillment_orders.json",
                                       headers=self._h()), "fulfillment orders").get("fulfillment_orders", [])
        open_fos = [{"fulfillment_order_id": f["id"]} for f in fos if f.get("status") in ("open", "in_progress")]
        if not open_fos:
            return
        p = parcels[0]
        self._json(self.http.post(f"https://{self.shop}/admin/api/{self.API}/fulfillments.json", headers=self._h(), json={"fulfillment": {
            "line_items_by_fulfillment_order": open_fos, "notify_customer": True,
            "tracking_info": {"number": p["tracking_no"], "company": p["carrier"].upper()}}}), "fulfillment")


# ── Amazon SP-API ────────────────────────────────────────────────────────────

class AmazonAdapter(PlatformAdapter):
    """Seller-fulfilled (MFN) orders; FBA orders are fulfilled by Amazon and are not imported."""
    code, name = "amazon", "Amazon (SP-API)"
    credential_fields = ["client_id", "client_secret", "application_id"]
    setting_fields = ["region", "marketplace_ids", "seller_central_url"]
    ENDPOINTS = {"eu": "https://sellingpartnerapi-eu.amazon.com", "na": "https://sellingpartnerapi-na.amazon.com",
                 "fe": "https://sellingpartnerapi-fe.amazon.com"}

    @property
    def base(self) -> str:
        return self.ENDPOINTS.get(self.settings.get("region", "eu"), self.ENDPOINTS["eu"])

    def authorize_url(self, state: str, redirect_uri: str) -> str:
        sc = self.settings.get("seller_central_url") or "https://sellercentral-europe.amazon.com"
        q = {"application_id": self.app("application_id"), "state": state, "redirect_uri": redirect_uri}
        if self.settings.get("draft_app", True):
            q["version"] = "beta"
        return f"{sc}/apps/authorize/consent?" + urlencode(q)

    def _token(self, form: dict) -> None:
        data = self._json(self.http.post("https://api.amazon.com/auth/o2/token", data={**form, "client_id": self.app("client_id"),
                                         "client_secret": self.app("client_secret")}), "token")
        self.creds["access_token"] = data["access_token"]
        if data.get("refresh_token"):
            self.creds["refresh_token"] = data["refresh_token"]
        self.creds["expires_at"] = time.time() + int(data.get("expires_in", 3600)) - 120
        self.changed = True

    def exchange(self, params: dict, redirect_uri: str) -> None:
        self._token({"grant_type": "authorization_code", "code": params.get("spapi_oauth_code", ""), "redirect_uri": redirect_uri})
        self.creds["selling_partner_id"] = params.get("selling_partner_id", "")

    def _h(self) -> dict:
        if not self.creds.get("access_token") or time.time() > float(self.creds.get("expires_at", 0)):
            self._token({"grant_type": "refresh_token", "refresh_token": self.creds.get("refresh_token", "")})
        return {"x-amz-access-token": self.creds["access_token"]}

    def fetch_orders(self, since: datetime) -> list[dict]:
        markets = self.settings.get("marketplace_ids") or "A1PA6795UKMFR9"  # amazon.de
        data = self._json(self.http.get(f"{self.base}/orders/v0/orders", headers=self._h(), params={
            "MarketplaceIds": markets, "LastUpdatedAfter": _iso(since), "FulfillmentChannels": "MFN",
            "OrderStatuses": "Unshipped,PartiallyShipped"}), "orders")
        orders = (data.get("payload") or {}).get("Orders", [])
        if not orders:
            return []
        rdt = self._json(self.http.post(f"{self.base}/tokens/2021-03-01/restrictedDataToken", headers=self._h(), json={
            "restrictedResources": [{"method": "GET", "path": "/orders/v0/orders", "dataElements": ["shippingAddress", "buyerInfo"]}]}),
            "restricted data token")["restrictedDataToken"]
        detailed = {o["AmazonOrderId"]: o for o in (self._json(self.http.get(f"{self.base}/orders/v0/orders", headers={"x-amz-access-token": rdt},
                    params={"MarketplaceIds": markets, "AmazonOrderIds": ",".join(o["AmazonOrderId"] for o in orders[:50])}), "orders (PII)")
                    .get("payload") or {}).get("Orders", [])}
        out = []
        for o in orders[:50]:
            oid = o["AmazonOrderId"]
            full = detailed.get(oid, o)
            a = full.get("ShippingAddress") or {}
            items = self._json(self.http.get(f"{self.base}/orders/v0/orders/{oid}/orderItems", headers=self._h()), "order items")
            out.append({"platform_order_id": oid, "order_no": oid, "marketplace_id": o.get("MarketplaceId", ""),
                        **_addr(a.get("Name"), a.get("AddressLine1"), " ".join(x for x in (a.get("AddressLine2"), a.get("AddressLine3")) if x),
                                a.get("City"), a.get("PostalCode"), a.get("StateOrRegion"), a.get("CountryCode"), a.get("Phone"),
                                (full.get("BuyerInfo") or {}).get("BuyerEmail")),
                        "lines": [{"sku": i.get("SellerSKU", ""), "quantity": int(i.get("QuantityOrdered", 0)) - int(i.get("QuantityShipped", 0)),
                                   "line_id": i.get("OrderItemId", "")} for i in (items.get("payload") or {}).get("OrderItems", [])]})
        return out

    def confirm_shipment(self, order: dict, parcels: list[dict]) -> None:
        p = parcels[0]
        self._json(self.http.post(f"{self.base}/orders/v0/orders/{order['platform_order_id']}/shipmentConfirmation", headers=self._h(), json={
            "marketplaceId": order.get("marketplace_id") or (self.settings.get("marketplace_ids") or "A1PA6795UKMFR9").split(",")[0],
            "packageDetail": {"packageReferenceId": "1", "carrierCode": p["carrier"].upper(), "trackingNumber": p["tracking_no"],
                              "shipDate": _iso(datetime.now(timezone.utc)),
                              "orderItems": [{"orderItemId": li["line_id"], "quantity": li["quantity"]} for li in order["lines"]]}}),
            "shipment confirmation")


# ── eBay ─────────────────────────────────────────────────────────────────────

class EbayAdapter(PlatformAdapter):
    code, name = "ebay", "eBay"
    credential_fields = ["client_id", "client_secret", "ru_name"]
    SCOPE = "https://api.ebay.com/oauth/api_scope/sell.fulfillment"
    API = "https://api.ebay.com"

    def authorize_url(self, state: str, redirect_uri: str) -> str:
        return "https://auth.ebay.com/oauth2/authorize?" + urlencode({"client_id": self.app("client_id"), "redirect_uri": self.app("ru_name"),
                                                                      "response_type": "code", "scope": self.SCOPE, "state": state})

    def _token(self, form: dict) -> None:
        data = self._json(self.http.post(f"{self.API}/identity/v1/oauth2/token", data=form,
                                         auth=(self.app("client_id"), self.app("client_secret"))), "token")
        self.creds["access_token"] = data["access_token"]
        if data.get("refresh_token"):
            self.creds["refresh_token"] = data["refresh_token"]
        self.creds["expires_at"] = time.time() + int(data.get("expires_in", 7200)) - 120
        self.changed = True

    def exchange(self, params: dict, redirect_uri: str) -> None:
        self._token({"grant_type": "authorization_code", "code": params.get("code", ""), "redirect_uri": self.app("ru_name")})

    def _h(self) -> dict:
        if not self.creds.get("access_token") or time.time() > float(self.creds.get("expires_at", 0)):
            self._token({"grant_type": "refresh_token", "refresh_token": self.creds.get("refresh_token", ""), "scope": self.SCOPE})
        return {"Authorization": f"Bearer {self.creds['access_token']}"}

    def fetch_orders(self, since: datetime) -> list[dict]:
        flt = f"orderfulfillmentstatus:{{NOT_STARTED|IN_PROGRESS}},lastmodifieddate:[{_iso(since)}..]"
        data = self._json(self.http.get(f"{self.API}/sell/fulfillment/v1/order", headers=self._h(), params={"filter": flt, "limit": 200}), "orders")
        out = []
        for o in data.get("orders", []):
            ship = (((o.get("fulfillmentStartInstructions") or [{}])[0]).get("shippingStep") or {}).get("shipTo") or {}
            a = ship.get("contactAddress") or {}
            out.append({"platform_order_id": o["orderId"], "order_no": o["orderId"],
                        **_addr(ship.get("fullName"), a.get("addressLine1"), a.get("addressLine2"), a.get("city"), a.get("postalCode"),
                                a.get("stateOrProvince"), a.get("countryCode"), (ship.get("primaryPhone") or {}).get("phoneNumber"), ship.get("email")),
                        "lines": [{"sku": li.get("sku", ""), "quantity": li.get("quantity", 0), "line_id": li.get("lineItemId", "")}
                                  for li in o.get("lineItems", [])]})
        return out

    def confirm_shipment(self, order: dict, parcels: list[dict]) -> None:
        p = parcels[0]
        self._json(self.http.post(f"{self.API}/sell/fulfillment/v1/order/{order['platform_order_id']}/shipping_fulfillment", headers=self._h(),
                                  json={"lineItems": [{"lineItemId": li["line_id"], "quantity": li["quantity"]} for li in order["lines"]],
                                        "shippedDate": _iso(datetime.now(timezone.utc)).replace("Z", ".000Z"),
                                        "shippingCarrierCode": p["carrier"].upper(), "trackingNumber": p["tracking_no"]}), "fulfillment")


# ── Walmart ──────────────────────────────────────────────────────────────────

class WalmartAdapter(PlatformAdapter):
    code, name, oauth = "walmart", "Walmart Marketplace", False
    credential_fields = ["client_id", "client_secret"]
    API = "https://marketplace.walmartapis.com"

    def _h(self) -> dict:
        base = {"WM_SVC.NAME": "Walmart Marketplace", "WM_QOS.CORRELATION_ID": secrets.token_hex(8), "Accept": "application/json"}
        if not self.creds.get("access_token") or time.time() > float(self.creds.get("expires_at", 0)):
            data = self._json(self.http.post(f"{self.API}/v3/token", data={"grant_type": "client_credentials"}, headers=base,
                                             auth=(self.creds.get("client_id", ""), self.creds.get("client_secret", ""))), "token")
            self.creds["access_token"], self.creds["expires_at"], self.changed = data["access_token"], time.time() + int(data.get("expires_in", 900)) - 60, True
        return {**base, "WM_SEC.ACCESS_TOKEN": self.creds["access_token"]}

    def fetch_orders(self, since: datetime) -> list[dict]:
        data = self._json(self.http.get(f"{self.API}/v3/orders", headers=self._h(), params={"status": "Created", "createdStartDate": _iso(since),
                                                                                            "limit": 100}), "orders")
        out = []
        for o in ((data.get("list") or {}).get("elements") or {}).get("order", []):
            po = o["purchaseOrderId"]
            self._json(self.http.post(f"{self.API}/v3/orders/{po}/acknowledge", headers=self._h()), "acknowledge")
            info = o.get("shippingInfo") or {}
            a = info.get("postalAddress") or {}
            out.append({"platform_order_id": po, "order_no": o.get("customerOrderId", po),
                        **_addr(a.get("name"), a.get("address1"), a.get("address2"), a.get("city"), a.get("postalCode"), a.get("state"),
                                {"USA": "US"}.get(a.get("country", ""), a.get("country", "")[:2]), info.get("phone"), o.get("customerEmailId")),
                        "lines": [{"sku": (li.get("item") or {}).get("sku", ""), "quantity": int(float((li.get("orderLineQuantity") or {}).get("amount", 0))),
                                   "line_id": li.get("lineNumber", "")} for li in (o.get("orderLines") or {}).get("orderLine", [])]})
        return out

    def confirm_shipment(self, order: dict, parcels: list[dict]) -> None:
        p = parcels[0]
        ms = int(time.time() * 1000)
        lines = [{"lineNumber": li["line_id"], "orderLineStatuses": {"orderLineStatus": [{"status": "Shipped",
                  "statusQuantity": {"unitOfMeasurement": "EACH", "amount": str(li["quantity"])},
                  "trackingInfo": {"shipDateTime": ms, "carrierName": {"carrier": p["carrier"].upper()}, "methodCode": "Standard",
                                   "trackingNumber": p["tracking_no"]}}]}} for li in order["lines"]]
        self._json(self.http.post(f"{self.API}/v3/orders/{order['platform_order_id']}/shipping", headers={**self._h(), "Content-Type": "application/json"},
                                  json={"orderShipment": {"orderLines": {"orderLine": lines}}}), "ship")


# ── TEMU (Partner API) ───────────────────────────────────────────────────────

class TemuAdapter(PlatformAdapter):
    """Semi-managed (半托管) seller-shipped orders through the TEMU partner router. Method names are
    settings so they can follow TEMU's API updates without a release."""
    code, name, oauth = "temu", "TEMU", False
    credential_fields = ["app_key", "app_secret", "access_token"]
    setting_fields = ["router_url", "method_orders", "method_shipping_info", "method_ship"]
    DEFAULTS = {"router_url": "https://openapi-b-eu.temu.com/openapi/router", "method_orders": "bg.order.list.v2.get",
                "method_shipping_info": "bg.order.shippinginfo.v2.get", "method_ship": "bg.logistics.shipment.v2.confirm"}

    def _s(self, key: str) -> str:
        return self.settings.get(key) or self.DEFAULTS[key]

    def sign(self, params: dict) -> str:
        secret = self.creds.get("app_secret", "")
        flat = "".join(f"{k}{json.dumps(v, separators=(',', ':'), ensure_ascii=False) if isinstance(v, (dict, list)) else v}"
                       for k, v in sorted(params.items()) if k != "sign")
        return hashlib.md5(f"{secret}{flat}{secret}".encode()).hexdigest().upper()

    def call(self, method: str, **params) -> dict:
        body = {"type": method, "app_key": self.creds.get("app_key", ""), "access_token": self.creds.get("access_token", ""),
                "timestamp": int(time.time()), "data_type": "JSON", **params}
        body["sign"] = self.sign(body)
        data = self._json(self.http.post(self._s("router_url"), json=body), method)
        if not data.get("success", False):
            raise PlatformError(f"TEMU {method}: {data.get('errorMsg') or data.get('errorCode')}")
        return data.get("result") or {}

    def fetch_orders(self, since: datetime) -> list[dict]:
        result = self.call(self._s("method_orders"), pageNumber=1, pageSize=100, parentOrderStatus=2,
                           updateAtStart=int(since.timestamp()))
        out = []
        for item in result.get("pageItems", []):
            parent = (item.get("parentOrderMap") or {}).get("parentOrderSn", "")
            info = self.call(self._s("method_shipping_info"), parentOrderSn=parent)
            out.append({"platform_order_id": parent, "order_no": parent,
                        **_addr(info.get("receiptName"), info.get("addressLine1"), info.get("addressLine2"), info.get("regionName3") or info.get("city"),
                                info.get("postCode"), info.get("regionName2"), info.get("regionCode") or info.get("countryCode"), info.get("mobile"), info.get("mail")),
                        "lines": [{"sku": o.get("extCode") or o.get("outSkuSn") or "", "quantity": o.get("quantity", 0), "line_id": o.get("orderSn", "")}
                                  for o in item.get("orderList", [])]})
        return out

    def confirm_shipment(self, order: dict, parcels: list[dict]) -> None:
        p = parcels[0]
        self.call(self._s("method_ship"), sendType=0, shipmentRequestList=[{"parentOrderSn": order["platform_order_id"],
                  "orderSnList": [li["line_id"] for li in order["lines"]], "carrierName": p["carrier"].upper(), "trackingNumber": p["tracking_no"]}])

    def test(self) -> str:
        self.call(self._s("method_orders"), pageNumber=1, pageSize=1, parentOrderStatus=2)
        return "ok"


# ── TikTok Shop ──────────────────────────────────────────────────────────────

class TiktokAdapter(PlatformAdapter):
    code, name = "tiktok", "TikTok Shop"
    credential_fields = ["app_key", "app_secret", "service_id"]
    setting_fields = ["api_base", "shipping_provider_id"]
    API = "https://open-api.tiktokglobalshop.com"
    AUTH = "https://auth.tiktok-shops.com"

    def authorize_url(self, state: str, redirect_uri: str) -> str:
        return "https://services.tiktokshop.com/open/authorize?" + urlencode({"service_id": self.app("service_id"), "state": state})

    def _token(self, params: dict) -> None:
        data = self._json(self.http.get(f"{self.AUTH}/api/v2/token/get" if "auth_code" in params else f"{self.AUTH}/api/v2/token/refresh",
                                        params={"app_key": self.app("app_key"), "app_secret": self.app("app_secret"), **params}), "token")
        d = data.get("data") or {}
        if not d.get("access_token"):
            raise PlatformError(f"TikTok token: {data.get('message')}")
        self.creds.update(access_token=d["access_token"], refresh_token=d.get("refresh_token", ""),
                          expires_at=float(d.get("access_token_expire_in", time.time() + 3600)) - 300)
        self.changed = True

    def exchange(self, params: dict, redirect_uri: str) -> None:
        self._token({"auth_code": params.get("code", ""), "grant_type": "authorized_code"})
        shops = self.call("GET", "/authorization/202309/shops", with_shop=False)
        first = ((shops.get("data") or {}).get("shops") or [{}])[0]
        self.creds["shop_cipher"] = first.get("cipher", "")
        self.settings["shop_name"] = first.get("name", "")

    def sign(self, path: str, params: dict, body: str) -> str:
        secret = self.app("app_secret")
        flat = "".join(f"{k}{v}" for k, v in sorted(params.items()) if k not in ("sign", "access_token"))
        return hmac.new(secret.encode(), f"{secret}{path}{flat}{body}{secret}".encode(), hashlib.sha256).hexdigest()

    def call(self, method: str, path: str, body: Optional[dict] = None, with_shop: bool = True, **params) -> dict:
        if time.time() > float(self.creds.get("expires_at", 0)) and self.creds.get("refresh_token"):
            self._token({"refresh_token": self.creds["refresh_token"], "grant_type": "refresh_token"})
        q = {"app_key": self.app("app_key"), "timestamp": int(time.time()), **params}
        if with_shop:
            q["shop_cipher"] = self.creds.get("shop_cipher", "")
        raw = json.dumps(body, separators=(",", ":")) if body is not None else ""
        q["sign"] = self.sign(path, q, raw)
        base = self.settings.get("api_base") or self.API
        r = self.http.request(method, base + path, params=q, content=raw or None,
                              headers={"x-tts-access-token": self.creds.get("access_token", ""), "Content-Type": "application/json"})
        data = self._json(r, path)
        if data.get("code") not in (0, None):
            raise PlatformError(f"TikTok {path}: {data.get('message')}")
        return data

    def fetch_orders(self, since: datetime) -> list[dict]:
        data = self.call("POST", "/order/202309/orders/search", {"order_status": "AWAITING_SHIPMENT", "update_time_ge": int(since.timestamp())},
                         page_size=100)
        out = []
        for o in (data.get("data") or {}).get("orders", []):
            a = o.get("recipient_address") or {}
            districts = {d.get("address_level_name"): d.get("address_name") for d in a.get("district_info") or []}
            lines: dict[str, dict] = {}
            for li in o.get("line_items", []):  # TikTok lists one line item per unit
                row = lines.setdefault(li.get("seller_sku", ""), {"sku": li.get("seller_sku", ""), "quantity": 0, "line_id": "", "ids": []})
                row["quantity"] += 1
                row["ids"].append(li.get("id"))
            for row in lines.values():
                row["line_id"] = ",".join(row.pop("ids"))
            out.append({"platform_order_id": o["id"], "order_no": o["id"],
                        **_addr(a.get("name"), a.get("address_line1"), a.get("address_line2"), districts.get("City") or districts.get("city", ""),
                                a.get("postal_code"), districts.get("State") or districts.get("state", ""), a.get("region_code"), a.get("phone_number"),
                                o.get("buyer_email")), "lines": list(lines.values())})
        return out

    def confirm_shipment(self, order: dict, parcels: list[dict]) -> None:
        p = parcels[0]
        ids = [i for li in order["lines"] for i in li["line_id"].split(",") if i]
        self.call("POST", f"/fulfillment/202309/orders/{order['platform_order_id']}/packages",
                  {"order_line_item_ids": ids, "tracking_number": p["tracking_no"],
                   "shipping_provider_id": self.settings.get("shipping_provider_id", "")})


# ── WooCommerce ──────────────────────────────────────────────────────────────

class WooAdapter(PlatformAdapter):
    code, name, oauth = "woocommerce", "WooCommerce", False
    credential_fields = ["consumer_key", "consumer_secret"]
    setting_fields = ["site"]

    @property
    def base(self) -> str:
        site = (self.settings.get("site") or "").rstrip("/")
        if not site.startswith("https://"):
            raise PlatformError("WooCommerce site must be an https:// URL")
        return f"{site}/wp-json/wc/v3"

    def _auth(self):
        return (self.creds.get("consumer_key", ""), self.creds.get("consumer_secret", ""))

    def fetch_orders(self, since: datetime) -> list[dict]:
        data = self._json(self.http.get(f"{self.base}/orders", auth=self._auth(), params={"status": "processing", "modified_after": _iso(since),
                                                                                          "per_page": 100}), "orders")
        out = []
        for o in data:
            s = o.get("shipping") or {}
            name = " ".join(x for x in (s.get("first_name"), s.get("last_name")) if x) or s.get("company", "")
            out.append({"platform_order_id": str(o["id"]), "order_no": str(o.get("number", o["id"])),
                        **_addr(name, s.get("address_1"), s.get("address_2"), s.get("city"), s.get("postcode"), s.get("state"), s.get("country"),
                                s.get("phone") or (o.get("billing") or {}).get("phone"), (o.get("billing") or {}).get("email")),
                        "lines": [{"sku": li.get("sku", ""), "quantity": li.get("quantity", 0), "line_id": str(li.get("id"))} for li in o.get("line_items", [])]})
        return out

    def confirm_shipment(self, order: dict, parcels: list[dict]) -> None:
        note = "; ".join(f"{p['carrier'].upper()} {p['tracking_no']}" for p in parcels)
        self._json(self.http.post(f"{self.base}/orders/{order['platform_order_id']}/notes", auth=self._auth(),
                                  json={"note": f"Shipped: {note}", "customer_note": True}), "note")
        self._json(self.http.put(f"{self.base}/orders/{order['platform_order_id']}", auth=self._auth(), json={"status": "completed",
                   "meta_data": [{"key": "_tracking_number", "value": parcels[0]["tracking_no"]},
                                 {"key": "_tracking_provider", "value": parcels[0]["carrier"]}]}), "complete")


PLATFORMS: dict[str, type[PlatformAdapter]] = {a.code: a for a in (AmazonAdapter, ShopifyAdapter, EbayAdapter, WalmartAdapter, TemuAdapter,
                                                                    TiktokAdapter, WooAdapter)}


# ── service ──────────────────────────────────────────────────────────────────

def adapter_for(conn: PlatformConnection) -> PlatformAdapter:
    cls = PLATFORMS.get(conn.platform)
    if cls is None:
        raise PlatformError(f"Platform {conn.platform} is not available")
    creds = json.loads(main.decrypt_key(conn.credentials_enc) or "{}") if conn.credentials_enc else {}
    return cls(creds, json.loads(conn.settings_json or "{}"), client=HTTP_CLIENT)


def save_creds(conn: PlatformConnection, adapter: PlatformAdapter) -> None:
    conn.credentials_enc = main.encrypt_key(json.dumps(adapter.creds))
    conn.settings_json = json.dumps(adapter.settings)
    if adapter.creds.get("expires_at"):
        conn.token_expires_at = datetime.fromtimestamp(float(adapter.creds["expires_at"]), tz=timezone.utc)


def conn_dict(c: PlatformConnection) -> dict:
    d = as_dict(c)
    d.pop("credentials_enc", None)
    d.pop("oauth_state", None)
    d["settings"] = json.loads(c.settings_json or "{}")
    d.pop("settings_json", None)
    d["has_credentials"] = bool(c.credentials_enc)
    return d


def redirect_uri() -> str:
    return os.getenv("WMS_PUBLIC_URL", "").rstrip("/") + "/api/v2/platform-oauth/callback"


def import_orders(db: Session, conn: PlatformConnection, orders: list[dict]) -> dict:
    from ext.openapi import service_user
    from ext.outbound import OrderIn, create_order
    user = service_user(db, conn.tenant_id, conn.client_code, f"shop:{conn.id[:8]}")
    settings = json.loads(conn.settings_json or "{}")
    created = dup = failed = 0
    for o in orders:
        ref = f"{conn.platform.upper()}-{o['order_no'] or o['platform_order_id']}"[:160]
        lines = [li for li in o["lines"] if li["quantity"] > 0]
        missing = [li for li in lines if not li["sku"]]
        if not lines or missing:
            failed += 1
            raise_exception(db, conn.tenant_id, "platform_sku_unmapped", f"{ref}: line(s) without seller SKU – map the listing to a product",
                            dedupe_key=f"platform-sku:{conn.id}:{o['platform_order_id']}", ref_no=ref, client_code=conn.client_code, needs_client=True)
            db.commit()
            continue
        body = {"external_ref": ref, "client_code": conn.client_code, "order_type": "b2c", "channel": conn.platform,
                "carrier_channel": settings.get("default_channel", ""), **{k: o.get(k, "") for k in (
                    "ship_to_name", "ship_to_street", "ship_to_city", "ship_to_zip", "ship_to_state", "ship_to_country", "ship_to_phone", "ship_to_email")},
                "notes": f"{conn.platform} {conn.shop_name}".strip(), "lines": [{"sku": li["sku"], "quantity": li["quantity"]} for li in lines]}
        try:
            result = create_order(OrderIn(**body), user, db)
        except Exception as exc:  # noqa: BLE001 - one bad order must not stop the shop sync
            db.rollback()
            failed += 1
            raise_exception(db, conn.tenant_id, "platform_order_rejected", f"{ref}: {getattr(exc, 'detail', exc)}",
                            dedupe_key=f"platform-order:{conn.id}:{o['platform_order_id']}", ref_no=ref, client_code=conn.client_code,
                            needs_client=True)
            db.commit()
            continue
        if result.get("duplicate"):
            dup += 1
            continue
        order = db.get(OMSOrder, result["id"])
        order.source_connection_id, order.platform_order_id = conn.id, o["platform_order_id"]
        order.platform_meta = json.dumps({"platform_lines": lines, "marketplace_id": o.get("marketplace_id", "")})
        db.commit()
        created += 1
    return {"created": created, "duplicates": dup, "failed": failed}


def sync_connection(db: Session, conn: PlatformConnection) -> dict:
    adapter = adapter_for(conn)
    since = (main.as_utc(conn.last_sync_at) - timedelta(hours=1)) if conn.last_sync_at else utcnow() - timedelta(days=3)
    started = utcnow()
    try:
        orders = adapter.fetch_orders(since)
    except (PlatformError, httpx.HTTPError, KeyError) as exc:
        conn.status, conn.last_error = "error", str(exc)[:2000]
        if adapter.changed:
            save_creds(conn, adapter)
        raise_exception(db, conn.tenant_id, "platform_sync_failed", f"{conn.platform} {conn.shop_name}: {exc}"[:3000],
                        dedupe_key=f"platform-sync:{conn.id}:{started.date()}", client_code=conn.client_code, needs_client=True)
        db.commit()
        return {"error": str(exc)}
    if adapter.changed:
        save_creds(conn, adapter)
    conn.last_sync_at, conn.status, conn.last_error = started, "active", ""
    db.commit()
    result = import_orders(db, conn, orders)
    return {"fetched": len(orders), **result}


def queue_shipment_confirmation(db: Session, order: OMSOrder) -> None:
    if not order.source_connection_id or not main.own_stock_enabled(db, order.tenant_id):  # 0.10: no shop push outside own stock
        return
    if not db.scalar(select(PlatformTask.id).where(PlatformTask.connection_id == order.source_connection_id,
                                                   PlatformTask.kind == "confirm_shipment", PlatformTask.order_id == order.id)):
        db.add(PlatformTask(tenant_id=order.tenant_id, connection_id=order.source_connection_id, kind="confirm_shipment", order_id=order.id))


def run_platform_tasks(db: Session, tenant_id: str, limit: int = 100) -> dict:
    # 0.10: the seller shop channel is cut outside own stock — tasks queued before the switch are never pushed (they
    # stay as they are; every caller, the retry included, ends here)
    if not main.own_stock_enabled(db, tenant_id):
        return {"done": 0, "failed": 0, "skipped": "own_stock_off"}
    done = failed = 0
    for task in db.scalars(select(PlatformTask).where(PlatformTask.tenant_id == tenant_id, PlatformTask.status == "pending",
                                                      PlatformTask.next_attempt_at <= utcnow()).limit(limit)).all():
        conn = db.get(PlatformConnection, task.connection_id)
        order = db.get(OMSOrder, task.order_id)
        try:
            meta = json.loads(order.platform_meta or "{}")
        except ValueError:
            meta = {}
        lines = meta.get("platform_lines") or [{"sku": li.sku, "quantity": li.quantity, "line_id": ""} for li in
                                               db.scalars(select(OMSOrderLine).where(OMSOrderLine.order_id == order.id)).all()]
        parcels = [{"tracking_no": p.tracking_no, "carrier": p.carrier} for p in
                   db.scalars(select(Package).where(Package.order_id == order.id, Package.status != "voided")).all()]
        task.attempts += 1
        try:
            if not parcels:
                raise PlatformError("order has no parcels with tracking numbers")
            adapter = adapter_for(conn)
            adapter.confirm_shipment({"platform_order_id": order.platform_order_id, "lines": lines,
                                      "marketplace_id": meta.get("marketplace_id", "")}, parcels)
            if adapter.changed:
                save_creds(conn, adapter)
            task.status, task.last_error = "done", ""
            done += 1
        except (PlatformError, httpx.HTTPError, KeyError) as exc:
            task.last_error = str(exc)[:2000]
            if task.attempts > len(BACKOFF):
                task.status = "failed"
                failed += 1
                raise_exception(db, tenant_id, "platform_push_failed", f"{order.external_ref}: tracking could not be sent to "
                                f"{conn.platform}: {exc}"[:3000], dedupe_key=f"platform-push:{task.id}", ref_type="order", ref_id=order.id,
                                ref_no=order.external_ref, client_code=order.client_code, needs_client=True)
            else:
                task.next_attempt_at = utcnow() + timedelta(seconds=BACKOFF[task.attempts - 1])
        db.commit()
    return {"done": done, "failed": failed}


def sync_due(db: Session, tenant_id: str) -> None:
    if not main.own_stock_enabled(db, tenant_id):  # 0.10: no shop order pull / push outside own stock
        return
    for conn in db.scalars(select(PlatformConnection).where(PlatformConnection.tenant_id == tenant_id,
                                                            PlatformConnection.status.in_(["active", "error"]))).all():
        interval = int(json.loads(conn.settings_json or "{}").get("sync_minutes", 15))
        if not conn.last_sync_at or main.as_utc(conn.last_sync_at) < utcnow() - timedelta(minutes=interval):
            sync_connection(db, conn)
    run_platform_tasks(db, tenant_id)


# ── API ──────────────────────────────────────────────────────────────────────

@router.get("/platforms")
def list_platforms(user: User = Depends(current_user)):
    return [{"code": a.code, "name": a.name, "oauth": a.oauth, "credential_fields": a.credential_fields, "setting_fields": a.setting_fields}
            for a in PLATFORMS.values()]


class ConnectionIn(BaseModel):
    platform: str
    client_code: str = Field(default="", max_length=100)
    shop_name: str = Field(default="", max_length=160)
    region: str = Field(default="", max_length=40)
    credentials: dict[str, str] = Field(default_factory=dict)
    settings: dict = Field(default_factory=dict)


def _conn(db: Session, user: User, cid: str) -> PlatformConnection:
    conn = db.scalar(select(PlatformConnection).where(PlatformConnection.id == cid, PlatformConnection.tenant_id == user.tenant_id))
    if conn is None or (user.role == "client" and conn.client_code != user.client_code):
        bad(404, "Shop connection not found")
    return conn


@router.get("/platform-connections")
def list_connections(user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    stmt = select(PlatformConnection).where(PlatformConnection.tenant_id == user.tenant_id)
    if user.role == "client":
        stmt = stmt.where(PlatformConnection.client_code == user.client_code)
    out = []
    for c in db.scalars(stmt.order_by(PlatformConnection.created_at)).all():
        pending = db.scalars(select(PlatformTask).where(PlatformTask.connection_id == c.id, PlatformTask.status != "done")).all()
        out.append({**conn_dict(c), "push_pending": sum(t.status == "pending" for t in pending), "push_failed": sum(t.status == "failed" for t in pending)})
    return out


@router.post("/platform-connections", status_code=201)
def create_connection(body: ConnectionIn, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    if body.platform not in PLATFORMS:
        bad(422, f"Unknown platform; choose one of {', '.join(PLATFORMS)}")
    code = client_scope(user, body.client_code)
    if not code:
        bad(422, "client_code is required")
    cls = PLATFORMS[body.platform]
    conn = PlatformConnection(tenant_id=user.tenant_id, client_code=code, platform=body.platform, shop_name=body.shop_name or cls.name,
                              region=body.region, settings_json=json.dumps(body.settings),
                              credentials_enc=main.encrypt_key(json.dumps(body.credentials)) if body.credentials else "")
    db.add(conn)
    db.flush()
    if not cls.oauth:
        missing = [f for f in cls.credential_fields if not body.credentials.get(f)]
        if missing:
            bad(422, "Missing credentials: " + ", ".join(missing))
        adapter = adapter_for(conn)
        try:
            adapter.test()
        except (PlatformError, httpx.HTTPError) as exc:
            bad(409, f"Connection test failed: {exc}")
        save_creds(conn, adapter)
        conn.status = "active"
    db.commit()
    return conn_dict(conn)


@router.post("/platform-connections/{cid}/authorize")
def start_authorization(cid: str, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    conn = _conn(db, user, cid)
    adapter = adapter_for(conn)
    if not adapter.oauth:
        bad(409, f"{adapter.name} connects with API keys")
    if not os.getenv("WMS_PUBLIC_URL"):
        bad(409, "WMS_PUBLIC_URL is not configured; the platform cannot redirect back")
    conn.oauth_state = secrets.token_urlsafe(24)
    db.commit()
    try:
        return {"url": adapter.authorize_url(conn.oauth_state, redirect_uri())}
    except PlatformError as exc:
        bad(422, str(exc))


@router.get("/platform-oauth/callback", include_in_schema=False)
def oauth_callback(request: Request, db: Session = Depends(db_session)):
    params = dict(request.query_params)
    state = params.get("state", "")
    conn = db.scalar(select(PlatformConnection).where(PlatformConnection.oauth_state == state)) if len(state) >= 20 else None
    if conn is None:
        return RedirectResponse("/oms#shops?error=state", status_code=302)
    adapter = adapter_for(conn)
    try:
        adapter.exchange(params, redirect_uri())
    except (PlatformError, httpx.HTTPError, KeyError) as exc:
        conn.status, conn.last_error, conn.oauth_state = "error", str(exc)[:2000], ""
        db.commit()
        return RedirectResponse("/oms#shops?error=exchange", status_code=302)
    save_creds(conn, adapter)
    conn.status, conn.last_error, conn.oauth_state = "active", "", ""
    if adapter.settings.get("shop_name"):
        conn.shop_name = adapter.settings["shop_name"]
    db.commit()
    return RedirectResponse("/oms#shops?connected=1", status_code=302)


@router.post("/platform-connections/{cid}/sync")
def sync_now(cid: str, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    main.require_own_stock(db, user.tenant_id)  # 0.10: no shop pull / push outside own stock (like sync_due)
    conn = _conn(db, user, cid)
    if conn.status not in ("active", "error"):
        bad(409, "Authorise the shop first")
    result = sync_connection(db, conn)
    return {**result, "push": run_platform_tasks(db, user.tenant_id)}


class ConnSettingsIn(BaseModel):
    settings: dict = Field(default_factory=dict)
    credentials: dict[str, str] = Field(default_factory=dict)


@router.put("/platform-connections/{cid}")
def update_connection(cid: str, body: ConnSettingsIn, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    conn = _conn(db, user, cid)
    settings = {**json.loads(conn.settings_json or "{}"), **body.settings}
    conn.settings_json = json.dumps(settings)
    if body.credentials:
        creds = {**(json.loads(main.decrypt_key(conn.credentials_enc) or "{}") if conn.credentials_enc else {}), **body.credentials}
        conn.credentials_enc = main.encrypt_key(json.dumps(creds))
    db.commit()
    return conn_dict(conn)


@router.post("/platform-connections/{cid}/disable")
def disable_connection(cid: str, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    conn = _conn(db, user, cid)
    conn.status = "disabled"
    db.commit()
    return conn_dict(conn)


@router.post("/platform-tasks/{task_id}/retry")
def retry_task(task_id: str, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    main.require_own_stock(db, user.tenant_id)  # 0.10: no shop push outside own stock (like sync_now); the task is left as it is
    task = db.scalar(select(PlatformTask).where(PlatformTask.id == task_id, PlatformTask.tenant_id == user.tenant_id))
    if task is None:
        bad(404, "Task not found")
    _conn(db, user, task.connection_id)
    task.status, task.next_attempt_at, task.attempts = "pending", utcnow(), 0
    db.commit()
    return run_platform_tasks(db, user.tenant_id)
