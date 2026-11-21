"""
渊博579 HR V7 — Auth Router
POST /api/v1/auth/login    — Login (username, 工号 or e-mail + password)
GET  /api/v1/auth/me       — Current user info
PUT  /api/v1/auth/password — Change password
POST /api/v1/auth/refresh  — (placeholder)
"""
from __future__ import annotations
from datetime import datetime
from typing import Optional
import base64
import binascii
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
import bcrypt
from fastapi import APIRouter, BackgroundTasks, Body, Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session
from sqlalchemy import func, select
import backend.config as cfg
from backend.database import get_db
from backend.models.user import User
from backend.schemas.user import LoginIn, TokenOut, UserOut, ChangePasswordIn, PasswordResetRequest, PasswordResetConfirm
from backend.services.mailer import send_password_reset_email
from backend.middleware.auth import SESSION_COOKIE_NAME, SESSION_MAX_AGE_SECONDS, get_current_user, token_for
from backend.services import login_guard

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])
logger = logging.getLogger("yb_hr.auth")
PASSWORD_RESET_TTL_SECONDS = int(os.environ.get("PASSWORD_RESET_TTL_SECONDS", "1800"))


def _password_ok(user: User, password: str) -> bool:
    """bcrypt check that tolerates empty or non-bcrypt hashes left by older schemas."""
    if not user.password_hash:
        return False
    try:
        return bcrypt.checkpw(password.encode(), user.password_hash.encode())
    except ValueError:
        return False


_BURN_HASH: list[bytes] = []


def _burn_password_check(password: str) -> bool:
    """The same bcrypt work as a real check, for a login name that matches no account (always False)."""
    if not _BURN_HASH:
        _BURN_HASH.append(bcrypt.hashpw(secrets.token_bytes(16).hex().encode(), bcrypt.gensalt()))
    try:
        bcrypt.checkpw((password or "").encode()[:72], _BURN_HASH[0])
    except ValueError:
        pass
    return False


def _reset_fingerprint(user: User) -> str:
    material = f"{user.password_hash}:{(user.email or '').strip().lower()}"
    return hashlib.sha256(material.encode()).hexdigest()


def _make_reset_token(user: User) -> str:
    expires = int(time.time()) + PASSWORD_RESET_TTL_SECONDS
    payload = f"{user.id}:{expires}:{_reset_fingerprint(user)}"
    signature = hmac.new(cfg.JWT_SECRET.encode(), payload.encode(), hashlib.sha256).digest()
    body = base64.urlsafe_b64encode(payload.encode()).decode().rstrip("=")
    sig = base64.urlsafe_b64encode(signature).decode().rstrip("=")
    return f"{body}.{sig}"


def _read_reset_token(token: str) -> tuple[int, str]:
    try:
        if len(token) > 2048:
            raise ValueError("token too long")
        body, encoded_sig = token.split(".", 1)
        payload_bytes = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
        signature = base64.urlsafe_b64decode(encoded_sig + "=" * (-len(encoded_sig) % 4))
        payload = payload_bytes.decode()
        expected = hmac.new(cfg.JWT_SECRET.encode(), payload_bytes, hashlib.sha256).digest()
        if not hmac.compare_digest(signature, expected):
            raise ValueError("signature mismatch")
        user_id, expires, fingerprint = payload.split(":", 2)
        if int(expires) < int(time.time()):
            raise ValueError("token expired")
        return int(user_id), fingerprint
    except (ValueError, TypeError, UnicodeDecodeError, binascii.Error):
        raise HTTPException(status_code=400, detail="重置链接无效或已过期")

def _user_out(user: User, db: Optional[Session] = None) -> UserOut:
    """The frontend gates UI on `permissions`: send the effective set (role matrix + delegated grants). While the
    account works in a 兼任 appointment, role and permissions are that function's; primary_role is its own."""
    from backend.services import acting
    from backend.services.access import permissions as effective_permissions
    out = UserOut.model_validate(user)
    out.permissions = sorted(effective_permissions(user))
    out.primary_role = acting.primary_role(user)
    out.acting = acting.acting_info(user)
    if db is not None:
        out.acting_options = [{"id": row["id"], "role": row["role"], "department": row["department"],
                               "end_date": row["end_date"], "incompatible": row["incompatible"]}
                              for row in (acting.out(db, r) for r in acting.current_for(db, user.id))]
    return out


