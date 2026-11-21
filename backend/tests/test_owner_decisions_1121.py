"""Owner's decisions of 2026-11-21:
- 安全用品不一定必须工人本人签: the person confirms on the phone, or the site manager / HR confirms in person for them
  (recorded as such);
- 手机语言、账号语言、系统消息语言一致: one language per account, set by the person and chosen by HR at hiring;
- 董事长 / CEO 可以看仓库清单 (the customer rates stay hidden)."""
import unittest
from datetime import date
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.employee import Employee
from backend.models.hr_management import EmployeePPEIssue
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.routers import auth as AU
from backend.routers import employees as EM
from backend.routers import hr_management as H
from backend.routers import warehouses as W
from backend.schemas.user import clean_language


class Base_(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.db = sessionmaker(bind=engine, autoflush=False)()
        mk = lambda name, role, **kw: User(username=name, password_hash="x", display_name=name.title(), role=role,
                                           is_active=True, account_category="employee", **kw)
        self.hr, self.lead, self.other_lead = mk("hrone", "hr"), mk("lead1", "warehouse_manager", bound_warehouse="WH1"), \
            mk("lead2", "warehouse_manager", bound_warehouse="WH2")
        self.worker, self.colleague = mk("eva", "worker"), mk("omar", "worker")
        self.chair, self.ceo, self.admin = mk("chair1", "chair"), mk("ceo1", "ceo"), mk("boss", "admin")
        self.db.add_all([self.hr, self.lead, self.other_lead, self.worker, self.colleague, self.chair, self.ceo, self.admin,
                         Warehouse(code="WH1", name="One", status="active", zone="RUHR", rate_hourly=31.5, manager="Max", phone="0201"),
                         Warehouse(code="WH2", name="Two", status="active", zone="RUHR")])
        self.db.flush()
        self.eva = Employee(emp_no="YB-1", name="Eva", status="active", source_type="own", primary_warehouse="WH1", user_id=self.worker.id)
        self.omar = Employee(emp_no="YB-2", name="Omar", status="active", source_type="own", primary_warehouse="WH1", user_id=self.colleague.id)
        self.db.add_all([self.eva, self.omar])
        self.db.commit()


class EquipmentReceiptTests(Base_):
    def issue(self):
        row = EmployeePPEIssue(employee_id=self.eva.id, item_code="SHOES", item_name="Sicherheitsschuhe", size="42", quantity=1,
                               warehouse_code="WH1", issued_on=date(2026, 11, 20), status="issued", required=True, issued_by="Lead1")
        self.db.add(row)
        self.db.commit()
        return row

    def test_the_person_confirms_on_the_phone(self):
        row = self.issue()
        mine = H.my_ppe_issues(self.worker, self.db)
        self.assertEqual([(r["item_name"], r["acknowledged_at"]) for r in mine], [("Sicherheitsschuhe", None)])
        self.assertEqual(H.my_ppe_issues(self.colleague, self.db), [])                       # only one's own
        out = H.acknowledge_ppe(row.id, None, self.worker, self.db)
        self.assertEqual(out["acknowledged_by"], "Eva")
        self.assertTrue(H.my_ppe_issues(self.worker, self.db)[0]["acknowledged_at"])
        with self.assertRaises(HTTPException) as again:
            H.acknowledge_ppe(row.id, None, self.worker, self.db)
        self.assertEqual(again.exception.status_code, 409)

    def test_the_site_manager_confirms_in_person_for_someone_who_cannot_use_the_phone(self):
        row = self.issue()
        with self.assertRaises(HTTPException) as unconfirmed:                                 # only with "handed over in person"
            H.acknowledge_ppe(row.id, {}, self.lead, self.db)
        self.assertEqual((unconfirmed.exception.status_code, unconfirmed.exception.detail),
                         (422, "代本人确认前，请确认用品已经当面交到本人手里"))
        out = H.acknowledge_ppe(row.id, {"in_person": True}, self.lead, self.db)
        self.assertEqual(out["acknowledged_by"], "Lead1（当面交付，代本人确认）")

    def test_nobody_else_confirms_for_the_person(self):
        row = self.issue()
        for outsider, status in ((self.colleague, 403), (self.other_lead, 404)):
            with self.assertRaises(HTTPException) as refused:
                H.acknowledge_ppe(row.id, {"in_person": True}, outsider, self.db)
            self.assertEqual(refused.exception.status_code, status)
        out = H.acknowledge_ppe(row.id, {"in_person": True}, self.hr, self.db)               # HR may, in person
        self.assertEqual(out["acknowledged_by"], "Hrone（当面交付，代本人确认）")


class LanguageTests(Base_):
    def test_a_person_sets_their_own_language(self):
        self.assertEqual(AU.set_my_language({"lang": "de"}, self.worker, self.db), {"lang": "de"})
        self.assertEqual(self.db.get(User, self.worker.id).lang, "de")
        self.assertEqual(AU.set_my_language({"lang": "ar-EG"}, self.worker, self.db), {"lang": "ar"})
        with self.assertRaises(HTTPException) as refused:
            AU.set_my_language({"lang": "fr"}, self.worker, self.db)
        self.assertEqual(refused.exception.status_code, 422)
        self.assertEqual(self.db.get(User, self.worker.id).lang, "ar")

    def test_hr_chooses_the_language_at_hiring_and_the_first_messages_use_it(self):
        ben = Employee(emp_no="YB-3", name="Ben", status="active", source_type="own")
        self.db.add(ben)
        self.db.flush()
        account = EM._create_employee_account(self.db, ben, initial_secret="Start-2026", lang="de")
        self.assertEqual(account.lang, "de")
        cem = Employee(emp_no="YB-4", name="Cem", status="active", source_type="own")
        self.db.add(cem)
        self.db.flush()
        self.assertEqual(EM._create_employee_account(self.db, cem, initial_secret="Start-2026", lang="xx").lang, "zh")
        self.assertEqual([clean_language(v) for v in ("DE", "en_GB", "", None, "klingon")], ["de", "en", None, None, None])


class WarehouseListTests(Base_):
    def test_the_chair_and_the_ceo_read_the_list_without_rates_and_admin_fields(self):
        for user in (self.chair, self.ceo):
            with mock.patch.object(W, "_derived", return_value={}):
                rows = {r["code"]: r for r in W.list_warehouses(None, None, user, self.db)}
            self.assertEqual(set(rows), {"WH1", "WH2"})
            self.assertEqual((rows["WH1"]["zone"], rows["WH1"]["rate_hourly"], rows["WH1"]["manager"], rows["WH1"]["phone"]),
                             ("RUHR", None, None, None))
        with mock.patch.object(W, "_derived", return_value={}):
            self.assertEqual({r["code"]: r["rate_hourly"] for r in W.list_warehouses(None, None, self.admin, self.db)}["WH1"], 31.5)


if __name__ == "__main__":
    unittest.main()
