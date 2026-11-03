"""Full demo data + functional self-test (全量演示数据 / 功能自检).

One run walks every business flow through the real HTTP API — exactly as the console, PDA and
client portal call it — and leaves realistic data in every state behind:

  master data · inbound (container with carton marks, parcel with mixed carton, draft, unplanned +
  claim) · putaway · orders in every status (pending, on hold, released, picking, short pick,
  intercepted, packed, shipped with a live sandbox label and handover) · FBA / B2B / TEMU / batch /
  open-API orders · returns and an unknown parcel · relabel (printed labels + scan check) and kitting
  · move, hold, blind count with independent recount → variance review → posting · replenishment
  · transload (closed with split loading, partly received, forecast) · inbound booking → slot → client
  confirmation → gate check-in → dock → done → drop empty container → pickup · ERP task ·
  storage billing, monitors, tracking, dashboards — and checks book stock = lot stock at the end.

Everything belongs to the clients DEMO-EC (e-commerce) and DEMO-TL (transload) and to DEMO-
locations / DEMO- users, so real clients, prices and stock are untouched. Each run uses new
document numbers, so it can be repeated. Demo users get fresh passwords on every run (shown once).
"""
from __future__ import annotations

import secrets
import threading
import time
import traceback
from datetime import date, timedelta
from typing import Any, Callable, Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends
from sqlalchemy import func, select

import main
from main import SKU, InventoryLot, User, WorkTask, require_roles, utcnow
from ext.barcode import gtin_check_digit
from ext.common import bad
from ext.inbound import container_check_digit_ok

router = APIRouter(prefix="/api/v2", tags=["wms demo / self-test"])
_LOCK = threading.Lock()
JPEG = ("data:image/jpeg;base64,/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwc"
        "KDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAABAAEBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AKp//2Q==")
DEMO_USERS = [("demo.worker1", "worker", "DEMO-W1", ""), ("demo.worker2", "worker", "DEMO-W2", ""),
              ("demo.client.ec", "client", "", "DEMO-EC"), ("demo.client.tl", "client", "", "DEMO-TL")]


class Failed(Exception):
    pass


def _ean(seed: str) -> str:
    body = "200" + str(int.from_bytes(seed.encode(), "big") % 10**9).zfill(9)
    return body + str(gtin_check_digit(body))


def _container_no(prefix: str = "DEMU") -> str:
    while True:
        body = prefix + "".join(secrets.choice("0123456789") for _ in range(6))
        for d in range(10):
            if container_check_digit_ok(body + str(d)):
                return body + str(d)


class Runner:
    def __init__(self, tokens: dict[str, str]):
        from fastapi.testclient import TestClient
        self.http = TestClient(main.app)
        self.tokens = tokens
        self.steps: list[dict] = []
        self.ctx: dict[str, Any] = {}

    def call(self, method: str, path: str, who: str = "admin", expect: int | tuple = 200, **kw) -> Any:
        headers = {**kw.pop("headers", {}), **({"Authorization": f"Bearer {self.tokens[who]}"} if who in self.tokens else {})}
        r = self.http.request(method, path, headers=headers, **kw)
        ok = r.status_code in (expect if isinstance(expect, tuple) else (expect,))
        if not ok:
            raise Failed(f"{method} {path} → {r.status_code} (expected {expect}): {r.text[:300]}")
        ctype = r.headers.get("content-type", "")
        return r.json() if ctype.startswith("application/json") else r

    def step(self, group: str, name: str, fn: Callable[[], Optional[str]]) -> None:
        t0 = time.monotonic()
        try:
            detail = fn() or ""
            self.steps.append({"group": group, "name": name, "ok": True, "detail": detail, "ms": int((time.monotonic() - t0) * 1000)})
        except Exception as exc:  # noqa: BLE001 - report every failing step and continue
            msg = str(exc) if isinstance(exc, Failed) else f"{type(exc).__name__}: {exc} | {traceback.format_exc(limit=2)[-300:]}"
            self.steps.append({"group": group, "name": name, "ok": False, "detail": msg[:800], "ms": int((time.monotonic() - t0) * 1000)})

    def photo(self, kind: str) -> str:
        return self.call("POST", "/api/v2/photos", "w1", 201, json={"kind": kind, "data_url": JPEG})["id"]

    def container_in(self) -> list[str]:
        """The three photos at the door: number with doors shut, both doors open, the seal."""
        return [self.photo(k) for k in ("door_closed", "doors_open", "seal")]

    def eid(self) -> str:
        return "demo-" + secrets.token_hex(8)


