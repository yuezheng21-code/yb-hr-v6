"""Settlement diagnostics run through the production router and bearer authentication."""
from datetime import date

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from backend.database import Base, get_db
from backend.middleware.auth import token_for
from backend.models.employee import Employee
from backend.models.pay_gate import PayItem
from backend.models.settlement import EmployeeSettlement, ProjectSettlement
from backend.models.supplier import Supplier
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.models.verification import VerificationCase
from backend.routers import settlements

ROOT = "/api/v1/settlements/"
MONTH = "2024-02"
DAY = date(2024, 2, 29)


@pytest.fixture()
def portal(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/close.db", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    session = sessionmaker(engine)
    app = FastAPI()
    app.include_router(settlements.router)

    def dependencies():
        with session() as db:
            yield db
    app.dependency_overrides[get_db] = dependencies
    headers = {}
    with session.begin() as db:
        db.add(Employee(id=1, name="Private name", emp_no="X"))
        db.add(Supplier(id=1, name="Agency", code="SUP"))
        for key in ["hr", "fin", "admin", "worker", "client", "sup", "mgr", "local"]:
            user = User(username=key, display_name=key, password_hash="unused",
                        role="fin" if key == "local" else key, bound_warehouse="A" if key == "local" else None)
            db.add(user)
            db.flush()
            headers[key] = {"Authorization": "Bearer " + token_for(user)}
    with TestClient(app) as client:
        def check(source="employee", role="hr", period=MONTH, **kwargs):
            return client.get(ROOT + "preflight", headers=headers[role],
                              params=dict(period=period, source=source, **kwargs))
        yield session, check, client, headers
    engine.dispose()


def sheet(i, **opts):
    data = dict(id=i, ts_no=f"TS{i}", employee_id=1, emp_no="X", emp_name="Private name",
                work_date=DAY, warehouse_code="A", approval_status="booked", hours=8,
                amount_total=123.45)
    return Timesheet(**{**data, **opts})


def case(i, revision=1, **opts):
    data = dict(case_no=f"V{i}-{revision}", employee_id=1, work_date=DAY, reference_type="timesheet",
                reference_id=i, revision_no=revision, kind="time", status="closed",
                worker_status="confirmed", employer_status="confirmed", client_status="confirmed")
    return VerificationCase(**{**data, **opts})


def test_payroll_disputes_do_not_gate_or_disclose(portal):
    session, check, _, _ = portal
    with session.begin() as db:
        db.add_all([sheet(1), sheet(2), sheet(3, settlement_type="piece"), sheet(4, settlement_type="piece")])
        db.flush()
        db.add_all([case(1, client_status="disputed", status="disputed"),
                    case(2, worker_status="disputed", employer_status="pending", worker_comment="confidential"),
                    PayItem(timesheet_id=4, part="floor", employee_id=1, period=MONTH, created_by="test")])
    r = check()
    assert r.headers["cache-control"] == "private, no-store"
    d = r.json()
    assert d["counts"] == {"ready": 2, "quantity": 1, "floor": 1}
    assert d["affected"] == 3 and d["worker_disputes"] == 1
    assert all(v not in r.text for v in ("Private name", "123.45", "confidential"))
    assert [x["number"] for x in d["details"]] == ["TS2", "TS3", "TS4"]
    with session() as db:
        assert db.scalar(select(EmployeeSettlement)) is None


def test_supplier_rules_latest_and_delivery_gate(portal):
    session, check, client, headers = portal
    with session.begin() as db:
        db.add_all([sheet(i, source_type="supplier", supplier_id=1 if i != 5 else None,
                          settlement_type="piece" if i == 4 else "hourly") for i in range(1, 6)])
        db.add_all([case(1), case(2), case(2, 2, status="pending", client_status="pending"),
                    case(3, client_status="not_applicable"), case(4), case(5)])
    d = check(source="supplier").json()
    assert d["counts"] == {"ready": 1, "verification": 2, "acceptance": 1, "supplier_missing": 1}
    assert check().json()["total"] == 0
    assert client.post(ROOT + "supplier/generate", json={"period": MONTH}, headers=headers["hr"]).is_success
    result = client.get(ROOT + "supplier", headers=headers["hr"]).json()
    assert len(result) == 1 and result[0]["timesheet_count"] == d["counts"]["ready"]


def test_all_batches_and_filters(portal):
    session, check, _, _ = portal
    with session.begin() as db:
        db.add_all([sheet(i, approval_status="wh_pending") for i in range(1, 406)])
        db.add_all([sheet(406, warehouse_code="B", approval_status="fin_pending"),
                    sheet(407, work_date=date(2024, 3, 1)), sheet(408, work_date=date(2024, 1, 31))])
    data = check(offset=400, limit=10).json()
    assert data["total"] == data["affected"] == 406
    assert data["counts"] == {"wh_pending": 405, "fin_pending": 1}
    assert [r["number"] for r in data["details"]] == [f"TS{i}" for i in range(401, 407)]
    assert check(site="B").json()["total"] == 1
    assert check(site="C").json()["total"] == 0


def test_access_and_invalid_periods(portal):
    _, check, client, headers = portal
    for role in ["worker", "sup", "mgr", "local", "client"]:
        assert check(role=role).status_code == 403
    for role in ["fin", "admin", "hr"]:
        assert check(role=role).is_success
    for period in ("2024-02-extra", "2024/02", "0000-01", "9999-12", "2024-2", "202402"):
        assert check(period=period).status_code == 400
        assert client.post(ROOT + "employee/generate", headers=headers["fin"],
                           json={"period": period, "overwrite": True}).status_code == 400
    assert check(source="project").status_code == 422
    assert check(limit=5000).status_code == 422


def test_project_non_draft_is_unchanged(portal):
    session, _, client, headers = portal
    with session.begin() as db:
        for i, status in enumerate(["confirmed", "draft"], 1):
            db.add(EmployeeSettlement(settle_no=f"E{i}", emp_no="X", emp_name="Example", employee_id=1,
                                      period=MONTH, warehouse_code=str(i), total_cost=100))
            db.add(ProjectSettlement(settle_no=f"P{i}", period=MONTH, warehouse_code=str(i),
                                     gross_profit=42, status=status))
    result = client.post(ROOT + "project/generate", headers=headers["fin"], json={"period": MONTH})
    assert result.is_success and result.json()["notes"]
    with session() as db:
        assert list(db.scalars(select(ProjectSettlement.gross_profit).order_by(ProjectSettlement.settle_no))) == [42, -100]


def test_over_200_stable_employee_list(portal):
    session, _, client, headers = portal
    with session.begin() as db:
        db.add_all(EmployeeSettlement(settle_no=f"ES{i}", employee_id=1, emp_name="Same", period=MONTH,
                                      warehouse_code="A", emp_no="X", id=i) for i in range(1, 206))
    def page(offset):
        return client.get(ROOT + "employee", headers=headers["hr"],
                          params={"period": MONTH, "skip": offset, "limit": 200}).json()
    assert [r["id"] for r in page(0) + page(200)] == list(range(1, 206))


def test_prior_month_check_excludes_paid_and_open_month(portal):
    from backend.models.finance import Payslip
    session, _, client, headers = portal
    with session.begin() as db:
        earlier = date(2023, 12, 31)
        db.add_all([sheet(1, work_date=earlier), sheet(2, work_date=earlier, settlement_type="piece"),
                    sheet(3, work_date=earlier, paid_period="2023-12"), sheet(4, work_date=earlier),
                    sheet(5, work_date=earlier, settlement_type="piece"),
                    sheet(6, work_date=date(2024, 1, 1)), sheet(7),
                    sheet(8, work_date=earlier, source_type="supplier", supplier_id=1)])
        db.flush()
        db.add(Payslip(slip_no="PS-1", period="2024-01", employee_id=1, emp_no="X", emp_name="Private",
                       status="issued", timesheet_ids="[4]", pay_parts='{"floor":[{"id":5}]}'))

    def prior(role, period=MONTH, **kw):
        return client.get(ROOT + "preflight/prior", params={"period": period, **kw}, headers=headers[role])
    for role in ["hr", "local", "worker", "sup", "client"]:
        assert prior(role).status_code == 403
    assert prior("fin", "2099-01").status_code == 400
    d = prior("fin").json()
    assert d["before"] == "2024-01-01"
    assert (d["prior"], d["quantity"], d["total"]) == (1, 1, 2)
    assert [r["number"] for r in d["details"]] == ["TS1", "TS2"]
    assert prior("admin", offset=1, limit=1).json()["details"] == d["details"][1:]
    with session() as db:
        assert db.get(Timesheet, 1).paid_period is None
        assert db.get(Timesheet, 2).paid_period is None
