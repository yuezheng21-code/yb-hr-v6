"""实施总计划 0.6 steps 1, 3, 4, 5 (K1, K3; B§3.5, H34; A:A9 minimal cut, A§2.7) and recheck R-P7.

Step 1 — 待归属: a person with an employment that day who clocks at any enabled warehouse is recorded (tablet, roll call,
site QR, GPS), never refused; a clock-in at a warehouse that is not on the person's sites is marked unassigned_site, HR and
the site leads get one red alert per person and day, and the shift goes into the 待归属 queue where HR assigns it to a
placement or rejects it with a reason. Pay follows the normal timesheet approval.
Step 3 — services/sites.sites_on(person, day), used by clocking, the qualification snapshot, the roster, single sign-on and
jobs without a package; with the switch off exactly the old rule.
Step 4 — read-only report of people who enter a site only via home / secondary warehouse, flagged per AÜG site.
Step 5 — the guarded switch 「只凭驻场进场」 (default off): on only with confirmations and an empty report (or an audited
override); then the home warehouse grants nothing, a secondary warehouse nothing at an AÜG site. Earlier dates keep
the old rule."""
import json
import unittest
from datetime import date, datetime, time, timedelta, timezone
from unittest import mock
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.audit_log import AuditLog
from backend.models.clock import ClockEvent, ClockQrCode
from backend.models.domain import (CustomerContract, CustomerWarehouseLink, StaffScopeAssignment, WorkAssignment,
                                   WorkPackage)
from backend.models.employee import Employee
from backend.models.finance import Customer
from backend.models.message import SystemMessage
from backend.models.personnel import EmployeeContract
from backend.models.system_setting import SystemSetting
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.models.wms_link import WmsInstance
from backend.routers import clock as C
from backend.schemas.clock import ClockPunchIn
from backend.services import settings_store
from backend.services import sites as S
from backend.services.access import business_date
from backend.services.qualification import snapshot_for_warehouse

TZ = ZoneInfo("Europe/Berlin")
BADGE = "QWERT-ZUPAS"
BADGE2 = "ASDFG-HJKLY"


def fixed_now(when: datetime):
    """clock.py's datetime with now() pinned to ``when`` (the endpoints read the clock themselves)."""
    class Fixed(datetime):
        @classmethod
        def now(cls, tz=None):
            return when.astimezone(tz) if tz else when.replace(tzinfo=None)
    return mock.patch.object(C, "datetime", Fixed)


