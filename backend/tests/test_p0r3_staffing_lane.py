"""实施总计划阶段 0，第三轮修正，驻场这条线：
F-P4 没有结束日的「已完成 / 已取消」驻场（旧版本保存的）：启动时一次性补结束日（最后一个记录日，没有记录按开始日）；
     may_work 的重叠检查和规则检查也把没有结束日的已完成驻场只算到最后一个记录日，不再当长期驻场；
F-P5 换公司确认（employer_change=true）也更正另一家公司已经结束 / 已被修订的合同：从新合同开始前就开始的结束日改成 D−1，
     从 D 当天或更晚才开始的作废；写审计、生成换公司清单；会改动已发工资月份的照样 409；
议题 3 承揽工作包的客户价按小时 →「承揽按工时计价：像派遣不像承揽，请律师确认」（工作包 / 合同页面和违规清单，只读，不挡）。
每个测试在 HEAD ebcb54c 上不通过，修正后通过。"""
from datetime import date

from fastapi import HTTPException
from sqlalchemy import select

from backend import database
from backend.models.audit_log import AuditLog
from backend.models.clock import ClockEvent
from backend.models.domain import WorkAssignment, WorkPackageRate
from backend.models.finance import Payslip
from backend.models.hr_management import EmployeeOnboardingTask
from backend.models.personnel import EmployeeContract
from backend.routers import delivery as DL
from backend.services import may_work
from backend.services.contract_coverage import employer_on
from backend.services.paid_months import EMPLOYER_CHANGE_IN_PAID_MONTH
from backend.tests.test_p0_staffing_rules import StaffingRulesFixture

WERK_TEXT = "承揽按工时计价：像派遣不像承揽，请律师确认"


