"""阶段 0 复查（p0b2f）F-I2：HR 只改了员工工号的写法（yb-2026-099 → YB-2026-099，同一个号），名单按 HR 账号接管原账号以后，
这个人在 WMS 里没做完的任务和工单跟着换成新写法（同一个事务）；任务列表和「指派给别人」的门禁按规范化以后的工号比，
别的写法也认得是他本人。换成另一个号不跟着改。每个测试在 HEAD ebcb54c 上失败、修正后通过（工号规范化的测试数据和 HR 的
NormalizeTests 一样）。"""
import os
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

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from sqlalchemy import select  # noqa: E402

import main  # noqa: E402
from ext import hrsync as HS  # noqa: E402
from ext.models import ExternalSystem, WorkOrder  # noqa: E402

SLUG = "p0r3-ingest-wh"
WH = "PI1"
KEY = "ybk_" + "i" * 40
STATE: dict = {}


def setup_module():
    main.Base.metadata.create_all(main.engine)
    main.ensure_added_columns()
    with main.SessionLocal() as db:
        tenant = db.scalar(select(main.Tenant).where(main.Tenant.slug == SLUG))
        if tenant is None:
            tenant = main.Tenant(slug=SLUG, name="Ingest lane WH", erp_warehouse_code=WH, wms_mode="labour")
            db.add(tenant)
            db.flush()
        tenant.hr_url, tenant.erp_key_ciphertext = "https://hr.example.com", main.encrypt_key(KEY)
        system = ExternalSystem(tenant_id=tenant.id, code=f"ERP-{uuid.uuid4().hex[:6]}", name="Owner ERP")
        db.add(system)
        db.commit()
        STATE["tenant_id"], STATE["system_id"] = tenant.id, system.id


def teardown_module():
    """Unpair again (/api/v1/instance picks the first tenant with an HR address in other test files)."""
    with main.SessionLocal() as db:
        tenant = db.get(main.Tenant, STATE["tenant_id"])
        tenant.hr_url, tenant.erp_key_ciphertext = "", ""
        db.commit()


def entry(emp, name, hr_id=None):
    return {"emp_no": emp, "display_name": name, "hr_user_id": hr_id, "role": "worker"}


def feed(roster):
    """HR's snapshot of today with this roster, stored as a pull does, then the phase-2 steps of the round."""
    snap = {"version": uuid.uuid4().hex[:32], "generated_at": datetime.now(timezone.utc).isoformat(), "schema": 1,
            "warehouse_code": WH, "day": HS.local_day().isoformat(), "work_packages": [], "mappings": [],
            "qualifications": {}, "dispatch": [], "skill_names": {}, "roster": roster}
    with main.SessionLocal() as db:
        tenant = db.get(main.Tenant, STATE["tenant_id"])
        HS.store_snapshot(db, tenant, snap)
        db.commit()
        return HS.apply_phase2(db, tenant)


def account(hr_id):
    with main.SessionLocal() as db:
        return db.scalar(select(main.User).where(main.User.tenant_id == STATE["tenant_id"], main.User.hr_user_id == str(hr_id)))


def add_task(ref, assignee, status="released"):
    with main.SessionLocal() as db:
        db.add(main.WorkTask(tenant_id=STATE["tenant_id"], external_ref=ref, kind="service", status=status,
                             assigned_employee_no=assignee))
        db.commit()


def add_order(doc, requested, status):
    with main.SessionLocal() as db:
        db.add(WorkOrder(tenant_id=STATE["tenant_id"], external_system_id=STATE["system_id"], external_doc_no=doc,
                         task_type="vas", delivery_model="aueg", requested_employee_no=requested, status=status))
        db.commit()


def tasks_of(user, status=""):
    with main.SessionLocal() as db:
        return sorted(t["external_ref"] for t in main.list_tasks(status_filter=status, user=user, db=db))


def task(ref):
    with main.SessionLocal() as db:
        return db.scalar(select(main.WorkTask).where(main.WorkTask.tenant_id == STATE["tenant_id"],
                                                     main.WorkTask.external_ref == ref))


def order(doc):
    with main.SessionLocal() as db:
        return db.scalar(select(WorkOrder).where(WorkOrder.tenant_id == STATE["tenant_id"], WorkOrder.external_doc_no == doc))


