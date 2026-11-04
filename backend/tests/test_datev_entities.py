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
        # the pay gate (0.1: worker + employer, our quantity confirmation of piece rows; never the client) is covered in
        # test_pay_gate; here every booked row counts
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

    # an emp_no that belongs to another company is never resolved through the PNR (PNRs repeat between the Mandanten)
    def test_emp_no_of_another_company_never_falls_back_to_the_pnr(self):
        out = self.run_import("emp_no;pnr;lst\nA1;101;100\nB2;101;55\n", self.a.id)
        self.assertEqual((out["matched"], out["unmatched"], out["other_company"], out["ambiguous"]), (1, ["B2"], ["B2"], []))
        self.assertEqual(self.lst("A1"), 100.0)  # Anna keeps her own figure, not Bea's
        self.assertIsNone(self.lst("B2"))

    def test_pnr_hit_with_a_different_emp_no_is_ambiguous(self):
        out = self.run_import("emp_no;pnr;lst\nZZ9;101;55\n", self.a.id)
        self.assertEqual(out["matched"], 0)
        self.assertEqual(len(out["ambiguous"]), 1)
        self.assertIn("101", out["ambiguous"][0])
        self.assertIn("ZZ9", out["ambiguous"][0])
        self.assertIsNone(self.lst("A1"))


