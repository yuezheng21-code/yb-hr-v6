"""Phase 0 batch 2 checker findings, lane CLOCK (实施总计划 0.6, K2, K3; 0.3 for the 待归属 assignment).

B2-M3 = B2-P2  several placements of one person at one warehouse on one day (K2: Werk of client A + Dienst of client B):
               the clock-in is not linked to the newest one any more — no placement, no package, 待归属 with
               「同一仓有多个驻场，请选工作包」 unless the punch names the package; the clock draft leaves the package empty
               when the day's events carry different packages (billing may only be lower or wait, never too high).
B2-P4          team-leader roll call records everyone employed that day (outsiders as 待归属, recorded_by = the team
               leader); people without an employment that day fail one by one, the others are still recorded.
B2-P7          the 待归属 red alert is one per person, day and warehouse (the second site's lead is told too).
B2-P11         「只凭驻场进场」 has no override; from the effective date the hourly job re-runs the list and alerts HR about
               blocking rows that appeared after the switch.
B2-P1 (clock)  HR cannot assign a 待归属 shift to a placement that the 0.3 rules (may_work.placement_blockers) forbid on that
               work date, e.g. a legacy 'completed' AÜG placement (422 with the reasons).

Each test fails on HEAD e3fbff1 and passes after the fix (checker probes p0b2-check-people/probe_clock.py C1, C4, C6, C9,
probe_staffing.py S10 and p0b2-check-money/probe_billing_b2.py::TwoPackagesSameSite)."""
import json
import unittest
from datetime import datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import select

from backend.models.clock import ClockEvent
from backend.models.domain import CustomerContract, StaffScopeAssignment, WorkAssignment
from backend.models.employee import Employee
from backend.models.message import SystemMessage
from backend.models.system_setting import SystemSetting
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.routers import clock as C
from backend.services import sites as S
from backend.services.clock_drafts import draft_from_clock
from backend.tests.test_p0_site_access import BADGE, BADGE2, TZ, SiteBase, fixed_now

SEVERAL = "同一仓有多个驻场，请选工作包"


class Helpers(SiteBase):
    def legal_aueg(self, *people, employer=None):
        """AU-1's client contract signed by Rental 579 (AÜG permit); ``people`` employed by ``employer`` (default Rental 579)."""
        from backend.models.group import LegalEntity
        r579 = LegalEntity(code="R579", name="Rental 579 GmbH", short_name="Rental 579", roles='["aueg"]',
                           aueg_permit_no="AÜG-1", aueg_permit_unlimited=True)
        self.db.add(r579)
        self.db.flush()
        self.db.get(CustomerContract, self.aueg.customer_contract_id).entity_id = r579.id
        for emp in people:
            emp.entity_id = (employer or r579).id
        self.db.commit()
        return r579

    def store_switch(self, effective_from):
        value = json.dumps({"enabled": True, "effective_from": effective_from.isoformat(), "confirmed_by": "Admin",
                            "confirmations": {k: True for k in S.SWITCH_CONFIRMATIONS}, "override": None})
        self.db.add(SystemSetting(key=S.PLACEMENT_ONLY_KEY, value=value, updated_by="Admin"))
        self.db.commit()

    def hr_alerts(self, prefix):
        return self.db.scalars(select(SystemMessage).where(SystemMessage.subject.like(prefix + "%"),
                                                           SystemMessage.recipient_role == "hr")
                               .order_by(SystemMessage.id)).all()


