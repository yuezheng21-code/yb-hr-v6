"""替岗 /api/v1/relief (services/relief): a site asks for people for some hours and our own staff who take such shifts are
offered them; the worker accepts or declines on the phone (first come, first served)."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.audit_log import AuditLog
from backend.models.employee import Employee
from backend.models.relief import ReliefOffer, ReliefRequest
from backend.models.user import User
from backend.routers.clock import OPERATIONAL_TIMEZONE, _resolve_employee
from backend.routers.work_jobs import DISPATCH_ROLES
from backend.services import relief
from backend.services.access import require_site_scope, site_warehouse_codes

router = APIRouter(prefix="/api/v1/relief", tags=["relief"])


def _dispatcher(user: User) -> None:
    if user.role not in DISPATCH_ROLES:
        raise HTTPException(403, "只有驻仓经理、组长及授权管理人员可以要人")


def _today() -> date:
    return datetime.now(OPERATIONAL_TIMEZONE).date()


class RequestIn(BaseModel):
    warehouse_code: str = Field(min_length=1, max_length=10)
    work_date: Optional[date] = None                       # the day the shift starts (site time); default today
    start: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    end: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    headcount: int = Field(default=1, ge=1, le=50)
    work_package_id: Optional[int] = None
    operation_type_id: Optional[int] = None
    note: Optional[str] = Field(default=None, max_length=300)
    source: str = Field(default="manual", pattern=r"^(manual|forecast)$")


def _checked(db: Session, user: User, body: RequestIn) -> tuple[str, date]:
    _dispatcher(user)
    code = require_site_scope(db, user, body.warehouse_code)
    from backend.services.org import refuse_office
    refuse_office(db, code, "要人")
    day = body.work_date or _today()
    if day < _today() - timedelta(days=1) or day > _today() + timedelta(days=14):
        raise HTTPException(400, "日期只能是今天到两周以内")
    if body.work_package_id:
        from backend.models.domain import WorkPackage
        package = db.get(WorkPackage, body.work_package_id)
        if package is None or package.warehouse_code.upper() != code:
            raise HTTPException(400, "工作包不属于这个仓库")
    return code, day


@router.post("/preview")
def preview(body: RequestIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Who would be asked and who not (with the reason), before anything is sent."""
    code, day = _checked(db, user, body)
    start_at, end_at = relief.window(day, body.start, body.end)
    draft = ReliefRequest(warehouse_code=code, work_date=day, start_at=start_at, end_at=end_at, headcount=body.headcount,
                          work_package_id=body.work_package_id, operation_type_id=body.operation_type_id)
    eligible, excluded = relief.candidates(db, draft, relief.utcnow())
    return {"hours": round(relief.hours_of(draft), 1), "eligible": [{"employee_id": e.id, "name": e.name, "emp_no": e.emp_no} for e in eligible],
            "excluded": excluded}


@router.post("/requests", status_code=201)
def create_request(body: RequestIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    code, day = _checked(db, user, body)
    request, eligible, excluded = relief.create(db, user, warehouse_code=code, work_date=day, start=body.start, end=body.end,
                                                headcount=body.headcount, work_package_id=body.work_package_id,
                                                operation_type_id=body.operation_type_id, note=body.note, source=body.source)
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="relief_requested", target_table="relief_requests",
                    target_id=str(request.id), detail=json.dumps({"site": code, "day": day.isoformat(), "start": body.start, "end": body.end,
                                                                  "headcount": body.headcount, "offered": len(eligible)}, ensure_ascii=False)))
    db.commit()
    return {**relief.view(db, request), "excluded": excluded}


@router.get("/requests")
def list_requests(warehouse_code: Optional[str] = None, days: int = Query(2, ge=1, le=31),
                  user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The requests of the caller's sites from ``days`` days back on (open ones first)."""
    _dispatcher(user)
    if relief.expire(db):
        db.commit()
    stmt = select(ReliefRequest).where(ReliefRequest.work_date >= _today() - timedelta(days=days - 1))
    if warehouse_code:
        stmt = stmt.where(ReliefRequest.warehouse_code == require_site_scope(db, user, warehouse_code))
    else:
        visible = site_warehouse_codes(db, user)
        if visible is not None:
            stmt = stmt.where(ReliefRequest.warehouse_code.in_(visible or ["-"]))
    rows = db.scalars(stmt.order_by(ReliefRequest.start_at.desc()).limit(200)).all()
    rows.sort(key=lambda r: (r.status not in ("open", "filled"), r.start_at))
    return [relief.view(db, r) for r in rows]


@router.post("/requests/{request_id}/cancel")
def cancel_request(request_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _dispatcher(user)
    request = db.scalar(select(ReliefRequest).where(ReliefRequest.id == request_id).with_for_update())
    if request is None:
        raise HTTPException(404, "没有这个需求")
    require_site_scope(db, user, request.warehouse_code)
    relief.cancel(db, request, user.display_name or user.username)
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="relief_cancelled", target_table="relief_requests",
                    target_id=str(request.id), detail=relief.label(request)))
    db.commit()
    return relief.view(db, request)


