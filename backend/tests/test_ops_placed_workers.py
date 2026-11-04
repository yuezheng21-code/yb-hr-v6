"""Piece records of people placed at the WMS's warehouse only through a work package are taken, not silently dropped.

Finding (round 11a, docs/HR与WMS仓库打通方案.md 3.d): the WMS gate and the downlink roster admit everyone who may work at
the warehouse that day — home or secondary warehouse, or an active placement there (employee_site_codes). The HR push
endpoint (/api/v1/ops/ingest, the same as /api/v1/ext/operations) only admitted home / secondary warehouse. A worker
placed at W1 only through a WorkAssignment passed the WMS gate, but every record they did was refused as a per-record
error inside an HTTP 200, and the WMS outbox counted it as sent: their piece records vanished.

Now the source warehouse also admits a person on the record's work date when one of their placements there covers that
date (planned / active, or completed for its past days — a late push). Everyone else is still refused per record, in
the response's errors list (the WMS treats those as not sent). Idempotency is unchanged: a resend creates nothing."""
import json
import unittest
from datetime import date, datetime, timedelta
from unittest import mock

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.audit_log import AuditLog
from backend.models.container import ContainerRecord
from backend.models.domain import CustomerContract, CustomerWarehouseLink, WorkAssignment, WorkPackage
from backend.models.employee import Employee
from backend.models.finance import Customer
from backend.models.operation import IngestSource, OperationLog
from backend.models.verification import VerificationCase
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
        # the rule before the fix had neither the placement windows nor the site of the day (sites.match_sites, which
        # since B2-P12 also admits a planned / active placement there)
        from backend.services import ops_ingest
        with mock.patch.object(operations, "_placement_windows", lambda db, code: {}), \
                mock.patch.object(ops_ingest, "site_of_the_day", lambda *args: False):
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

    # ── round 11a fix round ──
    def test_a_completed_placement_without_end_date_ends_on_its_completion_day(self):
        """Before: completed without effective_until read as open-ended, so records were taken for any later date (paid
        piece work for days nobody was placed). Now it ends on the day it was completed: the staffing audit entry that
        closed it (Europe/Berlin), else the day it was created."""
        db = self.db
        pkg = db.scalar(select(WorkPackage))
        late = Employee(emp_no="E6", name="Fritz", status="active", source_type="own", primary_warehouse="W2")
        legacy = Employee(emp_no="E7", name="Gabi", status="active", source_type="own", primary_warehouse="W2")
        db.add_all([late, legacy])
        db.flush()
        audited = WorkAssignment(employee_id=late.id, work_package_id=pkg.id, warehouse_code="W1", effective_from=date(2026, 9, 1),
                                 status="completed")
        old = WorkAssignment(employee_id=legacy.id, work_package_id=pkg.id, warehouse_code="W1", effective_from=date(2026, 9, 1),
                             status="completed", created_at=datetime(2026, 9, 20, 23, 30))   # 21 Sep in Berlin
        db.add_all([audited, old])
        db.flush()
        detail = f"employee_id={late.id}; work_package_id={pkg.id}; status="
        db.add_all([AuditLog(username="hr", action="staffing.assignment.create", target_table="work_assignments",
                             target_id=str(audited.id), detail=detail + "active", created_at=datetime(2026, 9, 1, 8)),
                    AuditLog(username="hr", action="staffing.assignment.update", target_table="work_assignments",
                             target_id=str(audited.id), detail=detail + "completed", created_at=datetime(2026, 9, 25, 22, 30)),  # 26 Sep
                    AuditLog(username="hr", action="staffing.assignment.update", target_table="work_assignments",
                             target_id=str(audited.id), detail=detail + "completed", created_at=datetime(2026, 10, 20, 9))])  # a later edit
        db.commit()
        windows = operations._placement_windows(db, "w1")
        self.assertEqual([w[:2] for w in windows[late.id]], [(date(2026, 9, 1), date(2026, 9, 26))])
        self.assertEqual([w[:2] for w in windows[legacy.id]], [(date(2026, 9, 1), date(2026, 9, 21))])
        out = self.push([self.rec("E6", "2026-09-26", 30), self.rec("E6", "2026-09-27", 31), self.rec("E6", "2026-12-01", 32),
                         self.rec("E7", "2026-09-21", 33), self.rec("E7", "2026-09-22", 34)])
        self.assertEqual(out["created"], 2)
        self.assertEqual(sorted(e["row"] for e in out["errors"]), [2, 3, 5])
        self.assertEqual(self.logged(), {"E6": 10, "E7": 10})

    def test_records_admitted_by_a_placement_carry_it(self):
        """A record exactly one placement at the source warehouse covers carries that placement and its work package
        (the invoice bills it to that package's customer); several placements: left open (ambiguous)."""
        db = self.db
        pkg = db.scalar(select(WorkPackage))
        out = self.push([self.rec("E2", "2026-11-02", 40), self.rec("E1", "2026-11-02", 41), self.rec("E4", "2026-09-15", 42)])
        self.assertEqual(out["created"], 3)
        rows = {r.emp_no: r for r in db.scalars(select(OperationLog)).all()}
        placed = db.scalar(select(WorkAssignment).where(WorkAssignment.employee_id == self.placed.id))
        ended = db.scalar(select(WorkAssignment).where(WorkAssignment.employee_id == self.ended.id))
        self.assertEqual((rows["E2"].work_assignment_id, rows["E2"].work_package_id), (placed.id, pkg.id))
        self.assertEqual((rows["E4"].work_assignment_id, rows["E4"].work_package_id), (ended.id, pkg.id))   # completed: its past days
        self.assertEqual((rows["E1"].work_assignment_id, rows["E1"].work_package_id), (None, None))          # home, no placement
        case = db.scalar(select(VerificationCase).where(VerificationCase.reference_id == rows["E2"].id))
        self.assertEqual((case.work_assignment_id, case.work_package_id), (placed.id, pkg.id))
        # a second placement at the same site on the same day: which one is unknown → nothing linked
        contract = db.scalar(select(CustomerContract))
        other = WorkPackage(package_no="WP-W1-B", customer_contract_id=contract.id, customer_id=contract.customer_id, warehouse_code="W1",
                            name="Inbound Essen", delivery_model="werkvertrag", effective_from=date(2026, 1, 1), status="active")
        db.add(other)
        db.flush()
        db.add(WorkAssignment(employee_id=self.placed.id, work_package_id=other.id, warehouse_code="W1", effective_from=START,
                              status="planned"))
        db.commit()
        self.push([self.rec("E2", "2026-11-03", 43)])
        row = db.scalar(select(OperationLog).where(OperationLog.external_ref.like("%:43")))
        self.assertEqual((row.work_assignment_id, row.work_package_id), (None, None))

    def test_home_worker_with_a_placement_at_a_site_where_another_package_runs(self):
        """Someone whose home warehouse it is may be doing another package's work there: not tied to the placement.
        With no other package at the site the placement is clear."""
        db = self.db
        pkg = db.scalar(select(WorkPackage))
        a = WorkAssignment(employee_id=self.home.id, work_package_id=pkg.id, warehouse_code="W1", effective_from=START, status="active")
        db.add(a)
        db.commit()
        self.push([self.rec("E1", "2026-11-02", 50)])
        row = db.scalar(select(OperationLog).where(OperationLog.external_ref.like("%:50")))
        self.assertEqual((row.work_assignment_id, row.work_package_id), (a.id, pkg.id))
        contract = db.scalar(select(CustomerContract))
        db.add(WorkPackage(package_no="WP-W1-C", customer_contract_id=contract.id, customer_id=contract.customer_id, warehouse_code="W1",
                           name="Andere Arbeit", delivery_model="werkvertrag", effective_from=date(2026, 1, 1), status="active"))
        db.commit()
        self.push([self.rec("E1", "2026-11-02", 51)])
        row = db.scalar(select(OperationLog).where(OperationLog.external_ref.like("%:51")))
        self.assertEqual((row.work_assignment_id, row.work_package_id), (None, None))

    def test_containers_admit_people_placed_there_on_the_container_day(self):
        """POST /api/v1/ext/containers used home / secondary warehouse only: a worker placed at W1 through a work package
        (admitted by the WMS gate and by /ops/ingest) had their container refused. Now the same rule as ops ingest."""
        self.db.scalar(select(IngestSource)).scopes = "ops:write,containers:write"
        self.db.commit()

        def push(ref, day, workers):
            return external.push_containers(payload={"records": [{"external_id": ref, "container_no": f"MSCU{ref}", "work_date": day,
                                                                  "warehouse_code": "W1", "workers": workers}]},
                                            x_api_key=KEY, dry_run=False, db=self.db)

        out = push("c1", "2026-11-02", ["E1", "E2"])                   # home + placed that day
        self.assertEqual((out["created"], out["errors"]), (1, []))
        rec = self.db.scalar(select(ContainerRecord).where(ContainerRecord.container_no == "MSCUc1"))
        self.assertEqual(sorted(json.loads(rec.worker_ids)), sorted([self.home.id, self.placed.id]))
        self.assertEqual(push("c2", "2026-09-15", ["E4"])["created"], 1)    # completed placement: its past days
        for ref, day, emp in (("c3", "2026-09-30", "E2"),                   # before E2's placement
                              ("c4", "2026-11-02", "E3"),                   # never placed at W1
                              ("c5", "2026-10-15", "E4"),                   # after E4's placement ended
                              ("c6", "2026-11-02", "E5")):                  # cancelled placement
            out = push(ref, day, [emp])
            self.assertEqual(out["created"], 0, ref)
            self.assertIn("不属于接入源绑定仓库", out["errors"][0]["error"])


