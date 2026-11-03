"""HR → WMS 下发通道 (P0-8): GET /api/v1/wms/downlink is authenticated with the WMS's ingest key (the 对接码 key bound
to one WmsInstance), answers only that instance's warehouse, is versioned (ETag / If-None-Match → 304; the version
changes when a skill changes) and carries no SKUs and no personal data beyond emp_no and skill levels. Plus the
工单映射 editor (validation, duplicates, delivery model from the package, what is sent)."""
import json
import os
import unittest
from datetime import date, timedelta
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.domain import CustomerContract, WorkAssignment, WorkPackage
from backend.models.employee import Employee
from backend.models.finance import Customer
from backend.models.operation import IngestSource, OperationType
from backend.models.qualification import Skill
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.models.wms_link import WmsInstance
from backend.models.work_job import WorkJob, WorkJobMember
from backend.routers import operations, skills
from backend.routers import wms_downlink as wd
from backend.routers import wms_links as wl
from backend.services import qualification as q
from backend.tests.test_wms_pairing import SECRET, decode, fake_request

SKU_KEYS = {"sku", "fnsku", "lpn", "serial_no", "barcode", "target_sku", "lines"}
PERSONAL_KEYS = {"name", "first_name", "last_name", "phone", "email", "birth_date", "address", "iban", "tax_id"}


