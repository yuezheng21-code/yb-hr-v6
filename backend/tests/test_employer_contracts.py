"""雇主跟着劳动合同走: the employer (Arbeitgeber) is a party to the employment contract, not a field of the person. Moving a
worker from Yuan Bo GmbH to Rental 579 GmbH is a new employment relationship with a new contract; every payroll day belongs
to the employer of the contract in force on that day — payslips (one per company, own letterhead, own MiLoG check and
Zeitkonto), LODAS / Lohn-CSV / DATEV check per Mandant, and the lender of an intra-group leasing hour."""
import inspect
import io
import json
import unittest
from datetime import date
from unittest import mock

from fastapi import HTTPException
from pypdf import PdfReader
from sqlalchemy import create_engine, select, text, true
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend import database as D
from backend.database import Base
from backend.models.domain import CustomerContract, WorkAssignment, WorkPackage
from backend.models.employee import Employee
from backend.models.finance import Customer, Payslip
from backend.models.group import LegalEntity
from backend.models.hr_management import MinimumWageRule, TimeAccountEntry
from backend.models.personnel import EmployeeContract, EmployeeEvent
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.routers import finance as F
from backend.routers import personnel as PR
from backend.services import group as G
from backend.services import payroll_cycle as P
from backend.services import settings_store
from backend.services import terminations as T
from backend.services.contract_coverage import Employers, employer_on
from backend.services.settlement_calc import calc_settlement

PERIOD = "2026-11"
SWITCH = date(2026, 11, 16)   # Yuan Bo until 15.11.2026, Rental 579 from 16.11.2026


