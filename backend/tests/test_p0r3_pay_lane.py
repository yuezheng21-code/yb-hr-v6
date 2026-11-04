"""阶段 0 第三轮 · 工资线：F-M1、F-M2 + F-M4（检查员发现，scratchpad p0b2f_findings.txt）。

Each test fails on ebcb54c and passes after the change:
· F-M1  财务 / 管理员在核验台账里只能给来源完整的计件行结案（pay_gate.source_gaps 的完整性规则，不只是「高于来源」）：
        没有作业记录、只挂在柜记录上、作业记录被驳回后再试 → 409，不放行工资；例外是 payable_qty 在作业记录还剩的件数之内；
        现场（mgr）照样能决定；工人对这条计件核验的异议由这次决定处理，不算缺口。
· F-M2  同一个柜同一天同一装卸方向有第二条没驳回的柜记录（不管人员名单）→ 不自动放行，截止日列出 GAP_DUPLICATE_RECORD；
· F-M4  这个判断只读柜记录（跟外层工时行不相关的 timesheets 扫描没有了）：只有一条记录的人照样自动放行。
Probes: scratchpad p0b2f-check-money/probe_m4_container.py, probe_m7_crews.py (CutoffCrews, Debug2)."""
import json
import re
from datetime import date
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.dialects import postgresql, sqlite

from backend.models.container import ContainerRecord
from backend.models.employee import Employee
from backend.models.operation import OperationLog
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.models.verification import VerificationCase
from backend.routers import finance as F
from backend.routers import verifications as V
from backend.schemas.verification import EmployerDecisionIn
from backend.services import pay_gate
from backend.services.verification_cases import ensure_timesheet_verification_cases
from backend.tests.test_pay_gate import PERIOD, PayGateFixture


class _Base(PayGateFixture):
    def payable(self):
        return set(self.db.scalars(select(Timesheet.id).where(pay_gate.pay_verified_condition())).all())

    def piece_case(self, t):
        ensure_timesheet_verification_cases(self.db, t, created_by=self.admin.id)
        self.db.commit()
        return self.db.scalar(select(VerificationCase).where(
            VerificationCase.reference_id == t.id, VerificationCase.kind == "piece")
            .order_by(VerificationCase.revision_no.desc()))

    def refused(self, case, user=None, payload=None):
        with self.assertRaises(HTTPException) as cm:
            V.employer_decision(case.id, EmployerDecisionIn(decision="resolve", payload=payload or {}, comment="ok"),
                                user or self.fin, self.db)
        self.db.rollback()
        self.assertEqual(cm.exception.status_code, 409)
        self.assertEqual(self.db.get(VerificationCase, case.id).employer_status, "pending")
        return cm.exception.detail


# ── F-M1: the office decides a piece case only when the row's source is complete ─────────────────────────────────────

