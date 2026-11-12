"""Evidence-only cases. No action in this module alters punches, hours, pay or invoices."""
import hashlib
import json
from datetime import timedelta
from types import SimpleNamespace
from fastapi import HTTPException
from sqlalchemy import or_, select
from backend.models.clock import ClockEvent
from backend.models.clock_correction_case import ClockCorrectionCase as Case, ClockCorrectionCaseEvent as Event
from backend.models.employee import Employee
from backend.models.timesheet import Timesheet
from backend.models.warehouse import Warehouse
from backend.models.user import User
from backend.models.message import SystemMessage
from backend.models.audit_log import AuditLog
from backend.services.access import effective_warehouse_codes, require_site_scope
from backend.services.clock_corrections import _atomic, _lock, _reason, _utc, TZ
from backend.services.payroll_cycle import is_closed

ROLES = {'admin', 'chair', 'ceo', 'operations_director', 'regional_manager', 'warehouse_manager', 'mgr', 'wh'}
ACTIVE = ('open', 'waiting_policy')


def _role(user):
    if user.role not in ROLES:
        raise HTTPException(403, '仅运营端驻仓经理及以上可处理更正案件')


def _scope(db, user, code):
    _role(user)
    return require_site_scope(db, user, code)


def _json(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, default=str)


def sites(db, user):
    _role(user)
    codes = effective_warehouse_codes(db, user)
    stmt = select(Warehouse).order_by(Warehouse.code)
    if codes is not None:
        stmt = stmt.where(Warehouse.code.in_(codes))
    return [{'code': w.code, 'name': w.name} for w in db.scalars(stmt)]


def people(db, user, code, day):
    code = _scope(db, user, code)
    punches = select(ClockEvent.employee_id).where(ClockEvent.warehouse_code == code, ClockEvent.work_date == day)
    sheets = select(Timesheet.employee_id).where(Timesheet.warehouse_code == code, Timesheet.work_date == day)
    return [{'id': e.id, 'name': e.name, 'emp_no': e.emp_no} for e in db.scalars(select(Employee)
        .where(or_(Employee.id.in_(punches), Employee.id.in_(sheets))).order_by(Employee.name, Employee.id))]


def _snapshot(db, employee_id, day, code, end_day_offset=0):
    # Snapshot only attendance/status fields at the authorized site; never pay rates or other sites.
    punches = list(db.scalars(select(ClockEvent).where(ClockEvent.employee_id == employee_id,
        ClockEvent.work_date == day, ClockEvent.warehouse_code == code).order_by(ClockEvent.order_key, ClockEvent.id)
        .execution_options(populate_existing=True)))
    sheets = list(db.scalars(select(Timesheet).where(Timesheet.employee_id == employee_id,
        Timesheet.work_date == day, Timesheet.warehouse_code == code).order_by(Timesheet.id)
        .execution_options(populate_existing=True)))
    def fields(row, keys):
        return {key: getattr(row, key) for key in keys}
    periods = {day.strftime('%Y-%m'), (day + timedelta(days=end_day_offset)).strftime('%Y-%m')}
    periods.update(t.paid_period for t in sheets if t.paid_period)
    return json.loads(_json({
        'punches': [fields(p, ('id', 'clock_type', 'clock_time', 'reason', 'break_declaration',
                               'declared_break_minutes', 'break_objection', 'voided_at', 'voided_by',
                               'sequence_position')) for p in punches],
        'timesheets': [fields(t, ('id', 'ts_no', 'start_time', 'end_time', 'hours', 'break_minutes',
                                 'origin', 'approval_status', 'paid_period')) for t in sheets],
        'closed_periods': sorted(p for p in periods if is_closed(db, p)),
        'accounting_restricted': any(t.paid_period or t.approval_status == 'booked' for t in sheets),
    }))


def _fingerprint(snapshot):
    return hashlib.sha256(_json(snapshot).encode()).hexdigest()


def context(db, user, employee_id, day, code, end_day_offset=0):
    code = _scope(db, user, code)
    snapshot = _snapshot(db, employee_id, day, code, end_day_offset)
    if not snapshot['punches'] and not snapshot['timesheets']:
        raise HTTPException(403, '所选现场与日期没有可核对记录')
    return snapshot


