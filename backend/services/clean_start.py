"""Clean start: remove every test account and all test data, keep the admin login and the reference data.

Run on boot through the environment variable PURGE_TEST_DATA:
    report              log what would be removed and kept; nothing changes
    confirm-<anything>  back up, then remove; once per distinct value (a later boot with the same value does nothing)

Kept: the admin login; system settings; group companies; legal minimum wages; position grades; the skill catalogue;
document templates; compliance obligations and advisors (with their contract files); UI translations; AI provider keys;
mailboxes; integration, WMS deployment and ingest keys; cost parameters and operation cost standards; the
seeded operation types, the seeded SOP templates (with their revisions and media) and the skill requirements that are not
tied to a work package.

Everything else (users other than admin, employees, suppliers, warehouses, customers, clock events, timesheets, the
working-time journal and its anchors, payroll, invoices, ...) is removed. On PostgreSQL every touched table is copied
first to the schema purge_backup_<UTC stamp> in the same database, all in one transaction: a failure leaves the data as it
was. Id sequences of emptied tables restart at 1. After the purge the demo / QA seed stays off for good (system setting
demo_seed = "off", read by run_seed)."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection, Engine

ENV = "PURGE_TEST_DATA"
KEEP_USERNAMES = ("admin",)
DEMO_SEED_KEY = "demo_seed"
MARKER_KEY = "test_data_purge"

KEEP_TABLES = frozenset({
    "system_settings", "legal_entities", "minimum_wage_rules", "position_grades", "skills", "doc_templates",
    "compliance_obligations", "external_advisors", "ui_sources", "ui_translations", "ai_provider_configs",
    "mail_accounts", "integration_configs", "wms_deployments", "ingest_sources",
    "cost_parameter_sets", "operation_cost_standards",
})
# Tables whose user triggers refuse UPDATE / DELETE / TRUNCATE (append-only journal, immutable SOP revisions): off for
# the purge only, inside its transaction.
GUARDED = ("time_record_audit", "sop_revisions")


def _metadata():
    import importlib
    import pkgutil

    import backend.models as models
    from backend.database import Base
    for mod in pkgutil.iter_modules(models.__path__):
        importlib.import_module(f"backend.models.{mod.name}")
    return Base.metadata


def _seeded_operation_codes() -> list[str]:
    from backend.seed.init_data import OPERATION_TYPES
    from backend.services.ops_ingest import RETURNS_CODES
    return sorted({t["code"] for t in OPERATION_TYPES} | set(RETURNS_CODES))


def _template_codes() -> list[str]:
    from backend.seed.handbook_sops import template_codes
    from backend.seed.reverse_sops import TEMPLATES
    return sorted({t["code"].strip().upper() for t in TEMPLATES} | set(template_codes()))


def _in(name: str, values, none=-1) -> tuple[str, dict]:
    values = list(values) or [none]   # NOT IN () is not valid SQL; a value no row has keeps the meaning
    keys = {f"{name}_{i}": v for i, v in enumerate(values)}
    return "(" + ", ".join(f":{k}" for k in keys) + ")", keys


def _advisor_files(conn: Connection) -> list[int]:
    ids: set[int] = set()
    for (raw,) in conn.execute(text("SELECT contract_file_ids FROM external_advisors WHERE contract_file_ids IS NOT NULL")):
        try:
            values = json.loads(raw) if str(raw).strip().startswith("[") else str(raw).split(",")
        except ValueError:
            values = []
        ids.update(int(v) for v in values if str(v).strip().isdigit())
    return sorted(ids)


def _partial(conn: Connection) -> dict[str, tuple[str, dict]]:
    """table → (WHERE of the rows to delete, parameters)."""
    users, p_users = _in("u", KEEP_USERNAMES)
    ops, p_ops = _in("op", _seeded_operation_codes())
    sops, p_sops = _in("sop", _template_codes())
    files, p_files = _in("f", _advisor_files(conn))
    kept_sop = f"SELECT id FROM sop_documents WHERE code IS NOT NULL AND UPPER(code) IN {sops}"
    return {
        "users": (f"username NOT IN {users}", p_users),
        "operation_types": (f"code NOT IN {ops}", p_ops),
        "skill_requirements": (
            "work_package_id IS NOT NULL OR skill_id NOT IN (SELECT id FROM skills) OR (operation_type_id IS NOT NULL "
            f"AND operation_type_id NOT IN (SELECT id FROM operation_types WHERE code IN {ops}))", p_ops),
        "sop_documents": (f"code IS NULL OR UPPER(code) NOT IN {sops}", p_sops),
        "sop_revisions": (f"sop_id NOT IN ({kept_sop})", p_sops),
        "sop_media": (f"sop_id NOT IN ({kept_sop})", p_sops),
        "file_blobs": (
            f"id NOT IN (SELECT file_id FROM sop_documents WHERE file_id IS NOT NULL AND id IN ({kept_sop})) "
            f"AND id NOT IN (SELECT file_id FROM sop_revisions WHERE file_id IS NOT NULL AND sop_id IN ({kept_sop})) "
            f"AND id NOT IN (SELECT file_id FROM sop_media WHERE file_id IS NOT NULL AND sop_id IN ({kept_sop})) "
            f"AND id NOT IN {files}", {**p_sops, **p_files}),
    }


def plan(conn: Connection) -> dict:
    """What a purge would do: per table rows to delete and rows kept, users kept / removed, unknown tables."""
    metadata = _metadata()
    present = set(inspect(conn).get_table_names())
    partial = _partial(conn)
    tables: dict[str, dict] = {}
    for table in metadata.sorted_tables:
        name = table.name
        if name not in present:
            continue
        total = conn.execute(text(f'SELECT COUNT(*) FROM "{name}"')).scalar_one()
        if name in KEEP_TABLES:
            tables[name] = {"action": "keep", "delete": 0, "keep": total}
        elif name in partial:
            where, params = partial[name]
            gone = conn.execute(text(f'SELECT COUNT(*) FROM "{name}" WHERE {where}'), params).scalar_one()
            tables[name] = {"action": "partial", "delete": gone, "keep": total - gone}
        else:
            tables[name] = {"action": "purge", "delete": total, "keep": 0}
    users, p_users = _in("u", KEEP_USERNAMES)
    kept = [dict(r._mapping) for r in conn.execute(
        text(f"SELECT username, role, is_active FROM users WHERE username IN {users}"), p_users)]
    removed = [r[0] for r in conn.execute(
        text(f"SELECT username FROM users WHERE username NOT IN {users} ORDER BY username"), p_users)]
    return {
        "tables": tables,
        "kept_users": kept,
        "removed_users": len(removed),
        "removed_user_sample": removed[:60],
        "unknown_tables": sorted(present - set(metadata.tables)),
        "rows_to_delete": sum(t["delete"] for t in tables.values()),
        "wms_links": _wms_links(conn, present),
    }


def _wms_links(conn: Connection, present: set) -> dict:
    """Which WMS this HR talks to (addresses and names only, never keys): deployments are kept, instances go."""
    out = {}
    for table, cols in (("wms_deployments", "name, base_url, active, is_default"),
                        ("wms_instances", "name, warehouse_code, base_url, tenant_slug, active")):
        if table in present:
            out[table] = [dict(r._mapping) for r in conn.execute(text(f"SELECT {cols} FROM {table} ORDER BY id"))]
    return out


def _guard_admin(report: dict) -> None:
    admin = next((u for u in report["kept_users"] if u["username"] == "admin"), None)
    if admin is None or admin["role"] != "admin":
        raise RuntimeError("purge refused: no admin login with role admin; it would lock everyone out")


def _sequence_reset(conn: Connection, name: str) -> None:
    seq = conn.execute(text("SELECT pg_get_serial_sequence(:t, 'id')"), {"t": name}).scalar()
    if seq:
        conn.execute(text("SELECT setval(CAST(:s AS regclass), 1, false)"), {"s": seq})


def purge(conn: Connection, value: str, now: Optional[datetime] = None) -> dict:
    """Back up and remove in the caller's transaction; returns the plan that was carried out plus the backup schema."""
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    report = plan(conn)
    _guard_admin(report)
    pg = conn.dialect.name == "postgresql"
    partial = _partial(conn)
    touched = [n for n, t in report["tables"].items() if t["action"] != "keep" and t["delete"]]
    backup = None
    if pg:
        backup = f"purge_backup_{now:%Y%m%d_%H%M%S}"
        conn.execute(text(f'CREATE SCHEMA "{backup}"'))
        for name in touched:
            conn.execute(text(f'CREATE TABLE "{backup}"."{name}" AS TABLE public."{name}"'))
        for name in GUARDED:
            if name in report["tables"]:
                conn.execute(text(f'ALTER TABLE "{name}" DISABLE TRIGGER USER'))
    users, p_users = _in("u", KEEP_USERNAMES)
    conn.execute(text(f"UPDATE users SET bound_supplier_id = NULL, manager_user_id = NULL WHERE username IN {users}"),
                 p_users)
    for name in reversed(list(report["tables"])):          # children before parents
        entry = report["tables"][name]
        if entry["action"] == "keep" or not entry["delete"]:
            continue
        if entry["action"] == "partial":
            where, params = partial[name]
            conn.execute(text(f'DELETE FROM "{name}" WHERE {where}'), params)
        else:
            conn.execute(text(f'DELETE FROM "{name}"'))
            if pg:
                _sequence_reset(conn, name)
    if pg:
        for name in GUARDED:
            if name in report["tables"]:
                conn.execute(text(f'ALTER TABLE "{name}" ENABLE TRIGGER USER'))
    done = {"value": value, "at": now.isoformat() + "Z", "backup_schema": backup,
            "rows_deleted": report["rows_to_delete"], "removed_users": report["removed_users"]}
    for key, payload in ((DEMO_SEED_KEY, "off"), (MARKER_KEY, done)):
        params = {"k": key, "v": json.dumps(payload, ensure_ascii=False), "by": "purge", "at": now}
        if conn.execute(text("SELECT 1 FROM system_settings WHERE key = :k"), params).first():
            conn.execute(text("UPDATE system_settings SET value = :v, updated_by = :by, updated_at = :at WHERE key = :k"),
                         params)
        else:
            conn.execute(text("INSERT INTO system_settings (key, value, updated_by, updated_at) VALUES (:k, :v, :by, :at)"),
                         params)
    return {**report, "backup_schema": backup}


