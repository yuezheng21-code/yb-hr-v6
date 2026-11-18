"""F-35 (decision A, 2026-11-15): positions come from a list (职位表). Each position names the account role it gives
(never 管理员) and its 组织层级; the roster takes listed positions only (an old spelling stays until merged); only
管理员 / 董事长 / CEO set the role a position gives."""
import unittest

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from backend.database import Base
from backend.models.audit_log import AuditLog
from backend.models.employee import Employee
from backend.models.org_structure import Position
from backend.models.user import User
from backend.routers import employees as E
from backend.routers import org as org_router
from backend.schemas.employee import EmployeeCreate, EmployeeUpdate
from backend.services import departments as dept
from backend.services import positions
from backend.services.org import role_for_position


class PositionTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine, autoflush=False)()
        mk = lambda name, role: User(username=name, password_hash="x", display_name=name.title(), role=role,
                                     is_active=True, account_category="employee")
        self.admin, self.ceo, self.hr, self.kunde = mk("root", "admin"), mk("ceo", "ceo"), mk("hrmgr", "hr"), mk("kunde", "client")
        self.db.add_all([self.admin, self.ceo, self.hr, self.kunde])
        self.db.flush()
        dept.ensure_seed(self.db)
        self.assertTrue(positions.ensure_seed(self.db))
        self.old = Employee(emp_no="YB-1", name="Old", source_type="own", status="active", position="Lagerhelfer")
        self.db.add(self.old)
        self.db.commit()

    def pos(self, name):
        return self.db.scalar(select(Position).where(Position.name == name))

    def test_the_seed_and_the_roles_it_gives(self):
        self.assertFalse(positions.ensure_seed(self.db))
        self.assertEqual((self.pos("运营总监").role, self.pos("运营总监").tier), ("operations_director", "office"))
        self.assertEqual(role_for_position("财务总监", self.db), "fin")
        self.assertIsNone(role_for_position("IT 管理员", self.db))          # listed without a role: never 管理员
        self.assertEqual(role_for_position("HR Manager", self.db), "hr")     # an unlisted one: read by its words
        self.assertNotIn("admin", positions.POSITION_ROLES)

    def test_the_roster_takes_listed_positions_and_the_tier_comes_with_them(self):
        body = dict(source_type="own", account_password="geheim-12345", hourly_rate=None)
        made = E.create_employee(EmployeeCreate(name="Mia", position="区域经理", **body), self.hr, self.db)
        self.assertEqual(self.db.get(Employee, made["id"]).org_tier, "region")
        with self.assertRaises(HTTPException) as caught:
            E.create_employee(EmployeeCreate(name="Ben", position="Teamleiter", **body), self.hr, self.db)
        self.assertEqual(caught.exception.status_code, 422)
        self.db.rollback()
        E.update_employee(self.old.id, EmployeeUpdate(position="Lagerhelfer", phone="1"), self.hr, self.db)   # its own old value
        with self.assertRaises(HTTPException):
            E.update_employee(self.old.id, EmployeeUpdate(position="Packer"), self.hr, self.db)
        self.db.rollback()
        E.update_employee(self.old.id, EmployeeUpdate(position="叉车工"), self.hr, self.db)
        self.db.refresh(self.old)
        self.assertEqual(self.old.position, "叉车工")

    def test_hr_keeps_the_list_but_only_admin_chair_ceo_set_roles(self):
        made = org_router.create_position({"name": "打包工", "tier": "site"}, self.hr, self.db)
        self.assertEqual(self.pos("打包工").role, "")
        with self.assertRaises(HTTPException) as caught:
            org_router.update_position(made["id"], {"role": "fin"}, self.hr, self.db)
        self.assertEqual(caught.exception.status_code, 403)
        self.db.rollback()
        with self.assertRaises(HTTPException):
            org_router.update_position(made["id"], {"role": "admin"}, self.ceo, self.db)
        self.db.rollback()
        org_router.update_position(made["id"], {"role": "worker"}, self.ceo, self.db)
        self.assertEqual(self.pos("打包工").role, "worker")
        with self.assertRaises(HTTPException):
            org_router.list_positions(self.kunde, self.db)
        listed = org_router.list_positions(self.hr, self.db)
        self.assertEqual((listed["can_edit"], listed["can_set_roles"]), (True, False))
        self.assertEqual(listed["unlisted"], [{"name": "Lagerhelfer", "count": 1}])

    def test_rename_merge_and_delete(self):
        out = org_router.update_position(self.pos("叉车工").id, {"name": "叉车司机"}, self.hr, self.db)
        self.assertEqual(out["employees_renamed"], 0)
        out = org_router.merge_positions({"from": "Lagerhelfer", "to_id": self.pos("仓库工人").id}, self.hr, self.db)
        self.assertEqual(out, {"to": "仓库工人", "employees": 1})
        self.db.refresh(self.old)
        self.assertEqual(self.old.position, "仓库工人")
        with self.assertRaises(HTTPException) as caught:
            org_router.delete_position(self.pos("仓库工人").id, self.hr, self.db)
        self.assertIn("1 名在职员工", caught.exception.detail)
        org_router.update_position(self.pos("仓库工人").id, {"name": "库工"}, self.hr, self.db)
        self.db.refresh(self.old)
        self.assertEqual(self.old.position, "库工")
        org_router.delete_position(self.pos("装卸工").id, self.hr, self.db)
        self.assertIsNone(self.pos("装卸工"))
        self.assertEqual(len(self.db.scalars(select(AuditLog).where(AuditLog.target_table == "positions")).all()), 4)   # rename, merge, rename, delete

    def test_the_pages_get_the_list(self):
        meta = org_router.meta(user=self.hr, db=self.db)
        self.assertEqual(meta["positions"][0]["tier"], "office")
        self.assertIn({"id": self.pos("驻仓组长").id, "name": "驻仓组长", "name_de": "Teamleiter Lager", "role": "team_leader",
                       "tier": "site"}, meta["positions"])


if __name__ == "__main__":
    unittest.main()
