"""HR → WMS 下发通道 (P0-8) and the WMS-side qualification gate (P0-4): the snapshot is pulled (ETag-aware) and stored,
HR's 工单映射 fill WorkOrderMapping rows with source 'hr_snapshot' (local rows untouched); a stale snapshot stops gated
work and raises an exception; a leased (aueg) worker is refused on a Werkvertrag package, a qualified worker passes;
every refusal is logged (exception centre 'qualification_refused' + WorkOrderEvent). Tasks without a work package keep
today's behaviour. HR is replaced by a fake that serves the snapshot the way /api/v1/wms/downlink does."""
import copy
import json
import os
import tempfile
import uuid
from datetime import date, datetime, timedelta, timezone
from unittest import mock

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
from ext.models import (Client, HrSnapshot, HrSyncState, ReturnOrder, WmsException, WorkOrder, WorkOrderEvent,  # noqa: E402
                        WorkOrderMapping)

SLUG = "hrsync-wh"
KEY = "ybk_" + "k" * 40
SYS = "LX-HRS"
client = TestClient(main.app)
H: dict = {}
STATE: dict = {}
TODAY = HS.local_day()
START = (TODAY - timedelta(days=30)).isoformat()
FUTURE = (datetime.now() + timedelta(days=5)).strftime("%Y-%m-%d")


def api(method, path, who="admin", expect=200, **kw):
    r = client.request(method, path, headers=H[who], **kw)
    assert r.status_code == expect, (method, path, r.status_code, r.text)
    return r.json() if "json" in r.headers.get("content-type", "") else r.text


def setup_module():
    main.Base.metadata.create_all(main.engine)
    with main.SessionLocal() as db:
        tenant = db.scalar(select(main.Tenant).where(main.Tenant.slug == SLUG))
        if tenant is None:
            tenant = main.Tenant(slug=SLUG, name="HR sync WH")
            db.add(tenant)
            db.flush()
            for username, role, emp in [("admin", "admin", ""), ("ann", "worker", "W-1"), ("leo", "worker", "W-2"),
                                        ("cem", "worker", "W-3")]:
                db.add(main.User(tenant_id=tenant.id, username=username, display_name=username, role=role, employee_no=emp,
                                 password_hash=main.pwd.hash("Password-123456!")))
            db.add(Client(tenant_id=tenant.id, code="OWN-A", name="Owner A"))
            db.add(main.SKU(tenant_id=tenant.id, sku="HRS-SKU-1", title="Return item", client_code="OWN-A"))
            db.add(main.WarehouseLocation(tenant_id=tenant.id, code="QUA-01", zone_type="quarantine"))
        # paired with HR (what pasting the 对接码 stores)
        tenant.hr_url, tenant.erp_warehouse_code = "https://hr.example.com", "W1"
        tenant.erp_key_ciphertext = main.encrypt_key(KEY)
        db.commit()
        STATE["tenant_id"] = tenant.id
    for name in ("admin", "ann", "leo", "cem"):
        r = client.post("/api/v1/auth/login", json={"tenant_slug": SLUG, "username": name, "password": "Password-123456!"})
        assert r.status_code == 200, r.text
        H[name] = {"Authorization": "Bearer " + r.json()["access_token"]}
    systems = api("GET", "/api/v2/external-systems")
    if not any(s["code"] == SYS for s in systems):
        api("POST", "/api/v2/external-systems", expect=201, json={"code": SYS, "name": "Owner WMS", "system_type": "lingxing"})


def teardown_module():
    """Unpair again: /api/v1/instance picks the first tenant with an HR address, so a paired tenant left behind would
    change what other test files see (test_hrlink)."""
    with main.SessionLocal() as db:
        tenant = db.get(main.Tenant, STATE["tenant_id"])
        tenant.hr_url, tenant.erp_key_ciphertext = "", ""
        db.commit()


# ── a fake HR ────────────────────────────────────────────────────────────────

def mapping_row(doc_type, task_type, package, model, release="task", **kw):
    return {"external_system_code": SYS, "external_doc_type": doc_type, "owner_code": None, "task_type": task_type,
            "work_package_code": package, "operation_code": kw.get("operation_code", ""), "delivery_model": model,
            "daily_capacity": 0, "capacity_unit": "orders", "release_target": release,
            "sop_revision": kw.get("sop"), "required_evidence": [], "required_skills": kw.get("required_skills", [])}


def snapshot(version=None, *, ann_level=2, ann_until=None, dispatch=(), mappings=None):
    """What HR's /api/v1/wms/downlink answers for warehouse W1 (same shape as backend/services/wms_downlink.py)."""
    grading = [{"code": "RET_GRADING", "min_level": 2}]
    return {"version": version or uuid.uuid4().hex[:32], "generated_at": datetime.now(timezone.utc).isoformat(), "schema": 1,
            "warehouse_code": "W1", "day": TODAY.isoformat(),
            "work_packages": [
                {"package_no": "WP-WV", "name": "Retouren", "delivery_model": "werkvertrag", "customer": "Kunde A GmbH", "status": "active",
                 "valid_from": START, "valid_until": None, "required_skills": grading, "operation_skills": {},
                 "sop": {"revision_id": 7, "code": "SOP-RET", "revision_no": 2, "sha256": "ab" * 32}},
                {"package_no": "WP-AU", "name": "Kommissionierung", "delivery_model": "aueg", "customer": "Kunde A GmbH", "status": "active",
                 "valid_from": START, "valid_until": None, "required_skills": [], "operation_skills": {}, "sop": None},
                {"package_no": "WP-WV2", "name": "Etikettierung", "delivery_model": "werkvertrag", "customer": "Kunde B GmbH",
                 "status": "active", "valid_from": START, "valid_until": None, "required_skills": [], "operation_skills": {}, "sop": None}],
            "mappings": mappings if mappings is not None else [
                mapping_row("return", "return_inspection", "WP-WV", "werkvertrag", operation_code="RET_GRADE", required_skills=grading,
                            sop={"id": 7, "sop_code": "SOP-RET", "version": 2, "hash": "ab" * 32}),
                mapping_row("rma", "return_inspection", "WP-WV", "werkvertrag", release="return", required_skills=grading),
                mapping_row("pick", "pick", "WP-AU", "aueg")],
            "qualifications": {
                "W-1": {"skills": {"RET_GRADING": ann_level}, "valid_until": ann_until, "allowed_packages": ["WP-WV"],
                        "delivery_models": ["werkvertrag"], "skills_valid_until": {"RET_GRADING": ann_until}},
                "W-2": {"skills": {"RET_GRADING": 3}, "valid_until": None, "allowed_packages": ["WP-AU"], "delivery_models": ["aueg"],
                        "skills_valid_until": {"RET_GRADING": None}},
                "W-3": {"skills": {}, "valid_until": None, "allowed_packages": ["WP-WV"], "delivery_models": ["werkvertrag"],
                        "skills_valid_until": {}}},
            "dispatch": list(dispatch), "skill_names": {"RET_GRADING": "外观分级"}}