class SiteBase(unittest.TestCase):
    """W1 = the warehouse of an AÜG client (an AÜG package runs there), W2 = a Werkvertrag site, W9 = another site,
    W0 = a closed warehouse. Yuan Bo's employee Y has W1 as home warehouse and no placement; P is placed at W1; S has W2
    as secondary warehouse only; V is placed nowhere, home W9."""

    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        db = self.db = sessionmaker(bind=self.engine)()
        self.today = business_date()
        self.start = self.today - timedelta(days=60)
        db.add_all([Warehouse(code="W1", name="Kunde A Lager", latitude=50.0, longitude=8.0, clock_radius_m=500, status="active"),
                    Warehouse(code="W2", name="Werk Lager", latitude=50.5, longitude=8.5, clock_radius_m=500, status="active"),
                    Warehouse(code="W9", name="Lager 9", latitude=51.0, longitude=9.0, clock_radius_m=500, status="active"),
                    Warehouse(code="W0", name="Geschlossen", status="inactive")])
        self.admin = User(username="adm", password_hash="x", display_name="Admin", role="admin", is_active=True)
        self.hr = User(username="hr1", password_hash="x", display_name="HR Hanna", role="hr", is_active=True)
        self.wm1 = User(username="wm1", password_hash="x", display_name="Lead W1", role="warehouse_manager", is_active=True)
        self.wm2 = User(username="wm2", password_hash="x", display_name="Lead W2", role="warehouse_manager", is_active=True)
        self.wk_y = User(username="wy", password_hash="x", display_name="Yu", role="worker", is_active=True)
        self.wk_v = User(username="wv", password_hash="x", display_name="Vera", role="worker", is_active=True)
        self.wk_p = User(username="wp", password_hash="x", display_name="Paul", role="worker", is_active=True)
        db.add_all([self.admin, self.hr, self.wm1, self.wm2, self.wk_y, self.wk_v, self.wk_p])
        db.flush()
        self.y = Employee(emp_no="Y1", name="Yuan Worker", status="active", source_type="own", primary_warehouse="W1",
                          user_id=self.wk_y.id, badge_code=BADGE, join_date=self.start)
        self.p = Employee(emp_no="P1", name="Placed Person", status="active", source_type="own", primary_warehouse="W9",
                          user_id=self.wk_p.id, join_date=self.start)
        self.s = Employee(emp_no="S1", name="Second Site", status="active", source_type="own", primary_warehouse="W9",
                          secondary_warehouses='["W2"]', join_date=self.start)
        self.v = Employee(emp_no="V1", name="Visiting Vera", status="active", source_type="own", primary_warehouse="W9",
                          user_id=self.wk_v.id, badge_code=BADGE2, join_date=self.start)
        db.add_all([self.y, self.p, self.s, self.v])
        db.flush()
        self.aueg = self.package("AU-1", "W1", "aueg")
        self.werk = self.package("WV-1", "W2", "werkvertrag")
        self.placement = self.place(self.p, self.aueg)
        db.add_all([StaffScopeAssignment(user_id=self.wm1.id, staff_role="warehouse_manager", scope_type="warehouse",
                                         warehouse_code="W1", effective_from=self.start, status="active"),
                    StaffScopeAssignment(user_id=self.wm2.id, staff_role="warehouse_manager", scope_type="warehouse",
                                         warehouse_code="W2", effective_from=self.start, status="active")])
        db.add(ClockQrCode(warehouse_code="W1", label="入口", token="static-token-w1", created_by="t", active=True))
        db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    # ── helpers ──
    def package(self, no, wh, model):
        customer = Customer(name=f"Kunde {no}")
        self.db.add(customer)
        self.db.flush()
        self.db.add(CustomerWarehouseLink(customer_id=customer.id, warehouse_code=wh))   # FK of the package (PostgreSQL)
        self.db.flush()
        contract = CustomerContract(contract_no=f"C-{no}", customer_id=customer.id, title=no, delivery_model=model,
                                    effective_from=self.start)
        self.db.add(contract)
        self.db.flush()
        pkg = WorkPackage(package_no=no, customer_contract_id=contract.id, customer_id=customer.id, warehouse_code=wh,
                          name=f"Paket {no}", delivery_model=model, effective_from=self.start, status="active")
        self.db.add(pkg)
        self.db.flush()
        return pkg

    def place(self, emp, pkg, start=None, until=None, status="active"):
        row = WorkAssignment(employee_id=emp.id, work_package_id=pkg.id, warehouse_code=pkg.warehouse_code,
                             effective_from=start or self.start, effective_until=until, status=status)
        self.db.add(row)
        self.db.flush()
        return row

    def real_hours(self, day, t_in, t_out, break_minutes=0, next_day=1):
        """The hours that really pass from ``t_in`` on ``day`` to ``t_out`` ``next_day`` days later in Berlin: the same eight
        hours on a night between 22:00 and 06:00 — except the nights of the clock change, which have seven (March) or nine
        (October), and the tests run on whatever day it is today."""
        from backend.services.shifts import to_utc
        clock = lambda t: time(int(t[:2]), int(t[3:5]))
        start = to_utc(datetime.combine(day, clock(t_in)))
        end = to_utc(datetime.combine(day + timedelta(days=next_day), clock(t_out)))
        return round(((end - start).total_seconds() / 60 - break_minutes) / 60, 2)

    def real_later(self, moment, **delta):
        """``moment`` (aware, Berlin) plus a span of REAL time: ``moment + timedelta`` on an aware datetime adds wall-clock time,
        which is an hour more or less across a clock change."""
        return (moment.astimezone(timezone.utc) + timedelta(**delta)).astimezone(moment.tzinfo)

    def at(self, hh, mm=0, day=None):
        return datetime.combine(day or self.today, time(hh, mm), tzinfo=TZ)

    def kiosk(self, when, badge=BADGE, wh="W1", user=None, choice=None):
        return C.kiosk_punch(self.db, user or self.admin, C.KioskBadgeIn(warehouse_code=wh, badge=badge, choice=choice), when)

    def switch_on(self, effective_from=None):
        """The switch on, stored as set_placement_only stores it. B2-P11: there is no override any more (the switch opens
        only with an empty list), so the tests that look at the behaviour with the switch on while the fixture's list still
        has rows write the stored state directly."""
        eff = effective_from or self.today
        value = json.dumps({"enabled": True, "effective_from": eff.isoformat(), "confirmed_by": "Admin",
                            "confirmations": {k: True for k in S.SWITCH_CONFIRMATIONS}, "override": None})
        row = self.db.get(SystemSetting, S.PLACEMENT_ONLY_KEY)
        if row is None:
            self.db.add(SystemSetting(key=S.PLACEMENT_ONLY_KEY, value=value, updated_by="Admin"))
        else:
            row.value = value
        self.db.commit()
        return S.switch_view(self.db)

    def legal_aueg(self, *people):
        """AU-1 as 0.3 allows it: the client contract signed by Rental 579 (an AÜG permit), ``people`` employed by it."""
        from backend.models.group import LegalEntity
        r579 = LegalEntity(code="R579", name="Rental 579 GmbH", short_name="Rental 579", roles='["aueg"]',
                           aueg_permit_no="AÜG-1", aueg_permit_unlimited=True)
        self.db.add(r579)
        self.db.flush()
        self.db.get(CustomerContract, self.aueg.customer_contract_id).entity_id = r579.id
        for emp in people:
            emp.entity_id = r579.id
        self.db.commit()
        return r579

    def alerts(self, prefix=C.UNASSIGNED_ALERT):
        return self.db.scalars(select(SystemMessage).where(SystemMessage.subject.like(prefix + "%"))).all()

    def events(self, emp=None):
        stmt = select(ClockEvent).order_by(ClockEvent.id)
        if emp is not None:
            stmt = stmt.where(ClockEvent.employee_id == emp.id)
        return self.db.scalars(stmt).all()

    def queue(self, user=None, status="open"):
        return C.list_unassigned(status=status, warehouse_code=None, date_from=None, date_to=None, limit=300,
                                 user=user or self.hr, db=self.db)


