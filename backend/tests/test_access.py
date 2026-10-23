import unittest
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy import select

from backend.models.employee import Employee
from backend.services.access import (require_global_roles, require_permission,
                                     require_warehouse_scope, scoped_employees,
                                     warehouse_scope_query)
from backend.routers.employees import _strip_sensitive


class EmployeeAccessTests(unittest.TestCase):
    class WarehouseDB:
        def __init__(self, zone):
            self.zone = zone

        def scalar(self, _statement):
            return SimpleNamespace(code="UNA", zone=self.zone)

    def test_warehouse_scope_blocks_wrong_warehouse(self):
        user = SimpleNamespace(role="wh", bound_warehouse="UNA", bound_zone=None)
        with self.assertRaises(HTTPException):
            require_warehouse_scope(self.WarehouseDB("zone1"), user, "DBG")

    def test_warehouse_scope_enforces_zone(self):
        user = SimpleNamespace(role="mgr", bound_warehouse=None, bound_zone="zone1")
        with self.assertRaises(HTTPException):
            require_warehouse_scope(self.WarehouseDB("zone2"), user, "UNA")


    def test_manager_scope_uses_active_appointments_and_intersects_legacy_binding(self):
        user = SimpleNamespace(
            id=44,
            role="mgr",
            bound_warehouse="una",
            bound_zone=None,
            bound_biz_line=None,
            bound_supplier_id=None,
        )
        statement = select(Employee.id).where(
            Employee.primary_warehouse.in_(warehouse_scope_query(user))
        )
        compiled = str(statement.compile(compile_kwargs={"literal_binds": True}))
        self.assertIn("staff_scope_assignments.user_id = 44", compiled)
        self.assertIn("staff_scope_assignments.status = 'active'", compiled)
        self.assertIn("staff_scope_assignments.scope_type = 'region'", compiled)
        self.assertIn("warehouses.code = 'UNA'", compiled)

    def test_unassigned_manager_warehouse_query_fails_closed(self):
        user = SimpleNamespace(
            id=45,
            role="wh",
            bound_warehouse=None,
            bound_zone=None,
            bound_biz_line=None,
        )
        statement = select(Employee.id).where(
            Employee.primary_warehouse.in_(warehouse_scope_query(user))
        )
        compiled = str(statement.compile(compile_kwargs={"literal_binds": True}))
        self.assertIn("employees.primary_warehouse IN (SELECT warehouses.code", compiled)
        self.assertIn("warehouses.id = -1", compiled)


    def test_package_only_appointment_does_not_expand_to_whole_warehouse(self):
        user = SimpleNamespace(
            id=46,
            role="mgr",
            bound_warehouse=None,
            bound_zone=None,
            bound_biz_line=None,
        )
        compiled = str(warehouse_scope_query(user).compile(compile_kwargs={"literal_binds": True}))
        self.assertNotIn("work_packages", compiled)
        self.assertIn("staff_scope_assignments.scope_type = 'warehouse'", compiled)
        self.assertIn("warehouses.id = -1", compiled)

    def test_supplier_scope_is_constrained_to_its_supplier(self):
        user = SimpleNamespace(role="sup", bound_supplier_id=12, bound_warehouse=None, bound_biz_line=None, permissions=None)
        statement = scoped_employees(select(Employee), user)
        compiled = str(statement.compile(compile_kwargs={"literal_binds": True}))
        self.assertIn("employees.supplier_id = 12", compiled)

    def test_unbound_supplier_has_empty_scope(self):
        user = SimpleNamespace(role="sup", bound_supplier_id=None, bound_warehouse=None, bound_biz_line=None, permissions=None)
        compiled = str(scoped_employees(select(Employee), user).compile(compile_kwargs={"literal_binds": True}))
        self.assertIn("employees.id = -1", compiled)

    def test_custom_permission_replaces_role_default(self):
        user = SimpleNamespace(role="hr", permissions='["employees.read"]')
        require_permission(user, "employees.read")
        with self.assertRaises(HTTPException):
            require_permission(user, "personnel.approve")

    def test_global_endpoint_rejects_bound_department_account(self):
        user = SimpleNamespace(
            role="fin",
            bound_supplier_id=None,
            bound_warehouse="UNA",
            bound_biz_line=None,
            bound_zone=None,
        )
        with self.assertRaises(HTTPException):
            require_global_roles(user, {"admin", "fin"})


    def test_unscoped_manager_still_cannot_use_a_global_endpoint(self):
        with self.assertRaises(HTTPException):
            require_global_roles(SimpleNamespace(role="mgr"), {"admin", "mgr"})

    def test_global_endpoint_allows_unbound_finance_and_admin(self):
        require_global_roles(SimpleNamespace(role="fin"), {"admin", "fin"})
        require_global_roles(SimpleNamespace(role="admin"), {"admin", "fin"})

    def test_supplier_employee_view_hides_home_and_payroll_fields(self):
        profile = {
            "id": 8, "emp_no": "E-8", "name": "Worker", "phone": "123",
            "address": "private", "id_number": "passport", "hourly_rate": 20.0,
            "tax_id": "tax", "shoe_size": "42",
        }
        result = _strip_sensitive(profile, "sup")
        self.assertEqual(result["phone"], "123")
        self.assertIsNone(result["address"])
        self.assertIsNone(result["id_number"])
        self.assertIsNone(result["hourly_rate"])
        self.assertIsNone(result["tax_id"])

    def test_finance_keeps_payroll_fields_but_hides_home_address(self):
        profile = {
            "id": 8, "emp_no": "E-8", "name": "Worker", "phone": "123",
            "address": "private", "hourly_rate": 20.0, "tax_id": "tax", "iban": "iban",
        }
        result = _strip_sensitive(profile, "fin")
        self.assertEqual(result["hourly_rate"], 20.0)
        self.assertEqual(result["tax_id"], "tax")
        self.assertEqual(result["iban"], "iban")
        self.assertIsNone(result["address"])
        self.assertIsNone(result["phone"])

    def test_all_configured_scope_dimensions_are_combined(self):
        user = SimpleNamespace(
            role="hr",
            bound_supplier_id=12,
            bound_warehouse="UNA",
            bound_biz_line="579",
            bound_zone=None,
            permissions=None,
        )
        compiled = str(scoped_employees(select(Employee), user).compile(compile_kwargs={"literal_binds": True}))
        self.assertIn("employees.supplier_id = 12", compiled)
        self.assertIn("warehouses.code = 'UNA'", compiled)
        self.assertIn("employees.biz_line = '579'", compiled)


if __name__ == "__main__":
    unittest.main()
