"""
Shenyi Industries — Warehouse Operations & Workforce Services API
PostgreSQL / SQLite automatic configuration
"""
from __future__ import annotations
import os, time, threading
from contextlib import asynccontextmanager
from datetime import datetime
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from backend.middleware.text_gzip import TextGZipMiddleware
import backend.database as database
from backend.config import CORS_ORIGINS
from backend.middleware.nul_guard import NulGuard, SafeJSONResponse, http_exception_response, validation_error_response

# ── Startup readiness flag ────────────────────────────────────────────
_db_lock = threading.Lock()
_db_ready = False
_db_failed = False   # True when initialisation has permanently failed
_db_error: str = ""
_db_status: str = "starting"
_bg_stop: threading.Event | None = None
_automation_stop = None
_MAX_DB_ATTEMPTS = 40  # 40 × (5s connect_timeout + 5s sleep) ≈ 400s max DB wait


def _init_db_background():
    global _db_ready, _db_failed, _db_error, _db_status, _bg_stop, _automation_stop
    import traceback as _tb

    try:
        db_url = os.environ.get("DATABASE_URL", "")
        if db_url:
            import psycopg2
            url = db_url.replace("postgres://", "postgresql://", 1).replace("postgresql+psycopg2://", "postgresql://", 1)
            print("⏳ Waiting for database to become reachable...")
            with _db_lock:
                _db_status = "waiting_for_database"
            for attempt in range(_MAX_DB_ATTEMPTS):
                try:
                    conn = psycopg2.connect(url, connect_timeout=5)
                    conn.close()
                    print(f"✅ Database reachable (attempt {attempt + 1})")
                    break
                except Exception as exc:
                    print(f"⚠  DB not ready (attempt {attempt + 1}/{_MAX_DB_ATTEMPTS}): {exc}")
                    time.sleep(5)
            else:
                with _db_lock:
                    _db_error = "Database unavailable after attempts"
                    _db_status = _db_error
                    _db_failed = True
                print(f"❌ {_db_error}")
                return

        # ── Schema init (with retry) ─────────────────────────────────────────
        _INIT_MAX_RETRIES = 3
        _INIT_RETRY_DELAY = 10  # seconds between retries

        with _db_lock:
            _db_status = "initializing_schema"
        print("🗄️  Initialising schema...")
        for attempt in range(1, _INIT_MAX_RETRIES + 1):
            try:
                database.init_db()
                print("✅ Schema ready")
                break
            except Exception as exc:
                print(f"⚠  Schema init failed (attempt {attempt}/{_INIT_MAX_RETRIES}): {exc}")
                _tb.print_exc()
                if attempt < _INIT_MAX_RETRIES:
                    time.sleep(_INIT_RETRY_DELAY)
                else:
                    raise  # re-raise on final attempt so outer except catches it

        # ── Clean start: PURGE_TEST_DATA=report | confirm-<date> (before the seed, which then stays demo-free) ──
        from backend.services.clean_start import run_on_boot as _purge_test_data
        _purge_test_data(database.engine)
        from backend.services.clean_start import drop_legacy_on_boot as _drop_legacy
        _drop_legacy(database.engine)      # PURGE_LEGACY_TABLES=confirm-<date>: tables an earlier version left behind

        # ── Seed data (with retry) ───────────────────────────────────────────
        with _db_lock:
            _db_status = "seeding_data"
        print("🌱 Seeding default data...")
        for attempt in range(1, _INIT_MAX_RETRIES + 1):
            try:
                database.seed_data()
                print("✅ Seed data applied")
                try:
                    from backend.services.work_jobs import migrate_worker_tasks
                    with database.SessionLocal() as _db:
                        moved = migrate_worker_tasks(_db)
                    if moved:
                        print(f"✅ {moved} open warehouse task offers moved into work jobs")
                except Exception as exc:  # never block start-up on this
                    print(f"⚠  Moving warehouse task offers failed: {exc}")
                break
            except Exception as exc:
                print(f"⚠  Seed failed (attempt {attempt}/{_INIT_MAX_RETRIES}): {exc}")
                _tb.print_exc()
                if attempt < _INIT_MAX_RETRIES:
                    time.sleep(_INIT_RETRY_DELAY)
                else:
                    raise  # re-raise on final attempt

        from backend.seed.link_demo import run_on_boot as _link_demo
        _link_demo(database.SessionLocal)   # LINK_DEMO=<value>: TEST 联通演示 HR 仓库 SEGEN → segen WMS (off by default)

        try:
            from backend.services.time_audit import ensure_baseline
            with database.SessionLocal() as audit_db:
                n = ensure_baseline(audit_db)
            if n:
                print(f"   journaled {n} existing working-time record(s) as baseline")
        except Exception as exc:
            print(f"⚠ Working-time journal baseline failed: {type(exc).__name__}: {exc}")
        with _db_lock:
            _db_ready = True
            _db_status = "ok"
        stop_event = _bg_stop or threading.Event()
        _bg_stop = stop_event
        try:
            from backend.services.terminations import start_termination_job
            start_termination_job(stop_event)
            from backend.services.live_issues import start_monitor_loop
            start_monitor_loop(stop_event=stop_event)
            try:
                from backend.services.mail_sync import start_mail_sync
                start_mail_sync(stop_event)
            except Exception as exc:
                print(f"⚠ Mail sync did not start: {type(exc).__name__}")
        except Exception as exc:
            print(f"⚠ Termination job did not start: {type(exc).__name__}")
        try:
            from backend.services.backup_jobs import start_backup_scheduler
            start_backup_scheduler(stop_event)
        except Exception as exc:
            print(f"⚠ Backup scheduler did not start: {type(exc).__name__}")
        from backend.services.automation import start_scheduler
        _automation_stop = start_scheduler(database.SessionLocal, stop_event=stop_event)
        print("🚀 Application fully ready — Shenyi Industries operations platform")
    except Exception as exc:
        # Public summary only (shown on the login page); the full traceback is in the logs.
        err_msg = str(exc).strip().splitlines()[0][:200] if str(exc).strip() else type(exc).__name__
        with _db_lock:
            _db_error = err_msg
            _db_status = err_msg
            _db_failed = True
        print(f"❌ Startup error: {exc}")
        _tb.print_exc()


