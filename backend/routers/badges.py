"""工牌: printed cards for workers, scanned at the site tablet (clock in / out, join a job).

The QR on a card carries a random code, not the employee number: a number can be guessed or typed
for a colleague, a card has to be held. Issuing a new card (lost, damaged) replaces the code, so
the old card stops working at once. When the employment ends the card is voided (code cleared, badge_voided_at set:
services/terminations.end_employment), so a re-hire never brings an old card back; a re-hired person gets a new card.
A worker can also show the same badge on their phone (我的工牌)."""
from __future__ import annotations

import base64
import secrets
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.audit_log import AuditLog
from backend.models.employee import Employee
from backend.models.user import User
from backend.routers.clock import _resolve_employee, employee_site_codes
from backend.services.access import require_site_scope, require_team_member, site_warehouse_codes, team_leader_scope

router = APIRouter(prefix="/api/v1/badges", tags=["badges"])

BADGE_ROLES = {"admin", "hr", "mgr", "wh", "warehouse_manager", "team_leader", "operations_director", "regional_manager"}
PREFIX = "SYB:"  # what the QR says: SYB:<code>; the code is also printed for typing


def new_code(db: Session) -> str:
    """10 characters from an alphabet without look-alikes, shown as XXXXX-XXXXX."""
    while True:
        raw = base64.b32encode(secrets.token_bytes(10)).decode().translate(str.maketrans("0O1I", "WXYZ"))[:10]
        code = f"{raw[:5]}-{raw[5:]}"
        if not db.scalar(select(Employee.id).where(Employee.badge_code == code)):
            return code


def normalize(scanned: str) -> str:
    """Accepts the QR text (SYB:…), a URL ending in it, or the printed code typed with or without the dash."""
    text = (scanned or "").strip().rsplit("/", 1)[-1].rsplit("=", 1)[-1].strip().upper()
    if text.startswith(PREFIX):
        text = text[len(PREFIX):]
    text = text.replace(" ", "").replace("-", "")
    return f"{text[:5]}-{text[5:]}" if len(text) == 10 else text


def employee_by_badge(db: Session, scanned: str) -> Employee:
    code = normalize(scanned)
    employee = db.scalar(select(Employee).where(Employee.badge_code == code, Employee.status == "active")) if code else None
    if employee is None:
        typed = (scanned or "").strip().upper()
        if typed and db.scalar(select(Employee.id).where(func.upper(Employee.emp_no).in_([typed, code, code.replace("-", "")]))):
            raise HTTPException(404, "这是工号，不是工牌。请扫工牌上的二维码；没带工牌请找组长点名")
        raise HTTPException(404, "工牌无效（可能已补发新卡或已离职），请找组长")
    return employee


def _staff(user: User) -> None:
    if user.role not in BADGE_ROLES:
        raise HTTPException(403, "只有驻仓经理、组长、人事及授权管理人员可以管理工牌")


def _in_scope(db: Session, user: User, employee: Employee) -> None:
    visible = site_warehouse_codes(db, user)
    if visible is not None and not (employee_site_codes(db, employee) & set(visible)):
        raise HTTPException(403, f"{employee.name} 不在你负责的仓库")
    require_team_member(db, user, [employee.id])


def card(e: Employee) -> dict:
    import io
    import qrcode
    import qrcode.image.svg
    buf = io.BytesIO()
    qrcode.make(PREFIX + e.badge_code, image_factory=qrcode.image.svg.SvgPathImage, border=1,
                error_correction=qrcode.constants.ERROR_CORRECT_M).save(buf)
    return {"employee_id": e.id, "name": e.name, "emp_no": e.emp_no, "warehouse_code": e.primary_warehouse,
            "badge_code": e.badge_code, "badge_seq": e.badge_seq or 1, "qr_svg": buf.getvalue().decode(),
            "issued_at": e.badge_issued_at.isoformat() if e.badge_issued_at else None}


def _issue(db: Session, e: Employee) -> None:
    e.badge_code = new_code(db)
    e.badge_issued_at = datetime.utcnow()
    e.badge_seq = (e.badge_seq or 0) + 1
    e.badge_voided_at = None   # a new card (e.g. after a re-hire): the voiding of the old one is in the audit log


@router.get("")
def badge_list(warehouse_code: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Who at this site has a badge (and which card number), who still needs one."""
    _staff(user)
    code = require_site_scope(db, user, warehouse_code)
    scope = team_leader_scope(db, user)
    rows = [e for e in db.scalars(select(Employee).where(Employee.status == "active").order_by(Employee.name)).all()
            if code in employee_site_codes(db, e) and (scope is None or e.id in scope["employee_ids"])]
    return [{"employee_id": e.id, "name": e.name, "emp_no": e.emp_no, "has_badge": bool(e.badge_code),
             "badge_seq": e.badge_seq, "issued_at": e.badge_issued_at.isoformat() if e.badge_issued_at else None} for e in rows]


class CardsIn(BaseModel):
    employee_ids: list[int] = Field(min_length=1, max_length=300)
    reissue: bool = False  # True: new code for everyone listed — their current cards stop working


@router.post("/cards")
def print_cards(body: CardsIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Cards to print. People without a badge get one; reissue=True replaces existing cards (lost / damaged)."""
    _staff(user)
    out = []
    for e in db.scalars(select(Employee).where(Employee.id.in_(body.employee_ids), Employee.status == "active")).all():
        _in_scope(db, user, e)
        if not e.badge_code or body.reissue:
            replaced = bool(e.badge_code)
            _issue(db, e)
            db.add(AuditLog(username=user.username, user_display=user.display_name, action="badge_reissued" if replaced else "badge_issued",
                            target_table="employees", target_id=str(e.id), detail=f"{e.emp_no} {e.name} 第 {e.badge_seq} 张工牌"))
        out.append(e)
    db.commit()
    return [card(e) for e in out]


@router.post("/{employee_id}/revoke")
def revoke(employee_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Lost card and no new one yet: the old card stops working now."""
    _staff(user)
    e = db.get(Employee, employee_id)
    if e is None:
        raise HTTPException(404, "员工不存在")
    _in_scope(db, user, e)
    if e.badge_code:
        e.badge_code = None
        e.badge_voided_at = datetime.utcnow()
        db.add(AuditLog(username=user.username, user_display=user.display_name, action="badge_revoked",
                        target_table="employees", target_id=str(e.id), detail=f"{e.emp_no} {e.name} 第 {e.badge_seq} 张工牌作废"))
        db.commit()
    return {"ok": True}


@router.get("/me")
def my_badge(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The worker's own badge on the phone (scan the screen at the tablet when the card is not at hand)."""
    e = _resolve_employee(user, db)
    if not e.badge_code:
        _issue(db, e)
        db.commit()
    return card(e)


@router.get("/resolve")
def resolve(warehouse_code: str, badge: str = Query(min_length=1, max_length=80), user: User = Depends(get_current_user),
            db: Session = Depends(get_db)):
    """Site tablet: whose badge is this, and are they at work here today."""
    _staff(user)
    code = require_site_scope(db, user, warehouse_code)
    e = employee_by_badge(db, badge)
    require_team_member(db, user, [e.id])
    if code not in employee_site_codes(db, e):
        raise HTTPException(403, f"{e.name} 没有被分配到 {code}")
    from backend.routers.work_jobs import _on_site
    clock = _on_site(db, e)
    return {"id": e.id, "name": e.name, "emp_no": e.emp_no, "on_site": bool(clock and clock.warehouse_code == code)}
