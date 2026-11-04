"""阶段 2 派工和 HR 作业 (docs/HR与WMS仓库打通方案.md 4.4 / 4.5, contract R2 / R3 / R4).

4.4: the PDA task list shows a task HR dispatched to named people only to them, pinned on top with hr_dispatched=true;
tasks without a dispatch list are unchanged (ordinary tasks and the WorkTasks of mode-B returns, one list). 4.5: HR's own
open jobs at a labour / hub warehouse (snapshot hr_jobs) become WorkTasks with external_ref hr:{作业号}; HR's changes
follow, a job HR closed is cancelled while not started and kept (with an exception) once started; the job push sends
these tasks back with exactly their hr: ref so HR updates its own job. Client accounts never see them."""
import json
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
from sqlalchemy import select  # noqa: E402

import main  # noqa: E402
from ext import hrjobs  # noqa: E402
from ext import hrsync as HS  # noqa: E402
from ext.models import ExternalSystem, WmsException, WorkOrder  # noqa: E402

SLUG = "hr-jobs-tasks"
WH = "HT1"
KEY = "ybk_" + "t" * 40
PW = "Password-123456!"
DUE = (datetime.now(timezone.utc) + timedelta(days=1)).replace(microsecond=0)
client = TestClient(main.app)
H: dict = {}
STATE: dict = {}


def api(method, path, who="admin", expect=200, **kw):
    r = client.request(method, path, headers=H[who], **kw)
    assert r.status_code == expect, (method, path, r.status_code, r.text)
    return r.json() if "json" in r.headers.get("content-type", "") else r.text


def setup_module():
    main.Base.metadata.create_all(main.engine)
    main.ensure_added_columns()
    with main.SessionLocal() as db:
        tenant = db.scalar(select(main.Tenant).where(main.Tenant.slug == SLUG))
        if tenant is None:
            tenant = main.Tenant(slug=SLUG, name="HR jobs WH", erp_warehouse_code=WH, wms_mode="hub")
            db.add(tenant)
            db.flush()
            for username, role, emp, code in [("admin", "admin", "", ""), ("w1", "worker", "E-1", ""), ("w2", "worker", "E-2", ""),
                                              ("w3", "worker", "E-3", ""), ("cli", "client", "", "OWN-H")]:
                db.add(main.User(tenant_id=tenant.id, username=username, display_name=username, role=role, employee_no=emp,
                                 client_code=code, password_hash=main.pwd.hash(PW)))
        tenant.hr_url, tenant.erp_key_ciphertext = "https://hr.example.com", main.encrypt_key(KEY)
        db.commit()
        STATE["tenant_id"] = tenant.id
        # an ERP task, a mode-B return task, and a task a work order released (pushed to HR as wms:…:ext:…)
        system = ExternalSystem(tenant_id=tenant.id, code="LX-T", name="Owner WMS")
        db.add(system)
        db.flush()
        for key, kind, ref, client_code in [("erp", "inbound", "ERP-HJT-1", "OWN-H"), ("ret", "return", "RET-HJT-1", "OWN-H"),
                                            ("wo", "outbound", "WO:LX-T:DOC-77", "OWN-H"), ("free", "service", "ERP-HJT-2", "")]:
            task = main.WorkTask(tenant_id=tenant.id, external_ref=ref, client_code=client_code, kind=kind, payload="{}")
            db.add(task)
            db.flush()
            STATE[key] = task.id
        db.add(WorkOrder(tenant_id=tenant.id, external_system_id=system.id, external_doc_no="DOC-77", task_type="pick",
                         work_task_id=STATE["wo"], status="released"))
        db.commit()
    for name in ("admin", "w1", "w2", "w3"):
        r = client.post("/api/v1/auth/login", json={"tenant_slug": SLUG, "username": name, "password": PW})
        assert r.status_code == 200, r.text
        H[name] = {"Authorization": "Bearer " + r.json()["access_token"]}
    # 0.10 (docs/实施总计划_打卡人员与WMS.md): this is a hub warehouse — the client (seller) role is off there: the
    # password login is refused and a session issued earlier ends at its next request. (Before 0.10 the client signed in.)
    r = client.post("/api/v1/auth/login", json={"tenant_slug": SLUG, "username": "cli", "password": PW})
    assert r.status_code == 403 and "卖家账号已停用" in r.json()["detail"], r.text
    with main.SessionLocal() as db:
        cli = db.scalar(select(main.User).where(main.User.tenant_id == STATE["tenant_id"], main.User.username == "cli"))
        H["cli"] = {"Authorization": "Bearer " + main.make_token(cli)}


