"""Own review of the 0.6 / 1.8 rule 「待归属的行可以提交、可以发工资，开票等归属」 (A§2.7 (6)).

A shift recorded at a site that was not the person's (待归属, HR has not decided) or that HR rejected produces a timesheet
without a work package. At a site where the customer has no package, such a row fell through to the old warehouse hourly
rate and was billed (main 92c406c: 8 h at € 25). It must stay out of the draft until HR assigned it, and be named in a
warning; pay is not affected."""
from datetime import date

from backend.models.clock import ClockEvent
from backend.models.timesheet import Timesheet
from backend.routers import finance as F
from backend.services.verification_cases import timesheet_verification_kinds
from backend.tests.test_p0_14_money_small import END, START, Base014

DAY = date(2026, 9, 3)


class UnassignedShiftBillingTests(Base014):
    def shift(self, resolution=None, unassigned=True):
        for kind, t in (("in", "06:00:00"), ("out", "14:30:00")):
            self.db.add(ClockEvent(employee_id=self.emp.id, emp_name=self.emp.name, work_date=DAY, clock_type=kind,
                                   clock_time=t, warehouse_code="W2", clock_method="kiosk", unassigned_site=unassigned,
                                   site_resolution=resolution))
        ts = Timesheet(ts_no="TS-U1", employee_id=self.emp.id, emp_no="E1", emp_name="Ann Muster", work_date=DAY,
                       warehouse_code="W2", hours=8, settlement_type="hourly", approval_status="booked", source_type="own")
        self.db.add(ts)
        self.db.flush()
        self.confirm("timesheet", ts, timesheet_verification_kinds(ts))
        self.db.commit()
        return ts

    def build(self):
        return F.build_invoice_lines(self.db, ["W2"], START, END, {"hours": True, "containers": False, "operations": False},
                                     customer_id=self.customer.id)

    def hours_billed(self, lines):
        return sum(float(l["qty"]) for l in lines if l.get("source") == "hours" or "Std" in str(l.get("unit", "")))

    def test_an_open_unassigned_shift_is_not_billed_and_is_named(self):
        self.shift()
        lines, warnings = self.build()
        self.assertEqual(self.hours_billed(lines), 0)
        self.assertTrue(any("待归属" in w for w in warnings), warnings)

    def test_a_rejected_unassigned_shift_is_not_billed(self):
        self.shift(resolution="rejected")
        lines, warnings = self.build()
        self.assertEqual(self.hours_billed(lines), 0)

    def test_control_a_normal_shift_at_the_same_site_is_billed_as_before(self):
        self.shift(unassigned=False)
        lines, _ = self.build()
        self.assertEqual(self.hours_billed(lines), 8)
