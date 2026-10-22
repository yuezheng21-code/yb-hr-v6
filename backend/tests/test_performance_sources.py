import unittest
from datetime import date

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import backend.models  # Register every model and foreign-key target with Base.
from backend.database import Base
from backend.models.employee import Employee
from backend.models.operation import OperationLog, OperationType
from backend.services.performance import compute_performance


class PerformanceSourceTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.employee = Employee(emp_no="E-001", name="Test Worker", primary_warehouse="TEST")
        self.operation = OperationType(code="PICK", name="Picking", standard_uph=10, unit="件")
        self.db.add_all([self.employee, self.operation])
        self.db.flush()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def add_log(self, *, source, qty, notes=None, op_no):
        self.db.add(OperationLog(
            op_no=op_no,
            employee_id=self.employee.id,
            emp_no=self.employee.emp_no,
            emp_name=self.employee.name,
            op_type_id=self.operation.id,
            op_code=self.operation.code,
            work_date=date(2026, 10, 21),
            warehouse_code="TEST",
            qty=qty,
            hours=1,
            source=source,
            status="pending",
            notes=notes,
        ))
        self.db.flush()

    def calculate(self):
        return compute_performance(
            self.db,
            date(2026, 10, 21),
            date(2026, 10, 21),
            employee_id=self.employee.id,
            tripartite_verified_only=False,
        )[0]

    def test_personal_report_wins_and_terminal_record_remains_excluded_from_totals(self):
        self.add_log(source="worker_report", qty=8, op_no="OP-1")
        self.add_log(source="terminal_scan", qty=8, op_no="OP-2")

        result = self.calculate()

        self.assertEqual(result["qty"], 8)
        self.assertEqual(result["records"], 1)

    def test_terminal_scan_is_fallback_when_no_personal_report_exists(self):
        self.add_log(source="terminal_scan", qty=6, op_no="OP-1")

        result = self.calculate()

        self.assertEqual(result["qty"], 6)
        self.assertEqual(result["records"], 1)

    def test_legacy_personal_report_is_still_authoritative(self):
        self.add_log(source="scan", qty=7, notes="工人自助报工", op_no="OP-1")
        self.add_log(source="terminal_scan", qty=7, op_no="OP-2")

        result = self.calculate()

        self.assertEqual(result["qty"], 7)
        self.assertEqual(result["records"], 1)


if __name__ == "__main__":
    unittest.main()
