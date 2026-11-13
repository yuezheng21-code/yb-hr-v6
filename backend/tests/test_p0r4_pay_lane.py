"""阶段 0 第四轮 · 工资线：R3-M1（同一份活只发一次保底）、R3-M4（已入账计件 / 卸柜行更正工时）、R3-M5（超出部分按 SFN 拆分），
以及工资线第三轮没做完的三件事：每小时任务里登记「工时缺失」提醒、员工月结算和 SFN 报表按工资条的方式算保底和超出部分。

外部复核者第三轮复查（R3-M1）：同一个柜录了两条柜记录、同一个工人在两条上，拆出的两行都入账了；工资闸门因为「两条没驳回的柜记录」
把两行都挡住，免得一个柜发两次，可是先发保底给两行各发了一次保底（一个 2 小时的柜发了 2 × 27.80）。两条重叠的计件行也一样。
每条测试在 HEAD 33382e9 上都不通过（对照测试另外写明），修正后通过。"""
import json
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select

from backend.models.audit_log import AuditLog
from backend.models.container import ContainerRecord
from backend.models.employee import Employee
from backend.models.message import SystemMessage
from backend.models.pay_gate import PayItem
from backend.models.settlement import EmployeeSettlement
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.models.verification import VerificationCase
from backend.models.warehouse import Warehouse
from backend.routers import finance as F
from backend.services import pay_gate
from backend.services import payroll_cycle as P
from backend.services.sfn import split_bonus
from backend.tests.test_p0r3_floor_pay import DAY, MILOG, NOV, PERIOD, _Base

ROOT = Path(__file__).resolve().parents[2]
SUNDAY = date(2026, 10, 4)


class _Lane(_Base):
    def container_row(self, cno, start="10:00", end="12:00", share=20.0, emp=None):
        emp = emp or self.emp
        self.n += 1
        t = Timesheet(ts_no=f"C{self.n}", employee_id=emp.id, emp_no=emp.emp_no, emp_name=emp.name, work_date=DAY,
                      warehouse_code="W1", start_time=start, end_time=end, hours=2.0, base_rate=share,
                      settlement_type="container", container_no=cno, amount_hourly=share, amount_total=share,
                      approval_status="booked", source_type="own", load_type="unload")
        self.db.add(t)
        self.db.commit()
        return t

    def record(self, cno, workers, pay=20.0, status="wh_approved"):
        self.n += 1
        r = ContainerRecord(cn_no=f"CN{self.n}", container_no=cno, work_date=DAY, warehouse_code="W1", load_type="unload",
                            group_size=len(workers), worker_ids=json.dumps(workers), start_time="10:00", end_time="12:00",
                            group_pay=pay, approval_status=status, is_split_to_timesheet=True)
        self.db.add(r)
        self.db.commit()
        return r

    def times(self, t, start, end, hours):
        t.start_time, t.end_time, t.hours = start, end, hours
        if (t.settlement_type or "hourly") == "hourly":
            t.amount_hourly = t.amount_total = round(hours * 15.0, 2)
        self.db.commit()
        return t

    def floors(self, period=PERIOD):
        return [(p["ts_no"], p["hours"], p["amount"]) for p in P.pay_parts(self.db, period)["floor"]]

    def sunday_piece(self, pieces, emp=None, bonus_rate=0.5):
        t = self.piece(day=SUNDAY, pieces=pieces, rate=0.5, emp=emp)
        t.amount_bonus = round(float(t.amount_piece) * bonus_rate, 2)
        t.amount_total = round(float(t.amount_piece) + t.amount_bonus, 2)
        self.db.commit()
        return t


