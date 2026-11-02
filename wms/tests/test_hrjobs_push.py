"""P0-3 / P0-6: return orders, VAS orders and WorkTasks (incl. those released from canonical work orders) are pushed to
HR as jobs, with the work package code, the HR operation code, the delivery model, the frozen SOP revision and the
required skills when known — never SKUs, serial numbers, end-customer data, the result spec or a worker the owner
named (AÜG rule). And the relabel / kitting double count (6.2 #11): one work event per VAS completion step with the
real quantity; the stock legs stay in the ledger (backend/tests/test_vas_double_count.py runs the same scenario into
HR's ingest)."""
import json
import os
import tempfile
import uuid
from datetime import datetime, timedelta

if "DATABASE_URL" not in os.environ:
    _db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    _db.close()
    os.environ["DATABASE_URL"] = f"sqlite:///{_db.name}"
os.environ.setdefault("WMS_JWT_SECRET", "test-signing-secret-with-at-least-thirty-two-bytes")
os.environ.setdefault("WMS_ENCRYPTION_KEY", "xwzV7jz3fZ0y4S-PwWz4a5mC_BPM2Ry2fQbqE3mR9o0=")
os.environ["WMS_DISABLE_MONITOR"] = "1"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

import main  # noqa: E402
from ext import hrjobs  # noqa: E402
from ext import workorders as WO  # noqa: E402
from ext.models import Client, VasOrder, WorkOrder  # noqa: E402
try:  # tests/ is on sys.path under pytest's default import mode
    import hr_vas_scenario  # noqa: E402
except ImportError:  # pragma: no cover
    from tests import hr_vas_scenario  # noqa: E402

SLUG = "hrjobs-push"
WH = "HJ1"
client = TestClient(main.app)
H: dict = {}
STATE: dict = {}
FUTURE = (datetime.now() + timedelta(days=5)).strftime("%Y-%m-%d")
SOP = {"id": 41, "sop_code": "SOP-RET-01", "version": 3, "hash": "ab" * 32}


def api(method, path, who="admin", expect=200, **kw):
    r = client.request(method, path, headers=H[who], **kw)
    assert r.status_code == expect, (method, path, r.status_code, r.text)
    return r.json() if "json" in r.headers.get("content-type", "") else r.text


def setup_module():
    main.Base.metadata.create_all(main.engine)
    with main.SessionLocal() as db:
        if not db.scalar(select(main.Tenant).where(main.Tenant.slug == SLUG)):
            tenant = main.Tenant(slug=SLUG, name="HR push WH", erp_warehouse_code=WH)
            db.add(tenant)
            db.flush()
            for username, role, emp in [("admin", "admin", ""), ("worker", "worker", "W-1")]:
                db.add(main.User(tenant_id=tenant.id, username=username, display_name=username, role=role, employee_no=emp,
                                 password_hash=main.pwd.hash("Password-123456!")))
            for code in ("OWN-R", "OWN-V"):
                db.add(Client(tenant_id=tenant.id, code=code, name=f"Owner {code}"))
            for sku, owner in (("HJ-SKU-1", "OWN-R"), ("HJ-SKU-V", "OWN-V"), ("HJ-SKU-V2", "OWN-V")):
                db.add(main.SKU(tenant_id=tenant.id, sku=sku, title="Item", client_code=owner))
            db.commit()
        STATE["tenant_id"] = db.scalar(select(main.Tenant.id).where(main.Tenant.slug == SLUG))
    for name in ("admin", "worker"):
        r = client.post("/api/v1/auth/login", json={"tenant_slug": SLUG, "username": name, "password": "Password-123456!"})
        assert r.status_code == 200, r.text
        H[name] = {"Authorization": "Bearer " + r.json()["access_token"]}


def snapshot() -> dict[str, dict]:
    with main.SessionLocal() as db:
        return {j["external_ref"]: j for j in hrjobs.job_snapshot(db, db.get(main.Tenant, STATE["tenant_id"]))}


def scenario() -> dict:
    if "scenario" not in STATE:
        STATE["scenario"] = hr_vas_scenario.run(client, main)
    return STATE["scenario"]


