"""Single sign-on into client-warehouse WMS deployments. HR is the account source: who may enter which
WMS with which role is decided here, and deactivating someone in HR revokes them in every WMS.

Default roles (unless a per-person override says otherwise): admin and warehouse / operations
managers → WMS admin; team leaders and workers → WMS worker (PDA, live board); client accounts only
with an override that names their WMS client code. Others have no WMS access.

People follow the warehouse (docs/HR与WMS仓库打通方案.md 2.3): a worker may enter only the WMS of a warehouse
they may work at today — services/sites.sites_on (home or secondary warehouse, or an active placement there; with the
switch 「只凭驻场进场」 on only the placement, 0.6), the rule clocking, roll call and the WMS roster use; a team leader only at their site_warehouse_codes and only with
an active employee record (the PDA account is the person's emp_no). A WMS instance without an HR warehouse is open to
HR admins and explicit per-person overrides only.

The sign-on token names our staff by emp_no (an account without an employee record: hr{user id}) and carries the
roster's short name — never the HR login name or the full name; only a client account keeps its own names."""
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
# a team leader works on the PDA as the person of their employee record (the WMS keys PDA accounts by emp_no)
TEAM_LEADER_NO_EMPLOYEE = "组长账号没有关联员工档案，进不了 PDA：请 HR 先关联员工档案"


def pda_employee(db: Session, user: User) -> Optional[Employee]:
    """The account's active employee record with an employee number, or None (no record, not active, no emp_no)."""
    employee = db.scalar(select(Employee).where(Employee.user_id == user.id, Employee.status == "active"))
    return employee if employee is not None and (employee.emp_no or "").strip() else None


def team_leader_without_employee(db: Session, user: User) -> bool:
    return user.role == "team_leader" and pda_employee(db, user) is None


def _fernet() -> Fernet:
    seed = os.environ.get("WMS_LINK_KEY") or os.environ.get("SECRET_KEY") or cfg.JWT_SECRET
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(("wms-link:" + seed).encode()).digest()))


