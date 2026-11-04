"""待办中心: one personal list computed from the channels' own rules — a finance user sees the workflow request
waiting for finance, their ticket waiting for verification, the overdue obligation of their department, the failed
mail and the stale letter, and the unread count; IT sees the tickets to handle; a worker gets an empty, valid answer."""
import unittest
from datetime import datetime, timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.compliance import ComplianceObligation
from backend.models.mail import OutboundMail, PostalLetter
from backend.models.message import SystemMessage
from backend.models.user import User
from backend.models.work_job import LiveIssue
from backend.routers import admin_flows as F
from backend.routers import inbox as I
from backend.routers import messages as MS
from backend.routers import tickets as T
from backend.services.access import business_date


class InboxTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.admin = User(username="it", password_hash="x", display_name="IT", role="admin")
        self.fin = User(username="fin", password_hash="x", display_name="Fin", role="fin")
        self.mgr = User(username="mgr", password_hash="x", display_name="运营经理", role="mgr")
        self.worker = User(username="w", password_hash="x", display_name="W", role="worker")
        self.db.add_all([self.admin, self.fin, self.mgr, self.worker])
        self.db.commit()
        # a workflow request waiting for finance (price notice: finance_review first), raised by the operations manager
        self.flow = F.create_workflow_request(F.WorkflowCreate(request_type="price_change_notice", title="Q4 仓储服务价格调整", priority="high"),
                                              None, self.mgr, self.db)
        # a ticket by finance that IT handed back for verification, and a brand-new one nobody took
        t = T.create(T.TicketIn(kind="bug", title="锁定工资月报 409", description="点锁定提示工时已结算", priority="normal"), self.fin, self.db)
        T.update(t["id"], T.UpdateIn(status="accepted"), self.admin, self.db)
        T.update(t["id"], T.UpdateIn(status="in_progress"), self.admin, self.db)
        T.update(t["id"], T.UpdateIn(status="testing", resolution="重新生成后锁定"), self.admin, self.db)
        self.testing = t
        self.new_ticket = T.create(T.TicketIn(kind="feature", title="工作包要能填最低承诺量", description="客户保底量", priority="normal"), self.mgr, self.db)
        # one unread direct message for finance
        self.db.add(SystemMessage(sender="hr", sender_display="HR", recipient="fin", subject="请看", body="x", msg_type="notice"))
        # an obligation of the finance department overdue since yesterday, and one of HR due in 10 days
        today = business_date()
        self.db.add(ComplianceObligation(code="UST_VA", category="tax", title="增值税预申报", frequency="monthly", owner_dept="fin",
                                         next_due=today - timedelta(days=1), status="open", updated_by="system"))
        self.db.add(ComplianceObligation(code="DGUV", category="safety", title="DGUV 年度申报", frequency="yearly", owner_dept="hr",
                                         next_due=today + timedelta(days=10), status="open", updated_by="system"))
        # a failed e-mail by finance and a letter handed over 12 days ago with no delivery recorded
        self.db.add(OutboundMail(from_address="finance@yb.example", to="ap@amazon.example", subject="Rechnung", body="x", status="failed",
                                 error="535 auth failed", sent_by="fin", sent_by_display="Fin"))
        self.db.add(PostalLetter(letter_no="BR-2026-0001", recipient_name="Max", recipient_address="Weg 1", subject="Mahnung", status="handed_over",
                                 created_by="fin", created_at=datetime.utcnow() - timedelta(days=12), sent_at=datetime.utcnow() - timedelta(days=12)))
        # an unclaimed severe site problem
        now = datetime.utcnow()
        self.db.add(LiveIssue(key="job_overdue:1", category="job_overdue", severity="bad", warehouse_code="DUS", title="超时：卸柜 A", detail="截止 10:00",
                              status="open", first_seen=now, last_seen=now))
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def _by_key(self, response):
        return {g["key"]: g for g in response["groups"]}

    def test_finance_sees_what_waits_for_finance(self):
        r = I.inbox(self.fin, self.db)
        g = self._by_key(r)
        self.assertEqual(g["flows_mine"]["count"], 1)
        item = g["flows_mine"]["items"][0]
        self.assertIn("Q4 仓储服务价格调整", item["title"])
        self.assertEqual((item["sev"], item["href"], item["kind"]), ("bad", f"/admin-flows?open={self.flow['id']}", "flow"))   # high priority → red; the link opens that request
        self.assertIn("财务确认", item["sub"])
        self.assertEqual(g["flows_requested"]["count"], 0)
        self.assertEqual(g["tickets_mine"]["count"], 1)
        self.assertTrue(g["tickets_mine"]["items"][0]["title"].startswith("请验收"))
        self.assertEqual(g["tickets_mine"]["items"][0]["href"], f"/tickets?open={self.testing['id']}")
        self.assertNotIn("tickets_handle", g)                    # finance is not IT
        self.assertNotIn("issues", g)                            # finance does not dispatch
        self.assertEqual([i["title"] for i in g["compliance"]["items"]], ["增值税预申报"])   # own department only
        self.assertEqual(g["compliance"]["items"][0]["sev"], "bad")
        self.assertEqual(g["mail"]["count"], 2)
        self.assertEqual({i["kind"] for i in g["mail"]["items"]}, {"mail", "letter"})
        for it in g["mail"]["items"]:   # the link opens that failed mail / that letter, not just the list
            self.assertEqual(it["href"], f"/mail?tab={'outbox' if it['kind'] == 'mail' else 'letters'}&open={it['id']}")
        self.assertEqual(g["messages"]["count"], MS.unread_count(self.fin, self.db)["unread"])
        self.assertGreaterEqual(g["messages"]["count"], 1)
        self.assertEqual(r["total"], sum(x["count"] for x in r["groups"]))
        self.assertEqual(I.count(self.fin, self.db), {"total": r["total"]})
        self.assertTrue(r["generated_at"].endswith("Z"))
        for grp in r["groups"]:
            for it in grp["items"]:
                self.assertEqual(set(it), {"id", "kind", "title", "sub", "href", "at", "sev"})
                self.assertIn(it["sev"], ("bad", "warn", "ok"))

    def test_it_sees_tickets_to_handle_and_site_problems(self):
        g = self._by_key(I.inbox(self.admin, self.db))
        handle = g["tickets_handle"]
        self.assertEqual(handle["count"], 2)                      # the new unassigned one and the testing one assigned to "it"
        by_id = {i["id"]: i for i in handle["items"]}
        self.assertEqual(by_id[self.new_ticket["id"]]["sev"], "warn")
        self.assertEqual(by_id[self.testing["id"]]["sev"], "ok")   # waiting on the requester, not on IT
        self.assertEqual(by_id[self.new_ticket["id"]]["href"], f"/tickets?tab=all&open={self.new_ticket['id']}")
        self.assertEqual(g["flows_mine"]["count"], 0)             # the request waits for finance, not for 行政
        self.assertEqual(g["issues"]["count"], 1)
        self.assertEqual((g["issues"]["items"][0]["sev"], g["issues"]["items"][0]["href"]), ("bad", "/issue-monitor"))
        self.assertIn("没人认领", g["issues"]["items"][0]["sub"])
        self.assertEqual({i["title"] for i in g["compliance"]["items"]}, {"增值税预申报", "DGUV 年度申报"})   # 行政 sees every department
        self.assertEqual(g["mail"]["count"], 2)

    def test_requester_sees_returned_request_and_named_handler_is_honoured(self):
        # finance returns the request: it leaves finance's list and shows up for the manager who raised it
        self.assertEqual(self._by_key(I.inbox(self.mgr, self.db))["flows_requested"]["count"], 0)
        F.transition_workflow_request(self.flow["id"], F.WorkflowTransition(action="return", note="利润口径不对"), self.fin, self.db)
        self.assertEqual(self._by_key(I.inbox(self.fin, self.db))["flows_mine"]["count"], 0)
        back = self._by_key(I.inbox(self.mgr, self.db))["flows_requested"]
        self.assertEqual(back["count"], 1)
        self.assertTrue(back["items"][0]["title"].startswith("已退回"))
        # a request handed to one named finance colleague is not "mine" for the other finance user
        fin2 = User(username="fin2", password_hash="x", display_name="Fin Two", role="fin")
        self.db.add(fin2)
        self.db.commit()
        F.create_workflow_request(F.WorkflowCreate(request_type="price_change_notice", title="只给 fin2", handlers=["fin2"]), None, self.mgr, self.db)
        self.assertEqual(self._by_key(I.inbox(self.fin, self.db))["flows_mine"]["count"], 0)
        self.assertEqual(self._by_key(I.inbox(fin2, self.db))["flows_mine"]["count"], 1)

    def test_http_routes_serialise(self):
        """Through the real route: dates and datetimes come out as strings, the count matches, no 500 for any role."""
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from backend.database import get_db
        from backend.middleware.auth import get_current_user
        app = FastAPI()
        app.include_router(I.router)
        app.dependency_overrides[get_db] = lambda: self.db

        def as_user(u):          # a closure, not a defaulted lambda: FastAPI would copy a parameter default (a detached User)
            return lambda: u
        for who in (self.fin, self.admin, self.mgr, self.worker):
            app.dependency_overrides[get_current_user] = as_user(who)
            with TestClient(app) as client:
                page = client.get("/api/v1/inbox")
                self.assertEqual(page.status_code, 200, page.text)
                body = page.json()
                self.assertEqual(client.get("/api/v1/inbox/count").json(), {"total": body["total"]})
                for grp in body["groups"]:
                    self.assertLessEqual(len(grp["items"]), I.LIMIT)
                    for it in grp["items"]:
                        self.assertIsInstance(it["at"], str)
                        self.assertTrue(it["href"].startswith("/"))

    def test_worker_gets_an_empty_valid_answer(self):
        r = I.inbox(self.worker, self.db)
        self.assertEqual(r["total"], 0)
        self.assertEqual([g["key"] for g in r["groups"]], ["messages"])
        self.assertEqual(I.count(self.worker, self.db), {"total": 0})
        # management roles that cannot complete an obligation still see what is overdue, never what is merely due
        ceo = User(username="ceo", password_hash="x", display_name="CEO", role="ceo")
        self.db.add(ceo)
        self.db.commit()
        g = self._by_key(I.inbox(ceo, self.db))
        self.assertEqual([i["title"] for i in g["compliance"]["items"]], ["增值税预申报"])
        self.assertNotIn("flows_mine", g)


if __name__ == "__main__":
    unittest.main()
