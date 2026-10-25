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


def test_demo_warehouse_replenishment_fifo_wave_route_and_ship_flow():
    with TestClient(main.app) as client:
        admin_token = token(client, "warehouse-one", "admin", "Admin-password-123!")
        headers = {"Authorization": f"Bearer {admin_token}"}
        seed = client.post("/api/v1/admin/demo-data", headers=headers)
        assert seed.status_code == 200
        assert seed.json()["sku"] == "DEMO-FIFO-001"
        assert client.post("/api/v1/admin/demo-data", headers=headers).status_code == 200
        assert len([x for x in client.get("/api/v1/locations", headers=headers).json()
                    if x["code"] == "PICK-A01"]) == 1

        order = client.get("/api/v1/oms/orders", headers=headers).json()
        order = next(x for x in order if x["external_ref"] == "DEMO-OMS-10001")
        released = client.post(f"/api/v1/oms/orders/{order['id']}/release", headers=headers)
        assert released.status_code == 200
        assert released.json()["status"] == "awaiting_replenishment"
        assert released.json()["shortages"] == [{"sku": "DEMO-FIFO-001", "required": 8,
            "pick_available": 6, "shortage": 2}]

        suggestions = client.get("/api/v1/replenishment/suggestions", headers=headers).json()
        assert suggestions[0]["suggested_qty"] == 14
        replenished = client.post("/api/v1/replenishment/DEMO-FIFO-001/execute?quantity=14&target_location=PICK-A01",
            headers=headers)
        assert replenished.status_code == 200
        assert replenished.json()["fifo_moves"] == [{"lot_code": "DEMO-LOT-2026-09", "quantity": 14}]

        released_again = client.post(f"/api/v1/oms/orders/{order['id']}/release", headers=headers)
        assert released_again.json()["status"] == "ready_to_wave"
        wave = client.post("/api/v1/oms/waves", headers=headers, json={"order_ids": [order["id"]]})
        assert wave.status_code == 201
        wave_data = wave.json()
        assert wave_data["route"][0]["code"] == "PICK-A01"
        assert {x["lot_code"] for x in wave_data["allocations"]} == {"DEMO-LOT-2026-09"}
        for allocation in wave_data["allocations"]:
            picked = client.post(f"/api/v1/oms/waves/{wave_data['id']}/pick", headers=headers,
                json={"allocation_id": allocation["id"], "quantity": allocation["quantity"]})
            assert picked.status_code == 200
        assert picked.json()["status"] == "picked"
        shipped = client.post(f"/api/v1/oms/orders/{order['id']}/ship", headers=headers,
            json={"tracking_no": "DEMO-TRACK-001"})
        assert shipped.status_code == 200 and shipped.json()["status"] == "shipped"
        assert shipped.json()["tracking_no"] == "DEMO-TRACK-001"
        lots = client.get("/api/v1/inventory/lots?sku=DEMO-FIFO-001", headers=headers).json()
        assert sum(x["quantity"] for x in lots) == 53
        assert sum(x["reserved_qty"] for x in lots) == 0


def test_client_cannot_read_other_clients_lots_orders_or_pick_waves():
    with TestClient(main.app) as client:
        admin_headers = {"Authorization": f"Bearer {token(client, 'warehouse-one', 'admin', 'Admin-password-123!')}"}
        client_headers = {"Authorization": f"Bearer {token(client, 'warehouse-one', 'client', 'Client-password-123!')}"}
        assert client.post("/api/v1/admin/demo-data", headers=admin_headers).status_code == 200
        assert client.get("/api/v1/inventory/lots", headers=client_headers).json() == []
        assert client.get("/api/v1/oms/orders", headers=client_headers).json() == []
        assert client.get("/api/v1/oms/waves", headers=client_headers).status_code == 403


