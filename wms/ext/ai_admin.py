"""智能体模型（AI）/api/v2/ai/admin — the warehouse admin pastes model keys in 系统设置 instead of Railway variables.
Same endpoints and response shapes as the HR router (backend/routers/ai_admin.py); the WMS keeps its own keys
because it is deployed on its own.

GET ''                    registry + what is configured (key_hint only, never the key) + which provider is in use
PUT '/{provider}'         save key / model / base_url, set active (one at a time) or enabled
DELETE '/{provider}'      forget the key (and active)
POST '/{provider}/test'   one tiny completion against that provider; result recorded on the row
POST '/clear-cache'       drop the 60-second process cache (normally not needed; every change already does it)

· Keys are Fernet-encrypted with WMS_ENCRYPTION_KEY (main.encrypt_key / decrypt_key, the same mechanism as the
  ERP key); the API only ever returns key_hint (last 4 characters).
· Per warehouse (several client warehouses can share one deployment): rows have a tenant_id; '' is the deployment
  default — every row saved before this change is one. Which rows apply to a warehouse: its own as soon as it saved
  any, else the deployment default, else the environment (ai_provider). Who edits what:
    - the admin of the warehouse that owns the default edits the default (scope 'default'). The owner is
      WMS_AI_DEFAULT_TENANT (a slug), else the pinned WMS_INSTANCE_SLUG, else the only warehouse of a one-warehouse
      deployment — so a one-warehouse deployment works exactly as before. With several warehouses and neither variable
      nobody edits the default through the API: IT sets WMS_AI_DEFAULT_TENANT (our own warehouse) or the environment keys.
    - every other admin edits only their own warehouse's rows (scope 'own'); until they save one, they see the
      default read-only (scope 'inherited'). No admin can change, see or test another warehouse's settings.
  The warehouse of a request is the signed-in session's (TenantScopeMiddleware reads the signed JWT); a call outside a
  request (background job, test) sees the default.
· Importing this module installs `ai_provider.config_loader`: a 60-second process cache in front of the table that
  opens main.SessionLocal() itself and swallows every exception — a deployment without the table simply sees no
  rows, i.e. environment-only behaviour. Every change here calls invalidate() so a saved key is used at once.
· Where a key may go: base_url is parsed (urllib), https with a real host; plain http only for exactly localhost /
  127.0.0.1 / ::1 and only in the deployment default. A warehouse's own rows (scope 'own' / 'inherited' → own) may set
  a base_url only together with a key of their own and only to a public https address: the deployment's environment
  key is never sent to an address a warehouse admin typed in (ai_provider ignores such a base_url; save and test answer
  400). Clearing a warehouse's key also clears its base_url.
· Changes are logged with the hint only, never the key."""
from __future__ import annotations

import contextlib
import ipaddress
import logging
import os
import threading
import time
from contextvars import ContextVar
from typing import Iterator, Optional
from urllib.parse import urlsplit

import jwt
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import DateTime, inspect, select, text
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateTable

import main
from main import Tenant, User, db_session, require_roles, utcnow
from ext import ai_provider as P
from ext.models import WmsAiProviderConfig

router = APIRouter(prefix="/api/v2/ai/admin", tags=["ai-admin"])
log = logging.getLogger("wms.ai_admin")

CACHE_SECONDS = 60
TEST_SYSTEM = "你是系统的连接测试助手。只用一个词回答。"
TEST_PROMPT = "回答一个词：你好"
DEFAULT_SCOPE = ""  # tenant_id of the deployment default rows
_lock = threading.Lock()
_cache: dict = {"at": 0.0, "rows": [], "owner": ""}
# the warehouse of the current request (TenantScopeMiddleware); None = no signed-in warehouse → the deployment default
_request_tenant: ContextVar[Optional[str]] = ContextVar("wms_ai_tenant", default=None)
SCOPE_NOTES = {
    "default": "这里改的是整套 WMS 的默认模型设置：还没有自己设置的仓都用它。",
    "own": "这个仓用自己的模型设置：只对这个仓生效，别的仓看不到也改不了；整套 WMS 的默认设置不受影响。",
    "inherited": "这个仓还没有自己的模型设置，正在用整套 WMS 的默认设置（只读，密钥只显示末 4 位）。在这里保存任何一项，"
                 "就改用这个仓自己的设置；默认设置不会被改。",
}


