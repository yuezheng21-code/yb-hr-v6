"""TEST 联通演示：HR 仓库 SEGEN ↔ segen WMS — one warehouse, one client contract, two work packages, five people and one
job, plus the WMS registration (客户仓 WMS, 手工对接) of that warehouse, so the HR ↔ WMS flows can be tried for real.

Environment (on HR; none of it is secret):
  LINK_DEMO          a value such as 2026-11-04: set up once per distinct value
  LINK_DEMO_WMS_URL  address of the WMS (https://…, http only for localhost)
  LINK_DEMO_TENANT   that WMS's warehouse code (default segen-demo-warehouse)

No key and no password is made here that anyone could use:
· the WMS registration gets a random sign-on secret nobody knows and no push key; the admin pairs it the normal way —
  客户仓 WMS › 生成对接码 here, then 系统设置 › 对接 HR 系统 › 粘贴 › 连接 in the WMS — which issues the real keys;
· the five TEST logins get a password hash nobody knows; the admin sets the passwords in 行政 › 用户管理 › 重置密码 (on the row).

Records are created once by their natural key (code / number / username) and never overwritten. Everything is called
TEST, so a later 清理 (PURGE_TEST_DATA) removes it like any other data. Off by default; never raises."""
from __future__ import annotations

import json
import os
import secrets
from datetime import date, datetime, time, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

ENV, ENV_URL, ENV_TENANT = "LINK_DEMO", "LINK_DEMO_WMS_URL", "LINK_DEMO_TENANT"
DEFAULT_TENANT = "segen-demo-warehouse"
MARKER_KEY = "link_demo"
WAREHOUSE = "SEGEN"
CUSTOMER = "TEST 演示甲方 GmbH"
CONTRACT_NO = "TEST-SEGEN-001"
PACKAGES = (   # package_no, name, operation code
    ("TEST-SG-TEMU", "TEST 电商订单分拣打包（TEMU 类）", "TEMU_SORT"),
    ("TEST-SG-CNT", "TEST 集装箱卸柜（40GP/HC）", "CNT_U40"),
)
PEOPLE = (     # emp_no, name, username (letters and digits only, services/login_id), role, badge
    ("TEST-SG-001", "TEST 王驻仓", "sgmanager", "warehouse_manager", "SG001"),
    ("TEST-SG-002", "TEST 李组长", "sgleader", "team_leader", "SG002"),
    ("TEST-SG-003", "TEST 工人 Anna", "sgworker1", "worker", "SG003"),
    ("TEST-SG-004", "TEST 工人 Ben", "sgworker2", "worker", "SG004"),
    ("TEST-SG-005", "TEST 工人 Cem", "sgworker3", "worker", "SG005"),
)
# set up on 2026-11-04 with an underscore; renamed on the next boot (passwords and everything else stay)
OLD_USERNAMES = {"sg_manager": "sgmanager", "sg_leader": "sgleader", "sg_worker1": "sgworker1",
                 "sg_worker2": "sgworker2", "sg_worker3": "sgworker3"}
JOB_NO = "TEST-SG-JOB-1"
BERLIN = ZoneInfo("Europe/Berlin")


def _get_or_add(db: Session, model, where: dict, **values):
    row = db.scalar(select(model).filter_by(**where))
    if row is None:
        row = model(**where, **values)
        db.add(row)
        db.flush()
    return row


