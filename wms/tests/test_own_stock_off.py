"""0.10 / 0.7 of docs/实施总计划_打卡人员与WMS.md (§3.1): the WMS never bills; own-stock (seller-facing) functions run only
in mode 'stock' AND with WMS_ALLOW_STOCK=1; no placeholder labels at pack; clients see no employee numbers; workers see
no end-customer phone / e-mail. One test per acceptance line where feasible (names as in the plan).

conftest.py turns WMS_ALLOW_STOCK on for the suite (the older tests exercise stock behaviour); tests of the switched-off
state turn it off with monkeypatch. Hub and labour warehouses are off whatever the switch."""
import contextlib
import io
import json
import os
import random
import tempfile
import uuid
from datetime import date, datetime, timedelta, timezone

if "DATABASE_URL" not in os.environ:
    _db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    _db.close()
    os.environ["DATABASE_URL"] = f"sqlite:///{_db.name}"
os.environ.setdefault("WMS_JWT_SECRET", "test-signing-secret-with-at-least-thirty-two-bytes")
os.environ.setdefault("WMS_ENCRYPTION_KEY", "xwzV7jz3fZ0y4S-PwWz4a5mC_BPM2Ry2fQbqE3mR9o0=")
os.environ["WMS_DISABLE_MONITOR"] = "1"

import jwt as pyjwt  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

import main  # noqa: E402
from ext import billing, hrsync, modeswitch, monitor, openapi  # noqa: E402
from ext import platform as PL  # noqa: E402
from ext.common import charge, raise_exception  # noqa: E402
from ext.inbound import container_check_digit_ok  # noqa: E402
from ext.models import (ApiKey, BalanceTxn, CarrierAccount, Client, ExternalSystem, FeeEntry, LabelPurchase, Manifest,  # noqa: E402
                        Package, PlatformConnection, PriceItem, ReturnOrder, ReturnUnit, WebhookDelivery, WebhookSubscription,
                        Statement, WmsException, WorkOrderEvent, WorkOrderMapping)

client = TestClient(main.app)
RUN = uuid.uuid4().hex[:6]
PW = "Password-123456!"
CL = "OWN-X"
SSO = "q" * 48
JPEG = ("data:image/jpeg;base64,/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwc"
        "KDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAABAAEBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AKp//2Q==")
T: dict[str, dict] = {}  # name → {"id", "slug", "H": {who: headers}}
PRICES = ["inbound_unit", "inbound_box", "inbound_container_40", "outbound_order", "outbound_extra_unit", "b2b_carton",
          "storage_m3_day", "return_unit", "vas_photo", "transload_container_40", "transload_pallet_in", "transload_box",
          "transload_pallet_out", "transload_pallet_day"]


def ev() -> str:
    return "ev-" + uuid.uuid4().hex


def valid_container() -> str:
    while True:
        base = f"MSKU{random.randint(0, 999999):06d}"
        for digit in range(10):
            if container_check_digit_ok(base + str(digit)):
                return base + str(digit)


def make_tenant(name: str, mode: str, *, sso: bool = False) -> dict:
    slug = f"os-{name}-{RUN}"
    with main.SessionLocal() as db:
        tenant = main.Tenant(slug=slug, name=f"Own stock {name}", wms_mode=mode, erp_warehouse_code=f"OS{name[:4].upper()}")
        if sso:
            tenant.hr_sso_secret_ciphertext = main.encrypt_key(SSO)
        db.add(tenant)
        db.flush()
        for username, role, emp, code in [("admin", "admin", "", ""), ("worker", "worker", "W-1", ""), ("client", "client", "", CL)]:
            db.add(main.User(tenant_id=tenant.id, username=username, display_name=username, role=role, employee_no=emp,
                             client_code=code, password_hash=main.pwd.hash(PW)))
        for code, zone in [("RCV-01", "receiving"), ("QUAR-01", "quarantine"), ("RET-01", "returns"), ("A-01", "storage"),
                           ("P-01", "pick"), ("PACK-01", "packing"), ("BUF-01", "storage"), ("DOCK-1", "dock")]:
            db.add(main.WarehouseLocation(tenant_id=tenant.id, code=code, name=code, zone_type=zone, capacity_units=0,
                                          allow_mixed_sku=True, pick_sequence=1))
        db.commit()
        tid = tenant.id
    with main.SessionLocal() as db:
        users = {u.username: u for u in db.scalars(select(main.User).where(main.User.tenant_id == tid)).all()}
        headers = {who: {"Authorization": "Bearer " + main.make_token(u)} for who, u in users.items()}
    T[name] = {"id": tid, "slug": slug, "H": headers}
    return T[name]


def api(t: dict, method: str, path: str, who: str = "admin", expect: int = 200, **kw):
    r = client.request(method, path, headers=t["H"][who], **kw)
    assert r.status_code == expect, (method, path, r.status_code, r.text)
    return r.json() if r.content and "json" in r.headers.get("content-type", "") else r.text


def photo(t: dict, kind: str) -> str:
    return api(t, "POST", "/api/v2/photos", "worker", json={"kind": kind, "data_url": JPEG}, expect=201)["id"]


def fees(tid: str) -> list:
    with main.SessionLocal() as db:
        return list(db.scalars(select(FeeEntry).where(FeeEntry.tenant_id == tid)).all())


def balance(tid: str) -> int:
    with main.SessionLocal() as db:
        return db.scalar(select(Client.balance_minor).where(Client.tenant_id == tid, Client.code == CL))


