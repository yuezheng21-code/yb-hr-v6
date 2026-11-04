"""P0-7 账单价格只认工作包：invoice draft lines are grouped per work package and priced with the package's customer price
(WorkPackageRate customer_receivable) valid on each work date — hours by the hourly price, containers by the container price,
operation logs by the piece price of their operation code (or the package-wide piece price) — keep work_package_id + rate_id,
round hourly time per timesheet row / job up to the price's 计费取整 (billing_increment_minutes) with the recorded minutes in the
line detail, fall back to the old sources (warehouse hourly rate, container price, OperationType.client_rate) only without a
package price and then with a warning, word the line by the contract's delivery model (no 'Personaldienstleistung' on any
line: Arbeitnehmerüberlassung only for AÜ, neutral 'Dienstleistungen' without a contract or with mixed models), print the
Leistungsnachweis appendix for Dienstvertrag lines, drop that trace when the draft's quantity / price is edited, bill hourly
lines at the exact amount of the billed minutes (never higher) and leave out an unlinked row at another customer's package
site. Dates are fixed."""
import io
import json
import re
import unittest
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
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
    def contract(self, model, status="active", customer=None):
        self.n += 1
        contract = CustomerContract(contract_no=f"C-{self.n}", customer_id=(customer or self.customer).id, title="Rahmenvertrag",
                                    delivery_model=model, effective_from=date(2026, 1, 1), status=status)
        self.db.add(contract)
        self.db.flush()
        return contract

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

    def single_site(self):
        """W1 only in this customer's finance list (Customer.warehouse_codes): the other customer's draft never reads it."""
        self.other.warehouse_codes = None
        self.db.flush()

    def assignment(self, package, until=None):
        from backend.models.domain import WorkAssignment
        a = WorkAssignment(employee_id=self.emp.id, work_package_id=package.id, warehouse_code=package.warehouse_code,
                           employer_type="our_company", project_duration="ongoing", effective_from=date(2026, 1, 1),
                           effective_until=until, planned_weekly_hours=0, status="active")
        self.db.add(a)
        self.db.flush()
        return a

    def build(self, include=None, customer=None):
        self.db.commit()
        return F.build_invoice_lines(self.db, ["W1"], START, END, include or {"hours": True, "containers": False, "operations": False},
                                     customer_id=(customer or self.customer).id)


class HoursTests(InvoicePackagePriceBase):
    def test_hours_are_priced_by_the_package_rate_not_the_warehouse_rate(self):
        package = self.package("aueg")
        rate = self.rate(package, "hour", 31.5)
        first = self.timesheet(date(2026, 9, 2), 8, package)   # linked to the package
        second = self.timesheet(date(2026, 9, 3), 7.5, package)   # 0.14: an unlinked row is no longer attached to it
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
        self.op_log(inspect, date(2026, 9, 3), qty=20, package=package)   # 0.14: linked (an unlinked one stays out)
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
        self.container(date(2026, 9, 3), "20GP", "unload", package=package)   # 0.14: linked (an unlinked one stays out)
        lines, warnings = self.build({"hours": False, "containers": True, "operations": False})
        by_rate = {l["rate_id"]: l for l in lines}
        self.assertEqual((by_rate[own.id]["qty"], by_rate[own.id]["unit_price"], by_rate[own.id]["work_package_id"]), (1, 350.0, package.id))
        self.assertEqual((by_rate[wide.id]["qty"], by_rate[wide.id]["unit_price"]), (1, 280.0))
        self.assertEqual(by_rate[own.id]["description"], "Werkleistung Container 40HC Entladung – Lager W1 gem. Auftrag YB-CNT-01")
        self.assertTrue(any("客户收入和工作包价格不同" in w for w in warnings), warnings)

    def test_container_without_package_price_falls_back_with_a_warning(self):
        package = self.package("aueg")                                 # a package, but no container price
        self.container(date(2026, 9, 2), "40HC", "unload", package=package)
        lines, warnings = self.build({"hours": False, "containers": True, "operations": False})
        self.assertEqual([(l["qty"], l["unit_price"], l["price_source"]) for l in lines], [(1, 260.0, "container_price")])
        self.assertIn("旧价格来源", lines[0]["warning"])


