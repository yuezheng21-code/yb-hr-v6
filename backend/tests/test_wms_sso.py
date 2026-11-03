"""Account bridging into client-warehouse WMS: who may enter, signed one-time links, revoke on loss of access.

The worker here has an employee record whose home warehouse is W1 (the instance's warehouse). These tests used to
assert that a bare worker account — no employee record, no warehouse — got WMS 'worker' at the instance: that was the
access hole (every active worker could enter every WMS). A worker now enters only the WMS of a warehouse they may work
at today (employee_site_codes: home / secondary warehouse or an active placement); see test_wms_access_scope.py."""
import unittest
from unittest import mock

import jwt
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.employee import Employee
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.models.wms_link import WmsInstance
from backend.routers import wms_links as wl
from backend.services import wms_sso

SECRET = "s" * 40


class WmsSsoTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        db = self.db = sessionmaker(bind=self.engine)()
        self.admin = User(username="adm", password_hash="x", display_name="Admin", role="admin")
        self.worker = User(username="w1", password_hash="x", display_name="Ann", role="worker")
        self.client = User(username="c1", password_hash="x", display_name="Client", role="client")
        self.hr = User(username="hr1", password_hash="x", display_name="HR", role="hr")
        db.add_all([self.admin, self.worker, self.client, self.hr, Warehouse(code="W1", name="Essen")])
        db.commit()
        db.add(Employee(emp_no="E1", name="Ann", status="active", source_type="own", primary_warehouse="W1", user_id=self.worker.id))
        db.commit()
        self.inst = wl.create_instance(wl.InstanceIn(name="Kunde A Essen", warehouse_code="w1", base_url="https://wms.example.com/",
                                                     tenant_slug="Kunde-A", secret=SECRET), self.admin, db)

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def _claims(self, url):
        token = url.split("?t=")[1]
        return jwt.decode(token, SECRET, algorithms=["HS256"], audience="kunde-a", issuer="yb-hr")

    def test_secret_stored_encrypted_never_returned(self):
        row = self.db.get(WmsInstance, self.inst["id"])
        self.assertNotIn(SECRET, row.secret_cipher)
        self.assertEqual(wms_sso.decrypt_secret(row.secret_cipher), SECRET)
        self.assertEqual(row.base_url, "https://wms.example.com")
        for view in wl.list_instances(self.admin, self.db) + [self.inst]:
            self.assertNotIn("secret", " ".join(view))
        with self.assertRaises(HTTPException):
            wl.create_instance(wl.InstanceIn(name="XY", base_url="https://x.example.com", tenant_slug="xy", secret=SECRET), self.hr, self.db)

    def test_roles_and_launch(self):
        mine = wl.list_instances(self.worker, self.db)
        self.assertEqual([(i["my_role"], i["targets"]) for i in mine], [("worker", ["console", "pda"])])
        self.assertEqual(wl.list_instances(self.hr, self.db), [])
        self.assertEqual(wl.list_instances(self.client, self.db), [])
        claims = self._claims(wl.launch(self.inst["id"], wl.LaunchIn(target="pda"), self.worker, self.db)["url"])
        self.assertEqual((claims["sub"], claims["role"], claims["target"]), (str(self.worker.id), "worker", "pda"))
        self.assertTrue(claims["jti"])
        self.assertLessEqual(claims["exp"] - claims["iat"], 60)
        with self.assertRaises(HTTPException):
            wl.launch(self.inst["id"], wl.LaunchIn(target="oms"), self.worker, self.db)
        with self.assertRaises(HTTPException):
            wl.launch(self.inst["id"], wl.LaunchIn(target="console"), self.hr, self.db)

    def test_client_override_and_block_revokes(self):
        with self.assertRaises(HTTPException):
            wl.set_access(self.inst["id"], self.client.id, wl.LinkIn(role="client"), self.admin, self.db)
        wl.set_access(self.inst["id"], self.client.id, wl.LinkIn(role="client", client_code="BRAND1"), self.admin, self.db)
        claims = self._claims(wl.launch(self.inst["id"], wl.LaunchIn(target="oms"), self.client, self.db)["url"])
        self.assertEqual((claims["role"], claims["client_code"]), ("client", "BRAND1"))
        users = {u["username"]: u for u in wl.instance_users(self.inst["id"], self.admin, self.db)}
        self.assertEqual(users["c1"]["override"], "client")
        self.assertNotIn("hr1", users)
        with mock.patch.object(wms_sso.httpx, "post") as post:
            post.return_value.status_code = 200
            wl.set_access(self.inst["id"], self.worker.id, wl.LinkIn(role="none"), self.admin, self.db)
            self.assertEqual(post.call_count, 1)
            url, body = post.call_args.args[0], post.call_args.kwargs["json"]
        self.assertEqual(url, "https://wms.example.com/api/v2/sso/revoke")
        revoke = jwt.decode(body["token"], SECRET, algorithms=["HS256"], audience="kunde-a")
        self.assertEqual((revoke["sub"], revoke["action"]), (str(self.worker.id), "revoke"))
        self.assertEqual(wl.list_instances(self.worker, self.db), [])
        wl.set_access(self.inst["id"], self.worker.id, wl.LinkIn(role=None), self.admin, self.db)
        self.assertEqual(wl.list_instances(self.worker, self.db)[0]["my_role"], "worker")

    def test_warehouse_scope_and_deactivation(self):
        self.worker.bound_warehouse = "W2"
        self.db.commit()
        self.assertEqual(wl.list_instances(self.worker, self.db), [])
        with mock.patch.object(wms_sso.httpx, "post") as post:
            post.return_value.status_code = 200
            wms_sso.revoke_lost(self.db, self.worker, wait=True)
            self.assertEqual(post.call_count, 1)
            post.reset_mock()
            self.worker.bound_warehouse = "W1"
            self.db.commit()
            wms_sso.revoke_lost(self.db, self.worker, wait=True)
            self.assertEqual(post.call_count, 0)
            self.worker.is_active = False
            wms_sso.revoke_everywhere(self.db, self.worker.id, wait=True)
            self.assertEqual(post.call_count, 1)
        with mock.patch.object(wms_sso.httpx, "post", side_effect=OSError("down")):
            self.assertFalse(wms_sso.revoke(self.db.get(WmsInstance, self.inst["id"]), self.worker.id))


if __name__ == "__main__":
    unittest.main()
