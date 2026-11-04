"""WMS 平台开通接口 — contract P1 (docs/HR与WMS仓库打通方案.md 3.e). HR opens, updates and stops a warehouse (tenant) of
this deployment with one call from its warehouse page, instead of generating and pasting a 对接码.

Switch and authentication
· WMS_PLATFORM_KEY (at least 32 characters) turns it on. Unset or shorter → every endpoint here answers 404 exactly
  like a path that does not exist (feature off).
· Authorization: Bearer <WMS_PLATFORM_KEY>. The two keys are compared as SHA-256 digests with hmac.compare_digest
  (constant time; the key length does not show either). Missing or wrong → 401 without a reason. The check runs before
  the body is read, so a caller without the key learns nothing from validation errors.

GET  /api/v1/platform/ping                       HR's 测试连接 → {ok: true, instance_slug} (instance_slug = WMS_INSTANCE_SLUG,
     '' on a shared deployment). Wrong key 401, feature off 404, like every endpoint here.
PUT  /api/v1/platform/tenants/{slug}             create or update, idempotent. slug = HR warehouse code lower-case,
     [a-z0-9-]{2,40}. Body {name, warehouse_code, wms_mode labour|hub|stock, active, hr_url, sso_secret, ingest_key,
     admin? {username, display_name}, adopt?}. A missing warehouse is created (managed_by 'hr'); a warehouse set up by
     hand (managed_by '' / 'manual') is taken over only with adopt: true, else 409. Default locations per mode are added
     on the first create only, and only when the warehouse has none; nothing is ever deleted.
     → {slug, tenant_id, created, wms_mode, active, locations_seeded, console_url, pda_url} (+ admin_created with admin)
GET  /api/v1/platform/tenants/{slug}             status, never a secret → {slug, name, warehouse_code, wms_mode, active,
     managed_by, hr_linked, users (active accounts per role), last_push_at, last_downlink_at}
POST /api/v1/platform/tenants/{slug}/deactivate  停用 → active false: logins and HR sign-on are refused
     (「这个仓的 WMS 已停用」), open sessions end at their next request, the background loops skip the warehouse, every
     record is kept. A PUT with active true starts it again.

What a PUT stores is what pasting the 对接码 stores (main.hr_link_connect): erp_warehouse_code, the HR push key in
erp_key_ciphertext, hr_url, the sign-on secret in hr_sso_secret_ciphertext (both encrypted with main.encrypt_key, i.e.
WMS_ENCRYPTION_KEY) and hr_linked_at — so the HR pushes (hrjobs, hrkpis, the outbox), the HR downlink (hrsync) and
single sign-on (sso) work unchanged. Events that were stuck because the link was missing or refused are queued again;
events HR refused for a reason of its own (「HR 拒收：…」) wait for a person (系统设置 › 对接 HR 系统 › 重试).
Once HR manages a warehouse (managed_by 'hr'), its own admins can no longer paste a 对接码, 断开 or set the manual ERP
key (409 「这个仓由 HR 托管：…」, main.refuse_if_hr_managed); GET /api/v1/settings/hr-link shows managed_by.
停用 also refuses the clients' open-API keys (/openapi/v1/*) and ERP task pushes (403 「这个仓的 WMS 已停用」).
Data boundary: no people data travels here, except the optional first admin's username and display name; that account
gets no usable password (sign in from HR, or set one once with WMS_ADMIN_RESET_ONCE)."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError, field_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

import main
from main import Outbox, Tenant, User, WarehouseLocation, db_session, utcnow

router = APIRouter(prefix="/api/v1/platform", tags=["platform"], include_in_schema=False)
log = logging.getLogger("wms.platform")

MIN_KEY_LENGTH = 32
SLUG_RE = re.compile(r"[a-z0-9-]{2,40}")
MODES = ("labour", "hub", "stock")
STOCK_REFUSED = "自营仓（stock）暂不开放：我们没有自己的仓，请选 labour（只派人）或 hub（甲方仓作业）"
ROLES = ("admin", "worker", "client")
# first create only, and only when the warehouse has no location at all: (code, name, zone type, pick sequence, priority).
# Names can be changed in the WMS later. hub / stock: what the flows look for — receiving (goods in), storage and pick
# (putaway, waves, replenishment), returns (return parcels), quarantine (mode-A returns refuse with 409 without a
# quarantine location whose code does not start with BATT), the battery quarantine BATT-Q01 (else created on first use
# with a warning) and a dock (yard / dock scheduling). labour (unloading yard, project site): a dock only.
_HUB_LOCATIONS = (
    ("RCV-01", "收货暂存位", "receiving", 0, 50),
    ("RES-A01", "储存区 A 01", "storage", 0, 50),
    ("PICK-A01", "拣选区 A 01", "pick", 10, 50),
    ("RET-01", "退货待检位", "returns", 0, 50),
    ("QUAR-01", "质检隔离位", "quarantine", 0, 50),
    ("BATT-Q01", "锂电隔离位（请按现场实际的防火位置改名）", "quarantine", 0, 10),
    ("DOCK-01", "车辆泊位 01（月台）", "dock", 0, 50),
)
DEFAULT_LOCATIONS = {"labour": (("DOCK-01", "车辆泊位 01（月台）", "dock", 0, 50),), "hub": _HUB_LOCATIONS, "stock": _HUB_LOCATIONS}
FIELD_HINTS = {
    "name": "仓库名称 name：必填，最多 160 个字",
    "warehouse_code": "仓库代码 warehouse_code：必填，最多 80 个字",
    "wms_mode": "模式 wms_mode：只能是 labour、hub 或 stock",
    "active": "启用 active：必填，true 或 false",
    "hr_url": "HR 地址 hr_url：必填，https://…（本机测试可用 http://localhost）",
    "sso_secret": "单点登录密钥 sso_secret：必填，32–200 个字符，不能有空格",
    "ingest_key": "推送密钥 ingest_key：必填，20–200 个字符，不能有空格",
    "admin": "首个管理员 admin：username 必填（最多 100 个字），display_name 最多 160 个字",
    "adopt": "接管 adopt：true 或 false",
}


# ── switch and key ───────────────────────────────────────────────────────────

def platform_key() -> str:
    """WMS_PLATFORM_KEY when it is long enough; '' = the platform API is off."""
    key = os.getenv("WMS_PLATFORM_KEY", "").strip()
    return key if len(key) >= MIN_KEY_LENGTH else ""


if os.getenv("WMS_PLATFORM_KEY", "").strip() and not platform_key():
    print(f"WMS: WMS_PLATFORM_KEY is shorter than {MIN_KEY_LENGTH} characters — the platform API (HR 开通 WMS) stays off")


def require_platform(authorization: Optional[str] = Header(default=None)) -> None:
    key = platform_key()
    if not key:
        raise HTTPException(404, "Not Found")  # the same answer as a path that does not exist
    supplied = authorization[7:].strip() if authorization and authorization[:7].lower() == "bearer " else ""
    if not hmac.compare_digest(hashlib.sha256(key.encode()).digest(), hashlib.sha256(supplied.encode()).digest()):
        raise HTTPException(401, "Unauthorized", headers={"WWW-Authenticate": "Bearer"})


# ── request body ─────────────────────────────────────────────────────────────

def _no_space(value: str) -> str:
    if any(ch.isspace() for ch in value):
        raise ValueError("contains whitespace")
    return value


class AdminIn(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)
    username: str = Field(min_length=1, max_length=100)
    display_name: str = Field(default="", max_length=160)


class TenantIn(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=160)
    warehouse_code: str = Field(min_length=1, max_length=80)
    wms_mode: Literal["labour", "hub", "stock"]
    active: StrictBool
    hr_url: str = Field(min_length=1, max_length=300)
    sso_secret: str = Field(min_length=32, max_length=200)
    ingest_key: str = Field(min_length=20, max_length=200)
    admin: Optional[AdminIn] = None
    adopt: StrictBool = False

    @field_validator("hr_url")
    @classmethod
    def _hr_url(cls, value: str) -> str:
        value = value.rstrip("/")
        if not main._valid_hr_url(value):
            raise ValueError("not https")
        return value

    @field_validator("sso_secret", "ingest_key")
    @classmethod
    def _secret(cls, value: str) -> str:
        return _no_space(value)


def _problem(exc: ValidationError) -> str:
    """Field and rule only — never the submitted value (it may be a secret)."""
    hints = []
    for err in exc.errors(include_input=False, include_url=False):
        field = str((err.get("loc") or ("",))[0])
        hints.append(FIELD_HINTS.get(field, f"{field}：格式不对"))
    return "请求不完整或格式不对：" + "；".join(dict.fromkeys(hints))


async def _read_body(request: Request) -> TenantIn:
    try:
        data = json.loads((await request.body()) or b"{}")
    except ValueError:
        raise HTTPException(422, "请求体不是 JSON")
    if not isinstance(data, dict):
        raise HTTPException(422, "请求体必须是一个 JSON 对象")
    try:
        return TenantIn.model_validate(data)
    except ValidationError as exc:
        raise HTTPException(422, _problem(exc))


def _slug(raw: str, *, writing: bool) -> str:
    slug = (raw or "").strip()
    if not SLUG_RE.fullmatch(slug):
        raise HTTPException(422, "仓代码 slug 只能用小写字母、数字和连字符，2–40 位（HR 仓库代码的小写）")
    if main.WMS_INSTANCE_SLUG and slug != main.WMS_INSTANCE_SLUG:
        if writing:
            raise HTTPException(409, f"这套 WMS 只服务仓库 {main.WMS_INSTANCE_SLUG}（设置了 WMS_INSTANCE_SLUG）：别的仓请开在共享的 WMS 部署上")
        raise HTTPException(404, "这套 WMS 里没有这个仓")
    return slug


def _find(db: Session, slug: str) -> Tenant:
    tenant = db.scalar(select(Tenant).where(Tenant.slug == slug))
    if tenant is None:
        raise HTTPException(404, "这套 WMS 里没有这个仓")
    return tenant


def _public_base(request: Request) -> str:
    return (os.getenv("WMS_PUBLIC_URL", "").strip() or str(request.base_url)).rstrip("/")


# ── create / update ──────────────────────────────────────────────────────────

def seed_locations(db: Session, tenant_id: str, mode: str) -> int:
    """The mode's default locations, only when the warehouse has no location yet. Returns how many were added."""
    if db.scalar(select(WarehouseLocation.id).where(WarehouseLocation.tenant_id == tenant_id).limit(1)):
        return 0
    rows = DEFAULT_LOCATIONS.get(mode, ())
    for code, name, zone, sequence, priority in rows:
        db.add(WarehouseLocation(tenant_id=tenant_id, code=code, name=name, zone_type=zone, pick_sequence=sequence,
                                 priority=priority, capacity_units=0, active=True, allow_mixed_sku=True, frozen=False))
    db.flush()
    return len(rows)


