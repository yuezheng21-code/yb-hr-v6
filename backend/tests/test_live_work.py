"""Live work: QR clocking, crew jobs with sessions and time limits, pay records, task-only live board.

The clock is frozen. Every production module the live-work code asks for the time (datetime.now in the
clock and job routers / services, utcnow in the job services) answers one fixed instant on one fixed
day, so the tests behave the same at 00:30 and at 14:00 Europe/Berlin. Statistics, the live board and
the problem monitor all work in operational days, so a test that plants "3 hours ago" against the
real clock changes meaning around midnight. The default instant is 14:00; set
LIVE_WORK_TEST_CLOCK=HH:MM (Europe/Berlin) to run the whole file at another time of day, e.g. 00:30.
Tests that need time to pass call self.clock.tick(...)."""
import os
import unittest
from datetime import date, datetime, time, timedelta, timezone
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine, func, select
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
from backend.services import access, live_issues
from backend.services import work_jobs as job_service

FROZEN_DAY = date(2026, 5, 12)  # a Tuesday in summer time, no DST switch on the days around it
DEFAULT_LOCAL_TIME = os.environ.get("LIVE_WORK_TEST_CLOCK", "14:00")


class FrozenClock:
    """One instant for every clock the live-work code reads. `local` is the aware Europe/Berlin time,
    `utc` the naive UTC the models store. Only now()/utcnow() are pinned; combine/strptime/min and the
    rest of datetime are inherited, so date arithmetic in the patched modules is untouched."""
    MODULES = (clock, wj, job_service, live_issues, access)

    def __init__(self, local_hhmm: str, day: date = FROZEN_DAY):
        self._patches: list = []
        self.set(local_hhmm, day)

    def set(self, local_hhmm: str, day: date = FROZEN_DAY) -> None:
        h, m = (int(x) for x in local_hhmm.split(":"))
        self.local = datetime.combine(day, time(h, m), tzinfo=clock.OPERATIONAL_TIMEZONE)

    @property
    def utc(self) -> datetime:
        return self.local.astimezone(timezone.utc).replace(tzinfo=None)

    def tick(self, **delta) -> None:
        """Let time pass (minutes=..., hours=...)."""
        self.local += timedelta(**delta)

    def start(self) -> "FrozenClock":
        frozen = self

        class _Now(datetime):
            @classmethod
            def now(cls, tz=None):
                return frozen.local.astimezone(tz) if tz else frozen.local.astimezone().replace(tzinfo=None)

            @classmethod
            def utcnow(cls):
                return frozen.utc

        for module in self.MODULES:
            patcher = mock.patch.object(module, "datetime", _Now)
            patcher.start()
            self._patches.append(patcher)
        return self

    def stop(self) -> None:
        while self._patches:
            self._patches.pop().stop()


