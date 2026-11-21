"""Daily journal anchors (RFC 3161), monthly statements, employee self-service and four-eyes approvals."""
import hashlib
import os
import unittest
from datetime import date
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.requests import Request

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.employee import Employee
from backend.models.time_audit import TimeAuditAnchor, WorkTimeStatement
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.routers import timesheets as ts_router
from backend.routers import work_time
from backend.services import time_anchor, time_audit, time_statements

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "tsa_reply_sha256_x.tsr")


def _request():
    return Request({"type": "http", "headers": [], "client": ("10.1.2.3", 1)})


class Base_(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        time_audit.register()
        self.worker = User(username="w1", password_hash="x", display_name="Worker One", role="worker")
        self.hr = User(username="hr1", password_hash="x", display_name="HR One", role="hr")
        self.fin = User(username="fin1", password_hash="x", display_name="Fin One", role="fin")
        self.admin = User(username="adm", password_hash="x", display_name="Admin", role="admin")
        self.db.add_all([self.worker, self.hr, self.fin, self.admin])
        self.db.flush()
        self.emp = Employee(emp_no="E1", name="Worker One", status="active", user_id=self.worker.id)
        self.db.add(self.emp)
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def add_ts(self, day, hours=8.0, status="booked", end="16:30"):
        self.db.info["actor"] = ("hr1", "hr")
        row = Timesheet(ts_no=f"TS-{day}-{end}", employee_id=self.emp.id, emp_no="E1", emp_name="Worker One",
                        work_date=day, warehouse_code="WH1", start_time="08:00", end_time=end, hours=hours,
                        break_minutes=30, approval_status=status)
        self.db.add(row)
        self.db.commit()
        return row


class AnchorTests(Base_):
    def test_timestamp_reply_parsing_and_query(self):
        reply = open(FIXTURE, "rb").read()
        digest = hashlib.sha256(b"x").digest()
        self.assertTrue(time_anchor.parse_timestamp_reply(reply, digest).endswith("Z"))
        with self.assertRaises(ValueError):
            time_anchor.parse_timestamp_reply(reply, hashlib.sha256(b"y").digest())
        query = time_anchor.build_timestamp_query(digest, nonce=1)
        self.assertEqual(query[0], 0x30)
        self.assertIn(digest, query)

    def test_daily_anchor_with_tsa_and_missing_anchor_detection(self):
        self.add_ts(date(2026, 10, 5))
        with mock.patch.dict(os.environ, {"TSA_URL": "https://tsa.example/tsr"}), \
                mock.patch.object(time_anchor, "request_timestamp", return_value=(b"\x30\x00", "20261029120000Z")):
            anchor = time_anchor.create_anchor(self.db)
        self.assertTrue(anchor.chain_ok)
        self.assertEqual((anchor.tsa_gen_time, anchor.error), ("20261029120000Z", None))
        self.assertEqual(time_anchor.create_anchor(self.db).id, anchor.id)  # daily job: once per day
        self.add_ts(date(2026, 10, 6))
        with mock.patch.dict(os.environ, {"TSA_URL": "https://tsa.example/tsr"}), \
                mock.patch.object(time_anchor, "request_timestamp", return_value=(b"\x30\x00", "20261029140000Z")):
            later = time_anchor.create_anchor(self.db, manual=True)  # head moved → new anchor
            self.assertNotEqual(later.id, anchor.id)
            self.assertEqual(time_anchor.create_anchor(self.db, manual=True).id, later.id)  # unchanged head
        self.assertEqual(time_anchor.verify_anchors(self.db), [])
        # A journal rebuilt without the anchored head is detected.
        anchor.head_hash = "f" * 64
        self.db.commit()
        self.assertEqual(len(time_anchor.verify_anchors(self.db)), 1)

    def test_failed_tsa_is_recorded_and_retried(self):
        with mock.patch.dict(os.environ, {"TSA_URL": "https://tsa.example/tsr"}), \
                mock.patch.object(time_anchor, "request_timestamp", side_effect=OSError("offline")):
            anchor = time_anchor.create_anchor(self.db)
        self.assertIn("offline", anchor.error)
        with mock.patch.dict(os.environ, {"TSA_URL": "https://tsa.example/tsr"}), \
                mock.patch.object(time_anchor, "request_timestamp", return_value=(b"\x30\x00", "20261029130000Z")):
            self.assertTrue(time_anchor.anchor_if_due(self.db))
        self.db.refresh(anchor)
        self.assertEqual((anchor.error, self.db.query(TimeAuditAnchor).count()), (None, 1))


class StatementTests(Base_):
    def test_issue_confirm_dispute_resolve_and_revision(self):
        self.add_ts(date(2026, 9, 1))
        row = self.add_ts(date(2026, 9, 2))
        self.add_ts(date(2026, 9, 3), status="rejected")
        result = time_statements.issue_period(self.db, "2026-09", "HR One")
        self.assertEqual(result["issued"], 1)
        statement = self.db.query(WorkTimeStatement).one()
        self.assertEqual((statement.total_hours, statement.work_days, statement.status), (16.0, 2, "issued"))
        self.assertTrue(statement.pdf_sha256)
        self.assertEqual(time_statements.issue_period(self.db, "2026-09", "HR One")["issued"], 0)  # unchanged

        with self.assertRaises(HTTPException):  # only the employee may confirm
            work_time.confirm_statement(statement.id, _request(), user=self.hr, db=self.db)
        work_time.dispute_statement(statement.id, work_time.NoteIn(note="2.9. bis 17:00 gearbeitet"), _request(),
                                    user=self.worker, db=self.db)
        self.assertEqual(statement.status, "disputed")
        work_time.resolve_statement(statement.id, work_time.NoteIn(note="Laut Stempelung 16:30"), user=self.hr, db=self.db)
        self.assertEqual(statement.status, "issued")
        work_time.confirm_statement(statement.id, _request(), user=self.worker, db=self.db)
        self.assertEqual((statement.status, statement.worker_ip), ("confirmed", "10.1.2.3"))

        # A later correction issues revision 2 and supersedes the confirmed one.
        row.end_time, row.hours = "17:00", 8.5
        self.db.commit()
        self.assertEqual(time_statements.issue_period(self.db, "2026-09", "HR One")["issued"], 1)
        revs = {s.revision: s.status for s in self.db.query(WorkTimeStatement).all()}
        self.assertEqual(revs, {1: "superseded", 2: "issued"})
        mine = work_time.my_statements(user=self.worker, db=self.db)
        self.assertEqual([s["revision"] for s in mine], [2, 1])

    def test_running_month_needs_named_employees(self):
        with mock.patch("backend.routers.work_time.business_date", return_value=date(2026, 10, 15)):
            with self.assertRaises(HTTPException):
                work_time.generate_statements(work_time.IssueIn(period="2026-10"), user=self.hr, db=self.db)
            with self.assertRaises(HTTPException):
                work_time.generate_statements(work_time.IssueIn(period="2026-11", employee_ids=[self.emp.id]),
                                              user=self.hr, db=self.db)

    def test_monthly_auto_issue(self):
        self.add_ts(date(2026, 9, 10))
        with mock.patch("backend.services.access.business_date", return_value=date(2026, 10, 2)):
            self.assertEqual(time_statements.generate_due_statements(self.db), 0)
        with mock.patch("backend.services.access.business_date", return_value=date(2026, 10, 3)):
            self.assertEqual(time_statements.generate_due_statements(self.db), 1)
            self.assertEqual(time_statements.generate_due_statements(self.db), 0)


class SelfServiceTests(Base_):
    def test_employee_sees_and_exports_only_own_records(self):
        self.add_ts(date(2026, 10, 6))
        other = Employee(emp_no="E2", name="Other", status="active")
        self.db.add(other)
        self.db.commit()
        data = work_time.my_records(date_from=date(2026, 10, 1), date_to=date(2026, 10, 31), user=self.worker, db=self.db)
        self.assertEqual((len(data["timesheets"]), data["total_hours"]), (1, 8.0))
        csv_response = work_time.my_records_csv(date_from=date(2026, 10, 1), date_to=date(2026, 10, 31),
                                                user=self.worker, db=self.db)
        self.assertIn("Arbeitszeit;2026-10-06;WH1;08:00;16:30;30;8,00", csv_response.body.decode("utf-8"))
        with self.assertRaises(HTTPException):
            work_time.my_records(date_from=None, date_to=None, user=self.hr, db=self.db)  # no employee file

    def test_a_punch_made_by_somebody_else_names_the_person_not_the_login(self):
        """Patrol 2026-11-20: a clock-out added by an approved correction read 自己打卡 · <login name>."""
        from backend.models.clock import ClockEvent
        self.db.add_all([
            ClockEvent(employee_id=self.emp.id, emp_name="Worker One", work_date=date(2026, 10, 6), clock_type="out",
                       clock_time="16:30:00", warehouse_code="WH1", clock_method="correction", recorded_by=self.hr.username),
            ClockEvent(employee_id=self.emp.id, emp_name="Worker One", work_date=date(2026, 10, 6), clock_type="in",
                       clock_time="08:00:00", warehouse_code="WH1", clock_method="kiosk", recorded_by="现场平板 · Tablet"),
        ])
        self.db.commit()
        data = work_time.my_records(date_from=date(2026, 10, 1), date_to=date(2026, 10, 31), user=self.worker, db=self.db)
        seen = {e["clock_method"]: e["recorded_by"] for e in data["clock_events"]}
        self.assertEqual(seen, {"correction": self.hr.display_name, "kiosk": "现场平板 · Tablet"})
        self.assertNotEqual(self.hr.display_name, self.hr.username)


class LocationRetentionTests(Base_):
    def test_old_coordinates_are_removed_but_booking_kept(self):
        from backend.models.clock import ClockEvent
        from backend.services.terminations import purge_clock_locations
        old = ClockEvent(employee_id=self.emp.id, emp_name="Worker One", work_date=date(2026, 6, 1), clock_type="in",
                         clock_time="07:59:00", latitude=51.4, longitude=7.0, accuracy_m=12.0, distance_m=40.0)
        recent = ClockEvent(employee_id=self.emp.id, emp_name="Worker One", work_date=date(2026, 10, 20), clock_type="in",
                            clock_time="08:01:00", latitude=51.4, longitude=7.0, accuracy_m=12.0, distance_m=35.0)
        self.db.add_all([old, recent])
        self.db.commit()
        with mock.patch("backend.services.terminations.business_date", return_value=date(2026, 10, 29)):
            self.assertEqual(purge_clock_locations(self.db), 1)
        self.db.refresh(old)
        self.db.refresh(recent)
        self.assertEqual((old.latitude, old.clock_time, old.distance_m), (None, "07:59:00", 40.0))
        self.assertEqual(recent.latitude, 51.4)
        self.assertTrue(time_audit.verify_chain(self.db)["ok"])  # the purge itself is journaled


class FourEyesTests(Base_):
    def test_creator_and_previous_approver_cannot_approve(self):
        row = self.add_ts(date(2026, 10, 7), status="wh_pending")  # entered by hr1
        hr_entered = ts_router._four_eyes_violation(self.db, row, self.hr)
        self.assertIn("四眼", hr_entered)
        self.assertIsNone(ts_router._four_eyes_violation(self.db, row, self.admin))
        row.approval_status, row.wh_approver = "fin_pending", "Fin One"
        self.assertIn("不同人员", ts_router._four_eyes_violation(self.db, row, self.fin))
        self.assertIn("自己的工时", ts_router._four_eyes_violation(self.db, row, self.worker))
        with mock.patch("backend.services.settings_store.get", return_value=False):
            self.assertIsNone(ts_router._four_eyes_violation(self.db, row, self.hr))


if __name__ == "__main__":
    unittest.main()
