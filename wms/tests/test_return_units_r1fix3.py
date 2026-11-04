"""退货逐件 R1 复核修复第三轮 (lane WMS): what the checkers still found open after the second fix round.

  1  UWG: a held lot that carries returned goods which are not sealed restock / repack_relabel units (opened / used /
     refurbished, or decided quarantine / return_to_client …; quick-QC legacy units included) is never released to available
     stock through POST /inventory/release-hold (409, pointing to the per-unit flow). A quick-QC 退回货主 leaves through the
     unit release (handover reference, stock out) instead of sitting on hold; a 隔离待定 unit whose stock is still held can be
     inspected / graded / decided again in the per-unit flow. Ordinary held lots are released as before.
  2  UWG: the new-goods word list catches inflected German forms (brandneue Ware, fabrikneue Ware, nagelneuer Zustand,
     Neugeräte, Neuprodukte …); sealed claims (原封 / 未拆封 / 未开封 / ungeöffnet / originalverpackt / versiegelt /
     factory sealed / OVP) are refused in grade names and in the labels and codes of the non-sealed channels.
  3  safety + data protection: a swollen-battery unit stopped before its category was chosen gets its category and data
     state from the BATTERY holder in the battery judgement (same data rules); the refusal text never sends anyone to the
     inspection (impossible in quarantine)."""
import base64
import json
import os
import pathlib
import tempfile
import uuid
from datetime import datetime, timezone

if "DATABASE_URL" not in os.environ:
    _db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    _db.close()
    os.environ["DATABASE_URL"] = f"sqlite:///{_db.name}"
os.environ.setdefault("WMS_JWT_SECRET", "test-signing-secret-with-at-least-thirty-two-bytes")
os.environ.setdefault("WMS_ENCRYPTION_KEY", "xwzV7jz3fZ0y4S-PwWz4a5mC_BPM2Ry2fQbqE3mR9o0=")
os.environ["WMS_DISABLE_MONITOR"] = "1"

from fastapi import HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

import main  # noqa: E402
from ext import grading as G  # noqa: E402
from ext import hrsync as HS  # noqa: E402
from ext.common import available_lots  # noqa: E402
from ext.models import Client, ReturnOrder, ReturnUnit  # noqa: E402

SLUG = f"ret-fix3-{uuid.uuid4().hex[:6]}"
client = TestClient(main.app)
H: dict = {}
S: dict = {}
JPEG = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff" + os.urandom(64)).decode()
USED = {"use_state": "used", "accessories_complete": True, "battery_state": "ok"}
DOCS = pathlib.Path(__file__).resolve().parents[2] / "docs" / "逆向处理默认标准.md"


def api(method, path, who="admin", expect=200, **kw):
    r = client.request(method, path, headers=H[who], **kw)
    assert r.status_code == expect, (method, path, r.status_code, r.text)
    return r.json() if "json" in r.headers.get("content-type", "") else r.text


def call(method, path, who="admin", **kw):
    return client.request(method, path, headers=H[who], **kw)


def snapshot():
    return {"version": uuid.uuid4().hex[:32], "generated_at": datetime.now(timezone.utc).isoformat(), "schema": 1,
            "warehouse_code": "RF3", "day": HS.local_day().isoformat(), "work_packages": [], "mappings": [],
            "qualifications": {
                "W-31": {"skills": {}, "valid_until": None, "allowed_packages": [], "delivery_models": ["werkvertrag"], "skills_valid_until": {}},
                "W-34": {"skills": {"BATTERY": 1}, "valid_until": None, "allowed_packages": [], "delivery_models": ["werkvertrag"],
                         "skills_valid_until": {"BATTERY": None}}},
            "dispatch": [], "skill_names": {"BATTERY": "锂电池处理"}, "sop_revisions": []}