def teardown_module():
    with main.SessionLocal() as db:
        tenant = db.get(main.Tenant, STATE["tenant_id"])
        tenant.hr_url, tenant.erp_key_ciphertext = "", ""
        db.commit()


# ── helpers ──────────────────────────────────────────────────────────────────

def job(no, emps=(), title=None, package=None, op=None, due=None):
    return {"ref": f"hr:{no}", "job_no": no, "title": title or f"卸柜 {no}", "status": "open", "work_package_code": package,
            "operation_code": op, "emp_nos": list(emps), "due_at": due.isoformat() if due else None}


def dispatch_of(jobs, extra=()):
    """HR's dispatch list holds every open job of the warehouse (HR-created ones have no external_ref)."""
    return [{"job_no": j["job_no"], "external_ref": None, "work_package_code": j["work_package_code"], "status": "open",
             "emp_nos": j["emp_nos"]} for j in jobs] + list(extra)


def snapshot(jobs, *, dispatch=None, **extra):
    snap = {"version": uuid.uuid4().hex[:32], "generated_at": datetime.now(timezone.utc).isoformat(), "schema": 1,
            "warehouse_code": WH, "day": HS.local_day().isoformat(),
            "work_packages": [{"package_no": "WP-X", "name": "Entladung", "delivery_model": "werkvertrag", "status": "active",
                               "valid_from": (HS.local_day() - timedelta(days=30)).isoformat(), "valid_until": None,
                               "required_skills": [], "operation_skills": {}, "sop": None}],
            "mappings": [], "skill_names": {},
            "qualifications": {e: {"skills": {}, "valid_until": None, "allowed_packages": ["WP-X"], "delivery_models": ["werkvertrag"],
                                   "skills_valid_until": {}} for e in ("E-1", "E-2", "E-3")},
            "dispatch": dispatch if dispatch is not None else dispatch_of(jobs or []), **extra}
    if jobs is not None:
        snap["hr_jobs"] = jobs
    return snap


def feed(snap):
    with main.SessionLocal() as db:
        tenant = db.get(main.Tenant, STATE["tenant_id"])
        stored = HS.store_snapshot(db, tenant, snap)
        db.commit()
        return {**stored, **HS.apply_phase2(db, tenant)}


def task(ref):
    with main.SessionLocal() as db:
        return db.scalar(select(main.WorkTask).where(main.WorkTask.tenant_id == STATE["tenant_id"], main.WorkTask.external_ref == ref))


def payload(ref):
    return json.loads(task(ref).payload)


def listing(who):
    return [t for t in api("GET", "/api/v1/tasks", who) if t["status"] not in ("completed", "cancelled")]


def refs(rows):
    return [t["external_ref"] for t in rows]


def move(who, ref, status, expect=200):
    return api("POST", f"/api/v1/tasks/{task(ref).id}/transition", who, expect=expect, json={"status": status, "note": ""})


def push_refs():
    with main.SessionLocal() as db:
        return {j["external_ref"]: j for j in hrjobs.job_snapshot(db, db.get(main.Tenant, STATE["tenant_id"]))}


# ── tests ────────────────────────────────────────────────────────────────────

JOBS = [job("J-1", ["E-1"], due=DUE), job("J-2", ["E-1", "E-2"], package="WP-X", op="UNLOAD"), job("J-3")]
WMS_DISPATCH = [  # jobs HR made from this WMS's own pushes, dispatched to E-2 only
    {"job_no": "J-50", "external_ref": f"wms:{WH}:task:{{erp}}", "work_package_code": None, "status": "open", "emp_nos": ["E-2"]},
    {"job_no": "J-51", "external_ref": f"wms:{WH}:task:{{ret}}", "work_package_code": None, "status": "open", "emp_nos": ["E-2"]},
    {"job_no": "J-52", "external_ref": hrjobs.hr_ref(WH, "LX-T", "DOC-77"), "work_package_code": None, "status": "open", "emp_nos": ["E-3"]}]


