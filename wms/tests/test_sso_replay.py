"""The HR sign-on link is one-time, but a browser may open it twice (Samsung Internet requests it again ~0.3 s later,
seen in production 2026-11-04): the same browser within REPLAY_SECONDS gets in again, anyone else or later is refused.
A refused browser sees a short page instead of JSON; API clients keep the JSON answer."""
import os
import tempfile
import uuid
from datetime import datetime, timedelta

if "DATABASE_URL" not in os.environ:
    _db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    _db.close()
    os.environ["DATABASE_URL"] = f"sqlite:///{_db.name}"
os.environ.setdefault("WMS_JWT_SECRET", "test-signing-secret-with-at-least-thirty-two-bytes")
os.environ.setdefault("WMS_ENCRYPTION_KEY", "xwzV7jz3fZ0y4S-PwWz4a5mC_BPM2Ry2fQbqE3mR9o0=")
os.environ["WMS_DISABLE_MONITOR"] = "1"

import jwt as pyjwt  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

import main  # noqa: E402
from ext import sso  # noqa: E402
from ext.models import SsoNonce  # noqa: E402

SLUG = "sso-replay-warehouse"
SECRET = "r" * 40
client = TestClient(main.app)
SAMSUNG = {"User-Agent": "Mozilla/5.0 (Linux; Android 10; K) SamsungBrowser/30.0 Chrome/143.0.0.0 Mobile Safari/537.36",
           "X-Forwarded-For": "176.1.219.209", "Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}


def setup_module():
    main.Base.metadata.create_all(main.engine)
    with main.SessionLocal() as db:
        if not db.scalar(select(main.Tenant).where(main.Tenant.slug == SLUG)):
            db.add(main.Tenant(slug=SLUG, name="Replay Warehouse"))
            db.commit()


def token(**kw):
    now = datetime.utcnow()
    claims = {"iss": "yb-hr", "aud": SLUG, "sub": "501", "jti": uuid.uuid4().hex, "iat": now, "exp": now + timedelta(seconds=60),
              "name": "Ada Admin", "username": "ada", "role": "admin", "target": "console", **kw}
    return pyjwt.encode(claims, SECRET, algorithm="HS256")


def session_of(r):
    return r.text.split("sessionStorage.setItem('segen_wms_session', \"")[1].split('"')[0]


def test_same_browser_twice_gets_in_twice(monkeypatch):
    monkeypatch.setenv("WMS_SSO_SECRET", SECRET)
    t = token()
    first = client.get("/sso", params={"t": t}, headers=SAMSUNG)
    second = client.get("/sso", params={"t": t}, headers=SAMSUNG)
    assert first.status_code == 200 and second.status_code == 200 and "/console" in second.text
    me = [client.get("/api/v1/me", headers={"Authorization": "Bearer " + session_of(r)}).json() for r in (first, second)]
    assert me[0]["id"] == me[1]["id"] and me[0]["role"] == "admin"  # the same account, no second one
    with main.SessionLocal() as db:
        tenant_id = db.scalar(select(main.Tenant.id).where(main.Tenant.slug == SLUG))
        assert len(db.scalars(select(main.User).where(main.User.tenant_id == tenant_id, main.User.hr_user_id == "501")).all()) == 1
        nonce = db.get(SsoNonce, pyjwt.decode(t, options={"verify_signature": False})["jti"])
        assert len(nonce.client_hash) == 64 and "176.1.219.209" not in nonce.client_hash  # hashed, never raw


def test_other_browser_or_later_is_refused(monkeypatch):
    monkeypatch.setenv("WMS_SSO_SECRET", SECRET)
    t = token()
    assert client.get("/sso", params={"t": t}, headers=SAMSUNG).status_code == 200
    other_ip = {**SAMSUNG, "X-Forwarded-For": "10.9.8.7"}
    other_ua = {**SAMSUNG, "User-Agent": "curl/8"}
    assert client.get("/sso", params={"t": t}, headers=other_ip).status_code == 401
    assert client.get("/sso", params={"t": t}, headers=other_ua).status_code == 401
    # the same browser after the replay window: refused
    jti = pyjwt.decode(t, options={"verify_signature": False})["jti"]
    with main.SessionLocal() as db:
        db.get(SsoNonce, jti).used_at = main.utcnow() - timedelta(seconds=sso.REPLAY_SECONDS + 1)
        db.commit()
    r = client.get("/sso", params={"t": t}, headers=SAMSUNG)
    assert r.status_code == 401 and "这个登录链接已经用过了" in r.text and "再点一次「进入 WMS」" in r.text
    assert "segen_wms_session" not in r.text


def test_refused_browser_sees_a_page_api_clients_keep_json(monkeypatch):
    monkeypatch.setenv("WMS_SSO_SECRET", SECRET)
    expired = token(iat=datetime.utcnow() - timedelta(minutes=5), exp=datetime.utcnow() - timedelta(minutes=4))
    page = client.get("/sso", params={"t": expired}, headers=SAMSUNG)
    assert page.status_code == 401 and page.headers["content-type"].startswith("text/html")
    assert "已过期或无效" in page.text and page.headers["cache-control"] == "no-store"
    api = client.get("/sso", params={"t": expired})
    assert api.status_code == 401 and api.json()["detail"] == "Invalid or expired sign-on token"


def test_revoke_is_never_replayed(monkeypatch):
    monkeypatch.setenv("WMS_SSO_SECRET", SECRET)
    assert client.get("/sso", params={"t": token(sub="502")}, headers=SAMSUNG).status_code == 200
    t = token(sub="502", action="revoke")
    assert client.post("/api/v2/sso/revoke", json={"token": t}, headers=SAMSUNG).json() == {"revoked": 1}
    assert client.post("/api/v2/sso/revoke", json={"token": t}, headers=SAMSUNG).status_code == 401


def test_a_forwarded_for_the_client_wrote_itself_does_not_count(monkeypatch):
    """Railway's proxy appends the address it saw: 'victim-ip, attacker-ip' is the attacker, not the victim."""
    monkeypatch.setenv("WMS_SSO_SECRET", SECRET)
    t = token()
    assert client.get("/sso", params={"t": t}, headers=SAMSUNG).status_code == 200
    spoofed = {**SAMSUNG, "X-Forwarded-For": "176.1.219.209, 6.6.6.6"}
    assert client.get("/sso", params={"t": t}, headers=spoofed).status_code == 401
    behind_proxy = {**SAMSUNG, "X-Forwarded-For": "1.2.3.4, 176.1.219.209"}   # whatever the client wrote first
    assert client.get("/sso", params={"t": t}, headers=behind_proxy).status_code == 200


def test_overlapping_requests_take_the_replay_check_instead_of_failing(monkeypatch):
    """The second request did not see the first one's row yet (still running) and inserts too: the conflict is caught and
    the committed row decides — same browser in, another one refused; nothing ends in a 500."""
    monkeypatch.setenv("WMS_SSO_SECRET", SECRET)
    from fastapi import HTTPException
    from starlette.requests import Request

    def request(ua):
        return Request({"type": "http", "method": "GET", "path": "/sso", "headers": [(b"user-agent", ua.encode()),
                        (b"x-forwarded-for", b"176.1.219.209")], "client": ("10.0.0.1", 1), "query_string": b""})

    for ua, expect_ok in (("Samsung", True), ("someone-else", False)):
        t = token()
        jti = pyjwt.decode(t, options={"verify_signature": False})["jti"]
        with main.SessionLocal() as first:   # the first request, committed meanwhile
            first.add(SsoNonce(jti=jti, client_hash=sso.client_mark(request("Samsung"))))
            first.commit()
        with main.SessionLocal() as db:
            real_get, seen = db.get, []

            def stale_get(model, key, **kw):   # this request read before the first one committed
                if model is SsoNonce and not seen:
                    seen.append(key)
                    return None
                return real_get(model, key, **kw)
            db.get = stale_get
            if expect_ok:
                claims, tenant = sso._verify(db, t, "login", sso.client_mark(request(ua)))
                assert claims["jti"] == jti and tenant.slug == SLUG and seen == [jti]
            else:
                try:
                    sso._verify(db, t, "login", sso.client_mark(request(ua)))
                    raise AssertionError("another browser must be refused")
                except HTTPException as e:
                    assert (e.status_code, e.detail) == (401, sso.USED)