class FakeResponse:
    def __init__(self, status_code, body=None):
        self.status_code, self._body = status_code, body
        self.text = json.dumps(body) if body is not None else ""

    def json(self):
        if self._body is None:
            raise ValueError("no body")
        return self._body


class FakeHR:
    """Serves one snapshot; answers 304 to If-None-Match with its version, 401 to a wrong key."""

    def __init__(self, snap):
        self.snap, self.calls, self.down = snap, [], False

    def get(self, url, headers=None, timeout=None):
        self.calls.append({"url": url, "headers": dict(headers or {})})
        if self.down:
            raise ConnectionError("HR unreachable")
        if (headers or {}).get("X-API-Key") != KEY:
            return FakeResponse(401, {"detail": "Invalid or disabled API key"})
        if (headers or {}).get("If-None-Match") == f'"{self.snap["version"]}"':
            return FakeResponse(304)
        return FakeResponse(200, copy.deepcopy(self.snap))


def pull(hr):
    with mock.patch.object(HS.httpx, "get", hr.get):
        return api("POST", "/api/v2/hr-sync/pull")


def fresh(**kw):
    hr = FakeHR(snapshot(**kw))
    pull(hr)
    return hr


def tenant():
    with main.SessionLocal() as db:
        return db.get(main.Tenant, STATE["tenant_id"])


def import_order(doc_no, doc_type, task_type, *, owner="OWN-H", extra_cols="", extra_vals=""):
    system = next(s for s in api("GET", "/api/v2/external-systems") if s["code"] == SYS)
    text = f"doc_no,doc_type,owner_code,task_type,due_at{extra_cols}\n{doc_no},{doc_type},{owner},{task_type},{FUTURE}{extra_vals}\n"
    api("POST", "/api/v2/work-orders/import", json={"system_id": system["id"], "file_name": "o.csv", "csv_text": text})
    return next(o for o in api("GET", "/api/v2/work-orders", params={"system_id": system["id"], "q": doc_no, "status": ""})
                if o["external_doc_no"] == doc_no)


def released_task(doc_no, doc_type="return", task_type="return_inspection", **kw):
    wo = import_order(doc_no, doc_type, task_type, **kw)
    api("POST", f"/api/v2/work-orders/{wo['id']}/accept")
    out = api("POST", f"/api/v2/work-orders/{wo['id']}/release")
    return out


def refusals(ref_no):
    with main.SessionLocal() as db:
        exc = db.scalars(select(WmsException).where(WmsException.tenant_id == STATE["tenant_id"], WmsException.category == "qualification_refused",
                                                    WmsException.ref_no == ref_no)).all()
        events = db.scalars(select(WorkOrderEvent).where(WorkOrderEvent.tenant_id == STATE["tenant_id"],
                                                         WorkOrderEvent.event == "qualification_refused", WorkOrderEvent.ref_no == ref_no)
                            .order_by(WorkOrderEvent.created_at)).all()  # chronological (PostgreSQL has no implicit row order)
        return [(e.status, e.message) for e in exc], [e.detail for e in events]


def check(emp, package="WP-WV", task_type="return_inspection", **kw):
    return api("POST", "/api/v2/hr-sync/check", json={"employee_no": emp, "work_package_code": package, "task_type": task_type, **kw})


# ── tests ────────────────────────────────────────────────────────────────────

def test_pull_stores_snapshot_fills_hr_mappings_and_leaves_local_rows_alone():
    local = api("POST", "/api/v2/work-order-mappings", expect=201, json={"external_doc_type": "vas", "task_type": "relabel",
                                                                         "work_package_code": "WP-LOCAL", "delivery_model": "werkvertrag"})
    hr = FakeHR(snapshot())
    out = pull(hr)
    assert out["result"]["status"] == "updated" and out["status"]["version"] == hr.snap["version"] and not out["status"]["stale"]
    assert hr.calls[0]["url"] == "https://hr.example.com/api/v1/wms/downlink"
    assert hr.calls[0]["headers"]["X-API-Key"] == KEY and "If-None-Match" not in hr.calls[0]["headers"]
    assert out["result"]["counts"] == {"work_packages": 3, "mappings": 3, "employees": 3, "dispatch_jobs": 0}
    with main.SessionLocal() as db:
        row = db.scalar(select(HrSnapshot).where(HrSnapshot.tenant_id == STATE["tenant_id"], HrSnapshot.version == hr.snap["version"]))
        assert json.loads(row.payload_json)["qualifications"]["W-2"]["delivery_models"] == ["aueg"]
        hr_rows = db.scalars(select(WorkOrderMapping).where(WorkOrderMapping.tenant_id == STATE["tenant_id"],
                                                            WorkOrderMapping.source == "hr_snapshot", WorkOrderMapping.active.is_(True))).all()
        assert sorted((m.external_doc_type, m.work_package_code, m.delivery_model) for m in hr_rows) == [
            ("pick", "WP-AU", "aueg"), ("return", "WP-WV", "werkvertrag"), ("rma", "WP-WV", "werkvertrag")]
        ret = next(m for m in hr_rows if m.external_doc_type == "return")
        assert (ret.operation_code, ret.snapshot_version, json.loads(ret.sop_revision_json)["sop_code"]) == ("RET_GRADE", hr.snap["version"], "SOP-RET")
        assert db.get(WorkOrderMapping, local["id"]).active and db.get(WorkOrderMapping, local["id"]).source == "local"
    # unchanged → 304 (If-None-Match sent), the snapshot is confirmed as current, nothing re-applied
    again = pull(hr)
    assert again["result"]["status"] == "not_modified" and hr.calls[1]["headers"]["If-None-Match"] == f'"{hr.snap["version"]}"'
    # HR drops a mapping: its hr_snapshot row is deactivated, the local row stays
    hr.snap = snapshot(mappings=[mapping_row("pick", "pick", "WP-AU", "aueg")])
    third = pull(hr)
    assert third["result"]["mapping_result"]["deactivated"] == 2
    with main.SessionLocal() as db:
        assert db.get(WorkOrderMapping, local["id"]).active
        active = db.scalars(select(WorkOrderMapping.external_doc_type).where(WorkOrderMapping.tenant_id == STATE["tenant_id"],
                            WorkOrderMapping.source == "hr_snapshot", WorkOrderMapping.active.is_(True))).all()
        assert active == ["pick"]
    # the integration-round job does not pull again right away, and a wrong key is reported, never raised
    with main.SessionLocal() as db:
        assert HS.sync_round(db, db.get(main.Tenant, STATE["tenant_id"]))["status"] == "skipped"
    status = api("GET", "/api/v2/hr-sync", who="ann")
    assert status["paired"] and status["gate_active"] and status["summary"]["employees"] == 3 and status["downlink_url"] == ""
    fresh()


