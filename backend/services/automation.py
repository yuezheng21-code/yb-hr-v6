"""Bounded, persistent follow-up automation using the current owner's business scope.

Only source references are persisted. Reads re-authorize against live sources;
scans never approve, alter payroll, infer absence, or send external messages.
"""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from backend.models.automation import AutomationSubscription as Subscription, AutomationFollowup as Followup
from backend.models.user import User
from backend.models.message import SystemMessage
from backend.models.audit_log import AuditLog
from backend.models.first_attendance_case import FirstAttendanceCase
from backend.models.clock_correction_case import ClockCorrectionCase
from backend.models.admin_workspace import AdminWorkflowRequest
from backend.services.access import require_employee_access, require_permission

PAGE_SIZE = 200
INTERVAL = timedelta(hours=1)
MODELS = {'first_attendance': FirstAttendanceCase, 'clock_cases': ClockCorrectionCase,
          'materials': AdminWorkflowRequest}
ROLES = {
    'first_attendance': {'admin', 'hr'},
    'clock_cases': {'admin', 'chair', 'ceo', 'operations_director', 'regional_manager', 'warehouse_manager', 'mgr', 'wh'},
    'materials': {'admin', 'hr', 'fin', 'mgr', 'wh', 'office_admin'},
}
logger = logging.getLogger('yb_hr.automation')


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def require_template(user, template):
    if template not in MODELS:
        raise HTTPException(404, 'Unknown workflow template')
    if not user.is_active or user.role not in ROLES[template]:
        raise HTTPException(403, 'Workflow unavailable for this account')
    if template == 'first_attendance':
        require_permission(user, 'personnel.read')
        require_permission(user, 'employees.read')


def available(user):
    result = []
    for key in MODELS:
        try:
            require_template(user, key)
            result.append(key)
        except HTTPException as exc:
            if exc.status_code != 403:
                raise
    return result


def source_view(db, user, template, row):
    """Return minimal workflow metadata; never return evidence, names, pay or documents."""
    require_template(user, template)
    if row is None:
        return None
    try:
        if template == 'first_attendance':
            from backend.services.first_attendance_store import load_case
            require_employee_access(db, row.employee_id, user)
            case = load_case(db, row.id)
            state, stage = case.state, case.state
            revision = str(case.version)
            href = f'/employees/{row.employee_id}'
            terminal = state == 'resolved'
        elif template == 'clock_cases':
            from backend.services.clock_correction_cases import _scope
            _scope(db, user, row.warehouse_code)
            state, stage, revision = row.status, row.status, str(row.version)
            href, terminal = '/clock-cases', state in {'withdrawn', 'rejected'}
        else:
            from backend.routers.admin_flows import _flow_can_view
            if row.request_type != 'material_requisition' or not _flow_can_view(row, user, db):
                return None
            state, stage = row.status, row.current_stage
            revision = row.updated_at.isoformat()
            href, terminal = '/admin-flows', state in {'completed', 'rejected', 'returned'}
        return {'source_id': row.id, 'template': template, 'state': state, 'stage': stage,
                'revision': revision, 'terminal': terminal, 'href': href}
    except HTTPException as exc:
        if exc.status_code in {403, 404}:
            return None
        raise


def fingerprint(source):
    return hashlib.sha256(json.dumps(source, sort_keys=True).encode()).hexdigest()


def _config(row, template):
    def iso(value):
        return value.isoformat() + 'Z' if value else None
    return {'template': template, 'enabled': bool(row and row.enabled), 'version': row.version if row else 0,
            'last_run_at': iso(row.last_run_at) if row else None,
            'next_run_at': iso(row.next_run_at) if row and row.enabled else None,
            'last_result': row.last_result if row else 'never',
            'last_scanned': row.last_scanned if row else 0,
            'last_changed': row.last_changed if row else 0,
            'interval_minutes': 60}


def configuration(db, user):
    rows = {r.template: r for r in db.scalars(select(Subscription).where(Subscription.user_id == user.id))}
    return [_config(rows.get(key), key) for key in available(user)]


def configure(db, user, template, enabled, expected_version):
    require_template(user, template)
    now = utcnow()
    row = db.scalar(select(Subscription).where(Subscription.user_id == user.id, Subscription.template == template))
    try:
        if row is None:
            if expected_version != 0:
                raise HTTPException(409, 'Workflow changed; refresh first')
            row = Subscription(user_id=user.id, template=template, enabled=enabled, version=1,
                               next_run_at=now, cursor=0, last_result='never')
            db.add(row)
            db.flush()
        else:
            changed = db.execute(update(Subscription).where(Subscription.id == row.id,
                Subscription.version == expected_version).values(enabled=enabled,
                version=expected_version + 1, next_run_at=now).execution_options(synchronize_session=False))
            if changed.rowcount != 1:
                raise HTTPException(409, 'Workflow changed; refresh first')
        db.add(AuditLog(username=user.username, action='automation.configure', target_table='automation',
                        target_id=str(row.id), detail=json.dumps({'template': template, 'enabled': enabled})))
        db.commit()
        db.refresh(row)
        return _config(row, template)
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, 'Workflow changed; refresh first') from None
    except Exception:
        db.rollback()
        raise


