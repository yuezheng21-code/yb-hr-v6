"""Clean start of a warehouse instance: remove every test account and all test data, keep the warehouse (tenant) with its
HR pairing and its admin logins.

Run on boot through the environment variable WMS_PURGE_TEST_DATA:
    report              log what would be removed and kept; nothing changes
    confirm-<anything>  back up, then remove; once per distinct value (a later boot with the same value does nothing)

Kept: the tenant of this instance (WMS_INSTANCE_SLUG, else WMS_BOOTSTRAP_TENANT) with its HR link, mode and keys; its
users with role admin; its AI provider keys, UI strings and translations, page layouts, HR sync settings, printer
profiles and the default grading standard. Everything else (other tenants, every other user, clients, SKUs, stock,
inbound / outbound orders, tasks, work orders, returns, billing, connectors, webhooks, API keys, HR snapshots, ...) is
removed. On PostgreSQL every touched table is copied first to the schema purge_backup_<UTC stamp> of the same database,
all in one transaction: a failure leaves the data as it was. After the purge the demo seed (WMS_SEED_DEMO_DATA_ON_BOOT)
stays off for this tenant."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection

ENV = "WMS_PURGE_TEST_DATA"
MARKER_KEY = "clean_start"   # wms_ui_layouts row of the kept tenant
TENANT_TABLES = ("wms_ai_provider_configs", "wms_ui_strings", "wms_ui_layouts", "wms_hr_sync_state",
                 "wms_printer_profiles")


def instance_slug() -> str:
    from main import WMS_INSTANCE_SLUG
    return (WMS_INSTANCE_SLUG or os.getenv("WMS_BOOTSTRAP_TENANT", "")).strip().lower()


def _rules(tenant_id: str) -> dict[str, str]:
    """table → WHERE of the rows to delete (parameter :t = the kept tenant)."""
    other = "tenant_id IS NOT NULL AND tenant_id <> '' AND tenant_id <> :t"
    rules = {name: other for name in TENANT_TABLES}
    rules.update({
        "wms_tenants": "id <> :t",
        "wms_users": "tenant_id <> :t OR role <> 'admin'",
        "wms_ui_translations": f"string_id IN (SELECT id FROM wms_ui_strings WHERE {other})",
        "wms_grade_standards": "tenant_id <> :t OR client_code <> '' OR work_package_code <> ''",
    })
    return rules


def plan(conn: Connection, slug: str) -> dict:
    from main import Base
    tenant = conn.execute(text("SELECT id, name FROM wms_tenants WHERE slug = :s"), {"s": slug}).first()
    if tenant is None:
        raise RuntimeError(f"purge refused: tenant '{slug}' does not exist")
    tid = tenant[0]
    rules = _rules(tid)
    present = set(inspect(conn).get_table_names())
    tables: dict[str, dict] = {}
    for table in Base.metadata.sorted_tables:
        name = table.name
        if name not in present:
            continue
        total = conn.execute(text(f'SELECT COUNT(*) FROM "{name}"')).scalar_one()
        if name in rules:
            gone = conn.execute(text(f'SELECT COUNT(*) FROM "{name}" WHERE {rules[name]}'), {"t": tid}).scalar_one()
            tables[name] = {"action": "partial", "delete": gone, "keep": total - gone}
        else:
            tables[name] = {"action": "purge", "delete": total, "keep": 0}
    kept = [r[0] for r in conn.execute(text(
        "SELECT username FROM wms_users WHERE tenant_id = :t AND role = 'admin' ORDER BY username"), {"t": tid})]
    removed = [f"{r[0]}/{r[1]}" for r in conn.execute(text(
        "SELECT t.slug, u.username FROM wms_users u LEFT JOIN wms_tenants t ON t.id = u.tenant_id "
        "WHERE u.tenant_id <> :t OR u.role <> 'admin' ORDER BY 1, 2"), {"t": tid})]
    others = [r[0] for r in conn.execute(text("SELECT slug FROM wms_tenants WHERE id <> :t ORDER BY slug"), {"t": tid})]
    return {"tenant": {"id": tid, "slug": slug, "name": tenant[1]}, "tables": tables, "kept_users": kept,
            "removed_users": len(removed), "removed_user_sample": removed[:60], "removed_tenants": others,
            "unknown_tables": sorted(present - set(Base.metadata.tables)),
            "rows_to_delete": sum(t["delete"] for t in tables.values()),
            "hr_links": [dict(r._mapping) for r in conn.execute(text(   # addresses and codes only, never keys
                "SELECT slug, hr_url, erp_warehouse_code, erp_client_code, wms_mode, managed_by, hr_linked_at "
                "FROM wms_tenants ORDER BY slug"))]}


def purge(conn: Connection, slug: str, value: str, now: Optional[datetime] = None) -> dict:
    """Back up and remove in the caller's transaction; returns the plan carried out plus the backup schema."""
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    report = plan(conn, slug)
    if not report["kept_users"]:
        raise RuntimeError(f"purge refused: tenant '{slug}' has no admin; it would lock everyone out")
    tid = report["tenant"]["id"]
    rules = _rules(tid)
    pg = conn.dialect.name == "postgresql"
    backup = None
    if pg:
        backup = f"purge_backup_{now:%Y%m%d_%H%M%S}"
        conn.execute(text(f'CREATE SCHEMA "{backup}"'))
        for name, t in report["tables"].items():
            if t["delete"]:
                conn.execute(text(f'CREATE TABLE "{backup}"."{name}" AS TABLE public."{name}"'))
    for name in reversed(list(report["tables"])):          # children before parents
        if not report["tables"][name]["delete"]:
            continue
        if name in rules:
            conn.execute(text(f'DELETE FROM "{name}" WHERE {rules[name]}'), {"t": tid})
        else:
            conn.execute(text(f'DELETE FROM "{name}"'))
    done = json.dumps({"value": value, "at": now.isoformat() + "Z", "backup_schema": backup,
                       "rows_deleted": report["rows_to_delete"], "removed_users": report["removed_users"]})
    params = {"t": tid, "k": MARKER_KEY, "v": done, "at": now}
    if conn.execute(text("SELECT 1 FROM wms_ui_layouts WHERE tenant_id = :t AND key = :k"), params).first():
        conn.execute(text("UPDATE wms_ui_layouts SET value_json = :v, updated_by = 'purge', updated_at = :at "
                          "WHERE tenant_id = :t AND key = :k"), params)
    else:
        import uuid
        conn.execute(text("INSERT INTO wms_ui_layouts (id, tenant_id, key, value_json, updated_by, updated_at) "
                          "VALUES (:id, :t, :k, :v, 'purge', :at)"), {**params, "id": str(uuid.uuid4())})
    return {**report, "backup_schema": backup}


