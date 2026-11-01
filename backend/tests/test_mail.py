"""邮件与信函: encrypted mailbox passwords, department visibility, sending with attachments recorded in the outbox
(SMTP mocked), failures recorded not swallowed, postal letters with the manual provider, the wet-signature guard."""
import json
import unittest
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.finance import Customer
from backend.models.mail import MailAccount, OutboundMail
from backend.models.personnel import FileBlob
from backend.models.user import User
from backend.routers import mail as R
from backend.services import mail_service as M


class MailTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.admin = User(username="adm", password_hash="x", display_name="行政", role="admin")
        self.fin = User(username="fin", password_hash="x", display_name="Fin", role="fin")
        self.hr = User(username="hr", password_hash="x", display_name="HR", role="hr")
        self.worker = User(username="w", password_hash="x", display_name="W", role="worker")
        self.db.add_all([self.admin, self.fin, self.hr, self.worker])
        self.db.add(Customer(name="Amazon EU", address="Lagerweg 1", country="DE", email="ap@amazon.example", is_active=True))
        self.db.commit()
        self.acc = R.create_account(R.AccountIn(name="财务邮箱", address="finance@yuanbo.example", owner_dept="fin", smtp_host="smtp.example.com",
                                                 smtp_port=587, username="finance@yuanbo.example", password="s3cret", signature="Yuan Bo GmbH · Buchhaltung",
                                                 is_default=True), self.admin, self.db)

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_password_encrypted_and_hidden(self):
        row = self.db.get(MailAccount, self.acc["id"])
        self.assertNotEqual(row.password_enc, "s3cret")
        self.assertEqual(M.decrypt(row.password_enc), "s3cret")
        self.assertTrue(self.acc["has_password"])
        self.assertNotIn("password", self.acc)
        with self.assertRaises(HTTPException):
            R.accounts(self.fin, self.db)
        # editing without a password keeps the stored one
        R.update_account(self.acc["id"], R.AccountIn(name="财务邮箱", address="finance@yuanbo.example", owner_dept="fin", smtp_host="smtp.example.com"), self.admin, self.db)
        self.assertEqual(M.decrypt(self.db.get(MailAccount, self.acc["id"]).password_enc), "s3cret")

    def test_visibility_by_department(self):
        R.create_account(R.AccountIn(name="人事邮箱", address="hr@yuanbo.example", owner_dept="hr", smtp_host="smtp.example.com"), self.admin, self.db)
        self.assertEqual([a["address"] for a in R.meta(self.fin, self.db)["accounts"]], ["finance@yuanbo.example"])
        self.assertEqual(len(R.meta(self.admin, self.db)["accounts"]), 2)
        self.assertFalse(R.meta(self.worker, self.db)["can_send"])

    def test_send_records_outbox_with_attachment(self):
        blob = FileBlob(filename="Mahnung.pdf", content_type="application/pdf", size=4, sha256="x", data=b"%PDF", uploaded_by="fin")
        self.db.add(blob)
        self.db.commit()
        with mock.patch.object(M, "smtp_send") as smtp:
            r = R.send(R.SendIn(account_id=self.acc["id"], to=["ap@amazon.example"], cc=["chef@yuanbo.example"], subject="Rechnung YB-RE-2026-00001",
                                body="Anbei …", attachments=[f"file:{blob.id}"], related_type="customer", related_id=1, related_label="Amazon EU"), self.fin, self.db)
        self.assertEqual(r["status"], "sent")
        msg = smtp.call_args.args[1]
        self.assertEqual(msg["To"], "ap@amazon.example")
        self.assertIn("Buchhaltung", msg.get_content() if not msg.is_multipart() else msg.get_body().get_content())
        self.assertEqual([p.get_filename() for p in msg.iter_attachments()], ["Mahnung.pdf"])
        self.assertEqual(smtp.call_args.args[2], ["ap@amazon.example", "chef@yuanbo.example"])
        row = self.db.scalar(select(OutboundMail))
        self.assertEqual((row.related_type, row.related_label, json.loads(row.attachments_json)[0]["filename"]), ("customer", "Amazon EU", "Mahnung.pdf"))
        self.assertEqual(len(R.outbox(None, "customer", 1, 200, self.fin, self.db)), 1)
        # a failure is recorded with its reason, never swallowed
        with mock.patch.object(M, "smtp_send", side_effect=RuntimeError("535 auth failed")):
            r = R.send(R.SendIn(account_id=self.acc["id"], to=["ap@amazon.example"], subject="x", body="y"), self.fin, self.db)
        self.assertEqual(r["status"], "failed")
        self.assertIn("535", r["error"])
        self.assertIn("535", self.db.get(MailAccount, self.acc["id"]).last_error)
        with self.assertRaises(HTTPException):
            R.send(R.SendIn(account_id=self.acc["id"], to=["not-an-address"], subject="x", body="y"), self.fin, self.db)
        with self.assertRaises(HTTPException):          # the HR mailbox is not the finance user's
            R.send(R.SendIn(account_id=999, to=["ap@amazon.example"], subject="x", body="y"), self.fin, self.db)
        self.assertEqual(R.recipients("Amazon", self.fin, self.db)[0]["email"], "ap@amazon.example")

    def test_letters_manual_provider_and_wet_signature_guard(self):
        blob = FileBlob(filename="Kuendigung.pdf", content_type="application/pdf", size=4, sha256="x", data=b"%PDF", uploaded_by="hr")
        self.db.add(blob)
        self.db.commit()
        letter = R.create_letter(R.LetterIn(recipient_name="Max Mustermann", recipient_address="Weg 1\n40210 Düsseldorf", subject="Kündigung",
                                            kind="einschreiben_einwurf", provider="letterxpress", attachment=f"file:{blob.id}", requires_wet_signature=True), self.hr, self.db)
        self.assertEqual((letter["provider"], letter["status"]), ("manual", "draft"))   # hybrid mail refused for a wet-signature letter
        self.assertTrue(letter["letter_no"].startswith("BR-"))
        with self.assertRaises(HTTPException):                                            # cannot record a state before dispatch
            R.track(letter["id"], R.TrackIn(status="delivered"), self.hr, self.db)
        d = R.dispatch(letter["id"], self.hr, self.db)
        self.assertEqual(d["status"], "handed_over")
        d = R.track(letter["id"], R.TrackIn(status="delivered", tracking_no="RR 1234 5678 9DE", proof_file_id=blob.id, cost_cents=485), self.hr, self.db)
        self.assertEqual((d["status"], d["tracking_no"], d["proof_file_id"], d["cost_cents"]), ("delivered", "RR 1234 5678 9DE", blob.id, 485))
        self.assertIsNotNone(d["delivered_at"])
        # a hybrid provider without credentials refuses honestly
        plain = R.create_letter(R.LetterIn(recipient_name="Amazon EU", recipient_address="Lagerweg 1\n40210 Düsseldorf", subject="Mahnung", provider="epost"), self.fin, self.db)
        with self.assertRaises(HTTPException) as cm:
            R.dispatch(plain["id"], self.fin, self.db)
        self.assertIn("还没有接入", cm.exception.detail)
        meta = R.meta(self.fin, self.db)
        self.assertTrue(meta["providers"]["manual"]["ready"])
        self.assertFalse(meta["providers"]["epost"]["ready"])


if __name__ == "__main__":
    unittest.main()
