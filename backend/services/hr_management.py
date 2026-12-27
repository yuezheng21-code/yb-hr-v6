"""Shared HR lifecycle helpers."""
from __future__ import annotations

from datetime import date, timedelta
from typing import Optional

from sqlalchemy import select

from backend.models.hr_management import EmployeeOnboardingTask
from backend.services.access import business_date


DEFAULT_ONBOARDING_TASKS = (
    ("employment_terms", "雇佣关系与合同条款确认", "contract", 1, True),
    ("work_authorization", "工作资格与证件有效期核验", "compliance", 1, True),
    ("workplace_safety", "职业安全与现场安全培训", "training", 1, True),
    ("site_sop", "岗位与仓库 SOP 培训", "training", 7, True),
    ("clocking_training", "工时记录与 Zeitkonto 使用培训", "training", 1, True),
    ("ppe_setup", "安全鞋及个人防护用品配置", "operations", 1, True),
    ("payroll_setup", "工资与结算资料核对", "payroll", 3, True),
)


# Statutory steps for people who join from now on (owner, 2026-12-27). "Not applicable" needs a reason. The first two stop the
# newcomer's first clock-in until they are recorded (services/prestart.STATUTORY_CODES); a placement is not stopped by them
# (hr_readiness.REQUIRED_TASKS).
ENTRY_STEPS = {
    "sofortmeldung": ("入职即时申报（Sofortmeldung）",
                      "最晚在第一天开工时向养老保险机构报好，不能补到第二天（SGB IV § 28a Abs. 4）；物流、运输、清洁行业都要。"
                      "只做派遣、税务师确认不用报的，选「不适用」"),
    "id_notice": ("书面告知要随身带证件",
                  "开工前书面交给本人并签收，存档，检查时要能拿出来（SchwarzArbG § 2a Abs. 2）；德文模板在「文书模板」：AUSWEISHINWEIS"),
    "aueg_leaflet": ("派遣员工说明书（AÜG-Merkblatt）",
                     "签合同时交劳动局最新版说明书（2027 年起也可以发完整的电子版），本人要求时给母语版（AÜG § 11 Abs. 2）；不做派遣的选「不适用」"),
    "faire_integration": ("告知可以免费咨询劳动法（Faire Integration）",
                          "签合同时人还住在欧盟以外的，最晚第一天用文字告诉本人，写上最近咨询点的联系方式（AufenthG § 45c）；其他情况选「不适用」"),
}
ENTRY_NEW_DAYS = 30


def joined_on(employee) -> Optional[date]:
    """The first day; for somebody whose joining date nobody filled in, the day the record was made (a forgotten date must
    not make a newcomer look like somebody who has been here for long)."""
    return employee.join_date or (employee.created_at.date() if employee.created_at else None)


def entry_step_codes(db, employee, today: Optional[date] = None) -> list[tuple[str, str, str]]:
    """(code, title, how) of the statutory entry steps of an own employee who joined at most 30 days ago or joins later;
    nothing for everybody who was here before, and nothing for supplier staff (their employer does it)."""
    today = today or business_date()
    joined = joined_on(employee)
    if (employee.source_type or "own") != "own" or joined is None or joined < today - timedelta(days=ENTRY_NEW_DAYS):
        return []
    codes = ["sofortmeldung", "id_notice"]
    if employee.entity_id:
        from backend.models.group import LegalEntity
        entity = db.get(LegalEntity, employee.entity_id)
        if entity is not None and (entity.aueg_permit_no or "").strip():
            codes.append("aueg_leaflet")
    if employee.permit_type and employee.permit_type != "not_required":
        codes.append("faire_integration")
    return [(code, *ENTRY_STEPS[code]) for code in codes]


def ensure_onboarding_tasks(db, employee, actor: str | None = None) -> list[EmployeeOnboardingTask]:
    """Create missing checklist items once, without overwriting completed work."""
    existing = set(
        db.scalars(
            select(EmployeeOnboardingTask.task_code).where(
                EmployeeOnboardingTask.employee_id == employee.id
            )
        ).all()
    )
    base_date = employee.join_date or business_date()
    entry = tuple((code, title, "compliance", 0, True) for code, title, _how in entry_step_codes(db, employee))
    for task_code, title, category, due_days, required in DEFAULT_ONBOARDING_TASKS + entry:
        if task_code in existing:
            continue
        db.add(
            EmployeeOnboardingTask(
                employee_id=employee.id,
                task_code=task_code,
                title=title,
                category=category,
                required=required,
                status="pending",
                due_date=base_date + timedelta(days=due_days),
            )
        )
    db.flush()
    return db.scalars(
        select(EmployeeOnboardingTask)
        .where(EmployeeOnboardingTask.employee_id == employee.id)
        .order_by(EmployeeOnboardingTask.id)
    ).all()