class StornoEntityTests(DatevFixture):
    """A Stornorechnung belongs to the company that issued the original invoice: that company's number series,
    letterhead and Buchungsstapel (§ 14 Abs. 4 UStG, § 31 Abs. 5 UStDV; the § 17 UStG correction is booked in that Mandant)."""

    def original(self):
        inv = self.db.query(Invoice).filter_by(invoice_no="YB-RE-2026-00001").one()
        inv.lines = '[{"description": "Lagerlogistik", "qty": 1, "unit_price": 100, "amount": 100}]'
        self.db.commit()
        return inv

    def test_storno_keeps_the_issuing_company_series_letterhead_and_buchungsstapel(self):
        self.a.invoice_prefix = "YB"
        orig = self.original()
        seen = []
        with mock.patch.object(F, "business_date", return_value=date(2026, 10, 31)), \
                mock.patch.object(F, "invoice_pdf", side_effect=lambda company, *a: seen.append(company) or b"%PDF"):
            st = F.cancel_invoice(orig.id, "Doppelt abgerechnet", self.fin, self.db)["storno"]
        self.assertEqual(st["entity_id"], self.a.id)
        self.assertEqual(st["invoice_no"], "YB-RE-2026-00002")  # Yuan Bo's own series, not the global RE-2026-…
        self.assertEqual(seen[0]["company_name"], "Yuan Bo GmbH")
        self.assertIn("YB-RE-2026-00002", self.body(self.buchungsstapel(self.a.id)))
        self.assertNotIn("YB-RE-2026-00002", self.body(self.buchungsstapel(self.b.id)))
        unassigned = F.datev_check(PERIOD, None, self.fin, self.db)["unassigned"]["invoices"]
        self.assertEqual([i["invoice_no"] for i in unassigned], ["RE-2026-00009"])

    def test_existing_storno_without_company_is_backfilled_once(self):
        from backend import database
        orig = self.original()
        loose = self.db.query(Invoice).filter_by(invoice_no="RE-2026-00009").one()  # original without a company
        old = Invoice(kind="storno", cancels_id=orig.id, document_type="service_invoice", customer_id=self.customer.id,
                      customer_name=self.customer.name, invoice_no="RE-2026-00010", issue_date=date(2026, 10, 31),
                      period_from=date(2026, 10, 1), period_to=date(2026, 10, 31),
                      status="issued", net=-100, vat=0, gross=-100, tax_treatment="domestic_standard")
        orphan = Invoice(kind="storno", cancels_id=loose.id, document_type="service_invoice", customer_id=self.customer.id,
                         customer_name=self.customer.name, invoice_no="RE-2026-00011", issue_date=date(2026, 10, 31),
                         period_from=date(2026, 10, 1), period_to=date(2026, 10, 31),
                         status="issued", net=-300, vat=0, gross=-300, tax_treatment="domestic_standard")
        self.db.add_all([old, orphan])
        self.db.commit()
        with self.engine.begin() as conn:
            self.assertEqual(database._backfill_storno_entities(conn), 1)
        with self.engine.begin() as conn:
            self.assertEqual(database._backfill_storno_entities(conn), 0)  # idempotent: nothing left to do
        self.db.expire_all()
        self.assertEqual(self.db.get(Invoice, old.id).entity_id, self.a.id)
        self.assertIsNone(self.db.get(Invoice, orphan.id).entity_id)  # its original has no company either
        self.assertEqual(self.db.get(Invoice, old.id).invoice_no, "RE-2026-00010")  # number is never rewritten (GoBD)
        self.assertIn("RE-2026-00010", self.body(self.buchungsstapel(self.a.id)))

    def test_backfill_lists_the_moved_stornos_in_one_audit_row(self):
        """r7c: the moved stornos join that company's Buchungsstapel — a month already delivered would book them twice on
        a re-export, so the startup backfill leaves one AuditLog row naming them (and none when it moved nothing)."""
        from backend import database
        from backend.models.audit_log import AuditLog
        orig = self.original()
        for no in ("RE-2026-00010", "RE-2026-00011"):
            self.db.add(Invoice(kind="storno", cancels_id=orig.id, document_type="service_invoice", customer_id=self.customer.id,
                                customer_name=self.customer.name, invoice_no=no, issue_date=date(2026, 10, 31),
                                period_from=date(2026, 10, 1), period_to=date(2026, 10, 31),
                                status="issued", net=-100, vat=0, gross=-100, tax_treatment="domestic_standard"))
        self.db.commit()
        with self.engine.begin() as conn:
            self.assertEqual(database._backfill_storno_entities(conn), 2)
        with self.engine.begin() as conn:
            self.assertEqual(database._backfill_storno_entities(conn), 0)
        rows = self.db.query(AuditLog).filter_by(action="storno_entity_backfill").all()
        self.assertEqual(len(rows), 1)  # one row for the run that moved them, none for the run that moved nothing
        self.assertEqual((rows[0].username, rows[0].target_table), ("system", "invoices"))
        for text in ("RE-2026-00010", "RE-2026-00011", "YUANBO", "税务师"):
            self.assertIn(text, rows[0].detail)
        self.assertIsNotNone(rows[0].created_at)

    def test_check_lists_stornos_that_are_not_the_exact_negative_of_their_original(self):
        """r7c: stornos of final invoices issued before the advance deduction was reversed correctly carry it double-negated
        (-4000 instead of -2000): the DATEV check names them for the tax adviser; a correct storno is not listed."""
        orig = self.original()
        good = Invoice(kind="storno", cancels_id=orig.id, entity_id=self.a.id, document_type="service_invoice",
                       customer_id=self.customer.id, customer_name=self.customer.name, invoice_no="YB-RE-2026-00002",
                       issue_date=date(2026, 10, 31), period_from=date(2026, 10, 1), period_to=date(2026, 10, 31),
                       status="issued", net=-100, vat=0, gross=-100, tax_treatment="domestic_standard")
        final = Invoice(kind="invoice", document_type="final_invoice", customer_id=self.customer.id, entity_id=self.a.id,
                        customer_name=self.customer.name, invoice_no="YB-RE-2026-00003", issue_date=date(2026, 10, 20),
                        period_from=date(2026, 10, 1), period_to=date(2026, 10, 31), status="cancelled",
                        net=2000, vat=380, gross=2380, tax_treatment="domestic_standard")
        self.db.add_all([good, final])
        self.db.flush()
        bad = Invoice(kind="storno", cancels_id=final.id, entity_id=self.a.id, document_type="final_invoice",
                      customer_id=self.customer.id, customer_name=self.customer.name, invoice_no="YB-RE-2026-00004",
                      issue_date=date(2026, 10, 31), period_from=date(2026, 10, 1), period_to=date(2026, 10, 31),
                      status="issued", net=-4000, vat=-760, gross=-4760, tax_treatment="domestic_standard")
        self.db.add(bad)
        self.db.commit()
        blocks = {b["entity"]["code"]: b for b in F.datev_check(PERIOD, None, self.fin, self.db)["blocks"]}
        warn = blocks["YUANBO"]["warnings"]
        self.assertEqual([w["label"] for w in warn], ["冲红金额与原发票不符，请交税务师核对"])
        self.assertEqual(len(warn[0]["items"]), 1)
        self.assertIn("YB-RE-2026-00004", warn[0]["items"][0])
        self.assertIn("YB-RE-2026-00003", warn[0]["items"][0])
        self.assertEqual(blocks["RENTAL579"]["warnings"], [])  # another company's block does not list it
        self.assertEqual(F.datev_check("2026-11", None, self.fin, self.db)["blocks"][0]["warnings"], [])  # nor another month

    def test_hr_gets_the_check_blocks_without_invoice_numbers_or_amounts(self):
        """r7d: HR runs the DATEV check for payroll but may not read invoices (not in CUSTOMER_READ): like the unassigned
        section, the storno mismatch warning (invoice numbers and net amounts) is returned to finance only."""
        import json
        final = Invoice(kind="invoice", document_type="final_invoice", customer_id=self.customer.id, entity_id=self.a.id,
                        customer_name=self.customer.name, invoice_no="YB-RE-2026-00003", issue_date=date(2026, 10, 20),
                        period_from=date(2026, 10, 1), period_to=date(2026, 10, 31), status="cancelled",
                        net=2000, vat=380, gross=2380, tax_treatment="domestic_standard")
        self.db.add(final)
        self.db.flush()
        self.db.add(Invoice(kind="storno", cancels_id=final.id, entity_id=self.a.id, document_type="final_invoice",
                            customer_id=self.customer.id, customer_name=self.customer.name, invoice_no="YB-RE-2026-00004",
                            issue_date=date(2026, 10, 31), period_from=date(2026, 10, 1), period_to=date(2026, 10, 31),
                            status="issued", net=-4000, vat=-760, gross=-4760, tax_treatment="domestic_standard"))
        self.db.commit()
        for eid in (None, self.a.id):
            fin = F.datev_check(PERIOD, eid, self.fin, self.db)
            self.assertIn("YB-RE-2026-00004", fin["blocks"][0]["warnings"][0]["items"][0])  # finance still gets it
            out = F.datev_check(PERIOD, eid, self.hr, self.db)
            self.assertTrue(out["blocks"])
            self.assertEqual([b["warnings"] for b in out["blocks"]], [[] for _ in out["blocks"]])
            text = json.dumps(out, ensure_ascii=False, default=str)
            for secret in ("YB-RE-2026-00003", "YB-RE-2026-00004", "4000.00", "2000.00"):
                self.assertNotIn(secret, text)


