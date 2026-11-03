"""实施总计划阶段 0 第二批，驻场这条线：
0.3 派遣和雇主的硬规则（may_work 的第一刀，四个入口：驻场 POST / PUT、合同新建、合同修订）、现有驻场违规清单、
    max_assignment_months 超过 18 要存劳资协议 / 企业协议文件；
0.4 集团内一人一天一个雇主（重叠的另一家公司合同 409，employer_change 确认后 D−1 结束并生成换公司清单）；
0.6 第 2 步 驻场重叠按 K2。
每条验收一个测试；在 HEAD 上这些测试都不通过（规则还不存在）。"""
import asyncio
import io
import unittest
from datetime import date
from unittest import mock

from fastapi import HTTPException, UploadFile
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.domain import (CustomerContract, CustomerWarehouseLink, IntraGroupLeasingAgreement,
                                   IntraGroupLeasingNomination, WorkAssignment, WorkPackage)
from backend.models.employee import Employee
from backend.models.finance import Customer
from backend.models.group import LegalEntity
from backend.models.hr_management import AuegComplianceRule, EmployeeOnboardingTask, MinimumWageRule
from backend.models.personnel import EmployeeContract
from backend.models.supplier import Supplier
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.routers import hr_management as HM
from backend.routers import personnel as PR
from backend.routers import staffing as ST
from backend.services import may_work

TODAY = date(2026, 11, 2)