def test_gate_rules_by_snapshot():
    fresh()
    assert check("W-1")["allowed"] and check("W-1")["reason"] == "ok"
    leased = check("W-2")
    assert (leased["allowed"], leased["reason"]) == (False, "leased_worker") and "派遣员工" in leased["message"]
    assert check("W-1", package="WP-AU", task_type="pick")["reason"] == "not_leased"  # aueg package, own staff
    assert check("W-1", package="WP-WV2")["reason"] == "not_placed"  # no placement on that package in HR
    assert check("W-2", package="WP-AU", task_type="pick")["allowed"]
    missing = check("W-3")
    assert missing["reason"] == "skill_missing" and "外观分级" in missing["message"] and "L2" in missing["message"]
    assert check("W-404")["reason"] == "not_in_snapshot"
    assert check("W-1", package="WP-NOPE")["reason"] == "package_unknown"
    assert check("", package="WP-WV")["reason"] == "no_employee_no"
    fresh(ann_level=1)
    assert check("W-1")["reason"] == "skill_level"
    fresh(ann_until=(TODAY - timedelta(days=1)).isoformat())
    expired = check("W-1")
    assert expired["reason"] == "skill_expired" and "到期" in expired["message"]
    # a worker may only check themselves
    assert api("POST", "/api/v2/hr-sync/check", who="leo", json={"employee_no": "W-1", "work_package_code": "WP-WV"})["employee_no"] == "W-2"
    # HR dispatched the job to named people: someone else is refused even when qualified
    with main.SessionLocal() as db:
        t = db.get(main.Tenant, STATE["tenant_id"])
        HS.store_snapshot(db, t, snapshot(dispatch=[{"job_no": "J-1", "external_ref": "wms:W1:ext:LX-HRS:D-1", "work_package_code": "WP-WV",
                                                    "status": "open", "emp_nos": ["W-9"]}]))
        db.commit()
        refused = HS.gate(db, t, "W-1", "WP-WV", "return_inspection", refs=["wms:W1:ext:LX-HRS:D-1"])
        assert (refused["allowed"], refused["reason"]) == (False, "not_dispatched")
        assert HS.gate(db, t, "W-1", "WP-WV", "return_inspection", refs=["other"])["allowed"]
        # no work package → no gate at all
        assert HS.gate(db, t, "W-2", None, "pick")["reason"] == "no_work_package"
    fresh()


def test_leased_worker_refused_on_werkvertrag_task_qualified_worker_accepted_and_refusal_logged():
    fresh()
    out = released_task("GATE-1")
    task_id = out["work_task_id"]
    with main.SessionLocal() as db:
        task = db.get(main.WorkTask, task_id)
        ref = task.external_ref
        assert json.loads(task.payload)["work_package_code"] == "WP-WV" and task.assigned_employee_no == ""
    r = client.post(f"/api/v1/tasks/{task_id}/transition", headers=H["leo"], json={"status": "accepted"})
    assert r.status_code == 403 and "派遣员工" in r.json()["detail"] and "WP-WV" in r.json()["detail"]
    r = client.post(f"/api/v1/tasks/{task_id}/transition", headers=H["leo"], json={"status": "accepted"})
    assert r.status_code == 403
    exc, events = refusals(ref)
    assert len(exc) == 1 and exc[0][0] == "open" and "接任务被资质门禁拒绝" in exc[0][1] and exc[0][1].endswith("当天第 2 次")
    assert len(events) == 2
    labels = {e["category"]: e["label"] for e in api("GET", "/api/v2/exceptions", params={"category": "qualification_refused"})}
    assert labels == {"qualification_refused": "资质门禁拒绝"}
    with main.SessionLocal() as db:
        assert db.get(main.WorkTask, task_id).status == "released"  # nothing changed
    r = client.post(f"/api/v1/tasks/{task_id}/transition", headers=H["cem"], json={"status": "accepted"})
    assert r.status_code == 403 and "外观分级" in r.json()["detail"]
    # the qualified worker accepts and starts
    assert api("POST", f"/api/v1/tasks/{task_id}/transition", who="ann", json={"status": "accepted"})["assigned_employee_no"] == "W-1"
    assert api("POST", f"/api/v1/tasks/{task_id}/transition", who="ann", json={"status": "in_progress"})["status"] == "in_progress"
    # scans on the task: refused for the leased worker, fine for the qualified one
    r = client.post("/api/v1/scans", headers=H["leo"], json={"event_id": f"evt-{uuid.uuid4().hex[:8]}", "action": "exception", "doc_ref": ref})
    assert r.status_code == 403 and "派遣员工" in r.json()["detail"]
    ok = client.post("/api/v1/scans", headers=H["ann"], json={"event_id": f"evt-{uuid.uuid4().hex[:8]}", "action": "exception", "doc_ref": ref})
    assert ok.status_code == 201, ok.text
    exc, _ = refusals(ref)
    assert any("扫码被资质门禁拒绝" in m for _, m in exc)
    # once the qualification lapses in HR, starting again (after an exception) is refused for the assignee
    assert api("POST", f"/api/v1/tasks/{task_id}/transition", who="ann", json={"status": "exception", "note": "x"})["status"] == "exception"
    fresh(ann_level=1)
    r = client.post(f"/api/v1/tasks/{task_id}/transition", headers=H["admin"], json={"status": "in_progress"})
    assert r.status_code == 403 and "L1" in r.json()["detail"]
    fresh()
    assert api("POST", f"/api/v1/tasks/{task_id}/transition", json={"status": "in_progress"})["status"] == "in_progress"


