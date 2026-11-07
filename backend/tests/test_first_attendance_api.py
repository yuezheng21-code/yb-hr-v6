"""HTTP+SQLite intake tests with real canonical access checks and fixture models.

Authentication is a dependency override, not production-token verification.
The fixture uses small Employee/Contract/Document/Warehouse mappings.
"""
from datetime import date
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import Boolean, Column, Date, Integer, String, Table, create_engine, event, select
from sqlalchemy.orm import Session

from backend.tests.test_first_attendance_store import StorageBase, M, S, load_module
from backend.services import first_attendance_case as W

ROOT = Path(__file__).resolve().parents[1]
employees = StorageBase.metadata.tables["employees"]
for name, type_ in (("supplier_id", Integer), ("biz_line", String), ("primary_warehouse", String)):
    employees.append_column(Column(name, type_))
contracts = StorageBase.metadata.tables["employee_contracts"]
for name, type_ in (("employee_id", Integer), ("employer_entity_id", Integer),
                    ("start_date", Date), ("end_date", Date), ("status", String)):
    contracts.append_column(Column(name, type_))


class Employee(StorageBase):
    __table__ = employees


class Contract(StorageBase):
    __table__ = contracts


class Document(StorageBase):
    __tablename__ = "employee_documents"
    id = Column(Integer, primary_key=True)
    employee_id = Column(Integer)
    is_deleted = Column(Boolean, default=False)


class Warehouse(StorageBase):
    __tablename__ = "warehouses"
    id = Column(Integer, primary_key=True)
    code = Column(String)


def mod(name, **attrs):
    result = types.ModuleType(name)
    result.__dict__.update(attrs)
    return result


def get_db():
    raise RuntimeError("test session override required")


def authenticate():
    raise HTTPException(401, "Authentication required")


with patch.dict("sys.modules", {
    "backend.models.employee": mod("backend.models.employee", Employee=Employee),
    "backend.models.warehouse": mod("backend.models.warehouse", Warehouse=Warehouse),
}):
    A = load_module("_intake_canonical_access", ROOT / "services/access.py")

with patch.dict("sys.modules", {
    "backend.database": mod("backend.database", get_db=get_db),
    "backend.middleware.auth": mod("backend.middleware.auth", get_current_user=authenticate),
    "backend.models.personnel": mod("backend.models.personnel", EmployeeContract=Contract, EmployeeDocument=Document),
    "backend.models.user": mod("backend.models.user", User=types.SimpleNamespace),
    "backend.models.first_attendance_case": M,
    "backend.services.access": A,
    "backend.services.first_attendance_store": S,
}):
    R = load_module("_first_attendance_router_test", ROOT / "routers/first_attendance.py")


class IntakeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.engine = create_engine("sqlite:///" + self.temp.name + "/intake.db",
                                    connect_args={"check_same_thread": False})
        @event.listens_for(self.engine, "connect")
        def foreign_keys(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")
        StorageBase.metadata.create_all(self.engine)
        with Session(self.engine) as db:
            db.execute(StorageBase.metadata.tables["legal_entities"].insert(), [{"id": 1}])
            db.add_all([Employee(id=1, supplier_id=1), Employee(id=2, supplier_id=2),
                        Contract(id=1, employee_id=1, employer_entity_id=1,
                                 start_date=date(2026, 1, 1), status="active"),
                        Contract(id=2, employee_id=2, employer_entity_id=1,
                                 start_date=date(2026, 1, 1), status="active"),
                        Document(id=1, employee_id=1, is_deleted=False),
                        Document(id=2, employee_id=2, is_deleted=False),
                        Document(id=3, employee_id=1, is_deleted=True)])
            db.commit()
        self.user = types.SimpleNamespace(role="hr", username="HR-authenticated", permissions=None,
                                          bound_supplier_id=1, bound_biz_line=None,
                                          bound_warehouse=None, bound_zone=None, permission_grants=None)
        self.app = FastAPI()
        self.app.include_router(R.router)
        def session():
            with Session(self.engine) as db:
                yield db
        self.app.dependency_overrides[get_db] = session
        self.app.dependency_overrides[authenticate] = lambda: self.user
        self.matrix = patch.object(A, "_load_permission_matrix")
        self.matrix.start()
        self.client = TestClient(self.app)
        self.body = dict(employee_id=1, contract_id=1, scheduled_at="2026-11-06T08:00:00+01:00",
                         location="WH-1", verification_basis="HR verified the site report",
                         instruction_reference="SHIFT-1")

    def tearDown(self):
        self.client.close()
        self.matrix.stop()
        self.engine.dispose()
        self.temp.cleanup()

    def create(self):
        response = self.client.post("/api/v1/first-attendance", json=self.body)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["id"]

    def test_create_list_detail_history_uses_authenticated_actor(self):
        case_id = self.create()
        detail = self.client.get(f"/api/v1/first-attendance/{case_id}").json()
        self.assertEqual(detail["events"][0]["actor"], "HR-authenticated")
        self.assertEqual(detail["employer_id"], 1)
        self.assertEqual(detail["source"], "hr_report")
        self.assertEqual(len(self.client.get("/api/v1/first-attendance/employees/1").json()), 1)
        self.assertEqual(len(self.client.get(f"/api/v1/first-attendance/{case_id}/revisions").json()), 1)

    def test_duplicate_intake_is_409(self):
        self.create()
        self.assertEqual(self.client.post("/api/v1/first-attendance", json=self.body).status_code, 409)

    def test_cross_employee_contract_and_scope_denied(self):
        self.assertEqual(self.client.post("/api/v1/first-attendance", json={**self.body, "contract_id": 2}).status_code, 404)
        self.assertEqual(self.client.post("/api/v1/first-attendance", json={**self.body, "employee_id": 2, "contract_id": 2}).status_code, 404)
        self.assertEqual(self.client.get("/api/v1/first-attendance/employees/2").status_code, 404)

    def test_non_hr_roles_and_missing_permissions_denied(self):
        for role in ("worker", "mgr", "wh", "fin", "sup", "client", "team_leader"):
            self.user.role = role
            self.assertEqual(self.client.post("/api/v1/first-attendance", json=self.body).status_code, 403)
        self.user.role = "hr"
        self.user.permissions = "[]"
        self.assertEqual(self.client.post("/api/v1/first-attendance", json=self.body).status_code, 403)
        self.user.permissions = '["employees.read", "employees.write"]'
        self.assertEqual(self.client.get("/api/v1/first-attendance/employees/1").status_code, 403)
        self.assertEqual(self.client.post("/api/v1/first-attendance", json=self.body).status_code, 403)

    def test_missing_authentication_rejected(self):
        del self.app.dependency_overrides[authenticate]
        self.assertEqual(self.client.get("/api/v1/first-attendance/employees/1").status_code, 401)

    def test_actor_time_and_employer_cannot_be_forged(self):
        for key, value in (("actor", "admin"), ("recorded_at", "2020-01-01"),
                           ("employer_id", 99), ("source", "scheduler")):
            self.assertEqual(self.client.post("/api/v1/first-attendance", json={**self.body, key: value}).status_code, 422)

    def test_future_naive_and_uncovered_contract_dates_rejected(self):
        for value, status in (("2099-01-01T08:00:00Z", 400), ("2026-11-06T08:00:00", 400),
                              ("2025-12-31T08:00:00Z", 409)):
            self.assertEqual(self.client.post("/api/v1/first-attendance", json={**self.body, "scheduled_at": value}).status_code, status)
        with Session(self.engine) as db:
            contract = db.get(Contract, 1)
            contract.status = "cancelled"
            db.commit()
        self.assertEqual(self.client.post("/api/v1/first-attendance", json=self.body).status_code, 409)

    def test_document_attachment_and_stale_note(self):
        case_id = self.create()
        path = f"/api/v1/first-attendance/{case_id}/notes"
        body = dict(expected_version=1, kind="evidence_received", note="Original RAW/אב", document_ids=[1])
        response = self.client.post(path, json=body)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["events"][-1]["evidence_refs"], ["document:1"])
        self.assertEqual(self.client.post(path, json=body).status_code, 409)
        self.assertEqual(len(self.client.get(f"/api/v1/first-attendance/{case_id}/revisions").json()), 2)

    def test_other_employee_deleted_or_missing_documents_rejected_without_write(self):
        case_id = self.create()
        for doc_id in (2, 3, 999):
            response = self.client.post(f"/api/v1/first-attendance/{case_id}/notes", json=dict(
                expected_version=1, kind="evidence_received", note="Proof", document_ids=[doc_id]))
            self.assertEqual(response.status_code, 404)
        self.assertEqual(self.client.get(f"/api/v1/first-attendance/{case_id}").json()["version"], 1)

    def test_scope_rechecked_after_permission_change_for_all_case_reads_and_write(self):
        case_id = self.create()
        self.user.bound_supplier_id = 2
        for suffix in ("", "/revisions"):
            self.assertEqual(self.client.get(f"/api/v1/first-attendance/{case_id}{suffix}").status_code, 404)
        response = self.client.post(f"/api/v1/first-attendance/{case_id}/notes", json=dict(
            expected_version=1, kind="contact_attempt", note="Called"))
        self.assertEqual(response.status_code, 404)

    def test_missing_employer_and_expired_contract_rejected(self):
        for employer_id, end_date in ((None, None), (1, date(2026, 11, 5))):
            with Session(self.engine) as db:
                contract = db.get(Contract, 1)
                contract.employer_entity_id = employer_id
                contract.end_date = end_date
                db.commit()
            self.assertEqual(self.client.post("/api/v1/first-attendance", json=self.body).status_code, 409)

    def test_failure_after_store_write_rolls_back_http_transaction(self):
        case_id = self.create()
        original = S.save_case
        def fail_after_write(*args, **kwargs):
            original(*args, **kwargs)
            raise RuntimeError("fixture failure before commit")
        with patch.object(S, "save_case", side_effect=fail_after_write), \
                TestClient(self.app, raise_server_exceptions=False) as client:
            response = client.post(f"/api/v1/first-attendance/{case_id}/notes", json=dict(
                expected_version=1, kind="contact_attempt", note="Contacted worker"))
            self.assertEqual(response.status_code, 500)
        detail = self.client.get(f"/api/v1/first-attendance/{case_id}").json()
        self.assertEqual(detail["version"], 1)
        self.assertEqual(len(self.client.get(f"/api/v1/first-attendance/{case_id}/revisions").json()), 1)

    def move(self, case_id, version, target, **fields):
        return self.client.post(f"/api/v1/first-attendance/{case_id}/transition", json=dict(
            expected_version=version, target=target, reason="HR reviewed the contact record", **fields))

    def close(self, case_id, outcome="absence_recorded", **fields):
        response = self.move(case_id, 1, "hr_review")
        self.assertEqual(response.status_code, 200, response.text)
        response = self.move(case_id, 2, "resolved", outcome=outcome, **fields)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_lifecycle_resolution_reopen_and_late_evidence_preserve_history(self):
        case_id = self.create()
        closed = self.close(case_id, "termination_referred")
        blocked_note = self.client.post(f"/api/v1/first-attendance/{case_id}/notes", json=dict(
            expected_version=3, kind="evidence_received", note="Late proof", document_ids=[1]))
        self.assertEqual(blocked_note.status_code, 400)
        reopened = self.client.post(f"/api/v1/first-attendance/{case_id}/reopen", json=dict(
            expected_version=3, reason="Late proof received"))
        self.assertEqual(reopened.status_code, 200, reopened.text)
        self.assertEqual(reopened.json()["state"], "hr_review")
        saved = self.client.post(f"/api/v1/first-attendance/{case_id}/notes", json=dict(
            expected_version=4, kind="evidence_received", note="Original evidence", document_ids=[1]))
        self.assertEqual(saved.status_code, 200)
        history = self.client.get(f"/api/v1/first-attendance/{case_id}/revisions").json()
        self.assertEqual([row["version"] for row in history], [1, 2, 3, 4, 5])
        self.assertEqual(history[2]["outcome"], "termination_referred")
        self.assertEqual(history[3]["events"][-1]["actor"], self.user.username)
        with Session(self.engine) as db:
            contract = db.get(Contract, 1)
            self.assertEqual((contract.status, contract.start_date, contract.end_date),
                             ("active", date(2026, 1, 1), None))

    def test_review_required_and_unsupported_outcomes_rejected(self):
        case_id = self.create()
        self.assertEqual(self.move(case_id, 1, "resolved", outcome="absence_recorded").status_code, 400)
        self.assertEqual(self.move(case_id, 1, "hr_review", outcome="absence_recorded").status_code, 400)
        self.assertEqual(self.move(case_id, 1, "hr_review", actor="forged").status_code, 422)
        self.assertEqual(self.move(case_id, 1, "resolved", outcome="terminate_contract").status_code, 422)
        self.assertEqual(self.client.get(f"/api/v1/first-attendance/{case_id}").json()["version"], 1)

    def test_stale_transition_and_reopen_are_409(self):
        case_id = self.create()
        self.close(case_id)
        self.assertEqual(self.move(case_id, 1, "contacting").status_code, 409)
        response = self.client.post(f"/api/v1/first-attendance/{case_id}/reopen", json=dict(
            expected_version=2, reason="New facts"))
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.client.get(f"/api/v1/first-attendance/{case_id}").json()["version"], 3)

    def test_decision_permission_required_even_with_employee_write(self):
        case_id = self.create()
        self.user.permissions = '["personnel.read", "employees.read", "employees.write"]'
        self.assertEqual(self.move(case_id, 1, "hr_review").status_code, 403)
        self.assertEqual(self.client.post(f"/api/v1/first-attendance/{case_id}/reopen", json=dict(
            expected_version=1, reason="New facts")).status_code, 403)
        self.user.permissions = None
        self.user.bound_supplier_id = 2
        self.assertEqual(self.move(case_id, 1, "hr_review").status_code, 404)
        self.user.role = "mgr"
        self.assertEqual(self.move(case_id, 1, "hr_review").status_code, 403)

    def test_attendance_and_later_arrangement_require_valid_resolution_fields(self):
        case_id = self.create()
        self.assertEqual(self.move(case_id, 1, "hr_review").status_code, 200)
        for fields in ({"outcome": "attended"},
                       {"outcome": "attended", "actual_attendance_at": "2026-11-06T10:00:00"},
                       {"outcome": "attended", "actual_attendance_at": "2099-01-01T10:00:00Z"},
                       {"outcome": "later_attendance_agreed"}):
            self.assertEqual(self.move(case_id, 2, "resolved", **fields).status_code, 400)
        response = self.move(case_id, 2, "resolved", outcome="attended",
                             actual_attendance_at="2026-11-06T09:00:00+01:00")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotEqual(response.json()["actual_attendance_at"], response.json()["scheduled_at"])

    def test_reopen_needs_nonblank_reason_and_resolved_state(self):
        case_id = self.create()
        path = f"/api/v1/first-attendance/{case_id}/reopen"
        self.assertEqual(self.client.post(path, json=dict(expected_version=1, reason="New facts")).status_code, 400)
        self.close(case_id, "later_attendance_agreed", agreement_reference="HR agreement REF-2")
        self.assertEqual(self.client.post(path, json=dict(expected_version=3, reason=" ")).status_code, 400)

    def test_decision_write_failure_rolls_back_snapshot_and_revision(self):
        case_id = self.create()
        original = S.save_case
        def fail_after_write(*args, **kwargs):
            original(*args, **kwargs)
            raise RuntimeError("fixture decision write failure")
        with patch.object(S, "save_case", side_effect=fail_after_write), \
                TestClient(self.app, raise_server_exceptions=False) as client:
            response = client.post(f"/api/v1/first-attendance/{case_id}/transition", json=dict(
                expected_version=1, target="hr_review", reason="Review"))
            self.assertEqual(response.status_code, 500)
        self.assertEqual(self.client.get(f"/api/v1/first-attendance/{case_id}").json()["version"], 1)
        self.assertEqual(len(self.client.get(f"/api/v1/first-attendance/{case_id}/revisions").json()), 1)


if __name__ == "__main__":
    unittest.main()
