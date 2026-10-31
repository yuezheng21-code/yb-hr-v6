"""现金账: never negative, append-only with storno, daily count closes the day, advances back via payslip."""
import json
import unittest
from datetime import date, timedelta
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.cash import CashEntry
from backend.models.employee import Employee
from backend.models.finance import FinanceDocument, Payslip
from backend.models.user import User
from backend.routers import cash as R
from backend.routers import finance as F
from backend.services import cash as C

TODAY = date(2026, 10, 20)


class CashBookTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.fin = User(username="fin1", password_hash="x", display_name="Fin", role="fin")
        self.keeper = User(username="wm1", password_hash="x", display_name="Keeper", role="warehouse_manager")
        self.other = User(username="wm2", password_hash="x", display_name="Other", role="warehouse_manager")
        self.emp = Employee(emp_no="E1", name="Ali")
        self.db.add_all([self.fin, self.keeper, self.other, self.emp])
        self.db.commit()
        self.today = mock.patch("backend.services.cash.business_date", return_value=TODAY)
        self.today2 = mock.patch("backend.routers.cash.business_date", return_value=TODAY)
        self.today.start(); self.today2.start()
        self.box = R.create_box(R.BoxIn(code="w1", name="W1 备用金", custodian_username="wm1", datev_account="1000",
                                        opening_balance=100, opening_date=TODAY - timedelta(days=10)), self.fin, self.db)

    def tearDown(self):
        mock.patch.stopall()
        self.db.close()
        self.engine.dispose()

    def entry(self, user=None, **kw):
        body = {"direction": "out", "amount": 10, "category": "expense", "description": "胶带", "no_receipt_reason": "小票丢失", **kw}
        return R.create_entry(self.box["id"], R.EntryIn(**body), user or self.keeper, self.db)

    def test_balance_never_negative_and_custodian_scope(self):
        self.entry(amount=60)
        with self.assertRaises(HTTPException) as cm:
            self.entry(amount=50)
        self.assertIn("现金不够", cm.exception.detail)
        # backdating an expense that would have made an earlier day negative is refused too
        self.entry(direction="in", category="bank_withdrawal", amount=500, description="取现", no_receipt_reason=None)
        with self.assertRaises(HTTPException):
            self.entry(amount=101, entry_date=TODAY - timedelta(days=5))  # only 100 in the box that day
        self.assertEqual(R.list_boxes(self.other, self.db), [])
        with self.assertRaises(HTTPException):
            self.entry(user=self.other)
        self.assertEqual(R.list_boxes(self.keeper, self.db)[0]["balance"], 540.0)

    def test_receipt_rules_and_storno(self):
        with self.assertRaises(HTTPException):
            self.entry(no_receipt_reason=None)
        with self.assertRaises(HTTPException):
            self.entry(category="advance", no_receipt_reason=None)  # advance needs an employee
        e = self.entry(category="advance", employee_id=self.emp.id, amount=40, no_receipt_reason=None, description="预支")
        rev = R.storno_entry(e["id"], R.StornoIn(reason="记错人"), self.keeper, self.db)
        self.assertEqual((rev["direction"], rev["amount"], rev["storno_of_id"]), ("in", 40.0, e["id"]))
        self.assertEqual(self.db.get(CashEntry, e["id"]).cancelled_by_id, rev["id"])
        with self.assertRaises(HTTPException):
            R.storno_entry(e["id"], R.StornoIn(reason="again"), self.keeper, self.db)
        with self.assertRaises(HTTPException):
            R.storno_entry(rev["id"], R.StornoIn(reason="again"), self.keeper, self.db)
        book = R.list_entries(self.box["id"], None, None, self.keeper, self.db)
        self.assertEqual(book["closing"], 100.0)
        self.assertEqual([x["entry_no"] for x in book["entries"]], ["KB-W1-00002", "KB-W1-00001"])

    def test_count_books_difference_and_closes_the_day(self):
        self.entry(amount=20.5)
        with self.assertRaises(HTTPException):  # difference without a reason
            R.create_count(self.box["id"], R.CountIn(denominations={"50": 1, "20": 1, "5": 1, "2": 1, "1": 1}), self.keeper, self.db)
        r = R.create_count(self.box["id"], R.CountIn(denominations={"50": 1, "20": 1, "5": 1, "2": 1, "0,5": 1},
                                                              note="少两欧"), self.keeper, self.db)
        self.assertEqual((r["book_balance"], r["counted"], r["difference"]), (79.5, 77.5, -2.0))
        with self.assertRaises(HTTPException):
            self.entry()  # today is closed
        self.assertEqual(R.list_boxes(self.fin, self.db)[0]["balance"], 77.5)

    def test_count_with_reason(self):
        r = R.create_count(self.box["id"], R.CountIn(counted=99, note="找零少了"), self.keeper, self.db)
        self.assertEqual(r["difference"], -1.0)
        diff = self.db.scalar(select(CashEntry).where(CashEntry.category == "difference"))
        self.assertEqual((diff.direction, diff.amount), ("out", 1.0))

    def test_advance_recovered_on_payslip(self):
        self.entry(category="advance", employee_id=self.emp.id, amount=80, no_receipt_reason=None, description="预支")
        self.entry(direction="in", category="advance_return", employee_id=self.emp.id, amount=20, no_receipt_reason=None, description="还")
        self.db.add(Payslip(slip_no="LA-1", period="2026-10", employee_id=self.emp.id, emp_no="E1", emp_name="Ali",
                            earnings='[{"label": "Lohn", "amount": 800}]', gross=800, net=800, payout=800, other_deductions="[]", status="draft"))
        self.db.commit()
        with self.assertRaises(HTTPException):
            R.deduct_advance(self.emp.id, R.DeductIn(period="2026-10", amount=70), self.fin, self.db)
        r = R.deduct_advance(self.emp.id, R.DeductIn(period="2026-10", amount=60), self.fin, self.db)
        self.assertEqual((r["payout"], r["open"]), (740.0, 0.0))
        self.assertEqual(R.advances(True, self.fin, self.db), [])
        slip = self.db.scalar(select(Payslip))
        self.assertTrue(json.loads(slip.other_deductions)[0]["advance"])

    def test_voucher_paid_in_cash_and_storno_reopens(self):
        doc = FinanceDocument(document_no="EX-2026-00001", doc_type="expense_voucher", direction="payable", party_name="Baumarkt",
                              document_date=TODAY, payment_method="cash", gross=30, net=25.21, vat=4.79, status="recorded", lines="[]")
        self.db.add(doc)
        self.db.commit()
        with self.assertRaises(HTTPException):  # a box exists: cash must name it
            F.mark_finance_document_paid(doc.id, TODAY, None, self.fin, self.db)
        F.mark_finance_document_paid(doc.id, TODAY, self.box["id"], self.fin, self.db)
        self.assertEqual(doc.status, "paid")
        e = self.db.scalar(select(CashEntry).where(CashEntry.finance_document_id == doc.id))
        self.assertEqual((e.category, e.amount), ("document_payment", 30.0))
        rows, missing, n = C.datev_cash_bookings(self.db, TODAY, TODAY, {}, 70000)
        self.assertEqual((rows[0]["konto"], rows[0]["gegenkonto"], rows[0]["amount"]), (str(70000 + doc.id), "1000", 30.0))
        R.storno_entry(e.id, R.StornoIn(reason="其实是转账付的"), self.fin, self.db)
        self.assertEqual((doc.status, doc.paid_at), ("recorded", None))

    def test_datev_needs_category_accounts(self):
        self.entry()
        rows, missing, n = C.datev_cash_bookings(self.db, TODAY, TODAY, {}, 70000)
        self.assertEqual((rows, n), ([], 1))
        self.assertIn("expense", missing[0])
        rows, missing, _ = C.datev_cash_bookings(self.db, TODAY, TODAY, {"expense": "4980"}, 70000)
        self.assertEqual((rows[0]["konto"], rows[0]["gegenkonto"], rows[0]["amount"], missing), ("1000", "4980", -10.0, []))
        with self.assertRaises(ValueError):
            C.validate_cash_accounts({"document_payment": "1000"})

    def test_csv_and_closing_box(self):
        self.entry()
        csv = R.kassenbuch_csv(self.box["id"], TODAY - timedelta(days=30), TODAY, self.keeper, self.db).body.decode("utf-8-sig")
        self.assertIn("Anfangsbestand", csv)
        self.assertIn("90,00", csv)
        with self.assertRaises(HTTPException):
            R.update_box(self.box["id"], R.BoxUpdate(status="closed"), self.fin, self.db)


if __name__ == "__main__":
    unittest.main()
