"""Inbound booking (slots, capacity, binding, confirmation), parcel scan check, and the yard:
check-in → waiting → dock → done → check-out, drop / park / pickup, driver status, monitors."""
import os
import tempfile
from datetime import datetime, timedelta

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
from ext.inbound import container_check_digit_ok  # noqa: E402
from ext.outbound import WAREHOUSE_TZ  # noqa: E402

SLUG = "yard-warehouse"
client = TestClient(main.app)
H: dict[str, dict] = {}


def api(method, path, who="admin", expect=200, **kw):
    r = client.request(method, path, headers=H[who], **kw)
    assert r.status_code == expect, (method, path, r.status_code, r.text)
    return r.json() if r.content and r.headers.get("content-type", "").startswith("application/json") else r


def cno(prefix):
    for d in range(10):
        if container_check_digit_ok(prefix + str(d)):
            return prefix + str(d)


def setup_module():
    main.Base.metadata.create_all(main.engine)
    with main.SessionLocal() as db:
        if not db.scalar(select(main.Tenant).where(main.Tenant.slug == SLUG)):
            t = main.Tenant(slug=SLUG, name="Yard WH")
            db.add(t)
            db.flush()
            for username, role, emp, code in [("admin", "admin", "", ""), ("gate", "worker", "G-1", ""), ("client", "client", "", "YC1"),
                                              ("client2", "client", "", "YC2")]:
                db.add(main.User(tenant_id=t.id, username=username, display_name=username, password_hash=main.pwd.hash("Password-123456!"),
                                 role=role, employee_no=emp, client_code=code))
            for code, zone in [("D1", "dock"), ("D2", "dock"), ("RCV", "receiving")]:
                db.add(main.WarehouseLocation(tenant_id=t.id, code=code, name=code, zone_type=zone, capacity_units=0, pick_sequence=1))
            db.commit()
    for name in ("admin", "gate", "client", "client2"):
        r = client.post("/api/v1/auth/login", json={"tenant_slug": SLUG, "username": name, "password": "Password-123456!"})
        H[name] = {"Authorization": "Bearer " + r.json()["access_token"]}
    for code in ("YC1", "YC2"):
        api("POST", "/api/v2/clients", json={"code": code, "name": code}, expect=201)
    api("PUT", "/api/v2/skus", "client", json={"sku": "Y-A", "title": "A"})


