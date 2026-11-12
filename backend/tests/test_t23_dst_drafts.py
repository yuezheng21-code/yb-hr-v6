"""T-23 / F-23: the draft hours of a shift over a clock change when the shift has a break or a package switch.

The night of 28 March 2027 has 7 hours between 22:00 and 06:00 (02:00 → 03:00 is skipped), the night of 25 October 2026 has 9
(02:00–03:00 happens twice). The draft measures every pair of clock-in / clock-out and every pause in the time that really passed:
the missing or repeated hour lies in a pair or in a pause, and the net hours are the pairs' real time — not the wall-clock
difference of the pairs, with the correction put on the whole shift (which was right only when the hour lay in a pair)."""
import random
import unittest
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import select

from backend.models.clock import ClockEvent
from backend.models.timesheet import Timesheet
from backend.services import shifts
from backend.services.clock_drafts import _pair_events, clock_shifts, draft_from_clock
from backend.services.settlement_calc import calc_shift_bonus_rate, compute_hours
from backend.tests.test_p0_site_access import TZ, SiteBase
from backend.tests.test_p0r3_clock_lane import TwoPackagesBase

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
        return self.db.scalars(select(Timesheet).where(Timesheet.employee_id == self.y.id, Timesheet.work_date == day)
                               .order_by(Timesheet.id)).first()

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

    # ── review 6: a segment that begins after midnight, edited (start / end), also twice; a draft with no hours; the floor ──
    def switch_night(self, day, hh, mm):
        """22:00 in, a package switch at ``hh:mm`` after midnight, 06:00 out: the drafts, in order."""
        self.add(day, 0, 22, 0, "in"); self.add(day, 1, hh, mm, "out", method="switch")
        self.add(day, 1, hh, mm, "in", method="switch"); self.add(day, 1, 6, 0, "out")
        draft_from_clock(self.db, day, day)
        return self.db.scalars(select(Timesheet).where(Timesheet.employee_id == self.y.id).order_by(Timesheet.id)).all()

    def edit(self, ts, **fields):
        return self.put(ts, arbzg_ack_reason="Test", **fields)

    def test_october_a_new_end_or_start_of_a_segment_after_midnight_is_counted_from_the_day_it_began_on(self):
        first, second = self.switch_night(OCTOBER, 0, 30)
        self.assertEqual((first.hours, second.start_time, second.hours), (2.5, "00:30", 6.5))
        self.assertEqual(self.edit(second, end_time="06:30").hours, 7.0)         # 00:30 CEST → 06:30 CET; later is longer, not shorter
        self.assertEqual(self.edit(second, start_time="01:30").hours, 6.0)       # 01:30 CEST → 06:30 CET
        self.assertEqual(self.edit(second, end_time="05:00").hours, 4.5)         # edited a second time: still known to begin after midnight
        self.assertEqual(self.edit(second, start_time="01:00", end_time="05:00").hours, 5.0)
        self.assertEqual(self.edit(second, break_minutes=15).hours, 4.75)
        self.assertEqual(self.edit(first, end_time="01:00").hours, 3.0)          # the first segment began on the work date: as before

    def test_march_a_new_end_or_start_of_a_segment_after_midnight_is_counted_from_the_day_it_began_on(self):
        first, second = self.switch_night(MARCH, 1, 0)
        self.assertEqual((first.hours, second.hours), (3.0, 4.0))
        self.assertEqual(self.edit(second, end_time="06:30").hours, 4.5)         # 01:00 CET → 06:30 CEST; not 5.5
        self.assertEqual(self.edit(second, start_time="01:30", break_minutes=15).hours, 3.75)   # 01:30 CET → 06:30 CEST is 4 h
        self.assertEqual(self.edit(second, end_time="06:00").hours, 3.25)

    def test_a_segment_after_midnight_on_a_day_without_a_change_is_as_before(self):
        d = date(2026, 6, 6)
        first, second = self.switch_night(d, 1, 0)
        self.assertEqual((second.start_time, second.hours), ("01:00", 5.0))
        self.assertEqual(self.edit(second, end_time="06:30").hours, 5.5)
        self.assertEqual(self.edit(second, start_time="02:00").hours, 4.5)

    def test_the_second_warehouse_on_the_sunday_of_the_change_is_not_taken_for_a_segment_after_midnight(self):
        d = date(2026, 10, 25)                                                    # Sunday: W1 01:00 → 04:00 (the clock goes back), W2 08:00
        self.add(d, 0, 1, 0, "in"); self.add(d, 0, 4, 0, "out")
        self.add(d, 0, 8, 0, "in", warehouse="W2"); self.add(d, 0, 12, 0, "out", warehouse="W2")
        draft_from_clock(self.db, d, d)
        w1, w2 = self.db.scalars(select(Timesheet).where(Timesheet.employee_id == self.y.id).order_by(Timesheet.id)).all()
        self.assertEqual((w1.warehouse_code, w1.hours, w2.hours), ("W1", 4.0, 4.0))
        self.assertEqual(self.edit(w1, end_time="04:30").hours, 4.5)
        self.assertEqual(self.edit(w2, end_time="12:30").hours, 4.5)

    def test_the_start_day_follows_the_drafts_and_the_punches_and_falls_back_to_the_start_time(self):
        from backend.services.clock_drafts import segment_start_day
        first, second = self.switch_night(OCTOBER, 0, 30)
        self.assertEqual((segment_start_day(self.db, first), segment_start_day(self.db, second)), (0, 1))
        self.edit(second, start_time="01:30")
        self.assertEqual(segment_start_day(self.db, second, "00:30"), 1)
        self.db.delete(first)                                                     # the drafts no longer match the segments
        self.db.commit()
        self.assertEqual(segment_start_day(self.db, second, "00:30"), 1)          # the segment that began at the old start
        self.assertEqual(segment_start_day(self.db, second, "01:30"), 0)          # a start that is none of the punches': from the work date
        self.assertEqual(segment_start_day(self.db, second), 0)
        manual = Timesheet(ts_no="T-MAN", employee_id=self.y.id, emp_no="Y1", emp_name="Y", work_date=OCTOBER, warehouse_code="W1",
                           start_time="01:00", end_time="05:00", origin="manual")
        self.assertEqual(segment_start_day(self.db, manual, "00:30"), 0)         # not a draft from the punches

    def zero_hours_draft(self):
        d = MARCH
        self.add(d, 0, 23, 30, "in"); self.add(d, 1, 0, 0, "out")
        self.add(d, 1, 1, 30, "in", method="switch"); self.add(d, 1, 3, 30, "out", declare="other", minutes=150)
        draft_from_clock(self.db, d, d)
        first, second = self.db.scalars(select(Timesheet).where(Timesheet.employee_id == self.y.id).order_by(Timesheet.id)).all()
        self.assertEqual((second.start_time, second.end_time, second.break_minutes, second.hours, second.amount_total),
                         ("01:30", "03:30", 60, 0.0, 0.0))                       # 01:30 CET → 03:30 CEST is one hour, all of it break
        return second

    def test_a_draft_the_break_consumed_whole_keeps_no_hours_when_only_its_notes_change(self):
        second = self.zero_hours_draft()
        out = self.put(second, notes="geprüft")
        self.assertEqual((out.hours, out.amount_hourly, out.amount_total, out.notes), (0.0, 0.0, 0.0, "geprüft"))

    def test_a_break_change_on_a_draft_with_no_hours_counts_from_the_times_in_real_time(self):
        second = self.zero_hours_draft()
        self.assertEqual(self.edit(second, break_minutes=30).hours, 0.5)         # one real hour less 30 minutes, not 1.5
        self.assertEqual(self.edit(second, break_minutes=500).hours, 0.0)        # more break than work: none, never negative

    def test_a_break_larger_than_the_hours_of_a_draft_leaves_none(self):
        ts = self.night(MARCH)
        out = self.edit(ts, break_minutes=500)
        self.assertEqual((out.hours, out.amount_hourly, out.amount_total), (0.0, 0.0, 0.0))

    def test_the_hours_after_a_break_change_are_rounded_to_hundredths(self):
        self.add(OCTOBER, 0, 22, 0, "in"); self.add(OCTOBER, 1, 5, 50, "out")
        ts = self.draft(OCTOBER)
        self.assertEqual(ts.hours, 8.83)                                          # 7 h 50 on the wall clock, +1 h
        self.assertEqual(self.edit(ts, break_minutes=7).hours, 8.71)              # 8.7133… rounded

    def test_hours_that_are_zero_with_a_break_taken_back_are_counted_from_the_times_not_from_nothing(self):
        ts = self.night(MARCH)
        self.assertEqual(self.edit(ts, break_minutes=30).hours, 6.5)
        ts.hours = 0.0                                                            # the stored hours are gone: the times decide
        self.db.commit()
        self.assertEqual(self.edit(ts, break_minutes=0).hours, 7.0)               # not 0.0 + 30 minutes

    def test_the_october_draft_names_the_hour_it_gained(self):
        ts = self.night(OCTOBER)
        self.assertIn("（+60 分钟）", ts.notes)
        self.assertIn("（-60 分钟）", self.night_note(MARCH))

    def night_note(self, day):
        self.add(day, 0, 22, 0, "in"); self.add(day, 1, 6, 0, "out")
        return self.draft(day).notes

    def test_a_pair_inside_the_repeated_hour_stays_that_short_when_its_start_is_edited(self):
        d = date(2026, 10, 25)
        self.add(d, 0, 2, 30, "in"); self.add(d, 0, 2, 0, "out", fold=1)          # 02:30 CEST → 02:00 CET
        ts = self.draft(d)
        self.assertEqual((ts.start_time, ts.end_time, ts.hours), ("02:30", "02:00", 0.5))
        out = self.put(ts, start_time="02:20")
        self.assertEqual(out.hours, 0.67)                                          # not 24.67 h
        self.assertNotIn("daily_max", out.arbzg_flags or "")                       # and no ArbZG error for it (a Sunday note stays)
        self.assertEqual(self.put(ts, break_minutes=10).hours, 0.5)

    def test_the_second_warehouse_that_begins_after_midnight_is_edited_from_the_day_it_began_on(self):
        d = OCTOBER
        self.add(d, 0, 22, 0, "in"); self.add(d, 1, 0, 30, "out")
        self.add(d, 1, 1, 0, "in", warehouse="W2"); self.add(d, 1, 6, 0, "out", warehouse="W2")
        draft_from_clock(self.db, d, d)
        w1, w2 = self.db.scalars(select(Timesheet).where(Timesheet.employee_id == self.y.id).order_by(Timesheet.id)).all()
        self.assertEqual((w1.warehouse_code, w2.warehouse_code, w2.hours), ("W1", "W2", 6.0))   # 01:00 CEST → 06:00 CET
        self.assertEqual(self.edit(w2, end_time="06:30").hours, 6.5)
        self.assertEqual(self.edit(w2, start_time="01:30").hours, 6.0)

    def test_a_note_on_a_draft_with_no_hours_gives_it_none_also_when_its_day_is_not_known_any_more(self):
        second = self.zero_hours_draft()
        second.start_time = "01:45"                                               # hand-edited before: no longer a start of the punches
        self.db.delete(self.db.scalars(select(Timesheet).where(Timesheet.id != second.id)).first())
        self.db.commit()
        out = self.put(second, notes="geprüft")
        self.assertEqual((out.hours, out.amount_total), (0.0, 0.0))               # counted again from the times it would have 0.75 h

    def test_hours_given_as_zero_are_counted_again_from_the_times(self):
        ts = self.night(MARCH)
        self.assertEqual(self.edit(ts, hours=0.0).hours, 7.0)

    def test_a_row_entered_by_hand_with_no_hours_is_counted_from_its_times_on_any_edit(self):
        manual = Timesheet(ts_no="T-HAND", employee_id=self.y.id, emp_no=self.y.emp_no, emp_name=self.y.name, work_date=date(2026, 6, 6),
                           warehouse_code="W1", start_time="08:00", end_time="16:00", hours=0.0, origin="manual",
                           settlement_type="hourly", base_rate=14.0, approval_status="draft")
        self.db.add(manual)
        self.db.commit()
        self.assertEqual(self.edit(manual, notes="nachgetragen").hours, 8.0)

    def test_the_bonus_of_a_segment_after_midnight_is_weighted_from_the_day_it_began_on(self):
        d = OCTOBER
        self.add(d, 0, 22, 0, "in"); self.add(d, 1, 1, 0, "out", method="switch")
        self.add(d, 1, 1, 0, "in", method="switch"); self.add(d, 1, 8, 0, "out")
        draft_from_clock(self.db, d, d)
        first, second = self.db.scalars(select(Timesheet).where(Timesheet.employee_id == self.y.id).order_by(Timesheet.id)).all()
        self.assertEqual(second.hours, 8.0)                                       # 01:00 CEST → 08:00 CET
        self.assertEqual(second.amount_bonus, round(second.amount_hourly * 0.6875, 2))      # 6 h ×0.75, 2 h ×0.5 of 8
        edited = self.edit(second, end_time="08:30")
        self.assertEqual(edited.hours, 8.5)
        self.assertEqual(edited.amount_bonus, round(edited.amount_hourly * 0.6765, 2))      # 6 h ×0.75, 2.5 h ×0.5 of 8.5

    # ── the bonus rate of the draft follows the hours that are paid ──
    def test_the_night_and_weekend_bonus_of_a_draft_counts_the_hours_that_really_passed(self):
        self.add(OCTOBER, 0, 18, 0, "in"); self.add(OCTOBER, 1, 3, 0, "out")      # 18:00 Saturday → 03:00 Sunday (CET): 10 hours
        ts = self.draft(OCTOBER)
        self.assertEqual(ts.hours, 10.0)
        self.assertEqual(ts.amount_bonus, round(ts.amount_hourly * 0.65, 2))      # 4 h ×0.5, 2 h ×0.75, 4 h ×0.75 of 10
        d = MARCH
        self.add(d, 0, 18, 0, "in"); self.add(d, 1, 4, 0, "out")                  # 18:00 → 04:00 over the missing hour: 9 hours
        march = self.draft(d)
        self.assertEqual(march.hours, 9.0)
        self.assertEqual(march.amount_bonus, round(march.amount_hourly * 0.6389, 2))   # 2 + 1.5 + 2.25 weighted hours of 9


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

    def test_a_step_back_inside_the_repeated_hour_is_a_short_pair_not_a_day(self):
        sunday = date(2026, 10, 25)
        self.assertEqual(compute_hours("02:30", "02:00", 0, sunday), 0.5)
        self.assertEqual(compute_hours("02:20", "02:00", 0, sunday), 0.67)
        self.assertEqual(compute_hours("02:30", "02:10", 0, sunday), 0.67)
        self.assertEqual(compute_hours("02:59", "02:00", 0, sunday), 0.02)
        self.assertEqual(compute_hours("02:30", "02:00", 10, sunday), 0.33)
        self.assertEqual(compute_hours("02:30", "02:00", 60, sunday), 0.0)             # a break longer than the pair: none, never negative
        self.assertEqual(compute_hours("02:30", "02:10", 0, OCTOBER, 1), 0.67)       # the same pair in the second half of the Saturday night
        self.assertEqual(compute_hours("03:30", "02:45", 0, sunday), 23.25)          # a start that exists once is no pair: as before
        self.assertEqual(compute_hours("22:00", "06:00", 0, OCTOBER), 9.0)
        self.assertEqual(compute_hours("02:30", "02:00", 0), 23.5)                    # without a date: the wall clock
        self.assertEqual(compute_hours("02:30", "02:00", 0, date(2026, 6, 7)), 23.5)  # an ordinary day

    def test_a_segment_after_midnight_is_counted_from_the_day_after(self):
        self.assertEqual(compute_hours("01:30", "06:00", 0, OCTOBER), 4.5)           # read on the work date: the wall clock
        self.assertEqual(compute_hours("01:30", "06:00", 0, OCTOBER, 1), 5.5)        # 01:30 CEST → 06:00 CET
        self.assertEqual(compute_hours("01:30", "06:00", 0, MARCH, 1), 3.5)          # 01:30 CET → 06:00 CEST
        self.assertEqual(compute_hours("01:30", "06:00", 0, date(2026, 6, 6), 1), 4.5)
        self.assertEqual(compute_hours("01:30", "06:00", 15, OCTOBER, 1), 5.25)

    def test_repeated_hour_minutes(self):
        t = lambda h, m: datetime(2026, 10, 25, h, m)
        self.assertEqual(shifts.repeated_hour_minutes(t(2, 30), t(2, 10)), 40)
        self.assertEqual(shifts.repeated_hour_minutes(t(2, 59), t(2, 0)), 1)
        self.assertIsNone(shifts.repeated_hour_minutes(t(3, 30), t(2, 45)))          # the start exists once: no pair
        self.assertIsNone(shifts.repeated_hour_minutes(t(2, 10), t(2, 30)))          # no step back
        self.assertIsNone(shifts.repeated_hour_minutes(datetime(2026, 10, 24, 2, 30), datetime(2026, 10, 24, 2, 10)))   # not the day
        self.assertIsNone(shifts.repeated_hour_minutes(datetime(2027, 3, 28, 3, 30), datetime(2027, 3, 28, 3, 10)))     # March: no repeat

    def test_spans_clock_change(self):
        self.assertEqual([shifts.spans_clock_change(d) for d in (date(2027, 3, 26), MARCH, date(2027, 3, 28), date(2027, 3, 29))],
                         [False, True, True, False])
        self.assertEqual([shifts.spans_clock_change(d) for d in (date(2026, 10, 23), OCTOBER, date(2026, 10, 25), date(2026, 10, 26))],
                         [False, True, True, False])


