"""Warehouse KPIs for the HR SLA report: receiving accuracy, same-day dispatch (carrier cutoff, else the 14:00 rule),
inventory accuracy and damage per day and client code; work counts only (no SKUs, names, addresses, document numbers);
pushed only when the warehouse is paired with HR (or ERP_INGEST_URL is set), unchanged rows are not resent, and a
failing HR never raises. The day under test (Wednesday 2026-06-10) is fixed, so nothing depends on the clock."""
import json
import os
import tempfile
from datetime import date, datetime, timezone

if "DATABASE_URL" not in os.environ:
    _db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    _db.close()
    os.environ["DATABASE_URL"] = f"sqlite:///{_db.name}"
os.environ.setdefault("WMS_JWT_SECRET", "test-signing-secret-with-at-least-thirty-two-bytes")
os.environ.setdefault("WMS_ENCRYPTION_KEY", "xwzV7jz3fZ0y4S-PwWz4a5mC_BPM2Ry2fQbqE3mR9o0=")
os.environ["WMS_DISABLE_MONITOR"] = "1"

import httpx  # noqa: E402
import pytest  # noqa: E402
from sqlalchemy import select  # noqa: E402

import main  # noqa: E402
from ext import hrkpis  # noqa: E402
from ext.models import CountLine, CountTask, InboundLine, InboundOrder, WmsException  # noqa: E402

SLUG = "hrkpi-warehouse"
DAY = date(2026, 6, 10)


def utc(day, hour, minute=0):
    return datetime(2026, 6, day, hour, minute, tzinfo=timezone.utc)


