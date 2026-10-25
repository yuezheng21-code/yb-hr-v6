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

