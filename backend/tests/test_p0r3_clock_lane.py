"""Phase 0 recheck round 3, lane CLOCK (实施总计划 0.6, K2, K3; issue #128 topic 3, the lead's short-term decision).

F-P2 (clock half)  the single placement a punch would link to breaks the 0.3 hard AÜG / employer rules that work day
                   (may_work.placement_blockers, e.g. Rental 579's permit ended): the shift is recorded — never refused —
                   without placement and package, 待归属 with the blocker texts (REASON_BLOCKED).
F-P6               several placements at one site: the tablet asks with the package buttons (last used pre-selected, one
                   tap confirms; nothing is sent on its own), the phone gets them before the punch, the GPS punch takes
                   work_package_id; 「换包」 during the shift records a clock-out + clock-in at the same minute and the
                   draft splits into one timesheet per package segment; the 「同一仓多个驻场」 alert at most once per
                   person and week; the daily read-only list 「同一天两个甲方」 (Weisungsrecht review).
F-P7               a roll call answers with names only for people the caller can already see; outsiders by id + status,
                   kept in the audit log.
F-P8               switched on for a later date, the hourly job warns HR before the effective date about rows that will be
                   blocked from then on, once per row.

Each test fails on HEAD ebcb54c and passes after the change."""
import unittest
from datetime import datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import select

from backend.models.audit_log import AuditLog
from backend.models.clock import ClockEvent
from backend.models.domain import StaffScopeAssignment
from backend.models.employee import Employee
from backend.models.message import SystemMessage
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.routers import clock as C
from backend.services import sites as S
from backend.services.clock_drafts import draft_from_clock
from backend.tests.test_p0_site_access import BADGE2, TZ, fixed_now
from backend.tests.test_p0b2_clock_fixes import Helpers


class TwoPackagesBase(Helpers):
    """V (home W9) holds a Werk placement of client A and a Dienst placement of client B at W2 (K2 allows it)."""

    def setUp(self):
        super().setUp()
        self.werk_a = self.package("A-WERK", "W2", "werkvertrag")
        self.dienst_b = self.package("B-DIENST", "W2", "dienstvertrag")
        self.pa = self.place(self.v, self.werk_a)
        self.pb = self.place(self.v, self.dienst_b)
        self.db.commit()

    def badge(self, when, **kw):
        return C.kiosk_punch(self.db, self.admin, C.KioskBadgeIn(warehouse_code="W2", badge=BADGE2, **kw), when)

    def v_events(self):
        return [(e.clock_type, e.clock_time[:5], e.work_package_id, e.unassigned_site, e.clock_method)
                for e in self.events(self.v)]


