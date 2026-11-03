"""实施总计划 0.2: the AÜG wage floor is registered (applies_to = aueg: 15,33 € 2026-09-01 … 2027-03-31, 15,87 €
2027-04-01 … 2027-09-30) and applies to a Rental 579 employee every day of the employment — by the employer of the day
(is_rental579_employee), not by the work package model of the day."""
import unittest
from datetime import date

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.domain import WorkAssignment, WorkPackage
from backend.models.employee import Employee
from backend.models.group import LegalEntity
from backend.models.hr_management import MinimumWageRule
from backend.models.personnel import EmployeeContract
from backend.seed.init_data import MINIMUM_WAGE_SEED
from backend.services.labor_law import is_aueg_on, is_rental579_employee, minimum_wage_floor


class AuegFloorEveryDayTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        for rule in MINIMUM_WAGE_SEED:   # the seed rows, as run_seed stores them
            self.db.add(MinimumWageRule(**{k: v for k, v in rule.items() if k not in ("source_url", "verified_on", "notes")}))
        self.rental = LegalEntity(code="RENTAL579", name="Rental 579 GmbH", roles='["aueg", "rental"]')
        self.yuanbo = LegalEntity(code="YUANBO", name="Yuan Bo GmbH", roles='["werkvertrag", "shared_services"]')
        self.db.add_all([self.rental, self.yuanbo])
        self.db.flush()
        self.db.add_all([
            WorkPackage(package_no="P-AUEG", customer_contract_id=1, customer_id=1, warehouse_code="W1", name="Amazon AÜ",
                        delivery_model="aueg", effective_from=date(2026, 1, 1), status="active"),
            WorkPackage(package_no="P-WV", customer_contract_id=2, customer_id=2, warehouse_code="W2", name="Yuan Bo 承揽",
                        delivery_model="werkvertrag", effective_from=date(2026, 1, 1), status="active"),
        ])
        self.agency = Employee(emp_no="R1", name="Rita Rental", status="active", source_type="own", hourly_rate=14.0,
                               entity_id=self.rental.id)
        self.own = Employee(emp_no="Y1", name="Yuri Yuanbo", status="active", source_type="own", hourly_rate=14.0,
                            entity_id=self.yuanbo.id)
        self.db.add_all([self.agency, self.own])
        self.db.flush()
        self.db.add_all([
            EmployeeContract(employee_id=self.agency.id, contract_no="C-R1", contract_type="unbefristet",
                             start_date=date(2026, 1, 1), hourly_rate=14.0, status="active", employer_entity_id=self.rental.id),
            EmployeeContract(employee_id=self.own.id, contract_no="C-Y1", contract_type="unbefristet",
                             start_date=date(2026, 1, 1), hourly_rate=14.0, status="active", employer_entity_id=self.yuanbo.id),
            # 2026-11-02: on the AÜG package; 2026-11-03: lent within the group to the Yuan Bo Werkvertrag package;
            # 2026-11-04: no placement at all
            WorkAssignment(employee_id=self.agency.id, work_package_id=1, warehouse_code="W1",
                           effective_from=date(2026, 11, 2), effective_until=date(2026, 11, 2), status="completed"),
            WorkAssignment(employee_id=self.agency.id, work_package_id=2, warehouse_code="W2",
                           effective_from=date(2026, 11, 3), effective_until=date(2026, 11, 3), status="completed"),
            WorkAssignment(employee_id=self.own.id, work_package_id=2, warehouse_code="W2",
                           effective_from=date(2026, 11, 1), status="active"),
        ])
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_seed_registers_both_aueg_periods(self):
        rows = sorted((r["effective_from"], r["effective_until"], r["hourly_rate"]) for r in MINIMUM_WAGE_SEED
                      if r.get("applies_to") == "aueg")
        self.assertEqual(rows, [(date(2026, 9, 1), date(2027, 3, 31), 15.33), (date(2027, 4, 1), date(2027, 9, 30), 15.87)])
        self.assertTrue(all(r["scope"] != "DE_GENERAL" for r in MINIMUM_WAGE_SEED if r.get("applies_to") == "aueg"))

    def test_rental579_employee_in_november_2026_gets_15_33(self):
        """Acceptance: Rental 579 employee, 2026-11 → 15,33 €."""
        self.assertTrue(is_rental579_employee(self.db, self.agency.id, date(2026, 11, 2)))
        self.assertEqual(minimum_wage_floor(self.db, date(2026, 11, 2), self.agency.id), 15.33)

    def test_lent_to_werkvertrag_and_no_assignment_days_keep_the_floor(self):
        """Acceptance: the same person on a day lent to the Yuan Bo Werkvertrag package and on a day without any
        AÜG placement also gets 15,33 €."""
        lent, idle = date(2026, 11, 3), date(2026, 11, 4)
        self.assertFalse(is_aueg_on(self.db, self.agency.id, lent))   # the package of the day is not AÜG …
        self.assertFalse(is_aueg_on(self.db, self.agency.id, idle))
        self.assertEqual(minimum_wage_floor(self.db, lent, self.agency.id), 15.33)   # … the floor is still the AÜG one
        self.assertEqual(minimum_wage_floor(self.db, idle, self.agency.id), 15.33)

    def test_second_period_and_after_it(self):
        self.assertEqual(minimum_wage_floor(self.db, date(2027, 4, 1), self.agency.id), 15.87)
        self.assertEqual(minimum_wage_floor(self.db, date(2027, 10, 1), self.agency.id), 14.60)   # no AÜG rule registered then

    def test_yuanbo_staff_and_everyone_else_keep_the_statutory_minimum(self):
        self.assertFalse(is_rental579_employee(self.db, self.own.id, date(2026, 11, 3)))
        self.assertEqual(minimum_wage_floor(self.db, date(2026, 11, 3), self.own.id), 13.90)
        self.assertEqual(minimum_wage_floor(self.db, date(2026, 11, 3)), 13.90)

    def test_employer_follows_the_contract_of_the_day(self):
        """A switch to Yuan Bo on 2026-12-01 (new contract) ends the AÜG floor from that day."""
        self.db.add(EmployeeContract(employee_id=self.agency.id, contract_no="C-R1-YB", contract_type="unbefristet",
                                     start_date=date(2026, 12, 1), hourly_rate=14.0, status="active",
                                     employer_entity_id=self.yuanbo.id))
        self.db.commit()
        self.assertEqual(minimum_wage_floor(self.db, date(2026, 11, 30), self.agency.id), 15.33)
        self.assertEqual(minimum_wage_floor(self.db, date(2026, 12, 1), self.agency.id), 13.90)

    def test_rule_rows_are_aueg_only(self):
        rows = self.db.scalars(select(MinimumWageRule).where(MinimumWageRule.applies_to == "aueg")).all()
        self.assertEqual(len(rows), 2)


if __name__ == "__main__":
    unittest.main()