def master_data(t: dict, opening_balance: int) -> None:
    api(t, "POST", "/api/v2/clients", json={"code": CL, "name": "Owner X", "credit_limit_minor": 0}, expect=201)
    if opening_balance:
        api(t, "POST", f"/api/v2/clients/{CL}/recharge", json={"amount_minor": opening_balance, "reference": "opening"})
    for fee in PRICES:  # default price list (client_code ''): charge() used to bill every client with it
        api(t, "PUT", "/api/v2/price-items", json={"fee_code": fee, "price_minor": 100})
    api(t, "PUT", "/api/v2/carrier-channels", json={"code": "DHL-DE", "carrier": "dhl", "max_weight_g": 31500,
                                                    "countries": "DE", "cutoff_time": "23:59"})
    api(t, "PUT", "/api/v2/skus", json={"client_code": CL, "sku": "SKU-A", "title": "Kaffee", "barcode": f"4{RUN}A",
                                        "weight_g": 500, "length_mm": 100, "width_mm": 100, "height_mm": 100})


def run_flows(t: dict) -> dict:
    """Inbound (container) → putaway → B2C order → handover → VAS → return → transload, all as our own staff."""
    asn = api(t, "POST", "/api/v2/inbound", expect=201, json={"client_code": CL, "inbound_type": "container",
              "container_no": valid_container(), "container_size": "40HQ", "boxes_expected": 2,
              "lines": [{"sku": "SKU-A", "expected_qty": 20, "units_per_box": 10}]})
    if asn["status"] == "draft":  # staff-created ASNs may start submitted
        api(t, "POST", f"/api/v2/inbound/{asn['id']}/submit")
    api(t, "POST", f"/api/v2/inbound/{asn['id']}/arrive", "worker",
        json={"boxes_received": 2, "photo_ids": [photo(t, k) for k in ("door_closed", "doors_open", "seal")]})
    api(t, "POST", f"/api/v2/inbound/{asn['id']}/receive", "worker", json={"event_id": ev(), "sku": "SKU-A", "quantity": 20})
    api(t, "POST", f"/api/v2/inbound/{asn['id']}/finish", "worker", json={"photo_ids": [photo(t, "empty")]})
    for task in api(t, "GET", "/api/v2/putaway/tasks", "worker"):
        api(t, "POST", f"/api/v2/putaway/tasks/{task['id']}/confirm", "worker",
            json={"event_id": ev(), "sku": task["sku"], "location_code": "P-01", "quantity": task["remaining"]})
    order = api(t, "POST", "/api/v2/orders", expect=201, json={
        "client_code": CL, "external_ref": f"B2C-{t['slug']}", "carrier_channel": "DHL-DE", "ship_to_name": "Max Muster",
        "ship_to_street": "Ring 5", "ship_to_city": "Köln", "ship_to_zip": "50667", "ship_to_country": "DE",
        "ship_to_phone": "+49 171 5550001", "ship_to_email": "max@example.com", "lines": [{"sku": "SKU-A", "quantity": 3}]})
    released = api(t, "POST", f"/api/v2/orders/{order['id']}/release")
    wave = api(t, "POST", "/api/v1/oms/waves", json={"order_ids": [order["id"]]}, expect=201)
    alloc = wave["allocations"][0]
    api(t, "POST", f"/api/v2/waves/{wave['id']}/scan-pick", "worker", json={"event_id": ev(), "allocation_id": alloc["id"],
        "location_code": alloc["location"], "sku": "SKU-A", "quantity": 3})
    api(t, "POST", f"/api/v2/orders/{order['id']}/pack-scan", "worker", json={"event_id": ev(), "sku": "SKU-A", "quantity": 3})
    tracking = f"JJD{uuid.uuid4().hex[:10].upper()}"
    api(t, "POST", f"/api/v2/orders/{order['id']}/packages", "worker", expect=201, json={"tracking_no": tracking, "weight_g": 1500})
    manifest = api(t, "POST", "/api/v2/manifests", "worker", json={"carrier": "dhl"}, expect=201)
    api(t, "POST", f"/api/v2/manifests/{manifest['id']}/scan", "worker", json={"tracking_no": tracking})
    shipped = api(t, "POST", f"/api/v2/manifests/{manifest['id']}/close", "worker")
    vas = api(t, "POST", "/api/v2/vas", expect=201, json={"client_code": CL, "service_type": "photo", "sku": "SKU-A", "quantity": 2})
    api(t, "POST", f"/api/v2/vas/{vas['id']}/start", "worker")
    api(t, "POST", f"/api/v2/vas/{vas['id']}/complete", "worker", json={"done_qty": 2, "location_code": "A-01"})
    rma = api(t, "POST", "/api/v2/returns", expect=201, json={"client_code": CL, "original_order_ref": order["external_ref"],
              "tracking_no": f"RET-{t['slug']}", "lines": [{"sku": "SKU-A", "expected_qty": 1}]})
    api(t, "POST", "/api/v2/returns/receive", "worker", json={"code": f"RET-{t['slug']}"})
    api(t, "POST", f"/api/v2/returns/{rma['id']}/inspect", "worker", json={"sku": "SKU-A", "quantity": 1, "grade": "A",
        "disposition": "restock", "use_state": "sealed"})
    api(t, "POST", f"/api/v2/returns/{rma['id']}/complete", "worker")
    number = valid_container()
    container = api(t, "POST", "/api/v2/transload/containers", expect=201, json={"client_code": CL, "container_no": number,
                    "container_size": "40HQ", "arrival_date": date.today().isoformat(), "dests": [{"dest": "FRA1", "pallets": 1, "boxes": 10}]})
    api(t, "POST", f"/api/v2/transload/containers/{container['id']}/gate-in", "worker",
        json={"photo_ids": [photo(t, k) for k in ("door_closed", "doors_open", "seal")]})
    pallet = container["pallets"][0]["code"]
    api(t, "POST", f"/api/v2/transload/pallets/{pallet.replace('|', '%7C')}/receive", "worker", json={"boxes": 10, "location_code": "BUF-01"})
    api(t, "POST", f"/api/v2/transload/containers/{container['id']}/close", "worker", json={"photo_ids": [photo(t, "empty")]})
    return {"order": order, "released": released, "shipped": shipped}


