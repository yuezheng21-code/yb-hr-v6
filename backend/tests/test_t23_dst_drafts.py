"""T-23 / F-23: the draft hours of a shift over a clock change when the shift has a break or a package switch.

The night of 28 March 2027 has 7 hours between 22:00 and 06:00 (02:00 → 03:00 is skipped), the night of 25 October 2026 has 9
(02:00–03:00 happens twice). The draft measures every pair of clock-in / clock-out and every pause in the time that really passed:
the missing or repeated hour lies in a pair or in a pause, and the net hours are the pairs' real time — not the wall-clock
difference of the pairs, with the correction put on the whole shift (which was right only when the hour lay in a pair)."""
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import select

from backend.models.clock import ClockEvent
from backend.models.timesheet import Timesheet
from backend.services import shifts
from backend.services.clock_drafts import clock_shifts, draft_from_clock
from backend.tests.test_p0_site_access import TZ, SiteBase

MARCH = date(2027, 3, 27)      # Saturday: the clocks go forward on Sunday 28 March 02:00 → 03:00
OCTOBER = date(2026, 10, 24)   # Saturday: the clocks go back on Sunday 25 October 03:00 → 02:00


class DstDraftTests(SiteBase):
    def add(self, work_date, day_offset, hh, mm, clock_type, *, fold=0, reason=None, method="gps"):
        wall = datetime.combine(work_date + timedelta(days=day_offset), time(hh, mm))
        utc = wall.replace(tzinfo=TZ, fold=fold).astimezone(timezone.utc).replace(tzinfo=None)
        self.db.add(ClockEvent(employee_id=self.y.id, emp_name=self.y.name, work_date=work_date, clock_type=clock_type,
                               clock_time=wall.strftime("%H:%M:%S"), warehouse_code="W1", clock_method=method, reason=reason, created_at=utc))
        self.db.commit()

    def drafts(self, day):
        draft_from_clock(self.db, day, day)
        return [(t.start_time, t.end_time, t.break_minutes, t.hours) for t in self.db.scalars(
            select(Timesheet).where(Timesheet.employee_id == self.y.id).order_by(Timesheet.id))]

    # ── March: an hour is missing ──
    def test_march_the_missing_hour_in_a_break_is_not_taken_off_the_work(self):
        d = MARCH
        self.add(d, 0, 22, 0, "in"); self.add(d, 1, 1, 30, "out", reason="break")
        self.add(d, 1, 3, 30, "in"); self.add(d, 1, 6, 0, "out")
        # 22:00–01:30 = 3.5 h, 03:30–06:00 = 2.5 h; the break 01:30 → 03:30 is one real hour (the wall clock says two)
        self.assertEqual(self.drafts(d), [("22:00", "06:00", 60, 6.0)])

    def test_march_the_missing_hour_in_a_pair_still_counts_once(self):
        d = MARCH
        self.add(d, 0, 22, 0, "in"); self.add(d, 0, 23, 30, "out", reason="break")
        self.add(d, 1, 0, 0, "in"); self.add(d, 1, 6, 0, "out")
        # 1.5 h + (00:00 → 06:00 = 5 h really), break 30 min
        self.assertEqual(self.drafts(d), [("22:00", "06:00", 30, 6.5)])

    def test_march_a_package_switch_after_the_gap_adds_up_to_the_hours_that_passed(self):
        d = MARCH
        self.add(d, 0, 22, 0, "in"); self.add(d, 1, 1, 0, "out", method="switch")
        self.add(d, 1, 1, 0, "in", method="switch"); self.add(d, 1, 6, 0, "out")
        rows = self.drafts(d)
        self.assertEqual(len(rows), 2)
        self.assertEqual(round(sum(r[3] for r in rows), 2), 7.0)                # 7 h passed between 22:00 and 06:00
        self.assertEqual([r[2] for r in rows], [0, 0])                           # and no break was invented to make it fit

    # ── October: an hour is there twice ──
    def test_october_the_repeated_hour_in_a_break_is_not_work(self):
        d = OCTOBER
        self.add(d, 0, 22, 0, "in"); self.add(d, 1, 2, 10, "out", reason="break")                       # 02:10 summer time
        self.add(d, 1, 2, 40, "in", fold=1); self.add(d, 1, 6, 0, "out")                                # 02:40 winter time
        # 22:00–02:10 = 4 h 10, 02:40 (CET) – 06:00 = 3 h 20; the break is 1 h 30 really (the wall clock says 30 min)
        self.assertEqual(self.drafts(d), [("22:00", "06:00", 90, 7.5)])

    def test_october_the_repeated_hour_in_a_pair_still_counts_once(self):
        d = OCTOBER
        self.add(d, 0, 22, 0, "in"); self.add(d, 0, 23, 30, "out", reason="break")
        self.add(d, 1, 0, 0, "in"); self.add(d, 1, 6, 0, "out")
        # 1.5 h + (00:00 → 06:00 = 7 h really), break 30 min
        self.assertEqual(self.drafts(d), [("22:00", "06:00", 30, 8.5)])

    def test_october_a_package_switch_before_the_repeated_hour_adds_up_to_the_hours_that_passed(self):
        d = OCTOBER
        self.add(d, 0, 22, 0, "in"); self.add(d, 1, 0, 30, "out", method="switch")
        self.add(d, 1, 0, 30, "in", method="switch"); self.add(d, 1, 6, 0, "out")
        rows = self.drafts(d)
        self.assertEqual(len(rows), 2)
        self.assertEqual(round(sum(r[3] for r in rows), 2), 9.0)
        self.assertEqual([r[2] for r in rows], [0, 0])
        self.assertEqual([r[3] for r in rows], [2.5, 6.5])                       # 22:00–00:30 = 2 h 30; 00:30 (summer) – 06:00 (winter) = 6 h 30 really, 5 h 30 on the wall clock

    # ── nothing changes on an ordinary night ──
    def test_an_ordinary_night_with_a_break_is_as_before(self):
        d = date(2026, 6, 6)
        self.add(d, 0, 22, 0, "in"); self.add(d, 1, 2, 0, "out", reason="break")
        self.add(d, 1, 2, 30, "in"); self.add(d, 1, 6, 0, "out")
        self.assertEqual(self.drafts(d), [("22:00", "06:00", 30, 7.5)])

    def test_clock_shifts_are_zero_without_a_change_and_the_hour_after_it_with_one(self):
        d = MARCH
        self.add(d, 0, 22, 0, "in"); self.add(d, 1, 1, 30, "out", reason="break"); self.add(d, 1, 3, 30, "in"); self.add(d, 1, 6, 0, "out")
        events = self.db.scalars(select(ClockEvent).order_by(ClockEvent.id)).all()
        shift = clock_shifts(events)
        self.assertEqual([shift[id(e)] for e in events], [0, 0, -60, -60])
        self.assertEqual(shifts.dst_minutes(events), -60)
        self.assertEqual(clock_shifts([]), {})
        self.assertEqual(list(clock_shifts(events[:1]).values()), [0])
