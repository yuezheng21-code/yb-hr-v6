from datetime import date
from typing import Literal
from pydantic import BaseModel, Field


class CaseIn(BaseModel):
    employee_id: int
    work_date: date
    warehouse_code: str = Field(min_length=1, max_length=10)
    proposed_start: str = Field(pattern=r'^([01]\d|2[0-3]):[0-5]\d$')
    proposed_end: str = Field(pattern=r'^([01]\d|2[0-3]):[0-5]\d$')
    end_day_offset: Literal[0, 1] = 0
    reason: str = Field(min_length=5, max_length=500)
    evidence: str = Field(min_length=5, max_length=2000)


class CaseActionIn(BaseModel):
    action: Literal['note', 'waiting_policy', 'reject', 'withdraw']
    note: str = Field(min_length=5, max_length=2000)
    expected_version: int = Field(ge=1)
    expected_fingerprint: str = Field(min_length=64, max_length=64)
