"""退货逐件 R1 复核修复第二轮 (lane WMS): what the checkers still found open after the first fix round.

  1  data protection, fail-safe: a unit whose category is empty counts as a possible storage and lockable device (only an
     explicit category outside storage_categories / lockable_categories skips the data judgement / lock check; the
     function test follows the same rule), and the category is required at inspection (422 「先选品类」). The PDA has no
     「没选」 choice any more.
  2  UWG: a returns B-stock lot (hold reason 「B 品 / …」, or a lot a b_stock return unit is booked on — quick QC included) is
     never released to available stock through POST /inventory/release-hold; the lot listing shows the hold reason.
  3  UWG: the new-goods word list covers brandneu / fabrikneu / Neuzustand / Neue Ware / 崭新 / 99新 / 九成新 / 九五新 / 准新 …
     in grade names and non-sealed channel labels and codes; 翻新 stays allowed; wie neu / 如新 / neuwertig only in the used
     channel together with 二手 / gebraucht.
  4  battery 'packed' → return_to_client answers with the same data warning as the disposition step.
  5  return_dict carries work_order_id / work_package_code / per_unit_only (quick QC is offered only when not per_unit_only).
  6  client_label_photos is part of the standard content (and the editor), so a client's standard can open label photos.
  7  return_test is labelled as CDW work invoiced by HR, never charged by the WMS.
  8  docs/逆向处理默认标准.md describes the keys and rules in the code."""
import base64
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import uuid

if "DATABASE_URL" not in os.environ:
    _db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    _db.close()
    os.environ["DATABASE_URL"] = f"sqlite:///{_db.name}"
os.environ.setdefault("WMS_JWT_SECRET", "test-signing-secret-with-at-least-thirty-two-bytes")
os.environ.setdefault("WMS_ENCRYPTION_KEY", "xwzV7jz3fZ0y4S-PwWz4a5mC_BPM2Ry2fQbqE3mR9o0=")
os.environ["WMS_DISABLE_MONITOR"] = "1"

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

import main  # noqa: E402
from ext import grading as G  # noqa: E402
from ext.common import FEE_CODES, available_lots  # noqa: E402
from ext.models import Client, ExternalSystem, ReturnOrder, ReturnUnit, WorkOrder  # noqa: E402

SLUG = f"ret-fix2-{uuid.uuid4().hex[:6]}"
client = TestClient(main.app)
H: dict = {}
S: dict = {}
JPEG = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff" + os.urandom(64)).decode()
OPENED = {"use_state": "opened_unused", "accessories_complete": True, "battery_state": "ok"}
DOCS = pathlib.Path(__file__).resolve().parents[2] / "docs" / "逆向处理默认标准.md"


def api(method, path, who="admin", expect=200, **kw):
    r = client.request(method, path, headers=H[who], **kw)
    assert r.status_code == expect, (method, path, r.status_code, r.text)
    return r.json() if "json" in r.headers.get("content-type", "") else r.text


def call(method, path, who="admin", **kw):
    return client.request(method, path, headers=H[who], **kw)


def setup_module():
    main.Base.metadata.create_all(main.engine)
    main.ensure_added_columns()
    with main.SessionLocal() as db:
        t = main.Tenant(slug=SLUG, name="Return fix2 WH", erp_warehouse_code="RF2")
        db.add(t)
        db.flush()
        for username, role, cc in [("admin", "admin", ""), ("cl", "client", "F2-CL")]:
            db.add(main.User(tenant_id=t.id, username=username, display_name=username.upper(), role=role, client_code=cc,
                             password_hash=main.pwd.hash("Password-123456!")))
        db.add(Client(tenant_id=t.id, code="F2-CL", name="Fix2 seller", balance_minor=1_000_000))
        for sku, value in (("F2-PHONE", 30000), ("F2-LAMP", 2000), ("F2-ITEM", 1500)):
            db.add(main.SKU(tenant_id=t.id, sku=sku, title=sku, client_code="F2-CL", declared_value_minor=value))
        for code, zone in (("RET-F2", "returns"), ("QUA-F2", "quarantine")):
            db.add(main.WarehouseLocation(tenant_id=t.id, code=code, zone_type=zone))
        db.commit()
        S["tid"] = t.id
    for name in ("admin", "cl"):
        r = client.post("/api/v1/auth/login", json={"tenant_slug": SLUG, "username": name, "password": "Password-123456!"})
        assert r.status_code == 200, r.text
        H[name] = {"Authorization": "Bearer " + r.json()["access_token"]}