class FallbackAndWordingTests(InvoicePackagePriceBase):
    def test_fallback_without_a_package_uses_the_warehouse_rate_with_a_warning(self):
        self.single_site()                                             # a shared site without packages bills nobody
        self.timesheet(date(2026, 9, 2), 8)
        lines, warnings = self.build()
        line = lines[0]
        self.assertEqual((line["qty"], line["unit_price"], line["price_source"]), (8.0, 25.0, "warehouse_rate"))
        self.assertNotIn("work_package_id", line)
        self.assertIn("作业日没有本客户在这个仓库生效的工作包", line["warning"])
        self.assertIn(line["warning"], warnings)
        # a customer with no contract recorded: neutral wording, never 'Personaldienstleistung'
        self.assertEqual(line["description"], "Dienstleistungen Lager Essen (1 Einsätze)")

    def test_fallback_wording_never_says_personaldienstleistung_for_a_werkvertrag_customer(self):
        package = self.package("werkvertrag")                          # no hourly price → fallback
        self.timesheet(date(2026, 9, 2), 8, package)                   # 0.14: linked (an unlinked one stays out)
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

    def test_an_unlinked_row_with_two_packages_is_attached_to_neither(self):
        # 0.14 (G05): before, the only package with a matching price took it (and with two priced ones the warehouse rate)
        a = self.package("aueg", no="WP-A")
        b = self.package("aueg", no="WP-B")
        self.rate(b, "hour", 33.0)
        self.timesheet(date(2026, 9, 2), 8)
        lines, warnings = self.build()
        self.assertEqual(lines, [])
        self.assertTrue(any("没挂工作包，未计入本账单" in w and "待归属" in w for w in warnings), warnings)
        self.rate(a, "hour", 34.0)
        lines, warnings = self.build()
        self.assertEqual(lines, [])
        self.assertFalse([w for w in warnings if "旧价格来源" in w], warnings)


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
        self.assertIn("只能选 6、12、15、30 或 60", self.refused(package, billing_increment_minutes=7, effective_from=date(2026, 2, 1)))
        self.assertIn("要填整数", self.refused(package, billing_increment_minutes=15.5, effective_from=date(2026, 2, 1)))
        none = self.post(package, billing_increment_minutes=0, effective_from=date(2026, 3, 1))   # 0 / empty = exact hours
        self.assertIsNone(none["rate"]["billing_increment_minutes"])
        self.op_type("REP_LABOR", unit="小时")
        self.db.commit()
        with mock.patch("backend.services.cost_calculator.employer_cost_factor", return_value=1.3):
            listing = D.list_package_rates(package.id, date(2026, 1, 15), self.admin, self.db)
        self.assertIn({"code": "REP_LABOR", "name": "REP_LABOR", "unit": "小时"}, listing["operation_options"])
        self.assertEqual({r["billing_increment_minutes"] for r in listing["rates"]}, {15, None})


class FallbackContractWordingTests(InvoicePackagePriceBase):
    """The hours line without a package price is worded by the customer's contracts in the period, draft ones included
    (the invoicing company is already taken from a draft contract: group.default_entity_for_customer)."""

    def setUp(self):
        super().setUp()
        self.single_site()                                             # a shared site without packages bills nobody

    def fallback_line(self):
        self.timesheet(date(2026, 9, 2), 8)
        lines, warnings = self.build()
        self.assertEqual(lines[0]["price_source"], "warehouse_rate", lines)
        self.assertNotIn("Personaldienstleistung", lines[0]["description"])
        return lines[0], warnings

    def test_a_draft_dienstvertrag_contract_is_not_worded_as_staffing(self):
        self.contract("dienstvertrag", status="draft")
        line, _ = self.fallback_line()
        self.assertEqual(line["description"], "Serviceleistung Lager Essen (1 Leistungsnachweise)")

    def test_a_draft_werkvertrag_contract_is_not_worded_as_staffing(self):
        self.contract("werkvertrag", status="draft")
        line, _ = self.fallback_line()
        self.assertEqual(line["description"], "Werkleistung Lager Essen (1 Leistungsnachweise)")

    def test_only_aueg_contracts_say_arbeitnehmerueberlassung(self):
        self.contract("aueg")
        line, _ = self.fallback_line()
        self.assertEqual(line["description"], "Arbeitnehmerüberlassung Lager Essen (1 Einsätze)")

    def test_a_cancelled_contract_does_not_count(self):
        self.contract("aueg", status="cancelled")
        line, _ = self.fallback_line()
        self.assertEqual(line["description"], "Dienstleistungen Lager Essen (1 Einsätze)")

    def test_mixed_models_are_worded_neutrally_with_a_warning(self):
        self.contract("aueg")
        self.contract("dienstvertrag", status="draft")
        line, warnings = self.fallback_line()
        self.assertEqual(line["description"], "Dienstleistungen Lager Essen (1 Einsätze)")
        self.assertNotIn("Überlassung", line["description"])
        mixed = [w for w in warnings if "不同交付模式" in w]
        self.assertEqual(len(mixed), 1, warnings)
        self.assertIn("Arbeitnehmerüberlassung / Dienstvertrag", mixed[0])
        self.assertIn("挂到对应的工作包", mixed[0])

    def test_one_model_gives_no_mixed_warning(self):
        self.contract("dienstvertrag", status="draft")
        _, warnings = self.fallback_line()
        self.assertFalse([w for w in warnings if "不同交付模式" in w], warnings)

    def test_mixed_werkvertrag_and_dienstvertrag_do_not_speak_of_staffing(self):
        self.contract("werkvertrag")
        self.contract("dienstvertrag")
        line, warnings = self.fallback_line()
        mixed = [w for w in warnings if "不同交付模式" in w]
        self.assertEqual(len(mixed), 1, warnings)
        self.assertIn("承揽和服务合同的工时不能合在一行开", mixed[0])
        self.assertNotIn("派遣", mixed[0])                             # was: 派遣（AÜ）和承揽 / 服务合同… with no AÜ contract
        self.assertNotIn("AÜ", mixed[0])

    def test_mixed_with_aueg_names_the_staffing_contract(self):
        self.contract("aueg")
        self.contract("werkvertrag")
        _, warnings = self.fallback_line()
        mixed = [w for w in warnings if "不同交付模式" in w]
        self.assertIn("派遣（AÜ）和承揽合同的工时不能合在一行开", mixed[0])


