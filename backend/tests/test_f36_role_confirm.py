"""F-36 (decision B, 2026-11-15): the account follows the position on the roster; a move into or out of an office role
waits for 管理员 or 董事长 to confirm (the roster is HR's), site / region moves take effect at once, 管理员 accounts are
never changed; the confirmations are listed in 待办中心 for 管理员 and 董事长."""
import json
import unittest

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from backend.database import Base
from backend.models.audit_log import AuditLog
from backend.models.employee import Employee
from backend.models.org_structure import RoleChangeRequest
from backend.models.user import User
from backend.routers import employees as E
from backend.routers import inbox as I
from backend.routers import org as org_router
from backend.schemas.employee import EmployeeUpdate
from backend.services import departments as dept
from backend.services import positions


class RoleConfirmTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine, autoflush=False)()
        mk = lambda name, role: User(username=name, password_hash="x", display_name=name.title(), role=role,
                                     is_active=True, account_category="employee")
        self.admin, self.chair, self.ceo, self.hr = mk("root", "admin"), mk("chair", "chair"), mk("ceo", "ceo"), mk("hrmgr", "hr")
        self.anna, self.fin = mk("anna", "worker"), mk("fin1", "fin")
        self.db.add_all([self.admin, self.chair, self.ceo, self.hr, self.anna, self.fin])
        self.db.flush()
        dept.ensure_seed(self.db)
        positions.ensure_seed(self.db)
        self.emp = {}
        for n, account in enumerate((self.anna, self.fin, self.admin)):
            self.emp[account.username] = Employee(emp_no=f"YB-{n}", name=account.display_name, source_type="own",
                                                  status="active", user_id=account.id)
        self.db.add_all(self.emp.values())
        self.db.commit()

    def move(self, who, position, by):
        return E.update_employee(self.emp[who].id, EmployeeUpdate(position=position), by, self.db)["role_change"]

    def role(self, account):
        self.db.refresh(account)
        return account.role

    def test_hr_asks_for_an_office_role_and_the_chairman_confirms(self):
        change = self.move("anna", "人事专员", self.hr)
        self.assertEqual((change["status"], change["to"]), ("pending", "hr"))
        self.assertEqual(self.role(self.anna), "worker")
        listed = org_router.list_role_requests(0, self.hr, self.db)
        self.assertEqual((len(listed["requests"]), listed["can_confirm"]), (1, False))
        with self.assertRaises(HTTPException) as caught:
            org_router.decide_role_request(change["id"], "approve", self.ceo, self.db)
        self.assertEqual(caught.exception.status_code, 403)
        out = org_router.decide_role_request(change["id"], "approve", self.chair, self.db)
        self.assertEqual(out["status"], "approved")
        self.assertEqual(self.role(self.anna), "hr")
        log = self.db.scalar(select(AuditLog).where(AuditLog.action == "role_change.approve"))
        self.assertEqual(json.loads(log.detail)["to"], "hr")

    def test_site_moves_take_effect_and_admin_moves_need_no_confirmation(self):
        self.assertEqual(self.move("anna", "驻仓组长", self.hr)["status"], "applied")
        self.assertEqual(self.role(self.anna), "team_leader")
        self.assertEqual(self.move("anna", "财务专员", self.admin)["status"], "applied")
        self.assertEqual(self.role(self.anna), "fin")

    def test_leaving_an_office_role_is_confirmed_too_and_can_be_rejected(self):
        change = self.move("fin1", "仓库工人", self.hr)
        self.assertEqual((change["status"], change["from"], change["to"]), ("pending", "fin", "worker"))
        org_router.decide_role_request(change["id"], "reject", self.admin, self.db)
        self.assertEqual(self.role(self.fin), "fin")
        with self.assertRaises(HTTPException):
            org_router.decide_role_request(change["id"], "approve", self.admin, self.db)    # decided already

    def test_a_later_change_supersedes_and_a_stale_one_cannot_be_approved(self):
        first = self.move("anna", "人事专员", self.hr)
        second = self.move("anna", "行政专员", self.hr)
        self.assertEqual(self.db.get(RoleChangeRequest, first["id"]).status, "superseded")
        self.anna.role = "team_leader"                                     # changed meanwhile in 用户管理
        self.db.commit()
        with self.assertRaises(HTTPException) as caught:
            org_router.decide_role_request(second["id"], "approve", self.admin, self.db)
        self.assertEqual(caught.exception.status_code, 409)
        self.db.commit()
        self.assertEqual(self.db.get(RoleChangeRequest, second["id"]).status, "superseded")

    def test_admin_accounts_and_positions_without_a_role_change_nothing(self):
        self.assertEqual(self.move("root", "仓库工人", self.hr)["status"], "kept")
        self.assertEqual(self.role(self.admin), "admin")
        self.assertIsNone(self.move("anna", "商务专员", self.hr))            # listed without a role
        self.assertEqual(self.role(self.anna), "worker")

    def test_the_inbox_lists_them_for_admin_and_chairman_only(self):
        self.move("anna", "人事专员", self.hr)
        for who, expected in ((self.admin, 1), (self.chair, 1)):
            group = next(g for g in I._groups(self.db, who) if g["key"] == "role_requests")
            self.assertEqual(group["count"], expected)
        self.assertFalse(any(g["key"] == "role_requests" for g in I._groups(self.db, self.hr)))


if __name__ == "__main__":
    unittest.main()