def setup_module():
    main.Base.metadata.create_all(main.engine)
    main.ensure_added_columns()
    with main.SessionLocal() as db:
        t = main.Tenant(slug=SLUG, name="Return fix3 WH", erp_warehouse_code="RF3")
        db.add(t)
        db.flush()
        for username, role, emp, cc in [("admin", "admin", "", ""), ("ann", "worker", "W-31", ""), ("bea", "worker", "W-34", ""),
                                        ("cl", "client", "", "F3-CL")]:
            db.add(main.User(tenant_id=t.id, username=username, display_name=username.upper(), role=role, employee_no=emp,
                             client_code=cc, password_hash=main.pwd.hash("Password-123456!")))
        db.add(Client(tenant_id=t.id, code="F3-CL", name="Fix3 seller", balance_minor=1_000_000))
        for sku in ("F3-LAMP", "F3-ITEM", "F3-PHONE", "F3-BANK"):
            db.add(main.SKU(tenant_id=t.id, sku=sku, title=sku, client_code="F3-CL", declared_value_minor=2000))
        for code, zone in (("RET-F3", "returns"), ("QUA-F3", "quarantine")):
            db.add(main.WarehouseLocation(tenant_id=t.id, code=code, zone_type=zone))
        db.commit()
        S["tid"] = t.id
    for name in ("admin", "ann", "bea", "cl"):
        r = client.post("/api/v1/auth/login", json={"tenant_slug": SLUG, "username": name, "password": "Password-123456!"})
        assert r.status_code == 200, r.text
        H[name] = {"Authorization": "Bearer " + r.json()["access_token"]}
    with main.SessionLocal() as db:
        out = HS.store_snapshot(db, db.get(main.Tenant, S["tid"]), snapshot())
        db.commit()
    assert out["status"] == "updated", out


def photos(*kinds, who="admin"):
    return [api("POST", "/api/v2/photos", who=who, expect=201, json={"kind": k, "data_url": JPEG})["id"] for k in kinds]


def new_return() -> str:
    with main.SessionLocal() as db:
        ret = ReturnOrder(tenant_id=S["tid"], rma_no=f"RMA-F3-{uuid.uuid4().hex[:6]}", client_code="F3-CL", source="advice",
                          status="received", received_at=main.utcnow())
        db.add(ret)
        db.commit()
        return ret.id


def register(sku="F3-ITEM", category="", rid=None):
    body = {"return_id": rid or new_return(), "sku": sku, "category": category, "quantity": 1,
            "photo_ids": photos("outer_box", "parcel_seal")}
    return api("POST", "/api/v2/return-units", expect=201, json=body)["units"][0]


def inspect(u, expect=200, **kw):
    return api("POST", f"/api/v2/return-units/{u['id']}/inspect", expect=expect, json={**USED, "photo_ids": photos("contents"), **kw})


def lot_of(lot_code, location="QUA-F3"):
    with main.SessionLocal() as db:
        loc = db.scalar(select(main.WarehouseLocation).where(main.WarehouseLocation.tenant_id == S["tid"],
                                                             main.WarehouseLocation.code == location))
        lot = db.scalar(select(main.InventoryLot).where(main.InventoryLot.tenant_id == S["tid"], main.InventoryLot.lot_code == lot_code,
                                                        main.InventoryLot.location_id == loc.id))
        pickable = lot is not None and lot.id in {x.id for x in available_lots(db, S["tid"], lot.sku_id)}
        return lot, pickable


def release_hold(sku, lot_code, location="QUA-F3"):
    return call("POST", "/api/v2/inventory/release-hold", json={"sku": sku, "location_code": location, "lot_code": lot_code,
                                                                 "reason": "Kunde: geht wieder in den Verkauf"})


def assert_refused_as_return_lot(r, unit_no=""):
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert detail.startswith("这是退货批次（") and "不能解冻成新品库存" in detail and "UWG" in detail, detail
    assert "逐件处理" in detail and "B 品" in detail and "退回货主" in detail and "交接单号" in detail, detail
    if unit_no:
        assert unit_no in detail, detail


def units_of(rid):
    return api("GET", "/api/v2/return-units", params={"return_id": rid, "limit": 500})


# ── 1 returned goods are never released to new-goods stock ────────────────────