def _records(db: Session, today: date) -> dict:
    from backend.models.domain import (CustomerContract, CustomerWarehouseLink, StaffScopeAssignment, WorkAssignment,
                                       WorkPackage)
    from backend.models.employee import Employee
    from backend.models.finance import Customer
    from backend.models.operation import OperationType
    from backend.models.user import User
    from backend.models.warehouse import Warehouse
    from backend.models.work_job import WorkJob, WorkJobMember
    from backend.seed.init_data import _hash

    start = today - timedelta(days=30)
    _get_or_add(db, Warehouse, {"code": WAREHOUSE}, name="TEST Segen 演示仓", zone="TEST", biz_line="TEST",
                address="TEST Musterstraße 1, 45127 Essen", latitude=51.4556, longitude=7.0116, clock_radius_m=300,
                status="active", wms_mode="hub")
    customer = _get_or_add(db, Customer, {"name": CUSTOMER})
    _get_or_add(db, CustomerWarehouseLink, {"customer_id": customer.id, "warehouse_code": WAREHOUSE})
    contract = _get_or_add(db, CustomerContract, {"contract_no": CONTRACT_NO}, customer_id=customer.id,
                           title="TEST 仓内作业承揽（演示）", delivery_model="werkvertrag", effective_from=start)
    packages = {}
    for package_no, name, op_code in PACKAGES:
        packages[op_code] = _get_or_add(db, WorkPackage, {"package_no": package_no}, customer_contract_id=contract.id,
                                        customer_id=customer.id, warehouse_code=WAREHOUSE, name=name,
                                        delivery_model="werkvertrag", effective_from=start, status="active")
    people = {}
    for emp_no, name, username, role, badge in PEOPLE:
        user = _get_or_add(db, User, {"username": username}, password_hash=_hash(secrets.token_urlsafe(32)),
                           display_name=name, role=role, account_category="employee", is_active=True,
                           bound_warehouse=WAREHOUSE if role in ("warehouse_manager", "team_leader") else None)
        employee = _get_or_add(db, Employee, {"emp_no": emp_no}, name=name, status="active", source_type="own",
                               primary_warehouse=WAREHOUSE, user_id=user.id, badge_code=badge, join_date=start,
                               position={"warehouse_manager": "驻仓经理", "team_leader": "组长"}.get(role, "仓库作业员"),
                               notes="TEST 联通演示（HR ↔ segen WMS）")
        people[username] = (user, employee)
    sort_pkg = packages["TEMU_SORT"]
    for username in ("sgleader", "sgworker1", "sgworker2", "sgworker3"):
        _get_or_add(db, WorkAssignment, {"employee_id": people[username][1].id, "work_package_id": sort_pkg.id},
                    warehouse_code=WAREHOUSE, effective_from=start, status="active")
    _get_or_add(db, StaffScopeAssignment, {"user_id": people["sgleader"][0].id, "staff_role": "team_leader",
                                           "scope_type": "work_package", "work_package_id": sort_pkg.id},
                effective_from=start, status="active")
    _get_or_add(db, StaffScopeAssignment, {"user_id": people["sgmanager"][0].id, "staff_role": "warehouse_manager",
                                           "scope_type": "warehouse", "warehouse_code": WAREHOUSE},
                effective_from=start, status="active")
    op = db.scalar(select(OperationType).where(OperationType.code == "TEMU_SORT"))
    due = datetime.combine(today, time(18, 0), tzinfo=BERLIN).astimezone(timezone.utc).replace(tzinfo=None)
    job = db.scalar(select(WorkJob).where(WorkJob.job_no == JOB_NO))
    if job is None:
        job = WorkJob(job_no=JOB_NO, warehouse_code=WAREHOUSE, client=CUSTOMER, title="TEST 今日电商订单分拣打包波次",
                      operation_type_id=op.id if op else None, op_label=op.name if op else "", work_package_id=sort_pkg.id,
                      status="open", source="manual", planned_qty=400, unit="件", due_at=due, created_by="TEST 联通演示")
        db.add(job)
        db.flush()
        for username in ("sgworker1", "sgworker2"):
            db.add(WorkJobMember(job_id=job.id, employee_id=people[username][1].id))
    return {"people": len(people), "packages": len(packages), "job": job.job_no}


def _registration(db: Session, wms_url: str, tenant_slug: str) -> int:
    """The 客户仓 WMS row (手工对接) of the demo warehouse; until 生成对接码 its sign-on secret is random and unknown."""
    from backend.models.wms_link import WmsInstance
    from backend.routers import wms_links as wl

    inst = db.scalar(select(WmsInstance).where(WmsInstance.warehouse_code == WAREHOUSE, WmsInstance.tenant_slug == tenant_slug))
    if inst is None:
        inst = WmsInstance(name="", base_url="", tenant_slug="", secret_cipher="", created_by="TEST 联通演示")
        db.add(inst)
        wl._apply(db, inst, wl.InstanceIn(name=f"TEST Segen 演示仓 · {WAREHOUSE}", warehouse_code=WAREHOUSE, base_url=wms_url,
                                          tenant_slug=tenant_slug, secret=secrets.token_urlsafe(48), active=True,
                                          notes="TEST 联通演示：请点「生成对接码」，粘贴到 WMS「系统设置 › 对接 HR 系统」"))
        db.flush()
    return inst.id


