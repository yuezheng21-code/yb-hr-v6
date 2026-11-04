"""实施总计划 1.6 (A:A7, R1–R3): no double punches.

R1  an entry that names the type (phone GPS button, roll call): the same type again within 2 minutes is the existing punch
    (duplicate=True), nothing new is recorded; after 2 minutes the old order rule applies again.
R2  a scan whose type the system decides (tablet badge, site QR): within 10 minutes of the person's last punch nothing new
    is recorded and the answer says 「已于 06:00 上班打卡」; a 换包 is not a punch to repeat.
R3  a tablet clock-out 10–30 minutes after the clock-in is asked again (choice confirm_out); nothing is recorded until then.

Each test fails on main 677fafc (the second scan became a clock-out, the double tap a 409 or a second row)."""
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import func, select

from backend.models.clock import ClockEvent
from backend.routers import clock as C
from backend.schemas.clock import ClockPunchIn
from backend.tests.test_p0_site_access import BADGE, SiteBase, fixed_now


class NoDoublePunchTests(SiteBase):
    def count(self, emp):
        return self.db.scalar(select(func.count(ClockEvent.id)).where(ClockEvent.employee_id == emp.id))

    def test_r2_a_second_tablet_scan_within_ten_minutes_records_nothing(self):
        first = self.kiosk(self.at(6))
        self.assertEqual(first["clock_type"], "in")
        again = self.kiosk(self.at(6) + timedelta(seconds=5))
        self.assertTrue(again["duplicate"])
        self.assertEqual((again["clock_type"], again["event_id"]), ("in", first["event_id"]))
        self.assertIn("已于 06:00 上班打卡", again["message"])
        again = self.kiosk(self.at(6, 9))
        self.assertTrue(again["duplicate"])
        self.assertEqual(self.count(self.y), 1)

    def test_r3_a_tablet_clock_out_within_thirty_minutes_is_asked_again(self):
        self.kiosk(self.at(6))
        q = self.kiosk(self.at(6, 20))
        self.assertTrue(q["needs_choice"])
        self.assertEqual([c["value"] for c in q["choices"]], [C.CONFIRM_OUT])
        self.assertEqual(self.count(self.y), 1)   # nothing recorded yet
        out = self.kiosk(self.at(6, 20), choice=C.CONFIRM_OUT)
        self.assertEqual(out["clock_type"], "out")
        self.assertEqual(self.count(self.y), 2)

    def test_r3_after_thirty_minutes_the_scan_clocks_out_at_once(self):
        self.kiosk(self.at(6))
        self.assertEqual(self.kiosk(self.at(6, 31))["clock_type"], "out")

    def test_r2_qr_scan_within_ten_minutes_records_nothing(self):
        with fixed_now(self.at(7)):
            first = C.qr_punch(C.QrPunchIn(token="static-token-w1"), user=self.wk_y, db=self.db)
        with fixed_now(self.at(7, 3)):
            again = C.qr_punch(C.QrPunchIn(token="static-token-w1"), user=self.wk_y, db=self.db)
        self.assertTrue(again["duplicate"])
        self.assertEqual((again["id"], again["clock_type"]), (first["id"], "in"))
        self.assertEqual(self.count(self.y), 1)

    def test_r1_a_double_tap_on_the_phone_is_one_punch_and_a_late_second_one_still_out_of_order(self):
        punch = lambda: C.clock_punch(ClockPunchIn(clock_type="in", latitude=50.0, longitude=8.0, accuracy_m=10),  # noqa: E731
                                      user=self.wk_y, db=self.db)
        with fixed_now(self.at(7)):
            first = punch()
        with fixed_now(self.at(7) + timedelta(seconds=40)):
            again = punch()
        self.assertTrue(again["duplicate"])
        self.assertEqual(again["id"], first["id"])
        self.assertEqual(self.count(self.y), 1)
        with fixed_now(self.at(7, 3)):
            with self.assertRaises(HTTPException) as late:
                punch()
        self.assertEqual(late.exception.status_code, 409)

    def test_r1_tablet_then_phone_within_two_minutes_is_one_clock_in(self):
        self.kiosk(self.at(6))
        with fixed_now(self.at(6, 1)):
            r = C.clock_punch(ClockPunchIn(clock_type="in", latitude=50.0, longitude=8.0, accuracy_m=10), user=self.wk_y, db=self.db)
        self.assertTrue(r["duplicate"])
        self.assertEqual(self.count(self.y), 1)

    def test_the_clock_out_after_a_normal_shift_is_recorded(self):
        self.kiosk(self.at(6))
        self.assertEqual(self.kiosk(self.at(14))["clock_type"], "out")
        self.assertEqual(self.count(self.y), 2)


class EarlyOutAfterBreakTests(SiteBase):
    """Own review: R3 measures from the shift's start, not from the return from a break (1.1)."""
    def test_a_clock_out_shortly_after_the_break_is_not_asked_again(self):
        gps = lambda when, t, reason=None: C.gps_punch(self.db, self.wk_y, ClockPunchIn(  # noqa: E731
            clock_type=t, reason=reason, latitude=50.0, longitude=8.0, accuracy_m=10), when)
        gps(self.at(6), "in")
        gps(self.at(10), "out", reason="break")
        gps(self.at(10, 30), "in")
        out = self.kiosk(self.at(10, 45))   # 15 minutes after the return, 4 h 45 after the shift began
        self.assertEqual(out.get("clock_type"), "out", out)
