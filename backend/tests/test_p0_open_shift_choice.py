"""实施总计划 0.13 (A:0.6, R3, G08): the first scan in the morning is no longer taken for yesterday's clock-out. An open
clock-in of yesterday older than 10 h → the tablet (and the phone QR) shows 「昨天的班下班 / 今天上班」; older than 16 h →
today's clock-in and a 「漏打下班卡」 correction task. A night shift (open ≤ 10 h) still ends with the next scan."""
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
from backend.models.clock import ClockEvent, ClockQrCode
from backend.models.employee import Employee
from backend.models.message import SystemMessage
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.routers import clock as C

TZ = ZoneInfo("Europe/Berlin")
BADGE = "QWERT-ZUPAS"
TODAY = date(2026, 11, 3)


class OpenShiftChoiceTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.db.add(Warehouse(code="W1", name="Lager 1", latitude=50.0, longitude=8.0, clock_radius_m=1000, status="active"))
        self.site = User(username="tablet", password_hash="x", display_name="Tablet", role="admin", is_active=True)
        self.worker = User(username="wk", password_hash="x", display_name="Wanda", role="worker", is_active=True)
        self.db.add_all([self.site, self.worker])
        self.db.flush()
        self.emp = Employee(emp_no="E1", name="Wanda Worker", status="active", source_type="own", primary_warehouse="W1",
                            badge_code=BADGE, user_id=self.worker.id)
        self.db.add(self.emp)
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def open_in(self, day: date, hhmm: str) -> ClockEvent:
        ev = ClockEvent(employee_id=self.emp.id, emp_name=self.emp.name, work_date=day, clock_type="in",
                        clock_time=f"{hhmm}:00", warehouse_code="W1", clock_method="kiosk")
        self.db.add(ev)
        self.db.commit()
        return ev

    def scan(self, when: datetime, choice=None) -> dict:
        return C.kiosk_punch(self.db, self.site, C.KioskBadgeIn(warehouse_code="W1", badge=BADGE, choice=choice), when)

    def events(self):
        return self.db.scalars(select(ClockEvent).order_by(ClockEvent.id)).all()

    def tasks(self):
        return self.db.scalars(select(SystemMessage).where(SystemMessage.msg_type == "task",
                                                           SystemMessage.subject.like("%漏打下班卡%"))).all()

    def test_morning_scan_after_open_evening_shift_asks(self):
        """Acceptance: clocked in yesterday 18:00, no clock-out, badge today 07:00 → the choice screen, no automatic
        clock-out."""
        self.open_in(date(2026, 11, 2), "18:00")
        r = self.scan(datetime(2026, 11, 3, 7, 0, tzinfo=TZ))
        self.assertTrue(r["needs_choice"])
        self.assertEqual([c["label"] for c in r["choices"]], ["昨天的班下班", "今天上班"])
        self.assertEqual(r["open_shift"]["clock_time"], "18:00")
        self.assertEqual(len(self.events()), 1)   # nothing recorded yet
        self.assertEqual(self.tasks(), [])

    def test_choose_today_clocks_in_and_raises_a_correction_task(self):
        """Acceptance: 「今天上班」 → today's clock-in + one correction task."""
        stale = self.open_in(date(2026, 11, 2), "18:00")
        r = self.scan(datetime(2026, 11, 3, 7, 0, tzinfo=TZ), choice="start_today")
        self.assertEqual(r["clock_type"], "in")
        self.assertEqual(r["missing_clock_out"]["clock_event_id"], stale.id)
        last = self.events()[-1]
        self.assertEqual((last.clock_type, last.work_date, last.clock_time), ("in", TODAY, "07:00:00"))
        tasks = self.tasks()
        self.assertEqual(len(tasks), 1)
        self.assertIn(f"#{stale.id}", tasks[0].subject)
        # yesterday's clock-in stays open (no invented clock-out)
        self.assertEqual([e.clock_type for e in self.events() if e.work_date == date(2026, 11, 2)], ["in"])
        # the next scan today is today's clock-out
        self.assertEqual(self.scan(datetime(2026, 11, 3, 15, 30, tzinfo=TZ))["clock_type"], "out")
        self.assertEqual(len(self.tasks()), 1)

    def test_choose_yesterday_closes_the_old_shift(self):
        self.open_in(date(2026, 11, 2), "18:00")
        r = self.scan(datetime(2026, 11, 3, 7, 0, tzinfo=TZ), choice="close_previous")
        self.assertEqual(r["clock_type"], "out")
        self.assertEqual(self.events()[-1].work_date, date(2026, 11, 2))
        self.assertEqual(self.tasks(), [])

    def test_older_than_16_hours_is_todays_clock_in_with_a_task(self):
        stale = self.open_in(date(2026, 11, 2), "06:00")
        r = self.scan(datetime(2026, 11, 3, 6, 30, tzinfo=TZ))   # 24.5 h open: no question
        self.assertNotIn("needs_choice", r)
        self.assertEqual(r["clock_type"], "in")
        self.assertEqual(r["missing_clock_out"]["clock_event_id"], stale.id)
        self.assertEqual(len(self.tasks()), 1)

    def test_night_shift_still_ends_with_the_next_scan(self):
        self.open_in(date(2026, 11, 2), "22:00")
        r = self.scan(datetime(2026, 11, 3, 6, 0, tzinfo=TZ))   # 8 h: the night shift ends
        self.assertEqual(r["clock_type"], "out")
        self.assertEqual(self.events()[-1].work_date, date(2026, 11, 2))
        self.assertEqual(self.tasks(), [])

    def _fake_now(self, when):
        class FakeDT(datetime):
            @classmethod
            def now(cls, tz=None):
                return when
        return mock.patch.object(C, "datetime", FakeDT)

    def test_phone_qr_asks_the_same_question(self):
        self.open_in(date(2026, 11, 2), "18:00")
        self.db.add(ClockQrCode(warehouse_code="W1", label="入口", token="fixed-token-123", active=True))
        self.db.commit()
        with self._fake_now(datetime(2026, 11, 3, 7, 0, tzinfo=TZ)):
            info = C.qr_info("fixed-token-123", user=self.worker, db=self.db)
            self.assertEqual(info["next"], "choose")
            with self.assertRaises(HTTPException) as ctx:
                C.qr_punch(C.QrPunchIn(token="fixed-token-123"), user=self.worker, db=self.db)
            self.assertEqual((ctx.exception.status_code, ctx.exception.detail["code"]), (409, "open_shift_choice"))
            r = C.qr_punch(C.QrPunchIn(token="fixed-token-123", choice="start_today"), user=self.worker, db=self.db)
        self.assertEqual(r["clock_type"], "in")
        self.assertEqual(len(self.tasks()), 1)


if __name__ == "__main__":
    unittest.main()