def rename_old_usernames(db: Session) -> int:
    """sg_worker1 → sgworker1 …: only while the new name is free; the account (password, links) stays the same."""
    from backend.models.user import User
    renamed = 0
    for old, new in OLD_USERNAMES.items():
        user = db.scalar(select(User).where(User.username == old))
        if user is not None and db.scalar(select(User.id).where(User.username == new)) is None:
            user.username = new
            renamed += 1
    if renamed:
        db.flush()   # the boot session does not autoflush: _records must find the renamed accounts by their new name
    return renamed


def run(db: Session, value: str, wms_url: str, tenant_slug: str = DEFAULT_TENANT,
        today: Optional[date] = None) -> Optional[dict]:
    """Create the demo records and the WMS registration (caller commits). None when this value was set up already."""
    from backend.models.audit_log import AuditLog
    from backend.models.system_setting import SystemSetting
    from backend.services.access import business_date

    rename_old_usernames(db)
    wms_url, tenant_slug = (wms_url or "").strip().rstrip("/"), (tenant_slug or DEFAULT_TENANT).strip().lower()
    marker = db.get(SystemSetting, MARKER_KEY)
    if marker is not None and json.loads(marker.value or "{}").get("value") == value:
        return None
    if not wms_url:
        raise ValueError(f"{ENV_URL} is not set")
    made = _records(db, today or business_date())
    instance_id = _registration(db, wms_url, tenant_slug)
    payload = json.dumps({"value": value, "at": datetime.utcnow().replace(microsecond=0).isoformat() + "Z",
                          "wms_url": wms_url, "tenant_slug": tenant_slug}, ensure_ascii=False)
    if marker is None:
        db.add(SystemSetting(key=MARKER_KEY, value=payload, updated_by="TEST 联通演示", updated_at=datetime.utcnow()))
    else:
        marker.value, marker.updated_by, marker.updated_at = payload, "TEST 联通演示", datetime.utcnow()
    db.add(AuditLog(username="system", user_display="TEST 联通演示", action="link_demo", target_table="wms_instances",
                    target_id=str(instance_id),
                    detail=(f"TEST 联通演示：仓库 {WAREHOUSE} → {wms_url}（WMS 仓 {tenant_slug}），{made['people']} 人、"
                            f"{made['packages']} 个工作包、派工 {made['job']}；对接码和帐号密码由管理员在界面里生成 / 设置")[:1000]))
    return {**made, "instance_id": instance_id, "wms_url": wms_url, "tenant_slug": tenant_slug}


def run_on_boot(session_factory) -> Optional[dict]:
    value = os.environ.get(ENV, "").strip()
    if not value:
        return None
    try:
        with session_factory() as db:
            result = run(db, value, os.environ.get(ENV_URL, ""), os.environ.get(ENV_TENANT, "") or DEFAULT_TENANT)
            db.commit()
        if result is None:
            print(f"🔗 TEST 联通演示 {value!r} already set up (TEST logins: sgmanager / sgleader / sgworker1-3); "
                  f"remove {ENV} when no longer needed")
        else:
            print(f"🔗 TEST 联通演示 ready: warehouse {WAREHOUSE} → {result['wms_url']} (WMS warehouse {result['tenant_slug']}), "
                  f"{result['people']} people, job {result['job']}. Next: 生成对接码 in HR, paste it in the WMS, set the "
                  f"TEST passwords in 行政 › 用户管理 › 重置密码")
        return result
    except Exception as exc:   # rolled back: nothing changed
        print(f"❌ TEST 联通演示 not set up: {type(exc).__name__}: {str(exc)[:300]}")
        return None
