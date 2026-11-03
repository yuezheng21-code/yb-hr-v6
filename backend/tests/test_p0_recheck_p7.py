"""Recheck R-P7 (phase 0 batch 1): (1) download_department_document answered 404 in English ('Document not found');
(2) the tablet offered 「今天上班」 to a person whose placement ended yesterday (shift open 10–16 h) and then always answered
403. Now 「今天上班」 at a site that is not the person's is recorded as 待归属 (0.6 / K3), and without an employment today
only 「昨天的班下班」 is offered. Self-contained (no services/sites import) so it runs on HEAD too."""
import unittest
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.clock import ClockEvent
from backend.models.domain import CustomerContract, CustomerWarehouseLink, WorkAssignment, WorkPackage
from backend.models.employee import Employee
from backend.models.finance import Customer
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.routers import clock as C
from backend.services.access import business_date

TZ = ZoneInfo("Europe/Berlin")
BADGE = "ASDFG-HJKLY"


class RecheckP7Tests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        db = self.db = sessionmaker(bind=self.engine)()
        self.today = business_date()
        self.yesterday = self.today - timedelta(days=1)
        start = self.today - timedelta(days=60)
        db.add_all([Warehouse(code="W1", name="Lager 1", status="active"), Warehouse(code="W9", name="Lager 9", status="active")])
        self.admin = User(username="adm", password_hash="x", display_name="Admin", role="admin", is_active=True)
        db.add(self.admin)
        customer = Customer(name="Kunde")
        db.add(customer)
        db.flush()
        db.add(CustomerWarehouseLink(customer_id=customer.id, warehouse_code="W1"))
        db.flush()
        contract = CustomerContract(contract_no="C-1", customer_id=customer.id, title="C", delivery_model="aueg", effective_from=start)
        db.add(contract)
        db.flush()
        self.pkg = WorkPackage(package_no="AU-1", customer_contract_id=contract.id, customer_id=customer.id, warehouse_code="W1",
                               name="P", delivery_model="aueg", effective_from=start, status="active")
        self.emp = Employee(emp_no="V1", name="Visiting Vera", status="active", source_type="own", primary_warehouse="W9",
                            badge_code=BADGE, join_date=start)
        db.add_all([self.pkg, self.emp])
        db.flush()
        db.add(WorkAssignment(employee_id=self.emp.id, work_package_id=self.pkg.id, warehouse_code="W1", effective_from=start,
                              effective_until=self.yesterday, status="active"))
        db.add(ClockEvent(employee_id=self.emp.id, emp_name=self.emp.name, work_date=self.yesterday, clock_type="in",
                          clock_time="19:00:00", warehouse_code="W1", clock_method="kiosk"))
        db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def scan(self, choice=None):
        return C.kiosk_punch(self.db, self.admin, C.KioskBadgeIn(warehouse_code="W1", badge=BADGE, choice=choice),
                             datetime.combine(self.today, time(7, 0), tzinfo=TZ))   # 12 h after the clock-in

    def test_start_today_after_the_placement_ended_yesterday_is_recorded_not_refused(self):
        need = self.scan()
        self.assertTrue(need["needs_choice"])
        self.assertEqual([c["value"] for c in need["choices"]], ["close_previous", "start_today"])
        self.assertIn("待归属", need["message"])
        r = self.scan("start_today")                 # HEAD: HTTPException 403 「Visiting Vera 没有被分配到 W1」
        self.assertEqual(r["clock_type"], "in")
        last = self.db.scalars(select(ClockEvent).order_by(ClockEvent.id.desc())).first()
        self.assertEqual((last.work_date, last.unassigned_site, last.work_assignment_id), (self.today, True, None))
        self.assertIn("missing_clock_out", r)

    def test_without_employment_today_only_the_close_choice_is_offered(self):
        self.emp.leave_date = self.yesterday
        self.db.commit()
        need = self.scan()
        self.assertEqual([c["value"] for c in need["choices"]], ["close_previous"])   # HEAD: both, 今天上班 → 403
        r = self.scan("close_previous")
        self.assertEqual(r["clock_type"], "out")
        with self.assertRaises(HTTPException) as ctx:
            self.scan("start_today")
        self.assertEqual(ctx.exception.status_code, 403)

    def test_department_document_404_is_chinese(self):
        from backend.routers.hr_management import download_department_document
        with self.assertRaises(HTTPException) as ctx:
            download_department_document(document_id=9999, department="operations", inline=False, user=self.admin, db=self.db)
        self.assertEqual((ctx.exception.status_code, ctx.exception.detail), (404, "文件不存在"))   # HEAD: 'Document not found'


if __name__ == "__main__":
    unittest.main()