def released_orders() -> dict:
    """Work orders of one external system, mapped by HR's snapshot (incl. the SOP revision), accepted and released."""
    if "orders" in STATE:
        return STATE["orders"]
    code = "LX-" + uuid.uuid4().hex[:4].upper()
    system = api("POST", "/api/v2/external-systems", expect=201, json={"code": code, "name": "Owner WMS", "system_type": "lingxing"})
    rows = [
        {"external_system_code": code, "external_doc_type": "return", "task_type": "return_inspection", "owner_code": "OWN-R",
         "work_package_code": "WP-RET-9", "operation_code": "RET_GRADE", "delivery_model": "werkvertrag", "release_target": "return",
         "sop_revision": SOP},
        {"external_system_code": code, "external_doc_type": "repair", "task_type": "repair", "work_package_code": "WP-REP-1",
         "operation_code": "REP_LABOR", "delivery_model": "dienstvertrag"},
        {"external_system_code": code, "external_doc_type": "count", "task_type": "count", "work_package_code": "WP-AUEG-1",
         "delivery_model": "aueg"},
        {"external_system_code": code, "external_doc_type": "vas", "task_type": "relabel", "owner_code": "OWN-V",
         "work_package_code": "WP-VAS-1", "operation_code": "LABEL", "delivery_model": "werkvertrag", "release_target": "vas"},
    ]
    with main.SessionLocal() as db:
        result = WO.apply_hr_mapping_snapshot(db, STATE["tenant_id"], rows, "snap-1")
        db.commit()
    assert result["upserted"] == 4 and not result["skipped"]
    csv = ("doc_no,doc_type,owner_code,task_type,due_at,sku,serial_no,qty,target_sku,result_spec,收件人姓名,assigned_employee_no\n"
           f"RMA-HJ-1,return,OWN-R,return_inspection,{FUTURE},HJ-SKU-1,SN-HJ-9,3,,按 A-D 分级,Erika Muster,\n"
           f"REP-HJ-1,repair,OWN-X,repair,{FUTURE},PHONE-HJ,IMEI-HJ-555,1,,更换屏幕,,\n"
           f"CNT-HJ-1,count,OWN-X,count,{FUTURE},,,,,,,W-1\n"
           f"VAS-HJ-1,vas,OWN-V,relabel,{FUTURE},HJ-SKU-V,,4,HJ-SKU-V2,,,\n")
    out = api("POST", "/api/v2/work-orders/import", json={"system_id": system["id"], "file_name": "orders.csv", "csv_text": csv})
    assert out["counts"]["created"] == 4, out
    orders = {o["external_doc_no"]: o for o in api("GET", "/api/v2/work-orders", params={"system_id": system["id"]})}
    for doc in orders:
        api("POST", f"/api/v2/work-orders/{orders[doc]['id']}/accept")
        orders[doc] = api("POST", f"/api/v2/work-orders/{orders[doc]['id']}/release")
    assert [orders[d]["internal_type"] for d in ("RMA-HJ-1", "REP-HJ-1", "CNT-HJ-1", "VAS-HJ-1")] == ["return", "task", "task", "vas"]
    STATE["orders"] = {"system": code, "orders": orders}
    return STATE["orders"]


def ref(doc: str) -> str:
    return f"wms:{WH}:ext:{released_orders()['system']}:{doc}"


# ── 6.2 #11: one work event per VAS completion ───────────────────────────────

def test_vas_completion_sends_one_work_event_per_step_with_the_real_quantity():
    s = scenario()
    by_op: dict[str, list] = {}
    for r in s["records"]:
        by_op.setdefault(r["op"], []).append(r)
    assert {op: sum(r["qty"] for r in rows) for op, rows in by_op.items()} == s["expected"]
    assert [r["qty"] for r in by_op["vas_relabel"]] == [10] and [r["qty"] for r in by_op["vas_dekitting"]] == [2, 1]
    refs = [r["work_ref"] for r in s["records"]]
    assert len(set(refs)) == len(refs) == 4 and all(x.startswith("vas:") for x in refs)  # one shared ref per completion step
    assert all(r["emp_no"] == "W-7" and r["warehouse_code"] == "VW1" for r in s["records"])
    assert not any(k in r for r in s["records"] for k in ("sku", "doc_ref", "location", "notes", "client_code"))
    assert s["outbox"] == {"sent": 4}  # the stock legs are not in the outbox at all
    # what the old outbox sent for the same work: both legs, absolute quantities — 'label' matched twice in HR
    legacy = s["legacy_records"]
    label = [r["qty"] for r in legacy if "label" in r["op"]]
    assert sorted(label) == [4, 6, 10] and sum(label) == 20  # 10 relabelled units would have been paid as 20
    assert {r["op"] for r in legacy} == {"vas_relabel_out", "vas_relabel_in", "vas_kitting_out", "vas_kitting_in",
                                         "vas_dekitting_out", "vas_dekitting_in"}