# ── R3-M1 ─────────────────────────────────────────────────────────────────────
class OneFloorPerWorkTests(_Lane):
    def test_a_container_recorded_twice_pays_one_floor_and_lists_the_duplicate(self):
        """E1 on both approved records of container CN-1, both split rows booked: one 2-hour floor (27.80), not two."""
        self.record("CN-1", [self.emp.id])
        self.record("CN-1", [self.emp.id])
        ta = self.container_row("CN-1")
        tb = self.container_row("cn-1 ")                 # the same container, spelt differently
        self.assertEqual(self.floors(), [(ta.ts_no, 2.0, round(2 * MILOG, 2))])
        dup = P.pay_parts(self.db, PERIOD)["floor_duplicates"]
        self.assertEqual([(d["id"], d["duplicate_of"]) for d in dup], [(tb.id, ta.ts_no)])
        self.assertEqual(dup[0]["reason"], f"与 {ta.ts_no} 是同一份活，保底只发一次")
        out = F.generate_payslips(PERIOD, self.fin, self.db)
        self.assertEqual(self.slip().gross, round(2 * MILOG, 2))
        self.assertEqual([d["id"] for d in out["floor_duplicates"]], [tb.id])
        gate = F.payroll_pay_gate(PERIOD, self.fin, self.db)
        self.assertEqual([d["id"] for d in gate["floor_duplicates"]], [tb.id])
        self.assertEqual({r["id"]: r["floor_duplicate_of"] for r in gate["quantity_pending"]}, {ta.id: None, tb.id: ta.ts_no})
        self.assertEqual(F.payroll_overview(PERIOD, self.fin, self.db)["floor_duplicates_count"], 1)

    def test_rejecting_the_extra_record_later_never_pays_a_second_floor(self):
        self.record("CN-1", [self.emp.id])
        b = self.record("CN-1", [self.emp.id])
        ta, tb = self.container_row("CN-1"), self.container_row("CN-1")
        F.generate_payslips(PERIOD, self.fin, self.db)
        self.close(PERIOD)
        paid = [(ta.id, "floor", round(2 * MILOG, 2))]
        self.assertEqual([(c.timesheet_id, c.part, c.amount) for c in self.db.scalars(select(PayItem)).all()], paid)
        b.approval_status = "rejected"                   # both rows are still held (40 € against a 20 € share)
        self.db.commit()
        F.generate_payslips(NOV, self.fin, self.db)
        self.assertIsNone(self.slip(NOV))                # nothing more for November: tb is the same container as ta
        self.assertEqual([d["id"] for d in P.pay_parts(self.db, NOV)["floor_duplicates"]], [tb.id])
        self.assertEqual([(c.timesheet_id, c.part, c.amount) for c in self.db.scalars(select(PayItem)).all()], paid)

    def test_two_overlapping_piece_rows_pay_the_floor_for_eight_hours_not_sixteen(self):
        a, b = self.piece(pieces=400), self.piece(pieces=300)    # both 08:00–16:00, no job records: both held
        self.assertEqual(self.floors(), [(a.ts_no, 8.0, round(8 * MILOG, 2))])
        self.assertEqual([d["duplicate_of"] for d in P.pay_parts(self.db, PERIOD)["floor_duplicates"]], [a.ts_no])
        F.generate_payslips(PERIOD, self.fin, self.db)
        self.assertEqual(self.slip().gross, round(8 * MILOG, 2))

    def test_two_rows_without_times_are_taken_to_be_the_same_hours(self):
        a, b = self.piece(pieces=400), self.piece(pieces=300)
        for t in (a, b):
            t.start_time = t.end_time = None              # 8 h each, no clock times to tell them apart
        self.db.commit()
        self.assertEqual(self.floors(), [(a.ts_no, 8.0, round(8 * MILOG, 2))])

    def test_time_already_paid_that_day_is_not_floored_again(self):
        self.times(self.ts(DAY), "08:00", "12:00", 4.0)          # an hourly row, payable: 4 h paid
        t = self.piece()                                          # 08:00–16:00, held
        parts = P.pay_parts(self.db, PERIOD)["floor"]
        self.assertEqual([(p["id"], p["hours"], p["amount"]) for p in parts], [(t.id, 4.0, round(4 * MILOG, 2))])
        self.assertIn("没有重叠的 4 h", parts[0]["overlap"])

    def test_control_time_of_the_day_that_does_not_overlap_keeps_its_whole_floor(self):
        """Control (passes on HEAD too): an hourly row 06–10 and a piece row 12–16 are different hours."""
        self.times(self.ts(DAY), "06:00", "10:00", 4.0)
        t = self.times(self.piece(), "12:00", "16:00", 4.0)
        self.assertEqual(self.floors(), [(t.ts_no, 4.0, round(4 * MILOG, 2))])


