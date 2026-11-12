"""T-23 / F-23: the draft hours of a shift over a clock change when the shift has a break or a package switch.

The night of 28 March 2027 has 7 hours between 22:00 and 06:00 (02:00 → 03:00 is skipped), the night of 25 October 2026 has 9
(02:00–03:00 happens twice). The draft measures every pair of clock-in / clock-out and every pause in the time that really passed:
the missing or repeated hour lies in a pair or in a pause, and the net hours are the pairs' real time — not the wall-clock
difference of the pairs, with the correction put on the whole shift (which was right only when the hour lay in a pair)."""
import unittest
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import select

from backend.models.clock import ClockEvent
from backend.models.timesheet import Timesheet
from backend.services import shifts
from backend.services.clock_drafts import _pair_events, clock_shifts, draft_from_clock
from backend.services.settlement_calc import compute_hours
from backend.tests.test_p0_site_access import TZ, SiteBase

MARCH = date(2027, 3, 27)      # Saturday: the clocks go forward on Sunday 28 March 02:00 → 03:00
OCTOBER = date(2026, 10, 24)   # Saturday: the clocks go back on Sunday 25 October 03:00 → 02:00


class DstDraftTests(SiteBase):
    def add(self, work_date, day_offset, hh, mm, clock_type, *, fold=0, reason=None, method="gps", warehouse="W1", package=None,
            declare=None, minutes=None):
        """One punch at the wall-clock time ``hh:mm`` of ``work_date`` + ``day_offset`` days; ``fold`` 1 is the second time of
        the repeated hour (winter time). The recording time (created_at, UTC) is the real instant, as the live punch stores it."""
        wall = datetime.combine(work_date + timedelta(days=day_offset), time(hh, mm))
        utc = wall.replace(tzinfo=TZ, fold=fold).astimezone(timezone.utc).replace(tzinfo=None)
        self.db.add(ClockEvent(employee_id=self.y.id, emp_name=self.y.name, work_date=work_date, clock_type=clock_type,
                               clock_time=wall.strftime("%H:%M:%S"), warehouse_code=warehouse, clock_method=method, reason=reason,
                               created_at=utc, work_package_id=package, break_declaration=declare, declared_break_minutes=minutes))
        self.db.commit()

    def drafts(self, day, warehouse=None):
        draft_from_clock(self.db, day, day)
        return [(t.start_time, t.end_time, t.break_minutes, t.hours) for t in self.db.scalars(
            select(Timesheet).where(Timesheet.employee_id == self.y.id, *([Timesheet.warehouse_code == warehouse] if warehouse else []))
            .order_by(Timesheet.id))]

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

    # ── October: the wall clock steps back inside the repeated hour (a break-in at an earlier wall time than the break-out) ──
    def test_october_a_break_across_the_step_back_is_its_real_length(self):
        d = OCTOBER
        self.add(d, 0, 22, 0, "in"); self.add(d, 1, 2, 30, "out", reason="break")               # 02:30 summer time
        self.add(d, 1, 2, 15, "in", fold=1); self.add(d, 1, 6, 0, "out")                        # 02:15 winter time: a real 45 min
        # 22:00–02:30 = 4 h 30, 02:15 (CET) – 06:00 = 3 h 45; the wall clock went back by 15 minutes, not forward by 23 h 45
        self.assertEqual(self.drafts(d), [("22:00", "06:00", 45, 8.25)])

    def test_october_a_declared_break_beats_a_shorter_clocked_one_also_across_the_step_back(self):
        d = OCTOBER
        self.add(d, 0, 22, 0, "in"); self.add(d, 1, 2, 30, "out", reason="break")
        self.add(d, 1, 2, 15, "in", fold=1); self.add(d, 1, 6, 0, "out", declare="other", minutes=60)
        self.assertEqual(self.drafts(d), [("22:00", "06:00", 60, 8.0)])

    def test_october_a_pair_inside_the_repeated_hour_is_its_real_length(self):
        d = date(2026, 10, 25)
        self.add(d, 0, 2, 30, "in"); self.add(d, 0, 2, 0, "out", fold=1)                         # 02:30 summer time → 02:00 winter time
        self.assertEqual(self.drafts(d), [("02:30", "02:00", 0, 0.5)])

    def test_october_a_package_switch_into_a_short_last_segment_after_the_step_back(self):
        d = OCTOBER
        self.add(d, 0, 22, 0, "in"); self.add(d, 1, 2, 30, "out", method="switch")
        self.add(d, 1, 2, 30, "in", method="switch"); self.add(d, 1, 2, 10, "out", fold=1)      # 02:30 (CEST) → 02:10 (CET) = 40 min
        rows = self.drafts(d)
        self.assertEqual([r[3] for r in rows], [4.5, 0.67])
        self.assertEqual([r[2] for r in rows], [0, 0])

    def test_october_the_step_back_does_not_split_the_shift(self):
        d = OCTOBER
        self.add(d, 0, 22, 0, "in"); self.add(d, 1, 2, 50, "out")                                # clock-out 02:50 summer time
        self.add(d, 1, 2, 10, "in", fold=1); self.add(d, 1, 6, 0, "out")                         # clock-in 02:10 winter time: 1 h 20 later
        events = self.db.scalars(select(ClockEvent).order_by(ClockEvent.id)).all()
        self.assertEqual([len(chunk) for chunk in shifts.split(events)], [4])                   # one shift, not 2 + 2
        self.assertEqual(shifts.local_times(events)[2].day, 25)
        self.assertEqual(shifts.dst_minutes(events), 60)

    def test_steps_back_in_repeated_hour_is_only_the_repeated_hour(self):
        step = shifts.steps_back_in_repeated_hour
        self.assertTrue(step(datetime(2026, 10, 25, 2, 30), datetime(2026, 10, 25, 2, 15)))
        self.assertTrue(step(datetime(2026, 10, 25, 2, 59), datetime(2026, 10, 25, 2, 0)))
        self.assertFalse(step(datetime(2026, 10, 25, 2, 15), datetime(2026, 10, 25, 2, 30)))        # forward
        self.assertFalse(step(datetime(2026, 10, 25, 2, 30), datetime(2026, 10, 25, 1, 59)))        # the earlier time exists once
        self.assertFalse(step(datetime(2026, 10, 25, 3, 30), datetime(2026, 10, 25, 2, 15)))        # more than an hour
        self.assertFalse(step(datetime(2027, 3, 28, 3, 30), datetime(2027, 3, 28, 2, 15)))          # March: the hour is missing, not repeated
        self.assertFalse(step(datetime(2026, 6, 6, 2, 30), datetime(2026, 6, 6, 2, 15)))            # an ordinary day: midnight passed

    def test_october_a_segment_the_declared_break_consumes_has_no_hours_also_in_the_repeated_hour(self):
        d = date(2026, 10, 25)
        self.add(d, 0, 2, 44, "in"); self.add(d, 0, 2, 14, "out", method="switch", fold=1)
        self.add(d, 0, 2, 14, "in", method="switch", fold=1); self.add(d, 0, 3, 25, "out", declare="other", minutes=90)
        # 30 min + 71 min really, 90 min declared: the break goes to the longer segment first (71), the rest to the first (19)
        self.assertEqual(self.drafts(d), [("02:44", "02:14", 19, 0.18), ("02:14", "03:25", 71, 0.0)])

    # ── March / October: breaks and declarations over the change (pay-relevant paths) ──
    def test_march_a_pause_between_two_packages_with_the_missing_hour_in_it(self):
        d = MARCH
        self.add(d, 0, 22, 0, "in", package=self.aueg.id); self.add(d, 1, 1, 30, "out", package=self.aueg.id)
        self.add(d, 1, 3, 30, "in", package=self.werk.id); self.add(d, 1, 6, 0, "out", package=self.werk.id)
        # 22:00–01:30 = 3.5 h, the pause 01:30 → 03:30 is one real hour and stays with the first segment, 03:30–06:00 = 2.5 h
        self.assertEqual(self.drafts(d), [("22:00", "03:30", 60, 3.5), ("03:30", "06:00", 0, 2.5)])

    def test_march_a_declared_break_is_taken_off_the_real_hours(self):
        d = MARCH
        self.add(d, 0, 22, 0, "in"); self.add(d, 1, 6, 0, "out", declare="yes")
        self.assertEqual(self.drafts(d), [("22:00", "06:00", 30, 6.5)])                         # 7 h really, the planned 30 min off

    def test_october_a_declared_break_over_two_packages_goes_to_the_longer_one(self):
        d = OCTOBER
        self.add(d, 0, 22, 0, "in"); self.add(d, 1, 0, 30, "out", method="switch")
        self.add(d, 1, 0, 30, "in", method="switch"); self.add(d, 1, 6, 0, "out", declare="yes")
        self.assertEqual(self.drafts(d), [("22:00", "00:30", 0, 2.5), ("00:30", "06:00", 30, 6.0)])

    def test_march_the_declared_break_goes_to_the_segment_that_is_longer_in_real_time(self):
        d = MARCH
        self.add(d, 0, 20, 30, "in"); self.add(d, 1, 1, 30, "out", method="switch")
        self.add(d, 1, 1, 30, "in", method="switch"); self.add(d, 1, 7, 0, "out", declare="other", minutes=90)
        # 20:30–01:30 is 5 h on the wall clock and 5 h really (the change is after it); 01:30–07:00 is 5 h 30 on the wall clock, 4 h 30 really
        self.assertEqual(self.drafts(d), [("20:30", "01:30", 90, 3.5), ("01:30", "07:00", 0, 4.5)])

    # ── a person at two warehouses on the night of the change ──
    def test_march_the_second_warehouse_starting_after_midnight_gets_the_change_too(self):
        d = MARCH
        self.add(d, 0, 22, 0, "in"); self.add(d, 1, 0, 30, "out")
        self.add(d, 1, 1, 0, "in", warehouse="W2"); self.add(d, 1, 5, 0, "out", warehouse="W2")
        # 01:00 CET → 05:00 CEST is 3 hours; the second warehouse's events alone carry no date, the day's do
        self.assertEqual(self.drafts(d, "W2"), [("01:00", "05:00", 0, 3.0)])
        self.assertEqual(self.drafts(d, "W1"), [("22:00", "00:30", 0, 2.5)])

    def test_october_the_second_warehouse_starting_after_midnight_gets_the_change_too(self):
        d = OCTOBER
        self.add(d, 0, 22, 0, "in"); self.add(d, 1, 0, 30, "out")
        self.add(d, 1, 1, 0, "in", warehouse="W2"); self.add(d, 1, 5, 0, "out", warehouse="W2")
        self.assertEqual(self.drafts(d, "W2"), [("01:00", "05:00", 0, 5.0)])                   # 01:00 CEST → 05:00 CET

    def test_march_a_second_warehouse_that_starts_after_the_change_has_none_in_it(self):
        d = MARCH
        self.add(d, 0, 22, 0, "in"); self.add(d, 1, 0, 30, "out")
        self.add(d, 1, 3, 30, "in", warehouse="W2"); self.add(d, 1, 6, 0, "out", warehouse="W2")
        self.assertEqual(self.drafts(d, "W2"), [("03:30", "06:00", 0, 2.5)])

    def test_october_a_second_warehouse_that_begins_after_midnight_and_steps_back_inside_the_repeated_hour(self):
        d = OCTOBER
        self.add(d, 0, 22, 0, "in"); self.add(d, 1, 0, 30, "out")
        self.add(d, 1, 2, 30, "in", warehouse="W2"); self.add(d, 1, 2, 10, "out", warehouse="W2", fold=1)   # 02:30 CEST → 02:10 CET
        self.assertEqual(self.drafts(d, "W2"), [("02:30", "02:10", 0, 0.67)])

    def test_the_note_of_a_draft_names_the_change_only_when_the_shift_crosses_it(self):
        d = MARCH
        self.add(d, 0, 22, 0, "in"); self.add(d, 1, 0, 30, "out")
        self.add(d, 1, 1, 0, "in", warehouse="W2"); self.add(d, 1, 5, 0, "out", warehouse="W2")           # crosses the change
        self.add(d, 1, 3, 30, "in", warehouse="W9"); self.add(d, 1, 6, 0, "out", warehouse="W9")          # begins after it
        draft_from_clock(self.db, d, d)
        notes = {t.warehouse_code: t.notes for t in self.db.scalars(select(Timesheet).where(Timesheet.employee_id == self.y.id))}
        self.assertNotIn("夏令时", notes["W1"])
        self.assertIn("-60 分钟", notes["W2"])
        self.assertNotIn("夏令时", notes["W9"])

    def test_pair_events_without_a_timeline_do_not_roll_a_step_back_in_the_repeated_hour_over_midnight(self):
        d = OCTOBER
        self.add(d, 0, 22, 0, "in"); self.add(d, 1, 2, 30, "out", reason="break")
        self.add(d, 1, 2, 15, "in", fold=1); self.add(d, 1, 6, 0, "out")
        events = self.db.scalars(select(ClockEvent).order_by(ClockEvent.id)).all()
        pairs = _pair_events(events)
        self.assertEqual([(a, b) for a, b, _, _ in pairs], [(22 * 60, 24 * 60 + 150), (24 * 60 + 135, 24 * 60 + 360)])   # not 1575

    def test_the_change_is_not_invented_for_a_second_warehouse_on_the_day_after_it(self):
        d = date(2027, 3, 28)                                                                    # the clocks went forward in the night before
        self.add(d, 0, 20, 0, "in"); self.add(d, 0, 23, 0, "out")
        self.add(d, 1, 0, 37, "in", warehouse="W2"); self.add(d, 1, 9, 30, "out", warehouse="W2")
        self.assertEqual(self.drafts(d, "W2"), [("00:37", "09:30", 0, 8.88)])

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


