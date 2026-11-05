"""Clock correction inputs. Work date is the shift day; day_offset handles night shifts."""
from datetime import date
from typing import Literal, Optional
from pydantic import BaseModel, Field


class CorrectionRequestIn(BaseModel):
    kind: Literal['add', 'void']
    clock_type: Literal['in', 'out']
    work_date: date
    clock_time: str = Field(pattern=r'^([01]\d|2[0-3]):[0-5]\d$')
    warehouse_code: str = Field(min_length=1, max_length=10)
    event_id: Optional[int] = None
    reason: str = Field(max_length=500)
    day_offset: Literal[0, 1] = 0
    time_fold: Optional[Literal[0, 1]] = None


class CorrectionIn(CorrectionRequestIn):
    employee_id: int
    source: Literal['leader', 'paper'] = 'leader'
    photo_file_id: Optional[str] = Field(default=None, max_length=100)


class CorrectionObjectionIn(BaseModel):
    reason: str = Field(max_length=500)
