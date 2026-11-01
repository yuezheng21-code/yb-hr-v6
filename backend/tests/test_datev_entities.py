"""DATEV per group company: each GmbH is its own DATEV client (Mandant) at the tax adviser, so LODAS / payroll CSV /
Buchungsstapel are exported per company, with that company's Mandantennummer, and records without a company are
left out of every export and listed by the check. Payslips carry the employer company's letterhead."""
import io
import unittest
from datetime import date
from unittest import mock

from fastapi import HTTPException
from pypdf import PdfReader
from sqlalchemy import create_engine, true
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.domain import CustomerContract, WorkPackage
from backend.models.employee import Employee
from backend.models.finance import Customer, Invoice, Payslip
from backend.models.group import LegalEntity
from backend.models.settlement import SupplierSettlement
from backend.models.supplier import Supplier
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.routers import finance as F
from backend.services import payroll_cycle as P
from backend.services import settings_store
from backend.services.settlement_calc import calc_settlement, compute_hours

PERIOD = "2026-10"


class DatevFixture(unittest.TestCase):
    """Two companies with different Mandant numbers, one employee in each, one employee without a company,
    a booked October shift for each, and one issued invoice per company plus one without a company."""

    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.fin = User(username="fin", password_hash="x", display_name="Fin", role="fin")
        self.hr = User(username="hr", password_hash="x", display_name="HR", role="hr")
        self.settings = dict(settings_store.DEFAULTS, datev_berater_nr="4711", datev_mandant_nr="9999",
                             lodas_la_hours="100", lodas_la_bonus="300", company_name="Global Settings GmbH")
        mock.patch.object(settings_store, "get_all", lambda: dict(self.settings)).start()
        mock.patch.object(settings_store, "get", lambda k: self.settings.get(k, settings_store.DEFAULTS.get(k))).start()
        # tripartite verification is covered elsewhere; here every booked row counts
        mock.patch.object(P, "_base_filter", lambda: (Timesheet.approval_status == "booked", Timesheet.source_type == "own")).start()
        mock.patch.object(F, "timesheet_tripartite_verified_condition", lambda: true()).start()
        self.a = LegalEntity(code="YUANBO", name="Yuan Bo GmbH", short_name="Yuan Bo", datev_mandant_nr="1001",
                             address="Werkstr. 1, 40210 Düsseldorf", tax_number="103/111/11111", status="active")
        self.b = LegalEntity(code="RENTAL579", name="Rental 579 GmbH", short_name="Rental 579", datev_mandant_nr="2002",
                             address="Mietweg 5, 47051 Duisburg", tax_number="134/222/22222", status="active")
        self.db.add_all([self.fin, self.hr, self.a, self.b])
        self.db.flush()
        self.ea = Employee(emp_no="A1", name="Anna A", hourly_rate=15, status="active", source_type="own",
                           datev_pnr="101", entity_id=self.a.id)
        self.eb = Employee(emp_no="B1", name="Bernd B", hourly_rate=15, status="active", source_type="own",
                           datev_pnr="201", entity_id=self.b.id)
        self.eu = Employee(emp_no="U1", name="Uwe U", hourly_rate=15, status="active", source_type="own", datev_pnr="301")
        self.db.add_all([self.ea, self.eb, self.eu])
        self.customer = Customer(name="Kunde GmbH")
        self.db.add(self.customer)
        self.db.commit()
        self.n = 0
        for emp in (self.ea, self.eb, self.eu):
            self.ts(emp, date(2026, 10, 5))
        self.invoice("YB-RE-2026-00001", self.a.id, 100)
        self.invoice("R579-RE-2026-00001", self.b.id, 200)
        self.invoice("RE-2026-00009", None, 300)
        self.db.commit()

    def tearDown(self):
        mock.patch.stopall()
        self.db.close()
        self.engine.dispose()

    # ── helpers ────────────────────────────────────────────────────────────
    def ts(self, emp, day, source="own", supplier_id=None, package_id=None):
        self.n += 1
        hours = compute_hours("08:00", "16:00")
        t = Timesheet(ts_no=f"T{self.n}", employee_id=emp.id, emp_no=emp.emp_no, emp_name=emp.name, work_date=day,
                      warehouse_code="W1", start_time="08:00", end_time="16:00", hours=hours, base_rate=15.0,
                      settlement_type="hourly", approval_status="booked", source_type=source, supplier_id=supplier_id,
                      work_package_id=package_id, **calc_settlement("hourly", hours, 15.0))
        self.db.add(t)
        self.db.commit()
        return t

    def invoice(self, no, entity_id, net):
        self.db.add(Invoice(kind="invoice", document_type="service_invoice", customer_id=self.customer.id, entity_id=entity_id,
                            customer_name=self.customer.name, period_from=date(2026, 10, 1), period_to=date(2026, 10, 31),
                            invoice_no=no, issue_date=date(2026, 10, 31), status="issued", net=net, vat=0, gross=net,
                            tax_treatment="domestic_standard"))

    @staticmethod
    def body(resp, enc="cp1252"):
        return resp.body.decode(enc)

    @staticmethod
    def filename(resp):
        return resp.headers["content-disposition"]

    def lodas(self, entity_id):
        return F.datev_lodas(PERIOD, entity_id, self.fin, self.db)

    def buchungsstapel(self, entity_id):
        return F.datev_export(PERIOD, None, None, entity_id, self.fin, self.db)


