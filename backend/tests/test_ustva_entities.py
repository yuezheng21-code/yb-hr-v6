"""UStVA per group company: each GmbH is its own taxpayer (§ 2 Abs. 1 UStG) and files its own Umsatzsteuer-Voranmeldung
(§ 18 UStG), so /tax/ustva needs the company when there are several. Intercompany invoices are taxed like any other
invoice — unless there is an umsatzsteuerliche Organschaft (§ 2 Abs. 2 Nr. 2 UStG, setting intercompany_tax_treatment =
no_vat): then the group total is the Organträger's return and the supplies between the companies are left out.
Records without a company are listed with counts and amounts, never dropped silently."""
import unittest
from datetime import date
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine, true
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.domain import CustomerContract, WorkPackage
from backend.models.employee import Employee
from backend.models.finance import Customer, FinanceDocument, Invoice
from backend.models.group import LegalEntity
from backend.models.settlement import SupplierSettlement
from backend.models.supplier import Supplier
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.routers import finance as F
from backend.services import settings_store
from backend.services.settlement_calc import calc_settlement, compute_hours

PERIOD = "2026-10"
DAY = date(2026, 10, 20)


class UstvaFixture(unittest.TestCase):
    """Yuan Bo (A) and Rental 579 (B). A: 19 % invoice 1000, domestic § 13b invoice 500, intercompany invoice A→B 300 + 19 %,
    supplier voucher 200 + 38, supplier settlement 100 on an A work package. B: 19 % invoice 2000, EU reverse charge 400
    (NL customer), supplier voucher 100 + 19. Without a company: an invoice 50 + 9.50 and a supplier settlement 80 whose
    hours are on no work package."""

    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.fin = User(username="fin", password_hash="x", display_name="Fin", role="fin")
        self.hr = User(username="hr", password_hash="x", display_name="HR", role="hr")
        self.settings = dict(settings_store.DEFAULTS, vat_rate=0.19, intercompany_tax_treatment="domestic_standard",
                             group_structure="sisters")
        mock.patch.object(settings_store, "get_all", lambda: dict(self.settings)).start()
        mock.patch.object(settings_store, "get", lambda k: self.settings.get(k, settings_store.DEFAULTS.get(k))).start()
        mock.patch.object(F, "timesheet_tripartite_verified_condition", lambda: true()).start()
        self.a = LegalEntity(code="YUANBO", name="Yuan Bo GmbH", short_name="Yuan Bo", vat_id="DE111111111", status="active")
        self.b = LegalEntity(code="RENTAL579", name="Rental 579 GmbH", short_name="Rental 579", vat_id="DE222222222", status="active")
        self.db.add_all([self.fin, self.hr, self.a, self.b])
        self.db.flush()
        self.kunde = Customer(name="Kunde GmbH", country="DE")
        self.bau = Customer(name="Bau GmbH", country="DE", vat_id="DE333333333", reverse_charge=True)
        self.nl = Customer(name="Logistiek BV", country="NL", vat_id="NL123456789B01", reverse_charge=True)
        self.group_b = Customer(name="Rental 579 GmbH", country="DE", vat_id="DE222222222", group_entity_id=self.b.id)
        self.db.add_all([self.kunde, self.bau, self.nl, self.group_b])
        self.db.flush()
        self.invoice("YB-RE-2026-00001", self.a.id, self.kunde, 1000)
        self.invoice("YB-RE-2026-00002", self.a.id, self.bau, 500, treatment="reverse_charge")
        self.invoice("YB-RE-2026-00003", self.a.id, self.group_b, 300)  # intercompany A → B
        self.invoice("R579-RE-2026-00001", self.b.id, self.kunde, 2000)
        self.invoice("R579-RE-2026-00002", self.b.id, self.nl, 400, treatment="reverse_charge")
        self.invoice("RE-2026-00009", None, self.kunde, 50)
        self.voucher("AP-A-1", self.a.id, "Bürobedarf AG", 200)
        self.voucher("AP-B-1", self.b.id, "Werkstatt KG", 100)
        # supplier settlements: one on an A work package, one whose hours are on no package
        self.n = 0
        sup = Supplier(code="S1", name="Subunternehmer GmbH")
        sup2 = Supplier(code="S2", name="Personal Partner GmbH")
        self.db.add_all([sup, sup2])
        self.db.flush()
        contract = CustomerContract(contract_no="C-1", customer_id=self.kunde.id, title="Werkvertrag", delivery_model="werkvertrag",
                                    effective_from=date(2026, 1, 1), status="active", entity_id=self.a.id)
        self.db.add(contract)
        self.db.flush()
        pkg = WorkPackage(package_no="P-1", customer_contract_id=contract.id, customer_id=self.kunde.id, warehouse_code="W1",
                          name="Entladen", delivery_model="werkvertrag", effective_from=date(2026, 1, 1))
        w1 = Employee(emp_no="S-1", name="Sven S", source_type="supplier", supplier_id=sup.id, status="active")
        w2 = Employee(emp_no="S-2", name="Paul P", source_type="supplier", supplier_id=sup2.id, status="active")
        self.db.add_all([pkg, w1, w2])
        self.db.commit()
        self.ts(w1, sup.id, pkg.id)
        self.ts(w2, sup2.id, None)
        self.db.add_all([
            SupplierSettlement(settle_no="SS-1", period=PERIOD, supplier_id=sup.id, supplier_name=sup.name, biz_line=None,
                               total_amount=100, invoice_amount=100, invoice_no="SUP-77", invoice_date=date(2026, 10, 31), status="invoiced"),
            SupplierSettlement(settle_no="SS-2", period=PERIOD, supplier_id=sup2.id, supplier_name=sup2.name, biz_line=None,
                               total_amount=80, invoice_amount=80, invoice_no="PP-5", invoice_date=date(2026, 10, 31), status="invoiced"),
        ])
        self.db.commit()

    def tearDown(self):
        mock.patch.stopall()
        self.db.close()
        self.engine.dispose()

    # ── helpers ────────────────────────────────────────────────────────────
    def invoice(self, no, entity_id, customer, net, treatment="domestic_standard", rate=0.19, issue=DAY, kind="invoice"):
        rc = treatment == "reverse_charge"
        rate = 0.0 if rc else rate
        vat = round(net * rate, 2)
        inv = Invoice(kind=kind, document_type="service_invoice", supply_type="service", customer_id=customer.id, entity_id=entity_id,
                      customer_name=customer.name, customer_vat_id=customer.vat_id, period_from=date(2026, 10, 1),
                      period_to=date(2026, 10, 31), invoice_no=no, issue_date=issue, status="issued", net=net, vat=vat,
                      gross=net + vat, vat_rate=rate, reverse_charge=rc, tax_treatment=treatment)
        self.db.add(inv)
        self.db.commit()
        return inv

    def voucher(self, no, entity_id, party, net, rate=19, treatment="standard", country="DE", source_no=None, party_vat_id=None):
        vat = round(net * rate / 100, 2)
        doc = FinanceDocument(document_no=no, entity_id=entity_id, doc_type="supplier_invoice", direction="payable",
                              party_name=party, party_country=country, party_vat_id=party_vat_id, source_doc_no=source_no or f"S-{no}",
                              document_date=DAY, status="recorded", tax_treatment=treatment, net=net, vat=vat, gross=net + vat,
                              lines=f'[{{"description": "Leistung", "amount": {net}, "vat": {vat}, "vat_rate": {rate}}}]')
        self.db.add(doc)
        self.db.commit()
        return doc

    def ts(self, emp, supplier_id, package_id):
        self.n += 1
        hours = compute_hours("08:00", "16:00")
        self.db.add(Timesheet(ts_no=f"T{self.n}", employee_id=emp.id, emp_no=emp.emp_no, emp_name=emp.name, work_date=date(2026, 10, 7),
                              warehouse_code="W1", start_time="08:00", end_time="16:00", hours=hours, base_rate=15.0,
                              settlement_type="hourly", approval_status="booked", source_type="supplier", supplier_id=supplier_id,
                              work_package_id=package_id, **calc_settlement("hourly", hours, 15.0)))
        self.db.commit()

    def ustva(self, entity_id=None):
        return F.ustva(PERIOD, entity_id, self.fin, self.db)

    @staticmethod
    def warning(out, kind):
        return next((w for w in out["warnings"] if w["kind"] == kind), None)

    @staticmethod
    def row(out, kz):
        return next((r for r in out["kennzahlen"] if r["kz"] == kz), None)


