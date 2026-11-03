"""Phase 0 batch 1, checker findings of the people lane (people-1 … people-10) and the hr-people builder's open items:
sick notes stay with HR on every download route (0.15), the rejection note of a sick leave is masked, the clock-out of a
night shift whose placement ended on its start day, 「今天上班」 on the phone GPS button and the team-leader roll call
(0.13), the 48-hour escalation of a 「漏打下班卡」 task, can_decide for the approval buttons, the AÜG floor of a GVP grade
only for that grade, the roster's 缺勤 for viewers outside HR, an expired operator alias in the ingest matcher, and the
WMS revoke of an approval-time termination after the commit, in the background."""
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest import mock
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.clock import ClockEvent, ClockQrCode
from backend.models.domain import WorkAssignment, WorkPackage
from backend.models.employee import Employee
from backend.models.group import LegalEntity
from backend.models.hr_management import MinimumWageRule
from backend.models.message import SystemMessage
from backend.models.operation import OperationLog, OperatorAlias
from backend.models.personnel import EmployeeContract, EmployeeDocument, FileBlob, LeaveRecord
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.models.wms_link import WmsInstance
from backend.routers import clock as C
from backend.routers import hr_management as H
from backend.routers import personnel as P
from backend.schemas.clock import ClockPunchIn
from backend.seed.init_data import MINIMUM_WAGE_SEED
from backend.services import terminations as T
from backend.services import wms_sso
from backend.services.labor_law import minimum_wage_floor

TZ = ZoneInfo("Europe/Berlin")


def account(name, role, permissions, warehouse=None):
    return SimpleNamespace(id=None, username=name, display_name=name, role=role, permissions=json.dumps(permissions),
                           bound_supplier_id=None, bound_warehouse=warehouse, bound_biz_line=None, bound_zone=None)


MGR_PERMS = ["employees.read", "personnel.read", "personnel.request", "personnel.approve", "changes.read", "hr.roster.read"]
HR_PERMS = MGR_PERMS + ["employees.write"]


def memory_db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine)()


def fixed_now(when: datetime):
    """clock.py's datetime with now() pinned to ``when`` (the endpoints read the clock themselves)."""
    class Fixed(datetime):
        @classmethod
        def now(cls, tz=None):
            return when.astimezone(tz) if tz else when.replace(tzinfo=None)
    return mock.patch.object(C, "datetime", Fixed)


# ── 0.15: sick notes and sick-leave notes outside HR (people-1, people-2, roster) ─────────────────────────────────────
class PersonnelBase(unittest.TestCase):
    def setUp(self):
        self.engine, self.db = memory_db()
        self.db.add(Warehouse(code="UNA", name="Unna", status="active"))
        self.emp = Employee(emp_no="E1", name="Max Muster", status="active", source_type="own", primary_warehouse="UNA",
                            hourly_rate=15.0)
        self.db.add(self.emp)
        self.db.flush()
        self.db.add(EmployeeContract(employee_id=self.emp.id, contract_no="C1", contract_type="unbefristet",
                                     start_date=date(2026, 1, 1), hourly_rate=15.0, status="active", vacation_days=26))
        self.db.commit()
        self.req = account("req", "mgr", MGR_PERMS, "UNA")
        self.mgr = account("mgr", "mgr", MGR_PERMS, "UNA")
        self.hr = account("hr", "hr", HR_PERMS)

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def sick_request(self, notes="Grippe"):
        a = P._request_approval(self.db, self.emp, "leave", {"leave_type": "krank", "start_date": "2026-12-07",
                                                             "end_date": "2026-12-09", "days": 3, "notes": notes}, self.req)
        self.db.commit()
        return a

    def attach(self, approval, category="leave"):
        blob = FileBlob(filename="AU.pdf", content_type="application/pdf", size=3, sha256="x" * 64, data=b"AU!")
        self.db.add(blob)
        self.db.flush()
        doc = EmployeeDocument(employee_id=self.emp.id, approval_id=approval.id, category=category, title="AU-Bescheinigung",
                               file_id=blob.id, source="upload", event_id=approval.request_event_id, uploaded_by="req")
        self.db.add(doc)
        self.db.commit()
        return doc


