"""What the customer pays for a container is returned only to the roles it is for.

Patrol 2026-11-20: the container reads had no role limit, so a team leader, a site manager and a supplier account
whose scope covers the warehouse got client_revenue through the interface (the page itself is not in their menu)."""
import unittest
from datetime import date

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.container import ContainerRecord
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.routers import containers as C


class ContainerRevenueScopeTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.db = sessionmaker(bind=engine, autoflush=False)()
        mk = lambda name, role, **kw: User(username=name, password_hash="x", display_name=name, role=role, is_active=True, **kw)
        self.users = {u.role: u for u in (mk("a", "admin"), mk("h", "hr"), mk("f", "fin"), mk("w", "wh", bound_warehouse="W1"),
                                          mk("m", "warehouse_manager", bound_warehouse="W1"), mk("t", "team_leader", bound_warehouse="W1"))}
        self.db.add_all([*self.users.values(), Warehouse(code="W1", name="One", status="active")])
        self.record = ContainerRecord(cn_no="CN-1", container_no="MSKU1234565", work_date=date(2026, 11, 20), warehouse_code="W1",
                                      biz_line="渊博", group_pay=180.0, client_revenue=420.0, worker_ids="[]")
        self.db.add(self.record)
        self.db.commit()

    def seen(self, role):
        user = self.users[role]
        rows = C.list_containers(None, None, None, 0, 200, user, self.db)
        one = C.get_container(self.record.id, user, self.db)
        self.assertEqual(len(rows), 1, role)
        self.assertEqual(rows[0]["client_revenue"], one["client_revenue"])
        return one["client_revenue"], one["group_pay"]

    def test_the_customer_price_is_for_the_roles_with_the_page_and_for_finance(self):
        for role in ("admin", "hr", "fin", "wh"):
            self.assertEqual(self.seen(role), (420.0, 180.0), role)
        for role in ("warehouse_manager", "team_leader"):
            self.assertEqual(self.seen(role), (None, 180.0), role)       # the record and the crew's pay, not the price
        self.assertEqual(C._enrich(self.record)["client_revenue"], None)  # without a reader: nobody
        self.assertNotIn("sup", C.REVENUE_ROLES)
        self.assertNotIn("worker", C.REVENUE_ROLES)


if __name__ == "__main__":
    unittest.main()
