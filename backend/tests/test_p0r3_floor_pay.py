"""阶段 0 第三轮 · 0.1b 先发保底（floor pay first）。

Lead's decision: split on the payslip level, the Timesheet stays one row. A quantity row (piece / container) the pay gate
does not pay yet still pays its FLOOR at the payroll cutoff: clocked hours × max(the contract's guaranteed hourly rate, the
minimum of that day — MiLoG or the AÜG floor of labor_law.minimum_wage_floor). The EXCESS = max(0, full − floor paid) is
paid once the quantity is confirmed, in that or a later payroll, as its own pay item. Idempotency key (timesheet, part):
neither part is paid twice, pay_items proves it. A piece total below the floor pays only the floor, never clawed back.
Rows without clocked hours are never estimated: 「工时缺失」 list, reminders to the site leads and HR from 5 days before
the cutoff. Rows payable in full pay as before. LODAS / Lohn-CSV: floor and excess as lines of their own. PayrollMonth.jsx
shows floor / excess / 工时缺失 and keeps its flow block.
Every test fails on ebcb54c (no floor, no pay_items, no pay_parts) and passes after the change."""
import json
import os
import re
import subprocess
import unittest
import uuid
from datetime import date
from pathlib import Path
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import StaticPool
from sqlalchemy.schema import CreateTable

from backend import database
from backend.models.domain import WorkPackage, WorkPackageRate
from backend.models.employee import Employee
from backend.models.finance import Payslip, PayrollPeriod
from backend.models.group import LegalEntity
from backend.models.hr_management import MinimumWageRule
from backend.models.message import SystemMessage
from backend.models.pay_gate import PayItem
from backend.models.personnel import EmployeeContract
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.routers import finance as F
from backend.services import pay_gate
from backend.services import payroll_cycle as P
from backend.tests.test_pay_gate import PERIOD, PayGateFixture

NOV, DEC = "2026-11", "2026-12"
DAY = date(2026, 10, 7)
MILOG = 13.9          # statutory minimum 2026 (no rule rows in the fixture)
ROOT = Path(__file__).resolve().parents[2]


class _Base(PayGateFixture):
    def piece(self, day=DAY, pieces=400, rate=0.5, emp=None):
        return self.ts(day, emp, stype="piece", pieces=pieces, piece_rate=rate)

    def parts(self, period=PERIOD, emp=None):
        s = self.slip(period, emp)
        return pay_gate.load_parts(s.pay_parts) if s is not None else {"floor": [], "excess": []}

    def earn(self, period=PERIOD, emp=None):
        s = self.slip(period, emp)
        return json.loads(s.earnings or "[]") if s is not None else []

    def confirm_source(self, t):
        """our side confirms the quantity: the job record and the clock-in exist, finance does the cutoff confirmation"""
        self.op(t.work_date, qty=float(t.pieces or 0), emp=self.db.get(Employee, t.employee_id))
        self.clock(t.work_date, emp=self.db.get(Employee, t.employee_id))

    def close(self, period):
        return F.close_payroll(period, self.fin, self.db)

    def lodas(self, period=PERIOD):
        return F.datev_lodas(period, None, self.fin, self.db).body.decode("cp1252")

    def csv(self, period=PERIOD):
        return F.payroll_csv(period, None, self.fin, self.db).body.decode("utf-8")