def test_release_hold_refuses_a_quick_qc_used_quarantine_lot():
    rid = new_return()
    out = api("POST", f"/api/v2/returns/{rid}/inspect", json={"sku": "F3-ITEM", "quantity": 2, "grade": "A", "disposition": "quarantine",
                                                              "use_state": "used"})
    lot_code = f"{out['return']['rma_no']}-A"
    lot, pickable = lot_of(lot_code)
    assert lot.stock_status == "hold" and lot.hold_reason == "return grade A" and not pickable
    r = release_hold("F3-ITEM", lot_code)
    assert_refused_as_return_lot(r)
    assert "共 2 件" in r.json()["detail"] and "已使用" in r.json()["detail"] and "隔离待定" in r.json()["detail"]
    lot, pickable = lot_of(lot_code)
    assert lot.stock_status == "hold" and not pickable
    # an admin overwriting the hold reason first does not help: the units are booked on this lot
    api("POST", "/api/v2/inventory/hold", json={"sku": "F3-ITEM", "location_code": "QUA-F3", "lot_code": lot_code, "reason": "geprüft ok"})
    assert_refused_as_return_lot(release_hold("F3-ITEM", lot_code))
    assert lot_of(lot_code)[0].stock_status == "hold"


def test_release_hold_refuses_a_per_unit_used_quarantine_unit_before_and_after_its_release():
    u = register("F3-LAMP", "home")
    inspect(u, category="home")
    api("POST", f"/api/v2/return-units/{u['id']}/grade", json={"grade": "A"})
    api("POST", f"/api/v2/return-units/{u['id']}/disposition", json={"disposition": "quarantine"})
    assert_refused_as_return_lot(release_hold("F3-LAMP", u["unit_no"]), u["unit_no"])
    api("POST", f"/api/v2/return-units/{u['id']}/release", json={})
    lot, pickable = lot_of(u["unit_no"])
    assert lot.stock_status == "hold" and not pickable
    assert_refused_as_return_lot(release_hold("F3-LAMP", u["unit_no"]), u["unit_no"])
    assert lot_of(u["unit_no"])[0].stock_status == "hold"
    # the lot listing tells the console the lot is a returns lot that release-hold refuses
    row = next(x for x in api("GET", "/api/v2/inventory/lots", params={"sku": "F3-LAMP"}) if x["lot_code"] == u["unit_no"])
    assert row["release_blocked"] is True and row["b_stock"] is False


def test_release_hold_refuses_a_quick_qc_opened_return_to_client_lot_and_the_units_leave_through_the_unit_release():
    rid = new_return()
    out = api("POST", f"/api/v2/returns/{rid}/inspect", json={"sku": "F3-ITEM", "quantity": 2, "grade": "A",
                                                              "disposition": "return_to_client", "use_state": "opened_unused"})
    assert out["booked_as"] == "return_to_client"
    assert "放行" in out["warning"] and "交接单号" in out["warning"] and "出库" in out["warning"], out
    lot_code = f"{out['return']['rma_no']}-A"
    lot, pickable = lot_of(lot_code)
    assert lot.quantity == 2 and lot.stock_status == "hold" and not pickable
    assert_refused_as_return_lot(release_hold("F3-ITEM", lot_code))
    # the legacy units wait for the handover: the return is not complete before they have left
    pending = [x for x in units_of(rid) if x["legacy"]]
    assert len(pending) == 2 and {(x["status"], x["disposition"], x["disposition_status"]) for x in pending} == \
        {("dispositioned", "return_to_client", "proposed")}
    r = call("POST", f"/api/v2/returns/{rid}/complete")
    assert r.status_code == 409 and "还有 2 件没处理完" in r.json()["detail"], r.text
    r = call("POST", f"/api/v2/return-units/{pending[0]['id']}/release", json={})
    assert r.status_code == 422 and "交接单号" in r.json()["detail"], r.text
    for i, x in enumerate(pending):
        done = api("POST", f"/api/v2/return-units/{x['id']}/release", json={"handover_ref": f"LS-F3-{i}"})
        assert (done["status"], done["stock_state"], done["handover_ref"]) == ("released", "out", f"LS-F3-{i}")
    lot, _ = lot_of(lot_code)
    assert lot.quantity == 0  # 退回货主出库: the lot is empty, nothing is left to release
    with main.SessionLocal() as db:
        outs = db.scalars(select(main.Operation).where(main.Operation.tenant_id == S["tid"], main.Operation.action == "return_out",
                                                       main.Operation.doc_ref.in_([x["unit_no"] for x in pending]))).all()
        assert len(outs) == 2
    api("POST", f"/api/v2/returns/{rid}/complete")