class EmployerFixture(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.settings = dict(settings_store.DEFAULTS, datev_berater_nr="4711", datev_mandant_nr="9999", lodas_la_hours="100",
                             lodas_la_bonus="300", lodas_la_piece="200", company_name="Global Settings GmbH", holiday_state="NW",
                             intercompany_markup=0.05, social_rate=0.21, vacation_rate=0.10, sick_rate=0.05)
        mock.patch.object(settings_store, "get_all", lambda: dict(self.settings)).start()
        mock.patch.object(settings_store, "get", lambda k: self.settings.get(k, settings_store.DEFAULTS.get(k))).start()
        # the pay gate (0.1: worker + employer, our quantity confirmation of piece rows; never the client) is covered in
        # test_pay_gate; here every booked own row counts
        mock.patch.object(P, "_base_filter", lambda: (Timesheet.approval_status == "booked", Timesheet.source_type == "own")).start()
        mock.patch.object(F, "timesheet_tripartite_verified_condition", lambda: true()).start()
        self.clock = [mock.patch(target, return_value=date(2026, 11, 1)).start() for target in (
            "backend.services.access.business_date", "backend.routers.personnel.business_date")]
        self.admin = User(username="adm", password_hash="x", display_name="Admin", role="admin")
        self.fin = User(username="fin", password_hash="x", display_name="Fin", role="fin")
        self.hr = User(username="hr", password_hash="x", display_name="HR", role="hr")
        self.yb = LegalEntity(code="YUANBO", name="Yuan Bo GmbH", short_name="Yuan Bo", datev_mandant_nr="1001",
                              address="Werkstr. 1, 40210 Düsseldorf", tax_number="103/111/11111", status="active",
                              roles='["werkvertrag"]')
        self.r579 = LegalEntity(code="RENTAL579", name="Rental 579 GmbH", short_name="Rental 579", datev_mandant_nr="2002",
                                address="Mietweg 5, 47051 Duisburg", tax_number="134/222/22222", status="active",
                                roles='["aueg", "rental"]', aueg_permit_no="AÜG-1", aueg_permit_unlimited=True)
        self.closed = LegalEntity(code="OLD", name="Alt GmbH", short_name="Alt", status="closed")
        self.db.add_all([self.admin, self.fin, self.hr, self.yb, self.r579, self.closed, Warehouse(code="W1", name="Lager 1"),
                         MinimumWageRule(scope="DE_GENERAL", hourly_rate=13.90, effective_from=date(2026, 1, 1))])
        self.db.commit()
        self.worker = Employee(emp_no="W1", name="Wang Wei", status="active", source_type="own", hourly_rate=14.0,
                               datev_pnr="777", entity_id=self.yb.id, join_date=date(2026, 1, 1))
        self.db.add(self.worker)
        self.db.commit()
        self.n = 0

    def tearDown(self):
        mock.patch.stopall()
        self.db.close()
        self.engine.dispose()

    # ── helpers ────────────────────────────────────────────────────────────
    def on(self, day):
        for m in self.clock:
            m.return_value = day

    def contract(self, emp, start, rate, employer=None, **kw):
        # these tests change the employer on purpose: HR confirms it (0.4 employer_change; the 409 without the
        # confirmation is covered in test_p0_staffing_rules)
        kw.setdefault("employer_change", True)
        body = PR.ContractIn(contract_type=kw.pop("contract_type", "unbefristet"), start_date=start, hourly_rate=rate,
                             weekly_hours=40, workdays_per_week=5, employer_entity_id=employer, status="active", **kw)
        return PR.create_contract(emp.id, body, self.admin, self.db)

    def switch_employer(self, emp=None):
        """Yuan Bo contract from 01.01.2026; on 01.11. a new contract with Rental 579 from 16.11. is signed (same rate: a new
        rate needs a salary approval, also with another employer)."""
        emp = emp or self.worker
        self.on(date(2026, 1, 1))
        a = self.contract(emp, date(2026, 1, 1), emp.hourly_rate)
        self.on(date(2026, 11, 1))
        b = self.contract(emp, SWITCH, emp.hourly_rate, self.r579.id)
        return a, b

    def ts(self, emp, day, hours=8.0, rate=15.0, package_id=None):
        self.n += 1
        t = Timesheet(ts_no=f"T{self.n}", employee_id=emp.id, emp_no=emp.emp_no, emp_name=emp.name, work_date=day,
                      warehouse_code="W1", start_time="08:00", end_time="16:30", break_minutes=30, hours=hours, base_rate=rate,
                      settlement_type="hourly", approval_status="booked", source_type="own", work_package_id=package_id,
                      **calc_settlement("hourly", hours, rate))
        self.db.add(t)
        self.db.commit()
        return t

    def slips(self, emp=None):
        emp = emp or self.worker
        return {s.entity_id: s for s in self.db.scalars(select(Payslip).where(Payslip.employee_id == emp.id,
                                                                            Payslip.period == PERIOD)).all()}

    @staticmethod
    def earnings(slip):
        return [(x["label"], x["amount"]) for x in json.loads(slip.earnings)]

    def lodas(self, entity_id):
        return F.datev_lodas(PERIOD, entity_id, self.fin, self.db).body.decode("cp1252")

    def pdf_text(self, slip):
        data = F._render_slip(self.db, slip)
        return "".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(data)).pages)


