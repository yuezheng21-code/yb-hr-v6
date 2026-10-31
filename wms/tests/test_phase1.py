"""Transload (快拆) end to end, dropship carton marks, unplanned arrivals, labels for every printer
language, and pallet storage after the free days."""
import os
import tempfile
from datetime import date, timedelta
from urllib.parse import quote

if "DATABASE_URL" not in os.environ:
    _db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    _db.close()
    os.environ["DATABASE_URL"] = f"sqlite:///{_db.name}"
os.environ.setdefault("WMS_JWT_SECRET", "test-signing-secret-with-at-least-thirty-two-bytes")
os.environ.setdefault("WMS_ENCRYPTION_KEY", "xwzV7jz3fZ0y4S-PwWz4a5mC_BPM2Ry2fQbqE3mR9o0=")
os.environ["WMS_DISABLE_MONITOR"] = "1"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

import main  # noqa: E402
from ext.barcode import code128_modules, ean13_modules, valid_gtin  # noqa: E402
from ext.labels import TEMPLATES, render  # noqa: E402
from ext.models import HandlingUnit  # noqa: E402
from ext.units import sample_required  # noqa: E402

SLUG = "phase1-warehouse"
client = TestClient(main.app)
H: dict[str, dict] = {}
JPEG = ("data:image/jpeg;base64,/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwc"
        "KDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAABAAEBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AKp//2Q==")


def api(method, path, who="admin", expect=200, **kw):
    r = client.request(method, path, headers=H[who], **kw)
    assert r.status_code == expect, (method, path, r.status_code, r.text)
    return r.json() if r.content and r.headers.get("content-type", "").startswith("application/json") else r


def photo(kind, who="worker"):
    return api("POST", "/api/v2/photos", who, json={"kind": kind, "data_url": JPEG}, expect=201)["id"]


def q(code):
    return quote(code, safe="")


def setup_module():
    main.Base.metadata.create_all(main.engine)
    with main.SessionLocal() as db:
        if not db.scalar(select(main.Tenant).where(main.Tenant.slug == SLUG)):
            tenant = main.Tenant(slug=SLUG, name="Phase1 WH")
            db.add(tenant)
            db.flush()
            for username, role, emp, code in [("admin", "admin", "", ""), ("worker", "worker", "W-1", ""),
                                              ("client", "client", "", "TL1"), ("client2", "client", "", "TL2")]:
                db.add(main.User(tenant_id=tenant.id, username=username, display_name=username,
                                 password_hash=main.pwd.hash("Password-123456!"), role=role, employee_no=emp, client_code=code))
            for code, zone in [("RCV-01", "receiving"), ("QUAR-01", "quarantine"), ("BUF-01", "storage"), ("BUF-02", "storage"),
                               ("A-01", "storage"), ("DOCK-1", "dock")]:
                db.add(main.WarehouseLocation(tenant_id=tenant.id, code=code, name=code, zone_type=zone, capacity_units=0,
                                              pick_sequence=1))
            db.commit()
    for name in ("admin", "worker", "client", "client2"):
        r = client.post("/api/v1/auth/login", json={"tenant_slug": SLUG, "username": name, "password": "Password-123456!"})
        H[name] = {"Authorization": "Bearer " + r.json()["access_token"]}
    api("POST", "/api/v2/clients", json={"code": "TL1", "name": "Transload One"}, expect=201)
    api("POST", "/api/v2/clients", json={"code": "TL2", "name": "Other"}, expect=201)
    api("POST", "/api/v2/clients/TL1/recharge", json={"amount_minor": 100000, "reference": "init"})
    for fee, price in [("transload_container_40", 25000), ("transload_pallet_in", 300), ("transload_box", 20),
                       ("transload_pallet_out", 300), ("transload_pallet_day", 100), ("inbound_unit", 10)]:
        api("PUT", "/api/v2/price-items", json={"fee_code": fee, "price_minor": price})


