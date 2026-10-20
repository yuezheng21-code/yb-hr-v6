from __future__ import annotations

from datetime import date
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


class VerificationGenerateIn(BaseModel):
    date_from: date
    date_to: date
    warehouse_code: Optional[str] = None
    include_timesheets: bool = True
    include_operations: bool = True


class PartyConfirmationIn(BaseModel):
    decision: Literal["confirm", "dispute"]
    payload: dict[str, Any] = Field(default_factory=dict)
    comment: Optional[str] = Field(default=None, max_length=2000)


class EmployerDecisionIn(BaseModel):
    decision: Literal["confirm", "resolve"]
    payload: dict[str, Any] = Field(default_factory=dict)
    comment: Optional[str] = Field(default=None, max_length=2000)