class ContractEmployerTests(EmployerFixture):
    def test_employer_required_with_several_companies_and_must_be_active(self):
        new = Employee(emp_no="N1", name="Neu", status="active", source_type="own", hourly_rate=14.0)
        self.db.add(new)
        self.db.commit()
        with self.assertRaises(HTTPException) as refused:
            self.contract(new, date(2026, 11, 1), 14.0)
        self.assertEqual(refused.exception.status_code, 422)
        self.assertIn("雇主公司", refused.exception.detail)
        with self.assertRaises(HTTPException) as closed:
            self.contract(new, date(2026, 11, 1), 14.0, self.closed.id)
        self.assertEqual(closed.exception.status_code, 422)
        self.assertIn("已停用", closed.exception.detail)
        self.assertEqual(self.db.scalars(select(EmployeeContract).where(EmployeeContract.employee_id == new.id)).all(), [])
        out = self.contract(new, date(2026, 11, 1), 14.0, self.r579.id)
        self.assertEqual(out["employer_entity_id"], self.r579.id)
        self.db.refresh(new)
        self.assertEqual(new.entity_id, self.r579.id)   # in force today: the cached employer follows the contract

    def test_default_is_the_current_employer_and_one_company_needs_no_choice(self):
        out = self.contract(self.worker, date(2026, 11, 1), 14.0)
        self.assertEqual(out["employer_entity_id"], self.yb.id)
        self.r579.status = "closed"
        self.db.commit()
        solo = Employee(emp_no="S1", name="Solo", status="active", source_type="own", hourly_rate=14.0)
        self.db.add(solo)
        self.db.commit()
        self.assertEqual(self.contract(solo, date(2026, 11, 1), 14.0)["employer_entity_id"], self.yb.id)

    def test_amendment_never_changes_the_employer(self):
        c = self.contract(self.worker, date(2026, 1, 1), 14.0)
        with self.assertRaises(HTTPException) as refused:
            PR.amend_contract(c["id"], PR.AmendIn(effective_date=date(2026, 11, 16), change_summary="换公司",
                                                  employer_entity_id=self.r579.id), self.admin, self.db)
        self.assertEqual((refused.exception.status_code, refused.exception.detail), (422, PR.EMPLOYER_CHANGE_BY_AMENDMENT))
        self.assertEqual(self.db.get(EmployeeContract, c["id"]).status, "active")
        # the same employer (or none given) is an ordinary amendment that keeps it
        new = PR.amend_contract(c["id"], PR.AmendIn(effective_date=date(2026, 11, 16), change_summary="Stunden",
                                                    weekly_hours=35, employer_entity_id=self.yb.id), self.admin, self.db)
        self.assertEqual(new["employer_entity_id"], self.yb.id)

    def test_new_contract_with_another_employer_ends_the_old_one_and_the_job_switches_on_its_start(self):
        a, b = self.switch_employer()
        self.assertEqual(self.db.get(EmployeeContract, a["id"]).end_date, date(2026, 11, 15))
        self.assertTrue(any("新的劳动关系" in w and "§ 28a SGB IV" in w and "§ 613a BGB" in w for w in b["warnings"]))
        self.db.refresh(self.worker)
        self.assertEqual(self.worker.entity_id, self.yb.id)            # signed ahead: still Yuan Bo
        self.assertEqual(employer_on(self.db, self.worker.id, date(2026, 11, 15)), self.yb.id)
        self.assertEqual(employer_on(self.db, self.worker.id, SWITCH), self.r579.id)
        self.on(date(2026, 11, 15))
        self.assertEqual(PR.apply_due_employers(self.db), 0)
        self.on(SWITCH)
        self.assertEqual(PR.apply_due_employers(self.db), 1)
        self.db.refresh(self.worker)
        self.assertEqual(self.worker.entity_id, self.r579.id)
        self.assertEqual(PR.apply_due_employers(self.db), 0)            # idempotent
        ev = self.db.scalar(select(EmployeeEvent).where(EmployeeEvent.employee_id == self.worker.id,
                                                        EmployeeEvent.title.like("%雇主公司%")))
        self.assertIn("Yuan Bo → Rental 579", ev.title)
        self.assertIn("apply_due_employers", inspect.getsource(T._run_due_jobs))   # registered in the hourly HR job

    def test_pay_model_page_cannot_move_an_employee_with_contracts(self):
        self.contract(self.worker, date(2026, 1, 1), 14.0)
        with self.assertRaises(HTTPException) as refused:
            F.update_pay_model(self.worker.id, F.PayModelIn(pay_type="hourly", entity_id=self.r579.id), self.hr, self.db)
        self.assertEqual(refused.exception.status_code, 409)
        self.assertIn("劳动合同", refused.exception.detail)
        self.db.refresh(self.worker)
        self.assertEqual(self.worker.entity_id, self.yb.id)
        # the same company is no change
        self.assertEqual(F.update_pay_model(self.worker.id, F.PayModelIn(pay_type="hourly", entity_id=self.yb.id), self.hr, self.db),
                         {"ok": True})

    def test_legacy_employee_without_contracts_keeps_working(self):
        legacy = Employee(emp_no="L1", name="Lea Legacy", status="active", source_type="own", hourly_rate=15.0, datev_pnr="888",
                          entity_id=self.yb.id)
        self.db.add(legacy)
        self.db.commit()
        self.assertEqual(employer_on(self.db, legacy.id, SWITCH), self.yb.id)   # no contract: the recorded employer
        self.assertEqual(F.update_pay_model(legacy.id, F.PayModelIn(pay_type="hourly", entity_id=self.r579.id), self.hr, self.db),
                         {"ok": True})
        self.db.refresh(legacy)
        self.assertEqual(legacy.entity_id, self.r579.id)
        self.ts(legacy, date(2026, 11, 3))
        F.generate_payslips(PERIOD, self.hr, self.db)
        self.assertEqual(list(self.slips(legacy)), [self.r579.id])
        self.assertIn(";888;", self.lodas(self.r579.id))
        self.assertNotIn(";888;", self.lodas(self.yb.id))

    def test_first_employer_of_an_employee_whose_contracts_name_none(self):
        """Contracts from before the employer was recorded and no company on the employee: the pay-model page may record
        the first employer, and it is written onto those contracts too (nothing moves between companies)."""
        old = Employee(emp_no="O1", name="Olga", status="active", source_type="own", hourly_rate=14.0)
        self.db.add(old)
        self.db.commit()
        self.db.add(EmployeeContract(employee_id=old.id, contract_no="AV-OLD-1", contract_type="unbefristet",
                                     start_date=date(2025, 1, 1), hourly_rate=14.0, status="active"))
        self.db.commit()
        F.update_pay_model(old.id, F.PayModelIn(pay_type="hourly", entity_id=self.yb.id), self.hr, self.db)
        c = self.db.scalar(select(EmployeeContract).where(EmployeeContract.employee_id == old.id))
        self.assertEqual((c.employer_entity_id, self.db.get(Employee, old.id).entity_id), (self.yb.id, self.yb.id))

    def test_contract_text_carries_the_employer_of_the_contract(self):
        self.r579.representative = "Frau Rental"
        self.db.commit()
        _, b = self.switch_employer()
        from backend.models.personnel import DocTemplate
        tpl = DocTemplate(code="AV_TEST", name="Arbeitsvertrag", category="contract", body="Arbeitgeber: {{company.name}}")
        self.db.add(tpl)
        self.db.commit()
        out = PR.render_template(tpl.id, PR.RenderIn(employee_id=self.worker.id, contract_id=b["id"], mode="preview"),
                                 self.admin, self.db)
        self.assertIn("Rental 579 GmbH", json.dumps(out, ensure_ascii=False))
        self.assertNotIn("Global Settings GmbH", json.dumps(out, ensure_ascii=False))

    def test_startup_backfill_and_legacy_sqlite_constraint_detection(self):
        self.db.add(EmployeeContract(employee_id=self.worker.id, contract_no="AV-X", start_date=date(2025, 1, 1),
                                     hourly_rate=14.0, status="ended", end_date=date(2025, 12, 31)))
        self.db.add(Payslip(slip_no="LA-OLD", period="2025-12", employee_id=self.worker.id, emp_no="W1", emp_name="Wang Wei"))
        self.db.commit()
        with self.engine.begin() as conn:
            self.assertEqual(D._backfill_employers(conn), {"employee_contracts": 1, "payslips": 1})
            self.assertEqual(D._backfill_employers(conn), {})   # idempotent
        self.db.expire_all()
        self.assertEqual(self.db.scalar(select(EmployeeContract.employer_entity_id).where(EmployeeContract.contract_no == "AV-X")), self.yb.id)
        self.assertEqual(self.db.scalar(select(Payslip.entity_id).where(Payslip.slip_no == "LA-OLD")), self.yb.id)
        self.assertFalse(P.legacy_payslip_unique(self.db))   # created from the models: one payslip per employer
        old = create_engine("sqlite://")
        with old.begin() as conn:
            conn.execute(text("CREATE TABLE payslips (id INTEGER PRIMARY KEY, period VARCHAR(7), employee_id INTEGER, "
                              "CONSTRAINT uq_payslip_period_emp UNIQUE (period, employee_id))"))
        legacy_db = sessionmaker(bind=old)()
        self.assertTrue(P.legacy_payslip_unique(legacy_db))
        legacy_db.close()
        old.dispose()