# ── R3-M5 ─────────────────────────────────────────────────────────────────────
class ExcessSfnSplitTests(_Lane):
    def setUp(self):
        super().setUp()
        self.settings.update(lodas_la_sfn_free="310", lodas_la_sfn_sv="320")

    def test_the_surcharge_in_an_excess_keeps_its_sfn_split_on_payslip_lodas_and_csv(self):
        t = self.sunday_piece(400)                        # € 200 pieces + € 100 Sunday surcharge
        part = split_bonus(t)
        self.assertGreater(part["tax_free"], 0)
        F.generate_payslips(PERIOD, self.fin, self.db)
        self.close(PERIOD)                                # floor 8 h × 13.90 = 111.20
        self.confirm_source(t)
        F.payroll_cutoff_confirm(NOV, None, self.fin, self.db)
        F.generate_payslips(NOV, self.fin, self.db)
        excess = {e["label"].split(": ", 1)[-1]: e for e in self.earn(NOV) if e.get("part") == "excess"}
        self.assertEqual(excess["Mehrbetrag Stück-/Containerlohn W1 (Menge bestätigt, über dem Sockellohn)"]["amount"], 88.8)
        sfn = excess["SFN-Zuschläge § 3b EStG (steuerfrei)"]
        self.assertEqual((sfn["amount"], sfn["tax_free"], sfn["sv_free"]), (part["tax_free"], part["tax_free"], part["sv_free"]))
        if part["taxable"]:
            self.assertEqual(excess["Schichtzulage (steuerpflichtig)"]["amount"], part["taxable"])
        self.assertEqual(self.slip(NOV).gross, 188.8)     # 111.20 + 188.80 = the row's € 300, nothing twice
        rows, _ = F._payroll_rows(self.db, NOV)
        r = rows[0]
        self.assertEqual((r["excess"], r["sfn_free"], r["sfn_sv"], r["bonus"]),
                         (88.8, part["sv_free"], round(part["tax_free"] - part["sv_free"], 2), part["taxable"]))
        self.assertEqual(r["gross_total"], 188.8)
        lodas = self.lodas(NOV)
        self.assertIn("10;01/11/2026;101;200;4;88,80;W1;", lodas)
        self.assertIn(f"10;01/11/2026;101;310;4;{part['sv_free']:.2f}".replace(".", ","), lodas)
        self.assertNotIn("188,80", lodas)
        before = lodas
        self.close(NOV)
        self.assertEqual(self.lodas(NOV).split("\r\n")[12:], before.split("\r\n")[12:])   # a closed month re-exports the same

    def test_a_surcharge_on_a_piece_total_below_the_floor_is_paid_on_top_like_a_fully_paid_row(self):
        b = Employee(emp_no="E2", name="Bert", hourly_rate=15, status="active", source_type="own", datev_pnr="102",
                     primary_warehouse="W1")
        self.db.add(b)
        self.db.commit()
        late = self.sunday_piece(10)                      # € 5 pieces + € 2.50 surcharge, confirmed after the floor
        full = self.sunday_piece(10, emp=b)               # the same row, confirmed before its first payroll
        self.confirm_source(full)
        F.payroll_cutoff_confirm(PERIOD, None, self.fin, self.db)
        F.generate_payslips(PERIOD, self.fin, self.db)
        fully_paid = self.slip(PERIOD, b).gross           # 5 + 2.50 + MiLoG difference 106.20 = 113.70
        self.assertEqual(fully_paid, 113.7)
        self.close(PERIOD)
        self.confirm_source(late)
        F.payroll_cutoff_confirm(NOV, None, self.fin, self.db)
        F.generate_payslips(NOV, self.fin, self.db)
        self.assertEqual(round(self.slip(PERIOD).gross + self.slip(NOV).gross, 2), fully_paid)
        self.assertEqual([(p["id"], p["amount"], p["piece"]) for p in self.parts(NOV)["excess"]], [(late.id, 2.5, 0.0)])