def encrypt_secret(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode()


def decrypt_secret(value: str) -> str:
    return _fernet().decrypt(value.encode()).decode()


def access_for(db: Session, user: User, inst: WmsInstance) -> tuple[Optional[str], Optional[str]]:
    """(wms role, client code) for this person at this WMS, or (None, None). A team leader gets the PDA (WMS worker) only
    with an active employee record that has an employee number — by default and by override alike: the WMS refuses a
    PDA sign-on without one (TEAM_LEADER_NO_EMPLOYEE)."""
    if not user.is_active or not inst.active:
        return None, None
    link = db.scalar(select(WmsUserLink).where(WmsUserLink.instance_id == inst.id, WmsUserLink.user_id == user.id))
    if link:
        if link.role == "none" or (link.role == "client" and not link.client_code):
            return None, None
        if link.role == "worker" and team_leader_without_employee(db, user):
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
        # supervises on the PDA at the sites of their appointment only (site_warehouse_codes is never None for them),
        # as the person of their employee record
        return ("worker", None) if visible is not None and pda_employee(db, user) is not None else (None, None)
    if user.role == "worker":
        return ("worker", None) if code in _worker_sites_today(db, user) else (None, None)
    return None, None


def _worker_sites_today(db: Session, user: User) -> set[str]:
    """Where this worker account may work today: services/sites.sites_on of its active employee record (0.6 step 3:
    switch 「只凭驻场进场」 off → home + secondary warehouses + an active placement there today, as before; on → only a
    placement, or a secondary warehouse at a site without an AÜG package). No active employee record → nowhere."""
    from backend.services.access import business_date
    from backend.services.sites import sites_on
    employee = db.scalar(select(Employee).where(Employee.user_id == user.id, Employee.status == "active"))
    return sites_on(db, employee, business_date()) if employee is not None else set()


def _sign(inst: WmsInstance, claims: dict) -> str:
    now = datetime.utcnow()
    return jwt.encode({"iss": "yb-hr", "aud": inst.tenant_slug, "iat": now, "exp": now + timedelta(seconds=TOKEN_SECONDS),
                       "jti": secrets.token_hex(16), **claims}, decrypt_secret(inst.secret_cipher), algorithm="HS256")


def launch_url(db: Session, user: User, inst: WmsInstance, target: str) -> str:
    role, client_code = access_for(db, user, inst)
    if role is None:
        raise PermissionError("no access")
    from backend.services.wms_downlink import sso_account_ref, sso_display_name
    employee = db.scalar(select(Employee).where(Employee.user_id == user.id))
    # phase 2 (docs/HR与WMS仓库打通方案.md 2.6): our staff get the same short name (or only the emp_no) as the roster, never
    # the full name, and are named in the WMS by their emp_no (no employee record: hr{id}), never by their HR login name;
    # a client account (OMS portal, no worker data) keeps its account name
    if role == "client":
        name, username = user.display_name or user.username, user.username
    else:
        name = sso_display_name(db, user, employee)
        username = employee.emp_no if employee is not None and (employee.emp_no or "").strip() else sso_account_ref(user)
    token = _sign(inst, {"sub": str(user.id), "username": username, "name": name,
                         "role": role, "employee_no": employee.emp_no if employee else "", "client_code": client_code or "",
                         "target": target})
    return f"{inst.base_url.rstrip('/')}/sso?t={token}"


def revoke(inst: WmsInstance, user_id: int) -> bool:
    try:
        r = httpx.post(f"{inst.base_url.rstrip('/')}/api/v2/sso/revoke", json={"token": _sign(inst, {"sub": str(user_id), "action": "revoke"})}, timeout=10)
        return r.status_code < 300
    except Exception:  # an unreachable WMS must not block HR; its sessions end within 10 h anyway
        return False


def _revoke_at(instances: list[WmsInstance], user_id: int, wait: bool) -> list[str]:
    """Revoke at these WMS. With wait: synchronously, returning the names of the WMS that did not confirm (unreachable
    or refused); in the background: returns []."""
    rows = [(i.id, i.base_url, i.tenant_slug, i.secret_cipher, i.name or i.tenant_slug or str(i.id)) for i in instances]

    def run() -> list[str]:
        failed = []
        for iid, url, slug, cipher, label in rows:
            if not revoke(WmsInstance(id=iid, base_url=url, tenant_slug=slug, secret_cipher=cipher, name="", active=True), user_id):
                failed.append(label)
        return failed

    if wait:
        return run()
    if rows:
        threading.Thread(target=run, daemon=True).start()
    return []


def revoke_everywhere(db: Session, user_id: int, wait: bool = False) -> list[str]:
    """Deactivated in HR → deactivated in every WMS (in the background unless wait). With wait the call is synchronous
    and returns the WMS that did not confirm the revoke (the caller records a reminder; 实施总计划 2.8 replaces this with
    an outbox that retries)."""
    return _revoke_at(db.scalars(select(WmsInstance).where(WmsInstance.active.is_(True))).all(), user_id, wait)


def revoke_lost(db: Session, user: User, wait: bool = False) -> None:
    """After a role, site or status change: end the person in every WMS they may no longer enter."""
    lost = [i for i in db.scalars(select(WmsInstance).where(WmsInstance.active.is_(True))).all() if access_for(db, user, i)[0] is None]
    _revoke_at(lost, user.id, wait)


PLACEMENT_END_JOB = "wms_revoke_ended_placements"   # AuditLog action of the daily run (also its once-a-day marker)
PLACEMENT_END_LOOKBACK_DAYS = 7                     # first run, or the server was down: placements ended this far back


def revoke_ended_placements(db: Session, today=None, wait: bool = True) -> int:
    """Daily (hourly HR job runner, services/terminations._run_due_jobs; once per day): a placement that ran out by its
    end date changes nothing in HR, so nobody revoked its WMS sessions. For everyone whose placement ended before today
    (effective_until in the days since the last run, at most PLACEMENT_END_LOOKBACK_DAYS back) end the sessions in every
    WMS they may no longer enter (revoke_lost: home warehouse and other placements keep theirs).

    A placement ending today keeps its WMS access until the end of today (Europe/Berlin): its last day is a working day
    (employee_site_codes still includes it), so the next day's run revokes. A placement completed, cancelled or shortened
    in staffing is revoked at once there (routers/staffing._revoke_lost_wms_access). Returns the number of people."""
    from datetime import date as _date

    from backend.models.audit_log import AuditLog
    from backend.models.domain import WorkAssignment
    from backend.services.access import business_date
    today = today or business_date()
    last = db.scalar(select(AuditLog.target_id).where(AuditLog.action == PLACEMENT_END_JOB).order_by(AuditLog.id.desc()).limit(1))
    try:
        last_day = _date.fromisoformat(last) if last else None
    except ValueError:
        last_day = None
    if last_day is not None and last_day >= today:
        return 0
    since = today - timedelta(days=PLACEMENT_END_LOOKBACK_DAYS)
    if last_day is not None:
        since = max(since, last_day)   # the run on last_day covered placements that ended before it
    employee_ids = set(db.scalars(select(WorkAssignment.employee_id).where(
        WorkAssignment.effective_until.is_not(None), WorkAssignment.effective_until >= since,
        WorkAssignment.effective_until < today)).all())
    accounts = list(db.scalars(select(User).join(Employee, Employee.user_id == User.id)
                               .where(Employee.id.in_(employee_ids)).order_by(User.id)).all()) if employee_ids else []
    if not accounts:
        return 0
    if db.scalar(select(WmsInstance.id).where(WmsInstance.active.is_(True)).limit(1)) is not None:
        for account in accounts:
            revoke_lost(db, account, wait=wait)
    db.add(AuditLog(username="system", user_display="系统任务", action=PLACEMENT_END_JOB, target_table="work_assignments",
                    target_id=today.isoformat(),
                    detail=f"驻场到期：{len(accounts)} 人的客户仓 WMS 登录已按今天的权限重新核对（到期日 {since.isoformat()} 至 "
                           f"{(today - timedelta(days=1)).isoformat()}）"))
    db.commit()
    return len(accounts)