def wms_dispatch():
    return [{**d, "external_ref": d["external_ref"].format(erp=STATE["erp"], ret=STATE["ret"])} for d in WMS_DISPATCH]


def test_hr_jobs_become_tasks():
    out = feed(snapshot(JOBS, dispatch=dispatch_of(JOBS, wms_dispatch())))
    assert out["counts"]["hr_jobs"] == 3 and out["hr_jobs"]["created"] == 3, out
    one, two, three = task("hr:J-1"), task("hr:J-2"), task("hr:J-3")
    assert (one.kind, one.status, one.client_code, one.assigned_employee_no) == ("service", "released", "", "E-1")
    assert main.as_utc(one.due_at) == DUE
    assert (two.assigned_employee_no, three.assigned_employee_no) == ("", "")  # several names / none: unassigned
    p = payload("hr:J-2")
    assert p == {"source": "hr_job", "hr_job_no": "J-2", "title": "卸柜 J-2", "hr_status": "open", "work_package_code": "WP-X",
                 "operation_code": "UNLOAD", "hr_emp_nos": ["E-1", "E-2"]}
    # idempotent: the next round changes nothing
    again = feed(snapshot(JOBS, dispatch=dispatch_of(JOBS, wms_dispatch())))
    assert {k: again["hr_jobs"][k] for k in ("created", "updated", "cancelled")} == {"created": 0, "updated": 0, "cancelled": 0}


def test_pda_list_shows_hr_dispatch_to_the_named_people_only_pinned_on_top():
    w1, w2, w3 = listing("w1"), listing("w2"), listing("w3")
    # E-1: J-1 (his alone) and J-2 (one of two) pinned and flagged; the ERP / return tasks HR gave to E-2 are not his
    assert refs(w1)[:2] == ["hr:J-1", "hr:J-2"] and all(t["hr_dispatched"] for t in w1[:2])
    assert "ERP-HJT-1" not in refs(w1) and "RET-HJT-1" not in refs(w1) and "WO:LX-T:DOC-77" not in refs(w1)
    assert {"hr:J-3", "ERP-HJT-2"} <= set(refs(w1)) and not next(t for t in w1 if t["external_ref"] == "hr:J-3")["hr_dispatched"]
    # E-2: J-2 and the ERP and the mode-B return task (matched by the ref the job push gives HR) on top; not J-1
    assert set(refs(w2)[:3]) == {"hr:J-2", "ERP-HJT-1", "RET-HJT-1"} and all(t["hr_dispatched"] for t in w2[:3])
    assert "hr:J-1" not in refs(w2) and "WO:LX-T:DOC-77" not in refs(w2)
    assert next(t for t in w2 if t["external_ref"] == "ERP-HJT-1")["hr_job_no"] == "J-50"
    # E-3: the work-order task (ref wms:…:ext:系统:单号) on top; none of the others HR gave to named people
    assert refs(w3)[0] == "WO:LX-T:DOC-77" and w3[0]["hr_dispatched"]
    assert set(refs(w3)) & {"hr:J-1", "hr:J-2", "ERP-HJT-1", "RET-HJT-1"} == set() and {"hr:J-3", "ERP-HJT-2"} <= set(refs(w3))
    # admins see everything, flagged, with the employee numbers HR named (never names); order unchanged
    admin = {t["external_ref"]: t for t in api("GET", "/api/v1/tasks")}
    assert admin["hr:J-2"]["hr_dispatched"] and admin["hr:J-2"]["hr_emp_nos"] == ["E-1", "E-2"] and not admin["hr:J-3"]["hr_dispatched"]
    # a client sees nothing in a hub warehouse (0.10: the client role is off; before, it saw its own tasks without flags)
    api("GET", "/api/v1/tasks", "cli", expect=401)