class UstvaPerEntityTests(UstvaFixture):
    def test_each_company_gets_its_own_kennzahlen(self):
        a = self.ustva(self.a.id)
        self.assertEqual(a["scope"], "entity")
        self.assertEqual(a["entity"]["code"], "YUANBO")
        # Kz 81: 1000 + the intercompany invoice 300 (no Organschaft: taxed like any other invoice)
        self.assertEqual((a["kz81_net"], a["kz81_tax"]), (1300.0, 247.0))
        self.assertEqual(a["kz60_net"], 500.0)  # domestic § 13b: the customer owes the tax
        self.assertEqual(a["kz21_net"], 0.0)
        # Kz 66: voucher 38 + supplier settlement 100 × 19 % (attributed to A through its work package)
        self.assertEqual((a["kz66_documents"], a["kz66_supplier_settlements"], a["kz66_input_tax"]), (38.0, 19.0, 57.0))
        self.assertEqual(a["payable"], 190.0)
        self.assertEqual(a["intercompany"]["treatment"], "counted")
        self.assertEqual(a["intercompany"]["count"], 1)
        self.assertEqual(self.row(a, "Kz 83")["tax"], 190.0)
        self.assertIsNotNone(self.row(a, "Kz 60"))
        self.assertIsNone(self.row(a, "Kz 21"))  # only boxes with records are shown
        self.assertIn("预估值，正式申报以税务师 / ELSTER 为准", a["note"])

        b = self.ustva(self.b.id)
        self.assertEqual((b["kz81_net"], b["kz81_tax"]), (2000.0, 380.0))
        self.assertEqual(b["kz21_net"], 400.0)  # EU B2B service: not taxable here (§ 3a Abs. 2 UStG), Kz 21
        self.assertEqual(b["kz60_net"], 0.0)
        self.assertEqual(b["kz66_input_tax"], 19.0)
        self.assertEqual(b["payable"], 361.0)
        # nothing of A or without a company in B
        self.assertNotIn("YB-RE-2026-00001", str(b))

    def test_the_intercompany_invoice_is_input_tax_of_the_receiver_once_recorded(self):
        b = self.ustva(self.b.id)
        hint = self.warning(b, "intercompany_unrecorded")
        self.assertIsNotNone(hint)
        self.assertEqual((hint["count"], hint["tax"]), (1, 57.0))
        self.assertIn("YB-RE-2026-00003", hint["items"][0])
        self.voucher("AP-B-2", self.b.id, "Yuan Bo GmbH", 300, source_no="YB-RE-2026-00003", party_vat_id="DE111111111")
        b = self.ustva(self.b.id)
        self.assertIsNone(self.warning(b, "intercompany_unrecorded"))
        self.assertEqual(b["kz66_input_tax"], 76.0)  # 19 + 57, never counted twice
        self.assertEqual(b["payable"], 304.0)

    def test_records_without_a_company_are_listed_with_amounts_not_counted(self):
        a = self.ustva(self.a.id)
        inv = self.warning(a, "invoice")
        self.assertEqual((inv["count"], inv["net"], inv["tax"], inv["included"]), (1, 50.0, 9.5, False))
        self.assertIn("RE-2026-00009", inv["items"][0])
        ss = self.warning(a, "supplier_settlement")
        self.assertEqual((ss["count"], ss["net"], ss["tax"]), (1, 80.0, 15.2))
        self.assertIn("SS-2", ss["items"][0])
        self.assertIsNone(self.warning(a, "document"))
        doc = self.voucher("AP-U-1", None, "Ohne Firma GmbH", 10)
        self.assertEqual(self.warning(self.ustva(self.b.id), "document")["items"], [f"AP-U-1 {doc.party_name}"])
        # in no company's figures
        total81 = self.ustva(self.a.id)["kz81_net"] + self.ustva(self.b.id)["kz81_net"]
        self.assertEqual(total81, 3300.0)

    def test_several_companies_without_organschaft_need_a_company(self):
        with self.assertRaises(HTTPException) as refused:
            self.ustva(None)
        self.assertEqual(refused.exception.status_code, 400)
        self.assertIn("请先选择公司", refused.exception.detail)
        with self.assertRaises(HTTPException) as missing:
            self.ustva(999)
        self.assertEqual(missing.exception.status_code, 404)

    def test_only_finance_sees_the_ustva(self):
        with self.assertRaises(HTTPException) as refused:
            F.ustva(PERIOD, self.a.id, self.hr, self.db)
        self.assertEqual(refused.exception.status_code, 403)

    def test_received_13b_service_is_owed_and_deducted(self):
        self.voucher("AP-A-RC", self.a.id, "Cloud Services Ltd (IE)", 1000, rate=0, treatment="reverse_charge", country="IE")
        a = self.ustva(self.a.id)
        self.assertEqual((a["kz46_net"], a["kz47_tax"], a["kz67_input_tax"]), (1000.0, 190.0, 190.0))
        self.assertEqual(a["kz66_documents"], 38.0)  # the § 13b voucher is not ordinary input tax
        self.assertEqual(a["payable"], 190.0)  # owed and deducted: no effect on the payable amount
        self.assertIsNotNone(self.warning(a, "rc_estimated"))  # the voucher had no tax: estimated at 19 %

    def test_storno_in_the_month_reduces_the_figures(self):
        self.invoice("YB-RE-2026-00004", self.a.id, self.kunde, -1000, kind="storno")
        a = self.ustva(self.a.id)
        self.assertEqual((a["kz81_net"], a["kz81_tax"]), (300.0, 57.0))


