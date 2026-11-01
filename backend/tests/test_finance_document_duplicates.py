"""An incoming invoice (进项发票 / 佣金账单) is recorded once: the same supplier (name, case-insensitive) with the same original
invoice number as a voucher already recorded and not cancelled is refused with 409 naming that voucher (it would be paid and
its input VAT deducted twice). Drafts, cancelled vouchers, another supplier or another number do not block."""
import unittest
from datetime import date
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.finance import FinanceDocument
from backend.models.user import User
from backend.routers import finance as F
from backend.services import settings_store

LINE = '[{"description": "Transport Oktober", "qty": 1, "unit_price": 100, "vat_rate": 19, "amount": 100, "vat": 19}]'


class SupplierInvoiceDuplicateTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.settings = dict(settings_store.DEFAULTS, company_name="Yuan Bo GmbH")
        mock.patch.object(settings_store, "get_all", lambda: dict(self.settings)).start()
        mock.patch.object(settings_store, "get", lambda k: self.settings.get(k)).start()
        mock.patch.object(F, "finance_document_pdf", return_value=b"%PDF").start()
        self.fin = User(username="fin", password_hash="x", display_name="Fin", role="fin")
        self.db.add(self.fin)
        self.db.commit()

    def tearDown(self):
        mock.patch.stopall()
        self.db.close()
        self.engine.dispose()

    def doc(self, party, no, doc_type="supplier_invoice", status="draft"):
        d = FinanceDocument(doc_type=doc_type, direction="payable", party_name=party, source_doc_no=no, document_date=date(2026, 10, 9),
                            tax_treatment="standard", net=100, vat=19, gross=119, lines=LINE, attachment_ids="[]", status=status)
        self.db.add(d)
        self.db.commit()
        return d

    def record(self, d):
        return F.record_finance_document(d.id, None, self.fin, self.db)

    def test_same_supplier_and_number_is_refused_naming_the_recorded_voucher(self):
        first = self.record(self.doc("Müller Logistik GmbH", "R-2026-17"))
        self.assertEqual(first["status"], "recorded")
        for party, doc_type in (("  MÜLLER LOGISTIK GMBH ", "supplier_invoice"), ("müller logistik gmbh", "commission_invoice")):
            again = self.doc(party, " R-2026-17 ", doc_type=doc_type)
            with self.assertRaises(HTTPException) as cm:
                self.record(again)
            self.assertEqual(cm.exception.status_code, 409)
            self.assertIn(first["document_no"], cm.exception.detail)
            self.assertIn("R-2026-17", cm.exception.detail)
            self.db.rollback()
            self.assertEqual((self.db.get(FinanceDocument, again.id).status, self.db.get(FinanceDocument, again.id).document_no), ("draft", None))
        # once the first one is paid it still blocks (recorded, not cancelled)
        self.db.get(FinanceDocument, first["id"]).status = "paid"
        self.db.commit()
        with self.assertRaises(HTTPException) as cm:
            self.record(self.doc("Müller Logistik GmbH", "R-2026-17"))
        self.assertEqual(cm.exception.status_code, 409)

    def correction(self, of_id, party="Müller Logistik GmbH", no="R-2026-17", price=20, entity_id=None):
        body = F.FinanceDocumentIn(doc_type="supplier_invoice", party_name=party, source_doc_no=no, document_date=date(2026, 10, 20),
                                   lines=[{"description": "更正：Nachberechnung Maut", "qty": 1, "unit_price": price, "vat_rate": 19}],
                                   corrects_document_id=of_id, entity_id=entity_id)
        return F.create_finance_document(body, self.fin, self.db)

    def test_correction_voucher_of_the_recorded_one_is_not_blocked(self):
        """The documented route for a locked voucher is a correction voucher (更正凭证) with the same supplier and the original
        invoice number (DATEV Belegfeld stays the supplier's number). Linked to the recorded voucher it records; a plain second
        voucher of that invoice, or a "correction" of some other voucher, is still refused, and the 409 says how to correct."""
        first = self.record(self.doc("Müller Logistik GmbH", "R-2026-17"))
        plain = self.doc("Müller Logistik GmbH", "R-2026-17")
        with self.assertRaises(HTTPException) as cm:
            self.record(plain)
        self.assertEqual(cm.exception.status_code, 409)
        self.assertIn("新建更正凭证", cm.exception.detail)          # tells finance how to file the correction
        self.db.rollback()
        corr = self.correction(first["id"])
        self.assertEqual((corr["corrects_document_id"], corr["corrects_document_no"]), (first["id"], first["document_no"]))
        rec = self.record(self.db.get(FinanceDocument, corr["id"]))
        self.assertEqual((rec["status"], rec["source_doc_no"], rec["corrects_document_id"]), ("recorded", "R-2026-17", first["id"]))
        again = self.record(self.db.get(FinanceDocument, self.correction(rec["id"])["id"]))   # a correction of the correction
        self.assertEqual(again["status"], "recorded")
        # a voucher of another invoice cannot carry this invoice's number past the guard by "correcting" it
        other = self.record(self.doc("Schmidt Transporte", "S-1"))
        stray = self.db.get(FinanceDocument, self.correction(other["id"])["id"])
        with self.assertRaises(HTTPException) as cm:
            self.record(stray)
        self.assertEqual(cm.exception.status_code, 409)
        self.db.rollback()
        # only a recorded voucher can be corrected (a draft is edited directly)
        draft = self.doc("Müller Logistik GmbH", "R-2026-99")
        for target, code in ((draft.id, 400), (99999, 404)):
            with self.assertRaises(HTTPException) as cm:
                self.correction(target)
            self.assertEqual(cm.exception.status_code, code)
            self.db.rollback()
        # a draft keeps its link when saved by a caller that leaves the field out, and cannot correct itself
        d = self.correction(first["id"])
        body = F.FinanceDocumentIn(doc_type="supplier_invoice", party_name="Müller Logistik GmbH", source_doc_no="R-2026-17",
                                   document_date=date(2026, 10, 21), lines=[{"description": "Maut", "qty": 1, "unit_price": 5, "vat_rate": 19}])
        self.assertEqual(F.update_finance_document(d["id"], body, self.fin, self.db)["corrects_document_id"], first["id"])
        with self.assertRaises(HTTPException) as cm:
            F.update_finance_document(d["id"], body.model_copy(update={"corrects_document_id": d["id"]}), self.fin, self.db)
        self.assertEqual(cm.exception.status_code, 400)

    def refused(self, doc_id, *texts):
        with self.assertRaises(HTTPException) as cm:
            self.record(self.db.get(FinanceDocument, doc_id))
        self.assertEqual(cm.exception.status_code, 409)
        for text in texts:
            self.assertIn(text, cm.exception.detail)
        self.db.rollback()
        self.assertEqual(self.db.get(FinanceDocument, doc_id).status, "draft")

    def test_correction_is_the_same_invoice_in_the_same_company(self):
        """r7d: a correction passes the duplicate guard as the original incoming invoice, so it must be that invoice: the
        original's company, supplier and invoice number. In another company (filed there, or moved there in the draft) the
        invoice would be payable twice and its input VAT deducted in two companies' Buchungsstapel; with another number it
        would take that number from the real invoice, which then only records as a correction of the correction."""
        from backend.models.group import LegalEntity
        a, b = LegalEntity(code="A", name="A GmbH", status="active"), LegalEntity(code="B", name="B GmbH", status="active")
        self.db.add_all([a, b])
        self.db.commit()
        d = self.doc("Müller Logistik GmbH", "R-2026-17")
        d.entity_id = a.id
        self.db.commit()
        first = self.record(d)
        filed_in_b = self.correction(first["id"], price=100, entity_id=b.id)
        self.refused(filed_in_b["id"], first["document_no"], "A GmbH")
        moved = self.correction(first["id"], price=100, entity_id=a.id)          # the drawer prefills A, then 公司 → B
        body = F.FinanceDocumentIn(doc_type="supplier_invoice", party_name="Müller Logistik GmbH", source_doc_no="R-2026-17",
                                   document_date=date(2026, 10, 20), entity_id=b.id, corrects_document_id=first["id"],
                                   lines=[{"description": "R-2026-17", "qty": 1, "unit_price": 100, "vat_rate": 19}])
        F.update_finance_document(moved["id"], body, self.fin, self.db)
        self.refused(moved["id"], "A GmbH")
        for party, no in (("Müller Logistik GmbH", "R-2026-18"), ("Schmidt Transporte", "R-2026-17")):
            self.refused(self.correction(first["id"], party=party, no=no, entity_id=a.id)["id"], first["document_no"], "R-2026-17")
        # nothing of R-2026-17 is in company B; the real R-2026-18 records as a plain voucher
        recorded = self.db.query(FinanceDocument).filter(FinanceDocument.status == "recorded").all()
        self.assertEqual([(x.source_doc_no, x.entity_id) for x in recorded], [("R-2026-17", a.id)])
        r18 = self.doc("Müller Logistik GmbH", "R-2026-18")
        r18.entity_id = a.id
        self.db.commit()
        self.assertEqual(self.record(r18)["status"], "recorded")
        # in the original's company, with its supplier (any case / spacing) and number, the correction records
        F.update_finance_document(moved["id"], body.model_copy(update={"entity_id": a.id, "party_name": " müller logistik gmbh ",
                                                                        "source_doc_no": " R-2026-17 "}), self.fin, self.db)
        self.assertEqual(self.record(self.db.get(FinanceDocument, moved["id"]))["status"], "recorded")

    def test_correction_of_either_legacy_duplicate_records(self):
        """r7d: two vouchers of one invoice recorded before the guard existed (2ad84c2). A correction that links one of them
        is that invoice, not a third recording: it records, so the 409's advice (「新建更正凭证」) is no longer a dead end.
        A plain third voucher is still refused."""
        legacy = []
        for no in ("AP-2026-00001", "AP-2026-00002"):
            d = self.doc("Müller Logistik GmbH", "R-2026-17", status="recorded")
            d.document_no = no
            legacy.append(d)
        self.db.commit()
        plain = self.doc("Müller Logistik GmbH", "R-2026-17")
        self.refused(plain.id, "AP-2026-00001", "新建更正凭证")
        for target in legacy:
            rec = self.record(self.db.get(FinanceDocument, self.correction(target.id)["id"]))
            self.assertEqual((rec["status"], rec["corrects_document_id"]), ("recorded", target.id))
        self.refused(plain.id)

    def test_drafts_cancelled_other_supplier_or_number_do_not_block(self):
        self.doc("Müller Logistik GmbH", "R-2026-17")                          # a draft only
        self.doc("Müller Logistik GmbH", "R-2026-17", status="cancelled")
        for party, no in (("Müller Logistik GmbH", "R-2026-17"), ("Schmidt Transporte", "R-2026-17"), ("Müller Logistik GmbH", "R-2026-18")):
            self.assertEqual(self.record(self.doc(party, no))["status"], "recorded", (party, no))


if __name__ == "__main__":
    unittest.main()
