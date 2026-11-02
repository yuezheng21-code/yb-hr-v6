"""退货逐件规则 (R1 复核修复, lane W1a): the rules of ext/return_units.py + ext/grading.py that the checkers found open.

  1  UWG: only a sealed unit goes back into the original SKU's sellable stock; opened / used / refurbished sellable units are
     B-stock, booked on hold with the channel in the hold reason (normal outbound allocation never picks them).
  2  device contents: storage categories (and an IMEI) need a data judgement at inspection; resale / third parties only with
     no storage / wiped / destroyed media; return_to_client is allowed and noted.
  3  lock 'unknown' blocks sale and third parties for lockable categories (sealed may skip it when the standard says so);
     inspection never assumes 'none'.
  4  grade names and non-sealed channels never claim "new" (全新 / 新品 / 新货 / Neuware / Neu / New / Brand new / OVP-neu).
  5  destroy approval: written reference for admins, never our own staff as approver, four eyes, ESPR ground for apparel /
     footwear judged a product.
  6  battery 'packed' starts a fresh approval.
  7  the disposition confirms the SOP checks of the unit's revision.
  8  a function test without a 'repair' mapping raises one exception per package and a warning."""
import base64
import copy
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

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

import main  # noqa: E402
from ext import hrsync as HS  # noqa: E402
from ext.common import available_lots  # noqa: E402
from ext.grading import DEFAULT_CONTENT  # noqa: E402
from main import InventoryLot  # noqa: E402
from ext.models import Client, ReturnOrder, ReturnUnit, ReturnUnitEvent, WmsException  # noqa: E402

SLUG = f"ret-rules-{uuid.uuid4().hex[:6]}"
client = TestClient(main.app)
H: dict = {}
S: dict = {}
TODAY = HS.local_day()
JPEG = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff" + os.urandom(64)).decode()
SOP_CHECKS = {"id": 501, "code": "SOP-RR", "no": 2, "sha256": "ef" * 32}
SOP_PLAIN = {"id": 502, "code": "SOP-RR-PLAIN", "no": 1, "sha256": "aa" * 32}
SOP_OLD = {"id": 499, "code": "SOP-RR", "no": 1, "sha256": "bb" * 32}  # an older revision of SOP-RR, no longer in the snapshot
OPENED = {"use_state": "opened_unused", "accessories_complete": True, "lock_state": "none", "battery_state": "ok"}


def api(method, path, who="admin", expect=200, **kw):
    r = client.request(method, path, headers=H[who], **kw)
    assert r.status_code == expect, (method, path, r.status_code, r.text)
    return r.json() if "json" in r.headers.get("content-type", "") else r.text


def call(method, path, who="admin", **kw):
    return client.request(method, path, headers=H[who], **kw)


def snapshot():
    return {"version": uuid.uuid4().hex[:32], "generated_at": datetime.now(timezone.utc).isoformat(), "schema": 1,
            "warehouse_code": "RRW", "day": TODAY.isoformat(), "work_packages": [], "mappings": [],
            "qualifications": {"W-9": {"skills": {}, "valid_until": None, "allowed_packages": [], "delivery_models": ["werkvertrag"],
                                       "skills_valid_until": {}}},
            "dispatch": [], "skill_names": {},
            "sop_revisions": [
                {"id": 501, "sop_code": "SOP-RR", "revision_no": 2, "version_label": "2.0", "title": "退货处置", "sha256": "ef" * 32,
                 "change_class": "major", "summary": "", "steps": [
                     {"key": "s1", "title": "核对", "how": "", "checks": ["序列号和面单一致", "配件齐全"], "evidence": []},
                     {"key": "s2", "title": "放置", "how": "", "checks": [], "evidence": []}]},
                {"id": 502, "sop_code": "SOP-RR-PLAIN", "revision_no": 1, "version_label": "1.0", "title": "无检查项", "sha256": "aa" * 32,
                 "change_class": "minor", "summary": "", "steps": [{"key": "s1", "title": "看", "how": "看一眼", "checks": [], "evidence": []}]}]}


