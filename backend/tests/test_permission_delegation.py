import json
import unittest
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.database import Base
from backend.models.employee import Employee
from backend.models.user import User
from backend.routers.permission_delegation import list_delegation_options, update_delegated_permissions
from backend.services import access


class PermissionDelegationTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        access._apply_permission_matrix(access._BASE_ROLE_PERMISSIONS)
        access._PERMISSION_MATRIX_LOADED = True
        self.director = User(
            username="hr_director", password_hash="hash", display_name="HR Director",
            role="hr", account_category="employee", can_delegate_permissions=True,
            is_active=True,
        )
        self.worker = User(
            username="employee", password_hash="hash", display_name="Employee",
            role="worker", account_category="employee", is_active=True,
        )
        self.other_department = User(
            username="outside", password_hash="hash", display_name="Outside",
            role="worker", account_category="employee", is_active=True,
        )
        self.db.add_all([self.director, self.worker, self.other_department])
        self.db.flush()
        self.worker.manager_user_id = self.director.id
        self.other_department.manager_user_id = self.director.id
        self.db.add_all([
            Employee(emp_no="HR-1", name="HR Director", department="HR", status="active", user_id=self.director.id),
            Employee(emp_no="HR-2", name="Employee", department="HR", status="active", user_id=self.worker.id),
            Employee(emp_no="OP-1", name="Outside", department="Operations", status="active", user_id=self.other_department.id),
        ])
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_only_same_department_managed_employee_is_visible_and_grantable(self):
        result = list_delegation_options(user=self.director, db=self.db)
        self.assertEqual(result["department"], "HR")
        self.assertEqual([row["id"] for row in result["users"]], [self.worker.id])

        expires_at = (access.business_date() + timedelta(days=30)).isoformat()
        saved = update_delegated_permissions(
            self.worker.id,
            {"permissions": ["management.report.read"], "expires_at": expires_at, "reason": "temporary reporting cover"},
            user=self.director,
            db=self.db,
        )
        self.assertEqual(saved["permissions"][0]["permission"], "management.report.read")
        self.assertIn("management.report.read", access.permissions(self.worker))

        with self.assertRaises(HTTPException) as outside:
            update_delegated_permissions(
                self.other_department.id,
                {"permissions": [], "expires_at": expires_at, "reason": "should not cross departments"},
                user=self.director,
                db=self.db,
            )
        self.assertEqual(outside.exception.status_code, 404)

    def test_expired_or_out_of_role_grants_do_not_expand_access(self):
        self.worker.permission_grants = json.dumps([
            {"permission": "management.report.write", "expires_at": (access.business_date() - timedelta(days=1)).isoformat()},
            {"permission": "hr.compensation.read", "expires_at": (access.business_date() + timedelta(days=5)).isoformat()},
        ])
        effective = access.permissions(self.worker)
        self.assertNotIn("management.report.write", effective)
        self.assertNotIn("hr.compensation.read", effective)
        self.assertIn("management.report.feedback", effective)

    def test_delegation_adds_new_low_risk_permission_until_expiry(self):
        expires_at = (access.business_date() + timedelta(days=30)).isoformat()
        self.assertNotIn("hr.training.read", access.permissions(self.worker))
        update_delegated_permissions(
            self.worker.id,
            {"permissions": ["hr.training.read"], "expires_at": expires_at, "reason": "training coordinator cover"},
            user=self.director,
            db=self.db,
        )
        self.assertIn("hr.training.read", access.permissions(self.worker))

    def test_cannot_grant_permission_outside_delegatable_set(self):
        expires_at = (access.business_date() + timedelta(days=30)).isoformat()
        with self.assertRaises(HTTPException) as error:
            update_delegated_permissions(
                self.worker.id,
                {"permissions": ["hr.compensation.read"], "expires_at": expires_at, "reason": "payroll data stays with admin"},
                user=self.director,
                db=self.db,
            )
        self.assertEqual(error.exception.status_code, 403)

if __name__ == "__main__":
    unittest.main()