def test_workers_get_the_team_size_never_the_co_workers_numbers():
    """2.6: a worker's task list and transition answer carry hr_team_size / hr_mine instead of payload.hr_emp_nos."""
    w1 = {t["external_ref"]: t for t in listing("w1")}
    p = w1["hr:J-2"]["payload"]
    assert "hr_emp_nos" not in p and (p["hr_team_size"], p["hr_mine"]) == (2, True)
    assert (w1["hr:J-1"]["payload"]["hr_team_size"], w1["hr:J-1"]["payload"]["hr_mine"]) == (1, True)
    assert (w1["hr:J-3"]["payload"]["hr_team_size"], w1["hr:J-3"]["payload"]["hr_mine"]) == (0, False)
    assert "E-2" not in json.dumps(listing("w1")) and "hr_emp_nos" not in json.dumps(listing("w2"))
    assert "hr_emp_nos" not in json.dumps(listing("w3"))
    # admins keep the numbers HR named
    admin = {t["external_ref"]: t for t in api("GET", "/api/v1/tasks")}
    assert admin["hr:J-2"]["payload"]["hr_emp_nos"] == ["E-1", "E-2"] and "hr_team_size" not in admin["hr:J-2"]["payload"]
    # the answer of a worker's move: the same (a task of HR's that names E-1 and E-3, not on the dispatch list)
    with main.SessionLocal() as db:
        extra = main.WorkTask(tenant_id=STATE["tenant_id"], external_ref="hr:J-PRIV", client_code="", kind="service",
                              payload=json.dumps({"source": "hr_job", "hr_job_no": "J-PRIV", "title": "x", "hr_status": "open",
                                                  "work_package_code": None, "operation_code": None, "hr_emp_nos": ["E-1", "E-3"]}))
        db.add(extra)
        db.commit()
        extra_id = extra.id
    try:
        out = move("w1", "hr:J-PRIV", "accepted")
        assert "hr_emp_nos" not in out["payload"] and (out["payload"]["hr_team_size"], out["payload"]["hr_mine"]) == (2, True)
        assert "E-3" not in json.dumps(out)
    finally:
        with main.SessionLocal() as db:
            db.delete(db.get(main.WorkTask, extra_id))
            db.commit()


def test_only_the_named_people_can_move_a_dispatched_task():
    r = client.post(f"/api/v1/tasks/{task('ERP-HJT-1').id}/transition", headers=H["w1"], json={"status": "accepted", "note": ""})
    assert r.status_code == 403 and "不在派工名单里" in r.json()["detail"]  # no work package: refused by the dispatch list
    r = client.post(f"/api/v1/tasks/{task('hr:J-2').id}/transition", headers=H["w3"], json={"status": "accepted", "note": ""})
    assert r.status_code == 403 and "工号 E-3 不在派工名单里" in r.json()["detail"]  # work package WP-X: the gate matches hr:J-2
    with main.SessionLocal() as db:  # … and logs it like every gate refusal
        logged = db.scalar(select(WmsException).where(WmsException.tenant_id == STATE["tenant_id"],
                                                      WmsException.category == "qualification_refused", WmsException.ref_no == "hr:J-2"))
    assert logged is not None and "不在派工名单" in logged.message
    out = move("w2", "hr:J-2", "accepted")
    assert out["assigned_employee_no"] == "E-2"
    with main.SessionLocal() as db:  # the gate itself matches HR's own job by hr:{作业号}
        result = HS.gate(db, db.get(main.Tenant, STATE["tenant_id"]), "E-3", "WP-X", refs=["hr:J-2"])
    assert result["reason"] == "not_dispatched" and "J-2" in result["message"]