def setup_module():
    main.Base.metadata.create_all(main.engine)
    with main.SessionLocal() as db:
        if db.scalar(select(main.Tenant).where(main.Tenant.slug == SLUG)):
            return
        tenant = main.Tenant(slug=SLUG, name="KPI WH")
        db.add(tenant)
        db.flush()
        t = tenant.id
        user = main.User(tenant_id=t, username="admin", display_name="admin", password_hash="x", role="admin")
        loc = main.WarehouseLocation(tenant_id=t, code="KPI-A-01", zone_type="storage")
        sku_a = main.SKU(tenant_id=t, sku="SECRET-SKU-A", title="Geheim A", client_code="KC1")
        sku_b = main.SKU(tenant_id=t, sku="SECRET-SKU-B", title="Geheim B", client_code="KC2")
        db.add_all([user, loc, sku_a, sku_b])
        db.flush()

        def asn(no, client, status, received_at, discrepancies, boxes, expected, received):
            a = InboundOrder(tenant_id=t, asn_no=no, client_code=client, status=status, received_at=received_at,
                             discrepancy_json=json.dumps(discrepancies), boxes_expected=boxes[0], boxes_received=boxes[1])
            db.add(a)
            db.flush()
            db.add(InboundLine(inbound_id=a.id, sku_id=(sku_a if client == "KC1" else sku_b).id, sku="x", expected_qty=expected, received_qty=received))

        asn("ASN-KPI-1", "KC1", "closed", utc(10, 8), [], (10, 10), 100, 100)
        asn("ASN-KPI-2", "KC1", "received", utc(10, 12), [{"sku": "SECRET-SKU-A", "difference": -5}], (10, 9), 100, 95)
        asn("ASN-KPI-3", "KC2", "closed", utc(10, 20), [], (5, 5), 50, 50)        # 22:00 Berlin: still the 10th
        asn("ASN-KPI-4", "KC1", "closed", utc(10, 23), [], (1, 1), 10, 10)        # 01:00 Berlin: the 11th
        asn("ASN-KPI-5", "KC1", "receiving", None, [], (3, 0), 30, 0)             # not finished

        def order(ref, client, created, shipped=None, cutoff=None, status="shipped", qty=1):
            o = main.OMSOrder(tenant_id=t, external_ref=ref, client_code=client, status=status if shipped or status != "shipped" else "packed",
                              created_at=created, shipped_at=shipped, cutoff_at=cutoff, ship_to_name="Max Mustermann",
                              ship_to_street="Hauptstraße 1", ship_to_city="Essen")
            db.add(o)
            db.flush()
            db.add(main.OMSOrderLine(order_id=o.id, sku_id=(sku_a if client == "KC1" else sku_b).id, sku="x", quantity=qty))

        order("KPI-O1", "KC1", utc(10, 7), shipped=utc(10, 15), qty=3)                       # 09:00 → shipped same day
        order("KPI-O2", "KC1", utc(10, 7, 30), shipped=utc(11, 7), qty=4)                    # shipped next morning: late
        order("KPI-O3", "KC1", utc(10, 6), shipped=utc(10, 13), cutoff=utc(10, 14), qty=2)   # before the carrier cutoff
        order("KPI-O4", "KC1", utc(10, 6), shipped=utc(10, 15), cutoff=utc(10, 14), qty=5)   # after the cutoff: late
        order("KPI-O5", "KC1", utc(10, 13), status="picking")                                 # 15:00 Berlin → due on the 11th
        order("KPI-O6", "KC1", utc(10, 7), status="cancelled")                                # never counts
        order("KPI-O7", "KC2", utc(10, 7), status="picking")                                  # due the 10th, never shipped

        task = CountTask(tenant_id=t, count_no="CNT-KPI-1", status="closed", closed_at=utc(10, 10))
        db.add(task)
        db.flush()
        for sku, status in ((sku_a, "matched"), (sku_a, "posted"), (sku_b, "matched"), (sku_b, "matched")):
            db.add(CountLine(task_id=task.id, location_id=loc.id, sku_id=sku.id, book_qty=10, counted_qty=10, status=status))
        open_task = CountTask(tenant_id=t, count_no="CNT-KPI-2", status="open")
        db.add(open_task)
        db.flush()
        db.add(CountLine(task_id=open_task.id, location_id=loc.id, sku_id=sku_a.id, book_qty=10, status="recount"))

        for key, category, client in (("d1", "inbound_damaged", "KC1"), ("d2", "inbound_damaged", "KC1"),
                                      ("c1", "count_variance", "KC1"), ("e1", "erp_sync_blocked", "")):
            db.add(WmsException(tenant_id=t, client_code=client, category=category, message="SECRET-SKU-A damaged",
                                dedupe_key=f"kpi:{key}", created_at=utc(10, 9)))
        db.commit()


def _tenant(db):
    return db.scalar(select(main.Tenant).where(main.Tenant.slug == SLUG))


def test_daily_kpis_per_client_and_all():
    with main.SessionLocal() as db:
        rows = hrkpis.daily_kpis(db, _tenant(db), DAY)
    assert [r["client"] for r in rows] == ["", "KC1", "KC2"]
    by = {r["client"]: r["metrics"] for r in rows}
    kc1, kc2, total = by["KC1"], by["KC2"], by[""]
    assert kc1["receiving"] == {"asn_closed": 2, "asn_with_discrepancy": 1, "boxes_expected": 20, "boxes_received": 19, "accuracy": 0.5}
    assert (kc2["receiving"]["asn_closed"], kc2["receiving"]["accuracy"]) == (1, 1.0)
    assert (total["receiving"]["asn_closed"], total["receiving"]["asn_with_discrepancy"], total["receiving"]["accuracy"]) == (3, 1, 0.6667)
    # O1 + O3 on time; O2 next day and O4 after its carrier cutoff are late; O5 is due tomorrow; O6 cancelled
    assert kc1["outbound"] == {"orders_due": 4, "shipped_same_day": 2, "same_day_rate": 0.5}
    assert kc2["outbound"] == {"orders_due": 1, "shipped_same_day": 0, "same_day_rate": 0.0}
    assert total["outbound"]["same_day_rate"] == 0.4
    assert kc1["inventory"] == {"count_lines": 2, "lines_with_variance": 1, "accuracy": 0.5}
    assert (kc2["inventory"]["accuracy"], total["inventory"]["count_lines"], total["inventory"]["accuracy"]) == (1.0, 4, 0.75)
    assert (kc1["exceptions"]["opened"], total["exceptions"]["opened"], kc2["exceptions"]["opened"]) == (3, 4, 0)
    assert kc1["exceptions"]["by_category"][0] == {"category": "inbound_damaged", "label": "到货破损", "count": 2}
    # damage: 2 damage exceptions over 195 units received + 10 shipped that day
    assert kc1["damage"]["categories"] == ["inbound_damaged"]
    assert (kc1["damage"]["count"], kc1["damage"]["units_handled"], kc1["damage"]["per_10k"]) == (2, 205, 97.56)
    assert total["damage"]["units_handled"] == 255
    # work counts only
    text = json.dumps(rows, ensure_ascii=False)
    for secret in ("SECRET-SKU", "Geheim", "Mustermann", "Hauptstraße", "ASN-KPI", "KPI-O", "CNT-KPI"):
        assert secret not in text


