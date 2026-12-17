"""Integration with real bearer authentication, row scopes, SQL models and review events."""
from datetime import date

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from backend.database import Base, get_db
from backend.middleware.auth import token_for
from backend.models.employee import Employee
from backend.models.management_review import ManagementReviewEvent as Event
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.models.verification import VerificationCase
from backend.models.warehouse import Warehouse
from backend.routers import management_reviews as reviews
from backend.services import access
from backend.services.management_review_rules import DIMENSIONS

URL = "/api/v1/management/reviews/"
PERIOD = "2024-02"
RATING = dict(ratings=dict.fromkeys(DIMENSIONS, 80),
              observations={k: "Signed review " + k for k in DIMENSIONS})


@pytest.fixture
def portal(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path}/review.db", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    session = sessionmaker(engine)
    monkeypatch.setattr(access, "_PERMISSION_MATRIX_LOADED", True)
    monkeypatch.setattr(reviews, "business_date", lambda: date(2024, 3, 10))
    app = FastAPI()
    app.include_router(reviews.router)

    def dependencies():
        with session() as db:
            yield db
    app.dependency_overrides[get_db] = dependencies
    headers = {}
    with session() as db:
        db.add_all(Warehouse(code=k, name=k) for k in ["A", "B"])
        for i, role in [(1, "hr"), (2, "mgr"), (3, "hr"), (10, "client"), (11, "sup"),
                        (12, "mgr"), (13, "admin"), (14, "worker")]:
            db.add(User(id=i, role=role, display_name=role, username=f"user{i}",
                        password_hash="unused", bound_warehouse="A" if i in (2, 12) else None))
        db.flush()
        for i in range(4, 10):
            db.add(User(id=i, role="worker", display_name=f"Lead {i}", username=f"user{i}",
                        password_hash="unused", manager_user_id=2))
            db.flush()
            db.add(Employee(id=i, name=f"Lead {i}", emp_no=f"E{i}", grade=f"P{i}",
                            primary_warehouse="A", user_id=i))
        db.commit()
        for user in db.scalars(select(User)):
            headers[user.id] = {"Authorization": "Bearer " + token_for(user)}
    with TestClient(app) as client:
        def board(actor, period=PERIOD):
            return client.get(URL + period, headers=headers[actor])
        def post(actor, action, version, i=4, track="monthly", period=PERIOD, **extra):
            return client.post(f"{URL}{period}/{i}/{track}", headers=headers[actor], json={
                "version": version, "action": action, "grade": f"P{i}", "note": "Recorded facts", **extra})
        yield board, post, session
    engine.dispose()


def test_roster_and_isolation(portal):
    board, post, session = portal
    assert {r["grade"] for r in board(1).json()["rows"]} == {f"P{i}" for i in range(4, 10)}
    assert len(board(2).json()["rows"]) == 6
    assert len(board(4).json()["rows"]) == 1
    assert board(4).headers["cache-control"].endswith("no-store")
    for actor in (12, 14):
        assert not board(actor).json()["rows"]
        assert post(actor, "plan", 0).status_code == 404
    for actor in (10, 11):
        assert board(actor).status_code == 403
    assert post(4, "plan", 0).status_code == 403
    assert post(5, "reflect", 0).status_code == 404
    with session.begin() as db:
        db.get(Employee, 4).primary_warehouse = "B"
    assert len(board(2).json()["rows"]) == 5
    assert post(2, "plan", 0).status_code == 404


def test_six_independent_cases(portal):
    board, post, session = portal
    for i in range(4, 10):
        assert post(i, "answer", 0, i, "assessment", answers=["aa", "bb", "cc"]).is_success
        assert post(2, "evaluate", 1, i, "assessment", **RATING).status_code == 422
        assert post(2, "evaluate", 1, i, "assessment").is_success
        assert post(1, "approve", 2, i, "assessment").is_success
        assert post(i, "acknowledge", 3, i, "assessment").is_success
        row = board(i).json()["rows"][0]
        assert row["assessment"]["state"] == "locked"
        assert row["monthly"]["version"] == 0


def test_monthly_dispute_and_revision(portal):
    board, post, session = portal
    assert post(2, "plan", 0).is_success
    assert post(2, "plan", 0).status_code == 409
    assert post(4, "reflect", 1).is_success
    assert post(2, "evaluate", 2).status_code == 422
    assert post(2, "evaluate", 2, **RATING, game_score=100).status_code == 422
    assert post(2, "evaluate", 2, **RATING).is_success
    assert "evaluation" not in board(4).json()["rows"][0]["monthly"]["data"]
    assert post(4, "approve", 3).status_code == 403
    assert post(1, "approve", 3).is_success
    assert post(4, "dispute", 4).is_success
    assert post(1, "return", 5).is_success
    assert post(2, "evaluate", 6, **RATING).is_success
    assert post(1, "approve", 7).is_success
    assert post(4, "acknowledge", 8).is_success
    assert post(1, "return", 9).status_code == 403
    with session() as db:
        assert len(db.scalars(select(Event)).all()) == 9
        assert db.get(Employee, 4).grade == "P4"
        assert db.get(Employee, 4).monthly_salary is None


