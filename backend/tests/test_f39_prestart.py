"""F-39 (owner, 2026-11-18): before a worker's first shift, 人事专员 or 驻仓经理 make sure the onboarding papers, trainings
and PPE are done in the system. The first clock-in of an own site worker is refused until then (HR and the site leads
are told); people who already worked, office / region staff and supplier staff are not stopped; a site manager does
trainings, PPE and the site tasks for the people of their sites; the 岗前准备 list shows what is open.

F-50 (owner, 2026-12-27: 「即时申报或证件告知没登记时，拦住新人第一次打卡」): the two statutory steps stop the first clock-in of
every own newcomer, office staff too, with a switch of their own; hours worked all the same still go in as a correction."""
import unittest
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base
from backend.models.clock import ClockEvent
from backend.models.employee import Employee
from backend.models.hr_management import EmployeeOnboardingTask, EmployeePPEIssue, EmployeeTrainingRecord
from backend.models.message import SystemMessage
from backend.models.personnel import EmployeeContract
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.routers import clock as C
from backend.routers import hr_management as H
from backend.services import prestart
from backend.services.hr_management import ensure_onboarding_tasks

PRESTART_GATE = True          # conftest: this module checks the gate
STATUTORY = ["法定手续没登记：入职即时申报（Sofortmeldung）", "法定手续没登记：书面告知要随身带证件"]
DAY = date(2026, 11, 18)
NOW = datetime(2026, 11, 18, 6, 55)


class PrestartTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine, autoflush=False)()
        mk = lambda name, role, **kw: User(username=name, password_hash="x", display_name=name.title(), role=role,
                                           is_active=True, account_category="employee", **kw)
        self.hr, self.lead, self.other_lead = mk("hrone", "hr"), mk("lead1", "warehouse_manager", bound_warehouse="WH1"), \
            mk("lead2", "warehouse_manager", bound_warehouse="WH2")
        self.anna_user = mk("anna", "worker")
        self.db.add_all([self.hr, self.lead, self.other_lead, self.anna_user,
                         Warehouse(code="WH1", name="One", status="active"), Warehouse(code="WH2", name="Two", status="active")])
        self.db.flush()
        self.anna = Employee(emp_no="YB-1", name="Anna", source_type="own", status="active", user_id=self.anna_user.id,
                             primary_warehouse="WH1", join_date=DAY)
        self.db.add(self.anna)
        self.db.flush()
        with mock.patch("backend.services.hr_management.business_date", return_value=DAY):
            ensure_onboarding_tasks(self.db, self.anna, "HR")
        self.db.commit()
        self.wh1 = self.db.scalar(select(Warehouse).where(Warehouse.code == "WH1"))
        self.today = mock.patch("backend.services.access.business_date", return_value=DAY)
        self.today.start()

    def tearDown(self):
        self.today.stop()
        self.db.close()
        self.engine.dispose()

    def punch_in(self, employee):
        return C._punch(self.db, employee, "in", self.wh1, [], NOW, latitude=None, longitude=None, accuracy_m=None,
                        distance_m=None, method="gps")

    def complete(self, employee):
        self.db.add(EmployeeContract(employee_id=employee.id, contract_no="C-1", start_date=DAY, signed_date=DAY, status="active"))
        for task in self.db.scalars(select(EmployeeOnboardingTask).where(EmployeeOnboardingTask.employee_id == employee.id)):
            task.status = "not_applicable" if task.task_code == "work_authorization" else "completed"
            task.notes = "EU-Bürgerin, Ausweis geprüft"
        for category in ("safety", "site_sop", "clocking"):
            self.db.add(EmployeeTrainingRecord(employee_id=employee.id, title=category, category=category, completed_on=DAY,
                                               result="passed"))
        self.db.add(EmployeePPEIssue(employee_id=employee.id, item_code="S3", item_name="Sicherheitsschuhe", required=True,
                                     status="issued", issued_on=DAY, acknowledged_at=NOW, acknowledged_by="Anna"))
        self.db.commit()

    def test_the_first_clock_in_waits_and_hr_and_the_site_lead_are_told(self):
        with self.assertRaises(HTTPException) as caught:
            self.punch_in(self.anna)
        self.assertEqual((caught.exception.status_code, caught.exception.detail["code"]), (409, "prestart_incomplete"))
        self.assertTrue(any("安全用品" in b for b in caught.exception.detail["blockers"]))
        self.db.rollback()
        sent = self.db.scalars(select(SystemMessage).where(SystemMessage.subject.like("岗前手续未完成%"))).all()
        self.assertEqual({m.recipient_role or m.recipient for m in sent} >= {"hr"}, True)
        self.assertEqual(self.db.scalar(select(ClockEvent.id)), None)
        with self.assertRaises(HTTPException):
            self.punch_in(self.anna)                                       # the same day: no second message
        self.db.rollback()
        self.assertEqual(len(self.db.scalars(select(SystemMessage).where(SystemMessage.subject.like("岗前手续未完成%"))).all()),
                         len(sent))

    def test_when_everything_is_done_the_first_shift_may_start(self):
        self.complete(self.anna)
        self.assertEqual(prestart.first_shift_blockers(self.db, self.anna, DAY), [])

    def test_people_who_already_work_office_and_supplier_staff_are_not_stopped(self):
        self.db.add(ClockEvent(employee_id=self.anna.id, emp_name="Anna", clock_type="in", work_date=date(2026, 11, 1),
                               clock_time="07:00:00", warehouse_code="WH1"))
        self.db.commit()
        self.assertEqual(prestart.first_shift_blockers(self.db, self.anna, DAY), [])
        office = Employee(emp_no="YB-2", name="Olga", source_type="own", status="active", org_tier="office",
                          join_date=DAY - timedelta(days=90))
        supplier = Employee(emp_no="SUP-1", name="Sam", source_type="supplier", status="active", primary_warehouse="WH1")
        self.db.add_all([office, supplier])
        self.db.commit()
        self.assertEqual(prestart.first_shift_blockers(self.db, office, DAY), [])
        self.assertEqual(prestart.first_shift_blockers(self.db, supplier, DAY), [])

    def test_each_gate_can_be_switched_off(self):
        with mock.patch("backend.services.prestart.gate_enabled", return_value=False):
            self.assertEqual(prestart.first_shift_blockers(self.db, self.anna, DAY), STATUTORY)
            with mock.patch("backend.services.prestart.statutory_gate_enabled", return_value=False):
                self.assertEqual(prestart.first_shift_blockers(self.db, self.anna, DAY), [])
        with mock.patch("backend.services.prestart.statutory_gate_enabled", return_value=False):
            left = prestart.first_shift_blockers(self.db, self.anna, DAY)
        self.assertTrue(left)
        self.assertFalse(set(left) & set(STATUTORY))

    # ── F-50: the statutory entry steps ─────────────────────────────────────
    def step(self, employee, code, status="completed", notes=None):
        task = self.db.scalar(select(EmployeeOnboardingTask).where(EmployeeOnboardingTask.employee_id == employee.id,
                                                                   EmployeeOnboardingTask.task_code == code))
        H.update_onboarding_task(task.id, H.OnboardingTaskUpdate(status=status, notes=notes), self.hr, self.db)

    def newcomer(self, no, **kw):
        kw = {"source_type": "own", "status": "active", "join_date": DAY} | kw
        person = Employee(emp_no=no, name=no, **kw)
        self.db.add(person)
        self.db.commit()
        return person

    def test_the_statutory_steps_stop_the_first_shift_until_hr_has_recorded_them(self):
        self.complete(self.anna)
        for code in ("sofortmeldung", "id_notice"):
            self.db.scalar(select(EmployeeOnboardingTask).where(EmployeeOnboardingTask.employee_id == self.anna.id,
                                                                EmployeeOnboardingTask.task_code == code)).status = "pending"
        self.db.commit()
        with self.assertRaises(HTTPException) as caught:
            self.punch_in(self.anna)
        detail = caught.exception.detail
        self.assertEqual((caught.exception.status_code, detail["code"], detail["blockers"]), (409, "prestart_incomplete", STATUTORY))
        self.assertEqual(detail["message"], prestart.STATUTORY_MESSAGE)
        self.db.rollback()
        told = self.db.scalar(select(SystemMessage).where(SystemMessage.recipient_role == "hr"))
        self.assertIn("AUSWEISHINWEIS", told.body)
        self.assertIn("补卡", told.body)
        self.assertNotIn("安全用品", told.body)
        self.assertIsNone(self.db.scalar(select(ClockEvent.id)))

        self.step(self.anna, "sofortmeldung")
        self.assertEqual(prestart.first_shift_blockers(self.db, self.anna, DAY), STATUTORY[1:])
        self.step(self.anna, "id_notice", "not_applicable", "已在 2026-11-01 的劳动合同附件里书面告知")
        self.punch_in(self.anna)
        self.db.commit()
        self.assertEqual(self.db.scalar(select(ClockEvent.employee_id)), self.anna.id)

    def test_every_own_newcomer_and_nobody_else(self):
        blockers = lambda e: prestart.first_shift_blockers(self.db, e, DAY)
        self.assertEqual(blockers(self.newcomer("OFFICE", org_tier="office")), STATUTORY)        # without a task list too
        self.assertEqual(blockers(self.newcomer("LATER", org_tier="office", join_date=DAY + timedelta(days=3))), STATUTORY)
        self.assertEqual(blockers(self.newcomer("LONG", org_tier="office", join_date=DAY - timedelta(days=31))), [])
        # a joining date nobody filled in: the day the record was made counts, for the gate and for the agent
        new = self.newcomer("NODATE", org_tier="office", join_date=None, created_at=datetime(DAY.year, DAY.month, DAY.day, 9))
        self.assertEqual(blockers(new), STATUTORY)
        old = self.newcomer("NODATEOLD", org_tier="office", join_date=None,
                            created_at=datetime(DAY.year, DAY.month, DAY.day, 9) - timedelta(days=31))
        self.assertEqual(blockers(old), [])
        from backend.services import statutory
        found = {f.employee: f for f in statutory.entry_steps(self.db, SimpleNamespace(today=DAY))}
        self.assertIn("没有入职日期", found[new.id].detail)
        self.assertNotIn(old.id, found)
        self.assertEqual(blockers(self.newcomer("SUP", source_type="supplier", primary_warehouse="WH1")), [])
        # listed weeks ago and never worked: the open step still counts
        late = self.newcomer("LATE", org_tier="office", join_date=DAY - timedelta(days=60))
        self.db.add(EmployeeOnboardingTask(employee_id=late.id, task_code="sofortmeldung", title="x", category="compliance",
                                           required=True, status="pending"))
        self.db.commit()
        self.assertEqual(blockers(late), STATUTORY[:1])

    def test_a_correction_for_hours_already_worked_is_not_stopped(self):
        """Only the start waits; hours somebody has worked all the same are recorded as they were."""
        with self.assertRaises(HTTPException):
            self.punch_in(self.anna)
        self.db.rollback()
        for kind, at in (("in", "07:00"), ("out", "11:00")):
            C.create_correction(self.db, self.hr, C.CorrectionIn(
                employee_id=self.anna.id, warehouse_code="WH1", work_date=DAY, kind="add", clock_type=kind, clock_time=at,
                reason="Hat vor der Anmeldung schon gearbeitet"), datetime(2026, 11, 18, 12, 0, tzinfo=C.OPERATIONAL_TIMEZONE))
        self.db.commit()
        self.assertEqual([(e.clock_type, e.clock_time[:5]) for e in self.db.scalars(
            select(ClockEvent).where(ClockEvent.employee_id == self.anna.id).order_by(ClockEvent.clock_time))],
            [("in", "07:00"), ("out", "11:00")])

    def test_a_site_manager_does_trainings_ppe_and_site_tasks_of_their_sites(self):
        H.create_training(self.anna.id, H.TrainingIn(title="Unterweisung", category="safety", completed_on=DAY, result="passed"),
                          self.lead, self.db)
        H.issue_ppe(self.anna.id, H.PPEIssueIn(item_code="S3", item_name="Sicherheitsschuhe", quantity=1, issued_on=DAY,
                                               required=True), self.lead, self.db)
        tasks = {t.task_code: t for t in self.db.scalars(select(EmployeeOnboardingTask)
                                                         .where(EmployeeOnboardingTask.employee_id == self.anna.id))}
        H.update_onboarding_task(tasks["workplace_safety"].id, H.OnboardingTaskUpdate(status="completed"), self.lead, self.db)
        with self.assertRaises(HTTPException) as caught:
            H.update_onboarding_task(tasks["payroll_setup"].id, H.OnboardingTaskUpdate(status="completed"), self.lead, self.db)
        self.assertEqual(caught.exception.status_code, 403)
        # the signed ID notice (owner, 2026-12-28); neither the Sofortmeldung nor 「不适用」, which are HR's
        H.update_onboarding_task(tasks["id_notice"].id, H.OnboardingTaskUpdate(status="completed"), self.lead, self.db)
        self.assertEqual((tasks["id_notice"].status, tasks["id_notice"].completed_by), ("completed", "Lead1"))
        self.assertEqual([b for b in prestart.first_shift_blockers(self.db, self.anna, DAY) if b in STATUTORY], STATUTORY[:1])
        refused = [(self.lead, "sofortmeldung", "completed"), (self.lead, "id_notice", "not_applicable"),
                   (self.other_lead, "id_notice", "pending")]
        for who, code, status in refused:
            with self.assertRaises(HTTPException) as caught:
                H.update_onboarding_task(tasks[code].id, H.OnboardingTaskUpdate(status=status, notes="nicht nötig, weil"), who, self.db)
            self.assertEqual(caught.exception.status_code, 404 if who is self.other_lead else 403)
        H.update_onboarding_task(tasks["id_notice"].id, H.OnboardingTaskUpdate(status="not_applicable", notes="anderer Betrieb"),
                                 self.hr, self.db)
        with self.assertRaises(HTTPException):                                       # what HR decided stays
            H.update_onboarding_task(tasks["id_notice"].id, H.OnboardingTaskUpdate(status="pending"), self.lead, self.db)
        with self.assertRaises(HTTPException) as caught:
            H.get_employee_readiness(self.anna.id, self.other_lead, self.db)        # another site
        self.assertEqual(caught.exception.status_code, 404)

    def test_the_list_shows_who_is_not_ready_yet(self):
        listed = H.prestart_overview(0, self.lead, self.db)
        self.assertEqual([(r["name"], r["ready"], r["started"]) for r in listed["items"]], [("Anna", False, False)])
        self.assertEqual((listed["open"], listed["gate_enabled"], listed["statutory_gate_enabled"]), (1, True, True))
        self.assertTrue(set(STATUTORY) <= set(listed["items"][0]["blockers"]))
        office = self.newcomer("OFFICE", org_tier="office")
        [row] = [r for r in H.prestart_overview(0, self.hr, self.db)["items"] if r["employee_id"] == office.id]
        self.assertEqual((row["blockers"], row["ready"]), (STATUTORY, False))
        office.join_date = DAY - timedelta(days=90)
        self.db.commit()
        self.assertEqual(H.prestart_overview(0, self.other_lead, self.db)["items"], [])
        self.complete(self.anna)
        self.assertEqual(H.prestart_overview(0, self.hr, self.db)["items"][0]["ready"], True)


if __name__ == "__main__":
    unittest.main()
