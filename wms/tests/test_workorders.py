"""作业中枢 · 标准工单 + 文件通道 (P0-1 / P0-2): idempotent import, pending-mapping pool, accept / reject / release,
capacity, versions, cancel, and the AÜG rule (an owner may name our worker only on aueg work packages) in both
the work-order file channel and the old bulk import."""
import base64
import io
import json
import os
import tempfile
import uuid
import zipfile
from datetime import datetime, timedelta

if "DATABASE_URL" not in os.environ:
    _db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    _db.close()
    os.environ["DATABASE_URL"] = f"sqlite:///{_db.name}"
os.environ.setdefault("WMS_JWT_SECRET", "test-signing-secret-with-at-least-thirty-two-bytes")
os.environ.setdefault("WMS_ENCRYPTION_KEY", "xwzV7jz3fZ0y4S-PwWz4a5mC_BPM2Ry2fQbqE3mR9o0=")
os.environ["WMS_DISABLE_MONITOR"] = "1"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event, func, select  # noqa: E402
from sqlalchemy import update as sa_update  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

import main  # noqa: E402
from ext import hrsync as HS  # noqa: E402
from ext import workorders as WO  # noqa: E402
from ext.models import (Client, ExternalIdMap, ExternalSystem, ReturnOrder, WmsException, WorkOrder, WorkOrderEvent,  # noqa: E402
                        WorkOrderLine, WorkOrderMapping)

SLUG = "wo-warehouse"
client = TestClient(main.app)
H: dict = {}
STATE: dict = {}
FUTURE = (datetime.now() + timedelta(days=5)).strftime("%Y-%m-%d")


def api(method, path, who="admin", expect=200, **kw):
    r = client.request(method, path, headers=H[who], **kw)
    assert r.status_code == expect, (method, path, r.status_code, r.text)
    return r.json() if "json" in r.headers.get("content-type", "") else r.text


def setup_module():
    main.Base.metadata.create_all(main.engine)
    with main.SessionLocal() as db:
        if not db.scalar(select(main.Tenant).where(main.Tenant.slug == SLUG)):
            tenant = main.Tenant(slug=SLUG, name="Work hub WH")
            db.add(tenant)
            db.flush()
            for username, role, emp in [("admin", "admin", ""), ("worker", "worker", "W-1"), ("worker2", "worker", "W-2")]:
                db.add(main.User(tenant_id=tenant.id, username=username, display_name=username, role=role, employee_no=emp,
                                 password_hash=main.pwd.hash("Password-123456!")))
            db.add(Client(tenant_id=tenant.id, code="OWN-A", name="Owner A"))
            db.add(main.SKU(tenant_id=tenant.id, sku="WO-SKU-1", title="Return item", client_code="OWN-A"))
            db.commit()
        STATE["tenant_id"] = db.scalar(select(main.Tenant.id).where(main.Tenant.slug == SLUG))
    for name in ("admin", "worker", "worker2"):
        r = client.post("/api/v1/auth/login", json={"tenant_slug": SLUG, "username": name, "password": "Password-123456!"})
        assert r.status_code == 200, r.text
        H[name] = {"Authorization": "Bearer " + r.json()["access_token"]}


def new_system(**settings) -> dict:
    code = "SYS-" + uuid.uuid4().hex[:6]
    return api("POST", "/api/v2/external-systems", expect=201, json={"code": code, "name": "Owner WMS", "system_type": "lingxing",
                                                                    "settings": settings})


def import_csv(system_id, text, expect=200, **kw):
    return api("POST", "/api/v2/work-orders/import", expect=expect,
               json={"system_id": system_id, "file_name": "orders.csv", "csv_text": text, **kw})


def orders(system_id, **q):
    return api("GET", "/api/v2/work-orders", params={"system_id": system_id, **q})


def by_doc(system_id, doc_no, version="1"):
    return next(o for o in orders(system_id) if o["external_doc_no"] == doc_no and o["external_version"] == version)


def mapping(**body):
    base = {"delivery_model": "werkvertrag", "work_package_code": "WP-" + uuid.uuid4().hex[:4]}
    return api("POST", "/api/v2/work-order-mappings", expect=201, json={**base, **body})


def test_import_twice_creates_nothing_new_and_lines_group_by_doc():
    s = new_system()
    text = ("doc_no,version,doc_type,owner_code,task_type,due_at,sku,qty,收件人姓名\n"
            f"R-100,1,return,OWN-X,退货鉴定,{FUTURE},SKU-1,2,Max Mustermann\n"
            f"R-100,1,,,,,SKU-2,1,Max Mustermann\n"
            f"R-101,1,return,OWN-X,return_inspection,{FUTURE},SKU-3,5,Erika Muster\n")
    first = import_csv(s["id"], text)
    assert first["counts"]["created"] == 2 and first["orders"] == 2 and first["rejected_rows"] == 0
    assert "收件人姓名" in first["ignored_columns"]  # end-customer data is dropped, never stored
    second = import_csv(s["id"], text)
    assert second["counts"]["created"] == 0 and second["counts"]["duplicate"] == 2
    with main.SessionLocal() as db:
        ids = db.scalars(select(WorkOrder.id).where(WorkOrder.external_system_id == s["id"])).all()
        assert len(ids) == 2
        assert db.scalar(select(func.count(WorkOrderLine.id)).where(WorkOrderLine.work_order_id.in_(ids))) == 3
        assert db.scalar(select(func.count(ExternalIdMap.id)).where(ExternalIdMap.system_id == s["id"])) == 2
    r100 = api("GET", f"/api/v2/work-orders/{by_doc(s['id'], 'R-100')['id']}")
    assert r100["line_count"] == 2 and r100["total_qty"] == 3 and r100["task_type"] == "return_inspection"
    assert "Max" not in str(r100)


def test_unmapped_goes_to_pending_pool_with_one_exception_then_mapping_clears_it():
    s = new_system()
    import_csv(s["id"], "doc_no,doc_type,owner_code,task_type\nU-1,repair,OWN-U,repair\nU-2,repair,OWN-U,repair\n")
    pending = orders(s["id"], status="pending_mapping")
    assert {o["external_doc_no"] for o in pending} == {"U-1", "U-2"} and all(o["work_package_code"] is None for o in pending)
    group = next(g for g in api("GET", "/api/v2/work-orders/pending-mapping") if g["external_system_id"] == s["id"])
    assert group["count"] == 2 and group["task_type"] == "repair"
    exc = [e for e in api("GET", "/api/v2/exceptions", params={"category": "work_order_unmapped"}) if "OWN-U" in e["message"]]
    assert len(exc) == 1 and exc[0]["label"] == "工单待映射（无工作包）" and "2 张" in exc[0]["message"]
    r = client.post(f"/api/v2/work-orders/{pending[0]['id']}/accept", headers=H["admin"])
    assert r.status_code == 409 and "工作包" in r.json()["detail"]
    m = mapping(external_system_id=s["id"], external_doc_type="repair", task_type="repair", owner_code="OWN-U",
                work_package_code="WP-REPAIR", operation_code="REP_LABOR", delivery_model="dienstvertrag")
    assert m["remapped"] == 2
    mapped = orders(s["id"])
    assert all(o["status"] == "received" and o["work_package_code"] == "WP-REPAIR" and o["operation_code"] == "REP_LABOR"
               and o["delivery_model"] == "dienstvertrag" for o in mapped)
    with main.SessionLocal() as db:
        row = db.get(WmsException, exc[0]["id"])
        assert row.status == "resolved"


def test_mapped_accept_release_creates_work_task_and_follows_its_status():
    s = new_system()
    mapping(external_system_id=s["id"], external_doc_type="repair", task_type="repair", work_package_code="WP-R2",
            operation_code="REP_LABOR", delivery_model="werkvertrag")
    import_csv(s["id"], f"doc_no,doc_type,owner_code,task_type,priority,due_at,sku,serial_no,qty\nT-1,repair,OWN-T,repair,加急,{FUTURE},PHONE-1,IMEI123,1\n")
    wo = by_doc(s["id"], "T-1")
    assert wo["status"] == "received" and wo["priority"] == "rush" and wo["can"]["accept"]
    r = client.post(f"/api/v2/work-orders/{wo['id']}/release", headers=H["admin"])
    assert r.status_code == 409  # accept first
    assert client.post(f"/api/v2/work-orders/{wo['id']}/accept", headers=H["worker"]).status_code == 403
    accepted = api("POST", f"/api/v2/work-orders/{wo['id']}/accept")
    assert accepted["status"] == "accepted" and accepted["accepted_at"] and accepted["work_day"] == FUTURE
    released = api("POST", f"/api/v2/work-orders/{wo['id']}/release", json={"target": "auto"})
    assert released["status"] == "released" and released["internal_type"] == "task" and released["work_task_id"]
    with main.SessionLocal() as db:
        task = db.get(main.WorkTask, released["work_task_id"])
        payload = main.json.loads(task.payload)
        assert task.assigned_employee_no == "" and task.priority == 20 and task.status == "released"
        assert payload["work_package_code"] == "WP-R2" and payload["operation_code"] == "REP_LABOR"
        assert payload["delivery_model"] == "werkvertrag" and payload["total_qty"] == 1
        assert "IMEI123" not in task.payload and "PHONE-1" not in task.payload  # item data stays on the work order
    for status in ("accepted", "in_progress", "completed"):
        api("POST", f"/api/v1/tasks/{released['work_task_id']}/transition", who="worker", json={"status": status})
    done = api("GET", f"/api/v2/work-orders/{wo['id']}")
    assert done["status"] == "done" and done["completed_at"]
    assert [e["event"] for e in done["events"]][:4] == ["received", "accepted", "released", "status"]


