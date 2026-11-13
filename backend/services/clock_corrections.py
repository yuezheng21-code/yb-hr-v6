"""Transactional corrections. Original punches are retained; only untouched clock drafts are regenerated.

An employee write lock serializes corrections on SQLite and PostgreSQL. All state, audit,
drafts and messages commit together. Submitted/manual timesheets require a separate workflow.
"""
from collections import defaultdict
import logging
from datetime import datetime, time, timedelta, timezone
from functools import wraps
import json
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError

from backend.models.clock import ClockCorrection, ClockEvent
from backend.models.employee import Employee
from backend.models.message import SystemMessage
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.models.audit_log import AuditLog
from backend.schemas.clock_correction import CorrectionIn, CorrectionRequestIn, CorrectionObjectionIn
from backend.services import shifts
from backend.services.access import require_site_scope, require_team_member

TZ = ZoneInfo('Europe/Berlin')
logger = logging.getLogger(__name__)
WINDOW = timedelta(hours=48)


def _utc(now):
    if now.tzinfo is None:
        raise ValueError('An aware clock is required')
    return now.astimezone(timezone.utc).replace(tzinfo=None)


def _atomic(fn):
    @wraps(fn)
    def run(db, *args, **kwargs):
        previous_actor = db.info.get('actor')
        if args and isinstance(args[0], User):
            db.info['actor'] = (args[0].username, args[0].role)
        try:
            result = fn(db, *args, **kwargs)
            db.commit()
        except OperationalError as exc:
            db.rollback()
            code = getattr(exc.orig, 'sqlstate', None) or getattr(exc.orig, 'pgcode', None)
            if 'locked' in str(exc.orig).lower() or code in ('40001', '40P01'):
                raise HTTPException(409, '记录正在更新，请刷新后重试') from exc
            raise
        except Exception:
            db.rollback()
            raise
        finally:
            if previous_actor is None:
                db.info.pop('actor', None)
            else:
                db.info['actor'] = previous_actor
        from backend.services.live_issues import invalidate
        invalidate()
        return result
    return run


def _lock(db, employee_id):
    # Unlike SELECT FOR UPDATE, this also takes a write lock on SQLite.
    changed = db.execute(update(Employee).where(Employee.id == employee_id).values(id=Employee.id))
    if changed.rowcount != 1:
        raise HTTPException(404, '员工不存在')
    return db.scalar(select(Employee).where(Employee.id == employee_id).execution_options(populate_existing=True))


OUTSIDE_MY_SITES = '这个仓库不在你负责的范围内'
AFTER_LEAVING = '这一天在员工的离职日期之后，不能补卡'
# Refusals of shared helpers that the correction routes pass on as they are (routers/clock._resolve_employee,
# services/access.require_team_member): listed so that they are translated with the service's own texts.
PASSED_ON = ('当前账号未关联在职员工档案，请联系管理员在用户管理中关联员工账号。', '只能操作派驻到你负责工作包的人员')


def _leader_scope(db, user, employee, code):
    from backend.routers.clock import ROLL_CALL_ROLES
    if user.role not in ROLL_CALL_ROLES or employee.user_id == user.id:
        raise HTTPException(403, '无更正权限，不能批准或直接更正本人的打卡')
    try:
        require_site_scope(db, user, code)
    except HTTPException as refused:   # the shared helper answers in English; a refusal here is read by site staff
        raise HTTPException(refused.status_code, '仓库不存在' if refused.status_code == 400 else OUTSIDE_MY_SITES) from None
    require_team_member(db, user, [employee.id])


def _worker(db, user):
    from backend.routers.clock import _resolve_employee
    return _resolve_employee(user, db)


def _reason(value):
    value = value.strip()
    if len(value) < 5:
        raise HTTPException(400, '请填写至少 5 个字的原因')
    return value


def _validate(db, employee, body, now, source):
    from backend.routers.clock import employee_site_codes
    from backend.models.warehouse import Warehouse
    today = now.astimezone(TZ).date()
    if not today - timedelta(days=7) <= body.work_date <= today:
        raise HTTPException(409, '只能更正今天及此前 7 天的打卡')
    from backend.models.clock_correction_case import ClockCorrectionCase
    if db.scalar(select(ClockCorrectionCase.id).where(
            ClockCorrectionCase.active_key == f'{employee.id}:{body.work_date}').limit(1)):
        raise HTTPException(409, {'code': 'correction_case_open',
            'message': '当天已有未结运营更正案件，请驻仓经理在案件中处理；普通更正暂不可写入'})
    reason = _reason(body.reason)
    code = body.warehouse_code.strip().upper()
    if db.scalar(select(Warehouse.id).where(Warehouse.code == code)) is None:
        raise HTTPException(400, '仓库不存在')
    target = db.get(ClockEvent, body.event_id) if body.event_id else None
    if body.kind == 'void':
        if target is None:
            raise HTTPException(404, '待作废打卡不存在')
        if target.employee_id != employee.id or target.warehouse_code != code:
            raise HTTPException(403, '不能更正其他员工或仓库的打卡')
        if target.work_date != body.work_date or target.clock_type != body.clock_type or target.clock_time[:5] != body.clock_time:
            raise HTTPException(409, '更正内容与原打卡不一致，请刷新')
        if target.voided_at is not None:
            raise HTTPException(409, '打卡已经作废')
    elif body.event_id is not None:
        raise HTTPException(400, '新增打卡不能指定已有打卡编号')
    # The date decides, not the status: the last working days of someone already set inactive stay correctable.
    if body.kind == 'add' and employee.leave_date and body.work_date > employee.leave_date:
        raise HTTPException(409, AFTER_LEAVING)
    # A punch of that day at the site proves historical presence at a pending/unassigned site. A voided one counts
    # too: the void says its time or direction was wrong, and its replacement must still be possible afterwards.
    at_site = db.scalar(select(ClockEvent.id).where(
        ClockEvent.employee_id == employee.id, ClockEvent.work_date == body.work_date,
        ClockEvent.warehouse_code == code).limit(1))
    if code not in employee_site_codes(db, employee, body.work_date) and not at_site:
        raise HTTPException(403, '员工不在该现场范围内')
    if source == 'paper':
        if body.work_date < today - timedelta(days=1):
            raise HTTPException(409, '纸质考勤只能录今天或昨天')
        if not getattr(body, 'photo_file_id', None):
            raise HTTPException(400, '纸质考勤必须上传凭证')
    return code, reason, target


def _photo(db, user, body):
    if body.source != 'paper':
        return
    from backend.models.personnel import FileBlob
    try:
        blob = db.get(FileBlob, int(body.photo_file_id))
    except (TypeError, ValueError):
        blob = None
    if blob is None or not (blob.content_type.startswith('image/') or blob.content_type == 'application/pdf'):
        raise HTTPException(400, '请上传有效的照片或 PDF 凭证')
    if blob.uploaded_by != user.username and user.role not in ('admin', 'hr'):
        raise HTTPException(403, '不能使用他人上传的凭证')


