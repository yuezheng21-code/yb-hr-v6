"""Scorecard profiles read the contact field each entity type actually has."""
import unittest

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.finance import Customer
from backend.models.supplier import Supplier
from backend.models.user import User
from backend.routers.relationship_management import list_relationship_scorecards


class ScorecardProfileTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.admin = User(username="adm", password_hash="x", display_name="Admin", role="admin")
        self.db.add_all([self.admin, Customer(name="Kunde GmbH", contact="Frau Kunde"),
                         Supplier(code="S1", name="Sub GmbH", contact_person="Herr Sub")])
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def _contacts(self, entity_type):
        result = list_relationship_scorecards(entity_type=entity_type, period="2026-10", user=self.admin, db=self.db)
        rows = result["items"] if isinstance(result, dict) else result
        return [row["profile"]["contact"] for row in rows]

    def test_customer_and_supplier_contacts(self):
        self.assertEqual(self._contacts("customer"), ["Frau Kunde"])
        self.assertEqual(self._contacts("supplier"), ["Herr Sub"])


if __name__ == "__main__":
    unittest.main()
