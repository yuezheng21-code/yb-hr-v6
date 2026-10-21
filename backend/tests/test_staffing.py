import unittest
from datetime import date
from types import SimpleNamespace

from fastapi import HTTPException

from backend.routers.staffing import (
    SCOPE_TARGET_TYPES,
    _authorize,
    _scope_authorize,
    _validate_assignment_dates,
    _validate_employer_source,
)


class StaffingValidationTests(unittest.TestCase):
    def test_only_operations_and_hr_roles_can_write_assignments(self):
        _authorize(SimpleNamespace(role="mgr", bound_supplier_id=None), write=True)
        with self.assertRaises(HTTPException) as denied:
            _authorize(SimpleNamespace(role="fin", bound_supplier_id=None), write=True)
        self.assertEqual(denied.exception.status_code, 403)

    def test_supplier_accounts_need_binding_but_warehouse_scope_is_resolved_separately(self):
        with self.assertRaises(HTTPException):
            _authorize(SimpleNamespace(role="sup", bound_supplier_id=None))
        # A warehouse account can now be authorized by an organizational appointment;
        # row access is still fail-closed by the centralized warehouse-scope helper.
        _authorize(SimpleNamespace(role="wh", bound_warehouse=None))

    def test_only_admin_and_hr_can_change_appointments(self):
        _scope_authorize(SimpleNamespace(role="mgr", bound_supplier_id=None))
        with self.assertRaises(HTTPException):
            _scope_authorize(SimpleNamespace(role="mgr", bound_supplier_id=None), write=True)
        with self.assertRaises(HTTPException):
            _scope_authorize(SimpleNamespace(role="wh", bound_supplier_id=None), write=True)

    def test_team_leader_appointments_are_limited_to_enforced_warehouse_scope(self):
        self.assertEqual(SCOPE_TARGET_TYPES["team_leader"], {"warehouse"})

    def test_internal_employee_cannot_be_booked_as_subcontractor_staff(self):
        employee = SimpleNamespace(source_type="own", supplier_id=None)
        with self.assertRaises(HTTPException) as denied:
            _validate_employer_source(employee, "subcontractor", 12)
        self.assertEqual(denied.exception.status_code, 422)

    def test_subcontractor_assignment_must_match_employee_supplier(self):
        employee = SimpleNamespace(source_type="supplier", supplier_id=12)
        _validate_employer_source(employee, "subcontractor", 12)
        with self.assertRaises(HTTPException):
            _validate_employer_source(employee, "subcontractor", 13)

    def test_short_term_assignment_remains_separate_from_employer_type(self):
        employee = SimpleNamespace(source_type="own", supplier_id=None)
        _validate_employer_source(employee, "our_company", None)

    def test_assignment_period_must_fit_package_period(self):
        package = SimpleNamespace(
            effective_from=date(2026, 1, 1),
            effective_until=date(2026, 12, 31),
            status="active",
        )
        _validate_assignment_dates(package, date(2026, 2, 1), date(2026, 2, 28), "active", "ongoing")
        with self.assertRaises(HTTPException) as denied:
            _validate_assignment_dates(package, date(2025, 12, 1), date(2026, 2, 28), "planned", "ongoing")
        self.assertEqual(denied.exception.status_code, 422)

    def test_short_term_assignment_requires_an_end_date(self):
        package = SimpleNamespace(effective_from=date(2026, 1, 1), effective_until=None, status="active")
        with self.assertRaises(HTTPException) as denied:
            _validate_assignment_dates(package, date(2026, 2, 1), None, "planned", "short_term")
        self.assertEqual(denied.exception.status_code, 422)

    def test_completed_package_can_close_assignment_but_cannot_take_new_work(self):
        package = SimpleNamespace(
            effective_from=date(2026, 1, 1),
            effective_until=date(2026, 12, 31),
            status="completed",
        )
        _validate_assignment_dates(package, date(2026, 2, 1), date(2026, 2, 28), "completed", "ongoing")
        with self.assertRaises(HTTPException):
            _validate_assignment_dates(package, date(2026, 2, 1), None, "active", "ongoing")


if __name__ == "__main__":
    unittest.main()