def test_vas_legs_an_older_version_left_in_the_outbox_are_converted_or_skipped():
    s = scenario()
    with main.SessionLocal() as db:  # what an older version wrote: an outbox row for every leg
        for op_id in s["leg_operation_ids"]:
            db.add(main.Outbox(tenant_id=db.get(main.Operation, op_id).tenant_id, operation_id=op_id))
        db.commit()
    sent = hr_vas_scenario._flush(main)
    got = sorted((r["op"], r["qty"]) for r in sent if r["external_ref"].startswith("wms:VW1:"))
    assert got == [("vas_dekitting", 1), ("vas_dekitting", 2), ("vas_kitting", 5), ("vas_relabel", 10)]  # the work legs only
    with main.SessionLocal() as db:
        rows = db.scalars(select(main.Outbox).where(main.Outbox.operation_id.in_(s["leg_operation_ids"]))).all()
        states = sorted(r.state for r in rows)
        skipped = [r for r in rows if r.state == "skipped"]
    assert states.count("sent") == 4 and len(skipped) == len(rows) - 4 and skipped
    assert all("不是作业事件" in r.last_error for r in skipped)


def test_hr_work_event_rules():
    op = main.Operation(action="vas_relabel_out", quantity=-6, external_ref="ext:vas_relabel_out:x")
    assert hrjobs.hr_work_event(op) is None
    assert hrjobs.hr_work_event(main.Operation(action="vas_dekitting_out", quantity=-2, external_ref="x")) == {"op": "vas_dekitting", "qty": 2}
    assert hrjobs.hr_work_event(main.Operation(action="vas_kitting", quantity=5, external_ref="ext:vas:abc:5")) == \
        {"op": "vas_kitting", "qty": 5, "work_ref": "vas:abc:5"}
    assert hrjobs.hr_work_event(main.Operation(action="count_adjust", quantity=-3, external_ref="c")) == {"op": "count_adjust", "qty": -3}
    assert hrjobs.hr_work_event(main.Operation(action="ship", quantity=-4, external_ref="s")) == {"op": "ship", "qty": 4}


# ── P0-6 / P0-3: jobs ───────────────────────────────────────────────────────

def test_work_orders_released_as_return_task_and_vas_are_pushed_with_codes_and_sop():
    o = released_orders()
    jobs = snapshot()
    ret = jobs[ref("RMA-HJ-1")]
    assert (ret["op_code"], ret["status"], ret["planned_qty"], ret["unit"], ret["reference_no"]) == ("WMS_RETURN", "open", 3.0, "件", None)
    assert (ret["work_package_code"], ret["operation_code"], ret["delivery_model"]) == ("WP-RET-9", "RET_GRADE", "werkvertrag")
    assert ret["sop_revision"] == {"id": 41, "code": "SOP-RET-01", "no": 3, "sha256": "ab" * 32}  # frozen at release
    assert ret["title"] == f"退货收货 / 鉴定（{o['system']} 工单）" and ret["due_at"].startswith(FUTURE)
    repair = jobs[ref("REP-HJ-1")]
    assert (repair["op_code"], repair["work_package_code"], repair["operation_code"], repair["delivery_model"]) == \
        ("WMS_TASK", "WP-REP-1", "REP_LABOR", "dienstvertrag")
    assert repair["reference_no"].startswith("T-") and repair["title"] == f"维修（{o['system']} 工单）" and "sop_revision" not in repair
    vas = jobs[ref("VAS-HJ-1")]
    with main.SessionLocal() as db:
        vas_no = db.get(VasOrder, o["orders"]["VAS-HJ-1"]["vas_order_id"]).vas_no
    assert (vas["op_code"], vas["reference_no"], vas["planned_qty"], vas["work_package_code"], vas["operation_code"]) == \
        ("WMS_VAS", vas_no, 4.0, "WP-VAS-1", "LABEL")
    # the WorkTask of a released order is not pushed a second time under its own reference
    assert f"wms:{WH}:task:{o['orders']['REP-HJ-1']['work_task_id']}" not in jobs
    assert all(len(r) <= 120 for r in jobs)


