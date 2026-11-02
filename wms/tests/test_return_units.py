"""退货逐件记录 (专项方案 W1 / W2 / W4 / W7 / W10 / W12): per-unit flow in mode A (our stock, a return order released from a
work order) and mode B (the owner's stock, a WorkTask), required photos refused on the server, battery stop and the BATTERY
check, destroy approval, C / D never restocked, the old inspect still works and leaves units, the P0 gates (leased worker,
unqualified worker, function test on the CDW package), HR work events (contract C1) once per step, fees per step with the
return_unit guard, the client export and webhooks without personal data, grade standards versioned."""
import base64
import csv
import io
import json
import os
import tempfile
import uuid
from datetime import datetime, timedelta, timezone

if "DATABASE_URL" not in os.environ:
    _db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    _db.close()
    os.environ["DATABASE_URL"] = f"sqlite:///{_db.name}"
os.environ.setdefault("WMS_JWT_SECRET", "test-signing-secret-with-at-least-thirty-two-bytes")
os.environ.setdefault("WMS_ENCRYPTION_KEY", "xwzV7jz3fZ0y4S-PwWz4a5mC_BPM2Ry2fQbqE3mR9o0=")
os.environ["WMS_DISABLE_MONITOR"] = "1"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

import main  # noqa: E402
from ext import hrsync as HS  # noqa: E402
from ext.common import available_lots  # noqa: E402
from ext.hrjobs import hr_work_event  # noqa: E402
from main import InventoryLot  # noqa: E402
from ext.models import (Client, FeeEntry, PriceItem, PutawayTask, ReturnOrder,  # noqa: E402
                        ReturnUnitEvent, WebhookDelivery, WebhookSubscription, WmsException, WorkOrderEvent)

SLUG = f"ret-units-{uuid.uuid4().hex[:6]}"
SYS = "RU-SYS"
client = TestClient(main.app)
H: dict = {}
STATE: dict = {}
TODAY = HS.local_day()
START = (TODAY - timedelta(days=30)).isoformat()
FUTURE = (datetime.now() + timedelta(days=5)).strftime("%Y-%m-%d")
JPEG = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff" + os.urandom(64)).decode()
SOP = {"id": 41, "sop_code": "SOP-RET-UNIT", "version": 3, "hash": "cd" * 32}
# RU-CL is priced per step (no return_unit price); return_test is priced on purpose: the function test is CDW work invoiced by
# HR (ret_test → REP_TEST), the WMS never charges it to the prepaid balance
PRICES = {"return_inspect": 120, "return_grade": 80, "return_photo": 50, "return_test": 300, "return_relabel": 40,
          "return_repack": 90, "return_clean": 150, "battery_handling": 500, "destroy_unit": 200, "return_video": 70}


def api(method, path, who="admin", expect=200, **kw):
    r = client.request(method, path, headers=H[who], **kw)
    assert r.status_code == expect, (method, path, r.status_code, r.text)
    return r.json() if "json" in r.headers.get("content-type", "") else r.text


def mapping_row(doc_type, task_type, package, model, release="task", **kw):
    return {"external_system_code": SYS, "external_doc_type": doc_type, "owner_code": None, "task_type": task_type,
            "work_package_code": package, "operation_code": kw.get("operation_code", ""), "delivery_model": model,
            "daily_capacity": 0, "capacity_unit": "orders", "release_target": release, "sop_revision": kw.get("sop"),
            "required_evidence": [], "required_skills": []}


def snapshot():
    """HR's downlink for this warehouse: returns package (Werkvertrag, Yuan Bo) whose grading needs RET_GRADING L2, test /
    repair package (Dienstvertrag, CDW) that needs FUNC_TEST L2, an aueg package; ann does both, leo is leased, cem is
    placed on returns but has no skills, bea holds BATTERY."""
    return {"version": uuid.uuid4().hex[:32], "generated_at": datetime.now(timezone.utc).isoformat(), "schema": 1,
            "warehouse_code": "RUW", "day": TODAY.isoformat(),
            "work_packages": [
                {"package_no": "WP-RET", "name": "Retouren", "delivery_model": "werkvertrag", "status": "active", "valid_from": START,
                 "valid_until": None, "required_skills": [], "operation_skills": {"RET_GRADE": [{"code": "RET_GRADING", "min_level": 2}]},
                 "sop": None},
                {"package_no": "WP-CDW", "name": "Test / Modultausch", "delivery_model": "dienstvertrag", "status": "active",
                 "valid_from": START, "valid_until": None, "required_skills": [{"code": "FUNC_TEST", "min_level": 2}],
                 "operation_skills": {}, "sop": None},
                {"package_no": "WP-AU", "name": "Überlassung", "delivery_model": "aueg", "status": "active", "valid_from": START,
                 "valid_until": None, "required_skills": [], "operation_skills": {}, "sop": None}],
            "mappings": [
                mapping_row("rma", "return_inspection", "WP-RET", "werkvertrag", release="return", operation_code="RET_INSPECT", sop=SOP),
                mapping_row("return", "return_inspection", "WP-RET", "werkvertrag", release="task", operation_code="RET_INSPECT", sop=SOP),
                mapping_row("", "repair", "WP-CDW", "dienstvertrag", operation_code="REP_TEST")],
            "qualifications": {
                "W-1": {"skills": {"RET_GRADING": 2, "FUNC_TEST": 2}, "valid_until": None, "allowed_packages": ["WP-CDW", "WP-RET"],
                        "delivery_models": ["dienstvertrag", "werkvertrag"], "skills_valid_until": {}},
                "W-2": {"skills": {"RET_GRADING": 3, "FUNC_TEST": 3, "BATTERY": 1}, "valid_until": None, "allowed_packages": ["WP-AU"],
                        "delivery_models": ["aueg"], "skills_valid_until": {}},
                "W-3": {"skills": {}, "valid_until": None, "allowed_packages": ["WP-RET"], "delivery_models": ["werkvertrag"],
                        "skills_valid_until": {}},
                "W-4": {"skills": {"RET_GRADING": 2, "BATTERY": 1}, "valid_until": None, "allowed_packages": ["WP-RET"],
                        "delivery_models": ["werkvertrag"], "skills_valid_until": {"BATTERY": None}}},
            "dispatch": [], "skill_names": {"RET_GRADING": "外观分级", "FUNC_TEST": "功能测试", "BATTERY": "锂电池处理"},
            "sop_revisions": [{"id": 41, "sop_code": "SOP-RET-UNIT", "revision_no": 3, "version_label": "3.0", "title": "退货逐件初检",
                               "sha256": "cd" * 32, "change_class": "major", "summary": "",
                               "steps": [{"key": "s1", "title": "开箱", "how": "沿封口开箱，先拍内容照", "checks": ["配件齐全"],
                                          "evidence": ["开箱内容照"]}]}]}


