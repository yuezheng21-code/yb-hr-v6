"""Purpose-limited HR data services and lifecycle workflows."""
from __future__ import annotations

import json
from calendar import monthrange
from datetime import date, datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from backend.services.labor_law import minimum_wage_floor
from backend.services.file_store import file_response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, or_, select

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.user import User
from backend.models.employee import Employee
from backend.services.personnel_data import expiring_items, profile_missing
from backend.models.dispatch import DispatchDemand, TalentPool
from backend.models.personnel import (
    EmployeeContract, EmployeeDocument, EmployeeEvent,
    LeaveRecord, PersonnelApproval, PersonnelApprovalAudit, FileBlob,
)
from backend.models.timesheet import Timesheet
from backend.models.domain import WorkAssignment, WorkPackage
from backend.models.hr_management import (
    AuegComplianceRule, CompensationStructure, EmployeeCompensation,
    EmployeeOnboardingTask, EmployeeTrainingRecord, EmployeePPEIssue, HRDataAccessLog,
    MinimumWageRule, PositionGrade, TalentDemandMatch, TalentSourceEvent,
    TimeAccountEntry, VacationBalanceAdjustment,
    OvertimeMonthlyRule, MonthlyRewardPointAccrual,
)
from backend.services.access import (
    business_date, effective_warehouse_codes, permissions, require_employee_access,
    require_permission, scoped_employees,
)
from backend.services.hr_management import ENTRY_STEPS, ensure_onboarding_tasks
from backend.services.hr_readiness import employee_assignment_readiness


router = APIRouter(prefix="/api/v1/hr", tags=["hr-management"])
RECRUITMENT_ROLES = {"admin", "hr", "mgr"}


def _actor(user: User) -> str:
    return user.display_name or user.username


def _date_value(value):
    return value.isoformat() if value else None


def _active_contract(db, employee_id: int) -> Optional[EmployeeContract]:
    return db.scalar(
        select(EmployeeContract)
        .where(EmployeeContract.employee_id == employee_id, EmployeeContract.status == "active")
        .order_by(EmployeeContract.start_date.desc(), EmployeeContract.id.desc())
    )


def _json_or(value, fallback):
    try:
        return json.loads(value) if value else fallback
    except (TypeError, json.JSONDecodeError):
        return fallback


def _employee_scope(db, employee_id: int, user: User, permission: str):
    return require_employee_access(db, employee_id, user, permission)


# 岗前准备 (services/prestart, owner 2026-11-18): 人事专员 or 驻仓经理 make sure the onboarding papers, trainings and PPE
# are done before a worker's first shift. A site manager does it for the people of their sites — trainings, PPE and the
# site tasks, and the ID notice the person has signed (owner, 2026-12-28); the employment terms, work permit, payroll tasks
# and the Sofortmeldung stay with HR, and so does the decision that the ID notice is not needed.
PRESTART_SITE_ROLES = frozenset({"warehouse_manager", "wh"})
SITE_TASKS = frozenset({"workplace_safety", "site_sop", "clocking_training", "ppe_setup", "id_notice"})


def _prestart_scope(db, employee_id: int, user: User, permission: str):
    if user.role in PRESTART_SITE_ROLES:
        employee = db.scalar(scoped_employees(select(Employee).where(Employee.id == employee_id), user))
        if employee is None:
            raise HTTPException(404, "Employee not found")
        return employee
    return _employee_scope(db, employee_id, user, permission)


def _require_candidate_scope(db, user: User, candidate: TalentPool) -> None:
    visible = effective_warehouse_codes(db, user)
    if visible is None:
        return
    preferred = _json_or(candidate.preferred_warehouses, [])
    if isinstance(preferred, str):
        preferred = [part.strip() for part in preferred.split(",")]
    codes = {str(code).strip().upper() for code in preferred if str(code).strip()} if isinstance(preferred, list) else set()
    if not codes or not codes.issubset(visible):
        raise HTTPException(404, "候选人不存在")


def _record_access(db, user: User, department: str, purpose: str, fields: list[str], count: int) -> None:
    db.add(HRDataAccessLog(
        actor=_actor(user),
        department=department,
        purpose=purpose,
        record_count=count,
        fields_json=json.dumps(fields, ensure_ascii=False),
    ))
    db.commit()


def _employees(db, user: User, status: Optional[str] = None) -> list[Employee]:
    stmt = select(Employee).order_by(Employee.name, Employee.id)
    if status:
        stmt = stmt.where(Employee.status == status)
    return db.scalars(scoped_employees(stmt, user)).all()


def _work_authorization_statuses(db, employee_ids: list[int], today: date) -> dict[int, str]:
    if not employee_ids:
        return {}
    documents = db.scalars(select(EmployeeDocument).where(
        EmployeeDocument.employee_id.in_(employee_ids),
        EmployeeDocument.category == "work_permit",
        EmployeeDocument.is_deleted.is_(False),
    )).all()
    rows: dict[int, list[EmployeeDocument]] = {}
    for document in documents:
        rows.setdefault(document.employee_id, []).append(document)
    from backend.services.personnel_data import permit_status
    people = {e.id: e for e in db.scalars(select(Employee).where(Employee.id.in_(employee_ids))).all()}
    statuses = {}
    for employee_id in employee_ids:
        structured = permit_status(people[employee_id], today) if employee_id in people else None
        if structured is not None:   # F-29: the permit recorded in the personnel file decides when it is filled in
            statuses[employee_id] = structured
            continue
        docs = rows.get(employee_id, [])
        if not docs:
            statuses[employee_id] = "not_recorded"
        elif any(doc.valid_until and doc.valid_until >= today for doc in docs):
            statuses[employee_id] = "valid"
        elif any(doc.valid_until is None for doc in docs):
            statuses[employee_id] = "review"
        else:
            statuses[employee_id] = "expired"
    return statuses


def _workday_count(start: date, end: date, workdays_per_week: int = 5) -> int:
    if end < start:
        return 0
    n = max(1, min(6, int(workdays_per_week or 5)))
    return sum(
        1 for offset in range((end - start).days + 1)
        if (start + timedelta(days=offset)).weekday() < n
    )


def _pending_vacation_request_days(db, employee_ids: list[int], year: int,
                                  workdays_by_employee: dict[int, int]) -> dict[int, float]:
    if not employee_ids:
        return {}
    rows = db.scalars(select(PersonnelApproval).where(
        PersonnelApproval.employee_id.in_(employee_ids),
        PersonnelApproval.approval_type == "leave",
        PersonnelApproval.status.in_(["pending", "requested"]),
    )).all()
    year_start, year_end = date(year, 1, 1), date(year, 12, 31)
    totals: dict[int, float] = {}
    for approval in rows:
        payload = _json_or(approval.payload, {})
        if not isinstance(payload, dict) or payload.get("leave_type") != "urlaub":
            continue
        try:
            start = date.fromisoformat(str(payload["start_date"]))
            end = date.fromisoformat(str(payload["end_date"]))
        except (KeyError, TypeError, ValueError):
            continue
        if end < year_start or start > year_end:
            continue
        workdays = max(1, min(6, int(workdays_by_employee.get(approval.employee_id, 5) or 5)))
        total_workdays = _workday_count(start, end, workdays)
        in_year_workdays = _workday_count(max(start, year_start), min(end, year_end), workdays)
        requested_days = float(payload["days"]) if payload.get("days") is not None else float(total_workdays)
        days_for_year = requested_days if start >= year_start and end <= year_end else (
            requested_days * in_year_workdays / total_workdays if total_workdays else 0.0
        )
        totals[approval.employee_id] = totals.get(approval.employee_id, 0.0) + days_for_year
    return totals


def _add_months(value: date, months: int) -> date:
    total = value.month - 1 + int(months)
    year = value.year + total // 12
    month = total % 12 + 1
    return date(year, month, min(value.day, monthrange(year, month)[1]))


def _minimum_wage_floor(db, effective_date: date) -> float:
    return minimum_wage_floor(db, effective_date)


def _full_months(start: date, end: date) -> int:
    """Number of complete months of employment between start and end (inclusive)."""
    months = 0
    while _add_months(start, months + 1) - timedelta(days=1) <= end:
        months += 1
    return months


def _prorated_vacation(annual: float, employee, year: int) -> float:
    """Entitlement for the calendar year under § 5 BUrlG: one twelfth per full month when the
    employee joins during the year or leaves in its first half; fractions of at least half a day
    are rounded up to a full day (§ 5 Abs. 2)."""
    year_start, year_end = date(year, 1, 1), date(year, 12, 31)
    join = employee.join_date
    leave = employee.leave_date
    start = max(year_start, join) if join else year_start
    end = min(year_end, leave) if leave else year_end
    if end < start:
        return 0.0
    full_year = start == year_start and end == year_end
    if full_year:
        return annual
    # Leaving in the second half after the six-month waiting period keeps the full entitlement.
    if leave and year_start <= leave <= year_end and leave >= date(year, 7, 1) and start == year_start \
            and (join is None or _full_months(join, leave) >= 6):
        return annual
    days = annual * _full_months(start, end) / 12
    whole = int(days)
    return float(whole + 1) if days - whole >= 0.5 else float(whole) if days == whole else round(days, 2)


def _aueg_episodes(db, user: User) -> list[dict]:
    stmt = (
        select(WorkAssignment, WorkPackage, Employee)
        .join(WorkPackage, WorkPackage.id == WorkAssignment.work_package_id)
        .join(Employee, Employee.id == WorkAssignment.employee_id)
        .where(
            WorkPackage.delivery_model == "aueg",
            WorkAssignment.status.in_(["planned", "active", "completed"]),
            Employee.status == "active",
        )
        .order_by(WorkAssignment.employee_id, WorkPackage.customer_id, WorkAssignment.effective_from)
    )
    visible_warehouses = effective_warehouse_codes(db, user)
    if visible_warehouses is not None:
        stmt = stmt.where(WorkPackage.warehouse_code.in_(visible_warehouses) if visible_warehouses else WorkPackage.id == -1)
    rows = db.execute(scoped_employees(stmt, user)).all()
    today = business_date()
    grouped: dict[tuple[int, int], list[tuple[WorkAssignment, WorkPackage, Employee]]] = {}
    for assignment, package, employee in rows:
        grouped.setdefault((employee.id, package.customer_id), []).append((assignment, package, employee))

    rule_ids = {package.customer_contract_id for _, package, _ in rows}
    rules = {}
    if rule_ids:
        for rule in db.scalars(select(AuegComplianceRule).where(AuegComplianceRule.customer_contract_id.in_(rule_ids))).all():
            rules[rule.customer_contract_id] = rule

    output = []
    for (employee_id, customer_id), placements in grouped.items():
        placements.sort(key=lambda row: (row[0].effective_from, row[0].id))
        episodes = []
        for assignment, package, employee in placements:
            end = assignment.effective_until or (today if assignment.status == "active" else assignment.effective_from)
            if assignment.status == "planned" and assignment.effective_from > today:
                continue
            if not episodes or assignment.effective_from > _add_months(episodes[-1]["end"], 3):
                episodes.append({
                    "start": assignment.effective_from,
                    "end": end,
                    "employee": employee,
                    "package": package,
                    "assignment": assignment,
                    "count": 1,
                })
            else:
                episodes[-1]["end"] = max(episodes[-1]["end"], end)
                episodes[-1]["assignment"] = assignment
                episodes[-1]["package"] = package
                episodes[-1]["count"] += 1

        for episode in episodes:
            if episode["end"] < today - timedelta(days=92):
                continue
            package = episode["package"]
            rule = rules.get(package.customer_contract_id)
            # 0.3: above 18 months only with a stored agreement document; without one the count uses 18
            max_months = aueg_effective_max_months(rule)
            equal_months = rule.equal_pay_months if rule else 9
            if rule and rule.extended_equal_pay_months:
                equal_months = rule.extended_equal_pay_months
            equal_due = _add_months(episode["start"], equal_months)
            max_due = _add_months(episode["start"], max_months)
            active = episode["end"] >= today
            elapsed_to = min(episode["end"], today)
            elapsed_months = (elapsed_to.year - episode["start"].year) * 12 + elapsed_to.month - episode["start"].month
            if elapsed_to.day < episode["start"].day:
                elapsed_months -= 1
            elapsed_months = max(0, elapsed_months)
            flags = []
            if active and today >= max_due:
                flags.append("assignment_limit_review")
            elif active and max_due <= today + timedelta(days=45):
                flags.append("assignment_limit_soon")
            if active and today >= equal_due:
                flags.append("equal_pay_review")
            elif active and equal_due <= today + timedelta(days=45):
                flags.append("equal_pay_soon")
            if rule and rule.extended_equal_pay_months:
                flags.append("tariff_basis_check")
            if rule and int(rule.max_assignment_months or 0) > max_months:
                flags.append("assignment_limit_document_missing")   # 0.3: a rule above 18 months without its agreement
            output.append({
                "employee_id": episode["employee"].id,
                "emp_no": episode["employee"].emp_no,
                "employee_name": episode["employee"].name,
                "customer_id": customer_id,
                "warehouse_code": episode["package"].warehouse_code,
                "work_package_id": episode["package"].id,
                "package_name": episode["package"].name,
                "customer_contract_id": episode["package"].customer_contract_id,
                "employer_type": episode["assignment"].employer_type,
                "supplier_id": episode["assignment"].supplier_id,
                "period_start": episode["start"].isoformat(),
                "period_end": episode["end"].isoformat(),
                "assignment_months": elapsed_months,
                "max_assignment_months": max_months,
                "equal_pay_months_elapsed": elapsed_months,
                "equal_pay_limit_months": equal_months,
                "equal_pay_review_date": equal_due.isoformat(),
                "max_duration_review_date": max_due.isoformat(),
                "current": active,
                "linked_periods": episode["count"],
                "rule_basis": "customer_contract" if rule else "statutory_default_review",
                "tariff_reference": rule.tariff_reference if rule else None,
                "flags": flags,
            })
    return sorted(output, key=lambda row: (not row["flags"], row["period_start"]))