def _day(db, employee_id, day):
    return list(db.scalars(select(ClockEvent).where(ClockEvent.employee_id == employee_id,
        ClockEvent.work_date == day, ClockEvent.voided_at.is_(None)).order_by(ClockEvent.order_key, ClockEvent.id)))


def _moment(body):
    wall = datetime.combine(body.work_date + timedelta(days=body.day_offset or 0), time.fromisoformat(body.clock_time))
    candidates = []
    for fold in (0, 1):
        aware = wall.replace(tzinfo=TZ, fold=fold)
        if aware.astimezone(timezone.utc).astimezone(TZ).replace(tzinfo=None) == wall:
            candidates.append((fold, _utc(aware)))
    if not candidates:
        raise HTTPException(409, '此时间位于夏令时跳过的小时，请核实实际时间')
    if len({v for _, v in candidates}) > 1 and body.time_fold is None:
        raise HTTPException(409, '此时间在冬令时切换当晚出现两次，请在「冬令时重复小时」里选第一次或第二次')
    return next(v for f, v in candidates if f == (body.time_fold or 0))


def _next_day_instant(row):
    """The instant of the same wall-clock time one calendar day later than the punch is entered. Not +24 hours: on
    the two clock-change days a day is 23 or 25 hours long."""
    wall = datetime.combine(row.work_date + timedelta(days=(row.day_offset or 0) + 1), time.fromisoformat(row.clock_time))
    return shifts.to_utc(wall)


def _times(events):
    """UTC instants of a day's effective punches. shifts.instants reads a punch after midnight as 「次日」 only from the
    punch before it; once that punch is voided (a night shift's clock-in), the clock-out left at the head of the day
    would read a day early and the corrected clock-in would be put after it. The punch's own record says when it was
    (created_at: the moment of a live punch, the entered instant of a correction punch), so the day is read where it
    really was. This holds for every writer of ClockEvent (routers/clock._punch: now, whatever the method —
    gps, qr, qr_gps, switch, leader, kiosk; corrections: the entered instant) and the column is a naive UTC
    DateTime. A writer that stored the time of a later sync instead (an offline queue) would have to keep it true or
    be left out here."""
    local = shifts.local_times(events)
    first = getattr(events[0], 'created_at', None) if events else None
    if first is not None:
        real = first.replace(tzinfo=timezone.utc).astimezone(TZ).replace(tzinfo=None)
        if abs(real - local[0] - timedelta(days=1)) <= timedelta(minutes=2):
            local = [t + timedelta(days=1) for t in local]
    return [shifts.to_utc(t, getattr(e, 'created_at', None)) for t, e in zip(local, events)]


def _position(events, instant):
    times = _times(events)
    if times != sorted(times):
        raise HTTPException(409, '原打卡时间顺序异常，请先核实')
    i = next((i for i, at in enumerate(times) if at > instant), len(events))
    left = events[i - 1].order_key if i else (events[0].order_key - 1 if events else 0)
    right = events[i].order_key if i < len(events) else left + 1
    if right - left < 0.00001:
        raise HTTPException(409, '该时间点更正过多，请交 HR 核实')
    return (left + right) / 2, i


def _view(row):
    return {c.name: (v.isoformat() if hasattr(v, 'isoformat') else v)
            for c in ClockCorrection.__table__.columns if c.name != 'prior_findings'
            for v in [getattr(row, c.name)]}


def _who(db, employee_id):
    """「姓名（工号）」 for a message — never the internal record id, which nobody outside the database knows."""
    emp = db.get(Employee, employee_id)
    if emp is None:
        return f'员工 #{employee_id}'
    return f'{emp.name}（{emp.emp_no}）' if (emp.emp_no or '').strip() else emp.name


def _message(db, row, subject, *, recipient=None, role=None, text=None):
    # Never turn a worker with no linked login into a broadcast.
    if recipient is None and role is None:
        role = 'hr'
    db.add(SystemMessage(sender='system', sender_display='打卡更正', recipient=recipient, recipient_role=role,
        subject=subject, body=text or f'更正 #{row.id} · {_who(db, row.employee_id)} · {row.work_date} {row.clock_time} · {row.reason}',
        msg_type='task', priority='high'))


def _what_text(db, row):
    """What a request says, for the people who decide it: who, when, and add or void which direction."""
    what = ('补' if row.kind == 'add' else '作废') + ('上班卡' if row.clock_type == 'in' else '下班卡')
    return f'更正 #{row.id} · {_who(db, row.employee_id)} · {row.work_date} {row.clock_time} · {what} · {row.reason}'


def _same_request(r, body, code):
    """Is the waiting request r the one body asks for again? A void names the same punch; an add is the same punch at the
    same instant (day offset and fold only matter when they change the instant)."""
    if r.kind != body.kind:
        return False
    if body.kind == 'void':
        return r.event_id == body.event_id
    try:
        return (r.clock_type, r.warehouse_code, _moment(r)) == (body.clock_type, code, _moment(body))
    except HTTPException:
        return False


def _site_leads(db, code, employee_id, requester):
    from backend.services.live_issues import site_leads
    leads = site_leads(db, SimpleNamespace(warehouse_code=code, employee_id=employee_id, job_id=None))
    return [u for u in leads if u.username != requester]


def _approvers(db, row, requester):
    """Usernames of the people who can decide a worker's request: the site leads of that warehouse for this person
    (services/live_issues.site_leads), never the requester. Empty → the HR role gets it."""
    return sorted({u.username for u in _site_leads(db, row.warehouse_code, row.employee_id, requester)})


# decisions of 2026-11-05 / 11-07: operations (warehouse manager and above) correct submitted hours through a case;
# locked hours are never edited, only adjusted in the next financial period
SUBMITTED_DAY = ('当天的工时已经提交、入账或是人工录入的，这里不会覆盖：请联系驻仓经理走工时更正案件；'
                 '已锁期的工时只在下一个财务期做调整')


def _day_timesheets(db, employee, work_date, *, lock):
    """The day's timesheets when a correction may still rewrite the day: only untouched clock drafts. 409 otherwise
    (submitted, approved, booked or entered by hand: operations handle those — decision of 2026-11-05)."""
    stmt = select(Timesheet).where(Timesheet.employee_id == employee.id, Timesheet.work_date == work_date)
    if lock:
        stmt = stmt.with_for_update()
    rows = list(db.scalars(stmt.execution_options(populate_existing=True)))
    if any(r.approval_status != 'draft' or r.origin != 'clock' for r in rows):
        raise HTTPException(409, SUBMITTED_DAY)
    return rows


OUT_BEFORE_OPEN_SHIFT = ('下班时间早于当天第一张打卡，而当天的班还没有下班卡：夜班跨零点的下班请选「次日」；'
                         '如果是更早一段班的下班，请先补齐后面这段班的下班卡')
OUT_BEFORE_OPEN_SHIFT_BREAK = ('当天的班停在「休息」下班卡上，没有返岗，这张下班卡排在它前面：请先补返岗的上班卡，'
                               '再补这张下班卡；或者先作废那张休息下班卡')
IN_AFTER_LEADING_OUT = ('当天第一张有效打卡是下班卡，它前面还缺上班卡：请先补那张上班卡；'
                        '如果它其实是夜班次日的下班，请先作废它，补完上班卡后再按「次日」补下班')
