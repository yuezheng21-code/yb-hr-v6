"""客户仓 WMS: the WMS deployments at client warehouses, who may enter them, and one-click sign-on.

Two ways a WMS warehouse (tenant) gets linked to an HR warehouse:
· 手工对接 — an instance registered here by hand and paired with the 对接码 (pasted in the WMS). Kept as it is.
· HR 托管 — 开通 WMS on the warehouse page (routers/warehouses.py → provision below): HR calls the WMS platform API of
  a registered WMS deployment (contract P1: PUT /api/v1/platform/tenants/{slug}) and saves the instance only after the
  WMS accepted, so the two sides never hold different secrets. Re-running it is 同步 (nothing rotates unless asked)."""
from __future__ import annotations

import base64
import ipaddress
import json
import os
import re
import secrets
import socket
from datetime import datetime
from typing import Optional
from urllib.parse import urlsplit

import httpx
from cryptography.fernet import InvalidToken
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, StrictBool, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.audit_log import AuditLog
from backend.models.operation import IngestSource
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.models.wms_link import WmsDeployment, WmsInstance, WmsUserLink
from backend.routers.operations import _hash_key, _new_key, _scopes_str
from backend.services.wms_sso import (TEAM_LEADER_NO_EMPLOYEE, access_for, decrypt_secret, encrypt_secret, launch_url, revoke,
                                      team_leader_without_employee)

router = APIRouter(prefix="/api/v1/wms", tags=["client warehouse WMS"])
TARGET_ROLES = {"console": {"admin", "worker"}, "pda": {"admin", "worker"}, "oms": {"client", "admin"}}


def _no_store(response: Optional[Response]) -> None:
    """Answers that sign a person in (or list where they may sign in) are never kept by a browser, proxy or the
    service worker."""
    if response is not None:
        response.headers["Cache-Control"] = "no-store"


def _admin(user: User) -> None:
    if user.role != "admin":
        raise HTTPException(403, "只有管理员可以管理客户仓 WMS")


NO_WAREHOUSE_WARNING = "这个 WMS 没有对应的本系统仓库：现在只有管理员和单独授权的人能进入，作业记录也落不到仓库。请点「设置」选上仓库"


def _view(db: Session, inst: WmsInstance, user: User, admin: bool) -> dict:
    role, client_code = access_for(db, user, inst)
    out = {"id": inst.id, "name": inst.name, "warehouse_code": inst.warehouse_code, "base_url": inst.base_url,
           "active": inst.active, "my_role": role, "my_client_code": client_code,
           "targets": [t for t, roles in TARGET_ROLES.items() if role in roles],
           "managed": inst.deployment_id is not None}
    if admin:
        out.update({"tenant_slug": inst.tenant_slug, "notes": inst.notes, "created_by": inst.created_by,
                    "deployment_id": inst.deployment_id, "wms_mode": inst.wms_mode,
                    "last_sync_at": inst.last_sync_at, "last_sync_error": inst.last_sync_error,
                    "link_kind": "HR 托管" if inst.deployment_id is not None else "手工对接",
                    "no_warehouse": not inst.warehouse_code,
                    "warning": NO_WAREHOUSE_WARNING if not inst.warehouse_code else None})
    return out


