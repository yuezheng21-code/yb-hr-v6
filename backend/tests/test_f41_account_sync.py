"""F-41 (owner, 2026-11-18: 「姓名、邮箱、仓库、在职状态可以从花名册自动同步到账号」): the linked login account follows the
personnel record (services/account_sync). A write syncs what it changed; accounts that already differ are listed in 用户管理
and synced there (an empty record field takes the account's value instead of clearing it); 用户管理 keeps a linked
account's name, e-mail and warehouse as the record says."""
import json
import unittest
from datetime import date
from unittest import mock

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base
from backend.models.audit_log import AuditLog
from backend.models.employee import Employee
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.routers import admin as admin_router
from backend.routers import employees as E
from backend.routers import staff_changes as SC
from backend.schemas.employee import EmployeeCreate, EmployeeUpdate
from backend.schemas.user import UserCreate, UserUpdate
from backend.services import account_sync, departments as dept, positions

TODAY = date(2026, 11, 18)


class AccountFollowsRecordTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine, autoflush=False)()
        mk = lambda name, role, **kw: User(username=name, password_hash="x", display_name=name.title(), role=role,
                                           is_active=True, account_category="employee", **kw)
        self.admin, self.hr = mk("root", "admin"), mk("hrone", "hr")
        self.anna = mk("anna", "worker", email="anna.old@example.com", bound_warehouse="WH2")
        self.db.add_all([self.admin, self.hr, self.anna, Warehouse(code="WH1", name="One", status="active"),
                         Warehouse(code="WH2", name="Two", status="active")])
        self.db.flush()
        dept.ensure_seed(self.db)
        positions.ensure_seed(self.db)
        self.emp = Employee(emp_no="YB-1", name="Anna Berg", source_type="own", status="active", user_id=self.anna.id,
                            position="仓库工人", primary_warehouse="WH1")
        self.db.add(self.emp)
        self.db.commit()
        self.today = mock.patch("backend.routers.staff_changes.business_date", return_value=TODAY)
        self.today.start()

    def tearDown(self):
        self.today.stop()
        self.db.close()
        self.engine.dispose()

    def account(self):
        return self.db.get(User, self.anna.id)

    def test_a_roster_edit_moves_what_it_changed_to_the_account(self):
        E.update_employee(self.emp.id, EmployeeUpdate(phone="0151"), self.hr, self.db)
        acc = self.account()
        self.assertEqual((acc.display_name, acc.email, acc.bound_warehouse), ("Anna", "anna.old@example.com", "WH2"),
                         "a phone edit leaves the account alone: old differences wait for 用户管理")
        E.update_employee(self.emp.id, EmployeeUpdate(name="Anna Weber", email="Anna.Weber@Example.com", primary_warehouse="WH1"),
                          self.hr, self.db)
        acc = self.account()
        self.assertEqual((acc.display_name, acc.email, acc.bound_warehouse), ("Anna Weber", "anna.weber@example.com", "WH2"),
                         "the warehouse was saved unchanged (WH1): not a change, the old difference stays for 用户管理")
        E.update_employee(self.emp.id, EmployeeUpdate(primary_warehouse="WH2"), self.hr, self.db)
        E.update_employee(self.emp.id, EmployeeUpdate(primary_warehouse="WH1"), self.hr, self.db)
        self.assertEqual(self.account().bound_warehouse, "WH1")
        log = self.db.scalar(select(AuditLog).where(AuditLog.action == "account_follows_record"))
        self.assertEqual(json.loads(log.detail)["employee_id"], self.emp.id)
        E.update_employee(self.emp.id, EmployeeUpdate(email=""), self.hr, self.db)
        self.assertIsNone(self.account().email, "HR clears the e-mail: the account's goes too")

    def test_a_new_record_gives_its_account_name_email_and_warehouse(self):
        made = E.create_employee(EmployeeCreate(name="Ben Kurz", email="ben@example.com", position="叉车工", primary_warehouse="WH2",
                                                source_type="own", account_password="geheim-12345", hourly_rate=None), self.hr, self.db)
        acc = self.db.get(User, self.db.get(Employee, made["id"]).user_id)
        self.assertEqual((acc.display_name, acc.email, acc.bound_warehouse), ("Ben Kurz", "ben@example.com", None),
                         "a worker account is not bound: home and secondary sites come from the record")
        made = E.create_employee(EmployeeCreate(name="Cleo Lang", position="驻仓组长", primary_warehouse="WH2", source_type="own",
                                                account_password="geheim-12345", hourly_rate=None), self.hr, self.db)
        acc = self.db.get(User, self.db.get(Employee, made["id"]).user_id)
        self.assertEqual((acc.role, acc.bound_warehouse), ("team_leader", "WH2"), "a team lead's scope is the home warehouse")

    def test_a_warehouse_transfer_moves_the_bound_warehouse(self):
        E.update_employee(self.emp.id, EmployeeUpdate(primary_warehouse="WH1"), self.hr, self.db)
        row = SC.create_staff_change(SC.StaffChangeIn(employee_id=self.emp.id, change_type="warehouse_transfer", effective_date=TODAY,
                                                      target_value="WH2", reason="Standort gewechselt"), self.admin, self.db)
        SC.decide_staff_change(row["id"], SC.StaffChangeDecisionIn(decision="approved"), self.hr, self.db)
        self.assertEqual(self.account().bound_warehouse, "WH2")

    def test_an_office_account_has_no_warehouse_and_a_site_role_takes_the_records(self):
        self.anna.role, self.anna.bound_warehouse = "hr", None
        self.db.commit()
        account_sync.follow_record(self.db, self.emp, changed=["primary_warehouse"])
        self.assertIsNone(self.account().bound_warehouse)
        dept._set_role(self.db, self.account(), "warehouse_manager", self.admin, "test")
        self.assertEqual(self.account().bound_warehouse, "WH1")

    def test_coming_back_reopens_the_login_the_leave_closed_not_a_security_lock(self):
        acc = self.account()
        acc.is_active, acc.account_category = False, "employee"          # locked by hand while working
        self.db.commit()
        account_sync.follow_record(self.db, self.emp, changed=["status"])
        self.assertFalse(self.account().is_active)
        acc.account_category = "terminated"                             # closed by the leave
        self.emp.status = "inactive"
        self.db.commit()
        account_sync.follow_record(self.db, self.emp, changed=["status"])
        self.assertFalse(self.account().is_active, "still gone")
        self.emp.status = "active"                                      # a new contract on the same record
        account_sync.follow_record(self.db, self.emp, changed=["status"])
        self.assertEqual((self.account().is_active, self.account().account_category), (True, "employee"))

    def test_user_management_lists_and_syncs_old_differences(self):
        listed = admin_router.list_users(active_only=False, user=self.admin, db=self.db, role=None, q=None, skip=0, limit=200)
        row = next(r for r in listed if r["id"] == self.anna.id)
        self.assertEqual({d["field"]: d["action"] for d in row["record_diff"]},
                         {"display_name": "to_account", "email": "to_record", "bound_warehouse": "to_account"})
        self.assertEqual(row["record"]["primary_warehouse"], "WH1")
        out = admin_router.list_record_differences(user=self.admin, db=self.db)
        self.assertEqual([r["user_id"] for r in out], [self.anna.id])
        done = admin_router.follow_record_all(user=self.admin, db=self.db)
        self.assertEqual(done["synced"], 1)
        self.db.refresh(self.emp)
        acc = self.account()
        self.assertEqual(self.emp.email, "anna.old@example.com", "the e-mail typed only in 用户管理 went into the record")
        self.assertEqual((acc.display_name, acc.email, acc.bound_warehouse), ("Anna Berg", "anna.old@example.com", "WH1"))
        self.assertEqual(admin_router.list_record_differences(user=self.admin, db=self.db), [])

    def test_an_unbound_worker_account_stays_unbound(self):
        self.anna.bound_warehouse = None
        self.db.commit()
        E.update_employee(self.emp.id, EmployeeUpdate(primary_warehouse="WH2"), self.hr, self.db)
        self.assertIsNone(self.account().bound_warehouse)
        self.assertNotIn("bound_warehouse", [d["field"] for d in account_sync.differences(self.db, self.emp, self.account())])

    def test_an_email_another_active_login_uses_is_not_copied(self):
        self.db.add(User(username="other", password_hash="x", display_name="Other", role="worker", is_active=True,
                         email="shared@example.com", account_category="non_employee"))
        self.emp.email = "shared@example.com"
        self.db.commit()
        account_sync.follow_record(self.db, self.emp, changed=["email"])
        self.assertEqual(self.account().email, "anna.old@example.com")

    def test_user_management_keeps_a_linked_accounts_fields_as_the_record_says(self):
        admin_router.update_user(self.anna.id, UserUpdate(display_name="Annie", email="annie@example.com", bound_warehouse="WH2",
                                                          role="team_leader", employee_id=self.emp.id), self.admin, self.db)
        acc = self.account()
        self.assertEqual((acc.display_name, acc.email, acc.bound_warehouse, acc.role),
                         ("Anna", "anna.old@example.com", "WH1", "team_leader"),
                         "typed values are ignored; the role change brings the record's warehouse")
        # linking another account to a record: it takes the record's values at once
        self.db.add(Employee(emp_no="YB-2", name="Carl Dorn", source_type="own", status="active", primary_warehouse="WH2",
                             email="carl@example.com"))
        self.db.commit()
        carl = self.db.scalar(select(Employee).where(Employee.emp_no == "YB-2"))
        made = admin_router.create_user(UserCreate(username="carl", password="geheim-12345", display_name="C", role="team_leader",
                                                   account_category="employee", employee_id=carl.id), self.admin, self.db)
        self.assertEqual((made["display_name"], made["email"], made["bound_warehouse"]), ("Carl Dorn", "carl@example.com", "WH2"))


if __name__ == "__main__":
    unittest.main()