@router.get("/overview")
def overview(user: User = Depends(get_current_user), db=Depends(get_db)):
    require_permission(user, "hr.management.read")
    today = business_date()
    employees = _employees(db, user, status="active")
    ids = [employee.id for employee in employees]
    if not ids:
        return {"active_employees": 0, "open_demands": 0, "available_candidates": 0,
                "pending_approvals": 0, "incomplete_onboarding": 0, "expiring_contracts": 0,
                "expiring_documents": 0, "aueg_reviews": 0, "week_hours_to_check": 0}
    pending_approvals = db.scalar(
        select(func.count(PersonnelApproval.id)).where(
            PersonnelApproval.employee_id.in_(ids),
            PersonnelApproval.status.in_(["pending", "requested"]),
        )
    ) or 0
    incomplete_onboarding = db.scalar(
        select(func.count(EmployeeOnboardingTask.id)).where(
            EmployeeOnboardingTask.employee_id.in_(ids),
            EmployeeOnboardingTask.required.is_(True),
            EmployeeOnboardingTask.status == "pending",
        )
    ) or 0
    contracts = db.scalars(select(EmployeeContract).where(
        EmployeeContract.employee_id.in_(ids), EmployeeContract.status == "active",
        EmployeeContract.end_date.is_not(None),
        EmployeeContract.end_date <= today + timedelta(days=60),
    )).all()
    documents = db.scalars(select(EmployeeDocument).where(
        EmployeeDocument.employee_id.in_(ids), EmployeeDocument.is_deleted.is_(False),
        EmployeeDocument.valid_until.is_not(None),
        EmployeeDocument.valid_until <= today + timedelta(days=60),
    )).all()
    demands = db.scalar(select(func.count(DispatchDemand.id)).where(
        DispatchDemand.status.in_(["open", "recruiting"])
    )) or 0
    candidates = db.scalar(select(func.count(TalentPool.id)).where(
        TalentPool.pool_status.in_(["available", "contacted", "interviewing", "matched"])
    )) or 0
    aueg = _aueg_episodes(db, user)
    active_contracts = db.scalars(select(EmployeeContract).where(
        EmployeeContract.employee_id.in_(ids), EmployeeContract.status == "active"
    )).all()
    contract_map = {row.employee_id: row for row in active_contracts}
    week_start = today - timedelta(days=today.weekday() + 7)
    week_end = week_start + timedelta(days=7)
    week_stmt = select(Timesheet.employee_id, Timesheet.work_date, func.sum(Timesheet.hours)).where(
        Timesheet.employee_id.in_(ids), Timesheet.approval_status == "booked",
        Timesheet.work_date >= week_start, Timesheet.work_date < week_end,
    )
    visible_warehouses = effective_warehouse_codes(db, user)
    if visible_warehouses is not None:
        week_stmt = week_stmt.where(Timesheet.warehouse_code.in_(visible_warehouses) if visible_warehouses else Timesheet.id == -1)
    week_rows = db.execute(week_stmt.group_by(Timesheet.employee_id, Timesheet.work_date)).all()
    week_hours, week_days = {}, {}
    for employee_id, _, hours in week_rows:
        week_hours[employee_id] = week_hours.get(employee_id, 0.0) + float(hours or 0)
        week_days[employee_id] = week_days.get(employee_id, 0) + 1
    leave_week = db.scalars(select(LeaveRecord.employee_id).where(
        LeaveRecord.employee_id.in_(ids), LeaveRecord.status == "approved",
        LeaveRecord.start_date < week_end, LeaveRecord.end_date >= week_start,
    )).all()
    leave_week_ids = set(leave_week)
    week_hours_to_check = sum(
        1 for employee in employees
        if employee.id in contract_map and employee.id not in leave_week_ids and (
            week_days.get(employee.id, 0) < int(contract_map[employee.id].workdays_per_week or 5)
            or week_hours.get(employee.id, 0.0) + 0.25 < float(contract_map[employee.id].weekly_hours or 0)
        )
    )
    return {
        "as_of": today.isoformat(),
        "active_employees": len(employees),
        "open_demands": int(demands),
        "available_candidates": int(candidates),
        "pending_approvals": int(pending_approvals),
        "incomplete_onboarding": int(incomplete_onboarding),
        "expiring_contracts": len(contracts),
        # uploaded documents plus the ID card / permit dates of the personnel file (F-29) ending within 60 days
        "expiring_documents": len(documents) + sum(len(expiring_items(e, today)) for e in employees),
        "aueg_reviews": sum(bool(row["flags"]) for row in aueg),
        "week_hours_to_check": week_hours_to_check,
    }


@router.get("/roster")
def roster(
    status: Optional[str] = Query("active"),
    year: Optional[int] = Query(None, ge=2000, le=2100),
    user: User = Depends(get_current_user),
    db=Depends(get_db),
):
    require_permission(user, "hr.roster.read")
    current_year = year or business_date().year
    year_start, year_end = date(current_year, 1, 1), date(current_year, 12, 31)
    today = business_date()
    people = _employees(db, user, status=status)
    ids = [person.id for person in people]
    if not ids:
        return []
    contracts = db.scalars(select(EmployeeContract).where(
        EmployeeContract.employee_id.in_(ids), EmployeeContract.status == "active"
    ).order_by(EmployeeContract.start_date.desc(), EmployeeContract.id.desc())).all()
    contract_by_employee = {}
    for contract in contracts:
        contract_by_employee.setdefault(contract.employee_id, contract)
    leave_rows = db.scalars(select(LeaveRecord).where(
        LeaveRecord.employee_id.in_(ids), LeaveRecord.start_date <= year_end, LeaveRecord.end_date >= year_start
    )).all()
    leave_by_employee = {}
    for row in leave_rows:
        bucket = leave_by_employee.setdefault(row.employee_id, {"used": 0.0, "pending": 0.0, "sick": 0.0})
        if row.leave_type == "urlaub" and row.status == "approved":
            bucket["used"] += float(row.days or 0)
        elif row.leave_type == "urlaub" and row.status == "pending":
            bucket["pending"] += float(row.days or 0)
        elif row.leave_type in ("krank", "kind_krank") and row.status == "approved":
            bucket["sick"] += float(row.days or 0)
    pending_requests = _pending_vacation_request_days(
        db, ids, current_year,
        {employee_id: int(contract.workdays_per_week or 5) for employee_id, contract in contract_by_employee.items()},
    )
    for employee_id, days in pending_requests.items():
        bucket = leave_by_employee.setdefault(employee_id, {"used": 0.0, "pending": 0.0, "sick": 0.0})
        bucket["pending"] += days
    adjustments = db.scalars(select(VacationBalanceAdjustment).where(
        VacationBalanceAdjustment.employee_id.in_(ids),
        VacationBalanceAdjustment.year == current_year,
        VacationBalanceAdjustment.status == "approved",
    )).all()
    vacation_adjustment = {}
    for adjustment in adjustments:
        vacation_adjustment[adjustment.employee_id] = vacation_adjustment.get(adjustment.employee_id, 0.0) + float(adjustment.days_delta or 0)
    tasks = db.scalars(select(EmployeeOnboardingTask).where(EmployeeOnboardingTask.employee_id.in_(ids))).all()
    task_counts = {}
    for task in tasks:
        row = task_counts.setdefault(task.employee_id, {"required": 0, "done": 0, "pending": 0})
        if task.required:
            row["required"] += 1
            if task.status in ("completed", "not_applicable"):
                row["done"] += 1
            else:
                row["pending"] += 1
    training = db.scalars(select(EmployeeTrainingRecord).where(EmployeeTrainingRecord.employee_id.in_(ids))).all()
    training_counts = {}
    for record in training:
        row = training_counts.setdefault(record.employee_id, {"total": 0, "expired": 0})
        row["total"] += 1
        if record.valid_until and record.valid_until < today:
            row["expired"] += 1
    work_permit_statuses = _work_authorization_statuses(db, ids, today)
    expiring_docs = db.scalars(select(EmployeeDocument).where(
        EmployeeDocument.employee_id.in_(ids), EmployeeDocument.is_deleted.is_(False),
        EmployeeDocument.valid_until.is_not(None),
        EmployeeDocument.valid_until <= today + timedelta(days=60),
    )).all()
    doc_counts = {}
    for doc in expiring_docs:
        doc_counts[doc.employee_id] = doc_counts.get(doc.employee_id, 0) + 1
    time_entries = db.scalars(select(TimeAccountEntry).where(
        TimeAccountEntry.employee_id.in_(ids), TimeAccountEntry.status == "approved",
        TimeAccountEntry.entry_date <= today,
    )).all()
    time_by_employee = {}
    for entry in time_entries:
        time_by_employee[entry.employee_id] = time_by_employee.get(entry.employee_id, 0.0) + float(entry.hours_delta or 0)
    week_start = today - timedelta(days=today.weekday() + 7)
    week_end = week_start + timedelta(days=7)
    ts_stmt = select(Timesheet.employee_id, Timesheet.work_date, func.sum(Timesheet.hours)).where(
        Timesheet.employee_id.in_(ids), Timesheet.approval_status == "booked",
        Timesheet.work_date >= week_start, Timesheet.work_date < week_end,
    )
    visible_warehouses = effective_warehouse_codes(db, user)
    if visible_warehouses is not None:
        ts_stmt = ts_stmt.where(Timesheet.warehouse_code.in_(visible_warehouses) if visible_warehouses else Timesheet.id == -1)
    ts_rows = db.execute(ts_stmt.group_by(Timesheet.employee_id, Timesheet.work_date)).all()
    week_hours, week_days = {}, {}
    for employee_id, work_date, hours in ts_rows:
        week_hours[employee_id] = week_hours.get(employee_id, 0.0) + float(hours or 0)
        week_days[employee_id] = week_days.get(employee_id, 0) + 1
    leave_week = db.scalars(select(LeaveRecord).where(
        LeaveRecord.employee_id.in_(ids), LeaveRecord.status == "approved",
        LeaveRecord.start_date < week_end, LeaveRecord.end_date >= week_start,
    )).all()
    leave_week_ids = {row.employee_id for row in leave_week}

    output = []
    for person in people:
        contract = contract_by_employee.get(person.id)
        vacation = leave_by_employee.get(person.id, {"used": 0.0, "pending": 0.0, "sick": 0.0})
        task = task_counts.get(person.id, {"required": 0, "done": 0, "pending": 0})
        train = training_counts.get(person.id, {"total": 0, "expired": 0})
        target = float(contract.weekly_hours or 0) if contract else None
        observed = week_hours.get(person.id, 0.0)
        if not contract:
            hours_status = "no_contract"
        elif person.id in leave_week_ids:
            hours_status = "leave_in_week"
        elif week_days.get(person.id, 0) < int(contract.workdays_per_week or 5):
            hours_status = "incomplete_timesheets"
        elif observed + 0.25 < target:
            hours_status = "review_below_contract"
        else:
            hours_status = "ok"
        entitlement = float(contract.vacation_days or 0) if contract else None
        adjustment = vacation_adjustment.get(person.id, 0.0)
        row = {
            "id": person.id,
            "emp_no": person.emp_no,
            "name": person.name,
            "phone": person.phone,
            "email": person.email,
            "source_type": person.source_type,
            "supplier_id": person.supplier_id,
            "biz_line": person.biz_line,
            "warehouse": person.primary_warehouse,
            "department": person.department,
            "position": person.position,
            "grade": person.grade,
            "status": person.status,
            "join_date": _date_value(person.join_date),
            "leave_date": _date_value(person.leave_date),
            "contract_type": contract.contract_type if contract else None,
            "contract_start": _date_value(contract.start_date) if contract else None,
            "contract_end": _date_value(contract.end_date) if contract else None,
            "weekly_hours": float(contract.weekly_hours) if contract else None,
            "workdays_per_week": int(contract.workdays_per_week or 5) if contract else None,
            "hourly_rate": float(person.hourly_rate) if person.hourly_rate is not None and user.role in {"admin", "hr", "fin"} else None,
            "vacation_entitlement": entitlement,
            "vacation_adjustment": adjustment,
            "vacation_used": round(vacation["used"], 2),
            "vacation_pending": round(vacation["pending"], 2),
            "vacation_remaining": round(entitlement + adjustment - vacation["used"], 2) if entitlement is not None else None,
            "onboarding_required": task["required"],
            "onboarding_done": task["done"],
            "onboarding_pending": task["pending"],
            "training_records": train["total"],
            "training_expired": train["expired"],
            "expiring_document_count": doc_counts.get(person.id, 0) + len(expiring_items(person, today)),
            "last_complete_week_hours": round(observed, 2),
            "last_complete_week_days": week_days.get(person.id, 0),
            "contract_hours_review": hours_status,
            "zeitkonto_manual_balance": round(time_by_employee.get(person.id, 0.0), 2),
            "payroll_data_status": "complete" if person.tax_id and person.social_security_no and person.iban else "review" if user.role in {"admin", "hr", "fin"} else None,
            # F-29: which items of the personnel data are still empty (labels only, no values); None for supplier staff
            "profile_missing": profile_missing(person),
            "work_authorization_status": work_permit_statuses.get(person.id, "missing"),
        }
        # 0.15 / R-P2: a sick day is health data (Art. 9 GDPR) — only HR gets the sick days. Everyone else (site
        # managers, team leaders, finance, warehouse, supplier accounts) gets no sick or absence figure at all: a
        # 「缺勤」 count of sick days alone is the same health figure under another label.
        if user.role in {"admin", "hr"}:
            row["sick_days"] = round(vacation["sick"], 2)
        if user.role not in {"admin", "hr"}:
            for key in ("phone", "email", "vacation_adjustment", "vacation_pending", "sick_days"):
                row.pop(key, None)
        if user.role not in {"admin", "hr", "fin"}:
            for key in ("hourly_rate", "payroll_data_status", "profile_missing", "vacation_entitlement", "vacation_used", "vacation_remaining", "zeitkonto_manual_balance"):
                row.pop(key, None)
        if user.role == "fin":
            for key in ("onboarding_required", "onboarding_done", "onboarding_pending", "training_records", "training_expired", "expiring_document_count"):
                row.pop(key, None)
        output.append(row)
    return output