def setup_module():
    main.Base.metadata.create_all(main.engine)
    main.ensure_added_columns()
    with main.SessionLocal() as db:
        tenant = main.Tenant(slug=SLUG, name="Return units WH", erp_warehouse_code="RUW")
        db.add(tenant)
        db.flush()
        for username, role, emp, cc in [("admin", "admin", "", ""), ("ann", "worker", "W-1", ""), ("leo", "worker", "W-2", ""),
                                        ("cem", "worker", "W-3", ""), ("bea", "worker", "W-4", ""), ("cl", "client", "", "RU-CL")]:
            db.add(main.User(tenant_id=tenant.id, username=username, display_name=username, role=role, employee_no=emp,
                             client_code=cc, password_hash=main.pwd.hash("Password-123456!")))
        db.add(Client(tenant_id=tenant.id, code="RU-CL", name="Seller CL", balance_minor=1_000_000))
        db.add(Client(tenant_id=tenant.id, code="RU-LEG", name="Legacy seller", balance_minor=1_000_000))
        db.add(main.SKU(tenant_id=tenant.id, sku="RU-PHONE", title="Phone", client_code="RU-CL", declared_value_minor=30000))
        db.add(main.SKU(tenant_id=tenant.id, sku="RU-LAPTOP", title="Laptop", client_code="RU-CL", declared_value_minor=90000))
        db.add(main.SKU(tenant_id=tenant.id, sku="RU-LEG-1", title="Legacy item", client_code="RU-LEG"))
        for code, zone in (("RET-RU", "returns"), ("QUA-RU", "quarantine"), ("STO-RU", "storage")):
            db.add(main.WarehouseLocation(tenant_id=tenant.id, code=code, zone_type=zone))
        for fee, price in PRICES.items():
            db.add(PriceItem(tenant_id=tenant.id, client_code="RU-CL", fee_code=fee, price_minor=price))
        db.add(PriceItem(tenant_id=tenant.id, client_code="RU-LEG", fee_code="return_unit", price_minor=250))
        db.add(WebhookSubscription(tenant_id=tenant.id, client_code="RU-CL", url="https://erp.example.com/hook",
                                   events="*", active=True))
        db.commit()
        STATE["tenant_id"] = tenant.id
    for name in ("admin", "ann", "leo", "cem", "bea", "cl"):
        r = client.post("/api/v1/auth/login", json={"tenant_slug": SLUG, "username": name, "password": "Password-123456!"})
        assert r.status_code == 200, r.text
        H[name] = {"Authorization": "Bearer " + r.json()["access_token"]}
    api("POST", "/api/v2/external-systems", expect=201, json={"code": SYS, "name": "Owner WMS", "system_type": "generic_csv"})
    fresh_snapshot()


def fresh_snapshot():
    with main.SessionLocal() as db:
        out = HS.store_snapshot(db, db.get(main.Tenant, STATE["tenant_id"]), snapshot())
        db.commit()
    assert out["status"] == "updated", out


def photo(kind, who="ann"):
    return api("POST", "/api/v2/photos", who=who, expect=201, json={"kind": kind, "data_url": JPEG})["id"]


def photos(*kinds, who="ann"):
    return [photo(k, who) for k in kinds]


def video(who="ann"):
    v = api("POST", "/api/v2/videos", who=who, expect=201, json={"kind": "unbox_video", "size_bytes": 12, "content_type": "video/mp4"})
    r = client.put(f"/api/v2/videos/{v['id']}/chunks/0", headers=H[who], content=b"unbox-video!")
    assert r.status_code == 200, r.text
    api("POST", f"/api/v2/videos/{v['id']}/finish", who=who)
    return v["id"]


def import_order(doc_no, doc_type, owner, extra_cols="", extra_vals=""):
    system = next(s for s in api("GET", "/api/v2/external-systems") if s["code"] == SYS)
    text = f"doc_no,doc_type,owner_code,task_type,due_at{extra_cols}\n{doc_no},{doc_type},{owner},return_inspection,{FUTURE}{extra_vals}\n"
    api("POST", "/api/v2/work-orders/import", json={"system_id": system["id"], "file_name": "o.csv", "csv_text": text})
    wo = next(o for o in api("GET", "/api/v2/work-orders", params={"system_id": system["id"], "q": doc_no, "status": ""})
              if o["external_doc_no"] == doc_no)
    api("POST", f"/api/v2/work-orders/{wo['id']}/accept")
    return api("POST", f"/api/v2/work-orders/{wo['id']}/release")


def ops(unit_id=None, ref=None):
    with main.SessionLocal() as db:
        stmt = select(main.Operation).where(main.Operation.tenant_id == STATE["tenant_id"])
        if unit_id:
            stmt = stmt.where(main.Operation.external_ref.like(f"ext:ret:{unit_id}:%"))
        if ref:
            stmt = stmt.where(main.Operation.external_ref == ref)
        rows = db.scalars(stmt.order_by(main.Operation.occurred_at)).all()
        out = []
        for op in rows:
            outbox = db.scalar(select(main.Outbox).where(main.Outbox.operation_id == op.id))
            out.append({"action": op.action, "sku": op.sku, "qty": op.quantity, "emp": op.employee_no, "notes": op.notes,
                        "event": hr_work_event(op), "outbox": outbox is not None})
        return out


def fees(unit_id):
    with main.SessionLocal() as db:
        return sorted((f.fee_code, f.amount_minor) for f in db.scalars(select(FeeEntry).where(FeeEntry.ref_id == unit_id)).all())


def refused(ref_no):
    with main.SessionLocal() as db:
        return [e.detail for e in db.scalars(select(WorkOrderEvent).where(WorkOrderEvent.tenant_id == STATE["tenant_id"],
                                                                         WorkOrderEvent.event == "qualification_refused",
                                                                         WorkOrderEvent.ref_no == ref_no)).all()]


def stock(unit_no=None, sku="RU-PHONE"):
    with main.SessionLocal() as db:
        s = db.scalar(select(main.SKU).where(main.SKU.tenant_id == STATE["tenant_id"], main.SKU.sku == sku))
        stmt = select(InventoryLot, main.WarehouseLocation).join(main.WarehouseLocation, main.WarehouseLocation.id == InventoryLot.location_id) \
            .where(InventoryLot.sku_id == s.id, InventoryLot.quantity > 0)
        if unit_no:
            stmt = stmt.where(InventoryLot.lot_code == unit_no)
        return [(loc.code, lot.lot_code, lot.stock_status, lot.quantity) for lot, loc in db.execute(stmt).all()], s.on_hand


INSPECT = {"use_state": "opened_unused", "accessories_complete": True, "lock_state": "none", "battery_state": "ok",
           "battery_health_pct": 91}
PHONE = {**INSPECT, "data_state": "pending_wipe"}  # storage devices (phone, computer …): the data is judged at inspection


# ── tests ────────────────────────────────────────────────────────────────────

def test_default_standard_is_seeded_with_a_kompatible_labels_and_channels_follow_use_state():
    std = api("GET", "/api/v2/grade-standards/resolve", who="ann")
    assert std["version"] == 1 and std["client_code"] == "" and std["work_package_code"] == ""
    names = [g["name"] for g in std["content"]["grades"]]
    assert names[0] == "A 完好可售" and not any("全新" in n for n in names)
    assert {g["code"]: g["sellable"] for g in std["content"]["grades"]} == {"A": True, "B": True, "C": False, "D": False}
    assert std["content"]["channels"]["sealed"]["channel"] == "new" and std["content"]["channels"]["opened_unused"]["channel"] == "open_box"
    assert {"destroy", "parts_harvest"} <= set(std["content"]["approval_required"])
    meta = api("GET", "/api/v2/grade-standards/meta", who="ann")
    assert meta["photo_kinds"]["outer_box"] == "外箱照（含面单）" and meta["video_kinds"] == {"unbox_video": "开箱全过程视频"}
    assert "repair" in meta["dispositions"] and "只换模块" in meta["dispositions"]["repair"]


