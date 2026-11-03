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
from backend.models.user import User
from backend.routers import cash as CR
from backend.routers import finance as F
from backend.routers import personnel as PR
from backend.services import cash as C
from backend.services.contract_coverage import employer_on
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

    def assertRefused(self, refused, names, message=None):
        """409 with the paid-month message, naming the month and the days that would change."""
        message = message or PR.EMPLOYER_CHANGE_IN_PAID_MONTH
        self.assertEqual(refused.exception.status_code, 409)
        self.assertTrue(refused.exception.detail.startswith(message), refused.exception.detail)
        self.assertIn(names, refused.exception.detail)

    def refused_until_pnr_confirmed(self, entity_id, pnr="777", period=PERIOD):
        """0.16: the closed month's re-export is refused (409 pnr_confirm_first) until finance confirms the PNR."""
        with self.assertRaises(HTTPException) as refused:
            self.lodas(entity_id) if period == PERIOD else F.datev_lodas(period, entity_id, self.fin, self.db)
        self.assertEqual(refused.exception.status_code, 409)
        self.assertEqual(refused.exception.detail["code"], "pnr_confirm_first")
        F.confirm_datev_pnr(F.PnrConfirmIn(period=period, employee_id=self.worker.id, entity_id=entity_id, pnr=pnr),
                            self.fin, self.db)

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
        self.assertRefused(refused, "11/2026：16.11.–30.11.2026 的雇主会从「Yuan Bo」变成「Rental 579」")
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
        self.assertRefused(refused, "11/2026：16.11.–30.11.2026 的雇主会从「Yuan Bo」变成「Rental 579」")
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
        # once November is issued for this person it is never re-cut: no second slip, nothing paid twice; the late
        # Rental row waits for the next open month (Nachberechnung)
        self.assertEqual(list(slips), [self.yb.id])
        self.assertEqual(len(json.loads(slips[self.yb.id].timesheet_ids)), 4)
        self.assertEqual(self.gross(), 480.0)
        self.assertTrue(any("不再为这个人生成或改动本月工资条" in n for n in out["notes"]))
        closed = F.close_payroll(PERIOD, self.hr, self.db)
        self.assertEqual(closed["timesheets"], 4)   # the late row is not on a November slip
        self.assertIsNone(self.db.get(type(late), late.id).paid_period)

    def test_lodas_of_a_closed_month_follows_the_payslips_that_paid_the_rows(self):
        self.month()
        self.on(date(2026, 12, 1))
        F.generate_payslips(PERIOD, self.hr, self.db)
        F.close_payroll(PERIOD, self.hr, self.db)
        before = self.moves(self.yb.id)
        self.assertEqual(before, ["10;01/11/2026;777;100;1;32,00;W1;"])
        self.backdate_rental_around_the_guard()
        self.refused_until_pnr_confirmed(self.yb.id)               # 0.16: two employers in November by contract now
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

    # ── one invariant for every change of contracts: no day of a paid month changes employer or pay basis ──
    def history(self):
        return [(c.contract_no, c.employer_entity_id, c.status, c.start_date, c.end_date, c.pay_switch_pending) for c in
                self.db.scalars(select(EmployeeContract).where(EmployeeContract.employee_id == self.worker.id)
                                .order_by(EmployeeContract.id))]

    def rental_from_the_16th_issued(self, salaried):
        """Yuan Bo from 01.01., Rental 579 from 16.11. (signed on 01.11., same rate); November generated on 30.11. and only
        the Rental 579 payslip issued (Yuan Bo's stays a draft)."""
        if salaried:
            self.worker.pay_type, self.worker.monthly_salary = "salary", 3000.0
            self.db.commit()
        self.switch_employer()
        for d in (2, 3, 16, 17):
            self.ts(self.worker, date(2026, 11, d), rate=15.0)
        self.on(date(2026, 11, 30))
        F.generate_payslips(PERIOD, self.hr, self.db)
        F.issue_payslips([self.slips()[self.r579.id].id], self.hr, self.db)
        return self.history()

    def test_backdated_contract_with_the_old_employer_cannot_cancel_a_later_contract_whose_payslip_is_issued(self):
        """The contract it follows has the same employer on its start day, but it cancels the Rental 579 contract whose
        payslip is issued: 16.–30.11. would go back to Yuan Bo, whose draft would pay the whole salary again."""
        before = self.rental_from_the_16th_issued(salaried=True)
        self.assertEqual({k: s.gross for k, s in self.slips().items()}, {self.yb.id: 1428.57, self.r579.id: 1571.43})
        with self.assertRaises(HTTPException) as refused:
            self.contract(self.worker, date(2026, 11, 1), 14.0, self.yb.id)
        self.assertRefused(refused, "11/2026：16.11.–30.11.2026 的雇主会从「Rental 579」变成「Yuan Bo」")
        self.assertEqual(self.history(), before)                    # the Rental 579 contract is not cancelled
        self.assertEqual(employer_on(self.db, self.worker.id, date(2026, 11, 20)), self.r579.id)
        F.generate_payslips(PERIOD, self.hr, self.db)
        self.assertEqual(self.gross(), 3000.0)                      # 1428.57 + 1571.43, not 3000 + 1571.43

    def test_backdated_contract_with_the_old_employer_keeps_the_issued_month_of_an_hourly_worker(self):
        before = self.rental_from_the_16th_issued(salaried=False)
        with self.assertRaises(HTTPException) as refused:
            self.contract(self.worker, date(2026, 11, 1), 14.0, self.yb.id)
        self.assertRefused(refused, "11/2026：16.11.–30.11.2026 的雇主会从「Rental 579」变成「Yuan Bo」")
        self.assertEqual(self.history(), before)
        # and from the next month without a payslip it is an ordinary change back to Yuan Bo
        out = self.contract(self.worker, date(2026, 12, 1), 14.0, self.yb.id)
        self.assertEqual(out["employer_entity_id"], self.yb.id)
        self.assertEqual(employer_on(self.db, self.worker.id, date(2026, 11, 20)), self.r579.id)

    def test_training_backdated_into_an_issued_month_is_refused(self):
        """Same employer, but 01.–30.11. would turn from hourly pay into the training allowance."""
        self.month()
        self.on(date(2026, 11, 30))
        F.generate_payslips(PERIOD, self.hr, self.db)
        F.issue_payslips([s.id for s in self.slips().values()], self.hr, self.db)
        self.db.add(User(username="ausbilder", password_hash="x", display_name="Frau Meister", role="team_leader"))
        self.db.commit()
        before = self.history()
        with self.assertRaises(HTTPException) as refused:
            self.contract(self.worker, date(2026, 11, 1), None, self.yb.id, contract_type="ausbildung", end_date=date(2029, 10, 31),
                          training_occupation="Fachkraft für Lagerlogistik", training_months=36, allowance_by_year=[724, 854, 977],
                          school_days_per_week=1.5, trainer_username="ausbilder", trainer_aevo=True)
        self.assertRefused(refused, "11/2026：01.11.–30.11.2026 会从按小时计薪变成培训津贴", PR.PAY_BASIS_CHANGE_IN_PAID_MONTH)
        self.assertEqual(self.history(), before)
        self.db.refresh(self.worker)
        self.assertEqual((self.worker.pay_type or "hourly", self.worker.monthly_salary, self.worker.hourly_rate), ("hourly", None, 14.0))

    def test_same_employer_and_pay_basis_in_an_issued_month_is_accepted(self):
        """A new contract that changes neither (e.g. a fixed-term one from 16.11.) changes nothing that was paid."""
        self.month()
        self.on(date(2026, 11, 30))
        F.generate_payslips(PERIOD, self.hr, self.db)
        F.issue_payslips([s.id for s in self.slips().values()], self.hr, self.db)
        out = self.contract(self.worker, SWITCH, 14.0, contract_type="befristet", end_date=date(2027, 11, 15))
        self.assertEqual(out["employer_entity_id"], self.yb.id)
        self.assertEqual(self.db.get(EmployeeContract, self.first["id"]).end_date, SWITCH - timedelta(days=1))

    # ── LODAS of a closed month with a payslip from before payslips per employer ──
    def test_rows_of_a_payslip_without_company_stay_with_the_employer_of_their_work_date(self):
        self.on(date(2026, 1, 1))
        self.contract(self.worker, date(2026, 1, 1), 14.0)
        for d in (5, 6):
            self.ts(self.worker, date(2026, 10, d), rate=15.0)
        self.on(date(2026, 11, 2))
        F.generate_payslips("2026-10", self.hr, self.db)
        (s,) = self.db.scalars(select(Payslip).where(Payslip.period == "2026-10")).all()
        s.entity_id = None   # a payslip from before payslips per employer, not backfilled yet
        self.db.commit()
        F.close_payroll("2026-10", self.hr, self.db)
        october = lambda e: [x for x in F.datev_lodas("2026-10", e, self.fin, self.db).body.decode("cp1252").splitlines()  # noqa: E731
                             if x.startswith("10;") and x[3:4].isdigit()]
        self.assertEqual(october(self.yb.id), ["10;01/10/2026;777;100;1;16,00;W1;"])
        self.contract(self.worker, date(2026, 12, 1), 14.0, self.r579.id)   # an ordinary employer change from December
        self.on(date(2026, 12, 1))
        PR.apply_due_employers(self.db)
        self.assertEqual(self.db.get(Employee, self.worker.id).entity_id, self.r579.id)
        # 0.16: October's employer (Yuan Bo) is not the file employer any more → refused until finance confirms the PNR
        self.refused_until_pnr_confirmed(self.yb.id, period="2026-10")
        self.assertEqual(october(self.yb.id), ["10;01/10/2026;777;100;1;16,00;W1;"])   # not moved to today's employer
        self.assertEqual(october(self.r579.id), [])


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

    def test_the_choice_lists_the_companies_for_the_cash_book_select(self):
        """The 422 names the field and the companies to choose from (CashBook.jsx shows them as a select and resends)."""
        self.advance("YB", date(2026, 11, 5), 30.0)
        self.advance("R", date(2026, 11, 20), 20.0)
        with self.assertRaises(HTTPException) as refused:
            self.deduct(20.0)
        detail = refused.exception.detail
        self.assertEqual((refused.exception.status_code, detail["field"]), (422, "entity_id"))
        self.assertIn("请选公司", detail["message"])
        self.assertEqual(detail["options"], [{"id": self.yb.id, "name": "Yuan Bo", "open": 30.0},
                                             {"id": self.r579.id, "name": "Rental 579", "open": 20.0}])


