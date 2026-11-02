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
                                                         WorkOrderEvent.event == "qualification_refused", WorkOrderEvent.ref_no == ref_no)).all()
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
    api("POST", "/api/v2/returns/receive", who="leo", json={"code": rma})
    body = {"sku": "HRS-SKU-1", "quantity": 1, "grade": "C", "disposition": "quarantine"}
    r = client.post(f"/api/v2/returns/{released['return_order_id']}/inspect", headers=H["leo"], json=body)
    assert r.status_code == 403 and "派遣员工" in r.json()["detail"]
    assert api("POST", f"/api/v2/returns/{released['return_order_id']}/inspect", who="ann", json=body)["return"]["status"] == "inspected"
    r = client.post(f"/api/v2/returns/{released['return_order_id']}/complete", headers=H["cem"])
    assert r.status_code == 403 and "外观分级" in r.json()["detail"]
    assert api("POST", f"/api/v2/returns/{released['return_order_id']}/complete", who="ann")["status"] == "completed"
    exc, _ = refusals(rma)
    assert {m.split("被")[0] for _, m in exc} == {"退货鉴定", "退货完成"}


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