def _ensure_admin(db: Session, tenant_id: str, admin: AdminIn) -> bool:
    """The optional first admin: created once, never changed afterwards (an existing username is left as it is). It gets
    no usable password — sign in from HR, or set one once with WMS_ADMIN_RESET_ONCE."""
    if db.scalar(select(User.id).where(User.tenant_id == tenant_id, User.username == admin.username)):
        return False
    db.add(User(tenant_id=tenant_id, username=admin.username, display_name=admin.display_name or admin.username,
                password_hash=main.pwd.hash(secrets.token_urlsafe(32)), role="admin"))
    db.flush()
    return True


def _requeue_link_blocked(db: Session, tenant_id: str) -> int:
    """Events stuck because the link was missing or the old key was refused get another chance with the new link.
    Events HR refused for a reason of its own (HR 拒收) stay for a person to look at."""
    rows = db.scalars(select(Outbox).where(Outbox.tenant_id == tenant_id, Outbox.state == "blocked",
                                           ~Outbox.last_error.startswith(main.HR_REJECTED))).all()
    for item in rows:
        item.state, item.next_attempt_at, item.last_error = "pending", utcnow(), ""
    return len(rows)


def _apply(db: Session, slug: str, body: TenantIn, base: str) -> dict:
    tenant = db.scalar(select(Tenant).where(Tenant.slug == slug).with_for_update())
    created, adopted = tenant is None, False
    if created:
        tenant = Tenant(slug=slug, name=body.name, managed_by="hr")
        db.add(tenant)
    elif (tenant.managed_by or "") != "hr":
        if not body.adopt:
            raise HTTPException(409, "这个 WMS 仓是手工建的，确认接管请加 adopt")
        tenant.managed_by, adopted = "hr", True
    # 0.10 / K14: only a change TO stock is refused (HR re-sends the current mode on every sync and key change, so a
    # warehouse that already is stock keeps syncing); stock is open only with WMS_ALLOW_STOCK (tests, demos)
    old_mode = "" if created else main.tenant_mode(db, tenant)
    if body.wms_mode == "stock" and (created or (tenant.wms_mode or "") != "stock") and not main.allow_stock():
        raise HTTPException(422, STOCK_REFUSED)
    switch_report = None
    if not created and old_mode != body.wms_mode:  # every later mode switch runs the go-live checklist (C§3.6 第 5 条)
        from ext import modeswitch
        switch_report = {"from": old_mode, "to": body.wms_mode, "items": modeswitch.tenant_items(db, tenant.id)}
        open_items = [v for v in switch_report["items"].values() if v["count"]]
        switch_report["open_items"] = len(open_items)
        if open_items:
            from ext.common import raise_exception
            raise_exception(db, tenant.id, "mode_switch_open_items",
                            f"模式从 {old_mode} 切到 {body.wms_mode}：还有待决定的事项（单据按建单时的行为走完）— "
                            + "；".join(f"{v['label']} {v['count']}：{v['decision']}" + modeswitch.fee_ids_note(v)
                                       for v in open_items),
                            dedupe_key=f"mode-switch:{old_mode}:{body.wms_mode}:{utcnow():%Y%m%d}", severity="critical")
    tenant.name, tenant.wms_mode, tenant.active = body.name, body.wms_mode, body.active
    # exactly what pasting the 对接码 stores (main.hr_link_connect)
    tenant.erp_warehouse_code = body.warehouse_code
    tenant.erp_client_code = ""  # work scope only: never bind a partner client here
    tenant.erp_key_ciphertext = main.encrypt_key(body.ingest_key)
    tenant.hr_url = body.hr_url
    tenant.hr_sso_secret_ciphertext = main.encrypt_key(body.sso_secret)
    tenant.hr_linked_at = utcnow()
    db.flush()
    seeded = seed_locations(db, tenant.id, body.wms_mode) if created else 0
    admin_created = _ensure_admin(db, tenant.id, body.admin) if body.admin else None
    requeued = 0 if created else _requeue_link_blocked(db, tenant.id)
    db.commit()
    log.info("platform %s tenant %s (%s, mode %s, %s)%s: %d locations seeded, %d events re-queued", "created" if created else "updated",
             slug, body.warehouse_code, body.wms_mode, "active" if body.active else "停用", " · adopted" if adopted else "", seeded, requeued)
    out = {"slug": slug, "tenant_id": tenant.id, "created": created, "wms_mode": tenant.wms_mode, "active": not main.tenant_inactive(tenant),
           "locations_seeded": seeded, "console_url": f"{base}/console?slug={slug}", "pda_url": f"{base}/pda?slug={slug}"}
    if admin_created is not None:
        out["admin_created"] = admin_created
    if switch_report is not None:
        out["mode_switch_report"] = switch_report
    return out