class UstvaOrganschaftTests(UstvaFixture):
    def setUp(self):
        super().setUp()
        self.settings["intercompany_tax_treatment"] = "no_vat"

    def test_group_total_is_the_organtraeger_return_without_intercompany(self):
        g = self.ustva(None)
        self.assertEqual(g["scope"], "group")
        self.assertTrue(g["organschaft"])
        # 1000 + 2000 + 50 (without a company: still in the one return); the intercompany 300 is an Innenumsatz
        self.assertEqual((g["kz81_net"], g["kz81_tax"]), (3050.0, 579.5))
        self.assertEqual((g["kz60_net"], g["kz21_net"]), (500.0, 400.0))
        self.assertEqual(g["intercompany"]["treatment"], "excluded")
        self.assertEqual((g["intercompany"]["count"], g["intercompany"]["net"]), (1, 300.0))
        # Kz 66: 38 + 19 + both settlements 19 + 15.20
        self.assertEqual(g["kz66_input_tax"], 91.2)
        self.assertEqual(g["payable"], 488.3)
        self.assertIn("Organträger", g["note"])
        self.assertIn("Innenumsätze", g["note"])
        unassigned = self.warning(g, "invoice")
        self.assertEqual((unassigned["count"], unassigned["net"], unassigned["included"]), (1, 50.0, True))
        self.assertIsNotNone(self.warning(g, "supplier_settlement"))
        # sister companies: an Organschaft needs an Organträger that controls the others — the tax adviser must confirm
        self.assertIsNotNone(self.warning(g, "organschaft_sisters"))

    def test_intercompany_voucher_is_left_out_under_organschaft(self):
        self.voucher("AP-B-2", self.b.id, "Yuan Bo GmbH", 300, source_no="YB-RE-2026-00003", party_vat_id="DE111111111")
        g = self.ustva(None)
        self.assertEqual(g["kz66_input_tax"], 91.2)
        self.assertEqual(g["intercompany"]["count"], 2)

    def test_one_company_under_organschaft_is_only_for_checking(self):
        a = self.ustva(self.a.id)
        self.assertEqual(a["kz81_net"], 1000.0)  # intercompany left out
        self.assertIn("只供内部核对", a["note"])
        self.assertIsNone(self.warning(a, "intercompany_unrecorded"))
        self.assertFalse(self.warning(a, "invoice")["included"])

    def test_the_holding_is_named_as_organtraeger(self):
        self.settings["group_structure"] = "holding"
        h = LegalEntity(code="HOLD", name="YB Holding GmbH", short_name="Holding", roles='["holding"]', status="active")
        self.db.add(h)
        self.db.commit()
        g = self.ustva(None)
        self.assertEqual(g["organtraeger"]["code"], "HOLD")
        self.assertIn("Holding", g["note"])
        self.assertIsNone(self.warning(g, "organschaft_sisters"))


