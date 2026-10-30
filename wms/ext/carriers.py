"""Carrier integration (物流商面单实时下单).

Every carrier implements one interface — create_label / cancel / track (+ test) — on a normalised
shipment, so the pack station, handover and tracking never depend on a particular carrier.

Coverage strategy:
  · aggregators reach hundreds of carriers with one contract: Sendcloud (DHL, DPD, GLS, Hermes, UPS,
    PostNL, Colissimo, BRT, InPost …), EasyPost, Shippo, ShipStation
  · direct adapters for high-volume carriers: DHL Parcel DE, DHL Express (MyDHL), UPS, FedEx, GLS
    ShipIT, PostNL
  · ``generic_rest``: any other REST carrier configured by JSON templates (no code change)
  · ``sandbox``: built-in simulator for training and tests

The direct adapters follow the carriers' published API contracts; each needs the customer's
credentials and a first sandbox run before production use.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

import httpx

TIMEOUT = httpx.Timeout(30.0, connect=10.0)


class CarrierError(Exception):
    """A carrier rejected the request; ``message`` is shown to the packer."""


@dataclass
class Address:
    name: str
    street: str
    city: str
    postal_code: str
    country: str  # ISO 3166-1 alpha-2
    house_no: str = ""
    company: str = ""
    state: str = ""
    phone: str = ""
    email: str = ""

    def street_and_no(self) -> tuple[str, str]:
        if self.house_no:
            return self.street, self.house_no
        m = re.match(r"^(.*?)[\s,]+(\d+\s*[a-zA-Z]?(?:[-/]\d+[a-zA-Z]?)?)$", self.street.strip())
        return (m.group(1), m.group(2)) if m else (self.street, "")


@dataclass
class Parcel:
    weight_g: int
    length_mm: int = 0
    width_mm: int = 0
    height_mm: int = 0


@dataclass
class CustomsItem:
    description: str
    quantity: int
    value_minor: int
    weight_g: int
    hs_code: str = ""
    origin_country: str = ""
    sku: str = ""


@dataclass
class ShipmentRequest:
    reference: str  # our package number; used as the carrier reference / idempotency key
    service: str
    sender: Address
    recipient: Address
    parcels: list[Parcel]
    label_format: str = "pdf"  # pdf / zpl
    currency: str = "EUR"
    customs: list[CustomsItem] = field(default_factory=list)


@dataclass
class LabelResult:
    tracking_no: str
    label_format: str
    label_b64: str  # PDF / PNG as base64, ZPL as base64 of the text
    carrier_shipment_id: str = ""
    cost_minor: int = 0
    currency: str = ""
    tracking_url: str = ""
    carrier: str = ""


@dataclass
class TrackEvent:
    at: str
    status: str  # pre_transit / in_transit / out_for_delivery / delivered / exception / returned / unknown
    description: str
    location: str = ""


def _b64(data: bytes | str) -> str:
    return base64.b64encode(data.encode() if isinstance(data, str) else data).decode()


def _kg(g: int) -> float:
    return round(max(g, 1) / 1000, 3)


def _cm(mm: int) -> float:
    return round((mm or 0) / 10, 1)


def _status(text: str) -> str:
    t = (text or "").lower()
    for key, words in (("delivered", ("deliver", "zugestellt", "livr")), ("out_for_delivery", ("out for delivery", "out_for")),
                       ("returned", ("return",)), ("exception", ("exception", "fail", "error", "damage", "lost")),
                       ("pre_transit", ("pre_transit", "label", "manifest", "information received", "created")),
                       ("in_transit", ("transit", "processed", "arriv", "depart", "pick", "sort", "hub", "accepted"))):
        if any(w in t for w in words):
            return key
    return "unknown"


ISO3 = {"AT": "AUT", "BE": "BEL", "BG": "BGR", "CH": "CHE", "CN": "CHN", "CY": "CYP", "CZ": "CZE", "DE": "DEU", "DK": "DNK",
        "EE": "EST", "ES": "ESP", "FI": "FIN", "FR": "FRA", "GB": "GBR", "GR": "GRC", "HR": "HRV", "HU": "HUN", "IE": "IRL",
        "IT": "ITA", "LI": "LIE", "LT": "LTU", "LU": "LUX", "LV": "LVA", "MT": "MLT", "NL": "NLD", "NO": "NOR", "PL": "POL",
        "PT": "PRT", "RO": "ROU", "SE": "SWE", "SI": "SVN", "SK": "SVK", "US": "USA", "CA": "CAN", "AU": "AUS", "JP": "JPN",
        "TR": "TUR", "UA": "UKR", "RS": "SRB", "IS": "ISL", "MC": "MCO", "SM": "SMR", "AD": "AND", "HK": "HKG", "SG": "SGP"}


class CarrierAdapter:
    code = ""
    name = ""
    credential_fields: list[str] = []
    setting_fields: list[str] = []
    supports_cancel = True
    supports_tracking = True
    production_url = ""
    sandbox_url = ""

    def __init__(self, credentials: dict, settings: dict, sandbox: bool = True, client: Optional[httpx.Client] = None):
        self.cred, self.settings, self.sandbox = credentials or {}, settings or {}, sandbox
        self.http = client or httpx.Client(timeout=TIMEOUT)

    @property
    def base(self) -> str:
        return (self.settings.get("base_url") or (self.sandbox_url if self.sandbox else self.production_url)).rstrip("/")

    def _check(self, r: httpx.Response, what: str) -> Any:
        try:
            data = r.json()
        except ValueError:
            data = {"text": r.text[:500]}
        if r.status_code >= 400:
            raise CarrierError(f"{self.name} {what} failed ({r.status_code}): {self._error_text(data)}")
        return data

    @staticmethod
    def _error_text(data: Any) -> str:
        text = json.dumps(data, ensure_ascii=False) if not isinstance(data, str) else data
        return text[:600]

    def create_label(self, req: ShipmentRequest) -> LabelResult:
        raise NotImplementedError

    def cancel(self, label: LabelResult) -> None:
        raise CarrierError(f"{self.name}: cancellation is not available through the API; unused labels are not charged")

    def track(self, tracking_no: str, carrier_shipment_id: str = "") -> list[TrackEvent]:
        raise CarrierError(f"{self.name}: tracking is not available through this integration")

    def test(self) -> str:
        return "credentials stored (no test endpoint)"


# ── Sandbox ──────────────────────────────────────────────────────────────────

class SandboxAdapter(CarrierAdapter):
    code, name = "sandbox", "Sandbox (simulated carrier)"
    setting_fields = ["prefix"]

    def create_label(self, req: ShipmentRequest) -> LabelResult:
        if not req.recipient.postal_code or not req.recipient.city:
            raise CarrierError("Sandbox: recipient postcode and city are required")
        if sum(p.weight_g for p in req.parcels) > 31500:
            raise CarrierError("Sandbox: weight above 31.5 kg")
        digest = hashlib.sha256(req.reference.encode()).hexdigest().upper()
        tracking = f"{self.settings.get('prefix', 'SBX')}{int(digest[:12], 16) % 10**12:012d}"
        r = req.recipient
        zpl = (f"^XA^PW812^LL1218^FO40,40^A0N,40,40^FD{r.name[:38]}^FS^FO40,100^A0N,32,32^FD{r.street[:45]} {r.house_no}^FS"
               f"^FO40,145^A0N,32,32^FD{r.postal_code} {r.city[:30]} {r.country}^FS^FO40,230^A0N,28,28^FDSANDBOX {req.service}^FS"
               f"^FO40,300^BY3^BCN,200,Y,N,N^FD{tracking}^FS^XZ")
        if req.label_format == "zpl":
            data, fmt = _b64(zpl), "zpl"
        else:
            data, fmt = _b64(_tiny_pdf(f"SANDBOX {tracking} {r.name} {r.postal_code} {r.city}")), "pdf"
        return LabelResult(tracking, fmt, data, carrier_shipment_id=f"sbx-{digest[:16]}", cost_minor=450,
                           currency=req.currency, carrier="sandbox")

    def cancel(self, label: LabelResult) -> None:
        return None

    def track(self, tracking_no: str, carrier_shipment_id: str = "") -> list[TrackEvent]:
        now = datetime.now(timezone.utc).isoformat()
        return [TrackEvent(now, "in_transit", "Sandbox: parcel in transit")]

    def test(self) -> str:
        return "ok"


def _tiny_pdf(text: str) -> bytes:
    safe = re.sub(r"[()\\]", " ", text)[:80]
    stream = f"BT /F1 12 Tf 20 260 Td ({safe}) Tj ET".encode()
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 288 432] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length " + str(len(stream)).encode() + b" >>stream\n" + stream + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + o + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode() + b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    return out + f"trailer << /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()


# ── Aggregators ──────────────────────────────────────────────────────────────

class SendcloudAdapter(CarrierAdapter):
    """Sendcloud API v2 (parcels). ``service`` = Sendcloud shipping method id."""
    code, name = "sendcloud", "Sendcloud"
    credential_fields = ["public_key", "secret_key"]
    setting_fields = ["sender_address_id"]
    production_url = sandbox_url = "https://panel.sendcloud.sc/api/v2"

    def _auth(self):
        return (self.cred.get("public_key", ""), self.cred.get("secret_key", ""))

    def create_label(self, req: ShipmentRequest) -> LabelResult:
        r = req.recipient
        street, no = r.street_and_no()
        p = req.parcels[0]
        parcel = {"name": r.name, "company_name": r.company, "address": street, "house_number": no, "city": r.city,
                  "postal_code": r.postal_code, "country": r.country, "country_state": r.state or None, "telephone": r.phone,
                  "email": r.email, "weight": f"{_kg(p.weight_g):.3f}", "order_number": req.reference,
                  "external_reference": req.reference, "request_label": True, "shipment": {"id": int(req.service)},
                  "quantity": len(req.parcels)}
        if p.length_mm:
            parcel.update(length=_cm(p.length_mm), width=_cm(p.width_mm), height=_cm(p.height_mm))
        if self.settings.get("sender_address_id"):
            parcel["sender_address"] = int(self.settings["sender_address_id"])
        if req.customs:
            parcel["customs_shipment_type"] = 2
            parcel["parcel_items"] = [{"description": c.description, "quantity": c.quantity, "weight": f"{_kg(c.weight_g):.3f}",
                                       "value": f"{c.value_minor / 100:.2f}", "hs_code": c.hs_code,
                                       "origin_country": c.origin_country, "sku": c.sku} for c in req.customs]
        data = self._check(self.http.post(f"{self.base}/parcels", json={"parcel": parcel}, auth=self._auth()), "create parcel")
        out = data.get("parcel") or {}
        if not out.get("tracking_number"):
            raise CarrierError(f"Sendcloud returned no tracking number: {self._error_text(data)}")
        accept = "application/zpl" if req.label_format == "zpl" else "application/pdf"
        doc = self.http.get(f"{self.base}/parcels/{out['id']}/documents/label", params={"dpi": 203 if accept.endswith("zpl") else 72},
                            headers={"Accept": accept}, auth=self._auth())
        if doc.status_code >= 400:
            raise CarrierError(f"Sendcloud label download failed ({doc.status_code})")
        return LabelResult(out["tracking_number"], req.label_format, _b64(doc.content), carrier_shipment_id=str(out["id"]),
                           tracking_url=out.get("tracking_url", ""), carrier=(out.get("carrier") or {}).get("code", ""))

    def cancel(self, label: LabelResult) -> None:
        self._check(self.http.post(f"{self.base}/parcels/{label.carrier_shipment_id}/cancel", auth=self._auth()), "cancel")

    def track(self, tracking_no: str, carrier_shipment_id: str = "") -> list[TrackEvent]:
        data = self._check(self.http.get(f"{self.base}/parcels/{carrier_shipment_id}", auth=self._auth()), "tracking")
        st = (data.get("parcel") or {}).get("status") or {}
        return [TrackEvent(datetime.now(timezone.utc).isoformat(), _status(st.get("message", "")), st.get("message", ""))]

    def test(self) -> str:
        data = self._check(self.http.get(f"{self.base}/user", auth=self._auth()), "login")
        return "ok: " + str((data.get("user") or {}).get("username", ""))


class EasyPostAdapter(CarrierAdapter):
    """EasyPost. ``service`` = "CARRIER:Service" (e.g. "UPS:Ground"), or empty for the cheapest rate."""
    code, name = "easypost", "EasyPost"
    credential_fields = ["api_key"]
    production_url = sandbox_url = "https://api.easypost.com/v2"

    def _auth(self):
        return (self.cred.get("api_key", ""), "")

    @staticmethod
    def _addr(a: Address) -> dict:
        return {"name": a.name, "company": a.company, "street1": f"{a.street} {a.house_no}".strip(), "city": a.city,
                "state": a.state, "zip": a.postal_code, "country": a.country, "phone": a.phone, "email": a.email}

    def create_label(self, req: ShipmentRequest) -> LabelResult:
        p = req.parcels[0]
        body = {"shipment": {"to_address": self._addr(req.recipient), "from_address": self._addr(req.sender),
                             "parcel": {"weight": round(p.weight_g / 28.3495, 1), **({"length": round(p.length_mm / 25.4, 1),
                                        "width": round(p.width_mm / 25.4, 1), "height": round(p.height_mm / 25.4, 1)} if p.length_mm else {})},
                             "reference": req.reference, "options": {"label_format": "ZPL" if req.label_format == "zpl" else "PDF"}}}
        if req.customs:
            body["shipment"]["customs_info"] = {"customs_certify": True, "customs_signer": req.sender.name, "contents_type": "merchandise",
                "customs_items": [{"description": c.description, "quantity": c.quantity, "value": c.value_minor / 100,
                                   "weight": round(c.weight_g / 28.3495, 1), "hs_tariff_number": c.hs_code,
                                   "origin_country": c.origin_country} for c in req.customs]}
        shipment = self._check(self.http.post(f"{self.base}/shipments", json=body, auth=self._auth()), "create shipment")
        rates = shipment.get("rates") or []
        if req.service:
            carrier, _, service = req.service.partition(":")
            rates = [x for x in rates if x.get("carrier", "").lower() == carrier.lower() and (not service or x.get("service") == service)]
        if not rates:
            raise CarrierError(f"EasyPost: no rate for service {req.service or 'any'}")
        rate = min(rates, key=lambda x: float(x.get("rate", 1e9)))
        bought = self._check(self.http.post(f"{self.base}/shipments/{shipment['id']}/buy", json={"rate": {"id": rate["id"]}},
                                            auth=self._auth()), "buy label")
        lbl = bought.get("postage_label") or {}
        url = lbl.get("label_zpl_url") if req.label_format == "zpl" else (lbl.get("label_pdf_url") or lbl.get("label_url"))
        if not url:
            conv = self._check(self.http.get(f"{self.base}/shipments/{shipment['id']}/label",
                                             params={"file_format": "ZPL" if req.label_format == "zpl" else "PDF"}, auth=self._auth()), "label")
            lbl = conv.get("postage_label") or {}
            url = lbl.get("label_zpl_url") or lbl.get("label_pdf_url")
        content = self.http.get(url).content
        return LabelResult(bought.get("tracking_code", ""), req.label_format, _b64(content), carrier_shipment_id=shipment["id"],
                           cost_minor=int(round(float(rate.get("rate", 0)) * 100)), currency=rate.get("currency", ""),
                           tracking_url=(bought.get("tracker") or {}).get("public_url", ""), carrier=rate.get("carrier", ""))

    def cancel(self, label: LabelResult) -> None:
        self._check(self.http.post(f"{self.base}/shipments/{label.carrier_shipment_id}/refund", auth=self._auth()), "refund")

    def track(self, tracking_no: str, carrier_shipment_id: str = "") -> list[TrackEvent]:
        data = self._check(self.http.get(f"{self.base}/shipments/{carrier_shipment_id}", auth=self._auth()), "tracking")
        details = (data.get("tracker") or {}).get("tracking_details") or []
        return [TrackEvent(d.get("datetime", ""), _status(d.get("status", "")), d.get("message", ""),
                           ((d.get("tracking_location") or {}).get("city") or "")) for d in details]

    def test(self) -> str:
        self._check(self.http.get(f"{self.base}/addresses", params={"page_size": 1}, auth=self._auth()), "login")
        return "ok"


class ShippoAdapter(CarrierAdapter):
    """Shippo. Settings ``carrier_account`` (object id); ``service`` = service level token."""
    code, name = "shippo", "Shippo"
    credential_fields = ["api_token"]
    setting_fields = ["carrier_account"]
    production_url = sandbox_url = "https://api.goshippo.com"

    def _h(self):
        return {"Authorization": f"ShippoToken {self.cred.get('api_token', '')}"}

    @staticmethod
    def _addr(a: Address) -> dict:
        return {"name": a.name, "company": a.company, "street1": a.street, "street_no": a.house_no, "city": a.city,
                "state": a.state, "zip": a.postal_code, "country": a.country, "phone": a.phone, "email": a.email}

    def create_label(self, req: ShipmentRequest) -> LabelResult:
        parcels = [{"length": _cm(p.length_mm) or 10, "width": _cm(p.width_mm) or 10, "height": _cm(p.height_mm) or 5,
                    "distance_unit": "cm", "weight": p.weight_g, "mass_unit": "g"} for p in req.parcels]
        body = {"shipment": {"address_from": self._addr(req.sender), "address_to": self._addr(req.recipient), "parcels": parcels},
                "carrier_account": self.settings.get("carrier_account", ""), "servicelevel_token": req.service,
                "label_file_type": "ZPLII" if req.label_format == "zpl" else "PDF_4x6", "metadata": req.reference, "async": False}
        data = self._check(self.http.post(f"{self.base}/transactions", json=body, headers=self._h()), "create label")
        if data.get("status") != "SUCCESS":
            raise CarrierError("Shippo: " + "; ".join(m.get("text", "") for m in data.get("messages") or []) or "label failed")
        content = self.http.get(data["label_url"]).content
        rate = data.get("rate") or {}
        return LabelResult(data.get("tracking_number", ""), req.label_format, _b64(content), carrier_shipment_id=data["object_id"],
                           cost_minor=int(round(float(rate.get("amount", 0) or 0) * 100)) if isinstance(rate, dict) else 0,
                           currency=rate.get("currency", "") if isinstance(rate, dict) else "",
                           tracking_url=data.get("tracking_url_provider", ""))

    def cancel(self, label: LabelResult) -> None:
        self._check(self.http.post(f"{self.base}/refunds", json={"transaction": label.carrier_shipment_id}, headers=self._h()), "refund")

    def track(self, tracking_no: str, carrier_shipment_id: str = "") -> list[TrackEvent]:
        carrier = self.settings.get("carrier_token", "")
        data = self._check(self.http.get(f"{self.base}/tracks/{carrier}/{tracking_no}", headers=self._h()), "tracking")
        return [TrackEvent(h.get("status_date", ""), _status(h.get("status", "")), h.get("status_details", ""),
                           ((h.get("location") or {}).get("city") or "")) for h in data.get("tracking_history") or []]


class ShipStationAdapter(CarrierAdapter):
    """ShipStation v1. ``service`` = "carrierCode:serviceCode"."""
    code, name = "shipstation", "ShipStation"
    credential_fields = ["api_key", "api_secret"]
    production_url = sandbox_url = "https://ssapi.shipstation.com"
    supports_tracking = False

    def _auth(self):
        return (self.cred.get("api_key", ""), self.cred.get("api_secret", ""))

    @staticmethod
    def _addr(a: Address) -> dict:
        return {"name": a.name, "company": a.company, "street1": f"{a.street} {a.house_no}".strip(), "city": a.city,
                "state": a.state, "postalCode": a.postal_code, "country": a.country, "phone": a.phone}

    def create_label(self, req: ShipmentRequest) -> LabelResult:
        carrier, _, service = req.service.partition(":")
        p = req.parcels[0]
        body = {"carrierCode": carrier, "serviceCode": service, "packageCode": "package", "confirmation": "none",
                "shipDate": datetime.now(timezone.utc).date().isoformat(), "weight": {"value": p.weight_g, "units": "grams"},
                "shipFrom": self._addr(req.sender), "shipTo": self._addr(req.recipient), "testLabel": self.sandbox}
        if p.length_mm:
            body["dimensions"] = {"units": "centimeters", "length": _cm(p.length_mm), "width": _cm(p.width_mm), "height": _cm(p.height_mm)}
        data = self._check(self.http.post(f"{self.base}/shipments/createlabel", json=body, auth=self._auth()), "create label")
        return LabelResult(data.get("trackingNumber", ""), "pdf", data.get("labelData", ""), carrier_shipment_id=str(data.get("shipmentId", "")),
                           cost_minor=int(round(float(data.get("shipmentCost", 0) or 0) * 100)), currency="USD", carrier=carrier)

    def cancel(self, label: LabelResult) -> None:
        data = self._check(self.http.post(f"{self.base}/shipments/voidlabel", json={"shipmentId": int(label.carrier_shipment_id)},
                                          auth=self._auth()), "void")
        if not data.get("approved"):
            raise CarrierError("ShipStation refused to void the label: " + str(data.get("message", "")))


# ── Direct carriers ──────────────────────────────────────────────────────────

class DhlParcelDeAdapter(CarrierAdapter):
    """DHL Parcel DE Shipping API v2 (Paket, Warenpost, Europaket …). ``service`` = product, e.g. V01PAK."""
    code, name = "dhl_parcel_de", "DHL Paket (DE)"
    credential_fields = ["api_key", "username", "password"]
    setting_fields = ["billing_number", "profile"]
    production_url = "https://api-eu.dhl.com/parcel/de/shipping/v2"
    sandbox_url = "https://api-sandbox.dhl.com/parcel/de/shipping/v2"

    def _kw(self):
        return {"headers": {"dhl-api-key": self.cred.get("api_key", ""), "Accept": "application/json"},
                "auth": (self.cred.get("username", ""), self.cred.get("password", ""))}

    @staticmethod
    def _addr(a: Address) -> dict:
        street, no = a.street_and_no()
        if a.country not in ISO3:
            raise CarrierError(f"DHL Parcel DE: country {a.country} is not mapped")
        out = {"name1": a.company or a.name, "addressStreet": street, "addressHouse": no, "postalCode": a.postal_code,
               "city": a.city, "country": ISO3[a.country]}
        if a.company:
            out["name2"] = a.name
        if a.email:
            out["email"] = a.email
        if a.phone:
            out["phone"] = a.phone
        return out

    def create_label(self, req: ShipmentRequest) -> LabelResult:
        p = req.parcels[0]
        shipment = {"product": req.service or "V01PAK", "billingNumber": self.settings.get("billing_number", ""),
                    "refNo": req.reference[:35].ljust(8, "0"), "shipper": self._addr(req.sender), "consignee": self._addr(req.recipient),
                    "details": {"weight": {"uom": "g", "value": p.weight_g}}}
        if p.length_mm:
            shipment["details"]["dim"] = {"uom": "mm", "length": p.length_mm, "width": p.width_mm, "height": p.height_mm}
        params = {"includeDocs": "include", "docFormat": "ZPL2" if req.label_format == "zpl" else "PDF"}
        body = {"profile": self.settings.get("profile") or "STANDARD_GRUPPENPROFIL", "shipments": [shipment]}
        data = self._check(self.http.post(f"{self.base}/orders", params=params, json=body, **self._kw()), "create shipment")
        item = (data.get("items") or [{}])[0]
        if not item.get("shipmentNo"):
            raise CarrierError("DHL: " + "; ".join(m.get("validationMessage", "") for m in item.get("validationMessages") or []) or "no shipment")
        label = item.get("label") or {}
        return LabelResult(item["shipmentNo"], "zpl" if label.get("fileFormat", "").upper().startswith("ZPL") else "pdf",
                           label.get("b64", ""), carrier_shipment_id=item["shipmentNo"], carrier="dhl")

    def cancel(self, label: LabelResult) -> None:
        self._check(self.http.delete(f"{self.base}/orders", params={"shipment": label.carrier_shipment_id,
                                     "profile": self.settings.get("profile") or "STANDARD_GRUPPENPROFIL"}, **self._kw()), "cancel")

    def track(self, tracking_no: str, carrier_shipment_id: str = "") -> list[TrackEvent]:
        r = self.http.get("https://api-eu.dhl.com/track/shipments", params={"trackingNumber": tracking_no},
                          headers={"DHL-API-Key": self.cred.get("api_key", "")})
        data = self._check(r, "tracking")
        events = ((data.get("shipments") or [{}])[0]).get("events") or []
        return [TrackEvent(e.get("timestamp", ""), _status(e.get("statusCode") or e.get("status", "")), e.get("description", ""),
                           ((e.get("location") or {}).get("address") or {}).get("addressLocality", "")) for e in events]

    def test(self) -> str:
        self._check(self.http.get(self.base + "/", **self._kw()), "version")
        return "ok"


class DhlExpressAdapter(CarrierAdapter):
    """MyDHL API (DHL Express). ``service`` = product code, e.g. P (worldwide), U (Europe), N (domestic)."""
    code, name = "dhl_express", "DHL Express (MyDHL)"
    credential_fields = ["username", "password"]
    setting_fields = ["account_number"]
    production_url = "https://express.api.dhl.com/mydhlapi"
    sandbox_url = "https://express.api.dhl.com/mydhlapi/test"

    def _auth(self):
        return (self.cred.get("username", ""), self.cred.get("password", ""))

    @staticmethod
    def _party(a: Address) -> dict:
        return {"postalAddress": {"postalCode": a.postal_code, "cityName": a.city, "countryCode": a.country,
                                  "addressLine1": f"{a.street} {a.house_no}".strip(), **({"provinceCode": a.state} if a.state else {})},
                "contactInformation": {"phone": a.phone or "0", "companyName": a.company or a.name, "fullName": a.name,
                                       **({"email": a.email} if a.email else {})}}

    def create_label(self, req: ShipmentRequest) -> LabelResult:
        when = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S GMT+00:00")
        body = {"plannedShippingDateAndTime": when, "pickup": {"isRequested": False}, "productCode": req.service or "P",
                "accounts": [{"typeCode": "shipper", "number": self.settings.get("account_number", "")}],
                "outputImageProperties": {"encodingFormat": "zpl" if req.label_format == "zpl" else "pdf",
                                          "imageOptions": [{"typeCode": "label", "templateName": "ECOM26_84_001"}]},
                "customerDetails": {"shipperDetails": self._party(req.sender), "receiverDetails": self._party(req.recipient)},
                "customerReferences": [{"value": req.reference[:35], "typeCode": "CU"}],
                "content": {"packages": [{"weight": _kg(p.weight_g), "dimensions": {"length": _cm(p.length_mm) or 10,
                            "width": _cm(p.width_mm) or 10, "height": _cm(p.height_mm) or 5}} for p in req.parcels],
                            "isCustomsDeclarable": bool(req.customs), "description": (req.customs[0].description if req.customs else "Goods")[:70],
                            "incoterm": "DAP", "unitOfMeasurement": "metric",
                            **({"declaredValue": sum(c.value_minor * c.quantity for c in req.customs) / 100,
                                "declaredValueCurrency": req.currency,
                                "exportDeclaration": {"lineItems": [{"number": i + 1, "description": c.description, "price": c.value_minor / 100,
                                    "quantity": {"value": c.quantity, "unitOfMeasurement": "PCS"}, "commodityCodes": [{"typeCode": "outbound", "value": c.hs_code}],
                                    "manufacturerCountry": c.origin_country, "weight": {"netValue": _kg(c.weight_g), "grossValue": _kg(c.weight_g)}}
                                    for i, c in enumerate(req.customs)]}} if req.customs else {})}}
        data = self._check(self.http.post(f"{self.base}/shipments", json=body, auth=self._auth()), "create shipment")
        doc = next((d for d in data.get("documents") or [] if d.get("typeCode") == "label"), (data.get("documents") or [{}])[0])
        charge = (data.get("shipmentCharges") or [{}])[0]
        return LabelResult(data.get("shipmentTrackingNumber", ""), req.label_format, doc.get("content", ""),
                           carrier_shipment_id=data.get("shipmentTrackingNumber", ""), cost_minor=int(round(float(charge.get("price", 0) or 0) * 100)),
                           currency=charge.get("currency", ""), tracking_url=data.get("trackingUrl", ""), carrier="dhl_express")

    def track(self, tracking_no: str, carrier_shipment_id: str = "") -> list[TrackEvent]:
        data = self._check(self.http.get(f"{self.base}/shipments/{tracking_no}/tracking", auth=self._auth()), "tracking")
        events = ((data.get("shipments") or [{}])[0]).get("events") or []
        return [TrackEvent(f"{e.get('date', '')}T{e.get('time', '')}", _status(e.get("description", "")), e.get("description", ""),
                           ((e.get("serviceArea") or [{}])[0]).get("description", "")) for e in events]


class _OAuthMixin:
    _token: str = ""

    def _bearer(self) -> dict:
        if not self._token:
            self._token = self._fetch_token()
        return {"Authorization": f"Bearer {self._token}"}


class UpsAdapter(_OAuthMixin, CarrierAdapter):
    """UPS REST (OAuth client credentials). ``service`` = UPS service code, e.g. 11 Standard, 65 Saver."""
    code, name = "ups", "UPS"
    credential_fields = ["client_id", "client_secret"]
    setting_fields = ["account_number"]
    production_url = "https://onlinetools.ups.com"
    sandbox_url = "https://wwwcie.ups.com"

    def _fetch_token(self) -> str:
        data = self._check(self.http.post(f"{self.base}/security/v1/oauth/token", data={"grant_type": "client_credentials"},
                                          auth=(self.cred.get("client_id", ""), self.cred.get("client_secret", ""))), "login")
        return data.get("access_token", "")

    @staticmethod
    def _party(a: Address, number: str = "") -> dict:
        out = {"Name": (a.company or a.name)[:35], "AttentionName": a.name[:35], "Phone": {"Number": a.phone or "0"},
               "Address": {"AddressLine": [f"{a.street} {a.house_no}".strip()], "City": a.city, "PostalCode": a.postal_code,
                           "CountryCode": a.country, **({"StateProvinceCode": a.state} if a.state else {})}}
        if number:
            out["ShipperNumber"] = number
        return out

    def create_label(self, req: ShipmentRequest) -> LabelResult:
        acct = self.settings.get("account_number", "")
        pkgs = [{"Packaging": {"Code": "02"}, "PackageWeight": {"UnitOfMeasurement": {"Code": "KGS"}, "Weight": f"{_kg(p.weight_g)}"},
                 **({"Dimensions": {"UnitOfMeasurement": {"Code": "CM"}, "Length": f"{_cm(p.length_mm)}", "Width": f"{_cm(p.width_mm)}",
                                    "Height": f"{_cm(p.height_mm)}"}} if p.length_mm else {})} for p in req.parcels]
        body = {"ShipmentRequest": {"Request": {"RequestOption": "nonvalidate", "TransactionReference": {"CustomerContext": req.reference}},
                "Shipment": {"Description": "Goods", "Shipper": self._party(req.sender, acct), "ShipFrom": self._party(req.sender),
                             "ShipTo": self._party(req.recipient), "Service": {"Code": req.service or "11"}, "Package": pkgs,
                             "PaymentInformation": {"ShipmentCharge": {"Type": "01", "BillShipper": {"AccountNumber": acct}}},
                             "ReferenceNumber": {"Value": req.reference[:35]}},
                "LabelSpecification": {"LabelImageFormat": {"Code": "ZPL" if req.label_format == "zpl" else "GIF"},
                                       "LabelStockSize": {"Height": "6", "Width": "4"}}}}
        data = self._check(self.http.post(f"{self.base}/api/shipments/v2409/ship", json=body,
                                          headers={**self._bearer(), "transId": req.reference[:32], "transactionSrc": "segen-wms"}), "ship")
        res = data["ShipmentResponse"]["ShipmentResults"]
        pkg = res["PackageResults"][0] if isinstance(res["PackageResults"], list) else res["PackageResults"]
        total = (res.get("ShipmentCharges") or {}).get("TotalCharges") or {}
        return LabelResult(pkg["TrackingNumber"], "zpl" if req.label_format == "zpl" else "gif", pkg["ShippingLabel"]["GraphicImage"],
                           carrier_shipment_id=res.get("ShipmentIdentificationNumber", ""),
                           cost_minor=int(round(float(total.get("MonetaryValue", 0) or 0) * 100)), currency=total.get("CurrencyCode", ""), carrier="ups")

    def cancel(self, label: LabelResult) -> None:
        self._check(self.http.delete(f"{self.base}/api/shipments/v2409/void/cancel/{label.carrier_shipment_id}",
                                     headers={**self._bearer(), "transId": label.carrier_shipment_id[:32], "transactionSrc": "segen-wms"}), "void")

    def track(self, tracking_no: str, carrier_shipment_id: str = "") -> list[TrackEvent]:
        data = self._check(self.http.get(f"{self.base}/api/track/v1/details/{tracking_no}",
                                         headers={**self._bearer(), "transId": tracking_no[:32], "transactionSrc": "segen-wms"}), "tracking")
        pkg = ((((data.get("trackResponse") or {}).get("shipment") or [{}])[0]).get("package") or [{}])[0]
        return [TrackEvent(f"{a.get('date', '')} {a.get('time', '')}", _status((a.get("status") or {}).get("description", "")),
                           (a.get("status") or {}).get("description", ""), (((a.get("location") or {}).get("address") or {}).get("city", "")))
                for a in pkg.get("activity") or []]

    def test(self) -> str:
        self._fetch_token()
        return "ok"


class FedexAdapter(_OAuthMixin, CarrierAdapter):
    """FedEx REST. ``service`` = serviceType, e.g. FEDEX_REGIONAL_ECONOMY, INTERNATIONAL_PRIORITY."""
    code, name = "fedex", "FedEx"
    credential_fields = ["client_id", "client_secret"]
    setting_fields = ["account_number"]
    production_url = "https://apis.fedex.com"
    sandbox_url = "https://apis-sandbox.fedex.com"

    def _fetch_token(self) -> str:
        data = self._check(self.http.post(f"{self.base}/oauth/token", data={"grant_type": "client_credentials",
                           "client_id": self.cred.get("client_id", ""), "client_secret": self.cred.get("client_secret", "")}), "login")
        return data.get("access_token", "")

    @staticmethod
    def _party(a: Address) -> dict:
        return {"contact": {"personName": a.name, "companyName": a.company, "phoneNumber": a.phone or "0", "emailAddress": a.email},
                "address": {"streetLines": [f"{a.street} {a.house_no}".strip()], "city": a.city, "postalCode": a.postal_code,
                            "countryCode": a.country, **({"stateOrProvinceCode": a.state} if a.state else {})}}

    def create_label(self, req: ShipmentRequest) -> LabelResult:
        acct = self.settings.get("account_number", "")
        items = [{"weight": {"units": "KG", "value": _kg(p.weight_g)},
                  **({"dimensions": {"length": int(_cm(p.length_mm)), "width": int(_cm(p.width_mm)), "height": int(_cm(p.height_mm)),
                                     "units": "CM"}} if p.length_mm else {}),
                  "customerReferences": [{"customerReferenceType": "CUSTOMER_REFERENCE", "value": req.reference[:30]}]} for p in req.parcels]
        body = {"labelResponseOptions": "LABEL", "accountNumber": {"value": acct},
                "requestedShipment": {"shipper": self._party(req.sender), "recipients": [self._party(req.recipient)],
                                      "pickupType": "DROPOFF_AT_FEDEX_LOCATION", "serviceType": req.service or "FEDEX_REGIONAL_ECONOMY",
                                      "packagingType": "YOUR_PACKAGING", "shippingChargesPayment": {"paymentType": "SENDER"},
                                      "labelSpecification": {"imageType": "ZPLII" if req.label_format == "zpl" else "PDF",
                                                             "labelStockType": "STOCK_4X6"}, "requestedPackageLineItems": items}}
        if req.customs:
            body["requestedShipment"]["customsClearanceDetail"] = {"dutiesPayment": {"paymentType": "RECIPIENT"}, "commodities": [
                {"description": c.description, "quantity": c.quantity, "quantityUnits": "PCS", "countryOfManufacture": c.origin_country,
                 "harmonizedCode": c.hs_code, "weight": {"units": "KG", "value": _kg(c.weight_g)},
                 "unitPrice": {"amount": c.value_minor / 100, "currency": req.currency},
                 "customsValue": {"amount": c.value_minor * c.quantity / 100, "currency": req.currency}} for c in req.customs]}
        data = self._check(self.http.post(f"{self.base}/ship/v1/shipments", json=body, headers=self._bearer()), "ship")
        ship = data["output"]["transactionShipments"][0]
        piece = ship["pieceResponses"][0]
        doc = (piece.get("packageDocuments") or [{}])[0]
        return LabelResult(piece.get("trackingNumber") or ship.get("masterTrackingNumber", ""), req.label_format,
                           doc.get("encodedLabel", ""), carrier_shipment_id=ship.get("masterTrackingNumber", ""), carrier="fedex")

    def cancel(self, label: LabelResult) -> None:
        self._check(self.http.put(f"{self.base}/ship/v1/shipments/cancel", json={"accountNumber": {"value": self.settings.get("account_number", "")},
                                  "trackingNumber": label.tracking_no}, headers=self._bearer()), "cancel")

    def track(self, tracking_no: str, carrier_shipment_id: str = "") -> list[TrackEvent]:
        data = self._check(self.http.post(f"{self.base}/track/v1/trackingnumbers", json={"includeDetailedScans": True,
                           "trackingInfo": [{"trackingNumberInfo": {"trackingNumber": tracking_no}}]}, headers=self._bearer()), "tracking")
        res = ((((data.get("output") or {}).get("completeTrackResults") or [{}])[0]).get("trackResults") or [{}])[0]
        return [TrackEvent(s.get("date", ""), _status(s.get("eventDescription", "")), s.get("eventDescription", ""),
                           ((s.get("scanLocation") or {}).get("city") or "")) for s in res.get("scanEvents") or []]


class GlsAdapter(CarrierAdapter):
    """GLS ShipIT REST. Settings: ``base_url`` (customer-specific), ``shipper_id``; ``service`` = Product (PARCEL/EXPRESS)."""
    code, name = "gls", "GLS (ShipIT)"
    credential_fields = ["username", "password"]
    setting_fields = ["base_url", "shipper_id"]
    supports_tracking = False
    MT = "application/glsVersion1+json"

    def create_label(self, req: ShipmentRequest) -> LabelResult:
        if not self.base:
            raise CarrierError("GLS: set the ShipIT base URL of your GLS contract")
        r = req.recipient
        street, no = r.street_and_no()
        body = {"Shipment": {"ShipperID": self.settings.get("shipper_id", ""), "Product": req.service or "PARCEL",
                             "ShipmentReference": [req.reference[:40]],
                             "Consignee": {"Address": {"Name1": r.company or r.name, "Name2": r.name if r.company else "",
                                                       "CountryCode": r.country, "ZIPCode": r.postal_code, "City": r.city,
                                                       "Street": street, "StreetNumber": no, "eMail": r.email, "MobilePhoneNumber": r.phone}},
                             "ShipmentUnit": [{"Weight": f"{_kg(p.weight_g)}"} for p in req.parcels]},
                "PrintingOptions": {"ReturnLabels": {"TemplateSet": "NONE", "LabelFormat": "ZEBRA" if req.label_format == "zpl" else "PDF"}}}
        data = self._check(self.http.post(f"{self.base}/shipments", json=body, auth=(self.cred.get("username", ""), self.cred.get("password", "")),
                                          headers={"Content-Type": self.MT, "Accept": self.MT}), "create shipment")
        created = data.get("CreatedShipment") or {}
        parcel = (created.get("ParcelData") or [{}])[0]
        doc = (created.get("PrintData") or [{}])[0]
        return LabelResult(parcel.get("ParcelNumber") or parcel.get("TrackID", ""), req.label_format, doc.get("Data", ""),
                           carrier_shipment_id=parcel.get("TrackID", ""), carrier="gls")

    def cancel(self, label: LabelResult) -> None:
        self._check(self.http.post(f"{self.base}/shipments/cancel/{label.carrier_shipment_id}",
                                   auth=(self.cred.get("username", ""), self.cred.get("password", "")),
                                   headers={"Content-Type": self.MT, "Accept": self.MT}), "cancel")


class PostNlAdapter(CarrierAdapter):
    """PostNL Shipment API v2.2 (barcode + label in one call with confirm=true). ``service`` = product code, e.g. 3085."""
    code, name = "postnl", "PostNL"
    credential_fields = ["api_key"]
    setting_fields = ["customer_code", "customer_number", "collection_location"]
    production_url = "https://api.postnl.nl"
    sandbox_url = "https://api-sandbox.postnl.nl"

    def _h(self):
        return {"apikey": self.cred.get("api_key", ""), "Accept": "application/json"}

    def create_label(self, req: ShipmentRequest) -> LabelResult:
        cc, cn = self.settings.get("customer_code", ""), self.settings.get("customer_number", "")
        bc = self._check(self.http.get(f"{self.base}/shipment/v1_1/barcode", params={"CustomerCode": cc, "CustomerNumber": cn,
                         "Type": "3S", "Serie": "000000000-999999999"}, headers=self._h()), "barcode")
        barcode = bc.get("Barcode", "")
        r, s = req.recipient, req.sender
        street, no = r.street_and_no()
        sstreet, sno = s.street_and_no()
        body = {"Customer": {"CustomerCode": cc, "CustomerNumber": cn, "CollectionLocation": self.settings.get("collection_location", ""),
                             "Address": {"AddressType": "02", "CompanyName": s.company or s.name, "Street": sstreet, "HouseNr": sno,
                                         "Zipcode": s.postal_code, "City": s.city, "Countrycode": s.country}},
                "Message": {"MessageID": req.reference[:12], "MessageTimeStamp": datetime.now().strftime("%d-%m-%Y %H:%M:%S"),
                            "Printertype": "Zebra|Generic ZPL II 200 dpi" if req.label_format == "zpl" else "GraphicFile|PDF"},
                "Shipments": [{"Addresses": [{"AddressType": "01", "FirstName": "", "Name": r.name, "CompanyName": r.company,
                                              "Street": street, "HouseNr": no, "Zipcode": r.postal_code, "City": r.city, "Countrycode": r.country}],
                               "Barcode": barcode, "Dimension": {"Weight": req.parcels[0].weight_g}, "ProductCodeDelivery": req.service or "3085",
                               "Reference": req.reference[:35], "Contacts": [{"ContactType": "01", "Email": r.email, "SMSNr": r.phone}]}]}
        data = self._check(self.http.post(f"{self.base}/shipment/v2_2/label", params={"confirm": "true"}, json=body, headers=self._h()), "label")
        ship = (data.get("ResponseShipments") or [{}])[0]
        lbl = (ship.get("Labels") or [{}])[0]
        return LabelResult(ship.get("Barcode", barcode), req.label_format, lbl.get("Content", ""), carrier_shipment_id=barcode, carrier="postnl")

    def track(self, tracking_no: str, carrier_shipment_id: str = "") -> list[TrackEvent]:
        data = self._check(self.http.get(f"{self.base}/shipment/v2/status/barcode/{tracking_no}", headers=self._h()), "tracking")
        st = ((data.get("CurrentStatus") or {}).get("Shipment") or {}).get("Status") or {}
        return [TrackEvent(st.get("TimeStamp", ""), _status(st.get("StatusDescription", "")), st.get("StatusDescription", ""))]


# ── Generic REST (configured, no code) ──────────────────────────────────────

def _path(data: Any, path: str) -> Any:
    """Tiny JSON path: ``a.b[0].c``."""
    cur = data
    for part in re.findall(r"[^.\[\]]+|\[\d+\]", path or ""):
        if cur is None:
            return None
        if part.startswith("["):
            idx = int(part[1:-1])
            cur = cur[idx] if isinstance(cur, list) and len(cur) > idx else None
        else:
            cur = cur.get(part) if isinstance(cur, dict) else None
    return cur


def _render(template: Any, ctx: dict) -> Any:
    """Replace ``{{a.b}}`` placeholders; a value that is exactly one placeholder keeps its type."""
    if isinstance(template, dict):
        return {k: _render(v, ctx) for k, v in template.items()}
    if isinstance(template, list):
        return [_render(v, ctx) for v in template]
    if isinstance(template, str):
        whole = re.fullmatch(r"\{\{\s*([\w.\[\]]+)\s*\}\}", template)
        if whole:
            return _path(ctx, whole.group(1))
        return re.sub(r"\{\{\s*([\w.\[\]]+)\s*\}\}", lambda m: str(_path(ctx, m.group(1)) if _path(ctx, m.group(1)) is not None else ""), template)
    return template


class GenericRestAdapter(CarrierAdapter):
    """Any REST carrier, configured in the account settings (``config`` JSON):
    {"create": {"method": "POST", "url": "https://…/labels", "headers": {...}, "auth": "basic|bearer|none",
                "body": {... "{{recipient.postal_code}}" ...},
                "map": {"tracking_no": "data.tracking", "label": "data.label", "label_encoding": "base64|text|url",
                        "carrier_shipment_id": "data.id", "cost": "data.price"}},
     "cancel": {"method": "DELETE", "url": "https://…/labels/{{carrier_shipment_id}}"},
     "track": {"method": "GET", "url": "https://…/track/{{tracking_no}}", "map": {"events": "events", "at": "time",
               "status": "status", "description": "text"}}}
    Placeholders see: reference, service, sender.*, recipient.*, parcels[0].*, weight_kg, label_format, credentials.*"""
    code, name = "generic_rest", "Generic REST (configured)"
    credential_fields = ["username", "password", "token"]
    setting_fields = ["config"]

    def _cfg(self, op: str) -> dict:
        cfg = self.settings.get("config")
        cfg = json.loads(cfg) if isinstance(cfg, str) and cfg else (cfg or {})
        if op not in cfg:
            raise CarrierError(f"Generic carrier: '{op}' is not configured")
        return cfg[op]

    def _call(self, op: str, ctx: dict) -> Any:
        c = self._cfg(op)
        ctx = {**ctx, "credentials": self.cred}
        kw: dict = {"headers": _render(c.get("headers") or {}, ctx)}
        if c.get("auth") == "basic":
            kw["auth"] = (self.cred.get("username", ""), self.cred.get("password", ""))
        elif c.get("auth") == "bearer":
            kw["headers"]["Authorization"] = f"Bearer {self.cred.get('token', '')}"
        if "body" in c:
            kw["json"] = _render(c["body"], ctx)
        r = self.http.request(c.get("method", "POST"), _render(c["url"], ctx), **kw)
        return self._check(r, op)

    def create_label(self, req: ShipmentRequest) -> LabelResult:
        ctx = asdict(req)
        ctx["weight_kg"] = _kg(sum(p.weight_g for p in req.parcels))
        data = self._call("create", ctx)
        m = self._cfg("create").get("map") or {}
        tracking = _path(data, m.get("tracking_no", "tracking_no"))
        label = _path(data, m.get("label", "label")) or ""
        enc = m.get("label_encoding", "base64")
        if enc == "url":
            label = _b64(self.http.get(label).content)
        elif enc == "text":
            label = _b64(label)
        if not tracking:
            raise CarrierError(f"Generic carrier returned no tracking number: {self._error_text(data)}")
        cost = _path(data, m["cost"]) if m.get("cost") else 0
        return LabelResult(str(tracking), req.label_format, label, carrier_shipment_id=str(_path(data, m.get("carrier_shipment_id", "id")) or ""),
                           cost_minor=int(round(float(cost or 0) * 100)))

    def cancel(self, label: LabelResult) -> None:
        self._call("cancel", asdict(label))

    def track(self, tracking_no: str, carrier_shipment_id: str = "") -> list[TrackEvent]:
        data = self._call("track", {"tracking_no": tracking_no, "carrier_shipment_id": carrier_shipment_id})
        m = self._cfg("track").get("map") or {}
        return [TrackEvent(str(_path(e, m.get("at", "at")) or ""), _status(str(_path(e, m.get("status", "status")) or "")),
                           str(_path(e, m.get("description", "description")) or "")) for e in (_path(data, m.get("events", "events")) or [])]


ADAPTERS: dict[str, type[CarrierAdapter]] = {a.code: a for a in (
    SandboxAdapter, SendcloudAdapter, EasyPostAdapter, ShippoAdapter, ShipStationAdapter, DhlParcelDeAdapter, DhlExpressAdapter,
    UpsAdapter, FedexAdapter, GlsAdapter, PostNlAdapter, GenericRestAdapter)}