def already_done(conn: Connection, value: str) -> bool:
    raw = conn.execute(text("SELECT value FROM system_settings WHERE key = :k"), {"k": MARKER_KEY}).scalar()
    try:
        return bool(raw) and json.loads(raw).get("value") == value
    except (ValueError, AttributeError):
        return False


def demo_seed_enabled(db) -> bool:
    """False once a purge ran: run_seed then adds no demo / QA users, suppliers, warehouses, employees or activity."""
    from backend.models.system_setting import SystemSetting
    row = db.get(SystemSetting, DEMO_SEED_KEY)
    try:
        return row is None or json.loads(row.value or "null") != "off"
    except ValueError:
        return True


def _print(report: dict, title: str) -> None:
    print(f"🧹 {title}: {report['rows_to_delete']} rows, {report['removed_users']} users removed; "
          f"kept users {[u['username'] for u in report['kept_users']]}")
    for name, t in report["tables"].items():
        if t["delete"] or t["action"] == "partial":
            print(f"   {t['action']:<7} {name}: delete {t['delete']}, keep {t['keep']}")
    print(f"   kept tables: " + ", ".join(f"{n}={t['keep']}" for n, t in report["tables"].items() if t["action"] == "keep"))
    print(f"   removed users (first 60): {', '.join(report['removed_user_sample'])}")
    for table, rows in report.get("wms_links", {}).items():
        print(f"   {table}: {rows}")
    if report["unknown_tables"]:
        print(f"   not touched (not in the data model): {', '.join(report['unknown_tables'])}")
    if report.get("backup_schema"):
        print(f"   backup: schema {report['backup_schema']} (drop it once the clean start is confirmed)")