class OfficeLedgerSourceGapTests(_Base):
    def test_no_job_record_fin_resolve_is_refused_and_nothing_is_paid(self):
        """probe: 5000 pieces, no job record; fin resolve was decided → payable, slip gross € 2500."""
        day = date(2026, 10, 7)
        t = self.ts(day, stype="piece", pieces=5000, piece_rate=0.5)
        self.clock(day)
        case = self.piece_case(t)
        detail = self.refused(case)
        self.assertIn("挂不上作业单或柜记录", detail)
        self.assertIn("不超过 0 件", detail)
        self.assertNotIn(t.id, self.payable())
        F.generate_payslips(PERIOD, self.fin, self.db)
        self.assertNotIn(t.id, self.slip_ids())
        # the admin is an office role too
        self.refused(case, self.admin, {"payable_qty": 5000})
        # room 0: only payable_qty 0 closes the case (and pays nothing)
        out = V.employer_decision(case.id, EmployerDecisionIn(decision="resolve", payload={"payable_qty": 0}, comment="0"),
                                  self.fin, self.db)
        self.assertEqual(out["employer_status"], "resolved")
        self.assertNotIn(t.id, self.payable())

    def test_a_piece_row_only_on_a_container_record_is_refused(self):
        """probe_m4_container.py: the site confirms such a row (R-M4), not the office."""
        day = date(2026, 10, 8)
        self.db.add(ContainerRecord(cn_no="CNP", container_no="MSKU1", work_date=day, warehouse_code="W1",
                                    approval_status="wh_approved", group_size=1, group_pay=80.0,
                                    worker_ids=json.dumps([self.emp.id])))
        self.db.commit()
        t = self.ts(day, stype="piece", pieces=4000, piece_rate=0.5, container_no="MSKU1")
        self.clock(day)
        detail = self.refused(self.piece_case(t))
        self.assertIn(pay_gate.GAP_PIECES_ON_CONTAINER, detail)
        self.assertNotIn(t.id, self.payable())

    def test_rejecting_the_one_piece_job_record_after_the_409_does_not_open_the_door(self):
        day = date(2026, 10, 9)
        t = self.ts(day, stype="piece", pieces=5000, piece_rate=0.5)
        self.op(day, qty=1)
        self.clock(day)
        case = self.piece_case(t)
        self.refused(case)
        for log in self.db.scalars(select(OperationLog)).all():
            log.status = "rejected"
        self.db.commit()
        self.assertIn("挂不上作业单或柜记录", self.refused(case))
        self.assertNotIn(t.id, self.payable())

    def test_the_site_still_decides_and_a_complete_row_still_pays_through_finance(self):
        day = date(2026, 10, 7)
        t = self.ts(day, stype="piece", pieces=5000, piece_rate=0.5)
        self.clock(day)
        case = self.piece_case(t)
        mgr = User(username="mgr", password_hash="x", display_name="Site", role="mgr")
        self.db.add(mgr)
        self.db.commit()
        with mock.patch.object(V, "effective_warehouse_codes", lambda db, user: None):
            V.employer_decision(case.id, EmployerDecisionIn(decision="resolve", payload={}, comment="vor Ort gesehen"),
                                mgr, self.db)
        self.assertIn(t.id, self.payable())
        ok_day = date(2026, 10, 10)
        ok = self.ts(ok_day, stype="piece", pieces=100, piece_rate=0.5)
        self.op(ok_day, qty=100)
        self.clock(ok_day)
        V.employer_decision(self.piece_case(ok).id, EmployerDecisionIn(decision="resolve", payload={}, comment="ok"),
                            self.fin, self.db)
        self.assertIn(ok.id, self.payable())

    def test_the_workers_dispute_of_this_piece_case_is_what_finance_settles(self):
        """a complete row whose worker disputed the piece case: the decision answers that dispute, it is not a gap"""
        day = date(2026, 10, 12)
        t = self.ts(day, stype="piece", pieces=100, piece_rate=0.5)
        self.op(day, qty=100)
        self.clock(day)
        case = self.piece_case(t)
        case.worker_status, case.worker_comment = "disputed", "es waren 120"
        self.db.commit()
        self.assertIn("工人提了异议，还没处理", pay_gate.source_gaps(self.db, [t])[t.id])
        out = V.employer_decision(case.id, EmployerDecisionIn(decision="resolve", payload={}, comment="laut Scanner 100"),
                                  self.fin, self.db)
        self.assertEqual(out["employer_status"], "resolved")
        self.assertIn(t.id, self.payable())


# ── F-M2 + F-M4: a second record of the same container, day and direction holds pay, whatever the crews ─────────────