def test_booking_to_dock_and_drop_pickup():
    today = datetime.now(WAREHOUSE_TZ).date()
    wd = today.weekday()
    api("PUT", "/api/v2/booking-slot-rules", expect=422, json=[{"weekday": wd, "start": "08:00", "end": "12:00", "capacity": 1},
                                                              {"weekday": wd, "start": "11:00", "end": "13:00", "capacity": 1}])  # overlap
    api("PUT", "/api/v2/booking-slot-rules", json=[{"weekday": wd, "start": "00:00", "end": "23:59", "cargo_type": "container", "capacity": 1},
                                                   {"weekday": wd, "start": "00:00", "end": "23:59", "cargo_type": "truck", "capacity": 2}])
    c1 = cno("MSKU765432")
    asn = api("POST", "/api/v2/inbound", "client", expect=201, json={"inbound_type": "container", "container_no": c1, "container_size": "40HQ",
              "lines": [{"sku": "Y-A", "expected_qty": 10}]})
    api("POST", "/api/v2/bookings", "client2", expect=404, json={"asn_no": asn["asn_no"], "requested_date": today.isoformat()})  # not their ASN
    api("POST", "/api/v2/bookings", "client", expect=409, json={"asn_no": asn["asn_no"], "container_no": cno("TCLU123456"),
        "requested_date": today.isoformat()})                                                         # container ≠ ASN
    b = api("POST", "/api/v2/bookings", "client", expect=201, json={"asn_no": asn["asn_no"], "requested_date": today.isoformat(),
            "requested_window": "AM"})
    assert b["container_no"] == c1 and b["status"] == "requested"
    api("POST", "/api/v2/bookings", "client", expect=409, json={"asn_no": asn["asn_no"], "requested_date": today.isoformat()})   # duplicate
    api("POST", f"/api/v2/bookings/{b['id']}/schedule", expect=409, json={"day": today.isoformat(), "start": "07:00"})           # no window
    b = api("POST", f"/api/v2/bookings/{b['id']}/schedule", json={"day": today.isoformat(), "start": "00:00"})
    assert b["status"] == "scheduled"
    slots = api("GET", f"/api/v2/booking-slots?day={today.isoformat()}&cargo_type=container", "client")
    assert slots[0]["free"] == 0                                                                       # capacity 1 used
    other = api("POST", "/api/v2/bookings", "client", expect=201, json={"cargo_type": "container", "container_no": cno("TCLU123456"),
                "requested_date": today.isoformat()})
    api("POST", f"/api/v2/bookings/{other['id']}/schedule", expect=409, json={"day": today.isoformat(), "start": "00:00"})       # full
    api("POST", f"/api/v2/bookings/{other['id']}/schedule", json={"day": today.isoformat(), "start": "00:00", "override_reason": "extra crew"})
    # check-in needs the requester's confirmation
    api("POST", "/api/v2/yard/check-in", "gate", expect=409, json={"booking_no": b["booking_no"]})
    api("POST", f"/api/v2/bookings/{b['id']}/confirm", expect=422, json={})                          # staff must say who confirmed
    api("POST", f"/api/v2/bookings/{b['id']}/confirm", "client", json={})
    api("POST", "/api/v2/yard/check-in", "gate", expect=409, json={"booking_no": b["booking_no"], "container_no": cno("TCLU123456")})  # wrong box
    v = api("POST", "/api/v2/yard/check-in", "gate", expect=201, json={"booking_no": b["booking_no"], "vehicle_no": "K-AB 1", "driver_name": "Ivan"})
    assert v["status"] == "waiting" and v["container_no"] == c1
    api("POST", "/api/v2/yard/check-in", "gate", expect=409, json={"kind": "outbound", "vehicle_no": "kab1"})                      # same truck twice
    token = v["driver_link"].split("t=")[1]
    assert client.get(f"/api/v2/driver/{token}").json()["status"] == "waiting"
    board = api("GET", "/api/v2/yard/board", "gate")
    assert board["waiting"][0]["booking_no"] == b["booking_no"] and all(d["status"] == "free" for d in board["docks"])
    api("POST", f"/api/v2/yard/visits/{v['id']}/assign", "gate", json={"dock_code": "D1"})
    # a second vehicle cannot take an occupied dock
    walk = api("POST", "/api/v2/yard/check-in", "gate", expect=201, json={"kind": "outbound", "vehicle_no": "B-XY 9"})
    api("POST", f"/api/v2/yard/visits/{walk['id']}/assign", "gate", expect=409, json={"dock_code": "D1"})
    api("POST", "/api/v2/yard/check-in", "gate", expect=409, json={"vehicle_no": "NO-BOOK 1"})                  # walk-in delivery needs admin
    assert client.get(f"/api/v2/driver/{token}").json()["dock"] == "D1"
    board = api("GET", "/api/v2/yard/board", "gate")
    d1 = next(d for d in board["docks"] if d["dock"] == "D1")
    assert d1["status"] == "occupied" and d1["visits"][0]["progress"]["total"] == 10
    api("POST", f"/api/v2/yard/visits/{v['id']}/check-out", "gate", expect=409)                               # work not done
    done = api("POST", f"/api/v2/yard/visits/{v['id']}/done", "gate")
    assert "0/10" in done["warning"]
    assert client.get(f"/api/v2/driver/{token}").json()["status"] == "done"
    # driver leaves, empty container stays (甩柜): dock still occupied
    api("POST", f"/api/v2/yard/visits/{v['id']}/drop", "gate", json={"empty": True, "description": "blue 40HQ"})
    assert next(d for d in api("GET", "/api/v2/yard/board", "gate")["docks"] if d["dock"] == "D1")["status"] == "occupied"
    assert api("GET", "/api/v2/bookings", "client")[-1]["status"] in ("completed", "scheduled", "requested")
    # pickup driver goes straight to D1; checkout releases it
    pk = api("POST", "/api/v2/yard/check-in", "gate", expect=201, json={"kind": "pickup", "container_no": c1, "vehicle_no": "HH-PK 2"})
    assert pk["status"] == "at_dock" and pk["dock"] == "D1" and "D1" in pk["message"]
    api("POST", f"/api/v2/yard/visits/{pk['id']}/done", "gate")
    api("POST", f"/api/v2/yard/visits/{pk['id']}/check-out", "gate")
    board = api("GET", "/api/v2/yard/board", "gate")
    assert next(d for d in board["docks"] if d["dock"] == "D1")["status"] == "free" and not board["dropped"]
    # park a dropped container in the yard frees the dock
    api("POST", f"/api/v2/yard/visits/{walk['id']}/assign", "gate", json={"dock_code": "D2"})
    api("POST", f"/api/v2/yard/visits/{walk['id']}/drop", "gate", json={"description": "trailer HH-T 7"})
    api("POST", f"/api/v2/yard/visits/{walk['id']}/park", "gate", json={"spot": "Y-03"})
    assert next(d for d in api("GET", "/api/v2/yard/board", "gate")["docks"] if d["dock"] == "D2")["status"] == "free"
    slip = api("GET", f"/api/v2/yard/visits/{v['id']}/slip", "gate")
    assert "<svg" in slip.text and v["visit_no"] in slip.text