def test_barcodes_and_all_printer_languages():
    assert valid_gtin("4006381333931") and not valid_gtin("4006381333932")
    assert code128_modules("X001ABCDEF").startswith("11010010000")  # start B
    assert len(ean13_modules("4006381333931")) == 95
    data = {"fnsku": {"code": "X001ABCDEF", "title": "Kaffee"}, "ean13": {"code": "4006381333931"},
            "upca": {"code": "036000291452"}, "wfs": {"code": "036000291452"}, "temu": {"code": "PSKU-123"},
            "sku": {"code": "SKU-A"}, "warning": {}, "pallet": {"code": "MSKU1234565|FRA1|P01", "dest": "FRA1"},
            "carton": {"code": "ASN-1|C001|SKU-A|10", "sku": "SKU-A", "qty": "10"}, "location": {"code": "A-01"}}
    assert set(data) == set(TEMPLATES)
    for template, item in data.items():
        for lang in ("zpl", "tspl", "epl", "dpl", "html"):
            content, _ = render(template, [item], lang, 300, 2)
            assert content
            if lang == "zpl":
                assert content.startswith("^XA") and "^PQ2" in content
            if lang == "tspl":
                assert "PRINT 1,2" in content
    # EPL/DPL have no dependable QR command: the pallet QR falls back to Code 128 inside the label
    epl, _ = render("pallet", [data["pallet"]], "epl", 203)
    assert 'B24,567,0,1' in epl and "MSKU1234565|FRA1|P01" in epl
    api("POST", "/api/v2/labels/preview", json={"template": "fnsku", "data": {"code": "X00BAD"}}, expect=422)
    api("PUT", "/api/v2/printers", json={"name": "Zebra ZT411", "brand": "zebra", "dpi": 300, "is_default": True})
    api("PUT", "/api/v2/printers", json={"name": "TSC", "brand": "tsc", "language": "dpl"}, expect=422)
    api("PUT", "/api/v2/printers", json={"name": "TSC TE210", "brand": "tsc"})
    assert {b["code"] for b in api("GET", "/api/v2/labels/meta")["brands"]} >= {"zebra", "honeywell", "tsc", "sato", "godex",
                                                                               "citizen", "brother", "datamax", "xprinter"}


