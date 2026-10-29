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
from typing import Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.clock import ClockEvent
from backend.models.employee import Employee
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.models.domain import WorkAssignment
from backend.schemas.clock import ClockPunchIn
from backend.services.access import business_date, effective_warehouse_codes, require_permission, scoped_employee_related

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
    last_event = db.scalar(
        select(ClockEvent)
        .where(ClockEvent.employee_id == employee.id, ClockEvent.work_date == now.date())
        .order_by(ClockEvent.id.desc())
    )
    if last_event is None:
        # Night shift: clocked in yesterday evening, clocking out after midnight.
        last_event = _open_previous_day_in(db, employee.id, now)
    shift_date = last_event.work_date if (body.clock_type == "out" and last_event and last_event.clock_type == "in") else now.date()
    expected_type = "out" if last_event and last_event.clock_type == "in" else "in"
    if body.clock_type != expected_type:
        expected_label = "下班" if expected_type == "out" else "上班"
        raise HTTPException(409, f"当前打卡顺序无效，请先进行{expected_label}打卡")
    if body.clock_type == "out" and last_event and last_event.warehouse_code != warehouse.code:
        raise HTTPException(409, "下班打卡仓库必须与本次上班打卡仓库一致，请先在原仓库下班")

    if body.clock_type == "in":
        matching = [row for row in assignments if row.warehouse_code.upper() == warehouse.code.upper()]
        assignment = sorted(matching, key=lambda row: (row.effective_from, row.id), reverse=True)[0] if matching else None
    else:
        assignment = db.get(WorkAssignment, last_event.work_assignment_id) if last_event and last_event.work_assignment_id else None

    event = ClockEvent(
        employee_id=employee.id,
        emp_name=employee.name,
        work_date=shift_date,
        clock_type=body.clock_type,
        clock_time=now.strftime("%H:%M:%S"),
        warehouse_code=warehouse.code,
        work_assignment_id=assignment.id if assignment else None,
        work_package_id=assignment.work_package_id if assignment else None,
        latitude=latitude,
        longitude=longitude,
        accuracy_m=accuracy_m,
        distance_m=distance_m,
        created_at=now.astimezone(timezone.utc).replace(tzinfo=None),
    )
    db.add(event)
    db.commit()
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
