"""收件箱: read-only IMAP sync of the department mailboxes (fake IMAP server) — decoded UTF-8 headers, text/plain over
html, attachments saved as FileBlob, auto-link by sender address, dedupe, BODY.PEEK (nothing marked seen), department
visibility, 转工单 / 转流转 / 关联, a login failure recorded on the account instead of raised."""
import imaplib
import json
import unittest
from email.message import EmailMessage
from email.utils import formatdate
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.admin_workspace import AdminWorkflowRequest
from backend.models.finance import Customer
from backend.models.mail import InboundMail, MailAccount
from backend.models.personnel import FileBlob
from backend.models.supplier import Supplier
from backend.models.ticket import Ticket
from backend.models.user import User
from backend.routers import mail as R
from backend.services import mail_sync as S

PDF = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n1 0 obj << /Type /Catalog >> endobj\ntrailer << /Root 1 0 R >>\n%%EOF\n"


def _mail_with_attachment() -> bytes:
    m = EmailMessage()
    m["From"] = "Buchhaltung Müller <Buchhaltung@Mueller.example>"
    m["To"] = "finance@yuanbo.example"
    m["Cc"] = "chef@mueller.example"
    m["Subject"] = "发票 Rechnung 2026-11 ÄÖÜ"
    m["Date"] = formatdate(1761900000)
    m["Message-ID"] = "<rechnung-2026-11@mueller.example>"
    m.set_content("Sehr geehrte Damen und Herren,\nanbei die Rechnung 2026-11.\nMit freundlichen Grüßen")
    m.add_alternative("<html><body><p>Sehr geehrte Damen und Herren,</p><p>anbei die <b>Rechnung</b> 2026-11.</p></body></html>", subtype="html")
    m.add_attachment(PDF, maintype="application", subtype="pdf", filename="Rechnung_2026-11.pdf")
    m.add_attachment(b"MZ\x90\x00 not allowed", maintype="application", subtype="octet-stream", filename="setup.exe")
    return m.as_bytes()


def _mail_from_customer() -> bytes:
    m = EmailMessage()
    m["From"] = "AP@Amazon.example"
    m["To"] = "finance@yuanbo.example"
    m["Subject"] = "Zahlungsavis KW 44"
    m["Date"] = formatdate(1761986400)
    m["Message-ID"] = "<avis-44@amazon.example>"
    m.set_content("Wir haben YB-RE-2026-00001 angewiesen.")
    return m.as_bytes()


class FakeIMAP:
    """Just enough of imaplib.IMAP4_SSL: login, EXAMINE, UID SEARCH / FETCH; records every command it saw."""
    messages = {101: _mail_with_attachment, 102: _mail_from_customer}
    password = "s3cret"
    instances: list = []

    def __init__(self, host, port=993, timeout=None):
        self.host, self.port, self.timeout = host, port, timeout
        self.commands: list[tuple] = []
        self.readonly = None
        self.logged_in = None
        FakeIMAP.instances.append(self)

    def login(self, user, password):
        if password != FakeIMAP.password:
            raise imaplib.IMAP4.error(b"[AUTHENTICATIONFAILED] Invalid credentials (Failure)")
        self.logged_in = user
        return "OK", [b"Logged in"]

    def select(self, mailbox="INBOX", readonly=False):
        self.readonly = readonly
        self.commands.append(("SELECT", mailbox, readonly))
        return "OK", [str(len(self.messages)).encode()]

    def uid(self, command, *args):
        self.commands.append(("UID " + command,) + args)
        if command == "SEARCH":
            crit = args[-1]
            if crit.startswith("UID "):
                start = int(crit[4:].split(":")[0])
                # a real server always returns the highest UID for "n:*", even when n is above it
                hits = [u for u in self.messages if u >= start] or [max(self.messages)]
            else:
                hits = list(self.messages)
            return "OK", [" ".join(str(u) for u in sorted(hits)).encode()]
        if command == "FETCH":
            uid, spec = int(args[0]), args[1]
            raw = self.messages[uid]()
            return "OK", [(f"1 (UID {uid} BODY[] {{{len(raw)}}}".encode(), raw), b")"]
        if command == "STORE":
            raise AssertionError("the sync must never change flags")
        return "NO", [b"unsupported"]

    def logout(self):
        self.commands.append(("LOGOUT",))
        return "BYE", [b"bye"]