class CashCompanyTests(DatevFixture):
    """Each company's cash book holds only its own payments (§ 238 Abs. 1 HGB, § 146 Abs. 1 AO): a voucher is paid from
    a cash box of its own company, and a receipt or refund belongs to the company of the invoice it settles."""

    def setUp(self):
        super().setUp()
        from backend.models.cash import CashBox
        self.box_a = CashBox(code="KA", name="Kasse A", entity_id=self.a.id, datev_account="1000", opening_balance=500, opening_date=date(2026, 1, 1))
        self.box_b = CashBox(code="KB", name="Kasse B", entity_id=self.b.id, datev_account="1001", opening_balance=500, opening_date=date(2026, 1, 1))
        self.box_u = CashBox(code="KU", name="Kasse ohne Firma", datev_account="1002", opening_balance=500, opening_date=date(2026, 1, 1))
        self.db.add_all([self.box_a, self.box_b, self.box_u])
        self.db.commit()

    def voucher(self, entity_id):
        from backend.models.finance import FinanceDocument
        doc = FinanceDocument(document_no=f"EX-2026-{self.n:05d}", entity_id=entity_id, doc_type="expense_voucher", direction="payable",
                              party_name="Baumarkt", document_date=date(2026, 10, 20), payment_method="cash", status="recorded",
                              tax_treatment="standard", net=10, vat=1.9, gross=11.9, lines="[]")
        self.n += 1
        self.db.add(doc)
        self.db.commit()
        return doc

    def entries(self, doc):
        from backend.models.cash import CashEntry
        return self.db.query(CashEntry).filter_by(finance_document_id=doc.id).all()

    def test_voucher_is_never_paid_from_another_company_cash_box(self):
        doc = self.voucher(self.a.id)
        for box in (self.box_b, self.box_u):  # several companies: a box without a company is refused as well
            with self.assertRaises(HTTPException) as refused:
                F.mark_finance_document_paid(doc.id, date(2026, 10, 20), box.id, self.fin, self.db)
            self.assertEqual(refused.exception.status_code, 400)
            self.assertIn("公司", refused.exception.detail)
            self.db.rollback()
        self.assertEqual((self.db.get(type(doc), doc.id).status, self.entries(doc)), ("recorded", []))
        F.mark_finance_document_paid(doc.id, date(2026, 10, 20), self.box_a.id, self.fin, self.db)
        self.assertEqual([e.box_id for e in self.entries(doc)], [self.box_a.id])

    def test_one_active_company_keeps_boxes_without_company_usable(self):
        self.b.status = "closed"
        self.db.commit()
        doc = self.voucher(self.a.id)
        F.mark_finance_document_paid(doc.id, date(2026, 10, 20), self.box_u.id, self.fin, self.db)
        self.assertEqual([e.box_id for e in self.entries(doc)], [self.box_u.id])
        other = self.voucher(self.b.id)  # but never the cash box of the other (closed) company
        with self.assertRaises(HTTPException):
            F.mark_finance_document_paid(other.id, date(2026, 10, 20), self.box_a.id, self.fin, self.db)

    def test_receipt_and_refund_follow_the_company_of_their_invoice(self):
        from backend.models.finance import FinanceDocument
        inv_a = self.db.query(Invoice).filter_by(invoice_no="YB-RE-2026-00001").one()
        line = '[{"description": "Zahlung", "qty": 1, "unit_price": 50, "vat_rate": 0, "amount": 50, "vat": 0}]'
        receipt = FinanceDocument(entity_id=self.b.id, doc_type="cash_receipt", direction="receivable", party_name="Kunde GmbH",
                                  related_invoice_id=inv_a.id, document_date=date(2026, 10, 20), payment_method="bank_transfer",
                                  tax_treatment="no_vat", net=50, vat=0, gross=50, lines=line, attachment_ids="[]", status="draft")
        inv_b = self.db.query(Invoice).filter_by(invoice_no="R579-RE-2026-00001").one()
        inv_b.status, inv_b.paid_amount = "cancelled", 200
        refund = FinanceDocument(entity_id=self.a.id, doc_type="customer_refund", direction="payable", party_name="Kunde GmbH",
                                 related_invoice_id=inv_b.id, document_date=date(2026, 10, 20), payment_method="bank_transfer",
                                 tax_treatment="no_vat", net=50, vat=0, gross=50, lines=line, attachment_ids="[]", status="draft")
        self.db.add_all([receipt, refund])
        self.db.commit()
        with mock.patch.object(F, "finance_document_pdf", return_value=b"%PDF"):
            for doc, issuer in ((receipt, "Yuan Bo"), (refund, "Rental 579")):
                with self.assertRaises(HTTPException) as refused:
                    F.record_finance_document(doc.id, None, self.fin, self.db)
                self.assertEqual(refused.exception.status_code, 400)
                self.assertIn(issuer, refused.exception.detail)
                self.db.rollback()
                self.assertEqual(self.db.get(FinanceDocument, doc.id).status, "draft")
            self.assertEqual(self.db.get(Invoice, inv_a.id).paid_amount or 0, 0)
            # a draft without a company takes the company of the invoice it settles
            receipt.entity_id = None
            self.db.commit()
            out = F.record_finance_document(receipt.id, None, self.fin, self.db)
        self.assertEqual((out["status"], out["entity_id"]), ("recorded", self.a.id))
        self.assertEqual(self.db.get(Invoice, inv_a.id).paid_amount, 50)

    def test_voucher_without_company_is_told_to_use_a_cash_box_without_company(self):
        doc = self.voucher(None)  # recorded before vouchers had a company; its company can no longer be set
        with self.assertRaises(HTTPException) as refused:
            F.mark_finance_document_paid(doc.id, date(2026, 10, 20), self.box_a.id, self.fin, self.db)
        self.assertEqual(refused.exception.status_code, 400)
        self.assertIn("不选公司的现金箱", refused.exception.detail)
        self.assertIn("未指定公司", refused.exception.detail)
        self.db.rollback()
        F.mark_finance_document_paid(doc.id, date(2026, 10, 20), self.box_u.id, self.fin, self.db)
        self.assertEqual([e.box_id for e in self.entries(doc)], [self.box_u.id])

    def test_the_new_cash_box_hint_says_how_the_box_can_pay(self):
        """r7c: a box created with the defaults (opening date today, opening balance 0) cannot pay a voucher dated earlier:
        the hint says to open it on or before the payment date and to record the cash first — and a box made that way pays."""
        from backend.routers import cash as CR
        self.box_u.status = "closed"  # no box without a company yet
        self.db.commit()
        for doc, box in ((self.voucher(None), self.box_a), (self.voucher(self.a.id), self.box_b)):
            with self.assertRaises(HTTPException) as refused:
                F.mark_finance_document_paid(doc.id, date(2026, 10, 20), box.id, self.fin, self.db)
            self.db.rollback()
            for text in ("启用日期", "20.10.2026", "期初余额", "先记一笔收入"):
                self.assertIn(text, refused.exception.detail)
        doc = self.voucher(None)
        with mock.patch.object(CR, "business_date", return_value=date(2026, 10, 25)), \
                mock.patch("backend.services.cash.business_date", return_value=date(2026, 10, 25)):
            box = CR.create_box(CR.BoxIn(code="KU2", name="Kasse alt", datev_account="1003", opening_balance=20,
                                         opening_date=date(2026, 10, 20)), self.fin, self.db)
            F.mark_finance_document_paid(doc.id, date(2026, 10, 20), box["id"], self.fin, self.db)
        self.assertEqual([e.box_id for e in self.entries(doc)], [box["id"]])

    def test_a_receipt_hint_needs_no_cash_first(self):
        from backend.services import cash as CS
        from backend.models.finance import FinanceDocument
        doc = FinanceDocument(document_no="KB-2026-00001", doc_type="cash_receipt", direction="receivable", party_name="Kunde GmbH",
                              document_date=date(2026, 10, 20), payment_method="cash", status="recorded", tax_treatment="no_vat",
                              net=50, vat=0, gross=50, lines="[]")
        self.db.add(doc)
        self.db.commit()
        with self.assertRaises(HTTPException) as refused:
            CS.book_document(self.db, self.box_a.id, doc, date(2026, 10, 20), "Fin")
        self.assertIn("启用日期", refused.exception.detail)
        self.assertNotIn("现金不够", refused.exception.detail)  # cash coming in is never short