def test_mode_a_unit_flow_with_photos_test_on_cdw_package_grading_restock_and_hr_events():
    rel = import_order("RMA-RU-1", "rma", "RU-CL", ",sku,qty", ",RU-PHONE,2")
    assert rel["internal_type"] == "return"
    rid = rel["return_order_id"]
    # parcel receipt: one ret_receipt work event per parcel (C1), the leased worker is refused (AÜG)
    r = client.post("/api/v2/returns/receive", headers=H["leo"], json={"code": "RMA-RU-1"})
    assert r.status_code == 403 and "派遣员工" in r.json()["detail"]
    api("POST", "/api/v2/returns/receive", who="ann", json={"code": "RMA-RU-1"})
    receipt = ops(ref=f"ext:ret:{rid}:receipt")
    assert len(receipt) == 1 and receipt[0]["event"] == {"op": "ret_receipt", "qty": 1, "work_ref": f"ret:{rid}:receipt"}
    assert receipt[0]["emp"] == "W-1" and receipt[0]["sku"] == "" and receipt[0]["outbox"]
    # parcel photos first (receive step of the standard), checked on the server
    r = client.post("/api/v2/return-units", headers=H["ann"], json={"return_id": rid, "sku": "RU-PHONE", "serials": [{"serial_no": "sn-a1"}]})
    assert r.status_code == 422 and "外箱照（含面单）" in r.json()["detail"] and "封口 / 胶带照" in r.json()["detail"]
    r = client.post("/api/v2/return-units", headers=H["leo"], json={"return_id": rid, "sku": "RU-PHONE", "quantity": 1})
    assert r.status_code == 403 and "派遣员工" in r.json()["detail"]
    r = client.post("/api/v2/return-units", headers=H["ann"], json={"return_id": rid, "sku": "RU-PHONE", "serials": [{"imei": "12345"}]})
    assert r.status_code == 422 and "IMEI" in r.json()["detail"]
    created = api("POST", "/api/v2/return-units", who="ann", expect=201, json={
        "return_id": rid, "sku": "RU-PHONE", "category": "phone", "serials": [{"serial_no": "sn-a1"}, {"imei": "356938035643809"}],
        "photo_ids": photos("outer_box", "parcel_seal"), "notes": "Käufer Max Mustermann, Hauptstr. 1"})
    u1, u2 = created["units"]
    assert created["count"] == 2 and u1["serial_no"] == "SN-A1" and u2["imei"] == "356938035643809" and u1["mode"] == "A"
    assert u1["sop_revision"] == {"id": 41, "code": "SOP-RET-UNIT", "no": 3, "sha256": "cd" * 32}
    assert u1["work_package_code"] == "WP-RET" and u1["grade_standard_version"] == 1 and u1["status"] == "received"
    # the same device cannot be registered twice
    r = client.post("/api/v2/return-units", headers=H["ann"], json={"return_id": rid, "sku": "RU-PHONE", "serials": [{"serial_no": "SN-A1"}]})
    assert r.status_code == 409 and u1["unit_no"] in r.json()["detail"]
    # inspection: a phone is a storage device (the data must be judged); contents + serial plate required (it has a serial)
    api("POST", f"/api/v2/return-units/{u1['id']}/start", who="ann")
    r = client.post(f"/api/v2/return-units/{u1['id']}/inspect", headers=H["ann"], json={**INSPECT, "photo_ids": photos("contents", "serial_plate")})
    assert r.status_code == 422 and r.json()["detail"].startswith("先判断有没有存储：选「没有存储」或「待擦除」")
    r = client.post(f"/api/v2/return-units/{u1['id']}/inspect", headers=H["ann"], json={**PHONE, "photo_ids": photos("contents")})
    assert r.status_code == 422 and "序列号 / IMEI 铭牌照" in r.json()["detail"] and "开箱内容照" not in r.json()["detail"]
    out = api("POST", f"/api/v2/return-units/{u1['id']}/inspect", who="ann", json={**PHONE, "photo_ids": photos("contents", "serial_plate")})
    assert out["status"] == "inspected" and out["test_required"] and "手机" in out["test_reason"] and out["evidence"]["photo_set_complete"]
    assert out["data_state"] == "pending_wipe"
    assert out["inspected_by"] == "W-1" and out["inspect_minutes"] is not None
    # grading before the R05a test is refused; the test is work of the CDW (Dienstvertrag) package mapped to 'repair'
    r = client.post(f"/api/v2/return-units/{u1['id']}/grade", headers=H["ann"], json={"grade": "A"})
    assert r.status_code == 409 and "功能测试" in r.json()["detail"]
    r = client.post(f"/api/v2/return-units/{u1['id']}/test", headers=H["cem"], json={"function_result": "pass", "photo_ids": photos("test_record")})
    assert r.status_code == 403 and "WP-CDW" in r.json()["detail"] and "没有安排" in r.json()["detail"]
    r = client.post(f"/api/v2/return-units/{u1['id']}/test", headers=H["ann"], json={"function_result": "pass"})
    assert r.status_code == 422 and "测试记录" in r.json()["detail"]
    tested = api("POST", f"/api/v2/return-units/{u1['id']}/test", who="ann",
                 json={"function_result": "pass", "serial_match": True, "test_tool": "DiagApp 4.2", "photo_ids": photos("test_record"),
                       "data_state": "wiped", "data_certificate_ref": "WIPE-RU-1"})
    assert tested["warning"] == "" and tested["data_state"] == "wiped"  # the test is mapped to the CDW package here
    # grading needs RET_GRADING L2 for this package's RET_GRADE operation: cem is placed but unqualified
    r = client.post(f"/api/v2/return-units/{u1['id']}/grade", headers=H["cem"], json={"grade": "A"})
    assert r.status_code == 403 and "外观分级" in r.json()["detail"]
    assert any("外观分级" in d for d in refused("RMA-RU-1"))
    graded = api("POST", f"/api/v2/return-units/{u1['id']}/grade", who="ann", json={"grade": "a"})
    assert (graded["grade"], graded["grade_label"], graded["channel"]) == ("A", "A 完好可售", "open_box")
    # opened: A defaults to B-stock (never back into the new-goods SKU)
    assert "不得缩短保修期" in graded["channel_label"] and graded["default_disposition"] == "b_stock"
    api("POST", f"/api/v2/return-units/{u1['id']}/evidence", who="ann", json={"photo_ids": photos("defect")})  # no new event
    r = client.post(f"/api/v2/return-units/{u1['id']}/disposition", headers=H["ann"], json={"disposition": "restock", "sop_checks_confirmed": True})
    assert r.status_code == 409 and "b_stock" in r.json()["detail"] and "UWG" in r.json()["detail"]
    r = client.post(f"/api/v2/return-units/{u1['id']}/disposition", headers=H["ann"], json={"disposition": "b_stock"})
    assert r.status_code == 409 and r.json()["detail"].startswith("SOP 检查项还没确认")
    api("POST", f"/api/v2/return-units/{u1['id']}/disposition", who="ann", json={"disposition": "b_stock", "sop_checks_confirmed": True})
    done = api("POST", f"/api/v2/return-units/{u1['id']}/release", who="ann", json={})
    assert (done["status"], done["disposition_status"], done["stock_state"]) == ("released", "done", "hold")
    assert done["putaway_task_id"] is None
    with main.SessionLocal() as db:
        lot = db.scalar(select(InventoryLot).where(InventoryLot.lot_code == u1["unit_no"]))
        assert (lot.stock_status, lot.hold_reason) == ("hold", f"B 品 / 开封品：渠道 open_box · {u1['unit_no']}")
        assert lot.id not in [x.id for x in available_lots(db, STATE["tenant_id"], lot.sku_id)]  # normal allocation never picks it
    # HR work events (C1): one per step, qty 1, work_ref ret:{unit}:{step}, no SKU / serial; extra evidence sends nothing new
    r = client.post(f"/api/v2/return-units/{u1['id']}/evidence", headers=H["ann"], json={"photo_ids": photos("defect")})
    assert r.status_code == 409  # released: the record is closed
    events = ops(u1["id"])
    assert sorted(e["event"]["op"] for e in events) == ["ret_grade", "ret_inspect", "ret_photo", "ret_test"]
    for e in events:
        step = e["event"]["op"][4:]
        assert e["event"] == {"op": f"ret_{step}", "qty": 1, "work_ref": f"ret:{u1['id']}:{step}"} and e["outbox"]
        assert (e["sku"], e["notes"], e["emp"]) == ("", "", "W-1")
    # fees per unit and step (mode A, client priced per step); the function test is CDW work: no WMS fee although priced
    assert fees(u1["id"]) == sorted([("return_grade", 80), ("return_inspect", 120), ("return_photo", 50)])
    detail = api("GET", f"/api/v2/return-units/{u1['id']}")
    steps = [e["step"] for e in detail["events"]]
    assert steps[:2] == ["receive", "start"] and {"inspect", "test", "grade", "disposition", "release", "evidence"} <= set(steps)
    inspect_event = next(e for e in detail["events"] if e["step"] == "inspect")
    assert len(inspect_event["photos"]) == 2 and all(len(p["sha256"]) == 64 for p in inspect_event["photos"])
    sop = api("GET", f"/api/v2/return-units/{u1['id']}/sop", who="ann")
    assert sop["same_revision"] and sop["revision"]["steps"][0]["title"] == "开箱" and sop["frozen"]["no"] == 3
    STATE["a"] = {"rid": rid, "u2": u2}


