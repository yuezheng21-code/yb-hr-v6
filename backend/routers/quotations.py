"""
渊博579 HR V7 — Quotations & Cost Calculations Router
/api/v1/quotations and /api/v1/cost-calculations
"""
from __future__ import annotations
import json
from datetime import datetime
from typing import Optional, Any
from fastapi import APIRouter, Depends, HTTPException, Query, Body
from fastapi.responses import StreamingResponse
from backend.services import export_service
from sqlalchemy.orm import Session
from sqlalchemy import select
from backend.database import get_db
from backend.models.quotation import Quotation, CostCalculation
from backend.models.user import User
from backend.schemas.quotation import (
    QuotationOut, QuotationCreate, CostCalculationOut, CostCalcInput
)
from backend.middleware.auth import get_current_user
from backend.services.sequence import next_sequence_no, make_prefix
from backend.services import cost_calculator, quotation_builder, settings_store
from backend.services.access import effective_warehouse_codes, require_warehouse_scope

router = APIRouter(prefix="/api/v1/quotations", tags=["quotations"])
cost_router = APIRouter(prefix="/api/v1/cost-calculations", tags=["cost-calculations"])


def _scope_quotation(db: Session, user: User, quotation: Quotation) -> Quotation:
    visible = effective_warehouse_codes(db, user)
    code = (quotation.warehouse_code or "").strip().upper()
    if visible is not None and (not code or code not in visible):
        raise HTTPException(404, "Quotation not found")
    return quotation


def _validate_quotation_warehouse(db: Session, user: User, warehouse_code: Optional[str]) -> Optional[str]:
    code = (warehouse_code or "").strip().upper() or None
    visible = effective_warehouse_codes(db, user)
    if visible is not None:
        if not code:
            raise HTTPException(422, "A warehouse is required for a scoped quotation")
        require_warehouse_scope(db, user, code)
    return code


def _scope_quotation_stmt(stmt, user: User, db: Session):
    visible = effective_warehouse_codes(db, user)
    if visible is not None:
        return stmt.where(Quotation.warehouse_code.in_(visible) if visible else Quotation.id == -1)
    return stmt


def _next_qt_no(db: Session) -> str:
    return next_sequence_no(db, Quotation, Quotation.quote_no, make_prefix("QT"))


def _next_cost_no(db: Session) -> str:
    return next_sequence_no(db, CostCalculation, CostCalculation.calc_no, make_prefix("COST"))


# ─── Quotations ──────────────────────────────────────────────────────────────