def test_a_held_quarantine_unit_is_decided_again_in_the_per_unit_flow():
    # per unit: a released 隔离待定 unit (stock still held) is decided again on the client's instruction → B-stock
    u = register("F3-LAMP", "home")
    inspect(u, category="home")
    api("POST", f"/api/v2/return-units/{u['id']}/grade", json={"grade": "A"})
    api("POST", f"/api/v2/return-units/{u['id']}/disposition", json={"disposition": "quarantine"})
    api("POST", f"/api/v2/return-units/{u['id']}/release", json={})
    out = api("POST", f"/api/v2/return-units/{u['id']}/disposition", json={"disposition": "b_stock", "reason": "Kunde: als B-Ware"})
    assert (out["status"], out["disposition"]) == ("dispositioned", "b_stock")
    r = call("POST", f"/api/v2/return-units/{u['id']}/disposition", json={"disposition": "restock"})
    assert r.status_code == 409 and "UWG" in r.json()["detail"]  # used: never back into new-goods stock
    api("POST", f"/api/v2/return-units/{u['id']}/release", json={})
    lot, pickable = lot_of(u["unit_no"])
    assert lot.hold_reason.startswith("B 品 /") and lot.stock_status == "hold" and not pickable
    # quick QC: the legacy 隔离待定 units have no inspection record; inspected in the per-unit flow they can become B-stock
    rid = new_return()
    qc = api("POST", f"/api/v2/returns/{rid}/inspect", json={"sku": "F3-ITEM", "quantity": 2, "grade": "A", "disposition": "quarantine",
                                                             "use_state": "used"})
    shared = f"{qc['return']['rma_no']}-A"
    legacy = [x for x in units_of(rid) if x["legacy"]]
    assert {x["status"] for x in legacy} == {"released"}
    r = call("POST", f"/api/v2/return-units/{legacy[0]['id']}/disposition", json={"disposition": "b_stock"})
    assert r.status_code == 409 and ("先查锁" in r.json()["detail"] or "还没判断数据" in r.json()["detail"])  # no category: fail-safe
    inspect(legacy[0], category="home")
    api("POST", f"/api/v2/return-units/{legacy[0]['id']}/grade", json={"grade": "A"})
    api("POST", f"/api/v2/return-units/{legacy[0]['id']}/disposition", json={"disposition": "b_stock"})
    api("POST", f"/api/v2/return-units/{legacy[0]['id']}/release", json={})
    own, _ = lot_of(legacy[0]["unit_no"])  # booked on its own lot: the shared lot's hold reason stays that of the others
    assert own.quantity == 1 and own.hold_reason.startswith("B 品 /") and own.stock_status == "hold"
    rest, _ = lot_of(shared)
    assert rest.quantity == 1 and rest.hold_reason == "return grade A"
    assert_refused_as_return_lot(release_hold("F3-ITEM", shared), legacy[1]["unit_no"])


def test_sealed_restock_lots_and_ordinary_lots_are_still_released():
    rid = new_return()
    out = api("POST", f"/api/v2/returns/{rid}/inspect", json={"sku": "F3-ITEM", "quantity": 1, "grade": "A", "disposition": "restock",
                                                              "use_state": "sealed"})
    assert out["booked_as"] == "restock"
    lot_code = f"{out['return']['rma_no']}-A"
    api("POST", "/api/v2/inventory/hold", json={"sku": "F3-ITEM", "location_code": "RET-F3", "lot_code": lot_code, "reason": "Etikett prüfen"})
    done = release_hold("F3-ITEM", lot_code, location="RET-F3")
    assert done.status_code == 200 and done.json()["stock_status"] == "available", done.text
    api("POST", "/api/v1/inventory/lots", expect=201, json={"sku": "F3-ITEM", "location_code": "QUA-F3", "lot_code": "F3-PLAIN", "quantity": 2})
    api("POST", "/api/v2/inventory/hold", json={"sku": "F3-ITEM", "location_code": "QUA-F3", "lot_code": "F3-PLAIN", "reason": "Zählung"})
    row = next(x for x in api("GET", "/api/v2/inventory/lots", params={"sku": "F3-ITEM"}) if x["lot_code"] == "F3-PLAIN")
    assert row["release_blocked"] is False
    done = release_hold("F3-ITEM", "F3-PLAIN")
    assert done.status_code == 200 and done.json()["stock_status"] == "available", done.text


