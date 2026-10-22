"""Executive news/trend curation; KPI data is served by scoped dashboard endpoints."""
from __future__ import annotations

from datetime import date, datetime
from typing import Literal, Optional
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.executive import ExecutiveBriefing
from backend.models.user import User
from backend.services.access import require_permission, require_roles


router = APIRouter(prefix="/api/v1/executive", tags=["executive"])
READ_ROLES = {"admin", "ceo", "chair", "operations_director"}
WRITE_ROLES = {"admin", "ceo", "chair"}


class ExecutiveBriefingIn(BaseModel):
    title: str = Field(..., min_length=3, max_length=180)
    category: Literal["news", "trend", "regulation"] = "trend"
    source_url: str = Field(..., min_length=8, max_length=500)
    published_on: Optional[date] = None
    summary: str = Field(..., min_length=10, max_length=10000)
    business_impact: Optional[str] = Field(None, max_length=3000)


def _valid_source_url(value: str) -> str:
    parsed = urlparse(value.strip())
    if parsed.scheme not in {"https", "http"} or not parsed.netloc:
        raise HTTPException(400, "来源必须是完整的 HTTP 或 HTTPS 地址")
    return value.strip()


def _briefing_payload(row: ExecutiveBriefing) -> dict:
    return {
        "id": row.id, "title": row.title, "category": row.category,
        "source_url": row.source_url, "published_on": row.published_on.isoformat() if row.published_on else None,
        "summary": row.summary, "business_impact": row.business_impact,
        "created_by": row.created_by, "created_at": row.created_at.isoformat() if row.created_at else None,
    }


@router.get("/briefings")
def list_executive_briefings(
    limit: int = Query(30, ge=1, le=100),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_roles(user, READ_ROLES)
    require_permission(user, "executive.briefing.read")
    rows = db.scalars(select(ExecutiveBriefing).where(
        ExecutiveBriefing.is_active.is_(True)
    ).order_by(ExecutiveBriefing.published_on.desc(), ExecutiveBriefing.created_at.desc()).limit(limit)).all()
    return [_briefing_payload(row) for row in rows]


@router.post("/briefings", status_code=201)
def create_executive_briefing(
    body: ExecutiveBriefingIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_roles(user, WRITE_ROLES)
    require_permission(user, "executive.briefing.write")
    row = ExecutiveBriefing(
        title=body.title.strip(), category=body.category,
        source_url=_valid_source_url(body.source_url),
        published_on=body.published_on, summary=body.summary.strip(),
        business_impact=body.business_impact.strip() if body.business_impact else None,
        created_by_user_id=user.id, created_by=user.display_name or user.username,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return _briefing_payload(row)


@router.post("/briefings/{briefing_id}/archive")
def archive_executive_briefing(
    briefing_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_roles(user, WRITE_ROLES)
    require_permission(user, "executive.briefing.write")
    row = db.get(ExecutiveBriefing, briefing_id)
    if row is None:
        raise HTTPException(404, "简报不存在")
    row.is_active = False
    row.archived_at = datetime.utcnow()
    row.archived_by = user.display_name or user.username
    db.commit()
    return {"ok": True, "id": row.id, "archived": True}