class SickLeaveOutsideHrTests(PersonnelBase):
    def test_people1_sick_note_not_served_by_the_generic_document_route(self):
        """Checker probe probe_sicknote_download.py: the approval route answered 404, the generic one served the AU."""
        doc = self.attach(self.sick_request())
        with self.assertRaises(HTTPException) as ctx:
            P.download_document(doc.id, user=self.mgr, db=self.db)
        self.assertEqual(ctx.exception.status_code, 404)
        self.assertEqual(P.download_document(doc.id, user=self.hr, db=self.db).body, b"AU!")   # HR still gets it

    def test_people1_sick_note_stays_hidden_after_approval_and_on_the_operations_channel(self):
        a = self.sick_request()
        doc = self.attach(a, category="certificate")   # filed as a 「certificate」: the operations channel's category
        P.decide_approval(a.id, P.ApprovalDecisionIn(status="approved", note="ok"), self.hr, self.db)
        self.assertTrue(P.is_sick_document(self.db, self.db.get(EmployeeDocument, doc.id)))
        with self.assertRaises(HTTPException) as ctx:
            P.download_document(doc.id, user=self.mgr, db=self.db)
        self.assertEqual(ctx.exception.status_code, 404)
        ops = account("ops", "mgr", MGR_PERMS + ["hr.feed.operations.read"], "UNA")
        self.assertEqual(H.department_employee_documents(self.emp.id, department="operations", user=ops, db=self.db), [])
        with self.assertRaises(HTTPException) as ctx:
            H.download_department_document(doc.id, department="operations", user=ops, db=self.db)
        self.assertEqual(ctx.exception.status_code, 404)
        # an ordinary certificate stays available on the channel
        blob = FileBlob(filename="Stapler.pdf", content_type="application/pdf", size=1, sha256="y" * 64, data=b"S")
        self.db.add(blob)
        self.db.flush()
        other = EmployeeDocument(employee_id=self.emp.id, category="certificate", title="Staplerschein", file_id=blob.id,
                                 source="upload")
        self.db.add(other)
        self.db.commit()
        listed = H.department_employee_documents(self.emp.id, department="operations", user=ops, db=self.db)
        self.assertEqual([d["id"] for d in listed], [other.id])

    def test_people2_rejected_sick_leave_note_masked_in_the_personnel_file(self):
        """Checker probe probe_approvals.py::test_rejected_sick_leave_note_in_employee_file."""
        a = self.sick_request()
        P.decide_approval(a.id, P.ApprovalDecisionIn(status="rejected", note="AU fehlt - Grippe laut Anruf"), self.hr, self.db)
        text = json.dumps(P.employee_file(self.emp.id, user=self.mgr, db=self.db), ensure_ascii=False, default=str)
        self.assertNotIn("Grippe", text)
        self.assertNotIn("AU fehlt", text)
        hr_text = json.dumps(P.employee_file(self.emp.id, user=self.hr, db=self.db), ensure_ascii=False, default=str)
        self.assertIn("AU fehlt", hr_text)   # HR keeps its note

    def test_roster_shows_absence_days_outside_hr(self):
        """R-P2 (replaces the batch-1 rule): /roster gives HR the sick days; managers / team leaders get no sick or
        absence figure at all (a 缺勤 count of sick days alone is the same health figure under another label)."""
        self.db.add(LeaveRecord(employee_id=self.emp.id, leave_type="krank", start_date=date(2026, 3, 2),
                                end_date=date(2026, 3, 4), days=3, status="approved"))
        self.db.add(LeaveRecord(employee_id=self.emp.id, leave_type="urlaub", start_date=date(2026, 5, 4),
                                end_date=date(2026, 5, 5), days=2, status="approved"))
        self.db.commit()
        hr_row = H.roster(status="active", year=2026, user=self.hr, db=self.db)[0]
        self.assertEqual(hr_row["sick_days"], 3)
        mgr_row = H.roster(status="active", year=2026, user=self.mgr, db=self.db)[0]
        self.assertNotIn("sick_days", mgr_row)
        self.assertNotIn("absence_days", mgr_row)
        self.assertNotIn("krank", json.dumps(mgr_row, default=str).lower())