def test_c_and_d_never_restocked_destroy_needs_the_clients_approval_and_handover():
    rid, u2 = STATE["a"]["rid"], STATE["a"]["u2"]
    api("POST", f"/api/v2/return-units/{u2['id']}/inspect", who="ann",
        json={**PHONE, "use_state": "used", "has_defect": True, "photo_ids": photos("contents", "serial_plate", "defect")})
    api("POST", f"/api/v2/return-units/{u2['id']}/test", who="ann", json={"function_result": "fail", "photo_ids": photos("test_record")}, expect=422)
    api("POST", f"/api/v2/return-units/{u2['id']}/test", who="ann",
        json={"function_result": "fail", "fault_code": "DISP-01", "photo_ids": photos("test_record")})
    r = client.post(f"/api/v2/return-units/{u2['id']}/grade", headers=H["ann"], json={"grade": "B"})
    assert r.status_code == 409 and "不通过" in r.json()["detail"]
    graded = api("POST", f"/api/v2/return-units/{u2['id']}/grade", who="ann", json={"grade": "C"})
    assert graded["grade_sellable"] is False and graded["channel"] == "used"
    for d in ("restock", "repack_relabel", "b_stock"):
        r = client.post(f"/api/v2/return-units/{u2['id']}/disposition", headers=H["ann"], json={"disposition": d})
        assert r.status_code == 409, d
    r = client.post(f"/api/v2/return-units/{u2['id']}/disposition", headers=H["ann"], json={"disposition": "destroy", "reason": "x"})
    assert r.status_code == 409  # C may not be destroyed by the default standard (D may), …
    api("POST", f"/api/v2/return-units/{u2['id']}/grade", who="ann", json={"grade": "D"})
    r = client.post(f"/api/v2/return-units/{u2['id']}/disposition", headers=H["ann"], json={"disposition": "destroy"})
    assert r.status_code == 422 and "原因" in r.json()["detail"]
    out = api("POST", f"/api/v2/return-units/{u2['id']}/disposition", who="ann",
              json={"disposition": "destroy", "reason": "Display gebrochen, Reparatur unwirtschaftlich", "sop_checks_confirmed": True})
    assert (out["status"], out["disposition_status"], out["approval_required"]) == ("dispositioned", "awaiting_approval", True)
    lots, _ = stock(u2["unit_no"])
    assert lots == [("QUA-RU", u2["unit_no"], "damaged", 1)]  # visible on hold while it waits
    # never automatic: release refused, workers cannot approve, the client's approver must decide product or waste
    r = client.post(f"/api/v2/return-units/{u2['id']}/release", headers=H["ann"], json={"handover_ref": "EBA-1"})
    assert r.status_code == 409 and "批准" in r.json()["detail"]
    assert client.post(f"/api/v2/return-units/{u2['id']}/approve", headers=H["ann"],
                       json={"approver_name": "Li", "reason": "ok ok ok", "waste_decision": "waste"}).status_code == 403
    assert client.post(f"/api/v2/return-units/{u2['id']}/approve", headers=H["cl"],
                       json={"approver_name": "Li Wei", "reason": "kaputt, entsorgen"}).status_code == 422
    pending = api("GET", "/api/v2/return-units", who="cl", params={"disposition_status": "awaiting_approval"})
    assert [p["unit_no"] for p in pending] == [u2["unit_no"]] and "inspected_by" not in pending[0] and "notes" not in pending[0]
    # complete is refused while the unit is open
    r = client.post(f"/api/v2/returns/{rid}/complete", headers=H["ann"])
    assert r.status_code == 409 and u2["unit_no"] in r.json()["detail"] and "等客户审批" in r.json()["detail"]
    approved = api("POST", f"/api/v2/return-units/{u2['id']}/approve", who="cl",
                   json={"approver_name": "Li Wei (Seller CL)", "reason": "kaputt, entsorgen", "waste_decision": "waste"})
    assert (approved["disposition_status"], approved["approver_name"], approved["waste_decision"]) == ("approved", "Li Wei (Seller CL)", "waste")
    with main.SessionLocal() as db:
        exc = db.scalar(select(WmsException).where(WmsException.dedupe_key == f"ret-approval:{u2['id']}"))
        assert exc.status == "resolved" and exc.needs_client
    r = client.post(f"/api/v2/return-units/{u2['id']}/release", headers=H["ann"], json={"photo_ids": photos("destruction")})
    assert r.status_code == 422 and "交接单号" in r.json()["detail"]
    r = client.post(f"/api/v2/return-units/{u2['id']}/release", headers=H["ann"], json={"handover_ref": "EBA-2026-11-77"})
    assert r.status_code == 422 and "销毁 / 回收前照片" in r.json()["detail"]
    done = api("POST", f"/api/v2/return-units/{u2['id']}/release", who="ann",
               json={"handover_ref": "EBA-2026-11-77", "photo_ids": photos("destruction")})
    assert (done["status"], done["stock_state"], done["handover_ref"]) == ("released", "out", "EBA-2026-11-77")
    assert stock(u2["unit_no"])[0] == []
    assert {"ret_destroy", "ret_inspect", "ret_test", "ret_grade", "ret_photo"} <= {e["event"]["op"] for e in ops(u2["id"])}
    assert ("destroy_unit", 200) in fees(u2["id"])
    # complete: both units were charged per step → left out of return_unit (W7 guard; RU-CL has no return_unit price anyway)
    out = api("POST", f"/api/v2/returns/{rid}/complete", who="ann")
    assert out["status"] == "completed" and "2 件不再收退货处理费" in out["billing_note"]
    with main.SessionLocal() as db:
        assert db.scalar(select(FeeEntry).where(FeeEntry.dedupe_key == f"return-unit:{rid}")) is None
    summary = api("GET", "/api/v2/return-units/summary", params={"return_id": rid})
    assert summary["total"] == 2 and summary["open"] == 0 and summary["by_grade"] == {"A": 1, "D": 1}


def test_webhooks_and_client_export_carry_no_personal_data_or_staff_numbers():
    with main.SessionLocal() as db:
        rows = db.scalars(select(WebhookDelivery).where(WebhookDelivery.tenant_id == STATE["tenant_id"])).all()
        events = {r.event for r in rows}
        text = " ".join(r.payload_json for r in rows if r.event.startswith("return."))
    assert {"return.unit_graded", "return.unit_dispositioned", "return.destroy_approval_needed"} <= events
    for secret in ("SN-A1", "356938035643809", "W-1", "Mustermann", "Hauptstr"):
        assert secret not in text, secret
    csv_text = api("GET", "/api/v2/return-units/export.csv", who="cl", params={"return_id": STATE["a"]["rid"]})
    rows = list(csv.reader(io.StringIO(csv_text.lstrip("﻿"))))
    assert rows[0][:4] == ["单件号", "退货单号 / 工单号", "货主", "SKU"] and len(rows) == 3
    assert "SN-A1" in csv_text and "A 完好可售" in csv_text and "Li Wei (Seller CL)" in csv_text and "EBA-2026-11-77" in csv_text
    for secret in ("W-1", "Mustermann", "Hauptstr"):
        assert secret not in csv_text, secret
    detail = api("GET", f"/api/v2/return-units/{STATE['a']['u2']['id']}", who="cl")
    assert "actor_employee_no" not in detail["events"][0] and "released_by" not in detail
    # another client sees nothing
    with main.SessionLocal() as db:
        db.add(main.User(tenant_id=STATE["tenant_id"], username="other", display_name="o", role="client", client_code="RU-LEG",
                         password_hash=main.pwd.hash("Password-123456!")))
        db.commit()
    r = client.post("/api/v1/auth/login", json={"tenant_slug": SLUG, "username": "other", "password": "Password-123456!"})
    H["other"] = {"Authorization": "Bearer " + r.json()["access_token"]}
    assert api("GET", "/api/v2/return-units", who="other") == []
    assert client.get(f"/api/v2/return-units/{STATE['a']['u2']['id']}", headers=H["other"]).status_code == 404


