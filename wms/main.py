"""Independent, multi-tenant warehouse service with an ERP event outbox."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import secrets
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

import httpx
import jwt
from cryptography.fernet import Fernet, InvalidToken
from fastapi import Depends, FastAPI, Header, HTTPException, Query, status
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from passlib.context import CryptContext
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import (Boolean, DateTime, ForeignKey, Integer, String, Text,
                        UniqueConstraint, create_engine, select, update)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./wms.db")
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql+psycopg://", 1)
elif DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+psycopg://", 1)
if DATABASE_URL.startswith("sqlite"):
    engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
else:
    engine = create_engine(DATABASE_URL, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)
JWT_SECRET = os.getenv("WMS_JWT_SECRET", "")
ERP_INGEST_URL = os.getenv("ERP_INGEST_URL", "")
FERNET_KEY = os.getenv("WMS_ENCRYPTION_KEY", "")
WMS_INSTANCE_SLUG = os.getenv("WMS_INSTANCE_SLUG", "").strip().lower()
pwd = CryptContext(schemes=["pbkdf2_sha256"], deprecated="auto")


class Base(DeclarativeBase):
    pass


class Tenant(Base):
    __tablename__ = "wms_tenants"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    slug: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(160))
    erp_warehouse_code: Mapped[str] = mapped_column(String(80), default="")
    erp_client_code: Mapped[str] = mapped_column(String(100), default="")
    erp_key_ciphertext: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class User(Base):
    __tablename__ = "wms_users"
    __table_args__ = (UniqueConstraint("tenant_id", "username", name="uq_wms_tenant_username"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    username: Mapped[str] = mapped_column(String(100))
    display_name: Mapped[str] = mapped_column(String(160))
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(20))  # admin, client, worker
    employee_no: Mapped[str] = mapped_column(String(80), default="")
    client_code: Mapped[str] = mapped_column(String(100), default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class SKU(Base):
    __tablename__ = "wms_skus"
    __table_args__ = (UniqueConstraint("tenant_id", "sku", name="uq_wms_tenant_sku"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    sku: Mapped[str] = mapped_column(String(120))
    title: Mapped[str] = mapped_column(String(240), default="")
    barcode: Mapped[str] = mapped_column(String(120), default="")
    fnsku: Mapped[str] = mapped_column(String(120), default="")
    client_code: Mapped[str] = mapped_column(String(100), default="")
    location: Mapped[str] = mapped_column(String(120), default="RECEIVING")
    on_hand: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Operation(Base):
    __tablename__ = "wms_operations"
    __table_args__ = (UniqueConstraint("tenant_id", "external_ref", name="uq_wms_event_ref"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    external_ref: Mapped[str] = mapped_column(String(160))
    actor_id: Mapped[str] = mapped_column(ForeignKey("wms_users.id"), index=True)
    employee_no: Mapped[str] = mapped_column(String(80), default="")
    action: Mapped[str] = mapped_column(String(40), index=True)
    sku: Mapped[str] = mapped_column(String(120), default="")
    quantity: Mapped[int] = mapped_column(Integer, default=0)
    error_qty: Mapped[int] = mapped_column(Integer, default=0)
    doc_ref: Mapped[str] = mapped_column(String(160), default="")
    client_code: Mapped[str] = mapped_column(String(100), default="")
    location: Mapped[str] = mapped_column(String(120), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class FlowPool(Base):
    """Unposted cycle-count variance; client book stock changes only on submit."""
    __tablename__ = "wms_flow_pool"
    __table_args__ = (UniqueConstraint("tenant_id", "source_event_id", name="uq_wms_flow_source_event"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    sku_id: Mapped[str] = mapped_column(ForeignKey("wms_skus.id"), index=True)
    sku: Mapped[str] = mapped_column(String(120), index=True)
    client_code: Mapped[str] = mapped_column(String(100), default="", index=True)
    location: Mapped[str] = mapped_column(String(120), default="")
    book_qty: Mapped[int] = mapped_column(Integer)
    counted_qty: Mapped[int] = mapped_column(Integer)
    variance_qty: Mapped[int] = mapped_column(Integer)
    approved_qty: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    source_event_id: Mapped[str] = mapped_column(String(160))
    doc_ref: Mapped[str] = mapped_column(String(160), default="")
    status: Mapped[str] = mapped_column(String(24), default="pending_review", index=True)
    reason: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(ForeignKey("wms_users.id"))
    reviewed_by: Mapped[Optional[str]] = mapped_column(ForeignKey("wms_users.id"), nullable=True)
    submitted_by: Mapped[Optional[str]] = mapped_column(ForeignKey("wms_users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    submitted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class Outbox(Base):
    __tablename__ = "wms_erp_outbox"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    operation_id: Mapped[str] = mapped_column(ForeignKey("wms_operations.id"), unique=True)
    state: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_error: Mapped[str] = mapped_column(Text, default="")
    sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class WorkTask(Base):
    """ERP-issued warehouse work; each deployed instance can serve one partner warehouse."""
    __tablename__ = "wms_work_tasks"
    __table_args__ = (UniqueConstraint("tenant_id", "external_ref", name="uq_wms_task_external_ref"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[str] = mapped_column(ForeignKey("wms_tenants.id"), index=True)
    external_ref: Mapped[str] = mapped_column(String(160))
    client_code: Mapped[str] = mapped_column(String(100), default="", index=True)
    kind: Mapped[str] = mapped_column(String(40), index=True)  # inbound, outbound, return, transfer, service
    status: Mapped[str] = mapped_column(String(24), default="released", index=True)
    priority: Mapped[int] = mapped_column(Integer, default=50)
    assigned_employee_no: Mapped[str] = mapped_column(String(80), default="")
    payload: Mapped[str] = mapped_column(Text, default="{}")
    due_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Inbound(BaseModel):
    tenant_slug: str = Field(min_length=2, max_length=80)
    username: str
    password: str


class ScanIn(BaseModel):
    event_id: str = Field(min_length=4, max_length=160)
    action: str
    sku: str = ""
    quantity: int = 0
    error_qty: int = Field(default=0, ge=0)
    doc_ref: str = ""
    client_code: str = ""
    location: str = ""
    notes: str = ""

    @field_validator("action")
    @classmethod
    def action_supported(cls, value: str) -> str:
        allowed = {"receipt", "putaway", "count", "count_adjust", "pick", "pack", "ship", "return", "transfer", "dock_in", "dock_out", "vehicle_checkin", "vehicle_dispatch", "exception"}
        if value not in allowed:
            raise ValueError("Unsupported warehouse action")
        return value


class SKUIn(BaseModel):
    sku: str = Field(min_length=1, max_length=120)
    title: str = ""
    barcode: str = ""
    fnsku: str = ""
    client_code: str = ""
    location: str = "RECEIVING"


class UserIn(BaseModel):
    username: str = Field(min_length=3, max_length=100)
    display_name: str
    password: str = Field(min_length=12, max_length=200)
    role: str
    employee_no: str = ""
    client_code: str = ""


class IntegrationIn(BaseModel):
    api_key: str = Field(min_length=20, max_length=500)
    warehouse_code: str = Field(min_length=1, max_length=80)
    client_code: str = ""


class TaskIn(BaseModel):
    external_ref: str = Field(min_length=1, max_length=160)
    client_code: str = Field(default="", max_length=100)
    kind: str
    priority: int = Field(default=50, ge=1, le=100)
    payload: dict[str, Any] = Field(default_factory=dict)
    due_at: Optional[datetime] = None

    @field_validator("kind")
    @classmethod
    def task_kind_supported(cls, value: str) -> str:
        allowed = {"inbound", "outbound", "return", "transfer", "service"}
        if value not in allowed:
            raise ValueError("kind must be inbound, outbound, return, transfer, or service")
        return value


class TaskTransitionIn(BaseModel):
    status: str
    note: str = Field(default="", max_length=2000)


class FlowReviewIn(BaseModel):
    decision: str
    approved_qty: Optional[int] = None
    note: str = Field(default="", max_length=2000)

    @field_validator("decision")
    @classmethod
    def decision_supported(cls, value: str) -> str:
        if value not in {"approve", "reject"}:
            raise ValueError("decision must be approve or reject")
        return value


def db_session():
    with SessionLocal() as db:
        yield db


def encrypt_key(value: str) -> str:
    if not FERNET_KEY:
        raise HTTPException(503, "WMS_ENCRYPTION_KEY is not configured")
    return Fernet(FERNET_KEY.encode()).encrypt(value.encode()).decode()


def decrypt_key(value: str) -> str:
    if not value:
        return ""
    try:
        return Fernet(FERNET_KEY.encode()).decrypt(value.encode()).decode()
    except (InvalidToken, ValueError):
        raise RuntimeError("ERP API key cannot be decrypted; check WMS_ENCRYPTION_KEY")


def make_token(user: User) -> str:
    if not JWT_SECRET:
        raise HTTPException(503, "WMS_JWT_SECRET is not configured")
    now = utcnow()
    return jwt.encode({"sub": user.id, "tenant": user.tenant_id, "role": user.role,
                       "iat": now, "exp": now + timedelta(hours=10)}, JWT_SECRET, algorithm="HS256")


def current_user(authorization: str | None = Header(default=None), db: Session = Depends(db_session)):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Sign in required", headers={"WWW-Authenticate": "Bearer"})
    try:
        payload = jwt.decode(authorization[7:], JWT_SECRET, algorithms=["HS256"])
    except (jwt.PyJWTError, Exception):
        raise HTTPException(401, "Invalid or expired session")
    user = db.get(User, payload.get("sub"))
    if not user or not user.active or user.tenant_id != payload.get("tenant"):
        raise HTTPException(401, "Session is no longer valid")
    return user


def tenant_query(db: Session, model, user: User):
    return db.scalars(select(model).where(model.tenant_id == user.tenant_id))


def require_roles(*roles: str):
    def check(user: User = Depends(current_user)):
        if user.role not in roles:
            raise HTTPException(403, "This action is not available for your role")
        return user
    return check


async def flush_outbox_once() -> None:
    if not ERP_INGEST_URL:
        return
    with SessionLocal() as db:
        due = db.scalars(select(Outbox).where(Outbox.state == "pending", Outbox.next_attempt_at <= utcnow()).order_by(Outbox.next_attempt_at).limit(30)).all()
        for item in due:
            tenant = db.get(Tenant, item.tenant_id)
            op = db.get(Operation, item.operation_id)
            if not tenant or not op or not tenant.erp_key_ciphertext:
                item.state = "blocked"
                item.last_error = "ERP connection is not configured for this warehouse"
                db.commit()
                continue
            try:
                api_key = decrypt_key(tenant.erp_key_ciphertext)
                data = {"records": [{"external_ref": f"wms:{tenant.slug}:{op.external_ref}",
                    "emp_no": op.employee_no, "operator": op.employee_no or op.actor_id,
                    "work_date": op.occurred_at.date().isoformat(), "op": op.action,
                    "qty": op.quantity if op.action == "count_adjust" else abs(op.quantity), "error_qty": op.error_qty, "hours": 0,
                    "warehouse_code": tenant.erp_warehouse_code,
                    "client": op.client_code or tenant.erp_client_code,
                    "ref_no": op.doc_ref, "notes": f"WMS event {op.id}; SKU={op.sku}; location={op.location}; {op.notes}"}]}
                async with httpx.AsyncClient(timeout=15) as client:
                    response = await client.post(ERP_INGEST_URL, json=data, headers={"X-API-Key": api_key})
                if response.status_code < 300:
                    item.state, item.sent_at, item.last_error = "sent", utcnow(), ""
                elif response.status_code in (401, 403, 422):
                    item.state, item.last_error = "blocked", f"ERP rejected event ({response.status_code}): {response.text[:400]}"
                else:
                    raise RuntimeError(f"ERP responded {response.status_code}: {response.text[:400]}")
            except Exception as exc:
                item.attempts += 1
                item.last_error = str(exc)[:1000]
                item.next_attempt_at = utcnow() + timedelta(seconds=min(3600, 15 * (2 ** min(item.attempts, 8))))
            db.commit()


async def outbox_loop():
    while True:
        await flush_outbox_once()
        await asyncio.sleep(5)


@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(engine)
    task = asyncio.create_task(outbox_loop())
    yield
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


app = FastAPI(title="Segen WMS", version="0.1.0", lifespan=lifespan,
              description="Independent multi-tenant warehouse management with an ERP event connector.")
app.mount("/static", StaticFiles(directory="static"), name="static")


@app.get("/", include_in_schema=False)
def ui():
    return FileResponse("static/index.html")


@app.get("/healthz")
def health():
    return {"status": "ok", "service": "standalone-wms"}


@app.get("/api/v1/instance")
def instance_info():
    return {"service": "standalone-wms", "tenant_slug": WMS_INSTANCE_SLUG or ""}


@app.post("/api/v1/auth/login")
def login(body: Inbound, db: Session = Depends(db_session)):
    requested_slug = body.tenant_slug.strip().lower()
    if WMS_INSTANCE_SLUG and requested_slug != WMS_INSTANCE_SLUG:
        raise HTTPException(401, "This WMS instance is assigned to another warehouse")
    tenant = db.scalar(select(Tenant).where(Tenant.slug == requested_slug))
    users = db.scalars(select(User).where(User.username == body.username, User.active.is_(True), User.tenant_id == (tenant.id if tenant else ""))).all()
    user = next((u for u in users if pwd.verify(body.password, u.password_hash)), None)
    if not user:
        raise HTTPException(401, "Username or password is incorrect")
    return {"access_token": make_token(user), "token_type": "bearer", "user": {"username": user.username, "display_name": user.display_name, "role": user.role, "tenant": db.get(Tenant, user.tenant_id).name}}


@app.get("/api/v1/me")
def me(user: User = Depends(current_user), db: Session = Depends(db_session)):
    return {"id": user.id, "username": user.username, "display_name": user.display_name, "role": user.role, "employee_no": user.employee_no, "tenant": db.get(Tenant, user.tenant_id).name}


@app.get("/api/v1/dashboard")
def dashboard(user: User = Depends(current_user), db: Session = Depends(db_session)):
    sku_query = select(SKU).where(SKU.tenant_id == user.tenant_id)
    event_query = select(Operation).where(Operation.tenant_id == user.tenant_id)
    if user.role == "client":
        sku_query = sku_query.where(SKU.client_code == user.client_code)
        event_query = event_query.where(Operation.client_code == user.client_code)
    elif user.role == "worker":
        event_query = event_query.where(Operation.actor_id == user.id)
    skus = db.scalars(sku_query).all()
    events = db.scalars(event_query).all()
    pending = 0 if user.role == "client" else len(db.scalars(select(Outbox).where(Outbox.tenant_id == user.tenant_id, Outbox.state == "pending")).all())
    return {"sku_count": len(skus), "units_on_hand": sum(s.on_hand for s in skus), "today_scans": sum(e.occurred_at.date() == utcnow().date() for e in events), "pending_erp_sync": pending, "recent": [{"id": e.id, "action": e.action, "sku": e.sku, "quantity": e.quantity, "ref": e.doc_ref, "occurred_at": e.occurred_at.isoformat()} for e in sorted(events, key=lambda x: x.occurred_at, reverse=True)[:8]]}


@app.get("/api/v1/inventory")
def inventory(q: str = "", user: User = Depends(current_user), db: Session = Depends(db_session)):
    statement = select(SKU).where(SKU.tenant_id == user.tenant_id)
    if user.role == "client":
        statement = statement.where(SKU.client_code == user.client_code)
    if q:
        pattern = f"%{q}%"
        statement = statement.where((SKU.sku.ilike(pattern)) | (SKU.title.ilike(pattern)) | (SKU.barcode.ilike(pattern)) | (SKU.fnsku.ilike(pattern)))
    return [{"id": x.id, "sku": x.sku, "title": x.title, "barcode": x.barcode, "fnsku": x.fnsku, "client_code": x.client_code, "location": x.location, "on_hand": x.on_hand} for x in db.scalars(statement.order_by(SKU.sku))]


@app.post("/api/v1/inventory", status_code=201)
def create_sku(body: SKUIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    sku = SKU(tenant_id=user.tenant_id, **body.model_dump())
    db.add(sku)
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise HTTPException(409, "SKU already exists in this warehouse")
    return {"id": sku.id, "sku": sku.sku, "on_hand": sku.on_hand}


@app.get("/api/v1/clients")
def clients(user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    return sorted({s.client_code for s in tenant_query(db, SKU, user).all() if s.client_code})


def flow_pool_dict(item: FlowPool) -> dict[str, Any]:
    return {"id": item.id, "sku": item.sku, "client_code": item.client_code,
            "location": item.location, "book_qty": item.book_qty,
            "counted_qty": item.counted_qty, "variance_qty": item.variance_qty,
            "approved_qty": item.approved_qty, "status": item.status,
            "source_event_id": item.source_event_id, "doc_ref": item.doc_ref,
            "reason": item.reason, "created_at": item.created_at.isoformat(),
            "reviewed_at": item.reviewed_at.isoformat() if item.reviewed_at else None,
            "submitted_at": item.submitted_at.isoformat() if item.submitted_at else None}


@app.get("/api/v1/flow-pool")
def list_flow_pool(status_filter: str = Query(default="", alias="status"),
                   user: User = Depends(require_roles("admin", "client")),
                   db: Session = Depends(db_session)):
    statement = select(FlowPool).where(FlowPool.tenant_id == user.tenant_id)
    if user.role == "client":
        statement = statement.where(FlowPool.client_code == user.client_code)
    if status_filter:
        statement = statement.where(FlowPool.status == status_filter)
    rows = db.scalars(statement.order_by(FlowPool.created_at.desc()).limit(500)).all()
    return [flow_pool_dict(row) for row in rows]


@app.post("/api/v1/flow-pool/{flow_id}/review")
def review_flow_pool(flow_id: str, body: FlowReviewIn,
                     user: User = Depends(require_roles("admin")),
                     db: Session = Depends(db_session)):
    item = db.scalar(select(FlowPool).where(FlowPool.id == flow_id,
                                           FlowPool.tenant_id == user.tenant_id))
    if not item:
        raise HTTPException(404, "Flow-pool item not found")
    if item.status != "pending_review":
        raise HTTPException(409, "Only pending discrepancies can be reviewed")
    if body.decision == "reject":
        item.status = "rejected"
        item.reason = body.note.strip() or "Discrepancy rejected after review"
    else:
        approved_qty = item.variance_qty if body.approved_qty is None else body.approved_qty
        if approved_qty == 0:
            raise HTTPException(422, "An approved adjustment cannot be zero; reject it if no change is needed")
        if approved_qty != item.variance_qty and not body.note.strip():
            raise HTTPException(422, "A reason is required when changing the counted variance")
        item.approved_qty = approved_qty
        item.reason = body.note.strip() or "Count variance verified"
        item.status = "ready_to_submit"
    item.reviewed_by = user.id
    item.reviewed_at = utcnow()
    db.commit()
    db.refresh(item)
    return flow_pool_dict(item)


@app.post("/api/v1/flow-pool/{flow_id}/submit")
def submit_flow_pool(flow_id: str, user: User = Depends(require_roles("admin")),
                     db: Session = Depends(db_session)):
    item = db.scalar(select(FlowPool).where(FlowPool.id == flow_id,
                                           FlowPool.tenant_id == user.tenant_id))
    if not item:
        raise HTTPException(404, "Flow-pool item not found")
    if item.status != "ready_to_submit" or item.approved_qty is None:
        raise HTTPException(409, "Review and confirm this discrepancy before submitting")
    delta = item.approved_qty
    update_result = db.execute(update(SKU).where(
        SKU.id == item.sku_id, SKU.tenant_id == user.tenant_id,
        SKU.on_hand + delta >= 0
    ).values(on_hand=SKU.on_hand + delta, updated_at=utcnow())
      .execution_options(synchronize_session=False))
    if update_result.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "Adjustment would make client stock negative or SKU no longer exists")
    event = Operation(tenant_id=user.tenant_id,
        external_ref=f"flow-submit:{item.id}", actor_id=user.id,
        employee_no=user.employee_no, action="count_adjust", sku=item.sku,
        quantity=delta, doc_ref=item.doc_ref or item.id, client_code=item.client_code,
        location=item.location, notes=f"Submitted count variance {item.source_event_id}; {item.reason}")
    db.add(event)
    item.status = "submitted"
    item.submitted_by = user.id
    item.submitted_at = utcnow()
    db.flush()
    db.add(Outbox(tenant_id=user.tenant_id, operation_id=event.id))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "This discrepancy was already submitted")
    db.refresh(item)
    return {**flow_pool_dict(item), "inventory_delta": delta}


def task_dict(task: WorkTask) -> dict[str, Any]:
    try:
        payload = json.loads(task.payload or "{}")
    except json.JSONDecodeError:
        payload = {}
    return {"id": task.id, "external_ref": task.external_ref, "client_code": task.client_code,
            "kind": task.kind, "status": task.status, "priority": task.priority,
            "assigned_employee_no": task.assigned_employee_no, "payload": payload,
            "due_at": task.due_at.isoformat() if task.due_at else None,
            "created_at": task.created_at.isoformat(), "updated_at": task.updated_at.isoformat()}


@app.post("/api/v1/integrations/erp/tasks", status_code=201)
def create_erp_task(body: TaskIn, x_api_key: str | None = Header(default=None),
                    x_wms_tenant: str | None = Header(default=None), db: Session = Depends(db_session)):
    """Accept an idempotent task from ERP into this warehouse's work queue."""
    if not x_api_key or not x_wms_tenant:
        raise HTTPException(401, "Warehouse API credentials required")
    slug = x_wms_tenant.strip().lower()
    if WMS_INSTANCE_SLUG and slug != WMS_INSTANCE_SLUG:
        raise HTTPException(403, "Tenant does not match this WMS instance")
    tenant = db.scalar(select(Tenant).where(Tenant.slug == slug))
    if not tenant or not tenant.erp_key_ciphertext:
        raise HTTPException(401, "Warehouse integration is not configured")
    expected = decrypt_key(tenant.erp_key_ciphertext)
    if not hmac.compare_digest(expected, x_api_key):
        raise HTTPException(401, "Invalid warehouse API key")
    existing = db.scalar(select(WorkTask).where(WorkTask.tenant_id == tenant.id,
                                               WorkTask.external_ref == body.external_ref))
    if existing:
        return {**task_dict(existing), "duplicate": True}
    task = WorkTask(tenant_id=tenant.id, external_ref=body.external_ref,
                    client_code=body.client_code, kind=body.kind, priority=body.priority,
                    payload=json.dumps(body.payload, ensure_ascii=False), due_at=body.due_at)
    db.add(task)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.scalar(select(WorkTask).where(WorkTask.tenant_id == tenant.id,
                                                   WorkTask.external_ref == body.external_ref))
        if existing:
            return {**task_dict(existing), "duplicate": True}
        raise
    db.refresh(task)
    return {**task_dict(task), "duplicate": False}