# ── people-6: the approval buttons follow can_decide ──────────────────────────────────────────────────────────────────
class CanDecideTests(PersonnelBase):
    def test_people6_own_request_cannot_be_decided(self):
        """decide_approval refuses the requester; can_decide (which the UI now uses for 批准 / 驳回) says so too."""
        a = P._request_approval(self.db, self.emp, "leave", {"leave_type": "urlaub", "start_date": "2026-12-14",
                                                             "end_date": "2026-12-15", "days": 2}, self.hr)
        self.db.commit()
        mine = P.list_approvals(status=None, employee_id=None, user=self.hr, db=self.db)
        self.assertEqual([x["can_decide"] for x in mine if x["id"] == a.id], [False])
        with self.assertRaises(HTTPException):
            P.decide_approval(a.id, P.ApprovalDecisionIn(status="approved", note="ok"), self.hr, self.db)
        others = P.list_approvals(status=None, employee_id=None, user=self.mgr, db=self.db)
        self.assertEqual([x["can_decide"] for x in others if x["id"] == a.id], [True])   # another manager may
        sick = self.sick_request()
        listed = P.list_approvals(status=None, employee_id=None, user=self.mgr, db=self.db)
        self.assertEqual([x["can_decide"] for x in listed if x["id"] == sick.id], [False])   # sick leave → HR