def test_parcels_forecast_and_scan_check():
    asn = api("POST", "/api/v2/inbound", "client", expect=201, json={"inbound_type": "parcel", "tracking_nos": "1Z111111, 1Z222222\n1Z333333",
              "lines": [{"sku": "Y-A", "expected_qty": 3}]})
    api("POST", f"/api/v2/inbound/{asn['id']}/submit", "client")
    found = api("GET", "/api/v2/inbound/by-ref/1z222222", "gate")
    assert found["asn_no"] == asn["asn_no"] and found["parcels"]["advised"] == 3
    r = api("POST", f"/api/v2/inbound/{asn['id']}/parcel-scan", "gate", json={"tracking_no": "1z111111"})
    assert r["is_advised"] and r["scanned"] == 1
    api("POST", f"/api/v2/inbound/{asn['id']}/parcel-scan", "gate", expect=409, json={"tracking_no": "1Z111111"})   # duplicate
    r = api("POST", f"/api/v2/inbound/{asn['id']}/parcel-scan", "gate", json={"tracking_no": "1Z999999"})
    assert not r["is_advised"] and r["not_advised"] == ["1Z999999"]
    api("POST", f"/api/v2/inbound/{asn['id']}/receive", "gate", json={"event_id": "yard-p-1", "sku": "Y-A", "quantity": 1})
    api("POST", f"/api/v2/inbound/{asn['id']}/finish", "gate")
    cats = {e["category"] for e in api("GET", "/api/v2/exceptions", "client")}
    assert {"parcel_not_advised", "parcels_missing"} <= cats


def test_no_show_monitor():
    # schedule tomorrow's window (today's last window is already over shortly before midnight), then move the slot into
    # the past below — the monitor only looks at the slot times
    day = datetime.now(WAREHOUSE_TZ).date() + timedelta(days=1)
    api("PUT", "/api/v2/booking-slot-rules", json=[{"weekday": w, "start": "00:00", "end": "23:59", "cargo_type": c, "capacity": 2}
                                                   for w in sorted({day.weekday(), (day - timedelta(days=1)).weekday()})
                                                   for c in ("container", "truck")])
    b = api("POST", "/api/v2/bookings", "client", expect=201, json={"cargo_type": "truck", "vehicle_no": "LATE 1", "requested_date": day.isoformat()})
    api("POST", f"/api/v2/bookings/{b['id']}/schedule", json={"day": day.isoformat(), "start": "00:00"})
    from ext.models import InboundBooking
    with main.SessionLocal() as db:
        row = db.get(InboundBooking, b["id"])
        row.slot_start, row.slot_end = main.utcnow() - timedelta(hours=5), main.utcnow() - timedelta(hours=3)
        db.commit()
    api("POST", "/api/v2/monitors/run")
    assert next(x for x in api("GET", "/api/v2/bookings?status=no_show", "client") if x["id"] == b["id"])
    assert "yard_no_show" in {e["category"] for e in api("GET", "/api/v2/exceptions", "client")}


def test_ui_layout_and_location_map():
    """Admin arranges the console modules for the warehouse; workers read it; the rack map lists every bin."""
    assert api("GET", "/api/v2/ui-layout/console", "gate")["layout"] is None
    layout = [{"group": " 现场 ", "items": ["yard", "locmap"]}, {"group": "总览", "items": ["home"]}]
    api("PUT", "/api/v2/ui-layout/console", json={"layout": layout})
    assert api("GET", "/api/v2/ui-layout/console", "gate")["layout"][0] == {"group": "现场", "items": ["yard", "locmap"]}
    api("PUT", "/api/v2/ui-layout/console", "gate", json={"layout": layout}, expect=403)
    api("PUT", "/api/v2/ui-layout/console", json={"layout": [{"group": "A", "items": ["x"]}, {"group": "B", "items": ["x"]}]}, expect=400)
    api("PUT", "/api/v2/ui-layout/console", json={"layout": None})
    assert api("GET", "/api/v2/ui-layout/console")["layout"] is None
    bins = {b["code"]: b for b in api("GET", "/api/v2/location-map", "gate")}
    assert {"D1", "D2", "RCV"} <= set(bins) and bins["D1"]["zone_type"] == "dock" and bins["RCV"]["qty"] >= 0
    api("GET", "/api/v2/location-map", "client", expect=403)


