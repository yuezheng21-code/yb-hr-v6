from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from backend.database import Base, get_db
from backend.middleware.auth import token_for
from backend.models.employee import Employee
from backend.models.onboarding_docs import OnboardingCase, OnboardingItem
from backend.models.personnel import FileBlob, EmployeeDocument
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.routers import onboarding_docs as routes
from backend.services import onboarding_docs as flow

ROOT = "/api/v1/onboarding-docs"
UPLOAD = "/mine/items/identity/files"
FRONT = ("file", ("front.pdf", b"%PDF-1.4 front", "application/pdf"))
BACK = ("file", ("back.pdf", b"%PDF-1.4 back", "application/pdf"))


def people(db, first, last):
    for i in range(first, last + 1):
        site = "B" if i == 2 else "A"
        db.add(Employee(id=i, name=f"Demo {i}", emp_no=f"N{i}", primary_warehouse=site,
                        user_id=i if i in (1, 2) else None))
    db.flush()
    db.add_all([OnboardingCase(id=i, employee_id=i, due_date=flow.business_date()-timedelta(days=1))
                for i in range(first, last + 1)])
    db.flush()
    for i in range(first, last + 1):
        db.add_all([OnboardingItem(case_id=i, code=code, required=flow.required(code))
                    for code in ("identity", "tax", "certificates")])