def daily_monitor(tid: str) -> dict:
    with main.SessionLocal() as db:
        out = billing.accrue_storage(db, tid, date.today() - timedelta(days=1))
        monitor.run_monitors(db, tid)
        return out


def add_dimensionless_stock(tid: str) -> None:
    with main.SessionLocal() as db:
        sku = main.SKU(tenant_id=tid, sku=f"NODIM-{RUN}", client_code=CL, on_hand=5)
        db.add(sku)
        db.flush()
        loc = db.scalar(select(main.WarehouseLocation).where(main.WarehouseLocation.tenant_id == tid, main.WarehouseLocation.code == "A-01"))
        db.add(main.InventoryLot(tenant_id=tid, sku_id=sku.id, location_id=loc.id, lot_code="L-NODIM", quantity=5))
        db.commit()


def exception_categories(tid: str) -> set:
    with main.SessionLocal() as db:
        return set(db.scalars(select(WmsException.category).where(WmsException.tenant_id == tid)).all())


# ── 0.10 test_hub_no_charge ─────────────────────────────────────────────────

def test_hub_no_charge():
    t = make_tenant("hub", "hub")
    master_data(t, -5000)  # a seller with a negative balance
    out = run_flows(t)
    assert out["released"]["status"] == "ready_to_wave", out["released"]  # negative balance: released all the same
    assert out["shipped"]["shipped_orders"] == [out["order"]["external_ref"]]
    assert fees(t["id"]) == []
    assert balance(t["id"]) == -5000
    with main.SessionLocal() as db:
        assert db.scalar(select(func.count(BalanceTxn.id)).where(BalanceTxn.tenant_id == t["id"])) == 1  # only the opening
    add_dimensionless_stock(t["id"])
    accrual = daily_monitor(t["id"])
    assert accrual["entries"] == 0 and fees(t["id"]) == []  # no storage fee, no pallet-day fee
    cats = exception_categories(t["id"])
    assert "sku_dimensions_missing" not in cats and "client_balance" not in cats and "transload_free_days" not in cats
    # the manual fee says why, instead of "already exists"
    r = client.post("/api/v2/fees/manual", headers=t["H"]["admin"], json={"client_code": CL, "fee_code": "manual", "quantity": 1,
                    "unit_price_minor": 100, "note": "test fee", "reference": "M-1"})
    assert r.status_code == 409 and "不计费" in r.json()["detail"]
    with main.SessionLocal() as db:  # charge() itself, with a default price, returns nothing
        assert charge(db, t["id"], CL, "inbound_unit", 3, dedupe_key=f"direct:{RUN}") is None
        assert main.own_stock_enabled(db, t["id"]) is False and main.tenant_mode(db, db.get(main.Tenant, t["id"])) == "hub"


def test_stock_tenant_with_the_switch_off_does_not_charge_either(monkeypatch):
    t = make_tenant("stockoff", "stock")
    monkeypatch.setenv("WMS_ALLOW_STOCK", "0")
    master_data(t, -5000)
    out = run_flows(t)
    assert out["released"]["status"] == "ready_to_wave"
    assert fees(t["id"]) == [] and balance(t["id"]) == -5000
    assert daily_monitor(t["id"])["entries"] == 0 and fees(t["id"]) == []


def test_stock_tenant_with_the_switch_on_charges_as_before():
    t = make_tenant("stockon", "stock")
    master_data(t, 100000)
    run_flows(t)
    codes = {f.fee_code for f in fees(t["id"])}
    assert {"inbound_container_40", "inbound_unit", "outbound_order", "outbound_extra_unit", "vas_photo", "return_unit",
            "transload_container_40", "transload_pallet_in"} <= codes, codes
    assert balance(t["id"]) < 100000
    add_dimensionless_stock(t["id"])
    assert daily_monitor(t["id"])["entries"] >= 1
    assert "sku_dimensions_missing" in exception_categories(t["id"])


# ── 0.10 test_hub_no_seller_webhook ─────────────────────────────────────────

def test_hub_no_seller_webhook():
    t = make_tenant("hook", "hub")
    master_data(t, 0)
    with main.SessionLocal() as db:
        sub = WebhookSubscription(tenant_id=t["id"], client_code=CL, url="https://hooks.example.com/x", events="*",
                                  secret_enc=main.encrypt_key("whsec_test"))
        db.add(sub)
        db.flush()
        queued_before = WebhookDelivery(tenant_id=t["id"], subscription_id=sub.id, event="order.created", payload_json="{}")
        db.add(queued_before)  # one queued before the switch: it is not sent either
        db.commit()
        sub_id, queued_id = sub.id, queued_before.id
    run_flows(t)  # order.created / packed / shipped, inbound.*, return.*, transload.* would all be emitted
    with main.SessionLocal() as db:
        raise_exception(db, t["id"], "order_address", "an exception for the client", dedupe_key=f"hook:{RUN}",
                        client_code=CL, needs_client=True)
        assert openapi.emit(db, t["id"], CL, "order.created", {"x": 1}) == 0
        db.commit()
        assert db.scalar(select(func.count(WebhookDelivery.id)).where(WebhookDelivery.tenant_id == t["id"])) == 1
    calls = []

    class Spy:
        def post(self, *a, **kw):
            calls.append(a)
            raise AssertionError("no seller webhook may be sent")
    old, openapi.HTTP_CLIENT = openapi.HTTP_CLIENT, Spy()
    try:
        with main.SessionLocal() as db:
            out = openapi.deliver_webhooks(db, t["id"])
    finally:
        openapi.HTTP_CLIENT = old
    assert out["sent"] == 0 and calls == []
    with main.SessionLocal() as db:
        assert db.get(WebhookDelivery, queued_id).status == "pending" and db.get(WebhookSubscription, sub_id).active


