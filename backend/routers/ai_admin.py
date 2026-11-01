"""智能体模型（AI）/api/v1/admin/ai — the admin pastes model keys in 系统设置 instead of Railway variables.

GET ''                    registry + what is configured (key_hint only, never the key) + which provider is in use
PUT '/{provider}'         save key / model / base_url, set active (one at a time) or enabled
DELETE '/{provider}'      forget the key (and active)
POST '/{provider}/test'   one tiny completion against that provider; result recorded on the row
POST '/clear-cache'       drop the 60-second process cache (normally not needed; every change already does it)
Everything is audit-logged with the hint only."""
from __future__ import annotations

import time
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.ai_config import AiProviderConfig
from backend.models.audit_log import AuditLog
from backend.models.user import User
from backend.services import ai_config as C
from backend.services import ai_provider as P
from backend.services import settings_store

router = APIRouter(prefix="/api/v1/admin/ai", tags=["admin-ai"])

TEST_SYSTEM = "你是系统的连接测试助手。只用一个词回答。"
TEST_PROMPT = "回答一个词：你好"


def _admin_only(user: User) -> None:
    if user.role != "admin":
        raise HTTPException(403, "Admin only")


def _entry(provider: str) -> dict:
    e = P.PROVIDERS.get(provider)
    if not e:
        raise HTTPException(404, f"未知的供应商：{provider}")
    return e


def _row(db: Session, provider: str) -> Optional[AiProviderConfig]:
    return db.scalar(select(AiProviderConfig).where(AiProviderConfig.provider == provider))


def _audit(db: Session, user: User, action: str, provider: str, detail: str) -> None:
    db.add(AuditLog(username=user.username, user_display=user.display_name, action=action, target_table="ai_provider_configs",
                    target_id=provider, detail=detail[:1000]))


def _valid_base_url(url: str) -> bool:
    return url.startswith("https://") or url.startswith("http://localhost") or url.startswith("http://127.0.0.1")


def _provider_view(entry: dict, row: Optional[AiProviderConfig]) -> dict:
    env_key = bool(P._env_key(entry["key"]))
    configured = bool(row and row.key_enc)
    model_saved = (row.model or "").strip() if row else ""
    base_saved = (row.base_url or "").strip() if row else ""
    return {**{k: v for k, v in entry.items()}, "configured": configured, "key_hint": row.key_hint if configured else None,
            "env_key": env_key, "model": model_saved, "base_url": (base_saved or entry["base_url"]).rstrip("/"),
            "base_url_saved": base_saved, "active": bool(row.active) if row else False, "enabled": bool(row.enabled) if row else True,
            "last_test_at": row.last_test_at if row else None, "last_test_ok": row.last_test_ok if row else None,
            "last_test_note": row.last_test_note if row else None, "updated_by": row.updated_by if row else None,
            "updated_at": row.updated_at if row else None}