_init_thread: threading.Thread | None = None


@asynccontextmanager
async def lifespan(application: FastAPI):
    global _init_thread, _bg_stop
    _bg_stop = threading.Event()
    _init_thread = threading.Thread(target=_init_db_background, daemon=True)
    _init_thread.start()
    try:
        yield
    finally:
        if _bg_stop is not None:
            _bg_stop.set()
        if _automation_stop is not None:
            _automation_stop.set()
        if _init_thread is not None and _init_thread.is_alive():
            print("⏳ Waiting for DB init thread to finish before shutdown...")
            _init_thread.join(timeout=30)


_enable_docs_env = os.environ.get("ENABLE_DOCS", "").strip().lower()
_enable_docs = (
    _enable_docs_env in {"1", "true", "yes", "on"}
    if _enable_docs_env
    else not bool(os.environ.get("DATABASE_URL", "").strip())
)

app = FastAPI(
    title="神益实业 · 仓储运营与人力服务平台",
    version="7.0.0",
    lifespan=lifespan,
    default_response_class=SafeJSONResponse,
    # JSON sent without a Content-Type is read as before: the framework's newer default refuses it (422), and the systems
    # of customers that push to us are not ours to change
    strict_content_type=False,
    docs_url="/docs" if _enable_docs else None,
    redoc_url="/redoc" if _enable_docs else None,
    openapi_url="/openapi.json" if _enable_docs else None,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    # With a wildcard origin, credentialed (cookie) cross-origin requests must not be allowed.
    allow_credentials=CORS_ORIGINS != ["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)
# text only: a stored PDF / picture / video gains nothing and would hold up the other requests while it is compressed
app.add_middleware(TextGZipMiddleware, minimum_size=1000)


@app.middleware("http")
async def db_readiness_gate(request: Request, call_next):
    if request.scope["path"].startswith("/api/"):   # not request.url.path: it is rebuilt from the caller's Host header
        with _db_lock:
            ready = _db_ready
            failed = _db_failed
            err = _db_error
        if not ready:
            if failed:
                return JSONResponse(
                    status_code=503,
                    content={"detail": f"系统初始化失败，请联系管理员。错误: {err}"},
                )
            return JSONResponse(
                status_code=503,
                headers={"Retry-After": "5"},
                content={"detail": "系统正在启动，请稍候…"},
            )
    try:
        response = await call_next(request)
    except Exception:
        # Unhandled errors would otherwise drop the connection; return a readable 500
        # so the frontend can show a message, and log the traceback for Railway logs.
        import traceback
        traceback.print_exc()
        response = JSONResponse(status_code=500, content={"detail": "服务器内部错误，请稍后重试或联系管理员"})
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(self), geolocation=(self), microphone=()")
    forwarded_proto = request.headers.get("x-forwarded-proto", "").split(",", 1)[0].strip().lower()
    if request.url.scheme == "https" or forwarded_proto == "https":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


# F-27: the 422 answer can echo input that cannot be encoded (half an emoji): it is cleaned first; so is every other JSON answer
# (SafeJSONResponse is the default response class) and the error answer of an HTTPException.
app.add_exception_handler(RequestValidationError, validation_error_response)
app.add_exception_handler(StarletteHTTPException, http_exception_response)
# F-26: a NUL character in a request is dropped before any route reads it (PostgreSQL refuses it). Added last, so it is the
# outermost layer: the start-up gate above tests the path, which must not carry a NUL ("/%00api/…") past it.
app.add_middleware(NulGuard)


@app.get("/health")
def health():
    with _db_lock:
        ready = _db_ready
        failed = _db_failed
        status = _db_status
    body = {
        "status": "ok" if ready else ("error" if failed else "starting"),
        "db_ready": ready,
        "db_failed": failed,
        "db_status": status,
        "version": "7.0.0",
        "time": datetime.now().isoformat(),
    }
    # Return 503 until schema init & seed complete so Railway's zero-downtime rolling deploy
    # keeps serving traffic from the previous healthy instance until this replica is ready.
    return JSONResponse(content=body, status_code=200 if ready else 503)


# ── V7 Routers (/api/v1/) ────────────────────────────────────────────
from backend.routers import auth as auth_v7
from backend.routers import employees as employees_v7
from backend.routers import suppliers as suppliers_v7
from backend.routers import warehouses as warehouses_v7
from backend.routers import dashboard as dashboard_v7
from backend.routers import timesheets as timesheets_v7
from backend.routers import verifications as verifications_v7
from backend.routers import containers as containers_v7
from backend.routers import clock as clock_v7
from backend.routers import settlements as settlements_v7
from backend.routers import referrals as referrals_v7
from backend.routers import commissions as commissions_v7
from backend.routers.quotations import router as quotations_router, cost_router
from backend.routers.dispatch import dispatch_router, talent_router
from backend.routers import messages as messages_v7
from backend.routers import admin as admin_v7
from backend.routers import admin_workspace as admin_workspace_v7
from backend.routers import admin_flows as admin_flows_v7
from backend.routers import admin_backups as admin_backups_v7
from backend.routers import integrations as integrations_v7
from backend.routers import operations as operations_v7
from backend.routers import client_bi as client_bi_v7
from backend.routers import personnel as personnel_v7
from backend.routers import hr_management as hr_management_v1
from backend.routers import management_reporting as management_reporting_v1
from backend.routers import management_reviews
from backend.routers import executive as executive_v1
from backend.routers import relationship_management as relationship_management_v1
from backend.routers import website as website_v7
from backend.routers import external as external_v7
from backend.routers import finance as finance_v7
from backend.routers import cash as cash_v1
from backend.routers import wage_policy as wage_policy_v1
from backend.routers import short_term as short_term_v1
from backend.routers import compliance_hub as compliance_hub_v1
from backend.routers import group as group_v1
from backend.routers import assistant as assistant_v1
from backend.routers import knowledge as knowledge_v1
from backend.routers import i18n as i18n_v1
from backend.routers import tickets as tickets_v1
from backend.routers import directory as directory_v1
from backend.routers import inbox as inbox_v1
from backend.routers import sla as sla_v1
from backend.routers import ausbildung as ausbildung_v1
from backend.routers import mail as mail_v1
from backend.routers import ai_admin as ai_admin_v1
from backend.routers import delivery as delivery_v7
from backend.routers import staffing as staffing_v7
from backend.routers import worker_tasks as worker_tasks_v1
from backend.routers import staff_changes as staff_changes_v1
from backend.routers import permission_delegation as permission_delegation_v1
from backend.routers import exports as exports_v7
from backend.routers import customer_projects as customer_projects_v1
from backend.routers import work_time as work_time_v1

app.include_router(work_time_v1.router)
app.include_router(auth_v7.router)
app.include_router(employees_v7.router)
app.include_router(suppliers_v7.router)
app.include_router(warehouses_v7.router)
app.include_router(dashboard_v7.router)
app.include_router(timesheets_v7.router)
app.include_router(verifications_v7.router)
app.include_router(containers_v7.router)
app.include_router(clock_v7.router)
app.include_router(settlements_v7.router)
app.include_router(referrals_v7.router)
app.include_router(commissions_v7.router)
app.include_router(quotations_router)
app.include_router(cost_router)
app.include_router(dispatch_router)
app.include_router(talent_router)
app.include_router(messages_v7.router)
app.include_router(admin_v7.router)
app.include_router(admin_workspace_v7.router)
app.include_router(admin_flows_v7.router)
app.include_router(admin_backups_v7.router)
app.include_router(integrations_v7.router)
app.include_router(operations_v7.router)
app.include_router(client_bi_v7.router)
app.include_router(personnel_v7.router)
from backend.routers import personnel_corrections  # noqa: E402
app.include_router(personnel_corrections.router)
app.include_router(hr_management_v1.router)
app.include_router(management_reporting_v1.router)
app.include_router(management_reviews.router)
app.include_router(executive_v1.router)
app.include_router(relationship_management_v1.router)
app.include_router(website_v7.public_router)
app.include_router(website_v7.leads_router)
app.include_router(external_v7.router)
app.include_router(finance_v7.router)
app.include_router(cash_v1.router)
app.include_router(wage_policy_v1.router)
app.include_router(short_term_v1.router)
app.include_router(compliance_hub_v1.router)
app.include_router(group_v1.router)
app.include_router(assistant_v1.router)
app.include_router(knowledge_v1.router)
app.include_router(i18n_v1.router)
app.include_router(tickets_v1.router)
app.include_router(directory_v1.router)
app.include_router(inbox_v1.router)
app.include_router(sla_v1.router)
from backend.routers import wms_downlink as wms_downlink_v1  # noqa: E402  (P0-8 HR → WMS 下发通道 + 工单映射)
app.include_router(wms_downlink_v1.router)
from backend.routers import skills as skills_v1  # noqa: E402  (P0-4 技能与资质)
from backend.routers import sop_revisions as sop_revisions_v1  # noqa: E402  (P0-5 SOP 修订、绑定、纸面确认)
app.include_router(skills_v1.router)
app.include_router(sop_revisions_v1.router)

from backend.routers import freight_training  # noqa: E402
app.include_router(freight_training.router)
app.include_router(ausbildung_v1.router)
app.include_router(mail_v1.router)
app.include_router(ai_admin_v1.router)
app.include_router(delivery_v7.router)
app.include_router(staffing_v7.router)
app.include_router(worker_tasks_v1.router)
app.include_router(staff_changes_v1.router)
app.include_router(permission_delegation_v1.router)
app.include_router(exports_v7.router)
app.include_router(customer_projects_v1.router)
from backend.routers import work_jobs as work_jobs_v1  # noqa: E402
app.include_router(work_jobs_v1.router)
from backend.routers import relief as relief_v1  # noqa: E402
app.include_router(relief_v1.router)   # 替岗: relief requests and offers to our own staff
from backend.routers import onboarding_docs as onboarding_docs_v1  # noqa: E402
app.include_router(onboarding_docs_v1.router)   # 入职材料: the new hire hands in, HR checks, the system follows up
from backend.routers import agents as agents_v1  # noqa: E402
app.include_router(agents_v1.router)   # F-48 智能体: agents that find, hand over, chase and close things themselves
from backend.routers import wms_links as wms_links_v1  # noqa: E402
app.include_router(wms_links_v1.router)
from backend.routers import org as org_v1  # noqa: E402
app.include_router(org_v1.router)
from backend.routers import badges as badges_v1  # noqa: E402
app.include_router(badges_v1.router)
from backend.routers import cost_model as cost_model_v1  # noqa: E402  (费用标准与毛利测算)
app.include_router(cost_model_v1.router)

from backend.routers import first_attendance as first_attendance_v1  # noqa: E402
app.include_router(first_attendance_v1.router)

from backend.routers import automation as automation_v1
app.include_router(automation_v1.router)

# ── Static files + catch-all ─────────────────────────────────────────
class _ImmutableStaticFiles(StaticFiles):
    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        if response.status_code == 200:
            response.headers.setdefault("Cache-Control", "public, max-age=31536000, immutable")
        return response


_REPO_ROOT = os.path.dirname(os.path.dirname(__file__))
_DIST_DIR = os.path.join(_REPO_ROOT, "frontend", "dist")
_NO_CACHE_FILES = {"index.html", "sw.js", "registerSW.js", "manifest.webmanifest"}

os.makedirs(_DIST_DIR, exist_ok=True)
_ASSETS_DIR = os.path.join(_DIST_DIR, "assets")
app.mount("/assets", _ImmutableStaticFiles(directory=_ASSETS_DIR if os.path.isdir(_ASSETS_DIR) else _DIST_DIR), name="assets")


@app.get("/{full_path:path}")
def catch_all(full_path: str):
    # Serve real dist files (PWA sw.js, manifest.webmanifest, icons, workbox, etc.)
    # before falling back to index.html for SPA client-side routing.
    if full_path:
        candidate = os.path.realpath(os.path.join(_DIST_DIR, full_path))
        dist_root = os.path.realpath(_DIST_DIR)
        if candidate.startswith(dist_root + os.sep) and os.path.isfile(candidate):
            base = os.path.basename(candidate)
            if base in _NO_CACHE_FILES or base.endswith(".webmanifest"):
                cache_control = "no-cache"
            elif base.startswith("workbox-") and base.endswith(".js"):
                cache_control = "public, max-age=31536000, immutable"
            else:
                cache_control = "public, max-age=86400"
            return FileResponse(candidate, headers={"Cache-Control": cache_control})
    # An address under /api/ that no interface answers is "not found", not the start page: with the page (and 200)
    # a wrong or removed interface looks like a success to the caller and to the request statistics.
    if full_path == "api" or full_path.startswith("api/"):
        return JSONResponse({"detail": "Not Found"}, status_code=404)
    index = os.path.join(_DIST_DIR, "index.html")
    if os.path.exists(index):
        return FileResponse(index, headers={"Cache-Control": "no-cache"})
    return JSONResponse({"status": "ok", "version": "7.0.0"})


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", 8000)))
