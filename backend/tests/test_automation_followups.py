"""First-phase personal workflow controls and scope regressions."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import sqlite3
import tempfile
from threading import Barrier
from unittest.mock import patch

from fastapi import HTTPException
import httpx
from fastapi import FastAPI
from sqlalchemy import create_engine, func, inspect, select
from sqlalchemy.orm import Session, sessionmaker

from backend.models.automation import AutomationFollowup, AutomationSubscription
from backend.models.clock_correction_case import ClockCorrectionCase
from backend.models.message import SystemMessage
from backend.services import automation as S
from backend.tests.test_p0_site_access import SiteBase


class AutomationFollowupTests(SiteBase):
    def count(self, model):
        return self.db.scalar(select(func.count()).select_from(model))

    def create_case(self, warehouse="W1"):
        row = ClockCorrectionCase(employee_id=self.y.id, work_date=self.today - timedelta(days=1),
            warehouse_code=warehouse, active_key=None, status="open", reason="核对工时异常",
            evidence="主管已核对原始记录", proposal="等待运营复核", original_snapshot="{}",
            created_by="worker", version=1)
        self.db.add(row)
        self.db.commit()
        return row

    def test_only_scoped_user_can_enable_and_scan(self):
        self.create_case()
        denied = self.wk_y
        with self.assertRaises(HTTPException) as exc:
            S.configure(self.db, denied, "clock_cases", True, 0)
        self.assertEqual(exc.exception.status_code, 403)
        rule = S.configure(self.db, self.wm1, "clock_cases", True, 0)
        result = S.scan(self.db, self.wm1, "clock_cases", expected_version=rule["version"])
        self.assertEqual(result["last_scanned"], 1)
        self.assertEqual(self.count(AutomationFollowup), 1)

    def test_repeated_scan_deduplicates_followup_and_notification(self):
        case = self.create_case()
        rule = S.configure(self.db, self.wm1, "clock_cases", True, 0)
        S.scan(self.db, self.wm1, "clock_cases", expected_version=rule["version"])
        sub = self.db.scalar(select(AutomationSubscription).where(
            AutomationSubscription.user_id == self.wm1.id,
            AutomationSubscription.template == "clock_cases"))
        # A later scheduled check sees the same source but does not create another item/message.
        self.db.execute(AutomationSubscription.__table__.update().where(
            AutomationSubscription.id == sub.id).values(next_run_at=S.utcnow() - timedelta(seconds=1)))
        self.db.commit()
        before = self.count(SystemMessage)
        S.scan(self.db, self.wm1, "clock_cases", scheduled=True, now=S.utcnow() + timedelta(minutes=2))
        self.assertEqual(self.count(AutomationFollowup), 1)
        self.assertEqual(self.count(SystemMessage), before)

    def test_cross_warehouse_sources_are_not_exposed(self):
        self.create_case("W2")
        rule = S.configure(self.db, self.wm1, "clock_cases", True, 0)
        result = S.scan(self.db, self.wm1, "clock_cases", expected_version=rule["version"])
        self.assertEqual(result["last_changed"], 0)
        self.assertEqual(result["last_scanned"], 0)
        self.assertNotIn("more_sources", result)
        self.assertEqual(self.count(AutomationFollowup), 0)
        self.assertEqual(S.followups(self.db, self.wm1)["items"], [])

    def test_scan_failure_rolls_back_partial_followups_and_messages(self):
        self.create_case()
        rule = S.configure(self.db, self.wm1, "clock_cases", True, 0)
        original = S.source_view
        def fail_after_first(db, user, template, row):
            if row.id:
                raise RuntimeError("injected failure")
            return original(db, user, template, row)
        # Force failure on the selected source and verify no partial transaction leaks.
        from unittest.mock import patch
        with patch.object(S, "source_view", side_effect=fail_after_first):
            with self.assertRaises(HTTPException) as exc:
                S.scan(self.db, self.wm1, "clock_cases", expected_version=rule["version"])
        self.assertEqual(exc.exception.status_code, 503)
        self.assertEqual(self.count(AutomationFollowup), 0)
        self.assertEqual(self.count(SystemMessage), 0)

    def test_partial_scan_failure_removes_already_flushed_followup(self):
        self.create_case()
        second = self.create_case()
        rule = S.configure(self.db, self.wm1, "clock_cases", True, 0)
        original = S.source_view
        def fail_on_second(db, user, template, row):
            if row.id == second.id:
                db.flush()
                self.assertEqual(self.count(AutomationFollowup), 1)
                raise RuntimeError("failure after first insert")
            return original(db, user, template, row)
        with patch.object(S, "source_view", side_effect=fail_on_second):
            with self.assertRaises(HTTPException) as exc:
                S.scan(self.db, self.wm1, "clock_cases", expected_version=rule["version"])
        self.assertEqual(exc.exception.status_code, 503)
        self.assertEqual(self.count(AutomationFollowup), 0)
        self.assertEqual(self.count(SystemMessage), 0)
        self.assertEqual(S.configuration(self.db, self.wm1)[0]["last_result"], "failed")

    def test_first_attendance_tracks_real_case_and_rechecks_permissions(self):
        from backend.models.group import LegalEntity
        from backend.models.personnel import EmployeeContract
        from backend.services.first_attendance_case import open_case
        from backend.services.first_attendance_store import create_case
        entity = LegalEntity(code="AUTO-TEST", name="Test employer")
        self.db.add(entity)
        self.db.flush()
        contract = EmployeeContract(employee_id=self.y.id, contract_no="AUTO-1",
            employer_entity_id=entity.id, start_date=self.start)
        self.db.add(contract)
        self.db.flush()
        now = datetime.now(timezone.utc)
        case = open_case(employee_id=self.y.id, contract_id=contract.id, employer_id=entity.id,
            scheduled_at=now-timedelta(hours=1), location="W1", verification_basis="Supervisor verified",
            instruction_reference="SHIFT-1", source="hr_report", actor=self.hr.username, recorded_at=now)
        source_id = create_case(self.db, case)
        self.db.commit()
        rule = S.configure(self.db, self.hr, "first_attendance", True, 0)
        S.scan(self.db, self.hr, "first_attendance", expected_version=rule["version"])
        items = S.followups(self.db, self.hr)["items"]
        self.assertEqual([(x["source_id"], x["state"]) for x in items], [(source_id, "verifying")])
        self.assertNotIn("verification_basis", items[0])
        self.assertNotIn("employee_id", items[0])
        self.hr.permissions = "[]"
        self.db.commit()
        self.assertNotIn("first_attendance", [x["template"] for x in S.configuration(self.db, self.hr)])
        self.assertEqual(S.followups(self.db, self.hr)["items"], [])
        with self.assertRaises(HTTPException) as exc:
            S.scan(self.db, self.hr, "first_attendance")
        self.assertEqual(exc.exception.status_code, 403)

    def test_materials_recheck_scope_and_completed_source_without_business_writes(self):
        from backend.models.admin_workspace import AdminWorkflowRequest
        self.hr.bound_warehouse = "W1"
        rows = []
        for n, wh in enumerate(("W1", "W2")):
            row = AdminWorkflowRequest(request_no=f"AUTO-{n}", request_type="material_requisition",
                source_module="operations", title="Supplies", warehouse_code=wh, status="open",
                current_stage="regional_review", current_owner_role="mgr", requested_by=self.hr.username)
            self.db.add(row)
            rows.append(row)
        self.db.commit()
        rule = S.configure(self.db, self.hr, "materials", True, 0)
        result = S.scan(self.db, self.hr, "materials", expected_version=rule["version"])
        self.assertEqual((result["last_scanned"], result["last_changed"]), (1, 1))
        self.assertEqual([x["source_id"] for x in S.followups(self.db, self.hr)["items"]], [rows[0].id])
        rows[0].status, rows[0].current_stage = "completed", "completed"
        self.db.commit()
        item = S.followups(self.db, self.hr)["items"][0]
        self.assertTrue(item["terminal"])
        self.assertTrue(item["changed_since_check"])
        self.assertIsNone(rows[0].sent_at)
        self.assertEqual(rows[1].status, "open")
        self.hr.bound_warehouse = "W2"
        self.db.commit()
        self.assertEqual(S.followups(self.db, self.hr)["items"], [])

    def test_scheduler_respects_due_time_and_disables_revoked_account(self):
        self.create_case()
        S.configure(self.db, self.wm1, "clock_cases", True, 0)
        S.configure(self.db, self.wm2, "clock_cases", True, 0)
        self.wm2.is_active = False
        self.db.commit()
        factory = sessionmaker(bind=self.engine)
        now = S.utcnow() + timedelta(seconds=1)
        S.run_due(factory, now=now)
        self.db.expire_all()
        revoked = self.db.scalar(select(AutomationSubscription).where(
            AutomationSubscription.user_id == self.wm2.id))
        self.assertEqual((revoked.enabled, revoked.last_result), (False, "access_revoked"))
        self.assertEqual(self.count(AutomationFollowup), 1)
        self.assertEqual(self.count(SystemMessage), 1)
        version = self.db.scalar(select(AutomationSubscription.version).where(
            AutomationSubscription.user_id == self.wm1.id))
        S.run_due(factory, now=now + timedelta(minutes=2))
        self.db.expire_all()
        self.assertEqual(self.db.scalar(select(AutomationSubscription.version).where(
            AutomationSubscription.user_id == self.wm1.id)), version)
        self.assertEqual(self.count(SystemMessage), 1)

    def test_concurrent_scans_commit_one_followup_and_one_notification(self):
        self.create_case()
        rule = S.configure(self.db, self.wm1, "clock_cases", True, 0)
        owner_id = self.wm1.id
        self.db.rollback()
        with tempfile.TemporaryDirectory() as tmp:
            path = tmp + "/automation.db"
            raw = self.engine.raw_connection()
            with sqlite3.connect(path) as target:
                raw.driver_connection.backup(target)
            raw.close()
            engine = create_engine("sqlite:///" + path,
                connect_args={"check_same_thread": False, "timeout": 10})
            barrier, now = Barrier(2), S.utcnow()
            def run(_):
                from backend.models.user import User
                with Session(engine) as db:
                    owner = db.get(User, owner_id)
                    barrier.wait(timeout=5)
                    try:
                        S.scan(db, owner, "clock_cases", expected_version=rule["version"], now=now)
                        return 200
                    except HTTPException as exc:
                        return exc.status_code
            with ThreadPoolExecutor(max_workers=2) as pool:
                outcomes = sorted(pool.map(run, range(2)))
            self.assertEqual(outcomes, [200, 409])
            with Session(engine) as db:
                for model in (AutomationFollowup, SystemMessage):
                    self.assertEqual(db.scalar(select(func.count()).select_from(model)), 1)
                self.assertEqual(db.scalar(select(AutomationSubscription.version)), 2)
            engine.dispose()

    def test_http_uses_real_auth_schema_and_version_guards(self):
        from backend.database import get_db
        from backend.middleware.auth import token_for
        from backend.routers.automation import router
        app = FastAPI()
        app.include_router(router)
        def database():
            yield self.db
        app.dependency_overrides[get_db] = database
        async def check():
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                url = "/api/v1/automation/templates/clock_cases"
                self.assertEqual((await client.get("/api/v1/automation/templates")).status_code, 401)
                headers = {"Authorization": "Bearer " + token_for(self.wm1)}
                response = await client.get("/api/v1/automation/templates", headers=headers)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                invalid = await client.put(url, headers=headers,
                    json={"enabled": True, "expected_version": 0, "actor": self.admin.username})
                self.assertEqual(invalid.status_code, 422)
                self.assertEqual(self.count(AutomationSubscription), 0)
                enabled = await client.put(url, headers=headers,
                    json={"enabled": True, "expected_version": 0})
                self.assertEqual(enabled.status_code, 200)
                stale = await client.put(url, headers=headers,
                    json={"enabled": False, "expected_version": 0})
                self.assertEqual(stale.status_code, 409)
                worker_headers = {"Authorization": "Bearer " + token_for(self.wk_y)}
                self.assertEqual((await client.post(url+"/run", headers=worker_headers,
                    json={"expected_version": 1})).status_code, 403)
        asyncio.run(check())

    def test_existing_init_db_creates_new_tables_idempotently(self):
        from backend import database
        engine = create_engine("sqlite://")
        try:
            with patch.object(database, "engine", engine):
                database.init_db()
                database.init_db()
            tables = set(inspect(engine).get_table_names())
            self.assertTrue({"automation_subscriptions", "automation_followups"} <= tables)
        finally:
            engine.dispose()