@router.get("/feeds/{department}")
def department_feed(department: str, user: User = Depends(get_current_user), db=Depends(get_db)):
    if department == "operations":
        require_permission(user, "hr.feed.operations.read")
        fields = ["id", "emp_no", "name", "phone", "source_type", "supplier_id", "biz_line",
                  "warehouse", "position", "grade", "skills", "languages", "status", "join_date",
                  "work_authorization_status"]
    elif department == "finance":
        require_permission(user, "hr.feed.finance.read")
        fields = ["id", "emp_no", "name", "source_type", "supplier_id", "biz_line", "department",
                  "warehouse", "position", "grade", "settlement_type", "hourly_rate", "tax_mode",
                  "datev_pnr", "weekly_hours", "contract_start", "contract_end"]
    else:
        raise HTTPException(404, "Unknown department feed")
    people = _employees(db, user, status="active")
    items = []
    work_permit_statuses = _work_authorization_statuses(db, [person.id for person in people], business_date())
    for person in people:
        contract = _active_contract(db, person.id)
        base = {
            "id": person.id, "emp_no": person.emp_no, "name": person.name,
            "phone": person.phone, "source_type": person.source_type, "supplier_id": person.supplier_id,
            "biz_line": person.biz_line, "department": person.department, "warehouse": person.primary_warehouse,
            "position": person.position, "grade": person.grade, "skills": person.skills,
            "languages": person.languages, "status": person.status,
            "join_date": _date_value(person.join_date),
            "work_authorization_status": work_permit_statuses.get(person.id, "missing"),
            "settlement_type": person.settlement_type,
            "hourly_rate": float(person.hourly_rate) if person.hourly_rate is not None else None,
            "tax_mode": person.tax_mode, "datev_pnr": person.datev_pnr,
            "weekly_hours": float(contract.weekly_hours) if contract else None,
            "contract_start": _date_value(contract.start_date) if contract else None,
            "contract_end": _date_value(contract.end_date) if contract else None,
        }
        items.append({key: base.get(key) for key in fields})
    _record_access(db, user, department, "active workforce feed", fields, len(items))
    return {"department": department, "purpose": "active workforce planning / payroll preparation",
            "count": len(items), "fields": fields, "items": items}


@router.get("/access-logs")
def access_logs(limit: int = Query(100, ge=1, le=500), user: User = Depends(get_current_user), db=Depends(get_db)):
    require_permission(user, "hr.management.read")
    rows = db.scalars(select(HRDataAccessLog).order_by(HRDataAccessLog.created_at.desc()).limit(limit)).all()
    return [{
        "id": row.id, "actor": row.actor, "department": row.department, "purpose": row.purpose,
        "record_count": row.record_count, "fields": _json_or(row.fields_json, []),
        "created_at": row.created_at.isoformat() if row.created_at else None,
    } for row in rows]


@router.get("/prestart")
def prestart_overview(include_started: int = Query(0, ge=0, le=1), user: User = Depends(get_current_user), db=Depends(get_db)):
    """岗前准备: own site workers of the account's scope who have not clocked in yet (include_started=1: everybody) with
    what still stops their first shift (services/prestart), and other own newcomers whose statutory entry steps are not
    recorded. 人事 and 驻仓经理 work it off before the first day."""
    from backend.services import prestart
    from backend.services.access import business_date as today_
    if user.role not in PRESTART_SITE_ROLES:
        require_permission(user, "hr.onboarding.read")
    rows = db.scalars(scoped_employees(select(Employee).where(Employee.status == "active",
                                                              Employee.source_type == "own"), user)
                      .order_by(Employee.join_date.desc(), Employee.id.desc()).limit(400)).all()
    day = today_()
    items = []
    for person in rows:
        on_site = prestart.applies(db, person)
        statutory = prestart.statutory_items(db, person, day)      # Sofortmeldung, ID notice: also for office newcomers
        if not on_site and not statutory:
            continue
        has_started = prestart.started(db, person.id)
        if has_started and not include_started:
            continue
        missing = statutory + (prestart.open_items(db, person, max(day, person.join_date or day)) if on_site else [])
        items.append({"employee_id": person.id, "emp_no": person.emp_no, "name": person.name,
                      "warehouse": person.primary_warehouse, "position": person.position,
                      "join_date": person.join_date.isoformat() if person.join_date else None,
                      "started": has_started, "ready": not missing, "blockers": missing})
    # 入职材料 (F-47): how far each person's documents are — counts only, also for a site manager
    from backend.services.onboarding_docs import site_progress
    documents = site_progress(db, [row["employee_id"] for row in items])
    # 代交: the manager of the site, or who edits the personnel file (routers/onboarding_docs._for_person) — nobody else
    from backend.services.access import permissions as granted
    mine = granted(user)
    may_hand_in = user.role in PRESTART_SITE_ROLES or "*" in mine or {"personnel.read", "employees.write"} <= mine
    for row in items:
        row["documents"] = documents.get(row["employee_id"])
        if row["documents"] is not None and not may_hand_in:
            row["documents"]["can_hand_in"] = False
    items.sort(key=lambda r: (r["ready"], r["started"], r["join_date"] or "9999"))
    return {"items": items, "gate_enabled": prestart.gate_enabled(), "statutory_gate_enabled": prestart.statutory_gate_enabled(),
            "open": sum(1 for r in items if not r["ready"] and not r["started"])}


@router.get("/employees/{employee_id}/onboarding")
def get_onboarding(employee_id: int, user: User = Depends(get_current_user), db=Depends(get_db)):
    _prestart_scope(db, employee_id, user, "hr.onboarding.read")
    tasks = db.scalars(select(EmployeeOnboardingTask)
                       .where(EmployeeOnboardingTask.employee_id == employee_id)
                       .order_by(EmployeeOnboardingTask.due_date, EmployeeOnboardingTask.id)).all()
    return [{
        "id": task.id, "employee_id": task.employee_id, "task_code": task.task_code,
        "title": task.title, "category": task.category, "required": task.required,
        "status": task.status, "due_date": _date_value(task.due_date),
        "completed_at": task.completed_at.isoformat() if task.completed_at else None,
        "completed_by": task.completed_by, "document_id": task.document_id, "notes": task.notes,
    } for task in tasks]


@router.post("/employees/{employee_id}/onboarding/initialize", status_code=201)
def initialize_onboarding(employee_id: int, user: User = Depends(get_current_user), db=Depends(get_db)):
    employee = _prestart_scope(db, employee_id, user, "hr.onboarding.write")
    tasks = ensure_onboarding_tasks(db, employee, _actor(user))
    db.commit()
    return {"employee_id": employee.id, "tasks_created_or_available": len(tasks)}


@router.get("/employees/{employee_id}/readiness")
def get_employee_readiness(employee_id: int, user: User = Depends(get_current_user), db=Depends(get_db)):
    employee = _prestart_scope(db, employee_id, user, "hr.onboarding.read")
    return employee_assignment_readiness(db, employee.id, business_date())


class PPEIssueIn(BaseModel):
    item_code: str = Field(..., min_length=1, max_length=40)
    item_name: str = Field(..., min_length=1, max_length=120)
    size: Optional[str] = Field(default=None, max_length=30)
    quantity: int = Field(default=1, ge=1, le=1000)
    warehouse_code: Optional[str] = Field(default=None, max_length=10)
    issued_on: date
    required: bool = True
    notes: Optional[str] = None


class PPEIssueStatusIn(BaseModel):
    status: str


