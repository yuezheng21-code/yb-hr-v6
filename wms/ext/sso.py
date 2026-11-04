"""Single sign-on from the HR system (HR is the account source).

HR signs a 60-second, one-time token with the secret shared with this deployment (WMS_SSO_SECRET):
iss "yb-hr", aud = warehouse slug, sub = HR user id, plus name, role (admin / worker / client),
employee_no, client_code and the target page. /sso checks it, creates or updates the matching
account (no password of its own) and opens the page signed in. HR calls /api/v2/sso/revoke when
someone is deactivated, so their account here stops working at once. A warehouse 停用 through the platform API
(ext/platform.py) refuses every sign-on (「这个仓的 WMS 已停用」); revoke keeps working for it.

Phase 2 (docs/HR与WMS仓库打通方案.md 4.1 / 4.2, ext/hrsync.apply_roster). The account is found by the HR user id first,
then — for a worker — by the roster account of (warehouse, employee number), which is merged (gets the HR id), so no
second account is created (a local password account is taken over by the roster sync, never here). A
worker whose warehouse holds a fresh HR roster that does not list them is refused. A roster account is not switched on
by a sign-on when the roster switched it off (only the roster does that, the next round after HR lists the person again
— or this sign-on when the fresh roster lists them). No account a WMS admin switched off (deactivated_by 'admin', roster
or not) is switched on by a sign-on (「这个账号被 WMS 管理员停用了」); one HR revoked comes back, as before — a revoke
keeps an admin's switch-off and ends the account's open sessions. The display name of a roster account is the roster's
(HR's name setting).

The link is one-time, but a browser may open it twice: Samsung Internet requests it a second time ~0.3 s after the
first (seen in production 2026-11-04: 200, then 401 shown on screen). The same browser (same client IP as the trusted
proxy saw it — client_ip, never a hop the client wrote itself — and the same user agent) coming back with the same link
within REPLAY_SECONDS — and while the token is still valid — is signed in again; anyone else, or later, is refused as
before. Two requests that overlap (the second arrives while the first is still running) do not fail: the second waits for
the first and then takes the same replay check. A browser that opens /sso and is refused sees a short page (in Chinese) instead
of the JSON answer API clients get."""
from __future__ import annotations

import hashlib
import html
import json
import os
from datetime import timedelta

import jwt
from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import main
from main import Tenant, User, db_session, utcnow
from ext.common import bad
from ext.models import SsoNonce

router = APIRouter(tags=["wms single sign-on"])
TARGETS = {"console": "/console", "pda": "/pda", "oms": "/oms"}
ROLES = {"admin", "worker", "client"}
REPLAY_SECONDS = 15  # the same browser opening the sign-on link again this soon is let in (Samsung Internet opens it twice)
USED = "Sign-on token already used"


def _trusted_hops() -> int:
    try:
        return max(0, int(os.getenv("TRUSTED_PROXY_HOPS", "1")))
    except ValueError:
        return 1


def client_ip(request: Request) -> str:
    """The client address as the trusted proxy saw it. Railway's proxy appends the address it received the request from to
    any X-Forwarded-For the client sent, so only the last TRUSTED_PROXY_HOPS entries can be trusted (default 1, as the HR
    side's login_guard.client_ip); the leading ones are whatever the client wrote. No header / 0 hops: the TCP peer."""
    peer = request.client.host if request.client else ""
    hops = _trusted_hops()
    parts = [p.strip() for p in (request.headers.get("x-forwarded-for") or "").split(",") if p.strip()] if hops else []
    if not parts:
        return peer
    return parts[-hops] if len(parts) >= hops else parts[0]


def client_mark(request: Request | None) -> str:
    """Who opened the link: SHA-256 of the client IP (client_ip) and the user agent."""
    if request is None:
        return ""
    return hashlib.sha256(f"{client_ip(request)}\n{request.headers.get('user-agent') or ''}".encode()).hexdigest()


def _secret(tenant: Tenant | None = None) -> str:
    """The secret HR signs with for this warehouse: pasted with the 对接码 (系统设置 → 对接 HR 系统),
    else the deployment-wide WMS_SSO_SECRET for older set-ups."""
    if tenant is not None and tenant.hr_sso_secret_ciphertext:
        try:
            secret = main.decrypt_key(tenant.hr_sso_secret_ciphertext)
        except RuntimeError:
            bad(503, "Single sign-on secret cannot be decrypted; check WMS_ENCRYPTION_KEY")
        if len(secret) >= 32:
            return secret
    secret = os.getenv("WMS_SSO_SECRET", "")
    if len(secret) < 32:
        bad(503, "Single sign-on is not configured (paste the 对接码 from HR in 系统设置, or set WMS_SSO_SECRET)")
    return secret