class AdvanceWithoutCompanyInAMonthWithTwoPayslips(EmployerFixture):
    def test_the_company_chosen_recovers_an_advance_no_company_is_known_for(self):
        """Records from before the group companies: an advance from a box without company on a day without contract, no
        company recorded on the employee; November has a payslip from Yuan Bo and one from Rental 579 (contracts imported
        with their employers): the 422 offers both, and the one chosen recovers it."""
        nina = Employee(emp_no="N9", name="Nina", status="active", source_type="own", hourly_rate=14.0, datev_pnr="919")
        box = CashBox(code="OLD", name="Kasse alt", entity_id=None, opening_date=date(2026, 1, 1))
        self.db.add_all([nina, box])
        self.db.commit()
        self.db.add(CashEntry(box_id=box.id, seq=1, entry_no="K-1", entry_date=date(2026, 10, 5), direction="out", amount=50.0,
                              category="advance", description="Vorschuss", employee_id=nina.id))
        self.db.add_all([EmployeeContract(employee_id=nina.id, contract_no="AV-N1", contract_type="unbefristet", hourly_rate=14.0,
                                          start_date=date(2026, 11, 1), end_date=SWITCH - timedelta(days=1), status="ended",
                                          employer_entity_id=self.yb.id),
                         EmployeeContract(employee_id=nina.id, contract_no="AV-N2", contract_type="unbefristet", hourly_rate=14.0,
                                          start_date=SWITCH, status="active", employer_entity_id=self.r579.id)])
        self.db.commit()
        for d in (2, 3, 16, 17):
            self.ts(nina, date(2026, 11, d), rate=15.0)
        self.on(date(2026, 11, 30))
        F.generate_payslips(PERIOD, self.hr, self.db)
        with self.assertRaises(HTTPException) as refused:
            CR.deduct_advance(nina.id, CR.DeductIn(period=PERIOD, amount=50.0), self.hr, self.db)
        self.assertEqual(refused.exception.status_code, 422)
        self.assertEqual([o["id"] for o in refused.exception.detail["options"]], [self.yb.id, self.r579.id])
        out = CR.deduct_advance(nina.id, CR.DeductIn(period=PERIOD, amount=50.0, entity_id=self.yb.id), self.hr, self.db)
        self.assertEqual(out["slip_no"], self.slips(nina)[self.yb.id].slip_no)
        self.assertEqual(C.advance_open_by_employer(self.db, nina.id), {None: 0.0})


