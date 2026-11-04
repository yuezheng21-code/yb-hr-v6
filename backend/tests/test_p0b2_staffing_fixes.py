"""实施总计划阶段 0 第二批检查员发现的问题，驻场这条线（B2-P1 驻场一半、B2-P3、B2-P5、B2-P6、调动审批的合同修订）。
每个测试在 HEAD e3fbff1 上不通过（检查员探针 p0b2-check-people/probe_staffing.py S1、S3、S5、S9 和第五条合同路径），修正后通过。"""
import unittest
from datetime import date
from unittest import mock

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from backend.models.domain import CustomerContract, CustomerWarehouseLink, WorkAssignment, WorkPackage
from backend.models.employee import Employee
from backend.models.personnel import EmployeeContract
from backend.models.staff_change import StaffChangeRequest
from backend.routers import delivery as DL
from backend.routers import personnel as PR
from backend.routers import staff_changes as SC
from backend.routers import staffing as ST
from backend.tests.test_p0_staffing_rules import TODAY, StaffingRulesFixture


class CompletedPlacementsFollowTheRules(StaffingRulesFixture):
    """B2-P1（驻场一半）：保存成「已完成」的驻场（补驻场）同样按 0.3 和 K2 检查；已完成的驻场在重叠检查里也算。"""

    def completed(self, emp, package):
        return self.place(emp, package, date(2026, 10, 1), date(2026, 10, 31), status="completed")

    def test_completed_placements_that_break_the_aueg_and_employer_rules_are_422(self):
        d = self.refused(self.completed, self.yb_worker, "P-AUEG-W1")
        self.assertEqual(self.codes(d), {"aueg_employer"})
        d = self.refused(self.completed, self.sup_worker, "P-AUEG-W1")
        self.assertIn("aueg_supplier_person", self.codes(d))
        d = self.refused(self.completed, self.yb_worker, "P-DV-W3")
        self.assertEqual(self.codes(d), {"employer_not_contract_company"})
        self.assertEqual(self.db.scalar(select(WorkAssignment.id)), None)
        # a lawful one is still saved as completed
        ok = self.place(self.r_worker, "P-AUEG-W1", date(2026, 10, 1), date(2026, 10, 31), status="completed")
        self.assertEqual(self.db.get(WorkAssignment, ok["id"]).status, "completed")

    def test_a_completed_placement_counts_in_the_overlap_check(self):
        done = self.place(self.yb_worker, "P-WV-W3", date(2026, 10, 1), date(2026, 10, 31), status="completed")
        d = self.refused(self.place, self.yb_worker, "P-WV-W3", date(2026, 10, 15), date(2026, 11, 30), status=409)
        self.assertEqual(self.codes(d), {"overlap_same_package"})
        self.assertIn(f"#{done['id']}", d["message"])
        # the same past days once more as completed (补驻场 twice): 409 as well
        d = self.refused(lambda: self.place(self.yb_worker, "P-WV-W3", date(2026, 10, 20), date(2026, 10, 25), status="completed"),
                         status=409)
        self.assertEqual(self.codes(d), {"overlap_same_package"})
        # AÜG after a completed Werk placement at the same site on the same days: K2 overlap_aueg_same_site
        self.lease(self.r_worker, self.r579, self.yb, start=date(2026, 9, 1), signed=date(2026, 8, 20), named=date(2026, 8, 25))
        self.place(self.r_worker, "P-WV-W1", date(2026, 10, 1), date(2026, 10, 31), status="completed")
        d = self.refused(lambda: self.place(self.r_worker, "P-AUEG-W1", date(2026, 10, 20), date(2026, 11, 30)), status=409)
        self.assertEqual(self.codes(d), {"overlap_aueg_same_site"})
        # the day after it ended is free
        self.place(self.yb_worker, "P-WV-W3", date(2026, 11, 1), None)

    def test_edits_of_a_completed_legacy_violation_only_when_they_add_days(self):
        legacy = WorkAssignment(employee_id=self.yb_worker.id, work_package_id=self.p["P-AUEG-W1"].id, warehouse_code="W1",
                                effective_from=date(2026, 10, 1), effective_until=date(2026, 10, 31), status="completed")
        self.db.add(legacy)
        self.db.commit()
        # hours / notes, or a shorter end: no new day, never refused for a reason it already had
        ST.update_assignment(legacy.id, self.body(self.yb_worker, "P-AUEG-W1", date(2026, 10, 1), date(2026, 10, 31),
                                                  status="completed", planned_weekly_hours=20), self.admin, self.db)
        ST.update_assignment(legacy.id, self.body(self.yb_worker, "P-AUEG-W1", date(2026, 10, 1), date(2026, 10, 20),
                                                  status="completed"), self.admin, self.db)
        # a later end, or reopening it: 422
        self.refused(ST.update_assignment, legacy.id, self.body(self.yb_worker, "P-AUEG-W1", date(2026, 10, 1), date(2026, 10, 31),
                                                                status="completed"), self.admin, self.db)
        self.refused(ST.update_assignment, legacy.id, self.body(self.yb_worker, "P-AUEG-W1", date(2026, 10, 1), date(2026, 10, 20),
                                                                status="planned"), self.admin, self.db)
        self.assertEqual((self.db.get(WorkAssignment, legacy.id).status, self.db.get(WorkAssignment, legacy.id).effective_until),
                         ("completed", date(2026, 10, 20)))

    def test_a_cancelled_violation_brought_back_as_completed_is_422(self):
        legacy = WorkAssignment(employee_id=self.yb_worker.id, work_package_id=self.p["P-AUEG-W1"].id, warehouse_code="W1",
                                effective_from=date(2026, 10, 1), effective_until=date(2026, 10, 1), status="cancelled")
        self.db.add(legacy)
        self.db.commit()
        d = self.refused(ST.update_assignment, legacy.id, self.body(self.yb_worker, "P-AUEG-W1", date(2026, 10, 1), date(2026, 10, 31),
                                                                    status="completed"), self.admin, self.db)
        self.assertEqual(self.codes(d), {"aueg_employer"})

    def test_a_contract_that_breaks_a_completed_placement_is_409(self):
        # Rita worked October on the AÜG package (Rental 579, lawful); a backdated Yuan Bo contract from 15.10. would make
        # 15.–31.10. AÜG with a Yuan Bo employee — the completed placement counts like a running one
        done = self.place(self.r_worker, "P-AUEG-W1", date(2026, 10, 1), date(2026, 10, 31), status="completed")
        d = self.refused(lambda: self.contract(self.r_worker, date(2026, 10, 15), self.yb, employer_change=True), status=409)
        self.assertEqual(d["code"], "placement_conflict")
        self.assertEqual(d["assignment_ids"], [done["id"]])
        self.assertIn("aueg_employer", {b["code"] for b in d["blockers"]})
        old = self.db.scalar(select(EmployeeContract).where(EmployeeContract.contract_no == "AV-R1"))
        self.assertEqual((old.status, old.end_date), ("active", None))

    def test_the_violation_report_lists_overlaps_with_completed_placements(self):
        done = WorkAssignment(employee_id=self.yb_worker.id, work_package_id=self.p["P-WV-W3"].id, warehouse_code="W3",
                              effective_from=date(2026, 10, 1), effective_until=date(2026, 10, 31), status="completed")
        live = WorkAssignment(employee_id=self.yb_worker.id, work_package_id=self.p["P-WV-W3"].id, warehouse_code="W3",
                              effective_from=date(2026, 10, 20), status="active")
        self.db.add_all([done, live])
        self.db.commit()
        rows = {r["assignment_id"]: r for r in ST.placement_violations(False, self.hr, self.db)["placements"]}
        self.assertEqual({c["code"] for c in rows[live.id]["reasons"]}, {"overlap_same_package"})
        self.assertNotIn(done.id, rows)
        rows = {r["assignment_id"]: r for r in ST.placement_violations(True, self.hr, self.db)["placements"]}
        self.assertEqual({c["code"] for c in rows[done.id]["reasons"]}, {"overlap_same_package"})