class LiveWorkTests(unittest.TestCase):
    def setUp(self):
        self.clock = FrozenClock(DEFAULT_LOCAL_TIME).start()
        self.addCleanup(self.clock.stop)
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
        self.clock.tick(minutes=11)  # 1.6 R2: a scan within 10 minutes of the last punch is not recorded again
        self.assertEqual(self.scan(self.u1)["clock_type"], "out")
        self.e2.primary_warehouse = "W2"
        self.db.commit()
        # 0.6 / K3: never refused any more — Ben's clock-out closes his W1 shift (its state is the clock-in's), and a
        # new clock-in at W1, no longer his site, is recorded as 待归属 (before: 403 for both)
        r = self.scan(self.u2)
        self.assertEqual((r["clock_type"], r["unassigned_site"]), ("out", False))
        self.clock.tick(minutes=11)  # 1.6 R2
        r = self.scan(self.u2)
        self.assertEqual((r["clock_type"], r["unassigned_site"]), ("in", True))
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
        self.clock.tick(minutes=2)  # two minutes of work, then Ann reports and Ben pauses
        wj.progress(job["id"], wj.ProgressIn(qty=300), self.u1, self.db)
        wj.pause(job["id"], wj.PauseIn(reason="wait_goods", qty=100), self.u2, self.db)
        # pretend the job started 3 hours ago: over the time limit
        row = self.db.get(WorkJob, job["id"])
        row.started_at = self.clock.utc - timedelta(hours=3)
        self.db.commit()
        board = wj.live_board(None, self.mgr, self.db)["warehouses"]
        w1 = next(w for w in board if w["warehouse_code"] == "W1")
        self.assertEqual((w1["on_site"], w1["working"], w1["idle"], w1["risk"]["overdue"]), (2, 1, 1, 1))
        self.assertNotIn("members", w1["jobs"][0])  # big screen: no names
        self.assertEqual(w1["jobs"][0]["done_qty"], 400)
        self.assertEqual((len(w1["pulse"]), w1["pulse"][-1], max(w1["pulse"])), (wj.PULSE_SLOTS, 2, 2))  # both worked in the last 10 minutes
        # clocking out ends the open session
        self.clock.tick(minutes=11)  # 1.6 R2: a scan within 10 minutes of the last punch is not recorded again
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

    def test_a_job_with_an_operation_type_is_counted_in_the_unit_of_that_type(self):
        """Patrol 2026-11-20: a job "卸柜, 1200 箱" on a type counted in containers became a work record of 1200
        containers. The work record has no unit of its own, so the job may not have another one."""
        per_container = OperationType(code="UNLOADC", name="卸柜 40GP/HC", unit="柜", standard_uph=0.08, is_active=True)
        self.db.add(per_container)
        self.db.commit()
        with self.assertRaises(HTTPException) as refused:
            wj.create_job(wj.JobIn(warehouse_code="W1", operation_type_id=per_container.id, planned_qty=1200, unit="箱",
                                   employee_ids=[self.e1.id]), self.mgr, self.db)
        self.assertEqual((refused.exception.status_code, refused.exception.detail),
                         (400, "单位和作业类型的计数单位不一致：选了作业类型，数量就按它的单位报"))
        self.assertEqual(self.db.scalar(select(func.count(WorkJob.id))), 0)
        # the type's own unit, no unit at all, and any unit without a type are fine
        same = wj.create_job(wj.JobIn(warehouse_code="W1", operation_type_id=per_container.id, planned_qty=1, unit=" 柜 ",
                                      employee_ids=[self.e1.id]), self.mgr, self.db)
        none = wj.create_job(wj.JobIn(warehouse_code="W1", operation_type_id=per_container.id, planned_qty=1), self.mgr, self.db)
        free = wj.create_job(wj.JobIn(warehouse_code="W1", title="整理库位", planned_qty=30, unit="托"), self.mgr, self.db)
        self.assertEqual((self.db.get(WorkJob, none["id"]).unit, self.db.get(WorkJob, free["id"]).unit), ("柜", "托"))
        # a job from before the check: its record is written, and marked for whoever approves it
        old = self.db.get(WorkJob, same["id"])
        old.unit = "箱"
        self.db.commit()
        self.scan(self.u1)
        wj.start(old.id, self.u1, self.db)
        self.clock.tick(minutes=30)
        wj.finish(old.id, wj.FinishIn(qty=1200, finish_job=True), self.u1, self.db)
        log = self.db.scalar(select(OperationLog).where(OperationLog.employee_id == self.e1.id))
        self.assertEqual((log.qty, log.status, log.match_issue), (1200, "pending", wj.UNIT_MISMATCH_NOTE))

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

    def test_wms_job_at_a_site_with_several_customers_gets_the_package_its_client_names(self):
        """Regression (r7e, AÜG separation / team leader scope): ingest stopped linking pushed jobs at all, so at a site
        with TEMU's AÜG package (Ann placed) and another customer's Werkvertrag package (Ben placed) TEMU's pushed job was
        unlinked: Ben saw it in my_jobs and started it, TEMU's team leader neither listed it nor could run or 更正 it
        (403 这个任务不属于你负责的工作包). At a site with packages of several customers a new job gets the package its
        client (the operation type's, else the source's) names when exactly one is valid and active that day, marked
        automatic; without a client, with a client that names no package or with a paused one besides, it stays
        unlinked (never a guess). A push never moves an existing job's link."""
        from backend.models.domain import StaffScopeAssignment
        from backend.models.operation import IngestSource
        from backend.routers.operations import _hash_key
        src = IngestSource(name="Segen WMS", system="wms", key_prefix="k", key_hash=_hash_key("wms-key-123"),
                           default_warehouse="W1", default_client="Kunde WP-TEMU", enabled=True, scopes="ops:write")
        self.db.add(src)
        temu = self._package("WP-TEMU", "W1", [self.e1.id])     # Ann on TEMU's AÜG package
        other = self._package("WP-OTHER", "W1", [self.e2.id])   # Ben on another customer's Werkvertrag package
        temu.delivery_model, temu.status, other.status = "aueg", "active", "active"
        leader = User(username="lead", password_hash="x", display_name="TEMU Leader", role="team_leader")
        self.db.add(leader)
        self.db.flush()
        self.db.add(StaffScopeAssignment(user_id=leader.id, staff_role="team_leader", scope_type="work_package", work_package_id=temu.id,
                                         effective_from=date(2026, 1, 1), status="active", granted_by_user_id=self.mgr.id))
        self.op.client = None
        self.db.commit()
        refs = iter(range(1, 100))

        def push(**extra):
            """A new WMS job pushed now."""
            ref = f"wms:W1:wave:{next(refs)}"
            row = {"external_ref": ref, "title": "TEMU 出库", "unit": "件", **extra}
            self.assertEqual(wj.ingest_jobs({"jobs": [row]}, "wms-key-123", self.db)["created"], 1)
            return self.db.scalar(select(WorkJob).where(WorkJob.external_ref == ref))

        job = push()
        self.assertEqual((job.work_package_id, job.package_auto, job.client), (temu.id, True, "Kunde WP-TEMU"))
        self.scan(self.u2)   # Ben is on site, placed only on the other customer's package
        self.assertNotIn(job.id, [j["id"] for j in wj.my_jobs(self.u2, self.db)["jobs"]])
        with self.assertRaises(HTTPException) as ctx:
            wj.start(job.id, self.u2, self.db)
        self.assertEqual((ctx.exception.status_code, ctx.exception.detail), (403, "这个任务属于别的客户合同，你没有派驻在这里"))
        with self.assertRaises(HTTPException) as ctx:
            wj.assign(job.id, wj.AssignIn(employee_ids=[self.e2.id]), self.mgr, self.db)
        self.assertEqual(ctx.exception.status_code, 400)
        # TEMU's team leader lists it and runs it with Ann
        self.assertEqual([j["id"] for j in wj.list_jobs("W1", "active", 1, leader, self.db)], [job.id])
        clock.roll_call(clock.RollCallIn(warehouse_code="W1", employee_ids=[self.e1.id], clock_type="in"), leader, self.db)
        out = wj.crew(job.id, wj.CrewIn(action="start", employee_ids=[self.e1.id]), leader, self.db)
        self.assertEqual(([d["name"] for d in out["done"]], out["failed"]), (["Ann"], []))
        # the client names the other customer → its package; no client / a client that names nobody → not linked
        for client, expected in (("Kunde WP-OTHER", other.id), (None, None), ("Unbekannt GmbH", None)):
            src.default_client = client
            self.db.commit()
            j = push()
            self.assertEqual((j.work_package_id, j.package_auto, j.client), (expected, expected is not None, client), client)
        # the operation type's client wins over the source's
        self.op.client = "Kunde WP-TEMU"
        self.db.commit()
        self.assertEqual(push(op_code=self.op.code).work_package_id, temu.id)
        # a paused TEMU package valid besides the active one: ambiguous, not linked; an existing job keeps its link
        paused = self._package("WP-TEMU-B", "W1", [])
        paused.customer_id, paused.status = temu.customer_id, "paused"
        self.db.commit()
        self.assertIsNone(push(op_code=self.op.code).work_package_id)
        wj.ingest_jobs({"jobs": [{"external_ref": job.external_ref, "title": "TEMU 出库 改", "unit": "件", "done_qty": 5}]}, "wms-key-123", self.db)
        self.db.refresh(job)
        self.assertEqual((job.work_package_id, job.package_auto), (temu.id, True))

    def test_package_auto_column_works_on_databases_from_either_schema(self):
        """Regression (r7e, deployment): b2b9083's create_all made work_jobs.package_auto BOOLEAN NOT NULL without a
        default; the next model dropped the column, so every WorkJob insert there failed (NOT NULL constraint failed:
        work_jobs.package_auto). The column is back, nullable with default False (model, SQLite and PostgreSQL migration
        lists): inserts work on a database with that NOT NULL column, the SQLite migration adds a missing column, and a
        new database gets a nullable one."""
        import inspect as pyinspect
        import re
        from sqlalchemy import inspect as sa_inspect, text
        from sqlalchemy.schema import CreateTable
        from backend import database
        ddl = str(CreateTable(WorkJob.__table__).compile(self.engine))
        self.assertIn("package_auto", ddl)
        cols = {c["name"]: c for c in sa_inspect(self.engine).get_columns("work_jobs")}
        self.assertTrue(cols["package_auto"]["nullable"])
        # a database created from b2b9083: NOT NULL without default
        legacy = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        with legacy.begin() as conn:
            conn.execute(text(re.sub(r"package_auto BOOLEAN[^,]*", "package_auto BOOLEAN NOT NULL", ddl)))
        self.assertFalse({c["name"]: c for c in sa_inspect(legacy).get_columns("work_jobs")}["package_auto"]["nullable"])
        db = sessionmaker(bind=legacy)()
        db.add(WorkJob(job_no="X1", warehouse_code="W1", title="t", status="open", source="manual"))
        db.commit()
        self.assertEqual(db.scalar(select(WorkJob.package_auto)), False)
        db.close()
        # a database created from ffd9278 (no column): the SQLite migration list adds it with a default
        old = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        with old.begin() as conn:
            conn.execute(text("CREATE TABLE work_jobs (id INTEGER PRIMARY KEY, job_no VARCHAR(30))"))
            conn.execute(text("INSERT INTO work_jobs (id, job_no) VALUES (1, 'OLD')"))
        with mock.patch.object(database, "engine", old), mock.patch.object(database, "_is_sqlite", True):
            database._migrate_schema()
        with old.connect() as conn:
            self.assertEqual(conn.execute(text("SELECT package_auto FROM work_jobs")).scalar(), 0)
        self.assertIn('_add_column_if_missing(conn, "work_jobs", "package_auto", "BOOLEAN DEFAULT FALSE")', pyinspect.getsource(database._migrate_schema))


    def _wms_source(self, client=None):
        from backend.models.operation import IngestSource
        from backend.routers.operations import _hash_key
        self.db.add(IngestSource(name="Segen WMS", system="wms", key_prefix="k", key_hash=_hash_key("wms-key-123"),
                                 default_warehouse="W1", default_client=client, enabled=True, scopes="ops:write"))
        self.db.commit()

    def test_wms_job_at_a_site_with_one_package_stays_open_to_site_staff(self):
        """Regression: at a site with one active package every pushed WMS job got that package, so my_jobs / start /
        assign then required a placement (驻场编制) on it: the job was hidden from Ann, start answered 403 and assigning
        Ben 400 — site staff the warehouse assigns without a placement were locked out. The SLA month counts unlinked
        jobs for a site's only package anyway, so the job is not linked there (also when the source names the client)."""
        self._wms_source("Kunde WP-A")
        self._package("WP-A", "W1", []).status = "active"   # nobody is placed on it
        self.db.commit()
        wj.ingest_jobs({"jobs": [{"external_ref": "wms:W1:transload:7", "title": "卸柜", "planned_qty": 900, "unit": "箱"}]},
                       "wms-key-123", self.db)
        row = self.db.scalar(select(WorkJob).where(WorkJob.external_ref == "wms:W1:transload:7"))
        self.assertIsNone(row.work_package_id)
        self.scan(self.u1)
        self.assertIn(row.id, [j["id"] for j in wj.my_jobs(self.u1, self.db)["jobs"]])
        self.assertEqual(wj.start(row.id, self.u1, self.db)["status"], "in_progress")
        self.assertIn("Ben", [m["name"] for m in wj.assign(row.id, wj.AssignIn(employee_ids=[self.e2.id]), self.mgr, self.db)["members"]])

    def test_finishing_moves_an_automatic_package_link_to_the_package_valid_that_day(self):
        """Regression (r7e): with ingest linking restored at sites with several customers, the link is the package valid
        on the push day but a quantity job counts on the day it finishes. Pushed on the last day of a contract year and
        finished the next morning, finishing re-resolves an automatic link for the finish day (audit
        work_job_auto_relinked): the customer's one package valid then, or none (unlinked, attributed by client and day)
        when the customer has no package that day. The link stays when someone on the job is not placed on the new
        package (AÜG separation, audit work_job_auto_relink_skipped); a link made by hand never moves."""
        from backend.models.audit_log import AuditLog
        self._wms_source("Kunde WP-A")
        old = self._package("WP-A", "W1", [self.e1.id, self.e2.id])   # this contract year ends today
        new = self._package("WP-A-2027", "W1", [self.e1.id])           # the same customer's next year: only Ann is placed
        other = self._package("WP-C", "W1", [])                        # another customer at the site, also ends today
        new.customer_id = old.customer_id
        old.effective_until, new.effective_from, other.effective_until = FROZEN_DAY, FROZEN_DAY + timedelta(days=1), FROZEN_DAY
        old.status = new.status = other.status = "active"
        self.op.client = "Kunde WP-C"
        self.db.commit()
        refs = ("wms:W1:unload:1", "wms:W1:unload:2")
        wj.ingest_jobs({"jobs": [{"external_ref": r, "title": "卸柜", "unit": "箱", "planned_qty": 300} for r in refs]
                        + [{"external_ref": "wms:W1:c:1", "op_code": self.op.code, "title": "WP-C 卸柜", "unit": "箱"}]}, "wms-key-123", self.db)
        ann_job, ben_job, c_job = (self.db.scalar(select(WorkJob).where(WorkJob.external_ref == r)) for r in (*refs, "wms:W1:c:1"))
        self.assertEqual([(j.work_package_id, j.package_auto) for j in (ann_job, ben_job, c_job)], [(old.id, True), (old.id, True), (other.id, True)])
        manual = wj.create_job(wj.JobIn(warehouse_code="W1", title="卸柜 手工", work_package_id=old.id), self.mgr, self.db)
        self.scan(self.u1)
        self.scan(self.u2)
        wj.start(ann_job.id, self.u1, self.db)
        wj.start(ben_job.id, self.u2, self.db)
        self.clock.set("06:00", FROZEN_DAY + timedelta(days=1))   # the night shift ends in the new contract year
        wj.ingest_jobs({"jobs": [{"external_ref": r, "title": "卸柜", "unit": "箱", "done_qty": 300, "status": "done"} for r in (refs[0], "wms:W1:c:1")]},
                       "wms-key-123", self.db)
        wj.finish(ben_job.id, wj.FinishIn(finish_job=True), self.u2, self.db)
        wj.close_job(manual["id"], self.mgr, self.db)
        for j in (ann_job, ben_job, c_job):
            self.db.refresh(j)
        self.assertEqual((ann_job.status, ann_job.work_package_id, ann_job.package_auto), ("done", new.id, True))
        self.assertEqual((ben_job.status, ben_job.work_package_id), ("done", old.id))   # Ben is not placed on WP-A-2027
        self.assertEqual((c_job.status, c_job.work_package_id, c_job.package_auto, c_job.client), ("done", None, False, "Kunde WP-C"))
        self.assertEqual((self.db.get(WorkJob, manual["id"]).work_package_id, self.db.get(WorkJob, manual["id"]).package_auto), (old.id, False))
        audit = {a.target_id: a for a in self.db.scalars(select(AuditLog).where(AuditLog.target_table == "work_jobs")).all()}
        self.assertEqual(audit[str(ann_job.id)].action, "work_job_auto_relinked")
        self.assertIn("WP-A → WP-A-2027", audit[str(ann_job.id)].detail)
        self.assertEqual(audit[str(ben_job.id)].action, "work_job_auto_relink_skipped")
        self.assertIn("Ben 没有派驻到 WP-A-2027", audit[str(ben_job.id)].detail)
        self.assertIn("WP-C → —", audit[str(c_job.id)].detail)
        self.assertNotIn(str(manual["id"]), audit)

    def test_correct_unlinks_a_package_but_never_for_a_team_leader(self):
        """Regression (r7e): 更正 could only move a job to another package valid on its finish day, never unlink it, so an
        hours job linked by hand across a contract-year rollover kept one month blocked for good. work_package_id sent as
        null unlinks it (the job keeps its customer: an empty client becomes the package's customer); leaving the field
        out changes nothing; a team leader is refused (403) — the job would leave their packages."""
        from backend.models.domain import StaffScopeAssignment
        pa = self._package("WP-A", "W1", [self.e1.id])
        pa.status = "active"
        leader = User(username="lead", password_hash="x", display_name="Leader", role="team_leader")
        self.db.add(leader)
        self.db.flush()
        self.db.add(StaffScopeAssignment(user_id=leader.id, staff_role="team_leader", scope_type="work_package", work_package_id=pa.id,
                                         effective_from=date(2026, 1, 1), status="active", granted_by_user_id=self.mgr.id))
        self.db.commit()
        job = wj.create_job(wj.JobIn(warehouse_code="W1", title="卸柜", work_package_id=pa.id, employee_ids=[self.e1.id]), self.mgr, self.db)
        self.assertEqual(wj.correct_job(job["id"], wj.CorrectIn(reason="改名", title="卸柜 2"), self.mgr, self.db)["job"]["work_package_id"], pa.id)
        with self.assertRaises(HTTPException) as ctx:
            wj.correct_job(job["id"], wj.CorrectIn(reason="取消挂接", work_package_id=None), leader, self.db)
        self.assertEqual(ctx.exception.status_code, 403)
        self.assertIn("组长不能取消任务的工作包", ctx.exception.detail)
        self.assertEqual(self.db.get(WorkJob, job["id"]).work_package_id, pa.id)
        # an OPEN job keeps its package: unlinking it would let people not placed on WP-A work it (AÜG separation)
        with self.assertRaises(HTTPException) as ctx:
            wj.correct_job(job["id"], wj.CorrectIn.model_validate({"reason": "取消挂接", "work_package_id": None}), self.mgr, self.db)
        self.assertEqual(ctx.exception.status_code, 409)
        with self.assertRaises(HTTPException):  # Ben (not placed on WP-A) still cannot be put on it
            wj.assign(job["id"], wj.AssignIn(employee_ids=[self.e2.id]), self.mgr, self.db)
        row = self.db.get(WorkJob, job["id"])
        row.status, row.finished_at = "done", datetime.utcnow()
        row.client = "Kunde WP-B"  # a label naming ANOTHER customer must not carry the volume away on unlink
        self.db.commit()
        out = wj.correct_job(job["id"], wj.CorrectIn.model_validate({"reason": "取消挂接", "work_package_id": None}), self.mgr, self.db)
        self.assertEqual(out["changes"], ["工作包 WP-A → —（取消挂接，按客户和日期归属）", "客户 Kunde WP-B → Kunde WP-A"])
        row = self.db.get(WorkJob, job["id"])
        self.assertEqual((row.work_package_id, row.package_auto, row.client), (None, False, "Kunde WP-A"))

    def test_correcting_the_package_checks_the_placement_of_everyone_on_the_job(self):
        """Regression (AÜG separation): 更正 linked a job to a package without checking that its workers are placed on
        it, as create / assign / crew do: a job worked by unplaced Ann was moved onto WP-B and her pay record rebuilt on
        WP-B without a placement. Refused now; with Ann placed on the job's day it is accepted, also days later after
        that placement has ended."""
        from backend.models.domain import WorkAssignment
        pb = self._package("WP-B", "W1", [])   # nobody is placed on it
        pb.status = "active"
        self.db.commit()
        with self.assertRaises(HTTPException) as ctx:
            wj.create_job(wj.JobIn(warehouse_code="W1", operation_type_id=self.op.id, title="卸柜", employee_ids=[self.e1.id],
                                   work_package_id=pb.id), self.mgr, self.db)
        self.assertEqual(ctx.exception.status_code, 400)
        job = wj.create_job(wj.JobIn(warehouse_code="W1", operation_type_id=self.op.id, title="卸柜", employee_ids=[self.e1.id]), self.mgr, self.db)
        self.scan(self.u1)
        wj.start(job["id"], self.u1, self.db)
        self.clock.tick(minutes=30)
        wj.close_job(job["id"], self.mgr, self.db)
        with self.assertRaises(HTTPException) as ctx:
            wj.correct_job(job["id"], wj.CorrectIn(reason="挂工作包", work_package_id=pb.id), self.mgr, self.db)
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("Ann 没有派驻", ctx.exception.detail)
        log = self.db.scalar(select(OperationLog).where(OperationLog.source == "work_job"))
        self.assertEqual((self.db.get(WorkJob, job["id"]).work_package_id, log.work_package_id), (None, None))
        # placed on WP-B on the job's day; corrected three days later, after the placement has ended
        self.db.add(WorkAssignment(employee_id=self.e1.id, work_package_id=pb.id, warehouse_code="W1", effective_from=FROZEN_DAY - timedelta(days=30),
                                   effective_until=FROZEN_DAY, status="completed"))
        self.db.commit()
        self.clock.set("10:00", FROZEN_DAY + timedelta(days=3))
        out = wj.correct_job(job["id"], wj.CorrectIn(reason="挂工作包", work_package_id=pb.id), self.mgr, self.db)
        self.assertEqual(out["changes"], ["工作包 — → WP-B"])
        self.assertEqual(self.db.get(WorkJob, job["id"]).work_package_id, pb.id)

    def _problem_monitor_scenario(self) -> dict:
        """A job 3 hours into its 120-minute limit, Ben on site for 40 minutes without a job: findings, escalation,
        acknowledgement, then the job is finished. Since 1.9 being on site without a job is no finding (no person-level
        activity monitoring), and a non-blocking problem such as an overdue job goes to the 收班清单: it is escalated to
        the site leads after two days, not after 15 minutes. Returns today's statistics; what they
        say about the job hours depends on the time of day, so the caller asserts that part."""
        from backend.models.message import SystemMessage
        from backend.models.work_job import LiveIssue
        job = wj.create_job(wj.JobIn(warehouse_code="W1", operation_type_id=self.op.id, planned_qty=1000,
                                     employee_ids=[self.e1.id]), self.mgr, self.db)
        self.scan(self.u1)
        self.scan(self.u2)
        wj.start(job["id"], self.u1, self.db)
        row = self.db.get(WorkJob, job["id"])
        row.started_at = self.clock.utc - timedelta(hours=3)  # past its 120-minute limit
        self.db.scalar(select(WorkSession).where(WorkSession.employee_id == self.e1.id)).started_at = row.started_at
        # Ben clocked in 40 minutes ago and has not started anything (shortly after midnight that is yesterday's date)
        idle_since = self.clock.local - timedelta(minutes=40)
        idle_clock = self.db.scalar(select(ClockEvent).where(ClockEvent.employee_id == self.e2.id))
        idle_clock.work_date, idle_clock.clock_time = idle_since.date(), idle_since.strftime("%H:%M:%S")
        self.db.commit()
        live_issues.scan(self.db, force=True)
        issues = {i["category"]: i for i in wj.list_issues("open", False, self.mgr, self.db)}
        self.assertEqual(issues["job_overdue"]["severity"], "bad")
        self.assertNotIn("idle", issues)  # 1.9: no person-level activity finding
        self.assertEqual(issues["job_overdue"]["tier"], "shift_end")
        # nobody reacts for 20 minutes → still nothing pushed (shift-end tier); two days later → the site manager
        self.db.add(User(username="sitemgr", password_hash="x", display_name="Site", role="warehouse_manager", bound_warehouse="W1"))
        for r in self.db.scalars(select(LiveIssue)).all():
            r.first_seen = self.clock.utc - timedelta(minutes=20)
        self.db.commit()
        live_issues.scan(self.db, force=True)
        self.assertIsNone(self.db.scalar(select(SystemMessage).where(SystemMessage.recipient == "sitemgr")))
        for r in self.db.scalars(select(LiveIssue)).all():
            r.first_seen = self.clock.utc - timedelta(days=2, minutes=1)
        self.db.commit()
        live_issues.scan(self.db, force=True)
        self.assertTrue(self.db.scalar(select(SystemMessage).where(SystemMessage.recipient == "sitemgr")))
        overdue = next(i for i in wj.list_issues("open", False, self.mgr, self.db) if i["category"] == "job_overdue")
        with self.assertRaises(HTTPException):
            wj.act_on_issue(overdue["id"], wj.IssueActionIn(action="resolve"), self.mgr, self.db)  # needs a note
        self.assertEqual(wj.act_on_issue(overdue["id"], wj.IssueActionIn(action="assign", owner="组长 Tom"), self.mgr, self.db)["status"], "acked")
        wj.start(job["id"], self.u2, self.db)
        wj.finish(job["id"], wj.FinishIn(qty=1000, finish_job=True), self.u2, self.db)
        stats = wj.work_stats(None, None, None, self.mgr, self.db)
        self.assertEqual((stats["total"]["jobs_done"], stats["total"]["on_time_rate"], stats["total"]["qty"]), (1, 0.0, 1000.0))
        self.assertEqual(stats["operations"][0]["standard_uph"], 300)
        with self.assertRaises(HTTPException):
            wj.work_stats(None, None, None, self.u1, self.db)
        return stats

    # ── 1.9 alert tiers; no person-level activity monitoring ────────────────────────────────────────────────────

    def _clocked_in(self, emp, hours_ago: float, warehouse="W1"):
        since = self.clock.local - timedelta(hours=hours_ago)
        self.db.add(ClockEvent(employee_id=emp.id, emp_name=emp.name, warehouse_code=warehouse,
                               clock_type="in", work_date=since.date(), clock_time=since.strftime("%H:%M:%S"), clock_method="tablet"))
        self.db.commit()

    def test_p1_9_no_idle_finding_and_old_idle_rows_are_deleted(self):
        from backend.models.work_job import LiveIssue
        self.clock.set("14:00")
        wj.create_job(wj.JobIn(warehouse_code="W1", operation_type_id=self.op.id, planned_qty=10, employee_ids=[self.e1.id]), self.mgr, self.db)
        self._clocked_in(self.e2, 1)  # on site an hour, no job
        self.db.add(LiveIssue(key="idle:1:0900", category="idle", severity="warn", warehouse_code="W1", title="在岗未作业",
                              detail="已 40 分钟没有开工任何任务", person="Ben", employee_id=self.e2.id, status="auto_closed",
                              first_seen=self.clock.utc - timedelta(days=3), last_seen=self.clock.utc - timedelta(days=3)))
        self.db.commit()
        live_issues.scan(self.db, force=True)
        self.assertEqual(self.db.scalar(select(func.count(LiveIssue.id)).where(LiveIssue.category == "idle")), 0)
        cats = {r.category for r in self.db.scalars(select(LiveIssue)).all()}
        self.assertNotIn("idle", cats)
        self.assertNotIn("idle", live_issues.CATEGORY_LABELS)

    def test_p1_9_the_ten_hour_limit_is_realtime_and_escalates_within_the_shift(self):
        from backend.models.message import SystemMessage
        from backend.models.work_job import LiveIssue
        self.clock.set("18:00")
        self._clocked_in(self.e1, 10.2)
        self.db.add(User(username="sitemgr", password_hash="x", display_name="Site", role="warehouse_manager", bound_warehouse="W1"))
        self.db.commit()
        live_issues.scan(self.db, force=True)
        row = self.db.scalar(select(LiveIssue).where(LiveIssue.category == "long_shift_limit"))
        self.assertEqual((row.severity, live_issues.tier_of(row.category)), ("bad", "realtime"))
        row.first_seen = self.clock.utc - timedelta(minutes=16)
        self.db.commit()
        live_issues.scan(self.db, force=True)
        self.assertTrue(self.db.scalar(select(SystemMessage).where(SystemMessage.recipient == "sitemgr")))

    def test_p1_9_near_the_limit_and_no_break_are_shift_end_and_not_pushed_within_the_shift(self):
        from backend.models.message import SystemMessage
        from backend.models.work_job import LiveIssue
        self.clock.set("18:00")
        self._clocked_in(self.e1, 9.7)
        self.db.add(User(username="sitemgr", password_hash="x", display_name="Site", role="warehouse_manager", bound_warehouse="W1"))
        self.db.commit()
        live_issues.scan(self.db, force=True)
        rows = {r.category: r for r in self.db.scalars(select(LiveIssue)).all()}
        self.assertIn("long_shift", rows)
        self.assertIn("no_break", rows)
        for r in rows.values():
            self.assertEqual(live_issues.tier_of(r.category), "shift_end")
            r.first_seen = self.clock.utc - timedelta(hours=5)
        self.db.commit()
        live_issues.scan(self.db, force=True)
        self.assertIsNone(self.db.scalar(select(SystemMessage).where(SystemMessage.recipient == "sitemgr")))

    def test_p1_9_no_break_and_arrived_without_job_are_off_at_a_wms_warehouse(self):
        from backend.models.work_job import LiveIssue
        self.clock.set("18:00")
        w1 = self.db.scalar(select(Warehouse).where(Warehouse.code == "W1"))
        w1.wms_mode = "hub"
        self.db.commit()
        self._clocked_in(self.e1, 7)
        live_issues.scan(self.db, force=True)
        self.assertNotIn("no_break", {r.category for r in self.db.scalars(select(LiveIssue)).all()})
        board = {w["warehouse_code"]: w for w in wj.live_board(None, self.mgr, self.db)["warehouses"]}
        self.assertIsNone(board["W1"]["idle"])  # people work in the WMS: HR does not count them as unassigned
        self.assertEqual(board["W1"]["on_site"], 1)

    def test_p1_9_weekly_report_has_counts_and_no_names(self):
        from backend.models.work_job import LiveIssue
        self.clock.set("18:00")
        self._clocked_in(self.e1, 10.2)
        live_issues.scan(self.db, force=True)
        self.db.scalar(select(LiveIssue)).first_seen = self.clock.utc - timedelta(days=2)
        self.db.commit()
        rows = wj.weekly_issues(8, self.mgr, self.db)
        self.assertTrue(rows)
        row = next(r for r in rows if r["category"] == "long_shift_limit")
        self.assertEqual((row["count"], row["open_over_a_day"], row["tier"], row["warehouse_code"]), (1, 1, "realtime", "W1"))
        text = repr(rows)
        self.assertNotIn("Ann", text)
        self.assertNotIn("employee_id", text)
        with self.assertRaises(HTTPException):
            wj.weekly_issues(8, self.u1, self.db)

    def test_problem_monitor_rules_escalation_and_stats(self):
        self.clock.set("14:00")
        stats = self._problem_monitor_scenario()
        # 11:00–14:00: the whole job falls on today's operational day
        self.assertGreater(stats["total"]["job_hours"], 2.9)
        self.assertEqual([(d["day"], d["job_hours"], d["jobs_done"]) for d in stats["days"]], [(FROZEN_DAY.isoformat(), 3.0, 1)])

    def test_problem_monitor_stats_clip_job_hours_to_the_operational_day_at_midnight(self):
        """At 00:30 the same job ran 21:30–00:30: today's statistics count only the half hour since
        midnight; yesterday and today together give the whole three hours, on yesterday's line."""
        self.clock.set("00:30")
        stats = self._problem_monitor_scenario()
        self.assertEqual(stats["total"]["job_hours"], 0.5)
        yesterday = FROZEN_DAY - timedelta(days=1)
        both = wj.work_stats(yesterday, FROZEN_DAY, None, self.mgr, self.db)
        self.assertGreater(both["total"]["job_hours"], 2.9)
        days = {d["day"]: d for d in both["days"]}
        self.assertEqual((days[yesterday.isoformat()]["job_hours"], days[yesterday.isoformat()]["jobs_done"]), (3.0, 0))
        self.assertEqual((days[FROZEN_DAY.isoformat()]["job_hours"], days[FROZEN_DAY.isoformat()]["jobs_done"]), (0.0, 1))

    def test_frozen_clock_pins_every_clock_source(self):
        """Guard for the seam the tests above rely on: the clock router, the job router and services and
        the access service all read the frozen instant (if a module ever reads the real clock again, the
        midnight test above becomes time-dependent without saying so)."""
        self.clock.set("00:30")
        self.assertEqual(clock.datetime.now(clock.OPERATIONAL_TIMEZONE), self.clock.local)
        self.assertEqual((wj.utcnow(), live_issues.utcnow(), job_service.utcnow()), (self.clock.utc,) * 3)
        self.assertEqual(wj.datetime.now(clock.OPERATIONAL_TIMEZONE).date(), FROZEN_DAY)
        self.assertEqual(access.business_date(), FROZEN_DAY)
        self.assertEqual(self.clock.utc, datetime(2026, 5, 11, 22, 30))  # CEST is UTC+2: 00:30 local is still yesterday in UTC
        self.clock.tick(minutes=90)
        self.assertEqual(clock.datetime.now(clock.OPERATIONAL_TIMEZONE).strftime("%H:%M"), "02:00")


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
        self.clock.tick(minutes=3)  # 1.6 R1: within 2 minutes the same clock-in is the same punch, not a refusal
        self.assertEqual(len(clock.roll_call(clock.RollCallIn(warehouse_code="W1", employee_ids=[self.e1.id], clock_type="in"), leader, self.db)["failed"]), 1)
        # (the window is day-bound: these two checks only apply when the frozen time of day leaves room for them)
        too_early = (self.clock.local - timedelta(hours=4)).strftime("%H:%M")
        if self.clock.local.hour >= 4:
            with self.assertRaises(HTTPException):
                clock.roll_call(clock.RollCallIn(warehouse_code="W1", employee_ids=[self.e2.id], clock_type="in", at=too_early), leader, self.db)
        res = wj.crew(job["id"], wj.CrewIn(action="pause", employee_ids=[self.e1.id], reason="wait_goods", qty=200), leader, self.db)
        self.assertEqual((res["job"]["status"], res["job"]["done_qty"]), ("paused", 200))
        # recording work afterwards needs attendance covering the whole period
        clock_in = self.db.scalar(select(ClockEvent).where(ClockEvent.employee_id == self.e1.id))
        local_in = self.clock.local - timedelta(minutes=50)
        if local_in.date() == self.clock.local.date():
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


    def test_site_tablet_live_code_badge_clock_and_crew_quantity(self):
        live = clock.kiosk_qr("W1", self.mgr, self.db)["token"]
        self.assertEqual(live.count("."), 2)
        r = clock.qr_punch(clock.QrPunchIn(token=live), self.u1, self.db)  # a phone scans the tablet
        self.assertEqual(r["clock_type"], "in")
        base, ts, sig = live.split(".")
        with self.assertRaises(HTTPException):  # forged
            clock.qr_punch(clock.QrPunchIn(token=f"{base}.{ts}.{'0' * 16}"), self.u2, self.db)
        old = int(ts) - clock.LIVE_QR_SECONDS - 5
        with self.assertRaises(HTTPException):  # a forwarded photo is too old by the time it is used
            clock.qr_punch(clock.QrPunchIn(token=f"{base}.{old}.{clock._live_sig(base, old)}"), self.u2, self.db)
        # Ben has no phone: his printed badge at the tablet clocks him in
        from backend.routers import badges
        with self.assertRaises(HTTPException):  # no badge issued yet; his employee number is not a badge
            clock.kiosk_badge(clock.KioskBadgeIn(warehouse_code="W1", badge="E2"), self.mgr, self.db)
        ben_card = badges.print_cards(badges.CardsIn(employee_ids=[self.e2.id]), self.mgr, self.db)[0]
        b = clock.kiosk_badge(clock.KioskBadgeIn(warehouse_code="W1", badge="SYB:" + ben_card["badge_code"]), self.mgr, self.db)
        self.assertEqual((b["name"], b["clock_type"]), ("Ben", "in"))
        ev = self.db.scalar(select(ClockEvent).where(ClockEvent.employee_id == self.e2.id))
        self.assertEqual(ev.clock_method, "kiosk")
        with self.assertRaises(HTTPException):
            clock.kiosk_badge(clock.KioskBadgeIn(warehouse_code="W1", badge="NOPE"), self.mgr, self.db)
        with self.assertRaises(HTTPException):  # a worker account cannot run the tablet
            clock.kiosk_qr("W1", self.u1, self.db)
        job = wj.create_job(wj.JobIn(warehouse_code="W1", operation_type_id=self.op.id, planned_qty=100), self.mgr, self.db)
        wj.crew(job["id"], wj.CrewIn(action="start", employee_ids=[self.e1.id, self.e2.id]), self.mgr, self.db)
        res = wj.crew(job["id"], wj.CrewIn(action="qty", employee_ids=[self.e1.id], qty=30), self.mgr, self.db)
        self.assertEqual((res["job"]["done_qty"], res["job"]["crew_working"]), (30, 2))  # reporting keeps them working
        res = wj.crew(job["id"], wj.CrewIn(action="finish", employee_ids=[self.e2.id], qty=20), self.mgr, self.db)
        self.assertEqual((res["job"]["done_qty"], res["job"]["crew_working"]), (50, 1))
        with self.assertRaises(HTTPException):
            wj.crew(job["id"], wj.CrewIn(action="qty", employee_ids=[self.e1.id]), self.mgr, self.db)

    def test_corrections_with_reason_rebuild_pay_records(self):
        from backend.models.audit_log import AuditLog
        self.scan(self.u1)
        self.scan(self.u2)
        job = wj.create_job(wj.JobIn(warehouse_code="W1", operation_type_id=self.op.id, planned_qty=100), self.mgr, self.db)
        wj.crew(job["id"], wj.CrewIn(action="start", employee_ids=[self.e1.id, self.e2.id]), self.mgr, self.db)
        wj.crew(job["id"], wj.CrewIn(action="qty", employee_ids=[self.e1.id, self.e2.id], qty=80), self.mgr, self.db)
        self.clock.tick(hours=1)  # both work an hour, so an unreported remainder is shared equally by hours
        wj.close_job(job["id"], self.mgr, self.db)
        logs = {l.employee_id: l for l in self.db.scalars(select(OperationLog)).all()}
        self.assertEqual((logs[self.e1.id].qty, logs[self.e2.id].qty), (40, 40))
        sessions = wj.job_sessions(job["id"], self.mgr, self.db)
        ben = next(s for s in sessions if s["employee_id"] == self.e2.id)
        from pydantic import ValidationError
        with self.assertRaises(ValidationError):  # a reason is required
            wj.CorrectIn(reason="", done_qty=1)
        r = wj.correct_job(job["id"], wj.CorrectIn(reason="Ben 实际只做了 10 箱", done_qty=90,
                                                   sessions=[wj.SessionFix(id=ben["id"], qty=10)]), self.mgr, self.db)
        self.assertEqual(r["job"]["done_qty"], 90)
        logs = {l.employee_id: l for l in self.db.scalars(select(OperationLog)).all()}
        # 90 done: 40 + 10 reported, the other 40 shared by hours worked; same records, updated
        self.assertEqual((logs[self.e1.id].qty, logs[self.e2.id].qty), (60, 30))
        self.assertIn("Ben 实际只做了 10 箱", self.db.scalar(select(AuditLog.detail).where(AuditLog.action == "work_job_corrected")))
        # removing Ben's period zeroes his record instead of deleting it
        wj.correct_job(job["id"], wj.CorrectIn(reason="Ben 没参与", sessions=[wj.SessionFix(id=ben["id"], delete=True)]), self.mgr, self.db)
        self.assertEqual(self.db.get(OperationLog, logs[self.e2.id].id).status, "rejected")
        logs[self.e1.id].status = "confirmed"
        self.db.commit()
        with self.assertRaises(HTTPException):  # confirmed records are corrected in 作业记录
            wj.correct_job(job["id"], wj.CorrectIn(reason="再改", done_qty=95), self.mgr, self.db)

    def test_old_task_offers_move_into_jobs(self):
        from backend.models.domain import WarehouseTask
        from backend.routers import worker_tasks
        from backend.services.work_jobs import migrate_worker_tasks
        self.db.add(WarehouseTask(task_no="WT-1", title="贴标", warehouse_code="W1", employee_id=self.e1.id, operation_type_id=self.op.id,
                                  work_date=self.clock.local.date(), status="offered", created_by_user_id=self.mgr.id, expected_qty=50))
        self.db.commit()
        self.assertEqual(migrate_worker_tasks(self.db), 1)
        self.assertEqual(migrate_worker_tasks(self.db), 0)
        job = self.db.scalar(select(WorkJob).where(WorkJob.title == "贴标"))
        self.assertEqual((float(job.planned_qty), job.self_pick), (50.0, False))
        self.assertEqual([j["id"] for j in wj.my_jobs(self.u1, self.db)["jobs"]], [job.id])  # Ann sees it on her phone
        with self.assertRaises(HTTPException):
            worker_tasks.create_task(None, self.mgr)


    def test_badges_issue_print_reissue_revoke(self):
        from backend.models.audit_log import AuditLog
        from backend.routers import badges
        self.assertEqual([r["has_badge"] for r in badges.badge_list("W1", self.mgr, self.db)], [False, False])
        cards = badges.print_cards(badges.CardsIn(employee_ids=[self.e1.id, self.e2.id]), self.mgr, self.db)
        ann = next(c for c in cards if c["employee_id"] == self.e1.id)
        self.assertRegex(ann["badge_code"], r"^[A-Z2-7WXYZ]{5}-[A-Z2-7WXYZ]{5}$")
        self.assertNotIn("E1", ann["badge_code"])
        self.assertIn("<svg", ann["qr_svg"])
        self.assertEqual(ann["badge_seq"], 1)
        # printing again does not change the card; any spelling of the printed code works
        again = badges.print_cards(badges.CardsIn(employee_ids=[self.e1.id]), self.mgr, self.db)[0]
        self.assertEqual(again["badge_code"], ann["badge_code"])
        for spelled in ("SYB:" + ann["badge_code"], ann["badge_code"].lower().replace("-", ""), " " + ann["badge_code"] + " "):
            self.assertEqual(badges.employee_by_badge(self.db, spelled).id, self.e1.id)
        # lost card: the new card works, the old one does not
        new = badges.print_cards(badges.CardsIn(employee_ids=[self.e1.id], reissue=True), self.mgr, self.db)[0]
        self.assertEqual(new["badge_seq"], 2)
        with self.assertRaises(HTTPException):
            badges.employee_by_badge(self.db, ann["badge_code"])
        self.assertEqual(badges.resolve("W1", new["badge_code"], self.mgr, self.db)["name"], "Ann")
        badges.revoke(self.e1.id, self.mgr, self.db)
        with self.assertRaises(HTTPException):
            badges.employee_by_badge(self.db, new["badge_code"])
        self.assertEqual(self.db.scalar(select(func.count(AuditLog.id)).where(AuditLog.action.like("badge_%"))), 4)
        # the worker sees the same badge on the phone; a worker cannot print badges
        mine = badges.my_badge(self.u2, self.db)
        self.assertEqual(mine["badge_code"], next(c for c in cards if c["employee_id"] == self.e2.id)["badge_code"])
        with self.assertRaises(HTTPException):
            badges.print_cards(badges.CardsIn(employee_ids=[self.e1.id]), self.u2, self.db)
        # someone who left: the card stops working
        self.e2.status = "inactive"
        self.db.commit()
        with self.assertRaises(HTTPException):
            badges.employee_by_badge(self.db, mine["badge_code"])


    def _package(self, no, warehouse, employee_ids):
        from datetime import date
        from backend.models.domain import CustomerContract, WorkAssignment, WorkPackage
        from backend.models.finance import Customer
        customer = Customer(name=f"Kunde {no}")
        self.db.add(customer)
        self.db.flush()
        contract = CustomerContract(contract_no=f"C-{no}", customer_id=customer.id, title=no, delivery_model="werkvertrag", effective_from=date(2026, 1, 1))
        self.db.add(contract)
        self.db.flush()
        pkg = WorkPackage(package_no=no, customer_contract_id=contract.id, customer_id=customer.id, warehouse_code=warehouse, name=no,
                          delivery_model="werkvertrag", effective_from=date(2026, 1, 1))
        self.db.add(pkg)
        self.db.flush()
        for eid in employee_ids:
            self.db.add(WorkAssignment(employee_id=eid, work_package_id=pkg.id, warehouse_code=warehouse, effective_from=date(2026, 1, 1)))
        self.db.commit()
        return pkg

    def test_team_leader_runs_the_site_of_their_package_for_their_people_only(self):
        from datetime import date
        from backend.models.domain import StaffScopeAssignment
        from backend.routers import badges
        from backend.services.access import effective_warehouse_codes, site_warehouse_codes
        temu = self._package("WP-TEMU", "W1", [self.e1.id])      # Ann on TEMU
        other = self._package("WP-OTHER", "W1", [self.e2.id])    # Ben on another client's package
        temu.status = other.status = "active"   # running contracts (a draft is not offered for jobs)
        leader = User(username="lead", password_hash="x", display_name="Leader Tom", role="team_leader")
        self.db.add(leader)
        self.db.flush()
        self.db.add(StaffScopeAssignment(user_id=leader.id, staff_role="team_leader", scope_type="work_package", work_package_id=temu.id,
                                         effective_from=date(2026, 1, 1), status="active", granted_by_user_id=self.mgr.id))
        self.db.commit()
        # data scope stays the package, the site scope is the package's warehouse
        self.assertEqual((effective_warehouse_codes(self.db, leader), site_warehouse_codes(self.db, leader)), (set(), {"W1"}))
        self.assertEqual([p["name"] for p in wj.site_people("W1", leader, self.db)], ["Ann"])
        self.assertEqual([p["id"] for p in wj.site_packages("W1", leader, self.db)], [temu.id])
        # roll call: his people as before; someone outside his packages is recorded as 待归属, never refused (B2-P4)
        clock.roll_call(clock.RollCallIn(warehouse_code="W1", employee_ids=[self.e1.id], clock_type="in"), leader, self.db)
        for typ in ("in", "out"):
            r = clock.roll_call(clock.RollCallIn(warehouse_code="W1", employee_ids=[self.e2.id], clock_type=typ), leader, self.db)
            self.assertEqual((r["failed"], r["done"][0]["unassigned_site"]), ([], True))
        # badges: only his people
        self.assertEqual([r["name"] for r in badges.badge_list("W1", leader, self.db)], ["Ann"])
        with self.assertRaises(HTTPException):
            badges.print_cards(badges.CardsIn(employee_ids=[self.e2.id]), leader, self.db)
        # a job he creates belongs to his package (picked automatically); he cannot put Ben on it
        job = wj.create_job(wj.JobIn(warehouse_code="W1", title="TEMU 打包", operation_type_id=self.op.id), leader, self.db)
        self.assertEqual(self.db.get(WorkJob, job["id"]).work_package_id, temu.id)
        with self.assertRaises(HTTPException):
            wj.assign(job["id"], wj.AssignIn(employee_ids=[self.e2.id]), leader, self.db)
        wj.crew(job["id"], wj.CrewIn(action="start", employee_ids=[self.e1.id]), leader, self.db)
        # the other package's job is not his: not listed, not on his board, cannot be run
        theirs = wj.create_job(wj.JobIn(warehouse_code="W1", title="别家卸柜", work_package_id=other.id), self.mgr, self.db)
        self.assertEqual([j["id"] for j in wj.list_jobs("W1", "active", 1, leader, self.db)], [job["id"]])
        board = wj.live_board(None, leader, self.db)["warehouses"]
        self.assertEqual([j["id"] for w in board for j in w["jobs"]], [job["id"]])
        with self.assertRaises(HTTPException):
            wj.crew(theirs["id"], wj.CrewIn(action="start", employee_ids=[self.e1.id]), leader, self.db)
        with self.assertRaises(HTTPException):
            wj.create_job(wj.JobIn(warehouse_code="W1", title="x", work_package_id=other.id), leader, self.db)
        # the site manager still sees everything at the site
        self.assertEqual(len(wj.list_jobs("W1", "active", 1, self.mgr, self.db)), 2)
        # contracts do not mix: Ben (other package) cannot be put on the TEMU job, even by the manager,
        # and cannot pick it himself; Ann cannot pick the other client's job
        with self.assertRaises(HTTPException):
            wj.assign(job["id"], wj.AssignIn(employee_ids=[self.e2.id]), self.mgr, self.db)
        self.db.get(WorkJob, job["id"]).self_pick = True
        self.db.get(WorkJob, theirs["id"]).self_pick = True
        self.db.commit()
        self.clock.tick(minutes=11)  # 1.6 R2: a scan within 10 minutes of the last punch is not recorded again
        self.scan(self.u2)
        self.assertEqual([j["id"] for j in wj.my_jobs(self.u2, self.db)["jobs"]], [theirs["id"]])
        with self.assertRaises(HTTPException):
            wj.start(job["id"], self.u2, self.db)
        # the pay record of the TEMU job points to its contract and Ann's placement
        from backend.models.domain import WorkAssignment
        wj.crew(job["id"], wj.CrewIn(action="qty", employee_ids=[self.e1.id], qty=50), leader, self.db)
        wj.close_job(job["id"], leader, self.db)
        log = self.db.scalar(select(OperationLog).where(OperationLog.employee_id == self.e1.id))
        placed = self.db.scalar(select(WorkAssignment).where(WorkAssignment.employee_id == self.e1.id))
        self.assertEqual((log.work_package_id, log.work_assignment_id), (temu.id, placed.id))


    def test_alerts_reach_appointed_site_leads(self):
        from datetime import date
        from backend.models.domain import StaffScopeAssignment
        from backend.models.work_job import LiveIssue
        from backend.services.live_issues import site_leads
        temu = self._package("WP-T", "W1", [self.e1.id])
        other = self._package("WP-O", "W1", [self.e2.id])
        wm = User(username="wm", password_hash="x", display_name="Site Manager W1", role="warehouse_manager")  # appointed, no binding
        tl = User(username="tl", password_hash="x", display_name="TEMU Leader", role="team_leader")
        wm2 = User(username="wm2", password_hash="x", display_name="Other site", role="warehouse_manager", bound_warehouse="W2")
        self.db.add_all([wm, tl, wm2])
        self.db.flush()
        self.db.add_all([StaffScopeAssignment(user_id=wm.id, staff_role="warehouse_manager", scope_type="warehouse", warehouse_code="W1",
                                              effective_from=date(2026, 1, 1), status="active", granted_by_user_id=self.mgr.id),
                         StaffScopeAssignment(user_id=tl.id, staff_role="team_leader", scope_type="work_package", work_package_id=temu.id,
                                              effective_from=date(2026, 1, 1), status="active", granted_by_user_id=self.mgr.id)])
        self.db.commit()
        mine = wj.create_job(wj.JobIn(warehouse_code="W1", title="TEMU", work_package_id=temu.id), self.mgr, self.db)
        theirs = wj.create_job(wj.JobIn(warehouse_code="W1", title="Other", work_package_id=other.id), self.mgr, self.db)
        about = lambda job_id=None, employee_id=None: LiveIssue(key="k", category="job_overdue", severity="bad", warehouse_code="W1",
                                                                title="t", job_id=job_id, employee_id=employee_id)  # noqa: E731
        self.assertEqual({u.username for u in site_leads(self.db, about(job_id=mine["id"]))}, {"wm", "tl"})
        self.assertEqual({u.username for u in site_leads(self.db, about(job_id=theirs["id"]))}, {"wm"})
        self.assertEqual({u.username for u in site_leads(self.db, about(employee_id=self.e1.id))}, {"wm", "tl"})


if __name__ == "__main__":
    unittest.main()
