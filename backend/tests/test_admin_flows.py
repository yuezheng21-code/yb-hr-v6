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
from backend.models.user import User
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


class AdminFlowHandlerTests(unittest.TestCase):
    """Picking the next people: stored, told one by one, checked against the next stage's role,
    only they may act, cleared when the request comes back."""

    URL = "/api/v1/admin-workspace/workflow/requests"

    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, autoflush=False, autocommit=False)
        with self.Session() as db:
            db.add_all([
                User(username="manager", password_hash="x", display_name="运营经理", role="mgr"),
                User(username="fin_a", password_hash="x", display_name="财务 A", role="fin"),
                User(username="fin_b", password_hash="x", display_name="财务 B", role="fin"),
                User(username="fin_gone", password_hash="x", display_name="财务 离职", role="fin", is_active=False),
                User(username="hr_x", password_hash="x", display_name="人事 X", role="hr"),
                User(username="root", password_hash="x", display_name="管理员", role="admin"),
                User(username="root2", password_hash="x", display_name="行政二", role="admin"),
            ])
            db.commit()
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

    def _as(self, role, username):
        self.user.role, self.user.username = role, username

    def _create(self, **extra):
        # price_change_notice: finance_review (fin) → admin_draft (admin) → sent
        return self.client.post(self.URL, json={"request_type": "price_change_notice", "title": "Q4 价格调整", **extra})

    def _move(self, rid, **body):
        return self.client.post(f"{self.URL}/{rid}/transition", json=body)

    def test_handlers_must_hold_the_next_stage_role(self):
        self._as("mgr", "manager")
        r = self._create(handlers=["hr_x"])  # the first stage is finance: HR cannot be picked for it
        self.assertEqual(r.status_code, 422, r.text)
        self.assertIn("下一步由财务处理，人事 X 不是该部门的人", r.json()["detail"])
        self.assertEqual(self._create(handlers=["fin_gone"]).status_code, 422)   # inactive
        self.assertEqual(self._create(handlers=["ghost"]).status_code, 422)      # unknown
        self.assertEqual(self._create(handlers=[f"u{i}" for i in range(11)]).status_code, 422)  # too many
        # an admin may always be picked, and a single pick fills the old one-person field
        r = self._create(handlers=["root"])
        self.assertEqual(r.status_code, 201, r.text)
        body = r.json()
        self.assertEqual((body["handlers"], body["handler_names"], body["current_owner_username"]), (["root"], ["管理员"], "root"))
        self.assertEqual((body["current_stage"], body["next_stage"], body["next_stage_role"]), ("finance_review", "admin_draft", "admin"))
        # the named admin may approve the finance stage; the finance people were not picked and may not
        self._as("fin", "fin_a")
        self.assertEqual(self.client.get(f"{self.URL}/{body['id']}").json()["allowed_actions"], [])
        self._as("admin", "root")
        self.assertEqual(self.client.get(f"{self.URL}/{body['id']}").json()["allowed_actions"], ["approve", "return", "reject"])

    def test_approve_with_handlers_stores_notifies_each_and_limits_who_may_act(self):
        self._as("mgr", "manager")
        row = self._create().json()
        self.assertEqual((row["handlers"], row["current_owner_username"]), ([], None))
        with self.Session() as db:
            self.assertIsNotNone(db.scalar(select(SystemMessage).where(SystemMessage.recipient_role == "fin")))  # nobody picked: the role
            before = db.scalar(select(func.count()).select_from(SystemMessage))
        # finance approves and hands the drafting step to two named 行政 people
        self._as("fin", "fin_a")
        r = self._move(row["id"], action="approve", note="已核对", handlers=["root", "root2"])
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual((body["current_stage"], body["handlers"], body["handler_names"]),
                         ("admin_draft", ["root", "root2"], ["管理员", "行政二"]))
        self.assertIsNone(body["current_owner_username"])  # two people: no single owner
        with self.Session() as db:
            stored = db.get(AdminWorkflowRequest, row["id"])
            self.assertEqual(stored.handlers_json, '["root", "root2"]')
            direct = db.scalars(select(SystemMessage).where(SystemMessage.recipient.in_(["root", "root2"]))).all()
            self.assertEqual(sorted(m.recipient for m in direct), ["root", "root2"])
            self.assertTrue(all("已指定由你处理" in m.body for m in direct))
            # exactly the two direct messages, no admin-role broadcast
            self.assertEqual(db.scalar(select(func.count()).select_from(SystemMessage)) - before, 2)
            self.assertIsNone(db.scalar(select(SystemMessage).where(SystemMessage.recipient_role == "admin")))
        # a third 行政 account sees it (admins see everything) but has nothing to do and cannot act
        self._as("admin", "root3")
        listed = self.client.get(self.URL).json()
        self.assertEqual([x["allowed_actions"] for x in listed if x["id"] == row["id"]], [[]])
        self.assertEqual(self._move(row["id"], action="save_draft", document_subject="x").status_code, 403)
        # the named ones can, and the list query finds the request for them through handlers_json
        self._as("admin", "root2")
        listed = self.client.get(self.URL).json()
        self.assertEqual([x["allowed_actions"] for x in listed if x["id"] == row["id"]], [["save_draft", "send", "return"]])
        detail = self.client.get(f"{self.URL}/{row['id']}")
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json()["handler_names"], ["管理员", "行政二"])
        self.assertEqual(self._move(row["id"], action="save_draft", document_subject="通知", document_body="正文").status_code, 200)

    def test_named_handler_only_then_role_broadcast_and_return_clears_them(self):
        self._as("mgr", "manager")
        row = self._create(handlers=["fin_a"]).json()
        self.assertEqual(row["current_owner_username"], "fin_a")
        with self.Session() as db:
            self.assertIsNotNone(db.scalar(select(SystemMessage).where(SystemMessage.recipient == "fin_a")))
            self.assertIsNone(db.scalar(select(SystemMessage).where(SystemMessage.recipient_role == "fin")))
        # a finance colleague who was not picked may look at it but has nothing to do and cannot act
        self._as("fin", "fin_b")
        self.assertEqual([x["allowed_actions"] for x in self.client.get(self.URL).json()], [[]])
        self.assertEqual(self._move(row["id"], action="approve").status_code, 403)
        self._as("fin", "fin_a")
        self.assertEqual([x["allowed_actions"] for x in self.client.get(self.URL).json()], [["approve", "return", "reject"]])
        r = self._move(row["id"], action="approve")  # nobody picked for the next stage
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((r.json()["handlers"], r.json()["current_owner_username"]), ([], None))
        with self.Session() as db:  # the 行政 role as a whole is told
            self.assertIsNotNone(db.scalar(select(SystemMessage).where(SystemMessage.recipient_role == "admin")))
        self._as("admin", "root")
        self.assertEqual(self.client.get(f"{self.URL}/{row['id']}").json()["allowed_actions"], ["save_draft", "send", "return"])
        back = self._move(row["id"], action="return", note="缺少依据", handlers=["fin_b"])  # handlers are ignored on return
        self.assertEqual(back.status_code, 200, back.text)
        self.assertEqual((back.json()["status"], back.json()["handlers"], back.json()["next_stage"]), ("returned", [], None))
        with self.Session() as db:
            self.assertEqual(db.get(AdminWorkflowRequest, row["id"]).handlers_json, "[]")


if __name__ == "__main__":
    unittest.main()