def test_normalisation_is_hrs():
    """The vectors of HR's NormalizeTests (backend/tests/test_p0_ingest_emp_no.py)."""
    for raw in ("yb-2026-012", "YB-2026-012", "ＹＢ－２０２６－０１２", " yb – 2026 — 012 ", "yb- 2026−012​",
                "Yb-2026-012\t", "yb‐2026‑012"):
        assert HS.normalize_emp_no(raw) == "YB-2026-012", repr(raw)
    assert HS.normalize_emp_no(None) == "" and HS.normalize_emp_no("   ") == ""
    assert HS.normalize_emp_no("emp-001") == "EMP-001"
    assert HS.same_employee_no("yb-2026-012", "ＹＢ－２０２６－０１２") and not HS.same_employee_no("", "")
    assert not HS.same_employee_no("YB-2026-012", "YB-2026-013")


def test_spelling_fix_moves_the_open_work_of_the_person():
    """F-I2（检查员探针 probe_wms_spelling_tasks）：the worker has an accepted HR task, an in-progress bulk task, a task in
    exception and an aueg work order under yb-2026-099. HR fixes the spelling; the roster (same HR user id) keeps the
    account and its open work moves to YB-2026-099 in the same round — on HEAD the PDA list was empty afterwards."""
    feed([entry("yb-2026-099", "Lo W.", 301)])
    before = account(301)
    assert before.employee_no == "yb-2026-099"
    add_task("hr:job:1", "yb-2026-099", "accepted")
    add_task("bulk:7", "yb-2026-099", "in_progress")
    add_task("wo:3", "yb-2026-099", "exception")
    add_task("old:1", "yb-2026-099", "completed")      # history: kept as it was
    add_task("other:1", "YB-2026-100", "released")     # another person's
    # an aueg order released to the floor (an order still before release is re-mapped from the snapshot every round;
    # without a mapping in this test snapshot that drops its assignee — not what is tested here)
    add_order("WO-99-A", "yb-2026-099", "released")
    add_order("WO-99-B", "yb-2026-099", "done")
    assert tasks_of(before) == ["bulk:7", "hr:job:1", "old:1", "wo:3"]
    out = feed([entry("YB-2026-099", "Lo W.", 301)])
    after = account(301)
    assert (after.id, after.employee_no) == (before.id, "YB-2026-099")
    assert (out["roster"]["respelled_tasks"], out["roster"]["respelled_work_orders"]) == (3, 1)
    assert [task(r).assigned_employee_no for r in ("hr:job:1", "bulk:7", "wo:3")] == ["YB-2026-099"] * 3
    assert (task("old:1").assigned_employee_no, task("other:1").assigned_employee_no) == ("yb-2026-099", "YB-2026-100")
    assert (order("WO-99-A").requested_employee_no, order("WO-99-B").requested_employee_no) == ("YB-2026-099", "yb-2026-099")
    assert tasks_of(after) == ["bulk:7", "hr:job:1", "wo:3"]
    # the next round changes nothing more
    again = feed([entry("YB-2026-099", "Lo W.", 301)])
    assert (again["roster"]["respelled_tasks"], again["roster"]["respelled_work_orders"]) == (0, 0)


def test_another_number_is_not_re_pointed():
    """HR moved the HR login to a different number (not a spelling): the old number's open tasks stay where they were."""
    feed([entry("YB-2026-050", "Mo X.", 302)])
    add_task("hr:job:50", "YB-2026-050", "accepted")
    out = feed([entry("YB-2026-051", "Mo X.", 302)])
    assert account(302).employee_no == "YB-2026-051" and out["roster"]["respelled_tasks"] == 0
    assert task("hr:job:50").assigned_employee_no == "YB-2026-050"
    assert "hr:job:50" not in tasks_of(account(302))


def test_list_and_gate_compare_normalised_numbers():
    """A task assigned under another spelling of the worker's own number (an import file in lower case, full width) is
    in their list and they may take it; a task of another number is neither listed nor theirs to take (403)."""
    feed([entry("YB-2026-077", "Ka Y.", 303)])
    worker = account(303)
    add_task("bulk:77a", "yb-2026-077")
    add_task("bulk:77b", "ＹＢ－２０２６－０７７")
    add_task("bulk:78", "YB-2026-078")
    assert {"bulk:77a", "bulk:77b"} <= set(tasks_of(worker)) and "bulk:78" not in tasks_of(worker)
    assert {"bulk:77a", "bulk:77b"} <= set(tasks_of(worker, "released"))
    with main.SessionLocal() as db:
        user = db.get(main.User, worker.id)
        row = main.transition_task(task("bulk:77a").id, main.TaskTransitionIn(status="accepted"), user=user, db=db)
        assert row["status"] == "accepted"
        with pytest.raises(HTTPException) as refused:
            main.transition_task(task("bulk:78").id, main.TaskTransitionIn(status="accepted"), user=user, db=db)
        assert refused.value.status_code == 403
    assert task("bulk:77a").status == "accepted" and task("bulk:78").status == "released"
