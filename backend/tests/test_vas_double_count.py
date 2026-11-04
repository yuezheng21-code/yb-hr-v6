"""Hazard 6.2 #11 (docs/WMS作业中枢与仓库方系统对接方案.md), end to end: WMS outbox payload → HR ingest → OperationLog.

The WMS part runs for real in a subprocess (wms/tests/hr_vas_scenario.py: relabel 10 units from two lots, kit 5 kits,
take 3 kits apart in two steps, then the outbox flush with HR replaced by a recorder). It returns what HR receives now
and what the outbox sent for the same ledger before the fix (both stock legs as absolute quantities).

Finding (confirmed): with the old payload HR booked 20 LABEL pieces for 10 relabelled units (both legs match the
keyword 'label') and could not match any kitting / de-kitting leg. Fix: the WMS sends one work event per completion
step with the real quantity and a shared work_ref; HR reads old payloads leg-aware (only the leg equal to the work done
counts) and dedupes by the shared work_ref."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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
from backend.services import ops_ingest

WMS_DIR = Path(__file__).resolve().parents[2] / "wms"
KEY = "wms-key-vas"
_SCENARIO: dict = {}


def wms_scenario() -> dict:
    """Run the WMS scenario once (fresh WMS database in a subprocess) and return its JSON."""
    if not _SCENARIO:
        with tempfile.TemporaryDirectory() as tmp:
            env = {**os.environ, "DATABASE_URL": f"sqlite:///{tmp}/wms.db", "WMS_DISABLE_MONITOR": "1",
                   "WMS_JWT_SECRET": "test-signing-secret-with-at-least-thirty-two-bytes",
                   "WMS_ENCRYPTION_KEY": "xwzV7jz3fZ0y4S-PwWz4a5mC_BPM2Ry2fQbqE3mR9o0="}
            done = subprocess.run([sys.executable, "tests/hr_vas_scenario.py"], cwd=WMS_DIR, env=env, capture_output=True,
                                  text=True, timeout=180)
            assert done.returncode == 0, done.stderr[-3000:]
            _SCENARIO.update(json.loads(done.stdout.strip().splitlines()[-1]))
    return _SCENARIO


class VasDoubleCountTests(unittest.TestCase):
    def setUp(self):
        self.s = wms_scenario()
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        db = self.db = sessionmaker(bind=self.engine)()
        wh = self.s["warehouse_code"]
        db.add_all([Warehouse(code=wh, name="VAS site"),
                    Employee(emp_no=self.s["employee_no"], name="Vera", status="active", source_type="own", primary_warehouse=wh),
                    IngestSource(name="Segen WMS", system="wms", key_prefix="k", key_hash=_hash_key(KEY), default_warehouse=wh,
                                 enabled=True, scopes="ops:write")])
        db.commit()
        seed_operation_types(db)
        db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def ingest(self, records):
        return operations.ingest(payload={"records": records}, x_api_key=KEY, dry_run=False, db=self.db)

    def booked(self) -> dict:
        """Quantity per matched operation code, and the quantity HR could not match."""
        rows = self.db.execute(select(OperationLog.op_code, OperationLog.status, func.sum(OperationLog.qty))
                               .group_by(OperationLog.op_code, OperationLog.status)).all()
        out = {code: qty for code, status, qty in rows if status != "unmatched"}
        out["unmatched"] = sum(qty for _, status, qty in rows if status == "unmatched")
        return out

    def test_old_payload_counted_relabel_twice_and_missed_kitting(self):
        """The reproduction: HR as it was (no leg rule) books the old outbox payload."""
        with mock.patch.object(ops_ingest, "VAS_STOCK_LEGS", {}):
            self.ingest(self.s["legacy_records"])
        booked = self.booked()
        self.assertEqual(booked["LABEL"], 20)                     # 10 relabelled units → 20 pieces paid
        self.assertNotIn("VAS_KITTING", booked)
        self.assertGreater(booked["unmatched"], 0)                # kitting / de-kitting legs matched nothing

    def test_old_payload_is_read_leg_aware(self):
        legacy = self.s["legacy_records"]
        counter = [r for r in legacy if r["op"] in ("vas_relabel_out", "vas_kitting_out", "vas_dekitting_in")]
        out = self.ingest(legacy)
        self.assertEqual((out["created"], out["stock_legs_ignored"]), (len(legacy) - len(counter), len(counter)))
        self.assertEqual(self.booked(), {"LABEL": 10, "VAS_KITTING": 5, "VAS_DEKITTING": 3, "unmatched": 0})

    def test_new_payload_one_event_per_completion_with_the_real_quantity(self):
        records = self.s["records"]
        self.assertEqual(len(records), 4)
        out = self.ingest(records)
        self.assertEqual((out["created"], out["duplicates"], out["unmatched"]), (4, 0, 0))
        self.assertEqual(self.booked(), {"LABEL": 10, "VAS_KITTING": 5, "VAS_DEKITTING": 3, "unmatched": 0})
        self.assertTrue(all(log.emp_no == self.s["employee_no"] and log.employee_id for log in self.db.scalars(select(OperationLog))))
        # resent: nothing new; the same completion step under another event id: deduped by the shared work_ref
        self.assertEqual(self.ingest(records)["duplicates"], 4)
        again = [{**r, "external_ref": r["external_ref"] + ":resent"} for r in records]
        self.assertEqual(self.ingest(again)["duplicates"], 4)
        self.assertEqual(self.booked()["LABEL"], 10)


if __name__ == "__main__":
    unittest.main()
