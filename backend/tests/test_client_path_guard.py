"""A client account may call /api/v1/auth/, /api/v1/client-bi and /api/v1/verifications only (middleware.auth). The check
must read the path the router matched: request.url is rebuilt from the Host header, which the caller writes, so a forged
Host such as 「x/api/v1/client-bi?」 made every other address look like an allowed one (CVE-2026-48710)."""
import unittest

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base, get_db
from backend.middleware.auth import create_access_token, get_current_user
from backend.models.user import User

FORGED = ("x/api/v1/client-bi?", "x/api/v1/client-bi#", "x/api/v1/auth/?", "x/api/v1/verifications?")


class ClientPathGuardTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.users = {role: User(username=role, password_hash="x", display_name=role, role=role) for role in ("client", "hr")}
        self.db.add_all(self.users.values())
        self.db.commit()
        app = FastAPI()
        app.dependency_overrides[get_db] = lambda: self.db

        @app.get("/api/v1/containers")
        @app.get("/api/v1/client-bi/overview")
        def answer(user: User = Depends(get_current_user)):
            return {"role": user.role}
        self.http = TestClient(app)

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def status(self, role, path, host=None):
        user = self.users[role]
        headers = {"Authorization": f"Bearer {create_access_token({'sub': str(user.id), 'role': role})}"}
        return self.http.get(path, headers={**headers, **({"Host": host} if host else {})}).status_code

    def test_a_forged_host_opens_nothing_for_a_client(self):
        self.assertEqual(self.status("client", "/api/v1/containers"), 403)
        for host in FORGED:
            self.assertEqual(self.status("client", "/api/v1/containers", host), 403, host)

    def test_the_clients_own_pages_and_other_roles_are_unchanged(self):
        self.assertEqual(self.status("client", "/api/v1/client-bi/overview"), 200)
        self.assertEqual(self.status("client", "/api/v1/client-bi/overview", "x/other?"), 200)
        self.assertEqual(self.status("hr", "/api/v1/containers"), 200)


if __name__ == "__main__":
    unittest.main()