class MailInboxTests(unittest.TestCase):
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
        self.db.add(Supplier(code="S001", name="Müller Logistik", email="buchhaltung@mueller.example"))
        self.db.commit()
        self.acc = R.create_account(R.AccountIn(name="财务邮箱", address="finance@yuanbo.example", owner_dept="fin", smtp_host="smtp.example.com",
                                                 username="finance@yuanbo.example", password="s3cret", imap_host="imap.example.com", imap_port=993,
                                                 imap_security="ssl", imap_enabled=True, is_default=True), self.admin, self.db)
        FakeIMAP.instances = []
        self.patch = mock.patch.object(S.imaplib, "IMAP4_SSL", FakeIMAP)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.db.close()
        self.engine.dispose()

    def _account(self) -> MailAccount:
        return self.db.get(MailAccount, self.acc["id"])

    def _sync(self):
        return S.sync_account(self.db, self._account())

    def test_account_returns_imap_settings_without_password(self):
        self.assertEqual((self.acc["imap_host"], self.acc["imap_security"], self.acc["imap_enabled"]), ("imap.example.com", "ssl", True))
        self.assertNotIn("password", self.acc)
        self.assertNotIn("password_enc", self.acc)

    def test_sync_stores_mails_read_only_and_dedupes(self):
        r = self._sync()
        self.assertEqual((r["fetched"], r["new"], r["skipped"], r["error"]), (2, 2, 0, None))
        rows = self.db.scalars(select(InboundMail).order_by(InboundMail.uid)).all()
        self.assertEqual(len(rows), 2)
        first, second = rows
        # decoded UTF-8 subject and sender name, lower-cased address, text/plain preferred over html
        self.assertEqual(first.subject, "发票 Rechnung 2026-11 ÄÖÜ")
        self.assertEqual((first.from_name, first.from_address), ("Buchhaltung Müller", "buchhaltung@mueller.example"))
        self.assertIn("anbei die Rechnung 2026-11.", first.text)
        self.assertNotIn("<", first.text)
        self.assertEqual(first.cc, "chef@mueller.example")
        self.assertIsNotNone(first.sent_at)
        # the PDF is saved as FileBlob; the .exe is noted but not stored
        atts = json.loads(first.attachments_json)
        self.assertTrue(first.has_attachments)
        self.assertEqual([a["filename"] for a in atts], ["Rechnung_2026-11.pdf", "setup.exe"])
        blob = self.db.get(FileBlob, atts[0]["file_id"])
        self.assertEqual((blob.filename, blob.content_type, blob.data), ("Rechnung_2026-11.pdf", "application/pdf", PDF))
        self.assertIsNone(atts[1]["file_id"])
        self.assertIn("不支持", atts[1]["skipped"])
        # auto-link by sender address (case-insensitive): supplier and customer
        self.assertEqual((first.related_type, first.related_label), ("supplier", "Müller Logistik"))
        self.assertEqual((second.related_type, second.related_id, second.related_label), ("customer", 1, "Amazon EU"))
        self.assertEqual(second.status, "new")
        # account state advanced, no error
        a = self._account()
        self.assertEqual(a.imap_last_uid, 102)
        self.assertIsNotNone(a.imap_last_sync_at)
        self.assertIsNone(a.imap_last_error)
        # read-only: EXAMINE + BODY.PEEK, never STORE
        fake = FakeIMAP.instances[-1]
        self.assertTrue(fake.readonly)
        self.assertEqual(fake.logged_in, "finance@yuanbo.example")
        fetches = [c for c in fake.commands if c[0] == "UID FETCH"]
        self.assertEqual(len(fetches), 2)
        self.assertTrue(all("BODY.PEEK[]" in c[2] for c in fetches))
        self.assertFalse(any(c[0] == "UID STORE" for c in fake.commands))
        self.assertEqual(fake.commands[-1], ("LOGOUT",))
        # second sync: the server answers "102" for "UID 103:*" — filtered, nothing new
        r2 = self._sync()
        self.assertEqual((r2["fetched"], r2["new"], r2["error"]), (0, 0, None))
        self.assertEqual(self.db.scalar(select(InboundMail).where(InboundMail.id > 2)), None)
        self.assertEqual(self._account().imap_last_uid, 102)
        # even when the server re-sends an old UID, the Message-ID dedupe skips it
        a = self._account()
        a.imap_last_uid = None
        self.db.commit()
        r3 = self._sync()
        self.assertEqual((r3["fetched"], r3["new"], r3["skipped"]), (2, 0, 2))
        self.assertEqual(len(self.db.scalars(select(InboundMail)).all()), 2)

    def test_login_failure_is_recorded_not_raised(self):
        R.update_account(self.acc["id"], R.AccountIn(name="财务邮箱", address="finance@yuanbo.example", owner_dept="fin", smtp_host="smtp.example.com",
                                                      username="finance@yuanbo.example", password="wrong", imap_host="imap.example.com", imap_port=993,
                                                      imap_security="ssl", imap_enabled=True), self.admin, self.db)
        r = self._sync()
        self.assertIn("登录失败", r["error"])
        self.assertIn("AUTHENTICATIONFAILED", r["error"])
        self.assertEqual(r["new"], 0)
        self.assertIn("登录失败", self._account().imap_last_error)
        self.assertEqual(self.db.scalars(select(InboundMail)).all(), [])
        # the admin's 测试收信 button says the same, readable
        with self.assertRaises(RuntimeError) as ctx:
            S.test_imap(self._account())
        self.assertIn("登录失败", str(ctx.exception))
        self.assertFalse(R.test_imap_account(self.acc["id"], self.admin, self.db)["ok"])
        # the endpoint returns the dict too (department member), and records an audit line
        r = R.sync_account_now(self.acc["id"], 100, self.fin, self.db)
        self.assertIn("登录失败", r["error"])
        # fixed password → works again, error cleared
        R.update_account(self.acc["id"], R.AccountIn(name="财务邮箱", address="finance@yuanbo.example", owner_dept="fin", smtp_host="smtp.example.com",
                                                      username="finance@yuanbo.example", password="s3cret", imap_host="imap.example.com", imap_port=993,
                                                      imap_security="ssl", imap_enabled=True), self.admin, self.db)
        self.assertTrue(R.test_imap_account(self.acc["id"], self.admin, self.db)["ok"])
        self.assertEqual(R.sync_account_now(self.acc["id"], 100, self.fin, self.db)["new"], 2)
        self.assertIsNone(self._account().imap_last_error)

    def test_visibility_by_department(self):
        R.create_account(R.AccountIn(name="人事邮箱", address="hr@yuanbo.example", owner_dept="hr", smtp_host="smtp.example.com",
                                     imap_host="imap.example.com"), self.admin, self.db)
        self._sync()
        self.assertEqual(len(R.inbox(None, "new", None, None, None, 200, self.fin, self.db)), 2)
        self.assertEqual(len(R.inbox(None, "new", None, None, None, 200, self.admin, self.db)), 2)
        self.assertEqual(R.inbox(None, None, None, None, None, 200, self.hr, self.db), [])
        with self.assertRaises(HTTPException) as ctx:
            R.inbox_detail(1, self.hr, self.db)
        self.assertEqual(ctx.exception.status_code, 404)
        with self.assertRaises(HTTPException) as ctx:
            R.inbox(None, None, None, None, None, 200, self.worker, self.db)
        self.assertEqual(ctx.exception.status_code, 403)
        with self.assertRaises(HTTPException) as ctx:  # hr may not sync the finance mailbox
            R.sync_account_now(self.acc["id"], 100, self.hr, self.db)
        self.assertEqual(ctx.exception.status_code, 403)
        # list rows carry no body; detail does; search and the unread count in meta
        rows = R.inbox(None, "new", "rechnung", None, None, 200, self.fin, self.db)
        self.assertEqual([r["subject"] for r in rows], ["发票 Rechnung 2026-11 ÄÖÜ"])
        self.assertNotIn("text", rows[0])
        self.assertEqual(rows[0]["account"], "财务邮箱")
        detail = R.inbox_detail(rows[0]["id"], self.fin, self.db)
        self.assertIn("anbei die Rechnung", detail["text"])
        self.assertEqual(detail["attachments"][0]["filename"], "Rechnung_2026-11.pdf")
        meta = R.meta(self.fin, self.db)
        self.assertEqual((meta["inbox_unread"], meta["accounts"][0]["inbox_unread"], meta["inbox_enabled"]), (2, 2, True))
        self.assertIn("other_external_letter", meta["flow_types"])
        self.assertIn("question", meta["ticket_kinds"])
        # read → archived → back; archived rows leave the default list
        R.inbox_read(rows[0]["id"], self.fin, self.db)
        self.assertEqual(R.meta(self.fin, self.db)["inbox_unread"], 1)
        R.inbox_archive(rows[0]["id"], False, self.fin, self.db)
        self.assertEqual(len(R.inbox(None, "all", None, None, None, 200, self.fin, self.db)), 1)
        self.assertEqual(len(R.inbox(None, "archived", None, None, None, 200, self.fin, self.db)), 1)
        R.inbox_archive(rows[0]["id"], True, self.fin, self.db)
        self.assertEqual(len(R.inbox(None, "all", None, None, None, 200, self.fin, self.db)), 2)
        # the attachment download checks the file belongs to the mail
        resp = R.inbox_attachment(rows[0]["id"], detail["attachments"][0]["file_id"], False, self.fin, self.db)
        self.assertEqual(resp.body, PDF)
        with self.assertRaises(HTTPException):
            R.inbox_attachment(rows[0]["id"], 9999, False, self.fin, self.db)

    def test_to_ticket_carries_attachment(self):
        self._sync()
        mid = self.db.scalar(select(InboundMail.id).where(InboundMail.uid == 101))
        out = R.inbox_to_ticket(mid, R.ToTicketIn(kind="data"), self.fin, self.db)
        t = self.db.get(Ticket, out["ticket"]["id"])
        self.assertEqual((t.kind, t.title, t.requester), ("data", "发票 Rechnung 2026-11 ÄÖÜ", "fin"))
        self.assertTrue(t.description.startswith("来自邮件 Buchhaltung Müller <buchhaltung@mueller.example>"))
        self.assertIn("anbei die Rechnung", t.description)
        self.assertEqual([a["filename"] for a in json.loads(t.attachments_json)], ["Rechnung_2026-11.pdf"])
        self.assertEqual(json.loads(t.context_json)["mail_id"], mid)
        row = self.db.get(InboundMail, mid)
        self.assertEqual((row.ticket_id, row.status), (t.id, "read"))
        with self.assertRaises(HTTPException) as ctx:  # not twice
            R.inbox_to_ticket(mid, R.ToTicketIn(), self.fin, self.db)
        self.assertEqual(ctx.exception.status_code, 409)

    def test_to_flow_creates_workflow_request(self):
        self._sync()
        mid = self.db.scalar(select(InboundMail.id).where(InboundMail.uid == 102))
        out = R.inbox_to_flow(mid, R.ToFlowIn(), self.fin, self.db)
        req = self.db.get(AdminWorkflowRequest, out["request"]["id"])
        self.assertEqual((req.request_type, req.title, req.requested_by, req.status), ("other_external_letter", "Zahlungsavis KW 44", "fin", "open"))
        self.assertIn("angewiesen", req.summary)
        self.assertEqual(json.loads(req.details_json)["from"], "ap@amazon.example")
        self.assertEqual(self.db.get(InboundMail, mid).request_id, req.id)
        # a type the role may not start is refused; a role outside the workflow roles too
        other = self.db.scalar(select(InboundMail.id).where(InboundMail.uid == 101))
        with self.assertRaises(HTTPException) as ctx:
            R.inbox_to_flow(other, R.ToFlowIn(request_type="employee_termination"), self.fin, self.db)
        self.assertEqual(ctx.exception.status_code, 403)

    def test_link_validates_record(self):
        self._sync()
        mid = self.db.scalar(select(InboundMail.id).where(InboundMail.uid == 101))
        with self.assertRaises(HTTPException) as ctx:
            R.inbox_link(mid, R.LinkIn(related_type="customer", related_id=999), self.fin, self.db)
        self.assertEqual(ctx.exception.status_code, 404)
        d = R.inbox_link(mid, R.LinkIn(related_type="customer", related_id=1), self.fin, self.db)
        self.assertEqual((d["related_type"], d["related_id"], d["related_label"]), ("customer", 1, "Amazon EU"))
        d = R.inbox_link(mid, R.LinkIn(), self.fin, self.db)
        self.assertIsNone(d["related_type"])
        self.assertEqual([o["label"] for o in R.inbox_link_options("supplier", "müller", self.fin, self.db)], ["Müller Logistik S001"])

    def test_html_only_mail_is_stripped(self):
        self.assertEqual(S.html_to_text("<html><style>p{}</style><body><p>Hallo&nbsp;Welt</p><br><div>Zeile 2</div></body></html>"), "Hallo Welt\n\nZeile 2")
        m = EmailMessage()
        m["From"] = "noreply@portal.example"
        m["Subject"] = "=?utf-8?b?5Lqk5LuY5rWB5rOo?="
        m["Message-ID"] = "<h1@portal.example>"
        m.set_content("<p>Nur <i>HTML</i></p>", subtype="html")
        row = S.store_message(self.db, self._account(), 7, m.as_bytes())
        self.assertEqual((row.subject, row.text, row.has_attachments, row.related_type), ("交付流注", "Nur HTML", False, None))


if __name__ == "__main__":
    unittest.main()