def setup_module():
    main.Base.metadata.create_all(main.engine)
    main.ensure_added_columns()
    with main.SessionLocal() as db:
        t = main.Tenant(slug=SLUG, name="Return rules WH", erp_warehouse_code="RRW")
        db.add(t)
        db.flush()
        for username, display, role, emp, cc in [("admin", "Chef Admin", "admin", "", ""), ("admin2", "Zweite Admin", "admin", "", ""),
                                                 ("ann", "Ann Lager", "worker", "W-9", ""), ("cl", "Frau Kundin", "client", "", "RR-CL")]:
            db.add(main.User(tenant_id=t.id, username=username, display_name=display, role=role, employee_no=emp, client_code=cc,
                             password_hash=main.pwd.hash("Password-123456!")))
        db.add(Client(tenant_id=t.id, code="RR-CL", name="Seller RR", balance_minor=1_000_000))
        db.add(Client(tenant_id=t.id, code="RR-STRICT", name="Strict seller", balance_minor=1_000_000))
        for sku, cc, value in (("RR-PHONE", "RR-CL", 30000), ("RR-SHIRT", "RR-CL", 3000), ("RR-SHOE", "RR-CL", 6000),
                               ("RR-ITEM", "RR-CL", 2000), ("RR-S-PHONE", "RR-STRICT", 30000)):
            db.add(main.SKU(tenant_id=t.id, sku=sku, title=sku, client_code=cc, declared_value_minor=value))
        for code, zone in (("RET-RR", "returns"), ("QUA-RR", "quarantine"), ("STO-RR", "storage")):
            db.add(main.WarehouseLocation(tenant_id=t.id, code=code, zone_type=zone))
        db.commit()
        S["tid"] = t.id
    for name in ("admin", "admin2", "ann", "cl"):
        r = client.post("/api/v1/auth/login", json={"tenant_slug": SLUG, "username": name, "password": "Password-123456!"})
        assert r.status_code == 200, r.text
        H[name] = {"Authorization": "Bearer " + r.json()["access_token"]}
    with main.SessionLocal() as db:
        out = HS.store_snapshot(db, db.get(main.Tenant, S["tid"]), snapshot())
        db.commit()
    assert out["status"] == "updated", out


def photos(*kinds, who="admin"):
    return [api("POST", "/api/v2/photos", who=who, expect=201, json={"kind": k, "data_url": JPEG})["id"] for k in kinds]


def units(sku="RR-ITEM", category="", n=1, serials=None, client_code="RR-CL"):
    with main.SessionLocal() as db:
        ret = ReturnOrder(tenant_id=S["tid"], rma_no=f"RMA-RR-{uuid.uuid4().hex[:6]}", client_code=client_code, source="advice",
                          status="received", received_at=main.utcnow())
        db.add(ret)
        db.commit()
        rid = ret.id
    body = {"return_id": rid, "sku": sku, "category": category, "photo_ids": photos("outer_box", "parcel_seal")}
    body.update({"serials": serials} if serials else {"quantity": n})
    return api("POST", "/api/v2/return-units", expect=201, json=body)["units"]


def set_unit(unit_id, **fields):
    """Rows as an earlier release left them (or data the API no longer lets in)."""
    with main.SessionLocal() as db:
        row = db.get(ReturnUnit, unit_id)
        for k, v in fields.items():
            setattr(row, k, v)
        db.commit()


def do_inspect(u, expect=200, **kw):
    """The category is required at inspection: units registered without one are inspected as 'other' (an explicit
    category outside storage / lockable / test), unless the test passes its own."""
    kinds = ["contents"] + (["serial_plate"] if u.get("serial_no") or u.get("imei") else [])
    return api("POST", f"/api/v2/return-units/{u['id']}/inspect", expect=expect,
               json={**OPENED, "category": u.get("category") or "other", "photo_ids": photos(*kinds), **kw})


def ftest(u, **kw):
    return api("POST", f"/api/v2/return-units/{u['id']}/test", json={"function_result": "pass", "photo_ids": photos("test_record"), **kw})


def grade(u, g="A"):
    return api("POST", f"/api/v2/return-units/{u['id']}/grade", json={"grade": g})


def dispose(u, d, who="admin", **kw):
    return call("POST", f"/api/v2/return-units/{u['id']}/disposition", who=who, json={"disposition": d, **kw})