def test_release_return_creates_return_order_for_a_known_owner():
    s = new_system()
    mapping(external_system_id=s["id"], external_doc_type="return", task_type="return_inspection", owner_code="OWN-A",
            work_package_code="WP-RET", operation_code="RET_GRADE")
    import_csv(s["id"], f"doc_no,doc_type,owner_code,due_at,sku,qty\nRMA-77,return,OWN-A,{FUTURE},WO-SKU-1,3\n")
    wo = by_doc(s["id"], "RMA-77")
    assert wo["task_type"] == "return_inspection"  # derived from the document type
    api("POST", f"/api/v2/work-orders/{wo['id']}/accept")
    released = api("POST", f"/api/v2/work-orders/{wo['id']}/release")
    assert released["internal_type"] == "return" and released["internal_no"] == "RMA-77" and released["return_order_id"]
    with main.SessionLocal() as db:
        ret = db.get(ReturnOrder, released["return_order_id"])
        assert ret.client_code == "OWN-A" and ret.status == "expected"
    unknown = new_system()
    mapping(external_system_id=unknown["id"], external_doc_type="return", task_type="return_inspection", work_package_code="WP-RET2")
    import_csv(unknown["id"], f"doc_no,doc_type,owner_code,due_at,sku,qty\nRMA-78,return,NOT-A-CLIENT,{FUTURE},X,1\n")
    other = by_doc(unknown["id"], "RMA-78")
    api("POST", f"/api/v2/work-orders/{other['id']}/accept")
    assert api("POST", f"/api/v2/work-orders/{other['id']}/release")["internal_type"] == "task"  # 模式 B: no master data here
    failed = client.post(f"/api/v2/work-orders/{wo['id']}/release", headers=H["admin"])
    assert failed.status_code == 409


def test_reject_with_reason_code_and_rules():
    s = new_system()
    mapping(external_system_id=s["id"], external_doc_type="vas", task_type="relabel", work_package_code="WP-VAS")
    import_csv(s["id"], f"doc_no,doc_type,owner_code,task_type,due_at\nV-1,vas,OWN-V,relabel,{FUTURE}\nV-2,vas,OWN-V,relabel,{FUTURE}\n")
    v1, v2 = by_doc(s["id"], "V-1"), by_doc(s["id"], "V-2")
    r = client.post(f"/api/v2/work-orders/{v1['id']}/reject", headers=H["admin"], json={"reason_code": "other"})
    assert r.status_code == 422
    assert client.post(f"/api/v2/work-orders/{v1['id']}/reject", headers=H["admin"], json={"reason_code": "nope"}).status_code == 422
    rejected = api("POST", f"/api/v2/work-orders/{v1['id']}/reject", json={"reason_code": "capacity", "note": "本周满了"})
    assert rejected["status"] == "rejected" and rejected["reject_reason_code"] == "capacity" and rejected["reject_reason_label"]
    assert client.post(f"/api/v2/work-orders/{v1['id']}/accept", headers=H["admin"]).status_code == 409
    api("POST", f"/api/v2/work-orders/{v2['id']}/accept")
    api("POST", f"/api/v2/work-orders/{v2['id']}/release", json={"target": "task"})
    assert client.post(f"/api/v2/work-orders/{v2['id']}/reject", headers=H["admin"], json={"reason_code": "capacity"}).status_code == 409


def test_daily_capacity_scope_and_avv_checks_on_accept():
    s = new_system()
    api("PUT", f"/api/v2/external-systems/{s['id']}", json={"code": s["code"], "name": s["name"], "owner_scope": "OWN-C, OWN-D",
                                                           "settings": {"avv_signed": False}})
    mapping(external_system_id=s["id"], external_doc_type="count", task_type="count", work_package_code="WP-CAP", daily_capacity=1)
    import_csv(s["id"], "doc_no,doc_type,owner_code,due_at,contains_personal_data\n"
                        f"C-1,count,OWN-C,{FUTURE},否\nC-2,count,OWN-C,{FUTURE},否\nC-3,count,OWN-Z,{FUTURE},否\nC-4,count,OWN-D,{FUTURE},是\n")
    batch = api("POST", "/api/v2/work-orders/accept-batch", json={"ids": [by_doc(s["id"], n)["id"] for n in ("C-1", "C-2", "C-3", "C-4")]})
    assert batch["accepted"] == 1
    errors = {r["doc_no"] if r["ok"] else by_id(s, r["id"]): r.get("error", "") for r in batch["results"]}
    assert "产能" in errors["C-2"] and "capacity" in errors["C-2"]
    assert "合同范围" in errors["C-3"] and "out_of_scope" in errors["C-3"]
    assert "AVV" in errors["C-4"]
    assert by_doc(s["id"], "C-2")["status"] == "received"


def by_id(system, wo_id):
    return next(o["external_doc_no"] for o in orders(system["id"]) if o["id"] == wo_id)


def test_new_version_supersedes_open_order_and_old_version_is_stale():
    s = new_system()
    import_csv(s["id"], "doc_no,version,doc_type,owner_code,task_type\nN-1,1,asn,OWN-N,receive\n")
    out = import_csv(s["id"], "doc_no,version,doc_type,owner_code,task_type\nN-1,2,asn,OWN-N,receive\n")
    assert out["counts"]["created"] == 1
    assert by_doc(s["id"], "N-1", "1")["status"] == "cancelled" and "取代" in by_doc(s["id"], "N-1", "1")["cancel_reason"]
    assert by_doc(s["id"], "N-1", "2")["status"] == "pending_mapping"
    stale = import_csv(s["id"], "doc_no,version,doc_type,owner_code,task_type\nN-1,1.5,asn,OWN-N,receive\n")
    assert stale["counts"]["stale"] == 1 and stale["counts"]["created"] == 0


def test_cancel_released_task_not_started_and_live_one_raises_exception():
    s = new_system()
    mapping(external_system_id=s["id"], external_doc_type="pick", task_type="pick", work_package_code="WP-PICK")
    import_csv(s["id"], f"doc_no,doc_type,owner_code,due_at\nK-1,pick,OWN-K,{FUTURE}\nK-2,pick,OWN-K,{FUTURE}\n")
    k1, k2 = by_doc(s["id"], "K-1"), by_doc(s["id"], "K-2")
    for wo in (k1, k2):
        api("POST", f"/api/v2/work-orders/{wo['id']}/accept")
        api("POST", f"/api/v2/work-orders/{wo['id']}/release")
    assert client.post(f"/api/v2/work-orders/{k1['id']}/cancel", headers=H["admin"], json={"reason": ""}).status_code == 422
    c1 = api("POST", f"/api/v2/work-orders/{k1['id']}/cancel", json={"reason": "仓库方撤单"})
    assert c1["status"] == "cancelled"
    with main.SessionLocal() as db:
        assert db.get(main.WorkTask, c1["work_task_id"]).status == "cancelled"
    task2 = by_doc(s["id"], "K-2")["work_task_id"]
    for status in ("accepted", "in_progress"):
        api("POST", f"/api/v1/tasks/{task2}/transition", who="worker", json={"status": status})
    c2 = api("POST", f"/api/v2/work-orders/{k2['id']}/cancel", json={"reason": "仓库方撤单"})
    assert c2["status"] == "cancelled"
    assert any(e["category"] == "work_order_cancelled_live" and "K-2" in e["message"] for e in api("GET", "/api/v2/exceptions"))
    assert client.post(f"/api/v2/work-orders/{k2['id']}/cancel", headers=H["admin"], json={"reason": "again"}).status_code == 409


def test_assignee_ignored_on_werkvertrag_kept_on_aueg_in_the_file_channel():
    s = new_system()
    mapping(external_system_id=s["id"], external_doc_type="wv", task_type="pick", work_package_code="WP-WV", delivery_model="werkvertrag")
    mapping(external_system_id=s["id"], external_doc_type="au", task_type="pick", work_package_code="WP-AU", delivery_model="aueg")
    import_csv(s["id"], f"doc_no,doc_type,owner_code,task_type,due_at,assigned_employee_no\nA-WV,wv,OWN-P,pick,{FUTURE},W-1\nA-AU,au,OWN-P,pick,{FUTURE},W-1\n")
    wv, au = by_doc(s["id"], "A-WV"), by_doc(s["id"], "A-AU")
    assert wv["requested_employee_no"] == "" and au["requested_employee_no"] == "W-1"
    with main.SessionLocal() as db:
        ev = db.scalars(select(WorkOrderEvent).where(WorkOrderEvent.work_order_id == wv["id"], WorkOrderEvent.event == "assignee_ignored")).all()
        assert len(ev) == 1 and "W-1" in ev[0].detail and "承揽" in ev[0].detail
    for wo in (wv, au):
        api("POST", f"/api/v2/work-orders/{wo['id']}/accept")
        api("POST", f"/api/v2/work-orders/{wo['id']}/release")
    with main.SessionLocal() as db:
        assert db.get(main.WorkTask, by_doc(s["id"], "A-WV")["work_task_id"]).assigned_employee_no == ""
        assert db.get(main.WorkTask, by_doc(s["id"], "A-AU")["work_task_id"]).assigned_employee_no == "W-1"
    # the work-order template offers the named-worker column only for aueg packages
    assert "assigned_employee_no" not in api("GET", "/api/v2/work-orders/template.csv", params={"system_id": s["id"]})
    assert "assigned_employee_no" in api("GET", "/api/v2/work-orders/template.csv", params={"system_id": s["id"], "aueg": True})