class DstTimesheetEditTests(DstDraftTests.__bases__[0]):
    """HR edits a draft over the clock change: the hours stay counted in the time that really passed (the break moves them by its
    difference; a new start or end is recomputed from the work date)."""

    def setUp(self):
        super().setUp()
        self.add = DstDraftTests.add.__get__(self)

    def draft(self, day):
        draft_from_clock(self.db, day, day)
        return self.db.scalars(select(Timesheet).where(Timesheet.employee_id == self.y.id).order_by(Timesheet.id)).first()

    def put(self, ts, **fields):
        from backend.routers import timesheets as T
        return T.update_timesheet(ts.id, T.TimesheetUpdate(**fields), self.hr, self.db)

    def night(self, day):
        self.add(day, 0, 22, 0, "in"); self.add(day, 1, 6, 0, "out")
        return self.draft(day)

    def test_march_a_new_break_moves_the_real_hours_by_its_difference(self):
        ts = self.night(MARCH)
        self.assertEqual((ts.hours, ts.break_minutes), (7.0, 0))
        self.assertEqual(self.put(ts, break_minutes=30).hours, 6.5)             # not 7.5: 8 h on the wall clock less 30 min
        self.assertEqual(self.put(ts, break_minutes=45).hours, 6.25)
        self.assertEqual(self.put(ts, break_minutes=0, arbzg_ack_reason="Pause nicht genommen").hours, 7.0)

    def test_october_a_new_break_moves_the_real_hours_by_its_difference(self):
        ts = self.night(OCTOBER)
        self.assertEqual(ts.hours, 9.0)
        self.assertEqual(self.put(ts, break_minutes=30).hours, 8.5)             # not 7.5

    def test_the_break_of_a_segment_that_begins_after_midnight_moves_its_hours_by_the_difference(self):
        d = MARCH
        self.add(d, 0, 22, 0, "in"); self.add(d, 1, 1, 0, "out", method="switch")
        self.add(d, 1, 1, 0, "in", method="switch"); self.add(d, 1, 6, 0, "out")
        draft_from_clock(self.db, d, d)
        second = self.db.scalars(select(Timesheet).where(Timesheet.employee_id == self.y.id).order_by(Timesheet.id)).all()[1]
        self.assertEqual((second.start_time, second.hours), ("01:00", 4.0))     # 01:00 CET → 06:00 CEST is 4 h really
        self.assertEqual(self.put(second, break_minutes=15, arbzg_ack_reason="kurze Pause").hours, 3.75)

    def test_a_new_start_is_recomputed_from_the_work_date_in_real_time(self):
        ts = self.night(MARCH)
        out = self.put(ts, start_time="21:00", break_minutes=30)
        self.assertEqual(out.hours, 7.5)                                         # 21:00 CET → 06:00 CEST is 8 h, less 30 min

    def test_an_ordinary_day_is_recomputed_as_before(self):
        d = date(2026, 6, 6)
        ts = self.night(d)
        self.assertEqual(ts.hours, 8.0)
        self.assertEqual(self.put(ts, break_minutes=30).hours, 7.5)
        self.assertEqual(self.put(ts, start_time="21:00", break_minutes=30).hours, 8.5)
        ts.hours = 5.0                                                          # hours that do not match the times: a new break recomputes them
        self.db.commit()
        self.assertEqual(self.put(ts, break_minutes=45, arbzg_ack_reason="Pause kürzer").hours, 8.25)

    def test_hours_given_by_hand_are_kept(self):
        ts = self.night(MARCH)
        self.assertEqual(self.put(ts, hours=6.0, break_minutes=30).hours, 6.0)


