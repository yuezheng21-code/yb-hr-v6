"""Scoped customer, supplier and employee evaluation, restriction and compliance workflows."""
from __future__ import annotations

import json
import os
from datetime import date, datetime
from typing import Literal, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.domain import CustomerContract, CustomerWarehouseLink, WorkPackage, WorkPackageRate
from backend.models.employee import Employee
from backend.models.finance import Customer, Invoice
from backend.models.operation import OperationLog, QualityEvent
from backend.models.personnel import FileBlob
from backend.models.relationship_management import (
    CustomerContractTerms, CustomerWarehouseProfile, EntityEvaluation, EntityRestriction,
    PartnerComplianceDocument,
)
from backend.models.settlement import ProjectSettlement, SupplierSettlement
from backend.models.supplier import Supplier
from backend.models.timesheet import Timesheet
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.services.access import business_date, effective_warehouse_codes, scoped_employees
from backend.services.file_store import normalize_upload_filename, read_bytes, store_bytes


router = APIRouter(prefix="/api/v1/relationships", tags=["relationship-management"])
READ_ROLES = {"admin", "hr", "fin", "mgr", "wh", "operations_director", "regional_manager", "warehouse_manager", "team_leader", "ceo", "chair"}
ASSESSMENT_ROLES = {"admin", "hr", "mgr", "wh", "operations_director", "regional_manager", "warehouse_manager", "team_leader"}
RESTRICTION_REQUEST_ROLES = {"admin", "hr", "operations_director", "regional_manager", "warehouse_manager"}
REVIEW_ROLES = {"admin", "hr"}
DOCUMENT_READ_ROLES = {"admin", "hr", "fin", "mgr", "wh", "operations_director", "regional_manager", "warehouse_manager", "ceo", "chair"}
DOCUMENT_UPLOAD_ROLES = {"admin", "hr", "fin"}
FINANCIAL_ROLES = {"admin", "fin", "ceo", "chair"}
ENTITY_TYPES = {"customer", "supplier", "employee"}
CUSTOMER_DIMENSIONS = {"profitability", "payment_timeliness", "sla_delivery", "cooperation", "growth_potential"}
SUPPLIER_DIMENSIONS = {"staffing_reliability", "productivity", "quality", "compliance", "settlement_accuracy"}
EMPLOYEE_DIMENSIONS = {"efficiency", "quality", "attendance", "safety", "teamwork"}
RESTRICTION_REASONS = {
    "customer": {"payment_default", "contract_breach", "repeated_sla_failure", "fraud", "other"},
    "supplier": {"license_expiry", "insurance_expiry", "quality_repeated", "staffing_failure", "fraud", "safety", "data_protection", "other"},
    "employee": {"identity_fraud", "repeated_no_show", "quality_repeated", "safety", "document_expiry", "policy_breach", "other"},
}
DOCUMENT_CATEGORIES = {"aueg_permit", "insurance", "company_register", "safety", "gdpr", "liability_waiver", "contract", "other"}
ALLOWED_MIME = {
    "application/pdf",
    "image/jpeg",
    "image/png",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}


class EvaluationIn(BaseModel):
    entity_type: Literal["customer", "supplier", "employee"]
    entity_id: int = Field(..., gt=0)
    period: str = Field(..., min_length=7, max_length=7)
    criteria: dict[str, float]
    recommendation: Literal["renew", "expand", "improve", "review", "recognize", "coach"]
    comments: str = Field(..., min_length=5, max_length=5000)
    evidence_reference: Optional[str] = Field(None, max_length=500)


class RestrictionIn(BaseModel):
    entity_type: Literal["customer", "supplier", "employee"]
    entity_id: int = Field(..., gt=0)
    reason_code: str = Field(..., max_length=32)
    reason: str = Field(..., min_length=20, max_length=5000)
    evidence_reference: str = Field(..., min_length=5, max_length=500)
    effective_from: date
    expires_on: date


class RestrictionDecisionIn(BaseModel):
    status: Literal["active", "rejected"]
    review_note: str = Field(..., min_length=5, max_length=2000)


class RestrictionClearIn(BaseModel):
    reason: str = Field(..., min_length=5, max_length=2000)


class CustomerContractTermsIn(BaseModel):
    co_reference: Optional[str] = Field(None, max_length=120)
    sla_target: Optional[str] = Field(None, max_length=500)
    sla_measurement: Optional[str] = Field(None, max_length=500)
    service_window: Optional[str] = Field(None, max_length=300)
    penalty_terms: Optional[str] = Field(None, max_length=1000)
    operating_notes: Optional[str] = Field(None, max_length=5000)


class CustomerWarehouseProfileIn(BaseModel):
    area_sqm: Optional[float] = Field(None, ge=0, le=10000000)
    dock_doors: Optional[int] = Field(None, ge=0, le=10000)
    daily_order_capacity: Optional[int] = Field(None, ge=0, le=100000000)
    active_workers: Optional[int] = Field(None, ge=0, le=100000)
    scale_notes: Optional[str] = Field(None, max_length=1000)


class DocumentVerificationIn(BaseModel):
    status: Literal["verified", "rejected"]
    note: str = Field(..., min_length=3, max_length=2000)


def _parse_period(period: str) -> tuple[date, date]:
    try:
        start = date.fromisoformat(period + "-01")
    except (ValueError, TypeError):
        raise HTTPException(400, "月份必须使用 YYYY-MM 格式")
    end = date(start.year + (1 if start.month == 12 else 0), 1 if start.month == 12 else start.month + 1, 1)
    return start, end


