import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base, get_db
from backend.middleware.auth import get_current_user
from backend.models import *  # noqa: F401,F403 - register existing tables and FK targets
from backend.routers.admin_workspace import (
    CommunicationCreate,
    WorkItemCreate,
    WorkItemUpdate,
    _admin_only,
    router,
)


class AdminWorkspaceTests(unittest.TestCase):
    def test_workspace_is_admin_only(self):
        _admin_only(SimpleNamespace(role="admin"))
        for role in ("hr", "fin", "mgr", "worker", "client"):
            with self.subTest(role=role), self.assertRaises(HTTPException) as denied:
                _admin_only(SimpleNamespace(role=role))
            self.assertEqual(denied.exception.status_code, 403)

    def test_item_requires_a_known_category_and_valid_status(self):
        valid = WorkItemCreate(category="government", title="回复 Finanzamt", details={"agency": "Finanzamt"})
        self.assertEqual(valid.category, "government")
        self.assertEqual(valid.details["agency"], "Finanzamt")

        with self.assertRaises(ValidationError):
            WorkItemCreate(category="unknown", title="不应保存")
        with self.assertRaises(ValidationError):
            WorkItemCreate(category="tax", title="错误状态", status="sent")
        with self.assertRaises(ValidationError):
            WorkItemUpdate(priority="critical")
        with self.assertRaises(ValidationError):
            WorkItemUpdate(title="   ")

    def test_item_details_are_bounded_and_must_be_an_object(self):
        with self.assertRaises(ValidationError):
            WorkItemCreate(category="strategy", title="超长信息", details={"memo": "x" * 21_000})
        with self.assertRaises(ValidationError):
            WorkItemCreate(category="strategy", title="   ")

    def test_communication_requires_summary_and_known_channel(self):
        row = CommunicationCreate(direction="inbound", channel="portal", summary="收到补件要求")
        self.assertEqual(row.direction, "inbound")
        with self.assertRaises(ValidationError):
            CommunicationCreate(channel="sms", summary="未知渠道")
        with self.assertRaises(ValidationError):
            CommunicationCreate(channel="email", summary="   ")


class AdminWorkspaceApiTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, autoflush=False, autocommit=False)
        self.user = SimpleNamespace(id=1, role="admin", username="admin", display_name="试运行管理员")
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

    def test_admin_item_due_communications_attachments_and_role_scope(self):
        due = (datetime.now(ZoneInfo("Europe/Berlin")).date() + timedelta(days=2)).isoformat()
        created = self.client.post("/api/v1/admin-workspace/items", json={
            "category": "government",
            "title": "政府来文回复",
            "organization": "Finanzamt Köln",
            "reference_no": "AZ-TEST-01",
            "owner": "行政",
            "due_date": due,
            "details": {"agency": "Finanzamt", "response_deadline": due},
            "summary": "准备并提交补充材料",
        })
        self.assertEqual(created.status_code, 201, created.text)
        item = created.json()
        item_id = item["id"]
        self.assertEqual(item["category_label"], "政府往来")
        self.assertEqual(self.client.get("/api/v1/admin-workspace/summary").json()["due_7_days"], 1)

        completed = self.client.put(f"/api/v1/admin-workspace/items/{item_id}", json={"status": "completed"})
        self.assertEqual(completed.status_code, 200, completed.text)
        self.assertIsNotNone(completed.json()["completed_at"])
        reopened = self.client.put(f"/api/v1/admin-workspace/items/{item_id}", json={"status": "open"})
        self.assertEqual(reopened.status_code, 200, reopened.text)
        self.assertIsNone(reopened.json()["completed_at"])

        communication = self.client.post(
            f"/api/v1/admin-workspace/items/{item_id}/communications",
            json={"direction": "outbound", "channel": "email", "subject": "补充材料",
                  "summary": "已发送给税务部门", "next_action": "等待回复"},
        )
        self.assertEqual(communication.status_code, 201, communication.text)
        self.assertEqual(len(self.client.get(
            f"/api/v1/admin-workspace/items/{item_id}/communications"
        ).json()), 1)

        upload = self.client.post(
            f"/api/v1/admin-workspace/items/{item_id}/attachments",
            files={"file": ("test.pdf", b"%PDF-1.4 test", "application/pdf")},
        )
        self.assertEqual(upload.status_code, 201, upload.text)
        attachment = upload.json()
        file_path = f"/api/v1/admin-workspace/items/{item_id}/attachments/{attachment['id']}/file"
        self.assertEqual(self.client.get(file_path).status_code, 200)
        self.assertEqual(self.client.delete(
            f"/api/v1/admin-workspace/items/{item_id}/attachments/{attachment['id']}"
        ).status_code, 200)

        self.user.role = "worker"
        self.assertEqual(self.client.get("/api/v1/admin-workspace/items").status_code, 403)


if __name__ == "__main__":
    unittest.main()
