"""Readiness checks shared by HR and staffing workflows."""
from __future__ import annotations

from datetime import date
from sqlalchemy import select

from backend.models.hr_management import EmployeeOnboardingTask, EmployeeTrainingRecord, EmployeePPEIssue
from backend.models.personnel import EmployeeContract, EmployeeDocument


REQUIRED_TASKS = {
    "employment_terms": "雇佣条款确认",
    "work_authorization": "工作资格核验",
    "workplace_safety": "职业安全培训",
    "site_sop": "岗位与仓库 SOP 培训",
    "clocking_training": "工时记录培训",
    "ppe_setup": "安全用品配置",
    "payroll_setup": "工资与结算资料核对",
}
TRAINING_CATEGORIES = {
    "workplace_safety": {"safety", "workplace_safety"},
    "site_sop": {"sop", "site_sop"},
    "clocking_training": {"clocking", "timekeeping", "zeitkonto"},
}
PASSED_RESULTS = {"passed", "pass", "completed", "bestanden"}


def employee_assignment_readiness(db, employee_id: int, assignment_date: date) -> dict:
    blockers: list[str] = []
    contract = db.scalar(
        select(EmployeeContract)
        .where(EmployeeContract.employee_id == employee_id, EmployeeContract.status == "active")
        .order_by(EmployeeContract.start_date.desc(), EmployeeContract.id.desc())
    )
    if not contract or not contract.signed_date or contract.start_date > assignment_date or (
        contract.end_date is not None and contract.end_date < assignment_date
    ):
        blockers.append("缺少覆盖派工日期的已签署有效劳动合同")

    tasks = db.scalars(select(EmployeeOnboardingTask).where(
        EmployeeOnboardingTask.employee_id == employee_id,
        EmployeeOnboardingTask.task_code.in_(list(REQUIRED_TASKS)),
    )).all()
    task_by_code = {task.task_code: task for task in tasks}
    from backend.models.employee import Employee
    from backend.services.personnel_data import permit_covers
    person = db.get(Employee, employee_id)
    permit = permit_covers(person, assignment_date) if person is not None else None   # F-29: the permit in the file
    for code, label in REQUIRED_TASKS.items():
        task = task_by_code.get(code)
        if task is None:
            blockers.append(f"尚未建立入职任务：{label}")
        elif code == "work_authorization" and permit is False:
            blockers.append("人事档案里的工作许可在派工日期无效或不允许工作")
        elif code == "work_authorization" and permit is True and task.status in ("completed", "not_applicable"):
            pass   # checked and recorded in the personnel file: no permit document is needed besides
        elif code == "work_authorization":
            if task.status == "not_applicable":
                if not (task.notes or "").strip():
                    blockers.append("工作资格标记为不适用，但缺少 HR 核验说明")
            elif task.status != "completed":
                blockers.append("工作资格与证件尚未核验")
            else:
                document = db.get(EmployeeDocument, task.document_id) if task.document_id else None
                if not document or document.employee_id != employee_id or document.is_deleted or document.category != "work_permit":
                    document = db.scalar(select(EmployeeDocument).where(
                        EmployeeDocument.employee_id == employee_id,
                        EmployeeDocument.category == "work_permit",
                        EmployeeDocument.is_deleted.is_(False),
                        (EmployeeDocument.valid_until.is_(None) | (EmployeeDocument.valid_until >= assignment_date)),
                    ).order_by(EmployeeDocument.created_at.desc()))
                if not document or (document.valid_until and document.valid_until < assignment_date):
                    blockers.append("需关联派工日期有效的工作许可文件，或记录不适用及核验说明")
        elif task.status != "completed":
            blockers.append(f"入职任务未完成：{label}")

    records = db.scalars(select(EmployeeTrainingRecord).where(
        EmployeeTrainingRecord.employee_id == employee_id,
        EmployeeTrainingRecord.completed_on <= assignment_date,
    )).all()
    for task_code, categories in TRAINING_CATEGORIES.items():
        valid = any(
            row.category.lower() in categories
            and row.result.lower() in PASSED_RESULTS
            and (row.valid_until is None or row.valid_until >= assignment_date)
            for row in records
        )
        if not valid:
            blockers.append(f"缺少有效且通过的培训记录：{REQUIRED_TASKS[task_code]}")

    ppe = db.scalar(select(EmployeePPEIssue.id).where(
        EmployeePPEIssue.employee_id == employee_id,
        EmployeePPEIssue.required.is_(True),
        EmployeePPEIssue.status == "issued",
        EmployeePPEIssue.acknowledged_at.is_not(None),
        EmployeePPEIssue.issued_on <= assignment_date,
    ).limit(1))
    if not ppe:
        blockers.append("没有已发放并由员工签收的必需安全用品")

    return {"ready": not blockers, "blockers": blockers}