def test_no_item_or_customer_data_and_no_named_worker_reach_hr():
    released_orders()
    jobs = snapshot()
    text = json.dumps(list(jobs.values()), ensure_ascii=False)
    for secret in ("HJ-SKU-1", "HJ-SKU-V", "SN-HJ-9", "IMEI-HJ-555", "PHONE-HJ", "Erika", "按 A-D 分级", "更换屏幕", "OWN-R", "OWN-X"):
        assert secret not in text, secret
    count = jobs[ref("CNT-HJ-1")]
    assert count["delivery_model"] == "aueg" and "W-1" not in json.dumps(count)  # named on an aueg package: kept in the WMS only
    with main.SessionLocal() as db:
        task = db.get(main.WorkTask, released_orders()["orders"]["CNT-HJ-1"]["work_task_id"])
        assert task.assigned_employee_no == "W-1"  # the WMS honours it (aueg); HR still dispatches and gets no name
    # the owner's document number appears only inside the external_ref
    for doc in ("RMA-HJ-1", "REP-HJ-1", "CNT-HJ-1", "VAS-HJ-1"):
        job = dict(jobs[ref(doc)])
        job.pop("external_ref")
        assert doc not in json.dumps(job, ensure_ascii=False), doc


def test_pushed_jobs_follow_the_internal_status():
    o = released_orders()
    task_id = o["orders"]["REP-HJ-1"]["work_task_id"]
    for status in ("accepted", "in_progress", "completed"):
        api("POST", f"/api/v1/tasks/{task_id}/transition", who="worker", json={"status": status})
    done = snapshot()[ref("REP-HJ-1")]
    assert (done["status"], done["done_qty"], done["planned_qty"]) == ("done", 1.0, 1.0)
    # the owner withdraws the return before the parcel arrived: the HR job is cancelled
    api("POST", f"/api/v2/work-orders/{o['orders']['RMA-HJ-1']['id']}/cancel", json={"reason": "货主撤单"})
    with main.SessionLocal() as db:
        assert db.get(WorkOrder, o["orders"]["RMA-HJ-1"]["id"]).status == "cancelled"
    assert snapshot()[ref("RMA-HJ-1")]["status"] == "cancelled"


