"""Offline tenant provisioning; no public self-service registration endpoint."""
import argparse
import getpass
from sqlalchemy import select

import main

parser = argparse.ArgumentParser(description="Provision a WMS warehouse tenant and its first admin")
parser.add_argument("--slug", required=True, help="Stable login code, e.g. partner-warehouse-a")
parser.add_argument("--name", required=True, help="Warehouse name")
parser.add_argument("--admin", required=True, help="Initial admin username")
parser.add_argument("--admin-name", required=True, help="Initial admin display name")
args = parser.parse_args()
password = getpass.getpass("Initial admin password (12+ characters): ")
if len(password) < 12:
    raise SystemExit("Password must contain at least 12 characters")
with main.SessionLocal() as db:
    slug = args.slug.strip().lower()
    if main.WMS_INSTANCE_SLUG and slug != main.WMS_INSTANCE_SLUG:
        raise SystemExit("Tenant slug must match WMS_INSTANCE_SLUG for this warehouse instance")
    if db.scalar(select(main.Tenant).where(main.Tenant.slug == slug)):
        raise SystemExit("Tenant slug already exists")
    tenant = main.Tenant(slug=slug, name=args.name.strip())
    db.add(tenant)
    db.flush()
    db.add(main.User(tenant_id=tenant.id, username=args.admin.strip(), display_name=args.admin_name.strip(),
                     password_hash=main.pwd.hash(password), role="admin"))
    db.commit()
print(f"Created tenant {slug} and admin {args.admin}.")
