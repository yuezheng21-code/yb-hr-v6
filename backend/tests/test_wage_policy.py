"""Policy change: a registered minimum-wage increase shows who and what is affected, prepares approvals and
notices once, and reminds HR / finance at the milestones."""
import json
import unittest
from datetime import date
from unittest import mock

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.employee import Employee
from backend.models.hr_management import MinimumWageRule
from backend.models.message import SystemMessage
from backend.models.personnel import DocTemplate, EmployeeContract, EmployeeDocument, PersonnelApproval
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.seed.templates import TEMPLATES
from backend.services import wage_policy as W

TODAY = date(2026, 10, 31)
NEW = date(2027, 1, 1)
SETTINGS = {"company_name": "Muster GmbH", "company_address": "Musterstr. 1, 40210 Düsseldorf", "company_representative": "GF",
            "social_rate": 0.21, "vacation_rate": 0.10, "sick_rate": 0.05, "default_margin": 0.20, "p1_hourly_rate": 14.0}


class WagePolicyTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        mock.patch.object(W.settings_store, "get_all", return_value=SETTINGS).start()
        mock.patch("backend.services.access.business_date", return_value=TODAY).start()
        self.db.add_all([
            MinimumWageRule(scope="DE_GENERAL", hourly_rate=13.90, effective_from=date(2026, 1, 1), effective_until=date(2026, 12, 31)),
            MinimumWageRule(scope="DE_GENERAL", hourly_rate=14.60, effective_from=NEW),
            DocTemplate(**next(t for t in TEMPLATES if t["code"] == W.TEMPLATE_CODE)),
            Warehouse(code="W1", name="Lager 1", rate_hourly=20.0, status="active"),
            Warehouse(code="W2", name="Lager 2", rate_hourly=30.0, status="active"),
        ])
        self.hr = User(username="hr1", password_hash="x", display_name="HR", role="hr")
        mk = lambda no, **kw: Employee(emp_no=no, name=no, status="active", source_type="own", birth_date=date(1990, 1, 1),  # noqa: E731
                                       address="Weg 1", **kw)
        self.low, self.ok = mk("LOW", hourly_rate=13.90), mk("OK", hourly_rate=15.0)
        self.sal = mk("SAL", pay_type="salary", monthly_salary=2400, weekly_hours=40)
        self.mini = mk("MINI", hourly_rate=14.60)
        self.db.add_all([self.hr, self.low, self.ok, self.sal, self.mini])
        self.db.commit()
        c = lambda e, rate, kind="unbefristet", hours=40: EmployeeContract(  # noqa: E731
            employee_id=e.id, contract_no=f"C-{e.emp_no}", contract_type=kind, start_date=date(2026, 1, 1), weekly_hours=hours,
            hourly_rate=rate, notice_period="§ 622 BGB", position="Lagerhelfer", warehouse_code="W1", status="active")
        self.db.add_all([c(self.low, 13.90), c(self.ok, 15.0), c(self.sal, 14.0), c(self.mini, 14.60, "minijob", 10.5)])
        self.db.commit()

    def tearDown(self):
        mock.patch.stopall()
        self.db.close()
        self.engine.dispose()

    def test_upcoming_change_and_minijob_limit(self):
        ch = W.upcoming_changes(self.db, TODAY)
        self.assertEqual(len(ch), 1)
        self.assertEqual((ch[0]["effective_from"], ch[0]["old_floor"], ch[0]["new_floor"]), (NEW, 13.90, 14.60))
        self.assertEqual((ch[0]["old_minijob_limit"], ch[0]["new_minijob_limit"]), (603, 633))

    def test_impact_covers_every_group(self):
        r = W.impact(self.db, NEW)
        self.assertEqual([x["emp_no"] for x in r["hourly"]], ["LOW"])
        self.assertEqual(r["salaried"][0]["minimum_salary"], round(14.60 * 40 * 13 / 3, 2))
        self.assertEqual(r["minijob"][0]["emp_no"], "MINI")          # 45.5 h × 14.60 = 664.30 > 633
        self.assertEqual([p["warehouse_code"] for p in r["prices"]], ["W1"])  # cost 14.60 × 1.36 = 19.86
        self.assertEqual(r["settings"][0]["key"], "p1_hourly_rate")

    def test_prepare_once_creates_approval_and_notice(self):
        made = W.prepare(self.db, NEW, self.hr)
        self.assertEqual((made["approvals"], made["documents"], made["skipped"]), (1, 2, []))
        a = self.db.scalar(select(PersonnelApproval))
        p = json.loads(a.payload)
        self.assertEqual((a.employee_id, a.status, p["new_rate"], p["effective_date"]), (self.low.id, "pending", 14.60, "2027-01-01"))
        doc = self.db.scalar(select(EmployeeDocument).where(EmployeeDocument.employee_id == self.low.id))
        self.assertEqual(doc.approval_id, a.id)
        again = W.prepare(self.db, NEW, self.hr)
        self.assertEqual((again["approvals"], again["documents"]), (0, 0))
        self.assertEqual(W.impact(self.db, NEW)["open"]["approvals"], 0)

    def test_reminder_once_per_milestone(self):
        self.assertEqual(W.remind_due(self.db), 1)  # 62 days left → the 90-day milestone
        self.assertEqual(self.db.scalar(select(func.count(SystemMessage.id))), 3)  # hr, fin, admin
        self.assertEqual(W.remind_due(self.db), 0)


if __name__ == "__main__":
    unittest.main()