# ── 0.13 on GPS / roll call (people-4), clock-out after the placement ended (people-3), escalation (people-5) ──────────
class ClockFixTests(unittest.TestCase):
    BADGE = "QWERT-ZUPAS"

    def setUp(self):
        self.engine, self.db = memory_db()
        self.db.add_all([Warehouse(code="W1", name="Lager 1", latitude=50.0, longitude=8.0, clock_radius_m=1000, status="active"),
                         Warehouse(code="W9", name="Lager 9", latitude=51.0, longitude=9.0, clock_radius_m=1000, status="active")])
        self.site = User(username="tablet", password_hash="x", display_name="Tablet", role="admin", is_active=True)
        self.worker = User(username="wk", password_hash="x", display_name="Wanda", role="worker", is_active=True)
        self.db.add_all([self.site, self.worker])
        self.db.flush()
        self.emp = Employee(emp_no="E1", name="Wanda Worker", status="active", source_type="own", primary_warehouse="W1",
                            badge_code=self.BADGE, user_id=self.worker.id)
        self.db.add(self.emp)
        self.db.add(ClockQrCode(warehouse_code="W1", label="入口", token="static-token-w1", created_by="t", active=True))
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def open_in(self, day: date, hhmm: str, warehouse="W1") -> ClockEvent:
        ev = ClockEvent(employee_id=self.emp.id, emp_name=self.emp.name, work_date=day, clock_type="in",
                        clock_time=f"{hhmm}:00", warehouse_code=warehouse, clock_method="kiosk")
        self.db.add(ev)
        self.db.commit()
        return ev

    def gps(self, when: datetime, kind: str, warehouse="W1", lat=50.0, lon=8.0):
        body = ClockPunchIn(clock_type=kind, latitude=lat, longitude=lon, accuracy_m=10, warehouse_code=warehouse)
        with fixed_now(when):
            return C.clock_punch(body, user=self.worker, db=self.db)

    def today(self, when: datetime):
        with fixed_now(when):
            return C.today_clocks(user=self.worker, db=self.db)

    def tasks(self, prefix="[更正任务] 漏打下班卡"):
        return self.db.scalars(select(SystemMessage).where(SystemMessage.subject.like(prefix + "%"))).all()

    # people-4 ─────────────────────────────────────────────────────────────────────────────────────────────────────────
    def test_people4_gps_clock_in_after_open_evening_shift_is_today_with_a_task(self):
        """Yesterday 18:00 in, no clock-out; 07:00 the worker presses 上班 → today's clock-in + correction task
        (before: 409 「请先进行下班打卡」, and the phone only offered 下班)."""
        stale = self.open_in(date(2026, 11, 2), "18:00")
        state = self.today(datetime(2026, 11, 3, 7, 0, tzinfo=TZ))
        self.assertTrue(state[0]["open_shift_choice"])
        self.assertEqual([c["label"] for c in state[0]["choices"]], ["昨天的班下班", "今天上班"])
        r = self.gps(datetime(2026, 11, 3, 7, 0, tzinfo=TZ), "in")
        self.assertEqual((r["clock_type"], r["work_date"]), ("in", "2026-11-03"))
        self.assertEqual(r["missing_clock_out"]["clock_event_id"], stale.id)
        self.assertEqual(len(self.tasks()), 1)
        self.assertEqual(self.gps(datetime(2026, 11, 3, 15, 0, tzinfo=TZ), "out")["clock_type"], "out")

    def test_people4_gps_clock_out_still_closes_yesterday_when_chosen(self):
        self.open_in(date(2026, 11, 2), "18:00")
        r = self.gps(datetime(2026, 11, 3, 7, 0, tzinfo=TZ), "out")
        self.assertEqual((r["clock_type"], r["work_date"]), ("out", "2026-11-02"))
        self.assertEqual(self.tasks(), [])

    def test_people4_night_shift_under_10_hours_still_needs_the_clock_out(self):
        self.open_in(date(2026, 11, 2), "22:00")
        self.assertNotIn("open_shift_choice", self.today(datetime(2026, 11, 3, 6, 0, tzinfo=TZ))[0])
        with self.assertRaises(HTTPException) as ctx:
            self.gps(datetime(2026, 11, 3, 6, 0, tzinfo=TZ), "in")
        self.assertEqual(ctx.exception.status_code, 409)

    def test_people4_gps_clock_in_after_more_than_16_hours_raises_the_task(self):
        """Before: accepted silently, the open clock-in was left without a correction task."""
        self.open_in(date(2026, 11, 2), "06:00")
        r = self.gps(datetime(2026, 11, 3, 7, 0, tzinfo=TZ), "in")
        self.assertEqual(r["clock_type"], "in")
        self.assertEqual(len(self.tasks()), 1)

    def test_people4_roll_call_clock_in_after_open_evening_shift(self):
        stale = self.open_in(date(2026, 11, 2), "18:00")
        body = C.RollCallIn(warehouse_code="W1", employee_ids=[self.emp.id], clock_type="in")
        with fixed_now(datetime(2026, 11, 3, 7, 0, tzinfo=TZ)):
            r = C.roll_call(body, user=self.site, db=self.db)
        self.assertEqual(r["failed"], [])
        self.assertEqual(r["done"][0]["missing_clock_out"]["clock_event_id"], stale.id)
        self.assertEqual(len(self.tasks()), 1)

    # people-3 ─────────────────────────────────────────────────────────────────────────────────────────────────────────
    def placed_until(self, last: date):
        """Home warehouse W9, placed at W1 until ``last`` (HR ended the placement on the shift's start day)."""
        self.emp.primary_warehouse = "W9"
        self.db.add(WorkPackage(package_no="P1", customer_contract_id=1, customer_id=1, warehouse_code="W1", name="P",
                                delivery_model="aueg", effective_from=date(2026, 1, 1), status="active"))
        self.db.flush()
        self.db.add(WorkAssignment(employee_id=self.emp.id, work_package_id=1, warehouse_code="W1",
                                   effective_from=date(2026, 6, 1), effective_until=last, status="active"))
        self.db.commit()

    def test_people3_tablet_clock_out_after_the_placement_ended_on_the_start_day(self):
        """Checker probe probe_termination.py::test_tablet_night_shift_when_placement_already_ends_on_last_day."""
        self.placed_until(date(2026, 11, 2))
        scan = lambda when: C.kiosk_punch(self.db, self.site, C.KioskBadgeIn(warehouse_code="W1", badge=self.BADGE), when)  # noqa: E731
        self.assertEqual(scan(datetime(2026, 11, 2, 22, 0, tzinfo=TZ))["clock_type"], "in")
        r = scan(datetime(2026, 11, 3, 6, 0, tzinfo=TZ))
        self.assertEqual(r["clock_type"], "out")
        last = self.db.scalars(select(ClockEvent).order_by(ClockEvent.id.desc())).first()
        self.assertEqual((last.clock_type, last.work_date), ("out", date(2026, 11, 2)))
        # a new clock-in at W1 the day after the placement ended: since 0.6 / K3 recorded as 待归属, never refused
        # (before: 403); it is not tied to the ended placement
        r = scan(datetime(2026, 11, 3, 14, 0, tzinfo=TZ))
        self.assertEqual((r["clock_type"], r["unassigned_site"]), ("in", True))
        last = self.db.scalars(select(ClockEvent).order_by(ClockEvent.id.desc())).first()
        self.assertEqual((last.unassigned_site, last.work_assignment_id, last.site_resolution), (True, None, None))

    def test_people3_qr_and_gps_clock_out_after_the_placement_ended(self):
        self.placed_until(date(2026, 11, 2))
        self.open_in(date(2026, 11, 2), "22:00")
        with fixed_now(datetime(2026, 11, 3, 6, 0, tzinfo=TZ)):
            r = C.qr_punch(C.QrPunchIn(token="static-token-w1"), user=self.worker, db=self.db)
        self.assertEqual(r["clock_type"], "out")
        self.open_in(date(2026, 11, 3), "22:00")   # the next night, placement extended by a day for it
        self.db.get(WorkAssignment, 1).effective_until = date(2026, 11, 3)
        self.db.commit()
        r = self.gps(datetime(2026, 11, 4, 6, 0, tzinfo=TZ), "out")
        self.assertEqual((r["clock_type"], r["work_date"]), ("out", "2026-11-03"))

    def test_people3_roll_call_clock_out_after_the_placement_ended(self):
        self.placed_until(date(2026, 11, 2))
        self.open_in(date(2026, 11, 2), "22:00")
        body = C.RollCallIn(warehouse_code="W1", employee_ids=[self.emp.id], clock_type="out")
        with fixed_now(datetime(2026, 11, 3, 6, 0, tzinfo=TZ)):
            r = C.roll_call(body, user=self.site, db=self.db)
        self.assertEqual((len(r["done"]), r["failed"]), (1, []))

    # people-5 ─────────────────────────────────────────────────────────────────────────────────────────────────────────
    def stale_task(self):
        stale = self.open_in(date(2026, 11, 2), "18:00")
        C.kiosk_punch(self.db, self.site, C.KioskBadgeIn(warehouse_code="W1", badge=self.BADGE, choice="start_today"),
                      datetime(2026, 11, 3, 7, 0, tzinfo=TZ))
        for m in self.tasks():
            m.created_at = datetime(2026, 11, 3, 6, 0)   # UTC
        self.db.commit()
        return stale

    def test_people5_unanswered_task_goes_to_hr_after_48_hours_once(self):
        stale = self.stale_task()
        self.assertEqual(C.escalate_missing_clock_out_tasks(self.db, now=datetime(2026, 11, 5, 6, 30, tzinfo=TZ)), 0)  # 47.5 h
        when = datetime(2026, 11, 5, 7, 30, tzinfo=TZ)   # 48.5 h
        self.assertEqual(C.escalate_missing_clock_out_tasks(self.db, now=when), 1)
        self.assertEqual(C.escalate_missing_clock_out_tasks(self.db, now=when + timedelta(hours=1)), 0)   # once
        up = self.tasks("[升级 HR] 漏打下班卡")
        self.assertEqual(len(up), 1)
        self.assertEqual((up[0].recipient_role, up[0].msg_type, up[0].priority), ("hr", "task", "urgent"))
        self.assertTrue(up[0].subject.endswith(f"#{stale.id}"))
        self.assertIn("不会发工资", up[0].body)

    def test_people5_corrected_shift_is_not_escalated(self):
        stale = self.stale_task()
        self.db.add(Timesheet(ts_no="TS1", employee_id=self.emp.id, emp_no="E1", emp_name=self.emp.name,
                              work_date=stale.work_date, warehouse_code="W1", start_time="18:00", end_time="23:00",
                              hours=5, approval_status="draft"))
        self.db.commit()
        self.assertEqual(C.escalate_missing_clock_out_tasks(self.db, now=datetime(2026, 11, 6, 8, 0, tzinfo=TZ)), 0)

    def test_people5_registered_in_the_hourly_job(self):
        import inspect
        self.assertIn("escalate_missing_clock_out_tasks", inspect.getsource(T._run_due_jobs))