def upsert_tenant(slug: str, body: TenantIn, base: str) -> dict:
    """One PUT. Two first creates of the same slug at once: the loser sees the unique slug and runs again as an update."""
    for attempt in (1, 2):
        with main.SessionLocal() as db:
            try:
                result = _apply(db, slug, body, base)
            except IntegrityError:
                db.rollback()
                if attempt == 2:
                    raise HTTPException(409, "这个仓正在被同时开通：请稍后再同步一次")
                continue
        if result["created"]:
            from ext import ai_admin  # the number of warehouses decides who owns the AI default
            ai_admin.invalidate()
        return result
    raise HTTPException(409, "这个仓正在被同时开通：请稍后再同步一次")  # pragma: no cover


# ── status ───────────────────────────────────────────────────────────────────

def _iso(value) -> Optional[str]:
    return main.as_utc(value).isoformat() if value else None


def tenant_status(db: Session, tenant: Tenant) -> dict:
    from ext import hrsync
    counts = dict(db.execute(select(User.role, func.count(User.id)).where(User.tenant_id == tenant.id, User.active.is_(True))
                             .group_by(User.role)).all())
    state = hrsync.sync_state(db, tenant.id, create=False)
    last_push = db.scalar(select(func.max(Outbox.sent_at)).where(Outbox.tenant_id == tenant.id, Outbox.state == "sent"))
    return {"slug": tenant.slug, "name": tenant.name, "warehouse_code": tenant.erp_warehouse_code or "", "wms_mode": tenant.wms_mode or "",
            "active": not main.tenant_inactive(tenant), "managed_by": tenant.managed_by or "", "hr_linked": hrsync.paired(tenant),
            "users": {**{role: 0 for role in ROLES}, **{str(k): int(v) for k, v in counts.items()}},
            "last_push_at": _iso(last_push), "last_downlink_at": _iso(state.last_success_at if state else None)}


