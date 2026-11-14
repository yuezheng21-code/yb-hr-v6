"""F-31 step 1 (docs/组织架构与权限分级决策.md 4): the departments are a table with parent, head and co-head; a person's
department is one of them; manager links and the delegation scope follow the tree."""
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
from backend.routers import permission_delegation as PD
from backend.schemas.employee import EmployeeCreate, EmployeeUpdate
from backend.services import departments as dept


class DepartmentTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        mk = lambda name, role: User(username=name, password_hash="x", display_name=name.title(), role=role,
                                     is_active=True, account_category="employee")
        self.chair, self.ceo, self.opsdir = mk("chair", "chair"), mk("ceo", "ceo"), mk("opsdir", "operations_director")
        self.findir, self.finclerk, self.hrmgr = mk("findir", "fin"), mk("finclerk", "fin"), mk("hrmgr", "hr")
        self.worker, self.client = mk("anna", "worker"), mk("kunde", "client")
        self.db.add_all([self.chair, self.ceo, self.opsdir, self.findir, self.finclerk, self.hrmgr, self.worker, self.client])
        self.db.flush()
        self.assertTrue(dept.ensure_seed(self.db))
        self.emps = {}
        for n, (account, department) in enumerate([(self.findir, "财务行政"), (self.finclerk, "财务"), (self.hrmgr, "人事"),
                                                   (self.worker, "财务部")]):
            self.emps[account.username] = Employee(emp_no=f"YB-{n}", name=account.display_name, source_type="own",
                                                   status="active", user_id=account.id, department=department)
        self.db.add_all(self.emps.values())
        self.db.commit()

    def by(self, name):
        return self.db.scalar(select(Department).where(Department.name == name))

    # ── the tree ──

    def test_the_decided_structure_is_seeded_once_with_the_unique_heads(self):
        self.assertEqual(dept.names(self.db), ["管理层", "财务行政", "财务", "行政", "人事商务", "人事", "商务", "运营 IT", "运营", "IT"])
        top = self.by("管理层")
        self.assertEqual((top.head_user_id, top.co_head_user_id), (self.chair.id, self.ceo.id))
        self.assertEqual(self.by("运营 IT").head_user_id, self.opsdir.id)
        self.assertIsNone(self.by("财务行政").head_user_id)        # two fin accounts: left for the settings
        self.assertEqual(self.by("财务").parent_id, self.by("财务行政").id)
        self.assertFalse(dept.ensure_seed(self.db))
        self.assertEqual(len(dept.names(self.db)), 10)

    def test_effective_head_walks_up(self):
        self.assertEqual(dept.effective_heads(self.db, "财务"), [self.chair.id, self.ceo.id])
        self.by("财务行政").head_user_id = self.findir.id
        self.db.flush()
        self.assertEqual(dept.effective_heads(self.db, "财务"), [self.findir.id])
        self.assertEqual(dept.effective_heads(self.db, "IT"), [self.opsdir.id])
        self.assertEqual(dept.effective_heads(self.db, "不存在"), [])
        self.assertEqual(dept.subtree(self.db, "人事商务"), {"人事商务", "人事", "商务"})
        self.assertEqual(dept.subtree(self.db, "财务部"), {"财务部"})          # a legacy name is its own scope

    # ── a person's department ──

    def put(self, emp, **fields):
        return E.update_employee(emp.id, EmployeeUpdate(**fields), self.hrmgr, self.db)

    def test_an_edit_takes_a_department_of_the_table_and_refuses_another_spelling(self):
        anna = self.emps["anna"]
        self.put(anna, department="财务部", phone="0151")                 # its own current value: kept
        self.db.refresh(anna)
        self.assertEqual((anna.department, anna.phone), ("财务部", "0151"))
        self.put(anna, department="财务")
        self.db.refresh(anna)
        self.assertEqual(anna.department, "财务")
        with self.assertRaises(HTTPException) as caught:
            self.put(anna, department="财务部")                            # no longer its own value: refused
        self.assertEqual(caught.exception.status_code, 422)
        self.assertIn("财务行政", caught.exception.detail)
        self.put(anna, department="")
        self.db.refresh(anna)
        self.assertIsNone(anna.department)

    def test_a_new_person_gets_a_department_of_the_table_only(self):
        body = dict(name="Ben", source_type="own", account_password="geheim-12345", hourly_rate=None)
        out = E.create_employee(EmployeeCreate(**body, department="商务"), self.hrmgr, self.db)
        self.assertEqual(out["department"], "商务")
        with self.assertRaises(HTTPException) as caught:
            E.create_employee(EmployeeCreate(**{**body, "name": "Cem"}, department="Vertrieb"), self.hrmgr, self.db)
        self.assertEqual(caught.exception.status_code, 422)

    def test_the_pages_get_the_names_in_tree_order(self):
        meta = org_router.meta(user=SimpleNamespace(role="worker"), db=self.db)
        self.assertEqual(meta["departments"], dept.names(self.db))
        self.assertEqual([(r["name"], r["depth"]) for r in meta["department_tree"][:3]], [("管理层", 0), ("财务行政", 1), ("财务", 2)])

    # ── manager links and delegation follow the tree ──

    def link(self, account, manager):
        account.manager_user_id = manager.id
        admin_router._validate_user_org_settings(self.db, account)

    def test_a_manager_in_the_department_above_or_heading_it_may_lead(self):
        self.link(self.finclerk, self.findir)                             # 财务行政 → 财务: above
        self.finclerk.manager_user_id = None
        with self.assertRaises(HTTPException):
            self.link(self.findir, self.finclerk)                         # 财务 → 财务行政: below, refused
        self.findir.manager_user_id = None
        self.emps["anna"].department = "商务"
        self.db.flush()
        with self.assertRaises(HTTPException):
            self.link(self.worker, self.hrmgr)                            # 人事 → 商务: a sibling, refused …
        self.by("人事商务").head_user_id = self.hrmgr.id                   # … until he heads 人事商务
        self.db.flush()
        self.link(self.worker, self.hrmgr)
        self.worker.manager_user_id = None
        self.link(self.worker, self.chair)                                # 管理层 heads lead everyone, without a record

    def test_legacy_names_link_only_within_the_same_spelling(self):
        self.emps["findir"].department = "财务部"
        self.db.flush()
        self.link(self.worker, self.findir)
        self.worker.manager_user_id = None
        self.emps["findir"].department = "财务"
        self.db.flush()
        with self.assertRaises(HTTPException):
            self.link(self.worker, self.findir)

    def test_the_delegation_scope_covers_the_departments_below_and_the_ones_headed(self):
        self.assertEqual(dept.delegation_scope(self.db, self.findir.id, "财务行政"), {"财务行政", "财务", "行政"})
        self.assertEqual(dept.delegation_scope(self.db, self.hrmgr.id, "人事"), {"人事"})
        self.by("人事商务").head_user_id = self.hrmgr.id
        self.db.flush()
        self.assertEqual(dept.delegation_scope(self.db, self.hrmgr.id, "人事"), {"人事商务", "人事", "商务"})
        self.findir.can_delegate_permissions = True
        self.finclerk.manager_user_id = self.findir.id
        self.db.flush()
        label, scope = PD._director_scope(self.db, self.findir)
        self.assertEqual(label, "财务行政、财务、行政")
        self.assertEqual([a.username for a, _ in PD._managed_users(self.db, self.findir)], ["finclerk"])

    # ── maintaining the table ──

    def test_only_admin_chair_ceo_and_hr_maintain_and_externals_do_not_read(self):
        with self.assertRaises(HTTPException) as caught:
            org_router.create_department({"name": "仓储"}, self.findir, self.db)
        self.assertEqual(caught.exception.status_code, 403)
        with self.assertRaises(HTTPException) as caught:
            org_router.list_departments(self.client, self.db)
        self.assertEqual(caught.exception.status_code, 403)
        seen = org_router.list_departments(self.worker, self.db)
        self.assertFalse(seen["can_edit"])
        self.assertEqual(seen["unlisted"], [])
        listed = org_router.list_departments(self.hrmgr, self.db)
        self.assertEqual(listed["unlisted"], [{"name": "财务部", "count": 1}])
        top = next(r for r in listed["departments"] if r["name"] == "管理层")
        self.assertEqual((top["head"]["name"], top["members_total"]), ("Chair", 3))

    def test_create_checks_name_parent_and_heads(self):
        made = org_router.create_department({"name": "法务", "parent_id": self.by("财务行政").id, "head_user_id": self.findir.id},
                                            self.ceo, self.db)
        self.assertEqual(dept.subtree(self.db, "财务行政"), {"财务行政", "财务", "行政", "法务"})
        for body, text in (({"name": "法务"}, "已经有"), ({"name": "  "}, "不能为空"), ({"name": "A、B"}, "不能含有"),
                           ({"name": "X", "head_user_id": self.worker.id}, "内部管理账号"),
                           ({"name": "X", "head_user_id": self.client.id}, "内部管理账号"),
                           ({"name": "X", "parent_id": 999}, "不存在"),
                           ({"name": "X", "head_user_id": self.findir.id, "co_head_user_id": self.findir.id}, "同一个账号")):
            with self.assertRaises(HTTPException, msg=body) as caught:
                org_router.create_department(body, self.ceo, self.db)
            self.assertIn(text, caught.exception.detail)
            self.db.rollback()
        with self.assertRaises(HTTPException) as caught:                 # a cycle: 财务行政 under its own child
            org_router.update_department(self.by("财务行政").id, {"parent_id": made["id"]}, self.ceo, self.db)
        self.assertIn("下级部门", caught.exception.detail)

    def test_only_admin_chair_and_ceo_name_heads(self):
        with self.assertRaises(HTTPException) as caught:
            org_router.update_department(self.by("管理层").id, {"head_user_id": self.hrmgr.id}, self.hrmgr, self.db)
        self.assertEqual(caught.exception.status_code, 403)
        self.db.rollback()
        with self.assertRaises(HTTPException):
            org_router.create_department({"name": "法务", "head_user_id": self.hrmgr.id}, self.hrmgr, self.db)
        self.db.rollback()
        org_router.create_department({"name": "法务", "parent_id": self.by("管理层").id}, self.hrmgr, self.db)   # names and tree: HR
        org_router.update_department(self.by("法务").id, {"name": "法务部", "head_user_id": None}, self.hrmgr, self.db)
        org_router.update_department(self.by("法务部").id, {"head_username": "findir"}, self.ceo, self.db)
        self.assertEqual(self.by("法务部").head_user_id, self.findir.id)
        self.assertFalse(org_router.list_departments(self.hrmgr, self.db)["can_set_heads"])

    def test_rename_moves_the_people_and_is_recorded(self):
        out = org_router.update_department(self.by("财务").id, {"name": "财务部门", "head_user_id": self.findir.id}, self.ceo, self.db)
        self.assertEqual(out["employees_renamed"], 1)
        self.db.refresh(self.emps["finclerk"])
        self.assertEqual(self.emps["finclerk"].department, "财务部门")
        log = self.db.scalar(select(AuditLog).where(AuditLog.action == "department.update"))
        detail = json.loads(log.detail)
        self.assertEqual(detail["changes"]["name"], ["财务", "财务部门"])
        self.assertEqual(detail["changes"]["head_user_id"], [None, self.findir.id])

    def test_delete_only_an_empty_department_and_merge_a_legacy_spelling(self):
        with self.assertRaises(HTTPException) as caught:
            org_router.delete_department(self.by("财务行政").id, self.hrmgr, self.db)
        self.assertIn("下面的部门", caught.exception.detail)
        with self.assertRaises(HTTPException) as caught:
            org_router.delete_department(self.by("财务").id, self.hrmgr, self.db)
        self.assertIn("1 名在职员工", caught.exception.detail)
        org_router.delete_department(self.by("商务").id, self.hrmgr, self.db)
        self.assertNotIn("商务", dept.names(self.db))
        with self.assertRaises(HTTPException):
            org_router.merge_unlisted({"from": "财务", "to_id": self.by("行政").id}, self.hrmgr, self.db)   # a table name
        out = org_router.merge_unlisted({"from": "财务部", "to_id": self.by("财务").id}, self.hrmgr, self.db)
        self.assertEqual(out, {"to": "财务", "employees": 1})
        self.db.refresh(self.emps["anna"])
        self.assertEqual(self.emps["anna"].department, "财务")
        self.assertEqual(dept.unlisted(self.db), [])
        with self.assertRaises(HTTPException) as caught:
            org_router.merge_unlisted({"from": "财务部", "to_id": self.by("财务").id}, self.hrmgr, self.db)
        self.assertEqual(caught.exception.status_code, 404)


if __name__ == "__main__":
    unittest.main()