def photos(*kinds):
    return [api("POST", "/api/v2/photos", expect=201, json={"kind": k, "data_url": JPEG})["id"] for k in kinds]


def new_return() -> str:
    with main.SessionLocal() as db:
        ret = ReturnOrder(tenant_id=S["tid"], rma_no=f"RMA-F2-{uuid.uuid4().hex[:6]}", client_code="F2-CL", source="advice",
                          status="received", received_at=main.utcnow())
        db.add(ret)
        db.commit()
        return ret.id


def register(sku="F2-ITEM", category="", serial="", parcel=None):
    body = {"return_id": new_return(), "sku": sku, "category": category, "photo_ids": parcel or photos("outer_box", "parcel_seal")}
    body.update({"serials": [{"serial_no": serial}]} if serial else {"quantity": 1})
    return api("POST", "/api/v2/return-units", expect=201, json=body)["units"][0]


def inspect(u, expect=200, **kw):
    kinds = ["contents"] + (["serial_plate"] if u.get("serial_no") or u.get("imei") else [])
    return api("POST", f"/api/v2/return-units/{u['id']}/inspect", expect=expect, json={**OPENED, "photo_ids": photos(*kinds), **kw})


def set_unit(unit_id, **fields):
    with main.SessionLocal() as db:
        row = db.get(ReturnUnit, unit_id)
        for k, v in fields.items():
            setattr(row, k, v)
        db.commit()


# ── 1 an empty category is a possible storage / lockable device; category required at inspection ──────────────

def test_empty_category_counts_as_storage_and_lockable_device():
    cont = G.content(None)
    assert G.has_storage(cont, "") is True
    assert G.lock_check_needed(cont, "", "", "used") is True and G.lock_check_needed(cont, "", "", "opened_unused") is True
    assert G.lock_check_needed(cont, "", "", "sealed") is False  # sealed may skip the lock check (standard default)
    # only an explicit category outside the lists skips the judgement
    assert G.has_storage(cont, "apparel") is False and G.lock_check_needed(cont, "apparel", "", "used") is False
    assert G.has_storage(cont, "phone") is True and G.lock_check_needed(cont, "home", "", "used") is False


def test_inspection_requires_the_category():
    phone = register("F2-PHONE", "", serial="SN-F2-NOCAT")  # registered by serial, no category (as in the checker's case)
    r = call("POST", f"/api/v2/return-units/{phone['id']}/inspect", json={**OPENED, "lock_state": "none", "data_state": "no_storage",
                                                                         "photo_ids": photos("contents", "serial_plate")})
    assert r.status_code == 422 and r.json()["detail"].startswith("先选品类"), r.text
    assert api("GET", f"/api/v2/return-units/{phone['id']}")["status"] == "received"  # nothing recorded
    req = api("GET", f"/api/v2/return-units/{phone['id']}/requirements")
    assert req["data_required"] is True and req["lock_check_required"] is True  # until a category says otherwise
    # with body.category the inspection goes on, and a phone needs its data judged
    r = call("POST", f"/api/v2/return-units/{phone['id']}/inspect", json={**OPENED, "category": "phone",
                                                                         "photo_ids": photos("contents", "serial_plate")})
    assert r.status_code == 422 and r.json()["detail"].startswith("先判断有没有存储"), r.text
    out = inspect(phone, category="phone", data_state="pending_wipe")
    assert out["category"] == "phone" and out["test_required"] is True and out["lock_state"] == "unknown"
    # an explicit non-storage category: no data judgement, no lock check
    lamp = register("F2-LAMP", "")
    out = inspect(lamp, category="home")
    assert out["category"] == "home" and out["data_state"] == "" and out["test_required"] is False