NEXT_DAY_NEEDS_SHIFT = '按「次日」填的时间接不上当天的班：夜班请先补当天的上班卡，再补次日的这张卡；不是夜班请去掉「次日」'
NEXT_DAY_IN_IS_ITS_OWN_DAY = ('上班卡在次日，而当天没有更早的打卡，这一班就该记在次日那天：请把工作日填成那一天，不选「次日」；'
                              '当天剩下的打卡如果属于这一班，请作废后一起改到那一天')
OUT_CLOSES_YESTERDAY = ('这个下班时间接在前一天还没下班的班后面：请把工作日填成前一天，并选「次日」；'
                        '如果前一天的班其实早就结束了，请先给前一天补下班卡；如果前一天的上班卡本身是错的，请先作废它')
OUT_CLOSES_YESTERDAY_BREAK = ('前一天的班停在「休息」下班卡上，没有返岗：请补返岗的上班卡（工作日填前一天并选「次日」），'
                              '再补这张下班卡；或者先作废那张休息下班卡，再补普通的下班卡')
CLASHES_WITH_WAITING = '和你还在等审批的申请对不上：请先撤回那条申请，或等现场负责人处理后再提交'
TOO_MANY_WAITING = '这一天等待审批的申请已经很多：请等现场负责人处理，或先撤回不需要的'
MAX_WAITING_PER_DAY = 20
SAME_DIRECTION = '已有同方向打卡，请先作废错误记录再补录'
SAME_PUNCH = '已有相同的有效打卡'


def _place(events, employee, row, code, now, *, recorded_by, open_before=None):
    """Where a punch to add belongs among ``events`` (a day's effective punches in booking order), or 409 when it
    does not fit. Returns the unsaved ClockEvent and its index. One rule for applying a correction and — on the day
    as it will be — for filing a worker's request, so no request is filed that could never be approved (T-21).

    A day can only be repaired one punch at a time, so a punch may leave it unpaired for the moment (the worker is
    told so, see _apply). Refused are the shapes that are a mistake in themselves: a clock-out before the first punch
    of a shift that is still open (F-14: the night shift's clock-out without 「次日」), and a clock-in after a clock-out
    that heads the day (it could never pair up). open_before (see _open_before): a clock-out on the work date that
    follows yesterday's still open shift belongs to that shift — entered on its calendar date it would head today's
    punches and take today's timesheet away. (instant, True when that shift stands on a break clock-out)"""
    instant = _moment(row)
    if instant > _utc(now):
        raise HTTPException(409, '不能补录尚未发生的打卡时间')
    pos, i = _position(events, instant)
    if any(e.clock_type == row.clock_type and e.warehouse_code == code and at == instant
           for e, at in zip(events, _times(events))):
        raise HTTPException(409, SAME_PUNCH)
    event = ClockEvent(employee_id=employee.id, emp_name=employee.name, work_date=row.work_date,
        clock_type=row.clock_type, clock_time=row.clock_time + ':00', warehouse_code=code,
        clock_method='correction', recorded_by=recorded_by, created_at=instant, sequence_position=pos)
    trial = events[:i] + [event] + events[i:]
    # Work-date/day-offset must agree with the established night-shift timeline.
    if shifts.instants(trial)[i] != instant:
        if not (row.day_offset or 0):
            raise HTTPException(409, '日期与当天的打卡顺序对不上，请核实工作日和「次日」选项')
        raise HTTPException(409, NEXT_DAY_IN_IS_ITS_OWN_DAY if row.clock_type == 'in' and i == 0 else NEXT_DAY_NEEDS_SHIFT)
    if (row.clock_type == 'out' and i == 0 and not (row.day_offset or 0) and open_before is not None
            and timedelta(0) < instant - open_before[0] <= shifts.MAX_SHIFT):
        raise HTTPException(409, OUT_CLOSES_YESTERDAY_BREAK if open_before[1] else OUT_CLOSES_YESTERDAY)
    if (i and events[i-1].clock_type == row.clock_type) or (i < len(events) and events[i].clock_type == row.clock_type):
        raise HTTPException(409, SAME_DIRECTION)
    # F-14: a clock-out before the first punch of a shift that is still open (it ends on a clock-in or a break) is the
    # night shift's clock-out entered without 「次日」 — the day would read 「下班、上班」 and give no timesheet. Unless
    # its 「次日」 reading is still in the future: then it cannot be that, it closes an earlier segment of a day whose
    # shift is running right now.
    if (row.clock_type == 'out' and i == 0 and events and (events[-1].clock_type == 'in' or shifts.is_break(events[-1]))
            and _next_day_instant(row) <= _utc(now)):
        raise HTTPException(409, OUT_BEFORE_OPEN_SHIFT_BREAK if shifts.is_break(events[-1]) else OUT_BEFORE_OPEN_SHIFT)
    # the mirror: a clock-in after a clock-out that heads the day can never pair up with it
    if row.clock_type == 'in' and i and events[0].clock_type == 'out':
        raise HTTPException(409, IN_AFTER_LEADING_OUT)
    neighbor = events[i-1] if row.clock_type == 'out' and i else (events[i] if row.clock_type == 'in' and i < len(events) else None)
    if neighbor is not None and neighbor.warehouse_code != code:
        raise HTTPException(409, '同一班的上下班仓库必须一致')
    if neighbor is not None:
        for key in ('work_package_id', 'work_assignment_id', 'unassigned_site', 'site_resolution',
                    'site_resolution_note', 'site_resolved_by', 'site_resolved_at'):
            setattr(event, key, getattr(neighbor, key))
    else:
        # Do not infer a billable package for an isolated historical punch.
        event.unassigned_site = True
        event.site_resolution_note = '补录打卡待 HR 核实驻场归属'
    return event, i


def _open_before(db, employee, work_date, now=None):
    """(instant of the last punch of the day before, whether it is a break clock-out) when that day's shift is still
    open (it ends on a clock-in or a break clock-out), else None. now: read the day before as it will be with this
    person's waiting requests (filing time); without it: as it stands (approval)."""
    prev = work_date - timedelta(days=1)
    before = _requested_day(db, employee, prev, now, with_previous=False)[0] if now is not None else _day(db, employee.id, prev)
    if before and (before[-1].clock_type == 'in' or shifts.is_break(before[-1])):
        return _times(before)[-1], shifts.is_break(before[-1])
    return None


def _requested_day(db, employee, work_date, now, *, with_previous=True, skip=frozenset()):
    """The day as it will be once this person's requests still waiting are approved in the order they were filed:
    a punch asked to be voided goes where its request stands, a punch asked to be added is placed by the same rule
    as an approval. An add that does not fit yet is tried again after the others (it may build on a later one); one
    that never fits is left out — it is refused when someone tries to approve it. skip: waiting requests to leave out
    of the picture. Returns the punches and the waiting requests. Nothing is saved."""
    waiting = list(db.scalars(select(ClockCorrection).where(
        ClockCorrection.employee_id == employee.id, ClockCorrection.work_date == work_date,
        ClockCorrection.status == 'pending_approval').order_by(ClockCorrection.id)))
    events = _day(db, employee.id, work_date)
    open_before = _open_before(db, employee, work_date, now if with_previous else None)
    todo, moved = [r for r in waiting if r.id not in skip], True
    while moved:
        moved = False
        for r in list(todo):
            if r.kind == 'void':
                events = [e for e in events if e.id != r.event_id]
            else:
                try:
                    event, i = _place(events, employee, r, r.warehouse_code, now, recorded_by=r.requested_by,
                                      open_before=open_before)
                except HTTPException:
                    continue
                events.insert(i, event)
            todo.remove(r)
            moved = True
    return events, waiting