class LegacyClosedPlacementsWithoutEnd(StaffingRulesFixture):
    """F-P4：旧版本保存的已完成驻场没有结束日，在重叠检查里不再算成长期驻场。"""

    def legacy(self, emp, package, start=date(2026, 3, 1), status="completed"):
        a = WorkAssignment(employee_id=emp.id, work_package_id=self.p[package].id, warehouse_code=self.p[package].warehouse_code,
                           effective_from=start, effective_until=None, status=status)
        self.db.add(a)
        self.db.commit()
        return a

    def clock_in(self, emp, a, day):
        self.db.add(ClockEvent(employee_id=emp.id, emp_name=emp.name, work_date=day, clock_type="in", clock_time="08:00:00",
                               warehouse_code=a.warehouse_code, work_package_id=a.work_package_id, work_assignment_id=a.id))
        self.db.commit()

    def test_a_new_placement_on_the_same_package_is_not_an_overlap_with_a_legacy_completed_one(self):
        # the checker's probe (probe_legacy_completed.py): on HEAD 409 placement_overlap
        self.legacy(self.yb_worker, "P-WV-W3")
        out = self.place(self.yb_worker, "P-WV-W3", date(2026, 11, 9), None)
        self.assertEqual(self.db.get(WorkAssignment, out["id"]).status, "planned")

    def test_a_legacy_completed_placement_counts_up_to_its_last_recorded_day(self):
        old = self.legacy(self.yb_worker, "P-WV-W3")
        self.clock_in(self.yb_worker, old, date(2026, 6, 30))
        self.assertEqual(may_work.counted_until(self.db, old), date(2026, 6, 30))
        d = self.refused(self.place, self.yb_worker, "P-WV-W3", date(2026, 6, 15), date(2026, 7, 31), status=409)
        self.assertEqual(self.codes(d), {"overlap_same_package"})
        self.assertIn("01.03.2026 – 30.06.2026", d["message"])   # not 「长期」
        # the day after the last recorded day is free
        self.place(self.yb_worker, "P-WV-W3", date(2026, 7, 1), date(2026, 7, 31))

    def test_a_legacy_completed_placement_does_not_block_a_later_employer_change(self):
        # open-ended it would be a Yuan Bo Werk placement under a CDW contract from 01.12. (409 placement_conflict on HEAD)
        self.legacy(self.yb_worker, "P-WV-W3")
        out = self.contract(self.yb_worker, date(2026, 12, 1), self.cdw, employer_change=True)
        self.assertEqual(out["employer_entity_id"], self.cdw.id)
        self.assertEqual(may_work.employee_problems(self.db, self.yb_worker.id), {})

    def test_startup_migration_gives_closed_placements_without_end_their_last_recorded_day(self):
        done = self.legacy(self.yb_worker, "P-WV-W3")                           # clocked up to 30.06.
        self.clock_in(self.yb_worker, done, date(2026, 5, 4))
        self.clock_in(self.yb_worker, done, date(2026, 6, 30))
        never = self.legacy(self.yb_worker, "P-WV-W1", start=date(2026, 4, 1), status="cancelled")   # no record
        bare = self.legacy(self.r_worker, "P-AUEG-W1", start=date(2026, 2, 2))   # completed, no record
        ended = WorkAssignment(employee_id=self.r_worker.id, work_package_id=self.p["P-AUEG-W2"].id, warehouse_code="W2",
                               effective_from=date(2026, 1, 5), effective_until=date(2026, 1, 31), status="completed")
        running = WorkAssignment(employee_id=self.r_worker.id, work_package_id=self.p["P-AUEG-W2"].id, warehouse_code="W2",
                                 effective_from=date(2026, 11, 1), effective_until=None, status="active")
        self.db.add_all([ended, running])
        self.db.commit()
        with self.engine.begin() as conn:
            changed = database._close_legacy_ended_placements(conn)
        self.assertEqual(sorted(i for i, _, _ in changed), sorted([done.id, never.id, bare.id]))
        self.db.expire_all()
        got = {a.id: a.effective_until for a in self.db.scalars(select(WorkAssignment)).all()}
        self.assertEqual(got[done.id], date(2026, 6, 30))
        self.assertEqual(got[never.id], date(2026, 4, 1))
        self.assertEqual(got[bare.id], date(2026, 2, 2))
        self.assertEqual(got[ended.id], date(2026, 1, 31))    # had an end: unchanged
        self.assertIsNone(got[running.id])                     # active, open-ended: unchanged
        audit = self.db.scalars(select(AuditLog).where(AuditLog.action == "staffing.assignment.legacy_end_backfill")).all()
        self.assertEqual(len(audit), 1)
        self.assertIn(f"#{done.id}", audit[0].detail)
        self.assertIn("最后记录日", audit[0].detail)
        # one-time: the next start changes nothing and writes no second audit row
        with self.engine.begin() as conn:
            self.assertEqual(database._close_legacy_ended_placements(conn), [])
        self.assertEqual(len(self.db.scalars(select(AuditLog).where(
            AuditLog.action == "staffing.assignment.legacy_end_backfill")).all()), 1)
        # and the package is free after the last recorded day
        self.place(self.yb_worker, "P-WV-W3", date(2026, 11, 9), None)


