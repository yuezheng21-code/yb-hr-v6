"""换雇主与已发工资：a payroll month whose payslip for the employee is issued, or that is closed, never changes afterwards —
not by a backdated contract with another employer, not on a LODAS re-export. Plus the controls around an employer change:
the salary approval, a first contract of an employee who already works for the recorded company, advances recovered on the
payslip of the company that paid them, and the pay-model page (same rule as its API)."""
import json
import unittest
from datetime import date, timedelta

from fastapi import HTTPException
from sqlalchemy import func, select

from backend.models.cash import CashBox, CashEntry
from backend.models.employee import Employee
from backend.models.finance import Payslip
from backend.models.personnel import EmployeeContract
from backend.routers import cash as CR
from backend.routers import finance as F
from backend.routers import personnel as PR
from backend.tests.test_employer_contracts import PERIOD, SWITCH, EmployerFixture


class PaidMonthsNeverChange(EmployerFixture):
    def month(self):
        """Yuan Bo contract from 01.01.2026 at 14 €; four November days of 8 h at 15 € (480 €)."""
        self.on(date(2026, 1, 1))
        self.first = self.contract(self.worker, date(2026, 1, 1), 14.0)
        for d in (2, 3, 16, 17):
            self.ts(self.worker, date(2026, 11, d), rate=15.0)

    def contracts(self):
        return self.db.scalar(select(func.count(EmployeeContract.id)).where(EmployeeContract.employee_id == self.worker.id))

    def gross(self):
        return round(sum(s.gross for s in self.slips().values()), 2)

    def moves(self, entity_id):
        """The LODAS movement records of a company (the header carries the time of the export)."""
        return [line for line in self.lodas(entity_id).splitlines() if line.startswith("10;") and line[3:4].isdigit()]

    def backdate_rental_around_the_guard(self):
        """An employer change from 16.11. that reached the database without create_contract (an import, a manual edit)."""
        old = self.db.get(EmployeeContract, self.first["id"])
        old.end_date = SWITCH - timedelta(days=1)
        self.db.add(EmployeeContract(employee_id=self.worker.id, contract_no="AV-R579", contract_type="unbefristet",
                                     start_date=SWITCH, hourly_rate=14.0, status="active", employer_entity_id=self.r579.id))
        self.db.commit()

    def test_employer_change_into_an_issued_month_is_refused(self):
        self.month()
        self.on(date(2026, 11, 30))
        F.generate_payslips(PERIOD, self.hr, self.db)
        (slip,) = self.slips().values()
        F.issue_payslips([slip.id], self.hr, self.db)
        with self.assertRaises(HTTPException) as refused:
            self.contract(self.worker, SWITCH, 14.0, self.r579.id)   # backdated to 16.11.
        self.assertEqual((refused.exception.status_code, refused.exception.detail), (409, PR.EMPLOYER_CHANGE_IN_PAID_MONTH))
        self.assertEqual(self.contracts(), 1)
        first = self.db.get(EmployeeContract, self.first["id"])
        self.assertEqual((first.status, first.end_date), ("active", None))
        # an amendment never changes the employer at all
        with self.assertRaises(HTTPException) as amend:
            PR.amend_contract(self.first["id"], PR.AmendIn(effective_date=SWITCH, change_summary="换公司",
                                                           employer_entity_id=self.r579.id), self.admin, self.db)
        self.assertEqual(amend.exception.status_code, 422)
        # from the next month without a payslip it is an ordinary employer change; November stays as issued
        out = self.contract(self.worker, date(2026, 12, 1), 14.0, self.r579.id)
        self.assertEqual(out["employer_entity_id"], self.r579.id)
        F.generate_payslips(PERIOD, self.hr, self.db)
        self.assertEqual((list(self.slips()), self.gross()), ([self.yb.id], 480.0))

    def test_employer_change_into_a_closed_month_is_refused_and_its_lodas_stays(self):
        self.month()
        self.on(date(2026, 12, 1))
        F.generate_payslips(PERIOD, self.hr, self.db)
        F.close_payroll(PERIOD, self.hr, self.db)
        before = self.moves(self.yb.id)
        with self.assertRaises(HTTPException) as refused:
            self.contract(self.worker, SWITCH, 14.0, self.r579.id)
        self.assertEqual((refused.exception.status_code, refused.exception.detail), (409, PR.EMPLOYER_CHANGE_IN_PAID_MONTH))
        self.assertEqual(self.moves(self.yb.id), before)
        self.assertEqual(self.moves(self.r579.id), [])

    def test_a_timesheet_on_an_issued_payslip_is_never_paid_on_a_second_one(self):
        self.month()
        self.on(date(2026, 11, 30))
        F.generate_payslips(PERIOD, self.hr, self.db)
        (slip,) = self.slips().values()
        F.issue_payslips([slip.id], self.hr, self.db)
        self.backdate_rental_around_the_guard()
        late = self.ts(self.worker, date(2026, 11, 18), rate=15.0)   # worked for Rental 579, not paid yet
        out = F.generate_payslips(PERIOD, self.hr, self.db)
        slips = self.slips()
        self.assertEqual(json.loads(slips[self.r579.id].timesheet_ids), [late.id])   # only the row nobody paid yet
        self.assertEqual(len(json.loads(slips[self.yb.id].timesheet_ids)), 4)
        self.assertEqual(self.gross(), 600.0)                                         # 480 issued + 120, not 480 + 360
        self.assertTrue(any("已经在签发的工资条上" in n and "Rental 579" in n for n in out["notes"]))
        closed = F.close_payroll(PERIOD, self.hr, self.db)
        self.assertEqual(closed["timesheets"], 5)   # every row once

    def test_lodas_of_a_closed_month_follows_the_payslips_that_paid_the_rows(self):
        self.month()
        self.on(date(2026, 12, 1))
        F.generate_payslips(PERIOD, self.hr, self.db)
        F.close_payroll(PERIOD, self.hr, self.db)
        before = self.moves(self.yb.id)
        self.assertEqual(before, ["10;01/11/2026;777;100;1;32,00;W1;"])
        self.backdate_rental_around_the_guard()
        self.assertEqual(self.moves(self.yb.id), before)            # 32 h, as on the closed Yuan Bo payslip
        self.assertEqual(self.moves(self.r579.id), [])

    def test_lodas_keeps_the_rows_of_an_issued_payslip_with_its_company(self):
        self.month()
        self.on(date(2026, 11, 30))
        F.generate_payslips(PERIOD, self.hr, self.db)
        F.issue_payslips([s.id for s in self.slips().values()], self.hr, self.db)
        self.backdate_rental_around_the_guard()
        self.assertEqual(self.moves(self.yb.id), ["10;01/11/2026;777;100;1;32,00;W1;"])
        self.assertEqual(self.moves(self.r579.id), [])


