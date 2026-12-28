"""F-50 (owner, 2026-12-27): the German drafts for the vacation reminder, the BEM invitation and the ID notice — what the
law asks for is in them, the vacation numbers come from the account, and the BEM letter never gets into the personnel file."""
import unittest
from datetime import date
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.employee import Employee
from backend.models.hr_management import VacationBalanceAdjustment
from backend.models.personnel import DocTemplate, EmployeeContract, EmployeeDocument, LeaveRecord
from backend.models.user import User
from backend.routers import personnel as PR
from backend.seed.templates import LEGAL_NOTE, TEMPLATES
from backend.services.doc_render import fields_of

DAY = date(2027, 1, 11)
COMPANY = {"company_name": "Muster Logistik GmbH", "company_address": "Hafenstr. 1\n40210 Düsseldorf", "company_register": "AG Düsseldorf HRB 1",
           "company_representative": "Max Muster, Geschäftsführer", "company_timezone": "Europe/Berlin"}
NEW = {t["code"]: t for t in TEMPLATES if t["code"] in ("URLAUBSHINWEIS", "AUSWEISHINWEIS", "BEM_EINLADUNG")}


class TemplateTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.db = sessionmaker(bind=engine)()
        self.hr = User(username="hr", password_hash="x", display_name="HR", role="hr", is_active=True)
        self.eva = Employee(emp_no="YB-1", name="Eva Muster", source_type="own", status="active", join_date=date(2024, 3, 1),
                            address="Musterstr. 1, 40210 Düsseldorf")
        self.db.add_all([self.hr, self.eva, *(DocTemplate(is_active=True, version=1, **t) for t in NEW.values())])
        self.db.flush()
        self.db.add(EmployeeContract(employee_id=self.eva.id, contract_no="A-1", start_date=date(2024, 3, 1), status="active",
                                     vacation_days=24))
        self.db.commit()
        for target in ("backend.routers.personnel.business_date", "backend.services.access.business_date",
                       "backend.routers.hr_management.business_date"):
            mock.patch(target, return_value=DAY).start()
        mock.patch("backend.services.settings_store.get_all", return_value=COMPANY).start()
        mock.patch("backend.services.settings_store.get", side_effect=COMPANY.get).start()

    def tearDown(self):
        mock.patch.stopall()
        self.db.close()

    def render(self, code, mode="preview", values=None):
        t = self.db.scalar(select(DocTemplate).where(DocTemplate.code == code))
        return PR.render_template(t.id, PR.RenderIn(employee_id=self.eva.id, mode=mode, values=values or {}), self.hr, self.db)

    def values(self, out):
        return {f["key"]: f["value"] for f in out["fields"]}

    # ── what has to be in them ──────────────────────────────────────────────
    def test_the_drafts_say_what_the_law_asks_for(self):
        for code, words in {
            "URLAUBSHINWEIS": ("fordern Sie auf", "verfällt mit Ablauf des 31.12.", "§ 7 Abs. 3 BUrlG", "31.03."),
            "AUSWEISHINWEIS": ("Personalausweis", "Pass", "Passersatz", "Ausweisersatz", "Zollverwaltung", "vor Beginn meiner Arbeit schriftlich"),
            "BEM_EINLADUNG": ("§ 167 Abs. 2 SGB IX", "freiwillig", "jederzeit", "keine Diagnose", "Vertrauensperson", "getrennt von der Personalakte",
                              "Schwerbehindertenvertretung", "Datenschutzaufsichtsbehörde", "Rückmeldung"),
        }.items():
            for word in words:
                self.assertIn(word, NEW[code]["body"], code)
            self.assertIn(LEGAL_NOTE, NEW[code]["description"])            # a lawyer reads them before they go out
            self.assertEqual((NEW[code]["language"], NEW[code]["category"]), ("de", "other"))

    # ── vacation numbers ────────────────────────────────────────────────────
    def test_the_vacation_numbers_come_from_the_account(self):
        self.db.add_all([LeaveRecord(employee_id=self.eva.id, leave_type="urlaub", start_date=date(2027, 1, 4), end_date=date(2027, 1, 5),
                                     days=2, status="approved"),
                         LeaveRecord(employee_id=self.eva.id, leave_type="urlaub", start_date=date(2027, 5, 3), end_date=date(2027, 5, 7),
                                     days=5, status="pending"),
                         VacationBalanceAdjustment(employee_id=self.eva.id, year=2027, days_delta=3.5, reason="Übertrag aus 2026", status="approved")])
        self.db.commit()
        out = self.render("URLAUBSHINWEIS")
        got = self.values(out)
        self.assertEqual([got[k] for k in ("urlaubsjahr", "urlaub_anspruch", "urlaub_uebertrag", "urlaub_genommen", "urlaub_offen")],
                         ["2027", "24", "3,5", "2", "25,5"])
        self.assertEqual(out["missing"], [])
        self.assertTrue(any("手工调整" in w for w in out["warnings"]))
        self.assertTrue(any("5 天年假申请没批" in w for w in out["warnings"]))
        # what HR types wins, and the sum follows
        got = self.values(self.render("URLAUBSHINWEIS", values={"urlaub_uebertrag": "0"}))
        self.assertEqual((got["urlaub_uebertrag"], got["urlaub_offen"]), ("0", "22"))
        self.assertTrue(any("数字" in w for w in self.render("URLAUBSHINWEIS", values={"urlaub_uebertrag": "keine"})["warnings"]))
        self.assertTrue(any("年份" in w for w in self.render("URLAUBSHINWEIS", values={"urlaubsjahr": "27"})["warnings"]))

    def test_somebody_who_joins_during_the_year_gets_the_part_of_the_year(self):
        self.eva.join_date = date(2027, 7, 1)
        self.db.commit()
        self.assertEqual(self.values(self.render("URLAUBSHINWEIS"))["urlaub_anspruch"], "12")
        self.eva.severe_disability = True
        self.db.commit()
        self.assertTrue(any("§ 208 SGB IX" in w for w in self.render("URLAUBSHINWEIS")["warnings"]))

    def test_without_a_contract_nothing_is_invented(self):
        self.db.query(EmployeeContract).delete()
        self.db.commit()
        out = self.render("URLAUBSHINWEIS")
        self.assertIn("urlaub_anspruch", out["missing"])
        self.assertTrue(any("没有生效的劳动合同" in w for w in out["warnings"]))

    # ── filing ──────────────────────────────────────────────────────────────
    def test_the_id_notice_goes_into_the_file(self):
        self.assertTrue(self.values(self.render("AUSWEISHINWEIS"))["branche"].startswith("Speditions-"))
        self.render("AUSWEISHINWEIS", "save_pdf")
        self.assertEqual(self.db.scalar(select(EmployeeDocument.category)), "other")

    def test_the_bem_letter_is_only_downloaded(self):
        values = {f["key"]: "x" for f in fields_of(NEW["BEM_EINLADUNG"]["body"])}
        out = self.render("BEM_EINLADUNG", values=values)
        self.assertFalse(out["can_file"])
        self.assertTrue(any("BEM 档案" in w for w in out["warnings"]))
        self.assertTrue(self.render("URLAUBSHINWEIS")["can_file"])
        for mode in ("save", "save_pdf"):
            with self.assertRaises(HTTPException) as cm:
                self.render("BEM_EINLADUNG", mode, values)
            self.assertEqual(cm.exception.status_code, 400)
        self.assertIsNone(self.db.scalar(select(EmployeeDocument.id)))
        self.assertTrue(self.render("BEM_EINLADUNG", "pdf", values).body.startswith(b"%PDF"))
        self.assertTrue(self.render("BEM_EINLADUNG", "docx", values).body.startswith(b"PK"))


if __name__ == "__main__":
    unittest.main()