class DatevPerEntityTests(DatevFixture):
    # ── payroll ────────────────────────────────────────────────────────────
    def test_lodas_per_entity_contains_only_its_employees_and_its_mandant(self):
        text = self.body(self.lodas(self.a.id))
        self.assertIn("MandantNr=1001", text)
        self.assertIn("BeraterNr=4711", text)  # adviser number stays global
        self.assertIn(";101;", text)
        self.assertNotIn(";201;", text)
        self.assertNotIn(";301;", text)  # employee without employer company: in no export
        self.assertNotIn("MandantNr=9999", text)
        self.assertIn("LODAS_YUANBO_2026-10.txt", self.filename(self.lodas(self.a.id)))
        text_b = self.body(self.lodas(self.b.id))
        self.assertIn("MandantNr=2002", text_b)
        self.assertIn(";201;", text_b)
        self.assertNotIn(";101;", text_b)

    def test_payroll_csv_per_entity(self):
        resp = F.payroll_csv(PERIOD, self.b.id, self.hr, self.db)
        text = self.body(resp, "utf-8")
        self.assertIn("Bernd B", text)
        self.assertNotIn("Anna A", text)
        self.assertNotIn("Uwe U", text)
        self.assertIn("Lohnvorerfassung_RENTAL579_2026-10.csv", self.filename(resp))

    def test_entity_is_required_when_there_are_several_companies(self):
        for call in (lambda: self.lodas(None), lambda: F.payroll_csv(PERIOD, None, self.hr, self.db),
                     lambda: self.buchungsstapel(None)):
            with self.assertRaises(HTTPException) as refused:
                call()
            self.assertEqual(refused.exception.status_code, 400)
            self.assertEqual(refused.exception.detail, F.DATEV_PICK_ENTITY)

    def test_missing_entity_mandant_never_falls_back_to_the_global_one(self):
        self.a.datev_mandant_nr = None
        self.db.commit()
        for call in (lambda: self.lodas(self.a.id), lambda: self.buchungsstapel(self.a.id)):
            with self.assertRaises(HTTPException) as refused:
                call()
            self.assertEqual(refused.exception.status_code, 400)
            self.assertEqual(refused.exception.detail, F.DATEV_NEED_MANDANT)
        with self.assertRaises(HTTPException) as unknown:
            self.lodas(999)
        self.assertEqual(unknown.exception.status_code, 404)

    # ── check ──────────────────────────────────────────────────────────────
    def test_check_has_one_block_per_entity_and_lists_unassigned_records(self):
        out = F.datev_check(PERIOD, None, self.fin, self.db)
        self.assertTrue(out["multi_entity"])
        blocks = {b["entity"]["code"]: b for b in out["blocks"]}
        self.assertEqual(set(blocks), {"YUANBO", "RENTAL579"})
        self.assertEqual(blocks["YUANBO"]["mandant"], "1001")
        self.assertEqual(blocks["RENTAL579"]["mandant"], "2002")
        self.assertEqual(blocks["YUANBO"]["payroll_employees"], 1)
        self.assertEqual(blocks["RENTAL579"]["payroll_employees"], 1)
        self.assertEqual(blocks["YUANBO"]["bookings"]["invoices"], 1)
        self.assertEqual(blocks["YUANBO"]["files"]["lodas"], "LODAS_YUANBO_2026-10.txt")
        un = out["unassigned"]
        self.assertEqual(un["employees"], [{"emp_no": "U1", "name": "Uwe U"}])
        self.assertEqual([i["invoice_no"] for i in un["invoices"]], ["RE-2026-00009"])
        labels = [w["label"] for w in un["warnings"]]
        self.assertIn("未指定雇主公司", labels)
        self.assertIn("工资月", next(w["fix"] for w in un["warnings"] if w["label"] == "未指定雇主公司"))
        # HR sees the payroll part only
        hr = F.datev_check(PERIOD, None, self.hr, self.db)["unassigned"]
        self.assertEqual(len(hr["employees"]), 1)
        self.assertEqual(hr["invoices"], [])
        # one company only
        one = F.datev_check(PERIOD, self.b.id, self.fin, self.db)
        self.assertEqual(len(one["blocks"]), 1)
        self.assertEqual(one["payroll_employees"], 1)

    def test_check_flags_a_pnr_used_twice_in_the_same_mandant(self):
        twin = Employee(emp_no="A2", name="Anton A", hourly_rate=15, status="active", source_type="own",
                        datev_pnr="101", entity_id=self.a.id)
        self.db.add(twin)
        self.db.commit()
        self.ts(twin, date(2026, 10, 6))
        out = F.datev_check(PERIOD, self.a.id, self.fin, self.db)
        self.assertEqual(out["blocks"][0]["duplicate_pnr"], ["101"])

    # ── bookings ───────────────────────────────────────────────────────────
    def test_buchungsstapel_per_entity_has_only_its_invoices_and_its_mandant_in_the_header(self):
        resp = self.buchungsstapel(self.b.id)
        lines = self.body(resp).split("\r\n")
        header = lines[0].split(";")
        self.assertEqual(header[0], '"EXTF"')
        self.assertEqual(header[10], "4711")      # Beraternummer
        self.assertEqual(header[11], "2002")      # Mandantennummer of Rental 579
        self.assertEqual(header[12], "20260101")  # WJ-Beginn (fiscal year start, unchanged logic)
        self.assertEqual(header[13], "4")         # Sachkontenlänge (unchanged logic)
        text = "\n".join(lines[2:])
        self.assertIn("R579-RE-2026-00001", text)
        self.assertNotIn("YB-RE-2026-00001", text)
        self.assertNotIn("RE-2026-00009", text)
        self.assertIn("EXTF_Buchungsstapel_RENTAL579_20261001_20261031.csv", self.filename(resp))
        text_a = self.body(self.buchungsstapel(self.a.id))
        self.assertEqual(text_a.split("\r\n")[0].split(";")[11], "1001")
        self.assertIn("YB-RE-2026-00001", text_a)
        self.assertNotIn("R579-RE", text_a)

    def test_supplier_settlement_goes_to_the_company_of_its_work_packages(self):
        sup = Supplier(code="S1", name="Subunternehmer GmbH")
        self.db.add(sup)
        self.db.flush()
        contract = CustomerContract(contract_no="C-1", customer_id=self.customer.id, title="Werkvertrag", delivery_model="werkvertrag",
                                    effective_from=date(2026, 1, 1), status="active", entity_id=self.a.id)
        self.db.add(contract)
        self.db.flush()
        pkg = WorkPackage(package_no="P-1", customer_contract_id=contract.id, customer_id=self.customer.id, warehouse_code="W1",
                          name="Entladen", delivery_model="werkvertrag", effective_from=date(2026, 1, 1))
        worker = Employee(emp_no="S-1", name="Sven S", source_type="supplier", supplier_id=sup.id, status="active")
        self.db.add_all([pkg, worker])
        self.db.commit()
        self.ts(worker, date(2026, 10, 7), source="supplier", supplier_id=sup.id, package_id=pkg.id)
        self.db.add(SupplierSettlement(settle_no="SS-1", period=PERIOD, supplier_id=sup.id, supplier_name=sup.name,
                                       biz_line=None, total_amount=100, invoice_amount=100, invoice_no="SUP-77",
                                       invoice_date=date(2026, 10, 31), status="invoiced"))
        self.db.commit()
        self.assertIn("SUP-77", self.body(self.buchungsstapel(self.a.id)))
        self.assertNotIn("SUP-77", self.body(self.buchungsstapel(self.b.id)))
        self.assertEqual(F.datev_check(PERIOD, None, self.fin, self.db)["unassigned"]["supplier_settlements"], [])

    def test_cash_entries_and_finance_documents_follow_their_company(self):
        from backend.models.cash import CashBox, CashEntry
        from backend.models.finance import FinanceDocument
        self.settings["datev_cash_accounts"] = {"expense": "4980"}
        self.settings["datev_finance_mappings"] = [{"doc_type": "expense_voucher", "direction": "payable",
                                                    "tax_treatment": "standard", "vat_rate": 19, "account": "4900", "bu": "9"}]
        box_a = CashBox(code="KA", name="Kasse A", entity_id=self.a.id, datev_account="1000", opening_date=date(2026, 1, 1))
        box_u = CashBox(code="KU", name="Kasse ohne Firma", datev_account="1001", opening_date=date(2026, 1, 1))
        self.db.add_all([box_a, box_u])
        self.db.flush()
        for box, no in ((box_a, "KB-KA-00001"), (box_u, "KB-KU-00001")):
            self.db.add(CashEntry(box_id=box.id, seq=1, entry_no=no, entry_date=date(2026, 10, 8), direction="out",
                                  amount=10, category="expense", description="Porto"))
        for no, entity_id in (("BEL-A-1", self.a.id), ("BEL-B-1", self.b.id), ("BEL-U-1", None)):
            self.db.add(FinanceDocument(document_no=no, entity_id=entity_id, doc_type="expense_voucher", direction="payable",
                                        party_name="Bürobedarf", document_date=date(2026, 10, 9), status="recorded",
                                        tax_treatment="standard", net=10, vat=1.9, gross=11.9,
                                        lines='[{"description": "Papier", "amount": 10, "vat": 1.9, "vat_rate": 19}]'))
        self.db.commit()
        text_a = self.body(self.buchungsstapel(self.a.id))
        self.assertIn("KB-KA-00001", text_a)
        self.assertIn("BEL-A-1", text_a)
        for other in ("KB-KU-00001", "BEL-B-1", "BEL-U-1"):
            self.assertNotIn(other, text_a)
        text_b = self.body(self.buchungsstapel(self.b.id))
        self.assertIn("BEL-B-1", text_b)
        self.assertNotIn("KB-KA-00001", text_b)
        out = F.datev_check(PERIOD, None, self.fin, self.db)
        blocks = {b["entity"]["code"]: b for b in out["blocks"]}
        self.assertEqual(blocks["YUANBO"]["bookings"]["cash_entries"], 1)
        self.assertEqual(blocks["RENTAL579"]["bookings"]["cash_entries"], 0)
        self.assertEqual([c["entry_no"] for c in out["unassigned"]["cash_entries"]], ["KB-KU-00001"])
        self.assertEqual([d["document_no"] for d in out["unassigned"]["finance_documents"]], ["BEL-U-1"])

    # ── one company only: as before ───────────────────────────────────────
    def test_single_entity_needs_no_entity_id_and_keeps_unassigned_records(self):
        self.b.status = "inactive"
        self.eb.entity_id = None
        self.a.datev_mandant_nr = None  # single company: the global Mandant is the fallback
        self.db.commit()
        text = self.body(self.lodas(None))
        self.assertIn("MandantNr=9999", text)
        self.assertIn(";101;", text)
        self.assertIn(";201;", text)
        self.assertIn(";301;", text)
        out = F.datev_check(PERIOD, None, self.fin, self.db)
        self.assertFalse(out["multi_entity"])
        self.assertIsNone(out["unassigned"])
        self.assertEqual(out["payroll_employees"], 3)  # the old top-level fields are still there
        self.assertEqual(out["settings_missing"], [])
        stapel = self.body(self.buchungsstapel(None))
        self.assertEqual(stapel.split("\r\n")[0].split(";")[11], "9999")
        self.assertIn("RE-2026-00009", stapel)

    def test_single_entity_never_takes_records_of_another_company(self):
        self.b.status = "inactive"  # e.g. a closed GmbH: its people stay out of the active company's Mandant
        self.db.commit()
        text = self.body(self.lodas(None))
        self.assertIn(";101;", text)
        self.assertIn(";301;", text)
        self.assertNotIn(";201;", text)
        own = self.body(self.lodas(self.b.id))  # still exportable on its own, with its own Mandant
        self.assertIn("MandantNr=2002", own)
        self.assertIn(";201;", own)
        self.assertNotIn(";301;", own)

    def test_no_entities_at_all_works_as_before(self):
        self.db.delete(self.a)
        self.db.delete(self.b)
        for e in (self.ea, self.eb):
            e.entity_id = None
        self.db.commit()
        text = self.body(self.lodas(None))
        self.assertIn("MandantNr=9999", text)
        self.assertIn("LODAS_2026-10.txt", self.filename(self.lodas(None)))
        for pnr in ("101", "201", "301"):
            self.assertIn(f";{pnr};", text)