def lot_of(unit_no):
    with main.SessionLocal() as db:
        lot = db.scalar(select(InventoryLot).where(InventoryLot.tenant_id == S["tid"], InventoryLot.lot_code == unit_no))
        return lot, (lot.id in {x.id for x in available_lots(db, S["tid"], lot.sku_id)} if lot else False)


def events(unit_id):
    with main.SessionLocal() as db:
        return [e.detail for e in db.scalars(select(ReturnUnitEvent).where(ReturnUnitEvent.unit_id == unit_id)
                                             .order_by(ReturnUnitEvent.created_at)).all()]


# ── 1 UWG: only sealed goes back into the new-goods SKU ───────────────────────

def test_opened_used_and_refurbished_units_are_b_stock_on_hold_never_new_goods():
    expected = {"opened_unused": ("开封品", "open_box"), "used": ("二手", "used"), "refurbished": ("翻新", "refurbished")}
    for use_state, (short, channel) in expected.items():
        u = units()[0]
        do_inspect(u, use_state=use_state)
        graded = grade(u, "A")
        for d in ("restock", "repack_relabel"):
            r = dispose(u, d)
            assert r.status_code == 409 and "b_stock" in r.json()["detail"] and "UWG" in r.json()["detail"], (use_state, d)
        assert graded["default_disposition"] == "b_stock", use_state
        req = api("GET", f"/api/v2/return-units/{u['id']}/requirements")
        blocked = {d["code"]: d["blocked"] for d in req["allowed_dispositions"]}
        assert "b_stock" in blocked["restock"] and blocked["b_stock"] == "" and req["default_disposition"] == "b_stock"
        out = dispose(u, "b_stock")
        assert out.status_code == 200 and out.json()["stock_state"] == "hold"
        done = api("POST", f"/api/v2/return-units/{u['id']}/release", json={})
        assert (done["status"], done["stock_state"], done["putaway_task_id"]) == ("released", "hold", None)
        lot, pickable = lot_of(u["unit_no"])
        assert (lot.stock_status, lot.hold_reason) == ("hold", f"B 品 / {short}：渠道 {channel} · {u['unit_no']}")
        assert not pickable  # normal outbound allocation (available stock only) never ships it as new
    std = api("GET", "/api/v2/grade-standards/resolve")["content"]  # the default standard says so
    assert {s: std["channels"][s]["sellable_disposition"] for s in ("opened_unused", "used", "refurbished")} == \
        {"opened_unused": "b_stock", "used": "b_stock", "refurbished": "b_stock"}
    # sealed: back into the original SKU as available stock + putaway, as before
    u = units()[0]
    do_inspect(u, use_state="sealed")
    assert grade(u, "A")["default_disposition"] == "restock"
    assert dispose(u, "restock").status_code == 200
    done = api("POST", f"/api/v2/return-units/{u['id']}/release", json={})
    assert done["stock_state"] == "available" and done["putaway_task_id"]


def test_a_restock_decided_before_the_rule_is_refused_at_release():
    u = units()[0]
    do_inspect(u, use_state="sealed")
    grade(u, "A")
    assert dispose(u, "restock").status_code == 200
    set_unit(u["id"], use_state="used")  # e.g. corrected on paper; the stored decision is stale
    r = call("POST", f"/api/v2/return-units/{u['id']}/release", json={})
    assert r.status_code == 409 and "b_stock" in r.json()["detail"] and "放行前复核" in r.json()["detail"]
    assert lot_of(u["unit_no"])[0] is None  # nothing was booked as available


def test_quarantine_then_b_stock_in_the_same_place_updates_the_hold_reason():
    u = units()[0]
    do_inspect(u, use_state="used")
    grade(u, "B")
    assert dispose(u, "quarantine").status_code == 200
    assert lot_of(u["unit_no"])[0].hold_reason.startswith("退货 隔离待定")
    assert dispose(u, "b_stock").status_code == 200
    assert lot_of(u["unit_no"])[0].hold_reason == f"B 品 / 二手：渠道 used · {u['unit_no']}"


# ── 2 device contents ───────────────────────────────────────────────────────