def _verify(db: Session, token: str, expect_action: str, client: str = "") -> tuple[dict, Tenant]:
    try:
        aud = jwt.decode(token, options={"verify_signature": False}).get("aud", "")
    except jwt.PyJWTError:
        bad(401, "Invalid sign-on token")
    slug = str(aud or "").strip().lower()
    if main.WMS_INSTANCE_SLUG and slug != main.WMS_INSTANCE_SLUG:
        bad(403, "This sign-on is for another warehouse")
    tenant = db.scalar(select(Tenant).where(Tenant.slug == slug))
    if tenant is None:
        bad(404, "Unknown warehouse")
    secret = _secret(tenant)  # the tenant decides which secret applies
    try:
        claims = jwt.decode(token, secret, algorithms=["HS256"], audience=slug, issuer="yb-hr",
                            options={"require": ["exp", "iat", "jti", "sub"]})
    except jwt.PyJWTError:
        bad(401, "Invalid or expired sign-on token")
    if claims.get("action", "login") != expect_action:
        bad(400, "Wrong sign-on action")
    db.execute(delete(SsoNonce).where(SsoNonce.used_at < utcnow() - timedelta(hours=1)))
    jti = str(claims["jti"])[:64]
    used = db.get(SsoNonce, jti)
    if used is None:
        try:   # the second of two near-simultaneous requests waits here for the first, then takes the replay check
            with db.begin_nested():
                db.add(SsoNonce(jti=jti, client_hash=client))
                db.flush()
        except IntegrityError:
            used = db.get(SsoNonce, jti, populate_existing=True)
            if used is None:
                bad(401, USED)
    if used is not None and not (expect_action == "login" and client and used.client_hash == client
                                 and main.as_utc(used.used_at) >= utcnow() - timedelta(seconds=REPLAY_SECONDS)):
        bad(401, USED)
    return claims, tenant


def _find_account(db: Session, tenant: Tenant, hr_id: str, role: str, emp: str) -> tuple[User | None, str]:
    """(account, how found: 'hr_id' / 'roster' / ''): by HR user id; for a worker then the roster account of the
    employee number (no HR id yet, or this one). A local password account is taken over by the roster sync only."""
    user = db.scalar(select(User).where(User.tenant_id == tenant.id, User.hr_user_id == hr_id).order_by(User.active.desc()).limit(1))
    if user is not None:
        return user, "hr_id"
    if role != "worker" or not emp:
        return None, ""
    user = db.scalar(select(User).where(User.tenant_id == tenant.id, User.managed_by == main.ROSTER_MANAGED, User.employee_no == emp,
                                        User.hr_user_id.in_(["", hr_id])).order_by(User.active.desc()).limit(1))
    return (user, "roster") if user is not None else (None, "")


ERROR_TEXT = {
    USED: "这个登录链接已经用过了。",
    "Invalid or expired sign-on token": "这个登录链接已过期或无效（链接只在 60 秒内有效）。",
    "Invalid sign-on token": "这个登录链接无效。",
}