def test_bulk_import_ignores_assignee_on_werkvertrag_and_keeps_it_on_aueg():
    mapping(external_doc_type="putaway", task_type="putaway", owner_code="BULK-WV", work_package_code="WP-BWV", delivery_model="werkvertrag")
    mapping(external_doc_type="putaway", task_type="putaway", owner_code="BULK-AU", work_package_code="WP-BAU", delivery_model="aueg")
    template = api("GET", "/api/v1/bulk/templates/putaway.csv")
    assert "assigned_employee_no" not in template and "target_location" in template
    assert "assigned_employee_no" in api("GET", "/api/v1/bulk/templates/putaway.csv", params={"aueg": True})
    tag = uuid.uuid4().hex[:6]
    csv_text = ("work_ref,client_code,priority,due_at,assigned_employee_no,notes,sku,lot_code,quantity,source_location,target_location\n"
                f"BWV-{tag},BULK-WV,20,,W-1,,SKU-A,,1,RCV-01,PICK-A01\n"
                f"BAU-{tag},BULK-AU,20,,W-1,,SKU-A,,1,RCV-01,PICK-A01\n"
                f"BNO-{tag},BULK-NONE,20,,NOT-A-WORKER,,SKU-A,,1,RCV-01,PICK-A01\n")
    preview = api("POST", "/api/v1/bulk/imports/preview", json={"module_code": "putaway", "csv_text": csv_text})
    assert preview["valid_rows"] == 3, preview["row_results"]  # an ignored (unknown) worker does not reject the row
    assert "ignored" in preview["row_results"][0]["message"] and preview["row_results"][1]["message"] == ""
    api("POST", f"/api/v1/bulk/imports/{preview['id']}/commit", json={"confirm": True})
    tasks = {t["external_ref"]: t for t in api("GET", "/api/v1/tasks")}
    assert tasks[f"BWV-{tag}"]["assigned_employee_no"] == "" and tasks[f"BWV-{tag}"]["payload"]["assignee_ignored"] is True
    assert tasks[f"BWV-{tag}"]["payload"]["work_package_code"] == "WP-BWV"
    assert tasks[f"BAU-{tag}"]["assigned_employee_no"] == "W-1" and tasks[f"BAU-{tag}"]["payload"]["delivery_model"] == "aueg"
    assert tasks[f"BNO-{tag}"]["assigned_employee_no"] == ""
    with main.SessionLocal() as db:
        logged = set(db.scalars(select(WorkOrderEvent.ref_no).where(WorkOrderEvent.event == "assignee_ignored",
                                                                     WorkOrderEvent.work_order_id.is_(None))).all())
        assert {f"BWV-{tag}", f"BNO-{tag}"} <= logged and f"BAU-{tag}" not in logged
    # worker2 cannot see the aueg task named for W-1; the ignored one stays open to every worker
    seen = {t["external_ref"] for t in api("GET", "/api/v1/tasks", who="worker2")}
    assert f"BWV-{tag}" in seen and f"BAU-{tag}" not in seen


def test_rejected_rows_come_back_as_error_csv_and_dry_run_writes_nothing():
    s = new_system()
    text = ("单号,单据类型,货主,作业类型,数量,截止时间\n"
            "E-1,asn,OWN-E,收货,abc,2026-13-40\n"
            "E-2,asn,,收货,1,\n"
            "E-3,asn,OWN-E,飞行,1,\n"
            "E-4,asn,OWN-E,收货,4,03.11.2030 14:00\n")
    dry = import_csv(s["id"], text, dry_run=True)
    assert dry["counts"]["would_create"] == 1 and dry["rejected_rows"] == 3
    assert orders(s["id"]) == []
    out = import_csv(s["id"], text)
    assert out["counts"]["created"] == 1 and out["rejected_rows"] == 3 and out["errors_csv_url"]
    errors = api("GET", out["errors_csv_url"])
    assert "import_result" in errors and "单号" in errors and "E-1" in errors and "E-4" not in errors
    assert "数量" in errors and "作业类型「飞行」" in errors and "货主代码必填" in errors
    e4 = by_doc(s["id"], "E-4")
    assert e4["due_at"].startswith("2030-11-03T13:00")  # 14:00 Berlin (CET) = 13:00 UTC


def _xlsx(rows: list[list]) -> bytes:
    """Minimal workbook: shared strings, inline strings, numbers and one date-formatted cell."""
    def col(i):
        return chr(65 + i)
    shared, sheet_rows = [], []
    for r, row in enumerate(rows, start=1):
        if row is None:  # an empty row Excel leaves out of the file
            continue
        cells = []
        for c, value in enumerate(row):
            ref = f"{col(c)}{r}"
            if isinstance(value, tuple):  # ("date", serial)
                cells.append(f'<c r="{ref}" s="1"><v>{value[1]}</v></c>')
            elif isinstance(value, (int, float)):
                cells.append(f'<c r="{ref}"><v>{value}</v></c>')
            elif r == 1:
                shared.append(value)
                cells.append(f'<c r="{ref}" t="s"><v>{len(shared) - 1}</v></c>')
            else:
                cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{value}</t></is></c>')
        sheet_rows.append(f'<row r="{r}">{"".join(cells)}</row>')
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/workbook.xml", f'<workbook {ns} xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                                      '<sheets><sheet name="S" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                                                 '<Relationship Id="rId1" Type="worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
        z.writestr("xl/sharedStrings.xml", f'<sst {ns}>' + "".join(f"<si><t>{s}</t></si>" for s in shared) + "</sst>")
        z.writestr("xl/styles.xml", f'<styleSheet {ns}><cellXfs count="2"><xf numFmtId="0"/><xf numFmtId="14"/></cellXfs></styleSheet>')
        z.writestr("xl/worksheets/sheet1.xml", f'<worksheet {ns}><sheetData>{"".join(sheet_rows)}</sheetData></worksheet>')
    return buf.getvalue()


def test_xlsx_upload_with_custom_column_template():
    s = new_system(columns={"doc_no": "Auftragsnummer", "owner_code": "Mandant", "qty": "Menge"}, default_doc_type="asn")
    data = _xlsx([["Auftragsnummer", "Mandant", "作业类型", "Menge", "截止时间"],
                  ["X-1", "OWN-XL", "收货", 12, ("date", 47500)],
                  ["X-1", "", "", 3.0, ""]])
    out = api("POST", "/api/v2/work-orders/import", json={"system_id": s["id"], "file_name": "orders.xlsx",
                                                         "file_base64": base64.b64encode(data).decode()})
    assert out["counts"]["created"] == 1 and out["rejected_rows"] == 0, out
    wo = api("GET", f"/api/v2/work-orders/{by_doc(s['id'], 'X-1')['id']}")
    assert wo["owner_code"] == "OWN-XL" and wo["external_doc_type"] == "asn" and wo["task_type"] == "receive"
    assert wo["total_qty"] == 15 and wo["line_count"] == 2
    assert wo["due_at"].startswith("2030-01-17")  # Excel serial 47500 = 2030-01-17, a deadline date → 23:59 local
    bad = client.post("/api/v2/work-orders/import", headers=H["admin"], json={"system_id": s["id"], "file_name": "x.xlsx",
                                                                             "file_base64": base64.b64encode(b"PK\x03\x04broken").decode()})
    assert bad.status_code == 422


def test_system_defaults_apply_per_order_not_per_row():
    s = new_system(default_doc_type="asn", default_owner_code="OWN-DEF")
    out = import_csv(s["id"], "doc_no,doc_type,owner_code,sku,qty\nD-1,return,OWN-R,S1,1\nD-1,,,S2,2\nD-2,,,S3,1\n")
    assert out["counts"]["created"] == 2 and out["rejected_rows"] == 0, out["rows"]
    d1, d2 = by_doc(s["id"], "D-1"), by_doc(s["id"], "D-2")
    assert (d1["external_doc_type"], d1["owner_code"], d1["task_type"], d1["line_count"]) == ("return", "OWN-R", "return_inspection", 2)
    assert (d2["external_doc_type"], d2["owner_code"], d2["task_type"]) == ("asn", "OWN-DEF", "receive")
    conflict = import_csv(s["id"], "doc_no,owner_code,sku,qty\nD-3,OWN-1,S1,1\nD-3,OWN-2,S2,1\n")
    assert conflict["counts"]["rejected"] == 1 and "不一致" in conflict["rows"][0]["message"]