class EmployerChangeControls(EmployerFixture):
    def test_another_employer_needs_the_salary_approval_for_a_new_rate(self):
        self.on(date(2026, 1, 1))
        self.contract(self.worker, date(2026, 1, 1), 14.0)
        self.on(date(2026, 11, 1))
        with self.assertRaises(HTTPException) as same:
            self.contract(self.worker, date(2026, 11, 2), 30.0)
        with self.assertRaises(HTTPException) as other:
            self.contract(self.worker, date(2026, 11, 2), 30.0, self.r579.id)
        self.assertEqual(other.exception.status_code, 409)
        self.assertEqual(other.exception.detail, same.exception.detail)
        out = self.contract(self.worker, date(2026, 11, 2), 14.0, self.r579.id)   # the same rate: accepted
        self.assertEqual(out["employer_entity_id"], self.r579.id)
        with self.assertRaises(HTTPException) as back:   # and no round trip back at another rate
            self.contract(self.worker, date(2026, 11, 3), 40.0, self.yb.id)
        self.assertEqual(back.exception.status_code, 409)
        self.db.refresh(self.worker)
        self.assertEqual(self.worker.hourly_rate, 14.0)

    def test_first_contract_with_another_company_needs_the_existing_contract_first(self):
        lea = Employee(emp_no="L1", name="Lea", status="active", source_type="own", hourly_rate=15.0, datev_pnr="888",
                       entity_id=self.yb.id, join_date=date(2025, 1, 1))
        self.db.add(lea)
        self.db.commit()
        for d in (3, 4, 17, 18):
            self.ts(lea, date(2026, 11, d), rate=15.0)
        self.on(date(2026, 11, 1))
        with self.assertRaises(HTTPException) as refused:
            self.contract(lea, SWITCH, 15.0, self.r579.id)
        self.assertEqual(refused.exception.status_code, 409)
        self.assertIn("补录", refused.exception.detail)
        self.assertIn("Yuan Bo", refused.exception.detail)
        self.assertEqual(self.db.scalars(select(EmployeeContract).where(EmployeeContract.employee_id == lea.id)).all(), [])
        # recorded first, it is an ordinary employer change: the days before stay with Yuan Bo
        self.contract(lea, date(2025, 1, 1), 15.0, self.yb.id)
        out = self.contract(lea, SWITCH, 15.0, self.r579.id)
        self.assertTrue(any("新的劳动关系" in w for w in out["warnings"]))
        self.on(date(2026, 11, 30))
        PR.apply_due_employers(self.db)
        F.generate_payslips(PERIOD, self.hr, self.db)
        self.assertEqual({k: v.work_days for k, v in self.slips(lea).items()}, {self.yb.id: 2, self.r579.id: 2})
        self.assertIn(";888;", self.lodas(self.yb.id))

    def test_a_recorded_company_without_any_day_is_no_employment_relationship(self):
        new = Employee(emp_no="N2", name="Nina", status="active", source_type="own", hourly_rate=15.0, entity_id=self.yb.id)
        self.db.add(new)
        self.db.commit()
        out = self.contract(new, SWITCH, 15.0, self.r579.id)
        self.assertEqual(out["employer_entity_id"], self.r579.id)
        self.assertFalse(any("新的劳动关系" in w for w in out["warnings"]))


