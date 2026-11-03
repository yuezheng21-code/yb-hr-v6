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
from typing import Literal, Optional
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
    shift_date: Optional[date] = None,
) -> tuple[Warehouse, float]:
    """shift_date: for a clock-out, the work day of the clock-in it closes — its placements count too (people-3)."""
    assigned_codes = _assigned_warehouse_codes(employee)
    assignments = _active_assignments(db, employee, work_date or business_date())
    assignment_codes = {row.warehouse_code.upper() for row in assignments}
    if shift_date is not None and shift_date != (work_date or business_date()):
        assignment_codes |= {row.warehouse_code.upper() for row in _active_assignments(db, employee, shift_date)}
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
    rows = [_event_dict(event) for event in ([open_night] if open_night else []) + list(events)]
    hours = _hours_open(open_night, now) if open_night is not None else None
    if hours is not None and hours > OPEN_SHIFT_CHOICE_HOURS:
        # 0.13 / people-4: open longer than 10 h — the phone shows both buttons 「昨天的班下班 / 今天上班」 (no automatic
        # clock-out); 「今天上班」 is a plain 上班 (clock_punch takes it as today's clock-in + a correction task)
        need = OpenShiftChoiceNeeded(open_night, hours).detail()
        rows[0].update(open_shift_choice=True, hours_open=round(hours, 1), choices=need["choices"], message=need["message"])
    return rows


