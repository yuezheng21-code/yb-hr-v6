"""TEST 联通演示 (LINK_DEMO): the demo warehouse, people and job are created once per value, with nobody able to use a
key or a password until the admin acts: the WMS registration is paired by 生成对接码 (which issues the real keys), the
TEST logins get their passwords from 重置密码. Then the demo people get the WMS role their HR role gives and the WMS
snapshot carries the job. The full HR ↔ WMS run (pairing code pasted in the WMS, sign-on, downlink, task done → HR job
done) was rehearsed with both services on PostgreSQL 16."""
import base64
import json
import os
import unittest
from unittest import mock

import bcrypt
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base
from backend.models.employee import Employee
from backend.models.system_setting import SystemSetting
from backend.models.operation import IngestSource
from backend.models.user import User
from backend.models.wms_link import WmsInstance
from backend.models.work_job import WorkJob, WorkJobMember
from backend.routers import admin as admin_router, wms_links as wl
from backend.routers.operations import _hash_key
from backend.seed import link_demo as L
from backend.seed.init_data import run_seed
from backend.services import clean_start, wms_downlink as dl
from backend.services.wms_sso import access_for, decrypt_secret

WMS_URL = "https://wms.example.com"


class FakeRequest:
    base_url = "https://hr.example.com/"
    headers = {"x-forwarded-proto": "https"}