class EmployerChangeTests(DatevFixture):
    """The employer company decides whose LODAS a month goes into: it only changes once the old employer's months are
    paid and closed (§ 41 EStG Lohnkonto per employer), and the change is audited with old → new company."""

    def pay(self, emp, entity_id):
        return F.update_pay_model(emp.id, F.PayModelIn(pay_type="hourly", entity_id=entity_id), self.hr, self.db)

    def test_employer_change_waits_until_the_old_employer_months_are_closed(self):
        from backend.models.audit_log import AuditLog
        from backend.models.finance import PayrollPeriod
        with self.assertRaises(HTTPException) as busy:  # October hours are booked but not paid yet
            self.pay(self.ea, self.b.id)
        self.assertEqual(busy.exception.status_code, 409)
        self.assertIn("2026-10", busy.exception.detail)
        self.db.rollback()
        self.assertEqual(self.db.get(Employee, self.ea.id).entity_id, self.a.id)
        self.assertIn(";101;", self.body(self.lodas(self.a.id)))  # October stays in Yuan Bo's LODAS
        t = self.db.query(Timesheet).filter_by(employee_id=self.ea.id).one()
        t.paid_period = PERIOD
        self.db.add(Payslip(slip_no="LA-A1", period=PERIOD, employee_id=self.ea.id, emp_no="A1", emp_name="Anna A", earnings="[]",
                            statutory="{}", other_deductions="[]", gross=120, net=120, payout=120, status="issued",
                            timesheet_ids=f"[{t.id}]"))
        self.db.commit()
        with self.assertRaises(HTTPException) as open_month:  # payslip month not closed yet
            self.pay(self.ea, self.b.id)
        self.assertEqual(open_month.exception.status_code, 409)
        self.db.rollback()
        self.db.add(PayrollPeriod(period=PERIOD, status="closed"))
        self.db.commit()
        self.assertEqual(self.pay(self.ea, self.b.id), {"ok": True})
        self.assertEqual(self.db.get(Employee, self.ea.id).entity_id, self.b.id)
        log = self.db.query(AuditLog).filter_by(action="pay_model_changed", target_id=str(self.ea.id)).one()
        self.assertIn("YUANBO → RENTAL579", log.detail)

    def test_first_employer_and_unchanged_employer_need_no_closed_month(self):
        self.assertEqual(self.pay(self.eu, self.a.id), {"ok": True})  # no employer yet: first assignment
        self.assertEqual(self.pay(self.ea, self.a.id), {"ok": True})  # same employer: nothing moves
        self.assertEqual(self.db.get(Employee, self.eu.id).entity_id, self.a.id)

    def close(self, period, *rows):
        from backend.models.finance import PayrollPeriod
        for t in rows:
            t.paid_period = period
        self.db.add(Payslip(slip_no=f"LA-A1-{period}", period=period, employee_id=self.ea.id, emp_no="A1", emp_name="Anna A",
                            earnings="[]", statutory="{}", other_deductions="[]", gross=120, net=120, payout=120, status="issued",
                            timesheet_ids=str([t.id for t in rows])))
        self.db.add(PayrollPeriod(period=period, status="closed"))
        self.db.commit()

    def test_only_timesheets_the_payroll_can_still_pay_block_the_change(self):
        self.close(PERIOD, self.db.query(Timesheet).filter_by(employee_id=self.ea.id).one())
        self.ts(self.ea, date(2025, 1, 10))  # older than the carry-over window of the next run (2026-11): never paid automatically
        late = self.ts(self.ea, date(2026, 9, 15))  # booked after September was closed: November's run pays it
        with self.assertRaises(HTTPException) as busy:
            self.pay(self.ea, self.b.id)
        self.assertEqual(busy.exception.status_code, 409)
        self.assertIn("2026-11", busy.exception.detail)  # the payroll month that pays it, not the closed September
        self.assertNotIn("2025-01", busy.exception.detail)
        self.assertIn("payroll_carryover_months", busy.exception.detail)  # how older leftovers are handled
        self.db.rollback()
        self.close("2026-11", self.db.get(Timesheet, late.id))  # the way the message shows: November paid and locked
        self.assertEqual(self.pay(self.ea, self.b.id), {"ok": True})  # the 2025 shift no longer blocks
        self.assertEqual(self.db.get(Employee, self.ea.id).entity_id, self.b.id)

    def test_rows_the_payroll_filter_never_pays_do_not_block(self):
        self.close(PERIOD, self.db.query(Timesheet).filter_by(employee_id=self.ea.id).one())
        unverified = self.ts(self.ea, date(2026, 10, 20))
        # the payroll's own filter decides (here it leaves out this row, as for a piece row still without our quantity
        # confirmation — since 0.1 pay never waits for the client's confirmation)
        with mock.patch.object(P, "_base_filter", lambda: (Timesheet.approval_status == "booked", Timesheet.source_type == "own",
                                                           Timesheet.id != unverified.id)):
            self.assertEqual(self.pay(self.ea, self.b.id), {"ok": True})