@pytest.fixture()
def portal(tmp_path, monkeypatch):
    monkeypatch.delenv("FILE_S3_BUCKET", raising=False)
    monkeypatch.delenv("FILE_S3_REUSE_BACKUP_BUCKET", raising=False)
    engine = create_engine(f"sqlite:///{tmp_path}/queue.db", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    session = sessionmaker(engine, autoflush=False)
    app = FastAPI()
    app.include_router(routes.router)

    def dependencies():
        with session() as db:
            yield db
    app.dependency_overrides[get_db] = dependencies
    headers = {}
    with session.begin() as db:
        db.add_all([Warehouse(code=x, name=x, status="active") for x in ("A", "B")])
        for i, key in enumerate(["worker", "other", "hr", "local", "warehouse_manager", "sup", "client"], 1):
            user = User(id=i, username=key, display_name=key, password_hash="unused",
                        role={"other": "worker", "local": "hr"}.get(key, key),
                        bound_warehouse="A" if key in ("local", "warehouse_manager") else None)
            db.add(user)
            db.flush()
            headers[key] = {"Authorization": "Bearer " + token_for(user)}
        people(db, 1, 3)
    with TestClient(app) as client:
        def request(path="/queue", role="hr", method="POST", **kw):
            return client.request(method, ROOT + path, headers=headers[role], **kw)
        yield session, request, client, headers
    engine.dispose()


def test_filters_do_not_mix_items_or_return_sensitive_data(portal):
    session, request, *_ = portal
    with session.begin() as db:
        row = db.scalar(select(OnboardingItem).where(OnboardingItem.case_id == 1, OnboardingItem.code == "identity"))
        row.status, row.submitted_at = "submitted", flow.utcnow() - timedelta(hours=49)
        row.data, row.remark = '{"id_number":"PRIVATE"}', "PRIVATE"
        db.get(OnboardingCase, 1).status = "checking"
        db.get(OnboardingCase, 2).status = "cancelled"
        db.get(OnboardingCase, 2).closed_reason = "PRIVATE"
    r = request(json={})
    assert r.status_code == 200 and r.headers["cache-control"] == "private, no-store"
    assert "PRIVATE" not in r.text and "file_ids" not in r.text
    assert r.json()["summary"] == dict(all=2, missing=2, draft=0, returned=0, waiting=1,
                                       stale=1, late=2, assisted=1, closed=1)
    assert request(json={"code": "identity", "stage": "missing"}).json()["total"] == 1
    assert request(json={"code": "tax", "stage": "stale"}).json()["total"] == 0
    assert request(json={"code": "certificates", "stage": "late"}).json()["total"] == 0
    assert "PRIVATE" not in request(json={"stage": "closed"}).text
    assert request(json={"q": "%"}).json()["total"] == 0
    assert request(json={"q": "n1"}).json()["total"] == 1
    assert request(json={"code": "bad"}).status_code == 400
    assert request(json={"page": 0}).status_code == 422


def test_scope_and_permissions(portal):
    session, request, *_ = portal
    for role in ("worker", "sup", "client", "warehouse_manager"):
        assert request(role=role, json={}).status_code == 403
    local = request(role="local", json={}).json()
    assert local["warehouses"] == ["A"] and local["total"] == 2
    assert request(role="local", json={"warehouse": "B"}).json()["total"] == 0
    with session.begin() as db:
        db.get(Employee, 3).status = "inactive"
    assert request(role="local", json={}).json()["total"] == 1
    assert request("/for/2/items/identity/files", "warehouse_manager", files=[FRONT]).status_code == 404


def test_over_500_stable_pages(portal):
    session, request, *_ = portal
    with session.begin() as db:
        people(db, 4, 501)
    last = request(json={"page": 11}).json()
    assert last["total"] == last["summary"]["late"] == 501
    assert [r["emp_no"] for r in last["items"]] == ["N501"]
    assert request(json={"q": "Demo 501", "page": 11}).json()["page"] == 1


def test_batch_validation_and_retry(portal):
    session, request, *_ = portal
    for files, status in [([FRONT, ("file", ("x.webp", b"bad"))], 400),
                          ([FRONT, ("file", ("x.heic", b"bad"))], 400),
                          ([FRONT, ("file", ("x.pdf", b"bad"))], 400),
                          ([FRONT, BACK, FRONT, BACK], 400), ([FRONT, FRONT], 409)]:
        assert request(UPLOAD, "worker", files=files).status_code == status
    with session() as db:
        assert db.scalar(select(func.count()).select_from(FileBlob)) == 0
    assert request(UPLOAD, "worker", files=[FRONT]).status_code == 201
    assert request(UPLOAD, "worker", files=[BACK, FRONT]).status_code == 409
    assert request(UPLOAD, "other", files=[FRONT]).status_code == 201
    with session() as db:
        assert db.scalar(select(func.count()).select_from(FileBlob)) == 2


def test_hand_in_return_refile(portal):
    session, request, *_ = portal
    r = request(UPLOAD, "worker", files=[FRONT, BACK])
    assert r.status_code == 201
    item = next(i for i in r.json()["items"] if i["code"] == "identity")
    assert item["file_count"] == 2 and item["status"] == "pending"
    assert request(json={"stage": "draft"}).json()["total"] == 1
    file_id = item["files"][0]["id"]
    assert request(f"/mine/files/{file_id}", "other", "GET").status_code == 404
    values = {"values": {"id_number": "L01X00T47", "id_valid_until": "2032-05-01"}}
    def submit():
        return request("/mine/items/identity", "worker", "PUT", json=values)
    assert submit().status_code == 200
    assert request("/cases/1/items/identity/return", json={"note": "Replace front"}).status_code == 200
    assert request(json={"stage": "returned"}).json()["total"] == 1
    assert request(f"{UPLOAD}/{file_id}", "worker", "DELETE").status_code == 200
    assert request("/for/1/items/identity/files", "warehouse_manager", files=[FRONT]).status_code == 201
    assert submit().status_code == 200
    assert request("/cases/1/items/identity/accept", json={}).status_code == 200
    assert request("/cases/1/items/identity/files", files=[BACK]).status_code == 409
    with session() as db:
        assert db.scalar(select(func.count()).select_from(EmployeeDocument)) == 2
        assert db.get(Employee, 1).id_number == "L01X00T47"



def test_hr_can_correct_draft_and_trace_without_filenames(portal):
    _, request, *_ = portal
    path = "/cases/1/items/identity/files"
    response = request(path, files=[FRONT, BACK])
    assert response.status_code == 201
    data = response.json()
    file_id = next(i for i in data["items"] if i["code"] == "identity")["files"][0]["id"]
    updated = request(f"{path}/{file_id}", method="DELETE").json()
    assert [e["kind"] for e in updated["events"][:2]] == ["file_removed", "files_added"]
    assert all("front" not in str(e) and "back" not in str(e) for e in updated["events"])
    assert request(f"/cases/1/files/{file_id}", method="GET").status_code == 404
    assert request(json={"stage": "draft"}).json()["total"] == 1
