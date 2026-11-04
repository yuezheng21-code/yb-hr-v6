"""Relabel / kitting / de-kitting through the real VAS endpoints, then the ERP outbox flushed with HR replaced by a
recorder (docs/WMS作业中枢与仓库方系统对接方案.md 6.2 #11).

run(client, main) returns
  records         what HR receives now (main.flush_outbox_once → /api/v1/ext/operations): one event per completion
  legacy_records  what the outbox sent for the same work before the fix: every ledger row of the VAS orders, the
                  out legs (−) and in legs (+) as absolute quantities — the old flush formula, unchanged
  expected        the work actually done: {vas_relabel: 10, vas_kitting: 5, vas_dekitting: 3}
  outbox          {state: count} of the VAS rows in the outbox (the stock legs are not in it any more)

Used by wms/tests/test_hrjobs_push.py, and as a subprocess by backend/tests/test_vas_double_count.py (WMS outbox payload
→ HR ingest → OperationLog quantities): `python tests/hr_vas_scenario.py` from wms/ prints the result as JSON."""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile

SLUG = "vas-hr-scenario"
WH = "VW1"
EMP = "W-7"
PASSWORD = "Password-123456!"


def _env() -> None:
    if "DATABASE_URL" not in os.environ:
        db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        db.close()
        os.environ["DATABASE_URL"] = f"sqlite:///{db.name}"
    os.environ.setdefault("WMS_JWT_SECRET", "test-signing-secret-with-at-least-thirty-two-bytes")
    os.environ.setdefault("WMS_ENCRYPTION_KEY", "xwzV7jz3fZ0y4S-PwWz4a5mC_BPM2Ry2fQbqE3mR9o0=")
    os.environ["WMS_DISABLE_MONITOR"] = "1"


def _setup(main) -> None:
    from sqlalchemy import select
    from ext.models import Client, KitComponent
    main.Base.metadata.create_all(main.engine)
    with main.SessionLocal() as db:
        if db.scalar(select(main.Tenant).where(main.Tenant.slug == SLUG)):
            return
        # an ERP key without a pairing (hr_url stays empty: other tests read 'the first paired warehouse')
        tenant = main.Tenant(slug=SLUG, name="VAS → HR", erp_warehouse_code=WH, erp_key_ciphertext=main.encrypt_key("hr-ingest-key"))
        db.add(tenant)
        db.flush()
        for username, role, emp in (("admin", "admin", ""), ("worker", "worker", EMP)):
            db.add(main.User(tenant_id=tenant.id, username=username, display_name=username, role=role, employee_no=emp,
                             password_hash=main.pwd.hash(PASSWORD)))
        db.add(Client(tenant_id=tenant.id, code="VC1", name="Owner VC1"))
        loc = main.WarehouseLocation(tenant_id=tenant.id, code="S-01", name="S-01", zone_type="storage")
        db.add(loc)
        skus = {code: main.SKU(tenant_id=tenant.id, sku=code, title=code, client_code="VC1", location="S-01", is_kit=code == "KIT")
                for code in ("OLD-LABEL", "NEW-LABEL", "KIT", "PART-C", "PART-D")}
        db.add_all(skus.values())
        db.flush()
        db.add_all([KitComponent(tenant_id=tenant.id, kit_sku_id=skus["KIT"].id, component_sku_id=skus["PART-C"].id, quantity=2),
                    KitComponent(tenant_id=tenant.id, kit_sku_id=skus["KIT"].id, component_sku_id=skus["PART-D"].id, quantity=1)])
        # stock in two lots where it matters, so the out legs split (6 + 4 relabelled units, 2 + 1 kits taken apart)
        for code, lots in (("OLD-LABEL", (6, 4)), ("PART-C", (20,)), ("PART-D", (10,)), ("KIT", (2, 1))):
            for i, qty in enumerate(lots):
                db.add(main.InventoryLot(tenant_id=tenant.id, sku_id=skus[code].id, location_id=loc.id, lot_code=f"{code}-L{i}",
                                         quantity=qty, stock_status="available"))
            skus[code].on_hand = sum(lots)
        db.commit()


