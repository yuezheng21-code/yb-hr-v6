"""实施总计划 1.7 (A:A8, A§2.10, G09; Q5): break declaration at the clock-out — the lead's own tests for T-07 (the
external reviewer writes the acceptance tests of the same contract as T-06, issue #128).

- 30 people declare their break → 0 timesheets with an ArbZG finding
- 1 person answers 「nein」 → 1 ArbZG finding, hours not cut (main 92c406c: the draft topped the break up to 30 min)
- the team leader declares for the group, the worker objects → that row becomes an ArbZG finding
- after 48 hours no declaration or objection any more (409)
- the clock-out is recorded first; the question comes with the answer"""
import json
from datetime import date, datetime, time, timedelta

from fastapi import HTTPException
from sqlalchemy import select

from backend.models.employee import Employee
from backend.models.message import SystemMessage
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.routers import clock as C
from backend.schemas.clock import ClockPunchIn
from backend.services.clock_drafts import draft_from_clock
from backend.tests.test_p0_site_access import BADGE, TZ, SiteBase


class BreakDeclarationTests(SiteBase):
    def when(self, day, hh, mm=0):
        return datetime.combine(day, time(hh, mm), tzinfo=TZ)

    def gps(self, user, when, clock_type, **kw):
        body = ClockPunchIn(clock_type=clock_type, latitude=50.0, longitude=8.0, accuracy_m=10, **kw)
        return C.gps_punch(self.db, user, body, when)

    def drafts(self, emp):
        return self.db.scalars(select(Timesheet).where(Timesheet.employee_id == emp.id)).all()

    def findings(self, row):
        """§ 4 findings only: the Sunday / public-holiday finding depends on the weekday the suite runs on (d = yesterday)."""
        flags = json.loads(row.arbzg_flags) if row.arbzg_flags else []
        return [f for f in flags if f.get("code") != "sunday_holiday"]

    def test_the_clock_out_asks_and_a_yes_books_the_planned_break(self):
        d = self.today - timedelta(days=1)
        self.gps(self.wk_y, self.when(d, 6), "in")
        out = self.gps(self.wk_y, self.when(d, 14, 30), "out")
        self.assertTrue(out["needs_break_declaration"])
        self.assertEqual(out["planned_break_minutes"], 30)
        r = C.declare_own_break(self.db, self.wk_y, C.BreakDeclarationIn(event_id=out["event_id"], answer="yes"),
                                self.when(d, 14, 31))
        self.assertEqual((r["break_declaration"], r["declared_break_minutes"]), ("yes", 30))
        draft_from_clock(self.db, d, d)
        (row,) = self.drafts(self.y)
        self.assertEqual((row.break_minutes, row.hours, self.findings(row)), (30, 8.0, []))

    def test_no_means_no_deduction_and_one_arbzg_finding(self):
        d = self.today - timedelta(days=1)
        self.gps(self.wk_y, self.when(d, 6), "in")
        self.gps(self.wk_y, self.when(d, 14, 30), "out", break_answer="no")
        draft_from_clock(self.db, d, d)
        (row,) = self.drafts(self.y)
        self.assertEqual((row.break_minutes, row.hours), (0, 8.5))   # main: 30 / 8.0 (auto top-up)
        self.assertTrue(any("4" in json.dumps(f, ensure_ascii=False) for f in self.findings(row)), self.findings(row))

    def test_no_answer_books_the_clocked_break_only(self):
        d = self.today - timedelta(days=1)
        self.gps(self.wk_y, self.when(d, 6), "in")
        self.gps(self.wk_y, self.when(d, 14, 30), "out")
        draft_from_clock(self.db, d, d)
        (row,) = self.drafts(self.y)
        self.assertEqual((row.break_minutes, row.hours), (0, 8.5))
        self.assertIn("未申报休息", row.notes)
        self.assertTrue(self.findings(row))

    def test_a_short_shift_is_not_asked(self):
        d = self.today - timedelta(days=1)
        self.gps(self.wk_y, self.when(d, 6), "in")
        out = self.gps(self.wk_y, self.when(d, 11), "out")
        self.assertNotIn("needs_break_declaration", out)

    def test_thirty_people_declare_and_no_row_has_a_finding(self):
        d = self.today - timedelta(days=1)
        people = []
        for k in range(30):
            u = User(username=f"w{k}", password_hash="x", display_name=f"W{k}", role="worker", is_active=True)
            self.db.add(u)
            self.db.flush()
            e = Employee(emp_no=f"G{k:02d}", name=f"Gruppe {k}", status="active", source_type="own", primary_warehouse="W1",
                         user_id=u.id, join_date=self.start)
            self.db.add(e)
            self.db.flush()
            people.append((u, e))
        self.db.commit()
        for u, _ in people:
            self.gps(u, self.when(d, 6), "in")
            self.gps(u, self.when(d, 14, 30), "out", break_answer="yes")
        draft_from_clock(self.db, d, d)
        rows = [r for _, e in people for r in self.drafts(e)]
        self.assertEqual(len(rows), 30)
        self.assertEqual(sum(1 for r in rows if self.findings(r)), 0)

    def test_the_tablet_answer_within_two_minutes(self):
        d = self.today - timedelta(days=1)
        self.kiosk(self.when(d, 6))
        out = self.kiosk(self.when(d, 14, 30))
        self.assertTrue(out["needs_break_declaration"])
        body = C.KioskBreakIn(warehouse_code="W1", badge=BADGE, event_id=out["event_id"], answer="other", minutes=45)
        r = C.kiosk_break_declaration(self.db, self.admin, body, self.when(d, 14, 31))
        self.assertEqual(r["declared_break_minutes"], 45)
        with self.assertRaises(HTTPException) as late:
            C.kiosk_break_declaration(self.db, self.admin, body, self.when(d, 14, 40))
        self.assertEqual(late.exception.status_code, 409)

    def test_group_declaration_is_told_and_an_objection_makes_it_a_finding(self):
        d = self.today - timedelta(days=1)
        self.gps(self.wk_y, self.when(d, 6), "in")
        self.gps(self.wk_y, self.when(d, 14, 30), "out")
        draft_from_clock(self.db, d, d)
        g = C.group_break_declaration(self.db, self.wm1, C.GroupBreakIn(warehouse_code="W1", work_date=d,
                                                                        employee_ids=[self.y.id], minutes=30), self.when(d, 15))
        self.assertEqual([x["employee_id"] for x in g["done"]], [self.y.id])
        self.assertTrue(self.db.scalar(select(SystemMessage).where(SystemMessage.recipient == self.wk_y.username)))
        (row,) = self.drafts(self.y)   # redrafted with the declaration
        self.assertEqual((row.break_minutes, row.hours, self.findings(row)), (30, 8.0, []))
        event_id = g["done"][0]["event_id"]
        C.object_group_break(self.db, self.wk_y, event_id, C.BreakObjectionIn(reason="Ich hatte keine Pause"), self.when(d, 18))
        (row,) = self.drafts(self.y)
        self.assertEqual((row.break_minutes, row.hours), (0, 8.5))
        self.assertTrue(self.findings(row))

    def test_after_48_hours_no_declaration_or_objection(self):
        d = self.today - timedelta(days=4)
        self.gps(self.wk_y, self.when(d, 6), "in")
        out = self.gps(self.wk_y, self.when(d, 14, 30), "out")
        with self.assertRaises(HTTPException) as late:
            C.declare_own_break(self.db, self.wk_y, C.BreakDeclarationIn(event_id=out["event_id"], answer="yes"),
                                self.when(d + timedelta(days=2), 15))
        self.assertEqual(late.exception.status_code, 409)
        g = C.group_break_declaration(self.db, self.wm1, C.GroupBreakIn(warehouse_code="W1", work_date=d,
                                                                        employee_ids=[self.y.id], minutes=30), self.when(d, 16))
        with self.assertRaises(HTTPException) as late:
            C.object_group_break(self.db, self.wk_y, g["done"][0]["event_id"], C.BreakObjectionIn(reason="zu spät"),
                                 self.when(d + timedelta(days=3), 16))
        self.assertEqual(late.exception.status_code, 409)

    def test_a_worker_own_answer_is_not_overwritten_by_the_group(self):
        d = self.today - timedelta(days=1)
        self.gps(self.wk_y, self.when(d, 6), "in")
        self.gps(self.wk_y, self.when(d, 14, 30), "out", break_answer="no")
        g = C.group_break_declaration(self.db, self.wm1, C.GroupBreakIn(warehouse_code="W1", work_date=d,
                                                                        employee_ids=[self.y.id], minutes=30), self.when(d, 15))
        self.assertEqual(g["done"], [])
        self.assertIn("自己申报", g["failed"][0]["error"])