# ── 2 inflected German new words and sealed claims ───────────────────────────

INFLECTED = ["brandneue Ware", "Brandneues Gerät", "brandneuer Zustand", "fabrikneue Ware", "FABRIKNEUES Gerät", "nagelneuer Zustand",
             "nagelneue", "funkelnagelneues", "ladenneue Ware", "Neugeräte", "Neugeraete", "Neuprodukte", "Neuartikel", "Neuartikeln",
             "Neuwaren"]
SEALED = ["原封", "原封未动", "未拆封", "未开封", "ungeöffnet", "Ungeöffnete Ware", "ungeoeffnet", "originalverpackt", "Originalverpackte Ware",
          "original verpackt", "versiegelt", "originalversiegelt", "factory sealed", "Factory-Sealed", "sealed", "OVP", "in OVP"]
STILL_ALLOWED = ["翻新渠道（按翻新件标注）", "翻新机", "Neukunde", "neutral verpackt", "统一新标签", "重新包装", "开封品 / B-Ware（开封未使用，不得缩短保修期）",
                 "ohne OVP", "keine OVP", "nicht versiegelt", "not sealed", "unsealed", "resealed", "非原封", "已拆封", "开封未使用", "renew"]


def _content(**channels):
    content = json.loads(json.dumps(G.DEFAULT_CONTENT))
    for state, ch in channels.items():
        content["channels"][state] = {**content["channels"][state], **ch}
    return content


def _refused(content) -> str:
    try:
        G.validate_content(content)
    except HTTPException as exc:
        assert exc.status_code == 422
        return exc.detail
    return ""


def test_new_claim_catches_inflected_german_forms():
    for word in INFLECTED:
        assert G.new_claim(word), word
        assert G.new_claim(f"B {word} (Retoure)"), word
        assert G.new_claim(word, like_new_ok=True), word
    for text in STILL_ALLOWED:
        assert G.new_claim(text) == "", text


def test_sealed_claims_are_refused_outside_the_sealed_channel():
    for word in SEALED:
        assert G.sealed_claim(word), word
        assert G.sealed_claim(f"A {word} Retoure"), word
    for text in STILL_ALLOWED:
        assert G.sealed_claim(text) == "", text
    for word in INFLECTED + SEALED:
        content = json.loads(json.dumps(G.DEFAULT_CONTENT))
        content["grades"][0]["name"] = f"A {word}"[:40]
        assert "UWG" in _refused(content), word
        for state in ("opened_unused", "used", "refurbished"):
            assert "UWG" in _refused(_content(**{state: {"label": f"B-Ware {word}"}})), (state, word)
            assert _refused(_content(**{state: {"label": f"二手 gebraucht {word}"}})), (state, word)
    for code in ("sealed", "factory_sealed", "ovp", "versiegelt", "originalverpackt", "ungeoeffnet", "sealed_box", "brandneue", "neugeraete"):
        for state in ("opened_unused", "used", "refurbished"):
            assert _refused(_content(**{state: {"channel": code}})), (state, code)
    # the sealed channel may say it; the defaults and the allowed words pass
    assert _refused(_content(sealed={"label": "原封 / 未拆封 / OVP / versiegelt / factory sealed / brandneue Ware"})) == ""
    assert _refused(_content(sealed={"channel": "sealed"})) == ""
    assert _refused(json.loads(json.dumps(G.DEFAULT_CONTENT))) == ""
    assert _refused(_content(opened_unused={"label": "开封品（非原封，ohne OVP）"})) == ""
    r = call("POST", "/api/v2/grade-standards", json={"client_code": "F3-CL", "name": "Kunde F3", "change_note": "test",
                                                       "content": _content(opened_unused={"label": "B-Ware, originalverpackt"})})
    assert r.status_code == 422 and "originalverpackt" in r.json()["detail"], r.text


