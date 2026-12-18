"""Warehouse flow filters must respect client/tenant scope and run before pagination."""
import os
import uuid
import tempfile
from cryptography.fernet import Fernet

os.environ.setdefault("WMS_ENCRYPTION_KEY", Fernet.generate_key().decode())

if "DATABASE_URL" not in os.environ:
    _tmp = tempfile.TemporaryDirectory()
    os.environ["DATABASE_URL"] = "sqlite:///" + _tmp.name + "/orders.db"

os.environ.setdefault("WMS_JWT_SECRET", "test-flow-only-not-a-real-signing-key-00000")
os.environ.setdefault("WMS_DISABLE_MONITOR", "1")

from fastapi.testclient import TestClient

import main
from ext.models import CarrierChannel


def make_fixtures(db):
    tenant = main.Tenant(slug="flow-" + uuid.uuid4().hex, name="Flow test")
    db.add(tenant)
    db.flush()
    actors = {}
    for username, role in (("admin", "admin"), ("worker", "worker"), ("owner", "client")):
        user = main.User(tenant_id=tenant.id, username="flow-" + uuid.uuid4().hex, display_name=username, role=role,
                         client_code="A" if role == "client" else "", password_hash=main.pwd.hash(uuid.uuid4().hex))
        db.add(user)
        db.flush()
        actors[username] = {"Authorization": "Bearer " + main.make_token(user)}
    db.add(CarrierChannel(tenant_id=tenant.id, code="DE-Express", name="Express", label_mode="api"))
    for ref, client, channel, carrier, kind in [
        ("OUT-A", "A", "amazon", "DE-Express", "b2b"),
        ("OUT-B", "B", "secret-shop", "private", "b2b"),
        ("OUT-C", "A", "manual", "", "b2c"),
    ]:
        order = main.OMSOrder(tenant_id=tenant.id, client_code=client, external_ref=ref, channel=channel,
                              order_type=kind, carrier_channel=carrier, priority=1)
        db.add(order)
        db.flush()
        if ref == "OUT-A":
            db.add(main.OrderServiceProfile(order_id=order.id, platform_service="VC",
                                            fulfillment_mode="vendor_direct", operation_type="vendor_purchase_order"))
    return tenant.id, actors


def test_order_filters(monkeypatch):
    monkeypatch.setenv("WMS_ALLOW_STOCK", "1")
    main.Base.metadata.create_all(main.engine)
    client = TestClient(main.app)
    with main.SessionLocal.begin() as db:
        tid, actors = make_fixtures(db)
        other, _ = make_fixtures(db)
        db.add(main.OMSOrder(tenant_id=other, client_code="A", external_ref="FOREIGN", channel="other-tenant"))
        db.add_all(main.OMSOrder(tenant_id=tid, client_code="A", external_ref=f"BULK-{idx}", priority=70)
                   for idx in range(1001))

    def get(path, actor="owner", expect=200, **params):
        res = client.get("/api/v2/" + path, headers=actors[actor], params=params)
        assert res.status_code == expect, res.text[:300]
        return res.json()

    opts = get("order-facets")["rows"]
    assert {row["sales_channel"] for row in opts} == {"amazon", "manual"}
    assert {row["carrier_channel"] for row in get("order-facets", "worker")["rows"]} == {"", "DE-Express", "private"}
    get("order-facets", expect=403, client_code="B")
    params = dict(sales_channel="amazon", platform_service="VC", order_type="b2b", operation_type="vendor_purchase_order",
                  fulfillment_mode="vendor_direct", label_mode="api", carrier_channel="DE-Express")
    assert [r["external_ref"] for r in get("orders", **params)] == ["OUT-A"]
    for field in params:
        assert not get("orders", **{**params, field: "NONMATCH"})
    assert not get("orders", carrier_channel="private")
    assert not get("orders", sales_channel="other-tenant")
    assert not get("orders", q="OUT-A", unassigned_carrier=True)
    assert [r["external_ref"] for r in get("orders", q="OUT-C", unassigned_carrier=True,
                                          fulfillment_mode="warehouse")] == ["OUT-C"]

def test_job_filters():
    from ext.models import ExternalSystem, WorkOrder

    main.Base.metadata.create_all(main.engine)
    client = TestClient(main.app)
    with main.SessionLocal.begin() as db:
        tid, actors = make_fixtures(db)
        system = ExternalSystem(tenant_id=tid, code="EXT")
        db.add(system)
        db.flush()
        for i, (task, model, speed) in enumerate([("pick", "aueg", "rush"), ("pick", "werkvertrag", "rush"),
                                                   ("pack", "aueg", "rush"), ("pick", "aueg", "standard")]):
            db.add(WorkOrder(tenant_id=tid, external_system_id=system.id, external_doc_no=f"TEST-{i}",
                             task_type=task, delivery_model=model, priority=speed))
    res = client.get("/api/v2/work-orders?task_type=pick&delivery_model=aueg&priority=rush", headers=actors["admin"])
    assert res.status_code == 200
    assert [r["external_doc_no"] for r in res.json()] == ["TEST-0"]


def test_inbound_and_return_queues(monkeypatch):
    from ext.models import InboundOrder, ReturnOrder

    monkeypatch.setenv("WMS_ALLOW_STOCK", "1")
    main.Base.metadata.create_all(main.engine)
    with main.SessionLocal.begin() as db:
        tid, actors = make_fixtures(db)
        for i, (owner, kind, carrier, source) in enumerate([
            ("A", "container", "LOG", "advice"), ("A", "parcel", "LOG", "unknown"),
            ("A", "container", "other", "unknown"), ("B", "container", "LOG", "advice"),
        ]):
            db.add(InboundOrder(tenant_id=tid, client_code=owner, asn_no=f"ASN{i}", inbound_type=kind, carrier=carrier))
            db.add(ReturnOrder(tenant_id=tid, client_code=owner, rma_no=f"RMA{i}", source=source))
    client = TestClient(main.app)
    inbound = client.get("/api/v2/inbound?inbound_type=container&carrier=LOG", headers=actors["owner"])
    assert [r["asn_no"] for r in inbound.json()] == ["ASN0"]
    returns = client.get("/api/v2/returns?source=advice", headers=actors["owner"])
    assert [r["rma_no"] for r in returns.json()] == ["RMA0"]
