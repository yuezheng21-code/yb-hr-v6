"""Timesheet drafts from clock bookings and commission amounts from issued invoices."""
import unittest
from datetime import date

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.clock import ClockEvent
from backend.models.commission import CommissionMonthly, CommissionRecord
from backend.models.employee import Employee
from backend.models.finance import Customer, Invoice
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.routers import commissions
from backend.services.clock_drafts import _pairs, draft_from_clock, statutory_break


class DbCase(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.admin = User(username="adm", password_hash="x", display_name="Admin", role="admin")
        self.emp = Employee(emp_no="E1", name="Worker", status="active", primary_warehouse="WH1",
                            hourly_rate=15.0, settlement_type="hourly")
        self.db.add_all([self.admin, self.emp])
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def punch(self, day, kind, at, wh="WH1"):
        self.db.add(ClockEvent(employee_id=self.emp.id, emp_name="Worker", work_date=day, clock_type=kind,
                               clock_time=at, warehouse_code=wh))
        self.db.commit()


class ClockDraftTests(DbCase):
    def test_break_rules_and_pairing(self):
        self.assertEqual(statutory_break(8 * 60, 0), 30)
        self.assertEqual(statutory_break(10 * 60, 0), 45)
        self.assertEqual(statutory_break(6 * 60, 0), 0)
        self.assertEqual(statutory_break(8 * 60, 40), 40)
        ev = lambda t, k: type("E", (), {"clock_type": k, "clock_time": t})  # noqa: E731
        self.assertEqual(_pairs([ev("22:00:00", "in"), ev("06:00:00", "out")]), [(1320, 1800)])
        self.assertIsNone(_pairs([ev("08:00:00", "in")]))  # still open
        self.assertIsNone(_pairs([ev("08:00:00", "in"), ev("09:00:00", "in")]))

    def test_drafts_with_recorded_and_statutory_breaks(self):
        d1, d2, d3 = date(2026, 10, 5), date(2026, 10, 6), date(2026, 10, 7)
        for t, k in (("07:58:10", "in"), ("12:00:00", "out"), ("12:30:00", "in"), ("16:31:00", "out")):
            self.punch(d1, k, t)
        self.punch(d2, "in", "08:00:00")
        self.punch(d2, "out", "16:30:00")      # no break booked, none declared → 1.7: booked as clocked (0), ArbZG finding
        self.punch(d3, "in", "08:00:00")       # still open → manual review
        result = draft_from_clock(self.db, d1, d3)
        self.assertEqual((result["created"], result["incomplete_days"]), (2, 1))
        rows = {t.work_date: t for t in self.db.query(Timesheet).all()}
        self.assertEqual((rows[d1].start_time, rows[d1].end_time, rows[d1].break_minutes, rows[d1].hours),
                         ("07:58", "16:31", 30, 8.05))
        self.assertEqual((rows[d2].break_minutes, rows[d2].hours, rows[d2].approval_status, rows[d2].origin),
                         (0, 8.5, "draft", "clock"))   # 1.7: before, the draft topped the break up to 30 min (8.0 h)
        self.assertIn("未申报休息", rows[d2].notes)
        self.assertTrue(rows[d2].arbzg_flags)
        self.assertGreater(rows[d2].amount_total, 0)
        # Running again does not duplicate days that already have a timesheet.
        self.assertEqual(draft_from_clock(self.db, d1, d3)["created"], 0)


class CommissionInvoiceTests(DbCase):
    def _invoice(self, no, customer, net, day, status="issued", kind="invoice", doc="service_invoice"):
        self.db.add(Invoice(invoice_no=no, customer_id=customer.id, customer_name=customer.name, kind=kind,
                            document_type=doc, period_from=day, period_to=day, issue_date=day, net=net,
                            vat=round(net * 0.19, 2), gross=round(net * 1.19, 2), status=status))

    def test_amount_from_issued_invoices_including_cancellations(self):
        kunde = Customer(name="Kunde GmbH")
        other = Customer(name="Andere AG")
        self.db.add_all([kunde, other])
        self.db.flush()
        self._invoice("RE-1", kunde, 10000, date(2026, 9, 3))
        self._invoice("RE-2", kunde, 2000, date(2026, 9, 10), status="cancelled")
        self._invoice("RE-3", kunde, -2000, date(2026, 9, 11), kind="storno")
        self._invoice("PF-1", kunde, 5000, date(2026, 9, 12), doc="proforma")
        self._invoice("RE-4", other, 9999, date(2026, 9, 12))
        self._invoice("RE-5", kunde, 7000, date(2026, 10, 1))
        rec = CommissionRecord(commission_no="COM-1", referrer_name="R", referrer_type="individual",
                               client_name="kunde gmbh", tier="bronze", commission_rate=3.0, validity_months=12,
                               first_payout_delay=0)
        idle = CommissionRecord(commission_no="COM-2", referrer_name="R2", referrer_type="individual",
                                client_name="Noch Kein Kunde", tier="bronze", commission_rate=3.0, validity_months=12)
        self.db.add_all([rec, idle])
        self.db.commit()
        preview = {r["commission_id"]: r for r in commissions.preview_invoice_amounts("2026-09", user=self.admin, db=self.db)}
        self.assertEqual(preview[rec.id]["invoice_amount"], 10000.0)   # name match, storno nets out
        self.assertEqual(sorted(preview[rec.id]["invoices"]), ["RE-1", "RE-2", "RE-3"])
        out = commissions.calculate_period("2026-09", {}, user=self.admin, db=self.db)
        by_no = {r["commission_no"]: r for r in out["results"]}
        self.assertEqual((by_no["COM-1"]["commission_amount"], by_no["COM-1"]["amount_source"]), (300.0, "invoices"))
        self.assertEqual(by_no["COM-2"]["status"], "no_invoices")
        self.assertEqual((idle.status, idle.validity_start), ("pending", None))
        monthly = self.db.query(CommissionMonthly).one()
        self.assertIn("RE-1", monthly.notes)
        # A manual amount still overrides the invoices.
        out = commissions.calculate_period("2026-10", {str(rec.id): 500}, user=self.admin, db=self.db)
        self.assertEqual(out["results"][0]["amount_source"], "manual")
        with self.assertRaises(HTTPException):
            commissions.calculate_period("2026-11", {str(rec.id): -5}, user=self.admin, db=self.db)


if __name__ == "__main__":
    unittest.main()
