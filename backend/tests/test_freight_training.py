from datetime import date

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from fastapi import HTTPException

from backend.database import Base
from backend.routers import freight_training as ft, work_jobs
from backend.routers.operations import _hash_key
from backend.models.operation import IngestSource
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.models.work_job import WorkJob
from backend.models.employee import Employee


@pytest.fixture()
def env(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        user = User(username="lead", password_hash="x", display_name="Team", role="admin")
        src = IngestSource(
            name="Customer WMS",
            key_prefix="T",
            key_hash=_hash_key("test-local"),
            default_warehouse="A",
            scopes="ops:write",
        )
        db.add_all([user, src, Warehouse(code="A", name="A"), Warehouse(code="B", name="B")])
        db.commit()
        p = dict(
            format="freight-v1",
            program="amazon_fba",
            name="FBA 补货",
            site="DE",
            fc="DUS2",
            channel="C1",
            carrier="dhl",
            mode="inbound",
            source="REF:delivery",
            effective="2026-01-01",
            review="2035-01-01",
            enabled=True,
            version=1,
            tip="逐箱检查",
            instruction="核对箱唛和站点",
            change="变更箱标",
            checks={"booking": "预约", "fc": "目的仓"},
            limits={"max_weight_g": 5000, "max_length_mm": 600, "hazmat": False},
        )
        b = ft.Review(
            packet=p,
            source_id=src.id,
            previous=0,
            note="演示装车复核",
            exercise="平台给出的箱标不符怎么办",
            answer="联系现场主管核对",
            quarter=ft.period(ft.business_date()),
        )
        yield db, user, b
    engine.dispose()


def test_quarter_revision_ack_and_isolation(env, monkeypatch):
    db, u, b = env
    monkeypatch.setattr(ft, "business_date", lambda: date(2026, 12, 31))
    b.quarter = "2026-Q4"
    sop = ft.publish(b, u, db)["sop_id"]
    assert ft.dashboard(u, db)["rows"][0]["state"] == "本季已更新"
    s = db.get(ft.SopDocument, sop)
    rev = ft.sr.current_revision(db, sop)
    assert not s.required and not ft.sr.binding_count(db, sop)
    assert "班前情景练习" in rev.content and "5000" in rev.content
    ft.sr.record_ack(db, s, rev, display_name="Team", user_id=u.id, method="self")
    db.commit()
    assert ft.sr.has_acknowledged(db, sop, user_id=u.id)
    monkeypatch.setattr(ft, "business_date", lambda: date(2027, 1, 1))
    assert ft.dashboard(u, db)["rows"][0]["state"] == "待季更"
    with pytest.raises(HTTPException):
        ft.publish(b, u, db)
    b.previous, b.quarter = 1, "2027-Q1"
    assert ft.publish(b, u, db)["revision"] == 2
    assert not ft.sr.has_acknowledged(db, sop, user_id=u.id)
    assert len(ft.sr.revisions(db, sop)) == 2
    with pytest.raises(HTTPException):
        ft.publish(b, u, db)
    worker = User(username="other", password_hash="x", display_name="worker", role="worker")
    db.add(worker)
    db.flush()
    emp = Employee(
        emp_no="NO1", user_id=worker.id, primary_warehouse="B", name="Employee", status="active", source_type="own"
    )
    db.add(emp)
    db.commit()
    assert not ft.visible(db, worker, rev)
    emp.primary_warehouse = "A"
    db.commit()
    assert ft.visible(db, worker, rev)
    with pytest.raises(HTTPException):
        ft.publish(b, worker, db)


def test_job_risks_never_gate_client_push(env):
    db, u, b = env
    ft.publish(b, u, db)
    f = dict(
        program="amazon_fba",
        site="DE",
        fc="DUS2",
        channel="C1",
        carrier="dhl",
        weight_g=6000,
        dimensions_mm=[700, 200, 100],
        hazmat=True,
    )
    job = dict(external_ref="adv-1", title="B2B 作业", self_pick=True)

    def send(**kw):
        return work_jobs.ingest_jobs({"jobs": [dict(job, **kw)]}, "test-local", db)

    r = send(freight=f)
    assert r["created"] == 1 and "实重超限" in str(r) and "预约待核对" in str(r) and "围长超限" in str(r)
    j = db.scalar(select(WorkJob))
    assert j.self_pick and j.status == "open" and not j.held_self_pick
    send(done_qty=1)
    assert "实重超限" in j.ingest_note
    assert "异常" in str(send(freight={"address": "PRIVATE"}))
    assert "PRIVATE" not in j.ingest_note
    assert "未匹配" in str(send(freight=dict(f, fc="BAD")))
    r = send(freight=dict(f, weight_g=401, hazmat=False, checked=["booking"], dimensions_mm=[200, 100, 100]))
    assert "notes" not in r and not j.ingest_note
    assert send(status="done", freight=f)["closed"] == 1
    assert j.status == "done"
    with pytest.raises(HTTPException):
        work_jobs.ingest_jobs({"jobs": [job]}, "wrong", db)


def test_training_rejects_stale_and_conflicting_updates(env):
    db, u, b = env
    b.packet.review = date(2025, 1, 1)
    with pytest.raises(HTTPException):
        ft.publish(b, u, db)
    b.packet.review = date(2035, 1, 1)
    ft.publish(b, u, db)
    b.previous = 1
    b.packet.instruction = "不应静默覆盖同一个版本"
    with pytest.raises(HTTPException):
        ft.publish(b, u, db)
    b.packet.version = 2
    assert ft.publish(b, u, db)["revision"] == 2
    assert len(ft.dashboard(u, db)["rows"]) == 1
