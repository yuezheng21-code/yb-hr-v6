from __future__ import annotations

from typing import Optional

from pydantic import BaseModel


class ClockPunchIn(BaseModel):
    clock_type: str
    reason: Optional[str] = None   # 1.1: 'break' on a clock-out — a break, not the end of the shift
    break_answer: Optional[str] = None    # 1.7: yes / no / other — 「Pause genommen?」 answered with the clock-out
    break_minutes: Optional[int] = None   # 1.7: with break_answer other, 0–240
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    accuracy_m: Optional[float] = None
    warehouse_code: Optional[str] = None
    # 组织层级 (services/org.py): office / region tier only — home (居家办公) or trip (出差): recorded without a location
    # check and without a stored position
    place: Optional[str] = None