class ComputeHoursTests(unittest.TestCase):
    def test_the_work_date_makes_it_real_time_on_the_nights_of_the_change(self):
        self.assertEqual(compute_hours("22:00", "06:00", 0), 8.0)                       # without a date: the wall clock
        self.assertEqual(compute_hours("22:00", "06:00", 0, MARCH), 7.0)
        self.assertEqual(compute_hours("22:00", "06:00", 30, MARCH), 6.5)
        self.assertEqual(compute_hours("22:00", "06:00", 0, OCTOBER), 9.0)
        self.assertEqual(compute_hours("22:00", "06:00", 30, OCTOBER), 8.5)
        self.assertEqual(compute_hours("22:00", "06:00", 0, date(2026, 6, 6)), 8.0)     # an ordinary day
        self.assertEqual(compute_hours("22:00", "06:00", 0, date(2027, 3, 26)), 8.0)    # the Friday before: no change in the shift
        self.assertEqual(compute_hours("08:00", "16:00", 30, MARCH), 7.5)               # a day shift on the Saturday: nothing in it
        self.assertEqual(compute_hours("08:00", "08:00", 0, MARCH), 0.0)                # identical times stay an entry error

    def test_spans_clock_change(self):
        self.assertEqual([shifts.spans_clock_change(d) for d in (date(2027, 3, 26), MARCH, date(2027, 3, 28), date(2027, 3, 29))],
                         [False, True, True, False])
        self.assertEqual([shifts.spans_clock_change(d) for d in (date(2026, 10, 23), OCTOBER, date(2026, 10, 25), date(2026, 10, 26))],
                         [False, True, True, False])