# ── B2-M3 = B2-P2: several placements at one warehouse ────────────────────────────────────────────────────────────────
class SeveralPlacementsAtOneSiteTests(Helpers):
    """V (home W9) holds a Werk placement of client A and a Dienst placement of client B at W2 (K2 allows it)."""

    def setUp(self):
        super().setUp()
        self.werk_a = self.package("A-WERK", "W2", "werkvertrag")
        self.dienst_b = self.package("B-DIENST", "W2", "dienstvertrag")
        self.pa = self.place(self.v, self.werk_a, start=self.start)
        self.pb = self.place(self.v, self.dienst_b, start=self.today - timedelta(days=5))   # the newer one
        self.db.commit()

    def v_events(self):
        return self.events(self.v)

    def test_the_shift_is_not_linked_to_either_package_and_waits_for_hr(self):
        """HEAD: both events and the draft timesheet carry B-DIENST (the newest placement), 7.5 h billable to client B."""
        r = self.kiosk(self.at(7), badge=BADGE2, wh="W2")
        self.assertTrue(r["unassigned_site"])
        self.assertIn("多个驻场", r["site_note"])
        self.kiosk(self.at(15), badge=BADGE2, wh="W2")
        self.assertEqual([(e.clock_type, e.work_assignment_id, e.work_package_id, e.unassigned_site, e.site_resolution)
                          for e in self.v_events()], [("in", None, None, True, None), ("out", None, None, True, None)])
        draft_from_clock(self.db, self.today, self.today)
        ts = self.db.scalar(select(Timesheet).where(Timesheet.employee_id == self.v.id))
        self.assertEqual((ts.warehouse_code, ts.work_package_id, ts.hours), ("W2", None, 8.0))   # pay goes on, no package  # 1.7: no automatic § 4 ArbZG top-up — nothing declared, the clocked break (none) counts, hours not cut
        # the queue says why and offers both placements; billing waits for it (sites.open_unassigned_shifts)
        row = self.queue()["rows"][0]
        self.assertEqual((row["warehouse_code"], row["status"], row["reason"]), ("W2", "open", SEVERAL))
        self.assertEqual(sorted(c["package_no"] for c in row["placements"]), ["A-WERK", "B-DIENST"])
        self.assertIn((self.v.id, self.today, "W2"), S.open_unassigned_shifts(self.db, self.today, self.today))
        alert = self.hr_alerts(C.UNASSIGNED_ALERT)
        self.assertEqual(len(alert), 1)
        self.assertIn("多个驻场", alert[0].body)
        # HR picks the package: events and the draft get it
        out = C.assign_unassigned(row["event_id"], C.UnassignedAssignIn(work_assignment_id=self.pa.id), self.hr, self.db)
        self.assertEqual(out["timesheets_linked"], [ts.ts_no])
        self.db.refresh(ts)
        self.assertEqual((ts.work_package_id, ts.work_assignment_id), (self.werk_a.id, self.pa.id))
        self.assertEqual({e.work_package_id for e in self.v_events()}, {self.werk_a.id})

    def test_two_werk_placements_of_two_clients_too(self):
        """Probe S10: TEMU Werk + Amazon Werk at the shared site → HEAD linked the shift to the newer one (Amazon)."""
        self.pb.status = "cancelled"
        amazon = self.package("AMZ-WERK", "W2", "werkvertrag")
        self.place(self.v, amazon, start=self.today - timedelta(days=1))
        self.db.commit()
        token = self.qr_w2()
        with fixed_now(self.at(7)):
            info = C.qr_info(token, user=self.wk_v, db=self.db)     # the phone can offer the choice before the punch
        self.assertEqual([p["package_no"] for p in info["package_choices"]], ["A-WERK", "AMZ-WERK"])
        self.assertIn("多个驻场", info["site_note"])
        with fixed_now(self.at(7)):
            r = C.qr_punch(C.QrPunchIn(token=token), user=self.wk_v, db=self.db)
        self.assertTrue(r["unassigned_site"])
        ev = self.v_events()[0]
        self.assertEqual((ev.work_package_id, ev.work_assignment_id, ev.site_resolution_note), (None, None, SEVERAL))

    def qr_w2(self):
        from backend.models.clock import ClockQrCode
        self.db.add(ClockQrCode(warehouse_code="W2", label="入口", token="static-token-w2", created_by="t", active=True))
        self.db.commit()
        return "static-token-w2"

    def test_a_punch_that_names_the_package_is_linked_to_it(self):
        r = C.kiosk_punch(self.db, self.admin, C.KioskBadgeIn(warehouse_code="W2", badge=BADGE2,
                                                              work_package_id=self.werk_a.id), self.at(7))
        self.assertFalse(r["unassigned_site"])
        ev = self.v_events()[0]
        self.assertEqual((ev.work_assignment_id, ev.work_package_id, ev.unassigned_site), (self.pa.id, self.werk_a.id, False))
        self.kiosk(self.at(15), badge=BADGE2, wh="W2")
        self.assertEqual(self.v_events()[-1].work_package_id, self.werk_a.id)   # the clock-out follows its clock-in
        draft_from_clock(self.db, self.today, self.today)
        self.assertEqual(self.db.scalar(select(Timesheet.work_package_id).where(Timesheet.employee_id == self.v.id)),
                         self.werk_a.id)
        self.assertEqual(self.queue()["rows"], [])

    def test_one_placement_at_the_warehouse_still_links(self):
        self.pb.status = "cancelled"
        self.db.commit()
        r = self.kiosk(self.at(7), badge=BADGE2, wh="W2")
        self.assertFalse(r["unassigned_site"])
        self.assertEqual(self.v_events()[0].work_package_id, self.werk_a.id)

    def test_a_split_day_is_not_billed_to_one_package(self):
        """Morning shift named A, afternoon shift without a choice → F-P6 (lead's decision, topic 3): one draft per
        package segment — A gets its 4 h, the afternoon waits without a package; HR assigning the afternoon to B links
        only the afternoon's draft. HEAD (B2-M3): one draft for the day without a package, HR had to split it by hand.
        Before B2-M3: the afternoon was linked to B and the draft took the first package found (A) for all 8 h."""
        C.kiosk_punch(self.db, self.admin, C.KioskBadgeIn(warehouse_code="W2", badge=BADGE2, work_package_id=self.werk_a.id),
                      self.at(6))
        self.kiosk(self.at(10), badge=BADGE2, wh="W2")
        self.kiosk(self.at(11), badge=BADGE2, wh="W2")
        self.kiosk(self.at(15), badge=BADGE2, wh="W2")
        draft_from_clock(self.db, self.today, self.today)
        am, pm = self.db.scalars(select(Timesheet).where(Timesheet.employee_id == self.v.id).order_by(Timesheet.start_time)).all()
        self.assertEqual([(t.start_time, t.end_time, t.break_minutes, t.hours, t.work_package_id) for t in (am, pm)],
                         [("06:00", "11:00", 60, 4.0, self.werk_a.id), ("11:00", "15:00", 0, 4.0, None)])
        self.assertIn("待归属", pm.notes)
        row = self.queue()["rows"][0]
        out = C.assign_unassigned(row["event_id"], C.UnassignedAssignIn(work_assignment_id=self.pb.id), self.hr, self.db)
        self.assertEqual((out["timesheets_linked"], out["timesheets_to_correct"]), ([pm.ts_no], []))
        self.db.refresh(am)
        self.db.refresh(pm)
        self.assertEqual((am.work_package_id, pm.work_package_id), (self.werk_a.id, self.dienst_b.id))

    def test_clock_drafts_keep_the_package_only_when_all_events_agree(self):
        """services/clock_drafts directly, with events as they come from older data. Before B2-M3: the first package
        found. F-P6: one draft per package segment; a draft carries a package only when all its events agree."""
        def shift(day, pkg_in, pkg_out, start="06:00:00", end="10:00:00"):
            for typ, t, pkg in (("in", start, pkg_in), ("out", end, pkg_out)):
                self.db.add(ClockEvent(employee_id=self.s.id, emp_name=self.s.name, work_date=day, clock_type=typ,
                                       clock_time=t, warehouse_code="W2", work_package_id=pkg))
        d1, d2, d3 = (self.today - timedelta(days=n) for n in (3, 2, 1))
        shift(d1, self.werk_a.id, self.werk_a.id)
        shift(d1, self.dienst_b.id, self.dienst_b.id, "11:00:00", "15:00:00")       # two packages
        shift(d2, self.werk_a.id, self.werk_a.id)
        shift(d2, None, None, "11:00:00", "15:00:00")                                # one shift without a package
        shift(d3, self.werk_a.id, self.werk_a.id)
        shift(d3, self.werk_a.id, self.werk_a.id, "11:00:00", "15:00:00")           # all on A
        shift(d1 - timedelta(days=1), self.werk_a.id, self.dienst_b.id)               # in / out disagree (old data)
        self.db.commit()
        self.assertEqual(draft_from_clock(self.db, d1 - timedelta(days=1), d3, employee_ids=[self.s.id])["created"], 6)
        got = sorted((t.work_date, t.start_time, t.work_package_id or 0)
                     for t in self.db.scalars(select(Timesheet).where(Timesheet.employee_id == self.s.id)))
        self.assertEqual(got, [(d1 - timedelta(days=1), "06:00", 0),
                               (d1, "06:00", self.werk_a.id), (d1, "11:00", self.dienst_b.id),
                               (d2, "06:00", self.werk_a.id), (d2, "11:00", 0), (d3, "06:00", self.werk_a.id)])