# ── F-P6: the package buttons on the tablet, the phone and the GPS page ──────────────────────────────────────────────────
class PackageButtonsTests(TwoPackagesBase):
    def test_the_tablet_asks_first_with_the_last_used_package_pre_selected(self):
        """HEAD: ask_package does not exist — the scan is recorded at once as 待归属 (no buttons, every day to HR)."""
        yesterday = self.today - timedelta(days=1)
        self.badge(self.at(7, day=yesterday), work_package_id=self.dienst_b.id)
        self.badge(self.at(15, day=yesterday))
        r = self.badge(self.at(7), ask_package=True)
        self.assertTrue(r["needs_package"])
        self.assertEqual([c["package_no"] for c in r["package_choices"]], ["A-WERK", "B-DIENST"])
        self.assertEqual(r["last_package_id"], self.dienst_b.id)     # pre-selected, not sent
        # round 4 (R3-P1): the scan is recorded at once (待归属) — the next person's scan can no longer drop it
        self.assertEqual((len(self.events(self.v)), r["clock_type"], r["unassigned_site"]), (3, "in", True))
        # one tap confirms: the tablet attaches the package to that clock-in (POST /clock/kiosk/pick)
        r = C.kiosk_pick_punch(self.db, self.admin, C.KioskPickIn(warehouse_code="W2", badge=BADGE2, event_id=r["event_id"],
                                                                  work_package_id=self.dienst_b.id), self.at(7, 1))
        self.assertEqual((r["clock_type"], r["unassigned_site"], r["work_package_id"]), ("in", False, self.dienst_b.id))
        # an older tablet (no ask_package) is still recorded — as 待归属, never lost
        self.badge(self.at(15))
        r = self.badge(self.at(16))
        self.assertTrue(r["unassigned_site"])

    def test_the_phone_gets_the_buttons_and_the_gps_punch_takes_the_package(self):
        """HEAD: no last_package_id / blocked flags; no GET /clock/package-choices; the GPS punch ignores the package."""
        token = self.qr_w2()
        with fixed_now(self.at(7)):
            info = C.qr_info(token, user=self.wk_v, db=self.db)
        self.assertEqual([(c["package_no"], c["blocked"]) for c in info["package_choices"]],
                         [("A-WERK", False), ("B-DIENST", False)])
        self.assertIsNone(info["last_package_id"])
        with fixed_now(self.at(7)):
            choices = C.package_choices(warehouse_code="W2", user=self.wk_v, db=self.db)
            self.assertEqual((len(choices["package_choices"]), choices["open_clock_in"]), (2, False))
            r = C.clock_punch(C.GpsPunchIn(clock_type="in", latitude=50.5, longitude=8.5, accuracy_m=10,
                                           warehouse_code="W2", work_package_id=self.werk_a.id), user=self.wk_v, db=self.db)
        self.assertEqual((r["unassigned_site"], r["work_package_id"]), (False, self.werk_a.id))
        with fixed_now(self.at(9)):
            info = C.qr_info(token, user=self.wk_v, db=self.db)     # during the shift: 换包 buttons
        self.assertEqual((info["next"], info["current_package_id"], len(info["switch_choices"])), ("out", self.werk_a.id, 2))

    def qr_w2(self):
        from backend.models.clock import ClockQrCode
        self.db.add(ClockQrCode(warehouse_code="W2", label="入口", token="static-token-w2", created_by="t", active=True))
        self.db.commit()
        return "static-token-w2"

    def test_a_package_that_breaks_the_rules_is_marked_and_never_pre_selected(self):
        """An AÜG package at W2 whose client contract has no company (0.3): offered, marked blocked; a punch on it is
        recorded as 待归属 with the reasons. HEAD: no flag, the punch linked to the AÜG package (billable)."""
        self.pb.status = "cancelled"
        au = self.package("AU-W2", "W2", "aueg")
        self.place(self.v, au)
        self.db.commit()
        yesterday = self.today - timedelta(days=1)
        self.db.add(ClockEvent(employee_id=self.v.id, emp_name=self.v.name, work_date=yesterday, clock_type="in",
                               clock_time="07:00:00", warehouse_code="W2", work_package_id=au.id))
        self.db.commit()
        r = self.badge(self.at(7), ask_package=True)
        self.assertEqual([(c["package_no"], c["blocked"]) for c in r["package_choices"]], [("A-WERK", False), ("AU-W2", True)])
        self.assertIsNone(r["last_package_id"])
        # round 4 (R3-P1): recorded at once; the tap on the blocked package re-runs the blocker check (POST /kiosk/pick)
        r = C.kiosk_pick_punch(self.db, self.admin, C.KioskPickIn(warehouse_code="W2", badge=BADGE2, event_id=r["event_id"],
                                                                  work_package_id=au.id), self.at(7, 1))
        self.assertTrue(r["unassigned_site"])
        ev = self.events(self.v)[-1]
        self.assertEqual((ev.work_package_id, ev.work_assignment_id), (None, None))
        self.assertTrue(ev.site_resolution_note.startswith(C.REASON_BLOCKED))


