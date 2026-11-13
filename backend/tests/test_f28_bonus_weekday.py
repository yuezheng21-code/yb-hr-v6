"""F-28: the weekend bonus of a segment that begins after midnight (a package switch, a second warehouse in the second half of a
night shift) is that of the calendar day it lies on, as when the same night is booked as one shift — and the saved drafts that
carry the other reading can be listed for payroll (services/bonus_audit.py, GET /timesheets/bonus-differences).

A Sunday night's second half is Monday (no weekend bonus), a Friday night's is Saturday (weekend bonus). Before, both took the
weekday of the work date for their whole length: +50 % too much on Sunday nights, +50 % too little on Friday nights."""
import random
import unittest
from datetime import date, datetime, time, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import select

from backend.models.clock import ClockEvent
from backend.models.timesheet import Timesheet
from backend.routers import timesheets as T
from backend.services import bonus_audit
from backend.services.access import business_date
from backend.services.clock_drafts import draft_from_clock, segment_start_day
from backend.services.settlement_calc import calc_shift_bonus_rate
from backend.tests.test_p0_site_access import TZ, SiteBase

SUNDAY = date(2026, 6, 7)      # an ordinary Sunday: no clock change anywhere near
FRIDAY = date(2026, 6, 5)
SATURDAY = date(2026, 6, 6)


class BonusRateTests(unittest.TestCase):
    def test_the_second_half_of_a_night_is_on_the_day_after_the_work_date(self):
        self.assertEqual(calc_shift_bonus_rate(SUNDAY, "01:00", "06:00", start_day=1), 0.25)    # Monday: night only
        self.assertEqual(calc_shift_bonus_rate(FRIDAY, "01:00", "06:00", start_day=1), 0.75)    # Saturday: night + weekend
        self.assertEqual(calc_shift_bonus_rate(SATURDAY, "01:00", "06:00", start_day=1), 0.75)  # Sunday: night + weekend
        self.assertEqual(calc_shift_bonus_rate(date(2026, 6, 8), "01:00", "06:00", start_day=1), 0.25)   # Tuesday
        self.assertEqual(calc_shift_bonus_rate(SUNDAY, "01:00", "06:00"), 0.75)                 # read on the work date: start_day 0

    def test_the_second_half_of_a_sunday_night_on_the_day_of_a_clock_change_is_monday_too(self):
        october, march = date(2026, 10, 25), date(2027, 3, 28)           # the Sunday the clocks change: the real-time path
        self.assertEqual(calc_shift_bonus_rate(october, "01:00", "06:00", start_day=1), 0.25)    # Monday 26 October, no change in it
        self.assertEqual(calc_shift_bonus_rate(march, "03:30", "08:00", start_day=1), 0.1389)    # Monday 29 March: 2.5 h night of 4.5 h
        self.assertEqual(calc_shift_bonus_rate(date(2026, 10, 24), "01:00", "06:00", start_day=1), 0.75)   # Saturday night → Sunday 25 October

    def test_the_first_half_and_a_whole_night_are_as_before(self):
        self.assertEqual(calc_shift_bonus_rate(SUNDAY, "22:00", "01:00"), 0.5833)               # 2 h Sunday night, 1 h Monday night
        self.assertEqual(calc_shift_bonus_rate(SUNDAY, "22:00", "06:00"), 0.375)
        self.assertEqual(calc_shift_bonus_rate(FRIDAY, "22:00", "06:00"), 0.625)
        self.assertEqual(calc_shift_bonus_rate(SUNDAY, "08:00", "16:00"), 0.5)                  # a day shift

    def test_the_two_halves_of_a_night_pay_what_the_whole_night_pays(self):
        rng = random.Random(28)
        for _ in range(600):
            day = date(2026, 6, 1) + timedelta(days=rng.randrange(0, 60))       # ordinary dates (June / July 2026)
            start = rng.randrange(14 * 60, 24 * 60)                              # begins in the afternoon or evening
            cut = rng.randrange(1, 8 * 60)                                       # the switch after midnight
            end = cut + rng.randrange(1, min(10 * 60, start - cut))              # ends later the same morning, before the start time of day
            hm = lambda m: f"{(m // 60) % 24:02d}:{m % 60:02d}"
            whole = calc_shift_bonus_rate(day, hm(start), hm(end))
            first = calc_shift_bonus_rate(day, hm(start), hm(cut))
            second = calc_shift_bonus_rate(day, hm(cut), hm(end), start_day=1)
            # the whole night crosses midnight once: first half = (cut + 1440 - start) minutes, second half = (end - cut)
            first_len, second_len = cut + 1440 - start, end - cut
            self.assertEqual(first_len + second_len, end + 1440 - start)
            self.assertAlmostEqual(whole * (first_len + second_len), first * first_len + second * second_len, delta=0.2,
                                   msg=f"{day} {hm(start)} {hm(cut)} {hm(end)}")