class DraftEditTraceTests(InvoicePackagePriceBase):
    """update_invoice: a line whose quantity / price is edited no longer carries the Leistungsnachweis, the minutes or the
    package price trace; an unchanged line keeps them."""

    def dienstvertrag_draft(self):
        package = self.package("dienstvertrag", no="CDW-REP-09")
        self.rate(package, "hour", 40.0, increment=15)
        self.timesheet(date(2026, 9, 2), 7.2833333, package)   # 437 → 450 Min. = 7,5 h
        self.db.commit()
        out = F.create_draft(F.DraftIn(customer_id=self.customer.id, period_from=START, period_to=END,
                                       include={"hours": True, "containers": False, "operations": False}), self.admin, self.db)
        return package, out

    def save(self, out, **changes):
        line = dict(out["lines"][0])
        line.update(changes)
        F.update_invoice(out["id"], F.InvoiceUpdate(lines=[line]), self.admin, self.db)
        inv = self.db.get(Invoice, out["id"])
        return inv, json.loads(inv.lines)[0]

    def pdf_texts(self, inv):
        texts = []
        real_para = finance_pdf.DocBuilder.para
        with mock.patch.object(finance_pdf.DocBuilder, "para", lambda b, t, *a, **k: (texts.append(t), real_para(b, t, *a, **k))):
            finance_pdf.invoice_pdf({}, inv, json.loads(inv.lines), self.customer)
        return texts

    def test_an_unchanged_line_keeps_the_trace_and_the_appendix(self):
        package, out = self.dienstvertrag_draft()
        inv, line = self.save(out, qty="7.5", unit_price="40")   # typed back as text: still the same numbers
        self.assertEqual((line["price_source"], line["billed_minutes"], line["appendix"]), ("work_package_rate", 450.0, True))
        self.assertIsNotNone(line["rate_id"])
        self.assertNotIn("warning", line)
        self.assertIn("Anlage: Leistungsnachweis (Einzelnachweis je Auftrag)", self.pdf_texts(inv))

    def test_an_edited_quantity_drops_the_stale_appendix_and_minutes(self):
        package, out = self.dienstvertrag_draft()
        inv, line = self.save(out, qty=10)
        for key in ("detail", "appendix", "minutes", "billed_minutes", "rate_id", "billing_increment_minutes"):
            self.assertNotIn(key, line)
        self.assertEqual((line["price_source"], line["work_package_id"], line["qty"], line["amount"]), ("manual", package.id, 10.0, 400.0))
        self.assertIn("abgerechnet", line["warning"])                 # the description still states the old minutes
        self.assertIn(line["warning"], F.get_invoice(out["id"], self.admin, self.db)["warnings"])
        self.assertFalse(any("Leistungsnachweis" in t for t in self.pdf_texts(inv)))
        # saved again unchanged: still manual, the hint stays until the text is fixed
        inv, again = self.save({"id": out["id"], "lines": [line]})
        self.assertEqual((again["price_source"], again.get("rate_id")), ("manual", None))
        self.assertIn("warning", again)

    def test_an_edited_price_drops_the_package_price_trace(self):
        package = self.package("aueg")
        self.rate(package, "hour", 30.0)
        self.timesheet(date(2026, 9, 2), 8, package)
        self.db.commit()
        out = F.create_draft(F.DraftIn(customer_id=self.customer.id, period_from=START, period_to=END,
                                       include={"hours": True, "containers": False, "operations": False}), self.admin, self.db)
        inv, line = self.save(out, unit_price=35.0)
        self.assertEqual((line["unit_price"], line["price_source"], line.get("rate_id"), line["work_package_id"]),
                         (35.0, "manual", None, package.id))
        self.assertNotIn("warning", line)                            # no minutes text in an AÜ line without an increment
        self.assertEqual(inv.net, 280.0)


