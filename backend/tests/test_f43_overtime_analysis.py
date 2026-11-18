"""F-43 (owner, 2026-11-18): 超时分析 — long days by site, weekday, customer and person, and a rough reading of the
cause (shifts planned long / short-staffed days / busy days), from the recorded working time. Read-only."""
import unittest
from datetime import date, timedelta
from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.database import Base
from backend.models.domain import CustomerWarehouseLink, WorkPackage
from backend.models.finance import Customer
from backend.models.warehouse import Warehouse
from backend.services import overtime_analysis as analysis

MON = date(2026, 11, 2)          # a Monday


def row(employee_id, day, hours, site="WH1", package=None, name=None):
    return SimpleNamespace(employee_id=employee_id, work_date=day, hours=hours, warehouse_code=site, work_package_id=package,
                           emp_name=name or f"P{employee_id}", emp_no=f"E{employee_id}", source_type="own")


class OvertimeAnalysisTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.db.add_all([Warehouse(code="WH1", name="One", status="active"), Warehouse(code="WH2", name="Two", status="active"),
                         Warehouse(code="WH3", name="Three", status="active")])
        amazon, temu = Customer(name="Amazon"), Customer(name="TEMU")
        self.db.add_all([amazon, temu])
        self.db.flush()
        self.db.add_all([CustomerWarehouseLink(customer_id=amazon.id, warehouse_code="WH1"),            # one customer: by site
                         CustomerWarehouseLink(customer_id=amazon.id, warehouse_code="WH3"),            # two customers there:
                         CustomerWarehouseLink(customer_id=temu.id, warehouse_code="WH3")])             # only by package
        self.package = WorkPackage(package_no="WP-1", customer_contract_id=1, customer_id=temu.id, warehouse_code="WH3",
                                   name="Unload", delivery_model="werkvertrag", effective_from=MON, status="active")
        self.db.add(self.package)
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def run_on(self, rows):
        return analysis.analyse(self.db, rows, MON, MON + timedelta(days=27))

    def test_a_persons_day_is_summed_over_sites_and_counted_once(self):
        out = self.run_on([row(1, MON, 6, "WH1"), row(1, MON, 4.5, "WH2"),         # 10.5 h over two sites
                           row(2, MON, 9.5), row(3, MON, 8.5), row(4, MON, 8), row(5, MON, 0)])
        self.assertEqual(out["total"], {"person_days": 4, "over8": 3, "over9": 2, "over10": 1, "excess_hours": 4.5,
                                        "people": 4, "people_over9": 2, "over9_share": 0.5})
        sites = {r["warehouse_code"]: r for r in out["by_warehouse"]}
        self.assertEqual((sites["WH1"]["person_days"], sites["WH1"]["over10"]), (4, 1), "the day belongs to the site with most hours")
        self.assertNotIn("WH2", sites)
        self.assertEqual([(r["label"], r["over9"]) for r in out["by_weekday"]], [("周一", 2)])
        self.assertEqual([(p["name"], p["over9"], p["over10"], p["longest"]) for p in out["people"]],
                         [("P1", 1, 1, 10.5), ("P2", 1, 0, 9.5)])

    def test_customers_come_from_the_package_else_from_a_site_with_one_customer(self):
        out = self.run_on([row(1, MON, 9.5, "WH1"), row(2, MON, 9.5, "WH3", self.package.id), row(3, MON, 9.5, "WH3"),
                           row(4, MON, 9.5, "WH2")])
        self.assertEqual({r["customer"]: r["over9"] for r in out["by_customer"]},
                         {"Amazon": 1, "TEMU": 1, analysis.NO_CUSTOMER: 2})

    def test_the_cause_hint_reads_design_short_staffing_and_busy_days(self):
        rows = []
        for week in range(4):                                                    # WH1: everybody long every day
            rows += [row(n, MON + timedelta(days=7 * week), 9.5, "WH1") for n in (1, 2, 3)]
        for week in range(4):                                                    # WH2: usually 5 people, 8 h
            day = MON + timedelta(days=7 * week + 1)
            crew = (11, 12, 13) if week == 3 else (11, 12, 13, 14, 15)           # the last week two are missing …
            rows += [row(n, day, 10 if week == 3 else 8, "WH2") for n in crew]   # … and the rest work long
        for week in range(4):                                                    # WH3: full crew, one long day
            rows += [row(n, MON + timedelta(days=7 * week + 2), 9.5 if week == 0 else 8, "WH3") for n in (21, 22, 23, 24)]
        out = self.run_on(rows)
        sites = {r["warehouse_code"]: r for r in out["by_warehouse"]}
        self.assertEqual(sites["WH1"]["cause"], "design")
        self.assertEqual((sites["WH2"]["cause"], sites["WH2"]["days_short_staffed"]), ("short_staffed", 1))
        self.assertEqual((sites["WH3"]["cause"], sites["WH3"]["days_full_staffed"]), ("volume", 1))
        self.assertEqual(len(out["by_week"]), 4)

    def test_weekly_hours_of_a_person_over_the_days_between_first_and_last(self):
        rows = [row(1, MON + timedelta(days=d), 10) for d in range(6)] + [row(1, MON + timedelta(days=7 + d), 10) for d in range(6)]
        person = self.run_on(rows)["people"][0]
        self.assertEqual((person["days"], person["hours"], person["over9"]), (12, 120.0, 12))
        self.assertAlmostEqual(person["week_hours"], 120 / (13 / 7), places=1)     # 13 days from first to last


if __name__ == "__main__":
    unittest.main()
