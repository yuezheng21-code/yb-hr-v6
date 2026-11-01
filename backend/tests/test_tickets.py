"""工单: anyone reports from a page, IT takes it, hands it back for verification, the requester confirms or reopens;
votes, comments, notifications, the Markdown export for the developer."""
import json
import unittest
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.message import SystemMessage
from backend.models.user import User
from backend.routers import tickets as R


class TicketTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.admin = User(username="it", password_hash="x", display_name="IT", role="admin")
        self.fin = User(username="fin", password_hash="x", display_name="Fin", role="fin")
        self.hr = User(username="hr", password_hash="x", display_name="HR", role="hr")
        self.db.add_all([self.admin, self.fin, self.hr])
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def _create(self, **kw):
        body = dict(kind="bug", title="锁定工资月报 409", description="点锁定提示工时已在 2026-08 结算过", page_path="/finance?tab=payroll", page_label="工资月",
                    context={"browser": "Chrome", "last_error": "POST /api/v1/finance/payroll/2026-09/close → 409 …"}, priority="high")
        body.update(kw)
        return R.create(R.TicketIn(**body), self.fin, self.db)

    def test_lifecycle(self):
        t = self._create()
        self.assertTrue(t["ticket_no"].startswith("IT-"))
        self.assertEqual((t["status"], t["context"]["role"]), ("new", "fin"))
        msg = self.db.scalar(select(SystemMessage).where(SystemMessage.recipient_role == "admin"))
        self.assertIn(t["ticket_no"], msg.subject)
        self.assertEqual(msg.priority, "high")
        # the requester cannot accept; IT can
        with self.assertRaises(HTTPException):
            R.update(t["id"], R.UpdateIn(status="accepted"), self.fin, self.db)
        d = R.update(t["id"], R.UpdateIn(status="accepted", planned_for="2026-11"), self.admin, self.db)
        self.assertEqual((d["status"], d["assignee"], d["planned_for"]), ("accepted", "it", "2026-11"))
        self.assertIsNotNone(d["accepted_at"])
        R.update(t["id"], R.UpdateIn(status="waiting", note="请截图"), self.admin, self.db)
        R.comment(t["id"], R.CommentIn(body="截图在附件"), self.fin, self.db)       # the answer re-queues the ticket
        self.assertEqual(R.detail(t["id"], self.fin, self.db)["status"], "accepted")
        R.update(t["id"], R.UpdateIn(status="in_progress"), self.admin, self.db)
        R.update(t["id"], R.UpdateIn(status="testing", resolution="重新生成工资条后锁定"), self.admin, self.db)
        notes = [m for m in self.db.scalars(select(SystemMessage).where(SystemMessage.recipient == "fin")).all()]
        self.assertTrue(any("待提出人验证" in m.subject for m in notes))
        # the requester verifies
        d = R.update(t["id"], R.UpdateIn(status="done", note="好了"), self.fin, self.db)
        self.assertEqual(d["status"], "done")
        self.assertIsNotNone(d["resolved_at"])
        st = R.stats(self.admin, self.db)
        self.assertEqual((st["by_status"]["done"], st["open"]), (1, 0))

    def test_rejection_needs_reason_and_visibility(self):
        t = self._create(kind="feature", title="工作包要能填最低承诺量", description="客户保底量", priority="normal")
        with self.assertRaises(HTTPException):
            R.update(t["id"], R.UpdateIn(status="rejected"), self.admin, self.db)
        R.update(t["id"], R.UpdateIn(status="rejected", resolution="合同里已有，不做"), self.admin, self.db)
        with self.assertRaises(HTTPException):          # another user cannot read a rejected ticket that is not on the board
            R.detail(t["id"], self.hr, self.db)
        with self.assertRaises(HTTPException):
            R.list_tickets("all", None, None, None, 300, self.hr, self.db)
        self.assertEqual(len(R.list_tickets("mine", None, None, None, 300, self.fin, self.db)), 1)
        self.assertEqual(R.list_tickets("board", None, None, None, 300, self.hr, self.db), [])

    def test_votes_board_and_export(self):
        t = self._create(kind="feature", title="现金账收据批量上传", description="每次只能一张", priority="normal")
        R.update(t["id"], R.UpdateIn(status="accepted"), self.admin, self.db)
        self.assertEqual(R.vote(t["id"], self.hr, self.db), {"votes": 1, "voted": True})
        self.assertEqual(R.vote(t["id"], self.fin, self.db)["votes"], 2)
        self.assertEqual(R.vote(t["id"], self.hr, self.db), {"votes": 1, "voted": False})   # toggle
        board = R.list_tickets("board", None, None, None, 300, self.hr, self.db)
        self.assertEqual(len(board), 1)
        self.assertNotIn("context", board[0])
        self.assertTrue(board[0]["voted"] is False)
        R.comment(t["id"], R.CommentIn(body="财务也需要"), self.fin, self.db)
        md = R.export_markdown("new,accepted,in_progress", self.admin, self.db)
        self.assertIn("现金账收据批量上传", md)
        self.assertIn("👍 1", md)
        self.assertIn("财务也需要", md)
        with self.assertRaises(HTTPException):
            R.export_markdown("new", self.fin, self.db)
        self.assertEqual(json.loads(self.db.scalar(select(R.Ticket).where(R.Ticket.id == t["id"])).context_json)["browser"], "Chrome")

    def test_meta(self):
        m = R.meta(self.fin, self.db)
        self.assertFalse(m["is_handler"])
        self.assertIn("bug", m["kinds"])
        self.assertTrue(R.meta(self.admin, self.db)["is_handler"])

    def test_assignee_match_is_exact_not_a_like_pattern(self):
        it_a = User(username="it_a", password_hash="x", display_name="IT A", role="admin")   # _ is a LIKE wildcard
        it_dash = User(username="it-a", password_hash="x", display_name="IT dash", role="admin")
        it_pct = User(username="it%", password_hash="x", display_name="IT pct", role="admin")
        self.db.add_all([it_a, it_dash, it_pct])
        self.db.commit()
        t = self._create()
        R.update(t["id"], R.UpdateIn(assignees=["it-a", "it"]), self.admin, self.db)
        self.assertEqual([x["id"] for x in R.list_tickets("mine", None, None, None, 300, it_dash, self.db)], [t["id"]])
        self.assertEqual(R.list_tickets("mine", None, None, None, 300, it_a, self.db), [])
        self.assertEqual(R.list_tickets("mine", None, None, None, 300, it_pct, self.db), [])

    def test_assignees_list_notifies_each_and_shows_in_their_mine_tab(self):
        it2 = User(username="it2", password_hash="x", display_name="IT 二", role="admin")
        self.db.add(it2)
        self.db.commit()
        t = self._create()
        with self.assertRaises(HTTPException):  # only IT accounts can be handlers
            R.update(t["id"], R.UpdateIn(assignees=["hr"]), self.admin, self.db)
        with self.assertRaises(HTTPException):
            R.update(t["id"], R.UpdateIn(assignees=["nobody"]), self.admin, self.db)
        d = R.update(t["id"], R.UpdateIn(status="accepted", assignees=["it2", "it"]), self.admin, self.db)
        self.assertEqual((d["assignees"], d["assignee"]), (["it2", "it"], "it2"))
        self.assertEqual(self.db.scalar(select(R.Ticket).where(R.Ticket.id == t["id"])).assignee, "it2,it")
        told = self.db.scalars(select(SystemMessage).where(SystemMessage.recipient == "it2")).all()
        self.assertEqual(len(told), 1)
        self.assertIn("交给你处理", told[0].subject)
        self.assertIsNone(self.db.scalar(select(SystemMessage).where(SystemMessage.recipient == "it")))  # not the one acting
        # the second handler finds it under 我的工单, a bystander does not; the handler may open it
        self.assertEqual([x["id"] for x in R.list_tickets("mine", None, None, None, 300, it2, self.db)], [t["id"]])
        self.assertEqual(R.list_tickets("mine", None, None, None, 300, self.hr, self.db), [])
        self.assertEqual(R.detail(t["id"], it2, self.db)["assignees"], ["it2", "it"])
        # saving the same list again does not message anybody twice; the old single field still works
        R.update(t["id"], R.UpdateIn(assignees=["it2", "it"]), self.admin, self.db)
        self.assertEqual(len(self.db.scalars(select(SystemMessage).where(SystemMessage.recipient == "it2")).all()), 1)
        d = R.update(t["id"], R.UpdateIn(assignee="it"), self.admin, self.db)
        self.assertEqual((d["assignees"], d["assignee"]), (["it"], "it"))
        self.assertEqual(R.list_tickets("mine", None, None, None, 300, it2, self.db), [])
        # a username that is only part of another name is not matched
        t2 = self._create(title="第二张")
        R.update(t2["id"], R.UpdateIn(assignees=["it2"]), self.admin, self.db)
        self.assertEqual([x["id"] for x in R.list_tickets("mine", None, None, None, 300, self.admin, self.db)], [t["id"]])


if __name__ == "__main__":
    unittest.main()