def _day_state(events, now):
    """'empty'; 'complete' — the punches of every warehouse pair up, which is what gives the day its timesheets
    (clock_drafts.draft_from_clock pairs per warehouse); 'running' — unpaired only because the shift is still going
    on (it ends on a clock-in younger than MAX_SHIFT or a break clock-out younger than CLOSING_WINDOW, everything
    before pairs up); else 'unpaired'."""
    from backend.services.clock_drafts import _pair_events
    if not events:
        return 'empty'
    by_warehouse = defaultdict(list)
    for e in events:
        by_warehouse[e.warehouse_code].append(e)

    def paired(rows):
        return _pair_events(rows) is not None and not shifts.is_break(rows[-1])
    if all(paired(rows) for rows in by_warehouse.values()):
        return 'complete'
    last, age = events[-1], _utc(now) - _times(events)[-1]
    own = by_warehouse[last.warehouse_code]
    others = all(paired(rows) for code, rows in by_warehouse.items() if code != last.warehouse_code)
    if others and own[-1] is last and timedelta(0) <= age:
        # what stands before the open clock-in pairs up — also when it ends on a break clock-out, which this clock-in answers
        if last.clock_type == 'in' and age <= shifts.MAX_SHIFT and (len(own) == 1 or _pair_events(own[:-1]) is not None):
            return 'running'
        if shifts.is_break(last) and age <= shifts.CLOSING_WINDOW and _pair_events(own) is not None:
            return 'running'
    return 'unpaired'


def _audit(db, row, user, action, detail=None):
    db.add(AuditLog(username=user.username, user_display=user.display_name, action='clock_correction_' + action,
        target_table='clock_corrections', target_id=str(row.id), detail=detail or json.dumps(_view(row), ensure_ascii=False)))


def _apply(db, row, employee, user, now):
    from backend.services.clock_drafts import draft_from_clock
    rows = _day_timesheets(db, employee, row.work_date, lock=True)
    findings = []
    for old in db.scalars(select(ClockCorrection).where(ClockCorrection.employee_id == employee.id,
            ClockCorrection.work_date == row.work_date, ClockCorrection.status == 'applied')):
        findings.extend(json.loads(old.prior_findings or '[]'))
    for ts in rows:
        findings.extend(json.loads(ts.arbzg_flags or '[]'))
    findings = list({json.dumps(x, sort_keys=True, ensure_ascii=False): x for x in findings}.values())
    row.prior_findings = json.dumps(findings, ensure_ascii=False)
    code, _, target = _validate(db, employee, row, now, row.source)
    if row.kind == 'void':
        # Employee lock serializes all correction writes; ORM mutation preserves the time audit journal.
        db.refresh(target)
        if target.voided_at is not None:
            raise HTTPException(409, '打卡已经作废')
        target.voided_at, target.voided_by = _utc(now), row.id
    else:
        event, _ = _place(_day(db, employee.id, row.work_date), employee, row, code, now, recorded_by=user.username,
                          open_before=_open_before(db, employee, row.work_date))
        db.add(event)
        db.flush()
        row.event_id = event.id
    row.status, row.approved_by, row.applied_at = 'applied', user.username, _utc(now)
    row.worker_status = 'n/a' if row.source == 'worker' else 'pending'
    for ts in rows:
        db.delete(ts)
    db.flush()
    draft_from_clock(db, row.work_date, row.work_date, employee_ids=[employee.id], actor=user.username, commit=False)
    for ts in db.scalars(select(Timesheet).where(Timesheet.employee_id == employee.id, Timesheet.work_date == row.work_date)):
        current = json.loads(ts.arbzg_flags or '[]')
        for old in findings:
            marked = dict(old) if isinstance(old, dict) else {'finding': old}
            marked['context'] = '更正前'
            if marked not in current:
                current.append(marked)
        ts.arbzg_flags = json.dumps(current, ensure_ascii=False) if current else None
        if findings:
            ts.notes = (ts.notes or '') + '；更正前的工时法问题保留，请核实'
    account = db.get(User, employee.user_id) if employee.user_id else None
    if account is not None and not account.is_active:
        account = None   # a deactivated login (the default after a termination) can neither read the message nor answer: HR gets it
    # "took effect" is not "the day is in order": a day repaired punch by punch is unpaired in between
    state = _day_state(_day(db, employee.id, row.work_date), now)
    note = ' · 注意：当天的有效打卡还不成对（缺上班卡或下班卡），没配上对的部分补齐之前不生成工时' if state == 'unpaired' else ''
    _message(db, row, '打卡更正已生效，请核对', recipient=account.username if account else None,
             text=f'更正 #{row.id} · {_who(db, row.employee_id)} · {row.work_date} {row.clock_time} · {row.reason}{note}')
    _audit(db, row, user, 'apply')
    db.flush()
    # notified: the person has a working login and got the message; otherwise it went to HR (the desk says so instead of 「the person was told」)
    return {**_view(row), 'day_state': state, 'notified': account is not None}


@_atomic
def create_correction(db, user, body: CorrectionIn, now):
    emp = _lock(db, body.employee_id)
    _leader_scope(db, user, emp, body.warehouse_code)
    code, reason, _ = _validate(db, emp, body, now, body.source)
    _photo(db, user, body)
    row = ClockCorrection(**body.model_dump(exclude={'employee_id'}), employee_id=emp.id,
        requested_by=user.username, created_at=_utc(now))
    row.warehouse_code, row.reason = code, reason
    db.add(row)
    db.flush()
    return _apply(db, row, emp, user, now)


