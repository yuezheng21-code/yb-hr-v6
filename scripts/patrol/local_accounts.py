"""Patrol, preparation: one account per role in a LOCAL check database, all with one local password.

The patrol signs in as every role. A local copy seeded for tests has no account for some roles (manager,
supplier, customer, chair ...) and unknown passwords for others. This gives every role an account and
writes the list the sweeps read.

    DATABASE_URL=postgresql://hr:hr@localhost/t18 python scripts/patrol/local_accounts.py --out accounts.json

It changes passwords and roles of test accounts, so it refuses any database that is not on this machine.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

import bcrypt

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

PASSWORD = "Local-check-2026"
# test accounts of the seed that are named after an office position: the role they stand for
SEEDED = {"test": "regional_manager", "test2": "chair", "testceo": "ceo", "test3": "operations_director"}
# roles the seed has no account for: (username, display name, role, account category)
ADDED = [("qa_mgr", "QA 经理", "mgr", "non_employee"), ("qa_sup", "QA 供应商", "sup", "supplier"), ("qa_client", "QA 甲方", "client", "client")]
# which account stands for which role, in the order the sweeps walk them
PREFERRED = {"admin": "r6admin", "hr": "qahr", "fin": "qafin", "office_admin": "qaoffice", "wh": "r8wh",
             "warehouse_manager": "test_warehouse_manager", "team_leader": "test_warehouse_leader", "worker": "testqa"}
ORDER = ["admin", "chair", "ceo", "operations_director", "regional_manager", "hr", "fin", "office_admin", "mgr", "wh",
         "warehouse_manager", "team_leader", "sup", "client", "worker"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    url = os.environ.get("DATABASE_URL", "")
    host = urlparse(url).hostname or ""
    if not url.startswith("postgresql") or host not in {"localhost", "127.0.0.1", "::1"}:
        print("refused: DATABASE_URL must be a PostgreSQL database on this machine (localhost)")
        return 2

    from backend.database import SessionLocal
    from backend.models.supplier import Supplier
    from backend.models.user import User

    hashed = bcrypt.hashpw(PASSWORD.encode(), bcrypt.gensalt()).decode()
    with SessionLocal() as db:
        for username, role in SEEDED.items():
            user = db.query(User).filter(User.username == username).first()
            if user:
                user.role = role
        supplier = db.query(Supplier).order_by(Supplier.id).first()
        site = db.query(User.bound_warehouse).filter(User.role == "warehouse_manager", User.bound_warehouse.isnot(None)).first()
        for username, name, role, category in ADDED:
            user = db.query(User).filter(User.username == username).first()
            if not user:
                user = User(username=username, password_hash=hashed, display_name=name, role=role, account_category=category)
                db.add(user)
            user.role, user.is_active = role, True
            if role == "sup":
                user.bound_supplier_id = supplier.id if supplier else None
            if role == "client":
                user.client_warehouses = site[0] if site else None
        db.flush()
        roles: dict[str, str] = {}
        for user in db.query(User).filter(User.is_active.is_(True)).order_by(User.id):
            user.password_hash = hashed
            if PREFERRED.get(user.role, user.username) == user.username:
                roles.setdefault(user.role, user.username)
        for role, username in PREFERRED.items():  # the preferred account is missing: any account of the role
            if role not in roles:
                other = db.query(User).filter(User.role == role, User.is_active.is_(True)).order_by(User.id).first()
                if other:
                    roles[role] = other.username
        db.commit()
    ordered = {role: roles[role] for role in ORDER if role in roles}
    Path(args.out).write_text(json.dumps({"password": PASSWORD, "roles": ordered}, ensure_ascii=False, indent=1))
    print(f"{len(ordered)} role(s): " + ", ".join(f"{r}={u}" for r, u in ordered.items()))
    missing = [r for r in ORDER if r not in ordered]
    if missing:
        print("no account for: " + ", ".join(missing))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