def test_settings_never_hold_secrets_and_hr_snapshot_rows_are_read_only_here():
    r = client.post("/api/v2/external-systems", headers=H["admin"], json={"code": "LX-SECRET", "settings": {"app_secret": "x"}})
    assert r.status_code == 422 and "密钥" in r.json()["detail"]
    s = new_system()
    import_csv(s["id"], "doc_no,doc_type,owner_code,task_type\nH-1,return,OWN-H,return_inspection\n")
    with main.SessionLocal() as db:
        result = WO.apply_hr_mapping_snapshot(db, STATE["tenant_id"], [
            {"external_system_code": s["code"], "external_doc_type": "return", "owner_code": "OWN-H", "task_type": "return_inspection",
             "work_package_code": "WP-HR", "operation_code": "RET_GRADE", "delivery_model": "werkvertrag",
             "sop_revision": {"id": "rev-1", "sop_code": "SOP-RET", "version": 3, "hash": "abc"}},
            {"external_system_code": "NO-SUCH", "work_package_code": "X", "delivery_model": "aueg"}], "v7")
        db.commit()
        assert result["upserted"] == 1 and result["skipped"][0]["reason"] == "unknown external_system_code" and result["remapped"] >= 1
        hr_row = db.scalar(select(WorkOrderMapping).where(WorkOrderMapping.source == "hr_snapshot", WorkOrderMapping.work_package_code == "WP-HR"))
        hr_id = hr_row.id
    wo = by_doc(s["id"], "H-1")
    assert wo["work_package_code"] == "WP-HR" and wo["status"] == "received"
    assert client.delete(f"/api/v2/work-order-mappings/{hr_id}", headers=H["admin"]).status_code == 409
    api("POST", f"/api/v2/work-orders/{wo['id']}/accept")
    released = api("POST", f"/api/v2/work-orders/{wo['id']}/release")
    assert released["sop_revision"]["sop_code"] == "SOP-RET"  # frozen at release
    with main.SessionLocal() as db:  # a new HR table without the row deactivates it; the released order keeps its revision
        WO.apply_hr_mapping_snapshot(db, STATE["tenant_id"], [], "v8")
        db.commit()
        assert db.get(WorkOrderMapping, hr_id).active is False
    assert api("GET", f"/api/v2/work-orders/{wo['id']}")["sop_revision"]["hash"] == "abc"


def test_summary_meta_and_worker_read_only():
    summary = api("GET", "/api/v2/work-orders/summary")
    assert set(summary["counts"]) == set(WO.STATUSES) and summary["systems"] >= 1
    meta = api("GET", "/api/v2/work-orders/meta", who="worker")
    assert meta["delivery_models"]["aueg"].startswith("派遣") and any(c["aueg_only"] for c in meta["columns"])
    assert client.post("/api/v2/work-orders/import", headers=H["worker"], json={"system_id": "x", "csv_text": "a"}).status_code == 403
    assert client.post("/api/v2/work-order-mappings", headers=H["worker"], json={}).status_code in (403, 422)


# ── regression tests of the checker findings ──────────────────────────────────

def test_import_job_keeps_only_recognised_columns_of_rejected_rows():
    """End-customer columns are dropped, never stored: not for accepted rows, not for rejected rows, not in a dry run.
    The error CSV still has the recognised headers + import_result and re-imports cleanly."""
    s = new_system()
    text = ("单号,单据类型,货主,作业类型,数量,要求,收件人,收件地址\n"
            "PD-1,asn,OWN-PD,收货,2,,Erika Muster,Ring 2\n"
            "PD-2,asn,OWN-PD,收货,abc,=1+2,Max Mustermann,Hauptstr. 1\n")
    out = import_csv(s["id"], text)
    dry = import_csv(s["id"], text.replace("PD-", "PQ-"), dry_run=True)
    assert out["counts"]["created"] == 1 and out["rejected_rows"] == 1 and dry["rejected_rows"] == 1
    with main.SessionLocal() as db:
        for job_id, prefix in ((out["job_id"], "PD"), (dry["job_id"], "PQ")):
            job = db.get(main.BulkImportJob, job_id)
            stored = (job.row_results_json or "") + (job.valid_payload_json or "")
            for needle in ("Erika", "Max Mustermann", "Ring 2", "Hauptstr", "收件"):
                assert needle not in stored, (needle, stored)
            rows = json.loads(job.row_results_json)
            assert all("source" not in r for r in rows if r["result"] != "rejected")
            assert [r["source"] for r in rows if r["result"] == "rejected"] == [
                {"单号": f"{prefix}-2", "单据类型": "asn", "货主": "OWN-PD", "作业类型": "收货", "数量": "abc", "要求": "=1+2"}]
            assert json.loads(job.valid_payload_json)["headers"] == ["单号", "单据类型", "货主", "作业类型", "数量", "要求"]
    errors = api("GET", out["errors_csv_url"]).lstrip("﻿")
    assert errors.splitlines()[0] == "单号,单据类型,货主,作业类型,数量,要求,import_result"
    assert "PD-2" in errors and "PD-1" not in errors and ",'=1+2," in errors  # a formula cell is neutralised
    back = import_csv(s["id"], errors.replace(",abc,", ",3,"))
    assert back["counts"]["created"] == 1 and back["rejected_rows"] == 0 and back["ignored_columns"] == ["import_result"]
    assert by_doc(s["id"], "PD-2")["total_qty"] == 3 and by_doc(s["id"], "PD-2")["result_spec"] == "=1+2"
    # the old bulk import takes its fixed module columns only: a file with an extra column is refused whole, nothing stored
    legacy = client.post("/api/v1/bulk/imports/preview", headers=H["admin"], json={"module_code": "putaway", "csv_text":
        "work_ref,client_code,sku,quantity,source_location,target_location,收件人\nLG-1,OWN-PD,SKU-A,1,RCV,PICK,Max Mustermann\n"})
    assert legacy.status_code == 422 and "收件人" in legacy.json()["detail"]


def _return_order(system_id, doc_no, version="1"):
    import_csv(system_id, f"doc_no,version,doc_type,owner_code,due_at,sku,qty\n{doc_no},{version},return,OWN-A,{FUTURE},WO-SKU-1,1\n")
    wo = by_doc(system_id, doc_no, version)
    api("POST", f"/api/v2/work-orders/{wo['id']}/accept")
    return wo


def test_release_of_a_later_return_version_takes_the_rma_number_and_conflicts_are_409(monkeypatch):
    s = new_system()
    mapping(external_system_id=s["id"], external_doc_type="return", task_type="return_inspection", owner_code="OWN-A",
            work_package_code="WP-RV")
    tag = uuid.uuid4().hex[:6].upper()
    v1 = _return_order(s["id"], f"RMA-V{tag}")
    r1 = api("POST", f"/api/v2/work-orders/{v1['id']}/release")
    assert r1["internal_type"] == "return" and r1["internal_no"] == f"RMA-V{tag}"
    api("POST", f"/api/v2/work-orders/{v1['id']}/cancel", json={"reason": "仓库方改单"})
    v2 = _return_order(s["id"], f"RMA-V{tag}", "2")
    r2 = client.post(f"/api/v2/work-orders/{v2['id']}/release", headers=H["admin"])
    assert r2.status_code == 200, r2.text
    assert r2.json()["internal_type"] == "return" and r2.json()["internal_no"] == f"RMA-V{tag}"
    with main.SessionLocal() as db:  # the cancelled version's return order (parcel not arrived) gave the number up
        old = db.get(ReturnOrder, r1["return_order_id"])
        assert old.rma_no == f"RMA-V{tag}-V1" and old.status == "expected"
    old_wo = api("GET", f"/api/v2/work-orders/{v1['id']}")
    assert old_wo["internal_no"] == f"RMA-V{tag}-V1" and any(e["event"] == "return_renamed" for e in old_wo["events"])
    scan = api("POST", "/api/v2/returns/receive", json={"code": f"RMA-V{tag}"})  # the parcel's RMA finds the live version
    assert scan["matched"] and scan["return"]["id"] == r2.json()["return_order_id"]
    # an earlier version that is still running keeps the number: cancel it first
    live = _return_order(s["id"], f"RMA-L{tag}")
    api("POST", f"/api/v2/work-orders/{live['id']}/release")
    live2 = _return_order(s["id"], f"RMA-L{tag}", "2")
    r = client.post(f"/api/v2/work-orders/{live2['id']}/release", headers=H["admin"])
    assert r.status_code == 409 and "先取消旧版本" in r.json()["detail"]
    # a return entered by hand with the same number: 409 with the reason, the order stays accepted, a task release works
    api("POST", "/api/v2/returns", expect=201, json={"rma_no": f"RMA-H{tag}", "client_code": "OWN-A",
                                                     "lines": [{"sku": "WO-SKU-1", "expected_qty": 1}]})
    hand = _return_order(s["id"], f"RMA-H{tag}")
    r = client.post(f"/api/v2/work-orders/{hand['id']}/release", headers=H["admin"])
    assert r.status_code == 409 and "已被另一张退货单占用" in r.json()["detail"] and "作为作业任务放行" in r.json()["detail"]
    assert by_doc(s["id"], f"RMA-H{tag}")["status"] == "accepted"
    assert api("POST", f"/api/v2/work-orders/{hand['id']}/release", json={"target": "task"})["internal_type"] == "task"
    # the number taken between the check and the insert: the unique key → 409, not 500
    race = _return_order(s["id"], f"RMA-R{tag}")
    monkeypatch.setattr(WO, "return_rma_no", lambda db, user, wo: f"RMA-H{tag}")
    r = TestClient(main.app, raise_server_exceptions=False).post(f"/api/v2/work-orders/{race['id']}/release", headers=H["admin"])
    assert r.status_code == 409 and "刚被另一张单据占用" in r.json()["detail"], r.text
    assert by_doc(s["id"], f"RMA-R{tag}")["status"] == "accepted"


def _other_tenant(slug: str) -> tuple[str, dict]:
    with main.SessionLocal() as db:
        t = main.Tenant(slug=slug, name=slug)
        db.add(t)
        db.flush()
        db.add(main.User(tenant_id=t.id, username="admin", display_name="admin", role="admin", employee_no="",
                         password_hash=main.pwd.hash("Password-123456!")))
        db.commit()
        tid = t.id
    r = client.post("/api/v1/auth/login", json={"tenant_slug": slug, "username": "admin", "password": "Password-123456!"})
    return tid, {"Authorization": "Bearer " + r.json()["access_token"]}


