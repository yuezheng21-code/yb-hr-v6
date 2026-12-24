"""
渊博579 HR V7 — Settlements Router
/api/v1/settlements

Three sub-resources:
  /employee  — direct (own) employee monthly settlement
  /supplier  — supplier monthly settlement
  /project   — project gross profit analysis
"""
from __future__ import annotations
from datetime import datetime, date
from typing import Literal, Optional, Tuple
from fastapi import Response, APIRouter, Depends, HTTPException, Query, Body
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session
from sqlalchemy import select, func
from backend.database import get_db
from backend.models.settlement import EmployeeSettlement, SupplierSettlement, ProjectSettlement
from backend.models.timesheet import Timesheet
from backend.models.employee import Employee
from backend.models.supplier import Supplier
from backend.models.warehouse import Warehouse
from backend.models.container import ContainerRecord
from backend.models.user import User
from backend.schemas.settlement import EmployeeSettlementOut, SupplierSettlementOut, ProjectSettlementOut
from backend.middleware.auth import get_current_user
from backend.services.sequence import next_sequence_no, make_prefix
from backend.services import export_service
from backend.services import settings_store
from backend.services.access import business_date, require_global_roles, require_roles, warehouse_scope_query
from backend.services import pay_gate
from backend.services.verification_cases import (
    fully_confirmed_container_record_ids,
    timesheet_tripartite_verified_condition,
)

router = APIRouter(prefix="/api/v1/settlements", tags=["settlements"])


# ── Helper: parse period string to date range ─────────────────────────

def _period_range(period: str) -> Tuple[date, date]:
    """Return (date_from, date_to_exclusive) for a period string like '2026-03'."""
    try:
        date_from = date.fromisoformat(period + "-01")
        if date_from.isoformat()[:7] != period:
            raise ValueError
        year, month = date_from.year, date_from.month
        date_to = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    except (ValueError, OverflowError):
        raise HTTPException(400, "Invalid period. Expected YYYY-MM.")
    return date_from, date_to


def _col_eq(column, value):
    """Equality filter that also matches NULL group keys (GROUP BY treats NULLs as one group)."""
    return column.is_(None) if value is None else column == value


# ── Helper: sequence numbers ─────────────────────────────────────────

def _next_es_no(db: Session) -> str:
    return next_sequence_no(db, EmployeeSettlement, EmployeeSettlement.settle_no, make_prefix("ES"))

def _next_ss_no(db: Session) -> str:
    return next_sequence_no(db, SupplierSettlement, SupplierSettlement.settle_no, make_prefix("SS"))

def _next_ps_no(db: Session) -> str:
    return next_sequence_no(db, ProjectSettlement, ProjectSettlement.settle_no, make_prefix("PS"))


def _scoped_supplier_settlement(db: Session, settle_id: int, user: User) -> SupplierSettlement:
    if user.role == "sup":
        if not user.bound_supplier_id:
            raise HTTPException(404, "Settlement not found")
    else:
        require_roles(user, {"admin", "hr", "fin"})
    stmt = _scope_settlement_stmt(
        select(SupplierSettlement).where(SupplierSettlement.id == settle_id), SupplierSettlement, user
    )
    settlement = db.scalar(stmt)
    if settlement is None:
        raise HTTPException(404, "Settlement not found")
    return settlement


def _compute_costs(gross: float) -> dict:
    """Compute cost breakdown from gross pay using configured rates."""
    social = round(gross * settings_store.get("social_rate"), 2)
    vacation = round(gross * settings_store.get("vacation_rate"), 2)
    sick = round(gross * settings_store.get("sick_rate"), 2)
    mgmt = round(gross * settings_store.get("mgmt_overhead"), 2)
    total_cost = round(gross + social + vacation + sick + mgmt, 2)
    return {
        "social_cost": social,
        "vacation_cost": vacation,
        "sick_cost": sick,
        "mgmt_cost": mgmt,
        "total_cost": total_cost,
    }


