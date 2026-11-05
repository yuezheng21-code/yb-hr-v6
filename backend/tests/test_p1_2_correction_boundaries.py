"""T-11: real write paths, transaction rollback, scope, ordering and concurrent approval."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta
import json
import sqlite3
import tempfile
from threading import Barrier
from unittest.mock import patch

from fastapi import FastAPI, HTTPException
import asyncio
import httpx
from sqlalchemy import create_engine, select, func
from sqlalchemy.orm import Session

from backend.models.clock import ClockCorrection, ClockEvent
from backend.models.personnel import FileBlob
from backend.models.time_audit import TimeRecordAudit
from backend.models.message import SystemMessage
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.routers import clock as C
from backend.schemas.clock import ClockPunchIn
from backend.services import shifts, clock_drafts, time_audit, clock_corrections as S
from backend.services.open_shifts import open_clock_ins_missing_out
from backend.services.live_issues import findings
from backend.tests.test_p0_site_access import SiteBase, TZ


class CorrectionBoundaryTests(SiteBase):
    def when(self, day, h, m=0):
        return datetime.combine(day, time(h, m), tzinfo=TZ)

    def body(self, **kw):
        values = dict(employee_id=self.y.id, kind='add', clock_type='out', work_date=self.today - timedelta(days=1),
            clock_time='14:00', warehouse_code='W1', reason='漏打下班卡需要补录')
        values.update(kw)
        return C.CorrectionIn(**values)

    def punch(self, kind, h, m=0, day=None):
        return C.gps_punch(self.db, self.wk_y, ClockPunchIn(clock_type=kind, latitude=50, longitude=8, accuracy_m=10),
            self.when(day or self.today - timedelta(days=1), h, m))

    def correct(self, **kw):
        return C.create_correction(self.db, self.wm1, self.body(**kw), self.when(self.today, 16))

    def void(self, event, **kw):
        return self.correct(kind='void', event_id=event['id'], clock_type=event['clock_type'],
            work_date=date.fromisoformat(event['work_date']), clock_time=event['clock_time'][:5], **kw)

    def count(self, model):
        return self.db.scalar(select(func.count()).select_from(model))

    def expect(self, status, fn):
        with self.assertRaises(HTTPException) as cm:
            fn()
        self.assertEqual(cm.exception.status_code, status)

    def test_foreign_employee_and_foreign_site_are_denied(self):
        self.expect(403, lambda: self.correct(employee_id=self.v.id))
        self.expect(403, lambda: self.correct(warehouse_code='W2'))
        self.assertEqual(self.count(ClockCorrection), 0)

    def test_void_payload_must_match_original_and_owner(self):
        event = self.punch('in', 6)
        self.expect(409, lambda: self.correct(kind='void', event_id=event['id'], clock_type='out'))
        self.expect(403, lambda: self.correct(kind='void', event_id=event['id'], employee_id=self.p.id,
            clock_type='in', clock_time='06:00'))
        self.assertIsNone(self.db.get(ClockEvent, event['id']).voided_at)

    def test_double_void_and_duplicate_add_do_not_double_write(self):
        self.punch('in', 6)
        end = self.punch('out', 14, 30)
        self.void(end)
        self.expect(409, lambda: self.void(end))
        self.correct()
        self.expect(409, lambda: self.correct())
        self.assertEqual(self.count(ClockCorrection), 2)
        self.assertEqual(self.count(ClockEvent), 3)
        self.assertEqual(self.db.scalar(select(Timesheet.hours)), 8.0)

    def test_void_real_path_keeps_missing_punch_and_removes_draft(self):
        start = self.punch('in', 6)
        end = self.punch('out', 14, 30)
        clock_drafts.draft_from_clock(self.db, self.today-timedelta(days=1), self.today-timedelta(days=1))
        self.void(end)
        self.assertEqual(self.count(Timesheet), 0)
        now = self.when(self.today, 16)
        self.assertEqual(shifts.state(self.db, self.y.id, now)['state'], 'missing_clock_out')
        missing = open_clock_ins_missing_out(self.db, start['work_date'][:7], now)
        self.assertIn(start['id'], [x['clock_event_id'] for x in missing])
        self.assertTrue(C.missing_clock_out_still_open(self.db, self.db.get(ClockEvent, start['id'])))
        self.assertEqual(shifts.shift_events(self.db, self.db.get(ClockEvent, end['id'])), [])

    def test_all_void_real_path_has_no_state_or_missing_alert(self):
        start = self.punch('in', 6)
        self.void(start)
        self.assertEqual(shifts.state(self.db, self.y.id, self.when(self.today, 16))['state'], 'off')
        self.assertEqual(open_clock_ins_missing_out(self.db, start['work_date'][:7], self.when(self.today, 16)), [])
        self.assertFalse(C.missing_clock_out_still_open(self.db, self.db.get(ClockEvent, start['id'])))
        self.assertEqual(self.count(ClockEvent), 1)

    def test_latest_void_real_path_does_not_override_closed_state(self):
        self.punch('in', 6)
        end = self.punch('out', 14)
        later = self.punch('in', 15)
        self.void(later)
        state = shifts.state(self.db, self.y.id, self.when(self.today, 16))
        self.assertEqual((state['state'], state['event'].id), ('off', end['id']))

    def test_submitted_or_manual_timesheets_block_apply_without_mutation(self):
        self.punch('in', 6)
        end = self.punch('out', 14, 30)
        d = self.today-timedelta(days=1)
        clock_drafts.draft_from_clock(self.db, d, d)
        row = self.db.scalar(select(Timesheet))
        for status, origin in [('submitted','clock'), ('approved','clock'), ('wh_pending','clock'),
                               ('fin_pending','clock'), ('booked','clock'), ('draft','manual')]:
            row.approval_status, row.origin = status, origin
            self.db.commit()
            self.expect(409, lambda: self.void(end))
            self.db.refresh(row)
            self.assertEqual((row.hours, row.approval_status, row.origin), (8.5, status, origin))
            self.assertIsNone(self.db.get(ClockEvent, end['id']).voided_at)
            self.assertEqual(self.count(ClockCorrection), 0)

    def test_failed_redraft_rolls_back_punch_journal_and_messages(self):
        self.punch('in', 6)
        before = [self.count(m) for m in (ClockEvent, ClockCorrection, SystemMessage, Timesheet)]
        with patch.object(clock_drafts, 'draft_from_clock', side_effect=RuntimeError('forced failure')):
            with self.assertRaises(RuntimeError):
                self.correct()
        self.assertEqual([self.count(m) for m in (ClockEvent, ClockCorrection, SystemMessage, Timesheet)], before)

    def test_failed_void_restores_original_and_draft(self):
        self.punch('in', 6)
        end = self.punch('out', 14, 30)
        d = self.today-timedelta(days=1)
        clock_drafts.draft_from_clock(self.db, d, d)
        old_id = self.db.scalar(select(Timesheet.id))
        with patch.object(clock_drafts, 'draft_from_clock', side_effect=RuntimeError('forced failure')):
            with self.assertRaises(RuntimeError):
                self.void(end)
        self.assertEqual(self.db.get(Timesheet, old_id).hours, 8.5)
        self.assertIsNone(self.db.get(ClockEvent, end['id']).voided_at)
        self.assertEqual(self.count(ClockCorrection), 0)

    def test_old_day_backfill_does_not_replace_today_latest_punch(self):
        self.punch('in', 6)
        today_in = self.punch('in', 7, day=self.today)
        self.correct()
        self.assertEqual(C._latest_event(self.db, self.y.id).id, today_in['id'])
        self.assertEqual(shifts.state(self.db, self.y.id, self.when(self.today, 8))['event'].id, today_in['id'])
        self.assertEqual(C._next_type(self.db, self.y, self.when(self.today, 8)), 'out')

    def test_middle_backfill_orders_before_later_break_bookings(self):
        self.punch('in', 6)
        old = self.punch('out', 10)
        self.punch('in', 11)
        self.punch('out', 14)
        self.void(old)
        self.correct(clock_time='10:30')
        rows = S._day(self.db, self.y.id, self.today-timedelta(days=1))
        self.assertEqual([r.clock_time[:5] for r in rows], ['06:00','10:30','11:00','14:00'])
        ts = self.db.scalar(select(Timesheet))
        self.assertEqual((ts.hours, ts.break_minutes), (7.5, 30))

    def test_night_shift_real_void_and_replacement_preserve_dst(self):
        d = date(2026, 10, 24)
        self.punch('in', 22, day=d)
        end = self.punch('out', 7, day=d+timedelta(days=1))
        now = self.when(d+timedelta(days=1), 12)
        C.create_correction(self.db, self.wm1, self.body(kind='void', work_date=d,
            clock_time='07:00', event_id=end['id']), now)
        C.create_correction(self.db, self.wm1, self.body(work_date=d, clock_time='06:00', day_offset=1), now)
        self.assertEqual(self.db.scalar(select(Timesheet.hours)), 9.0)
        self.assertEqual(shifts.dst_minutes(S._day(self.db, self.y.id, d)), 60)

    def test_dst_gap_and_ambiguous_hour_require_valid_evidence(self):
        self.expect(409, lambda: S._moment(self.body(work_date=date(2026,3,29), clock_time='02:30')))
        self.expect(409, lambda: S._moment(self.body(work_date=date(2026,10,25), clock_time='02:30')))
        first = S._moment(self.body(work_date=date(2026,10,25), clock_time='02:30', time_fold=0))
        second = S._moment(self.body(work_date=date(2026,10,25), clock_time='02:30', time_fold=1))
        self.assertEqual(second-first, timedelta(hours=1))

    def test_future_wall_clock_is_refused(self):
        self.expect(409, lambda: C.create_correction(self.db, self.wm1,
            self.body(work_date=self.today, clock_time='23:50'), self.when(self.today, 16)))
        self.assertEqual(self.count(ClockEvent), 0)

    def test_worker_cannot_read_or_confirm_another_person(self):
        self.punch('in',6)
        result = self.correct()
        self.expect(403, lambda: C.confirm_correction(self.db, self.wk_p, result['id'], self.when(self.today,17)))
        rows = C.correction_list(skip=0, limit=100, user=self.wk_p, db=self.db)
        self.assertEqual(rows, [])

    def test_exact_48_hours_objection_wins_and_not_deemed(self):
        self.punch('in',6)
        result = self.correct()
        now = self.when(self.today,16)+timedelta(hours=48)
        self.assertEqual(C.deem_corrections(self.db, now)['deemed'], 0)
        C.object_correction(self.db,self.wk_y,result['id'],C.CorrectionObjectionIn(reason='我对此记录有异议'),now)
        self.assertEqual(C.deem_corrections(self.db,now+timedelta(seconds=1))['deemed'],0)
        self.assertEqual(self.db.get(ClockCorrection,result['id']).worker_status,'objected')

    def test_real_void_is_absent_from_live_monitor(self):
        start = self.punch('in',6, day=self.today)
        self.void(start)
        now = self.when(self.today,22).astimezone(__import__('datetime').timezone.utc).replace(tzinfo=None)
        self.assertFalse(any(x.get('employee_id') == self.y.id for x in findings(self.db, now)))

    def test_void_keeps_escalating_until_replacement_completes_day(self):
        self.punch('in', 6)
        end = self.punch('out', 14)
        self.void(end)
        now = self.when(self.today + timedelta(days=1), 16)
        self.assertEqual(C.escalate_open_days(self.db, now), {'to_site': 1, 'to_hr': 0})
        self.assertEqual(C.escalate_open_days(self.db, now + timedelta(hours=1)),
                         {'to_site': 0, 'to_hr': 0})
        C.create_correction(self.db, self.wm1, self.body(), now)
        self.assertEqual(C.escalate_open_days(self.db, now + timedelta(days=5)),
                         {'to_site': 0, 'to_hr': 0})

    def test_unresolved_void_still_reaches_hr_after_seven_days(self):
        self.punch('in', 6)
        end = self.punch('out', 14)
        self.void(end)
        for elapsed in (5, 6, 8):
            now = self.when(self.today + timedelta(days=elapsed), 16)
            self.assertEqual(C.escalate_open_days(self.db, now), {'to_site': 1, 'to_hr': 1})
            count = self.count(SystemMessage)
            self.assertEqual(C.escalate_open_days(self.db, now + timedelta(hours=1)),
                             {'to_site': 0, 'to_hr': 0})
            self.assertEqual(self.count(SystemMessage), count)

    def test_scope_normalizes_whitespace_and_lowercase_warehouse(self):
        self.punch('in', 6)
        self.expect(403, lambda: self.correct(warehouse_code=' w2 '))
        result = self.correct(warehouse_code=' w1 ')
        self.assertEqual((result['warehouse_code'], result['status']), ('W1', 'applied'))

    def test_complete_historical_day_does_not_take_employee_write_lock(self):
        self.punch('in', 6)
        self.punch('out', 14)
        with patch.object(S, '_lock', side_effect=AssertionError('complete day must not take write lock')):
            self.assertEqual(C.escalate_open_days(self.db, self.when(self.today + timedelta(days=8), 16)),
                             {'to_site': 0, 'to_hr': 0})

    def test_pending_approval_rechecks_window_without_partial_writes(self):
        day = self.today - timedelta(days=7)
        self.punch('in', 6, day=day)
        body = C.CorrectionRequestIn(**self.body(work_date=day).model_dump(
            exclude={'employee_id', 'source', 'photo_file_id'}))
        req = C.request_correction(self.db, self.wk_y, body, self.when(self.today, 16))
        models = (ClockEvent, ClockCorrection, SystemMessage, Timesheet)
        counts = [self.count(model) for model in models]
        self.expect(409, lambda: C.approve_correction(self.db, self.wm1, req['id'],
                    self.when(self.today + timedelta(days=1), 16)))
        self.assertEqual([self.count(model) for model in models], counts)
        self.assertEqual(self.db.get(ClockCorrection, req['id']).status, 'pending_approval')

    def test_paper_requires_real_attachment_owned_by_recorder(self):
        self.punch('in', 6)
        self.expect(400, lambda: self.correct(source='paper', photo_file_id='999999'))
        blob = FileBlob(filename='attendance.pdf', content_type='application/pdf', size=4,
                        sha256='a' * 64, data=b'%PDF', uploaded_by=self.wm2.username)
        self.db.add(blob)
        self.db.commit()
        self.expect(403, lambda: self.correct(source='paper', photo_file_id=str(blob.id)))
        blob.uploaded_by = self.wm1.username
        self.db.commit()
        result = self.correct(source='paper', photo_file_id=str(blob.id))
        self.assertEqual((result['source'], result['photo_file_id'], result['status']),
                         ('paper', str(blob.id), 'applied'))

    def test_real_changes_and_rollback_preserve_hash_chain_and_actor(self):
        time_audit.register()
        self.punch('in', 6)
        end = self.punch('out', 14, 30)
        self.void(end)
        journal = time_audit.history(self.db, 'clock_event', end['id'])[-1]
        self.assertEqual((journal['action'], journal['actor'], journal['actor_role']),
                         ('update', self.wm1.username, self.wm1.role))
        self.assertIn('voided_at', journal['changes'])
        before = self.count(TimeRecordAudit)
        with patch.object(clock_drafts, 'draft_from_clock', side_effect=RuntimeError('forced failure')):
            with self.assertRaises(RuntimeError):
                self.correct()
        self.assertEqual(self.count(TimeRecordAudit), before)
        self.correct()
        report = time_audit.verify_chain(self.db)
        self.assertTrue(report['ok'], report)
        self.assertNotIn('actor', self.db.info)

    def test_http_worker_request_and_manager_approve(self):
        self.punch('in',6)
        app = FastAPI()
        app.include_router(C.router)
        app.dependency_overrides[C.get_db] = lambda: self.db
        app.dependency_overrides[C.get_current_user] = lambda: self.wk_y
        async def exercise():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                payload = self.body().model_dump(mode='json', exclude={'employee_id','source','photo_file_id'})
                response = await client.post('/api/v1/clock/corrections/request',json=payload)
                self.assertEqual(response.status_code,200,response.text)
                cid = response.json()['id']
                self.assertEqual((await client.post(f'/api/v1/clock/corrections/{cid}/approve')).status_code,403)
                app.dependency_overrides[C.get_current_user] = lambda: self.wm1
                response = await client.post(f'/api/v1/clock/corrections/{cid}/approve')
                self.assertEqual(response.status_code,200,response.text)
                self.assertEqual((await client.post(f'/api/v1/clock/corrections/{cid}/approve')).status_code,409)
                self.assertEqual((await client.get('/api/v1/clock/corrections')).json()[0]['status'],'applied')
        asyncio.run(exercise())
        self.assertEqual(self.db.scalar(select(Timesheet.hours)),8.0)

    def test_concurrent_approvals_create_one_event_and_one_draft(self):
        self.punch('in',6)
        body = C.CorrectionRequestIn(**self.body().model_dump(exclude={'employee_id','source','photo_file_id'}))
        req = C.request_correction(self.db,self.wk_y,body,self.when(self.today,15))
        self.db.commit()
        with tempfile.TemporaryDirectory() as tmp:
            path = tmp+'/race.db'
            raw = self.engine.raw_connection()
            with sqlite3.connect(path) as dest:
                raw.driver_connection.backup(dest)
            raw.close()
            engine = create_engine('sqlite:///'+path,connect_args={'check_same_thread':False,'timeout':10})
            barrier = Barrier(2)
            def approve():
                with Session(engine) as db:
                    user = db.scalar(select(User).where(User.username=='wm1'))
                    barrier.wait(timeout=5)
                    try:
                        C.approve_correction(db,user,req['id'],self.when(self.today,16))
                        return 200
                    except HTTPException as exc:
                        return exc.status_code
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda _: approve(),range(2)))
            self.assertEqual(sorted(results),[200,409])
            with Session(engine) as db:
                self.assertEqual(db.scalar(select(func.count()).select_from(ClockEvent)),2)
                self.assertEqual(db.scalar(select(func.count()).select_from(Timesheet)),1)
                self.assertEqual(db.get(ClockCorrection,req['id']).status,'applied')
            engine.dispose()
