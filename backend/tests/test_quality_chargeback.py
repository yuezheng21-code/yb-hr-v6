"""Hazard 6.2 #16 (docs/WMS作业中枢与仓库方系统对接方案.md; docs/逆向处理与售后维修专项方案.md 5.5): QualityEvent.deduction is
a CUSTOMER penalty / chargeback the company bears — 客户扣款（公司承担）— never a deduction from wages (§ 394 BGB,
§§ 307 / 309 BGB, BAG GS 1/89). Checked: the payslip and the monthly settlement of an employee with a chargeback are
unchanged to the cent; the performance board shows the amount per customer / site / day / subcontractor but never on a
person's row (also not on the worker's own summary); the SLA report keeps it as customer chargebacks; and no payroll
module reads QualityEvent at all."""
import inspect
import json
import unittest
from datetime import date
from unittest import mock

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.employee import Employee
from backend.models.finance import Payslip
from backend.models.operation import OperationLog, OperationType, QualityEvent
from backend.models.settlement import EmployeeSettlement
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.models.verification import VerificationCase
from backend.models.warehouse import Warehouse
from backend.routers import finance as F
from backend.routers import settlements
from backend.services import payroll_cycle as P
from backend.services.performance import compute_performance
from backend.services.settlement_calc import calc_settlement, compute_hours

PERIOD = "2026-10"


class QualityChargebackTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        db = self.db = sessionmaker(bind=self.engine)()
        self.fin = User(username="fin", password_hash="x", display_name="Fin", role="fin")
        self.emp = Employee(emp_no="Q1", name="Quinn", hourly_rate=15, status="active", source_type="own", primary_warehouse="W1")
        self.op = OperationType(code="PICK", name="拣货", unit="件", standard_uph=100, piece_rate=0.1, is_active=True)
        db.add_all([self.fin, self.emp, self.op, Warehouse(code="W1", name="Essen")])
        db.commit()
        # the pay gate (0.1: worker + employer, our quantity confirmation of piece rows; never the client) is covered in
        # test_pay_gate; here every booked own row counts (as in test_payroll_cycle)
        mock.patch.object(P, "_base_filter", lambda: (Timesheet.approval_status == "booked", Timesheet.source_type == "own")).start()
        mock.patch.object(F, "_unverified_payroll_count", lambda *a: 0).start()
        self.addCleanup(mock.patch.stopall)
        for n, day in enumerate((date(2026, 10, 5), date(2026, 10, 6)), 1):
            hours = compute_hours("08:00", "16:00")
            ts = Timesheet(ts_no=f"T{n}", employee_id=self.emp.id, emp_no="Q1", emp_name="Quinn", work_date=day, warehouse_code="W1",
                           start_time="08:00", end_time="16:00", hours=hours, base_rate=15.0, settlement_type="hourly",
                           approval_status="booked", source_type="own", **calc_settlement("hourly", hours, 15.0))
            db.add(ts)
            db.flush()
            db.add(VerificationCase(case_no=f"C{ts.id}", reference_type="timesheet", reference_id=ts.id, kind="time", revision_no=1,
                                    employee_id=self.emp.id, work_date=day, warehouse_code="W1", source_snapshot={}, status="closed",
                                    worker_status="confirmed", client_status="confirmed", employer_status="confirmed"))
            db.add(OperationLog(op_no=f"OP-{n}", employee_id=self.emp.id, emp_no="Q1", op_type_id=self.op.id, op_code="PICK",
                                work_date=day, warehouse_code="W1", client="Kunde A", qty=500, hours=8, status="confirmed"))
        db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def chargeback(self, amount=75.0):
        self.db.add(QualityEvent(employee_id=self.emp.id, emp_name="Quinn", event_date=date(2026, 10, 6), warehouse_code="W1",
                                 client="Kunde A", event_type="mispick", severity="major", qty=3, deduction=amount))
        self.db.commit()

    def pay(self) -> tuple:
        F.generate_payslips(PERIOD, self.fin, self.db)
        settlements.generate_employee_settlements(period=PERIOD, overwrite=True, user=self.fin, db=self.db)
        self.db.expire_all()
        slip = self.db.scalar(select(Payslip).where(Payslip.employee_id == self.emp.id, Payslip.period == PERIOD))
        settle = self.db.scalar(select(EmployeeSettlement).where(EmployeeSettlement.employee_id == self.emp.id))
        return (slip.gross, slip.net, slip.other_deductions, settle.gross_pay, settle.deduction, settle.total_cost)

    def test_a_customer_chargeback_never_reduces_pay(self):
        before = self.pay()
        self.assertEqual(before[0], 240.0)
        self.chargeback(75.0)
        after = self.pay()
        self.assertEqual(after, before)
        self.assertNotIn("75", json.dumps(json.loads(after[2] or "[]")))

    def test_performance_never_puts_the_chargeback_on_a_person(self):
        self.chargeback(75.0)
        perf = lambda group: compute_performance(self.db, date(2026, 10, 1), date(2026, 10, 31), group_by=group,  # noqa: E731
                                                 tripartite_verified_only=False)
        person = perf("employee")[0]
        self.assertIsNone(person["customer_chargebacks"])
        self.assertNotIn("deductions", person)
        self.assertEqual(person["quality_events"], 1)            # the quality record stays (training, closer sampling)
        for group in ("client", "warehouse", "date", "supplier"):
            rows = perf(group)
            self.assertEqual(sum(r["customer_chargebacks"] or 0 for r in rows), 75.0, group)

    def test_sla_report_keeps_it_as_customer_chargebacks(self):
        from backend.services import sla_report
        src = inspect.getsource(sla_report)
        self.assertIn('"customer_chargebacks": chargebacks', src)
        self.assertIn("客户扣款（公司承担）", src)
        self.assertNotIn("扣款合计", src)

    def test_no_payroll_module_reads_quality_events(self):
        from backend.services import finance_exports, payroll_cycle, settlement_calc
        for module in (F, settlements, payroll_cycle, settlement_calc, finance_exports):
            self.assertNotIn("QualityEvent", inspect.getsource(module), module.__name__)


if __name__ == "__main__":
    unittest.main()