def test_storage_devices_need_a_data_judgement_and_only_leave_wiped():
    phone = units("RR-PHONE", "phone")[0]
    r = call("POST", f"/api/v2/return-units/{phone['id']}/inspect", json={**OPENED, "photo_ids": photos("contents")})
    assert r.status_code == 422 and r.json()["detail"].startswith("先判断有没有存储：选「没有存储」或「待擦除」")
    imei = units("RR-PHONE", "", serials=[{"imei": "356938035643817"}])[0]  # no category, but an IMEI: a mobile device
    r = call("POST", f"/api/v2/return-units/{imei['id']}/inspect", json={**OPENED, "photo_ids": photos("contents", "serial_plate")})
    assert r.status_code == 422 and r.json()["detail"].startswith("先选品类")  # the category is required at inspection
    r = call("POST", f"/api/v2/return-units/{imei['id']}/inspect", json={**OPENED, "category": "other",
                                                                        "photo_ids": photos("contents", "serial_plate")})
    assert r.status_code == 422 and "先判断有没有存储" in r.json()["detail"]  # an IMEI counts as storage whatever the category
    shirt = units("RR-SHIRT", "apparel")[0]
    assert do_inspect(shirt, battery_state="none")["data_state"] == ""  # not a storage category
    # pending wipe: no resale and no third party; back to the client (whose data it is) is allowed and noted
    do_inspect(phone, data_state="pending_wipe")
    ftest(phone)
    grade(phone, "A")
    for d in ("b_stock", "rtv", "liquidation", "donation"):
        r = dispose(phone, d)
        assert r.status_code == 409 and "待擦除" in r.json()["detail"], d
    out = dispose(phone, "return_to_client")
    assert out.status_code == 200 and "数据属于货主" in out.json()["warning"]
    assert any("数据属于货主" in e for e in events(phone["id"]))
    # an earlier release left the data never judged: '' blocks the same way
    set_unit(phone["id"], data_state="")
    r = dispose(phone, "b_stock")
    assert r.status_code == 409 and "还没判断数据" in r.json()["detail"]
    # wiped with a certificate → B-stock; a later doubt (pending again) is caught at release
    grade(phone, "A")  # regrade: the proposed return_to_client is dropped
    ftest(phone, data_state="wiped", data_certificate_ref="CERT-RR-1")
    grade(phone, "A")
    assert dispose(phone, "b_stock").status_code == 200
    set_unit(phone["id"], data_state="pending_wipe")
    r = call("POST", f"/api/v2/return-units/{phone['id']}/release", json={})
    assert r.status_code == 409 and "待擦除" in r.json()["detail"]
    set_unit(phone["id"], data_state="wiped")
    assert api("POST", f"/api/v2/return-units/{phone['id']}/release", json={})["status"] == "released"


def test_sealed_storage_devices_are_judged_explicitly_and_recycling_needs_clean_media():
    sealed = units("RR-PHONE", "phone")[0]
    r = call("POST", f"/api/v2/return-units/{sealed['id']}/inspect", json={**OPENED, "use_state": "sealed", "photo_ids": photos("contents")})
    assert r.status_code == 422 and "未开封，没有个人数据" in r.json()["detail"]
    r = call("POST", f"/api/v2/return-units/{sealed['id']}/inspect", json={**OPENED, "data_state": "sealed_no_data", "photo_ids": photos("contents")})
    assert r.status_code == 422  # only for sealed units
    do_inspect(sealed, use_state="sealed", data_state="sealed_no_data", lock_state=None)
    grade(sealed, "A")
    assert dispose(sealed, "restock").status_code == 200  # sealed: no data, lock check skipped by the default standard
    # recycle / parts_harvest of a device with data on it is refused too (a D unit)
    broken = units("RR-PHONE", "phone")[0]
    do_inspect(broken, data_state="pending_wipe", has_defect=True, photo_ids=photos("contents", "defect"))
    ftest(broken, function_result="fail", fault_code="BOARD")
    grade(broken, "D")
    for d in ("recycle", "parts_harvest"):
        r = dispose(broken, d, reason="Platine defekt")
        assert r.status_code == 409 and "待擦除" in r.json()["detail"], d