@router.get("")
def overview(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _admin_only(user)
    rows = {r.provider: r for r in db.scalars(select(AiProviderConfig)).all()}
    return {"providers": [_provider_view(e, rows.get(k)) for k, e in P.PROVIDERS.items()],
            "resolved": P.resolved(), "assistant_enabled": bool(settings_store.get("assistant_enabled"))}


class ProviderIn(BaseModel):
    api_key: Optional[str] = Field(None, max_length=500)      # empty / None keeps the stored key
    model: Optional[str] = Field(None, max_length=80)
    base_url: Optional[str] = Field(None, max_length=300)
    active: Optional[bool] = None
    enabled: Optional[bool] = None


@router.put("/{provider}")
def save(provider: str, body: ProviderIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _admin_only(user)
    entry = _entry(provider)
    row = _row(db, provider) or AiProviderConfig(provider=provider, active=False, enabled=True)
    changes: list[str] = []
    new_key = (body.api_key or "").strip()
    if new_key:
        if len(new_key) < 8 or any(ch.isspace() for ch in new_key):
            raise HTTPException(400, "密钥看起来不完整：请完整复制供应商页面上的密钥（没有空格）")
        row.key_enc, row.key_hint = C.encrypt(new_key), C.hint(new_key)
        row.last_test_at = row.last_test_ok = row.last_test_note = None
        changes.append(f"密钥 ····{row.key_hint}")
    if body.model is not None:
        model = body.model.strip()
        if model != (row.model or ""):
            changes.append(f"模型 {model or '（默认）'}")
        row.model = model or None
    if body.base_url is not None:
        base_url = body.base_url.strip().rstrip("/")
        if base_url and not _valid_base_url(base_url):
            raise HTTPException(400, "接口地址必须以 https:// 开头（本机测试可用 http://localhost）")
        if base_url == entry["base_url"].rstrip("/"):
            base_url = ""
        if base_url != (row.base_url or ""):
            changes.append(f"接口地址 {base_url or '（默认）'}")
        row.base_url = base_url or None
    has_key = bool(row.key_enc) or bool(P._env_key(provider))
    effective_model = (row.model or "").strip() or entry["default_model"]
    effective_base = (row.base_url or "").strip() or entry["base_url"]
    if entry["needs_model"] and has_key and not effective_model:
        raise HTTPException(400, f"{entry['label']} 必须填模型 ID（见这一行的说明）")
    if provider == "custom" and has_key and not effective_base:
        raise HTTPException(400, "其他 OpenAI 兼容接口必须填接口地址 base_url（以 https:// 开头）")
    if body.enabled is not None and bool(body.enabled) != bool(row.enabled):
        row.enabled = bool(body.enabled)
        changes.append("启用" if row.enabled else "停用")
    if body.active is not None:
        if body.active:
            if not has_key:
                raise HTTPException(400, "先粘贴密钥并保存，再设为当前")
            if not row.enabled:
                row.enabled = True
            for other in db.scalars(select(AiProviderConfig).where(AiProviderConfig.active.is_(True))).all():
                if other.provider != provider:
                    other.active = False
            if not row.active:
                changes.append("设为当前")
            row.active = True
        elif row.active:
            row.active = False
            changes.append("取消当前（回到自动）")
    row.updated_by = user.username
    row.updated_at = datetime.utcnow()
    db.add(row)
    if changes:
        _audit(db, user, "ai_provider_update", provider, f"{entry['label']}: " + " / ".join(changes))
    db.commit()
    C.invalidate()
    db.refresh(row)
    return {"provider": _provider_view(entry, row), "resolved": P.resolved()}


@router.delete("/{provider}")
def clear_key(provider: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _admin_only(user)
    entry = _entry(provider)
    row = _row(db, provider)
    if row is None:
        return {"ok": True, "resolved": P.resolved()}
    hint = row.key_hint
    row.key_enc = row.key_hint = None
    row.active = False
    row.last_test_at = row.last_test_ok = row.last_test_note = None
    row.updated_by, row.updated_at = user.username, datetime.utcnow()
    _audit(db, user, "ai_provider_clear", provider, f"{entry['label']}: 清除密钥 ····{hint or ''}")
    db.commit()
    C.invalidate()
    return {"ok": True, "provider": _provider_view(entry, row), "resolved": P.resolved()}


@router.post("/{provider}/test")
def test_connection(provider: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _admin_only(user)
    entry = _entry(provider)
    row = _row(db, provider)
    if not ((row and row.key_enc) or P._env_key(provider)):
        raise HTTPException(400, "还没有密钥：先粘贴密钥并保存，再测试")
    C.invalidate()
    started = time.time()
    try:
        answer, model = P.complete(TEST_SYSTEM, TEST_PROMPT, max_tokens=40, timeout=30.0, provider=provider)
        latency_ms = int((time.time() - started) * 1000)
        result = {"ok": True, "model": model, "latency_ms": latency_ms, "answer": (answer or "")[:80]}
        note = f"{latency_ms / 1000:.1f} 秒 · {model}"
    except Exception as exc:  # the admin must see the reason, not a 500
        latency_ms = int((time.time() - started) * 1000)
        reason = str(exc) if isinstance(exc, P.ProviderError) else f"{type(exc).__name__}: {exc}"
        result = {"ok": False, "error": reason[:300], "latency_ms": latency_ms}
        note = reason[:300]
    if row is None:
        row = AiProviderConfig(provider=provider, active=False, enabled=True)
        db.add(row)
    row.last_test_at, row.last_test_ok, row.last_test_note = datetime.utcnow(), result["ok"], note[:300]
    _audit(db, user, "ai_provider_test", provider, f"{entry['label']}: {'成功' if result['ok'] else '失败'} · {note}")
    db.commit()
    return result


@router.post("/clear-cache")
def clear_cache(user: User = Depends(get_current_user)):
    _admin_only(user)
    C.invalidate()
    return {"ok": True, "resolved": P.resolved()}