class FloorAtTheCutoffTests(_Base):
    def test_an_unconfirmed_piece_row_pays_its_floor_now_and_not_its_pieces(self):
        t = self.piece(pieces=5000, rate=0.5)          # € 2500, 8 h, no job record: the source is incomplete
        out = F.generate_payslips(PERIOD, self.fin, self.db)
        s = self.slip()
        self.assertNotIn(t.id, set(json.loads(s.timesheet_ids or "[]")))   # the row is not settled
        self.assertEqual(s.gross, round(8 * MILOG, 2))
        floor = [e for e in self.earn() if e.get("part") == "floor"]
        self.assertEqual([(e["qty"], e["rate"], e["amount"]) for e in floor], [(8.0, MILOG, 111.2)])
        self.assertTrue(floor[0]["label"].startswith("Sockellohn W1"))
        self.assertFalse(any("Mindestlohn-Differenz" in e["label"] for e in self.earn()))
        self.assertEqual([(p["id"], p["hours"], p["amount"]) for p in self.parts()["floor"]], [(t.id, 8.0, 111.2)])
        self.assertEqual((out["floor_parts"], out["floor_amount"]), (1, 111.2))
        # the payroll page lists it
        ov = F.payroll_overview(PERIOD, self.fin, self.db)
        self.assertEqual((ov["floor_parts"], ov["floor_amount"], ov["missing_hours_count"]), (1, 111.2, 0))
        gate = F.payroll_pay_gate(PERIOD, self.fin, self.db)
        self.assertEqual([p["id"] for p in gate["floor_parts"]], [t.id])
        self.assertTrue(gate["quantity_pending"][0]["floor_now"])
        self.assertIn("先发保底", gate["floor_rule"])

    def test_lodas_and_csv_carry_the_floor_as_its_own_line(self):
        self.piece(pieces=5000, rate=0.5)
        self.ts(date(2026, 10, 8))                     # a normal hourly row: 8 h × 15
        F.generate_payslips(PERIOD, self.fin, self.db)
        text_ = self.lodas()
        self.assertIn("10;01/10/2026;101;100;1;8,00;W1;", text_)       # the normal hours, without the floor's hours
        self.assertIn("10;01/10/2026;101;100;4;111,20;W1;", text_)     # the floor: an amount on the hourly wage type
        self.assertNotIn("2500", text_)
        self.assertNotIn(";200;", text_)                               # no piece pay yet
        csv_ = self.csv()
        self.assertIn(F.FLOOR_CSV_LABEL, csv_)
        self.assertIn("101;E1;Anna;2026-10;8,00;0,00;0,00;0,00;0,00;0,00;111,20;W1;" + F.FLOOR_CSV_LABEL, csv_)
        rows, _ = F._payroll_rows(self.db, PERIOD)
        self.assertEqual((rows[0]["hours"], rows[0]["floor"], rows[0]["floor_hours"], rows[0]["gross_total"]),
                         (8.0, 111.2, 8.0, 231.2))

    def test_the_guaranteed_hourly_rate_of_the_package_and_of_an_hourly_row_count(self):
        from backend.models.domain import CustomerContract, CustomerWarehouseLink
        from backend.models.finance import Customer
        customer = Customer(name="Kunde GmbH", is_active=True)
        self.db.add_all([customer, Warehouse(code="W1", name="Lager 1")])
        self.db.flush()
        self.db.add(CustomerWarehouseLink(customer_id=customer.id, warehouse_code="W1"))
        self.db.flush()
        contract = CustomerContract(contract_no="C-G", customer_id=customer.id, title="Rahmenvertrag",
                                    delivery_model="werkvertrag", effective_from=date(2026, 1, 1), status="active")
        self.db.add(contract)
        self.db.flush()
        pkg = WorkPackage(package_no="WP-G", customer_contract_id=contract.id, customer_id=customer.id, warehouse_code="W1",
                          name="Paket G", delivery_model="werkvertrag", effective_from=date(2026, 1, 1), status="active")
        self.db.add(pkg)
        self.db.flush()
        self.db.add(WorkPackageRate(work_package_id=pkg.id, rate_kind="employee_payable", rate_basis="piece", unit_code="件",
                                    rate_amount=0.5, wage_model="guaranteed_piece", guaranteed_hourly_floor=16.0,
                                    effective_from=date(2026, 1, 1), status="active"))
        t = self.piece()
        t.work_package_id = pkg.id
        h = self.ts(date(2026, 10, 9))                 # an hourly row with piece pay on top: its hourly part is certain
        h.pieces, h.amount_piece, h.amount_total = 30, 15.0, float(h.amount_total) + 15.0
        self.db.commit()
        parts = {p["id"]: p for p in P.pay_parts(self.db, PERIOD)["floor"]}
        self.assertEqual((parts[t.id]["rate"], parts[t.id]["amount"]), (16.0, 128.0))
        self.assertEqual((parts[h.id]["rate"], parts[h.id]["amount"]), (15.0, 120.0))

    def test_a_rental_579_worker_gets_the_aueg_floor_of_the_day(self):
        from backend.seed.init_data import MINIMUM_WAGE_SEED
        for rule in MINIMUM_WAGE_SEED:
            self.db.add(MinimumWageRule(**{k: v for k, v in rule.items() if k not in ("source_url", "verified_on", "notes")}))
        rental = LegalEntity(code="RENTAL579", name="Rental 579 GmbH", roles='["aueg", "rental"]')
        self.db.add(rental)
        self.db.flush()
        self.emp.entity_id = rental.id
        self.db.add(EmployeeContract(employee_id=self.emp.id, contract_no="C-R", contract_type="unbefristet",
                                     start_date=date(2026, 1, 1), hourly_rate=15.0, status="active",
                                     employer_entity_id=rental.id))
        self.db.commit()
        t = self.piece()
        floor = P.pay_parts(self.db, PERIOD)["floor"]
        self.assertEqual([(p["id"], p["rate"], p["amount"]) for p in floor], [(t.id, 15.33, 122.64)])

    def test_a_row_confirmed_before_its_first_payroll_is_paid_in_full_without_a_split(self):
        t = self.piece()
        self.confirm_source(t)
        F.payroll_cutoff_confirm(PERIOD, None, self.fin, self.db)
        F.generate_payslips(PERIOD, self.fin, self.db)
        self.assertIn(t.id, self.slip_ids())
        self.assertIsNone(self.slip().pay_parts)
        self.assertEqual(self.slip().gross, 200.0)
        self.assertFalse(any(e.get("part") for e in self.earn()))

    def test_a_salaried_day_gets_no_floor(self):
        sal = Employee(emp_no="S1", name="Salary", pay_type="salary", monthly_salary=3000, weekly_hours=40,
                       workdays_per_week=5, status="active", source_type="own", datev_pnr="201")
        self.db.add(sal)
        self.db.commit()
        self.piece(emp=sal)
        self.assertEqual(P.pay_parts(self.db, PERIOD)["floor"], [])


