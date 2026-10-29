"""
Apply terminations whose last working day has passed.

A termination approved with a future last day keeps the employee active and the contract running
until that day (notice period). This job — run at startup and hourly — then marks the employee
inactive, ends the contracts and, if requested at approval time, deactivates the login.
The same loop applies salary changes that were approved with a future effective date.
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


def _loop() -> None:
    from backend.database import SessionLocal
    while True:
        try:
            with SessionLocal() as db:
                n = apply_due_terminations(db)
                if n:
                    print(f"   applied {n} due termination(s)")
                from backend.routers.personnel import apply_due_salary_changes
                n = apply_due_salary_changes(db)
                if n:
                    print(f"   applied {n} due salary change(s)")
        except Exception as exc:  # never kill the process over a housekeeping job
            print(f"⚠ Termination job failed: {type(exc).__name__}: {exc}")
        time.sleep(3600)


def start_termination_job() -> None:
    global _STARTED
    if _STARTED:
        return
    _STARTED = True
    threading.Thread(target=_loop, name="yb-terminations", daemon=True).start()