# ── F-P6: 「换包」 and the drafts per package segment ─────────────────────────────────────────────────────────────────────
class PackageSwitchTests(TwoPackagesBase):
    def test_switch_on_the_phone_splits_the_shift_and_the_draft(self):
        """HEAD: no 「换包」 — the person had to clock out and in again, or the day was one draft without a package."""
        self.badge(self.at(6), work_package_id=self.werk_a.id)
        with fixed_now(self.at(10)):
            r = C.switch_package(C.SwitchIn(work_package_id=self.dienst_b.id), user=self.wk_v, db=self.db)
        self.assertEqual((r["switched"], r["from_package_id"], r["to_package_id"], r["linked"]),
                         (True, self.werk_a.id, self.dienst_b.id, True))
        self.badge(self.at(15))
        self.assertEqual(self.v_events(), [("in", "06:00", self.werk_a.id, False, "kiosk"),
                                           ("out", "10:00", self.werk_a.id, False, "switch"),
                                           ("in", "10:00", self.dienst_b.id, False, "switch"),
                                           ("out", "15:00", self.dienst_b.id, False, "kiosk")])
        self.assertEqual(draft_from_clock(self.db, self.today, self.today)["created"], 2)
        rows = self.db.scalars(select(Timesheet).where(Timesheet.employee_id == self.v.id).order_by(Timesheet.start_time)).all()
        # 9 h without a recorded pause. 1.7: nothing declared → no automatic § 4 top-up, 9.0 h in all, ArbZG finding
        self.assertEqual([(t.start_time, t.end_time, t.break_minutes, t.hours, t.work_package_id) for t in rows],
                         [("06:00", "10:00", 0, 4.0, self.werk_a.id), ("10:00", "15:00", 0, 5.0, self.dienst_b.id)])
        self.assertTrue(all("分成 2 段" in t.notes for t in rows))
        audit = self.db.scalars(select(AuditLog.detail).where(AuditLog.action == "clock_package_switch")).all()
        self.assertEqual(len(audit), 1)
        self.assertIn("A-WERK → B-DIENST", audit[0])

    def test_switch_on_the_tablet_asks_first(self):
        self.badge(self.at(6), work_package_id=self.werk_a.id)
        body = C.KioskSwitchIn(warehouse_code="W2", badge=BADGE2)
        r = C.kiosk_switch_punch(self.db, self.admin, body, self.at(11))
        self.assertEqual((r["needs_package"], r["current_package_id"]), (True, self.werk_a.id))
        self.assertEqual(len(self.events(self.v)), 1)
        body.work_package_id = self.dienst_b.id
        r = C.kiosk_switch_punch(self.db, self.admin, body, self.at(11))
        self.assertEqual((r["name"], r["to_package_no"]), (self.v.name, "B-DIENST"))
        self.assertTrue(all(e.recorded_by == "现场平板 · Admin" for e in self.events(self.v)[1:]))

    def test_switch_after_midnight_keeps_the_night_shift_in_order(self):
        yesterday = self.today - timedelta(days=1)
        self.badge(self.at(22, day=yesterday), work_package_id=self.werk_a.id)
        with fixed_now(self.at(1)):
            C.switch_package(C.SwitchIn(work_package_id=self.dienst_b.id), user=self.wk_v, db=self.db)
        r = self.badge(self.at(6))
        self.assertEqual(r["clock_type"], "out")
        draft_from_clock(self.db, yesterday, self.today)
        got = [(t.work_date, t.start_time, t.end_time, t.hours, t.work_package_id) for t in self.db.scalars(
            select(Timesheet).where(Timesheet.employee_id == self.v.id).order_by(Timesheet.work_date, Timesheet.id))]
        # round 4 (R3-P2): the segment after the 换包 keeps the night shift's work date — one day (HEAD: two days). 1.7: no
        # automatic § 4 top-up any more, nothing was declared → 8.0 h as clocked, the ArbZG finding is on the rows
        # (hours in the time that really passes: the nights of a clock change have one hour more or less)
        self.assertEqual(got, [(yesterday, "22:00", "01:00", self.real_hours(yesterday, "22:00", "01:00"), self.werk_a.id),
                               (yesterday, "01:00", "06:00", self.real_hours(self.today, "01:00", "06:00", next_day=0), self.dienst_b.id)])

    def test_what_a_switch_refuses_records_nothing(self):
        with fixed_now(self.at(9)), self.assertRaises(HTTPException) as ctx:      # not clocked in
            C.switch_package(C.SwitchIn(work_package_id=self.dienst_b.id), user=self.wk_v, db=self.db)
        self.assertEqual(ctx.exception.status_code, 409)
        self.badge(self.at(6), work_package_id=self.werk_a.id)
        for package_id, status in ((self.werk_a.id, 409), (self.aueg.id, 422)):    # same package / not placed here
            with fixed_now(self.at(9)), self.assertRaises(HTTPException) as ctx:
                C.switch_package(C.SwitchIn(work_package_id=package_id), user=self.wk_v, db=self.db)
            self.assertEqual(ctx.exception.status_code, status)
        self.assertEqual(len(self.events(self.v)), 1)

    def test_hr_assigning_a_waiting_segment_links_only_its_draft(self):
        """Morning without a choice (待归属), switch to B at 10: HR assigns the morning to A — the morning's draft gets A,
        the afternoon's keeps B. HEAD (B2-M3): one draft for the day, left without a package."""
        self.badge(self.at(6))                                             # no choice → 待归属
        with fixed_now(self.at(10)):
            C.switch_package(C.SwitchIn(work_package_id=self.dienst_b.id), user=self.wk_v, db=self.db)
        self.badge(self.at(14))
        draft_from_clock(self.db, self.today, self.today)
        am, pm = self.db.scalars(select(Timesheet).where(Timesheet.employee_id == self.v.id).order_by(Timesheet.start_time)).all()
        self.assertEqual((am.work_package_id, pm.work_package_id), (None, self.dienst_b.id))
        row = self.queue()["rows"][0]
        out = C.assign_unassigned(row["event_id"], C.UnassignedAssignIn(work_assignment_id=self.pa.id), self.hr, self.db)
        self.assertEqual((out["timesheets_linked"], out["timesheets_to_correct"]), ([am.ts_no], []))
        self.db.refresh(am)
        self.assertEqual(am.work_package_id, self.werk_a.id)