class ClientContractAndPackageEdits(StaffingRulesFixture):
    """B2-P3：甲方合同改签约公司、工作包换到另一份合同 / 另一个现场，驻场还在 → 409 写明驻场号，什么都不改。"""

    def contract_body(self, k, **kw):
        data = dict(contract_no=k.contract_no, entity_id=k.entity_id, customer_id=k.customer_id, title=k.title,
                    delivery_model=k.delivery_model, effective_from=k.effective_from, status="active")
        data.update(kw)
        return DL.ContractIn(**data)

    def package_body(self, p, **kw):
        data = dict(package_no=p.package_no, customer_contract_id=p.customer_contract_id, warehouse_code=p.warehouse_code,
                    name=p.name, delivery_model=p.delivery_model, effective_from=p.effective_from, status="active")
        data.update(kw)
        return DL.WorkPackageIn(**data)

    def test_changing_the_signing_company_under_a_running_placement_is_409_and_unchanged(self):
        a = self.place(self.yb_worker, "P-WV-W3")
        self.cdw.roles = '["dienstvertrag", "werkvertrag"]'
        self.db.commit()
        k = self.k["K-WV-YB"]
        d = self.refused(DL.update_contract, k.id, self.contract_body(k, entity_id=self.cdw.id), self.admin, self.db, status=409)
        self.assertEqual(d["code"], "placement_conflict")
        self.assertEqual(d["assignment_ids"], [a["id"]])
        self.assertIn(f"驻场 #{a['id']}", d["message"])
        self.assertIn("employer_not_contract_company", {b["code"] for b in d["blockers"]})
        self.db.rollback()
        self.assertEqual(self.db.get(CustomerContract, k.id).entity_id, self.yb.id)
        # an edit that changes nothing for the people placed goes through
        out = DL.update_contract(k.id, self.contract_body(k, notes="Rahmenvertrag 2026"), self.admin, self.db)
        self.assertEqual(out["notes"], "Rahmenvertrag 2026")

    def test_a_completed_placement_also_blocks_the_company_change(self):
        a = self.place(self.yb_worker, "P-WV-W3", date(2026, 10, 1), date(2026, 10, 31), status="completed")
        self.cdw.roles = '["dienstvertrag", "werkvertrag"]'
        self.db.commit()
        k = self.k["K-WV-YB"]
        d = self.refused(DL.update_contract, k.id, self.contract_body(k, entity_id=self.cdw.id), self.admin, self.db, status=409)
        self.assertEqual(d["assignment_ids"], [a["id"]])

    def test_moving_a_package_to_another_companys_contract_is_409(self):
        self.cdw.roles = '["dienstvertrag", "werkvertrag"]'
        other = CustomerContract(contract_no="K-WV-CDW", customer_id=self.temu.id, title="K-WV-CDW", delivery_model="werkvertrag",
                                 entity_id=self.cdw.id, effective_from=date(2026, 1, 1), status="active")
        self.db.add(other)
        self.db.commit()
        a = self.place(self.yb_worker, "P-WV-W3")
        p = self.p["P-WV-W3"]
        d = self.refused(DL.update_work_package, p.id, self.package_body(p, customer_contract_id=other.id), self.admin, self.db,
                         status=409)
        self.assertEqual(d["assignment_ids"], [a["id"]])
        self.db.rollback()
        self.assertEqual(self.db.get(WorkPackage, p.id).customer_contract_id, self.k["K-WV-YB"].id)

    def test_moving_a_package_to_the_client_of_an_aueg_placement_is_409(self):
        # Rita: AÜG at W2 (Amazon) and, lent to Yuan Bo, Werkvertrag at W3 (TEMU). Moving the W3 package to Yuan Bo's Amazon
        # Werkvertrag would overlap her AÜG placement with another placement at the same client (K2)
        self.db.add(CustomerWarehouseLink(customer_id=self.amazon.id, warehouse_code="W3"))
        self.db.commit()
        self.place(self.r_worker, "P-AUEG-W2")
        self.lease(self.r_worker, self.r579, self.yb)
        w = self.place(self.r_worker, "P-WV-W3")
        p = self.p["P-WV-W3"]
        d = self.refused(DL.update_work_package, p.id, self.package_body(p, customer_contract_id=self.k["K-WV-YB-AMZ"].id),
                         self.admin, self.db, status=409)
        self.assertIn("overlap_aueg_same_client", {b["code"] for b in d["blockers"]})
        self.assertIn(w["id"], d["assignment_ids"])
        self.db.rollback()
        self.assertEqual((self.db.get(WorkPackage, p.id).customer_id, self.db.get(WorkPackage, p.id).customer_contract_id),
                         (self.temu.id, self.k["K-WV-YB"].id))
        # renaming it is fine
        DL.update_work_package(p.id, self.package_body(p, name="Outbound Essen"), self.admin, self.db)

    def test_moving_a_package_to_another_site_under_placements_is_409_not_500(self):
        # the placement keeps the package's site (on PostgreSQL a foreign key): never an unhandled database error
        self.place(self.yb_worker, "P-WV-W3")
        self.db.add(CustomerWarehouseLink(customer_id=self.temu.id, warehouse_code="W2"))
        self.db.commit()
        p = self.p["P-WV-W3"]
        with mock.patch("backend.services.may_work.added_problems",
                        side_effect=IntegrityError("UPDATE work_packages", {}, Exception("fk_work_assignment_package_warehouse"))):
            d = self.refused(DL.update_work_package, p.id, self.package_body(p, warehouse_code="W2"), self.admin, self.db,
                             status=409)
        self.assertIn("驻场", d)
        self.db.rollback()
        self.assertEqual(self.db.get(WorkPackage, p.id).warehouse_code, "W3")