def test_uncategorised_unit_cannot_leave_for_sale_or_third_parties_without_data_and_lock_judgement():
    """A unit whose category is empty (inspected before the category was required): not sold, liquidated, donated, sent
    back to a supplier or recycled until its data and lock were judged; the same is checked again at release."""
    u = register("F2-PHONE", "", serial="SN-F2-OLD")
    inspect(u, category="home")  # passes as a non-storage item …
    api("POST", f"/api/v2/return-units/{u['id']}/grade", json={"grade": "A"})
    set_unit(u["id"], category="")  # … but the record carries no category (as an earlier release left it)
    req = api("GET", f"/api/v2/return-units/{u['id']}/requirements")
    assert req["data_required"] is True and req["lock_check_required"] is True and "还没判断数据" in req["data_problem"]
    blocked = {d["code"]: d["blocked"] for d in req["allowed_dispositions"]}
    assert all(blocked[d] for d in ("b_stock", "liquidation", "donation", "rtv")), blocked
    for d in ("b_stock", "liquidation", "donation", "rtv"):
        r = call("POST", f"/api/v2/return-units/{u['id']}/disposition", json={"disposition": d})
        assert r.status_code == 409 and ("先查锁" in r.json()["detail"] or "还没判断数据" in r.json()["detail"]), (d, r.text)
    # a decision that was already taken is refused at release (放行前复核)
    set_unit(u["id"], status="dispositioned", disposition="donation", disposition_status="approved", approver_name="Frau Kundin",
             waste_decision="product")
    r = call("POST", f"/api/v2/return-units/{u['id']}/release", json={"handover_ref": "DON-F2-1"})
    assert r.status_code == 409 and "放行前复核" in r.json()["detail"], r.text
    set_unit(u["id"], status="graded", disposition="", disposition_status="", approver_name="", waste_decision="")
    # the lock alone is not enough: the data still blocks
    set_unit(u["id"], lock_state="none")
    r = call("POST", f"/api/v2/return-units/{u['id']}/disposition", json={"disposition": "b_stock"})
    assert r.status_code == 409 and "还没判断数据" in r.json()["detail"] and "品类没选" in r.json()["detail"], r.text
    # judged (no storage) and lock checked: B-stock is fine
    set_unit(u["id"], data_state="no_storage")
    assert api("POST", f"/api/v2/return-units/{u['id']}/disposition", json={"disposition": "b_stock"})["disposition"] == "b_stock"


def test_an_inspected_unit_without_category_is_not_graded_past_the_function_test():
    u = register("F2-PHONE", "", serial="SN-F2-GRADE")
    inspect(u, category="home")
    set_unit(u["id"], category="")  # inspected before the category was required
    r = call("POST", f"/api/v2/return-units/{u['id']}/grade", json={"grade": "A"})
    assert r.status_code == 409 and r.json()["detail"].startswith("先选品类"), r.text


def test_an_empty_category_needs_the_function_test_also_when_regrading():
    """The function test follows the same fail-safe: without a category the unit may be a phone, so it is tested (sealed
    units still skip it); a graded unit without category is not regraded until it was tested."""
    cont = G.content(None)
    need, why = G.needs_function_test(cont, use_state="used", category="", value_minor=0, reason="")
    assert need is True and "品类没选" in why
    assert G.needs_function_test(cont, use_state="sealed", category="", value_minor=0, reason="")[0] is False
    assert G.needs_function_test(cont, use_state="used", category="home", value_minor=0, reason="")[0] is False
    assert G.needs_function_test(cont, use_state="used", category="phone", value_minor=0, reason="")[0] is True
    u = register("F2-PHONE", "", serial="SN-F2-REGRADE")
    inspect(u, category="home")
    api("POST", f"/api/v2/return-units/{u['id']}/grade", json={"grade": "A"})
    set_unit(u["id"], category="")  # graded before the category was required (re-inspection is closed after grading)
    req = api("GET", f"/api/v2/return-units/{u['id']}/requirements")
    assert req["test_required"] is True and "品类没选" in req["test_reason"], req
    r = call("POST", f"/api/v2/return-units/{u['id']}/grade", json={"grade": "B"})
    assert r.status_code == 409 and "要先做功能测试" in r.json()["detail"] and "品类没选" in r.json()["detail"], r.text
    api("POST", f"/api/v2/return-units/{u['id']}/test", json={"function_result": "pass", "photo_ids": photos("test_record")})
    # tested → back to 「已初检」: still no category, so the category is chosen in a new inspection before grading
    r = call("POST", f"/api/v2/return-units/{u['id']}/grade", json={"grade": "B"})
    assert r.status_code == 409 and r.json()["detail"].startswith("先选品类"), r.text
    assert inspect(u, category="phone", data_state="pending_wipe")["category"] == "phone"
    assert api("POST", f"/api/v2/return-units/{u['id']}/grade", json={"grade": "B"})["grade"] == "B"


