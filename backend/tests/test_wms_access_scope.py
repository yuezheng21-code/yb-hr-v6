"""WMS access follows the warehouse (round 11a, security fix; docs/HR与WMS仓库打通方案.md 2.3).

Finding: services/wms_sso.access_for gave every active HR worker account WMS 'worker' at EVERY client-warehouse WMS —
site_warehouse_codes is None for role worker, so the warehouse check was skipped — and test_wms_sso asserted it. Now:
· a worker enters only the WMS of a warehouse they may work at today: employee_site_codes of their active employee
  record (home + secondary warehouses + an active placement there today), the rule clocking and the WMS roster use;
· a team leader → WMS worker (supervisor on the PDA) only at their site_warehouse_codes;
· an instance without an HR warehouse: HR admins and explicit per-person overrides only;
· per-person overrides (WmsUserLink) still come first;
· a placement that ends (or is cancelled, shortened, moved) revokes the person's WMS sessions they lost (revoke_lost)."""
import unittest
from datetime import timedelta
from unittest import mock

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.domain import CustomerContract, CustomerWarehouseLink, StaffScopeAssignment, WorkAssignment, WorkPackage
from backend.models.employee import Employee
from backend.models.finance import Customer
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.models.wms_link import WmsInstance, WmsUserLink
from backend.routers import staffing
from backend.services import wms_sso
from backend.services.access import business_date

SECRET = "s" * 40


class WmsAccessScopeTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        db = self.db = sessionmaker(bind=self.engine)()
        self.today = business_date()
        db.add_all([Warehouse(code="W1", name="Essen", zone="鲁尔东"), Warehouse(code="W2", name="Dortmund", zone="鲁尔东")])
        self.users = {}
        for name, role in (("adm", "admin"), ("w_home", "worker"), ("w_placed", "worker"), ("w_none", "worker"),
                           ("w_second", "worker"), ("w_gone", "worker"), ("tl", "team_leader"), ("tl_free", "team_leader"),
                           ("od", "operations_director"), ("wm", "warehouse_manager")):
            self.users[name] = User(username=name, password_hash="x", display_name=name, role=role)
        db.add_all(self.users.values())
        db.flush()
        u = self.users
        self.e_home = Employee(emp_no="E1", name="Ann", status="active", source_type="own", primary_warehouse="W1", user_id=u["w_home"].id)
        self.e_placed = Employee(emp_no="E2", name="Ben", status="active", source_type="own", primary_warehouse="W2", user_id=u["w_placed"].id)
        self.e_second = Employee(emp_no="E3", name="Cem", status="active", source_type="own", primary_warehouse="W2",
                                 secondary_warehouses='["W1"]', user_id=u["w_second"].id)
        self.e_gone = Employee(emp_no="E4", name="Dana", status="terminated", source_type="own", primary_warehouse="W1", user_id=u["w_gone"].id)
        db.add_all([self.e_home, self.e_placed, self.e_second, self.e_gone])
        customer = Customer(name="Kunde A GmbH")
        db.add(customer)
        db.flush()
        db.add(CustomerWarehouseLink(customer_id=customer.id, warehouse_code="W1"))
        contract = CustomerContract(contract_no="C-1", customer_id=customer.id, title="Retouren", delivery_model="werkvertrag",
                                    effective_from=self.today - timedelta(days=90), status="active")
        db.add(contract)
        db.flush()
        self.pkg = WorkPackage(package_no="WP-W1", customer_contract_id=contract.id, customer_id=customer.id, warehouse_code="W1",
                               name="Retouren Essen", delivery_model="werkvertrag", effective_from=self.today - timedelta(days=90),
                               status="active")
        db.add(self.pkg)
        db.flush()
        self.placement = WorkAssignment(employee_id=self.e_placed.id, work_package_id=self.pkg.id, warehouse_code="W1",
                                        effective_from=self.today - timedelta(days=10), status="active")
        db.add(self.placement)
        db.add_all([
            StaffScopeAssignment(user_id=u["tl"].id, staff_role="team_leader", scope_type="work_package", work_package_id=self.pkg.id,
                                 effective_from=self.today - timedelta(days=10), status="active"),
            StaffScopeAssignment(user_id=u["wm"].id, staff_role="warehouse_manager", scope_type="warehouse", warehouse_code="W2",
                                 effective_from=self.today - timedelta(days=10), status="active"),
        ])
        self.w1 = WmsInstance(name="Kunde A Essen", warehouse_code="W1", base_url="https://wms-a.example.com", tenant_slug="w1",
                              secret_cipher=wms_sso.encrypt_secret(SECRET), active=True)
        self.w2 = WmsInstance(name="Kunde B Dortmund", warehouse_code="W2", base_url="https://wms-b.example.com", tenant_slug="w2",
                              secret_cipher=wms_sso.encrypt_secret(SECRET), active=True)
        self.nowh = WmsInstance(name="Alt ohne Lager", warehouse_code=None, base_url="https://wms-c.example.com", tenant_slug="alt",
                                secret_cipher=wms_sso.encrypt_secret(SECRET), active=True)
        db.add_all([self.w1, self.w2, self.nowh])
        db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def role(self, name, inst):
        return wms_sso.access_for(self.db, self.users[name], inst)[0]

    def test_a_worker_enters_only_the_wms_of_a_site_they_work_at_today(self):
        self.assertEqual((self.role("w_home", self.w1), self.role("w_home", self.w2)), ("worker", None))
        # placed at W1 today through a work package, home W2: both sites
        self.assertEqual((self.role("w_placed", self.w1), self.role("w_placed", self.w2)), ("worker", "worker"))
        self.assertEqual((self.role("w_second", self.w1), self.role("w_second", self.w2)), ("worker", "worker"))
        # an account without an employee record, or whose employee left, enters no WMS at all (the old hole)
        self.assertEqual((self.role("w_none", self.w1), self.role("w_none", self.w2)), (None, None))
        self.assertEqual(self.role("w_gone", self.w1), None)

    def test_placement_dates_decide(self):
        self.placement.effective_from = self.today + timedelta(days=1)      # starts tomorrow
        self.db.commit()
        self.assertIsNone(self.role("w_placed", self.w1))
        self.placement.effective_from, self.placement.effective_until = self.today - timedelta(days=10), self.today - timedelta(days=1)
        self.db.commit()
        self.assertIsNone(self.role("w_placed", self.w1))                   # ended yesterday
        self.placement.effective_until, self.placement.status = None, "cancelled"
        self.db.commit()
        self.assertIsNone(self.role("w_placed", self.w1))
        self.assertEqual(self.role("w_placed", self.w2), "worker")          # home warehouse unaffected

    def test_instance_without_warehouse_admins_and_overrides_only(self):
        self.assertEqual(self.role("adm", self.nowh), "admin")
        for name in ("w_home", "w_placed", "tl", "od", "wm"):
            self.assertIsNone(self.role(name, self.nowh), name)
        self.db.add(WmsUserLink(instance_id=self.nowh.id, user_id=self.users["w_home"].id, role="worker"))
        self.db.commit()
        self.assertEqual(self.role("w_home", self.nowh), "worker")

    def test_team_leader_and_managers_follow_their_appointment(self):
        self.assertEqual((self.role("tl", self.w1), self.role("tl", self.w2)), ("worker", None))
        self.assertEqual((self.role("tl_free", self.w1), self.role("tl_free", self.w2)), (None, None))   # no appointment
        self.assertEqual((self.role("wm", self.w1), self.role("wm", self.w2)), (None, "admin"))
        self.assertEqual((self.role("od", self.w1), self.role("od", self.w2)), ("admin", "admin"))      # unscoped director

    def test_override_comes_first(self):
        self.db.add_all([WmsUserLink(instance_id=self.w2.id, user_id=self.users["w_home"].id, role="worker"),
                         WmsUserLink(instance_id=self.w1.id, user_id=self.users["w_home"].id, role="none")])
        self.db.commit()
        self.assertEqual((self.role("w_home", self.w1), self.role("w_home", self.w2)), (None, "worker"))

    def test_ending_a_placement_revokes_the_lost_wms(self):
        admin = self.users["adm"]
        body = staffing.AssignmentIn(employee_id=self.e_placed.id, work_package_id=self.pkg.id, effective_from=self.placement.effective_from,
                                     effective_until=self.today - timedelta(days=1), status="completed")
        with mock.patch.object(wms_sso, "revoke_lost") as revoke_lost:
            staffing.update_assignment(self.placement.id, body, admin, self.db)
        self.assertEqual(revoke_lost.call_count, 1)
        self.assertEqual(revoke_lost.call_args.args[1].id, self.users["w_placed"].id)
        # and what revoke_lost does with it: the WMS of W1 (the lost site) is told — and the one without a warehouse,
        # which the old rule had let every worker into — while W2 (home) is kept
        with mock.patch.object(wms_sso.httpx, "post") as post:
            post.return_value.status_code = 200
            wms_sso.revoke_lost(self.db, self.users["w_placed"], wait=True)
        self.assertEqual(sorted(c.args[0] for c in post.call_args_list),
                         ["https://wms-a.example.com/api/v2/sso/revoke", "https://wms-c.example.com/api/v2/sso/revoke"])

    def test_no_account_no_revoke(self):
        self.e_placed.user_id = None
        self.db.commit()
        body = staffing.AssignmentIn(employee_id=self.e_placed.id, work_package_id=self.pkg.id, effective_from=self.placement.effective_from,
                                     effective_until=self.today - timedelta(days=1), status="completed")
        with mock.patch.object(wms_sso, "revoke_lost") as revoke_lost:
            staffing.update_assignment(self.placement.id, body, self.users["adm"], self.db)
        revoke_lost.assert_not_called()


if __name__ == "__main__":
    unittest.main()