def test_floor_plan_positions():
    api("PUT", "/api/v2/ui-layout/floor", json={"layout": {"storage|A-01": {"x": 120.4, "y": 40}}})
    assert api("GET", "/api/v2/ui-layout/floor", "gate")["layout"] == {"storage|A-01": {"x": 120, "y": 40}}
    api("PUT", "/api/v2/ui-layout/floor", json={"layout": {"storage|A-01": {"x": -5, "y": 40}}}, expect=400)
    api("PUT", "/api/v2/ui-layout/floor", json={"layout": [{"group": "x", "items": []}]}, expect=400)
    api("PUT", "/api/v2/ui-layout/floor", "gate", json={"layout": {}}, expect=403)
    api("PUT", "/api/v2/ui-layout/floor", json={"layout": None})


def test_hr_job_push(monkeypatch):
    """Active work becomes HR jobs with scanned quantities; unchanged jobs are not resent; finished work closes the job."""
    from ext import hrjobs
    from ext.models import InboundLine, InboundOrder
    with main.SessionLocal() as db:
        tenant = db.scalar(select(main.Tenant).where(main.Tenant.slug == SLUG))
        tenant.erp_warehouse_code, tenant.erp_key_ciphertext = "YW1", main.encrypt_key("hr-ingest-key")
        asn = InboundOrder(tenant_id=tenant.id, asn_no="ASN-HR-1", client_code="YC1", inbound_type="container", container_no="MSKU1234565", status="receiving")
        db.add(asn)
        db.flush()
        sku = db.scalar(select(main.SKU).where(main.SKU.tenant_id == tenant.id, main.SKU.sku == "Y-A"))
        db.add(InboundLine(inbound_id=asn.id, sku_id=sku.id, sku="Y-A", expected_qty=100, received_qty=40))
        db.commit()
        sent = []
        monkeypatch.setattr(main, "ERP_INGEST_URL", "https://hr.example/api/v1/ops/ingest")
        monkeypatch.setattr(hrjobs.httpx, "post", lambda url, json, headers, timeout: sent.append((url, json, headers)) or type("R", (), {"status_code": 200, "text": ""})())
        hrjobs._sent.clear()
        assert hrjobs.push_jobs(db, tenant)["sent"] >= 1
        url, body, headers = sent[-1]
        job = next(j for j in body["jobs"] if j["reference_no"] == "MSKU1234565")
        assert url == "https://hr.example/api/v1/work-jobs/ingest" and headers["X-API-Key"] == "hr-ingest-key"
        assert (job["op_code"], job["planned_qty"], job["done_qty"], job["status"]) == ("WMS_UNLOAD", 100, 40, "open")
        assert "client_code" not in job and "YC1" not in str(job)  # work fields only
        assert hrjobs.push_jobs(db, tenant) == {"sent": 0}  # nothing changed
        asn.status, asn.received_at = "received", main.utcnow()
        db.commit()
        hrjobs.push_jobs(db, tenant)
        assert next(j for j in sent[-1][1]["jobs"] if j["reference_no"] == "MSKU1234565")["status"] == "done"


