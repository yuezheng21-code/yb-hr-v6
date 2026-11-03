"""WMS access follows the warehouse (round 11a, security fix; docs/HR与WMS仓库打通方案.md 2.3).

Finding: services/wms_sso.access_for gave every active HR worker account WMS 'worker' at EVERY client-warehouse WMS —
site_warehouse_codes is None for role worker, so the warehouse check was skipped — and test_wms_sso asserted it. Now:
· a worker enters only the WMS of a warehouse they may work at today: employee_site_codes of their active employee
  record (home + secondary warehouses + an active placement there today), the rule clocking and the WMS roster use;
· a team leader → WMS worker (supervisor on the PDA) only at their site_warehouse_codes, and only with an active
  employee record (the PDA account is the emp_no);
· an instance without an HR warehouse: HR admins and explicit per-person overrides only;
· per-person overrides (WmsUserLink) still come first;
· a placement that ends (or is cancelled, shortened, moved) revokes the person's WMS sessions they lost (revoke_lost)."""
import unittest
from datetime import timedelta
from unittest import mock

from sqlalchemy import create_engine, select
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
        # a team leader works on the PDA as the person of their employee record: none yet → no WMS
        self.assertEqual((self.role("tl", self.w1), self.role("tl", self.w2)), (None, None))
        self.db.add(Employee(emp_no="E7", name="Tina", status="active", source_type="own", primary_warehouse="W2",
                             user_id=self.users["tl"].id))
        self.db.commit()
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

    # ── round 11a fix round ──
    def close(self, assignment, status):
        body = staffing.AssignmentIn(employee_id=assignment.employee_id, work_package_id=assignment.work_package_id,
                                     effective_from=assignment.effective_from, effective_until=None, status=status)
        with mock.patch.object(wms_sso, "revoke_lost"):
            staffing.update_assignment(assignment.id, body, self.users["adm"], self.db)
        self.db.refresh(assignment)
        return assignment

    def test_closing_a_placement_without_end_date_writes_today(self):
        """Before: completed / cancelled without an end date stayed open-ended (the WMS push window admitted records for
        any later day). Now staffing writes the end date: today, never before the start, never past the package end."""
        from backend.routers import operations
        self.assertEqual(self.close(self.placement, "completed").effective_until, self.today)
        windows = operations._placement_windows(self.db, "W1")[self.e_placed.id]
        self.assertEqual([w[:2] for w in windows], [(self.today - timedelta(days=10), self.today)])
        # a planned placement that has not started, cancelled: its own first day (the dates stay valid)
        future = WorkAssignment(employee_id=self.e_second.id, work_package_id=self.pkg.id, warehouse_code="W1",
                                effective_from=self.today + timedelta(days=5), status="planned")
        self.db.add(future)
        self.db.commit()
        self.assertEqual(self.close(future, "cancelled").effective_until, self.today + timedelta(days=5))
        # a work package that ended already: the placement ends with it
        other = WorkAssignment(employee_id=self.e_home.id, work_package_id=self.pkg.id, warehouse_code="W1",
                               effective_from=self.today - timedelta(days=30), status="active")
        self.db.add(other)
        self.pkg.effective_until = self.today - timedelta(days=2)
        self.db.commit()
        self.assertEqual(self.close(other, "completed").effective_until, self.today - timedelta(days=2))
        # an end date given is kept
        body = staffing.AssignmentIn(employee_id=self.e_placed.id, work_package_id=self.pkg.id,
                                     effective_from=self.placement.effective_from, effective_until=self.today - timedelta(days=3),
                                     status="completed")
        with mock.patch.object(wms_sso, "revoke_lost"):
            staffing.update_assignment(self.placement.id, body, self.users["adm"], self.db)
        self.db.refresh(self.placement)
        self.assertEqual(self.placement.effective_until, self.today - timedelta(days=3))

    def test_changing_the_home_warehouse_revokes_the_lost_wms(self):
        """Before: a new home / secondary warehouse in the employee record left the old warehouse's WMS sessions open."""
        from backend.routers import employees
        from backend.schemas.employee import EmployeeUpdate
        admin = self.users["adm"]
        with mock.patch.object(wms_sso, "revoke_lost") as revoke_lost:
            employees.update_employee(self.e_home.id, EmployeeUpdate(phone="0201 123"), admin, self.db)
        revoke_lost.assert_not_called()                                       # nothing about the sites changed
        with mock.patch.object(wms_sso, "revoke_lost") as revoke_lost:
            employees.update_employee(self.e_home.id, EmployeeUpdate(primary_warehouse="W2"), admin, self.db)
        self.assertEqual(revoke_lost.call_count, 1)
        self.assertEqual(revoke_lost.call_args.args[1].id, self.users["w_home"].id)
        # what it does: W1 (no longer a site) and the instance without a warehouse are told, W2 (new home) is kept
        with mock.patch.object(wms_sso.httpx, "post") as post:
            post.return_value.status_code = 200
            wms_sso.revoke_lost(self.db, self.users["w_home"], wait=True)
        self.assertEqual(sorted(c.args[0] for c in post.call_args_list),
                         ["https://wms-a.example.com/api/v2/sso/revoke", "https://wms-c.example.com/api/v2/sso/revoke"])

    def test_approved_transfer_and_contract_warehouse_change_revoke_the_lost_wms(self):
        """Before: only the employee-record edit revoked; an approved long-term transfer (decision and scheduled job) and a
        contract that moves the home warehouse left the old warehouse's WMS sessions open for up to ~10 h."""
        from backend.models.staff_change import StaffChangeRequest
        from backend.routers import staff_changes
        StaffChangeRequest.__table__.create(self.db.get_bind(), checkfirst=True)   # not in backend.models' import list
        hr2 = User(username="hr2", password_hash="x", display_name="HR Zwei", role="hr")
        self.db.add(hr2)
        self.db.flush()

        def request(status="pending", day=None):
            row = StaffChangeRequest(employee_id=self.e_home.id, change_type="warehouse_transfer", effective_date=day or self.today,
                                     from_value=self.e_home.primary_warehouse, to_value="W2" if self.e_home.primary_warehouse == "W1" else "W1",
                                     reason="Umsetzung", status=status, requested_by_user_id=self.users["adm"].id,
                                     requested_by_name="adm")
            self.db.add(row)
            self.db.commit()
            return row

        row = request()
        with mock.patch.object(wms_sso, "revoke_lost") as revoke_lost:
            staff_changes.decide_staff_change(row.id, staff_changes.StaffChangeDecisionIn(decision="approved"), hr2, self.db)
        self.assertEqual(self.db.get(Employee, self.e_home.id).primary_warehouse, "W2")
        self.assertEqual(revoke_lost.call_count, 1)
        self.assertEqual(revoke_lost.call_args.args[1].id, self.users["w_home"].id)

        request(status="scheduled")                                         # back to W1 by the scheduled HR job
        with mock.patch.object(wms_sso, "revoke_lost") as revoke_lost:
            self.assertEqual(staff_changes.apply_due_staff_changes(self.db), 1)
        self.assertEqual(self.db.get(Employee, self.e_home.id).primary_warehouse, "W1")
        self.assertEqual(revoke_lost.call_count, 1)

        row = request()                                                     # a rejected transfer changes nothing
        with mock.patch.object(wms_sso, "revoke_lost") as revoke_lost:
            staff_changes.decide_staff_change(row.id, staff_changes.StaffChangeDecisionIn(decision="rejected", note="nein"), hr2, self.db)
        revoke_lost.assert_not_called()

        import inspect

        from backend.routers import personnel
        source = inspect.getsource(personnel.create_contract)                # the contract path moves the home warehouse too
        self.assertIn("home_before", source)
        self.assertIn("revoke_lost(db, account)", source)

    def test_daily_job_ends_wms_access_of_placements_that_ran_out(self):
        """A placement that runs out by its end date changes nothing in HR, so before nobody ended its WMS sessions.
        The daily job does, from the day after the end date (the last day is still a working day there)."""
        import inspect

        from backend.models.audit_log import AuditLog
        from backend.services import access, terminations
        self.assertIn("revoke_ended_placements", inspect.getsource(terminations._run_due_jobs))   # registered in the HR job loop
        self.placement.effective_until = self.today - timedelta(days=1)       # ran out yesterday (status still active)
        temp_user = User(username="w_temp", password_hash="x", display_name="w_temp", role="worker")
        self.db.add(temp_user)
        self.db.flush()
        self.users["w_temp"] = temp_user
        temp = Employee(emp_no="E5", name="Eli", status="active", source_type="own", primary_warehouse="W2", user_id=temp_user.id)
        self.db.add(temp)
        self.db.flush()
        self.db.add(WorkAssignment(employee_id=temp.id, work_package_id=self.pkg.id, warehouse_code="W1",
                                   effective_from=self.today - timedelta(days=5), effective_until=self.today, status="active"))
        self.db.commit()

        def run(day):
            with mock.patch.object(wms_sso.httpx, "post") as post, mock.patch.object(access, "business_date", return_value=day):
                post.return_value.status_code = 200
                n = wms_sso.revoke_ended_placements(self.db)
            return n, sorted((c.args[0], c.kwargs["json"]["token"]) for c in post.call_args_list)

        def revoked_users(calls):
            import jwt
            return sorted({(url.split("//")[1].split(".")[0], jwt.decode(token, SECRET, algorithms=["HS256"],
                                                                          options={"verify_aud": False})["sub"]) for url, token in calls})

        placed, temp_id = str(self.users["w_placed"].id), str(temp_user.id)
        n, calls = run(self.today)
        self.assertEqual(n, 1)                                                # E2 only: E5's placement ends today
        # E2 loses W1 (and the instance without a warehouse); W2, their home, is kept
        self.assertEqual(revoked_users(calls), [("wms-a", placed), ("wms-c", placed)])
        self.assertEqual(self.role("w_temp", self.w1), "worker")              # E5 still works at W1 today
        self.assertEqual(run(self.today), (0, []))                            # once a day
        marker = self.db.scalar(select(AuditLog).where(AuditLog.action == wms_sso.PLACEMENT_END_JOB))
        self.assertEqual(marker.target_id, self.today.isoformat())
        # the next day E5's placement has run out: their W1 session ends (W2, home, stays); E2 is not asked again
        n, calls = run(self.today + timedelta(days=1))
        self.assertEqual(n, 1)
        self.assertEqual(revoked_users(calls), [("wms-a", temp_id), ("wms-c", temp_id)])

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