def test_local_mapping_cannot_contradict_the_delivery_model_hr_gives_the_package():
    tid, hh = _other_tenant("wo-hrmodel-" + uuid.uuid4().hex[:6])  # own tenant: a stored snapshot switches its gate on
    with main.SessionLocal() as db:
        HS.store_snapshot(db, db.get(main.Tenant, tid), {"version": "hr-model-1", "work_packages": [
            {"package_no": "WP-HRW", "delivery_model": "werkvertrag"}, {"package_no": "WP-HRA", "delivery_model": "aueg"}],
            "mappings": [{"work_package_code": "WP-HRD", "delivery_model": "dienstvertrag", "external_doc_type": "vas",
                          "task_type": "relabel"}], "qualifications": {}, "dispatch": []})
        db.commit()

    def save(code, model, mapping_id=None):
        body = {"external_doc_type": "pick", "task_type": "pick", "work_package_code": code, "delivery_model": model}
        if mapping_id:
            return client.put(f"/api/v2/work-order-mappings/{mapping_id}", headers=hh, json=body)
        return client.post("/api/v2/work-order-mappings", headers=hh, json=body)

    r = save("WP-HRW", "aueg")
    assert r.status_code == 409, r.text
    assert "WP-HRW" in r.json()["detail"] and "承揽" in r.json()["detail"] and "本地映射不能改成派遣" in r.json()["detail"]
    ok = save("WP-HRW", "werkvertrag")
    assert ok.status_code == 201
    r = save("WP-HRW", "dienstvertrag", ok.json()["id"])
    assert r.status_code == 409 and "服务合同" in r.json()["detail"]
    assert save("WP-HRA", "werkvertrag").status_code == 409  # a leased (aueg) package never becomes Werkvertrag here
    assert save("WP-HRA", "aueg").status_code == 201
    r = save("WP-HRD", "aueg")  # known to HR only from its mapping table
    assert r.status_code == 409 and "服务合同" in r.json()["detail"]
    assert save("WP-NEW", "aueg").status_code == 201  # HR does not know the package: the local model is used


def test_release_freezes_the_sop_revision_into_the_task_payload():
    s = new_system()
    m = mapping(external_system_id=s["id"], external_doc_type="count", task_type="count", work_package_code="WP-SOP")
    revision = {"id": "rev-9", "sop_code": "SOP-COUNT", "version": 4, "hash": "cd" * 8}
    with main.SessionLocal() as db:
        db.get(WorkOrderMapping, m["id"]).sop_revision_json = json.dumps(revision)
        db.commit()
    import_csv(s["id"], f"doc_no,doc_type,owner_code,due_at\nSOP-1,count,OWN-S,{FUTURE}\n")
    wo = by_doc(s["id"], "SOP-1")
    api("POST", f"/api/v2/work-orders/{wo['id']}/accept")
    released = api("POST", f"/api/v2/work-orders/{wo['id']}/release")
    assert released["internal_type"] == "task" and released["sop_revision"] == revision
    with main.SessionLocal() as db:
        assert json.loads(db.get(main.WorkTask, released["work_task_id"]).payload)["sop_revision"] == revision


def test_system_code_cannot_change_once_work_orders_exist():
    s = new_system()
    renamed = api("PUT", f"/api/v2/external-systems/{s['id']}", json={"code": s["code"] + "-B", "name": "x"})
    assert renamed["code"] == s["code"] + "-B"  # no work orders yet: free to fix a typo
    import_csv(s["id"], "doc_no,doc_type,owner_code,task_type\nSC-1,asn,OWN-SC,receive\n")
    r = client.put(f"/api/v2/external-systems/{s['id']}", headers=H["admin"], json={"code": s["code"] + "-C", "name": "x"})
    assert r.status_code == 409 and "系统代码已有工单，不能改" in r.json()["detail"]
    same = api("PUT", f"/api/v2/external-systems/{s['id']}", json={"code": s["code"] + "-B", "name": "renamed only"})
    assert same["code"] == s["code"] + "-B" and same["name"] == "renamed only"


def test_two_imports_of_the_same_document_at_once_give_duplicate_not_500(monkeypatch):
    s = new_system()
    with main.SessionLocal() as db:  # the other import committed RACE-1 between our duplicate check and our insert
        db.add(WorkOrder(tenant_id=STATE["tenant_id"], external_system_id=s["id"], external_doc_type="asn", external_doc_no="RACE-1",
                         external_version="1", owner_code="OWN-RC", task_type="receive", status="pending_mapping"))
        db.commit()
    real, calls = WO._same_doc, []

    def blind_once(*a, **kw):
        calls.append(1)
        return [] if len(calls) == 1 else real(*a, **kw)

    monkeypatch.setattr(WO, "_same_doc", blind_once)
    out = import_csv(s["id"], "doc_no,doc_type,owner_code,task_type\nRACE-1,asn,OWN-RC,receive\nRACE-2,asn,OWN-RC,receive\n")
    assert out["counts"]["duplicate"] == 1 and out["counts"]["created"] == 1, out["counts"]
    with main.SessionLocal() as db:
        assert db.scalar(select(func.count(WorkOrder.id)).where(WorkOrder.external_system_id == s["id"])) == 2
    # a clash that only shows at the final commit: 409 with a plain reason, nothing half-written
    monkeypatch.setattr(WO, "_same_doc", real)
    gaps = WO.sync_mapping_gaps

    def clash(db, tenant_id, found):
        gaps(db, tenant_id, found)
        db.add(ExternalIdMap(tenant_id=tenant_id, system_id=s["id"], object_type="work_order", external_id="RACE-2@1", internal_id="x"))

    monkeypatch.setattr(WO, "sync_mapping_gaps", clash)
    r = TestClient(main.app, raise_server_exceptions=False).post("/api/v2/work-orders/import", headers=H["admin"], json={
        "system_id": s["id"], "file_name": "orders.csv", "csv_text": "doc_no,doc_type,owner_code,task_type\nRACE-3,asn,OWN-RC,receive\n"})
    assert r.status_code == 409 and "同一文件正在导入" in r.json()["detail"], r.text
    assert not any(o["external_doc_no"] == "RACE-3" for o in orders(s["id"]))


def test_bulk_commit_takes_the_work_package_from_the_mapping_at_commit_time():
    tag = uuid.uuid4().hex[:6]
    gone = mapping(external_doc_type="putaway", task_type="putaway", owner_code=f"BRM-{tag}", work_package_code="WP-GONE",
                   delivery_model="aueg")
    moved = mapping(external_doc_type="putaway", task_type="putaway", owner_code=f"BMV-{tag}", work_package_code="WP-OLD",
                    delivery_model="werkvertrag")
    csv_text = ("work_ref,client_code,priority,due_at,assigned_employee_no,notes,sku,lot_code,quantity,source_location,target_location\n"
                f"BRM-{tag},BRM-{tag},20,,W-1,,SKU-A,,1,RCV-01,PICK-A01\n"
                f"BMV-{tag},BMV-{tag},20,,,,SKU-A,,1,RCV-01,PICK-A01\n")
    preview = api("POST", "/api/v1/bulk/imports/preview", json={"module_code": "putaway", "csv_text": csv_text})
    assert preview["valid_rows"] == 2
    api("DELETE", f"/api/v2/work-order-mappings/{gone['id']}")  # the aueg package is gone before the commit
    api("PUT", f"/api/v2/work-order-mappings/{moved['id']}", json={"external_doc_type": "putaway", "task_type": "putaway",
        "owner_code": f"BMV-{tag}", "work_package_code": "WP-NEW", "delivery_model": "werkvertrag"})
    api("POST", f"/api/v1/bulk/imports/{preview['id']}/commit", json={"confirm": True})
    tasks = {t["external_ref"]: t for t in api("GET", "/api/v1/tasks")}
    removed = tasks[f"BRM-{tag}"]
    assert removed["assigned_employee_no"] == "" and removed["payload"]["assignee_ignored"] is True
    assert "work_package_code" not in removed["payload"] and "delivery_model" not in removed["payload"], removed["payload"]
    assert tasks[f"BMV-{tag}"]["payload"]["work_package_code"] == "WP-NEW"
    with main.SessionLocal() as db:
        detail = db.scalar(select(WorkOrderEvent.detail).where(WorkOrderEvent.ref_no == f"BRM-{tag}",
                                                               WorkOrderEvent.event == "assignee_ignored"))
    assert "未映射到工作包" in detail and "合同模式：派遣" not in detail