def test_no_self_approval_and_absent_evidence(portal):
    board, post, session = portal
    with session.begin() as db:
        db.get(User, 4).manager_user_id = 1
    assert post(1, "plan", 0).is_success
    assert post(4, "reflect", 1).is_success
    assert post(1, "defer", 2).is_success
    assert post(1, "approve", 3).status_code == 403
    assert post(3, "approve", 3).is_success
    assert "total" not in board(4).json()["rows"][0]["monthly"]["data"]["evaluation"]


def test_scope_change_and_dates(portal):
    board, post, session = portal
    for period in ("2024-04", "2024-13", "2024-1", "2024-W01", "0000-00"):
        assert board(1, period).status_code == 422
    assert post(2, "plan", 0, period="2024-03").is_success
    assert post(4, "reflect", 1, period="2024-03").status_code == 403
    assert post(2, "plan", 0).is_success
    with session.begin() as db:
        db.get(Employee, 4).user_id = 14
    assert post(4, "reflect", 1).status_code == 404
    assert board(14).json()["rows"][0]["monthly"]["data"] == {}
    assert post(14, "reflect", 1).status_code == 403


def test_verified_time_only(portal):
    board, post, session = portal
    with session.begin() as db:
        for i in range(1, 8):
            day = date(2024, 3 if i == 2 else 2, 1 if i == 2 else 29)
            db.add(Timesheet(id=i, ts_no=str(i), employee_id=4, emp_no="E4", emp_name="Lead",
                             work_date=day, warehouse_code="B" if i == 3 else "A", hours=7.5,
                             settlement_type="piece" if i == 4 else "hourly",
                             approval_status="draft" if i == 5 else "booked"))
            db.add(VerificationCase(case_no=str(i), employee_id=4, work_date=day, kind="time",
                                    reference_type="timesheet", reference_id=i, status="closed",
                                    worker_status="confirmed", employer_status="confirmed",
                                    client_status="pending" if i == 6 else "not_applicable"))
        db.add(VerificationCase(case_no="new", employee_id=4, work_date=day, kind="time",
                                reference_type="timesheet", reference_id=7, revision_no=2))
    assert post(2, "plan", 0).is_success
    assert post(4, "reflect", 1).is_success
    assert post(2, "evaluate", 2, **RATING).is_success
    data = board(1).json()["rows"][0]["monthly"]["data"]["evaluation"]
    assert data["time"] == {"entries": 1, "hours": 7.5}
    assert data["total"] == "80.0"


def test_changed_time_needs_fresh_review(portal):
    board, post, session = portal
    assert post(2, "plan", 0).is_success
    assert post(4, "reflect", 1).is_success
    assert post(2, "evaluate", 2, **RATING).is_success
    with session.begin() as db:
        day = date(2024, 2, 19)
        db.add(Timesheet(id=20, ts_no="20", employee_id=4, emp_no="E4", emp_name="Lead",
                         work_date=day, warehouse_code="A", hours=6, approval_status="booked"))
        db.add(VerificationCase(case_no="20", employee_id=4, work_date=day, kind="time",
                                reference_type="timesheet", reference_id=20, status="closed",
                                worker_status="confirmed", employer_status="confirmed",
                                client_status="confirmed"))
    assert post(1, "approve", 3).status_code == 409
    assert post(1, "return", 3).is_success
    assert post(2, "evaluate", 4, **RATING).is_success
    assert post(1, "approve", 5).is_success
    item = board(4).json()["rows"][0]["monthly"]
    assert item["data"]["evaluation"]["time"]["hours"] == 6
    assert [r["version"] for r in item["history"]] == list(range(1, 7))


def test_concurrent_first_submission(portal):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    _, post, session = portal
    gate = Barrier(5, timeout=10)

    def write(_):
        gate.wait()
        return post(2, "plan", 0).status_code

    with ThreadPoolExecutor(max_workers=5) as pool:
        assert sorted(pool.map(write, range(5))) == [200, 409, 409, 409, 409]
    with session() as db:
        assert len(db.scalars(select(Event)).all()) == 1


def test_supplier_source_without_link_is_excluded(portal):
    board, post, session = portal
    with session.begin() as db:
        db.get(Employee, 4).source_type = "supplier"
    assert not board(4).json()["rows"]
    assert post(1, "plan", 0).status_code == 404