class PayslipLetterheadTests(DatevFixture):
    """The employer block of a payslip is the employee's own GmbH (company_for(db, employee.entity_id))."""

    def slip(self, emp):
        s = Payslip(slip_no=f"LA-{emp.emp_no}", period=PERIOD, employee_id=emp.id, emp_no=emp.emp_no, emp_name=emp.name,
                    earnings='[{"label": "Grundlohn", "qty": 8, "unit": "Std.", "rate": 15, "amount": 120}]',
                    statutory="{}", other_deductions="[]", gross=120, net=120, payout=120, status="draft")
        self.db.add(s)
        self.db.commit()
        return s

    def test_payslip_pdf_uses_the_employee_company(self):
        slip = self.slip(self.eb)
        seen = []
        real = F.payslip_pdf
        with mock.patch.object(F, "payslip_pdf", side_effect=lambda company, *a: seen.append(company) or real(company, *a)):
            data = F._render_slip(self.db, slip)
            F.issue_payslips([slip.id], self.fin, self.db)
        self.assertEqual([c["company_name"] for c in seen], ["Rental 579 GmbH", "Rental 579 GmbH"])
        self.assertEqual(seen[0]["entity_code"], "RENTAL579")
        self.assertEqual(seen[0]["company_address"], "Mietweg 5, 47051 Duisburg")
        pdf = PdfReader(io.BytesIO(data))
        self.assertEqual(pdf.metadata.author, "Rental 579 GmbH")
        text = "".join(page.extract_text() or "" for page in pdf.pages)
        self.assertIn("Rental 579 GmbH", text)
        self.assertNotIn("Yuan Bo", text)
        self.assertNotIn("Global Settings GmbH", text)

    def test_payslip_without_employer_company_uses_the_global_letterhead(self):
        slip = self.slip(self.eu)
        with mock.patch.object(F, "payslip_pdf", return_value=b"%PDF") as pdf:
            F._render_slip(self.db, slip)
        self.assertEqual(pdf.call_args[0][0]["company_name"], "Global Settings GmbH")


