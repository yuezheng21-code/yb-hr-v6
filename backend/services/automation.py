"""Bounded, persistent follow-up automation using the current owner's business scope.

Only source references are persisted. Reads re-authorize against live sources;
scans never approve, alter payroll, infer absence, or send external messages.
"""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import time
from fastapi import HTTPException
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from backend.models.automation import AutomationSubscription as Subscription, AutomationFollowup as Followup, AutomationRun as Run
from backend.models.user import User
from backend.models.message import SystemMessage
from backend.models.audit_log import AuditLog
from backend.models.first_attendance_case import FirstAttendanceCase
from backend.models.clock_correction_case import ClockCorrectionCase
from backend.models.admin_workspace import AdminWorkflowRequest
from backend.models.onboarding_docs import OnboardingCase
from backend.services.access import require_employee_access, require_permission

PAGE_SIZE = 200
# One check reads up to MAX_BATCHES pages in a row (T-17: a backlog beyond one page waited a whole hour). The cursor and
# the next run time stay as before, so nothing tells an account how many records exist outside its scope.
MAX_BATCHES = 5
INTERVAL = timedelta(hours=1)
MODELS = {'first_attendance': FirstAttendanceCase, 'clock_cases': ClockCorrectionCase,
          'materials': AdminWorkflowRequest, 'onboarding_docs': OnboardingCase}
ROLES = {
    'first_attendance': {'admin', 'hr'},
    'clock_cases': {'admin', 'chair', 'ceo', 'operations_director', 'regional_manager', 'warehouse_manager', 'mgr', 'wh'},
    'materials': {'admin', 'hr', 'fin', 'mgr', 'wh', 'office_admin'},
    'onboarding_docs': {'admin', 'hr'},
}
logger = logging.getLogger('yb_hr.automation')
# T-20 workflow canvas: run history kept per subscription, the stages of each source process in order, and how many
# tracked follow-ups the stage counts read (each one is re-authorized against its live source).
RUN_RETENTION = timedelta(days=30)
RUNS_SHOWN = 20
STAGE_SAMPLE = 300
STAGE_ORDER = {
    'first_attendance': ['verifying', 'contacting', 'awaiting_evidence', 'hr_review', 'resolved'],
    'clock_cases': ['open', 'waiting_policy', 'rejected', 'withdrawn'],
    'materials': ['regional_review', 'operations_forward', 'admin_processing', 'completed', 'returned', 'rejected'],
    'onboarding_docs': ['collecting', 'checking', 'complete', 'cancelled'],
}


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def require_template(user, template):
    if template not in MODELS:
        raise HTTPException(404, 'Unknown workflow template')
    if not user.is_active or user.role not in ROLES[template]:
        raise HTTPException(403, 'Workflow unavailable for this account')
    if template in ('first_attendance', 'onboarding_docs'):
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
        elif template == 'onboarding_docs':
            # 入职材料 (F-47): only the stage and the version — never which items or what was handed in
            require_employee_access(db, row.employee_id, user)
            state, stage, revision = row.status, row.status, str(row.version)
            href, terminal = f'/onboarding-docs?open={row.id}', state in {'complete', 'cancelled'}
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
            # ?open=<id> opens this request on the page (AdminFlows.jsx); ref is the number people know it by
            href, terminal = f'/admin-flows?open={row.id}', state in {'completed', 'rejected', 'returned'}
        view = {'source_id': row.id, 'template': template, 'state': state, 'stage': stage,
                'revision': revision, 'terminal': terminal, 'href': href}
        if template == 'materials' and row.request_no:
            view['ref'] = row.request_no
        return view
    except HTTPException as exc:
        if exc.status_code in {403, 404}:
            return None
        raise


PRESENTATION_KEYS = ('href', 'ref')   # where the page links to and what it calls the record: not business state


def fingerprint(source):
    """Hash of the business state only, so a changed link or label never counts as a change of the record."""
    state = {key: value for key, value in source.items() if key not in PRESENTATION_KEYS}
    return hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()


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
    trigger, clock = ('scheduled' if scheduled else 'manual'), time.perf_counter()
    try:
        changed = db.execute(update(Subscription).where(Subscription.id == row.id,
            Subscription.version == version, Subscription.enabled.is_(True)).values(
                version=version + 1).execution_options(synchronize_session=False))
        if changed.rowcount != 1:
            raise HTTPException(409, 'Workflow changed; refresh first')
        model = MODELS[template]
        start, sources, more = row.cursor, [], False
        for _ in range(MAX_BATCHES):
            query = select(model).where(model.id > start).order_by(model.id).limit(PAGE_SIZE + 1)
            if template == 'materials':
                query = query.where(model.request_type == 'material_requisition')
            batch = list(db.scalars(query))
            more, batch = len(batch) > PAGE_SIZE, batch[:PAGE_SIZE]
            sources += batch
            if not more:
                break
            start = batch[-1].id
        changed_count = 0
        visible_count = 0
        new_count = updated_count = unchanged_count = closed_skipped = 0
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
                    closed_skipped += 1
                    continue
                item = Followup(subscription_id=row.id, source_id=source.id, fingerprint=digest,
                                first_seen_at=now, checked_at=now)
                db.add(item)
                changed_count += 1
                new_count += 1
            else:
                if item.fingerprint != digest:
                    changed_count += 1
                    updated_count += 1
                else:
                    unchanged_count += 1
                item.fingerprint, item.checked_at = digest, now
        db.execute(update(Subscription).where(Subscription.id == row.id).values(
            cursor=sources[-1].id if more else 0, last_run_at=now, next_run_at=now + INTERVAL,
            last_result='ok', last_scanned=visible_count, last_changed=changed_count)
            .execution_options(synchronize_session=False))
        if changed_count:
            # Generic notification: safe to retain after the recipient's source permissions change.
            db.add(SystemMessage(sender='automation', sender_display='自动化中心', recipient=user.username,
                subject='自动化中心有新的跟进', body='/automation', msg_type='task', is_broadcast=False))
        _record_run(db, subscription_id, trigger, now, clock, 'ok', visible=visible_count, new=new_count,
                    updated=updated_count, unchanged=unchanged_count, closed=closed_skipped, notified=bool(changed_count))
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
        _record_run(db, subscription_id, trigger, now, clock, 'failed')
        db.commit()
        logger.warning('scan_failed')
        raise HTTPException(503, 'Workflow check failed; no partial changes saved') from None