def test_storage_and_lockable_categories_are_validated():
    c = copy.deepcopy(DEFAULT_CONTENT)
    c["storage_categories"] = ["phone", "toaster"]
    r = call("POST", "/api/v2/grade-standards", json={"client_code": f"RR-V{uuid.uuid4().hex[:4]}", "name": "x std", "content": c})
    assert r.status_code == 422 and "toaster" in r.json()["detail"]
    meta = api("GET", "/api/v2/grade-standards/meta")
    assert "sealed_no_data" in meta["data_states"] and "footwear" in meta["categories"] and "damaged_unrepairable" in meta["espr_exemptions"]


# ── 3 lock 'unknown' ───────────────────────────────────────────────────────

def test_lock_unknown_blocks_sale_and_third_parties_for_lockable_devices():
    phone = units("RR-PHONE", "phone")[0]
    body = {k: v for k, v in OPENED.items() if k != "lock_state"}
    out = api("POST", f"/api/v2/return-units/{phone['id']}/inspect", json={**body, "data_state": "pending_wipe", "photo_ids": photos("contents")})
    assert out["lock_state"] == "unknown"  # omitted: never silently 'none'
    ftest(phone, data_state="wiped", data_certificate_ref="CERT-RR-2")
    assert api("GET", f"/api/v2/return-units/{phone['id']}")["lock_state"] == "unknown"  # the test left it as it was
    grade(phone, "A")
    for d in ("b_stock", "liquidation", "donation"):
        r = dispose(phone, d)
        assert r.status_code == 409 and r.json()["detail"].startswith("先查锁（激活锁 / FRP / MDM / 黑名单）"), d
    assert dispose(phone, "rtv").status_code == 200  # back to the supplier: not a sale
    # the lock checked at the function test → B-stock
    phone2 = units("RR-PHONE", "phone")[0]
    do_inspect(phone2, lock_state="unknown", data_state="pending_wipe")
    ftest(phone2, lock_state="none", data_state="wiped", data_certificate_ref="CERT-RR-3")
    grade(phone2, "A")
    assert dispose(phone2, "b_stock").status_code == 200
    # not a lockable category: 'unknown' does not block
    item = units()[0]
    do_inspect(item, lock_state="unknown")
    grade(item, "A")
    assert dispose(item, "b_stock").status_code == 200


def test_a_standard_can_require_the_lock_check_for_sealed_units_too():
    c = copy.deepcopy(DEFAULT_CONTENT)
    c["lock_check_skip_sealed"] = False
    api("POST", "/api/v2/grade-standards", expect=201, json={"client_code": "RR-STRICT", "name": "Strict 标准", "content": c})
    u = units("RR-S-PHONE", "phone", client_code="RR-STRICT")[0]
    do_inspect(u, use_state="sealed", lock_state="unknown", data_state="sealed_no_data")
    grade(u, "A")
    r = dispose(u, "restock")
    assert r.status_code == 409 and "先查锁" in r.json()["detail"]
    default_sealed = units("RR-PHONE", "phone")[0]  # the default standard lets sealed skip it
    do_inspect(default_sealed, use_state="sealed", lock_state="unknown", data_state="sealed_no_data")
    grade(default_sealed, "A")
    assert dispose(default_sealed, "restock").status_code == 200


# ── 4 "new" claims ─────────────────────────────────────────────────────────

def _standard_status(mutate) -> tuple[int, str]:
    c = copy.deepcopy(DEFAULT_CONTENT)
    mutate(c)
    r = call("POST", "/api/v2/grade-standards", json={"client_code": f"RR-N{uuid.uuid4().hex[:6]}", "name": "probe std", "content": c})
    return r.status_code, r.json().get("detail", "") if r.status_code != 201 else ""