# ── the pool: who takes extra shifts ────────────────────────────────────────

@router.get("/pool")
def pool(warehouse_code: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The site's own staff and whether they take extra shifts (the person's own word; voluntary)."""
    _dispatcher(user)
    code = require_site_scope(db, user, warehouse_code)
    accounts = {u.id: u for u in db.scalars(select(User).where(User.is_active.is_(True))).all()}
    return [{"employee_id": e.id, "name": e.name, "emp_no": e.emp_no, "available": bool(e.relief_available),
             "has_login": bool(e.user_id and e.user_id in accounts)} for e in relief.site_staff(db, code, _today())]


class AvailableIn(BaseModel):
    available: bool


def _set_available(db: Session, employee: Employee, available: bool, user: User, by_self: bool) -> None:
    if bool(employee.relief_available) == available:
        return
    employee.relief_available = available
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="relief_pool", target_table="employees",
                    target_id=str(employee.id), detail=json.dumps({"available": available, "by": "本人" if by_self else "代登记"},
                                                                  ensure_ascii=False)))
    if not available:   # out of the pool: open offers are no longer theirs to answer
        for offer in db.scalars(select(ReliefOffer).where(ReliefOffer.employee_id == employee.id, ReliefOffer.status == "offered")).all():
            offer.status, offer.answered_at = "declined", relief.utcnow()


@router.put("/pool/{employee_id}")
def set_pool(employee_id: int, body: AvailableIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Entered for the person on their word (they can change it on the phone at any time)."""
    _dispatcher(user)
    employee = db.get(Employee, employee_id)
    if employee is None or employee.status != "active":
        raise HTTPException(404, "员工不存在或已停用")
    from backend.routers.clock import employee_site_codes
    visible = site_warehouse_codes(db, user)
    if visible is not None and not (set(visible) & employee_site_codes(db, employee)):
        raise HTTPException(403, "这个人不在你的仓库")
    _set_available(db, employee, body.available, user, by_self=False)
    db.commit()
    return {"employee_id": employee.id, "available": bool(employee.relief_available)}


# ── the worker's phone ──────────────────────────────────────────────────────

def _offer_view(db: Session, offer: ReliefOffer, request: ReliefRequest) -> dict:
    return {"offer_id": offer.id, "status": offer.status, "warehouse_code": request.warehouse_code,
            "work_date": request.work_date.isoformat(), "start": f"{relief.local(request.start_at):%H:%M}",
            "end": f"{relief.local(request.end_at):%H:%M}", "start_at": request.start_at.isoformat() + "Z",
            "end_at": request.end_at.isoformat() + "Z", "hours": round(relief.hours_of(request), 1), "headcount": request.headcount,
            "taken": relief.accepted_count(db, request.id), "note": request.note}


@router.get("/mine")
def my_offers(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Am I in the pool, and the shifts offered to me or accepted by me that are not over."""
    employee = _resolve_employee(user, db)
    now = relief.utcnow()
    rows = db.execute(select(ReliefOffer, ReliefRequest).join(ReliefRequest, ReliefRequest.id == ReliefOffer.request_id).where(
        ReliefOffer.employee_id == employee.id, ReliefOffer.status.in_(["offered", "accepted"]),
        ReliefRequest.status.in_(["open", "filled"]), ReliefRequest.end_at > now).order_by(ReliefRequest.start_at)).all()
    return {"available": bool(employee.relief_available), "offers": [_offer_view(db, offer, request) for offer, request in rows]}


@router.put("/mine")
def set_mine(body: AvailableIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    employee = _resolve_employee(user, db, lock=True)
    _set_available(db, employee, body.available, user, by_self=True)
    db.commit()
    return {"available": bool(employee.relief_available)}


@router.post("/offers/{offer_id}/{action}")
def answer(offer_id: int, action: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if action not in ("accept", "decline", "withdraw"):
        raise HTTPException(404, "Not found")
    employee = _resolve_employee(user, db, lock=True)
    offer = getattr(relief, action)(db, employee, offer_id)
    db.commit()
    request = db.get(ReliefRequest, offer.request_id)
    return _offer_view(db, offer, request)