# ── step 1: 待归属 ─────────────────────────────────────────────────────────────────────────────────────────────────────
class UnassignedClockTests(SiteBase):
    def test_tablet_scan_at_a_site_that_is_not_theirs_is_recorded_with_alert_and_queue(self):
        """V (home W9, no placement at W1) badges at the W1 tablet. HEAD: 403 「没有被分配到 W1」."""
        r = self.kiosk(self.at(7), badge=BADGE2)
        self.assertEqual((r["clock_type"], r["unassigned_site"]), ("in", True))
        self.assertIn("待归属", r["site_note"])
        ev = self.events(self.v)[0]
        self.assertEqual((ev.unassigned_site, ev.site_resolution, ev.work_assignment_id, ev.clock_method),
                         (True, None, None, "kiosk"))
        alerts = self.alerts()
        self.assertEqual({(m.recipient_role, m.recipient) for m in alerts}, {("hr", None), (None, "wm1")})
        self.assertTrue(all((m.msg_type, m.priority) == ("alert", "urgent") for m in alerts))
        self.assertIn("V1", alerts[0].subject)
        rows = self.queue()["rows"]
        self.assertEqual([(g["emp_no"], g["warehouse_code"], g["status"]) for g in rows], [("V1", "W1", "open")])

    def test_qr_gps_and_roll_call_record_too(self):
        """The other three entries (HEAD: 403 / failed 「未分配到 W1」)."""
        with fixed_now(self.at(7)):
            r = C.qr_punch(C.QrPunchIn(token="static-token-w1"), user=self.wk_v, db=self.db)
        self.assertEqual((r["clock_type"], r["unassigned_site"]), ("in", True))
        with fixed_now(self.at(15)):
            r = C.clock_punch(ClockPunchIn(clock_type="out", latitude=50.0, longitude=8.0, accuracy_m=10), user=self.wk_v,
                              db=self.db)
        self.assertEqual((r["clock_type"], r["warehouse_code"], r["unassigned_site"]), ("out", "W1", True))
        # GPS clock-in near W1 without naming a warehouse, by a person whose own sites are elsewhere
        with fixed_now(self.at(7, day=self.today + timedelta(days=1))):
            r = C.clock_punch(ClockPunchIn(clock_type="in", latitude=50.0001, longitude=8.0001, accuracy_m=10),
                              user=self.wk_v, db=self.db)
        self.assertEqual((r["warehouse_code"], r["unassigned_site"]), ("W1", True))
        # roll call by the site manager of W1
        body = C.RollCallIn(warehouse_code="W1", employee_ids=[self.s.id], clock_type="in")
        with fixed_now(self.at(8)):
            r = C.roll_call(body, user=self.wm1, db=self.db)
        self.assertEqual(r["failed"], [])
        self.assertTrue(r["done"][0]["unassigned_site"])
        self.assertTrue(self.events(self.s)[0].unassigned_site)

    def test_gps_far_from_every_warehouse_is_still_refused(self):
        with fixed_now(self.at(7)), self.assertRaises(HTTPException) as ctx:
            C.clock_punch(ClockPunchIn(clock_type="in", latitude=48.0, longitude=11.0, accuracy_m=10), user=self.wk_v, db=self.db)
        self.assertEqual(ctx.exception.status_code, 403)
        self.assertEqual(self.events(), [])

    def test_without_employment_that_day_it_is_still_refused(self):
        self.v.leave_date = self.today - timedelta(days=1)
        self.db.commit()
        with self.assertRaises(HTTPException) as ctx:
            self.kiosk(self.at(7), badge=BADGE2)
        self.assertEqual(ctx.exception.status_code, 403)
        self.v.leave_date, self.v.join_date = None, self.today + timedelta(days=5)   # not started yet
        self.db.commit()
        with fixed_now(self.at(7)), self.assertRaises(HTTPException):
            C.qr_punch(C.QrPunchIn(token="static-token-w1"), user=self.wk_v, db=self.db)
        self.assertEqual(self.events(), [])

    def test_people_on_their_sites_are_unchanged(self):
        self.legal_aueg(self.p)   # F-P2: P's AÜG placement as 0.3 allows it (else the punch waits as 待归属, REASON_BLOCKED)
        r = self.kiosk(self.at(7), badge=BADGE)                      # Y: home W1, switch off
        self.assertFalse(r["unassigned_site"])
        with fixed_now(self.at(7)):
            r = C.qr_punch(C.QrPunchIn(token="static-token-w1"), user=self.wk_p, db=self.db)   # P: placed at W1
        self.assertFalse(r["unassigned_site"])
        self.assertEqual(self.events(self.p)[0].work_assignment_id, self.placement.id)
        self.assertEqual(self.alerts(), [])
        self.assertEqual(self.queue()["rows"], [])

    def test_one_alert_per_person_and_day(self):
        self.kiosk(self.at(6), badge=BADGE2)
        self.kiosk(self.at(10), badge=BADGE2)
        self.kiosk(self.at(10, 30), badge=BADGE2)
        self.assertEqual(len([m for m in self.alerts() if m.recipient_role == "hr"]), 1)
        self.kiosk(self.at(14), badge=BADGE2)
        self.kiosk(self.at(6, day=self.today + timedelta(days=1)), badge=BADGE2)
        self.assertEqual(len([m for m in self.alerts() if m.recipient_role == "hr"]), 2)

    def test_clock_out_takes_the_state_of_its_clock_in_and_pay_is_drafted(self):
        """The shift is drafted into a timesheet like any other (pay follows the normal approval, A§2.7 (6))."""
        from backend.services.clock_drafts import draft_from_clock
        self.kiosk(self.at(6), badge=BADGE2)
        r = self.kiosk(self.at(14, 30), badge=BADGE2)
        self.assertEqual((r["clock_type"], r["unassigned_site"]), ("out", True))
        self.assertEqual(draft_from_clock(self.db, self.today, self.today)["created"], 1)
        ts = self.db.scalar(select(Timesheet).where(Timesheet.employee_id == self.v.id))
        self.assertEqual((ts.warehouse_code, ts.approval_status, ts.hours, ts.work_package_id), ("W1", "draft", 8.5, None))  # 1.7: no automatic § 4 ArbZG top-up — nothing declared, the clocked break (none) counts, hours not cut

    def test_hr_assigns_the_shift_to_a_placement(self):
        from backend.services.clock_drafts import draft_from_clock
        self.kiosk(self.at(6), badge=BADGE2)
        self.kiosk(self.at(14, 30), badge=BADGE2)
        draft_from_clock(self.db, self.today, self.today)
        group = self.queue()["rows"][0]
        self.assertEqual(group["placements"], [])            # no placement yet: HR adds one first (驻场编制)
        with self.assertRaises(HTTPException) as ctx:
            C.assign_unassigned(group["event_id"], C.UnassignedAssignIn(work_assignment_id=self.placement.id), self.hr, self.db)
        self.assertEqual(ctx.exception.status_code, 422)      # P's placement, not V's
        self.legal_aueg(self.v)                               # 0.3: Rental 579 signs AU-1 and employs V (B2-P1 check)
        wa = self.place(self.v, self.aueg, start=self.today, until=self.today + timedelta(days=30), status="planned")
        self.db.commit()
        group = self.queue()["rows"][0]
        self.assertEqual([c["work_assignment_id"] for c in group["placements"]], [wa.id])
        with self.assertRaises(HTTPException) as ctx:
            C.assign_unassigned(group["event_id"], C.UnassignedAssignIn(work_assignment_id=wa.id), self.wm1, self.db)
        self.assertEqual(ctx.exception.status_code, 403)       # HR / admin only
        r = C.assign_unassigned(group["event_id"], C.UnassignedAssignIn(work_assignment_id=wa.id, note="临时调来"), self.hr, self.db)
        self.assertEqual((r["status"], len(r["events"]), r["timesheets_linked"]), ("assigned", 2, [r["timesheets_linked"][0]]))
        for ev in self.events(self.v):
            self.assertEqual((ev.site_resolution, ev.work_assignment_id, ev.work_package_id, ev.site_resolved_by),
                             ("assigned", wa.id, self.aueg.id, "HR Hanna"))
        ts = self.db.scalar(select(Timesheet).where(Timesheet.employee_id == self.v.id))
        self.assertEqual((ts.work_package_id, ts.work_assignment_id), (self.aueg.id, wa.id))
        self.assertEqual(self.queue()["rows"], [])
        self.assertEqual([g["package_no"] for g in self.queue(status="assigned")["rows"]], ["AU-1"])
        with self.assertRaises(HTTPException) as ctx:       # once
            C.assign_unassigned(group["event_id"], C.UnassignedAssignIn(work_assignment_id=wa.id), self.hr, self.db)
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertTrue(self.db.scalar(select(AuditLog.id).where(AuditLog.action == "clock_unassigned_assign")))

    def test_assigned_clock_in_gives_the_later_clock_out_the_placement(self):
        self.kiosk(self.at(6), badge=BADGE2)
        self.legal_aueg(self.v)
        wa = self.place(self.v, self.aueg, start=self.today)
        self.db.commit()
        C.assign_unassigned(self.events(self.v)[0].id, C.UnassignedAssignIn(work_assignment_id=wa.id), self.admin, self.db)
        self.kiosk(self.at(14), badge=BADGE2)
        out = self.events(self.v)[-1]
        self.assertEqual((out.clock_type, out.unassigned_site, out.site_resolution, out.work_assignment_id),
                         ("out", True, "assigned", wa.id))

    def test_hr_rejects_with_a_reason_nothing_is_deleted(self):
        from backend.services.clock_drafts import draft_from_clock
        self.kiosk(self.at(6), badge=BADGE2)
        self.kiosk(self.at(14, 30), badge=BADGE2)
        draft_from_clock(self.db, self.today, self.today)
        eid = self.queue()["rows"][0]["event_id"]
        with self.assertRaises(HTTPException) as ctx:
            C.reject_unassigned(eid, C.UnassignedRejectIn(reason=" x "), self.hr, self.db)
        self.assertEqual(ctx.exception.status_code, 422)
        r = C.reject_unassigned(eid, C.UnassignedRejectIn(reason="工牌借给了别人，人不在现场"), self.hr, self.db)
        self.assertEqual(r["status"], "rejected")
        self.assertIn("工资不因此扣减", r["note"])
        self.assertEqual([(e.site_resolution, e.site_resolution_note) for e in self.events(self.v)],
                         [("rejected", "工牌借给了别人，人不在现场")] * 2)
        ts = self.db.scalar(select(Timesheet).where(Timesheet.employee_id == self.v.id))
        self.assertEqual((ts.approval_status, ts.hours), ("draft", 8.5))           # the hours stay for the normal approval  # 1.7: no automatic § 4 ArbZG top-up — nothing declared, the clocked break (none) counts, hours not cut
        rows = self.queue(status="rejected")["rows"]
        self.assertEqual((rows[0]["status_label"], rows[0]["resolution_note"]), ("已驳回", "工牌借给了别人，人不在现场"))

    def test_queue_is_scoped_for_site_leads(self):
        self.kiosk(self.at(6), badge=BADGE2)
        self.assertEqual(len(self.queue(user=self.wm1)["rows"]), 1)
        self.assertFalse(self.queue(user=self.wm1)["can_decide"])
        self.assertNotIn("placements", self.queue(user=self.wm1)["rows"][0])
        self.assertEqual(self.queue(user=self.wm2)["rows"], [])
        with self.assertRaises(HTTPException):
            self.queue(user=self.wk_v)

    def test_team_leader_tablet_records_a_badge_of_someone_outside_the_team(self):
        """HEAD: 403 只能操作派驻到你负责工作包的人员 — the scan was lost."""
        lead = User(username="tl", password_hash="x", display_name="Lead", role="team_leader", is_active=True)
        self.db.add(lead)
        self.db.flush()
        self.db.add(StaffScopeAssignment(user_id=lead.id, staff_role="team_leader", scope_type="work_package",
                                         work_package_id=self.aueg.id, effective_from=self.start, status="active"))
        self.db.commit()
        r = self.kiosk(self.at(7), badge=BADGE2, user=lead)
        self.assertEqual((r["clock_type"], r["unassigned_site"]), ("in", True))

    def test_migration_adds_the_columns(self):
        from sqlalchemy import inspect
        cols = {c["name"] for c in inspect(self.engine).get_columns("clock_events")}
        self.assertLessEqual({"unassigned_site", "site_resolution", "site_resolution_note", "site_resolved_by",
                              "site_resolved_at"}, cols)