@router.get("/employees/{employee_id}/ppe-issues")
def get_ppe_issues(employee_id: int, user: User = Depends(get_current_user), db=Depends(get_db)):
    _prestart_scope(db, employee_id, user, "hr.onboarding.read")
    rows = db.scalars(select(EmployeePPEIssue).where(
        EmployeePPEIssue.employee_id == employee_id
    ).order_by(EmployeePPEIssue.issued_on.desc(), EmployeePPEIssue.id.desc())).all()
    return [{
        "id": row.id, "item_code": row.item_code, "item_name": row.item_name,
        "size": row.size, "quantity": row.quantity, "warehouse_code": row.warehouse_code,
        "issued_on": _date_value(row.issued_on), "status": row.status, "required": row.required,
        "acknowledged_at": row.acknowledged_at.isoformat() if row.acknowledged_at else None,
        "acknowledged_by": row.acknowledged_by, "issued_by": row.issued_by, "notes": row.notes,
    } for row in rows]


@router.post("/employees/{employee_id}/ppe-issues", status_code=201)
def issue_ppe(employee_id: int, body: PPEIssueIn, user: User = Depends(get_current_user), db=Depends(get_db)):
    _prestart_scope(db, employee_id, user, "hr.onboarding.write")
    row = EmployeePPEIssue(employee_id=employee_id, **body.model_dump(), status="issued", issued_by=_actor(user))
    db.add(row)
    db.commit()
    db.refresh(row)
    return {"id": row.id, "status": row.status}


@router.patch("/ppe-issues/{issue_id}")
def update_ppe_issue(issue_id: int, body: PPEIssueStatusIn,
                     user: User = Depends(get_current_user), db=Depends(get_db)):
    if body.status not in {"issued", "returned", "damaged", "lost", "replaced"}:
        raise HTTPException(400, "无效的安全用品状态")
    row = db.get(EmployeePPEIssue, issue_id)
    if row is None:
        raise HTTPException(404, "安全用品记录不存在")
    _prestart_scope(db, row.employee_id, user, "hr.onboarding.write")
    row.status = body.status
    if body.status != "issued":
        row.acknowledged_at = None
        row.acknowledged_by = None
    db.commit()
    return {"ok": True, "id": row.id, "status": row.status}


@router.post("/ppe-issues/{issue_id}/acknowledge")
def acknowledge_ppe(issue_id: int, body: Optional[dict] = Body(None), user: User = Depends(get_current_user), db=Depends(get_db)):
    """The receipt of protective equipment. The person confirms it on the phone; the site manager or HR may confirm it
    for them when they hand it over in person (owner, 2026-11-21: 不一定必须工人本人签 — some workers cannot use the
    phone), which is recorded as such and needs the explicit "in person" confirmation."""
    row = db.get(EmployeePPEIssue, issue_id)
    if row is None:
        raise HTTPException(404, "安全用品记录不存在")
    employee = db.get(Employee, row.employee_id)
    own = employee is not None and employee.user_id == user.id
    if not own:
        if user.role not in {"admin", "hr", "mgr"} | PRESTART_SITE_ROLES:
            raise HTTPException(403, "只有本人、驻仓经理或人事可以确认签收")
        _prestart_scope(db, row.employee_id, user, "hr.onboarding.write")
        if not (body or {}).get("in_person"):
            raise HTTPException(422, "代本人确认前，请确认用品已经当面交到本人手里")
    if row.status != "issued":
        raise HTTPException(409, "只有当前已发放的安全用品可以签收")
    if row.acknowledged_at is not None:   # a receipt is confirmed once; who and when stay as they were
        raise HTTPException(409, f"已经确认过了（{row.acknowledged_by}）")
    row.acknowledged_at = datetime.utcnow()
    row.acknowledged_by = _actor(user) if own else f"{_actor(user)}（当面交付，代本人确认）"
    db.commit()
    return {"ok": True, "id": row.id, "acknowledged_at": row.acknowledged_at.isoformat(), "acknowledged_by": row.acknowledged_by}


@router.get("/my/ppe-issues")
def my_ppe_issues(user: User = Depends(get_current_user), db=Depends(get_db)):
    """The person's own protective equipment, for the phone: what was handed out and whether the receipt is confirmed."""
    employee = db.scalar(select(Employee).where(Employee.user_id == user.id))
    if employee is None:
        return []
    rows = db.scalars(select(EmployeePPEIssue).where(EmployeePPEIssue.employee_id == employee.id, EmployeePPEIssue.status == "issued")
                      .order_by(EmployeePPEIssue.issued_on.desc(), EmployeePPEIssue.id.desc())).all()
    return [{"id": r.id, "item_name": r.item_name, "size": r.size, "quantity": r.quantity, "issued_on": r.issued_on.isoformat(),
             "required": r.required, "acknowledged_at": r.acknowledged_at.isoformat() + "Z" if r.acknowledged_at else None}
            for r in rows]


class OnboardingTaskUpdate(BaseModel):
    status: str
    notes: Optional[str] = None
    document_id: Optional[int] = None


@router.patch("/onboarding-tasks/{task_id}")
def update_onboarding_task(task_id: int, body: OnboardingTaskUpdate,
                           user: User = Depends(get_current_user), db=Depends(get_db)):
    if body.status not in {"pending", "completed", "not_applicable"}:
        raise HTTPException(400, "无效的入职任务状态")
    task = db.get(EmployeeOnboardingTask, task_id)
    if task is None:
        raise HTTPException(404, "入职任务不存在")
    _prestart_scope(db, task.employee_id, user, "hr.onboarding.write")
    if user.role in PRESTART_SITE_ROLES and task.task_code not in SITE_TASKS:
        raise HTTPException(403, "这项入职任务由人事办理（雇佣条款、工作许可、工资资料、即时申报）；驻仓经理办培训、安全用品、现场任务和证件告知")
    if user.role in PRESTART_SITE_ROLES and task.task_code in ENTRY_STEPS and "not_applicable" in (body.status, task.status):
        raise HTTPException(403, "证件告知选「不适用」由人事决定；驻仓经理只登记本人已经签收")
    if body.status == "not_applicable" and task.task_code in ENTRY_STEPS and len((body.notes or "").strip()) < 5:
        raise HTTPException(400, "这是法定手续：选「不适用」要先写明原因")
    if body.document_id is not None:
        doc = db.get(EmployeeDocument, body.document_id)
        if doc is None or doc.employee_id != task.employee_id or doc.is_deleted:
            raise HTTPException(404, "关联文件不存在")
        task.document_id = doc.id
    task.status = body.status
    task.notes = body.notes
    if body.status == "completed":
        task.completed_at = datetime.utcnow()
        task.completed_by = _actor(user)
    else:
        task.completed_at = None
        task.completed_by = None
    db.commit()
    return {"ok": True, "id": task.id, "status": task.status}


class TrainingIn(BaseModel):
    title: str = Field(..., min_length=1, max_length=180)
    category: str = "onboarding"
    completed_on: date
    valid_until: Optional[date] = None
    trainer: Optional[str] = None
    result: str = "completed"
    document_id: Optional[int] = None
    notes: Optional[str] = None


@router.get("/employees/{employee_id}/training")
def get_training(employee_id: int, user: User = Depends(get_current_user), db=Depends(get_db)):
    _prestart_scope(db, employee_id, user, "hr.training.read")
    rows = db.scalars(select(EmployeeTrainingRecord)
                      .where(EmployeeTrainingRecord.employee_id == employee_id)
                      .order_by(EmployeeTrainingRecord.completed_on.desc(), EmployeeTrainingRecord.id.desc())).all()
    return [{
        "id": row.id, "employee_id": row.employee_id, "title": row.title, "category": row.category,
        "completed_on": row.completed_on.isoformat(), "valid_until": _date_value(row.valid_until),
        "trainer": row.trainer, "result": row.result, "document_id": row.document_id, "notes": row.notes,
    } for row in rows]


@router.post("/employees/{employee_id}/training", status_code=201)
def create_training(employee_id: int, body: TrainingIn,
                    user: User = Depends(get_current_user), db=Depends(get_db)):
    employee = _prestart_scope(db, employee_id, user, "hr.training.write")
    if body.document_id:
        doc = db.get(EmployeeDocument, body.document_id)
        if doc is None or doc.employee_id != employee_id or doc.is_deleted:
            raise HTTPException(404, "培训证明文件不存在")
    record = EmployeeTrainingRecord(employee_id=employee_id, **body.model_dump(), created_by=_actor(user))
    db.add(record)
    normalized_category = body.category.lower()
    if normalized_category in {"safety", "workplace_safety"}:
        task_code = "workplace_safety"
    elif normalized_category in {"sop", "site_sop"}:
        task_code = "site_sop"
    elif normalized_category in {"clocking", "timekeeping", "zeitkonto"}:
        task_code = "clocking_training"
    else:
        task_code = None
    passed = body.result.lower() in {"passed", "pass", "completed", "bestanden"}
    if task_code:
        task = db.scalar(select(EmployeeOnboardingTask).where(
            EmployeeOnboardingTask.employee_id == employee_id,
            EmployeeOnboardingTask.task_code == task_code,
        ))
        if task:
            task.status = "completed" if passed else "pending"
            task.completed_at = datetime.utcnow() if passed else None
            task.completed_by = _actor(user) if passed else None
    db.add(EmployeeEvent(
        employee_id=employee_id, event_type="training", event_date=body.completed_on,
        title=f"培训完成：{body.title}",
        details=json.dumps({"category": body.category, "valid_until": _date_value(body.valid_until)}, ensure_ascii=False),
        created_by=_actor(user),
    ))
    db.commit()
    db.refresh(record)
    return {"id": record.id, "employee_id": employee.id, "title": record.title, "completed_on": record.completed_on.isoformat()}


class SourceEventIn(BaseModel):
    channel: str = Field(..., min_length=1, max_length=40)
    source_detail: Optional[str] = None
    action: str = "registered"
    occurred_on: date
    next_action_on: Optional[date] = None
    consent_status: str = "not_recorded"
    consent_recorded_on: Optional[date] = None
    consent_expires_on: Optional[date] = None
    notes: Optional[str] = None


@router.get("/candidates/{candidate_id}/source-events")
def candidate_source_events(candidate_id: int, user: User = Depends(get_current_user), db=Depends(get_db)):
    if user.role not in RECRUITMENT_ROLES:
        raise HTTPException(403, "Forbidden")
    candidate = db.get(TalentPool, candidate_id)
    if candidate is None:
        raise HTTPException(404, "候选人不存在")
    _require_candidate_scope(db, user, candidate)
    rows = db.scalars(select(TalentSourceEvent).where(
        TalentSourceEvent.candidate_id == candidate_id
    ).order_by(TalentSourceEvent.occurred_on.desc(), TalentSourceEvent.id.desc())).all()
    return [{
        "id": row.id, "candidate_id": row.candidate_id, "channel": row.channel,
        "source_detail": row.source_detail, "action": row.action, "occurred_on": row.occurred_on.isoformat(),
        "next_action_on": _date_value(row.next_action_on), "consent_status": row.consent_status,
        "consent_recorded_on": _date_value(row.consent_recorded_on),
        "consent_expires_on": _date_value(row.consent_expires_on), "notes": row.notes,
        "created_by": row.created_by,
    } for row in rows]


@router.post("/candidates/{candidate_id}/source-events", status_code=201)
def add_candidate_source_event(candidate_id: int, body: SourceEventIn,
                               user: User = Depends(get_current_user), db=Depends(get_db)):
    if user.role not in RECRUITMENT_ROLES:
        raise HTTPException(403, "Forbidden")
    candidate = db.get(TalentPool, candidate_id)
    if candidate is None:
        raise HTTPException(404, "候选人不存在")
    _require_candidate_scope(db, user, candidate)
    event = TalentSourceEvent(candidate_id=candidate_id, **body.model_dump(), created_by=_actor(user))
    db.add(event)
    candidate.source = body.channel
    candidate.source_detail = body.source_detail
    candidate.consent_status = body.consent_status
    candidate.consent_recorded_on = body.consent_recorded_on
    candidate.consent_expires_on = body.consent_expires_on
    candidate.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(event)
    return {"id": event.id, "candidate_id": candidate_id, "channel": event.channel, "action": event.action}