# ── Encryption helpers (WMS_ENCRYPTION_KEY via main) ─────────────────────────────
def encrypt(value: str) -> str:
    return main.encrypt_key(value)


def decrypt(value: Optional[str]) -> str:
    if not value:
        return ""
    try:
        return main.decrypt_key(value)
    except Exception:   # wrong WMS_ENCRYPTION_KEY or damaged row → behave as "no key"
        return ""


def hint(key: str) -> str:
    """The last 4 characters — enough to recognise a key, useless to anyone else."""
    key = (key or "").strip()
    return key[-4:] if len(key) >= 8 else ""


# ── which warehouse: owner of the default, the request's warehouse ──────────────
def default_owner(db: Session) -> str:
    """Id of the warehouse whose admin edits the deployment default; '' = nobody through the API.
    WMS_AI_DEFAULT_TENANT (slug), else the pinned WMS_INSTANCE_SLUG, else the only warehouse of the deployment — but never
    on a deployment with the platform API on (WMS_PLATFORM_KEY) and never an HR-managed warehouse: there nobody owns the
    default through the API, only the env / WMS_AI_DEFAULT_TENANT does."""
    slug = (os.getenv("WMS_AI_DEFAULT_TENANT", "") or main.WMS_INSTANCE_SLUG or "").strip().lower()
    if slug:
        return db.scalar(select(Tenant.id).where(Tenant.slug == slug)) or ""
    if os.getenv("WMS_PLATFORM_KEY", "").strip():
        # a deployment HR provisions is shared by design: the first warehouse it opens must not own the default (its
        # admin could point the default address somewhere else, and every later warehouse would send the env key there)
        return ""
    rows = db.execute(select(Tenant.id, Tenant.managed_by).order_by(Tenant.created_at).limit(2)).all()
    if len(rows) != 1 or (rows[0][1] or "") == "hr":
        return ""
    return rows[0][0]


def rows_for(rows: list[dict], owner: str, tenant_id: Optional[str]) -> list[dict]:
    """The rows that apply to one warehouse: its own once it saved any, else the deployment default.
    No warehouse (outside a signed-in request) or the default's owner → the default."""
    default = [r for r in rows if not r.get("tenant_id")]
    if not tenant_id or tenant_id == owner:
        return default
    return [r for r in rows if r.get("tenant_id") == tenant_id] or default


def _session_tenant(headers) -> Optional[str]:
    """The warehouse of a signed WMS session token in the Authorization header; anything else → None."""
    for name, value in headers:
        if name != b"authorization":
            continue
        raw = value.decode("latin-1")
        if not raw.startswith("Bearer ") or not main.JWT_SECRET:
            return None
        try:
            claims = jwt.decode(raw[7:], main.JWT_SECRET, algorithms=["HS256"])
        except Exception:  # noqa: BLE001 - expired, forged, a platform key … → no warehouse
            return None
        tenant = claims.get("tenant") if isinstance(claims, dict) else None
        return str(tenant)[:36] if tenant else None
    return None


