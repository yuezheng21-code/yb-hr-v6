"""Regression tests for the finance/settlement review fixes."""
import json
import os
import unittest
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base
from backend.models import *  # noqa: F401,F403 - register FK targets
from backend.models.admin_workspace import AdminBackupRun
from backend.models.customer_project import CustomerProject, CustomerProjectEvent
from backend.models.employee import Employee
from backend.models.finance import Customer, Invoice
from backend.models.management_reporting import ManagementReport, ManagementReportRecipient
from backend.models.operation import OperationLog
from backend.models.settlement import EmployeeSettlement, ProjectSettlement, SupplierSettlement
from backend.models.supplier import Supplier
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.models.verification import VerificationCase
from backend.models.warehouse import Warehouse
from backend.routers import finance, settlements
from backend.routers.customer_projects import _validate_transition
from backend.routers.management_reporting import ManagementReportStatusIn, update_management_report_status
from backend.routers.verifications import _case_dict
from backend.services import backup, backup_jobs, settings_store
from backend.services.ops_ingest import ingest_records

PERIOD = "2026-09"


class DbTestCase(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine, autoflush=False, autocommit=False)()
        self.admin = User(username="adm", password_hash="x", display_name="Admin", role="admin")
        self.db.add(self.admin)
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()


class SettlementGroupingTests(DbTestCase):
    def setUp(self):
        super().setUp()
        db = self.db
        db.add(Warehouse(code="WH1", name="W1"))
        self.sup = Supplier(code="S1", name="Sup1")
        db.add(self.sup)
        db.flush()
        self.sup_a = Employee(emp_no="E0", name="Emp0", source_type="supplier", supplier_id=self.sup.id,
                              primary_warehouse="WH1", biz_line="A")
        self.sup_b = Employee(emp_no="E1", name="Emp1", source_type="supplier", supplier_id=self.sup.id,
                              primary_warehouse="WH1", biz_line="B")
        self.own = Employee(emp_no="O1", name="Own1", source_type="own", primary_warehouse="WH1", biz_line="A")
        db.add_all([self.sup_a, self.sup_b, self.own])
        db.flush()
        self.n = 0

    def _ts(self, emp, settlement_type, amount, warehouse="WH1"):
        self.n += 1
        t = Timesheet(ts_no=f"TS{self.n}", employee_id=emp.id, emp_no=emp.emp_no, emp_name=emp.name,
                      source_type=emp.source_type, supplier_id=emp.supplier_id, biz_line=emp.biz_line,
                      work_date=date(2026, 9, self.n), warehouse_code=warehouse, hours=8,
                      settlement_type=settlement_type, amount_total=amount, amount_hourly=amount,
                      approval_status="booked")
        self.db.add(t)
        self.db.flush()
        kinds = ["time"] + (["piece"] if settlement_type in ("piece", "hourly_kpi", "container") else [])
        for kind in kinds:
            self.db.add(VerificationCase(
                case_no=f"C{t.id}{kind}", reference_type="timesheet", reference_id=t.id, kind=kind, revision_no=1,
                employee_id=emp.id, work_date=t.work_date, warehouse_code=warehouse, source_snapshot={},
                status="closed", worker_status="confirmed", client_status="confirmed", employer_status="confirmed"))
        self.db.commit()
        return t

    def test_supplier_regeneration_keeps_each_biz_line_row_and_refreshes_draft_invoice_amount(self):
        self._ts(self.sup_a, "hourly", 100)
        self._ts(self.sup_b, "hourly", 250)
        settlements.generate_supplier_settlements(period=PERIOD, overwrite=False, user=self.admin, db=self.db)
        settlements.generate_supplier_settlements(period=PERIOD, overwrite=False, user=self.admin, db=self.db)
        rows = {r.biz_line: r for r in self.db.scalars(select(SupplierSettlement)).all()}
        self.assertEqual({k: v.total_amount for k, v in rows.items()}, {"A": 100.0, "B": 250.0})

        self._ts(self.sup_a, "hourly", 50)
        settlements.generate_supplier_settlements(period=PERIOD, overwrite=False, user=self.admin, db=self.db)
        self.db.refresh(rows["A"])
        self.assertEqual((rows["A"].total_amount, rows["A"].invoice_amount), (150.0, 150.0))

        # Worker detail / CSV only cover the statement's own business line.
        workers = finance._supplier_workers(self.db, rows["A"], self.admin)
        self.assertEqual(sum(w["amount"] for w in workers), 150.0)
        self.assertEqual([w["emp_no"] for w in workers], ["E0"])
        csv_body = finance.supplier_statement_csv(rows["B"].id, user=self.admin, db=self.db).body.decode("utf-8")
        self.assertIn("E1", csv_body)
        self.assertNotIn("E0", csv_body)

    def test_employee_regeneration_keeps_settlement_type_rows_apart(self):
        self._ts(self.own, "hourly", 300)
        piece = self._ts(self.own, "piece", 50)
        # 0.1 (实施总计划): pay no longer reads the client's confirmation (the confirmed cases above no longer matter for
        # pay); a piece row needs OUR quantity confirmation instead — here the site manager's.
        from backend.services import pay_gate
        pay_gate.confirm_quantities(self.db, [piece], method="site", by="Site Manager")
        self.db.commit()
        for _ in range(2):
            settlements.generate_employee_settlements(period=PERIOD, overwrite=False, user=self.admin, db=self.db)
        rows = {r.settlement_type: r.gross_pay for r in self.db.scalars(select(EmployeeSettlement)).all()}
        self.assertEqual(rows, {"hourly": 300.0, "piece": 50.0})

    def test_project_settlement_includes_supplier_only_pairs(self):
        self._ts(self.sup_b, "hourly", 250)
        settlements.generate_project_settlements(period=PERIOD, user=self.admin, db=self.db)
        rows = self.db.scalars(select(ProjectSettlement)).all()
        self.assertEqual([(r.warehouse_code, r.biz_line, r.supplier_labor_cost, r.gross_profit) for r in rows],
                         [("WH1", "B", 250.0, -250.0)])