def test_stale_snapshot_refuses_gated_work_and_raises_one_exception():
    fresh()
    out = released_task("STALE-1")
    with main.SessionLocal() as db:
        snap = HS.current_snapshot(db, STATE["tenant_id"])
        snap.confirmed_at = datetime.now(timezone.utc) - timedelta(hours=7)
        db.commit()
    status = api("GET", "/api/v2/hr-sync")
    assert status["stale"] and status["age_hours"] >= 7 and status["max_age_hours"] == 6
    r = client.post(f"/api/v1/tasks/{out['work_task_id']}/transition", headers=H["ann"], json={"status": "accepted"})
    assert r.status_code == 403 and "没有更新" in r.json()["detail"]
    stale = [e for e in api("GET", "/api/v2/exceptions", params={"category": "hr_snapshot_stale"})]
    assert len(stale) == 1 and stale[0]["severity"] == "critical" and stale[0]["label"] == "HR 资质快照过期"
    # HR unreachable: the round reports the error, keeps the exception open with the reason
    hr = FakeHR(snapshot())
    hr.down = True
    with mock.patch.object(HS.httpx, "get", hr.get), main.SessionLocal() as db:
        result = HS.sync_round(db, db.get(main.Tenant, STATE["tenant_id"]), now=datetime.now(timezone.utc) + timedelta(minutes=5))
        assert result["status"] == "error" and "连不上 HR" in result["error"]
    stale = api("GET", "/api/v2/exceptions", params={"category": "hr_snapshot_stale"})
    assert len(stale) == 1 and "连不上 HR" in stale[0]["message"]
    # tasks without a work package keep today's behaviour even while stale
    with main.SessionLocal() as db:
        plain = main.WorkTask(tenant_id=STATE["tenant_id"], external_ref=f"ERP-{uuid.uuid4().hex[:6]}", kind="inbound", payload="{}")
        db.add(plain)
        db.commit()
        plain_id = plain.id
    assert api("POST", f"/api/v1/tasks/{plain_id}/transition", who="leo", json={"status": "accepted"})["status"] == "accepted"
    # a longer limit (setting) makes it fresh again and closes the exception
    assert client.put("/api/v2/hr-sync/settings", headers=H["admin"], json={"max_age_hours": 0}).status_code == 422
    assert client.put("/api/v2/hr-sync/settings", headers=H["ann"], json={"max_age_hours": 12}).status_code == 403
    assert not api("PUT", "/api/v2/hr-sync/settings", json={"max_age_hours": 12})["stale"]
    assert api("GET", "/api/v2/exceptions", params={"category": "hr_snapshot_stale"}) == []
    api("PUT", "/api/v2/hr-sync/settings", json={"max_age_hours": 6})
    assert api("GET", "/api/v2/hr-sync")["stale"]
    # the next good pull (304 confirms the snapshot) resolves it
    with main.SessionLocal() as db:
        current = HS.current_snapshot(db, STATE["tenant_id"]).version
    hr = FakeHR(snapshot(version=current))
    assert pull(hr)["result"]["status"] == "not_modified"
    assert api("GET", "/api/v2/exceptions", params={"category": "hr_snapshot_stale"}) == []
    assert api("POST", f"/api/v1/tasks/{out['work_task_id']}/transition", who="ann", json={"status": "accepted"})["status"] == "accepted"


def test_aueg_release_assigns_the_named_worker_only_when_the_gate_clears_them():
    fresh()
    ok = released_task("AU-1", "pick", "pick", extra_cols=",assigned_employee_no", extra_vals=",W-2")
    wrong = released_task("AU-2", "pick", "pick", extra_cols=",assigned_employee_no", extra_vals=",W-1")
    with main.SessionLocal() as db:
        assert db.get(main.WorkTask, ok["work_task_id"]).assigned_employee_no == "W-2"
        assert db.get(main.WorkTask, wrong["work_task_id"]).assigned_employee_no == ""
        assert db.get(WorkOrder, wrong["id"]).requested_employee_no == ""
    detail = api("GET", f"/api/v2/work-orders/{wrong['id']}")
    refused = [e for e in detail["events"] if e["event"] == "qualification_refused"]
    assert len(refused) == 1 and "W-1" in refused[0]["detail"] and "保持未指派" in refused[0]["detail"]
    assert "指派" not in next(e for e in detail["events"] if e["event"] == "released")["detail"]
    exc, _ = refusals("AU-2@1")
    assert len(exc) == 1 and "按仓库方指定派人" in exc[0][1]


def test_return_inspection_of_a_work_package_return_is_gated():
    fresh()
    wo = import_order("RMA-HRS-1", "rma", "return_inspection", owner="OWN-A", extra_cols=",sku,qty", extra_vals=",HRS-SKU-1,2")
    api("POST", f"/api/v2/work-orders/{wo['id']}/accept")
    released = api("POST", f"/api/v2/work-orders/{wo['id']}/release")
    assert released["internal_type"] == "return"
    with main.SessionLocal() as db:
        rma = db.get(ReturnOrder, released["return_order_id"]).rma_no
    # receipt is work of the package too: the leased worker is refused, the qualified one receives
    r = client.post("/api/v2/returns/receive", headers=H["leo"], json={"code": rma})
    assert r.status_code == 403 and "派遣员工" in r.json()["detail"]
    assert api("POST", "/api/v2/returns/receive", who="ann", json={"code": rma})["matched"]
    rid = released["return_order_id"]
    # 快速质检 (SKU + quantity) is refused for a return of a work package: it would skip the per-step skills, photos and test
    body = {"sku": "HRS-SKU-1", "quantity": 1, "grade": "C", "disposition": "quarantine", "use_state": "used"}
    for who in ("leo", "ann"):
        r = client.post(f"/api/v2/returns/{rid}/inspect", headers=H[who], json=body)
        assert r.status_code == 409 and "工作包" in r.json()["detail"] and "逐件处理" in r.json()["detail"]
    # the per-unit inspection is gated the same way (leased worker refused), the qualified one inspects
    jpeg = "data:image/jpeg;base64," + __import__("base64").b64encode(b"\xff\xd8\xff" + os.urandom(32)).decode()

    def photo_ids(*kinds):
        return [api("POST", "/api/v2/photos", who="ann", expect=201, json={"kind": k, "data_url": jpeg})["id"] for k in kinds]
    unit = api("POST", "/api/v2/return-units", who="ann", expect=201, json={"return_id": rid, "sku": "HRS-SKU-1", "quantity": 1,
                                                                           "photo_ids": photo_ids("outer_box", "parcel_seal")})["units"][0]
    inspect = {"use_state": "used", "accessories_complete": True, "battery_state": "none", "category": "home",
               "photo_ids": photo_ids("contents")}
    r = client.post(f"/api/v2/return-units/{unit['id']}/inspect", headers=H["leo"], json=inspect)
    assert r.status_code == 403 and "派遣员工" in r.json()["detail"]
    assert api("POST", f"/api/v2/return-units/{unit['id']}/inspect", who="ann", json=inspect)["status"] == "inspected"
    api("POST", f"/api/v2/return-units/{unit['id']}/cancel", json={"reason": "nur Gate-Test"})  # closed: completion may proceed
    with main.SessionLocal() as db:
        assert db.get(ReturnOrder, rid).status == "inspected"
    r = client.post(f"/api/v2/returns/{released['return_order_id']}/complete", headers=H["cem"])
    assert r.status_code == 403 and "外观分级" in r.json()["detail"]
    assert api("POST", f"/api/v2/returns/{released['return_order_id']}/complete", who="ann")["status"] == "completed"
    exc, events = refusals(rma)  # one exception per person / reason / day; every attempt is in the event trail
    assert {m.split("被")[0] for _, m in exc} == {"退货鉴定", "退货完成"}
    assert {d.split("被")[0] for d in events} == {"退货收货", "退货鉴定", "退货完成"}