def test_hr_changes_follow_and_closed_jobs_are_cancelled_or_kept():
    move("w2", "hr:J-2", "in_progress")
    changed = [job("J-1", ["E-3"], title="卸柜 J-1（改）", due=DUE + timedelta(hours=2)), job("J-2", ["E-1"], package="WP-X", op="UNLOAD")]
    out = feed(snapshot(changed + [job("J-4", ["E-2"])]))
    assert out["hr_jobs"]["created"] == 1 and out["hr_jobs"]["cancelled"] == 1 and out["hr_jobs"]["updated"] == 2, out
    one = task("hr:J-1")
    assert (one.assigned_employee_no, payload("hr:J-1")["title"], main.as_utc(one.due_at)) == ("E-3", "卸柜 J-1（改）", DUE + timedelta(hours=2))
    two = task("hr:J-2")  # taken already: the assignee stays, HR's list is updated
    assert (two.status, two.assigned_employee_no, payload("hr:J-2")["hr_emp_nos"]) == ("in_progress", "E-2", ["E-1"])
    three = task("hr:J-3")  # HR closed it, nobody had started: cancelled here too
    assert three.status == "cancelled" and payload("hr:J-3")["hr_closed"] is True
    # HR closes J-2, which is being worked on: kept, with an exception
    out = feed(snapshot([job("J-1", ["E-3"], title="卸柜 J-1（改）", due=DUE + timedelta(hours=2)), job("J-4", ["E-2"])]))
    assert out["hr_jobs"]["kept_started"] == 1 and task("hr:J-2").status == "in_progress"
    with main.SessionLocal() as db:
        exc = db.scalars(select(WmsException).where(WmsException.tenant_id == STATE["tenant_id"], WmsException.category == "hr_job_closed",
                                                    WmsException.status == "open")).all()
    assert len(exc) == 1 and exc[0].message.startswith("HR 已关闭作业 J-2，WMS 任务已开工") and exc[0].client_code == ""
    api("GET", "/api/v2/exceptions", "cli", expect=401)  # 0.10: no client portal in a hub warehouse at all
    # the worker finishes it: the exception resolves itself on the next round
    move("w2", "hr:J-2", "completed")
    feed(snapshot([job("J-1", ["E-3"], title="卸柜 J-1（改）", due=DUE + timedelta(hours=2)), job("J-4", ["E-2"])]))
    with main.SessionLocal() as db:
        assert db.scalar(select(WmsException.status).where(WmsException.tenant_id == STATE["tenant_id"],
                                                           WmsException.dedupe_key == "hr-job-closed:hr:J-2")) == "resolved"
    # HR opens J-3 again: the task cancelled with it comes back
    out = feed(snapshot([job("J-1", ["E-3"], title="卸柜 J-1（改）", due=DUE + timedelta(hours=2)), job("J-3"), job("J-4", ["E-2"])]))
    assert out["hr_jobs"]["reopened"] == 1 and task("hr:J-3").status == "released" and "hr_closed" not in payload("hr:J-3")


def test_hr_status_says_closed_once_hr_closes_the_job():
    current = [job("J-1", ["E-3"], title="卸柜 J-1（改）", due=DUE + timedelta(hours=2)), job("J-3"), job("J-4", ["E-2"])]
    feed(snapshot(current + [job("J-6", ["E-1"])]))
    assert payload("hr:J-6")["hr_status"] == "open"
    move("w1", "hr:J-6", "accepted")
    move("w1", "hr:J-6", "in_progress")
    out = feed(snapshot([current[0], current[2]]))  # HR closes J-3 (not started here) and J-6 (being worked on)
    assert out["hr_jobs"]["cancelled"] == 1 and out["hr_jobs"]["kept_started"] == 1
    assert task("hr:J-3").status == "cancelled" and payload("hr:J-3")["hr_status"] == "closed"
    assert task("hr:J-6").status == "in_progress" and payload("hr:J-6")["hr_status"] == "closed"
    stamp = task("hr:J-6").updated_at
    again = feed(snapshot([current[0], current[2]]))  # nothing new: the kept task is not rewritten every round
    assert again["hr_jobs"]["kept_started"] == 1 and task("hr:J-6").updated_at == stamp
    # HR opens J-3 again: its status follows HR again
    feed(snapshot(current))
    assert task("hr:J-3").status == "released" and payload("hr:J-3")["hr_status"] == "open"
    move("w1", "hr:J-6", "completed")
    feed(snapshot(current))
    assert task("hr:J-6").status == "completed"


