"""退货逐件 R1 复核修复, lane W1b: the per-unit flow around the rules (fees, client view, battery handover, mode B task close,
concurrency, audit) and the old 快速质检 path.

  2  the function test is CDW work invoiced by HR (ret_test → REP_TEST): never charged to the client's WMS prepaid balance.
  3  per client: a return_unit price includes the core steps (inspect / grade / photo / video); only add-ons per step; a unit
     charged a core step is left out of return_unit.
  4  client accounts see the step label and structured result of the trail only: no employee numbers, no free text.
  5  a unit in battery quarantine or packed as dangerous goods: evidence / process / release by BATTERY holders only.
  6  the approval webhook and the approval item carry a reason code, never the free-text reason.
  7  label photos (outer box with the address label, shipping label) are not served to client accounts.
  8  a mode B task cannot be completed while units are open; units of a completed task take no more work.
  9  simultaneous releases book stock once; a serial / IMEI is open on one unit only (partial unique index).
 10  cancelling a unit credits its per-step fees (unless the work was done); battery_handling only when packed.
 11  parcel_received_at on the unit; admin-only trail CSV for the weekly sample."""
import base64
import csv
import io
import json
import os
import tempfile
import threading
import uuid
from datetime import datetime, timezone

if "DATABASE_URL" not in os.environ:
    _db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    _db.close()
    os.environ["DATABASE_URL"] = f"sqlite:///{_db.name}"
os.environ.setdefault("WMS_JWT_SECRET", "test-signing-secret-with-at-least-thirty-two-bytes")
os.environ.setdefault("WMS_ENCRYPTION_KEY", "xwzV7jz3fZ0y4S-PwWz4a5mC_BPM2Ry2fQbqE3mR9o0=")
os.environ["WMS_DISABLE_MONITOR"] = "1"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, func, select, text  # noqa: E402
from sqlalchemy.exc import IntegrityError  # noqa: E402

import main  # noqa: E402
from ext import hrsync as HS  # noqa: E402
from ext import return_units as RU  # noqa: E402
from main import InventoryLot  # noqa: E402
from ext.models import (BalanceTxn, Client, FeeEntry, GradeStandard, PriceItem, PutawayTask, ReturnOrder, ReturnUnit,  # noqa: E402
                        ReturnUnitEvent, WebhookDelivery, WebhookSubscription, WmsException)

SLUG = f"ret-w1b-{uuid.uuid4().hex[:6]}"
client = TestClient(main.app)
H: dict = {}
S: dict = {}
TODAY = HS.local_day()
JPEG = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff" + os.urandom(64)).decode()
OPENED = {"use_state": "opened_unused", "accessories_complete": True, "lock_state": "none", "battery_state": "ok"}
SEALED = {**OPENED, "use_state": "sealed"}
PRICES = {"WB-STEP": {"return_inspect": 120, "return_grade": 80, "return_photo": 50, "return_test": 300, "battery_handling": 500,
                      "return_clean": 150, "destroy_unit": 200, "return_relabel": 40},
          "WB-UNIT": {"return_unit": 250, "return_grade": 80, "return_clean": 150},  # return_unit + one core step + an add-on
          "WB-MIX": {"return_grade": 80}}


def api(method, path, who="admin", expect=200, **kw):
    r = client.request(method, path, headers=H[who], **kw)
    assert r.status_code == expect, (method, path, r.status_code, r.text)
    return r.json() if "json" in r.headers.get("content-type", "") else r.text


def call(method, path, who="admin", **kw):
    return client.request(method, path, headers=H[who], **kw)


def snapshot():
    return {"version": uuid.uuid4().hex[:32], "generated_at": datetime.now(timezone.utc).isoformat(), "schema": 1,
            "warehouse_code": "WBW", "day": TODAY.isoformat(), "work_packages": [], "mappings": [],
            "qualifications": {
                "W-1": {"skills": {}, "valid_until": None, "allowed_packages": [], "delivery_models": ["werkvertrag"], "skills_valid_until": {}},
                "W-4": {"skills": {"BATTERY": 1}, "valid_until": None, "allowed_packages": [], "delivery_models": ["werkvertrag"],
                        "skills_valid_until": {"BATTERY": None}}},
            "dispatch": [], "skill_names": {"BATTERY": "锂电池处理"}, "sop_revisions": []}