class ExcessLaterTests(_Base):
    def test_the_excess_follows_in_a_later_payroll_as_its_own_item_and_nothing_is_paid_twice(self):
        t = self.piece(pieces=400, rate=0.5)            # € 200
        F.generate_payslips(PERIOD, self.fin, self.db)
        self.assertEqual(self.close(PERIOD)["pay_items"], 1)
        floor = self.db.scalar(select(PayItem).where(PayItem.timesheet_id == t.id))
        self.assertEqual((floor.part, floor.period, floor.amount, floor.hours, floor.rate), ("floor", PERIOD, 111.2, 8.0, MILOG))
        self.assertIsNone(self.db.get(Timesheet, t.id).paid_period)
        # November: nothing confirmed yet → nothing more (the floor is paid)
        F.generate_payslips(NOV, self.fin, self.db)
        self.assertEqual(self.parts(NOV), {"floor": [], "excess": []})
        # our side confirms the quantity in November: the excess, never the full € 200 again
        self.confirm_source(t)
        F.payroll_cutoff_confirm(NOV, None, self.fin, self.db)
        F.generate_payslips(NOV, self.fin, self.db)
        self.assertIn(t.id, self.slip_ids(NOV))
        excess = [e for e in self.earn(NOV) if e.get("part") == "excess"]
        self.assertEqual([e["amount"] for e in excess], [88.8])
        self.assertTrue(excess[0]["label"].startswith("Nachberechnung 10/2026: Mehrbetrag"))
        self.assertFalse(any(e["label"].endswith("Stücklohn W1") or "Stücklohn W1" == e["label"] for e in self.earn(NOV)))
        self.assertEqual(self.slip(NOV).gross, 88.8)
        self.assertEqual([(p["id"], p["amount"], p["floor_paid"]) for p in self.parts(NOV)["excess"]], [(t.id, 88.8, 111.2)])
        lodas = self.lodas(NOV)
        self.assertIn("10;01/11/2026;101;200;4;88,80;W1;", lodas)
        self.assertNotIn("200,00", lodas)
        self.assertIn(F.EXCESS_CSV_LABEL, self.csv(NOV))
        self.close(NOV)
        items = self.db.scalars(select(PayItem).where(PayItem.timesheet_id == t.id).order_by(PayItem.id)).all()
        self.assertEqual([(c.part, c.period, c.amount) for c in items], [("floor", PERIOD, 111.2), ("excess", NOV, 88.8)])
        self.assertEqual(round(sum(c.amount for c in items), 2), float(t.amount_total))
        self.assertEqual(self.db.get(Timesheet, t.id).paid_period, NOV)
        # December: settled, nothing more
        F.generate_payslips(DEC, self.fin, self.db)
        self.assertIsNone(self.slip(DEC))
        # the key (timesheet, part) is unique in the database itself
        self.db.add(PayItem(timesheet_id=t.id, part="floor", period=DEC, employee_id=self.emp.id, amount=1.0, created_by="x"))
        with self.assertRaises(IntegrityError):
            self.db.flush()
        self.db.rollback()

    def test_a_piece_total_below_the_floor_pays_only_the_floor_and_is_never_clawed_back(self):
        t = self.piece(pieces=10, rate=0.5)             # € 5 < floor € 111.20
        F.generate_payslips(PERIOD, self.fin, self.db)
        self.assertEqual(self.slip().gross, 111.2)
        self.close(PERIOD)
        self.confirm_source(t)
        F.payroll_cutoff_confirm(NOV, None, self.fin, self.db)
        F.generate_payslips(NOV, self.fin, self.db)
        s = self.slip(NOV)
        self.assertEqual(s.gross, 0.0)                  # nothing more, nothing negative
        self.assertFalse(any(e["amount"] < 0 for e in self.earn(NOV)))
        self.assertEqual(json.loads(s.other_deductions or "[]"), [])
        self.assertEqual([(p["id"], p["amount"]) for p in self.parts(NOV)["excess"]], [(t.id, 0.0)])
        self.close(NOV)
        self.assertEqual(self.db.get(Timesheet, t.id).paid_period, NOV)   # settled
        self.assertEqual(sorted((c.part, c.amount) for c in self.db.scalars(select(PayItem)).all()),
                         [("excess", 0.0), ("floor", 111.2)])

    def test_a_stale_draft_that_pays_the_floor_again_cannot_be_closed(self):
        t = self.piece()
        F.generate_payslips(PERIOD, self.fin, self.db)
        F.generate_payslips(NOV, self.fin, self.db)      # November drafted while October was still open: floor again
        self.assertEqual([p["id"] for p in self.parts(NOV)["floor"]], [t.id])
        self.close(PERIOD)
        with self.assertRaises(HTTPException) as cm:
            self.close(NOV)
        self.assertEqual(cm.exception.status_code, 409)
        self.assertIn("保底已经发过", cm.exception.detail)
        self.db.rollback()
        self.assertEqual(len(self.db.scalars(select(PayItem)).all()), 1)
        F.generate_payslips(NOV, self.fin, self.db)      # regenerated: no floor twice
        self.assertEqual(self.parts(NOV)["floor"], [])
        self.assertFalse(P.is_closed(self.db, NOV))

    def test_the_excess_is_owed_whatever_the_age_of_the_row(self):
        t = self.piece()
        F.generate_payslips(PERIOD, self.fin, self.db)
        self.close(PERIOD)
        self.confirm_source(t)
        march = "2027-03"                                 # 5 months later, outside the 3-month carry-over window
        self.assertLess(t.work_date, P.window_start(march))
        F.payroll_cutoff_confirm(march, None, self.fin, self.db)
        F.generate_payslips(march, self.fin, self.db)
        self.assertEqual([(p["id"], p["amount"]) for p in self.parts(march)["excess"]], [(t.id, 88.8)])

    def test_a_floor_on_an_issued_payslip_stays_the_floor_in_that_months_export(self):
        t = self.piece()
        F.generate_payslips(PERIOD, self.fin, self.db)
        self.slip().status = "issued"
        self.db.commit()
        self.confirm_source(t)
        F.payroll_cutoff_confirm(PERIOD, None, self.fin, self.db)    # confirmed after the payslip was issued
        rows, _ = F._payroll_rows(self.db, PERIOD)
        self.assertEqual((rows[0]["floor"], rows[0]["piece"], rows[0]["excess"]), (111.2, 0.0, 0.0))
        self.close(PERIOD)
        F.generate_payslips(NOV, self.fin, self.db)
        self.assertEqual([(p["id"], p["amount"]) for p in self.parts(NOV)["excess"]], [(t.id, 88.8)])

    def test_reopening_a_month_removes_its_pay_records(self):
        self.piece()
        F.generate_payslips(PERIOD, self.fin, self.db)
        self.close(PERIOD)
        self.assertEqual(len(self.db.scalars(select(PayItem)).all()), 1)
        F.reopen_payroll(PERIOD, self.admin, self.db)
        self.assertEqual(self.db.scalars(select(PayItem)).all(), [])


