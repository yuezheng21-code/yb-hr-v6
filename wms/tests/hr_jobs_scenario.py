"""Acceptance scenario (docs/WMS作业中枢与仓库方系统对接方案.md 七 P0): a return work order from a warehouse owner's file,
mapped by HR's mapping snapshot (work package + SOP revision), accepted and released in the WMS; prints the jobs the
WMS pushes to HR (ext.hrjobs.job_snapshot) as JSON.

    python tests/hr_jobs_scenario.py '{"work_package_code": "WP-1", "sop_revision": {...}, "warehouse_code": "W1"}'

Run from wms/ by backend/tests/test_ingest_package_sop.py (WMS job payload → HR ingest → WorkJob)."""
from __future__ import annotations

import json
import os
import sys

SLUG = "jobs-hr-scenario"
PASSWORD = "Password-123456!"
CSV = ("单号,单据类型,货主,作业类型,截止时间,SKU,序列号,数量,收件人姓名,作业要求\n"
       "RMA-ACC-1,return,OWN-ACC,退货鉴定,2099-12-31,ACC-SKU-1,SN-ACC-1,2,Erika Muster,按 A-D 分级\n"
       "RMA-ACC-1,,,,,ACC-SKU-2,,1,Erika Muster,\n")


def run(client, main, args: dict) -> dict:
    from sqlalchemy import select
    from ext import hrjobs, workorders
    from ext.models import Client
    main.Base.metadata.create_all(main.engine)
    with main.SessionLocal() as db:
        tenant = main.Tenant(slug=SLUG, name="Jobs → HR", erp_warehouse_code=args["warehouse_code"])
        db.add(tenant)
        db.flush()
        db.add(main.User(tenant_id=tenant.id, username="admin", display_name="admin", role="admin", password_hash=main.pwd.hash(PASSWORD)))
        db.add(Client(tenant_id=tenant.id, code="OWN-ACC", name="Owner"))
        db.add_all([main.SKU(tenant_id=tenant.id, sku=s, title=s, client_code="OWN-ACC") for s in ("ACC-SKU-1", "ACC-SKU-2")])
        db.commit()
        tenant_id = tenant.id
    r = client.post("/api/v1/auth/login", json={"tenant_slug": SLUG, "username": "admin", "password": PASSWORD})
    headers = {"Authorization": "Bearer " + r.json()["access_token"]}
    system = client.post("/api/v2/external-systems", headers=headers,
                         json={"code": "LX", "name": "Owner WMS", "system_type": "lingxing"}).json()
    with main.SessionLocal() as db:  # HR's mapping snapshot (downlink P0-8)
        workorders.apply_hr_mapping_snapshot(db, tenant_id, [{
            "external_system_code": "LX", "external_doc_type": "return", "task_type": "return_inspection", "owner_code": "OWN-ACC",
            "work_package_code": args["work_package_code"], "operation_code": args.get("operation_code") or "",
            "delivery_model": "werkvertrag", "release_target": "return", "sop_revision": args["sop_revision"]}], "hr-1")
        db.commit()
    for _ in range(2):  # the same file twice: one order
        out = client.post("/api/v2/work-orders/import", headers=headers,
                          json={"system_id": system["id"], "file_name": "returns.csv", "csv_text": CSV}).json()
    order = client.get("/api/v2/work-orders", headers=headers, params={"system_id": system["id"]}).json()
    assert len(order) == 1, order
    client.post(f"/api/v2/work-orders/{order[0]['id']}/accept", headers=headers)
    released = client.post(f"/api/v2/work-orders/{order[0]['id']}/release", headers=headers).json()
    with main.SessionLocal() as db:
        jobs = hrjobs.job_snapshot(db, db.get(main.Tenant, tenant_id))
    return {"jobs": jobs, "second_import": out["counts"], "released": released["internal_type"]}


if __name__ == "__main__":
    sys.path.insert(0, os.getcwd())
    from hr_vas_scenario import _env  # noqa: E402  (tests/ is the script's directory)
    _env()
    from fastapi.testclient import TestClient
    import main as wms_main
    print(json.dumps(run(TestClient(wms_main.app), wms_main, json.loads(sys.argv[1])), ensure_ascii=False, default=str))