class ClosedCompanyCheckTests(DatevFixture):
    """A closed GmbH still books and runs payroll for its final months (§ 238 HGB, § 41 EStG): /datev/check shows a block
    for every non-active company with records in the month, so its exports can be chosen in the UI."""

    def test_closed_company_with_records_gets_its_own_block_next_to_the_single_active_one(self):
        self.b.status = "closed"
        self.db.commit()
        out = F.datev_check(PERIOD, None, self.fin, self.db)
        self.assertFalse(out["multi_entity"])
        self.assertEqual([b["entity"]["code"] for b in out["blocks"]], ["YUANBO", "RENTAL579"])
        closed = out["blocks"][1]
        self.assertEqual((closed["entity"]["status"], closed["strict"], closed["mandant"]), ("closed", True, "2002"))
        self.assertEqual((closed["payroll_employees"], closed["bookings"]["invoices"]), (1, 1))
        self.assertEqual(out["payroll_employees"], 2)  # top level stays the active company (Anna + Uwe without company)
        self.assertIn(";201;", self.body(self.lodas(self.b.id)))

    def test_closed_company_next_to_two_active_ones_and_only_with_records(self):
        self.b.status = "closed"
        self.db.add_all([LegalEntity(code="CDW", name="CDW GmbH", short_name="CDW", datev_mandant_nr="3003", status="active"),
                         LegalEntity(code="OLD", name="Old GmbH", short_name="Old", datev_mandant_nr="4004", status="closed")])
        self.db.commit()
        out = F.datev_check(PERIOD, None, self.fin, self.db)
        self.assertTrue(out["multi_entity"])
        self.assertEqual([b["entity"]["code"] for b in out["blocks"]], ["YUANBO", "CDW", "RENTAL579"])  # OLD: nothing this month
        self.assertEqual(out["unassigned"]["employees"], [{"emp_no": "U1", "name": "Uwe U"}])

    def test_hr_sees_a_closed_company_block_for_payroll_only(self):
        old = LegalEntity(code="OLD", name="Old GmbH", short_name="Old", datev_mandant_nr="4004", status="closed")
        self.b.status = "closed"
        self.db.add(old)
        self.db.flush()
        self.invoice("OLD-RE-2026-00001", old.id, 50)
        self.db.commit()
        fin = [b["entity"]["code"] for b in F.datev_check(PERIOD, None, self.fin, self.db)["blocks"]]
        hr = [b["entity"]["code"] for b in F.datev_check(PERIOD, None, self.hr, self.db)["blocks"]]
        self.assertEqual(fin, ["YUANBO", "RENTAL579", "OLD"])
        self.assertEqual(hr, ["YUANBO", "RENTAL579"])  # Rental 579 has an employee; Old only an invoice


