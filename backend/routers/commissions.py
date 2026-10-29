"""
渊博579 HR V7 — Commissions Router
/api/v1/commissions
"""
from __future__ import annotations
import re
from datetime import date, timedelta
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Body
from sqlalchemy.orm import Session
from sqlalchemy import select
from backend.database import get_db
from backend.models.commission import CommissionRecord, CommissionMonthly
from backend.models.user import User
from backend.schemas.commission import CommissionRecordOut, CommissionMonthlyOut, CommissionCreate
from backend.middleware.auth import get_current_user
from fastapi.responses import StreamingResponse
from backend.services.sequence import next_sequence_no, make_prefix
from backend.services import commission_engine, export_service
from backend.services.access import business_date

router = APIRouter(prefix="/api/v1/commissions", tags=["commissions"])


COMMISSION_STATUSES = {"pending", "active", "expired", "terminated"}
PERIOD_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def _next_com_no(db: Session) -> str:
    return next_sequence_no(db, CommissionRecord, CommissionRecord.commission_no, make_prefix("COM"))


@router.get("", response_model=list[CommissionRecordOut])
def list_commissions(
    status: Optional[str] = Query(None),
    skip: int = 0, limit: int = 200,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role not in {"admin", "fin"}:
        raise HTTPException(403, "Forbidden")
    stmt = select(CommissionRecord).order_by(CommissionRecord.created_at.desc())
    if status:
        stmt = stmt.where(CommissionRecord.status == status)
    return db.scalars(stmt.offset(skip).limit(limit)).all()


@router.post("", response_model=CommissionRecordOut, status_code=201)
def create_commission(
    body: CommissionCreate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role != "admin":
        raise HTTPException(403, "Forbidden")
    tier_info = commission_engine.get_tier_info(body.tier)
    record = CommissionRecord(
        commission_no=_next_com_no(db),
        referrer_name=body.referrer_name,
        referrer_type=body.referrer_type,
        referrer_contact=body.referrer_contact,
        referrer_iban=body.referrer_iban,
        referrer_tax_id=body.referrer_tax_id,
        client_name=body.client_name,
        client_warehouse=body.client_warehouse,
        customer_id=body.customer_id,
        contract_no=body.contract_no,
        contract_start=body.contract_start,
        tier=body.tier,
        commission_rate=tier_info["rate"] * 100,  # store as percent e.g. 3.0
        validity_months=tier_info["months"],
        first_payout_delay=tier_info["delay"],
        status="pending",
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    return record


@router.put("/{commission_id}", response_model=CommissionRecordOut)
def update_commission(
    commission_id: int,
    tier: Optional[str] = Body(None, embed=True),
    status: Optional[str] = Body(None, embed=True),
    notes: Optional[str] = Body(None, embed=True),
    validity_start: Optional[str] = Body(None, embed=True),
    validity_end: Optional[str] = Body(None, embed=True),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role not in {"admin", "fin"}:
        raise HTTPException(403, "Forbidden")
    record = db.get(CommissionRecord, commission_id)
    if not record:
        raise HTTPException(404, "Not found")
    if tier and tier != record.tier:
        tier_info = commission_engine.get_tier_info(tier)
        record.tier = tier
        record.commission_rate = tier_info["rate"] * 100
        record.validity_months = tier_info["months"]
        record.first_payout_delay = tier_info["delay"]
    if status:
        if status not in COMMISSION_STATUSES:
            raise HTTPException(400, f"状态必须是 {', '.join(sorted(COMMISSION_STATUSES))}")
        record.status = status
    if notes is not None:
        record.notes = notes
    if validity_start:
        record.validity_start = date.fromisoformat(validity_start)
    if validity_end:
        record.validity_end = date.fromisoformat(validity_end)
    db.commit()
    db.refresh(record)
    return record


@router.get("/{commission_id}/monthly", response_model=list[CommissionMonthlyOut])
def get_monthly_details(
    commission_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role not in {"admin", "fin"}:
        raise HTTPException(403, "Forbidden")
    return db.scalars(
        select(CommissionMonthly)
        .where(CommissionMonthly.commission_id == commission_id)
        .order_by(CommissionMonthly.period.desc())
    ).all()


@router.get("/invoice-amounts/{period}")
def preview_invoice_amounts(period: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Net invoiced amount per active commission agreement for a month, with the invoices used."""
    if user.role not in {"admin", "fin"}:
        raise HTTPException(403, "Forbidden")
    if not PERIOD_RE.match(period):
        raise HTTPException(400, "期间格式应为 YYYY-MM")
    out = []
    for record in db.scalars(select(CommissionRecord).where(CommissionRecord.status.in_(["active", "pending"]))).all():
        amount, invoice_nos = commission_engine.invoiced_net(db, record, period)
        out.append({"commission_id": record.id, "client_name": record.client_name, "customer_id": record.customer_id,
                    "invoice_amount": amount, "invoices": invoice_nos})
    return out


@router.post("/calculate/{period}")
def calculate_period(
    period: str,
    invoice_amounts: dict = Body(default_factory=dict),  # optional {commission_id: amount} overrides
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    Calculate monthly commissions for a period. The client's net invoiced amount is taken from the
    issued invoices of the month; Body {"1": 12000.0} optionally overrides it per commission_id.
    """
    if user.role not in {"admin", "fin"}:
        raise HTTPException(403, "Forbidden")
    if not PERIOD_RE.match(period):
        raise HTTPException(400, "期间格式应为 YYYY-MM")
    period_start = date.fromisoformat(period + "-01")

    # Amounts not given explicitly are taken from the client's issued invoices of the month.
    manual = {}
    for key, value in (invoice_amounts or {}).items():
        try:
            manual[int(key)] = float(value)
        except (TypeError, ValueError):
            raise HTTPException(400, f"无效的佣金记录或金额：{key}")
    candidates = db.scalars(select(CommissionRecord).where(CommissionRecord.status.in_(["active", "pending"]))).all()
    work = []
    for record in candidates:
        if record.id in manual:
            work.append((record, manual[record.id], "manual", []))
        else:
            amount, invoice_nos = commission_engine.invoiced_net(db, record, period)
            work.append((record, amount, "invoices", invoice_nos))

    results = []
    for record, invoice_amount, amount_source, invoice_nos in work:
        if amount_source == "manual" and (invoice_amount < 0 or invoice_amount != invoice_amount):
            raise HTTPException(400, f"{record.commission_no} 开票金额不能为负")
        if amount_source == "invoices":
            if record.status == "pending" and invoice_amount <= 0:
                # Not billed yet: the agreement (and its validity period) starts with the first invoice.
                results.append({"commission_no": record.commission_no, "status": "no_invoices"})
                continue
            invoice_amount = max(0.0, invoice_amount)  # a month dominated by cancellations earns nothing
        if record.status == "pending":
            record.status = "active"
            # The agreement runs for validity_months from the first billed month.
            if record.validity_start is None:
                record.validity_start = period_start
            if record.validity_end is None and record.validity_months:
                record.validity_end = commission_engine._add_months(record.validity_start, record.validity_months) \
                    - timedelta(days=1)
        if record.validity_start and period_start < record.validity_start.replace(day=1):
            results.append({"commission_no": record.commission_no, "status": "before_validity"})
            continue
        if record.validity_end and period_start > record.validity_end:
            record.status = "expired"
            results.append({"commission_no": record.commission_no, "status": "expired"})
            continue

        existing = db.scalar(
            select(CommissionMonthly).where(
                CommissionMonthly.commission_id == record.id,
                CommissionMonthly.period == period,
            )
        )
        if existing:
            results.append({"commission_no": record.commission_no, "status": "already_calculated"})
            continue

        cm = commission_engine.calculate_monthly(db, record, invoice_amount, period)
        source_note = ("手工录入开票金额" if amount_source == "manual"
                       else "按已开发票汇总：" + (", ".join(invoice_nos) if invoice_nos else "本月无发票"))
        cm.notes = f"{cm.notes}；{source_note}" if cm.notes else source_note

        # Check for tier upgrade/downgrade
        new_tier = commission_engine.check_upgrade(db, record)
        if new_tier:
            record.tier = new_tier
            tier_info = commission_engine.get_tier_info(new_tier)
            record.commission_rate = tier_info["rate"] * 100
        else:
            new_tier = commission_engine.check_downgrade(db, record)
            if new_tier:
                record.tier = new_tier
                tier_info = commission_engine.get_tier_info(new_tier)
                record.commission_rate = tier_info["rate"] * 100

        results.append({
            "commission_no": record.commission_no,
            "period": period,
            "invoice_amount": invoice_amount,
            "amount_source": amount_source,
            "invoices": invoice_nos,
            "commission_amount": cm.commission_amount,
            "tier": record.tier,
        })

    db.commit()
    return {"period": period, "results": results}


@router.put("/monthly/{monthly_id}/pay", response_model=CommissionMonthlyOut)
def mark_monthly_paid(
    monthly_id: int,
    payment_date: Optional[str] = Body(None, embed=True),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role not in {"admin", "fin"}:
        raise HTTPException(403, "Forbidden")
    cm = db.get(CommissionMonthly, monthly_id)
    if not cm:
        raise HTTPException(404, "Not found")
    if cm.payment_status == "paid":
        raise HTTPException(400, "Already paid")
    cm.payment_status = "paid"
    cm.payment_date = date.fromisoformat(payment_date) if payment_date else business_date()

    parent = db.get(CommissionRecord, cm.commission_id)
    if parent:
        parent.total_paid = round(parent.total_paid + cm.commission_amount, 2)
        parent.total_pending = round(max(0, parent.total_pending - cm.commission_amount), 2)

    db.commit()
    db.refresh(cm)
    return cm


@router.get("/export/{period}")
def export_commissions(
    period: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Export commission agreements and monthly details to Excel."""
    if user.role not in {"admin", "fin"}:
        raise HTTPException(403, "Forbidden")

    records = db.scalars(
        select(CommissionRecord).order_by(CommissionRecord.referrer_name)
    ).all()

    monthly_map = {}
    for rec in records:
        monthly = db.scalars(
            select(CommissionMonthly)
            .where(
                CommissionMonthly.commission_id == rec.id,
                CommissionMonthly.period == period,
            )
        ).all()
        if monthly:
            monthly_map[rec.id] = monthly

    xlsx_bytes = export_service.export_commissions_xlsx(records, monthly_map, period)
    filename = f"commissions_{period}.xlsx"
    return StreamingResponse(
        iter([xlsx_bytes]),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@router.get("/{commission_id}", response_model=CommissionRecordOut)
def get_commission(
    commission_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role not in {"admin", "fin"}:
        raise HTTPException(403, "Forbidden")
    record = db.get(CommissionRecord, commission_id)
    if not record:
        raise HTTPException(404, "Not found")
    return record