def test_receiving_and_putaway_scans_keep_lot_stock_at_the_right_bins():
    with TestClient(main.app) as client:
        admin_headers = {"Authorization": f"Bearer {token(client, 'warehouse-two', 'admin', 'Admin-password-123!')}"}
        worker_headers = {"Authorization": f"Bearer {token(client, 'warehouse-two', 'worker', 'Worker-password-123!')}"}
        for code, zone, sequence in [("RCV-T1", "receiving", 0), ("RES-T1", "storage", 0)]:
            created = client.post("/api/v1/locations", headers=admin_headers, json={
                "code": code, "name": code, "zone_type": zone, "pick_sequence": sequence,
                "priority": 50, "capacity_units": 100})
            assert created.status_code == 201
        assert client.post("/api/v1/inventory", headers=admin_headers, json={
            "sku": "SCAN-LOT-001", "title": "Scanned lot", "client_code": "CLIENT-B",
            "location": "RCV-T1"}).status_code == 201
        receipt = client.post("/api/v1/scans", headers=worker_headers, json={
            "event_id": "scan-lot-receipt-001", "action": "receipt", "sku": "SCAN-LOT-001",
            "quantity": 20, "location": "RCV-T1", "lot_code": "LOT-SCAN-001"})
        assert receipt.status_code == 201 and receipt.json()["on_hand"] == 20
        putaway = client.post("/api/v1/scans", headers=worker_headers, json={
            "event_id": "scan-lot-putaway-001", "action": "putaway", "sku": "SCAN-LOT-001",
            "quantity": 15, "from_location": "RCV-T1", "location": "RES-T1"})
        assert putaway.status_code == 201 and putaway.json()["on_hand"] == 20
        lots = client.get("/api/v1/inventory/lots?sku=SCAN-LOT-001", headers=admin_headers).json()
        assert {(x["location_code"], x["lot_code"], x["quantity"]) for x in lots} == {
            ("RCV-T1", "LOT-SCAN-001", 5), ("RES-T1", "LOT-SCAN-001", 15)}


def test_wave_does_not_double_allocate_pick_stock_across_orders():
    with TestClient(main.app) as client:
        headers = {"Authorization": f"Bearer {token(client, 'warehouse-two', 'admin', 'Admin-password-123!')}"}
        assert client.post("/api/v1/admin/demo-data", headers=headers).status_code == 200
        order_ids = []
        for ref in ("DEMO-SHARED-STOCK-A", "DEMO-SHARED-STOCK-B"):
            made = client.post("/api/v1/oms/orders", headers=headers, json={
                "external_ref": ref, "client_code": "DEMO-CLIENT", "channel": "temu",
                "lines": [{"sku": "DEMO-FIFO-001", "quantity": 4}]})
            assert made.status_code == 201
            order_id = made.json()["id"]
            order_ids.append(order_id)
            released = client.post(f"/api/v1/oms/orders/{order_id}/release", headers=headers)
            assert released.json()["status"] == "ready_to_wave"
        wave = client.post("/api/v1/oms/waves", headers=headers, json={"order_ids": order_ids})
        assert wave.status_code == 409
        lots = client.get("/api/v1/inventory/lots?sku=DEMO-FIFO-001", headers=headers).json()
        assert sum(x["reserved_qty"] for x in lots) == 0


