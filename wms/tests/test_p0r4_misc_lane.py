"""阶段 0 第四轮（复查 R3-P7）：F-I2 的规范化匹配只在本仓没有别的在用账号正好用那种写法时才把别的写法当成本人。
yb-2026-555 和 YB-2026-555 是两个人（HR 的「工号写法清单」把这种撞号留给人工处理）时，两边都按原写法分开：任务列表里
看不到对方的任务，接对方的任务 → 403，并开一条 'hr_roster' 异常（只写工号，不写姓名）。只有一个账号时，别的写法照旧是他本人。
撞号的测试在 HEAD 33382e9 上失败（Anna 看得到并能接 Bert 的任务）、改完通过。"""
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
from ext.models import WmsException  # noqa: E402

SLUG = "p0r4-misc-wh"
WH = "PM4"
KEY = "ybk_" + "m" * 40
STATE: dict = {}


def setup_module():
    main.Base.metadata.create_all(main.engine)
    main.ensure_added_columns()
    with main.SessionLocal() as db:
        tenant = db.scalar(select(main.Tenant).where(main.Tenant.slug == SLUG))
        if tenant is None:
            tenant = main.Tenant(slug=SLUG, name="Misc lane WH", erp_warehouse_code=WH, wms_mode="labour")
            db.add(tenant)
            db.flush()
        tenant.hr_url, tenant.erp_key_ciphertext = "https://hr.example.com", main.encrypt_key(KEY)
        db.commit()
        STATE["tenant_id"] = tenant.id


def teardown_module():
    """Unpair again (/api/v1/instance picks the first tenant with an HR address in other test files)."""
    with main.SessionLocal() as db:
        tenant = db.get(main.Tenant, STATE["tenant_id"])
        tenant.hr_url, tenant.erp_key_ciphertext = "", ""
        db.commit()


def entry(emp, name, hr_id):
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


def task(ref):
    with main.SessionLocal() as db:
        return db.scalar(select(main.WorkTask).where(main.WorkTask.tenant_id == STATE["tenant_id"],
                                                     main.WorkTask.external_ref == ref))


def tasks_of(user, status=""):
    with main.SessionLocal() as db:
        return sorted(t["external_ref"] for t in main.list_tasks(status_filter=status, user=user, db=db))


def accept(user, ref):
    with main.SessionLocal() as db:
        return main.transition_task(task(ref).id, main.TaskTransitionIn(status="accepted"), user=db.get(main.User, user.id), db=db)


def collisions():
    with main.SessionLocal() as db:
        return db.scalars(select(WmsException).where(WmsException.tenant_id == STATE["tenant_id"],
                                                     WmsException.category == "hr_roster",
                                                     WmsException.dedupe_key.like("hr-roster-spelling:%"))).all()