def scenario(r: Runner, run: str) -> None:  # noqa: C901 - one long, linear script on purpose
    c = r.ctx
    c["mug_ean"], c["lbl_fnsku"] = _ean("DEMO-MUG"), "X0DEMO" + secrets.token_hex(2).upper()
    q = lambda s: quote(s, safe="")  # noqa: E731

    # ── master data ──
    def locations():
        made = 0
        for code, zone, seq in ([("RCV-DEMO", "receiving", 0), ("QUAR-DEMO", "quarantine", 0), ("RET-DEMO", "returns", 0),
                                 ("PACK-DEMO", "packing", 0), ("SHIP-DEMO", "shipping", 0), ("DOCK-DEMO-1", "dock", 1), ("DOCK-DEMO-2", "dock", 2)]
                                + [(f"A-DEMO-0{i}", "storage", 10 + i) for i in range(1, 4)] + [(f"BUF-DEMO-0{i}", "storage", 20 + i) for i in range(1, 3)]
                                + [(f"P-DEMO-0{i}", "pick", i) for i in range(1, 5)]):
            res = r.call("POST", "/api/v1/locations", expect=(201, 200, 409), json={"code": code, "name": code, "zone_type": zone,
                                                                                   "pick_sequence": seq, "priority": 60, "capacity_units": 0})
            made += 0 if isinstance(res, dict) and res.get("detail") else 1
        r.call("PUT", "/api/v2/locations/P-DEMO-04/flags", json={"allow_mixed_sku": False, "frozen": False})
        return f"{made} locations ready (P-DEMO-04 single-SKU)"
    r.step("主数据", "库位（收货/隔离/退货/存储/拣货/打包/发货/垛口）", locations)

    def clients():
        for code, name in (("DEMO-EC", "Demo E-Commerce GmbH"), ("DEMO-TL", "Demo Transload Ltd")):
            r.call("POST", "/api/v2/clients", expect=(201, 409), json={"code": code, "name": name, "credit_limit_minor": 20000})
            r.call("POST", f"/api/v2/clients/{code}/recharge", json={"amount_minor": 500000, "reference": f"demo top-up {run}"})
        fees = {"inbound_unit": 15, "inbound_box": 80, "inbound_container_20": 18000, "inbound_container_40": 26000,
                "inbound_container_45": 29000, "outbound_order": 140, "outbound_extra_unit": 25, "b2b_carton": 220,
                "return_unit": 120, "return_unknown": 200, "vas_relabel": 15, "vas_kitting": 60, "destroy_unit": 50,
                "transload_container_20": 15000, "transload_container_40": 22000, "transload_container_45": 25000,
                "transload_pallet_in": 350, "transload_box": 15, "transload_pallet_out": 350, "transload_pallet_day": 80}
        for client in ("DEMO-EC", "DEMO-TL"):
            for code, price in fees.items():
                r.call("PUT", "/api/v2/price-items", json={"client_code": client, "fee_code": code, "price_minor": price})
            r.call("PUT", "/api/v2/price-items", json={"client_code": client, "fee_code": "storage_m3_day", "price_minor": 60,
                                                       "tiers": [{"from_day": 91, "price_minor": 120}, {"from_day": 181, "price_minor": 200}]})
        return f"2 clients topped up, {len(fees) + 1} client price items each"
    r.step("主数据", "客户、预付余额、客户报价（含仓租阶梯）", clients)

    def skus():
        common = {"length_mm": 120, "width_mm": 100, "height_mm": 100, "declared_value_minor": 1290, "hs_code": "69120083", "origin_country": "CN"}
        items = [{"sku": "DEMO-MUG", "title": "Demo Kaffeebecher 350ml", "barcode": c["mug_ean"], "weight_g": 350, **common},
                 {"sku": "DEMO-TEA", "title": "Demo Grüntee 100g", "expiry_control": True, "min_shelf_life_days": 60, "weight_g": 120, **common},
                 {"sku": "DEMO-BATT", "title": "Demo Powerbank", "lot_control": True, "hazmat": True, "weight_g": 280, **common},
                 {"sku": "DEMO-LBL", "title": "Demo Becher (Amazon)", "fnsku": c["lbl_fnsku"], "weight_g": 350, **common},
                 {"sku": "DEMO-BULK", "title": "Demo Karton-Ware", "weight_g": 2000, **common}]
        for it in items:
            r.call("PUT", "/api/v2/skus", "ec", json=it)
        r.call("PUT", "/api/v2/skus", "ec", json={"sku": "DEMO-KIT", "title": "Demo Geschenkset", "weight_g": 500, **common,
                                                   "kit_components": [{"sku": "DEMO-MUG", "quantity": 1}, {"sku": "DEMO-TEA", "quantity": 1}]})
        return "6 SKUs: EAN, FNSKU, lot, expiry, hazmat, kit"
    r.step("主数据", "商品资料（条码 / FNSKU / 批次 / 效期 / 危险品 / 组合件）", skus)

    def carriers():
        r.call("PUT", "/api/v2/carrier-accounts", json={"code": "DEMO-SBX", "name": "Demo sandbox carrier", "adapter": "sandbox",
               "client_code": "DEMO-EC", "markup_pct": 8, "sender": {"name": "Demo Lager", "street": "Lagerstraße", "house_no": "1",
               "postal_code": "41460", "city": "Neuss", "country": "DE", "phone": "021310000"}})
        acct = next(a for a in r.call("GET", "/api/v2/carrier-accounts") if a["code"] == "DEMO-SBX")
        assert r.call("POST", f"/api/v2/carrier-accounts/{acct['id']}/test")["ok"]
        r.call("PUT", "/api/v2/carrier-channels", json={"code": "DEMO-LIVE", "name": "Demo DHL (live label)", "carrier": "dhl",
               "label_mode": "api", "account_id": acct["id"], "service_code": "V01PAK", "label_format": "zpl", "countries": "DE,AT,CH",
               "cutoff_time": "23:59", "max_weight_g": 31500})
        r.call("PUT", "/api/v2/carrier-channels", json={"code": "DEMO-UPL", "name": "Demo UPS (scanned label)", "carrier": "ups",
               "label_mode": "upload", "countries": "", "cutoff_time": "23:59"})
        return "sandbox account + live-label channel + upload channel"
    r.step("主数据", "物流商账号（沙箱）+ 实时面单渠道 + 扫描面单渠道", carriers)

    # ── inbound ──
    def container_asn():
        asn = r.call("POST", "/api/v2/inbound", "ec", 201, json={"inbound_type": "container", "container_no": _container_no(),
                     "container_size": "40HQ", "boxes_expected": 13, "lines": [{"sku": "DEMO-MUG", "expected_qty": 200, "units_per_box": 20},
                     {"sku": "DEMO-TEA", "expected_qty": 100}, {"sku": "DEMO-BATT", "expected_qty": 50}]})
        c["asn1"] = asn
        gen = r.call("POST", f"/api/v2/inbound/{asn['id']}/cartons/generate", "ec")
        r.call("GET", f"/api/v2/inbound/{asn['id']}/labels?kind=carton&language=zpl", "ec")
        r.call("POST", f"/api/v2/inbound/{asn['id']}/submit", "ec")
        r.call("POST", f"/api/v2/inbound/{asn['id']}/arrive", "w1", 422, json={"boxes_received": 13})          # gate-in photo missing
        r.call("POST", f"/api/v2/inbound/{asn['id']}/arrive", "w1", json={"boxes_received": 12, "photo_ids": r.container_in()})
        short = 0
        for i, u in enumerate(gen["units"]):
            body = {"code": u["code"]}
            if u["sample_check"] or i == 0:
                body["counted_qty"] = u["expected_qty"] - (2 if i == 0 else 0)
                short += 2 if i == 0 else 0
            r.call("POST", "/api/v2/inbound/receive-carton", "w1", json=body)
        r.call("POST", "/api/v2/inbound/receive-carton", "w1", 409, json={"code": gen["units"][1]["code"]})  # duplicate scan
        return f"{gen['created']} carton marks scanned, carton 1 counted {short} short, duplicate scan refused"
    r.step("入库", "整柜预报 → 箱唛 → 收柜拍照 → 扫箱唛收货（抽检/重复拦截）", container_asn)

    def receive_rest():
        aid = c["asn1"]["id"]
        r.call("POST", f"/api/v2/inbound/{aid}/receive", "w1", 422, json={"event_id": r.eid(), "sku": "DEMO-TEA", "quantity": 10})  # expiry missing
        r.call("POST", f"/api/v2/inbound/{aid}/receive", "w1", json={"event_id": r.eid(), "sku": "DEMO-TEA", "quantity": 70,
               "expiry_date": (date.today() + timedelta(days=365)).isoformat()})
        held = r.call("POST", f"/api/v2/inbound/{aid}/receive", "w1", json={"event_id": r.eid(), "sku": "DEMO-TEA", "quantity": 30,
                      "expiry_date": (date.today() + timedelta(days=20)).isoformat()})
        assert held["held"], "short shelf life should be held"
        r.call("POST", f"/api/v2/inbound/{aid}/receive", "w1", 422, json={"event_id": r.eid(), "sku": "DEMO-BATT", "quantity": 5})  # lot missing
        r.call("POST", f"/api/v2/inbound/{aid}/receive", "w1", json={"event_id": r.eid(), "sku": "DEMO-BATT", "quantity": 48, "damaged_qty": 2,
               "lot_code": f"L-{run}"})
        r.call("POST", f"/api/v2/inbound/{aid}/receive", "w1", 409, json={"event_id": r.eid(), "sku": "DEMO-BATT", "quantity": 1,
               "lot_code": f"L-{run}"})                                                                       # over-receipt by a worker
        r.call("POST", f"/api/v2/inbound/{aid}/finish", "w1", 422)                                            # empty-container photo
        done = r.call("POST", f"/api/v2/inbound/{aid}/finish", "w1", json={"photo_ids": [r.photo("empty")]})
        return f"discrepancies: {len(done['discrepancies'])} (short / held / damaged reported to client)"
    r.step("入库", "效期/批次必填、效期不足隔离、破损、超收拦截、拍空柜照结柜", receive_rest)

    def putaway():
        tasks = [t for t in r.call("GET", "/api/v2/putaway/tasks", "w1") if t["source_no"] == c["asn1"]["asn_no"]]
        target = {"DEMO-MUG": "P-DEMO-01", "DEMO-TEA": "P-DEMO-02", "DEMO-BATT": "P-DEMO-03"}
        t0 = tasks[0]
        r.call("POST", f"/api/v2/putaway/tasks/{t0['id']}/confirm", "w1", 409, json={"event_id": r.eid(), "sku": "DEMO-BULK",
               "location_code": "P-DEMO-01", "quantity": 1})                                                   # wrong product
        moved = 0
        mug_tasks = 0
        for t in tasks:
            target_loc = target[t["sku"]]
            if t["sku"] == "DEMO-MUG":
                mug_tasks += 1
                target_loc = "P-DEMO-04" if mug_tasks <= 2 else target_loc  # two cartons into the single-SKU bin
            r.call("POST", f"/api/v2/putaway/tasks/{t['id']}/confirm", "w1", json={"event_id": r.eid(), "sku": t["sku"],
                   "location_code": target_loc, "quantity": t["remaining"]})
            moved += 1
        status = r.call("GET", f"/api/v2/inbound/{c['asn1']['id']}", "ec")["status"]
        assert status == "closed", status
        return f"{moved} putaway tasks confirmed, ASN closed"
    r.step("入库", "上架（扫错商品拦截、单品库位、ASN 自动关闭）", putaway)

    def parcel_asn():
        asn = r.call("POST", "/api/v2/inbound", "ec", 201, json={"inbound_type": "parcel", "tracking_nos": f"1ZDEMO{run}",
                     "lines": [{"sku": "DEMO-MUG", "expected_qty": 6}, {"sku": "DEMO-BULK", "expected_qty": 4}]})
        mixed = r.call("POST", f"/api/v2/inbound/{asn['id']}/cartons/mixed", "ec", 201,
                       json={"items": [{"sku": "DEMO-MUG", "quantity": 6}, {"sku": "DEMO-BULK", "quantity": 4}]})["units"][0]
        r.call("POST", f"/api/v2/inbound/{asn['id']}/submit", "ec")
        r.call("POST", f"/api/v2/inbound/{asn['id']}/arrive", "w1", json={"boxes_received": 1})
        r.call("POST", "/api/v2/inbound/receive-carton", "w1", 409, json={"code": mixed["code"]})            # must be opened
        res = r.call("POST", "/api/v2/inbound/receive-carton", "w1", json={"code": mixed["code"],
                     "items": [{"sku": "DEMO-MUG", "quantity": 6}, {"sku": "DEMO-BULK", "quantity": 3}]})
        r.call("POST", f"/api/v2/inbound/{asn['id']}/parcel-scan", "w1", json={"tracking_no": f"1ZDEMO{run}"})
        r.call("POST", f"/api/v2/inbound/{asn['id']}/parcel-scan", "w1", 409, json={"tracking_no": f"1ZDEMO{run}"})   # duplicate parcel
        r.call("POST", "/api/v2/inbound", "ec", 201, json={"inbound_type": "pallet", "lines": [{"sku": "DEMO-TEA", "expected_qty": 50}]})
        return f"mixed carton counted, difference {res['differences']}; a draft pallet ASN left open"
    r.step("入库", "快递来货：物流单号扫描核对（重复拦截）+ 混装箱必须开箱清点 + 草稿预报", parcel_asn)

    def unplanned():
        ref = f"DEMOUNP{run}"
        unp = r.call("POST", "/api/v2/inbound/unplanned", "w1", 201, json={"reference": ref, "carrier": "DPD", "boxes": 2,
                     "photo_ids": [r.photo("unplanned")]})
        r.call("POST", f"/api/v2/inbound/{unp['id']}/receive", "w1", 409, json={"event_id": r.eid(), "sku": "DEMO-MUG", "quantity": 1})
        r.call("POST", f"/api/v2/inbound/unplanned/{unp['id']}/claim", "ec", 403, json={"reference": "WRONG", "lines": [{"sku": "DEMO-MUG", "expected_qty": 2}]})
        r.call("POST", f"/api/v2/inbound/unplanned/{unp['id']}/claim", "ec", json={"reference": ref, "lines": [{"sku": "DEMO-MUG", "expected_qty": 2}]})
        r.call("POST", f"/api/v2/inbound/{unp['id']}/receive", "w1", json={"event_id": r.eid(), "sku": c["mug_ean"], "quantity": 2})
        return "held until claimed with the exact reference, then received by EAN scan"
    r.step("入库", "无预报来货：拍照登记 → 客户凭单号认领 → 收货", unplanned)

    # ── outbound ──
    addr = {"ship_to_name": "Erika Mustermann", "ship_to_street": "Domkloster 4", "ship_to_city": "Köln", "ship_to_zip": "50667",
            "ship_to_country": "DE", "ship_to_phone": "+49221000000", "ship_to_email": "erika@example.com"}

    def order(ref, lines, channel="DEMO-LIVE", **extra):
        return r.call("POST", "/api/v2/orders", "ec", 201, json={"external_ref": f"DEMO-{run}-{ref}", "carrier_channel": channel,
                      **addr, **extra, "lines": [{"sku": s, "quantity": n} for s, n in lines]})

    def to_wave(o):
        rel = r.call("POST", f"/api/v2/orders/{o['id']}/release")
        assert rel["status"] == "ready_to_wave", rel
        return r.call("POST", "/api/v1/oms/waves", "admin", 201, json={"order_ids": [o["id"]]})

    def pick_all(w):
        for a in w["allocations"]:
            r.call("POST", f"/api/v2/waves/{w['id']}/scan-pick", "w1", json={"event_id": r.eid(), "allocation_id": a["id"],
                   "location_code": a["location"], "sku": a["sku"], "quantity": a["quantity"] - a["picked_qty"]})

    def pack(o, lines, **pkg):
        for sku, n in lines:
            r.call("POST", f"/api/v2/orders/{o['id']}/pack-scan", "w1", json={"event_id": r.eid(), "sku": sku, "quantity": n})
        return r.call("POST", f"/api/v2/orders/{o['id']}/packages", "w1", 201, json=pkg)

    def ship_flow():
        o = order("SHIP", [("DEMO-MUG", 2)])
        w = to_wave(o)
        a = w["allocations"][0]
        r.call("POST", f"/api/v2/waves/{w['id']}/scan-pick", "w1", 409, json={"event_id": r.eid(), "allocation_id": a["id"],
               "location_code": "A-DEMO-01", "sku": "DEMO-MUG", "quantity": 2})                              # wrong bin
        pick_all(w)
        r.call("POST", f"/api/v2/orders/{o['id']}/pack-scan", "w1", 409, json={"event_id": r.eid(), "sku": "DEMO-TEA"})   # wrong item
        r.call("POST", f"/api/v2/orders/{o['id']}/pack-scan", "w1", json={"event_id": r.eid(), "sku": "DEMO-MUG", "quantity": 2})
        r.call("POST", f"/api/v2/orders/{o['id']}/packages", "w1", 409, json={"tracking_no": "TYPED0001", "weight_g": 710})  # live channel
        r.call("POST", f"/api/v2/orders/{o['id']}/packages", "w1", 409, json={"weight_g": 200})              # weight check
        packed = r.call("POST", f"/api/v2/orders/{o['id']}/packages", "w1", 201, json={"weight_g": 720})
        pkg = packed["packages"][0]
        lbl = r.call("GET", f"/api/v2/packages/{pkg['id']}/label", "w1")
        assert lbl.text.startswith("^XA")
        m = r.call("POST", "/api/v2/manifests", "w1", 201, json={"carrier": "dhl", "vehicle_no": f"K-DM {run[-4:]}"})
        r.call("POST", f"/api/v2/manifests/{m['id']}/scan", "w1", json={"tracking_no": pkg["tracking_no"]})
        closed = r.call("POST", f"/api/v2/manifests/{m['id']}/close", "w1")
        assert o["external_ref"] in closed["shipped_orders"], closed
        c["shipped"] = o
        r.call("POST", "/api/v2/tracking/poll")
        return f"label {pkg['tracking_no']} bought live, handed over and shipped"
    r.step("出库", "B2C 全流程：审单→波次→扫码拣货（错库位拦截）→打包复核（错货/称重拦截）→实时面单→交接发货", ship_flow)

    def packed_waiting():
        o = order("PACKED", [("DEMO-MUG", 1)])
        pick_all(to_wave(o))
        res = pack(o, [("DEMO-MUG", 1)], weight_g=370)
        return f"packed, waiting for handover ({res['packages'][0]['tracking_no']})"
    r.step("出库", "已打包待交接订单", packed_waiting)

    def picking():
        o = order("PICK", [("DEMO-MUG", 1), ("DEMO-TEA", 1)])
        to_wave(o)
        return "wave created, not picked yet"
    r.step("出库", "拣货中订单（波次已生成）", picking)

    def intercept():
        o = order("INTERCEPT", [("DEMO-MUG", 1)])
        pick_all(to_wave(o))
        res = r.call("POST", f"/api/v2/orders/{o['id']}/cancel", "ec", json={"reason": "Kunde hat storniert"})
        assert res["intercept_status"] == "intercepted"
        r.call("GET", f"/api/v2/pack/order/{q(o['external_ref'])}", "w1", 409)
        return "intercepted after picking, packing refused, restock exception raised"
    r.step("出库", "拣货后截单拦截（打包台拒绝）", intercept)

    def short():
        o = order("SHORT", [("DEMO-MUG", 5)])
        w = to_wave(o)
        a = w["allocations"][0]
        res = r.call("POST", f"/api/v2/waves/{w['id']}/short-pick", "w1", json={"allocation_id": a["id"], "location_code": a["location"],
                     "found_qty": max(0, a["quantity"] - 3)})
        return f"short {res['short_qty']}, reallocated {res['reallocated_qty']} from another bin, count task created"
    r.step("出库", "拣货缺货：释放占用、其它库位补分配、自动生成盘点任务", short)

    def holds_and_types():
        bad_zip = r.call("POST", "/api/v2/orders", "ec", 201, json={"external_ref": f"DEMO-{run}-HOLD", "carrier_channel": "DEMO-LIVE",
                         **{**addr, "ship_to_zip": "5066"}, "lines": [{"sku": "DEMO-MUG", "quantity": 1}]})
        held = r.call("POST", f"/api/v2/orders/{bad_zip['id']}/release")
        assert held["status"] == "on_hold", held
        order("PENDING", [("DEMO-TEA", 2)])
        order("CH", [("DEMO-MUG", 1)], **{**addr, "ship_to_city": "Zürich", "ship_to_zip": "8001", "ship_to_country": "CH"})
        temu = order("TEMU", [("DEMO-MUG", 2)], channel="DEMO-UPL", order_type="temu")
        b2b = order("B2B", [("DEMO-MUG", 10)], channel="DEMO-UPL", order_type="b2b")
        r.call("POST", f"/api/v2/orders/{b2b['id']}/release")
        fba = order("FBA", [("DEMO-MUG", 2)], channel="DEMO-UPL", order_type="fba", platform_shipment_id=f"FBA15DEMO{run[-4:]}")
        pick_all(to_wave(fba))
        for _ in range(2):
            r.call("POST", f"/api/v2/orders/{fba['id']}/pack-scan", "w1", json={"event_id": r.eid(), "sku": "DEMO-MUG"})
        r.call("POST", f"/api/v2/orders/{fba['id']}/packages", "w1", 422, json={"tracking_no": f"1ZFBA{run}", "weight_g": 750})  # box label
        r.call("POST", f"/api/v2/orders/{fba['id']}/packages", "w1", 201, json={"tracking_no": f"1ZFBA{run}", "weight_g": 750,
               "box_label": f"FBA15DEMO{run[-4:]}U000001"})
        batch = r.call("POST", "/api/v2/orders/batch", "ec", json={"orders": [
            {"external_ref": f"DEMO-{run}-B1", **addr, "lines": [{"sku": "DEMO-TEA", "quantity": 1}]},
            {"external_ref": f"DEMO-{run}-B2", **addr, "lines": [{"sku": "NOPE-SKU", "quantity": 1}]}]})
        assert batch["created"] == 1 and batch["failed"] == 1, batch
        return f"on hold (postcode), pending, CH, TEMU {temu['status']}, B2B released, FBA packed with carton label, batch 1 ok / 1 rejected"
    r.step("出库", "审单拦截（邮编错误）、待审、非欧盟、TEMU、B2B、FBA 箱标、批量导入", holds_and_types)

    # ── returns ──
    def returns():
        ref = c["shipped"]["external_ref"]
        r.call("POST", "/api/v2/returns", "ec", 422, json={"original_order_ref": ref, "lines": [{"sku": "DEMO-MUG", "expected_qty": 9}]})
        rma = r.call("POST", "/api/v2/returns", "ec", 201, json={"original_order_ref": ref, "tracking_no": f"RETDEMO{run}",
                     "lines": [{"sku": "DEMO-MUG", "expected_qty": 2}]})
        r.call("POST", "/api/v2/returns/receive", "w1", json={"code": f"retdemo{run}"})
        r.call("POST", f"/api/v2/returns/{rma['id']}/inspect", "w1", 409, json={"sku": "DEMO-MUG", "quantity": 1, "grade": "C", "disposition": "restock"})
        r.call("POST", f"/api/v2/returns/{rma['id']}/inspect", "w1", json={"sku": "DEMO-MUG", "quantity": 1, "grade": "A", "disposition": "restock",
                                                                         "use_state": "sealed"})  # 快速质检: use state required (UWG)
        r.call("POST", f"/api/v2/returns/{rma['id']}/inspect", "w1", json={"sku": "DEMO-MUG", "quantity": 1, "grade": "C", "disposition": "quarantine",
                                                                         "use_state": "used"})
        r.call("POST", f"/api/v2/returns/{rma['id']}/complete", "w1")
        unk = r.call("POST", "/api/v2/returns/receive", "w1", json={"code": f"DEMOUNK{run}"})
        assert unk["matched"] is False
        return "RMA inspected (A restock / C quarantine), grade C restock refused, unknown parcel logged"
    r.step("退货", "退货预报 → 签收 → 质检分级处置 → 完成；无主件登记", returns)

    # ── VAS ──
    def vas():
        v = r.call("POST", "/api/v2/vas", "ec", 201, json={"service_type": "relabel", "sku": "DEMO-MUG", "target_sku": "DEMO-LBL", "quantity": 4})
        r.call("POST", f"/api/v2/vas/{v['id']}/start", "w1")
        r.call("POST", f"/api/v2/vas/{v['id']}/complete", "w1", 409, json={"done_qty": 4, "location_code": "P-DEMO-01"})  # labels not printed
        lbl = r.call("POST", f"/api/v2/vas/{v['id']}/labels", "w1", json={"template": "fnsku", "language": "zpl", "spare_pct": 25})
        assert "^PQ5" in lbl.text, "4 + 25 % spare = 5 labels"
        r.call("POST", f"/api/v2/vas/{v['id']}/complete", "w1", 409, json={"done_qty": 4, "location_code": "P-DEMO-01",
               "verify_codes": [c["lbl_fnsku"], "DEMO-MUG", c["lbl_fnsku"]]})                               # old label scanned
        r.call("POST", f"/api/v2/vas/{v['id']}/complete", "w1", json={"done_qty": 4, "location_code": "P-DEMO-01",
               "verify_codes": [c["lbl_fnsku"]] * 3})
        r.call("POST", "/api/v2/vas", "ec", 201, json={"service_type": "kitting", "sku": "DEMO-KIT", "quantity": 2, "instructions": "Geschenkbox"})
        return "relabel: printed FNSKU labels, old-label scan refused, completed; kitting order requested"
    r.step("增值服务", "换标：打印 FNSKU 标签 → 抽检扫码（扫到旧标拦截）→ 完工；组套需求", vas)

    # ── inventory ──
    def inventory():
        r.call("POST", "/api/v2/inventory/move", "w1", json={"event_id": r.eid(), "sku": "DEMO-MUG", "from_location": "P-DEMO-01",
               "to_location": "A-DEMO-01", "quantity": 6})
        r.call("POST", "/api/v2/inventory/move", "w1", 409, json={"event_id": r.eid(), "sku": "DEMO-TEA", "from_location": "P-DEMO-02",
               "to_location": "P-DEMO-04", "quantity": 1})                                                   # single-SKU bin
        lots = [x for x in r.call("GET", "/api/v2/scan/A-DEMO-01", "w1")["stock"] if x["sku"] == "DEMO-MUG"]
        lot = lots[0]["lot_code"]
        r.call("POST", "/api/v2/inventory/hold", "admin", json={"sku": "DEMO-MUG", "location_code": "A-DEMO-01", "lot_code": lot, "reason": "Sichtprüfung"})
        r.call("POST", "/api/v2/inventory/release-hold", "admin", json={"sku": "DEMO-MUG", "location_code": "A-DEMO-01", "lot_code": lot, "reason": "Prüfung in Ordnung"})
        return "move, single-SKU bin refusal, hold and release"
    r.step("库存", "移库、单品库位拦截、冻结 / 解冻", inventory)

    def count():
        task = r.call("POST", "/api/v2/counts", "admin", 201, json={"location_codes": ["A-DEMO-01"], "reason": f"demo {run}"})
        r.call("POST", "/api/v2/inventory/move", "w1", 409, json={"event_id": r.eid(), "sku": "DEMO-MUG", "from_location": "A-DEMO-01",
               "to_location": "P-DEMO-01", "quantity": 1})                                                   # bin frozen
        r.call("POST", f"/api/v2/counts/{task['id']}/count", "w1", json={"location_code": "A-DEMO-01", "sku": "DEMO-MUG", "counted_qty": 5})
        r.call("POST", f"/api/v2/counts/{task['id']}/count", "w1", 409, json={"location_code": "A-DEMO-01", "sku": "DEMO-MUG", "counted_qty": 5})
        done = r.call("POST", f"/api/v2/counts/{task['id']}/count", "w2", json={"location_code": "A-DEMO-01", "sku": "DEMO-MUG", "counted_qty": 5})
        flow = next(f for f in r.call("GET", "/api/v1/flow-pool") if f["status"] == "pending_review" and f["location"] == "A-DEMO-01")
        r.call("POST", f"/api/v1/flow-pool/{flow['id']}/review", json={"decision": "approve", "approved_qty": flow["variance_qty"], "note": "demo"})
        r.call("POST", f"/api/v1/flow-pool/{flow['id']}/submit")
        return f"blind count 5 vs book 6, recount by another worker, task {done['status']}, variance approved and posted"
    r.step("库存", "盲盘 → 同一人复盘拦截 → 他人复盘 → 差异审核 → 提交调整", count)

    def replenish():
        r.call("POST", "/api/v1/replenishment/rules", expect=(200, 201), json={"sku": "DEMO-MUG", "pick_min": 500, "pick_max": 800})
        sug = r.call("GET", "/api/v1/replenishment/suggestions")
        return f"{len(sug)} replenishment suggestion(s)"
    r.step("库存", "拣货位补货规则与建议", replenish)

    # ── transload ──
    def transload():
        no = f"DEMO-BL-{run}"
        cont = r.call("POST", "/api/v2/transload/containers", "tl", 201, json={"container_no": no, "container_size": "40HQ",
                      "arrival_date": date.today().isoformat(), "dests": [{"dest": "FRA1", "pallets": 2, "boxes": 40, "cbm": 4},
                      {"dest": "DTM2", "pallets": 1, "boxes": 15}], "box_list": [{"code": f"BX{run}-{i}", "dest": "FRA1"} for i in range(1, 4)]})
        c["tl"] = cont
        r.call("GET", f"/api/v2/transload/containers/{cont['id']}/labels?language=html", "tl")
        p = lambda d, n: f"{no}|{d}|P0{n}".upper()  # noqa: E731
        r.call("POST", f"/api/v2/transload/pallets/{q(p('FRA1', 1))}/receive", "w1", 409, json={"boxes": 20})  # before gate-in
        r.call("POST", f"/api/v2/transload/containers/{cont['id']}/gate-in", "w1", json={"photo_ids": r.container_in(), "seal_no": "SEAL1"})
        for i in (1, 2):
            r.call("POST", f"/api/v2/transload/pallets/{q(p('FRA1', 1))}/boxes", "w1", json={"box_code": f"BX{run}-{i}"})
        r.call("POST", f"/api/v2/transload/pallets/{q(p('FRA1', 1))}/boxes", "w1", 409, json={"box_code": f"BX{run}-1"})  # duplicate
        r.call("POST", f"/api/v2/transload/pallets/{q(p('FRA1', 1))}/boxes/undo?clear=true", "w1")
        r.call("POST", f"/api/v2/transload/pallets/{q(p('FRA1', 1))}/receive", "w1", json={"boxes": 20, "location_code": "BUF-DEMO-01"})
        r.call("POST", f"/api/v2/transload/pallets/{q(p('FRA1', 2))}/receive", "w1", json={"boxes": 19, "location_code": "BUF-DEMO-01"})
        r.call("POST", f"/api/v2/transload/pallets/{q(p('DTM2', 1))}/receive", "w1", json={"boxes": 15, "location_code": "BUF-DEMO-02"})
        r.call("POST", f"/api/v2/transload/containers/{cont['id']}/close", "w1", 422, json={"photo_ids": [r.photo("full")]})
        closed = r.call("POST", f"/api/v2/transload/containers/{cont['id']}/close", "w1", json={"photo_ids": [r.photo("empty")]})
        plan = r.call("POST", "/api/v2/transload/plans", "tl", 201, json={"dest": "FRA1", "pallet_codes": [p("FRA1", 1), p("FRA1", 2)]})
        r.call("POST", "/api/v2/transload/plans", "tl", 409, json={"dest": "FRA1", "pallet_codes": [p("DTM2", 1)]})  # wrong destination
        ld = r.call("POST", "/api/v2/transload/loadings", "w1", 201, json={"plan_id": plan["id"], "dock": "DOCK-DEMO-1", "vehicle_no": "DE-TL 1",
                    "photo_ids": [r.photo("plate"), r.photo("dock")]})
        r.call("POST", f"/api/v2/transload/loadings/{ld['id']}/scan", "w1", 409, json={"code": p("DTM2", 1)})        # not in plan
        r.call("POST", f"/api/v2/transload/loadings/{ld['id']}/scan", "w1", json={"code": p("FRA1", 1)})
        r.call("POST", f"/api/v2/transload/loadings/{ld['id']}/scan", "w1", json={"code": p("FRA1", 2)})
        split = r.call("POST", f"/api/v2/transload/loadings/{ld['id']}/split", "w1", json={"code": p("FRA1", 2), "loaded_boxes": 12})
        done = r.call("POST", f"/api/v2/transload/loadings/{ld['id']}/finish", "w1", json={"photo_ids": [r.photo("full")]})
        diff = next(x for x in closed["stats"]["by_dest"] if x["dest"] == "FRA1")["boxes_difference"]
        return f"FRA1 diff {diff:+d}; loaded {done['pallets']} pallets / {done['boxes']} boxes, remainder {split['remainder']['label']}"
    r.step("快拆", "预报→托唛→收柜拍照→逐箱扫码/手填箱数→结柜→出库计划→装车（拆尾托）", transload)

    def transload_open():
        no = f"DEMO-BL-{run}B"
        cont = r.call("POST", "/api/v2/transload/containers", "tl", 201, json={"container_no": no, "dests": [{"dest": "LEJ1", "pallets": 3, "boxes": 60}]})
        r.call("POST", f"/api/v2/transload/containers/{cont['id']}/gate-in", "w1", json={"photo_ids": r.container_in()})
        r.call("POST", f"/api/v2/transload/pallets/{q(f'{no}|LEJ1|P01'.upper())}/receive", "w1", json={"boxes": 20, "location_code": "BUF-DEMO-02"})
        r.call("POST", "/api/v2/transload/containers", "tl", 201, json={"container_no": f"DEMO-BL-{run}C", "arrival_date": (date.today() + timedelta(days=3)).isoformat(),
               "dests": [{"dest": "CGN1", "pallets": 4, "boxes": 80}]})
        return "one container receiving, one only forecast"
    r.step("快拆", "收货中的柜 + 未到柜预报", transload_open)

    # ── yard / ERP / integrations ──
    def booking():
        from ext.outbound import WAREHOUSE_TZ
        from datetime import datetime as _dt
        rules = r.call("GET", "/api/v2/booking-slot-rules")
        note = ""
        if not rules:
            plan = [{"weekday": d, "start": a, "end": b, "cargo_type": t, "capacity": n} for d in range(7)
                    for a, b in (("06:00", "10:00"), ("10:00", "14:00"), ("14:00", "18:00"), ("18:00", "23:59"))
                    for t, n in (("container", 3), ("truck", 4))]
            r.call("PUT", "/api/v2/booking-slot-rules", json=plan)
            note = "default slot plan created (4 windows/day, 3 containers + 4 trucks); "
        cont = r.call("POST", "/api/v2/transload/containers", "tl", 201, json={"container_no": _container_no("DMTU"), "container_size": "40HQ",
                      "dests": [{"dest": "BER1", "pallets": 2, "boxes": 30}]})
        today = _dt.now(WAREHOUSE_TZ).date()
        bk = r.call("POST", "/api/v2/bookings", "tl", 201, json={"transload_no": cont["container_no"], "requested_date": today.isoformat(),
                    "requested_window": "asap", "vehicle_no": f"HH-DM {run[-3:]}"})
        slot = None
        for day in (today, today + timedelta(days=1)):
            free = [x for x in r.call("GET", f"/api/v2/booking-slots?day={day.isoformat()}&cargo_type=container") if not x["past"]]
            if free:
                slot = (day, next((x for x in free if x["free"] > 0), free[0]))
                break
        if slot is None:
            return note + "no future receiving window configured today/tomorrow – booking left requested"
        day, w = slot
        r.call("POST", f"/api/v2/bookings/{bk['id']}/schedule", json={"day": day.isoformat(), "start": w["start"],
               **({"override_reason": "demo"} if w["free"] <= 0 else {})})
        r.call("POST", "/api/v2/yard/check-in", "w1", 409, json={"booking_no": bk["booking_no"]})       # not confirmed yet
        r.call("POST", f"/api/v2/bookings/{bk['id']}/confirm", "tl", json={})
        who, extra = ("w1", {}) if day == today else ("admin", {"override_reason": "demo: slot is tomorrow"})
        v = r.call("POST", "/api/v2/yard/check-in", who, 201, json={"booking_no": bk["booking_no"], "driver_name": "Demo Fahrer", **extra})
        board = r.call("GET", "/api/v2/yard/board", "w1")
        free_docks = [d["dock"] for d in board["docks"] if d["status"] == "free"]
        assert free_docks, "no free dock"
        r.call("POST", f"/api/v2/yard/visits/{v['id']}/assign", "w1", json={"dock_code": free_docks[0]})
        r.call("POST", f"/api/v2/yard/visits/{v['id']}/check-out", "w1", 409)                           # work not done yet
        r.call("POST", f"/api/v2/yard/visits/{v['id']}/done", "w1")
        r.call("POST", f"/api/v2/yard/visits/{v['id']}/drop", "w1", json={"empty": True, "description": "Leercontainer"})
        pk = r.call("POST", "/api/v2/yard/check-in", "w1", 201, json={"kind": "pickup", "container_no": cont["container_no"], "vehicle_no": f"HH-PK {run[-3:]}"})
        assert pk["dock"] == free_docks[0], pk
        r.call("POST", f"/api/v2/yard/visits/{pk['id']}/done", "w1")
        r.call("POST", f"/api/v2/yard/visits/{pk['id']}/check-out", "w1")
        return note + f"booking {bk['booking_no']} → slot {w['start']} → confirmed → dock {free_docks[0]} → empty dropped → collected"
    r.step("入仓预约 / 月台", "预约 → 排期（作业能力）→ 客户确认 → 报到 → 分配月台 → 完成 → 甩空柜 → 提柜签出", booking)

    def api_key():
        key = r.call("POST", "/api/v2/api-keys", "ec", 201, json={"name": f"Demo ERP {run}"})["api_key"]
        k = {"X-Api-Key": key}
        assert r.call("GET", "/openapi/v1/ping", "none", headers=k)["client_code"] == "DEMO-EC"
        r.call("POST", "/openapi/v1/orders", "none", 201, headers=k, json={"external_ref": f"DEMO-{run}-API", **addr, "carrier_channel": "DEMO-LIVE",
               "lines": [{"sku": "DEMO-MUG", "quantity": 1}]})
        inv = r.call("GET", "/openapi/v1/inventory", "none", headers=k)
        r.call("GET", "/openapi/v1/ping", "none", 401, headers={"X-Api-Key": "sgk_invalid"})
        return f"API key works; order via API; inventory rows {len(inv)}; invalid key refused"
    r.step("对接", "ERP 开放 API：生成 Key → 下单 → 查库存 → 非法 Key 拒绝", api_key)

    def labels():
        for tpl, lang in (("ean13", "zpl"), ("sku", "tspl"), ("ean13", "epl"), ("sku", "dpl"), ("ean13", "html")):
            r.call("POST", "/api/v2/labels/sku", "ec", json={"sku": "DEMO-MUG", "template": tpl, "quantity": 2, "language": lang})
        r.call("POST", "/api/v2/labels/sku", "ec", 422, json={"sku": "DEMO-TEA", "template": "fnsku"})            # no FNSKU
        r.call("POST", "/api/v2/labels/locations", json={"codes": ["P-DEMO-01", "P-DEMO-02"], "language": "zpl"})
        return "product labels in ZPL / TSPL / EPL / DPL / HTML, missing FNSKU refused, location labels"
    r.step("标签", "商品标（5 种打印语言）、库位标", labels)

    # ── billing / monitors / checks ──
    def billing():
        res = r.call("POST", f"/api/v2/billing/storage-accrual?day={(date.today() - timedelta(days=1)).isoformat()}")
        fees = [f for f in r.call("GET", "/api/v2/fees?client_code=DEMO-EC") if f["status"] == "posted"]
        codes = {f["fee_code"] for f in fees}
        need = {"inbound_container_40", "inbound_unit", "outbound_order", "carrier_postage", "vas_relabel", "return_unit"}
        assert need <= codes, f"missing fees {need - codes}"
        tl = {f["fee_code"] for f in r.call("GET", "/api/v2/fees?client_code=DEMO-TL")}
        assert {"transload_container_40", "transload_pallet_in", "transload_box", "transload_pallet_out"} <= tl, tl
        return f"{len(fees)} DEMO-EC fees ({', '.join(sorted(codes))}); storage accrual {res['entries']} entries"
    r.step("计费", "费用自动计提（入库/出库/面单运费/增值/退货/快拆/仓租）", billing)

    def monitors():
        r.call("POST", "/api/v2/monitors/run")
        exc = r.call("GET", "/api/v2/exceptions", "ec")
        cats = sorted({e["category"] for e in exc})
        dash = r.call("GET", "/api/v2/dashboard", "ec")
        assert "balance_minor" in dash
        return f"{len(exc)} client exceptions: {', '.join(cats)}"
    r.step("监控", "异常中心 / 监控巡检 / 客户看板", monitors)