# ── 0.10 test_client_role_off ───────────────────────────────────────────────

def sso_token(slug: str, role: str = "client", **kw) -> str:
    now = datetime.now(timezone.utc)
    claims = {"iss": "yb-hr", "aud": slug, "sub": "777", "jti": uuid.uuid4().hex, "iat": now, "exp": now + timedelta(seconds=60),
              "name": "Seller", "username": "seller", "role": role, "client_code": CL, **kw}
    return pyjwt.encode(claims, SSO, algorithm="HS256")


def test_client_role_off():
    t = make_tenant("cli", "hub", sso=True)
    r = client.post("/api/v1/auth/login", json={"tenant_slug": t["slug"], "username": "client", "password": PW})
    assert r.status_code == 403 and r.json()["detail"] == main.CLIENT_ROLE_OFF
    for path in ("/api/v1/me", "/api/v2/orders", "/api/v2/dashboard", "/api/v1/tasks", "/api/v1/operations"):
        r = client.get(path, headers=t["H"]["client"])  # a session from before ends at its next request
        assert r.status_code == 401 and r.json()["detail"] == main.CLIENT_ROLE_OFF, (path, r.text)
    r = client.get("/sso", params={"t": sso_token(t["slug"])})
    assert r.status_code == 403 and "卖家账号已停用" in r.text
    with main.SessionLocal() as db:  # no account was created or switched on by the refused sign-on
        assert not db.scalar(select(main.User.id).where(main.User.tenant_id == t["id"], main.User.hr_user_id == "777"))
    api(t, "POST", "/api/v2/clients", json={"code": CL, "name": "Owner X"}, expect=201)
    key = api(t, "POST", "/api/v2/api-keys", json={"name": "erp", "client_code": CL}, expect=201)["api_key"]
    r = client.get("/openapi/v1/ping", headers={"X-Api-Key": key})
    assert r.status_code == 403 and r.json()["detail"] == main.CLIENT_ROLE_OFF
    # staff are not affected
    me = api(t, "GET", "/api/v1/me")
    assert me["wms_mode"] == "hub" and me["own_stock"] is False


def test_client_sessions_end_when_the_switch_goes_off(monkeypatch):
    t = make_tenant("cliend", "stock")
    r = client.post("/api/v1/auth/login", json={"tenant_slug": t["slug"], "username": "client", "password": PW})
    assert r.status_code == 200, r.text
    token = {"Authorization": "Bearer " + r.json()["access_token"]}
    assert client.get("/api/v1/me", headers=token).json()["own_stock"] is True
    monkeypatch.setenv("WMS_ALLOW_STOCK", "0")
    assert client.get("/api/v1/me", headers=token).status_code == 401


# ── 0.7: what clients and workers see ───────────────────────────────────────

def test_client_no_empno_in_tasks_and_operations_in_every_mode():
    """Stock warehouse with the switch on (the only place a client signs in): assigned 是 / 否, never the number."""
    t = make_tenant("noemp", "stock")
    with main.SessionLocal() as db:
        db.add(main.WorkTask(tenant_id=t["id"], external_ref=f"T-{RUN}-1", client_code=CL, kind="inbound", assigned_employee_no="E-9",
                             payload=json.dumps({"delivery_model": "werkvertrag", "work_package_code": "WP-1", "hr_emp_nos": ["E-9"]})))
        db.add(main.WorkTask(tenant_id=t["id"], external_ref=f"T-{RUN}-2", client_code=CL, kind="inbound", payload="{}"))
        admin = db.scalar(select(main.User).where(main.User.tenant_id == t["id"], main.User.username == "worker"))
        db.add(main.Operation(tenant_id=t["id"], external_ref=f"op-{RUN}", actor_id=admin.id, employee_no="E-9", action="receipt",
                              sku="SKU-A", quantity=3, client_code=CL, notes="by E-9"))
        db.commit()
    tasks = api(t, "GET", "/api/v1/tasks", "client")
    ops = api(t, "GET", "/api/v1/operations", "client")
    text = json.dumps([tasks, ops], ensure_ascii=False)
    assert "E-9" not in text and "employee_no" not in text and "payload" not in text
    assigned = {x["external_ref"]: x["assigned"] for x in tasks}
    assert assigned == {f"T-{RUN}-1": True, f"T-{RUN}-2": False}
    assert ops and ops[0]["action"] == "receipt" and ops[0]["quantity"] == 3
    # staff still see who did it
    assert api(t, "GET", "/api/v1/operations")[0]["employee_no"] == "E-9"


def test_worker_order_view_has_no_phone_or_email_and_shipments_have_no_label():
    t = T.get("hub")
    if t is None:  # run on its own: make the hub warehouse's flows first
        t = make_tenant("hub2", "hub")
        master_data(t, 0)
        run_flows(t)
    order = next(o for o in api(t, "GET", "/api/v2/orders") if o["external_ref"] == f"B2C-{t['slug']}")
    worker = api(t, "GET", f"/api/v2/orders/{order['id']}", "worker")
    assert "ship_to_phone" not in worker and "ship_to_email" not in worker
    assert "+49 171" not in json.dumps(api(t, "GET", f"/api/v2/scan/{order['external_ref']}", "worker"))
    admin = api(t, "GET", f"/api/v2/orders/{order['id']}")
    assert admin["ship_to_phone"] == "+49 171 5550001" and admin["ship_to_email"] == "max@example.com"
    rows = api(t, "GET", "/api/v1/shipments")
    assert rows and all("label_content" not in r for r in rows) and all("has_label" in r for r in rows)


