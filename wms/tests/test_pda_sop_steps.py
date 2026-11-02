"""PDA 退货工位和 SOP 步骤（契约 C2，WMS 侧）：the HR snapshot's sop_revisions are stored with the agreed keys only (no
names, files or acknowledgements), a snapshot without them (older HR) or with a broken value keeps working (gates, stale
rule unchanged), GET /api/v2/hr-sync/sop-revisions/{id} serves the steps of one revision to staff (also from an older kept
snapshot once HR has published a newer revision; a stale snapshot still serves them, flagged), and the return unit's frozen
revision resolves to those steps. The PDA / console / client portal pages load the new returns screens; the PDA returns QC
reads 「A 完好可售」 (never 「全新可售」) and asks for the use state."""
import base64
import os
import shutil
import subprocess
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

if "DATABASE_URL" not in os.environ:
    _db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    _db.close()
    os.environ["DATABASE_URL"] = f"sqlite:///{_db.name}"
os.environ.setdefault("WMS_JWT_SECRET", "test-signing-secret-with-at-least-thirty-two-bytes")
os.environ.setdefault("WMS_ENCRYPTION_KEY", "xwzV7jz3fZ0y4S-PwWz4a5mC_BPM2Ry2fQbqE3mR9o0=")
os.environ["WMS_DISABLE_MONITOR"] = "1"

import json  # noqa: E402

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

import main  # noqa: E402
from ext import hrsync as HS  # noqa: E402
from ext.models import Client, HrSnapshot  # noqa: E402

SLUG = f"pda-sop-{uuid.uuid4().hex[:6]}"
SYS = "SOP-SYS"
client = TestClient(main.app)
H: dict = {}
STATE: dict = {}
TODAY = HS.local_day()
START = (TODAY - timedelta(days=30)).isoformat()
FUTURE = (datetime.now() + timedelta(days=5)).strftime("%Y-%m-%d")
JPEG = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff" + os.urandom(64)).decode()
STATIC = Path(__file__).resolve().parent.parent / "static"
FROZEN = {"id": 41, "sop_code": "SOP-R03", "version": 3, "hash": "ab" * 32}


def api(method, path, who="admin", expect=200, **kw):
    r = client.request(method, path, headers=H[who], **kw)
    assert r.status_code == expect, (method, path, r.status_code, r.text)
    return r.json() if "json" in r.headers.get("content-type", "") else r.text


def revision(rev_id=41, no=3, **extra):
    return {"id": rev_id, "sop_code": "SOP-R03", "revision_no": no, "version_label": f"{no}.0", "title": "初检 / 分拣",
            "sha256": ("ab" if rev_id == 41 else "cd") * 32, "change_class": "major", "summary": "",
            "steps": [{"key": "s1", "title": "开箱", "how": "沿封口开箱，先拍开箱内容照", "checks": ["配件已清点", "没有浏览设备内容"],
                       "evidence": ["开箱内容照"]},
                      {"key": "s2", "title": "看电池", "how": "鼓包或损坏马上停", "checks": ["电池状态已记"], "evidence": []}], **extra}


def snapshot(sop_revisions=None, *, with_key=True):
    snap = {"version": uuid.uuid4().hex[:32], "generated_at": datetime.now(timezone.utc).isoformat(), "schema": 1,
            "warehouse_code": "SOPW", "day": TODAY.isoformat(),
            "work_packages": [{"package_no": "WP-R", "name": "Retouren", "delivery_model": "werkvertrag", "status": "active",
                               "valid_from": START, "valid_until": None, "required_skills": [], "operation_skills": {}, "sop": None}],
            "mappings": [{"external_system_code": SYS, "external_doc_type": "rma", "owner_code": None, "task_type": "return_inspection",
                          "work_package_code": "WP-R", "operation_code": "RET_INSPECT", "delivery_model": "werkvertrag", "daily_capacity": 0,
                          "capacity_unit": "orders", "release_target": "return", "sop_revision": FROZEN, "required_evidence": [],
                          "required_skills": []}],
            "qualifications": {"P-1": {"skills": {}, "valid_until": None, "allowed_packages": ["WP-R"], "delivery_models": ["werkvertrag"],
                                       "skills_valid_until": {}}},
            "dispatch": [], "skill_names": {}}
    if with_key:
        snap["sop_revisions"] = [revision()] if sop_revisions is None else sop_revisions
    return snap


