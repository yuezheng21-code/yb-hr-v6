"""T-20 workflow canvas: every check leaves one run row with counts only, and the flow view shows the account's last
runs and its follow-ups by stage — re-authorized per source, never a raw count that would reveal other warehouses."""
import asyncio
from datetime import timedelta
from unittest.mock import patch

import httpx
from fastapi import FastAPI, HTTPException
from sqlalchemy import func, select

from backend.models.automation import AutomationRun, AutomationSubscription
from backend.models.clock_correction_case import ClockCorrectionCase
from backend.services import automation as S
from backend.tests.test_p0_site_access import SiteBase


class AutomationFlowTests(SiteBase):
    def case(self, warehouse="W1", status="open", employee=None):
        row = ClockCorrectionCase(employee_id=(employee or self.y).id, work_date=self.today - timedelta(days=1),
                                  warehouse_code=warehouse, active_key=None, status=status, reason="核对工时异常",
                                  evidence="主管已核对原始记录", proposal="等待运营复核", original_snapshot="{}",
                                  created_by="worker", version=1)
        self.db.add(row)
        self.db.commit()
        return row

    def runs(self):
        return list(self.db.scalars(select(AutomationRun).order_by(AutomationRun.id)))

    def enable(self, user=None):
        return S.configure(self.db, user or self.wm1, "clock_cases", True, 0)

    def later_scan(self, minutes, user=None):
        sub = self.db.scalar(select(AutomationSubscription).where(AutomationSubscription.user_id == (user or self.wm1).id))
        return S.scan(self.db, user or self.wm1, "clock_cases", expected_version=sub.version,
                      now=S.utcnow() + timedelta(minutes=minutes))

    def test_each_check_records_one_run_with_counts_only(self):
        first, second = self.case(), self.case()
        self.case(status="withdrawn")            # already closed before anyone tracked it: skipped, not new work
        self.case(warehouse="W2")                # another warehouse: not visible, not counted anywhere
        rule = self.enable()
        S.scan(self.db, self.wm1, "clock_cases", expected_version=rule["version"])
        (run,) = self.runs()
        self.assertEqual((run.trigger, run.result, run.visible_count, run.new_count, run.updated_count,
                          run.unchanged_count, run.closed_skipped, run.notified),
                         ("manual", "ok", 3, 2, 0, 0, 1, True))
        self.assertGreaterEqual(run.duration_ms, 0)
        # one case moves on, the other stays: the next check counts one update and one unchanged, and notifies
        self.db.get(ClockCorrectionCase, first.id).status = "waiting_policy"
        self.db.commit()
        self.later_scan(2)
        run = self.runs()[-1]
        self.assertEqual((run.new_count, run.updated_count, run.unchanged_count, run.closed_skipped, run.notified),
                         (0, 1, 1, 1, True))
        # nothing changes: a run is still recorded, without a notification
        self.later_scan(4)
        run = self.runs()[-1]
        self.assertEqual((run.new_count, run.updated_count, run.unchanged_count, run.notified), (0, 0, 2, False))
        self.assertEqual(len(self.runs()), 3)
        cols = {c.name for c in AutomationRun.__table__.columns}
        self.assertFalse(cols & {"source_id", "employee_id", "name", "detail", "body"})   # counts only
        self.assertIsNotNone(second.id)

    def test_failed_check_records_a_failed_run_and_no_partial_rows(self):
        self.case()
        rule = self.enable()
        with patch.object(S, "source_view", side_effect=RuntimeError("boom")):
            with self.assertRaises(HTTPException) as exc:
                S.scan(self.db, self.wm1, "clock_cases", expected_version=rule["version"])
        self.assertEqual(exc.exception.status_code, 503)
        (run,) = self.runs()
        self.assertEqual((run.result, run.visible_count, run.new_count, run.notified), ("failed", 0, 0, False))

    def test_runs_older_than_the_retention_are_removed(self):
        self.case()
        rule = self.enable()
        S.scan(self.db, self.wm1, "clock_cases", expected_version=rule["version"])
        cutoff = S.utcnow() - S.RUN_RETENTION
        self.runs()[0].started_at = cutoff - timedelta(hours=1)
        self.db.commit()
        self.later_scan(2)
        runs = self.runs()   # (SQLite may reuse the freed id, so compare times, not ids)
        self.assertEqual(len(runs), 1)
        self.assertGreater(runs[0].started_at, cutoff)

    def test_flow_shows_runs_and_stages_reauthorized(self):
        a, b = self.case(), self.case()
        rule = self.enable()
        S.scan(self.db, self.wm1, "clock_cases", expected_version=rule["version"])
        self.db.get(ClockCorrectionCase, b.id).status = "waiting_policy"
        self.db.commit()
        view = S.flow(self.db, self.wm1, "clock_cases")
        self.assertTrue(view["config"]["enabled"])
        self.assertEqual(len(view["runs"]), 1)
        run = view["runs"][0]
        self.assertEqual((run["trigger"], run["result"], run["visible"], run["new"]), ("manual", "ok", 2, 2))
        self.assertTrue(run["started_at"].endswith("Z"))
        stages = {s["key"]: s for s in view["stages"]}
        self.assertEqual([s["key"] for s in view["stages"]], S.STAGE_ORDER["clock_cases"])
        self.assertEqual((stages["open"]["count"], stages["waiting_policy"]["count"]), (1, 1))
        self.assertTrue(stages["withdrawn"]["terminal"] and not stages["open"]["terminal"])
        self.assertEqual((view["tracked"], view["open"], view["more_tracked"]), (2, 2, False))
        self.assertNotIn("read", run)               # no raw source count: it would reveal other warehouses' records
        # review of T-20: no pre-authorization count, and the duration only in whole seconds (a check also reads
        # records outside the scope, so its exact time would follow the total volume)
        self.assertNotIn("sampled", view)
        self.assertNotIn("duration_ms", run)
        self.assertEqual(run["seconds"], 1)
        # the case moves to another warehouse: the stage counts drop it at once, the run history stays as it was
        self.db.get(ClockCorrectionCase, a.id).warehouse_code = "W2"
        self.db.commit()
        view = S.flow(self.db, self.wm1, "clock_cases")
        self.assertEqual((view["tracked"], view["open"]), (1, 1))
        self.assertEqual(view["runs"][0]["visible"], 2)

    def test_flow_of_another_account_or_template_is_refused_or_empty(self):
        self.case()
        rule = self.enable()
        S.scan(self.db, self.wm1, "clock_cases", expected_version=rule["version"])
        with self.assertRaises(HTTPException) as exc:
            S.flow(self.db, self.wk_y, "clock_cases")            # a worker has no such workflow
        self.assertEqual(exc.exception.status_code, 403)
        with self.assertRaises(HTTPException) as exc:
            S.flow(self.db, self.wm1, "nope")
        self.assertEqual(exc.exception.status_code, 404)
        other = S.flow(self.db, self.wm2, "clock_cases")         # never enabled: no runs, nothing tracked
        self.assertEqual((other["runs"], other["tracked"], other["config"]["enabled"]), ([], 0, False))

    def test_scheduler_records_scheduled_and_revoked_runs(self):
        self.case()
        self.enable()
        S.run_due(lambda: self._session(), now=S.utcnow() + timedelta(minutes=1))
        self.assertEqual(self.runs()[-1].trigger, "scheduled")
        self.wm1.is_active = False
        self.db.commit()
        S.run_due(lambda: self._session(), now=S.utcnow() + timedelta(hours=2))
        self.assertEqual(self.runs()[-1].result, "access_revoked")

    def _session(self):
        from sqlalchemy.orm import Session
        return Session(bind=self.db.get_bind())

    def test_http_flow_is_private_and_scoped(self):
        from backend.database import get_db
        from backend.middleware.auth import token_for
        from backend.routers.automation import router
        self.case()
        rule = self.enable()
        S.scan(self.db, self.wm1, "clock_cases", expected_version=rule["version"])
        app = FastAPI()
        app.include_router(router)

        def database():
            yield self.db
        app.dependency_overrides[get_db] = database

        async def check():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                url = "/api/v1/automation/templates/clock_cases/flow"
                self.assertEqual((await client.get(url)).status_code, 401)
                ok = await client.get(url, headers={"Authorization": "Bearer " + token_for(self.wm1)})
                self.assertEqual(ok.status_code, 200)
                self.assertEqual(ok.headers["Cache-Control"], "no-store")
                self.assertEqual(len(ok.json()["runs"]), 1)
                denied = await client.get(url, headers={"Authorization": "Bearer " + token_for(self.wk_y)})
                self.assertEqual(denied.status_code, 403)
        asyncio.run(check())
        self.assertEqual(self.db.scalar(select(func.count()).select_from(AutomationRun)), 1)


    # ── T-17 findings on the automation center, fixed with T-20 ──

    def test_a_backlog_beyond_one_page_is_read_in_the_same_check(self):
        for _ in range(5):
            self.case()
        rule = self.enable()
        with patch.object(S, "PAGE_SIZE", 2):
            result = S.scan(self.db, self.wm1, "clock_cases", expected_version=rule["version"])
        self.assertEqual(result["last_scanned"], 5)                 # three pages of two in one check
        sub = self.db.scalar(select(AutomationSubscription).where(AutomationSubscription.user_id == self.wm1.id))
        self.assertEqual(sub.cursor, 0)                              # backlog done: the next check starts over
        self.assertEqual(result["next_run_at"][:16], (sub.last_run_at + S.INTERVAL).isoformat()[:16])

    def test_more_than_the_batch_cap_continues_next_time_without_a_sooner_run(self):
        for _ in range(5):
            self.case()
        rule = self.enable()
        with patch.object(S, "PAGE_SIZE", 1), patch.object(S, "MAX_BATCHES", 2):
            result = S.scan(self.db, self.wm1, "clock_cases", expected_version=rule["version"])
        self.assertEqual(result["last_scanned"], 2)
        sub = self.db.scalar(select(AutomationSubscription).where(AutomationSubscription.user_id == self.wm1.id))
        self.assertGreater(sub.cursor, 0)
        self.assertEqual(sub.next_run_at, sub.last_run_at + S.INTERVAL)   # same hourly rhythm: no hint of the backlog

    def test_a_backlog_beyond_the_cap_is_finished_by_the_next_checks(self):
        cases = [self.case() for _ in range(5)]
        self.enable()
        with patch.object(S, "PAGE_SIZE", 1), patch.object(S, "MAX_BATCHES", 2):
            seen = [self.later_scan(2 * (i + 1))["last_scanned"] for i in range(3)]   # 2 + 2 + 1
            sub = self.db.scalar(select(AutomationSubscription).where(AutomationSubscription.user_id == self.wm1.id))
            self.assertEqual((seen, sub.cursor), ([2, 2, 1], 0))                       # done: the next check starts over
        view = S.flow(self.db, self.wm1, "clock_cases")
        self.assertEqual((view["tracked"], len(cases)), (5, 5))                        # every case tracked exactly once
        self.assertEqual([r["new"] for r in view["runs"]], [1, 2, 2])                  # newest first

    def test_seconds_are_rounded_up(self):
        self.case()
        rule = self.enable()
        S.scan(self.db, self.wm1, "clock_cases", expected_version=rule["version"])
        run = self.runs()[0]
        for ms, seconds in ((0, 1), (999, 1), (1000, 1), (1001, 2), (4200, 5)):
            run.duration_ms = ms
            self.db.commit()
            self.assertEqual(S.flow(self.db, self.wm1, "clock_cases")["runs"][0]["seconds"], seconds, ms)

    def test_old_runs_of_paused_and_revoked_subscriptions_leave_too(self):
        self.case()
        rule = self.enable()
        S.scan(self.db, self.wm1, "clock_cases", expected_version=rule["version"])
        sub = self.db.scalar(select(AutomationSubscription).where(AutomationSubscription.user_id == self.wm1.id))
        S.configure(self.db, self.wm1, "clock_cases", False, sub.version)             # paused: it writes no new run
        self.runs()[0].started_at = S.utcnow() - S.RUN_RETENTION - timedelta(hours=1)
        self.db.commit()
        S.run_due(lambda: self._session(), now=S.utcnow())
        self.db.expire_all()
        self.assertEqual(self.runs(), [])

    def test_material_followup_links_to_the_request_and_a_link_change_is_no_change(self):
        from backend.models.admin_workspace import AdminWorkflowRequest
        self.hr.bound_warehouse = "W1"
        row = AdminWorkflowRequest(request_no="ADM-T20-1", request_type="material_requisition", source_module="operations",
                                   title="Supplies", warehouse_code="W1", status="open", current_stage="regional_review",
                                   current_owner_role="mgr", requested_by=self.hr.username)
        self.db.add(row)
        self.db.commit()
        rule = S.configure(self.db, self.hr, "materials", True, 0)
        S.scan(self.db, self.hr, "materials", expected_version=rule["version"])
        (item,) = S.followups(self.db, self.hr)["items"]
        self.assertEqual((item["href"], item["ref"]), (f"/admin-flows?open={row.id}", "ADM-T20-1"))
        self.assertFalse(item["changed_since_check"])
        view = S.source_view(self.db, self.hr, "materials", row)
        self.assertEqual(S.fingerprint(view), S.fingerprint({**view, "href": "/elsewhere", "ref": "X"}))   # presentation
        self.assertNotEqual(S.fingerprint(view), S.fingerprint({**view, "stage": "admin_processing"}))     # business state

    def test_the_service_worker_never_keeps_automation_answers(self):
        import json
        import shutil
        import subprocess
        from pathlib import Path
        node = shutil.which("node")
        if node is None:
            self.skipTest("node is not installed")
        config = (Path(__file__).resolve().parents[2] / "frontend" / "vite.config.js").read_text(encoding="utf-8")
        start = config.index("runtimeCaching: [")
        array = config[start + len("runtimeCaching: "):config.index("\n        ],", start) + len("\n        ]")]

        def first_rule(url):
            script = (f"const rc = {array};\nconst url = {json.dumps(url)};\n"
                      "const hit = rc.find(r => r.urlPattern.test(url) && (r.method || 'GET') === 'GET');\n"
                      "process.stdout.write(hit ? hit.handler : 'none');")
            return subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=30, check=True).stdout

        for path in ("/api/v1/automation/templates", "/api/v1/automation/templates/clock_cases/flow",
                     "/api/v1/automation/followups?after=3"):
            self.assertEqual(first_rule("https://hr.example.com" + path), "NetworkOnly", path)
        self.assertEqual(first_rule("https://hr.example.com/api/v1/automation-reports"), "NetworkFirst")   # another API

    def test_notification_is_in_the_source_language_and_revoked_access_is_audited(self):
        from backend.models.audit_log import AuditLog
        from backend.models.message import SystemMessage
        self.case()
        rule = self.enable()
        S.scan(self.db, self.wm1, "clock_cases", expected_version=rule["version"])
        msg = self.db.scalar(select(SystemMessage).where(SystemMessage.sender == "automation"))
        self.assertEqual((msg.subject, msg.sender_display), ("自动化中心有新的跟进", "自动化中心"))
        self.wm1.is_active = False
        self.db.commit()
        S.run_due(lambda: self._session(), now=S.utcnow() + timedelta(hours=2))
        audit = self.db.scalar(select(AuditLog).where(AuditLog.action == "automation.access_revoked"))
        self.assertIsNotNone(audit)
        self.assertIn("clock_cases", audit.detail)