def test_channel_connector_inbox_outbox_shipping_printing_and_billing():
    with TestClient(main.app) as client:
        admin_headers = {"Authorization": f"Bearer {token(client, 'warehouse-one', 'admin', 'Admin-password-123!')}"}
        other_admin_headers = {"Authorization": f"Bearer {token(client, 'warehouse-two', 'admin', 'Admin-password-123!')}"}
        assert client.post("/api/v1/admin/demo-data", headers=admin_headers).status_code == 200
        made = client.post("/api/v1/connectors", headers=admin_headers, json={
            "name": "Test Amazon connector", "provider": "amazon", "service_types": ["MCF"],
            "sync_modes": ["pull", "push", "webhook"], "credential": "channel-integration-secret-001",
            "config": {"marketplace": "DE"}})
        assert made.status_code == 201
        connector = made.json()
        assert connector["has_credential"] is True
        assert "credential" not in connector and "secret" not in str(connector).lower()
        connector_id = connector["id"]
        other_connectors = client.get("/api/v1/connectors", headers=other_admin_headers).json()
        assert all(x["name"].startswith("DEMO ") for x in other_connectors)
        assert client.get("/api/v1/connectors/events", headers=other_admin_headers).json() == []

        payload = {"idempotency_key": "amazon-pull-order-001", "external_ref": "AMZ-MCF-001",
            "client_code": "DEMO-CLIENT", "channel": "amazon", "platform_service": "MCF",
            "operation_type": "parcel_outbound", "fulfillment_mode": "marketplace_fulfilled",
            "ship_to_name": "Test Recipient", "ship_to_country": "DE",
            "lines": [{"sku": "DEMO-FIFO-001", "quantity": 1}]}
        denied = client.post(f"/api/v1/connectors/{connector_id}/orders/inbound", json=payload)
        assert denied.status_code == 401
        inbound_headers = {"X-Connector-Key": "channel-integration-secret-001"}
        first = client.post(f"/api/v1/connectors/{connector_id}/orders/inbound", headers=inbound_headers, json=payload)
        duplicate = client.post(f"/api/v1/connectors/{connector_id}/orders/inbound", headers=inbound_headers, json=payload)
        assert first.status_code == 201 and first.json()["duplicate"] is False
        assert first.json()["order"]["platform_service"] == "MCF"
        assert duplicate.status_code == 201 and duplicate.json()["duplicate"] is True
        order_id = first.json()["order"]["id"]
        pushed = client.post(f"/api/v1/connectors/{connector_id}/orders/{order_id}/push", headers=admin_headers)
        assert pushed.status_code == 202 and pushed.json()["adapter_state"] == "queued_for_provider_adapter"
        assert client.post(f"/api/v1/connectors/{connector_id}/orders/{order_id}/push", headers=admin_headers).json()["duplicate"] is True

        assert client.post(f"/api/v1/oms/orders/{order_id}/shipments", headers=admin_headers,
            json={"shipment_ref": "AMZ-MCF-001-SHIP", "carrier": "dhl", "carrier_service": "parcel",
                "tracking_no": "TRACK-001"}).status_code == 409
        with main.SessionLocal() as db:
            order = db.get(main.OMSOrder, order_id)
            order.status = "shipped"
            db.commit()
        shipment = client.post(f"/api/v1/oms/orders/{order_id}/shipments", headers=admin_headers,
            json={"shipment_ref": "AMZ-MCF-001-SHIP", "carrier": "dhl", "carrier_service": "parcel",
                "tracking_no": "TRACK-001"})
        assert shipment.status_code == 201 and "^XA" in shipment.json()["label_content"]
        printed = client.post(f"/api/v1/shipments/{shipment.json()['id']}/print", headers=admin_headers,
            json={"copies": 2})
        assert printed.status_code == 200 and printed.json()["print_job"]["copies"] == 2
        assert printed.json()["shipment"]["print_count"] == 2

        draft = client.post(f"/api/v1/oms/orders/{order_id}/billing-documents", headers=admin_headers, json={
            "document_no": "DEMO-BILL-001", "currency": "EUR", "lines": [
                {"description": "Pick fee", "quantity": 2, "unit_price_minor": 250, "tax_rate_bps": 1900}]})
        assert draft.status_code == 201
        assert draft.json()["subtotal_minor"] == 500 and draft.json()["tax_minor"] == 95
        issued = client.post(f"/api/v1/billing/documents/{draft.json()['id']}/issue", headers=admin_headers)
        assert issued.status_code == 200 and issued.json()["state"] == "issued"
        invoice_print = client.post(f"/api/v1/billing/documents/{draft.json()['id']}/print", headers=admin_headers,
            json={"copies": 1})
        assert invoice_print.status_code == 200 and "DEMO-BILL-001" in invoice_print.json()["print_job"]["content"]
        assert len(client.get("/api/v1/print-records", headers=admin_headers).json()) == 2


def test_marketplace_fulfilled_codes_cannot_enter_partner_warehouse_pick_wave():
    with TestClient(main.app) as client:
        headers = {"Authorization": f"Bearer {token(client, 'warehouse-one', 'admin', 'Admin-password-123!')}"}
        assert client.post("/api/v1/admin/demo-data", headers=headers).status_code == 200
        created = client.post("/api/v1/oms/orders", headers=headers, json={
            "external_ref": "SERVICE-ROUTE-MCF-001", "client_code": "DEMO-CLIENT", "channel": "amazon",
            "platform_service": "MCF", "lines": [{"sku": "DEMO-FIFO-001", "quantity": 1}]})
        assert created.status_code == 201
        assert created.json()["operation_type"] == "mcf_fulfillment_request"
        assert created.json()["fulfillment_mode"] == "marketplace_fulfilled"
        assert client.post(f"/api/v1/oms/orders/{created.json()['id']}/release", headers=headers).status_code == 409

        partner_order = client.post("/api/v1/oms/orders", headers=headers, json={
            "external_ref": "SERVICE-ROUTE-MSF-001", "client_code": "DEMO-CLIENT", "channel": "amazon",
            "platform_service": "MSF", "lines": [{"sku": "DEMO-FIFO-001", "quantity": 1}]})
        assert partner_order.status_code == 201
        assert partner_order.json()["fulfillment_mode"] == "partner_warehouse"
        assert client.post(f"/api/v1/oms/orders/{partner_order.json()['id']}/release", headers=headers).status_code == 200


