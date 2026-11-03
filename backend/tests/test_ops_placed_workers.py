"""Piece records of people placed at the WMS's warehouse only through a work package are taken, not silently dropped.

Finding (round 11a, docs/HR与WMS仓库打通方案.md 3.d): the WMS gate and the downlink roster admit everyone who may work at
the warehouse that day — home or secondary warehouse, or an active placement there (employee_site_codes). The HR push
endpoint (/api/v1/ops/ingest, the same as /api/v1/ext/operations) only admitted home / secondary warehouse. A worker
placed at W1 only through a WorkAssignment passed the WMS gate, but every record they did was refused as a per-record
error inside an HTTP 200, and the WMS outbox counted it as sent: their piece records vanished.

Now the source warehouse also admits a person on the record's work date when one of their placements there covers that
date (planned / active, or completed for its past days — a late push). Everyone else is still refused per record, in
the response's errors list (the WMS treats those as not sent). Idempotency is unchanged: a resend creates nothing."""
import unittest
from datetime import date, timedelta
from unittest import mock

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.domain import CustomerContract, CustomerWarehouseLink, WorkAssignment, WorkPackage
from backend.models.employee import Employee
from backend.models.finance import Customer
from backend.models.operation import IngestSource, OperationLog
from backend.models.warehouse import Warehouse
from backend.routers import external, operations
from backend.routers.operations import _hash_key
from backend.seed.init_data import seed_operation_types

KEY = "wms-key-placed-workers"
START = date(2026, 10, 1)


class PlacedWorkerRecordsTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        db = self.db = sessionmaker(bind=self.engine)()
        db.add_all([Warehouse(code="W1", name="Essen"), Warehouse(code="W2", name="Dortmund")])
        self.home = Employee(emp_no="E1", name="Ann", status="active", source_type="own", primary_warehouse="W1")
        self.placed = Employee(emp_no="E2", name="Ben", status="active", source_type="own", primary_warehouse="W2")
        self.elsewhere = Employee(emp_no="E3", name="Cem", status="active", source_type="own", primary_warehouse="W2")
        self.ended = Employee(emp_no="E4", name="Dana", status="active", source_type="own", primary_warehouse="W2")
        self.cancelled = Employee(emp_no="E5", name="Emil", status="active", source_type="own", primary_warehouse="W2")
        db.add_all([self.home, self.placed, self.elsewhere, self.ended, self.cancelled])
        customer = Customer(name="Kunde A GmbH")
        db.add(customer)
        db.flush()
        db.add(CustomerWarehouseLink(customer_id=customer.id, warehouse_code="W1"))
        contract = CustomerContract(contract_no="C-1", customer_id=customer.id, title="Retouren", delivery_model="werkvertrag",
                                    effective_from=date(2026, 1, 1))
        db.add(contract)
        db.flush()
        pkg = WorkPackage(package_no="WP-W1", customer_contract_id=contract.id, customer_id=customer.id, warehouse_code="W1",
                          name="Retouren Essen", delivery_model="werkvertrag", effective_from=date(2026, 1, 1), status="active")
        db.add(pkg)
        db.flush()
        db.add_all([
            WorkAssignment(employee_id=self.placed.id, work_package_id=pkg.id, warehouse_code="W1", effective_from=START, status="active"),
            WorkAssignment(employee_id=self.ended.id, work_package_id=pkg.id, warehouse_code="W1", effective_from=date(2026, 9, 1),
                           effective_until=date(2026, 9, 30), status="completed"),
            WorkAssignment(employee_id=self.cancelled.id, work_package_id=pkg.id, warehouse_code="W1", effective_from=START,
                           status="cancelled"),
        ])
        # a paired WMS's push key: bound to W1
        db.add(IngestSource(name="WMS · Kunde A Essen", system="generic", key_prefix="k", key_hash=_hash_key(KEY),
                            default_warehouse="W1", enabled=True, scopes="ops:write"))
        db.commit()
        seed_operation_types(db)
        db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    @staticmethod
    def rec(emp_no, day, ref, qty=10):
        return {"emp_no": emp_no, "operator": emp_no, "work_date": day, "op": "vas_relabel", "qty": qty,
                "warehouse_code": "W1", "external_ref": f"wms:W1:{ref}"}

    def push(self, records, via_ext=False):
        if via_ext:
            return external.push_operations(payload={"records": records}, x_api_key=KEY, dry_run=False, db=self.db)
        return operations.ingest(payload={"records": records}, x_api_key=KEY, dry_run=False, db=self.db)

    def logged(self) -> dict:
        return dict(self.db.execute(select(OperationLog.emp_no, func.sum(OperationLog.qty)).group_by(OperationLog.emp_no)).all())

    def test_a_worker_placed_only_through_a_work_package_keeps_their_piece_records(self):
        out = self.push([self.rec("E1", "2026-11-02", 1, 5), self.rec("E2", "2026-11-02", 2, 7)])
        self.assertEqual((out["created"], out["errors"]), (2, []))
        self.assertEqual(self.logged(), {"E1": 5, "E2": 7})
        row = self.db.scalar(select(OperationLog).where(OperationLog.emp_no == "E2"))
        self.assertEqual((row.employee_id, row.warehouse_code, row.status), (self.placed.id, "W1", "pending"))  # 待确认

    def test_the_old_rule_reproduces_the_loss(self):
        """Without the placement windows (the rule before the fix) the same push answers 200 with the placed worker's
        record as a per-record error — what the WMS outbox counted as sent."""
        with mock.patch.object(operations, "_placement_windows", lambda db, code: {}):
            out = self.push([self.rec("E2", "2026-11-02", 3, 7)])
        self.assertEqual(out["created"], 0)
        self.assertEqual(out["errors"], [{"row": 1, "error": "员工不在当前账户的数据范围内"}])
        self.assertEqual(self.logged(), {})

    def test_only_the_days_a_placement_covers_and_never_other_sites(self):
        out = self.push([
            self.rec("E2", "2026-09-30", 10),      # the day before E2's placement starts
            self.rec("E2", (START + timedelta(days=3)).isoformat(), 11),
            self.rec("E3", "2026-11-02", 12),      # works at W2, never placed at W1
            self.rec("E4", "2026-09-15", 13),      # completed placement: its past days still count (late push)
            self.rec("E4", "2026-10-15", 14),      # after it ended
            self.rec("E5", "2026-11-02", 15),      # a cancelled placement never covered anything
        ])
        self.assertEqual(out["created"], 2)
        self.assertEqual(sorted(e["row"] for e in out["errors"]), [1, 3, 5, 6])  # listed per record: the WMS keeps them
        self.assertTrue(all(e["error"] == "员工不在当前账户的数据范围内" for e in out["errors"]))
        self.assertEqual(self.logged(), {"E2": 10, "E4": 10})

    def test_resend_counts_once_and_ext_endpoint_follows_the_same_rule(self):
        batch = [self.rec("E2", "2026-11-02", 20, 4)]
        self.assertEqual(self.push(batch)["created"], 1)
        again = self.push(batch, via_ext=True)                     # the WMS outbox resends after a timeout
        self.assertEqual((again["created"], again["duplicates"], again["errors"]), (0, 1, []))
        self.assertEqual(self.push([self.rec("E2", "2026-11-03", 21, 6)], via_ext=True)["created"], 1)
        self.assertEqual(self.logged(), {"E2": 10})
        # dry run admits the same people and writes nothing
        dry = operations.ingest(payload={"records": [self.rec("E2", "2026-11-04", 22)]}, x_api_key=KEY, dry_run=True, db=self.db)
        self.assertEqual((dry["would_create"], dry["errors"]), (1, []))
        self.assertEqual(self.logged(), {"E2": 10})


if __name__ == "__main__":
    unittest.main()