def test_transload_end_to_end():
    container = api("POST", "/api/v2/transload/containers", "client", expect=201, json={
        "container_no": "MSKU1234565", "container_size": "40HQ", "arrival_date": date.today().isoformat(),
        "dests": [{"dest": "fra1", "pallets": 2, "boxes": 60, "cbm": 3}, {"dest": "DTM2", "pallets": 1, "boxes": 20}],
        "box_list": [{"code": "BX-1", "dest": "FRA1"}, {"code": "BX-2", "dest": "FRA1"}, {"code": "BX-9", "dest": "DTM2"}]})
    cid = container["id"]
    codes = [p["code"] for p in container["pallets"]]
    assert "MSKU1234565|FRA1|P01" in codes and "MSKU1234565|DTM2|P01" in codes
    api("POST", "/api/v2/transload/containers", "client", expect=409, json={"container_no": "MSKU1234565",
        "dests": [{"dest": "X", "pallets": 1}]})                                    # already forecast
    api("POST", "/api/v2/transload/containers", "client", expect=422, json={"container_no": "MSKU1234566",
        "dests": [{"dest": "X", "pallets": 1}]})                                    # wrong check digit
    appended = api("POST", f"/api/v2/transload/containers/{cid}/append", "client", json={"dest": "FRA1", "count": 2})
    assert [p["seq_no"] for p in appended["created"]] == ["P03", "P04"]             # numbering continues
    api("POST", f"/api/v2/transload/pallets/{q('MSKU1234565|FRA1|P04')}/void", "client")

    # labels: first print all, reprint needs a reason
    first = api("GET", f"/api/v2/transload/containers/{cid}/labels", "client")
    assert first.text.count("^XA") == 4                                              # default printer: Zebra, 4 non-void marks
    api("GET", f"/api/v2/transload/containers/{cid}/labels", "client", expect=422)  # nothing new to print
    api("GET", f"/api/v2/transload/containers/{cid}/labels?codes={q('MSKU1234565|FRA1|P01')}", "client", expect=409)
    api("GET", f"/api/v2/transload/containers/{cid}/labels?codes={q('MSKU1234565|FRA1|P01')}&reason=torn&language=html", "client")

    p1, p2, p3, d1 = (q(x) for x in ("MSKU1234565|FRA1|P01", "MSKU1234565|FRA1|P02", "MSKU1234565|FRA1|P03", "MSKU1234565|DTM2|P01"))
    api("POST", f"/api/v2/transload/pallets/{p1}/receive", "worker", expect=409, json={"boxes": 30})   # not gated in
    api("POST", f"/api/v2/transload/containers/{cid}/gate-in", "worker", expect=422, json={"photo_ids": [photo("empty")]})
    api("POST", f"/api/v2/transload/containers/{cid}/gate-in", "worker", expect=422, json={"photo_ids": [photo("door_closed"), photo("seal")]})  # doors open missing
    api("POST", f"/api/v2/transload/containers/{cid}/gate-in", "worker", json={"photo_ids": [photo(k) for k in ("door_closed", "doors_open", "seal")]})

    # box-by-box counting with duplicate and mixed detection
    assert api("POST", f"/api/v2/transload/pallets/{p1}/boxes", "worker", json={"box_code": "BX-1"})["warning"] == ""
    api("POST", f"/api/v2/transload/pallets/{p1}/boxes", "worker", expect=409, json={"box_code": "BX-1"})  # duplicate
    assert "Mixed" in api("POST", f"/api/v2/transload/pallets/{p1}/boxes", "worker", json={"box_code": "BX-9"})["warning"]
    assert "not on the advised" in api("POST", f"/api/v2/transload/pallets/{p1}/boxes", "worker", json={"box_code": "BX-77"})["warning"]
    api("POST", f"/api/v2/transload/pallets/{p2}/boxes", "worker", expect=409, json={"box_code": "BX-9"})   # already on P01
    assert api("POST", f"/api/v2/transload/pallets/{p1}/boxes/undo", "worker")["scanned_boxes"] == 2
    api("POST", f"/api/v2/transload/pallets/{p1}/receive", "worker", expect=409, json={"boxes": 30})      # typed ≠ scanned
    api("POST", f"/api/v2/transload/pallets/{p1}/boxes/undo?clear=true", "worker")
    api("POST", f"/api/v2/transload/pallets/{p1}/receive", "worker", json={"boxes": 30, "location_code": "BUF-01"})
    api("POST", f"/api/v2/transload/pallets/{p1}/receive", "worker", expect=409, json={"boxes": 30})      # twice
    api("POST", f"/api/v2/transload/pallets/{p2}/receive", "worker", json={"boxes": 28})
    api("POST", f"/api/v2/transload/pallets/{p2}/putaway", "worker", json={"location_code": "BUF-01"})
    api("POST", f"/api/v2/transload/pallets/{d1}/receive", "worker", json={"boxes": 20, "location_code": "BUF-02"})
    api("POST", f"/api/v2/transload/pallets/{q('MSKU1234565|FRA1|P04')}/receive", "worker", expect=409, json={"boxes": 1})  # void
    api("POST", f"/api/v2/transload/pallets/{q('MSKU1234565|FRA1|2')}/edit-boxes", "worker", json={"boxes": 29, "reason": "recount"})
    # close: P03 still unreceived → needs confirmation + empty photo
    api("POST", f"/api/v2/transload/containers/{cid}/close", "worker", expect=409, json={"photo_ids": [photo("empty")]})
    api("POST", f"/api/v2/transload/containers/{cid}/close", "worker", expect=422,
        json={"photo_ids": [photo("full")], "confirm_incomplete": True})
    closed = api("POST", f"/api/v2/transload/containers/{cid}/close", "worker",
                 json={"photo_ids": [photo("empty")], "confirm_incomplete": True})
    fra = next(r for r in closed["stats"]["by_dest"] if r["dest"] == "FRA1")
    assert fra["boxes_received"] == 59 and fra["boxes_difference"] == -1 and fra["received"] == 2
    api("POST", f"/api/v2/transload/pallets/{p3}/receive", "worker", expect=409, json={"boxes": 5})       # closed
    cats = {x["category"] for x in api("GET", "/api/v2/exceptions", "client")}
    assert {"transload_box_difference", "transload_unreceived"} <= cats

    # outbound plan: destination must match, one open plan per pallet
    api("POST", "/api/v2/transload/plans", "client", expect=409, json={"dest": "FRA1", "pallet_codes": ["MSKU1234565|DTM2|P01"]})
    plan = api("POST", "/api/v2/transload/plans", "client", expect=201,
               json={"dest": "FRA1", "pallet_codes": ["MSKU1234565|FRA1|P01", "MSKU1234565|FRA1|P02"]})
    api("POST", "/api/v2/transload/plans", "client", expect=409, json={"dest": "FRA1", "pallet_codes": ["MSKU1234565|FRA1|P01"]})
    api("GET", f"/api/v2/transload/pallets/{p1}", "client2", expect=404)                                 # other client

    # loading: photos, plan-only scanning, temp add, tail split, take-off must be confirmed back
    api("POST", "/api/v2/transload/loadings", "worker", expect=422,
        json={"plan_id": plan["id"], "dock": "D1", "photo_ids": [photo("plate"), photo("full")]})
    ld = api("POST", "/api/v2/transload/loadings", "worker", expect=201,
             json={"plan_id": plan["id"], "dock": "d1", "vehicle_no": "K-AB 123", "photo_ids": [photo("plate"), photo("dock")]})
    lid = ld["id"]
    api("POST", f"/api/v2/transload/loadings/{lid}/scan", "worker", expect=409, json={"code": "MSKU1234565|DTM2|P01"})
    api("POST", f"/api/v2/transload/loadings/{lid}/temp-add", "worker", expect=422, json={"code": "MSKU1234565|DTM2|P01"})
    api("POST", f"/api/v2/transload/loadings/{lid}/scan", "worker", json={"code": "MSKU1234565|FRA1|P01"})
    api("POST", f"/api/v2/transload/loadings/{lid}/scan", "worker", expect=409, json={"code": "MSKU1234565|FRA1|P01"})
    api("POST", f"/api/v2/transload/loadings/{lid}/scan", "worker", json={"code": "msku1234565|fra1|p02"})
    split = api("POST", f"/api/v2/transload/loadings/{lid}/split", "worker", json={"code": "MSKU1234565|FRA1|P02", "loaded_boxes": 20})
    assert split["remainder"]["label"] == "FRA1-P02R" and split["remainder"]["boxes"] == 9 and split["remainder"]["location"] == "BUF-01"
    api("POST", f"/api/v2/transload/loadings/{lid}/unbind", "worker", json={"code": "MSKU1234565|FRA1|P01"})
    api("POST", f"/api/v2/transload/loadings/{lid}/finish", "worker", expect=409, json={"photo_ids": [photo("full")]})
    api("POST", f"/api/v2/transload/loadings/{lid}/scan", "worker", expect=409, json={"code": "MSKU1234565|FRA1|P01"})
    api("POST", "/api/v2/transload/pallets/confirm-return", "worker", json={"code": "MSKU1234565|FRA1|P01"})
    api("POST", f"/api/v2/transload/loadings/{lid}/finish", "worker", expect=422, json={"photo_ids": [photo("dock")]})
    done = api("POST", f"/api/v2/transload/loadings/{lid}/finish", "worker", json={"photo_ids": [photo("full")]})
    assert done["status"] == "done" and done["pallets"] == 1 and done["boxes"] == 20 and done["left_in_warehouse"] == 1
    api("POST", f"/api/v2/transload/loadings/{lid}/scan", "worker", expect=409, json={"code": "MSKU1234565|FRA1|P01"})
    stats = api("GET", "/api/v2/transload/stats", "client")
    assert stats["in_stock"] == {"pallets": 3, "boxes": 30 + 9 + 20}
    fees = {f["fee_code"] for f in api("GET", "/api/v2/fees", "client")}
    assert {"transload_container_40", "transload_pallet_in", "transload_box", "transload_pallet_out"} <= fees
    csv = api("GET", "/api/v2/transload/pallets.csv", "client")
    assert "FRA1" in csv.text and "P02R" in csv.text

    # storage: 14 free days, day 15 is charged; the remainder keeps the original receipt date
    with main.SessionLocal() as db:
        hus = db.scalars(select(HandlingUnit).where(HandlingUnit.container_type == "transload", HandlingUnit.status == "received")).all()
        received = min(main.as_utc(h.received_at).date() for h in hus)
        rem = next(h for h in hus if h.seq_no == "P02R")
        orig = db.get(HandlingUnit, rem.remainder_of)
        assert rem.received_at == orig.received_at
    from ext.transload import accrue_transload_storage
    with main.SessionLocal() as db:
        tenant = db.scalar(select(main.Tenant).where(main.Tenant.slug == SLUG))
        assert accrue_transload_storage(db, tenant.id, received + timedelta(days=13)) == 0   # day 14: free
        assert accrue_transload_storage(db, tenant.id, received + timedelta(days=14)) == 1   # day 15: charged
        assert accrue_transload_storage(db, tenant.id, received + timedelta(days=14)) == 0   # idempotent
        db.commit()
    day15 = [f for f in api("GET", "/api/v2/fees", "client") if f["fee_code"] == "transload_pallet_day"]
    assert day15 and day15[0]["quantity"] == 3


