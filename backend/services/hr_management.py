"""Shared HR lifecycle helpers."""
from datetime import timedelta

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
    for task_code, title, category, due_days, required in DEFAULT_ONBOARDING_TASKS:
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
