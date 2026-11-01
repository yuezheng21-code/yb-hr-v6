"""智能助手 /api/v1/assistant —— 流程页的「问助手」。见 services/assistant.py。"""
from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.user import User
from backend.services import assistant as A

router = APIRouter(prefix="/api/v1/assistant", tags=["assistant"])


@router.get("/meta")
def meta(user: User = Depends(get_current_user)):
    return A.meta()


class AskIn(BaseModel):
    skill: str = Field(..., pattern=r"^(next_step|explain|checklist|draft_message|risk|translate)$")
    page: str = Field("", max_length=120)
    path: str = Field("", max_length=160)
    question: str = Field("", max_length=A.MAX_QUESTION_CHARS)
    context: Optional[dict[str, Any]] = None


@router.post("/ask")
def ask(body: AskIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if body.skill in ("explain", "draft_message", "translate") and len(body.question.strip()) < 2:
        raise HTTPException(400, "请先写下要解释的提示 / 数字，或消息的目的和事实")
    try:
        return A.ask(db, user, body.skill, body.question, body.context, page=body.page, path=body.path)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