class TenantScopeMiddleware:
    """Pure ASGI: the AI settings of the warehouse the caller is signed in to apply for the whole request (the assistant,
    the UI translator and this router all resolve through ai_provider without knowing the user). The token's signature
    is checked; current_user still decides whether the request is allowed at all."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        token = _request_tenant.set(_session_tenant(scope.get("headers") or ()))
        try:
            await self.app(scope, receive, send)
        finally:
            _request_tenant.reset(token)


def install(app) -> None:
    """Called by ext.register(app)."""
    app.add_middleware(TenantScopeMiddleware)


@contextlib.contextmanager
def tenant_scope(tenant_id: Optional[str]) -> Iterator[None]:
    """Resolve as warehouse tenant_id outside a request (scripts, tests)."""
    token = _request_tenant.set(tenant_id)
    try:
        yield
    finally:
        _request_tenant.reset(token)


# ── config_loader hook for ext.ai_provider ──────────────────────────────────────
def row_to_config(row: WmsAiProviderConfig) -> dict:
    return {"tenant_id": row.tenant_id or DEFAULT_SCOPE, "provider": row.provider, "model": row.model, "base_url": row.base_url,
            "api_key": decrypt(row.key_enc), "active": bool(row.active), "enabled": bool(row.enabled)}


def load_configs(db: Session) -> list[dict]:
    """All rows of every scope, decrypted, in the shape ai_provider.config_loader must return (rows_for picks one scope)."""
    return [row_to_config(r) for r in db.scalars(select(WmsAiProviderConfig).order_by(WmsAiProviderConfig.id)).all()]


def invalidate() -> None:
    with _lock:
        _cache["at"] = 0.0
        _cache["rows"] = []
        _cache["owner"] = ""


def cached_loader() -> list[dict]:
    with _lock:
        fresh = bool(_cache["at"]) and time.time() - _cache["at"] < CACHE_SECONDS
        rows, owner = list(_cache["rows"]), _cache["owner"]
    if not fresh:
        try:
            with main.SessionLocal() as db:
                rows, owner = load_configs(db), default_owner(db)
        except Exception:
            rows, owner = [], ""   # table not created yet, DB not reachable → environment only
        with _lock:
            _cache["at"], _cache["rows"], _cache["owner"] = time.time(), rows, owner
    return rows_for(rows, owner, _request_tenant.get())


P.config_loader = cached_loader


# ── start-up migration: provider unique per scope ───────────────────────────────
def migrate_tenant_scope(engine) -> None:
    """Called by main.ensure_added_columns (after tenant_id was added with default ''); idempotent. A table from before
    keys were kept per warehouse has UNIQUE (provider). PostgreSQL drops that constraint and adds a unique index on
    (tenant_id, provider); SQLite cannot drop a constraint, so the table is copied once inside one transaction. The
    existing rows keep tenant_id '' — the deployment default. A failure is logged and the start goes on (the default
    scope keeps working; saving a warehouse's own key would then fail until the next start)."""
    table = WmsAiProviderConfig.__tablename__
    try:
        insp = inspect(engine)
        if table not in insp.get_table_names():
            return
        uniques = insp.get_unique_constraints(table)
        indexes = insp.get_indexes(table)
        old = [u for u in uniques if list(u.get("column_names") or []) == ["provider"]]
        old_ix = [i for i in indexes if i.get("unique") and list(i.get("column_names") or []) == ["provider"]]
        has_new = any(sorted(u.get("column_names") or []) == ["provider", "tenant_id"] for u in uniques) or any(
            i.get("unique") and sorted(i.get("column_names") or []) == ["provider", "tenant_id"] for i in indexes)
        with engine.begin() as conn:
            conn.execute(text(f"UPDATE {table} SET tenant_id = '' WHERE tenant_id IS NULL"))
        if engine.dialect.name == "sqlite":
            if old or old_ix:
                _sqlite_copy_table(engine, table)
            elif not has_new:
                with engine.begin() as conn:
                    conn.execute(text(f"CREATE UNIQUE INDEX IF NOT EXISTS uq_wms_ai_provider_tenant ON {table} (tenant_id, provider)"))
            return
        with engine.begin() as conn:
            for u in old:
                if u.get("name"):
                    conn.execute(text(f'ALTER TABLE {table} DROP CONSTRAINT IF EXISTS "{u["name"]}"'))
            for i in old_ix:
                if i.get("name"):
                    conn.execute(text(f'DROP INDEX IF EXISTS "{i["name"]}"'))
            if not has_new:
                conn.execute(text(f"CREATE UNIQUE INDEX IF NOT EXISTS uq_wms_ai_provider_tenant ON {table} (tenant_id, provider)"))
    except Exception as exc:  # noqa: BLE001 - never stop the start
        log.warning("AI provider table not migrated to per-warehouse keys: %s: %s", type(exc).__name__, str(exc)[:300])
        print(f"WMS: AI provider table not migrated to per-warehouse keys ({type(exc).__name__}: {str(exc)[:200]})")


def _copy_expr(column) -> str:
    """What the copy selects for one column: NOT NULL columns of today's schema get their default where an old row is NULL."""
    if column.name == "tenant_id":
        return "COALESCE(tenant_id, '')"
    if column.nullable or column.primary_key:
        return column.name
    default = column.default
    if default is not None and getattr(default, "is_scalar", False):
        value = default.arg
        literal = ("1" if value else "0") if isinstance(value, bool) else (
            str(value) if isinstance(value, (int, float)) else "'" + str(value).replace("'", "''") + "'")
        return f"COALESCE({column.name}, {literal})"
    if isinstance(column.type, DateTime):
        return f"COALESCE({column.name}, CURRENT_TIMESTAMP)"
    return column.name


def _sqlite_copy_table(engine, table: str) -> None:
    """SQLite: rename, create with today's schema, copy, drop — one explicit transaction (the sqlite3 driver would
    otherwise commit each DDL statement on its own), so a crash leaves either the old or the new table, never neither."""
    tmp = f"{table}_pre_scope"
    columns = {c.name: c for c in WmsAiProviderConfig.__table__.columns}
    create_sql = str(CreateTable(WmsAiProviderConfig.__table__).compile(dialect=engine.dialect))
    raw = engine.raw_connection()
    try:
        dbapi = raw.driver_connection
        previous = dbapi.isolation_level
        dbapi.isolation_level = None  # we issue BEGIN / COMMIT ourselves
        cur = dbapi.cursor()
        try:
            cur.execute("BEGIN")
            present = {row[1] for row in cur.execute(f"PRAGMA table_info({table})").fetchall()}
            copy = [c for c in columns if c in present]
            cur.execute(f"ALTER TABLE {table} RENAME TO {tmp}")
            cur.execute(create_sql)
            picked = ", ".join(_copy_expr(columns[c]) for c in copy)
            cur.execute(f"INSERT INTO {table} ({', '.join(copy)}) SELECT {picked} FROM {tmp}")
            cur.execute(f"DROP TABLE {tmp}")
            cur.execute("COMMIT")
        except Exception:
            cur.execute("ROLLBACK")
            raise
        finally:
            dbapi.isolation_level = previous
    finally:
        raw.close()


# ── Router ──────────────────────────────────────────────────────────────────────
def _entry(provider: str) -> dict:
    e = P.PROVIDERS.get(provider)
    if not e:
        raise HTTPException(404, f"未知的供应商：{provider}")
    return e


def _row(db: Session, provider: str, scope: str) -> Optional[WmsAiProviderConfig]:
    return db.scalar(select(WmsAiProviderConfig).where(WmsAiProviderConfig.tenant_id == scope,
                                                       WmsAiProviderConfig.provider == provider))


def _scope(db: Session, user: User) -> dict:
    """{kind, write, read}: kind 'default' (this admin's warehouse owns the deployment default and edits it), 'own' (the
    warehouse has its own rows) or 'inherited' (no own rows yet: the default is shown read-only, a save starts own rows);
    write = tenant_id a change goes to, read = tenant_id whose rows are shown and used."""
    if user.tenant_id == default_owner(db):
        return {"kind": "default", "write": DEFAULT_SCOPE, "read": DEFAULT_SCOPE}
    own = db.scalar(select(WmsAiProviderConfig.id).where(WmsAiProviderConfig.tenant_id == user.tenant_id).limit(1))
    return {"kind": "own" if own else "inherited", "write": user.tenant_id, "read": user.tenant_id if own else DEFAULT_SCOPE}


def _scope_view(scope: dict) -> dict:
    return {"kind": scope["kind"], "default_editable": scope["kind"] == "default", "note": SCOPE_NOTES[scope["kind"]]}


def _audit(user: User, action: str, provider: str, detail: str, scope: Optional[dict] = None) -> None:
    where = "default" if scope and scope["kind"] == "default" else "warehouse"
    log.info("%s %s [%s] by %s/%s: %s", action, provider, where, user.tenant_id, user.username, detail[:300])


_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
BASE_URL_HTTPS = "接口地址必须以 https:// 开头（本机测试可用 http://localhost）"
BASE_URL_PUBLIC = "这个仓自己的接口地址必须是公网的 https:// 地址：不能指向服务器本机或内网（本机模型只能放在整套 WMS 的默认设置里）"
BASE_URL_OWN_KEY = ("这个仓自己的接口地址只能配这个仓自己的密钥：请在同一行粘贴这个仓自己的密钥再保存，"
                    "或把接口地址清空用默认地址（整套 WMS 的密钥只发往供应商的默认地址）")


def _valid_base_url(url: str, *, local_ok: bool = True) -> bool:
    """Parsed, not prefix-matched: https with a real host and no credentials in the URL; plain http only for exactly
    localhost / 127.0.0.1 / ::1 and only when local_ok (the deployment default). local_ok False (a warehouse's own row
    on a shared deployment) also refuses the server's own machine and private / link-local network addresses."""
    if not url or any(ch.isspace() or ord(ch) < 32 for ch in url):
        return False
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        parts.port  # noqa: B018 - raises ValueError for a port that is not a number in range
    except ValueError:
        return False
    if not host or parts.username is not None or parts.password is not None:
        return False
    if parts.scheme == "http":
        return local_ok and host in _LOCAL_HOSTS
    if parts.scheme != "https":
        return False
    if local_ok:
        return True
    if host in _LOCAL_HOSTS or host.endswith((".localhost", ".local", ".internal")):
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return True  # a name; not resolved here
    return not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified)


