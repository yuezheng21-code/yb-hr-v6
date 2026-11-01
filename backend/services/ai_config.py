"""AI model keys the admin enters in 系统设置 › 智能体模型 (registry and resolution order: services/ai_provider.py).

· Keys are Fernet-encrypted with a key derived from the server secret (seed 'ai:' + MAIL_KEY | SECRET_KEY | JWT_SECRET),
  the same pattern as mailbox passwords; the API only ever returns key_hint (last 4 characters).
· Importing this module installs `ai_provider.config_loader`: a 60-second process cache in front of the table, which
  opens backend.database.SessionLocal() itself and swallows every exception — deployments without the table and tests
  with their own engine simply see no rows, i.e. environment-only behaviour. The router calls invalidate() after
  every change so a saved key is used by the next request."""
from __future__ import annotations

import base64
import hashlib
import os
import threading
import time
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select
from sqlalchemy.orm import Session

import backend.config as cfg
from backend.models.ai_config import AiProviderConfig
from backend.services import ai_provider

CACHE_SECONDS = 60
_lock = threading.Lock()
_cache: dict = {"at": 0.0, "rows": []}


def _fernet() -> Fernet:
    seed = os.environ.get("MAIL_KEY") or os.environ.get("SECRET_KEY") or cfg.JWT_SECRET
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(("ai:" + seed).encode()).digest()))


def encrypt(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode()


def decrypt(value: Optional[str]) -> str:
    if not value:
        return ""
    try:
        return _fernet().decrypt(value.encode()).decode()
    except InvalidToken:
        return ""


def hint(key: str) -> str:
    """The last 4 characters — enough to recognise a key, useless to anyone else."""
    key = (key or "").strip()
    return key[-4:] if len(key) >= 8 else ""


def row_to_config(row: AiProviderConfig) -> dict:
    return {"provider": row.provider, "model": row.model, "base_url": row.base_url, "api_key": decrypt(row.key_enc),
            "active": bool(row.active), "enabled": bool(row.enabled)}


def load_configs(db: Session) -> list[dict]:
    """All rows, decrypted, in the shape ai_provider.config_loader must return."""
    return [row_to_config(r) for r in db.scalars(select(AiProviderConfig).order_by(AiProviderConfig.id)).all()]


def invalidate() -> None:
    with _lock:
        _cache["at"] = 0.0
        _cache["rows"] = []


def cached_loader() -> list[dict]:
    with _lock:
        if _cache["at"] and time.time() - _cache["at"] < CACHE_SECONDS:
            return list(_cache["rows"])
    rows: list[dict] = []
    try:
        from backend.database import SessionLocal
        with SessionLocal() as db:
            rows = load_configs(db)
    except Exception:
        rows = []   # table not created yet, DB not reachable, test engine elsewhere → environment only
    with _lock:
        _cache["at"], _cache["rows"] = time.time(), rows
    return list(rows)


ai_provider.config_loader = cached_loader