# ── people-7: a GVP grade only for that grade; the wage-policy texts ──────────────────────────────────────────────────
class AuegGradeFloorTests(unittest.TestCase):
    def setUp(self):
        self.engine, self.db = memory_db()
        for rule in MINIMUM_WAGE_SEED:
            self.db.add(MinimumWageRule(**{k: v for k, v in rule.items() if k not in ("source_url", "verified_on", "notes")}))
        self.db.add_all([MinimumWageRule(scope="GVP_EG1", applies_to="aueg", hourly_rate=15.50, effective_from=date(2026, 9, 1)),
                         MinimumWageRule(scope="GVP_EG5", applies_to="aueg", hourly_rate=19.00, effective_from=date(2026, 9, 1))])
        self.rental = LegalEntity(code="RENTAL579", name="Rental 579 GmbH", roles='["aueg", "rental"]')
        self.db.add(self.rental)
        self.db.flush()
        self.people = {}
        for no, grade in (("R1", "EG1"), ("R5", "EG5"), ("RP", "P1")):
            e = Employee(emp_no=no, name=no, status="active", source_type="own", hourly_rate=14.0, grade=grade,
                         entity_id=self.rental.id)
            self.db.add(e)
            self.db.flush()
            self.db.add(EmployeeContract(employee_id=e.id, contract_no=f"C-{no}", contract_type="unbefristet",
                                         start_date=date(2026, 1, 1), hourly_rate=14.0, status="active",
                                         employer_entity_id=self.rental.id))
            self.people[grade] = e
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_people7_gvp_grade_floor_only_for_that_grade(self):
        day = date(2026, 11, 3)
        self.assertEqual(minimum_wage_floor(self.db, day, self.people["EG1"].id), 15.50)
        self.assertEqual(minimum_wage_floor(self.db, day, self.people["EG5"].id), 19.00)
        # R-P4 (replaces the batch-1 15.33): a grade without a GVP rule gets the entry grade (the lowest GVP rule)
        self.assertEqual(minimum_wage_floor(self.db, day, self.people["P1"].id), 15.50)
        self.assertEqual(minimum_wage_floor(self.db, day), 13.90)                         # everyone else: MiLoG

    def test_wage_policy_reminder_text_says_every_day_of_the_rental579_employment(self):
        from backend.services import wage_policy
        with mock.patch("backend.services.access.business_date", return_value=date(2027, 3, 20)):
            self.assertEqual(wage_policy.remind_due(self.db), 1)   # 2027-04-01: Lohnuntergrenze 15,33 → 15,87
        body = self.db.scalar(select(SystemMessage.body).where(SystemMessage.recipient_role == "hr"))
        self.assertIn("受雇期间每天适用", body)
        self.assertNotIn("AÜG 派工期间", body)
        self.assertNotIn("承揽 / 服务合同的员工只适用法定最低工资", body)


