import unittest
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base, get_db
from backend.middleware.auth import get_current_user
from backend.models import *  # noqa: F401,F403 - register FK targets
from backend.models.admin_workspace import AdminWorkflowRequest
from backend.models.message import SystemMessage
from backend.routers.admin_flows import AssetCreate, _allowed_actions, router
from pydantic import ValidationError


class AdminFlowRulesTests(unittest.TestCase):
    def test_approvals_cannot_be_skipped_by_admin_role(self):
        row = SimpleNamespace(status="in_progress", current_owner_username=None,
                              current_owner_role="fin", current_stage="finance_review")
        self.assertEqual(_allowed_actions(row, SimpleNamespace(role="admin", username="root")), [])
        self.assertEqual(_allowed_actions(row, SimpleNamespace(role="fin", username="finance")),
                         ["approve", "return", "reject"])

    def test_assigned_approver_is_enforced(self):
        row = SimpleNamespace(status="in_progress", current_owner_username="finance2",
                              current_owner_role="fin", current_stage="finance_review")
        self.assertEqual(_allowed_actions(row, SimpleNamespace(role="fin", username="finance1")), [])

    def test_asset_notes_reject_credentials_and_full_card_numbers(self):
        with self.assertRaises(ValidationError):
            AssetCreate(asset_type="fuel_card", name="Shell card", details={"pin": "1234"})
        with self.assertRaises(ValidationError):
            AssetCreate(asset_type="fuel_card", name="Shell card", details={"card_number": "123456789"})
        good = AssetCreate(asset_type="fuel_card", name="Shell card", details={"last_four": "1234"})
        self.assertEqual(good.details["last_four"], "1234")


class AdminFlowApiTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, autoflush=False, autocommit=False)
        self.user = SimpleNamespace(id=1, role="mgr", username="manager", display_name="运营经理",
                                    bound_warehouse=None, bound_zone=None)
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_db] = self._db
        app.dependency_overrides[get_current_user] = lambda: self.user
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        self.engine.dispose()

    def _db(self):
        db = self.Session()
        try:
            yield db
        finally:
            db.close()

    def test_price_notice_requires_finance_then_admin_and_send_is_explicit(self):
        created = self.client.post("/api/v1/admin-workspace/workflow/requests", json={
            "request_type": "price_change_notice", "title": "Q4 仓储服务价格调整",
            "summary": "运营提出调整建议，2026-11-01 生效。", "priority": "high",
        })
        self.assertEqual(created.status_code, 201, created.text)
        row = created.json()
        self.assertEqual(row["current_stage"], "finance_review")

        self.user.role = "admin"
        blocked = self.client.post(f"/api/v1/admin-workspace/workflow/requests/{row['id']}/transition",
                                   json={"action": "approve"})
        self.assertEqual(blocked.status_code, 403)

        self.user.role = "fin"
        self.user.username = "finance"
        finance = self.client.post(f"/api/v1/admin-workspace/workflow/requests/{row['id']}/transition",
                                   json={"action": "approve", "note": "已核对客户合同与利润口径"})
        self.assertEqual(finance.status_code, 200, finance.text)
        self.assertEqual(finance.json()["current_stage"], "admin_draft")

        self.user.role = "admin"
        self.user.username = "admin"
        drafted = self.client.post(f"/api/v1/admin-workspace/workflow/requests/{row['id']}/transition", json={
            "action": "save_draft", "document_subject": "服务价格调整通知",
            "document_body": "自 2026-11-01 起，服务价格按新报价执行。",
        })
        self.assertEqual(drafted.status_code, 200, drafted.text)
        sent = self.client.post(f"/api/v1/admin-workspace/workflow/requests/{row['id']}/transition", json={
            "action": "send", "recipient": "Kunde GmbH",
        })
        self.assertEqual(sent.status_code, 200, sent.text)
        self.assertEqual(sent.json()["status"], "completed")
        self.assertIsNotNone(sent.json()["sent_at"])

    def test_idempotent_request_create_prevents_duplicate_workflow(self):
        self.user.role = "fin"
        self.user.username = "finance"
        body = {"request_type": "customer_collection", "title": "11 月账款提醒", "summary": "发票 INV-88 已逾期。"}
        headers = {"X-Idempotency-Key": "test-collection-key-01"}
        first = self.client.post("/api/v1/admin-workspace/workflow/requests", json=body, headers=headers)
        again = self.client.post("/api/v1/admin-workspace/workflow/requests", json=body, headers=headers)
        self.assertEqual(first.status_code, 201, first.text)
        self.assertEqual(again.status_code, 201, again.text)
        self.assertEqual(first.json()["id"], again.json()["id"])
        mismatch = self.client.post("/api/v1/admin-workspace/workflow/requests", json={**body, "title": "另一个申请"}, headers=headers)
        self.assertEqual(mismatch.status_code, 409)
        with self.Session() as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(AdminWorkflowRequest)), 1)
            self.assertGreaterEqual(db.scalar(select(func.count()).select_from(SystemMessage)), 1)


if __name__ == "__main__":
    unittest.main()