class ExactHourlyAmountTests(InvoicePackagePriceBase):
    """An hourly line's amount (qty × price, as _totals, storno and XRechnung compute it) is the exact amount of the billed
    minutes, never higher; new prices take only the increments whose hours are a finite decimal."""

    def amount(self, qty, price):
        lines = [{"description": "x", "qty": qty, "unit_price": price}]
        F._totals(Invoice(kind="invoice", vat_rate=0.19, reverse_charge=False), lines)
        return lines[0]["amount"]

    def exact(self, minutes, price):
        return float((Decimal(minutes) * Decimal(str(price)) / 60).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

    def test_a_stored_ten_minute_increment_bills_the_exact_amount(self):
        package = self.package("dienstvertrag", no="CDW-REP-10")
        self.rate(package, "hour", 95.0, increment=10)               # saved before 10 was refused
        self.timesheet(date(2026, 9, 2), 0.1, package)               # 6 Min. → 10 Min.
        self.db.commit()
        out = F.create_draft(F.DraftIn(customer_id=self.customer.id, period_from=START, period_to=END,
                                       include={"hours": True, "containers": False, "operations": False}), self.admin, self.db)
        self.assertEqual((out["lines"][0]["billed_minutes"], out["net"]), (10.0, 15.83))   # was 0,1667 × 95 = 15,84
        self.assertEqual(out["lines"][0]["amount"], self.amount(out["lines"][0]["qty"], 95.0))
        self.assertTrue(any("每 10 分钟取整" in w and "6、12、15、30 或 60" in w for w in out["warnings"]), out["warnings"])

    def test_exact_minutes_of_an_hourly_operation_are_billed_exactly(self):
        package = self.package("dienstvertrag", no="CDW-REP-11")
        labor = self.op_type("REP_LABOR", unit="小时", name_de="Reparaturarbeitszeit")
        self.rate(package, "hour", 95.0, operation_code="REP_LABOR")  # no increment: the recorded minutes
        self.op_log(labor, date(2026, 9, 2), qty=1, hours=10 / 60, package=package, ref_no="RMA-2001")
        lines, warnings = self.build({"hours": False, "containers": False, "operations": True})
        self.assertEqual(self.amount(lines[0]["qty"], lines[0]["unit_price"]), 15.83)
        self.assertFalse([w for w in warnings if "分钟取整" in w], warnings)

    def test_billed_hours_never_exceed_the_minutes_and_are_exact_up_to_100_euro(self):
        for price in (12.34, 47.5, 95.0, 99.99, 100.0, 133.33, 250.0):
            for minutes in range(1, 241):
                with self.subTest(price=price, minutes=minutes):
                    got = self.amount(F._billed_hours(Decimal(minutes), price), price)
                    self.assertLessEqual(got, self.exact(minutes, price))
                    if price <= 100:
                        self.assertEqual(got, self.exact(minutes, price))

    def test_exact_increments_keep_their_plain_hours(self):
        for increment in (6, 12, 15, 30, 60):
            for minutes in range(increment, 601, increment):
                self.assertEqual(F._billed_hours(Decimal(minutes), 95.0), minutes / 60)

    def post_rate(self, package, day, increment):
        return D.create_package_rate(package.id, D.RateIn(rate_kind="customer_receivable", rate_basis="hour", rate_amount=95.0,
                                                          effective_from=day, billing_increment_minutes=increment), self.admin, self.db)

    def test_the_api_takes_only_exact_increments(self):
        package = self.package("dienstvertrag")
        self.db.commit()
        for n, increment in enumerate((5, 10, 20, 3)):
            with self.subTest(increment=increment):
                with self.assertRaises(HTTPException) as ctx:
                    self.post_rate(package, date(2026, 1, 1 + n), increment)
                self.assertEqual(ctx.exception.status_code, 422)
                self.assertIn("只能选 6、12、15、30 或 60", str(ctx.exception.detail))
                self.assertIn("不会多收", str(ctx.exception.detail))
        with self.assertRaises(HTTPException) as ctx:
            D._billing_increment("customer_receivable", "hour", 10)
        self.assertIn("10 分钟 = 0,1666… 小时", str(ctx.exception.detail))
        for n, increment in enumerate((6, 12, 15, 30, 60)):
            self.assertEqual(self.post_rate(package, date(2026, 2, 1 + n), increment)["rate"]["billing_increment_minutes"], increment)

    def test_the_rate_editor_offers_only_exact_increments(self):
        source = (Path(__file__).resolve().parents[2] / "frontend" / "src" / "pages" / "DeliverySetup.jsx").read_text(encoding="utf-8")
        offered = re.search(r"const BILLING_INCREMENTS = \[(.*?)\];", source).group(1)
        self.assertEqual([int(m) for m in re.findall(r"\['(\d+)'", offered)], [6, 12, 15, 30, 60])


class WerkvertragHourlyHintTests(InvoicePackagePriceBase):
    def test_an_hourly_operation_price_on_a_werkvertrag_package_gets_the_disguised_leasing_hint(self):
        package = self.package("werkvertrag", no="YB-REP-01")
        labor = self.op_type("REP_LABOR", unit="小时")
        self.rate(package, "hour", 52.0, operation_code="REP_LABOR")
        self.op_log(labor, date(2026, 9, 5), hours=2.0, ref_no="RMA-9", package=package)   # 0.14: linked
        lines, warnings = self.build({"hours": False, "containers": False, "operations": True})
        self.assertEqual((lines[0]["qty"], lines[0]["unit"]), (2.0, "Std."))
        hints = [w for w in warnings if "隐性派遣" in w]
        self.assertEqual(len(hints), 1, warnings)
        self.assertIn("YB-REP-01", hints[0])

    def test_no_hint_for_a_dienstvertrag_hourly_operation(self):
        package = self.package("dienstvertrag")
        labor = self.op_type("REP_LABOR", unit="小时")
        self.rate(package, "hour", 52.0, operation_code="REP_LABOR")
        self.op_log(labor, date(2026, 9, 5), hours=2.0, ref_no="RMA-9", package=package)
        lines, warnings = self.build({"hours": False, "containers": False, "operations": True})
        self.assertEqual(len(lines), 1, lines)
        self.assertFalse([w for w in warnings if "隐性派遣" in w], warnings)


class SharedSiteTests(InvoicePackagePriceBase):
    """An unlinked row at a site shared by two customers is billed to one customer at most."""

    def both(self, include=None):
        mine, mine_warnings = self.build(include)
        theirs, _ = self.build(include, customer=self.other)
        return mine, mine_warnings, theirs

    def test_an_unlinked_row_at_the_other_customers_package_site_is_left_out(self):
        theirs_package = self.package("aueg", customer=self.other, no="WP-B")
        self.rate(theirs_package, "hour", 33.0)
        self.timesheet(date(2026, 9, 2), 8)
        mine, warnings, theirs = self.both()
        self.assertEqual(mine, [])                                   # was: 8 h on the warehouse rate, besides B's 8 h
        self.assertEqual(theirs, [])                                 # 0.14: B's draft no longer attaches it to WP-B either
        site = [w for w in warnings if "需先确认归属" in w]
        self.assertEqual(len(site), 1, warnings)
        self.assertIn("这条工时没挂工作包，在客户 Anderer Kunde GmbH 的工作包现场（WP-B）", site[0])
        self.assertFalse([w for w in warnings if "旧价格来源" in w], warnings)

    def test_the_other_customers_package_without_a_price_still_claims_its_site(self):
        self.package("aueg", customer=self.other, no="WP-B")         # B bills it on the warehouse rate fallback
        self.timesheet(date(2026, 9, 2), 8)
        self.timesheet(date(2026, 9, 3), 4)
        mine, warnings, theirs = self.both()
        self.assertEqual(mine, [])
        self.assertEqual(theirs, [])                                 # 0.14: was 12 h on B's warehouse rate fallback
        self.assertTrue(any("2 条工时没挂工作包" in w for w in warnings), warnings)

    def test_an_unlinked_row_priced_only_by_this_customer_waits_for_its_assignment(self):
        mine_package = self.package("aueg", no="WP-A")
        self.rate(mine_package, "hour", 30.0)
        self.package("aueg", customer=self.other, no="WP-B")         # B's package, no hourly price
        row = self.timesheet(date(2026, 9, 2), 8)
        mine, warnings, theirs = self.both()
        self.assertEqual((mine, theirs), ([], []))                   # 0.14: was billed to A (its package priced it)
        self.assertTrue(any("待归属" in w for w in warnings), warnings)
        row.work_package_id = mine_package.id                         # assigned by hand
        mine, _, theirs = self.both()
        self.assertEqual([(l["qty"], l["work_package_id"]) for l in mine], [(8.0, mine_package.id)])
        self.assertEqual(theirs, [])

    def test_both_customers_pricing_the_row_bill_it_to_neither(self):
        self.rate(self.package("aueg", no="WP-A"), "hour", 30.0)
        self.rate(self.package("aueg", customer=self.other, no="WP-B"), "hour", 33.0)
        self.timesheet(date(2026, 9, 2), 8)
        mine, warnings, theirs = self.both()
        self.assertEqual((mine, theirs), ([], []))
        self.assertTrue(any("WP-B" in w and "需先确认归属" in w for w in warnings), warnings)

    def test_an_unlinked_container_at_the_other_customers_site_is_left_out(self):
        self.rate(self.package("werkvertrag", customer=self.other, no="WP-B"), "container", 350.0)
        self.container(date(2026, 9, 2), "40HC", "unload")
        include = {"hours": False, "containers": True, "operations": False}
        mine, warnings, theirs = self.both(include)
        self.assertEqual(mine, [])
        self.assertEqual(theirs, [])                                 # 0.14: was attached to B's only package
        self.assertTrue(any("这个柜没挂工作包" in w for w in warnings), warnings)

    def test_the_other_customers_package_outside_the_work_date_does_not_claim_it(self):
        later = self.package("aueg", customer=self.other, no="WP-B", start=date(2026, 9, 10))
        self.rate(later, "hour", 33.0, start=date(2026, 9, 10))
        self.timesheet(date(2026, 9, 2), 8)                          # before B's package starts: nobody's package that day
        mine, warnings, theirs = self.both()
        self.assertFalse([w for w in warnings if "需先确认归属" in w], warnings)
        # W1 is in both customers' finance lists and no package runs on 2 Sept: billed by neither (was: by both)
        self.assertEqual((mine, theirs), ([], []))
        self.assertTrue(any("W1 是多个客户共用的现场" in w for w in warnings), warnings)
        self.single_site()                                           # W1 only in A's finance list: A's fallback row
        mine, warnings = self.build()
        self.assertEqual([(l["qty"], l["price_source"]) for l in mine], [(8.0, "warehouse_rate")])
        self.assertFalse([w for w in warnings if "需先确认归属" in w or "共用的现场" in w], warnings)

    def test_a_single_customer_site_bills_linked_rows_and_lists_unlinked_ones(self):
        package = self.package("aueg")
        self.rate(package, "hour", 30.0)
        self.timesheet(date(2026, 9, 2), 8, package)
        self.timesheet(date(2026, 9, 3), 4)                          # 0.14: no longer attached to the only package
        mine, warnings = self.build()
        self.assertEqual([(l["qty"], l["work_package_id"]) for l in mine], [(8.0, package.id)])
        self.assertFalse([w for w in warnings if "需先确认归属" in w], warnings)
        self.assertTrue(any("这条工时没挂工作包，未计入本账单" in w and package.package_no in w for w in warnings), warnings)

    def test_the_remedy_is_worded_per_record_kind(self):
        theirs = self.package("werkvertrag", customer=self.other, no="WP-B")
        self.rate(theirs, "hour", 33.0)
        self.rate(theirs, "container", 350.0)
        self.rate(theirs, "piece", 1.0)
        self.timesheet(date(2026, 9, 2), 8)
        self.container(date(2026, 9, 2), "40HC", "unload")
        self.op_log(self.op_type("RET_INSPECT"), date(2026, 9, 2), qty=10)
        _, warnings = self.build(ALL)
        site = {kind: [w for w in warnings if "需先确认归属" in w and f"{kind}没挂工作包" in w]
                for kind in ("这条工时", "这个柜", "这条作业记录")}
        self.assertTrue(all(len(v) == 1 for v in site.values()), warnings)
        for kind in ("这条工时", "这个柜"):       # timesheets / containers cannot be linked after creation
            self.assertIn("核对归属后在草稿里手工加一行，或以后让工人按派工打卡", site[kind][0])
            self.assertNotIn("在记录上挂", site[kind][0])
        self.assertIn("在现场派工 › 更正里给任务挂工作包", site["这条作业记录"][0])
        self.assertNotIn("在记录上挂", site["这条作业记录"][0])


class FinanceListSiteTests(InvoicePackagePriceBase):
    """Which customer's draft reads a site is its finance warehouse list (Customer.warehouse_codes), not its delivery
    links / packages: another customer's package decides an unlinked row only where that customer's list has the site, and
    at a site in several lists with nobody's package that day an unlinked row is billed only to the customer the record
    names (placement, client label), else to nobody with a warning."""

    def draft(self, customer, include):
        """The customer's own draft (create_draft: the sites of its finance list)."""
        self.db.commit()
        out = F.create_draft(F.DraftIn(customer_id=customer.id, period_from=START, period_to=END, include=include),
                             self.admin, self.db)
        return out["lines"], out["warnings"]

    def both(self, include=None):
        include = include or {"hours": True, "containers": False, "operations": False}
        return (*self.draft(self.customer, include), *self.draft(self.other, include))

    def test_a_package_of_a_customer_whose_finance_list_lacks_the_site_does_not_claim_it(self):
        theirs = self.package("aueg", customer=self.other, no="WP-B")
        self.rate(theirs, "hour", 33.0)
        self.other.warehouse_codes = "W2"                              # B's draft never reads W1
        self.timesheet(date(2026, 9, 2), 8)
        mine, warnings = self.build()
        # was: left out here as B's (B's package site) and never billed by B's draft either
        self.assertEqual([(l["qty"], l["unit_price"], l["price_source"]) for l in mine], [(8.0, 25.0, "warehouse_rate")])
        self.assertFalse([w for w in warnings if "需先确认归属" in w], warnings)
        hint = [w for w in warnings if "关联仓库" in w and "WP-B" in w]
        self.assertEqual(len(hint), 1, warnings)
        self.assertIn("客户 Anderer Kunde GmbH", hint[0])
        self.assertIn("没有 W1", hint[0])

    def test_with_its_own_price_the_customer_bills_it_at_the_package_price(self):
        mine = self.package("aueg", no="WP-A")
        self.rate(mine, "hour", 30.0)
        self.rate(self.package("aueg", customer=self.other, no="WP-B"), "hour", 33.0)
        self.other.warehouse_codes = ""                                # B's list is empty
        row = self.timesheet(date(2026, 9, 2), 8)
        lines, warnings = self.build()
        self.assertEqual(lines, [])                                    # 0.14: unlinked → 待归属, not attached to WP-A
        self.assertTrue(any("待归属" in w for w in warnings), warnings)
        self.assertTrue(any("关联仓库" in w and "WP-B" in w for w in warnings), warnings)
        row.work_package_id = mine.id
        lines, warnings = self.build()
        self.assertEqual([(l["qty"], l["work_package_id"]) for l in lines], [(8.0, mine.id)])

    def test_a_row_linked_to_such_a_package_warns_about_that_list(self):
        theirs = self.package("aueg", customer=self.other, no="WP-B")
        self.rate(theirs, "hour", 33.0)
        self.other.warehouse_codes = "W2"
        self.timesheet(date(2026, 9, 2), 8, theirs)
        lines, warnings = self.build()
        self.assertEqual(lines, [])                                    # B's work: never billed to A
        self.assertTrue(any("关联仓库" in w and "WP-B" in w for w in warnings), warnings)

    def test_a_shared_site_without_packages_bills_nobody_and_warns_both(self):
        self.timesheet(date(2026, 9, 2), 8)
        self.container(date(2026, 9, 2), "40HC", "unload")
        include = {"hours": True, "containers": True, "operations": False}
        mine, mine_warnings, theirs, their_warnings = self.both(include)
        self.assertEqual((mine, theirs), ([], []))                     # was: 8 h + 1 container on BOTH drafts
        for warnings in (mine_warnings, their_warnings):
            self.assertTrue(any(w.startswith("W1 是多个客户共用的现场") and "这条工时不知道属于哪个客户，没有计入，请核对后手工加行" in w
                                for w in warnings), warnings)
            self.assertTrue(any("这个柜不知道属于哪个客户" in w for w in warnings), warnings)
            self.assertFalse([w for w in warnings if "旧价格来源" in w], warnings)

    def test_a_single_customer_site_without_packages_is_unchanged(self):
        self.single_site()
        self.timesheet(date(2026, 9, 2), 8)
        self.container(date(2026, 9, 2), "40HC", "unload")
        include = {"hours": True, "containers": True, "operations": False}
        mine, mine_warnings, theirs, _ = self.both(include)
        self.assertEqual(sorted((l["source"], l["qty"], l["unit_price"], l["price_source"]) for l in mine),
                         [("containers", 1, 260.0, "container_price"), ("hours", 8.0, 25.0, "warehouse_rate")])
        self.assertEqual(theirs, [])
        self.assertFalse([w for w in mine_warnings if "共用的现场" in w], mine_warnings)

    def test_the_placement_of_a_timesheet_names_the_customer_at_a_shared_site(self):
        ended = self.package("aueg", no="WP-A")                        # A's package ended before the work date
        ended.effective_until = date(2026, 8, 31)
        row = self.timesheet(date(2026, 9, 2), 8)
        row.work_assignment_id = self.assignment(ended).id
        mine, mine_warnings, theirs, their_warnings = self.both()
        self.assertEqual([(l["qty"], l["price_source"]) for l in mine], [(8.0, "warehouse_rate")])
        self.assertEqual(theirs, [])                                   # was: also on B's draft
        self.assertTrue(any("属于客户 Lager Kunde GmbH" in w for w in their_warnings), their_warnings)
        self.assertFalse([w for w in mine_warnings if "共用的现场" in w], mine_warnings)

    def test_the_client_label_of_an_operation_names_the_customer_at_a_shared_site(self):
        op_type = self.op_type("PACK", client_rate=2.0)
        log = self.op_log(op_type, date(2026, 9, 2), qty=10)
        log.client = "Lager Kunde"                                     # names A only (the SLA report's name rule)
        include = {"hours": False, "containers": False, "operations": True}
        mine, _, theirs, their_warnings = self.both(include)
        self.assertEqual([(l["qty"], l["unit_price"]) for l in mine], [(10.0, 2.0)])
        self.assertEqual(theirs, [])
        self.assertTrue(any("属于客户 Lager Kunde GmbH" in w for w in their_warnings), their_warnings)
        log.client = "Kunde GmbH"                                      # names both: nobody's
        mine, mine_warnings, theirs, _ = self.both(include)
        self.assertEqual((mine, theirs), ([], []))
        self.assertTrue(any("这条作业记录不知道属于哪个客户" in w for w in mine_warnings), mine_warnings)

    def test_an_inactive_customer_still_listing_the_site_does_not_share_it(self):
        self.other.is_active = False                                   # former customer, its 关联仓库 still has W1
        self.timesheet(date(2026, 9, 2), 8)
        log = self.op_log(self.op_type("PACK", client_rate=2.0), date(2026, 9, 2), qty=10)
        log.client = "Anderer Kunde"                                   # this record names the former customer
        include = {"hours": True, "containers": False, "operations": True}
        mine, warnings, theirs, _ = self.both(include)
        # was: W1 counted as shared with the former customer, the timesheet billed by nobody (0 €)
        self.assertEqual([(l["source"], l["qty"], l["unit_price"], l["price_source"]) for l in mine],
                         [("hours", 8.0, 25.0, "warehouse_rate")])
        self.assertEqual([(l["source"], l["qty"]) for l in theirs], [("operations", 10.0)])   # every row on one draft only
        self.assertIn("客户 Anderer Kunde GmbH 已停用，但它的「关联仓库」里还有 W1：请在「财务 › 客户」里去掉", warnings)
        self.assertIn("Lager W1：这条作业记录按记录上的派工或客户标记属于客户 Anderer Kunde GmbH，未计入本账单", warnings)
        self.assertFalse([w for w in warnings if "共用的现场" in w], warnings)
        self.contract("aueg", customer=self.other)                     # a contract running in the period: still invoiceable
        mine, warnings, theirs, _ = self.both(include)
        self.assertEqual(mine, [])
        self.assertEqual([(l["source"], l["qty"]) for l in theirs], [("operations", 10.0)])
        self.assertTrue(any(w.startswith("W1 是多个客户共用的现场") for w in warnings), warnings)
        self.assertFalse([w for w in warnings if "已停用" in w], warnings)

    def test_a_placement_on_a_package_of_a_customer_whose_list_lacks_the_site_is_not_billed_here(self):
        theirs = self.package("aueg", customer=self.other, no="WP-B")
        self.rate(theirs, "hour", 33.0)
        self.other.warehouse_codes = "W2"                              # W1 only in A's finance list
        row = self.timesheet(date(2026, 9, 2), 8)
        row.work_assignment_id = self.assignment(theirs).id            # placed on B's package
        self.timesheet(date(2026, 9, 3), 4)                            # no placement: A's as before
        lines, warnings = self.build()
        # was: both rows billed to A at the warehouse rate (12 h)
        self.assertEqual([(l["qty"], l["price_source"]) for l in lines], [(4.0, "warehouse_rate")])
        self.assertIn("Lager W1：这条工时按记录上的派工属于客户 Anderer Kunde GmbH，未计入本账单", warnings)
        self.assertFalse([w for w in warnings if "共用的现场" in w], warnings)


class RetiredIncrementShortfallTests(InvoicePackagePriceBase):
    def test_the_warning_states_the_actual_shortfall(self):
        package = self.package("dienstvertrag", no="CDW-REP-12")
        self.rate(package, "hour", 600.0, increment=10)                # saved before 10 was refused
        self.timesheet(date(2026, 9, 2), 0.1, package)                 # 6 Min. → 10 Min.
        lines, warnings = self.build()
        exact = (Decimal(10) * Decimal("600") / 60).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        billed = (Decimal(str(lines[0]["qty"])) * Decimal("600")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        self.assertEqual(exact - billed, Decimal("0.04"))
        hint = [w for w in warnings if "每 10 分钟取整" in w]
        self.assertEqual(len(hint), 1, warnings)
        self.assertNotIn("可能少 1 分", hint[0])                        # was: always "可能少 1 分"
        self.assertIn("少 0.04 €", hint[0])

    def test_no_shortfall_is_stated_as_none(self):
        package = self.package("dienstvertrag", no="CDW-REP-13")
        self.rate(package, "hour", 95.0, increment=10)
        self.timesheet(date(2026, 9, 2), 0.1, package)
        _, warnings = self.build()
        hint = [w for w in warnings if "每 10 分钟取整" in w]
        self.assertIn("金额与按计费分钟算的一致", hint[0])
        self.assertNotIn("可能少", hint[0])


class QuotationExportWordingTests(unittest.TestCase):
    """The quotation Excel's hourly line (a quotation without items) is worded by the quotation's project type."""

    def hourly_label(self, project_type):
        from openpyxl import load_workbook
        from backend.models.quotation import Quotation
        from backend.services.export_service import export_quotation_xlsx
        q = Quotation(quote_no="Q-1", client_name="Kunde", project_type=project_type, status="draft", quote_hourly_rate=31.5)
        ws = load_workbook(io.BytesIO(export_quotation_xlsx(q, [])))["Angebot"]
        rows = [r for r in ws.iter_rows(min_row=13, values_only=True) if r[2] == "Std."]
        self.assertEqual(len(rows), 1)
        return rows[0][1]

    def test_wording_by_project_type(self):
        self.assertEqual(self.hourly_label("dispatch"), "Arbeitnehmerüberlassung (Stundensatz)")
        self.assertEqual(self.hourly_label("werkvertrag"), "Werkleistung (Stundensatz)")
        self.assertEqual(self.hourly_label("dienstvertrag"), "Serviceleistung (Stundensatz)")
        for unknown in ("cross_docking", None, ""):
            self.assertEqual(self.hourly_label(unknown), "Dienstleistung (Stundensatz)")
        for project_type in ("dispatch", "werkvertrag", "dienstvertrag", "cross_docking", None):
            self.assertNotIn("Personaldienstleistung", self.hourly_label(project_type))
            self.assertNotIn("Stundenlohn", self.hourly_label(project_type))


if __name__ == "__main__":
    unittest.main()