# ── the employee settlement and the SFN report count floor and excess as the payslip does ─────────────────────────────
class OtherReportsTests(_Lane):
    def settlement(self, period=PERIOD):
        from backend.routers.settlements import generate_employee_settlements
        generate_employee_settlements(period, True, self.fin, self.db)
        return self.db.scalars(select(EmployeeSettlement).where(EmployeeSettlement.period == period,
                                                                EmployeeSettlement.employee_id == self.emp.id)).all()

    def test_the_monthly_settlement_counts_a_paid_floor_and_then_floor_plus_excess(self):
        t = self.piece(pieces=10)                         # € 5, below the floor of € 111.20
        F.generate_payslips(PERIOD, self.fin, self.db)
        self.close(PERIOD)
        rows = self.settlement()
        self.assertEqual([(r.gross_pay, r.base_pay, r.total_hours, r.total_pieces) for r in rows], [(111.2, 111.2, 8.0, 0)])
        self.confirm_source(t)
        F.payroll_cutoff_confirm(NOV, None, self.fin, self.db)
        F.generate_payslips(NOV, self.fin, self.db)
        self.close(NOV)
        rows = self.settlement()                          # the October work, now settled: floor 111.20 + excess 0
        self.assertEqual([(r.gross_pay, r.base_pay, r.total_hours, r.total_pieces) for r in rows], [(111.2, 111.2, 8.0, 10)])

    def test_the_sfn_report_counts_a_surcharge_when_the_payslip_pays_it(self):
        self.settings.update(lodas_la_sfn_free="310", lodas_la_sfn_sv="320")
        t = self.sunday_piece(400)
        F.generate_payslips(PERIOD, self.fin, self.db)
        self.slip().status = "issued"                     # the October payslip carries the floor
        self.db.commit()
        self.confirm_source(t)
        F.payroll_cutoff_confirm(PERIOD, None, self.fin, self.db)   # confirmed after the payslip was issued
        self.assertEqual(F.sfn_report(PERIOD, 0.21, 0.21, 0.15, self.fin, self.db)["total"]["bonus"], 0.0)
        self.close(PERIOD)
        F.generate_payslips(NOV, self.fin, self.db)       # November pays the excess with its surcharge
        rep = F.sfn_report(NOV, 0.21, 0.21, 0.15, self.fin, self.db)
        self.assertEqual((rep["total"]["bonus"], rep["total"]["tax_free"]), (100.0, split_bonus(t)["tax_free"]))


# ── the hourly job sends the 工时缺失 reminder ─────────────────────────────────────────────────────────────────────────
class SchedulerTests(_Lane):
    def test_the_hourly_hr_job_runs_the_missing_hours_reminder(self):
        import os
        from backend.services import terminations
        quiet = {k: v for k, v in os.environ.items() if k not in ("TSA_URL", "ANCHOR_EMAIL_TO")}   # no outside calls
        with mock.patch.dict(os.environ, quiet, clear=True), \
                mock.patch.object(pay_gate, "remind_missing_hours", return_value=0) as remind:
            terminations._run_due_jobs(self.db)
        remind.assert_called_once_with(self.db)


