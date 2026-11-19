"""F-45 (owner, 2026-11-18): 人手缺口预测 — from a job's own pace, what is left and its deadline: how many people are
short from now, counting each worker only until their own daily limit. The site leads are told once a day per site."""
import unittest
from datetime import timedelta

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.clock import ClockEvent
from backend.models.employee import Employee
from backend.models.message import SystemMessage
from backend.models.operation import OperationType
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.models.work_job import LiveIssue, WorkJob, WorkSession
from backend.routers import work_jobs as wj
from backend.services import live_issues, staffing_gap
from test_live_work import FROZEN_DAY, FrozenClock


class StaffingGapTests(unittest.TestCase):
    def setUp(self):
        self.clock = FrozenClock("14:00").start()
        self.addCleanup(self.clock.stop)
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        db = self.db = sessionmaker(bind=self.engine)()
        self.admin = User(username="root", password_hash="x", display_name="Root", role="admin")
        self.manager = User(username="sitemgr", password_hash="x", display_name="Site", role="warehouse_manager", bound_warehouse="W1")
        db.add_all([self.admin, self.manager, Warehouse(code="W1", name="Essen"), Warehouse(code="W2", name="Köln")])
        db.flush()
        self.people = []
        for n in range(1, 4):
            user = User(username=f"w{n}", password_hash="x", display_name=f"P{n}", role="worker")
            db.add(user)
            db.flush()
            person = Employee(emp_no=f"E{n}", name=f"P{n}", status="active", source_type="own", primary_warehouse="W1", user_id=user.id)
            db.add(person)
            self.people.append((user, person))
        self.op = OperationType(code="UNLOAD", name="卸柜", unit="箱", standard_uph=300, is_active=True)
        db.add(self.op)
        db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def clock_in(self, person, hhmm):
        self.db.add(ClockEvent(employee_id=person.id, emp_name=person.name, warehouse_code="W1", clock_type="in",
                               work_date=FROZEN_DAY, clock_time=f"{hhmm}:00", clock_method="tablet"))
        self.db.commit()

    def running_job(self, crew, *, planned=2400, done=150, started_ago=60, due_in=120, warehouse="W1"):
        """A job started ``started_ago`` minutes ago by ``crew`` (all still on it), due in ``due_in`` minutes."""
        self.jobs = getattr(self, "jobs", 0) + 1
        job = WorkJob(job_no=f"J{self.jobs}", warehouse_code=warehouse, operation_type_id=self.op.id,
                      op_label="卸柜", title="TEMU 卸柜", planned_qty=planned, done_qty=done, unit="箱", status="in_progress",
                      started_at=self.clock.utc - timedelta(minutes=started_ago),
                      due_at=self.clock.utc + timedelta(minutes=due_in) if due_in else None)
        self.db.add(job)
        self.db.flush()
        for person in crew:
            self.db.add(WorkSession(job_id=job.id, employee_id=person.id, started_at=job.started_at))
        self.db.commit()
        return job

    def test_the_jobs_own_pace_against_the_person_hours_left(self):
        (_, p1), (_, p2), _ = self.people
        self.clock_in(p1, "12:30")
        job = self.running_job([p1])                       # 150 in 1 person-hour; 2250 left → 15 h needed, 2 h available
        gap = staffing_gap.job_gap(self.db, job, self.clock.utc)
        self.assertEqual((gap["pace"], gap["pace_from"], gap["needed_hours"], gap["available_hours"], gap["short_hours"],
                          gap["people_short"]), (150.0, "own", 15.0, 2.0, 13.0, 7))
        self.assertEqual(gap["leaving"], [])
        self.assertIsNone(staffing_gap.job_gap(self.db, self.running_job([p1, p2], planned=600, done=300), self.clock.utc),
                          "two people at 150 an hour finish 300 in two hours")

    def test_a_worker_counts_only_until_the_daily_limit(self):
        (_, p1), _, _ = self.people
        self.clock_in(p1, "05:30")                          # 8.5 h worked at 14:00 → must leave at 15:30
        gap = staffing_gap.job_gap(self.db, self.running_job([p1], planned=450, done=150), self.clock.utc)
        self.assertEqual((gap["needed_hours"], gap["available_hours"], gap["people_short"]), (2.0, 1.5, 1))
        self.assertEqual([p["employee_id"] for p in gap["leaving"]], [p1.id])

    def test_no_forecast_without_deadline_quantity_or_a_pace_worth_extrapolating(self):
        (_, p1), _, _ = self.people
        self.clock_in(p1, "12:30")
        now = self.clock.utc
        self.assertIsNone(staffing_gap.job_gap(self.db, self.running_job([p1], due_in=None), now), "no deadline")
        self.assertIsNone(staffing_gap.job_gap(self.db, self.running_job([p1], started_ago=10), now), "just started")
        self.assertIsNone(staffing_gap.job_gap(self.db, self.running_job([p1], due_in=10), now), "too late to call anyone")
        fresh = self.running_job([p1], planned=3000, done=0, started_ago=45)                 # nothing reported yet:
        self.assertEqual((staffing_gap.job_gap(self.db, fresh, now)["pace_from"]), "standard")   # the type's standard

    def test_the_site_adds_up_and_the_leads_are_told_once(self):
        (_, p1), (_, p2), _ = self.people
        self.clock_in(p1, "12:30")
        self.clock_in(p2, "12:30")
        self.running_job([p1])                              # 7 short
        self.running_job([p2], planned=900, done=150)       # 750 left → 5 h, 2 h available → 2 short
        (site,) = staffing_gap.site_gaps(self.db, self.clock.utc)
        self.assertEqual((site["warehouse_code"], site["people_short"], len(site["jobs"])), ("W1", 9, 2))
        live_issues.scan(self.db, force=True)
        row = self.db.scalar(select(LiveIssue).where(LiveIssue.category == "staff_gap"))
        self.assertIn("9", row.title)
        told = self.db.scalars(select(SystemMessage).where(SystemMessage.recipient == "sitemgr")).all()
        self.assertEqual(len(told), 1)
        self.assertIn("要人", told[0].body)
        (view,) = wj.staffing_gaps(None, self.admin, self.db)
        self.assertEqual((view["warehouse_code"], view["people_short"]), ("W1", 9))
        self.assertEqual(wj.staffing_gaps("W2", self.admin, self.db), [])
        self.clock.tick(minutes=5)
        live_issues.scan(self.db, force=True)
        self.assertEqual(len(self.db.scalars(select(SystemMessage).where(SystemMessage.recipient == "sitemgr")).all()), 1)


if __name__ == "__main__":
    unittest.main()