# ── people-9: an operator alias ends with the employment ──────────────────────────────────────────────────────────────
class ExpiredAliasTests(unittest.TestCase):
    def setUp(self):
        self.engine, self.db = memory_db()
        self.emp = Employee(emp_no="E1", name="Lea Leaver", status="inactive", source_type="own", leave_date=date(2026, 11, 2))
        self.db.add(self.emp)
        self.db.flush()
        self.db.add(OperatorAlias(system="wms", alias="lea", employee_id=self.emp.id, valid_until=date(2026, 11, 2)))
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_alias_ignored_after_valid_until(self):
        from backend.services.ops_ingest import Matcher
        m = Matcher(self.db, "wms")
        self.assertEqual(m.employee(None, "lea", date(2026, 11, 2)).id, self.emp.id)   # the last day still counts
        self.assertIsNone(m.employee(None, "lea", date(2026, 11, 3)))

    def test_ingested_event_after_the_last_day_stays_unmatched(self):
        from backend.services.ops_ingest import Matcher, apply_match
        log = OperationLog(op_no="OP1", work_date=date(2026, 11, 5), operator_ref="lea", op_label="pick", qty=10,
                           source_system="wms", status="pending")
        apply_match(log, Matcher(self.db, "wms"))
        self.assertIsNone(log.employee_id)
        self.assertIn("员工未识别", log.match_issue or "")