def setup_module():
    main.Base.metadata.create_all(main.engine)
    main.ensure_added_columns()
    with main.SessionLocal() as db:
        t = main.Tenant(slug=SLUG, name="Return W1b WH", erp_warehouse_code="WBW")
        db.add(t)
        db.flush()
        for username, role, emp, cc in [("admin", "admin", "", ""), ("ann", "worker", "W-1", ""), ("bea", "worker", "W-4", ""),
                                        ("cl", "client", "", "WB-STEP"), ("cu", "client", "", "WB-UNIT"), ("clb", "client", "", "WB-LBL")]:
            db.add(main.User(tenant_id=t.id, username=username, display_name=username.upper(), role=role, employee_no=emp,
                             client_code=cc, password_hash=main.pwd.hash("Password-123456!")))
        for code in ("WB-STEP", "WB-UNIT", "WB-MIX", "WB-LBL"):
            db.add(Client(tenant_id=t.id, code=code, name=code, balance_minor=1_000_000))
            db.add(main.SKU(tenant_id=t.id, sku=f"{code}-ITEM", title="item", client_code=code, declared_value_minor=2000))
            for fee, price in PRICES.get(code, {}).items():
                db.add(PriceItem(tenant_id=t.id, client_code=code, fee_code=fee, price_minor=price))
        db.add(PriceItem(tenant_id=t.id, client_code="", fee_code="return_unit", price_minor=90))  # warehouse default list
        for code, zone in (("RET-WB", "returns"), ("QUA-WB", "quarantine"), ("STO-WB", "storage")):
            db.add(main.WarehouseLocation(tenant_id=t.id, code=code, zone_type=zone))
        db.add(WebhookSubscription(tenant_id=t.id, client_code="WB-STEP", url="https://erp.example.com/hook", events="*", active=True))
        db.commit()
        S["tid"] = t.id
    for name in ("admin", "ann", "bea", "cl", "cu", "clb"):
        r = client.post("/api/v1/auth/login", json={"tenant_slug": SLUG, "username": name, "password": "Password-123456!"})
        assert r.status_code == 200, r.text
        H[name] = {"Authorization": "Bearer " + r.json()["access_token"]}
    with main.SessionLocal() as db:
        out = HS.store_snapshot(db, db.get(main.Tenant, S["tid"]), snapshot())
        db.commit()
    assert out["status"] == "updated", out


def photos(*kinds, who="admin"):
    return [api("POST", "/api/v2/photos", who=who, expect=201, json={"kind": k, "data_url": JPEG})["id"] for k in kinds]


def new_return(client_code="WB-STEP"):
    with main.SessionLocal() as db:
        ret = ReturnOrder(tenant_id=S["tid"], rma_no=f"RMA-WB-{uuid.uuid4().hex[:6]}", client_code=client_code, source="advice",
                          status="received", received_at=main.utcnow())
        db.add(ret)
        db.commit()
        return ret.id


def units(client_code="WB-STEP", n=1, serials=None, rid=None):
    rid = rid or new_return(client_code)
    body = {"return_id": rid, "sku": f"{client_code}-ITEM", "photo_ids": photos("outer_box", "parcel_seal")}
    body.update({"serials": serials} if serials else {"quantity": n})
    out = api("POST", "/api/v2/return-units", who="ann", expect=201, json=body)["units"]
    S.setdefault("parcel", {})[rid] = body["photo_ids"]
    return out


def inspect(u, who="ann", **kw):
    """The category is required at inspection: units registered without one are inspected as 'other' (an explicit
    category outside storage / lockable / test), unless the test passes its own."""
    kinds = ["contents"] + (["serial_plate"] if u.get("serial_no") or u.get("imei") else [])
    return api("POST", f"/api/v2/return-units/{u['id']}/inspect", who=who,
               json={**OPENED, "category": u.get("category") or "other", "photo_ids": photos(*kinds, who=who), **kw})


def fees(ref_id):
    with main.SessionLocal() as db:
        return sorted((f.fee_code, f.amount_minor) for f in db.scalars(select(FeeEntry).where(FeeEntry.tenant_id == S["tid"],
                                                                                           FeeEntry.ref_id == ref_id)).all())