def test_a_warehouse_never_paired_has_no_gate_and_snapshot_view_holds_no_names():
    with main.SessionLocal() as db:
        lone = main.Tenant(slug=f"lone-{uuid.uuid4().hex[:6]}", name="Lone")
        db.add(lone)
        db.commit()
        assert HS.gate(db, lone, "W-2", "WP-WV", "return_inspection")["reason"] == "gate_inactive"
        assert not HS.snapshot_status(db, lone)["stale"]
        assert HS.sync_round(db, lone)["status"] == "not_paired"
        assert db.scalar(select(func.count(WmsException.id)).where(WmsException.tenant_id == lone.id)) == 0
        state = db.scalar(select(HrSyncState).where(HrSyncState.tenant_id == lone.id))
        assert state.last_status == "not_paired"
    fresh()
    view = api("GET", "/api/v2/hr-sync/snapshot")
    assert set(view["qualifications"]) == {"W-1", "W-2", "W-3"} and "Kunde" in view["work_packages"][0]["customer"]
    assert client.get("/api/v2/hr-sync/snapshot", headers=H["ann"]).status_code == 403
    # a snapshot for another warehouse is refused and reported
    with main.SessionLocal() as db:
        t = db.get(main.Tenant, STATE["tenant_id"])
        bad = snapshot()
        bad["warehouse_code"] = "W9"
        assert HS.store_snapshot(db, t, bad)["status"] == "error"
        db.commit()
        assert "W9" in db.scalar(select(HrSyncState).where(HrSyncState.tenant_id == t.id)).last_error
    fresh()


# ── gate coverage: every kind of work released from a work order, refs HR knows, completion ─────────────────────

GRADING = [{"code": "RET_GRADING", "min_level": 2}]


def gate_maps():
    """HR's default mappings plus VAS (photo) and inbound (receive) work of the Werkvertrag package WP-WV."""
    return snapshot()["mappings"] + [
        mapping_row("photo", "photo", "WP-WV", "werkvertrag", release="vas", required_skills=GRADING),
        mapping_row("asn", "receive", "WP-WV", "werkvertrag", release="inbound", required_skills=GRADING)]


def released_doc(doc_no, doc_type, task_type, sku="HRS-SKU-1", qty=4):
    wo = import_order(doc_no, doc_type, task_type, owner="OWN-A", extra_cols=",sku,qty", extra_vals=f",{sku},{qty}")
    api("POST", f"/api/v2/work-orders/{wo['id']}/accept")
    return api("POST", f"/api/v2/work-orders/{wo['id']}/release")


def ensure_locations():
    with main.SessionLocal() as db:
        for code, zone in (("REC-01", "receiving"), ("STO-01", "storage")):
            if not db.scalar(select(main.WarehouseLocation).where(main.WarehouseLocation.tenant_id == STATE["tenant_id"],
                                                                  main.WarehouseLocation.code == code)):
                db.add(main.WarehouseLocation(tenant_id=STATE["tenant_id"], code=code, zone_type=zone))
        db.commit()


def scan(who, doc_ref, action="exception", **kw):
    return client.post("/api/v1/scans", headers=H[who], json={"event_id": f"evt-{uuid.uuid4().hex[:10]}", "action": action,
                                                              "doc_ref": doc_ref, **kw})


def test_vas_order_released_from_a_work_package_order_is_gated():
    fresh(mappings=gate_maps())
    rel = released_doc("VAS-G-1", "photo", "photo")
    assert rel["internal_type"] == "vas"
    vas_id = rel["vas_order_id"]
    with main.SessionLocal() as db:
        vas_no = db.get(main.VasOrder if hasattr(main, "VasOrder") else __import__("ext.models", fromlist=["VasOrder"]).VasOrder,
                        vas_id).vas_no
    r = client.post(f"/api/v2/vas/{vas_id}/start", headers=H["leo"])
    assert r.status_code == 403 and "派遣员工" in r.json()["detail"] and "WP-WV" in r.json()["detail"]
    r = client.post(f"/api/v2/vas/{vas_id}/start", headers=H["cem"])
    assert r.status_code == 403 and "外观分级" in r.json()["detail"]
    assert next(v for v in api("GET", "/api/v2/vas") if v["id"] == vas_id)["status"] == "requested"  # nothing changed
    assert api("POST", f"/api/v2/vas/{vas_id}/start", who="ann")["status"] == "in_progress"
    step = {"done_qty": 2, "location_code": "-"}
    r = client.post(f"/api/v2/vas/{vas_id}/complete", headers=H["leo"], json=step)
    assert r.status_code == 403 and "派遣员工" in r.json()["detail"]
    r = client.post(f"/api/v2/vas/{vas_id}/complete", headers=H["cem"], json=step)
    assert r.status_code == 403 and "外观分级" in r.json()["detail"]
    assert api("POST", f"/api/v2/vas/{vas_id}/complete", who="ann", json=step)["done_qty"] == 2
    # a scan whose doc_ref is the VAS number is gated as well
    assert scan("leo", vas_no).status_code == 403 and scan("ann", vas_no).status_code == 201
    exc, events = refusals(vas_no)  # one exception per person / reason / day; every attempt is in the event trail
    assert len(exc) == 2 and {d.split("被")[0] for d in events} == {"增值服务开工", "增值服务完成", "扫码"} and len(events) == 5
    # a VAS order made in the console (no work order, no work package) keeps today's behaviour
    own = api("POST", "/api/v2/vas", expect=201, json={"client_code": "OWN-A", "service_type": "photo", "sku": "HRS-SKU-1", "quantity": 1})
    assert api("POST", f"/api/v2/vas/{own['id']}/start", who="leo")["status"] == "in_progress"