# ── endpoints ────────────────────────────────────────────────────────────────

@router.get("/ping")
def ping(_: None = Depends(require_platform)):
    """HR's 测试连接: the address and the key are right. instance_slug = WMS_INSTANCE_SLUG ('' = a shared deployment; set =
    this deployment serves that one warehouse only and a PUT for any other slug answers 409). Nothing else, no secret."""
    return {"ok": True, "instance_slug": main.WMS_INSTANCE_SLUG or ""}


@router.put("/tenants/{slug}")
async def put_tenant(slug: str, request: Request, _: None = Depends(require_platform)):
    """建仓或更新（开通 / 同步）. The key is checked before the body is read."""
    body = await _read_body(request)
    return await run_in_threadpool(upsert_tenant, _slug(slug, writing=True), body, _public_base(request))


@router.get("/tenants/{slug}")
def get_tenant(slug: str, _: None = Depends(require_platform), db: Session = Depends(db_session)):
    return tenant_status(db, _find(db, _slug(slug, writing=False)))


@router.post("/tenants/{slug}/deactivate")
def deactivate_tenant(slug: str, _: None = Depends(require_platform), db: Session = Depends(db_session)):
    tenant = _find(db, _slug(slug, writing=False))
    if (tenant.managed_by or "") != "hr":
        raise HTTPException(409, "这个 WMS 仓是手工建的，不归 HR 管：要由 HR 停用，先用 adopt 接管（PUT 加 adopt）")
    if not main.tenant_inactive(tenant):
        tenant.active = False
        db.commit()
        log.info("platform tenant %s 停用 (data kept)", tenant.slug)
    return tenant_status(db, tenant)