def test_live_work_board():
    """Documents in progress with progress against the time limit and operators scanning (a count)."""
    from ext.models import InboundLine, InboundOrder
    with main.SessionLocal() as db:
        tenant = db.scalar(select(main.Tenant).where(main.Tenant.slug == SLUG))
        sku = db.scalar(select(main.SKU).where(main.SKU.tenant_id == tenant.id, main.SKU.sku == "Y-A"))
        asn = InboundOrder(tenant_id=tenant.id, asn_no="ASN-LIVE-1", client_code="YC1", inbound_type="container", container_no="TGHU1234567",
                           status="receiving", arrived_at=main.utcnow() - timedelta(hours=4))
        db.add(asn)
        db.flush()
        db.add(InboundLine(inbound_id=asn.id, sku_id=sku.id, sku="Y-A", expected_qty=200, received_qty=50))
        db.add(main.Operation(tenant_id=tenant.id, external_ref="live-test-1", actor_id="x", employee_no="G-1", action="receipt",
                              sku="Y-A", quantity=5, doc_ref="ASN-LIVE-1", occurred_at=main.utcnow() - timedelta(minutes=3)))
        db.commit()
    d = api("GET", "/api/v2/live-work", "gate")
    c = next(x for x in d["cards"] if x["ref"] == "ASN-LIVE-1")
    assert (c["lane"], c["planned_qty"], c["done_qty"], c["operators"], c["risk"]) == ("unload", 200, 50, 1, "overdue")  # 4 h > 180 min
    assert "employee_no" not in str(c) and "G-1" not in str(c)
    assert d["kpi"]["active_operators"] >= 1 and d["kpi"]["overdue"] >= 1
    receipts = next(p for p in d["pulse"] if p["group"] == "in")["points"]
    assert len(receipts) == 18 and receipts[-1] >= 1  # the scan 3 minutes ago beats in the last slot
    api("PUT", "/api/v2/ui-layout/sla", json={"layout": {"unload": 300}})
    assert next(x for x in api("GET", "/api/v2/live-work", "gate")["cards"] if x["ref"] == "ASN-LIVE-1")["risk"] != "overdue"
    api("PUT", "/api/v2/ui-layout/sla", json={"layout": {"unload": 1}}, expect=400)
    api("PUT", "/api/v2/ui-layout/sla", "gate", json={"layout": {"unload": 60}}, expect=403)
    api("PUT", "/api/v2/ui-layout/sla", json={"layout": None})
    api("GET", "/api/v2/live-work", "client", expect=403)


def test_sso_from_hr(monkeypatch):
    """HR-signed one-time token signs the person in (account follows HR); replay, expiry, wrong secret refused; revoke works."""
    import jwt as pyjwt
    import uuid as _uuid
    secret = "s" * 40
    monkeypatch.setenv("WMS_SSO_SECRET", secret)

    def token(**kw):
        base = {"iss": "yb-hr", "aud": SLUG, "sub": "77", "jti": _uuid.uuid4().hex, "iat": datetime.utcnow(),
                "exp": datetime.utcnow() + timedelta(seconds=60), "name": "Ann Worker", "username": "ann",
                "role": "worker", "employee_no": "E-77", "target": "pda"}
        base.update(kw)
        return pyjwt.encode(base, secret, algorithm="HS256")

    t = token()
    r = client.get("/sso", params={"t": t})
    assert r.status_code == 200 and "segen_wms_session" in r.text and "/pda" in r.text
    session = r.text.split("sessionStorage.setItem('segen_wms_session', \"")[1].split('"')[0]
    me = client.get("/api/v1/me", headers={"Authorization": "Bearer " + session}).json()
    assert (me["role"], me["employee_no"], me["display_name"]) == ("worker", "E-77", "Ann Worker")
    # one-time: another browser (another user agent) is refused; the same browser again within seconds gets in (ext/sso.py)
    assert client.get("/sso", params={"t": t}, headers={"User-Agent": "someone-else"}).status_code == 401
    expired = pyjwt.encode({"iss": "yb-hr", "aud": SLUG, "sub": "77", "jti": "x1", "iat": datetime.utcnow() - timedelta(minutes=5),
                            "exp": datetime.utcnow() - timedelta(minutes=4), "role": "worker"}, secret, algorithm="HS256")
    assert client.get("/sso", params={"t": expired}).status_code == 401
    forged = pyjwt.encode({"iss": "yb-hr", "aud": SLUG, "sub": "77", "jti": "x2", "iat": datetime.utcnow(),
                           "exp": datetime.utcnow() + timedelta(seconds=60), "role": "admin"}, "w" * 40, algorithm="HS256")
    assert client.get("/sso", params={"t": forged}).status_code == 401
    # role follows HR on the next sign-on; revoke disables the account at once
    client.get("/sso", params={"t": token(role="admin", target="console")})
    with main.SessionLocal() as db:
        u = db.scalar(select(main.User).where(main.User.hr_user_id == "77"))
        assert (u.role, u.username) == ("admin", "hr:ann")
    rv = client.post("/api/v2/sso/revoke", json={"token": token(action="revoke")})
    assert rv.json() == {"revoked": 1}
    assert client.get("/api/v1/me", headers={"Authorization": "Bearer " + session}).status_code == 401
    assert client.get("/sso", params={"t": token(role="client")}).status_code == 403  # client needs a client code


