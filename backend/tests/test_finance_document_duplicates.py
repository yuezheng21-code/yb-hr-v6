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

    def test_drafts_cancelled_other_supplier_or_number_do_not_block(self):
        self.doc("Müller Logistik GmbH", "R-2026-17")                          # a draft only
        self.doc("Müller Logistik GmbH", "R-2026-17", status="cancelled")
        for party, no in (("Müller Logistik GmbH", "R-2026-17"), ("Schmidt Transporte", "R-2026-17"), ("Müller Logistik GmbH", "R-2026-18")):
            self.assertEqual(self.record(self.doc(party, no))["status"], "recorded", (party, no))


if __name__ == "__main__":
    unittest.main()
