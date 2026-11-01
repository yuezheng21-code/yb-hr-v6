"""通讯录: the people a page may hand work to — role filter, name search, workers and clients hidden by default,
inactive accounts never listed, workers and clients cannot read it."""
import unittest

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.user import User
from backend.routers import directory as R


class DirectoryTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.admin = User(username="adm", password_hash="x", display_name="行政 Anna", role="admin")
        self.fin1 = User(username="fin1", password_hash="x", display_name="财务 Bo", role="fin")
        self.fin2 = User(username="fin2", password_hash="x", display_name="财务 Chen", role="fin", is_active=False)
        self.wh = User(username="wh1", password_hash="x", display_name="仓库 Dai", role="wh", bound_warehouse="W1")
        self.worker = User(username="w1", password_hash="x", display_name="工人 Ed", role="worker")
        self.client = User(username="c1", password_hash="x", display_name="甲方 Fu", role="client")
        self.db.add_all([self.admin, self.fin1, self.fin2, self.wh, self.worker, self.client])
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_default_list_hides_workers_clients_and_inactive(self):
        rows = R.list_users(None, None, 0, self.wh, self.db)
        self.assertEqual({r["username"] for r in rows}, {"adm", "wh1", "fin1"})
        self.assertEqual([r["display_name"] for r in rows], sorted(r["display_name"] for r in rows))  # ordered by name
        self.assertEqual(next(r for r in rows if r["username"] == "wh1"),
                         {"username": "wh1", "display_name": "仓库 Dai", "role": "wh", "role_label": "仓库管理", "bound_warehouse": "W1"})
        with_workers = {r["username"] for r in R.list_users(None, None, 1, self.admin, self.db)}
        self.assertEqual(with_workers, {"adm", "wh1", "fin1", "w1", "c1"})

    def test_role_filter_and_search(self):
        self.assertEqual([r["username"] for r in R.list_users("fin", None, 0, self.admin, self.db)], ["fin1"])
        self.assertEqual({r["username"] for r in R.list_users("fin,admin", None, 0, self.admin, self.db)}, {"adm", "fin1"})
        self.assertEqual([r["username"] for r in R.list_users(None, "dai", 0, self.admin, self.db)], ["wh1"])
        self.assertEqual([r["username"] for r in R.list_users(None, "财务", 0, self.admin, self.db)], ["fin1"])
        # asking for workers by role still needs include_workers
        self.assertEqual(R.list_users("worker", None, 0, self.admin, self.db), [])
        self.assertEqual([r["username"] for r in R.list_users("worker", None, 1, self.admin, self.db)], ["w1"])

    def test_workers_and_clients_cannot_read(self):
        sup = User(username="sup1", password_hash="x", display_name="劳务供应商", role="sup")
        self.db.add(sup)
        self.db.commit()
        for who in (self.worker, self.client, sup):   # outside parties: workers, client logins, labour suppliers
            with self.assertRaises(HTTPException) as denied:
                R.list_users(None, None, 0, who, self.db)
            self.assertEqual(denied.exception.status_code, 403)
        # the worker / client listing is for the roles that dispatch people; others get the staff list only
        fin = User(username="fin9", password_hash="x", display_name="财务", role="fin")
        self.db.add(fin)
        self.db.commit()
        self.assertFalse(any(p["role"] in ("worker", "client") for p in R.list_users(None, None, 1, fin, self.db)))
        self.assertTrue(any(p["role"] == "worker" for p in R.list_users(None, None, 1, self.admin, self.db)))

    def test_load_people_validates_existence_activity_and_role(self):
        people = R.load_people(self.db, ["fin1", "adm"], roles={"fin", "admin"}, role_hint="财务")
        self.assertEqual([p.username for p in people], ["fin1", "adm"])
        with self.assertRaises(HTTPException) as missing:
            R.load_people(self.db, ["nobody"])
        self.assertEqual(missing.exception.status_code, 422)
        with self.assertRaises(HTTPException):
            R.load_people(self.db, ["fin2"])  # inactive
        with self.assertRaises(HTTPException) as wrong:
            R.load_people(self.db, ["wh1"], roles={"fin", "admin"}, role_hint="财务")
        self.assertIn("下一步由财务处理，仓库 Dai 不是该部门的人", wrong.exception.detail)
        self.assertEqual(R.clean_usernames([" fin1 ", "", "fin1", None], 5), ["fin1"])
        with self.assertRaises(HTTPException):
            R.clean_usernames(["a", "b", "c"], 2)


if __name__ == "__main__":
    unittest.main()
