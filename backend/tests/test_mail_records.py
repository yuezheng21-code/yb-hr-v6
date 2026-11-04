"""邮件 ↔ 记录: inbound attachments → 费用与票据 draft (party from the linked supplier / customer, invoice number from the
subject, attachments carried over, once only, finance roles only, department visibility) and the 往来记录 of a
customer / employee / supplier (outbound + inbound + letters merged newest first, inbound only from mailboxes the
caller may read, employee history for HR only)."""
import json
import unittest
from datetime import date, datetime
from email.message import EmailMessage
from email.utils import formatdate

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.audit_log import AuditLog
from backend.models.employee import Employee
from backend.models.finance import Customer, FinanceDocument, Invoice
from backend.models.mail import InboundMail, MailAccount, OutboundMail, PostalLetter
from backend.models.supplier import Supplier
from backend.models.user import User
from backend.routers import mail as R
from backend.services import mail_sync as S

PDF = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n1 0 obj << /Type /Catalog >> endobj\ntrailer << /Root 1 0 R >>\n%%EOF\n"


def _mail(sender: str, subject: str, message_id: str, ts: int, attach: bool = True) -> bytes:
    m = EmailMessage()
    m["From"] = sender
    m["To"] = "finance@yuanbo.example"
    m["Subject"] = subject
    m["Date"] = formatdate(ts)
    m["Message-ID"] = message_id
    m.set_content("anbei die Rechnung.")
    if attach:
        m.add_attachment(PDF, maintype="application", subtype="pdf", filename="Rechnung.pdf")
    return m.as_bytes()


class MailRecordsTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.admin = User(username="adm", password_hash="x", display_name="行政", role="admin")
        self.fin = User(username="fin", password_hash="x", display_name="Fin", role="fin")
        self.hr = User(username="hr", password_hash="x", display_name="HR", role="hr")
        self.mgr = User(username="mgr", password_hash="x", display_name="Mgr", role="mgr")
        self.db.add_all([self.admin, self.fin, self.hr, self.mgr])
        self.customer = Customer(name="Amazon EU", address="Lagerweg 1\n44145 Dortmund", country="DE", vat_id="DE123456789",
                                 email="ap@amazon.example", is_active=True)
        self.supplier = Supplier(code="S001", name="Müller Logistik", email="buchhaltung@mueller.example")
        self.employee = Employee(emp_no="E1", name="Anna Schmidt", email="anna@example.de", status="active", source_type="own")
        self.db.add_all([self.customer, self.supplier, self.employee])
        self.db.commit()
        self.fin_acc = self.db.get(MailAccount, R.create_account(R.AccountIn(name="财务邮箱", address="finance@yuanbo.example", owner_dept="fin",
                                                                             smtp_host="smtp.example.com", is_default=True), self.admin, self.db)["id"])
        self.hr_acc = self.db.get(MailAccount, R.create_account(R.AccountIn(name="人事邮箱", address="hr@yuanbo.example", owner_dept="hr",
                                                                            smtp_host="smtp.example.com"), self.admin, self.db)["id"])

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def _store(self, account, sender, subject, message_id, ts=1761900000, attach=True) -> InboundMail:
        row = S.store_message(self.db, account, None, _mail(sender, subject, message_id, ts, attach))
        self.db.commit()
        return row

    # ── 收件附件 → 费用与票据 ────────────────────────────────────────────────
    def test_to_document_creates_draft_from_linked_supplier(self):
        row = self._store(self.fin_acc, "Buchhaltung Müller <Buchhaltung@Mueller.example>", "Ihre Rechnung Nr. RE-2026-0042 vom 31.10.", "<r42@mueller.example>")
        self.assertEqual((row.related_type, row.related_id), ("supplier", self.supplier.id))
        file_id = json.loads(row.attachments_json)[0]["file_id"]
        self.assertTrue(R.meta(self.fin, self.db)["can_to_document"])

        r = R.inbox_to_document(row.id, R.ToDocumentIn(), self.fin, self.db)
        doc = r["document"]
        self.assertEqual((doc["status"], doc["doc_type"], doc["direction"]), ("draft", "supplier_invoice", "payable"))
        self.assertEqual((doc["party_name"], doc["party_email"]), ("Müller Logistik", "buchhaltung@mueller.example"))
        self.assertEqual(doc["source_doc_no"], "RE-2026-0042")
        self.assertEqual(doc["document_date"].isoformat(), "2025-10-31")   # 1761900000 = 2025-10-31 08:40 UTC
        self.assertEqual([a["id"] for a in doc["attachments"]], [file_id])
        self.assertTrue(doc["notes"].startswith("来自邮件 Buchhaltung Müller <buchhaltung@mueller.example> 2025-10-31"))
        self.assertEqual(doc["gross"], 0)                                    # amounts are finance's job
        self.assertEqual(r["mail"]["finance_document_id"], doc["id"])
        self.assertEqual(self.db.get(InboundMail, row.id).finance_document_id, doc["id"])
        self.assertEqual(self.db.get(InboundMail, row.id).status, "read")
        self.assertIsNotNone(self.db.scalar(select(AuditLog).where(AuditLog.action == "mail_to_document", AuditLog.target_id == str(row.id))))

        with self.assertRaises(HTTPException) as ctx:
            R.inbox_to_document(row.id, R.ToDocumentIn(), self.fin, self.db)
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(self.db.scalar(select(FinanceDocument.id).where(FinanceDocument.id != doc["id"])), None)

    def test_same_mail_in_two_mailboxes_becomes_one_document(self):
        """One supplier invoice sent to finance@ and rechnung@ is two inbox rows (unique per mailbox) but one 费用票据 draft:
        the second conversion answers 409 with the first draft's number and links the second row to it."""
        rechnung = self.db.get(MailAccount, R.create_account(R.AccountIn(name="Rechnungseingang", address="rechnung@yuanbo.example", owner_dept="fin",
                                                                         smtp_host="smtp.example.com"), self.admin, self.db)["id"])
        first = self._store(self.fin_acc, "buchhaltung@mueller.example", "Rechnung Nr. RE-77", "<re77@mueller.example>")
        second = self._store(rechnung, "buchhaltung@mueller.example", "Rechnung Nr. RE-77", "<re77@mueller.example>")
        self.assertNotEqual(first.id, second.id)
        doc = R.inbox_to_document(first.id, R.ToDocumentIn(), self.fin, self.db)["document"]
        with self.assertRaises(HTTPException) as ctx:
            R.inbox_to_document(second.id, R.ToDocumentIn(), self.fin, self.db)
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertIn(f"#{doc['id']}", ctx.exception.detail)
        self.assertEqual(self.db.scalars(select(FinanceDocument.id)).all(), [doc["id"]])
        self.assertEqual(self.db.get(InboundMail, second.id).finance_document_id, doc["id"])   # the inbox shows it as done too
        # a different mail of the same supplier in the second mailbox still converts
        other = self._store(rechnung, "buchhaltung@mueller.example", "Rechnung Nr. RE-78", "<re78@mueller.example>")
        self.assertEqual(R.inbox_to_document(other.id, R.ToDocumentIn(), self.fin, self.db)["document"]["source_doc_no"], "RE-78")

    def test_to_document_party_from_customer_or_sender(self):
        row = self._store(self.fin_acc, "AP@Amazon.example", "Invoice #INV-77", "<i77@amazon.example>")
        doc = R.inbox_to_document(row.id, R.ToDocumentIn(doc_type="expense_voucher"), self.fin, self.db)["document"]
        self.assertEqual((doc["party_name"], doc["party_address"], doc["party_vat_id"], doc["source_doc_no"], doc["doc_type"]),
                         ("Amazon EU", "Lagerweg 1\n44145 Dortmund", "DE123456789", "INV-77", "expense_voucher"))
        row = self._store(self.fin_acc, "Taxi Berlin <rechnung@taxi.example>", "Ihre Fahrt am Montag", "<taxi@taxi.example>")
        doc = R.inbox_to_document(row.id, R.ToDocumentIn(), self.admin, self.db)["document"]
        self.assertEqual((doc["party_name"], doc["party_email"], doc["source_doc_no"]), ("Taxi Berlin", "rechnung@taxi.example", "Ihre Fahrt am Montag"))

    def test_to_document_refusals(self):
        fin_mail = self._store(self.fin_acc, "buchhaltung@mueller.example", "Rechnung 2026-11", "<a@mueller.example>")
        hr_mail = self._store(self.hr_acc, "buchhaltung@mueller.example", "Rechnung 2026-12", "<b@mueller.example>")
        no_att = self._store(self.fin_acc, "buchhaltung@mueller.example", "Frage", "<c@mueller.example>", attach=False)
        for who, mid in ((self.hr, hr_mail.id), (self.mgr, fin_mail.id)):   # may read mail, may not create finance documents
            with self.assertRaises(HTTPException) as ctx:
                R.inbox_to_document(mid, R.ToDocumentIn(), who, self.db)
            self.assertEqual(ctx.exception.status_code, 403)
        self.assertFalse(R.meta(self.hr, self.db)["can_to_document"])
        with self.assertRaises(HTTPException) as ctx:          # finance cannot reach the HR mailbox
            R.inbox_to_document(hr_mail.id, R.ToDocumentIn(), self.fin, self.db)
        self.assertEqual(ctx.exception.status_code, 404)
        for body, code in ((R.ToDocumentIn(file_ids=[99999]), 400), (R.ToDocumentIn(doc_type="cash_receipt"), 400), (R.ToDocumentIn(entity_id=42), 404)):
            with self.assertRaises(HTTPException) as ctx:
                R.inbox_to_document(fin_mail.id, body, self.fin, self.db)
            self.assertEqual(ctx.exception.status_code, code)
        with self.assertRaises(HTTPException) as ctx:
            R.inbox_to_document(no_att.id, R.ToDocumentIn(), self.fin, self.db)
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIsNone(self.db.scalar(select(FinanceDocument.id)))
        self.assertIsNone(self.db.get(InboundMail, fin_mail.id).finance_document_id)

    def test_invoice_number_from_subject(self):
        cases = {"Rechnung Nr. RE-2026-0042 vom 31.10.": "RE-2026-0042", "Rechnungs-Nr.: 12345": "12345", "Invoice #INV-77": "INV-77",
                 "Inv. 2026/11": "2026/11", "发票 Rechnung 2026-11 ÄÖÜ": "2026-11", "Rechnungsnummer 4711.": "4711",
                 "Rechnung Oktober": "Rechnung Oktober", "（无主题）": None, "x" * 150: "x" * 100}
        for subject, want in cases.items():
            self.assertEqual(R.invoice_no_from_subject(subject), want, subject)

    # ── 往来记录 ─────────────────────────────────────────────────────────────
    def test_customer_history_merges_in_out_letters_newest_first(self):
        inv = Invoice(customer_id=self.customer.id, customer_name="Amazon EU", period_from=date(2026, 10, 1), period_to=date(2026, 10, 31),
                      status="issued", invoice_no="YB-RE-2026-00001")
        self.db.add(inv)
        self.db.flush()
        self.db.add_all([
            OutboundMail(account_id=self.fin_acc.id, from_address="finance@yuanbo.example", to="ap@amazon.example", subject="Angebot", body="…",
                         related_type="customer", related_id=self.customer.id, status="sent", sent_by="fin", created_at=datetime(2026, 10, 1, 9),
                         sent_at=datetime(2026, 10, 1, 9), attachments_json=json.dumps([{"filename": "a.pdf"}, {"filename": "b.pdf"}])),
            OutboundMail(account_id=self.fin_acc.id, from_address="finance@yuanbo.example", to="ap@amazon.example", subject="Rechnung YB-RE-2026-00001",
                         body="…", related_type="invoice", related_id=inv.id, status="sent", sent_by="fin", created_at=datetime(2026, 10, 20, 9)),
            OutboundMail(account_id=self.fin_acc.id, from_address="finance@yuanbo.example", to="other@x.example", subject="Andere", body="…",
                         related_type="customer", related_id=self.customer.id + 100, status="sent", sent_by="fin", created_at=datetime(2026, 10, 2)),
        ])
        self.db.commit()
        inbound = self._store(self.fin_acc, "AP@Amazon.example", "Zahlungsavis KW 44", "<avis@amazon.example>", ts=1761986400)   # 2025-11-01
        inbound.sent_at = datetime(2026, 10, 15, 12)
        hidden = self._store(self.hr_acc, "AP@Amazon.example", "Bewerbung", "<hr@amazon.example>")   # HR mailbox, also linked to the customer
        self.assertEqual(hidden.related_type, "customer")
        self.db.commit()
        letter = R.create_letter(R.LetterIn(recipient_name="Amazon EU", recipient_address="Lagerweg 1\n44145 Dortmund", subject="Mahnung",
                                            related_type="customer", related_id=self.customer.id), self.fin, self.db)
        self.db.get(PostalLetter, letter["id"]).created_at = datetime(2026, 10, 25, 8)
        self.db.commit()

        items = R.history("customer", self.customer.id, 200, self.fin, self.db)
        self.assertEqual([(i["kind"], i["subject"]) for i in items], [
            ("letter", f"{letter['letter_no']} Mahnung"), ("out", "Rechnung YB-RE-2026-00001"), ("in", "Zahlungsavis KW 44"), ("out", "Angebot")])
        self.assertEqual([i["at"] for i in items], sorted([i["at"] for i in items], reverse=True))
        first_out = items[-1]
        self.assertEqual((first_out["attachments"], first_out["status_label"], first_out["href"]), (2, "已发送", f"/mail?tab=outbox&open={first_out['id']}"))
        self.assertEqual(items[2]["href"], f"/mail?tab=inbox&open={inbound.id}")
        self.assertEqual(items[0]["href"], f"/mail?tab=letters&open={letter['id']}")   # every kind opens its own record
        self.assertNotIn(hidden.id, [i["id"] for i in items if i["kind"] == "in"])
        # admin reads every mailbox
        self.assertIn(hidden.id, [i["id"] for i in R.history("customer", self.customer.id, 200, self.admin, self.db) if i["kind"] == "in"])

    def test_supplier_and_employee_history_permissions(self):
        self._store(self.fin_acc, "buchhaltung@mueller.example", "Rechnung 2026-11", "<s@mueller.example>")
        self.assertEqual([i["kind"] for i in R.history("supplier", self.supplier.id, 200, self.mgr, self.db)], [])   # ops cannot read finance@
        self.assertEqual([i["kind"] for i in R.history("supplier", self.supplier.id, 200, self.fin, self.db)], ["in"])
        emp_mail = self._store(self.hr_acc, "anna@example.de", "Krankmeldung", "<k@example.de>")
        self.assertEqual(emp_mail.related_type, "employee")
        with self.assertRaises(HTTPException) as ctx:
            R.history("employee", self.employee.id, 200, self.fin, self.db)
        self.assertEqual(ctx.exception.status_code, 403)
        self.assertEqual([i["id"] for i in R.history("employee", self.employee.id, 200, self.hr, self.db)], [emp_mail.id])
        with self.assertRaises(HTTPException) as ctx:
            R.history("customer", 9999, 200, self.fin, self.db)
        self.assertEqual(ctx.exception.status_code, 404)
        worker = User(username="w", password_hash="x", display_name="W", role="worker")
        with self.assertRaises(HTTPException) as ctx:
            R.history("customer", self.customer.id, 200, worker, self.db)
        self.assertEqual(ctx.exception.status_code, 403)


if __name__ == "__main__":
    unittest.main()