def marker(conn: Connection, slug: str) -> Optional[dict]:
    raw = conn.execute(text("SELECT l.value_json FROM wms_ui_layouts l JOIN wms_tenants t ON t.id = l.tenant_id "
                            "WHERE t.slug = :s AND l.key = :k"), {"s": slug, "k": MARKER_KEY}).scalar()
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def _print(report: dict, title: str) -> None:
    print(f"🧹 {title} ({report['tenant']['slug']}): {report['rows_to_delete']} rows, {report['removed_users']} users "
          f"removed; kept admins {report['kept_users']}; other tenants removed {report['removed_tenants']}")
    for name, t in report["tables"].items():
        if t["delete"] or t["action"] == "partial":
            print(f"   {t['action']:<7} {name}: delete {t['delete']}, keep {t['keep']}")
    print(f"   removed users (first 60): {', '.join(report['removed_user_sample'])}")
    print(f"   tenants and their HR link: {report.get('hr_links')}")
    if report["unknown_tables"]:
        print(f"   not touched (not in the data model): {', '.join(report['unknown_tables'])}")
    if report.get("backup_schema"):
        print(f"   backup: schema {report['backup_schema']} (drop it once the clean start is confirmed)")


def run_on_boot(engine) -> Optional[dict]:
    """WMS_PURGE_TEST_DATA=report logs the plan; confirm-<x> purges once per value. Never raises (start-up goes on)."""
    value = os.getenv(ENV, "").strip()
    if not value:
        return None
    slug = instance_slug()
    try:
        if not slug:
            raise RuntimeError("set WMS_INSTANCE_SLUG (or WMS_BOOTSTRAP_TENANT) to name the tenant to keep")
        if value == "report":
            with engine.connect() as conn:
                report = plan(conn, slug)
            _print(report, "Test data purge — report only")
            return report
        if not value.startswith("confirm-"):
            print(f"🧹 {ENV}={value!r} ignored: use 'report' or 'confirm-<date>'")
            return None
        with engine.begin() as conn:
            if (marker(conn, slug) or {}).get("value") == value:
                print(f"🧹 Test data purge {value!r} already done; remove {ENV}")
                return None
            report = purge(conn, slug, value)
        _print(report, "Test data purge — done")
        return report
    except Exception as exc:   # the transaction rolled back: nothing changed
        print(f"❌ Test data purge failed, nothing changed: {type(exc).__name__}: {exc}")
        return None
