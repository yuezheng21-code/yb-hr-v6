"""
渊博579 HR V7 — Database Layer
SQLAlchemy 2.0+ — PostgreSQL (prod) / SQLite (dev)
"""
from __future__ import annotations
import json
import os
from sqlalchemy import create_engine, event, text, inspect
from sqlalchemy.sql import quoted_name
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker, DeclarativeBase, Session
from typing import Generator

from backend.nul import clean_text

DATABASE_URL = os.environ.get("DATABASE_URL", "")

def _build_url() -> str:
    if not DATABASE_URL:
        db_path = os.path.join(os.path.dirname(__file__), "hr_v7.db")
        return f"sqlite:///{db_path}"
    url = DATABASE_URL.replace("postgres://", "postgresql://", 1)
    # Pin the psycopg2 driver explicitly: SQLAlchemy 2.1 changed the default
    # PostgreSQL driver to psycopg (v3), which is not installed.
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg2://" + url[len("postgresql://"):]
    return url

_url = _build_url()
_is_sqlite = _url.startswith("sqlite")

if _is_sqlite:
    _connect_args: dict = {"check_same_thread": False}
    _engine_kwargs: dict = {}
else:
    _connect_args = {
        "connect_timeout": int(os.environ.get("DB_CONNECT_TIMEOUT", "10")),
        "keepalives": 1,
        "keepalives_idle": 30,
        "keepalives_interval": 10,
        "keepalives_count": 5,
    }
    _engine_kwargs = {
        "pool_size": int(os.environ.get("DB_POOL_SIZE", "10")),
        "max_overflow": int(os.environ.get("DB_MAX_OVERFLOW", "10")),
        "pool_recycle": int(os.environ.get("DB_POOL_RECYCLE", "1800")),
        "pool_timeout": int(os.environ.get("DB_POOL_TIMEOUT", "30")),
    }


def json_serializer(value) -> str:
    """The text a JSON column is written as. SQLAlchemy serialises the object BEFORE the statement runs (with ensure_ascii, so half an
    emoji becomes the six characters \\ud83d and the NUL filter below never sees a lone surrogate), and a stored lone surrogate
    makes every later read of the row fail to encode: it is cleaned (U+0000 dropped, lone surrogates replaced) first."""
    return json.dumps(clean_text(value))


engine = create_engine(
    _url,
    connect_args=_connect_args,
    pool_pre_ping=True,
    echo=False,
    json_serializer=json_serializer,
    **_engine_kwargs,
)

if _is_sqlite:
    @event.listens_for(engine, "connect")
    def _set_sqlite_pragmas(conn, _record):
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")



def install_nul_filter(target) -> None:
    """F-26 / F-27: the last line of defence — every string bound to a statement loses its U+0000 and gets its lone surrogates
    replaced by U+FFFD before the driver sees it (PostgreSQL refuses a NUL, the UTF-8 encoder refuses half an emoji; the caller
    gets a 500). Covers what the NulGuard middleware does not: form and multipart fields,
    names of uploaded files, cells of an imported file, a mail from outside, a body of unknown length. bytes (file contents) are
    left alone."""
    @event.listens_for(target, "before_cursor_execute", retval=True)
    def _drop_nul(_conn, _cursor, statement, parameters, _context, _executemany):
        return statement, clean_text(parameters)


install_nul_filter(engine)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


