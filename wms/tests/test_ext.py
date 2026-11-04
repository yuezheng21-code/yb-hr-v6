"""End-to-end tests of the overseas-warehouse extension (/api/v2): inbound, putaway, all outbound
steps with their error-proofing, intercept, short pick, returns, VAS, counts, billing, monitors."""
import os
import tempfile
import uuid
from datetime import date, timedelta

if "DATABASE_URL" not in os.environ:
    _db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    _db.close()
    os.environ["DATABASE_URL"] = f"sqlite:///{_db.name}"
os.environ.setdefault("WMS_JWT_SECRET", "test-signing-secret-with-at-least-thirty-two-bytes")
os.environ.setdefault("WMS_ENCRYPTION_KEY", "xwzV7jz3fZ0y4S-PwWz4a5mC_BPM2Ry2fQbqE3mR9o0=")
os.environ["WMS_DISABLE_MONITOR"] = "1"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

import main  # noqa: E402
from ext.inbound import container_check_digit_ok  # noqa: E402

SLUG = "ext-warehouse"
client = TestClient(main.app)
H: dict[str, dict] = {}


def ev() -> str:
    return "ev-" + uuid.uuid4().hex


JPEG = "data:image/jpeg;base64,/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAABAAEBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AKp//2Q=="


def photo(kind: str, who: str = "worker") -> str:
    return api("POST", "/api/v2/photos", who, json={"kind": kind, "data_url": JPEG}, expect=201)["id"]


def valid_container() -> str:
    for digit in range(10):
        number = f"MSKU123456{digit}"
        if container_check_digit_ok(number):
            return number
    raise AssertionError("no valid check digit")


def api(method: str, path: str, who: str = "admin", expect: int = 200, **kw):
    response = client.request(method, path, headers=H[who], **kw)
    assert response.status_code == expect, (method, path, response.status_code, response.text)
    return response.json() if response.content else None


def setup_module():
    main.Base.metadata.create_all(main.engine)
    with main.SessionLocal() as db:
        if db.scalar(select(main.Tenant).where(main.Tenant.slug == SLUG)):
            return
        tenant = main.Tenant(slug=SLUG, name="Ext WH")
        db.add(tenant)
        db.flush()
        users = [("admin", "admin", "", ""), ("worker", "worker", "W-1", ""), ("worker2", "worker", "W-2", ""),
                 ("client", "client", "", "CL1"), ("client2", "client", "", "CL2")]
        for username, role, emp, code in users:
            db.add(main.User(tenant_id=tenant.id, username=username, display_name=username,
                             password_hash=main.pwd.hash("Password-123456!"), role=role, employee_no=emp, client_code=code))
        for code, zone, cap, mixed in [("RCV-01", "receiving", 0, True), ("QUAR-01", "quarantine", 0, True),
                                       ("RET-01", "returns", 0, True), ("A-01", "storage", 1000, True),
                                       ("P-01", "pick", 500, True), ("P-02", "pick", 500, False), ("PACK-01", "packing", 0, True)]:
            db.add(main.WarehouseLocation(tenant_id=tenant.id, code=code, name=code, zone_type=zone, capacity_units=cap,
                                          allow_mixed_sku=mixed, pick_sequence=1))
        db.commit()
    for name in ("admin", "worker", "worker2", "client", "client2"):
        r = client.post("/api/v1/auth/login", json={"tenant_slug": SLUG, "username": name, "password": "Password-123456!"})
        assert r.status_code == 200, r.text
        H[name] = {"Authorization": "Bearer " + r.json()["access_token"]}


def stock_consistent():
    with main.SessionLocal() as db:
        tenant = db.scalar(select(main.Tenant).where(main.Tenant.slug == SLUG))
        for sku in db.scalars(select(main.SKU).where(main.SKU.tenant_id == tenant.id)).all():
            lots = db.scalar(select(func.coalesce(func.sum(main.InventoryLot.quantity), 0)).where(
                main.InventoryLot.sku_id == sku.id)) or 0
            assert lots == sku.on_hand, (sku.sku, sku.on_hand, lots)
            negative = db.scalar(select(main.InventoryLot.id).where(main.InventoryLot.sku_id == sku.id,
                (main.InventoryLot.quantity < 0) | (main.InventoryLot.reserved_qty < 0)
                | (main.InventoryLot.reserved_qty > main.InventoryLot.quantity)))
            assert negative is None, sku.sku