class AdvanceFromAnotherCompanysBox(EmployerFixture):
    """Yuan Bo all year; the advance was paid out of Rental 579's cash box at a shared warehouse (Rental 579 never employed
    them): November has only Yuan Bo's payslip."""

    def setUp(self):
        super().setUp()
        self.on(date(2026, 1, 1))
        self.contract(self.worker, date(2026, 1, 1), 14.0)
        for d in (2, 3):
            self.ts(self.worker, date(2026, 11, d), rate=15.0)
        self.on(date(2026, 11, 30))
        F.generate_payslips(PERIOD, self.hr, self.db)
        box = CashBox(code="R", name="Kasse R", entity_id=self.r579.id, opening_date=date(2026, 1, 1))
        self.db.add(box)
        self.db.commit()
        self.db.add(CashEntry(box_id=box.id, seq=1, entry_no="K-1", entry_date=date(2026, 11, 5), direction="out", amount=50.0,
                              category="advance", description="Vorschuss", employee_id=self.worker.id))
        self.db.commit()

    def deduct(self, amount=50.0, **kw):
        return CR.deduct_advance(self.worker.id, CR.DeductIn(period=PERIOD, amount=amount, **kw), self.hr, self.db)

    def test_recovered_on_the_employers_payslip_and_settled_between_the_two_companies(self):
        out = self.deduct()
        (slip,) = self.slips().values()
        self.assertEqual((out["slip_no"], slip.entity_id, out["open"]), (slip.slip_no, self.yb.id, 0.0))
        for word in ("Verrechnung", "Rental 579", "Yuan Bo", "50.00"):
            self.assertIn(word, out["note"])
        (line,) = [o for o in json.loads(slip.other_deductions) if o.get("advance")]
        self.assertEqual((line["amount"], line["advance_entity_id"]), (50.0, self.r579.id))
        # Rental 579's advance is recovered (Yuan Bo owes it the 50 €), not open at Rental 579 and over-recovered at Yuan Bo
        self.assertEqual(C.advance_open_by_employer(self.db, self.worker.id), {self.r579.id: 0.0})
        # saving the draft on the payslip page keeps which company's advance the line recovers
        F.update_payslip(slip.id, F.SlipUpdate(other_deductions=json.loads(slip.other_deductions)), self.fin, self.db)
        self.assertEqual(C.advance_open_by_employer(self.db, self.worker.id), {self.r579.id: 0.0})
        # regenerating the draft keeps the line too
        F.generate_payslips(PERIOD, self.hr, self.db)
        self.assertEqual(C.advance_open_by_employer(self.db, self.worker.id), {self.r579.id: 0.0})

    def test_refused_while_the_employers_payslip_is_issued(self):
        (slip,) = self.slips().values()
        F.issue_payslips([slip.id], self.hr, self.db)
        with self.assertRaises(HTTPException) as refused:
            self.deduct()
        self.assertEqual(refused.exception.status_code, 400)
        self.assertIn("Yuan Bo 的工资条已签发", refused.exception.detail)
        self.assertEqual(json.loads(self.db.get(Payslip, slip.id).other_deductions or "[]"), [])

    def test_a_payslip_of_the_box_company_recovers_it_there(self):
        """Once Rental 579 has a payslip of theirs that month, it recovers its own advance (no settlement needed)."""
        self.on(date(2026, 11, 30))
        self.contract(self.worker, date(2026, 12, 1), 14.0, self.r579.id)
        self.ts(self.worker, date(2026, 12, 2), rate=15.0)
        self.on(date(2026, 12, 31))
        PR.apply_due_employers(self.db)
        F.generate_payslips("2026-12", self.hr, self.db)
        out = CR.deduct_advance(self.worker.id, CR.DeductIn(period="2026-12", amount=50.0), self.hr, self.db)
        self.assertIsNone(out["note"])
        s = self.db.scalar(select(Payslip).where(Payslip.employee_id == self.worker.id, Payslip.period == "2026-12",
                                                 Payslip.entity_id == self.r579.id))   # Yuan Bo's has the late November rows
        self.assertEqual(s.slip_no, out["slip_no"])
        self.assertEqual(C.advance_open_by_employer(self.db, self.worker.id), {self.r579.id: 0.0})


