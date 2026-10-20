"""
渊博579 HR V7 — JWT Auth Middleware
"""
from __future__ import annotations
from datetime import datetime, timedelta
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
    if user.role == "client" and not request.url.path.startswith(CLIENT_ALLOWED_PREFIXES):
        raise HTTPException(status_code=403, detail="Client accounts can only access the warehouse dashboard")
    return user


def require_roles(*roles: str):
    """Dependency factory: require any of the given roles."""
    def _checker(user: User = Depends(get_current_user)) -> User:
        if user.role not in roles:
            raise HTTPException(status_code=403, detail=f"Role '{user.role}' not permitted")
        return user
    return _checker