def test_client_named_worker_on_werkvertrag_is_ignored_with_exception_and_record():
    from ext.workorders import receive_work_order
    t = make_tenant("wo", "hub")
    with main.SessionLocal() as db:
        system = ExternalSystem(tenant_id=t["id"], code=f"LX-{RUN}", name="Owner WMS")
        db.add(system)
        db.flush()
        for doc_type, model in (("wv", "werkvertrag"), ("dv", "dienstvertrag"), ("au", "aueg")):
            db.add(WorkOrderMapping(tenant_id=t["id"], external_system_id=system.id, external_doc_type=doc_type, task_type="pick",
                                    work_package_code=f"WP-{doc_type.upper()}", delivery_model=model))
        db.flush()
        due = datetime.now(timezone.utc) + timedelta(days=1)
        out = {}
        for doc_type in ("wv", "dv", "au"):
            _, wo = receive_work_order(db, t["id"], system, {"doc_no": f"D-{doc_type}", "doc_type": doc_type, "task_type": "pick",
                                       "owner_code": CL, "due_at": due, "assigned_employee_no": "E-5"}, [{"sku": "SKU-A", "qty": 1}])
            out[doc_type] = wo
        db.commit()
        assert out["wv"].requested_employee_no == "" and out["dv"].requested_employee_no == ""
        assert out["au"].requested_employee_no == "E-5"  # AÜG: the client directs, the name is kept
        excs = db.scalars(select(WmsException).where(WmsException.tenant_id == t["id"], WmsException.category == "client_named_worker")).all()
        assert sorted(e.ref_no for e in excs) == ["D-dv@1", "D-wv@1"] and all("E-5" not in e.message for e in excs)
        assert all(not e.needs_client for e in excs)
        record = db.scalars(select(WorkOrderEvent).where(WorkOrderEvent.tenant_id == t["id"], WorkOrderEvent.event == "assignee_ignored")).all()
        assert len(record) == 2 and all("E-5" in r.detail for r in record)  # the compliance record keeps what was asked


# ── 0.10 test_scan_record_only ──────────────────────────────────────────────

@pytest.mark.parametrize("mode", ["hub", "labour"])
def test_scan_record_only(mode):
    t = make_tenant(f"scan{mode}", mode)
    with main.SessionLocal() as db:
        sku = main.SKU(tenant_id=t["id"], sku=f"SC-{mode}", client_code=CL, on_hand=10, location="A-01")
        db.add(sku)
        db.flush()
        loc = db.scalar(select(main.WarehouseLocation).where(main.WarehouseLocation.tenant_id == t["id"], main.WarehouseLocation.code == "A-01"))
        db.add(main.InventoryLot(tenant_id=t["id"], sku_id=sku.id, location_id=loc.id, lot_code="L1", quantity=10))
        db.commit()
        sku_id = sku.id

    def lots():
        with main.SessionLocal() as db:
            return sorted((x.location_id, x.lot_code, x.quantity, x.reserved_qty) for x in db.scalars(
                select(main.InventoryLot).where(main.InventoryLot.sku_id == sku_id)).all())
    before = lots()
    events = []
    for action, extra in (("receipt", {"quantity": 5, "location": "RCV-01"}), ("ship", {"quantity": 2}),
                          ("putaway", {"quantity": 3, "location": "P-01", "from_location": "A-01"}),
                          ("transfer", {"quantity": 3, "location": "P-01", "from_location": "A-01"})):
        event = ev()
        out = api(t, "POST", "/api/v1/scans", "worker", expect=201, json={"event_id": event, "action": action, "sku": f"SC-{mode}", **extra})
        assert out["inventory_delta"] == 0 and out["record_only"] is True and out["on_hand"] == 10, (action, out)
        events.append(event)
    assert lots() == before
    with main.SessionLocal() as db:
        sku = db.get(main.SKU, sku_id)
        assert sku.on_hand == 10 and sku.location == "A-01"
        ops = db.scalars(select(main.Operation).where(main.Operation.tenant_id == t["id"], main.Operation.external_ref.in_(events))).all()
        assert sorted(o.action for o in ops) == ["putaway", "receipt", "ship", "transfer"]
        assert db.scalar(select(func.count(main.Outbox.id)).where(main.Outbox.operation_id.in_([o.id for o in ops]))) == 4  # still to HR


def test_scan_moves_stock_only_where_own_stock_is_on():
    t = make_tenant("scanstock", "stock")
    with main.SessionLocal() as db:
        db.add(main.SKU(tenant_id=t["id"], sku="SC-S", client_code=CL, on_hand=0))
        db.commit()
    out = api(t, "POST", "/api/v1/scans", "worker", expect=201, json={"event_id": ev(), "action": "receipt", "sku": "SC-S", "quantity": 4})
    assert out["inventory_delta"] == 4 and out["record_only"] is False and out["on_hand"] == 4


# ── 0.10 empty mode + HR snapshot ───────────────────────────────────────────

def hr_snapshot(code: str, **extra) -> dict:
    day = hrsync.local_day()
    return {"version": uuid.uuid4().hex[:32], "generated_at": datetime.now(timezone.utc).isoformat(), "schema": 1,
            "warehouse_code": code, "day": day.isoformat(), "work_packages": [], "mappings": [], "skill_names": {},
            "qualifications": {}, "dispatch": [], **extra}


