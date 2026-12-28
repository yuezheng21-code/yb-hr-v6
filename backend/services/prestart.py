"""岗前准备 (owner, 2026-11-18): before a worker's first shift, 人事专员 or 驻仓经理 make sure the onboarding papers, the
training records and the PPE are done in the system.

The check is the existing readiness (services/hr_readiness.employee_assignment_readiness: a signed contract covering the
day, the onboarding tasks, valid passed trainings for safety / site SOP / time recording, required PPE issued and
signed for). It already guards a placement (驻场编制); here it also guards the first clock-in of an own site worker —
someone who has never clocked in — because a worker with a home warehouse can start there without a placement.
People who already work (any clock-in before) are not stopped; their open items show in the 岗前准备 list.

Statutory entry steps (owner, 2026-12-27: 「即时申报或证件告知没登记时，拦住新人第一次打卡」): the Sofortmeldung (§ 28a Abs. 4 SGB IV:
at the latest when the work begins) and the written notice to carry an ID document (§ 2a Abs. 2 SchwarzArbG: before the
work begins) stop the first clock-in of every own newcomer, whatever the tier, with a switch of their own. Only the
start is stopped, never a record: hours somebody has worked all the same go in truthfully as a clock correction."""
from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

PRESTART_MESSAGE = "岗前手续还没有在系统里办完，不能开始上班：请找驻仓经理或人事补完岗前材料、培训和安全用品"
PRESTART_CODE = "prestart_incomplete"
STATUTORY_MESSAGE = "入职的法定手续还没有登记（即时申报、随身带证件的书面告知），现在还不能开始上班：请马上找驻仓经理或人事办理"
STATUTORY_PREFIX = "法定手续没登记："
STATUTORY_CODES = ("sofortmeldung", "id_notice")      # of services/hr_management.ENTRY_STEPS: the law wants them before the work begins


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


def statutory_items(db: Session, employee, day: date) -> list[str]:
    """Of the two statutory steps before the first work, those without a record: for own people who joined at most 30 days
    ago or join later, and for whoever has the step open in the onboarding list. Done = 「已完成」, or 「不适用」 (HR has
    written the reason then)."""
    from backend.models.hr_management import EmployeeOnboardingTask
    from backend.services.hr_management import ENTRY_STEPS, entry_step_codes
    if employee is None or employee.status != "active" or (employee.source_type or "own") != "own":
        return []
    status = dict(db.execute(select(EmployeeOnboardingTask.task_code, EmployeeOnboardingTask.status).where(
        EmployeeOnboardingTask.employee_id == employee.id, EmployeeOnboardingTask.task_code.in_(STATUTORY_CODES))).all())
    due = {code for code, _title, _how in entry_step_codes(db, employee, day)} | set(status)
    return [STATUTORY_PREFIX + ENTRY_STEPS[code][0] for code in STATUTORY_CODES
            if code in due and status.get(code) not in ("completed", "not_applicable")]


def gate_enabled() -> bool:
    from backend.services import settings_store
    return bool(settings_store.get("prestart_gate"))


def statutory_gate_enabled() -> bool:
    from backend.services import settings_store
    return bool(settings_store.get("entry_steps_gate"))


def first_shift_blockers(db: Session, employee, day: date) -> list[str]:
    """What still stops this person's first shift ([] = may start; each of the two gates can be switched off in 系统设置)."""
    if employee is None or not (gate_enabled() or statutory_gate_enabled()) or started(db, employee.id):
        return []
    out = statutory_items(db, employee, day) if statutory_gate_enabled() else []
    if gate_enabled() and applies(db, employee):
        out += open_items(db, employee, day)
    return out


def refusal(blockers: list[str]) -> str:
    """The sentence the person sees: whom to turn to."""
    return STATUTORY_MESSAGE if all(b.startswith(STATUTORY_PREFIX) for b in blockers) else PRESTART_MESSAGE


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
        statutory = [b for b in blockers if b.startswith(STATUTORY_PREFIX)]
        body = (f"{employee.name}（{employee.emp_no}）{now:%Y-%m-%d %H:%M} 在 {warehouse_code or '—'} 第一次上班打卡，"
                "系统没有记录：岗前手续还没办完。还缺：" + "；".join(blockers) + "。")
        if len(statutory) < len(blockers):
            body += ("请人事或驻仓经理在「岗前准备」里补完（劳动合同、入职任务、培训记录、安全用品发放和签收），"
                     "补完后他就能打卡上班。")
        if statutory:
            body += ("法定手续：即时申报由人事马上在 SV-Meldeportal 报好（或请税务师报）；证件告知由人事用文书模板「AUSWEISHINWEIS」打印，"
                     "本人签收后存档，驻仓经理或人事都可以登记。办好后在这个人的「入职任务」里选「已完成」，他就能打卡。开工前没办好的，先不要让他干活。")
        body += "如果他已经干了活：真实的开始和结束时间要用「补卡」如实补录，不能不记，也不能往后改。"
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
