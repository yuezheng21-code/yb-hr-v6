"""临时用工 /api/v1/short-term —— 短期用工（kurzfristige Beschäftigung）每人每年 70 个工作日计数与申报。"""
from __future__ import annotations

from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.audit_log import AuditLog
from backend.models.employee import Employee
from backend.models.personnel import ShortTermYear
from backend.models.user import User
from backend.services import short_term as S
from backend.services.access import business_date, require_global_roles

router = APIRouter(prefix="/api/v1/short-term", tags=["short-term"])
READ = {"admin", "hr", "fin"}
WRITE = {"admin", "hr"}


@router.get("")
def overview(year: Optional[int] = None, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    require_global_roles(user, READ)
    year = year or business_date().year
    rows = []
    for emp_id in S.short_term_employee_ids(db, year):
        e = db.get(Employee, emp_id)
        if e is None:
            continue
        c = S.contract_on(db, emp_id, min(max(date(year, 1, 1), business_date()), date(year, 12, 31)))
        rows.append({"employee_id": e.id, "name": e.name, "emp_no": e.emp_no, "status_employee": e.status,
                     "framework_from": c.start_date if c else None, "framework_to": c.end_date if c else None,
                     **S.status(db, emp_id, year)})
    order = {"limit": 0, "critical": 1, "warn": 2, "ok": 3}
    rows.sort(key=lambda r: (order[r["level"]], -r["total"]))
    return {"year": year, "limit": S.LIMIT_DAYS, "rows": rows}


class DeclarationIn(BaseModel):
    prior_days: int = Field(0, ge=0, le=366)
    not_professional: bool
    status_note: Optional[str] = Field(None, max_length=200)
    declared_on: Optional[date] = None


@router.put("/{employee_id}/{year}")
def declare(employee_id: int, year: int, body: DeclarationIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The worker's written declaration for the year: short-term days with other employers, not working for a living."""
    require_global_roles(user, WRITE)
    if db.get(Employee, employee_id) is None:
        raise HTTPException(404, "员工不存在")
    row = db.scalar(select(ShortTermYear).where(ShortTermYear.employee_id == employee_id, ShortTermYear.year == year))
    before = f"{row.prior_days}/{row.not_professional}" if row else "—"
    row = row or ShortTermYear(employee_id=employee_id, year=year)
    row.prior_days, row.not_professional = body.prior_days, body.not_professional
    row.status_note = (body.status_note or "").strip() or None
    row.declared_on, row.recorded_by = body.declared_on or business_date(), user.display_name
    db.add(row)
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="short_term_declaration",
                    target_table="short_term_years", target_id=f"{employee_id}/{year}",
                    detail=f"其他雇主天数/非以此为生 {before} → {body.prior_days}/{body.not_professional}"))
    db.commit()
    return S.status(db, employee_id, year)