class Base(DeclarativeBase):
    pass


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _migrate_schema() -> None:
    """Fix schema mismatches from older deployments before create_all()."""
    if _is_sqlite:
        # SQLite supports additive column migrations; skip only when the table is new.
        with engine.begin() as conn:
            inspector = inspect(conn)
            tables = set(inspector.get_table_names())
            if "employees" in tables:
                columns = {c["name"] for c in inspector.get_columns("employees")}
                if "shoe_size" not in columns:
                    conn.execute(text("ALTER TABLE employees ADD COLUMN shoe_size VARCHAR(12)"))
            additive = {
                "users": [("email", "VARCHAR(254)")],
                "overtime_monthly_rules": [("settlement", "VARCHAR(20) NOT NULL DEFAULT 'points'")],
                "clock_events": [("clock_method", "VARCHAR(10)"), ("recorded_by", "VARCHAR(100)"),
                                 # 0.6 / K3 待归属 (models/clock.ClockEvent.unassigned_site)
                                 ("unassigned_site", "BOOLEAN NOT NULL DEFAULT 0"), ("site_resolution", "VARCHAR(10)"),
                                 ("site_resolution_note", "VARCHAR(300)"), ("site_resolved_by", "VARCHAR(100)"),
                                 ("site_resolved_at", "TIMESTAMP")],
                "work_jobs": [("work_package_id", "INTEGER"), ("package_auto", "BOOLEAN DEFAULT 0"),
                              ("sop_revision_id", "INTEGER"), ("sop_ref", "TEXT"), ("ingest_note", "VARCHAR(500)"),
                              ("held_self_pick", "BOOLEAN")],
                "live_issues": [("employee_id", "INTEGER")],
                # P0-5 immutable SOP revisions: SOP code, acknowledgement per revision, paper acknowledgements
                "sop_documents": [("code", "VARCHAR(40)")],
                "sop_acks": [("revision_id", "INTEGER"), ("method", "VARCHAR(10) DEFAULT 'self'"), ("recorded_by", "VARCHAR(100)"),
                             ("evidence_file_id", "INTEGER")],
                "admin_workflow_requests": [("handlers_json", "TEXT DEFAULT '[]'")],
                "wms_instances": [("ingest_source_id", "INTEGER"), ("downlink_pulled_at", "TIMESTAMP"), ("downlink_version", "VARCHAR(40)"),
                                  # HR 托管 instances (开通 WMS): deployment, ingest key copy, mode sent, last sync
                                  ("deployment_id", "INTEGER"), ("ingest_key_cipher", "TEXT"), ("wms_mode", "VARCHAR(10)"),
                                  ("last_sync_at", "TIMESTAMP"), ("last_sync_error", "VARCHAR(500)")],
                "admin_managed_assets": [("owner_entity_id", "INTEGER"), ("user_entity_id", "INTEGER"), ("intercompany_rent_monthly", "FLOAT")],
                "inbound_mails": [("finance_document_id", "INTEGER")],
                "employee_contracts": [("training_occupation", "VARCHAR(120)"), ("training_months", "INTEGER"), ("entry_year", "INTEGER"),
                                       ("monthly_allowance", "FLOAT"), ("allowance_by_year", "TEXT"), ("school_days_per_week", "FLOAT"),
                                       ("ihk_registered_at", "DATE"), ("trainer_username", "VARCHAR(50)"), ("trainer_aevo", "BOOLEAN DEFAULT 0"),
                                       ("training_plan_file_id", "INTEGER"), ("report_checked_months", "TEXT"),
                                       ("interim_exam_registered_at", "DATE"), ("final_exam_registered_at", "DATE"),
                                       ("health_exam_initial_at", "DATE"), ("health_exam_followup_at", "DATE"),
                                       ("credited_months", "INTEGER"), ("tarif_bound", "BOOLEAN DEFAULT 0"),
                                       ("tariff_name", "VARCHAR(120)"), ("pay_switch_pending", "BOOLEAN DEFAULT 0"),
                                       ("employer_entity_id", "INTEGER")],
                "mail_accounts": [("imap_security", "VARCHAR(10) DEFAULT 'ssl'"), ("imap_enabled", "BOOLEAN DEFAULT 0"),
                                  ("imap_last_uid", "INTEGER"), ("imap_uidvalidity", "INTEGER"), ("imap_last_sync_at", "TIMESTAMP"),
                                  ("imap_last_error", "TEXT")],
                "work_packages": [("sla_on_time_target", "FLOAT"), ("sla_error_target", "FLOAT"), ("min_monthly_volume", "NUMERIC(12,2)"),
                                  ("min_volume_unit", "VARCHAR(20)"), ("cancel_notice_days", "INTEGER"), ("cancel_fee_pct", "FLOAT"),
                                  ("sla_targets_json", "TEXT")],
                # P0-7 计费取整（分钟） of an hourly price version (invoice lines round each row up to it)
                "work_package_rates": [("billing_increment_minutes", "INTEGER")],
                "employees": [("badge_code", "VARCHAR(24)"), ("badge_issued_at", "TIMESTAMP"), ("badge_seq", "INTEGER"),
                              ("pay_type", "VARCHAR(10) DEFAULT 'hourly'"), ("monthly_salary", "FLOAT"),
                              ("weekly_hours", "FLOAT"), ("workdays_per_week", "INTEGER"), ("entity_id", "INTEGER"),
                              # F-29 personnel data (reference only)
                              ("id_valid_until", "DATE"), ("tax_class", "VARCHAR(1)"), ("tax_factor", "VARCHAR(6)"), ("child_allowances", "VARCHAR(4)"), ("church_tax", "BOOLEAN"), ("bic", "VARCHAR(11)"), ("account_holder", "VARCHAR(120)"), ("employment_kind", "VARCHAR(10)"), ("sv_person_group", "VARCHAR(3)"), ("severe_disability", "BOOLEAN"), ("permit_type", "VARCHAR(20)"), ("permit_number", "VARCHAR(40)"), ("permit_valid_until", "DATE"), ("permit_work_allowed", "VARCHAR(10)"), ("permit_restriction", "VARCHAR(300)")],
                "timesheets": [("paid_period", "VARCHAR(7)")],
                # 0.1b payslips.pay_parts (floor / excess parts of quantity rows; pay_items is a new table: create_all)
                "payslips": [("timesheet_ids", "TEXT"), ("entity_id", "INTEGER"), ("pay_parts", "TEXT")],
                "minimum_wage_rules": [("applies_to", "VARCHAR(10) DEFAULT 'all'")],
                "customer_contracts": [("entity_id", "INTEGER"),
                                       # 0.8 / K12 视为认可 Werktage (delivery_proofs, client_account_customers: create_all)
                                       ("deemed_acceptance_werktage", "INTEGER NOT NULL DEFAULT 5")],
                "finance_documents": [("entity_id", "INTEGER"), ("corrects_document_id", "INTEGER")],
                "cash_boxes": [("entity_id", "INTEGER")],
                # 0.1 employee settlements per employer company of the work date (pay_quantity_confirmations and
                # payroll_backlog_releases are new tables: create_all)
                "employee_settlements": [("entity_id", "INTEGER")],
                "operation_types": [("sla_minutes", "INTEGER")],
                "customers": [
                    ("group_entity_id", "INTEGER"),
                    ("company_number", "VARCHAR(80)"), ("legal_form", "VARCHAR(80)"),
                    ("registry_source", "VARCHAR(80)"), ("phone", "VARCHAR(30)"),
                ],
                "invoices": [
                    ("entity_id", "INTEGER"),
                    ("document_type", "VARCHAR(30) DEFAULT 'service_invoice'"),
                    ("supply_type", "VARCHAR(20) DEFAULT 'service'"),
                    ("tax_treatment", "VARCHAR(30) DEFAULT 'domestic_standard'"),
                    ("tax_explanation", "TEXT"), ("delivery_country", "VARCHAR(2)"),
                    ("export_reference", "VARCHAR(120)"), ("purchase_order", "VARCHAR(120)"),
                    ("service_date", "DATE"),
                ],
            }
            for table, columns_to_add in additive.items():
                if table not in tables:
                    continue
                existing = {col["name"] for col in inspector.get_columns(table)}
                for name, sql_type in columns_to_add:
                    if name not in existing:
                        conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {sql_type}"))
                        if (table, name) == ("timesheets", "paid_period") and "payslips" in tables:
                            _backfill_paid_period(conn, "sqlite")
                        if (table, name) == ("work_jobs", "held_self_pick") and \
                                {"ingest_note", "self_pick", "status", "work_package_id"} <= existing:
                            _backfill_held_self_pick(conn)
            _add_warehouse_wms_mode(conn)
            _migrate_operation_emp_no(conn)   # 0.12 emp_no_raw + normalised emp_no (+ 0.14 pay_only), once
            _index_operation_logs_emp_no(conn)   # F-I3 ix_operation_logs_emp_no on an existing table
        return  # SQLite does not support ALTER COLUMN TYPE; fresh DB is created from models
    with engine.begin() as conn:
        # ── 1. Fix employees.id TEXT → INTEGER (legacy V6 schema) ─────────────
        row = conn.execute(text(
            "SELECT data_type FROM information_schema.columns "
            "WHERE table_name='employees' AND column_name='id'"
        )).fetchone()

        if row is not None and row[0].lower() not in ("integer", "bigint", "smallint"):
            print(f"⚠  employees.id is '{row[0]}' — checking data before migration …")

            non_numeric_count = conn.execute(text(
                "SELECT COUNT(*) FROM employees WHERE id IS NOT NULL AND id !~ '^[0-9]+$'"
            )).scalar() or 0

            if non_numeric_count > 0:
                print(
                    f"⚠  employees.id has {non_numeric_count} non-castable value(s) "
                    f"(e.g. 'YB-001').  Archiving incompatible tables for a clean V7 rebuild …"
                )
                _LEGACY_CHILD_TABLES = [
                    "commission_monthly",
                    "commission_records",
                    "referral_records",
                    "employee_settlements",
                    "clock_events",
                    "timesheets",
                ]
                for tbl in _LEGACY_CHILD_TABLES + ["employees"]:
                    _archive_table(conn, tbl)
                print("✅ Incompatible tables archived (*_legacy) — create_all() will rebuild with correct V7 schema")
                return  # Early return; create_all() will build from scratch

            print(f"⚠  employees.id is '{row[0]}' — migrating numeric values to INTEGER …")

            fk_rows = conn.execute(text(
                "SELECT tc.table_name, tc.constraint_name "
                "FROM information_schema.table_constraints tc "
                "JOIN information_schema.referential_constraints rc "
                "  ON tc.constraint_name = rc.constraint_name "
                "JOIN information_schema.key_column_usage kcu "
                "  ON rc.unique_constraint_name = kcu.constraint_name "
                "WHERE kcu.table_name = 'employees' AND kcu.column_name = 'id'"
            )).fetchall()
            for tbl, constraint in fk_rows:
                print(f"   dropping FK {constraint} on {tbl}")
                safe_tbl = quoted_name(tbl, quote=True)
                safe_constraint = quoted_name(constraint, quote=True)
                conn.execute(text(f"ALTER TABLE {safe_tbl} DROP CONSTRAINT IF EXISTS {safe_constraint}"))

            conn.execute(text(
                "ALTER TABLE employees ALTER COLUMN id TYPE INTEGER USING id::integer"
            ))

            seq_exists = conn.execute(text(
                "SELECT 1 FROM pg_sequences WHERE schemaname='public' AND sequencename='employees_id_seq'"
            )).fetchone()
            if not seq_exists:
                conn.execute(text("CREATE SEQUENCE IF NOT EXISTS employees_id_seq OWNED BY employees.id"))
                conn.execute(text(
                    "SELECT setval('employees_id_seq', COALESCE((SELECT MAX(id) FROM employees), 0) + 1, false)"
                ))
                conn.execute(text("ALTER TABLE employees ALTER COLUMN id SET DEFAULT nextval('employees_id_seq')"))

            child_columns = [
                ("timesheets", "employee_id"),
                ("clock_events", "employee_id"),
                ("employee_settlements", "employee_id"),
                ("referral_records", "referrer_emp_id"),
                ("referral_records", "referee_emp_id"),
                ("commission_records", "employee_id"),
                ("commission_monthly", "employee_id"),
            ]
            for tbl, col in child_columns:
                col_row = conn.execute(text(
                    "SELECT data_type FROM information_schema.columns "
                    "WHERE table_name=:tbl AND column_name=:col"
                ), {"tbl": tbl, "col": col}).fetchone()
                if col_row and col_row[0].lower() not in ("integer", "bigint", "smallint"):
                    print(f"   fixing {tbl}.{col} TEXT → INTEGER")
                    safe_tbl = quoted_name(tbl, quote=True)
                    safe_col = quoted_name(col, quote=True)
                    conn.execute(text(
                        f"ALTER TABLE {safe_tbl} ALTER COLUMN {safe_col} TYPE INTEGER USING {safe_col}::integer"
                    ))

            print("✅ employees.id migration complete")

        # ── 2. Add missing columns to existing tables ─────────────────────────
        # timesheets.emp_grade — added to store employee grade at time of record
        _add_column_if_missing(conn, "timesheets", "emp_grade", "VARCHAR(5)")
        # employees.tax_mode — tax-handling mode (我方报税 / 供应商报税)
        _add_column_if_missing(conn, "employees", "tax_mode", "VARCHAR(50)")
        # employees.shoe_size — PPE allocation field (restricted to HR/warehouse roles)
        _add_column_if_missing(conn, "employees", "shoe_size", "VARCHAR(12)")
        # employees.referrer_emp_id — self-referential FK for referral tracking
        _add_column_if_missing(conn, "employees", "referrer_emp_id", "INTEGER")
        # suppliers.tax_handle — supplier tax-handling mode
        _add_column_if_missing(conn, "suppliers", "tax_handle", "VARCHAR(50)")
        # users.email — account recovery address
        _add_column_if_missing(conn, "users", "email", "VARCHAR(254)")
        # users.pin — retained legacy data; no longer used for login or attendance
        _add_column_if_missing(conn, "users", "pin", "VARCHAR(4)")
        # users.lang — user interface language preference
        _add_column_if_missing(conn, "users", "lang", "VARCHAR(5) DEFAULT 'zh'")
        # users.avatar_color — avatar display colour
        _add_column_if_missing(conn, "users", "avatar_color", "VARCHAR(20) DEFAULT '#4f6ef7'")
        # users.bound_biz_line — restrict user to a specific business line
        _add_column_if_missing(conn, "users", "bound_biz_line", "VARCHAR(10)")
        _add_column_if_missing(conn, "users", "token_revoked_before", "INTEGER")
        _add_column_if_missing(conn, "file_blobs", "storage_key", "VARCHAR(500)")
        if conn.execute(text("SELECT 1 FROM information_schema.columns WHERE table_name = 'file_blobs' "
                             "AND column_name = 'data' AND is_nullable = 'NO'")).fetchone():
            conn.execute(text("ALTER TABLE file_blobs ALTER COLUMN data DROP NOT NULL"))
        # Customer legal identity used by the company lookup and invoice snapshot flow
        _add_column_if_missing(conn, "customers", "company_number", "VARCHAR(80)")
        _add_column_if_missing(conn, "customers", "legal_form", "VARCHAR(80)")
        _add_column_if_missing(conn, "customers", "registry_source", "VARCHAR(80)")
        _add_column_if_missing(conn, "customers", "phone", "VARCHAR(30)")
        # Additive invoice-template and tax-context fields; existing issued invoices keep their snapshot
        _add_column_if_missing(conn, "invoices", "document_type", "VARCHAR(30) DEFAULT 'service_invoice'")
        _add_column_if_missing(conn, "invoices", "supply_type", "VARCHAR(20) DEFAULT 'service'")
        _add_column_if_missing(conn, "invoices", "tax_treatment", "VARCHAR(30) DEFAULT 'domestic_standard'")
        _add_column_if_missing(conn, "invoices", "tax_explanation", "TEXT")
        _add_column_if_missing(conn, "invoices", "delivery_country", "VARCHAR(2)")
        _add_column_if_missing(conn, "invoices", "export_reference", "VARCHAR(120)")
        _add_column_if_missing(conn, "invoices", "purchase_order", "VARCHAR(120)")
        _add_column_if_missing(conn, "invoices", "service_date", "DATE")
        # overtime_monthly_rules.settlement — hours beyond the contract to Zeitkonto or reward points
        _add_column_if_missing(conn, "overtime_monthly_rules", "settlement", "VARCHAR(20) NOT NULL DEFAULT 'points'")
        # clock_events.clock_method — gps / qr / qr_gps
        _add_column_if_missing(conn, "clock_events", "clock_method", "VARCHAR(10)")
        # clock_events.recorded_by — team leader who recorded attendance for the worker
        _add_column_if_missing(conn, "clock_events", "recorded_by", "VARCHAR(100)")
        # clock_events 待归属 (0.6 / K3): recorded at a site that is not on the person's sites that day, and HR's decision
        _add_column_if_missing(conn, "clock_events", "unassigned_site", "BOOLEAN NOT NULL DEFAULT FALSE")
        _add_column_if_missing(conn, "clock_events", "site_resolution", "VARCHAR(10)")
        _add_column_if_missing(conn, "clock_events", "site_resolution_note", "VARCHAR(300)")
        _add_column_if_missing(conn, "clock_events", "site_resolved_by", "VARCHAR(100)")
        _add_column_if_missing(conn, "clock_events", "site_resolved_at", "TIMESTAMP")
        if conn.execute(text("SELECT 1 FROM information_schema.columns WHERE table_name = 'clock_events' "
                             "AND column_name = 'unassigned_site'")).fetchone():
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_clock_events_unassigned_site ON clock_events (unassigned_site)"))
        # work_jobs.work_package_id — the job's work package (client contract)
        _add_column_if_missing(conn, "work_jobs", "work_package_id", "INTEGER")
        # work_jobs.package_auto — the package was picked at WMS ingest (nullable, default false: see the model)
        _add_column_if_missing(conn, "work_jobs", "package_auto", "BOOLEAN DEFAULT FALSE")
        _add_column_if_missing(conn, "live_issues", "employee_id", "INTEGER")
        # admin_workflow_requests.handlers_json — the named people of the current stage (JSON list of usernames)
        _add_column_if_missing(conn, "admin_workflow_requests", "handlers_json", "TEXT DEFAULT '[]'")
        _add_column_if_missing(conn, "wms_instances", "ingest_source_id", "INTEGER")
        # mail_accounts.imap_* — read-only IMAP sync of the department mailboxes (收件箱)
        _add_column_if_missing(conn, "mail_accounts", "imap_security", "VARCHAR(10) DEFAULT 'ssl'")
        _add_column_if_missing(conn, "mail_accounts", "imap_enabled", "BOOLEAN DEFAULT FALSE")
        _add_column_if_missing(conn, "mail_accounts", "imap_last_uid", "INTEGER")
        _add_column_if_missing(conn, "mail_accounts", "imap_uidvalidity", "INTEGER")
        # P0-3 work_jobs.sop_revision_id / sop_ref — the SOP revision frozen on the job; ingest_note — what WMS ingest could
        # not take over (unknown work package / operation code, SOP reference HR cannot match)
        _add_column_if_missing(conn, "work_jobs", "sop_revision_id", "INTEGER")
        _add_column_if_missing(conn, "work_jobs", "sop_ref", "TEXT")
        _add_column_if_missing(conn, "work_jobs", "ingest_note", "VARCHAR(500)")
        # work_jobs.held_self_pick — the source's self_pick while HR holds a pushed job back as dispatcher-only (package
        # not linked); the jobs held back before the column existed are backfilled once (_backfill_held_self_pick)
        if (conn.execute(text("SELECT 1 FROM information_schema.tables WHERE table_name='work_jobs'")).first()
                and not conn.execute(text("SELECT 1 FROM information_schema.columns WHERE table_name='work_jobs' "
                                          "AND column_name='held_self_pick'")).first()):
            _add_column_if_missing(conn, "work_jobs", "held_self_pick", "BOOLEAN")
            _backfill_held_self_pick(conn)
        # P0-8 下发通道: when the client-warehouse WMS last pulled /api/v1/wms/downlink and which snapshot version it got
        _add_column_if_missing(conn, "wms_instances", "downlink_pulled_at", "TIMESTAMP")
        _add_column_if_missing(conn, "wms_instances", "downlink_version", "VARCHAR(40)")
        # P0-7 计费取整（分钟） of an hourly price version (invoice lines round each timesheet row / job up to it)
        _add_column_if_missing(conn, "work_package_rates", "billing_increment_minutes", "INTEGER")
        # P0-5 immutable SOP revisions: sop_documents.code (frozen with the revision on jobs), sop_acks per revision
        # (revision_id) and paper acknowledgements of workers without an account (method / recorded_by / signed sheet;
        # user_id NULL — the old NOT NULL is relaxed, idempotent)
        _add_column_if_missing(conn, "sop_documents", "code", "VARCHAR(40)")
        _add_column_if_missing(conn, "sop_acks", "revision_id", "INTEGER")
        _add_column_if_missing(conn, "sop_acks", "method", "VARCHAR(10) DEFAULT 'self'")
        _add_column_if_missing(conn, "sop_acks", "recorded_by", "VARCHAR(100)")
        _add_column_if_missing(conn, "sop_acks", "evidence_file_id", "INTEGER")
        if conn.execute(text("SELECT 1 FROM information_schema.columns WHERE table_name = 'sop_acks' "
                             "AND column_name = 'user_id' AND is_nullable = 'NO'")).fetchone():
            conn.execute(text("ALTER TABLE sop_acks ALTER COLUMN user_id DROP NOT NULL"))
        # employer per employment contract (Arbeitgeber of the contract) and per payslip (one payslip per month, employee and
        # employer); backfilled from employees.entity_id in init_db (_backfill_employers), unique index there as well
        _add_column_if_missing(conn, "employee_contracts", "employer_entity_id", "INTEGER")
        _add_column_if_missing(conn, "payslips", "entity_id", "INTEGER")
        # employee_contracts.* — Ausbildung: credited months (§§ 7, 8 BBiG), collective agreement (§ 17 Abs. 3 BBiG),
        # pay switch of a contract signed before it starts (applied by the HR job on the start date)
        _add_column_if_missing(conn, "employee_contracts", "credited_months", "INTEGER")
        _add_column_if_missing(conn, "employee_contracts", "tarif_bound", "BOOLEAN DEFAULT FALSE")
        _add_column_if_missing(conn, "employee_contracts", "tariff_name", "VARCHAR(120)")
        _add_column_if_missing(conn, "employee_contracts", "pay_switch_pending", "BOOLEAN DEFAULT FALSE")
        # admin_managed_assets.* — 所属公司 / 使用公司 and the intercompany monthly rent (集团内租车)
        _add_column_if_missing(conn, "admin_managed_assets", "owner_entity_id", "INTEGER")
        _add_column_if_missing(conn, "admin_managed_assets", "user_entity_id", "INTEGER")
        _add_column_if_missing(conn, "admin_managed_assets", "intercompany_rent_monthly", "FLOAT")
        # inbound_mails.finance_document_id — the 费用与票据 draft made from a mail's attachments (转费用票据)
        _add_column_if_missing(conn, "inbound_mails", "finance_document_id", "INTEGER")
        # work_packages.sla_targets_json — warehouse-side SLA targets measured with the paired WMS's daily KPIs
        _add_column_if_missing(conn, "work_packages", "sla_targets_json", "TEXT")
        # employee_contracts.* — Berufsausbildung (contract type "ausbildung": BBiG / JArbSchG checks and the checklist)
        for column, col_type in (("training_occupation", "VARCHAR(120)"), ("training_months", "INTEGER"), ("entry_year", "INTEGER"),
                                 ("monthly_allowance", "FLOAT"), ("allowance_by_year", "TEXT"), ("school_days_per_week", "FLOAT"),
                                 ("ihk_registered_at", "DATE"), ("trainer_username", "VARCHAR(50)"), ("trainer_aevo", "BOOLEAN DEFAULT FALSE"),
                                 ("training_plan_file_id", "INTEGER"), ("report_checked_months", "TEXT"),
                                 ("interim_exam_registered_at", "DATE"), ("final_exam_registered_at", "DATE"),
                                 ("health_exam_initial_at", "DATE"), ("health_exam_followup_at", "DATE")):
            _add_column_if_missing(conn, "employee_contracts", column, col_type)
        _add_column_if_missing(conn, "mail_accounts", "imap_last_sync_at", "TIMESTAMP")
        _add_column_if_missing(conn, "mail_accounts", "imap_last_error", "TEXT")
        # work_packages SLA annex: targets the monthly SLA report is measured against, 最低承诺量 and cancellation terms
        _add_column_if_missing(conn, "work_packages", "sla_on_time_target", "FLOAT")
        _add_column_if_missing(conn, "work_packages", "sla_error_target", "FLOAT")
        _add_column_if_missing(conn, "work_packages", "min_monthly_volume", "NUMERIC(12,2)")
        _add_column_if_missing(conn, "work_packages", "min_volume_unit", "VARCHAR(20)")
        _add_column_if_missing(conn, "work_packages", "cancel_notice_days", "INTEGER")
        _add_column_if_missing(conn, "work_packages", "cancel_fee_pct", "FLOAT")
        # employees.badge_* — printed badge (QR with a random, replaceable code)
        _add_column_if_missing(conn, "employees", "badge_code", "VARCHAR(24)")
        _add_column_if_missing(conn, "employees", "badge_issued_at", "TIMESTAMP")
        _add_column_if_missing(conn, "employees", "badge_seq", "INTEGER")
        # payroll cycle: pay model, which payroll month paid a timesheet, which timesheets a payslip paid
        _add_column_if_missing(conn, "employees", "pay_type", "VARCHAR(10) DEFAULT 'hourly'")
        _add_column_if_missing(conn, "employees", "monthly_salary", "FLOAT")
        _add_column_if_missing(conn, "employees", "weekly_hours", "FLOAT")
        _add_column_if_missing(conn, "employees", "workdays_per_week", "INTEGER")
        # F-29 personnel data kept for reference: tax class, permit, ID validity, bank, employment kind (all nullable)
        _add_column_if_missing(conn, "employees", "id_valid_until", "DATE")
        _add_column_if_missing(conn, "employees", "tax_class", "VARCHAR(1)")
        _add_column_if_missing(conn, "employees", "tax_factor", "VARCHAR(6)")
        _add_column_if_missing(conn, "employees", "child_allowances", "VARCHAR(4)")
        _add_column_if_missing(conn, "employees", "church_tax", "BOOLEAN")
        _add_column_if_missing(conn, "employees", "bic", "VARCHAR(11)")
        _add_column_if_missing(conn, "employees", "account_holder", "VARCHAR(120)")
        _add_column_if_missing(conn, "employees", "employment_kind", "VARCHAR(10)")
        _add_column_if_missing(conn, "employees", "sv_person_group", "VARCHAR(3)")
        _add_column_if_missing(conn, "employees", "severe_disability", "BOOLEAN")
        _add_column_if_missing(conn, "employees", "permit_type", "VARCHAR(20)")
        _add_column_if_missing(conn, "employees", "permit_number", "VARCHAR(40)")
        _add_column_if_missing(conn, "employees", "permit_valid_until", "DATE")
        _add_column_if_missing(conn, "employees", "permit_work_allowed", "VARCHAR(10)")
        _add_column_if_missing(conn, "employees", "permit_restriction", "VARCHAR(300)")
        _add_column_if_missing(conn, "payslips", "timesheet_ids", "TEXT")
        # 0.1b payslips.pay_parts — the floor / excess parts of quantity rows a payslip pays (pay_items: create_all)
        _add_column_if_missing(conn, "payslips", "pay_parts", "TEXT")
        # minimum_wage_rules.applies_to — tariff floors (GVP) only for agency workers on AÜG assignments
        _add_column_if_missing(conn, "minimum_wage_rules", "applies_to", "VARCHAR(10) DEFAULT 'all'")
        # group companies: which GmbH employs, contracts, invoices, holds the cash
        for table in ("employees", "customer_contracts", "invoices", "finance_documents", "cash_boxes"):
            _add_column_if_missing(conn, table, "entity_id", "INTEGER")
        # finance_documents.corrects_document_id — 更正凭证: the recorded voucher a correction voucher corrects
        _add_column_if_missing(conn, "finance_documents", "corrects_document_id", "INTEGER")
        _add_column_if_missing(conn, "customers", "group_entity_id", "INTEGER")
        # 0.8 / K12 customer_contracts.deemed_acceptance_werktage — the contract's 视为认可 Werktage (default 5)
        _add_column_if_missing(conn, "customer_contracts", "deemed_acceptance_werktage", "INTEGER NOT NULL DEFAULT 5")
        # 0.1 employee_settlements.entity_id — one settlement per employer company of the work date (employer_on)
        _add_column_if_missing(conn, "employee_settlements", "entity_id", "INTEGER")
        if (conn.execute(text("SELECT 1 FROM information_schema.tables WHERE table_name='timesheets'")).first()
                and not conn.execute(text("SELECT 1 FROM information_schema.columns WHERE table_name='timesheets' AND column_name='paid_period'")).first()):
            _add_column_if_missing(conn, "timesheets", "paid_period", "VARCHAR(7)")
            if conn.execute(text("SELECT 1 FROM information_schema.tables WHERE table_name='payslips'")).first():
                _backfill_paid_period(conn, "postgresql")
        # operation_types.sla_minutes — default time limit for jobs of this type
        _add_column_if_missing(conn, "operation_types", "sla_minutes", "INTEGER")
        # warehouses.wms_mode (none / labour / hub / stock), set once to hub where an active WMS instance exists
        _add_warehouse_wms_mode(conn)
        # 0.12 operation_logs.emp_no_raw + normalised emp_no (VARCHAR(80)), 0.14 operation_logs.pay_only — once
        _migrate_operation_emp_no(conn)
        # F-I3 ix_operation_logs_emp_no on an existing table (a new one gets it from create_all)
        _index_operation_logs_emp_no(conn)
        # wms_instances.* — HR 托管 instances (开通 WMS on the warehouse page): the deployment that hosts the tenant, the
        # encrypted ingest key last sent (同步 resends it), the mode sent and the last sync; FK to wms_deployments is
        # left to the model (the table is created by create_all after this)
        _add_column_if_missing(conn, "wms_instances", "deployment_id", "INTEGER")
        _add_column_if_missing(conn, "wms_instances", "ingest_key_cipher", "TEXT")
        _add_column_if_missing(conn, "wms_instances", "wms_mode", "VARCHAR(10)")
        _add_column_if_missing(conn, "wms_instances", "last_sync_at", "TIMESTAMP")
        _add_column_if_missing(conn, "wms_instances", "last_sync_error", "VARCHAR(500)")

        print("✅ Schema migration complete")