def test_vas_work_event_is_not_a_stock_movement_in_the_sku_ledger():
    from ext.hrjobs import hr_work_event
    from ext.models import LabelPrintJob, VasOrder
    with main.SessionLocal() as db:
        t = STATE["tenant_id"]
        if not db.scalar(select(main.SKU).where(main.SKU.tenant_id == t, main.SKU.sku == "HRS-REL-A")):
            db.add(main.WarehouseLocation(tenant_id=t, code="STO-REL", zone_type="storage"))
            db.add(main.SKU(tenant_id=t, sku="HRS-REL-A", title="old label", client_code="OWN-A"))
            db.add(main.SKU(tenant_id=t, sku="HRS-REL-B", title="new label", client_code="OWN-A"))
            db.flush()
        loc = db.scalar(select(main.WarehouseLocation).where(main.WarehouseLocation.tenant_id == t, main.WarehouseLocation.code == "STO-REL"))
        old = db.scalar(select(main.SKU).where(main.SKU.tenant_id == t, main.SKU.sku == "HRS-REL-A"))
        db.add(main.InventoryLot(tenant_id=t, sku_id=old.id, location_id=loc.id, lot_code=f"L-{uuid.uuid4().hex[:6]}", quantity=5))
        old.on_hand = (old.on_hand or 0) + 5
        db.commit()
    vas = api("POST", "/api/v2/vas", expect=201, json={"client_code": "OWN-A", "service_type": "relabel", "sku": "HRS-REL-A",
                                                       "target_sku": "HRS-REL-B", "quantity": 5})
    with main.SessionLocal() as db:
        db.add(LabelPrintJob(tenant_id=STATE["tenant_id"], ref_type="vas", ref_id=vas["id"], template="sku", code="HRS-REL-B",
                             language="de", labels=5))
        db.commit()
    api("POST", f"/api/v2/vas/{vas['id']}/start", who="ann")
    api("POST", f"/api/v2/vas/{vas['id']}/complete", who="ann", json={"done_qty": 5, "location_code": "STO-REL",
                                                                       "verify_codes": ["HRS-REL-B"] * 3})
    # the per-SKU stock ledger shows the stock that really moved: 5 left the old label, 5 arrived on the new one
    old_rows = [r for r in api("GET", "/api/v2/reports/ledger", params={"sku": "HRS-REL-A"}) if r["doc_ref"] == vas["vas_no"]]
    new_rows = [r for r in api("GET", "/api/v2/reports/ledger", params={"sku": "HRS-REL-B"}) if r["doc_ref"] == vas["vas_no"]]
    assert [(r["action"], r["quantity"]) for r in old_rows] == [("vas_relabel_out", -5)]
    assert [(r["action"], r["quantity"]) for r in new_rows] == [("vas_relabel_in", 5)]
    # the unit of work for HR is still there, with the order's client and the real quantity, and goes to the outbox
    with main.SessionLocal() as db:
        work = db.scalar(select(main.Operation).where(main.Operation.doc_ref == vas["vas_no"], main.Operation.action == "vas_relabel"))
        assert (work.sku, work.quantity, work.client_code) == ("", 5, "OWN-A")
        assert hr_work_event(work) == {"op": "vas_relabel", "qty": 5, "work_ref": f"vas:{vas['id']}:5"}
        assert db.scalar(select(main.Outbox).where(main.Outbox.operation_id == work.id)) is not None
        assert db.get(VasOrder, vas["id"]).status == "completed"


def test_receipt_work_on_documents_released_from_work_orders_is_gated():
    fresh(mappings=gate_maps())
    ensure_locations()
    # return order: receipt (POST /returns/receive) and a 'return' scan on its RMA
    rel = released_doc("RMA-G-3", "rma", "return_inspection", qty=2)
    with main.SessionLocal() as db:
        rma = db.get(ReturnOrder, rel["return_order_id"]).rma_no
    r = client.post("/api/v2/returns/receive", headers=H["leo"], json={"code": rma})
    assert r.status_code == 403 and "派遣员工" in r.json()["detail"]
    with main.SessionLocal() as db:
        assert db.get(ReturnOrder, rel["return_order_id"]).status == "expected"
    r = scan("leo", rma, action="return", sku="HRS-SKU-1", quantity=1, location="QUA-01")
    assert r.status_code == 403 and "派遣员工" in r.json()["detail"]
    assert api("POST", "/api/v2/returns/receive", who="ann", json={"code": rma})["matched"]
    _, events = refusals(rma)
    assert [d.split("被")[0] for d in events] == ["退货收货", "扫码"]
    # inbound order: arrival, receipt (also what receive-carton books through), finish, putaway, scans on the ASN
    rel = released_doc("ASN-G-3", "asn", "receive", qty=3)
    assert rel["internal_type"] == "inbound"
    inbound_id = rel["inbound_order_id"]
    asn = api("GET", f"/api/v2/inbound/{inbound_id}")["asn_no"]
    r = client.post(f"/api/v2/inbound/{inbound_id}/arrive", headers=H["leo"], json={})
    assert r.status_code == 403 and "派遣员工" in r.json()["detail"]
    assert api("GET", f"/api/v2/inbound/{inbound_id}")["status"] == "submitted"
    assert api("POST", f"/api/v2/inbound/{inbound_id}/arrive", who="ann", json={})["status"] == "arrived"
    line = {"sku": "HRS-SKU-1", "quantity": 1, "location_code": "REC-01"}
    r = client.post(f"/api/v2/inbound/{inbound_id}/receive", headers=H["leo"], json={"event_id": "rcv-g3-leo", **line})
    assert r.status_code == 403 and "派遣员工" in r.json()["detail"]
    r = client.post(f"/api/v2/inbound/{inbound_id}/receive", headers=H["cem"], json={"event_id": "rcv-g3-cem", **line})
    assert r.status_code == 403 and "外观分级" in r.json()["detail"]
    got = api("POST", f"/api/v2/inbound/{inbound_id}/receive", who="ann", json={"event_id": "rcv-g3-ann", **line, "quantity": 2})
    task_id = got["putaway_task"]["id"]
    assert api("POST", f"/api/v2/inbound/{inbound_id}/receive", json={"event_id": "rcv-g3-adm", **line})["duplicate"] is False  # admin
    assert scan("leo", asn).status_code == 403 and scan("ann", asn).status_code == 201
    put = {"sku": "HRS-SKU-1", "location_code": "STO-01", "quantity": 1}
    r = client.post(f"/api/v2/putaway/tasks/{task_id}/confirm", headers=H["leo"], json={"event_id": "put-g3-leo", **put})
    assert r.status_code == 403 and "派遣员工" in r.json()["detail"]
    assert api("POST", f"/api/v2/putaway/tasks/{task_id}/confirm", who="ann", json={"event_id": "put-g3-ann", **put})["duplicate"] is False
    r = client.post(f"/api/v2/inbound/{inbound_id}/finish", headers=H["leo"], json={})
    assert r.status_code == 403
    assert api("POST", f"/api/v2/inbound/{inbound_id}/finish", who="ann", json={})["status"] == "received"
    _, events = refusals(asn)
    assert sorted(d.split("被")[0] for d in events) == sorted(["到货登记", "收货", "收货", "扫码", "上架", "收货完成"])
    # an ASN made in the console (no work order) keeps today's behaviour for every worker
    own = api("POST", "/api/v2/inbound", expect=201, json={"client_code": "OWN-A", "inbound_type": "pallet",
                                                           "lines": [{"sku": "HRS-SKU-1", "expected_qty": 1}]})
    assert api("POST", f"/api/v2/inbound/{own['id']}/arrive", who="leo", json={})["status"] == "arrived"
    assert scan("leo", own["asn_no"]).status_code == 201


