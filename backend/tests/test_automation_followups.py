"""First-phase personal workflow controls and scope regressions."""
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import func, select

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