def _add_warehouse_wms_mode(conn) -> bool:
    """warehouses.wms_mode (docs/HR与WMS仓库打通方案.md 2.2). Added once, NOT NULL DEFAULT 'none'; in the same step the
    warehouses that already have an active client-warehouse WMS instance become 'hub' (what a paired WMS is today) —
    only when the column is new, so a mode an admin changed later is never overwritten. True when it added the column."""
    insp = inspect(conn)
    tables = set(insp.get_table_names())
    if "warehouses" not in tables or "wms_mode" in {c["name"] for c in insp.get_columns("warehouses")}:
        return False
    conn.execute(text("ALTER TABLE warehouses ADD COLUMN wms_mode VARCHAR(10) NOT NULL DEFAULT 'none'"))
    if "wms_instances" in tables:
        conn.execute(text("UPDATE warehouses SET wms_mode = 'hub' WHERE code IN "
                          "(SELECT warehouse_code FROM wms_instances WHERE active = :yes AND warehouse_code IS NOT NULL)"),
                     {"yes": True})
    print("   added column warehouses.wms_mode (warehouses with an active WMS instance → hub)")
    return True


def _migrate_operation_emp_no(conn) -> bool:
    """0.12 (docs/工号与人员管理底层逻辑.md 2.3). Runs once — only while operation_logs has no emp_no_raw column:
      1. PostgreSQL: operation_logs.emp_no VARCHAR(20) → VARCHAR(80) (a longer number made the whole insert fail);
      2. add emp_no_raw VARCHAR(80) and copy every existing emp_no into it unchanged — FIRST, so a re-push of an event
         booked before the release still finds it (ops_ingest compares emp_no_raw with the number as received);
      3. then normalise emp_no (services/emp_no.normalize_emp_no: NFKC, no whitespace, dashes → '-', upper case).
    The same step adds operation_logs.pay_only (0.14, NOT NULL DEFAULT false) and stores the release date as the
    effective date of the WMS receipt → RECV mapping (ops_receipt_recv_from) when it is not set. SQLite and PostgreSQL.
    True when it changed something."""
    import json as _json
    insp = inspect(conn)
    tables = set(insp.get_table_names())
    if "operation_logs" not in tables:
        return False   # a new database: create_all makes the table with the columns
    columns = {c["name"]: c for c in insp.get_columns("operation_logs")}
    pg = conn.dialect.name == "postgresql"
    changed = False
    if "pay_only" not in columns:
        conn.execute(text(f"ALTER TABLE operation_logs ADD COLUMN pay_only BOOLEAN NOT NULL DEFAULT {'FALSE' if pg else '0'}"))
        changed = True
    if "emp_no_raw" in columns:
        return changed
    if pg and (getattr(columns.get("emp_no", {}).get("type"), "length", None) or 80) < 80:
        conn.execute(text("ALTER TABLE operation_logs ALTER COLUMN emp_no TYPE VARCHAR(80)"))
    conn.execute(text("ALTER TABLE operation_logs ADD COLUMN emp_no_raw VARCHAR(80)"))
    conn.execute(text("UPDATE operation_logs SET emp_no_raw = emp_no WHERE emp_no IS NOT NULL"))   # step 1: raw copy
    from backend.services.emp_no import normalize_emp_no
    updates = [{"i": row_id, "n": normalize_emp_no(raw)} for row_id, raw in
               conn.execute(text("SELECT id, emp_no FROM operation_logs WHERE emp_no IS NOT NULL")).all()
               if normalize_emp_no(raw) != raw]
    for start in range(0, len(updates), 500):                                                         # step 2: normalise
        conn.execute(text("UPDATE operation_logs SET emp_no = :n WHERE id = :i"), updates[start:start + 500])
    if "system_settings" in tables and conn.execute(text("SELECT 1 FROM system_settings WHERE key = 'ops_receipt_recv_from'")).first() is None:
        from datetime import datetime as _dt
        from zoneinfo import ZoneInfo
        today = _dt.now(ZoneInfo("Europe/Berlin")).date().isoformat()
        conn.execute(text("INSERT INTO system_settings (key, value, updated_by, updated_at) VALUES "
                          "('ops_receipt_recv_from', :v, 'system（上线日）', CURRENT_TIMESTAMP)"), {"v": _json.dumps(today)})
    print(f"   operation_logs: emp_no copied to emp_no_raw, {len(updates)} emp_no normalised (0.12)")
    return True