def keys(obj, path=""):
    """Every (path, key) in a JSON tree."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield path, k
            yield from keys(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for v in obj:
            yield from keys(v, f"{path}[]")


class WmsDownlinkTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        db = self.db = sessionmaker(bind=self.engine)()
        self.env = mock.patch.dict(os.environ, {"PUBLIC_URL": "", "APP_URL": ""})
        self.env.start()
        self.today = q._today()
        self.start = self.today - timedelta(days=60)
        self.admin = User(username="adm", password_hash="x", display_name="Admin", role="admin")
        self.hr = User(username="hr1", password_hash="x", display_name="HR", role="hr")
        self.lead = User(username="tl", password_hash="x", display_name="Lead", role="team_leader")
        db.add_all([self.admin, self.hr, self.lead, Warehouse(code="W1", name="Essen"), Warehouse(code="W2", name="Dortmund")])
        db.flush()
        self.e1 = Employee(emp_no="E1", name="Anna Schmidt", status="active", source_type="own", primary_warehouse="W1")
        self.e2 = Employee(emp_no="E2", name="Bernd Leih", status="active", source_type="own", primary_warehouse="W1")
        self.e9 = Employee(emp_no="E9", name="Dora Fern", status="active", source_type="own", primary_warehouse="W2")
        self.op = OperationType(code="RET_GRADE", name="退货分级", unit="件", is_active=True)
        db.add_all([self.e1, self.e2, self.e9, self.op])
        db.commit()
        q.seed_catalogue(db)
        db.commit()
        self.grading = db.scalar(select(Skill).where(Skill.code == "RET_GRADING"))
        self.wv = self.package("WP-W1-RET", "W1", "werkvertrag", [self.e1.id])
        self.au = self.package("WP-W1-AUEG", "W1", "aueg", [self.e2.id])
        self.w2 = self.package("WP-W2-RET", "W2", "werkvertrag", [self.e9.id])
        self.inst1 = wl.create_instance(wl.InstanceIn(name="Kunde A Essen", warehouse_code="W1", base_url="https://wms-a.example.com",
                                                      tenant_slug="kunde-a", secret=SECRET), self.admin, db)
        self.inst2 = wl.create_instance(wl.InstanceIn(name="Kunde B Dortmund", warehouse_code="W2", base_url="https://wms-b.example.com",
                                                      tenant_slug="kunde-b", secret=SECRET), self.admin, db)
        self.key1 = self.pair(self.inst1)
        self.key2 = self.pair(self.inst2)

    def tearDown(self):
        self.env.stop()
        self.db.close()
        self.engine.dispose()

    # ── helpers ──
    def package(self, no, wh, model, employee_ids, status="active"):
        db = self.db
        customer = Customer(name=f"Kunde {no} GmbH")
        db.add(customer)
        db.flush()
        contract = CustomerContract(contract_no=f"C-{no}", customer_id=customer.id, title=no, delivery_model=model, effective_from=self.start)
        db.add(contract)
        db.flush()
        pkg = WorkPackage(package_no=no, customer_contract_id=contract.id, customer_id=customer.id, warehouse_code=wh, name=f"Retouren {no}",
                          delivery_model=model, effective_from=self.start, status=status)
        db.add(pkg)
        db.flush()
        for eid in employee_ids:
            db.add(WorkAssignment(employee_id=eid, work_package_id=pkg.id, warehouse_code=wh, effective_from=self.start, status="active"))
        db.commit()
        return pkg

    def pair(self, inst):
        return decode(wl.pairing_code(inst["id"], fake_request(), self.admin, self.db)["code"])["ingest_key"]

    def pull(self, key, etag=None):
        resp = wd.downlink(x_api_key=key, if_none_match=etag, db=self.db)
        return resp.status_code, (json.loads(resp.body) if resp.status_code == 200 else None), resp.headers.get("etag")

    def assess(self, emp, level, **kw):
        return skills.assess(skills.AssessIn(employee_id=emp.id, skill_id=self.grading.id, level=level, assessed_by="Meister M", **kw), self.hr, self.db)

    def mapping(self, inst=None, **body):
        base = {"external_doc_type": "return", "task_type": "return_inspection", "work_package_id": self.wv.id}
        return wd.create_mapping((inst or self.inst1)["id"], wd.MappingIn(**{**base, **body}), self.admin, self.db)

    def refused(self, fn, *args, status=422, **kw):
        with self.assertRaises(HTTPException) as ctx:
            fn(*args, **kw)
        self.assertEqual(ctx.exception.status_code, status, ctx.exception.detail)
        return ctx.exception.detail

    # ── authentication ──
    def test_only_the_pairing_key_of_an_active_instance_reads_the_downlink(self):
        self.assertEqual(self.refused(wd.downlink, None, None, self.db, status=401), "Missing X-API-Key")
        self.refused(wd.downlink, "ybk_wrong-key-000000000000000000", None, self.db, status=401)
        other = operations.create_source(operations.IngestSourceIn(name="ybkpi", system="generic", default_warehouse="W1",
                                                                    scopes=["ops:write"]), self.admin, self.db)
        self.assertIn("不是客户仓 WMS", self.refused(wd.downlink, other["api_key"], None, self.db, status=403))
        status, snap, etag = self.pull(self.key1)
        self.assertEqual((status, snap["warehouse_code"], snap["schema"]), (200, "W1", 1))
        self.assertEqual(etag, f'"{snap["version"]}"')
        # a new 对接码 rotates the key: the old one stops working at once
        new_key = self.pair(self.inst1)
        self.refused(wd.downlink, self.key1, None, self.db, status=401)
        self.assertEqual(self.pull(new_key)[0], 200)
        # moving the instance to another warehouse moves its push key too (round 11a: the source's default_warehouse
        # follows the instance, so pushes and the downlink never point at two different warehouses)
        wl.update_instance(self.inst1["id"], wl.InstanceIn(name="Kunde A Essen", warehouse_code="W2", base_url="https://wms-a.example.com",
                                                           tenant_slug="kunde-a"), self.admin, self.db)
        src = self.db.get(IngestSource, self.db.get(WmsInstance, self.inst1["id"]).ingest_source_id)
        self.assertEqual(src.default_warehouse, "W2")
        self.assertEqual(self.pull(new_key)[1]["warehouse_code"], "W2")
        # a key still bound to another warehouse (data from before this fix): refused until a new 对接码 binds it
        src.default_warehouse = "W1"
        self.db.commit()
        self.assertIn("重新生成对接码", self.refused(wd.downlink, new_key, None, self.db, status=409))
        wl.update_instance(self.inst1["id"], wl.InstanceIn(name="Kunde A Essen", warehouse_code="W1", base_url="https://wms-a.example.com",
                                                           tenant_slug="kunde-a"), self.admin, self.db)
        self.assertEqual(self.pull(new_key)[0], 200)
        # disabling the instance disables its key
        wl.update_instance(self.inst1["id"], wl.InstanceIn(name="Kunde A Essen", warehouse_code="W1", base_url="https://wms-a.example.com",
                                                           tenant_slug="kunde-a", active=False), self.admin, self.db)
        self.refused(wd.downlink, new_key, None, self.db, status=401)
        # the pull is recorded on the instance (shown in HR)
        row = self.db.get(WmsInstance, self.inst2["id"])
        self.assertIsNone(row.downlink_pulled_at)
        _, snap2, _ = self.pull(self.key2)
        self.db.refresh(row)
        self.assertEqual(row.downlink_version, snap2["version"])
        self.assertIsNotNone(row.downlink_pulled_at)

    # ── scope ──
    def test_snapshot_is_scoped_to_the_keys_warehouse(self):
        self.mapping()
        self.mapping(self.inst2, work_package_id=self.w2.id)
        _, s1, _ = self.pull(self.key1)
        _, s2, _ = self.pull(self.key2)
        self.assertEqual([p["package_no"] for p in s1["work_packages"]], ["WP-W1-AUEG", "WP-W1-RET"])
        self.assertEqual([p["package_no"] for p in s2["work_packages"]], ["WP-W2-RET"])
        self.assertEqual(set(s1["qualifications"]), {"E1", "E2"})
        self.assertEqual(set(s2["qualifications"]), {"E9"})
        self.assertEqual([m["work_package_code"] for m in s1["mappings"]], ["WP-W1-RET"])
        self.assertEqual([m["work_package_code"] for m in s2["mappings"]], ["WP-W2-RET"])
        q1 = s1["qualifications"]
        self.assertEqual((q1["E1"]["allowed_packages"], q1["E1"]["delivery_models"]), (["WP-W1-RET"], ["werkvertrag"]))
        self.assertEqual((q1["E2"]["allowed_packages"], q1["E2"]["delivery_models"]), (["WP-W1-AUEG"], ["aueg"]))
        pkg = next(p for p in s1["work_packages"] if p["package_no"] == "WP-W1-AUEG")
        self.assertEqual((pkg["delivery_model"], pkg["customer"], pkg["valid_from"], pkg["sop"]), ("aueg", "Kunde WP-W1-AUEG GmbH", self.start.isoformat(), None))

    def test_dispatch_lists_open_jobs_with_emp_nos_only(self):
        db = self.db
        open_job = WorkJob(job_no="J-1", warehouse_code="W1", title="Retouren", work_package_id=self.wv.id, source="wms",
                           external_ref="wms:W1:ext:LX:R-1", status="open")
        done_job = WorkJob(job_no="J-2", warehouse_code="W1", title="alt", status="done")
        other = WorkJob(job_no="J-3", warehouse_code="W2", title="W2", status="open")
        db.add_all([open_job, done_job, other])
        db.flush()
        db.add_all([WorkJobMember(job_id=open_job.id, employee_id=self.e1.id), WorkJobMember(job_id=other.id, employee_id=self.e9.id)])
        db.commit()
        _, snap, _ = self.pull(self.key1)
        self.assertEqual(snap["dispatch"], [{"job_no": "J-1", "external_ref": "wms:W1:ext:LX:R-1", "work_package_code": "WP-W1-RET",
                                             "status": "open", "emp_nos": ["E1"]}])

    # ── versioning ──
    def test_version_is_stable_answers_304_and_changes_when_a_skill_changes(self):
        _, a, etag = self.pull(self.key1)
        _, b, _ = self.pull(self.key1)
        self.assertEqual(a["version"], b["version"])  # generated_at is not part of the version
        self.assertEqual(self.pull(self.key1, etag)[0], 304)
        self.assertEqual(self.pull(self.key1, f'W/{etag}, "other"')[0], 304)
        es = self.assess(self.e1, 1)
        status, c, _ = self.pull(self.key1, etag)
        self.assertEqual(status, 200)
        self.assertNotEqual(c["version"], a["version"])
        self.assertEqual(c["qualifications"]["E1"]["skills"], {"RET_GRADING": 1})
        self.assess(self.e1, 2)
        _, d, _ = self.pull(self.key1)
        self.assertNotEqual(d["version"], c["version"])
        self.assertEqual(d["qualifications"]["E1"]["skills"], {"RET_GRADING": 2})
        # an expired assessment drops out (and changes the version)
        self.assess(self.e1, 2, valid_from=self.today - timedelta(days=400), valid_until=self.today - timedelta(days=1))
        _, e, _ = self.pull(self.key1)
        self.assertEqual(e["qualifications"]["E1"]["skills"], {})
        self.assertNotEqual(e["version"], d["version"])
        # a requirement on the package changes the package entry and the version
        skills.create_requirement(skills.RequirementIn(skill_id=self.grading.id, min_level=2, work_package_id=self.wv.id), self.hr, self.db)
        skills.create_requirement(skills.RequirementIn(skill_id=self.grading.id, min_level=3, operation_type_id=self.op.id), self.hr, self.db)
        _, f, _ = self.pull(self.key1)
        pkg = next(p for p in f["work_packages"] if p["package_no"] == "WP-W1-RET")
        self.assertEqual(pkg["required_skills"], [{"code": "RET_GRADING", "min_level": 2}])
        self.assertEqual(pkg["operation_skills"], {"RET_GRADE": [{"code": "RET_GRADING", "min_level": 3}]})
        self.assertNotEqual(f["version"], e["version"])
        self.assertIsNotNone(es["id"])

    # ── data rule ──
    def test_no_sku_fields_and_no_personal_data_beyond_emp_no_and_skills(self):
        self.mapping(operation_code="RET_GRADE", required_evidence=[{"type": "photo", "count": 3}])
        self.assess(self.e1, 2)
        job = WorkJob(job_no="J-9", warehouse_code="W1", title="Retouren Anna", client="Kunde", reference_no="SKU-123", status="in_progress")
        self.db.add(job)
        self.db.flush()
        self.db.add(WorkJobMember(job_id=job.id, employee_id=self.e1.id))
        self.db.commit()
        _, snap, _ = self.pull(self.key1)
        found = {k for _, k in keys(snap)}
        self.assertFalse(found & SKU_KEYS, found & SKU_KEYS)
        for e in snap["qualifications"].values():
            self.assertEqual(set(e), {"skills", "valid_until", "allowed_packages", "delivery_models", "skills_valid_until"})
        names = [p for p, k in keys(snap) if k in PERSONAL_KEYS]
        self.assertEqual(set(names), {".work_packages[]"})  # only the package name
        text = json.dumps(snap, ensure_ascii=False)
        for secret in ("Schmidt", "SKU-123", "Retouren Anna"):
            self.assertNotIn(secret, text)
        # phase 2 (docs/HR与WMS仓库打通方案.md 6.6): the roster data flow is off by default → no roster, no names at all
        self.assertNotIn("roster", snap)
        for secret in ("Anna", "Bernd"):
            self.assertNotIn(secret, text)
        # switched on (wms_roster_enabled; PUT /api/v1/wms/roster-sync, test_wms_phase2_fixes): the roster carries the
        # short name 「Anna S.」 and nothing else
        from backend.models.system_setting import SystemSetting
        self.db.add(SystemSetting(key="wms_roster_enabled", value="true", updated_by="test"))
        self.db.commit()
        _, snap, _ = self.pull(self.key1)
        self.assertEqual(snap["roster"], [{"emp_no": "E1", "display_name": "Anna S.", "hr_user_id": None, "role": "worker"},
                                          {"emp_no": "E2", "display_name": "Bernd L.", "hr_user_id": None, "role": "worker"}])
        without_roster = json.dumps({k: v for k, v in snap.items() if k != "roster"}, ensure_ascii=False)
        for secret in ("Anna", "Bernd"):
            self.assertNotIn(secret, without_roster)
        self.assertFalse(found & {"piece_rate", "client_rate", "unit_price", "rate_hourly", "amount"})  # no prices
        self.assertEqual(snap["dispatch"][0], {"job_no": "J-9", "external_ref": None, "work_package_code": None, "status": "in_progress", "emp_nos": ["E1"]})

    # ── 工单映射 editor ──
    def test_mapping_editor_checks_input_and_sends_the_packages_delivery_model(self):
        self.assertIn("至少填一个", self.refused(self.mapping, external_doc_type="", task_type=""))
        self.assertIn("仓库 W2", self.refused(self.mapping, work_package_id=self.w2.id))
        self.assertIn("不在 WMS 的作业类型", self.refused(self.mapping, task_type="dance"))
        self.assertIn("不存在", self.refused(self.mapping, operation_code="NOPE"))
        self.assertIn("字母", self.refused(self.mapping, external_system_code="领星 1"))
        self.assertEqual(self.refused(wd.list_mappings, self.inst1["id"], False, self.lead, self.db, status=403), "只有管理员和运营总监可以维护工单映射")
        row = self.mapping(external_system_code="LX-1", external_doc_type="RETURN", owner_code="OWN-A", operation_code="ret_grade",
                           daily_capacity=200, capacity_unit="units", required_evidence=[{"type": "photo", "count": 2}])
        self.assertEqual((row["external_doc_type"], row["operation_code"], row["operation_type_id"], row["delivery_model"], row["sent"]),
                         ("return", "RET_GRADE", self.op.id, "werkvertrag", True))
        self.assertIn("同样条件", self.refused(self.mapping, external_system_code="LX-1", owner_code="OWN-A", status=409))
        _, snap, _ = self.pull(self.key1)
        self.assertEqual(snap["mappings"], [{
            "external_system_code": "LX-1", "external_doc_type": "return", "owner_code": "OWN-A", "task_type": "return_inspection",
            "work_package_code": "WP-W1-RET", "operation_code": "RET_GRADE", "delivery_model": "werkvertrag", "daily_capacity": 200,
            "capacity_unit": "units", "release_target": "auto", "sop_revision": None, "required_evidence": [{"type": "photo", "count": 2}],
            "required_skills": []}])
        # a mapping to a draft package is kept but not sent; changing the package's model changes what is sent
        draft = self.package("WP-W1-DRAFT", "W1", "dienstvertrag", [], status="draft")
        later = self.mapping(task_type="repair", external_doc_type="repair", work_package_id=draft.id)
        self.assertEqual((later["sent"], later["not_sent_reason"]), (False, "工作包还是草稿（未生效）"))
        self.assertEqual(len(self.pull(self.key1)[1]["mappings"]), 1)
        self.wv.delivery_model = "dienstvertrag"
        self.db.commit()
        self.assertEqual(self.pull(self.key1)[1]["mappings"][0]["delivery_model"], "dienstvertrag")
        # 停用 removes it from the snapshot (the WMS then deactivates its copy)
        off = wd.deactivate_mapping(self.inst1["id"], row["id"], self.admin, self.db)
        self.assertFalse(off["active"])
        self.assertEqual(self.pull(self.key1)[1]["mappings"], [])
        listed = wd.list_mappings(self.inst1["id"], True, self.admin, self.db)
        self.assertEqual({r["id"] for r in listed["rows"]}, {row["id"], later["id"]})
        self.assertTrue(listed["instance"]["paired"])
        self.assertEqual(next(p for p in listed["options"]["work_packages"] if p["id"] == draft.id)["sendable"], False)
        # editing back to active works, the duplicate check ignores the row itself
        again = wd.update_mapping(self.inst1["id"], row["id"], wd.MappingIn(external_system_code="LX-1", external_doc_type="return",
                                                                         owner_code="OWN-A", task_type="return_inspection",
                                                                         work_package_id=self.wv.id), self.admin, self.db)
        self.assertTrue(again["active"] and again["sent"])
        preview = wd.downlink_preview(self.inst1["id"], self.admin, self.db)
        self.assertEqual((preview["summary"]["mappings"], preview["summary"]["work_packages"]), (1, 2))


if __name__ == "__main__":
    unittest.main()
