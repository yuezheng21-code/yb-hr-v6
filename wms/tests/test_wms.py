import os
import tempfile
from pathlib import Path

DB = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
DB.close()
os.environ["DATABASE_URL"] = f"sqlite:///{DB.name}"
os.environ["WMS_JWT_SECRET"] = "test-signing-secret-with-at-least-thirty-two-bytes"
os.environ["WMS_ENCRYPTION_KEY"] = "xwzV7jz3fZ0y4S-PwWz4a5mC_BPM2Ry2fQbqE3mR9o0="

from fastapi.testclient import TestClient
import main
from sqlalchemy import select


def setup_module():
    main.Base.metadata.drop_all(main.engine)
    main.Base.metadata.create_all(main.engine)
    with main.SessionLocal() as db:
        for slug, code in (("warehouse-one", "CLIENT-A"), ("warehouse-two", "CLIENT-B")):
            tenant = main.Tenant(slug=slug, name=slug)
            db.add(tenant)
            db.flush()
            admin = main.User(tenant_id=tenant.id, username="admin", display_name="Admin", password_hash=main.pwd.hash("Admin-password-123!"), role="admin")
            worker = main.User(tenant_id=tenant.id, username="worker", display_name="Worker", password_hash=main.pwd.hash("Worker-password-123!"), role="worker", employee_no=f"EMP-{slug}")
            client = main.User(tenant_id=tenant.id, username="client", display_name="Client", password_hash=main.pwd.hash("Client-password-123!"), role="client", client_code=code)
            db.add_all([admin, worker, client])
            db.flush()
            db.add_all([
                main.SKU(tenant_id=tenant.id, sku=f"SKU-{slug}", title="Test item", barcode=f"BAR-{slug}", client_code=code, on_hand=5),
                main.SKU(tenant_id=tenant.id, sku=f"OTHER-{slug}", title="Other client item", client_code="OTHER-CLIENT", on_hand=12),
            ])
        db.commit()


def token(client, tenant, username, password):
    response = client.post("/api/v1/auth/login", json={"tenant_slug": tenant, "username": username, "password": password})
    assert response.status_code == 200
    return response.json()["access_token"]


def test_tenant_inventory_isolation_and_wrong_tenant_login():
    with TestClient(main.app) as client:
        a = token(client, "warehouse-one", "admin", "Admin-password-123!")
        b = token(client, "warehouse-two", "admin", "Admin-password-123!")
        items_a = client.get("/api/v1/inventory", headers={"Authorization": f"Bearer {a}"}).json()
        assert {x["sku"] for x in items_a} == {"SKU-warehouse-one", "OTHER-warehouse-one"}
        assert client.post("/api/v1/auth/login", json={"tenant_slug": "wrong", "username": "admin", "password": "Admin-password-123!"}).status_code == 401
        items_b = client.get("/api/v1/inventory", headers={"Authorization": f"Bearer {b}"}).json()
        assert {x["sku"] for x in items_b} == {"SKU-warehouse-two", "OTHER-warehouse-two"}


def test_client_cannot_read_another_clients_stock_or_scan():
    with TestClient(main.app) as client:
        t = token(client, "warehouse-one", "client", "Client-password-123!")
        headers = {"Authorization": f"Bearer {t}"}
        assert client.get("/api/v1/inventory", headers=headers).json()[0]["client_code"] == "CLIENT-A"
        items = client.get("/api/v1/inventory", headers=headers).json()
        assert len(items) == 1 and items[0]["sku"] == "SKU-warehouse-one"
        assert client.get("/api/v1/labels/OTHER-warehouse-one", headers=headers).status_code == 404
        assert client.post("/api/v1/scans", headers=headers, json={"event_id": "client-evt-001", "action": "receipt", "sku": "SKU-warehouse-one", "quantity": 2}).status_code == 403