def _index_operation_logs_emp_no(conn) -> bool:
    """F-I3: index operation_logs.emp_no (ix_operation_logs_emp_no, the name create_all gives the model's index=True). An
    API push reads rows by number (the duplicate check, the stored spellings on a linguistic PostgreSQL collation); without
    it that was a scan of the whole table per push. Existing SQLite and PostgreSQL databases: CREATE INDEX IF NOT EXISTS,
    every start (nothing to do once it exists). True when the index was missing."""
    insp = inspect(conn)
    if "operation_logs" not in set(insp.get_table_names()):
        return False   # a new database: create_all makes the table with the index
    if "ix_operation_logs_emp_no" in {ix["name"] for ix in insp.get_indexes("operation_logs")}:
        return False
    conn.execute(text("CREATE INDEX IF NOT EXISTS ix_operation_logs_emp_no ON operation_logs (emp_no)"))
    print("   operation_logs: index ix_operation_logs_emp_no created (F-I3)")
    return True


def relax_staff_scope_target(conn) -> bool:
    """A customer appointment may carry region_code (甲方 ∩ 片区, models.domain.STAFF_SCOPE_TARGET_CHECK). The old check
    ck_staff_scope_target forbade it. PostgreSQL: drop the old one, add ck_staff_scope_target_v2 (existing rows passed
    the stricter old rule, so they pass the new one). SQLite cannot alter a CHECK: the table is rebuilt (rows, columns
    and indexes kept) — only while the old constraint is still in its definition, so every later start does nothing.
    True when it changed something."""
    from backend.models.domain import STAFF_SCOPE_TARGET_CHECK, STAFF_SCOPE_TARGET_CHECK_NAME, StaffScopeAssignment
    if "staff_scope_assignments" not in set(inspect(conn).get_table_names()):
        return False
    if conn.dialect.name == "postgresql":
        names = set(conn.execute(text("SELECT conname FROM pg_constraint WHERE contype = 'c' "
                                      "AND conrelid = 'staff_scope_assignments'::regclass")).scalars().all())
        changed = False
        if "ck_staff_scope_target" in names:
            conn.execute(text("ALTER TABLE staff_scope_assignments DROP CONSTRAINT ck_staff_scope_target"))
            changed = True
        if STAFF_SCOPE_TARGET_CHECK_NAME not in names:
            conn.execute(text(f"ALTER TABLE staff_scope_assignments ADD CONSTRAINT {STAFF_SCOPE_TARGET_CHECK_NAME} "
                              f"CHECK ({STAFF_SCOPE_TARGET_CHECK})"))
            changed = True
        if changed:
            print("   staff_scope_assignments: customer appointments may carry a region (ck_staff_scope_target_v2)")
        return changed
    if conn.dialect.name != "sqlite":
        return False
    ddl = conn.execute(text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'staff_scope_assignments'")).scalar() or ""
    if STAFF_SCOPE_TARGET_CHECK_NAME in ddl or "ck_staff_scope_target" not in ddl:
        return False
    old_columns = [c["name"] for c in inspect(conn).get_columns("staff_scope_assignments")]
    for name in conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'staff_scope_assignments' "
                                  "AND sql IS NOT NULL")).scalars().all():
        conn.execute(text(f'DROP INDEX "{name}"'))
    conn.execute(text("ALTER TABLE staff_scope_assignments RENAME TO staff_scope_assignments__old"))
    StaffScopeAssignment.__table__.create(conn)
    kept = [c.name for c in StaffScopeAssignment.__table__.columns if c.name in old_columns]
    columns = ", ".join(f'"{name}"' for name in kept)
    values = ", ".join("COALESCE(created_at, CURRENT_TIMESTAMP)" if name == "created_at" else f'"{name}"' for name in kept)
    conn.execute(text(f"INSERT INTO staff_scope_assignments ({columns}) SELECT {values} FROM staff_scope_assignments__old"))
    conn.execute(text("DROP TABLE staff_scope_assignments__old"))
    print("   staff_scope_assignments rebuilt: customer appointments may carry a region (ck_staff_scope_target_v2)")
    return True


