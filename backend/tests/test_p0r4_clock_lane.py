"""Phase 0 recheck round 4, lane CLOCK: the round-3 recheck findings R3-P1 … R3-P9 of 实施总计划 0.6 / 0.13 (issue #128
topic 3, the lead's short-term decision on package buttons and 「换包」).

R3-P1  a scan of a person with several packages is recorded at once (待归属) and answers with the event id and the buttons;
       a tap within 2 minutes attaches the package (POST /clock/kiosk/pick, POST /clock/pick on the phone), re-running the
       link and blocker logic, only for that badge's person and their latest clock event.
R3-P2  a 换包 after midnight keeps the work date of the clock-in it closes (one § 4 break, no false § 5 rest, one day).
R3-P3  no 换包 while the 0.13 choice is pending (a shift of an earlier day open > 10 h); a 换包 does not restart the 10 h.
R3-P4  every 换包 is a segment boundary, also with no package on either side; the 待归属 queue rows and HR's assignment
       work per segment.
R3-P5  the tablet's 换包 mode lasts one scan (banner while on); a 换包 scan of someone without an open shift is recorded as
       a normal clock-in.
R3-P6  a refused roll call of an outsider answers with a general text; the reason goes to the audit log and to HR.
R3-P8  the segments' hours never add up to more than the one-shift hours.
R3-P9  the weekly 「同一仓多个驻场」 alert is per warehouse too.

Each test fails on HEAD 33382e9 and passes after the change (checker probes p0r3-check-people/probe_clock_switch.py,
probe_assign_two_segments.py, probe_clock_013_switch.py, probe_rollcall_leak.py)."""
import json
import unittest
from datetime import date, timedelta
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import select

from backend.models.audit_log import AuditLog
from backend.models.clock import ClockEvent, ClockQrCode
from backend.models.domain import StaffScopeAssignment
from backend.models.message import SystemMessage
from backend.models.personnel import EmployeeContract, ShortTermYear
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.routers import clock as C
from backend.services import short_term
from backend.services.clock_drafts import draft_from_clock
from backend.tests.test_p0_site_access import BADGE, BADGE2, fixed_now
from backend.tests.test_p0b2_clock_fixes import Helpers
from backend.tests.test_p0r3_clock_lane import TwoPackagesBase

FRONTEND = Path(__file__).resolve().parents[2] / "frontend" / "src"
BADGE3 = "ZXCVB-NMQWE"


class Base(TwoPackagesBase):
    def pick(self, event_id, package_id, when, badge=BADGE2):
        return C.kiosk_pick_punch(self.db, self.admin, C.KioskPickIn(warehouse_code="W2", badge=badge, event_id=event_id,
                                                                     work_package_id=package_id), when)

    def drafts(self, emp=None):
        return self.db.scalars(select(Timesheet).where(Timesheet.employee_id == (emp or self.v).id)
                               .order_by(Timesheet.work_date, Timesheet.id)).all()

    def switch(self, when, package_id):
        with fixed_now(when):
            return C.switch_package(C.SwitchIn(work_package_id=package_id), user=self.wk_v, db=self.db)


