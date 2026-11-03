"""
Apply terminations whose last working day has passed.

A termination approved with a future last day keeps the employee active and the contract running
until that day (notice period). This job — run at startup and hourly — then marks the employee
inactive, ends the contracts and, if requested at approval time, deactivates the login.
The same loop applies salary changes that were approved with a future effective date, switches the pay
model of contracts signed before they start (training contract → allowance, Übernahme → hourly) on the start
date (§ 17 Abs. 1, § 18 Abs. 1 BBiG), switches the employee's employer company to the employer of the contract that
starts today (a new employment relationship with a sister GmbH), anchors
the working-time journal once a day and issues last month's working-time statements.
"""
from __future__ import annotations
import json
import threading
import time
from sqlalchemy import select
from backend.services.access import business_date

_STARTED = False


def apply_due_terminations(db) -> int:
    from backend.models.employee import Employee
    from backend.models.personnel import EmployeeContract, EmployeeEvent
    from backend.models.user import User

    today = business_date()
    changed = 0
    for emp in db.scalars(select(Employee).where(Employee.status == "active", Employee.leave_date.is_not(None),
                                                 Employee.leave_date <= today)).all():
        emp.status = "inactive"
        for contract in db.scalars(select(EmployeeContract).where(EmployeeContract.employee_id == emp.id,
                                                                  EmployeeContract.status == "active")):
            contract.status = "ended"
            if not contract.end_date or contract.end_date > emp.leave_date:
                contract.end_date = emp.leave_date
        if emp.user_id:
            event = db.scalar(select(EmployeeEvent).where(EmployeeEvent.employee_id == emp.id,
                                                          EmployeeEvent.event_type == "termination")
                              .order_by(EmployeeEvent.id.desc()))
            details = json.loads(event.details) if event and event.details else {}
            linked = db.get(User, emp.user_id)
            if linked:
                linked.account_category = "terminated"
                if details.get("deactivate_login", True):
                    linked.is_active = False
        changed += 1
    if changed:
        db.commit()
    return changed


def purge_clock_locations(db) -> int:
    """Data minimisation: drop booking coordinates after ``clock_location_retention_days``;
    the booking itself (time, warehouse) is kept for the statutory retention period."""
    from datetime import timedelta
    from backend.models.clock import ClockEvent
    from backend.services import settings_store

    days = int(settings_store.get("clock_location_retention_days") or 0)
    if days <= 0:
        return 0
    cutoff = business_date() - timedelta(days=days)
    rows = db.scalars(select(ClockEvent).where(ClockEvent.work_date < cutoff,
                                               ClockEvent.latitude.is_not(None)).limit(5000)).all()
    for row in rows:
        row.latitude = row.longitude = row.accuracy_m = None
    if rows:
        db.commit()
    return len(rows)


def _run_due_jobs(db) -> None:
    from backend.routers.personnel import apply_due_contract_pay, apply_due_employers, apply_due_salary_changes
    from backend.routers.staff_changes import apply_due_staff_changes
    from backend.services.time_anchor import anchor_if_due
    from backend.services.clock_drafts import draft_due_from_clock
    from backend.services.time_statements import generate_due_statements
    from backend.routers.referrals import remind_due_milestones
    from backend.services.wage_policy import remind_due as remind_wage_policy
    from backend.services.short_term import remind_due as remind_short_term
    from backend.services.compliance_hub import remind_due as remind_compliance
    from backend.services.sla_report import monthly_notice as sla_monthly_notice
    from backend.services.wms_sso import revoke_ended_placements

    jobs = (("termination(s)", apply_due_terminations), ("contract pay switch(es)", apply_due_contract_pay),
            ("employer switch(es)", apply_due_employers),
            ("salary change(s)", apply_due_salary_changes),
            ("staff change(s)", apply_due_staff_changes),
            ("timesheet draft(s) from clock", draft_due_from_clock),
            ("journal anchor", anchor_if_due), ("working-time statement(s)", generate_due_statements),
            ("clock location(s) purged", purge_clock_locations),
            ("referral milestone(s) waiting", remind_due_milestones),
            ("wage policy reminder(s)", remind_wage_policy),
            ("short-term limit reminder(s)", remind_short_term),
            ("compliance reminder(s)", remind_compliance),
            ("SLA report notice(s)", sla_monthly_notice),
            ("client-WMS access re-checked after placement end(s)", revoke_ended_placements))
    for label, job in jobs:
        try:  # one failing job must not stop the others
            n = job(db)
            if n:
                print(f"   HR job: {label} → {n}")
        except Exception as exc:
            db.rollback()
            print(f"⚠ HR job {label} failed: {type(exc).__name__}: {exc}")


def _loop() -> None:
    from backend.database import SessionLocal
    while True:
        try:
            with SessionLocal() as db:
                _run_due_jobs(db)
        except Exception as exc:  # never kill the process over a housekeeping job
            print(f"⚠ HR job loop failed: {type(exc).__name__}: {exc}")
        time.sleep(3600)


def start_termination_job() -> None:
    global _STARTED
    if _STARTED:
        return
    _STARTED = True
    threading.Thread(target=_loop, name="yb-terminations", daemon=True).start()
