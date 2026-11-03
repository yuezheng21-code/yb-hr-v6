"""模式切换报告 — run once on production before 0.10 goes live (docs/实施总计划_打卡人员与WMS.md 0.10). Read only.

    cd wms && python scripts/mode_switch_report.py            # Chinese text, every warehouse
    cd wms && python scripts/mode_switch_report.py --json     # the same as JSON
    cd wms && python scripts/mode_switch_report.py --slug dtm9

Uses the deployment's own settings (DATABASE_URL, WMS_JWT_SECRET, WMS_ENCRYPTION_KEY). It opens one database session,
only reads, and rolls back at the end; it never commits. Exit code 0 = every warehouse clean, 1 = open items to decide.
The logic is ext/modeswitch.py (the platform PUT runs the same checklist on later mode changes)."""
from __future__ import annotations

import argparse
import json
import os
import sys

WMS_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="WMS 模式切换报告（只读）")
    parser.add_argument("--json", action="store_true", help="JSON instead of text")
    parser.add_argument("--slug", default="", help="only this warehouse")
    args = parser.parse_args(argv)
    os.chdir(WMS_DIR)  # main mounts ./static
    if WMS_DIR not in sys.path:
        sys.path.insert(0, WMS_DIR)
    import main as wms
    from ext import modeswitch
    with wms.SessionLocal() as db:
        try:
            rows = modeswitch.report(db, args.slug or None)
        finally:
            db.rollback()  # read only: nothing this run touched is kept
    print(json.dumps(rows, ensure_ascii=False, indent=2) if args.json else modeswitch.render_text(rows))
    return 0 if all(r["clean"] for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