class BillingInterfaceTests(SiteBase):
    def test_open_and_rejected_shift_keys_for_billing(self):
        self.kiosk(self.at(6), badge=BADGE2)                       # V at W1: 待归属
        self.kiosk(self.at(6, day=self.today - timedelta(days=1)), badge=BADGE2)
        day_before = self.today - timedelta(days=1)
        self.assertEqual(S.open_unassigned_shifts(self.db, day_before, self.today),
                         {(self.v.id, day_before, "W1"), (self.v.id, self.today, "W1")})
        eid = [g for g in self.queue()["rows"] if g["work_date"] == day_before.isoformat()][0]["event_id"]
        C.reject_unassigned(eid, C.UnassignedRejectIn(reason="不是我们安排的"), self.hr, self.db)
        self.assertEqual(S.open_unassigned_shifts(self.db, day_before, self.today), {(self.v.id, self.today, "W1")})
        self.assertEqual(S.rejected_unassigned_shifts(self.db, day_before, self.today), {(self.v.id, day_before, "W1")})


# ── step 3: sites_on ───────────────────────────────────────────────────────────────────────────────────────────────────
class SitesOnTests(SiteBase):
    def old_rule(self, emp, day):
        """employee_site_codes as it was at HEAD: home + secondary + planned / active placements that day."""
        codes = {emp.primary_warehouse.upper()} if emp.primary_warehouse else set()
        codes |= set(json.loads(emp.secondary_warehouses or "[]"))
        return codes | {a.warehouse_code for a in self.db.scalars(select(WorkAssignment).where(
            WorkAssignment.employee_id == emp.id, WorkAssignment.status.in_(("planned", "active")),
            WorkAssignment.effective_from <= day)).all()
            if a.effective_until is None or a.effective_until >= day}

    def test_switch_off_is_exactly_the_old_rule(self):
        self.assertFalse(S.switch_state(self.db)["enabled"])
        for emp in (self.y, self.p, self.s, self.v):
            self.assertEqual(S.sites_on(self.db, emp, self.today), self.old_rule(emp, self.today))
            self.assertEqual(C.employee_site_codes(self.db, emp, self.today), S.sites_on(self.db, emp, self.today))
        self.assertEqual(S.sites_on(self.db, self.y, self.today), {"W1"})

    def test_switch_on_home_never_grants_secondary_only_at_sites_without_aueg(self):
        self.s.secondary_warehouses = '["W1", "W2"]'
        self.db.commit()
        self.switch_on()
        self.assertEqual(S.sites_on(self.db, self.y, self.today), set())           # home W1 does not grant
        self.assertEqual(S.sites_on(self.db, self.p, self.today), {"W1"})          # placement still does
        self.assertEqual(S.sites_on(self.db, self.s, self.today), {"W2"})          # W1 has an AÜG package, W2 not
        # dates before the switch keep the old rule
        before = self.today - timedelta(days=1)
        self.assertEqual(S.sites_on(self.db, self.y, before), {"W1"})
        self.assertEqual(S.sites_on(self.db, self.s, before), {"W1", "W2", "W9"})

    def test_acceptance_yuan_bo_home_at_aueg_client_without_placement(self):
        """Yuan Bo 员工，家仓 = 派遣甲方的仓，没有驻场 → 不在快照、不在名单，单点登录被拒；刷工牌 → ClockEvent 带 unassigned_site，
        一条红色提醒和一条待归属；有驻场的人一切照旧."""
        from backend.services import wms_downlink as dl
        from backend.services import wms_sso
        from backend.models.group import LegalEntity
        yb = LegalEntity(code="YB", name="Yuan Bo GmbH")
        self.db.add(yb)
        self.db.flush()
        self.y.entity_id = yb.id
        inst = WmsInstance(name="Kunde A", warehouse_code="W1", base_url="https://wms.example.com", tenant_slug="w1",
                           secret_cipher=wms_sso.encrypt_secret("s" * 32), active=True)
        self.db.add(inst)
        self.db.add(SystemSetting(key=dl.ROSTER_ENABLED_KEY, value="true", updated_by="adm"))
        self.db.commit()
        # before the switch: the home warehouse grants (as before)
        self.assertIn("Y1", snapshot_for_warehouse(self.db, "W1", self.today))
        self.assertEqual(wms_sso.access_for(self.db, self.wk_y, inst), ("worker", None))
        self.switch_on()
        snap = dl.build_snapshot(self.db, inst, self.today)
        self.assertNotIn("Y1", snap["qualifications"])
        self.assertNotIn("Y1", [r["emp_no"] for r in snap["roster"]])
        self.assertEqual(wms_sso.access_for(self.db, self.wk_y, inst), (None, None))
        # people with a placement: unchanged
        self.assertIn("P1", snap["qualifications"])
        self.assertIn("P1", [r["emp_no"] for r in snap["roster"]])
        self.assertEqual(wms_sso.access_for(self.db, self.wk_p, inst), ("worker", None))
        # the badge scan is recorded, marked, alerted and queued
        r = self.kiosk(self.at(7), badge=BADGE)
        self.assertEqual((r["clock_type"], r["unassigned_site"]), ("in", True))
        self.assertEqual(len([m for m in self.alerts() if m.recipient_role == "hr"]), 1)
        self.assertEqual([(g["emp_no"], g["status"]) for g in self.queue()["rows"]], [("Y1", "open")])
        self.legal_aueg(self.p)   # F-P2: P's AÜG placement as 0.3 allows it (Rental 579), so his punch links as before
        with fixed_now(self.at(7)):
            r = C.qr_punch(C.QrPunchIn(token="static-token-w1"), user=self.wk_p, db=self.db)
        self.assertFalse(r["unassigned_site"])

    def test_jobs_without_a_package_follow_sites_on(self):
        from backend.routers import work_jobs as wj
        self.assertIn("Y1", [p["emp_no"] for p in wj.site_people("W1", self.admin, self.db)])
        self.switch_on()
        self.assertNotIn("Y1", [p["emp_no"] for p in wj.site_people("W1", self.admin, self.db)])
        with self.assertRaises(HTTPException) as ctx:
            wj._employees_for(self.db, "W1", [self.y.id])
        self.assertEqual(ctx.exception.status_code, 400)
        # B2-M5 / B2-P9: P1 is placed on the AÜG package AU-1 — 0.14 keeps refusing him a job without a package (403)
        with self.assertRaises(HTTPException) as ctx:
            wj._employees_for(self.db, "W1", [self.p.id])
        self.assertEqual(ctx.exception.status_code, 403)
        # placed at W1 on a Werk package instead (the AÜG placement ended yesterday): the job without a package takes him
        self.placement.effective_until, self.placement.status = self.today - timedelta(days=1), "completed"
        self.place(self.p, self.package("WV-W1", "W1", "werkvertrag"), start=self.today)
        self.db.commit()
        self.assertEqual([e.emp_no for e in wj._employees_for(self.db, "W1", [self.p.id])], ["P1"])

    def test_match_sites_keeps_the_old_rule_and_the_contract_site_before_the_switch(self):
        """开关之前、调仓之前的一条记录重新匹配 → 仍然成功: Y moved from W2 to W1 two weeks ago (contract versions)."""
        moved = self.today - timedelta(days=14)
        old = EmployeeContract(contract_no="V-1", employee_id=self.y.id, contract_type="unbefristet", start_date=self.start,
                               end_date=moved - timedelta(days=1), warehouse_code="W2", status="ended")
        new = EmployeeContract(contract_no="V-2", employee_id=self.y.id, contract_type="unbefristet", start_date=moved, warehouse_code="W1",
                               status="active")
        self.db.add_all([old, new])
        self.db.commit()
        self.switch_on()
        record_day = moved - timedelta(days=3)
        self.assertIn("W2", S.match_sites(self.db, self.y, record_day))            # before the switch and the transfer
        self.assertNotIn("W2", S.sites_on(self.db, self.y, self.today))
        self.assertEqual(S.match_sites(self.db, self.y, self.today), set())        # from the switch on: sites_on

    def test_ingest_and_rematch_rules_are_not_changed_by_the_switch(self):
        """operations.py's ingest admission and re-match look at home / secondary warehouse only (not sites_on): the
        switch cannot make an older record unmatchable there. Moving them to match_sites by date is plan 2.6."""
        from backend.routers import operations as ops
        self.switch_on()
        self.assertIn("W1", ops._employee_warehouses(self.y))
        self.assertEqual(S.match_sites(self.db, self.y, self.today - timedelta(days=1)), {"W1"})