def test_mode_b_task_units_no_stock_no_fees_video_battery_stop_and_battery_skill():
    rel = import_order("RET-RU-B1", "return", "RU-OWN-B")
    assert rel["internal_type"] == "task"
    tid = rel["work_task_id"]
    r = client.post("/api/v2/return-units/parcel-photos", headers=H["leo"], json={"task_id": tid, "photo_ids": [photo("outer_box", "leo")]})
    assert r.status_code == 403
    req = api("GET", "/api/v2/return-units/parcel-requirements", who="ann", params={"task_id": tid})
    assert req["mode"] == "B" and req["missing"] == ["outer_box", "parcel_seal"]
    out = api("POST", "/api/v2/return-units/parcel-photos", who="ann", json={"task_id": tid, "photo_ids": photos("outer_box", "parcel_seal")})
    assert out["missing"] == []
    units = api("POST", "/api/v2/return-units", who="ann", expect=201, json={
        "task_id": tid, "sku": "OWNER-SKU-9", "quantity": 3, "category": "computer", "declared_value_minor": 60000})["units"]
    b1, b2, b3 = units
    assert b1["mode"] == "B" and b1["client_code"] == "RU-OWN-B" and b1["sop_revision"]["code"] == "SOP-RET-UNIT" and not b1["serial_no"]
    # opened, high value → unboxing video required
    r = client.post(f"/api/v2/return-units/{b1['id']}/inspect", headers=H["ann"], json={**PHONE, "photo_ids": photos("contents")})
    assert r.status_code == 422 and "开箱全过程视频" in r.json()["detail"]
    out = api("POST", f"/api/v2/return-units/{b1['id']}/inspect", who="ann", json={**PHONE, "photo_ids": photos("contents") + [video()]})
    assert out["evidence"] == {"photo_set_complete": True, "video": True}
    api("POST", f"/api/v2/return-units/{b1['id']}/test", who="ann", json={"function_result": "ntf", "photo_ids": photos("test_record"),
                                                                           "data_state": "wiped", "data_certificate_ref": "WIPE-B1"})
    api("POST", f"/api/v2/return-units/{b1['id']}/grade", who="ann", json={"grade": "B"})
    # opened: not back into the owner's new-goods SKU either; B-stock is processed (repack / relabel) and released
    r = client.post(f"/api/v2/return-units/{b1['id']}/disposition", headers=H["ann"], json={"disposition": "repack_relabel", "sop_checks_confirmed": True})
    assert r.status_code == 409 and "b_stock" in r.json()["detail"]
    api("POST", f"/api/v2/return-units/{b1['id']}/disposition", who="ann", json={"disposition": "b_stock", "sop_checks_confirmed": True})
    r = client.post(f"/api/v2/return-units/{b1['id']}/process", headers=H["ann"], json={"action": "repack"})
    assert r.status_code == 422 and "包装完成照" in r.json()["detail"]
    api("POST", f"/api/v2/return-units/{b1['id']}/process", who="ann", json={"action": "repack", "photo_ids": photos("packed")})
    api("POST", f"/api/v2/return-units/{b1['id']}/process", who="ann", json={"action": "relabel"})
    assert client.post(f"/api/v2/return-units/{b1['id']}/process", headers=H["ann"], json={"action": "relabel"}).status_code == 409
    done = api("POST", f"/api/v2/return-units/{b1['id']}/release", who="ann", json={})
    assert done["status"] == "released" and done["stock_state"] == ""  # mode B: no stock in this WMS
    assert fees(b1["id"]) == []  # mode B: HR bills the work package, the WMS charges nothing
    assert sorted(e["event"]["op"] for e in ops(b1["id"])) == ["ret_grade", "ret_inspect", "ret_photo", "ret_relabel", "ret_repack",
                                                                  "ret_test", "ret_video"]
    # battery found at inspection: the flow stops at once, a critical exception, no photo requirement (safety first)
    stop = api("POST", f"/api/v2/return-units/{b2['id']}/inspect", who="cem", json={**INSPECT, "battery_state": "swollen"})
    assert stop["stopped"] and stop["status"] == "battery_quarantine" and "ADR 1.3" in stop["message"]
    with main.SessionLocal() as db:
        exc = db.scalar(select(WmsException).where(WmsException.dedupe_key == f"battery:{b2['id']}"))
        assert exc.severity == "critical" and exc.status == "open"
    assert ops(b2["id"]) == []  # the stopped inspection is not reported as done
    for step, body in (("grade", {"grade": "D"}), ("test", {"function_result": "pass"}), ("disposition", {"disposition": "recycle"})):
        assert client.post(f"/api/v2/return-units/{b2['id']}/{step}", headers=H["ann"], json=body).status_code == 409, step
    # only a worker with BATTERY handles it: ann has none (refused and logged), leo is leased, bea is qualified
    r = client.post(f"/api/v2/return-units/{b2['id']}/battery", headers=H["ann"], json={"result": "packed", "disposition": "recycle"})
    assert r.status_code == 403 and "BATTERY" in r.json()["detail"]
    assert any("锂电池处理" in d for d in refused("RET-RU-B1"))
    r = client.post(f"/api/v2/return-units/{b2['id']}/battery", headers=H["leo"], json={"result": "packed", "disposition": "recycle"})
    assert r.status_code == 403 and "派遣员工" in r.json()["detail"]
    r = client.post(f"/api/v2/return-units/{b2['id']}/battery", headers=H["bea"], json={"result": "packed", "disposition": "restock"})
    assert r.status_code == 409
    # a computer whose data was never judged does not go to a recycler (device contents): destroy (certified) or back to the owner
    r = client.post(f"/api/v2/return-units/{b2['id']}/battery", headers=H["bea"], json={"result": "packed", "disposition": "recycle",
                                                                                         "photo_ids": photos("battery", who="bea")})
    assert r.status_code == 409 and "还没判断数据" in r.json()["detail"]
    r = client.post(f"/api/v2/return-units/{b2['id']}/battery", headers=H["bea"], json={"result": "packed", "disposition": "destroy",
                                                                                         "reason": "Akku gebläht, Gerät zerlegen"})
    assert r.status_code == 422 and "电池状况照" in r.json()["detail"]
    out = api("POST", f"/api/v2/return-units/{b2['id']}/battery", who="bea",
              json={"result": "packed", "disposition": "destroy", "reason": "Akku gebläht, Gerät zerlegen", "photo_ids": photos("battery", who="bea")})
    assert (out["status"], out["disposition"], out["disposition_status"], out["battery_by"]) == ("dispositioned", "destroy", "awaiting_approval", "W-4")
    assert [e["event"]["op"] for e in ops(b2["id"])] == ["ret_battery"]
    body = {"approver_name": "Owner QA Frau Schulz", "reason": "Akku defekt, zur Vernichtung", "waste_decision": "waste"}
    r = client.post(f"/api/v2/return-units/{b2['id']}/approve", headers=H["admin"], json=body)
    assert r.status_code == 422 and "书面批准编号" in r.json()["detail"]
    api("POST", f"/api/v2/return-units/{b2['id']}/approve", json={**body, "approval_ref": "Mail Schulz 02.11."})
    api("POST", f"/api/v2/return-units/{b2['id']}/release", who="bea", json={"handover_ref": "EBA-4711", "photo_ids": photos("destruction", who="bea")})
    # a battery reported later on a unit already in process; a false alarm goes back where it stopped
    api("POST", f"/api/v2/return-units/{b3['id']}/battery-alert", who="leo", json={"battery_state": "damaged"})
    out = api("POST", f"/api/v2/return-units/{b3['id']}/battery", who="bea",
              json={"result": "cleared", "battery_state": "ok", "photo_ids": photos("battery", who="bea")})
    assert out["status"] == "received" and out["battery_state"] == "ok"
    api("POST", f"/api/v2/return-units/{b3['id']}/cancel", json={"reason": "doppelt gescannt"})
    summary = api("GET", "/api/v2/return-units/summary", params={"task_id": tid})
    assert summary["total"] == 2 and summary["can_complete"] and summary["by_disposition"] == {"b_stock": 1, "destroy": 1}


