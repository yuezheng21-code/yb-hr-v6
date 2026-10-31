"""界面翻译 on the warehouse side: per-tenant dictionary with the built-in core, run-time reports, admin edits,
AI batch translation with a mocked provider, import / export."""
import os
import tempfile
from unittest import mock

if "DATABASE_URL" not in os.environ:
    _db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    _db.close()
    os.environ["DATABASE_URL"] = f"sqlite:///{_db.name}"
os.environ.setdefault("WMS_JWT_SECRET", "test-signing-secret-with-at-least-thirty-two-bytes")
os.environ.setdefault("WMS_ENCRYPTION_KEY", "xwzV7jz3fZ0y4S-PwWz4a5mC_BPM2Ry2fQbqE3mR9o0=")
os.environ["WMS_DISABLE_MONITOR"] = "1"
for _k in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "ASSISTANT_PROVIDER"):
    os.environ.pop(_k, None)

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

import main  # noqa: E402
from ext import i18n as I  # noqa: E402

SLUG = "i18n-wh"
client = TestClient(main.app)
H: dict = {}


def setup_module():
    main.Base.metadata.create_all(main.engine)
    with main.SessionLocal() as db:
        if not db.scalar(select(main.Tenant).where(main.Tenant.slug == SLUG)):
            tenant = main.Tenant(slug=SLUG, name="I18n WH")
            db.add(tenant)
            db.flush()
            db.add(main.User(tenant_id=tenant.id, username="admin", display_name="admin", password_hash=main.pwd.hash("Password-123456!"), role="admin"))
            db.add(main.User(tenant_id=tenant.id, username="worker", display_name="worker", password_hash=main.pwd.hash("Password-123456!"), role="worker", employee_no="W-9"))
            db.commit()
    for name in ("admin", "worker"):
        r = client.post("/api/v1/auth/login", json={"tenant_slug": SLUG, "username": name, "password": "Password-123456!"})
        assert r.status_code == 200, r.text
        H[name] = {"Authorization": "Bearer " + r.json()["access_token"]}


def test_dictionary_has_core_and_reports_collect_strings():
    r = client.get("/api/v2/i18n/en", headers=H["worker"])
    assert r.status_code == 200
    assert r.json()["entries"]["应用中心"] == "App center"
    assert client.get("/api/v2/i18n/xx", headers=H["worker"]).status_code == 404
    r = client.post("/api/v2/i18n/report", headers=H["worker"], json={"texts": ["待上架 12 件", "待上架 3 件", "plain"], "page": "/console#putaway"})
    assert r.json()["added"] == 1
    rows = client.get("/api/v2/i18n/admin/entries?lang=en&missing=true", headers=H["admin"]).json()
    assert any(x["source"] == "待上架 {0} 件" and x["hits"] == 2 for x in rows)
    assert client.get("/api/v2/i18n/admin/stats", headers=H["worker"]).status_code == 403


def test_admin_edit_translate_import_export():
    rows = client.get("/api/v2/i18n/admin/entries?lang=en", headers=H["admin"]).json()
    sid = next(x["id"] for x in rows if x["source"] == "待上架 {0} 件")
    assert client.put("/api/v2/i18n/admin/entries", headers=H["admin"], json={"id": sid, "lang": "en", "text": "{0} units to put away"}).status_code == 200
    assert client.get("/api/v2/i18n/en", headers=H["worker"]).json()["entries"]["待上架 {0} 件"] == "{0} units to put away"
    # no provider → 400 with the reason
    r = client.post("/api/v2/i18n/admin/translate", headers=H["admin"], json={"langs": ["de"]})
    assert r.status_code == 400 and "API_KEY" in r.json()["detail"]
    with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "g"}), \
            mock.patch("ext.ai_provider.translate_batch", return_value=({"待上架 {0} 件": "{0} Stück einzulagern"}, "gemini-2.5-flash")):
        r = client.post("/api/v2/i18n/admin/translate", headers=H["admin"], json={"langs": ["de"]})
    assert r.status_code == 200 and r.json()["done"] == {"de": 1} and r.json()["provider"] == "gemini"
    d = client.get("/api/v2/i18n/admin/export?lang=de", headers=H["admin"]).json()
    assert d["待上架 {0} 件"] == "{0} Stück einzulagern" and d["应用中心"] == "App-Center"
    r = client.post("/api/v2/i18n/admin/import", headers=H["admin"], json={"lang": "ar", "entries": {"待上架 5 件": "{0} وحدة للتخزين"}})
    assert r.json()["imported"] == 1
    assert client.get("/api/v2/i18n/ar", headers=H["worker"]).json()["entries"]["待上架 {0} 件"] == "{0} وحدة للتخزين"
    st = client.get("/api/v2/i18n/admin/stats", headers=H["admin"]).json()
    assert st["languages"]["de"]["translated"] == 1 and st["provider"] is None
