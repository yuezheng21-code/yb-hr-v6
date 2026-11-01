"""学徒 / Ausbildung: BBiG / JArbSchG checks on the training contract, no MiLoG for apprentices (§ 22 Abs. 3 MiLoG),
no AÜG placement, and the computed checklist (IHK registration red after 14 days)."""
import json
import unittest
from datetime import date
from types import SimpleNamespace
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.audit_log import AuditLog
from backend.models.domain import WorkPackage
from backend.models.employee import Employee
from backend.models.finance import Payslip
from backend.models.group import LegalEntity
from backend.models.hr_management import MinimumWageRule
from backend.models.personnel import EmployeeContract
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.routers import ausbildung as R
from backend.routers import finance as F
from backend.routers import personnel as PR
from backend.routers import staffing as ST
from backend.services import ausbildung as A
from backend.services import payroll_cycle as P
from backend.services.labor_law import is_apprentice, minimum_wage_floor

TODAY = date(2026, 11, 2)


class AusbildungTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.admin = User(username="adm", password_hash="x", display_name="Admin", role="admin")
        self.hr = User(username="hr", password_hash="x", display_name="HR", role="hr")
        self.fin = User(username="fin", password_hash="x", display_name="Fin", role="fin")
        self.trainer = User(username="ausbilder", password_hash="x", display_name="Frau Meister", role="team_leader")
        self.cdw = LegalEntity(code="CDW", name="CDW Projekt GmbH", roles='["dienstvertrag", "ausbildung"]', ihk_training_registered=True)
        self.db.add_all([self.admin, self.hr, self.fin, self.trainer, self.cdw,
                         Warehouse(code="W1", name="Lager 1"),
                         MinimumWageRule(scope="DE_GENERAL", hourly_rate=13.90, effective_from=date(2026, 1, 1))])
        self.db.commit()
        self.azubi = Employee(emp_no="A1", name="Azubi", birth_date=date(2004, 5, 1), status="active", source_type="own",
                              hourly_rate=13.90, entity_id=self.cdw.id)
        self.minor = Employee(emp_no="A2", name="Jung", birth_date=date(2010, 3, 1), status="active", source_type="own",
                              entity_id=self.cdw.id)
        self.worker = Employee(emp_no="W1", name="Worker", status="active", source_type="own", hourly_rate=12.0)
        self.db.add_all([self.azubi, self.minor, self.worker])
        self.db.commit()
        for target in ("backend.services.access.business_date", "backend.routers.ausbildung.business_date"):
            mock.patch(target, return_value=TODAY).start()

    def tearDown(self):
        mock.patch.stopall()
        self.db.close()
        self.engine.dispose()

    def body(self, **kw):
        data = dict(contract_type="ausbildung", start_date=date(2026, 8, 1), end_date=date(2029, 7, 31), weekly_hours=40,
                    workdays_per_week=5, training_occupation="Fachkraft für Lagerlogistik", training_months=36,
                    allowance_by_year=[724, 854, 977], school_days_per_week=1.5, trainer_username="ausbilder",
                    trainer_aevo=True, signed_date=date(2026, 7, 1), status="active")
        data.update(kw)
        return PR.ContractIn(**data)

    def create(self, emp, **kw):
        return PR.create_contract(emp.id, self.body(**kw), self.admin, self.db)

    # ── contract checks ────────────────────────────────────────────────
    def test_allowance_below_the_statutory_minimum_is_rejected(self):
        with self.assertRaises(HTTPException) as cm:
            self.create(self.azubi, allowance_by_year=[700, 854, 977])
        self.assertEqual(cm.exception.status_code, 422)
        self.assertIn("§ 17 Abs. 2 BBiG", cm.exception.detail)
        with self.assertRaises(HTTPException) as cm:   # 2nd year below 854 €
            self.create(self.azubi, allowance_by_year=[724, 800, 977])
        self.assertIn("第 2 培训年", cm.exception.detail)
        with self.assertRaises(HTTPException) as cm:   # must rise every year (§ 17 Abs. 1 BBiG)
            self.create(self.azubi, allowance_by_year=[1100, 1100, 1100])
        self.assertIn("§ 17 Abs. 1", cm.exception.detail)
        with self.assertRaises(HTTPException):          # one amount per training year
            self.create(self.azubi, allowance_by_year=[724, 854])
        self.assertIsNone(self.db.scalar(select(EmployeeContract)))

    def test_valid_contract_is_stored_and_paid_as_a_monthly_allowance(self):
        r = self.create(self.azubi)
        c = self.db.get(EmployeeContract, r["id"])
        self.assertEqual((c.contract_type, c.training_months, c.entry_year, json.loads(c.allowance_by_year)),
                         ("ausbildung", 36, 2026, [724, 854, 977]))
        self.assertEqual(c.probation_end, date(2026, 11, 30))       # default: 4 months
        self.assertEqual(c.monthly_allowance, 724)                  # 1st training year on 02.11.2026
        self.assertEqual((self.azubi.pay_type, self.azubi.monthly_salary), ("salary", 724))
        self.assertEqual(c.hourly_rate, round(724 * 3 / 13 / 40, 2))  # cost equivalent only
        self.assertEqual(r["warnings"], [])
        self.assertEqual(r["template_values"]["verguetung_2"], "854,00 EUR")
        self.assertEqual(r["template_values"]["verguetung_4"], "entfällt")
        self.assertEqual(r["template_values"]["ausbilder"], "Frau Meister")
        self.assertTrue(is_apprentice(self.db, self.azubi.id, TODAY))
        self.assertFalse(is_apprentice(self.db, self.azubi.id, date(2029, 8, 1)))
        # a missing year in the MAV table is a warning, not a block
        self.cdw.ihk_training_registered = False
        self.db.commit()
        r2 = self.create(self.worker, entry_year=2023, start_date=date(2026, 8, 1))
        self.assertTrue(any("2023" in w for w in r2["warnings"]))
        self.assertTrue(any("出生日期" in w for w in r2["warnings"]))
        # an amendment below the minimum is refused as well
        with self.assertRaises(HTTPException) as cm:
            PR.amend_contract(r["id"], PR.AmendIn(effective_date=TODAY, change_summary="Vergütung", allowance_by_year=[724, 800, 977]),
                              self.admin, self.db)
        self.assertEqual(cm.exception.status_code, 422)

    def test_end_date_trainer_and_entity(self):
        with self.assertRaises(HTTPException) as cm:
            self.create(self.azubi, end_date=date(2028, 7, 31))
        self.assertIn("§ 21", cm.exception.detail)
        with self.assertRaises(HTTPException):
            self.create(self.azubi, end_date=None)
        self.trainer.is_active = False
        self.db.commit()
        with self.assertRaises(HTTPException) as cm:
            self.create(self.azubi)
        self.assertIn("带教人", cm.exception.detail)

    def test_probation_of_five_months_is_rejected(self):
        with self.assertRaises(HTTPException) as cm:
            self.create(self.azubi, probation_end=date(2026, 12, 31))
        self.assertEqual(cm.exception.status_code, 422)
        self.assertIn("§ 20 BBiG", cm.exception.detail)
        self.create(self.azubi, probation_end=date(2026, 8, 31))  # 1 month is fine

    def test_minor_limits(self):
        with self.assertRaises(HTTPException) as cm:
            self.create(self.minor, weekly_hours=45)
        self.assertEqual(cm.exception.status_code, 422)
        self.assertIn("§ 8 Abs. 1 JArbSchG", cm.exception.detail)
        with self.assertRaises(HTTPException) as cm:
            self.create(self.minor, weekly_hours=40, workdays_per_week=6)
        self.assertIn("§ 15 JArbSchG", cm.exception.detail)
        with self.assertRaises(HTTPException) as cm:     # 15 on 1 January: 30 Werktage = 25 days on a 5-day week
            self.create(self.minor, vacation_days=24)
        self.assertIn("§ 19 Abs. 2 JArbSchG", cm.exception.detail)
        r = self.create(self.minor)
        self.assertEqual(r["vacation_days"], 25)

    # ── MiLoG / payroll ───────────────────────────────────────────────
    def test_milog_top_up_skipped_for_the_apprentice_but_not_for_a_worker(self):
        self.create(self.azubi)
        day = date(2026, 11, 3)
        self.assertEqual(minimum_wage_floor(self.db, day, self.azubi.id), 0.0)
        self.assertEqual(minimum_wage_floor(self.db, day, self.azubi.id, apprentice_exempt=False), 13.90)
        self.assertEqual(minimum_wage_floor(self.db, day, self.worker.id), 13.90)
        row = lambda e, rate: SimpleNamespace(work_date=day, employee_id=e.id, hours=8.0, amount_hourly=8 * rate,  # noqa: E731
                                              amount_piece=0, amount_kpi=0)
        self.assertEqual(F._minimum_wage_top_up(self.db, [row(self.azubi, 4.18)]), 0.0)
        self.assertEqual(F._minimum_wage_top_up(self.db, [row(self.worker, 12.0)]), 15.2)
        # the November payroll: allowance for the apprentice, MiLoG difference only for the worker
        mock.patch.object(P, "_base_filter", lambda: (Timesheet.approval_status == "booked", Timesheet.source_type == "own")).start()
        mock.patch.object(F, "_unverified_payroll_count", lambda *a: 0).start()
        for n, d in enumerate(range(2, 28), 1):
            work_day = date(2026, 11, d)
            if work_day.weekday() >= 5:
                continue
            for e, rate in ((self.azubi, 4.18), (self.worker, 12.0)):
                self.db.add(Timesheet(ts_no=f"T{e.id}-{n}", employee_id=e.id, emp_no=e.emp_no, emp_name=e.name, work_date=work_day,
                                      warehouse_code="W1", start_time="08:00", end_time="16:30", break_minutes=30, hours=8.0,
                                      base_rate=rate, settlement_type="hourly", approval_status="booked", source_type="own",
                                      amount_hourly=8 * rate, amount_total=8 * rate))
        self.db.commit()
        F.generate_payslips("2026-11", self.fin, self.db)
        slip = lambda e: json.loads(self.db.scalar(select(Payslip).where(Payslip.employee_id == e.id)).earnings)  # noqa: E731
        azubi = slip(self.azubi)
        self.assertEqual([(x["label"], x["amount"]) for x in azubi], [("Ausbildungsvergütung", 724.0)])
        self.assertTrue(any(x["label"].startswith("Mindestlohn-Differenz") for x in slip(self.worker)))
        salary, target = P.salary_for_month(self.db, self.azubi, "2027-08")  # 2nd training year from 01.08.2027
        self.assertEqual((salary, target["apprentice"]), (854.0, True))

    # ── AÜG ───────────────────────────────────────────────────────────
    def test_apprentice_cannot_be_placed_on_an_aueg_package(self):
        self.create(self.azubi)
        self.db.add_all([
            WorkPackage(package_no="P-AUEG", customer_contract_id=1, customer_id=1, warehouse_code="W1", name="AÜ",
                        delivery_model="aueg", effective_from=date(2026, 1, 1), status="active"),
            WorkPackage(package_no="P-WV", customer_contract_id=2, customer_id=1, warehouse_code="W1", name="Werkvertrag",
                        delivery_model="werkvertrag", effective_from=date(2026, 1, 1), status="active"),
        ])
        self.db.commit()
        aueg, wv = (self.db.scalar(select(WorkPackage.id).where(WorkPackage.package_no == n)) for n in ("P-AUEG", "P-WV"))
        body = lambda emp, pkg: ST.AssignmentIn(employee_id=emp.id, work_package_id=pkg, effective_from=date(2026, 11, 9), status="planned")  # noqa: E731
        with self.assertRaises(HTTPException) as cm:
            ST.create_assignment(body(self.azubi, aueg), self.admin, self.db)
        self.assertEqual(cm.exception.status_code, 422)
        self.assertIn("§ 14 BBiG", cm.exception.detail)
        r = ST.create_assignment(body(self.azubi, wv), self.admin, self.db)
        self.assertTrue(any("§ 14 Abs. 3 BBiG" in w for w in r["warnings"]))
        self.assertEqual(ST.create_assignment(body(self.worker, aueg), self.admin, self.db)["warnings"], [])

    # ── checklist and page ────────────────────────────────────────────
    def test_checklist_ihk_red_after_14_days_and_quick_actions(self):
        r = self.create(self.azubi, signed_date=date(2026, 8, 1))
        c, emp = self.db.get(EmployeeContract, r["id"]), self.azubi
        state = lambda items, key: next(i for i in items if i["key"] == key)["state"]  # noqa: E731
        self.assertEqual(state(A.checklist(self.db, c, emp, date(2026, 8, 10)), "ihk"), "warn")
        self.assertEqual(state(A.checklist(self.db, c, emp, date(2026, 8, 16)), "ihk"), "bad")
        items = A.checklist(self.db, c, emp, TODAY)
        self.assertEqual(state(items, "plan"), "bad")
        self.assertEqual(state(items, "report"), "bad")          # Aug–Oct never checked
        self.assertEqual(state(items, "aevo"), "ok")
        # read-only for finance
        page = R.overview(self.fin, self.db)
        self.assertFalse(page["can_write"])
        self.assertEqual([a["name"] for a in page["apprentices"]], ["Azubi"])
        with self.assertRaises(HTTPException):
            R.update_checklist(c.id, R.ChecklistIn(ihk_registered_at=date(2026, 8, 3)), self.fin, self.db)
        R.update_checklist(c.id, R.ChecklistIn(ihk_registered_at=date(2026, 8, 3)), self.hr, self.db)
        for month in ("2026-08", "2026-09", "2026-10"):
            R.report_check(c.id, R.ReportCheckIn(month=month), self.hr, self.db)
        row = R.overview(self.hr, self.db)["apprentices"][0]
        self.assertEqual(state(row["checklist"], "ihk"), "ok")
        self.assertEqual(state(row["checklist"], "report"), "ok")
        self.assertTrue(self.db.scalar(select(AuditLog).where(AuditLog.action == "ausbildung_update")))
        with self.assertRaises(HTTPException):
            R.report_check(c.id, R.ReportCheckIn(month="2027-01"), self.hr, self.db)   # future month
        with self.assertRaises(HTTPException):
            R.update_checklist(c.id, R.ChecklistIn(trainer_username="nobody"), self.hr, self.db)

    def test_minor_checklist_and_mav_table(self):
        r = self.create(self.minor, health_exam_initial_at=date(2026, 7, 1))
        c = self.db.get(EmployeeContract, r["id"])
        items = {i["key"]: i["state"] for i in A.checklist(self.db, c, self.minor, TODAY)}
        self.assertEqual(items["exam1"], "ok")
        self.assertEqual(items["youth_time"], "ok")
        self.assertEqual(A.validate_mav_table({"2028": [800]}), {"2028": [800, 944, 1080, 1120]})
        for bad in ({}, {"2028": [800, 900]}, {"x": [1]}, {"2028": [900, 800, 1000, 1100]}):
            with self.assertRaises(ValueError):
                A.validate_mav_table(bad)
        with self.assertRaises(HTTPException):
            R.put_mav({"2028": [800]}, self.hr, self.db)


if __name__ == "__main__":
    unittest.main()