class EmployerChangeOverAnEndedContract(StaffingRulesFixture):
    """F-P5：换公司确认也更正另一家公司已经结束 / 已被修订的合同（以前是 409「先更正旧合同的结束日」，而已结束的合同改不了）。"""

    def y1(self):
        return self.db.scalar(select(EmployeeContract).where(EmployeeContract.contract_no == "AV-Y1"))

    def end_y1(self, end=date(2026, 10, 31)):
        old = self.y1()
        old.status, old.end_date = "ended", end
        self.db.commit()
        return old

    def test_without_confirmation_409_names_what_confirming_does(self):
        self.end_y1()
        d = self.refused(lambda: self.contract(self.yb_worker, date(2026, 10, 15), self.cdw), status=409)
        self.assertEqual(d["code"], "employer_change_required")
        self.assertIn("已经结束", d["message"])
        self.assertIn("AV-Y1 在 14.10.2026 结束", d["message"])
        self.assertEqual([(c["contract_no"], c["on_confirm"]) for c in d["contracts"]], [("AV-Y1", "end")])
        self.db.rollback()
        self.assertEqual([(c.contract_no, c.status, c.end_date) for c in self.db.scalars(select(EmployeeContract)).all()
                          if c.employee_id == self.yb_worker.id], [("AV-Y1", "ended", date(2026, 10, 31))])
        self.assertEqual(self.db.scalar(select(AuditLog.id).where(
            AuditLog.action == "personnel.contract.employer_change_correction")), None)

    def test_confirmed_change_ends_the_ended_contract_on_d_minus_1_audited_with_the_checklist(self):
        old = self.end_y1()
        out = self.contract(self.yb_worker, date(2026, 10, 15), self.cdw, employer_change=True)
        self.db.refresh(old)
        self.assertEqual((old.status, old.end_date), ("ended", date(2026, 10, 14)))
        self.assertEqual([(c["contract_no"], c["end"]) for c in out["corrected_contracts"]], [("AV-Y1", "2026-10-14")])
        self.assertTrue(any("AV-Y1 的结束日从 31.10.2026 改成 14.10.2026" in w for w in out["warnings"]))
        # one employer per day again
        self.assertEqual(employer_on(self.db, self.yb_worker.id, date(2026, 10, 14)), self.yb.id)
        self.assertEqual(employer_on(self.db, self.yb_worker.id, date(2026, 10, 20)), self.cdw.id)
        audit = self.db.scalars(select(AuditLog).where(AuditLog.action == "personnel.contract.employer_change_correction")).all()
        self.assertEqual([a.target_id for a in audit], [str(old.id)])
        self.assertIn("原结束日 2026-10-31", audit[0].detail)
        tasks = self.db.scalars(select(EmployeeOnboardingTask).where(EmployeeOnboardingTask.employee_id == self.yb_worker.id,
                                                                     EmployeeOnboardingTask.category == "employer_change")).all()
        self.assertTrue(tasks)
        self.assertTrue(any("Yuan Bo：办离职申报" in t.title for t in tasks))
        self.assertTrue(out["employer_change_checklist"])

    def test_a_revision_inside_the_new_days_is_cancelled_and_the_first_version_shortened(self):
        # transfer revision on 01.06.: AV-Y1 (amended) covers 01.01.–31.05., AV-Y1-S1 (ended 31.10.) 01.06.–31.10.
        old = self.y1()
        old.status, old.end_date = "amended", date(2026, 5, 31)
        rev = EmployeeContract(employee_id=self.yb_worker.id, contract_no="AV-Y1-S1", parent_id=old.id, contract_type="unbefristet",
                               start_date=date(2026, 6, 1), end_date=date(2026, 10, 31), hourly_rate=16.0, status="ended",
                               employer_entity_id=self.yb.id)
        self.db.add(rev)
        self.db.commit()
        out = self.contract(self.yb_worker, date(2026, 3, 1), self.cdw, employer_change=True)
        self.db.refresh(old)
        self.db.refresh(rev)
        self.assertEqual((old.status, old.end_date), ("amended", date(2026, 2, 28)))
        self.assertEqual(rev.status, "cancelled")
        self.assertEqual(sorted(c["contract_no"] for c in out["corrected_contracts"]), ["AV-Y1", "AV-Y1-S1"])
        self.assertEqual(employer_on(self.db, self.yb_worker.id, date(2026, 2, 28)), self.yb.id)
        for day in (date(2026, 3, 1), date(2026, 6, 15), date(2026, 10, 31)):
            self.assertEqual(employer_on(self.db, self.yb_worker.id, day), self.cdw.id)

    def test_a_paid_month_still_refuses_with_409_and_nothing_changes(self):
        old = self.end_y1()
        self.db.add(Payslip(slip_no="PS-1", period="2026-10", employee_id=self.yb_worker.id, entity_id=self.yb.id,
                            emp_no=self.yb_worker.emp_no, emp_name=self.yb_worker.name, status="issued"))
        self.db.commit()
        with self.assertRaises(HTTPException) as cm:
            self.contract(self.yb_worker, date(2026, 10, 15), self.cdw, employer_change=True)
        self.assertEqual(cm.exception.status_code, 409)
        self.assertIn(EMPLOYER_CHANGE_IN_PAID_MONTH, str(cm.exception.detail))
        self.db.rollback()
        self.db.refresh(old)
        self.assertEqual((old.status, old.end_date), ("ended", date(2026, 10, 31)))
        self.assertEqual(self.db.scalar(select(EmployeeContract.id).where(EmployeeContract.employer_entity_id == self.cdw.id)), None)
        self.assertEqual(self.db.scalar(select(AuditLog.id).where(
            AuditLog.action == "personnel.contract.employer_change_correction")), None)
        self.assertEqual(self.db.scalar(select(EmployeeOnboardingTask.id)), None)

    def test_the_leave_date_of_the_old_employment_no_longer_ends_the_new_one(self):
        self.end_y1()
        self.yb_worker.leave_date = date(2026, 10, 31)
        self.db.commit()
        out = self.contract(self.yb_worker, date(2026, 10, 15), self.cdw, employer_change=True)
        self.db.refresh(self.yb_worker)
        self.assertIsNone(self.yb_worker.leave_date)
        self.assertTrue(any("离职日 31.10.2026" in w for w in out["warnings"]))