def balance(code):
    with main.SessionLocal() as db:
        return db.scalar(select(Client.balance_minor).where(Client.tenant_id == S["tid"], Client.code == code))


def set_unit(unit_id, **fields):
    with main.SessionLocal() as db:
        row = db.get(ReturnUnit, unit_id)
        for k, v in fields.items():
            setattr(row, k, v)
        db.commit()


def burst(n, method, path, who, bodies):
    out = [None] * n
    barrier = threading.Barrier(n)

    def go(i):
        c = TestClient(main.app)
        barrier.wait()
        try:
            out[i] = c.request(method, path, headers=H[who], json=bodies[i] if isinstance(bodies, list) else bodies).status_code
        except Exception as exc:  # noqa: BLE001 - the probe reports what broke
            out[i] = "EXC " + type(exc).__name__
    threads = [threading.Thread(target=go, args=(i,)) for i in range(n)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    return out


# ── 2 the function test is CDW work: no WMS fee ──────────────────────────────

def test_the_function_test_is_never_charged_to_the_wms_prepaid_balance():
    u = units()[0]
    inspect(u)
    before = balance("WB-STEP")
    out = api("POST", f"/api/v2/return-units/{u['id']}/test", who="ann", json={"function_result": "pass", "photo_ids": photos("test_record", who="ann")})
    assert out["function_result"] == "pass"
    assert "return_test" not in [f for f, _ in fees(u["id"])]  # priced 300 for this client, still never charged in the WMS
    assert balance("WB-STEP") == before
    with main.SessionLocal() as db:  # the HR work event stays (HR invoices REP_TEST under the CDW package)
        assert db.scalar(select(func.count(main.Operation.id)).where(main.Operation.external_ref == f"ext:ret:{u['id']}:test")) == 1


# ── 3 return_unit or per step, decided per client ────────────────────────────

def test_a_client_priced_per_return_pays_return_unit_once_and_only_the_add_ons_per_step():
    rid = new_return("WB-UNIT")
    u = units("WB-UNIT", rid=rid)[0]
    inspect(u, use_state="opened_unused")
    api("POST", f"/api/v2/return-units/{u['id']}/grade", json={"grade": "B"})
    api("POST", f"/api/v2/return-units/{u['id']}/disposition", json={"disposition": "refurbish"})
    api("POST", f"/api/v2/return-units/{u['id']}/process", who="ann", json={"action": "clean"})  # add-on: charged per unit
    api("POST", f"/api/v2/return-units/{u['id']}/grade", json={"grade": "A"})
    api("POST", f"/api/v2/return-units/{u['id']}/disposition", json={"disposition": "b_stock"})
    api("POST", f"/api/v2/return-units/{u['id']}/release", json={})
    assert fees(u["id"]) == [("return_clean", 150)]  # no return_grade (twice graded): included in return_unit
    out = api("POST", f"/api/v2/returns/{rid}/complete")
    assert "含初检" in out["billing_note"]
    with main.SessionLocal() as db:
        unit_fee = db.scalar(select(FeeEntry).where(FeeEntry.dedupe_key == f"return-unit:{rid}"))
        assert (unit_fee.fee_code, unit_fee.quantity, unit_fee.amount_minor) == ("return_unit", 1, 250) and "含初检" in unit_fee.note


def test_a_client_with_its_own_step_prices_is_billed_per_step_even_with_a_default_return_unit_price():
    rid = new_return("WB-STEP")
    a, b = units("WB-STEP", n=2, rid=rid)
    inspect(a)  # return_inspect + return_photo (own prices) although the warehouse default lists return_unit
    assert fees(a["id"]) == [("return_inspect", 120), ("return_photo", 50)]
    api("POST", f"/api/v2/return-units/{b['id']}/cancel", json={"reason": "doppelt"})
    api("POST", f"/api/v2/return-units/{a['id']}/grade", json={"grade": "B"})
    api("POST", f"/api/v2/return-units/{a['id']}/disposition", json={"disposition": "quarantine"})
    api("POST", f"/api/v2/return-units/{a['id']}/release", json={})
    out = api("POST", f"/api/v2/returns/{rid}/complete")
    assert "1 件不再收退货处理费" in out["billing_note"]
    with main.SessionLocal() as db:  # the only unit paid per step: no return_unit on top (the cancelled one is not counted)
        assert db.scalar(select(FeeEntry).where(FeeEntry.dedupe_key == f"return-unit:{rid}")) is None


def test_a_unit_charged_a_core_step_is_left_out_of_return_unit_when_the_price_comes_later():
    rid = new_return("WB-MIX")
    a, b = units("WB-MIX", n=2, rid=rid)
    for x in (a, b):
        inspect(x, use_state="sealed")
    api("POST", f"/api/v2/return-units/{a['id']}/grade", json={"grade": "A"})  # per step: return_grade 80
    assert fees(a["id"]) == [("return_grade", 80)]
    with main.SessionLocal() as db:  # the client now gets a return_unit price
        db.add(PriceItem(tenant_id=S["tid"], client_code="WB-MIX", fee_code="return_unit", price_minor=250))
        db.commit()
    api("POST", f"/api/v2/return-units/{b['id']}/grade", json={"grade": "A"})  # now included in return_unit
    assert fees(b["id"]) == []
    for x in (a, b):
        api("POST", f"/api/v2/return-units/{x['id']}/disposition", json={"disposition": "quarantine"})
        api("POST", f"/api/v2/return-units/{x['id']}/release", json={})
    out = api("POST", f"/api/v2/returns/{rid}/complete")
    assert "1 件不再收退货处理费" in out["billing_note"]
    with main.SessionLocal() as db:
        unit_fee = db.scalar(select(FeeEntry).where(FeeEntry.dedupe_key == f"return-unit:{rid}"))
        assert unit_fee.quantity == 1  # only b: a already paid its core step


# ── 10 cancel credits the per-step fees; battery_handling only when packed ───

def test_cancelling_a_unit_credits_its_per_step_fees_unless_the_work_was_done():
    a, b = units(n=2)
    start = balance("WB-STEP")
    for x in (a, b):
        inspect(x)
    assert fees(a["id"]) == [("return_inspect", 120), ("return_photo", 50)]
    assert balance("WB-STEP") == start - 340
    out = api("POST", f"/api/v2/return-units/{a['id']}/cancel", json={"reason": "doppelt gescannt"})
    assert fees(a["id"]) == [("return_inspect", -120), ("return_inspect", 120), ("return_photo", -50), ("return_photo", 50)]
    assert balance("WB-STEP") == start - 170
    assert out["status"] == "cancelled" and sorted(out["fees_credited"]) == ["return_inspect", "return_photo"]
    with main.SessionLocal() as db:
        credit = db.scalar(select(FeeEntry).where(FeeEntry.ref_id == a["id"], FeeEntry.amount_minor < 0, FeeEntry.fee_code == "return_inspect"))
        assert "冲销" in credit.note and "doppelt" not in credit.note  # the note names the unit, not the admin's free text
        assert db.scalar(select(func.count(BalanceTxn.id)).where(BalanceTxn.tenant_id == S["tid"], BalanceTxn.kind == "fee_void",
                                                                 BalanceTxn.ref.like(f"%{a['unit_no']}%"))) == 2
    out = api("POST", f"/api/v2/return-units/{b['id']}/cancel", json={"reason": "Kunde hat storniert", "work_done": True})
    assert out["fees_credited"] == [] and "照收" in out["fee_note"]
    assert fees(b["id"]) == [("return_inspect", 120), ("return_photo", 50)]


# ── 5 battery handover by BATTERY holders; 10 battery_handling only when packed ──

def test_battery_units_are_handled_by_battery_holders_and_a_false_alarm_is_free():
    u = units()[0]
    inspect(u)
    api("POST", f"/api/v2/return-units/{u['id']}/battery-alert", who="ann", json={"battery_state": "swollen"})  # reporting is open to all
    r = call("POST", f"/api/v2/return-units/{u['id']}/evidence", who="ann", json={"photo_ids": photos("battery", who="ann")})
    assert r.status_code == 403 and "BATTERY" in r.json()["detail"]
    api("POST", f"/api/v2/return-units/{u['id']}/evidence", who="bea", json={"photo_ids": photos("battery", who="bea")})
    out = api("POST", f"/api/v2/return-units/{u['id']}/battery", who="bea",
              json={"result": "packed", "disposition": "return_to_client", "photo_ids": photos("battery", who="bea")})
    assert (out["status"], out["battery_handled"], out["battery_unit"]) == ("dispositioned", True, True)
    assert ("battery_handling", 500) in fees(u["id"])
    # the packed lithium unit: a worker without BATTERY cannot repack, add evidence or hand it over
    for path, body in (("process", {"action": "relabel"}), ("evidence", {"photo_ids": photos("handover", who="ann")}),
                       ("release", {"handover_ref": "DHL-BATT-1"})):
        r = call("POST", f"/api/v2/return-units/{u['id']}/{path}", who="ann", json=body)
        assert r.status_code == 403 and "BATTERY" in r.json()["detail"], path
    done = api("POST", f"/api/v2/return-units/{u['id']}/release", who="bea", json={"handover_ref": "DHL-BATT-1"})
    assert done["status"] == "released"
    # a false alarm: judged 'cleared' → no dangerous-goods packing → no battery_handling; the unit is a normal unit again
    v = units()[0]
    inspect(v)
    api("POST", f"/api/v2/return-units/{v['id']}/battery-alert", who="ann", json={"battery_state": "damaged"})
    out = api("POST", f"/api/v2/return-units/{v['id']}/battery", who="bea",
              json={"result": "cleared", "battery_state": "ok", "photo_ids": photos("battery", who="bea")})
    assert out["status"] == "inspected" and out["battery_unit"] is False
    assert "battery_handling" not in [f for f, _ in fees(v["id"])]
    with main.SessionLocal() as db:
        assert db.scalar(select(func.count(main.Operation.id)).where(main.Operation.external_ref == f"ext:ret:{v['id']}:battery")) == 1
    api("POST", f"/api/v2/return-units/{v['id']}/evidence", who="ann", json={"photo_ids": photos("defect", who="ann")})


# ── 4 client view of the trail ───────────────────────────────────────────────

def test_the_client_sees_step_labels_and_results_but_no_staff_numbers_or_free_text():
    u = units()[0]
    inspect(u, notes="Kollege Huber sagt: Käufer Erika Musterfrau, Tel 0151")
    api("POST", f"/api/v2/return-units/{u['id']}/battery-alert", who="ann", json={"battery_state": "swollen", "notes": "Hans Meier hat es gesehen"})
    api("POST", f"/api/v2/return-units/{u['id']}/battery", who="bea",
        json={"result": "packed", "disposition": "return_to_client", "photo_ids": photos("battery", who="bea"), "notes": "Meier informiert"})
    detail = call("GET", f"/api/v2/return-units/{u['id']}", who="cl")
    assert detail.status_code == 200
    raw = detail.text
    for secret in ("W-1", "W-4", "工号", "Musterfrau", "Huber", "Meier", "Tel 0151"):
        assert secret not in raw, secret
    events = detail.json()["events"]
    assert [e["step_label"] for e in events][:3] == ["登记", "初检", "锂电停止"]
    assert all(set(e) == {"step", "step_label", "at", "detail", "photos"} for e in events)
    assert "初检" in events[1]["detail"] and "锂电判定" in events[-1]["detail"]  # the structured result stays
    staff = api("GET", f"/api/v2/return-units/{u['id']}")
    inspect_event = next(e for e in staff["events"] if e["step"] == "inspect")
    battery_event = next(e for e in staff["events"] if e["step"] == "battery")
    assert "Musterfrau" in inspect_event["notes"] and "Musterfrau" not in inspect_event["detail"]
    assert "工号 W-4" in battery_event["staff_note"] and "W-4" not in battery_event["detail"]


# ── 6 approval webhook / item: reason code, not the free text ────────────────

def test_the_approval_webhook_and_item_carry_a_reason_code_not_the_free_text():
    u = units()[0]
    inspect(u, has_defect=True, photo_ids=photos("contents", "defect", who="ann"))
    api("POST", f"/api/v2/return-units/{u['id']}/grade", json={"grade": "D"})
    api("POST", f"/api/v2/return-units/{u['id']}/disposition", who="ann",
        json={"disposition": "destroy", "reason": "Käufer Max Mustermann (Hauptstr. 1) sagt: Display zerbrochen"})
    with main.SessionLocal() as db:
        rows = db.scalars(select(WebhookDelivery).where(WebhookDelivery.tenant_id == S["tid"])).all()
        hook = next(json.loads(r.payload_json)["data"] for r in rows if r.event == "return.destroy_approval_needed"
                    and json.loads(r.payload_json)["data"]["unit_no"] == u["unit_no"])
        created = [r.payload_json for r in rows if r.event == "exception.created"]
        item = db.scalar(select(WmsException).where(WmsException.dedupe_key == f"ret-approval:{u['id']}"))
    assert "reason" not in hook and hook["reason_code"] == "defect" and hook["reason_label"] == "有缺陷"
    for text_ in [json.dumps(hook, ensure_ascii=False), item.message, *created]:
        assert "Mustermann" not in text_ and "Hauptstr" not in text_
    assert "原因全文见 WMS 单件记录" in item.message
    assert api("GET", f"/api/v2/return-units/{u['id']}", who="cl")["disposition_reason"].startswith("Käufer Max")  # stays in the WMS


# ── 7 label photos not served to clients ─────────────────────────────────────

def test_label_photos_are_not_served_to_client_accounts_unless_their_standard_allows_it():
    rid = new_return("WB-LBL")
    u = units("WB-LBL", rid=rid)[0]
    outer, seal = S["parcel"][rid]
    label = photos("shipping_label")[0]
    api("POST", f"/api/v2/return-units/{u['id']}/evidence", json={"photo_ids": [label] + photos("defect")})
    for pid in (outer, label):
        r = call("GET", f"/api/v2/photos/{pid}", who="clb")
        assert r.status_code == 403 and "终端客户的姓名和地址" in r.json()["detail"]
        assert call("GET", f"/api/v2/photos/{pid}").status_code == 200  # staff
    assert call("GET", f"/api/v2/photos/{seal}", who="clb").status_code == 200
    kinds = [p["kind"] for p in api("GET", f"/api/v2/return-units/{u['id']}", who="clb")["photos"]]
    assert "defect" in kinds and "shipping_label" not in kinds
    with main.SessionLocal() as db:  # the client's own standard explicitly opens them
        content = json.loads(db.scalar(select(GradeStandard.content_json).where(GradeStandard.tenant_id == S["tid"], GradeStandard.client_code == "")))
        db.add(GradeStandard(tenant_id=S["tid"], client_code="WB-LBL", work_package_code="", version=1, name="LBL", current=True,
                             content_json=json.dumps({**content, "client_label_photos": True})))
        db.commit()
    assert call("GET", f"/api/v2/photos/{outer}", who="clb").status_code == 200


# ── 8 mode B: no completion with open units, no work after completion ───────

def _task(ref):
    with main.SessionLocal() as db:
        task = main.WorkTask(tenant_id=S["tid"], external_ref=ref, client_code="WB-OWN", kind="return", status="in_progress", payload="{}")
        db.add(task)
        db.commit()
        return task.id


def test_a_mode_b_task_cannot_complete_with_open_units_and_takes_no_work_afterwards():
    tid = _task(f"TASK-WB-{uuid.uuid4().hex[:4]}")
    a, b = api("POST", "/api/v2/return-units", expect=201, json={"task_id": tid, "sku": "OWN-1", "quantity": 2,
                                                                  "photo_ids": photos("outer_box", "parcel_seal")})["units"]
    r = call("POST", f"/api/v1/tasks/{tid}/transition", json={"status": "completed"})
    assert r.status_code == 409 and "2 件没处理完" in r.json()["detail"] and a["unit_no"] in r.json()["detail"]
    for x in (a, b):
        api("POST", f"/api/v2/return-units/{x['id']}/cancel", json={"reason": "Test"})
    assert api("POST", f"/api/v1/tasks/{tid}/transition", json={"status": "completed"})["status"] == "completed"
    # a task completed before this rule (or by another path) with a unit still open: the unit takes no more work
    tid2 = _task(f"TASK-WB-{uuid.uuid4().hex[:4]}")
    c = api("POST", "/api/v2/return-units", expect=201, json={"task_id": tid2, "sku": "OWN-2", "quantity": 1,
                                                               "photo_ids": photos("outer_box", "parcel_seal")})["units"][0]
    with main.SessionLocal() as db:
        db.get(main.WorkTask, tid2).status = "completed"
        db.commit()
    r = call("POST", f"/api/v2/return-units/{c['id']}/inspect", who="ann", json={**OPENED, "photo_ids": photos("contents", who="ann")})
    assert r.status_code == 409 and "作业任务已完成" in r.json()["detail"]
    assert api("POST", f"/api/v2/return-units/{c['id']}/battery-alert", who="ann", json={"battery_state": "damaged"})["status"] == "battery_quarantine"


# ── 9 concurrency ────────────────────────────────────────────────────────────

def test_simultaneous_releases_book_stock_once():
    u = units()[0]
    inspect(u, **SEALED)
    api("POST", f"/api/v2/return-units/{u['id']}/grade", json={"grade": "A"})
    api("POST", f"/api/v2/return-units/{u['id']}/disposition", json={"disposition": "restock"})
    codes = burst(4, "POST", f"/api/v2/return-units/{u['id']}/release", "admin", {})
    assert codes.count(200) == 1 and all(c == 409 for c in codes if c != 200), codes
    with main.SessionLocal() as db:
        unit = db.get(ReturnUnit, u["id"])
        lots = db.scalars(select(InventoryLot).where(InventoryLot.tenant_id == S["tid"], InventoryLot.lot_code == unit.stock_lot_code)).all()
        assert sum(x.quantity for x in lots) == 1
        assert db.scalar(select(func.count(PutawayTask.id)).where(PutawayTask.tenant_id == S["tid"], PutawayTask.lot_code == unit.stock_lot_code)) == 1
        assert db.scalar(select(func.count(ReturnUnitEvent.id)).where(ReturnUnitEvent.unit_id == u["id"], ReturnUnitEvent.step == "release")) == 1


def test_simultaneous_receipts_of_one_parcel_go_through_once():
    rma = f"RMA-WB-RCV-{uuid.uuid4().hex[:4]}".upper()
    api("POST", "/api/v2/returns", expect=201, json={"rma_no": rma, "client_code": "WB-STEP", "lines": [{"sku": "WB-STEP-ITEM", "expected_qty": 1}]})
    codes = burst(3, "POST", "/api/v2/returns/receive", "ann", {"code": rma})
    assert codes.count(200) == 1 and all(c == 409 for c in codes if c != 200), codes
    with main.SessionLocal() as db:
        events = db.scalars(select(WebhookDelivery).where(WebhookDelivery.tenant_id == S["tid"], WebhookDelivery.event == "return.received")).all()
        assert sum(1 for e in events if rma in e.payload_json) == 1


def test_a_serial_is_open_on_one_unit_only_even_when_the_check_is_passed_twice(monkeypatch):
    first = units(serials=[{"serial_no": "WB-DUP-1"}, {"imei": "356938035643817"}])
    # two registrations at the same moment both pass the read check (simulated): the partial unique index refuses the second
    monkeypatch.setattr(RU, "_check_duplicate", lambda *a, **k: None)
    rid = new_return()
    for serial in ({"serial_no": "wb-dup-1"}, {"imei": "356938035643817"}):
        r = call("POST", "/api/v2/return-units", who="ann", json={"return_id": rid, "sku": "WB-STEP-ITEM", "serials": [serial],
                                                                   "photo_ids": photos("outer_box", "parcel_seal")})
        assert r.status_code == 409 and r.json()["detail"].startswith("这个序列号已经有一件在处理"), r.text
    # a released / cancelled unit may come back as a new return
    api("POST", f"/api/v2/return-units/{first[0]['id']}/cancel", json={"reason": "zurück an Kunde, neue Retoure"})
    again = api("POST", "/api/v2/return-units", who="ann", expect=201, json={"return_id": rid, "sku": "WB-STEP-ITEM",
                                                                             "serials": [{"serial_no": "WB-DUP-1"}],
                                                                             "photo_ids": photos("outer_box", "parcel_seal")})["units"]
    assert again[0]["serial_no"] == "WB-DUP-1"
    with main.SessionLocal() as db:  # the database itself refuses a second open unit
        db.add(ReturnUnit(tenant_id=S["tid"], unit_no=RU.unit_no(), mode="A", serial_no="WB-DUP-1", status="inspected"))
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()


def test_the_open_serial_indexes_are_added_to_an_existing_table_and_duplicates_are_reported():
    engine = create_engine("sqlite://")
    from ext.models import RETURN_UNIT_OPEN_INDEXES, ensure_return_unit_indexes
    with engine.begin() as conn:
        ReturnUnit.__table__.create(conn)
        for idx in RETURN_UNIT_OPEN_INDEXES:  # a table created by an earlier release: no such indexes
            conn.execute(text(f"DROP INDEX {idx.name}"))
        for i, status in enumerate(("inspected", "graded", "released")):
            conn.execute(ReturnUnit.__table__.insert().values(id=f"u{i}", tenant_id="t", unit_no=f"RU-{i}", serial_no="SN-X", imei="",
                                                              status=status))
    with engine.begin() as conn:
        problems = ensure_return_unit_indexes(conn)
    assert len(problems) == 1 and "uq_wms_return_unit_open_serial" in problems[0]  # two open SN-X: reported, not fatal
    with engine.begin() as conn:
        conn.execute(text("UPDATE wms_return_units SET status = 'cancelled' WHERE id = 'u1'"))
        assert ensure_return_unit_indexes(conn) == []
    from sqlalchemy import inspect as sa_inspect
    names = {i["name"] for i in sa_inspect(engine).get_indexes("wms_return_units")}
    assert {"uq_wms_return_unit_open_serial", "uq_wms_return_unit_open_imei"} <= names


# ── 11 audit: parcel time on the unit, admin trail CSV ───────────────────────

def test_the_unit_shows_when_the_parcel_arrived_and_admins_export_the_trail_for_the_sample():
    rid = new_return()
    u = units(serials=[{"serial_no": "WB-TRAIL-1"}], rid=rid)[0]
    set_unit(u["id"], sop_revision_json=json.dumps({"id": 77, "code": "SOP-WB", "no": 2, "sha256": "ab" * 32}))
    inspect(u)
    with main.SessionLocal() as db:
        received = db.get(ReturnOrder, rid).received_at
    unit = api("GET", f"/api/v2/return-units/{u['id']}", who="cl")
    assert unit["parcel_received_at"] == received.isoformat()
    for who in ("cl", "ann"):
        assert call("GET", "/api/v2/return-units/trail.csv", who=who).status_code == 403
    out = api("GET", "/api/v2/return-units/trail.csv", params={"return_id": rid})
    rows = list(csv.DictReader(io.StringIO(out.lstrip("﻿"))))
    assert [r["步骤"] for r in rows] == ["receive", "inspect"] and all(r["单件号"] == u["unit_no"] for r in rows)
    insp = rows[1]
    assert insp["工号"] == "W-1" and insp["SOP 修订 id"] == "77" and insp["SOP 修订"] == "SOP-WB 第 2 版"
    assert insp["包裹签收时间"] == received.isoformat() and insp["步骤名称"] == "初检"
    shas = [p.split(":")[1] for p in insp["照片（类型:SHA-256）"].split()]
    assert len(shas) == 2 and all(len(x) == 64 for x in shas)
    assert rows[0]["SOP 修订 id"] == "77"  # an event without its own revision id shows the unit's frozen revision
    sample = list(csv.DictReader(io.StringIO(api("GET", "/api/v2/return-units/trail.csv",
                                                 params={"client_code": "WB-STEP", "sample": 1}).lstrip("﻿"))))
    assert len({r["单件号"] for r in sample}) == 1
    # mode B: the first parcel photo on the task
    tid = _task(f"TASK-WB-{uuid.uuid4().hex[:4]}")
    b = api("POST", "/api/v2/return-units", expect=201, json={"task_id": tid, "sku": "OWN-3", "quantity": 1,
                                                               "photo_ids": photos("outer_box", "parcel_seal")})["units"][0]
    assert b["parcel_received_at"]