@router.post("")
def clock_punch(
    body: ClockPunchIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Record an in/out event after validating account linkage, position, and sequence.
    0.13 / people-4: a 上班 while the last clock-in before today has been open more than OPEN_SHIFT_CHOICE_HOURS is
    「今天上班」 — today's clock-in, the open one left behind with a 「漏打下班卡」 correction task (as on the tablet)."""
    return gps_punch(db, user, body, datetime.now(OPERATIONAL_TIMEZONE))


def gps_punch(db: Session, user: User, body: ClockPunchIn, now: datetime) -> dict:
    if body.clock_type not in {"in", "out"}:
        raise HTTPException(400, "打卡类型必须为 in 或 out")
    latitude, longitude, accuracy_m = _validate_location(body)
    employee = _resolve_employee(user, db, lock=True)
    if employee.leave_date and employee.leave_date < now.date() and body.clock_type == "in":
        raise HTTPException(403, "劳动关系已结束，不能再打卡上班")
    stale = _open_shift_left_behind(db, employee, now) if body.clock_type == "in" else None
    assignments = _active_assignments(db, employee, now.date())
    requested_code = body.warehouse_code.strip().upper() if body.warehouse_code else None
    closing = _clock_in_to_close(db, employee.id, now) if body.clock_type == "out" else None
    warehouse, distance_m = _resolve_clock_warehouse(db, employee, latitude, longitude, requested_code, now.date(),
                                                     shift_date=closing.work_date if closing is not None else None)
    result = _punch(db, employee, body.clock_type, warehouse, assignments, now, latitude=latitude, longitude=longitude,
                    accuracy_m=accuracy_m, distance_m=distance_m, method="gps", new_shift=stale is not None)
    if stale is not None:
        _missing_clock_out_task(db, employee, stale, now, "手机定位打卡")
        db.commit()
        result["missing_clock_out"] = _open_shift_dict(stale, _hours_open(stale, now) or 0)
    return result


def _clock_in_to_close(db: Session, employee_id: int, now: datetime) -> Optional[ClockEvent]:
    """The clock-in a clock-out now would close (the rule of _punch): today's last event when it is a clock-in, else
    yesterday's open clock-in of a night shift (at most NIGHT_SHIFT_MAX_HOURS old)."""
    last = db.scalar(select(ClockEvent).where(ClockEvent.employee_id == employee_id, ClockEvent.work_date == now.date())
                     .order_by(ClockEvent.id.desc()))
    if last is not None:
        return last if last.clock_type == "in" else None
    return _open_previous_day_in(db, employee_id, now)


def _clock_site_codes(db: Session, employee: Employee, now: datetime, clock_type: str,
                      assignments: Optional[list] = None) -> set[str]:
    """Where this person may clock now: home warehouses + the placements valid today. A clock-out also where the
    clock-in it closes was allowed — the placements of that clock-in's work day (people-3: a night shift whose placement
    ends on its start day is clocked out the next morning). That the clock-out warehouse is the clock-in's warehouse
    stays a check of _punch."""
    if assignments is None:
        assignments = _active_assignments(db, employee, now.date())
    codes = _assigned_warehouse_codes(employee) | {a.warehouse_code.upper() for a in assignments}
    if clock_type == "out":
        closing = _clock_in_to_close(db, employee.id, now)
        if closing is not None and closing.work_date != now.date():
            codes |= {a.warehouse_code.upper() for a in _active_assignments(db, employee, closing.work_date)}
    return codes


def _open_shift_left_behind(db: Session, employee: Employee, now: datetime) -> Optional[ClockEvent]:
    """people-4 — 0.13 for the entries where 上班 / 下班 is picked by hand (GPS button, team-leader roll call): a 上班 while
    the last clock-in before today has been open more than OPEN_SHIFT_CHOICE_HOURS is 「今天上班」; returns that open
    clock-in (it gets a 「漏打下班卡」 task). Open ≤ 10 h: None — a night shift is closed with 下班 first, as before."""
    open_shift = _open_shift_before_today(db, employee.id, now)
    if open_shift is None:
        return None
    event, hours = open_shift
    return event if hours > OPEN_SHIFT_CHOICE_HOURS else None


def _punch(db: Session, employee: Employee, clock_type: str, warehouse: Warehouse, assignments: list, now: datetime, *,
           latitude: Optional[float], longitude: Optional[float], accuracy_m: Optional[float], distance_m: Optional[float],
           method: str, recorded_by: Optional[str] = None, new_shift: bool = False) -> dict:
    """Shared by GPS, QR and team-leader clocking: sequence checks, night shifts, assignment link; clocking out ends open work.
    new_shift: the person chose 「今天上班」 over an open clock-in of yesterday (0.13) — it is not taken for the night shift."""
    last_event = db.scalar(
        select(ClockEvent)
        .where(ClockEvent.employee_id == employee.id, ClockEvent.work_date == now.date())
        .order_by(ClockEvent.id.desc())
    )
    if last_event is None and not new_shift:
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
    if clock_type == "in":
        _supplier_punch_alert(db, employee, event, now)   # 0.17 (a): recorded, never refused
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


# ── open shift from an earlier day (实施总计划 0.13, A:R3, G08) ──────────────────────────────────────────────────────
# The first scan in the morning is no longer taken for yesterday's clock-out just because yesterday's clock-in has no
# clock-out yet. For the scans whose type the system decides (tablet badge, site QR):
#   open ≤ OPEN_SHIFT_CHOICE_HOURS        → the scan closes it (a night shift ends after midnight, as before)
#   open > OPEN_SHIFT_CHOICE_HOURS … ≤ 16 h → the person chooses: 「昨天的班下班」 or 「今天上班」
#   open > NIGHT_SHIFT_MAX_HOURS (16 h)    → today's clock-in
# Whenever today's clock-in leaves the open clock-in behind, the site leads get a 「漏打下班卡」 correction task for it.
# With a roster (plan 1.3) the 10 h become 「end of the rostered shift + 2 h」.
OPEN_SHIFT_CHOICE_HOURS = 10
CLOSE_PREVIOUS, START_TODAY = "close_previous", "start_today"
OPEN_SHIFT_CHOICES = {CLOSE_PREVIOUS: "昨天的班下班", START_TODAY: "今天上班"}


def _open_shift_before_today(db: Session, employee_id: int, now: datetime) -> Optional[tuple[ClockEvent, float]]:
    """(clock-in, hours open) when the person has no clock event today yet and their last one before today is a
    clock-in without clock-out; else None."""
    if db.scalar(select(ClockEvent.id).where(ClockEvent.employee_id == employee_id, ClockEvent.work_date == now.date()).limit(1)):
        return None
    last = db.scalar(select(ClockEvent).where(ClockEvent.employee_id == employee_id, ClockEvent.work_date < now.date())
                     .order_by(ClockEvent.work_date.desc(), ClockEvent.id.desc()).limit(1))
    if last is None or last.clock_type != "in":
        return None
    hours = _hours_open(last, now)
    return (last, hours) if hours is not None else None


def _hours_open(event: ClockEvent, now: datetime) -> Optional[float]:
    try:
        started = datetime.combine(event.work_date, datetime.strptime(str(event.clock_time)[:8], "%H:%M:%S").time(),
                                   tzinfo=now.tzinfo)
    except ValueError:
        return None
    return (now - started).total_seconds() / 3600


def _open_shift_dict(event: ClockEvent, hours: float) -> dict:
    return {"clock_event_id": event.id, "work_date": event.work_date.isoformat(), "clock_time": str(event.clock_time)[:5],
            "warehouse_code": event.warehouse_code, "hours_open": round(hours, 1)}


class OpenShiftChoiceNeeded(Exception):
    def __init__(self, event: ClockEvent, hours: float):
        super().__init__("open shift")
        self.event, self.hours = event, hours

    def detail(self) -> dict:
        return {"code": "open_shift_choice", "open_shift": _open_shift_dict(self.event, self.hours),
                "choices": [{"value": k, "label": v} for k, v in OPEN_SHIFT_CHOICES.items()],
                "message": f"上一班（{self.event.work_date:%m-%d} {str(self.event.clock_time)[:5]} 上班）已经 "
                           f"{self.hours:.0f} 小时没有下班打卡：请选「昨天的班下班」或「今天上班」"}


def _auto_clock_type(db: Session, employee: Employee, now: datetime, choice: Optional[str] = None
                     ) -> tuple[str, Optional[ClockEvent]]:
    """(clock type, open clock-in left behind) for a scan whose type the system decides (tablet badge, site QR).
    Raises OpenShiftChoiceNeeded when the person has to choose (see above); a choice not needed is ignored."""
    open_shift = _open_shift_before_today(db, employee.id, now)
    if open_shift is None:
        return _next_type(db, employee, now), None
    event, hours = open_shift
    if hours > NIGHT_SHIFT_MAX_HOURS:
        return "in", event
    if hours <= OPEN_SHIFT_CHOICE_HOURS:
        return "out", None
    if choice == CLOSE_PREVIOUS:
        return "out", None
    if choice == START_TODAY:
        return "in", event
    raise OpenShiftChoiceNeeded(event, hours)


def _missing_clock_out_task(db: Session, employee: Employee, stale: ClockEvent, now: datetime, by: str) -> None:
    """One 「漏打下班卡」 correction task per open clock-in left behind, to the site leads of its warehouse (warehouse
    managers, the team leaders of the person), HR when there are none. Plan 1.2 replaces it with a ClockCorrection."""
    from backend.models.audit_log import AuditLog
    from backend.models.message import SystemMessage
    from backend.models.work_job import LiveIssue
    from backend.services.live_issues import site_leads
    marker = f"#{stale.id}"
    head = f"{MISSING_CLOCK_OUT_TASK}：{employee.name} {stale.work_date:%m-%d} {str(stale.clock_time)[:5]} 上班 "
    subject = head[:200 - len(marker)] + marker   # the marker always stays (escalate_missing_clock_out_tasks reads it)
    if db.scalar(select(SystemMessage.id).where(SystemMessage.subject == subject).limit(1)):
        return
    body = (f"{employee.name}（{employee.emp_no}）{stale.work_date:%Y-%m-%d} {str(stale.clock_time)[:5]} 在 {stale.warehouse_code or '—'} "
            f"上班后没有下班打卡。{now:%m-%d %H:%M} 已按「今天上班」记录新的一班（{by}），那一班仍然没有下班时间。"
            f"请和本人核对实际下班时间，在「工时」里补录或更正（填原因；本人可以提异议）。没有更正之前，这一班不会生成工时。")
    leads = site_leads(db, LiveIssue(warehouse_code=stale.warehouse_code, employee_id=employee.id, job_id=None))
    if leads:
        for u in leads:
            db.add(SystemMessage(sender="system", sender_display="打卡", recipient=u.username, subject=subject, body=body,
                                 msg_type="task", priority="high"))
    else:
        db.add(SystemMessage(sender="system", sender_display="打卡", recipient_role="hr", subject=subject, body=body,
                             msg_type="task", priority="high"))
    db.add(AuditLog(username="system", user_display=by, action="clock_missing_clock_out_task", target_table="clock_events",
                    target_id=str(stale.id), detail=f"{employee.emp_no} {employee.name}：{stale.work_date} {stale.clock_time} 上班未下班，"
                                                     f"{now:%Y-%m-%d %H:%M} 记今天上班"))


# ── escalation of the 「漏打下班卡」 task (people-5; until plan 1.2's ClockCorrection replaces the message) ─────────────
# A shift without clock-out produces no timesheet until someone corrects it (services/clock_drafts), so it is not paid.
# A task the site leads leave alone for MISSING_CLOCK_OUT_ESCALATE_HOURS goes to HR, once per open clock-in. The task
# counts as answered as soon as the shift has a clock-out (after the clock-in, same work day) or the day has a timesheet
# that is not rejected (hours entered by hand). Payroll sees the same shifts in its pre-close list (services/open_shifts).
MISSING_CLOCK_OUT_TASK = "[更正任务] 漏打下班卡"
MISSING_CLOCK_OUT_ESCALATION = "[升级 HR] 漏打下班卡"
MISSING_CLOCK_OUT_ESCALATE_HOURS = 48
MISSING_CLOCK_OUT_LOOKBACK_DAYS = 62   # tasks older than this are left to the payroll pre-close list


def _marker_id(subject: Optional[str]) -> Optional[int]:
    import re
    m = re.search(r"#(\d+)$", subject or "")
    return int(m.group(1)) if m else None


def missing_clock_out_still_open(db: Session, stale: ClockEvent) -> bool:
    """Is this clock-in still without clock-out and without hours entered for its day?"""
    from backend.models.timesheet import Timesheet
    following = db.scalar(select(ClockEvent).where(
        ClockEvent.employee_id == stale.employee_id, ClockEvent.work_date == stale.work_date, ClockEvent.id > stale.id)
        .order_by(ClockEvent.id).limit(1))
    if following is not None and following.clock_type == "out":
        return False
    return db.scalar(select(Timesheet.id).where(
        Timesheet.employee_id == stale.employee_id, Timesheet.work_date == stale.work_date,
        Timesheet.approval_status != "rejected").limit(1)) is None


def escalate_missing_clock_out_tasks(db: Session, now: Optional[datetime] = None) -> int:
    """Hourly job (services/terminations._run_due_jobs): every 「漏打下班卡」 task older than 48 h whose shift is still
    open goes to HR as an urgent task, once (the escalation subject carries the same #<clock_event_id>). Returns the
    number of escalations."""
    from sqlalchemy import func
    from backend.models.audit_log import AuditLog
    from backend.models.message import SystemMessage

    now_utc = (now.astimezone(timezone.utc).replace(tzinfo=None) if now is not None else datetime.utcnow())
    due = db.execute(select(SystemMessage.subject, func.min(SystemMessage.created_at)).where(
        SystemMessage.msg_type == "task", SystemMessage.subject.like(MISSING_CLOCK_OUT_TASK + "%"),
        SystemMessage.created_at <= now_utc - timedelta(hours=MISSING_CLOCK_OUT_ESCALATE_HOURS),
        SystemMessage.created_at >= now_utc - timedelta(days=MISSING_CLOCK_OUT_LOOKBACK_DAYS),
    ).group_by(SystemMessage.subject)).all()
    if not due:
        return 0
    escalated = {_marker_id(s) for s in db.scalars(select(SystemMessage.subject).where(
        SystemMessage.subject.like(MISSING_CLOCK_OUT_ESCALATION + "%"))).all()}
    sent = 0
    for subject, first_sent in due:
        event_id = _marker_id(subject)
        if event_id is None or event_id in escalated:
            continue
        stale = db.get(ClockEvent, event_id)
        if stale is None or stale.clock_type != "in" or not missing_clock_out_still_open(db, stale):
            continue
        employee = db.get(Employee, stale.employee_id)
        name, emp_no = (employee.name, employee.emp_no) if employee is not None else (stale.emp_name, "—")
        marker = f"#{stale.id}"
        head = (f"{MISSING_CLOCK_OUT_ESCALATION}（{MISSING_CLOCK_OUT_ESCALATE_HOURS} 小时未更正）：{name} "
                f"{stale.work_date:%m-%d} {str(stale.clock_time)[:5]} 上班 ")
        body = (f"{name}（{emp_no}）{stale.work_date:%Y-%m-%d} {str(stale.clock_time)[:5]} 在 {stale.warehouse_code or '—'} "
                f"上班后没有下班打卡。现场负责人 {first_sent:%m-%d %H:%M}（UTC）收到「漏打下班卡」更正任务，"
                f"{MISSING_CLOCK_OUT_ESCALATE_HOURS} 小时后这一班仍然没有下班时间、也没有补录工时。"
                f"没有更正之前，这一班不会生成工时，也不会发工资（最低工资要按时支付）。"
                f"请 HR 跟进：和本人、现场负责人核对实际下班时间，在「工时」里补录或更正（填原因；本人可以提异议）。")
        db.add(SystemMessage(sender="system", sender_display="打卡", recipient_role="hr",
                             subject=head[:200 - len(marker)] + marker, body=body, msg_type="task", priority="urgent"))
        db.add(AuditLog(username="system", user_display="系统任务", action="clock_missing_clock_out_escalated",
                        target_table="clock_events", target_id=str(stale.id),
                        detail=f"{emp_no} {name}：{stale.work_date} {stale.clock_time} 上班未下班，更正任务 "
                               f"{MISSING_CLOCK_OUT_ESCALATE_HOURS} 小时未处理，已转 HR"))
        escalated.add(event_id)
        sent += 1
    if sent:
        db.commit()
    return sent


# ── supplier staff clocking (实施总计划 0.17 (a), K25, A:0.7) ───────────────────────────────────────────────────────────
# Until each supplier is classified (suppliers.relationship), a supplier's person who clocks in on our terminals is
# recorded as always — never refused (rule 4: clocking records, it does not stop anyone) — and HR, the operations
# director and the site leads get a red alert, once per person and day. A supplier classified 「借给我们」 (lent_to_us:
# permit, AÜV, named) no longer raises it; 「分包」 and 「不合规」 still do (plan 6.11: subcontract staff only log entry and exit).
SUPPLIER_ALERT_EXEMPT = {"lent_to_us"}


def _supplier_punch_alert(db: Session, employee: Employee, event: ClockEvent, now: datetime) -> None:
    if (employee.source_type or "own") != "supplier" and not employee.supplier_id:
        return
    from backend.models.message import SystemMessage
    from backend.models.supplier import Supplier
    from backend.models.work_job import LiveIssue
    from backend.services.live_issues import site_leads
    supplier = db.get(Supplier, employee.supplier_id) if employee.supplier_id else None
    relationship = getattr(supplier, "relationship", None) if supplier is not None else None
    if relationship in SUPPLIER_ALERT_EXEMPT:
        return
    subject = f"[红色提醒] 供应商人员打卡：{employee.name}（{employee.emp_no}）{event.work_date:%m-%d} {event.warehouse_code or ''}"[:200]
    if db.scalar(select(SystemMessage.id).where(SystemMessage.subject == subject).limit(1)):
        return
    from backend.models.supplier import SUPPLIER_RELATIONSHIPS
    label = SUPPLIER_RELATIONSHIPS.get(relationship or "", "未分类")
    body = (f"{employee.name}（{employee.emp_no}，供应商 {supplier.name if supplier else '未登记'}，关系：{label}）"
            f"{event.work_date:%Y-%m-%d} {str(event.clock_time)[:5]} 在 {event.warehouse_code or '—'} 上班打卡，已照常记录。"
            "供应商的人在查清之前不再新安排上我们的工作包；请运营总监和 HR 核对：谁指挥、在哪个工作包、怎么结算，"
            "并在「供应商」档案里登记关系（借给我们 / 分包 / 不合规）。分包的人不按小时结算。")
    recipients = [("role", "hr"), ("role", "operations_director")]
    recipients += [("user", u.username) for u in site_leads(db, LiveIssue(warehouse_code=event.warehouse_code,
                                                                          employee_id=employee.id, job_id=None))]
    for kind, who in recipients:
        db.add(SystemMessage(sender="system", sender_display="打卡", subject=subject, body=body, msg_type="alert",
                             priority="urgent", **({"recipient_role": who} if kind == "role" else {"recipient": who})))


@router.get("/qr/{token}")
def qr_info(token: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """What scanning this code will do for the signed-in worker (shown before they confirm)."""
    code = _qr(db, token)
    employee = _resolve_employee(user, db)
    warehouse = db.scalar(select(Warehouse).where(Warehouse.code == code.warehouse_code))
    out = {"warehouse_code": code.warehouse_code, "warehouse_name": warehouse.name if warehouse else code.warehouse_code,
           "label": code.label, "employee": employee.name}
    try:
        out["next"], _ = _auto_clock_type(db, employee, datetime.now(OPERATIONAL_TIMEZONE))
    except OpenShiftChoiceNeeded as need:   # 0.13: the phone shows 「昨天的班下班 / 今天上班」
        out.update(next="choose", **{k: v for k, v in need.detail().items() if k != "code"})
    return out


class QrPunchIn(BaseModel):
    token: str = Field(min_length=8, max_length=80)
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    accuracy_m: Optional[float] = None
    choice: Optional[Literal["close_previous", "start_today"]] = None   # 0.13: answer to next == "choose"


@router.post("/qr")
def qr_punch(body: QrPunchIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    code = _qr(db, body.token)
    employee = _resolve_employee(user, db, lock=True)
    now = datetime.now(OPERATIONAL_TIMEZONE)
    try:
        clock_type, stale = _auto_clock_type(db, employee, now, body.choice)
    except OpenShiftChoiceNeeded as need:
        raise HTTPException(409, need.detail())
    if employee.leave_date and employee.leave_date < now.date() and clock_type == "in":
        raise HTTPException(403, "劳动关系已结束，不能再打卡上班")
    warehouse = db.scalar(select(Warehouse).where(Warehouse.code == code.warehouse_code, Warehouse.status == "active"))
    if warehouse is None:
        raise HTTPException(409, "该仓库已停用")
    assignments = _active_assignments(db, employee, now.date())
    if warehouse.code.upper() not in _clock_site_codes(db, employee, now, clock_type, assignments):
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
                    accuracy_m=accuracy_m, distance_m=distance_m, method=method, new_shift=stale is not None)
    if stale is not None:
        _missing_clock_out_task(db, employee, stale, now, "手机扫码")
        db.commit()
        result["missing_clock_out"] = _open_shift_dict(stale, _hours_open(stale, now) or 0)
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
        if code not in _clock_site_codes(db, employee, when, body.clock_type, assignments):
            failed.append({"employee_id": employee_id, "name": employee.name, "error": f"未分配到 {code}"})
            continue
        if employee.leave_date and employee.leave_date < when.date() and body.clock_type == "in":
            failed.append({"employee_id": employee_id, "name": employee.name, "error": "劳动关系已结束，不能再打卡上班"})
            continue
        # people-4: 上班 while a clock-in of an earlier day is open > 10 h → today's clock-in + correction task
        stale = _open_shift_left_behind(db, employee, when) if body.clock_type == "in" else None
        try:
            event = _punch(db, employee, body.clock_type, warehouse, assignments, when, latitude=None, longitude=None,
                           accuracy_m=None, distance_m=None, method="leader", recorded_by=actor, new_shift=stale is not None)
            item = {"employee_id": employee_id, "name": employee.name, "clock_time": event["clock_time"]}
            if stale is not None:
                _missing_clock_out_task(db, employee, stale, when, f"组长代打卡 · {actor}")
                db.commit()
                item["missing_clock_out"] = _open_shift_dict(stale, _hours_open(stale, when) or 0)
            done.append(item)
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
    # 0.13: the answer when the scan came back with needs_choice (open shift of yesterday older than 10 h)
    choice: Optional[Literal["close_previous", "start_today"]] = None


def kiosk_employee(db: Session, badge: str) -> Employee:
    """Only an issued badge counts (see routers/badges.py); a typed employee number is refused."""
    from backend.routers.badges import employee_by_badge
    return employee_by_badge(db, badge)


@router.post("/kiosk/badge")
def kiosk_badge(body: KioskBadgeIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Badge scan at the tablet: clocks in, or out if already in. Recorded as 平板打卡 by the site account.
    An open clock-in of yesterday older than 10 h is not closed by the scan: the answer is needs_choice with the two
    buttons 「昨天的班下班 / 今天上班」, and the tablet sends the same badge again with the choice (0.13)."""
    return kiosk_punch(db, user, body, datetime.now(OPERATIONAL_TIMEZONE))


def kiosk_punch(db: Session, user: User, body: KioskBadgeIn, now: datetime) -> dict:
    code = _kiosk_code(db, user, body.warehouse_code).warehouse_code
    warehouse = db.scalar(select(Warehouse).where(Warehouse.code == code, Warehouse.status == "active"))
    if warehouse is None:
        raise HTTPException(409, "该仓库已停用")
    employee = kiosk_employee(db, body.badge)
    require_team_member(db, user, [employee.id])
    employee = db.scalar(select(Employee).where(Employee.id == employee.id).with_for_update())
    assignments = _active_assignments(db, employee, now.date())
    # people-3: the clock-out of an open shift is also allowed where its clock-in was (placements of its work day)
    if code not in _clock_site_codes(db, employee, now, "out", assignments):
        raise HTTPException(403, f"{employee.name} 没有被分配到 {code}")
    try:
        clock_type, stale = _auto_clock_type(db, employee, now, body.choice)
    except OpenShiftChoiceNeeded as need:
        db.rollback()   # nothing recorded: the tablet asks and sends the badge again with the choice
        return {"needs_choice": True, "employee_id": employee.id, "name": employee.name, "emp_no": employee.emp_no,
                **{k: v for k, v in need.detail().items() if k != "code"}}
    if employee.leave_date and employee.leave_date < now.date() and clock_type == "in":
        raise HTTPException(403, "劳动关系已结束，不能再打卡上班")
    if clock_type == "in" and code not in _clock_site_codes(db, employee, now, "in", assignments):
        raise HTTPException(403, f"{employee.name} 没有被分配到 {code}")
    by = f"现场平板 · {user.display_name or user.username}"
    event = _punch(db, employee, clock_type, warehouse, assignments, now, latitude=None, longitude=None,
                   accuracy_m=None, distance_m=None, method="kiosk", recorded_by=by, new_shift=stale is not None)
    out = {"employee_id": employee.id, "name": employee.name, "emp_no": employee.emp_no, "clock_type": clock_type,
           "clock_time": event["clock_time"]}
    if stale is not None:
        _missing_clock_out_task(db, employee, stale, now, by)
        db.commit()
        out["missing_clock_out"] = _open_shift_dict(stale, _hours_open(stale, now) or 0)
    return out