@_atomic
def request_correction(db, user, body: CorrectionRequestIn, now):
    emp = _lock(db, _worker(db, user).id)
    code, reason, _ = _validate(db, emp, body, now, 'worker')
    if body.kind == 'add' and _moment(body) > _utc(now):
        raise HTTPException(409, '不能申请尚未发生的打卡时间')
    # T-21: what would stop the approval is checked now (and again when it is approved), so no request is filed that
    # nobody can ever approve: a day whose hours are submitted or entered by hand, or a punch that does not fit the day
    _day_timesheets(db, emp, body.work_date, lock=False)
    events, waiting = _requested_day(db, emp, body.work_date, now)
    if len(waiting) >= MAX_WAITING_PER_DAY:
        raise HTTPException(409, TOO_MANY_WAITING)
    if any(_same_request(r, body, code) for r in waiting):
        raise HTTPException(409, '相同的申请已经在等待审批，不用重复提交')
    if body.kind == 'add':
        # on the day as it will be with this person's other waiting requests: 「作废错的 + 补对的」 and a clock-in
        # with its clock-out can be filed together
        before = _open_before(db, emp, body.work_date, now)
        try:
            _place(events, emp, body, code, now, recorded_by=user.username, open_before=before)   # dry run, nothing is saved
        except HTTPException as refusal:
            # A refusal that points at a punch to void or to complete, while the request would fit without one of
            # their own adds that still waits (a typo they want to replace): say that, instead of pointing at a
            # punch that does not exist.
            if refusal.detail not in (SAME_DIRECTION, SAME_PUNCH, IN_AFTER_LEADING_OUT):
                raise
            for mine in (r for r in waiting if r.kind == 'add'):
                without = _requested_day(db, emp, body.work_date, now, skip={mine.id})[0]
                try:
                    _place(without, emp, body, code, now, recorded_by=user.username, open_before=before)
                except HTTPException:
                    continue
                raise HTTPException(409, CLASHES_WITH_WAITING) from None
            raise refusal
    row = ClockCorrection(**body.model_dump(), employee_id=emp.id, source='worker', requested_by=user.username,
        created_at=_utc(now), status='pending_approval', worker_status='n/a')
    row.warehouse_code, row.reason = code, reason
    db.add(row)
    db.flush()
    # to the people who can decide it — the site leads of that warehouse — and to HR only when there are none
    for name in _approvers(db, row, user.username) or [None]:
        _message(db, row, '打卡更正申请待审批', recipient=name, role=None if name else 'hr', text=_what_text(db, row))
    _audit(db, row, user, 'request')
    return _view(row)


def _locked_row(db, correction_id):
    employee_id = db.scalar(select(ClockCorrection.employee_id).where(ClockCorrection.id == correction_id))
    if employee_id is None:
        raise HTTPException(404, '更正申请不存在')
    emp = _lock(db, employee_id)
    row = db.scalar(select(ClockCorrection).where(ClockCorrection.id == correction_id).execution_options(populate_existing=True))
    return row, emp


def _approve_scope(db, user, row, emp):
    _leader_scope(db, user, emp, row.warehouse_code)
    if row.requested_by == user.username:
        raise HTTPException(403, '不能审批自己的申请')
    if row.status != 'pending_approval' or row.source != 'worker':
        raise HTTPException(409, '该申请已处理')


@_atomic
def approve_correction(db, user, correction_id, now):
    row, emp = _locked_row(db, correction_id)
    _approve_scope(db, user, row, emp)
    return _apply(db, row, emp, user, now)


@_atomic
def reject_correction(db, user, correction_id, body: CorrectionObjectionIn, now):
    row, emp = _locked_row(db, correction_id)
    _approve_scope(db, user, row, emp)
    reason = _reason(body.reason)
    row.status, row.approved_by = 'rejected', user.username
    _audit(db, row, user, 'reject', reason)
    # the requester's login may be deactivated meanwhile (the default after a termination): nobody reads that account, HR gets the message
    account = db.scalar(select(User).where(User.username == row.requested_by, User.is_active.is_(True))) if row.requested_by else None
    _message(db, row, '打卡更正申请已驳回', recipient=account.username if account else None,
             text=(f'更正 #{row.id} · {row.work_date} {row.clock_time} 未通过：{reason}' if account
                   else f'更正 #{row.id} · {_who(db, row.employee_id)} · {row.work_date} {row.clock_time} 未通过：{reason}（申请人没有可用的登录账号，没有收到通知）'))
    return {**_view(row), 'notified': account is not None}


@_atomic
def withdraw_correction(db, user, correction_id, now):
    """The worker takes back their own request while it still waits (a typo, a wrong tap). It ends like a rejected
    one — the journal has no other state for it — with the worker as the one who closed it and 「本人撤回」 as reason."""
    row, emp = _locked_row(db, correction_id)
    if emp.user_id != user.id or row.requested_by != user.username or row.source != 'worker':
        raise HTTPException(403, '只能撤回本人提交的申请')
    if row.status != 'pending_approval':
        raise HTTPException(409, '该申请已处理')
    row.status, row.approved_by = 'rejected', user.username
    _audit(db, row, user, 'withdraw', WITHDRAWN)
    return {**_view(row), 'reject_reason': WITHDRAWN, 'withdrawn': True}


WITHDRAWN = '本人撤回'


def _own_pending(db, user, correction_id, now):
    row, emp = _locked_row(db, correction_id)
    if emp.user_id != user.id:
        raise HTTPException(403, '只能确认或提出本人打卡的异议')
    if row.status != 'applied' or row.worker_status != 'pending':
        raise HTTPException(409, '该更正不在待确认状态')
    if _utc(now) - row.applied_at > WINDOW:
        raise HTTPException(409, '已超过 48 小时，请联系 HR')
    return row


@_atomic
def confirm_correction(db, user, correction_id, now):
    row = _own_pending(db, user, correction_id, now)
    row.worker_status = 'confirmed'
    _audit(db, row, user, 'confirm')
    return _view(row)


@_atomic
def object_correction(db, user, correction_id, body: CorrectionObjectionIn, now):
    row = _own_pending(db, user, correction_id, now)
    row.worker_status, row.worker_objection = 'objected', _reason(body.reason)
    _message(db, row, '打卡更正异议，请 HR 核实', role='hr', text=f'更正 #{row.id}：{row.worker_objection}')
    _audit(db, row, user, 'object')
    return _view(row)


@_atomic
def deem_corrections(db, now):
    ids = list(db.scalars(select(ClockCorrection.id).where(ClockCorrection.status == 'applied',
        ClockCorrection.worker_status == 'pending', ClockCorrection.applied_at < _utc(now) - WINDOW)
        .order_by(ClockCorrection.employee_id, ClockCorrection.id)))
    count = 0
    for correction_id in ids:
        row, _ = _locked_row(db, correction_id)
        if row.status == 'applied' and row.worker_status == 'pending' and row.applied_at < _utc(now) - WINDOW:
            row.worker_status = 'deemed'
            _audit(db, row, SimpleNamespace(username='system', display_name='打卡更正'), 'deem')
            count += 1
    return {'deemed': count}