@app.get("/api/v1/tasks")
def list_tasks(status_filter: str = Query(default="", alias="status"),
               user: User = Depends(current_user), db: Session = Depends(db_session)):
    statement = select(WorkTask).where(WorkTask.tenant_id == user.tenant_id)
    if user.role == "client":
        statement = statement.where(WorkTask.client_code == user.client_code)
    elif user.role == "worker":
        statement = statement.where((WorkTask.assigned_employee_no == "") |
                                   (WorkTask.assigned_employee_no == user.employee_no))
    if status_filter:
        statement = statement.where(WorkTask.status == status_filter)
    rows = db.scalars(statement.order_by(WorkTask.priority.asc(), WorkTask.created_at.asc()).limit(500)).all()
    return [task_dict(row) for row in rows]


@app.post("/api/v1/tasks/{task_id}/transition")
def transition_task(task_id: str, body: TaskTransitionIn,
                    user: User = Depends(require_roles("admin", "worker")),
                    db: Session = Depends(db_session)):
    task = db.scalar(select(WorkTask).where(WorkTask.id == task_id, WorkTask.tenant_id == user.tenant_id))
    if not task:
        raise HTTPException(404, "Task not found")
    if user.role == "worker" and task.assigned_employee_no and task.assigned_employee_no != user.employee_no:
        raise HTTPException(403, "Task is assigned to another worker")
    transitions = {"released": {"accepted", "cancelled"}, "accepted": {"in_progress", "cancelled"},
                   "in_progress": {"completed", "exception"}, "exception": {"in_progress", "cancelled"}}
    if body.status not in transitions.get(task.status, set()):
        raise HTTPException(409, f"Transition {task.status} → {body.status} is not allowed")
    if body.status == "accepted" and user.role == "worker":
        task.assigned_employee_no = user.employee_no
    task.status = body.status
    task.updated_at = utcnow()
    action = {"accepted": "task_accept", "in_progress": "task_start", "completed": "task_complete",
              "exception": "task_exception", "cancelled": "task_cancel"}[body.status]
    event = Operation(tenant_id=user.tenant_id, external_ref=f"task:{task.external_ref}:{uuid.uuid4()}",
        actor_id=user.id, employee_no=user.employee_no, action=action, doc_ref=task.external_ref,
        client_code=task.client_code, notes=body.note[:2000])
    db.add(event)
    db.flush()
    db.add(Outbox(tenant_id=user.tenant_id, operation_id=event.id))
    db.commit()
    db.refresh(task)
    return task_dict(task)