def _error_page(status: int, detail: str) -> HTMLResponse:
    text = ERROR_TEXT.get(detail, detail)
    return HTMLResponse(f"""<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Segen WMS</title>
<body style="font-family:sans-serif;background:#f6f5f2;color:#1c2430;display:grid;place-items:center;min-height:100vh;margin:0;padding:16px;box-sizing:border-box">
<div style="max-width:420px;background:#fff;border-radius:12px;padding:24px;box-shadow:0 1px 4px rgba(0,0,0,.08)">
<h2 style="margin:0 0 12px;font-size:18px">没能进入 WMS</h2>
<p style="margin:0 0 12px;line-height:1.6">{html.escape(text)}</p>
<p style="margin:0 0 16px;line-height:1.6;color:#5b6573">请回到 HR 系统，再点一次「进入 WMS」。</p>
<a href="/" style="display:inline-block;background:#1c2430;color:#fff;text-decoration:none;padding:8px 16px;border-radius:8px">打开 WMS 首页</a>
<p style="margin:16px 0 0;font-size:12px;color:#8a93a0">{status} · {html.escape(detail)}</p></div></body>""",
                        status_code=status, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


@router.get("/sso", include_in_schema=False, response_class=HTMLResponse)
def sso_login(t: str, request: Request, db: Session = Depends(db_session)):
    """A browser (Accept: text/html) that is refused gets a short page; API clients keep the JSON answer."""
    try:
        return _sso_login(t, request, db)
    except HTTPException as e:
        if "text/html" not in (request.headers.get("accept") or ""):
            raise
        return _error_page(e.status_code, str(e.detail))


def _sso_login(t: str, request: Request, db: Session):
    from ext import hrsync
    claims, tenant = _verify(db, t, "login", client_mark(request))
    if main.tenant_inactive(tenant):  # 停用 (platform API): nobody comes in, the token stays unused; revoke still works
        bad(403, main.TENANT_INACTIVE + "：请联系 HR 或仓库主管")
    role = claims.get("role")
    if role not in ROLES:
        bad(403, "No access to this warehouse")
    if role == "client" and not claims.get("client_code"):
        bad(403, "Client access needs a client code")
    if role == "client" and not main.own_stock_enabled(db, tenant):  # 0.10: no seller sign-on outside own stock
        bad(403, main.CLIENT_ROLE_OFF)
    hr_id = str(claims["sub"])[:40]
    emp = str(claims.get("employee_no") or "").strip()[:80]
    roster = hrsync.roster_state(db, tenant)
    entry = None
    if role == "worker" and roster["active"]:  # 4.1: a fresh roster decides who works here today
        entry = hrsync.roster_entry(roster["entries"], emp, hr_id)
        if entry is None:
            bad(403, hrsync.ROSTER_NOT_LISTED)
        if entry.get("hr_user_id") is not None and str(entry["hr_user_id"]) != hr_id:
            bad(403, hrsync.ROSTER_ID_MISMATCH)
        emp = emp or entry["emp_no"]
    user, found = _find_account(db, tenant, hr_id, role, emp)
    if user is None:
        username = f"hr:{claims.get('username') or hr_id}"[:100]
        if db.scalar(select(User).where(User.tenant_id == tenant.id, User.username == username)):
            username = f"hr:{hr_id}"
        user = User(tenant_id=tenant.id, username=username, password_hash=main.unusable_password_hash(),
                    hr_user_id=hr_id, display_name="", role=role)
        db.add(user)
    elif found == "roster":  # merge: the roster account of this employee number gets the HR id, no second account
        user.hr_user_id = hr_id
    roster_account = (user.managed_by or "") == main.ROSTER_MANAGED
    if not user.active:
        if user.deactivated_by == "admin":  # a WMS admin switched it off (any account, roster or not): only an admin undoes it
            bad(403, hrsync.ADMIN_OFF)
        if roster_account and user.deactivated_by == "roster" and entry is None and roster["present"] and roster["enabled"]:
            # HR still sends a roster (fresh, or stale while HR is unreachable): only the roster lists them again. With the
            # roster switched off in HR (no 'roster' key) or the sync off here, HR's signed launch decides, as in phase 1,
            # and the sign-on below switches the account on again
            bad(403, hrsync.ROSTER_NOT_LISTED)
    # HR is the source: name, role, employee number and client follow HR on every sign-on
    if roster_account and role == "worker":
        user.display_name = str((entry or {}).get("display_name") or claims.get("name") or user.display_name or user.username)[:160]
        user.employee_no = emp or user.employee_no
    else:
        user.display_name = str(claims.get("name") or user.display_name or user.username)[:160]
        user.employee_no = emp
        if roster_account:  # an HR appointment (admin) or a client account: no longer run by the roster
            user.managed_by = ""
    user.role, user.active, user.deactivated_by = role, True, ""
    user.client_code = str(claims.get("client_code") or "")[:100] if role == "client" else ""
    db.commit()
    db.refresh(user)
    target = TARGETS.get(claims.get("target"), "/oms" if role == "client" else "/console")
    if role == "client":
        target = "/oms"
    session = main.make_token(user)
    return HTMLResponse(f"""<!doctype html><meta charset="utf-8"><title>Segen WMS</title>
<body style="font-family:sans-serif;background:#f6f5f2;color:#1c2430;display:grid;place-items:center;height:100vh">正在进入 {html.escape(tenant.name)}…
<script>sessionStorage.setItem('segen_wms_session', {json.dumps(session)}); location.replace({json.dumps(target)});</script></body>""",
                        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


@router.post("/api/v2/sso/revoke")
def sso_revoke(body: dict = Body(...), db: Session = Depends(db_session)):
    """HR deactivated someone (or removed their access here): the account stops working immediately."""
    claims, tenant = _verify(db, str(body.get("token") or ""), "revoke")
    rows = db.scalars(select(User).where(User.tenant_id == tenant.id, User.hr_user_id == str(claims["sub"])[:40])).all()
    for user in rows:
        if user.active or not user.deactivated_by:  # one already off keeps who switched it off (an admin's stays an admin's)
            user.active, user.deactivated_by = False, "hr"  # the next sign-on HR signs switches it on again
        main.end_sessions(user)
    db.commit()
    return {"revoked": len(rows)}
