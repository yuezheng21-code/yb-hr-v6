"""反馈组长: who a worker can send feedback to.

By appointment first; where no appointment covers the site, the lead accounts bound to it
(docs/组织任命与现场链条.md: 没有有效任命时用账号绑定). Found by the patrol on 2026-11-20: without appointments only the
old role wh was looked up, so on a site run by 组长 / 驻仓经理 accounts every worker read 暂无可用接收人."""
import unittest
from datetime import date

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.domain import StaffScopeAssignment
from backend.models.employee import Employee
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.routers import management_reporting as M


class FeedbackRecipientTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.db = sessionmaker(bind=engine, autoflush=False)()
        mk = lambda name, role, **kw: User(username=name, password_hash="x", display_name=name.title(), role=role,
                                           is_active=True, account_category="employee", **kw)
        self.worker = mk("worker1", "worker")
        self.leader = mk("leader1", "team_leader", bound_warehouse="WH1")
        self.manager = mk("manager1", "warehouse_manager", bound_warehouse="wh1")       # stored in lower case on purpose
        self.other_site = mk("manager2", "warehouse_manager", bound_warehouse="WH2")
        self.gone = mk("leader0", "team_leader", bound_warehouse="WH1")
        self.gone.is_active = False
        self.regional = mk("regional1", "regional_manager", bound_zone="RUHR")
        self.db.add_all([self.worker, self.leader, self.manager, self.other_site, self.gone, self.regional,
                         Warehouse(code="WH1", name="One", status="active", zone="RUHR"),
                         Warehouse(code="WH2", name="Two", status="active", zone="RUHR")])
        self.db.flush()
        self.db.add(Employee(emp_no="YB-1", name="Worker One", source_type="own", status="active",
                             user_id=self.worker.id, primary_warehouse="WH1"))
        self.db.commit()

    def names(self, user, kind="feedback"):
        return sorted(row["display_name"] for row in M._recipient_options(self.db, user, kind))

    def test_without_appointments_the_leads_bound_to_the_site_are_offered(self):
        self.assertEqual(self.names(self.worker), ["Leader1", "Manager1"])
        # through the interface too, and only for feedback
        self.assertEqual(sorted(r["display_name"] for r in M.report_recipients("feedback", self.worker, self.db)), ["Leader1", "Manager1"])
        self.assertEqual(M._recipient_options(self.db, self.worker, "weekly"), [])

    def test_an_appointment_goes_first(self):
        appointed = User(username="leader9", password_hash="x", display_name="Leader9", role="team_leader", is_active=True,
                         account_category="employee")
        self.db.add(appointed)
        self.db.flush()
        self.db.add(StaffScopeAssignment(user_id=appointed.id, staff_role="team_leader", scope_type="warehouse",
                                         warehouse_code="WH1", effective_from=date(2026, 1, 1), status="active"))
        self.db.commit()
        self.assertEqual(self.names(self.worker), ["Leader9"])

    def test_a_worker_without_a_site_has_nobody_and_a_site_without_leads_too(self):
        nowhere = User(username="worker2", password_hash="x", display_name="Worker2", role="worker", is_active=True,
                       account_category="employee")
        elsewhere = User(username="worker3", password_hash="x", display_name="Worker3", role="worker", is_active=True,
                         account_category="employee")
        self.db.add_all([nowhere, elsewhere, Warehouse(code="WH3", name="Three", status="active")])
        self.db.flush()
        self.db.add(Employee(emp_no="YB-3", name="Worker Three", source_type="own", status="active",
                             user_id=elsewhere.id, primary_warehouse="WH3"))
        self.db.commit()
        self.assertEqual(self.names(nowhere), [])
        self.assertEqual(self.names(elsewhere), [])

    def test_a_team_leader_reports_to_the_site_manager_bound_to_the_site(self):
        self.assertEqual(sorted(target.display_name for target, _ in M._direct_recipients(self.db, self.leader)), ["Manager1"])
        # the site manager goes one step up by the region of the site
        self.assertEqual(sorted(target.display_name for target, _ in M._direct_recipients(self.db, self.manager)), ["Regional1"])


if __name__ == "__main__":
    unittest.main()
