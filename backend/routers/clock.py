"""
Geofenced attendance endpoints.

Employees clock in and out through their normal authenticated account. The
server determines the time and validates the browser-provided position against
the employee's assigned warehouse geofence.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
import math
import secrets as _secrets
from typing import Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.clock import ClockEvent, ClockQrCode
from backend.models.employee import Employee
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.models.domain import WorkAssignment
from backend.schemas.clock import ClockPunchIn
from backend.services.access import (business_date, effective_warehouse_codes, require_permission, require_site_scope, require_team_member,
                                     scoped_employee_related)

router = APIRouter(prefix="/api/v1/clock", tags=["clock"])

EARTH_RADIUS_M = 6_371_000.0
MAX_LOCATION_ACCURACY_M = 200.0
OPERATIONAL_TIMEZONE = ZoneInfo("Europe/Berlin")


def _resolve_employee(user: User, db: Session, *, lock: bool = False) -> Employee:
    """Return the active employee explicitly linked to this authenticated account."""
    stmt = select(Employee).where(Employee.user_id == user.id, Employee.status == "active")
    if lock:
        stmt = stmt.with_for_update()
    employee = db.scalar(stmt)
    if employee is None:
        raise HTTPException(
            status_code=404,
            detail="当前账号未关联在职员工档案，请联系管理员在用户管理中关联员工账号。",
        )
    return employee


def _assigned_warehouse_codes(employee: Employee) -> set[str]:
    codes = {employee.primary_warehouse.upper()} if employee.primary_warehouse else set()
    raw = employee.secondary_warehouses
    if not raw:
        return codes
    try:
        secondary = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        secondary = raw.split(",")
    if isinstance(secondary, list):
        codes.update(
            str(code).strip().upper()
            for code in secondary
            if isinstance(code, (str, int)) and str(code).strip()
        )
    return codes


def _validate_location(body: ClockPunchIn) -> tuple[float, float, float]:
    values = (body.latitude, body.longitude, body.accuracy_m)
    if any(value is None for value in values):
        raise HTTPException(400, "需要获取当前位置后才能打卡")
    latitude, longitude, accuracy_m = (float(value) for value in values)
    if not all(math.isfinite(value) for value in (latitude, longitude, accuracy_m)):
        raise HTTPException(400, "定位数据无效")
    if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
        raise HTTPException(400, "定位坐标超出有效范围")
    if not 0 <= accuracy_m <= MAX_LOCATION_ACCURACY_M:
        raise HTTPException(
            400,
            f"定位精度不足（需不大于 {int(MAX_LOCATION_ACCURACY_M)} 米），请开启高精度定位后重试",
        )
    return latitude, longitude, accuracy_m


def _distance_m(latitude: float, longitude: float, target_latitude: float, target_longitude: float) -> float:
    """Return the great-circle distance between two coordinates in metres."""
    lat1, lon1, lat2, lon2 = map(
        math.radians, (latitude, longitude, target_latitude, target_longitude)
    )
    dlat, dlon = lat2 - lat1, lon2 - lon1
    a = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return EARTH_RADIUS_M * 2 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1 - a)))


def employee_site_codes(db: Session, employee: Employee, work_date: Optional[date] = None) -> set[str]:
    """Sites this person may work at on a day: home warehouses plus the warehouses of their current
    work-package placements (驻场编制). Clocking, roll call, site dispatch, the tablet and badges all
    use this one rule."""
    day = work_date or datetime.now(OPERATIONAL_TIMEZONE).date()
    return _assigned_warehouse_codes(employee) | {a.warehouse_code.upper() for a in _active_assignments(db, employee, day)}


def _active_assignments(db: Session, employee: Employee, work_date: date) -> list[WorkAssignment]:
    return db.scalars(select(WorkAssignment).where(
        WorkAssignment.employee_id == employee.id,
        WorkAssignment.status.in_(("planned", "active")),
        WorkAssignment.effective_from <= work_date,
        (WorkAssignment.effective_until.is_(None) | (WorkAssignment.effective_until >= work_date)),
    )).all()


def _resolve_clock_warehouse(
    db: Session,
    employee: Employee,
    latitude: float,
    longitude: float,
    requested_code: Optional[str] = None,
    work_date: Optional[date] = None,
) -> tuple[Warehouse, float]:
    assigned_codes = _assigned_warehouse_codes(employee)
    assignments = _active_assignments(db, employee, work_date or business_date())
    assignment_codes = {row.warehouse_code.upper() for row in assignments}
    allowed_codes = assigned_codes | assignment_codes
    if requested_code:
        requested_code = requested_code.strip().upper()
        if requested_code not in allowed_codes:
            raise HTTPException(403, "该仓库没有员工当前有效的派工或人员分配")
        allowed_codes = {requested_code}
    if not allowed_codes:
        raise HTTPException(409, "员工未分配打卡仓库，请先维护员工档案")

    warehouses = db.scalars(
        select(Warehouse).where(
            Warehouse.code.in_(allowed_codes),
            Warehouse.status == "active",
        )
    ).all()
    configured = [
        warehouse
        for warehouse in warehouses
        if (
            warehouse.latitude is not None
            and warehouse.longitude is not None
            and math.isfinite(float(warehouse.latitude))
            and math.isfinite(float(warehouse.longitude))
        )
    ]
    if not configured:
        raise HTTPException(409, "所属仓库尚未配置打卡坐标，请联系管理员")

    candidates: list[tuple[Warehouse, float]] = []
    nearest_distance: Optional[float] = None
    for warehouse in configured:
        distance = _distance_m(
            latitude,
            longitude,
            float(warehouse.latitude),
            float(warehouse.longitude),
        )
        nearest_distance = distance if nearest_distance is None else min(nearest_distance, distance)
        if distance <= (warehouse.clock_radius_m or 1000) + 0.01:
            candidates.append((warehouse, distance))

    if not candidates:
        distance_text = f"最近距离 {round(nearest_distance)} 米" if nearest_distance is not None else ""
        raise HTTPException(403, f"当前位置不在已分配仓库的打卡范围内。{distance_text}")
    return min(candidates, key=lambda candidate: candidate[1])


def _event_dict(event: ClockEvent, *, employee: Optional[Employee] = None) -> dict:
    item = {
        "id": event.id,
        "clock_type": event.clock_type,
        "clock_time": event.clock_time,
        "work_date": event.work_date.isoformat(),
        "warehouse_code": event.warehouse_code,
        "accuracy_m": round(event.accuracy_m, 1) if event.accuracy_m is not None else None,
        "distance_m": round(event.distance_m, 1) if event.distance_m is not None else None,
        "created_at": event.created_at.isoformat() if event.created_at else None,
    }
    if employee is not None:
        item.update({"employee_id": employee.id, "emp_no": employee.emp_no, "emp_name": employee.name})
    return item


NIGHT_SHIFT_MAX_HOURS = 16


def _open_previous_day_in(db: Session, employee_id: int, now: datetime) -> Optional["ClockEvent"]:
    """A clock-in from yesterday that has no clock-out yet and is recent enough to be the current night shift."""
    yesterday = now.date() - timedelta(days=1)
    last = db.scalar(
        select(ClockEvent)
        .where(ClockEvent.employee_id == employee_id, ClockEvent.work_date == yesterday)
        .order_by(ClockEvent.id.desc())
    )
    if last is None or last.clock_type != "in":
        return None
    try:
        started = datetime.combine(yesterday, datetime.strptime(str(last.clock_time)[:8], "%H:%M:%S").time(),
                                   tzinfo=now.tzinfo)
    except ValueError:
        return None
    return last if now - started <= timedelta(hours=NIGHT_SHIFT_MAX_HOURS) else None


@router.get("/today")
def today_clocks(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Get today's attendance events for the authenticated employee account."""
    employee = _resolve_employee(user, db)
    now = datetime.now(OPERATIONAL_TIMEZONE)
    events = db.scalars(
        select(ClockEvent)
        .where(ClockEvent.employee_id == employee.id, ClockEvent.work_date == now.date())
        .order_by(ClockEvent.id)
    ).all()
    open_night = _open_previous_day_in(db, employee.id, now) if not events else None
    return [_event_dict(event) for event in ([open_night] if open_night else []) + list(events)]