def store(payload):
    with main.SessionLocal() as db:
        out = HS.store_snapshot(db, db.get(main.Tenant, STATE["tenant_id"]), payload)
        db.commit()
    return out


def stored_payload():
    with main.SessionLocal() as db:
        return json.loads(HS.current_snapshot(db, STATE["tenant_id"]).payload_json)


def setup_module():
    main.Base.metadata.create_all(main.engine)
    main.ensure_added_columns()
    with main.SessionLocal() as db:
        tenant = main.Tenant(slug=SLUG, name="SOP steps WH", erp_warehouse_code="SOPW")
        db.add(tenant)
        db.flush()
        for username, role, emp, cc in [("admin", "admin", "", ""), ("pia", "worker", "P-1", ""), ("cl", "client", "", "SOP-CL")]:
            db.add(main.User(tenant_id=tenant.id, username=username, display_name=username, role=role, employee_no=emp,
                             client_code=cc, password_hash=main.pwd.hash("Password-123456!")))
        db.add(Client(tenant_id=tenant.id, code="SOP-CL", name="Seller", balance_minor=1_000_000))
        db.add(main.SKU(tenant_id=tenant.id, sku="SOP-PHONE", title="Phone", client_code="SOP-CL", declared_value_minor=20000))
        db.add(main.WarehouseLocation(tenant_id=tenant.id, code="QUA-SOP", zone_type="quarantine"))
        db.add(main.WarehouseLocation(tenant_id=tenant.id, code="RET-SOP", zone_type="returns"))
        db.commit()
        STATE["tenant_id"] = tenant.id
    for name in ("admin", "pia", "cl"):
        r = client.post("/api/v1/auth/login", json={"tenant_slug": SLUG, "username": name, "password": "Password-123456!"})
        assert r.status_code == 200, r.text
        H[name] = {"Authorization": "Bearer " + r.json()["access_token"]}
    api("POST", "/api/v2/external-systems", expect=201, json={"code": SYS, "name": "Owner WMS", "system_type": "generic_csv"})


# ── C2: store ────────────────────────────────────────────────────────────────

def test_snapshot_keeps_only_the_agreed_sop_keys_and_drops_broken_entries():
    leaky = revision(publisher="Max Mustermann", published_by_user_id=7, files=[{"name": "scan.pdf"}], acknowledgements=[{"emp": "P-1"}])
    leaky["steps"][0].update({"images": ["data:image/png;base64,xx"], "audience": ["P-1"]})
    leaky["steps"][0]["checks"].append({"nested": True})  # not a text: dropped
    out = store(snapshot([leaky, {"id": None, "sop_code": "X"}, {"id": 5, "sop_code": ""}, "nonsense"]))
    assert out["status"] == "updated"
    assert out["counts"]["sop_revisions"] == 1 and out["counts"]["sop_revisions_dropped"] == 3
    rev = stored_payload()["sop_revisions"][0]
    assert set(rev) == {"id", "sop_code", "revision_no", "version_label", "title", "sha256", "change_class", "steps", "summary"}
    assert set(rev["steps"][0]) == {"key", "title", "how", "checks", "evidence"}
    assert rev["steps"][0]["checks"] == ["配件已清点", "没有浏览设备内容"]
    raw = json.dumps(stored_payload(), ensure_ascii=False)
    assert "Max Mustermann" not in raw and "scan.pdf" not in raw and "acknowledgements" not in raw and "images" not in raw
    view = api("GET", "/api/v2/hr-sync/snapshot")
    assert [r["id"] for r in view["sop_revisions"]] == [41] and view["summary"]["sop_revisions"] == 1