def stock_check(tenant_id: str) -> tuple[bool, str]:
    with main.SessionLocal() as db:
        bad_rows = []
        for sku in db.scalars(select(SKU).where(SKU.tenant_id == tenant_id, SKU.client_code.in_(["DEMO-EC", "DEMO-TL"]))).all():
            lots = db.scalar(select(func.coalesce(func.sum(InventoryLot.quantity), 0)).where(InventoryLot.sku_id == sku.id)) or 0
            neg = db.scalar(select(func.count(InventoryLot.id)).where(InventoryLot.sku_id == sku.id,
                            (InventoryLot.quantity < 0) | (InventoryLot.reserved_qty < 0) | (InventoryLot.reserved_qty > InventoryLot.quantity))) or 0
            if lots != sku.on_hand or neg:
                bad_rows.append(f"{sku.sku}: book {sku.on_hand} / lots {lots} / invalid lots {neg}")
        return (not bad_rows), ("; ".join(bad_rows) or "book stock = lot stock for every DEMO SKU, no negative or over-reserved lots")


def _prepare_users(tenant_id: str) -> tuple[dict[str, str], list[dict]]:
    tokens, accounts = {}, []
    with main.SessionLocal() as db:
        for username, role, emp, code in DEMO_USERS:
            password = "Demo-" + secrets.token_urlsafe(10)
            u = db.scalar(select(User).where(User.tenant_id == tenant_id, User.username == username))
            if u is None:
                u = User(tenant_id=tenant_id, username=username, display_name=username, role=role, employee_no=emp, client_code=code,
                         password_hash="")
                db.add(u)
            u.password_hash, u.active, u.role, u.employee_no, u.client_code = main.pwd.hash(password), True, role, emp, code
            accounts.append({"username": username, "role": role, "client_code": code, "password": password})
        db.commit()
        for key, username in (("w1", "demo.worker1"), ("w2", "demo.worker2"), ("ec", "demo.client.ec"), ("tl", "demo.client.tl")):
            tokens[key] = main.make_token(db.scalar(select(User).where(User.tenant_id == tenant_id, User.username == username)))
        db.add(WorkTask(tenant_id=tenant_id, external_ref=f"DEMO-TASK-{secrets.token_hex(3).upper()}", client_code="DEMO-EC", kind="inbound",
                        priority=70, payload='{"note": "Demo: Container entladen, 2 Mitarbeiter"}', due_at=utcnow() + timedelta(hours=6)))
        db.commit()
    return tokens, accounts


