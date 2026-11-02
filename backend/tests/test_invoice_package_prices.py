"""P0-7 账单价格只认工作包：invoice draft lines are grouped per work package and priced with the package's customer price
(WorkPackageRate customer_receivable) valid on each work date — hours by the hourly price, containers by the container price,
operation logs by the piece price of their operation code (or the package-wide piece price) — keep work_package_id + rate_id,
round hourly time per timesheet row / job up to the price's 计费取整 (billing_increment_minutes) with the recorded minutes in the
line detail, fall back to the old sources (warehouse hourly rate, container price, OperationType.client_rate) only without a
package price and then with a warning, word the line by the contract's delivery model (no 'Personaldienstleistung' on a
Werk- / Dienstvertrag line) and print the Leistungsnachweis appendix for Dienstvertrag lines. Dates are fixed."""
import json
import unittest
from datetime import date
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401 - register every table
from backend.database import Base
from backend.models.container import ContainerRecord
from backend.models.domain import CustomerContract, CustomerWarehouseLink, WorkPackage, WorkPackageRate
from backend.models.employee import Employee
from backend.models.finance import Customer, Invoice
from backend.models.operation import OperationLog, OperationType
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.models.verification import VerificationCase
from backend.models.warehouse import Warehouse
from backend.routers import delivery as D
from backend.routers import finance as F
from backend.services import finance_pdf

START, END = date(2026, 9, 1), date(2026, 9, 30)
ALL = {"hours": True, "containers": True, "operations": True}