class SegmentDraftTests(SiteBase):
    def add(self, work_date, day_offset, hh, mm, clock_type, *, method="gps", warehouse="W1"):
        wall = datetime.combine(work_date + timedelta(days=day_offset), time(hh, mm))
        utc = wall.replace(tzinfo=TZ).astimezone(timezone.utc).replace(tzinfo=None)
        self.db.add(ClockEvent(employee_id=self.y.id, emp_name=self.y.name, work_date=work_date, clock_type=clock_type,
                               clock_time=wall.strftime("%H:%M:%S"), warehouse_code=warehouse, clock_method=method, created_at=utc))
        self.db.commit()

    def night(self, day, switch=(1, 0), end=(6, 0)):
        self.add(day, 0, 22, 0, "in"); self.add(day, 1, *switch, "out", method="switch")
        self.add(day, 1, *switch, "in", method="switch"); self.add(day, 1, *end, "out")
        draft_from_clock(self.db, day, day)
        return self.db.scalars(select(Timesheet).where(Timesheet.employee_id == self.y.id, Timesheet.work_date == day).order_by(Timesheet.id)).all()

    def put(self, ts, **fields):
        return T.update_timesheet(ts.id, T.TimesheetUpdate(arbzg_ack_reason="Test", **fields), self.hr, self.db)

    def test_a_sunday_nights_second_half_gets_no_weekend_bonus(self):
        first, second = self.night(SUNDAY)
        self.assertEqual((first.hours, second.hours), (3.0, 5.0))
        self.assertEqual(first.amount_bonus, round(first.amount_hourly * 0.5833, 2))
        self.assertEqual(second.amount_bonus, round(second.amount_hourly * 0.25, 2))       # Monday 01:00–06:00: night only

    def test_a_fridays_second_half_gets_the_weekend_bonus(self):
        first, second = self.night(FRIDAY)
        self.assertEqual(first.amount_bonus, round(first.amount_hourly * 0.4167, 2))        # Friday 22:00–24:00 night, Saturday 00:00–01:00 night + weekend
        self.assertEqual(second.amount_bonus, round(second.amount_hourly * 0.75, 2))        # Saturday 01:00–06:00: night + weekend

    def test_the_halves_add_up_to_the_whole_night(self):
        first, second = self.night(SUNDAY)
        whole = calc_shift_bonus_rate(SUNDAY, "22:00", "06:00")
        rate = first.base_rate
        self.assertAlmostEqual(first.amount_bonus + second.amount_bonus, round(8 * rate * whole, 2), delta=0.03)

    def test_a_second_warehouse_that_begins_after_midnight_is_on_the_day_after(self):
        self.add(SUNDAY, 0, 22, 0, "in"); self.add(SUNDAY, 1, 0, 30, "out")
        self.add(SUNDAY, 1, 2, 0, "in", warehouse="W2"); self.add(SUNDAY, 1, 6, 0, "out", warehouse="W2")
        draft_from_clock(self.db, SUNDAY, SUNDAY)
        w2 = self.db.scalars(select(Timesheet).where(Timesheet.employee_id == self.y.id, Timesheet.warehouse_code == "W2")).one()
        self.assertEqual(w2.amount_bonus, round(w2.amount_hourly * 0.25, 2))

    def test_an_edit_of_the_second_half_keeps_the_day_it_is_on(self):
        first, second = self.night(SUNDAY)
        self.assertEqual(segment_start_day(self.db, second), 1)
        out = self.put(second, end_time="07:00")
        self.assertEqual(out.hours, 6.0)
        self.assertEqual(out.amount_bonus, round(out.amount_hourly * 0.2083, 2))             # 5 h night, 1 h day, all Monday
        out = self.put(second, notes="geprüft")
        self.assertEqual(out.amount_bonus, round(out.amount_hourly * 0.2083, 2))
        self.assertEqual(self.put(first, end_time="00:30").amount_bonus, round(first.amount_hourly * calc_shift_bonus_rate(SUNDAY, "22:00", "00:30"), 2))

    def test_a_row_entered_by_hand_is_read_on_its_work_date_as_before(self):
        row = Timesheet(ts_no="T-HAND", employee_id=self.y.id, emp_no="Y1", emp_name="Y", work_date=SUNDAY, warehouse_code="W1",
                        start_time="01:00", end_time="06:00", hours=0.0, origin="manual", settlement_type="hourly", base_rate=14.0,
                        approval_status="draft")
        self.db.add(row)
        self.db.commit()
        self.assertEqual(segment_start_day(self.db, row), 0)
        self.assertEqual(self.put(row, notes="x").amount_bonus, round(row.amount_hourly * 0.75, 2))

    # ── the list for payroll ──
    def legacy_rows(self):
        """A Sunday night and a Friday night saved the way they were before the fix: the weekday of the work date."""
        s1, s2 = self.night(SUNDAY)
        f1, f2 = self.night(FRIDAY)
        s2.amount_bonus = round(s2.amount_hourly * 0.75, 2)
        f2.amount_bonus = round(f2.amount_hourly * 0.25, 2)
        self.db.commit()
        return s1, s2, f1, f2

    def listed(self, user=None, **kw):
        return T.bonus_differences_list(date_from=kw.get("date_from", FRIDAY - timedelta(days=3)), date_to=kw.get("date_to", SUNDAY + timedelta(days=3)),
                                        user=user or self.hr, db=self.db)

    def test_the_list_names_the_rows_that_carry_the_old_reading(self):
        s1, s2, f1, f2 = self.legacy_rows()
        rows = {r["ts_no"]: r for r in self.listed()}
        self.assertEqual(sorted(rows), sorted([s2.ts_no, f2.ts_no]))
        over, under = rows[s2.ts_no], rows[f2.ts_no]
        self.assertEqual((over["reason"], over["action"]), (bonus_audit.SEGMENT, bonus_audit.RESAVE))
        self.assertEqual(over["difference"], round(round(s2.amount_hourly * 0.25, 2) - round(s2.amount_hourly * 0.75, 2), 2))   # paid too much: negative
        self.assertGreater(under["difference"], 0)                                                                       # paid too little
        self.assertEqual((under["stored_bonus"], under["correct_bonus"]), (round(f2.amount_hourly * 0.25, 2), round(f2.amount_hourly * 0.75, 2)))

    def test_saving_a_listed_draft_again_corrects_it_and_a_booked_row_is_only_named(self):
        s1, s2, f1, f2 = self.legacy_rows()
        f2.approval_status, f2.paid_period = "booked", "2026-06"
        self.db.commit()
        rows = {r["ts_no"]: r for r in self.listed()}
        self.assertEqual(rows[f2.ts_no]["action"], bonus_audit.NEXT_PERIOD)
        self.assertEqual(rows[f2.ts_no]["paid_period"], "2026-06")
        self.put(s2, notes="neu gespeichert")
        self.assertEqual([r["ts_no"] for r in self.listed()], [f2.ts_no])                  # the draft is right now, the booked row stays listed
        self.assertEqual(f2.amount_bonus, round(f2.amount_hourly * 0.25, 2))                 # and was not changed by listing it

    def test_a_fridays_second_half_after_6_that_got_no_bonus_at_all_is_listed(self):
        f1, f2 = self.night(FRIDAY, switch=(6, 30), end=(8, 0))                                  # 06:30–08:00 is Saturday morning: weekend, no night
        self.assertEqual(f2.amount_bonus, round(f2.amount_hourly * 0.5, 2))
        f2.amount_bonus = 0.0                                                                     # as the old rule saved it
        self.db.commit()
        rows = {r["ts_no"]: r for r in self.listed()}
        self.assertEqual(list(rows), [f2.ts_no])
        self.assertEqual((rows[f2.ts_no]["stored_bonus"], rows[f2.ts_no]["correct_bonus"]), (0.0, round(f2.amount_hourly * 0.5, 2)))

    def test_only_the_nights_that_can_differ_are_looked_at(self):
        for day in (date(2026, 6, 1), date(2026, 6, 2), date(2026, 6, 3), date(2026, 6, 4), SATURDAY):            # Monday to Thursday and Saturday
            rows = self.night(day)
            for row in rows:
                row.amount_bonus = 99.0                                                           # wrong on purpose: the rule is not asked
            self.db.commit()
        self.assertEqual(self.listed(date_from=date(2026, 6, 1), date_to=date(2026, 6, 7)), [])

    def merged(self, day):
        """The night 22:00 (package) – 01:00 and 01:30 (待归属) – 06:00; the second shift is assigned afterwards: two drafts, one segment."""
        from backend.models.clock import ClockEvent as CE
        self.add(day, 0, 22, 0, "in"); self.add(day, 1, 1, 0, "out", method="switch")
        self.add(day, 1, 1, 30, "in"); self.add(day, 1, 6, 0, "out")
        for e in self.db.scalars(select(CE).where(CE.employee_id == self.y.id).order_by(CE.id)):
            e.work_package_id = self.aueg.id if e.clock_time in ("22:00:00", "01:00:00") else None
        self.db.commit()
        draft_from_clock(self.db, day, day)
        rows = self.db.scalars(select(Timesheet).where(Timesheet.employee_id == self.y.id, Timesheet.work_date == day).order_by(Timesheet.id)).all()
        for e in self.db.scalars(select(CE).where(CE.employee_id == self.y.id)):
            e.work_package_id = self.aueg.id                                                 # what the assignment does: one package now
        self.db.commit()
        return rows

    def test_a_later_save_of_a_draft_of_a_merged_segment_keeps_the_day_it_began_on(self):
        first, second = self.merged(SUNDAY)
        self.assertEqual(second.amount_bonus, round(second.amount_hourly * 0.25, 2))        # Monday 01:30–06:00: night only
        self.assertEqual(self.put(second, start_time="01:20").amount_bonus, round(second.amount_hourly * 0.25, 2))
        out = self.put(second, end_time="06:30")
        self.assertEqual(out.amount_bonus, round(out.amount_hourly * calc_shift_bonus_rate(SUNDAY, "01:20", "06:30", start_day=1), 2))
        self.assertLess(out.amount_bonus, round(out.amount_hourly * 0.5, 2))                # not the Sunday's +50 % again
        self.assertEqual(self.put(second, notes="geprüft").amount_bonus, out.amount_bonus)

    def test_the_list_does_not_name_a_correct_row_of_a_merged_segment_and_finds_a_wrong_one(self):
        first, second = self.merged(SUNDAY)
        self.assertEqual(self.listed(), [])                                                   # saved under the rule: nothing to say
        self.put(second, start_time="01:20")
        self.assertEqual(self.listed(), [])                                                   # nor after the start was moved
        second.amount_bonus = round(second.amount_hourly * 0.75, 2)                           # as the old rule saved it
        self.db.commit()
        rows = self.listed()
        self.assertEqual([r["ts_no"] for r in rows], [second.ts_no])
        self.assertLess(rows[0]["difference"], 0)                                             # paid too much

    def test_submitting_a_draft_counts_its_bonus_under_the_rules_of_now(self):
        s1, s2, f1, f2 = self.legacy_rows()
        self.assertEqual(sorted(r["ts_no"] for r in self.listed()), sorted([s2.ts_no, f2.ts_no]))
        for row in (s2, f2):
            out = T.submit_timesheet(row.id, self.hr, self.db)
            self.assertEqual(out.approval_status, "wh_pending")
        self.db.refresh(s2)
        self.db.refresh(f2)
        self.assertEqual(s2.amount_bonus, round(s2.amount_hourly * 0.25, 2))
        self.assertEqual(f2.amount_bonus, round(f2.amount_hourly * 0.75, 2))
        self.assertEqual(s2.amount_total, round(s2.amount_hourly + s2.amount_bonus, 2))
        self.assertEqual(self.listed(), [])                                                   # and the list is empty
        hand = Timesheet(ts_no="T-HAND3", employee_id=self.y.id, emp_no="Y1", emp_name="Y", work_date=SUNDAY, warehouse_code="W1",
                         start_time="01:00", end_time="06:00", hours=5.0, origin="manual", settlement_type="hourly", base_rate=14.0,
                         approval_status="draft", amount_bonus=7.0, amount_hourly=70.0, amount_total=77.0)
        self.db.add(hand)
        self.db.commit()
        T.submit_timesheet(hand.id, self.hr, self.db)
        self.db.refresh(hand)
        self.assertEqual((hand.amount_bonus, hand.amount_total), (7.0, 77.0))                 # a row entered by hand is not counted again

    def test_a_rejected_draft_is_counted_again_when_it_is_sent_again(self):
        s1, s2, f1, f2 = self.legacy_rows()
        s2.approval_status, s2.reject_reason = "rejected", "bitte prüfen"
        self.db.commit()
        T.submit_timesheet(s2.id, self.hr, self.db)
        self.db.refresh(s2)
        self.assertEqual((s2.approval_status, s2.amount_bonus), ("wh_pending", round(s2.amount_hourly * 0.25, 2)))

    def test_the_list_reads_the_punches_of_many_rows_in_few_queries(self):
        from sqlalchemy import event
        rows = []
        for day in (SUNDAY, FRIDAY, SUNDAY - timedelta(days=7), FRIDAY - timedelta(days=7)):
            s = self.night(day)
            for r in s:
                r.amount_bonus = 99.0
            rows.extend(s)
        self.db.commit()
        rows = list(self.db.scalars(select(Timesheet).where(Timesheet.origin == "clock").order_by(Timesheet.id)))        # loaded: no refresh per row
        counted = []
        record = lambda *a: counted.append(a[2])
        event.listen(self.engine, "before_cursor_execute", record)
        try:
            out = bonus_audit.bonus_differences(self.db, rows)
        finally:
            event.remove(self.engine, "before_cursor_execute", record)
        self.assertEqual(len(out), 8)
        self.assertLessEqual(len([q for q in counted if "clock_events" in q or "FROM timesheets" in q]), 2)
        for ts in rows:                                                                       # the same answer as one row at a time
            alone = bonus_audit.bonus_differences(self.db, [ts])
            self.assertEqual([r["correct_bonus"] for r in alone], [r["correct_bonus"] for r in out if r["ts_no"] == ts.ts_no])

    def test_a_reversed_range_and_a_range_over_92_days_have_their_own_message(self):
        with self.assertRaises(HTTPException) as reversed_:
            self.listed(date_from=date(2026, 6, 10), date_to=date(2026, 6, 1))
        self.assertEqual((reversed_.exception.status_code, reversed_.exception.detail), (400, "开始日期不能晚于结束日期（没选结束日期时按今天算）"))
        with self.assertRaises(HTTPException) as future:
            T.bonus_differences_list(date_from=business_date() + timedelta(days=3), date_to=None, user=self.hr, db=self.db)
        self.assertEqual(future.exception.detail, "开始日期不能晚于结束日期（没选结束日期时按今天算）")
        with self.assertRaises(HTTPException) as long:
            self.listed(date_from=date(2026, 1, 1), date_to=date(2026, 6, 1))
        self.assertEqual(long.exception.detail, "最多一次查 92 天")
        self.assertEqual(self.listed(date_from=date(2026, 3, 1), date_to=date(2026, 5, 31)), [])        # exactly 92 days
        with self.assertRaises(HTTPException):
            self.listed(date_from=date(2026, 3, 1), date_to=date(2026, 6, 1))                       # 93

    def test_an_end_date_in_the_first_days_of_year_one_is_answered_not_a_500(self):
        self.assertEqual(self.listed(date_from=None, date_to=date(1, 1, 5)), [])

    def test_submit_locks_the_row_before_it_reads_it(self):
        """An edit holds the row (FOR UPDATE); a submit that read it meanwhile would recount the bonus of the old start."""
        from unittest import mock
        s1, s2, f1, f2 = self.legacy_rows()
        real, seen = self.db.execute, []

        def spy(statement, *args, **kwargs):
            text = str(statement)
            if "FROM timesheets" in text:                     # (loading the user's own expired attributes is not of interest)
                seen.append(getattr(statement, "_for_update_arg", None) is not None)
            return real(statement, *args, **kwargs)
        ts_id = s2.id
        with mock.patch.object(self.db, "execute", side_effect=spy):
            T.submit_timesheet(ts_id, self.hr, self.db)
        self.assertTrue(seen and seen[0], seen)             # the first read of the row is the lock

    def test_the_default_window_ends_on_the_business_date_not_the_server_date(self):
        """Between 00:00 and 02:00 in Berlin a server on UTC still has yesterday's date: the window ends on the business date."""
        from unittest import mock

        class ServerDate(date):
            @classmethod
            def today(cls):
                return date(2026, 11, 12)
        row = self.night(date(2026, 11, 13))[0]                                              # a draft of the new day (a Friday)
        captured = []
        with mock.patch.object(bonus_audit, "business_date", return_value=date(2026, 11, 13)), mock.patch.object(bonus_audit, "date", ServerDate), \
                mock.patch.object(bonus_audit, "bonus_differences", side_effect=lambda db, rows: captured.append([r.ts_no for r in rows]) or []):
            bonus_audit.bonus_difference_rows(self.db, select(Timesheet), None, None)
        self.assertIn(row.ts_no, [n for batch in captured for n in batch])

    def test_each_rule_of_the_list_is_pinned(self):
        # a clock-change night is looked at although a Saturday is neither Friday nor Sunday
        saturday = date(2026, 10, 24)
        rows = self.night(saturday)
        for r in rows:
            r.amount_bonus = round(r.amount_bonus + 3, 2)
        self.db.commit()
        self.assertEqual(sorted(r["ts_no"] for r in self.listed(date_from=saturday, date_to=saturday)), sorted(r.ts_no for r in rows))
        # one cent is enough
        f1, f2 = self.night(FRIDAY)
        f2.amount_bonus = round(f2.amount_bonus + 0.02, 2)
        self.db.commit()
        self.assertEqual([r["difference"] for r in self.listed(date_from=FRIDAY, date_to=FRIDAY)], [-0.02])
        f2.amount_bonus = round(f2.amount_bonus - 0.02, 2)
        self.db.commit()
        self.assertEqual(self.listed(date_from=FRIDAY, date_to=FRIDAY), [])
        # a holiday (Christmas Day is a Friday in 2026): the whole shift is +100 %, the same for both readings
        xmas = date(2026, 12, 25)
        self.night(xmas)
        self.assertEqual(self.listed(date_from=xmas, date_to=xmas), [])
        # a hand-made row with a wrong bonus is not looked at
        hand = Timesheet(ts_no="T-HAND4", employee_id=self.y.id, emp_no="Y1", emp_name="Y", work_date=SUNDAY, warehouse_code="W1",
                         start_time="01:00", end_time="06:00", hours=5.0, origin="manual", settlement_type="hourly", base_rate=14.0,
                         approval_status="draft", amount_hourly=70.0, amount_bonus=999.0)
        self.db.add(hand)
        self.db.commit()
        self.assertEqual(bonus_audit.bonus_differences(self.db, [hand]), [])
        # sorted newest first, rejected counts as editable, booked does not
        s1, s2 = self.night(SUNDAY - timedelta(days=14))
        s2.amount_bonus, s2.approval_status = 1.0, "rejected"
        f1b, f2b = self.night(FRIDAY - timedelta(days=14))
        f2b.amount_bonus = 1.0
        self.db.commit()
        rows = self.listed(date_from=FRIDAY - timedelta(days=14), date_to=SUNDAY)
        self.assertEqual([r["work_date"] for r in rows], sorted((r["work_date"] for r in rows), reverse=True))
        self.assertEqual({r["ts_no"]: r["action"] for r in rows}[s2.ts_no], bonus_audit.RESAVE)

    def test_who_may_look_for_every_role_and_which_rows(self):
        from backend.models.user import User
        for role in ("wh", "mgr", "sup", "worker", "warehouse_manager", "operations_director"):
            user = User(username=f"u_{role}", password_hash="x", display_name=role, role=role, is_active=True)
            with self.assertRaises(HTTPException) as bad:
                T.bonus_differences_list(date_from=FRIDAY, date_to=FRIDAY, user=user, db=self.db)
            self.assertIn(bad.exception.status_code, (401, 403), role)
        fin = User(username="u_fin", password_hash="x", display_name="fin", role="fin", is_active=True)
        self.assertEqual(T.bonus_differences_list(date_from=FRIDAY, date_to=FRIDAY, user=fin, db=self.db), [])
        s1, s2 = self.night(SUNDAY)
        s2.amount_bonus = 1.0
        self.db.commit()
        scoped = User(username="u_hr9", password_hash="x", display_name="hr9", role="hr", is_active=True, bound_warehouse="W9")
        self.assertEqual(T.bonus_differences_list(date_from=SUNDAY, date_to=SUNDAY, user=scoped, db=self.db), [])      # sees W9 only
        self.assertEqual(len(T.bonus_differences_list(date_from=SUNDAY, date_to=SUNDAY, user=self.hr, db=self.db)), 1)

    def test_a_row_the_rules_agree_with_is_not_listed_and_hand_rows_are_not_looked_at(self):
        self.night(SUNDAY)
        self.assertEqual(self.listed(), [])

    def test_a_hand_made_row_is_not_looked_at(self):
        row = Timesheet(ts_no="T-HAND2", employee_id=self.y.id, emp_no="Y1", emp_name="Y", work_date=SUNDAY, warehouse_code="W1",
                        start_time="01:00", end_time="06:00", hours=5.0, origin="manual", settlement_type="hourly", base_rate=14.0,
                        approval_status="draft", amount_bonus=52.5)
        self.db.add(row)
        self.db.commit()
        self.assertEqual(bonus_audit.bonus_differences(self.db, [row]), [])

    def test_who_may_look_and_how_far(self):
        for user in (self.wk_y, self.wm1):
            with self.assertRaises(HTTPException) as bad:
                self.listed(user=user)
            self.assertIn(bad.exception.status_code, (401, 403))
        with self.assertRaises(HTTPException) as far:
            self.listed(date_from=date(2026, 1, 1), date_to=date(2026, 6, 1))
        self.assertEqual(far.exception.status_code, 400)
        self.assertEqual(self.listed(user=self.admin), [])


if __name__ == "__main__":
    unittest.main()
