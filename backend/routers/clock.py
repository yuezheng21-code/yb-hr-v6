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
                                     scoped_employee_related, team_leader_scope)
from backend.services import org
from backend.services import sites as site_rules

router = APIRouter(prefix="/api/v1/clock", tags=["clock"])

from backend.routers.clock_cases import router as cases_router
router.include_router(cases_router)

# Public helpers preserve the Issue #128 acceptance interface; persistence lives in the service.
from backend.schemas.clock_correction import CorrectionIn, CorrectionRequestIn, CorrectionObjectionIn
from backend.services.clock_corrections import (
    create_correction, request_correction, approve_correction, reject_correction, withdraw_correction,
    confirm_correction, object_correction, deem_corrections, escalate_open_days,
)


@router.post('/corrections')
def correction_create(body: CorrectionIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return create_correction(db, user, body, datetime.now(OPERATIONAL_TIMEZONE))


@router.post('/corrections/request')
def correction_request(body: CorrectionRequestIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return request_correction(db, user, body, datetime.now(OPERATIONAL_TIMEZONE))


@router.post('/corrections/{correction_id}/approve')
def correction_approve(correction_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return approve_correction(db, user, correction_id, datetime.now(OPERATIONAL_TIMEZONE))


@router.post('/corrections/{correction_id}/reject')
def correction_reject(correction_id: int, body: CorrectionObjectionIn,
                      user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return reject_correction(db, user, correction_id, body, datetime.now(OPERATIONAL_TIMEZONE))


@router.post('/corrections/{correction_id}/withdraw')
def correction_withdraw(correction_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The worker takes back their own request while it still waits."""
    return withdraw_correction(db, user, correction_id, datetime.now(OPERATIONAL_TIMEZONE))


@router.post('/corrections/{correction_id}/confirm')
def correction_confirm(correction_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return confirm_correction(db, user, correction_id, datetime.now(OPERATIONAL_TIMEZONE))


@router.post('/corrections/{correction_id}/object')
def correction_object(correction_id: int, body: CorrectionObjectionIn,
                      user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return object_correction(db, user, correction_id, body, datetime.now(OPERATIONAL_TIMEZONE))


@router.get('/corrections/punches')
def correction_punches(work_date: date, employee_id: Optional[int] = Query(None, ge=1),
                       user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """F-16: the punches of one person and work date, to pick the punch a correction is about (own punches without
    employee_id; someone else's only inside the caller's correction scope)."""
    from backend.services.clock_corrections import day_punches
    return day_punches(db, user, work_date, datetime.now(OPERATIONAL_TIMEZONE), employee_id)


@router.get('/corrections/people')
def correction_people_search(q: str = Query('', max_length=60), limit: int = Query(8, ge=1, le=20),
                             user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """T-18: whom a lead can pick for a direct correction (the reach of the correction, not of the employee list)."""
    from backend.services.clock_corrections import correction_people
    return correction_people(db, user, q, datetime.now(OPERATIONAL_TIMEZONE), limit)


@router.get('/corrections')
def correction_list(skip: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=500),
                    status: Optional[Literal['pending_approval', 'applied', 'rejected']] = None,
                    user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    from backend.models.clock import ClockCorrection
    from backend.services.clock_corrections import _view
    stmt = select(ClockCorrection)
    if user.role in ROLL_CALL_ROLES:
        # the scope of the correction itself (services/clock_corrections._leader_scope): a team leader appointed to a
        # work package acts at that package's site, so the requests they are told about are in their list
        from sqlalchemy import and_, or_
        from backend.services.access import site_warehouse_codes
        inside = []
        codes = site_warehouse_codes(db, user)
        if codes is not None:
            inside.append(ClockCorrection.warehouse_code.in_(codes))
        scope = team_leader_scope(db, user)
        if scope is not None:
            inside.append(ClockCorrection.employee_id.in_(scope['employee_ids']))
        if inside:
            # … and the corrections of their own punches, wherever those were: a lead who clocks in too has to read
            # why a request was turned down, and to confirm or object
            own = db.scalar(select(Employee.id).where(Employee.user_id == user.id, Employee.status == "active"))
            stmt = stmt.where(or_(and_(*inside), ClockCorrection.employee_id == own) if own else and_(*inside))
    else:
        emp = _resolve_employee(user, db)
        stmt = stmt.where(ClockCorrection.employee_id == emp.id)
    if status:   # the approval desk asks for the requests that wait, not the whole history
        stmt = stmt.where(ClockCorrection.status == status)
    out = [_view(r) for r in db.scalars(stmt.order_by(ClockCorrection.id.desc()).offset(skip).limit(limit))]
    # who it is about: the people a lead may act for (or the worker's own name), never the internal id alone
    names = {i: (n, no, uid) for i, n, no, uid in db.execute(select(Employee.id, Employee.name, Employee.emp_no, Employee.user_id).where(
        Employee.id.in_({r['employee_id'] for r in out} or {-1})))}
    # a login that is deactivated (the default after a termination) cannot answer a correction either
    working = set(db.scalars(select(User.id).where(User.id.in_({u for _, _, u in names.values() if u} or {-1}), User.is_active.is_(True))))
    for r in out:
        r['emp_name'], r['emp_no'], login = names.get(r['employee_id'], (None, None, None))
        # own: a punch of the caller's own (they cannot decide it); has_login: the person can answer a correction at all
        r['own'], r['has_login'] = login is not None and login == user.id, login in working
    # why a request was turned down, or that the worker took it back: kept in the audit trail, shown with the row
    # (the worker has no other way to read it)
    rejected = [str(r['id']) for r in out if r['status'] == 'rejected']
    reasons, expiry = {}, {}
    if rejected:
        from backend.models.audit_log import AuditLog
        for target, action, detail in db.execute(select(AuditLog.target_id, AuditLog.action, AuditLog.detail).where(
                AuditLog.action.in_(['clock_correction_reject', 'clock_correction_withdraw', 'clock_correction_expire', 'clock_correction_moot']),
                AuditLog.target_table == 'clock_corrections', AuditLog.target_id.in_(rejected)).order_by(AuditLog.id)):
            reasons[target] = (None if action in ('clock_correction_expire', 'clock_correction_moot') else detail, action)
            if action == 'clock_correction_expire':
                try:
                    expiry[target] = json.loads(detail or '')
                except ValueError:
                    expiry[target] = None
    for r in out:
        r['reject_reason'], closed_by = reasons.get(str(r['id']), (None, None))
        # taken back by the worker / closed by the system when the 7 days ran out (F-24; 'moot': a lead had made the same correction
        # directly, so no case was opened): stored as rejected, shown as such
        r['withdrawn'], r['expired'] = closed_by == 'clock_correction_withdraw', closed_by == 'clock_correction_expire'
        r['moot'] = closed_by == 'clock_correction_moot'
        # what the expiry did, as it happened (kept in its audit entry): 'expired_into' — 'other_site' (it joined a case of another
        # site, which this site cannot open), 'no_manager' (the site has no warehouse manager who can review it — none at all, or
        # only the one who opened the case by hand — so operations leadership handles it), 'nobody' (nobody at all can review the
        # case: HR was asked to appoint somebody) or 'other_site_nobody' (the case of another site, which nobody can review);
        # 'worker_reached' — whether the worker's login could be told then (has_login is today's state, which may have changed)
        info = expiry.get(str(r['id']))
        info = info if isinstance(info, dict) else {}
        r['expired_into'], r['worker_reached'] = info.get('into'), info.get('reached')
    return out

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
    """Home + secondary warehouses of the record (services/sites.assigned_codes)."""
    return site_rules.assigned_codes(employee)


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
    """Sites this person may work at on a day — services/sites.sites_on (0.6 step 3, K1): with the switch
    「只凭驻场进场」 off (default) home + secondary warehouses + the warehouses of their placements (驻场编制) that day,
    as before; with it on only placements (+ secondary warehouses at sites without an AÜG package). Clocking, roll
    call, site dispatch and jobs without a package, the tablet and badges all use this one rule."""
    day = work_date or datetime.now(OPERATIONAL_TIMEZONE).date()
    return site_rules.sites_on(db, employee, day)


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
    *,
    extra_codes: Optional[set[str]] = None,
    open_to_any: bool = False,
) -> tuple[Warehouse, float]:
    """shift_date: for a clock-out, the work day of the clock-in it closes — its placements count too (people-3).
    extra_codes: also allowed (the warehouse of the clock-in a clock-out closes). open_to_any (0.6 / K3: the person has an
    employment that day): the requested warehouse even when it is not on the person's sites, and — no warehouse
    requested, none of the person's sites in range — any enabled warehouse whose fence the position is in. The caller
    records such a punch as 待归属 (never refused). Without a match the errors are the ones of the person's own sites."""
    day = work_date or business_date()
    allowed_codes = set(site_rules.sites_on(db, employee, day))
    allowed_codes |= org.clock_codes(db, employee, day)   # office clock points / a regional manager's region (组织层级)
    if shift_date is not None and shift_date != day:
        allowed_codes |= site_rules.placement_codes(db, employee.id, shift_date)
    allowed_codes |= {c.strip().upper() for c in (extra_codes or set()) if c}
    if requested_code:
        requested_code = requested_code.strip().upper()
        if requested_code not in allowed_codes:
            active = open_to_any and db.scalar(select(Warehouse.code).where(
                Warehouse.code == requested_code, Warehouse.status == "active")) is not None
            if not active:
                raise HTTPException(403, "该仓库没有员工当前有效的派工或人员分配")
        allowed_codes = {requested_code}
    own = _configured(db.scalars(select(Warehouse).where(
        Warehouse.code.in_(allowed_codes), Warehouse.status == "active")).all()) if allowed_codes else []
    found, nearest_distance = _in_fence(own, latitude, longitude)
    if found is not None:
        return found
    if open_to_any and not requested_code:
        # 0.6 / K3: the position is at an enabled warehouse the person is not placed at → recorded as 待归属
        others = [w for w in _configured(db.scalars(select(Warehouse).where(Warehouse.status == "active")).all())
                  if w.code.upper() not in allowed_codes]
        found, _ = _in_fence(others, latitude, longitude)
        if found is not None:
            return found
    if not allowed_codes:
        raise HTTPException(409, "员工未分配打卡仓库，请先维护员工档案")
    if not own:
        raise HTTPException(409, "所属仓库尚未配置打卡坐标，请联系管理员")
    distance_text = f"最近距离 {round(nearest_distance)} 米" if nearest_distance is not None else ""
    raise HTTPException(403, f"当前位置不在已分配仓库的打卡范围内。{distance_text}")


def _configured(warehouses) -> list[Warehouse]:
    return [w for w in warehouses if w.latitude is not None and w.longitude is not None
            and math.isfinite(float(w.latitude)) and math.isfinite(float(w.longitude))]


def _in_fence(warehouses, latitude: float, longitude: float) -> tuple[Optional[tuple[Warehouse, float]], Optional[float]]:
    """(nearest warehouse whose clock radius the position is in with its distance, or None; nearest distance of all)."""
    candidates: list[tuple[Warehouse, float]] = []
    nearest_distance: Optional[float] = None
    for warehouse in warehouses:
        distance = _distance_m(latitude, longitude, float(warehouse.latitude), float(warehouse.longitude))
        nearest_distance = distance if nearest_distance is None else min(nearest_distance, distance)
        if distance <= (warehouse.clock_radius_m or 1000) + 0.01:
            candidates.append((warehouse, distance))
    return (min(candidates, key=lambda candidate: candidate[1]) if candidates else None), nearest_distance


def _event_dict(event: ClockEvent, *, employee: Optional[Employee] = None) -> dict:
    item = {
        "id": event.id,
        "voided_at": event.voided_at.isoformat() if event.voided_at else None,
        "voided_by": event.voided_by,
        "clock_type": event.clock_type,
        "clock_time": event.clock_time,
        "work_date": event.work_date.isoformat(),
        "warehouse_code": event.warehouse_code,
        "accuracy_m": round(event.accuracy_m, 1) if event.accuracy_m is not None else None,
        "distance_m": round(event.distance_m, 1) if event.distance_m is not None else None,
        "created_at": event.created_at.isoformat() if event.created_at else None,
        # 0.6 / K3: recorded at a site that is not on the person's sites that day (待归属) and HR's decision on it
        "unassigned_site": bool(event.unassigned_site),
        "site_resolution": event.site_resolution,
        "work_package_id": event.work_package_id,   # F-P6: the phone marks the package of the open clock-in (换包)
        "clock_method": event.clock_method,
        "reason": getattr(event, "reason", None),   # 1.1: 'break' on a break clock-out
        "place": getattr(event, "place", None),     # 组织层级: office / field / home / trip
    }
    if event.unassigned_site and event.site_resolution is None:
        item["site_note"] = UNASSIGNED_NOTES.get(_reason_key(event.site_resolution_note), UNASSIGNED_NOTE)
        item["site_reason"] = event.site_resolution_note or REASON_NO_PLACEMENT
    if employee is not None:
        item.update({"employee_id": employee.id, "emp_no": employee.emp_no, "emp_name": employee.name})
    return item


# ── 待归属：clocking at a site that is not on the person's sites (实施总计划 0.6 step 1, K3, A:A9 minimal cut) ─────────
# A person with an employment that day who clocks at any enabled warehouse is recorded — never refused (A rule 4), on
# the tablet, roll call, the site QR and GPS alike. A clock-in at a warehouse not in sites_on(person, day) is marked
# unassigned_site; HR and the site leads get one red alert per person and day (「同一仓多个驻场」: per person and week,
# F-P6); the shift goes into the 待归属 queue where
# HR assigns it to a placement or rejects it with a reason. A clock-out takes the state of the clock-in it closes (its
# warehouse is the clock-in's, a check of _punch). Pay follows the normal timesheet approval either way (the hours are
# drafted like any other, A§2.7 (6)); assigning gives the shift and its draft timesheet the placement's work package.
UNASSIGNED_NOTE = "这个仓今天没有你的驻场：打卡已照常记录，标为「待归属」，HR 会核对"
UNASSIGNED_ALERT = "[红色提醒] 没有驻场的打卡"
SITE_ASSIGNED, SITE_REJECTED = "assigned", "rejected"
# Why a shift is in the 待归属 queue. Kept in site_resolution_note while the shift is open (HR's note replaces it on the
# decision; the audit log keeps both). B2-M3 / B2-P2: since K2 one person may hold a Werk and a Dienst placement (other
# packages, other clients) at the same warehouse on the same day — the clock-in is then not linked to the newest one, the
# shift waits for HR (billing may only be lower or wait, never too high for one client). B2-P4: a team leader's roll call
# of someone outside their packages is recorded, never refused, and checked by HR.
REASON_NO_PLACEMENT = "这个仓当天没有他的驻场"
REASON_SEVERAL = "同一仓有多个驻场，请选工作包"
REASON_OUTSIDE_TEAM = "组长代打卡：不是这个组长工作包上的人"
# F-P2 (clock half): the one placement the punch would link to breaks the 0.3 hard AÜG / employer rules on that work day
# (may_work.placement_blockers, e.g. Rental 579's permit ended under an open AÜG placement). The shift is recorded — never
# refused — without the placement and package, and waits for HR with the blocker texts after this prefix (the queue and the
# HR alert show them; the person's own screen only the general note). assign_unassigned refuses the same placement (422).
REASON_BLOCKED = "这段驻场当天违反派驻规则"
UNASSIGNED_NOTES = {
    REASON_SEVERAL: "你今天在这个仓有多个驻场（不同工作包）：打卡已照常记录，标为「待归属」，HR 会归到对的工作包",
    REASON_OUTSIDE_TEAM: "组长代打卡已照常记录，标为「待归属」：你不在这个组长的工作包上，HR 会核对",
    REASON_BLOCKED: "打卡已照常记录，标为「待归属」：你今天在这个仓的驻场要 HR 先核对（派驻规则），这一班先不挂工作包",
}
# F-P6 (lead's decision, issue #128 topic 3, short term): before the punch the tablet and the phone show the packages of a
# person with several placements at the site; the last used one is pre-selected, never sent on its own — one tap confirms.
CHOOSE_PACKAGE_NOTE = ("你今天在这个仓有多个驻场（不同工作包）：请选这一班做哪个工作包（上次用的已经选好，点一下确认）。"
                       "不选也照常记录，标为「待归属」，HR 会归到对的工作包")


def _reason_key(note: Optional[str]) -> str:
    """The base reason of a 待归属 note (REASON_BLOCKED carries the blocker texts after it; a 换包 segment the target
    package, R3-P4)."""
    note = note or ""
    for key in (REASON_BLOCKED, REASON_SEVERAL, REASON_OUTSIDE_TEAM, REASON_NO_PLACEMENT):
        if note.startswith(key):
            return key
    return note or REASON_NO_PLACEMENT


def _with_switch_target(reason: str, target: str) -> str:
    """R3-P4: the 待归属 note of a 换包 segment keeps the package the person switched to (「换包 → AU-W2」), right after the
    reason key, so HR decides that segment on its own with the person's choice in view."""
    key = _reason_key(reason)
    if reason.startswith(key):
        return (key + f"（换包 → {target}）" + reason[len(key):])[:300]
    return f"{reason}（换包 → {target}）"[:300]


# R3-P1: a scan of a person with several packages is recorded at once (待归属); a tap on a package within this window
# attaches it to that clock-in (POST /clock/kiosk/pick on the tablet, POST /clock/pick on the phone)
PICK_WINDOW_SECONDS = 120
PICK_NOTE = ("上班已经记上（先标「待归属」）：2 分钟内点这一班做的工作包，就挂到那个包上。"
             "不点也照常算上班，HR 会归到对的工作包，工资照常")


def _several_packages(rows: list) -> bool:
    """More than one work package among these placements (one person, one warehouse, one day)."""
    return len({row.work_package_id for row in rows}) > 1


def _package_choices(db: Session, employee: Employee, code: str, day: date, assignments: Optional[list] = None) -> list[dict]:
    """F-P6: the work packages of this person's placements at warehouse ``code`` on ``day`` when there are several (else
    []), for the buttons on the tablet and the phone. ``blocked``: that placement breaks the 0.3 rules that day — a punch
    on it is still recorded, as 待归属 (the reasons are for HR, not shown on a shared tablet)."""
    from backend.models.domain import WorkPackage
    rows = assignments if assignments is not None else _active_assignments(db, employee, day)
    here = [a for a in rows if (a.warehouse_code or "").strip().upper() == (code or "").strip().upper()]
    if not _several_packages(here):
        return []
    packages = db.scalars(select(WorkPackage).where(WorkPackage.id.in_({a.work_package_id for a in here}))
                          .order_by(WorkPackage.package_no)).all()
    out = []
    for pkg in packages:
        wa = sorted((a for a in here if a.work_package_id == pkg.id), key=lambda a: (a.effective_from, a.id), reverse=True)[0]
        out.append({"work_package_id": pkg.id, "package_no": pkg.package_no, "name": pkg.name,
                    "delivery_model": pkg.delivery_model,
                    "blocked": bool(_placement_blockers(db, employee, wa, pkg, day))})
    return out


def _last_package_id(db: Session, employee_id: int, code: str, choices: list[dict]) -> Optional[int]:
    """F-P6: the package of this person's last clock-in at this warehouse that is still one of the (not blocked)
    choices — pre-selected on the tablet and the phone, never sent without the person's tap."""
    from sqlalchemy import func as _f
    ids = [c["work_package_id"] for c in choices if not c.get("blocked")]
    if not ids:
        return None
    return db.scalar(select(ClockEvent.work_package_id).where(ClockEvent.voided_at.is_(None),
        ClockEvent.employee_id == employee_id, ClockEvent.clock_type == "in",
        _f.upper(ClockEvent.warehouse_code) == (code or "").strip().upper(), ClockEvent.work_package_id.in_(ids))
        .order_by(ClockEvent.work_date.desc(), ClockEvent.order_key.desc()).limit(1))


def _site_status(db: Session, employee: Employee, code: str, now: datetime, clock_type: str,
                 assignments: Optional[list] = None) -> tuple[Optional[bool], Optional[ClockEvent]]:
    """(unassigned, clock-in it takes the state of) for a punch of this type at warehouse ``code`` now.
    unassigned False = on the person's sites (as before); True = recorded as 待归属; None = refused (no employment that
    day and not on the person's sites — the callers keep their own 403). A clock-out at the warehouse of the clock-in it
    closes is never refused and takes that clock-in's state."""
    code = (code or "").strip().upper()
    closing = _clock_in_to_close(db, employee.id, now) if clock_type == "out" else None
    if closing is not None and (closing.warehouse_code or "").strip().upper() == code:
        return bool(closing.unassigned_site), closing
    if code in _clock_site_codes(db, employee, now, clock_type, assignments):
        return False, None
    day = closing.work_date if closing is not None else now.date()
    return (True, None) if site_rules.employed_on(employee, day) else (None, None)


def _unassigned_alert(db: Session, employee: Employee, event: ClockEvent, now: datetime) -> None:
    """One red alert per person, work day and warehouse (B2-P7: a second site the same day has other site leads) to HR
    and the site leads of the warehouse (as the supplier alert)."""
    from backend.models.message import SystemMessage
    from backend.models.work_job import LiveIssue
    from backend.services.live_issues import site_leads
    code = (event.warehouse_code or "—").strip().upper()
    reason = event.site_resolution_note or REASON_NO_PLACEMENT
    if _reason_key(reason) == REASON_SEVERAL:
        # F-P6 (lead's decision, topic 3): 「同一仓多个驻场」 at most once per person and calendar week (ISO week), not per day;
        # R3-P9: per warehouse too (another site has other site leads, B2-P7)
        year, week, _ = event.work_date.isocalendar()
        subject = f"{UNASSIGNED_ALERT}（同一仓多个驻场）：{employee.name}（{employee.emp_no}）{year}-W{week:02d} {code}"[:200]
    else:
        subject = f"{UNASSIGNED_ALERT}：{employee.name}（{employee.emp_no}）{event.work_date.isoformat()} {code}"[:200]
    if db.scalar(select(SystemMessage.id).where(SystemMessage.subject == subject).limit(1)):
        return
    how = {"gps": "手机定位", "qr": "手机扫码", "qr_gps": "手机扫码", "leader": "组长代打卡", "kiosk": "现场平板",
           "switch": "换包"}.get(event.clock_method or "", event.clock_method or "打卡")
    why = {REASON_SEVERAL: "他今天在这个仓有多个驻场（不同工作包），打卡时没有选工作包，系统不替 HR 选：这一班先不挂工作包。"
                           "这一周里他再这样打卡不再另发提醒（每人每周一条），都在「进场与待归属」里；请让他以后在平板或手机上点选工作包。",
           REASON_OUTSIDE_TEAM: f"代打卡的组长（{event.recorded_by or '—'}）不负责他的工作包。",
           REASON_BLOCKED: f"他今天在这个仓唯一的驻场违反派驻规则，系统没有挂这个工作包（{reason[len(REASON_BLOCKED):].lstrip('：')}）。"
                           "请先在「驻场编制」改正或结束这段驻场（派遣许可、签约公司、雇主），再归属或驳回这一班。"
           }.get(_reason_key(reason), "这个仓今天没有他的驻场。")
    body = (f"{employee.name}（{employee.emp_no}）{event.work_date:%Y-%m-%d} {str(event.clock_time)[:5]} 在 "
            f"{code} {'上班' if event.clock_type == 'in' else '下班'}打卡（{how}），{why}"
            "打卡已照常记录，标为「待归属」，没有拒绝。请 HR 在「进场与待归属」里把这一班归到一段驻场（没有就先在「驻场编制」"
            "补驻场；派遣现场先发点名书），或者写明原因驳回。工时照常生成、照常审批发工资；归属之前这一班不挂工作包，"
            "开票前请先归属。")
    recipients = [("role", "hr")]
    recipients += [("user", u.username) for u in site_leads(db, LiveIssue(warehouse_code=event.warehouse_code,
                                                                          employee_id=employee.id, job_id=None))]
    for kind, who in recipients:
        db.add(SystemMessage(sender="system", sender_display="打卡", subject=subject, body=body, msg_type="alert",
                             priority="urgent", **({"recipient_role": who} if kind == "role" else {"recipient": who})))


NIGHT_SHIFT_MAX_HOURS = 16


def _open_previous_day_in(db: Session, employee_id: int, now: datetime) -> Optional["ClockEvent"]:
    """A clock-in from yesterday that has no clock-out yet and is recent enough to be the current night shift."""
    yesterday = now.date() - timedelta(days=1)
    last = db.scalar(
        select(ClockEvent)
        .where(ClockEvent.voided_at.is_(None), ClockEvent.employee_id == employee_id, ClockEvent.work_date == yesterday)
        .order_by(ClockEvent.work_date.desc(), ClockEvent.order_key.desc())
    )
    if last is None or last.clock_type != "in":
        return None
    first = _shift_start(db, last)   # R3-P2: a 换包 clock-in after midnight is measured from its shift's start
    try:
        started = datetime.combine(first.work_date, datetime.strptime(str(first.clock_time)[:8], "%H:%M:%S").time(),
                                   tzinfo=now.tzinfo)
    except ValueError:
        return None
    return last if now - started <= timedelta(hours=NIGHT_SHIFT_MAX_HOURS) else None


def _shift_start(db: Session, event: Optional[ClockEvent]) -> Optional[ClockEvent]:
    """The clock-in that started the shift ``event`` belongs to: for a 换包 clock-in (clock_method 'switch') the latest
    other clock-in of the same person and work date before it, else the event itself. R3-P2: a 换包 after midnight keeps
    the shift's work date, so its own clock time lies on the next calendar day; R3-P3: a 换包 does not restart the
    10 h / 16 h of an open shift (0.13)."""
    if event is None or event.clock_type != "in":
        return event
    # 1.1: the shift object decides — a 换包, the return from a break and a clock-in within 2 h of the clock-out all
    # continue the shift (services/shifts.py)
    from backend.services import shifts
    return shifts.shift_start(db, event)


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
        .where(ClockEvent.voided_at.is_(None), ClockEvent.employee_id == employee.id, ClockEvent.work_date == now.date())
        .order_by(ClockEvent.work_date, ClockEvent.order_key)
    ).all()
    open_night = _open_previous_day_in(db, employee.id, now) if not events else None
    rows = [_event_dict(event) for event in ([open_night] if open_night else []) + list(events)]
    hours = _hours_open(open_night, now, db) if open_night is not None else None
    if hours is not None and hours > OPEN_SHIFT_CHOICE_HOURS:
        # 0.13 / people-4: open longer than 10 h — the phone shows both buttons 「昨天的班下班 / 今天上班」 (no automatic
        # clock-out); 「今天上班」 is a plain 上班 (clock_punch takes it as today's clock-in + a correction task)
        need = OpenShiftChoiceNeeded(open_night, hours).detail()
        rows[0].update(open_shift_choice=True, hours_open=round(hours, 1), choices=need["choices"], message=need["message"])
    return rows


class GpsPunchIn(ClockPunchIn):
    work_package_id: Optional[int] = None   # F-P6: the package picked on the phone (several placements at this warehouse)
    # R3-P1: no package picked → recorded at once (待归属); the answer carries event_id + the buttons for POST /clock/pick
    ask_package: bool = False


@router.post("")
def clock_punch(
    body: GpsPunchIn,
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
    if getattr(body, "place", None):
        return _remote_punch(db, user, body, now)
    latitude, longitude, accuracy_m = _validate_location(body)
    employee = _resolve_employee(user, db, lock=True)
    if employee.leave_date and employee.leave_date < now.date() and body.clock_type == "in":
        raise HTTPException(403, "劳动关系已结束，不能再打卡上班")
    stale = _open_shift_left_behind(db, employee, now) if body.clock_type == "in" else None
    assignments = _active_assignments(db, employee, now.date())
    requested_code = body.warehouse_code.strip().upper() if body.warehouse_code else None
    closing = _clock_in_to_close(db, employee.id, now) if body.clock_type == "out" else None
    # 0.6 / K3: employed today → the position at any enabled warehouse is recorded (待归属 when not on the person's sites)
    employed = site_rules.employed_on(employee, closing.work_date if closing is not None else now.date())
    warehouse, distance_m = _resolve_clock_warehouse(db, employee, latitude, longitude, requested_code, now.date(),
                                                     shift_date=closing.work_date if closing is not None else None,
                                                     extra_codes={closing.warehouse_code} if closing is not None else None,
                                                     open_to_any=employed)
    unassigned, _ = _site_status(db, employee, warehouse.code, now, body.clock_type, assignments)
    if unassigned is None:
        raise HTTPException(403, "该仓库没有员工当前有效的派工或人员分配")
    package_id = getattr(body, "work_package_id", None)
    choices = (_package_choices(db, employee, warehouse.code, now.date(), assignments)
               if body.clock_type == "in" and not unassigned and package_id is None and getattr(body, "ask_package", False)
               else [])
    if body.reason not in (None, "", "break") or (body.reason == "break" and body.clock_type != "out"):
        raise HTTPException(400, "reason 只能是 break，并且只用在下班打卡上（开始休息）")
    _check_break_answer(getattr(body, "break_answer", None), getattr(body, "break_minutes", None))
    result = _punch(db, employee, body.clock_type, warehouse, assignments, now, latitude=latitude, longitude=longitude,
                    accuracy_m=accuracy_m, distance_m=distance_m, method="gps", new_shift=stale is not None,
                    unassigned=unassigned, package_id=package_id, alert=not choices, break_out=body.reason == "break")
    _mark_place(db, employee, warehouse, result)
    _offer_pick(db, employee, result, choices)
    if body.clock_type == "out" and body.reason != "break" and not result.get("duplicate"):   # 1.7
        result.update(_after_clock_out(db, result.get("id"), getattr(body, "break_answer", None),
                                       getattr(body, "break_minutes", None), "self", now))
    if stale is not None:
        _missing_clock_out_task(db, employee, stale, now, "手机定位打卡")
        db.commit()
        result["missing_clock_out"] = _open_shift_dict(stale, _hours_open(stale, now) or 0)
    return result


def _mark_place(db: Session, employee: Employee, warehouse: Warehouse, result: dict, explicit: Optional[str] = None) -> None:
    """组织层级: an office / region tier punch says where it was made (office, field, home, trip)."""
    place = org.place_of(db, employee, warehouse, explicit)
    event = db.get(ClockEvent, result.get("id")) if place and result.get("id") and not result.get("duplicate") else None
    if event is not None and event.place != place:
        event.place = place
        db.commit()
    if place:
        result["place"] = place


def _remote_punch(db: Session, user: User, body: ClockPunchIn, now: datetime) -> dict:
    """组织层级: 居家办公 (home) / 出差 (trip) — office and region tier only (decision 2026-11-04). No location check and no
    stored position; booked on the site of the shift it continues or closes, else the first office clock point."""
    place = body.place
    if place not in org.REMOTE_PLACES:
        raise HTTPException(400, "place 只能是 home（居家办公）或 trip（出差）")
    employee = _resolve_employee(user, db, lock=True)
    tier = org.employee_tier(db, employee)
    if tier not in (org.TIER_OFFICE, org.TIER_REGION):
        raise HTTPException(403, "居家办公 / 出差打卡只给办公室序列和区域经理；现场人员请在仓库打卡")
    if employee.leave_date and employee.leave_date < now.date() and body.clock_type == "in":
        raise HTTPException(403, "劳动关系已结束，不能再打卡上班")
    if body.reason not in (None, "", "break") or (body.reason == "break" and body.clock_type != "out"):
        raise HTTPException(400, "reason 只能是 break，并且只用在下班打卡上（开始休息）")
    _check_break_answer(getattr(body, "break_answer", None), getattr(body, "break_minutes", None))
    stale = _open_shift_left_behind(db, employee, now) if body.clock_type == "in" else None
    closing = _clock_in_to_close(db, employee.id, now) if body.clock_type == "out" else None
    open_in = closing
    if open_in is None and body.clock_type == "in":   # back from a break / within the closing window: the same shift
        from backend.services import shifts
        st = shifts.state(db, employee.id, now)
        open_in = st["event"] if st["state"] in ("break", "closing") else None
    code = org.remote_site(db, open_in.warehouse_code if open_in is not None else None)
    warehouse = db.scalar(select(Warehouse).where(Warehouse.code == code)) if code else None
    if warehouse is None:
        raise HTTPException(409, "还没有办公室打卡点：请管理员在「仓库」里新建一个类型为「办公室打卡点」的地点")
    assignments = _active_assignments(db, employee, now.date())
    result = _punch(db, employee, body.clock_type, warehouse, assignments, now, latitude=None, longitude=None,
                    accuracy_m=None, distance_m=None, method="gps", new_shift=stale is not None, unassigned=False,
                    break_out=body.reason == "break")
    _mark_place(db, employee, warehouse, result, place)
    if body.clock_type == "out" and body.reason != "break" and not result.get("duplicate"):   # 1.7
        result.update(_after_clock_out(db, result.get("id"), getattr(body, "break_answer", None),
                                       getattr(body, "break_minutes", None), "self", now))
    if stale is not None:
        _missing_clock_out_task(db, employee, stale, now, "居家办公 / 出差打卡")
        db.commit()
        result["missing_clock_out"] = _open_shift_dict(stale, _hours_open(stale, now) or 0)
    return result


def _clock_in_to_close(db: Session, employee_id: int, now: datetime) -> Optional[ClockEvent]:
    """The clock-in a clock-out now would close (the rule of _punch): today's last event when it is a clock-in, else
    yesterday's open clock-in of a night shift (at most NIGHT_SHIFT_MAX_HOURS old)."""
    last = db.scalar(select(ClockEvent).where(ClockEvent.voided_at.is_(None), ClockEvent.employee_id == employee_id, ClockEvent.work_date == now.date())
                     .order_by(ClockEvent.work_date.desc(), ClockEvent.order_key.desc()))
    if last is not None:
        return last if last.clock_type == "in" else None
    return _open_previous_day_in(db, employee_id, now)


def _clock_site_codes(db: Session, employee: Employee, now: datetime, clock_type: str,
                      assignments: Optional[list] = None) -> set[str]:
    """Where this person may clock now: sites_on(person, today) — with the switch off home warehouses + the placements
    valid today (``assignments``, when given, are today's placements). A clock-out also where the clock-in it closes was
    allowed — the placements of that clock-in's work day (people-3: a night shift whose placement ends on its start day
    is clocked out the next morning). That the clock-out warehouse is the clock-in's warehouse stays a check of _punch.
    A warehouse outside this set is not refused for a person employed that day: _site_status records it as 待归属."""
    codes = set(site_rules.sites_on(db, employee, now.date()))
    codes |= org.clock_codes(db, employee, now.date())   # 组织层级: never 待归属 there
    if assignments:
        codes |= {a.warehouse_code.upper() for a in assignments}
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


# 1.6 (A:A7, R1–R3): no double punches. Every entry writes through _punch.
#   R1 an entry that names the type (phone GPS button, roll call): the same type again within 2 minutes → the existing
#      punch is returned, nothing new is recorded.
#   R2 a scan whose type the system decides (tablet badge, site QR): within 10 minutes of the person's last punch →
#      nothing new, the answer says 「已于 06:00 上班打卡」.
#   R3 a scanned clock-out within 30 minutes of the clock-in is asked again on the tablet (choice confirm_out).
REPEAT_SAME_TYPE_SECONDS = 120
REPEAT_AUTO_MINUTES = 10
EARLY_OUT_CONFIRM_MINUTES = 30
CONFIRM_OUT = "confirm_out"


def _latest_event(db: Session, employee_id: int) -> Optional[ClockEvent]:
    """The person's last own punch; a 换包 pair (clock_method 'switch') is a deliberate action, not a punch to repeat."""
    from sqlalchemy import or_ as _or
    return db.scalar(select(ClockEvent).where(ClockEvent.voided_at.is_(None), ClockEvent.employee_id == employee_id,
                                              _or(ClockEvent.clock_method.is_(None), ClockEvent.clock_method != "switch"))
                     .order_by(ClockEvent.work_date.desc(), ClockEvent.order_key.desc()).limit(1))


def _age(db: Session, event: ClockEvent, now: datetime) -> Optional[timedelta]:
    """Time since the punch itself (its work date and clock time, in UTC via the shift's timeline) — not since the row was
    written: an imported, corrected or back-filled punch is written later than it happened."""
    from backend.services import shifts
    chunk = shifts.shift_events(db, event)
    at = next((t for e, t in zip(chunk, shifts.instants(chunk)) if e.id == event.id), None)
    return None if at is None else now.astimezone(timezone.utc).replace(tzinfo=None) - at


def _repeat_of(db: Session, employee: Employee, clock_type: str, now: datetime, auto: bool) -> Optional[ClockEvent]:
    """R1 / R2: the person's last punch when this one repeats it, else None."""
    last = _latest_event(db, employee.id)
    age = _age(db, last, now) if last is not None else None
    if age is None or age < timedelta(0):
        return None
    if auto:
        return last if age < timedelta(minutes=REPEAT_AUTO_MINUTES) else None
    return last if last.clock_type == clock_type and age < timedelta(seconds=REPEAT_SAME_TYPE_SECONDS) else None


def _repeat_answer(last: ClockEvent) -> dict:
    out = _event_dict(last)
    label = "上班" if last.clock_type == "in" else "下班"
    out.update(duplicate=True, message=f"已于 {str(last.clock_time)[:5]} {label}打卡，没有再记一次")
    return out


def _early_out_question(db: Session, employee: Employee, now: datetime) -> Optional[dict]:
    """R3: a scanned clock-out 10–30 minutes after the clock-in is asked again (the tablet sends choice confirm_out)."""
    last = _latest_event(db, employee.id)
    if last is not None and last.clock_type != "in":
        last = None
    if last is not None:   # the shift's own clock-in: a 换包 or the return from a break is never its start (1.1)
        last = _shift_start(db, last)
    age = _age(db, last, now) if last is not None else None
    if age is None or not timedelta(minutes=REPEAT_AUTO_MINUTES) <= age < timedelta(minutes=EARLY_OUT_CONFIRM_MINUTES):
        return None
    return {"needs_choice": True, "code": "early_out", "employee_id": employee.id, "name": employee.name,
            "emp_no": employee.emp_no, "choices": [{"value": CONFIRM_OUT, "label": "确认下班"}],
            "message": f"{employee.name} {str(last.clock_time)[:5]} 才上班（{int(age.total_seconds() // 60)} 分钟前）：确认现在下班？"}


def _punch(db: Session, employee: Employee, clock_type: str, warehouse: Warehouse, assignments: list, now: datetime, *,
           latitude: Optional[float], longitude: Optional[float], accuracy_m: Optional[float], distance_m: Optional[float],
           method: str, recorded_by: Optional[str] = None, new_shift: bool = False, unassigned: bool = False,
           reason: Optional[str] = None, package_id: Optional[int] = None, alert: bool = True,
           work_date: Optional[date] = None, switch_to: Optional[str] = None, auto: bool = False,
           break_out: bool = False) -> dict:
    """Shared by GPS, QR and team-leader clocking: sequence checks, night shifts, assignment link; clocking out ends open work.
    new_shift: the person chose 「今天上班」 over an open clock-in of yesterday (0.13) — it is not taken for the night shift.
    unassigned (0.6 / K3, a clock-in): recorded at a site not on the person's sites that day → 待归属 + red alert; reason
    says why (default REASON_NO_PLACEMENT). A clock-out always takes the 待归属 state (and HR's decision) of the clock-in
    it closes.
    package_id (B2-M3 / B2-P2): the work package the punch names (tablet / QR / roll call choice). Several placements of
    the person at this warehouse on other packages cover the day and the punch names none of them → the clock-in is not
    linked (no placement, no package) and goes to 待归属 with REASON_SEVERAL: HR assigns it.
    alert False (R3-P1): the 待归属 alert waits — the person can still tap the package within PICK_WINDOW_SECONDS; the
    clock-out of a shift still waiting sends it. work_date (R3-P2, a 换包 clock-in): the work date of the shift it
    continues. switch_to (R3-P4): the package a 换包 goes to, kept in the 待归属 note of that segment.
    auto (1.6): the type was decided by the system (tablet badge, site QR) — R2 instead of R1. A repeat returns the
    existing punch with duplicate=True and records nothing.
    break_out (1.1, a clock-out): starts a break — the shift and its open work go on; the next clock-in continues it."""
    if switch_to is None and work_date is None:   # a 换包 closes and reopens on purpose
        repeat = _repeat_of(db, employee, clock_type, now, auto)
        if repeat is not None:
            return _repeat_answer(repeat)
    if clock_type == "in":
        # 岗前准备 (services/prestart): an own site worker's first shift waits until the onboarding papers, trainings
        # and PPE are done in the system, every own newcomer's until the Sofortmeldung and the ID notice are recorded;
        # HR and the site leads are told
        from backend.services import prestart
        missing = prestart.first_shift_blockers(db, employee, now.date())
        if missing:
            prestart.notify_refused(db, employee, warehouse.code if warehouse is not None else None, missing, now)
            raise HTTPException(409, {"code": prestart.PRESTART_CODE, "message": prestart.refusal(missing),
                                      "blockers": missing})
    last_event = db.scalar(
        select(ClockEvent)
        .where(ClockEvent.voided_at.is_(None), ClockEvent.employee_id == employee.id, ClockEvent.work_date == now.date())
        .order_by(ClockEvent.work_date.desc(), ClockEvent.order_key.desc())
    )
    if last_event is None and not new_shift:
        # Night shift: clocked in yesterday evening, clocking out after midnight.
        last_event = _open_previous_day_in(db, employee.id, now)
    shift_date = last_event.work_date if (clock_type == "out" and last_event and last_event.clock_type == "in") else now.date()
    if clock_type == "in" and work_date is not None:
        shift_date = work_date
    elif clock_type == "in" and not new_shift:
        # 1.1: back from a break, or in again within 2 h of the clock-out → the same shift and its work date
        from backend.services import shifts
        shift_date = shifts.continue_date(db, employee.id, now) or shift_date
    expected_type = "out" if last_event and last_event.clock_type == "in" else "in"
    if clock_type != expected_type:
        expected_label = "下班" if expected_type == "out" else "上班"
        raise HTTPException(409, f"当前打卡顺序无效，请先进行{expected_label}打卡")
    if clock_type == "out" and last_event and last_event.warehouse_code != warehouse.code:
        raise HTTPException(409, "下班打卡仓库必须与本次上班打卡仓库一致，请先在原仓库下班")

    if clock_type == "in":
        from backend.services.short_term import check_new_day
        check_new_day(db, employee, shift_date)  # short-term workers: no new day beyond 70 working days
        assignment, unassigned, reason = _link_clock_in(db, employee, warehouse.code, assignments, package_id, shift_date,
                                                        unassigned, reason)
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
    if clock_type == "out" and break_out:
        event.reason = "break"
    if clock_type == "in":
        event.unassigned_site = bool(unassigned)
        if unassigned:
            note = reason or REASON_NO_PLACEMENT
            event.site_resolution_note = (_with_switch_target(note, switch_to) if switch_to else note)[:300]   # why it waits
    elif last_event is not None and last_event.unassigned_site:
        # the shift's 待归属 state is decided at its clock-in; HR's decision (if any) covers the clock-out too
        event.unassigned_site = True
        event.site_resolution, event.site_resolution_note = last_event.site_resolution, last_event.site_resolution_note
        event.site_resolved_by, event.site_resolved_at = last_event.site_resolved_by, last_event.site_resolved_at
    db.add(event)
    if clock_type == "out" and not break_out:   # 1.1: a break does not end the work timing
        from backend.services.work_jobs import end_open_sessions
        end_open_sessions(db, employee.id, "clock_out")
    if clock_type == "in":
        _supplier_punch_alert(db, employee, event, now)   # 0.17 (a): recorded, never refused
    if event.unassigned_site and event.site_resolution is None and alert:
        _unassigned_alert(db, employee, event, now)       # 0.6 / K3: recorded, never refused
    db.commit()
    from backend.services.live_issues import invalidate
    invalidate()
    db.refresh(event)
    return _event_dict(event)


def _link_clock_in(db: Session, employee: Employee, code: str, assignments: list, package_id: Optional[int], day: date,
                   unassigned: bool, reason: Optional[str]) -> tuple[Optional[WorkAssignment], bool, Optional[str]]:
    """(placement or None, unassigned, reason) of a clock-in at warehouse ``code`` on work day ``day`` — the link and
    blocker logic of _punch; R3-P1: the package tap after the scan (attach_package) re-runs it for the chosen package."""
    matching = [row for row in assignments if (row.warehouse_code or "").upper() == (code or "").upper()]
    named = [row for row in matching if package_id and row.work_package_id == package_id]
    candidates = named or matching
    if unassigned:
        return None, True, reason      # 待归属: HR decides which placement (if any) the shift belongs to
    if _several_packages(candidates):
        return None, True, REASON_SEVERAL
    assignment = sorted(candidates, key=lambda row: (row.effective_from, row.id), reverse=True)[0] if candidates else None
    if assignment is not None:
        # F-P2 (clock half): the placement breaks the 0.3 rules that day → recorded, not linked, 待归属 with the reasons
        from backend.models.domain import WorkPackage
        blockers = _placement_blockers(db, employee, assignment, db.get(WorkPackage, assignment.work_package_id), day)
        if blockers:
            return None, True, (REASON_BLOCKED + "：" + "；".join(dict.fromkeys(b.text for b in blockers)))[:300]
    return assignment, False, reason


def _offer_pick(db: Session, employee: Employee, result: dict, choices: list[dict]) -> None:
    """R3-P1: a clock-in recorded as 待归属 because the person has several packages here and named none — the answer
    carries the event and the buttons; a tap within PICK_WINDOW_SECONDS attaches the package (attach_package)."""
    if not choices or not result.get("unassigned_site") or _reason_key(result.get("site_reason")) != REASON_SEVERAL:
        return
    result.update(needs_package=True, event_id=result["id"], package_choices=choices, pick_seconds=PICK_WINDOW_SECONDS,
                  last_package_id=_last_package_id(db, employee.id, result["warehouse_code"], choices), message=PICK_NOTE)


def attach_package(db: Session, employee: Employee, event_id: int, package_id: int, now: datetime, *,
                   recorded_by: Optional[str] = None, warehouse_code: Optional[str] = None) -> dict:
    """R3-P1: the package tap after a scan that was recorded at once as 待归属 (REASON_SEVERAL). Only this person's
    latest clock event, a clock-in still waiting for that reason, at most PICK_WINDOW_SECONDS old; the package must be
    one of the person's packages at that warehouse that work day. The link and blocker logic of the punch runs again
    (_link_clock_in): linked to the placement, or still 待归属 with the rule reasons of the chosen package."""
    from backend.models.audit_log import AuditLog
    from backend.models.domain import WorkPackage
    event = db.get(ClockEvent, event_id)
    if event is None or event.voided_at is not None or event.employee_id != employee.id or event.clock_type != "in":
        raise HTTPException(404, "这条上班打卡不是这个人的，不能挂工作包")
    code = (event.warehouse_code or "").strip().upper()
    if warehouse_code and code != warehouse_code.strip().upper():
        raise HTTPException(409, f"这条上班打卡在 {code}，不在 {warehouse_code.strip().upper()}")
    latest = db.scalar(select(ClockEvent.id).where(ClockEvent.voided_at.is_(None), ClockEvent.employee_id == employee.id)
                       .order_by(ClockEvent.work_date.desc(), ClockEvent.order_key.desc()).limit(1))
    if latest != event.id:
        raise HTTPException(409, "这一班后面已经有别的打卡了：这一班照常记着，标「待归属」，HR 会归到对的工作包")
    if not event.unassigned_site or event.site_resolution is not None \
            or _reason_key(event.site_resolution_note) != REASON_SEVERAL:
        raise HTTPException(409, "这一班已经挂上工作包（或已经交给 HR 处理），不用再选")
    age = (now.astimezone(timezone.utc).replace(tzinfo=None) - event.created_at) if event.created_at else None
    if age is None or age > timedelta(seconds=PICK_WINDOW_SECONDS):
        raise HTTPException(409, "已经超过 2 分钟：这一班照常记着上班，标「待归属」，HR 会归到对的工作包")
    if package_id not in {c["work_package_id"] for c in _package_choices(db, employee, code, event.work_date)}:
        raise HTTPException(422, "只能选这一天在这个仓有驻场的工作包")
    assignments = _active_assignments(db, employee, event.work_date)
    assignment, unassigned, reason = _link_clock_in(db, employee, code, assignments, package_id, event.work_date,
                                                    False, None)
    if assignment is None and not unassigned:
        raise HTTPException(422, "只能选这一天在这个仓有驻场的工作包")
    if unassigned:
        event.site_resolution_note = (reason or REASON_NO_PLACEMENT)[:300]   # the chosen package breaks the 0.3 rules
    else:
        event.work_assignment_id, event.work_package_id = assignment.id, assignment.work_package_id
        event.unassigned_site, event.site_resolution_note = False, None
    pkg = db.get(WorkPackage, package_id)
    db.add(AuditLog(username=recorded_by or "self", user_display=recorded_by or employee.name, action="clock_package_pick",
                    target_table="clock_events", target_id=str(event.id),
                    detail=f"{employee.emp_no} {employee.name} {event.work_date} {str(event.clock_time)[:5]} 在 {code} 上班，"
                           f"{int(age.total_seconds())} 秒后点选工作包 {pkg.package_no if pkg else package_id}"
                           + ("：这个包当天违反派驻规则，这一班仍待归属" if unassigned else "，已挂上")))
    if unassigned:
        _unassigned_alert(db, employee, event, now)
    db.commit()
    from backend.services.live_issues import invalidate
    invalidate()
    db.refresh(event)
    out = _event_dict(event)
    out.update(picked=True, linked=not unassigned, package_no=pkg.package_no if pkg else None)
    return out


class PickIn(BaseModel):
    event_id: int
    work_package_id: int


@router.post("/pick")
def pick_package(body: PickIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """R3-P1 on the phone: the package for the worker's own clock-in just recorded as 待归属 (within 2 minutes)."""
    employee = _resolve_employee(user, db, lock=True)
    return attach_package(db, employee, body.event_id, body.work_package_id, datetime.now(OPERATIONAL_TIMEZONE))


# ── package buttons and 「换包」 (F-P6; lead's decision on issue #128 topic 3, short term) ──────────────────────────────────
# A person with placements on several packages at one warehouse on one day (K2, e.g. Werk of client A + Dienst of client B)
# picks the package on the tablet or the phone before the punch: the last used one is pre-selected and one tap confirms it;
# it is never sent without that tap. Without a choice the punch is still recorded, as 待归属 (REASON_SEVERAL, HR assigns it;
# the alert at most once per person and week). During the shift 「换包」 records a switch — a clock-out and a clock-in at
# the same minute, both clock_method 'switch' — so the shift falls into one segment per package; services/clock_drafts
# drafts one timesheet per segment, and each package gets its own hours (never one client for the whole day).
# GET  /package-choices?warehouse_code=  the phone: the buttons for this warehouse, the pre-selection, the open clock-in
# POST /switch                           the phone: 换包 of the worker's own open shift
# POST /kiosk/switch                     the tablet: badge (+ the package; without it the tablet gets the buttons first);
#                                        R3-P5: no open shift → recorded as a normal clock-in
# POST /pick, POST /kiosk/pick           R3-P1: the package tapped within 2 minutes after a scan recorded as 待归属
# Round 4: a 换包 keeps the work date of the shift (R3-P2), is refused while the 0.13 choice is pending (R3-P3), and its
# segment waits in the queue on its own (R3-P4).


@router.get("/package-choices")
def package_choices(warehouse_code: str = Query(..., min_length=1, max_length=10),
                    user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    employee = _resolve_employee(user, db)
    now = datetime.now(OPERATIONAL_TIMEZONE)
    code = warehouse_code.strip().upper()
    closing = _clock_in_to_close(db, employee.id, now)
    # R3-P3: while the 0.13 choice is pending (a shift of an earlier day open > 10 h) there is no 换包, only the choice
    choice_pending = _open_shift_choice_pending(db, employee, now)
    open_here = not choice_pending and closing is not None and (closing.warehouse_code or "").strip().upper() == code
    # during the shift the buttons are the 换包 targets of the shift's work date (R3-P2), else today's packages
    choices = _package_choices(db, employee, code, closing.work_date if open_here else now.date())
    return {"warehouse_code": code, "package_choices": choices,
            "last_package_id": _last_package_id(db, employee.id, code, choices) if choices else None,
            "open_clock_in": open_here, "current_package_id": closing.work_package_id if open_here else None,
            "open_shift_choice": choice_pending, "note": CHOOSE_PACKAGE_NOTE if choices else None}


def _open_shift_choice_pending(db: Session, employee: Employee, now: datetime) -> bool:
    """0.13: a scan now would ask 「昨天的班下班 / 今天上班」 (a shift of an earlier day open > 10 h and ≤ 16 h)."""
    open_shift = _open_shift_before_today(db, employee.id, now)
    return open_shift is not None and OPEN_SHIFT_CHOICE_HOURS < open_shift[1] <= NIGHT_SHIFT_MAX_HOURS


class SwitchIn(BaseModel):
    work_package_id: int
    warehouse_code: Optional[str] = Field(default=None, max_length=10)   # the warehouse of the open clock-in (checked)


class KioskSwitchIn(BaseModel):
    warehouse_code: str = Field(min_length=1, max_length=10)
    badge: str = Field(min_length=1, max_length=60)
    work_package_id: Optional[int] = None   # None: the tablet gets the buttons first (needs_package), nothing is recorded


def _switch_state(db: Session, employee: Employee, code: Optional[str], now: datetime) -> tuple[ClockEvent, list[dict]]:
    """(the open clock-in, the package buttons) for a 换包 now at ``code`` (None = where the open clock-in is)."""
    closing = _clock_in_to_close(db, employee.id, now)
    if closing is None:
        raise HTTPException(409, f"{employee.name} 现在没有上班打卡：先上班打卡，再换包")
    if _open_shift_choice_pending(db, employee, now):
        # R3-P3: a 换包 would close the over-10-hour shift without the 0.13 choice and without the 漏打下班卡 task
        raise HTTPException(409, f"{employee.name} 上一班开了超过 {OPEN_SHIFT_CHOICE_HOURS} 小时：先选「昨天的班下班 / 今天上班」，"
                                 "再换包。什么都没有记")
    here = (closing.warehouse_code or "").strip().upper()
    if code and here != code.strip().upper():
        raise HTTPException(409, f"{employee.name} 现在在 {here} 上班，不在 {code.strip().upper()}：换包只能在上班打卡的仓")
    choices = _package_choices(db, employee, here, closing.work_date)   # R3-P2: the shift's work date
    if not choices:
        raise HTTPException(409, f"{employee.name} 今天在 {here} 只有一个工作包（或没有驻场），不用换包。"
                                 "给别的甲方干活要先在「驻场编制」有那个工作包的驻场")
    return closing, choices


def package_switch(db: Session, employee: Employee, package_id: int, now: datetime, *,
                   recorded_by: Optional[str] = None, warehouse_code: Optional[str] = None) -> dict:
    """换包: the open shift ends on its package and a new segment starts on ``package_id`` at the same minute. Checked
    before anything is recorded (open clock-in here, the package is one of today's placements here, not the current one,
    the short-term limit for the new segment's day); the new segment is linked like any clock-in (待归属 when that
    placement breaks the 0.3 rules that day)."""
    from backend.models.audit_log import AuditLog
    from backend.models.domain import WorkPackage
    from backend.services.short_term import check_new_day
    closing, choices = _switch_state(db, employee, warehouse_code, now)
    if package_id not in {c["work_package_id"] for c in choices}:
        raise HTTPException(422, "只能换到今天在这个仓有驻场的工作包")
    if closing.work_package_id == package_id:
        raise HTTPException(409, "这一班已经在这个工作包上，不用换")
    # R3-P2: the new segment continues the shift — it keeps the work date of the clock-in it closes (a night shift switched
    # after midnight stays one work day: one § 4 break, no false § 5 rest, one short-term day)
    day = closing.work_date
    check_new_day(db, employee, day)   # 409 here leaves the open shift as it is
    warehouse = db.scalar(select(Warehouse).where(Warehouse.code == closing.warehouse_code))
    if warehouse is None:
        raise HTTPException(409, "上班打卡的仓库不存在")
    assignments = _active_assignments(db, employee, day)
    unassigned, _ = _site_status(db, employee, warehouse.code, now, "in", assignments)
    from_id = closing.work_package_id
    names = {p.id: p.package_no for p in db.scalars(select(WorkPackage).where(
        WorkPackage.id.in_([i for i in (from_id, package_id) if i]))).all()}
    kw = dict(latitude=None, longitude=None, accuracy_m=None, distance_m=None, method="switch", recorded_by=recorded_by)
    _punch(db, employee, "out", warehouse, assignments, now, **kw)
    started = _punch(db, employee, "in", warehouse, assignments, now, unassigned=bool(unassigned), package_id=package_id,
                     work_date=day, switch_to=names.get(package_id) or f"#{package_id}", **kw)
    db.add(AuditLog(username=recorded_by or "self", user_display=recorded_by or employee.name, action="clock_package_switch",
                    target_table="clock_events", target_id=str(started["id"]),
                    detail=f"{employee.emp_no} {employee.name} {now:%Y-%m-%d %H:%M} 在 {warehouse.code} 换包："
                           f"{names.get(from_id, '待归属') if from_id else '待归属'} → {names.get(package_id, package_id)}"
                           + ("（新的一段待归属）" if started["unassigned_site"] else "")))
    db.commit()
    out = {"switched": True, "clock_time": started["clock_time"], "warehouse_code": warehouse.code,
           "from_package_id": from_id, "to_package_id": package_id, "to_package_no": names.get(package_id),
           "linked": started["work_package_id"] == package_id, "unassigned_site": started["unassigned_site"]}
    if started.get("site_note"):
        out["site_note"] = started["site_note"]
    return out


@router.post("/switch")
def switch_package(body: SwitchIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """换包 on the worker's own phone during the shift."""
    employee = _resolve_employee(user, db, lock=True)
    return package_switch(db, employee, body.work_package_id, datetime.now(OPERATIONAL_TIMEZONE),
                          warehouse_code=body.warehouse_code)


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
        .order_by(ClockEvent.work_date.desc(), ClockEvent.order_key.desc())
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
    last = db.scalar(select(ClockEvent).where(ClockEvent.voided_at.is_(None), ClockEvent.employee_id == employee.id, ClockEvent.work_date == now.date())
                     .order_by(ClockEvent.work_date.desc(), ClockEvent.order_key.desc())) or _open_previous_day_in(db, employee.id, now)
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
    if db.scalar(select(ClockEvent.id).where(ClockEvent.voided_at.is_(None), ClockEvent.employee_id == employee_id, ClockEvent.work_date == now.date()).limit(1)):
        return None
    last = db.scalar(select(ClockEvent).where(ClockEvent.voided_at.is_(None), ClockEvent.employee_id == employee_id, ClockEvent.work_date < now.date())
                     .order_by(ClockEvent.work_date.desc(), ClockEvent.order_key.desc()).limit(1))
    if last is None or last.clock_type != "in":
        return None
    hours = _hours_open(last, now, db)
    return (last, hours) if hours is not None else None


def _hours_open(event: ClockEvent, now: datetime, db: Optional[Session] = None) -> Optional[float]:
    """Hours since ``event``; with ``db`` since the start of its shift (a 换包 clock-in continues the shift, R3-P2/P3)."""
    event = _shift_start(db, event) if db is not None else event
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


def _choice_detail(db: Session, employee: Employee, code: str, now: datetime, need: OpenShiftChoiceNeeded) -> dict:
    """need.detail() for a scan at warehouse ``code``. R-P7: 「今天上班」 is offered only when it would be recorded here —
    without an employment today only 「昨天的班下班」 is left; at a site that is not the person's today the message says
    that 「今天上班」 is recorded as 待归属 (0.6 / K3), never refused."""
    detail = need.detail()
    start_today = _site_status(db, employee, code, now, "in")[0]
    if start_today is None or (employee.leave_date and employee.leave_date < now.date()):
        detail["choices"] = [c for c in detail["choices"] if c["value"] == CLOSE_PREVIOUS]
        detail["message"] += "。今天不能在这里上班打卡（劳动关系已结束或今天没有用工关系），只能给昨天的班下班"
    elif start_today:
        detail["message"] += f"。选「今天上班」会照常记录，标为「待归属」：{code} 今天没有驻场"
        detail["start_today_unassigned"] = True
    return detail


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
    if stale.voided_at is not None:
        return False
    following = db.scalar(select(ClockEvent).where(ClockEvent.voided_at.is_(None),
        ClockEvent.employee_id == stale.employee_id, ClockEvent.work_date == stale.work_date, ClockEvent.order_key > stale.order_key)
        .order_by(ClockEvent.work_date, ClockEvent.order_key).limit(1))
    if following is not None and following.clock_type == "out":
        return False
    return db.scalar(select(Timesheet.id).where(
        Timesheet.employee_id == stale.employee_id, Timesheet.work_date == stale.work_date,
        Timesheet.approval_status != "rejected").limit(1)) is None


def escalate_missing_clock_out_tasks(db: Session, now: Optional[datetime] = None) -> int:
    """Hourly job (services/terminations._run_due_jobs): every 「漏打下班卡」 task older than 48 h whose shift is still
    open goes to HR as an urgent task, once (the escalation subject carries the same #<clock_event_id>). Returns the
    number of escalations. The same hourly run re-checks the switch 「只凭驻场进场」 (B2-P11, services/sites.
    alert_new_blocking_rows: from the effective date on, new blocking rows of the report → one HR alert; F-P8: before it,
    rows that will be blocked from the effective date → one HR warning per row); it has its own error handling so it
    never stops the escalation."""
    try:
        site_rules.alert_new_blocking_rows(db, now.date() if now is not None else None)
    except Exception as exc:  # noqa: BLE001 — a housekeeping check must not stop the escalation
        db.rollback()
        print(f"⚠ HR job site-access switch re-check failed: {type(exc).__name__}: {exc}")
    return _escalate_missing_clock_out_tasks(db, now)


def _escalate_missing_clock_out_tasks(db: Session, now: Optional[datetime] = None) -> int:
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
    now = datetime.now(OPERATIONAL_TIMEZONE)
    try:
        out["next"], _ = _auto_clock_type(db, employee, now)
        if _site_status(db, employee, code.warehouse_code, now, out["next"])[0]:
            out.update(unassigned_site=True, site_note=UNASSIGNED_NOTE)   # 0.6 / K3: recorded as 待归属, not refused
        elif out["next"] == "in":
            # B2-M3 / F-P6: several placements here on other packages — the phone shows the buttons (last used
            # pre-selected, one tap confirms); without a choice (work_package_id) the shift is 待归属
            choices = _package_choices(db, employee, code.warehouse_code, now.date())
            if choices:
                out.update(site_note=CHOOSE_PACKAGE_NOTE, package_choices=choices,
                           last_package_id=_last_package_id(db, employee.id, code.warehouse_code, choices))
        else:
            # F-P6: during the shift at this warehouse the phone also offers 「换包」 (POST /clock/switch)
            closing = _clock_in_to_close(db, employee.id, now)
            if closing is not None and (closing.warehouse_code or "").upper() == code.warehouse_code.upper():
                choices = _package_choices(db, employee, code.warehouse_code, closing.work_date)   # R3-P2
                if choices:
                    out.update(switch_choices=choices, current_package_id=closing.work_package_id)
    except OpenShiftChoiceNeeded as need:   # 0.13: the phone shows 「昨天的班下班 / 今天上班」
        out.update(next="choose", **{k: v for k, v in _choice_detail(db, employee, code.warehouse_code, now, need).items()
                                     if k != "code"})
    return out


class QrPunchIn(BaseModel):
    token: str = Field(min_length=8, max_length=80)
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    accuracy_m: Optional[float] = None
    choice: Optional[Literal["close_previous", "start_today"]] = None   # 0.13: answer to next == "choose"
    work_package_id: Optional[int] = None   # B2-M3: the package chosen when the person has several at this warehouse
    # R3-P1: no package picked → recorded at once (待归属); the answer carries event_id + the buttons for POST /clock/pick
    ask_package: bool = False


@router.post("/qr")
def qr_punch(body: QrPunchIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    code = _qr(db, body.token)
    employee = _resolve_employee(user, db, lock=True)
    now = datetime.now(OPERATIONAL_TIMEZONE)
    try:
        clock_type, stale = _auto_clock_type(db, employee, now, body.choice)
    except OpenShiftChoiceNeeded as need:
        raise HTTPException(409, _choice_detail(db, employee, code.warehouse_code, now, need))
    if employee.leave_date and employee.leave_date < now.date() and clock_type == "in":
        raise HTTPException(403, "劳动关系已结束，不能再打卡上班")
    warehouse = db.scalar(select(Warehouse).where(Warehouse.code == code.warehouse_code, Warehouse.status == "active"))
    if warehouse is None:
        raise HTTPException(409, "该仓库已停用")
    assignments = _active_assignments(db, employee, now.date())
    unassigned, _ = _site_status(db, employee, warehouse.code, now, clock_type, assignments)
    if unassigned is None:   # 0.6 / K3: only without an employment that day; otherwise recorded as 待归属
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
    choices = (_package_choices(db, employee, warehouse.code, now.date(), assignments)
               if clock_type == "in" and not unassigned and body.work_package_id is None and body.ask_package else [])
    result = _punch(db, employee, clock_type, warehouse, assignments, now, latitude=latitude, longitude=longitude,
                    accuracy_m=accuracy_m, distance_m=distance_m, method=method, new_shift=stale is not None,
                    unassigned=bool(unassigned), package_id=body.work_package_id, alert=not choices, auto=True)
    if result.get("duplicate"):   # 1.6 R2: nothing new recorded
        db.rollback()
        return {**result, "warehouse_name": warehouse.name}
    _offer_pick(db, employee, result, choices)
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
    work_package_id: Optional[int] = None   # B2-M3: the package the group works on (several placements at this warehouse)


@router.post("/roll-call")
def roll_call(body: RollCallIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Team leader clocks a group in or out. Each worker is checked on their own; the result lists who failed and why.
    B2-P4 (0.6 step 1, K3): a team leader's roll call records like the tablet — the warehouse must be one of the team
    leader's sites, but people outside their packages are no longer refused as a batch: a person employed that day is
    recorded, a clock-in of someone outside the team as 待归属 (recorded_by = the team leader, REASON_OUTSIDE_TEAM); a
    person without an employment that day goes into ``failed`` on their own and the others are still recorded."""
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
    # B2-P4: no batch-wide require_team_member any more (one outsider made the whole batch 403, nothing was recorded)
    team = team_leader_scope(db, user)
    actor = user.display_name or user.username
    ids = list(dict.fromkeys(body.employee_ids))
    # F-P7: the answer names only people the caller can already see — in their employee scope, or on this site's people
    # list (site_people: this warehouse is one of the person's sites today), never someone outside a team leader's
    # packages; anyone else is still recorded (K3) but listed by id and status only, so names cannot be read out by ids
    named = set(db.scalars(scoped_employee_related(select(Employee.id).where(Employee.id.in_(ids)), user, Employee.id)).all())
    done, failed = [], []
    for employee_id in ids:
        employee = db.scalar(select(Employee).where(Employee.id == employee_id, Employee.status == "active").with_for_update())
        if employee is None:
            failed.append({"employee_id": employee_id, "status": "not_found", "error": "员工不存在或已停用"})
            continue
        outsider = team is not None and employee.id not in team["employee_ids"]
        visible = not outsider and (employee.id in named or code in site_rules.sites_on(db, employee, when.date()))
        who = {"employee_id": employee_id, "name": employee.name} if visible else {"employee_id": employee_id}
        assignments = _active_assignments(db, employee, when.date())
        unassigned, closing = _site_status(db, employee, code, when, body.clock_type, assignments)
        if outsider:
            # someone outside the team leader's packages: recorded when employed that day (as 待归属 for a clock-in)
            if not site_rules.employed_on(employee, closing.work_date if closing is not None else when.date()):
                failed.append({**who, "status": "not_employed", "error": f"{when:%Y-%m-%d} 没有用工关系，不能代打卡"})
                continue
            if body.clock_type == "in" or unassigned is None:
                unassigned = True
        if unassigned is None:   # 0.6 / K3: only without an employment that day; otherwise recorded as 待归属
            failed.append({**who, "status": "not_employed", "error": f"未分配到 {code}" if visible else
                           f"{when:%Y-%m-%d} 没有用工关系，不能代打卡"})
            continue
        if employee.leave_date and employee.leave_date < when.date() and body.clock_type == "in":
            failed.append({**who, "status": "not_employed", "error": "劳动关系已结束，不能再打卡上班" if visible else
                           f"{when:%Y-%m-%d} 没有用工关系，不能代打卡"})
            continue
        # people-4: 上班 while a clock-in of an earlier day is open > 10 h → today's clock-in + correction task
        stale = _open_shift_left_behind(db, employee, when) if body.clock_type == "in" else None
        try:
            reason = REASON_OUTSIDE_TEAM if outsider and body.clock_type == "in" else None
            event = _punch(db, employee, body.clock_type, warehouse, assignments, when, latitude=None, longitude=None,
                           accuracy_m=None, distance_m=None, method="leader", recorded_by=actor, new_shift=stale is not None,
                           unassigned=bool(unassigned), reason=reason, package_id=body.work_package_id)
            item = {**who, "status": "recorded_unassigned" if event.get("unassigned_site") else "recorded",
                    "clock_time": event["clock_time"]}
            if event.get("unassigned_site"):
                item.update(unassigned_site=True, site_note=event.get("site_note") or UNASSIGNED_NOTE)
                if event.get("site_reason") and visible:
                    item["site_reason"] = event["site_reason"]
            if stale is not None:
                _missing_clock_out_task(db, employee, stale, when, f"组长代打卡 · {actor}")
                db.commit()
                if visible:
                    item["missing_clock_out"] = _open_shift_dict(stale, _hours_open(stale, when) or 0)
            if not visible:
                _roll_call_outsider_audit(db, user, employee, code, body.clock_type, event)
            done.append(item)
        except HTTPException as exc:
            db.rollback()
            if visible:
                failed.append({**who, "status": "failed", "error": exc.detail})
            else:
                # R3-P6: the refusal text can name the person or tell personnel details (e.g. the short-term limit) —
                # the caller gets a general text, HR the reason (audit + message)
                failed.append({**who, "status": "failed", "error": ROLL_CALL_OUTSIDER_REFUSED})
                _roll_call_outsider_refused(db, user, employee, code, body.clock_type, when, exc.detail)
    return {"clock_type": body.clock_type, "done": done, "failed": failed}


ROLL_CALL_OUTSIDER_REFUSED = "不能代打卡（原因已转给 HR）"


def _roll_call_outsider_refused(db: Session, user: User, employee: Employee, code: str, clock_type: str, when: datetime,
                                detail) -> None:
    """R3-P6: a roll call of someone outside the caller's scope that _punch refused — the reason goes to the audit log
    (clock_roll_call_outsider) and to HR, never to the caller."""
    from backend.models.audit_log import AuditLog
    from backend.models.message import SystemMessage
    reason = detail.get("message") if isinstance(detail, dict) else str(detail)
    kind = "上班" if clock_type == "in" else "下班"
    actor = user.display_name or user.username
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="clock_roll_call_outsider",
                    target_table="employees", target_id=str(employee.id),
                    detail=(f"{actor}（{user.role}）在 {code} 代打卡{kind}：{employee.emp_no} {employee.name} 不在他的人员范围内，"
                            f"没有记录：{reason}")[:2000]))
    subject = f"[代打卡没有记录] {employee.name}（{employee.emp_no}）{when:%Y-%m-%d} {code} {kind}"[:200]
    if not db.scalar(select(SystemMessage.id).where(SystemMessage.subject == subject).limit(1)):
        db.add(SystemMessage(sender="system", sender_display="打卡", recipient_role="hr", subject=subject, msg_type="notice",
                             priority="high",
                             body=(f"{actor}（{user.role}）{when:%Y-%m-%d %H:%M} 在 {code} 给 {employee.name}（{employee.emp_no}）"
                                   f"代打卡{kind}，系统没有记录：{reason}。他不在这个账号的人员范围内，代打卡的人只看到"
                                   "「不能代打卡（原因已转给 HR）」。请 HR 核对，需要时和本人、现场负责人联系。")))
    db.commit()


def _roll_call_outsider_audit(db: Session, user: User, employee: Employee, code: str, clock_type: str, event: dict) -> None:
    """F-P7: a roll call of someone outside the caller's employee scope is recorded (K3) and kept in the audit log, so HR
    sees who entered it for whom."""
    from backend.models.audit_log import AuditLog
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="clock_roll_call_outsider",
                    target_table="clock_events", target_id=str(event.get("id")),
                    detail=f"{user.display_name or user.username}（{user.role}）在 {code} 代打卡"
                           f"{'上班' if clock_type == 'in' else '下班'}：{employee.emp_no} {employee.name} 不在他的人员范围内"
                           + ("，已记为待归属" if event.get("unassigned_site") else "")))
    db.commit()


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
    choice: Optional[Literal["close_previous", "start_today", "confirm_out"]] = None   # confirm_out: 1.6 R3
    break_answer: Optional[Literal["yes", "no", "other"]] = None   # 1.7: 「Pause genommen?」 with the clock-out scan
    break_minutes: Optional[int] = Field(default=None, ge=0, le=240)
    work_package_id: Optional[int] = None   # B2-M3: the package chosen when the person has several at this warehouse
    # F-P6 / R3-P1: the tablet can show the package buttons — a clock-in of a person with several packages here and no
    # work_package_id is recorded at once as 待归属 and comes back with needs_package, its event_id and the buttons; a tap
    # within 2 minutes attaches the package (POST /kiosk/pick). Without the flag (an older tablet) it is recorded as
    # 待归属 too, with the alert at once. A scan is never lost.
    ask_package: bool = False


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
    # 0.6 / K3: a badge scan on the site tablet is the worker's own punch — recorded even when the signed-in team leader
    # does not lead this person (before: 403 只能操作派驻到你负责工作包的人员), as 待归属 when the site is not theirs
    employee = db.scalar(select(Employee).where(Employee.id == employee.id).with_for_update())
    assignments = _active_assignments(db, employee, now.date())
    # people-3: the clock-out of an open shift is also allowed where its clock-in was (placements of its work day);
    # 0.6: anyone employed today is recorded at any enabled warehouse
    if _site_status(db, employee, code, now, "out", assignments)[0] is None and not site_rules.employed_on(employee, now.date()):
        raise HTTPException(403, f"{employee.name} 没有被分配到 {code}")
    try:
        clock_type, stale = _auto_clock_type(db, employee, now, body.choice)
    except OpenShiftChoiceNeeded as need:
        db.rollback()   # nothing recorded: the tablet asks and sends the badge again with the choice
        detail = {k: v for k, v in _choice_detail(db, employee, code, now, need).items() if k != "code"}
        return {"needs_choice": True, "employee_id": employee.id, "name": employee.name, "emp_no": employee.emp_no, **detail}
    if employee.leave_date and employee.leave_date < now.date() and clock_type == "in":
        raise HTTPException(403, "劳动关系已结束，不能再打卡上班")
    unassigned, _ = _site_status(db, employee, code, now, clock_type, assignments)
    if unassigned is None:
        raise HTTPException(403, f"{employee.name} 没有被分配到 {code}")
    # R3-P1: a person with several packages here who names none is recorded at once (待归属) — the next person's scan can
    # never drop it; the answer carries the buttons, a tap within 2 minutes attaches the package (POST /kiosk/pick)
    choices = (_package_choices(db, employee, code, now.date(), assignments)
               if clock_type == "in" and not unassigned and body.ask_package and body.work_package_id is None else [])
    by = f"现场平板 · {user.display_name or user.username}"
    if clock_type == "out" and body.choice != CONFIRM_OUT and (question := _early_out_question(db, employee, now)):
        db.rollback()   # 1.6 R3: nothing recorded; the tablet asks and sends the badge again with confirm_out
        return question
    event = _punch(db, employee, clock_type, warehouse, assignments, now, latitude=None, longitude=None,
                   accuracy_m=None, distance_m=None, method="kiosk", recorded_by=by, new_shift=stale is not None,
                   unassigned=bool(unassigned), package_id=body.work_package_id, alert=not choices, auto=True)
    if event.get("duplicate"):   # 1.6 R2: a second scan within 10 minutes records nothing
        db.rollback()
        return {"duplicate": True, "employee_id": employee.id, "name": employee.name, "emp_no": employee.emp_no,
                "clock_type": event["clock_type"], "clock_time": event["clock_time"], "event_id": event["id"],
                "message": event["message"]}
    out = {"employee_id": employee.id, "name": employee.name, "emp_no": employee.emp_no, "clock_type": clock_type,
           "clock_time": event["clock_time"], "unassigned_site": event["unassigned_site"],
           "work_package_id": event.get("work_package_id"), "event_id": event["id"]}
    if clock_type == "out":   # 1.7: the answer given with the scan, or the question (the clock-out is recorded anyway)
        out.update(_after_clock_out(db, event["id"], body.break_answer, body.break_minutes, "self", now))
    if event.get("site_note"):
        out["site_note"] = event["site_note"]
    offer = dict(event)
    _offer_pick(db, employee, offer, choices)
    if offer.get("needs_package"):
        out.update({k: offer[k] for k in ("needs_package", "package_choices", "pick_seconds", "last_package_id", "message")})
    if stale is not None:
        _missing_clock_out_task(db, employee, stale, now, by)
        db.commit()
        out["missing_clock_out"] = _open_shift_dict(stale, _hours_open(stale, now) or 0)
    return out


@router.post("/kiosk/switch")
def kiosk_switch(body: KioskSwitchIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """F-P6 「换包」 on the tablet: the badge without a package → the buttons (nothing recorded); with the package → the
    switch is recorded (clock-out + clock-in at the same minute, 平板 as recorder)."""
    return kiosk_switch_punch(db, user, body, datetime.now(OPERATIONAL_TIMEZONE))


def kiosk_switch_punch(db: Session, user: User, body: KioskSwitchIn, now: datetime) -> dict:
    code = _kiosk_code(db, user, body.warehouse_code).warehouse_code
    employee = kiosk_employee(db, body.badge)
    employee = db.scalar(select(Employee).where(Employee.id == employee.id).with_for_update())
    who = {"employee_id": employee.id, "name": employee.name, "emp_no": employee.emp_no}
    if body.work_package_id is None and _clock_in_to_close(db, employee.id, now) is None:
        # R3-P5: no open shift — this scan is not a 换包 but a normal clock-in, recorded like any badge scan (never lost)
        out = kiosk_punch(db, user, KioskBadgeIn(warehouse_code=code, badge=body.badge, ask_package=True), now)
        return {**out, "switch_fallback": True,
                "fallback_note": "现在没有上班打卡，不能换包：这次刷卡已按普通上班记录"}
    if body.work_package_id is None:
        closing, choices = _switch_state(db, employee, code, now)
        db.rollback()
        current = next((c for c in choices if c["work_package_id"] == closing.work_package_id), None)
        return {**who, "needs_package": True, "switch": True, "package_choices": choices,
                "current_package_id": closing.work_package_id,
                "message": f"{employee.name} 现在这一段在 {current['package_no'] if current else '待归属（没挂工作包）'}："
                           "点要换去的工作包，再点「确认换包」"}
    return {**who, **package_switch(db, employee, body.work_package_id, now,
                                    recorded_by=f"现场平板 · {user.display_name or user.username}", warehouse_code=code)}


class KioskPickIn(BaseModel):
    warehouse_code: str = Field(min_length=1, max_length=10)
    badge: str = Field(min_length=1, max_length=60)
    event_id: int
    work_package_id: int


@router.post("/kiosk/pick")
def kiosk_pick(body: KioskPickIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """R3-P1 on the tablet: the package tapped after the scan, for the clock-in it recorded as 待归属 (within 2 minutes;
    the event must be the latest clock event of that badge's person)."""
    return kiosk_pick_punch(db, user, body, datetime.now(OPERATIONAL_TIMEZONE))


def kiosk_pick_punch(db: Session, user: User, body: KioskPickIn, now: datetime) -> dict:
    code = _kiosk_code(db, user, body.warehouse_code).warehouse_code
    employee = kiosk_employee(db, body.badge)
    employee = db.scalar(select(Employee).where(Employee.id == employee.id).with_for_update())
    out = attach_package(db, employee, body.event_id, body.work_package_id, now,
                         recorded_by=f"现场平板 · {user.display_name or user.username}", warehouse_code=code)
    return {**out, "employee_id": employee.id, "name": employee.name, "emp_no": employee.emp_no}


# ── 1.7 休息申报 (A:A8, A§2.10, G09; Q5) ─────────────────────────────────────────────────────────────────────────────
# The clock-out that ends a shift asks 「Pause genommen: 30 min? ja / nein / andere」. The answer is the worker's own
# record; the team leader can declare for the group, every worker is told and may object within 48 h (then it counts as no
# answer). The draft adds the declared break to the clocked ones; 「nein」 or no answer books only the clocked breaks, the
# hours are not cut and a break short of § 4 ArbZG is an ArbZG finding. A clock-out is never held back by the question.
# POST /break-declaration                  the worker, for their own clock-out, within 48 h
# POST /kiosk/break-declaration            the site tablet, the badge's own latest clock-out, within 2 minutes
# POST /break-declaration/group            team leader / site manager: the group's clock-outs of one day at one warehouse
# POST /break-declaration/{event_id}/object the worker against a group declaration, within 48 h of it
BREAK_ANSWERS = ("yes", "no", "other")
BREAK_DECLARATION_WINDOW = timedelta(hours=48)
KIOSK_DECLARATION_WINDOW = timedelta(minutes=2)
BREAK_QUESTION_AFTER_MINUTES = 6 * 60


def _planned_break() -> int:
    from backend.services import settings_store
    return int(settings_store.get("planned_break_minutes") or 30)


def _check_break_answer(answer: Optional[str], minutes: Optional[int]) -> None:
    if answer is None:
        return
    if answer not in BREAK_ANSWERS:
        raise HTTPException(400, "休息申报只能是 yes / no / other")
    if answer == "other" and (minutes is None or not 0 <= int(minutes) <= 240):
        raise HTTPException(400, "选「其他」要填休息分钟数（0–240）")


def _shift_minutes(db: Session, event: ClockEvent) -> float:
    """Gross minutes of the shift a clock-out ends (UTC, first clock-in to this clock-out)."""
    from backend.services import shifts
    chunk = shifts.shift_events(db, event)
    times = shifts.instants(chunk)
    start = next((t for e, t in zip(chunk, times) if e.clock_type == "in"), None)
    end = next((t for e, t in zip(chunk, times) if e.id == event.id), None)
    return 0.0 if start is None or end is None else (end - start).total_seconds() / 60


def _redraft_day(db: Session, event: ClockEvent) -> bool:
    """Draft the day again with the new declaration when its timesheets are still untouched clock drafts. False when a
    timesheet of that day is past draft (HR corrects it in 「工时」). F-02 (T-06): a past day without any timesheet yet is
    drafted now, as the hourly job drafts every completed day up to yesterday; today waits for that job."""
    from backend.models.timesheet import Timesheet
    from backend.services.clock_drafts import draft_from_clock
    rows = db.scalars(select(Timesheet).where(Timesheet.employee_id == event.employee_id,
                                              Timesheet.work_date == event.work_date)).all()
    if not rows:
        if event.work_date < business_date():
            draft_from_clock(db, event.work_date, event.work_date, employee_ids=[event.employee_id], actor="break-declaration")
        return True
    if any(r.origin != "clock" or r.approval_status != "draft" for r in rows):
        return False
    for r in rows:
        db.delete(r)
    db.flush()
    draft_from_clock(db, event.work_date, event.work_date, employee_ids=[event.employee_id], actor="break-declaration")
    return True


def _declare_break(db: Session, event: ClockEvent, answer: str, minutes: Optional[int], by: str, now: datetime) -> dict:
    if event.clock_type != "out" or event.reason == "break":
        raise HTTPException(409, "只能申报下班卡（一个班结束时）的休息")
    event.break_declaration = answer
    event.declared_break_minutes = int(minutes) if answer == "other" else (_planned_break() if answer == "yes" else 0)
    event.break_declared_by, event.break_objection = by, None
    event.break_declared_at = now.astimezone(timezone.utc).replace(tzinfo=None)
    db.flush()
    redrafted = _redraft_day(db, event)
    db.commit()
    return {"event_id": event.id, "break_declaration": event.break_declaration,
            "declared_break_minutes": event.declared_break_minutes, "break_declared_by": by,
            "timesheet_needs_correction": not redrafted}


def _break_question(db: Session, event_id: int) -> dict:
    """The answer of a clock-out without a declaration: the question when the shift ran more than 6 hours."""
    event = db.get(ClockEvent, event_id)
    if event is None or event.voided_at is not None or event.clock_type != "out" or event.reason == "break" or event.break_declaration:
        return {}
    if _shift_minutes(db, event) <= BREAK_QUESTION_AFTER_MINUTES:
        return {}
    planned = _planned_break()
    return {"needs_break_declaration": True, "event_id": event.id, "planned_break_minutes": planned,
            "question": f"Pause genommen: {planned} min?",
            "break_choices": [{"value": "yes", "label": f"是（{planned} 分钟）"}, {"value": "no", "label": "没有休息"},
                              {"value": "other", "label": "其他时长"}]}


def _after_clock_out(db: Session, event_id: Optional[int], answer: Optional[str], minutes: Optional[int], by: str,
                     now: datetime) -> dict:
    """Shared by the phone and the tablet after a recorded clock-out: the answer given with it, or the question."""
    if not event_id:
        return {}
    event = db.get(ClockEvent, event_id)
    if event is None or event.voided_at is not None or event.clock_type != "out" or event.reason == "break":
        return {}
    if answer:
        return {"break": _declare_break(db, event, answer, minutes, by, now)}
    return _break_question(db, event_id)


class BreakDeclarationIn(BaseModel):
    event_id: int
    answer: Literal["yes", "no", "other"]
    minutes: Optional[int] = Field(default=None, ge=0, le=240)


@router.post("/break-declaration")
def declare_break(body: BreakDeclarationIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The worker declares the break of their own clock-out, within 48 hours."""
    return declare_own_break(db, user, body, datetime.now(OPERATIONAL_TIMEZONE))


def declare_own_break(db: Session, user: User, body: BreakDeclarationIn, now: datetime) -> dict:
    _check_break_answer(body.answer, body.minutes)
    employee = _resolve_employee(user, db)
    event = db.get(ClockEvent, body.event_id)
    if event is None or event.voided_at is not None or event.employee_id != employee.id:
        raise HTTPException(404, "没有这条打卡记录")
    age = _age(db, event, now)
    if age is None or age > BREAK_DECLARATION_WINDOW:
        raise HTTPException(409, "已超过 48 小时，不能再申报休息：请找组长或 HR 做打卡更正")
    return _declare_break(db, event, body.answer, body.minutes, "self", now)


class KioskBreakIn(BaseModel):
    warehouse_code: str = Field(min_length=1, max_length=10)
    badge: str = Field(min_length=1, max_length=60)
    event_id: int
    answer: Literal["yes", "no", "other"]
    minutes: Optional[int] = Field(default=None, ge=0, le=240)


@router.post("/kiosk/break-declaration")
def kiosk_break(body: KioskBreakIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return kiosk_break_declaration(db, user, body, datetime.now(OPERATIONAL_TIMEZONE))


def kiosk_break_declaration(db: Session, user: User, body: KioskBreakIn, now: datetime) -> dict:
    """The tablet's answer right after the clock-out: only the badge's own latest clock-out, within 2 minutes."""
    _kiosk_code(db, user, body.warehouse_code)
    _check_break_answer(body.answer, body.minutes)
    employee = kiosk_employee(db, body.badge)
    event = db.get(ClockEvent, body.event_id)
    latest = _latest_event(db, employee.id)
    if event is None or event.voided_at is not None or event.employee_id != employee.id or latest is None or latest.id != event.id:
        raise HTTPException(404, "不是这张工牌最近的下班卡")
    age = _age(db, event, now)
    if age is None or age > KIOSK_DECLARATION_WINDOW:
        raise HTTPException(409, "平板上只能在下班后 2 分钟内申报：请在手机上申报（48 小时内）")
    return {**_declare_break(db, event, body.answer, body.minutes, "self", now), "name": employee.name}


class GroupBreakIn(BaseModel):
    warehouse_code: str = Field(min_length=1, max_length=10)
    work_date: date
    employee_ids: list[int] = Field(min_length=1, max_length=200)
    minutes: int = Field(ge=0, le=240)


@router.post("/break-declaration/group")
def declare_group_break(body: GroupBreakIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return group_break_declaration(db, user, body, datetime.now(OPERATIONAL_TIMEZONE))


def group_break_declaration(db: Session, user: User, body: GroupBreakIn, now: datetime) -> dict:
    """Team leader / site manager for the group: each worker is told and may object within 48 h. A worker's own answer
    is never overwritten; nobody declares for themselves through the group."""
    from backend.models.message import SystemMessage
    if user.role not in ROLL_CALL_ROLES:
        raise HTTPException(403, "无权替组员申报休息")
    code = require_site_scope(db, user, body.warehouse_code)
    own = db.scalar(select(Employee.id).where(Employee.user_id == user.id))
    done, failed = [], []
    for emp_id in dict.fromkeys(body.employee_ids):
        if emp_id == own:
            failed.append({"employee_id": emp_id, "error": "不能给自己申报：请自己在下班时申报"})
            continue
        event = db.scalar(select(ClockEvent).where(ClockEvent.voided_at.is_(None),
            ClockEvent.employee_id == emp_id, ClockEvent.work_date == body.work_date, ClockEvent.warehouse_code == code,
            ClockEvent.clock_type == "out", (ClockEvent.reason.is_(None)) | (ClockEvent.reason != "break"))
            .order_by(ClockEvent.work_date.desc(), ClockEvent.order_key.desc()).limit(1))
        if event is None:
            failed.append({"employee_id": emp_id, "error": "这一天在这个仓没有下班卡"})
            continue
        if event.break_declared_by == "self" and event.break_declaration:
            failed.append({"employee_id": emp_id, "error": "工人已经自己申报过，不覆盖"})
            continue
        age = _age(db, event, now)
        if age is None or age > BREAK_DECLARATION_WINDOW:
            failed.append({"employee_id": emp_id, "error": "已超过 48 小时"})
            continue
        result = _declare_break(db, event, "other", body.minutes, "group", now)
        emp = db.get(Employee, emp_id)
        recipient = db.get(User, emp.user_id) if emp and emp.user_id else None
        if recipient is not None:
            db.add(SystemMessage(sender="system", sender_display="打卡", recipient=recipient.username,
                                 subject=f"组长为你申报了 {body.work_date:%m-%d} 的休息：{body.minutes} 分钟"[:200],
                                 body=f"{user.display_name or user.username} 为你申报了 {body.work_date} 在 {code} 的休息 "
                                      f"{body.minutes} 分钟。不对的话请在 48 小时内在「打卡」里提异议，提了异议就按没有申报处理。",
                                 msg_type="notice", priority="normal"))
            db.commit()
        done.append({"employee_id": emp_id, "event_id": event.id, **{k: result[k] for k in ("declared_break_minutes",)}})
    return {"done": done, "failed": failed}


class BreakObjectionIn(BaseModel):
    reason: str = Field(min_length=2, max_length=300)


@router.post("/break-declaration/{event_id}/object")
def object_break(event_id: int, body: BreakObjectionIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return object_group_break(db, user, event_id, body, datetime.now(OPERATIONAL_TIMEZONE))


def object_group_break(db: Session, user: User, event_id: int, body: BreakObjectionIn, now: datetime) -> dict:
    employee = _resolve_employee(user, db)
    event = db.get(ClockEvent, event_id)
    if event is None or event.voided_at is not None or event.employee_id != employee.id:
        raise HTTPException(404, "没有这条打卡记录")
    if event.break_declared_by != "group" or not event.break_declaration:
        raise HTTPException(409, "这条下班卡没有组长代申报的休息")
    declared = event.break_declared_at
    if declared is None or now.astimezone(timezone.utc).replace(tzinfo=None) - declared > BREAK_DECLARATION_WINDOW:
        raise HTTPException(409, "组长申报已超过 48 小时，不能再提异议：请找 HR 做打卡更正")
    event.break_declaration, event.declared_break_minutes = None, None
    event.break_objection = body.reason.strip()[:300]
    db.flush()
    redrafted = _redraft_day(db, event)
    db.commit()
    return {"event_id": event.id, "break_declaration": None, "objection": event.break_objection,
            "timesheet_needs_correction": not redrafted}


# ── 待归属队列、进场清单、「只凭驻场进场」开关 (实施总计划 0.6 steps 1, 4, 5) ─────────────────────────────────────────────
# GET  /unassigned                    the 待归属 queue: one row per shift (person × work day × warehouse) — HR / admin see all,
#                                     other employees.read roles their warehouses' rows (read-only)
# POST /unassigned/{event_id}/assign  HR / admin: the shift → a placement of this person at this warehouse covering the
#                                     day; the clock events (and a draft timesheet of that day without a package) get the
#                                     placement and its work package
# POST /unassigned/{event_id}/reject  HR / admin, with a reason: the shift belongs to no placement; nothing is deleted,
#                                     the hours stay with the normal timesheet approval (wages are never cut by this)
# GET  /site-access/report            HR / admin: who enters a site only through home / secondary warehouse (step 4)
# GET  /site-access                   HR / admin / operations director: the switch
# PUT  /site-access                   admin: switch on (confirmations + empty report; no override, B2-P11) or off

SITE_QUEUE_DECIDERS = {"admin", "hr"}
SITE_REPORT_READERS = {"admin", "hr"}
SITE_SWITCH_READERS = {"admin", "hr", "operations_director"}
SITE_STATUS_LABELS = {"open": "待归属", SITE_ASSIGNED: "已归属", SITE_REJECTED: "已驳回"}


def _unassigned_scope(stmt, db: Session, user: User):
    if user.role in SITE_QUEUE_DECIDERS:
        return stmt
    stmt = scoped_employee_related(stmt, user, ClockEvent.employee_id, ClockEvent.warehouse_code)
    visible = effective_warehouse_codes(db, user)
    if visible is not None:
        stmt = stmt.where(ClockEvent.warehouse_code.in_(visible) if visible else ClockEvent.id == -1)
    return stmt


def _shift_events(db: Session, event: ClockEvent, *, open_only: bool = False) -> list[ClockEvent]:
    """The 待归属 events of this event's segment: same person, work day and warehouse, and — R3-P4 — the same segment
    of that day (services/clock_drafts.event_segments: cut at every 换包 and where the package changes), so HR decides
    each segment (each draft) on its own."""
    from backend.services.clock_drafts import event_segments
    day = db.scalars(select(ClockEvent).where(ClockEvent.voided_at.is_(None),
        ClockEvent.employee_id == event.employee_id, ClockEvent.work_date == event.work_date,
        ClockEvent.warehouse_code == event.warehouse_code).order_by(ClockEvent.work_date, ClockEvent.order_key)).all()
    segment = next((seg for seg in event_segments(day) if any(e.id == event.id for e in seg)), [])
    return [e for e in segment if e.unassigned_site and (not open_only or e.site_resolution is None)]


def _segment_index(db: Session, keys: set[tuple]) -> dict[int, int]:
    """R3-P4: event id → number of its segment within (person, work day, warehouse) for the queue rows of ``keys``."""
    from collections import defaultdict
    from backend.services.clock_drafts import event_segments
    if not keys:
        return {}
    days: dict[tuple, list] = defaultdict(list)
    for e in db.scalars(select(ClockEvent).where(ClockEvent.voided_at.is_(None),
            ClockEvent.employee_id.in_({k[0] for k in keys}), ClockEvent.work_date.in_({k[1] for k in keys}))
            .order_by(ClockEvent.work_date, ClockEvent.order_key)).all():
        key = (e.employee_id, e.work_date, e.warehouse_code)
        if key in keys:
            days[key].append(e)
    return {e.id: n for evs in days.values() for n, seg in enumerate(event_segments(evs)) for e in seg}


def _placement_rows(db: Session, employee_id: int, warehouse_code: str, day: date) -> list[tuple]:
    """(WorkAssignment, WorkPackage) of this person at this warehouse covering the day (a completed one still covers its
    past days), newest first."""
    from backend.models.domain import WorkPackage
    from sqlalchemy import func as _f, or_ as _or
    return db.execute(select(WorkAssignment, WorkPackage).join(WorkPackage, WorkPackage.id == WorkAssignment.work_package_id)
                      .where(WorkAssignment.employee_id == employee_id,
                             _f.upper(WorkAssignment.warehouse_code) == (warehouse_code or "").strip().upper(),
                             WorkAssignment.status.in_(("planned", "active", "completed")),
                             WorkAssignment.effective_from <= day,
                             _or(WorkAssignment.effective_until.is_(None), WorkAssignment.effective_until >= day))
                      .order_by(WorkAssignment.effective_from.desc(), WorkAssignment.id.desc())).all()


def _placement_blockers(db: Session, employee: Optional[Employee], wa: WorkAssignment, package, day: date) -> list:
    """B2-P1 (clock half): the 0.3 hard AÜG / employer rules (services/may_work.placement_blockers) for this placement on
    this one work day. A placement saved around them (e.g. as 'completed', or before 0.3) must not make a 待归属 shift
    billable on the wrong package."""
    from backend.services import may_work
    if employee is None or package is None:
        return []
    return may_work.placement_blockers(db, employee=employee, package=package, start=day, end=day,
                                       employer_type=wa.employer_type or "our_company", assignment_id=wa.id)


def _placement_candidates(db: Session, employee_id: int, warehouse_code: str, day: date) -> list[dict]:
    """Placements of this person at this warehouse that cover the day (a completed one still covers its past days).
    Each says whether the 0.3 rules allow it for that day (``blocked`` = the reasons; assign refuses it with 422)."""
    employee = db.get(Employee, employee_id)
    out = []
    for wa, pkg in _placement_rows(db, employee_id, warehouse_code, day):
        blockers = _placement_blockers(db, employee, wa, pkg, day)
        out.append({"work_assignment_id": wa.id, "work_package_id": pkg.id, "package_no": pkg.package_no,
                    "package_name": pkg.name, "delivery_model": pkg.delivery_model, "status": wa.status,
                    "effective_from": wa.effective_from.isoformat(),
                    "effective_until": wa.effective_until.isoformat() if wa.effective_until else None,
                    "blocked": [b.text for b in blockers]})
    return out


@router.get("/unassigned")
def list_unassigned(
    status: Literal["open", "assigned", "rejected", "all"] = Query("open"),
    warehouse_code: Optional[str] = Query(None),
    date_from: Optional[date] = Query(None),
    date_to: Optional[date] = Query(None),
    limit: int = Query(300, ge=1, le=2000),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """The 待归属 queue, one row per shift segment (person × work day × warehouse × segment: R3-P4, a 换包 starts a new
    row, as it starts a new draft), newest first."""
    from backend.models.domain import WorkPackage
    require_permission(user, "employees.read")
    stmt = _unassigned_scope(select(ClockEvent, Employee).join(Employee, Employee.id == ClockEvent.employee_id)
                             .where(ClockEvent.voided_at.is_(None), ClockEvent.unassigned_site.is_(True)), db, user)
    if warehouse_code:
        stmt = stmt.where(ClockEvent.warehouse_code == warehouse_code.strip().upper())
    if date_from:
        stmt = stmt.where(ClockEvent.work_date >= date_from)
    if date_to:
        stmt = stmt.where(ClockEvent.work_date <= date_to)
    groups: dict[tuple, dict] = {}
    found = db.execute(stmt.order_by(ClockEvent.work_date.desc(), ClockEvent.order_key)).all()
    segment_of = _segment_index(db, {(e.employee_id, e.work_date, e.warehouse_code) for e, _ in found})
    for event, employee in found:
        key = (event.employee_id, event.work_date, event.warehouse_code, segment_of.get(event.id, 0))
        g = groups.get(key)
        if g is None:
            if len(groups) >= limit:
                continue
            g = groups[key] = {"event_id": event.id, "employee_id": employee.id, "emp_no": employee.emp_no,
                               "name": employee.name, "work_date": event.work_date.isoformat(),
                               "warehouse_code": event.warehouse_code, "events": [], "status": "open",
                               "resolution_note": None, "resolved_by": None, "resolved_at": None,
                               "work_assignment_id": None, "package_no": None, "reason": None}
        g["events"].append({"id": event.id, "clock_type": event.clock_type, "clock_time": str(event.clock_time)[:5],
                            "clock_method": event.clock_method, "recorded_by": event.recorded_by,
                            "site_resolution": event.site_resolution})
        if event.site_resolution is None and g["reason"] is None:
            g["reason"] = event.site_resolution_note or REASON_NO_PLACEMENT   # why it waits (B2-M3, B2-P4)
        if event.site_resolution is not None:
            g.update(resolution_note=event.site_resolution_note, resolved_by=event.site_resolved_by,
                     resolved_at=event.site_resolved_at.isoformat() + "Z" if event.site_resolved_at else None)
            if event.work_assignment_id:
                g["work_assignment_id"] = event.work_assignment_id
    can_decide = user.role in SITE_QUEUE_DECIDERS
    packages = {}
    out = []
    for g in groups.values():
        states = {e["site_resolution"] for e in g["events"]}
        g["status"] = "open" if None in states else (SITE_ASSIGNED if SITE_ASSIGNED in states else SITE_REJECTED)
        if status != "all" and g["status"] != status:
            continue
        g["status_label"] = SITE_STATUS_LABELS[g["status"]]
        if g["work_assignment_id"]:
            wa = db.get(WorkAssignment, g["work_assignment_id"])
            if wa is not None:
                pkg = packages.get(wa.work_package_id) or db.get(WorkPackage, wa.work_package_id)
                packages[wa.work_package_id] = pkg
                g["package_no"] = pkg.package_no if pkg is not None else None
        if g["status"] == "open" and can_decide:
            g["placements"] = _placement_candidates(db, g["employee_id"], g["warehouse_code"], date.fromisoformat(g["work_date"]))
        out.append(g)
    return {"rows": out, "can_decide": can_decide, "open": sum(1 for g in out if g["status"] == "open")}


class UnassignedAssignIn(BaseModel):
    work_assignment_id: int
    note: Optional[str] = Field(default=None, max_length=300)


class UnassignedRejectIn(BaseModel):
    reason: str = Field(min_length=1, max_length=300)


def _queue_event(db: Session, user: User, event_id: int) -> tuple[ClockEvent, list[ClockEvent]]:
    if user.role not in SITE_QUEUE_DECIDERS:
        raise HTTPException(403, "只有 HR 和管理员可以处理待归属的打卡")
    event = db.get(ClockEvent, event_id)
    if event is None or event.voided_at is not None or not event.unassigned_site:
        raise HTTPException(404, "这条打卡不在待归属队列里")
    pending = _shift_events(db, event, open_only=True)
    if not pending:
        raise HTTPException(409, "这一班已经处理过了（已归属或已驳回）")
    return event, pending


@router.post("/unassigned/{event_id}/assign")
def assign_unassigned(event_id: int, body: UnassignedAssignIn, user: User = Depends(get_current_user),
                      db: Session = Depends(get_db)):
    """HR assigns the shift to a placement of this person at this warehouse that covers the work day. Its clock events
    get the placement and its work package; a draft timesheet of that day and warehouse without a package gets them too
    (a timesheet already submitted is listed: correct it in 「工时」). Pay follows the normal timesheet approval."""
    from backend.models.audit_log import AuditLog
    from backend.models.timesheet import Timesheet
    from sqlalchemy import func as _f
    from backend.services import may_work
    from backend.services.clock_drafts import day_package, draft_events
    event, pending = _queue_event(db, user, event_id)
    wa = db.get(WorkAssignment, body.work_assignment_id)
    rows = {a.id: pkg for a, pkg in _placement_rows(db, event.employee_id, event.warehouse_code, event.work_date)}
    if wa is None or wa.id not in rows:
        raise HTTPException(422, f"只能归到这个人在 {event.warehouse_code} 覆盖 {event.work_date:%Y-%m-%d} 的驻场。"
                                 "没有的话先在「驻场编制」补驻场（派遣现场先发点名书）")
    # B2-P1: a placement the 0.3 rules forbid on that day (saved as 'completed', or before 0.3) is not a target
    blockers = _placement_blockers(db, db.get(Employee, event.employee_id), wa, rows[wa.id], event.work_date)
    if blockers:
        raise HTTPException(422, may_work.blocker_detail(
            blockers, f"不能归到驻场 #{wa.id}（{rows[wa.id].package_no}）：{event.work_date:%Y-%m-%d} 这段驻场违反派驻规则"
                      "，先在「驻场编制」改正或结束它，或者写明原因驳回这一班"))
    who, now = user.display_name or user.username, datetime.utcnow().replace(microsecond=0)
    note = (body.note or "").strip() or None
    reason = next((e.site_resolution_note for e in pending if e.clock_type == "in" and e.site_resolution_note), None)
    for e in pending:
        e.work_assignment_id, e.work_package_id = wa.id, wa.work_package_id
        e.site_resolution, e.site_resolution_note, e.site_resolved_by, e.site_resolved_at = SITE_ASSIGNED, note, who, now
    db.flush()
    # B2-M3: the draft gets the package only when every clock event behind it now carries this one package; F-P6: a day
    # drafted per package segment (clock_drafts.segments) links the draft of this shift's segment — a draft over shifts on
    # different packages (or still unassigned ones) stays without one (never too high)
    day_events = db.scalars(select(ClockEvent).where(ClockEvent.voided_at.is_(None),
        ClockEvent.employee_id == event.employee_id, ClockEvent.work_date == event.work_date,
        _f.upper(ClockEvent.warehouse_code) == (event.warehouse_code or "").upper()).order_by(ClockEvent.work_date, ClockEvent.order_key)).all()
    whole_day = day_package(day_events) == wa.work_package_id
    pending_ids = {e.id for e in pending}
    linked, to_correct = [], []
    for ts in db.scalars(select(Timesheet).where(
            Timesheet.employee_id == event.employee_id, Timesheet.work_date == event.work_date,
            _f.upper(Timesheet.warehouse_code) == (event.warehouse_code or "").upper(),
            Timesheet.work_package_id.is_(None))).all():
        behind = draft_events(day_events, ts.start_time, ts.end_time)
        if not whole_day and behind is not None and not pending_ids & {e.id for e in behind}:
            continue   # R3-P4: the draft of another segment of the day (it waits for its own decision)
        fits = whole_day or (behind is not None and day_package(behind) == wa.work_package_id)
        if ts.approval_status == "draft" and fits:
            ts.work_package_id, ts.work_assignment_id = wa.work_package_id, wa.id
            linked.append(ts.ts_no)
        elif ts.approval_status != "rejected":
            to_correct.append(ts.ts_no)
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="clock_unassigned_assign",
                    target_table="clock_events", target_id=str(event.id),
                    detail=f"待归属 {event.work_date} {event.warehouse_code} 员工 #{event.employee_id} → 驻场 #{wa.id}"
                           f"（工作包 #{wa.work_package_id}），打卡 {len(pending)} 条"
                           + (f"（待归属原因：{reason}）" if reason else "")
                           + (f"，草稿工时 {'、'.join(linked)} 挂上工作包" if linked else "")
                           + (f"；工时 {'、'.join(to_correct)} 要在「工时」里更正" if to_correct else "")
                           + ("；这一天这个仓还有别的工作包或待归属的班，只挂这一段的草稿工时" if not whole_day and linked else
                              "；这一天这个仓还有别的工作包或待归属的班，草稿工时不挂工作包" if not whole_day else "")
                           + (f"；备注：{note}" if note else "")))
    db.commit()
    out = {"ok": True, "status": SITE_ASSIGNED, "events": [e.id for e in pending], "work_assignment_id": wa.id,
           "work_package_id": wa.work_package_id, "timesheets_linked": linked, "timesheets_to_correct": to_correct}
    if not whole_day and to_correct:
        out["day_note"] = ("这一天这个仓还有别的工作包或还没归属的班：草稿工时没有挂工作包（不按一个工作包开票）。"
                           "请在「工时」里按班拆开，各自挂工作包")
    elif not whole_day:
        out["day_note"] = "这一天这个仓还有别的工作包或还没归属的班：草稿工时按段挂工作包，只有这一段挂上了这个工作包"
    return out


@router.post("/unassigned/{event_id}/reject")
def reject_unassigned(event_id: int, body: UnassignedRejectIn, user: User = Depends(get_current_user),
                      db: Session = Depends(get_db)):
    """HR rejects the shift with a reason: it belongs to no placement. The clock events stay (records are never deleted)
    and no package is attached; the hours stay with the normal timesheet approval — a rejection never cuts wages."""
    from backend.models.audit_log import AuditLog
    reason = body.reason.strip()
    if len(reason) < 3:
        raise HTTPException(422, "请写明驳回原因（至少 3 个字）")
    event, pending = _queue_event(db, user, event_id)
    who, now = user.display_name or user.username, datetime.utcnow().replace(microsecond=0)
    for e in pending:
        e.site_resolution, e.site_resolution_note, e.site_resolved_by, e.site_resolved_at = SITE_REJECTED, reason, who, now
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="clock_unassigned_reject",
                    target_table="clock_events", target_id=str(event.id),
                    detail=f"待归属 {event.work_date} {event.warehouse_code} 员工 #{event.employee_id} 驳回（打卡 {len(pending)} 条）："
                           f"{reason}"))
    db.commit()
    return {"ok": True, "status": SITE_REJECTED, "events": [e.id for e in pending],
            "note": "驳回只说明这一班不归任何驻场：打卡记录保留，工时照常在「工时」里审批，工资不因此扣减"}


TWO_CLIENT_READERS = {"admin", "hr", "operations_director"}


@router.get("/two-clients")
def two_clients(day: Optional[date] = Query(None), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """F-P6 (lead's decision, topic 3): the daily read-only list of people who worked for two or more clients at one
    warehouse on one day (clock segments or placements) — for a Weisungsrecht review by HR, admin, the operations
    director. Nothing is blocked or changed."""
    if user.role not in TWO_CLIENT_READERS:
        raise HTTPException(403, "只有 HR、管理员和运营总监可以看「同一天两个甲方」清单")
    return site_rules.two_clients_report(db, day or business_date())


@router.get("/site-access/report")
def site_access_report(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Step 4 (read-only): who enters a site today only through the home or secondary warehouse, without a placement."""
    if user.role not in SITE_REPORT_READERS:
        raise HTTPException(403, "只有 HR 和管理员可以看进场清单")
    return site_rules.access_report(db)


class SiteAccessIn(BaseModel):
    enabled: bool
    effective_from: Optional[date] = None
    placements_added: bool = False
    lawyer_cases_handed_over: bool = False
    override_reason: Optional[str] = Field(default=None, max_length=500)


@router.get("/site-access")
def get_site_access(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if user.role not in SITE_SWITCH_READERS:
        raise HTTPException(403, "只有管理员、HR 和运营总监可以查看「只凭驻场进场」开关")
    return site_rules.switch_view(db)


@router.put("/site-access")
def set_site_access(body: SiteAccessIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Admin only. On: both confirmations, an effective date not in the past (default today) and a report without
    blocking rows for that date — no override (B2-P11: override_reason no longer switches anything on). Off: no
    confirmation. Each change is audited. From the effective date the hourly job re-runs the report and alerts HR about
    new blocking rows. The WMS snapshot / roster and single sign-on follow from the effective date; earlier dates keep
    the old rule."""
    if user.role != "admin":
        raise HTTPException(403, "只有管理员可以打开或关闭「只凭驻场进场」")
    try:
        state = site_rules.set_placement_only(
            db, user, body.enabled, effective_from=body.effective_from, override_reason=body.override_reason,
            confirmations={"placements_added": body.placements_added, "lawyer_cases_handed_over": body.lawyer_cases_handed_over})
    except site_rules.SwitchRefused as refused:
        db.rollback()
        raise HTTPException(refused.status, refused.detail)
    return state   # the WMS follows with its next pull: the snapshot (and roster) of an affected site gets a new version