def test_grade_names_and_channels_never_claim_new_goods():
    for name in ("A 新品", "A 新货", "A Neuware", "A neu", "A NEW", "A Brand new", "A OVP-neu", "A 如新", "A wie neu", "A 全新"):
        status, detail = _standard_status(lambda c, n=name: c["grades"][0].__setitem__("name", n))
        assert status == 422 and "UWG" in detail, name
    for state, label in (("used", "全新（Neuware）"), ("opened_unused", "Open box, like new"), ("used", "如新"),
                         ("opened_unused", "开封品 如新（二手）"), ("refurbished", "翻新 wie neu, gebraucht")):
        status, _ = _standard_status(lambda c, s=state, lb=label: c["channels"][s].__setitem__("label", lb))
        assert status == 422, (state, label)
    for code in ("neu", "neuware", "brand_new", "new_open"):
        status, detail = _standard_status(lambda c, cd=code: c["channels"]["opened_unused"].__setitem__("channel", cd))
        assert status == 422 and "未开封" in detail, code
    status, _ = _standard_status(lambda c: c["channels"]["used"].__setitem__("sellable_disposition", "restock"))
    assert status == 422
    # allowed: 'wie neu' / 如新 on the used channel together with 二手 / gebraucht; 翻新品; the sealed channel is new goods
    for state, label in (("used", "二手 · 如新"), ("used", "Gebraucht – wie neu"), ("refurbished", "翻新品渠道")):
        status, detail = _standard_status(lambda c, s=state, lb=label: c["channels"][s].__setitem__("label", lb))
        assert status == 201, (state, label, detail)


# ── 5 destroy approval ─────────────────────────────────────────────────────

def _destroy_ready(sku, category, who="admin"):
    u = units(sku, category)[0]
    do_inspect(u, battery_state="none", has_defect=True, photo_ids=photos("contents", "defect"))
    grade(u, "D")
    r = dispose(u, "destroy", who=who, reason="Flecken und Risse, nicht verkaufsfähig")
    assert r.status_code == 200 and r.json()["disposition_status"] == "awaiting_approval", r.text
    return u


def test_destroy_approval_needs_a_written_reference_four_eyes_a_client_person_and_an_espr_ground():
    u = _destroy_ready("RR-SHIRT", "apparel")
    ok = {"approver_name": "Frau Meier (Seller RR)", "reason": "nicht verkaufsfähig", "waste_decision": "product",
          "approval_ref": "Mail Meier 2026-11-02"}
    path = f"/api/v2/return-units/{u['id']}/approve"
    r = call("POST", path, json=ok)  # the admin who set the disposition
    assert r.status_code == 409 and "四眼原则" in r.json()["detail"]
    r = call("POST", path, who="admin2", json={**ok, "approval_ref": ""})
    assert r.status_code == 422 and "书面批准编号" in r.json()["detail"]
    for name in ("admin", "ADMIN", "Ann Lager", " zweite  admin "):  # our own accounts (user / display names)
        r = call("POST", path, who="admin2", json={**ok, "approver_name": name})
        assert r.status_code == 422 and "我方 WMS 账号" in r.json()["detail"], name
    r = call("POST", path, who="admin2", json=ok)  # apparel judged a product: ESPR
    assert r.status_code == 409 and "服装、鞋类：大型企业受 ESPR 销毁禁令约束（例外要写明依据），请先核对" in r.json()["detail"]
    r = call("POST", path, who="admin2", json={**ok, "espr_exemption": "because"})
    assert r.status_code == 422
    out = api("POST", path, who="admin2", json={**ok, "espr_exemption": "damaged_unrepairable"})
    assert (out["approval_ref"], out["espr_exemption"], out["disposition_status"]) == ("Mail Meier 2026-11-02", "damaged_unrepairable", "approved")
    assert "服装、鞋类：大型企业受 ESPR 销毁禁令约束（例外要写明依据），请先核对" in out["warning"] and "禁止销毁" not in out["warning"]
    assert "approval_ref" in api("GET", f"/api/v2/return-units/{u['id']}", who="cl")  # the client sees its own reference
    done = api("POST", f"/api/v2/return-units/{u['id']}/release", json={"handover_ref": "EBA-RR-1", "photo_ids": photos("destruction")})
    assert done["status"] == "released"
    # a client account approves itself (no reference needed), but never in the name of our staff
    shoe = _destroy_ready("RR-SHOE", "footwear")
    r = call("POST", f"/api/v2/return-units/{shoe['id']}/approve", who="cl", json={**ok, "approval_ref": "", "approver_name": "Chef Admin"})
    assert r.status_code == 422
    r = call("POST", f"/api/v2/return-units/{shoe['id']}/approve", who="cl", json={**ok, "approval_ref": ""})
    assert r.status_code == 409 and "ESPR" in r.json()["detail"]  # footwear too
    out = api("POST", f"/api/v2/return-units/{shoe['id']}/approve", who="cl", json={**ok, "approval_ref": "", "waste_decision": "waste"})
    assert out["disposition_status"] == "approved" and out["approval_ref"] == ""