# ── people-10: the approval request does not wait for the WMS; they are told after the commit ────────────────────────
class ApprovalTerminationRevokeTests(unittest.TestCase):
    SLOW = 1.5

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="p0b1-people10-")
        self.engine = create_engine(f"sqlite:///{os.path.join(self.dir, 'hr.db')}", connect_args={"check_same_thread": False})
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine)
        self.db = self.Session()
        self.db.add(Warehouse(code="UNA", name="Unna", status="active"))
        self.user = User(username="leaver", password_hash="x", display_name="Lea", role="worker", is_active=True,
                         account_category="employee")
        self.db.add(self.user)
        self.db.flush()
        self.emp = Employee(emp_no="E1", name="Lea", status="active", source_type="own", primary_warehouse="UNA",
                            user_id=self.user.id, hourly_rate=15.0)
        self.db.add(self.emp)
        self.db.flush()
        self.db.add(EmployeeContract(employee_id=self.emp.id, contract_no="C1", contract_type="unbefristet",
                                     start_date=date(2026, 1, 1), hourly_rate=15.0, status="active"))
        for n in (1, 2):
            self.db.add(WmsInstance(name=f"WMS {n}", warehouse_code="UNA", base_url=f"https://wms{n}.example",
                                    tenant_slug=f"w{n}", secret_cipher=wms_sso.encrypt_secret("s"), active=True))
        self.db.commit()
        self.hr = account("hr", "hr", HR_PERMS)
        self.mgr = account("mgr", "mgr", MGR_PERMS, "UNA")
        self.seen: list = []

    def tearDown(self):
        for t in threading.enumerate():
            if t.name.startswith("yb-termination-revoke-"):
                t.join(timeout=10)
        self.db.close()
        self.engine.dispose()
        shutil.rmtree(self.dir, ignore_errors=True)

    def slow_revoke(self, ok: bool):
        def revoke(inst, user_id):
            time.sleep(self.SLOW)   # an unreachable WMS: the call times out
            with self.Session() as other:   # what a WMS asking HR back would see now
                self.seen.append(other.get(Employee, self.emp.id).status)
            return ok
        return revoke

    def approve_past_termination(self):
        from backend.services.access import business_date
        last_day = business_date() - timedelta(days=2)
        a = P._request_approval(self.db, self.emp, "termination",
                                {"last_day": last_day.isoformat(), "termination_type": "aufhebung"}, self.mgr)
        self.db.commit()
        started = time.monotonic()
        r = P.decide_approval(a.id, P.ApprovalDecisionIn(status="approved", note="ok"), self.hr, self.db)
        return r, time.monotonic() - started

    def join_revokes(self):
        for t in threading.enumerate():
            if t.name.startswith("yb-termination-revoke-"):
                t.join(timeout=10)

    def test_people10_request_returns_at_once_and_the_wms_hear_after_the_commit(self):
        with mock.patch.object(wms_sso, "revoke", side_effect=self.slow_revoke(True)):
            r, took = self.approve_past_termination()
            self.assertEqual(r["status"], "executed")
            self.assertLess(took, self.SLOW)   # before: 2 × 1.5 s inside the request
            self.join_revokes()
        self.assertEqual(self.seen, ["inactive", "inactive"])   # before: called before the commit → "active"
        self.db.expire_all()
        self.assertEqual(self.db.get(Employee, self.emp.id).status, "inactive")

    def test_people10_unconfirmed_revoke_still_leaves_the_reminder(self):
        with mock.patch.object(wms_sso, "revoke", side_effect=self.slow_revoke(False)):
            self.approve_past_termination()
            self.join_revokes()
        self.db.expire_all()
        reminders = self.db.scalars(select(SystemMessage).where(SystemMessage.subject.like("WMS 撤销未确认%"))).all()
        self.assertEqual({m.recipient_role for m in reminders}, {"hr", "admin"})
        self.assertIn("WMS 1", reminders[0].body)


if __name__ == "__main__":
    unittest.main()