class SharedSiteBillingTests(unittest.TestCase):
    """A placed worker's pushed records at a site two customers share: before, the records carried no placement /
    package, every customer's draft left them out ('需先确认归属') and nobody billed them. Now they carry the placement,
    and exactly the placement's customer bills them, once."""

    def test_billed_once_to_the_placements_customer(self):
        from backend.models.domain import WorkPackageRate
        from backend.routers import finance
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        db = sessionmaker(bind=engine)()
        self.addCleanup(engine.dispose)
        self.addCleanup(db.close)
        db.add_all([Warehouse(code="W1", name="Shared", rate_hourly=20), Warehouse(code="W2", name="Home")])
        amazon, temu = Customer(name="Amazon", warehouse_codes="W1"), Customer(name="TEMU", warehouse_codes="W1")
        db.add_all([amazon, temu])
        db.flush()
        packages = {}
        for customer, price in ((amazon, 0.5), (temu, 0.7)):
            db.add(CustomerWarehouseLink(customer_id=customer.id, warehouse_code="W1"))
            contract = CustomerContract(contract_no="K" + customer.name, customer_id=customer.id, title="t", delivery_model="werkvertrag",
                                        effective_from=date(2026, 1, 1))
            db.add(contract)
            db.flush()
            pkg = WorkPackage(package_no="P" + customer.name, customer_contract_id=contract.id, customer_id=customer.id,
                              warehouse_code="W1", name="p" + customer.name, delivery_model="werkvertrag",
                              effective_from=date(2026, 1, 1), status="active")
            db.add(pkg)
            db.flush()
            db.add(WorkPackageRate(work_package_id=pkg.id, rate_kind="customer_receivable", rate_basis="piece", unit_code="件",
                                   operation_code="PICK", rate_amount=price, effective_from=date(2026, 1, 1), status="active"))
            packages[customer.name] = pkg
        worker = Employee(emp_no="Q1", name="Q", status="active", source_type="own", primary_warehouse="W2")
        db.add(worker)
        db.flush()
        db.add(WorkAssignment(employee_id=worker.id, work_package_id=packages["TEMU"].id, warehouse_code="W1",
                              effective_from=date(2026, 10, 1), status="active"))
        db.add(IngestSource(name="s", system="generic", key_prefix="k", key_hash=_hash_key(KEY), default_warehouse="W1",
                            enabled=True, scopes="ops:write"))
        db.commit()
        seed_operation_types(db)
        db.commit()
        out = operations.ingest(payload={"records": [
            {"emp_no": "Q1", "operator": "Q1", "work_date": "2026-10-15", "op": "PICK", "qty": 40, "warehouse_code": "W1",
             "external_ref": "wms:W1:q1"},
            {"emp_no": "Q1", "operator": "Q1", "work_date": "2026-10-16", "op": "PICK", "qty": 60, "warehouse_code": "W1",
             "external_ref": "wms:W1:q2"}]}, x_api_key=KEY, dry_run=False, db=db)
        self.assertEqual((out["created"], out["errors"]), (2, []))
        for log in db.scalars(select(OperationLog)).all():
            self.assertEqual(log.work_package_id, packages["TEMU"].id)
            log.status = "confirmed"
            for case in db.scalars(select(VerificationCase).where(VerificationCase.reference_id == log.id)).all():
                case.worker_status = case.client_status = case.employer_status = "confirmed"
                case.status = "closed"
        db.commit()
        billed = {}
        for customer in (amazon, temu):
            lines, _ = finance.build_invoice_lines(db, ["W1"], date(2026, 10, 1), date(2026, 10, 31),
                                                   {"hours": True, "containers": True, "operations": True}, customer_id=customer.id)
            billed[customer.name] = [(float(line["qty"]), float(line["unit_price"])) for line in lines]
        self.assertEqual(billed, {"Amazon": [], "TEMU": [(100.0, 0.7)]})


if __name__ == "__main__":
    unittest.main()