# ── B2-P4: team-leader roll call ──────────────────────────────────────────────────────────────────────────────────────
class TeamLeaderRollCallTests(Helpers):
    def setUp(self):
        super().setUp()
        self.tl = User(username="tl1", password_hash="x", display_name="TL Tom", role="team_leader", is_active=True)
        self.db.add(self.tl)
        self.db.flush()
        self.db.add(StaffScopeAssignment(user_id=self.tl.id, staff_role="team_leader", scope_type="work_package",
                                         work_package_id=self.aueg.id, effective_from=self.start, status="active"))
        self.db.commit()

    def roll(self, ids, typ="in", hh=7):
        with fixed_now(self.at(hh)):
            return C.roll_call(C.RollCallIn(warehouse_code="W1", employee_ids=ids, clock_type=typ), user=self.tl, db=self.db)

    def test_own_member_and_outsider_are_both_recorded(self):
        """Probe C1. HEAD: 403 「只能操作派驻到你负责工作包的人员」 for the whole batch, 0 events.
        F-P7: the outsider's row carries no name (id and status only)."""
        self.legal_aueg(self.p)   # F-P2: P's AÜG placement as 0.3 allows it, so his clock-in links
        r = self.roll([self.p.id, self.v.id])
        self.assertEqual(r["failed"], [])
        self.assertEqual(sorted((d["employee_id"], d.get("name"), d["status"]) for d in r["done"]),
                         sorted([(self.p.id, self.p.name, "recorded"), (self.v.id, None, "recorded_unassigned")]))
        own = self.events(self.p)[0]
        self.assertEqual((own.unassigned_site, own.work_assignment_id, own.recorded_by), (False, self.placement.id, "TL Tom"))
        out = self.events(self.v)[0]
        self.assertEqual((out.unassigned_site, out.work_assignment_id, out.work_package_id, out.recorded_by,
                          out.clock_method, out.site_resolution_note),
                         (True, None, None, "TL Tom", "leader", C.REASON_OUTSIDE_TEAM))
        done_v = [d for d in r["done"] if d["employee_id"] == self.v.id][0]
        self.assertTrue(done_v["unassigned_site"])
        self.assertEqual([(g["emp_no"], g["reason"]) for g in self.queue()["rows"]], [("V1", C.REASON_OUTSIDE_TEAM)])
        # the clock-out by the team leader follows the clock-in's 待归属 state
        self.roll([self.p.id, self.v.id], typ="out", hh=15)
        self.assertEqual((self.events(self.v)[-1].clock_type, self.events(self.v)[-1].unassigned_site), ("out", True))

    def test_someone_placed_on_another_package_at_this_site_is_recorded_for_hr_to_check(self):
        other = self.package("DV-W1", "W1", "dienstvertrag")
        self.place(self.s, other)
        self.db.commit()
        r = self.roll([self.s.id])
        self.assertEqual(r["failed"], [])
        ev = self.events(self.s)[0]
        self.assertEqual((ev.unassigned_site, ev.work_package_id), (True, None))
        self.assertEqual([c["package_no"] for c in self.queue()["rows"][0]["placements"]], ["DV-W1"])

    def test_people_without_an_employment_fail_one_by_one(self):
        self.v.leave_date = self.today - timedelta(days=1)
        self.s.join_date = self.today + timedelta(days=3)
        self.db.commit()
        r = self.roll([self.p.id, self.v.id, self.s.id])
        self.assertEqual([d["employee_id"] for d in r["done"]], [self.p.id])
        self.assertEqual(sorted(f["employee_id"] for f in r["failed"]), sorted([self.v.id, self.s.id]))
        self.assertTrue(all("没有用工关系" in f["error"] for f in r["failed"]))
        self.assertEqual([e.employee_id for e in self.events()], [self.p.id])


