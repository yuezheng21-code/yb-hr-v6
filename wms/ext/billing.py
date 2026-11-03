"""Billing: fee ledger (automatic + manual), daily storage accrual by volume with age tiers,
voids with balance refund, monthly statements per client (CSV export)."""
from __future__ import annotations

import csv
import io
import json
from datetime import date, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

import main
from main import SKU, InventoryLot, User, db_session, require_roles, utcnow
from ext.common import FEE_CODES, as_dict, bad, charge, client_scope, get_client, price_for, raise_exception
from ext.models import BalanceTxn, Client, FeeEntry, Statement

router = APIRouter(prefix="/api/v2", tags=["wms billing"])


@router.get("/fees")
def list_fees(period: str = Query("", pattern=r"^(\d{4}-\d{2})?$"), client_code: str = "", fee_code: str = "",
              user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    code = client_scope(user, client_code)
    stmt = select(FeeEntry).where(FeeEntry.tenant_id == user.tenant_id)
    if code:
        stmt = stmt.where(FeeEntry.client_code == code)
    if fee_code:
        stmt = stmt.where(FeeEntry.fee_code == fee_code)
    if period:
        start = date.fromisoformat(period + "-01")
        end = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
        stmt = stmt.where(FeeEntry.occurred_on >= start, FeeEntry.occurred_on < end)
    rows = db.scalars(stmt.order_by(FeeEntry.occurred_on.desc(), FeeEntry.created_at.desc()).limit(5000)).all()
    return [{**as_dict(x), "label": FEE_CODES.get(x.fee_code, x.fee_code)} for x in rows]


def unreconciled_fees_stmt(tenant_id: str):
    """Seller fees not on a statement (posted, no statement): the mode switch report's 'unreconciled_fees' item."""
    return select(FeeEntry).where(FeeEntry.tenant_id == tenant_id, FeeEntry.status == "posted", FeeEntry.statement_id.is_(None))


@router.get("/fees/unreconciled")
def list_unreconciled_fees(user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    """0.10 / C§3.6: outside own stock the 费用 / 账单 page is hidden, but admins still void the seller fees left from
    before the switch (with a reason) — the console's 「待作废的卖家费用」 lists them while there are any. Any mode."""
    rows = db.scalars(unreconciled_fees_stmt(user.tenant_id).order_by(FeeEntry.occurred_on, FeeEntry.created_at).limit(5000)).all()
    return [{**as_dict(x), "label": FEE_CODES.get(x.fee_code, x.fee_code)} for x in rows]


class ManualFeeIn(BaseModel):
    client_code: str = Field(min_length=1, max_length=100)
    fee_code: str = Field(default="manual", max_length=40)
    quantity: float = Field(gt=0, le=10**7)
    unit_price_minor: int = Field(ge=1, le=10**9)
    note: str = Field(min_length=3, max_length=300)
    reference: str = Field(min_length=2, max_length=160)


@router.post("/fees/manual", status_code=201)
def manual_fee(body: ManualFeeIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    main.require_own_stock(db, user.tenant_id)  # 0.10: the WMS never bills outside own stock — a clear 409, not "exists"
    if body.fee_code not in FEE_CODES:
        bad(422, "Unknown fee code")
    get_client(db, user.tenant_id, body.client_code)
    entry = charge(db, user.tenant_id, body.client_code, body.fee_code, body.quantity,
                   dedupe_key=f"manual:{body.client_code}:{body.reference}", ref_type="manual", ref_no=body.reference,
                   note=body.note, unit_price_minor=body.unit_price_minor, actor_id=user.id)
    if entry is None:
        bad(409, "A manual fee with this reference already exists")
    db.commit()
    return as_dict(entry)


class VoidIn(BaseModel):
    reason: str = Field(min_length=3, max_length=300)


@router.post("/fees/{fee_id}/void")
def void_fee(fee_id: str, body: VoidIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    entry = db.scalar(select(FeeEntry).where(FeeEntry.id == fee_id, FeeEntry.tenant_id == user.tenant_id).with_for_update())
    if entry is None or entry.status != "posted":
        bad(409, "Fee is not posted")
    if entry.statement_id:
        stmt = db.get(Statement, entry.statement_id)
        if stmt and stmt.status == "issued":
            bad(409, "The fee is on an issued statement; post a correction instead")
    entry.status, entry.note = "voided", (entry.note + f" | void: {body.reason}")[:300]
    client = db.scalar(select(Client).where(Client.tenant_id == user.tenant_id, Client.code == entry.client_code).with_for_update())
    if client:
        client.balance_minor += entry.amount_minor
        db.add(BalanceTxn(tenant_id=user.tenant_id, client_code=entry.client_code, kind="fee_void",
                          amount_minor=entry.amount_minor, balance_after_minor=client.balance_minor,
                          ref=f"void {entry.fee_code}:{entry.ref_no}"[:200], created_by=user.id))
    db.commit()
    return as_dict(entry)


def _tier_price(item, age_days: int) -> int:
    tiers = json.loads(item.tiers_json or "[]")
    price = item.price_minor
    for tier in tiers:
        if age_days >= tier["from_day"]:
            price = tier["price_minor"]
    return price


def accrue_storage(db: Session, tenant_id: str, day: date) -> dict:
    """Charge one day of storage per client: Σ lot volume (m³) × price of the lot's age tier.
    Idempotent per client/day/tier; SKUs without dimensions are reported, not guessed.
    0.10: outside own stock (mode stock + WMS_ALLOW_STOCK) nothing — no storage fee, no missing-dimension exception for
    the seller."""
    if not main.own_stock_enabled(db, tenant_id):
        return {"day": day.isoformat(), "entries": 0, "clients_missing_dimensions": [], "skipped": "own_stock_off"}
    totals: dict[tuple[str, int], float] = {}
    missing: dict[str, set[str]] = {}
    lots = db.execute(select(InventoryLot, SKU).join(SKU, SKU.id == InventoryLot.sku_id).where(
        InventoryLot.tenant_id == tenant_id, InventoryLot.quantity > 0)).all()
    price_cache: dict[str, object] = {}
    for lot, sku in lots:
        if not sku.client_code:
            continue
        if sku.client_code not in price_cache:
            price_cache[sku.client_code] = price_for(db, tenant_id, sku.client_code, "storage_m3_day")
        item = price_cache[sku.client_code]
        if item is None:
            continue
        volume = (sku.length_mm or 0) * (sku.width_mm or 0) * (sku.height_mm or 0) / 1e9
        if volume <= 0:
            missing.setdefault(sku.client_code, set()).add(sku.sku)
            continue
        age = max(0, (day - main.as_utc(lot.received_at).date()).days)
        price = _tier_price(item, age)
        totals[(sku.client_code, price)] = totals.get((sku.client_code, price), 0.0) + volume * lot.quantity
    posted = 0
    for (client_code, price), m3 in totals.items():
        if charge(db, tenant_id, client_code, "storage_m3_day", round(m3, 6), unit_price_minor=price,
                  dedupe_key=f"storage:{client_code}:{day.isoformat()}:{price}", ref_type="storage",
                  ref_no=day.isoformat(), on=day, note=f"{m3:.4f} m³ @ tier {price}"):
            posted += 1
    from ext.transload import accrue_transload_storage
    posted += accrue_transload_storage(db, tenant_id, day)
    for client_code, skus in missing.items():
        raise_exception(db, tenant_id, "sku_dimensions_missing",
                        f"Storage cannot be billed for {len(skus)} SKU(s) without dimensions: {', '.join(sorted(skus)[:20])}",
                        dedupe_key=f"dims-missing:{client_code}", client_code=client_code, needs_client=True)
    db.commit()
    return {"day": day.isoformat(), "entries": posted, "clients_missing_dimensions": sorted(missing)}


@router.post("/billing/storage-accrual")
def run_storage_accrual(day: Optional[date] = None, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    day = day or (utcnow().date() - timedelta(days=1))
    if day >= utcnow().date():
        bad(422, "Only completed days can be billed")
    return accrue_storage(db, user.tenant_id, day)


class StatementIn(BaseModel):
    period: str = Field(pattern=r"^\d{4}-\d{2}$")
    client_code: str = Field(default="", max_length=100)


def statement_dict(db: Session, st: Statement, *, lines: bool = False) -> dict:
    d = {**as_dict(st), "summary": json.loads(st.summary_json or "{}")}
    if lines:
        d["lines"] = [{**as_dict(x), "label": FEE_CODES.get(x.fee_code, x.fee_code)} for x in
                      db.scalars(select(FeeEntry).where(FeeEntry.statement_id == st.id).order_by(FeeEntry.occurred_on)).all()]
    return d


@router.post("/statements/generate")
def generate_statements(body: StatementIn, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    # 0.10 / Q13: outside own stock the WMS never bills — not even fees booked before the switch. Those are voided by an
    # admin with a reason (/fees/unreconciled) or, if they are a real receivable, invoiced from HR (billing only in HR).
    main.require_own_stock(db, user.tenant_id)
    start = date.fromisoformat(body.period + "-01")
    end = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
    if end > utcnow().date():  # only from the 1st of the next month: the last day still books fees
        bad(422, "The month is not over yet")
    clients = [body.client_code] if body.client_code else sorted({x.client_code for x in db.scalars(select(FeeEntry).where(
        FeeEntry.tenant_id == user.tenant_id, FeeEntry.occurred_on >= start, FeeEntry.occurred_on < end)).all()})
    created = []
    for code in clients:
        entries = db.scalars(select(FeeEntry).where(FeeEntry.tenant_id == user.tenant_id, FeeEntry.client_code == code,
            FeeEntry.status == "posted", FeeEntry.statement_id.is_(None), FeeEntry.occurred_on >= start,
            FeeEntry.occurred_on < end)).all()
        if not entries:
            continue
        summary: dict[str, int] = {}
        for e in entries:
            summary[e.fee_code] = summary.get(e.fee_code, 0) + e.amount_minor
        client = get_client(db, user.tenant_id, code, required=False)
        earlier = len(db.scalars(select(Statement.id).where(Statement.tenant_id == user.tenant_id,
                      Statement.client_code == code, Statement.period == body.period)).all())
        number = f"ST-{body.period.replace('-', '')}-{code}"[:72] + (f"-{earlier + 1}" if earlier else "")
        st = Statement(tenant_id=user.tenant_id, statement_no=number, client_code=code, period=body.period, currency=client.currency if client else "EUR",
                       total_minor=sum(summary.values()), summary_json=json.dumps(summary))
        db.add(st)
        db.flush()
        for e in entries:
            e.statement_id = st.id
        created.append(st)
    db.commit()
    return [statement_dict(db, st) for st in created]


@router.get("/statements")
def list_statements(user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    stmt = select(Statement).where(Statement.tenant_id == user.tenant_id)
    if user.role == "client":
        stmt = stmt.where(Statement.client_code == user.client_code, Statement.status == "issued")
    return [statement_dict(db, x) for x in db.scalars(stmt.order_by(Statement.period.desc())).all()]


def _statement(db: Session, user: User, statement_id: str) -> Statement:
    st = db.scalar(select(Statement).where(Statement.id == statement_id, Statement.tenant_id == user.tenant_id))
    if st is None or (user.role == "client" and (st.client_code != user.client_code or st.status != "issued")):
        bad(404, "Statement not found")
    return st


@router.get("/statements/{statement_id}")
def get_statement(statement_id: str, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    return statement_dict(db, _statement(db, user, statement_id), lines=True)


@router.post("/statements/{statement_id}/issue")
def issue_statement(statement_id: str, user: User = Depends(require_roles("admin")), db: Session = Depends(db_session)):
    main.require_own_stock(db, user.tenant_id)  # 0.10: a draft made before the switch cannot be issued after it
    st = _statement(db, user, statement_id)
    if st.status != "draft":
        bad(409, "Statement already issued")
    st.status, st.issued_at = "issued", utcnow()
    db.commit()
    return statement_dict(db, st)


@router.get("/statements/{statement_id}/csv")
def statement_csv(statement_id: str, user: User = Depends(require_roles("admin", "client")), db: Session = Depends(db_session)):
    st = _statement(db, user, statement_id)
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";")
    writer.writerow(["Datum", "Leistung", "Referenz", "Menge", "Einzelpreis", "Betrag", "Währung", "Hinweis"])
    for e in db.scalars(select(FeeEntry).where(FeeEntry.statement_id == st.id).order_by(FeeEntry.occurred_on)).all():
        writer.writerow([e.occurred_on.isoformat(), FEE_CODES.get(e.fee_code, e.fee_code), main.csv_safe_cell(e.ref_no),
                         f"{e.quantity:g}".replace(".", ","), f"{e.unit_price_minor / 100:.2f}".replace(".", ","),
                         f"{e.amount_minor / 100:.2f}".replace(".", ","), e.currency,
                         main.csv_safe_cell(e.note) if e.status == "posted" else "STORNIERT"])
    return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{st.statement_no}.csv"'})
