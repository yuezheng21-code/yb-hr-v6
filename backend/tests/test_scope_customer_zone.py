"""Appointments 甲方 ∩ 片区 (round 11a; dup verdict 1.5 (a)): one client's sites split by region.

A customer appointment may carry region_code: that customer's linked warehouses (CustomerWarehouseLink) whose
Warehouse.zone == region_code. Amazon has DTM9 (鲁尔东) and BER1 (柏林): a regional manager appointed Amazon ∩ 鲁尔东
sees DTM9 only. Each appointment is matched on its own (Amazon ∩ 鲁尔东 plus TEMU ∩ 柏林 never yields TEMU's 鲁尔东 site).
Plain customer and plain region appointments are unchanged. The same rule is used by access.warehouse_scope_query,
staffing._scope_target_codes and the responsible-person lookup of management reporting. The database check
ck_staff_scope_target_v2 allows it; existing databases are migrated (SQLite rebuild, PostgreSQL drop + add)."""
import os
import unittest
import uuid
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend import database
from backend.database import Base
from backend.models.domain import CustomerWarehouseLink, StaffScopeAssignment
from backend.models.finance import Customer
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.routers import management_reporting, staffing, warehouses
from backend.services.access import business_date, effective_warehouse_codes

PG_URL = os.environ.get("HR_TEST_PG_URL", "postgresql://hr:hr@localhost/hrtest")

OLD_SQLITE_DDL = """CREATE TABLE staff_scope_assignments (
    id INTEGER NOT NULL PRIMARY KEY, user_id INTEGER NOT NULL, staff_role VARCHAR(30) NOT NULL, scope_type VARCHAR(20) NOT NULL,
    region_code VARCHAR(50), customer_id INTEGER, warehouse_code VARCHAR(10), work_package_id INTEGER,
    effective_from DATE NOT NULL, effective_until DATE, status VARCHAR(20) NOT NULL, granted_by_user_id INTEGER, created_at DATETIME,
    CONSTRAINT ck_staff_scope_role CHECK (staff_role IN ('regional_manager', 'warehouse_manager', 'team_leader')),
    CONSTRAINT ck_staff_scope_type CHECK (scope_type IN ('region', 'customer', 'warehouse', 'work_package')),
    CONSTRAINT ck_staff_scope_target CHECK ((scope_type = 'region' AND region_code IS NOT NULL AND customer_id IS NULL
        AND warehouse_code IS NULL AND work_package_id IS NULL) OR (scope_type = 'customer' AND customer_id IS NOT NULL
        AND region_code IS NULL AND warehouse_code IS NULL AND work_package_id IS NULL) OR (scope_type = 'warehouse'
        AND warehouse_code IS NOT NULL AND region_code IS NULL AND customer_id IS NULL AND work_package_id IS NULL) OR
        (scope_type = 'work_package' AND work_package_id IS NOT NULL AND region_code IS NULL AND customer_id IS NULL
        AND warehouse_code IS NULL)),
    CONSTRAINT ck_staff_scope_dates CHECK (effective_until IS NULL OR effective_until >= effective_from))"""


def appointment(user, scope_type, start, **target):
    return StaffScopeAssignment(user_id=user.id, staff_role=user.role, scope_type=scope_type, effective_from=start, status="active", **target)


class CustomerZoneScopeTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        db = self.db = sessionmaker(bind=self.engine)()
        self.start = business_date() - timedelta(days=5)
        db.add_all([Warehouse(code="DTM9", name="Dortmund", zone="鲁尔东"), Warehouse(code="BER1", name="Berlin", zone="柏林"),
                    Warehouse(code="DUS2", name="Düsseldorf", zone="鲁尔东"), Warehouse(code="MUC1", name="München", zone="南部")])
        self.amazon, self.temu = Customer(name="Amazon"), Customer(name="TEMU")
        self.admin = User(username="adm", password_hash="x", display_name="Admin", role="admin")
        self.rm = User(username="rm", password_hash="x", display_name="RM Amazon Ruhr", role="regional_manager")
        self.rm_region = User(username="rmr", password_hash="x", display_name="RM Ruhr", role="regional_manager")
        self.rm_two = User(username="rm2", password_hash="x", display_name="RM two", role="regional_manager")
        self.wm = User(username="wm", password_hash="x", display_name="WM Amazon", role="warehouse_manager")
        db.add_all([self.amazon, self.temu, self.admin, self.rm, self.rm_region, self.rm_two, self.wm])
        db.flush()
        db.add_all([CustomerWarehouseLink(customer_id=self.amazon.id, warehouse_code="DTM9"),
                    CustomerWarehouseLink(customer_id=self.amazon.id, warehouse_code="BER1"),
                    CustomerWarehouseLink(customer_id=self.temu.id, warehouse_code="DUS2"),
                    CustomerWarehouseLink(customer_id=self.temu.id, warehouse_code="BER1")])
        db.add_all([
            appointment(self.rm, "customer", self.start, customer_id=self.amazon.id, region_code="鲁尔东"),
            appointment(self.rm_region, "region", self.start, region_code="鲁尔东"),
            appointment(self.rm_two, "customer", self.start, customer_id=self.amazon.id, region_code="鲁尔东"),
            appointment(self.rm_two, "customer", self.start, customer_id=self.temu.id, region_code="柏林"),
            appointment(self.wm, "customer", self.start, customer_id=self.amazon.id),
        ])
        db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def codes(self, user):
        return effective_warehouse_codes(self.db, user)

    def test_customer_within_a_zone_sees_only_those_sites(self):
        self.assertEqual(self.codes(self.rm), {"DTM9"})
        self.assertEqual({w["code"] for w in warehouses.list_warehouses(None, None, self.rm, self.db)}, {"DTM9"})
        with self.assertRaises(HTTPException):
            warehouses.get_warehouse("BER1", self.rm, self.db)

    def test_plain_customer_and_plain_region_unchanged(self):
        self.assertEqual(self.codes(self.wm), {"DTM9", "BER1"})
        self.assertEqual(self.codes(self.rm_region), {"DTM9", "DUS2"})

    def test_each_appointment_is_matched_on_its_own(self):
        # Amazon ∩ 鲁尔东 + TEMU ∩ 柏林: DTM9 and BER1 — never TEMU's 鲁尔东 site DUS2
        self.assertEqual(self.codes(self.rm_two), {"DTM9", "BER1"})

    def test_ended_appointment_and_bound_zone_still_apply(self):
        self.rm.bound_zone = "柏林"   # a legacy binding is intersected with the appointment
        self.db.commit()
        self.assertEqual(self.codes(self.rm), set())
        self.rm.bound_zone = None
        row = self.db.query(StaffScopeAssignment).filter_by(user_id=self.rm.id).one()
        row.effective_until, row.status = business_date() - timedelta(days=1), "ended"
        self.db.commit()
        self.assertEqual(self.codes(self.rm), set())   # no appointment and no binding: fail closed

    def test_responsible_lookup_uses_the_zone(self):
        lookup = management_reporting._scope_assignment_users
        self.assertEqual(set(lookup(self.db, roles={"regional_manager"}, warehouse_codes={"DTM9"})),
                         {self.rm.id, self.rm_region.id, self.rm_two.id})
        self.assertEqual(set(lookup(self.db, roles={"regional_manager"}, warehouse_codes={"BER1"})), {self.rm_two.id})
        self.assertEqual(set(lookup(self.db, roles={"regional_manager"}, warehouse_codes={"DUS2"})), {self.rm_region.id})
        self.assertEqual(set(lookup(self.db, roles={"warehouse_manager"}, warehouse_codes={"BER1"})), {self.wm.id})

    def test_staffing_api_creates_validates_and_labels(self):
        # 组织层级: appointments name a listed region; this test's company has a fourth one (系统设置 › 片区 extended)
        from unittest import mock
        from backend.services import org
        extended = mock.patch.object(org, "regions", lambda: ["鲁尔东", "鲁尔西", "南部", "柏林"])
        extended.start()
        self.addCleanup(extended.stop)
        fresh = User(username="rm3", password_hash="x", display_name="RM three", role="regional_manager")
        self.db.add(fresh)
        self.db.commit()
        body = dict(user_id=fresh.id, staff_role="regional_manager", scope_type="customer", target=str(self.amazon.id),
                    effective_from=self.start)
        out = staffing.create_staff_scope_assignment(staffing.StaffScopeAssignmentIn(**body, region_code="鲁尔东"), self.admin, self.db)
        self.assertEqual((out["scope_type"], out["region_code"], out["target_label"]), ("customer", "鲁尔东", "Amazon · 片区 鲁尔东"))
        self.assertEqual(self.codes(fresh), {"DTM9"})
        # the same customer ∩ zone twice: refused; another zone, or the whole customer: a different appointment
        with self.assertRaises(HTTPException) as ctx:
            staffing.create_staff_scope_assignment(staffing.StaffScopeAssignmentIn(**body, region_code="鲁尔东"), self.admin, self.db)
        self.assertEqual(ctx.exception.status_code, 409)
        staffing.create_staff_scope_assignment(staffing.StaffScopeAssignmentIn(**body, region_code="柏林"), self.admin, self.db)
        self.assertEqual(self.codes(fresh), {"DTM9", "BER1"})
        # a zone where the customer has no site, or a region limit on a non-customer appointment: 422
        with self.assertRaises(HTTPException) as ctx:
            staffing.create_staff_scope_assignment(staffing.StaffScopeAssignmentIn(**body, region_code="南部"), self.admin, self.db)
        self.assertEqual(ctx.exception.status_code, 422)
        self.assertIn("没有关联仓库", ctx.exception.detail)
        with self.assertRaises(HTTPException) as ctx:
            staffing.create_staff_scope_assignment(staffing.StaffScopeAssignmentIn(
                user_id=fresh.id, staff_role="regional_manager", scope_type="region", target="南部", region_code="南部",
                effective_from=self.start), self.admin, self.db)
        self.assertEqual(ctx.exception.status_code, 422)
        # master data offers the zones of each customer's sites
        master = staffing.get_staff_scope_master_data(self.admin, self.db)
        zones = {c["name"]: c["zones"] for c in master["customers"]}
        self.assertEqual(zones, {"Amazon": ["柏林", "鲁尔东"], "TEMU": ["柏林", "鲁尔东"]})
        # a regional manager appointed Amazon ∩ 鲁尔东 sees only that appointment-relevant data
        mine = staffing.get_staff_scope_master_data(self.rm, self.db)
        self.assertEqual([w["code"] for w in mine["warehouses"]], ["DTM9"])
        # closing it keeps the zone in the scope check
        appt = self.db.get(StaffScopeAssignment, out["id"])
        closed = staffing.update_staff_scope_assignment(appt.id, staffing.StaffScopeAssignmentStatusIn(
            status="ended", effective_until=business_date()), self.admin, self.db)
        self.assertEqual(closed["status"], "ended")

    def test_database_check_allows_only_customer_with_region(self):
        self.db.add(appointment(self.wm, "customer", self.start, customer_id=self.temu.id, region_code="柏林"))
        self.db.commit()
        self.db.add(appointment(self.rm, "region", self.start, region_code="柏林", customer_id=self.amazon.id))
        with self.assertRaises(IntegrityError):
            self.db.commit()
        self.db.rollback()
        self.db.add(appointment(self.wm, "warehouse", self.start, warehouse_code="DTM9", region_code="鲁尔东"))
        with self.assertRaises(IntegrityError):
            self.db.commit()
        self.db.rollback()