# ── R3-P1: never drop a scan ──────────────────────────────────────────────────────────────────────────────────────────
class ScanIsRecordedAtOnceTests(Base):
    def test_the_scan_is_recorded_and_a_tap_attaches_the_package(self):
        """HEAD: ask_package answered needs_package with nothing recorded; the next person's scan closed the dialog and
        the first clock-in was never sent (probe R3-P1)."""
        self.s.badge_code = BADGE3
        self.db.commit()
        r = self.badge(self.at(7), ask_package=True)
        self.assertTrue(r["needs_package"])
        self.assertEqual((r["clock_type"], r["unassigned_site"]), ("in", True))
        self.assertEqual([c["package_no"] for c in r["package_choices"]], ["A-WERK", "B-DIENST"])
        self.assertEqual(r["pick_seconds"], 120)
        ev = self.events(self.v)
        self.assertEqual([(e.id, e.clock_type, e.site_resolution_note) for e in ev], [(r["event_id"], "in", C.REASON_SEVERAL)])
        # the next person scans before V taps: V's clock-in stays recorded
        C.kiosk_punch(self.db, self.admin, C.KioskBadgeIn(warehouse_code="W2", badge=BADGE3, ask_package=True), self.at(7, 1))
        self.assertEqual(len(self.events(self.v)), 1)
        # no alert yet: V can still tap
        self.assertEqual(self.hr_alerts(C.UNASSIGNED_ALERT), [])
        out = self.pick(r["event_id"], self.werk_a.id, self.at(7, 1))
        self.assertEqual((out["linked"], out["unassigned_site"], out["work_package_id"]), (True, False, self.werk_a.id))
        e = self.events(self.v)[0]
        self.assertEqual((e.work_assignment_id, e.work_package_id, e.unassigned_site, e.site_resolution_note),
                         (self.pa.id, self.werk_a.id, False, None))
        self.assertEqual(len(self.db.scalars(select(AuditLog).where(AuditLog.action == "clock_package_pick")).all()), 1)
        r = self.badge(self.at(15))
        self.assertEqual((r["clock_type"], r["work_package_id"]), ("out", self.werk_a.id))
        self.assertEqual(self.hr_alerts(C.UNASSIGNED_ALERT), [])
        self.assertEqual(self.queue()["rows"], [])

    def test_without_a_tap_the_clock_in_stays_and_the_clock_out_sends_the_alert(self):
        r = self.badge(self.at(7), ask_package=True)
        self.assertEqual(self.hr_alerts(C.UNASSIGNED_ALERT), [])
        self.badge(self.at(15))
        self.assertEqual(len(self.hr_alerts(C.UNASSIGNED_ALERT)), 1)
        self.assertEqual(self.queue()["rows"][0]["event_id"], r["event_id"])
        draft_from_clock(self.db, self.today, self.today)
        self.assertEqual([(t.hours, t.work_package_id) for t in self.drafts()], [(8.0, None)])   # paid, waits for HR (1.7: no auto break)

    def test_the_tap_is_checked(self):
        r = self.badge(self.at(7), ask_package=True)
        with self.assertRaises(HTTPException) as ctx:                       # another badge's person
            self.pick(r["event_id"], self.werk_a.id, self.at(7, 1), badge=BADGE)
        self.assertEqual(ctx.exception.status_code, 404)
        with self.assertRaises(HTTPException) as ctx:                       # not one of the packages here
            self.pick(r["event_id"], self.aueg.id, self.at(7, 1))
        self.assertEqual(ctx.exception.status_code, 422)
        with self.assertRaises(HTTPException) as ctx:                       # later than 2 minutes
            self.pick(r["event_id"], self.werk_a.id, self.at(7, 3))
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertTrue(self.events(self.v)[0].unassigned_site)
        r2 = self.badge(self.at(15), ask_package=True)                     # a clock-out after it: not the latest any more
        self.assertEqual(r2["clock_type"], "out")
        with self.assertRaises(HTTPException) as ctx:
            self.pick(r["event_id"], self.werk_a.id, self.at(7, 1))
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual([(e.clock_type, e.work_package_id) for e in self.events(self.v)], [("in", None), ("out", None)])

    def test_the_phone_records_first_and_attaches_the_tap(self):
        """HEAD: QR / GPS without a package were recorded as 待归属 with no way to attach the package afterwards, and the
        punch buttons waited for a package choice (a worker who did not choose was not recorded)."""
        self.db.add(ClockQrCode(warehouse_code="W2", label="入口", token="static-token-w2", created_by="t", active=True))
        self.db.commit()
        with fixed_now(self.at(7)):
            r = C.qr_punch(C.QrPunchIn(token="static-token-w2", ask_package=True), user=self.wk_v, db=self.db)
        self.assertEqual((r["clock_type"], r["needs_package"], r["event_id"]), ("in", True, self.events(self.v)[0].id))
        with fixed_now(self.at(7, 1)):
            out = C.pick_package(C.PickIn(event_id=r["event_id"], work_package_id=self.dienst_b.id), user=self.wk_v, db=self.db)
        self.assertEqual((out["linked"], out["work_package_id"]), (True, self.dienst_b.id))
        with fixed_now(self.at(12)):
            C.qr_punch(C.QrPunchIn(token="static-token-w2"), user=self.wk_v, db=self.db)
            r = C.clock_punch(C.GpsPunchIn(clock_type="in", latitude=50.5, longitude=8.5, accuracy_m=10, warehouse_code="W2",
                                           ask_package=True), user=self.wk_v, db=self.db)
        self.assertTrue(r["needs_package"])
        with fixed_now(self.at(12, 1)), self.assertRaises(HTTPException) as ctx:   # someone else's account
            C.pick_package(C.PickIn(event_id=r["event_id"], work_package_id=self.werk_a.id), user=self.wk_p, db=self.db)
        self.assertEqual(ctx.exception.status_code, 404)
        with fixed_now(self.at(12, 1)):
            out = C.pick_package(C.PickIn(event_id=r["event_id"], work_package_id=self.werk_a.id), user=self.wk_v, db=self.db)
        self.assertEqual(out["work_package_id"], self.werk_a.id)

    def test_the_pages_send_the_tap_to_the_pick_endpoints(self):
        """HEAD: the tablet held the scan back until a tap ({ skip: true } sent it later, or never); the phone pages
        disabled the punch button until a package was chosen."""
        tablet = (FRONTEND / "pages/SiteTablet.jsx").read_text(encoding="utf-8")
        self.assertTrue("/api/v1/clock/kiosk/pick" in tablet and "ask_package: true" in tablet)
        self.assertFalse("skip: true" in tablet)                            # the scan is never held back for the tap
        self.assertTrue("setPicks(" in tablet)                              # one card per pending tap, none dropped
        for page in ("components/QrClock.jsx", "pages/Clock.jsx"):
            text = (FRONTEND / page).read_text(encoding="utf-8")
            self.assertTrue("/api/v1/clock/pick" in text and "ask_package: true" in text, page)
            self.assertFalse("needPkg}" in text or "|| needPkg" in text, page)   # the punch button is never disabled for it