def test_capacity_check_locks_the_package_and_counts_lines_in_one_query(monkeypatch):
    s = new_system()
    mapping(external_system_id=s["id"], external_doc_type="count", task_type="count", work_package_code="WP-CAPL-" + uuid.uuid4().hex[:4],
            daily_capacity=20, capacity_unit="units")
    qty = {"CL-1": 2, "CL-2": 3, "CL-3": 4, "CL-4": 5, "CL-5": 7}
    import_csv(s["id"], "doc_no,doc_type,owner_code,due_at,sku,qty\n" + "".join(f"{n},count,OWN-CL,{FUTURE},A,{q}\n" for n, q in qty.items()))
    ids = {n: by_doc(s["id"], n)["id"] for n in qty}
    for n in ("CL-1", "CL-2", "CL-3"):
        api("POST", f"/api/v2/work-orders/{ids[n]}/accept")
    seen, stats_calls = [], []

    def record(state):
        st = state.statement
        text = str(st)
        if getattr(st, "_for_update_arg", None) is not None and "wms_work_order_mappings" in text:
            seen.append("lock")
        elif "wms_work_orders.work_day = " in text:  # the count of the orders already on the package that day
            seen.append("count")

    real_stats = WO._line_stats
    monkeypatch.setattr(WO, "_line_stats", lambda db, ids_: stats_calls.append(len(ids_)) or real_stats(db, ids_))
    event.listen(Session, "do_orm_execute", record)
    try:
        api("POST", f"/api/v2/work-orders/{ids['CL-4']}/accept")  # 9 + 5 = 14 of 20
    finally:
        event.remove(Session, "do_orm_execute", record)
    assert "lock" in seen and seen.index("lock") < seen.index("count"), seen
    assert stats_calls == [3]  # one grouped query for the three accepted orders, not one per order
    r = client.post(f"/api/v2/work-orders/{ids['CL-5']}/accept", headers=H["admin"])  # 14 + 7 > 20
    assert r.status_code == 409 and "已接 14 件" in r.json()["detail"]


def test_header_below_a_title_row_is_found_and_row_numbers_stay_true():
    s = new_system()
    out = import_csv(s["id"], "领星退货单导出 2026-11-02,,,,\n,,,,\n单号,单据类型,货主,作业类型,数量\n"
                              "TT-1,asn,OWN-TT,收货,1\nTT-2,asn,OWN-TT,收货,abc\n")
    assert out["counts"]["created"] == 1 and out["rejected_rows"] == 1
    assert [r["row"] for r in out["rows"]] == [4, 5] and "第 5 行" in out["rows"][1]["message"]
    assert "领星退货单导出 2026-11-02" not in out["ignored_columns"]
    xs = new_system(columns={"doc_no": "退货单号", "owner_code": "店铺代码"}, default_doc_type="return")
    data = _xlsx([["领星退货单导出 2026-11-02"], None, ["退货单号", "店铺代码", "作业类型", "数量", "买家姓名"],
                  ["XT-1", "OWN-XT", "退货鉴定", 1, "Max Mustermann"], ["XT-2", "OWN-XT", "退货鉴定", "x", "Erika Muster"]])
    out = api("POST", "/api/v2/work-orders/import", json={"system_id": xs["id"], "file_name": "returns.xlsx",
                                                         "file_base64": base64.b64encode(data).decode()})
    assert out["counts"]["created"] == 1 and out["ignored_columns"] == ["买家姓名"], out
    assert [r["row"] for r in out["rows"]] == [4, 5] and "第 5 行" in out["rows"][1]["message"]
    assert "退货单号" in api("GET", out["errors_csv_url"]) and by_doc(xs["id"], "XT-1")["task_type"] == "return_inspection"
    r = client.post("/api/v2/work-orders/import", headers=H["admin"], json={"system_id": s["id"], "csv_text": "a,b\n1,2\n"})
    assert r.status_code == 422 and "前 10 行" in r.json()["detail"]


# ── regression tests of the second checker round ──────────────────────────────

def _snapshot_tenant(work_packages: list, mappings: list = (), workers: tuple = ()) -> tuple[str, dict]:
    """Own tenant with a stored HR snapshot (switches HR's package models on for it) and optional workers."""
    tid, hh = _other_tenant("wo-r3-" + uuid.uuid4().hex[:6])
    with main.SessionLocal() as db:
        HS.store_snapshot(db, db.get(main.Tenant, tid), {"version": "r3-" + uuid.uuid4().hex[:6], "work_packages": work_packages,
                                                         "mappings": list(mappings), "qualifications": {}, "dispatch": []})
        for emp in workers:
            db.add(main.User(tenant_id=tid, username="w" + emp, display_name=emp, role="worker", employee_no=emp,
                             password_hash=main.pwd.hash("Password-123456!")))
        db.commit()
    return tid, hh


def test_bulk_import_follows_hrs_package_model_not_an_old_local_mapping():
    """AÜG: an old local mapping calls HR's Werkvertrag package aueg. The file-named worker is dropped (HR's model
    decides), the task carries HR's model, and the log names HR's model."""
    tid, hh = _snapshot_tenant([{"package_no": "WP-WV", "delivery_model": "werkvertrag"}], workers=("W-1",))
    with main.SessionLocal() as db:  # saved before HR said otherwise (the API refuses such a row now)
        db.add(WorkOrderMapping(tenant_id=tid, external_system_id=None, external_doc_type="inventory", task_type="",
                                work_package_code="WP-WV", delivery_model="aueg", source="local", release_target="task"))
        db.commit()
    csv_text = ("work_ref,client_code,priority,due_at,assigned_employee_no,notes,sku,location_code,expected_qty,counted_qty,reason\n"
                "R3-INV-1,OWN-A,50,,W-1,,SKU-1,QUA-01,1,1,check\n")
    preview = client.post("/api/v1/bulk/imports/preview", headers=hh, json={"module_code": "inventory", "csv_text": csv_text})
    assert preview.status_code == 200 and preview.json()["valid_rows"] == 1, preview.text
    assert "ignored" in preview.json()["row_results"][0]["message"]
    assert client.post(f"/api/v1/bulk/imports/{preview.json()['id']}/commit", headers=hh, json={"confirm": True}).status_code == 200
    with main.SessionLocal() as db:
        task = db.scalar(select(main.WorkTask).where(main.WorkTask.tenant_id == tid, main.WorkTask.external_ref == "R3-INV-1"))
        payload = json.loads(task.payload)
        assert task.assigned_employee_no == "" and payload["assignee_ignored"] is True
        assert payload["work_package_code"] == "WP-WV" and payload["delivery_model"] == "werkvertrag"
        detail = db.scalar(select(WorkOrderEvent.detail).where(WorkOrderEvent.tenant_id == tid, WorkOrderEvent.ref_no == "R3-INV-1",
                                                               WorkOrderEvent.event == "assignee_ignored"))
    assert "W-1" in detail and "合同模式：承揽" in detail and "在 HR 里是承揽" in detail and "本地映射写的是派遣" in detail


def test_bulk_commit_log_when_the_package_became_aueg_after_the_preview():
    tag = uuid.uuid4().hex[:6]
    m = mapping(external_doc_type="putaway", task_type="putaway", owner_code=f"BLA-{tag}", work_package_code=f"WP-LA{tag}",
                delivery_model="werkvertrag")
    csv_text = ("work_ref,client_code,priority,due_at,assigned_employee_no,notes,sku,lot_code,quantity,source_location,target_location\n"
                f"BLA-{tag},BLA-{tag},20,,W-1,,SKU-A,,1,RCV-01,PICK-A01\n")
    preview = api("POST", "/api/v1/bulk/imports/preview", json={"module_code": "putaway", "csv_text": csv_text})
    assert "ignored" in preview["row_results"][0]["message"]
    api("PUT", f"/api/v2/work-order-mappings/{m['id']}", json={"external_doc_type": "putaway", "task_type": "putaway",
        "owner_code": f"BLA-{tag}", "work_package_code": f"WP-LA{tag}", "delivery_model": "aueg"})
    api("POST", f"/api/v1/bulk/imports/{preview['id']}/commit", json={"confirm": True})
    task = next(t for t in api("GET", "/api/v1/tasks") if t["external_ref"] == f"BLA-{tag}")
    assert task["assigned_employee_no"] == "" and task["payload"]["delivery_model"] == "aueg"  # the name was never checked
    with main.SessionLocal() as db:
        detail = db.scalar(select(WorkOrderEvent.detail).where(WorkOrderEvent.ref_no == f"BLA-{tag}",
                                                               WorkOrderEvent.event == "assignee_ignored"))
    assert "预览时不是派遣工作包，指定工号已忽略；提交时映射已改为派遣，仍不指派，请调度员派人" in detail and "W-1" in detail
    assert "只有派遣" not in detail and "合同模式" not in detail  # no self-contradicting text