def _view(db, row, *, detail=False, user=None):
    emp = db.get(Employee, row.employee_id)
    result = {'id': row.id, 'employee_id': row.employee_id, 'emp_name': emp.name, 'emp_no': emp.emp_no,
              'work_date': str(row.work_date), 'warehouse_code': row.warehouse_code, 'status': row.status,
              'reason': row.reason, 'created_by': row.created_by, 'created_at': row.created_at.isoformat() + 'Z',
              'version': row.version}
    if detail:
        proposal = json.loads(row.proposal)
        current = _snapshot(db, row.employee_id, row.work_date, row.warehouse_code, proposal['end_day_offset'])
        result.update(evidence=row.evidence, proposal=proposal, original=json.loads(row.original_snapshot),
                      current=current, fingerprint=_fingerprint(current),
                      source_changed=_fingerprint(current) != _fingerprint(json.loads(row.original_snapshot)),
                      can_review=bool(user and row.created_by != user.username and emp.user_id != user.id),
                      can_note=bool(user and emp.user_id != user.id),
                      can_withdraw=bool(user and row.created_by == user.username and emp.user_id != user.id),
                      events=[{'action': e.action, 'actor': e.actor, 'note': e.note, 'at': e.created_at.isoformat() + 'Z'}
                              for e in db.scalars(select(Event).where(Event.case_id == row.id).order_by(Event.id))])
    return result


def list_cases(db, user):
    _role(user)
    stmt = select(Case)
    codes = effective_warehouse_codes(db, user)
    if codes is not None:
        stmt = stmt.where(Case.warehouse_code.in_(codes))
    return [_view(db, r) for r in db.scalars(stmt.order_by(Case.id.desc()).limit(500))]


def get_case(db, user, case_id):
    _role(user)
    row = db.get(Case, case_id)
    if row is None:
        raise HTTPException(404, '案件不存在')
    _scope(db, user, row.warehouse_code)
    return _view(db, row, detail=True, user=user)


def _record(db, row, user, action, note, now):
    db.add(Event(case_id=row.id, action=action, actor=user.username, note=note, created_at=_utc(now)))
    db.add(AuditLog(username=user.username, user_display=user.display_name, action='clock_case_' + action,
                    target_table='clock_correction_cases', target_id=str(row.id),
                    detail=_json({'status': row.status, 'version': row.version, 'note': note})))
    emp = db.get(Employee, row.employee_id)
    worker = db.get(User, emp.user_id) if emp.user_id else None
    recipients = {row.created_by} - {'system'}   # a case the system opened (F-24) has no mailbox of its own: the worker is told
    if worker:
        recipients.add(worker.username)
    labels = {'open': '待复核', 'waiting_policy': '待处理规则确认', 'rejected': '已拒绝', 'withdrawn': '已撤回'}
    body = f'{row.work_date} · {row.warehouse_code} · {labels[row.status]}\n{note}\n原打卡、工时及账务未修改。'
    for name in recipients:
        db.add(SystemMessage(sender=user.username, sender_display=user.display_name, recipient=name,
            subject=f'工时更正案件 #{row.id} 状态更新', body=body, msg_type='task'))
    if row.created_by == 'system' and (worker is None or not worker.is_active):
        # the worker of a case the system opened cannot read the outcome (deactivated or no login): HR, told when it was opened, hears it
        db.add(SystemMessage(sender=user.username, sender_display=user.display_name, recipient=None, recipient_role='hr',
            subject=f'工时更正案件 #{row.id} 状态更新', body=f'{emp.name} · {body}', msg_type='task'))
    db.flush()


@_atomic
def create_case(db, user, body, now):
    code = _scope(db, user, body.warehouse_code)
    emp = _lock(db, body.employee_id)
    if emp.user_id == user.id:
        raise HTTPException(403, '不能处理本人的工时更正案件')
    if body.work_date > now.astimezone(TZ).date():
        raise HTTPException(400, '不能为未来工作日建案')
    _reason(body.reason)
    _reason(body.evidence)
    proposal = {'start': body.proposed_start, 'end': body.proposed_end, 'end_day_offset': body.end_day_offset}
    if not body.end_day_offset and body.proposed_end <= body.proposed_start:
        raise HTTPException(400, '跨夜请勾选次日结束，否则结束时间须晚于开始时间')
    snapshot = _snapshot(db, emp.id, body.work_date, code, body.end_day_offset)
    if not snapshot['punches'] and not snapshot['timesheets']:
        raise HTTPException(403, '该员工在所选现场与日期没有可核对记录')
    key = f'{emp.id}:{body.work_date}'
    existing = db.scalar(select(Case).where(Case.active_key == key))
    if existing:
        if existing.warehouse_code != code:
            raise HTTPException(409, '同一天已有未结案件，请交有跨现场权限的负责人协调')
        # Retry reuses an identical request; conflicting content never disappears silently.
        if (existing.reason, existing.evidence, existing.proposal) != (body.reason.strip(), body.evidence.strip(), _json(proposal)):
            raise HTTPException(409, '当天已有未结案件，请打开原案件补充意见')
        return _view(db, existing, detail=True, user=user)
    row = Case(employee_id=emp.id, work_date=body.work_date, warehouse_code=code, active_key=key,
               reason=body.reason.strip(), evidence=body.evidence.strip(), proposal=_json(proposal),
               original_snapshot=_json(snapshot), created_by=user.username, created_at=_utc(now), updated_at=_utc(now))
    db.add(row)
    db.flush()
    _record(db, row, user, 'create', row.reason, now)
    return _view(db, row, detail=True, user=user)


