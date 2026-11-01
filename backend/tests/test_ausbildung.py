"""学徒 / Ausbildung: BBiG / JArbSchG checks on the training contract, no MiLoG for apprentices (§ 22 Abs. 3 MiLoG),
no AÜG placement, and the computed checklist (IHK registration red after 14 days)."""
import inspect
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
from backend.models.hr_management import MinimumWageRule, TimeAccountEntry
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
from backend.services import terminations as T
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
        self.clock = [mock.patch(target, return_value=TODAY).start() for target in (
            "backend.services.access.business_date", "backend.routers.ausbildung.business_date",
            "backend.routers.personnel.business_date")]
        self.n = 0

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

    def on(self, day):
        for m in self.clock:
            m.return_value = day

    def payroll(self):
        # tripartite verification is covered elsewhere; here every booked own row counts
        mock.patch.object(P, "_base_filter", lambda: (Timesheet.approval_status == "booked", Timesheet.source_type == "own")).start()
        mock.patch.object(F, "_unverified_payroll_count", lambda *a: 0).start()

    def ts(self, emp, day, hours=8.0, rate=14.0):
        self.n += 1
        self.db.add(Timesheet(ts_no=f"X{self.n}", employee_id=emp.id, emp_no=emp.emp_no, emp_name=emp.name, work_date=day,
                              warehouse_code="W1", start_time="08:00", end_time="16:30", break_minutes=30, hours=hours,
                              base_rate=rate, settlement_type="hourly", approval_status="booked", source_type="own",
                              amount_hourly=round(hours * rate, 2), amount_total=round(hours * rate, 2)))
        self.db.commit()

    def earnings(self, emp, period):
        s = self.db.scalar(select(Payslip).where(Payslip.employee_id == emp.id, Payslip.period == period))
        return [(x["label"], x["amount"]) for x in json.loads(s.earnings)] if s else None

    def aushilfe(self, emp, rate=14.0):
        return PR.create_contract(emp.id, PR.ContractIn(contract_type="aushilfe", start_date=date(2026, 1, 1), weekly_hours=10,
                                                        hourly_rate=rate, status="active"), self.admin, self.db)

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
        r2 = self.create(self.worker, start_date=date(2028, 8, 1), end_date=date(2031, 7, 31))
        self.assertTrue(any("最低津贴表里还没有 2028" in w for w in r2["warnings"]))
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


    # ── r7: pay switch on the start date (§ 17 Abs. 1, § 18 Abs. 1 BBiG) ──
    def test_future_training_contract_keeps_the_current_pay_until_the_start_then_the_job_switches(self):
        self.payroll()
        self.aushilfe(self.worker)
        r = self.create(self.worker, start_date=date(2027, 8, 1), end_date=date(2030, 7, 31), allowance_by_year=[764, 902, 1031])
        c = self.db.get(EmployeeContract, r["id"])
        self.assertEqual((self.worker.pay_type or "hourly", self.worker.monthly_salary, self.worker.hourly_rate), ("hourly", None, 14.0))
        self.assertTrue(c.pay_switch_pending)
        self.assertTrue(any("01.08.2027" in w and "§ 18 Abs. 1" in w for w in r["warnings"]))
        self.assertEqual(next(i for i in A.checklist(self.db, c, self.worker, TODAY) if i["key"] == "pay")["state"], "todo")
        with self.assertRaises(HTTPException):                       # no manual 「同步津贴」 before the start either
            R.sync_allowance(c.id, self.hr, self.db)
        for d in (3, 4, 5, 6):   # 32 h in November 2026, still as an Aushilfe at 14 €/h
            self.ts(self.worker, date(2026, 11, d))
        F.generate_payslips("2026-11", self.fin, self.db)
        self.assertEqual(self.earnings(self.worker, "2026-11"), [("Grundlohn W1", 448.0)])
        self.assertEqual(PR.apply_due_contract_pay(self.db), 0)             # not yet due
        self.on(date(2027, 8, 1))
        self.assertEqual(PR.apply_due_contract_pay(self.db), 1)
        self.assertEqual((self.worker.pay_type, self.worker.monthly_salary, c.pay_switch_pending), ("salary", 764, False))
        self.assertEqual(PR.apply_due_contract_pay(self.db), 0)             # idempotent
        self.assertIn("apply_due_contract_pay", inspect.getsource(T._run_due_jobs))  # registered in the HR job loop

    def test_future_uebernahme_keeps_the_allowance_until_the_training_ends(self):
        self.payroll()
        self.create(self.azubi)  # 01.08.2026 – 31.07.2029: 724 / 854 / 977
        self.on(date(2029, 7, 10))
        r = PR.create_contract(self.azubi.id, PR.ContractIn(contract_type="unbefristet", start_date=date(2029, 8, 1), hourly_rate=15.0,
                                                            status="active"), self.admin, self.db)
        self.assertEqual(self.azubi.pay_type, "salary")
        self.assertTrue(self.db.get(EmployeeContract, r["id"]).pay_switch_pending)
        self.assertTrue(any("01.08.2029" in w for w in r["warnings"]))
        for d in (2, 3):
            self.ts(self.azubi, date(2029, 7, d), rate=5.64)
        F.generate_payslips("2029-07", self.fin, self.db)
        self.assertEqual(self.earnings(self.azubi, "2029-07"), [("Ausbildungsvergütung", 977.0)])
        self.on(date(2029, 8, 1))
        self.assertEqual(PR.apply_due_contract_pay(self.db), 1)
        self.assertEqual((self.azubi.pay_type, self.azubi.monthly_salary, self.azubi.hourly_rate), ("hourly", None, 15.0))
        # the July training days confirmed late never become Grundlohn under the new hourly pay
        F.generate_payslips("2029-08", self.fin, self.db)
        self.assertFalse(any("Grundlohn" in label for label, _ in self.earnings(self.azubi, "2029-08")))

    # ── r7: training starts / ends mid-month (§ 18 Abs. 1 Satz 2 BBiG, per-day MiLoG) ──
    def test_month_in_which_training_starts_pays_the_hourly_days_and_the_allowance_by_calendar_day(self):
        self.payroll()
        self.aushilfe(self.worker)
        self.create(self.worker, start_date=date(2026, 9, 15), end_date=date(2029, 9, 14))
        for d in (1, 2, 3, 4, 7, 8, 9, 10, 11, 14):  # 80 h as an Aushilfe before the training
            self.ts(self.worker, date(2026, 9, d))
        for d in (15, 16, 17):
            self.ts(self.worker, date(2026, 9, d), rate=4.41)
        F.generate_payslips("2026-09", self.fin, self.db)
        self.assertEqual(self.earnings(self.worker, "2026-09"),
                         [("Ausbildungsvergütung (anteilig 16/30 Tage, § 18 BBiG)", 386.13), ("Grundlohn W1", 1120.0)])
        F.close_payroll("2026-09", self.fin, self.db)
        F.generate_payslips("2026-10", self.fin, self.db)
        self.assertEqual(self.earnings(self.worker, "2026-10"), [("Ausbildungsvergütung", 724.0)])
        # start on 15.08: 724 / 30 × 17 days, no Soll proration on top
        self.create(self.azubi, start_date=date(2026, 8, 15), end_date=date(2029, 8, 14))
        self.assertEqual(A.allowance_for_month(self.db, self.azubi.id, "2026-08"), 410.27)
        self.assertEqual(P.salary_for_month(self.db, self.azubi, "2026-08")[0], 410.27)

    def test_month_in_which_training_ends_pays_the_allowance_share_and_the_salaried_uebernahme(self):
        self.payroll()
        e = Employee(emp_no="U1", name="Übernahme", status="active", source_type="own", pay_type="salary", monthly_salary=3000,
                     join_date=date(2026, 6, 21), hourly_rate=17.31)
        self.db.add(e)
        self.db.commit()
        self.db.add_all([
            EmployeeContract(employee_id=e.id, contract_no="AV-T", contract_type="ausbildung", start_date=date(2026, 6, 21),
                             end_date=date(2029, 6, 20), training_months=36, allowance_by_year="[724, 854, 977]", weekly_hours=40,
                             workdays_per_week=5, status="ended"),
            EmployeeContract(employee_id=e.id, contract_no="AV-U", contract_type="unbefristet", start_date=date(2029, 6, 21),
                             weekly_hours=40, workdays_per_week=5, hourly_rate=17.31, status="active")])
        self.db.commit()
        for d in (1, 4, 5, 6, 7, 8, 11, 12, 13, 14, 15, 18, 19, 20):   # 112 h of training
            self.ts(e, date(2029, 6, d), rate=5.64)
        for d in (21, 22, 25, 26, 27, 28, 29):                         # 56 h under the Übernahme
            self.ts(e, date(2029, 6, d), rate=17.31)
        F.generate_payslips("2029-06", self.fin, self.db)
        self.assertEqual(self.earnings(e, "2029-06"), [("Ausbildungsvergütung (anteilig 20/30 Tage, § 18 BBiG)", 651.33),
                                                       ("Festgehalt (anteilig 56.0/168.0 Soll-Std.)", 1000.0)])
        # MiLoG per working day: training hours have no floor, the 56 h are covered by the salary share
        salary, target = P.salary_for_month(self.db, e, "2029-06")
        self.assertEqual(P.salary_minimum_wage_top_up(self.db, e, "2029-06", salary, target)[0], 0.0)
        e.monthly_salary = 1500   # 500 € for the 56 h → 56 × 13.90 = 778.40 owed: 278.40 difference
        salary, target = P.salary_for_month(self.db, e, "2029-06")
        self.assertEqual(P.salary_minimum_wage_top_up(self.db, e, "2029-06", salary, target)[0], 278.4)

    # ── r7: Berufsschule is training time (§ 15 BBiG) ──
    def test_berufsschule_days_do_not_become_minus_hours(self):
        self.payroll()
        self.create(self.azubi, school_days_per_week=2)
        for d in (2, 3, 4, 9, 10, 11, 16, 17, 18, 23, 24, 25, 30):   # Mon–Wed in the company, Thu / Fri at school
            self.ts(self.azubi, date(2026, 11, d), rate=4.18)
        t = P.target_hours(self.db, self.azubi, "2026-11")
        self.assertEqual((t["soll"], t["credit"]), (168.0, 67.2))   # 168 × 2 / 5
        F.generate_payslips("2026-11", self.fin, self.db)
        F.close_payroll("2026-11", self.fin, self.db)
        entry = self.db.scalar(select(TimeAccountEntry).where(TimeAccountEntry.employee_id == self.azubi.id))
        self.assertEqual(entry.hours_delta, 3.2)                    # 104 + 67.2 − 168, not −64
        self.assertFalse(any("低于下限" in w for w in P.zeitkonto_checks(self.db, self.azubi, "2026-11")))

    # ── r7: entry year = year training began (§ 17 Abs. 2 BBiG) ──
    def test_entry_year_must_be_the_start_year_without_credited_months(self):
        future = dict(start_date=date(2027, 8, 1), end_date=date(2030, 7, 31))
        with self.assertRaises(HTTPException) as cm:
            A.check_contract(self.db, self.body(entry_year=2026, **future), self.azubi.id)
        self.assertEqual(cm.exception.status_code, 422)
        self.assertIn("§ 17 Abs. 2 BBiG", cm.exception.detail)
        self.assertIn("已完成", cm.exception.detail)
        with self.assertRaises(HTTPException) as cm:                 # entry 2027: 724 is below the 2027 row
            A.check_contract(self.db, self.body(**future), self.azubi.id)
        self.assertIn("764,00", cm.exception.detail)
        _, values = A.check_contract(self.db, self.body(allowance_by_year=[764, 902, 1031], **future), self.azubi.id)
        self.assertEqual(values["entry_year"], 2027)

    # ── r7: credited months (employer change, §§ 7, 8 BBiG) ──
    def test_credited_months_shift_the_training_year_the_minimum_and_the_step_ups(self):
        kw = dict(start_date=date(2026, 8, 1), end_date=date(2028, 7, 31), training_months=24, credited_months=12)
        with self.assertRaises(HTTPException) as cm:                 # years 2–3 of a 2025 start: 805 / 921
            self.create(self.azubi, allowance_by_year=[682, 805], **kw)
        self.assertIn("第 2 培训年", cm.exception.detail)
        self.assertIn("805,00", cm.exception.detail)
        r = self.create(self.azubi, allowance_by_year=[805, 921], **kw)
        c = self.db.get(EmployeeContract, r["id"])
        self.assertEqual((c.entry_year, c.credited_months, c.monthly_allowance), (2025, 12, 805))
        self.assertEqual((A.training_year(c, date(2026, 8, 1)), A.allowance_on(c, TODAY), A.allowance_on(c, date(2027, 8, 1))),
                         (2, 805, 921))
        self.assertEqual(A.next_step(c, TODAY), (date(2027, 8, 1), 3, 921))
        self.assertNotIn("mav", {i["key"] for i in A.checklist(self.db, c, self.azubi, TODAY)})
        self.assertEqual(r["template_values"]["verguetung_1"], "angerechnet")
        self.assertEqual(r["template_values"]["verguetung_2"], "805,00 EUR")
        # employer change mid-year: the step-up falls on the original anniversary (§ 17 Abs. 1 Satz 2 BBiG)
        mid = SimpleNamespace(start_date=date(2026, 2, 1), training_months=30, credited_months=6,
                              allowance_by_year="[682, 805, 921]", monthly_allowance=None)
        self.assertEqual((A.allowance_on(mid, date(2026, 7, 31)), A.allowance_on(mid, date(2026, 8, 1))), (682, 805))

    # ── r7: part-time (§ 7a, § 17 Abs. 5 BBiG) and a binding tariff (§ 17 Abs. 3 BBiG) ──
    def test_part_time_training_and_a_binding_tariff_may_go_below_the_full_time_minimum(self):
        self.create(self.azubi, weekly_hours=30, allowance_by_year=[543, 641, 733])   # 75 % of 724 / 854 / 977
        with self.assertRaises(HTTPException) as cm:
            self.create(self.azubi, weekly_hours=30, allowance_by_year=[540, 641, 733])
        self.assertIn("§ 17 Abs. 5 BBiG", cm.exception.detail)
        with self.assertRaises(HTTPException) as cm:                 # at most 50 % less training time
            self.create(self.azubi, weekly_hours=15, allowance_by_year=[543, 641, 733])
        self.assertIn("§ 7a Abs. 1", cm.exception.detail)
        # 1.5 × 36 = 54 months, five amounts (§ 7a Abs. 2 BBiG)
        long = dict(training_months=54, end_date=date(2031, 1, 31), allowance_by_year=[543, 641, 733, 761, 800])
        r = self.create(self.azubi, weekly_hours=30, **long)
        self.assertEqual(json.loads(self.db.get(EmployeeContract, r["id"]).allowance_by_year), [543, 641, 733, 761, 800])
        with self.assertRaises(HTTPException) as cm:                 # full time stays at 48 months
            self.create(self.azubi, weekly_hours=40, **long)
        self.assertIn("48", cm.exception.detail)
        with self.assertRaises(HTTPException) as cm:                 # tariff without its name
            self.create(self.azubi, tarif_bound=True, allowance_by_year=[700, 800, 900])
        self.assertIn("集体合同", cm.exception.detail)
        r = self.create(self.azubi, tarif_bound=True, tariff_name="TV Ausbildung Logistik NRW", allowance_by_year=[700, 800, 900])
        self.assertTrue(any("§ 17 Abs. 3 BBiG" in w for w in r["warnings"]))
        c = self.db.get(EmployeeContract, r["id"])
        self.assertEqual((c.tarif_bound, c.tariff_name), (True, "TV Ausbildung Logistik NRW"))
        self.assertNotIn("mav", {i["key"] for i in A.checklist(self.db, c, self.azubi, TODAY)})

if __name__ == "__main__":
    unittest.main()