def run_on_boot(engine: Engine) -> Optional[dict]:
    """PURGE_TEST_DATA=report logs the plan; confirm-<x> purges once per value. Never raises (start-up goes on)."""
    value = os.environ.get(ENV, "").strip()
    if not value:
        return None
    try:
        if value == "report":
            with engine.connect() as conn:
                report = plan(conn)
            _print(report, "Test data purge — report only")
            return report
        if not value.startswith("confirm-"):
            print(f"🧹 {ENV}={value!r} ignored: use 'report' or 'confirm-<date>'")
            return None
        with engine.begin() as conn:
            if already_done(conn, value):
                print(f"🧹 Test data purge {value!r} already done; remove {ENV}")
                return None
            report = purge(conn, value)
        _print(report, "Test data purge — done")
        return report
    except Exception as exc:   # the transaction rolled back: nothing changed
        print(f"❌ Test data purge failed, nothing changed: {type(exc).__name__}: {exc}")
        return None


# ── Tables of an earlier version that the data model no longer has (the report lists them as "not touched") ──
LEGACY_ENV = "PURGE_LEGACY_TABLES"
LEGACY_MARKER_KEY = "legacy_tables_dropped"
LEGACY_TABLES = ("doc_connections", "doc_sync_logs", "message_channels", "message_logs", "paper_transcripts",
                 "permissions", "role_permissions", "roles")