def _backfill_paid_period(conn, dialect: str) -> None:
    """Timesheets of months that already have a payslip were paid in that month: mark them, so the
    carry-over of late hours only picks up hours that were really never paid."""
    month = "to_char(timesheets.work_date, 'YYYY-MM')" if dialect == "postgresql" else "strftime('%Y-%m', timesheets.work_date)"
    conn.execute(text(
        f"UPDATE timesheets SET paid_period = {month} WHERE paid_period IS NULL AND source_type = 'own' "
        f"AND EXISTS (SELECT 1 FROM payslips p WHERE p.employee_id = timesheets.employee_id AND p.period = {month})"))


def _backfill_held_self_pick(conn) -> None:
    """Jobs HR held back as dispatcher-only before work_jobs.held_self_pick existed were marked only by a sentence in
    ingest_note: they are held back (still unlinked, not self-pick, not finished). Their source's own self_pick was not
    kept: TRUE, what 更正 gave back until now and what our WMS sends (it sends no self_pick); the next push writes the
    source's value anyway."""
    conn.execute(text("UPDATE work_jobs SET held_self_pick = :held WHERE held_self_pick IS NULL AND work_package_id IS NULL "
                      "AND self_pick = :no AND status IN ('open', 'in_progress', 'paused') AND ingest_note LIKE :marker"),
                 {"held": True, "no": False, "marker": "%任务没有挂上工作包：只能由驻仓经理分配%"})