# ── B2-P7: one alert per person, day and warehouse ────────────────────────────────────────────────────────────────────
class AlertPerWarehouseTests(Helpers):
    def test_the_second_site_the_same_day_alerts_its_lead_too(self):
        """Probe C4. HEAD: one alert (HR + W1 lead), two queue rows — the W2 lead was never told."""
        self.kiosk(self.at(6), badge=BADGE2, wh="W1")
        self.kiosk(self.at(10), badge=BADGE2, wh="W1")
        self.kiosk(self.at(12), badge=BADGE2, wh="W2")
        hr = self.hr_alerts(C.UNASSIGNED_ALERT)
        self.assertEqual(len(hr), 2)
        self.assertTrue(hr[0].subject.endswith("W1") and hr[1].subject.endswith("W2"), [m.subject for m in hr])
        leads = self.db.scalars(select(SystemMessage.recipient).where(SystemMessage.subject.like(C.UNASSIGNED_ALERT + "%"),
                                                                      SystemMessage.recipient.is_not(None))).all()
        self.assertEqual(sorted(leads), ["wm1", "wm2"])
        self.assertEqual(sorted(g["warehouse_code"] for g in self.queue()["rows"]), ["W1", "W2"])
        self.kiosk(self.at(16), badge=BADGE2, wh="W2")          # still one per warehouse and day
        self.assertEqual(len(self.hr_alerts(C.UNASSIGNED_ALERT)), 2)