# ── F-P6: the 「同一仓多个驻场」 alert at most once per person and week ─────────────────────────────────────────────────────
class WeeklyAlertTests(TwoPackagesBase):
    def test_one_alert_per_person_and_week(self):
        """HEAD: one urgent alert per person and day (and warehouse)."""
        monday = self.today - timedelta(days=self.today.weekday() + 7)
        for day in (monday, monday + timedelta(days=2), monday + timedelta(days=4)):
            self.badge(self.at(7, day=day))
            self.badge(self.at(15, day=day))
        alerts = self.hr_alerts(C.UNASSIGNED_ALERT)
        self.assertEqual(len(alerts), 1)
        self.assertIn("同一仓多个驻场", alerts[0].subject)
        self.badge(self.at(7, day=monday + timedelta(days=7)))             # the next week: one more
        self.assertEqual(len(self.hr_alerts(C.UNASSIGNED_ALERT)), 2)
        self.assertEqual(len(self.queue()["rows"]), 4)                     # every shift is still in the queue


# ── F-P6: 同一天两个甲方 (Weisungsrecht review, read-only) ──────────────────────────────────────────────────────────────────
class TwoClientsReportTests(TwoPackagesBase):
    def test_people_who_worked_for_two_clients_at_one_site(self):
        """HEAD: no such list."""
        self.badge(self.at(6), work_package_id=self.werk_a.id)
        with fixed_now(self.at(10)):
            C.switch_package(C.SwitchIn(work_package_id=self.dienst_b.id), user=self.wk_v, db=self.db)
        self.badge(self.at(15))
        # S: both placements at W2 too, recorded by a roll call without a package (待归属) → found through the placements
        self.place(self.s, self.werk_a)
        self.place(self.s, self.dienst_b)
        self.db.commit()
        with fixed_now(self.at(7)):
            C.roll_call(C.RollCallIn(warehouse_code="W2", employee_ids=[self.s.id], clock_type="in"), user=self.admin, db=self.db)
            C.qr_punch(C.QrPunchIn(token="static-token-w1"), user=self.wk_p, db=self.db)   # P: one client only
        ops = User(username="ops", password_hash="x", display_name="Ops", role="operations_director", is_active=True)
        self.db.add(ops)
        self.db.commit()
        out = C.two_clients(day=self.today, user=ops, db=self.db)
        self.assertEqual([(r["emp_no"], r["warehouse_code"]) for r in out["rows"]], [("S1", "W2"), ("V1", "W2")])
        v = out["rows"][1]
        self.assertEqual([(c["packages"][0]["package_no"], c["clocked_hours"], c["from"]) for c in v["clients"]],
                         [("A-WERK", 4.0, ["打卡分段", "驻场"]), ("B-DIENST", 5.0, ["打卡分段", "驻场"])])
        self.assertEqual((v["switches"], v["has_aueg"]), (1, False))
        s = out["rows"][0]
        self.assertEqual(([c["from"] for c in s["clients"]], s["unassigned_open"]), ([["驻场"], ["驻场"]], 1))
        for role_user in (self.wk_v, self.wm2):
            with self.assertRaises(HTTPException) as ctx:
                C.two_clients(day=self.today, user=role_user, db=self.db)
            self.assertEqual(ctx.exception.status_code, 403)


