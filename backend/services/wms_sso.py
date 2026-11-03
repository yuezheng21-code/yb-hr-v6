"""Single sign-on into client-warehouse WMS deployments. HR is the account source: who may enter which
WMS with which role is decided here, and deactivating someone in HR revokes them in every WMS.

Default roles (unless a per-person override says otherwise): admin and warehouse / operations
managers → WMS admin; team leaders and workers → WMS worker (PDA, live board); client accounts only
with an override that names their WMS client code. Others have no WMS access.

People follow the warehouse (docs/HR与WMS仓库打通方案.md 2.3): a worker may enter only the WMS of a warehouse
they may work at today — home or secondary warehouse, or an active placement there (employee_site_codes,
the rule clocking, roll call and the WMS roster use); a team leader only at their site_warehouse_codes. A WMS
instance without an HR warehouse is open to HR admins and explicit per-person overrides only."""
from __future__ import annotations

import base64
import hashlib
import os
import secrets
import threading
from datetime import datetime, timedelta
from typing import Optional

import httpx
import jwt
from cryptography.fernet import Fernet
from sqlalchemy import select
from sqlalchemy.orm import Session

import backend.config as cfg
from backend.models.employee import Employee
from backend.models.user import User
from backend.models.wms_link import WmsInstance, WmsUserLink

WMS_ADMIN_ROLES = {"admin", "warehouse_manager", "operations_director", "regional_manager", "mgr", "wh"}
WMS_WORKER_ROLES = {"team_leader", "worker"}
TOKEN_SECONDS = 60


def _fernet() -> Fernet:
    seed = os.environ.get("WMS_LINK_KEY") or os.environ.get("SECRET_KEY") or cfg.JWT_SECRET
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(("wms-link:" + seed).encode()).digest()))


def encrypt_secret(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode()


def decrypt_secret(value: str) -> str:
    return _fernet().decrypt(value.encode()).decode()


def access_for(db: Session, user: User, inst: WmsInstance) -> tuple[Optional[str], Optional[str]]:
    """(wms role, client code) for this person at this WMS, or (None, None)."""
    if not user.is_active or not inst.active:
        return None, None
    link = db.scalar(select(WmsUserLink).where(WmsUserLink.instance_id == inst.id, WmsUserLink.user_id == user.id))
    if link:
        if link.role == "none" or (link.role == "client" and not link.client_code):
            return None, None
        return link.role, link.client_code if link.role == "client" else None
    if user.role == "admin":
        return "admin", None
    code = (inst.warehouse_code or "").strip().upper()
    if not code:
        return None, None  # no HR warehouse behind it: nobody's site — admins and explicit overrides only
    from backend.services.access import site_warehouse_codes
    visible = site_warehouse_codes(db, user)  # appointments / bindings; a team leader also works at their packages' sites
    if visible is not None and code not in visible:
        return None, None
    if user.role in WMS_ADMIN_ROLES:
        return "admin", None
    if user.role == "team_leader":
        # supervises on the PDA at the sites of their appointment only (site_warehouse_codes is never None for them)
        return ("worker", None) if visible is not None else (None, None)
    if user.role == "worker":
        return ("worker", None) if code in _worker_sites_today(db, user) else (None, None)
    return None, None


def _worker_sites_today(db: Session, user: User) -> set[str]:
    """Where this worker account may work today: employee_site_codes of its active employee record (home + secondary
    warehouses + an active placement there today). No active employee record → nowhere."""
    from backend.routers.clock import employee_site_codes
    from backend.services.access import business_date
    employee = db.scalar(select(Employee).where(Employee.user_id == user.id, Employee.status == "active"))
    return employee_site_codes(db, employee, business_date()) if employee is not None else set()


def _sign(inst: WmsInstance, claims: dict) -> str:
    now = datetime.utcnow()
    return jwt.encode({"iss": "yb-hr", "aud": inst.tenant_slug, "iat": now, "exp": now + timedelta(seconds=TOKEN_SECONDS),
                       "jti": secrets.token_hex(16), **claims}, decrypt_secret(inst.secret_cipher), algorithm="HS256")


def launch_url(db: Session, user: User, inst: WmsInstance, target: str) -> str:
    role, client_code = access_for(db, user, inst)
    if role is None:
        raise PermissionError("no access")
    employee = db.scalar(select(Employee).where(Employee.user_id == user.id))
    token = _sign(inst, {"sub": str(user.id), "username": user.username, "name": user.display_name or user.username,
                         "role": role, "employee_no": employee.emp_no if employee else "", "client_code": client_code or "",
                         "target": target})
    return f"{inst.base_url.rstrip('/')}/sso?t={token}"


def revoke(inst: WmsInstance, user_id: int) -> bool:
    try:
        r = httpx.post(f"{inst.base_url.rstrip('/')}/api/v2/sso/revoke", json={"token": _sign(inst, {"sub": str(user_id), "action": "revoke"})}, timeout=10)
        return r.status_code < 300
    except Exception:  # an unreachable WMS must not block HR; its sessions end within 10 h anyway
        return False


def _revoke_at(instances: list[WmsInstance], user_id: int, wait: bool) -> None:
    rows = [(i.id, i.base_url, i.tenant_slug, i.secret_cipher) for i in instances]

    def run():
        for iid, url, slug, cipher in rows:
            revoke(WmsInstance(id=iid, base_url=url, tenant_slug=slug, secret_cipher=cipher, name="", active=True), user_id)

    if wait:
        run()
    elif rows:
        threading.Thread(target=run, daemon=True).start()


def revoke_everywhere(db: Session, user_id: int, wait: bool = False) -> None:
    """Deactivated in HR → deactivated in every WMS (in the background unless wait)."""
    _revoke_at(db.scalars(select(WmsInstance).where(WmsInstance.active.is_(True))).all(), user_id, wait)


def revoke_lost(db: Session, user: User, wait: bool = False) -> None:
    """After a role, site or status change: end the person in every WMS they may no longer enter."""
    lost = [i for i in db.scalars(select(WmsInstance).where(WmsInstance.active.is_(True))).all() if access_for(db, user, i)[0] is None]
    _revoke_at(lost, user.id, wait)