# ── B2-P11: no override; the hourly job re-checks from the effective date ─────────────────────────────────────────────
class SwitchRecheckTests(Helpers):
    def clear_the_list(self):
        self.place(self.y, self.aueg)
        w9 = self.package("W9-1", "W9", "dienstvertrag")
        for emp in (self.v, self.p, self.s):
            self.place(emp, w9)
        self.db.commit()
        self.assertTrue(S.access_report(self.db)["empty"])

    def test_a_reason_does_not_switch_it_on(self):
        """HEAD: a reason of 10+ characters switched it on with blocking rows."""
        with self.assertRaises(HTTPException) as ctx:
            C.set_site_access(C.SiteAccessIn(enabled=True, placements_added=True, lawyer_cases_handed_over=True,
                                             override_reason="律师已确认，剩下的人这周补驻场"), user=self.admin, db=self.db)
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertFalse(S.switch_state(self.db)["enabled"])

    def test_new_blocking_rows_after_the_switch_alert_hr_from_the_effective_date(self):
        """Probe C6: switch on for a later date with an empty list, then a home-only hire. HEAD: no check after the switch."""
        self.clear_the_list()
        eff = self.today + timedelta(days=3)
        state = C.set_site_access(C.SiteAccessIn(enabled=True, placements_added=True, lawyer_cases_handed_over=True,
                                                 effective_from=eff), user=self.admin, db=self.db)
        self.assertTrue(state["enabled"])
        nina = Employee(emp_no="N1", name="New Nina", status="active", source_type="own", primary_warehouse="W2",
                        join_date=self.today)
        self.db.add(nina)
        self.db.commit()
        at = lambda day: datetime(day.year, day.month, day.day, 9, 0, tzinfo=TZ)   # noqa: E731
        # before the effective date the old rule applies: nothing to report yet
        C.escalate_missing_clock_out_tasks(self.db, now=at(self.today))
        self.assertEqual(self.hr_alerts(S.SWITCH_ALERT), [])
        # on the effective date the hourly job re-runs the list
        C.escalate_missing_clock_out_tasks(self.db, now=at(eff))
        alerts = self.hr_alerts(S.SWITCH_ALERT)
        self.assertEqual(len(alerts), 1)
        self.assertIn("New Nina（N1）在 W2", alerts[0].body)
        self.assertEqual((alerts[0].msg_type, alerts[0].priority), ("alert", "urgent"))
        # the next hours: nothing new, no second alert
        C.escalate_missing_clock_out_tasks(self.db, now=at(eff))
        self.assertEqual(S.alert_new_blocking_rows(self.db, eff + timedelta(days=1)), 0)
        self.assertEqual(len(self.hr_alerts(S.SWITCH_ALERT)), 1)
        # placed → the row disappears; it comes back (placement ended) → reported again
        wa = self.place(nina, self.werk, start=eff)
        self.db.commit()
        self.assertEqual(S.alert_new_blocking_rows(self.db, eff + timedelta(days=1)), 0)
        wa.status = "cancelled"
        self.db.commit()
        self.assertEqual(S.alert_new_blocking_rows(self.db, eff + timedelta(days=2)), 1)
        self.assertEqual(len(self.hr_alerts(S.SWITCH_ALERT)), 2)

    def test_switch_off_sends_nothing(self):
        self.assertEqual(S.alert_new_blocking_rows(self.db, self.today), 0)
        C.escalate_missing_clock_out_tasks(self.db)
        self.assertEqual(self.hr_alerts(S.SWITCH_ALERT), [])


