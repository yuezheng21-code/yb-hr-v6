"""实施总计划 0.15 (B:0.8, H07, H26 in part, K29): a site manager decides ordinary leave only; terminations and pay
changes are decided by HR (the manager may still request them); in the manager's views a sick leave reads 「缺勤」."""
import json
import unittest
from datetime import date, timedelta

from backend.services.access import business_date
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.employee import Employee
from backend.models.personnel import EmployeeContract
from backend.models.warehouse import Warehouse
from backend.routers import personnel as P


def account(name, role, permissions, warehouse=None):
    return SimpleNamespace(id=None, username=name, display_name=name, role=role, permissions=json.dumps(permissions),
                           bound_supplier_id=None, bound_warehouse=warehouse, bound_biz_line=None, bound_zone=None)


MGR_PERMS = ["employees.read", "personnel.read", "personnel.request", "personnel.approve", "changes.read"]


class ManagerApprovalTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.db.add(Warehouse(code="UNA", name="Unna", status="active"))
        self.emp = Employee(emp_no="E1", name="Max Muster", status="active", source_type="own", primary_warehouse="UNA",
                            hourly_rate=15.0)
        self.db.add(self.emp)
        self.db.flush()
        self.db.add(EmployeeContract(employee_id=self.emp.id, contract_no="C1", contract_type="unbefristet",
                                     start_date=date(2026, 1, 1), hourly_rate=15.0, status="active", vacation_days=26))
        self.db.commit()
        self.mgr = account("mgr", "mgr", MGR_PERMS, warehouse="UNA")
        self.mgr2 = account("mgr2", "mgr", MGR_PERMS, warehouse="UNA")
        self.hr = account("hr", "hr", ["employees.read", "personnel.read", "personnel.request", "personnel.approve", "changes.read"])

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def request(self, kind, payload, who):
        approval = P._request_approval(self.db, self.emp, kind, payload, who)
        self.db.commit()
        return approval

    def decide(self, approval, who, status="approved"):
        return P.decide_approval(approval.id, P.ApprovalDecisionIn(status=status, note="ok"), who, self.db)

    def leave(self, leave_type, start=None, end=None, who=None):
        # (days of the CURRENT year: the file summary counts those; fixed dates of 2026 stopped counting in 2027)
        start = start or date(business_date().year, 1, 12)
        end = end or start + timedelta(days=2)
        return self.request("leave", {"leave_type": leave_type, "start_date": start.isoformat(), "end_date": end.isoformat(),
                                      "days": 3, "notes": "Grippe, AU folgt" if leave_type == "krank" else "Urlaub"},
                            who or self.mgr2)

    def test_manager_cannot_decide_termination_or_pay_change(self):
        """Acceptance: manager approves a termination / a pay change → 403."""
        term = self.request("termination", {"last_day": "2026-12-31", "termination_type": "ordentlich"}, self.mgr2)
        pay = self.request("salary", {"new_rate": 16.0, "effective_date": (business_date() + timedelta(days=30)).isoformat()}, self.mgr2)   # still to come: scheduled
        for approval in (term, pay):
            with self.assertRaises(HTTPException) as ctx:
                self.decide(approval, self.mgr)
            self.assertEqual(ctx.exception.status_code, 403)
            self.assertIn("HR", ctx.exception.detail)
        self.assertEqual(self.decide(pay, self.hr)["status"], "scheduled")   # HR decides

    def test_manager_may_request_a_termination(self):
        """Acceptance: manager files a termination request → succeeds (HR decides)."""
        r = P.terminate(self.emp.id, P.TerminateIn(last_day=date(2026, 12, 31), termination_type="ordentlich"), self.mgr, self.db)
        self.assertEqual(r["status"], "pending")
        listed = P.list_approvals(status=None, employee_id=None, user=self.mgr, db=self.db)
        self.assertEqual([(a["approval_type"], a["can_decide"]) for a in listed], [("termination", False)])

    def test_manager_decides_ordinary_leave_but_not_sick_leave(self):
        vacation = self.leave("urlaub")
        self.assertEqual(self.decide(vacation, self.mgr)["status"], "executed")
        sick = self.leave("krank", date(business_date().year, 1, 19), date(business_date().year, 1, 21))
        with self.assertRaises(HTTPException) as ctx:
            self.decide(sick, self.mgr)
        self.assertEqual(ctx.exception.status_code, 403)
        self.assertEqual(self.decide(sick, self.hr)["status"], "executed")

    def test_manager_views_show_sick_leave_as_absence(self):
        """Acceptance: no 「krank」 in the manager's leave views."""
        sick = self.leave("krank")
        listed = P.list_approvals(status=None, employee_id=None, user=self.mgr, db=self.db)
        self.assertEqual(listed[0]["payload"]["leave_type"], "缺勤")
        self.assertIsNone(listed[0]["payload"]["notes"])
        self.assertNotIn("krank", json.dumps(listed, ensure_ascii=False, default=str).lower())
        self.decide(sick, self.hr)
        views = [P.list_approvals(status=None, employee_id=None, user=self.mgr, db=self.db),
                 P.get_approval(sick.id, user=self.mgr, db=self.db),
                 P.employee_file(self.emp.id, user=self.mgr, db=self.db),
                 P._change_rows(self.db, self.mgr)]
        for view in views:
            text = json.dumps(view, ensure_ascii=False, default=str).lower()
            self.assertNotIn("krank", text)
            self.assertNotIn("grippe", text)
        file = P.employee_file(self.emp.id, user=self.mgr, db=self.db)
        self.assertEqual([l["leave_type"] for l in file["leaves"]], ["缺勤"])
        self.assertIsNone(file["leave_summary"]["sick_days"])
        self.assertEqual(file["leave_summary"]["absence_days"], 3)
        # HR still sees the sick leave as it is
        hr_file = P.employee_file(self.emp.id, user=self.hr, db=self.db)
        self.assertEqual([l["leave_type"] for l in hr_file["leaves"]], ["krank"])
        self.assertEqual(hr_file["leave_summary"]["sick_days"], 3)

    def test_ordinary_leave_stays_visible_to_the_manager(self):
        self.leave("urlaub")
        listed = P.list_approvals(status=None, employee_id=None, user=self.mgr, db=self.db)
        self.assertEqual(listed[0]["payload"]["leave_type"], "urlaub")
        self.assertTrue(listed[0]["can_decide"])


if __name__ == "__main__":
    unittest.main()