def _scope_settlement_stmt(stmt, model, user: User):
    """Apply the caller's warehouse, business-line and supplier scope to settlement rows."""
    if user.role == "admin":
        return stmt

    bound_supplier_id = getattr(user, "bound_supplier_id", None)
    bound_biz_line = getattr(user, "bound_biz_line", None)
    warehouse_scoped = user.role in {"mgr", "wh"} or any(
        getattr(user, field, None)
        for field in ("bound_warehouse", "bound_biz_line", "bound_zone")
    )

    if warehouse_scoped:
        warehouse_codes = warehouse_scope_query(user)
        if hasattr(model, "warehouse_code"):
            stmt = stmt.where(model.warehouse_code.in_(warehouse_codes))
        elif hasattr(model, "employee_id"):
            stmt = stmt.where(
                model.employee_id.in_(
                    select(Employee.id).where(Employee.primary_warehouse.in_(warehouse_codes))
                )
            )
        else:
            return stmt.where(model.id == -1)

    if bound_biz_line:
        if hasattr(model, "biz_line"):
            stmt = stmt.where(model.biz_line == bound_biz_line)
        elif hasattr(model, "employee_id"):
            stmt = stmt.where(
                model.employee_id.in_(
                    select(Employee.id).where(Employee.biz_line == bound_biz_line)
                )
            )
        else:
            return stmt.where(model.id == -1)
    if bound_supplier_id:
        if hasattr(model, "supplier_id"):
            stmt = stmt.where(model.supplier_id == bound_supplier_id)
        elif hasattr(model, "employee_id"):
            stmt = stmt.where(
                model.employee_id.in_(
                    select(Employee.id).where(Employee.supplier_id == bound_supplier_id)
                )
            )
        else:
            return stmt.where(model.id == -1)
    elif user.role == "sup":
        return stmt.where(model.id == -1)

    return stmt


@router.get("/preflight")
def settlement_preflight(
    response: Response, period: str, source: Literal["employee", "supplier"],
    site: Optional[str] = Query(None, min_length=1, max_length=10),
    offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200),
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    """Same access as generating the whole month. This route never generates or confirms rows."""
    from backend.services.settlement_check import check_month
    require_global_roles(user, {"admin", "hr", "fin"})
    if any((user.bound_supplier_id, user.bound_warehouse, user.bound_zone, user.bound_biz_line)):
        raise HTTPException(403, "Global settlement scope required")
    start, end = _period_range(period)
    response.headers["Cache-Control"] = "private, no-store"
    return check_month(db, source, start, end, site=site, offset=offset, limit=limit)


@router.get("/preflight/prior")
def prior_pay_check(
    response: Response, period: str, offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200),
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    from backend.services.settlement_check import prior_months
    require_global_roles(user, {"admin", "fin"})
    if any((user.bound_supplier_id, user.bound_warehouse, user.bound_zone, user.bound_biz_line)):
        raise HTTPException(403, "Global settlement scope required")
    start, _ = _period_range(period)
    if start > business_date():
        raise HTTPException(400, "Future month")
    response.headers["Cache-Control"] = "private, no-store"
    return prior_months(db, start, offset=offset, limit=limit)


# ── Employee Settlement ─────────────────────────────────────────────

