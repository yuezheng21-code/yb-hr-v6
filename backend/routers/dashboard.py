"""
渊博579 HR V7 — Dashboard Router
"""
from __future__ import annotations
from datetime import datetime, date, timedelta
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session
from sqlalchemy import case, select, func
from backend.database import get_db
from backend.models.user import User
from backend.models.employee import Employee
from backend.models.supplier import Supplier
from backend.models.warehouse import Warehouse
from backend.models.timesheet import Timesheet
from backend.models.settlement import ProjectSettlement
from backend.models.referral import ReferralRecord
from backend.models.commission import CommissionRecord, CommissionMonthly
from backend.middleware.auth import get_current_user
from backend.services.access import (business_date, effective_warehouse_codes, require_global_roles, require_roles, scoped_employees)

router = APIRouter(prefix="/api/v1/dashboard", tags=["dashboard"])


def _past_months(n: int) -> list[str]:
    """Return the last n month strings (YYYY-MM), oldest first (O(n) arithmetic)."""
    now = datetime.utcnow()
    cur_year, cur_month = now.year, now.month
    result = []
    for i in range(n - 1, -1, -1):
        total_months = cur_year * 12 + cur_month - 1 - i
        y, m = divmod(total_months, 12)
        result.append(f"{y:04d}-{m+1:02d}")
    return result


def _dashboard_roles(user: User) -> None:
    require_roles(user, {"admin", "hr", "fin", "mgr", "wh", "sup", "operations_director", "regional_manager", "warehouse_manager", "team_leader", "ceo", "chair"})


def _dashboard_timesheet_query(stmt, user: User, db: Session):
    """Keep operations dashboards inside the user's warehouse and supplier scope."""
    visible = effective_warehouse_codes(db, user)
    if visible is not None:
        stmt = stmt.where(Timesheet.warehouse_code.in_(sorted(visible) or [""]))
    if user.role == "sup" or getattr(user, "bound_supplier_id", None) or getattr(user, "bound_biz_line", None):
        stmt = stmt.where(Timesheet.employee_id.in_(scoped_employees(select(Employee.id), user)))
    return stmt