def _actor(user: User) -> str:
    return user.display_name or user.username


def _require_roles(user: User, roles: set[str]) -> None:
    if user.role not in roles:
        raise HTTPException(403, "Forbidden")


def _visible_customer_ids(db: Session, user: User) -> list[int]:
    visible = effective_warehouse_codes(db, user)
    stmt = select(Customer.id)
    if visible is not None:
        stmt = stmt.where(Customer.id.in_(select(CustomerWarehouseLink.customer_id).where(
            CustomerWarehouseLink.warehouse_code.in_(sorted(visible) or [""])
        )))
    return list(db.scalars(stmt.order_by(Customer.name)).all())


def _visible_supplier_ids(db: Session, user: User) -> list[int]:
    bound_supplier = getattr(user, "bound_supplier_id", None)
    if bound_supplier:
        return [bound_supplier]
    visible = effective_warehouse_codes(db, user)
    stmt = select(Supplier.id)
    if visible is not None or getattr(user, "bound_biz_line", None):
        employee_query = select(Employee.supplier_id).where(Employee.supplier_id.is_not(None))
        if visible is not None:
            employee_query = employee_query.where(Employee.primary_warehouse.in_(sorted(visible) or [""]))
        biz_line = getattr(user, "bound_biz_line", None)
        if biz_line:
            employee_query = employee_query.where(Employee.biz_line == biz_line)
        stmt = stmt.where(Supplier.id.in_(employee_query.distinct()))
    return list(db.scalars(stmt.order_by(Supplier.name)).all())


def _visible_employee_ids(db: Session, user: User) -> list[int]:
    return list(db.scalars(scoped_employees(select(Employee.id), user).order_by(Employee.name)).all())


def _visible_ids(db: Session, user: User, entity_type: str) -> list[int]:
    if entity_type == "customer":
        return _visible_customer_ids(db, user)
    if entity_type == "supplier":
        return _visible_supplier_ids(db, user)
    if entity_type == "employee":
        return _visible_employee_ids(db, user)
    raise HTTPException(400, "未知对象类型")


def _require_visible_entity(db: Session, user: User, entity_type: str, entity_id: int):
    if entity_type not in ENTITY_TYPES or entity_id not in set(_visible_ids(db, user, entity_type)):
        raise HTTPException(404, "对象不存在或超出当前范围")
    model = {"customer": Customer, "supplier": Supplier, "employee": Employee}[entity_type]
    return db.get(model, entity_id)


def _latest_evaluation(db: Session, entity_type: str, entity_id: int, period: str) -> Optional[dict]:
    row = db.scalar(select(EntityEvaluation).where(
        EntityEvaluation.entity_type == entity_type,
        EntityEvaluation.entity_id == entity_id,
        EntityEvaluation.period == period,
    ).order_by(EntityEvaluation.created_at.desc(), EntityEvaluation.id.desc()).limit(1))
    if row is None:
        return None
    return {"id": row.id, "score": row.total_score, "criteria": json.loads(row.criteria_json),
            "recommendation": row.recommendation, "comments": row.comments,
            "evidence_reference": row.evidence_reference, "reviewer": row.reviewer_name,
            "created_at": row.created_at.isoformat() if row.created_at else None}


def _restriction_summary(db: Session, entity_type: str, entity_id: int) -> Optional[dict]:
    rows = db.scalars(select(EntityRestriction).where(
        EntityRestriction.entity_type == entity_type,
        EntityRestriction.entity_id == entity_id,
        EntityRestriction.status.in_(["pending", "active"]),
    ).order_by(EntityRestriction.created_at.desc())).all()
    today = business_date()
    for row in rows:
        status = "expired" if row.status == "active" and row.expires_on < today else row.status
        if row.status == "active" and row.effective_from > today:
            status = "scheduled"
        if status != "expired":
            return {"id": row.id, "status": status, "reason_code": row.reason_code,
                    "reason": row.reason, "effective_from": row.effective_from.isoformat(),
                    "expires_on": row.expires_on.isoformat()}
    return None


def _partner_documents(db: Session, entity_type: str, entity_id: int) -> dict:
    rows = db.scalars(select(PartnerComplianceDocument).where(
        PartnerComplianceDocument.entity_type == entity_type,
        PartnerComplianceDocument.entity_id == entity_id,
        PartnerComplianceDocument.archived_at.is_(None),
    )).all()
    today = business_date()
    expired = sum(1 for row in rows if row.valid_until and row.valid_until < today)
    pending = sum(1 for row in rows if row.verification_status == "pending")
    return {"count": len(rows), "expired": expired, "pending_review": pending}