class PayrollPerEmployerTests(EmployerFixture):
    def setUp(self):
        super().setUp()
        self.switch_employer()
        # Yuan Bo days paid well above the minimum, the Rental 579 days partly below it
        self.ts(self.worker, date(2026, 11, 2), rate=16.0)
        self.ts(self.worker, date(2026, 11, 3), rate=16.0)
        self.ts(self.worker, date(2026, 11, 16), rate=15.0)
        self.ts(self.worker, date(2026, 11, 17), rate=10.0)

    def test_lodas_csv_and_check_of_each_company_contain_only_its_days(self):
        yb, r = self.lodas(self.yb.id), self.lodas(self.r579.id)
        self.assertIn("MandantNr=1001", yb)
        self.assertIn("10;01/11/2026;777;100;1;16,00;W1;", yb)     # 2 × 8 h of Yuan Bo
        self.assertNotIn("MandantNr=2002", yb)
        self.assertIn("MandantNr=2002", r)
        self.assertIn("10;01/11/2026;777;100;1;16,00;W1;", r)      # 2 × 8 h of Rental 579, not 32 h
        self.assertNotIn("32,00", yb + r)
        self.assertIn("10;01/11/2026;777;300;4;22,40;W1;", r)      # MiLoG top-up only on the Rental 579 side
        self.assertNotIn(";300;", yb)
        csv_yb = F.payroll_csv(PERIOD, self.yb.id, self.hr, self.db).body.decode("utf-8")
        self.assertIn("777;W1;Wang Wei;2026-11;16,00", csv_yb)
        check = F.datev_check(PERIOD, None, self.hr, self.db)
        counts = {b["entity"]["code"]: b["payroll_employees"] for b in check["blocks"] if b["entity"]}
        self.assertEqual((counts["YUANBO"], counts["RENTAL579"]), (1, 1))
        self.assertEqual(check["unassigned"]["employees"], [])

    def test_two_payslips_with_their_own_letterhead_amounts_and_minimum_wage_check(self):
        out = F.generate_payslips(PERIOD, self.hr, self.db)
        self.assertEqual((out["created"], out["employer_changes"]), (2, 1))
        self.assertTrue(any("换了雇主公司" in n for n in out["notes"]))
        slips = self.slips()
        self.assertEqual(set(slips), {self.yb.id, self.r579.id})
        yb, r = slips[self.yb.id], slips[self.r579.id]
        self.assertEqual((yb.gross, yb.total_hours, yb.work_days), (256.0, 16.0, 2))
        self.assertEqual((r.gross, r.total_hours, r.work_days), (222.4, 16.0, 2))
        # per employment relationship: Rental 579 owes 16 h × 13.90 = 222.40 and paid 200 → 22.40; the month as a whole
        # (Yuan Bo's surplus) would hide it
        self.assertIn(("Mindestlohn-Differenz (MiLoG)", 22.4), self.earnings(r))
        self.assertNotIn("Mindestlohn-Differenz (MiLoG)", [label for label, _ in self.earnings(yb)])
        self.assertEqual(len(json.loads(yb.timesheet_ids)) + len(json.loads(r.timesheet_ids)), 4)
        text_yb, text_r = self.pdf_text(yb), self.pdf_text(r)
        self.assertIn("Yuan Bo GmbH", text_yb)
        self.assertNotIn("Rental 579", text_yb)
        self.assertIn("Rental 579 GmbH", text_r)
        self.assertNotIn("Yuan Bo", text_r)
        # regenerating updates the same two drafts
        again = F.generate_payslips(PERIOD, self.hr, self.db)
        self.assertEqual((again["created"], again["updated"]), (0, 2))
        # issuing stores each company's PDF
        seen = []
        real = F.payslip_pdf
        with mock.patch.object(F, "payslip_pdf", side_effect=lambda company, *a: seen.append(company["company_name"]) or real(company, *a)):
            F.issue_payslips([yb.id, r.id], self.hr, self.db)
        self.assertEqual(sorted(seen), ["Rental 579 GmbH", "Yuan Bo GmbH"])

    def test_statutory_import_matches_the_slip_of_the_selected_company(self):
        F.generate_payslips(PERIOD, self.hr, self.db)
        import asyncio
        from fastapi import UploadFile

        def run(csv_text, entity_id):
            upload = UploadFile(io.BytesIO(csv_text.encode("utf-8")), filename="abrechnung.csv")
            return asyncio.run(F.import_statutory(PERIOD, upload, entity_id, self.hr, self.db))
        self.on(SWITCH)
        PR.apply_due_employers(self.db)   # the worker is Rental 579's now; Yuan Bo's file still has him for November
        self.assertEqual(run("pnr;lst\n777;11\n", self.yb.id)["matched"], 1)
        self.assertEqual(run("pnr;lst\n777;22\n", self.r579.id)["matched"], 1)
        slips = self.slips()
        self.assertEqual(json.loads(slips[self.yb.id].statutory)["lst"], 11.0)
        self.assertEqual(json.loads(slips[self.r579.id].statutory)["lst"], 22.0)

    def test_a_draft_of_a_company_without_days_is_removed_and_a_legacy_database_is_tolerated(self):
        F.generate_payslips(PERIOD, self.hr, self.db)
        cdw = LegalEntity(code="CDW", name="CDW Projekt GmbH", status="active")
        self.db.add(cdw)
        self.db.commit()
        self.db.add(Payslip(slip_no="LA-STALE", period=PERIOD, employee_id=self.worker.id, emp_no="W1", emp_name="Wang Wei",
                            entity_id=cdw.id, status="draft"))
        self.db.commit()
        out = F.generate_payslips(PERIOD, self.hr, self.db)
        self.assertEqual(out["removed_drafts"], 1)
        self.assertEqual(set(self.slips()), {self.yb.id, self.r579.id})
        # an older SQLite database still allows one payslip per employee and month: no crash, a clear note
        for s in self.slips().values():
            self.db.delete(s)
        self.db.commit()
        with mock.patch.object(P, "legacy_payslip_unique", return_value=True):
            out = F.generate_payslips(PERIOD, self.hr, self.db)
        self.assertEqual(list(self.slips()), [self.yb.id])
        self.assertTrue(any("PostgreSQL" in n and "Rental 579" in n for n in out["notes"]))

    def test_intercompany_statement_attributes_the_leasing_hours_by_work_date(self):
        cust = Customer(name="Kunde GmbH", country="DE", is_active=True)
        self.db.add(cust)
        self.db.commit()
        cc = CustomerContract(contract_no="C-YB-1", entity_id=self.yb.id, customer_id=cust.id, title="Container",
                              delivery_model="werkvertrag", effective_from=date(2026, 1, 1), status="active")
        self.db.add(cc)
        self.db.commit()
        pkg = WorkPackage(package_no="P1", customer_contract_id=cc.id, customer_id=cust.id, warehouse_code="W1", name="Entladung",
                          delivery_model="werkvertrag", effective_from=date(2026, 1, 1), status="active")
        self.db.add(pkg)
        self.db.commit()
        self.db.add(WorkAssignment(employee_id=self.worker.id, work_package_id=pkg.id, warehouse_code="W1",
                                   effective_from=date(2026, 1, 15), status="active"))
        for t in self.db.scalars(select(Timesheet).where(Timesheet.employee_id == self.worker.id)).all():
            t.work_package_id = pkg.id
        self.db.commit()
        self.on(SWITCH)
        PR.apply_due_employers(self.db)   # today's employer is Rental 579 — the Yuan Bo days are still Yuan Bo's own work
        st = G.statement(self.db, PERIOD)
        self.assertEqual(len(st["pairs"]), 1)
        pair = st["pairs"][0]
        self.assertEqual((pair["lender"]["code"], pair["borrower"]["code"], pair["hours"]), ("RENTAL579", "YUANBO", 16.0))
        self.assertEqual(pair["wage"], 200.0)   # only the Rental 579 days (120 + 80)
        line = pair["lines"][0]
        # the leasing to Yuan Bo starts with the Rental 579 contract: the months as Yuan Bo's own employee are no leasing
        self.assertEqual((line["since"], line["months"], line["equal_pay_due"]), (SWITCH, 0, False))