class MissingHoursTests(_Base):
    def setUp(self):
        super().setUp()
        self.db.add(Warehouse(code="W1", name="Lager 1"))
        self.lead = User(username="lead", password_hash="x", display_name="Lead", role="warehouse_manager",
                         bound_warehouse="W1")
        self.db.add(self.lead)
        self.db.commit()
        self.t = self.piece()
        self.t.hours, self.t.start_time, self.t.end_time = 0.0, None, None
        self.db.commit()

    def messages(self):
        return self.db.scalars(select(SystemMessage).where(SystemMessage.subject.like(pay_gate.MISSING_HOURS_SUBJECT + "%"))
                               .order_by(SystemMessage.id)).all()

    def test_a_row_without_hours_is_listed_never_estimated_and_not_paid(self):
        out = F.generate_payslips(PERIOD, self.fin, self.db)
        self.assertEqual([r["id"] for r in out["missing_hours"]], [self.t.id])
        self.assertIn(pay_gate.MISSING_HOURS, out["missing_hours"][0]["reason"])
        self.assertEqual(out["floor_parts"], 0)
        self.assertIsNone(self.slip())
        gate = F.payroll_pay_gate(PERIOD, self.fin, self.db)
        self.assertEqual([r["id"] for r in gate["missing_hours"]], [self.t.id])
        self.assertTrue(gate["quantity_pending"][0]["missing_hours"])
        self.assertEqual(F.payroll_overview(PERIOD, self.fin, self.db)["missing_hours_count"], 1)
        # hours entered: the floor follows
        self.t.hours = 6.0
        self.db.commit()
        self.assertEqual([p["amount"] for p in P.pay_parts(self.db, PERIOD)["floor"]], [round(6 * MILOG, 2)])

    def test_reminders_start_five_days_before_the_cutoff_once_a_day_to_the_site_lead_and_hr(self):
        self.assertEqual(pay_gate.remind_missing_hours(self.db, today=date(2026, 10, 25)), 0)   # 6 days before 31.10.
        self.assertEqual(pay_gate.remind_missing_hours(self.db, today=date(2026, 10, 26)), 2)
        sent = self.messages()
        self.assertEqual(sorted((m.recipient or "", m.recipient_role or "") for m in sent), [("", "hr"), ("lead", "")])
        self.assertIn(self.t.ts_no, sent[0].body)
        self.assertEqual(pay_gate.remind_missing_hours(self.db, today=date(2026, 10, 26)), 0)   # once a day
        self.assertEqual(pay_gate.remind_missing_hours(self.db, today=date(2026, 11, 2)), 2)    # month not closed yet
        # the row gets its hours: no more reminders
        self.t.hours = 8.0
        self.db.commit()
        self.assertEqual(pay_gate.remind_missing_hours(self.db, today=date(2026, 11, 3)), 0)

    def test_the_payroll_page_button_reminds_now(self):
        out = F.remind_missing_hours(PERIOD, self.fin, self.db)
        self.assertEqual((out["rows"], out["sent"]), (1, 2))
        self.assertEqual(F.remind_missing_hours(PERIOD, self.fin, self.db)["sent"], 0)


