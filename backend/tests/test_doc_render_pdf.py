"""模板 → PDF: to_pdf renders Chinese + umlauts + bold + headings + page breaks (and empty text) to a real PDF;
personnel render mode pdf downloads a PDF and save_pdf files a .pdf document in the employee's folder;
group render pdf / save_pdf give a PDF download / a stored file blob with the counterparty's e-mail."""
import unittest
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.employee import Employee
from backend.models.finance import Customer
from backend.models.group import LegalEntity
from backend.models.personnel import DocTemplate, EmployeeDocument, FileBlob
from backend.models.user import User
from backend.routers import group as GR
from backend.routers import personnel as PR
from backend.seed.group_templates import TEMPLATES
from backend.services import group as G
from backend.services.doc_render import to_pdf

SETTINGS = {"company_name": "Yuan Bo GmbH", "company_address": "Yuanstr. 1\n40210 Düsseldorf", "company_register": "AG Düsseldorf HRB 1",
            "company_representative": "GF", "company_timezone": "Europe/Berlin", "holiday_state": "NW", "vat_rate": 0.19,
            "social_rate": 0.21, "vacation_rate": 0.10, "sick_rate": 0.05, "intercompany_markup": 0.05,
            "intercompany_tax_treatment": "domestic_standard", "invoice_payment_days": 14}

TEXT = ("# Abmahnung / 警告\n\nSehr geehrte Frau **Müller**, 尊敬的 **张三** 女士：\nZeile zwei mit Ä Ö Ü ß.\n\n"
        "## Begründung / 事由\n\nAm 01.10.2026 …\n\n---\n\nSeite zwei · 第二页")


class ToPdfTests(unittest.TestCase):
    def test_renders_cjk_umlauts_bold_headings_and_page_break(self):
        data = to_pdf(TEXT, "Abmahnung – 张三", {"name": "Yuan Bo GmbH", "address": "Yuanstr. 1\n40210 Düsseldorf", "register": "AG Düsseldorf HRB 1"})
        self.assertTrue(data.startswith(b"%PDF"))
        self.assertIn(b"/Count 2", data)  # the --- line made a second page
        self.assertGreater(len(data), 2000)

    def test_empty_text_still_gives_a_pdf(self):
        self.assertTrue(to_pdf("").startswith(b"%PDF"))
        self.assertTrue(to_pdf(None).startswith(b"%PDF"))
        self.assertTrue(to_pdf("nur Text", letterhead={}).startswith(b"%PDF"))


class RenderPdfTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        mock.patch("backend.services.settings_store.get_all", return_value=SETTINGS).start()
        mock.patch("backend.services.settings_store.get", side_effect=lambda k: SETTINGS.get(k)).start()
        self.admin = User(username="adm", password_hash="x", display_name="行政", role="admin")
        self.login = User(username="zhang", password_hash="x", display_name="张三", role="worker", email="zhang@example.com")
        self.db.add_all([self.admin, self.login])
        self.db.commit()
        self.emp = Employee(emp_no="E-1", name="张三 Müller", primary_warehouse="UNA", biz_line="渊博", hourly_rate=14, address="Musterstr. 1, 40210 Düsseldorf",
                            user_id=self.login.id)
        self.tpl = DocTemplate(code="ABMAHNUNG_T", name="Abmahnung（警告）", category="warning", language="de",
                               body="# Abmahnung\n\n{{employee.name}} · {{company.name}}\n\n**Grund:** {{grund|Grund der Abmahnung}}\n\n---\n\n{{today}}")
        self.db.add_all([self.emp, self.tpl])
        self.db.commit()

    def tearDown(self):
        mock.patch.stopall()
        self.db.close()
        self.engine.dispose()

    def test_personnel_pdf_download_and_save_pdf_files_a_pdf_document(self):
        r = PR.render_template(self.tpl.id, PR.RenderIn(employee_id=self.emp.id, values={"grund": "Zu spät"}, mode="pdf"), self.admin, self.db)
        self.assertEqual(r.media_type, "application/pdf")
        self.assertTrue(r.body.startswith(b"%PDF"))
        self.assertIn("ABMAHNUNG_T_E-1_", r.headers["content-disposition"])
        self.assertIn(".pdf", r.headers["content-disposition"])
        # docx and preview unchanged
        self.assertTrue(PR.render_template(self.tpl.id, PR.RenderIn(employee_id=self.emp.id, values={"grund": "x"}, mode="docx"), self.admin, self.db).body.startswith(b"PK"))
        self.assertIn("<h1>", PR.render_template(self.tpl.id, PR.RenderIn(employee_id=self.emp.id, mode="preview"), self.admin, self.db)["html"])
        # save_pdf: stored in the employee's documents, category of the template, .pdf filename, e-mail via the login account
        with self.assertRaises(HTTPException):  # missing manual field → refused like 'save'
            PR.render_template(self.tpl.id, PR.RenderIn(employee_id=self.emp.id, mode="save_pdf"), self.admin, self.db)
        out = PR.render_template(self.tpl.id, PR.RenderIn(employee_id=self.emp.id, values={"grund": "Zu spät"}, mode="save_pdf"), self.admin, self.db)
        doc = self.db.get(EmployeeDocument, out["document_id"])
        blob = self.db.get(FileBlob, doc.file_id)
        self.assertEqual((doc.employee_id, doc.category, doc.source, doc.template_id), (self.emp.id, "warning", "generated", self.tpl.id))
        self.assertTrue(out["filename"].endswith(".pdf"))
        self.assertEqual(blob.filename, out["filename"])
        self.assertEqual(blob.content_type, "application/pdf")
        self.assertTrue(blob.data.startswith(b"%PDF"))
        self.assertEqual(out["employee_email"], "zhang@example.com")
        self.assertEqual(out["employee_name"], "张三 Müller")
        with self.assertRaises(HTTPException):
            PR.render_template(self.tpl.id, PR.RenderIn(employee_id=self.emp.id, mode="xlsx"), self.admin, self.db)

    def test_group_render_pdf_and_save_pdf(self):
        self.assertEqual(G.seed(self.db), 3)
        for t in TEMPLATES:
            self.db.add(DocTemplate(**t))
        cust = Customer(name="Amazon EU", address="Lagerweg 1\n44135 Dortmund", country="DE", email="ap@amazon.example", is_active=True)
        self.db.add(cust)
        self.db.commit()
        yb = self.db.scalar(select(LegalEntity).where(LegalEntity.code == "YUANBO"))
        tpl = next(t for t in GR.templates(self.admin, self.db) if GR._counterparty_kind(t["code"]) == "customer")
        pv = GR.render(tpl["code"], GR.RenderIn(entity_id=yb.id, customer_id=cust.id, mode="preview"), self.admin, self.db)
        values = {f["key"]: f["value"] or "x" for f in pv["fields"]}  # fill what the seeded entity leaves empty
        r = GR.render(tpl["code"], GR.RenderIn(entity_id=yb.id, customer_id=cust.id, values=values, mode="pdf"), self.admin, self.db)
        self.assertEqual(r.media_type, "application/pdf")
        self.assertTrue(r.body.startswith(b"%PDF"))
        self.assertIn(".pdf", r.headers["content-disposition"])
        out = GR.render(tpl["code"], GR.RenderIn(entity_id=yb.id, customer_id=cust.id, values=values, mode="save_pdf"), self.admin, self.db)
        blob = self.db.get(FileBlob, out["file_id"])
        self.assertTrue(blob.data.startswith(b"%PDF"))
        self.assertTrue(out["filename"].endswith(".pdf"))
        self.assertEqual(blob.filename, out["filename"])
        self.assertEqual((out["counterparty_email"], out["counterparty_name"]), ("ap@amazon.example", "Amazon EU"))
        self.assertIn("Lagerweg 1", out["counterparty_address"])
        # docx unchanged
        self.assertTrue(GR.render(tpl["code"], GR.RenderIn(entity_id=yb.id, customer_id=cust.id, values=values, mode="docx"), self.admin, self.db).body.startswith(b"PK"))


if __name__ == "__main__":
    unittest.main()
