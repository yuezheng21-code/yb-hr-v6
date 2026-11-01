"""SLA 月报: KPIs from jobs / operation logs / clockings against the work package targets, PDF and Markdown renderings,
one-click send to the customer recorded in the outbox (SMTP mocked), the overview's sent flag, and the idempotent
monthly reminder to operations. The month under test (May 2026) is fixed, so the numbers never depend on the clock."""
import json
import unittest
from datetime import date, datetime, timedelta
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.clock import ClockEvent
from backend.models.domain import CustomerContract, CustomerWarehouseLink, WorkPackage
from backend.models.employee import Employee
from backend.models.finance import Customer
from backend.models.mail import OutboundMail
from backend.models.message import SystemMessage
from backend.models.operation import OperationLog, QualityEvent
from backend.models.personnel import FileBlob
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.models.work_job import LiveIssue, WorkJob, WorkSession
from backend.routers import mail as R
from backend.routers import sla as SLA
from backend.services import mail_service as M
from backend.services import settings_store
from backend.services import sla_report as S

YEAR, MONTH = 2026, 5


class SlaReportTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        db = self.db = sessionmaker(bind=self.engine)()
        self.admin = User(username="adm", password_hash="x", display_name="行政", role="admin")
        # operations director: sees every site (mgr / wh are warehouse-scoped and would need a binding)
        self.mgr = User(username="ops", password_hash="x", display_name="运营总监", role="operations_director")
        self.worker = User(username="w", password_hash="x", display_name="W", role="worker")
        db.add_all([self.admin, self.mgr, self.worker, Warehouse(code="W1", name="Essen", status="active"),
                    Warehouse(code="W2", name="Köln", status="active")])
        db.flush()
        self.customer = Customer(name="Amazon EU", address="Lagerweg 1", country="DE", email="ops@amazon.example", contact="Frau Müller", is_active=True)
        db.add(self.customer)
        db.flush()
        db.add(CustomerWarehouseLink(customer_id=self.customer.id, warehouse_code="W1"))
        contract = CustomerContract(contract_no="C-2026-01", customer_id=self.customer.id, title="Amazon Essen", delivery_model="werkvertrag",
                                    effective_from=date(2026, 1, 1), status="active")
        db.add(contract)
        db.flush()
        self.package = WorkPackage(package_no="ESS-IN-2026", customer_contract_id=contract.id, customer_id=self.customer.id, warehouse_code="W1",
                                   name="Inbound Essen", delivery_model="werkvertrag", effective_from=date(2026, 1, 1), status="active",
                                   sla_on_time_target=0.95, sla_error_target=0.005, min_monthly_volume=1000, min_volume_unit="箱",
                                   cancel_notice_days=1, cancel_fee_pct=50)
        self.emp = Employee(emp_no="E1", name="Ann", status="active", source_type="own", primary_warehouse="W1")
        db.add_all([self.package, self.emp])
        db.flush()
        # three finished jobs: two within the 120-minute limit, one 60 minutes late (started 08:00 UTC)
        for i, (day, minutes, qty) in enumerate(((4, 90, 400), (5, 100, 300), (6, 180, 300)), start=1):
            started = datetime(YEAR, MONTH, day, 8, 0)
            job = WorkJob(job_no=f"J{i}", warehouse_code="W1", client="Amazon", title=f"卸柜 {i}", reference_no=f"MSKU{i}", status="done",
                          sla_minutes=120, done_qty=qty, unit="箱", started_at=started, finished_at=started + timedelta(minutes=minutes))
            db.add(job)
            db.flush()
            db.add(WorkSession(job_id=job.id, employee_id=self.emp.id, started_at=started, ended_at=started + timedelta(minutes=minutes), end_kind="finish"))
        # operation records: 1000 units, 10 wrong → error rate 1 % (target 0.5 %)
        db.add_all([OperationLog(op_no="OP1", employee_id=self.emp.id, work_date=date(YEAR, MONTH, 4), warehouse_code="W1", client="Amazon", qty=600, error_qty=4, status="confirmed"),
                    OperationLog(op_no="OP2", employee_id=self.emp.id, work_date=date(YEAR, MONTH, 6), warehouse_code="W1", client="Amazon", qty=400, error_qty=6, status="confirmed"),
                    OperationLog(op_no="OP3", employee_id=self.emp.id, work_date=date(YEAR, MONTH, 6), warehouse_code="W1", client="Amazon", qty=999, error_qty=99, status="rejected")])
        # one 8-hour attendance on the 4th (10:00–18:00 Berlin), a problem and a quality event in the month
        db.add_all([ClockEvent(employee_id=self.emp.id, emp_name="Ann", work_date=date(YEAR, MONTH, 4), clock_type="in", clock_time="10:00:00", warehouse_code="W1"),
                    ClockEvent(employee_id=self.emp.id, emp_name="Ann", work_date=date(YEAR, MONTH, 4), clock_type="out", clock_time="18:00:00", warehouse_code="W1"),
                    LiveIssue(key="job_overdue:3", category="job_overdue", severity="bad", warehouse_code="W1", title="任务超时", status="resolved",
                              first_seen=datetime(YEAR, MONTH, 6, 10, 30), last_seen=datetime(YEAR, MONTH, 6, 11, 0)),
                    QualityEvent(employee_id=self.emp.id, emp_name="Ann", event_date=date(YEAR, MONTH, 6), warehouse_code="W1", client="Amazon",
                                 event_type="damage", severity="minor", qty=2, deduction=12.5)])
        db.commit()
        self.acc = R.create_account(R.AccountIn(name="运营邮箱", address="ops@yuanbo.example", owner_dept="ops", smtp_host="smtp.example.com",
                                                 username="ops@yuanbo.example", password="s3cret", is_default=True), self.admin, self.db)

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_build_measures_kpis_against_package_targets(self):
        r = S.build(self.db, YEAR, MONTH, "W1")
        k = r["kpis"]
        self.assertEqual((r["period"], r["warehouse"]["code"], r["customer"]["name"], r["customer"]["email"]), ("2026-05", "W1", "Amazon EU", "ops@amazon.example"))
        self.assertEqual((r["package"]["package_no"], r["package"]["sla_on_time_target"], r["package"]["min_monthly_volume"]), ("ESS-IN-2026", 0.95, 1000.0))
        self.assertEqual((k["jobs_done"], k["with_limit"], k["on_time"], k["on_time_rate"], k["on_time_state"]), (3, 3, 2, 0.667, "bad"))
        self.assertEqual((k["op_qty"], k["error_qty"], k["error_rate"], k["error_state"]), (1000.0, 10.0, 0.01, "bad"))  # rejected record ignored
        self.assertEqual((k["qty"], k["volume_state"]), (1000.0, "ok"))
        self.assertAlmostEqual(k["job_hours"], 6.2, places=1)   # 90 + 100 + 180 minutes
        self.assertAlmostEqual(k["clock_hours"], 8.0, places=1)
        self.assertEqual((k["issues"]["total"], k["issues"]["by_category"][0]["label"], k["quality_events"]["count"], k["quality_events"]["deductions"]), (1, "任务超时", 1, 12.5))
        self.assertEqual([j["job_no"] for j in k["late_jobs"]], ["J3"])
        self.assertEqual((r["met"], r["unmet_count"], r["has_data"]), (False, 2, True))
        self.assertEqual([d["day"] for d in r["days"]], ["2026-05-04", "2026-05-05", "2026-05-06"])
        self.assertEqual(r["days"][0]["on_time_rate"], 1.0)
        self.assertEqual(r["days"][2]["error_qty"], 6.0)
        # a client filter keeps the same customer; an unknown client has no data and no verdict
        self.assertEqual(S.build(self.db, YEAR, MONTH, "W1", "amazon")["kpis"]["jobs_done"], 3)
        empty = S.build(self.db, YEAR, MONTH, "W1", "TEMU")
        self.assertEqual((empty["kpis"]["jobs_done"], empty["has_data"], empty["met"]), (0, False, None))
        # without targets the verdict says so instead of guessing
        self.package.sla_on_time_target = self.package.sla_error_target = None
        self.db.commit()
        self.assertEqual(S.build(self.db, YEAR, MONTH, "W1")["kpis"]["on_time_state"], "none")

    def test_markdown_and_pdf_renderings(self):
        r = S.build(self.db, YEAR, MONTH, "W1")
        md = S.to_markdown(r)
        self.assertIn("# SLA-Report / Leistungsnachweis 2026-05", md)
        self.assertIn("66,7 %", md)
        self.assertIn("未达标", md)
        self.assertIn("Automatisch erstellt", md)
        pdf = S.to_pdf(r)
        self.assertTrue(pdf.startswith(b"%PDF"))
        self.assertGreater(len(pdf), 2000)

    def test_router_scope_and_period_guard(self):
        with self.assertRaises(HTTPException):
            SLA.report(YEAR, MONTH, "W1", None, self.worker, self.db)
        with self.assertRaises(HTTPException):
            SLA.report(YEAR, MONTH, "NOPE", None, self.mgr, self.db)
        with self.assertRaises(HTTPException):
            SLA.report(2999, 1, "W1", None, self.mgr, self.db)
        r = SLA.report(YEAR, MONTH, "W1", "Amazon", self.mgr, self.db)
        self.assertIsNone(r["sent"])
        self.assertIn("SLA-Report", r["markdown"])
        resp = SLA.report_pdf(YEAR, MONTH, "W1", None, False, self.mgr, self.db)
        self.assertTrue(resp.body.startswith(b"%PDF"))
        self.assertIn("SLA_Report_2026-05_W1.pdf", resp.headers["content-disposition"])
        meta = SLA.meta(self.mgr, self.db)
        self.assertEqual(([w["code"] for w in meta["warehouses"]], meta["clients"], meta["can_send"], len(meta["accounts"])), (["W1", "W2"], ["Amazon"], True, 1))

    def test_send_to_customer_records_outbox_and_overview_marks_sent(self):
        ov = S.overview(self.db, YEAR, MONTH)
        row = next(r for r in ov["rows"] if r["warehouse_code"] == "W1")
        self.assertEqual((ov["warehouses"], ov["unmet"], ov["sent"], row["client"], row["met"], row["sent"]), (2, 1, 0, "Amazon", False, False))
        self.assertEqual(next(r for r in ov["rows"] if r["warehouse_code"] == "W2")["has_data"], False)
        with mock.patch.object(M, "smtp_send") as smtp:
            out = SLA.send_report(SLA.SendReportIn(year=YEAR, month=MONTH, warehouse_code="W1", client="Amazon", note="复盘会 15 分钟，下周二 10:00。"), self.mgr, self.db)
        self.assertEqual((out["status"], out["to"], out["related_type"], out["related_id"], out["related_label"]), ("sent", "ops@amazon.example", "customer", self.customer.id, "Amazon EU"))
        self.assertIn("SLA-Report 2026-05 · W1 Essen · Amazon EU", out["subject"])
        self.assertIn("复盘会", out["body"])
        msg = smtp.call_args.args[1]
        self.assertEqual([p.get_filename() for p in msg.iter_attachments()], ["SLA_Report_2026-05_W1_Amazon.pdf"])
        row_db = self.db.scalar(select(OutboundMail))
        blob = self.db.get(FileBlob, json.loads(row_db.attachments_json)[0]["file_id"])
        self.assertTrue(blob.data.startswith(b"%PDF"))
        self.assertEqual(blob.content_type, "application/pdf")
        ov = S.overview(self.db, YEAR, MONTH)
        self.assertEqual((ov["sent"], next(r for r in ov["rows"] if r["warehouse_code"] == "W1")["sent"]), (1, True))
        self.assertEqual(SLA.report(YEAR, MONTH, "W1", "Amazon", self.mgr, self.db)["sent"]["to"], "ops@amazon.example")
        # explicit recipients override the customer's address; a worker may not send; W2 has no customer
        with mock.patch.object(M, "smtp_send"):
            out = SLA.send_report(SLA.SendReportIn(year=YEAR, month=MONTH, warehouse_code="W1", to=["chef@amazon.example"]), self.mgr, self.db)
        self.assertEqual(out["to"], "chef@amazon.example")
        with self.assertRaises(HTTPException):
            SLA.send_report(SLA.SendReportIn(year=YEAR, month=MONTH, warehouse_code="W1"), self.worker, self.db)
        with self.assertRaises(HTTPException):
            SLA.send_report(SLA.SendReportIn(year=YEAR, month=MONTH, warehouse_code="W2"), self.mgr, self.db)

    def test_monthly_notice_once_per_period_and_respects_setting(self):
        self.assertEqual(S.monthly_notice(self.db, today=date(2026, 6, 1)), 0)   # not before the 2nd
        self.assertEqual(S.monthly_notice(self.db, today=date(2026, 6, 2)), 2)   # mgr + operations_director
        rows = self.db.scalars(select(SystemMessage)).all()
        self.assertEqual(sorted(m.recipient_role for m in rows), ["mgr", "operations_director"])
        self.assertIn("上月 SLA 月报已可生成：2 个仓库，1 个未达标 → 运营 › SLA 月报", rows[0].body)
        self.assertEqual(rows[0].priority, "high")
        self.assertEqual(S.monthly_notice(self.db, today=date(2026, 6, 15)), 0)  # same month: nothing twice
        self.assertEqual(len(self.db.scalars(select(SystemMessage)).all()), 2)
        with mock.patch.object(settings_store, "get", return_value=False):
            self.assertEqual(S.monthly_notice(self.db, today=date(2026, 7, 2)), 0)
        self.assertEqual(S.monthly_notice(self.db, today=date(2026, 7, 2)), 2)   # next month: a new notice

    def _job(self, job_no: str, warehouse: str, client, day: int, minutes: int, sla: int = None) -> WorkJob:
        started = datetime(YEAR, MONTH, day, 8, 0)
        job = WorkJob(job_no=job_no, warehouse_code=warehouse, client=client, title=f"任务 {job_no}", status="done", sla_minutes=sla,
                      done_qty=50, unit="箱", started_at=started, finished_at=started + timedelta(minutes=minutes))
        self.db.add(job)
        return job

    def _second_customer(self) -> Customer:
        """TEMU Europe also works at W1: linked, its own work package with targets, one job 140 minutes late — plus a job
        nobody labelled with a client. Two customers at one site: the whole-site report belongs to neither of them."""
        temu = Customer(name="TEMU Europe", address="Hafenstr. 2", country="DE", email="sla@temu.example", is_active=True)
        self.db.add(temu)
        self.db.flush()
        self.db.add(CustomerWarehouseLink(customer_id=temu.id, warehouse_code="W1"))
        contract = CustomerContract(contract_no="C-2026-02", customer_id=temu.id, title="TEMU Essen", delivery_model="werkvertrag",
                                    effective_from=date(2026, 2, 1), status="active")
        self.db.add(contract)
        self.db.flush()
        self.db.add(WorkPackage(package_no="ESS-OUT-2026", customer_contract_id=contract.id, customer_id=temu.id, warehouse_code="W1",
                                name="Outbound Essen", delivery_model="werkvertrag", effective_from=date(2026, 2, 1), status="active",
                                sla_on_time_target=0.9, sla_error_target=0.01))
        self._job("T1", "W1", "TEMU", 7, 200, sla=60)
        self._job("U1", "W1", None, 8, 30)
        self.db.commit()
        return temu

    def test_multi_customer_site_never_guesses_customer_or_sent_flag(self):
        temu = self._second_customer()
        # whole site, unlabelled jobs or a client nobody knows: no customer and no package — never the "newest" one
        for client in (None, "", "Zalando", "AMZ"):
            r = S.build(self.db, YEAR, MONTH, "W1", client)
            self.assertIsNone(r["customer"], client)
            self.assertIsNone(r["package"]["id"], client)
        self.assertEqual([j["job_no"] for j in S.build(self.db, YEAR, MONTH, "W1")["kpis"]["late_jobs"]], ["T1", "J3"])   # both customers' jobs
        self.assertEqual(S.build(self.db, YEAR, MONTH, "W1", "Amazon")["customer"]["name"], "Amazon EU")
        r = S.build(self.db, YEAR, MONTH, "W1", "temu")
        self.assertEqual((r["customer"]["email"], r["package"]["package_no"], [j["job_no"] for j in r["kpis"]["late_jobs"]]), ("sla@temu.example", "ESS-OUT-2026", ["T1"]))
        # ... so 发给甲方 refuses until a client is picked instead of mailing the whole site's figures to one of them
        for client in (None, "__none__", "Zalando"):
            with mock.patch.object(M, "smtp_send") as smtp, self.assertRaises(HTTPException) as cm:
                SLA.send_report(SLA.SendReportIn(year=YEAR, month=MONTH, warehouse_code="W1", client=client), self.mgr, self.db)
            self.assertEqual(cm.exception.status_code, 400, client)
            smtp.assert_not_called()
        self.assertEqual(self.db.scalars(select(OutboundMail)).all(), [])
        # only Amazon's report goes out, plus an unrelated "SLA" mail to TEMU: TEMU's row and report stay 未发
        with mock.patch.object(M, "smtp_send"):
            out = SLA.send_report(SLA.SendReportIn(year=YEAR, month=MONTH, warehouse_code="W1", client="Amazon"), self.mgr, self.db)
            R.send(R.SendIn(account_id=self.acc["id"], to=["sla@temu.example"], subject="SLA Rückfrage 2026-05 · W1 Essen", body="Frage …",
                            related_type="customer", related_id=temu.id, related_label="TEMU Europe"), self.mgr, self.db)
        self.assertEqual((out["status"], out["to"], out["related_id"]), ("sent", "ops@amazon.example", self.customer.id))
        rows = {r["client"]: r for r in S.overview(self.db, YEAR, MONTH)["rows"] if r["warehouse_code"] == "W1"}
        self.assertEqual(sorted(rows), ["", "Amazon", "TEMU"])
        self.assertEqual((rows["Amazon"]["sent"], rows["TEMU"]["sent"], rows[""]["sent"]), (True, False, False))
        self.assertEqual((rows["Amazon"]["customer"]["name"], rows["TEMU"]["customer"]["name"], rows[""]["customer"]), ("Amazon EU", "TEMU Europe", None))
        self.assertEqual(SLA.report(YEAR, MONTH, "W1", "Amazon", self.mgr, self.db)["sent"]["to"], "ops@amazon.example")
        self.assertIsNone(SLA.report(YEAR, MONTH, "W1", "TEMU", self.mgr, self.db)["sent"])
        self.assertIsNone(S.sent_mail(self.db, S.build(self.db, YEAR, MONTH, "W1")))   # no customer → nothing was ever sent

    def test_download_filename_survives_non_latin1_client(self):
        self._job("P1", "W1", "拼多多", 8, 30)
        self.db.commit()
        pdf = SLA.report_pdf(YEAR, MONTH, "W1", "拼多多", True, self.mgr, self.db)
        self.assertTrue(pdf.body.startswith(b"%PDF"))
        self.assertEqual(pdf.headers["content-disposition"], "inline; filename*=UTF-8''SLA_Report_2026-05_W1_%E6%8B%BC%E5%A4%9A%E5%A4%9A.pdf")
        md = SLA.report_markdown(YEAR, MONTH, "W1", 'Foo "Bar"; x', self.mgr, self.db)
        self.assertEqual(md.headers["content-disposition"], "attachment; filename*=UTF-8''SLA_Report_2026-05_W1_Foo_%22Bar%22%3B_x.md")
        self.assertIn("# SLA-Report / Leistungsnachweis 2026-05", md.body.decode())
        # a plain name stays readable as before
        self.assertEqual(SLA.report_markdown(YEAR, MONTH, "W1", None, self.mgr, self.db).headers["content-disposition"],
                         "attachment; filename*=UTF-8''SLA_Report_2026-05_W1.md")

    def test_meta_lists_clients_only_from_warehouses_in_scope(self):
        self._job("Z1", "W2", "Zalando", 9, 30)
        unbound = User(username="wh0", password_hash="x", display_name="仓管 0", role="wh")                        # no site at all
        koeln = User(username="wh2", password_hash="x", display_name="仓管 2", role="wh", bound_warehouse="W2")
        self.db.add_all([unbound, koeln])
        self.db.commit()
        self.assertEqual(SLA.meta(self.mgr, self.db)["clients"], ["Amazon", "Zalando"])
        m = SLA.meta(koeln, self.db)
        self.assertEqual(([w["code"] for w in m["warehouses"]], m["clients"]), (["W2"], ["Zalando"]))
        m = SLA.meta(unbound, self.db)
        self.assertEqual((m["warehouses"], m["clients"]), ([], []))


if __name__ == "__main__":
    unittest.main()