class PayrollPageTests(unittest.TestCase):
    def test_payroll_month_shows_floor_excess_and_missing_hours_and_keeps_its_flow_block(self):
        page = (ROOT / "frontend" / "src" / "pages" / "PayrollMonth.jsx").read_text(encoding="utf-8")
        for text_ in ("先发保底", "超出部分", "工时缺失", "floor_parts", "excess_parts", "missing_hours",
                      "missing-hours/remind", "<ProcessGuide"):
            self.assertIn(text_, page)


class MigrationTests(unittest.TestCase):
    def test_sqlite_old_payslips_table_gets_pay_parts_and_pay_items_is_created(self):
        old = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        ddl = re.sub(r",\s*pay_parts TEXT", "", str(CreateTable(Payslip.__table__).compile(old)))
        self.assertNotIn("pay_parts", ddl)
        with old.begin() as conn:
            conn.execute(text(ddl))
        with mock.patch.object(database, "engine", old), mock.patch.object(database, "_is_sqlite", True):
            database._migrate_schema()
        self.assertIn("pay_parts", {c["name"] for c in inspect(old).get_columns("payslips")})
        database.Base.metadata.create_all(old)
        uniques = inspect(old).get_unique_constraints("pay_items")
        self.assertIn(["timesheet_id", "part"], [u["column_names"] for u in uniques])
        old.dispose()

    def test_postgresql_old_payslips_table_gets_pay_parts_and_pay_items_is_created(self):
        """On a throwaway database of HR_TEST_PG_URL's server (database._add_column_if_missing reads information_schema
        by table name, so the old deployment gets a database of its own); skipped when no PostgreSQL is reachable."""
        from sqlalchemy.engine import make_url
        url = os.environ.get("HR_TEST_PG_URL", "postgresql://hr:hr@localhost/hrtest")
        url = "postgresql+psycopg2://" + url[len("postgresql://"):] if url.startswith("postgresql://") else url
        name = f"t_floor_{uuid.uuid4().hex[:10]}"
        try:
            admin = create_engine(url, connect_args={"connect_timeout": 3}, isolation_level="AUTOCOMMIT")
            with admin.connect() as c:
                c.execute(text(f'CREATE DATABASE "{name}"'))
        except Exception as exc:  # noqa: BLE001 — no PostgreSQL here: the SQLite migration test above remains
            raise unittest.SkipTest(f"PostgreSQL not reachable: {exc.__class__.__name__}")
        pg = create_engine(make_url(url).set(database=name))
        try:
            ddl = re.sub(r",\s*pay_parts TEXT", "", str(CreateTable(Payslip.__table__).compile(pg)))
            # an older deployment: every table but payslips as the models have it, payslips without pay_parts, no pay_items
            database.Base.metadata.create_all(pg, tables=[t for t in database.Base.metadata.sorted_tables
                                                          if t.name not in ("payslips", "pay_items")])
            with pg.begin() as conn:
                conn.execute(text(ddl))
            self.assertNotIn("pay_parts", {c["name"] for c in inspect(pg).get_columns("payslips")})
            with mock.patch.object(database, "engine", pg), mock.patch.object(database, "_is_sqlite", False):
                database._migrate_schema()            # the PostgreSQL branch adds payslips.pay_parts
                self.assertIn("pay_parts", {c["name"] for c in inspect(pg).get_columns("payslips")})
                database.Base.metadata.create_all(pg)   # init_db: the new pay_items table
                database._sync_columns()
            uniques = inspect(pg).get_unique_constraints("pay_items")
            self.assertIn(["timesheet_id", "part"], [u["column_names"] for u in uniques])
        finally:
            pg.dispose()
            with admin.connect() as c:
                c.execute(text(f'DROP DATABASE "{name}"'))
            admin.dispose()


if __name__ == "__main__":
    unittest.main()