def test_old_snapshot_without_sop_revisions_and_a_broken_value_keep_the_gate_working():
    out = store(snapshot(with_key=False))
    assert out["status"] == "updated" and "sop_revisions" not in out["counts"]  # older HR: counts as before
    lst = api("GET", "/api/v2/hr-sync/sop-revisions", who="pia")
    assert lst["sent_by_hr"] is False and lst["revisions"] == [] and lst["stale"] is False
    assert api("POST", "/api/v2/hr-sync/check", who="pia", json={"work_package_code": "WP-R"})["allowed"] is True
    r = client.get("/api/v2/hr-sync/sop-revisions/41", headers=H["pia"])
    assert r.status_code in (200, 404)  # an older kept snapshot may still hold it; never a 500
    out = store(snapshot("not a list"))
    assert out["status"] == "updated" and out["counts"] == {**out["counts"], "sop_revisions": 0, "sop_revisions_dropped": 1}
    assert stored_payload()["sop_revisions"] == []
    assert api("POST", "/api/v2/hr-sync/check", who="pia", json={"work_package_code": "WP-R"})["allowed"] is True


# ── C2: serve ────────────────────────────────────────────────────────────────

def test_sop_revision_endpoint_serves_steps_to_staff_only():
    store(snapshot())
    got = api("GET", "/api/v2/hr-sync/sop-revisions/41", who="pia")
    assert got["from_current_snapshot"] is True and got["newer"] is None and got["stale"] is False and got["note"] == ""
    assert got["revision"]["sop_code"] == "SOP-R03" and got["revision"]["revision_no"] == 3
    assert [s["title"] for s in got["revision"]["steps"]] == ["开箱", "看电池"]
    assert got["revision"]["steps"][0]["checks"] == ["配件已清点", "没有浏览设备内容"]
    lst = api("GET", "/api/v2/hr-sync/sop-revisions", who="admin")
    assert lst["sent_by_hr"] is True and lst["revisions"][0]["step_count"] == 2 and lst["revisions"][0]["check_count"] == 3
    assert "steps" not in lst["revisions"][0]
    assert client.get("/api/v2/hr-sync/sop-revisions/41", headers=H["cl"]).status_code == 403
    assert client.get("/api/v2/hr-sync/sop-revisions", headers=H["cl"]).status_code == 403
    r = client.get("/api/v2/hr-sync/sop-revisions/999", headers=H["pia"])
    assert r.status_code == 404 and "纸面 SOP" in r.json()["detail"]


def test_frozen_revision_still_served_from_an_older_snapshot_after_hr_publishes_a_new_one():
    store(snapshot())
    store(snapshot([revision(42, 4)]))  # HR published revision 4 of the same SOP
    old = api("GET", "/api/v2/hr-sync/sop-revisions/41", who="pia")
    assert old["from_current_snapshot"] is False and old["revision"]["revision_no"] == 3
    assert old["newer"] == {"id": 42, "revision_no": 4, "version_label": "4.0"} and "第 4 版" in old["note"] and "冻结" in old["note"]
    new = api("GET", "/api/v2/hr-sync/sop-revisions/42", who="pia")
    assert new["from_current_snapshot"] is True and new["newer"] is None


def test_stale_snapshot_still_shows_steps_but_the_gate_rule_is_unchanged():
    store(snapshot())
    with main.SessionLocal() as db:
        snap = HS.current_snapshot(db, STATE["tenant_id"])
        snap.confirmed_at = datetime.now(timezone.utc) - timedelta(hours=30)
        db.commit()
    got = api("GET", "/api/v2/hr-sync/sop-revisions/41", who="pia")
    assert got["stale"] is True and "过期" in got["note"] and got["revision"]["steps"]
    check = api("POST", "/api/v2/hr-sync/check", who="pia", json={"work_package_code": "WP-R"})
    assert check["allowed"] is False and check["reason"] == "hr_snapshot_stale"
    store(snapshot())  # fresh again
    assert api("POST", "/api/v2/hr-sync/check", who="pia", json={"work_package_code": "WP-R"})["allowed"] is True