class DocumentEntityTests(DatevFixture):
    """费用与票据 / 现金箱: which GmbH's Buchungsstapel a voucher or a cash box belongs to is chosen in the form;
    a voucher's company can change while it is a draft, never after it is recorded (its number and booking are that company's)."""

    def doc_body(self, **kw):
        base = dict(doc_type="expense_voucher", party_name="Bürobedarf", document_date=date(2026, 10, 9), proof_explanation="Kassenbon verloren",
                    lines=[{"description": "Papier", "qty": 1, "unit_price": 10, "vat_rate": 19}])
        return F.FinanceDocumentIn(**{**base, **kw})

    def test_document_entity_changes_only_while_draft_and_is_audited(self):
        from backend.models.audit_log import AuditLog
        from backend.models.finance import FinanceDocument
        doc = F.create_finance_document(self.doc_body(entity_id=self.a.id), self.fin, self.db)
        self.assertEqual(doc["entity_id"], self.a.id)
        changed = F.update_finance_document(doc["id"], self.doc_body(entity_id=self.b.id), self.fin, self.db)
        self.assertEqual(changed["entity_id"], self.b.id)
        log = self.db.query(AuditLog).filter_by(action="finance_document_entity_changed", target_id=str(doc["id"])).one()
        self.assertIn("Yuan Bo → Rental 579", log.detail)
        # an older caller that does not send entity_id keeps the company (and writes no audit row)
        kept = F.update_finance_document(doc["id"], F.FinanceDocumentIn(**self.doc_body().model_dump(exclude={"entity_id"})), self.fin, self.db)
        self.assertEqual(kept["entity_id"], self.b.id)
        self.assertEqual(self.db.query(AuditLog).filter_by(action="finance_document_entity_changed").count(), 1)
        # only an active company
        closed = LegalEntity(code="CDW", name="CDW Projekt GmbH", status="closed")
        self.db.add(closed)
        self.db.commit()
        for bad in (closed.id, 999):
            with self.assertRaises(HTTPException) as refused:
                F.update_finance_document(doc["id"], self.doc_body(entity_id=bad), self.fin, self.db)
            self.assertEqual(refused.exception.status_code, 404)
            with self.assertRaises(HTTPException):
                F.create_finance_document(self.doc_body(entity_id=bad), self.fin, self.db)
        self.assertEqual(self.db.get(FinanceDocument, doc["id"]).entity_id, self.b.id)
        # recorded: the company is fixed
        self.db.get(FinanceDocument, doc["id"]).status = "recorded"
        self.db.commit()
        with self.assertRaises(HTTPException) as locked:
            F.update_finance_document(doc["id"], self.doc_body(entity_id=self.a.id), self.fin, self.db)
        self.assertEqual((locked.exception.status_code, locked.exception.detail), (409, "已入账的票据不能改公司"))
        with self.assertRaises(HTTPException) as other:  # other edits of a recorded voucher: refused as before
            F.update_finance_document(doc["id"], self.doc_body(entity_id=self.b.id), self.fin, self.db)
        self.assertEqual(other.exception.status_code, 400)
        self.assertEqual(self.db.get(FinanceDocument, doc["id"]).entity_id, self.b.id)

    def test_draft_without_company_gets_one_and_lands_in_that_buchungsstapel(self):
        from backend.models.finance import FinanceDocument
        self.settings["datev_finance_mappings"] = [{"doc_type": "expense_voucher", "direction": "payable",
                                                    "tax_treatment": "standard", "vat_rate": 19, "account": "4900", "bu": "9"}]
        doc = F.create_finance_document(self.doc_body(), self.fin, self.db)
        self.assertIsNone(doc["entity_id"])
        F.update_finance_document(doc["id"], self.doc_body(entity_id=self.b.id), self.fin, self.db)
        item = self.db.get(FinanceDocument, doc["id"])
        item.status, item.document_no = "recorded", "EX-2026-00001"
        self.db.commit()
        self.assertIn("EX-2026-00001", self.body(self.buchungsstapel(self.b.id)))
        self.assertNotIn("EX-2026-00001", self.body(self.buchungsstapel(self.a.id)))

    def test_cash_box_company_is_validated_and_fixed_once_it_has_entries(self):
        from backend.models.cash import CashEntry
        from backend.routers import cash as R
        with self.assertRaises(HTTPException) as unknown:
            R.create_box(R.BoxIn(code="KX", name="Kasse X", entity_id=999), self.fin, self.db)
        self.assertEqual(unknown.exception.status_code, 404)
        box = R.create_box(R.BoxIn(code="KU", name="Kasse ohne Firma", datev_account="1000", opening_date=date(2026, 1, 1)), self.fin, self.db)
        self.assertIsNone(box["entity_id"])
        self.db.add(CashEntry(box_id=box["id"], seq=1, entry_no="KB-KU-00001", entry_date=date(2026, 10, 8), direction="out",
                              amount=10, category="expense", description="Porto"))
        self.db.commit()
        # a box without a company may get one (its entries then go into that company's export) …
        self.assertEqual(R.update_box(box["id"], R.BoxUpdate(entity_id=self.a.id), self.fin, self.db)["entity_id"], self.a.id)
        self.assertEqual(R.update_box(box["id"], R.BoxUpdate(entity_id=self.a.id, name="Kasse A"), self.fin, self.db)["entity_id"], self.a.id)
        # … but booked cash never moves to another company's books
        with self.assertRaises(HTTPException) as moved:
            R.update_box(box["id"], R.BoxUpdate(entity_id=self.b.id), self.fin, self.db)
        self.assertEqual(moved.exception.status_code, 409)
        empty = R.create_box(R.BoxIn(code="KB", name="Kasse B", entity_id=self.a.id), self.fin, self.db)
        self.assertEqual(R.update_box(empty["id"], R.BoxUpdate(entity_id=self.b.id), self.fin, self.db)["entity_id"], self.b.id)


