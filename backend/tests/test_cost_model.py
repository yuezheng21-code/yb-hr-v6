"""费用标准与毛利测算 (docs/逆向处理与售后维修专项方案.md 4.3, contract C3).

loaded_hourly = (wage + allowance) × (1 + employer_rate) ÷ (1 − non_productive) + overhead; unit_cost = minutes ÷ 60 ×
loaded_hourly + materials; minimum_price = unit_cost ÷ (1 − margin) — every step rounded UP to the cent. L1 follows the
minimum wage of the day (13,90 € in 2026, 14,60 € from 2027) and no level is ever below it. Parameters per legal entity
with a default row; parameters and standards are versioned by start day, so past calculations stay as they were. A work
package's customer prices are flagged 低于最低报价 below the minimum price; pay rates are compared with the wage
assumption and the minimum wage (warnings only). Admin / finance / managers only."""
import unittest
from datetime import date, timedelta
from decimal import Decimal
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.cost_model import CostParameterSet, OperationCostStandard
from backend.models.domain import CustomerContract, WorkPackage, WorkPackageRate
from backend.models.finance import Customer
from backend.models.group import LegalEntity
from backend.models.hr_management import MinimumWageRule
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.routers import cost_model as router
from backend.seed.init_data import seed_operation_types
from backend.services import cost_model as cm

TODAY = date(2026, 11, 2)


class CostModelTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        db = self.db = sessionmaker(bind=self.engine)()
        self.users = {role: User(username=role, password_hash="x", display_name=role.upper(), role=role)
                      for role in ("admin", "fin", "mgr", "hr", "worker", "wh")}
        self.users["mgr"].bound_warehouse = "W1"   # managers are warehouse-scoped
        self.yb = LegalEntity(code="YUANBO", name="Yuan Bo GmbH", short_name="Yuan Bo")
        self.cdw = LegalEntity(code="CDW", name="CDW Projekt GmbH", short_name="CDW")
        self.r579 = LegalEntity(code="RENTAL579", name="Rental 579 GmbH", short_name="Rental 579")
        db.add_all([*self.users.values(), self.yb, self.cdw, self.r579, Warehouse(code="W1", name="Essen"),
                    # the official schedule as production seeds it (Fünfte MiLoV)
                    MinimumWageRule(scope="DE_GENERAL", applies_to="all", hourly_rate=13.90, effective_from=date(2026, 1, 1),
                                    effective_until=date(2026, 12, 31)),
                    MinimumWageRule(scope="DE_GENERAL", applies_to="all", hourly_rate=14.60, effective_from=date(2027, 1, 1))])
        db.commit()
        seed_operation_types(db)
        self.assertEqual(cm.ensure_defaults(db), 20)   # the default parameters + 19 standards (also done by every endpoint)
        db.commit()
        self.today = mock.patch.object(router, "business_date", return_value=TODAY)
        self.today.start()
        self.addCleanup(self.today.stop)

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    # ── helpers ──
    def calc(self, day=TODAY, entity_id=None, user="fin"):
        return router.calc(on=day, entity_id=entity_id, user=self.users[user], db=self.db)

    def row(self, out, code):
        return next(r for r in out["rows"] if r["operation_code"] == code)

    def level(self, out, lv):
        return next(x for x in out["levels"] if x["level"] == lv)

    def package(self, no="WP-RET", entity=None, model="werkvertrag"):
        db = self.db
        customer = Customer(name=f"Kunde {no}")
        db.add(customer)
        db.flush()
        contract = CustomerContract(contract_no=f"C-{no}", customer_id=customer.id, title=no, delivery_model=model,
                                    effective_from=date(2026, 1, 1), entity_id=entity.id if entity else None)
        db.add(contract)
        db.flush()
        pkg = WorkPackage(package_no=no, customer_contract_id=contract.id, customer_id=customer.id, warehouse_code="W1",
                          name=f"Retouren {no}", delivery_model=model, effective_from=date(2026, 1, 1), status="active")
        db.add(pkg)
        db.commit()
        return pkg

    def rate(self, pkg, kind, basis, amount, code=None, start=date(2026, 1, 1), floor=None, until=None):
        r = WorkPackageRate(work_package_id=pkg.id, rate_kind=kind, rate_basis=basis, unit_code="件", operation_code=code,
                            rate_amount=Decimal(str(amount)), effective_from=start, effective_until=until, status="active",
                            guaranteed_hourly_floor=None if floor is None else Decimal(str(floor)),
                            wage_model=("hourly" if basis == "hour" else "piece") if kind == "employee_payable" else None)
        self.db.add(r)
        self.db.commit()
        return r

    def check(self, pkg, day=TODAY, user="fin"):
        return router.package_check(pkg.id, on=day, user=self.users[user], db=self.db)

    def refused(self, fn, *args, **kwargs) -> str:
        with self.assertRaises(HTTPException) as ctx:
            fn(*args, **kwargs)
        return str(ctx.exception.detail)

    def params_body(self, **kw):
        body = {"entity_id": None, "effective_from": TODAY + timedelta(days=30), "wage_l1": None, "wage_l2": 15.5,
                "wage_l3": 17.5, "wage_efk": 19.5, "employer_rate": 0.23, "non_productive_share": 0.15,
                "overhead_per_hour": 4.0, "target_margin": 0.25}
        body.update(kw)
        return router.ParametersIn(**body)

    # ── defaults ──
    def test_defaults_are_the_c3_values_created_once_and_never_overwritten(self):
        out = self.calc()
        p = out["parameters"]
        self.assertEqual((p["wage_l1"], p["wage_l2"], p["wage_l3"], p["wage_efk"]), (None, 15.5, 17.5, 19.5))
        self.assertEqual((p["employer_rate"], p["non_productive_share"], p["overhead_per_hour"], p["target_margin"]),
                         (0.23, 0.15, 4.0, 0.25))
        self.assertEqual((p["allowance_l1"], p["allowance_l2"], p["allowance_l3"], p["allowance_efk"]), (0, 0, 0, 0))
        self.assertIn("建议值，财务按实际改", p["note"])
        minutes = {r["operation_code"]: (r["standard"]["minutes"], r["level"], r["basis"]) for r in out["rows"]}
        expected = {"RET_RECEIPT": (1.5, "L1", "unit"), "RET_UNKNOWN": (6, "L1", "unit"), "RET_INSPECT": (3, "L1", "unit"),
                    "RET_GRADE": (2, "L2", "unit"), "RET_PHOTO": (1.5, "L1", "unit"), "RET_VIDEO": (3, "L1", "unit"),
                    "REP_TEST": (12, "L2", "unit"), "REP_DIAG": (20, "L2", "unit"), "REP_LABOR": (15, "L2", "hour"),
                    "REP_SAFETY": (10, "EFK", "unit"), "DATA_WIPE": (6, "L2", "unit"), "MEDIA_DESTROY": (3, "L2", "unit"),
                    "RELABEL": (0.5, "L1", "unit"), "REPACK": (3, "L1", "unit"), "CLEAN": (6, "L2", "unit"),
                    "RTV": (8, "L1", "unit"), "LIQ_PREP": (20, "L1", "unit"), "DESTROY": (2, "L2", "unit"),
                    "BATT": (10, "L2", "unit")}
        self.assertEqual(minutes, expected)
        self.assertIn("R05a", self.row(out, "REP_DIAG")["standard"]["note"])   # module swap only: no fault diagnosis
        # an edit stays: the seed only fills codes that have nothing
        std = self.db.scalar(select(OperationCostStandard).where(OperationCostStandard.operation_code == "RET_GRADE"))
        std.minutes = Decimal("2.5")
        self.db.commit()
        self.assertEqual(cm.ensure_defaults(self.db), 0)
        self.assertEqual(self.row(self.calc(), "RET_GRADE")["standard"]["minutes"], 2.5)
        self.assertEqual(self.db.query(CostParameterSet).count(), 1)

    # ── arithmetic ──
    def test_every_step_is_rounded_up_to_the_cent(self):
        out = self.calc()
        # L1 2026: 13,90 × 1,23 ÷ 0,85 + 4,00 = 24,1141… → 24,12 (half-up would give 24,11)
        self.assertEqual(self.level(out, "L1")["loaded_hourly"], 24.12)
        self.assertEqual(self.level(out, "L1")["wage"], 13.90)
        # L2: 15,50 × 1,23 ÷ 0,85 + 4,00 = 26,4294… → 26,43
        self.assertEqual(self.level(out, "L2")["loaded_hourly"], 26.43)
        # RET_INSPECT 3 min L1: 0,05 × 24,12 = 1,206 → 1,21; ÷ 0,75 = 1,6133… → 1,62
        ins = self.row(out, "RET_INSPECT")
        self.assertEqual((ins["unit_cost"], ins["minimum_price"]), (1.21, 1.62))
        # RET_GRADE 2 min L2: 0,881 → 0,89 (half-up 0,88); 0,89 ÷ 0,75 = 1,1866… → 1,19
        grade = self.row(out, "RET_GRADE")
        self.assertEqual((grade["unit_cost"], grade["minimum_price"]), (0.89, 1.19))
        # hourly code REP_LABOR: 15-minute block 6,61 → 8,82; per hour 26,43 ÷ 0,75 = 35,24
        labor = self.row(out, "REP_LABOR")
        self.assertEqual((labor["unit_cost"], labor["minimum_price"], labor["minimum_price_per_hour"], labor["compare_per"]),
                         (6.61, 8.82, 35.24, "hour"))
        # EFK: 19,50 × 1,23 ÷ 0,85 + 4 = 32,2176… → 32,22; REP_SAFETY 10 min: 10 × 32,22 ÷ 60 = 5,37 exactly (dividing
        # first, 10 ÷ 60 = 0,1666… × 32,22 = 5,37000…1, was rounded up to 5,38); 5,37 ÷ 0,75 = 7,16 exactly (not 7,18)
        safety = self.row(out, "REP_SAFETY")
        self.assertEqual((safety["loaded_hourly"], safety["unit_cost"], safety["minimum_price"]), (32.22, 5.37, 7.16))
        self.assertEqual(safety["text"]["minimum_price"], "7,16 €")
        self.assertIn("10 分钟 × 32,22 € ÷ 60", safety["formula"])
        # German number format in the texts and the formula
        self.assertEqual(ins["text"]["minimum_price"], "1,62 €")
        self.assertIn("13,90 €", ins["formula"])
        self.assertIn("23 %", ins["formula"])
        self.assertEqual((cm.eur(Decimal("1234.5")), cm.eur(Decimal("1234567.891")), cm.pct(Decimal("0.155"))),
                         ("1.234,50 €", "1.234.567,89 €", "15,5 %"))
        self.assertEqual(cm.ceil_cent(Decimal("1.2001")), Decimal("1.21"))
        self.assertEqual(cm.ceil_cent(Decimal("1.20")), Decimal("1.20"))

    def test_multiplication_comes_before_the_division_everywhere(self):
        # a 40-minute EFK step: 40 × 32,22 ÷ 60 = 21,48 exactly; 21,48 ÷ 0,75 = 28,64 exactly
        efk = self.level(self.calc(), "EFK")
        self.assertEqual(efk["loaded_hourly"], 32.22)
        later = TODAY + timedelta(days=1)
        router.create_standard(router.StandardIn(operation_code="REP_SAFETY", effective_from=later, minutes=40, level="EFK"),
                               user=self.users["fin"], db=self.db)
        # a 10-minute L1 step: 10 × 24,12 ÷ 60 = 4,02 exactly → 5,36 (dividing first gave 4,03 → 5,38)
        router.create_standard(router.StandardIn(operation_code="CLEAN", effective_from=later, minutes=10, level="L1"),
                               user=self.users["fin"], db=self.db)
        out = self.calc(later)
        self.assertEqual((self.row(out, "REP_SAFETY")["unit_cost"], self.row(out, "REP_SAFETY")["minimum_price"]), (21.48, 28.64))
        self.assertEqual((self.row(out, "CLEAN")["unit_cost"], self.row(out, "CLEAN")["minimum_price"]), (4.02, 5.36))
        # the same step through the service with Decimal inputs: no quotient is rounded before the product
        std = OperationCostStandard(operation_code="X", basis="unit", minutes=Decimal("40"), level="EFK", materials=Decimal("0"))
        lc = cm.LevelCost("EFK", Decimal("19.50"), Decimal("19.50"), Decimal("0"), Decimal("32.22"), None, "")
        cost = cm.code_cost(std, lc, Decimal("0.25"))
        self.assertEqual((cost["unit_cost"], cost["minimum_price"]), (Decimal("21.48"), Decimal("28.64")))
        for minutes in ("0.5", "1.5", "2", "3", "6", "7", "10", "12", "13", "20", "40", "45"):
            exact = Decimal(minutes) * Decimal("32.22") / 60
            got = cm.code_cost(OperationCostStandard(operation_code="X", basis="unit", minutes=Decimal(minutes), level="EFK",
                                                     materials=Decimal("0")), lc, Decimal("0.25"))["unit_cost"]
            self.assertEqual(got, cm.ceil_cent(exact), minutes)
            self.assertLess(got - exact, Decimal("0.01"), minutes)

    def test_materials_are_added_per_unit_and_per_hour(self):
        std = self.db.scalar(select(OperationCostStandard).where(OperationCostStandard.operation_code == "REPACK"))
        std.materials = Decimal("0.35")
        self.db.commit()
        row = self.row(self.calc(), "REPACK")
        # 3 min L1: 0,05 × 24,12 + 0,35 = 1,556 → 1,56; ÷ 0,75 = 2,08; per hour 24,12 + 0,35 × 20 = 31,12
        self.assertEqual((row["unit_cost"], row["minimum_price"], row["hourly_cost"]), (1.56, 2.08, 31.12))

    def test_l1_follows_the_minimum_wage_of_2026_and_2027(self):
        y26, y27 = self.calc(date(2026, 12, 31)), self.calc(date(2027, 1, 1))
        self.assertEqual((y26["minimum_wage"], y27["minimum_wage"]), (13.90, 14.60))
        self.assertEqual((self.level(y26, "L1")["wage"], self.level(y27, "L1")["wage"]), (13.90, 14.60))
        # 14,60 × 1,23 ÷ 0,85 + 4 = 25,127… → 25,13; RET_INSPECT 1,2565 → 1,26 → 1,68
        self.assertEqual(self.level(y27, "L1")["loaded_hourly"], 25.13)
        self.assertEqual(self.row(y27, "RET_INSPECT")["minimum_price"], 1.68)
        self.assertEqual(self.row(y26, "RET_INSPECT")["minimum_price"], 1.62)
        self.assertEqual(y27["minimum_wage_text"], "14,60 €")

    def test_no_level_is_below_the_minimum_wage_of_the_day(self):
        # a 2026 version with L2 14,00 € (legal in 2026) is taken at 14,60 € in 2027, with a note
        p = self.db.scalar(select(CostParameterSet))
        self.db.add(CostParameterSet(entity_id=None, effective_from=date(2026, 11, 2), wage_l1=None, wage_l2=Decimal("14.00"),
                                     wage_l3=Decimal("17.50"), wage_efk=Decimal("19.50"), allowance_l1=0, allowance_l2=0,
                                     allowance_l3=0, allowance_efk=0, employer_rate=p.employer_rate,
                                     non_productive_share=p.non_productive_share, overhead_per_hour=p.overhead_per_hour,
                                     target_margin=p.target_margin))
        self.db.commit()
        self.assertEqual(self.level(self.calc(date(2026, 12, 1)), "L2")["wage"], 14.00)
        l2 = self.level(self.calc(date(2027, 2, 1)), "L2")
        self.assertEqual((l2["wage"], l2["configured_wage"]), (14.60, 14.00))
        self.assertIn("低于当天法定最低工资", l2["note"])
        # saving a level wage below the minimum wage of its start day is refused; L1 may stay empty (= minimum wage)
        msg = self.refused(router.create_parameters, self.params_body(effective_from=date(2027, 1, 1), wage_l2=14.0),
                           user=self.users["fin"], db=self.db)
        self.assertIn("低于 01.01.2027 的法定最低工资 14,60 €", msg)
        msg = self.refused(router.create_parameters, self.params_body(wage_l1=13.0), user=self.users["fin"], db=self.db)
        self.assertIn("L1 可以不填", msg)

    # ── entity override + versioning ──
    def test_entity_parameters_override_the_default_and_others_fall_back(self):
        out = router.create_parameters(self.params_body(entity_id=self.cdw.id, effective_from=TODAY, wage_l2=18.0,
                                                        allowance_l2=1.0, overhead_per_hour=6.0),
                                       user=self.users["fin"], db=self.db)
        self.assertEqual(out["entity_id"], self.cdw.id)
        cdw, yb, default = self.calc(entity_id=self.cdw.id), self.calc(entity_id=self.yb.id), self.calc()
        self.assertEqual(cdw["parameters_source"], "entity")
        self.assertEqual(self.level(cdw, "L2")["wage"], 18.0)
        # (18 + 1) × 1,23 ÷ 0,85 + 6 = 33,494… → 33,50
        self.assertEqual(self.level(cdw, "L2")["loaded_hourly"], 33.50)
        self.assertEqual((yb["parameters_source"], self.level(yb, "L2")["loaded_hourly"]), ("default", 26.43))
        self.assertIn("按默认参数算", yb["parameters_note"])
        self.assertEqual(self.level(default, "L2")["loaded_hourly"], 26.43)
        # before CDW's own start day the default applies to CDW too
        self.assertEqual(self.calc(TODAY - timedelta(days=1), entity_id=self.cdw.id)["parameters_source"], "default")
        # a package signed by CDW is checked with CDW's parameters
        pkg = self.package("WP-CDW", self.cdw, "dienstvertrag")
        self.rate(pkg, "customer_receivable", "hour", 40.0, "REP_LABOR")
        check = self.check(pkg)
        self.assertEqual(check["entity_name"], "CDW")
        row = check["rows"][0]
        # CDW L2 33,50 per hour ÷ 0,75 = 44,6666… → 44,67 > 40 → below
        self.assertEqual((row["status"], row["minimum_price"], row["compare_per"]), ("below_minimum", 44.67, "hour"))

    def test_versions_only_from_today_and_after_the_latest_and_past_calculations_stay(self):
        before = self.calc(TODAY)
        self.assertIn("不能倒签", self.refused(router.create_parameters, self.params_body(effective_from=TODAY - timedelta(days=1)),
                                             user=self.users["fin"], db=self.db))
        future = TODAY + timedelta(days=30)
        router.create_parameters(self.params_body(effective_from=future, target_margin=0.30), user=self.users["fin"], db=self.db)
        msg = self.refused(router.create_parameters, self.params_body(effective_from=future), user=self.users["fin"], db=self.db)
        self.assertIn("新版本的生效日要晚于", msg)
        # today unchanged, the new margin from its start day
        self.assertEqual(self.calc(TODAY)["rows"], before["rows"])
        later = self.calc(future)
        # RET_INSPECT 1,21 ÷ 0,70 = 1,7285… → 1,73
        self.assertEqual(self.row(later, "RET_INSPECT")["minimum_price"], 1.73)
        self.assertEqual(later["parameters"]["target_margin"], 0.30)
        listed = router.list_parameters(user=self.users["mgr"], db=self.db)
        states = sorted((v["effective_from"], v["state"]) for v in listed["versions"] if v["entity_id"] is None)
        self.assertEqual(states, [("2026-01-01", "current"), (future.isoformat(), "upcoming")])
        # standard minutes: same rules, per code
        body = router.StandardIn(operation_code="ret_inspect", effective_from=future, basis="unit", minutes=4, level="L2")
        out = router.create_standard(body, user=self.users["fin"], db=self.db)
        self.assertEqual((out["operation_code"], out["minutes"], out["level"]), ("RET_INSPECT", 4.0, "L2"))
        self.assertIn("晚于", self.refused(router.create_standard, body, user=self.users["fin"], db=self.db))
        self.assertIn("不能倒签", self.refused(router.create_standard, router.StandardIn(
            operation_code="RET_GRADE", effective_from=TODAY - timedelta(days=3), minutes=3, level="L2"), user=self.users["fin"], db=self.db))
        self.assertEqual(self.row(self.calc(TODAY), "RET_INSPECT")["standard"]["minutes"], 3.0)
        self.assertEqual(self.row(self.calc(future), "RET_INSPECT")["standard"]["minutes"], 4.0)
        # a per-customer variant needs its operation type first (REP_TEST_<品类> is not seeded)
        self.assertIn("先在「作业记录 › 作业类型」里建", self.refused(router.create_standard, router.StandardIn(
            operation_code="REP_TEST_PHONE", effective_from=future, minutes=10, level="L2"), user=self.users["fin"], db=self.db))
        for bad, text in (({"level": "L9"}, "L1 / L2 / L3 / EFK"), ({"basis": "day"}, "按件"), ({"minutes": 0}, "大于 0")):
            data = {"operation_code": "CLEAN", "effective_from": future, "minutes": 5, "level": "L2", **bad}
            self.assertIn(text, self.refused(router.create_standard, router.StandardIn(**data), user=self.users["fin"], db=self.db))

    # ── package check ──
    def test_customer_prices_below_the_minimum_price_are_flagged(self):
        pkg = self.package("WP-YB", self.yb)
        low = self.rate(pkg, "customer_receivable", "piece", 1.50, "RET_INSPECT")
        self.rate(pkg, "customer_receivable", "piece", 1.19, "ret_grade")       # exactly the minimum: not below
        self.rate(pkg, "customer_receivable", "hour", 30.0)                      # package-wide hourly price: L1 estimate
        self.rate(pkg, "customer_receivable", "piece", 0.80)                     # package-wide piece price: no code
        self.rate(pkg, "customer_receivable", "container", 400.0, "RET_INSPECT")
        self.rate(pkg, "customer_receivable", "piece", 3.0, "STORE_RET")        # no standard minutes
        out = self.check(pkg)
        by = {(r["rate_basis"], r["operation_code"]): r for r in out["rows"]}
        ins = by[("piece", "RET_INSPECT")]
        self.assertEqual((ins["rate_id"], ins["status"], ins["minimum_price"], ins["level"]), (low.id, "below_minimum", 1.62, "L1"))
        self.assertIn("低于最低报价", ins["text"])
        self.assertIn("1,50 €", ins["text"])
        self.assertEqual(by[("piece", "RET_GRADE")]["status"], "ok")
        wide = by[("hour", None)]
        self.assertEqual((wide["status"], wide["minimum_price"], wide["level"]), ("below_minimum", 32.16, "L1"))
        self.assertIn("按最低等级 L1 估算", wide["text"])
        self.assertEqual(by[("piece", None)]["status"], "not_comparable")
        self.assertEqual(by[("container", "RET_INSPECT")]["status"], "not_comparable")
        self.assertEqual(by[("piece", "STORE_RET")]["status"], "no_standard")
        self.assertEqual(out["below_minimum"], 2)
        self.assertIn("2 条客户价低于最低报价", out["summary"])
        self.assertEqual(out["parameters_note"], "Yuan Bo 没有自己的参数：按默认参数算")
        # the package list carries the counts
        listed = router.list_packages(on=TODAY, warehouse_code=None, user=self.users["fin"], db=self.db)["packages"]
        self.assertEqual([(p["package_no"], p["below_minimum"]) for p in listed], [("WP-YB", 2)])

    def test_pay_rates_are_compared_with_the_level_wage_and_the_minimum_wage(self):
        pkg = self.package("WP-PAY", None)
        self.rate(pkg, "employee_payable", "hour", 13.90, "RET_GRADE")                 # L2 work at the minimum wage
        self.rate(pkg, "employee_payable", "piece", 0.60, "RET_INSPECT")               # 20 / h × 0,60 = 12,00 € / h
        self.rate(pkg, "employee_payable", "piece", 0.60, "RET_PHOTO", floor=13.90)    # 40 / h × 0,60 = 24 € / h
        self.rate(pkg, "employee_payable", "piece", 0.30, "RELABEL", floor=13.90)      # 120 / h × 0,30 = 36 € / h
        self.rate(pkg, "employee_payable", "hour", 16.00, "REP_LABOR")
        out = self.check(pkg)
        by = {r["operation_code"]: r for r in out["rows"]}
        self.assertEqual(by["RET_GRADE"]["status"], "below_level_wage")
        self.assertIn("低于 L2 工资假设 15,50 €", by["RET_GRADE"]["text"])
        self.assertEqual((by["RET_INSPECT"]["status"], by["RET_INSPECT"]["hourly_equivalent"]), ("below_minimum_wage", 12.0))
        self.assertIn("保底时薪", by["RET_INSPECT"]["text"])
        self.assertEqual(by["RET_PHOTO"]["status"], "ok")
        self.assertEqual(by["RELABEL"]["status"], "ok")
        self.assertEqual(by["REP_LABOR"]["status"], "ok")
        self.assertEqual(out["parameters_note"], "合同没选签约公司：按默认参数算")
        self.assertEqual(out["wage_warnings"], 2)
        # nothing in the check ever proposes a deduction
        self.assertNotIn("扣", " ".join(r["text"] for r in out["rows"]))

    def test_a_package_wide_pay_rate_is_compared_with_the_highest_level_of_the_package(self):
        from backend.models.wms_link import WmsInstance, WmsOrderMapping
        pkg = self.package("WP-WIDE", self.cdw, "dienstvertrag")
        self.rate(pkg, "customer_receivable", "piece", 2.0, "RET_INSPECT")       # L1 work
        self.rate(pkg, "customer_receivable", "piece", 9.0, "REP_TEST")          # L2 work
        wide = self.rate(pkg, "employee_payable", "hour", 15.00)                 # no code: the whole package
        row = next(r for r in self.check(pkg)["rows"] if r["rate_id"] == wide.id)
        # 15,00 € is above L1 (13,90 €, the only comparison before) but below the L2 the package's REP_TEST needs
        self.assertEqual((row["status"], row["level"], row["level_codes"], row["level_wage"]),
                         ("below_level_wage", "L2", ["REP_TEST"], 15.5))
        self.assertIn("低于本工作包作业里最高的工资档 L2（REP_TEST）的工资假设 15,50 €", row["text"])
        # a code the package is mapped to in a WMS counts too: REP_SAFETY is EFK work
        inst = WmsInstance(name="CDW Essen", warehouse_code="W1", base_url="https://wms.example.com", tenant_slug="cdw",
                           secret_cipher="x")
        self.db.add(inst)
        self.db.flush()
        self.db.add(WmsOrderMapping(instance_id=inst.id, external_doc_type="repair", work_package_id=pkg.id,
                                    operation_code="REP_SAFETY"))
        self.db.commit()
        row = next(r for r in self.check(pkg)["rows"] if r["rate_id"] == wide.id)
        self.assertEqual((row["status"], row["level"], row["level_codes"], row["level_wage"]),
                         ("below_level_wage", "EFK", ["REP_SAFETY"], 19.5))
        self.assertIn("最高的工资档 EFK（REP_SAFETY）", row["text"])
        # a code-specific rate keeps its own code's level
        own = self.rate(pkg, "employee_payable", "hour", 15.00, "RET_INSPECT")
        row = next(r for r in self.check(pkg)["rows"] if r["rate_id"] == own.id)
        self.assertEqual((row["status"], row["level"], row["level_codes"]), ("ok", "L1", []))
        # a package without any coded work: L1, and the text says it is only the lowest level
        plain = self.package("WP-PLAIN", None)
        r = self.rate(plain, "employee_payable", "hour", 14.00)
        row = self.check(plain)["rows"][0]
        self.assertEqual((row["rate_id"], row["status"], row["level"]), (r.id, "ok", "L1"))
        self.assertIn("只能按最低档估算", row["text"])
        self.assertNotIn("扣", row["text"])

    def test_an_upcoming_price_is_checked_with_the_minimum_wage_of_its_own_start_day(self):
        pkg = self.package("WP-2027", self.yb)
        self.rate(pkg, "customer_receivable", "piece", 1.65, "RET_INSPECT", until=date(2026, 12, 31))
        self.rate(pkg, "customer_receivable", "piece", 1.65, "RET_INSPECT", start=date(2027, 1, 1))
        self.rate(pkg, "employee_payable", "hour", 14.00, "RET_INSPECT", until=date(2026, 12, 31))
        self.rate(pkg, "employee_payable", "hour", 14.00, "RET_INSPECT", start=date(2027, 1, 1))
        self.rate(pkg, "customer_receivable", "piece", 9.0, "RET_GRADE", until=date(2026, 6, 30))   # ended: not shown
        rows = self.check(pkg)["rows"]
        got = sorted((r["rate_kind"], r["state"], r["checked_on"], r["status"]) for r in rows)
        self.assertEqual(got, [("customer_receivable", "current", "2026-11-02", "ok"),            # 1,65 ≥ 1,62
                               ("customer_receivable", "upcoming", "2027-01-01", "below_minimum"),  # 1,65 < 1,68
                               ("employee_payable", "current", "2026-11-02", "ok"),
                               ("employee_payable", "upcoming", "2027-01-01", "below_minimum_wage")])

    # ── access ──
    def test_only_admin_finance_and_managers(self):
        pkg = self.package("WP-ACL", self.yb)
        for role in ("admin", "fin", "mgr"):
            self.assertTrue(self.calc(user=role)["rows"])
            self.assertEqual(self.check(pkg, user=role)["package"]["package_no"], "WP-ACL")
        for role in ("hr", "worker", "wh"):
            with self.assertRaises(HTTPException) as ctx:
                self.calc(user=role)
            self.assertEqual(ctx.exception.status_code, 403)
            with self.assertRaises(HTTPException):
                router.list_standards(user=self.users[role], db=self.db)
            with self.assertRaises(HTTPException):
                router.create_parameters(self.params_body(), user=self.users[role], db=self.db)
        supplier = User(username="sup1", password_hash="x", display_name="S", role="mgr", bound_supplier_id=1)
        with self.assertRaises(HTTPException):
            router.calc(on=TODAY, entity_id=None, user=supplier, db=self.db)
        # a manager bound to another warehouse does not see this package
        scoped = User(username="m2", password_hash="x", display_name="M2", role="mgr", bound_warehouse="W9")
        self.db.add(scoped)
        self.db.commit()
        with self.assertRaises(HTTPException) as ctx:
            router.package_check(pkg.id, on=TODAY, user=scoped, db=self.db)
        self.assertEqual(ctx.exception.status_code, 403)
        self.assertEqual(router.list_packages(on=TODAY, warehouse_code=None, user=scoped, db=self.db)["packages"], [])

    def test_creating_versions_is_audited(self):
        from backend.models.audit_log import AuditLog
        router.create_parameters(self.params_body(), user=self.users["admin"], db=self.db)
        router.create_standard(router.StandardIn(operation_code="CLEAN", effective_from=TODAY, minutes=7, level="L2"),
                               user=self.users["mgr"], db=self.db)
        actions = [a.action for a in self.db.scalars(select(AuditLog).order_by(AuditLog.id)).all()]
        self.assertEqual(actions, ["cost_model.parameters.create", "cost_model.standard.create"])


if __name__ == "__main__":
    unittest.main()
