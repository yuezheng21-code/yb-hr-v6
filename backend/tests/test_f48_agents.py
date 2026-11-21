"""F-48 (owner, 2026-11-20/21: 「整几个智能体，自己去沟通安排有些事他们内部解决一下，不要等我们一个个去发现」 — 「在这个系统内部整」):
agents inside the system find things, hand them to the agent they belong to, ask the right person, go up the line when
nobody acts, close things themselves once the situation is gone, and bring only decisions to people. They never change
a record."""
import json
import unittest
from datetime import date, datetime, timedelta
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.agents import AgentEvent, AgentItem
from backend.models.employee import Employee
from backend.models.message import SystemMessage
from backend.models.operation import OperationLog
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.routers import agents as R
from backend.services import agent_checks as C
from backend.services import agents as A

DAY = date(2026, 11, 23)                        # a Monday
NOW = datetime(2026, 11, 23, 9, 0)             # 10:00 in Berlin (stored times are UTC)


class AgentTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.db = sessionmaker(bind=engine, autoflush=False)()
        mk = lambda name, role, **kw: User(username=name, password_hash="x", display_name=name.title(), role=role,
                                           is_active=True, account_category="employee", **kw)
        self.admin, self.hr, self.fin = mk("boss", "admin"), mk("hrone", "hr"), mk("finone", "fin")
        self.lead = mk("lead1", "warehouse_manager", bound_warehouse="WH1")
        self.regional = mk("reg1", "regional_manager", bound_zone="RUHR")
        self.director = mk("ops1", "operations_director")
        self.other_lead = mk("lead2", "warehouse_manager", bound_warehouse="WH2")
        self.worker_user = mk("eva", "worker")
        self.db.add_all([self.admin, self.hr, self.fin, self.lead, self.regional, self.director, self.other_lead, self.worker_user,
                         Warehouse(code="WH1", name="One", status="active", zone="RUHR"),
                         Warehouse(code="WH2", name="Two", status="active", zone="RUHR"),
                         Warehouse(code="WH3", name="Three", status="active", zone="RUHR")])
        self.db.flush()
        self.eva = Employee(emp_no="YB-1", name="Eva", source_type="own", status="active", primary_warehouse="WH1",
                            user_id=self.worker_user.id, join_date=date(2026, 1, 5))
        self.db.add(self.eva)
        self.db.commit()
        self.only = None

    def round(self, now=NOW, **kw):
        with mock.patch.object(A, "utcnow", return_value=now), mock.patch.object(A, "local_now", return_value=now + timedelta(hours=1)):
            return A.run(self.db, now=now, only=self.only, **kw)

    def items(self, **where):
        stmt = select(AgentItem)
        for k, v in where.items():
            stmt = stmt.where(getattr(AgentItem, k) == v)
        return self.db.scalars(stmt.order_by(AgentItem.id)).all()

    def events(self, item):
        return [(e.kind, e.text) for e in self.db.scalars(select(AgentEvent).where(AgentEvent.item_id == item.id).order_by(AgentEvent.id))]

    def mail(self, **where):
        stmt = select(SystemMessage).where(SystemMessage.sender_display == A.SENDER)
        for k, v in where.items():
            stmt = stmt.where(getattr(SystemMessage, k) == v)
        return self.db.scalars(stmt.order_by(SystemMessage.id)).all()

    def pending_records(self, code="WH1", n=2, age=4):
        for i in range(n):
            self.db.add(OperationLog(op_no=f"OP-{code}-{i}", employee_id=self.eva.id, emp_no="YB-1", emp_name="Eva", op_code="PICK",
                                     op_label="Pick", work_date=DAY - timedelta(days=age), warehouse_code=code, qty=10, status="pending"))
        self.db.commit()

    # ── the round ──
    def test_a_finding_goes_to_the_site_manager_up_the_line_and_closes_itself(self):
        self.only = {"site.records"}
        self.pending_records()
        out = self.round()
        self.assertEqual((out["new"], out["resolved"], out["failed"]), (1, 0, []))
        item = self.items()[0]
        self.assertEqual((item.agent, item.found_by, item.status, item.assigned_label, item.warehouse_code),
                         ("site", "site", "open", "驻仓经理 Lead1", "WH1"))
        self.assertEqual(json.loads(item.assigned_ids), [self.lead.id])
        told = self.mail(recipient="lead1")
        self.assertEqual(len(told), 1)
        self.assertEqual(told[0].subject, "智能体：1 件事等你处理")
        self.assertIn("现场智能体：WH1 有 2 条作业记录 3 天以上没审批", told[0].body)
        self.assertFalse(self.mail(recipient="lead2"))                                   # another site's manager: nothing
        # the next round finds the same: no second item, no second message the same day
        self.round(now=NOW + timedelta(hours=1))
        self.assertEqual((len(self.items()), len(self.mail())), (1, 1))
        # nobody acts within two days: one step up, to the regional manager, who is told
        self.round(now=NOW + timedelta(days=2, hours=1))
        item = self.items()[0]
        self.assertEqual((item.level, item.assigned_label), (1, "区域经理 Reg1"))
        self.assertIn("驻仓经理 Lead1 到 2026-11-25 没处理，现场智能体 往上交给区域经理 Reg1", self.events(item)[-1][1])
        self.assertEqual(len(self.mail(recipient="reg1")), 1)
        # then the operations director, then the administrator, and it stays there
        self.round(now=NOW + timedelta(days=4, hours=2))
        self.round(now=NOW + timedelta(days=6, hours=3))
        self.round(now=NOW + timedelta(days=8, hours=4))
        item = self.items()[0]
        self.assertEqual((item.level, item.assigned_role, item.assigned_label), (3, "admin", "管理员"))
        # the records get approved: the agent closes the item by itself
        for log in self.db.scalars(select(OperationLog)).all():
            log.status = "approved"
        self.db.commit()
        out = self.round(now=NOW + timedelta(days=8, hours=5))
        item = self.items()[0]
        self.assertEqual((out["resolved"], item.status, item.resolution), (1, "resolved", "情况已经不在了"))
        self.assertEqual(self.events(item)[-1], ("resolved", "现场智能体 复查：情况已经不在了，这件事结束。"))

    def test_nobody_is_written_to_before_eight_and_a_site_without_manager_goes_straight_up(self):
        self.only = {"site.records"}
        self.pending_records(code="WH3")
        self.round(now=datetime(2026, 11, 23, 5, 0))                                  # 06:00 in Berlin
        item = self.items()[0]
        self.assertEqual((item.assigned_label, item.told_on), ("区域经理 Reg1", None))
        self.assertIn(("skipped", "WH3 仓没有驻仓经理，直接交给区域经理 Reg1。"), self.events(item))
        self.assertFalse(self.mail())
        self.round(now=datetime(2026, 11, 23, 8, 0))                                  # 09:00: now it goes out
        self.assertEqual(len(self.mail(recipient="reg1")), 1)

    def test_a_site_with_people_and_no_manager_is_a_decision_for_the_operations_director(self):
        self.only = {"site.no_lead"}
        self.db.add(Employee(emp_no="YB-3", name="Cem", source_type="own", status="active", primary_warehouse="WH3"))
        self.db.commit()
        self.round()
        item = self.items()[0]
        self.assertEqual((item.kind, item.assigned_role, item.warehouse_code), ("decision", "operations_director", "WH3"))
        self.assertIn("【要你决定】", self.mail(recipient_role="operations_director")[0].body)

    def test_hr_hands_the_site_part_of_a_first_day_to_the_site_agent(self):
        self.only = {"hr.first_day"}
        ben = Employee(emp_no="YB-2", name="Ben", source_type="own", status="active", primary_warehouse="WH1",
                       join_date=DAY + timedelta(days=1))
        self.db.add(ben)
        self.db.commit()
        with mock.patch("backend.services.hr_readiness.employee_assignment_readiness",
                        return_value={"ready": False, "blockers": ["缺少覆盖派工日期的已签署有效劳动合同",
                                                                   "缺少有效且通过的培训记录：职业安全培训",
                                                                   "没有已发放并由员工签收的必需安全用品"]}):
            self.round()
        hr_item, site_item = self.items()
        self.assertEqual((hr_item.agent, hr_item.assigned_role, hr_item.severity), ("hr", "hr", "high"))
        self.assertIn("缺少覆盖派工日期的已签署有效劳动合同", hr_item.detail)
        self.assertEqual((site_item.agent, site_item.found_by, site_item.assigned_label), ("site", "hr", "驻仓经理 Lead1"))
        self.assertIn(("handed", "人事智能体 → 现场智能体：培训和安全用品在现场办，交给现场智能体去找驻仓经理"), self.events(site_item))
        self.assertNotIn("劳动合同", site_item.detail)
        self.assertTrue(self.mail(recipient_role="hr") and self.mail(recipient="lead1"))
        # HR sees both (it handed one over), the site manager only the site part
        self.assertTrue(A.may_see(self.db, self.hr, site_item) and A.may_see(self.db, self.hr, hr_item))
        self.assertEqual((A.may_see(self.db, self.lead, site_item), A.may_see(self.db, self.lead, hr_item)), (True, False))
        self.assertFalse(A.may_see(self.db, self.other_lead, site_item))

    def test_people_claim_say_done_or_leave_it(self):
        self.only = {"site.records"}
        self.pending_records()
        self.round()
        item = self.items()[0]
        with mock.patch.object(A, "utcnow", return_value=NOW + timedelta(hours=2)):
            R.claim(item.id, self.lead, self.db)
        self.assertEqual(item.claimed_by, "Lead1")
        self.round(now=NOW + timedelta(days=2, hours=1))                                 # claimed: more time, not gone up
        self.assertEqual(self.items()[0].level, 0)
        # "done" while it is not: checked at once, still there
        with mock.patch.object(A, "utcnow", return_value=NOW + timedelta(days=2, hours=2)), \
                mock.patch.object(A, "local_now", return_value=NOW + timedelta(days=2, hours=3)):
            out = R.done(item.id, R.NoteIn(note="erledigt"), self.lead, self.db)
        self.assertEqual(out["status"], "open")
        self.assertEqual(self.events(item)[-1][0], "still_there")
        for log in self.db.scalars(select(OperationLog)).all():
            log.status = "approved"
        self.db.commit()
        with mock.patch.object(A, "local_now", return_value=NOW + timedelta(days=2, hours=4)):
            out = R.done(item.id, R.NoteIn(), self.lead, self.db)
        self.assertEqual(out["status"], "resolved")
        # a decision left for a while: not found again before the date, then opened again with the reason
        self.only = {"site.no_lead"}
        self.db.add(Employee(emp_no="YB-3", name="Cem", source_type="own", status="active", primary_warehouse="WH3"))
        self.db.commit()
        self.round()
        decision = self.items(check="site.no_lead")[0]
        with mock.patch.object(A, "local_now", return_value=NOW):
            R.dismiss(decision.id, R.DismissIn(reason="WH3 下个月关仓", days=10), self.director, self.db)
        self.assertEqual((decision.status, decision.resolution), ("dismissed", "Ops1 已决定：WH3 下个月关仓"))
        self.round(now=NOW + timedelta(days=5))
        self.assertEqual(len(self.items(check="site.no_lead")), 1)
        self.round(now=NOW + timedelta(days=11))
        again = self.items(check="site.no_lead")[-1]
        self.assertEqual(again.status, "open")
        self.assertIn("Ops1 已决定：WH3 下个月关仓", dict(self.events(again))["reopened"])
        # somebody outside it may not act on it
        with self.assertRaises(HTTPException) as refused:
            R.claim(again.id, self.fin, self.db)
        self.assertEqual(refused.exception.status_code, 404)

    def test_who_sees_what(self):
        self.only = {"hr.permit", "site.records"}
        self.eva.permit_type, self.eva.permit_valid_until = "residence_permit", DAY + timedelta(days=10)
        self.pending_records()
        self.round()
        names = lambda user, view="open": sorted(i["check"] for i in R.items(view, None, 200, user, self.db))
        self.assertEqual(names(self.admin), ["hr.permit", "site.records"])
        self.assertEqual(names(self.hr), ["hr.permit"])
        self.assertEqual(names(self.hr, "mine"), ["hr.permit"])
        self.assertEqual(names(self.lead), ["site.records"])
        self.assertEqual(names(self.other_lead), [])
        self.assertEqual(names(self.fin), [])
        for outsider in (self.worker_user, User(username="s", password_hash="x", display_name="S", role="sup", is_active=True)):
            with self.assertRaises(HTTPException) as refused:
                R.overview(outsider, self.db)
            self.assertEqual(refused.exception.status_code, 403)
        permit = self.items(check="hr.permit")[0]
        self.assertEqual(permit.severity, "high")
        self.assertIn("的工作许可10 天后到期", permit.title)
        detail = R.item(permit.id, self.hr, self.db)
        self.assertEqual([e["kind"] for e in detail["events"]], ["found", "asked"])
        with self.assertRaises(HTTPException):
            R.item(permit.id, self.lead, self.db)
        board = R.overview(self.hr, self.db)
        self.assertEqual({a["key"]: a["open"] for a in board["agents"]}["hr"], 1)
        self.assertEqual(board["summary"], {"mine": 1, "open": 1, "decisions": 0})
        self.assertIn("不拒绝、不删除、不修改工时记录", board["never"])

    def test_a_failing_check_is_reported_by_the_system_agent_and_the_others_go_on(self):
        boom = A.Check("site.records", "site", "作业记录没审批", lambda db, ctx: 1 / 0)
        with mock.patch.object(C, "CHECKS", [boom] + [c for c in C.CHECKS if c.key == "hr.permit"]):
            out = self.round()
            self.assertEqual(out["failed"], ["site.records"])
            item = self.items(check="sys.checks")[0]
            self.assertEqual((item.agent, item.assigned_role, item.severity), ("sys", "admin", "high"))
            self.assertIn("现场智能体的检查「作业记录没审批」出错", item.title)
        self.only = {"site.records"}
        self.round(now=NOW + timedelta(hours=1))                                        # works again: closed
        self.assertEqual(self.items(check="sys.checks")[0].status, "resolved")

    def test_the_system_agent_reports_failing_jobs_and_a_missing_backup(self):
        # the backup check is kept for later but not in the round (owner, 2026-11-21: 自动备份先不操作)
        self.assertNotIn("sys.backup", {c.key for c in C.CHECKS})
        self.only = {"sys.jobs", "sys.backup"}
        backup = A.Check("sys.backup", "sys", "自动备份", C.backups)
        with mock.patch.object(C, "CHECKS", C.CHECKS + [backup]), \
                mock.patch.dict("os.environ", {"DATABASE_URL": "postgresql://x/y"}), \
                mock.patch("backend.services.backup.configuration", return_value={"enabled": False}):
            self.round(job_failures={"termination(s)": "OperationalError: boom", "salary change(s)": None})
        titles = sorted(i.title for i in self.items())
        self.assertEqual(titles, ["后台任务「离职生效」出错，这一项现在没有自动执行", "自动备份没有开：数据库只有托管平台自带的快照"])
        item = self.items(check="sys.backup")[0]
        self.assertEqual((item.kind, item.assigned_role), ("decision", "admin"))
        # a round started by hand has no job results: the job item stays as it is
        with mock.patch.object(C, "CHECKS", C.CHECKS + [backup]), mock.patch.dict("os.environ", {"DATABASE_URL": "sqlite://"}):
            self.round(now=NOW + timedelta(hours=1))
            self.assertEqual(self.items(check="sys.jobs")[0].status, "open")
            self.round(now=NOW + timedelta(hours=2), job_failures={"termination(s)": None})
        self.assertEqual(self.items(check="sys.jobs")[0].status, "resolved")
        self.assertEqual(self.items(check="sys.backup")[0].status, "resolved")            # a test database has no backup to keep

    def test_payroll_hands_unapproved_site_hours_to_the_site_and_keeps_finance_for_itself(self):
        from backend.models.timesheet import Timesheet
        self.only = {"pay.timesheets"}
        for i, status in enumerate(("wh_pending", "draft", "fin_pending")):
            self.db.add(Timesheet(ts_no=f"TS-{i}", employee_id=self.eva.id, emp_no="YB-1", emp_name="Eva",
                                  work_date=date(2026, 11, 20), warehouse_code="WH1", hours=8, approval_status=status))
        self.db.commit()
        self.round(now=datetime(2026, 11, 27, 9, 0))                                   # three days before the month ends
        site = self.items(check="pay.timesheets", agent="site")[0]
        fin = self.items(check="pay.timesheets", agent="pay")[0]
        self.assertEqual((site.found_by, site.assigned_label), ("pay", "驻仓经理 Lead1"))
        self.assertIn("2026-11 工资月（3 天后截止）：WH1 还有 2 条工时没审", site.title)
        self.assertEqual((fin.assigned_role, fin.title), ("fin", "2026-11 工资月（3 天后截止）：1 条工时等财务审批"))
        # earlier in the month: nothing
        self.db.query(AgentItem).delete()
        self.db.commit()
        self.round(now=datetime(2026, 11, 10, 9, 0))
        self.assertEqual(self.items(), [])

    def test_the_agents_never_change_a_record(self):
        """Everything a round writes is its own: items, their timeline, its runs and messages."""
        self.only = None
        self.pending_records()
        self.eva.permit_type, self.eva.permit_valid_until = "residence_permit", DAY - timedelta(days=3)
        self.db.commit()
        from sqlalchemy import event as sa_event
        touched = set()

        def watch(session, flush_context, instances):
            for obj in list(session.new) + list(session.dirty) + list(session.deleted):
                touched.add(type(obj).__name__)
        sa_event.listen(self.db, "before_flush", watch)
        try:
            self.round()
            self.round(now=NOW + timedelta(days=3))
        finally:
            sa_event.remove(self.db, "before_flush", watch)
        self.assertTrue(touched)
        self.assertLessEqual(touched, {"AgentItem", "AgentEvent", "AgentRun", "SystemMessage"})
        self.assertEqual(self.db.get(Employee, self.eva.id).permit_valid_until, DAY - timedelta(days=3))

    def test_pausing_an_agent_and_starting_a_round_are_for_the_administrator(self):
        with self.assertRaises(HTTPException):
            R.pause("site", R.PauseIn(paused=True), self.hr, self.db)
        self.assertEqual(R.pause("site", R.PauseIn(paused=True), self.admin, self.db), {"agent": "site", "paused": True})
        self.pending_records()
        self.round()
        self.assertEqual(self.items(check="site.records"), [])
        R.pause("site", R.PauseIn(paused=False), self.admin, self.db)
        self.round(now=NOW + timedelta(hours=1))
        self.assertEqual(len(self.items(check="site.records")), 1)
        with self.assertRaises(HTTPException):
            R.run_now(self.hr, self.db)