def test_push_sends_hr_tasks_back_with_their_hr_ref(monkeypatch):
    jobs = push_refs()
    one = jobs["hr:J-1"]
    assert (one["title"], one["status"], one["op_code"]) == ("卸柜 J-1（改）", "open", "WMS_TASK")
    assert jobs["hr:J-2"]["status"] == "done" and jobs["hr:J-2"]["work_package_code"] == "WP-X" and jobs["hr:J-2"]["operation_code"] == "UNLOAD"
    assert f"wms:{WH}:task:{task('hr:J-1').id}" not in jobs  # never a second (wms:) job for HR's own one
    # a task cancelled because HR closed the job is not sent back
    feed(snapshot([job("J-1", ["E-3"], title="卸柜 J-1（改）", due=DUE + timedelta(hours=2)), job("J-4", ["E-2"])]))
    assert task("hr:J-3").status == "cancelled" and "hr:J-3" not in push_refs()
    # the push itself posts exactly these refs
    sent = []

    class Ok:
        status_code = 200

        def json(self):
            return {"created": 0, "updated": 1}

    monkeypatch.setattr(hrjobs, "_sent", {})
    monkeypatch.setattr(hrjobs.httpx, "post", lambda url, json, headers, timeout: sent.append((url, json)) or Ok())
    monkeypatch.delenv("HR_JOBS_URL", raising=False)
    with main.SessionLocal() as db:
        result = hrjobs.push_jobs(db, db.get(main.Tenant, STATE["tenant_id"]))
    assert result["sent"] >= 3 and sent[0][0] == "https://hr.example.com/api/v1/work-jobs/ingest"
    pushed = {j["external_ref"] for _, body in sent for j in body["jobs"]}
    assert {"hr:J-1", "hr:J-2", "hr:J-4"} <= pushed and "hr:J-3" not in pushed
    assert not any(r.startswith(f"wms:{WH}:task:") and r.endswith(task("hr:J-1").id) for r in pushed)
    # the PDA matching uses the same refs as the push
    with main.SessionLocal() as db:
        tenant = db.get(main.Tenant, STATE["tenant_id"])
        rows = [db.get(main.WorkTask, STATE[k]) for k in ("erp", "wo")] + [task("hr:J-1")]
        assert hrjobs.task_push_refs(db, tenant, rows) == {STATE["erp"]: f"wms:{WH}:task:{STATE['erp']}",
                                                           STATE["wo"]: hrjobs.hr_ref(WH, "LX-T", "DOC-77"), task("hr:J-1").id: "hr:J-1"}
        assert hrjobs.hr_job_ref(db, tenant, "task", task("hr:J-1")) == "hr:J-1"


def test_an_hr_ref_the_sync_did_not_create_is_left_alone():
    with main.SessionLocal() as db:  # an ERP task that happens to use an hr: reference
        db.add(main.WorkTask(tenant_id=STATE["tenant_id"], external_ref="hr:J-9", kind="inbound", client_code="OWN-H",
                             payload=json.dumps({"note": "ERP"})))
        db.commit()
    out = feed(snapshot([job("J-1", ["E-3"], title="卸柜 J-1（改）", due=DUE + timedelta(hours=2)), job("J-4", ["E-2"]), job("J-9", ["E-1"])]))
    assert out["hr_jobs"]["conflicts"] == 1
    erp = task("hr:J-9")
    assert (erp.kind, erp.client_code, erp.assigned_employee_no, json.loads(erp.payload)) == ("inbound", "OWN-H", "", {"note": "ERP"})
    with main.SessionLocal() as db:
        assert db.scalar(select(WmsException).where(WmsException.tenant_id == STATE["tenant_id"],
                                                    WmsException.dedupe_key == "hr-job-conflict:hr:J-9")) is not None
    jobs = push_refs()  # pushed as an ordinary WMS task, never as HR's job J-9
    assert "hr:J-9" not in jobs and f"wms:{WH}:task:{erp.id}" in jobs
    # and HR dropping J-9 does not cancel the ERP task
    feed(snapshot([job("J-1", ["E-3"], title="卸柜 J-1（改）", due=DUE + timedelta(hours=2)), job("J-4", ["E-2"])]))
    assert task("hr:J-9").status == "released"


