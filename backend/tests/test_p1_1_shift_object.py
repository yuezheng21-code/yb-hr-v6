"""实施总计划 1.1 (A:A1, A§2.6, G37, K4): the shift object.

- 22:00 in / 02:00 break / 02:30 back / 06:00 out → one timesheet on D, break 30 minutes (main: the 02:30 clock-in started
  a new day D+1, so D had 22:00–02:00 and D+1 02:30–06:00)
- the night of the October clock change, 22:00–06:00 → 9 hours gross (main: 8)
- a break without a return → 「漏打下班卡」: no draft, a monitor finding (main: drafted as a shift ending at the break)
- a shift of the last day on a break still holds the revocation back
- a clock-in within 2 h of the clock-out continues the shift; after 2 h it starts a new one
- a break does not end the open work timing"""
from datetime import date, datetime, time, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import select

from backend.models.clock import ClockEvent
from backend.models.timesheet import Timesheet
from backend.routers import clock as C
from backend.schemas.clock import ClockPunchIn
from backend.services import live_issues, shifts, terminations
from backend.services.clock_drafts import draft_from_clock
from backend.tests.test_p0_site_access import TZ, SiteBase


class ShiftObjectTests(SiteBase):
    def gps(self, when, clock_type, reason=None):
        body = ClockPunchIn(clock_type=clock_type, reason=reason, latitude=50.0, longitude=8.0, accuracy_m=10)
        return C.gps_punch(self.db, self.wk_y, body, when)

    def when(self, day, hh, mm=0):
        return datetime.combine(day, time(hh, mm), tzinfo=TZ)

    def drafts(self):
        return self.db.scalars(select(Timesheet).where(Timesheet.employee_id == self.y.id).order_by(Timesheet.work_date)).all()

    def test_night_shift_with_a_break_after_midnight_is_one_timesheet(self):
        d = self.today - timedelta(days=3)
        self.gps(self.when(d, 22), "in")
        brk = self.gps(self.when(d + timedelta(days=1), 2), "out", reason="break")
        self.assertEqual(brk["reason"], "break")
        back = self.gps(self.when(d + timedelta(days=1), 2, 30), "in")
        self.assertEqual(back["work_date"], d.isoformat())   # inherits the shift's work date
        out = self.gps(self.when(d + timedelta(days=1), 6), "out")
        self.assertEqual(out["work_date"], d.isoformat())
        draft_from_clock(self.db, d, d + timedelta(days=1))
        rows = self.drafts()
        self.assertEqual([(r.work_date, r.start_time, r.end_time, r.break_minutes, r.hours) for r in rows],
                         [(d, "22:00", "06:00", 30, self.real_hours(d, "22:00", "06:00", 30))])   # 7.5 h; the nights of a change differ

    def test_the_october_change_night_is_nine_hours(self):
        d = date(2026, 10, 24)   # Sunday 25 October 2026, 03:00 CEST → 02:00 CET
        self.gps(self.when(d, 22), "in")
        self.gps(self.when(d + timedelta(days=1), 6), "out")
        draft_from_clock(self.db, d, d)
        (row,) = self.drafts()
        # 9 h passed (wall clock 8 h): hours + booked break = 9 h, whatever the break policy books
        self.assertEqual((row.start_time, row.end_time), ("22:00", "06:00"))
        self.assertAlmostEqual(row.hours + row.break_minutes / 60, 9.0, places=2)
        self.assertIn("夏令时", row.notes)
        events = self.db.scalars(select(ClockEvent).where(ClockEvent.employee_id == self.y.id).order_by(ClockEvent.id)).all()
        self.assertEqual(shifts.dst_minutes(events), 60)

    def test_a_break_without_a_return_is_a_missing_clock_out(self):
        d = self.today - timedelta(days=1)
        self.gps(self.when(d, 6), "in")
        self.gps(self.when(d, 10), "out", reason="break")
        st = shifts.state(self.db, self.y.id, self.when(d, 13))
        self.assertEqual(st["state"], "missing_clock_out")
        self.assertEqual(shifts.state(self.db, self.y.id, self.when(d, 11))["state"], "break")
        out = draft_from_clock(self.db, d, d)
        self.assertEqual((out["created"], out["incomplete_days"]), (0, 1))
        # the monitor lists it (the events are recent enough for its two-day look-back)
        found = live_issues.findings(self.db, self.when(d, 13).astimezone(timezone.utc).replace(tzinfo=None))
        self.assertIn("missing_clock_out", {f["category"] for f in found if f["employee_id"] == self.y.id})

    def test_a_clock_in_within_two_hours_continues_the_shift_after_that_it_is_a_new_one(self):
        d = self.today - timedelta(days=4)
        self.gps(self.when(d, 20), "in")
        self.gps(self.when(d, 23, 30), "out")
        again = self.gps(self.when(d + timedelta(days=1), 1), "in")   # 1 h 30 later, after midnight
        self.assertEqual(again["work_date"], d.isoformat())
        self.gps(self.when(d + timedelta(days=1), 3), "out")
        later = self.gps(self.when(d + timedelta(days=1), 5, 30), "in")   # 2 h 30 later: a new shift
        self.assertEqual(later["work_date"], (d + timedelta(days=1)).isoformat())

    def test_a_shift_of_the_last_day_on_a_break_holds_the_revocation_back(self):
        d = self.today - timedelta(days=1)
        self.y.leave_date = d
        self.db.commit()
        self.gps(self.when(d, 22), "in")
        self.gps(self.when(d, 23, 30), "out", reason="break")
        held = terminations.open_last_shift(self.db, self.y, self.when(d + timedelta(days=1), 0, 15))
        self.assertIsNotNone(held)

    def test_reason_break_only_on_a_clock_out(self):
        with self.assertRaises(HTTPException) as bad:
            self.gps(self.when(self.today - timedelta(days=1), 6), "in", reason="break")
        self.assertEqual(bad.exception.status_code, 400)