# ── B2-P1 (clock half): no assignment to a placement the 0.3 rules forbid that day ────────────────────────────────────
class AssignForbiddenPlacementTests(Helpers):
    def setUp(self):
        super().setUp()
        self.kiosk(self.at(6), badge=BADGE2, wh="W1")      # V at W1 without a placement → 待归属
        self.kiosk(self.at(14), badge=BADGE2, wh="W1")
        draft_from_clock(self.db, self.today, self.today)
        # a placement saved around 0.3 (as 'completed', or before 0.3): V on the AÜG package AU-1, covering today
        self.legacy = WorkAssignment(employee_id=self.v.id, work_package_id=self.aueg.id, warehouse_code="W1",
                                     effective_from=self.today - timedelta(days=10), effective_until=self.today,
                                     status="completed")
        self.db.add(self.legacy)
        self.db.commit()

    def assign(self):
        row = self.queue()["rows"][0]
        return row, C.assign_unassigned(row["event_id"], C.UnassignedAssignIn(work_assignment_id=self.legacy.id),
                                        self.hr, self.db)

    def test_a_contract_without_a_company_is_refused_with_the_reasons(self):
        """Probe C9. HEAD: assigned, the shift and its draft timesheet went onto the AÜG package (billable)."""
        row = self.queue()["rows"][0]
        cand = row["placements"][0]
        self.assertEqual(cand["work_assignment_id"], self.legacy.id)
        self.assertTrue(cand["blocked"])
        with self.assertRaises(HTTPException) as ctx:
            self.assign()
        self.assertEqual(ctx.exception.status_code, 422)
        self.assertEqual(ctx.exception.detail["code"], "may_work")
        self.assertIn("aueg_contract_company_missing", [b["code"] for b in ctx.exception.detail["blockers"]])
        self.assertEqual({(e.site_resolution, e.work_package_id) for e in self.events(self.v)}, {(None, None)})
        self.assertIsNone(self.db.scalar(select(Timesheet.work_package_id).where(Timesheet.employee_id == self.v.id)))

    def test_a_person_of_another_company_on_the_rental_579_package_is_refused(self):
        from backend.models.group import LegalEntity
        yb = LegalEntity(code="YB", name="Yuan Bo GmbH", roles='["werkvertrag"]')
        self.db.add(yb)
        self.db.flush()
        self.legal_aueg(self.v, employer=yb)
        with self.assertRaises(HTTPException) as ctx:
            self.assign()
        self.assertIn("aueg_employer", [b["code"] for b in ctx.exception.detail["blockers"]])
        # employed by Rental 579 → the same placement is a valid target
        self.v.entity_id = self.db.scalar(select(LegalEntity.id).where(LegalEntity.code == "R579"))
        self.db.commit()
        _, out = self.assign()
        self.assertEqual(out["work_package_id"], self.aueg.id)
        self.assertEqual(len(out["timesheets_linked"]), 1)


if __name__ == "__main__":
    unittest.main()
