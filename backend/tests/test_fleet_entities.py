"""车辆归属与集团内租车: an asset belongs to one GmbH (所属公司) and may be used by a sister (使用公司); the monthly
intercompany rent shows up in the group statement (full month, pro rata by days), is invoiced once per pair and month
together with leasing hours, a GmbH cannot rent to itself, and assets with a TÜV / insurance date soon reach 行政's inbox."""
import json
import unittest
from datetime import date, timedelta
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.admin_workspace import AdminManagedAsset
from backend.models.audit_log import AuditLog
from backend.models.domain import CustomerContract, WorkAssignment, WorkPackage
from backend.models.employee import Employee
from backend.models.finance import Customer, Invoice
from backend.models.group import LegalEntity
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.routers import admin_flows as F
from backend.routers import finance as FIN
from backend.routers import inbox as I
from backend.services import group as G
from backend.services.access import business_date

SETTINGS = {"company_name": "Gruppe", "company_address": "Zentrale 1", "company_representative": "GF", "social_rate": 0.21,
            "vacation_rate": 0.10, "sick_rate": 0.05, "intercompany_markup": 0.05, "intercompany_tax_treatment": "domestic_standard",
            "vat_rate": 0.19, "invoice_payment_days": 14, "company_timezone": "Europe/Berlin", "holiday_state": "NW"}


class FleetEntityTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.settings = dict(SETTINGS)
        mock.patch("backend.services.settings_store.get_all", side_effect=lambda: self.settings).start()
        mock.patch("backend.services.settings_store.get", side_effect=lambda k: self.settings.get(k)).start()
        self.admin = User(username="adm", password_hash="x", display_name="行政", role="admin")
        self.fin = User(username="fin", password_hash="x", display_name="Fin", role="fin")
        self.db.add_all([self.admin, self.fin])
        self.db.commit()
        G.seed(self.db)
        self.db.commit()
        self.yb = self.db.scalar(select(LegalEntity).where(LegalEntity.code == "YUANBO"))
        self.r579 = self.db.scalar(select(LegalEntity).where(LegalEntity.code == "RENTAL579"))
        self.r579.aueg_permit_no, self.r579.aueg_permit_unlimited = "AÜG-1", True
        self.yb.address, self.yb.vat_id = "Yuanstr. 1, 40210 Düsseldorf", "DE111"
        self.r579.address, self.r579.vat_id = "Rentalstr. 2, 40210 Düsseldorf", "DE222"
        self.db.commit()

    def tearDown(self):
        mock.patch.stopall()
        self.db.close()
        self.engine.dispose()

    def _van(self, **kw):
        body = {"asset_type": "vehicle", "name": "Sprinter 1", "asset_code": "D-RS 579", "owner_entity_id": self.r579.id,
                "user_entity_id": self.yb.id, "intercompany_rent_monthly": 450, "start_date": date(2026, 1, 1), **kw}
        return F.create_asset(F.AssetCreate(**body), self.admin, self.db)

    def _pair(self, st, lender, borrower):
        return next((p for p in st["pairs"] if p["lender"]["id"] == lender.id and p["borrower"]["id"] == borrower.id), None)

    def test_rent_full_month_and_pro_rata(self):
        van = self._van()
        self.assertEqual((van["owner_entity_id"], van["user_entity_id"], van["intercompany_rent_monthly"]), (self.r579.id, self.yb.id, 450))
        st = G.statement(self.db, "2026-10")
        self.assertEqual(len(st["vehicle_rentals"]), 1)
        line = st["vehicle_rentals"][0]
        self.assertEqual((line["asset"], line["owner"]["code"], line["user"]["code"], line["days"], line["rent_monthly"], line["amount"]),
                         ("Sprinter 1", "RENTAL579", "YUANBO", 31, 450, 450))
        pair = self._pair(st, self.r579, self.yb)
        self.assertEqual((pair["charge"], pair["rent"], pair["total"], pair["lines"]), (0.0, 450, 450, []))  # rent only, no leasing hours
        # a second van handed over on 16.11.: 15 of 30 days → half the rent; the first one still counts in full
        self._van(name="Sprinter 2", asset_code="D-RS 580", start_date=date(2026, 11, 16))
        st = G.statement(self.db, "2026-11")
        by_name = {v["asset"]: v for v in st["vehicle_rentals"]}
        self.assertEqual((by_name["Sprinter 2"]["days"], by_name["Sprinter 2"]["amount"], by_name["Sprinter 2"]["full_month"]), (15, 225.0, False))
        self.assertEqual(by_name["Sprinter 1"]["amount"], 450)
        self.assertEqual(self._pair(st, self.r579, self.yb)["total"], 675)
        # returned on 10.10. → 10 of 31 days; not yet started or 待启用 → nothing
        row = self.db.get(AdminManagedAsset, van["id"])
        row.end_date = date(2026, 10, 10)
        self.db.commit()
        self.assertEqual(G.statement(self.db, "2026-10")["vehicle_rentals"][0]["amount"], round(450 * 10 / 31, 2))
        self.assertEqual(G.statement(self.db, "2026-12")["vehicle_rentals"][0]["asset"], "Sprinter 2")
        self.assertEqual(len(G.statement(self.db, "2026-12")["vehicle_rentals"]), 1)

    def test_same_company_or_missing_company_rejects_rent(self):
        with self.assertRaises(HTTPException) as cm:
            self._van(user_entity_id=self.r579.id)
        self.assertEqual(cm.exception.status_code, 422)
        with self.assertRaises(HTTPException) as cm:
            self._van(user_entity_id=None)
        self.assertEqual(cm.exception.status_code, 422)
        with self.assertRaises(HTTPException) as cm:
            self._van(owner_entity_id=999)
        self.assertEqual(cm.exception.status_code, 422)
        # the own car of a company: allowed without rent, never a statement line
        own = self._van(user_entity_id=self.r579.id, intercompany_rent_monthly=None)
        st = G.statement(self.db, "2026-10")
        self.assertEqual(st["vehicle_rentals"], [])
        self.assertIsNone(self._pair(st, self.r579, self.r579))
        # switching the user to the owner while a rent is stored is rejected too
        van = self._van()
        with self.assertRaises(HTTPException) as cm:
            F.update_asset(van["id"], F.AssetUpdate(user_entity_id=self.r579.id), self.admin, self.db)
        self.assertEqual(cm.exception.status_code, 422)
        self.assertEqual(self.db.get(AdminManagedAsset, van["id"]).user_entity_id, self.yb.id)
        # a sister using the car without rent is listed as a hint (free use between sister GmbHs), not billed
        F.update_asset(own["id"], F.AssetUpdate(user_entity_id=self.yb.id), self.admin, self.db)
        st = G.statement(self.db, "2026-10")
        self.assertEqual(len(st["vehicle_rentals"]), 1)
        self.assertTrue(any("没填月租" in h for h in st["vehicle_hints"]))
        # list filter by owner / user company; changes are audit-logged
        self.assertEqual(len(F.list_assets(asset_type=None, q=None, owner_entity_id=self.r579.id, user_entity_id=None, user=self.admin, db=self.db)), 2)
        self.assertEqual(len(F.list_assets(asset_type=None, q=None, owner_entity_id=None, user_entity_id=self.yb.id, user=self.admin, db=self.db)), 2)
        self.assertEqual(F.list_assets(asset_type=None, q=None, owner_entity_id=self.yb.id, user_entity_id=None, user=self.admin, db=self.db), [])
        self.assertTrue(self.db.scalar(select(AuditLog).where(AuditLog.action == "admin_asset_create", AuditLog.detail.like("%月租 450.00%"))))

    def test_invoice_has_kfz_line_and_is_not_duplicated(self):
        self._van()
        inv = G.create_intercompany_invoice(self.db, "2026-10", self.r579.id, self.yb.id, self.fin)
        self.db.commit()
        lines = json.loads(inv.lines)
        self.assertEqual([l["description"] for l in lines], ["Kfz-Miete Sprinter 1 D-RS 579 10/2026"])
        self.assertEqual((inv.entity_id, inv.customer_name, inv.net, inv.vat_rate), (self.r579.id, "Yuan Bo GmbH", 450, 0.19))
        self.assertTrue(inv.notes.startswith("Konzernüberlassung 2026-10"))
        self.assertEqual(self._pair(G.statement(self.db, "2026-10"), self.r579, self.yb)["invoice_id"], inv.id)
        with self.assertRaises(ValueError):
            G.create_intercompany_invoice(self.db, "2026-10", self.r579.id, self.yb.id, self.fin)
        self.assertEqual(len(self.db.scalars(select(Invoice)).all()), 1)
        # pro-rata month: one flat line that says so; Organschaft setting → no VAT, as for leasing
        self.settings["intercompany_tax_treatment"] = "no_vat"
        self._van(name="Sprinter 2", asset_code="D-RS 580", start_date=date(2026, 11, 16))
        inv = G.create_intercompany_invoice(self.db, "2026-11", self.r579.id, self.yb.id, self.fin)
        self.db.commit()
        descs = [l["description"] for l in json.loads(inv.lines)]
        self.assertIn("Kfz-Miete Sprinter 1 D-RS 579 11/2026", descs)
        self.assertIn("Kfz-Miete Sprinter 2 D-RS 580 16.–30.11.2026 (anteilig 15/30 Tage)", descs)   # the row's own days
        self.assertEqual((inv.net, inv.vat_rate, inv.tax_treatment), (675, 0.0, "no_vat"))

    def test_leasing_and_rent_share_one_invoice(self):
        cust = Customer(name="Amazon EU", address="Lagerweg 1, 40210 Düsseldorf", country="DE", is_active=True)
        self.db.add(cust)
        self.db.commit()
        contract = CustomerContract(contract_no="C-YB-1", entity_id=self.yb.id, customer_id=cust.id, title="Container", delivery_model="werkvertrag",
                                    effective_from=date(2026, 1, 1), status="active")
        self.db.add(contract)
        self.db.commit()
        from backend.models.warehouse import Warehouse
        self.db.add(Warehouse(code="W1", name="Lager 1", status="active"))
        self.db.commit()
        pkg = WorkPackage(package_no="P1", customer_contract_id=contract.id, customer_id=cust.id, warehouse_code="W1", name="Entladung",
                          delivery_model="werkvertrag", effective_from=date(2026, 1, 1), status="active")
        self.db.add(pkg)
        self.db.commit()
        emp = Employee(emp_no="R1", name="Rental Worker", status="active", source_type="own", entity_id=self.r579.id, hourly_rate=15)
        self.db.add(emp)
        self.db.commit()
        self.db.add(WorkAssignment(employee_id=emp.id, work_package_id=pkg.id, warehouse_code="W1", effective_from=date(2026, 10, 1), status="active"))
        self.db.add(Timesheet(ts_no="T1", employee_id=emp.id, emp_no=emp.emp_no, emp_name=emp.name, work_date=date(2026, 10, 5), warehouse_code="W1",
                              hours=8, base_rate=15, amount_hourly=120, amount_total=120, settlement_type="hourly", approval_status="booked",
                              source_type="own", work_package_id=pkg.id))
        self.db.commit()
        self._van()
        st = G.statement(self.db, "2026-10")
        self.assertEqual(len(st["pairs"]), 1)  # leasing and rent of the same lender → borrower are one pair
        pair = st["pairs"][0]
        self.assertEqual((pair["charge"], pair["rent"]), (round(120 * 1.36 * 1.05, 2), 450))
        self.assertEqual(pair["total"], round(pair["charge"] + 450, 2))
        inv = G.create_intercompany_invoice(self.db, "2026-10", self.r579.id, self.yb.id, self.fin)
        self.db.commit()
        descs = [l["description"] for l in json.loads(inv.lines)]
        self.assertTrue(descs[0].startswith("Arbeitnehmerüberlassung Rental Worker"))
        self.assertEqual(descs[-1], "Kfz-Miete Sprinter 1 D-RS 579 10/2026")
        self.assertAlmostEqual(inv.net, pair["total"], places=1)
        self.assertIn("Kfz-Miete", inv.notes)
        with self.assertRaises(ValueError):
            G.create_intercompany_invoice(self.db, "2026-10", self.r579.id, self.yb.id, self.fin)

    def test_rent_added_after_invoice_is_flagged(self):
        # an invoice already exists for the pair (e.g. leasing only) and the van is entered afterwards: no second invoice, a warning
        cust = G.group_customer(self.db, self.yb, "fin")
        self.db.add(Invoice(entity_id=self.r579.id, customer_id=cust.id, customer_name=cust.name, period_from=date(2026, 10, 1),
                            period_to=date(2026, 10, 31), lines=json.dumps([{"description": "Arbeitnehmerüberlassung X", "qty": 1, "unit": "Std.",
                                                                             "unit_price": 10}]), net=10, vat=1.9, gross=11.9, status="draft",
                            notes="Konzernüberlassung 2026-10 – Verrechnung"))
        self.db.commit()
        self._van()
        pair = self._pair(G.statement(self.db, "2026-10"), self.r579, self.yb)
        self.assertTrue(pair["invoice_id"])
        self.assertTrue(any("还没有车辆租金" in w for w in pair["warnings"]))
        with self.assertRaises(ValueError):
            G.create_intercompany_invoice(self.db, "2026-10", self.r579.id, self.yb.id, self.fin)

    def test_http_statement_csv_and_asset_routes(self):
        """Through the real routes: the statement with vehicle lines serialises, the CSV carries the rent row,
        the asset list filters by company and a same-company rent comes back as 422."""
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from backend.database import get_db
        from backend.middleware.auth import get_current_user
        from backend.routers import group as GR
        app = FastAPI()
        app.include_router(GR.router)
        app.include_router(F.router)
        app.dependency_overrides[get_db] = lambda: self.db
        admin = self.admin
        app.dependency_overrides[get_current_user] = lambda: admin
        with TestClient(app) as client:
            r = client.post("/api/v1/admin-workspace/assets", json={"asset_type": "vehicle", "name": "Sprinter 1", "asset_code": "D-RS 579",
                                                                     "owner_entity_id": self.r579.id, "user_entity_id": self.yb.id,
                                                                     "intercompany_rent_monthly": 450, "start_date": "2026-01-01"})
            self.assertEqual(r.status_code, 201, r.text)
            bad = client.post("/api/v1/admin-workspace/assets", json={"asset_type": "vehicle", "name": "X", "owner_entity_id": self.yb.id,
                                                                       "user_entity_id": self.yb.id, "intercompany_rent_monthly": 100})
            self.assertEqual(bad.status_code, 422)
            self.assertEqual(len(client.get(f"/api/v1/admin-workspace/assets?owner_entity_id={self.r579.id}").json()), 1)
            self.assertEqual(client.get(f"/api/v1/admin-workspace/assets?user_entity_id={self.r579.id}").json(), [])
            st = client.get("/api/v1/group/intercompany/2026-10")
            self.assertEqual(st.status_code, 200, st.text)
            v = st.json()["vehicle_rentals"][0]
            self.assertEqual((v["from"], v["to"], v["amount"]), ("2026-10-01", "2026-10-31", 450))
            csv_text = client.get("/api/v1/group/intercompany/2026-10/csv").content.decode("utf-8-sig")
            self.assertIn("Kfz-Miete Sprinter 1 D-RS 579", csv_text)
            self.assertIn("450,00", csv_text)

    def test_asset_due_soon_reaches_admin_inbox(self):
        today = business_date()
        self._van(next_action_date=today + timedelta(days=10))
        self._van(name="Sprinter 9", next_action_date=today + timedelta(days=60))                   # not yet
        self._van(name="Altwagen", next_action_date=today - timedelta(days=1), status="ended",
                  end_date=today - timedelta(days=30))                                            # returned: no reminder
        groups = {g["key"]: g for g in I.inbox(self.admin, self.db)["groups"]}
        assets = groups["assets"]
        self.assertEqual(assets["count"], 1)
        item = assets["items"][0]
        self.assertEqual((item["title"], item["sev"], item["href"], item["at"]), ("车辆：Sprinter 1", "warn", "/admin-flows?tab=assets",
                                                                                   (today + timedelta(days=10)).isoformat()))
        self.assertIn("10 天后到期", item["sub"])
        self.assertNotIn("assets", {g["key"] for g in I.inbox(self.fin, self.db)["groups"]})  # the register is admin-only


    # ── round-7 review: per-asset billing, no in-place rewrite of past months, rent needs a start date ──────────────
    def _cdw(self):
        cdw = self.db.scalar(select(LegalEntity).where(LegalEntity.code == "CDW"))
        cdw.address = "CDW-Str. 3, 40210 Düsseldorf"
        self.db.commit()
        return cdw

    def test_reassigned_vehicle_month_is_not_invoiced_twice(self):
        """A van-month already invoiced to Yuan Bo stays billed there when the register later names CDW as user:
        no R579 → CDW rent for that month, no second invoice for the same 'Kfz-Miete … 09/2026'."""
        cdw = self._cdw()
        van = self._van(name="Sprinter", asset_code="D-RS 1")
        inv = G.create_intercompany_invoice(self.db, "2026-09", self.r579.id, self.yb.id, self.fin)
        self.db.commit()
        self.assertEqual([(l["description"], l["asset_id"]) for l in json.loads(inv.lines)], [("Kfz-Miete Sprinter D-RS 1 09/2026", van["id"])])
        row = self.db.get(AdminManagedAsset, van["id"])          # an edit made in place before the guard existed
        row.user_entity_id = cdw.id
        self.db.commit()
        st = G.statement(self.db, "2026-09")
        self.assertIsNone(self._pair(st, self.r579, cdw))
        line = st["vehicle_rentals"][0]
        self.assertEqual(line["invoice_id"], inv.id)
        self.assertTrue(any(f"发票 #{inv.id}" in w and "不再计入" in w for w in line["warnings"]))
        with self.assertRaises(ValueError):
            G.create_intercompany_invoice(self.db, "2026-09", self.r579.id, cdw.id, self.fin)
        self.assertEqual(len(self.db.scalars(select(Invoice)).all()), 1)
        # a month nobody invoiced yet follows the register as before
        self.assertEqual(self._pair(G.statement(self.db, "2026-10"), self.r579, cdw)["rent"], 450)

    def test_second_van_after_invoice_is_flagged_per_asset(self):
        """Van A is on the pair's invoice; van B registered afterwards for the same month is named as missing (one rent
        line does not cover every asset), and the warning goes away once the line is added by hand as told."""
        cdw = self._cdw()
        self._van(name="Van A", asset_code="D-A 1", user_entity_id=cdw.id, intercompany_rent_monthly=500, start_date=date(2026, 7, 1))
        inv = G.create_intercompany_invoice(self.db, "2026-07", self.r579.id, cdw.id, self.fin)
        self.db.commit()
        self.assertEqual((inv.net, inv.gross), (500, 595))
        self.assertEqual(self._pair(G.statement(self.db, "2026-07"), self.r579, cdw)["warnings"], [])
        self._van(name="Van B", asset_code="D-B 2", user_entity_id=cdw.id, intercompany_rent_monthly=500, start_date=date(2026, 7, 1))
        pair = self._pair(G.statement(self.db, "2026-07"), self.r579, cdw)
        self.assertEqual((pair["rent"], pair["invoice_id"]), (1000, inv.id))
        warn = [w for w in pair["warnings"] if "还没有车辆租金" in w]
        self.assertEqual(len(warn), 1)
        self.assertIn("「Kfz-Miete Van B D-B 2 07/2026」€500.00", warn[0])
        self.assertNotIn("Van A", warn[0])
        with self.assertRaises(ValueError):
            G.create_intercompany_invoice(self.db, "2026-07", self.r579.id, cdw.id, self.fin)
        # finance edits the draft in 甲方账单 (the edit drops asset_id) and adds van B's line exactly as the warning says
        lines = [{k: v for k, v in l.items() if k != "asset_id"} for l in json.loads(inv.lines)]
        lines.append({"description": "Kfz-Miete Van B D-B 2 07/2026", "qty": 1, "unit": "Monat", "unit_price": 500})
        inv.lines = json.dumps(lines, ensure_ascii=False)
        self.db.commit()
        pair = self._pair(G.statement(self.db, "2026-07"), self.r579, cdw)
        self.assertEqual(pair["warnings"], [])
        self.assertEqual({v["asset"]: v["invoice_id"] for v in pair["vehicle_lines"]}, {"Van A": inv.id, "Van B": inv.id})

    def test_update_asset_refuses_rewriting_past_or_invoiced_months(self):
        """Handover / new price of a van that already counted for earlier months: 422 with the way to do it (end this row,
        register a new one); that way splits the handover month by days. A row starting this month can still be corrected."""
        mock.patch("backend.routers.admin_flows.business_date", return_value=date(2026, 11, 5)).start()
        cdw = self._cdw()
        van = self._van()                                                    # R579 → Yuan Bo since 01.01.2026, 450 €
        for change in ({"user_entity_id": cdw.id}, {"intercompany_rent_monthly": 500}, {"owner_entity_id": cdw.id},
                       {"user_entity_id": cdw.id, "start_date": date(2026, 11, 15)}):
            with self.assertRaises(HTTPException) as cm:
                F.update_asset(van["id"], F.AssetUpdate(**change), self.admin, self.db)
            self.assertEqual(cm.exception.status_code, 422, change)
            self.assertIn("结束（退租）", cm.exception.detail)
            self.assertIn("新建资产", cm.exception.detail)
        row = self.db.get(AdminManagedAsset, van["id"])
        self.assertEqual((row.owner_entity_id, row.user_entity_id, row.intercompany_rent_monthly, row.start_date),
                         (self.r579.id, self.yb.id, 450, date(2026, 1, 1)))
        # the whole form saved again with nothing changed, and the other fields, stay editable
        F.update_asset(van["id"], F.AssetUpdate(owner_entity_id=self.r579.id, user_entity_id=self.yb.id, intercompany_rent_monthly=450.0,
                                                notes="TÜV neu"), self.admin, self.db)
        # the documented way: end the row the day before the handover, register the next one from the handover day
        F.update_asset(van["id"], F.AssetUpdate(end_date=date(2026, 11, 14), status="ended"), self.admin, self.db)
        self._van(user_entity_id=cdw.id, start_date=date(2026, 11, 15))
        st = G.statement(self.db, "2026-11")
        self.assertEqual(self._pair(st, self.r579, self.yb)["rent"], round(450 * 14 / 30, 2))
        self.assertEqual(self._pair(st, self.r579, cdw)["rent"], round(450 * 16 / 30, 2))
        self.assertEqual(self._pair(G.statement(self.db, "2026-10"), self.r579, self.yb)["rent"], 450)   # October untouched
        # a row that starts this month has not counted for any earlier month: a typo is corrected in place …
        fresh = self._van(name="Sprinter 7", asset_code="D-RS 7", start_date=date(2026, 11, 1))
        F.update_asset(fresh["id"], F.AssetUpdate(user_entity_id=cdw.id, intercompany_rent_monthly=480), self.admin, self.db)
        # … until it is on an invoice
        inv = G.create_intercompany_invoice(self.db, "2026-11", self.r579.id, cdw.id, self.fin)
        self.db.commit()
        with self.assertRaises(HTTPException) as cm:
            F.update_asset(fresh["id"], F.AssetUpdate(intercompany_rent_monthly=490), self.admin, self.db)
        self.assertIn(f"发票 #{inv.id}", cm.exception.detail)
        # the company's own car handed to a sister: the old start date is the owner's, not the sister's
        own = self._van(name="Eigen", asset_code="D-E 1", user_entity_id=self.r579.id, intercompany_rent_monthly=None)
        with self.assertRaises(HTTPException) as cm:
            F.update_asset(own["id"], F.AssetUpdate(user_entity_id=self.yb.id, intercompany_rent_monthly=300), self.admin, self.db)
        self.assertEqual(cm.exception.status_code, 422)
        self.assertIn("01.01.2026", cm.exception.detail)

    def test_rent_requires_start_date(self):
        """No start date + a rent used to mean 'rented in every month in history'; now the form refuses it and a stored
        legacy row is listed as a hint, never billed."""
        with self.assertRaises(HTTPException) as cm:
            self._van(start_date=None)
        self.assertEqual(cm.exception.status_code, 422)
        self.assertIn("开始使用（起租）", cm.exception.detail)
        legacy = F.create_asset(F.AssetCreate(asset_type="vehicle", name="Altbestand", asset_code="D-AL 1"), self.admin, self.db)
        with self.assertRaises(HTTPException) as cm:                          # the migration edit without a start date
            F.update_asset(legacy["id"], F.AssetUpdate(owner_entity_id=self.r579.id, user_entity_id=self.yb.id, intercompany_rent_monthly=300),
                           self.admin, self.db)
        self.assertIn("开始使用（起租）", cm.exception.detail)
        self.assertIsNone(self.db.get(AdminManagedAsset, legacy["id"]).intercompany_rent_monthly)
        F.update_asset(legacy["id"], F.AssetUpdate(owner_entity_id=self.r579.id, user_entity_id=self.yb.id, intercompany_rent_monthly=300,
                                                   start_date=date(2026, 10, 1)), self.admin, self.db)
        self.assertEqual(self._pair(G.statement(self.db, "2026-10"), self.r579, self.yb)["rent"], 300)
        self.assertIsNone(self._pair(G.statement(self.db, "2026-09"), self.r579, self.yb))
        # a row stored before the check (rent, no start date): not billed for 2019, a hint instead
        self.db.add(AdminManagedAsset(asset_type="vehicle", name="Ohne Datum", owner_entity_id=self.r579.id, user_entity_id=self.yb.id,
                                      intercompany_rent_monthly=300, status="active", created_by="x"))
        self.db.commit()
        st = G.statement(self.db, "2019-01")
        self.assertEqual(st["vehicle_rentals"], [])
        self.assertEqual(st["pairs"], [])
        self.assertTrue(any("Ohne Datum" in h and "开始使用（起租）" in h for h in st["vehicle_hints"]))

    # ── round-7 regressions: handover month, drafts saved in 甲方账单, text fallback, date changes ──────────────────
    def test_saved_draft_keeps_asset_id_and_the_handover_month_other_row_stays_billable(self):
        """Old row R579 → Yuan Bo to 14.09., new row R579 → CDW from 15.09. (same van). The Yuan Bo draft is saved in 甲方账单
        (Finance.jsx PUTs every line with all its keys): the rent line keeps its asset_id, so CDW's 16 days can still be invoiced."""
        cdw = self._cdw()
        old = self._van(name="Sprinter", asset_code="D-RS 1", end_date=date(2026, 9, 14), status="ended")
        new = self._van(name="Sprinter", asset_code="D-RS 1", user_entity_id=cdw.id, start_date=date(2026, 9, 15))
        inv = G.create_intercompany_invoice(self.db, "2026-09", self.r579.id, self.yb.id, self.fin)
        self.db.commit()
        sent = json.loads(inv.lines)
        self.assertEqual([l["description"] for l in sent], ["Kfz-Miete Sprinter D-RS 1 01.–14.09.2026 (anteilig 14/30 Tage)"])
        sent[0]["unit_price"] = 211                                      # finance corrects the price and saves
        out = FIN.update_invoice(inv.id, FIN.InvoiceUpdate(lines=sent, notes=inv.notes), self.fin, self.db)
        self.assertEqual([(l["asset_id"], l["amount"]) for l in out["lines"]], [(old["id"], 211)])
        # a client that leaves asset_id out keeps it while the description is the same; an asset_id the draft never had is not taken
        bare = [{k: v for k, v in l.items() if k != "asset_id"} for l in out["lines"]]
        bare.append({"description": "Reinigung", "qty": 1, "unit": "pauschal", "unit_price": 20, "asset_id": new["id"]})
        out = FIN.update_invoice(inv.id, FIN.InvoiceUpdate(lines=bare), self.fin, self.db)
        self.assertEqual([l.get("asset_id") for l in out["lines"]], [old["id"], None])
        st = G.statement(self.db, "2026-09")
        self.assertEqual(self._pair(st, self.r579, self.yb)["invoice_id"], inv.id)
        pair = self._pair(st, self.r579, cdw)
        self.assertEqual((pair["rent"], pair["invoice_id"], [v["invoice_id"] for v in pair["vehicle_lines"]]), (240, None, [None]))
        self.assertEqual(next(v for v in st["vehicle_rentals"] if v["asset_id"] == new["id"])["warnings"], [])
        inv2 = G.create_intercompany_invoice(self.db, "2026-09", self.r579.id, cdw.id, self.fin)
        self.assertEqual([(l["description"], l["asset_id"]) for l in json.loads(inv2.lines)],
                         [("Kfz-Miete Sprinter D-RS 1 15.–30.09.2026 (anteilig 16/30 Tage)", new["id"])])

    def test_text_fallback_needs_the_exact_days_of_the_row(self):
        """A rent line without asset_id (typed by hand, or an older invoice) counts only for the row whose days it names: after a
        mid-month price change the old row's pro-rata line never covers the new row of the same van, which stays flagged as
        missing until its own line is added as the warning says."""
        old = self._van(name="Sprinter", asset_code="D-RS 1", end_date=date(2026, 9, 14), status="ended")
        inv = G.create_intercompany_invoice(self.db, "2026-09", self.r579.id, self.yb.id, self.fin)
        inv.lines = json.dumps([{"description": "Kfz-Miete Sprinter D-RS 1 09/2026 (anteilig 14/30 Tage, 01.09.–14.09.2026)",  # older text
                                 "qty": 1, "unit": "pauschal", "unit_price": 210, "amount": 210}], ensure_ascii=False)
        self.db.commit()
        new = self._van(name="Sprinter", asset_code="D-RS 1", intercompany_rent_monthly=500, start_date=date(2026, 9, 15))
        billed = lambda: {v["asset_id"]: v["invoice_id"] for v in self._pair(G.statement(self.db, "2026-09"), self.r579, self.yb)["vehicle_lines"]}  # noqa: E731
        self.assertEqual(billed(), {old["id"]: inv.id, new["id"]: None})
        warn = [w for w in self._pair(G.statement(self.db, "2026-09"), self.r579, self.yb)["warnings"] if "还没有车辆租金" in w]
        self.assertEqual(len(warn), 1)
        self.assertIn("「Kfz-Miete Sprinter D-RS 1 15.–30.09.2026」€266.67", warn[0])
        lines = json.loads(inv.lines) + [{"description": "Kfz-Miete Sprinter D-RS 1 09/2026", "qty": 1, "unit": "Monat", "unit_price": 500}]
        inv.lines = json.dumps(lines, ensure_ascii=False)                # a full-month text is neither row's
        self.db.commit()
        self.assertEqual(billed(), {old["id"]: inv.id, new["id"]: None})
        lines[-1].update(description="Kfz-Miete Sprinter D-RS 1 15.–30.09.2026", unit="pauschal", unit_price=266.67)
        inv.lines = json.dumps(lines, ensure_ascii=False)
        self.db.commit()
        self.assertEqual(billed(), {old["id"]: inv.id, new["id"]: inv.id})
        self.assertFalse(any("还没有车辆租金" in w for w in self._pair(G.statement(self.db, "2026-09"), self.r579, self.yb)["warnings"]))
        # and a pro-rata text never covers a full-month row
        full = {"asset_type": "vehicle", "asset": "Van F", "plate": "D-F 1", "full_month": True,
                "from": date(2026, 10, 1), "to": date(2026, 10, 31)}
        self.assertTrue(G._rent_text_matches("Kfz-Miete Van F D-F 1 10/2026", full, "2026-10"))
        self.assertFalse(G._rent_text_matches("Kfz-Miete Van F D-F 1 10/2026 (anteilig 14/31 Tage, 01.10.–14.10.2026)", full, "2026-10"))

    def test_text_fallback_accepts_a_typed_hyphen_in_the_day_range(self):
        """Finance types the pro-rata line by hand with '-' (or spaces around the dash) instead of the label's '–': it still
        names the row's days, so the row counts as billed and the missing-rent warning goes away (else it is added twice).
        The days must still be exactly the row's, and a hyphen in the plate is not touched."""
        part = {"asset_type": "vehicle", "asset": "Sprinter", "plate": "D-RS 1", "full_month": False,
                "from": date(2026, 9, 15), "to": date(2026, 9, 30)}
        for typed in ("Kfz-Miete Sprinter D-RS 1 15.-30.09.2026", "Kfz-Miete Sprinter D-RS 1 15. - 30.09.2026",
                      "Kfz-Miete Sprinter D-RS 1 15. – 30.09.2026", "Kfz-Miete Sprinter D-RS 1 15.-30.09.2026 (anteilig 16/30 Tage)",
                      "Kfz-Miete Sprinter D-RS 1 09/2026 (anteilig 16/30 Tage, 15.09. - 30.09.2026)"):
            self.assertTrue(G._rent_text_matches(typed, part, "2026-09"), typed)
        for other in ("Kfz-Miete Sprinter D-RS 1 01.-14.09.2026", "Kfz-Miete Sprinter D-RS1 15.-30.09.2026",
                      "Kfz-Miete Sprinter D-RS 1 09/2026"):
            self.assertFalse(G._rent_text_matches(other, part, "2026-09"), other)
        # end to end: the line typed with a hyphen, as the warning asks, bills the new row of a handover month
        self._van(name="Sprinter", asset_code="D-RS 1", end_date=date(2026, 9, 14), status="ended")
        inv = G.create_intercompany_invoice(self.db, "2026-09", self.r579.id, self.yb.id, self.fin)
        self.db.commit()
        new = self._van(name="Sprinter", asset_code="D-RS 1", intercompany_rent_monthly=500, start_date=date(2026, 9, 15))
        inv.lines = json.dumps(json.loads(inv.lines) + [{"description": "Kfz-Miete Sprinter D-RS 1 15.-30.09.2026", "qty": 1,
                                                         "unit": "pauschal", "unit_price": 266.67}], ensure_ascii=False)
        self.db.commit()
        pair = self._pair(G.statement(self.db, "2026-09"), self.r579, self.yb)
        self.assertEqual({v["asset_id"]: v["invoice_id"] for v in pair["vehicle_lines"]}[new["id"]], inv.id)
        self.assertFalse(any("还没有车辆租金" in w for w in pair["warnings"]))

    def test_update_asset_refuses_date_changes_that_alter_an_invoiced_month(self):
        """开始使用 / 结束（退租） moved into a month whose rent is on an invoice (by asset_id or by its text) is refused like a change
        of company or rent; ending the row after the invoiced months — the handover way — and dates outside them stay editable."""
        mock.patch("backend.routers.admin_flows.business_date", return_value=date(2026, 11, 5)).start()
        van = self._van(name="Sprinter", asset_code="D-RS 1")                # since 01.01.2026
        inv = G.create_intercompany_invoice(self.db, "2026-09", self.r579.id, self.yb.id, self.fin)
        self.db.commit()
        changes = ({"end_date": date(2026, 9, 14), "status": "ended"}, {"start_date": date(2026, 9, 15)}, {"end_date": date(2026, 8, 31)})
        for change in changes:
            with self.assertRaises(HTTPException) as cm:
                F.update_asset(van["id"], F.AssetUpdate(**change), self.admin, self.db)
            self.assertEqual(cm.exception.status_code, 422, change)
            self.assertIn(f"09/2026 的租金已经开进发票 #{inv.id}", cm.exception.detail)
        # an older invoice whose line has no asset_id is recognised by its text the same way
        inv.lines = json.dumps([{k: v for k, v in l.items() if k != "asset_id"} for l in json.loads(inv.lines)], ensure_ascii=False)
        self.db.commit()
        with self.assertRaises(HTTPException) as cm:
            F.update_asset(van["id"], F.AssetUpdate(end_date=date(2026, 9, 14), status="ended"), self.admin, self.db)
        self.assertIn(f"发票 #{inv.id}", cm.exception.detail)
        row = self.db.get(AdminManagedAsset, van["id"])
        self.assertEqual((row.start_date, row.end_date, row.status), (date(2026, 1, 1), None, "active"))
        F.update_asset(van["id"], F.AssetUpdate(start_date=date(2026, 2, 1)), self.admin, self.db)          # September unchanged
        F.update_asset(van["id"], F.AssetUpdate(end_date=date(2026, 11, 14), status="ended"), self.admin, self.db)
        self.assertEqual(self._pair(G.statement(self.db, "2026-09"), self.r579, self.yb)["invoice_id"], inv.id)
        self.assertEqual(self._pair(G.statement(self.db, "2026-11"), self.r579, self.yb)["rent"], round(450 * 14 / 30, 2))


if __name__ == "__main__":
    unittest.main()
