"""GVP tariff floors apply only to agency workers on AÜG assignment days; Werkvertrag / Dienstvertrag staff and
anyone without an assignment only get the statutory minimum wage (MiLoG)."""
import unittest
from datetime import date
from types import SimpleNamespace
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.domain import WorkAssignment, WorkPackage
from backend.models.employee import Employee
from backend.models.hr_management import MinimumWageRule
from backend.models.personnel import EmployeeContract
from backend.routers.finance import _minimum_wage_top_up
from backend.routers.hr_management import MinimumWageRuleIn, _check_wage_scope
from backend.services import wage_policy as W
from backend.services.labor_law import is_aueg_on, minimum_wage_floor

SETTINGS = {"company_name": "Muster GmbH", "company_address": "Musterstr. 1", "company_representative": "GF",
            "social_rate": 0.21, "vacation_rate": 0.10, "sick_rate": 0.05, "default_margin": 0.20, "p1_hourly_rate": 20.0}


class AuegFloorTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        mock.patch.object(W.settings_store, "get_all", return_value=SETTINGS).start()
        self.db.add_all([
            MinimumWageRule(scope="DE_GENERAL", hourly_rate=13.90, effective_from=date(2026, 1, 1), effective_until=date(2026, 12, 31)),
            MinimumWageRule(scope="DE_GENERAL", hourly_rate=14.60, effective_from=date(2027, 1, 1)),
            MinimumWageRule(scope="GVP_EG1", applies_to="aueg", hourly_rate=15.00, effective_from=date(2026, 4, 1),
                            effective_until=date(2026, 12, 31)),
            MinimumWageRule(scope="GVP_EG1", applies_to="aueg", hourly_rate=15.50, effective_from=date(2027, 1, 1)),
            WorkPackage(package_no="P-AUEG", customer_contract_id=1, customer_id=1, warehouse_code="W1", name="Amazon AÜ",
                        delivery_model="aueg", effective_from=date(2026, 1, 1), status="active"),
            WorkPackage(package_no="P-WV", customer_contract_id=2, customer_id=1, warehouse_code="W2", name="Container Werkvertrag",
                        delivery_model="werkvertrag", effective_from=date(2026, 1, 1), status="active"),
        ])
        # people-7: a GVP grade rule applies to the person in that grade only (GVP_EG1 ↔ grade EG1)
        self.agency = Employee(emp_no="A1", name="Agency", status="active", source_type="own", hourly_rate=14.00, grade="EG1")
        self.works = Employee(emp_no="W1", name="Werk", status="active", source_type="own", hourly_rate=14.70)
        self.db.add_all([self.agency, self.works])
        self.db.commit()
        self.db.add_all([
            WorkAssignment(employee_id=self.agency.id, work_package_id=1, warehouse_code="W1", effective_from=date(2026, 5, 1), status="active"),
            WorkAssignment(employee_id=self.works.id, work_package_id=2, warehouse_code="W2", effective_from=date(2026, 1, 1), status="active"),
            EmployeeContract(employee_id=self.agency.id, contract_no="CA", contract_type="unbefristet", start_date=date(2026, 1, 1),
                             weekly_hours=40, hourly_rate=14.00, status="active", notice_period="§ 622 BGB"),
            EmployeeContract(employee_id=self.works.id, contract_no="CW", contract_type="unbefristet", start_date=date(2026, 1, 1),
                             weekly_hours=40, hourly_rate=14.70, status="active", notice_period="§ 622 BGB"),
        ])
        self.db.commit()

    def tearDown(self):
        mock.patch.stopall()
        self.db.close()
        self.engine.dispose()

    def test_floor_depends_on_the_assignment_that_day(self):
        may, april = date(2026, 5, 4), date(2026, 4, 20)
        self.assertTrue(is_aueg_on(self.db, self.agency.id, may))
        self.assertFalse(is_aueg_on(self.db, self.agency.id, april))  # assigned to AÜG only from May
        self.assertEqual(minimum_wage_floor(self.db, may, self.agency.id), 15.00)
        self.assertEqual(minimum_wage_floor(self.db, april, self.agency.id), 13.90)
        self.assertEqual(minimum_wage_floor(self.db, may, self.works.id), 13.90)  # Werkvertrag: MiLoG only
        self.assertEqual(minimum_wage_floor(self.db, may), 13.90)                 # no employee: general floor

    def test_payroll_top_up_uses_the_workers_own_floor(self):
        row = lambda e, d: SimpleNamespace(work_date=d, employee_id=e.id, hours=8.0, amount_hourly=8 * float(e.hourly_rate),  # noqa: E731
                                            amount_piece=0, amount_kpi=0)
        self.assertEqual(_minimum_wage_top_up(self.db, [row(self.agency, date(2026, 5, 4))]), 8.0)  # (15.00 − 14.00) × 8
        self.assertEqual(_minimum_wage_top_up(self.db, [row(self.works, date(2026, 5, 4))]), 0.0)

    def test_policy_change_flags_only_agency_workers_for_the_tariff(self):
        ch = W.upcoming_changes(self.db, date(2026, 10, 31))
        self.assertEqual(len(ch), 1)
        self.assertTrue(ch[0]["general_change"] and ch[0]["aueg_change"])
        self.assertEqual((ch[0]["new_floor"], ch[0]["aueg_new_floor"]), (14.60, 15.50))
        r = W.impact(self.db, date(2027, 1, 1))
        self.assertEqual([(x["emp_no"], x["new_rate"], x["basis"]) for x in r["hourly"]], [("A1", 15.50, "GVP/Tarif (AÜ)")])
        self.assertEqual(r["new_minijob_limit"], 633)  # Minijob limit follows MiLoG only

    def test_rule_scope_validation(self):
        with self.assertRaises(HTTPException):
            _check_wage_scope(MinimumWageRuleIn(scope="GVP_EG1", applies_to="all", hourly_rate=15, effective_from=date(2027, 1, 1)))
        with self.assertRaises(HTTPException):
            _check_wage_scope(MinimumWageRuleIn(scope="DE_GENERAL", applies_to="aueg", hourly_rate=15, effective_from=date(2027, 1, 1)))
        _check_wage_scope(MinimumWageRuleIn(scope="gvp_eg2", applies_to="aueg", hourly_rate=16, effective_from=date(2027, 1, 1)))


if __name__ == "__main__":
    unittest.main()
