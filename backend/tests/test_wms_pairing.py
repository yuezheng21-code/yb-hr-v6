"""对接码: one string from HR that carries the address, warehouse, a fresh ingest key and a fresh SSO secret
for one WMS; both secrets rotate on every call; the code is returned once and never stored."""
import base64
import json
import os
import unittest
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.requests import Request

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.audit_log import AuditLog
from backend.models.operation import IngestSource
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.models.wms_link import WmsInstance
from backend.routers import operations
from backend.routers import wms_links as wl
from backend.services import wms_sso

SECRET = "s" * 40


def fake_request(scheme="https", host="hr.example.com", port=443, headers=()):
    return Request({"type": "http", "method": "POST", "scheme": scheme, "server": (host, port), "path": "/api/v1/wms/instances/1/pairing-code",
                    "root_path": "", "query_string": b"", "headers": [(k.lower().encode(), v.encode()) for k, v in headers]})


def decode(code: str) -> dict:
    return json.loads(base64.urlsafe_b64decode(code + "=" * (-len(code) % 4)).decode())


class WmsPairingTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        db = self.db = sessionmaker(bind=self.engine)()
        self.admin = User(username="adm", password_hash="x", display_name="Admin", role="admin")
        self.hr = User(username="hr1", password_hash="x", display_name="HR", role="hr")
        db.add_all([self.admin, self.hr, Warehouse(code="W1", name="Essen")])
        db.commit()
        self.inst = wl.create_instance(wl.InstanceIn(name="Kunde A Essen", warehouse_code="w1", base_url="https://wms.example.com",
                                                     tenant_slug="Kunde-A", secret=SECRET), self.admin, db)
        self.env = mock.patch.dict(os.environ, {"PUBLIC_URL": "", "APP_URL": ""})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.db.close()
        self.engine.dispose()

    def test_code_carries_working_credentials(self):
        out = wl.pairing_code(self.inst["id"], fake_request(), self.admin, self.db)
        self.assertEqual((out["hr_url"], out["warehouse_code"]), ("https://hr.example.com", "W1"))
        self.assertNotIn("sso_secret", json.dumps({k: v for k, v in out.items() if k != "code"}))
        payload = decode(out["code"])
        self.assertEqual(payload["v"], 1)
        self.assertEqual((payload["hr_url"], payload["tenant_slug"], payload["warehouse_code"], payload["instance_name"]),
                         ("https://hr.example.com", "kunde-a", "W1", "Kunde A Essen"))
        self.assertTrue(payload["issued_at"].endswith("Z"))
        self.assertGreaterEqual(len(payload["sso_secret"]), 32)
        self.assertTrue(payload["ingest_key"].startswith("ybk_"))
        # the ingest key authenticates with the right scopes and warehouse
        src = operations.authenticate_source(self.db, payload["ingest_key"], "ops:write")
        operations.authenticate_source(self.db, payload["ingest_key"], "containers:write")
        self.assertEqual((src.id, src.name, src.system, src.default_warehouse, src.enabled), (out["source_id"], "WMS · Kunde A Essen", "generic", "W1", True))
        self.assertEqual(src.key_prefix, payload["ingest_key"][:10])
        with self.assertRaises(HTTPException):
            operations.authenticate_source(self.db, payload["ingest_key"], "employees:read")
        # HR now signs SSO tokens with the secret in the code
        row = self.db.get(WmsInstance, self.inst["id"])
        self.assertEqual(wms_sso.decrypt_secret(row.secret_cipher), payload["sso_secret"])
        self.assertNotIn(payload["sso_secret"], row.secret_cipher)
        # audited, without the secrets
        log = self.db.scalar(select(AuditLog).where(AuditLog.action == "wms_pairing_code"))
        self.assertEqual((log.username, log.target_table, log.target_id), ("adm", "wms_instances", str(row.id)))
        self.assertNotIn(payload["ingest_key"], log.detail)
        self.assertNotIn(payload["sso_secret"], log.detail)

    def test_second_code_rotates_both_and_reuses_the_source(self):
        first = decode(wl.pairing_code(self.inst["id"], fake_request(), self.admin, self.db)["code"])
        second_out = wl.pairing_code(self.inst["id"], fake_request(), self.admin, self.db)
        second = decode(second_out["code"])
        self.assertNotEqual(first["ingest_key"], second["ingest_key"])
        self.assertNotEqual(first["sso_secret"], second["sso_secret"])
        self.assertEqual(len(self.db.scalars(select(IngestSource)).all()), 1)  # same source, new key
        with self.assertRaises(HTTPException):
            operations.authenticate_source(self.db, first["ingest_key"], "ops:write")
        operations.authenticate_source(self.db, second["ingest_key"], "ops:write")
        self.assertEqual(wms_sso.decrypt_secret(self.db.get(WmsInstance, self.inst["id"]).secret_cipher), second["sso_secret"])
        self.assertEqual(self.db.scalar(select(IngestSource)).key_prefix, second["ingest_key"][:10])

    def test_rename_or_duplicate_name_keeps_one_source_per_instance(self):
        first = decode(wl.pairing_code(self.inst["id"], fake_request(), self.admin, self.db)["code"])
        inst = self.db.get(WmsInstance, self.inst["id"])
        body = wl.InstanceIn(name="Kunde A (Essen)", warehouse_code=inst.warehouse_code, base_url=inst.base_url, tenant_slug=inst.tenant_slug, active=True)
        wl.update_instance(inst.id, body, self.admin, self.db)
        renamed = decode(wl.pairing_code(self.inst["id"], fake_request(), self.admin, self.db)["code"])
        self.assertEqual(len(self.db.scalars(select(IngestSource)).all()), 1)             # renamed: same source, renamed
        self.assertEqual(self.db.scalar(select(IngestSource)).name, "WMS · Kunde A (Essen)")
        with self.assertRaises(HTTPException):                                            # the old key is really dead
            operations.authenticate_source(self.db, first["ingest_key"], "ops:write")
        operations.authenticate_source(self.db, renamed["ingest_key"], "ops:write")
        # a second instance with the same name gets its own source, and does not steal the first one
        other = wl.create_instance(wl.InstanceIn(name="Kunde A (Essen)", warehouse_code=inst.warehouse_code, base_url="https://wms2.example.com",
                                                 tenant_slug="kunde-a-2", secret="x" * 40, active=True), self.admin, self.db)
        third = decode(wl.pairing_code(other["id"], fake_request(), self.admin, self.db)["code"])
        self.assertEqual(len(self.db.scalars(select(IngestSource)).all()), 2)
        operations.authenticate_source(self.db, renamed["ingest_key"], "ops:write")      # first instance still works
        operations.authenticate_source(self.db, third["ingest_key"], "ops:write")
        # deactivating the instance disables its pushes
        wl.update_instance(other["id"], wl.InstanceIn(name="Kunde A (Essen)", warehouse_code=inst.warehouse_code, base_url="https://wms2.example.com",
                                                      tenant_slug="kunde-a-2", active=False), self.admin, self.db)
        with self.assertRaises(HTTPException):
            operations.authenticate_source(self.db, third["ingest_key"], "ops:write")
        # an instance paired before the id binding existed adopts its old source (same name + warehouse, not bound elsewhere)
        legacy = wl.create_instance(wl.InstanceIn(name="Alt", warehouse_code=inst.warehouse_code, base_url="https://wms3.example.com",
                                                  tenant_slug="alt", secret="y" * 40, active=True), self.admin, self.db)
        self.db.add(IngestSource(name="WMS · Alt", system="generic", key_prefix="old", key_hash="old", default_warehouse=inst.warehouse_code, total_received=0))
        self.db.commit()
        wl.pairing_code(legacy["id"], fake_request(), self.admin, self.db)
        self.assertEqual(len(self.db.scalars(select(IngestSource).where(IngestSource.name == "WMS · Alt")).all()), 1)
        self.assertEqual(self.db.get(WmsInstance, legacy["id"]).ingest_source_id, self.db.scalar(select(IngestSource.id).where(IngestSource.name == "WMS · Alt")))
        self.assertFalse(wl._public_url_ok("http://localhost.attacker.example/x"))
        self.assertTrue(wl._public_url_ok("http://localhost:8819") and wl._public_url_ok("https://hr.example.com"))

    def test_hr_url_sources_and_guards(self):
        with mock.patch.dict(os.environ, {"PUBLIC_URL": "https://hr.yuanbo.example/"}):
            self.assertEqual(decode(wl.pairing_code(self.inst["id"], fake_request(host="internal", scheme="http"), self.admin, self.db)["code"])["hr_url"],
                             "https://hr.yuanbo.example")
        # behind the platform's TLS proxy the request arrives as http with X-Forwarded-Proto
        out = wl.pairing_code(self.inst["id"], fake_request(scheme="http", host="hr.example.com", port=80, headers=[("X-Forwarded-Proto", "https")]), self.admin, self.db)
        self.assertEqual(out["hr_url"], "https://hr.example.com")
        self.assertEqual(wl.pairing_code(self.inst["id"], fake_request(scheme="http", host="localhost", port=8000), self.admin, self.db)["hr_url"], "http://localhost:8000")
        with self.assertRaises(HTTPException) as ctx:
            wl.pairing_code(self.inst["id"], fake_request(scheme="http", host="10.0.0.5", port=8000), self.admin, self.db)
        self.assertEqual(ctx.exception.status_code, 422)
        with self.assertRaises(HTTPException):  # admin only
            wl.pairing_code(self.inst["id"], fake_request(), self.hr, self.db)
        # an instance without a warehouse cannot pair: the pushes would have nowhere to go
        other = wl.create_instance(wl.InstanceIn(name="No WH", base_url="https://x.example.com", tenant_slug="xy", secret=SECRET), self.admin, self.db)
        with self.assertRaises(HTTPException) as ctx:
            wl.pairing_code(other["id"], fake_request(), self.admin, self.db)
        self.assertEqual(ctx.exception.status_code, 422)
        self.assertIn("仓库", ctx.exception.detail)


if __name__ == "__main__":
    unittest.main()