def test_stale_snapshot_no_key_and_stock_mode_change_nothing():
    current = [job("J-1", ["E-3"], title="卸柜 J-1（改）", due=DUE + timedelta(hours=2)), job("J-4", ["E-2"])]
    feed(snapshot(current))
    # stale (HR unreachable for 7 hours): even a list without J-4 cancels nothing
    with main.SessionLocal() as db:
        snap = HS.current_snapshot(db, STATE["tenant_id"])
        data = json.loads(snap.payload_json)
        data["hr_jobs"] = current[:1]
        snap.payload_json, snap.confirmed_at = json.dumps(data), datetime.now(timezone.utc) - timedelta(hours=7)
        HS._CACHE.pop(STATE["tenant_id"], None)
        db.commit()
        assert HS.apply_hr_jobs(db, db.get(main.Tenant, STATE["tenant_id"])) == {"status": "stale"}
        db.commit()
    assert task("hr:J-4").status == "released"
    # an older HR (no hr_jobs key): nothing is created or cancelled
    out = feed(snapshot(None))
    assert out["hr_jobs"] == {"status": "no_hr_jobs"} and task("hr:J-4").status == "released"
    # a stock warehouse never takes HR jobs
    with main.SessionLocal() as db:
        db.get(main.Tenant, STATE["tenant_id"]).wms_mode = "stock"
        db.commit()
    out = feed(snapshot([job("J-77", ["E-1"])]))
    assert out["hr_jobs"]["status"] == "skipped" and task("hr:J-77") is None and task("hr:J-4").status == "released"
    with main.SessionLocal() as db:
        db.get(main.Tenant, STATE["tenant_id"]).wms_mode = "hub"
        db.commit()


def test_only_agreed_hr_job_fields_are_kept():
    raw = [{**job("J-60", ["E-1", "E-1", ""]), "customer_name": "Endkunde GmbH", "address": "Hauptstr. 1", "sku": "SKU-1"},
           {"job_no": "", "ref": "wms:x"}, "junk", job("J-60")]
    kept, dropped = HS.clean_hr_jobs(raw)
    assert dropped == 3 and len(kept) == 1
    assert set(kept[0]) == {"ref", "job_no", "title", "status", "work_package_code", "operation_code", "emp_nos", "due_at"}
    assert kept[0]["emp_nos"] == ["E-1"] and "Endkunde" not in json.dumps(kept, ensure_ascii=False)
    assert HS.clean_hr_jobs({"J-1": 1}) == (None, 1) and HS.clean_hr_jobs(None) == (None, 0)


def test_a_snapshot_without_the_hr_jobs_key_leaves_every_task_untouched():
    """HR omits hr_jobs for a warehouse whose mode takes no HR jobs (and an older HR never sends it): the tasks made from
    HR's jobs stay exactly as they are — nothing cancelled, nothing rewritten, hr_status not touched."""
    feed(snapshot([job("J-1", ["E-3"], title="卸柜 J-1（改）", due=DUE + timedelta(hours=2)), job("J-4", ["E-2"])]))

    def hr_tasks():
        with main.SessionLocal() as db:
            rows = db.scalars(select(main.WorkTask).where(main.WorkTask.tenant_id == STATE["tenant_id"],
                                                          main.WorkTask.external_ref.like("hr:%"))).all()
            return {t.external_ref: (t.status, t.payload, t.assigned_employee_no, t.updated_at) for t in rows}

    before = hr_tasks()
    assert before["hr:J-4"][0] == "released" and before["hr:J-1"][0] == "released"
    for _ in range(2):
        out = feed(snapshot(None, dispatch=[]))
        assert out["hr_jobs"] == {"status": "no_hr_jobs"} and "hr_jobs" not in out["counts"]
        assert hr_tasks() == before
    with main.SessionLocal() as db:
        assert HS.apply_hr_jobs(db, db.get(main.Tenant, STATE["tenant_id"])) == {"status": "no_hr_jobs"}
    assert hr_tasks() == before