def _customer_metrics(db: Session, customer: Customer, period: str, visible_warehouses: set[str], include_financial: bool) -> dict:
    start, end = _parse_period(period)
    links = db.scalars(select(CustomerWarehouseLink).where(
        CustomerWarehouseLink.customer_id == customer.id,
        CustomerWarehouseLink.warehouse_code.in_(sorted(visible_warehouses) or [""]),
    )).all()
    codes = [row.warehouse_code for row in links]
    warehouses = db.scalars(select(Warehouse).where(Warehouse.code.in_(codes or [""]))).all()
    profiles = {row.warehouse_code: row for row in db.scalars(select(CustomerWarehouseProfile).where(
        CustomerWarehouseProfile.customer_id == customer.id,
        CustomerWarehouseProfile.warehouse_code.in_(codes or [""]),
    )).all()}
    contract_ids_visible = select(WorkPackage.customer_contract_id).where(
        WorkPackage.customer_id == customer.id,
        WorkPackage.warehouse_code.in_(codes or [""]),
    ).distinct()
    contracts = db.scalars(select(CustomerContract).where(
        CustomerContract.customer_id == customer.id,
        CustomerContract.id.in_(contract_ids_visible),
    ).order_by(CustomerContract.effective_from.desc())).all()
    contract_ids = [row.id for row in contracts]
    terms = {row.customer_contract_id: row for row in db.scalars(select(CustomerContractTerms).where(
        CustomerContractTerms.customer_contract_id.in_(contract_ids or [-1])
    )).all()}
    packages = db.scalars(select(WorkPackage).where(
        WorkPackage.customer_id == customer.id,
        WorkPackage.warehouse_code.in_(codes or [""]),
    )).all()
    package_ids = [row.id for row in packages]
    rates = []
    if include_financial:
        rate_rows = db.scalars(select(WorkPackageRate).where(
            WorkPackageRate.work_package_id.in_(package_ids or [-1]),
            WorkPackageRate.status == "active",
            WorkPackageRate.effective_from < end,
            or_(WorkPackageRate.effective_until.is_(None), WorkPackageRate.effective_until >= start),
        )).all()
        rates = [{"package_id": row.work_package_id, "kind": row.rate_kind, "basis": row.rate_basis,
                  "unit": row.unit_code, "amount": float(row.rate_amount), "currency": row.currency}
                 for row in rate_rows]

    invoice_rows = db.scalars(select(Invoice).where(
        Invoice.customer_id == customer.id,
        Invoice.status.in_(["issued", "paid"]),
        or_(
            (Invoice.issue_date >= start) & (Invoice.issue_date < end),
            (Invoice.issue_date.is_(None)) & (Invoice.period_from < end) & (Invoice.period_to >= start),
        ),
    )).all() if include_financial else []
    due_rows = [row for row in invoice_rows if row.due_date and row.status == "paid" and row.paid_at]
    on_time = sum(1 for row in due_rows if row.paid_at <= row.due_date)
    quality_issues = db.scalar(select(func.count(QualityEvent.id)).where(
        QualityEvent.client == customer.name, QualityEvent.event_date >= start, QualityEvent.event_date < end,
        QualityEvent.warehouse_code.in_(codes or [""]),
    )) or 0
    shared_sites = db.scalar(select(func.count(func.distinct(CustomerWarehouseLink.warehouse_code))).where(
        CustomerWarehouseLink.warehouse_code.in_(codes or [""]),
        CustomerWarehouseLink.customer_id != customer.id,
    )) or 0
    profit = None
    profit_note = "共享仓库按甲方维度无法归因，需先在合同/工作包层分账。"
    if codes and shared_sites == 0:
        settlements = db.scalars(select(ProjectSettlement).where(
            ProjectSettlement.warehouse_code.in_(codes),
            ProjectSettlement.period == period,
            ProjectSettlement.status.in_(["confirmed", "paid"]),
        )).all()
        if settlements:
            profit = round(sum(float(row.gross_profit or 0) for row in settlements), 2)
            profit_note = "仅汇总本期单一甲方绑定仓的已确认项目结算毛利。"
    return {
        "warehouses": [{
            "code": row.code, "name": row.name, "address": row.address, "zone": row.zone,
            "profile": {
                "area_sqm": profiles[row.code].area_sqm if row.code in profiles else None,
                "dock_doors": profiles[row.code].dock_doors if row.code in profiles else None,
                "daily_order_capacity": profiles[row.code].daily_order_capacity if row.code in profiles else None,
                "active_workers": profiles[row.code].active_workers if row.code in profiles else None,
                "scale_notes": profiles[row.code].scale_notes if row.code in profiles else None,
            }
        } for row in warehouses],
        "contracts": [{
            "id": row.id, "contract_no": row.contract_no, "title": row.title,
            "delivery_model": row.delivery_model, "status": row.status,
            "effective_from": row.effective_from.isoformat(),
            "effective_until": row.effective_until.isoformat() if row.effective_until else None,
            "settlement_cycle": row.settlement_cycle, "payment_terms_days": row.payment_terms_days,
            "co_reference": terms[row.id].co_reference if row.id in terms else None,
            "sla_target": terms[row.id].sla_target if row.id in terms else None,
            "sla_measurement": terms[row.id].sla_measurement if row.id in terms else None,
            "service_window": terms[row.id].service_window if row.id in terms else None,
            "penalty_terms": terms[row.id].penalty_terms if row.id in terms else None,
            "operating_notes": terms[row.id].operating_notes if row.id in terms else None,
            "rates": [rate for rate in rates if rate["package_id"] in {p.id for p in packages if p.customer_contract_id == row.id}],
        } for row in contracts],
        "invoice_count": len(invoice_rows),
        "invoiced_gross": round(sum(float(row.gross or 0) for row in invoice_rows), 2),
        "paid_gross": round(sum(float(row.paid_amount or 0) for row in invoice_rows), 2),
        "payment_timeliness_pct": round(on_time / len(due_rows) * 100, 1) if due_rows else None,
        "payment_sample_count": len(due_rows),
        "sla_quality_issues": int(quality_issues),
        "profit_eur": profit,
        "profit_attribution_note": profit_note,
    }