class CheckTests(unittest.TestCase):
    """The checks read the right things."""

    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.db = sessionmaker(bind=engine, autoflush=False)()
        self.ctx = A.Context(today=DAY, now=NOW, reader=A._reader())

    def test_permits_ids_and_new_people_without_login(self):
        self.db.add_all([
            Employee(emp_no="A", name="Expired", status="active", source_type="own", permit_type="visa", permit_valid_until=DAY - timedelta(days=2)),
            Employee(emp_no="B", name="Later", status="active", source_type="own", permit_type="visa", permit_valid_until=DAY + timedelta(days=60)),
            Employee(emp_no="C", name="EU", status="active", source_type="own", permit_type="not_required", permit_valid_until=DAY),
            Employee(emp_no="D", name="Supplier", status="active", source_type="supplier", permit_type="visa", permit_valid_until=DAY),
            Employee(emp_no="E", name="Gone", status="inactive", source_type="own", permit_type="visa", permit_valid_until=DAY),
            Employee(emp_no="F", name="Card", status="active", source_type="own", id_valid_until=DAY + timedelta(days=20)),
            Employee(emp_no="G", name="New", status="active", source_type="own", join_date=DAY + timedelta(days=5)),
            Employee(emp_no="H", name="Old", status="active", source_type="own", join_date=DAY - timedelta(days=400)),
        ])
        self.db.commit()
        permits = C.permits(self.db, self.ctx)
        self.assertEqual([(f.title, f.severity) for f in permits], [("Expired（A）的工作许可已过期 2 天（2026-11-21）", "high")])
        self.assertEqual([f.title for f in C.id_documents(self.db, self.ctx)], ["Card（F）的身份证件20 天后到期（2026-12-13）"])
        self.assertEqual([f.title for f in C.new_without_login(self.db, self.ctx)], ["新人New（G）没有登录账号"])

    def test_accounts_that_do_not_fit_the_roster(self):
        off = User(username="carl", password_hash="x", display_name="Carl", role="worker", is_active=False)
        orphan = User(username="dora", password_hash="x", display_name="Dora", role="worker", is_active=True)
        self.db.add_all([off, orphan])
        self.db.flush()
        self.db.add(Employee(emp_no="C1", name="Carl", status="active", source_type="own", user_id=off.id))
        self.db.commit()
        titles = sorted(f.title for f in C.accounts(self.db, self.ctx))
        self.assertEqual(titles, ["Carl（C1）在职，但登录账号 carl 已停用", "工人账号 dora（Dora）没有对应的员工档案"])

    def test_every_agent_has_checks_and_every_check_an_agent(self):
        self.assertEqual({c.agent for c in C.CHECKS}, set(A.AGENTS))
        self.assertEqual(len({c.key for c in C.CHECKS}), len(C.CHECKS))
        for chk in C.CHECKS:
            self.assertTrue(chk.key.startswith(chk.agent + "."), chk.key)


if __name__ == "__main__":
    unittest.main()