@router.post("")
def clock_punch(
    body: ClockPunchIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Record an in/out event after validating account linkage, position, and sequence."""
    if body.clock_type not in {"in", "out"}:
        raise HTTPException(400, "打卡类型必须为 in 或 out")
    latitude, longitude, accuracy_m = _validate_location(body)
    employee = _resolve_employee(user, db, lock=True)
    now = datetime.now(OPERATIONAL_TIMEZONE)
    if employee.leave_date and employee.leave_date < now.date() and body.clock_type == "in":
        raise HTTPException(403, "劳动关系已结束，不能再打卡上班")
    assignments = _active_assignments(db, employee, now.date())
    requested_code = body.warehouse_code.strip().upper() if body.warehouse_code else None
    warehouse, distance_m = _resolve_clock_warehouse(db, employee, latitude, longitude, requested_code, now.date())
    return _punch(db, employee, body.clock_type, warehouse, assignments, now,
                  latitude=latitude, longitude=longitude, accuracy_m=accuracy_m, distance_m=distance_m, method="gps")


def _punch(db: Session, employee: Employee, clock_type: str, warehouse: Warehouse, assignments: list, now: datetime, *,
           latitude: Optional[float], longitude: Optional[float], accuracy_m: Optional[float], distance_m: Optional[float],
           method: str, recorded_by: Optional[str] = None) -> dict:
    """Shared by GPS, QR and team-leader clocking: sequence checks, night shifts, assignment link; clocking out ends open work."""
    last_event = db.scalar(
        select(ClockEvent)
        .where(ClockEvent.employee_id == employee.id, ClockEvent.work_date == now.date())
        .order_by(ClockEvent.id.desc())
    )
    if last_event is None:
        # Night shift: clocked in yesterday evening, clocking out after midnight.
        last_event = _open_previous_day_in(db, employee.id, now)
    shift_date = last_event.work_date if (clock_type == "out" and last_event and last_event.clock_type == "in") else now.date()
    expected_type = "out" if last_event and last_event.clock_type == "in" else "in"
    if clock_type != expected_type:
        expected_label = "下班" if expected_type == "out" else "上班"
        raise HTTPException(409, f"当前打卡顺序无效，请先进行{expected_label}打卡")
    if clock_type == "out" and last_event and last_event.warehouse_code != warehouse.code:
        raise HTTPException(409, "下班打卡仓库必须与本次上班打卡仓库一致，请先在原仓库下班")

    if clock_type == "in":
        from backend.services.short_term import check_new_day
        check_new_day(db, employee, shift_date)  # short-term workers: no new day beyond 70 working days
        matching = [row for row in assignments if row.warehouse_code.upper() == warehouse.code.upper()]
        assignment = sorted(matching, key=lambda row: (row.effective_from, row.id), reverse=True)[0] if matching else None
    else:
        assignment = db.get(WorkAssignment, last_event.work_assignment_id) if last_event and last_event.work_assignment_id else None

    event = ClockEvent(
        employee_id=employee.id,
        emp_name=employee.name,
        work_date=shift_date,
        clock_type=clock_type,
        clock_time=now.strftime("%H:%M:%S"),
        warehouse_code=warehouse.code,
        work_assignment_id=assignment.id if assignment else None,
        work_package_id=assignment.work_package_id if assignment else None,
        latitude=latitude,
        longitude=longitude,
        accuracy_m=accuracy_m,
        distance_m=distance_m,
        clock_method=method,
        recorded_by=recorded_by,
        created_at=now.astimezone(timezone.utc).replace(tzinfo=None),
    )
    db.add(event)
    if clock_type == "out":
        from backend.services.work_jobs import end_open_sessions
        end_open_sessions(db, employee.id, "clock_out")
    db.commit()
    from backend.services.live_issues import invalidate
    invalidate()
    db.refresh(event)
    return _event_dict(event)


@router.get("/records")
def list_clock_records(
    date_from: Optional[date] = Query(None),
    date_to: Optional[date] = Query(None),
    warehouse_code: Optional[str] = Query(None),
    employee_id: Optional[int] = Query(None),
    skip: int = Query(0, ge=0),
    limit: int = Query(200, ge=1, le=1000),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """List attendance records within the caller's existing employee data scope."""
    require_permission(user, "employees.read")
    stmt = (
        select(ClockEvent, Employee)
        .join(Employee, Employee.id == ClockEvent.employee_id)
        .order_by(ClockEvent.work_date.desc(), ClockEvent.id.desc())
    )
    stmt = scoped_employee_related(stmt, user, ClockEvent.employee_id, ClockEvent.warehouse_code)
    visible = effective_warehouse_codes(db, user)
    if visible is not None:
        stmt = stmt.where(
            ClockEvent.warehouse_code.in_(visible) if visible else ClockEvent.id == -1
        )
    if date_from:
        stmt = stmt.where(ClockEvent.work_date >= date_from)
    if date_to:
        stmt = stmt.where(ClockEvent.work_date <= date_to)
    if warehouse_code:
        stmt = stmt.where(ClockEvent.warehouse_code == warehouse_code.upper())
    if employee_id:
        stmt = stmt.where(ClockEvent.employee_id == employee_id)
    rows = db.execute(stmt.offset(skip).limit(limit)).all()
    return [_event_dict(event, employee=employee) for event, employee in rows]


# ── fixed site QR codes ──────────────────────────────────────────────────────
# A printed QR at the site entrance opens <app>/clock?qr=<token> on the worker's phone (logged in
# with their own account); confirming clocks them in or out there. If the phone also shares its
# position and the warehouse has coordinates, a position outside the fence is refused.


QR_ADMIN_ROLES = {"admin", "hr", "mgr", "wh", "warehouse_manager", "operations_director", "regional_manager"}


LIVE_QR_SECONDS = 90  # a code shown on the site tablet changes every 30 s and is accepted for 90 s


def _live_sig(base: str, ts: int) -> str:
    import hashlib
    import hmac
    import backend.config as cfg
    return hmac.new(("live-qr:" + cfg.JWT_SECRET).encode(), f"{base}.{ts}".encode(), hashlib.sha256).hexdigest()[:16]


def live_qr_token(base: str) -> str:
    ts = int(datetime.now(timezone.utc).timestamp())
    return f"{base}.{ts}.{_live_sig(base, ts)}"


def _qr(db: Session, token: str) -> ClockQrCode:
    token = (token or "").strip()
    if token.count(".") == 2:
        # changing code from the site tablet: a photo of it forwarded to someone at home is useless
        import hmac
        base, ts, sig = token.split(".")
        if not ts.isdigit() or not hmac.compare_digest(sig, _live_sig(base, int(ts))):
            raise HTTPException(404, "二维码无效，请扫现场平板上的码")
        if abs(datetime.now(timezone.utc).timestamp() - int(ts)) > LIVE_QR_SECONDS:
            raise HTTPException(410, "二维码已过期，请重新扫现场平板上的码")
        token = base
    row = db.scalar(select(ClockQrCode).where(ClockQrCode.token == token, ClockQrCode.active.is_(True)))
    if row is None:
        raise HTTPException(404, "二维码无效或已停用，请联系驻仓经理")
    return row


def _next_type(db: Session, employee: Employee, now: datetime) -> str:
    last = db.scalar(select(ClockEvent).where(ClockEvent.employee_id == employee.id, ClockEvent.work_date == now.date())
                     .order_by(ClockEvent.id.desc())) or _open_previous_day_in(db, employee.id, now)
    return "out" if last and last.clock_type == "in" else "in"


@router.get("/qr/{token}")
def qr_info(token: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """What scanning this code will do for the signed-in worker (shown before they confirm)."""
    code = _qr(db, token)
    employee = _resolve_employee(user, db)
    warehouse = db.scalar(select(Warehouse).where(Warehouse.code == code.warehouse_code))
    return {"warehouse_code": code.warehouse_code, "warehouse_name": warehouse.name if warehouse else code.warehouse_code,
            "label": code.label, "next": _next_type(db, employee, datetime.now(OPERATIONAL_TIMEZONE)),
            "employee": employee.name}


class QrPunchIn(BaseModel):
    token: str = Field(min_length=8, max_length=80)
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    accuracy_m: Optional[float] = None


@router.post("/qr")
def qr_punch(body: QrPunchIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    code = _qr(db, body.token)
    employee = _resolve_employee(user, db, lock=True)
    now = datetime.now(OPERATIONAL_TIMEZONE)
    clock_type = _next_type(db, employee, now)
    if employee.leave_date and employee.leave_date < now.date() and clock_type == "in":
        raise HTTPException(403, "劳动关系已结束，不能再打卡上班")
    warehouse = db.scalar(select(Warehouse).where(Warehouse.code == code.warehouse_code, Warehouse.status == "active"))
    if warehouse is None:
        raise HTTPException(409, "该仓库已停用")
    assignments = _active_assignments(db, employee, now.date())
    allowed = _assigned_warehouse_codes(employee) | {a.warehouse_code.upper() for a in assignments}
    if warehouse.code.upper() not in allowed:
        raise HTTPException(403, f"你没有被分配到 {warehouse.code}，不能在这里打卡")
    latitude = longitude = accuracy_m = distance_m = None
    method = "qr"
    if body.latitude is not None and body.longitude is not None:
        latitude, longitude = float(body.latitude), float(body.longitude)
        accuracy_m = float(body.accuracy_m) if body.accuracy_m is not None else None
        if warehouse.latitude is not None and warehouse.longitude is not None:
            distance_m = _distance_m(latitude, longitude, float(warehouse.latitude), float(warehouse.longitude))
            slack = (warehouse.clock_radius_m or 1000) + min(accuracy_m or 0, MAX_LOCATION_ACCURACY_M)
            if distance_m > slack:
                raise HTTPException(403, f"当前位置距离 {warehouse.code} 约 {round(distance_m)} 米，不在打卡范围内")
            method = "qr_gps"
    result = _punch(db, employee, clock_type, warehouse, assignments, now, latitude=latitude, longitude=longitude,
                    accuracy_m=accuracy_m, distance_m=distance_m, method=method)
    return {**result, "warehouse_name": warehouse.name}


class QrCodeIn(BaseModel):
    warehouse_code: str = Field(min_length=1, max_length=10)
    label: str = Field(default="", max_length=80)


def _qr_admin(user: User) -> None:
    if user.role not in QR_ADMIN_ROLES:
        raise HTTPException(403, "只有驻仓经理及授权管理人员可以管理打卡二维码")


@router.get("/qr-codes")
def list_qr_codes(warehouse_code: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _qr_admin(user)
    code = require_site_scope(db, user, warehouse_code)
    rows = db.scalars(select(ClockQrCode).where(ClockQrCode.warehouse_code == code).order_by(ClockQrCode.id.desc())).all()
    return [{"id": r.id, "warehouse_code": r.warehouse_code, "label": r.label, "active": r.active, "token": r.token,
             "created_by": r.created_by, "created_at": r.created_at.isoformat() if r.created_at else None} for r in rows]


@router.post("/qr-codes", status_code=201)
def create_qr_code(body: QrCodeIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _qr_admin(user)
    code = require_site_scope(db, user, body.warehouse_code)
    row = ClockQrCode(warehouse_code=code, label=body.label.strip() or "入口", token=_secrets.token_urlsafe(18),
                      created_by=user.display_name or user.username)
    db.add(row)
    db.commit()
    return {"id": row.id, "warehouse_code": row.warehouse_code, "label": row.label, "active": True, "token": row.token}


@router.post("/qr-codes/{qr_id}/deactivate")
def deactivate_qr_code(qr_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """A code that was photographed or replaced stops working at once; print a new one."""
    _qr_admin(user)
    row = db.get(ClockQrCode, qr_id)
    if row is None:
        raise HTTPException(404, "二维码不存在")
    require_site_scope(db, user, row.warehouse_code)
    row.active = False
    db.commit()
    return {"ok": True}


@router.get("/qr-codes/{qr_id}/png")
def qr_code_png(qr_id: int, request: Request, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    import io
    import qrcode
    _qr_admin(user)
    row = db.get(ClockQrCode, qr_id)
    if row is None:
        raise HTTPException(404, "二维码不存在")
    require_site_scope(db, user, row.warehouse_code)
    origin = request.headers.get("origin") or str(request.base_url).rstrip("/")
    img = qrcode.make(f"{origin}/clock?qr={row.token}", box_size=12, border=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return Response(buf.getvalue(), media_type="image/png")


# ── team leader roll call ────────────────────────────────────────────────────
# Workers without a phone (or without data) are clocked in / out by their team leader on site.
# The record names who entered it; the worker sees it in their working-time statement and can dispute it.

ROLL_CALL_ROLES = {"admin", "hr", "mgr", "wh", "warehouse_manager", "team_leader", "operations_director", "regional_manager"}
ROLL_CALL_BACKDATE_HOURS = 3


class RollCallIn(BaseModel):
    warehouse_code: str = Field(min_length=1, max_length=10)
    employee_ids: list[int] = Field(min_length=1, max_length=200)
    clock_type: str = Field(pattern=r"^(in|out)$")
    at: Optional[str] = Field(default=None, pattern=r"^\d{2}:\d{2}$")  # warehouse local time today; empty = now


@router.post("/roll-call")
def roll_call(body: RollCallIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Team leader clocks a group in or out. Each worker is checked on their own; the result lists who failed and why."""
    if user.role not in ROLL_CALL_ROLES:
        raise HTTPException(403, "只有组长、驻仓经理及授权管理人员可以代为打卡")
    code = require_site_scope(db, user, body.warehouse_code)
    warehouse = db.scalar(select(Warehouse).where(Warehouse.code == code, Warehouse.status == "active"))
    if warehouse is None:
        raise HTTPException(409, "该仓库已停用")
    real_now = datetime.now(OPERATIONAL_TIMEZONE)
    when = real_now
    if body.at:
        hh, mm = (int(x) for x in body.at.split(":"))
        when = real_now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if when > real_now + timedelta(minutes=5) or real_now - when > timedelta(hours=ROLL_CALL_BACKDATE_HOURS):
            raise HTTPException(400, f"代打卡时间只能是现在或 {ROLL_CALL_BACKDATE_HOURS} 小时内")
    require_team_member(db, user, body.employee_ids)
    actor = user.display_name or user.username
    done, failed = [], []
    for employee_id in dict.fromkeys(body.employee_ids):
        employee = db.scalar(select(Employee).where(Employee.id == employee_id, Employee.status == "active").with_for_update())
        if employee is None:
            failed.append({"employee_id": employee_id, "error": "员工不存在或已停用"})
            continue
        assignments = _active_assignments(db, employee, when.date())
        allowed = _assigned_warehouse_codes(employee) | {a.warehouse_code.upper() for a in assignments}
        if code not in allowed:
            failed.append({"employee_id": employee_id, "name": employee.name, "error": f"未分配到 {code}"})
            continue
        try:
            event = _punch(db, employee, body.clock_type, warehouse, assignments, when, latitude=None, longitude=None,
                           accuracy_m=None, distance_m=None, method="leader", recorded_by=actor)
            done.append({"employee_id": employee_id, "name": employee.name, "clock_time": event["clock_time"]})
        except HTTPException as exc:
            db.rollback()
            failed.append({"employee_id": employee_id, "name": employee.name, "error": exc.detail})
    return {"clock_type": body.clock_type, "done": done, "failed": failed}


# ── site tablet (现场平板) ────────────────────────────────────────────────────
# A tablet at the warehouse shows a changing clock-in code for phones and takes badge scans from
# workers without a phone. It runs under a site account (warehouse / team leader roles).


def _kiosk_code(db: Session, user: User, warehouse_code: str) -> ClockQrCode:
    if user.role not in ROLL_CALL_ROLES:
        raise HTTPException(403, "现场平板需要用驻仓经理、组长或仓库账号登录")
    code = require_site_scope(db, user, warehouse_code)
    row = db.scalar(select(ClockQrCode).where(ClockQrCode.warehouse_code == code, ClockQrCode.label == "现场平板",
                                             ClockQrCode.active.is_(True)))
    if row is None:
        row = ClockQrCode(warehouse_code=code, label="现场平板", token=_secrets.token_urlsafe(18),
                          created_by=user.display_name or user.username)
        db.add(row)
        db.commit()
    return row


@router.get("/kiosk/qr")
def kiosk_qr(warehouse_code: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The code the tablet shows right now; the tablet asks again every 30 seconds."""
    row = _kiosk_code(db, user, warehouse_code)
    return {"warehouse_code": row.warehouse_code, "token": live_qr_token(row.token), "refresh_seconds": 30}


@router.get("/kiosk/qr.png")
def kiosk_qr_png(warehouse_code: str, request: Request, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The tablet's current code as an image: phones scan it with the camera and land on /clock."""
    import io
    import qrcode
    row = _kiosk_code(db, user, warehouse_code)
    origin = request.headers.get("origin") or str(request.base_url).rstrip("/")
    img = qrcode.make(f"{origin}/clock?qr={live_qr_token(row.token)}", box_size=10, border=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return Response(buf.getvalue(), media_type="image/png", headers={"Cache-Control": "no-store"})


class KioskBadgeIn(BaseModel):
    warehouse_code: str = Field(min_length=1, max_length=10)
    badge: str = Field(min_length=1, max_length=60)


def kiosk_employee(db: Session, badge: str) -> Employee:
    """Only an issued badge counts (see routers/badges.py); a typed employee number is refused."""
    from backend.routers.badges import employee_by_badge
    return employee_by_badge(db, badge)


@router.post("/kiosk/badge")
def kiosk_badge(body: KioskBadgeIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Badge scan at the tablet: clocks in, or out if already in. Recorded as 平板打卡 by the site account."""
    code = _kiosk_code(db, user, body.warehouse_code).warehouse_code
    warehouse = db.scalar(select(Warehouse).where(Warehouse.code == code, Warehouse.status == "active"))
    if warehouse is None:
        raise HTTPException(409, "该仓库已停用")
    employee = kiosk_employee(db, body.badge)
    require_team_member(db, user, [employee.id])
    employee = db.scalar(select(Employee).where(Employee.id == employee.id).with_for_update())
    now = datetime.now(OPERATIONAL_TIMEZONE)
    assignments = _active_assignments(db, employee, now.date())
    allowed = _assigned_warehouse_codes(employee) | {a.warehouse_code.upper() for a in assignments}
    if code not in allowed:
        raise HTTPException(403, f"{employee.name} 没有被分配到 {code}")
    clock_type = _next_type(db, employee, now)
    if employee.leave_date and employee.leave_date < now.date() and clock_type == "in":
        raise HTTPException(403, "劳动关系已结束，不能再打卡上班")
    event = _punch(db, employee, clock_type, warehouse, assignments, now, latitude=None, longitude=None,
                   accuracy_m=None, distance_m=None, method="kiosk", recorded_by=f"现场平板 · {user.display_name or user.username}")
    return {"employee_id": employee.id, "name": employee.name, "emp_no": employee.emp_no, "clock_type": clock_type,
            "clock_time": event["clock_time"]}