def _supplier_metrics(
    db: Session,
    supplier: Supplier,
    period: str,
    visible_warehouses: Optional[set[str]],
    biz_line: Optional[str],
    include_settlement_financials: bool,
) -> dict:
    start, end = _parse_period(period)
    employee_stmt = select(Employee.id).where(Employee.supplier_id == supplier.id)
    if visible_warehouses is not None:
        employee_stmt = employee_stmt.where(Employee.primary_warehouse.in_(sorted(visible_warehouses) or [""]))
    if biz_line:
        employee_stmt = employee_stmt.where(Employee.biz_line == biz_line)
    employees = db.scalars(employee_stmt).all()

    timesheet_stmt = select(func.coalesce(func.sum(Timesheet.hours), 0.0)).where(
        Timesheet.employee_id.in_(employees or [-1]),
        Timesheet.approval_status == "booked",
        Timesheet.work_date >= start, Timesheet.work_date < end,
    )
    if visible_warehouses is not None:
        timesheet_stmt = timesheet_stmt.where(Timesheet.warehouse_code.in_(sorted(visible_warehouses) or [""]))
    if biz_line:
        timesheet_stmt = timesheet_stmt.where(Timesheet.biz_line == biz_line)
    hours = db.scalar(timesheet_stmt) or 0

    ops_stmt = select(
        func.coalesce(func.sum(OperationLog.qty), 0.0),
        func.coalesce(func.sum(OperationLog.hours), 0.0),
    ).where(
        OperationLog.work_date >= start, OperationLog.work_date < end,
        OperationLog.status.in_(["confirmed", "approved", "booked"]),
        OperationLog.employee_id.in_(employees or [-1]),
    )
    if visible_warehouses is not None:
        ops_stmt = ops_stmt.where(OperationLog.warehouse_code.in_(sorted(visible_warehouses) or [""]))
    if biz_line:
        ops_stmt = ops_stmt.join(Employee, Employee.id == OperationLog.employee_id).where(Employee.biz_line == biz_line)
    ops = db.execute(ops_stmt).one()

    issues_stmt = select(func.count(QualityEvent.id)).where(
        QualityEvent.employee_id.in_(employees or [-1]),
        QualityEvent.event_date >= start, QualityEvent.event_date < end,
    )
    if visible_warehouses is not None:
        issues_stmt = issues_stmt.where(QualityEvent.warehouse_code.in_(sorted(visible_warehouses) or [""]))
    if biz_line:
        issues_stmt = issues_stmt.join(Employee, Employee.id == QualityEvent.employee_id).where(Employee.biz_line == biz_line)
    issues = db.scalar(issues_stmt) or 0

    settlements = []
    if include_settlement_financials:
        settlements = db.scalars(select(SupplierSettlement).where(
            SupplierSettlement.supplier_id == supplier.id, SupplierSettlement.period == period,
            *(([SupplierSettlement.biz_line == biz_line]) if biz_line else []),
        )).all()
    paid = [row for row in settlements if row.paid_at]
    documents = _partner_documents(db, "supplier", supplier.id)
    return {
        "employee_count": len(employees),
        "approved_hours": round(float(hours), 2),
        "confirmed_units": round(float(ops[0] or 0), 2),
        "operation_hours": round(float(ops[1] or 0), 2),
        "units_per_hour": round(float(ops[0]) / float(ops[1]), 2) if ops[1] else None,
        "quality_issues": int(issues),
        "settlement_count": len(settlements),
        "paid_settlement_rate_pct": round(len(paid) / len(settlements) * 100, 1) if settlements else None,
        "compliance_documents": documents,
    }

def _employee_metrics(
    db: Session,
    employee: Employee,
    period: str,
    visible_warehouses: Optional[set[str]],
    biz_line: Optional[str],
) -> dict:
    start, end = _parse_period(period)
    timesheet_stmt = select(func.coalesce(func.sum(Timesheet.hours), 0.0)).where(
        Timesheet.employee_id == employee.id, Timesheet.approval_status == "booked",
        Timesheet.work_date >= start, Timesheet.work_date < end,
    )
    ops_stmt = select(
        func.coalesce(func.sum(OperationLog.qty), 0.0),
        func.coalesce(func.sum(OperationLog.hours), 0.0),
    ).where(
        OperationLog.employee_id == employee.id,
        OperationLog.status.in_(["confirmed", "approved", "booked"]),
        OperationLog.work_date >= start, OperationLog.work_date < end,
    )
    issues_stmt = select(func.count(QualityEvent.id)).where(
        QualityEvent.employee_id == employee.id, QualityEvent.event_date >= start, QualityEvent.event_date < end
    )
    if visible_warehouses is not None:
        codes = sorted(visible_warehouses) or [""]
        timesheet_stmt = timesheet_stmt.where(Timesheet.warehouse_code.in_(codes))
        ops_stmt = ops_stmt.where(OperationLog.warehouse_code.in_(codes))
        issues_stmt = issues_stmt.where(QualityEvent.warehouse_code.in_(codes))
    if biz_line:
        timesheet_stmt = timesheet_stmt.where(Timesheet.biz_line == biz_line)
        ops_stmt = ops_stmt.join(Employee, Employee.id == OperationLog.employee_id).where(Employee.biz_line == biz_line)
        issues_stmt = issues_stmt.join(Employee, Employee.id == QualityEvent.employee_id).where(Employee.biz_line == biz_line)
    hours = db.scalar(timesheet_stmt) or 0
    units, op_hours = db.execute(ops_stmt).one()
    issues = db.scalar(issues_stmt) or 0
    return {
        "approved_hours": round(float(hours), 2),
        "confirmed_units": round(float(units or 0), 2),
        "operation_hours": round(float(op_hours or 0), 2),
        "units_per_hour": round(float(units or 0) / float(op_hours), 2) if op_hours else None,
        "quality_issues": int(issues), "warehouse": employee.primary_warehouse,
        "biz_line": employee.biz_line, "source_type": employee.source_type,
    }