# ── R3-M4 ─────────────────────────────────────────────────────────────────────
class CorrectBookedHoursTests(_Lane):
    def setUp(self):
        super().setUp()
        self.db.add(Warehouse(code="W1", name="Lager 1"))
        self.hr = User(username="hr1", password_hash="x", display_name="HR", role="hr")
        self.lead = User(username="lead", password_hash="x", display_name="Lead", role="warehouse_manager",
                         bound_warehouse="W1")
        self.db.add_all([self.hr, self.lead])
        self.db.commit()
        self.t = self.piece()
        self.t.hours, self.t.start_time, self.t.end_time = 0.0, None, None
        self.db.commit()
        from backend.services.verification_cases import ensure_timesheet_verification_cases
        ensure_timesheet_verification_cases(self.db, self.t)
        self.db.commit()

    def fix(self, user=None, t=None, **kw):
        from backend.routers import timesheets as T
        body = {"start_time": "08:00", "end_time": "16:00", "break_minutes": 30, "reason": "和本人核对了打卡记录", **kw}
        return T.correct_booked_hours((t or self.t).id, T.HoursCorrectionIn(**body), user or self.hr, self.db)

    def test_hr_enters_the_hours_of_a_missing_hours_row_and_the_floor_follows(self):
        amount, pieces = float(self.t.amount_total), self.t.pieces
        self.assertEqual([r["id"] for r in P.pay_parts(self.db, PERIOD)["missing_hours"]], [self.t.id])
        out = self.fix()
        self.assertEqual((out.hours, out.start_time, out.end_time, out.break_minutes), (7.5, "08:00", "16:00", 30))
        self.assertEqual((float(out.amount_total), out.pieces, out.approval_status), (amount, pieces, "booked"))
        self.assertEqual(P.pay_parts(self.db, PERIOD)["missing_hours"], [])
        self.assertEqual(self.floors(), [(self.t.ts_no, 7.5, round(7.5 * MILOG, 2))])
        log = self.db.scalar(select(AuditLog).where(AuditLog.action == "timesheet_hours_correction"))
        self.assertIn("和本人核对了打卡记录", log.detail)
        self.assertIn("件数和金额不变", log.detail)
        # a new revision of the time case: the worker can confirm or dispute the corrected time; the piece case stays
        cases = self.db.scalars(select(VerificationCase).where(VerificationCase.reference_id == self.t.id)
                                .order_by(VerificationCase.kind, VerificationCase.revision_no)).all()
        self.assertEqual([(c.kind, c.revision_no) for c in cases], [("piece", 1), ("time", 1), ("time", 2)])
        self.assertEqual((cases[-1].worker_status, cases[-1].source_snapshot["reported_hours"]), ("pending", 7.5))

    def test_the_site_lead_may_correct_too(self):
        self.assertEqual(self.fix(self.lead).hours, 7.5)

    def test_a_correction_on_the_night_of_a_clock_change_counts_the_time_that_passed(self):
        self.t.work_date = date(2027, 3, 27)            # the clocks go forward on Sunday 28 March at 02:00: 22:00 → 06:00 is 7 hours
        self.db.commit()
        out = self.fix(start_time="22:00", end_time="06:00", break_minutes=30)
        self.assertEqual((out.hours, out.start_time, out.end_time), (6.5, "22:00", "06:00"))

    def test_refused_without_a_reason_for_other_roles_for_ones_own_row_and_once_paid(self):
        from backend.routers import timesheets as T
        with self.assertRaises(ValidationError):
            T.HoursCorrectionIn(start_time="08:00", end_time="16:00", reason="")
        with self.assertRaises(HTTPException) as cm:
            self.fix(self.fin)
        self.assertEqual(cm.exception.status_code, 403)
        self.emp.user_id = self.hr.id                    # HR's own row: four eyes
        self.db.commit()
        with self.assertRaises(HTTPException) as cm:
            self.fix()
        self.assertEqual(cm.exception.status_code, 403)
        self.emp.user_id = None
        self.db.commit()
        hourly = self.ts(date(2026, 10, 8))
        with self.assertRaises(HTTPException) as cm:
            self.fix(t=hourly)
        self.assertEqual(cm.exception.status_code, 409)
        self.fix()                                        # 7.5 h: the floor is paid by the October close
        F.generate_payslips(PERIOD, self.fin, self.db)
        self.close(PERIOD)
        with self.assertRaises(HTTPException) as cm:
            self.fix(end_time="17:00")
        self.assertEqual(cm.exception.status_code, 409)
        self.assertIn("已经发过工资", cm.exception.detail)
        self.assertEqual(self.db.get(Timesheet, self.t.id).hours, 7.5)

    def test_the_missing_hours_texts_point_to_the_correction(self):
        self.assertIn("更正工时", P.pay_parts(self.db, PERIOD)["missing_hours"][0]["reason"])
        pay_gate.remind_missing_hours(self.db, period=PERIOD)
        body = self.db.scalar(select(SystemMessage.body).where(SystemMessage.recipient_role == "hr"))
        self.assertIn("「更正工时」", body)
        self.assertIn("更正工时", F.payroll_pay_gate(PERIOD, self.fin, self.db)["correct_hours_action"])


class PagesTests(unittest.TestCase):
    def test_payroll_month_and_timesheets_show_the_new_actions_and_keep_their_flow_blocks(self):
        payroll = (ROOT / "frontend" / "src" / "pages" / "PayrollMonth.jsx").read_text(encoding="utf-8")
        for text_ in ("floor_duplicates", "同一份活只发一次保底", "更正工时", "/timesheets", "<ProcessGuide"):
            self.assertIn(text_, payroll)
        sheets = (ROOT / "frontend" / "src" / "pages" / "Timesheets.jsx").read_text(encoding="utf-8")
        for text_ in ("/correct-hours", "更正工时", "更正原因", "<ProcessGuide"):
            self.assertIn(text_, sheets)


if __name__ == "__main__":
    unittest.main()