def test_r3p7_two_people_whose_numbers_differ_only_in_spelling_stay_apart():
    """R3-P7（检查员探针 probe_wms_collide）：the roster has yb-2026-555 (Anna, HR user 401) and YB-2026-555 (Bert, HR user
    402) — two people. Bert's task is neither in Anna's list nor hers to accept (403), and the other way round; a task
    under a third spelling (full width) could be either's, so it is nobody's by spelling; one 'hr_roster' exception names
    both spellings and no name. On HEAD Anna saw bulk:555b and accepted it."""
    feed([entry("yb-2026-555", "Anna A.", 401), entry("YB-2026-555", "Bert B.", 402), entry("YB-2026-777", "Ka Y.", 403)])
    anna, bert = account(401), account(402)
    assert (anna.employee_no, bert.employee_no) == ("yb-2026-555", "YB-2026-555") and anna.active and bert.active
    add_task("bulk:555a", "yb-2026-555")      # Anna's
    add_task("bulk:555b", "YB-2026-555")      # Bert's
    add_task("bulk:555c", "ＹＢ－２０２６－５５５")   # a third spelling nobody's account has: ambiguous, so nobody's by spelling
    add_task("bulk:free", "")
    assert tasks_of(anna) == ["bulk:555a", "bulk:free"]
    assert tasks_of(bert) == ["bulk:555b", "bulk:free"]
    assert "bulk:555b" not in tasks_of(anna, "released") and "bulk:555a" not in tasks_of(bert, "released")
    with pytest.raises(HTTPException) as refused:
        accept(anna, "bulk:555b")
    assert refused.value.status_code == 403
    for user, ref in ((bert, "bulk:555a"), (anna, "bulk:555c"), (bert, "bulk:555c")):
        with pytest.raises(HTTPException) as refused_too:
            accept(user, ref)
        assert refused_too.value.status_code == 403, ref
    assert [task(r).status for r in ("bulk:555a", "bulk:555b", "bulk:555c")] == ["released"] * 3
    assert (task("bulk:555a").assigned_employee_no, task("bulk:555b").assigned_employee_no) == ("yb-2026-555", "YB-2026-555")
    # each takes their own task as before
    assert accept(anna, "bulk:555a")["status"] == "accepted"
    assert accept(bert, "bulk:555b")["status"] == "accepted"
    rows = collisions()
    assert len(rows) == 1, [r.message for r in rows]          # polled many times, raised once
    row = rows[0]
    assert row.status == "open" and row.ref_no == "YB-2026-555"
    assert "yb-2026-555" in row.message and "YB-2026-555" in row.message and "工号写法清单" in row.message
    assert "Anna" not in row.message and "Bert" not in row.message


def test_r3p7_resolved_collision_reopens_while_both_accounts_are_on():
    """An admin closing the exception without fixing the numbers: the next list or accept attempt opens it again."""
    rows = collisions()
    assert rows, "runs after the collision test"
    with main.SessionLocal() as db:
        row = db.get(WmsException, rows[0].id)
        row.status, row.resolution = "resolved", "看过了"
        db.commit()
    add_task("bulk:555d", "YB-2026-555")
    assert "bulk:555d" not in tasks_of(account(401))
    assert [r.status for r in collisions()] == ["open"]


def test_r3p7_one_account_still_matches_its_other_spellings():
    """F-I2 unchanged where there is no collision: Ka (YB-2026-777) is the only account of that number here, so a task
    under yb-2026-777 is in his list and his to accept; no exception for him."""
    ka = account(403)
    add_task("bulk:777a", "yb-2026-777")
    assert "bulk:777a" in tasks_of(ka) and "bulk:777a" in tasks_of(ka, "released")
    assert accept(ka, "bulk:777a")["status"] == "accepted"
    assert all("777" not in r.dedupe_key for r in collisions())


def test_r3p7_a_switched_off_account_does_not_block_the_other_spelling():
    """Only an ACTIVE other account blocks: Cleo's old local account under yb-2026-888 was switched off by an admin before
    the roster gave her YB-2026-888; a task an import still wrote as yb-2026-888 is hers (F-I2), no exception."""
    feed([entry("yb-2026-555", "Anna A.", 401), entry("YB-2026-555", "Bert B.", 402), entry("YB-2026-777", "Ka Y.", 403),
          entry("YB-2026-888", "Cleo C.", 404)])
    with main.SessionLocal() as db:
        db.add(main.User(tenant_id=STATE["tenant_id"], username=f"cleo-old-{uuid.uuid4().hex[:6]}", display_name="Cleo C.",
                         password_hash=main.unusable_password_hash(), role="worker", employee_no="yb-2026-888", active=False,
                         deactivated_by="admin"))
        db.commit()
    cleo = account(404)
    add_task("bulk:888a", "yb-2026-888")
    assert "bulk:888a" in tasks_of(cleo)
    assert accept(cleo, "bulk:888a")["status"] == "accepted"
    assert all("888" not in r.dedupe_key for r in collisions())