class WerkHourlyPriceWarning(StaffingRulesFixture):
    """议题 3：承揽工作包的客户价按小时 → 合规提示（只读，不挡）。"""

    def rate(self, package, kind="customer_receivable", basis="hour", until=None, start=date(2026, 1, 1)):
        r = WorkPackageRate(work_package_id=self.p[package].id, rate_kind=kind, rate_basis=basis, unit_code="unit",
                            rate_amount=29.5, effective_from=start, effective_until=until, status="active")
        self.db.add(r)
        self.db.commit()
        return r

    def test_package_and_contract_view_show_the_warning_for_hourly_werk_prices_only(self):
        self.rate("P-WV-W3")                                   # Werk, hourly customer price → warning
        self.rate("P-DV-W3")                                   # Dienst, hourly → fine
        self.rate("P-WV-W1", basis="piece")                    # Werk, per piece → fine
        self.rate("P-WV-AMZ-W2", until=date(2026, 6, 30))      # Werk, hourly but ended → history only
        self.rate("P-WV-AMZ-W2", kind="employee_payable")      # a wage is no billing price
        data = DL.get_delivery_master_data(self.admin, self.db)
        flagged = {p["package_no"]: p["compliance_warnings"] for p in data["work_packages"] if p["compliance_warnings"]}
        self.assertEqual(list(flagged), ["P-WV-W3"])
        self.assertTrue(flagged["P-WV-W3"][0]["text"].startswith(WERK_TEXT))
        contracts = {c["contract_no"]: c["compliance_warnings"] for c in data["contracts"]}
        self.assertEqual([w["package_no"] for w in contracts["K-WV-YB"]], ["P-WV-W3"])
        self.assertEqual(contracts["K-DV-CDW"], [])
        self.assertEqual(contracts["K-WV-YB-AMZ"], [])
        rates = DL.list_package_rates(self.p["P-WV-W3"].id, None, self.admin, self.db)
        self.assertIn(WERK_TEXT, rates["compliance_warnings"][0]["text"])
        self.assertEqual(DL.list_package_rates(self.p["P-DV-W3"].id, None, self.admin, self.db)["compliance_warnings"], [])

    def test_saving_an_hourly_werk_price_is_not_blocked_but_warns(self):
        out = DL.create_package_rate(self.p["P-WV-W3"].id, DL.RateIn(rate_kind="customer_receivable", rate_basis="hour",
                                                                    rate_amount=31.0, effective_from=date(2026, 11, 1)),
                                     self.admin, self.db)
        self.assertEqual(out["rate"]["rate_basis"], "hour")
        self.assertTrue(any(WERK_TEXT in w for w in out["warnings"]))
        out = DL.create_package_rate(self.p["P-WV-W3"].id, DL.RateIn(rate_kind="customer_receivable", rate_basis="container",
                                                                    rate_amount=80.0, effective_from=date(2026, 11, 1)),
                                     self.admin, self.db)
        self.assertFalse(any(WERK_TEXT in w for w in out["warnings"]))

    def test_the_placement_violation_report_lists_the_package_read_only(self):
        self.rate("P-WV-W3")
        self.rate("P-DV-W3")
        self.place(self.yb_worker, "P-WV-W3", date(2026, 11, 9), None)
        report = may_work.violation_report(self.db)
        self.assertEqual([(w["package_no"], w["placements"]) for w in report["werk_hourly_packages"]], [("P-WV-W3", 1)])
        self.assertTrue(report["werk_hourly_packages"][0]["text"].startswith(WERK_TEXT))
        self.assertEqual(report["placements"], [])   # a warning, not a violation of the placement
        # a warehouse outside the account's scope is not listed
        self.assertEqual(may_work.violation_report(self.db, warehouse_codes={"W1"})["werk_hourly_packages"], [])