class InvoicePackagePriceBase(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        db = self.db = sessionmaker(bind=self.engine, autoflush=False, autocommit=False)()
        self.admin = User(username="adm", password_hash="x", display_name="Admin", role="admin")
        db.add_all([self.admin, Warehouse(code="W1", name="Essen", status="active", rate_hourly=25.0, rate_unload_40gp=260.0)])
        self.customer = Customer(name="Lager Kunde GmbH", address="Lagerweg 1\n45127 Essen", warehouse_codes="W1", is_active=True)
        self.other = Customer(name="Anderer Kunde GmbH", warehouse_codes="W1", is_active=True)
        self.emp = Employee(emp_no="E100", name="Max Mustermann", source_type="own", primary_warehouse="W1")
        db.add_all([self.customer, self.other, self.emp])
        db.flush()
        db.add_all([CustomerWarehouseLink(customer_id=self.customer.id, warehouse_code="W1"),
                    CustomerWarehouseLink(customer_id=self.other.id, warehouse_code="W1")])
        db.flush()
        self.n = 0

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    # ── fixtures ────────────────────────────────────────────────────────────────────────────────────────────────
    def package(self, model="aueg", customer=None, no=None, name="Retouren Essen", start=date(2026, 1, 1)):
        customer = customer or self.customer
        self.n += 1
        contract = CustomerContract(contract_no=f"C-{self.n}", customer_id=customer.id, title="Rahmenvertrag",
                                    delivery_model=model, effective_from=start, status="active")
        self.db.add(contract)
        self.db.flush()
        package = WorkPackage(package_no=no or f"WP-{self.n}", customer_contract_id=contract.id, customer_id=customer.id,
                              warehouse_code="W1", name=name, delivery_model=model, effective_from=start, status="active")
        self.db.add(package)
        self.db.flush()
        return package

    def rate(self, package, basis="hour", amount=30.0, start=date(2026, 1, 1), until=None, operation_code=None,
             unit_code=None, increment=None, kind="customer_receivable"):
        unit = unit_code or {"hour": "h", "container": "柜"}.get(basis, "件")
        r = WorkPackageRate(work_package_id=package.id, rate_kind=kind, rate_basis=basis, unit_code=unit,
                            operation_code=operation_code, rate_amount=amount, effective_from=start, effective_until=until,
                            billing_increment_minutes=increment, status="active")
        self.db.add(r)
        self.db.flush()
        return r

    def confirm(self, reference_type, row, kinds):
        for kind in kinds:
            self.n += 1
            self.db.add(VerificationCase(
                case_no=f"VC{self.n}", reference_type=reference_type, reference_id=row.id, kind=kind, revision_no=1,
                employee_id=self.emp.id, work_date=row.work_date, warehouse_code="W1", source_snapshot={},
                status="closed", worker_status="confirmed", client_status="confirmed", employer_status="confirmed"))

    def timesheet(self, day, hours, package=None):
        self.n += 1
        t = Timesheet(ts_no=f"TS-{self.n:04d}", employee_id=self.emp.id, emp_no=self.emp.emp_no, emp_name=self.emp.name,
                      work_date=day, warehouse_code="W1", hours=hours, settlement_type="hourly", approval_status="booked",
                      work_package_id=package.id if package else None)
        self.db.add(t)
        self.db.flush()
        self.confirm("timesheet", t, ["time"])
        return t

    def op_type(self, code, unit="件", client_rate=0.0, name_de=None):
        t = OperationType(code=code, name=code, name_de=name_de or code, unit=unit, client_rate=client_rate)
        self.db.add(t)
        self.db.flush()
        return t

    def op_log(self, op_type, day, qty=0.0, hours=0.0, package=None, ref_no=None):
        self.n += 1
        log = OperationLog(op_no=f"OP-{self.n:04d}", employee_id=self.emp.id, emp_no=self.emp.emp_no, emp_name=self.emp.name,
                           op_type_id=op_type.id, op_code=op_type.code, work_date=day, warehouse_code="W1", qty=qty, hours=hours,
                           ref_no=ref_no, source="manual", status="confirmed", work_package_id=package.id if package else None)
        self.db.add(log)
        self.db.flush()
        kinds = (["piece"] if qty > 0 or not hours else []) + (["time"] if hours > 0 else [])
        self.confirm("operation", log, kinds)
        return log

    def container(self, day, container_type="40HC", load_type="unload", revenue=0.0, package=None):
        self.n += 1
        c = ContainerRecord(cn_no=f"CN-{self.n:04d}", container_no=f"MSKU{self.n:07d}", work_date=day, warehouse_code="W1",
                            container_type=container_type, load_type=load_type, group_size=1,
                            worker_ids=json.dumps([self.emp.id]), client_revenue=revenue, approval_status="wh_approved",
                            work_package_id=package.id if package else None)
        self.db.add(c)
        self.db.flush()
        log = OperationLog(op_no=f"OP-{self.n:04d}C", employee_id=self.emp.id, work_date=day, warehouse_code="W1", qty=1.0,
                           source="container", external_ref=f"container:{c.cn_no}:{self.emp.id}", status="confirmed")
        self.db.add(log)
        self.db.flush()
        self.confirm("operation", log, ["piece"])
        return c

    def build(self, include=None, customer=None):
        self.db.commit()
        return F.build_invoice_lines(self.db, ["W1"], START, END, include or {"hours": True, "containers": False, "operations": False},
                                     customer_id=(customer or self.customer).id)


class HoursTests(InvoicePackagePriceBase):
    def test_hours_are_priced_by_the_package_rate_not_the_warehouse_rate(self):
        package = self.package("aueg")
        rate = self.rate(package, "hour", 31.5)
        first = self.timesheet(date(2026, 9, 2), 8, package)   # linked to the package
        second = self.timesheet(date(2026, 9, 3), 7.5)         # unlinked: the customer's one package at the site that day
        lines, warnings = self.build()
        self.assertEqual(len(lines), 1, lines)
        line = lines[0]
        self.assertEqual((line["qty"], line["unit_price"], line["work_package_id"], line["rate_id"], line["price_source"]),
                         (15.5, 31.5, package.id, rate.id, "work_package_rate"))
        self.assertEqual(line["package_no"], package.package_no)
        self.assertNotIn("warning", line)
        self.assertFalse([w for w in warnings if "旧价格来源" in w], warnings)
        self.assertTrue(line["description"].startswith("Arbeitnehmerüberlassung Lager Essen · Auftrag"), line["description"])
        self.assertIn("(2 Einsätze)", line["description"])
        self.assertEqual([d["ref"] for d in line["detail"]], [first.ts_no, second.ts_no])   # ts_no only: never a worker's name
        self.assertNotIn("Mustermann", json.dumps(line))
        self.assertNotIn("E100", json.dumps(line))

    def test_the_price_version_valid_on_the_work_date(self):
        package = self.package("aueg")
        old = self.rate(package, "hour", 30.0, start=date(2026, 1, 1), until=date(2026, 9, 14))
        new = self.rate(package, "hour", 32.0, start=date(2026, 9, 15))
        self.timesheet(date(2026, 9, 14), 8, package)
        self.timesheet(date(2026, 9, 15), 6, package)
        self.timesheet(date(2026, 9, 16), 2, package)
        lines, _ = self.build()
        self.assertEqual([(l["rate_id"], l["qty"], l["unit_price"]) for l in lines], [(old.id, 8.0, 30.0), (new.id, 8.0, 32.0)])

    def test_package_wide_hourly_price_only_an_operation_only_hourly_price_never_prices_a_timesheet(self):
        package = self.package("aueg")
        self.rate(package, "hour", 55.0, operation_code="PROJ")
        self.timesheet(date(2026, 9, 2), 8, package)
        lines, warnings = self.build()
        self.assertEqual((lines[0]["unit_price"], lines[0]["price_source"]), (25.0, "warehouse_rate"))
        self.assertIn("没有生效的「客户单价（应收）· 每小时」", lines[0]["warning"])

    def test_fifteen_minute_rounding_per_timesheet_row_keeps_the_recorded_minutes(self):
        package = self.package("dienstvertrag", no="CDW-REP-01", name="Reparatur Saugroboter")
        rate = self.rate(package, "hour", 40.0, increment=15)
        self.timesheet(date(2026, 9, 2), 7.2833333, package)   # 437 Min. → 450
        self.timesheet(date(2026, 9, 3), 0.1, package)         # 6 Min. → 15
        self.timesheet(date(2026, 9, 4), 1.5, package)         # 90 Min. → 90 (already on the grid)
        lines, warnings = self.build()
        line = lines[0]
        self.assertEqual((line["rate_id"], line["billing_increment_minutes"], line["minutes"], line["billed_minutes"]),
                         (rate.id, 15, 533.0, 555.0))
        self.assertEqual(line["qty"], 9.25)                    # 555 / 60
        self.assertEqual([(d["minutes"], d["billed_minutes"]) for d in line["detail"]], [(437.0, 450.0), (6.0, 15.0), (90.0, 90.0)])
        self.assertTrue(line["description"].startswith("Reparatur-/Serviceleistung Auftrag CDW-REP-01 (Abrechnung im 15-Minuten-Takt)"),
                        line["description"])
        self.assertIn("erfasst 533 Min., abgerechnet 555 Min.", line["description"])
        self.assertTrue(line["appendix"])
        self.assertEqual(F.billed_minutes(F._row_minutes(0), 15), 0)

    def test_without_an_increment_the_exact_hours(self):
        package = self.package("aueg")
        self.rate(package, "hour", 30.0)
        self.timesheet(date(2026, 9, 2), 7.2833333, package)
        line = self.build()[0][0]
        self.assertEqual((line["qty"], line["billing_increment_minutes"], line["minutes"], line["billed_minutes"]), (7.28, None, 437.0, 437.0))
        self.assertNotIn("Minuten-Takt", line["description"])


class OperationAndContainerTests(InvoicePackagePriceBase):
    def test_piece_by_operation_code_or_the_package_wide_piece_price(self):
        package = self.package("werkvertrag", no="YB-RET-01", name="Retourenbearbeitung")
        inspect = self.op_type("RET_INSPECT", client_rate=9.99, name_de="Retourenprüfung")
        relabel = self.op_type("RELABEL", client_rate=5.0, name_de="Umetikettierung")
        pallets = self.op_type("PAL_WRAP", unit="托", client_rate=4.0, name_de="Palettierung")
        own = self.rate(package, "piece", 1.2, operation_code="RET_INSPECT")
        wide = self.rate(package, "piece", 0.8)                       # 件: also prices RELABEL
        self.rate(package, "piece", 3.0, unit_code="箱")               # another unit: never prices 件 / 托
        self.op_log(inspect, date(2026, 9, 2), qty=100, package=package)
        self.op_log(inspect, date(2026, 9, 3), qty=20)                 # unlinked → the package
        self.op_log(relabel, date(2026, 9, 3), qty=50, package=package)
        self.op_log(pallets, date(2026, 9, 3), qty=4, package=package)
        lines, warnings = self.build({"hours": False, "containers": False, "operations": True})
        by_code = {l.get("rate_id"): l for l in lines}
        self.assertEqual((by_code[own.id]["qty"], by_code[own.id]["unit_price"]), (120.0, 1.2))
        self.assertEqual((by_code[wide.id]["qty"], by_code[wide.id]["unit_price"]), (50.0, 0.8))
        self.assertEqual(by_code[own.id]["description"], "Werkleistung Retourenprüfung – Lager W1 gem. Auftrag YB-RET-01")
        fallback = [l for l in lines if l["price_source"] == "operation_type"]
        self.assertEqual([(l["qty"], l["unit_price"], l["unit"]) for l in fallback], [(4.0, 4.0, "托")])
        self.assertIn("没有生效的「客户单价（应收）· 每件」", fallback[0]["warning"])
        self.assertIn(fallback[0]["warning"], warnings)
        self.assertFalse(any("Personaldienstleistung" in l["description"] for l in lines))

    def test_hourly_operation_rounded_once_per_job(self):
        package = self.package("dienstvertrag", no="CDW-REP-02")
        labor = self.op_type("REP_LABOR", unit="小时", name_de="Reparaturarbeitszeit")
        rate = self.rate(package, "hour", 48.0, operation_code="REP_LABOR", increment=15)
        self.op_log(labor, date(2026, 9, 2), qty=1, hours=20 / 60, package=package, ref_no="RMA-1001")
        self.op_log(labor, date(2026, 9, 2), qty=0, hours=10 / 60, package=package, ref_no="RMA-1001")   # same job: 30 Min. in all
        self.op_log(labor, date(2026, 9, 3), qty=1, hours=7 / 60, package=package, ref_no="RMA-1002")    # 7 Min. → 15
        self.op_log(labor, date(2026, 9, 3), qty=1, hours=0, package=package, ref_no="RMA-1003")         # no time: not billed
        lines, warnings = self.build({"hours": False, "containers": False, "operations": True})
        self.assertEqual(len(lines), 1, lines)
        line = lines[0]
        self.assertEqual((line["rate_id"], line["qty"], line["unit"], line["minutes"], line["billed_minutes"]), (rate.id, 0.75, "Std.", 37.0, 45.0))
        self.assertEqual([(d["ref"], d["minutes"], d["billed_minutes"]) for d in line["detail"]],
                         [("RMA-1001", 30.0, 30.0), ("RMA-1002", 7.0, 15.0)])
        self.assertEqual(line["description"], "Reparatur-/Serviceleistung Auftrag CDW-REP-02 – Reparaturarbeitszeit "
                                              "(Abrechnung im 15-Minuten-Takt) · erfasst 37 Min., abgerechnet 45 Min.")
        self.assertTrue(any("RMA" not in w and "没有工时" in w for w in warnings), warnings)

    def test_container_rate_by_container_code_then_package_wide(self):
        package = self.package("werkvertrag", no="YB-CNT-01", name="Containerentladung")
        own = self.rate(package, "container", 350.0, operation_code="CNT_U40")
        wide = self.rate(package, "container", 280.0)
        self.container(date(2026, 9, 2), "40HC", "unload", revenue=300.0, package=package)
        self.container(date(2026, 9, 3), "20GP", "unload")
        lines, warnings = self.build({"hours": False, "containers": True, "operations": False})
        by_rate = {l["rate_id"]: l for l in lines}
        self.assertEqual((by_rate[own.id]["qty"], by_rate[own.id]["unit_price"], by_rate[own.id]["work_package_id"]), (1, 350.0, package.id))
        self.assertEqual((by_rate[wide.id]["qty"], by_rate[wide.id]["unit_price"]), (1, 280.0))
        self.assertEqual(by_rate[own.id]["description"], "Werkleistung Container 40HC Entladung – Lager W1 gem. Auftrag YB-CNT-01")
        self.assertTrue(any("客户收入和工作包价格不同" in w for w in warnings), warnings)

    def test_container_without_package_price_falls_back_with_a_warning(self):
        self.package("aueg")                                           # a package, but no container price
        self.container(date(2026, 9, 2), "40HC", "unload")
        lines, warnings = self.build({"hours": False, "containers": True, "operations": False})
        self.assertEqual([(l["qty"], l["unit_price"], l["price_source"]) for l in lines], [(1, 260.0, "container_price")])
        self.assertIn("旧价格来源", lines[0]["warning"])


class FallbackAndWordingTests(InvoicePackagePriceBase):
    def test_fallback_without_a_package_uses_the_warehouse_rate_with_a_warning(self):
        self.timesheet(date(2026, 9, 2), 8)
        lines, warnings = self.build()
        line = lines[0]
        self.assertEqual((line["qty"], line["unit_price"], line["price_source"]), (8.0, 25.0, "warehouse_rate"))
        self.assertNotIn("work_package_id", line)
        self.assertIn("作业日没有本客户在这个仓库生效的工作包", line["warning"])
        self.assertIn(line["warning"], warnings)
        # a customer with no contract recorded keeps the old wording
        self.assertEqual(line["description"], "Personaldienstleistung Lager Essen (1 Einsätze)")

    def test_fallback_wording_never_says_personaldienstleistung_for_a_werkvertrag_customer(self):
        self.package("werkvertrag")                                    # no hourly price → fallback
        self.timesheet(date(2026, 9, 2), 8)
        line = self.build()[0][0]
        self.assertEqual(line["price_source"], "warehouse_rate")
        self.assertEqual(line["description"], "Werkleistung Lager Essen (1 Leistungsnachweise)")

    def test_wording_per_delivery_model(self):
        texts = {}
        for model in ("aueg", "werkvertrag", "dienstvertrag"):
            with self.subTest(model=model):
                customer = Customer(name=f"Kunde {model}", warehouse_codes="W1", is_active=True)
                self.db.add(customer)
                self.db.flush()
                self.db.add(CustomerWarehouseLink(customer_id=customer.id, warehouse_code="W1"))
                self.db.flush()
                package = self.package(model, customer=customer, no=f"PKG-{model}", name="Lagerservice")
                self.rate(package, "hour", 30.0, increment=15 if model == "dienstvertrag" else None)
                self.timesheet(date(2026, 9, 2), 8, package)
                lines, warnings = self.build(customer=customer)
                texts[model] = lines[0]["description"]
                if model != "aueg":
                    self.assertNotIn("Personaldienstleistung", texts[model])
                    self.assertNotIn("Überlassung", texts[model])
        self.assertEqual(texts["aueg"], "Arbeitnehmerüberlassung Lager Essen · Auftrag PKG-aueg (1 Einsätze)")
        self.assertEqual(texts["werkvertrag"], "Werkleistung Lagerservice – Lager W1 gem. Auftrag PKG-werkvertrag")
        self.assertTrue(texts["dienstvertrag"].startswith("Reparatur-/Serviceleistung Auftrag PKG-dienstvertrag (Abrechnung im 15-Minuten-Takt)"))

    def test_hourly_werkvertrag_and_double_billing_warnings(self):
        package = self.package("werkvertrag")
        self.rate(package, "hour", 30.0)
        self.rate(package, "hour", 30.0, operation_code="PROJ")
        proj = self.op_type("PROJ", unit="小时")
        self.timesheet(date(2026, 9, 2), 8, package)
        self.op_log(proj, date(2026, 9, 2), hours=2, package=package, ref_no="CO-1")
        lines, warnings = self.build(ALL)
        self.assertTrue(any("隐性派遣" in w for w in warnings), warnings)
        self.assertTrue(any("可能算了两次" in w for w in warnings), warnings)

    def test_rows_linked_to_another_customers_package_are_left_out(self):
        mine = self.package("aueg")
        self.rate(mine, "hour", 30.0)
        theirs = self.package("aueg", customer=self.other)
        self.rate(theirs, "hour", 99.0)
        self.timesheet(date(2026, 9, 2), 8, mine)
        self.timesheet(date(2026, 9, 3), 5, theirs)
        lines, warnings = self.build()
        self.assertEqual([(l["work_package_id"], l["qty"]) for l in lines], [(mine.id, 8.0)])
        self.assertTrue(any("其他客户的工作包" in w for w in warnings), warnings)

    def test_unlinked_row_with_two_packages_takes_the_only_one_with_a_matching_price(self):
        a = self.package("aueg", no="WP-A")
        b = self.package("aueg", no="WP-B")
        rate = self.rate(b, "hour", 33.0)
        self.timesheet(date(2026, 9, 2), 8)
        lines, _ = self.build()
        self.assertEqual((lines[0]["work_package_id"], lines[0]["rate_id"]), (b.id, rate.id))
        self.rate(a, "hour", 34.0)                                     # now both have one: ambiguous → fallback
        lines, _ = self.build()
        self.assertEqual(lines[0]["price_source"], "warehouse_rate")
        self.assertIn("多个工作包", lines[0]["warning"])


class DraftAndPdfTests(InvoicePackagePriceBase):
    def test_create_draft_keeps_the_trace_and_prints_the_leistungsnachweis_for_dienstvertrag(self):
        package = self.package("dienstvertrag", no="CDW-REP-03")
        rate = self.rate(package, "hour", 40.0, increment=15)
        row = self.timesheet(date(2026, 9, 2), 7.2833333, package)
        self.db.commit()
        out = F.create_draft(F.DraftIn(customer_id=self.customer.id, period_from=START, period_to=END,
                                       include={"hours": True, "containers": False, "operations": False}), self.admin, self.db)
        self.assertEqual((out["net"], out["lines"][0]["rate_id"], out["lines"][0]["work_package_id"]), (300.0, rate.id, package.id))
        self.assertFalse(out["warnings"], out["warnings"])
        inv = self.db.get(Invoice, out["id"])
        texts, tables = [], []
        real_para, real_table = finance_pdf.DocBuilder.para, finance_pdf.DocBuilder.table

        def para(builder, text, *args, **kwargs):
            texts.append(text)
            return real_para(builder, text, *args, **kwargs)

        def table(builder, header, rows, *args, **kwargs):
            tables.append((header, rows))
            return real_table(builder, header, rows, *args, **kwargs)

        with mock.patch.object(finance_pdf.DocBuilder, "para", para), mock.patch.object(finance_pdf.DocBuilder, "table", table):
            data = finance_pdf.invoice_pdf({}, inv, json.loads(inv.lines), self.customer)
        self.assertTrue(data.startswith(b"%PDF"))
        self.assertIn("Anlage: Leistungsnachweis (Einzelnachweis je Auftrag)", texts)
        appendix = [rows for header, rows in tables if header[0] == "Pos." and "abgerechnet (Min.)" in header]
        self.assertEqual(appendix, [[["1", "02.09.2026", row.ts_no, "", "437", "450"]]])

    def test_no_appendix_for_aueg_or_werkvertrag(self):
        package = self.package("aueg")
        self.rate(package, "hour", 30.0, increment=15)
        self.timesheet(date(2026, 9, 2), 8, package)
        lines, _ = self.build()
        self.assertFalse(lines[0]["appendix"])
        inv = Invoice(kind="invoice", document_type="service_invoice", customer_name="X", period_from=START, period_to=END,
                      net=0, vat=0, gross=0, vat_rate=0.19, reverse_charge=False)
        texts = []
        real_para = finance_pdf.DocBuilder.para
        with mock.patch.object(finance_pdf.DocBuilder, "para", lambda b, t, *a, **k: (texts.append(t), real_para(b, t, *a, **k))):
            finance_pdf.invoice_pdf({}, inv, lines, None)
        self.assertFalse(any("Leistungsnachweis" in t for t in texts))


class RateApiTests(InvoicePackagePriceBase):
    def post(self, package, **body):
        body.setdefault("rate_kind", "customer_receivable")
        body.setdefault("rate_basis", "hour")
        body.setdefault("rate_amount", 40.0)
        body.setdefault("effective_from", date(2026, 1, 1))
        return D.create_package_rate(package.id, D.RateIn(**body), self.admin, self.db)

    def refused(self, package, **body):
        with self.assertRaises(HTTPException) as ctx:
            self.post(package, **body)
        self.assertEqual(ctx.exception.status_code, 422)
        return str(ctx.exception.detail)

    def test_billing_increment_is_saved_listed_and_checked(self):
        package = self.package("dienstvertrag")
        self.db.commit()
        out = self.post(package, billing_increment_minutes=15, operation_code="REP_LABOR")
        self.assertEqual((out["rate"]["billing_increment_minutes"], out["rate"]["increment_label"]), (15, "每 15 分钟取整（向上）"))
        self.assertIn("计费取整只用于「每小时」", self.refused(package, rate_basis="piece", billing_increment_minutes=15))
        self.assertIn("员工工资不能取整", self.refused(package, rate_kind="employee_payable", rate_amount=15.0, billing_increment_minutes=15))
        self.assertIn("能整除 60", self.refused(package, billing_increment_minutes=7, effective_from=date(2026, 2, 1)))
        self.assertIn("要填整数", self.refused(package, billing_increment_minutes=15.5, effective_from=date(2026, 2, 1)))
        none = self.post(package, billing_increment_minutes=0, effective_from=date(2026, 3, 1))   # 0 / empty = exact hours
        self.assertIsNone(none["rate"]["billing_increment_minutes"])
        self.op_type("REP_LABOR", unit="小时")
        self.db.commit()
        with mock.patch("backend.services.cost_calculator.employer_cost_factor", return_value=1.3):
            listing = D.list_package_rates(package.id, date(2026, 1, 15), self.admin, self.db)
        self.assertIn({"code": "REP_LABOR", "name": "REP_LABOR", "unit": "小时"}, listing["operation_options"])
        self.assertEqual({r["billing_increment_minutes"] for r in listing["rates"]}, {15, None})


if __name__ == "__main__":
    unittest.main()