@router.get("/employee", response_model=list[EmployeeSettlementOut])
def list_employee_settlements(
    period: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    warehouse_code: Optional[str] = Query(None),
    skip: int = Query(0, ge=0), limit: int = Query(200, ge=1, le=5000),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_roles(user, {"admin", "hr", "fin"})
    stmt = select(EmployeeSettlement).order_by(EmployeeSettlement.period.desc(), EmployeeSettlement.emp_name, EmployeeSettlement.id)
    stmt = _scope_settlement_stmt(stmt, EmployeeSettlement, user)
    if period:
        stmt = stmt.where(EmployeeSettlement.period == period)
    if status:
        stmt = stmt.where(EmployeeSettlement.status == status)
    if warehouse_code:
        stmt = stmt.where(EmployeeSettlement.warehouse_code == warehouse_code)
    return db.scalars(stmt.offset(skip).limit(limit)).all()


@router.post("/employee/generate")
def generate_employee_settlements(
    period: str = Body(..., embed=True),
    overwrite: bool = Body(False, embed=True),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    Generate (or regenerate) employee monthly settlements from booked timesheets.
    period format: "2026-03"
    """
    require_global_roles(user, {"admin", "hr", "fin"})

    date_from, date_to = _period_range(period)

    if overwrite:
        existing_drafts = db.scalars(
            select(EmployeeSettlement).where(
                EmployeeSettlement.period == period,
                EmployeeSettlement.status == "draft",
            )
        ).all()
        for es in existing_drafts:
            db.delete(es)
        db.flush()

    # Pay side (0.1): worker + employer confirmation, never the client's (services/pay_gate). One settlement per
    # employee × employer company of the work date (contract_coverage.employer_on) × warehouse × business line ×
    # settlement type — never per emp_no / name: a rename mid-month used to split the month into two groups that then
    # overwrote each other in one row (B:0.9 / H13). The lookup below uses exactly these dimensions.
    from backend.services.contract_coverage import Employers
    ts_list = db.scalars(
        select(Timesheet).where(
            pay_gate.pay_verified_condition(),
            Timesheet.work_date >= date_from,
            Timesheet.work_date < date_to,
        ).order_by(Timesheet.employee_id, Timesheet.work_date, Timesheet.id)
    ).all()
    # 0.1b / R3-M5: a quantity row counts as the payslip pays it. Its floor paid (pay_items or a payslip that is not a
    # draft) and the quantity confirmed: the floor + the excess (as paid, or as owed now), the excess split like on the
    # payslip (piece / KPI rest in base pay, the § 3b surcharge in bonus pay). Its floor paid and the quantity not confirmed
    # yet: the floor only (hours, base pay; the pieces wait for the confirmation). Everything else: the full row as before.
    floored = pay_gate.pending_quantity_rows(db, date.fromordinal(date_to.toordinal() - 1), date_from)
    parts = pay_gate.paid_parts(db, {t.employee_id for t in ts_list} | {t.employee_id for t in floored})
    floored = [t for t in floored if (t.id, pay_gate.FLOOR) in parts]
    floor_only = {t.id for t in floored}
    employer = Employers(db, {t.employee_id for t in ts_list + floored})
    groups: dict[tuple, dict] = {}
    for t in list(ts_list) + floored:
        key = (t.employee_id, employer(t.employee_id, t.work_date), t.warehouse_code, t.biz_line, t.settlement_type)
        g = groups.setdefault(key, {"ts_count": 0, "total_hours": 0.0, "total_pieces": 0, "base_pay": 0.0,
                                    "bonus_pay": 0.0, "deduction": 0.0, "gross_pay": 0.0})
        g["ts_count"] += 1
        g["total_hours"] += float(t.hours or 0)
        g["emp_no"], g["emp_name"] = t.emp_no, t.emp_name   # fallback when the employee record is gone
        floor = parts.get((t.id, pay_gate.FLOOR))
        if floor is not None:
            g["base_pay"] += float(floor["amount"] or 0)
            g["gross_pay"] += float(floor["amount"] or 0)
            if t.id in floor_only:
                g["total_hours"] += float(floor["hours"] or 0) - float(t.hours or 0)
                continue
            x = pay_gate.excess_for(t, floor, parts.get((t.id, pay_gate.EXCESS)))
            split = pay_gate.excess_split(x)
            g["total_pieces"] += int(t.pieces or 0)
            g["base_pay"] += split["piece"] + split["kpi"]
            g["bonus_pay"] += split["tax_free"] + split["taxable_bonus"]
            g["deduction"] += float(t.amount_deduction or 0)
            g["gross_pay"] += float(x["amount"] or 0)
            continue
        g["total_pieces"] += int(t.pieces or 0)
        g["base_pay"] += float(t.amount_hourly or 0) + float(t.amount_piece or 0) + float(t.amount_kpi or 0)
        g["bonus_pay"] += float(t.amount_bonus or 0)
        g["deduction"] += float(t.amount_deduction or 0)
        g["gross_pay"] += float(t.amount_total or 0)
    ts_rows = [{"employee_id": k[0], "entity_id": k[1], "warehouse_code": k[2], "biz_line": k[3],
                "settlement_type": k[4], **g} for k, g in groups.items()]

    created = 0
    claimed: set[int] = set()
    notes: list[str] = []
    noted: set[tuple] = set()
    # the employer companies of each (employee, warehouse, business line, type) this month: a legacy settlement without a
    # company needs a correction only when the month really splits (R-M9)
    dim_entities: dict[tuple, set] = {}
    for row in ts_rows:
        dim_entities.setdefault((row["employee_id"], row["warehouse_code"], row["biz_line"], row["settlement_type"]),
                                set()).add(row["entity_id"])
    for row in ts_rows:
        dims = (
            EmployeeSettlement.period == period,
            EmployeeSettlement.employee_id == row["employee_id"],
            _col_eq(EmployeeSettlement.warehouse_code, row["warehouse_code"]),
            _col_eq(EmployeeSettlement.biz_line, row["biz_line"]),
            _col_eq(EmployeeSettlement.settlement_type, row["settlement_type"]),
        )
        if row["entity_id"] is not None:
            # A settlement without a company (from before settlements per employer) covers the whole month of these
            # dimensions. Once it is confirmed / paid it is never split up here: creating per-company rows next to it would
            # count the month twice (project cost, a second payment). Only a draft one is taken over by an employer.
            legacy = db.scalars(select(EmployeeSettlement).where(
                *dims, EmployeeSettlement.entity_id.is_(None)).order_by(EmployeeSettlement.id)).all()
            locked = [x for x in legacy if x.status != "draft"]
            if locked:
                dim_key = (row["employee_id"], row["warehouse_code"], row["biz_line"], row["settlement_type"])
                if dim_key not in noted:
                    noted.add(dim_key)
                    claimed.update(x.id for x in legacy)
                    others = db.scalars(select(EmployeeSettlement).where(
                        *dims, EmployeeSettlement.entity_id.is_not(None))).all()
                    if len(dim_entities[dim_key]) <= 1 and not others:
                        # one employer all month (R-M9): the confirmed / paid legacy settlement is this employer's month,
                        # left as it is without a correction note (as before settlements per employer)
                        continue
                    notes.append(
                        f"{locked[0].emp_name}（{locked[0].emp_no}）{period} 已有旧版、没有记雇主公司的结算 "
                        f"{'、'.join(x.settle_no for x in locked)}"
                        f"（{'、'.join({'confirmed': '已确认', 'paid': '已付款'}.get(x.status, x.status) for x in locked)}），覆盖整个月："
                        "这次没有为任何雇主公司另建或改动结算，免得重复计算。按雇主公司分开需要先更正这张旧结算"
                        "（核对后改回草稿或作废，再重新生成）"
                        + (f"；同一维度还有按公司的结算 {'、'.join(x.settle_no for x in others)}，请一起核对是否重复" if others else ""))
                continue
        existing = db.scalar(select(EmployeeSettlement).where(
            *dims, _col_eq(EmployeeSettlement.entity_id, row["entity_id"])).order_by(EmployeeSettlement.id).limit(1))
        if existing is None and row["entity_id"] is not None:
            # a draft settlement from before settlements per employer (no company recorded) is this employer's
            existing = next((x for x in db.scalars(select(EmployeeSettlement).where(
                *dims, EmployeeSettlement.entity_id.is_(None), EmployeeSettlement.status == "draft")
                .order_by(EmployeeSettlement.id)).all() if x.id not in claimed), None)
        if existing is not None:
            claimed.add(existing.id)
        if existing and existing.status != "draft":
            continue

        emp = db.get(Employee, row["employee_id"])
        grade = emp.grade if emp else "P1"

        gross = float(row["gross_pay"] or 0)
        costs = _compute_costs(gross)

        if existing:
            existing.entity_id = row["entity_id"]
            existing.emp_no = emp.emp_no if emp else row["emp_no"]
            existing.emp_name = emp.name if emp else row["emp_name"]
            existing.timesheet_count = int(row["ts_count"] or 0)
            existing.total_hours = round(float(row["total_hours"] or 0), 2)
            existing.total_pieces = int(row["total_pieces"] or 0)
            existing.base_pay = round(float(row["base_pay"] or 0), 2)
            existing.bonus_pay = round(float(row["bonus_pay"] or 0), 2)
            existing.deduction = round(float(row["deduction"] or 0), 2)
            existing.gross_pay = round(gross, 2)
            existing.grade = grade
            for k, v in costs.items():
                setattr(existing, k, v)
        else:
            es = EmployeeSettlement(
                settle_no=_next_es_no(db),
                period=period,
                employee_id=row["employee_id"],
                entity_id=row["entity_id"],
                emp_no=emp.emp_no if emp else row["emp_no"],
                emp_name=emp.name if emp else row["emp_name"],
                grade=grade,
                biz_line=row["biz_line"],
                warehouse_code=row["warehouse_code"],
                settlement_type=row["settlement_type"],
                timesheet_count=int(row["ts_count"] or 0),
                total_hours=round(float(row["total_hours"] or 0), 2),
                total_pieces=int(row["total_pieces"] or 0),
                base_pay=round(float(row["base_pay"] or 0), 2),
                bonus_pay=round(float(row["bonus_pay"] or 0), 2),
                deduction=round(float(row["deduction"] or 0), 2),
                gross_pay=round(gross, 2),
                status="draft",
                **costs,
            )
            db.add(es)
            db.flush()
            claimed.add(es.id)   # never taken over as a legacy row by another employer's group of this run
            created += 1

    db.commit()
    return {"generated": created, "period": period, "notes": notes}


@router.get("/employee/export/xlsx")
def export_employee_xlsx(
    period: Optional[str] = Query(None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role not in {"admin", "fin", "hr"}:
        raise HTTPException(403, "Forbidden")
    stmt = select(EmployeeSettlement).order_by(EmployeeSettlement.emp_name)
    stmt = _scope_settlement_stmt(stmt, EmployeeSettlement, user)
    if period:
        stmt = stmt.where(EmployeeSettlement.period == period)
    rows = db.scalars(stmt).all()
    xlsx_bytes = export_service.export_employee_settlements_xlsx(rows, period or "all")
    filename = f"employee_settlement_{period or 'all'}.xlsx"
    return StreamingResponse(
        iter([xlsx_bytes]),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@router.get("/employee/{settle_id}", response_model=EmployeeSettlementOut)
def get_employee_settlement(settle_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    require_roles(user, {"admin", "hr", "fin"})
    es = db.scalar(_scope_settlement_stmt(
        select(EmployeeSettlement).where(EmployeeSettlement.id == settle_id), EmployeeSettlement, user
    ))
    if es is None:
        raise HTTPException(404, "Settlement not found")
    return es


@router.put("/employee/{settle_id}/confirm", response_model=EmployeeSettlementOut)
def confirm_employee_settlement(
    settle_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role not in {"admin", "fin"}:
        raise HTTPException(403, "Forbidden")
    es = db.scalar(_scope_settlement_stmt(
        select(EmployeeSettlement).where(EmployeeSettlement.id == settle_id), EmployeeSettlement, user
    ))
    if es is None:
        raise HTTPException(404, "Settlement not found")
    if es.status != "draft":
        raise HTTPException(400, "Only draft settlements can be confirmed")
    es.status = "confirmed"
    es.confirmed_by = user.display_name
    es.confirmed_at = datetime.utcnow()
    db.commit()
    db.refresh(es)
    return es


@router.put("/employee/{settle_id}/mark-paid", response_model=EmployeeSettlementOut)
def mark_employee_paid(
    settle_id: int,
    paid_at: Optional[str] = Body(None, embed=True),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role not in {"admin", "fin"}:
        raise HTTPException(403, "Forbidden")
    es = db.scalar(_scope_settlement_stmt(
        select(EmployeeSettlement).where(EmployeeSettlement.id == settle_id), EmployeeSettlement, user
    ))
    if es is None:
        raise HTTPException(404, "Settlement not found")
    if es.status != "confirmed":
        raise HTTPException(400, "Only confirmed settlements can be marked paid")
    es.status = "paid"
    try:
        es.paid_at = date.fromisoformat(paid_at) if paid_at else business_date()
    except ValueError:
        raise HTTPException(400, f"Invalid date format '{paid_at}'. Expected YYYY-MM-DD.")
    db.commit()
    db.refresh(es)
    return es


# ── Supplier Settlement ─────────────────────────────────────────────

@router.get("/supplier", response_model=list[SupplierSettlementOut])
def list_supplier_settlements(
    period: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    skip: int = Query(0, ge=0), limit: int = Query(200, ge=1, le=5000),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role == "sup":
        if not user.bound_supplier_id:
            return []
    else:
        require_roles(user, {"admin", "hr", "fin"})
    stmt = select(SupplierSettlement).order_by(SupplierSettlement.period.desc(), SupplierSettlement.supplier_name, SupplierSettlement.id)
    stmt = _scope_settlement_stmt(stmt, SupplierSettlement, user)
    if period:
        stmt = stmt.where(SupplierSettlement.period == period)
    if status:
        stmt = stmt.where(SupplierSettlement.status == status)
    return db.scalars(stmt.offset(skip).limit(limit)).all()


@router.post("/supplier/generate")
def generate_supplier_settlements(
    period: str = Body(..., embed=True),
    overwrite: bool = Body(False, embed=True),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Generate supplier settlements from booked timesheets for supplier employees."""
    require_global_roles(user, {"admin", "hr", "fin"})

    date_from, date_to = _period_range(period)

    if overwrite:
        existing_drafts = db.scalars(
            select(SupplierSettlement).where(
                SupplierSettlement.period == period,
                SupplierSettlement.status == "draft",
            )
        ).all()
        for ss in existing_drafts:
            db.delete(ss)
        db.flush()

    # B2B rule (money-12, until the owner decides 0.17 / 6.11): a supplier row counts when worker + employer confirmed it
    # and the client accepted it — AÜG / legacy: the client confirmed this person's row; Werk / Dienst: the delivery
    # proof the billing gate uses (accepted / deemed). Same rule as finance._supplier_statement_timesheets.
    from backend.services.verification_cases import b2b_client_accepted_condition
    supplier_rows = (
        Timesheet.approval_status == "booked",
        Timesheet.work_date >= date_from,
        Timesheet.work_date < date_to,
        Timesheet.source_type == "supplier",
        Timesheet.supplier_id.isnot(None),
    )
    ts_rows = db.execute(
        select(
            Timesheet.supplier_id,
            Timesheet.biz_line,
            func.count(Timesheet.employee_id.distinct()).label("emp_count"),
            func.count(Timesheet.id).label("ts_count"),
            func.sum(Timesheet.hours).label("total_hours"),
            func.sum(Timesheet.amount_total).label("total_amount"),
        )
        .where(
            *supplier_rows,
            timesheet_tripartite_verified_condition(),
            b2b_client_accepted_condition(db, *supplier_rows),
        )
        .group_by(Timesheet.supplier_id, Timesheet.biz_line)
    ).mappings().all()

    created = 0
    for row in ts_rows:
        sup = db.get(Supplier, row["supplier_id"])
        if sup is None:
            continue

        existing = db.scalar(
            select(SupplierSettlement).where(
                SupplierSettlement.period == period,
                SupplierSettlement.supplier_id == row["supplier_id"],
                _col_eq(SupplierSettlement.biz_line, row["biz_line"]),
            )
        )
        if existing and existing.status != "draft":
            continue

        total_amount = round(float(row["total_amount"] or 0), 2)
        if existing:
            existing.employee_count = int(row["emp_count"] or 0)
            existing.timesheet_count = int(row["ts_count"] or 0)
            existing.total_hours = round(float(row["total_hours"] or 0), 2)
            existing.total_amount = total_amount
            # Still a draft: no real invoice recorded yet, keep the expected amount in sync.
            existing.invoice_amount = total_amount
        else:
            ss = SupplierSettlement(
                settle_no=_next_ss_no(db),
                period=period,
                supplier_id=row["supplier_id"],
                supplier_name=sup.name,
                biz_line=row["biz_line"],
                employee_count=int(row["emp_count"] or 0),
                timesheet_count=int(row["ts_count"] or 0),
                total_hours=round(float(row["total_hours"] or 0), 2),
                total_amount=total_amount,
                invoice_amount=total_amount,
                status="draft",
            )
            db.add(ss)
            created += 1

    db.commit()
    return {"generated": created, "period": period}


@router.get("/supplier/export/xlsx")
def export_supplier_xlsx(
    period: Optional[str] = Query(None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role not in {"admin", "fin", "hr"}:
        raise HTTPException(403, "Forbidden")
    stmt = select(SupplierSettlement).order_by(SupplierSettlement.supplier_name)
    stmt = _scope_settlement_stmt(stmt, SupplierSettlement, user)
    if period:
        stmt = stmt.where(SupplierSettlement.period == period)
    rows = db.scalars(stmt).all()
    xlsx_bytes = export_service.export_supplier_settlements_xlsx(rows, period or "all")
    filename = f"supplier_settlement_{period or 'all'}.xlsx"
    return StreamingResponse(
        iter([xlsx_bytes]),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@router.get("/supplier/{settle_id}", response_model=SupplierSettlementOut)
def get_supplier_settlement(settle_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _scoped_supplier_settlement(db, settle_id, user)


@router.put("/supplier/{settle_id}/invoice", response_model=SupplierSettlementOut)
def update_supplier_invoice(
    settle_id: int,
    invoice_no: str = Body(..., embed=True),
    invoice_date: Optional[str] = Body(None, embed=True),
    invoice_amount: Optional[float] = Body(None, embed=True),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role not in {"admin", "fin", "hr"}:
        raise HTTPException(403, "Forbidden")
    ss = db.scalar(_scope_settlement_stmt(
        select(SupplierSettlement).where(SupplierSettlement.id == settle_id), SupplierSettlement, user
    ))
    if ss is None:
        raise HTTPException(404, "Settlement not found")
    ss.invoice_no = invoice_no
    if invoice_date:
        try:
            ss.invoice_date = date.fromisoformat(invoice_date)
        except ValueError:
            raise HTTPException(400, f"Invalid date format '{invoice_date}'. Expected YYYY-MM-DD.")
    if invoice_amount is not None:
        ss.invoice_amount = invoice_amount
    ss.status = "invoiced"
    db.commit()
    db.refresh(ss)
    return ss


# ── Project Settlement ─────────────────────────────────────────────

@router.get("/project", response_model=list[ProjectSettlementOut])
def list_project_settlements(
    period: Optional[str] = Query(None),
    warehouse_code: Optional[str] = Query(None),
    skip: int = Query(0, ge=0), limit: int = Query(200, ge=1, le=5000),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_roles(user, {"admin", "fin", "mgr"})
    stmt = select(ProjectSettlement).order_by(ProjectSettlement.period.desc(), ProjectSettlement.warehouse_code, ProjectSettlement.id)
    if period:
        stmt = stmt.where(ProjectSettlement.period == period)
    if warehouse_code:
        stmt = stmt.where(ProjectSettlement.warehouse_code == warehouse_code)
    stmt = _scope_settlement_stmt(stmt, ProjectSettlement, user)
    return db.scalars(stmt.offset(skip).limit(limit)).all()


@router.post("/project/generate")
def generate_project_settlements(
    period: str = Body(..., embed=True),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    Generate project gross profit analysis per warehouse for the given period.
    Revenue = sum(container_records.client_revenue) for the period.
    Cost = sum(employee_settlements.total_cost) + sum(supplier timesheets.amount_total)
    """
    require_global_roles(user, {"admin", "fin"})

    date_from, date_to = _period_range(period)

    emp_costs = db.execute(
        select(
            EmployeeSettlement.warehouse_code,
            EmployeeSettlement.biz_line,
            func.sum(EmployeeSettlement.total_cost).label("own_cost"),
        )
        .where(EmployeeSettlement.period == period)
        .group_by(EmployeeSettlement.warehouse_code, EmployeeSettlement.biz_line)
    ).mappings().all()

    # B2B rule (money-12, until the owner decides 0.17 / 6.11): revenue and supplier cost count a record only when the
    # client accepted it — AÜG / legacy: the client confirmed every person's share; Werk / Dienst: the delivery proof the
    # billing gate uses (accepted / deemed). Own labour cost (employee settlements) is pay and never waits for the client.
    from backend.services.verification_cases import b2b_accepted_container_record_ids, b2b_client_accepted_condition
    approved_containers = db.scalars(select(ContainerRecord).where(
        ContainerRecord.work_date >= date_from,
        ContainerRecord.work_date < date_to,
        ContainerRecord.approval_status.in_(["wh_approved", "fin_approved"]),
    )).all()
    verified_container_ids = b2b_accepted_container_record_ids(db, approved_containers)
    revenue_rows = db.execute(
        select(
            ContainerRecord.warehouse_code,
            ContainerRecord.biz_line,
            func.sum(ContainerRecord.client_revenue).label("revenue"),
        )
        .where(
            ContainerRecord.id.in_(verified_container_ids or [-1]),
            ContainerRecord.work_date >= date_from,
            ContainerRecord.work_date < date_to,
        )
        .group_by(ContainerRecord.warehouse_code, ContainerRecord.biz_line)
    ).mappings().all()

    rev_map: dict[tuple, float] = {
        (r["warehouse_code"], r["biz_line"]): float(r["revenue"] or 0)
        for r in revenue_rows
    }

    # Build a unified set of (warehouse, biz_line) keys from both cost and revenue sources
    emp_cost_map: dict[tuple, float] = {
        (row["warehouse_code"], row["biz_line"]): float(row["own_cost"] or 0)
        for row in emp_costs
    }
    # Supplier cost per (warehouse, biz_line), so pairs staffed only by supplier
    # workers are analysed too.
    supplier_rows = (
        Timesheet.work_date >= date_from,
        Timesheet.work_date < date_to,
        Timesheet.approval_status == "booked",
        Timesheet.source_type == "supplier",
    )
    sup_cost_rows = db.execute(
        select(
            Timesheet.warehouse_code,
            Timesheet.biz_line,
            func.sum(Timesheet.amount_total).label("sup_cost"),
        )
        .where(
            *supplier_rows,
            timesheet_tripartite_verified_condition(),
            b2b_client_accepted_condition(db, *supplier_rows),
        )
        .group_by(Timesheet.warehouse_code, Timesheet.biz_line)
    ).mappings().all()
    sup_cost_map: dict[tuple, float] = {
        (row["warehouse_code"], row["biz_line"]): float(row["sup_cost"] or 0)
        for row in sup_cost_rows
    }
    all_keys = set(emp_cost_map.keys()) | set(rev_map.keys()) | set(sup_cost_map.keys())

    created = 0
    skipped = 0
    for (wh, biz) in all_keys:
        own_cost = emp_cost_map.get((wh, biz), 0.0)
        revenue = rev_map.get((wh, biz), 0.0)

        sup_cost = sup_cost_map.get((wh, biz), 0.0)

        total_cost = round(own_cost + float(sup_cost), 2)
        gross_profit = round(revenue - total_cost, 2)
        gross_margin = round(gross_profit / revenue, 4) if revenue > 0 else 0.0

        existing = db.scalar(
            select(ProjectSettlement).where(
                ProjectSettlement.period == period,
                ProjectSettlement.warehouse_code == wh,
                ProjectSettlement.biz_line == biz,
            )
        )
        if existing and existing.status != "draft":
            skipped += 1
            continue
        if existing:
            existing.client_revenue = round(revenue, 2)
            existing.own_labor_cost = round(own_cost, 2)
            existing.supplier_labor_cost = round(float(sup_cost), 2)
            existing.total_labor_cost = total_cost
            existing.gross_profit = gross_profit
            existing.gross_margin = gross_margin
        else:
            ps = ProjectSettlement(
                settle_no=_next_ps_no(db),
                period=period,
                warehouse_code=wh,
                biz_line=biz,
                client_revenue=round(revenue, 2),
                own_labor_cost=round(own_cost, 2),
                supplier_labor_cost=round(float(sup_cost), 2),
                total_labor_cost=total_cost,
                gross_profit=gross_profit,
                gross_margin=gross_margin,
            )
            db.add(ps)
            created += 1

    db.commit()
    result = {"generated": created, "period": period}
    if skipped:
        result["notes"] = [f"{skipped} 份非草稿项目结算已保留，请核对后续更正。"]
    return result


@router.get("/project/export/xlsx")
def export_project_xlsx(
    period: Optional[str] = Query(None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role not in {"admin", "fin"}:
        raise HTTPException(403, "Forbidden")
    stmt = select(ProjectSettlement).order_by(ProjectSettlement.warehouse_code)
    stmt = _scope_settlement_stmt(stmt, ProjectSettlement, user)
    if period:
        stmt = stmt.where(ProjectSettlement.period == period)
    rows = db.scalars(stmt).all()
    xlsx_bytes = export_service.export_project_settlements_xlsx(rows, period or "all")
    filename = f"project_settlement_{period or 'all'}.xlsx"
    return StreamingResponse(
        iter([xlsx_bytes]),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@router.get("/project/{settle_id}", response_model=ProjectSettlementOut)
def get_project_settlement(settle_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    require_roles(user, {"admin", "fin", "mgr"})
    ps = db.scalar(_scope_settlement_stmt(
        select(ProjectSettlement).where(ProjectSettlement.id == settle_id), ProjectSettlement, user
    ))
    if ps is None:
        raise HTTPException(404, "Settlement not found")
    return ps


# ── Summary endpoint ────────────────────────────────────────────────

@router.get("/summary")
def settlement_summary(
    period: Optional[str] = Query(None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Quick summary of all settlement types for the given period."""
    require_global_roles(user, {"admin", "fin"})
    p = period or datetime.utcnow().strftime("%Y-%m")
    emp_rows = db.scalars(_scope_settlement_stmt(
        select(EmployeeSettlement).where(EmployeeSettlement.period == p), EmployeeSettlement, user
    )).all()
    sup_rows = db.scalars(_scope_settlement_stmt(
        select(SupplierSettlement).where(SupplierSettlement.period == p), SupplierSettlement, user
    )).all()
    proj_rows = db.scalars(_scope_settlement_stmt(
        select(ProjectSettlement).where(ProjectSettlement.period == p), ProjectSettlement, user
    )).all()

    return {
        "period": p,
        "employee": {
            "count": len(emp_rows),
            "total_hours": round(sum(r.total_hours for r in emp_rows), 1),
            "total_gross": round(sum(r.gross_pay for r in emp_rows), 2),
            "total_cost": round(sum(r.total_cost for r in emp_rows), 2),
        },
        "supplier": {
            "count": len(sup_rows),
            "total_amount": round(sum(r.total_amount for r in sup_rows), 2),
        },
        "project": {
            "count": len(proj_rows),
            "total_revenue": round(sum(r.client_revenue for r in proj_rows), 2),
            "total_profit": round(sum(r.gross_profit for r in proj_rows), 2),
        },
    }
