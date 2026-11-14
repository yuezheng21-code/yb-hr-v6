"""组织层级 (services/org.py, docs/组织任命与现场链条.md 一; decisions 2026-11-04).

办公室序列 (行政、财务、人事、董事长、CEO、运营总监): no region, no warehouse; clock at an office clock point (a site of type
office) or record 居家办公 / 出差 without a location; 董事长 and CEO are not subject to time recording.
片区序列 (区域经理): a listed region, never a warehouse, no fixed office: every warehouse of the region is their own place
(外勤, never 待归属); a trip without a location.
现场序列 (驻仓经理 → 组长 → 工人): warehouses and the geofenced clock as before; no home office / trip.
An office clock point is no site: no region, WMS, client link, work package, dispatch or live board."""
import os
import unittest
from datetime import datetime, time, timedelta
from unittest import mock
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.clock import ClockEvent
from backend.models.domain import CustomerContract, CustomerWarehouseLink, StaffScopeAssignment
from backend.models.employee import Employee
from backend.models.finance import Customer
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.routers import clock as C
from backend.routers import warehouses as WH
from backend.routers import wms_links as wl
from backend.routers.work_jobs import live_board
from backend.schemas.clock import ClockPunchIn
from backend.schemas.warehouse import WarehouseCreate, WarehouseUpdate
from backend.services import live_issues, org, settings_store
from backend.services.access import business_date

TZ = ZoneInfo("Europe/Berlin")


class OrgTierTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        db = self.db = sessionmaker(bind=self.engine)()
        settings_store.load(db)
        self.today = business_date()
        start = self.today - timedelta(days=60)
        db.add_all([
            Warehouse(code="W1", name="Essen", zone="鲁尔东", latitude=50.0, longitude=8.0, clock_radius_m=500, status="active"),
            Warehouse(code="W9", name="Köln", zone="南部", latitude=51.0, longitude=9.0, clock_radius_m=500, status="active"),
            Warehouse(code="HQ", name="Büro Essen", site_type="office", latitude=52.0, longitude=10.0, clock_radius_m=300,
                      status="active"),
        ])
        self.admin = User(username="adm", password_hash="x", display_name="Admin", role="admin", is_active=True)
        self.fin = User(username="fin1", password_hash="x", display_name="Fiona", role="fin", is_active=True)
        self.ceo = User(username="ceo1", password_hash="x", display_name="Chef", role="ceo", is_active=True)
        self.rm = User(username="rm1", password_hash="x", display_name="Rita", role="regional_manager", is_active=True)
        self.wk = User(username="wk1", password_hash="x", display_name="Walter", role="worker", is_active=True)
        db.add_all([self.admin, self.fin, self.ceo, self.rm, self.wk])
        db.flush()
        self.e_fin = Employee(emp_no="O1", name="Fiona Finanz", status="active", source_type="own", user_id=self.fin.id,
                              department="财务", join_date=start)
        self.e_ceo = Employee(emp_no="O2", name="Carl Chef", status="active", source_type="own", user_id=self.ceo.id, join_date=start)
        self.e_rm = Employee(emp_no="R1", name="Rita Region", status="active", source_type="own", user_id=self.rm.id, join_date=start)
        self.e_wk = Employee(emp_no="S1", name="Walter Werk", status="active", source_type="own", user_id=self.wk.id,
                             primary_warehouse="W1", join_date=start)
        db.add_all([self.e_fin, self.e_ceo, self.e_rm, self.e_wk])
        db.add(StaffScopeAssignment(user_id=self.rm.id, staff_role="regional_manager", scope_type="region", region_code="鲁尔东",
                                    effective_from=start, status="active"))
        db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def at(self, hh, mm=0):
        return datetime.combine(self.today, time(hh, mm), tzinfo=TZ)

    def gps(self, user, when, clock_type, lat, lng, **kw):
        return C.gps_punch(self.db, user, ClockPunchIn(clock_type=clock_type, latitude=lat, longitude=lng, accuracy_m=10, **kw), when)

    def remote(self, user, when, clock_type, place):
        return C.gps_punch(self.db, user, ClockPunchIn(clock_type=clock_type, place=place), when)

    # ── tiers and account bindings ──
    def test_roles_map_to_the_three_tiers(self):
        self.assertEqual({r: org.tier_of_role(r) for r in ("fin", "hr", "office_admin", "chair", "ceo", "operations_director")},
                         dict.fromkeys(("fin", "hr", "office_admin", "chair", "ceo", "operations_director"), org.TIER_OFFICE))
        self.assertEqual(org.tier_of_role("regional_manager"), org.TIER_REGION)
        self.assertEqual({org.tier_of_role(r) for r in ("warehouse_manager", "team_leader", "worker")}, {org.TIER_SITE})
        self.assertEqual(org.employee_tier(self.db, self.e_rm), org.TIER_REGION)
        self.e_wk.org_tier = "office"   # HR's setting wins
        self.assertEqual(org.employee_tier(self.db, self.e_wk), org.TIER_OFFICE)

    def test_account_bindings_follow_the_tier(self):
        for role, wh, zone in (("fin", None, "鲁尔东"), ("operations_director", "W1", None), ("ceo", None, "南部")):
            with self.assertRaises(HTTPException) as bad:
                org.check_account(role, wh, zone)
            self.assertEqual(bad.exception.status_code, 422)
        with self.assertRaises(HTTPException):
            org.check_account("regional_manager", "W1", "鲁尔东")   # a region, never a warehouse
        with self.assertRaises(HTTPException):
            org.check_account("regional_manager", None, "Ruhr-Ost")   # not a listed region
        org.check_account("regional_manager", None, "鲁尔东")
        org.check_account("warehouse_manager", "W1", None)
        org.check_account("fin", None, None)

    def test_employee_records_of_office_and_region_tier_have_no_warehouse(self):
        self.e_fin.primary_warehouse = "W1"
        with self.assertRaises(HTTPException):
            org.check_employee(self.db, self.e_fin)
        self.e_fin.primary_warehouse = None
        org.check_employee(self.db, self.e_fin)
        self.e_wk.org_tier = "boss"
        with self.assertRaises(HTTPException):
            org.check_employee(self.db, self.e_wk)
        units = org.describe(self.db, [self.e_fin, self.e_rm, self.e_wk])
        self.assertEqual(units[self.e_fin.id], ("office", "财务"))
        self.assertEqual(units[self.e_rm.id], ("region", "鲁尔东"))
        self.assertEqual(units[self.e_wk.id], ("site", "W1"))

    # ── clocking ──
    def test_office_staff_clock_at_the_office_clock_point(self):
        r = self.gps(self.fin, self.at(8), "in", 52.0, 10.0)
        self.assertEqual((r["warehouse_code"], r.get("unassigned_site"), r["place"]), ("HQ", False, "office"))
        out = self.gps(self.fin, self.at(16, 30), "out", 52.0, 10.0, break_answer="yes")
        self.assertEqual(out["clock_type"], "out")

    def test_home_office_and_trip_without_location_for_office_and_region_tier(self):
        r = self.remote(self.fin, self.at(8), "in", "home")
        event = self.db.get(ClockEvent, r["id"])
        self.assertEqual((event.place, event.warehouse_code, event.latitude, event.longitude), ("home", "HQ", None, None))
        self.remote(self.fin, self.at(16), "out", "home")
        trip = self.remote(self.rm, self.at(7), "in", "trip")
        self.assertEqual(trip["place"], "trip")
        with self.assertRaises(HTTPException) as bad:   # site staff clock at the warehouse
            self.remote(self.wk, self.at(7), "in", "home")
        self.assertEqual(bad.exception.status_code, 403)
        with self.assertRaises(HTTPException):
            self.remote(self.fin, self.at(17), "in", "beach")

    def test_without_an_office_clock_point_home_office_is_refused_with_a_hint(self):
        self.db.get(Warehouse, self.db.scalar(select(Warehouse.id).where(Warehouse.code == "HQ"))).status = "inactive"
        self.db.commit()
        with self.assertRaises(HTTPException) as bad:
            self.remote(self.fin, self.at(8), "in", "home")
        self.assertEqual(bad.exception.status_code, 409)
        self.assertIn("办公室打卡点", bad.exception.detail)

    def test_a_regional_manager_is_at_home_in_every_warehouse_of_the_region(self):
        r = self.gps(self.rm, self.at(9), "in", 50.0, 8.0)
        self.assertEqual((r["warehouse_code"], r.get("unassigned_site"), r["place"]), ("W1", False, "field"))
        self.gps(self.rm, self.at(12), "out", 50.0, 8.0, break_answer="yes")
        other = self.gps(self.rm, self.at(14), "in", 51.0, 9.0)   # another region: recorded as 待归属, as for anyone
        self.assertEqual((other["warehouse_code"], other.get("unassigned_site")), ("W9", True))

    def test_ceo_needs_no_time_recording_and_raises_no_time_alert(self):
        self.gps(self.ceo, self.at(6), "in", 52.0, 10.0)
        self.gps(self.fin, self.at(6), "in", 52.0, 10.0)
        with mock.patch.object(live_issues, "datetime") as dt:
            dt.now.side_effect = lambda tz=None: (self.at(17) if tz else self.at(17).astimezone(ZoneInfo("UTC")).replace(tzinfo=None))
            dt.combine = datetime.combine
            people = {f["employee_id"] for f in live_issues.findings(self.db, self.at(17).astimezone(ZoneInfo("UTC")).replace(tzinfo=None))
                      if f["category"] in ("long_shift_limit", "long_shift", "no_break")}
        self.assertIn(self.e_fin.id, people)
        self.assertNotIn(self.e_ceo.id, people)
        self.assertTrue(org.time_recording_exempt(self.db, self.e_ceo))

    # ── the office clock point is no site ──
    def test_office_site_rules(self):
        with self.assertRaises(HTTPException):
            WH._check_site(self.db, {"site_type": "office", "zone": "鲁尔东"})
        with self.assertRaises(HTTPException):
            WH._check_site(self.db, {"site_type": "office", "wms_mode": "hub"})
        with self.assertRaises(HTTPException):
            WH._check_site(self.db, {"site_type": "warehouse", "zone": "Ruhr-Ost"})
        values = {"zone": "鲁尔东"}
        WH._check_site(self.db, values)
        self.assertEqual(values["site_type"], "warehouse")
        customer = Customer(name="Kunde")
        self.db.add(customer)
        self.db.flush()
        self.db.add(CustomerWarehouseLink(customer_id=customer.id, warehouse_code="W1"))
        self.db.commit()
        w1 = self.db.scalar(select(Warehouse).where(Warehouse.code == "W1"))
        with self.assertRaises(HTTPException) as bad:
            WH._check_site(self.db, {"site_type": "office", "zone": None}, w1)
        self.assertEqual(bad.exception.status_code, 409)
        with self.assertRaises(HTTPException):
            org.refuse_office(self.db, "HQ", "建工作包")
        org.refuse_office(self.db, "W1", "建工作包")
        with self.assertRaises(HTTPException):
            wl._apply(self.db, wl.WmsInstance(name="", base_url="", tenant_slug="", secret_cipher=""),
                      wl.InstanceIn(name="Büro", warehouse_code="HQ", base_url="https://wms.example.com", tenant_slug="hq",
                                    secret="x" * 40))

    def test_the_live_board_lists_no_office(self):
        board = live_board(user=self.admin, db=self.db)
        codes = {w.get("code") or w.get("warehouse_code") for w in board["warehouses"]}
        self.assertNotIn("HQ", codes)
        self.assertIn("W1", codes)

    def test_meta_for_the_pages(self):
        from backend.routers.org import meta
        m = meta(user=self.rm, db=self.db)
        self.assertEqual((m["regions"], m["my_tier"], m["role_tiers"]["office_admin"]), (["鲁尔东", "鲁尔西", "南部"], "region", "office"))
        self.assertEqual(m["exempt_roles"], ["ceo", "chair"])

    def test_regions_are_a_validated_list(self):
        self.assertEqual(org.regions(), ["鲁尔东", "鲁尔西", "南部"])
        with self.assertRaises(ValueError):
            settings_store.validate({"regions": ["鲁尔东", "鲁尔东"]})
        with self.assertRaises(HTTPException):
            org.require_region("Ruhr")
        self.assertEqual(org.require_region(" 南部 "), "南部")


if __name__ == "__main__":
    unittest.main()
