"""Admin arranges the shared menu layout; everyone reads it; invalid layouts are refused."""
import unittest

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.user import User
from backend.routers import admin


class NavLayoutTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.admin = User(username="adm", password_hash="x", display_name="Admin", role="admin")
        self.hr = User(username="hr1", password_hash="x", display_name="HR One", role="hr")
        self.db.add_all([self.admin, self.hr])
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_admin_saves_everyone_reads_and_reset(self):
        self.assertIsNone(admin.get_nav_layout(self.hr, self.db)["layout"])
        layout = [{"group": " 人事中心 ", "items": ["employees", "hr_management"]}, {"group": "公司", "items": ["dashboard"]}]
        admin.save_nav_layout({"layout": layout}, self.admin, self.db)
        self.assertEqual(admin.get_nav_layout(self.hr, self.db)["layout"][0], {"group": "人事中心", "items": ["employees", "hr_management"]})
        admin.save_nav_layout({"layout": None}, self.admin, self.db)
        self.assertIsNone(admin.get_nav_layout(self.hr, self.db)["layout"])

    def test_only_admin_and_valid_layouts(self):
        with self.assertRaises(HTTPException):
            admin.save_nav_layout({"layout": [{"group": "X", "items": ["dashboard"]}]}, self.hr, self.db)
        for bad in ([], [{"group": "", "items": []}], [{"group": "A", "items": ["x"]}, {"group": "B", "items": ["x"]}]):
            with self.assertRaises(HTTPException):
                admin.save_nav_layout({"layout": bad}, self.admin, self.db)


if __name__ == "__main__":
    unittest.main()