def test_empty_mode_with_snapshot_hub_does_not_charge_and_still_takes_hr_jobs():
    t = make_tenant("empty", "")
    job = {"ref": f"hr:J-{RUN}", "job_no": f"J-{RUN}", "title": "卸柜", "status": "open", "work_package_code": None,
           "operation_code": None, "emp_nos": ["W-1"], "due_at": None}
    with main.SessionLocal() as db:
        tenant = db.get(main.Tenant, t["id"])
        assert main.tenant_mode(db, tenant) == "stock"  # never paired, no snapshot, switch on (tests): stock as before
        hrsync.store_snapshot(db, tenant, hr_snapshot(tenant.erp_warehouse_code, wms_mode="hub", hr_jobs=[job]))
        db.commit()
        assert main.tenant_mode(db, tenant) == "hub" and not main.own_stock_enabled(db, tenant)
        db.add(Client(tenant_id=t["id"], code=CL, name="Owner X"))
        db.add(PriceItem(tenant_id=t["id"], client_code="", fee_code="inbound_unit", price_minor=100))  # a default price
        db.commit()
        assert charge(db, t["id"], CL, "inbound_unit", 5, dedupe_key=f"empty:{RUN}") is None
        db.commit()
        result = hrsync.apply_phase2(db, tenant)
        assert result["hr_jobs"]["status"] == "applied" and result["hr_jobs"]["created"] == 1, result
        assert db.scalar(select(main.WorkTask.id).where(main.WorkTask.tenant_id == t["id"], main.WorkTask.external_ref == job["ref"]))
    assert fees(t["id"]) == []
    assert api(t, "GET", "/api/v1/me")["wms_mode"] == "hub"


def test_empty_mode_never_paired_is_hub_without_the_switch_and_an_unknown_snapshot_mode_is_dropped(monkeypatch):
    t = make_tenant("empty2", "")
    with main.SessionLocal() as db:
        tenant = db.get(main.Tenant, t["id"])
        monkeypatch.setenv("WMS_ALLOW_STOCK", "0")
        assert main.tenant_mode(db, tenant) == "hub" and not main.own_stock_enabled(db, tenant)
        monkeypatch.setenv("WMS_ALLOW_STOCK", "1")
        assert main.tenant_mode(db, tenant) == "stock" and main.own_stock_enabled(db, tenant)
        hrsync.store_snapshot(db, tenant, hr_snapshot(tenant.erp_warehouse_code, wms_mode="bogus"))
        db.commit()
        assert "wms_mode" not in hrsync.snapshot_payload(hrsync.current_snapshot(db, t["id"]))
        assert main.tenant_mode(db, tenant) == "stock"  # no usable mode in the snapshot: the switch rule applies


# ── 0.10 pack without a label: 「待面单」, no placeholder ZPL ─────────────────

def test_hub_pack_without_label_is_awaiting_label_and_no_zpl():
    t = make_tenant("label", "hub")
    master_data(t, 0)
    run_flows(t)  # stock in P-01
    order = api(t, "POST", "/api/v2/orders", expect=201, json={
        "client_code": CL, "external_ref": f"AW-{RUN}", "carrier_channel": "DHL-DE", "ship_to_name": "Erika", "ship_to_street": "Weg 1",
        "ship_to_city": "Köln", "ship_to_zip": "50667", "ship_to_country": "DE", "lines": [{"sku": "SKU-A", "quantity": 1}]})
    api(t, "POST", f"/api/v2/orders/{order['id']}/release")
    wave = api(t, "POST", "/api/v1/oms/waves", json={"order_ids": [order["id"]]}, expect=201)
    alloc = wave["allocations"][0]
    api(t, "POST", f"/api/v2/waves/{wave['id']}/scan-pick", "worker", json={"event_id": ev(), "allocation_id": alloc["id"],
        "location_code": alloc["location"], "sku": "SKU-A", "quantity": 1})
    api(t, "POST", f"/api/v2/orders/{order['id']}/pack-scan", "worker", json={"event_id": ev(), "sku": "SKU-A", "quantity": 1})
    packed = api(t, "POST", f"/api/v2/orders/{order['id']}/packages", "worker", expect=201, json={"weight_g": 500})
    assert packed["status"] == "packed"  # packing is not blocked
    pkg = packed["packages"][0]
    assert pkg["awaiting_label"] is True and pkg["label_status"] == "待面单" and pkg["tracking_no"] == ""
    assert packed["tracking_no"] == ""
    with main.SessionLocal() as db:
        recs = db.scalars(select(main.ShipmentRecord).where(main.ShipmentRecord.order_id == order["id"])).all()
        assert len(recs) == 1 and recs[0].state == "awaiting_label" and recs[0].label_content == "" and recs[0].tracking_no == ""
        assert not any("^XA" in (r.label_content or "") for r in db.scalars(select(main.ShipmentRecord).where(
            main.ShipmentRecord.tenant_id == t["id"])).all())
    assert client.get(f"/api/v2/packages/{pkg['id']}/label", headers=t["H"]["worker"]).status_code == 404  # nothing to print
    # a truck leaving does not ship it while the label is missing
    manifest = api(t, "POST", "/api/v2/manifests", "worker", json={"carrier": "dhl"}, expect=201)
    with main.SessionLocal() as db:
        internal = db.get(Package, pkg["id"]).tracking_no
    api(t, "POST", f"/api/v2/manifests/{manifest['id']}/scan", "worker", expect=409, json={"tracking_no": internal})
    # the warehouse's label arrives: tracking number on, then handover as usual
    labelled = api(t, "POST", f"/api/v2/packages/{pkg['id']}/label", "worker", json={"tracking_no": f"jjd-aw-{RUN}"})
    assert labelled["packages"][0]["awaiting_label"] is False and labelled["tracking_no"] == f"JJD-AW-{RUN}".upper()
    api(t, "POST", f"/api/v2/packages/{pkg['id']}/label", "worker", expect=409, json={"tracking_no": "JJD-AGAIN"})
    api(t, "POST", f"/api/v2/manifests/{manifest['id']}/scan", "worker", json={"tracking_no": f"JJD-AW-{RUN}"})
    assert api(t, "POST", f"/api/v2/manifests/{manifest['id']}/close", "worker")["shipped_orders"] == [f"AW-{RUN}"]
    assert fees(t["id"]) == []