def test_startup_cleans_import_jobs_of_the_first_release_and_vas_work_events():
    s = new_system(columns={"doc_no": "Auftragsnr"})
    with main.SessionLocal() as db:
        admin_id = db.scalar(select(main.User.id).where(main.User.tenant_id == STATE["tenant_id"], main.User.username == "admin"))
        legacy_rows = [
            {"row": 2, "work_ref": "L-1@1", "result": "created", "message": "已建单",
             "source": {"Auftragsnr": "L-1", "数量": "1", "收件人": "Max Mustermann", "买家地址": "Hauptstr. 1"}},
            {"row": 3, "work_ref": "L-2@1", "result": "rejected", "message": "第 3 行：数量「abc」必须是 0 或正整数",
             "source": {"Auftragsnr": "L-2", "数量": "abc", "收件人": "Erika Muster", "买家地址": "Ring 2", "": ""}},
            {"row": 4, "work_ref": "L-3@1", "result": "would_create", "message": "将建单",
             "source": {"Auftragsnr": "L-3", "数量": "2", "收件人": "Hans Beispiel"}}]
        legacy = main.BulkImportJob(tenant_id=STATE["tenant_id"], module_code=f"wo:{s['code']}", file_name="old.csv", status="imported",
                                    created_by=admin_id, row_results_json=json.dumps(legacy_rows, ensure_ascii=False),
                                    valid_payload_json=json.dumps({"headers": ["Auftragsnr", "数量", "收件人", "买家地址", ""]},
                                                                  ensure_ascii=False))
        bulk_source = {"work_ref": "PW-1", "client_code": "OWN-A", "notes": "Max"}  # the old bulk import: not touched
        other = main.BulkImportJob(tenant_id=STATE["tenant_id"], module_code="putaway", file_name="pw.csv", created_by=admin_id,
                                   row_results_json=json.dumps([{"row": 2, "work_ref": "PW-1", "result": "ready", "message": "",
                                                                 "source": bulk_source}]), valid_payload_json="[]")
        db.add_all([legacy, other])
        tag = uuid.uuid4().hex
        ops = {name: main.Operation(tenant_id=STATE["tenant_id"], external_ref=ref, actor_id=admin_id, action=action, sku="SKU-V",
                                    quantity=qty, doc_ref="VAS-1")
               for name, ref, action, qty in (("work", f"ext:vas:{tag}:5", "vas_relabel", 5),
                                              ("out", f"ext:vas_relabel_out:{tag}", "vas_relabel_out", -5),
                                              ("in", f"ext:vas_relabel_in:{tag}", "vas_relabel_in", 5))}
        db.add_all(ops.values())
        db.commit()
        ids = {"legacy": legacy.id, "other": other.id, **{k: v.id for k, v in ops.items()}}
        other_before = (other.row_results_json, other.valid_payload_json)
    clean = import_csv(s["id"], "Auftragsnr,数量,收件人\nL-9,abc,Max Mustermann\n")  # written by this release: already clean
    with main.SessionLocal() as db:
        clean_before = (db.get(main.BulkImportJob, clean["job_id"]).row_results_json,
                        db.get(main.BulkImportJob, clean["job_id"]).valid_payload_json)
    main.ensure_added_columns()  # what every start runs
    with main.SessionLocal() as db:
        job = db.get(main.BulkImportJob, ids["legacy"])
        stored = job.row_results_json + job.valid_payload_json
        for needle in ("Max", "Erika", "Hans", "Hauptstr", "Ring 2", "收件人", "买家地址"):
            assert needle not in stored, (needle, stored)
        rows = json.loads(job.row_results_json)
        assert [("source" in r) for r in rows] == [False, True, False]
        assert rows[1]["source"] == {"Auftragsnr": "L-2", "数量": "abc"} and rows[1]["message"].startswith("第 3 行")
        assert json.loads(job.valid_payload_json) == {"headers": ["Auftragsnr", "数量"], WO.CLEAN_MARK: True}
        assert (db.get(main.BulkImportJob, ids["other"]).row_results_json, db.get(main.BulkImportJob, ids["other"]).valid_payload_json) == other_before
        now_clean = db.get(main.BulkImportJob, clean["job_id"])
        assert (now_clean.row_results_json, now_clean.valid_payload_json) == clean_before
        assert db.get(main.Operation, ids["work"]).sku == ""
        assert db.get(main.Operation, ids["out"]).sku == "SKU-V" and db.get(main.Operation, ids["in"]).sku == "SKU-V"  # stock legs
    errors = api("GET", f"/api/v2/work-orders/imports/{ids['legacy']}/errors.csv").lstrip("﻿")
    assert errors.splitlines()[0] == "Auftragsnr,数量,import_result" and "L-2" in errors and "Erika" not in errors
    assert WO.cleanup_legacy_data(main.engine) == {"import_jobs": 0, "vas_events": 0, "mapping_codes": 0}  # later starts: nothing to do


def _deadlock():
    import psycopg
    from sqlalchemy.exc import OperationalError
    return OperationalError("SELECT … FOR UPDATE", {}, psycopg.errors.DeadlockDetected("deadlock detected"))


def test_accept_locks_the_package_mappings_before_the_order_and_a_deadlock_is_409(monkeypatch):
    s = new_system()
    m = mapping(external_system_id=s["id"], external_doc_type="count", task_type="count", work_package_code="WP-LO" + uuid.uuid4().hex[:4])
    import_csv(s["id"], f"doc_no,doc_type,owner_code,due_at\nLO-1,count,OWN-LO,{FUTURE}\nLO-2,count,OWN-LO,{FUTURE}\n"
                        f"LO-3,count,OWN-LO,{FUTURE}\nLO-4,count,OWN-LO,{FUTURE}\n")
    ids = {n: by_doc(s["id"], n)["id"] for n in ("LO-1", "LO-2", "LO-3", "LO-4")}
    seen = []

    def record(state):
        st = state.statement
        if getattr(st, "_for_update_arg", None) is not None:
            text = str(st)
            seen.append("mapping" if "FROM wms_work_order_mappings" in text else "order" if "FROM wms_work_orders" in text else "other")

    event.listen(Session, "do_orm_execute", record)
    try:  # no daily capacity on this package: the mapping rows are still locked first (same order as a mapping edit)
        api("POST", f"/api/v2/work-orders/{ids['LO-1']}/accept")
    finally:
        event.remove(Session, "do_orm_execute", record)
    assert "mapping" in seen and "order" in seen and seen.index("mapping") < seen.index("order"), seen
    # the order was remapped between the unlocked read and the lock: its new package is not locked → 409, nothing accepted
    real_lock = WO.lock_package_mappings

    def remapped_meanwhile(db, tenant_id, code):
        real_lock(db, tenant_id, code)
        db.execute(sa_update(WorkOrder).where(WorkOrder.id == ids["LO-2"]).values(work_package_code="WP-OTHER"))

    monkeypatch.setattr(WO, "lock_package_mappings", remapped_meanwhile)
    r = client.post(f"/api/v2/work-orders/{ids['LO-2']}/accept", headers=H["admin"])
    assert r.status_code == 409 and r.json()["detail"] == "有人同时在接单或改映射，请再试一次"
    assert by_doc(s["id"], "LO-2")["status"] == "received"

    # PostgreSQL broke a lock cycle (DeadlockDetected): 409 with a plain sentence, not 500
    def deadlocked(*a, **kw):
        raise _deadlock()

    monkeypatch.setattr(WO, "lock_package_mappings", deadlocked)
    raw = TestClient(main.app, raise_server_exceptions=False)
    r = raw.post(f"/api/v2/work-orders/{ids['LO-3']}/accept", headers=H["admin"])
    assert r.status_code == 409 and r.json()["detail"] == "有人同时在接单或改映射，请再试一次", r.text
    batch = api("POST", "/api/v2/work-orders/accept-batch", json={"ids": [ids["LO-3"], ids["LO-4"]]})
    assert batch["accepted"] == 0 and all(x["error"] == "有人同时在接单或改映射，请再试一次" for x in batch["results"])
    monkeypatch.setattr(WO, "lock_package_mappings", real_lock)
    monkeypatch.setattr(WO, "remap_open_orders", deadlocked)
    body = {"external_system_id": s["id"], "external_doc_type": "count", "task_type": "count",
            "work_package_code": m["work_package_code"], "operation_code": "OP-NEW", "delivery_model": "werkvertrag"}
    for method, path, kw in (("PUT", f"/api/v2/work-order-mappings/{m['id']}", {"json": body}),
                             ("POST", "/api/v2/work-order-mappings", {"json": {**body, "owner_code": "OWN-LO"}}),
                             ("DELETE", f"/api/v2/work-order-mappings/{m['id']}", {})):
        r = raw.request(method, path, headers=H["admin"], **kw)
        assert r.status_code == 409 and r.json()["detail"] == "有人同时在接单或改映射，请再试一次", (method, r.text)
    with main.SessionLocal() as db:  # rolled back: the mapping is as it was
        row = db.get(WorkOrderMapping, m["id"])
        assert row.active and row.operation_code == ""


def test_mapping_package_code_is_normalised_and_checked_against_hr_without_case():
    tid, hh = _snapshot_tenant([{"package_no": "WP-W", "delivery_model": "werkvertrag"}],
                               mappings=[{"work_package_code": "WP-HRD", "delivery_model": "dienstvertrag", "external_doc_type": "vas",
                                          "task_type": "relabel"}])

    def save(code, model):
        return client.post("/api/v2/work-order-mappings", headers=hh, json={
            "external_doc_type": "pick", "task_type": "pick", "work_package_code": code, "delivery_model": model})

    r = save("wp-w", "aueg")
    assert r.status_code == 409 and "WP-W" in r.json()["detail"] and "承揽" in r.json()["detail"], r.text
    assert save(" wp-hrd ", "aueg").status_code == 409  # known to HR only from its mapping table
    ok = save(" wp-w ", "werkvertrag")
    assert ok.status_code == 201 and ok.json()["work_package_code"] == "WP-W"
    with main.SessionLocal() as db:
        assert WO.hr_package_model(db, tid, "wp-w") == "werkvertrag" and WO.hr_package_model(db, tid, "Wp-Hrd") == "dienstvertrag"


def test_xlsx_row_limit_counts_rows_with_content_not_the_sheet_row_number(monkeypatch):
    s = new_system()
    header = ["单号", "单据类型", "货主", "作业类型", "数量"]
    data = _xlsx([header, ["FAR-1", "asn", "OWN-F", "收货", 1], ["FAR-2", "asn", "OWN-F", "收货", 2]] + [None] * 6996 + [["制表人：张三"]])
    out = api("POST", "/api/v2/work-orders/import", json={"system_id": s["id"], "file_name": "far.xlsx",
                                                         "file_base64": base64.b64encode(data).decode()})
    assert out["counts"]["created"] == 2, out
    assert out["rejected_rows"] == 1 and out["rows"][-1]["row"] == 7000  # the stray note is one row, named by its row number
    monkeypatch.setattr(WO, "MAX_ROWS", 2)  # the limit itself still holds (on rows with content)
    many = _xlsx([header] + [[f"M-{i}", "asn", "OWN-F", "收货", 1] for i in range(3)])
    r = client.post("/api/v2/work-orders/import", headers=H["admin"], json={"system_id": s["id"], "file_name": "m.xlsx",
                                                                           "file_base64": base64.b64encode(many).decode()})
    assert r.status_code == 413


