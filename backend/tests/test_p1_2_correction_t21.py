"""T-21 (issue #128, findings of the real-database check T-17 on plan item 1.2 打卡更正):

F-14  a clock-out could be added before the day's first punch (a night shift's clock-out entered without 「次日」): the
      day read 「下班、上班」, gave no timesheet, and the worker was still told the correction took effect;
F-16  whoever may correct a punch could not list the punches (a void needs the punch id);
and   a worker's request is checked when it is filed (not only when approved), goes to the people who can decide it,
      and the messages name the person and the real age of an open day."""
import asyncio
import json
import unittest
from datetime import datetime, time, timedelta

import httpx
from fastapi import FastAPI, HTTPException
from sqlalchemy import select, text

from backend.models.audit_log import AuditLog
from backend.models.clock import ClockCorrection, ClockEvent
from backend.models.clock_correction_case import ClockCorrectionCase, ClockCorrectionCaseEvent
from backend.models.domain import StaffScopeAssignment
from backend.models.employee import Employee
from backend.models.domain import WorkPackage
from backend.models.message import SystemMessage
from backend.models.system_setting import SystemSetting
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.routers import clock as C
from backend.schemas.clock import ClockPunchIn
from backend.schemas.clock_correction_case import CaseActionIn
from backend.services import clock_correction_cases as CC
from backend.services import clock_corrections as S
from backend.services import sites as site_rules
from backend.tests.test_p0_site_access import BADGE2, TZ, SiteBase