def run_demo(admin: User) -> dict:
    if not _LOCK.acquire(blocking=False):
        bad(409, "A demo run is already in progress")
    try:
        started = time.monotonic()
        run = utcnow().strftime("%m%d%H%M") + secrets.token_hex(1).upper()
        tokens, accounts = _prepare_users(admin.tenant_id)
        with main.SessionLocal() as db:
            tokens["admin"] = main.make_token(db.get(User, admin.id))
        r = Runner(tokens)
        scenario(r, run)
        ok, detail = stock_check(admin.tenant_id)
        r.steps.append({"group": "校验", "name": "账面库存 = 批次库存，无负库存 / 超占", "ok": ok, "detail": detail, "ms": 0})
        passed = sum(s["ok"] for s in r.steps)
        return {"run_id": run, "passed": passed, "failed": len(r.steps) - passed, "seconds": round(time.monotonic() - started, 1),
                "steps": r.steps, "accounts": accounts,
                "note": "Demo accounts get new passwords on every run; they are shown only here."}
    finally:
        _LOCK.release()


@router.post("/admin/demo-full")
def demo_full(user: User = Depends(require_roles("admin"))):
    """Load full demo data and run the functional self-test (all flows, through the real API).
    0.10: it creates sellers, top-ups, price lists, API keys and stock in this warehouse, so only where own stock is on."""
    with main.SessionLocal() as db:
        main.require_own_stock(db, user.tenant_id)
    return run_demo(user)