def test_csv_delimiter_is_found_below_a_title_row():
    s = new_system()
    semi = "Export Retouren 02.11.2026\n单号;单据类型;货主;作业类型;数量\nSEMI-1;asn;OWN-S;收货;1\n"
    out = import_csv(s["id"], semi)
    assert out["counts"]["created"] == 1 and by_doc(s["id"], "SEMI-1")["total_qty"] == 1
    uploaded = api("POST", "/api/v2/work-orders/import", json={"system_id": s["id"], "file_name": "x.csv",
        "file_base64": base64.b64encode(semi.replace("SEMI-1", "SEMI-2").encode()).decode()})
    assert uploaded["counts"]["created"] == 1
    tab = "Xentral Export\tSeite 1\n\norder_no\tdoc_type\towner_code\ttask_type\nTAB-1\tasn\tOWN-S\treceive\n"
    assert import_csv(s["id"], tab)["counts"]["created"] == 1
    # a title full of semicolons above a comma header: the header line decides, not the first line
    assert import_csv(s["id"], "Bericht;Seite;1;von;1\n单号,单据类型,货主,作业类型\nCOM-1,asn,OWN-S,收货\n")["counts"]["created"] == 1
    # a later data cell equal to an alias (order_no after a comma) does not beat the real header line above it
    edge = "单号;单据类型;货主;作业类型;要求\nEDGE-1;asn;OWN-S;收货;siehe Beleg, order_no\n"
    assert import_csv(s["id"], edge)["counts"]["created"] == 1
    assert by_doc(s["id"], "EDGE-1")["result_spec"] == "siehe Beleg, order_no"
    r = client.post("/api/v2/work-orders/import", headers=H["admin"], json={"system_id": s["id"], "csv_text": "a;b\n1;2\n"})
    assert r.status_code == 422 and "分隔符" in r.json()["detail"] and "外部系统设置" in r.json()["detail"]


def test_two_imports_opening_the_same_new_mapping_gap_at_once_give_no_500(monkeypatch):
    """The other import inserted the gap's exception after both lookups here saw nothing: the unique key decides and
    this import updates the existing row instead of failing."""
    s = new_system()
    key = WO._unmapped_key(s["id"], "asn", "OWN-GAP", "receive")
    with main.SessionLocal() as db:
        db.add(WmsException(tenant_id=STATE["tenant_id"], category="work_order_unmapped", message="other import", dedupe_key=key,
                            ref_type="work_order", status="open"))
        db.commit()
    real_scalar, blinded = Session.scalar, []

    def scalar(self, stmt, *a, **kw):
        if len(blinded) < 2 and "wms_exceptions.dedupe_key" in str(stmt):
            blinded.append(1)  # not committed yet when this import looked
            return None
        return real_scalar(self, stmt, *a, **kw)

    monkeypatch.setattr(Session, "scalar", scalar)
    r = TestClient(main.app, raise_server_exceptions=False).post("/api/v2/work-orders/import", headers=H["admin"], json={
        "system_id": s["id"], "csv_text": "doc_no,doc_type,owner_code,task_type\nGAP-1,asn,OWN-GAP,receive\n"})
    monkeypatch.setattr(Session, "scalar", real_scalar)
    assert len(blinded) == 2 and r.status_code == 200, r.text
    assert r.json()["counts"]["created"] == 1 and r.json()["counts"]["pending_mapping"] == 1
    with main.SessionLocal() as db:
        rows = db.scalars(select(WmsException).where(WmsException.tenant_id == STATE["tenant_id"], WmsException.dedupe_key == key)).all()
        assert len(rows) == 1 and rows[0].status == "open" and rows[0].message.startswith("1 张工单没有对应的工作包")


# ── regression tests of the third checker round ───────────────────────────────

def test_legacy_lower_case_package_codes_are_one_package_after_the_start():
    """Mapping codes saved before codes were upper-cased ('wp-…'): the start-up clean-up upper-cases them and remaps the
    open orders; orders accepted on the old spelling count toward the package's daily capacity; HR's model of the
    package is found for the old spelling."""
    tag = uuid.uuid4().hex[:4].upper()
    code = f"WP-LC{tag}"
    s = new_system()
    legacy = mapping(external_system_id=s["id"], external_doc_type="count", task_type="count", work_package_code=code, daily_capacity=1)
    with main.SessionLocal() as db:  # as an earlier release stored it
        db.execute(sa_update(WorkOrderMapping).where(WorkOrderMapping.id == legacy["id"]).values(work_package_code=code.lower()))
        db.commit()
    import_csv(s["id"], f"doc_no,doc_type,owner_code,due_at\nLC-{tag}-1,count,OWN-LC,{FUTURE}\nLC-{tag}-2,count,OWN-LC,{FUTURE}\n")
    first = by_doc(s["id"], f"LC-{tag}-1")
    assert first["work_package_code"] == code.lower()
    api("POST", f"/api/v2/work-orders/{first['id']}/accept")  # accepted on the old spelling
    mapping(external_system_id=s["id"], external_doc_type="pick", task_type="pick", work_package_code=code, daily_capacity=1)
    import_csv(s["id"], f"doc_no,doc_type,owner_code,due_at\nLC-{tag}-3,pick,OWN-LC,{FUTURE}\n")
    main.ensure_added_columns()  # what every start runs
    with main.SessionLocal() as db:
        assert db.get(WorkOrderMapping, legacy["id"]).work_package_code == code
    assert by_doc(s["id"], f"LC-{tag}-2")["work_package_code"] == code  # open order remapped
    assert by_doc(s["id"], f"LC-{tag}-1")["work_package_code"] == code.lower()  # accepted orders are left as they are
    r = client.post(f"/api/v2/work-orders/{by_doc(s['id'], f'LC-{tag}-3')['id']}/accept", headers=H["admin"])
    assert r.status_code == 409 and "超出约定产能" in r.json()["detail"] and "已接 1 单" in r.json()["detail"], r.text
    tid, _ = _snapshot_tenant([{"package_no": "WP-W", "delivery_model": "werkvertrag"}])
    with main.SessionLocal() as db:
        assert HS.snapshot_package_model(db, tid, "wp-w") == "werkvertrag" and HS.snapshot_package_model(db, tid, " Wp-W ") == "werkvertrag"


def test_startup_only_marks_import_jobs_that_already_hold_only_recognised_columns():
    """An import job of the release before the mark holds only the columns recognised on its day, and a row copy only on
    rejected rows. The start-up clean-up marks it and keeps those columns even though the system's column template
    changed since; a key outside the job's own headers is still cut to what is recognised today."""
    s = new_system(columns={"doc_no": "Belegnr", "qty": "Stk"})
    with main.SessionLocal() as db:
        admin_id = db.scalar(select(main.User.id).where(main.User.tenant_id == STATE["tenant_id"], main.User.username == "admin"))
        rows = [{"row": 2, "work_ref": "CA-1@1", "result": "created", "message": "已建单", "work_order_id": None, "status": None},
                {"row": 3, "work_ref": "CA-2@1", "result": "rejected", "message": "第 3 行：数量「abc」必须是 0 或正整数",
                 "source": {"Belegnr": "CA-2", "Stk": "abc", "货主": "VC1"}},
                {"row": 4, "work_ref": "CA-3@1", "result": "rejected", "message": "第 4 行：数量「x」必须是 0 或正整数",
                 "source": {"Belegnr": "CA-3", "Stk": "x", "货主": "VC1", "收件人": "Max Mustermann"}}]
        job = main.BulkImportJob(tenant_id=STATE["tenant_id"], module_code=f"wo:{s['code']}", file_name="ca.csv", status="imported",
                                 created_by=admin_id, row_results_json=json.dumps(rows, ensure_ascii=False),
                                 valid_payload_json=json.dumps({"headers": ["Belegnr", "Stk", "货主"]}, ensure_ascii=False))
        db.add(job)
        system = db.get(ExternalSystem, s["id"])  # the owner's template changed since that import
        system.settings_json = json.dumps({"columns": {"doc_no": "Auftrag"}})
        db.commit()
        job_id = job.id
    main.ensure_added_columns()
    with main.SessionLocal() as db:
        job = db.get(main.BulkImportJob, job_id)
        rows = json.loads(job.row_results_json)
        assert "Max" not in job.row_results_json and "source" not in rows[0]
        assert rows[1]["source"] == {"Belegnr": "CA-2", "Stk": "abc", "货主": "VC1"}
        assert rows[2]["source"] == {"Belegnr": "CA-3", "Stk": "x", "货主": "VC1"}
        assert json.loads(job.valid_payload_json) == {"headers": ["Belegnr", "Stk", "货主"], WO.CLEAN_MARK: True}
    errors = api("GET", f"/api/v2/work-orders/imports/{job_id}/errors.csv").lstrip("﻿")
    assert errors.splitlines()[0] == "Belegnr,Stk,货主,import_result" and "CA-2,abc,VC1" in errors
