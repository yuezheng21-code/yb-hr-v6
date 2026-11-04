"""Clean start (WMS_PURGE_TEST_DATA): the instance's tenant and its admins stay, every other user, other tenants and all
test data go, and the demo seed does not come back. Runs on its own SQLite database (the shared suite database is not
touched); the PostgreSQL path (backup schema) was rehearsed on PostgreSQL 16."""
import os
import tempfile

os.environ.setdefault("WMS_JWT_SECRET", "test-signing-secret-with-at-least-thirty-two-bytes")
os.environ.setdefault("WMS_ENCRYPTION_KEY", "xwzV7jz3fZ0y4S-PwWz4a5mC_BPM2Ry2fQbqE3mR9o0=")
os.environ["WMS_DISABLE_MONITOR"] = "1"

import pytest  # noqa: E402
from sqlalchemy import create_engine, func, select  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

import main  # noqa: E402
from ext import clean_start as C  # noqa: E402


@pytest.fixture()
def wh(monkeypatch):
    path = tempfile.NamedTemporaryFile(suffix=".db", delete=False).name
    engine = create_engine(f"sqlite:///{path}")
    main.Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    with Session() as db:
        keep = main.Tenant(slug="segen", name="Segen")
        other = main.Tenant(slug="qa-wh", name="QA")
        db.add_all([keep, other])
        db.flush()
        db.add_all([main.User(tenant_id=keep.id, username="admin", display_name="a", password_hash="x", role="admin"),
                    main.User(tenant_id=keep.id, username="picker1", display_name="p", password_hash="x", role="operator"),
                    main.User(tenant_id=other.id, username="qa_admin", display_name="q", password_hash="x", role="admin"),
                    main.SKU(tenant_id=keep.id, sku="DEMO-SKU", title="demo")])
        db.commit()
    monkeypatch.setattr(main, "WMS_INSTANCE_SLUG", "segen")
    yield engine, Session
    engine.dispose()
    os.unlink(path)


def _count(Session, model):
    with Session() as db:
        return db.scalar(select(func.count()).select_from(model))


def test_report_changes_nothing(wh):
    engine, Session = wh
    with engine.connect() as conn:
        report = C.plan(conn, "segen")
    assert report["kept_users"] == ["admin"]
    assert report["removed_tenants"] == ["qa-wh"]
    assert sorted(report["removed_user_sample"]) == ["qa-wh/qa_admin", "segen/picker1"]
    assert _count(Session, main.User) == 3


def test_purge_keeps_the_tenant_and_its_admin_and_the_demo_seed_stays_off(wh, monkeypatch):
    engine, Session = wh
    monkeypatch.setenv(C.ENV, "confirm-2026-11-04")
    assert C.run_on_boot(engine)["rows_to_delete"] == 4
    with Session() as db:
        assert db.scalars(select(main.Tenant.slug)).all() == ["segen"]
        assert db.scalars(select(main.User.username)).all() == ["admin"]
    assert _count(Session, main.SKU) == 0
    assert C.run_on_boot(engine) is None   # once per value
    with engine.connect() as conn:
        assert C.marker(conn, "segen")["value"] == "confirm-2026-11-04"


def test_without_an_admin_nothing_is_removed(wh):
    engine, Session = wh
    with Session() as db:
        db.query(main.User).filter(main.User.username == "admin").update({"role": "supervisor"})
        db.commit()
    with pytest.raises(RuntimeError), engine.begin() as conn:
        C.purge(conn, "segen", "confirm-x")
    assert _count(Session, main.User) == 3