class CorrectionT21Tests(SiteBase):
    def when(self, day, hh, mm=0):
        return datetime.combine(day, time(hh, mm), tzinfo=TZ)

    def leader_add(self, clock_type, day, at, now=None, user=None, **kw):
        body = C.CorrectionIn(employee_id=kw.pop("employee_id", self.y.id), kind="add", clock_type=clock_type, work_date=day,
                              clock_time=at, warehouse_code="W1", reason="和本人核对后补录", **kw)
        return C.create_correction(self.db, user or self.wm1, body, now or self.when(self.today, 10))

    def worker_request(self, kind, clock_type, day, at, now=None, user=None, **kw):
        kw.setdefault("reason", "手机没电漏打卡了")
        body = C.CorrectionRequestIn(kind=kind, clock_type=clock_type, work_date=day, clock_time=at, warehouse_code="W1", **kw)
        return C.request_correction(self.db, user or self.wk_y, body, now or self.when(self.today, 10))

    def events(self, day, emp=None):
        return [(e.clock_type, e.clock_time[:5]) for e in self.db.scalars(select(ClockEvent).where(
            ClockEvent.employee_id == (emp or self.y).id, ClockEvent.work_date == day, ClockEvent.voided_at.is_(None))
            .order_by(ClockEvent.order_key, ClockEvent.id))]

    def timesheets(self, day, emp=None):
        return list(self.db.scalars(select(Timesheet).where(Timesheet.employee_id == (emp or self.y).id,
                                                            Timesheet.work_date == day).order_by(Timesheet.id)))

    def void(self, event, user=None, now=None):
        body = C.CorrectionIn(employee_id=event.employee_id, kind="void", clock_type=event.clock_type, work_date=event.work_date,
                              clock_time=event.clock_time[:5], warehouse_code=event.warehouse_code, event_id=event.id,
                              reason="时间记错了要作废")
        return C.create_correction(self.db, user or self.wm1, body, now or self.when(self.today, 10, 30))

    def package_leader(self):
        """A team leader appointed to the AÜG package at W1 (P is placed on it), with no warehouse appointment."""
        tl = User(username="tl1", password_hash="x", display_name="Team Lead", role="team_leader", is_active=True)
        self.db.add(tl)
        self.db.flush()
        self.db.add(StaffScopeAssignment(user_id=tl.id, staff_role="team_leader", scope_type="work_package",
                                         work_package_id=self.aueg.id, effective_from=self.start, status="active"))
        self.db.commit()
        return tl

    def corrections(self):
        return list(self.db.scalars(select(ClockCorrection).order_by(ClockCorrection.id)))

    def messages(self, **where):
        stmt = select(SystemMessage).order_by(SystemMessage.id)
        for key, value in where.items():
            stmt = stmt.where(getattr(SystemMessage, key) == value)
        return list(self.db.scalars(stmt))

    # ── F-14 ──

    def test_a_clock_out_before_the_first_punch_is_refused_and_nothing_is_kept(self):
        d = self.today - timedelta(days=2)
        self.leader_add("in", d, "15:00")
        before = len(self.messages())
        with self.assertRaises(HTTPException) as bad:
            self.leader_add("out", d, "08:00")
        self.assertEqual(bad.exception.status_code, 409)
        self.assertIn("次日", bad.exception.detail)
        self.assertEqual(self.events(d), [("in", "15:00")])
        self.assertEqual(len(self.corrections()), 1)            # the refused one left no row
        self.assertEqual(len(self.messages()), before)          # and nobody was told it took effect

    def test_night_shift_clock_out_needs_next_day_and_then_gives_the_timesheet(self):
        d = self.today - timedelta(days=2)
        self.leader_add("in", d, "22:00")
        with self.assertRaises(HTTPException) as bad:
            self.leader_add("out", d, "05:00")                  # 05:00 on the work date is before the 22:00 clock-in
        self.assertEqual(bad.exception.status_code, 409)
        done = self.leader_add("out", d, "05:00", day_offset=1)
        self.assertEqual(done["status"], "applied")
        self.assertEqual(self.events(d), [("in", "22:00"), ("out", "05:00")])
        (ts,) = self.db.scalars(select(Timesheet).where(Timesheet.employee_id == self.y.id, Timesheet.work_date == d)).all()
        self.assertEqual(ts.hours, self.real_hours(d, "22:00", "05:00"))

    def test_a_lone_clock_out_on_an_empty_day_is_still_possible_and_completed_by_the_clock_in(self):
        d = self.today - timedelta(days=2)
        self.leader_add("out", d, "17:00")                      # forgot both: either order works
        self.leader_add("in", d, "08:00")
        self.assertEqual(self.events(d), [("in", "08:00"), ("out", "17:00")])

    def test_an_earlier_segment_nobody_punched_can_still_be_added(self):
        """11:00–15:00 was punched, 06:00–10:00 was not. Its clock-out goes in first (a clock-in at 06:00 would stand
        next to the 11:00 clock-in), so a clock-out before the first punch is refused only while the shift is open."""
        d = self.today - timedelta(days=2)
        self.leader_add("in", d, "11:00")
        self.leader_add("out", d, "15:00")
        between = self.leader_add("out", d, "10:00")
        self.assertEqual((between["status"], between["day_state"]), ("applied", "unpaired"))
        self.assertEqual(self.timesheets(d), [])                # unpaired for the moment: no timesheet …
        told = self.messages(subject="打卡更正已生效，请核对", recipient="wy")[-1]
        self.assertIn("还不成对", told.body)                    # … and the worker is told so, not just 「已生效」
        done = self.leader_add("in", d, "06:00")
        self.assertEqual(done["day_state"], "complete")
        self.assertEqual(self.events(d), [("in", "06:00"), ("out", "10:00"), ("in", "11:00"), ("out", "15:00")])
        self.assertEqual(sum(t.hours for t in self.timesheets(d)), 8.0)
        self.assertNotIn("还不成对", self.messages(subject="打卡更正已生效，请核对", recipient="wy")[-1].body)

    def test_a_clock_in_after_a_clock_out_that_heads_the_day_is_refused(self):
        """The mirror of F-14: 「下班 06:00、上班 22:00」 can never pair up."""
        d = self.today - timedelta(days=2)
        with self.assertRaises(HTTPException) as bad:           # a night shift is entered clock-in first
            self.leader_add("out", d, "06:00", day_offset=1)
        self.assertEqual((bad.exception.status_code, bad.exception.detail), (409, S.NEXT_DAY_NEEDS_SHIFT))
        self.leader_add("out", d, "06:00")                      # entered on the work date instead
        with self.assertRaises(HTTPException) as bad:
            self.leader_add("in", d, "22:00")
        self.assertEqual((bad.exception.status_code, bad.exception.detail), (409, S.IN_AFTER_LEADING_OUT))
        self.assertEqual(self.events(d), [("out", "06:00")])
        self.leader_add("in", d, "05:00")                       # before it is fine
        self.assertEqual(self.events(d), [("in", "05:00"), ("out", "06:00")])

    def test_the_clock_in_of_a_night_shift_can_be_corrected(self):
        """Void 22:00, add 21:00. With the clock-in gone the 06:00 clock-out heads the day; it was punched the next
        morning and is still read there, so the new clock-in goes before it. Live punches and correction punches."""
        d = self.today - timedelta(days=3)
        self.kiosk(self.at(22, 0, d))                           # live, at the tablet
        self.kiosk(self.at(6, 0, d + timedelta(days=1)))
        self.assertEqual(self.events(d), [("in", "22:00"), ("out", "06:00")])
        first = self.db.scalar(select(ClockEvent).where(ClockEvent.employee_id == self.y.id, ClockEvent.clock_type == "in"))
        gone = self.void(first)
        self.assertEqual(gone["day_state"], "unpaired")
        view = S.day_punches(self.db, self.wm1, d, self.when(self.today, 11), self.y.id)
        self.assertEqual([(x["clock_type"], x["day_offset"], x["voided"]) for x in view["punches"]],
                         [("in", 0, True), ("out", 1, False)])   # the clock-out is still shown as 「次日」
        done = self.leader_add("in", d, "21:00", now=self.when(self.today, 11))
        self.assertEqual(done["day_state"], "complete")
        self.assertEqual(self.events(d), [("in", "21:00"), ("out", "06:00")])
        (ts,) = self.timesheets(d)
        self.assertEqual((ts.start_time[:5], ts.end_time[:5]), ("21:00", "06:00"))
        # the same with punches that were themselves entered as corrections
        d2 = self.today - timedelta(days=5)
        wrong = self.leader_add("in", d2, "22:00")
        self.leader_add("out", d2, "06:00", day_offset=1)
        self.void(self.db.get(ClockEvent, wrong["event_id"]))
        self.leader_add("in", d2, "22:30", now=self.when(self.today, 11))
        self.assertEqual(self.events(d2), [("in", "22:30"), ("out", "06:00")])
        self.assertEqual(len(self.timesheets(d2)), 1)

    def test_the_worker_can_ask_for_that_night_shift_correction_in_one_go(self):
        d = self.today - timedelta(days=2)
        wrong = self.leader_add("in", d, "22:00")
        self.leader_add("out", d, "06:00", day_offset=1)
        void = self.worker_request("void", "in", d, "22:00", event_id=wrong["event_id"])
        add = self.worker_request("add", "in", d, "21:00")
        C.approve_correction(self.db, self.wm1, void["id"], self.when(self.today, 11))
        C.approve_correction(self.db, self.wm1, add["id"], self.when(self.today, 11, 5))
        self.assertEqual(self.events(d), [("in", "21:00"), ("out", "06:00")])

    # ── a worker's request is checked when it is filed ──

    def test_request_that_could_never_be_approved_is_refused_when_filed(self):
        d = self.today - timedelta(days=2)
        self.leader_add("in", d, "22:00")
        with self.assertRaises(HTTPException) as bad:
            self.worker_request("add", "out", d, "05:00")       # the same mistake by the worker: told at once
        self.assertEqual(bad.exception.status_code, 409)
        self.assertEqual([c.status for c in self.corrections()], ["applied"])
        ok = self.worker_request("add", "out", d, "05:00", day_offset=1)
        self.assertEqual(ok["status"], "pending_approval")
        self.assertEqual(self.events(d), [("in", "22:00")])     # a request changes no punch

    def test_void_the_wrong_punch_and_add_the_right_one_can_be_filed_together(self):
        d = self.today - timedelta(days=2)
        self.leader_add("in", d, "08:00")
        wrong = self.leader_add("out", d, "12:00")
        with self.assertRaises(HTTPException) as bad:           # without the void: told to void the wrong one first
            self.worker_request("add", "out", d, "17:00")
        self.assertIn("先作废", bad.exception.detail)
        void = self.worker_request("void", "out", d, "12:00", event_id=wrong["event_id"])
        add = self.worker_request("add", "out", d, "17:00")     # the punch asked to be voided no longer stands in the way
        self.assertEqual((void["status"], add["status"]), ("pending_approval", "pending_approval"))
        C.approve_correction(self.db, self.wm1, void["id"], self.when(self.today, 11))
        C.approve_correction(self.db, self.wm1, add["id"], self.when(self.today, 11, 5))
        self.assertEqual(self.events(d), [("in", "08:00"), ("out", "17:00")])

    def test_a_clock_in_and_its_clock_out_can_be_asked_for_together(self):
        """The check at filing reads the day with the requests already waiting, in the order they were filed."""
        d = self.today - timedelta(days=2)
        first = self.worker_request("add", "in", d, "22:00")    # a whole night shift forgotten
        with self.assertRaises(HTTPException) as bad:           # the wrong variant is refused now, not at approval
            self.worker_request("add", "out", d, "06:00")
        self.assertEqual((bad.exception.status_code, bad.exception.detail), (409, S.OUT_BEFORE_OPEN_SHIFT))
        second = self.worker_request("add", "out", d, "06:00", day_offset=1)
        self.assertEqual((first["status"], second["status"]), ("pending_approval", "pending_approval"))
        self.assertEqual(self.events(d), [])                    # requests change no punch
        C.approve_correction(self.db, self.wm1, first["id"], self.when(self.today, 11))
        C.approve_correction(self.db, self.wm1, second["id"], self.when(self.today, 11, 5))
        self.assertEqual(self.events(d), [("in", "22:00"), ("out", "06:00")])
        self.assertEqual(self.timesheets(d)[0].hours, self.real_hours(d, "22:00", "06:00"))
        # the second half of a day after the break: clock-in back and clock-out
        d2 = self.today - timedelta(days=4)
        self.leader_add("in", d2, "06:00")
        self.leader_add("out", d2, "10:00")
        back = self.worker_request("add", "in", d2, "11:00")
        leave = self.worker_request("add", "out", d2, "15:00")
        C.approve_correction(self.db, self.wm1, back["id"], self.when(self.today, 11, 10))
        C.approve_correction(self.db, self.wm1, leave["id"], self.when(self.today, 11, 15))
        self.assertEqual(self.events(d2), [("in", "06:00"), ("out", "10:00"), ("in", "11:00"), ("out", "15:00")])

    def test_the_same_request_twice_is_refused(self):
        d = self.today - timedelta(days=1)
        wrong = self.leader_add("in", d, "08:00")
        self.worker_request("add", "out", d, "16:00")
        self.worker_request("void", "in", d, "08:00", event_id=wrong["event_id"])
        told = len(self.messages(subject="打卡更正申请待审批"))
        for kind, clock_type, at, extra in (("add", "out", "16:00", {}), ("void", "in", "08:00", {"event_id": wrong["event_id"]})):
            with self.assertRaises(HTTPException) as bad:
                self.worker_request(kind, clock_type, d, at, **extra)
            self.assertEqual(bad.exception.status_code, 409)
            self.assertIn("已经在等待审批", bad.exception.detail)
        self.assertEqual(len(self.corrections()), 3)            # the leader's punch and the two requests
        self.assertEqual(len(self.messages(subject="打卡更正申请待审批")), told)

    def test_a_visitor_can_replace_the_only_punch_that_shows_they_were_there(self):
        """V belongs to W9 and was at W1 once (待归属). Voiding that punch must not take away the ground for its
        replacement: the request is accepted when filed and can be approved after the void."""
        d = self.today - timedelta(days=1)
        self.kiosk(self.at(8, 0, d), badge=BADGE2)
        (punch,) = [e for e in SiteBase.events(self, self.v)]
        void = self.worker_request("void", "in", d, "08:00", user=self.wk_v, event_id=punch.id)
        add = self.worker_request("add", "in", d, "07:00", user=self.wk_v)
        C.approve_correction(self.db, self.wm1, void["id"], self.when(self.today, 11))
        done = C.approve_correction(self.db, self.wm1, add["id"], self.when(self.today, 11, 5))
        self.assertEqual(done["status"], "applied")
        self.assertEqual(self.events(d, self.v), [("in", "07:00")])

    def test_request_on_a_day_with_submitted_hours_is_refused_when_filed(self):
        d = self.today - timedelta(days=2)
        self.leader_add("in", d, "08:00")
        self.leader_add("out", d, "16:00")
        ts = self.db.scalar(select(Timesheet).where(Timesheet.employee_id == self.y.id, Timesheet.work_date == d))
        ts.approval_status = "wh_pending"
        self.db.commit()
        rows, msgs = len(self.corrections()), len(self.messages())
        with self.assertRaises(HTTPException) as bad:
            self.worker_request("add", "in", d, "07:00")
        self.assertEqual((bad.exception.status_code, bad.exception.detail), (409, S.SUBMITTED_DAY))
        self.assertEqual((len(self.corrections()), len(self.messages())), (rows, msgs))

    def test_requests_are_read_in_the_order_they_were_filed(self):
        """08:00–12:00 was punched; it really was 07:00–12:00 and 13:00–17:00. The clock-in back at 13:00 is filed
        before the void of 08:00 and fits only while that punch is still there."""
        d = self.today - timedelta(days=2)
        wrong = self.leader_add("in", d, "08:00")
        self.leader_add("out", d, "12:00")
        asked = [self.worker_request("add", "in", d, "13:00"),
                 self.worker_request("void", "in", d, "08:00", event_id=wrong["event_id"]),
                 self.worker_request("add", "in", d, "07:00"),
                 self.worker_request("add", "out", d, "17:00")]
        self.assertTrue(all(a["status"] == "pending_approval" for a in asked))
        for k, a in enumerate(asked):
            C.approve_correction(self.db, self.wm1, a["id"], self.when(self.today, 11, k))
        self.assertEqual(self.events(d), [("in", "07:00"), ("out", "12:00"), ("in", "13:00"), ("out", "17:00")])
        self.assertEqual(sum(t.hours for t in self.timesheets(d)), 9.0)

    def test_the_worker_can_take_a_waiting_request_back(self):
        d = self.today - timedelta(days=1)
        self.leader_add("in", d, "08:00")
        typo = self.worker_request("add", "out", d, "16:00")
        with self.assertRaises(HTTPException) as bad:           # the typo is in the way — and the text says so,
            self.worker_request("add", "out", d, "17:00")       # not 「先作废」 a punch that does not exist
        self.assertEqual((bad.exception.status_code, bad.exception.detail), (409, S.CLASHES_WITH_WAITING))
        for other in (self.wk_v, self.wm1, self.hr):            # nobody else takes it back for them
            with self.assertRaises(HTTPException) as bad:
                C.withdraw_correction(self.db, other, typo["id"], self.when(self.today, 10, 5))
            self.assertEqual(bad.exception.status_code, 403)
        gone = C.withdraw_correction(self.db, self.wk_y, typo["id"], self.when(self.today, 10, 10))
        self.assertEqual((gone["status"], gone["withdrawn"], gone["reject_reason"]), ("rejected", True, "本人撤回"))
        (row,) = [r for r in C.correction_list(skip=0, limit=100, user=self.wm1, db=self.db) if r["id"] == typo["id"]]
        self.assertEqual((row["status"], row["withdrawn"], row["reject_reason"]), ("rejected", True, "本人撤回"))
        for again in (lambda: C.withdraw_correction(self.db, self.wk_y, typo["id"], self.when(self.today, 10, 11)),
                      lambda: C.approve_correction(self.db, self.wm1, typo["id"], self.when(self.today, 10, 12))):
            with self.assertRaises(HTTPException) as bad:       # taken back is final
                again()
            self.assertEqual(bad.exception.status_code, 409)
        right = self.worker_request("add", "out", d, "17:00", now=self.when(self.today, 10, 15))
        C.approve_correction(self.db, self.wm1, right["id"], self.when(self.today, 11))
        self.assertEqual(self.events(d), [("in", "08:00"), ("out", "17:00")])
        # the same when the punch that would be in the way is one they already asked to void
        d2 = self.today - timedelta(days=2)
        self.leader_add("in", d2, "08:00")
        wrong = self.leader_add("out", d2, "12:00")
        self.worker_request("void", "out", d2, "12:00", event_id=wrong["event_id"])
        self.worker_request("add", "out", d2, "16:00")          # the typo
        with self.assertRaises(HTTPException) as bad:
            self.worker_request("add", "out", d2, "17:00")
        self.assertEqual((bad.exception.status_code, bad.exception.detail), (409, S.CLASHES_WITH_WAITING))
        applied = self.leader_add("in", self.today - timedelta(days=3), "08:00")
        with self.assertRaises(HTTPException) as bad:           # only a waiting request of their own, nothing a lead applied
            C.withdraw_correction(self.db, self.wk_y, applied["id"], self.when(self.today, 11, 5))
        self.assertEqual(bad.exception.status_code, 403)

    def test_a_clock_out_after_yesterdays_open_shift_belongs_to_yesterday(self):
        """F-14 seen from the next day: the night shift's missing clock-out entered on its calendar date."""
        d = self.today - timedelta(days=3)
        nxt = d + timedelta(days=1)
        self.leader_add("in", d, "22:00")                       # the clock-out at 06:00 was forgotten
        self.leader_add("in", nxt, "22:00")
        self.leader_add("out", nxt, "06:00", day_offset=1)      # the next night is complete: 8 h
        night = self.real_hours(nxt, "22:00", "06:00")
        self.assertEqual(self.timesheets(nxt)[0].hours, night)
        for ask in (lambda: self.leader_add("out", nxt, "06:00"), lambda: self.worker_request("add", "out", nxt, "06:00")):
            with self.assertRaises(HTTPException) as bad:
                ask()
            self.assertEqual((bad.exception.status_code, bad.exception.detail), (409, S.OUT_CLOSES_YESTERDAY))
        self.assertEqual(self.timesheets(nxt)[0].hours, night)  # the next night kept its timesheet
        self.leader_add("out", d, "06:00", day_offset=1)        # as the text says: yesterday + 「次日」
        self.assertEqual(self.timesheets(d)[0].hours, self.real_hours(d, "22:00", "06:00"))
        self.leader_add("out", nxt, "21:00")                    # yesterday is closed now: an earlier segment of the day
        self.leader_add("in", nxt, "20:00")                     # can be added again, clock-out first
        self.assertEqual(self.events(nxt), [("in", "20:00"), ("out", "21:00"), ("in", "22:00"), ("out", "06:00")])

    def test_an_earlier_segment_can_be_added_while_todays_shift_is_running(self):
        now = self.when(self.today, 14, 30)
        self.kiosk(self.at(14, 0))                              # at work since 14:00
        first = self.leader_add("out", self.today, "10:00", now=now)       # 「次日 10:00」 is still in the future:
        self.assertEqual(first["day_state"], "unpaired")                   # it cannot be a night shift's clock-out
        done = self.leader_add("in", self.today, "06:00", now=now)
        self.assertEqual(done["day_state"], "running")          # nothing is missing, the shift just has not ended
        self.assertNotIn("还不成对", self.messages(subject="打卡更正已生效，请核对", recipient="wy")[-1].body)
        self.assertEqual(self.events(self.today), [("in", "06:00"), ("out", "10:00"), ("in", "14:00")])

    def test_todays_forgotten_clock_in_is_not_called_unpaired(self):
        done = self.leader_add("in", self.today, "08:00", now=self.when(self.today, 10))
        self.assertEqual(done["day_state"], "running")
        self.assertNotIn("还不成对", self.messages(subject="打卡更正已生效，请核对", recipient="wy")[-1].body)
        pause = self.leader_add("out", self.today, "12:00", now=self.when(self.today, 13))
        self.db.get(ClockEvent, pause["event_id"]).reason = "break"
        self.db.commit()
        back = self.leader_add("in", self.today, "12:30", now=self.when(self.today, 13))    # the forgotten return
        self.assertEqual(back["day_state"], "running")          # 上班、休息、返岗: at work again, nothing missing
        old = self.leader_add("in", self.today - timedelta(days=2), "08:00")
        self.assertEqual(old["day_state"], "unpaired")          # two days ago is not 「still at work」
        self.assertIn("还不成对", self.messages(subject="打卡更正已生效，请核对", recipient="wy")[-1].body)

    def test_a_shift_open_on_a_break_counts_as_open(self):
        d = self.today - timedelta(days=2)
        self.leader_add("in", d, "22:00")
        pause = self.leader_add("out", d, "01:00", day_offset=1)
        self.db.get(ClockEvent, pause["event_id"]).reason = "break"       # a break clock-out, no return punch
        self.db.commit()
        with self.assertRaises(HTTPException) as bad:
            self.leader_add("out", d, "06:00")
        self.assertEqual((bad.exception.status_code, bad.exception.detail), (409, S.OUT_BEFORE_OPEN_SHIFT_BREAK))
        # the advice leads somewhere: the return after the break, then the clock-out (next day), or void the break
        self.leader_add("in", d, "01:30", day_offset=1)
        self.assertEqual(self.leader_add("out", d, "06:00", day_offset=1)["day_state"], "complete")
        d2 = self.today - timedelta(days=4)
        self.leader_add("in", d2, "22:00")
        pause2 = self.leader_add("out", d2, "01:00", day_offset=1)
        self.db.get(ClockEvent, pause2["event_id"]).reason = "break"
        self.db.commit()
        self.void(self.db.get(ClockEvent, pause2["event_id"]))
        self.assertEqual(self.leader_add("out", d2, "06:00", day_offset=1)["day_state"], "complete")

    def test_the_advice_for_yesterdays_shift_that_stands_on_a_break_leads_somewhere(self):
        d = self.today - timedelta(days=3)
        nxt = d + timedelta(days=1)
        self.leader_add("in", d, "22:00")
        pause = self.leader_add("out", d, "01:00", day_offset=1)
        self.db.get(ClockEvent, pause["event_id"]).reason = "break"       # the worker tapped Pause and went home
        self.db.commit()
        for ask in (lambda: self.leader_add("out", nxt, "06:00"), lambda: self.worker_request("add", "out", nxt, "06:00")):
            with self.assertRaises(HTTPException) as bad:                 # entered on its calendar date
                ask()
            self.assertEqual((bad.exception.status_code, bad.exception.detail), (409, S.OUT_CLOSES_YESTERDAY_BREAK))
        self.leader_add("in", d, "01:30", day_offset=1)                   # as the text says: the return, yesterday + 次日
        self.assertEqual(self.leader_add("out", d, "06:00", day_offset=1)["day_state"], "complete")
        self.assertEqual(self.timesheets(d)[0].hours, self.real_hours(d, "22:00", "06:00", break_minutes=30))
        # … or void the break clock-out and enter an ordinary one
        d2 = self.today - timedelta(days=6)
        self.leader_add("in", d2, "22:00")
        pause2 = self.leader_add("out", d2, "01:00", day_offset=1)
        self.db.get(ClockEvent, pause2["event_id"]).reason = "break"
        self.db.commit()
        self.void(self.db.get(ClockEvent, pause2["event_id"]))
        self.assertEqual(self.leader_add("out", d2, "06:00", day_offset=1)["day_state"], "complete")
        self.assertEqual(self.timesheets(d2)[0].hours, self.real_hours(d2, "22:00", "06:00"))

    def test_requests_see_the_day_before_as_it_will_be(self):
        """A night shift forgotten entirely: the clock-in is filed on the work date, the clock-out on the next calendar
        date without 「次日」. The second would be refused when approved (it belongs to yesterday's shift), so it is
        refused when filed — yesterday's waiting request counts."""
        d = self.today - timedelta(days=3)
        nxt = d + timedelta(days=1)
        self.worker_request("add", "in", d, "22:00")
        with self.assertRaises(HTTPException) as bad:
            self.worker_request("add", "out", nxt, "05:00")
        self.assertEqual((bad.exception.status_code, bad.exception.detail), (409, S.OUT_CLOSES_YESTERDAY))
        ok = self.worker_request("add", "out", d, "05:00", day_offset=1)
        self.assertEqual(ok["status"], "pending_approval")
        for k, a in enumerate(self.corrections()):
            C.approve_correction(self.db, self.wm1, a.id, self.when(self.today, 11, k))
        self.assertEqual(self.events(d), [("in", "22:00"), ("out", "05:00")])
        self.assertEqual(self.timesheets(d)[0].hours, self.real_hours(d, "22:00", "05:00"))

    def test_a_typo_is_named_even_when_the_request_builds_on_another_waiting_one(self):
        d = self.today - timedelta(days=2)
        self.worker_request("add", "in", d, "22:00")
        self.worker_request("add", "out", d, "05:00", day_offset=1)       # meant 06:00
        with self.assertRaises(HTTPException) as bad:
            self.worker_request("add", "out", d, "06:00", day_offset=1)
        self.assertEqual((bad.exception.status_code, bad.exception.detail), (409, S.CLASHES_WITH_WAITING))

    def test_the_same_punch_with_a_pointless_fold_is_the_same_request(self):
        d = self.today - timedelta(days=1)
        self.leader_add("in", d, "08:00")
        self.worker_request("add", "out", d, "17:00")
        with self.assertRaises(HTTPException) as bad:                     # time_fold means nothing at 17:00
            self.worker_request("add", "out", d, "17:00", time_fold=1)
        self.assertEqual(bad.exception.status_code, 409)
        self.assertIn("已经在等待审批", bad.exception.detail)

    def test_a_day_takes_a_limited_number_of_waiting_requests(self):
        d = self.today - timedelta(days=2)
        for k in range(S.MAX_WAITING_PER_DAY):                            # in 06:00, out 06:30, in 07:00 … all fit
            self.worker_request("add", "in" if k % 2 == 0 else "out", d, f"{6 + k // 2:02d}:{'00' if k % 2 == 0 else '30'}")
        before = len(self.corrections())
        with self.assertRaises(HTTPException) as bad:
            self.worker_request("add", "in", d, "17:00")
        self.assertEqual((bad.exception.status_code, bad.exception.detail), (409, S.TOO_MANY_WAITING))
        self.assertEqual(len(self.corrections()), before)

    def test_the_approvers_are_told_what_was_asked(self):
        d = self.today - timedelta(days=1)
        self.leader_add("in", d, "08:00")
        self.worker_request("add", "out", d, "16:00")
        (msg,) = self.messages(subject="打卡更正申请待审批")
        self.assertIn("补下班卡", msg.body)
        self.assertIn("16:00", msg.body)

    def test_a_voided_punch_of_the_next_morning_is_listed_on_its_own_day(self):
        d = self.today - timedelta(days=2)
        self.leader_add("in", d, "22:00")
        out = self.leader_add("out", d, "05:00", day_offset=1)
        self.void(self.db.get(ClockEvent, out["event_id"]))
        view = S.day_punches(self.db, self.wm1, d, self.when(self.today, 11), self.y.id)
        self.assertEqual([(x["clock_type"], x["day_offset"], x["voided"]) for x in view["punches"]],
                         [("in", 0, False), ("out", 1, True)])             # not 05:00 on the work date, before the clock-in

    def test_a_next_day_clock_in_with_nothing_before_it_is_its_own_day(self):
        d = self.today - timedelta(days=3)
        self.kiosk(self.at(23, 50, d))
        self.kiosk(self.at(8, 0, d + timedelta(days=1)))
        first = self.db.scalar(select(ClockEvent).where(ClockEvent.employee_id == self.y.id, ClockEvent.clock_type == "in"))
        self.void(first)
        with self.assertRaises(HTTPException) as bad:           # really clocked in at 00:10 the next day
            self.leader_add("in", d, "00:10", day_offset=1, now=self.when(self.today, 11))
        self.assertEqual((bad.exception.status_code, bad.exception.detail), (409, S.NEXT_DAY_IN_IS_ITS_OWN_DAY))

    def test_the_next_day_reading_follows_the_wall_clock_on_clock_change_days(self):
        from datetime import date
        from types import SimpleNamespace as P
        # 27 March 2027 06:00 → the next morning is already summer time: 28 March 06:00 CEST = 04:00 UTC (not 05:00)
        self.assertEqual(S._next_day_instant(P(work_date=date(2027, 3, 27), clock_time="06:00", day_offset=0)),
                         datetime(2027, 3, 28, 4, 0))
        # 30 October 2027: the next morning is winter time again: 31 October 06:00 CET = 05:00 UTC (not 04:00)
        self.assertEqual(S._next_day_instant(P(work_date=date(2027, 10, 30), clock_time="06:00", day_offset=0)),
                         datetime(2027, 10, 31, 5, 0))
        self.assertEqual(S._next_day_instant(P(work_date=date(2027, 3, 26), clock_time="06:00", day_offset=1)),
                         datetime(2027, 3, 28, 4, 0))

    def test_a_day_is_complete_when_every_warehouse_pairs_up(self):
        from types import SimpleNamespace as P
        d = self.today - timedelta(days=2)
        now = self.when(self.today, 10)

        def punch(kind, at, wh, reason=None):
            return P(clock_type=kind, clock_time=at + ":00", work_date=d, warehouse_code=wh, reason=reason,
                     created_at=None, voided_at=None, clock_method="gps")
        self.assertEqual(S._day_state([], now), "empty")
        self.assertEqual(S._day_state([punch("in", "06:00", "W1"), punch("out", "10:00", "W1"),
                                       punch("in", "11:00", "W2"), punch("out", "15:00", "W2")], now), "complete")
        # an in at one warehouse and an out at another pair up as a day, but no warehouse gets a timesheet
        self.assertEqual(S._day_state([punch("in", "06:00", "W1"), punch("out", "15:00", "W2")], now), "unpaired")
        self.assertEqual(S._day_state([punch("in", "06:00", "W1"), punch("out", "10:00", "W1"),
                                       punch("in", "11:00", "W2")], now), "unpaired")          # two days old: not running
        self.assertEqual(S._day_state([punch("in", "06:00", "W1"), punch("out", "10:00", "W1", "break")], now), "unpaired")

    def test_no_punch_is_added_after_the_leaving_date(self):
        self.y.leave_date = self.today - timedelta(days=3)
        self.y.status = "inactive"
        self.db.commit()
        for ask in (lambda: self.leader_add("in", self.today - timedelta(days=2), "08:00"),
                    lambda: self.worker_request("add", "in", self.today - timedelta(days=2), "08:00")):
            with self.assertRaises(HTTPException) as bad:
                ask()
            self.assertIn(bad.exception.status_code, (404, 409))           # the worker's login no longer resolves
        with self.assertRaises(HTTPException) as bad:
            self.leader_add("in", self.today - timedelta(days=2), "08:00")
        self.assertEqual((bad.exception.status_code, bad.exception.detail), (409, S.AFTER_LEAVING))
        done = self.leader_add("in", self.today - timedelta(days=3), "08:00")   # the last working day itself stays correctable
        self.assertEqual(done["status"], "applied")
        self.assertEqual(self.events(self.today - timedelta(days=2)), [])

    def test_a_site_refusal_is_given_in_the_service_s_own_words(self):
        d = self.today - timedelta(days=1)
        with self.assertRaises(HTTPException) as bad:           # W2's manager at W1
            self.leader_add("in", d, "08:00", user=self.wm2)
        self.assertEqual((bad.exception.status_code, bad.exception.detail), (403, S.OUTSIDE_MY_SITES))

    def test_a_lead_also_finds_the_corrections_of_their_own_punches(self):
        """W2's manager has an own record at W9 and a correction there: outside their site, but theirs."""
        from backend.models.employee import Employee
        own = Employee(emp_no="M2", name="Manager Two", status="active", source_type="own", primary_warehouse="W9",
                       user_id=self.wm2.id, join_date=self.start)
        self.db.add(own)
        self.db.commit()
        d = self.today - timedelta(days=1)
        mine = C.create_correction(self.db, self.hr, C.CorrectionIn(employee_id=own.id, kind="add", clock_type="in", work_date=d,
                                   clock_time="08:00", warehouse_code="W9", reason="和本人核对后补录"), self.when(self.today, 9))
        self.leader_add("in", d, "08:00")                       # Y at W1: not W2's manager's business
        listed = C.correction_list(skip=0, limit=100, user=self.wm2, db=self.db)
        self.assertEqual([r["id"] for r in listed], [mine["id"]])

    # ── who is told ──

    def test_request_goes_to_the_site_leads_and_names_the_person(self):
        d = self.today - timedelta(days=1)
        self.leader_add("in", d, "08:00")
        self.worker_request("add", "out", d, "16:00")
        (msg,) = [m for m in self.messages(subject="打卡更正申请待审批")]
        self.assertEqual((msg.recipient, msg.recipient_role), ("wm1", None))     # W1's manager decides it, not HR
        self.assertIn("Yuan Worker（Y1）", msg.body)
        self.assertNotIn("员工 #", msg.body)

    def test_request_goes_to_hr_when_the_site_has_no_lead(self):
        self.db.execute(StaffScopeAssignment.__table__.delete().where(StaffScopeAssignment.user_id == self.wm1.id))
        self.wm1.is_active = False
        self.db.commit()
        d = self.today - timedelta(days=1)
        C.create_correction(self.db, self.hr, C.CorrectionIn(employee_id=self.y.id, kind="add", clock_type="in", work_date=d,
                            clock_time="08:00", warehouse_code="W1", reason="和本人核对后补录"), self.when(self.today, 9))
        self.worker_request("add", "out", d, "16:00")
        (msg,) = [m for m in self.messages(subject="打卡更正申请待审批")]
        self.assertEqual((msg.recipient, msg.recipient_role), (None, "hr"))

    def test_the_package_team_leader_who_is_told_also_finds_the_request_in_the_list(self):
        tl = self.package_leader()
        d = self.today - timedelta(days=1)
        self.leader_add("in", d, "08:00", employee_id=self.p.id)
        asked = self.worker_request("add", "out", d, "16:00", user=self.wk_p)
        self.assertEqual(sorted(m.recipient for m in self.messages(subject="打卡更正申请待审批")), ["tl1", "wm1"])
        listed = C.correction_list(skip=0, limit=100, user=tl, db=self.db)
        self.assertIn(asked["id"], [r["id"] for r in listed])
        self.assertTrue(all(r["employee_id"] == self.p.id for r in listed))      # only the people of the package
        self.leader_add("in", d, "08:00")                       # Y is at W1 too, but not on the package
        self.assertTrue(all(r["employee_id"] == self.p.id for r in C.correction_list(skip=0, limit=100, user=tl, db=self.db)))
        self.assertEqual(C.correction_list(skip=0, limit=100, user=self.wm2, db=self.db), [])   # W2's manager: nothing of W1
        done = C.approve_correction(self.db, tl, asked["id"], self.when(self.today, 11))
        self.assertEqual(done["status"], "applied")

    def test_the_list_names_the_person_and_can_ask_for_the_waiting_requests_only(self):
        d = self.today - timedelta(days=1)
        self.leader_add("in", d, "08:00")
        asked = self.worker_request("add", "out", d, "16:00")
        everything = C.correction_list(skip=0, limit=100, status=None, user=self.wm1, db=self.db)
        self.assertTrue(everything and all(r["emp_name"] == "Yuan Worker" and r["emp_no"] == "Y1" for r in everything))
        waiting = C.correction_list(skip=0, limit=100, status="pending_approval", user=self.wm1, db=self.db)
        self.assertEqual([r["id"] for r in waiting], [asked["id"]])
        mine = C.correction_list(skip=0, limit=100, status="applied", user=self.wk_y, db=self.db)
        self.assertEqual([r["status"] for r in mine], ["applied"])          # the worker reads their own, filtered the same way
        self.assertEqual(C.correction_list(skip=0, limit=100, status="pending_approval", user=self.wm2, db=self.db), [])   # W2's lead: nothing of W1

    # ── T-18: the desk's list flags and its search for people ──

    def people(self, q, user=None, limit=8):
        return C.correction_people_search(q=q, limit=limit, user=user or self.wm1, db=self.db)

    def leader_add_s(self, day, at, now=None):
        """S has W2 as secondary warehouse and no login: W2's lead corrects them (leader_add is W1's)."""
        body = C.CorrectionIn(employee_id=self.s.id, kind="add", clock_type="in", work_date=day, clock_time=at,
                              warehouse_code="W2", reason="和本人核对后补录")
        return C.create_correction(self.db, self.wm2, body, now or self.when(self.today, 10))

    def test_the_list_says_which_rows_are_the_callers_own_and_whether_the_person_has_a_login(self):
        lead = Employee(emp_no="L1", name="Lead Person", status="active", source_type="own", primary_warehouse="W1",
                        user_id=self.wm1.id, join_date=self.start)
        self.db.add(lead)
        self.db.commit()
        d = self.today - timedelta(days=1)
        self.worker_request("add", "in", d, "08:00", user=self.wm1)             # the lead files a request for their own day
        self.worker_request("add", "in", d, "08:00")
        self.leader_add_s(d, "09:00")                                           # S has no login
        rows = {r["employee_id"]: r for r in C.correction_list(skip=0, limit=100, user=self.wm1, db=self.db) if r["status"] == "pending_approval"}
        self.assertEqual((rows[lead.id]["own"], rows[lead.id]["has_login"]), (True, True))
        self.assertEqual((rows[self.y.id]["own"], rows[self.y.id]["has_login"]), (False, True))
        theirs = [r for r in C.correction_list(skip=0, limit=100, user=self.wm2, db=self.db) if r["employee_id"] == self.s.id]
        self.assertEqual([(r["own"], r["has_login"]) for r in theirs], [(False, False)])
        self.assertEqual({r["own"] for r in C.correction_list(skip=0, limit=100, user=self.wk_y, db=self.db)}, {True})

    def test_a_direct_correction_says_whether_the_person_was_told(self):
        d = self.today - timedelta(days=1)
        self.assertIs(self.leader_add("in", d, "08:00")["notified"], True)
        self.assertIs(self.leader_add_s(d, "08:00")["notified"], False)         # no login: HR got the message
        self.assertEqual(self.messages(subject="打卡更正已生效，请核对")[-1].recipient_role, "hr")

    def test_the_search_reaches_whoever_the_correction_reaches_and_nobody_else(self):
        names = lambda q, **kw: [p["name"] for p in self.people(q, **kw)]
        self.assertEqual(names("Yuan"), ["Yuan Worker"])                        # home W1
        self.assertEqual(names("Placed"), ["Placed Person"])                    # placed at W1, home W9: the employee list knows this one too
        self.assertEqual(names("Second"), [])                                   # W2 is not W1's
        self.assertEqual(names("Second", user=self.wm2), ["Second Site"])       # … but a secondary warehouse is W2's reach, which the list does not know
        self.assertEqual(names("Visiting"), [])                                 # home W9, no placement, never punched at W1
        d = self.today - timedelta(days=2)
        self.db.add(ClockEvent(employee_id=self.v.id, emp_name=self.v.name, work_date=d, clock_type="in", clock_time="08:00:00",
                               warehouse_code="W1", unassigned_site=True))      # a punch at W1 without a placement (待归属)
        self.db.commit()
        self.assertEqual(names("Visiting"), ["Visiting Vera"])                  # punched at W1 in the window: correctable there
        for name in ("Yuan", "Placed", "Second", "Visiting"):                    # HR and admin reach every site
            self.assertEqual(len(names(name, user=self.admin)), 1, name)
            self.assertEqual(len(names(name, user=self.hr)), 1, name)
        self.assertEqual(self.people("Y1")[0]["emp_no"], "Y1")                  # by number too

    def test_the_search_is_exact_about_site_codes_and_text(self):
        self.s.secondary_warehouses = '["W10"]'                                 # 'W1' is in the text of 'W10', but W10 is not W1
        self.db.commit()
        self.assertEqual(self.people("Second"), [])
        self.assertEqual(self.people("%%"), [])                                 # a wildcard is no wildcard
        self.assertEqual(self.people("_"), [])
        self.assertEqual(self.people("Y"), [])                                  # fewer than two characters ask for nothing
        self.assertEqual(self.people("  "), [])

    def test_someone_who_left_in_the_window_is_found_and_marked_someone_long_gone_is_not(self):
        self.y.status, self.y.leave_date = "inactive", self.today - timedelta(days=2)
        self.db.commit()
        (found,) = self.people("Yuan")
        self.assertEqual((found["name"], found["status"]), ("Yuan Worker", "inactive"))
        self.assertEqual(set(found), {"id", "emp_no", "name", "status"})        # nothing else about the person is given away
        self.y.leave_date = self.today - timedelta(days=9)
        self.db.commit()
        self.assertEqual(self.people("Yuan"), [])
        self.assertEqual(self.people("Yuan", user=self.admin), [])

    def test_the_active_come_first_and_the_callers_own_record_is_never_offered(self):
        self.s.name, self.y.name = "Yuan Alt", "Yuan Zed"
        self.s.secondary_warehouses = '["W1"]'
        self.s.status, self.s.leave_date = "inactive", self.today - timedelta(days=1)
        lead = Employee(emp_no="L1", name="Yuan Lead", status="active", source_type="own", primary_warehouse="W1",
                        user_id=self.wm1.id, join_date=self.start)
        self.db.add(lead)
        self.db.commit()
        self.assertEqual([p["name"] for p in self.people("Yuan")], ["Yuan Zed", "Yuan Alt"])   # active first, then the one who left; no 'Yuan Lead'
        self.assertEqual(len(self.people("Yuan", user=self.admin, limit=1)), 1)

    def test_each_part_of_the_reach_counts_where_and_when_it_counts(self):
        """V is home W9: only a punch or a placement can make W1's lead find them, and only inside the window and at W1."""
        names = lambda: [p["name"] for p in self.people("Visiting")]
        day = lambda n: self.today - timedelta(days=n)

        def punch(wh, d):
            self.db.add(ClockEvent(employee_id=self.v.id, emp_name=self.v.name, work_date=d, clock_type="in", clock_time="08:00:00",
                                   warehouse_code=wh, unassigned_site=True))
            self.db.commit()
            found = names()
            for e in list(self.db.scalars(select(ClockEvent))):
                self.db.delete(e)
            self.db.commit()
            return found
        self.assertEqual(punch("W2", self.today), [])                           # a punch at another site is not W1's business
        self.assertEqual(punch("W1", day(9)), [])
        self.assertEqual(punch("W1", day(8)), [])
        self.assertEqual(punch("W1", day(7)), ["Visiting Vera"])                # the first day of the window
        self.assertEqual(punch("W1", self.today), ["Visiting Vera"])
        self.assertEqual(punch("W1", self.today + timedelta(days=1)), [])       # nothing that has not happened yet

        def placed(pkg=None, start=None, until=None, status="active"):
            row = self.place(self.v, pkg or self.aueg, start or self.start, until, status)
            self.db.commit()
            found = names()
            self.db.delete(row)
            self.db.commit()
            return found
        self.assertEqual(placed(until=day(10)), [])                             # the placement ended before the window
        self.assertEqual(placed(until=day(8)), [])
        self.assertEqual(placed(until=day(7)), ["Visiting Vera"])               # … and on its first day
        self.assertEqual(placed(), ["Visiting Vera"])
        self.assertEqual(placed(status="cancelled"), [])
        self.assertEqual(placed(status="completed"), [])
        self.assertEqual(placed(status="planned"), ["Visiting Vera"])
        self.assertEqual(placed(start=self.today + timedelta(days=1), status="planned"), [])   # not started yet
        self.assertEqual(placed(pkg=self.werk), [])                             # placed at W2: W2's lead, not W1's
        row = self.place(self.v, self.werk)
        self.db.commit()
        self.assertEqual([p["name"] for p in self.people("Visiting", user=self.wm2)], ["Visiting Vera"])
        self.db.delete(row)
        self.db.commit()

    def test_the_bindings_of_the_account_narrow_the_search_as_they_do_the_employee_list(self):
        self.db.scalar(select(Warehouse).where(Warehouse.code == "W1")).biz_line = "其他"   # the line of the lead's own site
        self.y.biz_line, self.p.biz_line = "渊博", "其他"
        self.y.supplier_id, self.p.supplier_id = 7, 8
        self.p.primary_warehouse = "W1"                                         # both are W1's people now
        self.db.commit()
        names = lambda q="Person": sorted(p["name"] for p in self.people(q))
        self.assertEqual(names(), ["Placed Person"])
        self.assertEqual([p["name"] for p in self.people("Yuan")], ["Yuan Worker"])
        self.wm1.bound_biz_line = "其他"
        self.db.commit()
        self.assertEqual(self.people("Yuan"), [])                               # a line-bound lead finds the people of that line only
        self.assertEqual(names(), ["Placed Person"])
        self.wm1.bound_biz_line, self.wm1.bound_supplier_id = None, 7
        self.db.commit()
        self.assertEqual([p["name"] for p in self.people("Yuan")], ["Yuan Worker"])
        self.assertEqual(names(), [])                                           # … a supplier-bound lead the people of that supplier

    def test_an_employee_number_is_found_however_it_is_typed_and_the_last_day_of_the_window_counts(self):
        self.assertEqual([p["name"] for p in self.people("Ｙ１")], ["Yuan Worker"])      # full-width characters
        self.assertEqual([p["name"] for p in self.people(" y 1 ")], ["Yuan Worker"])
        self.y.status, self.y.leave_date = "inactive", self.today - timedelta(days=7)
        self.db.commit()
        self.assertEqual([p["name"] for p in self.people("Yuan")], ["Yuan Worker"])    # exactly 7 days back is still inside
        self.y.leave_date = self.today - timedelta(days=8)
        self.db.commit()
        self.assertEqual(self.people("Yuan"), [])

    def test_a_nul_character_in_the_text_is_no_error(self):
        self.assertEqual([p["name"] for p in self.people("Yu\x00an")], ["Yuan Worker"])
        self.assertEqual(self.people("\x00\x00"), [])

    def test_names_that_only_look_like_a_match_do_not_fill_the_candidates_of_the_lead(self):
        """'W1' is in the text of '["W10"]': 450 people of W10 whose names match first must not hide the one of W1."""
        self.db.add_all([Employee(emp_no=f"A{i:04d}", name=f"Aar {i:04d}", status="active", source_type="own", primary_warehouse="W9",
                                  secondary_warehouses='["W10"]', join_date=self.start) for i in range(450)])
        self.db.add(Employee(emp_no="Z1", name="Zar Real", status="active", source_type="own", primary_warehouse="W9",
                             secondary_warehouses='["w1", "W5"]', join_date=self.start))
        self.db.add(Employee(emp_no="Z2", name="Zar Old", status="active", source_type="own", primary_warehouse="W9",
                             secondary_warehouses="W5, W1", join_date=self.start))      # the old comma list
        self.db.commit()
        self.assertEqual([p["name"] for p in self.people("ar")], ["Zar Old", "Zar Real"])

    def test_with_the_switch_only_by_placement_the_search_offers_those_the_correction_accepts(self):
        names = lambda **kw: [p["name"] for p in self.people("Yuan", **kw)]
        d = self.today - timedelta(days=1)
        self.assertEqual(names(), ["Yuan Worker"])                              # switch off: the home warehouse grants
        self.switch_on(self.today - timedelta(days=30))
        self.assertEqual(names(), [])                                           # the home warehouse grants nothing any more …
        with self.assertRaises(HTTPException) as refused:
            self.leader_add("in", d, "08:00")                                   # … and the correction says so
        self.assertEqual(refused.exception.status_code, 403)
        self.switch_on(self.today - timedelta(days=3))
        self.assertEqual(names(), ["Yuan Worker"])                              # days before the switch still follow the old rule
        self.switch_on(self.today + timedelta(days=3))
        self.assertEqual(names(), ["Yuan Worker"])
        # a secondary warehouse grants only at a site without an AÜG package (W1 has one, W2 has none)
        self.s.secondary_warehouses = '["W1", "W2"]'
        self.db.commit()
        self.switch_on(self.today - timedelta(days=30))
        self.assertEqual([p["name"] for p in self.people("Second")], [])
        self.assertEqual([p["name"] for p in self.people("Second", user=self.wm2)], ["Second Site"])
        self.place(self.y, self.aueg)                                           # placed at W1: found again
        self.db.commit()
        self.assertEqual(names(), ["Yuan Worker"])

    def test_a_secondary_warehouse_list_in_any_layout_still_finds_the_person(self):
        """The column is free text: a JSON list pretty-printed, with tabs or a line break, in lower case, or an old comma list."""
        for layout in ('[\n  "W1"\n]', '["W2",\n "W1"]', 'W2,\tW1', 'W2,\nW1', '["w1"]', '[ "W1" ]', 'W2, W1'):
            self.s.secondary_warehouses = layout
            self.db.commit()
            self.assertEqual([p["name"] for p in self.people("Second")], ["Second Site"], repr(layout))
        self.s.secondary_warehouses = '["W10", "W11"]'
        self.db.commit()
        self.assertEqual(self.people("Second"), [])

    def test_the_search_is_case_sensitive_safe_on_postgresql(self):
        """PostgreSQL's LIKE is case-sensitive, SQLite's is not: a lower-case entry is found only if the column is upper-cased."""
        self.db.execute(text("PRAGMA case_sensitive_like = ON"))
        self.s.secondary_warehouses = '["w1"]'
        self.db.commit()
        self.assertEqual([p["name"] for p in self.people("Second")], ["Second Site"])

    def test_people_the_switch_rules_out_do_not_hide_those_it_lets_in(self):
        """Home-W1 people fill more than one chunk of candidates; with the switch on the exact check drops them all, and the one
        placed at W1 (sorting after them) must still be found."""
        self.db.add_all([Employee(emp_no=f"A{i:04d}", name=f"Aar {i:04d}", status="active", source_type="own", primary_warehouse="W1",
                                  join_date=self.start) for i in range(450)])
        zar = Employee(emp_no="Z1", name="Zar Placed", status="active", source_type="own", primary_warehouse="W9", join_date=self.start)
        self.db.add(zar)
        self.db.flush()
        self.place(zar, self.aueg)
        self.db.commit()
        self.assertEqual(len(self.people("ar", limit=20)), 20)                  # switch off: the home warehouse grants
        self.switch_on(self.today - timedelta(days=30))
        self.assertEqual([p["name"] for p in self.people("ar", limit=20)], ["Zar Placed"])

    def test_the_switch_rule_holds_at_the_edges_of_the_window(self):
        first = self.today - timedelta(days=7)
        names = lambda q, user=None: [p["name"] for p in self.people(q, user=user)]
        # the home warehouse: the switch applies from the first day of the window on → nothing grants; from the day after → the first day still does
        self.switch_on(first)
        self.assertEqual(names("Yuan"), [])
        self.switch_on(first + timedelta(days=1))
        self.assertEqual(names("Yuan"), ["Yuan Worker"])
        self.switch_on(self.today)
        self.assertEqual(names("Yuan"), ["Yuan Worker"])
        # a secondary warehouse grants on the days no AÜG package covers: one uncovered day anywhere in the window is enough
        pkg = self.package("AU-2", "W2", "aueg")
        self.switch_on(self.today - timedelta(days=30))
        found = lambda: names("Second", self.wm2)
        pkg.effective_until = self.today - timedelta(days=1)                    # ended yesterday: today is uncovered
        self.db.commit()
        self.assertEqual(found(), ["Second Site"])
        pkg.effective_until, pkg.effective_from = None, self.today              # starts today: the days before are uncovered
        self.db.commit()
        self.assertEqual(found(), ["Second Site"])
        pkg.effective_from = first + timedelta(days=1)                          # covers all but the first day
        self.db.commit()
        self.assertEqual(found(), ["Second Site"])
        self.switch_on(first)                                                   # … and the switch applies from that very day
        self.assertEqual(found(), ["Second Site"])
        pkg.effective_from = first                                              # covers every day: nothing grants
        self.db.commit()
        self.assertEqual(found(), [])
        # an enabled switch with a date nobody can read is no switch (the old rule), and no error
        row = self.db.get(SystemSetting, site_rules.PLACEMENT_ONLY_KEY)
        row.value = json.dumps({"enabled": True, "effective_from": "garbage"})
        self.db.commit()
        self.assertEqual(names("Yuan"), ["Yuan Worker"])

    def test_a_rejection_goes_to_hr_when_the_requesters_login_is_deactivated(self):
        d = self.today - timedelta(days=1)
        first = self.worker_request("add", "in", d, "08:00")
        second = self.worker_request("add", "out", d, "16:00")                  # both filed while the login worked
        reject = lambda row: C.reject_correction(self.db, self.wm1, row["id"], C.CorrectionObjectionIn(reason="排班表上不是这个时间"),
                                                 self.when(self.today, 11))
        self.assertIs(reject(first)["notified"], True)
        self.assertEqual(self.messages(subject="打卡更正申请已驳回")[-1].recipient, "wy")
        self.wk_y.is_active = False                                             # a termination deactivates the login by default
        self.db.commit()
        self.assertIs(reject(second)["notified"], False)
        msg = self.messages(subject="打卡更正申请已驳回")[-1]
        self.assertEqual((msg.recipient, msg.recipient_role), (None, "hr"))     # HR gets it, not an account nobody reads
        self.assertIn("Yuan Worker", msg.body)                                  # … and it says who it is about

    # ── F-24 (owner decision 2026-11-12, option A): a request the 7-day window has overtaken ──

    def test_a_request_the_window_has_overtaken_is_closed_told_and_handed_over_as_a_case(self):
        d = self.today - timedelta(days=7)                      # the last day the window still takes
        asked = self.worker_request("add", "in", d, "08:00")
        before = len(self.corrections())
        self.assertEqual(S.expire_overdue(self.db, self.when(self.today, 23)), {"expired": 0})   # still inside the window today
        self.assertEqual(self.corrections()[0].status, "pending_approval")
        later = self.when(self.today + timedelta(days=1), 1)    # the day after: the window has moved on
        self.assertEqual(S.expire_overdue(self.db, later), {"expired": 1})
        row = self.corrections()[0]
        self.assertEqual((row.status, row.approved_by, row.applied_at), ("rejected", "system", None))
        self.assertEqual(len(self.corrections()), before)       # no new request is made for the worker
        self.assertEqual(self.db.scalar(select(ClockEvent.id).limit(1)), None)   # no punch, no hours were touched
        audit = self.db.scalars(select(AuditLog).where(AuditLog.action == "clock_correction_expire")).all()
        self.assertEqual([(a.username, a.target_id) for a in audit], [("system", str(asked["id"]))])
        listed = {r["id"]: r for r in C.correction_list(skip=0, limit=100, user=self.wk_y, db=self.db)}[asked["id"]]
        self.assertEqual((listed["status"], listed["expired"], listed["withdrawn"], listed["reject_reason"]), ("rejected", True, False, None))
        (case,) = self.db.scalars(select(ClockCorrectionCase)).all()
        self.assertEqual((case.created_by, case.status, case.warehouse_code, case.employee_id, case.work_date),
                         ("system", "open", "W1", self.y.id, d))
        self.assertEqual(case.active_key, f"{self.y.id}:{d}")
        # only the worker's own words are stored as text (the page words the rest in the reader's language)
        self.assertEqual((case.reason, case.evidence), ("手机没电漏打卡了", ""))
        request = json.loads(case.proposal)["request"]
        self.assertEqual({k: request[k] for k in ("id", "kind", "clock_type", "clock_time", "day_offset", "warehouse_code", "requested_by")},
                         {"id": asked["id"], "kind": "add", "clock_type": "in", "clock_time": "08:00", "day_offset": 0,
                          "warehouse_code": "W1", "requested_by": "wy"})
        self.assertRegex(request["created_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\dZ$")
        events = self.db.scalars(select(ClockCorrectionCaseEvent)).all()
        self.assertEqual([(e.action, e.actor, e.note) for e in events], [("create", "system", "手机没电漏打卡了")])
        told = self.messages(subject="打卡更正申请已过期，已转运营处理")
        self.assertEqual(sorted(((m.recipient or "", m.recipient_role or "") for m in told)), [("", "hr"), ("wm1", ""), ("wy", "")])   # worker, the lead, HR
        for m in told:
            self.assertIn(f"案件 #{case.id}", m.body)
        by = {(m.recipient or m.recipient_role): m.body for m in told}
        self.assertIn("系统没有替你另提申请", by["wy"])                                  # the worker is told to wait …
        self.assertIn("请等候结果", by["wy"])
        self.assertIn("请在「工时更正案件」里复核", by["wm1"])                           # … the lead who can open the case is asked to review it,
        self.assertIn("无需你操作", by["hr"])                                             # … HR cannot open the page: only told, and by whom it is handled
        self.assertNotIn("复核", by["hr"])
        for who in ("wm1", "hr"):                                                      # … neither is told to wait for a result or that a request was made for them
            self.assertNotIn("你另提", by[who])
            self.assertNotIn("请等候结果", by[who])
        self.assertEqual((listed["expired_into"], listed["worker_reached"]), (None, True))   # the desk's history line: same site, the worker was told
        # nothing is done twice
        self.assertEqual(S.expire_overdue(self.db, later), {"expired": 0})
        self.assertEqual(len(self.messages(subject="打卡更正申请已过期，已转运营处理")), 3)

    def test_the_request_can_still_be_decided_until_the_window_has_gone_and_only_waiting_worker_requests_expire(self):
        d = self.today - timedelta(days=7)
        waiting = self.worker_request("add", "in", d, "08:00")
        decided = self.worker_request("add", "in", d + timedelta(days=1), "08:00")
        C.reject_correction(self.db, self.wm1, decided["id"], C.CorrectionObjectionIn(reason="排班表上不是这个时间"), self.when(self.today, 11))
        C.approve_correction(self.db, self.wm1, waiting["id"], self.when(self.today, 12))        # inside the window: unchanged
        self.assertEqual(S.expire_overdue(self.db, self.when(self.today + timedelta(days=3), 1)), {"expired": 0})
        self.assertEqual(self.db.scalars(select(ClockCorrectionCase)).all(), [])
        self.assertEqual([c.status for c in self.corrections()], ["applied", "rejected"])

    def test_a_deactivated_requester_login_is_not_told_but_hr_is(self):
        asked = self.worker_request("add", "out", self.today - timedelta(days=7), "16:00")
        self.wk_y.is_active = False
        self.db.commit()
        S.expire_overdue(self.db, self.when(self.today + timedelta(days=1), 1))
        told = self.messages(subject="打卡更正申请已过期，已转运营处理")
        self.assertEqual(sorted(((m.recipient or "", m.recipient_role or "") for m in told)), [("", "hr"), ("wm1", "")])
        hr = [m for m in told if m.recipient_role == "hr"][0]
        self.assertIn("没有收到通知，请人事联系本人", hr.body)                              # HR is told the worker was not reached …
        self.assertNotIn("无需你操作", hr.body)                                          # … and not, one line before, that there is nothing to do
        self.assertNotIn("没有收到通知", [m for m in told if m.recipient == "wm1"][0].body)   # … the lead needs no such line
        listed = {r["id"]: r for r in C.correction_list(skip=0, limit=100, user=self.wm1, db=self.db)}[asked["id"]]
        self.assertEqual((listed["expired"], listed["has_login"]), (True, False))        # … and the desk can say so (expiredLeadNoLogin)

    def test_requests_of_one_person_and_day_share_one_case(self):
        d = self.today - timedelta(days=7)
        a = self.worker_request("add", "in", d, "08:00")
        b = self.worker_request("add", "out", d, "16:00")
        self.assertEqual(S.expire_overdue(self.db, self.when(self.today + timedelta(days=1), 1)), {"expired": 2})
        (case,) = self.db.scalars(select(ClockCorrectionCase)).all()
        self.assertEqual(case.version, 2)
        events = list(self.db.scalars(select(ClockCorrectionCaseEvent).order_by(ClockCorrectionCaseEvent.id)))
        self.assertEqual([e.action for e in events], ["create", "expired_request"])
        attached = json.loads(events[1].note)                                           # structured: the page words it, no Chinese sentence is stored
        self.assertEqual((attached["id"], attached["kind"], attached["clock_type"], attached["clock_time"], attached["warehouse_code"],
                          attached["requested_by"], attached["reason"]), (b["id"], "add", "out", "16:00", "W1", "wy", "手机没电漏打卡了"))
        bodies = [m.body for m in self.messages(subject="打卡更正申请已过期，已转运营处理", recipient="wy")]
        self.assertTrue(any("转为运营更正案件" in t for t in bodies) and any("并入运营更正案件" in t for t in bodies))

    def test_the_system_case_is_reviewed_like_any_other_by_a_warehouse_manager(self):
        d = self.today - timedelta(days=7)
        asked = self.worker_request("add", "in", d, "08:00")
        S.expire_overdue(self.db, self.when(self.today + timedelta(days=1), 1))
        (case,) = self.db.scalars(select(ClockCorrectionCase)).all()
        detail = CC.get_case(self.db, self.wm1, case.id)
        self.assertEqual((detail["status"], detail["can_review"], detail["can_withdraw"]), ("open", True, False))   # nobody "created" it by hand
        self.assertEqual((detail["original"]["punches"], detail["original"]["timesheets"]), ([], []))   # a day without punches is fine here
        self.assertEqual(CC.list_cases(self.db, self.wm1)[0]["id"], case.id)
        self.assertEqual(CC.list_cases(self.db, self.wm2), [])                                   # W2's lead does not see a W1 case
        body = CaseActionIn(action="reject", note="核对过门禁记录，不予更正", expected_version=detail["version"],
                               expected_fingerprint=detail["fingerprint"])
        self.assertEqual(CC.act(self.db, self.wm1, case.id, body, self.when(self.today + timedelta(days=1), 9))["status"], "rejected")
        self.assertEqual([m.recipient for m in self.messages(subject=f"工时更正案件 #{case.id} 状态更新")], ["wy"])   # the worker; no mailbox 'system'
        with self.assertRaises(HTTPException) as refused:
            CC.get_case(self.db, self.wk_y, case.id)
        self.assertEqual(refused.exception.status_code, 403)

    def test_one_request_that_cannot_be_handed_over_does_not_stop_the_others_and_is_tried_again(self):
        d = self.today - timedelta(days=7)
        first = self.worker_request("add", "in", d, "08:00")
        other_day = self.worker_request("add", "in", d + timedelta(days=1), "08:00")
        later = self.when(self.today + timedelta(days=2), 1)
        real = CC.open_for_expired
        calls = []

        def flaky(db, row, emp, **kw):
            calls.append(row.id)
            if row.id == first["id"] and len(calls) == 1:
                raise RuntimeError("boom")
            return real(db, row, emp, **kw)
        from unittest import mock
        with mock.patch.object(CC, "open_for_expired", flaky):
            self.assertEqual(S.expire_overdue(self.db, later), {"expired": 1})
        self.assertEqual([c.status for c in self.corrections()], ["pending_approval", "rejected"])
        self.assertEqual(self.db.scalars(select(AuditLog).where(AuditLog.action == "clock_correction_expire")).all()[0].target_id, str(other_day["id"]))
        self.assertEqual(S.expire_overdue(self.db, later), {"expired": 1})                        # next run: it goes through
        self.assertEqual([c.status for c in self.corrections()], ["rejected", "rejected"])
        self.assertEqual(len(self.db.scalars(select(ClockCorrectionCase)).all()), 2)

    def expire_all(self, days_later=1, hh=1, mm=0):
        return S.expire_overdue(self.db, self.when(self.today + timedelta(days=days_later), hh, mm))

    def test_the_window_is_read_in_berlin_time_not_utc(self):
        # 00:30 Berlin on the next day is still the previous day in UTC (in winter 23:30, in summer 22:30): a UTC date would not expire it
        d = self.today - timedelta(days=7)
        self.worker_request("add", "in", d, "08:00")
        self.assertEqual(S.expire_overdue(self.db, self.when(self.today, 23, 59)), {"expired": 0})
        self.assertEqual(self.expire_all(1, 0, 30), {"expired": 1})

    def test_a_long_reason_of_many_bytes_goes_into_the_case_whole(self):
        reason = "漏" * 500                                                          # the longest reason a request may have, 1500 bytes
        asked = self.worker_request("add", "in", self.today - timedelta(days=7), "08:00", reason=reason)
        self.assertEqual(self.expire_all(), {"expired": 1})
        (case,) = self.db.scalars(select(ClockCorrectionCase)).all()
        self.assertEqual((case.reason, len(case.reason)), (reason, 500))
        self.assertEqual(self.corrections()[0].id, asked["id"])

    def test_a_request_a_lead_has_made_unnecessary_is_closed_without_a_case(self):
        d = self.today - timedelta(days=7)
        asked = self.worker_request("add", "in", d, "08:00")
        self.leader_add("in", d, "08:00")                                             # the lead corrected the same punch directly
        self.leader_add("out", d, "16:00")
        with self.assertRaises(HTTPException) as refused:                              # approving it now is refused, nothing else closes it
            C.approve_correction(self.db, self.wm1, asked["id"], self.when(self.today, 11))
        self.assertEqual(refused.exception.detail, S.SAME_PUNCH)
        before = len(self.messages())
        self.assertEqual(self.expire_all(), {"expired": 1})
        row = [c for c in self.corrections() if c.id == asked["id"]][0]
        self.assertEqual((row.status, row.approved_by), ("rejected", "system"))
        self.assertEqual(self.db.scalars(select(ClockCorrectionCase)).all(), [])      # no case for a day that is in order
        self.assertEqual(self.db.scalars(select(AuditLog).where(AuditLog.action == "clock_correction_expire")).all(), [])
        self.assertEqual([a.detail for a in self.db.scalars(select(AuditLog).where(AuditLog.action == "clock_correction_moot"))], [S.MOOT])
        new = self.messages()[before:]
        self.assertEqual([(m.recipient, m.recipient_role) for m in new], [("wy", None)])   # only the worker, and no 'wait for the result'
        self.assertIn("不再需要", new[0].body)
        self.assertNotIn("请等候结果", new[0].body)
        listed = {r["id"]: r for r in C.correction_list(skip=0, limit=100, user=self.wk_y, db=self.db)}[asked["id"]]
        self.assertEqual((listed["status"], listed["moot"], listed["expired"], listed["withdrawn"], listed["reject_reason"]),
                         ("rejected", True, False, False, None))

    def test_a_different_punch_of_the_lead_is_not_the_same_and_still_goes_to_a_case(self):
        d = self.today - timedelta(days=7)
        self.worker_request("add", "in", d, "08:00")
        self.leader_add("in", d, "08:05")                                             # a real conflict: a person should look at it
        self.assertEqual(self.expire_all(), {"expired": 1})
        self.assertEqual(len(self.db.scalars(select(ClockCorrectionCase)).all()), 1)

    def test_a_void_request_is_moot_once_the_punch_is_voided(self):
        d = self.today - timedelta(days=7)
        wrong = self.leader_add("in", d, "22:00")
        asked = self.worker_request("void", "in", d, "22:00", event_id=wrong["event_id"])
        self.void(self.db.get(ClockEvent, wrong["event_id"]))
        self.assertEqual(self.expire_all(), {"expired": 1})
        self.assertEqual(self.db.scalars(select(ClockCorrectionCase)).all(), [])
        listed = {r["id"]: r for r in C.correction_list(skip=0, limit=100, user=self.wm1, db=self.db)}[asked["id"]]
        self.assertEqual((listed["moot"], listed["expired"]), (True, False))

    def foreign_case(self, d, creator="wm2", code="W2", person=None):
        """An open case of the same person and day at W2 (``code``), made by hand by W2's lead (``creator``)."""
        self.db.add(ClockCorrectionCase(employee_id=(person or self.y).id, work_date=d, warehouse_code=code, active_key=f"{(person or self.y).id}:{d}",
                                        reason=f"{code} 的案件", evidence="核对过", proposal=json.dumps({"start": "08:00", "end": "16:00", "end_day_offset": 0}),
                                        original_snapshot=json.dumps({"punches": [], "timesheets": []}), created_by=creator))
        self.db.commit()

    def regional(self, name, *codes):
        user = User(username=name, password_hash="x", display_name=name, role="regional_manager", is_active=True)
        self.db.add(user)
        self.db.flush()
        for code in codes:
            self.db.add(StaffScopeAssignment(user_id=user.id, staff_role="regional_manager", scope_type="warehouse", warehouse_code=code,
                                             effective_from=self.start, status="active"))
        self.db.commit()
        return user

    def told_by_name(self):
        return {(m.recipient or m.recipient_role): m.body for m in self.messages(subject="打卡更正申请已过期，已转运营处理")}

    def test_a_request_joining_a_case_of_another_site_tells_that_sites_leads_and_hides_the_case_from_this_one(self):
        d = self.today - timedelta(days=7)
        self.worker_request("add", "in", d, "08:00")
        self.foreign_case(d)
        self.assertEqual(self.expire_all(), {"expired": 1})
        (case,) = self.db.scalars(select(ClockCorrectionCase)).all()
        self.assertEqual((case.warehouse_code, case.version), ("W2", 2))
        note = json.loads(self.db.scalars(select(ClockCorrectionCaseEvent).where(ClockCorrectionCaseEvent.action == "expired_request")).one().note)
        self.assertEqual(note["warehouse_code"], "W1")                                   # the reviewing site can see where it came from
        told = {(m.recipient or m.recipient_role): m.body for m in self.messages(subject="打卡更正申请已过期，已转运营处理")}
        self.assertEqual(sorted(told), ["adm", "hr", "wm1", "wm2", "wy"])               # wm2 opened it, W2 has no one else: the admin is asked
        self.assertIn("请在「工时更正案件」里复核", told["adm"])
        self.assertIn(f"案件 #{case.id}", told["wm2"])                                    # the case's own site is told, with the number
        self.assertIn("来自现场 W1", told["wm2"])
        for who in ("wm1", "wy", "hr"):                                                # nobody else is given the number of a case they cannot open
            self.assertNotIn("案件 #", told[who], who)
            self.assertIn("其他现场", told[who], who)
        self.assertIn("这个人当天在其他现场已有未结的运营案件，申请已并入那个案件；系统没有另提申请。", told["hr"])
        self.assertIn("你当天在其他现场已有未结的运营案件，申请已并入，由有跨现场权限的负责人协调处理", told["wy"])
        with self.assertRaises(HTTPException) as refused:
            CC.get_case(self.db, self.wm1, case.id)
        self.assertEqual(refused.exception.status_code, 403)

    def test_a_site_without_a_warehouse_manager_tells_those_above_who_can_open_the_case(self):
        od = User(username="od", password_hash="x", display_name="Ops Director", role="operations_director", is_active=True)
        off = User(username="od_off", password_hash="x", display_name="Retired", role="operations_director", is_active=False)
        self.db.add_all([od, off])
        self.db.commit()
        d = self.today - timedelta(days=7)
        body = C.CorrectionRequestIn(kind="add", clock_type="in", work_date=d, clock_time="08:00", warehouse_code="W9", reason="手机没电漏打卡了")
        C.request_correction(self.db, self.wk_v, body, self.when(self.today, 10))        # Vera's home W9 has no warehouse manager
        self.assertEqual(self.expire_all(), {"expired": 1})
        told = self.messages(subject="打卡更正申请已过期，已转运营处理")
        self.assertEqual(sorted(((m.recipient or "", m.recipient_role or "") for m in told)), [("", "hr"), ("od", ""), ("wv", "")])
        # … while a site that has a manager tells the manager only (the operations director is not woken for every expiry)
        self.worker_request("add", "in", d, "08:00")
        self.expire_all()
        w1 = [m for m in self.messages(subject="打卡更正申请已过期，已转运营处理") if "Yuan Worker" in m.body]
        self.assertEqual(sorted(((m.recipient or "", m.recipient_role or "") for m in w1)), [("", "hr"), ("wm1", ""), ("wy", "")])

    def test_a_team_leader_and_hr_are_told_who_handles_the_case_not_asked_to_review_a_page_that_is_not_theirs(self):
        self.package_leader()                                                           # sees the people of the package, cannot open the case page
        d = self.today - timedelta(days=7)
        self.worker_request("add", "in", d, "08:00", user=self.wk_p)
        self.assertEqual(self.expire_all(), {"expired": 1})
        told = {(m.recipient or m.recipient_role): m.body for m in self.messages(subject="打卡更正申请已过期，已转运营处理")}
        self.assertEqual(sorted(told), ["hr", "tl1", "wm1", "wp"])
        self.assertIn("请在「工时更正案件」里复核", told["wm1"])
        for who in ("tl1", "hr"):
            self.assertIn("由驻仓经理在「工时更正案件」里处理，无需你操作", told[who], who)
            self.assertNotIn("复核", told[who], who)
        (case,) = self.db.scalars(select(ClockCorrectionCase)).all()
        with self.assertRaises(HTTPException) as refused:                                # … the page really is closed to them
            CC.get_case(self.db, self.db.scalar(select(User).where(User.username == "tl1")), case.id)
        self.assertEqual(refused.exception.status_code, 403)

    def listed_expiry(self, request_id, user=None):
        return {r["id"]: r for r in C.correction_list(skip=0, limit=100, user=user or self.wm1, db=self.db)}[request_id]

    def test_the_desk_can_say_where_an_expired_request_went_and_whether_the_worker_was_told(self):
        d = self.today - timedelta(days=7)
        same = self.worker_request("add", "in", d, "08:00")
        self.assertEqual(self.expire_all(), {"expired": 1})
        row = self.listed_expiry(same["id"])
        self.assertEqual((row["expired_into"], row["worker_reached"]), (None, True))
        self.wk_y.is_active = False                                                     # deactivated AFTER the worker was told
        self.db.commit()
        row = self.listed_expiry(same["id"])
        self.assertEqual((row["has_login"], row["worker_reached"]), (False, True))      # the history line does not send HR after someone who was told

    def test_a_request_not_told_because_the_login_was_dead_stays_marked_when_the_login_returns(self):
        self.wk_y.is_active = False
        self.db.commit()
        d = self.today - timedelta(days=7)
        row = ClockCorrection(employee_id=self.y.id, kind="add", clock_type="in", work_date=d, clock_time="08:00", warehouse_code="W1",
                              reason="手机没电漏打卡了", source="worker", status="pending_approval", requested_by="wy", worker_status="n/a")
        self.db.add(row)
        self.db.commit()
        self.assertEqual(self.expire_all(), {"expired": 1})
        self.wk_y.is_active = True
        self.db.commit()
        listed = self.listed_expiry(row.id)
        self.assertEqual((listed["has_login"], listed["worker_reached"]), (True, False))

    def test_a_request_that_joined_a_case_of_another_site_says_so_to_the_desk(self):
        d = self.today - timedelta(days=7)
        asked = self.worker_request("add", "in", d, "08:00")
        self.foreign_case(d)
        self.expire_all()
        self.assertEqual(self.listed_expiry(asked["id"])["expired_into"], "other_site")

    def test_an_expiry_entry_that_is_not_an_object_lists_as_having_no_details(self):
        d = self.today - timedelta(days=7)
        asked = self.worker_request("add", "in", d, "08:00")
        self.expire_all()
        entry = self.db.scalars(select(AuditLog).where(AuditLog.action == "clock_correction_expire")).one()
        for detail in ("{not json", "[1, 2]", "5", '"text"', "null", ""):
            entry.detail = detail
            self.db.commit()
            row = self.listed_expiry(asked["id"])
            self.assertEqual((row["expired"], row["expired_into"], row["worker_reached"]), (True, None, None), detail)

    def test_an_expiry_written_before_the_details_were_kept_still_lists(self):
        d = self.today - timedelta(days=7)
        asked = self.worker_request("add", "in", d, "08:00")
        self.expire_all()
        entry = self.db.scalars(select(AuditLog).where(AuditLog.action == "clock_correction_expire")).one()
        entry.detail = S.EXPIRED                                                        # a plain sentence, as the first version wrote it
        self.db.commit()
        row = self.listed_expiry(asked["id"])
        self.assertEqual((row["expired"], row["expired_into"], row["worker_reached"]), (True, None, None))

    def test_a_team_leader_of_the_site_that_holds_the_case_is_told_not_asked_when_a_request_joins_it(self):
        self.place(self.y, self.werk)                                                   # Y works on the W2 package: its team leader leads Y at W2
        tl = User(username="tl2", password_hash="x", display_name="Team Lead W2", role="team_leader", is_active=True)
        self.db.add(tl)
        self.db.flush()
        self.db.add(StaffScopeAssignment(user_id=tl.id, staff_role="team_leader", scope_type="work_package", work_package_id=self.werk.id,
                                         effective_from=self.start, status="active"))
        self.db.commit()
        d = self.today - timedelta(days=7)
        self.worker_request("add", "in", d, "08:00")
        self.foreign_case(d, creator="od")                                              # opened by somebody else: wm2 reviews it
        self.expire_all()
        told = self.told_by_name()
        self.assertIn("请在「工时更正案件」里复核", told["wm2"])
        self.assertIn("无需你操作", told["tl2"])
        self.assertNotIn("复核", told["tl2"])

    # ── review 6: the creator of a hand-made case cannot review it (four eyes), so he is not the one asked ──
    def test_the_only_manager_who_opened_a_case_by_hand_is_told_not_asked_and_those_above_him_are(self):
        rm2 = self.regional("rm2", "W2")
        d = self.today - timedelta(days=7)
        asked = self.worker_request("add", "in", d, "08:00")
        self.foreign_case(d)                                                            # wm2, W2's only manager, opened it
        self.expire_all()
        told = self.told_by_name()
        self.assertNotIn("请在「工时更正案件」里复核", told["wm2"])
        self.assertIn("不能自己复核", told["wm2"])
        self.assertIn("由运营负责人", told["wm2"])
        self.assertIn("无需你操作", told["wm2"])
        self.assertIn("请在「工时更正案件」里复核", told["rm2"])
        self.assertIn("由运营负责人", told["wm2"])
        case_id = self.db.scalars(select(ClockCorrectionCase)).one().id
        self.assertTrue(CC.get_case(self.db, rm2, case_id)["can_review"])
        self.assertFalse(CC.get_case(self.db, self.wm2, case_id)["can_review"])            # the page says the same as the message
        self.assertEqual(self.listed_expiry(asked["id"])["expired_into"], "other_site")

    def test_the_same_site_case_of_its_only_manager_asks_those_above_and_the_desk_does_not_say_the_manager_handles_it(self):
        rm1 = self.regional("rm1", "W1")
        d = self.today - timedelta(days=7)
        asked = self.worker_request("add", "in", d, "08:00")
        self.foreign_case(d, creator="wm1", code="W1")                                  # wm1, W1's only manager, opened it
        self.expire_all()
        told = self.told_by_name()
        self.assertIn("不能自己复核", told["wm1"])
        self.assertNotIn("请在「工时更正案件」里复核", told["wm1"])
        self.assertIn("请在「工时更正案件」里复核", told["rm1"])
        self.assertIn("由运营负责人", told["wy"])                                         # the worker is not pointed at the manager who cannot review
        self.assertNotIn("驻仓经理", told["wy"])
        self.assertIn("由运营负责人", told["hr"])
        self.assertEqual(self.listed_expiry(asked["id"], user=rm1)["expired_into"], "no_manager")

    def test_the_account_that_filed_the_request_is_not_asked_to_review_it(self):
        wm1b = User(username="wm1b", password_hash="x", display_name="WM1 b", role="warehouse_manager", is_active=True)
        self.db.add(wm1b)
        self.db.flush()
        self.db.add(StaffScopeAssignment(user_id=wm1b.id, staff_role="warehouse_manager", scope_type="warehouse", warehouse_code="W1",
                                         effective_from=self.start, status="active"))
        self.db.commit()
        d = self.today - timedelta(days=7)
        asked = self.worker_request("add", "in", d, "08:00")
        self.db.get(ClockCorrection, asked["id"]).requested_by = "wm1"                    # a manager filed it (for the worker)
        self.db.commit()
        self.expire_all()
        told = self.told_by_name()
        self.assertIn("请在「工时更正案件」里复核", told["wm1b"])
        own = [m for m in self.messages(subject="打卡更正申请已过期，已转运营处理") if m.recipient == "wm1"]
        self.assertEqual(len(own), 1)                                                   # the requester's message only: not asked as well
        self.assertIn("请等候结果", own[0].body)
        self.assertNotIn("请在「工时更正案件」里复核", own[0].body)

    def test_a_second_manager_reviews_and_the_creator_is_only_told(self):
        wm1b = User(username="wm1b", password_hash="x", display_name="WM1 b", role="warehouse_manager", is_active=True)
        self.db.add(wm1b)
        self.db.flush()
        self.db.add(StaffScopeAssignment(user_id=wm1b.id, staff_role="warehouse_manager", scope_type="warehouse", warehouse_code="W1",
                                         effective_from=self.start, status="active"))
        self.db.commit()
        d = self.today - timedelta(days=7)
        asked = self.worker_request("add", "in", d, "08:00")
        self.foreign_case(d, creator="wm1", code="W1")
        self.expire_all()
        told = self.told_by_name()
        self.assertIn("请在「工时更正案件」里复核", told["wm1b"])
        self.assertIn("不能自己复核", told["wm1"])
        self.assertIn("由另一位驻仓经理", told["wm1"])                                    # not "the site manager": he is one
        self.assertIn("由驻仓经理", told["wy"])
        self.assertIsNone(self.listed_expiry(asked["id"])["expired_into"])

    def test_when_nobody_above_the_only_manager_can_review_the_top_roles_are_asked(self):
        d = self.today - timedelta(days=7)
        asked = self.worker_request("add", "in", d, "08:00")
        self.foreign_case(d, creator="wm1", code="W1")                                  # wm1, W1's only manager, opened it; no one above him
        self.expire_all()
        told = self.told_by_name()
        self.assertIn("请在「工时更正案件」里复核", told["adm"])                              # the admin is the only account that can review it
        self.assertIn("不能自己复核", told["wm1"])
        self.assertIn("由运营负责人", told["wy"])
        self.assertIn("无需你操作", told["hr"])
        self.assertNotIn("没有人", told["hr"])
        case_id = self.db.scalars(select(ClockCorrectionCase)).one().id
        self.assertTrue(CC.get_case(self.db, self.admin, case_id)["can_review"])
        self.assertEqual(self.listed_expiry(asked["id"], user=self.admin)["expired_into"], "no_manager")

    def test_when_nobody_at_all_can_review_hr_is_told_to_appoint_somebody_and_nobody_is_told_it_is_handled(self):
        self.admin.is_active = False
        self.db.commit()
        d = self.today - timedelta(days=7)
        self.worker_request("add", "in", d, "08:00")
        self.foreign_case(d, creator="wm1", code="W1")
        self.expire_all()
        told = self.told_by_name()
        self.assertEqual(sorted(told), ["hr", "wm1", "wy"])
        self.assertIn("目前没有人能复核", told["wm1"])
        self.assertNotIn("由运营负责人", told["wm1"])
        self.assertIn("目前还没有人可以复核，已请人事安排", told["wy"])
        self.assertIn("请人事为这个现场指定能复核的负责人", told["hr"])
        self.assertNotIn("无需你操作", told["hr"])
        self.assertTrue(all("请在「工时更正案件」里复核" not in body for body in told.values()))

    def top_roles(self, *names):
        for name, role in names:
            self.db.add(User(username=name, password_hash="x", display_name=name, role=role, is_active=True))
        self.db.commit()

    def asked_to_review(self):
        return sorted(m.recipient for m in self.messages(subject="打卡更正申请已过期，已转运营处理") if m.recipient and "请在「工时更正案件」里复核" in m.body)

    def test_the_top_roles_are_asked_in_turn_when_nobody_below_can(self):
        self.admin.is_active = False
        self.top_roles(("chair1", "chair"), ("ceo1", "ceo"))
        d = self.today - timedelta(days=7)
        self.worker_request("add", "in", d, "08:00")
        self.foreign_case(d, creator="wm1", code="W1")
        self.expire_all()
        self.assertEqual(self.asked_to_review(), ["ceo1", "chair1"])                      # chair and ceo count, not only admin

    def test_the_top_role_fallback_leaves_out_the_requester_the_person_and_the_creator(self):
        self.top_roles(("chair1", "chair"), ("ceo1", "ceo"))
        d = self.today - timedelta(days=7)
        asked = self.worker_request("add", "in", d, "08:00")
        self.db.get(ClockCorrection, asked["id"]).requested_by = "adm"                    # the admin filed it for the worker: not his to review
        self.y.user_id = self.db.scalar(select(User.id).where(User.username == "ceo1"))   # and the person is the ceo's own account
        self.db.commit()
        self.foreign_case(d, creator="wm1", code="W1")
        self.expire_all()
        self.assertEqual(self.asked_to_review(), ["chair1"])
        own = [m for m in self.messages(subject="打卡更正申请已过期，已转运营处理") if m.recipient == "adm"]
        self.assertEqual(len(own), 1)                                                     # the requester has his own message only
        self.assertNotIn("请在「工时更正案件」里复核", own[0].body)
        self.assertEqual([m for m in self.messages(subject="打卡更正申请已过期，已转运营处理") if m.recipient == "ceo1"], [])

    def test_the_creator_among_the_top_roles_does_not_review_it_either(self):
        self.wm1.is_active = False
        self.top_roles(("chair1", "chair"))
        d = self.today - timedelta(days=7)
        self.worker_request("add", "in", d, "08:00")
        self.foreign_case(d, creator="adm", code="W1")                                    # the admin opened it by hand
        self.expire_all()
        self.assertEqual(self.asked_to_review(), ["chair1"])

    def test_a_top_role_account_that_cannot_open_the_case_is_not_asked_and_hr_is_told_to_appoint(self):
        self.admin.bound_biz_line = "ZZ"                                                  # an account bound to a business line sees only that line
        self.db.commit()
        d = self.today - timedelta(days=7)
        asked = self.worker_request("add", "in", d, "08:00")
        self.foreign_case(d, creator="wm1", code="W1")
        self.expire_all()
        case_id = self.db.scalars(select(ClockCorrectionCase)).one().id
        with self.assertRaises(HTTPException):
            CC.get_case(self.db, self.admin, case_id)                                      # the premise: he cannot open it
        told = self.told_by_name()
        self.assertNotIn("adm", told)
        self.assertIn("请人事为这个现场指定能复核的负责人", told["hr"])
        self.assertEqual(self.listed_expiry(asked["id"], user=self.wm1)["expired_into"], "nobody")

    def test_everybody_is_told_that_nobody_can_review_not_that_somebody_handles_it(self):
        self.admin.is_active = False
        self.package_leader()
        d = self.today - timedelta(days=7)
        asked = self.worker_request("add", "in", d, "08:00", user=self.wk_p)
        self.foreign_case(d, creator="wm1", code="W1", person=self.p)
        self.db.commit()
        self.expire_all()
        told = self.told_by_name()
        for who in ("tl1", "wm1", "hr"):
            self.assertIn("目前没有人能复核这个案件", told[who], who)
            self.assertNotIn("由运营负责人", told[who], who)
            self.assertNotIn("现场没有驻仓经理", told[who], who)                          # wm1 IS the site's manager: the sentence says what is missing
        self.assertIn("不是案件的创建人、申请人或当事人本人", told["hr"])
        self.assertIn("目前还没有人可以复核", told["wp"])
        self.assertEqual(self.listed_expiry(asked["id"], user=self.wm1)["expired_into"], "nobody")
        self.assertEqual(self.db.scalars(select(AuditLog).where(AuditLog.action == "clock_correction_expire")).one().detail.count('"nobody"'), 1)

    def test_a_case_of_another_site_that_nobody_can_review_is_said_so_to_hr_the_worker_and_both_sites(self):
        self.admin.is_active = False
        d = self.today - timedelta(days=7)
        asked = self.worker_request("add", "in", d, "08:00")
        self.foreign_case(d, creator="wm2", code="W2")                                    # W2's only manager opened it; nobody else anywhere
        self.expire_all()
        told = self.told_by_name()
        self.assertIn("目前没有人能复核这个案件", told["wm2"])
        self.assertIn("请人事为现场 W2 指定能复核的负责人", told["hr"])
        self.assertIn("案件 #", told["hr"])
        self.assertIn("目前还没有人可以复核那个案件", told["wy"])
        self.assertIn("目前还没有人可以复核那个案件", told["wm1"])                          # this site's lead is not promised a coordinator
        self.assertNotIn("协调", told["wm1"] + told["wy"])
        self.assertEqual(self.listed_expiry(asked["id"], user=self.wm1)["expired_into"], "other_site_nobody")   # another site's case

    def test_the_person_is_not_among_the_site_leads_asked_after_a_relink(self):
        """The request was filed by one account, the person's record was relinked to W1's second manager since: that manager cannot
        review his own punches (the case page says so), so the leads are not enough and those above are asked."""
        wm1b = User(username="wm1b", password_hash="x", display_name="WM1 b", role="warehouse_manager", is_active=True)
        od = User(username="od", password_hash="x", display_name="Ops Director", role="operations_director", is_active=True)
        self.db.add_all([wm1b, od])
        self.db.flush()
        self.db.add(StaffScopeAssignment(user_id=wm1b.id, staff_role="warehouse_manager", scope_type="warehouse", warehouse_code="W1",
                                         effective_from=self.start, status="active"))
        self.db.commit()
        d = self.today - timedelta(days=7)
        asked = self.worker_request("add", "in", d, "08:00")
        self.y.user_id = wm1b.id
        self.db.commit()
        self.foreign_case(d, creator="wm1", code="W1")
        self.expire_all()
        told = self.told_by_name()
        self.assertNotIn("wm1b", told)                                                  # not asked, not told: it is his own day
        self.assertIn("请在「工时更正案件」里复核", told["od"])
        self.assertIn("由运营负责人", told["wm1"])
        case_id = self.db.scalars(select(ClockCorrectionCase)).one().id
        self.assertFalse(CC.get_case(self.db, wm1b, case_id)["can_review"])
        self.assertEqual(self.listed_expiry(asked["id"], user=od)["expired_into"], "no_manager")

    def test_a_team_leader_alone_at_a_site_does_not_make_it_a_site_with_a_manager(self):
        od = User(username="od", password_hash="x", display_name="Ops Director", role="operations_director", is_active=True)
        tl = User(username="tl9", password_hash="x", display_name="Team Lead W9", role="team_leader", is_active=True)
        self.db.add_all([od, tl])
        self.db.flush()
        pkg = self.package("X-9", "W9", "werkvertrag")
        self.place(self.v, pkg)
        self.db.add(StaffScopeAssignment(user_id=tl.id, staff_role="team_leader", scope_type="work_package", work_package_id=pkg.id,
                                         effective_from=self.start, status="active"))
        self.db.commit()
        d = self.today - timedelta(days=7)
        asked = C.request_correction(self.db, self.wk_v, C.CorrectionRequestIn(kind="add", clock_type="in", work_date=d, clock_time="08:00",
                                                                                warehouse_code="W9", reason="手机没电漏打卡了"), self.when(self.today, 10))
        self.expire_all()
        told = self.told_by_name()
        self.assertIn("无需你操作", told["tl9"])
        self.assertNotIn("复核", told["tl9"])
        self.assertIn("请在「工时更正案件」里复核", told["od"])
        self.assertIn("由运营负责人", told["wv"])
        self.assertEqual(self.listed_expiry(asked["id"], user=od)["expired_into"], "no_manager")

    def test_neither_the_requester_nor_the_person_nor_the_creator_is_asked_among_those_above(self):
        for name in ("od_a", "od_b", "od_c"):
            self.db.add(User(username=name, password_hash="x", display_name=name, role="operations_director", is_active=True))
        self.db.flush()
        d = self.today - timedelta(days=7)
        C.request_correction(self.db, self.wk_v, C.CorrectionRequestIn(kind="add", clock_type="in", work_date=d, clock_time="08:00",
                                                                        warehouse_code="W9", reason="手机没电漏打卡了"), self.when(self.today, 10))
        self.v.user_id = self.db.scalar(select(User.id).where(User.username == "od_b"))   # the person was relinked to another account since
        self.wk_v.role = "operations_director"                                          # and the account that asked is one of those above too
        self.db.add(ClockCorrectionCase(employee_id=self.v.id, work_date=d, warehouse_code="W9", active_key=f"{self.v.id}:{d}",
                                        reason="W9", evidence="x", proposal=json.dumps({"start": "08:00", "end": "16:00", "end_day_offset": 0}),
                                        original_snapshot=json.dumps({"punches": [], "timesheets": []}), created_by="od_c"))
        self.db.commit()
        self.expire_all()
        told = self.messages(subject="打卡更正申请已过期，已转运营处理")
        asked = sorted(m.recipient for m in told if m.recipient and "请在「工时更正案件」里复核" in m.body)
        self.assertEqual(asked, ["od_a"])                                                # not od_b (the person), od_c (the creator), wv (the requester)
        self.assertEqual([m.recipient for m in told if m.recipient == "wv"], ["wv"])      # the requester has the worker's message only
        self.assertEqual([m.recipient for m in told if m.recipient in ("od_b", "od_c")], [])

    def test_a_site_without_a_manager_is_named_as_such_to_the_worker_the_desk_and_the_audit(self):
        od = User(username="od", password_hash="x", display_name="Ops Director", role="operations_director", is_active=True)
        self.db.add(od)
        self.db.commit()
        d = self.today - timedelta(days=7)
        body = C.CorrectionRequestIn(kind="add", clock_type="in", work_date=d, clock_time="08:00", warehouse_code="W9", reason="手机没电漏打卡了")
        asked = C.request_correction(self.db, self.wk_v, body, self.when(self.today, 10))
        self.expire_all()
        told = {(m.recipient or m.recipient_role): m.body for m in self.messages(subject="打卡更正申请已过期，已转运营处理")}
        self.assertIn("由运营负责人在「工时更正案件」里处理", told["wv"])                     # not "the site manager": there is none
        self.assertNotIn("驻仓经理", told["wv"])
        self.assertIn("请在「工时更正案件」里复核", told["od"])
        self.assertIn("由运营负责人", told["hr"])
        self.assertEqual(self.listed_expiry(asked["id"], user=od)["expired_into"], "no_manager")

    def test_the_fallback_reaches_those_above_inside_their_scope_only(self):
        self.db.add_all([
            User(username="rm_in", password_hash="x", display_name="RM in", role="regional_manager", is_active=True),
            User(username="rm_out", password_hash="x", display_name="RM out", role="regional_manager", is_active=True),
            User(username="mgr_in", password_hash="x", display_name="Mgr in", role="mgr", is_active=True, bound_warehouse="W9"),
            User(username="mgr_out", password_hash="x", display_name="Mgr out", role="mgr", is_active=True, bound_warehouse="W1"),
            User(username="wh_in", password_hash="x", display_name="Wh in", role="wh", is_active=True, bound_warehouse="W9"),
            User(username="od_all", password_hash="x", display_name="OD", role="operations_director", is_active=True)])
        self.db.flush()
        for name, code in (("rm_in", "W9"), ("rm_out", "W1")):
            uid = self.db.scalar(select(User.id).where(User.username == name))
            self.db.add(StaffScopeAssignment(user_id=uid, staff_role="regional_manager", scope_type="warehouse", warehouse_code=code,
                                             effective_from=self.start, status="active"))
        self.db.commit()
        d = self.today - timedelta(days=7)
        C.request_correction(self.db, self.wk_v, C.CorrectionRequestIn(kind="add", clock_type="in", work_date=d, clock_time="08:00",
                                                                        warehouse_code="W9", reason="手机没电漏打卡了"), self.when(self.today, 10))
        self.expire_all()
        told = self.messages(subject="打卡更正申请已过期，已转运营处理")
        # the unscoped director and those whose scope has W9, and the worker; not the regional manager of W1, not the mgr bound to W1
        self.assertEqual(sorted(m.recipient for m in told if m.recipient), ["mgr_in", "od_all", "rm_in", "wh_in", "wv"])

    def test_a_lead_of_both_sites_is_told_once_when_a_request_joins_a_case_of_another_site(self):
        both = User(username="both", password_hash="x", display_name="Both", role="warehouse_manager", is_active=True)
        self.db.add(both)
        self.db.flush()
        for code in ("W1", "W2"):
            self.db.add(StaffScopeAssignment(user_id=both.id, staff_role="warehouse_manager", scope_type="warehouse", warehouse_code=code,
                                             effective_from=self.start, status="active"))
        self.db.commit()
        d = self.today - timedelta(days=7)
        self.worker_request("add", "in", d, "08:00")
        self.foreign_case(d)
        self.expire_all()
        mine = [m for m in self.messages(subject="打卡更正申请已过期，已转运营处理") if m.recipient == "both"]
        self.assertEqual(len(mine), 1)

    def test_a_void_request_whose_punch_is_still_there_goes_to_a_case(self):
        d = self.today - timedelta(days=7)
        wrong = self.leader_add("in", d, "22:00")
        self.worker_request("void", "in", d, "22:00", event_id=wrong["event_id"])           # the punch is NOT voided
        self.assertEqual(self.expire_all(), {"expired": 1})
        self.assertEqual(len(self.db.scalars(select(ClockCorrectionCase)).all()), 1)
        self.assertEqual(self.db.scalars(select(AuditLog).where(AuditLog.action == "clock_correction_moot")).all(), [])

    def test_the_same_instant_in_the_other_direction_is_not_the_same_punch(self):
        d = self.today - timedelta(days=7)
        self.worker_request("add", "out", d, "17:00")
        self.leader_add("in", d, "17:00")                                                # the same minute, but a clock-in
        self.assertEqual(self.expire_all(), {"expired": 1})
        self.assertEqual(len(self.db.scalars(select(ClockCorrectionCase)).all()), 1)
        self.assertEqual(self.db.scalars(select(AuditLog).where(AuditLog.action == "clock_correction_moot")).all(), [])

    def test_the_same_instant_and_direction_at_the_other_site_is_not_the_same_punch(self):
        d = self.today - timedelta(days=7)
        self.y.secondary_warehouses = '["W2"]'
        self.db.commit()
        self.worker_request("add", "in", d, "08:00")
        C.create_correction(self.db, self.wm2, C.CorrectionIn(employee_id=self.y.id, kind="add", clock_type="in", work_date=d, clock_time="08:00",
                                                              warehouse_code="W2", reason="和本人核对后补录"), self.when(self.today, 10))
        self.assertEqual(self.expire_all(), {"expired": 1})
        self.assertEqual(self.db.scalars(select(AuditLog).where(AuditLog.action == "clock_correction_moot")).all(), [])
        self.assertEqual(len(self.db.scalars(select(ClockCorrectionCase)).all()), 1)

    def test_a_request_that_was_decided_while_the_expiry_waited_for_the_lock_is_left_alone(self):
        d = self.today - timedelta(days=7)
        asked = self.worker_request("add", "in", d, "08:00")
        C.approve_correction(self.db, self.wm1, asked["id"], self.when(self.today, 12))
        before = (len(self.messages()), len(self.db.scalars(select(AuditLog)).all()))
        system = S.SimpleNamespace(username="system", display_name="打卡更正")
        self.assertIs(S._expire_one(self.db, asked["id"], self.when(self.today + timedelta(days=2), 1), system, CC), False)
        self.assertEqual(self.corrections()[0].status, "applied")
        self.assertEqual((len(self.messages()), len(self.db.scalars(select(AuditLog)).all())), before)
        self.assertEqual(self.db.scalars(select(ClockCorrectionCase)).all(), [])

    def test_the_outcome_of_a_hand_made_case_does_not_go_to_hr_when_the_worker_cannot_read_it(self):
        d = self.today - timedelta(days=7)
        self.foreign_case(d)
        (case,) = self.db.scalars(select(ClockCorrectionCase)).all()
        case.warehouse_code = "W1"
        self.wk_y.is_active = False
        self.db.commit()
        detail = CC.get_case(self.db, self.wm1, case.id)
        CC.act(self.db, self.wm1, case.id, CaseActionIn(action="reject", note="核对过门禁记录，不予更正", expected_version=detail["version"],
                                                        expected_fingerprint=detail["fingerprint"]), self.when(self.today + timedelta(days=1), 9))
        self.assertEqual(sorted((m.recipient or "", m.recipient_role or "") for m in self.messages(subject=f"工时更正案件 #{case.id} 状态更新")),
                         [("wm2", ""), ("wy", "")])                                       # the creator and the worker, not HR: that line is for the system's own cases

    def test_the_outcome_of_a_system_case_reaches_hr_when_the_worker_cannot_read_it(self):
        d = self.today - timedelta(days=7)
        self.worker_request("add", "in", d, "08:00")
        self.expire_all()
        (case,) = self.db.scalars(select(ClockCorrectionCase)).all()
        self.wk_y.is_active = False                                                    # a termination deactivated the login after the hand-over
        self.db.commit()
        detail = CC.get_case(self.db, self.wm1, case.id)
        CC.act(self.db, self.wm1, case.id, CaseActionIn(action="reject", note="核对过门禁记录，不予更正", expected_version=detail["version"],
                                                        expected_fingerprint=detail["fingerprint"]), self.when(self.today + timedelta(days=1), 9))
        status = self.messages(subject=f"工时更正案件 #{case.id} 状态更新")
        self.assertEqual(sorted(((m.recipient or "", m.recipient_role or "") for m in status)), [("", "hr"), ("wy", "")])
        self.assertIn("Yuan Worker", [m for m in status if m.recipient_role == "hr"][0].body)

    def test_a_failing_earlier_step_does_not_keep_the_hourly_job_from_expiring_requests(self):
        from unittest import mock
        row = ClockCorrection(employee_id=self.y.id, kind="add", clock_type="in", work_date=self.today - timedelta(days=9), clock_time="08:00",
                              warehouse_code="W1", reason="手机没电漏打卡了", source="worker", status="pending_approval",
                              requested_by="wy", worker_status="n/a")
        self.db.add(row)
        self.db.commit()
        with mock.patch.object(S, "deem_corrections", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):                                      # the failure is still reported to the job log …
                S.hourly(self.db)
        self.db.refresh(row)
        self.assertEqual((row.status, row.approved_by), ("rejected", "system"))        # … but the expiry ran

    def test_the_hourly_job_expires_overdue_requests(self):
        row = ClockCorrection(employee_id=self.y.id, kind="add", clock_type="in", work_date=self.today - timedelta(days=9), clock_time="08:00",
                              warehouse_code="W1", reason="手机没电漏打卡了", source="worker", status="pending_approval",
                              requested_by="wy", worker_status="n/a")
        self.db.add(row)
        self.db.commit()
        self.assertGreaterEqual(S.hourly(self.db), 1)
        self.db.refresh(row)
        self.assertEqual((row.status, row.approved_by), ("rejected", "system"))

    def test_a_deactivated_login_is_not_a_person_who_was_told(self):
        self.wk_y.is_active = False                                             # what a termination does by default
        self.db.commit()
        d = self.today - timedelta(days=1)
        self.assertIs(self.leader_add("in", d, "08:00")["notified"], False)
        self.assertEqual(self.messages(subject="打卡更正已生效，请核对")[-1].recipient_role, "hr")    # HR got it, not an account nobody reads
        flags = {r["employee_id"]: r["has_login"] for r in C.correction_list(skip=0, limit=100, user=self.wm1, db=self.db)}
        self.assertIs(flags[self.y.id], False)

    def test_a_package_team_leader_finds_the_people_of_the_package_only(self):
        tl = self.package_leader()
        self.assertEqual([p["name"] for p in self.people("Person", user=tl)], ["Placed Person"])
        self.assertEqual(self.people("Yuan", user=tl), [])                      # at W1 as well, but not on the package
        self.assertEqual([p["name"] for p in self.people("Yuan")], ["Yuan Worker"])

    def test_only_the_roles_that_may_correct_can_search(self):
        with self.assertRaises(HTTPException) as bad:
            self.people("Yuan", user=self.wk_y)
        self.assertEqual(bad.exception.status_code, 403)

    def test_a_rejected_request_carries_the_reason_to_the_worker(self):
        d = self.today - timedelta(days=1)
        self.leader_add("in", d, "08:00")
        asked = self.worker_request("add", "out", d, "16:00")
        C.reject_correction(self.db, self.wm1, asked["id"], C.CorrectionObjectionIn(reason="排班表上是 15:00 下班"),
                            self.when(self.today, 11))
        (row,) = [r for r in C.correction_list(skip=0, limit=100, user=self.wk_y, db=self.db) if r["id"] == asked["id"]]
        self.assertEqual((row["status"], row["reject_reason"]), ("rejected", "排班表上是 15:00 下班"))
        self.assertTrue(all(r["reject_reason"] is None for r in C.correction_list(skip=0, limit=100, user=self.wk_y, db=self.db)
                            if r["id"] != asked["id"]))
        (msg,) = self.messages(subject="打卡更正申请已驳回")
        self.assertEqual(msg.recipient, "wy")
        self.assertIn(f"更正 #{asked['id']}", msg.body)         # which request, not only why
        self.assertIn("排班表上是 15:00 下班", msg.body)

    def test_open_day_reminder_reads_like_a_sentence_and_is_sent_once_a_day(self):
        d = self.today - timedelta(days=3)
        self.leader_add("in", d, "08:00")
        now = self.when(self.today, 9)
        first = C.escalate_open_days(self.db, now)
        self.assertEqual(first, {"to_site": 1, "to_hr": 0})
        (msg,) = self.messages(sender_display="缺卡跟进")
        self.assertEqual(msg.subject, f"[缺卡跟进·现场] Yuan Worker（Y1） {d} 打卡不完整，已 3 天")
        self.assertIn("已过去 3 天", msg.body)
        self.assertNotIn("correction:", msg.subject + msg.body)
        self.assertNotIn("员工 #", msg.body)
        self.assertEqual(C.escalate_open_days(self.db, self.when(self.today, 10)), {"to_site": 0, "to_hr": 0})
        tomorrow = C.escalate_open_days(self.db, self.when(self.today + timedelta(days=1), 9))
        self.assertEqual(tomorrow["to_site"], 1)                # still open the next day: once more, 「已 4 天」
        self.assertTrue(any("已 4 天" in m.subject for m in self.messages(sender_display="缺卡跟进")))

    def test_a_reminder_sent_in_the_old_form_today_is_not_sent_again(self):
        d = self.today - timedelta(days=3)
        self.leader_add("in", d, "08:00")
        self.db.add(SystemMessage(sender="system", sender_display="缺卡跟进", recipient="wm1",
                                  subject=f"[correction:{self.y.id}:{d}:{self.today}:site]", body="old", msg_type="task"))
        self.db.commit()
        self.assertEqual(C.escalate_open_days(self.db, self.when(self.today, 9)), {"to_site": 0, "to_hr": 0})

    # ── F-16 ──

    def test_whoever_may_correct_can_list_the_punches_of_the_day(self):
        d = self.today - timedelta(days=2)
        self.leader_add("in", d, "22:00")
        wrong = self.leader_add("out", d, "23:00")
        C.create_correction(self.db, self.wm1, C.CorrectionIn(employee_id=self.y.id, kind="void", clock_type="out",
                            work_date=d, clock_time="23:00", warehouse_code="W1", event_id=wrong["event_id"],
                            reason="时间记错了要作废"), self.when(self.today, 10, 5))
        self.leader_add("out", d, "05:00", day_offset=1, now=self.when(self.today, 10, 10))
        now = self.when(self.today, 11)
        for user, employee_id in ((self.wk_y, None), (self.wm1, self.y.id), (self.hr, self.y.id)):
            view = S.day_punches(self.db, user, d, now, employee_id)
            self.assertEqual(view["employee"], "Yuan Worker（Y1）")
            self.assertEqual([(x["clock_type"], x["clock_time"], x["day_offset"], x["voided"]) for x in view["punches"]],
                             [("in", "22:00", 0, False), ("out", "23:00", 0, True), ("out", "05:00", 1, False)], user.username)
            self.assertEqual(view["punches"][1]["id"], wrong["event_id"])
            self.assertTrue(all(x["warehouse_code"] == "W1" for x in view["punches"]))

    def test_punch_list_stays_inside_the_correction_scope(self):
        d = self.today - timedelta(days=1)
        self.leader_add("in", d, "08:00")
        now = self.when(self.today, 11)
        with self.assertRaises(HTTPException) as bad:           # a worker sees only their own punches
            S.day_punches(self.db, self.wk_v, d, now, self.y.id)
        self.assertEqual(bad.exception.status_code, 403)
        # someone outside the caller's sites reads exactly like an id that does not exist: no name, no "exists"
        tl = self.package_leader()                              # appointed to the package at W1; Y is not on it
        outside = [(self.wm2, self.y.id), (tl, self.y.id), (self.wm2, self.v.id), (self.wm2, 999999), (tl, 999999)]
        for user, employee_id in outside:
            with self.assertRaises(HTTPException) as bad:
                S.day_punches(self.db, user, d, now, employee_id)
            self.assertEqual((bad.exception.status_code, bad.exception.detail), (404, "员工不存在"), (user.username, employee_id))
        self.assertEqual(S.day_punches(self.db, tl, d, now, self.p.id)["employee"], "Placed Person（P1）")   # their own people
        self.kiosk(self.at(9, 0, d), badge=BADGE2)              # V clocks in at W1 (待归属): now W1's manager may see it …
        self.assertEqual(len(S.day_punches(self.db, self.wm1, d, now, self.v.id)["punches"]), 1)
        with self.assertRaises(HTTPException) as bad:           # … and W2's manager still may not
            S.day_punches(self.db, self.wm2, d, now, self.v.id)
        self.assertEqual(bad.exception.status_code, 404)
        with self.assertRaises(HTTPException) as bad:           # outside the correction window
            S.day_punches(self.db, self.wm1, self.today - timedelta(days=8), now, self.y.id)
        self.assertEqual(bad.exception.status_code, 409)
        no_record = User(username="norec", password_hash="x", display_name="No Record", role="worker", is_active=True)
        self.db.add(no_record)
        self.db.commit()
        with self.assertRaises(HTTPException) as bad:
            S.day_punches(self.db, no_record, d, now)
        self.assertEqual(bad.exception.status_code, 404)

    def test_punch_list_over_http(self):
        from backend.database import get_db
        from backend.middleware.auth import token_for
        d = self.today - timedelta(days=1)
        self.leader_add("in", d, "08:00")
        app = FastAPI()
        app.include_router(C.router)

        def database():
            yield self.db
        app.dependency_overrides[get_db] = database

        async def check():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                url = f"/api/v1/clock/corrections/punches?work_date={d.isoformat()}"
                self.assertEqual((await client.get(url)).status_code, 401)
                own = await client.get(url, headers={"Authorization": "Bearer " + token_for(self.wk_y)})
                self.assertEqual((own.status_code, len(own.json()["punches"])), (200, 1))
                lead = await client.get(url + f"&employee_id={self.y.id}", headers={"Authorization": "Bearer " + token_for(self.wm1)})
                self.assertEqual((lead.status_code, lead.json()["punches"][0]["clock_time"]), (200, "08:00"))
                other = await client.get(url + f"&employee_id={self.y.id}", headers={"Authorization": "Bearer " + token_for(self.wk_v)})
                self.assertEqual(other.status_code, 403)
                # the list of corrections is still reachable next to the new route
                listing = await client.get("/api/v1/clock/corrections", headers={"Authorization": "Bearer " + token_for(self.wk_y)})
                self.assertEqual((listing.status_code, type(listing.json())), (200, list))
        asyncio.run(check())


class CorrectionMessagesTest(unittest.TestCase):
    def test_every_refusal_of_the_correction_service_has_german_english_and_arabic(self):
        """The page shows a refusal through uiText(detail): a text missing from the catalogue reaches a worker who
        reads German, English or Arabic in Chinese (found in the check of the worker panel, 2026-11-10). Covers the
        refusals the service raises itself (and the two it passes on, PASSED_ON); not the English texts the framework
        gives for malformed input (a reason over 500 characters): the page has to stop those before sending."""
        import ast
        import json
        from pathlib import Path
        root = Path(__file__).resolve().parents[2]
        tree = ast.parse((root / "backend/services/clock_corrections.py").read_text(encoding="utf-8"))
        texts = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "HTTPException" and len(node.args) > 1:
                detail = node.args[1]
                if isinstance(detail, ast.Constant) and isinstance(detail.value, str):
                    texts.add(detail.value)
                elif isinstance(detail, ast.Dict):
                    texts.update(v.value for k, v in zip(detail.keys, detail.values)
                                 if getattr(k, "value", None) == "message" and isinstance(v, ast.Constant))
            elif isinstance(node, ast.Assign) and all(isinstance(t, ast.Name) and t.id.isupper() for t in node.targets):
                values = node.value.elts if isinstance(node.value, ast.Tuple) else [node.value]   # PASSED_ON is a tuple
                texts.update(v.value for v in values if isinstance(v, ast.Constant) and isinstance(v.value, str))
        self.assertGreater(len(texts), 30)
        catalogue = json.loads((root / "frontend/src/i18n/ui-clock-corrections.json").read_text(encoding="utf-8"))
        missing = sorted(t for t in texts if not all((catalogue.get(t) or {}).get(lang, "").strip() for lang in ("de", "en", "ar")))
        self.assertEqual(missing, [])
        self.assertIn("ui-clock-corrections.json", (root / "frontend/src/i18n/uiText.js").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
