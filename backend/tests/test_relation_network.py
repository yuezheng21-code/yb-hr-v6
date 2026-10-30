"""关系网: customer → contract → warehouse ← supplier staff, aggregated and scoped."""
import unittest
from datetime import date

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.domain import CustomerContract, CustomerWarehouseLink, WorkPackage
from backend.models.employee import Employee
from backend.models.finance import Customer
from backend.models.supplier import Supplier
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.routers import relationship_management as rm


class RelationNetworkTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        db = self.db = sessionmaker(bind=self.engine)()
        self.admin = User(username="adm", password_hash="x", display_name="Admin", role="admin")
        db.add_all([self.admin, Warehouse(code="W1", name="Essen"), Warehouse(code="W2", name="Köln"),
                    Customer(name="ACME"), Customer(name="Beta"), Supplier(code="S1", name="LaborCo")])
        db.flush()
        acme, beta = db.query(Customer).order_by(Customer.id).all()
        supplier = db.query(Supplier).one()
        contract = CustomerContract(contract_no="K-1", customer_id=acme.id, title="Lager Essen", delivery_model="werkvertrag",
                                    effective_from=date(2026, 1, 1), status="active")
        db.add(contract)
        db.flush()
        db.add_all([CustomerWarehouseLink(customer_id=acme.id, warehouse_code="W1"),
                    CustomerWarehouseLink(customer_id=beta.id, warehouse_code="W2"),
                    WorkPackage(package_no="WP-1", customer_contract_id=contract.id, customer_id=acme.id, warehouse_code="W1", name="Inbound",
                                delivery_model="werkvertrag", effective_from=date(2026, 1, 1)),
                    Employee(emp_no="E1", name="A", status="active", source_type="own", primary_warehouse="W1"),
                    Employee(emp_no="E2", name="B", status="active", source_type="own", primary_warehouse="W1"),
                    Employee(emp_no="E3", name="C", status="active", source_type="supplier", supplier_id=supplier.id, primary_warehouse="W2"),
                    Employee(emp_no="E4", name="D", status="left", source_type="own", primary_warehouse="W2")])
        db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_network_links_and_counts(self):
        net = rm.relationship_network(self.admin, self.db)
        nodes = {n["id"]: n for n in net["nodes"]}
        pairs = {(e["from"], e["to"]) for e in net["edges"]}
        acme, beta = (n["id"] for n in sorted((n for n in net["nodes"] if n["kind"] == "customer"), key=lambda n: n["label"]))
        contract = next(n["id"] for n in net["nodes"] if n["kind"] == "contract")
        self.assertIn((acme, contract), pairs)
        self.assertIn((contract, "w:W1"), pairs)
        self.assertNotIn((acme, "w:W1"), pairs)  # already connected through the contract
        self.assertIn((beta, "w:W2"), pairs)  # warehouse link without a work package
        self.assertEqual(nodes["w:W1"]["own_staff"], 2)  # left employees are not counted
        supplier_edge = next(e for e in net["edges"] if e["from"].startswith("s:"))
        self.assertEqual((supplier_edge["to"], supplier_edge["weight"]), ("w:W2", 1))


if __name__ == "__main__":
    unittest.main()