@router.get("", response_model=list[QuotationOut])
def list_quotations(
    status: Optional[str] = Query(None),
    client_name: Optional[str] = Query(None),
    skip: int = 0, limit: int = 200,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role not in {"admin", "fin", "mgr", "hr"}:
        raise HTTPException(403, "Forbidden")
    stmt = _scope_quotation_stmt(select(Quotation).order_by(Quotation.created_at.desc()), user, db)
    if status:
        stmt = stmt.where(Quotation.status == status)
    if client_name:
        stmt = stmt.where(Quotation.client_name.ilike(f"%{client_name}%"))
    return db.scalars(stmt.offset(skip).limit(limit)).all()


@router.post("", response_model=QuotationOut, status_code=201)
def create_quotation(
    body: QuotationCreate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role not in {"admin", "mgr", "hr"}:
        raise HTTPException(403, "Forbidden")
    warehouse_code = _validate_quotation_warehouse(db, user, body.warehouse_code)
    q = Quotation(
        quote_no=_next_qt_no(db),
        client_name=body.client_name,
        client_contact=body.client_contact,
        warehouse_code=warehouse_code,
        biz_line=body.biz_line if hasattr(body, "biz_line") else None,
        project_type=body.project_type,
        valid_until=body.valid_until,
        headcount_estimate=body.headcount_estimate,
        avg_grade=body.avg_grade,
        notes=body.notes,
        status="draft",
        created_by=user.username,
    )
    db.add(q)
    db.commit()
    db.refresh(q)
    return q


@router.put("/{quotation_id}", response_model=QuotationOut)
def update_quotation(
    quotation_id: int,
    body: dict = Body(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role not in {"admin", "mgr", "fin", "hr"}:
        raise HTTPException(403, "Forbidden")
    q = db.get(Quotation, quotation_id)
    if not q:
        raise HTTPException(404, "Not found")
    _scope_quotation(db, user, q)
    if q.status == "accepted" and user.role != "admin":
        raise HTTPException(409, "已批准的报价不能修改；如需变更请新建报价")
    if body.get("status") in {"accepted", "approved"}:
        raise HTTPException(409, "报价只能通过审批接口批准")
    if "warehouse_code" in body:
        body["warehouse_code"] = _validate_quotation_warehouse(db, user, body["warehouse_code"])
    allowed = {
        "client_name", "client_contact", "warehouse_code", "biz_line", "project_type",
        "status", "valid_until", "quote_hourly_rate", "quote_margin",
        "items_json", "volume_tier", "volume_discount", "total_monthly_estimate",
        "headcount_estimate", "avg_grade", "notes",
        "cost_hourly_rate", "cost_social_rate", "cost_management_fee", "cost_total_per_hour",
    }
    for k, v in body.items():
        if k in allowed:
            setattr(q, k, v)
    db.commit()
    db.refresh(q)
    return q


@router.post("/{quotation_id}/calculate-cost", response_model=CostCalculationOut)
def calculate_cost_for_quotation(
    quotation_id: int,
    body: CostCalcInput,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Run cost calculator and link result to quotation."""
    if user.role not in {"admin", "fin", "mgr", "hr"}:
        raise HTTPException(403, "Forbidden")
    q = db.get(Quotation, quotation_id)
    if not q:
        raise HTTPException(404, "Quotation not found")
    _scope_quotation(db, user, q)
    target_warehouse = _validate_quotation_warehouse(
        db, user, body.warehouse_code or q.warehouse_code
    )
    if body.warehouse_code and q.warehouse_code and body.warehouse_code.strip().upper() != q.warehouse_code.strip().upper():
        raise HTTPException(422, "A quotation cost calculation must use the quotation warehouse")

    calc_result = cost_calculator.calc_full(
        grade=body.avg_grade,
        headcount=body.headcount,
        monthly_hours_per_person=body.monthly_hours_estimate,
        target_margin=body.target_margin,
        equipment_cost=body.equipment_cost,
    )

    cc = CostCalculation(
        calc_no=_next_cost_no(db),
        quotation_id=quotation_id,
        warehouse_code=target_warehouse,
        project_type=body.project_type or q.project_type,
        headcount=body.headcount,
        avg_grade=body.avg_grade,
        monthly_hours_estimate=body.monthly_hours_estimate,
        base_hourly=calc_result["base_hourly"],
        grade_coefficient=calc_result["grade_coefficient"],
        gross_hourly=calc_result["gross_hourly"],
        social_insurance_rate=calc_result["social_insurance_rate"],
        vacation_provision=calc_result["vacation_provision"],
        sick_leave_provision=calc_result["sick_leave_provision"],
        management_overhead=calc_result["management_overhead"],
        equipment_cost=calc_result["equipment_cost"],
        total_cost_per_hour=calc_result["total_cost_per_hour"],
        target_margin=calc_result["target_margin"],
        suggested_rate=calc_result["suggested_rate"],
        monthly_revenue_estimate=calc_result.get("monthly_revenue_estimate"),
        monthly_cost_estimate=calc_result.get("monthly_cost_estimate"),
        monthly_profit_estimate=calc_result.get("monthly_profit_estimate"),
        notes=body.notes,
        created_by=user.username,
    )
    db.add(cc)

    # Update quotation with cost data
    q.cost_hourly_rate = calc_result["gross_hourly"]
    q.cost_social_rate = calc_result["social_insurance_rate"]
    q.cost_management_fee = calc_result["management_overhead"]
    q.cost_total_per_hour = calc_result["total_cost_per_hour"]
    q.quote_hourly_rate = calc_result["suggested_rate"]
    q.quote_margin = calc_result["target_margin"]
    if body.headcount:
        q.headcount_estimate = body.headcount
    if body.avg_grade:
        q.avg_grade = body.avg_grade

    db.commit()
    db.refresh(cc)
    return cc


@router.put("/{quotation_id}/approve", response_model=QuotationOut)
def approve_quotation(
    quotation_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Approve quotation. Amounts >€50k require admin role."""
    if user.role not in {"admin", "fin", "mgr"}:
        raise HTTPException(403, "Forbidden")
    q = db.get(Quotation, quotation_id)
    if not q:
        raise HTTPException(404, "Not found")
    _scope_quotation(db, user, q)
    if q.status == "accepted":
        raise HTTPException(409, "报价已批准")
    if q.created_by == user.username and user.role != "admin":
        raise HTTPException(403, "报价创建人不能审批自己的报价（四眼原则）")
    if q.cost_total_per_hour and q.quote_hourly_rate and q.quote_hourly_rate < q.cost_total_per_hour and user.role != "admin":
        raise HTTPException(409, "报价时薪低于综合成本，需管理员审批")
    # Large-value restriction (>€50k monthly)
    if q.total_monthly_estimate and q.total_monthly_estimate > 50000:
        if user.role != "admin":
            raise HTTPException(403, "月度报价超€50,000，需管理员审批")
    q.status = "accepted"
    q.approved_by = user.username
    q.approved_at = datetime.utcnow()
    db.commit()
    db.refresh(q)
    return q


@router.get("/price-matrix")
def get_price_matrix(
    user: User = Depends(get_current_user),
):
    """Return v7.0 price matrix."""
    if user.role not in {"admin", "fin", "mgr", "hr"}:
        raise HTTPException(403, "Forbidden")
    return quotation_builder.get_price_matrix()


@router.put("/price-matrix")
def update_price_matrix(
    body: dict = Body(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Update the price matrix (admin only). Persisted in system_settings."""
    if user.role != "admin":
        raise HTTPException(403, "Forbidden")
    try:
        result = quotation_builder.update_price_matrix(body)
    except ValueError as e:
        raise HTTPException(400, str(e))
    settings_store.save_price_matrix(db, result, user.display_name or user.username)
    db.commit()
    return {"status": "updated", "matrix": result}


@router.post("/{quotation_id}/build-items")
def build_quote_items(
    quotation_id: int,
    items: list[dict] = Body(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    Calculate quotation line items using the price matrix.
    Body: [{"biz_line": "9A", "volume": 80000}, ...]
    """
    if user.role not in {"admin", "fin", "mgr", "hr"}:
        raise HTTPException(403, "Forbidden")
    q = db.get(Quotation, quotation_id)
    if not q:
        raise HTTPException(404, "Not found")
    _scope_quotation(db, user, q)
    result = quotation_builder.build_quote_items(items)
    # Save items_json to quotation
    q.items_json = json.dumps(result["items"], ensure_ascii=False)
    q.total_monthly_estimate = result["total_brutto"]
    # Detect dominant tier
    tiers = [i.get("tier", "standard") for i in result["items"]]
    tier_rank = {"gold": 4, "silver": 3, "bronze": 2, "standard": 1}
    best = max(tiers, key=lambda t: tier_rank.get(t, 0)) if tiers else "standard"
    q.volume_tier = best
    discounts = [i.get("discount", 0.0) for i in result["items"] if i.get("discount", 0) > 0]
    q.volume_discount = max(discounts) if discounts else 0.0
    db.commit()
    return result


@router.get("/{quotation_id}/cost-calculations", response_model=list[CostCalculationOut])
def get_quotation_cost_calcs(
    quotation_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role not in {"admin", "fin", "mgr", "hr"}:
        raise HTTPException(403, "Forbidden")
    quotation = db.get(Quotation, quotation_id)
    if quotation is None:
        raise HTTPException(404, "Not found")
    _scope_quotation(db, user, quotation)
    return db.scalars(
        select(CostCalculation)
        .where(CostCalculation.quotation_id == quotation_id)
        .order_by(CostCalculation.created_at.desc())
    ).all()


@router.get("/{quotation_id}/export-xlsx")
def export_quotation_xlsx(
    quotation_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Export quotation as German-format Excel workbook."""
    if user.role not in {"admin", "fin", "mgr", "hr"}:
        raise HTTPException(403, "Forbidden")
    q = db.get(Quotation, quotation_id)
    if not q:
        raise HTTPException(404, "Not found")
    _scope_quotation(db, user, q)
    cost_calcs = db.scalars(
        select(CostCalculation)
        .where(CostCalculation.quotation_id == quotation_id)
        .order_by(CostCalculation.created_at.desc())
    ).all()
    xlsx_bytes = export_service.export_quotation_xlsx(q, list(cost_calcs))
    filename = f"Angebot_{q.quote_no}.xlsx"
    return StreamingResponse(
        iter([xlsx_bytes]),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@router.get("/{quotation_id}", response_model=QuotationOut)
def get_quotation(
    quotation_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role not in {"admin", "fin", "mgr", "hr"}:
        raise HTTPException(403, "Forbidden")
    q = db.get(Quotation, quotation_id)
    if not q:
        raise HTTPException(404, "Not found")
    return _scope_quotation(db, user, q)


# ─── Cost Calculations (standalone) ─────────────────────────────────────────

@cost_router.get("", response_model=list[CostCalculationOut])
def list_cost_calcs(
    skip: int = 0, limit: int = 200,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role not in {"admin", "fin"}:
        raise HTTPException(403, "Forbidden")
    return db.scalars(
        select(CostCalculation)
        .order_by(CostCalculation.created_at.desc())
        .offset(skip).limit(limit)
    ).all()


@cost_router.post("", response_model=CostCalculationOut, status_code=201)
def create_cost_calc(
    body: CostCalcInput,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Standalone cost calculation (not linked to a quotation)."""
    if user.role not in {"admin", "fin", "mgr", "hr"}:
        raise HTTPException(403, "Forbidden")
    calc_result = cost_calculator.calc_full(
        grade=body.avg_grade,
        headcount=body.headcount,
        monthly_hours_per_person=body.monthly_hours_estimate,
        target_margin=body.target_margin,
        equipment_cost=body.equipment_cost,
    )
    warehouse_code = _validate_quotation_warehouse(db, user, body.warehouse_code)
    cc = CostCalculation(
        calc_no=_next_cost_no(db),
        quotation_id=None,
        warehouse_code=warehouse_code,
        project_type=body.project_type,
        headcount=body.headcount,
        avg_grade=body.avg_grade,
        monthly_hours_estimate=body.monthly_hours_estimate,
        base_hourly=calc_result["base_hourly"],
        grade_coefficient=calc_result["grade_coefficient"],
        gross_hourly=calc_result["gross_hourly"],
        social_insurance_rate=calc_result["social_insurance_rate"],
        vacation_provision=calc_result["vacation_provision"],
        sick_leave_provision=calc_result["sick_leave_provision"],
        management_overhead=calc_result["management_overhead"],
        equipment_cost=calc_result["equipment_cost"],
        total_cost_per_hour=calc_result["total_cost_per_hour"],
        target_margin=calc_result["target_margin"],
        suggested_rate=calc_result["suggested_rate"],
        monthly_revenue_estimate=calc_result.get("monthly_revenue_estimate"),
        monthly_cost_estimate=calc_result.get("monthly_cost_estimate"),
        monthly_profit_estimate=calc_result.get("monthly_profit_estimate"),
        notes=body.notes,
        created_by=user.username,
    )
    db.add(cc)
    db.commit()
    db.refresh(cc)
    return cc


@cost_router.get("/grades-table")
def grades_table(user: User = Depends(get_current_user)):
    """Return P1-P9 cost table for all grades (internal: contains pay and cost structure)."""
    if user.role not in {"admin", "fin", "mgr", "hr"}:
        raise HTTPException(403, "Forbidden")
    import backend.config as cfg
    rows = []
    for grade, coeff in cfg.COEFFICIENTS.items():
        r = cost_calculator.calc_full(grade=grade, target_margin=settings_store.get("default_margin"))
        rows.append({
            "grade": grade,
            "gross_hourly": r["gross_hourly"],
            "total_cost_per_hour": r["total_cost_per_hour"],
            "suggested_rate_20pct": r["suggested_rate"],
        })
    return rows