def test_a_destroy_approved_without_an_espr_ground_is_refused_at_release():
    u = _destroy_ready("RR-SHIRT", "apparel")
    set_unit(u["id"], disposition_status="approved", approver_name="Frau Meier", waste_decision="product", espr_exemption="")
    r = call("POST", f"/api/v2/return-units/{u['id']}/release", json={"handover_ref": "EBA-RR-2", "photo_ids": photos("destruction")})
    assert r.status_code == 409 and "ESPR" in r.json()["detail"]


def test_four_eyes_also_holds_for_a_disposition_set_before_the_setter_was_stored():
    u = _destroy_ready("RR-ITEM", "", who="admin2")
    set_unit(u["id"], dispositioned_by_id="")  # rows from before the column: the decision event names the account
    r = call("POST", f"/api/v2/return-units/{u['id']}/approve", who="admin2",
             json={"approver_name": "Herr Kunde", "reason": "bitte entsorgen", "waste_decision": "waste", "approval_ref": "Brief 77"})
    assert r.status_code == 409 and "四眼原则" in r.json()["detail"]


# ── 6 battery 'packed' ─────────────────────────────────────────────────────

def test_battery_packed_never_keeps_the_approval_of_the_earlier_disposition():
    u = units()[0]
    do_inspect(u, use_state="used")
    grade(u, "D")
    assert dispose(u, "recycle").status_code == 200
    api("POST", f"/api/v2/return-units/{u['id']}/approve", who="cl",
        json={"approver_name": "Li Wei", "reason": "recyceln bitte", "waste_decision": "waste"})
    api("POST", f"/api/v2/return-units/{u['id']}/battery-alert", json={"battery_state": "swollen"})
    out = api("POST", f"/api/v2/return-units/{u['id']}/battery",
              json={"result": "packed", "disposition": "return_to_client", "photo_ids": photos("battery")})
    assert (out["disposition"], out["disposition_status"]) == ("return_to_client", "proposed")
    assert (out["approver_name"], out["approval_reason"], out["waste_decision"], out["approved_at"]) == ("", "", "", None)
    assert out["approval_ref"] == "" and out["approved_by"] == ""


# ── 7 SOP checks ───────────────────────────────────────────────────────────

def test_the_disposition_confirms_the_sop_checks_of_the_units_revision():
    u, plain, old = units(n=3)
    set_unit(u["id"], sop_revision_json='{"id": 501, "code": "SOP-RR", "no": 2, "sha256": "' + "ef" * 32 + '"}')
    set_unit(plain["id"], sop_revision_json='{"id": 502, "code": "SOP-RR-PLAIN", "no": 1, "sha256": "' + "aa" * 32 + '"}')
    set_unit(old["id"], sop_revision_json='{"id": 499, "code": "SOP-RR", "no": 1, "sha256": "' + "bb" * 32 + '"}')
    for x in (u, plain, old):
        do_inspect(x, use_state="used")
        grade(x, "B")
    r = dispose(u, "b_stock")
    assert r.status_code == 409 and r.json()["detail"].startswith("SOP 检查项还没确认")
    req = api("GET", f"/api/v2/return-units/{u['id']}/requirements")
    assert req["sop_checks_required"] and req["sop_checks"] == ["序列号和面单一致", "配件齐全"]
    assert dispose(u, "b_stock", sop_checks_confirmed=True).status_code == 200
    assert any("SOP 检查项已逐项确认（SOP-RR 第 2 版，2 项）" in e for e in events(u["id"]))
    assert dispose(plain, "b_stock").status_code == 200  # its revision has no checks
    r = dispose(old, "b_stock")  # the PDA shows HR's current revision of the SOP: its checks apply
    assert r.status_code == 409 and "SOP 检查项还没确认" in r.json()["detail"]


# ── 8 function test without a repair mapping ───────────────────────────────