@_atomic
def escalate_open_days(db, now):
    from backend.services.live_issues import site_leads
    today = now.astimezone(TZ).date()
    keys = db.execute(select(ClockEvent.employee_id, ClockEvent.work_date).where(
        ClockEvent.voided_at.is_(None), ClockEvent.work_date <= today - timedelta(days=2))
        .distinct().order_by(ClockEvent.employee_id, ClockEvent.work_date)).all()
    counts = {'to_site': 0, 'to_hr': 0}
    for emp_id, day in keys:
        # Completion is determined by the effective punches, not the existence of
        # an applied correction: voiding an out-punch can leave the day open again.
        events = _day(db, emp_id, day)
        if _day_state(events, now) in ('empty', 'complete'):
            continue
        # Do not acquire employee write locks for historical complete days. A
        # concurrent correction may finish this candidate while we wait for its lock.
        _lock(db, emp_id)
        events = _day(db, emp_id, day)
        if _day_state(events, now) in ('empty', 'complete'):
            continue
        for role, threshold in (('site', 2), ('hr', 6)):
            if (today - day).days < threshold:
                continue
            # one per person, day, date and level: the subject is the marker (the old raw form is still recognised, so
            # a message sent before this change is not sent again the same day)
            age = (today - day).days
            subject = f'[缺卡跟进·{"HR" if role == "hr" else "现场"}] {_who(db, emp_id)} {day} 打卡不完整，已 {age} 天'[:200]
            legacy = f'[correction:{emp_id}:{day}:{today}:{role}]'
            if db.scalar(select(SystemMessage.id).where(SystemMessage.subject.in_([subject, legacy])).limit(1)):
                continue
            recipients = ([u.username for u in site_leads(db, SimpleNamespace(
                warehouse_code=events[-1].warehouse_code, employee_id=emp_id, job_id=None))] if role == 'site' else [])
            for name in recipients or [None]:
                db.add(SystemMessage(sender='system', sender_display='缺卡跟进', recipient=name,
                    recipient_role=None if name else 'hr', subject=subject,
                    body=(f'{_who(db, emp_id)} · {day} · 仓库 {events[-1].warehouse_code or "—"}：有效打卡不完整，已过去 {age} 天。'
                          f'请和本人核对后补录或作废（打卡更正）；补齐之前这一天不生成工时。'
                          + ('现场 6 天内没有处理，转 HR 跟进。' if role == 'hr' else '')),
                    msg_type='task', priority='high'))
            counts['to_' + role] += 1
            db.flush()
    return counts


# F-24 (owner decision 2026-11-12, option A): a worker's request that the 7-day window has overtaken is not approved any more —
# it is closed by the system, the worker, HR and the site leads are told, and it goes on as an operations case. No new request is
# made for the worker.
EXPIRED = '超过 7 天审批期限，已自动关闭'
# … unless a lead has meanwhile made the same correction directly: then nothing is left to hand over
MOOT = '超过 7 天审批期限，但现场负责人已直接更正了这一天，申请不再需要，已自动关闭'


def expire_overdue(db, now):
    """Close the waiting worker requests whose work date has left the correction window (the same rule as _validate's: today and
    the 7 days before), tell the people concerned, and hand each over as an operations case (an existing open case of that
    person and day gets the request attached instead). Each request is processed on its own: one that cannot be handed over stays
    waiting and is tried again at the next run. Returns {'expired': n}."""
    from backend.services import clock_correction_cases as cases
    system = SimpleNamespace(username='system', display_name='打卡更正')
    today = now.astimezone(TZ).date()
    ids = list(db.scalars(select(ClockCorrection.id).where(ClockCorrection.status == 'pending_approval',
        ClockCorrection.source == 'worker', ClockCorrection.work_date < today - timedelta(days=7))
        .order_by(ClockCorrection.employee_id, ClockCorrection.id)))
    done = 0
    for correction_id in ids:
        try:
            if _expire_one(db, correction_id, now, system, cases):
                done += 1
        except Exception:   # one request must not stop the others; it is tried again at the next run
            db.rollback()
            logger.exception('expire_overdue failed for correction %s', correction_id)
    return {'expired': done}


def _is_moot(db, row, emp):
    """Has a lead already done what the request asks (the same punch is there, or the punch to void is voided)? Approving it
    would be refused, and a case for it would only ask operations to look at a day that is in order."""
    if row.kind == 'void':
        target = db.get(ClockEvent, row.event_id) if row.event_id else None
        return target is not None and target.voided_at is not None
    try:
        instant = _moment(row)
    except HTTPException:   # a time the clock change swallows or doubles: leave it to a person
        return False
    day = _day(db, emp.id, row.work_date)
    return any(e.clock_type == row.clock_type and e.warehouse_code == row.warehouse_code and at == instant
               for e, at in zip(day, _times(day)))


def _case_handlers(db, code, emp, requester, creator=None):
    """([(username, role)], reviewer, anyone): who to tell that a case of site ``code`` waits — the site's leads and, if none of
    them can review it, those above them who have the site in scope, and if there is nobody, the top roles that have it in scope — never the requester, the person or (for the review) the case's creator; whether the site has a lead who can review it
    (``reviewer``); and whether anybody at all can (``anyone``: if not, HR must appoint somebody). Only some of them may open the
    case page (clock_correction_cases.ROLES; a team leader may not): they are asked to review, the others are only told. The review
    needs someone other than the case's ``creator`` (four eyes) and other than the person (a manager's own punches): a case that the
    site's only manager opened by hand has no reviewer there, and those above are asked."""
    from backend.services import clock_correction_cases as cases
    from backend.services.access import effective_warehouse_codes
    leads = [u for u in _site_leads(db, code, emp.id, requester) if u.id != emp.user_id]
    people = {u.username: u.role for u in leads}

    def can(name, role):
        return role in cases.ROLES and name != creator

    reviewer = any(can(u.username, u.role) for u in leads)
    if not reviewer:
        above = ('regional_manager', 'operations_director', 'mgr', 'wh')       # the roles of clock_correction_cases.ROLES above a site's own lead
        for u in db.scalars(select(User).where(User.is_active.is_(True), User.role.in_(above))):
            scope = effective_warehouse_codes(db, u)
            if (scope is None or code in scope) and u.username not in (requester, creator) and u.id != emp.user_id:
                people[u.username] = u.role
        if not any(can(name, role) for name, role in people.items()):
            for u in db.scalars(select(User).where(User.is_active.is_(True), User.role.in_(('admin', 'chair', 'ceo')))):
                scope = effective_warehouse_codes(db, u)   # (an account bound to a business line or a site cannot open this case either)
                if (scope is None or code in scope) and u.username not in (requester, creator) and u.id != emp.user_id:
                    people[u.username] = u.role
    anyone = any(can(name, role) for name, role in people.items())
    return sorted(people.items()), reviewer, anyone


