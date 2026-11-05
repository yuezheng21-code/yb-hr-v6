"""T-12: evidence-only operations cases and integration with ordinary corrections."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time, timedelta
import json
import sqlite3
import tempfile
from threading import Barrier
from unittest.mock import patch
import httpx
from fastapi import FastAPI, HTTPException
from sqlalchemy import create_engine, select, func
from sqlalchemy.orm import Session
from backend.database import Base
from backend.models.clock import ClockEvent, ClockCorrection
from backend.models.clock_correction_case import ClockCorrectionCase as Case, ClockCorrectionCaseEvent as Event
from backend.models.finance import PayrollPeriod
from backend.models.message import SystemMessage
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.schemas.clock import ClockPunchIn
from backend.schemas.clock_correction_case import CaseIn, CaseActionIn
from backend.services import clock_correction_cases as S, clock_drafts
from backend.routers import clock as C
from backend.tests.test_p0_site_access import SiteBase, TZ


class CaseTests(SiteBase):
    def setUp(self):
        super().setUp()
        self.day = self.today - timedelta(days=1)
        self.now = datetime.combine(self.today, time(16), tzinfo=TZ)
        for kind, hour in [('in', 6), ('out', 14)]:
            C.gps_punch(self.db, self.wk_y, ClockPunchIn(clock_type=kind, latitude=50, longitude=8, accuracy_m=10),
                        datetime.combine(self.day, time(hour), tzinfo=TZ))
        clock_drafts.draft_from_clock(self.db, self.day, self.day)
        self.ts = self.db.scalar(select(Timesheet))
        self.ts.approval_status = 'booked'
        self.db.commit()

    def body(self, **overrides):
        values = dict(employee_id=self.y.id, work_date=self.day, warehouse_code='W1', proposed_start='06:00',
                      proposed_end='15:00', end_day_offset=0, reason='核实实际下班时间', evidence='主管与签到表已经核对')
        values.update(overrides)
        return CaseIn(**values)

    def create(self, user=None, **kw):
        return S.create_case(self.db, user or self.wm1, self.body(**kw), self.now)

    def action(self, row, action='note', user=None, **kw):
        data = dict(action=action, note='已经核对需要进一步处理', expected_version=row['version'],
                    expected_fingerprint=row['fingerprint'])
        data.update(kw)
        return S.act(self.db, user or self.admin, row['id'], CaseActionIn(**data), self.now)

    def expect(self, code, fn):
        with self.assertRaises(HTTPException) as cm:
            fn()
        self.assertEqual(cm.exception.status_code, code)

    def count(self, model):
        return self.db.scalar(select(func.count()).select_from(model))

    def test_creation_preserves_booked_rows_and_original_punches(self):
        before = S._snapshot(self.db, self.y.id, self.day, 'W1')
        row = self.create()
        self.assertEqual(row['original'], before)
        self.assertTrue(row['current']['accounting_restricted'])
        self.assertEqual(S._snapshot(self.db, self.y.id, self.day, 'W1'), before)
        self.assertEqual(self.count(ClockCorrection), 0)
        self.assertEqual(self.count(Event), 1)
        self.assertEqual(self.db.get(Timesheet, self.ts.id).approval_status, 'booked')

    def test_role_site_and_employee_boundaries(self):
        for role in ('worker', 'team_leader', 'hr', 'fin', 'sup', 'client'):
            with self.subTest(role=role):
                user = User(username='denied', role=role, display_name='Denied')
                self.expect(403, lambda: self.create(user=user))
        self.expect(403, lambda: self.create(user=self.wm2))
        self.expect(403, lambda: self.create(employee_id=self.v.id))
        row = self.create()
        self.expect(403, lambda: S.get_case(self.db, self.wm2, row['id']))
        self.assertEqual(S.list_cases(self.db, self.wm2), [])
        self.expect(403, lambda: S.context(self.db, self.wm2, self.y.id, self.day, 'W1'))

    def test_creator_cannot_self_review_and_employee_cannot_handle_own_case(self):
        row = self.create()
        self.expect(403, lambda: self.action(row, 'reject', self.wm1))
        self.expect(403, lambda: self.action(row, 'waiting_policy', self.wm1))
        self.assertEqual(self.action(row, 'note', self.wm1)['status'], 'open')
        self.y.user_id = self.wm1.id
        self.db.commit()
        self.expect(403, lambda: self.create())
        fresh = S.get_case(self.db, self.wm1, row['id'])
        self.expect(403, lambda: self.action(fresh, 'withdraw', self.wm1))

    def test_exact_retry_does_not_duplicate_case_messages_or_events(self):
        row = self.create()
        before = [self.count(m) for m in (Case, Event, SystemMessage)]
        self.assertEqual(self.create()['id'], row['id'])
        self.assertEqual([self.count(m) for m in (Case, Event, SystemMessage)], before)
        self.expect(409, lambda: self.create(reason='改成不同申请内容'))

    def test_ordinary_correction_is_blocked_until_case_withdrawn(self):
        self.ts.approval_status = 'draft'
        self.db.commit()
        row = self.create()
        punch = self.db.scalar(select(ClockEvent).where(ClockEvent.clock_type == 'out'))
        body = C.CorrectionIn(employee_id=self.y.id, work_date=self.day, warehouse_code='W1', kind='void',
                              clock_type='out', clock_time='14:00', event_id=punch.id, reason='需要重新核对时间')
        self.expect(409, lambda: C.create_correction(self.db, self.wm1, body, self.now))
        self.assertEqual(self.count(ClockCorrection), 0)
        self.action(row, 'withdraw', self.wm1)
        self.assertEqual(C.create_correction(self.db, self.wm1, body, self.now)['status'], 'applied')

    def test_pending_ordinary_approval_and_new_request_blocked_by_case(self):
        self.ts.approval_status = 'draft'
        self.db.commit()
        punch = self.db.scalar(select(ClockEvent).where(ClockEvent.clock_type == 'out'))
        body = C.CorrectionRequestIn(work_date=self.day, warehouse_code='W1', kind='void',
                                     clock_type='out', clock_time='14:00', event_id=punch.id, reason='需要重新核对时间')
        request = C.request_correction(self.db, self.wk_y, body, self.now)
        self.create()
        self.expect(409, lambda: C.approve_correction(self.db, self.wm1, request['id'], self.now))
        self.expect(409, lambda: C.request_correction(self.db, self.wk_y, body, self.now))
        self.assertEqual(self.db.get(ClockCorrection, request['id']).status, 'pending_approval')
        self.assertIsNone(self.db.get(ClockEvent, punch.id).voided_at)

    def test_waiting_policy_rejection_and_stale_updates(self):
        row = self.create()
        waiting = self.action(row, 'waiting_policy')
        self.assertEqual(waiting['status'], 'waiting_policy')
        self.expect(409, lambda: self.action(row, 'reject'))
        rejected = self.action(waiting, 'reject')
        self.assertEqual(rejected['status'], 'rejected')
        self.assertIsNone(self.db.get(Case, row['id']).active_key)
        self.expect(409, lambda: self.action(rejected))
        self.assertNotEqual(self.create()['id'], row['id'])

    def test_source_change_rejects_stale_action_and_preserves_snapshot(self):
        row = self.create()
        self.ts.hours = 9
        self.db.commit()
        self.expect(409, lambda: self.action(row))
        fresh = S.get_case(self.db, self.admin, row['id'])
        self.assertTrue(fresh['source_changed'])
        self.assertEqual(fresh['original']['timesheets'][0]['hours'], 8)
        self.assertEqual(fresh['current']['timesheets'][0]['hours'], 9)
        self.assertEqual(self.action(fresh)['version'], 2)

    def test_break_declaration_change_invalidates_review_context(self):
        row = self.create()
        end = self.db.scalar(select(ClockEvent).where(ClockEvent.clock_type == 'out'))
        end.break_declaration, end.declared_break_minutes = 'other', 45
        self.db.commit()
        self.expect(409, lambda: self.action(row))
        fresh = S.get_case(self.db, self.wm1, row['id'])
        self.assertTrue(fresh['source_changed'])
        self.assertEqual(fresh['current']['punches'][-1]['declared_break_minutes'], 45)

    def test_cross_site_active_case_does_not_disclose_case_id(self):
        row = self.create()
        self.db.add(ClockEvent(employee_id=self.y.id, emp_name=self.y.name, work_date=self.day,
                               warehouse_code='W2', clock_type='in', clock_time='16:00'))
        self.db.commit()
        with self.assertRaises(HTTPException) as cm:
            self.create(user=self.wm2, warehouse_code='W2')
        self.assertEqual(cm.exception.status_code, 409)
        self.assertNotIn('case_id', str(cm.exception.detail))
        self.assertEqual(S.list_cases(self.db, self.wm2), [])
        self.assertEqual(self.db.get(Case, row['id']).version, 1)

    def test_action_notification_failure_rolls_back_status_and_events(self):
        from backend.models.audit_log import AuditLog
        row = self.create()
        before = [self.count(m) for m in (Event, SystemMessage, AuditLog)]
        original = S._record
        def fail(*args):
            original(*args)
            raise RuntimeError('forced notification failure')
        with patch.object(S, '_record', side_effect=fail), self.assertRaises(RuntimeError):
            self.action(row, 'reject')
        fresh = S.get_case(self.db, self.admin, row['id'])
        self.assertEqual((fresh['status'], fresh['version']), ('open', 1))
        self.assertEqual([self.count(m) for m in (Event, SystemMessage, AuditLog)], before)

    def test_closed_and_paid_periods_are_visible_before_create(self):
        period = self.day.strftime('%Y-%m')
        self.db.add(PayrollPeriod(period=period, status='closed'))
        self.ts.paid_period = period
        self.db.commit()
        context = S.context(self.db, self.wm1, self.y.id, self.day, 'W1')
        self.assertEqual(context['closed_periods'], [period])
        row = self.create()
        self.action(row, 'waiting_policy')
        self.assertEqual(self.db.get(PayrollPeriod, period).status, 'closed')
        self.assertEqual(self.db.get(Timesheet, self.ts.id).paid_period, period)

    def test_open_case_does_not_suppress_existing_missing_clock_reminder(self):
        end = self.db.scalar(select(ClockEvent).where(ClockEvent.clock_type == 'out'))
        end.voided_at = self.now.replace(tzinfo=None)
        self.db.commit()
        self.create()
        now = self.now + timedelta(days=1)
        self.assertEqual(C.escalate_open_days(self.db, now), {'to_site': 1, 'to_hr': 0})
        self.assertEqual(C.escalate_open_days(self.db, now), {'to_site': 0, 'to_hr': 0})

    def test_message_failure_rolls_back_case_and_audit(self):
        before = [self.count(m) for m in (Case, Event, SystemMessage)]
        original = S._record
        def fail(*args):
            original(*args)
            raise RuntimeError('forced notification failure')
        with patch.object(S, '_record', side_effect=fail), self.assertRaises(RuntimeError):
            self.create()
        self.assertEqual([self.count(m) for m in (Case, Event, SystemMessage)], before)

    def test_concurrent_create_reuses_one_case(self):
        body = self.body()
        with tempfile.TemporaryDirectory() as tmp:
            path = tmp + '/cases.db'
            raw = self.engine.raw_connection()
            with sqlite3.connect(path) as dest:
                raw.driver_connection.backup(dest)
            raw.close()
            engine = create_engine('sqlite:///' + path, connect_args={'check_same_thread': False, 'timeout': 10})
            barrier = Barrier(2)
            def create():
                with Session(engine) as db:
                    user = db.scalar(select(User).where(User.username == self.wm1.username))
                    barrier.wait(timeout=5)
                    return S.create_case(db, user, body, self.now)['id']
            with ThreadPoolExecutor(max_workers=2) as pool:
                ids = list(pool.map(lambda _: create(), range(2)))
            self.assertEqual(ids[0], ids[1])
            with Session(engine) as db:
                self.assertEqual(db.scalar(select(func.count()).select_from(Case)), 1)
                self.assertEqual(db.scalar(select(func.count()).select_from(Event)), 1)
            engine.dispose()

    def test_http_flow_and_no_complete_or_reopen_action(self):
        app = FastAPI()
        app.include_router(C.router)
        app.dependency_overrides[C.get_db] = lambda: self.db
        app.dependency_overrides[C.get_current_user] = lambda: self.wm1
        async def exercise():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='http://test') as client:
                response = await client.post('/api/v1/clock/cases', json=self.body().model_dump(mode='json'))
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.headers['cache-control'], 'no-store')
                row = response.json()
                data = dict(action='complete', note='不能直接完成案件', expected_version=1, expected_fingerprint=row['fingerprint'])
                self.assertEqual((await client.post(f'/api/v1/clock/cases/{row["id"]}/actions', json=data)).status_code, 422)
                app.dependency_overrides[C.get_current_user] = lambda: self.wk_y
                self.assertEqual((await client.get('/api/v1/clock/cases')).status_code, 403)
        asyncio.run(exercise())

    def test_http_context_review_conflict_and_withdrawal_preserve_records(self):
        app = FastAPI()
        app.include_router(C.router)
        app.dependency_overrides[C.get_db] = lambda: self.db
        app.dependency_overrides[C.get_current_user] = lambda: self.wm1
        async def exercise():
            root = '/api/v1/clock/cases'
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='http://test') as client:
                sites = await client.get(root + '/sites')
                self.assertEqual(sites.status_code, 200)
                self.assertEqual([s['code'] for s in sites.json()], ['W1'])
                params = dict(work_date=str(self.day), warehouse_code='W1')
                people = await client.get(root + '/people', params=params)
                self.assertEqual(people.status_code, 200)
                self.assertEqual([p['id'] for p in people.json()], [self.y.id])
                before = await client.get(root + '/context', params={**params, 'employee_id': self.y.id})
                self.assertEqual(before.status_code, 200)
                row = (await client.post(root, json=self.body().model_dump(mode='json'))).json()
                path = root + f'/{row["id"]}'
                action = dict(action='waiting_policy', note='复核后等待执行规则确认',
                              expected_version=row['version'], expected_fingerprint=row['fingerprint'])
                self.assertEqual((await client.post(path + '/actions', json=action)).status_code, 403)
                app.dependency_overrides[C.get_current_user] = lambda: self.admin
                response = await client.post(path + '/actions', json=action)
                self.assertEqual(response.status_code, 200, response.text)
                waiting = response.json()
                self.assertEqual(waiting['status'], 'waiting_policy')
                self.assertEqual((await client.post(path + '/actions', json=action)).status_code, 409)
                app.dependency_overrides[C.get_current_user] = lambda: self.wm2
                self.assertEqual((await client.get(path)).status_code, 403)
                self.assertEqual((await client.get(root)).json(), [])
                app.dependency_overrides[C.get_current_user] = lambda: self.wm1
                action.update(action='withdraw', expected_version=waiting['version'])
                response = await client.post(path + '/actions', json=action)
                self.assertEqual(response.status_code, 200, response.text)
                final = response.json()
                self.assertEqual(final['status'], 'withdrawn')
                self.assertEqual(final['current'], before.json())
                self.assertEqual([e['action'] for e in final['events']], ['create', 'waiting_policy', 'withdraw'])
                self.assertEqual(final['version'], 3)
        asyncio.run(exercise())

    def test_schema_create_twice_keeps_case_and_unique_active_key(self):
        row = self.create()
        Base.metadata.create_all(self.engine)
        Base.metadata.create_all(self.engine)
        self.assertEqual(self.db.get(Case, row['id']).version, 1)
