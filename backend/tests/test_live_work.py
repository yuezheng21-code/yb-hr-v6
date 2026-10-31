"""Live work: QR clocking, crew jobs with sessions and time limits, pay records, task-only live board."""
import unittest
from datetime import datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.clock import ClockEvent
from backend.models.employee import Employee
from backend.models.operation import OperationLog, OperationType
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.models.work_job import WorkJob, WorkSession
from backend.routers import clock, work_jobs as wj


class LiveWorkTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        db = self.db = sessionmaker(bind=self.engine)()
        self.mgr = User(username="mgr", password_hash="x", display_name="Site Manager", role="admin")
        self.u1 = User(username="w1", password_hash="x", display_name="Ann", role="worker")
        self.u2 = User(username="w2", password_hash="x", display_name="Ben", role="worker")
        db.add_all([self.mgr, self.u1, self.u2,
                    Warehouse(code="W1", name="Essen", latitude=51.45, longitude=7.01, clock_radius_m=300),
                    Warehouse(code="W2", name="Köln")])
        db.flush()
        self.e1 = Employee(emp_no="E1", name="Ann", status="active", source_type="own", primary_warehouse="W1", user_id=self.u1.id)
        self.e2 = Employee(emp_no="E2", name="Ben", status="active", source_type="own", primary_warehouse="W1", user_id=self.u2.id)
        self.op = OperationType(code="UNLOAD40", name="40HC 卸柜", unit="箱", standard_uph=300, sla_minutes=120, is_active=True)
        db.add_all([self.e1, self.e2, self.op])
        db.commit()
        self.qr = clock.create_qr_code(clock.QrCodeIn(warehouse_code="W1", label="门口"), self.mgr, db)["token"]

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def scan(self, user, **gps):
        return clock.qr_punch(clock.QrPunchIn(token=self.qr, **gps), user, self.db)

    def test_qr_clock_toggles_and_refuses_far_away_or_unassigned(self):
        self.assertEqual(clock.qr_info(self.qr, self.u1, self.db)["next"], "in")
        r = self.scan(self.u1)
        self.assertEqual((r["clock_type"], r["warehouse_code"]), ("in", "W1"))
        with self.assertRaises(HTTPException):  # phone 5 km away
            self.scan(self.u2, latitude=51.50, longitude=7.01, accuracy_m=20)
        self.scan(self.u2, latitude=51.4501, longitude=7.0101, accuracy_m=20)
        methods = {e.employee_id: e.clock_method for e in self.db.scalars(select(ClockEvent)).all()}
        self.assertEqual(methods, {self.e1.id: "qr", self.e2.id: "qr_gps"})
        self.assertEqual(self.scan(self.u1)["clock_type"], "out")
        self.e2.primary_warehouse = "W2"
        self.db.commit()
        with self.assertRaises(HTTPException):
            self.scan(self.u2)
        clock.deactivate_qr_code(1, self.mgr, self.db)
        with self.assertRaises(HTTPException):
            clock.qr_info(self.qr, self.u1, self.db)

    def test_crew_job_flow_time_limit_pay_records_and_board(self):
        job = wj.create_job(wj.JobIn(warehouse_code="W1", operation_type_id=self.op.id, reference_no="MSKU1234565",
                                     planned_qty=1000, employee_ids=[self.e1.id]), self.mgr, self.db)
        with self.assertRaises(HTTPException):  # not clocked in yet
            wj.start(job["id"], self.u1, self.db)
        self.scan(self.u1)
        self.scan(self.u2)
        self.assertEqual([j["id"] for j in wj.my_jobs(self.u2, self.db)["jobs"]], [job["id"]])  # self-pick at his site
        wj.start(job["id"], self.u1, self.db)
        v = wj.start(job["id"], self.u2, self.db)
        self.assertEqual((v["status"], v["crew_working"], v["crew_total"]), ("in_progress", 2, 2))
        self.assertTrue(v["due_at"])  # 120 min from the first start
        wj.progress(job["id"], wj.ProgressIn(qty=300), self.u1, self.db)
        wj.pause(job["id"], wj.PauseIn(reason="wait_goods", qty=100), self.u2, self.db)
        # pretend the job started 3 hours ago: over the time limit
        row = self.db.get(WorkJob, job["id"])
        row.started_at = datetime.utcnow() - timedelta(hours=3)
        self.db.commit()
        board = wj.live_board(None, self.mgr, self.db)["warehouses"]
        w1 = next(w for w in board if w["warehouse_code"] == "W1")
        self.assertEqual((w1["on_site"], w1["working"], w1["idle"], w1["risk"]["overdue"]), (2, 1, 1, 1))
        self.assertNotIn("members", w1["jobs"][0])  # big screen: no names
        self.assertEqual(w1["jobs"][0]["done_qty"], 400)
        self.assertEqual((len(w1["pulse"]), w1["pulse"][-1], max(w1["pulse"])), (wj.PULSE_SLOTS, 2, 2))  # both worked in the last 10 minutes
        # clocking out ends the open session
        self.scan(self.u1)
        self.assertIsNone(self.db.scalar(select(WorkSession).where(WorkSession.employee_id == self.e1.id, WorkSession.ended_at.is_(None))))
        wj.start(job["id"], self.u2, self.db)
        done = wj.finish(job["id"], wj.FinishIn(qty=600, finish_job=True), self.u2, self.db)
        self.assertEqual((done["status"], done["done_qty"], done["risk"]), ("done", 1000, "late"))
        logs = {l.employee_id: l for l in self.db.scalars(select(OperationLog)).all()}
        self.assertEqual(set(logs), {self.e1.id, self.e2.id})
        self.assertAlmostEqual(logs[self.e1.id].qty + logs[self.e2.id].qty, 1000, places=1)
        self.assertEqual(logs[self.e2.id].qty, 700)  # 100 at the pause + 600 at the finish
        with self.assertRaises(HTTPException):
            wj.start(job["id"], self.u2, self.db)

    def test_assigned_only_jobs_and_manager_rights(self):
        job = wj.create_job(wj.JobIn(warehouse_code="W1", title="TEMU 打包", self_pick=False, employee_ids=[self.e1.id]), self.mgr, self.db)
        self.scan(self.u2)
        self.assertEqual(wj.my_jobs(self.u2, self.db)["jobs"], [])
        with self.assertRaises(HTTPException):
            wj.start(job["id"], self.u2, self.db)
        with self.assertRaises(HTTPException):  # workers cannot dispatch
            wj.create_job(wj.JobIn(warehouse_code="W1", title="x"), self.u1, self.db)
        with self.assertRaises(HTTPException):  # Ben is not assigned to W2
            wj.create_job(wj.JobIn(warehouse_code="W2", title="y", employee_ids=[self.e2.id]), self.mgr, self.db)
        wj.cancel(job["id"], wj.CancelIn(reason="客户取消"), self.mgr, self.db)
        self.assertEqual(self.db.get(WorkJob, job["id"]).status, "cancelled")


    def test_wms_jobs_upsert_progress_and_close(self):
        from backend.models.operation import IngestSource
        from backend.routers.operations import _hash_key
        self.db.add(IngestSource(name="Segen WMS", system="wms", key_prefix="k", key_hash=_hash_key("wms-key-123"),
                                 default_warehouse="W1", enabled=True, scopes="ops:write"))
        self.db.commit()
        job = {"external_ref": "wms:W1:transload:7", "op_code": "unload40", "title": "卸柜 MSKU1234565",
               "reference_no": "MSKU1234565", "planned_qty": 900, "done_qty": 0, "unit": "箱"}
        self.assertEqual(wj.ingest_jobs({"jobs": [job]}, "wms-key-123", self.db), {"created": 1, "updated": 0, "closed": 0})
        with self.assertRaises(HTTPException):
            wj.ingest_jobs({"jobs": [job]}, "wrong-key", self.db)
        row = self.db.scalar(select(WorkJob).where(WorkJob.external_ref == "wms:W1:transload:7"))
        self.assertEqual((row.source, row.warehouse_code, row.op_label, row.status), ("wms", "W1", "40HC 卸柜", "open"))
        self.scan(self.u1)
        wj.start(row.id, self.u1, self.db)  # assigned in HR, quantity counted by the WMS scans
        wj.ingest_jobs({"jobs": [{**job, "done_qty": 450}]}, "wms-key-123", self.db)
        self.assertEqual(wj.my_jobs(self.u1, self.db)["jobs"][0]["done_qty"], 450)
        self.assertEqual(wj.ingest_jobs({"jobs": [{**job, "done_qty": 900, "status": "done"}]}, "wms-key-123", self.db)["closed"], 1)
        self.db.refresh(row)
        self.assertEqual(row.status, "done")
        # pay records for WMS work come from the scan feed (/ops/ingest), not from closing the job
        self.assertIsNone(self.db.scalar(select(OperationLog).where(OperationLog.employee_id == self.e1.id)))
        self.assertIsNotNone(self.db.scalar(select(WorkSession).where(WorkSession.job_id == row.id, WorkSession.end_kind == "closed")))
        # a job the WMS finished before HR saw it is not created; a closed job is not reopened
        self.assertEqual(wj.ingest_jobs({"jobs": [{**job, "external_ref": "wms:W1:x", "status": "done"}, {**job, "status": "open"}]},
                                        "wms-key-123", self.db)["created"], 0)
        self.db.refresh(row)
        self.assertEqual(row.status, "done")


    def test_problem_monitor_rules_escalation_and_stats(self):
        from backend.models.message import SystemMessage
        from backend.models.work_job import LiveIssue
        from backend.services import live_issues
        job = wj.create_job(wj.JobIn(warehouse_code="W1", operation_type_id=self.op.id, planned_qty=1000,
                                     employee_ids=[self.e1.id]), self.mgr, self.db)
        self.scan(self.u1)
        self.scan(self.u2)
        wj.start(job["id"], self.u1, self.db)
        row = self.db.get(WorkJob, job["id"])
        row.started_at = datetime.utcnow() - timedelta(hours=3)  # past its 120-minute limit
        self.db.scalar(select(WorkSession).where(WorkSession.employee_id == self.e1.id)).started_at = row.started_at
        idle_clock = self.db.scalar(select(ClockEvent).where(ClockEvent.employee_id == self.e2.id))
        idle_clock.clock_time = (datetime.now(clock.OPERATIONAL_TIMEZONE) - timedelta(minutes=40)).strftime("%H:%M:%S")
        self.db.commit()
        live_issues.scan(self.db, force=True)
        issues = {i["category"]: i for i in wj.list_issues("open", False, self.mgr, self.db)}
        self.assertEqual(issues["job_overdue"]["severity"], "bad")
        self.assertEqual(issues["idle"]["person"], "Ben")
        self.assertIsNone(next(i for i in wj.list_issues("open", True, self.mgr, self.db) if i["category"] == "idle")["person"])
        # nobody reacts for 20 minutes → the site manager role is messaged
        self.db.add(User(username="sitemgr", password_hash="x", display_name="Site", role="warehouse_manager", bound_warehouse="W1"))
        for r in self.db.scalars(select(LiveIssue)).all():
            r.first_seen = datetime.utcnow() - timedelta(minutes=20)
        self.db.commit()
        live_issues.scan(self.db, force=True)
        self.assertTrue(self.db.scalar(select(SystemMessage).where(SystemMessage.recipient == "sitemgr")))
        overdue = next(i for i in wj.list_issues("open", False, self.mgr, self.db) if i["category"] == "job_overdue")
        with self.assertRaises(HTTPException):
            wj.act_on_issue(overdue["id"], wj.IssueActionIn(action="resolve"), self.mgr, self.db)  # needs a note
        self.assertEqual(wj.act_on_issue(overdue["id"], wj.IssueActionIn(action="assign", owner="组长 Tom"), self.mgr, self.db)["status"], "acked")
        # Ben starts working: the idle finding closes itself
        wj.start(job["id"], self.u2, self.db)
        live_issues.scan(self.db, force=True)
        self.assertNotIn("idle", {i["category"] for i in wj.list_issues("open", False, self.mgr, self.db)})
        wj.finish(job["id"], wj.FinishIn(qty=1000, finish_job=True), self.u2, self.db)
        stats = wj.work_stats(None, None, None, self.mgr, self.db)
        self.assertEqual((stats["total"]["jobs_done"], stats["total"]["on_time_rate"], stats["total"]["qty"]), (1, 0.0, 1000.0))
        self.assertEqual(stats["operations"][0]["standard_uph"], 300)
        self.assertGreater(stats["total"]["job_hours"], 2.9)
        with self.assertRaises(HTTPException):
            wj.work_stats(None, None, None, self.u1, self.db)


    def test_team_leader_roll_call_and_crew(self):
        leader = User(username="lead", password_hash="x", display_name="Leader Tom", role="team_leader", bound_warehouse="W1")
        self.db.add(leader)
        self.db.commit()
        job = wj.create_job(wj.JobIn(warehouse_code="W1", title="TEMU 打包", planned_qty=600), leader, self.db)
        # Ben has no attendance yet: the crew start refuses him, Ann is clocked in by the leader's roll call
        r = clock.roll_call(clock.RollCallIn(warehouse_code="W1", employee_ids=[self.e1.id], clock_type="in"), leader, self.db)
        self.assertEqual([d["name"] for d in r["done"]], ["Ann"])
        ev = self.db.scalar(select(ClockEvent).where(ClockEvent.employee_id == self.e1.id))
        self.assertEqual((ev.clock_method, ev.recorded_by), ("leader", "Leader Tom"))
        people = {p["name"]: p for p in wj.site_people("W1", leader, self.db)}
        self.assertEqual((people["Ann"]["on_site"], people["Ann"]["recorded_by"], people["Ben"]["on_site"]), (True, "Leader Tom", False))
        res = wj.crew(job["id"], wj.CrewIn(action="start", employee_ids=[self.e1.id, self.e2.id]), leader, self.db)
        self.assertEqual(([d["name"] for d in res["done"]], [f["name"] for f in res["failed"]]), (["Ann"], ["Ben"]))
        self.assertEqual(res["job"]["crew_working"], 1)
        # the roll call refuses a second clock-in and times outside the 3-hour window
        self.assertEqual(len(clock.roll_call(clock.RollCallIn(warehouse_code="W1", employee_ids=[self.e1.id], clock_type="in"), leader, self.db)["failed"]), 1)
        too_early = (datetime.now(clock.OPERATIONAL_TIMEZONE) - timedelta(hours=4)).strftime("%H:%M")
        if datetime.now(clock.OPERATIONAL_TIMEZONE).hour >= 4:
            with self.assertRaises(HTTPException):
                clock.roll_call(clock.RollCallIn(warehouse_code="W1", employee_ids=[self.e2.id], clock_type="in", at=too_early), leader, self.db)
        res = wj.crew(job["id"], wj.CrewIn(action="pause", employee_ids=[self.e1.id], reason="wait_goods", qty=200), leader, self.db)
        self.assertEqual((res["job"]["status"], res["job"]["done_qty"]), ("paused", 200))
        # recording work afterwards needs attendance covering the whole period
        clock_in = self.db.scalar(select(ClockEvent).where(ClockEvent.employee_id == self.e1.id))
        local_in = datetime.now(clock.OPERATIONAL_TIMEZONE) - timedelta(minutes=50)
        if local_in.date() == datetime.now(clock.OPERATIONAL_TIMEZONE).date():
            clock_in.clock_time = local_in.strftime("%H:%M:%S")
            self.db.commit()
            start_at = (local_in + timedelta(minutes=5)).strftime("%H:%M")
            end_at = (local_in + timedelta(minutes=35)).strftime("%H:%M")
            before = (local_in - timedelta(minutes=30)).strftime("%H:%M")
            if before < start_at:
                res = wj.crew(job["id"], wj.CrewIn(action="record", employee_ids=[self.e1.id], start_at=before, end_at=end_at), leader, self.db)
                self.assertEqual(len(res["failed"]), 1)
            res = wj.crew(job["id"], wj.CrewIn(action="record", employee_ids=[self.e1.id, self.e2.id], start_at=start_at, end_at=end_at, qty=100), leader, self.db)
            self.assertEqual(([d["name"] for d in res["done"]], [f["name"] for f in res["failed"]]), (["Ann"], ["Ben"]))
            self.assertEqual(res["job"]["done_qty"], 300)
        with self.assertRaises(HTTPException):  # workers cannot run a crew
            wj.crew(job["id"], wj.CrewIn(action="start", employee_ids=[self.e1.id]), self.u2, self.db)


if __name__ == "__main__":
    unittest.main()