class ImportStatutoryTests(DatevFixture):
    """工资核算结果导入: PNRs repeat between the companies (each its own DATEV Mandant), so the file is imported for one
    company and only matches its employees; a PNR that still maps to two people is reported, never guessed."""

    def setUp(self):
        super().setUp()
        # Bea in Rental 579 has the same DATEV PNR as Anna in Yuan Bo; two Yuan Bo people share PNR 555 by mistake
        self.twin = Employee(emp_no="B2", name="Bea B", hourly_rate=15, status="active", source_type="own", datev_pnr="101", entity_id=self.b.id)
        self.dup1 = Employee(emp_no="A3", name="Arne A", hourly_rate=15, status="active", source_type="own", datev_pnr="555", entity_id=self.a.id)
        self.dup2 = Employee(emp_no="A4", name="Alma A", hourly_rate=15, status="active", source_type="own", datev_pnr="555", entity_id=self.a.id)
        self.db.add_all([self.twin, self.dup1, self.dup2])
        self.db.commit()
        self.slips = {}
        for emp in (self.ea, self.eb, self.eu, self.twin, self.dup1, self.dup2):
            s = Payslip(slip_no=f"LA-{emp.emp_no}", period=PERIOD, employee_id=emp.id, emp_no=emp.emp_no, emp_name=emp.name,
                        earnings='[{"label": "Grundlohn", "qty": 8, "unit": "Std.", "rate": 15, "amount": 1000}]',
                        statutory="{}", other_deductions="[]", gross=1000, net=1000, payout=1000, status="draft")
            self.db.add(s)
            self.slips[emp.emp_no] = s
        self.db.commit()

    def run_import(self, csv_text, entity_id):
        import asyncio
        from fastapi import UploadFile
        upload = UploadFile(io.BytesIO(csv_text.encode("utf-8")), filename="abrechnung.csv")
        return asyncio.run(F.import_statutory(PERIOD, upload, entity_id, self.hr, self.db))

    def lst(self, emp_no):
        self.db.refresh(self.slips[emp_no])
        import json
        return json.loads(self.slips[emp_no].statutory or "{}").get("lst")

    def test_several_companies_need_a_company(self):
        with self.assertRaises(HTTPException) as refused:
            self.run_import("pnr;lst\n101;100\n", None)
        self.assertEqual((refused.exception.status_code, refused.exception.detail), (400, F.DATEV_PICK_ENTITY))
        self.assertIsNone(self.lst("A1"))

    def test_pnr_matches_only_the_chosen_company(self):
        out = self.run_import("pnr;lst;kv\n101;100,50;50\n201;10;5\n", self.a.id)
        self.assertEqual((out["matched"], out["unmatched"], out["ambiguous"], out["entity_code"]), (1, ["201"], [], "YUANBO"))
        self.assertEqual(self.lst("A1"), 100.5)
        self.assertIsNone(self.lst("B2"))  # same PNR, other company: untouched
        self.assertIsNone(self.lst("B1"))
        out_b = self.run_import("pnr;lst\n101;20\n201;30\n", self.b.id)
        self.assertEqual((out_b["matched"], out_b["unmatched"]), (2, []))
        self.assertEqual((self.lst("B2"), self.lst("B1"), self.lst("A1")), (20.0, 30.0, 100.5))

    def test_ambiguous_pnr_is_reported_and_never_applied_emp_no_still_works(self):
        out = self.run_import("pnr;emp_no;lst\n555;;99\n;A3;11\n;B1;12\n", self.a.id)
        self.assertEqual(out["ambiguous"], ["555"])
        self.assertEqual(out["matched"], 1)       # A3 by emp_no
        self.assertEqual(out["unmatched"], ["B1"])  # emp_no of another company's employee
        self.assertEqual(self.lst("A3"), 11.0)
        self.assertIsNone(self.lst("A4"))
        self.assertIsNone(self.lst("B1"))
        self.db.refresh(self.slips["A4"])
        self.assertEqual(self.slips["A4"].statutory_source or "none", "none")

    def test_one_active_company_needs_no_choice_and_ignores_the_closed_one(self):
        self.b.status = "closed"
        self.db.commit()
        out = self.run_import("pnr;lst\n101;7\n301;8\n", None)
        self.assertEqual((out["matched"], out["ambiguous"]), (2, []))  # Anna (Yuan Bo) and Uwe (no company yet)
        self.assertEqual((self.lst("A1"), self.lst("U1")), (7.0, 8.0))
        self.assertIsNone(self.lst("B2"))


if __name__ == "__main__":
    unittest.main()