# ── R3-P2: a 换包 after midnight keeps the night shift's work date ──────────────────────────────────────────────────────
class NightSwitchTests(Base):
    def test_one_work_date_one_break_no_rest_flag_one_day(self):
        """HEAD: 03.11 22:00–01:00 3.0 h + 04.11 01:00–06:00 5.0 h — no § 4 break, a false § 5 rest flag, two short-term
        days (probe probe_clock_switch.py)."""
        y, yy = self.today - timedelta(days=1), self.today - timedelta(days=2)
        self.badge(self.at(22, day=yy), work_package_id=self.werk_a.id)     # the night before, as usual
        self.badge(self.at(6, day=y))
        self.badge(self.at(22, day=y), work_package_id=self.werk_a.id)
        self.switch(self.at(1), self.dienst_b.id)
        with fixed_now(self.at(3)):
            today = C.today_clocks(user=self.wk_v, db=self.db)
        self.assertEqual((today[-1]["clock_type"], today[-1]["clock_method"]), ("in", "switch"))   # still on shift
        r = self.badge(self.at(6))
        self.assertEqual(r["clock_type"], "out")
        self.assertEqual({e.work_date for e in self.events(self.v)[2:]}, {y})
        draft_from_clock(self.db, yy, self.today)
        got = [(t.work_date, t.start_time, t.end_time, t.break_minutes, t.hours, t.work_package_id,
                [f["code"] for f in json.loads(t.arbzg_flags or "[]") if f["code"] != "sunday_holiday"])
               for t in self.drafts()]
        # 1.7: nothing declared → no automatic § 4 top-up: the clocked break (none) counts, the § 4 finding ('break') is
        # on the rows; still one work date for the switch after midnight (R3-P2) and no false § 5 rest flag
        # (hours in the time that really passes: the nights of a clock change have one hour more or less)
        self.assertEqual(got, [(yy, "22:00", "06:00", 0, self.real_hours(yy, "22:00", "06:00"), self.werk_a.id, ["break"]),
                               (y, "22:00", "01:00", 0, self.real_hours(y, "22:00", "01:00"), self.werk_a.id, ["break"]),
                               (y, "01:00", "06:00", 0, self.real_hours(self.today, "01:00", "06:00", next_day=0), self.dienst_b.id, ["break"])])
        self.assertEqual(sorted(short_term.worked_days(self.db, self.v.id, self.today.year) & {y, self.today}), [y])

    def test_the_short_term_check_counts_the_shift_day(self):
        """HEAD: check_new_day(now.date()) — a short-term worker at the limit was refused the 换包 after midnight."""
        y = self.today - timedelta(days=1)
        self.db.add(EmployeeContract(employee_id=self.v.id, contract_no="KF-1", contract_type="kurzfristig",
                                     start_date=date(self.today.year, 1, 1), hourly_rate=14.0, status="active"))
        self.db.commit()
        self.badge(self.at(22, day=y), work_package_id=self.werk_a.id)
        self.db.add(ShortTermYear(employee_id=self.v.id, year=self.today.year, prior_days=69, not_professional=True))
        self.db.commit()
        out = self.switch(self.at(1), self.dienst_b.id)                     # the 70th day is the shift's own day
        self.assertTrue(out["switched"])