def test_a_function_test_without_a_repair_mapping_warns_once_per_package():
    a, b, c = units("RR-PHONE", "phone", n=3)
    set_unit(c["id"], work_package_code="WP-YB")
    outs = []
    for x in (a, b, c):
        do_inspect(x, data_state="pending_wipe")
        outs.append(ftest(x))
    with main.SessionLocal() as db:
        rows = db.scalars(select(WmsException).where(WmsException.tenant_id == S["tid"], WmsException.category == "return_test_unmapped")).all()
        assert sorted(r.dedupe_key for r in rows) == ["ret-test-unmapped:-", "ret-test-unmapped:WP-YB"]
        assert db.scalar(select(func.count(WmsException.id)).where(WmsException.tenant_id == S["tid"],
                                                                   WmsException.dedupe_key == "ret-test-unmapped:-")) == 1
        assert all(r.message.startswith("功能测试没有映射到维修工作包（默认 CDW 服务合同）：按退货的工作包记") for r in rows)
    for out in outs:
        assert out.get("warning", "").startswith("功能测试没有映射到维修工作包（默认 CDW 服务合同）：按退货的工作包记"), out
    assert "WP-YB" in outs[-1]["warning"] and "WP-YB" not in outs[0]["warning"]
    # the warning names our work packages / contract split: staff-only text of the trail, never the client-visible result
    with main.SessionLocal() as db:
        rows = db.scalars(select(ReturnUnitEvent).where(ReturnUnitEvent.unit_id == a["id"], ReturnUnitEvent.step == "test")).all()
        assert any("功能测试没有映射到维修工作包" in e.staff_note for e in rows) and not any("CDW" in e.detail for e in rows)


def test_a_battery_stopped_unit_is_never_regraded_or_given_a_normal_disposition():
    u = units()[0]
    do_inspect(u, use_state="sealed")
    grade(u, "A")
    api("POST", f"/api/v2/return-units/{u['id']}/battery-alert", json={"battery_state": "swollen"})
    api("POST", f"/api/v2/return-units/{u['id']}/battery", json={"result": "packed", "disposition": "return_to_client", "photo_ids": photos("battery")})
    r = call("POST", f"/api/v2/return-units/{u['id']}/grade", json={"grade": "A"})
    assert r.status_code == 409 and "锂电判定" in r.json()["detail"]
    r = dispose(u, "restock")
    assert r.status_code == 409 and "锂电判定" in r.json()["detail"]


# ── follow-ups: a refused release can be decided again; a repeated approval request is visible ──

def test_an_approved_decision_that_can_no_longer_be_executed_can_be_decided_again():
    u = units()[0]
    do_inspect(u, use_state="used")
    grade(u, "A")
    assert dispose(u, "donation").json()["disposition_status"] == "awaiting_approval"
    api("POST", f"/api/v2/return-units/{u['id']}/approve", who="cl", json={"approver_name": "Li Wei", "reason": "spenden bitte",
                                                                          "waste_decision": "product"})
    set_unit(u["id"], category="phone", data_state="")  # approved before the data rule: a phone whose data was never judged
    r = call("POST", f"/api/v2/return-units/{u['id']}/release", json={"handover_ref": "SPENDE-1"})
    assert r.status_code == 409 and "还没判断数据" in r.json()["detail"]
    out = dispose(u, "return_to_client")
    assert out.status_code == 200, out.text
    assert (out.json()["disposition_status"], out.json()["approver_name"], out.json()["waste_decision"]) == ("proposed", "", "")


def test_a_second_approval_request_opens_the_approval_item_again():
    u = _destroy_ready("RR-ITEM", "")
    api("POST", f"/api/v2/return-units/{u['id']}/reject", who="cl", json={"reason": "bitte nochmal prüfen"})
    key = f"ret-approval:{u['id']}"
    with main.SessionLocal() as db:
        assert db.scalar(select(WmsException.status).where(WmsException.dedupe_key == key)) == "resolved"
    assert dispose(u, "destroy", reason="erneut geprüft, nicht verkaufsfähig").status_code == 200
    with main.SessionLocal() as db:
        row = db.scalar(select(WmsException).where(WmsException.dedupe_key == key))
        assert (row.status, row.resolution) == ("open", "")