class BackdatedContractOverAnEndedOne(StaffingRulesFixture):
    """B2-P5：另一家公司的合同倒签进一份已经结束 / 已被修订的合同的日期：没有确认 → 409（换公司确认），什么都不改。
    F-P5（第三轮）改了确认后的结果：以前确认了也是 409「先更正旧合同的结束日」（已结束的合同在别处改不了，是死路）；现在
    确认换公司会一并更正旧合同（D−1 结束，或作废），细节见 test_p0r3_staffing_lane.EmployerChangeOverAnEndedContract。"""

    def test_backdated_cdw_contract_inside_an_ended_yuan_bo_contract(self):
        old = self.db.scalar(select(EmployeeContract).where(EmployeeContract.employee_id == self.yb_worker.id))
        old.status, old.end_date = "ended", date(2026, 10, 31)
        self.db.commit()
        d = self.refused(lambda: self.contract(self.yb_worker, date(2026, 10, 15), self.cdw), status=409)
        self.assertEqual(d["code"], "employer_change_required")
        self.assertIn("已经结束", d["message"])
        self.assertEqual([c["contract_no"] for c in d["contracts"]], ["AV-Y1"])
        self.db.rollback()
        rows = self.db.scalars(select(EmployeeContract).where(EmployeeContract.employee_id == self.yb_worker.id)).all()
        self.assertEqual([(c.contract_no, c.status, c.end_date) for c in rows], [("AV-Y1", "ended", date(2026, 10, 31))])
        # confirmed (F-P5): the ended contract now ends the day before the new one
        self.contract(self.yb_worker, date(2026, 10, 15), self.cdw, employer_change=True)
        self.db.refresh(old)
        self.assertEqual((old.status, old.end_date), ("ended", date(2026, 10, 14)))

    def test_an_amended_version_that_still_covers_the_days(self):
        # a transfer revision from 01.06.: the first version (amended) covers 01.01.–31.05.; a CDW contract from 01.03.
        # cancels the revision and (F-P5) shortens the first version to 28.02., so nothing of March to May stays with Yuan Bo
        old = self.db.scalar(select(EmployeeContract).where(EmployeeContract.employee_id == self.yb_worker.id))
        old.status, old.end_date = "amended", date(2026, 5, 31)
        rev = EmployeeContract(employee_id=self.yb_worker.id, contract_no="AV-Y1-S1", parent_id=old.id, contract_type="unbefristet",
                               start_date=date(2026, 6, 1), hourly_rate=16.0, status="active", employer_entity_id=self.yb.id)
        self.db.add(rev)
        self.db.commit()
        d = self.refused(lambda: self.contract(self.yb_worker, date(2026, 3, 1), self.cdw), status=409)
        self.assertEqual(d["code"], "employer_change_required")
        self.assertIn("已被修订", d["message"])
        self.db.rollback()
        self.contract(self.yb_worker, date(2026, 3, 1), self.cdw, employer_change=True)
        self.db.refresh(old)
        self.db.refresh(rev)
        self.assertEqual((old.status, old.end_date), ("amended", date(2026, 2, 28)))
        self.assertEqual(rev.status, "cancelled")