def test_erp_outbox_exports_workforce_allowlist_only(monkeypatch):
    import asyncio

    captured = {}

    class Response:
        status_code = 202
        text = "accepted"

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def post(self, url, json, headers):
            captured.update(payload=json, headers=headers)
            return Response()

    monkeypatch.setattr(main, "ERP_INGEST_URL", "https://erp.example.test/api/v1/ops/ingest")
    monkeypatch.setattr(main.httpx, "AsyncClient", lambda **kwargs: FakeClient())
    with main.SessionLocal() as db:
        tenant = db.scalar(select(main.Tenant).where(main.Tenant.slug == "warehouse-one"))
        worker = db.scalar(select(main.User).where(main.User.tenant_id == tenant.id, main.User.role == "worker"))
        tenant.erp_warehouse_code = "WH-WORK-SCOPE"
        tenant.erp_client_code = "MUST-NEVER-LEAVE-WMS"
        tenant.erp_key_ciphertext = main.encrypt_key("warehouse-one-test-integration-key")
        event = main.Operation(tenant_id=tenant.id, external_ref="internal-order-DO-NOT-EXPORT",
            actor_id=worker.id, employee_no=worker.employee_no, action="pick", sku="PRIVATE-SKU-999",
            quantity=7, error_qty=1, doc_ref="PRIVATE-ORDER-888", client_code="PRIVATE-CLIENT-777",
            location="PRIVATE-BIN-A-01", notes="PRIVATE-RECIPIENT and tracking 123456")
        db.add(event)
        db.flush()
        db.add(main.Outbox(tenant_id=tenant.id, operation_id=event.id))
        db.commit()

    asyncio.run(main.flush_outbox_once())

    record = captured["payload"]["records"][0]
    assert set(record) == {"external_ref", "emp_no", "operator", "work_date", "op", "qty", "error_qty", "hours", "warehouse_code"}
    assert record["warehouse_code"] == "WH-WORK-SCOPE"
    assert record["emp_no"] == "EMP-warehouse-one"
    assert record["qty"] == 7 and record["error_qty"] == 1
    serialized = str(captured["payload"])
    for private_value in ("PRIVATE-SKU-999", "PRIVATE-ORDER-888", "PRIVATE-CLIENT-777", "PRIVATE-BIN-A-01", "PRIVATE-RECIPIENT", "123456", "MUST-NEVER-LEAVE-WMS", "internal-order-DO-NOT-EXPORT"):
        assert private_value not in serialized


def test_inbound_appointment_arrival_dock_assignment_and_release_are_consistent():
    from datetime import datetime, timedelta, timezone

    with TestClient(main.app) as client:
        admin_headers = {"Authorization": f"Bearer {token(client, 'warehouse-one', 'admin', 'Admin-password-123!')}"}
        worker_headers = {"Authorization": f"Bearer {token(client, 'warehouse-one', 'worker', 'Worker-password-123!')}"}
        for code in ("DOCK-APPT-01", "DOCK-APPT-02"):
            created_dock = client.post("/api/v1/locations", headers=admin_headers, json={
                "code": code, "name": f"Test dock {code[-2:]}", "zone_type": "dock", "pick_sequence": 1})
            assert created_dock.status_code == 201

        start = datetime.now(timezone.utc) + timedelta(days=1)
        body = {"vehicle_no": "K-TEST 100", "container_no": "MSKU-TEST-01", "carrier_name": "Test Carrier",
            "expected_pallets": 24, "scheduled_start": start.isoformat(),
            "scheduled_end": (start + timedelta(hours=2)).isoformat()}
        first = client.post("/api/v1/yard/appointments", headers=admin_headers, json=body)
        assert first.status_code == 201 and first.json()["status"] == "scheduled"
        appointment_id = first.json()["id"]
        listed = client.get("/api/v1/yard/appointments", headers=admin_headers,
            params={"from_at": (start - timedelta(minutes=1)).isoformat(), "to_at": (start + timedelta(hours=3)).isoformat()})
        assert listed.status_code == 200 and len(listed.json()) == 1
        assert client.post(f"/api/v1/yard/appointments/{appointment_id}/assign-dock", headers=worker_headers,
            json={"dock_code": "DOCK-APPT-01"}).status_code == 409

        arrived = client.post(f"/api/v1/yard/appointments/{appointment_id}/arrive", headers=worker_headers)
        assert arrived.status_code == 200 and arrived.json()["status"] == "arrived"
        assigned = client.post(f"/api/v1/yard/appointments/{appointment_id}/assign-dock", headers=worker_headers,
            json={"dock_code": "DOCK-APPT-01"})
        assert assigned.status_code == 200 and assigned.json()["status"] == "unloading"
        yard = client.get("/api/v1/yard", headers=admin_headers).json()
        occupied = next(x for x in yard["docks"] if x["dock"] == "DOCK-APPT-01")
        assert occupied["status"] == "occupied" and occupied["container"] == "MSKU-TEST-01"

        second_body = {**body, "vehicle_no": "K-TEST 200", "container_no": "MSKU-TEST-02"}
        second = client.post("/api/v1/yard/appointments", headers=admin_headers, json=second_body).json()
        client.post(f"/api/v1/yard/appointments/{second['id']}/arrive", headers=worker_headers)
        conflict = client.post(f"/api/v1/yard/appointments/{second['id']}/assign-dock", headers=worker_headers,
            json={"dock_code": "DOCK-APPT-01"})
        assert conflict.status_code == 409
        third = client.post("/api/v1/yard/appointments", headers=admin_headers, json={
            **body, "vehicle_no": "K-TEST 300", "container_no": "MSKU-TEST-03"})
        assert third.status_code == 201
        overbooked = client.post("/api/v1/yard/appointments", headers=admin_headers, json={
            **body, "vehicle_no": "K-TEST 400", "container_no": "MSKU-TEST-04"})
        assert overbooked.status_code == 409 and "capacity" in overbooked.json()["detail"]
        completed = client.post(f"/api/v1/yard/appointments/{appointment_id}/complete", headers=worker_headers)
        assert completed.status_code == 200 and completed.json()["status"] == "completed"
        free_dock = next(x for x in client.get("/api/v1/yard", headers=admin_headers).json()["docks"] if x["dock"] == "DOCK-APPT-01")
        assert free_dock["status"] == "free"
        assert client.post(f"/api/v1/yard/appointments/{second['id']}/assign-dock", headers=worker_headers,
            json={"dock_code": "DOCK-APPT-01"}).status_code == 200