def test_docs_list_the_inflected_and_sealed_words():
    text = DOCS.read_text(encoding="utf-8")
    section = text[text.index("### 2.1 等级定义"):text.index("### 2.2")]
    for word in ("brandneue Ware", "Neugeräte", "Neuprodukte", "nagelneuer", "原封", "未拆封", "未开封", "ungeöffnet", "originalverpackt",
                 "versiegelt", "factory sealed", "OVP", "ohne OVP", "Neukunde", "统一新标签", "重新包装", "翻新"):
        assert word in section, word
    assert "release-hold" in text and "隔离待定" in text and "退回货主出库" in text
    assert "锂电判定" in text and "data_certificate_ref" in text


# ── 3 battery quarantine without a category: the BATTERY holder records it ──

def _stopped(sku):
    u = register(sku)  # registered without a category, never inspected
    assert u["category"] == ""
    api("POST", f"/api/v2/return-units/{u['id']}/battery-alert", who="ann", json={"battery_state": "swollen"})  # the PDA STOP button
    return u


def test_battery_holder_records_category_and_data_so_recycle_is_possible():
    u = _stopped("F3-BANK")
    req = api("GET", f"/api/v2/return-units/{u['id']}/requirements", who="bea")
    blocked = {d["code"]: d["blocked"] for d in req["allowed_dispositions"]}
    for code in ("recycle", "rtv"):
        assert blocked[code] and "初检" not in blocked[code] and "功能测试" not in blocked[code] and "锂电判定" in blocked[code], blocked
    assert "初检" not in req["data_problem"] and "锂电判定" in req["data_problem"]
    # without the data judgement: refused, and the text does not send anyone to the inspection
    r = call("POST", f"/api/v2/return-units/{u['id']}/battery", who="bea",
             json={"result": "packed", "disposition": "recycle", "photo_ids": photos("battery", who="bea")})
    assert r.status_code == 409 and "初检" not in r.json()["detail"] and "锂电判定" in r.json()["detail"], r.text
    # a worker without the BATTERY assessment cannot record it
    r = call("POST", f"/api/v2/return-units/{u['id']}/battery", who="ann",
             json={"result": "packed", "disposition": "recycle", "category": "power_bank", "data_state": "no_storage"})
    assert r.status_code == 403
    out = api("POST", f"/api/v2/return-units/{u['id']}/battery", who="bea",
              json={"result": "packed", "disposition": "recycle", "category": "power_bank", "data_state": "no_storage",
                    "photo_ids": photos("battery", who="bea")})
    assert (out["disposition"], out["category"], out["data_state"]) == ("recycle", "power_bank", "no_storage")
    assert out["disposition_status"] == "awaiting_approval"  # recycle waits for the client's approver (default standard)
    trail = api("GET", f"/api/v2/return-units/{u['id']}")["events"]
    battery = next(e for e in trail if e["step"] == "battery")
    assert "移动电源" in battery["detail"] and "没有存储" in battery["detail"]


def test_battery_holder_data_rules_phone_pending_wipe_cannot_be_recycled():
    u = _stopped("F3-PHONE")
    r = call("POST", f"/api/v2/return-units/{u['id']}/battery", who="bea",
             json={"result": "packed", "disposition": "recycle", "category": "phone", "data_state": "pending_wipe",
                   "photo_ids": photos("battery", who="bea")})
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert "待擦除" in detail and "个人数据" in detail and "初检" not in detail and "功能测试" not in detail, detail
    with main.SessionLocal() as db:  # refused: nothing recorded
        row = db.get(ReturnUnit, u["id"])
        assert (row.status, row.category, row.data_state) == ("battery_quarantine", "", "")
    # the same data rules as the inspection / test step
    for body, code, words in (
            ({"category": "phone", "data_state": "media_destroyed"}, 422, "证书号"),
            ({"category": "phone", "data_state": "wiped"}, 422, "证书号"),
            ({"category": "phone", "data_state": "sealed_no_data"}, 422, "未开封"),
            ({"category": "rocket", "data_state": "no_storage"}, 422, "品类"),
            ({"category": "phone", "data_state": "gone"}, 422, "数据状态")):
        r = call("POST", f"/api/v2/return-units/{u['id']}/battery", who="bea",
                 json={"result": "packed", "disposition": "recycle", "photo_ids": photos("battery", who="bea"), **body})
        assert r.status_code == code and words in r.json()["detail"], (body, r.text)
    # storage destroyed with a certificate: recycling is possible
    out = api("POST", f"/api/v2/return-units/{u['id']}/battery", who="bea",
              json={"result": "packed", "disposition": "recycle", "category": "phone", "data_state": "media_destroyed",
                    "data_certificate_ref": "CERT-F3-1", "photo_ids": photos("battery", who="bea")})
    assert (out["disposition"], out["data_state"], out["data_certificate_ref"]) == ("recycle", "media_destroyed", "CERT-F3-1")