def test_mode_a_battery_goes_to_the_battery_location_and_back_and_repair_is_module_swap_queue():
    with main.SessionLocal() as db:
        ret = ReturnOrder(tenant_id=STATE["tenant_id"], rma_no=f"RMA-RU-C-{uuid.uuid4().hex[:4]}", client_code="RU-CL", source="advice",
                          status="received", received_at=main.utcnow())
        db.add(ret)
        db.commit()
        rid, rma = ret.id, ret.rma_no
    api("POST", "/api/v2/return-units/parcel-photos", json={"return_id": rid, "photo_ids": photos("outer_box", "parcel_seal")})
    u = api("POST", "/api/v2/return-units", who="ann", expect=201,
            json={"return_id": rid, "sku": "RU-PHONE", "category": "phone", "serials": [{"serial_no": "SN-C1"}]})["units"][0]
    api("POST", f"/api/v2/return-units/{u['id']}/inspect", who="ann", json={**PHONE, "photo_ids": photos("contents", "serial_plate")})
    api("POST", f"/api/v2/return-units/{u['id']}/test", who="ann", json={"function_result": "fail", "fault_code": "CHG-02",
                                                                          "photo_ids": photos("test_record")})
    api("POST", f"/api/v2/return-units/{u['id']}/grade", who="ann", json={"grade": "C"})
    out = api("POST", f"/api/v2/return-units/{u['id']}/disposition", who="ann", json={"disposition": "repair"})
    assert out["status"] == "awaiting_repair" and out["stock_state"] == "damaged"
    assert stock(u["unit_no"])[0] == [("QUA-RU", u["unit_no"], "damaged", 1)]
    r = client.post(f"/api/v2/return-units/{u['id']}/release", headers=H["ann"], json={})
    assert r.status_code == 409 and "只换模块" in r.json()["detail"]
    # swelling noticed while it waits: battery location (auto-created BATT-Q01), the quarantine lot moves there
    api("POST", f"/api/v2/return-units/{u['id']}/battery-alert", who="ann", json={"battery_state": "swollen"})
    assert stock(u["unit_no"])[0] == [("BATT-Q01", u["unit_no"], "damaged", 1)]
    with main.SessionLocal() as db:
        assert db.scalar(select(WmsException).where(WmsException.tenant_id == STATE["tenant_id"],
                                                    WmsException.category == "battery_location_missing")) is not None
    out = api("POST", f"/api/v2/return-units/{u['id']}/battery", who="bea", json={"result": "cleared", "battery_state": "ok",
                                                                                   "photo_ids": photos("battery", who="bea")})
    assert out["status"] == "awaiting_repair" and stock(u["unit_no"])[0] == [("QUA-RU", u["unit_no"], "damaged", 1)]
    # a false alarm: the check is work (ret_battery to HR), but no dangerous-goods packing → no battery_handling fee
    assert "battery_handling" not in [f for f, _ in fees(u["id"])]
    assert "ret_battery" in [e["event"]["op"] for e in ops(u["id"])]
    # awaiting_repair counts as handed over: the return can be completed (the repair order is the next stage)
    with main.SessionLocal() as db:
        db.get(ReturnOrder, rid).status = "inspected"
        db.commit()
    assert api("POST", f"/api/v2/returns/{rid}/complete", who="ann")["status"] == "completed"
    _, on_hand = stock()
    lots, _ = stock()
    assert sum(q for *_, q in lots) == on_hand  # book stock equals the lots (no stock leg lost)
    assert rma


def test_old_inspect_still_works_and_leaves_one_closed_unit_per_piece():
    """快速质检 (old POST /returns/{id}/inspect): no destroy, use state required and stored, only sealed goes back into the
    original SKU (UWG: an opened / used piece is B-stock on hold), refused for returns of a work package."""
    ret = api("POST", "/api/v2/returns", expect=201, json={"rma_no": f"RMA-LEG-{uuid.uuid4().hex[:4]}", "client_code": "RU-LEG",
                                                           "tracking_no": f"TRK-LEG-{uuid.uuid4().hex[:6]}",
                                                           "lines": [{"sku": "RU-LEG-1", "expected_qty": 3}]})
    api("POST", "/api/v2/returns/receive", who="ann", json={"code": ret["tracking_no"]})
    # destroy never on the quick path: per unit, with the client's approver (KrWG § 23 / ESPR)
    r = client.post(f"/api/v2/returns/{ret['id']}/inspect", headers=H["ann"],
                    json={"sku": "RU-LEG-1", "quantity": 1, "grade": "D", "disposition": "destroy", "use_state": "used"})
    assert r.status_code == 409 and r.json()["detail"].startswith("销毁要逐件走客户审批：请用「逐件处理」")
    r = client.post(f"/api/v2/returns/{ret['id']}/inspect", headers=H["ann"],
                    json={"sku": "RU-LEG-1", "quantity": 2, "grade": "A", "disposition": "restock"})
    assert r.status_code == 422 and "使用状态" in r.json()["detail"]
    out = api("POST", f"/api/v2/returns/{ret['id']}/inspect", who="ann",
              json={"sku": "RU-LEG-1", "quantity": 2, "grade": "A", "disposition": "restock", "use_state": "sealed"})
    assert out["booked_as"] == "restock" and out["warning"] == "" and out["putaway_task_id"]
    # opened / used: never back into the new-goods SKU — booked like b_stock (on hold, channel in the hold reason)
    out = api("POST", f"/api/v2/returns/{ret['id']}/inspect", who="ann",
              json={"sku": "RU-LEG-1", "quantity": 1, "grade": "A", "disposition": "restock", "use_state": "used"})
    assert out["booked_as"] == "b_stock" and out["putaway_task_id"] is None and "UWG" in out["warning"]
    with main.SessionLocal() as db:
        lot = db.scalar(select(InventoryLot).where(InventoryLot.lot_code == f"{ret['rma_no']}-A-used"))
        assert (lot.stock_status, lot.quantity) == ("hold", 1) and lot.hold_reason.startswith("B 品 / 二手：渠道 used")
        assert lot.id not in [x.id for x in available_lots(db, STATE["tenant_id"], lot.sku_id)]
    units = api("GET", "/api/v2/return-units", params={"return_id": ret["id"]})
    assert len(units) == 3 and all(u["legacy"] and u["status"] == "released" and u["disposition_status"] == "done" for u in units)
    assert sorted((u["grade"], u["use_state"], u["disposition"], u["stock_state"]) for u in units) == [
        ("A", "sealed", "restock", "available"), ("A", "sealed", "restock", "available"), ("A", "used", "b_stock", "hold")]
    assert {u["channel"] for u in units} == {"new", "used"} and all(u["grade_standard_version"] == 1 for u in units)
    with main.SessionLocal() as db:  # no destroy fee: nothing was destroyed
        assert db.scalar(select(FeeEntry).where(FeeEntry.ref_id == ret["id"], FeeEntry.fee_code == "destroy_unit")) is None
    out = api("POST", f"/api/v2/returns/{ret['id']}/complete", who="ann")
    assert out["status"] == "completed" and "含初检" in out["billing_note"]
    with main.SessionLocal() as db:
        fee = db.scalar(select(FeeEntry).where(FeeEntry.dedupe_key == f"return-unit:{ret['id']}"))
        assert fee.quantity == 3  # per-return pricing for a client priced per return
    # the legacy path sends no ret_ events (its work events stay those of the old path)
    with main.SessionLocal() as db:
        assert db.scalar(select(func.count(main.Operation.id)).where(main.Operation.external_ref.like(f"ext:ret:{units[0]['id']}%"))) == 0
    # receiving sent the parcel event once
    assert len(ops(ref=f"ext:ret:{ret['id']}:receipt")) == 1
    # a return of a work order with a work package: refused entirely (it would skip RET_GRADE skills, photos and the test)
    rel = import_order("RMA-RU-QC-WP", "rma", "RU-CL", ",sku,qty", ",RU-PHONE,1")
    api("POST", "/api/v2/returns/receive", who="ann", json={"code": "RMA-RU-QC-WP"})
    for who in ("ann", "admin"):
        r = client.post(f"/api/v2/returns/{rel['return_order_id']}/inspect", headers=H[who],
                        json={"sku": "RU-PHONE", "quantity": 1, "grade": "A", "disposition": "quarantine", "use_state": "sealed"})
        assert r.status_code == 409 and r.json()["detail"].startswith("这张退货单属于工作包，请用逐件处理")
    assert api("GET", "/api/v2/return-units", params={"return_id": rel["return_order_id"]}) == []