class LinkDemoTests(unittest.TestCase):
    def setUp(self):
        clean_start._metadata()
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine)
        with mock.patch.dict(os.environ, {"ADMIN_PASSWORD": "Rehearsal-admin-123"}), self.Session() as db:
            run_seed(db)
            db.commit()
        with self.engine.begin() as conn:   # the production state: test data purged, demo seed off
            clean_start.purge(conn, "confirm-test")
        self.env = mock.patch.dict(os.environ, {"PUBLIC_URL": "", "APP_URL": ""})
        self.env.start()
        self.addCleanup(self.env.stop)

    def setup_demo(self, value="2026-11-04"):
        with self.Session() as db:
            made = L.run(db, value, WMS_URL)
            db.commit()
        return made

    def test_creates_the_demo_once_and_nothing_usable_until_the_admin_acts(self):
        made = self.setup_demo()
        self.assertEqual((made["people"], made["packages"], made["job"], made["tenant_slug"]),
                         (5, 2, L.JOB_NO, "segen-demo-warehouse"))
        with self.Session() as db:
            inst = db.scalar(select(WmsInstance))
            self.assertEqual((inst.warehouse_code, inst.base_url, inst.tenant_slug, inst.active, inst.ingest_source_id),
                             ("SEGEN", WMS_URL, "segen-demo-warehouse", True, None))   # no push key before 生成对接码
            self.assertGreaterEqual(len(decrypt_secret(inst.secret_cipher)), 32)
            for username in ("sgmanager", "sgworker1"):   # no known password before 重置密码 (a random one per account)
                account = db.scalar(select(User).where(User.username == username))
                self.assertFalse(bcrypt.checkpw(b"", account.password_hash.encode()))
                self.assertTrue(account.is_active)
        with self.Session() as db:   # the next boot with the same value: nothing doubles
            self.assertIsNone(L.run(db, "2026-11-04", WMS_URL))
        with self.Session() as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(Employee)), 5)
            self.assertEqual(db.scalar(select(func.count()).select_from(WorkJob)), 1)
            self.assertEqual(db.scalar(select(func.count()).select_from(WorkJobMember)), 2)
            self.assertEqual(db.scalar(select(func.count()).select_from(WmsInstance)), 1)

    def test_pairing_code_and_password_reset_make_it_work(self):
        self.setup_demo()
        with self.Session() as db:
            admin = db.scalar(select(User).where(User.username == "admin"))
            inst = db.scalar(select(WmsInstance))
            answer = wl.pairing_code(inst.id, FakeRequest(), admin, db)
            payload = json.loads(base64.urlsafe_b64decode(answer["code"] + "=" * (-len(answer["code"]) % 4)))
            self.assertEqual((payload["hr_url"], payload["tenant_slug"], payload["warehouse_code"]),
                             ("https://hr.example.com", "segen-demo-warehouse", "SEGEN"))
            inst = db.get(WmsInstance, inst.id)
            self.assertEqual(decrypt_secret(inst.secret_cipher), payload["sso_secret"])
            self.assertEqual(db.get(IngestSource, inst.ingest_source_id).key_hash, _hash_key(payload["ingest_key"]))
            worker = db.scalar(select(User).where(User.username == "sgworker1"))
            admin_router.reset_password(worker.id, {"new_password": "Worker-pass-123"}, admin, db)
            self.assertTrue(bcrypt.checkpw(b"Worker-pass-123", db.get(User, worker.id).password_hash.encode()))
            roles = {u: access_for(db, db.scalar(select(User).where(User.username == u)), inst)[0]
                     for u in ("sgmanager", "sgleader", "sgworker1", "sgworker3")}
            self.assertEqual(roles, {"sgmanager": "admin", "sgleader": "worker", "sgworker1": "worker", "sgworker3": "worker"})
            snap = dl.build_snapshot(db, inst)
            self.assertEqual([j["job_no"] for j in snap["dispatch"]], [L.JOB_NO])
            self.assertEqual(sorted(snap["dispatch"][0]["emp_nos"]), ["TEST-SG-003", "TEST-SG-004"])
            self.assertEqual(snap["wms_mode"], "hub")
            self.assertNotIn("roster", snap)   # the roster stays off until an admin confirms VVT + information

    def test_a_new_value_adds_nothing_twice_and_bad_input_changes_nothing(self):
        for url in ("", "http://wms.example.com"):   # no WMS address, or plain http to a real host (wms_links._apply)
            with mock.patch.dict(os.environ, {L.ENV: "2026-11-04", L.ENV_URL: url}):
                self.assertIsNone(L.run_on_boot(self.Session))   # logged, rolled back, start-up goes on
        with self.Session() as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(Employee)), 0)
            self.assertIsNone(db.get(SystemSetting, L.MARKER_KEY))
        self.setup_demo("2026-11-04")
        self.assertIsNotNone(self.setup_demo("2026-12-01"))
        with self.Session() as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(Employee)), 5)
            self.assertEqual(db.scalar(select(func.count()).select_from(WmsInstance)), 1)

    def test_legacy_tables_drop_only_on_postgresql(self):
        with mock.patch.dict(os.environ, {clean_start.LEGACY_ENV: "confirm-test"}):
            self.assertIsNone(clean_start.drop_legacy_on_boot(self.engine))

    def test_old_usernames_are_renamed_once(self):
        """Set up on 2026-11-04 with an underscore (sg_worker1 …): the next boot renames the TEST logins to letters and
        digits only (services/login_id), keeping the same accounts, passwords and links; nothing else is set up again."""
        self.setup_demo()
        with self.Session() as db:
            for old, new in L.OLD_USERNAMES.items():   # as they were set up before the rule
                db.scalar(select(User).where(User.username == new)).username = old
            worker = db.scalar(select(User).where(User.username == "sg_worker1"))
            worker_id, worker_hash = worker.id, worker.password_hash
            db.commit()
        self.assertIsNone(self.setup_demo())   # same value: already set up, only the rename runs
        with self.Session() as db:
            names = set(db.scalars(select(User.username).where(User.username.in_(list(L.OLD_USERNAMES.values())))).all())
            self.assertEqual(names, set(L.OLD_USERNAMES.values()))
            self.assertIsNone(db.scalar(select(User.id).where(User.username.in_(list(L.OLD_USERNAMES)))))
            worker = db.get(User, worker_id)
            self.assertEqual((worker.username, worker.password_hash), ("sgworker1", worker_hash))
            self.assertEqual(L.rename_old_usernames(db), 0)

    def test_rename_then_a_new_value_in_a_boot_session_without_autoflush(self):
        """Production's SessionLocal does not autoflush: the renamed accounts must be found by their new name when a new
        LINK_DEMO value sets the records up again (no second sgmanager, no unique violation)."""
        self.setup_demo()
        with self.Session() as db:
            for old, new in L.OLD_USERNAMES.items():
                db.scalar(select(User).where(User.username == new)).username = old
            db.commit()
        boot = sessionmaker(bind=self.engine, autoflush=False)
        with boot() as db:
            self.assertIsNotNone(L.run(db, "2026-11-05", WMS_URL))
            db.commit()
        with self.Session() as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(User).where(User.username == "sgmanager")), 1)
            self.assertIsNone(db.scalar(select(User.id).where(User.username.in_(list(L.OLD_USERNAMES)))))

    def test_rename_runs_even_without_the_wms_address(self):
        self.setup_demo()
        with self.Session() as db:
            db.scalar(select(User).where(User.username == "sgworker1")).username = "sg_worker1"
            db.commit()
        with self.Session() as db:
            self.assertIsNone(L.run(db, "2026-11-04", ""))   # same value: already set up, the address is not needed
            db.commit()
        with self.Session() as db:
            self.assertIsNotNone(db.scalar(select(User.id).where(User.username == "sgworker1")))


if __name__ == "__main__":
    unittest.main()