def test_department_bulk_csv_preview_commit_error_export_and_department_export():
    with TestClient(main.app) as client:
        headers = {"Authorization": f"Bearer {token(client, 'warehouse-one', 'admin', 'Admin-password-123!')}"}
        modules = client.get("/api/v1/bulk/modules", headers=headers)
        assert modules.status_code == 200 and len(modules.json()) == 10
        template = client.get("/api/v1/bulk/templates/putaway.csv", headers=headers)
        assert template.status_code == 200 and "target_location" in template.text

        csv_text = (
            "work_ref,client_code,priority,due_at,assigned_employee_no,notes,sku,lot_code,quantity,source_location,target_location\n"
            "BULK-PUT-001,CLIENT-A,20,,EMP-warehouse-one,fragile handling,SKU-A,LOT-A,10,RCV-01,PICK-A01\n"
            "BULK-PUT-002,CLIENT-A,25,,,,,LOT-B,abc,RCV-01,\n"
        )
        preview = client.post("/api/v1/bulk/imports/preview", headers=headers, json={
            "module_code": "putaway", "file_name": "putaway.csv", "csv_text": csv_text})
        assert preview.status_code == 200
        result = preview.json()
        assert result["total_rows"] == 2 and result["valid_rows"] == 1 and result["rejected_rows"] == 1
        assert result["row_results"][1]["result"] == "rejected"
        failed = client.get(f"/api/v1/bulk/imports/{result['id']}/errors.csv", headers=headers)
        assert failed.status_code == 200 and "import_result" in failed.text and "BULK-PUT-002" in failed.text
        repaired_preview = client.post("/api/v1/bulk/imports/preview", headers=headers, json={
            "module_code": "putaway", "file_name": "putaway_errors.csv", "csv_text": failed.text})
        assert repaired_preview.status_code == 200 and repaired_preview.json()["rejected_rows"] == 1

        committed = client.post(f"/api/v1/bulk/imports/{result['id']}/commit", headers=headers, json={"confirm": True})
        assert committed.status_code == 200 and committed.json()["status"] == "committed"
        tasks = client.get("/api/v1/tasks", headers=headers).json()
        imported = next(x for x in tasks if x["external_ref"] == "BULK-PUT-001")
        assert imported["payload"]["department_code"] == "putaway"
        assert imported["payload"]["custom_fields"]["target_location"] == "PICK-A01"
        assert imported["payload"]["notes"] == "fragile handling"
        assert client.post(f"/api/v1/bulk/imports/{result['id']}/commit", headers=headers,
            json={"confirm": True}).status_code == 409

        exported = client.get("/api/v1/bulk/exports/putaway.csv", headers=headers)
        assert exported.status_code == 200 and "BULK-PUT-001" in exported.text
        assert "fragile handling" in exported.text
        assert "BULK-PUT-002" not in exported.text
        datasets = {item["dataset"] for module in modules.json() for item in module["exports"]}
        for dataset in datasets:
            exported_data = client.get(f"/api/v1/bulk/data-exports/{dataset}.csv", headers=headers)
            assert exported_data.status_code == 200, dataset