def test_order_deadline_rule():
    o = main.OMSOrder(created_at=utc(12, 13), cutoff_at=None)   # Friday 15:00 Berlin → Monday
    assert hrkpis.order_deadline(o)[0] == date(2026, 6, 15)
    o = main.OMSOrder(created_at=utc(12, 10), cutoff_at=None)   # Friday 12:00 Berlin → same day
    assert hrkpis.order_deadline(o)[0] == date(2026, 6, 12)
    o = main.OMSOrder(created_at=utc(12, 10), cutoff_at=utc(15, 14))
    assert hrkpis.order_deadline(o) == (date(2026, 6, 15), utc(15, 14))


def test_order_deadline_weekend_orders_are_due_the_next_working_day():
    # Regression: Saturday / Sunday are not shipping days — before or after 14:00, the order is due on Monday
    monday_end = datetime(2026, 6, 15, 22, 0, tzinfo=timezone.utc)   # Tuesday 00:00 Berlin (CEST)
    for created, why in ((utc(13, 7), "Saturday 09:00"), (utc(13, 13), "Saturday 15:00"),
                         (utc(14, 8), "Sunday 10:00"), (utc(14, 20), "Sunday 22:00"), (utc(12, 12, 30), "Friday 14:30")):
        assert hrkpis.order_deadline(main.OMSOrder(created_at=created, cutoff_at=None)) == (date(2026, 6, 15), monday_end), why
    # weekdays are unchanged: Monday morning → Monday, Thursday 15:00 → Friday
    assert hrkpis.order_deadline(main.OMSOrder(created_at=utc(15, 6), cutoff_at=None))[0] == date(2026, 6, 15)
    assert hrkpis.order_deadline(main.OMSOrder(created_at=utc(11, 13), cutoff_at=None))[0] == date(2026, 6, 12)


class _Resp:
    def __init__(self, status=200, text=""):
        self.status_code, self.text = status, text