def _login(client, username: str) -> dict:
    r = client.post("/api/v1/auth/login", json={"tenant_slug": SLUG, "username": username, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["access_token"]}


def _call(client, method, path, headers, body=None, expect=200):
    r = client.request(method, path, headers=headers, json=body)
    assert r.status_code == expect, (method, path, r.status_code, r.text)
    return r.json()


HR_URL = "https://hr.example/api/v1/ext/operations"


def _flush(main) -> list[dict]:
    """Run the real outbox flush with HR replaced by a recorder; returns every record of this scenario's warehouse HR
    received. Rows of other tenants in a shared test database get a 503 (as if HR were down: retried later)."""
    import httpx
    from sqlalchemy import func, select
    sent: list[dict] = []

    class Recorder:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, url, json=None, headers=None):
            records = json["records"]
            if url != HR_URL or not all(r["external_ref"].startswith(f"wms:{WH}:") for r in records):
                return httpx.Response(503, text="not this scenario")
            assert headers == {"X-API-Key": "hr-ingest-key"}
            sent.extend(records)
            return httpx.Response(200, json={"created": len(records)})

    original = main.httpx.AsyncClient, main.ERP_INGEST_URL
    main.httpx.AsyncClient, main.ERP_INGEST_URL = Recorder, HR_URL
    try:
        for _ in range(200):  # 30 rows per round, until nothing is due
            asyncio.run(main.flush_outbox_once())
            with main.SessionLocal() as db:
                due = db.scalar(select(func.count(main.Outbox.id)).where(main.Outbox.state == "pending",
                                                                         main.Outbox.next_attempt_at <= main.utcnow()))
            if not due:
                break
    finally:
        main.httpx.AsyncClient, main.ERP_INGEST_URL = original
    return sent


def run(client, main) -> dict:
    from sqlalchemy import func, select
    from ext.models import LabelPrintJob, VasOrder
    _setup(main)
    admin, worker = _login(client, "admin"), _login(client, "worker")
    _flush(main)  # anything earlier runs left behind
    orders = {}
    for service, sku, target, qty in (("relabel", "OLD-LABEL", "NEW-LABEL", 10), ("kitting", "KIT", "", 5), ("dekitting", "KIT", "", 3)):
        row = _call(client, "POST", "/api/v2/vas", admin, {"client_code": "VC1", "service_type": service, "sku": sku,
                                                           "target_sku": target, "quantity": qty}, expect=201)
        _call(client, "POST", f"/api/v2/vas/{row['id']}/start", worker)
        orders[service] = row
    with main.SessionLocal() as db:  # relabel error-proofing: the new labels were printed for this order
        tenant_id = db.scalar(select(main.Tenant.id).where(main.Tenant.slug == SLUG))
        db.add(LabelPrintJob(tenant_id=tenant_id, ref_type="vas", ref_id=orders["relabel"]["id"], template="sku", code="NEW-LABEL",
                             language="de", labels=10))
        db.commit()
    _call(client, "POST", f"/api/v2/vas/{orders['relabel']['id']}/complete", worker,
          {"done_qty": 10, "location_code": "S-01", "verify_codes": ["NEW-LABEL"] * 3})
    _call(client, "POST", f"/api/v2/vas/{orders['kitting']['id']}/complete", worker, {"done_qty": 5, "location_code": "S-01"})
    for step in (2, 1):  # de-kitting in two completion steps
        _call(client, "POST", f"/api/v2/vas/{orders['dekitting']['id']}/complete", worker, {"done_qty": step, "location_code": "S-01"})
    records = _flush(main)
    with main.SessionLocal() as db:
        nos = [db.get(VasOrder, o["id"]).vas_no for o in orders.values()]
        ops = db.scalars(select(main.Operation).where(main.Operation.tenant_id == tenant_id, main.Operation.doc_ref.in_(nos))
                         .order_by(main.Operation.occurred_at)).all()
        legs = [op for op in ops if op.action.endswith(("_out", "_in"))]
        # the payload the outbox built for every one of these rows before the fix (main.flush_outbox_once, 3194316)
        legacy = [{"external_ref": f"wms:{WH}:{op.id}", "emp_no": op.employee_no, "operator": op.employee_no or op.actor_id,
                   "work_date": op.occurred_at.date().isoformat(), "op": op.action,
                   "qty": op.quantity if op.action == "count_adjust" else abs(op.quantity), "error_qty": op.error_qty, "hours": 0,
                   "warehouse_code": WH} for op in legs]
        outbox = dict(db.execute(select(main.Outbox.state, func.count()).join(main.Operation, main.Operation.id == main.Outbox.operation_id)
                                 .where(main.Operation.doc_ref.in_(nos)).group_by(main.Outbox.state)).all())
        leg_ids = [op.id for op in legs]
    return {"records": [r for r in records if r["op"].startswith("vas_")], "legacy_records": legacy, "leg_operation_ids": leg_ids,
            "expected": {"vas_relabel": 10, "vas_kitting": 5, "vas_dekitting": 3}, "outbox": outbox, "warehouse_code": WH,
            "employee_no": EMP}


if __name__ == "__main__":
    _env()
    sys.path.insert(0, os.getcwd())
    from fastapi.testclient import TestClient
    import main as wms_main
    print(json.dumps(run(TestClient(wms_main.app), wms_main), ensure_ascii=False, default=str))