@_atomic
def _expire_one(db, correction_id, now, system, cases):
    row, emp = _locked_row(db, correction_id)
    if row.status != 'pending_approval' or row.source != 'worker':
        return False                       # decided or withdrawn while we waited for the lock (the work date cannot change)
    row.status, row.approved_by = 'rejected', system.username
    what = _what_text(db, row)
    closed = '这条申请已超过 7 天审批期限，已自动关闭，没有生效，原打卡和工时没有修改。'
    requester = db.scalar(select(User).where(User.username == row.requested_by, User.is_active.is_(True))) if row.requested_by else None
    if _is_moot(db, row, emp):
        _audit(db, row, system, 'moot', MOOT)
        if requester is not None:
            _message(db, row, '打卡更正申请已关闭', recipient=requester.username,
                     text=f'{what}\n这条申请已超过 7 天审批期限；现场负责人已经直接更正了这一天，申请不再需要，已自动关闭。原打卡和工时没有再修改。')
        return True
    case, created = cases.open_for_expired(db, row, emp, now=now)
    handlers, reviewer, anyone = _case_handlers(db, case.warehouse_code, emp, row.requested_by, creator=case.created_by)
    # what the desk's history line says: where the request went (another site's case, a site with no manager who can review it, or
    # a case that nobody can review) and whether the worker was told — as it was when it happened, not as the login is later
    elsewhere = case.warehouse_code != row.warehouse_code
    if not anyone:   # another site's case that nobody can review stays "another site's" on this site's desk
        into = 'other_site_nobody' if elsewhere else 'nobody'
    else:
        into = 'other_site' if elsewhere else (None if reviewer else 'no_manager')
    _audit(db, row, system, 'expire', json.dumps({'text': EXPIRED, 'into': into, 'reached': requester is not None}, ensure_ascii=False))
    subject = '打卡更正申请已过期，已转运营处理'
    verb = '转为' if created else '并入'
    who = '驻仓经理' if reviewer else '运营负责人'
    nobody = '目前没有人能复核这个案件（需要一位有权看这个现场的驻仓经理及以上，而且不是案件的创建人、申请人或当事人本人），已请人事指定复核人'
    told = set()

    def tell(name, text):
        if name not in told:
            told.add(name)
            _message(db, row, subject, recipient=name, text=text)
    # who is asked to review (they can open the case page, and did not open the case: four eyes) and who is only told (a team
    # leader, HR: the page is not theirs; the case's creator: somebody else reviews it)
    review = '请在「工时更正案件」里复核；系统没有另提申请。'
    inform = (f'由{who}在「工时更正案件」里处理，无需你操作；系统没有另提申请。' if anyone
              else f'{nobody}，无需你操作；系统没有另提申请。')
    other = '另一位驻仓经理' if reviewer else '运营负责人'
    own_case = (f'这个案件是你开的，不能自己复核，由{other}在「工时更正案件」里复核，无需你操作；系统没有另提申请。' if anyone
                else f'这个案件是你开的，不能自己复核；{nobody}，无需你操作；系统没有另提申请。')

    def asked(name, role, other=inform):
        return review if role in cases.ROLES and name != case.created_by else (own_case if name == case.created_by else other)
    if case.warehouse_code == row.warehouse_code:
        mine = (f'已{verb}运营更正案件 #{case.id}，由{who}在「工时更正案件」里处理，请等候结果；系统没有替你另提申请。' if anyone
                else f'已{verb}运营更正案件 #{case.id}，目前还没有人可以复核，已请人事安排，请等候结果；系统没有替你另提申请。')
        for name, role in handlers:
            tell(name, f'{what}\n{closed}已{verb}运营更正案件 #{case.id}，{asked(name, role)}')
        # HR: nothing to review — but when the worker could not be reached HR is the one who has to, said below, so the line
        # that says "nothing for you to do" is left out then
        staff = (f'已{verb}运营更正案件 #{case.id}，' + (inform if requester is not None else f'由{who}在「工时更正案件」里处理；系统没有另提申请。')
                 if anyone else f'已{verb}运营更正案件 #{case.id}，但{nobody}：请人事为这个现场指定能复核的负责人（或给相应的人开通权限）；系统没有另提申请。')
    else:
        # the person already has an open case at another site (one case per person and day): the request went into it. Its number
        # and site are for that site's people only (a lead cannot open a case of a site they do not run)
        mine = ('你当天在其他现场已有未结的运营案件，申请已并入，由有跨现场权限的负责人协调处理，请等候结果；系统没有替你另提申请。' if anyone
                else '你当天在其他现场已有未结的运营案件，申请已并入；目前还没有人可以复核那个案件，已请人事安排，请等候结果；系统没有替你另提申请。')
        for name, role in handlers:
            tell(name, f'{what}\n来自现场 {row.warehouse_code} 的更正申请已超过 7 天审批期限，已自动关闭，没有生效，'
                       f'已并入你们现场的运营更正案件 #{case.id}，{asked(name, role)}原打卡和工时没有修改。')
        for name in _approvers(db, row, row.requested_by):
            tell(name, f'{what}\n{closed}这个人当天在其他现场已有未结的运营案件，申请已并入那个案件，本现场看不到它；'
                       + ('请与有跨现场权限的负责人协调，系统没有另提申请。' if anyone
                          else '目前还没有人可以复核那个案件，已请人事安排；系统没有另提申请。'))
        staff = ('这个人当天在其他现场已有未结的运营案件，申请已并入那个案件；系统没有另提申请。' if anyone
                 else f'这个人当天在其他现场（{case.warehouse_code}）已有未结的运营案件 #{case.id}，申请已并入，但{nobody}：'
                      f'请人事为现场 {case.warehouse_code} 指定能复核的负责人（或给相应的人开通权限）；系统没有另提申请。')
    if requester is not None:
        _message(db, row, subject, recipient=requester.username, text=f'{what}\n{closed}{mine}')
    hr = f'{what}\n{closed}{staff}'
    if requester is None:   # a deactivated or missing login (the default after a termination) cannot read it: HR must reach the person
        hr += '\n申请人的账号已停用或没有关联，没有收到通知，请人事联系本人。'
    _message(db, row, subject, role='hr', text=hr)
    return True


def hourly(db):
    """The hourly follow-ups of the correction desk. Each step runs even if an earlier one failed (the first failure is
    raised at the end, for the job log): a step that cannot finish must not keep the others from running."""
    now = datetime.now(TZ)
    total, failure = 0, None
    for step in (lambda: deem_corrections(db, now)['deemed'], lambda: sum(escalate_open_days(db, now).values()),
                 lambda: expire_overdue(db, now)['expired']):
        try:
            total += step()
        except Exception as error:
            db.rollback()
            logger.exception('clock correction hourly step failed')
            failure = failure or error
    if failure is not None:
        raise failure
    return total


def day_punches(db, user, work_date, now, employee_id=None):
    """F-16: the punches of one person on one work date — what a correction needs to name the punch to void (its id,
    direction, time, warehouse) without anyone typing ids from memory. Voided punches are listed too, marked.

    Without employee_id: the caller's own punches (a worker preparing a request). With employee_id: for the roles that
    may correct others, inside the same scope as the correction itself (site scope and, for a team leader, the people
    of their work packages) — only the punches at warehouses the caller may act at. Limited to the correction window
    (today and the 7 days before)."""
    from backend.routers.clock import ROLL_CALL_ROLES
    from backend.services.access import site_warehouse_codes
    today = now.astimezone(TZ).date()
    if not today - timedelta(days=7) <= work_date <= today:
        raise HTTPException(409, '只能更正今天及此前 7 天的打卡')
    own = _worker_or_none(db, user)
    mine = employee_id is None or (own is not None and own.id == employee_id)
    if mine:
        if own is None:
            raise HTTPException(404, '当前账号没有关联员工档案')
        employee, codes = own, None
    else:
        if user.role not in ROLL_CALL_ROLES:
            raise HTTPException(403, '只能查看本人的打卡')
        employee, codes = db.get(Employee, employee_id), site_warehouse_codes(db, user)
    rows = [] if employee is None else list(db.scalars(select(ClockEvent).where(
        ClockEvent.employee_id == employee.id, ClockEvent.work_date == work_date).order_by(ClockEvent.order_key, ClockEvent.id)))
    if not mine:
        # Someone outside the caller's correction scope reads exactly like an id that does not exist: neither a name
        # nor the fact that the person exists is given away (as roll call does, F-P7).
        inside = employee is not None
        if inside:
            try:
                require_team_member(db, user, [employee.id])
            except HTTPException:
                inside = False
        if inside and codes is not None:
            from backend.routers.clock import employee_site_codes
            at = {(e.warehouse_code or '').strip().upper() for e in rows}
            at |= {c.strip().upper() for c in employee_site_codes(db, employee, work_date)}
            inside = bool(at & codes)
        if not inside:
            raise HTTPException(404, '员工不存在')
    effective = [e for e in rows if e.voided_at is None]
    offsets = {e.id: (at.replace(tzinfo=timezone.utc).astimezone(TZ).date() - work_date).days
               for e, at in zip(effective, _times(effective))}
    for e in rows:                      # a voided punch is not part of the day any more: its own record says when it was
        if e.voided_at is not None and e.created_at is not None:
            offsets[e.id] = (e.created_at.replace(tzinfo=timezone.utc).astimezone(TZ).date() - work_date).days
    out = []
    for e in rows:
        code = (e.warehouse_code or '').strip().upper()
        if codes is not None and code not in codes:
            continue
        out.append({'id': e.id, 'work_date': work_date.isoformat(), 'clock_type': e.clock_type,
                    'clock_time': str(e.clock_time)[:5], 'warehouse_code': code, 'day_offset': offsets.get(e.id, 0),
                    'method': e.clock_method, 'voided': e.voided_at is not None})
    return {'employee_id': employee.id, 'employee': _who(db, employee.id), 'work_date': work_date.isoformat(), 'punches': out}