class DatevRevenueAccountTests(DbTestCase):
    def _invoice(self, no, treatment, customer):
        inv = Invoice(kind="invoice", document_type="service_invoice", customer_id=customer.id,
                      customer_name=customer.name, period_from=date(2026, 9, 1), period_to=date(2026, 9, 30),
                      invoice_no=no, issue_date=date(2026, 9, 30), status="issued", net=100, gross=100,
                      tax_treatment=treatment, reverse_charge=treatment == "reverse_charge")
        self.db.add(inv)
        return inv

    def setUp(self):
        super().setUp()
        self.customer = Customer(name="Kunde GmbH")
        self.db.add(self.customer)
        self.db.flush()

    def _bookings(self, **overrides):
        settings = dict(settings_store.DEFAULTS, **overrides)
        with patch.object(settings_store, "get_all", return_value=settings):
            return finance._bookings(self.db, date(2026, 9, 1), date(2026, 9, 30))

    def test_each_tax_treatment_uses_its_configured_revenue_account(self):
        self._invoice("RE-2026-00001", "domestic_standard", self.customer)
        self._invoice("RE-2026-00002", "domestic_reduced", self.customer)
        self._invoice("RE-2026-00003", "reverse_charge", self.customer)
        self._invoice("RE-2026-00004", "export_zero", self.customer)
        self.db.commit()
        bookings, _ = self._bookings(datev_revenue_export_account="8120")
        self.assertEqual([b["gegenkonto"] for b in bookings], ["8400", "8300", "8337", "8120"])

    def test_export_refuses_treatments_without_a_revenue_account(self):
        self._invoice("RE-2026-00001", "domestic_standard", self.customer)
        self._invoice("RE-2026-00002", "exempt", self.customer)
        self._invoice("RE-2026-00003", "intra_community_zero", self.customer)
        self.db.commit()
        with self.assertRaises(HTTPException) as refused:
            self._bookings()
        self.assertEqual(refused.exception.status_code, 400)
        self.assertIn("RE-2026-00002", refused.exception.detail)
        self.assertIn("RE-2026-00003", refused.exception.detail)
        self.assertNotIn("RE-2026-00001", refused.exception.detail)