def test_return_unit_frozen_revision_resolves_to_its_steps():
    store(snapshot())  # HR's mapping rma → WP-R carries the SOP revision frozen at release
    system = next(s for s in api("GET", "/api/v2/external-systems") if s["code"] == SYS)
    text = f"doc_no,doc_type,owner_code,task_type,due_at,sku,qty\nRMA-SOP-1,rma,SOP-CL,return_inspection,{FUTURE},SOP-PHONE,1\n"
    api("POST", "/api/v2/work-orders/import", json={"system_id": system["id"], "file_name": "o.csv", "csv_text": text})
    wo = next(o for o in api("GET", "/api/v2/work-orders", params={"system_id": system["id"], "q": "RMA-SOP-1", "status": ""}))
    api("POST", f"/api/v2/work-orders/{wo['id']}/accept")
    rel = api("POST", f"/api/v2/work-orders/{wo['id']}/release")
    rid = rel["return_order_id"]
    api("POST", "/api/v2/returns/receive", who="pia", json={"code": "RMA-SOP-1"})
    ids = [api("POST", "/api/v2/photos", who="pia", expect=201, json={"kind": k, "data_url": JPEG})["id"] for k in ("outer_box", "parcel_seal")]
    unit = api("POST", "/api/v2/return-units", who="pia", expect=201,
               json={"return_id": rid, "sku": "SOP-PHONE", "serials": [{"serial_no": "SOP-SN-1"}], "photo_ids": ids})["units"][0]
    assert unit["sop_revision"]["id"] == 41
    steps = api("GET", f"/api/v2/hr-sync/sop-revisions/{unit['sop_revision']['id']}", who="pia")
    assert steps["revision"]["sha256"] == unit["sop_revision"]["sha256"] and len(steps["revision"]["steps"]) == 2
    # the unit endpoint of the backend lane agrees (same revision, same steps)
    assert api("GET", f"/api/v2/return-units/{unit['id']}/sop", who="pia")["revision"]["steps"] == steps["revision"]["steps"]


# ── pages ────────────────────────────────────────────────────────────────────

def test_pda_console_and_portal_load_the_returns_screens():
    pda = client.get("/pda").text
    assert '/static/pda-returns.js' in pda and "全新可售" not in pda and "A 完好可售" in pda
    assert 'id="use"' in pda and "use_state: use" in pda and "PDARU.start()" in pda
    js = client.get("/static/pda-returns.js").text
    for needle in ('/api/v2/hr-sync/sop-revisions/', 'capture="environment"', 'accept="${v ? \'video/*\' : \'image/*\'}"', '/battery-alert',
                   '需客户审批', 'sopMissing', 'W.guide('):
        assert needle in js, needle
    assert "全新" not in js and 'data-f=' not in js  # data-f opens flows in pda.html
    console = client.get("/console").text
    assert '/static/ru.js' in console and "views.runits" in console and "views.gradestd" in console and "全新可售" not in console
    assert "['runits', '退货逐件'" in client.get("/static/launch.js").text
    oms = client.get("/oms").text
    assert '/static/ru.js' in oms and 'data-v="ruapprove"' in oms
    ru = client.get("/static/ru.js").text
    assert "/approve" in ru and "waste_decision" in ru and "/export.csv" in ru and ru.count("W.guide(") >= 4


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_new_scripts_parse():
    for name in ("pda-returns.js", "ru.js", "launch.js"):
        r = subprocess.run(["node", "--check", str(STATIC / name)], capture_output=True, text=True)
        assert r.returncode == 0, (name, r.stderr)