@router.get("/stats")
def dashboard_stats(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _dashboard_roles(user)
    employee_rows = db.scalars(scoped_employees(
        select(Employee.id).where(Employee.status == "active"), user
    )).all()
    active_employees = len(employee_rows)
    visible = effective_warehouse_codes(db, user)
    if visible is None and not getattr(user, "bound_supplier_id", None) and not getattr(user, "bound_biz_line", None):
        total_suppliers = db.scalar(select(func.count(Supplier.id)).where(Supplier.status == "active")) or 0
        total_warehouses = db.scalar(select(func.count(Warehouse.id)).where(Warehouse.status == "active")) or 0
    else:
        scope_ids = scoped_employees(select(Employee.id), user)
        total_suppliers = db.scalar(
            select(func.count(func.distinct(Employee.supplier_id)))
            .where(Employee.supplier_id.is_not(None), Employee.id.in_(scope_ids))
        ) or 0
        if visible is not None:
            total_warehouses = len(visible)
        else:
            warehouse_codes = db.scalars(scoped_employees(
                select(Employee.primary_warehouse).where(Employee.primary_warehouse.is_not(None)).distinct(), user
            )).all()
            total_warehouses = len(warehouse_codes)

    pending_stmt = select(func.count(Timesheet.id)).where(
        Timesheet.approval_status.in_(["wh_pending", "fin_pending"])
    )
    pending_timesheets = db.scalar(_dashboard_timesheet_query(pending_stmt, user, db)) or 0

    today = business_date()
    month_start = date(today.year, today.month, 1)
    prev_start = date(today.year - 1, 12, 1) if today.month == 1 else date(today.year, today.month - 1, 1)
    elapsed_days = (today - month_start).days + 1
    prev_end = min(month_start, prev_start + timedelta(days=elapsed_days))

    current_stmt = select(func.coalesce(func.sum(Timesheet.hours), 0.0)).where(
        Timesheet.approval_status == "booked",
        Timesheet.work_date >= month_start,
        Timesheet.work_date <= today,
    )
    previous_stmt = select(func.coalesce(func.sum(Timesheet.hours), 0.0)).where(
        Timesheet.approval_status == "booked",
        Timesheet.work_date >= prev_start,
        Timesheet.work_date < prev_end,
    )
    current_month_hours = float(db.scalar(_dashboard_timesheet_query(current_stmt, user, db)) or 0.0)
    previous_month_hours = float(db.scalar(_dashboard_timesheet_query(previous_stmt, user, db)) or 0.0)
    change = round((current_month_hours - previous_month_hours) / previous_month_hours * 100, 1) if previous_month_hours else None

    return {
        "active_employees": active_employees,
        "total_suppliers": int(total_suppliers),
        "total_warehouses": int(total_warehouses),
        "pending_timesheets": int(pending_timesheets),
        "current_month_hours": round(current_month_hours, 1),
        "previous_month_hours": round(previous_month_hours, 1),
        "month_over_month_change_pct": change,
        "scope": "global" if visible is None and not getattr(user, "bound_supplier_id", None) else "assigned",
    }


@router.get("/charts")
def dashboard_charts(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _dashboard_roles(user)
    """Chart data uses employer-approved booked hours; client confirmation remains for settlement."""
    months = _past_months(6)
    can_view_amounts = user.role in {"admin", "fin", "ceo", "chair"}
    monthly_hours = []
    monthly_amount = []

    for period in months:
        year, month = int(period[:4]), int(period[5:7])
        date_from = date(year, month, 1)
        date_to = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
        hour_stmt = select(func.coalesce(func.sum(Timesheet.hours), 0.0)).where(
            Timesheet.approval_status == "booked",
            Timesheet.work_date >= date_from,
            Timesheet.work_date < date_to,
        )
        hours = db.scalar(_dashboard_timesheet_query(hour_stmt, user, db)) or 0.0
        monthly_hours.append({"label": period[5:7] + "/" + period[2:4], "value": round(float(hours), 1)})
        if can_view_amounts:
            amount_stmt = select(func.coalesce(func.sum(Timesheet.amount_total), 0.0)).where(
                Timesheet.approval_status == "booked",
                Timesheet.work_date >= date_from,
                Timesheet.work_date < date_to,
            )
            amount = db.scalar(_dashboard_timesheet_query(amount_stmt, user, db)) or 0.0
            monthly_amount.append({"label": period[5:7] + "/" + period[2:4], "value": round(float(amount), 2)})

    current = business_date()
    first_day = date(current.year, current.month, 1)
    wh_stmt = select(
        Timesheet.warehouse_code, func.coalesce(func.sum(Timesheet.hours), 0.0).label("hours")
    ).where(
        Timesheet.approval_status == "booked",
        Timesheet.work_date >= first_day,
    )
    wh_rows = db.execute(
        _dashboard_timesheet_query(wh_stmt, user, db)
        .group_by(Timesheet.warehouse_code)
        .order_by(func.sum(Timesheet.hours).desc())
        .limit(10)
    ).all()
    warehouse_distribution = [{"label": r[0], "value": round(float(r[1]), 1)} for r in wh_rows]

    biz_stmt = select(
        Timesheet.biz_line, func.coalesce(func.sum(Timesheet.hours), 0.0).label("hours")
    ).where(
        Timesheet.approval_status == "booked",
        Timesheet.work_date >= first_day,
    )
    biz_rows = db.execute(
        _dashboard_timesheet_query(biz_stmt, user, db)
        .group_by(Timesheet.biz_line)
        .order_by(func.sum(Timesheet.hours).desc())
    ).all()
    biz_line_distribution = [{"label": r[0], "value": round(float(r[1]), 1)} for r in biz_rows]

    return {
        "monthly_hours": monthly_hours,
        "monthly_amount": monthly_amount,
        "warehouse_distribution": warehouse_distribution,
        "biz_line_distribution": biz_line_distribution,
    }


@router.get("/margin-analysis")
def margin_analysis(
    months: int = Query(3, ge=1, le=12),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Gross margin analysis from project settlements for the past N months."""
    require_global_roles(user, {"admin", "fin", "ceo", "chair"})
    periods = _past_months(months)

    rows = db.scalars(
        select(ProjectSettlement)
        .where(ProjectSettlement.period.in_(periods))
        .order_by(ProjectSettlement.period.desc(), ProjectSettlement.warehouse_code)
    ).all()

    period_summary: dict = {}
    for r in rows:
        p = r.period
        if p not in period_summary:
            period_summary[p] = {"revenue": 0.0, "cost": 0.0, "profit": 0.0, "count": 0}
        period_summary[p]["revenue"] += r.client_revenue
        period_summary[p]["cost"] += r.total_labor_cost
        period_summary[p]["profit"] += r.gross_profit
        period_summary[p]["count"] += 1

    by_period = [
        {
            "period": p,
            "revenue": round(v["revenue"], 2),
            "cost": round(v["cost"], 2),
            "profit": round(v["profit"], 2),
            "margin": round(v["profit"] / v["revenue"] * 100, 1) if v["revenue"] > 0 else 0.0,
            "has_data": v["count"] > 0,
        }
        for p, v in sorted(period_summary.items())
    ]

    by_warehouse: dict = {}
    for r in rows:
        wh = r.warehouse_code
        if wh not in by_warehouse:
            by_warehouse[wh] = {"revenue": 0.0, "profit": 0.0}
        by_warehouse[wh]["revenue"] += r.client_revenue
        by_warehouse[wh]["profit"] += r.gross_profit

    by_warehouse_list = [
        {
            "warehouse": wh,
            "revenue": round(v["revenue"], 2),
            "profit": round(v["profit"], 2),
            "margin": round(v["profit"] / v["revenue"] * 100, 1) if v["revenue"] > 0 else 0.0,
        }
        for wh, v in sorted(by_warehouse.items(), key=lambda x: x[1]["profit"], reverse=True)
    ]

    return {
        "periods": periods,
        "by_period": by_period,
        "by_warehouse": by_warehouse_list,
        "has_data": len(rows) > 0,
    }


@router.get("/referral-summary")
def referral_summary(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    require_global_roles(user, {"admin", "hr", "fin"})
    """Referral program summary for dashboard."""
    now = datetime.utcnow()
    first_day = now.replace(day=1)
    row = db.execute(
        select(
            func.count(ReferralRecord.id).label("total"),
            func.coalesce(func.sum(case((ReferralRecord.status.not_in(["cancelled", "completed", "submitted"]), 1), else_=0)), 0).label("active"),
            func.coalesce(func.sum(case((ReferralRecord.status == "completed", 1), else_=0)), 0).label("completed"),
            func.coalesce(func.sum(ReferralRecord.reward_total_paid), 0.0).label("total_paid"),
            func.coalesce(func.sum(ReferralRecord.reward_total_pending), 0.0).label("total_pending"),
            func.coalesce(func.sum(case(
                ((ReferralRecord.submitted_at >= first_day) & (ReferralRecord.status != "cancelled"), 1),
                else_=0,
            )), 0).label("this_month"),
        )
    ).one()

    return {
        "total": int(row.total or 0),
        "active": int(row.active or 0),
        "completed": int(row.completed or 0),
        "this_month": int(row.this_month or 0),
        "total_paid": round(float(row.total_paid or 0.0), 2),
        "total_pending": round(float(row.total_pending or 0.0), 2),
    }


@router.get("/commission-summary")
def commission_summary(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    require_global_roles(user, {"admin", "hr", "fin"})
    """Commission agreements summary for dashboard."""
    row = db.execute(
        select(
            func.count(CommissionRecord.id).label("total"),
            func.coalesce(func.sum(case((CommissionRecord.status == "active", 1), else_=0)), 0).label("active"),
            func.coalesce(func.sum(CommissionRecord.total_paid), 0.0).label("total_paid"),
            func.coalesce(func.sum(CommissionRecord.total_pending), 0.0).label("total_pending"),
        )
    ).one()

    tier_rows = db.execute(
        select(CommissionRecord.tier, func.count(CommissionRecord.id))
        .where(CommissionRecord.status == "active")
        .group_by(CommissionRecord.tier)
    ).all()
    tier_map = {tier: int(cnt) for tier, cnt in tier_rows}
    tier_counts = {tier: tier_map.get(tier, 0) for tier in ["bronze", "silver", "gold", "platinum"]}

    return {
        "total": int(row.total or 0),
        "active": int(row.active or 0),
        "total_paid": round(float(row.total_paid or 0.0), 2),
        "total_pending": round(float(row.total_pending or 0.0), 2),
        "tier_breakdown": tier_counts,
    }


@router.get("/dispatch-summary")
def dispatch_summary(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Dispatch demand + talent funnel summary for dashboard."""
    from backend.models.dispatch import DispatchDemand, TalentPool
    require_global_roles(user, {"admin", "hr", "mgr", "fin"})

    # Demand stats
    demand_status = db.execute(
        select(DispatchDemand.status, func.count(DispatchDemand.id).label("cnt"))
        .group_by(DispatchDemand.status)
    ).all()
    by_status = {r.status: r.cnt for r in demand_status}
    open_hc = db.scalar(
        select(func.coalesce(func.sum(DispatchDemand.headcount), 0))
        .where(DispatchDemand.status.in_(["open", "recruiting"]))
    ) or 0
    matched = db.scalar(
        select(func.coalesce(func.sum(DispatchDemand.matched_count), 0))
        .where(DispatchDemand.status.in_(["open", "recruiting", "filled"]))
    ) or 0
    fill_rate = round(matched / open_hc * 100, 1) if open_hc > 0 else 0.0

    # Talent funnel
    talent_status = db.execute(
        select(TalentPool.pool_status, func.count(TalentPool.id).label("cnt"))
        .group_by(TalentPool.pool_status)
    ).all()
    talent_by_status = {r.pool_status: r.cnt for r in talent_status}
    total_talent = sum(r.cnt for r in talent_status)

    return {
        "demand_by_status": by_status,
        "open_headcount": int(open_hc),
        "matched_count": int(matched),
        "fill_rate": fill_rate,
        "talent_total": total_talent,
        "talent_by_status": talent_by_status,
    }