def test_grade_standard_versions_rules_and_most_specific_scope():
    base = api("GET", "/api/v2/grade-standards/resolve")
    content = json.loads(json.dumps(base["content"]))
    bad_name = json.loads(json.dumps(content))
    bad_name["grades"][0]["name"] = "A 全新可售"
    r = client.post("/api/v2/grade-standards", headers=H["admin"], json={"client_code": "RU-CL", "name": "CL 标准", "content": bad_name})
    assert r.status_code == 422 and "全新" in r.json()["detail"]
    bad_channel = json.loads(json.dumps(content))
    bad_channel["channels"]["used"]["channel"] = "new"
    r = client.post("/api/v2/grade-standards", headers=H["admin"], json={"client_code": "RU-CL", "name": "CL 标准", "content": bad_channel})
    assert r.status_code == 422 and "未开封" in r.json()["detail"]
    bad_c = json.loads(json.dumps(content))
    bad_c["grades"][2]["allowed_dispositions"].append("restock")
    r = client.post("/api/v2/grade-standards", headers=H["admin"], json={"client_code": "RU-CL", "name": "CL 标准", "content": bad_c})
    assert r.status_code == 422 and "C / D" in r.json()["detail"]
    mine = json.loads(json.dumps(content))
    mine["approval_required"] = []  # destroy / parts_harvest stay anyway
    mine["required_photos"]["inspect"] = ["contents", "defect"]
    created = api("POST", "/api/v2/grade-standards", expect=201, json={"client_code": "RU-CL", "name": "Seller CL 等级标准", "content": mine})
    assert created["version"] == 1 and set(created["content"]["approval_required"]) == {"destroy", "parts_harvest"}
    assert client.post("/api/v2/grade-standards", headers=H["ann"], json={"client_code": "RU-X", "name": "x", "content": mine}).status_code == 403
    assert client.post("/api/v2/grade-standards", headers=H["admin"], json={"client_code": "RU-CL", "name": "again", "content": mine}).status_code == 409
    assert api("GET", "/api/v2/grade-standards/resolve", params={"client_code": "RU-CL"})["id"] == created["id"]
    assert api("GET", "/api/v2/grade-standards/resolve", params={"client_code": "RU-OTHER"})["id"] == base["id"]
    pkg = api("POST", "/api/v2/grade-standards", expect=201, json={"client_code": "RU-CL", "work_package_code": "wp-ret",
                                                                   "name": "CL + WP-RET", "content": mine})
    assert api("GET", "/api/v2/grade-standards/resolve", params={"client_code": "RU-CL", "work_package_code": "WP-RET"})["id"] == pkg["id"]
    # a unit registered now is pinned to version 1; an edit adds version 2 and the unit keeps version 1
    with main.SessionLocal() as db:
        ret = ReturnOrder(tenant_id=STATE["tenant_id"], rma_no=f"RMA-RU-V-{uuid.uuid4().hex[:4]}", client_code="RU-CL", source="advice",
                          status="received", received_at=main.utcnow())
        db.add(ret)
        db.commit()
        rid = ret.id
    api("POST", "/api/v2/return-units/parcel-photos", json={"return_id": rid, "photo_ids": photos("outer_box", "parcel_seal")})
    u = api("POST", "/api/v2/return-units", expect=201, json={"return_id": rid, "sku": "RU-LAPTOP", "quantity": 1})["units"][0]
    assert (u["grade_standard_id"], u["grade_standard_version"]) == (created["id"], 1)
    edited = json.loads(json.dumps(mine))
    edited["grades"][0]["name"] = "A 完好可售（客户版）"
    r = client.put(f"/api/v2/grade-standards/{created['id']}", headers=H["admin"], json={"name": "Seller CL 等级标准", "content": mine,
                                                                                          "change_note": "nothing"})
    assert r.status_code == 409
    v2 = api("PUT", f"/api/v2/grade-standards/{created['id']}", json={"name": "Seller CL 等级标准", "content": edited,
                                                                       "change_note": "A 名称按客户要求"})
    assert v2["version"] == 2 and v2["id"] != created["id"]
    assert client.put(f"/api/v2/grade-standards/{created['id']}", headers=H["admin"],
                      json={"name": "x y", "content": edited, "change_note": "old"}).status_code == 409
    history = [s for s in api("GET", "/api/v2/grade-standards", params={"include_history": True}) if s["client_code"] == "RU-CL"
               and not s["work_package_code"]]
    assert sorted((s["version"], s["current"]) for s in history) == [(1, False), (2, True)]
    # the unit inspects and grades with its pinned version (inspect needs a defect photo there; the old A name)
    r = client.post(f"/api/v2/return-units/{u['id']}/inspect", headers=H["admin"], json={**INSPECT, "use_state": "sealed", "category": "other",
                                                                                          "photo_ids": photos("contents")})
    assert r.status_code == 422 and "缺陷照" in r.json()["detail"]
    out = api("POST", f"/api/v2/return-units/{u['id']}/inspect", json={**INSPECT, "use_state": "sealed", "category": "other",
                                                                         "photo_ids": photos("contents", "defect")})
    assert out["test_required"] is False and out["test_reason"] == "未开封的不测"
    graded = api("POST", f"/api/v2/return-units/{u['id']}/grade", json={"grade": "A"})
    assert graded["grade_label"] == "A 完好可售" and graded["grade_standard_version"] == 1 and graded["channel"] == "new"
    req = api("GET", f"/api/v2/return-units/{u['id']}/requirements")
    assert req["standard"]["version"] == 1 and {d["code"] for d in req["allowed_dispositions"]} >= {"restock", "b_stock"}
    assert next(d for d in req["allowed_dispositions"] if d["code"] == "donation")["approval"] is False


