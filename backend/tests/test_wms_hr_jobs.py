"""Phase 2 (docs/HR与WMS仓库打通方案.md 4.5, contract R2 + R4): HR-created jobs become WMS tasks and come back to the
same HR job.

· R2 the downlink carries hr_jobs only for a warehouse in WMS mode labour or hub: the open jobs created in HR there —
  never a job a WMS pushed (source wms, or an external_ref wms:…) — as {ref: hr:{job_no}, job_no, title, status,
  work_package_code, operation_code, emp_nos, due_at}; no client data. A new or closed HR job changes the version.
  In any other mode the key is absent (not []), so the WMS leaves its tasks alone after a mode change.
· R4 the WMS pushes such a task back with external_ref hr:{job_no}: HR updates that job (quantity, done → closed as when
  a manager closes it), never creates a second one; an unknown ref, one naming a job a WMS pushed, or a job of another
  warehouse is reported with the same note and changes nothing; a task cancelled in the WMS does not cancel the HR job
  (noted). Only the paired WMS of a labour / hub warehouse may push hr: refs (test_wms_phase2_fixes)."""
import json
import os
import unittest
from datetime import datetime, timedelta
from unittest import mock

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.domain import CustomerContract, WorkPackage
from backend.models.employee import Employee
from backend.models.finance import Customer
from backend.models.operation import OperationType
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.models.wms_link import WmsInstance
from backend.models.work_job import WorkJob, WorkJobMember
from backend.routers import wms_downlink as wd
from backend.routers import wms_links as wl
from backend.routers import work_jobs as wj
from backend.services import wms_downlink as dl
from backend.services.access import business_date
from backend.tests.test_wms_pairing import SECRET, decode, fake_request

HR_JOB_KEYS = {"ref", "job_no", "title", "status", "work_package_code", "operation_code", "emp_nos", "due_at"}


class HrJobsToWmsTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        db = self.db = sessionmaker(bind=self.engine)()
        self.env = mock.patch.dict(os.environ, {"PUBLIC_URL": "", "APP_URL": ""})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.today = business_date()
        self.admin = User(username="adm", password_hash="x", display_name="Admin", role="admin")
        self.w1 = Warehouse(code="W1", name="Essen", wms_mode="labour")
        self.w2 = Warehouse(code="W2", name="Dortmund", wms_mode="hub")
        db.add_all([self.admin, self.w1, self.w2])
        db.flush()
        self.e1 = Employee(emp_no="E1", name="Anna Schmidt", status="active", source_type="own", primary_warehouse="W1")
        self.e2 = Employee(emp_no="E2", name="Bernd Leih", status="active", source_type="own", primary_warehouse="W1")
        self.e9 = Employee(emp_no="E9", name="Dora Fern", status="active", source_type="own", primary_warehouse="W2")
        self.op = OperationType(code="RET_GRADE", name="退货分级", unit="件", is_active=True)
        db.add_all([self.e1, self.e2, self.e9, self.op])
        customer = Customer(name="Kunde Endkunde GmbH")
        db.add(customer)
        db.flush()
        contract = CustomerContract(contract_no="C-1", customer_id=customer.id, title="Retouren", delivery_model="werkvertrag",
                                    effective_from=self.today - timedelta(days=30))
        db.add(contract)
        db.flush()
        self.pkg = WorkPackage(package_no="WP-W1", customer_contract_id=contract.id, customer_id=customer.id, warehouse_code="W1",
                               name="Retouren Essen", delivery_model="werkvertrag", effective_from=self.today - timedelta(days=30), status="active")
        db.add(self.pkg)
        db.flush()
        self.due = datetime(2026, 11, 20, 13, 30)
        self.hr1 = self.job("JOB-HR1", "W1", title="Sonderaktion Umpacken", status="open", work_package_id=self.pkg.id,
                            operation_type_id=self.op.id, due_at=self.due, client="Kunde Endkunde GmbH", members=[self.e2, self.e1])
        self.hr2 = self.job("JOB-HR2", "W1", title="Halle fegen", status="in_progress")
        self.wms = self.job("JOB-WMS", "W1", title="Retouren (LX 工单)", status="open", source="wms", external_ref="wms:W1:ext:LX:R-1")
        self.odd = self.job("JOB-ODD", "W1", title="alt", status="open", source="manual", external_ref="wms:W1:task:9")
        self.done = self.job("JOB-DONE", "W1", title="fertig", status="done")
        self.cancelled = self.job("JOB-CXL", "W1", title="storniert", status="cancelled")
        self.other = self.job("JOB-W2", "W2", title="Dortmund", status="open", members=[self.e9])
        db.commit()
        self.inst1 = wl.create_instance(wl.InstanceIn(name="Kunde A Essen", warehouse_code="W1", base_url="https://wms.example.com",
                                                      tenant_slug="w1", secret=SECRET), self.admin, db)
        self.inst2 = wl.create_instance(wl.InstanceIn(name="Kunde B Dortmund", warehouse_code="W2", base_url="https://wms.example.com",
                                                      tenant_slug="w2", secret=SECRET), self.admin, db)
        self.key1 = decode(wl.pairing_code(self.inst1["id"], fake_request(), self.admin, db)["code"])["ingest_key"]

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    # ── helpers ──
    def job(self, job_no, wh, members=(), **kw):
        row = WorkJob(job_no=job_no, warehouse_code=wh, **{"source": "manual", **kw})
        self.db.add(row)
        self.db.flush()
        for e in members:
            self.db.add(WorkJobMember(job_id=row.id, employee_id=e.id))
        return row

    def snap(self, inst=None):
        return dl.build_snapshot(self.db, self.db.get(WmsInstance, (inst or self.inst1)["id"]))

    def pull(self):
        resp = wd.downlink(x_api_key=self.key1, if_none_match=None, db=self.db)
        return json.loads(resp.body)

    def push(self, *rows):
        return wj.ingest_jobs({"jobs": list(rows)}, self.key1, self.db)

    def task(self, job_no, **kw):
        """A pushed WorkTask the WMS made from an HR job (wms/ext/hrjobs.py task rows, ref kept as it came)."""
        return {"external_ref": f"hr:{job_no}", "op_code": "WMS_TASK", "title": "仓内作业 · Sonderaktion", "reference_no": "T-ABCD1234",
                "unit": "", "status": "open", **kw}

    def jobs(self):
        self.db.expire_all()
        return self.db.scalar(select(func.count(WorkJob.id)))

    # ── R2: what is sent ──
    def test_hr_jobs_are_the_open_hr_created_jobs_of_a_labour_warehouse(self):
        snap = self.snap()
        self.assertEqual([j["job_no"] for j in snap["hr_jobs"]], ["JOB-HR1", "JOB-HR2"])   # never JOB-WMS / JOB-ODD / closed / W2
        first = snap["hr_jobs"][0]
        self.assertEqual(set(first), HR_JOB_KEYS)
        self.assertEqual(first, {"ref": "hr:JOB-HR1", "job_no": "JOB-HR1", "title": "Sonderaktion Umpacken", "status": "open",
                                 "work_package_code": "WP-W1", "operation_code": "RET_GRADE", "emp_nos": ["E1", "E2"],
                                 "due_at": "2026-11-20T13:30:00Z"})
        self.assertEqual(snap["hr_jobs"][1], {"ref": "hr:JOB-HR2", "job_no": "JOB-HR2", "title": "Halle fegen", "status": "in_progress",
                                              "work_package_code": None, "operation_code": None, "emp_nos": [], "due_at": None})
        # the dispatch list still has every open job (WMS-pushed ones included)
        self.assertEqual({d["job_no"] for d in snap["dispatch"]}, {"JOB-HR1", "JOB-HR2", "JOB-WMS", "JOB-ODD"})
        # no client data, no names
        text = json.dumps(snap["hr_jobs"], ensure_ascii=False)
        for secret in ("Kunde Endkunde", "Anna", "Schmidt", "Leih"):
            self.assertNotIn(secret, text)
        self.assertEqual(dl.summary(snap)["hr_jobs"], 2)
        # a hub warehouse gets its own
        self.assertEqual([j["ref"] for j in self.snap(self.inst2)["hr_jobs"]], ["hr:JOB-W2"])

    def test_only_labour_and_hub_warehouses_get_hr_jobs(self):
        for mode, expected in (("none", None), ("stock", None), ("hub", 2), ("labour", 2)):
            self.w1.wms_mode = mode
            self.db.commit()
            snap = self.snap()
            if expected is None:   # absent, not []: an empty list would make the WMS cancel the tasks it made
                self.assertNotIn("hr_jobs", snap, mode)
                self.assertFalse(dl.summary(snap)["hr_jobs_sent"])
            else:
                self.assertEqual(len(snap["hr_jobs"]), expected, mode)
                self.assertTrue(dl.summary(snap)["hr_jobs_sent"])
        # an instance whose code has no HR warehouse row: the mode last sent to the WMS decides
        self.assertEqual(dl.warehouse_wms_mode(self.db, "XX", WmsInstance(name="", base_url="", tenant_slug="", secret_cipher="",
                                                                          wms_mode="hub")), "hub")
        self.assertEqual(dl.warehouse_wms_mode(self.db, "XX"), "none")

    def test_version_changes_when_an_hr_job_opens_or_closes(self):
        a = self.pull()["version"]
        self.assertEqual(self.pull()["version"], a)
        self.job("JOB-HR3", "W1", title="Inventur helfen", status="open")
        self.db.commit()
        b = self.pull()
        self.assertNotEqual(b["version"], a)
        self.assertIn("hr:JOB-HR3", [j["ref"] for j in b["hr_jobs"]])
        self.hr2.status = "done"
        self.db.commit()
        c = self.pull()
        self.assertNotEqual(c["version"], b["version"])
        self.assertNotIn("hr:JOB-HR2", [j["ref"] for j in c["hr_jobs"]])

    # ── R4: the WMS pushes the task back ──
    def test_hr_ref_updates_the_same_job_and_never_creates_one(self):
        before = self.jobs()
        self.assertEqual(self.push(self.task("JOB-HR1", done_qty=12)), {"created": 0, "updated": 1, "closed": 0})
        self.assertEqual(self.push(self.task("JOB-HR1", done_qty=12)), {"created": 0, "updated": 1, "closed": 0})   # again: no duplicate
        self.assertEqual(self.jobs(), before)
        job = self.db.get(WorkJob, self.hr1.id)
        self.assertEqual((float(job.done_qty), job.status, job.source, job.title, job.work_package_id, job.operation_type_id),
                         (12.0, "open", "manual", "Sonderaktion Umpacken", self.pkg.id, self.op.id))   # HR keeps its fields
        self.assertEqual(self.db.scalar(select(func.count(WorkJobMember.id)).where(WorkJobMember.job_id == job.id)), 2)
        # a lower count never takes back what HR's workers reported
        self.push(self.task("JOB-HR1", done_qty=5))
        self.db.expire_all()
        self.assertEqual(float(self.db.get(WorkJob, self.hr1.id).done_qty), 12.0)
        # done in the WMS → the HR job is closed (as a manager's close), still one job
        out = self.push(self.task("JOB-HR1", status="done", done_qty=20))
        self.assertEqual(out, {"created": 0, "updated": 1, "closed": 1})
        self.db.expire_all()
        job = self.db.get(WorkJob, self.hr1.id)
        self.assertEqual((job.status, float(job.done_qty)), ("done", 20.0))
        self.assertTrue(job.finished_by.startswith("接入源 WMS · Kunde A Essen"))
        self.assertIsNotNone(job.finished_at)
        self.assertEqual(self.jobs(), before)
        self.assertEqual(self.db.scalar(select(func.count(WorkJob.id)).where(WorkJob.source == "wms")), 1)   # only JOB-WMS
        # a closed job is not reopened; it left hr_jobs
        self.assertEqual(self.push(self.task("JOB-HR1", status="open")), {"created": 0, "updated": 0, "closed": 0})
        self.assertEqual(self.db.get(WorkJob, self.hr1.id).status, "done")
        self.assertNotIn("hr:JOB-HR1", [j["ref"] for j in self.pull()["hr_jobs"]])

    def test_hr_ref_of_another_warehouse_changes_nothing_and_reads_as_missing(self):
        out = self.push(self.task("JOB-HR2", done_qty=3), self.task("JOB-W2", status="done"), self.task("JOB-NOPE"))
        self.assertEqual((out["created"], out["updated"], out["closed"]), (0, 1, 0))
        self.db.expire_all()
        self.assertEqual(self.db.get(WorkJob, self.other.id).status, "open")             # W2's job untouched
        self.assertEqual(float(self.db.get(WorkJob, self.hr2.id).done_qty or 0), 3.0)   # W1's own row still applied
        notes = {n["external_ref"]: n for n in out["notes"]}
        # no existence oracle: a job number of another warehouse gets exactly the answer of an unknown one
        self.assertEqual({k: v for k, v in notes["hr:JOB-W2"].items() if k != "external_ref"},
                         {k: v for k, v in notes["hr:JOB-NOPE"].items() if k != "external_ref"} | {"notes": [
                             notes["hr:JOB-NOPE"]["notes"][0].replace("JOB-NOPE", "JOB-W2")]})
        self.assertIsNone(notes["hr:JOB-W2"]["job_no"])

    def test_unknown_or_wms_job_refs_are_reported_and_create_nothing(self):
        before = self.jobs()
        out = self.push(self.task("JOB-NOPE"), self.task("JOB-WMS", status="done"), self.task("JOB-ODD", status="done"))
        self.assertEqual((out["created"], out["updated"], out["closed"]), (0, 0, 0))
        self.assertEqual([n["external_ref"] for n in out["notes"]], ["hr:JOB-NOPE", "hr:JOB-WMS", "hr:JOB-ODD"])
        self.assertTrue(all("没有新建" in n["notes"][0] for n in out["notes"]))
        self.assertEqual(self.jobs(), before)
        self.assertEqual((self.db.get(WorkJob, self.wms.id).status, self.db.get(WorkJob, self.odd.id).status), ("open", "open"))

    def test_cancelled_in_the_wms_does_not_cancel_the_hr_job(self):
        out = self.push(self.task("JOB-HR2", status="cancelled"))
        self.assertEqual((out["updated"], out["closed"]), (1, 0))
        self.assertIn("没有跟着取消", out["notes"][0]["notes"][0])
        self.db.expire_all()
        job = self.db.get(WorkJob, self.hr2.id)
        self.assertEqual(job.status, "in_progress")
        self.assertIn("现场派工", job.ingest_note)
        self.push(self.task("JOB-HR2"))                                    # running again in the WMS: the note goes
        self.db.expire_all()
        self.assertIsNone(self.db.get(WorkJob, self.hr2.id).ingest_note)

    def test_wms_refs_and_hr_refs_in_one_push(self):
        out = self.push({"external_ref": "wms:W1:task:abc", "op_code": "WMS_TASK", "title": "仓内作业", "status": "open"},
                        self.task("JOB-HR2", done_qty=4))
        self.assertEqual(out, {"created": 1, "updated": 1, "closed": 0})
        created = self.db.scalar(select(WorkJob).where(WorkJob.external_ref == "wms:W1:task:abc"))
        self.assertEqual(created.source, "wms")
        self.assertNotIn(created.job_no, [j["job_no"] for j in self.pull()["hr_jobs"]])   # never sent back as an HR job


if __name__ == "__main__":
    unittest.main()