# ── steps 4 and 5: report and switch ──────────────────────────────────────────────────────────────────────────────────
class ReportAndSwitchTests(SiteBase):
    def test_report_lists_who_enters_only_via_home_or_secondary(self):
        self.s.secondary_warehouses = '["W1", "W2", "W0"]'
        # V once worked at W1 (AÜG site) without a placement → 交律师
        self.db.add(ClockEvent(employee_id=self.y.id, emp_name=self.y.name, work_date=self.today - timedelta(days=3),
                               clock_type="in", clock_time="06:00:00", warehouse_code="W1"))
        self.db.commit()
        rep = C.site_access_report(user=self.hr, db=self.db)
        rows = {(r["emp_no"], r["warehouse_code"]): r for r in rep["rows"]}
        self.assertNotIn(("P1", "W1"), rows)                      # placed there
        self.assertNotIn(("S1", "W0"), rows)                      # closed warehouse
        y = rows[("Y1", "W1")]
        self.assertEqual((y["via"], y["site_has_aueg"], y["aueg_packages"], y["blocks_switch"], y["lawyer"],
                          y["worked_without_placement_days"]), (["home"], True, ["AU-1"], True, True, 1))
        self.assertIn("交律师", y["action"])
        self.assertEqual((rows[("S1", "W1")]["via"], rows[("S1", "W1")]["blocks_switch"]), (["secondary"], True))
        self.assertEqual((rows[("S1", "W2")]["site_has_aueg"], rows[("S1", "W2")]["blocks_switch"]), (False, False))
        self.assertTrue(rows[("V1", "W9")]["blocks_switch"])     # home W9, no package there
        self.assertEqual(rep["blocking"], sum(1 for r in rep["rows"] if r["blocks_switch"]))
        self.assertFalse(rep["empty"])
        with self.assertRaises(HTTPException) as ctx:
            C.site_access_report(user=self.wm1, db=self.db)
        self.assertEqual(ctx.exception.status_code, 403)

    def test_switch_is_off_by_default_and_guarded(self):
        self.assertFalse(C.get_site_access(user=self.hr, db=self.db)["enabled"])
        on = C.SiteAccessIn(enabled=True, placements_added=True, lawyer_cases_handed_over=True)
        with self.assertRaises(HTTPException) as ctx:
            C.set_site_access(on, user=self.hr, db=self.db)
        self.assertEqual(ctx.exception.status_code, 403)
        with self.assertRaises(HTTPException) as ctx:
            C.set_site_access(C.SiteAccessIn(enabled=True), user=self.admin, db=self.db)
        self.assertEqual(ctx.exception.status_code, 422)          # confirmations missing
        with self.assertRaises(HTTPException) as ctx:
            C.set_site_access(on, user=self.admin, db=self.db)
        self.assertEqual(ctx.exception.status_code, 409)          # the report is not empty
        self.assertEqual(ctx.exception.detail["code"], "report_not_empty")
        past = C.SiteAccessIn(enabled=True, placements_added=True, lawyer_cases_handed_over=True,
                              effective_from=self.today - timedelta(days=1), override_reason="理由足够长足够长足够长")
        with self.assertRaises(HTTPException) as ctx:
            C.set_site_access(past, user=self.admin, db=self.db)
        self.assertEqual(ctx.exception.status_code, 422)          # never backdated
        self.assertFalse(S.switch_state(self.db)["enabled"])
        # the generic 系统设置 save cannot touch it
        self.assertEqual(settings_store.validate({S.PLACEMENT_ONLY_KEY: {"enabled": True}}), {})

    def test_switch_on_with_an_empty_report(self):
        # give everyone who enters by home / secondary a placement there; S's secondary W2 has no AÜG package (not blocking)
        self.place(self.y, self.aueg)
        w9 = self.package("W9-1", "W9", "dienstvertrag")
        for emp in (self.v, self.p, self.s):
            self.place(emp, w9)
        self.db.commit()
        rep = S.access_report(self.db)
        self.assertTrue(rep["empty"])
        state = C.set_site_access(C.SiteAccessIn(enabled=True, placements_added=True, lawyer_cases_handed_over=True),
                                  user=self.admin, db=self.db)
        self.assertEqual((state["enabled"], state["effective_from"], state["override"]), (True, self.today.isoformat(), None))
        self.assertTrue(all(state["confirmations"].values()))
        log = self.db.scalar(select(AuditLog).where(AuditLog.action == "site_access_placement_only"))
        self.assertIn("关 → 开", log.detail)
        off = C.set_site_access(C.SiteAccessIn(enabled=False), user=self.admin, db=self.db)
        self.assertFalse(off["enabled"])
        self.assertEqual(S.sites_on(self.db, self.s, self.today), {"W2", "W9"})

    def test_there_is_no_override(self):
        """B2-P11: a switch that changes who may work stays off until the list is cleared — a reason does not open it
        (HEAD: 10+ characters of reason switched it on with blocking rows)."""
        for reason in ("太短", "律师已确认，剩下的人这周补驻场"):
            with self.assertRaises(HTTPException) as ctx:
                C.set_site_access(C.SiteAccessIn(enabled=True, placements_added=True, lawyer_cases_handed_over=True,
                                                 override_reason=reason), user=self.admin, db=self.db)
            self.assertEqual((ctx.exception.status_code, ctx.exception.detail["code"]), (409, "report_not_empty"))
            self.assertIn("Y1@W1", ctx.exception.detail["rows"])
            self.assertIn("不能强行打开", ctx.exception.detail["message"])
        self.assertFalse(S.switch_state(self.db)["enabled"])
        self.assertIsNone(self.db.scalar(select(AuditLog.id).where(AuditLog.action.like("site_access%"))))

    def test_later_effective_date_keeps_today_on_the_old_rule(self):
        self.switch_on(effective_from=self.today + timedelta(days=7))
        self.assertEqual(S.sites_on(self.db, self.y, self.today), {"W1"})
        self.assertEqual(S.sites_on(self.db, self.y, self.today + timedelta(days=7)), set())