def drop_legacy(conn: Connection, value: str, now: Optional[datetime] = None) -> dict:
    """Copy the legacy tables present (and still outside the data model) to schema legacy_backup_<UTC stamp>, then drop
    them in one statement; PostgreSQL only, in the caller's transaction. Returns {tables, rows, backup_schema}."""
    if conn.dialect.name != "postgresql":
        raise RuntimeError("legacy tables are dropped on PostgreSQL only")
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    present = set(inspect(conn).get_table_names())
    tables = [t for t in LEGACY_TABLES if t in present and t not in _metadata().tables]
    rows = {t: conn.execute(text(f'SELECT COUNT(*) FROM "{t}"')).scalar_one() for t in tables}
    backup = f"legacy_backup_{now:%Y%m%d_%H%M%S}"
    # foreign keys from tables that stay (e.g. an old users.role_id → roles): only the constraint goes, the column and its
    # values stay; the definition is kept in the marker
    outside = [dict(r._mapping) for r in conn.execute(text(
        "SELECT c.conrelid::regclass::text AS on_table, c.conname AS name, pg_get_constraintdef(c.oid) AS definition "
        "FROM pg_constraint c WHERE c.contype = 'f' AND c.confrelid::regclass::text = ANY(:legacy) "
        "AND NOT (c.conrelid::regclass::text = ANY(:legacy)) ORDER BY 1, 2"), {"legacy": tables})] if tables else []
    if tables:
        conn.execute(text(f'CREATE SCHEMA "{backup}"'))
        for t in tables:
            conn.execute(text(f'CREATE TABLE "{backup}"."{t}" AS TABLE public."{t}"'))
        for fk in outside:
            conn.execute(text(f'ALTER TABLE {fk["on_table"]} DROP CONSTRAINT "{fk["name"]}"'))
        conn.execute(text("DROP TABLE " + ", ".join(f'public."{t}"' for t in tables)))
    payload = json.dumps({"value": value, "at": now.isoformat() + "Z", "tables": rows, "backup_schema": backup if tables else None,
                          "dropped_foreign_keys": outside})
    params = {"k": LEGACY_MARKER_KEY, "v": payload, "by": "purge", "at": now}
    if conn.execute(text("SELECT 1 FROM system_settings WHERE key = :k"), params).first():
        conn.execute(text("UPDATE system_settings SET value = :v, updated_by = :by, updated_at = :at WHERE key = :k"), params)
    else:
        conn.execute(text("INSERT INTO system_settings (key, value, updated_by, updated_at) VALUES (:k, :v, :by, :at)"), params)
    return {"tables": rows, "backup_schema": backup if tables else None, "dropped_foreign_keys": outside}


def drop_legacy_on_boot(engine: Engine) -> Optional[dict]:
    """PURGE_LEGACY_TABLES=confirm-<x>: back up and drop the legacy tables, once per value. Never raises."""
    value = os.environ.get(LEGACY_ENV, "").strip()
    if not value.startswith("confirm-"):
        return None
    try:
        with engine.begin() as conn:
            raw = conn.execute(text("SELECT value FROM system_settings WHERE key = :k"), {"k": LEGACY_MARKER_KEY}).scalar()
            if raw and json.loads(raw).get("value") == value:
                print(f"🧹 Legacy tables {value!r} already dropped; remove {LEGACY_ENV}")
                return None
            done = drop_legacy(conn, value)
        print(f"🧹 Legacy tables dropped: {done['tables']}; backup schema {done['backup_schema']}; foreign keys from kept "
              f"tables removed (columns kept): {[(fk['on_table'], fk['name']) for fk in done['dropped_foreign_keys']]}")
        return done
    except Exception as exc:
        print(f"❌ Legacy tables not dropped, nothing changed: {type(exc).__name__}: {exc}")
        return None