def test_push_only_when_paired_and_fingerprint_suppresses_resend(monkeypatch):
    sent = []
    monkeypatch.setattr(hrkpis.httpx, "post", lambda url, json, headers, timeout: sent.append((url, json, headers)) or _Resp())
    monkeypatch.setattr(main, "ERP_INGEST_URL", "")
    hrkpis._sent.clear()
    hrkpis._last_run.clear()
    with main.SessionLocal() as db:
        tenant = _tenant(db)
        tenant.hr_url, tenant.erp_key_ciphertext, tenant.erp_warehouse_code = "", main.encrypt_key("hr-ingest-key"), "W1"
        db.commit()
        # not paired and no ERP_INGEST_URL: nothing leaves the warehouse
        assert hrkpis.push_kpis(db, tenant, min_interval=0, today=date(2026, 6, 11)) == {"skipped": "HR connection not configured"}
        assert sent == []
        # an ERP_INGEST_URL is enough (older deployments), the KPI address is derived from it
        monkeypatch.setattr(main, "ERP_INGEST_URL", "https://hr2.example/api/v1/ops/ingest")
        assert hrkpis.hr_kpis_url(tenant) == "https://hr2.example/api/v1/ext/kpis"
        monkeypatch.setattr(main, "ERP_INGEST_URL", "")
        # paired with HR (对接码): yesterday and today go to {hr}/api/v1/ext/kpis with the ingest key
        tenant.hr_url = "https://hr.example.com"
        db.commit()
        out = hrkpis.push_kpis(db, tenant, min_interval=0, today=date(2026, 6, 11))
        assert out == {"sent": 5}   # 10th: all, KC1, KC2 — 11th: all, KC1
        url, body, headers = sent[-1]
        assert (url, headers["X-API-Key"], body["warehouse_code"]) == ("https://hr.example.com/api/v1/ext/kpis", "hr-ingest-key", "W1")
        assert {(r["day"], r["client"]) for r in body["rows"]} == {("2026-06-10", ""), ("2026-06-10", "KC1"), ("2026-06-10", "KC2"),
                                                                   ("2026-06-11", ""), ("2026-06-11", "KC1")}
        assert "SECRET-SKU" not in json.dumps(body) and "Mustermann" not in json.dumps(body)
        # unchanged: nothing is resent; a throttled round does not even recompute
        assert hrkpis.push_kpis(db, tenant, min_interval=0, today=date(2026, 6, 11)) == {"sent": 0}
        assert hrkpis.push_kpis(db, tenant, today=date(2026, 6, 11)) == {"skipped": "computed recently"}
        assert len(sent) == 1
        # one more exception for KC2 on the 10th: only the rows whose numbers changed go again
        db.add(WmsException(tenant_id=tenant.id, client_code="KC2", category="pack_weight", message="x", dedupe_key="kpi:p1", created_at=utc(10, 11)))
        db.commit()
        assert hrkpis.push_kpis(db, tenant, min_interval=0, today=date(2026, 6, 11)) == {"sent": 2}
        assert {(r["day"], r["client"]) for r in sent[-1][1]["rows"]} == {("2026-06-10", ""), ("2026-06-10", "KC2")}


def test_push_never_raises_and_retries_after_failure(monkeypatch):
    hrkpis._sent.clear()
    hrkpis._last_run.clear()
    monkeypatch.setattr(hrkpis.httpx, "post", lambda url, json, headers, timeout: _Resp(500, "boom"))
    with main.SessionLocal() as db:
        tenant = _tenant(db)
        tenant.hr_url, tenant.erp_key_ciphertext = "https://hr.example.com", main.encrypt_key("hr-ingest-key")
        db.commit()
        out = hrkpis.push_kpis(db, tenant, min_interval=0, today=date(2026, 6, 11))
        assert out["sent"] == 0 and "500" in out["error"]
        assert hrkpis._sent == {} and tenant.id not in hrkpis._last_run   # retried next round

        def unreachable(url, json, headers, timeout):
            raise httpx.ConnectError("no route to host")
        monkeypatch.setattr(hrkpis.httpx, "post", unreachable)
        out = hrkpis.push_kpis(db, tenant, today=date(2026, 6, 11))
        assert out["error"].startswith("ConnectError")
        sent = []
        monkeypatch.setattr(hrkpis.httpx, "post", lambda url, json, headers, timeout: sent.append(json) or _Resp())
        assert hrkpis.push_kpis(db, tenant, today=date(2026, 6, 11))["sent"] >= 5


def teardown_module():
    """Other modules share this database: leave this warehouse unpaired so login-page and outbox tests see only their own."""
    with main.SessionLocal() as db:
        t = db.scalar(select(main.Tenant).where(main.Tenant.slug == SLUG))
        if t is not None:
            t.hr_url, t.erp_key_ciphertext = "", ""
            db.commit()
