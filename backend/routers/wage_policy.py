"""政策变更联动 /api/v1/wage-policy —— 最低工资 / 集体合同工资底线上调前的影响和一键准备。"""
from __future__ import annotations

from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.audit_log import AuditLog
from backend.models.user import User
from backend.services import wage_policy as W
from backend.services.access import business_date, require_global_roles

router = APIRouter(prefix="/api/v1/wage-policy", tags=["wage-policy"])
READ = {"admin", "hr", "fin"}
WRITE = {"admin", "hr"}


@router.get("/changes")
def changes(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Floor increases registered for the next ~13 months (add a new rule in 最低工资规则 and it shows up here)."""
    require_global_roles(user, READ)
    today = business_date()
    return {"today": today, "current_floor": W.minimum_wage_floor(db, today),
            "current_minijob_limit": W.minijob_limit(W.minimum_wage_floor(db, today)), "changes": W.upcoming_changes(db, today)}


@router.get("/impact/{effective}")
def impact(effective: date, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    require_global_roles(user, READ)
    return W.impact(db, effective)


class PrepareIn(BaseModel):
    employee_ids: Optional[list[int]] = None


@router.post("/impact/{effective}/prepare")
def prepare(effective: date, body: PrepareIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Create the salary approvals (to be approved by a second person; executed automatically on the date)
    and the written notices in the personnel files."""
    require_global_roles(user, WRITE)
    if effective <= business_date():
        raise HTTPException(400, "只能为以后生效的变更做准备；已生效的请直接走调薪审批")
    made = W.prepare(db, effective, user, body.employee_ids)
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="wage_policy_prepared",
                    target_table="minimum_wage_rules", target_id=effective.isoformat(),
                    detail=f"调薪审批 {made['approvals']} 个，通知 {made['documents']} 份"))
    db.commit()
    return made
