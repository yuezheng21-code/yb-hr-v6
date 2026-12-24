"""
渊博579 HR V7 — JWT Auth Middleware
"""
from __future__ import annotations
from datetime import datetime, timedelta
import hashlib
import json
import secrets
import time
from typing import Optional
import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.orm import Session
import backend.config as cfg
from backend.database import get_db
from backend.models.user import User

bearer_scheme = HTTPBearer(auto_error=False)
SESSION_COOKIE_NAME = "hr7_access_token"

ROLES = {"admin", "hr", "fin", "wh", "sup", "mgr", "worker", "client"}

# External client accounts (warehouse operators) may only reach these API prefixes.
CLIENT_ALLOWED_PREFIXES = ("/api/v1/auth/", "/api/v1/client-bi", "/api/v1/verifications")


def create_access_token(data: dict, expires_delta: Optional[timedelta] = None) -> str:
    to_encode = data.copy()
    expire = datetime.utcnow() + (expires_delta or timedelta(minutes=cfg.ACCESS_TOKEN_EXPIRE_MINUTES))
    to_encode["exp"] = expire
    return jwt.encode(to_encode, cfg.JWT_SECRET, algorithm=cfg.JWT_ALGORITHM)


# A session can be refreshed, but never beyond this age since the original login.
SESSION_MAX_AGE_SECONDS = 7 * 24 * 3600


def password_fingerprint(user: User) -> str:
    """Short digest of the stored password hash: changing/resetting the password invalidates old tokens."""
    return hashlib.sha256((user.password_hash or "").encode()).hexdigest()[:16]


def token_for(user: User, auth_time: Optional[int] = None, acting_id: Optional[int] = None,
              session_id: Optional[str] = None) -> str:
    """acting_id: the 兼任 appointment this session works in (services/acting.py); checked again on every request.
    session_id: one login on one device. A refreshed or switched token keeps it, so a logout ends exactly that session."""
    from backend.services.acting import primary_role
    claims = {"sub": str(user.id), "role": primary_role(user), "pv": password_fingerprint(user),
              "auth_time": int(auth_time or time.time()), "sid": session_id or secrets.token_hex(8)}
    if acting_id:
        claims["act"] = int(acting_id)
    return create_access_token(claims)


# ── logout ends one session ─────────────────────────────────────────────────
# A logout on one device must not sign the same account out everywhere (the site tablet keeps running while its manager
# logs out at the desk). The ended sessions are kept on the user row, which every request loads anyway.
MAX_ENDED_SESSIONS = 200


def session_key(payload: dict) -> str:
    """The session a token belongs to. Tokens from before the session id existed are told apart by their login second."""
    return str(payload.get("sid") or f"t{int(payload.get('auth_time') or payload.get('iat') or 0)}")


def ended_sessions(user: User) -> dict:
    if not user.revoked_sessions:
        return {}
    try:
        rows = json.loads(user.revoked_sessions)
    except ValueError:
        return {}
    return rows if isinstance(rows, dict) else {}


def end_session(user: User, payload: dict, now: Optional[float] = None) -> None:
    """Remember the session of this token as ended, until none of its tokens can be valid any more: a session is
    refreshed up to SESSION_MAX_AGE_SECONDS after the login and the last token then lives one more token lifetime."""
    now = int(now or time.time())
    auth_time = int(payload.get("auth_time") or payload.get("iat") or now)
    rows = {key: until for key, until in ended_sessions(user).items() if isinstance(until, (int, float)) and until > now}
    rows[session_key(payload)] = auth_time + SESSION_MAX_AGE_SECONDS + cfg.ACCESS_TOKEN_EXPIRE_MINUTES * 60
    if len(rows) > MAX_ENDED_SESSIONS:   # the ones that expire last are the ones still worth refusing
        rows = dict(sorted(rows.items(), key=lambda item: item[1])[-MAX_ENDED_SESSIONS:])
    user.revoked_sessions = json.dumps(rows, separators=(",", ":"))


def _decode_token(token: str) -> dict:
    try:
        return jwt.decode(token, cfg.JWT_SECRET, algorithms=[cfg.JWT_ALGORITHM])
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid token")


def get_current_user(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    token = credentials.credentials if credentials else request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        raise HTTPException(status_code=401, detail="Not authenticated")
    payload = _decode_token(token)
    user_id: Optional[int] = payload.get("sub")
    if user_id is None:
        raise HTTPException(status_code=401, detail="Invalid token payload")
    user = db.get(User, int(user_id))
    if user is None or not user.is_active:
        raise HTTPException(status_code=401, detail="User not found or inactive")
    # Tokens issued before this check existed carry no "pv"; they simply expire within the session timeout.
    if "pv" in payload and payload["pv"] != password_fingerprint(user):
        raise HTTPException(status_code=401, detail="Session ended after a password change")
    auth_time = int(payload.get("auth_time") or payload.get("iat") or time.time())
    if user.revoked_sessions and session_key(payload) in ended_sessions(user):
        raise HTTPException(status_code=401, detail="Session has been signed out")
    request.state.auth_time = auth_time
    request.state.session_id = session_key(payload)
    request.state.acting_id = None
    if payload.get("act"):
        # 身份切换: the request runs in the appointment's function while it is valid, else in the account's own role
        from backend.services.acting import apply as apply_acting
        if apply_acting(db, user, payload["act"]):
            request.state.acting_id = user._acting["id"]
    # attributed in the working-time journal ("hr@acting#12" while switched)
    db.info["actor"] = (user.username, f"{user.role}@acting#{request.state.acting_id}" if request.state.acting_id else user.role)
    # the path the router matched, never request.url.path: that one is rebuilt from the Host header, which the caller writes
    if user.role == "client" and not request.scope["path"].startswith(CLIENT_ALLOWED_PREFIXES):
        raise HTTPException(status_code=403, detail="Client accounts can only access the warehouse dashboard")
    return user


def require_roles(*roles: str):
    """Dependency factory: require any of the given roles."""
    def _checker(user: User = Depends(get_current_user)) -> User:
        if user.role not in roles:
            raise HTTPException(status_code=403, detail=f"Role '{user.role}' not permitted")
        return user
    return _checker