def _base_url_problem(row: Optional[WmsAiProviderConfig]) -> Optional[str]:
    """Why this row's saved base_url may not be used (None = fine). A warehouse's own row (tenant_id set) may only send its
    own key to its own address; the deployment default (tenant_id '') may also use a local address."""
    base = ((row.base_url if row else "") or "").strip()
    if not base:
        return None
    warehouse = bool(row.tenant_id)
    if not _valid_base_url(base, local_ok=not warehouse):
        return BASE_URL_PUBLIC if warehouse else BASE_URL_HTTPS
    if warehouse and not row.key_enc:
        return BASE_URL_OWN_KEY
    return None


def _provider_view(entry: dict, row: Optional[WmsAiProviderConfig]) -> dict:
    env_key = bool(P._env_key(entry["key"]))
    configured = bool(row and row.key_enc)
    model_saved = (row.model or "").strip() if row else ""
    base_saved = (row.base_url or "").strip() if row else ""
    return {**{k: v for k, v in entry.items()}, "configured": configured, "key_hint": row.key_hint if configured else None,
            "env_key": env_key, "model": model_saved, "base_url": (base_saved or entry["base_url"]).rstrip("/"),
            "base_url_saved": base_saved, "active": bool(row.active) if row else False, "enabled": bool(row.enabled) if row else True,
            "last_test_at": row.last_test_at if row else None, "last_test_ok": row.last_test_ok if row else None,
            "last_test_note": row.last_test_note if row else None, "updated_by": row.updated_by if row else None,
            "updated_at": row.updated_at if row else None}