def _record_run(db, subscription_id, trigger, now, clock, result, *, visible=0, new=0, updated=0, unchanged=0,
                closed=0, notified=False):
    """One run row (counts only) in the caller's transaction; runs older than RUN_RETENTION go."""
    db.execute(delete(Run).where(Run.subscription_id == subscription_id, Run.started_at < now - RUN_RETENTION))
    elapsed = int((time.perf_counter() - clock) * 1000) if clock is not None else 0
    db.add(Run(subscription_id=subscription_id, trigger=trigger, started_at=now, duration_ms=max(elapsed, 0),
               result=result, visible_count=visible, new_count=new, updated_count=updated,
               unchanged_count=unchanged, closed_skipped=closed, notified=notified))


def _stage_key(template, view):
    """Materials move through stages while open; a finished request is counted by its final status."""
    if template == 'materials' and not view['terminal']:
        return view['stage']
    return view['state']


def flow(db, user, template):
    """The workflow canvas of one template for this account: its configuration, its last runs (counts only) and how its
    tracked follow-ups stand in the source process. Every follow-up is re-authorized against its live source; sources
    this account can no longer see are left out. Never returned (review of T-20): raw source counts and how many
    follow-ups were read before re-authorization (either would hint at records outside the account's scope), and the
    exact duration of a run — a check also reads records outside the scope, so its time follows the total volume; the
    page gets whole seconds only (the exact value stays in automation_runs for operations)."""
    require_template(user, template)
    row = db.scalar(select(Subscription).where(Subscription.user_id == user.id, Subscription.template == template))
    runs, stages, tracked, more = [], {}, 0, False
    if row is not None:
        for run in db.scalars(select(Run).where(Run.subscription_id == row.id)
                              .order_by(Run.started_at.desc(), Run.id.desc()).limit(RUNS_SHOWN)):
            runs.append({'id': run.id, 'trigger': run.trigger, 'started_at': run.started_at.isoformat() + 'Z',
                         'seconds': max(1, -(-run.duration_ms // 1000)), 'result': run.result,
                         'visible': run.visible_count,
                         'new': run.new_count, 'updated': run.updated_count, 'unchanged': run.unchanged_count,
                         'closed_skipped': run.closed_skipped, 'notified': run.notified})
        items = list(db.scalars(select(Followup).where(Followup.subscription_id == row.id)
                                .order_by(Followup.id.desc()).limit(STAGE_SAMPLE + 1)))
        more, items = len(items) > STAGE_SAMPLE, items[:STAGE_SAMPLE]
        model = MODELS[template]
        for item in items:
            view = source_view(db, user, template, db.get(model, item.source_id))
            if view is None:
                continue
            tracked += 1
            key = _stage_key(template, view)
            stages[key] = stages.get(key, 0) + 1
    order = STAGE_ORDER[template]
    ordered = [{'key': key, 'count': stages.get(key, 0)} for key in order]
    ordered += [{'key': key, 'count': n} for key, n in sorted(stages.items()) if key not in order]
    terminal = {'resolved', 'rejected', 'withdrawn', 'completed', 'returned', 'complete', 'cancelled'}
    return {'config': _config(row, template), 'runs': runs,
            'stages': [{**s, 'terminal': s['key'] in terminal} for s in ordered],
            'tracked': tracked, 'open': sum(s['count'] for s in ordered if s['key'] not in terminal),
            'more_tracked': more}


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
        # run history of every subscription leaves after RUN_RETENTION — also of paused or revoked ones, which write no
        # new run that would clear their old rows (_record_run)
        try:
            db.execute(delete(Run).where(Run.started_at < now - RUN_RETENTION))
            db.commit()
        except Exception:
            db.rollback()
            logger.warning('run_retention_failed')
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
                    _record_run(db, sid, 'scheduled', now, None, 'access_revoked')
                    db.add(AuditLog(username=user.username if user is not None else 'system',
                                    action='automation.access_revoked', target_table='automation', target_id=str(sid),
                                    detail=json.dumps({'template': row.template})))
                    db.commit()
            except Exception:
                db.rollback()
                logger.warning('scheduler_failed')


_AUTOMATION_LOCK_ID = 497782015


def start_scheduler(session_factory, stop_event=None):
    import threading
    from backend.services.pg_lock import try_advisory_lock
    stop = stop_event or threading.Event()
    def loop():
        while not stop.is_set():
            try:
                with try_advisory_lock(_AUTOMATION_LOCK_ID) as acquired:
                    if acquired:
                        run_due(session_factory)
            except Exception:
                logger.warning('scheduler_failed')
            stop.wait(60)
    thread = threading.Thread(target=loop, name='workflow-followups', daemon=True)
    thread.start()
    return stop