@router.get("/demand-matches")
def demand_matches(status: Optional[str] = Query(None), user: User = Depends(get_current_user), db=Depends(get_db)):
    if user.role not in RECRUITMENT_ROLES:
        raise HTTPException(403, "Forbidden")
    stmt = select(TalentDemandMatch, TalentPool, DispatchDemand).join(
        TalentPool, TalentPool.id == TalentDemandMatch.candidate_id
    ).join(DispatchDemand, DispatchDemand.id == TalentDemandMatch.demand_id)
    if status:
        stmt = stmt.where(TalentDemandMatch.status == status)
    visible = effective_warehouse_codes(db, user)
    if visible is not None:
        stmt = stmt.where(DispatchDemand.warehouse_code.in_(visible) if visible else DispatchDemand.id == -1)
    stmt = stmt.order_by(TalentDemandMatch.created_at.desc())
    output = []
    for match, candidate, demand in db.execute(stmt).all():
        try:
            _require_candidate_scope(db, user, candidate)
        except HTTPException:
            continue
        output.append({
            "id": match.id, "candidate_id": candidate.id, "candidate_name": candidate.name,
            "demand_id": demand.id, "demand_no": demand.demand_no, "warehouse_code": demand.warehouse_code,
            "position": demand.position, "match_score": match.match_score,
            "factors": _json_or(match.factors_json, []), "status": match.status,
            "created_at": match.created_at.isoformat() if match.created_at else None,
        })
    return output


@router.get("/position-grades")
def list_position_grades(user: User = Depends(get_current_user), db=Depends(get_db)):
    require_permission(user, "hr.compensation.read")
    rows = db.scalars(select(PositionGrade).order_by(PositionGrade.level, PositionGrade.code)).all()
    return [{
        "id": row.id, "code": row.code, "title": row.title, "career_track": row.career_track,
        "level": row.level, "competencies": row.competencies,
        "hourly_min": row.hourly_min, "hourly_max": row.hourly_max,
        "effective_from": _date_value(row.effective_from), "effective_until": _date_value(row.effective_until),
        "is_active": row.is_active, "notes": row.notes,
    } for row in rows]


class PositionGradeIn(BaseModel):
    code: str = Field(..., min_length=1, max_length=30)
    title: str = Field(..., min_length=1, max_length=120)
    career_track: Optional[str] = None
    level: int = Field(1, ge=1, le=30)
    competencies: Optional[str] = None
    hourly_min: Optional[float] = Field(None, ge=0)
    hourly_max: Optional[float] = Field(None, ge=0)
    effective_from: Optional[date] = None
    effective_until: Optional[date] = None
    is_active: bool = True
    notes: Optional[str] = None


@router.post("/position-grades", status_code=201)
def create_position_grade(body: PositionGradeIn, user: User = Depends(get_current_user), db=Depends(get_db)):
    require_permission(user, "hr.setup.write")
    if body.hourly_min is not None and body.hourly_max is not None and body.hourly_min > body.hourly_max:
        raise HTTPException(400, "薪酬区间下限不能高于上限")
    if db.scalar(select(PositionGrade.id).where(PositionGrade.code == body.code)):
        raise HTTPException(409, "职级编码已存在")
    row = PositionGrade(**body.model_dump(), created_by=_actor(user))
    db.add(row)
    db.commit()
    db.refresh(row)
    return {"id": row.id, "code": row.code, "title": row.title}


@router.put("/position-grades/{grade_id}")
def update_position_grade(grade_id: int, body: PositionGradeIn,
                          user: User = Depends(get_current_user), db=Depends(get_db)):
    require_permission(user, "hr.setup.write")
    row = db.get(PositionGrade, grade_id)
    if row is None:
        raise HTTPException(404, "职级不存在")
    if body.hourly_min is not None and body.hourly_max is not None and body.hourly_min > body.hourly_max:
        raise HTTPException(400, "薪酬区间下限不能高于上限")
    for key, value in body.model_dump().items():
        setattr(row, key, value)
    row.updated_at = datetime.utcnow()
    db.commit()
    return {"ok": True, "id": row.id}


@router.get("/compensation-structures")
def list_compensation_structures(user: User = Depends(get_current_user), db=Depends(get_db)):
    require_permission(user, "hr.compensation.read")
    rows = db.scalars(select(CompensationStructure).order_by(
        CompensationStructure.effective_from.desc(), CompensationStructure.code
    )).all()
    return [{
        "id": row.id, "code": row.code, "name": row.name, "grade_code": row.grade_code,
        "employment_type": row.employment_type, "currency": row.currency,
        "base_hourly_rate": row.base_hourly_rate, "components": _json_or(row.components_json, []),
        "tariff_reference": row.tariff_reference, "effective_from": row.effective_from.isoformat(),
        "effective_until": _date_value(row.effective_until), "is_active": row.is_active, "notes": row.notes,
    } for row in rows]


class CompensationStructureIn(BaseModel):
    code: str = Field(..., min_length=1, max_length=40)
    name: str = Field(..., min_length=1, max_length=160)
    grade_code: Optional[str] = None
    employment_type: str = "hourly"
    currency: str = "EUR"
    base_hourly_rate: float = Field(..., gt=0)
    components: list[dict] = Field(default_factory=list)
    tariff_reference: Optional[str] = None
    effective_from: date
    effective_until: Optional[date] = None
    is_active: bool = True
    notes: Optional[str] = None


@router.post("/compensation-structures", status_code=201)
def create_compensation_structure(body: CompensationStructureIn,
                                  user: User = Depends(get_current_user), db=Depends(get_db)):
    require_permission(user, "hr.setup.write")
    if body.effective_until and body.effective_until < body.effective_from:
        raise HTTPException(400, "生效结束日期早于开始日期")
    floor = _minimum_wage_floor(db, body.effective_from)
    if body.base_hourly_rate < floor:
        raise HTTPException(400, f"该生效日期的一般法定最低工资为 €{floor:.2f}/h")
    if db.scalar(select(CompensationStructure.id).where(CompensationStructure.code == body.code)):
        raise HTTPException(409, "薪酬结构编码已存在")
    data = body.model_dump(exclude={"components"})
    data["components_json"] = json.dumps(body.components, ensure_ascii=False)
    row = CompensationStructure(**data, created_by=_actor(user))
    db.add(row)
    db.commit()
    db.refresh(row)
    return {"id": row.id, "code": row.code, "name": row.name}


@router.put("/compensation-structures/{structure_id}")
def update_compensation_structure(structure_id: int, body: CompensationStructureIn,
                                  user: User = Depends(get_current_user), db=Depends(get_db)):
    require_permission(user, "hr.setup.write")
    row = db.get(CompensationStructure, structure_id)
    if row is None:
        raise HTTPException(404, "薪酬结构不存在")
    if body.effective_until and body.effective_until < body.effective_from:
        raise HTTPException(400, "生效结束日期早于开始日期")
    floor = _minimum_wage_floor(db, body.effective_from)
    if body.base_hourly_rate < floor:
        raise HTTPException(400, f"该生效日期的一般法定最低工资为 €{floor:.2f}/h")
    for key, value in body.model_dump(exclude={"components"}).items():
        setattr(row, key, value)
    row.components_json = json.dumps(body.components, ensure_ascii=False)
    row.updated_at = datetime.utcnow()
    db.commit()
    return {"ok": True, "id": row.id}


@router.get("/employees/{employee_id}/compensation")
def employee_compensation(employee_id: int, user: User = Depends(get_current_user), db=Depends(get_db)):
    _employee_scope(db, employee_id, user, "hr.compensation.read")
    rows = db.scalars(select(EmployeeCompensation).where(
        EmployeeCompensation.employee_id == employee_id
    ).order_by(EmployeeCompensation.effective_from.desc(), EmployeeCompensation.id.desc())).all()
    return [{
        "id": row.id, "structure_id": row.structure_id, "approval_id": row.approval_id,
        "grade_code": row.grade_code, "effective_from": row.effective_from.isoformat(),
        "effective_until": _date_value(row.effective_until), "base_hourly_rate": row.base_hourly_rate,
        "components": _json_or(row.components_json, []), "status": row.status,
        "notes": row.notes, "created_by": row.created_by,
    } for row in rows]


@router.get("/vacation-balances")
def vacation_balances(
    year: Optional[int] = Query(None, ge=2000, le=2100),
    employee_id: Optional[int] = None,
    user: User = Depends(get_current_user),
    db=Depends(get_db),
):
    require_permission(user, "hr.vacation.read")
    year = year or business_date().year
    if employee_id:
        people = [_employee_scope(db, employee_id, user, "hr.vacation.read")]
    else:
        people = _employees(db, user, status="active")
    ids = [row.id for row in people]
    if not ids:
        return []
    contracts = db.scalars(select(EmployeeContract).where(
        EmployeeContract.employee_id.in_(ids), EmployeeContract.status == "active"
    ).order_by(EmployeeContract.start_date.desc())).all()
    contract_map = {}
    for contract in contracts:
        contract_map.setdefault(contract.employee_id, contract)
    leaves = db.scalars(select(LeaveRecord).where(
        LeaveRecord.employee_id.in_(ids), LeaveRecord.leave_type == "urlaub",
        LeaveRecord.start_date <= date(year, 12, 31), LeaveRecord.end_date >= date(year, 1, 1),
    )).all()
    leave_map = {}
    for leave in leaves:
        key = leave.employee_id
        if leave.status == "approved":
            status = "used"
        elif leave.status in {"requested", "pending"}:
            status = "pending"
        else:
            continue  # rejected / cancelled requests don't reduce the balance
        bucket = leave_map.setdefault(key, {"used": 0.0, "pending": 0.0})
        bucket[status] += float(leave.days or 0)
    pending_requests = _pending_vacation_request_days(
        db, ids, year,
        {employee_id: int(contract.workdays_per_week or 5) for employee_id, contract in contract_map.items()},
    )
    for employee_id, days in pending_requests.items():
        bucket = leave_map.setdefault(employee_id, {"used": 0.0, "pending": 0.0})
        bucket["pending"] += days
    adjustments = db.scalars(select(VacationBalanceAdjustment).where(
        VacationBalanceAdjustment.employee_id.in_(ids), VacationBalanceAdjustment.year == year,
        VacationBalanceAdjustment.status == "approved",
    )).all()
    adjust_map = {}
    for row in adjustments:
        adjust_map[row.employee_id] = adjust_map.get(row.employee_id, 0.0) + float(row.days_delta or 0)
    entitlement = {person.id: _prorated_vacation(float(contract_map[person.id].vacation_days or 0), person, year)
                   for person in people if person.id in contract_map}
    return [{
        "employee_id": person.id, "emp_no": person.emp_no, "name": person.name,
        "warehouse": person.primary_warehouse, "year": year,
        "annual_entitlement": float(contract_map[person.id].vacation_days) if person.id in contract_map else None,
        "entitlement": entitlement.get(person.id),
        "adjustments": round(adjust_map.get(person.id, 0.0), 2),
        "used": round(leave_map.get(person.id, {}).get("used", 0.0), 2),
        "pending": round(leave_map.get(person.id, {}).get("pending", 0.0), 2),
        "remaining": round(entitlement[person.id] + adjust_map.get(person.id, 0.0)
                           - leave_map.get(person.id, {}).get("used", 0.0), 2)
        if person.id in contract_map else None,
    } for person in people]