class AdvanceOnThePayslipOfItsCompany(EmployerFixture):
    """Yuan Bo until 15.11., Rental 579 from 16.11.: two payslips in November."""

    def setUp(self):
        super().setUp()
        self.switch_employer()
        for d in (2, 3, 16, 17):
            self.ts(self.worker, date(2026, 11, d), rate=15.0)
        F.generate_payslips(PERIOD, self.hr, self.db)
        self.boxes = {k: CashBox(code=k, name=f"Kasse {k}", entity_id=e, opening_date=date(2026, 1, 1))
                      for k, e in (("YB", self.yb.id), ("R", self.r579.id), ("OLD", None))}
        self.db.add_all(self.boxes.values())
        self.db.commit()
        self.k = 0

    def advance(self, box, day, amount=50.0):
        self.k += 1
        self.db.add(CashEntry(box_id=self.boxes[box].id, seq=self.k, entry_no=f"K-{self.k}", entry_date=day, direction="out",
                              amount=amount, category="advance", description="Vorschuss", employee_id=self.worker.id))
        self.db.commit()

    def deduct(self, amount=50.0, **kw):
        return CR.deduct_advance(self.worker.id, CR.DeductIn(period=PERIOD, amount=amount, **kw), self.hr, self.db)

    def recovered(self):
        return {k: sum(o["amount"] for o in json.loads(s.other_deductions or "[]") if o.get("advance"))
                for k, s in self.slips().items()}

    def test_advance_from_a_company_cash_box_is_recovered_on_that_companys_payslip(self):
        self.advance("R", date(2026, 11, 20))
        out = self.deduct()
        self.assertEqual(out["slip_no"], self.slips()[self.r579.id].slip_no)
        self.assertEqual(self.recovered(), {self.yb.id: 0, self.r579.id: 50.0})

    def test_box_without_company_follows_the_employer_on_the_advance_date(self):
        self.advance("OLD", date(2026, 11, 20))   # Rental 579's employee that day
        self.deduct()
        self.assertEqual(self.recovered(), {self.yb.id: 0, self.r579.id: 50.0})

    def test_issued_payslip_of_the_advancing_company_is_refused_although_the_other_has_a_draft(self):
        self.advance("YB", date(2026, 11, 5))
        F.issue_payslips([self.slips()[self.yb.id].id], self.hr, self.db)
        with self.assertRaises(HTTPException) as refused:
            self.deduct()
        self.assertEqual(refused.exception.status_code, 400)
        self.assertIn("Yuan Bo 的工资条已签发", refused.exception.detail)
        self.assertIn("别家公司", refused.exception.detail)
        self.assertEqual(self.recovered(), {self.yb.id: 0, self.r579.id: 0})

    def test_open_advances_of_two_companies_need_a_choice(self):
        self.advance("YB", date(2026, 11, 5), 30.0)
        self.advance("R", date(2026, 11, 20), 20.0)
        with self.assertRaises(HTTPException) as refused:
            self.deduct(20.0)
        self.assertEqual(refused.exception.status_code, 422)
        with self.assertRaises(HTTPException) as too_much:   # Rental 579 recovers only its own 20 €
            self.deduct(30.0, entity_id=self.r579.id)
        self.assertEqual(too_much.exception.status_code, 400)
        self.deduct(20.0, entity_id=self.r579.id)
        self.deduct(30.0)   # only Yuan Bo's is still open
        self.assertEqual(self.recovered(), {self.yb.id: 30.0, self.r579.id: 20.0})


