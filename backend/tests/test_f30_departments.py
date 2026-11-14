"""F-30: a department can be given when a person is created or edited, chosen from one list (system setting departments),
so that the department scopes (office unit, manager links, delegation) do not split over two spellings."""
import unittest
from types import SimpleNamespace
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.database import Base
from backend.models.employee import Employee
from backend.models.user import User
from backend.routers import employees as E
from backend.routers import org as org_router
from backend.schemas.employee import EmployeeCreate, EmployeeUpdate
from backend.services import org


class DepartmentTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.hr = User(username="hr1", password_hash="x", display_name="HR", role="hr", is_active=True)
        self.worker = User(username="anna", password_hash="x", display_name="Anna", role="worker", is_active=True)
        self.db.add_all([self.hr, self.worker])
        self.db.flush()
        self.emp = Employee(emp_no="YB-2026-001", name="Anna", source_type="own", status="active", user_id=self.worker.id,
                            department="财务部")                                    # a spelling from before the list
        self.db.add(self.emp)
        self.db.commit()

    def put(self, **fields):
        return E.update_employee(self.emp.id, EmployeeUpdate(**fields), self.hr, self.db)

    def test_the_list_and_its_checks(self):
        self.assertEqual(org.departments(), ["行政", "人事", "财务", "运营", "IT"])
        self.assertEqual(org.validate_departments([" 行政 ", "IT"]), ["行政", "IT"])
        for bad in ([], ["行政", "行政"], [""], ["x" * 21], "行政"):
            with self.assertRaises(ValueError, msg=bad):
                org.validate_departments(bad)
        with mock.patch.object(org, "departments", return_value=["行政", "仓储"]):
            self.assertEqual(org.require_department("仓储"), "仓储")
        self.assertIsNone(org.require_department("  "))

    def test_an_edit_takes_a_department_of_the_list_and_refuses_another_spelling(self):
        self.put(department="财务")
        self.db.refresh(self.emp)
        self.assertEqual(self.emp.department, "财务")
        with self.assertRaises(HTTPException) as caught:
            self.put(department="财务部")                                              # no longer its own value: refused
        self.assertEqual(caught.exception.status_code, 422)
        self.put(department="")
        self.db.refresh(self.emp)
        self.assertIsNone(self.emp.department)

    def test_a_record_keeps_its_old_spelling_when_the_card_sends_it_back(self):
        self.put(department="财务部", phone="0151")                                    # its own current value: kept
        self.db.refresh(self.emp)
        self.assertEqual((self.emp.department, self.emp.phone), ("财务部", "0151"))

    def test_a_new_person_gets_a_department_of_the_list_only(self):
        body = dict(name="Ben", source_type="own", account_password="geheim-12345", hourly_rate=None)
        out = E.create_employee(EmployeeCreate(**body, department="人事"), self.hr, self.db)
        self.assertEqual(out["department"], "人事")
        with self.assertRaises(HTTPException) as caught:
            E.create_employee(EmployeeCreate(**{**body, "name": "Cem"}, department="Personalabteilung"), self.hr, self.db)
        self.assertEqual(caught.exception.status_code, 422)

    def test_the_pages_get_the_list(self):
        meta = org_router.meta(user=SimpleNamespace(role="hr"))
        self.assertEqual(meta["departments"], org.departments())


if __name__ == "__main__":
    unittest.main()
