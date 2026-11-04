"""实施总计划 1.7 验收测试（T-06 / issue #128）。

对照看板接口约定与分支实现（`cb79280`）由外部复核者独立编写；主线的 `test_p1_7_break_claude.py` 仅作参考。
涉及 §4 ArbZG 的断言是验收建议，最终以老板和律师确认为准。

Lead's integration note (T-06 closing): ``findings`` leaves out the Sunday / public-holiday finding, which depends on the
weekday the suite runs on (d = yesterday) and is not part of 1.7; nothing else was changed.
"""
import json
from datetime import datetime, time, timedelta

from fastapi import HTTPException
from sqlalchemy import select

from backend.models.employee import Employee
from backend.models.message import SystemMessage
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.routers import clock as C
from backend.schemas.clock import ClockPunchIn
from backend.services.clock_drafts import draft_from_clock
from backend.tests.test_p0_site_access import BADGE, TZ, SiteBase


class BreakDeclarationAcceptanceTests(SiteBase):
    """1.7 休息申报验收矩阵 + 主线测试未覆盖的边界。"""

    def when(self, day, hh, mm=0):
        return datetime.combine(day, time(hh, mm), tzinfo=TZ)

    def gps(self, user, when, clock_type, **kw):
        body = ClockPunchIn(clock_type=clock_type, latitude=50.0, longitude=8.0, accuracy_m=10, **kw)
        return C.gps_punch(self.db, user, body, when)

    def drafts(self, emp):
        return self.db.scalars(select(Timesheet).where(Timesheet.employee_id == emp.id)).all()

    def findings(self, row):
        flags = json.loads(row.arbzg_flags) if row.arbzg_flags else []
        return [f for f in flags if f.get("code") != "sunday_holiday"]

    # ── 看板验收矩阵 ──────────────────────────────────────────────────────────

    def test_acceptance_thirty_yes_zero_arbzg_findings(self):
        d = self.today - timedelta(days=1)
        people = []
        for k in range(30):
            u = User(username=f"acc{k}", password_hash="x", display_name=f"A{k}", role="worker", is_active=True)
            self.db.add(u)
            self.db.flush()
            e = Employee(emp_no=f"A{k:02d}", name=f"Acc {k}", status="active", source_type="own",
                         primary_warehouse="W1", user_id=u.id, join_date=self.start)
            self.db.add(e)
            self.db.flush()
            people.append((u, e))
        self.db.commit()
        for u, _ in people:
            self.gps(u, self.when(d, 6), "in")
            self.gps(u, self.when(d, 14, 30), "out", break_answer="yes")
        draft_from_clock(self.db, d, d)
        rows = [r for _, e in people for r in self.drafts(e)]
        self.assertEqual(len(rows), 30)
        self.assertEqual(sum(1 for r in rows if self.findings(r)), 0)

    def test_acceptance_one_no_keeps_hours_and_one_finding(self):
        d = self.today - timedelta(days=1)
        self.gps(self.wk_y, self.when(d, 6), "in")
        self.gps(self.wk_y, self.when(d, 14, 30), "out", break_answer="no")
        draft_from_clock(self.db, d, d)
        (row,) = self.drafts(self.y)
        self.assertEqual((row.break_minutes, row.hours), (0, 8.5))
        self.assertEqual(len(self.findings(row)), 1)

    def test_acceptance_group_then_objection_becomes_finding(self):
        d = self.today - timedelta(days=1)
        self.gps(self.wk_y, self.when(d, 6), "in")
        self.gps(self.wk_y, self.when(d, 14, 30), "out")
        g = C.group_break_declaration(
            self.db, self.wm1,
            C.GroupBreakIn(warehouse_code="W1", work_date=d, employee_ids=[self.y.id], minutes=30),
            self.when(d, 15),
        )
        self.assertEqual([x["employee_id"] for x in g["done"]], [self.y.id])
        event_id = g["done"][0]["event_id"]
        C.object_group_break(
            self.db, self.wk_y, event_id,
            C.BreakObjectionIn(reason="keine Pause gehabt"),
            self.when(d, 16),
        )
        (row,) = self.drafts(self.y)
        self.assertEqual((row.break_minutes, row.hours), (0, 8.5))
        self.assertTrue(self.findings(row))

    def test_acceptance_declare_after_48h_is_409(self):
        d = self.today - timedelta(days=4)
        self.gps(self.wk_y, self.when(d, 6), "in")
        out = self.gps(self.wk_y, self.when(d, 14, 30), "out")
        with self.assertRaises(HTTPException) as late:
            C.declare_own_break(
                self.db, self.wk_y,
                C.BreakDeclarationIn(event_id=out["event_id"], answer="yes"),
                self.when(d + timedelta(days=2), 15),
            )
        self.assertEqual(late.exception.status_code, 409)

    # ── 下班带答案 / 补答 / 平板 ──────────────────────────────────────────────

    def test_phone_out_without_answer_returns_question_fields(self):
        d = self.today - timedelta(days=1)
        self.gps(self.wk_y, self.when(d, 6), "in")
        out = self.gps(self.wk_y, self.when(d, 14, 30), "out")
        for key in ("needs_break_declaration", "event_id", "planned_break_minutes", "question"):
            self.assertIn(key, out)
        self.assertEqual(out["planned_break_minutes"], 30)
        self.assertTrue(out["needs_break_declaration"])

    def test_phone_followup_other_uses_given_minutes(self):
        d = self.today - timedelta(days=1)
        self.gps(self.wk_y, self.when(d, 6), "in")
        out = self.gps(self.wk_y, self.when(d, 14, 30), "out")
        r = C.declare_own_break(
            self.db, self.wk_y,
            C.BreakDeclarationIn(event_id=out["event_id"], answer="other", minutes=45),
            self.when(d, 14, 40),
        )
        self.assertEqual((r["break_declaration"], r["declared_break_minutes"], r["break_declared_by"]),
                         ("other", 45, "self"))
        (row,) = self.drafts(self.y)
        self.assertEqual((row.break_minutes, row.hours), (45, 7.75))
        self.assertFalse(self.findings(row))

    def test_draft_takes_max_of_clocked_gap_and_declared_yes(self):
        """答「是」或「其他」取打卡记录与申报中较长的。"""
        d = self.today - timedelta(days=1)
        self.gps(self.wk_y, self.when(d, 6), "in")
        self.gps(self.wk_y, self.when(d, 10), "out", reason="break")  # 中途休息卡
        self.gps(self.wk_y, self.when(d, 10, 45), "in")               # 打卡休息 45 分钟
        self.gps(self.wk_y, self.when(d, 15), "out", break_answer="yes")  # 申报计划 30
        draft_from_clock(self.db, d, d)
        (row,) = self.drafts(self.y)
        self.assertEqual(row.break_minutes, 45)  # max(45, 30)
        self.assertEqual(row.hours, 8.25)         # 9h gross − 45m

    def test_exactly_six_hours_is_not_asked(self):
        d = self.today - timedelta(days=1)
        self.gps(self.wk_y, self.when(d, 6), "in")
        out = self.gps(self.wk_y, self.when(d, 12), "out")  # 正好 6 小时
        self.assertNotIn("needs_break_declaration", out)

    def test_just_over_six_hours_is_asked(self):
        d = self.today - timedelta(days=1)
        self.gps(self.wk_y, self.when(d, 6), "in")
        out = self.gps(self.wk_y, self.when(d, 12, 1), "out")
        self.assertTrue(out.get("needs_break_declaration"))

    def test_midshift_break_out_does_not_ask_declaration(self):
        d = self.today - timedelta(days=1)
        self.gps(self.wk_y, self.when(d, 6), "in")
        mid = self.gps(self.wk_y, self.when(d, 14, 30), "out", reason="break")
        self.assertNotIn("needs_break_declaration", mid)
        self.assertNotIn("break", mid)

    def test_kiosk_punch_and_followup_within_two_minutes(self):
        d = self.today - timedelta(days=1)
        self.kiosk(self.when(d, 6))
        out = self.kiosk(self.when(d, 14, 30))
        self.assertTrue(out["needs_break_declaration"])
        body = C.KioskBreakIn(warehouse_code="W1", badge=BADGE, event_id=out["event_id"], answer="yes")
        r = C.kiosk_break_declaration(self.db, self.admin, body, self.when(d, 14, 31))
        self.assertEqual(r["declared_break_minutes"], 30)
        with self.assertRaises(HTTPException) as late:
            C.kiosk_break_declaration(self.db, self.admin, body, self.when(d, 14, 33))
        self.assertEqual(late.exception.status_code, 409)

    def test_kiosk_rejects_stale_or_foreign_event(self):
        d = self.today - timedelta(days=1)
        self.kiosk(self.when(d, 6))
        out = self.kiosk(self.when(d, 14, 30))
        self.gps(self.wk_v, self.when(d, 6), "in")
        foreign = self.gps(self.wk_v, self.when(d, 14, 30), "out")
        body = C.KioskBreakIn(warehouse_code="W1", badge=BADGE, event_id=foreign["event_id"], answer="yes")
        with self.assertRaises(HTTPException) as bad:
            C.kiosk_break_declaration(self.db, self.admin, body, self.when(d, 14, 31))
        self.assertEqual(bad.exception.status_code, 404)
        # 同人工牌但 event 不是「最近一张」：再打一张后旧 event 失效
        self.gps(self.wk_y, self.when(d + timedelta(days=1), 6), "in")
        later = self.gps(self.wk_y, self.when(d + timedelta(days=1), 14, 30), "out")
        stale = C.KioskBreakIn(warehouse_code="W1", badge=BADGE, event_id=out["event_id"], answer="yes")
        with self.assertRaises(HTTPException) as stale_err:
            C.kiosk_break_declaration(self.db, self.admin, stale, self.when(d + timedelta(days=1), 14, 31))
        self.assertEqual(stale_err.exception.status_code, 404)
        self.assertTrue(later.get("needs_break_declaration"))

    # ── 组长整组 / 异议 / 字段 ────────────────────────────────────────────────

    def test_leader_cannot_declare_for_self(self):
        d = self.today - timedelta(days=1)
        lead_emp = Employee(emp_no="L1", name="Lead Self", status="active", source_type="own",
                            primary_warehouse="W1", user_id=self.wm1.id, join_date=self.start)
        self.db.add(lead_emp)
        self.db.commit()
        self.gps(self.wm1, self.when(d, 6), "in")
        self.gps(self.wm1, self.when(d, 14, 30), "out")
        g = C.group_break_declaration(
            self.db, self.wm1,
            C.GroupBreakIn(warehouse_code="W1", work_date=d, employee_ids=[lead_emp.id], minutes=30),
            self.when(d, 15),
        )
        self.assertEqual(g["done"], [])
        self.assertIn("自己", g["failed"][0]["error"])

    def test_group_skips_self_declared_and_notifies_worker(self):
        d = self.today - timedelta(days=1)
        self.gps(self.wk_y, self.when(d, 6), "in")
        self.gps(self.wk_y, self.when(d, 14, 30), "out", break_answer="other", break_minutes=20)
        g = C.group_break_declaration(
            self.db, self.wm1,
            C.GroupBreakIn(warehouse_code="W1", work_date=d, employee_ids=[self.y.id], minutes=30),
            self.when(d, 15),
        )
        self.assertEqual(g["done"], [])
        self.assertIn("自己申报", g["failed"][0]["error"])

        self.gps(self.wk_p, self.when(d, 6), "in")
        self.gps(self.wk_p, self.when(d, 14, 30), "out")
        g2 = C.group_break_declaration(
            self.db, self.wm1,
            C.GroupBreakIn(warehouse_code="W1", work_date=d, employee_ids=[self.p.id], minutes=30),
            self.when(d, 15, 5),
        )
        self.assertEqual([x["employee_id"] for x in g2["done"]], [self.p.id])
        msg = self.db.scalar(select(SystemMessage).where(SystemMessage.recipient == self.wk_p.username))
        self.assertIsNotNone(msg)
        self.assertIn("休息", msg.subject)

    def test_object_self_declaration_is_409(self):
        d = self.today - timedelta(days=1)
        self.gps(self.wk_y, self.when(d, 6), "in")
        out = self.gps(self.wk_y, self.when(d, 14, 30), "out", break_answer="yes")
        # 下班时带答案：结果在 break 嵌套里
        event_id = out["break"]["event_id"]
        with self.assertRaises(HTTPException) as bad:
            C.object_group_break(
                self.db, self.wk_y, event_id,
                C.BreakObjectionIn(reason="should fail"),
                self.when(d, 16),
            )
        self.assertEqual(bad.exception.status_code, 409)

    def test_after_objection_group_can_declare_again(self):
        d = self.today - timedelta(days=1)
        self.gps(self.wk_y, self.when(d, 6), "in")
        self.gps(self.wk_y, self.when(d, 14, 30), "out")
        g = C.group_break_declaration(
            self.db, self.wm1,
            C.GroupBreakIn(warehouse_code="W1", work_date=d, employee_ids=[self.y.id], minutes=30),
            self.when(d, 15),
        )
        C.object_group_break(
            self.db, self.wk_y, g["done"][0]["event_id"],
            C.BreakObjectionIn(reason="falsch"),
            self.when(d, 15, 30),
        )
        g2 = C.group_break_declaration(
            self.db, self.wm1,
            C.GroupBreakIn(warehouse_code="W1", work_date=d, employee_ids=[self.y.id], minutes=30),
            self.when(d, 16),
        )
        self.assertEqual([x["employee_id"] for x in g2["done"]], [self.y.id])
        (row,) = self.drafts(self.y)
        self.assertEqual((row.break_minutes, self.findings(row)), (30, []))

    def test_clock_event_fields_after_self_and_group(self):
        from backend.models.clock import ClockEvent
        d = self.today - timedelta(days=1)
        self.gps(self.wk_y, self.when(d, 6), "in")
        out = self.gps(self.wk_y, self.when(d, 14, 30), "out")
        C.declare_own_break(
            self.db, self.wk_y,
            C.BreakDeclarationIn(event_id=out["event_id"], answer="yes"),
            self.when(d, 14, 35),
        )
        ev = self.db.get(ClockEvent, out["event_id"])
        self.assertEqual(ev.break_declaration, "yes")
        self.assertEqual(ev.declared_break_minutes, 30)
        self.assertEqual(ev.break_declared_by, "self")
        self.assertIsNotNone(ev.break_declared_at)
        self.assertIsNone(ev.break_objection)

        self.gps(self.wk_p, self.when(d, 6), "in")
        self.gps(self.wk_p, self.when(d, 14, 30), "out")
        g = C.group_break_declaration(
            self.db, self.wm1,
            C.GroupBreakIn(warehouse_code="W1", work_date=d, employee_ids=[self.p.id], minutes=40),
            self.when(d, 15),
        )
        pev = self.db.get(ClockEvent, g["done"][0]["event_id"])
        self.assertEqual((pev.break_declaration, pev.declared_break_minutes, pev.break_declared_by),
                         ("other", 40, "group"))

    # ── 输入校验 / 权限边界 ───────────────────────────────────────────────────

    def test_other_without_minutes_is_400(self):
        d = self.today - timedelta(days=1)
        self.gps(self.wk_y, self.when(d, 6), "in")
        out = self.gps(self.wk_y, self.when(d, 14, 30), "out")
        with self.assertRaises(HTTPException) as bad:
            C.declare_own_break(
                self.db, self.wk_y,
                C.BreakDeclarationIn(event_id=out["event_id"], answer="other"),
                self.when(d, 14, 35),
            )
        self.assertEqual(bad.exception.status_code, 400)

    def test_foreign_event_declare_is_404(self):
        d = self.today - timedelta(days=1)
        self.gps(self.wk_y, self.when(d, 6), "in")
        out = self.gps(self.wk_y, self.when(d, 14, 30), "out")
        with self.assertRaises(HTTPException) as bad:
            C.declare_own_break(
                self.db, self.wk_v,
                C.BreakDeclarationIn(event_id=out["event_id"], answer="yes"),
                self.when(d, 14, 35),
            )
        self.assertEqual(bad.exception.status_code, 404)

    def test_worker_cannot_call_group_declaration(self):
        d = self.today - timedelta(days=1)
        self.gps(self.wk_y, self.when(d, 6), "in")
        self.gps(self.wk_y, self.when(d, 14, 30), "out")
        with self.assertRaises(HTTPException) as bad:
            C.group_break_declaration(
                self.db, self.wk_y,
                C.GroupBreakIn(warehouse_code="W1", work_date=d, employee_ids=[self.y.id], minutes=30),
                self.when(d, 15),
            )
        self.assertEqual(bad.exception.status_code, 403)

    def test_no_answer_notes_and_finding_without_cutting_hours(self):
        d = self.today - timedelta(days=1)
        self.gps(self.wk_y, self.when(d, 6), "in")
        self.gps(self.wk_y, self.when(d, 14, 30), "out")
        draft_from_clock(self.db, d, d)
        (row,) = self.drafts(self.y)
        self.assertEqual((row.break_minutes, row.hours), (0, 8.5))
        self.assertIn("未申报休息", row.notes)
        self.assertTrue(self.findings(row))