class AdvanceDeductionCompanyTests(DatevFixture):
    """A final invoice deducts only the advance invoices of the same issuing company (§ 14 Abs. 5 Satz 2 UStG)."""

    def advance(self, no, entity_id):
        adv = Invoice(kind="invoice", document_type="advance_invoice", customer_id=self.customer.id, entity_id=entity_id,
                      customer_name=self.customer.name, period_from=date(2026, 10, 1), period_to=date(2026, 10, 31),
                      invoice_no=no, issue_date=date(2026, 10, 10), status="issued", net=1000, vat=190, gross=1190)
        self.db.add(adv)
        self.db.commit()
        return adv

    def final(self, entity_id, status="draft", lines="[]"):
        inv = Invoice(kind="invoice", document_type="final_invoice", customer_id=self.customer.id, entity_id=entity_id,
                      customer_name=self.customer.name, period_from=date(2026, 10, 1), period_to=date(2026, 10, 31),
                      status=status, vat_rate=0.19, lines=lines, tax_treatment="domestic_standard")
        self.db.add(inv)
        self.db.commit()
        return inv

    def test_final_invoice_never_deducts_another_company_advance(self):
        adv = self.advance("YB-RE-2026-00002", self.a.id)
        self.assertEqual(F._apply_advance_deductions(self.db, self.final(self.b.id), []), [])
        # an old final invoice of Rental 579 that wrongly deducted it does not use up Yuan Bo's advance
        self.final(self.b.id, "issued", f'[{{"description": "x", "qty": -1, "unit_price": 1000, "source": "advance_deduction", "advance_invoice_id": {adv.id}}}]')
        lines = F._apply_advance_deductions(self.db, self.final(self.a.id), [])
        self.assertEqual([l["advance_invoice_id"] for l in lines], [adv.id])

    def test_issue_picks_the_company_before_the_deductions(self):
        from backend.models.domain import CustomerContract
        adv_a = self.advance("YB-RE-2026-00002", self.a.id)
        self.advance("R579-RE-2026-00002", self.b.id)
        self.customer.address = "Kundenweg 1, 40210 Düsseldorf"
        self.db.add(CustomerContract(contract_no="C-A", customer_id=self.customer.id, title="Werkvertrag", delivery_model="werkvertrag",
                                     effective_from=date(2026, 1, 1), status="active", entity_id=self.a.id))
        inv = self.final(None, lines='[{"description": "Lagerlogistik Oktober", "qty": 1, "unit": "pauschal", "unit_price": 3000}]')
        with mock.patch.object(F, "invoice_pdf", return_value=b"%PDF"):
            out = F.issue_invoice(inv.id, date(2026, 10, 31), self.fin, self.db)
        self.assertEqual(out["entity_id"], self.a.id)
        self.assertEqual([l.get("advance_invoice_id") for l in out["lines"] if l.get("source") == "advance_deduction"], [adv_a.id])
        self.assertEqual(out["net"], 2000.0)

    # ── advance invoices from before invoices had a company (entity_id NULL) ──
    SERVICE = '[{"description": "Lagerlogistik Oktober", "qty": 1, "unit": "pauschal", "unit_price": 3000}]'

    def issue(self, inv):
        self.customer.address = "Kundenweg 1, 40210 Düsseldorf"
        self.db.commit()
        with mock.patch.object(F, "invoice_pdf", return_value=b"%PDF"):
            return F.issue_invoice(inv.id, date(2026, 10, 31), self.fin, self.db)

    @staticmethod
    def deducted(lines):
        return [l.get("advance_invoice_id") for l in lines if l.get("source") == "advance_deduction"]

    def test_pre_company_advance_is_deducted_once_for_any_issuer_with_a_warning(self):
        """Issued before the company split, by the one company of that time: still deducted, else the customer pays it twice."""
        adv = self.advance("RE-2026-00050", None)
        out = self.issue(self.final(self.a.id, lines=self.SERVICE))
        self.assertEqual(out["net"], 2000.0)
        self.assertEqual(self.deducted(out["lines"]), [adv.id])
        self.assertTrue(any("RE-2026-00050" in w and "开票公司" in w for w in out["warnings"]))  # several companies: confirm the issuer
        self.assertEqual(F.get_invoice(out["id"], self.fin, self.db)["warnings"], out["warnings"])  # stays visible on the invoice
        self.assertNotIn("开票公司", " ".join(l["description"] for l in out["lines"]))  # never printed on the customer's invoice
        # deducted once: Rental 579's final invoice for the same customer and period does not deduct it again
        self.assertEqual(F._apply_advance_deductions(self.db, self.final(self.b.id), []), [])
        # an advance explicitly issued by another company stays excluded
        self.advance("R579-RE-2026-00002", self.b.id)
        self.assertEqual(F._apply_advance_deductions(self.db, self.final(self.a.id), []), [])

    def test_one_active_company_deducts_a_pre_company_advance_without_a_warning(self):
        self.b.status = "closed"
        self.db.commit()
        adv = self.advance("RE-2026-00050", None)
        out = self.issue(self.final(self.a.id, lines=self.SERVICE))
        self.assertEqual((out["net"], self.deducted(out["lines"])), (2000.0, [adv.id]))
        self.assertNotIn("warnings", out)

    def test_draft_warns_and_switching_the_issuer_recomputes_the_deductions(self):
        own = self.advance("YB-RE-2026-00002", self.a.id)
        pre = self.advance("RE-2026-00050", None)
        draft = F.create_draft(F.DraftIn(customer_id=self.customer.id, entity_id=self.a.id, period_from=date(2026, 10, 1),
                                         period_to=date(2026, 10, 31), document_type="final_invoice"), self.fin, self.db)
        self.assertEqual(self.deducted(draft["lines"]), [own.id, pre.id])
        self.assertTrue(any("RE-2026-00050" in w for w in draft["warnings"]))
        moved = F.set_invoice_entity(draft["id"], F.InvoiceEntityIn(entity_id=self.b.id), self.fin, self.db)
        self.assertEqual(self.deducted(moved["lines"]), [pre.id])  # Yuan Bo's own advance is not Rental 579's to deduct
        self.assertEqual(moved["net"], -1000.0)

    def test_storno_of_a_final_invoice_reverses_the_deduction_once(self):
        adv = self.advance("YB-RE-2026-00002", self.a.id)
        out = self.issue(self.final(self.a.id, lines=self.SERVICE))
        self.assertEqual(out["net"], 2000.0)
        with mock.patch.object(F, "invoice_pdf", return_value=b"%PDF"), mock.patch.object(F, "business_date", return_value=date(2026, 10, 31)):
            st = F.cancel_invoice(out["id"], "Falscher Zeitraum", self.fin, self.db)["storno"]
        self.assertEqual((st["net"], st["vat"], st["gross"]), (-2000.0, -380.0, -2380.0))
        self.assertEqual([(l["qty"], l["amount"]) for l in st["lines"] if l.get("source") == "advance_deduction"], [(1.0, 1000.0)])
        # the cancelled final invoice frees the advance for the corrected one
        self.assertEqual(self.deducted(F._apply_advance_deductions(self.db, self.final(self.a.id), [])), [adv.id])

    def test_a_draft_holding_the_deduction_never_blocks_an_issued_final_invoice(self):
        """r7c: only issued or paid final invoices use an advance up. A draft fresh from create_draft (or saved) shows the
        deduction, but a final invoice issued meanwhile still deducts it; the draft then warns that its deduction is used up."""
        adv = self.advance("YB-RE-2026-00002", self.a.id)
        draft = F.create_draft(F.DraftIn(customer_id=self.customer.id, entity_id=self.a.id, period_from=date(2026, 10, 1),
                                         period_to=date(2026, 10, 31), document_type="final_invoice"), self.fin, self.db)
        self.assertEqual(self.deducted(draft["lines"]), [adv.id])
        self.assertNotIn("warnings", F.get_invoice(draft["id"], self.fin, self.db))  # nobody else has deducted it yet
        saved = self.final(self.a.id, lines=f'[{{"description": "x", "qty": -1, "unit_price": 1000, "source": "advance_deduction", "advance_invoice_id": {adv.id}}}]')
        out = self.issue(self.final(self.a.id, lines=self.SERVICE))
        self.assertEqual((out["net"], self.deducted(out["lines"])), (2000.0, [adv.id]))
        self.assertNotIn("warnings", F.get_invoice(out["id"], self.fin, self.db))
        for d in (draft["id"], saved.id):  # both drafts still show it, with a warning naming the invoice that used it
            shown = F.get_invoice(d, self.fin, self.db)
            self.assertEqual(self.deducted(shown["lines"]), [adv.id])
            self.assertTrue(any("YB-RE-2026-00002" in w and out["invoice_no"] in w for w in shown["warnings"]), shown.get("warnings"))
        # recomputing the draft (save / change issuer / issue) no longer deducts it
        self.assertEqual(F._apply_advance_deductions(self.db, self.db.get(Invoice, draft["id"]), []), [])
        # a paid final invoice uses it up as well
        self.db.get(Invoice, out["id"]).status = "paid"
        self.db.commit()
        self.assertEqual(F._apply_advance_deductions(self.db, self.final(self.a.id), []), [])

    def test_invoice_drawer_lets_a_draft_change_its_issuing_company(self):
        """r7c: the no-company advance warning tells finance to change the issuer first: the draft drawer offers it."""
        from pathlib import Path
        page = (Path(__file__).resolve().parents[2] / "frontend" / "src" / "pages" / "Finance.jsx").read_text(encoding="utf-8")
        drawer = page[page.index("function InvoiceDrawer("):page.index("const EMPTY_CUST")]
        self.assertIn("/entity`, { method: 'PUT'", drawer)
        self.assertIn("开票公司", drawer)
        self.assertIn("entities={entities}", page[:page.index("function InvoiceDrawer(")])


if __name__ == "__main__":
    unittest.main()