class SalariedSplitTests(EmployerFixture):
    """A fixed salary in a month with two employers: each company pays its share of the month's Soll, and each employment
    relationship posts its own Zeitkonto month (§ 2 Abs. 2 MiLoG)."""

    def setUp(self):
        super().setUp()
        self.worker.pay_type, self.worker.monthly_salary = "salary", 3000.0
        self.db.commit()
        self.switch_employer()
        self.ts(self.worker, date(2026, 11, 2), hours=10.0)
        self.ts(self.worker, date(2026, 11, 3), hours=10.0)
        self.ts(self.worker, date(2026, 11, 16))
        self.ts(self.worker, date(2026, 11, 17))

    def test_salary_split_by_soll_and_zeitkonto_per_relationship(self):
        out = F.generate_payslips(PERIOD, self.hr, self.db)
        self.assertEqual(out["employer_changes"], 1)
        slips = self.slips()
        # November 2026: 21 working days, 10 of them (02.–13.11.) with Yuan Bo, 11 (16.–30.11.) with Rental 579
        self.assertEqual(self.earnings(slips[self.yb.id]), [("Festgehalt (anteilig 80.0/168.0 Soll-Std.)", 1428.57)])
        self.assertEqual(self.earnings(slips[self.r579.id]), [("Festgehalt (anteilig 88.0/168.0 Soll-Std.)", 1571.43)])
        self.assertEqual((slips[self.yb.id].total_hours, slips[self.r579.id].total_hours), (20.0, 16.0))
        warnings = P.zeitkonto_checks(self.db, self.worker, PERIOD)
        self.assertTrue(any("换了雇主公司（Yuan Bo → Rental 579）" in w and "§ 2 Abs. 2 Satz 2 MiLoG" in w for w in warnings))
        F.close_payroll(PERIOD, self.hr, self.db)
        rows = sorted((e.reason, e.hours_delta) for e in self.db.scalars(select(TimeAccountEntry).where(
            TimeAccountEntry.employee_id == self.worker.id, TimeAccountEntry.entry_type == "monthly")).all())
        self.assertEqual(rows, [("Rental 579: Monat 11/2026: Ist 16.00 + Abwesenheit 0.00 − Soll 88.00", -72.0),
                                ("Yuan Bo: Monat 11/2026: Ist 20.00 + Abwesenheit 0.00 − Soll 80.00", -60.0)])

    def test_employers_helper_lists_the_relationships_of_the_month(self):
        self.assertEqual(P.employers_in_month(self.db, self.worker, PERIOD), [self.yb.id, self.r579.id])
        self.assertEqual(P.employers_in_month(self.db, self.worker, "2026-10"), [self.yb.id])
        res = Employers(self.db, [self.worker.id])
        self.assertEqual((res(self.worker.id, date(2026, 11, 15)), res(self.worker.id, SWITCH)), (self.yb.id, self.r579.id))


if __name__ == "__main__":
    unittest.main()