class NoContractDays(StaffingRulesFixture):
    """B2-P6：有劳动合同记录的人，没有合同的那几天不能派驻（no_contract_on_day）；一份合同都没有的老档案照旧按档案上的公司。"""

    def fixed_term(self, emp, end):
        c = self.db.scalar(select(EmployeeContract).where(EmployeeContract.employee_id == emp.id))
        c.contract_type, c.end_date = "befristet", end
        self.db.commit()
        return c

    def test_aueg_placement_past_the_end_of_a_fixed_term_contract_is_422(self):
        self.fixed_term(self.r_worker, date(2026, 11, 30))
        d = self.refused(self.place, self.r_worker, "P-AUEG-W1", date(2026, 11, 9), None)
        self.assertEqual(self.codes(d), {"no_contract_on_day"})
        self.assertEqual(d["blockers"][0]["date"], "2026-12-01")
        self.assertIn("01.12.2026 起没有劳动合同：先签续约合同", d["message"])
        self.assertIn("AV-R1", d["message"])
        # up to the last contract day it is fine
        self.place(self.r_worker, "P-AUEG-W1", date(2026, 11, 9), date(2026, 11, 30))

    def test_werkvertrag_placement_past_the_contract_end_is_422(self):
        self.fixed_term(self.yb_worker, date(2026, 11, 30))
        d = self.refused(self.place, self.yb_worker, "P-WV-W3", date(2026, 11, 9), date(2026, 12, 31))
        self.assertEqual(self.codes(d), {"no_contract_on_day"})
        self.assertEqual(d["blockers"][0]["date"], "2026-12-01")

    def test_a_placement_before_the_first_contract_starts_is_422(self):
        new = self.person("N1", "Nina", self.r579, start=date(2026, 12, 1))
        d = self.refused(self.place, new, "P-AUEG-W1", date(2026, 11, 20), None)
        self.assertEqual(self.codes(d), {"no_contract_on_day"})
        self.assertEqual(d["blockers"][0]["date"], "2026-11-20")
        self.place(new, "P-AUEG-W1", date(2026, 12, 1), None)

    def test_a_legacy_person_without_any_contract_keeps_the_record_company(self):
        for c in self.db.scalars(select(EmployeeContract).where(EmployeeContract.employee_id == self.r_worker.id)).all():
            self.db.delete(c)
        self.db.commit()
        self.place(self.r_worker, "P-AUEG-W1", date(2026, 11, 9), None)

    def test_a_renewal_that_closes_part_of_the_gap_is_not_refused(self):
        # legacy: an open AÜG placement past the end of a fixed-term contract (30.11.); the renewal to 31.05.2027 leaves a
        # gap from 01.06.2027 — days that had no contract before either, so the renewal goes through
        self.fixed_term(self.r_worker, date(2026, 11, 30))
        legacy = WorkAssignment(employee_id=self.r_worker.id, work_package_id=self.p["P-AUEG-W1"].id, warehouse_code="W1",
                                effective_from=date(2026, 11, 9), status="planned")
        self.db.add(legacy)
        self.db.commit()
        self.contract(self.r_worker, date(2026, 12, 1), self.r579, contract_type="befristet", end_date=date(2027, 5, 31))
        rows = {r["assignment_id"]: r for r in ST.placement_violations(False, self.hr, self.db)["placements"]}
        self.assertEqual([(c["code"], c["date"]) for c in rows[legacy.id]["reasons"]], [("no_contract_on_day", "2027-06-01")])
        # a revision that ends the renewal earlier takes days that had a contract: 409
        renewal = self.db.scalar(select(EmployeeContract).where(EmployeeContract.employee_id == self.r_worker.id,
                                                                EmployeeContract.status == "active"))
        d = self.refused(PR.amend_contract, renewal.id, PR.AmendIn(effective_date=date(2026, 12, 1), change_summary="kürzer",
                                                                     end_date=date(2027, 2, 28)), self.admin, self.db, status=409)
        self.assertEqual({b["code"] for b in d["blockers"]}, {"no_contract_on_day"})

    def test_the_first_contract_of_a_legacy_person_is_recorded_and_the_gap_is_reported(self):
        for c in self.db.scalars(select(EmployeeContract).where(EmployeeContract.employee_id == self.r_worker.id)).all():
            self.db.delete(c)
        self.db.commit()
        a = self.place(self.r_worker, "P-AUEG-W1", date(2026, 10, 1), None)     # record fallback: Rental 579
        self.contract(self.r_worker, date(2026, 11, 1), self.r579)
        rows = {r["assignment_id"]: r for r in ST.placement_violations(False, self.hr, self.db)["placements"]}
        self.assertEqual([(c["code"], c["date"]) for c in rows[a["id"]]["reasons"]], [("no_contract_on_day", "2026-10-01")])

    def test_a_revision_ending_the_contract_inside_an_open_placement_is_409(self):
        # the record says Rental 579 too: before B2-P6 the days after the end counted as employed by the record company
        a = self.place(self.r_worker, "P-AUEG-W1", date(2026, 11, 9), None)
        c = self.db.scalar(select(EmployeeContract).where(EmployeeContract.employee_id == self.r_worker.id))
        d = self.refused(PR.amend_contract, c.id, PR.AmendIn(effective_date=date(2026, 11, 9), change_summary="befristet",
                                                               end_date=date(2026, 12, 31)), self.admin, self.db, status=409)
        self.assertEqual(d["assignment_ids"], [a["id"]])
        self.assertEqual({b["code"] for b in d["blockers"]}, {"no_contract_on_day"})
        self.db.rollback()
        self.db.refresh(c)
        self.assertEqual((c.status, c.end_date), ("active", None))