def test_full_warehouse_flow():
    # ── master data ──
    api("POST", "/api/v2/clients", json={"code": "CL1", "name": "Client One", "credit_limit_minor": 0}, expect=201)
    api("POST", "/api/v2/clients", json={"code": "CL2", "name": "Client Two"}, expect=201)
    api("POST", "/api/v2/clients/CL1/recharge", json={"amount_minor": 50000, "reference": "bank 1"})
    for fee, price, tiers in [("inbound_unit", 20, []), ("outbound_order", 150, []), ("outbound_extra_unit", 30, []),
                              ("storage_m3_day", 50, [{"from_day": 91, "price_minor": 100}]), ("return_unit", 100, []),
                              ("vas_relabel", 20, []), ("inbound_container_40", 30000, [])]:
        api("PUT", "/api/v2/price-items", json={"fee_code": fee, "price_minor": price, "tiers": tiers})
    api("PUT", "/api/v2/carrier-channels", json={"code": "DHL-DE", "carrier": "dhl", "max_weight_g": 31500,
                                                 "countries": "DE,AT", "cutoff_time": "23:59"})
    api("PUT", "/api/v2/skus", "client", json={"sku": "SKU-A", "title": "Kaffee", "barcode": "400000000001",
        "weight_g": 500, "length_mm": 100, "width_mm": 100, "height_mm": 100, "extra_barcodes": ["ALT-A"]})
    api("PUT", "/api/v2/skus", "client", json={"sku": "SKU-B", "title": "Vitamine", "expiry_control": True,
        "min_shelf_life_days": 90, "weight_g": 100, "length_mm": 50, "width_mm": 50, "height_mm": 50})
    api("PUT", "/api/v2/skus", "client", json={"sku": "SKU-C", "title": "Kaffee neu", "weight_g": 500,
        "length_mm": 100, "width_mm": 100, "height_mm": 100})
    api("PUT", "/api/v2/skus", "client2", json={"sku": "FOREIGN", "title": "other client"})
    api("PUT", "/api/v2/skus", "client", expect=409, json={"sku": "SKU-D", "extra_barcodes": ["ALT-A"]})  # barcode clash
    api("PUT", "/api/v2/skus", "client2", expect=403, json={"sku": "SKU-A"})                               # other client's SKU

    # ── inbound ──
    api("POST", "/api/v2/inbound", "client", expect=422, json={"inbound_type": "container", "container_no": "MSKU1234560X",
        "container_size": "40HQ", "lines": [{"sku": "SKU-A", "expected_qty": 100}]})
    asn = api("POST", "/api/v2/inbound", "client", expect=201, json={"inbound_type": "container",
        "container_no": valid_container(), "container_size": "40HQ", "boxes_expected": 10,
        "lines": [{"sku": "SKU-A", "expected_qty": 100, "units_per_box": 10}, {"sku": "SKU-B", "expected_qty": 20}]})
    assert asn["status"] == "draft"
    api("POST", f"/api/v2/inbound/{asn['id']}/receive", "worker", expect=409,
        json={"event_id": ev(), "sku": "SKU-A", "quantity": 1})          # not arrived yet
    api("POST", f"/api/v2/inbound/{asn['id']}/submit", "client")
    api("POST", f"/api/v2/inbound/{asn['id']}/arrive", "worker", expect=422, json={"boxes_received": 9})  # gate-in photo missing
    api("POST", f"/api/v2/inbound/{asn['id']}/arrive", "worker", json={"boxes_received": 9, "photo_ids": [photo(k) for k in ("door_closed", "doors_open", "seal")]})
    e1 = ev()
    r = api("POST", f"/api/v2/inbound/{asn['id']}/receive", "worker", json={"event_id": e1, "sku": "ALT-A", "quantity": 60})
    assert r["putaway_task"] and r["suggested_location"]
    assert api("POST", f"/api/v2/inbound/{asn['id']}/receive", "worker",
               json={"event_id": e1, "sku": "SKU-A", "quantity": 60})["duplicate"] is True
    api("POST", f"/api/v2/inbound/{asn['id']}/receive", "worker", expect=409,
        json={"event_id": ev(), "sku": "SKU-A", "quantity": 50})          # over-receipt by a worker
    api("POST", f"/api/v2/inbound/{asn['id']}/receive", "admin",
        json={"event_id": ev(), "sku": "SKU-A", "quantity": 38, "damaged_qty": 2})
    api("POST", f"/api/v2/inbound/{asn['id']}/receive", "worker", expect=422,
        json={"event_id": ev(), "sku": "SKU-B", "quantity": 10})          # expiry missing
    held = api("POST", f"/api/v2/inbound/{asn['id']}/receive", "worker", json={"event_id": ev(), "sku": "SKU-B",
               "quantity": 10, "expiry_date": (date.today() + timedelta(days=30)).isoformat()})
    assert held["held"] is True
    api("POST", f"/api/v2/inbound/{asn['id']}/receive", "worker", expect=404,
        json={"event_id": ev(), "sku": "FOREIGN", "quantity": 1})         # other client's goods
    unexpected = api("POST", f"/api/v2/inbound/{asn['id']}/receive", "worker",
                     json={"event_id": ev(), "sku": "SKU-C", "quantity": 4})
    assert unexpected["unexpected"] is True
    api("POST", f"/api/v2/inbound/{asn['id']}/finish", "worker", expect=422)                       # empty-container photo missing
    done = api("POST", f"/api/v2/inbound/{asn['id']}/finish", "worker", json={"photo_ids": [photo("empty")]})
    assert any(d["sku"] == "SKU-B" and d["difference"] == -10 for d in done["discrepancies"])
    exc = {x["category"] for x in api("GET", "/api/v2/exceptions", "client")}
    assert {"inbound_box_count", "inbound_short_shelf_life", "inbound_unexpected_sku", "inbound_short"} <= exc

    tasks = api("GET", "/api/v2/putaway/tasks", "worker")
    task = next(t for t in tasks if t["quantity"] == 60)
    api("POST", f"/api/v2/putaway/tasks/{task['id']}/confirm", "worker", expect=409,
        json={"event_id": ev(), "sku": "SKU-B", "location_code": "P-01", "quantity": 60})   # wrong product
    api("POST", f"/api/v2/putaway/tasks/{task['id']}/confirm", "worker", expect=422,
        json={"event_id": ev(), "sku": "SKU-A", "location_code": "RCV-01", "quantity": 60})  # not a storage bin
    for t in api("GET", "/api/v2/putaway/tasks", "worker"):
        api("POST", f"/api/v2/putaway/tasks/{t['id']}/confirm", "worker",
            json={"event_id": ev(), "sku": t["sku"], "location_code": "P-01", "quantity": t["remaining"]})
    assert api("GET", f"/api/v2/inbound/{asn['id']}", "client")["status"] == "closed"
    stock_consistent()

    # ── outbound B2C: address hold → release → wave → scan pick → pack → handover ──
    bad_addr = {"external_ref": "B2C-1", "carrier_channel": "DHL-DE", "ship_to_name": "Max", "ship_to_street": "Hauptstraße",
                "ship_to_city": "Köln", "ship_to_zip": "5067", "ship_to_country": "DE", "lines": [{"sku": "SKU-A", "quantity": 3}]}
    order = api("POST", "/api/v2/orders", "client", expect=201, json=bad_addr)
    held = api("POST", f"/api/v2/orders/{order['id']}/release")
    assert held["status"] == "on_hold" and "postcode" in held["reason"]
    api("PUT", f"/api/v2/orders/{order['id']}/address", "client", json={"ship_to_zip": "50667", "ship_to_street": "Hauptstraße 5"})
    released = api("POST", f"/api/v2/orders/{order['id']}/release")
    assert released["status"] == "ready_to_wave", released
    wave = api("POST", "/api/v1/oms/waves", json={"order_ids": [order["id"]]}, expect=201)
    alloc = wave["allocations"][0]
    api("POST", f"/api/v2/waves/{wave['id']}/scan-pick", "worker", expect=409,
        json={"event_id": ev(), "allocation_id": alloc["id"], "location_code": "A-01", "sku": "SKU-A", "quantity": 3})
    api("POST", f"/api/v2/waves/{wave['id']}/scan-pick", "worker", expect=409,
        json={"event_id": ev(), "allocation_id": alloc["id"], "location_code": "P-01", "sku": "SKU-C", "quantity": 3})
    api("POST", f"/api/v2/waves/{wave['id']}/scan-pick", "worker",
        json={"event_id": ev(), "allocation_id": alloc["id"], "location_code": "P-01", "sku": "400000000001", "quantity": 3})
    api("GET", "/api/v2/pack/order/B2C-1", "worker")
    api("POST", f"/api/v2/orders/{order['id']}/pack-scan", "worker", expect=409, json={"event_id": ev(), "sku": "SKU-C"})
    api("POST", f"/api/v2/orders/{order['id']}/pack-scan", "worker", json={"event_id": ev(), "sku": "SKU-A", "quantity": 3})
    api("POST", f"/api/v2/orders/{order['id']}/pack-scan", "worker", expect=409, json={"event_id": ev(), "sku": "SKU-A"})
    api("POST", f"/api/v2/orders/{order['id']}/packages", "worker", expect=409,
        json={"tracking_no": "JJD0001", "weight_g": 400})                  # weight check: expected 1500 g
    api("POST", f"/api/v2/orders/{order['id']}/packages", "worker", expect=201,
        json={"tracking_no": "JJD0001", "weight_g": 1580})
    gls = api("POST", "/api/v2/manifests", "worker", json={"carrier": "gls"}, expect=201)
    api("POST", f"/api/v2/manifests/{gls['id']}/scan", "worker", expect=409, json={"tracking_no": "JJD0001"})
    api("POST", f"/api/v2/manifests/{gls['id']}/scan", "worker", expect=404, json={"tracking_no": "NOPE123"})
    dhl = api("POST", "/api/v2/manifests", "worker", json={"carrier": "dhl"}, expect=201)
    api("POST", f"/api/v2/manifests/{dhl['id']}/scan", "worker", json={"tracking_no": "jjd0001"})
    closed = api("POST", f"/api/v2/manifests/{dhl['id']}/close", "worker")
    assert closed["shipped_orders"] == ["B2C-1"]
    fees = api("GET", "/api/v2/fees", "client")
    assert {"outbound_order", "outbound_extra_unit", "inbound_unit", "inbound_container_40"} <= {f["fee_code"] for f in fees}
    stock_consistent()

    # ── intercept after picking ──
    o2 = api("POST", "/api/v2/orders", "client", expect=201, json={**bad_addr, "external_ref": "B2C-2",
             "ship_to_zip": "50667", "ship_to_street": "Ring 1", "lines": [{"sku": "SKU-A", "quantity": 2}]})
    api("POST", f"/api/v2/orders/{o2['id']}/release")
    w2 = api("POST", "/api/v1/oms/waves", json={"order_ids": [o2["id"]]}, expect=201)
    a2 = w2["allocations"][0]
    api("POST", f"/api/v2/waves/{w2['id']}/scan-pick", "worker",
        json={"event_id": ev(), "allocation_id": a2["id"], "location_code": "P-01", "sku": "SKU-A", "quantity": 2})
    cancelled = api("POST", f"/api/v2/orders/{o2['id']}/cancel", "client", json={"reason": "customer cancelled"})
    assert cancelled["intercept_status"] == "intercepted" and cancelled["restock"]
    api("GET", "/api/v2/pack/order/B2C-2", "worker", expect=409)
    stock_consistent()

    # ── short pick with reallocation from another bin ──
    api("POST", "/api/v2/inventory/move", "worker", json={"event_id": ev(), "sku": "SKU-A", "from_location": "P-01",
        "to_location": "P-02", "quantity": 10})
    api("POST", "/api/v2/inventory/move", "worker", expect=409, json={"event_id": ev(), "sku": "SKU-C",
        "from_location": "QUAR-01", "to_location": "P-02", "quantity": 1})   # P-02 is single-SKU (and goods are on hold)
    o3 = api("POST", "/api/v2/orders", "client", expect=201, json={**bad_addr, "external_ref": "B2C-3",
             "ship_to_zip": "50667", "ship_to_street": "Ring 2", "lines": [{"sku": "SKU-A", "quantity": 5}]})
    api("POST", f"/api/v2/orders/{o3['id']}/release")
    w3 = api("POST", "/api/v1/oms/waves", json={"order_ids": [o3["id"]]}, expect=201)
    a3 = w3["allocations"][0]
    short = api("POST", f"/api/v2/waves/{w3['id']}/short-pick", "worker",
                json={"allocation_id": a3["id"], "location_code": a3["location"], "found_qty": 2})
    assert short["short_qty"] == 3 and short["reallocated_qty"] == 3
    stock_consistent()

    # ── balance guard ──
    api("POST", "/api/v2/clients/CL1/recharge", json={"amount_minor": -1000000, "reference": "test correction"})
    o4 = api("POST", "/api/v2/orders", "client", expect=201, json={**bad_addr, "external_ref": "B2C-4",
             "ship_to_zip": "50667", "ship_to_street": "Ring 4", "lines": [{"sku": "SKU-A", "quantity": 1}]})
    assert api("POST", f"/api/v2/orders/{o4['id']}/release")["reason"].startswith("Client CL1 balance")
    api("POST", "/api/v2/clients/CL1/recharge", json={"amount_minor": 1000000, "reference": "test correction back"})

    # ── returns ──
    rma = api("POST", "/api/v2/returns", "client", expect=201, json={"original_order_ref": "B2C-1", "tracking_no": "RET-1",
              "lines": [{"sku": "SKU-A", "expected_qty": 2}]})
    api("POST", "/api/v2/returns", "client", expect=422, json={"original_order_ref": "B2C-1",
        "lines": [{"sku": "SKU-A", "expected_qty": 9}]})                 # more than shipped
    api("POST", "/api/v2/returns/receive", "worker", json={"code": "ret-1"})
    api("POST", f"/api/v2/returns/{rma['id']}/inspect", "worker", expect=409,
        json={"sku": "SKU-A", "quantity": 1, "grade": "C", "disposition": "restock"})
    api("POST", f"/api/v2/returns/{rma['id']}/inspect", "worker", json={"sku": "SKU-A", "quantity": 1, "grade": "A",
        "disposition": "restock", "use_state": "sealed"})                # 快速质检: the use state is required (UWG)
    api("POST", f"/api/v2/returns/{rma['id']}/inspect", "worker", json={"sku": "SKU-A", "quantity": 1, "grade": "C",
        "disposition": "quarantine", "use_state": "used"})
    api("POST", f"/api/v2/returns/{rma['id']}/complete", "worker")
    unknown = api("POST", "/api/v2/returns/receive", "worker", json={"code": "ZZ999888777"})
    assert unknown["matched"] is False
    listed = api("GET", "/api/v2/returns/unknown", "client")
    assert listed and "lines" not in listed[0]
    api("POST", "/api/v2/returns/claim", "client", json={"tracking_no": "zz999888777"})
    stock_consistent()

    # ── VAS relabel ──
    vas = api("POST", "/api/v2/vas", "client", expect=201, json={"service_type": "relabel", "sku": "SKU-A",
              "target_sku": "SKU-C", "quantity": 5})
    api("POST", f"/api/v2/vas/{vas['id']}/complete", "worker", expect=409, json={"done_qty": 5, "location_code": "A-01"})
    api("POST", f"/api/v2/vas/{vas['id']}/start", "worker")
    api("POST", f"/api/v2/vas/{vas['id']}/complete", "worker", expect=409, json={"done_qty": 5, "location_code": "A-01"})  # labels not printed
    api("POST", f"/api/v2/vas/{vas['id']}/labels", "worker", expect=422, json={"template": "fnsku"})  # SKU-C has no FNSKU
    label = client.post(f"/api/v2/vas/{vas['id']}/labels", headers=H["worker"], json={"template": "sku", "language": "zpl"})
    assert label.status_code == 200 and label.text.count("^XA") == 1 and "^PQ6" in label.text   # 5 + 2 % spare → 6
    api("POST", f"/api/v2/vas/{vas['id']}/labels", "worker", expect=409, json={"template": "sku"})  # reprint needs a reason
    api("POST", f"/api/v2/vas/{vas['id']}/complete", "worker", expect=409,
        json={"done_qty": 5, "location_code": "A-01", "verify_codes": ["SKU-C", "SKU-A", "SKU-C"]})  # old label found
    api("POST", f"/api/v2/vas/{vas['id']}/complete", "worker",
        json={"done_qty": 5, "location_code": "A-01", "verify_codes": ["SKU-C", "SKU-C", "SKU-C"]})
    stock_consistent()

    # ── cycle count: blind, independent recount, variance to the review flow ──
    count = api("POST", "/api/v2/counts", json={"location_codes": ["A-01"]}, expect=201)
    worker_view = api("GET", "/api/v2/counts", "worker")
    assert all(line["book_qty"] is None for t in worker_view if t["id"] == count["id"] for line in t["lines"])
    api("POST", "/api/v2/inventory/move", "worker", expect=409, json={"event_id": ev(), "sku": "SKU-C",
        "from_location": "A-01", "to_location": "P-01", "quantity": 1})  # bin frozen during the count
    api("POST", f"/api/v2/counts/{count['id']}/count", "worker", json={"location_code": "A-01", "sku": "SKU-C", "counted_qty": 4})
    api("POST", f"/api/v2/counts/{count['id']}/count", "worker", expect=409,
        json={"location_code": "A-01", "sku": "SKU-C", "counted_qty": 4})  # recount by the same person
    after = api("POST", f"/api/v2/counts/{count['id']}/count", "worker2",
                json={"location_code": "A-01", "sku": "SKU-C", "counted_qty": 4})
    assert after["status"] == "closed" and after["lines"][0]["status"] == "posted"
    assert any(x["source_event_id"].startswith("count:") for x in api("GET", "/api/v1/flow-pool"))

    # ── monitors, dashboards, billing ──
    api("POST", "/api/v2/monitors/run")
    assert not [x for x in api("GET", "/api/v2/exceptions") if x["category"] == "stock_mismatch"]
    dash = api("GET", "/api/v2/dashboard", "client")
    assert "balance_minor" in dash and dash["orders"].get("shipped") == 1
    assert "stock_by_client" not in dash  # a client sees no other clients' stock
    staff = api("GET", "/api/v2/dashboard")
    assert sum(staff["stock_by_client"].values()) == sum(staff["stock_by_zone"].values()) > 0
    acc = api("POST", "/api/v2/billing/storage-accrual", json=None)
    assert acc["entries"] >= 1
    api("POST", "/api/v2/statements/generate", json={"period": date.today().strftime("%Y-%m")}, expect=422)
    report = {r["sku"]: r for r in api("GET", "/api/v2/reports/stock", "client")}
    assert report["SKU-A"]["on_hand"] >= report["SKU-A"]["available"]
    assert api("GET", "/api/v2/scan/P-01", "worker")["type"] == "location"
    assert api("GET", "/api/v2/scan/JJD0001", "worker")["type"] == "order"
    stock_consistent()