def _is_secure_request(request: Request) -> bool:
    forwarded_proto = request.headers.get("x-forwarded-proto", "").split(",", 1)[0].strip().lower()
    return request.url.scheme == "https" or forwarded_proto == "https"


def _set_session_cookie(response: Response, request: Request, token: str) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=cfg.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        httponly=True,
        secure=_is_secure_request(request),
        samesite="lax",
        path="/",
    )


@router.post("/login", response_model=TokenOut)
def login(
    body: LoginIn,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    # 登录名 (services/login_id): username in any case, 工号 or e-mail; the account-wide limit counts per account,
    # whichever was typed, and so does the per-address limit (three names of one account give no extra tries); an unknown
    # or inactive account costs the same bcrypt work, so the answer time does not tell which e-mails are known
    from backend.services.login_id import find_account
    typed = (body.username or "").strip().lower()
    ip = login_guard.client_ip(request)
    login_guard.check_address(ip)   # before any work: ever new names from one address end here
    user = find_account(db, body.username)
    account = (user.username if user is not None else typed).lower()
    key = f"pw:{ip}:{account}"
    login_guard.check(key)
    login_guard.check_account(account)
    password_ok = _password_ok(user, body.password) if user is not None else _burn_password_check(body.password)
    if user is None or not user.is_active or not password_ok:
        login_guard.fail(key)
        login_guard.fail(f"acct:{account}")
        login_guard.fail(f"addr:{ip}")
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    login_guard.success(key)
    login_guard.success(f"acct:{account}")
    user.last_login = datetime.utcnow()
    db.commit()
    token = token_for(user)
    _set_session_cookie(response, request, token)
    return TokenOut(access_token=token, user=_user_out(user, db))


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _user_out(user, db)


@router.put("/me/lang")
def set_my_language(body: dict = Body(...), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The person's own language: the page shows it and the system writes its messages in it (owner, 2026-11-21:
    手机语言、账号语言、系统消息语言一致). The page sends it when the person picks a language and at sign-in."""
    from backend.schemas.user import clean_language
    lang = clean_language(str(body.get("lang") or ""))
    if lang is None:
        raise HTTPException(422, "不支持这种语言")
    account = db.get(User, user.id)
    if account is None:
        raise HTTPException(404, "账号不存在")
    account.lang = lang
    db.commit()
    return {"lang": lang}


@router.put("/password")
def change_password(
    body: ChangePasswordIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not _password_ok(user, body.old_password):
        raise HTTPException(status_code=400, detail="旧密码错误")
    if len(body.new_password or "") < 8 or len(body.new_password.encode()) > 72:
        raise HTTPException(status_code=400, detail="新密码长度需为 8–72 字节")
    user.password_hash = bcrypt.hashpw(body.new_password.encode(), bcrypt.gensalt()).decode()
    db.commit()
    return {"message": "密码已修改"}


def _reset_page_url() -> Optional[str]:
    """Public reset page. Never derived from the request Host header (an attacker controls it)."""
    configured = os.environ.get("PASSWORD_RESET_URL", "").strip()
    if configured:
        return configured
    origins = [o for o in (cfg.CORS_ORIGINS if isinstance(cfg.CORS_ORIGINS, (list, tuple)) else str(cfg.CORS_ORIGINS).split(","))
               if o.strip() and o.strip() != "*"]
    return f"{origins[0].strip().rstrip('/')}/reset-password" if origins else None


def _deliver_password_reset_email(to_email: str, reset_url: str) -> None:
    try:
        send_password_reset_email(to_email, reset_url)
    except Exception:
        logger.exception("Password reset email could not be sent")


@router.post("/password-reset/request")
def request_password_reset(
    body: PasswordResetRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    # Limit requests by source IP. The response stays identical for known and unknown emails.
    key = f"password-reset:{login_guard.client_ip(request)}"
    login_guard.check(key)
    login_guard.fail(key)
    matches = db.scalars(select(User).where(func.lower(User.email) == body.email, User.is_active == True)).all()  # noqa: E712
    if len(matches) == 1:
        account = matches[0]
        try:
            token = _make_reset_token(account)
            reset_page = _reset_page_url()
            if reset_page:
                background_tasks.add_task(_deliver_password_reset_email, account.email, f"{reset_page}#token={token}")
            else:
                logger.error("Password reset email not sent: set PASSWORD_RESET_URL (or CORS_ORIGINS) to the public site URL")
        except Exception:
            # Do not expose account state or mail transport details to anonymous callers.
            logger.exception("Could not prepare password reset email")
    return {"message": "如果该邮箱已关联到有效账号，重置链接将发送至该邮箱。"}


@router.post("/password-reset/confirm")
def confirm_password_reset(body: PasswordResetConfirm, db: Session = Depends(get_db)):
    user_id, fingerprint = _read_reset_token(body.token)
    account = db.get(User, user_id)
    if (account is None or not account.is_active
            or not hmac.compare_digest(_reset_fingerprint(account), fingerprint)):
        raise HTTPException(status_code=400, detail="重置链接无效或已过期")
    account.password_hash = bcrypt.hashpw(body.new_password.encode(), bcrypt.gensalt()).decode()
    db.commit()
    return {"message": "密码已重置，请使用新密码登录。"}

@router.post("/refresh")
def refresh_token(
    request: Request,
    response: Response,
    user: User = Depends(get_current_user),
):
    auth_time = getattr(request.state, "auth_time", None) or int(time.time())
    if time.time() - auth_time > SESSION_MAX_AGE_SECONDS:
        raise HTTPException(status_code=401, detail="会话已超过最长期限，请重新登录")
    token = token_for(user, auth_time, getattr(request.state, "acting_id", None), getattr(request.state, "session_id", None))
    _set_session_cookie(response, request, token)
    return {"access_token": token, "token_type": "bearer"}


@router.post("/acting")
def switch_acting(
    request: Request,
    response: Response,
    body: dict = Body(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """身份切换: {"assignment_id": n} works in that 兼任 appointment from now on; null returns to the own role. The
    session keeps its login time (the 7-day limit still counts from the login)."""
    from backend.models.audit_log import AuditLog
    from backend.services import acting
    auth_time = getattr(request.state, "auth_time", None) or int(time.time())
    if time.time() - auth_time > SESSION_MAX_AGE_SECONDS:
        raise HTTPException(status_code=401, detail="会话已超过最长期限，请重新登录")
    try:
        wanted = int(body.get("assignment_id") or 0)
    except (TypeError, ValueError):
        raise HTTPException(400, "assignment_id 无效")
    before = acting.acting_info(user)
    if wanted:
        if not any(row.id == wanted for row in acting.current_for(db, user.id)):
            raise HTTPException(400, "这项兼任不存在、已结束或不是你的")
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="acting.switch",
                    target_table="department_assignments", target_id=str(wanted or ""),
                    detail=json.dumps({"from": before["id"] if before else None, "to": wanted or None}, ensure_ascii=False)))
    db.commit()
    token = token_for(user, auth_time, wanted or None, getattr(request.state, "session_id", None))
    _set_session_cookie(response, request, token)
    return {"access_token": token, "token_type": "bearer"}


@router.post("/logout")
def logout(
    request: Request,
    response: Response,
    db: Optional[Session] = Depends(get_db),
):
    auth_header = request.headers.get("authorization", "")
    raw_token = (
        auth_header[7:].strip()
        if auth_header.lower().startswith("bearer ")
        else request.cookies.get(SESSION_COOKIE_NAME)
    )
    # This device's session ends on the server too (a copied token is worthless afterwards); the account's sessions on
    # other devices go on. An expired or foreign token has nothing to end: the cookie is cleared all the same.
    if raw_token and isinstance(db, Session):
        try:
            from backend.middleware.auth import _decode_token, end_session
            payload = _decode_token(raw_token)
            uid = payload.get("sub")
            if uid is not None:
                account = db.get(User, int(uid), with_for_update=True)   # two logouts at once must both be kept
                if account is not None:
                    end_session(account, payload)
                    db.commit()
        except Exception:
            db.rollback()
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        httponly=True,
        secure=_is_secure_request(request),
        samesite="lax",
        path="/",
    )
    return {"message": "ok"}
