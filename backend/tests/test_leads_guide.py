"""客户线索列表：带上已建客户项目的线索 id（线索页流程块「项目启动」一步用）。"""
import unittest

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.customer_project import CustomerProject
from backend.models.user import User
from backend.models.website import Lead
from backend.routers import website as R


class LeadsGuideTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.admin = User(username="adm", password_hash="x", display_name="行政", role="admin")
        self.db.add(self.admin)
        self.won = Lead(lead_no="L-1", company="Amazon", contact_name="A", email="a@x.example", status="won")
        self.new = Lead(lead_no="L-2", company="Temu", contact_name="B", email="b@x.example", status="new")
        self.db.add_all([self.won, self.new])
        self.db.commit()
        self.db.add(CustomerProject(project_no="CP-1", title="Amazon · 项目", lead_id=self.won.id, client_name="Amazon"))
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_list_marks_leads_with_a_project(self):
        out = R.list_leads(None, self.admin, self.db)
        self.assertEqual(out["project_lead_ids"], [self.won.id])
        self.assertEqual(out["counts"], {"won": 1, "new": 1})
        self.assertEqual({l["lead_no"] for l in out["items"]}, {"L-1", "L-2"})