def test_scan_is_idempotent_and_shipment_cannot_make_stock_negative():
    with TestClient(main.app) as client:
        t = token(client, "warehouse-one", "worker", "Worker-password-123!")
        headers = {"Authorization": f"Bearer {t}"}
        payload = {"event_id": "receipt-event-0001", "action": "receipt", "sku": "BAR-warehouse-one", "quantity": 3}
        first = client.post("/api/v1/scans", headers=headers, json=payload)
        second = client.post("/api/v1/scans", headers=headers, json=payload)
        assert first.status_code == 201 and first.json()["inventory_delta"] == 3
        assert second.status_code == 201 and second.json()["duplicate"] is True
        assert client.post("/api/v1/scans", headers=headers, json={"event_id": "ship-event-0001", "action": "ship", "sku": "SKU-warehouse-one", "quantity": 999}).status_code == 409
        stock = next(x["on_hand"] for x in client.get("/api/v1/inventory", headers=headers).json() if x["sku"] == "SKU-warehouse-one")
        assert stock == 8
        with main.SessionLocal() as db:
            tenant = db.scalar(select(main.Tenant).where(main.Tenant.slug == "warehouse-one"))
            assert len(db.scalars(select(main.Outbox).where(main.Outbox.tenant_id == tenant.id)).all()) == 1


def test_erp_task_inbox_is_idempotent_and_client_scoped():
    with TestClient(main.app) as client:
        admin_token = token(client, "warehouse-one", "admin", "Admin-password-123!")
        admin_headers = {"Authorization": f"Bearer {admin_token}"}
        api_key = "warehouse-one-test-integration-key"
        saved = client.put("/api/v1/settings/erp", headers=admin_headers,
                           json={"api_key": api_key, "warehouse_code": "WH-ONE", "client_code": ""})
        assert saved.status_code == 200
        payload = {"external_ref": "ERP-IN-1001", "client_code": "CLIENT-A", "kind": "inbound",
                   "priority": 10, "payload": {"asn": "ASN-1001", "lines": [{"sku": "SKU-A", "qty": 4}]}}
        auth = {"X-API-Key": api_key, "X-WMS-Tenant": "warehouse-one"}
        first = client.post("/api/v1/integrations/erp/tasks", headers=auth, json=payload)
        duplicate = client.post("/api/v1/integrations/erp/tasks", headers=auth, json=payload)
        assert first.status_code == 201 and first.json()["duplicate"] is False
        assert duplicate.status_code == 201 and duplicate.json()["duplicate"] is True
        assert client.post("/api/v1/integrations/erp/tasks", headers={**auth, "X-WMS-Tenant": "warehouse-two"}, json=payload).status_code == 401

        client_token = token(client, "warehouse-one", "client", "Client-password-123!")
        client_headers = {"Authorization": f"Bearer {client_token}"}
        visible = client.get("/api/v1/tasks", headers=client_headers).json()
        assert [x["external_ref"] for x in visible] == ["ERP-IN-1001"]
        assert client.post(f"/api/v1/tasks/{first.json()['id']}/transition", headers=client_headers,
                           json={"status": "accepted"}).status_code == 403

        worker_token = token(client, "warehouse-one", "worker", "Worker-password-123!")
        worker_headers = {"Authorization": f"Bearer {worker_token}"}
        task_id = first.json()["id"]
        accepted = client.post(f"/api/v1/tasks/{task_id}/transition", headers=worker_headers,
                               json={"status": "accepted"})
        assert accepted.status_code == 200 and accepted.json()["assigned_employee_no"] == "EMP-warehouse-one"
        started = client.post(f"/api/v1/tasks/{task_id}/transition", headers=worker_headers,
                              json={"status": "in_progress"})
        completed = client.post(f"/api/v1/tasks/{task_id}/transition", headers=worker_headers,
                                json={"status": "completed"})
        assert started.status_code == 200 and completed.json()["status"] == "completed"
        assert client.post(f"/api/v1/tasks/{task_id}/transition", headers=worker_headers,
                           json={"status": "completed"}).status_code == 409


