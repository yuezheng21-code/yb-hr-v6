"""Small transactional idempotency helper for retryable client submissions."""
from __future__ import annotations

import hashlib
import json
from typing import Any, Optional

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models.admin_workspace import IdempotencyRecord


def _canonical(value: Any) -> str:
    return json.dumps(jsonable_encoder(value), ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def existing_response(
    db: Session, username: str, endpoint: str, key: Optional[str], payload: Any,
) -> Optional[dict]:
    if not key:
        return None
    if len(key) > 80:
        raise HTTPException(status_code=400, detail="幂等键过长")
    digest = hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()
    row = db.scalar(select(IdempotencyRecord).where(
        IdempotencyRecord.username == username,
        IdempotencyRecord.endpoint == endpoint,
        IdempotencyRecord.key == key,
    ))
    if row is None:
        return None
    if row.payload_sha256 != digest:
        raise HTTPException(status_code=409, detail="该幂等键已用于不同的数据；请刷新后重试")
    return json.loads(row.response_json)


def record_response(
    db: Session, username: str, endpoint: str, key: Optional[str], payload: Any, response: Any,
) -> None:
    if not key:
        return
    canonical_payload = _canonical(payload)
    canonical_response = _canonical(response)
    db.add(IdempotencyRecord(
        username=username,
        endpoint=endpoint,
        key=key,
        payload_sha256=hashlib.sha256(canonical_payload.encode("utf-8")).hexdigest(),
        response_json=canonical_response,
    ))
