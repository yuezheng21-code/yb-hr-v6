"""The built-in full demo + self-test must pass every step on a fresh warehouse (and again on a rerun)."""
import os
import tempfile

if "DATABASE_URL" not in os.environ:
    _db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    _db.close()
    os.environ["DATABASE_URL"] = f"sqlite:///{_db.name}"
os.environ.setdefault("WMS_JWT_SECRET", "test-signing-secret-with-at-least-thirty-two-bytes")
os.environ.setdefault("WMS_ENCRYPTION_KEY", "xwzV7jz3fZ0y4S-PwWz4a5mC_BPM2Ry2fQbqE3mR9o0=")
os.environ["WMS_DISABLE_MONITOR"] = "1"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

import main  # noqa: E402

SLUG = "demo-warehouse"
client = TestClient(main.app)


def _admin_headers():
    main.Base.metadata.create_all(main.engine)
    with main.SessionLocal() as db:
        if not db.scalar(select(main.Tenant).where(main.Tenant.slug == SLUG)):
            t = main.Tenant(slug=SLUG, name="Demo WH")
            db.add(t)
            db.flush()
            db.add(main.User(tenant_id=t.id, username="boss", display_name="boss", password_hash=main.pwd.hash("Password-123456!"), role="admin"))
            db.commit()
    r = client.post("/api/v1/auth/login", json={"tenant_slug": SLUG, "username": "boss", "password": "Password-123456!"})
    return {"Authorization": "Bearer " + r.json()["access_token"]}


def test_full_demo_runs_green_twice():
    h = _admin_headers()
    for _ in range(2):
        res = client.post("/api/v2/admin/demo-full", headers=h)
        assert res.status_code == 200, res.text
        data = res.json()
        failed = [f"{s['group']}/{s['name']}: {s['detail']}" for s in data["steps"] if not s["ok"]]
        assert not failed, "\n".join(failed)
        assert data["passed"] >= 25 and len(data["accounts"]) == 4
