"""F-44 (owner, 2026-11-18: 「只能硬性要求工人到时必须下班」): the day's working time counted live from the punches, the
tiers 9 h (leads arrange the relief) / 9.5 h (the worker's phone) / 10 h (alarm, no more dispatch) / +15 min (a case in
the site manager's name, closed only with the written reason), and the 11 h rest before the day's first clock-in."""
import unittest
from datetime import timedelta
from unittest import mock

from fastapi import HTTPException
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
from backend.models.work_job import LiveIssue
from backend.routers import work_jobs as wj
from backend.services import live_issues, shift_limits
from test_live_work import FROZEN_DAY, FrozenClock

SHIFT_LIMIT_GATE = True   # conftest: the dispatch refusal is off for the older tests


class ShiftLimitTests(unittest.TestCase):
    def setUp(self):
        self.clock = FrozenClock("18:00").start()
        self.addCleanup(self.clock.stop)
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        db = self.db = sessionmaker(bind=self.engine)()
        self.admin = User(username="root", password_hash="x", display_name="Root", role="admin")
        self.manager = User(username="sitemgr", password_hash="x", display_name="Site", role="warehouse_manager", bound_warehouse="W1")
        self.leader = User(username="lead", password_hash="x", display_name="Lead", role="team_leader", bound_warehouse="W1")
        self.u1 = User(username="w1", password_hash="x", display_name="Ann", role="worker", lang="de")
        db.add_all([self.admin, self.manager, self.leader, self.u1, Warehouse(code="W1", name="Essen")])
        db.flush()
        self.e1 = Employee(emp_no="E1", name="Ann", status="active", source_type="own", primary_warehouse="W1", user_id=self.u1.id)
        self.op = OperationType(code="UNLOAD40", name="40HC 卸柜", unit="箱", standard_uph=300, sla_minutes=120, is_active=True)
        db.add_all([self.e1, self.op])
        db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def punch(self, kind, hhmm, day=FROZEN_DAY, reason=None):
        self.db.add(ClockEvent(employee_id=self.e1.id, emp_name="Ann", warehouse_code="W1", clock_type=kind, work_date=day,
                               clock_time=f"{hhmm}:00", clock_method="tablet", reason=reason))
        self.db.commit()

    def issues(self, status=("open", "acked")):
        return {r.category: r for r in self.db.scalars(select(LiveIssue).where(LiveIssue.status.in_(status))).all()}

    def messages(self, **where):
        stmt = select(SystemMessage)
        for column, value in where.items():
            stmt = stmt.where(getattr(SystemMessage, column) == value)
        return self.db.scalars(stmt).all()

    def test_a_punched_break_is_not_working_time(self):
        self.punch("in", "08:00")
        self.punch("out", "12:00", reason="break")
        self.punch("in", "12:45")
        day = shift_limits.status(self.db, self.e1.id, self.clock.utc)
        self.assertEqual((day["worked_hours"], day["level"], day["working"]), (9.25, "relief", True))
        self.assertEqual(shift_limits.local_hhmm(day["must_leave_at"]), "18:45")     # 0.75 h left
        self.punch("out", "18:00")
        day = shift_limits.status(self.db, self.e1.id, self.clock.utc)
        self.assertEqual((day["worked_hours"], day["working"], day["must_leave_at"]), (9.25, False, None))

    def test_the_tiers_tell_the_leads_the_worker_the_director_and_open_a_case(self):
        self.punch("in", "08:55")                                                   # 9.08 h at 18:00
        live_issues.scan(self.db, force=True)
        self.assertEqual(set(self.issues()), {"relief_due", "no_break"})
        self.assertEqual({m.recipient for m in self.messages(msg_type="alert")}, {"sitemgr", "lead"}, "the leads arrange the relief")
        self.assertEqual(self.messages(recipient="w1"), [])
        live_issues.scan(self.db, force=True)
        self.assertEqual(len(self.messages(recipient="sitemgr")), 1, "told once")

        self.clock.tick(minutes=30)                                                 # 9.58 h
        live_issues.scan(self.db, force=True)
        self.assertIn("long_shift", self.issues())
        self.assertNotIn("relief_due", self.issues())
        (note,) = self.messages(recipient="w1")
        self.assertEqual(note.subject, "Bitte bis 18:55 ausstempeln", "in the language of the worker's account")
        self.assertIn("10 Stunden", note.body)

        self.clock.tick(minutes=30)                                                 # 10.08 h
        live_issues.scan(self.db, force=True)
        row = self.issues()["long_shift_limit"]
        self.assertEqual((row.escalation, live_issues.tier_of(row.category)), (1, "realtime"))
        self.assertEqual(len(self.messages(recipient_role="operations_director")), 1)
        self.assertEqual(len(self.messages(recipient="sitemgr")), 2)
        self.assertNotIn("overtime_case", self.issues())

        self.clock.tick(minutes=15)                                                 # 10.33 h: 15 min past the limit
        live_issues.scan(self.db, force=True)
        case = self.issues()["overtime_case"]
        self.assertEqual(case.owner, "Site")
        self.assertEqual([m.msg_type for m in self.messages(recipient="sitemgr")].count("task"), 1)

        self.punch("out", "19:20")                                                  # clocked out at last
        self.clock.tick(minutes=10)
        live_issues.scan(self.db, force=True)
        self.assertEqual(set(self.issues()), {"overtime_case"}, "the case stays; the alarm closed itself")

        act = lambda user, note: wj.act_on_issue(case.id, wj.IssueActionIn(action="resolve", note=note), user, self.db)
        with self.assertRaises(HTTPException) as refused:
            act(self.leader, "Der LKW kam zu spät, keiner frei")
        self.assertEqual(refused.exception.status_code, 403)
        with self.assertRaises(HTTPException) as short:
            act(self.manager, "zu spät")
        self.assertEqual(short.exception.status_code, 400)
        self.assertEqual(act(self.manager, "LKW kam 17:40, keine Ablösung frei; ab morgen Spätschicht eingeplant")["status"], "resolved")

    def test_nobody_is_dispatched_or_starts_a_job_at_the_limit(self):
        self.punch("in", "07:50")                                                   # 10.17 h
        job = wj.create_job(wj.JobIn(warehouse_code="W1", operation_type_id=self.op.id, planned_qty=10), self.admin, self.db)
        with self.assertRaises(HTTPException) as caught:
            wj.assign(job["id"], wj.AssignIn(employee_ids=[self.e1.id]), self.admin, self.db)
        self.assertEqual((caught.exception.status_code, caught.exception.detail["code"]), (409, "shift_limit"))
        self.assertIn("Ann", caught.exception.detail["message"])
        with self.assertRaises(HTTPException) as own:
            wj.start(job["id"], self.u1, self.db)
        self.assertEqual(own.exception.detail["code"], "shift_limit")
        mine = wj.my_jobs(self.u1, self.db)
        self.assertEqual((mine["shift"]["level"], mine["shift"]["limit_hours"]), ("limit", 10.0))
        with mock.patch.object(shift_limits, "gate_enabled", return_value=False):   # the emergency switch
            wj.assign(job["id"], wj.AssignIn(employee_ids=[self.e1.id]), self.admin, self.db)

    def test_a_job_started_before_the_limit_can_still_be_finished(self):
        self.punch("in", "08:30")                                                   # 9.5 h
        job = wj.create_job(wj.JobIn(warehouse_code="W1", operation_type_id=self.op.id, planned_qty=10, employee_ids=[self.e1.id]),
                            self.admin, self.db)
        wj.start(job["id"], self.u1, self.db)
        self.clock.tick(minutes=40)                                                 # 10.17 h
        self.assertEqual(wj.start(job["id"], self.u1, self.db)["status"], "in_progress")     # already on it: no refusal
        wj.finish(job["id"], wj.FinishIn(qty=10), self.u1, self.db)

    def test_less_than_eleven_hours_rest_is_recorded_reported_and_not_dispatched(self):
        yesterday = FROZEN_DAY - timedelta(days=1)
        self.punch("in", "14:00", yesterday)
        self.punch("out", "23:00", yesterday)
        self.clock.set("07:00")
        self.punch("in", "06:00")                                                   # 7 h after the clock-out
        day = shift_limits.status(self.db, self.e1.id, self.clock.utc)
        self.assertEqual((day["rest_hours"], day["rest_short"], shift_limits.local_hhmm(day["rest_ok_at"])), (7.0, True, "10:00"))
        live_issues.scan(self.db, force=True)
        row = self.issues()["short_rest"]
        self.assertEqual((live_issues.tier_of(row.category), row.escalation), ("realtime", 1))
        self.assertTrue(self.messages(recipient="sitemgr"))
        job = wj.create_job(wj.JobIn(warehouse_code="W1", operation_type_id=self.op.id, planned_qty=10), self.admin, self.db)
        with self.assertRaises(HTTPException) as caught:
            wj.assign(job["id"], wj.AssignIn(employee_ids=[self.e1.id]), self.admin, self.db)
        self.assertIn("10:00", caught.exception.detail["message"])
        self.clock.set("10:01")                                                     # the rest is over
        wj.assign(job["id"], wj.AssignIn(employee_ids=[self.e1.id]), self.admin, self.db)
        live_issues.scan(self.db, force=True)
        self.assertNotIn("short_rest", self.issues())


if __name__ == "__main__":
    unittest.main()