PEOPLE_FOUND = 8
PEOPLE_CHUNK, PEOPLE_CHUNKS = 400, 5   # candidates are read 400 at a time, up to 2000, until enough of them pass the exact check


def correction_people(db, user, q, now, limit=PEOPLE_FOUND):
    """T-18: the people a lead can pick for a direct correction — the reach of the correction itself, which is wider than the
    employee list's (that one knows the home warehouse and today's placements only): the home and secondary warehouses, a
    placement or a punch at one of the lead's sites in the correction window, and — for a team leader appointed to work packages
    — the people of those packages. Someone who left within the window is still found (the server lets the last working days
    be corrected); the lead's own record never is (nobody corrects their own punches). Only what the list shows is returned:
    id, number, name, and whether the person has left."""
    from sqlalchemy import and_, case, func, or_
    from backend.models.domain import WorkAssignment
    from backend.routers.clock import ROLL_CALL_ROLES
    from backend.services import sites as site_rules
    from backend.services.access import site_warehouse_codes, team_leader_scope
    if user.role not in ROLL_CALL_ROLES:
        raise HTTPException(403, '无更正权限，不能查找员工')
    q = (q or '').replace('\x00', '').strip()   # a NUL byte in the text is an error on PostgreSQL, and nobody's name
    if len(q) < 2:
        return []
    today = now.astimezone(TZ).date()
    first = today - timedelta(days=7)

    def like(text):
        return '%' + text.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'
    from backend.services.emp_no import normalize_emp_no
    found = or_(Employee.name.ilike(like(q), escape='\\'), Employee.emp_no.ilike(like(q), escape='\\'))
    number = normalize_emp_no(q)   # an employee number typed full-width, with spaces or another dash finds the same person
    if number:
        found = or_(found, Employee.emp_no.ilike(like(number), escape='\\'))
    stmt = select(Employee).where(
        found,
        or_(Employee.status == 'active', and_(Employee.leave_date.is_not(None), Employee.leave_date >= first)),
        or_(Employee.user_id.is_(None), Employee.user_id != user.id))
    if getattr(user, 'bound_supplier_id', None):   # the account's own bindings, as for the employee list
        stmt = stmt.where(Employee.supplier_id == user.bound_supplier_id)
    if getattr(user, 'bound_biz_line', None):
        stmt = stmt.where(Employee.biz_line == user.bound_biz_line)
    scope = team_leader_scope(db, user)
    if scope is not None:
        stmt = stmt.where(Employee.id.in_(scope['employee_ids'] or [-1]))
    codes = site_warehouse_codes(db, user)
    placed = punched = None
    if codes is not None:
        placed = select(WorkAssignment.employee_id).where(
            WorkAssignment.warehouse_code.in_(codes), WorkAssignment.status.in_(site_rules.LIVE_PLACEMENT_STATES),
            WorkAssignment.effective_from <= today,
            or_(WorkAssignment.effective_until.is_(None), WorkAssignment.effective_until >= first))
        punched = select(ClockEvent.employee_id).where(
            ClockEvent.warehouse_code.in_(codes), ClockEvent.work_date >= first, ClockEvent.work_date <= today)
        # a pre-filter that never leaves out anyone the exact check below would let through (the secondary warehouses are free text: a JSON
        # list in any layout, or an old comma list); it may let through more ('W1' is in '["W10"]'), which the check drops
        stmt = stmt.where(or_(
            func.upper(Employee.primary_warehouse).in_(codes),
            *[func.upper(Employee.secondary_warehouses).contains(c.upper(), autoescape=True) for c in codes],
            Employee.id.in_(placed), Employee.id.in_(punched)))
    ordered = stmt.order_by(case((Employee.status == 'active', 0), else_=1), Employee.name, Employee.id)
    wanted = max(1, min(limit, 20))
    reaches = None
    found_rows = []
    for chunk in range(PEOPLE_CHUNKS):
        rows = list(db.scalars(ordered.limit(PEOPLE_CHUNK).offset(chunk * PEOPLE_CHUNK)))
        fetched = len(rows)
        if codes is not None and rows:   # decide by the rule of the correction itself (sites_on, day by day), chunk by chunk
            if reaches is None:
                # From the day the switch 「only by placement」 applies the home warehouse grants nothing and a secondary warehouse only
                # where no AÜG package runs that day; before it (or with the switch off) home and secondary warehouses grant. At most
                # one query per day of the window, and none while the switch is off.
                switch = site_rules.switch_state(db)
                since = switch.get('effective_from') if switch.get('enabled') else None
                old_rule = since is None or first < since
                held = [set(site_rules.aueg_sites(db, d)) for d in (first + timedelta(days=i) for i in range((today - first).days + 1))
                        if since is not None and d >= since]
                reaches = lambda e, near: (e.id in near or (old_rule and site_rules.assigned_codes(e) & codes)
                                           or any((site_rules.secondary_codes(e) - on_site) & codes for on_site in held))
            ids = [e.id for e in rows]
            near = set(db.scalars(placed.where(WorkAssignment.employee_id.in_(ids)))) | set(db.scalars(punched.where(ClockEvent.employee_id.in_(ids))))
            rows = [e for e in rows if reaches(e, near)]
        found_rows.extend(rows)
        if len(found_rows) >= wanted or fetched < PEOPLE_CHUNK:
            break
    rows = found_rows
    return [{'id': e.id, 'emp_no': e.emp_no, 'name': e.name, 'status': e.status} for e in rows[:wanted]]


def _worker_or_none(db, user):
    try:
        return _worker(db, user)
    except HTTPException:
        return None