def _minute_by_minute_rate(first: datetime, last: datetime) -> float:
    """Independent of the product code: the bonus rate of a shift from the wall time ``first`` to ``last`` (naive Berlin), minute by
    minute along the UTC timeline, each minute read on the local clock — night 22:00–06:00 +25 %, Saturday / Sunday +50 %."""
    begin = first.replace(tzinfo=TZ).astimezone(timezone.utc)
    end = last.replace(tzinfo=TZ).astimezone(timezone.utc)
    total = int((end - begin).total_seconds() // 60)
    weighted = 0.0
    for k in range(total):
        local = (begin + timedelta(minutes=k)).astimezone(TZ)
        weighted += (0.25 if (local.hour < 6 or local.hour >= 22) else 0.0) + (0.5 if local.weekday() >= 5 else 0.0)
    return weighted / total


class BonusRateTests(unittest.TestCase):
    """The night / weekend rate of a shift over a clock change is weighted by the minutes that really pass, as the hours are."""

    def test_the_rate_of_a_mixed_shift_over_the_change_is_the_one_of_the_hours_that_are_paid(self):
        self.assertEqual(calc_shift_bonus_rate(OCTOBER, "18:00", "03:00"), 0.65)          # 4 h ×0.5, 2 h ×0.75, 4 h ×0.75 of 10
        self.assertEqual(calc_shift_bonus_rate(MARCH, "18:00", "04:00"), 0.6389)          # 4 h ×0.5, 2 h ×0.75, 3 h ×0.75 of 9
        self.assertEqual(calc_shift_bonus_rate(OCTOBER, "22:00", "06:00"), 0.75)          # a pure night shift is the same either way
        self.assertEqual(calc_shift_bonus_rate(MARCH, "22:00", "06:00"), 0.75)
        self.assertEqual(calc_shift_bonus_rate(OCTOBER, "01:00", "08:00", start_day=1), 0.6875)   # 6 h ×0.75, 2 h ×0.5 of 8
        self.assertEqual(calc_shift_bonus_rate(OCTOBER, "01:00", "08:00", start_day=0), 0.6786)   # read on the work date: no repeated hour in it

    def test_an_ordinary_date_is_weighted_on_the_wall_clock_as_before(self):
        for d in (date(2026, 6, 5), date(2026, 6, 6), date(2026, 10, 23), date(2026, 10, 26)):
            self.assertEqual(calc_shift_bonus_rate(d, "18:00", "03:00"), calc_shift_bonus_rate(d, "18:00", "03:00", start_day=0))
        self.assertEqual(calc_shift_bonus_rate(date(2026, 6, 6), "18:00", "03:00"), 0.6389)    # 9 h: 4×0.5, 2×0.75, 3×0.75

    def test_a_time_in_the_skipped_hour_falls_back_to_the_wall_clock(self):
        sunday = date(2027, 3, 28)
        self.assertEqual(calc_shift_bonus_rate(sunday, "02:54", "03:39"), 0.75)         # no positive span in real time

    def test_the_rate_agrees_with_a_minute_by_minute_count_over_the_nights_of_the_change(self):
        rng = random.Random(23)
        days = [OCTOBER, date(2026, 10, 25), MARCH, date(2027, 3, 28)]
        checked = 0
        while checked < 400:
            day = rng.choice(days)
            start = rng.randrange(0, 24 * 60)
            length = rng.randrange(30, 14 * 60)
            end = start + length
            wall = lambda m: datetime.combine(day, time(0, 0)) + timedelta(minutes=m)
            if any(120 <= (m % 1440) < 180 and wall(m).date() in (date(2026, 10, 25), date(2027, 3, 28)) for m in (start, end)):
                continue                                                                  # a time in the repeated / skipped hour is ambiguous
            first, last = wall(start), wall(end)
            expected = _minute_by_minute_rate(first, last)
            got = calc_shift_bonus_rate(day, first.strftime("%H:%M"), last.strftime("%H:%M"))
            # the weekday is the work date's for the whole shift beyond midnight, as for every other night
            self.assertAlmostEqual(got, expected, places=3, msg=f"{day} {first:%H:%M}-{last:%H:%M}")
            checked += 1


class TwoClientsOnTheNightOfTheChange(TwoPackagesBase):
    def test_a_pair_at_the_second_warehouse_that_steps_back_in_the_repeated_hour_is_forty_minutes(self):
        """The report measured the second warehouse's events alone: 02:30 CEST → 02:10 CET read as 23 h 40."""
        from backend.routers import clock as C
        from backend.models.user import User
        day = OCTOBER

        def punch(code, offset, hh, mm, kind, fold=0, package=None):
            wall = datetime.combine(day + timedelta(days=offset), time(hh, mm))
            utc = wall.replace(tzinfo=TZ, fold=fold).astimezone(timezone.utc).replace(tzinfo=None)
            self.db.add(ClockEvent(employee_id=self.v.id, emp_name=self.v.name, work_date=day, clock_type=kind,
                                   clock_time=wall.strftime("%H:%M:%S"), warehouse_code=code, clock_method="gps", created_at=utc,
                                   work_package_id=package))
            self.db.commit()
        punch("W1", 0, 22, 0, "in"); punch("W1", 1, 0, 30, "out")
        punch("W2", 1, 2, 30, "in", package=self.werk_a.id); punch("W2", 1, 2, 10, "out", fold=1, package=self.werk_a.id)
        ops = User(username="ops", password_hash="x", display_name="Ops", role="operations_director", is_active=True)
        self.db.add(ops)
        self.db.commit()
        out = C.two_clients(day=day, user=ops, db=self.db)
        row = [r for r in out["rows"] if r["warehouse_code"] == "W2"][0]
        self.assertEqual([(c["packages"][0]["package_no"], c["clocked_hours"]) for c in row["clients"]],
                         [("A-WERK", 0.67), ("B-DIENST", 0.0)])