# ── F-P2 (clock half): a placement that breaks the 0.3 rules that day is not linked ────────────────────────────────────
class BlockedPlacementPunchTests(Helpers):
    def test_aueg_package_without_a_company_waits_for_hr_and_is_never_refused(self):
        """P's only placement is AU-1, whose client contract has no company (0.3: AÜG only by Rental 579). HEAD: the
        QR punch linked the shift to AU-1 (billable as AÜG)."""
        with fixed_now(self.at(7)):
            r = C.qr_punch(C.QrPunchIn(token="static-token-w1"), user=self.wk_p, db=self.db)
        self.assertTrue(r["unassigned_site"])
        self.assertNotIn("签约公司", r["site_note"])                  # the worker sees the general note only
        with fixed_now(self.at(15)):
            C.qr_punch(C.QrPunchIn(token="static-token-w1"), user=self.wk_p, db=self.db)
        evs = self.events(self.p)
        self.assertEqual([(e.clock_type, e.work_assignment_id, e.work_package_id, e.unassigned_site) for e in evs],
                         [("in", None, None, True), ("out", None, None, True)])
        row = self.queue()["rows"][0]
        self.assertTrue(row["reason"].startswith(C.REASON_BLOCKED))
        self.assertIn("没有写签约公司", row["reason"])
        self.assertTrue(row["placements"][0]["blocked"])
        alert = self.hr_alerts(C.UNASSIGNED_ALERT)
        self.assertEqual(len(alert), 1)
        self.assertIn("违反派驻规则", alert[0].body)
        draft_from_clock(self.db, self.today, self.today)
        self.assertIsNone(self.db.scalar(select(Timesheet.work_package_id).where(Timesheet.employee_id == self.p.id)))
        self.assertEqual(self.db.scalar(select(Timesheet.hours).where(Timesheet.employee_id == self.p.id)), 8.0)  # pay goes on (1.7: no auto break)

    def test_permit_ended_under_an_open_aueg_placement(self):
        """Probe RS-S6 / R-gap: Rental 579's permit shortened in group admin while the AÜG placement runs. HEAD: the
        tablet, QR and GPS punches after the permit end kept linking to the AÜG package."""
        r579 = self.legal_aueg(self.p)
        with fixed_now(self.at(7)):
            self.assertFalse(C.qr_punch(C.QrPunchIn(token="static-token-w1"), user=self.wk_p, db=self.db)["unassigned_site"])
        r579.aueg_permit_unlimited, r579.aueg_permit_until = False, self.today
        self.db.commit()
        with fixed_now(self.at(15)):
            C.qr_punch(C.QrPunchIn(token="static-token-w1"), user=self.wk_p, db=self.db)
        tomorrow = self.today + timedelta(days=1)
        with fixed_now(self.at(7, day=tomorrow)):
            r = C.qr_punch(C.QrPunchIn(token="static-token-w1"), user=self.wk_p, db=self.db)
        self.assertTrue(r["unassigned_site"])
        ev = self.events(self.p)[-1]
        self.assertEqual((ev.work_date, ev.work_package_id), (tomorrow, None))
        self.assertIn("派遣许可", ev.site_resolution_note)


