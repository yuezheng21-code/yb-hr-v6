"""实施总计划 1.2 验收测试（T-10 / issue #128）。

对照看板接口约定独立编写；实现由 T-09 按同一份约定落地后对照运行。
Jubi 原稿来自 issue #128 comment 6628724176。
集成修正：申请用过去时间；替换先 void 后 add；void 验收断言准确 8 小时。
"""
import json
from datetime import datetime, time, timedelta

from fastapi import HTTPException
from sqlalchemy import select

from backend.models.clock import ClockEvent
from backend.models.message import SystemMessage
from backend.models.timesheet import Timesheet
from backend.routers import clock as C
from backend.schemas.clock import ClockPunchIn
from backend.services.clock_drafts import draft_from_clock
from backend.tests.test_p0_site_access import TZ, SiteBase


class ClockCorrectionAcceptanceTests(SiteBase):
    """1.2 打卡更正验收矩阵（看板约定）。"""

    def when(self, day, hh, mm=0):
        return datetime.combine(day, time(hh, mm), tzinfo=TZ)

    def gps(self, user, when, clock_type, **kw):
        body = ClockPunchIn(clock_type=clock_type, latitude=50.0, longitude=8.0, accuracy_m=10, **kw)
        return C.gps_punch(self.db, user, body, when)

    def drafts(self, emp):
        return self.db.scalars(select(Timesheet).where(Timesheet.employee_id == emp.id)).all()

    def events(self, emp=None):
        stmt = select(ClockEvent).order_by(ClockEvent.id)
        if emp is not None:
            stmt = stmt.where(ClockEvent.employee_id == emp.id)
        return list(self.db.scalars(stmt).all())

    def correction_in(self, **kw):
        base = dict(
            employee_id=self.y.id,
            kind="add",
            clock_type="out",
            work_date=self.today - timedelta(days=1),
            clock_time="23:50",
            warehouse_code="W1",
            event_id=None,
            reason="忘记打下班卡了",
            source="leader",
            photo_file_id=None,
        )
        base.update(kw)
        return C.CorrectionIn(**base)

    def request_in(self, **kw):
        base = dict(
            kind="add",
            clock_type="out",
            work_date=self.today - timedelta(days=1),
            clock_time="23:50",
            warehouse_code="W1",
            event_id=None,
            reason="手机没电漏打卡",
        )
        base.update(kw)
        return C.CorrectionRequestIn(**base)

    # ── 看板验收矩阵 ──────────────────────────────────────────────────────────

    def test_acceptance_cross_midnight_add_regenerates_draft(self):
        """00:20 补昨天 23:50 的下班卡 → 成功，草稿重新生成。"""
        d = self.today - timedelta(days=1)
        self.gps(self.wk_y, self.when(d, 6), "in")
        now = self.when(self.today, 0, 20)
        r = C.create_correction(self.db, self.wm1, self.correction_in(work_date=d, clock_time="23:50"), now)
        self.assertEqual(r["status"], "applied")
        self.assertEqual(r["worker_status"], "pending")
        evs = self.events(self.y)
        added = [e for e in evs if getattr(e, "clock_method", None) == "correction"]
        self.assertEqual(len(added), 1)
        self.assertEqual((added[0].clock_type, added[0].work_date.isoformat(), added[0].clock_time[:5]),
                         ("out", d.isoformat(), "23:50"))
        rows = self.drafts(self.y)
        self.assertTrue(rows)
        self.assertEqual(rows[0].work_date, d)
        msg = self.db.scalar(select(SystemMessage).where(SystemMessage.recipient == self.wk_y.username))
        self.assertIsNotNone(msg)

    def test_acceptance_deemed_after_48h(self):
        """48 小时没有异议 → deemed。"""
        d = self.today - timedelta(days=1)
        self.gps(self.wk_y, self.when(d, 6), "in")
        created = self.when(d, 15)
        r = C.create_correction(self.db, self.wm1, self.correction_in(work_date=d, clock_time="14:30"), created)
        corr_id = r["id"]
        out = C.deem_corrections(self.db, self.real_later(created, hours=48, minutes=1))
        self.assertGreaterEqual(out.get("deemed", out.get("count", 1)), 1)
        row = C.get_correction(self.db, corr_id) if hasattr(C, "get_correction") else None
        if row is None:
            # 约定未要求 get_correction：从返回或模型侧校验
            from backend.models.clock import ClockCorrection
            row = self.db.get(ClockCorrection, corr_id)
        self.assertEqual(row.worker_status, "deemed")

    def test_acceptance_objection_notifies_hr(self):
        """有异议 → objected，HR 收到提醒。"""
        d = self.today - timedelta(days=1)
        self.gps(self.wk_y, self.when(d, 6), "in")
        created = self.when(d, 15)
        r = C.create_correction(self.db, self.wm1, self.correction_in(work_date=d, clock_time="14:30"), created)
        obj = C.object_correction(
            self.db, self.wk_y, r["id"],
            C.CorrectionObjectionIn(reason="那天我其实没加班"),
            created + timedelta(hours=2),
        )
        self.assertEqual(obj["worker_status"], "objected")
        hr_msgs = self.db.scalars(
            select(SystemMessage).where(SystemMessage.recipient_role == "hr")
        ).all()
        self.assertTrue(any("异议" in (m.subject or "") or "更正" in (m.subject or "") for m in hr_msgs))

    def test_acceptance_eight_days_ago_is_409(self):
        """更正 8 天前的打卡 → 409。"""
        old = self.today - timedelta(days=8)
        with self.assertRaises(HTTPException) as bad:
            C.create_correction(
                self.db, self.wm1,
                self.correction_in(work_date=old, clock_time="18:00"),
                self.when(self.today, 10),
            )
        self.assertEqual(bad.exception.status_code, 409)

    def test_acceptance_leader_cannot_correct_self(self):
        """组长给自己更正 → 403。"""
        from backend.models.employee import Employee
        lead_emp = Employee(
            emp_no="L1", name="Lead Self", status="active", source_type="own",
            primary_warehouse="W1", user_id=self.wm1.id, join_date=self.start,
        )
        self.db.add(lead_emp)
        self.db.commit()
        with self.assertRaises(HTTPException) as bad:
            C.create_correction(
                self.db, self.wm1,
                self.correction_in(employee_id=lead_emp.id, work_date=self.today - timedelta(days=1)),
                self.when(self.today, 10),
            )
        self.assertEqual(bad.exception.status_code, 403)

    def test_acceptance_worker_request_leader_approve(self):
        """工人申请、组长批准 → 生效。"""
        d = self.today - timedelta(days=1)
        self.gps(self.wk_y, self.when(d, 6), "in")
        req = C.request_correction(self.db, self.wk_y, self.request_in(work_date=d, clock_time="14:30"), self.when(d, 16))
        self.assertEqual(req["status"], "pending_approval")
        approved = C.approve_correction(self.db, self.wm1, req["id"], self.when(d, 17))
        self.assertEqual(approved["status"], "applied")
        self.assertEqual(approved["worker_status"], "n/a")
        added = [e for e in self.events(self.y) if getattr(e, "clock_method", None) == "correction"]
        self.assertTrue(added)

    def test_acceptance_voided_event_not_in_draft(self):
        """作废的打卡不进草稿。"""
        d = self.today - timedelta(days=1)
        self.gps(self.wk_y, self.when(d, 6), "in")
        out = self.gps(self.wk_y, self.when(d, 14, 30), "out")
        eid = out["event_id"]
        C.create_correction(
            self.db, self.wm1,
            self.correction_in(
                kind="void", clock_type="out", work_date=d, clock_time="14:30",
                event_id=eid, reason="误打了一张下班卡",
            ),
            self.when(d, 15),
        )
        ev = self.db.get(ClockEvent, eid)
        self.assertIsNotNone(ev.voided_at)
        self.assertEqual(self.drafts(self.y), [])
        C.create_correction(self.db, self.wm1,
                            self.correction_in(work_date=d, clock_time="14:00"), self.when(d, 16))
        (row,) = self.drafts(self.y)
        self.assertEqual((row.hours, row.break_minutes), (8.0, 0))
        self.assertEqual(len(self.events(self.y)), 3)
        self.assertEqual(self.db.get(ClockEvent, eid).clock_time, "14:30:00")

    def test_acceptance_arbzg_flags_kept_after_correction(self):
        """原有的工时法问题在更正后仍然存在（注明「更正前」）。"""
        d = self.today - timedelta(days=1)
        self.gps(self.wk_y, self.when(d, 6), "in")
        old_out = self.gps(self.wk_y, self.when(d, 14, 30), "out")  # 未申报休息 → 通常有 arbzg
        draft_from_clock(self.db, d, d)
        (before,) = self.drafts(self.y)
        before.arbzg_flags = json.dumps([{"code": "break_missing", "note": "seed"}])
        before.notes = (before.notes or "") + ""
        self.db.commit()
        C.create_correction(self.db, self.wm1,
            self.correction_in(kind="void", work_date=d, clock_time="14:30", event_id=old_out["id"]),
            self.when(d, 16))
        C.create_correction(
            self.db, self.wm1,
            self.correction_in(work_date=d, clock_time="15:00", reason="下班时间记错了"),
            self.when(d, 16),
        )
        rows = self.drafts(self.y)
        self.assertTrue(rows)
        flags = json.loads(rows[0].arbzg_flags) if rows[0].arbzg_flags else []
        self.assertTrue(flags)
        blob = json.dumps(flags, ensure_ascii=False) + (rows[0].notes or "")
        self.assertIn("更正前", blob)

    def test_acceptance_escalate_d2_and_d6_once_each(self):
        """D+2 / D+6 升级各一次。"""
        # D = 今天 − 2：缺下班卡 → 应 to_site
        d2 = self.today - timedelta(days=2)
        self.gps(self.wk_y, self.when(d2, 6), "in")
        # D = 今天 − 6：缺下班卡 → 应 to_hr
        d6 = self.today - timedelta(days=6)
        self.gps(self.wk_y, self.when(d6, 6), "in")
        first = C.escalate_open_days(self.db, self.when(self.today, 9))
        self.assertGreaterEqual(first["to_site"], 1)
        self.assertGreaterEqual(first["to_hr"], 1)
        second = C.escalate_open_days(self.db, self.when(self.today, 10))
        # 每人每天一次
        self.assertEqual(second["to_site"], 0)
        self.assertEqual(second["to_hr"], 0)

    # ── 输入校验 / 权限 / 工人流程边界 ────────────────────────────────────────

    def test_reason_shorter_than_five_is_400(self):
        with self.assertRaises(HTTPException) as bad:
            C.create_correction(
                self.db, self.wm1,
                self.correction_in(reason="短"),
                self.when(self.today, 10),
            )
        self.assertEqual(bad.exception.status_code, 400)

    def test_future_work_date_is_409(self):
        with self.assertRaises(HTTPException) as bad:
            C.create_correction(
                self.db, self.wm1,
                self.correction_in(work_date=self.today + timedelta(days=1)),
                self.when(self.today, 10),
            )
        self.assertEqual(bad.exception.status_code, 409)

    def test_paper_requires_photo_and_only_today_or_yesterday(self):
        with self.assertRaises(HTTPException) as no_photo:
            C.create_correction(
                self.db, self.wm1,
                self.correction_in(source="paper", photo_file_id=None, work_date=self.today),
                self.when(self.today, 10),
            )
        self.assertIn(no_photo.exception.status_code, (400, 409))
        with self.assertRaises(HTTPException) as too_old:
            C.create_correction(
                self.db, self.wm1,
                self.correction_in(
                    source="paper", photo_file_id="file-1",
                    work_date=self.today - timedelta(days=2), reason="纸质考勤补录一下",
                ),
                self.when(self.today, 10),
            )
        self.assertIn(too_old.exception.status_code, (400, 409))

    def test_confirm_correction_sets_confirmed(self):
        d = self.today - timedelta(days=1)
        self.gps(self.wk_y, self.when(d, 6), "in")
        r = C.create_correction(
            self.db, self.wm1,
            self.correction_in(work_date=d, clock_time="14:30"),
            self.when(d, 15),
        )
        conf = C.confirm_correction(self.db, self.wk_y, r["id"], self.when(d, 16))
        self.assertEqual(conf["worker_status"], "confirmed")

    def test_object_after_48h_is_409(self):
        d = self.today - timedelta(days=1)
        self.gps(self.wk_y, self.when(d, 6), "in")
        created = self.when(d, 15)
        r = C.create_correction(
            self.db, self.wm1,
            self.correction_in(work_date=d, clock_time="14:30"),
            created,
        )
        with self.assertRaises(HTTPException) as late:
            C.object_correction(
                self.db, self.wk_y, r["id"],
                C.CorrectionObjectionIn(reason="太晚了才发现"),
                self.real_later(created, hours=48, minutes=1),
            )
        self.assertEqual(late.exception.status_code, 409)

    def test_worker_cannot_approve_own_request(self):
        d = self.today - timedelta(days=1)
        self.gps(self.wk_y, self.when(d, 6), "in")
        req = C.request_correction(self.db, self.wk_y, self.request_in(work_date=d, clock_time="14:30"), self.when(d, 16))
        with self.assertRaises(HTTPException) as bad:
            C.approve_correction(self.db, self.wk_y, req["id"], self.when(d, 17))
        self.assertEqual(bad.exception.status_code, 403)

    def test_leader_reject_request(self):
        d = self.today - timedelta(days=1)
        self.gps(self.wk_y, self.when(d, 6), "in")
        req = C.request_correction(self.db, self.wk_y, self.request_in(work_date=d, clock_time="14:30"), self.when(d, 16))
        rejected = C.reject_correction(
            self.db, self.wm1, req["id"],
            C.CorrectionObjectionIn(reason="证据不足，请补照片"),
            self.when(d, 17),
        )
        self.assertEqual(rejected["status"], "rejected")