def test_hr_dispatch_list_matches_the_refs_the_push_gives_hr():
    from ext import hrjobs
    fresh()
    with main.SessionLocal() as db:  # a bulk-import / ERP task of a work package (no work order): HR knows it as wms:W1:task:{id}
        task = main.WorkTask(tenant_id=STATE["tenant_id"], external_ref=f"bulk:G4:{uuid.uuid4().hex[:6]}", kind="service",
                             payload=json.dumps({"work_package_code": "WP-WV", "task_type": "return_inspection"}))
        db.add(task)
        db.commit()
        bulk_id, bulk_ref = task.id, task.external_ref
        t = db.get(main.Tenant, STATE["tenant_id"])
        bulk_hr_ref = hrjobs.hr_job_ref(db, t, "task", task)
        assert bulk_hr_ref == f"wms:W1:task:{bulk_id}"
    # a work order with a long document number: the push hashes refs over 120 characters
    long_doc = "L" * 105
    long_task = released_task(long_doc)["work_task_id"]
    long_hr_ref = hrjobs.hr_ref("W1", SYS, long_doc)
    with main.SessionLocal() as db:
        pushed = {j["external_ref"] for j in hrjobs.job_snapshot(db, db.get(main.Tenant, STATE["tenant_id"]))}
    assert {bulk_hr_ref, long_hr_ref} <= pushed and len(long_hr_ref) <= 120
    dispatch = [{"job_no": "J-G4", "external_ref": bulk_hr_ref, "status": "open", "emp_nos": ["W-9"]},
                {"job_no": "J-G4L", "external_ref": long_hr_ref, "status": "open", "emp_nos": ["W-9"]}]
    with main.SessionLocal() as db:
        HS.store_snapshot(db, db.get(main.Tenant, STATE["tenant_id"]), snapshot(dispatch=dispatch))
        db.commit()
    for task_id, job in ((bulk_id, "J-G4"), (long_task, "J-G4L")):
        r = client.post(f"/api/v1/tasks/{task_id}/transition", headers=H["ann"], json={"status": "accepted"})
        assert r.status_code == 403 and job in r.json()["detail"] and "派工名单" in r.json()["detail"], r.text
    r = scan("ann", bulk_ref)
    assert r.status_code == 403 and "J-G4" in r.json()["detail"]
    # HR adds W-1 to the dispatch list: accepted
    for job in dispatch:
        job["emp_nos"] = ["W-9", "W-1"]
    with main.SessionLocal() as db:
        HS.store_snapshot(db, db.get(main.Tenant, STATE["tenant_id"]), snapshot(dispatch=dispatch))
        db.commit()
    assert api("POST", f"/api/v1/tasks/{bulk_id}/transition", who="ann", json={"status": "accepted"})["status"] == "accepted"
    assert api("POST", f"/api/v1/tasks/{long_task}/transition", who="ann", json={"status": "accepted"})["status"] == "accepted"
    fresh()


def test_worker_completing_a_task_an_admin_started_unassigned_passes_the_gate_and_is_stamped():
    fresh()
    task_id = released_task("DONE-G5")["work_task_id"]
    assert api("POST", f"/api/v1/tasks/{task_id}/transition", json={"status": "accepted"})["assigned_employee_no"] == ""
    assert api("POST", f"/api/v1/tasks/{task_id}/transition", json={"status": "in_progress"})["status"] == "in_progress"
    with main.SessionLocal() as db:
        ref = db.get(main.WorkTask, task_id).external_ref
    r = client.post(f"/api/v1/tasks/{task_id}/transition", headers=H["leo"], json={"status": "completed"})
    assert r.status_code == 403 and "派遣员工" in r.json()["detail"]
    r = client.post(f"/api/v1/tasks/{task_id}/transition", headers=H["cem"], json={"status": "completed"})
    assert r.status_code == 403 and "外观分级" in r.json()["detail"]
    with main.SessionLocal() as db:
        assert db.get(main.WorkTask, task_id).status == "in_progress"
    done = api("POST", f"/api/v1/tasks/{task_id}/transition", who="ann", json={"status": "completed"})
    assert (done["status"], done["assigned_employee_no"]) == ("completed", "W-1")
    _, events = refusals(ref)
    assert [d.split("被")[0] for d in events] == ["完成任务", "完成任务"]


def test_owner_named_worker_kept_only_when_hrs_package_model_is_aueg():
    fresh()
    system = next(s for s in api("GET", "/api/v2/external-systems") if s["code"] == SYS)
    with main.SessionLocal() as db:  # a local mapping that calls HR's Werkvertrag package WP-WV aueg (saved before HR said otherwise)
        db.add(WorkOrderMapping(tenant_id=STATE["tenant_id"], external_system_id=system["id"], external_doc_type="loc",
                                task_type="return_inspection", work_package_code="WP-WV", delivery_model="aueg", source="local",
                                release_target="task"))
        db.commit()
        t = db.get(main.Tenant, STATE["tenant_id"])
        assert (HS.snapshot_package_model(db, t, "WP-WV"), HS.snapshot_package_model(db, t.id, "WP-AU")) == ("werkvertrag", "aueg")
        assert HS.snapshot_package_model(db, t, "WP-NOPE") is None and HS.snapshot_package_model(db, t, "") is None
        assert HS.mapping_model_conflict(db, t, "WP-AU", "aueg") is None and HS.mapping_model_conflict(db, t, "WP-NOPE", "aueg") is None
        conflict = HS.mapping_model_conflict(db, t, "WP-WV", "aueg")
        assert "WP-WV" in conflict and "承揽" in conflict and "派遣" in conflict
    rel = released_task("LOC-G2", "loc", "return_inspection", extra_cols=",assigned_employee_no", extra_vals=",W-1")
    with main.SessionLocal() as db:
        assert db.get(main.WorkTask, rel["work_task_id"]).assigned_employee_no == ""
        assert db.get(WorkOrder, rel["id"]).requested_employee_no == ""
    ignored = [e for e in api("GET", f"/api/v2/work-orders/{rel['id']}")["events"] if e["event"] == "assignee_ignored"]
    assert ignored and any("W-1" in e["detail"] for e in ignored)  # dropped at release (or already at intake), never assigned
    # without an HR entry for the package (never paired), the local model decides
    with main.SessionLocal() as db:
        lone = main.Tenant(slug=f"lone-{uuid.uuid4().hex[:6]}", name="Lone")
        db.add(lone)
        db.flush()
        wo = WorkOrder(tenant_id=lone.id, external_system_id="x", external_doc_no="L-1", task_type="pick", work_package_code="WP-L",
                       delivery_model="aueg", requested_employee_no="W-5")
        admin = db.scalar(select(main.User).where(main.User.tenant_id == STATE["tenant_id"], main.User.username == "admin"))
        assert HS.gate_requested_assignee(db, admin, wo) == "W-5"
        db.rollback()


