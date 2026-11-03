"""实施总计划 0.17 (a) code bits (K25, A:0.7, B§3.6): a supplier's person who clocks in is recorded as always — never
refused — with a red alert to HR, the operations director and the site leads (once per person and day) until the
supplier is classified; suppliers get a relationship field (lent_to_us / subcontract / non_compliant)."""
import unittest
from datetime import date, datetime
from zoneinfo import ZoneInfo

from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.clock import ClockEvent
from backend.models.employee import Employee
from backend.models.message import SystemMessage
from backend.models.supplier import SUPPLIER_RELATIONSHIPS, Supplier
from backend.models.warehouse import Warehouse
from backend.routers import clock as C
from backend.schemas.supplier import SupplierCreate, SupplierOut, SupplierUpdate

TZ = ZoneInfo("Europe/Berlin")


class SupplierPunchAlertTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.wh = Warehouse(code="W1", name="Lager 1", status="active")
        self.supplier = Supplier(code="SUP-1", name="Personal Partner GmbH")
        self.db.add_all([self.wh, self.supplier])
        self.db.flush()
        self.sup_emp = Employee(emp_no="S1", name="Sam Supplier", status="active", source_type="supplier",
                                supplier_id=self.supplier.id, primary_warehouse="W1")
        self.own = Employee(emp_no="E1", name="Olga Own", status="active", source_type="own", primary_warehouse="W1")
        self.db.add_all([self.sup_emp, self.own])
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def punch(self, emp, kind, when):
        return C._punch(self.db, emp, kind, self.wh, [], when, latitude=None, longitude=None, accuracy_m=None,
                        distance_m=None, method="kiosk")

    def alerts(self):
        return self.db.scalars(select(SystemMessage).where(SystemMessage.subject.like("[红色提醒] 供应商人员打卡%"))).all()

    def test_supplier_clock_in_is_recorded_with_a_red_alert(self):
        r = self.punch(self.sup_emp, "in", datetime(2026, 11, 3, 6, 0, tzinfo=TZ))
        self.assertEqual(r["clock_type"], "in")
        self.assertEqual(self.db.scalar(select(ClockEvent.employee_id)), self.sup_emp.id)   # recorded, not refused
        alerts = self.alerts()
        self.assertEqual({(m.recipient_role, m.priority, m.msg_type) for m in alerts if m.recipient_role},
                         {("hr", "urgent", "alert"), ("operations_director", "urgent", "alert")})
        self.assertIn("未分类", alerts[0].body)
        self.assertIn("Personal Partner GmbH", alerts[0].body)

    def test_once_per_person_and_day(self):
        self.punch(self.sup_emp, "in", datetime(2026, 11, 3, 6, 0, tzinfo=TZ))
        self.punch(self.sup_emp, "out", datetime(2026, 11, 3, 10, 0, tzinfo=TZ))
        self.punch(self.sup_emp, "in", datetime(2026, 11, 3, 10, 30, tzinfo=TZ))
        self.assertEqual(len([m for m in self.alerts() if m.recipient_role == "hr"]), 1)
        self.punch(self.sup_emp, "out", datetime(2026, 11, 3, 14, 0, tzinfo=TZ))
        self.punch(self.sup_emp, "in", datetime(2026, 11, 4, 6, 0, tzinfo=TZ))
        self.assertEqual(len([m for m in self.alerts() if m.recipient_role == "hr"]), 2)

    def test_own_staff_and_classified_lent_to_us_raise_no_alert(self):
        self.punch(self.own, "in", datetime(2026, 11, 3, 6, 0, tzinfo=TZ))
        self.supplier.relationship = "lent_to_us"
        self.db.commit()
        self.punch(self.sup_emp, "in", datetime(2026, 11, 3, 6, 5, tzinfo=TZ))
        self.assertEqual(self.alerts(), [])
        self.assertEqual(len(self.db.scalars(select(ClockEvent)).all()), 2)

    def test_subcontract_and_non_compliant_still_alert(self):
        for i, rel in enumerate(("subcontract", "non_compliant")):
            self.supplier.relationship = rel
            self.db.commit()
            self.punch(self.sup_emp, "in", datetime(2026, 11, 3 + i, 6, 0, tzinfo=TZ))
            if i == 0:
                self.punch(self.sup_emp, "out", datetime(2026, 11, 3, 14, 0, tzinfo=TZ))
        bodies = [m.body for m in self.alerts() if m.recipient_role == "hr"]
        self.assertEqual(len(bodies), 2)
        self.assertIn(SUPPLIER_RELATIONSHIPS["subcontract"], bodies[0])

    def test_relationship_field_in_the_supplier_api(self):
        self.assertIsNone(SupplierCreate(code="X", name="X").relationship)
        self.assertEqual(SupplierUpdate(relationship="subcontract").model_dump(exclude_unset=True), {"relationship": "subcontract"})
        with self.assertRaises(ValidationError):
            SupplierUpdate(relationship="partner")
        self.supplier.relationship = "non_compliant"
        self.db.commit()
        self.assertEqual(SupplierOut.model_validate(self.supplier).relationship, "non_compliant")
        self.assertEqual(set(SUPPLIER_RELATIONSHIPS), {"lent_to_us", "subcontract", "non_compliant"})


if __name__ == "__main__":
    unittest.main()