# ── R3-P3: no 换包 past the 0.13 choice ──────────────────────────────────────────────────────────────────────────────
class SwitchOverOpenShiftTests(Base):
    def setUp(self):
        super().setUp()
        self.badge(self.at(18, day=self.today - timedelta(days=1)), work_package_id=self.werk_a.id)   # forgot to clock out

    def test_phone_and_tablet_switch_are_refused_and_record_nothing(self):
        """HEAD: both accepted — the shift closed at 07:00 (13 h on A), no choice and no 漏打下班卡 task."""
        with fixed_now(self.at(7)):
            pc = C.package_choices(warehouse_code="W2", user=self.wk_v, db=self.db)
        self.assertEqual((pc["open_clock_in"], pc["open_shift_choice"]), (False, True))
        attempts = [lambda: self.switch(self.at(7), self.dienst_b.id)]
        for package_id in (None, self.dienst_b.id):
            body = C.KioskSwitchIn(warehouse_code="W2", badge=BADGE2, work_package_id=package_id)
            attempts.append(lambda body=body: C.kiosk_switch_punch(self.db, self.admin, body, self.at(7)))
        for attempt in attempts:
            with self.assertRaises(HTTPException) as ctx:
                attempt()
            self.assertEqual(ctx.exception.status_code, 409)
            self.assertIn("上一班开了超过 10 小时：先选「昨天的班下班 / 今天上班」", ctx.exception.detail)
        self.assertEqual(len(self.events(self.v)), 1)

    def test_a_switch_does_not_restart_the_ten_hours(self):
        """18:00 in, 23:00 换包 (same day), the next scan at 07:00: 13 h since the shift started → the choice. HEAD: 8 h
        since the 换包 → the scan closed the shift without asking."""
        self.switch(self.at(23, day=self.today - timedelta(days=1)), self.dienst_b.id)
        r = self.badge(self.at(7), ask_package=True)
        self.assertTrue(r.get("needs_choice"), r)
        self.assertEqual(len(self.events(self.v)), 3)


