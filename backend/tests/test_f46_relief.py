"""F-46 (owner, 2026-11-18: 「我们需要更多的临时工来替岗」): a relief request is offered to our own staff who take such
shifts and for whom it is lawful; first come, first served; voluntary. Everyone else of the site is listed with the
reason. A no-show is reported 15 minutes after the start."""
import unittest
import unittest.mock
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.clock import ClockEvent
from backend.models.employee import Employee
from backend.models.message import SystemMessage
from backend.models.personnel import LeaveRecord
from backend.models.relief import ReliefOffer, ReliefRequest
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.models.work_job import LiveIssue
from backend.routers import relief as R
from backend.services import live_issues, relief
from test_live_work import FROZEN_DAY, FrozenClock


class ReliefTests(unittest.TestCase):
    def setUp(self):
        self.clock = FrozenClock("12:00").start()
        self.clock.MODULES = FrozenClock.MODULES
        patcher = unittest.mock.patch.object(relief, "utcnow", lambda: self.clock.utc)
        patcher.start()
        self.addCleanup(patcher.stop)
        today = unittest.mock.patch.object(R, "_today", lambda: FROZEN_DAY)
        today.start()
        self.addCleanup(today.stop)
        self.addCleanup(self.clock.stop)
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        db = self.db = sessionmaker(bind=self.engine)()
        self.manager = User(username="sitemgr", password_hash="x", display_name="Site", role="warehouse_manager", bound_warehouse="W1")
        db.add_all([self.manager, Warehouse(code="W1", name="Essen"), Warehouse(code="W2", name="Köln")])
        db.flush()
        self.users, self.staff = {}, {}
        for name, lang, site, pool in (("Ann", "de", "W1", True), ("Ben", "zh", "W1", True), ("Cem", "en", "W1", True),
                                       ("Dan", "zh", "W1", False), ("Eve", "zh", "W2", True)):
            user = User(username=name.lower(), password_hash="x", display_name=name, role="worker", lang=lang)
            db.add(user)
            db.flush()
            person = Employee(emp_no=f"E-{name}", name=name, status="active", source_type="own", primary_warehouse=site,
                              user_id=user.id, relief_available=pool)
            db.add(person)
            self.users[name], self.staff[name] = user, person
        db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def ask(self, **over):
        body = dict(warehouse_code="W1", start="15:00", end="20:00", headcount=2)
        body.update(over)
        return R.create_request(R.RequestIn(**body), self.manager, self.db)

    def punch(self, name, kind, hhmm, day=FROZEN_DAY, site="W1"):
        person = self.staff[name]
        self.db.add(ClockEvent(employee_id=person.id, emp_name=name, warehouse_code=site, clock_type=kind, work_date=day,
                               clock_time=f"{hhmm}:00", clock_method="tablet"))
        self.db.commit()

    def offer_of(self, name, request_id):
        return self.db.scalar(select(ReliefOffer).where(ReliefOffer.request_id == request_id,
                                                        ReliefOffer.employee_id == self.staff[name].id))

    def test_the_pool_of_the_site_is_offered_the_shift_in_each_persons_language(self):
        out = self.ask()
        self.assertEqual((out["status"], out["offered"], out["headcount"], out["hours"]), ("open", 3, 2, 5.0))
        self.assertEqual({p["name"] for p in out["people"]}, {"Ann", "Ben", "Cem"})
        self.assertEqual({x["name"]: x["reason"] for x in out["excluded"]}, {"Dan": "没有登记愿意接临时班"})   # Eve: another site
        note = self.db.scalar(select(SystemMessage).where(SystemMessage.recipient == "ann"))
        self.assertEqual(note.subject, "Zusatzschicht: W1 12.05. 15:00–20:00")
        self.assertIn("Freiwillig", note.body)
        mine = R.my_offers(self.users["Ben"], self.db)
        self.assertEqual((mine["available"], [(o["start"], o["end"], o["status"]) for o in mine["offers"]]),
                         (True, [("15:00", "20:00", "offered")]))

    def test_first_come_first_served_and_the_rest_is_closed(self):
        out = self.ask()
        offer = lambda name: self.offer_of(name, out["id"])
        R.answer(offer("Ann").id, "accept", self.users["Ann"], self.db)
        self.assertEqual(self.db.get(ReliefRequest, out["id"]).status, "open")
        R.answer(offer("Cem").id, "decline", self.users["Cem"], self.db)
        R.answer(offer("Ben").id, "accept", self.users["Ben"], self.db)
        self.assertEqual(self.db.get(ReliefRequest, out["id"]).status, "filled")
        with self.assertRaises(HTTPException) as late:
            R.answer(offer("Cem").id, "accept", self.users["Cem"], self.db)
        self.assertEqual(late.exception.status_code, 409)
        told = self.db.scalars(select(SystemMessage).where(SystemMessage.recipient == "sitemgr")).all()
        self.assertEqual(len(told), 2)
        self.assertIn("2 / 2", told[-1].body)
        # taking it back before the start opens the place again
        R.answer(offer("Ann").id, "withdraw", self.users["Ann"], self.db)
        view = R.list_requests("W1", 2, self.manager, self.db)[0]
        self.assertEqual((view["status"], view["accepted"], view["missing"]), ("open", 1, 1))
        with self.assertRaises(HTTPException):
            R.answer(offer("Ann").id, "accept", self.users["Eve"], self.db)        # not hers

    def test_who_is_not_asked_and_why(self):
        yesterday = FROZEN_DAY - timedelta(days=1)
        self.punch("Ann", "in", "18:00", yesterday)
        self.punch("Ann", "out", "23:30", yesterday)                              # rest until 10:30: a 09:00 shift is too early
        self.punch("Ben", "in", "05:00")
        self.punch("Ben", "out", "11:00")                                         # 6 h today: + 5 h would be 11
        self.db.add(LeaveRecord(employee_id=self.staff["Cem"].id, leave_type="vacation", start_date=FROZEN_DAY, end_date=FROZEN_DAY,
                                status="approved"))
        self.db.commit()
        late = {x["name"]: x["reason"] for x in self.ask()["excluded"]}
        self.assertIn("会超过 10 小时", late["Ben"])
        self.assertEqual(late["Cem"], "当天请假")
        self.assertNotIn("Ann", late)                                             # 15:00 is after her rest
        self.clock.set("08:00")
        early = {x["name"]: x["reason"] for x in R.preview(R.RequestIn(warehouse_code="W1", start="09:00", end="13:00"),
                                                           self.manager, self.db)["excluded"]}
        self.assertIn("休息不足 11 小时", early["Ann"])
        self.assertEqual(self.db.scalars(select(ReliefRequest)).all().__len__(), 1, "a preview stores nothing")

    def test_the_six_month_average_and_a_person_at_work_are_left_out(self):
        for n in range(1, 145):                                                   # 24 weeks, 8 h on each of 144 working days
            day = FROZEN_DAY - timedelta(days=n + (n - 1) // 6)                    # skipping every seventh day
            self.db.add(Timesheet(ts_no=f"T{n}", employee_id=self.staff["Ann"].id, emp_no="E-Ann", emp_name="Ann", work_date=day,
                                  warehouse_code="W1", hours=8.0, approval_status="booked"))
        self.db.commit()
        self.punch("Ben", "in", "08:00")                                          # at work now
        reasons = {x["name"]: x["reason"] for x in self.ask()["excluded"]}
        self.assertIn("近 24 周平均", reasons["Ann"])
        self.assertEqual(reasons["Ben"], "正在上班")

    def test_the_worker_decides_about_the_pool_and_a_cancelled_shift_is_told(self):
        self.assertEqual(R.set_mine(R.AvailableIn(available=True), self.users["Dan"], self.db), {"available": True})
        out = self.ask(headcount=1)
        self.assertEqual(out["offered"], 4)
        R.answer(self.offer_of("Dan", out["id"]).id, "accept", self.users["Dan"], self.db)
        R.set_pool(self.staff["Cem"].id, R.AvailableIn(available=False), self.manager, self.db)
        self.assertEqual([p["available"] for p in R.pool("W1", self.manager, self.db) if p["name"] == "Cem"], [False])
        R.cancel_request(out["id"], self.manager, self.db)
        self.assertEqual(R.my_offers(self.users["Dan"], self.db)["offers"], [])
        note = self.db.scalars(select(SystemMessage).where(SystemMessage.recipient == "dan")).all()[-1]
        self.assertIn("取消", note.subject)

    def test_a_no_show_is_reported_and_arriving_clears_it(self):
        out = self.ask(headcount=1)
        R.answer(self.offer_of("Ann", out["id"]).id, "accept", self.users["Ann"], self.db)
        self.clock.set("15:16")
        live_issues.scan(self.db, force=True)
        row = self.db.scalar(select(LiveIssue).where(LiveIssue.category == "no_show", LiveIssue.status == "open"))
        self.assertEqual((row.person, live_issues.tier_of(row.category)), ("Ann", "realtime"))
        self.assertTrue(self.db.scalar(select(SystemMessage).where(SystemMessage.recipient == "sitemgr", SystemMessage.subject.like("%替岗未到%"))))
        self.punch("Ann", "in", "15:20")
        self.clock.set("15:21")
        live_issues.scan(self.db, force=True)
        self.assertEqual(self.db.scalar(select(LiveIssue).where(LiveIssue.category == "no_show")).status, "auto_closed")
        self.assertEqual(R.list_requests("W1", 2, self.manager, self.db)[0]["arrived"], 1)
        self.clock.set("20:05")                                                   # the shift is over
        live_issues.scan(self.db, force=True)
        self.assertEqual(self.db.get(ReliefRequest, out["id"]).status, "filled")
        other = self.ask(start="21:00", end="23:00")
        self.clock.set("23:30")
        live_issues.scan(self.db, force=True)
        self.assertEqual(self.db.get(ReliefRequest, other["id"]).status, "expired")


if __name__ == "__main__":
    unittest.main()