def test_fees_and_hr_events_are_never_duplicated_and_locked_devices_are_not_sold():
    with main.SessionLocal() as db:
        ret = ReturnOrder(tenant_id=STATE["tenant_id"], rma_no=f"RMA-RU-D-{uuid.uuid4().hex[:4]}", client_code="RU-CL", source="advice",
                          status="received", received_at=main.utcnow())
        db.add(ret)
        db.commit()
        rid = ret.id
    api("POST", "/api/v2/return-units/parcel-photos", json={"return_id": rid, "photo_ids": photos("outer_box", "parcel_seal")})
    u = api("POST", "/api/v2/return-units", who="ann", expect=201,
            json={"return_id": rid, "sku": "RU-PHONE", "serials": [{"serial_no": "SN-LOCK"}]})["units"][0]
    # RU-CL now has its own standard (previous test): the inspection set also needs a defect photo
    body = {**INSPECT, "use_state": "used", "lock_state": "activation_lock", "category": "other",  # category required at inspection
            "photo_ids": photos("contents", "serial_plate", "defect")}
    api("POST", f"/api/v2/return-units/{u['id']}/inspect", who="ann", json=body)
    api("POST", f"/api/v2/return-units/{u['id']}/inspect", who="ann", json={**body, "photo_ids": []})  # correction: no new event / fee
    api("POST", f"/api/v2/return-units/{u['id']}/evidence", who="ann", json={"photo_ids": photos("defect")})
    assert [e["event"]["op"] for e in ops(u["id"])].count("ret_inspect") == 1
    assert [f for f, _ in fees(u["id"])].count("return_inspect") == 1 and [f for f, _ in fees(u["id"])].count("return_photo") == 1
    api("POST", f"/api/v2/return-units/{u['id']}/grade", who="ann", json={"grade": "B"})  # category other: test not required
    for d in ("restock", "b_stock", "liquidation"):  # a locked device is not sold, as B-stock or to a liquidator either
        r = client.post(f"/api/v2/return-units/{u['id']}/disposition", headers=H["ann"], json={"disposition": d})
        assert r.status_code == 409 and "激活锁" in r.json()["detail"], d
    out = api("POST", f"/api/v2/return-units/{u['id']}/disposition", who="ann", json={"disposition": "return_to_client"})
    assert out["disposition_status"] == "proposed" and out["stock_state"] == "hold"
    api("POST", f"/api/v2/return-units/{u['id']}/release", who="ann", json={"handover_ref": "DHL-RET-1"})
    assert stock(u["unit_no"])[0] == []
    with main.SessionLocal() as db:
        n = db.scalar(select(func.count(ReturnUnitEvent.id)).where(ReturnUnitEvent.unit_id == u["id"]))
        assert n >= 6
    # the trail is append-only
    with main.SessionLocal() as db:
        ev = db.scalar(select(ReturnUnitEvent).where(ReturnUnitEvent.unit_id == u["id"]).limit(1))
        ev.detail = "changed"
        with pytest.raises(ValueError):
            db.commit()
        db.rollback()


def test_units_of_a_cancelled_task_take_no_more_work_but_a_battery_can_still_be_reported():
    rel = import_order("RET-RU-B2", "return", "RU-OWN-B")
    tid = rel["work_task_id"]
    api("POST", "/api/v2/return-units/parcel-photos", who="ann", json={"task_id": tid, "photo_ids": photos("outer_box", "parcel_seal")})
    u = api("POST", "/api/v2/return-units", who="ann", expect=201, json={"task_id": tid, "sku": "OWNER-SKU-7", "quantity": 1})["units"][0]
    api("POST", f"/api/v2/work-orders/{rel['id']}/cancel", json={"reason": "Lagerhalter zieht den Auftrag zurück"})
    with main.SessionLocal() as db:
        assert db.get(main.WorkTask, tid).status == "cancelled"
    r = client.post(f"/api/v2/return-units/{u['id']}/inspect", headers=H["ann"], json={**INSPECT, "photo_ids": photos("contents")})
    assert r.status_code == 409 and "已取消" in r.json()["detail"]
    assert client.post("/api/v2/return-units", headers=H["ann"], json={"task_id": tid, "sku": "X", "quantity": 1}).status_code == 409
    assert api("POST", f"/api/v2/return-units/{u['id']}/battery-alert", who="ann", json={"battery_state": "damaged"})["status"] == "battery_quarantine"


def test_reject_refurbish_clean_regrade_b_stock_and_quarantine_release_keep_the_stock_on_hold():
    with main.SessionLocal() as db:
        ret = ReturnOrder(tenant_id=STATE["tenant_id"], rma_no=f"RMA-RU-R-{uuid.uuid4().hex[:4]}", client_code="RU-CL", source="advice",
                          status="received", received_at=main.utcnow())
        db.add(ret)
        db.commit()
        rid = ret.id
    api("POST", "/api/v2/return-units/parcel-photos", json={"return_id": rid, "photo_ids": photos("outer_box", "parcel_seal")})
    a, b = api("POST", "/api/v2/return-units", who="ann", expect=201, json={"return_id": rid, "sku": "RU-PHONE", "quantity": 2})["units"]
    for u in (a, b):
        api("POST", f"/api/v2/return-units/{u['id']}/inspect", who="ann", json={**INSPECT, "category": "other",
                                                                                 "photo_ids": photos("contents", "defect")})
    # D → destroy, the client says no → graded again, stock stays on hold until the next decision
    api("POST", f"/api/v2/return-units/{a['id']}/grade", who="ann", json={"grade": "D"})
    api("POST", f"/api/v2/return-units/{a['id']}/disposition", who="ann", json={"disposition": "destroy", "reason": "Gehäuse zerbrochen"})
    assert client.post(f"/api/v2/return-units/{a['id']}/reject", headers=H["other"], json={"reason": "nein"}).status_code == 404
    out = api("POST", f"/api/v2/return-units/{a['id']}/reject", who="cl", json={"reason": "bitte an uns zurück", "approver_name": "Li Wei"})
    assert (out["status"], out["disposition_status"]) == ("graded", "rejected") and stock(a["unit_no"])[0][0][2] == "damaged"
    out = api("POST", f"/api/v2/return-units/{a['id']}/disposition", who="ann", json={"disposition": "quarantine"})
    assert out["disposition_status"] == "proposed" and stock(a["unit_no"])[0] == [("QUA-RU", a["unit_no"], "damaged", 1)]
    done = api("POST", f"/api/v2/return-units/{a['id']}/release", who="ann", json={})
    assert done["status"] == "released" and done["stock_state"] == "damaged" and stock(a["unit_no"])[0][0][3] == 1
    # B → refurbish → clean → regrade A → b_stock: B-stock stays on hold (never the same SKU as new), cleaning fee once
    api("POST", f"/api/v2/return-units/{b['id']}/grade", who="ann", json={"grade": "B"})
    api("POST", f"/api/v2/return-units/{b['id']}/disposition", who="ann", json={"disposition": "refurbish"})
    assert stock(b["unit_no"])[0] == [("QUA-RU", b["unit_no"], "hold", 1)]
    r = client.post(f"/api/v2/return-units/{b['id']}/release", headers=H["ann"], json={})
    assert r.status_code == 409 and "重新分级" in r.json()["detail"]
    api("POST", f"/api/v2/return-units/{b['id']}/process", who="ann", json={"action": "clean", "minutes": 7})
    regraded = api("POST", f"/api/v2/return-units/{b['id']}/grade", who="ann", json={"grade": "A"})
    assert regraded["disposition"] == "" and regraded["stock_state"] == "" and stock(b["unit_no"])[0] == []
    out = api("POST", f"/api/v2/return-units/{b['id']}/disposition", who="ann", json={"disposition": "b_stock"})
    assert out["stock_state"] == "hold"
    api("POST", f"/api/v2/return-units/{b['id']}/release", who="ann", json={})
    assert stock(b["unit_no"])[0] == [("QUA-RU", b["unit_no"], "hold", 1)]
    assert [f for f, _ in fees(b["id"])].count("return_clean") == 1 and [f for f, _ in fees(b["id"])].count("return_grade") == 1
    assert "ret_clean" in [e["event"]["op"] for e in ops(b["id"])]
    # date filter and export by date
    today = main.utcnow().date().isoformat()
    assert len(api("GET", "/api/v2/return-units", params={"return_id": rid, "date_from": today, "date_to": today})) == 2
    lots, on_hand = stock()
    assert sum(q for *_, q in lots) == on_hand


def test_a_standard_that_leaves_keys_out_keeps_the_defaults_for_them():
    only_grades = {"grades": api("GET", "/api/v2/grade-standards/resolve")["content"]["grades"]}
    out = api("POST", "/api/v2/grade-standards", expect=201, json={"work_package_code": "WP-ONLY-GRADES", "name": "只改等级",
                                                                   "content": only_grades})
    assert out["content"]["required_photos"]["receive"] == ["outer_box", "parcel_seal"]
    assert out["content"]["test_rule"]["skip_sealed"] is True and "phone" in out["content"]["test_rule"]["categories"]
    assert out["work_package_code"] == "WP-ONLY-GRADES" and out["scope_label"] == "所有客户 · 工作包 WP-ONLY-GRADES"
