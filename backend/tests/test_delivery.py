import unittest
from datetime import date
from types import SimpleNamespace

from fastapi import HTTPException

from backend.routers.delivery import (
    _authorize,
    _require_customer_access,
    _require_warehouse_access,
    _validate_dates,
)


class Result:
    def __init__(self, values):
        self.values = values

    def all(self):
        return self.values


class ScopedDB:
    def __init__(self, warehouse_code="UNA", visible_codes=("UNA",), customer_id=7, link_id=1):
        self.warehouse_code = warehouse_code
        self.visible_codes = list(visible_codes)
        self.customer_id = customer_id
        self.link_id = link_id

    def get(self, model, record_id):
        if record_id != self.customer_id:
            return None
        return SimpleNamespace(id=record_id, is_active=True)

    def scalar(self, _statement):
        if self.warehouse_code is None:
            return None
        if self.link_id is None:
            return None
        if self.warehouse_code == "CUSTOMER":
            return self.link_id
        return SimpleNamespace(code=self.warehouse_code, status="active")

    def scalars(self, _statement):
        return Result(self.visible_codes)


class DeliverySetupAccessTests(unittest.TestCase):
    def test_read_roles_and_write_roles_are_distinct(self):
        _authorize(SimpleNamespace(role="fin", bound_supplier_id=None))
        with self.assertRaises(HTTPException) as denied:
            _authorize(SimpleNamespace(role="fin", bound_supplier_id=None), write=True)
        self.assertEqual(denied.exception.status_code, 403)

    def test_supplier_bound_internal_account_cannot_manage_client_contracts(self):
        with self.assertRaises(HTTPException) as denied:
            _authorize(SimpleNamespace(role="hr", bound_supplier_id=19), write=True)
        self.assertEqual(denied.exception.status_code, 403)

    def test_admin_can_manage_even_if_account_has_legacy_supplier_binding(self):
        _authorize(SimpleNamespace(role="admin", bound_supplier_id=19), write=True)

    def test_work_package_and_contract_dates_must_be_ordered(self):
        _validate_dates(date(2026, 1, 1), date(2026, 1, 2))
        with self.assertRaises(HTTPException) as denied:
            _validate_dates(date(2026, 1, 2), date(2026, 1, 1))
        self.assertEqual(denied.exception.status_code, 422)

    def test_bound_warehouse_cannot_read_or_write_another_warehouse(self):
        user = SimpleNamespace(
            role="mgr", bound_warehouse="UNA", bound_zone=None, bound_biz_line=None,
        )
        db = ScopedDB(warehouse_code="DBG", visible_codes=("UNA",))
        with self.assertRaises(HTTPException) as denied:
            _require_warehouse_access(db, user, "DBG")
        self.assertEqual(denied.exception.status_code, 403)

    def test_bound_warehouse_can_access_its_own_warehouse(self):
        user = SimpleNamespace(
            role="mgr", bound_warehouse="UNA", bound_zone=None, bound_biz_line=None,
        )
        result = _require_warehouse_access(
            ScopedDB(warehouse_code="UNA", visible_codes=("UNA",)), user, "UNA"
        )
        self.assertEqual(result.code, "UNA")

    def test_scoped_account_cannot_access_customer_without_a_local_site_link(self):
        user = SimpleNamespace(
            role="hr", bound_warehouse="UNA", bound_zone=None, bound_biz_line=None,
        )
        with self.assertRaises(HTTPException) as denied:
            _require_customer_access(
                ScopedDB(visible_codes=("UNA",), customer_id=7, link_id=None), user, 7
            )
        self.assertEqual(denied.exception.status_code, 403)


if __name__ == "__main__":
    unittest.main()