@app.post("/api/v1/scans", status_code=201)
def scan(body: ScanIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    prior = db.scalar(select(Operation).where(Operation.tenant_id == user.tenant_id, Operation.external_ref == body.event_id))
    if prior:
        return {"id": prior.id, "duplicate": True, "inventory_delta": 0}
    if body.quantity < 0 and body.action not in {"count_adjust"}:
        raise HTTPException(422, "Use count adjustment for negative quantity")
    if body.action in {"receipt", "return", "ship", "count_adjust"} and body.quantity == 0:
        raise HTTPException(422, "Inventory-changing events require a non-zero quantity")
    if body.action in {"dock_in", "dock_out"} and not body.location.strip():
        raise HTTPException(422, "Dock events require a dock/location code")
    if body.action in {"dock_in", "dock_out", "vehicle_checkin", "vehicle_dispatch"} and not body.doc_ref.strip():
        raise HTTPException(422, "Vehicle/dock events require a vehicle or reference number")
    if body.action in {"receipt", "putaway", "count", "count_adjust", "pick", "pack", "ship", "return", "transfer"} and not body.sku.strip():
        raise HTTPException(422, "This operation requires a scanned SKU/barcode/FNSKU")
    if body.action in {"putaway", "transfer"} and not body.location.strip():
        raise HTTPException(422, "Putaway/transfer requires the destination location")
    if body.action in {"pick", "pack", "transfer"} and body.quantity <= 0:
        raise HTTPException(422, "This operation requires a positive quantity")
    if body.action == "count" and body.quantity < 0:
        raise HTTPException(422, "A physical count cannot be negative")
    sku = None
    if body.sku:
        matches = db.scalars(select(SKU).where(SKU.tenant_id == user.tenant_id,
            (SKU.sku == body.sku) | (SKU.barcode == body.sku) | (SKU.fnsku == body.sku))).all()
        if len(matches) > 1:
            raise HTTPException(409, "Scanned code matches more than one SKU; ask an admin to resolve duplicate barcodes")
        sku = matches[0] if matches else None
        if not sku:
            raise HTTPException(404, "SKU not found in this warehouse")
        if body.client_code and sku.client_code and body.client_code != sku.client_code:
            raise HTTPException(403, "Client code does not match this SKU")
    count_value = body.quantity if body.action == "count" else sku.on_hand + body.quantity if sku and body.action == "count_adjust" else None
    variance = count_value - sku.on_hand if sku and count_value is not None else 0
    if body.action == "count_adjust" and count_value is not None and count_value < 0:
        raise HTTPException(422, "The proposed physical count cannot be negative")
    # A scan records the physical observation only. The client book balance is
    # adjusted later through the reviewed and submitted flow-pool item.
    event_action = "count" if body.action == "count_adjust" else body.action
    event_quantity = count_value if body.action == "count_adjust" and count_value is not None else body.quantity
    delta = body.quantity if body.action in {"receipt", "return"} else -body.quantity if body.action == "ship" else 0
    event = Operation(tenant_id=user.tenant_id, external_ref=body.event_id, actor_id=user.id,
        employee_no=user.employee_no, action=event_action, sku=sku.sku if sku else "", quantity=event_quantity,
        error_qty=body.error_qty, doc_ref=body.doc_ref[:160], client_code=body.client_code or (sku.client_code if sku else ""),
        location=body.location or (sku.location if sku else ""), notes=body.notes[:2000])
    flow_item = None
    if body.action in {"count", "count_adjust"} and sku:
        event.notes = (event.notes + f"; book={sku.on_hand}; counted={count_value}; variance={variance}; client balance unchanged pending flow-pool submission").strip("; ")
        if variance:
            flow_item = FlowPool(tenant_id=user.tenant_id, sku_id=sku.id, sku=sku.sku,
                client_code=sku.client_code or body.client_code, location=body.location or sku.location,
                book_qty=sku.on_hand, counted_qty=count_value, variance_qty=variance,
                source_event_id=body.event_id, doc_ref=body.doc_ref[:160], created_by=user.id,
                reason=body.notes[:2000])
            db.add(flow_item)
    db.add(event)
    location_change = sku and body.action in {"putaway", "transfer"} and body.location.strip()
    if sku and (delta or location_change):
        values = {"on_hand": SKU.on_hand + delta, "updated_at": utcnow()}
        if location_change:
            values["location"] = body.location.strip()[:120]
        result = db.execute(update(SKU).where(SKU.id == sku.id, SKU.tenant_id == user.tenant_id,
            SKU.on_hand + delta >= 0).values(**values).execution_options(synchronize_session=False))
        if result.rowcount != 1:
            db.rollback()
            raise HTTPException(409, "Insufficient stock; negative inventory is blocked")
    db.flush()
    db.add(Outbox(tenant_id=user.tenant_id, operation_id=event.id))
    event_id = event.id
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        prior = db.scalar(select(Operation).where(Operation.tenant_id == user.tenant_id, Operation.external_ref == body.event_id))
        if prior:
            return {"id": prior.id, "duplicate": True, "inventory_delta": 0}
        raise
    if sku:
        db.refresh(sku)
    return {"id": event_id, "duplicate": False, "inventory_delta": delta,
            "on_hand": sku.on_hand if sku else None,
            "pending_variance": variance,
            "flow_pool_id": flow_item.id if flow_item else None,
            "flow_pool_status": flow_item.status if flow_item else None}


@app.get("/api/v1/operations")
def operations(limit: int = Query(100, ge=1, le=500), user: User = Depends(current_user), db: Session = Depends(db_session)):
    statement = select(Operation).where(Operation.tenant_id == user.tenant_id)
    if user.role == "client":
        statement = statement.where(Operation.client_code == user.client_code)
    elif user.role == "worker":
        statement = statement.where(Operation.actor_id == user.id)
    rows = db.scalars(statement.order_by(Operation.occurred_at.desc()).limit(limit)).all()
    return [{"id": r.id, "event_id": r.external_ref, "employee_no": r.employee_no, "action": r.action, "sku": r.sku, "quantity": r.quantity, "error_qty": r.error_qty, "doc_ref": r.doc_ref, "client_code": r.client_code, "location": r.location, "notes": r.notes, "occurred_at": r.occurred_at.isoformat()} for r in rows]


@app.get("/api/v1/yard")
def yard(user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    """Current dock/vehicle state is derived from immutable arrival/departure scans."""
    statement = select(Operation).where(Operation.tenant_id == user.tenant_id,
        Operation.action.in_(["dock_in", "dock_out", "vehicle_checkin", "vehicle_dispatch"]))
    if user.role == "worker":
        statement = statement.where(Operation.actor_id == user.id)
    events = db.scalars(statement
        .order_by(Operation.occurred_at.desc())).all()
    docks, vehicles = {}, {}
    for event in events:
        if event.action in {"dock_in", "dock_out"} and event.location and event.location not in docks:
            docks[event.location] = {"dock": event.location, "status": "occupied" if event.action == "dock_in" else "free", "vehicle": event.doc_ref, "last_event": event.occurred_at.isoformat()}
        if event.doc_ref and event.doc_ref not in vehicles:
            if event.action in {"vehicle_checkin", "vehicle_dispatch"}:
                vehicles[event.doc_ref] = {"vehicle": event.doc_ref, "status": "on_site" if event.action == "vehicle_checkin" else "departed", "dock": event.location, "last_event": event.occurred_at.isoformat()}
    return {"docks": list(docks.values()), "vehicles": list(vehicles.values())}


@app.get("/api/v1/erp-sync")
def erp_sync(user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    rows = db.scalars(select(Outbox).where(Outbox.tenant_id == user.tenant_id).order_by(Outbox.next_attempt_at.desc()).limit(100)).all()
    return [{"id": x.id, "operation_id": x.operation_id, "state": x.state, "attempts": x.attempts, "last_error": x.last_error, "sent_at": x.sent_at.isoformat() if x.sent_at else None} for x in rows]


@app.post("/api/v1/erp-sync/{outbox_id}/retry")
def retry_erp_sync(outbox_id: str, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    item = db.scalar(select(Outbox).where(Outbox.id == outbox_id, Outbox.tenant_id == user.tenant_id))
    if not item:
        raise HTTPException(404, "Sync event not found")
    if item.state == "sent":
        raise HTTPException(409, "This event was already accepted by ERP")
    item.state, item.next_attempt_at, item.last_error = "pending", utcnow(), ""
    db.commit()
    return {"state": item.state}


@app.put("/api/v1/settings/erp")
def configure_erp(body: IntegrationIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    tenant = db.get(Tenant, user.tenant_id)
    tenant.erp_warehouse_code = body.warehouse_code
    tenant.erp_client_code = body.client_code
    tenant.erp_key_ciphertext = encrypt_key(body.api_key)
    blocked = db.scalars(select(Outbox).where(Outbox.tenant_id == user.tenant_id, Outbox.state == "blocked")).all()
    for item in blocked:
        item.state, item.next_attempt_at, item.last_error = "pending", utcnow(), ""
    db.commit()
    return {"connected": True, "warehouse_code": tenant.erp_warehouse_code, "client_code": tenant.erp_client_code, "ingest_url_configured": bool(ERP_INGEST_URL)}


@app.post("/api/v1/users", status_code=201)
def add_user(body: UserIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    if body.role not in {"admin", "client", "worker"}:
        raise HTTPException(422, "role must be admin, client, or worker")
    if body.role == "client" and not body.client_code.strip():
        raise HTTPException(422, "client_code is required for client portal users")
    record = User(tenant_id=user.tenant_id, username=body.username.strip(), display_name=body.display_name.strip(), password_hash=pwd.hash(body.password), role=body.role, employee_no=body.employee_no.strip(), client_code=body.client_code.strip())
    db.add(record)
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise HTTPException(409, "Username already exists for this warehouse")
    return {"id": record.id, "username": record.username, "role": record.role, "employee_no": record.employee_no}


@app.get("/api/v1/labels/{sku}")
def label(sku: str, user: User = Depends(current_user), db: Session = Depends(db_session)):
    item = db.scalar(select(SKU).where(SKU.tenant_id == user.tenant_id, SKU.sku == sku))
    if user.role == "client" and item and item.client_code != user.client_code:
        item = None
    if not item:
        raise HTTPException(404, "SKU not found")
    # Basic ZPL label (SKU, barcode/FNSKU, location). Barcode payload remains scanner-readable.
    code = item.fnsku or item.barcode or item.sku
    safe = lambda value: str(value).replace("^", " ").replace("~", " ")[:100]
    zpl = f"^XA^PW600^LL320^FO30,25^A0N,36,36^FD{safe(item.title or item.sku)}^FS^FO30,80^A0N,28,28^FDSKU: {safe(item.sku)}^FS^FO30,125^A0N,24,24^FDLOC: {safe(item.location)}^FS^FO30,175^BY2,2,80^BCN,80,Y,N,N^FD{safe(code)}^FS^XZ"
    return {"format": "ZPL", "label": zpl}


@app.get("/api/v1/clients/overview")
def client_overview(user: User = Depends(require_roles("client", "admin")), db: Session = Depends(db_session)):
    if user.role == "client":
        rows = db.scalars(select(SKU).where(SKU.tenant_id == user.tenant_id, SKU.client_code == user.client_code)).all()
        return [{"sku": x.sku, "title": x.title, "location": x.location, "on_hand": x.on_hand, "client_code": x.client_code} for x in rows]
    return inventory(user=user, db=db)


def bootstrap() -> None:
    """Create the first isolated warehouse admin once, only when explicitly configured."""
    Base.metadata.create_all(engine)
    slug, username, password = (os.getenv(k, "") for k in ("WMS_BOOTSTRAP_TENANT", "WMS_BOOTSTRAP_ADMIN", "WMS_BOOTSTRAP_PASSWORD"))
    if not (slug and username and password):
        return
    if len(password) < 12:
        raise RuntimeError("WMS_BOOTSTRAP_PASSWORD must be at least 12 characters")
    if WMS_INSTANCE_SLUG and slug.strip().lower() != WMS_INSTANCE_SLUG:
        raise RuntimeError("WMS_BOOTSTRAP_TENANT must match WMS_INSTANCE_SLUG for this warehouse instance")
    with SessionLocal() as db:
        if db.scalar(select(Tenant).where(Tenant.slug == slug.strip().lower())):
            return
        tenant = Tenant(slug=slug.strip().lower(), name=os.getenv("WMS_BOOTSTRAP_TENANT_NAME", slug))
        db.add(tenant)
        db.flush()
        db.add(User(tenant_id=tenant.id, username=username, display_name="Warehouse administrator", password_hash=pwd.hash(password), role="admin"))
        db.commit()


bootstrap()