def test_dropship_cartons_and_unplanned():
    api("PUT", "/api/v2/skus", "client", json={"sku": "DS-A", "title": "Tasse", "barcode": "4006381333931"})
    api("PUT", "/api/v2/skus", "client", json={"sku": "DS-B", "title": "Teller"})
    asn = api("POST", "/api/v2/inbound", "client", expect=201, json={"inbound_type": "parcel", "lines": [
        {"sku": "DS-A", "expected_qty": 30, "units_per_box": 10}, {"sku": "DS-B", "expected_qty": 4}]})
    gen = api("POST", f"/api/v2/inbound/{asn['id']}/cartons/generate", "client")
    assert gen["created"] == 3 and [u["expected_qty"] for u in gen["units"]] == [10, 10, 10] and gen["skipped"]
    assert api("POST", f"/api/v2/inbound/{asn['id']}/cartons/generate", "client")["created"] == 0
    mixed = api("POST", f"/api/v2/inbound/{asn['id']}/cartons/mixed", "client", expect=201,
                json={"items": [{"sku": "DS-B", "quantity": 4}]})["units"][0]
    labels = api("GET", f"/api/v2/inbound/{asn['id']}/labels?kind=carton&language=tspl", "client")
    assert labels.text.count("PRINT 1,1") == 4
    api("POST", f"/api/v2/inbound/{asn['id']}/submit", "client")
    api("POST", f"/api/v2/inbound/{asn['id']}/arrive", "worker", json={"boxes_received": 4})
    units = gen["units"]
    for u in units:
        body = {"code": u["code"]}
        if sample_required(u["code"]):
            api("POST", "/api/v2/inbound/receive-carton", "worker", expect=409, json=body)   # sample: must count
            body["counted_qty"] = u["expected_qty"]
        api("POST", "/api/v2/inbound/receive-carton", "worker", json=body)
    api("POST", "/api/v2/inbound/receive-carton", "worker", expect=409, json={"code": units[0]["code"]})   # duplicate
    api("POST", "/api/v2/inbound/receive-carton", "worker", expect=409, json={"code": mixed["code"]})    # must open
    r = api("POST", "/api/v2/inbound/receive-carton", "worker", json={"code": mixed["code"], "items": [{"sku": "DS-B", "quantity": 3}]})
    assert r["differences"] == {"DS-B": -1}
    detail = api("GET", f"/api/v2/inbound/{asn['id']}", "client")
    lines = {x["sku"]: x["received_qty"] for x in detail["lines"]}
    assert lines == {"DS-A": 30, "DS-B": 3}
    assert "carton_qty_mismatch" in {x["category"] for x in api("GET", "/api/v2/exceptions", "client")}

    # unplanned goods: photo required, held until claimed with the exact reference
    api("POST", "/api/v2/inbound/unplanned", "worker", expect=422, json={"reference": "1Z999", "photo_ids": [photo("gate_in")]})
    unp = api("POST", "/api/v2/inbound/unplanned", "worker", expect=201,
              json={"reference": "1Z999AA10123456784", "carrier": "UPS", "boxes": 2, "photo_ids": [photo("unplanned")]})
    api("POST", f"/api/v2/inbound/{unp['id']}/receive", "worker", expect=409, json={"event_id": "e-unp-1", "sku": "DS-A", "quantity": 1})
    seen = api("GET", "/api/v2/inbound/unplanned/list", "client")
    assert seen and set(seen[0]) == {"id", "asn_no", "reference", "carrier", "boxes", "arrived_at"}
    api("POST", f"/api/v2/inbound/unplanned/{unp['id']}/claim", "client", expect=403,
        json={"reference": "1Z999", "lines": [{"sku": "DS-A", "expected_qty": 2}]})
    api("POST", f"/api/v2/inbound/unplanned/{unp['id']}/claim", "client",
        json={"reference": "1z999aa10123456784", "lines": [{"sku": "DS-A", "expected_qty": 2}]})
    api("POST", f"/api/v2/inbound/{unp['id']}/receive", "worker", json={"event_id": "e-unp-2", "sku": "DS-A", "quantity": 2})

    # product label for the client's own SKU
    label = api("POST", "/api/v2/labels/sku", "client", json={"sku": "DS-A", "template": "ean13", "quantity": 3, "language": "zpl"})
    assert "^BEN" in label.text and "^PQ3" in label.text
    api("POST", "/api/v2/labels/sku", "client", expect=422, json={"sku": "DS-B", "template": "fnsku"})   # no FNSKU