def test_count_variances_stay_out_of_client_stock_until_reviewed_submission():
    with TestClient(main.app) as client:
        worker_token = token(client, "warehouse-one", "worker", "Worker-password-123!")
        worker_headers = {"Authorization": f"Bearer {worker_token}"}
        admin_token = token(client, "warehouse-one", "admin", "Admin-password-123!")
        admin_headers = {"Authorization": f"Bearer {admin_token}"}
        client_token = token(client, "warehouse-one", "client", "Client-password-123!")
        client_headers = {"Authorization": f"Bearer {client_token}"}
        before_client = client.get("/api/v1/inventory", headers=client_headers).json()
        book_loss = next(x["on_hand"] for x in before_client if x["sku"] == "SKU-warehouse-one")
        before_admin = client.get("/api/v1/inventory", headers=admin_headers).json()
        book_gain = next(x["on_hand"] for x in before_admin if x["sku"] == "OTHER-warehouse-one")

        loss = client.post("/api/v1/scans", headers=worker_headers, json={
            "event_id": "count-loss-001", "action": "count", "sku": "SKU-warehouse-one",
            "quantity": book_loss - 2, "location": "A-01-01", "doc_ref": "COUNT-A-01"
        })
        gain = client.post("/api/v1/scans", headers=worker_headers, json={
            "event_id": "count-gain-001", "action": "count", "sku": "OTHER-warehouse-one",
            "quantity": book_gain + 3, "location": "B-02-01", "doc_ref": "COUNT-B-02"
        })
        assert loss.status_code == 201 and loss.json()["pending_variance"] == -2
        assert gain.status_code == 201 and gain.json()["pending_variance"] == 3
        assert loss.json()["inventory_delta"] == gain.json()["inventory_delta"] == 0
        assert next(x["on_hand"] for x in client.get("/api/v1/inventory", headers=client_headers).json()
                    if x["sku"] == "SKU-warehouse-one") == book_loss
        client_flow = client.get("/api/v1/flow-pool", headers=client_headers).json()
        assert len(client_flow) == 1 and client_flow[0]["variance_qty"] == -2
        assert client.post(f"/api/v1/flow-pool/{client_flow[0]['id']}/review", headers=client_headers,
                           json={"decision": "approve"}).status_code == 403

        admin_flow = client.get("/api/v1/flow-pool", headers=admin_headers).json()
        assert len(admin_flow) == 2
        loss_item = next(x for x in admin_flow if x["variance_qty"] == -2)
        approved = client.post(f"/api/v1/flow-pool/{loss_item['id']}/review", headers=admin_headers,
                               json={"decision": "approve", "note": "复盘确认盘亏"})
        assert approved.status_code == 200 and approved.json()["status"] == "ready_to_submit"
        assert next(x["on_hand"] for x in client.get("/api/v1/inventory", headers=client_headers).json()
                    if x["sku"] == "SKU-warehouse-one") == book_loss
        submitted = client.post(f"/api/v1/flow-pool/{loss_item['id']}/submit", headers=admin_headers)
        assert submitted.status_code == 200 and submitted.json()["inventory_delta"] == -2
        assert submitted.json()["status"] == "submitted"
        assert next(x["on_hand"] for x in client.get("/api/v1/inventory", headers=client_headers).json()
                    if x["sku"] == "SKU-warehouse-one") == book_loss - 2
        assert client.post(f"/api/v1/flow-pool/{loss_item['id']}/submit", headers=admin_headers).status_code == 409

        gain_item = next(x for x in admin_flow if x["variance_qty"] == 3)
        client.post(f"/api/v1/flow-pool/{gain_item['id']}/review", headers=admin_headers,
                    json={"decision": "approve"})
        client.post(f"/api/v1/flow-pool/{gain_item['id']}/submit", headers=admin_headers)
        assert next(x["on_hand"] for x in client.get("/api/v1/inventory", headers=admin_headers).json()
                    if x["sku"] == "OTHER-warehouse-one") == book_gain + 3