class CashBookAdvanceDialog(unittest.TestCase):
    def test_the_deduct_dialog_offers_the_companies_of_a_422_and_resends_with_entity_id(self):
        from pathlib import Path
        page = (Path(__file__).resolve().parents[2] / "frontend" / "src" / "pages" / "CashBook.jsx").read_text(encoding="utf-8")
        advances = page[page.index("function Advances("):]   # the advances tab and its dialog close the page
        self.assertIn("e.status === 422", advances)
        self.assertIn("e.detail?.field === 'entity_id'", advances)
        self.assertIn("entity_id", advances.split("/deduct`")[1].split("});")[0])   # resent with the company chosen
        self.assertIn("<select", advances)
        self.assertNotIn("window.prompt", advances)                                  # one dialog, not three prompts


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


class IssuedMonthIsNeverRecut(EmployerFixture):
    """r8h: once a payslip of an employee for a month is issued, generate_payslips never creates or changes another slip
    of that employee for that month — e.g. after a contract signed ahead with another company starts and the HR job
    switches the employee's company (days without a contract would otherwise follow the new company and the fixed
    salary would be paid twice). A rehire clears the old leave date."""

    def test_salaried_month_is_not_paid_again_after_the_scheduled_employer_switch(self):
        emp = self.db.get(Employee, self.worker.id)
        emp.pay_type, emp.monthly_salary, emp.weekly_hours, emp.workdays_per_week = "salary", 3000.0, 40.0, 5
        self.db.commit()
        self.on(date(2026, 11, 30))
        F.generate_payslips(PERIOD, self.hr, self.db)
        (slip,) = self.slips().values()
        F.issue_payslips([slip.id], self.hr, self.db)
        self.contract(self.worker, date(2026, 12, 1), 14.0, self.r579.id)   # signed ahead with another company
        self.on(date(2026, 12, 1))
        PR.apply_due_employers(self.db)
        out = F.generate_payslips(PERIOD, self.hr, self.db)
        slips = self.slips()
        self.assertEqual(list(slips), [slip.entity_id])                       # still only the issued slip
        self.assertEqual(sum(float(s.gross or 0) for s in slips.values()), float(slip.gross or 0))
        self.assertIsInstance(out["notes"], list)

    def test_rehire_clears_the_old_leave_date(self):
        emp = self.db.get(Employee, self.worker.id)
        emp.leave_date, emp.status = date(2026, 3, 31), "left"
        self.db.commit()
        self.contract(self.worker, date(2026, 6, 1), 14.0, self.yb.id)
        self.db.refresh(emp)
        self.assertEqual((emp.leave_date, emp.status), (None, "active"))