def _add_column_if_missing(conn, table: str, column: str, col_type: str) -> None:
    """Add a column to a table if it doesn't already exist (PostgreSQL only)."""
    exists = conn.execute(text(
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_name = :tbl AND column_name = :col"
    ), {"tbl": table, "col": column}).fetchone()
    if exists is None:
        # Check the table itself exists before trying to alter it
        tbl_exists = conn.execute(text(
            "SELECT 1 FROM information_schema.tables WHERE table_name = :tbl"
        ), {"tbl": table}).fetchone()
        if tbl_exists:
            safe_tbl = quoted_name(table, quote=True)
            safe_col = quoted_name(column, quote=True)
            conn.execute(text(f"ALTER TABLE {safe_tbl} ADD COLUMN IF NOT EXISTS {safe_col} {col_type}"))
            print(f"   added column {table}.{column} ({col_type})")


def _archive_table(conn, table: str) -> None:
    """
    Rename an incompatible legacy table to <table>_legacy (keeping its data) so create_all()
    can build the current schema. Indexes and owned sequences are renamed too, because their
    names are schema-global in PostgreSQL and would clash with the new table's.
    """
    exists = conn.execute(text(
        "SELECT 1 FROM information_schema.tables WHERE table_schema = current_schema() AND table_name = :t"
    ), {"t": table}).fetchone()
    if not exists:
        return
    taken = {r[0] for r in conn.execute(text("SELECT relname FROM pg_class")).fetchall()}
    suffix, n = "_legacy", 1
    while f"{table}{suffix}" in taken:
        n += 1
        suffix = f"_legacy{n}"
    q = engine.dialect.identifier_preparer.quote
    seqs = [r[0] for r in conn.execute(text(
        "SELECT s.relname FROM pg_class s JOIN pg_depend d ON d.objid = s.oid "
        "JOIN pg_class t ON d.refobjid = t.oid WHERE s.relkind = 'S' AND t.relname = :t"
    ), {"t": table}).fetchall()]
    idxs = [r[0] for r in conn.execute(text(
        "SELECT indexname FROM pg_indexes WHERE schemaname = current_schema() AND tablename = :t"
    ), {"t": table}).fetchall()]
    conn.execute(text(f"ALTER TABLE {q(table)} RENAME TO {q(table + suffix)}"))
    for name in idxs:
        conn.execute(text(f"ALTER INDEX {q(name)} RENAME TO {q((name + suffix)[:63])}"))
    for name in seqs:
        conn.execute(text(f"ALTER SEQUENCE {q(name)} RENAME TO {q((name + suffix)[:63])}"))
    print(f"   archived incompatible legacy table {table} → {table + suffix} (data kept)")


def _archive_incompatible_tables() -> None:
    """Archive existing tables whose integer primary key is stored as another type (e.g. TEXT ids)."""
    if _is_sqlite:
        return
    from sqlalchemy import Integer, inspect
    insp = inspect(engine)
    existing = set(insp.get_table_names())
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if table.name not in existing:
                continue
            db_cols = {c["name"]: c for c in insp.get_columns(table.name)}
            for col in table.primary_key.columns:
                info = db_cols.get(col.name)
                if isinstance(col.type, Integer) and (info is None or "INT" not in str(info["type"]).upper()):
                    _archive_table(conn, table.name)
                    break


def _column_default_sql(col):
    """Server-side DEFAULT used when adding a missing column, so existing rows get a value."""
    from sqlalchemy import Boolean, Date, DateTime, Float, Integer, Numeric, String, Text
    d = col.default
    if d is not None and getattr(d, "is_scalar", False):
        v = d.arg
        if isinstance(v, bool):
            return ("1" if v else "0") if _is_sqlite else ("TRUE" if v else "FALSE")
        if isinstance(v, (int, float)):
            return repr(v)
        if isinstance(v, str):
            return "'" + v.replace("'", "''") + "'"
    if isinstance(col.type, DateTime) and d is not None:
        return "CURRENT_TIMESTAMP"
    if col.nullable:
        return None
    # NOT NULL without a scalar default: pick a neutral value so the column can be added to a populated table
    if isinstance(col.type, Boolean):
        return "0" if _is_sqlite else "FALSE"
    if isinstance(col.type, (Integer, Float, Numeric)):
        return "0"
    if isinstance(col.type, (String, Text)):
        return "''"
    if isinstance(col.type, DateTime):
        return "CURRENT_TIMESTAMP"
    if isinstance(col.type, Date):
        return "CURRENT_DATE"
    return None


def _sync_columns() -> None:
    """
    Bring tables created by older versions (or other tools) in line with the models:
      · add every model column that is missing (existing rows are back-filled with a default)
      · relax NOT NULL on leftover legacy columns the models don't know, so inserts don't fail
    Nothing is dropped or renamed; existing data is kept.
    """
    from sqlalchemy import inspect
    insp = inspect(engine)
    existing = set(insp.get_table_names())
    q = engine.dialect.identifier_preparer.quote
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if table.name not in existing:
                continue
            db_cols = {c["name"]: c for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name in db_cols or col.primary_key:
                    continue
                ddl = f"ALTER TABLE {q(table.name)} ADD COLUMN {q(col.name)} {col.type.compile(dialect=engine.dialect)}"
                # A nullable additive FK safely applies to existing rows; for a legacy
                # NOT NULL column, defer constraint repair rather than inventing a value.
                if col.nullable:
                    for foreign_key in col.foreign_keys:
                        target = foreign_key.column
                        ddl += f" REFERENCES {q(target.table.name)} ({q(target.name)})"
                        if foreign_key.ondelete:
                            ddl += f" ON DELETE {foreign_key.ondelete}"
                        if foreign_key.onupdate:
                            ddl += f" ON UPDATE {foreign_key.onupdate}"
                default = _column_default_sql(col)
                if default is not None:
                    ddl += f" DEFAULT {default}"
                conn.execute(text(ddl))
                if col.index:
                    index_name = q(f"ix_{table.name}_{col.name}")
                    conn.execute(text(
                        f"CREATE INDEX IF NOT EXISTS {index_name} ON {q(table.name)} ({q(col.name)})"
                    ))
                print(f"   added missing column {table.name}.{col.name}")
            if _is_sqlite:
                continue  # SQLite cannot ALTER COLUMN; dev databases are always created fresh
            _align_column_types(conn, table, db_cols, q)
            model_cols = {c.name for c in table.columns}
            for name, info in db_cols.items():
                if name not in model_cols and not info.get("nullable", True) and info.get("default") is None:
                    conn.execute(text(f"ALTER TABLE {q(table.name)} ALTER COLUMN {q(name)} DROP NOT NULL"))
                    print(f"   relaxed NOT NULL on legacy column {table.name}.{name}")


def _align_column_types(conn, table, db_cols: dict, q) -> None:
    """Bring existing PostgreSQL columns in line with model type changes that are safe to apply in place.

    · text/varchar → TIME when the model now stores a SQL TIME (e.g. timesheets.start_time, previously
      VARCHAR(5) "08:00"); unparseable legacy strings become NULL instead of failing the migration.
    · VARCHAR(n) → VARCHAR(m) when the model widened the column (never narrows).
    """
    from sqlalchemy import String, Time
    for col in table.columns:
        info = db_cols.get(col.name)
        if info is None:
            continue
        db_type = info["type"]
        db_is_text = isinstance(db_type, String)
        model_impl = getattr(col.type, "impl", col.type)
        model_impl = model_impl() if isinstance(model_impl, type) else model_impl
        if isinstance(model_impl, Time) and db_is_text:
            c = q(col.name)
            conn.execute(text(
                f"ALTER TABLE {q(table.name)} ALTER COLUMN {c} TYPE TIME USING "
                f"CASE WHEN btrim({c}) ~ '^([01]?[0-9]|2[0-3]):[0-5][0-9](:[0-5][0-9])?$' "
                f"THEN btrim({c})::time ELSE NULL END"
            ))
            print(f"   converted {table.name}.{col.name} to TIME")
            continue
        model_len = getattr(model_impl, "length", None) if isinstance(model_impl, String) else None
        db_len = getattr(db_type, "length", None)
        if model_len and db_is_text and db_len and db_len < model_len:
            conn.execute(text(f"ALTER TABLE {q(table.name)} ALTER COLUMN {q(col.name)} TYPE VARCHAR({int(model_len)})"))
            print(f"   widened {table.name}.{col.name} to VARCHAR({model_len})")


def _ensure_employee_user_link_uniqueness() -> None:
    """Repair legacy duplicate links and enforce one account per employee."""
    from sqlalchemy import inspect

    inspector = inspect(engine)
    if "employees" not in inspector.get_table_names():
        return
    existing_unique_link = any(
        constraint.get("column_names") == ["user_id"]
        for constraint in inspector.get_unique_constraints("employees")
    ) or any(
        index.get("unique") and index.get("column_names") == ["user_id"]
        for index in inspector.get_indexes("employees")
    )

    with engine.begin() as conn:
        duplicate_ids = conn.execute(text(
            "SELECT user_id FROM employees WHERE user_id IS NOT NULL "
            "GROUP BY user_id HAVING COUNT(*) > 1"
        )).scalars().all()
        for user_id in duplicate_ids:
            employee_ids = conn.execute(
                text(
                    "SELECT id FROM employees WHERE user_id = :user_id "
                    "ORDER BY CASE WHEN status = 'active' THEN 0 ELSE 1 END, id"
                ),
                {"user_id": user_id},
            ).scalars().all()
            for employee_id in employee_ids[1:]:
                conn.execute(
                    text("UPDATE employees SET user_id = NULL WHERE id = :employee_id"),
                    {"employee_id": employee_id},
                )
            print(f"   repaired duplicate employee links for user {user_id}")
        if not existing_unique_link:
            conn.execute(text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_employees_user_id "
                "ON employees (user_id) WHERE user_id IS NOT NULL"
            ))
            print("   added unique employee account link index")