class InvoiceNumberingTests(DbTestCase):
    def setUp(self):
        super().setUp()
        self.customer = Customer(name="Kunde GmbH")
        self.db.add(self.customer)
        self.db.flush()

    def _draft(self):
        inv = Invoice(kind="invoice", document_type="service_invoice", customer_id=self.customer.id,
                      customer_name="Kunde GmbH", period_from=date(2026, 9, 1), period_to=date(2026, 9, 30))
        self.db.add(inv)
        self.db.flush()
        return inv

    def test_issue_date_before_latest_invoice_of_series_is_refused(self):
        issued = self._draft()
        issued.invoice_no, issued.issue_date, issued.status = "RE-2026-00001", date(2026, 10, 15), "issued"
        self.db.commit()
        with self.assertRaises(HTTPException) as refused:
            finance._assign_invoice_no(self.db, self._draft(), date(2026, 10, 1))
        self.assertEqual(refused.exception.status_code, 400)
        inv = self._draft()
        finance._assign_invoice_no(self.db, inv, date(2026, 10, 15))
        self.assertEqual(inv.invoice_no, "RE-2026-00002")

    def test_number_collision_is_retried_then_reported_as_conflict(self):
        taken = self._draft()
        taken.invoice_no, taken.issue_date = "RE-2026-00001", date(2026, 10, 1)
        self.db.commit()
        calls = iter(["RE-2026-00001", "RE-2026-00002"])  # first answer simulates a concurrent winner
        inv = self._draft()
        with patch.object(finance, "_next_invoice_no", side_effect=lambda *a, **k: next(calls)):
            finance._assign_invoice_no(self.db, inv, date(2026, 10, 1))
        self.assertEqual(inv.invoice_no, "RE-2026-00002")

        other = self._draft()
        with patch.object(finance, "_next_invoice_no", return_value="RE-2026-00001"), \
                self.assertRaises(HTTPException) as conflict:
            finance._assign_invoice_no(self.db, other, date(2026, 10, 1))
        self.assertEqual(conflict.exception.status_code, 409)


class MyEmployeeTests(DbTestCase):
    def test_name_fallback_only_for_unlinked_worker_accounts(self):
        emp = Employee(emp_no="E9", name="Max Muster", source_type="own", primary_warehouse="WH1")
        self.db.add(emp)
        sup_user = User(username="sup1", password_hash="x", display_name="Max Muster", role="sup")
        worker = User(username="w1", password_hash="x", display_name="Max Muster", role="worker")
        self.db.add_all([sup_user, worker])
        self.db.commit()
        with self.assertRaises(HTTPException) as denied:
            finance._my_employee(sup_user, self.db)
        self.assertEqual(denied.exception.status_code, 404)
        self.assertEqual(finance._my_employee(worker, self.db).id, emp.id)


class OpsIngestDuplicateTests(DbTestCase):
    def test_lowercase_warehouse_retry_and_later_file_are_duplicates(self):
        body = [{"external_ref": "T1", "emp_no": "E0", "op_type": "x", "qty": 5, "date": "2026-09-01",
                 "warehouse": "wh1"}]
        first = ingest_records(self.db, body, source="api", dedupe_namespace="1:generic:WH1", default_warehouse="WH1")
        self.db.commit()
        self.assertEqual(first["created"], 1)
        self.assertEqual(self.db.scalar(select(OperationLog.warehouse_code)), "WH1")
        retry = ingest_records(self.db, body, source="api", dedupe_namespace="1:generic:WH1", default_warehouse="WH1")
        self.assertEqual((retry["created"], retry["duplicates"]), (0, 1))

        # /ops/import keys are namespaced per warehouse: the same WMS ref in another warehouse is a
        # different record, while re-importing the same warehouse's file is a duplicate.
        ingest_records(self.db, [dict(body[0], warehouse="WH1")], source="import")
        self.db.commit()
        other = ingest_records(self.db, [dict(body[0], warehouse="WH2")], source="import")
        self.db.commit()
        self.assertEqual((other["created"], other["duplicates"]), (1, 0))
        again = ingest_records(self.db, [dict(body[0], warehouse="wh1")], source="import")
        self.db.commit()
        self.assertEqual((again["created"], again["duplicates"]), (0, 1))


class BackupRecoveryTests(DbTestCase):
    def test_stale_running_run_is_failed_and_no_longer_blocks_new_backups(self):
        stale = AdminBackupRun(status="running", destination="configured",
                               started_at=datetime.utcnow() - timedelta(hours=9))
        fresh_db_row = AdminBackupRun(status="failed", destination="configured")
        self.db.add_all([stale, fresh_db_row])
        self.db.commit()
        run = backup_jobs.queue_backup(self.db)
        self.assertNotEqual(run.id, stale.id)
        self.assertEqual(run.status, "queued")
        self.db.refresh(stale)
        self.assertEqual(stale.status, "failed")
        # A recent active run still deduplicates.
        self.assertEqual(backup_jobs.queue_backup(self.db).id, run.id)

    def test_s3_prune_is_skipped_without_prefix(self):
        class Client:
            def get_paginator(self, name):
                raise AssertionError("must not list the bucket")

        env = {"BACKUP_S3_BUCKET": "bucket", "BACKUP_S3_PREFIX": "", "BACKUP_RETAIN_S3": "2"}
        with patch.dict(os.environ, env, clear=False), patch.object(backup, "_s3_client", return_value=Client()):
            backup._prune_s3()