def test_stock_pack_without_label_keeps_the_placeholder_label():
    """Own stock (switch on, tests / demos): the old behaviour stays — a scanned tracking number gets a generated ZPL."""
    t = make_tenant("labelstock", "stock")
    master_data(t, 100000)
    out = run_flows(t)
    with main.SessionLocal() as db:
        rec = db.scalar(select(main.ShipmentRecord).where(main.ShipmentRecord.order_id == out["order"]["id"]))
        assert rec.label_content.startswith("^XA") and rec.state == "label_ready"


# ── 0.10 demo endpoints, label purchase ─────────────────────────────────────

def test_demo_endpoints_409_outside_own_stock():
    t = make_tenant("demo", "hub")
    for path in ("/api/v1/admin/demo-data", "/api/v2/admin/demo-full"):
        r = client.post(path, headers=t["H"]["admin"])
        assert r.status_code == 409 and r.json()["detail"] == main.OWN_STOCK_OFF, (path, r.text)
    with main.SessionLocal() as db:
        assert not db.scalar(select(main.User.id).where(main.User.tenant_id == t["id"], main.User.username.like("demo.%")))


def test_buy_label_refused_outside_own_stock():
    from fastapi import HTTPException
    from ext.shipping import buy_label
    t = make_tenant("buy", "hub")
    with main.SessionLocal() as db:
        user = db.scalar(select(main.User).where(main.User.tenant_id == t["id"], main.User.username == "admin"))
        with pytest.raises(HTTPException) as exc:
            buy_label(db, user, None, None, "REF", None)
        assert exc.value.status_code == 409


# ── 0.10 mode switch report (read only) ─────────────────────────────────────

def test_mode_switch_report_lists_every_item_and_writes_nothing():
    t = make_tenant("report", "hub")
    tid = t["id"]
    with main.SessionLocal() as db:
        worker = db.scalar(select(main.User).where(main.User.tenant_id == tid, main.User.username == "worker"))
        db.add(main.PickWave(tenant_id=tid, wave_no=f"WV-{RUN}", status="released"))
        ret = ReturnOrder(tenant_id=tid, rma_no=f"RMA-{RUN}", client_code=CL, status="received")
        db.add(ret)
        db.flush()
        db.add(ReturnUnit(tenant_id=tid, unit_no=f"RU-{RUN}", mode="A", return_id=ret.id, client_code=CL, status="received"))
        db.add(Manifest(tenant_id=tid, manifest_no=f"MF-{RUN}", carrier="dhl"))
        db.add(FeeEntry(tenant_id=tid, client_code=CL, fee_code="inbound_unit", quantity=1, unit_price_minor=100, amount_minor=100,
                        occurred_on=date.today(), dedupe_key=f"old:{RUN}"))
        db.add(PlatformConnection(tenant_id=tid, client_code=CL, platform="shopify", status="active"))
        db.add(WebhookSubscription(tenant_id=tid, client_code=CL, url="https://hooks.example.com/r", secret_enc=""))
        db.add(ApiKey(tenant_id=tid, client_code=CL, prefix=f"sgk_{RUN}", key_hash=uuid.uuid4().hex * 2, service_user_id=worker.id))
        acct = CarrierAccount(tenant_id=tid, code=f"DHL-{RUN}", adapter="dhl")
        db.add(acct)
        db.flush()
        db.add(LabelPurchase(tenant_id=tid, account_id=acct.id, order_id=str(uuid.uuid4()), reference=f"LP-{RUN}", status="bought"))
        db.commit()

    def counts():
        with main.SessionLocal() as db:
            return [db.scalar(select(func.count()).select_from(m).where(m.tenant_id == tid)) for m in
                    (main.PickWave, ReturnOrder, ReturnUnit, Manifest, FeeEntry, PlatformConnection, WebhookSubscription, ApiKey,
                     CarrierAccount, LabelPurchase, main.User, WmsException)]
    before = counts()
    with main.SessionLocal() as db:
        row = modeswitch.tenant_report(db, db.get(main.Tenant, tid))
    assert row["production_mode"] == "hub" and row["category"] == "explicit" and not row["clean"]
    assert set(row["open_items"]) == set(modeswitch.ITEMS), row["open_items"]
    assert row["items"]["mode_a_returns"]["return_orders"] == 1 and row["items"]["mode_a_returns"]["return_units_mode_a"] == 1
    assert row["items"]["unreconciled_fees"]["amount_minor"] == 100 and row["items"]["client_users"]["count"] == 1
    # the script: JSON for one warehouse, exit code 1 while items are open, nothing written
    import importlib.util
    spec = importlib.util.spec_from_file_location("mode_switch_report", os.path.join(os.path.dirname(__file__), "..", "scripts",
                                                                                     "mode_switch_report.py"))
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    cwd, buf = os.getcwd(), io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            code = script.main(["--json", "--slug", t["slug"]])
    finally:
        os.chdir(cwd)
    assert code == 1
    printed = json.loads(buf.getvalue())
    assert [r["slug"] for r in printed] == [t["slug"]] and set(printed[0]["open_items"]) == set(modeswitch.ITEMS)
    with contextlib.redirect_stdout(io.StringIO()):
        assert script.main(["--slug", t["slug"]]) == 1
    os.chdir(cwd)
    assert counts() == before
    text = modeswitch.render_text(printed)
    assert "开着的波次" in text and "决定" in text and "单据按建单时的行为走完" in text


