"""模式切换报告 — run once on production before 0.10 goes live (docs/实施总计划_打卡人员与WMS.md 0.10). Read only.

    cd wms && python scripts/mode_switch_report.py            # Chinese text, every warehouse
    cd wms && python scripts/mode_switch_report.py --json     # the same as JSON
    cd wms && python scripts/mode_switch_report.py --slug dtm9

Uses the deployment's own settings (DATABASE_URL, WMS_JWT_SECRET, WMS_ENCRYPTION_KEY). Exit code 0 = every warehouse
clean, 1 = open items to decide, 2 = the database is older than this program (a table or column is missing; nothing was
changed). The logic is ext/modeswitch.py (the platform PUT runs the same checklist on later mode changes).

Read only, for real (checker finding wms-4):
  · WMS_SKIP_BOOTSTRAP=1 is set before main is imported, so the import touches nothing: no create_all, no added
    columns, no legacy clean-ups, no first-admin bootstrap, no admin password reset, no demo seed — whatever
    WMS_BOOTSTRAP_* / WMS_ADMIN_RESET_* / WMS_SEED_DEMO_DATA_ON_BOOT say;
  · the report runs on its own connection that the database itself keeps read-only: SQLite PRAGMA query_only=ON,
    PostgreSQL SET TRANSACTION READ ONLY (and default_transaction_read_only=on for the connection). A write would fail
    instead of being kept; the session is rolled back at the end and never committed.
So it can run against production before the new release is deployed: the schema stays as it is. If that old schema
lacks a column this release reads, the report stops with exit code 2 and says so (run it again after the deploy)."""
from __future__ import annotations

import argparse
import json
import os
import sys

WMS_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MISSING_SCHEMA = ("数据库结构比这版程序旧（缺表或缺列），报告没有改任何东西：{err}\n"
                  "请在新版本部署（部署时自动补列）之后再跑一次，或在一份新版本的数据库副本上跑。")


def read_only_engine(url: str):
    """A separate engine (no pool, closed at the end) whose every connection / transaction is read-only."""
    from sqlalchemy import create_engine, event
    from sqlalchemy.pool import NullPool
    if url.startswith("sqlite"):
        engine = create_engine(url, poolclass=NullPool, connect_args={"check_same_thread": False})

        @event.listens_for(engine, "connect")
        def _query_only(dbapi_conn, _record):  # noqa: ANN001
            dbapi_conn.execute("PRAGMA query_only=ON")
    else:
        engine = create_engine(url, poolclass=NullPool, connect_args={"options": "-c default_transaction_read_only=on"})

        @event.listens_for(engine, "begin")
        def _read_only(conn):  # noqa: ANN001
            conn.exec_driver_sql("SET TRANSACTION READ ONLY")
    return engine


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="WMS 模式切换报告（只读）")
    parser.add_argument("--json", action="store_true", help="JSON instead of text")
    parser.add_argument("--slug", default="", help="only this warehouse")
    args = parser.parse_args(argv)
    os.chdir(WMS_DIR)  # main mounts ./static
    if WMS_DIR not in sys.path:
        sys.path.insert(0, WMS_DIR)
    previous = os.environ.get("WMS_SKIP_BOOTSTRAP")
    os.environ["WMS_SKIP_BOOTSTRAP"] = "1"  # read before import: main then never writes schema or data
    try:
        import main as wms
    finally:  # main reads it at import only; a caller in the same process (tests) keeps its own setting
        if previous is None:
            os.environ.pop("WMS_SKIP_BOOTSTRAP", None)
        else:
            os.environ["WMS_SKIP_BOOTSTRAP"] = previous
    from sqlalchemy.exc import OperationalError, ProgrammingError
    from sqlalchemy.orm import Session
    from ext import modeswitch
    if wms.DATABASE_URL.startswith("sqlite") and (":memory:" in wms.DATABASE_URL or wms.DATABASE_URL.rstrip("/") == "sqlite:"):
        print("内存数据库没法另开一个只读连接：请把 DATABASE_URL 指向数据库文件或 PostgreSQL", file=sys.stderr)
        return 2
    engine = read_only_engine(wms.DATABASE_URL)
    try:
        with Session(bind=engine, expire_on_commit=False) as db:
            try:
                rows = modeswitch.report(db, args.slug or None)
            except (OperationalError, ProgrammingError) as exc:
                err = (str(getattr(exc, "orig", exc)).splitlines() or [""])[0]
                if "no such" not in err and "does not exist" not in err:  # not a missing table / column (SQLite / PostgreSQL)
                    raise
                print(MISSING_SCHEMA.format(err=err), file=sys.stderr)
                return 2
            finally:
                db.rollback()  # read only: nothing this run touched is kept
    finally:
        engine.dispose()
    print(json.dumps(rows, ensure_ascii=False, indent=2) if args.json else modeswitch.render_text(rows))
    return 0 if all(r["clean"] for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