class DuplicateRecordAnyCrewTests(_Base):
    DAY = date(2026, 10, 15)

    def setUp(self):
        super().setUp()
        self.e2 = Employee(emp_no="E2", name="Ben", hourly_rate=15, status="active", source_type="own")
        self.db.add(self.e2)
        self.db.commit()

    def record(self, cn, crew, status="wh_approved", load_type="unload", container_no="MSKU7777777"):
        self.db.add(ContainerRecord(cn_no=cn, container_no=container_no, work_date=self.DAY, warehouse_code="W1",
                                    load_type=load_type, approval_status=status, group_size=len(crew), group_pay=80.0,
                                    worker_ids=json.dumps(crew)))
        self.db.commit()

    def test_two_approved_records_with_different_crews_are_not_paid_twice_through_the_cutoff(self):
        """probe_m7_crews.py::CutoffCrews: T1 and T2 confirmed, both payable, € 160 for an € 80 container."""
        self.record("CNA", [self.emp.id])
        self.record("CNB", [self.e2.id])
        a = self.ts(self.DAY, stype="container", container_no="MSKU7777777")
        b = self.ts(self.DAY, self.e2, stype="container", container_no="MSKU7777777")
        self.clock(self.DAY)
        self.clock(self.DAY, self.e2)
        self.assertEqual(self.payable() & {a.id, b.id}, set())
        cut = F.payroll_cutoff_confirm(PERIOD, None, self.fin, self.db)
        self.assertEqual(cut["confirmed"], [])
        listed = {r["id"]: r["gaps"] for r in cut["incomplete"]}
        self.assertIn(pay_gate.GAP_DUPLICATE_RECORD, listed[a.id])
        self.assertIn(pay_gate.GAP_DUPLICATE_RECORD, listed[b.id])
        self.assertEqual(self.payable() & {a.id, b.id}, set())
        # rejecting the extra record releases the remaining crew's row again
        extra = self.db.scalar(select(ContainerRecord).where(ContainerRecord.cn_no == "CNB"))
        extra.approval_status = "rejected"
        self.db.get(Timesheet, b.id).approval_status = "rejected"
        self.db.commit()
        self.assertIn(a.id, self.payable())
        self.assertEqual(pay_gate.source_gaps(self.db, [a])[a.id], [])

    def test_a_pending_second_record_holds_the_approved_one_too(self):
        self.record("CNA", [self.emp.id])
        self.record("CNB", [self.e2.id], status="pending")
        a = self.ts(self.DAY, stype="container", container_no="MSKU7777777")
        self.clock(self.DAY)
        self.assertNotIn(a.id, self.payable())
        self.assertIn(pay_gate.GAP_DUPLICATE_RECORD, pay_gate.source_gaps(self.db, [a])[a.id])

    def test_a_worker_alone_on_one_record_is_held_the_same_with_or_without_a_colleagues_row(self):
        """probe Debug2 (F-M4): row a alone was payable, once b existed both were not — now held from the start"""
        self.record("CNA", [self.emp.id])
        self.record("CNB", [self.e2.id])
        a = self.ts(self.DAY, stype="container", container_no="MSKU7777777")
        alone = a.id in self.payable()
        self.ts(self.DAY, self.e2, stype="container", container_no="MSKU7777777")
        self.assertEqual((alone, a.id in self.payable()), (False, False))

    def test_one_record_per_direction_still_pays_and_the_check_reads_no_timesheets(self):
        self.record("CNU", [self.emp.id], load_type="unload")
        self.record("CNL", [self.emp.id], load_type="load")
        self.record("CNX", [self.e2.id], container_no="TGHU1111111")
        a = self.ts(self.DAY, stype="container", container_no="MSKU7777777")
        b = self.ts(self.DAY, stype="container", container_no="MSKU7777777")
        c = self.ts(self.DAY, self.e2, stype="container", container_no="TGHU1111111")
        self.assertEqual(self.payable() & {a.id, b.id, c.id}, {a.id, b.id, c.id})
        for dialect in (sqlite.dialect(), postgresql.dialect()):
            sql = str(select(Timesheet.id).where(pay_gate._container_approved()).compile(dialect=dialect))
            # every FROM list that names the timesheets table names it aliased for the share sum only (timesheets_1);
            # the duplicate check (container_records_2) never joins a timesheets table of its own
            for m in re.finditer(r"FROM ([^()]*?)(?:WHERE|\))", sql):
                tables = m.group(1)
                if "container_records_2" in tables:
                    self.assertNotIn("timesheets", tables, tables)


if __name__ == "__main__":
    import unittest
    unittest.main()