def test_mode_switch_report_categories():
    with main.SessionLocal() as db:
        for name, mode, category in (("rstock", "stock", "stock"), ("rnever", "", "never_paired"), ("rlab", "labour", "explicit")):
            t = make_tenant(name, mode)
            got = modeswitch.production_mode(db, db.get(main.Tenant, t["id"]))
            assert got == ("labour" if mode == "labour" else "hub", category), (name, got)
            row = modeswitch.tenant_report(db, db.get(main.Tenant, t["id"]))
            assert row["open_items"] == ["client_users"] and row["items"]["client_users"]["count"] == 1


# ── 0.10 platform PUT: only a change TO stock is refused ────────────────────

PKEY = "plat-" + "o" * 40


def put(slug: str, expect: int = 200, **over):
    data = {"name": "Own stock PUT", "warehouse_code": "OSPUT", "wms_mode": "hub", "active": True, "hr_url": "https://hr.example.com",
            "sso_secret": "s" * 48, "ingest_key": "ybk_" + "p" * 40, **over}
    r = client.put(f"/api/v1/platform/tenants/{slug}", headers={"Authorization": f"Bearer {PKEY}"}, json=data)
    assert r.status_code == expect, (r.status_code, r.text)
    return r.json()


def test_platform_put_refuses_a_change_to_stock_and_runs_the_switch_check(monkeypatch):
    monkeypatch.setenv("WMS_PLATFORM_KEY", PKEY)
    monkeypatch.setenv("WMS_ALLOW_STOCK", "0")
    new = f"os-put-{RUN}"
    assert PL.STOCK_REFUSED in put(new, 422, wms_mode="stock")["detail"]          # new warehouse as stock
    assert put(new, wms_mode="hub")["created"] is True
    assert PL.STOCK_REFUSED in put(new, 422, wms_mode="stock")["detail"]          # hub → stock
    # a warehouse that already is stock keeps syncing (HR re-sends the current mode every time)
    monkeypatch.setenv("WMS_ALLOW_STOCK", "1")
    old = f"os-put-old-{RUN}"
    put(old, wms_mode="stock", warehouse_code="OSOLD")
    monkeypatch.setenv("WMS_ALLOW_STOCK", "0")
    again = put(old, wms_mode="stock", warehouse_code="OSOLD")
    assert again["wms_mode"] == "stock" and "mode_switch_report" not in again
    # a later mode switch runs the checklist and opens one exception for the open items
    with main.SessionLocal() as db:
        tid = db.scalar(select(main.Tenant.id).where(main.Tenant.slug == new))
        db.add(main.User(tenant_id=tid, username="seller", display_name="seller", role="client", client_code=CL,
                         password_hash=main.pwd.hash(PW)))
        db.commit()
    switched = put(new, wms_mode="labour")
    assert switched["wms_mode"] == "labour"
    report = switched["mode_switch_report"]
    assert (report["from"], report["to"], report["open_items"]) == ("hub", "labour", 1)
    assert report["items"]["client_users"]["count"] == 1
    assert "mode_switch_open_items" in exception_categories(tid)
    assert "mode_switch_report" not in put(new, wms_mode="labour")   # no switch, no report


# ── nav: billing / integrations hidden outside own stock ─────────────────────

def test_console_hides_billing_and_integrations_outside_own_stock():
    src = client.get("/static/launch.js").text
    assert "OWN_STOCK_ONLY = new Set(['billing', 'integrations'])" in src and "W.me.own_stock !== false" in src


# ── 0.10 statements: no WMS seller statement outside own stock (issue #128 review) ──

def _old_posted_fee(tid: str) -> date:
    """A posted, unbilled seller fee of last month, as left behind by a stock warehouse before the switch."""
    last_month = (date.today().replace(day=1) - timedelta(days=1)).replace(day=1)
    with main.SessionLocal() as db:
        db.add(FeeEntry(tenant_id=tid, client_code=CL, fee_code="outbound_order", quantity=1, unit_price_minor=100,
                        amount_minor=100, occurred_on=last_month, dedupe_key=f"old-{uuid.uuid4().hex}"))
        db.commit()
    return last_month


def test_statements_cannot_be_generated_or_issued_outside_own_stock(monkeypatch):
    t = make_tenant("stmt", "stock")
    period = _old_posted_fee(t["id"]).strftime("%Y-%m")
    monkeypatch.setenv("WMS_ALLOW_STOCK", "1")
    draft = api(t, "POST", "/api/v2/statements/generate", json={"period": period, "client_code": CL})
    assert len(draft) == 1 and draft[0]["status"] == "draft"
    _old_posted_fee(t["id"])  # a second old fee, still unbilled
    monkeypatch.setenv("WMS_ALLOW_STOCK", "0")  # the switch goes off: the WMS never bills from now on
    r = client.post("/api/v2/statements/generate", headers=t["H"]["admin"], json={"period": period, "client_code": CL})
    assert r.status_code == 409 and r.json()["detail"] == main.OWN_STOCK_OFF, r.text
    r = client.post(f"/api/v2/statements/{draft[0]['id']}/issue", headers=t["H"]["admin"])
    assert r.status_code == 409 and r.json()["detail"] == main.OWN_STOCK_OFF, r.text
    with main.SessionLocal() as db:
        st = db.get(Statement, draft[0]["id"])
        assert st.status == "draft" and st.issued_at is None
        assert db.scalar(select(func.count()).select_from(FeeEntry).where(
            FeeEntry.tenant_id == t["id"], FeeEntry.statement_id.is_(None))) == 1  # left for the admin to void


def test_hub_cannot_generate_statements_even_with_the_switch_on():
    t = make_tenant("stmthub", "hub")
    period = _old_posted_fee(t["id"]).strftime("%Y-%m")
    r = client.post("/api/v2/statements/generate", headers=t["H"]["admin"], json={"period": period})
    assert r.status_code == 409 and r.json()["detail"] == main.OWN_STOCK_OFF, r.text
