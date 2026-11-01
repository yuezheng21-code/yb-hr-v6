"""集团: three companies with their own letterhead and invoice series; contracts only in the right company;
intra-group leasing is detected, priced at cost plus markup and can be invoiced; group templates render."""
import json
import unittest
from datetime import date
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.domain import CustomerContract, WorkAssignment, WorkPackage
from backend.models.employee import Employee
from backend.models.finance import Customer, Invoice
from backend.models.group import LegalEntity
from backend.models.personnel import DocTemplate
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.routers import finance as F
from backend.routers import group as R
from backend.seed.group_templates import TEMPLATES
from backend.services import group as G

SETTINGS = {"company_name": "Gruppe", "company_address": "Zentrale 1", "company_representative": "GF", "social_rate": 0.21,
            "vacation_rate": 0.10, "sick_rate": 0.05, "intercompany_markup": 0.05, "intercompany_tax_treatment": "domestic_standard",
            "vat_rate": 0.19, "invoice_payment_days": 14, "company_timezone": "Europe/Berlin", "holiday_state": "NW"}


class GroupTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        mock.patch("backend.services.settings_store.get_all", return_value=SETTINGS).start()
        mock.patch("backend.services.settings_store.get", side_effect=lambda k: SETTINGS.get(k)).start()
        self.admin = User(username="adm", password_hash="x", display_name="行政", role="admin")
        self.fin = User(username="fin", password_hash="x", display_name="Fin", role="fin")
        self.db.add_all([self.admin, self.fin])
        self.db.commit()
        self.assertEqual(G.seed(self.db), 3)
        self.db.commit()
        self.yb = self.db.scalar(select(LegalEntity).where(LegalEntity.code == "YUANBO"))
        self.r579 = self.db.scalar(select(LegalEntity).where(LegalEntity.code == "RENTAL579"))
        self.cdw = self.db.scalar(select(LegalEntity).where(LegalEntity.code == "CDW"))
        self.r579.aueg_permit_no, self.r579.aueg_permit_unlimited = "AÜG-1", True
        self.yb.address, self.yb.vat_id, self.yb.tax_number = "Yuanstr. 1, 40210 Düsseldorf", "DE111", "133/1"
        self.r579.address, self.r579.vat_id = "Rentalstr. 2, 40210 Düsseldorf", "DE222"
        for t in TEMPLATES:
            self.db.add(DocTemplate(**t))
        self.db.commit()

    def tearDown(self):
        mock.patch.stopall()
        self.db.close()
        self.engine.dispose()

    def test_letterhead_and_invoice_series_per_company(self):
        c = G.company_for(self.db, self.yb.id)
        self.assertEqual((c["company_name"], c["company_vat_id"], c["company_address"]), ("Yuan Bo GmbH", "DE111", "Yuanstr. 1, 40210 Düsseldorf"))
        self.assertEqual(G.company_for(self.db, None)["company_name"], "Gruppe")
        self.assertEqual(G.invoice_prefix(self.yb, date(2026, 11, 3), "service_invoice"), "YB-RE-2026-")
        self.assertEqual(G.invoice_prefix(self.yb, date(2026, 11, 3), "proforma"), "YB-PF-2026-")
        self.assertEqual(G.invoice_prefix(None, date(2026, 11, 3), "service_invoice"), "RE-2026-")

    def test_company_for_never_fills_from_the_global_settings_with_several_companies(self):
        """Three active GmbHs: the global company data belongs to none of them in particular, so a company's empty field stays
        empty — never another GmbH's address, tax number or IBAN on its payslip / invoice / letter."""
        glob = {**SETTINGS, "company_tax_number": "999/999/99999", "company_vat_id": "DE999", "company_iban": "DE00 GLOBAL",
                "company_bank": "Globalbank", "company_register": "AG Global HRB 9", "datev_mandant_nr": "9999"}
        with mock.patch("backend.services.settings_store.get_all", return_value=glob):
            c = G.company_for(self.db, self.cdw.id)  # CDW: nothing filled in but its name
            self.assertEqual(c["company_name"], "CDW Projekt GmbH")
            for key in ("company_address", "company_representative", "company_tax_number", "company_vat_id", "company_iban",
                        "company_bank", "company_register", "datev_mandant_nr"):
                self.assertEqual(c[key], "", key)
            self.assertEqual(c["company_timezone"], "Europe/Berlin")  # non-company settings still come from the settings
            self.assertEqual(c["entity_code"], "CDW")
            self.assertIn("公司地址", F._company_missing(c))  # so invoices / receipts of CDW refuse to issue
            yb = G.company_for(self.db, self.yb.id)
            self.assertEqual((yb["company_vat_id"], yb["company_tax_number"], yb["company_iban"]), ("DE111", "133/1", ""))
            self.assertEqual(G.company_for(self.db, None)["company_iban"], "DE00 GLOBAL")  # no company: the global letterhead
        self.assertEqual(G.missing_fields(self.cdw), ["地址", "商业登记", "总经理", "Steuernummer 或 USt-IdNr.", "IBAN"])
        self.assertEqual(G.missing_fields(self.yb), ["商业登记", "总经理", "IBAN"])

    def test_company_for_keeps_the_global_fallback_with_one_company(self):
        self.yb.status = self.cdw.status = "closed"
        self.db.commit()
        glob = {**SETTINGS, "company_iban": "DE00 GLOBAL", "company_tax_number": "999/999/99999"}
        with mock.patch("backend.services.settings_store.get_all", return_value=glob):
            c = G.company_for(self.db, self.r579.id)
        self.assertEqual(c["company_address"], "Rentalstr. 2, 40210 Düsseldorf")  # its own data wins
        self.assertEqual((c["company_representative"], c["company_iban"], c["company_tax_number"]), ("GF", "DE00 GLOBAL", "999/999/99999"))
        # the global data is the active company's: a closed GmbH next to it does not get it
        with mock.patch("backend.services.settings_store.get_all", return_value=glob):
            closed = G.company_for(self.db, self.cdw.id)
        self.assertEqual((closed["company_representative"], closed["company_iban"], closed["company_address"]), ("", "", ""))
        self.cdw.status = "active"
        self.r579.status = self.yb.status = "closed"
        self.db.commit()
        with mock.patch("backend.services.settings_store.get_all", return_value=glob):
            self.assertEqual(G.company_for(self.db, self.cdw.id)["company_iban"], "DE00 GLOBAL")

    def test_group_page_lists_missing_fields_also_for_readers_without_bank_access(self):
        self.cdw.tax_number = "133/3"  # St.-Nr. is enough; readers do not see it, the server still counts it
        self.db.commit()
        hr = User(username="hr", password_hash="x", display_name="HR", role="hr")
        self.db.add(hr)
        self.db.commit()
        rows = {e["code"]: e for e in R.entities(hr, self.db)}
        self.assertIsNone(rows["CDW"]["tax_number"])
        self.assertNotIn("Steuernummer 或 USt-IdNr.", rows["CDW"]["missing_fields"])
        self.assertIn("IBAN", rows["CDW"]["missing_fields"])
        self.assertEqual(rows["YUANBO"]["missing_fields"], ["商业登记", "总经理", "IBAN"])

    def test_contract_model_must_match_company(self):
        self.assertIsNone(G.check_contract_model(self.yb, "werkvertrag"))
        self.assertIn("不签", G.check_contract_model(self.yb, "aueg"))
        self.assertIsNone(G.check_contract_model(self.r579, "aueg"))
        self.r579.aueg_permit_unlimited, self.r579.aueg_permit_until = False, date(2025, 1, 1)
        self.assertIn("派遣许可", G.check_contract_model(self.r579, "aueg"))
        self.assertIsNone(G.check_contract_model(self.cdw, "dienstvertrag"))

    def _leasing_setup(self):
        cust = Customer(name="Amazon EU", address="Lagerweg 1, 40210 Düsseldorf", country="DE", is_active=True)
        self.db.add(cust)
        self.db.commit()
        contract = CustomerContract(contract_no="C-YB-1", entity_id=self.yb.id, customer_id=cust.id, title="Container", delivery_model="werkvertrag",
                                    effective_from=date(2026, 1, 1), status="active")
        self.db.add(contract)
        self.db.commit()
        from backend.models.warehouse import Warehouse
        self.db.add(Warehouse(code="W1", name="Lager 1", status="active"))
        self.db.commit()
        pkg = WorkPackage(package_no="P1", customer_contract_id=contract.id, customer_id=cust.id, warehouse_code="W1", name="Entladung",
                          delivery_model="werkvertrag", effective_from=date(2026, 1, 1), status="active")
        self.db.add(pkg)
        self.db.commit()
        emp = Employee(emp_no="R1", name="Rental Worker", status="active", source_type="own", entity_id=self.r579.id, hourly_rate=15)
        own = Employee(emp_no="Y1", name="Own Worker", status="active", source_type="own", entity_id=self.yb.id, hourly_rate=15)
        self.db.add_all([emp, own])
        self.db.commit()
        self.db.add(WorkAssignment(employee_id=emp.id, work_package_id=pkg.id, warehouse_code="W1", effective_from=date(2026, 1, 15), status="active"))
        for n, e in ((1, emp), (2, own)):
            self.db.add(Timesheet(ts_no=f"T{n}", employee_id=e.id, emp_no=e.emp_no, emp_name=e.name, work_date=date(2026, 10, 5), warehouse_code="W1",
                                  hours=8, base_rate=15, amount_hourly=120, amount_total=120, settlement_type="hourly", approval_status="booked",
                                  source_type="own", work_package_id=pkg.id))
        self.db.commit()
        return emp, pkg

    def test_intercompany_statement_and_invoice(self):
        emp, _ = self._leasing_setup()
        st = G.statement(self.db, "2026-10")
        self.assertEqual(len(st["pairs"]), 1)  # only the Rental worker on a Yuan Bo package; the own worker is not leased
        pair = st["pairs"][0]
        self.assertEqual((pair["lender"]["code"], pair["borrower"]["code"], pair["hours"]), ("RENTAL579", "YUANBO", 8.0))
        self.assertEqual(pair["cost"], round(120 * 1.36, 2))
        self.assertEqual(pair["charge"], round(120 * 1.36 * 1.05, 2))
        self.assertEqual(pair["lines"][0]["months"], 9)  # since 15.01. → October: equal pay due
        self.assertTrue(pair["lines"][0]["equal_pay_due"])
        self.assertTrue(any("Equal Pay" in w for w in pair["warnings"]))
        inv = G.create_intercompany_invoice(self.db, "2026-10", self.r579.id, self.yb.id, self.fin)
        self.db.commit()
        self.assertEqual((inv.entity_id, inv.customer_name, inv.status), (self.r579.id, "Yuan Bo GmbH", "draft"))
        self.assertAlmostEqual(inv.net, pair["charge"], places=1)
        self.assertEqual(inv.vat_rate, 0.19)
        self.assertEqual(G.statement(self.db, "2026-10")["pairs"][0]["invoice_id"], inv.id)
        with self.assertRaises(ValueError):
            G.create_intercompany_invoice(self.db, "2026-10", self.r579.id, self.yb.id, self.fin)
        # issuing uses Rental 579's own series and letterhead
        self.r579.tax_number = "133/2"
        self.db.commit()
        with mock.patch.object(F, "invoice_pdf", return_value=b"%PDF"), mock.patch.object(F, "store_bytes") as sb:
            sb.return_value.id = 1
            F.issue_invoice(inv.id, date(2026, 11, 3), self.fin, self.db)
        self.assertTrue(inv.invoice_no.startswith("R579-RE-2026-"))

    def test_intercompany_draft_keeps_its_issuing_company(self):
        """r7d: the statement finds its invoice by issuer (_existing_invoice: the lender). Moved to another company, the draft
        leaves that guard and the same hours are invoiced again, one of them by a company without an AÜ permit:
        PUT /entity refuses, and the invoice drawer hides the 开票公司 select for such drafts."""
        from pathlib import Path
        self._leasing_setup()
        inv = G.create_intercompany_invoice(self.db, "2026-10", self.r579.id, self.yb.id, self.fin)
        self.db.commit()
        for target in (self.yb.id, self.cdw.id):
            with self.assertRaises(HTTPException) as cm:
                F.set_invoice_entity(inv.id, F.InvoiceEntityIn(entity_id=target), self.fin, self.db)
            self.assertEqual(cm.exception.status_code, 409)
            self.assertIn("集团内部发票的开票公司由内部结算决定，不能改", cm.exception.detail)
            self.db.rollback()
        self.assertEqual(self.db.get(Invoice, inv.id).entity_id, self.r579.id)
        self.assertEqual(G.statement(self.db, "2026-10")["pairs"][0]["invoice_id"], inv.id)
        with self.assertRaises(ValueError):  # still invoiced once
            G.create_intercompany_invoice(self.db, "2026-10", self.r579.id, self.yb.id, self.fin)
        # an ordinary draft to the same group customer (no intercompany note) still changes its issuer
        manual = Invoice(customer_id=inv.customer_id, customer_name=inv.customer_name, entity_id=self.r579.id, period_from=date(2026, 10, 1),
                         period_to=date(2026, 10, 31), lines="[]", net=0, vat=0, gross=0, status="draft", notes="Sonderleistung")
        self.db.add(manual)
        self.db.commit()
        self.assertEqual(F.set_invoice_entity(manual.id, F.InvoiceEntityIn(entity_id=self.cdw.id), self.fin, self.db)["entity_id"], self.cdw.id)
        fee = Invoice(customer_id=inv.customer_id, customer_name=inv.customer_name, entity_id=self.cdw.id, period_from=date(2026, 10, 1),
                      period_to=date(2026, 10, 31), lines="[]", net=0, vat=0, gross=0, status="draft", notes="Konzernumlage 2026-10")
        self.db.add(fee)
        self.db.commit()
        with self.assertRaises(HTTPException) as cm:  # the shared-services fee draft is found by its issuer the same way
            F.set_invoice_entity(fee.id, F.InvoiceEntityIn(entity_id=self.r579.id), self.fin, self.db)
        self.assertEqual(cm.exception.status_code, 409)
        page =(Path(__file__).resolve().parents[2] / "frontend" / "src" / "pages" / "Finance.jsx").read_text(encoding="utf-8")
        drawer = page[page.index("function InvoiceDrawer("):page.index("const EMPTY_CUST")]
        self.assertIn("Konzernüberlassung|Konzernumlage", drawer)
        self.assertIn("group_entity_id", drawer)
        self.assertIn("!intercompany && <div", drawer)  # the select is rendered only for other drafts
        self.assertIn("customers={customers}", page[:page.index("function InvoiceDrawer(")])

    def test_lender_without_permit_is_flagged(self):
        emp, _ = self._leasing_setup()
        self.r579.aueg_permit_no = None
        self.db.commit()
        st = G.statement(self.db, "2026-10")
        self.assertTrue(any("派遣许可" in w for w in st["pairs"][0]["warnings"]))

    def test_issue_requires_a_company_when_the_group_has_several(self):
        cust = Customer(name="Kunde", address="Weg 1, 40210 Düsseldorf", country="DE", is_active=True)
        self.db.add(cust)
        self.db.commit()
        inv = Invoice(customer_id=cust.id, customer_name=cust.name, customer_address=cust.address, period_from=date(2026, 10, 1),
                      period_to=date(2026, 10, 31), lines=json.dumps([{"description": "x", "qty": 1, "unit": "pauschal", "unit_price": 100}]),
                      net=100, vat=19, gross=119, status="draft")
        self.db.add(inv)
        self.db.commit()
        with self.assertRaises(HTTPException) as cm:
            F.issue_invoice(inv.id, date(2026, 11, 3), self.fin, self.db)
        self.assertIn("开票公司", cm.exception.detail)
        self.assertIsNone(G.default_entity_for_customer(self.db, cust.id))

    def test_group_template_render(self):
        r = R.render("KONZERN_AUE", R.RenderIn(entity_id=self.r579.id, counterparty_entity_id=self.yb.id, values={"rolle_wir": "Verleiher", "rolle_gegen": "Entleiher"}),
                     self.admin, self.db)
        self.assertIn("Rental 579 GmbH", r["html"])
        self.assertIn("Yuan Bo GmbH", r["html"])
        self.assertIn("Erlaubnis Nr. AÜG-1", r["html"])
        self.assertIn("aufschlag", r["missing"])
        with self.assertRaises(HTTPException):
            R.render("KONZERN_AUE", R.RenderIn(entity_id=self.r579.id, counterparty_entity_id=self.r579.id), self.admin, self.db)
        listed = R.templates(self.admin, self.db)
        self.assertEqual({t["code"] for t in listed}, {t["code"] for t in TEMPLATES})
        self.assertEqual(next(t for t in listed if t["code"] == "KUNDE_WERKVERTRAG")["counterparty"], "customer")

    def test_entity_update_validation(self):
        body = R.EntityIn(code="YUANBO", name="Yuan Bo GmbH", roles=["werkvertrag"], aueg_permit_no="X")
        with self.assertRaises(HTTPException):
            R.update_entity(self.yb.id, body, self.admin, self.db)
        body = R.EntityIn(code="YUANBO", name="Yuan Bo GmbH", roles=["werkvertrag", "shared_services"], register_no="AG Düsseldorf HRB 1",
                          iban="de12 3456 7890")
        d = R.update_entity(self.yb.id, body, self.admin, self.db)
        self.assertEqual((d["register_no"], d["iban"]), ("AG Düsseldorf HRB 1", "DE1234567890"))
        with self.assertRaises(HTTPException):
            R.update_entity(self.yb.id, body, self.fin, self.db)


    def test_models_package_registers_the_asset_register(self):
        """`import backend.models` alone must register every table G.statement reads (the asset register for vehicle rent):
        checked in a fresh interpreter, where no other test module has imported backend.models.admin_workspace yet."""
        import os
        import subprocess
        import sys
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        code = ("import sys, backend.models\n"
                "from backend.database import Base\n"
                "sys.exit(0 if {'admin_managed_assets', 'admin_workflow_requests'} <= set(Base.metadata.tables) else 3)\n")
        r = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])


if __name__ == "__main__":
    unittest.main()
