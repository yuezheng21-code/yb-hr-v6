"""作业中枢 · 标准工单 + 文件通道 (P0-1 / P0-2): idempotent import, pending-mapping pool, accept / reject / release,
capacity, versions, cancel, and the AÜG rule (an owner may name our worker only on aueg work packages) in both
the work-order file channel and the old bulk import."""
import base64
import io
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
from sqlalchemy import func, select  # noqa: E402

import main  # noqa: E402
from ext import workorders as WO  # noqa: E402
from ext.models import (Client, ExternalIdMap, ReturnOrder, WmsException, WorkOrder, WorkOrderEvent,  # noqa: E402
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