class VacationAdjustmentIn(BaseModel):
    employee_id: int
    year: int = Field(..., ge=2000, le=2100)
    days_delta: float = Field(..., ge=-60, le=60)
    reason: str = Field(..., min_length=3, max_length=300)
    adjustment_type: str = "correction"

    @field_validator("days_delta")
    @classmethod
    def _non_zero(cls, value: float) -> float:
        if value == 0:
            raise ValueError("调整天数不能为 0")
        return value


@router.post("/vacation-adjustments", status_code=201)
def create_vacation_adjustment(body: VacationAdjustmentIn,
                               user: User = Depends(get_current_user), db=Depends(get_db)):
    employee = _employee_scope(db, body.employee_id, user, "hr.vacation.write")
    row = VacationBalanceAdjustment(
        **body.model_dump(), status="approved", approved_by=_actor(user), created_by=_actor(user)
    )
    db.add(row)
    db.add(EmployeeEvent(
        employee_id=employee.id, event_type="leave", event_date=business_date(),
        title=f"{body.year} 年假账户调整 {body.days_delta:+g} 天",
        details=json.dumps({"reason": body.reason, "adjustment_type": body.adjustment_type}, ensure_ascii=False),
        created_by=_actor(user),
    ))
    db.commit()
    db.refresh(row)
    return {"id": row.id, "employee_id": row.employee_id, "year": row.year, "days_delta": row.days_delta}


@router.get("/time-account-entries")
def time_account_entries(employee_id: Optional[int] = None, status: Optional[str] = None,
                         user: User = Depends(get_current_user), db=Depends(get_db)):
    require_permission(user, "hr.time.read")
    stmt = select(TimeAccountEntry).order_by(TimeAccountEntry.entry_date.desc(), TimeAccountEntry.id.desc())
    ids = list(db.scalars(scoped_employees(select(Employee.id), user)).all())
    if employee_id:
        _employee_scope(db, employee_id, user, "hr.time.read")
        stmt = stmt.where(TimeAccountEntry.employee_id == employee_id)
    else:
        stmt = stmt.where(TimeAccountEntry.employee_id.in_(ids) if ids else TimeAccountEntry.id == -1)
    if status:
        stmt = stmt.where(TimeAccountEntry.status == status)
    rows = db.scalars(stmt.limit(1000)).all()
    by_id = {row.id: row for row in db.scalars(select(Employee).where(Employee.id.in_({r.employee_id for r in rows}))).all()}
    return [{
        "id": row.id, "employee_id": row.employee_id,
        "employee_name": by_id[row.employee_id].name if row.employee_id in by_id else None,
        "emp_no": by_id[row.employee_id].emp_no if row.employee_id in by_id else None,
        "entry_date": row.entry_date.isoformat(), "entry_type": row.entry_type,
        "hours_delta": row.hours_delta, "reason": row.reason, "status": row.status,
        "created_by": row.created_by, "approved_by": row.approved_by,
    } for row in rows]


class TimeAccountEntryIn(BaseModel):
    employee_id: int
    entry_date: date
    entry_type: str = "adjustment"
    hours_delta: float = Field(..., ge=-200, le=200)
    reason: str = Field(..., min_length=3, max_length=300)

    @field_validator("entry_type")
    @classmethod
    def _not_points_conversion(cls, value: str) -> str:
        if value == POINTS_CONVERSION_ENTRY:
            raise ValueError("积分转换记录只能由奖励积分审批自动生成")
        return value

    @field_validator("hours_delta")
    @classmethod
    def _non_zero(cls, value: float) -> float:
        if value == 0:
            raise ValueError("调整小时数不能为 0")
        return value


@router.post("/time-account-entries", status_code=201)
def create_time_account_entry(body: TimeAccountEntryIn,
                              user: User = Depends(get_current_user), db=Depends(get_db)):
    _employee_scope(db, body.employee_id, user, "hr.time.write")
    row = TimeAccountEntry(**body.model_dump(), status="pending", created_by=_actor(user))
    db.add(row)
    db.commit()
    db.refresh(row)
    return {"id": row.id, "status": row.status}


class TimeAccountDecisionIn(BaseModel):
    status: str
    reason: Optional[str] = None


@router.post("/time-account-entries/{entry_id}/decision")
def decide_time_account_entry(entry_id: int, body: TimeAccountDecisionIn,
                              user: User = Depends(get_current_user), db=Depends(get_db)):
    if body.status not in {"approved", "rejected"}:
        raise HTTPException(400, "决策状态无效")
    require_permission(user, "hr.time.approve")
    row = db.get(TimeAccountEntry, entry_id)
    if row is None:
        raise HTTPException(404, "Zeitkonto 记录不存在")
    _employee_scope(db, row.employee_id, user, "hr.time.approve")
    if row.status != "pending":
        raise HTTPException(409, "该记录已处理")
    if row.created_by == _actor(user):
        raise HTTPException(403, "提交人不能审批自己的 Zeitkonto 调整")
    row.status = body.status
    row.approved_by = _actor(user)
    row.approved_at = datetime.utcnow()
    if body.reason:
        row.reason = f"{row.reason}；审批说明：{body.reason}"
    db.commit()
    return {"ok": True, "id": row.id, "status": row.status}


@router.get("/compliance/aueg")
def aueg_compliance(user: User = Depends(get_current_user), db=Depends(get_db)):
    require_permission(user, "hr.aueg.read")
    return _aueg_episodes(db, user)


class AuegRuleIn(BaseModel):
    customer_contract_id: int
    # 0.3: up to 18 months (§ 1 Abs. 1b S. 1 AÜG); more only with a stored collective agreement of the client's industry or a
    # works agreement based on it (§ 1 Abs. 1b S. 3 ff.) — extension_basis + the document (POST …/aueg-rules/{id}/document)
    max_assignment_months: int = Field(18, ge=1, le=36)
    extension_basis: Optional[str] = Field(None, pattern="^(tarifvertrag|betriebsvereinbarung)$")
    equal_pay_months: int = Field(9, ge=1, le=24)
    extended_equal_pay_months: Optional[int] = Field(None, ge=9, le=36)
    tariff_reference: Optional[str] = None
    reviewed_on: Optional[date] = None
    notes: Optional[str] = None


AUEG_STATUTORY_MAX_MONTHS = 18
AUEG_EXTENSION_BASES = {"tarifvertrag": "甲方行业的劳资协议（Tarifvertrag der Einsatzbranche）",
                        "betriebsvereinbarung": "基于该劳资协议的企业协议（Betriebsvereinbarung）"}


def aueg_effective_max_months(rule) -> int:
    """The maximum leasing period a rule may use: its own value up to 18, above 18 only with a stored agreement document
    (a rule saved before 0.3 with more than 18 months and no document counts as 18 — never changed in the table)."""
    if rule is None:
        return AUEG_STATUTORY_MAX_MONTHS
    months = int(rule.max_assignment_months or AUEG_STATUTORY_MAX_MONTHS)
    if months > AUEG_STATUTORY_MAX_MONTHS and not (rule.extension_document_id and rule.extension_basis):
        return AUEG_STATUTORY_MAX_MONTHS
    return months


@router.get("/compliance/aueg-rules")
def list_aueg_rules(user: User = Depends(get_current_user), db=Depends(get_db)):
    require_permission(user, "hr.aueg.read")
    rows = db.scalars(select(AuegComplianceRule).order_by(AuegComplianceRule.customer_contract_id)).all()
    return [{
        "id": row.id, "customer_contract_id": row.customer_contract_id,
        "max_assignment_months": row.max_assignment_months, "equal_pay_months": row.equal_pay_months,
        "effective_max_assignment_months": aueg_effective_max_months(row),
        "extension_basis": row.extension_basis, "has_extension_document": bool(row.extension_document_id),
        "extended_equal_pay_months": row.extended_equal_pay_months,
        "tariff_reference": row.tariff_reference, "reviewed_on": _date_value(row.reviewed_on),
        "notes": row.notes, "updated_by": row.updated_by,
    } for row in rows]


@router.post("/compliance/aueg-rules", status_code=201)
def save_aueg_rule(body: AuegRuleIn, user: User = Depends(get_current_user), db=Depends(get_db)):
    require_permission(user, "hr.aueg.write")
    if body.extended_equal_pay_months and (not body.tariff_reference or not body.reviewed_on or not body.notes):
        raise HTTPException(400, "扩展 equal-pay 规则需记录 Tarifvertrag、复核日期和适用说明")
    row = db.scalar(select(AuegComplianceRule).where(
        AuegComplianceRule.customer_contract_id == body.customer_contract_id
    ))
    if body.max_assignment_months > AUEG_STATUTORY_MAX_MONTHS:
        # 0.3 / A§3.2: more than 18 months only with the agreement document stored for this contract
        basis = body.extension_basis or (row.extension_basis if row is not None else None)
        if row is None or not row.extension_document_id or not basis:
            raise HTTPException(422, f"最长派遣月数超过 {AUEG_STATUTORY_MAX_MONTHS} 个月，必须先存甲方行业的劳资协议或基于它的企业协议文件"
                                     "（§ 1 Abs. 1b S. 3 ff. AÜG）：先上传协议文件并选依据，再保存月数；没有文件就按 18 个月")
    if row is None:
        row = AuegComplianceRule(customer_contract_id=body.customer_contract_id)
        db.add(row)
    for key, value in body.model_dump(exclude={"customer_contract_id", "extension_basis"}).items():
        setattr(row, key, value)
    if body.extension_basis:
        row.extension_basis = body.extension_basis
    row.updated_by = _actor(user)
    row.updated_at = datetime.utcnow()
    db.commit()
    return {"id": row.id, "customer_contract_id": row.customer_contract_id}


from fastapi import File, Form, UploadFile  # noqa: E402  (0.3: the agreement document upload below)


@router.post("/compliance/aueg-rules/{customer_contract_id}/document", status_code=201)
async def upload_aueg_rule_document(customer_contract_id: int, basis: str = Form(...), reference: Optional[str] = Form(None),
                                    file: UploadFile = File(...), user: User = Depends(get_current_user), db=Depends(get_db)):
    """0.3：存档放宽最长派遣期限的劳资协议或企业协议文件（之后才能把最长派遣月数设到 18 以上）。"""
    from backend.models.domain import CustomerContract
    from backend.services.file_store import store_upload
    require_permission(user, "hr.aueg.write")
    if basis not in AUEG_EXTENSION_BASES:
        raise HTTPException(422, "依据只能是 tarifvertrag（甲方行业的劳资协议）或 betriebsvereinbarung（基于它的企业协议）")
    if db.get(CustomerContract, customer_contract_id) is None:
        raise HTTPException(404, "甲方合同不存在")
    row = db.scalar(select(AuegComplianceRule).where(AuegComplianceRule.customer_contract_id == customer_contract_id))
    if row is None:
        row = AuegComplianceRule(customer_contract_id=customer_contract_id, max_assignment_months=AUEG_STATUTORY_MAX_MONTHS,
                                 equal_pay_months=9)
        db.add(row)
    blob = await store_upload(db, file, _actor(user))
    row.extension_document_id, row.extension_basis = blob.id, basis
    if reference:
        row.tariff_reference = reference[:160]
    row.updated_by = _actor(user)
    row.updated_at = datetime.utcnow()
    db.commit()
    return {"id": row.id, "customer_contract_id": customer_contract_id, "extension_basis": basis,
            "has_extension_document": True, "basis_label": AUEG_EXTENSION_BASES[basis]}


@router.get("/compliance/aueg-rules/{customer_contract_id}/document")
def download_aueg_rule_document(customer_contract_id: int, user: User = Depends(get_current_user), db=Depends(get_db)):
    require_permission(user, "hr.aueg.read")
    row = db.scalar(select(AuegComplianceRule).where(AuegComplianceRule.customer_contract_id == customer_contract_id))
    blob = db.get(FileBlob, row.extension_document_id) if row is not None and row.extension_document_id else None
    if blob is None:
        raise HTTPException(404, "没有存档的协议文件")
    return file_response(blob)