def _backfill_client_side_not_applicable(conn) -> int:
    """0.8: verification cases of Werk / Dienst records have no client side. Cases made before that whose client side is
    still pending, linked to a Werk / Dienst package (directly or through the placement), get client_status
    'not_applicable' (an answered client side — confirmed / disputed — is kept as history); a case whose worker already
    confirmed then waits for the employer. Idempotent, SQLite and PostgreSQL."""
    tables = set(inspect(conn).get_table_names())
    if not {"verification_cases", "work_packages", "customer_contracts", "work_assignments"} <= tables:
        return 0
    werk_dienst = ("SELECT wp.id FROM work_packages wp LEFT JOIN customer_contracts cc ON cc.id = wp.customer_contract_id "
                   "WHERE COALESCE(cc.delivery_model, wp.delivery_model) IN ('werkvertrag', 'dienstvertrag')")
    changed = conn.execute(text(
        "UPDATE verification_cases SET client_status = 'not_applicable' WHERE client_status = 'pending' AND ("
        f"work_package_id IN ({werk_dienst}) OR (work_package_id IS NULL AND work_assignment_id IN ("
        f"SELECT wa.id FROM work_assignments wa WHERE wa.work_package_id IN ({werk_dienst}))))")).rowcount or 0
    conn.execute(text("UPDATE verification_cases SET status = 'awaiting_employer' WHERE client_status = 'not_applicable' "
                      "AND status = 'pending' AND worker_status = 'confirmed'"))
    return changed


def _backfill_customer_warehouse_links() -> None:
    """Copy legacy comma-separated client warehouse bindings into the normalized link table."""
    existing = set(inspect(engine).get_table_names())
    if not {"customers", "warehouses", "customer_warehouse_links"}.issubset(existing):
        return

    with engine.begin() as conn:
        customer_rows = conn.execute(text(
            "SELECT id, warehouse_codes FROM customers WHERE warehouse_codes IS NOT NULL"
        )).fetchall()
        known_codes = {
            str(row[0]).strip().upper()
            for row in conn.execute(text("SELECT code FROM warehouses")).fetchall()
            if row[0] is not None
        }
        insert_sql = (
            "INSERT OR IGNORE INTO customer_warehouse_links (customer_id, warehouse_code, created_at) "
            "VALUES (:customer_id, :warehouse_code, CURRENT_TIMESTAMP)"
            if _is_sqlite
            else "INSERT INTO customer_warehouse_links (customer_id, warehouse_code, created_at) "
                 "VALUES (:customer_id, :warehouse_code, CURRENT_TIMESTAMP) "
                 "ON CONFLICT (customer_id, warehouse_code) DO NOTHING"
        )
        for customer_id, warehouse_codes in customer_rows:
            for raw_code in str(warehouse_codes).replace(";", ",").split(","):
                warehouse_code = raw_code.strip().upper()
                if warehouse_code and warehouse_code in known_codes:
                    conn.execute(
                        text(insert_sql),
                        {"customer_id": customer_id, "warehouse_code": warehouse_code},
                    )


def _backfill_storno_entities(conn) -> int:
    """Stornorechnungen issued before they copied the company of the original invoice have no entity_id and fall out of
    that company's DATEV Buchungsstapel. Give them the original's company (DATEV routing only). Idempotent: only rows still
    without a company whose original has one. Their stored PDF and number stay as issued (GoBD) — review them with the
    tax adviser. The stornos it moves are listed in one AuditLog row: a month already delivered to the tax adviser
    without them would book them twice if it is exported again."""
    tables = inspect(conn).get_table_names()
    if "invoices" not in tables:
        return 0
    company = ("(SELECT e.code FROM legal_entities e WHERE e.id = o.entity_id)" if "legal_entities" in tables else "NULL")
    rows = conn.execute(text(
        f"SELECT s.id, s.invoice_no, s.issue_date, o.entity_id, {company} FROM invoices s JOIN invoices o ON o.id = s.cancels_id "
        "WHERE s.kind = 'storno' AND s.entity_id IS NULL AND o.entity_id IS NOT NULL ORDER BY s.issue_date, s.id")).fetchall()
    moved = []
    for storno_id, invoice_no, issue_date, entity_id, code in rows:
        if conn.execute(text("UPDATE invoices SET entity_id = :e WHERE id = :id AND entity_id IS NULL"),
                        {"e": entity_id, "id": storno_id}).rowcount:
            moved.append(f"{invoice_no or '#%s' % storno_id}（{str(issue_date or '')[:10]} → {code or '公司 #%s' % entity_id}）")
    if moved and "audit_logs" in tables:
        from backend.models.audit_log import AuditLog
        conn.execute(AuditLog.__table__.insert().values(
            username="system", user_display="系统（启动时修正）", action="storno_entity_backfill", target_table="invoices",
            detail=f"{len(moved)} 张冲红发票没有开票公司，已归到原发票的公司（只影响 DATEV 按公司导出，PDF 和编号不变）："
                   + "、".join(moved) + "。这些月份的 Buchungsstapel 如果已经交给税务师，重新导出会重复记账，请和税务师核对"))
    return len(moved)


def _backfill_employers(conn) -> dict:
    """The employer moved from the employee onto the employment contract (EmployeeContract.employer_entity_id) and onto the
    payslip (Payslip.entity_id). Rows from before get the employer recorded on the employee (employees.entity_id) — the only
    employer the system knew; an employee moved between companies by hand before this version keeps the new company on all
    old contracts (需确认: HR checks those contracts). Idempotent: only rows still without an employer whose employee has one;
    a payslip is left alone when the employee already has a payslip of that month and company."""
    tables = set(inspect(conn).get_table_names())
    if "employees" not in tables:
        return {}
    emp_entity = "(SELECT e.entity_id FROM employees e WHERE e.id = {t}.employee_id)"
    has_entity = "EXISTS (SELECT 1 FROM employees e WHERE e.id = {t}.employee_id AND e.entity_id IS NOT NULL)"
    out = {}
    for table, column in (("employee_contracts", "employer_entity_id"), ("payslips", "entity_id")):
        if table not in tables or column not in {c["name"] for c in inspect(conn).get_columns(table)}:
            continue
        sql = (f"UPDATE {table} SET {column} = {emp_entity.format(t=table)} "
               f"WHERE {column} IS NULL AND {has_entity.format(t=table)}")
        if table == "payslips":
            sql += (" AND NOT EXISTS (SELECT 1 FROM payslips p2 WHERE p2.period = payslips.period "
                    f"AND p2.employee_id = payslips.employee_id AND p2.entity_id = {emp_entity.format(t='payslips')})")
        n = conn.execute(text(sql)).rowcount or 0
        if n:
            out[table] = n
            print(f"   {table}: {n} row(s) got the employer recorded on the employee")
    return out


def _payslip_unique_per_employer(conn) -> None:
    """One payslip per month, employee and employer. PostgreSQL: drop the old one-per-employee constraint and enforce
    (period, employee_id, COALESCE(entity_id, 0)) — NULL (no company recorded) counts as one employer. SQLite keeps the
    constraint in the table definition: a database created before keeps one payslip per employee and month (multi-employer
    months need PostgreSQL, which production uses; payroll_cycle.legacy_payslip_unique, generate_payslips tolerates it)."""
    if _is_sqlite or "payslips" not in set(inspect(conn).get_table_names()):
        return
    conn.execute(text("ALTER TABLE payslips DROP CONSTRAINT IF EXISTS uq_payslip_period_emp"))
    conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_payslips_period_emp_employer "
                      "ON payslips (period, employee_id, COALESCE(entity_id, 0))"))


