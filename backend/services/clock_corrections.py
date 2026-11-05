"""Transactional corrections. Original punches are retained; only untouched clock drafts are regenerated.

An employee write lock serializes corrections on SQLite and PostgreSQL. All state, audit,
drafts and messages commit together. Submitted/manual timesheets require a separate workflow.
"""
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


def _leader_scope(db, user, employee, code):
    from backend.routers.clock import ROLL_CALL_ROLES
    if user.role not in ROLL_CALL_ROLES or employee.user_id == user.id:
        raise HTTPException(403, '无更正权限，不能批准或直接更正本人的打卡')
    require_site_scope(db, user, code)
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
    # An existing punch proves historical presence at a pending/unassigned site.
    at_site = db.scalar(select(ClockEvent.id).where(
        ClockEvent.employee_id == employee.id, ClockEvent.work_date == body.work_date,
        ClockEvent.warehouse_code == code, ClockEvent.voided_at.is_(None)).limit(1))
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
        raise HTTPException(409, '此时间在冬令时切换时出现两次，请指定 time_fold（0/1）')
    return next(v for f, v in candidates if f == (body.time_fold or 0))


def _position(events, instant):
    times = shifts.instants(events)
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


def _message(db, row, subject, *, recipient=None, role=None, text=None):
    # Never turn a worker with no linked login into a broadcast.
    if recipient is None and role is None:
        role = 'hr'
    db.add(SystemMessage(sender='system', sender_display='打卡更正', recipient=recipient, recipient_role=role,
        subject=subject, body=text or f'更正 #{row.id} · 员工 #{row.employee_id} · {row.work_date} {row.clock_time} · {row.reason}',
        msg_type='task', priority='high'))


def _audit(db, row, user, action, detail=None):
    db.add(AuditLog(username=user.username, user_display=user.display_name, action='clock_correction_' + action,
        target_table='clock_corrections', target_id=str(row.id), detail=detail or json.dumps(_view(row), ensure_ascii=False)))


def _apply(db, row, employee, user, now):
    from backend.services.clock_drafts import draft_from_clock
    rows = list(db.scalars(select(Timesheet).where(Timesheet.employee_id == employee.id,
        Timesheet.work_date == row.work_date).with_for_update().execution_options(populate_existing=True)))
    if any(r.approval_status != 'draft' or r.origin != 'clock' for r in rows):
        raise HTTPException(409, '当天已有提交或人工工时，请交 HR 处理；此入口不会覆盖')
    findings = []
    for old in db.scalars(select(ClockCorrection).where(ClockCorrection.employee_id == employee.id,
            ClockCorrection.work_date == row.work_date, ClockCorrection.status == 'applied')):
        findings.extend(json.loads(old.prior_findings or '[]'))
    for ts in rows:
        findings.extend(json.loads(ts.arbzg_flags or '[]'))
    findings = list({json.dumps(x, sort_keys=True, ensure_ascii=False): x for x in findings}.values())
    row.prior_findings = json.dumps(findings, ensure_ascii=False)
    code, _, target = _validate(db, employee, row, now, row.source)
    events = _day(db, employee.id, row.work_date)
    if row.kind == 'void':
        # Employee lock serializes all correction writes; ORM mutation preserves the time audit journal.
        db.refresh(target)
        if target.voided_at is not None:
            raise HTTPException(409, '打卡已经作废')
        target.voided_at, target.voided_by = _utc(now), row.id
    else:
        instant = _moment(row)
        if instant > _utc(now):
            raise HTTPException(409, '不能补录尚未发生的打卡时间')
        pos, i = _position(events, instant)
        if any(e.clock_type == row.clock_type and e.warehouse_code == code and at == instant
               for e, at in zip(events, shifts.instants(events))):
            raise HTTPException(409, '已有相同的有效打卡')
        event = ClockEvent(employee_id=employee.id, emp_name=employee.name, work_date=row.work_date,
            clock_type=row.clock_type, clock_time=row.clock_time + ':00', warehouse_code=code,
            clock_method='correction', recorded_by=user.username, created_at=instant, sequence_position=pos)
        trial = events[:i] + [event] + events[i:]
        # Work-date/day-offset must agree with the established night-shift timeline.
        if shifts.instants(trial)[i] != instant:
            raise HTTPException(409, '日期与夜班时间线不一致，请核实 work_date / day_offset')
        if (i and events[i-1].clock_type == row.clock_type) or (i < len(events) and events[i].clock_type == row.clock_type):
            raise HTTPException(409, '已有同方向打卡，请先作废错误记录再补录')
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
    _message(db, row, '打卡更正已生效，请核对', recipient=account.username if account else None)
    _audit(db, row, user, 'apply')
    db.flush()
    return _view(row)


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
    row = ClockCorrection(**body.model_dump(), employee_id=emp.id, source='worker', requested_by=user.username,
        created_at=_utc(now), status='pending_approval', worker_status='n/a')
    row.warehouse_code, row.reason = code, reason
    db.add(row)
    db.flush()
    _message(db, row, '打卡更正申请待审批', role='hr')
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
    _message(db, row, '打卡更正申请已驳回', recipient=row.requested_by, text=reason)
    return _view(row)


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
    from backend.services.clock_drafts import _pairs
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
        if not events or (_pairs(events) is not None and not shifts.is_break(events[-1])):
            continue
        # Do not acquire employee write locks for historical complete days. A
        # concurrent correction may finish this candidate while we wait for its lock.
        _lock(db, emp_id)
        events = _day(db, emp_id, day)
        if not events or (_pairs(events) is not None and not shifts.is_break(events[-1])):
            continue
        for role, threshold in (('site', 2), ('hr', 6)):
            if (today - day).days < threshold:
                continue
            marker = f'[correction:{emp_id}:{day}:{today}:{role}]'
            if db.scalar(select(SystemMessage.id).where(SystemMessage.subject == marker).limit(1)):
                continue
            recipients = ([u.username for u in site_leads(db, SimpleNamespace(
                warehouse_code=events[-1].warehouse_code, employee_id=emp_id, job_id=None))] if role == 'site' else [])
            for name in recipients or [None]:
                db.add(SystemMessage(sender='system', sender_display='缺卡跟进', recipient=name,
                    recipient_role=None if name else 'hr', subject=marker,
                    body=f'员工 #{emp_id} · {day} 打卡不完整，请核实补录（D+{threshold}）', msg_type='task', priority='high'))
            counts['to_' + role] += 1
            db.flush()
    return counts


def hourly(db):
    now = datetime.now(TZ)
    return deem_corrections(db, now)['deemed'] + sum(escalate_open_days(db, now).values())