def open_for_expired(db, row, emp, *, now):
    """F-24: a worker's correction request that the 7-day window has overtaken goes on as an operations case, created by the
    system (so any warehouse manager or above with the site's scope can review it — the review needs someone other than the
    creator). It carries the request as the proposal; the day may have no punches and no hours at all (that is often why the
    punch was asked for), which a case made by hand may not. If that person and day already have an open case, the request
    is attached to it as an event instead (a case of another site too: one case per person and day — the caller tells that
    site's people). Nothing here touches punches, hours, pay or invoices. The caller holds the employee lock and commits; the
    people concerned are told by the caller. Returns (case, created).

    Only the worker's own words are stored as text; the rest is the structured request, which the page words in the
    reader's language."""
    system = SimpleNamespace(username='system', display_name='打卡更正')
    code = row.warehouse_code
    key = f'{emp.id}:{row.work_date}'
    offset = row.day_offset or 0
    request = {'id': row.id, 'kind': row.kind, 'clock_type': row.clock_type, 'clock_time': row.clock_time[:5], 'day_offset': offset,
               'warehouse_code': code, 'requested_by': row.requested_by, 'created_at': f'{row.created_at:%Y-%m-%dT%H:%M}Z'}
    existing = db.scalar(select(Case).where(Case.active_key == key))
    if existing is not None:
        existing.version += 1
        existing.updated_at = _utc(now)
        db.add(Event(case_id=existing.id, action='expired_request', actor=system.username,
                     note=_json({**request, 'reason': row.reason}), created_at=_utc(now)))
        db.add(AuditLog(username=system.username, user_display=system.display_name, action='clock_case_expired_request',
                        target_table='clock_correction_cases', target_id=str(existing.id),
                        detail=_json({'status': existing.status, 'version': existing.version, 'correction': row.id})))
        db.flush()
        return existing, False
    proposal = {'start': row.clock_time[:5] if row.clock_type == 'in' else '', 'end': row.clock_time[:5] if row.clock_type == 'out' else '',
                'end_day_offset': offset, 'request': request}
    case = Case(employee_id=emp.id, work_date=row.work_date, warehouse_code=code, active_key=key,
                reason=(row.reason or '')[:500], evidence='', proposal=_json(proposal),
                original_snapshot=_json(_snapshot(db, emp.id, row.work_date, code, offset)),
                created_by=system.username, created_at=_utc(now), updated_at=_utc(now))
    db.add(case)
    db.flush()
    db.add(Event(case_id=case.id, action='create', actor=system.username, note=row.reason or '', created_at=_utc(now)))
    db.add(AuditLog(username=system.username, user_display=system.display_name, action='clock_case_create',
                    target_table='clock_correction_cases', target_id=str(case.id),
                    detail=_json({'status': case.status, 'version': case.version, 'correction': row.id})))
    db.flush()
    return case, True


@_atomic
def act(db, user, case_id, body, now):
    _role(user)
    row = db.get(Case, case_id)
    if row is None:
        raise HTTPException(404, '案件不存在')
    _scope(db, user, row.warehouse_code)
    emp = _lock(db, row.employee_id)
    db.refresh(row)
    if row.status not in ACTIVE or row.version != body.expected_version:
        raise HTTPException(409, '案件已更新或结束，请刷新')
    current = _view(db, row, detail=True, user=user)
    if current['fingerprint'] != body.expected_fingerprint:
        raise HTTPException(409, '原记录状态已变化，请刷新后重新核对')
    note = _reason(body.note)
    if emp.user_id == user.id:
        raise HTTPException(403, '不能处理本人的案件')
    if body.action == 'withdraw':
        if row.created_by != user.username:
            raise HTTPException(403, '只有建案人可以撤回案件')
        row.status, row.active_key = 'withdrawn', None
    elif body.action in ('reject', 'waiting_policy'):
        if row.created_by == user.username:
            raise HTTPException(403, '需另一位具现场权限的负责人复核')
        row.status = 'rejected' if body.action == 'reject' else 'waiting_policy'
        if body.action == 'reject':
            row.active_key = None
    row.version += 1
    row.updated_at = _utc(now)
    _record(db, row, user, body.action, note, now)
    return _view(db, row, detail=True, user=user)