@router.get("")
def overview(user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    scope = _scope(db, user)
    rows = {r.provider: r for r in db.scalars(select(WmsAiProviderConfig).where(WmsAiProviderConfig.tenant_id == scope["read"])).all()}
    # the WMS has no on/off switch for the assistant: it answers from the model whenever a key is in use
    return {"providers": [_provider_view(e, rows.get(k)) for k, e in P.PROVIDERS.items()],
            "resolved": P.resolved(), "assistant_enabled": True, "scope": _scope_view(scope)}


class ProviderIn(BaseModel):
    api_key: Optional[str] = Field(None, max_length=500)      # empty / None keeps the stored key
    model: Optional[str] = Field(None, max_length=80)
    base_url: Optional[str] = Field(None, max_length=300)
    active: Optional[bool] = None
    enabled: Optional[bool] = None


@router.put("/{provider}")
def save(provider: str, body: ProviderIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    entry = _entry(provider)
    scope = _scope(db, user)
    row = _row(db, provider, scope["write"]) or WmsAiProviderConfig(tenant_id=scope["write"], provider=provider, active=False, enabled=True)
    changes: list[str] = []
    new_key = (body.api_key or "").strip()
    if new_key:
        if len(new_key) < 8 or any(ch.isspace() for ch in new_key):
            raise HTTPException(400, "密钥看起来不完整：请完整复制供应商页面上的密钥（没有空格）")
        row.key_enc, row.key_hint = encrypt(new_key), hint(new_key)
        row.last_test_at = row.last_test_ok = row.last_test_note = None
        changes.append(f"密钥 ····{row.key_hint}")
    if body.model is not None:
        model = body.model.strip()
        if model != (row.model or ""):
            changes.append(f"模型 {model or '（默认）'}")
        row.model = model or None
    if body.base_url is not None:
        base_url = body.base_url.strip().rstrip("/")
        warehouse = scope["write"] != DEFAULT_SCOPE
        if scope["kind"] == "inherited" and base_url:
            shown = _row(db, provider, DEFAULT_SCOPE)
            if shown and base_url == (shown.base_url or "").strip().rstrip("/"):
                base_url = ""  # the default's address, shown read-only and sent back unchanged: not this warehouse's choice
        if base_url and not _valid_base_url(base_url, local_ok=not warehouse):
            raise HTTPException(400, BASE_URL_PUBLIC if warehouse else BASE_URL_HTTPS)
        if base_url == entry["base_url"].rstrip("/"):
            base_url = ""
        if base_url != (row.base_url or ""):
            changes.append(f"接口地址 {base_url or '（默认）'}")
        row.base_url = base_url or None
    problem = _base_url_problem(row)  # a warehouse's own address needs its own key (also for a row saved before this check)
    if problem:
        raise HTTPException(400, problem)
    has_key = bool(row.key_enc) or bool(P._env_key(provider))
    effective_model = (row.model or "").strip() or entry["default_model"]
    effective_base = (row.base_url or "").strip() or entry["base_url"]
    if entry["needs_model"] and has_key and not effective_model:
        raise HTTPException(400, f"{entry['label']} 必须填模型 ID（见这一行的说明）")
    if provider == "custom" and has_key and not effective_base:
        raise HTTPException(400, "其他 OpenAI 兼容接口必须填接口地址 base_url（以 https:// 开头）")
    if body.enabled is not None and bool(body.enabled) != bool(row.enabled):
        row.enabled = bool(body.enabled)
        changes.append("启用" if row.enabled else "停用")
    if body.active is not None:
        if body.active:
            if not has_key:
                raise HTTPException(400, "先粘贴密钥并保存，再设为当前")
            if not row.enabled:
                row.enabled = True
            for other in db.scalars(select(WmsAiProviderConfig).where(WmsAiProviderConfig.tenant_id == scope["write"],
                                                                      WmsAiProviderConfig.active.is_(True))).all():
                if other.provider != provider:
                    other.active = False
            if not row.active:
                changes.append("设为当前")
            row.active = True
        elif row.active:
            row.active = False
            changes.append("取消当前（回到自动）")
    row.updated_by = user.username
    row.updated_at = utcnow()
    db.add(row)
    if changes:
        _audit(user, "ai_provider_update", provider, f"{entry['label']}: " + " / ".join(changes), scope)
    db.commit()
    invalidate()
    db.refresh(row)
    return {"provider": _provider_view(entry, row), "resolved": P.resolved(), "scope": _scope_view(_scope(db, user))}


@router.delete("/{provider}")
def clear_key(provider: str, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    entry = _entry(provider)
    scope = _scope(db, user)
    row = _row(db, provider, scope["write"])  # 'inherited': the default's key is not this admin's to clear
    if row is None:
        return {"ok": True, "resolved": P.resolved()}
    old_hint = row.key_hint
    row.key_enc = row.key_hint = None
    row.active = False
    row.last_test_at = row.last_test_ok = row.last_test_note = None
    row.updated_by, row.updated_at = user.username, utcnow()
    note = f"{entry['label']}: 清除密钥 ····{old_hint or ''}"
    if scope["write"] != DEFAULT_SCOPE and row.base_url:
        # a warehouse's own address only ever carries its own key: without the key it is forgotten too (the deployment
        # key never goes there, and a leftover address would refuse the next save)
        row.base_url = None
        note += " · 接口地址回到默认"
    _audit(user, "ai_provider_clear", provider, note, scope)
    db.commit()
    invalidate()
    return {"ok": True, "provider": _provider_view(entry, row), "resolved": P.resolved()}


@router.post("/{provider}/test")
def test_connection(provider: str, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    entry = _entry(provider)
    scope = _scope(db, user)
    row = _row(db, provider, scope["read"])  # the settings this warehouse uses (P.complete resolves the same ones)
    if not ((row and row.key_enc) or P._env_key(provider)):
        raise HTTPException(400, "还没有密钥：先粘贴密钥并保存，再测试")
    problem = _base_url_problem(row)  # never test the deployment's key against a warehouse's own address
    if problem:
        raise HTTPException(400, problem)
    invalidate()
    started = time.time()
    try:
        answer, model = P.complete(TEST_SYSTEM, TEST_PROMPT, max_tokens=40, timeout=30.0, provider=provider)
        latency_ms = int((time.time() - started) * 1000)
        result = {"ok": True, "model": model, "latency_ms": latency_ms, "answer": (answer or "")[:80]}
        note = f"{latency_ms / 1000:.1f} 秒 · {model}"
    except Exception as exc:  # the admin must see the reason, not a 500
        latency_ms = int((time.time() - started) * 1000)
        reason = str(exc) if isinstance(exc, P.ProviderError) else f"{type(exc).__name__}: {exc}"
        result = {"ok": False, "error": reason[:300], "latency_ms": latency_ms}
        note = reason[:300]
    _audit(user, "ai_provider_test", provider, f"{entry['label']}: {'成功' if result['ok'] else '失败'} · {note}", scope)
    if scope["kind"] == "inherited":  # testing the default must neither change it nor start this warehouse's own rows
        return {**result, "recorded": False}
    if row is None:
        row = WmsAiProviderConfig(tenant_id=scope["write"], provider=provider, active=False, enabled=True)
        db.add(row)
    row.last_test_at, row.last_test_ok, row.last_test_note = utcnow(), result["ok"], note[:300]
    db.commit()
    return result


@router.post("/clear-cache")
def clear_cache(user: User = Depends(require_roles("admin"))):
    invalidate()
    return {"ok": True, "resolved": P.resolved()}
