"""T-09b: real readers ignore voids; no correction writer/approval acceptance."""
import unittest
from datetime import date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.clock import ClockEvent
from backend.models.employee import Employee
from backend.models.timesheet import Timesheet
from backend.services import clock_drafts as D, shifts as S
from backend.services.open_shifts import open_clock_ins_missing_out

DAY = date(2026, 11, 3)
NOW = datetime(2026, 11, 4, 12, tzinfo=ZoneInfo("Europe/Berlin"))


class VoidedReaderTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.db = Session(self.engine)
        self.emp = Employee(emp_no="VOID1", name="Test", status="active", hourly_rate=20)
        self.db.add(self.emp)
        self.db.flush()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def punch(self, kind, at, *, void=False, day=DAY, **kw):
        row = ClockEvent(employee_id=self.emp.id, emp_name=self.emp.name, work_date=day,
                         clock_type=kind, clock_time=at, warehouse_code="W1",
                         voided_at=datetime(2026, 11, 4, 9) if void else None, **kw)
        self.db.add(row)
        self.db.commit()
        return row

    def draft(self):
        return D.draft_from_clock(self.db, DAY, DAY, employee_ids=[self.emp.id])

    def test_replacement_out_produces_exact_eight_hours(self):
        start = self.punch("in", "06:00:00")
        old = self.punch("out", "14:30:00", void=True, break_declaration="other", declared_break_minutes=120)
        replacement = self.punch("out", "14:00:00")
        self.assertEqual(self.draft()["created"], 1)
        row = self.db.scalar(select(Timesheet))
        self.assertEqual((row.hours, row.break_minutes), (8.0, 0))
        self.assertEqual(S.shift_events(self.db, replacement), [start, replacement])
        self.assertEqual(D._pairs([start, old, replacement]), [(360, 840)])
        self.assertEqual(D.declared_break([old, replacement], 30), (None, 0))
        self.assertEqual(len(self.db.scalars(select(ClockEvent)).all()), 3)

    def test_void_out_does_not_close_shift_or_hide_missing_punch(self):
        start = self.punch("in", "06:00:00")
        old = self.punch("out", "14:30:00", void=True)
        self.assertEqual(self.draft()["created"], 0)
        self.assertEqual(S.state(self.db, self.emp.id, NOW)["state"], "missing_clock_out")
        self.assertEqual([r["clock_event_id"] for r in open_clock_ins_missing_out(self.db, "2026-11", NOW)], [start.id])
        self.assertEqual(S.shift_events(self.db, old), [])
        self.assertIsNone(S.shift_start(self.db, old))
        self.assertIsNone(S.started_at(self.db, old))

    def test_all_void_day_has_no_shift_draft_or_missing_alert(self):
        old = self.punch("in", "06:00:00", void=True)
        self.assertEqual(S.state(self.db, self.emp.id, NOW)["state"], "off")
        self.assertEqual(S.split([old]), [])
        self.assertEqual(D.event_segments([old]), [])
        self.assertEqual(self.draft()["created"], 0)
        self.assertEqual(open_clock_ins_missing_out(self.db, "2026-11", NOW), [])

    def test_latest_void_does_not_override_active_closed_shift(self):
        self.punch("in", "06:00:00")
        end = self.punch("out", "14:00:00")
        self.punch("in", "15:00:00", void=True)
        state = S.state(self.db, self.emp.id, NOW)
        self.assertEqual((state["state"], state["event"].id), ("off", end.id))
        self.assertEqual(open_clock_ins_missing_out(self.db, "2026-11", NOW), [])

    def test_existing_submitted_timesheet_is_untouched(self):
        self.punch("in", "06:00:00")
        end = self.punch("out", "14:30:00")
        self.draft()
        row = self.db.scalar(select(Timesheet))
        row.approval_status = "submitted"
        end.voided_at = datetime(2026, 11, 4, 9)
        self.db.commit()
        self.punch("out", "14:00:00")
        self.assertEqual(self.draft()["skipped_existing"], 1)
        self.db.refresh(row)
        self.assertEqual((row.hours, row.approval_status), (8.5, "submitted"))

    def test_void_record_does_not_change_overnight_dst_timeline(self):
        day = date(2026, 10, 24)
        start = self.punch("in", "22:00:00", day=day)
        old = self.punch("out", "07:00:00", day=day, void=True)
        end = self.punch("out", "06:00:00", day=day)
        self.assertEqual(S.split([start, old, end]), [[start, end]])
        self.assertEqual(S.dst_minutes([start, old, end]), 60)
        self.assertEqual(D._pairs([start, old, end]), [(1320, 1800)])


if __name__ == "__main__":
    unittest.main()
