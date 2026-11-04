"""The shared work reference (work_ref) of our WMS's value-added-service events as idempotency key — and only that.

Finding (review of the P0 work hub): work_ref, with the file aliases work_reference / 作业引用, became the idempotency key
for every ops source. A customer file whose work_reference column holds an order number shared by several workers lost
rows silently (E1 30 pieces and E2 20 pieces on the same order → created 1, duplicates 1: E2's pay record gone). Paired
WMS sources are created with system 'generic', so the system cannot tell them apart. Now only the exact field work_ref of
an API push is a key, and the key includes the person (one completion step of one person counts once); in a file the
column is only a reference number (ref_no). The WMS dedup still holds: a resend, or the same step under another event
id, creates nothing."""
import unittest
from datetime import date

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.employee import Employee
from backend.models.operation import IngestSource, OperationLog
from backend.models.warehouse import Warehouse
from backend.routers import operations
from backend.routers.operations import _hash_key
from backend.seed.init_data import seed_operation_types
from backend.services.ops_ingest import build_external_reference, ingest_records

KEY = "wms-key-work-ref"


class WorkRefKeyTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        db = self.db = sessionmaker(bind=self.engine)()
        db.add_all([Warehouse(code="W1", name="Essen"),
                    Employee(emp_no="E1", name="Ann", status="active", source_type="own", primary_warehouse="W1"),
                    Employee(emp_no="E2", name="Ben", status="active", source_type="own", primary_warehouse="W1")])
        # a paired WMS gets system 'generic' (wms_pairing), like any client API
        self.src = IngestSource(name="Segen WMS", system="generic", key_prefix="k", key_hash=_hash_key(KEY), default_warehouse="W1",
                                enabled=True, scopes="ops:write")
        db.add(self.src)
        db.commit()
        seed_operation_types(db)
        db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def push(self, records):
        out = operations.ingest(payload={"records": records}, x_api_key=KEY, dry_run=False, db=self.db)
        return out["created"], out["duplicates"]

    def qty(self) -> dict:
        return dict(self.db.execute(select(OperationLog.emp_no, func.sum(OperationLog.qty)).group_by(OperationLog.emp_no)).all())

    def test_customer_file_with_a_shared_work_reference_keeps_every_row(self):
        rows = [{"工号": "E1", "日期": "2026-11-02", "作业类型": "贴标", "数量": 30, "work_reference": "AUFTRAG-77", "单号": "L1"},
                {"工号": "E2", "日期": "2026-11-02", "作业类型": "贴标", "数量": 20, "work_reference": "AUFTRAG-77", "单号": "L2"}]
        out = ingest_records(self.db, rows, source="import", system="generic", default_warehouse="W1")
        self.db.commit()
        self.assertEqual((out["created"], out["duplicates"]), (2, 0))
        self.assertEqual(self.qty(), {"E1": 30, "E2": 20})
        self.assertNotIn("work_ref", out["header_map"])
        # the same with the exact column name, and without another reference column: a reference number, not a key
        rows = [{"工号": "E1", "日期": "2026-11-03", "作业类型": "贴标", "数量": 5, "work_ref": "AUFTRAG-78"},
                {"工号": "E2", "日期": "2026-11-03", "作业类型": "贴标", "数量": 7, "work_ref": "AUFTRAG-78"},
                {"工号": "E2", "日期": "2026-11-03", "作业类型": "贴标", "数量": 1, "作业引用": "AUFTRAG-78"}]
        out = ingest_records(self.db, rows, source="import", system="generic", default_warehouse="W1")
        self.db.commit()
        self.assertEqual((out["created"], out["duplicates"]), (3, 0))
        refs = self.db.scalars(select(OperationLog.ref_no).where(OperationLog.work_date == date(2026, 11, 3))).all()
        self.assertEqual(refs, ["AUFTRAG-78"] * 3)
        self.assertEqual(self.qty(), {"E1": 35, "E2": 28})

    def test_api_push_dedupes_one_completion_step_per_person(self):
        step = {"emp_no": "E1", "operator": "E1", "work_date": "2026-11-02", "op": "vas_relabel", "qty": 7, "warehouse_code": "W1",
                "work_ref": "vas:abc:7"}
        self.assertEqual(self.push([{**step, "external_ref": "wms:W1:201"}]), (1, 0))
        self.assertEqual(self.push([{**step, "external_ref": "wms:W1:201"}]), (0, 1))          # resent
        self.assertEqual(self.push([{**step, "external_ref": "wms:W1:999"}]), (0, 1))          # same step, another event id
        # another person on the same work reference (a client API using work_ref for its order) is their own work
        self.assertEqual(self.push([{**step, "external_ref": "wms:W1:202", "emp_no": "E2", "operator": "E2", "qty": 3}]), (1, 0))
        self.assertEqual(self.qty(), {"E1": 7, "E2": 3})
        # within one batch as well
        batch = [{**step, "external_ref": "wms:W1:301", "work_ref": "vas:def:4", "qty": 4},
                 {**step, "external_ref": "wms:W1:302", "work_ref": "vas:def:4", "qty": 4},
                 {**step, "external_ref": "wms:W1:303", "work_ref": "vas:def:4", "qty": 2, "emp_no": "E2", "operator": "E2"}]
        self.assertEqual(self.push(batch), (2, 1))
        self.assertEqual(self.qty(), {"E1": 11, "E2": 5})

    def test_client_api_work_ref_that_is_not_our_wms_format_is_no_key(self):
        """A client system sending its order number as work_ref: two events of one person on that order are two records
        (before: E1 5 + 7 pieces → 1 created, 7 pieces of pay lost); the value stays as reference number. Only our WMS's
        vas:{order}:{done} with an op vas_<service> is a key."""
        base = {"emp_no": "E1", "operator": "E1", "work_date": "2026-11-04", "op": "贴标", "warehouse_code": "W1"}
        self.assertEqual(self.push([{**base, "external_ref": "c-11", "qty": 5, "work_ref": "AUFTRAG-90"},
                                    {**base, "external_ref": "c-12", "qty": 7, "work_ref": "AUFTRAG-90"}]), (2, 0))
        # the WMS shape with another op, or a vas_ op with an order number: no key either
        self.assertEqual(self.push([{**base, "external_ref": "c-13", "qty": 1, "work_ref": "vas:A-91:1"},
                                    {**base, "external_ref": "c-14", "qty": 2, "work_ref": "vas:A-91:1"},
                                    {**base, "external_ref": "c-15", "qty": 3, "op": "vas_relabel", "work_ref": "A-92"},
                                    {**base, "external_ref": "c-16", "qty": 4, "op": "vas_relabel", "work_ref": "A-92"}]), (4, 0))
        self.assertEqual(self.qty(), {"E1": 22})
        refs = self.db.scalars(select(OperationLog.ref_no).where(OperationLog.work_date == date(2026, 11, 4))
                               .order_by(OperationLog.id)).all()
        self.assertEqual(refs, ["AUFTRAG-90", "AUFTRAG-90", "vas:A-91:1", "vas:A-91:1", "A-92", "A-92"])
        # a resend of the same event id is still a duplicate (its own external_ref)
        self.assertEqual(self.push([{**base, "external_ref": "c-12", "qty": 7, "work_ref": "AUFTRAG-90"}]), (0, 1))

    def test_a_field_mapped_onto_work_ref_or_an_alias_is_no_key(self):
        """Only the exact field work_ref: a source's field mapping or an alias column never makes a key out of an order no."""
        self.src.field_mapping = '{"work_ref": "Auftrag"}'
        self.db.commit()
        base = {"emp_no": "E1", "work_date": "2026-11-02", "op": "贴标", "qty": 2, "warehouse_code": "W1"}
        self.assertEqual(self.push([{**base, "external_ref": "c-1", "Auftrag": "A-1"},
                                    {**base, "external_ref": "c-2", "Auftrag": "A-1"},
                                    {**base, "external_ref": "c-3", "work_reference": "A-1"}]), (3, 0))

    def test_steps_stored_under_the_earlier_key_are_still_duplicates(self):
        """Records booked before the person was part of the key (namespace:work:<ref>) are not booked again on a resend."""
        ns = f"{self.src.id}:generic:W1"
        first = {"external_ref": "wms:W1:501", "emp_no": "E1", "operator": "E1", "work_date": "2026-11-02", "op": "vas_relabel",
                 "qty": 6, "warehouse_code": "W1", "work_ref": "vas:old:6"}
        self.assertEqual(self.push([first]), (1, 0))
        log = self.db.scalar(select(OperationLog))
        self.assertEqual(log.external_ref, build_external_reference(ns, "work:vas:old:6:E1"))
        log.external_ref = build_external_reference(ns, "work:vas:old:6")   # as the previous version stored it
        self.db.commit()
        self.assertEqual(self.push([{**first, "external_ref": "wms:W1:777"}]), (0, 1))
        # the earlier key is only a duplicate for the same person
        self.assertEqual(self.push([{**first, "external_ref": "wms:W1:778", "emp_no": "E2", "operator": "E2"}]), (1, 0))
        self.assertEqual(self.qty(), {"E1": 6, "E2": 6})


if __name__ == "__main__":
    unittest.main()
