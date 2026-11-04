"""SLA 月报 × WMS: daily warehouse KPIs pushed with a real ingest key (warehouse forced to the source's, size limits,
unknown fields dropped), monthly aggregation by numerators and denominators, verdicts against the package's WMS targets,
the minimum-volume shortfall priced with the package's customer rate, and the shortfall invoice draft made through the
finance draft endpoint (fin / admin only). The month under test (May 2026) is fixed, so nothing depends on the clock."""
import hashlib
import json
import unittest
from datetime import date, datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.audit_log import AuditLog
from backend.models.domain import CustomerContract, CustomerWarehouseLink, WorkPackage, WorkPackageRate
from backend.models.finance import Customer, Invoice
from backend.models.group import LegalEntity
from backend.models.operation import IngestSource
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.models.wms_kpi import WmsKpiDaily
from backend.models.work_job import WorkJob
from backend.routers import delivery as D
from backend.routers import external as X
from backend.routers import sla as SLA
from backend.services import sla_report as S

YEAR, MONTH = 2026, 5
KEY = "ybk_test-wms-kpi-ingest-key-0123456789"


def metrics(asn=0, disc=0, due=0, same=0, lines=0, var=0, damage=0, units=0, opened=0, cats=()):
    return {"receiving": {"asn_closed": asn, "asn_with_discrepancy": disc, "boxes_expected": asn * 10, "boxes_received": asn * 10,
                          "accuracy": (asn - disc) / asn if asn else None},
            "outbound": {"orders_due": due, "shipped_same_day": same, "same_day_rate": same / due if due else None},
            "inventory": {"count_lines": lines, "lines_with_variance": var, "accuracy": (lines - var) / lines if lines else None},
            "exceptions": {"opened": opened, "by_category": [{"category": c, "label": label, "count": n} for c, label, n in cats]},
            "damage": {"count": damage, "categories": ["inbound_damaged"], "units_handled": units, "per_10k": None}}


class SlaWmsTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        db = self.db = sessionmaker(bind=self.engine)()
        self.admin = User(username="adm", password_hash="x", display_name="Admin", role="admin")
        self.fin = User(username="fin", password_hash="x", display_name="Fin", role="fin")
        self.mgr = User(username="mgr", password_hash="x", display_name="Mgr", role="mgr")
        self.ops = User(username="ops", password_hash="x", display_name="运营总监", role="operations_director")
        db.add_all([self.admin, self.fin, self.mgr, self.ops, Warehouse(code="W1", name="Essen", status="active"),
                    Warehouse(code="W2", name="Köln", status="active")])
        self.entity = LegalEntity(code="YB", name="Yuan Bo GmbH", invoice_prefix="YB")
        self.customer = Customer(name="Amazon EU", address="Lagerweg 1", country="DE", email="ops@amazon.example", is_active=True)
        db.add_all([self.entity, self.customer])
        db.flush()
        db.add(CustomerWarehouseLink(customer_id=self.customer.id, warehouse_code="W1"))
        self.contract = CustomerContract(contract_no="C-2026-01", entity_id=self.entity.id, customer_id=self.customer.id, title="Amazon Essen",
                                         delivery_model="werkvertrag", effective_from=date(2026, 1, 1), status="active")
        db.add(self.contract)
        db.flush()
        self.package = WorkPackage(package_no="ESS-IN-2026", customer_contract_id=self.contract.id, customer_id=self.customer.id,
                                   warehouse_code="W1", name="Inbound Essen", delivery_model="werkvertrag", effective_from=date(2026, 1, 1),
                                   status="active", min_monthly_volume=1000, min_volume_unit="箱", cancel_notice_days=1, cancel_fee_pct=50,
                                   sla_targets_json=json.dumps({"receiving_accuracy": 0.995, "same_day_rate": 0.97,
                                                                "inventory_accuracy": 0.99, "damage_per_10k": 2}))
        db.add(self.package)
        db.flush()
        db.add(WorkPackageRate(work_package_id=self.package.id, rate_kind="customer_receivable", rate_basis="piece", unit_code="箱",
                               rate_amount=2.5, effective_from=date(2026, 1, 1), status="active"))
        db.add(IngestSource(name="WMS · Essen", system="generic", key_prefix=KEY[:10], key_hash=hashlib.sha256(KEY.encode()).hexdigest(),
                            default_warehouse="W1", scopes="ops:write", enabled=True))
        # 600 boxes unloaded in May against a commitment of 1000
        for i, (day, qty) in enumerate(((4, 400), (6, 200)), start=1):
            started = datetime(YEAR, MONTH, day, 8, 0)
            db.add(WorkJob(job_no=f"J{i}", warehouse_code="W1", title=f"卸柜 {i}", status="done", done_qty=qty, unit="箱",
                           started_at=started, finished_at=started + timedelta(minutes=90)))
        db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def push(self, rows, warehouse_code="W1", key=KEY):
        return X.push_kpis({"warehouse_code": warehouse_code, "rows": rows}, x_api_key=key, db=self.db)

    def test_ingest_forces_the_source_warehouse_and_limits_size(self):
        out = self.push([{"day": "2026-05-04", "client": "", "metrics": {**metrics(asn=10, disc=1), "customer": "Max Mustermann",
                                                                        "receiving": {**metrics(asn=10, disc=1)["receiving"], "sku": "SECRET"}}}])
        self.assertEqual((out["created"], out["updated"], out["warehouse_code"]), (1, 0, "W1"))
        row = self.db.scalar(select(WmsKpiDaily))
        self.assertEqual((row.warehouse_code, row.client, row.day, row.ingest_source_id), ("W1", "", date(2026, 5, 4), 1))
        self.assertNotIn("Mustermann", row.metrics_json)   # unknown fields are dropped, never stored
        self.assertNotIn("SECRET", row.metrics_json)
        self.assertEqual(json.loads(row.metrics_json)["receiving"]["asn_closed"], 10)
        # same (warehouse, client, day) again: overwritten, not duplicated
        self.assertEqual(self.push([{"day": "2026-05-04", "client": "", "metrics": metrics(asn=12, disc=1)}])["updated"], 1)
        self.assertEqual(len(self.db.scalars(select(WmsKpiDaily)).all()), 1)
        # another warehouse in the payload or on a row: 422; too many rows / too big: 413; bad key: 401
        for bad in (lambda: self.push([{"day": "2026-05-05", "client": "", "metrics": metrics()}], warehouse_code="W2"),
                    lambda: self.push([{"day": "2026-05-05", "client": "", "warehouse_code": "W2", "metrics": metrics()}], warehouse_code=""),
                    lambda: self.push([{"day": "05.05.2026", "client": "", "metrics": metrics()}]),
                    lambda: self.push([{"day": "2099-01-01", "client": "", "metrics": metrics()}])):
            with self.assertRaises(HTTPException) as ctx:
                bad()
            self.assertEqual(ctx.exception.status_code, 422)
        with self.assertRaises(HTTPException) as ctx:
            self.push([{"day": "2026-05-05", "client": str(i), "metrics": metrics()} for i in range(61)])
        self.assertEqual(ctx.exception.status_code, 413)
        with self.assertRaises(HTTPException) as ctx:
            self.push([{"day": "2026-05-05", "client": "", "metrics": {"pad": "x" * 21000}}])
        self.assertEqual(ctx.exception.status_code, 413)
        with self.assertRaises(HTTPException) as ctx:
            self.push([{"day": "2026-05-05", "client": "", "metrics": metrics()}], key="ybk_wrong")
        self.assertEqual(ctx.exception.status_code, 401)

    def test_month_aggregates_numerators_and_judges_targets(self):
        self.push([{"day": "2026-05-04", "client": "", "metrics": metrics(asn=10, disc=1, due=100, same=95, lines=100, var=0, damage=1, units=5000,
                                                                          opened=3, cats=[("inbound_damaged", "到货破损", 1), ("order_sla", "发货超时", 2)])},
                   {"day": "2026-05-05", "client": "", "metrics": metrics(asn=90, disc=0, due=100, same=100, lines=100, var=2, damage=0, units=5000,
                                                                          opened=1, cats=[("order_sla", "发货超时", 1)])},
                   {"day": "2026-05-05", "client": "TEMU", "metrics": metrics(asn=1, disc=1)},
                   {"day": "2026-04-30", "client": "", "metrics": metrics(asn=50, disc=50)}])   # April: not in the May report
        r = S.build(self.db, YEAR, MONTH, "W1")
        w = r["wms"]
        self.assertTrue(w["has_data"])
        self.assertEqual(w["days_count"], 2)
        k = {v["key"]: v for v in w["kpis"]}
        # (10 − 1 + 90) / 100 = 0.99, not the average of 0.9 and 1.0
        self.assertEqual((k["receiving_accuracy"]["actual"], k["receiving_accuracy"]["target"], k["receiving_accuracy"]["state"]), (0.99, 0.995, "bad"))
        self.assertEqual((k["same_day_rate"]["actual"], k["same_day_rate"]["state"]), (0.975, "ok"))
        self.assertEqual((k["inventory_accuracy"]["actual"], k["inventory_accuracy"]["state"]), (0.99, "ok"))
        self.assertEqual((k["damage_per_10k"]["actual"], k["damage_per_10k"]["state"]), (1.0, "ok"))
        self.assertEqual(w["exceptions"]["by_category"][0], {"category": "order_sla", "label": "发货超时", "count": 3})
        self.assertIn("99 / 100 张入库单无差异", k["receiving_accuracy"]["text"])
        # the WMS lines are part of the verdict and count as unmet
        wms_lines = [v for v in r["verdict"] if v["kpi"].startswith("wms_")]
        self.assertEqual(len(wms_lines), 4)
        self.assertIn("wms_receiving_accuracy", [v["kpi"] for v in r["verdict"] if v["state"] == "bad"])
        self.assertFalse(r["met"])
        # a named client reads its own WMS row (case-insensitive); jobs without a client have no WMS counterpart
        temu = S.build(self.db, YEAR, MONTH, "W1", "temu")["wms"]
        self.assertEqual(({v["key"]: v["actual"] for v in temu["kpis"]}["receiving_accuracy"], temu["days_count"]), (0.0, 1))
        self.assertFalse(S.build(self.db, YEAR, MONTH, "W1", "")["wms"]["has_data"])
        # renderings carry the WMS table
        md = S.to_markdown(r)
        self.assertIn("## WMS 仓内指标", md)
        self.assertIn("Wareneingang-Genauigkeit", md)
        self.assertIn("99,0 %", md)
        self.assertTrue(S.to_pdf(r).startswith(b"%PDF"))

    def test_without_wms_data_one_line(self):
        r = S.build(self.db, YEAR, MONTH, "W1")
        self.assertFalse(r["wms"]["has_data"])
        lines = [v for v in r["verdict"] if v["kpi"].startswith("wms")]
        self.assertEqual([(v["kpi"], v["text"], v["state"]) for v in lines], [("wms", "本仓未对接 WMS 或本月没有 WMS 数据", "none")])
        self.assertIn("本仓未对接 WMS 或本月没有 WMS 数据", S.to_markdown(r))

    def test_shortfall_priced_with_the_package_rate(self):
        r = S.build(self.db, YEAR, MONTH, "W1")
        s = r["shortfall"]
        self.assertEqual((s["state"], s["min"], s["actual"], s["shortfall"], s["unit"], s["basis"]), ("short", 1000.0, 600.0, 400.0, "箱", "qty"))
        self.assertEqual((s["price"], s["amount"], s["entity_id"]), (2.5, 1000.0, self.entity.id))
        self.assertEqual((s["cancel_notice_days"], s["cancel_fee_pct"]), (1, 50))
        self.assertEqual(r["kpis"]["volume_state"], "bad")
        md = S.to_markdown(r)
        self.assertIn("Mindermengenausgleich", md)
        self.assertIn("系统不会自动收取消费", md)
        self.assertIn(b"%PDF", S.to_pdf(r)[:8])
        # a rate for another unit is not used: 缺单价
        rate = self.db.scalar(select(WorkPackageRate))
        rate.unit_code = "托"
        self.db.commit()
        s = S.build(self.db, YEAR, MONTH, "W1")["shortfall"]
        self.assertEqual((s["state"], s["price"], s["amount"]), ("no_price", None, None))
        self.assertIn("缺单价", s["text"])
        # an hourly package is measured in job hours and priced with the hourly rate
        rate.unit_code, rate.rate_basis, rate.rate_amount = "unit", "hour", 30
        self.package.min_monthly_volume, self.package.min_volume_unit = 10, "Std"
        self.db.commit()
        s = S.build(self.db, YEAR, MONTH, "W1")["shortfall"]
        self.assertEqual((s["basis"], s["actual"], s["shortfall"], s["price"], s["amount"]), ("hours", 0.0, 10.0, 30.0, 300.0))
        # reached: nothing to bill
        self.package.min_monthly_volume, self.package.min_volume_unit = 500, "箱"
        self.db.commit()
        self.assertEqual(S.build(self.db, YEAR, MONTH, "W1")["shortfall"]["state"], "ok")

    def test_shortfall_invoice_draft_through_the_finance_endpoint(self):
        body = SLA.ShortfallInvoiceIn(year=YEAR, month=MONTH, warehouse_code="W1")
        with self.assertRaises(HTTPException) as ctx:
            SLA.shortfall_invoice(body, self.mgr, self.db)
        self.assertEqual(ctx.exception.status_code, 403)
        with self.assertRaises(HTTPException) as ctx:
            SLA.shortfall_invoice(body, self.ops, self.db)
        self.assertEqual(ctx.exception.status_code, 403)
        out = SLA.shortfall_invoice(body, self.fin, self.db)
        inv = self.db.get(Invoice, out["id"])
        self.assertEqual((inv.status, inv.customer_id, inv.entity_id, inv.net, inv.period_from, inv.period_to),
                         ("draft", self.customer.id, self.entity.id, 1000.0, date(2026, 5, 1), date(2026, 5, 31)))
        self.assertAlmostEqual(inv.gross, 1190.0)   # customer default: domestic VAT
        lines = json.loads(inv.lines)
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0]["description"].startswith("Mindermengenausgleich 2026-05 (1.000 − 600 箱 × 2,50 €)"))
        self.assertEqual((lines[0]["qty"], lines[0]["unit_price"], lines[0]["amount"], lines[0]["source"]), (400.0, 2.5, 1000.0, "sla_shortfall"))
        self.assertIsNotNone(self.db.scalar(select(AuditLog).where(AuditLog.action == "sla.shortfall_invoice")))
        # the report links the draft; a second click does not create another one
        self.assertEqual(S.build(self.db, YEAR, MONTH, "W1")["shortfall"]["invoice"]["id"], inv.id)
        with self.assertRaises(HTTPException) as ctx:
            SLA.shortfall_invoice(body, self.admin, self.db)
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(len(self.db.scalars(select(Invoice)).all()), 1)
        # no customer at the site: 400
        with self.assertRaises(HTTPException) as ctx:
            SLA.shortfall_invoice(SLA.ShortfallInvoiceIn(year=YEAR, month=MONTH, warehouse_code="W2"), self.fin, self.db)
        self.assertEqual(ctx.exception.status_code, 400)
        # meta tells the page who may bill
        self.assertEqual((SLA.meta(self.fin, self.db)["can_bill"], SLA.meta(self.ops, self.db)["can_bill"]), (True, False))

    def test_package_form_stores_wms_targets(self):
        body = D.WorkPackageIn(package_no="ess-out-2026", customer_contract_id=self.contract.id, warehouse_code="W1", name="Outbound Essen",
                               delivery_model="werkvertrag", effective_from=date(2026, 2, 1), status="active",
                               sla_targets=D.SlaTargetsIn(receiving_accuracy=0.995, same_day_rate=0.98, damage_per_10k=2))
        out = D.create_work_package(body, self.admin, self.db)
        self.assertEqual(out["sla_targets"], {"receiving_accuracy": 0.995, "same_day_rate": 0.98, "damage_per_10k": 2.0})
        pkg = self.db.get(WorkPackage, out["id"])
        self.assertEqual(S.sla_targets(pkg), {"receiving_accuracy": 0.995, "same_day_rate": 0.98, "damage_per_10k": 2.0})
        # an update without sla_targets keeps them; an explicit empty object clears them
        D.update_work_package(pkg.id, D.WorkPackageIn(**{**body.model_dump(exclude={"sla_targets"}), "name": "Outbound Essen 2"}), self.admin, self.db)
        self.assertEqual(S.sla_targets(self.db.get(WorkPackage, pkg.id))["same_day_rate"], 0.98)
        D.update_work_package(pkg.id, D.WorkPackageIn(**{**body.model_dump(exclude={"sla_targets"}), "sla_targets": {}}), self.admin, self.db)
        self.assertIsNone(self.db.get(WorkPackage, pkg.id).sla_targets_json)

    def test_shortfall_volume_is_the_package_volume_in_the_package_unit(self):
        """Regression: the minimum volume is measured from the package's own jobs in the package unit. A job in another
        unit (or none) is never added to the boxes and never silently dropped, and the report's client filter never
        changes the package's shortfall."""
        bill = SLA.ShortfallInvoiceIn(year=YEAR, month=MONTH, warehouse_code="W1")
        j1, j2 = self.db.scalars(select(WorkJob).order_by(WorkJob.job_no)).all()
        # (a) a pick job in 件 at the same site: 600 箱 + 500 件 is not 1100 箱 → no verdict, no shortfall, no invoice
        j3 = WorkJob(job_no="J3", warehouse_code="W1", title="拣货", status="done", done_qty=500, unit="件",
                     started_at=datetime(YEAR, MONTH, 7, 8, 0), finished_at=datetime(YEAR, MONTH, 7, 10, 0))
        self.db.add(j3)
        self.db.commit()
        r = S.build(self.db, YEAR, MONTH, "W1")
        s = r["shortfall"]
        self.assertEqual((s["state"], s["actual"], s["shortfall"], s["price"], s["amount"]), ("no_volume", None, None, None, None))
        self.assertIn("J3（件）", s["text"])
        self.assertIn("现场派工", s["text"])
        volume = next(v for v in r["verdict"] if v["kpi"] == "volume")
        self.assertEqual((volume["state"], r["kpis"]["volume_state"], volume["actual"]), ("none", "none", None))
        self.assertIn("作业量单位不一致", volume["text"])
        self.assertIn("Einheiten", S._shortfall_de(s))
        self.assertTrue(S.to_pdf(r).startswith(b"%PDF"))
        with self.assertRaises(HTTPException) as ctx:
            SLA.shortfall_invoice(bill, self.fin, self.db)
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("不能计算补差", ctx.exception.detail)
        self.assertEqual(self.db.scalars(select(Invoice)).all(), [])
        # a job without a unit is not silently dropped either
        j3.unit = ""
        self.db.commit()
        s = S.build(self.db, YEAR, MONTH, "W1")["shortfall"]
        self.assertEqual(s["state"], "no_volume")
        self.assertIn("J3（没填单位）", s["text"])
        # the same work recorded in the package unit counts (Karton = 箱): 600 + 500 = 1100 ≥ 1000
        j3.unit = "Karton"
        self.db.commit()
        s = S.build(self.db, YEAR, MONTH, "W1")["shortfall"]
        self.assertEqual((s["state"], s["actual"]), ("ok", 1100.0))
        # (b) back to 600 boxes, one job carries the customer's name: every row of the package shows the package's shortfall
        self.db.delete(j3)
        j1.client = "Amazon EU"
        self.db.commit()
        rows = [x for x in S.overview(self.db, YEAR, MONTH)["rows"] if x["warehouse_code"] == "W1"]
        self.assertEqual(sorted((x["client"], x["shortfall_state"], x["shortfall_amount"]) for x in rows),
                         [("", "short", 1000.0), ("Amazon EU", "short", 1000.0)])
        self.assertEqual(S.build(self.db, YEAR, MONTH, "W1")["shortfall"]["amount"], 1000.0)
        # (c) a second package at the site: jobs without a package can no longer be attributed → no verdict, no bill …
        temu = Customer(name="TEMU Europe", address="Hafenstr. 2", country="DE", is_active=True)
        self.db.add(temu)
        self.db.flush()
        contract = CustomerContract(contract_no="C-2026-02", entity_id=self.entity.id, customer_id=temu.id, title="TEMU Essen",
                                    delivery_model="werkvertrag", effective_from=date(2026, 1, 1), status="active")
        self.db.add(contract)
        self.db.flush()
        other = WorkPackage(package_no="ESS-OUT-2026", customer_contract_id=contract.id, customer_id=temu.id, warehouse_code="W1",
                            name="Outbound Essen", delivery_model="werkvertrag", effective_from=date(2026, 1, 1), status="active")
        self.db.add(other)
        self.db.commit()
        s = S.build(self.db, YEAR, MONTH, "W1", "Amazon EU")["shortfall"]
        self.assertEqual((s["state"], s["amount"]), ("no_volume", None))
        self.assertIn("没有挂工作包", s["text"])
        # … once linked, each package counts only its own jobs (TEMU's 500 boxes are not Amazon's)
        j1.work_package_id = j2.work_package_id = self.package.id
        self.db.add(WorkJob(job_no="J4", warehouse_code="W1", client="TEMU", title="出库", status="done", done_qty=500, unit="箱",
                            work_package_id=other.id, started_at=datetime(YEAR, MONTH, 8, 8, 0), finished_at=datetime(YEAR, MONTH, 8, 9, 0)))
        self.db.commit()
        s = S.build(self.db, YEAR, MONTH, "W1", "Amazon EU")["shortfall"]
        self.assertEqual((s["state"], s["actual"], s["shortfall"], s["amount"]), ("short", 600.0, 400.0, 1000.0))

    def test_shortfall_from_operation_records_only_is_not_billed(self):
        """Regression: without finished jobs the volume would come from operation records, which have no unit."""
        from backend.models.operation import OperationLog
        for j in self.db.scalars(select(WorkJob)).all():
            self.db.delete(j)
        self.db.add(OperationLog(op_no="OP1", work_date=date(YEAR, MONTH, 4), warehouse_code="W1", qty=700, status="confirmed"))
        self.db.commit()
        s = S.build(self.db, YEAR, MONTH, "W1")["shortfall"]
        self.assertEqual((s["state"], s["amount"]), ("no_volume", None))
        self.assertIn("作业记录没有单位", s["text"])

    def test_percent_target_typed_in_the_form_is_met_exactly_at_target(self):
        """Regression: 99.9 % typed in the form arrives as 99.9 / 100 = 0.9990000000000001; 99.9 % actual must be 达标."""
        self.assertNotEqual(99.9 / 100, 0.999)
        self.package.sla_targets_json = json.dumps({"inventory_accuracy": 99.9 / 100, "same_day_rate": 95.2 / 100})   # stored before the fix
        self.db.commit()
        self.push([{"day": "2026-05-04", "client": "", "metrics": metrics(due=1000, same=952, lines=1000, var=1)}])
        r = S.build(self.db, YEAR, MONTH, "W1")
        k = {v["key"]: v for v in r["wms"]["kpis"]}
        self.assertEqual((k["inventory_accuracy"]["actual"], k["inventory_accuracy"]["target"], k["inventory_accuracy"]["state"]), (0.999, 0.999, "ok"))
        self.assertEqual((k["same_day_rate"]["actual"], k["same_day_rate"]["target"], k["same_day_rate"]["state"]), (0.952, 0.952, "ok"))
        self.assertNotIn("wms_inventory_accuracy", [v["kpi"] for v in r["verdict"] if v["state"] == "bad"])
        # new values are stored rounded
        body = D.SlaTargetsIn(inventory_accuracy=99.9 / 100, same_day_rate=95.2 / 100, damage_per_10k=2.0000000001)
        self.assertEqual((body.inventory_accuracy, body.same_day_rate, body.damage_per_10k, body.receiving_accuracy), (0.999, 0.952, 2.0, None))

    def _second_package(self, **kw):
        temu = Customer(name="TEMU Europe", address="Hafenstr. 2", country="DE", is_active=True)
        self.db.add(temu)
        self.db.flush()
        self.db.add(CustomerWarehouseLink(customer_id=temu.id, warehouse_code="W1"))
        contract = CustomerContract(contract_no="C-2026-02", entity_id=self.entity.id, customer_id=temu.id, title="TEMU Essen",
                                    delivery_model="werkvertrag", effective_from=date(2026, 1, 1), status="active")
        self.db.add(contract)
        self.db.flush()
        other = WorkPackage(**{"package_no": "ESS-OUT-2026", "customer_contract_id": contract.id, "customer_id": temu.id, "warehouse_code": "W1",
                               "name": "Outbound Essen", "delivery_model": "werkvertrag", "effective_from": date(2026, 1, 1), "status": "active", **kw})
        self.db.add(other)
        self.db.commit()
        return other

    def test_done_job_that_adds_nothing_does_not_block_the_shortfall(self):
        """Regression: a done job with done_qty 0 adds nothing in any unit, so its blank unit (WorkJob.unit defaults to '')
        or its missing package never blocks the shortfall; only-operation-records months stay unbilled."""
        j0 = WorkJob(job_no="J0", warehouse_code="W1", title="清洁", status="done", done_qty=0,
                     started_at=datetime(YEAR, MONTH, 7, 8, 0), finished_at=datetime(YEAR, MONTH, 7, 9, 0))
        self.db.add(j0)
        self.db.commit()
        self.assertEqual(j0.unit, "")
        s = S.build(self.db, YEAR, MONTH, "W1")["shortfall"]
        self.assertEqual((s["state"], s["actual"], s["shortfall"], s["amount"]), ("short", 600.0, 400.0, 1000.0))
        # at a site with several packages an unlinked job that adds nothing does not block either (real work still does)
        j1, j2 = self.db.scalars(select(WorkJob).where(WorkJob.job_no.in_(("J1", "J2"))).order_by(WorkJob.job_no)).all()
        j1.work_package_id = j2.work_package_id = self.package.id
        self._second_package()
        s = S.build(self.db, YEAR, MONTH, "W1", "Amazon EU")["shortfall"]
        self.assertEqual((s["state"], s["actual"], s["amount"], s["unlinked_jobs"]), ("short", 600.0, 1000.0, []))
        self.assertEqual(SLA.shortfall_invoice(SLA.ShortfallInvoiceIn(year=YEAR, month=MONTH, warehouse_code="W1", client="Amazon EU"),
                                               self.fin, self.db)["net"], 1000.0)
        # a month with only the empty job and unit-less operation records is still not billed on a guess
        from backend.models.operation import OperationLog
        for j in (j1, j2):
            self.db.delete(j)
        self.db.add(OperationLog(op_no="OP1", work_date=date(YEAR, MONTH, 4), warehouse_code="W1", qty=700, status="confirmed"))
        self.db.commit()
        s = S.build(self.db, YEAR, MONTH, "W1", "Amazon EU")["shortfall"]
        self.assertEqual((s["state"], s["amount"]), ("no_volume", None))
        self.assertIn("作业记录没有单位", s["text"])

    def test_package_minimum_without_unit_blames_the_package(self):
        """Regression: a minimum volume without min_volume_unit used to blame the jobs' units (J1（箱）、J2（箱）)."""
        self.package.min_volume_unit = None
        self.db.commit()
        r = S.build(self.db, YEAR, MONTH, "W1")
        s = r["shortfall"]
        self.assertEqual((s["state"], s["actual"], s["amount"]), ("no_volume", None, None))
        self.assertIn("工作包没有填最低承诺量的单位", s["text"])
        self.assertIn("承诺量单位", s["text"])
        self.assertNotIn("J1", s["text"])
        volume = next(v for v in r["verdict"] if v["kpi"] == "volume")
        self.assertIn("工作包没有填最低承诺量的单位", volume["text"])
        self.assertIn("nicht hinterlegt", S._shortfall_de(s))
        with self.assertRaises(HTTPException) as ctx:
            SLA.shortfall_invoice(SLA.ShortfallInvoiceIn(year=YEAR, month=MONTH, warehouse_code="W1"), self.fin, self.db)
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("工作包没有填最低承诺量的单位", ctx.exception.detail)
        # no jobs at all: still not measurable (a minimum without a unit is never billed)
        for j in self.db.scalars(select(WorkJob)).all():
            self.db.delete(j)
        self.db.commit()
        self.assertEqual(S.build(self.db, YEAR, MONTH, "W1")["shortfall"]["state"], "no_volume")
        self.assertEqual(self.db.scalars(select(Invoice)).all(), [])

    def test_unlinked_jobs_blocking_the_shortfall_are_listed_and_can_be_linked(self):
        """Regression: at a site with several packages the report lists which unlinked jobs block the shortfall, and
        现场派工 › 更正 links a job to its package (at the job's site, valid on the job's day); then it is billed."""
        from backend.routers import work_jobs as WJ
        j1, j2 = self.db.scalars(select(WorkJob).order_by(WorkJob.job_no)).all()
        other = self._second_package()
        s = S.build(self.db, YEAR, MONTH, "W1", "Amazon EU")["shortfall"]
        self.assertEqual(s["state"], "no_volume")
        self.assertEqual([(x["id"], x["job_no"], x["day"], x["done_qty"], x["unit"], x["work_package_id"]) for x in s["unlinked_jobs"]],
                         [(j1.id, "J1", "2026-05-04", 400.0, "箱", None), (j2.id, "J2", "2026-05-06", 200.0, "箱", None)])
        self.assertIn("更正", s["text"])
        # a package of another site, or not valid on the job's day, is refused
        far = WorkPackage(package_no="KOE-2026", customer_contract_id=self.contract.id, customer_id=self.customer.id, warehouse_code="W2",
                          name="Köln", delivery_model="werkvertrag", effective_from=date(2026, 1, 1), status="active")
        self.db.add(CustomerWarehouseLink(customer_id=self.customer.id, warehouse_code="W2"))
        self.db.add(far)
        other.effective_from = date(2026, 5, 5)
        self.db.commit()
        for pid in (far.id, other.id):
            with self.assertRaises(HTTPException) as ctx:
                WJ.correct_job(j1.id, WJ.CorrectIn(reason="挂工作包", work_package_id=pid), self.admin, self.db)
            self.assertEqual(ctx.exception.status_code, 400)
        out = WJ.correct_job(j1.id, WJ.CorrectIn(reason="挂工作包", work_package_id=self.package.id), self.admin, self.db)
        self.assertEqual((out["changes"], out["job"]["work_package_id"]), (["工作包 — → ESS-IN-2026"], self.package.id))
        self.assertIn("挂工作包", self.db.scalar(select(AuditLog).where(AuditLog.action == "work_job_corrected")).detail)
        s = S.build(self.db, YEAR, MONTH, "W1", "Amazon EU")["shortfall"]
        self.assertEqual(([x["job_no"] for x in s["unlinked_jobs"]], s["state"]), (["J2"], "no_volume"))
        WJ.correct_job(j2.id, WJ.CorrectIn(reason="挂工作包", work_package_id=self.package.id), self.admin, self.db)
        s = S.build(self.db, YEAR, MONTH, "W1", "Amazon EU")["shortfall"]
        self.assertEqual((s["state"], s["actual"], s["amount"], s["unlinked_jobs"]), ("short", 600.0, 1000.0, []))

    @staticmethod
    def _at(local):
        """Pins the clock the job router and the job services read (local = aware warehouse time)."""
        from contextlib import ExitStack
        from datetime import timezone
        from unittest import mock
        from backend.routers import work_jobs as WJ
        from backend.services import work_jobs as job_service

        class _Now(datetime):
            @classmethod
            def now(cls, tz=None):
                return local.astimezone(tz) if tz else local.astimezone().replace(tzinfo=None)

            @classmethod
            def utcnow(cls):
                return local.astimezone(timezone.utc).replace(tzinfo=None)
        stack = ExitStack()
        for module in (WJ, job_service):
            stack.enter_context(mock.patch.object(module, "datetime", _Now))
        return stack

    def _last_year_package(self):
        """Amazon's package of the previous contract year (until 30.04); self.package is the new one from 01.05."""
        self.package.effective_from = date(2026, 5, 1)
        old = WorkPackage(package_no="ESS-IN-2025", customer_contract_id=self.contract.id, customer_id=self.customer.id, warehouse_code="W1",
                          name="Inbound Essen 2025", delivery_model="werkvertrag", effective_from=date(2025, 5, 1),
                          effective_until=date(2026, 4, 30), status="active")
        self.db.add(old)
        self.db.commit()
        return old

    def test_wms_job_pushed_before_a_contract_year_rollover_counts_on_its_finish_day(self):
        """Regression (over-billing): ingest linked a WMS job to the package valid on the day it was pushed, the SLA month
        counts it on the day it finishes. Pushed 30.04 21:00 (last day of the old contract year) and finished 02.05, it
        stayed on the old package: the new package's May volume missed its 300 boxes (600 instead of 900) and the
        shortfall draft billed 1000.00 instead of 250.00 EUR, with nothing listed. At a site with two customers the job is
        linked automatically to the package its client names on the push day (AÜG separation) and finishing re-resolves
        that link for the finish day, so it counts for the customer's package valid on the day it finished."""
        from backend.routers import work_jobs as WJ
        tz = WJ.OPERATIONAL_TIMEZONE
        old = self._last_year_package()
        self.db.scalar(select(IngestSource)).default_client = "Amazon EU"   # the source names the client
        for j in self.db.scalars(select(WorkJob)).all():
            j.work_package_id = self.package.id
        self._second_package()   # TEMU works at the site too: the client's name tells the job's customer
        push = {"external_ref": "wms:W1:unload:1", "title": "卸柜 夜班", "unit": "箱", "planned_qty": 300}
        with self._at(datetime(2026, 4, 30, 21, 0, tzinfo=tz)):
            WJ.ingest_jobs({"jobs": [push]}, KEY, self.db)
        job = self.db.scalar(select(WorkJob).where(WorkJob.external_ref == "wms:W1:unload:1"))
        self.assertEqual((job.work_package_id, job.package_auto, job.client), (old.id, True, "Amazon EU"))
        with self._at(datetime(2026, 5, 2, 6, 0, tzinfo=tz)):   # the WMS closes it in the new contract year
            WJ.ingest_jobs({"jobs": [{**push, "done_qty": 300, "status": "done"}]}, KEY, self.db)
        self.db.refresh(job)
        self.assertEqual((job.status, job.work_package_id, job.package_auto), ("done", self.package.id, True))
        self.assertIn("ESS-IN-2025 → ESS-IN-2026", self.db.scalar(select(AuditLog).where(AuditLog.action == "work_job_auto_relinked")).detail)
        s = S.build(self.db, YEAR, MONTH, "W1", "Amazon EU")["shortfall"]
        self.assertEqual((s["state"], s["actual"], s["shortfall"], s["amount"]), ("short", 900.0, 100.0, 250.0))
        self.assertEqual(SLA.shortfall_invoice(SLA.ShortfallInvoiceIn(year=YEAR, month=MONTH, warehouse_code="W1", client="Amazon EU"),
                                               self.fin, self.db)["net"], 250.0)

    def test_job_on_a_package_not_valid_on_its_finish_day_blocks_the_shortfall_and_is_listed(self):
        """Regression: a job linked to a package that does not count on the day it finished (here linked by hand to last
        year's package) counted for no package's month: the new package's shortfall was billed on 600 instead of 900
        boxes and unlinked_jobs stayed empty. It now blocks like an unlinked job — also at a site with one package — and
        is listed with its package; once 更正 links it to the package valid that day it is billed."""
        from backend.routers import work_jobs as WJ
        old = self._last_year_package()
        j3 = WorkJob(job_no="J3", warehouse_code="W1", title="卸柜 3", status="done", done_qty=300, unit="箱", work_package_id=old.id,
                     started_at=datetime(2026, 4, 30, 19, 0), finished_at=datetime(2026, 5, 2, 4, 0))
        self.db.add(j3)
        self.db.commit()
        s = S.build(self.db, YEAR, MONTH, "W1")["shortfall"]
        self.assertEqual((s["state"], s["amount"], s["unlinked_total"]), ("no_volume", None, 1))
        self.assertEqual([(x["job_no"], x["day"], x["package_no"]) for x in s["unlinked_jobs"]], [("J3", "2026-05-02", "ESS-IN-2025")])
        self.assertIn("完成那天不生效", s["text"])
        with self.assertRaises(HTTPException) as ctx:
            SLA.shortfall_invoice(SLA.ShortfallInvoiceIn(year=YEAR, month=MONTH, warehouse_code="W1"), self.fin, self.db)
        self.assertEqual(ctx.exception.status_code, 400)
        WJ.correct_job(j3.id, WJ.CorrectIn(reason="挂新合同年的工作包", work_package_id=self.package.id), self.admin, self.db)
        s = S.build(self.db, YEAR, MONTH, "W1")["shortfall"]
        self.assertEqual((s["state"], s["actual"], s["amount"], s["unlinked_jobs"]), ("short", 900.0, 250.0, []))

    def test_correct_links_only_packages_the_sla_month_counts(self):
        """Regression: 更正 accepted a draft package and /work-jobs/packages offered drafts (first in the select); the SLA
        month counts only active / paused / completed packages, so the job stopped blocking but counted for nobody and
        Amazon's shortfall went from blocked to 2000.00 EUR on 200 of 600 boxes. Draft and cancelled packages are refused
        and not offered; a job that is on a draft anyway blocks and is listed."""
        from backend.routers import work_jobs as WJ
        self._second_package()
        draft, cancelled = (WorkPackage(package_no=no, customer_contract_id=self.contract.id, customer_id=self.customer.id, warehouse_code="W1",
                                        name=no, delivery_model="werkvertrag", effective_from=date(2026, 1, 1), status=status)
                            for no, status in (("ESS-DRAFT", "draft"), ("ESS-STORNO", "cancelled")))
        self.db.add_all([draft, cancelled])
        self.db.commit()
        j1, j2 = self.db.scalars(select(WorkJob).order_by(WorkJob.job_no)).all()
        WJ.correct_job(j2.id, WJ.CorrectIn(reason="挂工作包", work_package_id=self.package.id), self.admin, self.db)
        for p in (draft, cancelled):
            with self.assertRaises(HTTPException) as ctx:
                WJ.correct_job(j1.id, WJ.CorrectIn(reason="挂工作包", work_package_id=p.id), self.admin, self.db)
            self.assertEqual(ctx.exception.status_code, 409)
        self.assertIsNone(self.db.get(WorkJob, j1.id).work_package_id)
        self.assertEqual([p["package_no"] for p in WJ.site_packages("W1", self.admin, self.db)], ["ESS-IN-2026", "ESS-OUT-2026"])
        j1.work_package_id = draft.id   # on a draft anyway (linked before this check)
        self.db.commit()
        s = S.build(self.db, YEAR, MONTH, "W1", "Amazon EU")["shortfall"]
        self.assertEqual((s["state"], s["amount"], [(x["job_no"], x["package_no"]) for x in s["unlinked_jobs"]]),
                         ("no_volume", None, [("J1", "ESS-DRAFT")]))
        WJ.correct_job(j1.id, WJ.CorrectIn(reason="挂工作包", work_package_id=self.package.id), self.admin, self.db)
        s = S.build(self.db, YEAR, MONTH, "W1", "Amazon EU")["shortfall"]
        self.assertEqual((s["state"], s["actual"], s["amount"]), ("short", 600.0, 1000.0))

    def test_unlinked_jobs_are_listed_up_to_50_with_the_total(self):
        """Regression: unlinked_jobs had no limit — at a busy site every unlinked job of the month went into the report JSON
        and the SLA page's table. At most 50 are listed, unlinked_total counts them all (the page says 还有 N 条)."""
        self._second_package()
        self.db.add_all([WorkJob(job_no=f"K{i:03d}", warehouse_code="W1", title="拣货", status="done", done_qty=1, unit="箱",
                                 started_at=datetime(YEAR, MONTH, 10, 8, 0), finished_at=datetime(YEAR, MONTH, 10, 9, 0) + timedelta(minutes=i))
                         for i in range(60)])
        self.db.commit()
        s = S.build(self.db, YEAR, MONTH, "W1", "Amazon EU")["shortfall"]
        self.assertEqual((s["state"], len(s["unlinked_jobs"]), s["unlinked_total"]), ("no_volume", S.UNLINKED_JOBS_SHOWN, 62))
        self.assertEqual(S.UNLINKED_JOBS_SHOWN, 50)
        self.assertEqual([x["job_no"] for x in s["unlinked_jobs"][:3]], ["J1", "J2", "K000"])
        self.assertIn("等 62 个", s["text"])

    def _hours_rate(self, package):
        self.db.add(WorkPackageRate(work_package_id=package.id, rate_kind="customer_receivable", rate_basis="hour", unit_code="Std",
                                    rate_amount=30, effective_from=date(2025, 5, 1), status="active"))

    def _hours_rollover(self):
        """Amazon's hours packages A (ESS-IN-2025, until 30.04) and B (self.package, from 01.05), min 10 Std at 30 EUR/h,
        and TEMU's hours package at the same site; no jobs. Returns (A, TEMU's package, shortfall(month, client))."""
        for j in self.db.scalars(select(WorkJob)).all():
            self.db.delete(j)
        old = self._last_year_package()
        for p in (old, self.package):
            p.min_monthly_volume, p.min_volume_unit = 10, "Std"
            self._hours_rate(p)
        temu = self._second_package(min_monthly_volume=5, min_volume_unit="Std")
        self.db.scalar(select(IngestSource)).default_client = "Amazon EU"
        self.db.commit()
        return old, temu, lambda month, client="Amazon EU": S.build(self.db, YEAR, month, "W1", client)["shortfall"]

    def test_hours_package_counts_a_pushed_night_shift_across_a_rollover_by_the_day_it_was_worked(self):
        """Regression (over-billing, hours): ingest linked a WMS job to package A (Amazon, until 30.04) and finishing
        moved the link to B (from 01.05), so the 2 h worked 30.04 22:00–24:00 left A's April (actual 0, 300.00 EUR
        instead of 2 h / 240.00). Hours are split at midnight Berlin and attributed day by day: the pushed job (linked
        automatically to A, re-resolved to B when it finished) counts 2 h for A's April — on a day its automatic link does
        not count it goes by the link's customer, never blocks — and 6 h for B's May, none for TEMU's package."""
        from backend.routers import work_jobs as WJ
        from backend.models.work_job import WorkSession
        tz = WJ.OPERATIONAL_TIMEZONE
        old, temu, shortfall = self._hours_rollover()
        push = {"external_ref": "wms:W1:night:1", "title": "夜班卸柜", "unit": "Std"}
        with self._at(datetime(2026, 4, 30, 20, 0, tzinfo=tz)):
            WJ.ingest_jobs({"jobs": [push]}, KEY, self.db)
        job = self.db.scalar(select(WorkJob).where(WorkJob.external_ref == push["external_ref"]))
        self.assertEqual((job.work_package_id, job.package_auto), (old.id, True))
        self.db.add(WorkSession(job_id=job.id, employee_id=999, started_at=datetime(2026, 4, 30, 20, 0)))   # 22:00 Berlin
        job.status, job.started_at = "in_progress", datetime(2026, 4, 30, 20, 0)
        self.db.commit()
        with self._at(datetime(2026, 5, 1, 6, 0, tzinfo=tz)):
            WJ.ingest_jobs({"jobs": [{**push, "status": "done"}]}, KEY, self.db)
        self.db.refresh(job)
        self.assertEqual((job.status, job.work_package_id, job.package_auto), ("done", self.package.id, True))
        april, may = shortfall(4), shortfall(5)
        self.assertEqual((april["state"], april["actual"], april["amount"]), ("short", 2.0, 240.0))
        self.assertEqual((may["state"], may["actual"], may["amount"]), ("short", 6.0, 120.0))
        self.assertEqual((shortfall(5, "TEMU Europe")["actual"], S.build(self.db, YEAR, 5, "W1", "TEMU Europe")["package"]["package_no"]),
                         (0.0, temu.package_no))   # TEMU's package: none of Amazon's hours

    def test_hours_job_linked_by_hand_counts_only_on_days_its_package_is_valid(self):
        """Regression (hours): a job linked to A by hand and worked 30.04 22:00 – 01.05 06:00 was judged by its finish day
        only, so A's April blocked (no_volume, job listed) although its 2 h belonged to A. It counts for A on the days A is
        valid (2 h, 240.00 EUR); its 6 h after A ended block B's May (listed with its package) — never TEMU's report."""
        from backend.models.work_job import WorkSession
        old, temu, shortfall = self._hours_rollover()
        job = WorkJob(job_no="M1", warehouse_code="W1", title="夜班", status="done", unit="Std", work_package_id=old.id,
                      started_at=datetime(2026, 4, 30, 20, 0), finished_at=datetime(2026, 5, 1, 4, 0))
        self.db.add(job)
        self.db.flush()
        self.db.add(WorkSession(job_id=job.id, employee_id=999, started_at=datetime(2026, 4, 30, 20, 0), ended_at=datetime(2026, 5, 1, 4, 0),
                                end_kind="finish"))
        self.db.commit()
        april, may = shortfall(4), shortfall(5)
        self.assertEqual((april["state"], april["actual"], april["amount"]), ("short", 2.0, 240.0))
        self.assertEqual((may["state"], may["amount"], [(x["job_no"], x["package_no"]) for x in may["unlinked_jobs"]]),
                         ("no_volume", None, [("M1", "ESS-IN-2025")]))
        self.assertIn("作业那天不生效", may["text"])
        temu_may = shortfall(5, "TEMU Europe")
        self.assertEqual((temu_may["actual"], temu_may["unlinked_jobs"]), (0.0, []))

    def test_another_customers_job_never_blocks_this_customers_shortfall(self):
        """Regression (cross-customer block): every done job at the site whose package did not count on its day blocked,
        also TEMU's job on TEMU's draft package (create_job accepts drafts) or on TEMU's package that ended 10.05 (still
        active, still offered): Amazon's May went from short 1000.00 EUR to no_volume with TEMU's job listed. Such a job
        blocks only TEMU's month; an unlinked job whose client names TEMU never blocks Amazon either. Regression
        (r7e, silent drop): T2, TEMU's unlinked job of 21.05 after TEMU's package ended, counted for nobody — it blocks
        TEMU's month now (当天没有有效的工作包)."""
        from backend.routers import work_jobs as WJ
        for j in self.db.scalars(select(WorkJob)).all():
            j.work_package_id = self.package.id   # Amazon's 600 boxes, linked
        temu = self._second_package(status="draft", min_monthly_volume=100, min_volume_unit="箱")
        made = WJ.create_job(WJ.JobIn(warehouse_code="W1", title="TEMU 出库", unit="箱", work_package_id=temu.id), self.admin, self.db)
        job = self.db.get(WorkJob, made["id"])
        job.status, job.done_qty = "done", 500
        job.started_at, job.finished_at = datetime(2026, 5, 20, 8), datetime(2026, 5, 20, 12)
        self.db.add(WorkJob(job_no="T2", warehouse_code="W1", client="TEMU Europe", title="TEMU 拣货", status="done", done_qty=50, unit="箱",
                            started_at=datetime(2026, 5, 21, 8), finished_at=datetime(2026, 5, 21, 9)))   # TEMU's, not linked
        self.db.commit()
        amazon = lambda: S.build(self.db, YEAR, MONTH, "W1", "Amazon EU")["shortfall"]  # noqa: E731
        for status, until in (("draft", None), ("active", date(2026, 5, 10))):
            temu.status, temu.effective_until = status, until
            self.db.commit()
            s = amazon()
            self.assertEqual((s["state"], s["actual"], s["amount"], s["unlinked_jobs"]), ("short", 600.0, 1000.0, []), status)
        # TEMU's own month: its job on the package that ended 10.05 blocks there and is listed, and so does T2 (TEMU's
        # client, no TEMU package valid on 21.05)
        t = S.build(self.db, YEAR, MONTH, "W1", "TEMU Europe")["shortfall"]
        self.assertEqual((t["state"], [(x["job_no"], x["package_no"], x["reason_text"]) for x in t["unlinked_jobs"]]),
                         ("no_volume", [(job.job_no, "ESS-OUT-2026", "挂的工作包当天不生效"), ("T2", None, "当天没有有效的工作包")]))

    def test_mid_month_rollover_counts_unlinked_wms_jobs_for_the_package_valid_that_day(self):
        """Regression: with ingest-time linking only at a site with several packages valid on the push day, a one-client
        site whose contract year rolls over mid-month (A until 15.05, B from 16.05) got no links, and the month's two
        packages made every WMS job block: B's May was no_volume with both jobs listed instead of short 300 → 1750.00 EUR.
        Unlinked jobs count for the customer's one package valid on their finish day: 400 boxes for A, 300 for B."""
        from backend.routers import work_jobs as WJ
        tz = WJ.OPERATIONAL_TIMEZONE
        for j in self.db.scalars(select(WorkJob)).all():
            self.db.delete(j)
        a = self.package
        a.effective_until = date(2026, 5, 15)
        b = WorkPackage(package_no="ESS-IN-2026b", customer_contract_id=self.contract.id, customer_id=self.customer.id, warehouse_code="W1",
                        name="Inbound Essen (new year)", delivery_model="werkvertrag", effective_from=date(2026, 5, 16), status="active",
                        min_monthly_volume=1000, min_volume_unit="箱")
        self.db.add(b)
        self.db.flush()
        self.db.add(WorkPackageRate(work_package_id=b.id, rate_kind="customer_receivable", rate_basis="piece", unit_code="箱",
                                    rate_amount=2.5, effective_from=date(2026, 5, 16), status="active"))
        self.db.commit()
        for n, (day, qty) in enumerate(((10, 400), (20, 300)), start=1):
            push = {"external_ref": f"wms:W1:mid:{n}", "title": f"卸柜 {n}", "unit": "箱"}
            with self._at(datetime(2026, 5, day, 8, 0, tzinfo=tz)):
                WJ.ingest_jobs({"jobs": [push]}, KEY, self.db)
            with self._at(datetime(2026, 5, day, 12, 0, tzinfo=tz)):
                WJ.ingest_jobs({"jobs": [{**push, "done_qty": qty, "status": "done"}]}, KEY, self.db)
        jobs = self.db.scalars(select(WorkJob).order_by(WorkJob.id)).all()
        self.assertEqual([j.work_package_id for j in jobs], [None, None])
        r = S.build(self.db, YEAR, MONTH, "W1")
        s = r["shortfall"]
        self.assertEqual((r["package"]["package_no"], s["state"], s["actual"], s["amount"], s["unlinked_jobs"]),
                         ("ESS-IN-2026b", "short", 300.0, 1750.0, []))
        self.assertEqual(S._volume(self.db, a, *S.month_bounds(YEAR, MONTH))["actual"], 400.0)
        self.assertEqual(SLA.shortfall_invoice(SLA.ShortfallInvoiceIn(year=YEAR, month=MONTH, warehouse_code="W1"), self.fin, self.db)["net"], 1750.0)
        # both of the customer's packages valid on 20.05: that job cannot be attributed — it blocks both and is listed
        a.effective_until = date(2026, 5, 20)
        self.db.commit()
        for p in (a, b):
            v = S._volume(self.db, p, *S.month_bounds(YEAR, MONTH))
            self.assertEqual((v["actual"], [x["job_no"] for x in v["unlinked_jobs"]]), (None, [jobs[1].job_no]))
            self.assertIn("没有挂工作包", v["problem"])

    def _jobs(self, *rows):
        """Replaces the fixture's jobs: (job_no, day in May, qty, client, package) done 08:00–12:00 UTC."""
        for j in self.db.scalars(select(WorkJob)).all():
            self.db.delete(j)
        self.db.flush()
        for no, day, qty, client, package in rows:
            st = datetime(YEAR, MONTH, day, 8, 0)
            self.db.add(WorkJob(job_no=no, warehouse_code="W1", title="卸柜", status="done", done_qty=qty, unit="箱", source="wms",
                                client=client, started_at=st, finished_at=st.replace(hour=12),
                                work_package_id=package.id if package else None))
        self.db.commit()

    def test_work_on_a_day_without_a_valid_package_blocks_instead_of_counting_for_nobody(self):
        """Regression (r7e, over-billing 1000.00 EUR): an unlinked job on a day no package of its customer is valid counted
        for nobody and blocked nobody, while the month's minimum stays the full month. The only package starts 10.05, jobs on
        05.05 (400) and 20.05 (300): short 700 → 1750.00 EUR, nothing listed, with or without client 'Amazon EU' — a
        contract-year gap (A until 15.05, B from 17.05, job on 16.05) the same. Such work blocks every package of its
        customer at the site this month and is listed with 当天没有有效的工作包 — the same as when it is linked to the
        package (mislinked); a job whose client names another customer without a package here blocks nobody."""
        for client in (None, "Amazon EU"):
            self._jobs(("W1", 5, 400, client, None), ("W2", 20, 300, client, None))
            self.package.effective_from = date(2026, 5, 10)
            self.db.commit()
            s = S.build(self.db, YEAR, MONTH, "W1", "Amazon EU")["shortfall"]
            self.assertEqual((s["state"], s["actual"], s["amount"]), ("no_volume", None, None), client)
            self.assertEqual([(x["job_no"], x["reason"], x["reason_text"]) for x in s["unlinked_jobs"]], [("W1", "nopkg", "当天没有有效的工作包")])
            self.assertIn("没有有效的工作包", s["text"])
            self.assertIn("核对工作包的生效日期", s["text"])
            with self.assertRaises(HTTPException) as ctx:
                SLA.shortfall_invoice(SLA.ShortfallInvoiceIn(year=YEAR, month=MONTH, warehouse_code="W1", client="Amazon EU"), self.fin, self.db)
            self.assertEqual(ctx.exception.status_code, 400)
            self.package.effective_from = date(2026, 1, 1)
        # linked to the package by hand: blocks the same way (mislinked), never a different number than unlinked
        self._jobs(("W1", 5, 400, None, self.package), ("W2", 20, 300, None, None))
        self.package.effective_from = date(2026, 5, 10)
        self.db.commit()
        s = S.build(self.db, YEAR, MONTH, "W1", "Amazon EU")["shortfall"]
        self.assertEqual((s["state"], [(x["job_no"], x["reason"]) for x in s["unlinked_jobs"]]), ("no_volume", [("W1", "mislinked")]))
        # a contract-year gap of one day: both of the customer's packages are blocked by the job in the gap
        self.package.effective_from, self.package.effective_until = date(2026, 1, 1), date(2026, 5, 15)
        b = WorkPackage(package_no="ESS-IN-2026b", customer_contract_id=self.contract.id, customer_id=self.customer.id, warehouse_code="W1",
                        name="new year", delivery_model="werkvertrag", effective_from=date(2026, 5, 17), status="active",
                        min_monthly_volume=1000, min_volume_unit="箱")
        self.db.add(b)
        self._jobs(("G1", 16, 500, "Amazon EU", None), ("G2", 20, 300, "Amazon EU", None))
        for p in (self.package, b):
            v = S._volume(self.db, p, *S.month_bounds(YEAR, MONTH))
            self.assertEqual((v["actual"], [(x["job_no"], x["reason"]) for x in v["unlinked_jobs"]]), (None, [("G1", "nopkg")]), p.package_no)
        # TEMU's work on that day (TEMU has no package at the site): TEMU's, never Amazon's — it blocks nobody
        self.db.add(Customer(name="TEMU Europe", address="x", country="DE", is_active=True))
        self._jobs(("T1", 16, 500, "TEMU Europe", None), ("G2", 20, 300, "Amazon EU", None))
        for p, actual in ((self.package, 0.0), (b, 300.0)):
            v = S._volume(self.db, p, *S.month_bounds(YEAR, MONTH))
            self.assertEqual((v["actual"], v.get("unlinked_jobs")), (actual, None), p.package_no)

    def test_unknown_client_on_a_day_without_any_package_blocks_every_customer_at_the_site(self):
        """Regression (r7e): without a client (or with one that names no customer) a job on a day no package at the site is
        valid could be any customer's: it blocks the month of every customer with a package at the site; a job whose
        client names Amazon blocks only Amazon's."""
        temu = self._second_package(min_monthly_volume=100, min_volume_unit="箱", effective_from=date(2026, 5, 10))
        self.package.effective_from = date(2026, 5, 10)
        self.db.commit()
        for client in (None, "AMZ-Lager"):
            self._jobs(("U1", 5, 400, client, None))
            for name in ("Amazon EU", "TEMU Europe"):
                s = S.build(self.db, YEAR, MONTH, "W1", name)["shortfall"]
                self.assertEqual((s["state"], [x["job_no"] for x in s["unlinked_jobs"]]), ("no_volume", ["U1"]), (client, name))
        self._jobs(("U1", 5, 400, "Amazon EU", None))
        self.assertEqual(S.build(self.db, YEAR, MONTH, "W1", "Amazon EU")["shortfall"]["state"], "no_volume")
        r = S.build(self.db, YEAR, MONTH, "W1", "TEMU Europe")
        self.assertEqual((r["package"]["package_no"], r["shortfall"]["actual"], r["shortfall"]["unlinked_jobs"]), (temu.package_no, 0.0, []))

    def test_hours_on_a_day_without_a_valid_package_block_the_hours_shortfall(self):
        """Regression (r7e, hours): a work session on a day no package of the job's customer is valid (B starts 03.05, A
        ended 30.04) was dropped: B's May billed 10 h × 30 = 300.00 EUR on 0 h. Those hours block B's May (listed), never
        TEMU's month."""
        from backend.models.work_job import WorkSession
        old, temu, shortfall = self._hours_rollover()
        self.package.effective_from = date(2026, 5, 3)
        job = WorkJob(job_no="H1", warehouse_code="W1", title="卸柜", status="done", unit="Std", client="Amazon EU", source="wms",
                      started_at=datetime(2026, 5, 1, 8, 0), finished_at=datetime(2026, 5, 1, 12, 0))
        self.db.add(job)
        self.db.flush()
        self.db.add(WorkSession(job_id=job.id, employee_id=999, started_at=datetime(2026, 5, 1, 8, 0), ended_at=datetime(2026, 5, 1, 12, 0),
                                end_kind="finish"))
        self.db.commit()
        may = shortfall(5)
        self.assertEqual((may["state"], may["amount"], [(x["job_no"], x["reason_text"]) for x in may["unlinked_jobs"]]),
                         ("no_volume", None, [("H1", "当天没有有效的工作包")]))
        self.assertIn("作业那天没有有效的工作包", may["text"])
        temu_may = shortfall(5, "TEMU Europe")
        self.assertEqual((temu_may["actual"], temu_may["unlinked_jobs"]), (0.0, []))

    def test_unlinking_an_hours_job_across_a_rollover_bills_both_months(self):
        """Regression (r7e): an hours job linked by hand to A and worked 30.04 22:00 – 01.05 06:00 always left one month
        blocked: 更正 accepts only the finish-day package and could not unlink. 更正 with work_package_id null unlinks it;
        the job keeps its customer (its empty client becomes the package's customer) and both months are billed by the
        day the hours were worked: A's April 2 h → 240.00, B's May 6 h → 120.00. A team leader may not unlink."""
        from backend.routers import work_jobs as WJ
        from backend.models.work_job import WorkSession
        old, temu, shortfall = self._hours_rollover()
        job = WorkJob(job_no="M1", warehouse_code="W1", title="夜班", status="done", unit="Std", work_package_id=old.id,
                      started_at=datetime(2026, 4, 30, 20, 0), finished_at=datetime(2026, 5, 1, 4, 0))
        self.db.add(job)
        self.db.flush()
        self.db.add(WorkSession(job_id=job.id, employee_id=999, started_at=datetime(2026, 4, 30, 20, 0), ended_at=datetime(2026, 5, 1, 4, 0),
                                end_kind="finish"))
        self.db.commit()
        self.assertEqual(shortfall(5)["state"], "no_volume")
        lead = User(username="lead", password_hash="x", display_name="Lead", role="team_leader")
        self.db.add(lead)
        self.db.commit()
        with self.assertRaises(HTTPException) as ctx:
            WJ._unlink_package(self.db, lead, job)
        self.assertEqual(ctx.exception.status_code, 403)
        out = WJ.correct_job(job.id, WJ.CorrectIn(reason="跨合同年的夜班，按天归属", work_package_id=None), self.admin, self.db)
        self.assertEqual(out["changes"], ["工作包 ESS-IN-2025 → —（取消挂接，按客户和日期归属）", "客户 — → Amazon EU"])
        self.db.refresh(job)
        self.assertEqual((job.work_package_id, job.package_auto, job.client), (None, False, "Amazon EU"))
        april, may = shortfall(4), shortfall(5)
        self.assertEqual((april["state"], april["actual"], april["amount"]), ("short", 2.0, 240.0))
        self.assertEqual((may["state"], may["actual"], may["amount"]), ("short", 6.0, 120.0))
        self.assertEqual(shortfall(5, "TEMU Europe")["unlinked_jobs"], [])
        # already unlinked: nothing to unlink
        with self.assertRaises(HTTPException) as ctx:
            WJ.correct_job(job.id, WJ.CorrectIn(reason="再试一次", work_package_id=None), self.admin, self.db)
        self.assertEqual(ctx.exception.detail, "没有需要更正的内容")

    def test_overview_groups_a_client_label_that_names_no_customer_under_the_whole_site_row(self):
        """Regression (r7e): WMS jobs carry the source's default_client; with a label that names no customer ('AMZ' for
        Amazon EU) the overview replaced the whole-site row by an 'AMZ' row without package, customer or shortfall
        (send / invoice from it failed). Such a label is grouped under the whole-site row (ESS-IN-2026, short 1000.00);
        a label that names a customer keeps its own row, and the unknown label's jobs are then in the whole-site row."""
        rows = lambda: [(r["warehouse_code"], r["client"], (r["package"] or {}).get("package_no"), r["shortfall_state"], r["shortfall_amount"])  # noqa: E731
                        for r in S.overview(self.db, YEAR, MONTH)["rows"] if r["warehouse_code"] == "W1"]
        self._jobs(("A1", 4, 400, "AMZ", None), ("A2", 6, 200, "AMZ", None))
        self.assertEqual(rows(), [("W1", None, "ESS-IN-2026", "short", 1000.0)])
        self._jobs(("A1", 4, 400, "Amazon EU", None), ("A2", 6, 200, "AMZ", None))
        self.assertEqual(rows(), [("W1", "Amazon EU", "ESS-IN-2026", "short", 1000.0), ("W1", None, "ESS-IN-2026", "short", 1000.0)])
        self._jobs(("A1", 4, 400, "Amazon EU", None), ("A2", 6, 200, None, None))   # unchanged: jobs without a client get the '' row
        self.assertEqual([r[1] for r in rows()], ["Amazon EU", ""])


if __name__ == "__main__":
    unittest.main()