# ── R3-P4: every 换包 is a segment boundary; the queue and the assignment work per segment ───────────────────────────────
class WaitingSegmentsTests(Base):
    def setUp(self):
        super().setUp()
        self.pb.status = "cancelled"
        self.au = self.package("AU-W2", "W2", "aueg")                       # client contract without a company: blocked
        self.place(self.v, self.au)
        self.db.commit()
        self.badge(self.at(6))                                              # no choice → 待归属 (REASON_SEVERAL)
        self.switch(self.at(10), self.au.id)                                 # onto the blocked AÜG package → 待归属
        self.badge(self.at(14))
        draft_from_clock(self.db, self.today, self.today)

    def test_two_drafts_two_rows_and_hr_decides_each(self):
        """HEAD: one draft 06–14 and one queue row; assigning it to A put the 4 h on the blocked AÜG package onto client A
        too (probe probe_assign_two_segments.py)."""
        am, pm = self.drafts()
        self.assertEqual([(t.start_time, t.end_time, t.work_package_id) for t in (am, pm)],
                         [("06:00", "10:00", None), ("10:00", "14:00", None)])
        rows = self.queue()["rows"]
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["reason"], C.REASON_SEVERAL)
        self.assertTrue(rows[1]["reason"].startswith(C.REASON_BLOCKED + "（换包 → AU-W2）"), rows[1]["reason"])
        out = C.assign_unassigned(rows[0]["event_id"], C.UnassignedAssignIn(work_assignment_id=self.pa.id), self.hr, self.db)
        self.assertEqual((len(out["events"]), out["timesheets_linked"], out["timesheets_to_correct"]), (2, [am.ts_no], []))
        self.db.refresh(pm)
        self.assertIsNone(pm.work_package_id)
        self.assertEqual([(e.clock_time[:5], e.work_package_id) for e in self.events(self.v)],
                         [("06:00", self.werk_a.id), ("10:00", self.werk_a.id), ("10:00", None), ("14:00", None)])
        rows = self.queue()["rows"]
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["reason"].startswith(C.REASON_BLOCKED))
        out = C.reject_unassigned(rows[0]["event_id"], C.UnassignedRejectIn(reason="不是这个包的活"), self.hr, self.db)
        self.assertEqual(len(out["events"]), 2)


# ── R3-P5: the tablet's 换包 mode lasts one scan ──────────────────────────────────────────────────────────────────────
class SwitchModeTests(Base):
    def test_a_switch_scan_without_an_open_shift_is_a_clock_in(self):
        """HEAD: 409 「现在没有上班打卡：先上班打卡，再换包」 — the worker clocking in was not recorded."""
        r = C.kiosk_switch_punch(self.db, self.admin, C.KioskSwitchIn(warehouse_code="W2", badge=BADGE2), self.at(7))
        self.assertTrue(r["switch_fallback"])
        self.assertEqual((r["clock_type"], r["needs_package"]), ("in", True))
        self.assertEqual([(e.clock_type, e.clock_method) for e in self.events(self.v)], [("in", "kiosk")])

    def test_the_tablet_leaves_switch_mode_after_one_scan_and_shows_a_banner(self):
        tablet = (FRONTEND / "pages/SiteTablet.jsx").read_text(encoding="utf-8")
        body = tablet[tablet.index("const switchBadge"):]
        body = body[:body.index("};")]
        self.assertTrue("setSwitchMode(false)" in body and body.index("setSwitchMode(false)") < body.index("await api("))
        self.assertTrue("st-switch-banner" in tablet)


# ── R3-P3 (page): Clock.jsx hides 换包 while the 0.13 choice is shown ─────────────────────────────────────────────────
class ClockPageTests(unittest.TestCase):
    def test_no_switch_block_next_to_the_open_shift_choice(self):
        page = (FRONTEND / "pages/Clock.jsx").read_text(encoding="utf-8")
        self.assertTrue("const switchChoices = (isIn && !openChoice && pc?.open_clock_in" in page)