def test_pda_inspection_requires_the_category_and_mirrors_the_fail_safe():
    js = client.get("/static/pda-returns.js").text
    i = js.index("function inspectForm(")
    form = js[i:js.index("function testForm(", i)]
    assert "'没选'" not in form and "先选品类" in form
    assert "body.category = cat" in form and "if (!cat) return failAt($('#ruCat2')" in form
    assert "!category ||" in js.split("const hasStorage =", 1)[1].split(";\n", 1)[0]
    assert "!category ||" in js.split("const lockNeeded =", 1)[1].split(";\n", 1)[0]


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_pda_helpers_treat_an_empty_category_as_storage_and_lockable():
    js = client.get("/static/pda-returns.js").text

    def stmt(start):
        i = js.index(start)
        return js[i:js.index(";\n", i) + 1]
    probe = "\n".join([stmt("const hasStorage ="), stmt("const lockNeeded =")]) + """
const std = {content: {storage_categories: ['phone'], lockable_categories: ['phone'], lock_check_skip_sealed: true}};
console.log(JSON.stringify({s: hasStorage(std, '', ''), l: lockNeeded(std, '', '', 'used'), ls: lockNeeded(std, '', '', 'sealed'),
  a: hasStorage(std, 'apparel', ''), la: lockNeeded(std, 'apparel', '', 'used')}));"""
    r = subprocess.run(["node", "-e", probe], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == {"s": True, "l": True, "ls": False, "a": False, "la": False}


# ── 2 B-stock lots are never released to available stock ─────────────────────

def _lot(lot_code):
    with main.SessionLocal() as db:
        lot = db.scalar(select(main.InventoryLot).where(main.InventoryLot.tenant_id == S["tid"], main.InventoryLot.lot_code == lot_code))
        pickable = lot is not None and lot.id in {x.id for x in available_lots(db, S["tid"], lot.sku_id)}
        return lot, pickable


def _release_hold(sku, lot_code, location="QUA-F2"):
    return call("POST", "/api/v2/inventory/release-hold", json={"sku": sku, "location_code": location, "lot_code": lot_code,
                                                                 "reason": "Kunde will es verkaufen"})


def test_release_hold_refuses_b_stock_lots():
    u = register("F2-LAMP", "home")
    inspect(u, category="home", use_state="used")
    assert api("POST", f"/api/v2/return-units/{u['id']}/grade", json={"grade": "A"})["default_disposition"] == "b_stock"
    api("POST", f"/api/v2/return-units/{u['id']}/disposition", json={"disposition": "b_stock"})
    api("POST", f"/api/v2/return-units/{u['id']}/release", json={})
    lot, _ = _lot(u["unit_no"])
    assert lot.hold_reason.startswith("B 品 /")
    r = _release_hold("F2-LAMP", u["unit_no"])
    assert r.status_code == 409 and r.json()["detail"].startswith("这是退货 B 品批次（") and "不能解冻成新品库存" in r.json()["detail"] \
        and "B 品走单独渠道" in r.json()["detail"], r.text
    # an admin overwriting the hold reason first does not help: the b_stock unit is booked on this lot
    api("POST", "/api/v2/inventory/hold", json={"sku": "F2-LAMP", "location_code": "QUA-F2", "lot_code": u["unit_no"], "reason": "geprüft ok"})
    r = _release_hold("F2-LAMP", u["unit_no"])
    assert r.status_code == 409 and "这是退货 B 品批次" in r.json()["detail"] and u["unit_no"] in r.json()["detail"], r.text
    lot, pickable = _lot(u["unit_no"])
    assert lot.stock_status == "hold" and not pickable
    # the lot listing shows why it is held
    rows = api("GET", "/api/v2/inventory/lots", params={"sku": "F2-LAMP", "location_code": "QUA-F2"})
    row = next(x for x in rows if x["lot_code"] == u["unit_no"])
    assert row["hold_reason"] == "geprüft ok" and row["b_stock"] is True and row["stock_status"] == "hold"
    # the unit page in the console names the lot and why it stays held
    ru = client.get("/static/ru.js").text
    assert "['库存批次', u.stock_lot_code ?" in ru and "B 品批次：不能「解冻库存」成新品库存" in ru


def test_release_hold_refuses_quick_qc_b_stock_lots_and_still_releases_ordinary_holds():
    rid = new_return()
    out = api("POST", f"/api/v2/returns/{rid}/inspect", json={"sku": "F2-ITEM", "quantity": 2, "grade": "A", "disposition": "restock",
                                                              "use_state": "opened_unused"})
    assert out["booked_as"] == "b_stock"
    rma = out["return"]["rma_no"]
    lot_code = f"{rma}-A-open_box"
    lot, pickable = _lot(lot_code)
    assert lot is not None and lot.stock_status == "hold" and not pickable
    r = _release_hold("F2-ITEM", lot_code)
    assert r.status_code == 409 and "这是退货 B 品批次" in r.json()["detail"], r.text
    # an ordinary held lot (not a returns B-stock lot) is released as before
    api("POST", "/api/v1/inventory/lots", expect=201, json={"sku": "F2-ITEM", "location_code": "QUA-F2", "lot_code": "F2-PLAIN", "quantity": 3})
    api("POST", "/api/v2/inventory/hold", json={"sku": "F2-ITEM", "location_code": "QUA-F2", "lot_code": "F2-PLAIN", "reason": "Etikett prüfen"})
    rows = api("GET", "/api/v2/inventory/lots", params={"sku": "F2-ITEM"})
    plain = next(x for x in rows if x["lot_code"] == "F2-PLAIN")
    assert plain["hold_reason"] == "Etikett prüfen" and plain["b_stock"] is False
    assert next(x for x in rows if x["lot_code"] == lot_code)["b_stock"] is True
    done = _release_hold("F2-ITEM", "F2-PLAIN")
    assert done.status_code == 200 and done.json()["stock_status"] == "available", done.text
    # clients see their own lots and the B-stock flag, not the staff's hold reasons
    mine = api("GET", "/api/v2/inventory/lots", who="cl", params={"sku": "F2-ITEM"})
    assert {x["lot_code"] for x in mine} >= {"F2-PLAIN", lot_code} and all("hold_reason" not in x for x in mine)
    assert next(x for x in mine if x["lot_code"] == lot_code)["b_stock"] is True


# ── 3 the new-goods word list ────────────────────────────────────────────────

NEW_WORDS = ["全新", "新品", "新货", "新机", "崭新", "准新", "近新", "99新", "95新", "99 新", "９９新", "99%新", "九成新", "九五新",
             "八成新", "九成五新", "十成新", "9.5成新",
             "Neu", "NEU", "new", "Brand new", "OVP-neu", "Neuware", "brandneu", "Brandneu", "fabrikneu", "FABRIKNEU", "nagelneu",
             "Neuzustand", "im Neuzustand", "NEUZUSTAND", "Neue Ware", "neue ware", "NEUE WARE", "Neues Gerät", "Neugerät", "Neuprodukt"]
LIKE_NEW = ["wie neu", "Wie Neu", "Wie-Neu", "如新", "焕然一新", "neuwertig", "Neuwertig", "NEUWERTIG", "neuwertiger Zustand"]
ALLOWED = ["翻新渠道（按翻新件标注）", "翻新品", "翻新货", "翻新机", "C 要翻新或维修", "renew", "Renewed", "neutral verpackt", "Neukunde",
           "二手成色", "开封品 / B-Ware", "476 Abs. 2 BGB", "统一新标签", "重新包装", "更新"]


def _std(**channels):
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


def test_new_claim_covers_the_common_variants():
    for word in NEW_WORDS + LIKE_NEW:
        assert G.new_claim(word), word
        assert G.new_claim(f"A {word} (Retoure)"), word
    for word in LIKE_NEW:
        assert G.new_claim(word, like_new_ok=True) == "", word
    for word in NEW_WORDS:
        assert G.new_claim(word, like_new_ok=True), word  # only the like-new words are ever allowed
    for text in ALLOWED:
        assert G.new_claim(text) == "", text


def test_grade_names_and_non_sealed_channels_refuse_every_new_word():
    for word in NEW_WORDS + LIKE_NEW:
        content = json.loads(json.dumps(G.DEFAULT_CONTENT))
        content["grades"][0]["name"] = f"A {word}"[:40]
        assert "UWG" in _refused(content), word
        for state in ("opened_unused", "used", "refurbished"):
            assert _refused(_std(**{state: {"label": f"{word} B-Ware"}})), (state, word)
            assert _refused(_std(**{state: {"label": f"二手 gebraucht {word}"}})) or word in LIKE_NEW and state == "used", (state, word)
    for code in ("brandneu", "fabrikneu", "neuzustand", "neue_ware", "nagelneu", "new_box", "neu", "neuware", "wie_neu", "neuwertig"):
        assert _refused(_std(opened_unused={"channel": code})), code
        assert _refused(_std(used={"channel": code})), code
    # like-new: only in the used channel, and only together with 二手 / gebraucht
    for word in LIKE_NEW:
        assert _refused(_std(used={"label": f"二手 {word}"})) == "", word
        assert _refused(_std(used={"label": f"Gebraucht – {word}"})) == "", word
        assert _refused(_std(used={"label": word})), word
        assert _refused(_std(opened_unused={"label": f"二手 {word}"})), word
    # 翻新 is not a new claim; the sealed channel may say new
    assert _refused(_std(refurbished={"label": "翻新货（翻新机按翻新件标注）"})) == ""
    assert _refused(_std(sealed={"label": "全新 / Neuware / brandneu（原厂封口）"})) == ""
    r = call("POST", "/api/v2/grade-standards", json={"client_code": "F2-CL", "name": "Kunde F2", "change_note": "test",
                                                       "content": _std(opened_unused={"label": "Neuzustand, geöffnet"})})
    assert r.status_code == 422 and "Neuzustand" in r.json()["detail"], r.text


# ── 4 battery packed → return to client carries the data warning ─────────────

def test_battery_packed_return_to_client_returns_the_data_warning():
    u = register("F2-PHONE", "phone", serial="SN-F2-BATT")
    inspect(u, category="phone", data_state="pending_wipe", lock_state="none")
    api("POST", f"/api/v2/return-units/{u['id']}/battery-alert", json={"battery_state": "swollen"})
    out = api("POST", f"/api/v2/return-units/{u['id']}/battery", json={"result": "packed", "disposition": "return_to_client",
                                                                     "photo_ids": photos("battery")})
    assert out["disposition"] == "return_to_client"
    assert "设备可能还有数据" in out["warning"] and "数据属于货主" in out["warning"], out
    # the PDA runs the battery step through stepRun, which keeps r.warning on the unit page (FLASH), as for the disposition
    js = client.get("/static/pda-returns.js").text
    assert "if (r && r.warning) FLASH = {id: u.id, text: r.warning};" in js
    battery_step = js[js.index("stepRun(u, () => post(`/api/v2/return-units/${enc(u.id)}/battery`, body)"):][:600]
    assert "x.warning ?" in battery_step


# ── 5 return_dict: work order / work package / per_unit_only ─────────────────

def test_return_dict_tells_whether_the_return_is_per_unit_only():
    plain = new_return()
    d = api("GET", f"/api/v2/returns/{plain}")
    assert d["per_unit_only"] is False and d["work_package_code"] == "" and d["work_order_id"] is None
    pkg = new_return()
    with main.SessionLocal() as db:
        system = ExternalSystem(tenant_id=S["tid"], code=f"F2-{uuid.uuid4().hex[:4]}", name="Owner ERP")
        db.add(system)
        db.flush()
        wo = WorkOrder(tenant_id=S["tid"], external_system_id=system.id, external_doc_type="return", external_doc_no="F2-WO-1",
                       owner_code="F2-CL", task_type="return_inspection", work_package_code="WP-F2", status="released",
                       return_order_id=pkg)
        db.add(wo)
        db.commit()
        wo_id = wo.id
    d = api("GET", f"/api/v2/returns/{pkg}")
    assert d["per_unit_only"] is True and d["work_package_code"] == "WP-F2" and d["work_order_id"] == wo_id
    listed = next(x for x in api("GET", "/api/v2/returns") if x["id"] == pkg)
    assert listed["per_unit_only"] is True
    # the server agrees: quick QC is refused for exactly these returns
    r = call("POST", f"/api/v2/returns/{pkg}/inspect", json={"sku": "F2-ITEM", "quantity": 1, "grade": "A", "disposition": "quarantine",
                                                             "use_state": "used"})
    assert r.status_code == 409 and "工作包" in r.json()["detail"]
    # the PDA reads it from the return instead of searching work orders
    js = client.get("/static/pda-returns.js").text
    i = js.index("async function station(")
    station = js[i:js.index("/* ── one unit ── */", i)]
    assert "perUnitOnly(parent.raw)" in station and "ret.per_unit_only" in js and "/api/v2/work-orders?limit=50" not in js


# ── 6 client_label_photos ─────────────────────────────────────────────────────

def test_client_label_photos_is_kept_and_opens_label_photos_for_that_client():
    assert G.DEFAULT_CONTENT["client_label_photos"] is False
    assert api("GET", "/api/v2/grade-standards/resolve")["content"]["client_label_photos"] is False
    parcel = photos("outer_box", "parcel_seal")
    register("F2-ITEM", "home", parcel=parcel)
    assert call("GET", f"/api/v2/photos/{parcel[0]}", who="cl").status_code == 403  # default: label photos hidden
    assert call("GET", f"/api/v2/photos/{parcel[1]}", who="cl").status_code == 200
    # not on a standard for all clients (it opens nothing there): refused
    r = call("POST", "/api/v2/grade-standards", json={"work_package_code": "WP-F2-LBL", "name": "Paket", "change_note": "x",
                                                       "content": {**G.DEFAULT_CONTENT, "client_label_photos": True}})
    assert r.status_code == 422 and "client_label_photos" in r.json()["detail"], r.text
    std = api("POST", "/api/v2/grade-standards", expect=201, json={"client_code": "F2-CL", "name": "Kunde F2 Etiketten",
              "change_note": "Kunde F2 schriftlich 2026-11", "content": {**G.DEFAULT_CONTENT, "client_label_photos": True}})
    assert std["content"]["client_label_photos"] is True
    assert call("GET", f"/api/v2/photos/{parcel[0]}", who="cl").status_code == 200
    # switching it off again is a change (new version), and closes them
    off = api("PUT", f"/api/v2/grade-standards/{std['id']}", json={"name": std["name"], "change_note": "Kunde widerruft",
                                                                    "content": {**std["content"], "client_label_photos": False}})
    assert off["version"] == 2 and off["content"]["client_label_photos"] is False
    assert call("GET", f"/api/v2/photos/{parcel[0]}", who="cl").status_code == 403
    ru = client.get("/static/ru.js").text
    editor = ru[ru.index("RU.editStandard = (std, base) =>"):]
    assert "client_label_photos: $('#seLabelPh').checked" in editor and 'id="seLabelPh"' in editor
    view = ru[ru.index("const stdView = (s) =>"):ru.index("RU.standards = async () =>")]
    assert "client_label_photos" in view


# ── 7 return_test is never a WMS fee ─────────────────────────────────────────

def test_return_test_label_says_cdw_invoiced_by_hr_never_charged_by_the_wms():
    assert FEE_CODES["return_test"] == "功能测试（CDW，由 HR 开票，WMS 不收）"
    codes = {x["code"]: x["label"] for x in api("GET", "/api/v2/fee-codes")}
    assert codes["return_test"] == "功能测试（CDW，由 HR 开票，WMS 不收）"


# ── 8 docs ───────────────────────────────────────────────────────────────────

def test_docs_describe_the_default_standard_keys_and_rules():
    text = DOCS.read_text(encoding="utf-8")
    for key in ("sellable_disposition", "storage_categories", "lockable_categories", "lock_check_skip_sealed", "sealed_no_data",
                "footwear", "approval_ref", "client_label_photos", "release-hold", "sop_checks_confirmed", "espr_exemption"):
        assert key in text, key
    for words in ("品类没选", "四眼", "13 个月", "B 品 /", "先选品类"):
        assert words in text, words
    for code in G.ESPR_EXEMPTIONS:
        assert code in text, code