@router.get("/instances")
def list_instances(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Admin: every deployment. Everyone else: the ones they may enter, with the pages they may open."""
    rows = db.scalars(select(WmsInstance).order_by(WmsInstance.name)).all()
    if user.role == "admin":
        return [_view(db, i, user, True) for i in rows]
    return [v for v in (_view(db, i, user, False) for i in rows if i.active) if v["my_role"]]


class InstanceIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    warehouse_code: Optional[str] = Field(default=None, max_length=10)
    base_url: str = Field(min_length=8, max_length=300)
    tenant_slug: str = Field(min_length=2, max_length=80)
    secret: Optional[str] = Field(default=None, min_length=32, max_length=200)  # leave empty on edit to keep
    active: bool = True
    notes: Optional[str] = Field(default=None, max_length=500)


def _apply(db: Session, inst: WmsInstance, body: InstanceIn) -> None:
    if not _public_url_ok(body.base_url):
        raise HTTPException(400, "WMS 地址须为 https://…")
    if body.warehouse_code and not db.scalar(select(Warehouse.code).where(Warehouse.code == body.warehouse_code.strip().upper())):
        raise HTTPException(400, "仓库代码不存在")
    from backend.services.org import refuse_office
    refuse_office(db, body.warehouse_code, "对接 WMS")
    code = body.warehouse_code.strip().upper() if body.warehouse_code else None
    base_url, slug = body.base_url.strip().rstrip("/"), body.tenant_slug.strip().lower()
    if inst.deployment_id is not None and (code != inst.warehouse_code or base_url != inst.base_url or slug != inst.tenant_slug
                                           or body.secret):
        raise HTTPException(409, "这个 WMS 由 HR 托管，跟着仓库走：仓库、地址、WMS 仓代码和密钥不能在这里改。"
                                 "要改模式或名称请在仓库页点「同步 WMS」，要换钥匙请在仓库页选「同步并更换密钥」")
    if inst.deployment_id is not None and body.active and not inst.active:
        raise HTTPException(409, "HR 托管的 WMS 停用后，请在仓库页点「开通 / 同步 WMS」重新开通（WMS 那边也要一起启用）")
    inst.name, inst.base_url, inst.tenant_slug = body.name.strip(), base_url, slug
    inst.warehouse_code = code
    inst.active, inst.notes = body.active, body.notes
    if body.secret:
        inst.secret_cipher = encrypt_secret(body.secret.strip())
    if inst.ingest_source_id:
        src = db.get(IngestSource, inst.ingest_source_id)
        if src is not None:
            src.enabled = body.active
            # the push key lands records in its source's warehouse: it follows the instance (else pushes would still
            # land in the old warehouse while the downlink serves the new one)
            src.default_warehouse = code


@router.post("/instances", status_code=201)
def create_instance(body: InstanceIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _admin(user)
    if not body.secret:
        raise HTTPException(400, "请填写与该 WMS 约定的单点登录密钥（WMS_SSO_SECRET，至少 32 位）")
    inst = WmsInstance(name="", base_url="", tenant_slug="", secret_cipher="", created_by=user.display_name or user.username)
    _apply(db, inst, body)
    db.add(inst)
    db.commit()
    return _view(db, inst, user, True)


@router.put("/instances/{inst_id}")
def update_instance(inst_id: int, body: InstanceIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _admin(user)
    inst = db.get(WmsInstance, inst_id)
    if inst is None:
        raise HTTPException(404, "不存在")
    _apply(db, inst, body)
    db.commit()
    return _view(db, inst, user, True)


@router.get("/instances/{inst_id}/users")
def instance_users(inst_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Who may enter this WMS and how (derived from HR role and site, or set by hand)."""
    _admin(user)
    inst = db.get(WmsInstance, inst_id)
    if inst is None:
        raise HTTPException(404, "不存在")
    links = {l.user_id: l for l in db.scalars(select(WmsUserLink).where(WmsUserLink.instance_id == inst.id)).all()}
    out = []
    for u in db.scalars(select(User).where(User.is_active.is_(True)).order_by(User.display_name)).all():
        role, client_code = access_for(db, u, inst)
        link = links.get(u.id)
        if role or link or u.role == "client":
            out.append({"user_id": u.id, "username": u.username, "name": u.display_name, "hr_role": u.role,
                        "wms_role": role, "client_code": client_code, "override": link.role if link else None})
    return out


class LinkIn(BaseModel):
    role: Optional[str] = Field(default=None, pattern=r"^(admin|worker|client|none)$")  # None = back to the default
    client_code: Optional[str] = Field(default=None, max_length=100)


@router.put("/instances/{inst_id}/users/{user_id}")
def set_access(inst_id: int, user_id: int, body: LinkIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _admin(user)
    inst, target = db.get(WmsInstance, inst_id), db.get(User, user_id)
    if inst is None or target is None:
        raise HTTPException(404, "不存在")
    if body.role == "client" and not (body.client_code or "").strip():
        raise HTTPException(400, "客户账号需要填写该 WMS 里的客户代码")
    link = db.scalar(select(WmsUserLink).where(WmsUserLink.instance_id == inst.id, WmsUserLink.user_id == target.id))
    if body.role is None:
        if link:
            db.delete(link)
    else:
        if link is None:
            link = WmsUserLink(instance_id=inst.id, user_id=target.id, role=body.role)
            db.add(link)
        link.role, link.client_code = body.role, (body.client_code or "").strip() or None
        link.updated_by = user.display_name or user.username
    db.commit()
    role, _ = access_for(db, target, inst)
    if role is None and inst.active:
        revoke(inst, target.id)  # access taken away: end it in that WMS now
    return {"user_id": target.id, "wms_role": role}


PAIRING_SCOPES = ["ops:write", "containers:write"]
_LOCALHOST = re.compile(r"^http://localhost(:\d+)?(/|$)")


def _public_url_ok(url: str) -> bool:
    """https anywhere, plain http only for a real localhost (not localhost.example.com)."""
    url = (url or "").strip()
    return bool(re.match(r"^https://[^\s/]+", url) or _LOCALHOST.match(url))


def _ip_literal(host: str):
    """The address when the host is written as an IP (also the forms a resolver accepts: 127.1, 0x7f.0.0.1,
    2130706433, ::ffff:10.0.0.1), else None (a name)."""
    host = (host or "").strip().strip("[]").split("%", 1)[0]
    if not host:
        return None
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        if not re.fullmatch(r"[0-9a-fA-FxX.]+", host) or not re.search(r"\d", host):
            return None
        try:
            ip = ipaddress.IPv4Address(socket.inet_aton(host))
        except (OSError, ValueError):
            return None
    mapped = getattr(ip, "ipv4_mapped", None)
    return mapped or ip


def _deployment_url_ok(url: str) -> bool:
    """A WMS deployment gets the platform key with every call: https (http only for a plain localhost, as
    _public_url_ok), and never an IP written into the address that is private, loopback, link-local or otherwise not
    public (10.x, 192.168.x, 127.x, 169.254.x — cloud metadata —, ::1, fc00::/7 …). Names are not resolved here."""
    if not _public_url_ok(url):
        return False
    try:
        host = urlsplit((url or "").strip()).hostname or ""
    except ValueError:
        return False
    ip = _ip_literal(host)
    return ip is None or ip.is_global


def _hr_url(request: Optional[Request]) -> str:
    """The address the WMS will call back: PUBLIC_URL / APP_URL, else the address this request came in on."""
    url = (os.environ.get("PUBLIC_URL") or os.environ.get("APP_URL") or "").strip()
    if not url and request is not None:
        url = str(request.base_url)
        proto = request.headers.get("x-forwarded-proto", "")
        if proto == "https" and url.startswith("http://"):  # behind the platform's TLS proxy
            url = "https://" + url[len("http://"):]
    url = url.strip().rstrip("/")
    if not _public_url_ok(url):
        raise HTTPException(422, "无法确定本系统的对外地址（须为 https://…）：请在服务器环境变量 PUBLIC_URL 里填写本系统的网址，再生成对接码")
    return url


def _pairing_source(db: Session, inst: WmsInstance) -> IngestSource:
    """The ingest source this WMS pushes with: one per instance, bound by id (renaming the instance or giving two
    instances the same name must neither leave an old key valid nor rebind another instance's source)."""
    name = f"WMS · {inst.name}"[:100]
    src = db.get(IngestSource, inst.ingest_source_id) if inst.ingest_source_id else None
    if src is None:  # an instance paired before the id binding existed: adopt its source instead of leaving it enabled beside a new one
        src = db.scalar(select(IngestSource).where(IngestSource.name == name, IngestSource.default_warehouse == inst.warehouse_code,
                                                   IngestSource.id.not_in(select(WmsInstance.ingest_source_id).where(WmsInstance.ingest_source_id.is_not(None)))))
    if src is None:
        src = IngestSource(name=name, system="generic", key_prefix="", key_hash="", total_received=0)
        db.add(src)
        db.flush()
    inst.ingest_source_id = src.id
    src.name, src.system, src.default_warehouse, src.default_client = name, "generic", inst.warehouse_code, None
    src.scopes, src.enabled, src.auto_confirm = _scopes_str(PAIRING_SCOPES), True, False
    return src


@router.post("/instances/{inst_id}/pairing-code")
def pairing_code(inst_id: int, request: Request, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """对接码: everything the WMS needs to talk to HR (address, warehouse, a fresh ingest key and a fresh
    single-sign-on secret) in one string the WMS admin pastes once. Each call rotates both secrets;
    the code is returned once and never stored."""
    _admin(user)
    inst = db.get(WmsInstance, inst_id)
    if inst is None:
        raise HTTPException(404, "不存在")
    if inst.deployment_id is not None:
        raise HTTPException(409, "这个 WMS 由 HR 托管，不用对接码：请在仓库页点「同步 WMS」（要换钥匙就选「同步并更换密钥」）")
    if not inst.warehouse_code:
        raise HTTPException(422, "这个 WMS 还没有对应的本系统仓库：请先点「设置」填写仓库代码，作业记录才知道落到哪个仓库")
    hr_url = _hr_url(request)
    src = _pairing_source(db, inst)
    key = _new_key()
    src.key_prefix, src.key_hash = key[:10], _hash_key(key)
    sso_secret = secrets.token_urlsafe(48)
    inst.secret_cipher = encrypt_secret(sso_secret)
    issued_at = datetime.utcnow().replace(microsecond=0).isoformat() + "Z"
    payload = {"v": 1, "hr_url": hr_url, "tenant_slug": inst.tenant_slug, "warehouse_code": inst.warehouse_code,
               "instance_name": inst.name, "ingest_key": key, "sso_secret": sso_secret, "issued_at": issued_at}
    code = base64.urlsafe_b64encode(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()).decode()
    db.flush()
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="wms_pairing_code",
                    target_table="wms_instances", target_id=str(inst.id),
                    detail=f"{inst.name}: 生成对接码（仓库 {inst.warehouse_code}，接入源 #{src.id} 密钥前缀 {src.key_prefix}，单点登录密钥已更换）"[:1000]))
    db.commit()
    return {"code": code, "hr_url": hr_url, "warehouse_code": inst.warehouse_code, "source_id": src.id, "issued_at": issued_at,
            "note": "对接码只显示这一次。旧的推送密钥和单点登录密钥已失效，WMS 那边要重新粘贴。"}


class LaunchIn(BaseModel):
    target: str = Field(pattern=r"^(console|pda|oms)$")


LAUNCH_UNAVAILABLE = "这个仓的 WMS 单点登录暂时用不了：请找驻仓经理（管理员在仓库页点「同步 WMS」即可修好）"


@router.post("/instances/{inst_id}/launch")
def launch(inst_id: int, body: LaunchIn, user: User = Depends(get_current_user), db: Session = Depends(get_db),
           response: Response = None):
    """One-time sign-on link (valid 60 s) into that WMS page; asked on the click (the 仓库扫码作业 card, 仓库作业), never
    listed ahead. Cache-Control: no-store. A team leader without an active employee record → 403 TEAM_LEADER_NO_EMPLOYEE
    (the WMS would refuse the PDA sign-on without an emp_no); a secret HR cannot decrypt → 503."""
    _no_store(response)
    inst = db.get(WmsInstance, inst_id)
    if inst is None or not inst.active:
        raise HTTPException(404, "该 WMS 不存在或已停用")
    role, _ = access_for(db, user, inst)
    if role is None and body.target != "oms" and team_leader_without_employee(db, user):
        raise HTTPException(403, TEAM_LEADER_NO_EMPLOYEE)
    if role is None or role not in TARGET_ROLES[body.target]:
        raise HTTPException(403, "你没有进入该页面的权限")
    try:
        return {"url": launch_url(db, user, inst, body.target)}
    except PermissionError:
        raise HTTPException(403, "你没有进入该 WMS 的权限")
    except (InvalidToken, ValueError):
        raise HTTPException(503, LAUNCH_UNAVAILABLE)


# ── WMS 部署 and the platform API (contract P1) ──────────────────────────────
# A WmsDeployment is one WMS service HR may open warehouses on: its address and the platform key (WMS_PLATFORM_KEY of
# that WMS), Fernet-encrypted like the SSO secrets and never returned (key_hint only). HR is the only caller of the
# platform API: PUT/GET /api/v1/platform/tenants/{slug}, POST …/{slug}/deactivate, with Authorization: Bearer <key>.

PLATFORM_TIMEOUT = 15          # seconds per platform call; the WMS must answer within it
SLUG_RE = re.compile(r"^[a-z0-9-]{2,40}$")
PROVISION_MODES = ("labour", "hub", "stock")


def _key_hint(key: str) -> str:
    """The last 4 characters — enough to recognise a key, useless to anyone else (as services/ai_config.hint)."""
    key = (key or "").strip()
    return key[-4:] if len(key) >= 8 else ""


def _deployment_view(db: Session, dep: WmsDeployment) -> dict:
    count = db.scalar(select(func.count(WmsInstance.id)).where(WmsInstance.deployment_id == dep.id)) or 0
    return {"id": dep.id, "name": dep.name, "base_url": dep.base_url, "active": dep.active, "is_default": dep.is_default,
            "key_hint": dep.key_hint or "", "notes": dep.notes, "instances": count,
            "last_check_at": dep.last_check_at, "last_check_result": dep.last_check_result,
            "created_by": dep.created_by, "created_at": dep.created_at}


def env_deployment(db: Session) -> Optional[WmsDeployment]:
    """IT sets the same WMS_PLATFORM_KEY on both services (and WMS_PLATFORM_URL here): with no deployment registered
    yet, HR registers that one as the default, so 开通 WMS works without the admin typing the key."""
    url = (os.environ.get("WMS_PLATFORM_URL") or "").strip().rstrip("/")
    key = (os.environ.get("WMS_PLATFORM_KEY") or "").strip()
    if not url or len(key) < 32 or not _deployment_url_ok(url) or db.scalar(select(WmsDeployment.id).limit(1)) is not None:
        return None
    dep = WmsDeployment(name="默认 WMS 部署（环境变量）", base_url=url, platform_key_cipher=encrypt_secret(key), key_hint=_key_hint(key),
                        active=True, is_default=True, created_by="环境变量 WMS_PLATFORM_URL / WMS_PLATFORM_KEY")
    db.add(dep)
    db.flush()
    return dep


class DeploymentIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    base_url: str = Field(min_length=8, max_length=300)
    platform_key: Optional[str] = Field(default=None, max_length=300)  # leave empty on edit to keep
    active: bool = True
    is_default: bool = False
    notes: Optional[str] = Field(default=None, max_length=500)

    @field_validator("platform_key")
    @classmethod
    def _key_length(cls, value: Optional[str]) -> Optional[str]:
        value = (value or "").strip() or None
        if value is not None and len(value) < 32:
            raise ValueError("平台密钥至少 32 位（和那套 WMS 的环境变量 WMS_PLATFORM_KEY 相同）")
        return value


DEPLOYMENT_URL_HINT = ("WMS 地址须为 https://…，而且不能直接写内网、本机或链路本地的 IP（如 10.x、192.168.x、127.x、169.254.x）："
                       "请填那套 WMS 的域名")


def _apply_deployment(db: Session, dep: WmsDeployment, body: DeploymentIn) -> None:
    url = body.base_url.strip().rstrip("/")
    if not _deployment_url_ok(url):
        raise HTTPException(400, DEPLOYMENT_URL_HINT)
    moved = bool(dep.id) and url != dep.base_url
    if moved and not body.platform_key:
        # the stored key goes with every call to the new address: whoever changes it must know the key
        raise HTTPException(400, "改了 WMS 地址请重新填写平台密钥")
    dep.name, dep.base_url, dep.active, dep.notes = body.name.strip(), url, body.active, body.notes
    if body.platform_key:
        dep.platform_key_cipher, dep.key_hint = encrypt_secret(body.platform_key), _key_hint(body.platform_key)
    if body.is_default:
        for other in db.scalars(select(WmsDeployment).where(WmsDeployment.is_default.is_(True))).all():
            if other is not dep:
                other.is_default = False
    dep.is_default = body.is_default
    if moved:  # the service moved to a new address: its HR 托管 instances sign people on there from now on
        for inst in db.scalars(select(WmsInstance).where(WmsInstance.deployment_id == dep.id)).all():
            inst.base_url = url


def _audit_deployment(db: Session, user: User, action: str, dep: WmsDeployment, detail: str) -> None:
    db.add(AuditLog(username=user.username, user_display=user.display_name, action=action, target_table="wms_deployments",
                    target_id=str(dep.id), detail=f"{dep.name}（{dep.base_url}）：{detail}"[:1000]))


@router.get("/deployments")
def list_deployments(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """WMS 部署 (admin). The platform key is never returned — key_hint only."""
    _admin(user)
    if env_deployment(db) is not None:
        db.commit()
    return [_deployment_view(db, d) for d in db.scalars(select(WmsDeployment).order_by(WmsDeployment.id)).all()]


@router.post("/deployments", status_code=201)
def create_deployment(body: DeploymentIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _admin(user)
    if not body.platform_key:
        raise HTTPException(400, "请填写平台密钥（那套 WMS 的环境变量 WMS_PLATFORM_KEY，至少 32 位）")
    dep = WmsDeployment(name="", base_url="", platform_key_cipher="", created_by=user.display_name or user.username)
    db.add(dep)
    _apply_deployment(db, dep, body)
    db.flush()
    _audit_deployment(db, user, "wms_deployment_create", dep, f"登记 WMS 部署，平台密钥 …{dep.key_hint}")
    db.commit()
    return _deployment_view(db, dep)


@router.put("/deployments/{dep_id}")
def update_deployment(dep_id: int, body: DeploymentIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _admin(user)
    dep = db.get(WmsDeployment, dep_id)
    if dep is None:
        raise HTTPException(404, "不存在")
    _apply_deployment(db, dep, body)
    _audit_deployment(db, user, "wms_deployment_update", dep,
                      "修改" + ("，平台密钥已更换 …" + str(dep.key_hint) if body.platform_key else "（平台密钥不变）"))
    db.commit()
    return _deployment_view(db, dep)


@router.delete("/deployments/{dep_id}")
def delete_deployment(dep_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _admin(user)
    dep = db.get(WmsDeployment, dep_id)
    if dep is None:
        raise HTTPException(404, "不存在")
    if db.scalar(select(WmsInstance.id).where(WmsInstance.deployment_id == dep.id).limit(1)) is not None:
        raise HTTPException(409, "这套 WMS 上还有 HR 开通的仓：不能删除，只能停用（停用后不能再开通新仓）")
    _audit_deployment(db, user, "wms_deployment_delete", dep, "删除")
    db.delete(dep)
    db.commit()
    return {"deleted": dep_id}


class PlatformError(Exception):
    """A platform call that did not succeed. message: the Chinese text shown to the admin when HR changed nothing
    because of it (it may say so); reason: the same failure without that ending, for callers that go on anyway (a
    forced 停用 does change HR). status: what HR answers; wms_status: the WMS's HTTP status, if it answered."""

    def __init__(self, status: int, message: str, wms_status: Optional[int] = None, reason: Optional[str] = None):
        super().__init__(message)
        self.status, self.message, self.wms_status = status, message, wms_status
        self.reason = reason or message


NOTHING_CHANGED = "：本系统什么都没改"


def _wms_detail(resp: httpx.Response) -> str:
    """The WMS's own explanation: the detail of a JSON answer only. Any other answer (an HTML error page, a proxy's
    text) is never echoed or stored — only its status is (by the caller)."""
    try:
        detail = resp.json().get("detail")
    except Exception:  # noqa: BLE001 — not JSON, or JSON without an object
        return ""
    text = detail if isinstance(detail, str) else (json.dumps(detail, ensure_ascii=False) if detail else "")
    return " ".join(str(text).split())[:300]


def platform_call(dep: WmsDeployment, method: str, path: str, body: Optional[dict] = None) -> tuple[int, dict]:
    """One call to the deployment's platform API. Returns (status, JSON body) for 2xx; raises PlatformError with a
    Chinese message that says what failed otherwise. TLS is verified, redirects are not followed, the key travels only
    in the Authorization header."""
    base = (dep.base_url or "").strip().rstrip("/")
    if not _deployment_url_ok(base):
        raise PlatformError(422, f"WMS 部署「{dep.name}」的地址不能用（{DEPLOYMENT_URL_HINT}）：请先改地址")
    try:
        key = decrypt_secret(dep.platform_key_cipher)
    except (InvalidToken, ValueError):
        raise PlatformError(422, f"WMS 部署「{dep.name}」的平台密钥解不开（服务器的 WMS_LINK_KEY / SECRET_KEY 变过）：请重新填写平台密钥")
    try:
        resp = httpx.request(method, base + path, json=body, headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
                             timeout=PLATFORM_TIMEOUT, follow_redirects=False, verify=True)
    except httpx.TimeoutException:
        reason = f"WMS「{dep.name}」{PLATFORM_TIMEOUT} 秒内没有回应（{base}）"
        raise PlatformError(504, reason + NOTHING_CHANGED + "，请稍后再试", reason=reason)
    except httpx.HTTPError as exc:
        reason = f"连不上 WMS「{dep.name}」（{base}，{exc.__class__.__name__}）"
        raise PlatformError(502, reason + NOTHING_CHANGED, reason=reason)
    code = resp.status_code
    if code == 401:
        raise PlatformError(502, f"WMS「{dep.name}」不认这把平台密钥：请核对这里登记的平台密钥和那套 WMS 的 WMS_PLATFORM_KEY 是否一致", code)
    if code == 404:
        if method == "PUT":  # an upsert never answers 404 for a missing tenant: the platform API is off
            raise PlatformError(502, f"WMS「{dep.name}」的平台接口没有开启（那套 WMS 没有设置 WMS_PLATFORM_KEY），或地址不对：{base}", code)
        raise PlatformError(502, f"WMS「{dep.name}」里没有这个仓，或平台接口没有开启（{base}）", code)
    if code == 409:
        raise PlatformError(409, f"WMS 拒绝了：{_wms_detail(resp) or '冲突'}", code)
    if code >= 300:
        raise PlatformError(502, f"WMS「{dep.name}」返回 HTTP {code}：{_wms_detail(resp) or '没有说明'}", code)
    try:
        data = resp.json()
    except Exception:  # noqa: BLE001
        raise PlatformError(502, f"WMS「{dep.name}」的回答不是 JSON（HTTP {code}）：请检查地址是不是那套 WMS（{base}）", code)
    return code, data if isinstance(data, dict) else {}


PLATFORM_PING = "/api/v1/platform/ping"


@router.post("/deployments/{dep_id}/test")
def test_deployment(dep_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """测试连接: GET /api/v1/platform/ping with the platform key. 200 = reachable and the key is right; 401 = wrong key;
    404 = reachable, but the platform API is off (that WMS has no WMS_PLATFORM_KEY — it answers 404 for every platform
    path then). Only a short status is stored (last_check_result), never what the WMS sent."""
    _admin(user)
    dep = db.get(WmsDeployment, dep_id)
    if dep is None:
        raise HTTPException(404, "不存在")
    ok, message = False, ""
    try:
        _, answer = platform_call(dep, "GET", PLATFORM_PING)
        if answer.get("ok") is True:
            ok, message = True, "连接正常，平台密钥有效"
        else:
            message = "能连上，但回答不是 WMS 平台接口的回答：请检查地址是不是那套 WMS"
    except PlatformError as exc:
        if exc.wms_status == 401:
            message = "平台密钥不对：请核对这里登记的平台密钥和那套 WMS 的 WMS_PLATFORM_KEY 是否一致"
        elif exc.wms_status == 404:
            message = "能连上，但平台接口没有开启（WMS 没配 WMS_PLATFORM_KEY）"
        else:
            message = exc.reason
    dep.last_check_at, dep.last_check_result = datetime.utcnow(), ("通过：" if ok else "失败：") + message[:280]
    db.commit()
    return {"ok": ok, "message": message, "checked_at": dep.last_check_at}


# ── 开通 / 同步 / 停用 a warehouse's WMS (called from routers/warehouses.py) ──

class ProvisionIn(BaseModel):
    deployment_id: Optional[int] = Field(default=None, gt=0)
    wms_mode: Optional[str] = None      # also saves it on the warehouse once the WMS accepted
    adopt: bool = False                 # take over a WMS warehouse that was created by hand in that WMS
    rotate: bool = False                # 同步并更换密钥: new SSO secret and new push key on both sides at once

    @field_validator("wms_mode")
    @classmethod
    def _mode(cls, value: Optional[str]) -> Optional[str]:
        value = (value or "").strip().lower() or None
        if value is not None and value not in PROVISION_MODES:
            raise ValueError("开通 WMS 的模式只能是 labour（只记作业）、hub（作业中枢）或 stock「自营仓（暂不开放）」")
        return value


class DeactivateIn(BaseModel):
    force: bool = False   # the WMS cannot be reached: stop it in HR anyway (sign-on and pushes end here at once)


def _active_instances(db: Session, code: str) -> list[WmsInstance]:
    return list(db.scalars(select(WmsInstance).where(func.upper(WmsInstance.warehouse_code) == code, WmsInstance.active.is_(True))
                           .order_by(WmsInstance.id)).all())


def _resolve_deployment(db: Session, body: ProvisionIn, managed: list[WmsInstance]) -> WmsDeployment:
    if body.deployment_id:
        dep = db.get(WmsDeployment, body.deployment_id)
        if dep is None:
            raise HTTPException(404, "WMS 部署不存在")
    elif managed:
        dep = db.get(WmsDeployment, managed[0].deployment_id)
    else:
        env_deployment(db)
        active = list(db.scalars(select(WmsDeployment).where(WmsDeployment.active.is_(True)).order_by(WmsDeployment.id)).all())
        dep = next((d for d in active if d.is_default), None) or (active[0] if len(active) == 1 else None)
        if dep is None:
            raise HTTPException(422, "还没有可用的 WMS 部署：请先在「客户仓 WMS › WMS 部署」登记一套（地址 + 平台密钥），"
                                     "或在有多套时选一套" if active else
                                     "还没有登记 WMS 部署：请先在「客户仓 WMS › WMS 部署」登记那套 WMS 的地址和平台密钥")
    if not dep.active:
        raise HTTPException(422, f"WMS 部署「{dep.name}」已停用：不能在上面开通或同步")
    return dep


def _decrypt_or_none(cipher: Optional[str]) -> Optional[str]:
    if not cipher:
        return None
    try:
        return decrypt_secret(cipher)
    except (InvalidToken, ValueError):
        return None


def provision(db: Session, request: Optional[Request], user: User, wh: Warehouse, body: ProvisionIn) -> dict:
    """开通 / 同步 WMS for one HR warehouse (contract P1). Nothing in HR changes unless the WMS accepted the PUT."""
    code = wh.code.strip().upper()
    if (wh.status or "active") != "active":
        raise HTTPException(422, "仓库已停用，不能开通 WMS")
    from backend.services.org import refuse_office
    refuse_office(db, code, "开通 WMS")
    mode = body.wms_mode or (wh.wms_mode or "none")
    if mode not in PROVISION_MODES:
        raise HTTPException(422, "这个仓库的 WMS 模式是「不用 WMS」：先选一个模式（只记作业 / 作业中枢；自营仓暂不开放）再开通")
    current = _active_instances(db, code)
    managed = [i for i in current if i.deployment_id is not None]
    manual = [i for i in current if i.deployment_id is None]
    dep = _resolve_deployment(db, body, managed)
    if managed and managed[0].deployment_id != dep.id:
        raise HTTPException(409, "这个仓已经在另一套 WMS 部署上开通：要换部署，请先停用现在的 WMS")
    adopting_manual = reopening = False
    if managed:
        inst = managed[0]                                      # 同步
    elif manual:                                               # 接管 a 手工对接 instance on this deployment (slug kept)
        same = [i for i in manual if (i.base_url or "").rstrip("/") == dep.base_url.rstrip("/")]
        if not same:
            raise HTTPException(409, f"这个仓已经手工对接了另一套 WMS（{manual[0].base_url}）：请先在「客户仓 WMS」停用它，"
                                     "或登记那套 WMS 的部署后在这里选它")
        inst, adopting_manual = same[0], True
    else:                                                      # 开通, or 重新开通 after 停用 (same row, same slug)
        inst = db.scalar(select(WmsInstance).where(func.upper(WmsInstance.warehouse_code) == code, WmsInstance.deployment_id == dep.id)
                         .order_by(WmsInstance.id.desc()).limit(1))
        reopening = inst is not None and not inst.active
    slug = (inst.tenant_slug if inst is not None else code.lower()).strip().lower()
    if not SLUG_RE.match(slug):
        raise HTTPException(422, f"仓库代码「{code}」不能直接当 WMS 仓代码（只能用小写字母、数字和横线，2-40 位）")
    clash = db.scalar(select(WmsInstance.id).where(WmsInstance.tenant_slug == slug, WmsInstance.base_url == dep.base_url,
                                                   func.upper(func.coalesce(WmsInstance.warehouse_code, "")) != code))
    if clash is not None:
        raise HTTPException(409, f"这套 WMS 里的仓代码「{slug}」已经登记给本系统的另一个仓库：请先处理那条 WMS 登记")
    hr_url = _hr_url(request)
    src = db.get(IngestSource, inst.ingest_source_id) if inst is not None and inst.ingest_source_id else None
    sso_secret = None if body.rotate or inst is None else _decrypt_or_none(inst.secret_cipher)
    ingest_key = None if body.rotate or inst is None or src is None else _decrypt_or_none(inst.ingest_key_cipher)
    if ingest_key is not None and src.key_hash != _hash_key(ingest_key):
        ingest_key = None  # the source's key was rotated elsewhere: the WMS no longer has a working one
    new_sso, new_key = sso_secret is None, ingest_key is None
    sso_secret = sso_secret or secrets.token_urlsafe(48)
    ingest_key = ingest_key or _new_key()
    payload = {"name": wh.name, "warehouse_code": code, "wms_mode": mode, "active": True, "hr_url": hr_url,
               "sso_secret": sso_secret, "ingest_key": ingest_key, "adopt": bool(body.adopt)}
    try:
        _, answer = platform_call(dep, "PUT", f"/api/v1/platform/tenants/{slug}", payload)
    except PlatformError as exc:
        raise HTTPException(exc.status, exc.message)
    if str(answer.get("slug") or slug).strip().lower() != slug:
        raise HTTPException(502, f"WMS 回答的仓代码（{answer.get('slug')}）和请求的（{slug}）不一样：本系统什么都没改")
    # ── the WMS holds the new values: save the same on this side ──
    created_here = inst is None
    if inst is None:
        inst = WmsInstance(name=f"{wh.name} · {code}"[:120], warehouse_code=code, base_url=dep.base_url, tenant_slug=slug,
                           secret_cipher="", created_by=user.display_name or user.username)
        db.add(inst)
    old_mode = wh.wms_mode
    inst.warehouse_code, inst.base_url, inst.tenant_slug, inst.deployment_id = code, dep.base_url, slug, dep.id
    inst.active, inst.wms_mode, inst.last_sync_at, inst.last_sync_error = True, mode, datetime.utcnow(), None
    if new_sso:
        inst.secret_cipher = encrypt_secret(sso_secret)
    inst.ingest_key_cipher = encrypt_secret(ingest_key)
    db.flush()
    src = _pairing_source(db, inst)
    if new_key:
        src.key_prefix, src.key_hash = ingest_key[:10], _hash_key(ingest_key)
    if old_mode != mode:
        wh.wms_mode = mode
        db.add(AuditLog(username=user.username, user_display=user.display_name, action="warehouse_wms_mode", target_table="warehouses",
                        target_id=code, detail=f"WMS 模式 {old_mode or 'none'} → {mode}（开通 / 同步 WMS 时）"))
    what = "开通" if created_here or adopting_manual else ("重新开通" if reopening else "同步")
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="wms_provision", target_table="wms_instances",
                    target_id=str(inst.id), detail=(
                        f"{code}：{what} WMS（部署「{dep.name}」，仓代码 {slug}，模式 {mode}"
                        + ("，接管了 WMS 里手工建的仓" if body.adopt else "")
                        + ("，接管了手工对接的登记" if adopting_manual else "")
                        + f"；单点登录密钥{'已更换' if new_sso else '不变'}，推送密钥{'已更换（前缀 ' + ingest_key[:10] + '）' if new_key else '不变'}）")[:1000]))
    db.commit()
    seeded = answer.get("locations_seeded")
    return {"warehouse_code": code, "instance_id": inst.id, "tenant_slug": slug, "wms_mode": mode,
            "deployment": {"id": dep.id, "name": dep.name}, "created_in_wms": bool(answer.get("created")),
            "created_in_hr": created_here, "adopted_manual_instance": adopting_manual, "reopened": reopening, "what": what,
            "rotated": {"sso_secret": new_sso, "ingest_key": new_key},
            "locations_seeded": seeded if isinstance(seeded, (int, list)) else None,
            "console_url": answer.get("console_url") if _public_url_ok(str(answer.get("console_url") or "")) else None,
            "pda_url": answer.get("pda_url") if _public_url_ok(str(answer.get("pda_url") or "")) else None,
            "last_sync_at": inst.last_sync_at,
            "note": f"已{what}：WMS 和本系统用的是同一套密钥，不用复制粘贴任何东西"}


def deactivate(db: Session, user: User, wh: Warehouse, body: DeactivateIn) -> dict:
    """停用 the warehouse's HR 托管 WMS: the WMS refuses logins and sign-on for it and skips it in its loops (data kept);
    here the instance and its push key stop. Without force nothing changes unless the WMS confirmed."""
    code = wh.code.strip().upper()
    current = _active_instances(db, code)
    managed = [i for i in current if i.deployment_id is not None]
    if not managed:
        if current:
            raise HTTPException(409, "这个仓的 WMS 是手工对接的：请在「客户仓 WMS」里停用（再到那套 WMS 里停用）")
        raise HTTPException(404, "这个仓没有开通中的 WMS")
    warnings = []
    for inst in managed:
        dep = db.get(WmsDeployment, inst.deployment_id)
        try:
            if dep is None:
                raise PlatformError(502, "这条登记的 WMS 部署已不存在")
            platform_call(dep, "POST", f"/api/v1/platform/tenants/{inst.tenant_slug}/deactivate", {})
            inst.last_sync_error = None
        except PlatformError as exc:
            if not body.force:
                raise HTTPException(exc.status, exc.message + "（要只在本系统停用，请勾选「WMS 连不上也停用」）")
            # forced: HR does stop it here, so the bare reason (never "本系统什么都没改")
            warnings.append(exc.reason)
            inst.last_sync_error = ("只在本系统停用了：" + exc.reason)[:500]
        inst.active, inst.last_sync_at = False, datetime.utcnow()
        if inst.ingest_source_id and (src := db.get(IngestSource, inst.ingest_source_id)) is not None:
            src.enabled = False
        db.add(AuditLog(username=user.username, user_display=user.display_name, action="wms_deactivate", target_table="wms_instances",
                        target_id=str(inst.id), detail=(f"{code}：停用 WMS（仓代码 {inst.tenant_slug}）"
                                                        + ("；WMS 没有确认，只在本系统停用：" + warnings[-1] if inst.last_sync_error else ""))[:1000]))
    db.commit()
    return {"warehouse_code": code, "deactivated": [i.id for i in managed], "warnings": warnings,
            "note": "已停用：WMS 里的数据都保留，重新开通即可恢复" if not warnings else "只在本系统停用了：WMS 那边还要有人停用"}


def instance_status(db: Session, wh: Warehouse) -> dict:
    """The warehouse's WMS as HR knows it, plus the WMS's own status for HR 托管 instances (GET …/tenants/{slug};
    an unreachable WMS is reported, not raised). No secrets."""
    code = wh.code.strip().upper()
    out = []
    for inst in db.scalars(select(WmsInstance).where(func.upper(WmsInstance.warehouse_code) == code).order_by(WmsInstance.id)).all():
        row = {"instance_id": inst.id, "name": inst.name, "active": inst.active, "managed": inst.deployment_id is not None,
               "tenant_slug": inst.tenant_slug, "base_url": inst.base_url, "deployment_id": inst.deployment_id,
               "wms_mode": inst.wms_mode, "last_sync_at": inst.last_sync_at, "last_sync_error": inst.last_sync_error,
               "downlink_pulled_at": inst.downlink_pulled_at, "downlink_version": inst.downlink_version, "remote": None, "remote_error": None}
        dep = db.get(WmsDeployment, inst.deployment_id) if inst.deployment_id else None
        if dep is not None:
            try:
                _, data = platform_call(dep, "GET", f"/api/v1/platform/tenants/{inst.tenant_slug}")
                row["remote"] = {k: data.get(k) for k in ("slug", "name", "warehouse_code", "wms_mode", "active", "managed_by",
                                                          "hr_linked", "users", "last_push_at", "last_downlink_at")}
            except PlatformError as exc:
                row["remote_error"] = exc.reason
        out.append(row)
    return {"warehouse_code": code, "wms_mode": wh.wms_mode, "instances": out}


# ── 人员名单下发的开关 (phase 2, contract R1; docs/HR与WMS仓库打通方案.md 1.3, 2.6, 6.6, 6.7) ──
# The roster is a new data flow (emp_no + short name to the WMS): off by default. An admin switches it on only after
# confirming that the record of processing activities (VVT) is updated and the employees are informed; who and when is
# kept (the setting row, the confirmation row, the audit log). Sibling of GET /api/v1/wms/roster-name-policy.

ROSTER_SYNC_READERS = {"admin", "operations_director"}   # as the readers of roster-name-policy


class RosterSyncIn(BaseModel):
    enabled: StrictBool
    vvt_updated: StrictBool = False          # 处理活动记录已写进这条数据流
    employees_informed: StrictBool = False   # 员工已被告知


@router.get("/roster-sync")
def get_roster_sync(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Is the roster sent to the WMS, who switched it and when, and who confirmed what (admin and operations director)."""
    from backend.services import wms_downlink as dl
    if user.role not in ROSTER_SYNC_READERS:
        raise HTTPException(403, "只有管理员和运营总监可以查看人员名单下发的开关")
    return dl.roster_sync_state(db)


@router.put("/roster-sync")
def set_roster_sync(body: RosterSyncIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Admin only. On only with vvt_updated and employees_informed both true (else 422, nothing changes); off needs no
    confirmation. Stored as the system setting wms_roster_enabled (系统设置 cannot change it) plus the confirmation
    (wms_roster_confirmation: both confirmations, who, when); each change is audited. The WMS follows with its next
    pull (about a minute): on → accounts by the roster; off → no roster in the snapshot, the WMS keeps the accounts it has
    and goes back to making them at single sign-on (6.7)."""
    from backend.models.system_setting import SystemSetting
    from backend.services import settings_store
    from backend.services import wms_downlink as dl
    if user.role != "admin":
        raise HTTPException(403, "只有管理员可以打开或关闭人员名单下发")
    if body.enabled:
        missing = [label for code, label in dl.ROSTER_CONFIRMATIONS.items() if getattr(body, code) is not True]
        if missing:
            raise HTTPException(422, "打开人员名单下发之前请先确认：" + "；".join(missing) + "。确认之前什么都没改")
    who = user.display_name or user.username
    settings_store.load(db)   # compare against the database, not this process's cache (another worker may have saved)
    old = dl.roster_enabled(db)
    settings_store.save(db, {dl.ROSTER_ENABLED_KEY: body.enabled}, who, allow_guarded=True)
    if body.enabled and not old:
        now = datetime.utcnow().replace(microsecond=0)
        value = json.dumps({"vvt_updated": True, "employees_informed": True, "confirmed_by": who,
                            "confirmed_at": now.isoformat() + "Z"}, ensure_ascii=False)
        row = db.get(SystemSetting, dl.ROSTER_CONFIRMATION_KEY)
        if row is None:
            db.add(SystemSetting(key=dl.ROSTER_CONFIRMATION_KEY, value=value, updated_by=who, updated_at=now))
        else:
            row.value, row.updated_by, row.updated_at = value, who, now
    if old != body.enabled:
        detail = ("WMS 人员名单下发：关 → 开（已确认：" + "；".join(dl.ROSTER_CONFIRMATIONS.values()) + "）" if body.enabled
                  else "WMS 人员名单下发：开 → 关（WMS 下一轮同步起不再按名单建号、停号，已建的账号保留）")
        db.add(AuditLog(username=user.username, user_display=user.display_name, action="wms_roster_enabled",
                        target_table="system_settings", target_id=dl.ROSTER_ENABLED_KEY, detail=detail))
    db.commit()
    settings_store.load(db)
    return dl.roster_sync_state(db)


# ── 仓库扫码作业: the WMS this person may enter today (phase 2, contract R5; docs/HR与WMS仓库打通方案.md 4.3) ──
# GET /api/v1/wms-links/mine — its own prefix; its routes are added to `router` below, so main.py's existing
# include_router(wms_links.router) serves them (FastAPI copies each route with its full path).

mine_router = APIRouter(prefix="/api/v1/wms-links", tags=["client warehouse WMS"])
PDA_ROLES = TARGET_ROLES["pda"]          # admin / worker: who can open the PDA


@mine_router.get("/mine")
def my_wms_links(user: User = Depends(get_current_user), db: Session = Depends(get_db), response: Response = None):
    """For the 「仓库扫码作业」 card (worker portal 我的作业): every client-warehouse WMS this person may enter today, by the
    rule of single sign-on (access_for: a worker only where they may work today — home / secondary warehouse or an active
    placement there —, a team leader at their sites with an employee record, managers in their appointment, overrides
    first). Only roles that open the PDA: [{instance_id, warehouse_code, warehouse_name, wms_role, here_today, can_pda,
    can_console}]. No sign-on links (a list can be kept by a cache or the service worker): on the click the card asks
    POST /api/v1/wms/instances/{instance_id}/launch {target: 'pda'} for a one-time link. Cache-Control: no-store.
    An account without an employee record → []."""
    from backend.models.employee import Employee
    from backend.services.access import business_date
    _no_store(response)
    employee = db.scalar(select(Employee).where(Employee.user_id == user.id))
    if employee is None or not user.is_active:
        return []
    today_sites: set[str] = set()
    if employee.status == "active":
        from backend.routers.clock import employee_site_codes
        today_sites = employee_site_codes(db, employee, business_date())
    names = {w.code.upper(): w.name for w in db.scalars(select(Warehouse)).all()}
    out = []
    for inst in db.scalars(select(WmsInstance).where(WmsInstance.active.is_(True)).order_by(WmsInstance.warehouse_code, WmsInstance.name)).all():
        role, _ = access_for(db, user, inst)
        if role not in PDA_ROLES:
            continue
        code = (inst.warehouse_code or "").strip().upper() or None
        out.append({"instance_id": inst.id, "warehouse_code": code, "warehouse_name": names.get(code or "", inst.name) if code else inst.name,
                    "wms_role": role, "here_today": bool(code and code in today_sites),
                    "can_pda": True, "can_console": role == "admin"})
    # today's sites first (the card opens the first one), then by warehouse code
    return sorted(out, key=lambda r: (not r["here_today"], r["warehouse_code"] or "~", r["instance_id"]))


router.routes.extend(mine_router.routes)