if __name__ == "__main__":
    unittest.main()


# ── the working-time journal after the column add (time_audit.verify_chain) ──────────────────────────────────────────────
class JournalAfterColumnAddTests(unittest.TestCase):
    """Adding clock_events.unassigned_site & co. must not make every older clock event look edited behind the system's
    back (verify_chain: 当前数据与最后一次留痕不一致). Before the fix every row journaled before the migration was flagged."""

    def test_rows_journaled_before_the_new_columns_still_verify_and_real_edits_are_caught(self):
        from sqlalchemy import update
        from backend.models.time_audit import TimeRecordAudit
        from backend.services import time_audit
        time_audit.register()
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        db = sessionmaker(bind=engine)()
        try:
            e = Employee(emp_no="E1", name="A", status="active")
            db.add(e)
            db.flush()
            ev = ClockEvent(employee_id=e.id, emp_name="A", work_date=date(2026, 1, 5), clock_type="in", clock_time="06:00:00")
            db.add(ev)
            db.commit()
            row = db.scalar(select(TimeRecordAudit).where(TimeRecordAudit.record_type == "clock_event"))
            snap = json.loads(row.snapshot)
            for k in ("unassigned_site", "site_resolution", "site_resolution_note", "site_resolved_by", "site_resolved_at"):
                snap.pop(k)
            body = {"record_type": row.record_type, "record_id": row.record_id, "action": row.action, "actor": row.actor,
                    "actor_role": row.actor_role, "recorded_at": row.recorded_at.replace(microsecond=0).isoformat(),
                    "changes": json.loads(row.changes) if row.changes else {}, "snapshot": snap}
            db.execute(update(TimeRecordAudit).where(TimeRecordAudit.id == row.id).values(
                snapshot=time_audit._canonical(snap), entry_hash=time_audit._entry_hash(row.prev_hash, body)))
            db.commit()
            self.assertEqual(time_audit.verify_chain(db)["issues"], [])
            # a value set behind the system's back is still caught
            db.execute(update(ClockEvent).where(ClockEvent.id == ev.id).values(unassigned_site=True))
            db.commit()
            self.assertEqual([i["problem"] for i in time_audit.verify_chain(db)["issues"]], ["record_differs"])
        finally:
            db.close()
            engine.dispose()