# ── F-P7: roll call names only people the caller can already see ─────────────────────────────────────────────────────
class RollCallPrivacyTests(Helpers):
    def setUp(self):
        super().setUp()
        self.tl = User(username="tl1", password_hash="x", display_name="TL Tom", role="team_leader", is_active=True)
        self.db.add(self.tl)
        self.db.flush()
        self.db.add(StaffScopeAssignment(user_id=self.tl.id, staff_role="team_leader", scope_type="work_package",
                                         work_package_id=self.aueg.id, effective_from=self.start, status="active"))
        self.db.commit()

    def test_outsiders_are_recorded_by_id_and_status_without_names(self):
        """HEAD: done[] and failed[] carried the name of anyone in the group, so names could be read out by id."""
        self.s.join_date = self.today + timedelta(days=3)          # not employed yet
        self.db.commit()
        with fixed_now(self.at(7)):
            r = C.roll_call(C.RollCallIn(warehouse_code="W1", employee_ids=[self.p.id, self.v.id, self.s.id, 999999],
                                         clock_type="in"), user=self.tl, db=self.db)
        done = {d["employee_id"]: d for d in r["done"]}
        self.assertEqual(done[self.p.id]["name"], self.p.name)                       # his own person: as before
        self.assertNotIn("name", done[self.v.id])
        self.assertEqual((done[self.v.id]["status"], done[self.v.id]["unassigned_site"]), ("recorded_unassigned", True))
        self.assertNotIn("site_reason", done[self.v.id])
        failed = {f["employee_id"]: f for f in r["failed"]}
        self.assertEqual(sorted(failed), sorted([self.s.id, 999999]))
        self.assertTrue(all("name" not in f for f in failed.values()))
        self.assertEqual((failed[self.s.id]["status"], failed[999999]["status"]), ("not_employed", "not_found"))
        self.assertNotIn(self.s.name, str(r))
        self.assertNotIn(self.v.name, str(r))
        with fixed_now(self.at(15)):
            r = C.roll_call(C.RollCallIn(warehouse_code="W1", employee_ids=[self.v.id], clock_type="out"), user=self.tl, db=self.db)
        self.assertNotIn("name", r["done"][0])
        audit = self.db.scalars(select(AuditLog).where(AuditLog.action == "clock_roll_call_outsider")).all()
        self.assertEqual(len(audit), 2)
        self.assertIn("V1", audit[0].detail)
        self.assertEqual(self.events(self.v)[0].recorded_by, "TL Tom")              # recorded as before (K3)


# ── F-P8: warn HR before the effective date ──────────────────────────────────────────────────────────────────────────
class SwitchPrewarnTests(Helpers):
    def test_a_home_only_hire_before_the_effective_date_is_announced_once(self):
        """HEAD: nothing until the first hourly run on the effective date, when the person is already blocked."""
        self.place(self.y, self.aueg)
        w9 = self.package("W9-1", "W9", "dienstvertrag")
        for emp in (self.v, self.p, self.s):
            self.place(emp, w9)
        self.db.commit()
        eff = self.today + timedelta(days=3)
        C.set_site_access(C.SiteAccessIn(enabled=True, placements_added=True, lawyer_cases_handed_over=True,
                                         effective_from=eff), user=self.admin, db=self.db)
        nina = Employee(emp_no="N1", name="New Nina", status="active", source_type="own", primary_warehouse="W2",
                        join_date=self.today)
        self.db.add(nina)
        self.db.commit()
        at = lambda day: datetime(day.year, day.month, day.day, 9, 0, tzinfo=TZ)   # noqa: E731
        C.escalate_missing_clock_out_tasks(self.db, now=at(self.today))
        warned = self.hr_alerts(S.SWITCH_PREWARN)
        self.assertEqual(len(warned), 1)
        self.assertIn("New Nina（N1）在 W2", warned[0].body)
        self.assertIn("生效日起会被挡住", warned[0].body)
        self.assertEqual(self.hr_alerts(S.SWITCH_ALERT), [])
        # the next hours and days before the effective date: once per row
        C.escalate_missing_clock_out_tasks(self.db, now=at(self.today))
        self.assertEqual(S.alert_new_blocking_rows(self.db, self.today + timedelta(days=1)), 0)
        self.assertEqual(len(self.hr_alerts(S.SWITCH_PREWARN)), 1)
        # placed → forgotten; the placement cancelled → warned again
        wa = self.place(nina, self.werk, start=eff)
        self.db.commit()
        self.assertEqual(S.alert_new_blocking_rows(self.db, self.today + timedelta(days=1)), 0)
        wa.status = "cancelled"
        self.db.commit()
        self.assertEqual(S.alert_new_blocking_rows(self.db, self.today + timedelta(days=2)), 1)
        self.assertEqual(len(self.hr_alerts(S.SWITCH_PREWARN)), 2)
        # on the effective date the B2-P11 alert follows as before
        C.escalate_missing_clock_out_tasks(self.db, now=at(eff))
        self.assertEqual(len(self.hr_alerts(S.SWITCH_ALERT)), 1)


if __name__ == "__main__":
    unittest.main()