# ── R3-P6: an outsider's refusal in a roll call ──────────────────────────────────────────────────────────────────────
class RollCallRefusalTests(Helpers):
    def test_the_reason_goes_to_hr_not_to_the_team_leader(self):
        """HEAD: failed[0].error 'Visiting Vera 今年的短期用工已满 70 个工作日…' (probe probe_rollcall_leak.py)."""
        tl = User(username="tl1", password_hash="x", display_name="TL Tom", role="team_leader", is_active=True)
        self.db.add(tl)
        self.db.flush()
        self.db.add(StaffScopeAssignment(user_id=tl.id, staff_role="team_leader", scope_type="work_package",
                                         work_package_id=self.aueg.id, effective_from=self.start, status="active"))
        self.db.add(EmployeeContract(employee_id=self.v.id, contract_no="KF-1", contract_type="kurzfristig",
                                     start_date=date(self.today.year, 1, 1), hourly_rate=14.0, status="active"))
        self.db.add(ShortTermYear(employee_id=self.v.id, year=self.today.year, prior_days=70, not_professional=True))
        self.db.commit()
        with fixed_now(self.at(7)):
            r = C.roll_call(C.RollCallIn(warehouse_code="W1", employee_ids=[self.v.id], clock_type="in"), user=tl, db=self.db)
        self.assertEqual(r["failed"], [{"employee_id": self.v.id, "status": "failed", "error": "不能代打卡（原因已转给 HR）"}])
        self.assertNotIn(self.v.name, str(r))
        self.assertNotIn("70", str(r))
        audit = self.db.scalars(select(AuditLog.detail).where(AuditLog.action == "clock_roll_call_outsider")).all()
        self.assertEqual(len(audit), 1)
        self.assertIn("70 个工作日", audit[0])
        hr = self.hr_alerts("[代打卡没有记录]")
        self.assertEqual(len(hr), 1)
        self.assertIn("70 个工作日", hr[0].body)


# ── R3-P8: the segments never add up to more than one shift ──────────────────────────────────────────────────────────
class SegmentRoundingTests(Base):
    def test_three_ten_minute_segments_are_half_an_hour(self):
        """HEAD: 0.17 + 0.17 + 0.17 = 0.51 h for 30 minutes; package A was billed 0.34 h for 20 minutes."""
        self.badge(self.at(6), work_package_id=self.werk_a.id)
        self.switch(self.at(6, 10), self.dienst_b.id)
        self.switch(self.at(6, 20), self.werk_a.id)
        self.badge(self.at(6, 30))
        draft_from_clock(self.db, self.today, self.today)
        rows = self.drafts()
        self.assertEqual(len(rows), 3)
        self.assertAlmostEqual(sum(t.hours for t in rows), 0.5)
        self.assertAlmostEqual(sum(t.hours for t in rows if t.work_package_id == self.werk_a.id), 0.33)


# ── R3-P9: the weekly alert per warehouse ────────────────────────────────────────────────────────────────────────────
class WeeklyAlertPerWarehouseTests(Base):
    def test_a_second_warehouse_in_the_same_week_alerts_its_leads(self):
        """HEAD: the weekly subject had no warehouse — W3's site lead never got the alert."""
        self.db.add(Warehouse(code="W3", name="Lager 3", latitude=52.0, longitude=9.5, clock_radius_m=500, status="active"))
        wm3 = User(username="wm3", password_hash="x", display_name="Lead W3", role="warehouse_manager", is_active=True)
        self.db.add(wm3)
        self.db.flush()
        self.db.add(StaffScopeAssignment(user_id=wm3.id, staff_role="warehouse_manager", scope_type="warehouse",
                                         warehouse_code="W3", effective_from=self.start, status="active"))
        for no in ("C-W3", "D-W3"):
            self.place(self.v, self.package(no, "W3", "werkvertrag"))
        self.db.commit()
        monday = self.today - timedelta(days=self.today.weekday() + 7)
        for wh, day in (("W2", monday), ("W3", monday + timedelta(days=1))):
            for hh in (7, 15):
                C.kiosk_punch(self.db, self.admin, C.KioskBadgeIn(warehouse_code=wh, badge=BADGE2), self.at(hh, day=day))
        alerts = self.hr_alerts(C.UNASSIGNED_ALERT)
        self.assertEqual(len(alerts), 2)
        self.assertTrue(alerts[1].subject.endswith("W3"), alerts[1].subject)
        leads = self.db.scalars(select(SystemMessage.recipient).where(SystemMessage.subject == alerts[1].subject,
                                                                      SystemMessage.recipient.is_not(None))).all()
        self.assertIn("wm3", leads)


if __name__ == "__main__":
    unittest.main()