class VerificationClientSnapshotTests(DbTestCase):
    def test_client_snapshot_hides_worker_supplier_identity(self):
        case = VerificationCase(
            id=1, case_no="C1", reference_type="operation", reference_id=1, kind="piece", revision_no=1,
            employee_id=7, emp_no="E7", emp_name="Max", supplier_id=3, biz_line="B", warehouse_code="WH1",
            work_date=date(2026, 9, 1), status="pending", worker_status="pending", client_status="pending",
            employer_status="pending",
            source_snapshot={"source_no": "OP-1", "reported_qty": 5, "unit": "件", "employee_id": 7,
                             "emp_no": "E7", "supplier_id": 3, "biz_line": "B", "hourly_rate": 15.0})
        client = SimpleNamespace(id=9, role="client")
        result = _case_dict(case, client, self.db, actions=[])
        self.assertEqual(result["source_snapshot"], {"source_no": "OP-1", "reported_qty": 5, "unit": "件"})
        for key in ("employee_id", "emp_no", "supplier_id", "biz_line"):
            self.assertNotIn(key, result)
        internal = _case_dict(case, SimpleNamespace(id=1, role="admin"), self.db, actions=[])
        self.assertEqual(internal["source_snapshot"]["emp_no"], "E7")


class CustomerProjectPauseTests(DbTestCase):
    def _project(self, stage):
        project = CustomerProject(project_no=f"CP-{stage}", title="Projekt", client_name="Kunde", stage=stage)
        self.db.add(project)
        self.db.flush()
        return project

    def test_pause_resumes_only_to_previous_stage(self):
        project = self._project("quoting")
        _validate_transition(self.db, self.admin, project, "paused", "Kunde wartet")
        self.db.add(CustomerProjectEvent(project_id=project.id, actor_name="a", event_type="stage_transition",
                                         from_stage="quoting", to_stage="paused"))
        project.stage = "paused"
        self.db.commit()
        for target in ("live", "launch_ready", "qualifying"):
            with self.assertRaises(HTTPException):
                _validate_transition(self.db, self.admin, project, target, None)
        _validate_transition(self.db, self.admin, project, "quoting", None)
        _validate_transition(self.db, self.admin, project, "closed_lost", "kein Bedarf")

    def test_closed_projects_cannot_be_paused_or_reopened(self):
        for stage in ("closed_won", "closed_lost"):
            project = self._project(stage)
            for target in ("paused", "qualifying", "live", "closed_lost"):
                with self.assertRaises(HTTPException) as denied:
                    _validate_transition(self.db, self.admin, project, target, "Grund")
                self.assertEqual(denied.exception.status_code, 409)


class ManagementReportStatusTests(DbTestCase):
    def test_acknowledge_appends_history_and_resolved_is_final(self):
        report = ManagementReport(author_user_id=self.admin.id, author_name="A", author_role="admin",
                                  report_type="feedback", title="T", content="C")
        self.db.add(report)
        self.db.flush()
        row = ManagementReportRecipient(report_id=report.id, user_id=self.admin.id, status="unread")
        self.db.add(row)
        self.db.commit()

        def send(status, response=None):
            return update_management_report_status(report.id, ManagementReportStatusIn(status=status, response=response),
                                                   user=self.admin, db=self.db)

        send("in_progress", "Wir prüfen")
        send("acknowledged", "Gesehen")
        self.db.refresh(row)
        self.assertIn("Wir prüfen", row.response)
        self.assertIn("Gesehen", row.response)
        send("resolved", "Erledigt")
        send("read")  # opening a resolved report stays harmless
        for status in ("acknowledged", "in_progress"):
            with self.assertRaises(HTTPException) as denied:
                send(status, "zurück")
            self.assertEqual(denied.exception.status_code, 409)
        self.db.refresh(row)
        self.assertEqual(row.status, "resolved")


if __name__ == "__main__":
    unittest.main()
