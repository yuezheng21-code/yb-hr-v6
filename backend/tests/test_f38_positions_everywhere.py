"""F-38 (owner, 2026-11-18): positions come from the 职位表 in hiring from the talent pool, in contracts and in 调岗 (a new
staff-change type): a listed name or its German title; contracts, documents and payslips print the German title; a
confirmed 调岗 changes the position, revises the contract and moves the account role (decision B rules)."""
import unittest

import bcrypt
from datetime import date
from types import SimpleNamespace
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base
from backend.models.dispatch import TalentPool
from backend.models.employee import Employee
from backend.models.org_structure import RoleChangeRequest
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.routers import personnel as PR
from backend.routers import staff_changes as SC
from backend.services import departments as dept
from backend.services import positions
from backend.services.doc_render import build_context
from backend.services.finance_pdf import _position_title

TODAY = date(2026, 11, 18)


class PositionsEverywhereTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine, autoflush=False)()
        mk = lambda name, role: User(username=name, password_hash="x", display_name=name.title(), role=role,
                                     is_active=True, account_category="employee")
        self.admin, self.hr, self.hr2 = mk("root", "admin"), mk("hrone", "hr"), mk("hrtwo", "hr")
        self.anna = mk("anna", "worker")
        self.db.add_all([self.admin, self.hr, self.hr2, self.anna, Warehouse(code="WH1", name="One", status="active")])
        self.db.flush()
        dept.ensure_seed(self.db)
        positions.ensure_seed(self.db)
        self.emp = Employee(emp_no="YB-1", name="Anna", source_type="own", status="active", user_id=self.anna.id,
                            position="仓库工人", primary_warehouse="WH1")
        self.db.add(self.emp)
        self.db.commit()
        self.today = mock.patch("backend.routers.staff_changes.business_date", return_value=TODAY)
        self.today.start()

    def tearDown(self):
        self.today.stop()
        self.db.close()
        self.engine.dispose()

    def test_listed_names_german_titles_and_free_text_without_a_list(self):
        self.assertEqual(positions.require_position(self.db, "Staplerfahrer"), "叉车工")      # its German title
        with self.assertRaises(HTTPException):
            positions.require_position(self.db, "Packer")
        empty = sessionmaker(bind=create_engine("sqlite://"))()
        Base.metadata.create_all(empty.get_bind())
        self.assertEqual(positions.require_position(empty, "Packer"), "Packer")           # no list set up: free text

    def test_documents_and_payslips_print_the_german_title(self):
        ctx = build_context(self.emp, SimpleNamespace(position="叉车工", **{k: None for k in (
            "contract_no", "start_date", "end_date", "probation_end", "weekly_hours", "hourly_rate", "vacation_days",
            "warehouse_code", "notice_period", "signed_date")}), {})
        self.assertEqual(ctx["employee.position"], "Lagerhelfer")
        self.assertEqual(_position_title(self.emp), "Lagerhelfer")

    def test_hiring_from_the_talent_pool_takes_a_listed_position(self):
        talent = TalentPool(name="Ben", phone="0151", position="Lagerhelfer und Fahrer", pool_status="pool")
        self.db.add(talent)
        self.db.commit()
        with mock.patch.object(PR, "require_employee_assignment_scope"), mock.patch.object(PR, "minimum_wage_floor", return_value=12.82):
            with self.assertRaises(HTTPException):
                PR.hire_from_talent(talent.id, PR.HireIn(join_date=TODAY, position="Packer", account_password="Start-2026"), self.hr, self.db)
            self.db.rollback()
            # patrol 2026-11-20: the first password is HR's, as for a new employee in the roster. Without one the
            # account had a random password nobody knew and the person still counted as reachable.
            for missing in (None, "", "short"):
                with self.assertRaises(HTTPException) as refused:
                    PR.hire_from_talent(talent.id, PR.HireIn(join_date=TODAY, position="驻仓组长", account_password=missing), self.hr, self.db)
                self.assertEqual((refused.exception.status_code, refused.exception.detail), (422, "新员工必须设置至少 8 位初始密码"))
            self.assertEqual(self.db.scalar(select(func.count(Employee.id)).where(Employee.name == "Ben")), 0)
            out = PR.hire_from_talent(talent.id, PR.HireIn(join_date=TODAY, position="驻仓组长", account_password="Start-2026",
                                                           account_username="BenSite", primary_warehouse="w1"), self.hr, self.db)
        hired = self.db.get(Employee, out["employee_id"])
        account = self.db.get(User, hired.user_id)
        self.assertEqual(hired.position, "驻仓组长")
        self.assertEqual(account.role, "team_leader")                                         # site role: at once
        self.assertTrue(bcrypt.checkpw(b"Start-2026", account.password_hash.encode()))        # the password HR set
        self.assertEqual((account.username, hired.primary_warehouse, hired.org_tier), ("bensite", "W1", "site"))

    def test_contract_positions_come_from_the_list(self):
        with self.assertRaises(HTTPException) as caught:
            PR.create_contract(self.emp.id, PR.ContractIn(start_date=TODAY, position="Packer", hourly_rate=15),
                               self.hr, self.db)
        self.assertEqual(caught.exception.status_code, 422)

    def _request(self, target, by):
        return SC.create_staff_change(SC.StaffChangeIn(employee_id=self.emp.id, change_type="position", effective_date=TODAY,
                                                       target_value=target, reason="Teamleitung übernommen"), by, self.db)

    def test_position_transfer_needs_a_listed_target(self):
        with self.assertRaises(HTTPException) as caught:
            self._request("Vorarbeiter", self.admin)
        self.assertEqual(caught.exception.status_code, 422)
        with self.assertRaises(HTTPException):
            self._request("仓库工人", self.admin)                                              # the same position

    def test_a_confirmed_transfer_moves_position_and_role(self):
        row = self._request("Teamleiter Lager", self.admin)                                   # by its German title
        self.assertEqual((row["change_type"], row["from_value"], row["to_value"]), ("position", "仓库工人", "驻仓组长"))
        SC.decide_staff_change(row["id"], SC.StaffChangeDecisionIn(decision="approved"), self.hr, self.db)
        self.db.refresh(self.emp)
        self.assertEqual(self.emp.position, "驻仓组长")
        self.assertEqual(self.db.get(User, self.anna.id).role, "team_leader")

    def test_a_transfer_into_an_office_role_waits_for_admin_or_chairman(self):
        row = self._request("人事专员", self.hr2)
        SC.decide_staff_change(row["id"], SC.StaffChangeDecisionIn(decision="approved"), self.hr, self.db)
        self.db.refresh(self.emp)
        self.assertEqual((self.emp.position, self.db.get(User, self.anna.id).role), ("人事专员", "worker"))
        pending = self.db.scalar(select(RoleChangeRequest).where(RoleChangeRequest.status == "pending"))
        self.assertEqual((pending.from_role, pending.to_role), ("worker", "hr"))


if __name__ == "__main__":
    unittest.main()