@router.get("/minimum-wages")
def list_minimum_wages(user: User = Depends(get_current_user), db=Depends(get_db)):
    require_permission(user, "hr.minimum_wage.read")
    rows = db.scalars(select(MinimumWageRule).order_by(
        MinimumWageRule.scope, MinimumWageRule.effective_from.desc()
    )).all()
    return [{
        "id": row.id, "scope": row.scope, "applies_to": row.applies_to or "all", "hourly_rate": row.hourly_rate,
        "effective_from": row.effective_from.isoformat(), "effective_until": _date_value(row.effective_until),
        "source_url": row.source_url, "verified_on": _date_value(row.verified_on), "notes": row.notes,
    } for row in rows]


class MinimumWageRuleIn(BaseModel):
    scope: str = Field("DE_GENERAL", min_length=2, max_length=40)

    @field_validator("scope")
    @classmethod
    def _upper_scope(cls, value: str) -> str:
        return value.strip().upper()

    # all: every employee (statutory MiLoG); aueg: Rental 579 agency workers only, every day of the employment
    # (Lohnuntergrenze for all of them; scope GVP_<grade>: only for that grade)
    applies_to: str = Field("all", pattern=r"^(all|aueg)$")
    hourly_rate: float = Field(..., gt=0)
    effective_from: date
    effective_until: Optional[date] = None
    source_url: Optional[str] = None
    verified_on: Optional[date] = None
    notes: Optional[str] = None


def _check_wage_scope(body: MinimumWageRuleIn) -> None:
    if body.applies_to == "aueg" and body.scope == "DE_GENERAL":
        raise HTTPException(400, "仅派遣适用的规则（集体合同工资）请用自己的范围名，例如 GVP_EG1；DE_GENERAL 是法定最低工资")
    if body.applies_to == "all" and body.scope.startswith("GVP"):
        raise HTTPException(400, "GVP 集体合同只适用于派遣员工，请把适用对象选为「仅派遣」")


@router.post("/minimum-wages", status_code=201)
def create_minimum_wage_rule(body: MinimumWageRuleIn,
                             user: User = Depends(get_current_user), db=Depends(get_db)):
    require_permission(user, "hr.minimum_wage.write")
    _check_wage_scope(body)
    if body.effective_until and body.effective_until < body.effective_from:
        raise HTTPException(400, "生效结束日期早于开始日期")
    interval_end = body.effective_until or date.max
    overlap = db.scalar(select(MinimumWageRule.id).where(
        MinimumWageRule.scope == body.scope,
        MinimumWageRule.effective_from <= interval_end,
        or_(MinimumWageRule.effective_until.is_(None), MinimumWageRule.effective_until >= body.effective_from),
    ))
    if overlap:
        raise HTTPException(409, "该适用范围的生效日期与现有规则重叠")
    row = MinimumWageRule(**body.model_dump(), created_by=_actor(user))
    db.add(row)
    db.commit()
    db.refresh(row)
    return {"id": row.id, "scope": row.scope, "hourly_rate": row.hourly_rate}


@router.put("/minimum-wages/{rule_id}")
def update_minimum_wage_rule(rule_id: int, body: MinimumWageRuleIn,
                             user: User = Depends(get_current_user), db=Depends(get_db)):
    require_permission(user, "hr.minimum_wage.write")
    row = db.get(MinimumWageRule, rule_id)
    if row is None:
        raise HTTPException(404, "工资底线规则不存在")
    _check_wage_scope(body)
    if body.effective_until and body.effective_until < body.effective_from:
        raise HTTPException(400, "生效结束日期早于开始日期")
    interval_end = body.effective_until or date.max
    overlap = db.scalar(select(MinimumWageRule.id).where(
        MinimumWageRule.scope == body.scope,
        MinimumWageRule.id != row.id,
        MinimumWageRule.effective_from <= interval_end,
        or_(MinimumWageRule.effective_until.is_(None), MinimumWageRule.effective_until >= body.effective_from),
    ))
    if overlap:
        raise HTTPException(409, "该适用范围的生效日期与现有规则重叠")
    for key, value in body.model_dump().items():
        setattr(row, key, value)
    db.commit()
    return {"ok": True, "id": row.id}

DEPARTMENT_DOCUMENT_CATEGORIES = {
    "operations": {"certificate", "training"},
    "finance": {"contract", "amendment", "salary"},
}


def _department_document_permission(department: str) -> str:
    if department not in DEPARTMENT_DOCUMENT_CATEGORIES:
        raise HTTPException(404, "Unknown department document channel")
    return "hr.feed.operations.read" if department == "operations" else "hr.feed.finance.read"


@router.get("/employees/{employee_id}/documents")
def department_employee_documents(
    employee_id: int,
    department: str = Query(..., pattern="^(operations|finance)$"),
    user: User = Depends(get_current_user),
    db=Depends(get_db),
):
    permission = _department_document_permission(department)
    employee = _employee_scope(db, employee_id, user, permission)
    categories = DEPARTMENT_DOCUMENT_CATEGORIES[department]
    rows = db.scalars(select(EmployeeDocument).where(
        EmployeeDocument.employee_id == employee.id,
        EmployeeDocument.category.in_(categories),
        EmployeeDocument.is_deleted.is_(False),
    ).order_by(EmployeeDocument.created_at.desc())).all()
    if user.role not in {"admin", "hr"}:
        # 0.15: a sick note filed as 「certificate」 is not an operations document
        from backend.routers.personnel import sick_leave_refs
        sick_events, sick_approvals = sick_leave_refs(db, [employee.id])
        rows = [r for r in rows if r.event_id not in sick_events and r.approval_id not in sick_approvals]
    _record_access(db, user, department, f"employee documents:{employee.id}",
                   ["employee_document_id", "category", "title", "valid_until"], len(rows))
    return [{
        "id": row.id, "employee_id": employee.id, "emp_no": employee.emp_no,
        "title": row.title, "category": row.category,
        "valid_until": _date_value(row.valid_until),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "download_url": f"/api/v1/hr/documents/{row.id}/file?department={department}",
    } for row in rows]


@router.get("/documents/{document_id}/file")
def download_department_document(
    document_id: int,
    department: str = Query(..., pattern="^(operations|finance)$"),
    inline: bool = False,
    user: User = Depends(get_current_user),
    db=Depends(get_db),
):
    permission = _department_document_permission(department)
    document = db.get(EmployeeDocument, document_id)
    if document is None or document.is_deleted:
        raise HTTPException(404, "文件不存在")
    _employee_scope(db, document.employee_id, user, permission)
    if document.category not in DEPARTMENT_DOCUMENT_CATEGORIES[department]:
        raise HTTPException(403, "这类文件不能通过这个部门渠道下载")
    if user.role not in {"admin", "hr"}:
        from backend.routers.personnel import is_sick_document
        if is_sick_document(db, document):
            raise HTTPException(404, "文件不存在")   # 0.15: a sick note stays with HR (same answer as a missing file)
    blob = db.get(FileBlob, document.file_id)
    if blob is None:
        raise HTTPException(404, "文件内容不存在")
    _record_access(db, user, department, f"document download:{document.category}",
                   ["employee_document_id", "category", "title"], 1)
    return file_response(blob, inline=inline)


@router.get("/documents/archive")
def archived_documents(limit: int = Query(200, ge=1, le=1000),
                       user: User = Depends(get_current_user), db=Depends(get_db)):
    require_permission(user, "personnel.read")
    stmt = scoped_employees(
        select(EmployeeDocument, Employee.emp_no, Employee.name)
        .join(Employee, Employee.id == EmployeeDocument.employee_id)
        .where(EmployeeDocument.is_deleted.is_(True))
        .order_by(EmployeeDocument.deleted_at.desc(), EmployeeDocument.id.desc()),
        user,
    )
    return [{
        "id": document.id, "employee_id": document.employee_id, "emp_no": emp_no,
        "employee_name": name, "category": document.category, "title": document.title,
        "valid_until": _date_value(document.valid_until),
        "deleted_by": document.deleted_by,
        "deleted_at": document.deleted_at.isoformat() if document.deleted_at else None,
    } for document, emp_no, name in db.execute(stmt.limit(limit)).all()]


@router.post("/documents/{document_id}/restore")
def restore_archived_document(document_id: int, user: User = Depends(get_current_user), db=Depends(get_db)):
    require_permission(user, "personnel.read")
    require_permission(user, "employees.write")
    document = db.get(EmployeeDocument, document_id)
    if document is None or not document.is_deleted:
        raise HTTPException(404, "Archived document not found")
    employee = _employee_scope(db, document.employee_id, user, "employees.write")
    document.is_deleted = False
    document.deleted_by = None
    document.deleted_at = None
    db.add(EmployeeEvent(
        employee_id=employee.id, event_type="document", event_date=business_date(),
        title=f"恢复归档文件：{document.title}",
        details=json.dumps({"document_id": document.id}, ensure_ascii=False),
        created_by=_actor(user),
    ))
    db.commit()
    return {"ok": True, "id": document.id}



def _overtime_period_range(period: str) -> tuple[date, date]:
    try:
        year_text, month_text = period.split("-", 1)
        year, month = int(year_text), int(month_text)
        if len(year_text) != 4 or len(month_text) != 2 or not (2000 <= year <= 2100 and 1 <= month <= 12):
            raise ValueError
    except (AttributeError, TypeError, ValueError):
        raise HTTPException(400, "月份格式必须为 YYYY-MM")
    start = date(year, month, 1)
    end = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    return start, end


def _overtime_roster(db, user: User) -> list[Employee]:
    require_permission(user, "hr.overtime.read")
    rows = db.scalars(scoped_employees(select(Employee).where(Employee.source_type == "own"), user)
                      .order_by(Employee.name, Employee.id)).all()
    return rows


def _overtime_hours(db, user: User, employee_ids: list[int], start: date, end: date) -> dict[int, tuple[float, int]]:
    if not employee_ids:
        return {}
    stmt = select(
        Timesheet.employee_id,
        func.coalesce(func.sum(Timesheet.hours), 0.0),
        func.count(Timesheet.id),
    ).where(
        Timesheet.employee_id.in_(employee_ids),
        Timesheet.approval_status == "booked",
        Timesheet.work_date >= start,
        Timesheet.work_date < end,
    )
    # Points belong to the (already scoped) employee's whole month, so the calculating and the
    # approving user always see the same hours regardless of their own warehouse scope.
    return {
        int(employee_id): (float(hours or 0), int(count or 0))
        for employee_id, hours, count in db.execute(
            stmt.group_by(Timesheet.employee_id)
        ).all()
    }


OVERTIME_SETTLEMENTS = ("zeitkonto", "points")
POINTS_CONVERSION_ENTRY = "points_conversion"


class OvertimeMonthlyRuleIn(BaseModel):
    employee_id: int
    period: str = Field(..., min_length=7, max_length=7)
    contracted_hours: float = Field(..., ge=0, le=400)
    # Each employee chooses per month: hours beyond the contract stay in the Zeitkonto or become points.
    settlement: str = "points"
    conversion_base: Optional[float] = Field(None, ge=0, le=1000)
    notes: Optional[str] = Field(None, max_length=1000)

    @field_validator("settlement")
    @classmethod
    def _settlement(cls, value: str) -> str:
        if value not in OVERTIME_SETTLEMENTS:
            raise ValueError("结算方式必须为 zeitkonto 或 points")
        return value


class OvertimeRewardDecisionIn(BaseModel):
    status: str
    reason: Optional[str] = Field(None, max_length=1000)


