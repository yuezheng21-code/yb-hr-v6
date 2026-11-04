"""实施总计划 0.5 (K4, B:0.1, H01/H33): the last day is an ordinary working day; the access ends at the later of 00:00
(Europe/Berlin) after the last day and the clock-out of a shift started on the last day (at most start + 16 h), and then
everything at once in one job: HR login, WMS sessions (revoke_everywhere, synchronously; failure → reminder), badge
(code cleared, voiding time kept), planned / active placements (end = last day), operator aliases (valid until the last
day)."""
import unittest
from datetime import date, datetime
from unittest import mock
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.clock import ClockEvent
from backend.models.domain import WorkAssignment, WorkPackage
from backend.models.employee import Employee
from backend.models.message import SystemMessage
from backend.models.operation import OperatorAlias
from backend.models.personnel import EmployeeContract
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.models.wms_link import WmsInstance
from backend.routers import clock as clock_router
from backend.routers.badges import employee_by_badge
from backend.services import terminations as T
from backend.services import wms_sso
from backend.services.qualification import snapshot_for_warehouse

TZ = ZoneInfo("Europe/Berlin")
LAST_DAY = date(2026, 11, 2)
BADGE = "ABCDE-FGHJK"


class TerminationMomentTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.wh = Warehouse(code="W1", name="Lager 1", latitude=50.0, longitude=8.0, clock_radius_m=1000, status="active")
        self.db.add(self.wh)
        self.user = User(username="leaver", password_hash="x", display_name="Lea Leaver", role="worker",
                         account_category="employee", is_active=True)
        self.db.add(self.user)
        self.db.flush()
        self.emp = Employee(emp_no="E1", name="Lea Leaver", status="active", source_type="own", primary_warehouse="W9",
                            user_id=self.user.id, leave_date=LAST_DAY, badge_code=BADGE, badge_seq=1)
        self.db.add(self.emp)
        self.db.add(WorkPackage(package_no="P-AUEG", customer_contract_id=1, customer_id=1, warehouse_code="W1",
                                name="Amazon AÜ", delivery_model="aueg", effective_from=date(2026, 1, 1), status="active"))
        self.db.flush()
        self.active = WorkAssignment(employee_id=self.emp.id, work_package_id=1, warehouse_code="W1",
                                     effective_from=date(2026, 6, 1), status="active")
        self.later = WorkAssignment(employee_id=self.emp.id, work_package_id=1, warehouse_code="W1",
                                    effective_from=date(2026, 12, 1), status="planned")
        self.db.add_all([
            self.active, self.later,
            EmployeeContract(employee_id=self.emp.id, contract_no="C1", contract_type="unbefristet",
                             start_date=date(2026, 1, 1), end_date=LAST_DAY, hourly_rate=15.5, status="active"),
            OperatorAlias(system="wms", alias="lea", employee_id=self.emp.id),
            WmsInstance(name="WMS Lager 1", warehouse_code="W1", base_url="https://wms1.example", tenant_slug="w1",
                        secret_cipher=wms_sso.encrypt_secret("s3cret"), active=True),
        ])
        self.db.commit()
        self.revoked: list = []
        patcher = mock.patch.object(wms_sso, "revoke", side_effect=lambda inst, user_id: self.revoked.append(user_id) or True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def run_job(self, when: datetime) -> int:
        return T.apply_due_terminations(self.db, now=when)

    def clock(self, when: datetime, kind: str) -> dict:
        employee = self.db.get(Employee, self.emp.id)
        return clock_router._punch(self.db, employee, kind, self.wh, [self.active] if kind == "in" else [], when,
                                   latitude=None, longitude=None, accuracy_m=None, distance_m=None, method="kiosk")

    def test_last_day_is_an_ordinary_working_day(self):
        """Acceptance: leave_date = today → still employed, can clock out, badge valid."""
        self.clock(datetime(2026, 11, 2, 6, 0, tzinfo=TZ), "in")
        self.assertEqual(self.run_job(datetime(2026, 11, 2, 15, 0, tzinfo=TZ)), 0)
        self.db.refresh(self.emp)
        self.assertEqual(self.emp.status, "active")
        self.assertEqual(employee_by_badge(self.db, BADGE).id, self.emp.id)
        out = self.clock(datetime(2026, 11, 2, 14, 30, tzinfo=TZ), "out")
        self.assertEqual(out["clock_type"], "out")
        self.assertTrue(self.db.get(User, self.user.id).is_active)
        self.assertEqual(self.revoked, [])

    def test_next_day_everything_ends_in_one_job(self):
        """Acceptance: after the next day's run: old badge → 「工牌无效」, WMS revoke called, placement
        effective_until == leave_date, the next snapshot no longer has the person, the AÜG count ends on leave_date."""
        self.assertIn("E1", snapshot_for_warehouse(self.db, "W1", LAST_DAY))
        self.assertEqual(self.run_job(datetime(2026, 11, 3, 0, 5, tzinfo=TZ)), 1)
        self.db.expire_all()
        emp = self.db.get(Employee, self.emp.id)
        self.assertEqual(emp.status, "inactive")
        self.assertIsNone(emp.badge_code)
        self.assertIsNotNone(emp.badge_voided_at)
        with self.assertRaises(HTTPException) as ctx:
            employee_by_badge(self.db, BADGE)
        self.assertIn("工牌无效", ctx.exception.detail)
        self.assertEqual(self.revoked, [self.user.id])
        self.assertFalse(self.db.get(User, self.user.id).is_active)
        active = self.db.get(WorkAssignment, self.active.id)
        self.assertEqual((active.effective_until, active.status), (LAST_DAY, "completed"))   # 18-month count stops here
        later = self.db.get(WorkAssignment, self.later.id)
        self.assertEqual(later.status, "cancelled")                                          # never begins
        self.assertEqual(self.db.scalar(select(OperatorAlias.valid_until)), LAST_DAY)
        self.assertEqual(self.db.scalar(select(EmployeeContract.status)), "ended")
        self.assertNotIn("E1", snapshot_for_warehouse(self.db, "W1", date(2026, 11, 3)))
        self.assertEqual(self.run_job(datetime(2026, 11, 3, 1, 5, tzinfo=TZ)), 0)            # done once

    def test_night_shift_of_the_last_day_waits_for_the_clock_out(self):
        """Acceptance: last day 22:00 clock-in → next day 06:00 clock-out works, the WMS revoke runs after it."""
        self.clock(datetime(2026, 11, 2, 22, 0, tzinfo=TZ), "in")
        self.assertEqual(self.run_job(datetime(2026, 11, 3, 0, 5, tzinfo=TZ)), 0)       # shift still open: wait
        self.assertEqual(self.run_job(datetime(2026, 11, 3, 5, 5, tzinfo=TZ)), 0)
        self.assertEqual(self.revoked, [])
        self.assertEqual(employee_by_badge(self.db, BADGE).id, self.emp.id)                # the badge still works
        out = self.clock(datetime(2026, 11, 3, 6, 0, tzinfo=TZ), "out")
        self.assertEqual((out["clock_type"], out["work_date"]), ("out", "2026-11-02"))
        self.assertEqual(self.run_job(datetime(2026, 11, 3, 6, 5, tzinfo=TZ)), 1)
        self.assertEqual(self.revoked, [self.user.id])
        self.assertEqual(self.db.get(Employee, self.emp.id).status, "inactive")

    def test_open_shift_is_closed_at_most_16_hours_after_its_start(self):
        self.clock(datetime(2026, 11, 2, 22, 0, tzinfo=TZ), "in")    # never clocks out
        self.assertEqual(self.run_job(datetime(2026, 11, 3, 13, 55, tzinfo=TZ)), 0)
        self.assertEqual(self.run_job(datetime(2026, 11, 3, 14, 5, tzinfo=TZ)), 1)

    def test_no_new_clock_in_after_the_last_day(self):
        """Between 00:00 and the job's run the person is still active, but a new clock-in is refused (only the
        clock-out of the last day's shift is allowed)."""
        admin = User(username="adm", password_hash="x", display_name="Admin", role="admin", is_active=True)
        self.db.add(admin)
        self.db.commit()
        body = clock_router.KioskBadgeIn(warehouse_code="W1", badge=BADGE)
        with self.assertRaises(HTTPException) as ctx:
            clock_router.kiosk_punch(self.db, admin, body, datetime(2026, 11, 3, 7, 0, tzinfo=TZ))
        self.assertEqual(ctx.exception.status_code, 403)

    def test_failed_wms_revoke_leaves_a_reminder(self):
        with mock.patch.object(wms_sso, "revoke", return_value=False):
            self.assertEqual(self.run_job(datetime(2026, 11, 3, 0, 5, tzinfo=TZ)), 1)
        reminders = self.db.scalars(select(SystemMessage).where(SystemMessage.subject.like("WMS 撤销未确认%"))).all()
        self.assertEqual({m.recipient_role for m in reminders}, {"hr", "admin"})
        self.assertIn("WMS Lager 1", reminders[0].body)
        self.assertEqual(self.db.get(Employee, self.emp.id).status, "inactive")   # HR side is done regardless

    def test_login_kept_for_self_service_when_decided_so(self):
        T.end_employment(self.db, self.emp, now=datetime(2026, 11, 3, 1, 0, tzinfo=TZ), deactivate_login=False)
        user = self.db.get(User, self.user.id)
        self.assertTrue(user.is_active)
        self.assertEqual(user.account_category, "terminated")
        self.assertEqual(self.revoked, [self.user.id])   # WMS sessions end either way

    def test_leftovers_of_an_earlier_termination_are_closed(self):
        """Employments ended before 0.5 only lost the login; the badge, the placement and the alias stayed. The
        hourly job closes them once (no WMS call)."""
        self.emp.status = "inactive"     # ended by the old code
        self.emp.leave_date = date(2026, 10, 15)
        self.db.commit()
        with mock.patch.object(T, "business_date", return_value=date(2026, 11, 3)):
            self.assertEqual(T.close_leftovers_of_ended_employments(self.db), 1)
            self.assertEqual(T.close_leftovers_of_ended_employments(self.db), 0)   # idempotent
        self.db.expire_all()
        emp = self.db.get(Employee, self.emp.id)
        self.assertIsNone(emp.badge_code)
        self.assertEqual(self.db.get(WorkAssignment, self.active.id).effective_until, date(2026, 10, 15))
        self.assertEqual(self.db.scalar(select(OperatorAlias.valid_until)), date(2026, 10, 15))
        self.assertEqual(self.revoked, [])

    def test_registered_in_the_hourly_job(self):
        import inspect
        source = inspect.getsource(T._run_due_jobs)
        self.assertIn("apply_due_terminations", source)
        self.assertIn("close_leftovers_of_ended_employments", source)


if __name__ == "__main__":
    unittest.main()
