"""A system of a customer that pushes JSON without naming the Content-Type was always understood. FastAPI's newer default
(strict_content_type) answers 422 to it: the app keeps the old behaviour, so an upgrade does not cut a customer off."""
import unittest
from unittest import mock

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend import main
from backend.database import Base, get_db


class JsonWithoutContentTypeTests(unittest.TestCase):
    def test_the_body_is_read(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        db = sessionmaker(bind=engine)()
        try:
            with mock.patch.dict(main.app.dependency_overrides, {get_db: lambda: db}), mock.patch.object(main, "_db_ready", True):
                http = TestClient(main.app)   # no "with": the start-up jobs stay out of the test
                body = b'{"username": "nobody", "password": "wrong"}'
                for headers in ({"Content-Type": "application/json"}, {}):
                    self.assertEqual(http.post("/api/v1/auth/login", content=body, headers=headers).status_code, 401, headers)
        finally:
            db.close()
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