def _close_legacy_ended_placements(conn) -> list[tuple]:
    """F-P4: completed / cancelled placements saved before staffing._closing_day gave every closed placement an end date
    have effective_until NULL and read as open-ended — in the K2 overlap (a new placement of the person on the same package
    got 409 placement_overlap), the 0.3 rules and the WMS push window. Each gets its last recorded day (the latest work_date
    of a timesheet, clock event or operation record naming it), else its own first day; never before its first day (the
    date check). Data only, no schema change. Only rows still without an end date are touched, so only the first start
    after the release changes anything; the rows it changed are listed in one AuditLog row. SQLite and PostgreSQL (plain
    SQL; the computed day is handed back as the driver returned it). Returns [(id, status, new end)]."""
    tables = set(inspect(conn).get_table_names())
    if "work_assignments" not in tables:
        return []
    rows = conn.execute(text("SELECT id, status, effective_from FROM work_assignments WHERE effective_until IS NULL "
                             "AND status IN ('completed', 'cancelled') ORDER BY id")).all()
    if not rows:
        return []
    sources = [t for t in ("timesheets", "clock_events", "operation_logs")
               if t in tables and {"work_assignment_id", "work_date"} <= {c["name"] for c in inspect(conn).get_columns(t)}]
    last_sql = " UNION ALL ".join(f"SELECT MAX(work_date) AS d FROM {t} WHERE work_assignment_id = :i" for t in sources)
    changed = []
    for row_id, status, start in rows:
        last = conn.execute(text(f"SELECT MAX(d) FROM ({last_sql}) AS recorded"), {"i": row_id}).scalar() if sources else None
        # same type on both sides (SQLite: ISO text, PostgreSQL: date), so the later of the two is a plain comparison
        end = last if last is not None and str(last)[:10] > str(start)[:10] else start
        if conn.execute(text("UPDATE work_assignments SET effective_until = :e WHERE id = :i AND effective_until IS NULL"),
                        {"e": end, "i": row_id}).rowcount:
            changed.append((row_id, status, end, last is not None))
    if changed and "audit_logs" in tables:
        from backend.models.audit_log import AuditLog
        conn.execute(AuditLog.__table__.insert().values(
            username="system", user_display="系统（启动时修正）", action="staffing.assignment.legacy_end_backfill",
            target_table="work_assignments",
            detail=f"{len(changed)} 段已完成 / 已取消的驻场没有结束日（旧版本保存的），已补结束日：有工时、打卡或作业记录的按最后一个记录日，"
                   "没有记录的按开始日（F-P4）。"
                   + "、".join(f"#{i}（{'已完成' if s == 'completed' else '已取消'}，结束日 {str(e)[:10]}"
                              f"{'，最后记录日' if recorded else '，没有记录，按开始日'}）" for i, s, e, recorded in changed)))
    print(f"   work_assignments: {len(changed)} completed / cancelled placement(s) without an end date got one (F-P4)")
    return [(i, s, e) for i, s, e, _ in changed]


SOP_REVISION_IMMUTABLE_MESSAGE = "已发布的 SOP 版本不能修改或删除：请编辑草稿并发布新版本"
SOP_GUARD_LOCK_TIMEOUT = "5s"   # how long a start waits for the lock to create a missing trigger on sop_revisions


def install_sop_revision_guards(conn) -> None:
    """P0-5: a published SOP revision (sop_revisions row) is never changed or deleted — also not by a Core UPDATE / DELETE
    or SQL past the ORM guard (models.qualification). PostgreSQL: a BEFORE UPDATE OR DELETE row trigger that raises;
    SQLite: two BEFORE triggers with RAISE(ABORT). Idempotent (run at every start, after create_all made the table).
    The application only ever inserts revisions (publish / backfill_legacy) and links acknowledgements in sop_acks; a
    future data migration that must touch a revision drops the trigger for that run.
    PostgreSQL start-up never waits on sop_revisions: the function is replaced every time (no table lock), the trigger is
    only created when it is missing (no DROP TRIGGER, which would take ACCESS EXCLUSIVE behind every open reader during a
    rolling deploy), under a lock timeout (SOP_GUARD_LOCK_TIMEOUT) in a savepoint; on a timeout the start goes on and
    logs it (the next start creates it)."""
    dialect = conn.dialect.name
    if dialect == "postgresql":
        from sqlalchemy.exc import DBAPIError
        try:
            with conn.begin_nested():
                old_timeout = conn.execute(text("SELECT current_setting('lock_timeout')")).scalar()
                conn.execute(text("SELECT set_config('lock_timeout', :t, true)"), {"t": SOP_GUARD_LOCK_TIMEOUT})
                conn.execute(text(f"""
                    CREATE OR REPLACE FUNCTION sop_revisions_immutable() RETURNS trigger AS $$
                    BEGIN
                        RAISE EXCEPTION '{SOP_REVISION_IMMUTABLE_MESSAGE}';
                    END;
                    $$ LANGUAGE plpgsql"""))
                if conn.execute(text("SELECT 1 FROM pg_trigger WHERE tgname = 'trg_sop_revisions_immutable' "
                                     "AND tgrelid = 'sop_revisions'::regclass")).first() is None:
                    conn.execute(text("""
                        CREATE TRIGGER trg_sop_revisions_immutable
                        BEFORE UPDATE OR DELETE ON sop_revisions
                        FOR EACH ROW EXECUTE FUNCTION sop_revisions_immutable()"""))
                conn.execute(text("SELECT set_config('lock_timeout', :old, true)"), {"old": old_timeout})
        except DBAPIError as exc:
            code = getattr(exc.orig, "pgcode", None) or getattr(exc.orig, "sqlstate", None)
            if code != "55P03":   # lock_not_available: only the lock timeout is tolerated
                raise
            print("⚠  SOP 版本保护触发器这次没能装上（sop_revisions 表正被其他连接占用，等锁超时）：服务照常启动，"
                  "下次启动会再装；在此之前已发布的 SOP 版本仍由程序拦截修改")
    elif dialect == "sqlite":
        for event_name in ("UPDATE", "DELETE"):
            conn.execute(text(f"""
                CREATE TRIGGER IF NOT EXISTS trg_sop_revisions_no_{event_name.lower()}
                BEFORE {event_name} ON sop_revisions
                BEGIN
                    SELECT RAISE(ABORT, '{SOP_REVISION_IMMUTABLE_MESSAGE}');
                END"""))


@event.listens_for(Base.metadata, "after_create")
def _sop_revision_guards_on_create(target, connection, tables=(), **kw) -> None:  # noqa: ARG001
    """A database whose sop_revisions table create_all just made (a new deployment, a dev / test database) gets the
    guard right away; an existing one gets it in init_db."""
    if any(getattr(t, "name", None) == "sop_revisions" for t in tables or ()):
        install_sop_revision_guards(connection)


def init_db() -> None:
    """Create all tables (if not exist) and reconcile existing ones. Called at startup."""
    from backend.models import user, employee, supplier, warehouse, timesheet, container, clock, settlement, referral, commission, quotation, dispatch, message, integration, audit_log, operation, system_setting, personnel, website, finance, verification, domain, admin_workspace, staff_change, time_audit  # noqa: F401, hr_management
    from backend.services import time_audit as time_audit_service
    from backend.models import pay_gate as _pay_gate_tables  # noqa: F401  (0.1: quantity confirmations, back-pay release)
    _migrate_schema()
    _archive_incompatible_tables()
    # Create new referenced tables before adding nullable FK columns to legacy tables.
    Base.metadata.create_all(bind=engine)
    _sync_columns()
    # Working-time records are journaled from here on (append-only, hash-chained).
    time_audit_service.install_db_guards(engine)
    time_audit_service.register()
    _ensure_employee_user_link_uniqueness()
    with engine.begin() as conn:
        relax_staff_scope_target(conn)
    _backfill_customer_warehouse_links()
    with engine.begin() as conn:
        _backfill_client_side_not_applicable(conn)
    with engine.begin() as conn:
        _backfill_storno_entities(conn)
    with engine.begin() as conn:
        _backfill_employers(conn)
        _payslip_unique_per_employer(conn)
    with engine.begin() as conn:
        _close_legacy_ended_placements(conn)   # F-P4 (data only)
    with engine.begin() as conn:
        if "sop_revisions" in set(inspect(conn).get_table_names()):
            install_sop_revision_guards(conn)
    _seed_departments()


def _seed_departments() -> None:
    """部门主数据: an empty department table gets the structure decided on 2026-11-14 (services/departments.SEED)."""
    from backend.services.departments import backfill_roles, ensure_seed
    from backend.services.positions import backfill_titles, ensure_seed as ensure_positions
    db = Session(bind=engine)          # the module's engine at call time (tests swap it)
    try:
        changed = [ensure_seed(db), bool(backfill_roles(db)),
                   ensure_positions(db), bool(backfill_titles(db))]   # 职位表 (docs/花名册主数据与出入口.md)
        if any(changed):
            db.commit()
    except IntegrityError:
        db.rollback()          # another worker seeded at the same moment
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def seed_data() -> None:
    """Seed default data (7 users, 5 suppliers, 10 warehouses)."""
    from backend.seed.init_data import run_seed
    db = SessionLocal()
    try:
        run_seed(db)
        db.commit()
        from backend.services import settings_store
        settings_store.load(db)
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