def test_dock_and_vehicle_scans_are_not_gated_by_a_document_number_they_happen_to_equal():
    """A dock / vehicle scan names a container or vehicle number. When that number equals the owner's document number of
    a Werkvertrag work order, or an ASN number, every dock worker can still record the dock event; work scans on the same
    number stay gated."""
    fresh(mappings=gate_maps())
    rel = released_task("CONT-Y1")  # the owner's document number is the container number
    with main.SessionLocal() as db:
        task_ref = db.get(main.WorkTask, rel["work_task_id"]).external_ref
    inbound = released_doc("ASN-Y1", "asn", "receive", qty=2)
    asn = api("GET", f"/api/v2/inbound/{inbound['inbound_order_id']}")["asn_no"]
    yard = [("dock_in", {"location": "D1"}), ("dock_out", {"location": "D1"}), ("vehicle_checkin", {}), ("vehicle_dispatch", {})]
    for ref in ("CONT-Y1", asn):
        for who in ("leo", "cem"):  # leased / not qualified for WP-WV
            for action, extra in yard:
                r = scan(who, ref, action=action, **extra)
                assert r.status_code == 201, (ref, who, action, r.text)
    assert refusals(task_ref) == ([], []) and refusals(asn) == ([], [])
    for ref in ("CONT-Y1", asn):  # work on the document is still checked
        r = scan("leo", ref)
        assert r.status_code == 403 and "派遣员工" in r.json()["detail"], r.text
    assert len(refusals(task_ref)[1]) == 1 and len(refusals(asn)[1]) == 1


def test_refused_carton_receipt_leaves_no_quantity_difference_for_the_owner():
    """receive-carton checks the worker before it records a carton quantity difference (an exception the owner sees): a
    refused scan leaves only the refusal; the carton stays unreceived."""
    from ext.models import HandlingUnit
    fresh(mappings=gate_maps())
    ensure_locations()
    rel = released_doc("ASN-G-6", "asn", "receive", qty=3)
    inbound_id = rel["inbound_order_id"]
    asn = api("GET", f"/api/v2/inbound/{inbound_id}")["asn_no"]
    assert api("POST", f"/api/v2/inbound/{inbound_id}/arrive", who="ann", json={})["status"] == "arrived"
    with main.SessionLocal() as db:
        sku = db.scalar(select(main.SKU).where(main.SKU.tenant_id == STATE["tenant_id"], main.SKU.sku == "HRS-SKU-1"))
        hu = HandlingUnit(tenant_id=STATE["tenant_id"], code=f"{asn}|C001|HRS-SKU-1|3", hu_type="carton", container_type="inbound",
                          container_id=inbound_id, client_code="OWN-A", dest="STOCK", seq_no="C001", sku_id=sku.id, expected_qty=3,
                          contents_json=json.dumps([{"sku": "HRS-SKU-1", "quantity": 3}]))
        db.add(hu)
        db.commit()
        code = hu.code

    def differences():
        with main.SessionLocal() as db:
            return db.scalars(select(WmsException).where(WmsException.tenant_id == STATE["tenant_id"], WmsException.ref_no == asn,
                                                         WmsException.category == "carton_qty_mismatch")).all()

    body = {"code": code, "counted_qty": 2}  # one short
    for who, reason in (("leo", "派遣员工"), ("cem", "外观分级")):
        r = client.post("/api/v2/inbound/receive-carton", headers=H[who], json=body)
        assert r.status_code == 403 and reason in r.json()["detail"], r.text
    assert differences() == []
    with main.SessionLocal() as db:
        assert db.scalar(select(HandlingUnit).where(HandlingUnit.tenant_id == STATE["tenant_id"], HandlingUnit.code == code)).status == "created"
    _, events = refusals(asn)
    assert [d.split("被")[0] for d in events] == ["收货", "收货"]
    got = api("POST", "/api/v2/inbound/receive-carton", who="ann", json=body)
    assert got["differences"] == {"HRS-SKU-1": -1} and got["unit"]["status"] == "received"
    assert len(differences()) == 1


# ── regression tests of the third checker round ───────────────────────────────

def test_dock_and_vehicle_scans_on_the_ref_of_a_work_package_task_are_not_gated():
    """A bulk-import headhaul task of a work package whose work ref is the container number: dock / vehicle scans on that
    number record the yard, not package work, so every worker may record them; a work scan on it stays gated."""
    fresh()
    ref = f"MSCU{uuid.uuid4().hex[:7].upper()}"
    with main.SessionLocal() as db:
        db.add(main.WorkTask(tenant_id=STATE["tenant_id"], external_ref=ref, kind="service",
                             payload=json.dumps({"work_package_code": "WP-WV", "task_type": "transfer"})))
        db.commit()
    yard = [("dock_in", {"location": "D1"}), ("dock_out", {"location": "D1"}), ("vehicle_checkin", {}), ("vehicle_dispatch", {})]
    for who in ("leo", "cem", "ann"):  # leased / not qualified / qualified for WP-WV
        for action, extra in yard:
            r = scan(who, ref, action=action, **extra)
            assert r.status_code == 201, (who, action, r.text)
    assert refusals(ref) == ([], [])
    r = scan("leo", ref)
    assert r.status_code == 403 and "派遣员工" in r.json()["detail"], r.text


def test_a_deadlock_while_a_pull_remaps_open_orders_is_409_and_the_round_retries(monkeypatch):
    """PostgreSQL breaks a lock cycle between an accept and the remap of a new HR snapshot: 立即同步 answers 409 with a
    plain sentence (not 500) and stores nothing; the integration round rolls back, leaves no error behind and pulls again
    next round."""
    import psycopg
    from sqlalchemy.exc import OperationalError
    from ext import workorders as WO
    fresh()
    with main.SessionLocal() as db:
        before = (HS.sync_state(db, STATE["tenant_id"]).current_version, HS.sync_state(db, STATE["tenant_id"]).last_status)
    hr = FakeHR(snapshot())  # a new version: HR's mappings are applied and the open orders remapped

    def deadlocked(*a, **kw):
        raise OperationalError("SELECT … FOR UPDATE", {}, psycopg.errors.DeadlockDetected("deadlock detected"))

    monkeypatch.setattr(WO, "remap_open_orders", deadlocked)
    raw = TestClient(main.app, raise_server_exceptions=False)
    with mock.patch.object(HS.httpx, "get", hr.get):
        r = raw.post("/api/v2/hr-sync/pull", headers=H["admin"])
        assert r.status_code == 409 and r.json()["detail"] == "有人同时在接单或改映射，请再试一次", r.text
        with main.SessionLocal() as db:
            out = HS.sync_round(db, db.get(main.Tenant, STATE["tenant_id"]), now=datetime.now(timezone.utc) + timedelta(minutes=5))
        assert out["status"] == "retry", out
    with main.SessionLocal() as db:
        state = HS.sync_state(db, STATE["tenant_id"])
        assert (state.current_version, state.last_status) == before and state.last_error == ""
        assert db.scalar(select(HrSnapshot).where(HrSnapshot.tenant_id == STATE["tenant_id"],
                                                  HrSnapshot.version == hr.snap["version"])) is None
    monkeypatch.undo()
    assert pull(hr)["result"]["status"] == "updated"