def test_client_isolation():
    other = api("GET", "/api/v2/orders", "client2")
    assert all(o["client_code"] == "CL2" for o in other)
    order = api("GET", "/api/v2/orders", "client")[0]
    api("GET", f"/api/v2/orders/{order['id']}", "client2", expect=404)
    api("POST", "/api/v2/orders", "client2", expect=404, json={"external_ref": "X-1", "ship_to_name": "x",
        "lines": [{"sku": "SKU-A", "quantity": 1}]})
    api("POST", "/api/v2/inbound", "client2", expect=403, json={"client_code": "CL1", "inbound_type": "parcel",
        "lines": [{"sku": "SKU-A", "expected_qty": 1}]})


def test_carrier_cutoff_never_lands_on_a_weekend():
    # Regression: a stored cutoff_at (order SLA monitor, same-day dispatch KPI) is always on a working day (Mon–Fri)
    from datetime import datetime
    from types import SimpleNamespace

    from ext.outbound import WAREHOUSE_TZ, _cutoff

    channel = SimpleNamespace(cutoff_time="14:00")

    def at(day, hour):
        return datetime(2026, 6, day, hour, 0, tzinfo=WAREHOUSE_TZ)   # 2026-06-10 is a Wednesday

    assert _cutoff(None) is None
    assert _cutoff(channel, now=at(10, 9)) == at(10, 14)    # Wednesday before the cutoff → today
    assert _cutoff(channel, now=at(10, 15)) == at(11, 14)   # Wednesday after → Thursday
    assert _cutoff(channel, now=at(12, 9)) == at(12, 14)    # Friday before → Friday
    assert _cutoff(channel, now=at(12, 15)) == at(15, 14)   # Friday after → Monday
    for day, hour in ((13, 9), (13, 15), (14, 10), (14, 22)):   # Saturday / Sunday, before or after the cutoff → Monday
        assert _cutoff(channel, now=at(day, hour)) == at(15, 14), (day, hour)
