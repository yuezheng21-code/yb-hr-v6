"""岗前准备 (owner, 2026-11-18): before a worker's first shift, 人事专员 or 驻仓经理 make sure the onboarding papers, the
training records and the PPE are done in the system.

The check is the existing readiness (services/hr_readiness.employee_assignment_readiness: a signed contract covering the
day, the onboarding tasks, valid passed trainings for safety / site SOP / time recording, required PPE issued and
signed for). It already guards a placement (驻场编制); here it also guards the first clock-in of an own site worker —
someone who has never clocked in — because a worker with a home warehouse can start there without a placement.
People who already work (any clock-in before) are not stopped; their open items show in the 岗前准备 list."""
from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

PRESTART_MESSAGE = "岗前手续还没有在系统里办完，不能开始上班：请找驻仓经理或人事补完岗前材料、培训和安全用品"
PRESTART_CODE = "prestart_incomplete"


def started(db: Session, employee_id: int) -> bool:
    from backend.models.clock import ClockEvent
    return db.scalar(select(ClockEvent.id).where(ClockEvent.employee_id == employee_id,
                                                ClockEvent.voided_at.is_(None)).limit(1)) is not None


def applies(db: Session, employee) -> bool:
    """An active own employee of the site tier (workers, team leads on site) — office and region staff and supplier
    staff are onboarded elsewhere."""
    if employee is None or employee.status != "active" or (employee.source_type or "own") != "own":
        return False
    from backend.services.org import TIER_SITE, employee_tier
    return employee_tier(db, employee) == TIER_SITE


def open_items(db: Session, employee, day: date) -> list[str]:
    from backend.services.hr_readiness import employee_assignment_readiness
    return employee_assignment_readiness(db, employee.id, day)["blockers"]


def gate_enabled() -> bool:
    from backend.services import settings_store
    return bool(settings_store.get("prestart_gate"))


def first_shift_blockers(db: Session, employee, day: date) -> list[str]:
    """What still stops this person's first shift ([] = may start; also when the gate is switched off in 系统设置)."""
    if not gate_enabled() or not applies(db, employee) or started(db, employee.id):
        return []
    return open_items(db, employee, day)


def notify_refused(db: Session, employee, warehouse_code: Optional[str], blockers: list[str], now: datetime) -> None:
    """One message per person and day to HR and the site leads of the warehouse, in a session of its own (the refused
    clock-in rolls its own transaction back)."""
    from backend.models.message import SystemMessage
    from backend.models.work_job import LiveIssue
    from backend.services.live_issues import site_leads
    subject = f"岗前手续未完成，上班打卡被拒：{employee.name}（{employee.emp_no}）{now.date().isoformat()}"[:200]
    session = Session(bind=db.get_bind())
    try:
        if session.scalar(select(SystemMessage.id).where(SystemMessage.subject == subject).limit(1)):
            return
        body = (f"{employee.name}（{employee.emp_no}）{now:%Y-%m-%d %H:%M} 在 {warehouse_code or '—'} 第一次上班打卡，"
                "系统没有记录：岗前手续还没办完。还缺：" + "；".join(blockers) +
                "。请人事或驻仓经理在「岗前准备」里补完（劳动合同、入职任务、培训记录、安全用品发放和签收），"
                "补完后他就能打卡上班。")
        recipients = [("role", "hr")]
        recipients += [("user", u.username) for u in site_leads(session, LiveIssue(
            warehouse_code=warehouse_code, employee_id=employee.id, job_id=None))]
        for kind, who in recipients:
            session.add(SystemMessage(sender="system", sender_display="岗前准备", subject=subject, body=body,
                                      msg_type="alert", priority="urgent",
                                      **({"recipient_role": who} if kind == "role" else {"recipient": who})))
        session.commit()
    except Exception:
        session.rollback()
    finally:
        session.close()