def test_installable_app_and_scanning_assets():
    """Manifest and service worker at the root (so they cover /pda, /console, /oms); scanner library served."""
    m = client.get("/manifest.webmanifest")
    assert m.status_code == 200 and m.headers["content-type"].startswith("application/manifest+json")
    data = m.json()
    assert data["display"] == "standalone" and {s["url"].split("?")[0] for s in data["shortcuts"]} == {"/pda", "/console", "/oms"}
    for icon in data["icons"]:
        assert client.get(icon["src"]).status_code == 200
    sw = client.get("/sw.js")
    assert sw.status_code == 200 and "javascript" in sw.headers["content-type"] and sw.headers["cache-control"] == "no-cache"
    assert "/api/" in sw.text  # API calls are never answered from the cache
    for path in ("/static/scan.js", "/static/vendor/zxing.min.js"):
        assert client.get(path).status_code == 200
    for page in ("/pda", "/console", "/oms"):
        html = client.get(page).text
        assert 'rel="manifest"' in html and "/static/scan.js" in html


def test_container_photos_and_unload_video():
    """At the door: number with doors shut, doors open, seal; clients who ask also get the opening on video."""
    import base64
    jpeg = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff" + b"0" * 200).decode()
    shot = lambda k: api("POST", "/api/v2/photos", "gate", json={"kind": k, "data_url": jpeg}, expect=201)["id"]  # noqa: E731
    need = api("GET", "/api/v2/photo-requirements?step=container_in&client_code=YC1", "gate")
    assert [r["kind"] for r in need] == ["door_closed", "doors_open", "seal"] and not any(r["video"] for r in need)
    api("PUT", "/api/v2/clients/YC1", json={"require_unload_video": True})
    need = api("GET", "/api/v2/photo-requirements?step=container_in&client_code=YC1", "gate")
    assert [r["kind"] for r in need][-1] == "unload_video" and need[-1]["video"]

    c = api("POST", "/api/v2/transload/containers", "client", json={"container_no": cno("TGHU765431"), "client_code": "YC1",
                                                                     "dests": [{"dest": "FRA1", "pallets": 1, "boxes": 10}]}, expect=201)
    photos = [shot(k) for k in ("door_closed", "doors_open", "seal")]
    r = api("POST", f"/api/v2/transload/containers/{c['id']}/gate-in", "gate", json={"photo_ids": photos}, expect=422)
    assert "开柜全过程视频" in r["detail"]

    # the video comes in pieces; it counts only when complete
    blob = bytes(range(256)) * 20000  # 5.12 MB → two pieces
    v = api("POST", "/api/v2/videos", "gate", json={"kind": "unload_video", "size_bytes": len(blob), "content_type": "video/mp4"}, expect=201)
    step = v["chunk_bytes"]
    api("PUT", f"/api/v2/videos/{v['id']}/chunks/0", "gate", content=blob[:step])
    api("POST", f"/api/v2/videos/{v['id']}/finish", "gate", expect=409)  # second piece missing
    api("POST", f"/api/v2/transload/containers/{c['id']}/gate-in", "gate", json={"photo_ids": photos + [v["id"]]}, expect=409)
    api("PUT", f"/api/v2/videos/{v['id']}/chunks/1", "gate", content=blob[step:])
    api("POST", f"/api/v2/videos/{v['id']}/finish", "gate")
    api("POST", f"/api/v2/transload/containers/{c['id']}/gate-in", "gate", json={"photo_ids": photos + [v["id"]], "seal_no": "S1"})

    # playback: a short-lived link, with byte ranges; the client sees its own video, nobody else's
    link = api("GET", f"/api/v2/media/{v['id']}/link", "client")["url"]
    full = client.get(link)
    assert full.status_code == 200 and full.content == blob
    part = client.get(link, headers={"Range": f"bytes={step - 10}-{step + 9}"})
    assert part.status_code == 206 and part.content == blob[step - 10:step + 10] and part.headers["content-range"] == f"bytes {step - 10}-{step + 9}/{len(blob)}"
    api("GET", f"/api/v2/media/{v['id']}/link", "client2", expect=404)
    assert client.get(link.replace("sig=", "sig=0")).status_code == 403
    api("PUT", "/api/v2/clients/YC1", json={"require_unload_video": False})
