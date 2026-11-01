"""客户仓 WMS: the WMS deployments at client warehouses, who may enter them, and one-click sign-on."""
from __future__ import annotations

import base64
import json
import os
import re
import secrets
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.audit_log import AuditLog
from backend.models.operation import IngestSource
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.models.wms_link import WmsInstance, WmsUserLink
from backend.routers.operations import _hash_key, _new_key, _scopes_str
from backend.services.wms_sso import access_for, encrypt_secret, launch_url, revoke

router = APIRouter(prefix="/api/v1/wms", tags=["client warehouse WMS"])
TARGET_ROLES = {"console": {"admin", "worker"}, "pda": {"admin", "worker"}, "oms": {"client", "admin"}}


def _admin(user: User) -> None:
    if user.role != "admin":
        raise HTTPException(403, "只有管理员可以管理客户仓 WMS")


def _view(db: Session, inst: WmsInstance, user: User, admin: bool) -> dict:
    role, client_code = access_for(db, user, inst)
    out = {"id": inst.id, "name": inst.name, "warehouse_code": inst.warehouse_code, "base_url": inst.base_url,
           "active": inst.active, "my_role": role, "my_client_code": client_code,
           "targets": [t for t, roles in TARGET_ROLES.items() if role in roles]}
    if admin:
        out.update({"tenant_slug": inst.tenant_slug, "notes": inst.notes, "created_by": inst.created_by})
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
    inst.name, inst.base_url, inst.tenant_slug = body.name.strip(), body.base_url.strip().rstrip("/"), body.tenant_slug.strip().lower()
    inst.warehouse_code = body.warehouse_code.strip().upper() if body.warehouse_code else None
    inst.active, inst.notes = body.active, body.notes
    if body.secret:
        inst.secret_cipher = encrypt_secret(body.secret.strip())
    if inst.ingest_source_id:
        src = db.get(IngestSource, inst.ingest_source_id)
        if src is not None:
            src.enabled = body.active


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


@router.post("/instances/{inst_id}/launch")
def launch(inst_id: int, body: LaunchIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """One-time sign-on link (valid 60 s) into that WMS page."""
    inst = db.get(WmsInstance, inst_id)
    if inst is None or not inst.active:
        raise HTTPException(404, "该 WMS 不存在或已停用")
    role, _ = access_for(db, user, inst)
    if role is None or role not in TARGET_ROLES[body.target]:
        raise HTTPException(403, "你没有进入该页面的权限")
    try:
        return {"url": launch_url(db, user, inst, body.target)}
    except PermissionError:
        raise HTTPException(403, "你没有进入该 WMS 的权限")