class PayModelEmployerRule(EmployerFixture):
    def rows(self, user):
        return {r["id"]: r for r in F.pay_models(user, self.db)}

    def test_first_employer_on_the_pay_model_page_only_by_hr_or_admin(self):
        old = Employee(emp_no="O1", name="Olga", status="active", source_type="own", hourly_rate=14.0)
        self.db.add(old)
        self.db.commit()
        self.db.add(EmployeeContract(employee_id=old.id, contract_no="AV-OLD-1", contract_type="unbefristet",
                                     start_date=date(2025, 1, 1), hourly_rate=14.0, status="active"))
        self.db.commit()
        self.assertEqual(self.rows(self.fin)[old.id]["employer_lock"], "role")
        with self.assertRaises(HTTPException) as refused:
            F.update_pay_model(old.id, F.PayModelIn(pay_type="hourly", entity_id=self.r579.id), self.fin, self.db)
        self.assertEqual(refused.exception.status_code, 403)
        c = self.db.scalar(select(EmployeeContract).where(EmployeeContract.employee_id == old.id))
        self.assertEqual((c.employer_entity_id, self.db.get(Employee, old.id).entity_id), (None, None))
        self.assertIsNone(self.rows(self.hr)[old.id]["employer_lock"])
        F.update_pay_model(old.id, F.PayModelIn(pay_type="hourly", entity_id=self.r579.id), self.hr, self.db)
        self.db.refresh(c)
        self.assertEqual(c.employer_entity_id, self.r579.id)
        self.assertEqual(self.rows(self.hr)[old.id]["employer_lock"], "contract")

    def test_any_contract_locks_the_employer_on_the_page_as_in_the_api(self):
        dora = Employee(emp_no="D1", name="Dora", status="active", source_type="own", hourly_rate=15.0, entity_id=self.yb.id)
        legacy = Employee(emp_no="L2", name="Lars", status="active", source_type="own", hourly_rate=15.0, entity_id=self.yb.id)
        self.db.add_all([dora, legacy])
        self.db.commit()
        PR.create_contract(dora.id, PR.ContractIn(contract_type="unbefristet", start_date=date(2026, 12, 1), hourly_rate=15.0,
                                                  status="draft"), self.admin, self.db)   # only a draft, nothing in force today
        rows = self.rows(self.hr)
        self.assertEqual((rows[dora.id]["from_contract"], rows[dora.id]["employer_lock"]), (False, "contract"))
        self.assertIsNone(rows[legacy.id]["employer_lock"])
        with self.assertRaises(HTTPException) as refused:
            F.update_pay_model(dora.id, F.PayModelIn(pay_type="hourly", entity_id=self.r579.id), self.hr, self.db)
        self.assertEqual(refused.exception.status_code, 409)
        self.assertEqual(F.update_pay_model(legacy.id, F.PayModelIn(pay_type="hourly", entity_id=self.r579.id), self.hr, self.db),
                         {"ok": True})


if __name__ == "__main__":
    unittest.main()
