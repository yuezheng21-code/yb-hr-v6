"""F-34 (owner, 2026-11-15: 「角色要和组织架构对应」): the account role follows the org chart — a department's head slot has
a head role and an appointment raises a lower account to it; giving a single-holder role (董事长 / CEO / 运营总监) fills
its empty slot; an administrator filing a person gets the role the position names. Office roles are never replaced
and 管理员 is never given automatically."""
import json
import unittest
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from backend.database import Base
from backend.models.audit_log import AuditLog
from backend.models.employee import Employee
from backend.models.org_structure import Department
from backend.models.user import User
from backend.routers import admin as admin_router
from backend.routers import employees as E
from backend.routers import org as org_router
from backend.schemas.employee import EmployeeCreate
from backend.schemas.user import UserUpdate
from backend.services import departments as dept
from backend.services import positions
from backend.services.org import role_for_position


class RoleFollowsOrgTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine, autoflush=False)()     # as database.SessionLocal
        mk = lambda name, role, **kw: User(username=name, password_hash="x", display_name=name.title(), role=role,
                                           is_active=True, account_category="employee", **kw)
        self.admin, self.ceo, self.hr = mk("root", "admin"), mk("ceo", "ceo"), mk("hrmgr", "hr")
        self.yue = mk("yuezheng", "worker", bound_warehouse="W1")
        self.db.add_all([self.admin, self.ceo, self.hr, self.yue])
        self.db.flush()
        dept.ensure_seed(self.db)
        positions.ensure_seed(self.db)          # 职位表 (F-35): the roster picks positions from it
        self.db.commit()

    def by(self, name):
        return self.db.scalar(select(Department).where(Department.name == name))

    def test_positions_name_roles_but_never_admin(self):
        cases = {"运营总监": "operations_director", "财务总监": "fin", "人事经理": "hr", "HR Manager": "hr", "行政专员": "office_admin",
                 "区域经理": "regional_manager", "驻仓经理": "warehouse_manager", "组长": "team_leader", "董事长": "chair",
                 "CEO": "ceo", "叉车工": None, "IT 管理员": None, "": None}
        for position, role in cases.items():
            self.assertEqual(role_for_position(position), role, position)

    def test_seeded_head_roles_and_the_backfill(self):
        self.assertEqual((self.by("运营 IT").head_role, self.by("管理层").co_head_role, self.by("IT").head_role, self.by("商务").head_role),
                         ("operations_director", "ceo", "", ""))
        row = self.by("财务")
        row.head_role = row.co_head_role = None
        self.db.add(Department(name="法务", sort_order=99))
        self.db.flush()
        self.assertEqual(dept.backfill_roles(self.db), 2)
        self.assertEqual((row.head_role, self.by("法务").head_role), ("fin", ""))

    def test_a_worker_named_head_is_raised_to_the_head_role(self):
        out = org_router.update_department(self.by("运营 IT").id, {"head_username": "yuezheng"}, self.ceo, self.db)
        self.assertEqual([(n["to"], n["changed"], n["pending"]) for n in out["role_changes"]],     # CEO: confirmed first (B)
                         [("operations_director", False, True)])
        self.db.refresh(self.yue)
        self.assertEqual(self.yue.role, "worker")
        org_router.update_department(self.by("运营 IT").id, {"head_username": ""}, self.admin, self.db)
        out = org_router.update_department(self.by("运营 IT").id, {"head_username": "yuezheng"}, self.admin, self.db)
        self.assertEqual([(n["from"], n["to"], n["changed"]) for n in out["role_changes"]], [("worker", "operations_director", True)])
        self.db.refresh(self.yue)
        self.assertEqual((self.yue.role, self.yue.bound_warehouse), ("operations_director", None))
        log = self.db.scalar(select(AuditLog).where(AuditLog.action == "user_role_synced"))
        self.assertEqual(json.loads(log.detail)["to"], "operations_director")

    def test_an_office_role_is_kept_and_reported(self):
        out = org_router.update_department(self.by("运营 IT").id, {"head_username": "hrmgr"}, self.ceo, self.db)
        self.assertEqual([(n["to"], n["changed"]) for n in out["role_changes"]], [("operations_director", False)])
        self.db.refresh(self.hr)
        self.assertEqual(self.hr.role, "hr")

    def test_no_head_role_means_no_worker_head_and_no_change(self):
        with self.assertRaises(HTTPException) as caught:
            org_router.update_department(self.by("IT").id, {"head_username": "yuezheng"}, self.ceo, self.db)
        self.assertIn("工人账号只能当", caught.exception.detail)
        self.db.rollback()

    def test_only_admin_chair_ceo_set_head_roles(self):
        with self.assertRaises(HTTPException) as caught:
            org_router.update_department(self.by("IT").id, {"head_role": "operations_director"}, self.hr, self.db)
        self.assertEqual(caught.exception.status_code, 403)
        self.db.rollback()
        with self.assertRaises(HTTPException):
            org_router.update_department(self.by("IT").id, {"head_role": "admin"}, self.ceo, self.db)   # never 管理员
        self.db.rollback()

    def test_giving_operations_director_fills_the_empty_slot_once(self):
        admin_router.update_user(self.yue.id, UserUpdate(role="operations_director", bound_warehouse=None), self.admin, self.db)
        self.assertEqual(self.by("运营 IT").head_user_id, self.yue.id)
        self.assertIsNone(self.by("运营").head_user_id)                         # the top-most slot only
        other = User(username="ops2", password_hash="x", display_name="Ops2", role="worker", is_active=True,
                     account_category="employee")
        self.db.add(other)
        self.db.commit()
        admin_router.update_user(other.id, UserUpdate(role="operations_director"), self.admin, self.db)
        self.assertEqual(self.by("运营 IT").head_user_id, self.yue.id)        # two holders: nobody is moved

    def test_an_administrator_filing_a_person_gives_the_role_of_the_position(self):
        body = dict(source_type="own", account_password="geheim-12345", hourly_rate=None)
        made = E.create_employee(EmployeeCreate(name="Mia", position="运营总监", **body), self.admin, self.db)
        account = self.db.get(User, self.db.get(Employee, made["id"]).user_id)
        self.assertEqual(account.role, "operations_director")
        self.assertEqual(self.by("运营 IT").head_user_id, account.id)
        made = E.create_employee(EmployeeCreate(name="Noah", position="财务总监", **body), self.hr, self.db)
        self.assertEqual(self.db.get(User, self.db.get(Employee, made["id"]).user_id).role, "worker")   # HR: confirmed first
        self.assertEqual((made["role_change"]["status"], made["role_change"]["to"]), ("pending", "fin"))


if __name__ == "__main__":
    unittest.main()