def test_console_returns_vas_and_tasks_become_jobs_without_item_data():
    ret = api("POST", "/api/v2/returns", expect=201, json={"rma_no": "RMA-C-1", "client_code": "OWN-R", "tracking_no": "TRK-HJ-123456",
                                                           "notes": "Kunde Max Mustermann", "lines": [{"sku": "HJ-SKU-1", "expected_qty": 2}]})
    assert f"wms:{WH}:return:{ret['id']}" not in snapshot()  # advised, not arrived: no work yet
    api("POST", "/api/v2/returns/receive", who="worker", json={"code": "TRK-HJ-123456"})
    job = snapshot()[f"wms:{WH}:return:{ret['id']}"]
    assert (job["op_code"], job["reference_no"], job["planned_qty"], job["done_qty"], job["status"]) == ("WMS_RETURN", "RMA-C-1", 2.0, 0.0, "open")
    r = client.post(f"/api/v2/returns/{ret['id']}/inspect", headers=H["worker"],
                    json={"sku": "HJ-SKU-1", "quantity": 1, "grade": "D", "disposition": "destroy", "use_state": "used"})
    assert r.status_code == 409  # destroy only per unit with the client's approver (快速质检 never destroys)
    with main.SessionLocal() as db:  # sent back to the owner: held in a quarantine location until it leaves
        if not db.scalar(select(main.WarehouseLocation.id).where(main.WarehouseLocation.tenant_id == STATE["tenant_id"],
                                                                 main.WarehouseLocation.zone_type == "quarantine")):
            db.add(main.WarehouseLocation(tenant_id=STATE["tenant_id"], code="QUA-HJ", zone_type="quarantine"))
            db.commit()
    api("POST", f"/api/v2/returns/{ret['id']}/inspect", who="worker",
        json={"sku": "HJ-SKU-1", "quantity": 1, "grade": "D", "disposition": "return_to_client", "use_state": "used"})
    assert snapshot()[f"wms:{WH}:return:{ret['id']}"]["done_qty"] == 1.0
    # 退回货主 leaves per piece through the unit release (handover reference → stock out) before the return completes
    for unit in api("GET", "/api/v2/return-units", who="worker", params={"return_id": ret["id"]}):
        assert (unit["status"], unit["disposition"]) == ("dispositioned", "return_to_client")
        api("POST", f"/api/v2/return-units/{unit['id']}/release", who="worker", json={"handover_ref": "LS-HJ-1"})
    api("POST", f"/api/v2/returns/{ret['id']}/complete", who="worker")
    assert snapshot()[f"wms:{WH}:return:{ret['id']}"]["status"] == "done"
    # an unknown parcel (no owner yet) is not a job
    api("POST", "/api/v2/returns/receive", who="worker", json={"code": "UNKNOWN-HJ-1"})
    # a VAS photo order: a job while requested / in progress, and one work event per completion (6.2 #10)
    vas = api("POST", "/api/v2/vas", expect=201, json={"client_code": "OWN-V", "service_type": "photo", "sku": "HJ-SKU-V", "quantity": 6,
                                                       "instructions": "Fotos für Käufer Erika"})
    job = snapshot()[f"wms:{WH}:vas:{vas['id']}"]
    assert (job["op_code"], job["title"], job["planned_qty"], job["status"]) == ("WMS_VAS", f"增值服务 · 拍照 {vas['vas_no']}", 6.0, "open")
    api("POST", f"/api/v2/vas/{vas['id']}/start", who="worker")
    api("POST", f"/api/v2/vas/{vas['id']}/complete", who="worker", json={"done_qty": 6, "location_code": "-"})
    assert snapshot()[f"wms:{WH}:vas:{vas['id']}"]["status"] == "done"
    with main.SessionLocal() as db:
        events = db.scalars(select(main.Operation).where(main.Operation.doc_ref == vas["vas_no"])).all()
        assert [(e.action, e.quantity, e.external_ref) for e in events] == [("vas_photo", 6, f"ext:vas:{vas['id']}:6")]
        assert db.scalar(select(main.Outbox).where(main.Outbox.operation_id == events[0].id)) is not None
        # an ERP / bulk task: only whitelisted payload keys are read
        task = main.WorkTask(tenant_id=STATE["tenant_id"], external_ref="ERP-HJ-1", client_code="OWN-R", kind="service", priority=50,
                             assigned_employee_no="W-1",
                             payload=json.dumps({"sku": "HJ-SKU-1", "customer": "Max Mustermann", "work_package_code": "WP-ERP-1",
                                                 "operation_code": "PACK", "work_type": "Kundenname im Titel?",
                                                 "required_skills": [{"code": "FORKLIFT", "min_level": 2}, "ESD_BASIC"],
                                                 "sop_revision": {"id": 7, "sop_code": "SOP-PACK", "version": 2, "hash": "cd" * 32}}))
        db.add(task)
        db.commit()
        task_id = task.id
    job = snapshot()[f"wms:{WH}:task:{task_id}"]
    assert (job["op_code"], job["title"], job["work_package_code"], job["operation_code"]) == ("WMS_TASK", "仓内作业", "WP-ERP-1", "PACK")
    assert job["required_skills"] == [{"code": "FORKLIFT", "min_level": 2}, {"code": "ESD_BASIC", "min_level": 1}]
    assert job["sop_revision"] == {"id": 7, "code": "SOP-PACK", "no": 2, "sha256": "cd" * 32}
    text = json.dumps(list(snapshot().values()), ensure_ascii=False)
    for secret in ("TRK-HJ-123456", "Max", "Erika", "HJ-SKU", "UNKNOWN-HJ-1", "Kundenname", "W-1"):
        assert secret not in text, secret