class UstvaSingleCompanyTests(UstvaFixture):
    def test_one_active_company_needs_no_choice_and_keeps_records_without_company(self):
        self.b.status = "inactive"
        self.db.commit()
        out = self.ustva(None)
        self.assertEqual(out["entity"]["code"], "YUANBO")
        self.assertFalse(out["multi_entity"])
        self.assertEqual(out["kz81_net"], 1350.0)  # A's 1300 + the invoice without a company
        self.assertEqual(out["warnings"], [])
        closed = self.ustva(self.b.id)  # the closed GmbH: only its own records
        self.assertEqual(closed["kz81_net"], 2000.0)

    def test_no_companies_at_all_works_as_before(self):
        for model in (Invoice, FinanceDocument):
            for row in self.db.query(model).all():
                row.entity_id = None
        self.db.query(CustomerContract).update({"entity_id": None})
        self.group_b.group_entity_id = None
        self.db.flush()
        self.db.query(LegalEntity).delete()
        self.db.commit()
        out = self.ustva(None)
        self.assertEqual(out["scope"], "all")
        self.assertEqual(out["kz81_net"], 3350.0)
        self.assertEqual(out["kz66_input_tax"], round(38 + 19 + 19 + 15.2, 2))


class UstvaNeverTwiceTests(UstvaFixture):
    """A subcontractor invoice on a supplier settlement and recorded as a voucher counts once; a storno of an intercompany
    invoice asks the receiver for a correction voucher (更正凭证), never for a negative voucher; unassigned vouchers keep
    output tax (receivable commission statements) apart from input tax."""

    def test_settlement_invoice_also_recorded_as_voucher_counts_once_with_the_real_vat(self):
        # SS-1: Subunternehmer GmbH, invoice SUP-77, 100 € → 19 € estimated on A. The same invoice recorded as a voucher
        # (another spelling of the supplier, the real amount 105 + 19.95): the voucher counts, the settlement is left out
        doc = self.voucher("AP-A-SUB", self.a.id, " subunternehmer GMBH ", 105, source_no="SUP-77")
        a = self.ustva(self.a.id)
        self.assertEqual((a["kz66_documents"], a["kz66_supplier_settlements"], a["kz66_input_tax"]), (57.95, 0.0, 57.95))
        self.assertEqual(a["payable"], round(247.0 - 57.95, 2))
        self.assertEqual(a["counts"]["supplier_settlements"], 0)
        pair = a["supplier_settlement_vouchers"]
        self.assertEqual(len(pair), 1)
        self.assertEqual((pair[0]["invoice_no"], pair[0]["settlement"], pair[0]["voucher"]),
                         ("SUP-77", "SS-1 Subunternehmer GmbH", f"AP-A-SUB {doc.party_name}"))
        self.assertEqual(pair[0]["voucher_tax"], 19.95)
        self.assertIn("SS-1", a["note"])
        self.assertIn("AP-A-SUB", a["note"])
        self.assertIn("SUP-77", a["note"])
        self.assertIn("只按凭证", self.row(a, "Kz 66")["hint"])

    def test_settlement_stays_when_the_voucher_is_another_supplier_or_a_draft(self):
        self.voucher("AP-A-X", self.a.id, "Fremdfirma GmbH", 100, source_no="SUP-77")  # same number, other supplier
        draft = self.voucher("AP-A-D", self.a.id, "Subunternehmer GmbH", 100, source_no="SUP-77")
        draft.status = "draft"
        self.db.commit()
        a = self.ustva(self.a.id)
        self.assertEqual((a["kz66_documents"], a["kz66_supplier_settlements"]), (57.0, 19.0))
        self.assertEqual(a["supplier_settlement_vouchers"], [])

    def test_voucher_in_another_month_still_replaces_the_settlement(self):
        doc = self.voucher("AP-A-NOV", self.a.id, "Subunternehmer GmbH", 100, source_no="SUP-77")
        doc.document_date = date(2026, 11, 3)  # the invoice came in November: deducted there, not in October as well
        self.db.commit()
        a = self.ustva(self.a.id)
        self.assertEqual((a["kz66_documents"], a["kz66_supplier_settlements"]), (38.0, 0.0))
        self.assertEqual(a["supplier_settlement_vouchers"][0]["voucher_date"], "2026-11-03")
        self.assertIn("2026-11", a["note"])
        nov = F.ustva("2026-11", self.a.id, self.fin, self.db)
        self.assertEqual(nov["kz66_documents"], 19.0)

    def _storno_of_the_intercompany_invoice(self):
        orig = self.db.query(Invoice).filter_by(invoice_no="YB-RE-2026-00003").one()
        st = self.invoice("YB-RE-2026-00004", self.a.id, self.group_b, -300, kind="storno")
        st.cancels_id = orig.id
        orig.status = "cancelled"
        self.db.commit()
        return st

    def test_intercompany_storno_asks_for_a_correction_voucher_not_a_negative_one(self):
        recorded = self.voucher("AP-B-2", self.b.id, "Yuan Bo GmbH", 300, source_no="YB-RE-2026-00003", party_vat_id="DE111111111")
        self._storno_of_the_intercompany_invoice()
        b = self.ustva(self.b.id)
        self.assertIsNone(self.warning(b, "intercompany_unrecorded"))  # a negative voucher cannot be recorded
        hint = self.warning(b, "intercompany_storno")
        self.assertIsNotNone(hint)
        self.assertEqual((hint["count"], hint["net"], hint["tax"]), (1, 300.0, 57.0))
        self.assertIn("YB-RE-2026-00004", hint["items"][0])
        self.assertIn("AP-B-2", hint["items"][0])
        self.assertIn("更正凭证", hint["fix"])
        self.assertNotIn("原始发票号 = 内部发票号", hint["fix"])
        # the correction voucher of AP-B-2 (a draft: vouchers take no negative amounts) clears it
        self.db.add(FinanceDocument(document_no=None, entity_id=self.b.id, doc_type="supplier_invoice", direction="payable",
                                    party_name="Yuan Bo GmbH", source_doc_no="YB-RE-2026-00003", document_date=DAY, status="draft",
                                    corrects_document_id=recorded.id, notes="Storno YB-RE-2026-00004", net=0, vat=0, gross=0, lines="[]"))
        self.db.commit()
        b = self.ustva(self.b.id)
        self.assertIsNone(self.warning(b, "intercompany_storno"))
        self.assertIsNone(self.warning(b, "intercompany_unrecorded"))

    def test_intercompany_invoice_cancelled_before_it_was_recorded_needs_nothing(self):
        self._storno_of_the_intercompany_invoice()
        b = self.ustva(self.b.id)
        self.assertIsNone(self.warning(b, "intercompany_unrecorded"))
        self.assertIsNone(self.warning(b, "intercompany_storno"))
        self.assertEqual(b["kz66_input_tax"], 19.0)

    def test_unassigned_vouchers_keep_output_tax_apart_from_input_tax(self):
        self.voucher("AP-U-1", None, "Ohne Firma GmbH", 100)  # input tax 19
        self.db.add(FinanceDocument(document_no="PS-U-1", entity_id=None, doc_type="commission_statement", direction="receivable",
                                    party_name="Partner GmbH", source_doc_no="P-1", document_date=DAY, status="recorded",
                                    net=100, vat=19, gross=119,
                                    lines='[{"description": "Provision", "amount": 100, "vat": 19, "vat_rate": 19}]'))
        self.db.commit()
        a = self.ustva(self.a.id)
        payable, receivable = self.warning(a, "document"), self.warning(a, "document_receivable")
        self.assertEqual((payable["count"], payable["net"], payable["tax"]), (1, 100.0, 19.0))
        self.assertIn("进项税", payable["tax_label"])
        self.assertEqual(payable["items"], ["AP-U-1 Ohne Firma GmbH"])
        self.assertEqual((receivable["count"], receivable["net"], receivable["tax"], receivable["tax_label"]), (1, 100.0, 19.0, "销项税"))
        self.assertEqual(receivable["items"], ["PS-U-1 Partner GmbH"])


if __name__ == "__main__":
    unittest.main()