class TransferRevisionPath(StaffingRulesFixture):
    """0.3 第五条合同路径：调动审批生成的合同修订（staff_changes._amend_contract）也按改动前后比较，新违规 → 409。"""

    def setUp(self):
        super().setUp()
        mock.patch("backend.routers.staff_changes.business_date", return_value=TODAY).start()
        # legacy data: an open Yuan Bo contract and, on top of it, a fixed-term Rental 579 contract (status ended) for
        # 15.10.–31.12. — on those days the later start wins, so Ella is a Rental 579 employee and lawfully on the AÜG package
        self.ella = self.person("E1", "Ella", self.yb)
        self.db.add(EmployeeContract(employee_id=self.ella.id, contract_no="AV-E1-R", contract_type="befristet",
                                     start_date=date(2026, 10, 15), end_date=date(2026, 12, 31), hourly_rate=16.0, status="ended",
                                     employer_entity_id=self.r579.id))
        self.ella.primary_warehouse = "W1"
        self.db.commit()
        self.placement = self.place(self.ella, "P-AUEG-W1", date(2026, 11, 9), date(2026, 12, 31))

    def request(self, status="pending"):
        row = StaffChangeRequest(employee_id=self.ella.id, change_type="warehouse_transfer", effective_date=TODAY,
                                 from_value="W1", to_value="W3", reason="Umzug nach Essen", status=status,
                                 requested_by_user_id=self.mgr.id, requested_by_name="Mgr")
        self.db.add(row)
        self.db.commit()
        return row

    def test_a_transfer_revision_that_makes_the_aueg_placement_a_yuan_bo_one_is_409(self):
        # the revision of the open Yuan Bo contract starts 02.11. and then wins over the Rental 579 contract (15.10.)
        row = self.request()
        d = self.refused(SC.decide_staff_change, row.id, SC.StaffChangeDecisionIn(decision="approved"), self.hr, self.db,
                         status=409)
        self.assertEqual(d["code"], "placement_conflict")
        self.assertEqual(d["assignment_ids"], [self.placement["id"]])
        self.assertIn("aueg_employer", {b["code"] for b in d["blockers"]})
        self.db.rollback()
        y = self.db.scalar(select(EmployeeContract).where(EmployeeContract.contract_no == "AV-E1"))
        self.assertEqual((y.status, y.end_date), ("active", None))
        self.assertEqual(self.db.get(StaffChangeRequest, row.id).status, "pending")
        self.assertEqual(self.db.scalar(select(EmployeeContract.id).where(EmployeeContract.parent_id == y.id)), None)

    def test_the_scheduled_job_puts_it_back_to_pending_with_a_readable_reason(self):
        row = self.request(status="scheduled")
        SC.apply_due_staff_changes(self.db)
        row = self.db.get(StaffChangeRequest, row.id)
        self.assertEqual(row.status, "pending")
        self.assertIn("定时生效失败", row.decision_note)
        self.assertIn(f"驻场 #{self.placement['id']}", row.decision_note)
        self.assertNotIn("'code'", row.decision_note)
        self.assertEqual(self.db.get(Employee, self.ella.id).primary_warehouse, "W1")

    def test_a_transfer_that_breaks_nothing_still_goes_through(self):
        ST.update_assignment(self.placement["id"], self.body(self.ella, "P-AUEG-W1", date(2026, 11, 9), date(2026, 11, 9),
                                                             status="cancelled"), self.admin, self.db)
        row = self.request()
        out = SC.decide_staff_change(row.id, SC.StaffChangeDecisionIn(decision="approved"), self.hr, self.db)
        self.assertEqual(out["status"], "executed")
        self.assertEqual(self.db.get(Employee, self.ella.id).primary_warehouse, "W3")


if __name__ == "__main__":
    unittest.main()