@router.get("/scorecards")
def list_relationship_scorecards(
    entity_type: Literal["customer", "supplier", "employee"] = Query(...),
    period: str = Query(..., min_length=7, max_length=7),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_roles(user, READ_ROLES)
    from backend.services.access import require_permission
    require_permission(user, "relationship.scorecard.read")
    _parse_period(period)
    visible_ids = _visible_ids(db, user, entity_type)
    entities = []
    visible_warehouses = effective_warehouse_codes(db, user)
    financial = (
        user.role in FINANCIAL_ROLES and visible_warehouses is None
        and not getattr(user, "bound_biz_line", None)
        and not getattr(user, "bound_supplier_id", None)
    )
    for entity_id in visible_ids[:250]:
        if entity_type == "customer":
            entity = db.get(Customer, entity_id)
            metrics = _customer_metrics(db, entity, period, visible_warehouses if visible_warehouses is not None else set(
                db.scalars(select(CustomerWarehouseLink.warehouse_code).where(CustomerWarehouseLink.customer_id == entity_id)).all()
            ), financial)
            profile = {"name": entity.name, "address": entity.address, "country": entity.country,
                       "vat_id": entity.vat_id, "contact": entity.contact, "email": entity.email, "phone": entity.phone,
                       "legal_form": entity.legal_form, "company_number": entity.company_number}
            if not financial:
                for key in ("invoiced_gross", "paid_gross", "profit_eur", "payment_timeliness_pct"):
                    metrics[key] = None
        elif entity_type == "supplier":
            entity = db.get(Supplier, entity_id)
            include_supplier_financials = (
                user.role in FINANCIAL_ROLES and visible_warehouses is None
                and not getattr(user, "bound_biz_line", None)
            )
            metrics = _supplier_metrics(
                db, entity, period, visible_warehouses,
                getattr(user, "bound_biz_line", None), include_supplier_financials,
            )
            profile = {"name": entity.name, "code": entity.code, "contact": entity.contact_person,
                       "phone": entity.phone, "email": entity.email, "biz_line": entity.biz_line,
                       "contract_no": entity.contract_no, "contract_start": entity.contract_start.isoformat() if entity.contract_start else None,
                       "contract_end": entity.contract_end.isoformat() if entity.contract_end else None,
                       "settlement_cycle": entity.settlement_cycle, "status": entity.status}
            if user.role not in FINANCIAL_ROLES or visible_warehouses is not None or getattr(user, "bound_biz_line", None):
                metrics["paid_settlement_rate_pct"] = None
        else:
            entity = db.get(Employee, entity_id)
            metrics = _employee_metrics(
                db, entity, period, visible_warehouses, getattr(user, "bound_biz_line", None)
            )
            profile = {"name": entity.name, "emp_no": entity.emp_no, "position": entity.position,
                       "grade": entity.grade, "department": entity.department}
        entities.append({
            "entity_type": entity_type, "entity_id": entity_id, "profile": profile, "metrics": metrics,
            "evaluation": _latest_evaluation(db, entity_type, entity_id, period),
            "restriction": _restriction_summary(db, entity_type, entity_id)
                if entity_type != "employee" or user.role in {"admin", "hr"} else None,
        })
    return {"period": period, "items": entities, "dimensions": {
        "customer": sorted(CUSTOMER_DIMENSIONS), "supplier": sorted(SUPPLIER_DIMENSIONS),
        "employee": sorted(EMPLOYEE_DIMENSIONS),
    }}


@router.post("/evaluations", status_code=201)
def create_entity_evaluation(
    body: EvaluationIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_roles(user, ASSESSMENT_ROLES)
    from backend.services.access import require_permission
    require_permission(user, "relationship.scorecard.write")
    _require_visible_entity(db, user, body.entity_type, body.entity_id)
    _parse_period(body.period)
    dimensions = {"customer": CUSTOMER_DIMENSIONS, "supplier": SUPPLIER_DIMENSIONS, "employee": EMPLOYEE_DIMENSIONS}[body.entity_type]
    if set(body.criteria) != dimensions or any(not isinstance(value, (float, int)) or not 0 <= value <= 100 for value in body.criteria.values()):
        raise HTTPException(400, "评分需完整填写对应维度，每项为 0 至 100 分")
    score = round(sum(float(value) for value in body.criteria.values()) / len(dimensions), 1)
    row = EntityEvaluation(
        entity_type=body.entity_type, entity_id=body.entity_id, period=body.period,
        criteria_json=json.dumps({key: float(value) for key, value in body.criteria.items()}, ensure_ascii=False),
        total_score=score, recommendation=body.recommendation,
        comments=body.comments.strip(), evidence_reference=body.evidence_reference,
        reviewer_user_id=user.id, reviewer_name=_actor(user),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return {"id": row.id, "total_score": row.total_score, "period": row.period, "created_at": row.created_at.isoformat()}


@router.get("/restrictions")
def list_entity_restrictions(
    entity_type: Optional[Literal["customer", "supplier", "employee"]] = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_roles(user, READ_ROLES)
    from backend.services.access import require_permission
    require_permission(user, "relationship.restriction.read")
    types = [entity_type] if entity_type else ["customer", "supplier", "employee"]
    visible = {kind: set(_visible_ids(db, user, kind)) for kind in types}
    stmt = select(EntityRestriction).where(EntityRestriction.entity_type.in_(types))
    rows = db.scalars(stmt.order_by(EntityRestriction.created_at.desc()).limit(500)).all()
    result = []
    for row in rows:
        if row.entity_id not in visible.get(row.entity_type, set()):
            continue
        if row.entity_type == "employee" and user.role not in {"admin", "hr"}:
            continue
        today = business_date()
        status = "expired" if row.status == "active" and row.expires_on < today else row.status
        if row.status == "active" and row.effective_from > today:
            status = "scheduled"
        result.append({"id": row.id, "entity_type": row.entity_type, "entity_id": row.entity_id,
                       "reason_code": row.reason_code, "reason": row.reason, "evidence_reference": row.evidence_reference,
                       "effective_from": row.effective_from.isoformat(), "expires_on": row.expires_on.isoformat(),
                       "status": status, "requested_by": row.requested_by, "reviewed_by": row.reviewed_by,
                       "review_note": row.review_note, "created_at": row.created_at.isoformat()})
    return result


@router.post("/restrictions", status_code=201)
def request_entity_restriction(
    body: RestrictionIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_roles(user, RESTRICTION_REQUEST_ROLES)
    from backend.services.access import require_permission
    require_permission(user, "relationship.restriction.write")
    _require_visible_entity(db, user, body.entity_type, body.entity_id)
    today = business_date()
    if body.reason_code not in RESTRICTION_REASONS[body.entity_type]:
        raise HTTPException(400, "限制原因不在该对象类型的规则范围内")
    if body.effective_from < today or (body.effective_from - today).days > 90:
        raise HTTPException(400, "生效日不能早于今天或晚于 90 天")
    if body.expires_on <= body.effective_from or (body.expires_on - body.effective_from).days > 365:
        raise HTTPException(400, "限制记录必须有明确失效日期，且最长 365 天")
    duplicate = db.scalar(select(EntityRestriction.id).where(
        EntityRestriction.entity_type == body.entity_type,
        EntityRestriction.entity_id == body.entity_id,
        EntityRestriction.status.in_(["pending", "active"]),
        EntityRestriction.expires_on >= today,
    ))
    if duplicate:
        raise HTTPException(409, "该对象已有待复核或有效限制记录")
    row = EntityRestriction(
        entity_type=body.entity_type, entity_id=body.entity_id,
        reason_code=body.reason_code, reason=body.reason.strip(),
        evidence_reference=body.evidence_reference.strip(),
        effective_from=body.effective_from, expires_on=body.expires_on,
        status="pending", requested_by_user_id=user.id, requested_by=_actor(user),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return {"id": row.id, "status": row.status, "expires_on": row.expires_on.isoformat()}


@router.post("/restrictions/{restriction_id}/decision")
def decide_entity_restriction(
    restriction_id: int,
    body: RestrictionDecisionIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_roles(user, REVIEW_ROLES)
    from backend.services.access import require_permission
    require_permission(user, "relationship.restriction.review")
    row = db.get(EntityRestriction, restriction_id)
    if row is None:
        raise HTTPException(404, "限制记录不存在")
    if row.status != "pending":
        raise HTTPException(409, "只有待复核记录可处理")
    if row.requested_by_user_id == user.id:
        raise HTTPException(403, "申请人不能复核自己的限制记录")
    row.status = body.status
    row.reviewed_by_user_id = user.id
    row.reviewed_by = _actor(user)
    row.reviewed_at = datetime.utcnow()
    row.review_note = body.review_note.strip()
    db.commit()
    return {"ok": True, "status": row.status}


@router.post("/restrictions/{restriction_id}/clear")
def clear_entity_restriction(
    restriction_id: int,
    body: RestrictionClearIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_roles(user, REVIEW_ROLES)
    from backend.services.access import require_permission
    require_permission(user, "relationship.restriction.review")
    row = db.get(EntityRestriction, restriction_id)
    if row is None:
        raise HTTPException(404, "限制记录不存在")
    if row.status != "active":
        raise HTTPException(409, "只有生效中的限制记录可解除")
    row.status = "cleared"
    row.cleared_by_user_id = user.id
    row.cleared_by = _actor(user)
    row.cleared_at = datetime.utcnow()
    row.clear_reason = body.reason.strip()
    db.commit()
    return {"ok": True, "status": row.status}


@router.put("/customers/{customer_id}/sites/{warehouse_code}")
def save_customer_warehouse_profile(
    customer_id: int,
    warehouse_code: str,
    body: CustomerWarehouseProfileIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_roles(user, {"admin", "hr", "fin", "mgr", "wh", "operations_director", "regional_manager", "warehouse_manager"})
    from backend.services.access import require_permission
    require_permission(user, "relationship.scorecard.write")
    _require_visible_entity(db, user, "customer", customer_id)
    code = warehouse_code.strip().upper()
    if not db.scalar(select(CustomerWarehouseLink.id).where(
        CustomerWarehouseLink.customer_id == customer_id, CustomerWarehouseLink.warehouse_code == code
    )):
        raise HTTPException(404, "甲方尚未绑定该仓库")
    if code not in set(_visible_warehouse_codes(db, user)):
        raise HTTPException(403, "仓库超出当前账号范围")
    row = db.scalar(select(CustomerWarehouseProfile).where(
        CustomerWarehouseProfile.customer_id == customer_id, CustomerWarehouseProfile.warehouse_code == code
    ))
    values = body.model_dump() if hasattr(body, "model_dump") else body.dict()
    if row is None:
        row = CustomerWarehouseProfile(customer_id=customer_id, warehouse_code=code, updated_by=_actor(user), **values)
        db.add(row)
    else:
        for key, value in values.items():
            setattr(row, key, value)
        row.updated_by = _actor(user)
    db.commit()
    return {"ok": True, "warehouse_code": code}


def _visible_warehouse_codes(db: Session, user: User) -> list[str]:
    visible = effective_warehouse_codes(db, user)
    return sorted(visible) if visible is not None else db.scalars(select(Warehouse.code)).all()


@router.put("/contracts/{contract_id}/terms")
def save_customer_contract_terms(
    contract_id: int,
    body: CustomerContractTermsIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_roles(user, {"admin", "hr", "fin", "mgr", "operations_director", "regional_manager"})
    from backend.services.access import require_permission
    require_permission(user, "relationship.scorecard.write")
    contract = db.get(CustomerContract, contract_id)
    if contract is None:
        raise HTTPException(404, "客户合同不存在")
    _require_visible_entity(db, user, "customer", contract.customer_id)
    row = db.scalar(select(CustomerContractTerms).where(CustomerContractTerms.customer_contract_id == contract_id))
    values = body.model_dump() if hasattr(body, "model_dump") else body.dict()
    if row is None:
        row = CustomerContractTerms(customer_contract_id=contract_id, updated_by=_actor(user), **values)
        db.add(row)
    else:
        for key, value in values.items():
            setattr(row, key, value)
        row.updated_by = _actor(user)
    db.commit()
    return {"ok": True, "contract_id": contract_id}


def _document_scope(db: Session, user: User, entity_type: str, entity_id: int, write: bool = False):
    if entity_type not in {"customer", "supplier"}:
        raise HTTPException(400, "合规文件仅适用于客户或供应商")
    if write and user.role == "sup":
        if entity_type != "supplier" or getattr(user, "bound_supplier_id", None) != entity_id:
            raise HTTPException(403, "只能提交本供应商材料")
        if not db.get(Supplier, entity_id):
            raise HTTPException(404, "供应商不存在")
        return
    if user.role == "sup":
        if entity_type != "supplier" or getattr(user, "bound_supplier_id", None) != entity_id:
            raise HTTPException(403, "只能查看本供应商材料")
        return
    _require_visible_entity(db, user, entity_type, entity_id)


def _document_payload(db: Session, row: PartnerComplianceDocument) -> dict:
    blob = db.get(FileBlob, row.file_id)
    today = business_date()
    expired = bool(row.valid_until and row.valid_until < today)
    return {"id": row.id, "entity_type": row.entity_type, "entity_id": row.entity_id,
            "category": row.category, "title": row.title, "filename": blob.filename if blob else "文件不可用",
            "size": blob.size if blob else 0, "valid_until": row.valid_until.isoformat() if row.valid_until else None,
            "expired": expired, "verification_status": row.verification_status,
            "verified_by": row.verified_by, "verification_note": row.verification_note,
            "uploaded_by": row.uploaded_by, "created_at": row.created_at.isoformat(),
            "download_url": f"/api/v1/relationships/documents/{row.id}/download"}


@router.get("/documents")
def list_partner_documents(
    entity_type: Literal["customer", "supplier"] = Query(...),
    entity_id: int = Query(..., gt=0),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_roles(user, DOCUMENT_READ_ROLES | {"sup"})
    from backend.services.access import require_permission
    require_permission(user, "relationship.documents.read")
    _document_scope(db, user, entity_type, entity_id)
    rows = db.scalars(select(PartnerComplianceDocument).where(
        PartnerComplianceDocument.entity_type == entity_type,
        PartnerComplianceDocument.entity_id == entity_id,
        PartnerComplianceDocument.archived_at.is_(None),
    ).order_by(PartnerComplianceDocument.created_at.desc()).limit(100)).all()
    return [_document_payload(db, row) for row in rows]


@router.post("/documents", status_code=201)
async def upload_partner_document(
    entity_type: Literal["customer", "supplier"] = Form(...),
    entity_id: int = Form(...),
    category: str = Form(...),
    title: str = Form(..., min_length=2, max_length=180),
    valid_until: Optional[date] = Form(None),
    file: UploadFile = File(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_roles(user, DOCUMENT_UPLOAD_ROLES | {"sup"})
    from backend.services.access import require_permission
    require_permission(user, "relationship.documents.write")
    _document_scope(db, user, entity_type, entity_id, write=True)
    if category not in DOCUMENT_CATEGORIES:
        raise HTTPException(400, "未知材料分类")
    content_type = (file.content_type or "").lower()
    if content_type not in ALLOWED_MIME:
        raise HTTPException(400, "仅支持 PDF、JPG、PNG、DOCX 或 XLSX 文件")
    data = await file.read(20 * 1024 * 1024 + 1)
    if not data or len(data) > 20 * 1024 * 1024:
        raise HTTPException(413, "材料文件必须在 1 字节到 20 MB 之间")
    stored_name = normalize_upload_filename(file.filename or "document")
    blob = store_bytes(db, data, stored_name, content_type, _actor(user), max_bytes=20 * 1024 * 1024)
    row = PartnerComplianceDocument(
        entity_type=entity_type, entity_id=entity_id, category=category, title=title.strip(),
        file_id=blob.id, valid_until=valid_until, verification_status="pending",
        uploaded_by_user_id=user.id, uploaded_by=_actor(user),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return _document_payload(db, row)


@router.get("/documents/{document_id}/download")
def download_partner_document(
    document_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_roles(user, DOCUMENT_READ_ROLES | {"sup"})
    from backend.services.access import require_permission
    require_permission(user, "relationship.documents.read")
    row = db.get(PartnerComplianceDocument, document_id)
    if row is None or row.archived_at is not None:
        raise HTTPException(404, "材料不存在")
    _document_scope(db, user, row.entity_type, row.entity_id)
    blob = db.get(FileBlob, row.file_id)
    if blob is None:
        raise HTTPException(404, "文件内容不存在")
    from urllib.parse import quote
    safe_name = quote(os.path.basename(blob.filename).replace('"', "").replace(chr(92), "_"))
    return Response(content=read_bytes(blob), media_type=blob.content_type,
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{safe_name}",
                             "X-Content-Type-Options": "nosniff"})


@router.post("/documents/{document_id}/verification")
def verify_partner_document(
    document_id: int,
    body: DocumentVerificationIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_roles(user, {"admin", "hr", "fin"})
    from backend.services.access import require_permission
    require_permission(user, "relationship.documents.verify")
    row = db.get(PartnerComplianceDocument, document_id)
    if row is None or row.archived_at is not None:
        raise HTTPException(404, "材料不存在")
    row.verification_status = body.status
    row.verified_by = _actor(user)
    row.verified_at = datetime.utcnow()
    row.verification_note = body.note.strip()
    db.commit()
    return {"ok": True, "status": row.verification_status}


@router.post("/documents/{document_id}/archive")
def archive_partner_document(
    document_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_roles(user, {"admin", "hr"})
    from backend.services.access import require_permission
    require_permission(user, "relationship.documents.archive")
    row = db.get(PartnerComplianceDocument, document_id)
    if row is None or row.archived_at is not None:
        raise HTTPException(404, "材料不存在")
    row.archived_at = datetime.utcnow()
    row.archived_by = _actor(user)
    db.commit()
    return {"ok": True, "archived": True}


@router.get("/network")
def relationship_network(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """关系网: customers → contracts → warehouses ← suppliers / own staff, with head counts.
    People are aggregated per warehouse and supplier so the picture stays readable."""
    _require_roles(user, READ_ROLES)
    from backend.services.access import require_permission
    require_permission(user, "relationship.scorecard.read")
    visible = effective_warehouse_codes(db, user)
    nodes, edges = {}, []

    def node(key, kind, label, **extra):
        nodes.setdefault(key, {"id": key, "kind": kind, "label": label, **extra})

    for w in db.scalars(select(Warehouse)).all():
        if visible is None or w.code in visible:
            node(f"w:{w.code}", "warehouse", f"{w.code} · {w.name}", code=w.code)
    staff = db.execute(scoped_employees(select(Employee.primary_warehouse, Employee.source_type, Employee.supplier_id,
                                               func.count(Employee.id)).where(Employee.status == "active"), user)
                       .group_by(Employee.primary_warehouse, Employee.source_type, Employee.supplier_id)).all()
    suppliers = {s.id: s.name for s in db.scalars(select(Supplier)).all()}
    for wh, source, supplier_id, n in staff:
        if not wh or f"w:{wh}" not in nodes:
            continue
        if source == "supplier" and supplier_id:
            node(f"s:{supplier_id}", "supplier", suppliers.get(supplier_id, f"供应商 {supplier_id}"))
            edges.append({"from": f"s:{supplier_id}", "to": f"w:{wh}", "label": f"{n} 人", "weight": int(n)})
        else:
            nodes[f"w:{wh}"]["own_staff"] = nodes[f"w:{wh}"].get("own_staff", 0) + int(n)
    customers = {c.id: c.name for c in db.scalars(select(Customer)).all()}
    contracts = {c.id: c for c in db.scalars(select(CustomerContract).where(CustomerContract.status != "terminated")).all()}
    linked, seen = set(), set()  # (customer, warehouse) already connected; edges already drawn

    def edge(a, b, label):
        if (a, b) not in seen:
            seen.add((a, b))
            edges.append({"from": a, "to": b, "label": label, "weight": 1})

    for p in db.scalars(select(WorkPackage)).all():
        if f"w:{p.warehouse_code}" not in nodes:
            continue
        node(f"c:{p.customer_id}", "customer", customers.get(p.customer_id, f"客户 {p.customer_id}"))
        linked.add((p.customer_id, p.warehouse_code))
        contract = contracts.get(p.customer_contract_id)
        if contract:
            node(f"k:{contract.id}", "contract", contract.title or contract.contract_no, status=contract.status)
            edge(f"c:{p.customer_id}", f"k:{contract.id}", contract.contract_no)
            edge(f"k:{contract.id}", f"w:{p.warehouse_code}", p.name)
        else:
            edge(f"c:{p.customer_id}", f"w:{p.warehouse_code}", p.name)
    for link in db.scalars(select(CustomerWarehouseLink)).all():
        if f"w:{link.warehouse_code}" in nodes and (link.customer_id, link.warehouse_code) not in linked:
            node(f"c:{link.customer_id}", "customer", customers.get(link.customer_id, f"客户 {link.customer_id}"))
            edge(f"c:{link.customer_id}", f"w:{link.warehouse_code}", "服务仓库")
    return {"nodes": list(nodes.values()), "edges": edges}