class StaffScopeMigrationSqliteTests(unittest.TestCase):
    """An existing SQLite database still has the old check: relax_staff_scope_target rebuilds the table once."""

    def test_rebuild_keeps_rows_and_indexes_and_runs_once(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        with engine.begin() as conn:
            conn.execute(text(OLD_SQLITE_DDL))
            conn.execute(text("CREATE INDEX ix_staff_scope_user_dates ON staff_scope_assignments (user_id, effective_from, effective_until)"))
            conn.execute(text("INSERT INTO staff_scope_assignments (user_id, staff_role, scope_type, customer_id, effective_from, status) "
                              "VALUES (7, 'warehouse_manager', 'customer', 3, '2026-10-01', 'active')"))
            with self.assertRaises(IntegrityError):
                with conn.begin_nested():
                    conn.execute(text("INSERT INTO staff_scope_assignments (user_id, staff_role, scope_type, customer_id, region_code, "
                                      "effective_from, status) VALUES (8, 'regional_manager', 'customer', 3, '鲁尔东', '2026-10-01', 'active')"))
        with engine.begin() as conn:
            self.assertTrue(database.relax_staff_scope_target(conn))
        with engine.begin() as conn:
            self.assertFalse(database.relax_staff_scope_target(conn))          # once only
            conn.execute(text("INSERT INTO staff_scope_assignments (user_id, staff_role, scope_type, customer_id, region_code, "
                              "effective_from, status, created_at) VALUES (8, 'regional_manager', 'customer', 3, '鲁尔东', '2026-10-01', 'active', "
                              "CURRENT_TIMESTAMP)"))
            rows = conn.execute(text("SELECT user_id, region_code FROM staff_scope_assignments ORDER BY id")).all()
            self.assertEqual([tuple(r) for r in rows], [(7, None), (8, "鲁尔东")])
            with self.assertRaises(IntegrityError):
                with conn.begin_nested():
                    conn.execute(text("INSERT INTO staff_scope_assignments (user_id, staff_role, scope_type, customer_id, region_code, "
                                      "effective_from, status, created_at) VALUES (9, 'regional_manager', 'region', 3, '鲁尔东', "
                                      "'2026-10-01', 'active', CURRENT_TIMESTAMP)"))
            names = {i["name"] for i in inspect(conn).get_indexes("staff_scope_assignments")}
            self.assertTrue({"ix_staff_scope_user_dates", "ix_staff_scope_region_role"} <= names, names)
            self.assertNotIn("staff_scope_assignments__old", inspect(conn).get_table_names())
        engine.dispose()

    def test_fresh_database_needs_nothing(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        with engine.begin() as conn:
            self.assertFalse(database.relax_staff_scope_target(conn))
        engine.dispose()


class StaffScopeMigrationPostgresTests(unittest.TestCase):
    """PostgreSQL: the old check is dropped and ck_staff_scope_target_v2 added, idempotently (scratch database;
    skipped when no PostgreSQL is reachable)."""

    @classmethod
    def setUpClass(cls):
        url = PG_URL.replace("postgresql://", "postgresql+psycopg2://", 1)
        cls.dbname = f"t_scope_{uuid.uuid4().hex[:10]}"
        try:
            cls.admin = create_engine(url, connect_args={"connect_timeout": 3}, isolation_level="AUTOCOMMIT")
            with cls.admin.connect() as c:
                c.execute(text(f'CREATE DATABASE "{cls.dbname}"'))
        except Exception as exc:  # noqa: BLE001
            raise unittest.SkipTest(f"PostgreSQL not reachable: {exc.__class__.__name__}")
        cls.engine = create_engine(url.rsplit("/", 1)[0] + "/" + cls.dbname, connect_args={"connect_timeout": 3})

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()
        with cls.admin.connect() as c:
            c.execute(text(f'DROP DATABASE IF EXISTS "{cls.dbname}"'))
        cls.admin.dispose()

    def test_drop_and_add_once(self):
        with self.engine.begin() as conn:
            conn.execute(text(OLD_SQLITE_DDL.replace("INTEGER NOT NULL PRIMARY KEY", "SERIAL PRIMARY KEY").replace("DATETIME", "TIMESTAMP")))
            conn.execute(text("INSERT INTO staff_scope_assignments (user_id, staff_role, scope_type, customer_id, effective_from, status) "
                              "VALUES (7, 'warehouse_manager', 'customer', 3, '2026-10-01', 'active')"))
        with self.engine.begin() as conn:
            self.assertTrue(database.relax_staff_scope_target(conn))
        with self.engine.begin() as conn:
            self.assertFalse(database.relax_staff_scope_target(conn))
            conn.execute(text("INSERT INTO staff_scope_assignments (user_id, staff_role, scope_type, customer_id, region_code, "
                              "effective_from, status) VALUES (8, 'regional_manager', 'customer', 3, '鲁尔东', '2026-10-01', 'active')"))
            names = set(conn.execute(text("SELECT conname FROM pg_constraint WHERE conrelid = 'staff_scope_assignments'::regclass")).scalars())
            self.assertIn("ck_staff_scope_target_v2", names)
            self.assertNotIn("ck_staff_scope_target", names)
        with self.assertRaises(IntegrityError):
            with self.engine.begin() as conn:
                conn.execute(text("INSERT INTO staff_scope_assignments (user_id, staff_role, scope_type, customer_id, region_code, "
                                  "effective_from, status) VALUES (9, 'regional_manager', 'region', 3, '鲁尔东', '2026-10-01', 'active')"))


if __name__ == "__main__":
    unittest.main()