class StaffingRulesFixture(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        db = self.db = sessionmaker(bind=self.engine)()
        self.clock = [mock.patch(t, return_value=TODAY).start() for t in (
            "backend.services.access.business_date", "backend.routers.personnel.business_date",
            "backend.routers.staffing.business_date")]
        mock.patch("backend.services.wms_sso.revoke_lost").start()
        self.admin = User(username="adm", password_hash="x", display_name="Admin", role="admin")
        self.hr = User(username="hr", password_hash="x", display_name="HR", role="hr")
        self.mgr = User(username="mgr", password_hash="x", display_name="Mgr", role="mgr")
        self.yb = LegalEntity(code="YUANBO", name="Yuan Bo GmbH", short_name="Yuan Bo", roles='["werkvertrag"]', status="active")
        self.r579 = LegalEntity(code="RENTAL579", name="Rental 579 GmbH", short_name="Rental 579", roles='["aueg", "rental"]',
                                aueg_permit_no="AÜG-1", aueg_permit_unlimited=True, status="active")
        self.cdw = LegalEntity(code="CDW", name="CDW Projekt GmbH", short_name="CDW", roles='["dienstvertrag"]', status="active")
        self.amazon, self.temu = Customer(name="Amazon DE"), Customer(name="TEMU")
        self.supplier = Supplier(code="S1", name="Personal Partner", status="active")
        db.add_all([self.admin, self.hr, self.mgr, self.yb, self.r579, self.cdw, self.amazon, self.temu, self.supplier,
                    Warehouse(code="W1", name="DTM2"), Warehouse(code="W2", name="DUS4"), Warehouse(code="W3", name="Essen"),
                    MinimumWageRule(scope="DE_GENERAL", hourly_rate=13.90, effective_from=date(2026, 1, 1))])
        db.flush()
        # W1 is shared by Amazon and TEMU (one site, two clients); W2 Amazon; W3 TEMU
        db.add_all([CustomerWarehouseLink(customer_id=self.amazon.id, warehouse_code="W1"),
                    CustomerWarehouseLink(customer_id=self.amazon.id, warehouse_code="W2"),
                    CustomerWarehouseLink(customer_id=self.temu.id, warehouse_code="W1"),
                    CustomerWarehouseLink(customer_id=self.temu.id, warehouse_code="W3")])
        self.k = {}
        for no, customer, model, entity in (("K-AUEG", self.amazon, "aueg", self.r579), ("K-AUEG-NONE", self.amazon, "aueg", None),
                                            ("K-AUEG-YB", self.amazon, "aueg", self.yb), ("K-WV-YB", self.temu, "werkvertrag", self.yb),
                                            ("K-WV-YB-AMZ", self.amazon, "werkvertrag", self.yb),
                                            ("K-DV-CDW", self.temu, "dienstvertrag", self.cdw)):
            self.k[no] = CustomerContract(contract_no=no, customer_id=customer.id, title=no, delivery_model=model,
                                          entity_id=entity.id if entity else None, effective_from=date(2026, 1, 1), status="active")
        db.add_all(self.k.values())
        db.flush()
        self.p = {}
        for no, contract, wh in (("P-AUEG-W1", "K-AUEG", "W1"), ("P-AUEG-W2", "K-AUEG", "W2"), ("P-AUEG-NONE", "K-AUEG-NONE", "W1"),
                                 ("P-AUEG-YB", "K-AUEG-YB", "W1"), ("P-WV-W1", "K-WV-YB", "W1"), ("P-WV-W3", "K-WV-YB", "W3"),
                                 ("P-WV-AMZ-W2", "K-WV-YB-AMZ", "W2"), ("P-DV-W3", "K-DV-CDW", "W3")):
            k = self.k[contract]
            self.p[no] = WorkPackage(package_no=no, customer_contract_id=k.id, customer_id=k.customer_id, warehouse_code=wh,
                                     name=no, delivery_model=k.delivery_model, effective_from=date(2026, 1, 1), status="active")
        db.add_all(self.p.values())
        db.flush()
        self.yb_worker = self.person("Y1", "Yuan Li", self.yb)
        self.r_worker = self.person("R1", "Rita", self.r579)
        self.sup_worker = Employee(emp_no="S-1", name="Sven", status="active", source_type="supplier", supplier_id=self.supplier.id)
        db.add(self.sup_worker)
        db.commit()

    def tearDown(self):
        mock.patch.stopall()
        self.db.close()
        self.engine.dispose()

    # ── helpers ──
    def person(self, emp_no, name, employer, contract_type="unbefristet", start=date(2026, 1, 1)):
        emp = Employee(emp_no=emp_no, name=name, status="active", source_type="own", hourly_rate=16.0, entity_id=employer.id,
                       join_date=start)
        self.db.add(emp)
        self.db.flush()
        self.db.add(EmployeeContract(employee_id=emp.id, contract_no=f"AV-{emp_no}", contract_type=contract_type,
                                     start_date=start, hourly_rate=16.0, status="active", employer_entity_id=employer.id,
                                     signed_date=start))
        self.db.flush()
        return emp

    def body(self, emp, package, start=date(2026, 11, 9), end=None, **kw):
        kw.setdefault("employer_type", "subcontractor" if emp.source_type == "supplier" else "our_company")
        if kw["employer_type"] == "subcontractor":
            kw.setdefault("supplier_id", emp.supplier_id)
        return ST.AssignmentIn(employee_id=emp.id, work_package_id=self.p[package].id, effective_from=start, effective_until=end,
                               status=kw.pop("status", "planned"), **kw)

    def place(self, emp, package, start=date(2026, 11, 9), end=None, **kw):
        return ST.create_assignment(self.body(emp, package, start, end, **kw), self.admin, self.db)

    def refused(self, fn, *args, status=422):
        with self.assertRaises(HTTPException) as cm:
            fn(*args)
        self.assertEqual(cm.exception.status_code, status, cm.exception.detail)
        return cm.exception.detail

    def codes(self, detail):
        return {b["code"] for b in detail["blockers"]}

    def lease(self, emp, lender, borrower, start=date(2026, 11, 1), signed=date(2026, 10, 20), named=date(2026, 10, 25)):
        a = ST.create_leasing_agreement(ST.LeasingAgreementIn(lender_entity_id=lender.id, borrower_entity_id=borrower.id,
                                                              valid_from=start, signed_on=signed), self.hr, self.db)
        out = ST.create_leasing_nomination(a["id"], ST.LeasingNominationIn(employee_id=emp.id, valid_from=start, named_on=named),
                                           self.hr, self.db)
        return out

    def contract(self, emp, start, employer, **kw):
        body = PR.ContractIn(contract_type=kw.pop("contract_type", "unbefristet"), start_date=start, hourly_rate=16.0,
                             weekly_hours=40, workdays_per_week=5, employer_entity_id=employer.id, status="active", **kw)
        return PR.create_contract(emp.id, body, self.admin, self.db)


class AuegAndEmployerRules(StaffingRulesFixture):
    """0.3 验收：B:0.2 的整组测试，分别调驻场 POST / PUT。"""

    def test_aueg_package_whose_contract_names_no_company_is_422(self):
        d = self.refused(self.place, self.r_worker, "P-AUEG-NONE")
        self.assertEqual(self.codes(d), {"aueg_contract_company_missing"})
        self.assertIn("没有写签约公司", d["message"])
        # PUT: an existing placement moved onto that package is refused the same way
        a = self.place(self.r_worker, "P-AUEG-W1")
        d = self.refused(ST.update_assignment, a["id"], self.body(self.r_worker, "P-AUEG-NONE"), self.admin, self.db)
        self.assertEqual(self.codes(d), {"aueg_contract_company_missing"})

    def test_aueg_package_signed_by_yuan_bo_is_422(self):
        d = self.refused(self.place, self.r_worker, "P-AUEG-YB")
        self.assertEqual(self.codes(d), {"aueg_contract_company_not_agency"})
        self.assertIn("Yuan Bo 不是派遣公司", d["message"])

    def test_permit_expiring_during_the_placement_is_422_with_the_date(self):
        self.r579.aueg_permit_unlimited, self.r579.aueg_permit_until = False, date(2026, 12, 15)
        self.db.commit()
        d = self.refused(self.place, self.r_worker, "P-AUEG-W1", date(2026, 11, 9), date(2027, 1, 31))
        self.assertEqual(self.codes(d), {"aueg_permit"})
        self.assertEqual(d["blockers"][0]["date"], "2026-12-16")
        self.assertIn("15.12.2026", d["message"])
        self.assertIn("16.12.2026", d["message"])
        # open-ended is refused too; ending on the last permit day is fine
        self.refused(self.place, self.r_worker, "P-AUEG-W1", date(2026, 11, 9), None)
        self.place(self.r_worker, "P-AUEG-W1", date(2026, 11, 9), date(2026, 12, 15))

    def test_put_extending_a_placement_past_the_permit_is_422(self):
        self.r579.aueg_permit_unlimited, self.r579.aueg_permit_until = False, date(2026, 12, 15)
        self.db.commit()
        a = self.place(self.r_worker, "P-AUEG-W1", date(2026, 11, 9), date(2026, 11, 30))
        d = self.refused(ST.update_assignment, a["id"], self.body(self.r_worker, "P-AUEG-W1", date(2026, 11, 9), date(2027, 1, 31)),
                         self.admin, self.db)
        self.assertEqual(self.codes(d), {"aueg_permit"})
        self.assertEqual(self.db.get(WorkAssignment, a["id"]).effective_until, date(2026, 11, 30))

    def test_supplier_person_on_an_aueg_package_is_422(self):
        d = self.refused(self.place, self.sup_worker, "P-AUEG-W1")
        self.assertIn("aueg_supplier_person", self.codes(d))
        self.assertIn("连环派遣", d["message"])

    def test_yuan_bo_employee_on_a_rental579_aueg_package_is_422(self):
        d = self.refused(self.place, self.yb_worker, "P-AUEG-W1")
        self.assertEqual(self.codes(d), {"aueg_employer"})
        self.assertIn("雇主是 Yuan Bo，不是 Rental 579", d["message"])
        self.assertEqual(d["blockers"][0]["date"], "2026-11-09")

    def test_training_contract_person_on_an_aueg_package_is_422(self):
        apprentice = self.person("A1", "Azubi", self.r579, contract_type="ausbildung")
        d = self.refused(self.place, apprentice, "P-AUEG-W1")
        self.assertIn("§ 14 BBiG", d if isinstance(d, str) else d["message"])
        # an internship (types the contract list does not offer yet) is caught by may_work itself
        intern = self.person("I1", "Praktikant", self.r579, contract_type="praktikum_pflicht")
        d = self.refused(self.place, intern, "P-AUEG-W1")
        self.assertEqual(self.codes(d), {"aueg_training"})

    def test_yuan_bo_employee_on_a_cdw_service_package_without_intragroup_aueg_is_422(self):
        d = self.refused(self.place, self.yb_worker, "P-DV-W3")
        self.assertEqual(self.codes(d), {"employer_not_contract_company"})
        self.assertIn("这个服务工作包属于 CDW", d["message"])
        self.assertIn("Rental 579 集团内派遣", d["message"])

    def test_rental579_employee_lent_by_intragroup_aueg_to_yuan_bo_passes_the_werkvertrag_package(self):
        # without an AÜV: refused, and the text says what is missing
        d = self.refused(self.place, self.r_worker, "P-WV-W3")
        self.assertIn("集团内派遣合同", d["message"])
        self.lease(self.r_worker, self.r579, self.yb)
        out = self.place(self.r_worker, "P-WV-W3")
        self.assertEqual(self.db.get(WorkAssignment, out["id"]).status, "planned")
        # the AÜV names the person only from 01.11.2026: a placement from October is refused from its first day
        d = self.refused(self.place, self.r_worker, "P-WV-AMZ-W2", date(2026, 10, 1), date(2026, 10, 31))
        self.assertEqual(d["blockers"][0]["date"], "2026-10-01")

    def test_lending_needs_a_named_person(self):
        ST.create_leasing_agreement(ST.LeasingAgreementIn(lender_entity_id=self.r579.id, borrower_entity_id=self.yb.id,
                                                          valid_from=date(2026, 11, 1), signed_on=date(2026, 10, 20)), self.hr, self.db)
        d = self.refused(self.place, self.r_worker, "P-WV-W3")       # an AÜV, but nobody named on it
        self.assertEqual(self.codes(d), {"employer_not_contract_company"})

    def test_rental579_employee_on_the_aueg_package_passes(self):
        out = self.place(self.r_worker, "P-AUEG-W1")
        self.assertEqual(out["warnings"], [])

    def test_own_company_employee_on_own_werkvertrag_package_passes(self):
        self.place(self.yb_worker, "P-WV-W3")

    def test_shortening_a_legacy_violation_is_allowed_extending_it_is_not(self):
        legacy = WorkAssignment(employee_id=self.yb_worker.id, work_package_id=self.p["P-AUEG-W1"].id, warehouse_code="W1",
                                effective_from=date(2026, 10, 1), effective_until=date(2026, 12, 31), status="planned")
        self.db.add(legacy)
        self.db.commit()
        ST.update_assignment(legacy.id, self.body(self.yb_worker, "P-AUEG-W1", date(2026, 10, 1), date(2026, 11, 30)),
                             self.admin, self.db)
        self.assertEqual(self.db.get(WorkAssignment, legacy.id).effective_until, date(2026, 11, 30))
        self.refused(ST.update_assignment, legacy.id, self.body(self.yb_worker, "P-AUEG-W1", date(2026, 10, 1), date(2027, 1, 31)),
                     self.admin, self.db)
        # ending it is always possible
        ST.update_assignment(legacy.id, self.body(self.yb_worker, "P-AUEG-W1", date(2026, 10, 1), date(2026, 11, 1),
                                                  status="completed"), self.admin, self.db)


class ContractEntryPoints(StaffingRulesFixture):
    """0.3：合同新建、合同修订也是入口；0.4：集团内一人一天一个雇主。"""

    def aueg_placement(self):
        return self.place(self.r_worker, "P-AUEG-W1", date(2026, 11, 1), None, status="planned")

    def test_aueg_placement_running_a_yuan_bo_contract_is_409_naming_the_placement(self):
        a = self.aueg_placement()
        old = self.db.scalar(select(EmployeeContract).where(EmployeeContract.employee_id == self.r_worker.id))
        # without the confirmation: the 0.4 text, and it names the placement too
        d = self.refused(self.contract, self.r_worker, date(2026, 12, 1), self.yb, status=409)
        self.assertEqual(d["code"], "employer_change_required")
        self.assertIn(f"驻场 #{a['id']}", d["message"])
        # with the confirmation: still 409, the placement would be AÜG with a Yuan Bo employee
        d = self.refused(lambda: self.contract(self.r_worker, date(2026, 12, 1), self.yb, employer_change=True), status=409)
        self.assertEqual(d["code"], "placement_conflict")
        self.assertEqual(d["assignment_ids"], [a["id"]])
        self.assertIn("aueg_employer", {b["code"] for b in d["blockers"]})
        self.db.refresh(old)
        self.assertEqual((old.status, old.end_date), ("active", None))
        self.assertEqual(self.db.scalar(select(EmployeeContract.id).where(EmployeeContract.employer_entity_id == self.yb.id,
                                                                          EmployeeContract.employee_id == self.r_worker.id)), None)

    def test_a_training_contract_for_a_person_on_an_aueg_placement_is_409(self):
        self.aueg_placement()
        body = PR.ContractIn(contract_type="ausbildung", start_date=date(2026, 12, 1), end_date=date(2029, 11, 30), weekly_hours=40,
                             workdays_per_week=5, employer_entity_id=self.r579.id, training_occupation="Fachkraft für Lagerlogistik",
                             training_months=36, allowance_by_year=[1100, 1200, 1300], school_days_per_week=1.5,
                             trainer_username="adm", trainer_aevo=True, signed_date=date(2026, 11, 1), status="active")
        # the BBiG checks of the training contract itself are covered in test_ausbildung
        with mock.patch("backend.services.ausbildung.check_contract", return_value=([], {"allowance_by_year": "[1100, 1200, 1300]"})):
            d = self.refused(PR.create_contract, self.r_worker.id, body, self.admin, self.db, status=409)
        self.assertIn("aueg_training", {b["code"] for b in d["blockers"]})

    def test_a_revision_ending_the_rental579_contract_inside_an_aueg_placement_is_409(self):
        # signed ahead: the record still says Yuan Bo until the Rental 579 contract starts on 16.11.
        mover = self.person("M1", "Mo", self.yb)
        self.contract(mover, date(2026, 11, 16), self.r579, employer_change=True)
        r579_contract = self.db.scalar(select(EmployeeContract).where(EmployeeContract.employee_id == mover.id,
                                                                      EmployeeContract.employer_entity_id == self.r579.id))
        a = self.place(mover, "P-AUEG-W1", date(2026, 11, 16), None)
        d = self.refused(PR.amend_contract, r579_contract.id,
                         PR.AmendIn(effective_date=date(2026, 11, 16), change_summary="befristet bis 30.11.", end_date=date(2026, 11, 30)),
                         self.admin, self.db, status=409)
        self.assertEqual(d["assignment_ids"], [a["id"]])
        self.assertEqual(d["blockers"][0]["date"], "2026-12-01")
        self.db.refresh(r579_contract)
        self.assertEqual((r579_contract.status, r579_contract.end_date), ("active", None))
        # a revision that changes nothing for the placement goes through
        PR.amend_contract(r579_contract.id, PR.AmendIn(effective_date=date(2026, 11, 16), change_summary="Position",
                                                       position="Kommissionierer"), self.admin, self.db)

    def test_overlapping_cdw_contract_without_confirmation_is_409_and_yuan_bo_unchanged(self):
        old = self.db.scalar(select(EmployeeContract).where(EmployeeContract.employee_id == self.yb_worker.id))
        d = self.refused(self.contract, self.yb_worker, date(2026, 12, 1), self.cdw, status=409)
        self.assertEqual(d["code"], "employer_change_required")
        self.assertIn("要在另一家公司干活走 Rental 579 集团内派遣；要换公司请确认", d["message"])
        self.db.refresh(old)
        self.assertEqual((old.status, old.end_date), ("active", None))
        self.assertEqual(self.db.scalar(select(EmployeeContract.id).where(EmployeeContract.employer_entity_id == self.cdw.id)), None)
        self.assertEqual(self.db.scalar(select(EmployeeOnboardingTask.id)), None)

    def test_confirmed_employer_change_ends_yuan_bo_on_d_minus_1_and_creates_the_checklist(self):
        old = self.db.scalar(select(EmployeeContract).where(EmployeeContract.employee_id == self.yb_worker.id))
        out = self.contract(self.yb_worker, date(2026, 12, 1), self.cdw, employer_change=True)
        self.db.refresh(old)
        self.assertEqual((old.status, old.end_date), ("ended", date(2026, 11, 30)))
        tasks = self.db.scalars(select(EmployeeOnboardingTask).where(EmployeeOnboardingTask.employee_id == self.yb_worker.id,
                                                                     EmployeeOnboardingTask.category == "employer_change")).all()
        titles = " ".join(t.title for t in tasks)
        for needle in ("Abmeldung", "Anmeldung", "PNR", "Urlaubsbescheinigung"):
            self.assertIn(needle, titles)
        self.assertEqual(len(out["employer_change_checklist"]), len(tasks))
        self.assertTrue(all(t.status == "pending" for t in tasks))

    def test_follow_up_contract_with_the_same_company_is_unchanged(self):
        old = self.db.scalar(select(EmployeeContract).where(EmployeeContract.employee_id == self.yb_worker.id))
        out = self.contract(self.yb_worker, date(2026, 12, 1), self.yb, contract_type="unbefristet")
        self.db.refresh(old)
        self.assertEqual((old.status, old.end_date), ("ended", date(2026, 11, 30)))
        self.assertEqual(out["employer_change_checklist"], [])

    def test_a_draft_with_another_company_changes_nothing_and_is_not_refused(self):
        body = PR.ContractIn(contract_type="unbefristet", start_date=date(2026, 12, 1), hourly_rate=16.0,
                             employer_entity_id=self.cdw.id, status="draft")
        PR.create_contract(self.yb_worker.id, body, self.admin, self.db)
        old = self.db.scalar(select(EmployeeContract).where(EmployeeContract.contract_no == "AV-Y1"))
        self.assertEqual((old.status, old.end_date), ("active", None))


class PlacementOverlapK2(StaffingRulesFixture):
    """0.6 第 2 步：承揽 / 服务可以重叠；派遣不能和同一甲方的其他驻场、也不能和同一现场的承揽 / 服务驻场重叠。"""

    def test_werk_at_one_site_and_dienst_at_another_on_the_same_day_are_both_created(self):
        self.lease(self.r_worker, self.r579, self.yb)     # Werkvertrag W1 belongs to Yuan Bo, Dienstvertrag W3 to CDW
        self.lease(self.r_worker, self.r579, self.cdw)
        a = self.place(self.r_worker, "P-WV-W1", date(2026, 11, 9), date(2026, 11, 9))
        b = self.place(self.r_worker, "P-DV-W3", date(2026, 11, 9), date(2026, 11, 9))
        self.assertNotEqual(a["id"], b["id"])

    def test_aueg_overlapping_a_werk_placement_at_the_same_site_is_409(self):
        self.lease(self.r_worker, self.r579, self.yb)
        w = self.place(self.r_worker, "P-WV-W1")                 # TEMU Werkvertrag at the shared site W1
        d = self.refused(self.place, self.r_worker, "P-AUEG-W1", status=409)   # Amazon AÜG at W1
        self.assertEqual(self.codes(d), {"overlap_aueg_same_site"})
        self.assertIn(f"#{w['id']}", d["message"])

    def test_aueg_overlapping_another_placement_of_the_same_client_is_409(self):
        self.place(self.r_worker, "P-AUEG-W2")                   # Amazon AÜG at W2
        d = self.refused(self.place, self.r_worker, "P-AUEG-W1", status=409)   # Amazon AÜG at W1
        self.assertEqual(self.codes(d), {"overlap_aueg_same_client"})
        self.lease(self.r_worker, self.r579, self.yb)
        d = self.refused(self.place, self.r_worker, "P-WV-AMZ-W2", status=409)  # Amazon Werkvertrag, same client
        self.assertEqual(self.codes(d), {"overlap_aueg_same_client"})

    def test_aueg_and_a_werk_placement_of_another_client_at_another_site_may_overlap(self):
        self.place(self.r_worker, "P-AUEG-W2")
        self.lease(self.r_worker, self.r579, self.yb)
        self.place(self.r_worker, "P-WV-W3")

    def test_aueg_on_other_days_than_a_long_werk_placement_is_fine(self):
        self.lease(self.r_worker, self.r579, self.yb)
        self.place(self.r_worker, "P-WV-W1", date(2026, 11, 9), date(2026, 11, 20))
        self.place(self.r_worker, "P-AUEG-W1", date(2026, 11, 21), date(2026, 11, 25), project_duration="short_term")

    def test_two_overlapping_placements_on_the_same_work_package_are_409(self):
        self.place(self.yb_worker, "P-WV-W3")
        d = self.refused(self.place, self.yb_worker, "P-WV-W3", date(2026, 12, 1), None, status=409)
        self.assertEqual(self.codes(d), {"overlap_same_package"})


class ViolationReportAndLeasing(StaffingRulesFixture):
    def test_report_lists_existing_violations_with_reasons_and_changes_nothing(self):
        bad = WorkAssignment(employee_id=self.yb_worker.id, work_package_id=self.p["P-AUEG-W1"].id, warehouse_code="W1",
                             effective_from=date(2026, 10, 1), status="active")
        ok = WorkAssignment(employee_id=self.r_worker.id, work_package_id=self.p["P-AUEG-W2"].id, warehouse_code="W2",
                            effective_from=date(2026, 10, 1), status="active")
        clash = WorkAssignment(employee_id=self.r_worker.id, work_package_id=self.p["P-AUEG-W1"].id, warehouse_code="W1",
                               effective_from=date(2026, 10, 15), status="planned")
        self.db.add_all([bad, ok, clash, AuegComplianceRule(customer_contract_id=self.k["K-AUEG"].id, max_assignment_months=24)])
        self.db.commit()
        report = ST.placement_violations(False, self.hr, self.db)
        rows = {r["assignment_id"]: r for r in report["placements"]}
        self.assertEqual({c["code"] for c in rows[bad.id]["reasons"]}, {"aueg_employer"})
        self.assertIn("overlap_aueg_same_client", {c["code"] for c in rows[clash.id]["reasons"]})
        self.assertIn("overlap_aueg_same_client", {c["code"] for c in rows[ok.id]["reasons"]})
        self.assertEqual([r["max_assignment_months"] for r in report["aueg_rules_without_document"]], [24])
        for row in (bad, ok, clash):
            self.db.refresh(row)
        self.assertEqual((bad.status, bad.effective_until, clash.status), ("active", None, "planned"))
        with self.assertRaises(HTTPException) as cm:
            ST.placement_violations(False, self.mgr, self.db)
        self.assertEqual(cm.exception.status_code, 403)

    def test_intragroup_aueg_must_be_lent_by_the_agency_and_signed_before_the_first_day(self):
        bad = ST.LeasingAgreementIn(lender_entity_id=self.yb.id, borrower_entity_id=self.cdw.id, valid_from=date(2026, 11, 1),
                                    signed_on=date(2026, 10, 1))
        self.refused(ST.create_leasing_agreement, bad, self.hr, self.db)
        late = ST.LeasingAgreementIn(lender_entity_id=self.r579.id, borrower_entity_id=self.yb.id, valid_from=date(2026, 11, 1),
                                     signed_on=date(2026, 11, 2))
        self.refused(ST.create_leasing_agreement, late, self.hr, self.db)
        self.refused(lambda: self.lease(self.r_worker, self.r579, self.yb, named=date(2026, 11, 3)))
        with self.assertRaises(HTTPException) as cm:
            ST.create_leasing_agreement(ST.LeasingAgreementIn(lender_entity_id=self.r579.id, borrower_entity_id=self.yb.id,
                                                              valid_from=date(2026, 11, 1), signed_on=date(2026, 10, 1)), self.mgr, self.db)
        self.assertEqual(cm.exception.status_code, 403)

    def test_ending_a_nomination_a_placement_depends_on_is_409_and_unchanged(self):
        agreement = self.lease(self.r_worker, self.r579, self.yb)
        a = self.place(self.r_worker, "P-WV-W3")
        nomination_id = agreement["nominations"][0]["id"]
        d = self.refused(ST.update_leasing_nomination, nomination_id,
                         ST.LeasingNominationUpdate(valid_until=date(2026, 11, 30)), self.hr, self.db, status=409)
        self.assertEqual(d["assignment_ids"], [a["id"]])
        n = self.db.get(IntraGroupLeasingNomination, nomination_id)
        self.assertEqual((n.valid_until, n.status), (None, "active"))
        d = self.refused(ST.update_leasing_agreement, agreement["id"], ST.LeasingAgreementUpdate(status="cancelled"),
                         self.hr, self.db, status=409)
        self.assertEqual(self.db.get(IntraGroupLeasingAgreement, agreement["id"]).status, "active")
        # once the placement ends there, the nomination can end with it
        ST.update_assignment(a["id"], self.body(self.r_worker, "P-WV-W3", date(2026, 11, 9), date(2026, 11, 30)), self.admin, self.db)
        ST.update_leasing_nomination(nomination_id, ST.LeasingNominationUpdate(valid_until=date(2026, 11, 30)), self.hr, self.db)


class MaxAssignmentMonths(StaffingRulesFixture):
    def upload(self, basis="tarifvertrag"):
        f = UploadFile(file=io.BytesIO(b"%PDF-1.4 TV Zeitarbeit Einsatzbranche"), filename="tv.pdf")
        return asyncio.run(HM.upload_aueg_rule_document(self.k["K-AUEG"].id, basis, "TV LeiZ Metall", f, self.hr, self.db))

    def test_24_months_without_a_document_is_422(self):
        body = HM.AuegRuleIn(customer_contract_id=self.k["K-AUEG"].id, max_assignment_months=24)
        self.refused(HM.save_aueg_rule, body, self.hr, self.db)
        self.assertIsNone(self.db.scalar(select(AuegComplianceRule.id)))
        HM.save_aueg_rule(HM.AuegRuleIn(customer_contract_id=self.k["K-AUEG"].id, max_assignment_months=18), self.hr, self.db)

    def test_24_months_with_a_stored_agreement_document_is_saved(self):
        out = self.upload()
        self.assertTrue(out["has_extension_document"])
        HM.save_aueg_rule(HM.AuegRuleIn(customer_contract_id=self.k["K-AUEG"].id, max_assignment_months=24), self.hr, self.db)
        rule = self.db.scalar(select(AuegComplianceRule))
        self.assertEqual((rule.max_assignment_months, rule.extension_basis, HM.aueg_effective_max_months(rule)),
                         (24, "tarifvertrag", 24))
        self.assertEqual(HM.list_aueg_rules(self.hr, self.db)[0]["has_extension_document"], True)

    def test_a_legacy_rule_above_18_without_document_counts_as_18(self):
        self.db.add(AuegComplianceRule(customer_contract_id=self.k["K-AUEG"].id, max_assignment_months=30))
        self.db.add(WorkAssignment(employee_id=self.r_worker.id, work_package_id=self.p["P-AUEG-W1"].id, warehouse_code="W1",
                                   effective_from=date(2025, 3, 1), status="active"))
        self.db.commit()
        row = next(r for r in HM._aueg_episodes(self.db, self.admin) if r["employee_id"] == self.r_worker.id)
        self.assertEqual(row["max_assignment_months"], 18)
        self.assertIn("assignment_limit_document_missing", row["flags"])
        self.assertIn("assignment_limit_review", row["flags"])   # 18 months from 01.03.2025 = 01.09.2026 (30 would be 2027)
        rule = self.db.scalar(select(AuegComplianceRule))
        self.assertEqual(rule.max_assignment_months, 30)          # the stored value is never changed

    def test_upload_refuses_an_unknown_basis(self):
        self.refused(self.upload, "irgendwas")


class MayWorkUnit(StaffingRulesFixture):
    def test_permit_valid_on_each_day(self):
        e = LegalEntity(code="X", name="X", aueg_permit_no="1", aueg_permit_until=date(2026, 12, 31))
        self.assertTrue(may_work.permit_valid_on(e, date(2026, 12, 31)))
        self.assertFalse(may_work.permit_valid_on(e, date(2027, 1, 1)))
        self.assertFalse(may_work.permit_valid_on(LegalEntity(code="Y", name="Y", aueg_permit_unlimited=True), date(2026, 1, 1)))

    def test_single_company_deployment_does_not_check_werkvertrag_employers(self):
        for k in self.k.values():
            k.entity_id = None
        for emp in (self.yb_worker, self.r_worker):
            emp.entity_id = None
        for c in self.db.scalars(select(EmployeeContract)).all():
            c.employer_entity_id = None
        self.db.flush()
        for e in (self.yb, self.r579, self.cdw):
            self.db.delete(e)
        self.db.commit()
        self.place(self.yb_worker, "P-WV-W3")
        self.refused(self.place, self.r_worker, "P-AUEG-W1")      # AÜG still needs the agency company


if __name__ == "__main__":
    unittest.main()
