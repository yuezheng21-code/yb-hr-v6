"""0.10 HR side (docs/实施总计划_打卡人员与WMS.md §3.1, K14): 自营仓 (stock) is not open — HR refuses a NEW or CHANGED
stock mode with 422; a warehouse that already is stock keeps syncing and rotating its keys (HR re-sends the current mode
on every sync). The downlink snapshot carries the warehouse's wms_mode so a WMS warehouse with an empty mode runs as HR
says (WMS tenant_mode). HR_ALLOW_OWN_STOCK=1 (tests, demos) opens stock again."""
import os
import unittest
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.models.wms_link import WmsInstance
from backend.routers import warehouses
from backend.routers import wms_links as wl
from backend.schemas.warehouse import WarehouseCreate, WarehouseUpdate
from backend.services import wms_downlink as dl
from backend.tests.test_wms_pairing import fake_request
from backend.tests.test_wms_provisioning import BASE, PLATFORM_KEY, FakeWms


class StockClosedTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        db = self.db = sessionmaker(bind=self.engine)()
        self.env = mock.patch.dict(os.environ, {"PUBLIC_URL": "", "APP_URL": "", "WMS_PLATFORM_URL": "", "WMS_PLATFORM_KEY": "",
                                                "HR_ALLOW_OWN_STOCK": ""})
        self.env.start()
        self.admin = User(username="adm", password_hash="x", display_name="Admin", role="admin")
        db.add_all([self.admin, Warehouse(code="W1", name="Essen", wms_mode="hub"),
                    Warehouse(code="S1", name="Alt-Lager", wms_mode="stock")])  # S1: a stock warehouse from before 0.10
        db.commit()
        self.wms = FakeWms()
        self.http = mock.patch.object(wl.httpx, "request", self.wms)
        self.http.start()
        wl.create_deployment(wl.DeploymentIn(name="Segen WMS", base_url=BASE + "/", platform_key=PLATFORM_KEY, is_default=True),
                             self.admin, db)

    def tearDown(self):
        self.http.stop()
        self.env.stop()
        self.db.close()
        self.engine.dispose()

    def refused(self, fn, *args, status):
        with self.assertRaises(HTTPException) as ctx:
            fn(*args)
        self.assertEqual(ctx.exception.status_code, status, ctx.exception.detail)
        return ctx.exception.detail

    def provision(self, code, **body):
        return warehouses.provision_wms(code, wl.ProvisionIn(**body), fake_request(), self.admin, self.db)

    def test_new_warehouse_as_stock_is_refused(self):
        detail = self.refused(warehouses.create_warehouse, WarehouseCreate(code="N1", name="Neu", wms_mode="stock"), self.admin,
                              self.db, status=422)
        self.assertIn("自营仓（暂不开放）", detail)
        self.assertIsNone(self.db.scalar(select(Warehouse.id).where(Warehouse.code == "N1")))
        warehouses.create_warehouse(WarehouseCreate(code="N2", name="Neu 2", wms_mode="hub"), self.admin, self.db)
        with mock.patch.dict(os.environ, {"HR_ALLOW_OWN_STOCK": "1"}):  # tests / demos only
            warehouses.create_warehouse(WarehouseCreate(code="N3", name="Demo", wms_mode="stock"), self.admin, self.db)

    def test_change_to_stock_is_refused_and_stock_kept_as_it_is_passes(self):
        self.refused(warehouses.update_warehouse, "W1", WarehouseUpdate(wms_mode="stock"), self.admin, self.db, status=422)
        self.assertEqual(self.db.scalar(select(Warehouse.wms_mode).where(Warehouse.code == "W1")), "hub")
        # the existing stock warehouse: other edits and re-sending its own mode go through
        out = warehouses.update_warehouse("S1", WarehouseUpdate(name="Alt-Lager Nord", wms_mode="stock"), self.admin, self.db)
        self.assertEqual((out.name if hasattr(out, "name") else out["name"]), "Alt-Lager Nord")
        # and it may leave stock (towards hub), never come back without the switch
        warehouses.update_warehouse("S1", WarehouseUpdate(wms_mode="hub"), self.admin, self.db)
        self.refused(warehouses.update_warehouse, "S1", WarehouseUpdate(wms_mode="stock"), self.admin, self.db, status=422)

    def test_existing_stock_warehouse_keeps_syncing_and_rotating(self):
        first = self.provision("S1")
        self.assertTrue(first["created_in_wms"])
        self.assertEqual(self.wms.tenants["s1"]["wms_mode"], "stock")
        self.provision("S1")                    # 同步
        self.provision("S1", rotate=True)       # 同步并更换密钥
        self.assertEqual(self.wms.tenants["s1"]["wms_mode"], "stock")

    def test_provision_that_would_switch_to_stock_is_refused_before_calling_the_wms(self):
        self.provision("W1")
        calls = len(self.wms.calls)
        detail = self.refused(warehouses.provision_wms, "W1", wl.ProvisionIn(wms_mode="stock"), fake_request(), self.admin,
                              self.db, status=422)
        self.assertIn("自营仓", detail)
        self.assertEqual(len(self.wms.calls), calls)  # nothing sent
        self.assertEqual(self.wms.tenants["w1"]["wms_mode"], "hub")

    def test_snapshot_carries_the_warehouse_mode(self):
        self.provision("W1")
        inst = self.db.scalar(select(WmsInstance).where(WmsInstance.warehouse_code == "W1"))
        snap = dl.build_snapshot(self.db, inst)
        self.assertEqual(snap["wms_mode"], "hub")
        self.provision("S1")
        snap_s = dl.build_snapshot(self.db, self.db.scalar(select(WmsInstance).where(WmsInstance.warehouse_code == "S1")))
        self.assertEqual(snap_s["wms_mode"], "stock")
        # the mode is part of the version: a change of mode gives a new snapshot version
        version = snap["version"]
        warehouses.update_warehouse("W1", WarehouseUpdate(wms_mode="labour"), self.admin, self.db)
        self.assertNotEqual(dl.build_snapshot(self.db, inst)["version"], version)


if __name__ == "__main__":
    unittest.main()