def test_battery_holder_return_to_client_with_data_and_category_of_an_inspected_unit_is_kept():
    u = _stopped("F3-PHONE")
    out = api("POST", f"/api/v2/return-units/{u['id']}/battery", who="bea",
              json={"result": "packed", "disposition": "return_to_client", "category": "phone", "data_state": "pending_wipe",
                    "photo_ids": photos("battery", who="bea")})
    assert out["disposition"] == "return_to_client" and "数据属于货主" in out["warning"]
    # a unit inspected with a category: the battery judgement does not change it
    v = register("F3-LAMP", "home")
    inspect(v, category="home")
    api("POST", f"/api/v2/return-units/{v['id']}/battery-alert", who="ann", json={"battery_state": "damaged"})
    r = call("POST", f"/api/v2/return-units/{v['id']}/battery", who="bea",
             json={"result": "packed", "disposition": "recycle", "category": "phone", "photo_ids": photos("battery", who="bea")})
    assert r.status_code == 409 and "品类" in r.json()["detail"] and "家居" in r.json()["detail"], r.text
    out = api("POST", f"/api/v2/return-units/{v['id']}/battery", who="bea",
              json={"result": "packed", "disposition": "recycle", "category": "home", "photo_ids": photos("battery", who="bea")})
    assert (out["disposition"], out["category"]) == ("recycle", "home")


def test_pda_battery_form_asks_for_category_and_data_when_missing():
    js = client.get("/static/pda-returns.js").text
    battery = js[js.index("function batteryView("):js.index("P.station = station;")]
    assert 'id="ruBCat"' in battery and 'id="ruBData"' in battery and 'id="ruBCert"' in battery
    assert "!u.category" in battery and "hasStorage(std" in battery
    assert "body.category" in battery and "body.data_state" in battery and "body.data_certificate_ref" in battery
    assert "初检" not in battery
    assert "全新" not in js


def test_a_reopened_unit_recorded_as_used_or_opened_can_never_be_inspected_as_sealed():
    # UWG: re-inspecting a 隔离待定 unit must not turn an opened / used unit into 未开封 (and from there into new goods)
    u = register("F3-LAMP", "home")
    inspect(u, category="home")  # recorded as used
    api("POST", f"/api/v2/return-units/{u['id']}/grade", json={"grade": "A"})
    api("POST", f"/api/v2/return-units/{u['id']}/disposition", json={"disposition": "quarantine"})
    api("POST", f"/api/v2/return-units/{u['id']}/release", json={})
    r = call("POST", f"/api/v2/return-units/{u['id']}/inspect",
             json={**USED, "use_state": "sealed", "category": "home", "photo_ids": photos("contents")})
    assert r.status_code == 422 and "不能改成未开封" in r.json()["detail"] and "UWG" in r.json()["detail"], r.text
    assert api("GET", f"/api/v2/return-units/{u['id']}")["use_state"] == "used"
    # quick QC used + quarantine: same rule for the legacy units
    rid = new_return()
    api("POST", f"/api/v2/returns/{rid}/inspect", json={"sku": "F3-ITEM", "quantity": 1, "grade": "A", "disposition": "quarantine",
                                                        "use_state": "used"})
    legacy = [x for x in units_of(rid) if x["legacy"]][0]
    r = call("POST", f"/api/v2/return-units/{legacy['id']}/inspect",
             json={**USED, "use_state": "sealed", "category": "home", "photo_ids": photos("contents")})
    assert r.status_code == 422 and "不能改成未开封" in r.json()["detail"], r.text
    # an opened unit may still be re-inspected with its own (non-sealed) state
    again = inspect(legacy, category="home")
    assert again["use_state"] == "used"