@router.get("/overtime-rewards")
def overtime_rewards(
    period: str = Query(..., min_length=7, max_length=7),
    user: User = Depends(get_current_user),
    db=Depends(get_db),
):
    """Reward points from hours beyond the contract; per month either points or Zeitkonto, never both."""
    start, end = _overtime_period_range(period)
    employees = _overtime_roster(db, user)
    ids = [employee.id for employee in employees]
    actual = _overtime_hours(db, user, ids, start, end)
    rules = db.scalars(select(OvertimeMonthlyRule).where(
        OvertimeMonthlyRule.employee_id.in_(ids or [-1]),
        OvertimeMonthlyRule.period == period,
    )).all()
    rules_by_employee = {row.employee_id: row for row in rules}
    previous_rules = {}
    for row in db.scalars(select(OvertimeMonthlyRule).where(
        OvertimeMonthlyRule.employee_id.in_(ids or [-1]),
        OvertimeMonthlyRule.period < period,
    ).order_by(OvertimeMonthlyRule.period.desc())).all():
        previous_rules.setdefault(row.employee_id, row)
    accruals = db.scalars(select(MonthlyRewardPointAccrual).where(
        MonthlyRewardPointAccrual.employee_id.in_(ids or [-1]),
        MonthlyRewardPointAccrual.period == period,
    )).all()
    accrual_by_employee = {row.employee_id: row for row in accruals}
    lifetime_rows = db.execute(select(
        MonthlyRewardPointAccrual.employee_id,
        func.coalesce(func.sum(MonthlyRewardPointAccrual.reward_points), 0.0),
    ).where(
        MonthlyRewardPointAccrual.employee_id.in_(ids or [-1]),
        MonthlyRewardPointAccrual.status == "approved",
    ).group_by(MonthlyRewardPointAccrual.employee_id)).all()
    lifetime_points = {employee_id: float(points or 0) for employee_id, points in lifetime_rows}

    contracts = db.scalars(select(EmployeeContract).where(
        EmployeeContract.employee_id.in_(ids or [-1]),
        EmployeeContract.start_date < end,
        or_(EmployeeContract.end_date.is_(None), EmployeeContract.end_date >= start),
        EmployeeContract.status.in_(["active", "amended", "ended"]),
    ).order_by(EmployeeContract.employee_id, EmployeeContract.start_date.desc(), EmployeeContract.id.desc())).all()
    contract_by_employee = {}
    for contract in contracts:
        contract_by_employee.setdefault(contract.employee_id, contract)

    result = []
    for employee in employees:
        rule = rules_by_employee.get(employee.id)
        accrual = accrual_by_employee.get(employee.id)
        actual_hours, source_count = actual.get(employee.id, (0.0, 0))
        contract = contract_by_employee.get(employee.id)
        default_target = None
        if contract:
            month_days = (end - start).days
            covered_start = max(start, contract.start_date)
            covered_end = min(end, contract.end_date or (end - timedelta(days=1)))
            if covered_end >= covered_start:
                fraction = ((covered_end - covered_start).days + 1) / month_days
                default_target = round(float(contract.weekly_hours or 0) * 52 / 12 * fraction, 2)
        previous = previous_rules.get(employee.id)
        contracted = rule.contracted_hours if rule else None
        settlement = rule.settlement if rule else None
        base = rule.conversion_base if rule and settlement == "points" else None
        overtime = max(0.0, actual_hours - contracted) if contracted is not None else None
        preview_points = round(overtime * base, 2) if overtime is not None and base is not None else None
        if accrual and accrual.status != "cancelled":
            status = accrual.status
        elif rule:
            status = "zeitkonto" if settlement == "zeitkonto" else "configured"
        else:
            status = "not_configured"
        result.append({
            "employee_id": employee.id,
            "emp_no": employee.emp_no,
            "employee_name": employee.name,
            "warehouse": employee.primary_warehouse,
            "period": period,
            "default_contracted_hours": default_target,
            "contracted_hours": contracted,
            "conversion_base": base,
            "settlement": settlement,
            "default_settlement": previous.settlement if previous else "zeitkonto",
            "default_conversion_base": previous.conversion_base if previous and previous.settlement == "points" else None,
            "actual_hours": round(actual_hours, 2),
            "source_timesheet_count": source_count,
            "overtime_hours": round(overtime, 2) if overtime is not None else None,
            "reward_points": accrual.reward_points if accrual and accrual.status != "cancelled" else preview_points,
            "lifetime_reward_points": round(lifetime_points.get(employee.id, 0.0), 2),
            "status": status,
            "calculated_by": accrual.calculated_by if accrual else None,
            "approved_by": accrual.approved_by if accrual else None,
            "rule_notes": rule.notes if rule else None,
            "decision_note": accrual.decision_note if accrual else None,
        })
    return result


@router.put("/overtime-reward-rules")
def save_overtime_reward_rule(
    body: OvertimeMonthlyRuleIn,
    user: User = Depends(get_current_user),
    db=Depends(get_db),
):
    require_permission(user, "hr.overtime.configure")
    start, _ = _overtime_period_range(body.period)
    employee = _employee_scope(db, body.employee_id, user, "hr.overtime.configure")
    if employee.source_type != "own":
        raise HTTPException(400, "公司奖励积分仅适用于本公司自有员工")
    existing_accrual = db.scalar(select(MonthlyRewardPointAccrual).where(
        MonthlyRewardPointAccrual.employee_id == employee.id,
        MonthlyRewardPointAccrual.period == body.period,
    ))
    if existing_accrual and existing_accrual.status == "approved":
        raise HTTPException(409, "已批准的月份已锁定；如需修正，请提交单独的冲正记录")
    if body.settlement == "points" and body.conversion_base is None:
        raise HTTPException(400, "选择奖励积分时必须填写积分转化系数")
    conversion_base = body.conversion_base if body.settlement == "points" else 0.0
    if existing_accrual and existing_accrual.status in ("pending", "stale", "rejected") and body.settlement == "zeitkonto":
        existing_accrual.status = "cancelled"
        existing_accrual.decision_note = "本月改为计入 Zeitkonto，不发放积分"
    elif existing_accrual and existing_accrual.status == "pending":
        existing_accrual.status = "stale"
        existing_accrual.decision_note = "本月规则已变更，需要重新计算后再审批"
    row = db.scalar(select(OvertimeMonthlyRule).where(
        OvertimeMonthlyRule.employee_id == employee.id,
        OvertimeMonthlyRule.period == body.period,
    ))
    if row is None:
        row = OvertimeMonthlyRule(
            employee_id=employee.id,
            period=body.period,
            contracted_hours=body.contracted_hours,
            settlement=body.settlement,
            conversion_base=conversion_base,
            notes=body.notes,
            created_by=_actor(user),
            updated_by=_actor(user),
        )
        db.add(row)
    else:
        row.contracted_hours = body.contracted_hours
        row.settlement = body.settlement
        row.conversion_base = conversion_base
        row.notes = body.notes
        row.updated_by = _actor(user)
    db.commit()
    db.refresh(row)
    return {"id": row.id, "employee_id": row.employee_id, "period": row.period,
            "contracted_hours": row.contracted_hours, "settlement": row.settlement,
            "conversion_base": row.conversion_base}


@router.post("/overtime-rewards/calculate")
def calculate_overtime_reward_points(
    period: str = Query(..., min_length=7, max_length=7),
    user: User = Depends(get_current_user),
    db=Depends(get_db),
):
    require_permission(user, "hr.overtime.calculate")
    start, end = _overtime_period_range(period)
    employees = _overtime_roster(db, user)
    employee_by_id = {employee.id: employee for employee in employees}
    ids = list(employee_by_id)
    actual = _overtime_hours(db, user, ids, start, end)
    rules = db.scalars(select(OvertimeMonthlyRule).where(
        OvertimeMonthlyRule.employee_id.in_(ids or [-1]),
        OvertimeMonthlyRule.period == period,
        OvertimeMonthlyRule.settlement == "points",
    )).all()
    updated = 0
    for rule in rules:
        accrual = db.scalar(select(MonthlyRewardPointAccrual).where(
            MonthlyRewardPointAccrual.employee_id == rule.employee_id,
            MonthlyRewardPointAccrual.period == period,
        ))
        if accrual and accrual.status == "approved":
            continue
        hours, count = actual.get(rule.employee_id, (0.0, 0))
        overtime = max(0.0, hours - float(rule.contracted_hours))
        points = round(overtime * float(rule.conversion_base), 2)
        if accrual is None:
            accrual = MonthlyRewardPointAccrual(
                employee_id=rule.employee_id,
                period=period,
                contracted_hours=rule.contracted_hours,
                approved_hours=hours,
                overtime_hours=overtime,
                conversion_base=rule.conversion_base,
                reward_points=points,
                source_timesheet_count=count,
                status="pending",
                calculated_by=_actor(user),
            )
            db.add(accrual)
        else:
            accrual.contracted_hours = rule.contracted_hours
            accrual.approved_hours = hours
            accrual.overtime_hours = overtime
            accrual.conversion_base = rule.conversion_base
            accrual.reward_points = points
            accrual.source_timesheet_count = count
            accrual.status = "pending"
            accrual.calculated_by = _actor(user)
            accrual.approved_by = None
            accrual.approved_at = None
            accrual.decision_note = None
        updated += 1
    db.commit()
    return {"period": period, "calculated": updated, "status": "pending",
            "points_are_payroll_or_zeitkonto_hours": False}


@router.post("/overtime-rewards/{employee_id}/{period}/decision")
def decide_overtime_reward_points(
    employee_id: int,
    period: str,
    body: OvertimeRewardDecisionIn,
    user: User = Depends(get_current_user),
    db=Depends(get_db),
):
    require_permission(user, "hr.overtime.approve")
    _overtime_period_range(period)
    if body.status not in {"approved", "rejected"}:
        raise HTTPException(400, "决策状态必须为 approved 或 rejected")
    if body.status == "rejected" and not (body.reason or "").strip():
        raise HTTPException(400, "驳回时必须填写原因")
    _employee_scope(db, employee_id, user, "hr.overtime.approve")
    accrual = db.scalar(select(MonthlyRewardPointAccrual).where(
        MonthlyRewardPointAccrual.employee_id == employee_id,
        MonthlyRewardPointAccrual.period == period,
    ))
    if accrual is None:
        raise HTTPException(404, "该员工该月尚无积分计算记录")
    if accrual.status != "pending":
        raise HTTPException(409, "该积分记录已处理或需要重新计算")
    current_hours, current_count = _overtime_hours(db, user, [employee_id], *(_overtime_period_range(period))).get(employee_id, (0.0, 0))
    if round(current_hours, 2) != round(float(accrual.approved_hours), 2) or current_count != accrual.source_timesheet_count:
        raise HTTPException(409, "批准工时在计算后已变化，请重新计算积分")
    if accrual.calculated_by == _actor(user):
        raise HTTPException(403, "积分计算人不能审批自己的计算结果")
    rule = db.scalar(select(OvertimeMonthlyRule).where(
        OvertimeMonthlyRule.employee_id == employee_id, OvertimeMonthlyRule.period == period,
    ))
    if body.status == "approved" and (rule is None or rule.settlement != "points"):
        raise HTTPException(409, "该员工本月合同外工时计入 Zeitkonto，不能再发放积分")
    accrual.status = body.status
    accrual.approved_by = _actor(user)
    accrual.approved_at = datetime.utcnow()
    accrual.decision_note = (body.reason or "").strip() or None
    if body.status == "approved" and accrual.overtime_hours > 0:
        # The converted hours leave the Zeitkonto in the same transaction, so no hour counts twice.
        _, end = _overtime_period_range(period)
        db.add(TimeAccountEntry(
            employee_id=employee_id, entry_date=end - timedelta(days=1),
            entry_type=POINTS_CONVERSION_ENTRY, hours_delta=-round(float(accrual.overtime_hours), 2),
            reason=f"{period} 合同外工时 {accrual.overtime_hours:g}h 已转为奖励积分 {accrual.reward_points:g} 分",
            status="approved", created_by=accrual.calculated_by,
            approved_by=_actor(user), approved_at=accrual.approved_at,
        ))
    db.commit()
    return {"ok": True, "employee_id": employee_id, "period": period, "status": accrual.status}
