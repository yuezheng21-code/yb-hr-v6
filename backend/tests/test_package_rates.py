"""工作包价格 (WorkPackageRate): a new version ends the running one of the same price line the day before it starts,
a start on or before the latest version is refused, the model's constraints are checked in Python with Chinese
messages, employee hourly pay below the minimum wage on the start day is refused (MiLoG), the hourly margin
(客户价 − 员工时薪 × 雇主成本系数), the end endpoint, roles and warehouse scope, and the SLA shortfall priced with the
version valid in the report month (basis matching the package unit). Dates are fixed, nothing depends on the clock."""
import unittest
from datetime import date, datetime, timedelta
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.audit_log import AuditLog
from backend.models.domain import CustomerContract, CustomerWarehouseLink, WorkPackage, WorkPackageRate
from backend.models.finance import Customer
from backend.models.group import LegalEntity
from backend.models.hr_management import MinimumWageRule
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.models.work_job import WorkJob
from backend.routers import delivery as D
from backend.services import sla_report as S


def rate(kind="customer_receivable", basis="piece", amount=2.5, start=date(2026, 1, 1), **extra):
    return D.RateIn(rate_kind=kind, rate_basis=basis, rate_amount=amount, effective_from=start, **extra)


class PackageRateTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        db = self.db = sessionmaker(bind=self.engine)()
        self.admin = User(username="adm", password_hash="x", display_name="Admin", role="admin")
        self.hr = User(username="hr", password_hash="x", display_name="HR", role="hr")
        self.fin = User(username="fin", password_hash="x", display_name="Fin", role="fin")
        self.worker = User(username="w", password_hash="x", display_name="W", role="worker")
        self.ops = User(username="ops", password_hash="x", display_name="运营总监", role="operations_director")
        db.add_all([self.admin, self.hr, self.fin, self.worker, self.ops, Warehouse(code="W1", name="Essen", status="active")])
        self.entity = LegalEntity(code="YB", name="Yuan Bo GmbH", invoice_prefix="YB")
        self.customer = Customer(name="Amazon EU", address="Lagerweg 1", country="DE", email="ops@amazon.example", is_active=True)
        db.add_all([self.entity, self.customer])
        db.flush()
        db.add(CustomerWarehouseLink(customer_id=self.customer.id, warehouse_code="W1"))
        self.contract = CustomerContract(contract_no="C-2026-01", entity_id=self.entity.id, customer_id=self.customer.id, title="Amazon Essen",
                                         delivery_model="werkvertrag", effective_from=date(2026, 1, 1), status="active")
        db.add(self.contract)
        db.flush()
        self.package = WorkPackage(package_no="ESS-IN-2026", customer_contract_id=self.contract.id, customer_id=self.customer.id,
                                   warehouse_code="W1", name="Inbound Essen", delivery_model="werkvertrag", effective_from=date(2026, 1, 1),
                                   status="active", min_monthly_volume=1000, min_volume_unit="箱")
        db.add(self.package)
        db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def post(self, body, user=None):
        return D.create_package_rate(self.package.id, body, user or self.admin, self.db)

    def listing(self, on, user=None, factor=1.36):
        with mock.patch("backend.services.cost_calculator.employer_cost_factor", return_value=factor):
            return D.list_package_rates(self.package.id, on, user or self.admin, self.db)

    def refused(self, fn, *args, status=422):
        with self.assertRaises(HTTPException) as ctx:
            fn(*args)
        self.assertEqual(ctx.exception.status_code, status)
        return str(ctx.exception.detail)

    def test_new_version_closes_the_previous_one(self):
        first = self.post(rate(amount=2.5, start=date(2026, 1, 1)))
        self.assertEqual((first["rate"]["status"], first["rate"]["unit_code"], first["closed"]), ("active", "箱", []))
        wage = self.post(rate("employee_payable", "hour", 15, date(2026, 1, 1)))   # another price line: untouched
        out = self.post(rate(amount=3.0, start=date(2026, 6, 1)))
        self.assertEqual([(c["id"], c["effective_until"]) for c in out["closed"]], [(first["rate"]["id"], date(2026, 5, 31))])
        old = self.db.get(WorkPackageRate, first["rate"]["id"])
        self.assertEqual((old.effective_until, old.status), (date(2026, 5, 31), "active"))   # kept for the months it was valid
        self.assertIsNone(self.db.get(WorkPackageRate, wage["rate"]["id"]).effective_until)
        self.assertEqual(wage["rate"]["wage_model"], "hourly")   # an hourly employee wage defaults to 按小时
        # a piece price in another counting unit is its own line and closes nothing
        self.assertEqual(self.post(rate(amount=9, start=date(2026, 7, 1), unit_code="托"))["closed"], [])
        listing = self.listing(date(2026, 6, 15))
        self.assertEqual([(r["rate_amount"], r["effective_from"]) for r in listing["rates"]],
                         [(9.0, date(2026, 7, 1)), (3.0, date(2026, 6, 1)), (15.0, date(2026, 1, 1)), (2.5, date(2026, 1, 1))])
        self.assertEqual([r["state"] for r in listing["rates"]], ["upcoming", "current", "current", "ended"])
        self.assertEqual((listing["rates"][1]["kind_label"], listing["rates"][1]["basis_label"], listing["rates"][1]["created_by"]),
                         ("客户单价（应收）", "每件", "Admin"))
        self.assertEqual(listing["shortfall_price"]["rate_id"], out["rate"]["id"])
        self.assertIn("每件 · 单位「箱」", listing["shortfall_price"]["text"])
        audits = self.db.scalars(select(AuditLog).where(AuditLog.action == "delivery.rate.create")).all()
        self.assertEqual(len(audits), 4)
        self.assertIn(f"closed=#{first['rate']['id']} until 2026-05-31", audits[2].detail)

    def test_start_on_or_before_the_latest_version_is_refused(self):
        self.post(rate(amount=2.5, start=date(2026, 1, 1)))
        self.post(rate(amount=3.0, start=date(2026, 6, 1)))
        for start in (date(2026, 6, 1), date(2026, 3, 1)):
            self.assertIn("必须晚于 2026-06-01", self.refused(self.post, rate(amount=4, start=start)))
        self.assertEqual(len(self.db.scalars(select(WorkPackageRate)).all()), 2)
        # the model's constraints, in Chinese
        cases = [
            (rate(kind="bonus"), "价格类型不对"),
            (rate(basis="week"), "计价方式不对"),
            (rate(amount=-1), "不能是负数"),
            (rate(amount=None), "请填金额"),
            (rate(start=date(2026, 9, 1), effective_until=date(2026, 8, 31)), "不能早于开始日"),
            (rate(start=date(2025, 12, 1)), "价格不能比这一天更早生效"),
            (rate(start=date(2026, 9, 1), wage_model="hourly"), "只有「员工工资」才填"),
            (rate("employee_payable", "piece", 0.5, date(2026, 9, 1), wage_model="hourly"), "要选「每小时」"),
            (rate("employee_payable", "piece", 0.5, date(2026, 9, 1), wage_model="guaranteed_piece"), "要填保底时薪"),
            (rate(start=date(2026, 9, 1), currency="EU"), "币种"),
        ]
        for body, text in cases:
            self.assertIn(text, self.refused(self.post, body))

    def test_employee_hourly_pay_below_the_minimum_wage_is_refused(self):
        detail = self.refused(self.post, rate("employee_payable", "hour", 13.5, date(2026, 3, 1)))
        self.assertIn("MiLoG", detail)
        self.assertIn("13,90 €", detail)   # statutory 2026 minimum
        ok = self.post(rate("employee_payable", "hour", 14.0, date(2026, 3, 1)))
        # allowed today, but the 2027 minimum (14,60 €) is higher: a warning, not a refusal
        self.assertTrue(ok["warnings"] and "2027-01-01" in ok["warnings"][0])
        # a piece wage must guarantee at least the minimum wage per hour
        self.assertIn("MiLoG", self.refused(self.post, rate("employee_payable", "piece", 0.4, date(2026, 3, 1),
                                                           wage_model="guaranteed_piece", guaranteed_hourly_floor=12)))
        # a seeded rule counts: 15 € from 2026-08-01 refuses 14,50 € from that day
        self.db.add(MinimumWageRule(scope="DE_GENERAL", applies_to="all", hourly_rate=15.0, effective_from=date(2026, 8, 1)))
        self.db.add(MinimumWageRule(scope="DE_GENERAL", applies_to="all", hourly_rate=13.9, effective_from=date(2026, 1, 1),
                                    effective_until=date(2026, 7, 31)))
        self.db.commit()
        self.assertIn("15,00 €", self.refused(self.post, rate("employee_payable", "hour", 14.5, date(2026, 8, 1))))
        # customer prices are not minimum-wage checked
        self.post(rate("customer_receivable", "hour", 5, date(2026, 3, 1)))

    def test_hourly_margin(self):
        self.post(rate("customer_receivable", "hour", 30, date(2026, 1, 1)))
        out = self.listing(date(2026, 3, 1))
        self.assertEqual((out["margin"]["available"], out["employer_cost_factor"]), (False, 1.36))
        self.assertIn("员工工资 · 每小时", out["margin"]["text"])
        self.post(rate("employee_payable", "hour", 15, date(2026, 1, 1)))
        m = self.listing(date(2026, 3, 1))["margin"]
        self.assertEqual((m["customer_rate"], m["hourly_wage"], m["employer_cost_factor"], m["employer_cost"], m["margin_per_hour"], m["loss"]),
                         (30.0, 15.0, 1.36, 20.4, 9.6, False))
        self.assertEqual(m["margin_pct"], 0.32)
        self.assertEqual(m["text"], "30,00 € − 15,00 € × 1,36 = 9,60 € 毛利 / 小时")
        # a cheaper customer price from April: the margin turns negative → loss
        self.post(rate("customer_receivable", "hour", 20, date(2026, 4, 1)))
        m = self.listing(date(2026, 4, 1))["margin"]
        self.assertEqual((m["customer_rate"], m["margin_per_hour"], m["loss"]), (20.0, -0.4, True))
        self.assertEqual(self.listing(date(2026, 3, 31))["margin"]["margin_per_hour"], 9.6)   # the version valid that day
        m = self.listing(date(2026, 4, 1), factor=1.2)["margin"]   # the factor comes from the employer cost settings
        self.assertEqual((m["employer_cost"], m["margin_per_hour"], m["loss"]), (18.0, 2.0, False))

    def test_end_endpoint(self):
        first = self.post(rate(amount=2.5, start=date(2026, 1, 1)))["rate"]
        self.assertIn("不能早于这条价格的开始日", self.refused(D.end_package_rate, first["id"], D.RateEndIn(effective_until=date(2025, 12, 31)),
                                                     self.admin, self.db))
        ended = D.end_package_rate(first["id"], D.RateEndIn(effective_until=date(2026, 4, 30)), self.hr, self.db)
        self.assertEqual(ended["effective_until"], date(2026, 4, 30))
        self.assertEqual(self.db.get(WorkPackageRate, first["id"]).effective_until, date(2026, 4, 30))
        log = self.db.scalar(select(AuditLog).where(AuditLog.action == "delivery.rate.end"))
        self.assertIn("until - -> 2026-04-30", log.detail)
        # with a newer version the old one cannot be stretched into it
        self.post(rate(amount=3.0, start=date(2026, 6, 1)))
        self.assertIn("最晚只能到 2026-05-31", self.refused(D.end_package_rate, first["id"], D.RateEndIn(effective_until=date(2026, 6, 1)),
                                                       self.admin, self.db))
        D.end_package_rate(first["id"], D.RateEndIn(effective_until=date(2026, 5, 31)), self.admin, self.db)
        self.refused(D.end_package_rate, 9999, D.RateEndIn(effective_until=date(2026, 5, 31)), self.admin, self.db, status=404)

    def test_roles_and_scope(self):
        self.post(rate(), self.hr)
        self.assertTrue(self.listing(date(2026, 3, 1), self.hr)["can_write"])
        for user in (self.worker, self.ops):
            self.refused(self.listing, date(2026, 3, 1), user, status=403)
            self.refused(self.post, rate(start=date(2026, 6, 1)), user, status=403)
        self.hr.bound_supplier_id = 7   # supplier-scoped accounts never manage client prices
        self.refused(self.post, rate(start=date(2026, 6, 1)), self.hr, status=403)
        self.refused(D.list_package_rates, 9999, None, self.admin, self.db, status=404)
        self.assertEqual(len(self.db.scalars(select(WorkPackageRate)).all()), 1)

    def test_finance_enters_and_ends_prices_but_not_packages(self):
        """Regression: commercial prices are finance's job — fin creates and ends package prices; the package itself
        stays with admin / hr / mgr."""
        self.assertTrue(self.listing(date(2026, 3, 1), self.fin)["can_write"])
        first = self.post(rate(amount=2.5, start=date(2026, 1, 1)), self.fin)
        self.assertEqual((first["rate"]["status"], first["rate"]["created_by"]), ("active", "Fin"))
        second = self.post(rate(amount=3.0, start=date(2026, 6, 1)), self.fin)
        self.assertEqual([c["id"] for c in second["closed"]], [first["rate"]["id"]])
        ended = D.end_package_rate(second["rate"]["id"], D.RateEndIn(effective_until=date(2026, 12, 31)), self.fin, self.db)
        self.assertEqual(ended["effective_until"], date(2026, 12, 31))
        logs = self.db.scalars(select(AuditLog).where(AuditLog.action.in_(("delivery.rate.create", "delivery.rate.end")))).all()
        self.assertEqual([(a.action, a.username) for a in logs],
                         [("delivery.rate.create", "fin"), ("delivery.rate.create", "fin"), ("delivery.rate.end", "fin")])
        # the package is not finance's to change
        body = D.WorkPackageIn(package_no="ESS-IN-2026", customer_contract_id=self.contract.id, warehouse_code="W1", name="Inbound Essen 2",
                               delivery_model="werkvertrag", effective_from=date(2026, 1, 1), status="active")
        self.refused(D.update_work_package, self.package.id, body, self.fin, self.db, status=403)
        self.refused(D.create_work_package, body.model_copy(update={"package_no": "ESS-OUT-2026"}), self.fin, self.db, status=403)
        self.assertEqual(self.db.get(WorkPackage, self.package.id).name, "Inbound Essen")
        # a supplier-scoped finance account still never manages client prices
        self.fin.bound_supplier_id = 7
        self.refused(self.post, rate(start=date(2027, 1, 1)), self.fin, status=403)

    def test_shortfall_price_ignores_operation_only_rates(self):
        """Regression: a customer price for one operation (relabel) never prices the package's minimum-volume shortfall,
        on the report and on the rates page alike; without a package-wide price the report says 缺单价."""
        base = self.post(rate(amount=2.5, start=date(2026, 1, 1)))["rate"]
        relabel = self.post(rate(amount=9.0, start=date(2026, 3, 1), operation_code="relabel"))
        self.assertEqual(relabel["closed"], [])   # its own price line
        s = S.build(self.db, 2026, 5, "W1")["shortfall"]
        self.assertEqual((s["state"], s["shortfall"], s["price"], s["amount"], s["rate_id"]), ("short", 1000.0, 2.5, 2500.0, base["id"]))
        self.assertEqual(self.listing(date(2026, 5, 15))["shortfall_price"]["rate_id"], base["id"])
        D.end_package_rate(base["id"], D.RateEndIn(effective_until=date(2026, 4, 30)), self.admin, self.db)
        s = S.build(self.db, 2026, 5, "W1")["shortfall"]
        self.assertEqual((s["state"], s["price"], s["amount"], s["rate_id"]), ("no_price", None, None, None))
        self.assertIsNone(self.listing(date(2026, 5, 15))["shortfall_price"]["rate_id"])

    def test_shortfall_uses_the_version_valid_in_the_report_month(self):
        # 600 boxes in May against a commitment of 1000; nothing in June
        for i, (day, qty) in enumerate(((4, 400), (6, 200)), start=1):
            started = datetime(2026, 5, day, 8, 0)
            self.db.add(WorkJob(job_no=f"J{i}", warehouse_code="W1", title=f"卸柜 {i}", status="done", done_qty=qty, unit="箱",
                                started_at=started, finished_at=started + timedelta(minutes=90)))
        self.db.commit()
        v1 = self.post(rate(amount=2.5, start=date(2026, 1, 1)))["rate"]
        v2 = self.post(rate(amount=3.0, start=date(2026, 6, 1)))["rate"]
        may = S.build(self.db, 2026, 5, "W1")["shortfall"]
        self.assertEqual((may["state"], may["shortfall"], may["price"], may["amount"], may["rate_id"]), ("short", 400.0, 2.5, 1000.0, v1["id"]))
        june = S.build(self.db, 2026, 6, "W1")["shortfall"]
        self.assertEqual((june["state"], june["shortfall"], june["price"], june["amount"], june["rate_id"]), ("short", 1000.0, 3.0, 3000.0, v2["id"]))

    def test_shortfall_price_basis_matches_the_package_unit(self):
        self.package.min_volume_unit = "件"
        self.db.add(WorkPackageRate(work_package_id=self.package.id, rate_kind="customer_receivable", rate_basis="hour", unit_code="unit",
                                    rate_amount=30, effective_from=date(2026, 1, 1), status="active"))
        self.db.commit()
        # an hourly price (even with the generic unit) never prices pieces
        self.assertEqual(S.build(self.db, 2026, 5, "W1")["shortfall"]["state"], "no_price")
        piece = self.post(rate(amount=0.8, start=date(2026, 1, 1), unit_code="Stk"))["rate"]
        s = S.build(self.db, 2026, 5, "W1")["shortfall"]
        self.assertEqual((s["state"], s["price"], s["rate_id"]), ("short", 0.8, piece["id"]))
        # containers use a 每柜 price, hours a 每小时 price
        self.package.min_volume_unit, self.package.min_monthly_volume = "柜", 10
        self.db.commit()
        self.assertEqual(S.build(self.db, 2026, 5, "W1")["shortfall"]["state"], "no_price")
        box = self.post(rate(basis="container", amount=180, start=date(2026, 2, 1)))["rate"]
        self.assertEqual((box["unit_code"], S.build(self.db, 2026, 5, "W1")["shortfall"]["rate_id"]), ("柜", box["id"]))
        self.package.min_volume_unit = "Std"
        self.db.commit()
        self.assertEqual(S.build(self.db, 2026, 5, "W1")["shortfall"]["price"], 30.0)


if __name__ == "__main__":
    unittest.main()