def test_push_sends_batches_and_reports_what_hr_could_not_take_over(monkeypatch):
    released_orders()
    monkeypatch.setenv("HR_JOBS_URL", "https://hr.example/api/v1/work-jobs/ingest")  # no pairing left behind for other tests
    with main.SessionLocal() as db:
        tenant = db.get(main.Tenant, STATE["tenant_id"])
        tenant.erp_key_ciphertext = main.encrypt_key("hr-ingest-key")
        db.commit()
        total = len(hrjobs.job_snapshot(db, tenant))
        calls = []

        class R:
            status_code, text = 200, ""

            def __init__(self, jobs):
                self.jobs = jobs

            def json(self):
                return {"created": len(self.jobs), "notes": [{"external_ref": self.jobs[0]["external_ref"], "notes": ["工作包 X 在 HR 里没有"]}],
                        "errors": [{"index": 0, "external_ref": self.jobs[-1]["external_ref"], "error": "title: too short"}]}

        def post(url, json, headers, timeout):
            calls.append((url, json["jobs"]))
            return R(json["jobs"])

        monkeypatch.setattr(hrjobs.httpx, "post", post)
        monkeypatch.setattr(hrjobs, "BATCH", 3)
        hrjobs._sent.clear()
        out = hrjobs.push_jobs(db, tenant)
        batches = -(-total // 3)
        assert out["sent"] == total and len(calls) == batches and all(len(jobs) <= 3 for _, jobs in calls)
        assert calls[0][0] == "https://hr.example/api/v1/work-jobs/ingest"
        assert any("在 HR 里没有" in str(n) for n in out["hr_notes"])
        # the rows HR could not read (the last of each batch here) are sent again next round; the others are not
        again = hrjobs.push_jobs(db, tenant)
        assert again["sent"] == batches


def test_over_long_document_numbers_still_fit_hr():
    long_doc = "R-" + "9" * 140
    a, b = hrjobs.hr_ref(WH, "LX", long_doc), hrjobs.hr_ref(WH, "LX", long_doc + "0")
    assert len(a) <= 120 and len(b) <= 120 and a != b and a == hrjobs.hr_ref(WH, "LX", long_doc)
    assert hrjobs.hr_ref(WH, "LX", "R-1") == f"wms:{WH}:ext:LX:R-1"


def test_required_skills_come_from_the_hr_snapshot_and_refs_match_hr_jobs():
    """Required skills when known: HR's requirements for the package (+ operation) from the snapshot the downlink stored
    (P0-8); hr_job_ref gives the external_ref HR knows a WMS object's job by (for matching HR's dispatch list)."""
    from ext import hrsync
    o = released_orders()
    with main.SessionLocal() as db:
        tenant = db.get(main.Tenant, STATE["tenant_id"])
        assert "required_skills" not in snapshot()[ref("REP-HJ-1")]   # no snapshot yet: unknown, left out
        result = hrsync.store_snapshot(db, tenant, {
            "version": "hj-skills-1", "warehouse_code": WH, "mappings": [],
            "work_packages": [{"package_no": "WP-REP-1", "delivery_model": "dienstvertrag", "status": "active",
                               "required_skills": [{"code": "ESD_BASIC", "min_level": 1}],
                               "operation_skills": {"REP_LABOR": [{"code": "REPAIR_L", "min_level": 2}]}}]})
        db.commit()
        assert result["status"] == "updated", result
        task = db.get(main.WorkTask, o["orders"]["REP-HJ-1"]["work_task_id"])
        vas = db.scalars(select(VasOrder).where(VasOrder.tenant_id == STATE["tenant_id"])).first()
        jobs = {j["external_ref"]: j for j in hrjobs.job_snapshot(db, tenant)}
        assert hrjobs.hr_job_ref(db, tenant, "task", task) == ref("REP-HJ-1")
        console_vas = db.scalars(select(VasOrder).where(VasOrder.tenant_id == STATE["tenant_id"], VasOrder.service_type == "photo")).first()
        assert hrjobs.hr_job_ref(db, tenant, "vas", console_vas) == f"wms:{WH}:vas:{console_vas.id}"
        assert hrjobs.hr_job_ref(db, tenant, "vas", vas) in jobs
    skills = jobs[ref("REP-HJ-1")].get("required_skills")
    assert skills == [{"code": "ESD_BASIC", "min_level": 1}, {"code": "REPAIR_L", "min_level": 2}]