def scan(db, user, template, *, expected_version=None, scheduled=False, now=None):
    """Atomic CAS claim, source scan, dedup and notification; caller supplies a fresh DB session."""
    require_template(user, template)
    now = now or utcnow()
    row = db.scalar(select(Subscription).where(Subscription.user_id == user.id, Subscription.template == template))
    if row is None or not row.enabled:
        raise HTTPException(409, 'Enable this workflow before running it')
    version, subscription_id = row.version, row.id
    if expected_version is not None and version != expected_version:
        raise HTTPException(409, 'Workflow changed; refresh first')
    if scheduled and row.next_run_at > now:
        return None
    if row.last_run_at and row.last_run_at > now - timedelta(minutes=1):
        raise HTTPException(409, 'Workflow was just checked; refresh first')
    try:
        changed = db.execute(update(Subscription).where(Subscription.id == row.id,
            Subscription.version == version, Subscription.enabled.is_(True)).values(
                version=version + 1).execution_options(synchronize_session=False))
        if changed.rowcount != 1:
            raise HTTPException(409, 'Workflow changed; refresh first')
        model = MODELS[template]
        query = select(model).where(model.id > row.cursor).order_by(model.id).limit(PAGE_SIZE + 1)
        if template == 'materials':
            query = query.where(model.request_type == 'material_requisition')
        sources = list(db.scalars(query))
        more, sources = len(sources) > PAGE_SIZE, sources[:PAGE_SIZE]
        changed_count = 0
        visible_count = 0
        for source in sources:
            view = source_view(db, user, template, source)
            if view is None:
                continue
            visible_count += 1
            item = db.scalar(select(Followup).where(Followup.subscription_id == row.id,
                                                   Followup.source_id == source.id))
            digest = fingerprint(view)
            if item is None:
                # Old closed cases aren't new work. Previously tracked cases retain their final state.
                if view['terminal']:
                    continue
                item = Followup(subscription_id=row.id, source_id=source.id, fingerprint=digest,
                                first_seen_at=now, checked_at=now)
                db.add(item)
                changed_count += 1
            else:
                if item.fingerprint != digest:
                    changed_count += 1
                item.fingerprint, item.checked_at = digest, now
        db.execute(update(Subscription).where(Subscription.id == row.id).values(
            cursor=sources[-1].id if more else 0, last_run_at=now, next_run_at=now + INTERVAL,
            last_result='ok', last_scanned=visible_count, last_changed=changed_count)
            .execution_options(synchronize_session=False))
        if changed_count:
            # Generic notification: safe to retain after the recipient's source permissions change.
            db.add(SystemMessage(sender='automation', sender_display='Workflow', recipient=user.username,
                subject='Workflow update', body='/automation', msg_type='task', is_broadcast=False))
        db.commit()
        db.refresh(row)
        return _config(row, template)
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        # Failure has no partial tasks/messages. Avoid exposing raw provider/database errors.
        db.execute(update(Subscription).where(Subscription.id == subscription_id,
            Subscription.version == version).values(version=version + 1, last_result='failed',
            next_run_at=now + INTERVAL).execution_options(synchronize_session=False))
        db.commit()
        logger.warning('scan_failed')
        raise HTTPException(503, 'Workflow check failed; no partial changes saved') from None


def followups(db, user, *, after=0, limit=50):
    keys = available(user)
    if not keys:
        raise HTTPException(403, 'Workflow unavailable for this account')
    rows = list(db.execute(select(Followup, Subscription).join(Subscription,
        Followup.subscription_id == Subscription.id).where(Subscription.user_id == user.id,
        Subscription.template.in_(keys), Followup.id > after).order_by(Followup.id).limit(limit + 1)))
    more, rows = len(rows) > limit, rows[:limit]
    items = []
    for item, sub in rows:
        view = source_view(db, user, sub.template, db.get(MODELS[sub.template], item.source_id))
        if view is not None:
            items.append({**view, 'id': item.id, 'checked_at': item.checked_at.isoformat() + 'Z',
                          'changed_since_check': fingerprint(view) != item.fingerprint})
    return {'items': items, 'next_cursor': rows[-1][0].id if more else None}


def run_due(session_factory, *, now=None):
    """One bounded scheduler tick; each subscription commits independently."""
    now = now or utcnow()
    with session_factory() as db:
        ids = list(db.scalars(select(Subscription.id).where(Subscription.enabled.is_(True),
            Subscription.next_run_at <= now).order_by(Subscription.next_run_at, Subscription.id).limit(100)))
    for sid in ids:
        with session_factory() as db:
            row = db.get(Subscription, sid)
            if row is None or not row.enabled:
                continue
            user = db.get(User, row.user_id)
            try:
                if user is None:
                    raise HTTPException(403)
                scan(db, user, row.template, scheduled=True, now=now)
            except HTTPException as exc:
                db.rollback()
                if exc.status_code == 403:
                    db.execute(update(Subscription).where(Subscription.id == sid).values(
                        enabled=False, version=Subscription.version + 1, last_result='access_revoked'))
                    db.commit()
            except Exception:
                db.rollback()
                logger.warning('scheduler_failed')


def start_scheduler(session_factory):
    import threading
    stop = threading.Event()
    def loop():
        while not stop.is_set():
            try:
                run_due(session_factory)
            except Exception:
                logger.warning('scheduler_failed')
            stop.wait(60)
    thread = threading.Thread(target=loop, name='workflow-followups', daemon=True)
    thread.start()
    return stop
