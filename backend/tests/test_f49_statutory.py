"""F-49 (owner, 2026-12-27: 「hr的合规这块要继续加强」): the agents watch the statutory duties — working time on average, days
of rest after Sundays and holidays, free Sundays, the steps when people come and go, long illness, night work, mass
dismissal — and HR records what was done. Nothing here refuses or changes a working-time record."""
import json
import unittest
from datetime import date, datetime, timedelta
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.agents import AgentItem
from backend.models.compliance import ComplianceObligation
from backend.models.employee import Employee
from backend.models.group import LegalEntity
from backend.models.hr_management import EmployeeOnboardingTask, StatutoryStep
from backend.models.personnel import LeaveRecord, PersonnelApproval
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.routers import agents as R
from backend.routers import hr_management as H
from backend.services import agents as A
from backend.services import compliance_hub as HUB
from backend.services import statutory as S
from backend.services.hr_management import ENTRY_STEPS, ensure_onboarding_tasks

DAY = date(2026, 11, 23)                        # a Monday
NOW = datetime(2026, 11, 23, 9, 0)


class StatutoryTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.db = sessionmaker(bind=engine, autoflush=False)()
        mk = lambda name, role, **kw: User(username=name, password_hash="x", display_name=name.title(), role=role,
                                           is_active=True, account_category="employee", **kw)
        self.admin, self.hr, self.fin, self.chair = mk("boss", "admin"), mk("hrone", "hr"), mk("finone", "fin"), mk("chair", "chair")
        self.lead = mk("lead1", "warehouse_manager", bound_warehouse="WH1")
        self.db.add_all([self.admin, self.hr, self.fin, self.chair, self.lead, Warehouse(code="WH1", name="One", status="active")])
        self.db.flush()
        self.eva = self.person("YB-1", "Eva")
        self.db.commit()
        self.ctx = A.Context(today=DAY, now=NOW, reader=A._reader())

    def tearDown(self):
        self.db.close()

    def person(self, no, name, **kw):
        kw = {"source_type": "own", "status": "active", "primary_warehouse": "WH1", "join_date": date(2024, 1, 2)} | kw
        e = Employee(emp_no=no, name=name, **kw)
        self.db.add(e)
        self.db.flush()
        return e

    def work(self, e, days, hours=8.0, start="08:00", end="16:30", status="approved"):
        self.db.add_all([Timesheet(ts_no=f"T{e.id}-{d:%y%m%d}-{start[:2]}", employee_id=e.id, emp_no=e.emp_no,
                                   emp_name=e.name, work_date=d, warehouse_code="WH1", start_time=start,
                                   end_time=end, hours=hours, approval_status=status) for d in days])
        self.db.commit()

    def leave(self, e, kind, first, last, status="approved"):
        self.db.add(LeaveRecord(employee_id=e.id, leave_type=kind, start_date=first, end_date=last, status=status))
        self.db.commit()

    @staticmethod
    def weekdays(start, end, days=(0, 1, 2, 3, 4)):
        return [d for d in S._days(start, end) if d.weekday() in days]

    def round(self, now=NOW):
        with mock.patch.object(A, "utcnow", return_value=now), mock.patch.object(A, "local_now", return_value=now + timedelta(hours=1)):
            return A.run(self.db, now=now, only={"hr.bem", "hr.leaver_report", "hr.night_exam", "hr.mass_dismissal"})

    def item(self, check):
        return self.db.scalar(select(AgentItem).where(AgentItem.check == check, AgentItem.status == "open"))

    def record(self, item, user=None, **kw):
        body = {"done_on": DAY, "outcome": "reported"} | kw
        with mock.patch.object(A, "utcnow", return_value=NOW), mock.patch.object(A, "local_now", return_value=NOW):
            return R.record(item.id, R.RecordIn(**body), user or self.hr, self.db)

    # ── working time ────────────────────────────────────────────────────────
    def test_average_leaves_holidays_and_leave_out_of_the_working_days(self):
        start = DAY - timedelta(days=S.AVERAGE_DAYS)
        self.work(self.eva, self.weekdays(start, DAY), hours=9.5)          # 47.5 h a week on 6 working days
        self.assertEqual([f for f in S.average_hours(self.db, self.ctx) if "Eva" in f.title], [])
        # three weeks of the same period on leave: less was worked, but the average of the days left is what counts
        gone = (date(2026, 8, 3), date(2026, 8, 22))
        for ts in self.db.scalars(select(Timesheet).where(Timesheet.work_date >= gone[0], Timesheet.work_date <= gone[1])):
            self.db.delete(ts)
        self.db.commit()
        self.assertEqual(S.average_hours(self.db, self.ctx), [])
        self.work(self.eva, self.weekdays(start, date(2026, 8, 1), (5,)), hours=6)
        plain = S.averages(self.db, DAY, S.AVERAGE_DAYS)[self.eva.id]
        self.assertLess(plain["average"], 8)
        self.leave(self.eva, "urlaub", *gone)
        a = S.averages(self.db, DAY, S.AVERAGE_DAYS)[self.eva.id]
        self.assertEqual(plain["werktage"] - a["werktage"], 18)
        [f] = S.average_hours(self.db, self.ctx)
        self.assertEqual((f.key, f.agent, f.route, f.severity), (f"law.average:{self.eva.id}", "site", "site:WH1", "high"))
        self.assertIn("不要改", f.detail)
        self.assertNotIn("外部公司", f.detail)

    def test_average_needs_eight_weeks_and_counts_supplier_staff(self):
        ali = self.person("S-1", "Ali", source_type="supplier")
        self.work(ali, self.weekdays(DAY - timedelta(days=35), DAY, range(6)), hours=9)
        self.assertEqual(S.average_hours(self.db, self.ctx), [])
        self.work(ali, self.weekdays(DAY - timedelta(days=70), DAY - timedelta(days=35), range(6)), hours=9)
        [f] = S.average_hours(self.db, self.ctx)
        self.assertEqual(f.severity, "medium")                              # not the whole 24 weeks yet
        self.assertIn("告诉对方公司", f.detail)
        self.db.execute(Timesheet.__table__.update().values(approval_status="rejected"))
        self.db.commit()
        self.assertEqual(S.average_hours(self.db, self.ctx), [])

    def test_night_minutes_and_night_workers(self):
        self.assertEqual(S._night_minutes("22:00", "06:00"), 420)
        self.assertEqual(S._night_minutes("06:00", "14:30"), 0)
        self.assertEqual(S._night_minutes("04:00", "12:00"), 120)
        self.assertEqual(S._night_minutes("17:00", "01:30"), 150)
        self.assertEqual(S._night_minutes(None, "01:30"), 0)
        nights = self.weekdays(DAY - timedelta(days=70), DAY)               # 50 of them
        self.work(self.eva, nights[:47], start="22:00", end="06:30")
        self.assertEqual(S.night_workers(self.db, DAY), {})
        self.work(self.eva, nights[47:], start="22:00", end="06:30")
        self.assertEqual(S.night_workers(self.db, DAY), {self.eva.id: 50})
        self.assertEqual(S.night_average(self.db, self.ctx), [])
        self.db.execute(Timesheet.__table__.update().values(hours=10))
        self.db.commit()
        [f] = S.night_average(self.db, self.ctx)
        self.assertEqual((f.severity, f.route), ("high", "site:WH1"))

    def test_a_sunday_needs_a_free_working_day_within_two_weeks(self):
        sunday = date(2026, 11, 15)
        # every day from Monday the 2nd to Monday the 23rd: no free Werktag at all
        self.work(self.eva, list(S._days(date(2026, 11, 2), DAY + timedelta(days=1))))
        [f] = S.rest_days(self.db, self.ctx)
        self.assertEqual((f.key, f.severity, f.route), (f"law.rest_day:{self.eva.id}", "high", "site:WH1"))
        self.assertIn("2026-11-08（周日）：补休期限 2026-11-21", f.detail)
        self.assertIn("2026-11-15（周日）：补休期限 2026-11-28", f.detail)
        # one free Tuesday serves the Sunday whose time runs out first, the other one still waits
        for ts in self.db.scalars(select(Timesheet).where(Timesheet.work_date == date(2026, 11, 17))):
            self.db.delete(ts)
        self.db.commit()
        [f] = S.rest_days(self.db, self.ctx)
        self.assertEqual(f.severity, "medium")
        self.assertNotIn("2026-11-08", f.detail)
        self.assertIn(sunday.isoformat(), f.detail)
        # a night shift that runs into the free day takes it away again
        self.db.scalar(select(Timesheet).where(Timesheet.work_date == date(2026, 11, 16))).end_time = "02:00"
        self.db.commit()
        self.assertEqual(S.rest_days(self.db, self.ctx)[0].severity, "high")

    def test_a_normal_week_with_a_sunday_shift_raises_nothing(self):
        self.work(self.eva, self.weekdays(date(2026, 9, 1), DAY) + [date(2026, 11, 8), date(2026, 11, 15), date(2026, 11, 22)])
        self.assertEqual(S.rest_days(self.db, self.ctx), [])

    def test_a_holiday_on_a_working_day_has_eight_weeks(self):
        holiday = date(2026, 12, 25)                                        # a Friday
        self.assertIn(holiday, S._holidays(holiday, holiday))
        worked = {d for d in S._days(date(2026, 12, 20), date(2027, 2, 19)) if d.weekday() != 6}
        self.assertIn((holiday, date(2027, 2, 18)), S.missing_rest_days(worked, set(), date(2026, 12, 20), date(2027, 2, 19)))
        self.assertEqual([m for m in S.missing_rest_days(worked - {date(2027, 1, 13), date(2027, 1, 14), date(2027, 1, 15)}, set(),
                                                         date(2026, 12, 20), date(2027, 2, 19)) if m[0] == holiday], [])

    def test_fifteen_free_sundays_a_year(self):
        sundays = self.weekdays(date(2026, 1, 1), DAY, (6,))
        self.work(self.eva, sundays[:33])                                   # 52 Sundays in 2026: at most 37 with work
        self.assertEqual(S.free_sundays(self.db, self.ctx), [])
        self.work(self.eva, sundays[33:34])
        [f] = S.free_sundays(self.db, self.ctx)
        self.assertEqual(f.severity, "medium")
        self.work(self.eva, sundays[34:38])
        [f] = S.free_sundays(self.db, self.ctx)
        self.assertEqual(f.severity, "high")
        self.assertIn("超过上限", f.title)

    # ── people coming ───────────────────────────────────────────────────────
    def test_new_people_get_the_statutory_steps_and_the_others_do_not(self):
        entity = LegalEntity(code="PD", name="PD GmbH", aueg_permit_no="AÜ-1")
        self.db.add(entity)
        self.db.flush()
        with mock.patch("backend.services.hr_management.business_date", return_value=DAY):
            new = self.person("YB-2", "Nour", join_date=DAY, permit_type="residence_permit", entity_id=entity.id)
            supplier = self.person("S-2", "Sub", join_date=DAY, source_type="supplier")
            eu = self.person("YB-3", "Ola", join_date=DAY, permit_type="not_required")
            for e in (new, supplier, eu, self.eva):
                ensure_onboarding_tasks(self.db, e)
                ensure_onboarding_tasks(self.db, e)
        self.db.commit()
        codes = lambda e: {c for c in self.db.scalars(select(EmployeeOnboardingTask.task_code).where(EmployeeOnboardingTask.employee_id == e.id))
                           if c in ENTRY_STEPS}
        self.assertEqual(codes(new), {"sofortmeldung", "id_notice", "aueg_leaflet", "faire_integration"})
        self.assertEqual(codes(eu), {"sofortmeldung", "id_notice"})
        self.assertEqual((codes(supplier), codes(self.eva)), (set(), set()))
        found = {f.employee: f for f in S.entry_steps(self.db, self.ctx)}
        self.assertEqual(set(found), {new.id, eu.id})
        self.assertIn("4 项", found[new.id].title)
        self.assertEqual((found[new.id].route, found[new.id].severity), ("role:hr", "high"))

        task = lambda e, code: self.db.scalar(select(EmployeeOnboardingTask).where(
            EmployeeOnboardingTask.employee_id == e.id, EmployeeOnboardingTask.task_code == code))
        with self.assertRaises(HTTPException) as cm:
            H.update_onboarding_task(task(eu, "sofortmeldung").id, H.OnboardingTaskUpdate(status="not_applicable"), self.hr, self.db)
        self.assertEqual(cm.exception.status_code, 400)
        with self.assertRaises(HTTPException) as cm:
            H.update_onboarding_task(task(eu, "sofortmeldung").id, H.OnboardingTaskUpdate(status="completed"), self.lead, self.db)
        self.assertEqual(cm.exception.status_code, 403)
        H.update_onboarding_task(task(eu, "sofortmeldung").id, H.OnboardingTaskUpdate(status="completed"), self.hr, self.db)
        H.update_onboarding_task(task(eu, "id_notice").id, H.OnboardingTaskUpdate(status="not_applicable", notes="已在合同里签过"), self.hr, self.db)
        self.assertEqual([f.employee for f in S.entry_steps(self.db, self.ctx)], [new.id])
        # what stands open in the list does not drop out of sight after a month
        later = A.Context(today=DAY + timedelta(days=90), now=NOW, reader=A._reader())
        self.assertEqual([f.employee for f in S.entry_steps(self.db, later)], [new.id])

    def test_the_steps_do_not_stop_a_placement(self):
        """Two of them stop the first clock-in (services/prestart, test_f39_prestart) — planning somebody ahead stays possible."""
        from backend.services.hr_readiness import REQUIRED_TASKS
        self.assertFalse(set(ENTRY_STEPS) & set(REQUIRED_TASKS))

    # ── people leaving ──────────────────────────────────────────────────────
    def test_leavers_with_a_permit_are_reported(self):
        self.eva.permit_type, self.eva.leave_date, self.eva.status = "residence_permit", DAY - timedelta(days=25), "inactive"
        self.person("YB-4", "Duldung", permit_type="toleration", leave_date=DAY, status="inactive")
        self.person("YB-5", "Settled", permit_type="settlement_permit", leave_date=DAY, status="inactive")
        ended = self.person("YB-6", "Ended", permit_type="blue_card", leave_date=DAY, status="inactive")
        self.db.add(PersonnelApproval(employee_id=ended.id, approval_type="termination", status="executed", requested_by="HR",
                                      executed_at=NOW, payload=json.dumps({"termination_type": "befristung_ende"})))
        self.db.commit()
        found = {f.title.split("（")[0]: f for f in S.leaver_reports(self.db, self.ctx)}
        self.assertEqual(set(found), {"Eva", "Duldung"})
        self.assertIn((DAY + timedelta(days=3)).isoformat(), found["Eva"].title)
        self.assertEqual(found["Eva"].severity, "high")
        self.assertIn((DAY + timedelta(days=14)).isoformat(), found["Duldung"].title)

        self.round()
        item = self.db.scalar(select(AgentItem).where(AgentItem.key.like(f"hr.leaver_report:{self.eva.id}:%")))
        form = R.item(item.id, self.hr, self.db)["record"]
        self.assertEqual([o["key"] for o in form["outcomes"]], ["reported", "not_needed"])
        self.assertIsNone(R.item(item.id, self.chair, self.db)["record"])
        for bad in ({"outcome": "not_needed"}, {"outcome": "offered"}, {"done_on": DAY + timedelta(days=1)}):
            with self.assertRaises(HTTPException) as cm:
                self.record(item, **bad)
            self.assertEqual(cm.exception.status_code, 422)
        with self.assertRaises(HTTPException) as cm:
            self.record(item, user=self.chair)
        self.assertEqual(cm.exception.status_code, 403)
        self.assertEqual(self.db.scalar(select(func.count(StatutoryStep.id))), 0)
        self.assertEqual(self.record(item, outcome="not_needed", note="家庭团聚许可")["status"], "resolved")
        step = self.db.scalar(select(StatutoryStep))
        self.assertEqual((step.employee_id, step.step, step.outcome, step.done_on, step.created_by),
                         (self.eva.id, "authority_report", "not_needed", DAY, "Hrone"))
        self.assertIn("确认不用报", self.db.get(AgentItem, item.id).resolution)
        self.assertIn("recorded", [e["kind"] for e in R.item(item.id, self.hr, self.db)["events"]])

    # ── long illness ────────────────────────────────────────────────────────
    def test_bem_after_six_weeks_and_only_hr_sees_it(self):
        self.leave(self.eva, "krank", DAY - timedelta(days=100), DAY - timedelta(days=80))      # 21 days
        self.leave(self.eva, "krank", DAY - timedelta(days=40), DAY - timedelta(days=20))       # 21 days: exactly six weeks
        self.leave(self.eva, "kind_krank", DAY - timedelta(days=10), DAY)
        self.leave(self.eva, "krank", DAY - timedelta(days=60), DAY - timedelta(days=55), status="pending")
        self.assertEqual(S.bem(self.db, self.ctx), [])
        self.leave(self.eva, "krank", DAY - timedelta(days=20), DAY - timedelta(days=19))       # one day more, one overlaps
        self.round()
        item = self.item("hr.bem")
        self.assertEqual((item.agent, item.route, item.warehouse_code), ("hr", "role:hr", None))
        for user, sees in ((self.hr, True), (self.admin, True), (self.fin, False), (self.lead, False), (self.chair, False)):
            self.assertEqual(A.may_see(self.db, user, item), sees, user.role)
        self.assertEqual([i["check"] for i in R.items("open", None, 200, self.chair, self.db)], [])
        with self.assertRaises(HTTPException) as cm:
            R.item(item.id, self.chair, self.db)
        self.assertEqual(cm.exception.status_code, 404)
        self.assertEqual(self.record(item, outcome="offered")["status"], "resolved")
        # another six weeks after the offer: again
        later = A.Context(today=DAY + timedelta(days=60), now=NOW, reader=A._reader())
        self.leave(self.eva, "krank", DAY + timedelta(days=1), DAY + timedelta(days=42))
        self.assertEqual(S.bem(self.db, later), [])
        self.leave(self.eva, "krank", DAY + timedelta(days=43), DAY + timedelta(days=43))
        self.assertEqual(len(S.bem(self.db, later)), 1)

    # ── night work ──────────────────────────────────────────────────────────
    def test_night_examinations_are_offered_every_three_years_from_fifty_every_year(self):
        old = self.person("YB-7", "Old", birth_date=date(1970, 1, 1))
        ali = self.person("S-1", "Ali", source_type="supplier")
        nights = self.weekdays(DAY - timedelta(days=70), DAY)
        for e in (self.eva, old, ali):
            self.work(e, nights, start="22:00", end="06:30")
        self.round()
        item = self.item("hr.night_exam")
        form = R.item(item.id, self.hr, self.db)["record"]
        self.assertEqual([p["id"] for p in form["people"]], [self.eva.id, old.id])   # the supplier looks after its own people
        with self.assertRaises(HTTPException):
            self.record(item, outcome="offered")                            # nobody chosen
        with self.assertRaises(HTTPException):
            self.record(item, outcome="offered", employee_ids=[ali.id])
        self.assertEqual(self.record(item, outcome="offered", employee_ids=[self.eva.id])["status"], "open")
        self.assertEqual(self.record(item, outcome="done", employee_ids=[old.id])["status"], "resolved")
        for row in self.db.scalars(select(StatutoryStep)):
            row.done_on = DAY - timedelta(days=400)
        self.db.commit()
        self.assertEqual([e.id for e in S.night_exam_due(self.db, DAY)], [old.id])

    # ── § 17 KSchG ──────────────────────────────────────────────────────────
    def test_thresholds_of_the_mass_dismissal_notice(self):
        self.assertEqual([S.notice_threshold(n) for n in (20, 21, 59, 60, 61, 249, 250, 260, 499, 500)],
                         [None, 6, 6, 6, 7, 25, 25, 26, 26, 30])

    def dismiss(self, e, kind="ordentlich", noticed=None, status="executed"):
        self.db.add(PersonnelApproval(employee_id=e.id, approval_type="termination", status=status, requested_by="HR", requested_at=NOW,
                                      executed_at=NOW if status == "executed" else None,
                                      payload=json.dumps({"termination_type": kind, "notice_date": noticed and noticed.isoformat()})))
        self.db.commit()

    def test_a_mass_dismissal_is_found_before_the_letters_go_out(self):
        people = [self.person(f"P-{i}", f"P{i}") for i in range(29)]        # 30 with Eva
        for e in people[:4]:
            self.dismiss(e, noticed=DAY - timedelta(days=5))
        self.dismiss(people[4], "aufhebung", DAY)
        self.dismiss(people[5], "eigenkuendigung", DAY)
        self.dismiss(people[6], "fristlos", DAY)
        self.dismiss(people[7], noticed=DAY, status="rejected")
        self.dismiss(people[8], noticed=DAY - timedelta(days=60))
        self.assertEqual(S.mass_dismissals(self.db, self.ctx), [])          # five that count
        self.dismiss(people[9], noticed=DAY + timedelta(days=3), status="pending")
        [f] = S.mass_dismissals(self.db, self.ctx)                          # one item, not one per site too
        self.assertEqual((f.kind, f.severity, f.route), ("decision", "high", "role:hr"))
        self.round()
        item = self.item("hr.mass_dismissal")
        self.assertEqual(self.record(item, outcome="reported")["status"], "resolved")
        self.dismiss(people[10], noticed=DAY)                               # one more than was reported
        self.assertEqual(len(S.mass_dismissals(self.db, self.ctx)), 1)

    # ── nothing is written but the register ─────────────────────────────────
    def test_the_checks_only_read(self):
        self.work(self.eva, list(S._days(date(2026, 11, 2), DAY)), hours=11)
        before = [(t.id, t.hours, t.approval_status, t.updated_at) for t in self.db.scalars(select(Timesheet).order_by(Timesheet.id))]
        for check in (S.average_hours, S.night_average, S.rest_days, S.free_sundays, S.entry_steps, S.leaver_reports, S.bem,
                      S.night_exams, S.mass_dismissals):
            check(self.db, self.ctx)
            self.assertFalse(self.db.new or self.db.dirty or self.db.deleted, check.__name__)
        self.assertEqual(before, [(t.id, t.hours, t.approval_status, t.updated_at)
                                  for t in self.db.scalars(select(Timesheet).order_by(Timesheet.id))])


class ObligationTextTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        Base.metadata.create_all(engine)
        self.db = sessionmaker(bind=engine)()
        HUB.seed(self.db, date(2026, 12, 27))
        self.db.commit()

    def ob(self, code):
        return self.db.scalar(select(ComplianceObligation).where(ComplianceObligation.code == code))

    def test_overtaken_default_texts_are_replaced_and_own_texts_stay(self):
        for (code, field), old in HUB.SUPERSEDED.items():
            self.assertNotIn(getattr(self.ob(code), field), old, code)
        officers = self.ob("SAFETY_OFFICERS")
        officers.applies_if, officers.how_to = "员工 20 人以上", "我们自己写的"
        self.db.commit()
        self.assertEqual(HUB.seed(self.db, date(2026, 12, 27)), 0)
        self.assertIn("50 人", officers.applies_if)
        self.assertEqual(officers.how_to, "我们自己写的")

    def test_the_first_due_date_of_a_fixed_day(self):
        self.assertEqual(self.ob("PAYROLL_E_RECORDS").next_due, date(2027, 1, 15))
        self.assertEqual(self.ob("VACATION_NOTICE").next_due, date(2027, 1, 31))
        self.assertEqual(self.ob("SEVERE_DISABILITY").next_due, date(2027, 3, 31))
        self.assertEqual(HUB.first_due(("date", 2027, 1, 15), date(2027, 5, 1)), date(2027, 5, 1))


if __name__ == "__main__":
    unittest.main()
