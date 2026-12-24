from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from backend.database import Base, get_db
from backend.middleware.auth import token_for
from backend.models.employee import Employee
from backend.models.hr_management import EmployeeCompensation, HRDataAccessLog
from backend.models.personnel import EmployeeContract, EmployeeDocument, FileBlob, PersonnelApproval
from backend.models.personnel_correction import PersonnelCorrection, PersonnelSnapshot
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.models.finance import Payslip
from backend.routers import personnel, personnel_corrections
from backend.services.access import business_date

ROOT = "/api/v1/personnel-corrections"
HR = "/api/v1/personnel"
TODAY = business_date()
DAY = TODAY + timedelta(days=40)


@pytest.fixture()
def portal(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/correction.db", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    session = sessionmaker(engine, autoflush=False)
    headers = {}
    app = FastAPI()
    app.include_router(personnel.router)
    app.include_router(personnel_corrections.router)

    def dependencies():
        with session() as db:
            yield db
    app.dependency_overrides[get_db] = dependencies
    with session.begin() as db:
        db.add_all([Warehouse(code=x, name=x, status="active") for x in ["A", "B"]])
        for i, key in enumerate(["hr", "review", "fin", "mgr", "other", "worker", "admin"], 1):
            user = User(id=i, username=key, display_name=key, password_hash="unused",
                        role="hr" if key in ("review", "other") else key,
                        bound_warehouse={"other": "B", "mgr": "A"}.get(key))
            db.add(user)
            db.flush()
            headers[key] = {"Authorization": "Bearer " + token_for(user)}
        db.add(Employee(id=1, name="Test", emp_no="N-1", primary_warehouse="A", hourly_rate=30,
                        status="active", join_date=TODAY-timedelta(days=20)))
        db.add(FileBlob(id=99, filename="first.pdf", data=b"%PDF-first", size=10,
                        sha256="a"*64, content_type="application/pdf"))
        db.flush()
        db.add(EmployeeContract(id=99, employee_id=1, contract_no="AV99", contract_type="unbefristet",
                                start_date=TODAY-timedelta(days=20), hourly_rate=30))
        db.add(EmployeeDocument(id=99, employee_id=1, file_id=99, category="id_doc", title="ID"))
    with TestClient(app) as client:
        def call(path="", who="hr", method="POST", **kw):
            return client.request(method, path if path.startswith("/api") else ROOT + path,
                                  headers=headers[who], **kw)
        yield session, call, client, headers
    engine.dispose()


def terminate(call):
    r = call(HR+"/employees/1/terminate", json={"last_day": str(DAY), "termination_type": "eigenkuendigung"})
    assert r.status_code == 201, r.text
    i = r.json()["approval_id"]
    r = call(HR+f"/approvals/{i}/decision", "review", json={"status": "approved"})
    assert r.status_code == 200, r.text
    return i


def submit(call, kind="archive", target=99, basis="replacement", who="hr"):
    files = {"file": ("new.pdf", b"%PDF-1.4 replacement", "application/pdf")} if basis == "replacement" else None
    return call(who=who, data=dict(employee_id=1, kind=kind, target=target, basis=basis, reason="private reason",
                                   effective_date=str(TODAY), evidence="private evidence"), files=files)


def act(call, action, revision=1, who="review", ticket=1):
    return call(f"/{ticket}/decision", who, json=dict(action=action, revision=revision, verified=True, note="Checked ref 888"))


def sign(call):
    assert act(call, "apply").status_code == 409
    assert act(call, "finance", 1, "fin").status_code == 200
    assert act(call, "operations", 1, "mgr").status_code == 409
    assert act(call, "operations", 2, "mgr").status_code == 200


@pytest.mark.parametrize("fixed", [True, False])
def test_restore_end_without_losing_original_term(portal, fixed):
    session, call, *_ = portal
    end = DAY + timedelta(days=60) if fixed else None
    if fixed:
        with session.begin() as db:
            c = db.get(EmployeeContract, 99)
            c.contract_type, c.end_date = "befristet", end
    i = terminate(call)
    assert submit(call, "termination", i, "continuation").status_code == 201
    assert submit(call, "termination", i, "continuation").status_code == 409
    assert "private" not in call("", "fin", "GET").text
    assert act(call, "apply", who="hr").status_code == 403
    sign(call)
    assert act(call, "apply", 3).status_code == 200
    assert act(call, "apply", 3).status_code == 409
    with session() as db:
        assert db.get(Employee, 1).leave_date is None
        assert db.get(EmployeeContract, 99).end_date == end
        assert db.get(PersonnelApproval, i).status == "executed"


def test_recheck_changes_at_decision(portal):
    session, call, *_ = portal
    i = terminate(call)
    assert submit(call, "termination", i, "entry_error").status_code == 201
    sign(call)
    with session.begin() as db:
        db.get(EmployeeContract, 99).hourly_rate = 38
    assert act(call, "apply", 3).status_code == 409
    with session() as db:
        assert db.get(Employee, 1).leave_date == DAY
        assert db.get(PersonnelCorrection, 1).revision == 3


def test_manual_does_not_restore_or_reactivate(portal):
    session, call, *_ = portal
    i = terminate(call)
    with session.begin() as db:
        db.delete(db.scalar(select(PersonnelSnapshot)))
        db.get(Employee, 1).status = "inactive"
    assert submit(call, "termination", i, "continuation").status_code == 409
    assert submit(call, "termination", i, "manual").status_code == 201
    sign(call)
    assert act(call, "apply", 3).status_code == 409
    assert act(call, "confirm_manual", 3).status_code == 200
    with session() as db:
        assert db.get(Employee, 1).status == "inactive" and db.get(Employee, 1).leave_date == DAY


def test_payroll_lock_after_request(portal):
    session, call, *_ = portal
    i = terminate(call)
    assert submit(call, "termination", i, "continuation").status_code == 201
    sign(call)
    with session.begin() as db:
        db.add(Payslip(employee_id=1, period=DAY.strftime("%Y-%m"), slip_no="PS", status="issued",
                       emp_no="N-1", emp_name="Test"))
    assert act(call, "apply", 3).status_code == 409
    with session() as db:
        assert db.get(Employee, 1).leave_date == DAY


def test_contract_activation(portal):
    session, call, *_ = portal
    with session.begin() as db:
        db.add(EmployeeCompensation(id=99, employee_id=1, effective_from=TODAY, base_hourly_rate=30))
    r = call(HR+"/employees/1/contracts", json=dict(start_date=str(DAY), contract_type="unbefristet", hourly_rate=30))
    assert r.status_code == 201, r.text
    i = r.json()["id"]
    assert submit(call, "contract", i, "misactivated").status_code == 201
    sign(call)
    assert act(call, "apply", 3).status_code == 200
    with session() as db:
        assert db.get(EmployeeCompensation, 99).status == "active"
        assert db.get(EmployeeCompensation, 99).effective_until is None
        new = db.scalar(select(EmployeeCompensation).where(EmployeeCompensation.id != 99))
        assert new.status == "cancelled" and new.effective_until < new.effective_from
        assert db.get(EmployeeContract, i).status == "cancelled"
        assert not db.get(EmployeeContract, i).pay_switch_pending
        assert db.get(EmployeeContract, 99).status == "active" and not db.get(EmployeeContract, 99).end_date
    assert submit(call, "contract", 99, "misactivated").status_code == 409


def test_version_and_scope(portal):
    session, call, *_ = portal
    assert submit(call, who="worker").status_code == 403
    assert submit(call, who="other").status_code == 404
    assert submit(call).status_code == 201
    assert not call("", "fin", "GET").json()["items"]
    assert call("/1/attachment", "other", "GET").status_code == 404
    assert call("/1/attachment", "fin", "GET").status_code == 403
    assert call("/1/attachment", "review", "GET").content == b"%PDF-1.4 replacement"
    assert act(call, "apply", who="hr").status_code == 403
    assert act(call, "apply").status_code == 200
    with session() as db:
        c = db.get(PersonnelCorrection, 1)
        assert db.scalar(select(HRDataAccessLog)).purpose == "correction_download:1"
        assert db.get(EmployeeDocument, 99).is_deleted
        assert db.get(FileBlob, 99).data == b"%PDF-first"
        assert db.get(EmployeeDocument, c.new_document_id).file_id == c.replacement_id
    assert call("/1/attachment", "hr", "GET").status_code == 404


def test_rejection_and_withdrawal(portal):
    session, call, *_ = portal
    assert submit(call).status_code == 201
    assert act(call, "withdraw").status_code == 403
    assert act(call, "withdraw", who="hr").status_code == 200
    assert submit(call).status_code == 201
    assert act(call, "reject", ticket=2).status_code == 200
    with session() as db:
        assert not db.get(EmployeeDocument, 99).is_deleted
        assert list(db.scalars(select(FileBlob.id))) == [99]


@pytest.mark.parametrize("change", ["signed", "rate", "linked", "started"])
def test_changed_contract_is_not_reversed(portal, change, monkeypatch):
    from backend.models.personnel import EmployeeEvent
    session, call, *_ = portal
    result = call(HR+"/employees/1/contracts", json=dict(start_date=str(DAY), contract_type="unbefristet", hourly_rate=30))
    assert result.status_code == 201
    i = result.json()["id"]
    assert submit(call, "contract", i, "misactivated").status_code == 201
    sign(call)
    with session.begin() as db:
        if change == "signed":
            db.get(EmployeeContract, i).signed_date = TODAY
        elif change == "linked":
            event = db.scalar(select(EmployeeEvent).where(EmployeeEvent.contract_id == i))
            db.get(EmployeeDocument, 99).event_id = event.id
        elif change == "started":
            monkeypatch.setattr(personnel_corrections.flow, "business_date", lambda: DAY)
        else:
            db.scalar(select(EmployeeCompensation)).base_hourly_rate = 33
    assert act(call, "apply", 3).status_code == 409
    with session() as db:
        assert db.get(EmployeeContract, i).status == "active"
        assert db.get(PersonnelCorrection, 1).revision == 3


def test_subject_cannot_review_own_file(portal):
    session, call, *_ = portal
    with session.begin() as db:
        db.get(Employee, 1).user_id = 2
    assert submit(call).status_code == 201
    assert act(call, "apply").status_code == 403
    assert act(call, "apply", who="admin").status_code == 200


def test_linked_document_and_bad_upload(portal):
    session, call, *_ = portal
    result = call(data=dict(employee_id=1, kind="archive", target=99, basis="replacement", reason="fix scan",
                            effective_date=str(TODAY), evidence="doc #3"),
                  files={"file": ("new.pdf", b"INVALID", "application/pdf")})
    assert result.status_code == 422
    with session.begin() as db:
        db.get(EmployeeDocument, 99).category = "contract"
    assert submit(call).status_code == 409
    assert submit(call, basis="manual").status_code == 201
    assert act(call, "confirm_manual").status_code == 200
    with session() as db:
        assert not db.get(EmployeeDocument, 99).is_deleted
