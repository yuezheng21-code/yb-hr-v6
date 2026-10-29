"""Customer project lifecycle: evidence gates from lead through live delivery."""
from __future__ import annotations

import json
from datetime import date
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.customer_project import CustomerProject, CustomerProjectEvent
from backend.models.domain import CustomerContract, CustomerWarehouseLink, WorkPackage
from backend.models.finance import Customer
from backend.models.quotation import Quotation
from backend.models.user import User
from backend.models.website import Lead
from backend.services.access import effective_warehouse_codes, require_warehouse_scope
from backend.services.sequence import make_prefix, next_sequence_no

router = APIRouter(prefix="/api/v1/customer-projects", tags=["customer-projects"])

READ_ROLES = {"admin", "hr", "mgr", "fin"}
WRITE_ROLES = {"admin", "hr", "mgr"}
DELIVERY_MODELS = {"unassessed", "aueg", "werkvertrag", "dienstvertrag"}
STAGES = (
    "qualifying", "surveying", "pilot_planned", "pilot_running", "validated",
    "quoting", "contract_review", "staffing_prep", "launch_ready", "live",
    "paused", "closed_won", "closed_lost",
)
SECTIONS = {
    "qualification": "qualification_json", "survey": "survey_json",
    "pilot": "pilot_json", "commercial": "commercial_json",
    "legal": "legal_json", "staffing": "staffing_json",
    "launch": "launch_json", "review": "review_json",
}


class ProjectCreate(BaseModel):
    title: str = Field(min_length=2, max_length=180)
    client_name: str = Field(min_length=2, max_length=150)
    lead_id: Optional[int] = None
    customer_id: Optional[int] = None
    site_name: Optional[str] = Field(default=None, max_length=160)
    warehouse_code: Optional[str] = Field(default=None, max_length=10)
    service_line: Optional[str] = Field(default=None, max_length=60)
    target_start_date: Optional[date] = None


class ProjectFromLead(BaseModel):
    warehouse_code: Optional[str] = Field(default=None, max_length=10)


class ProjectUpdate(BaseModel):
    title: Optional[str] = Field(default=None, min_length=2, max_length=180)
    client_name: Optional[str] = Field(default=None, min_length=2, max_length=150)
    customer_id: Optional[int] = None
    site_name: Optional[str] = Field(default=None, max_length=160)
    warehouse_code: Optional[str] = Field(default=None, max_length=10)
    service_line: Optional[str] = Field(default=None, max_length=60)
    target_start_date: Optional[date] = None
    owner_user_id: Optional[int] = None


class SectionUpdate(BaseModel):
    data: dict[str, Any]


class LinkUpdate(BaseModel):
    quotation_id: Optional[int] = None
    customer_contract_id: Optional[int] = None
    work_package_id: Optional[int] = None


class TransitionIn(BaseModel):
    to_stage: str
    reason: Optional[str] = Field(default=None, max_length=1000)


def _authorize(user: User, *, write: bool = False) -> None:
    allowed = WRITE_ROLES if write else READ_ROLES
    if user.role not in allowed:
        raise HTTPException(403, "Forbidden")


def _visible_codes(db: Session, user: User) -> Optional[set[str]]:
    return effective_warehouse_codes(db, user)


def _scope_project(db: Session, user: User, project: CustomerProject) -> CustomerProject:
    visible = _visible_codes(db, user)
    code = (project.warehouse_code or "").strip().upper()
    if visible is not None and (not code or code not in visible):
        raise HTTPException(404, "Customer project not found")
    return project


def _validate_warehouse(db: Session, user: User, value: Optional[str]) -> Optional[str]:
    code = (value or "").strip().upper() or None
    visible = _visible_codes(db, user)
    if visible is not None and (not code or code not in visible):
        raise HTTPException(403, "A warehouse in your assigned scope is required")
    if code:
        return require_warehouse_scope(db, user, code)
    return code


def _project_dict(project: CustomerProject, *, include_events: bool = False) -> dict:
    result = {column.name: getattr(project, column.name) for column in CustomerProject.__table__.columns}
    for section, column in SECTIONS.items():
        try:
            result[section] = json.loads(getattr(project, column) or "{}")
        except (TypeError, ValueError):
            result[section] = {}
    if include_events:
        result["events"] = [
            {
                "id": event.id, "actor_name": event.actor_name, "event_type": event.event_type,
                "from_stage": event.from_stage, "to_stage": event.to_stage,
                "detail": json.loads(event.detail_json or "{}"), "created_at": event.created_at,
            }
            for event in []
        ]
    return result


def _event(db: Session, user: User, project: CustomerProject, event_type: str,
           detail: Optional[dict] = None, from_stage: Optional[str] = None,
           to_stage: Optional[str] = None) -> None:
    db.add(CustomerProjectEvent(
        project_id=project.id, actor_user_id=user.id,
        actor_name=user.display_name or user.username, event_type=event_type,
        from_stage=from_stage, to_stage=to_stage,
        detail_json=json.dumps(detail or {}, ensure_ascii=False, default=str),
    ))


def _find_project(db: Session, user: User, project_id: int) -> CustomerProject:
    project = db.get(CustomerProject, project_id)
    if project is None:
        raise HTTPException(404, "Customer project not found")
    return _scope_project(db, user, project)


def _stage_events(db: Session, project_id: int) -> list[dict]:
    events = db.scalars(
        select(CustomerProjectEvent).where(CustomerProjectEvent.project_id == project_id)
        .order_by(CustomerProjectEvent.created_at.desc(), CustomerProjectEvent.id.desc()).limit(100)
    ).all()
    return [{
        "id": e.id, "actor_name": e.actor_name, "event_type": e.event_type,
        "from_stage": e.from_stage, "to_stage": e.to_stage,
        "detail": json.loads(e.detail_json or "{}"), "created_at": e.created_at,
    } for e in events]


def _payload(project: CustomerProject, section: str) -> dict:
    try:
        return json.loads(getattr(project, SECTIONS[section]) or "{}")
    except (TypeError, ValueError):
        return {}


def _need(condition: bool, message: str) -> None:
    if not condition:
        raise HTTPException(409, message)


CLOSED_STAGES = {"closed_won", "closed_lost"}


def _stage_before_pause(db: Session, project: CustomerProject) -> Optional[str]:
    """The stage the project was paused from, taken from the append-only stage-transition log."""
    event = db.scalar(
        select(CustomerProjectEvent).where(
            CustomerProjectEvent.project_id == project.id,
            CustomerProjectEvent.event_type == "stage_transition",
            CustomerProjectEvent.to_stage == "paused",
        ).order_by(CustomerProjectEvent.created_at.desc(), CustomerProjectEvent.id.desc()).limit(1)
    )
    if event is None or event.from_stage in (None, "paused") or event.from_stage in CLOSED_STAGES:
        return None
    return event.from_stage


def _validate_transition(db: Session, user: User, project: CustomerProject, target: str, reason: Optional[str]) -> None:
    current = project.stage
    if target not in STAGES:
        raise HTTPException(422, "Unknown project stage")
    _need(current not in CLOSED_STAGES, "项目已关闭，不能再变更阶段")
    if target in {"paused", "closed_lost"}:
        _need(not (target == "paused" and current == "paused"), "项目已暂停")
        _need(bool((reason or "").strip()), "暂停或流失必须填写原因")
        return
    if current == "paused":
        # Resume only to the stage the project was paused from; that stage's gate was already passed.
        # Legacy pauses without a recorded stage restart from qualifying.
        resume_to = _stage_before_pause(db, project) or "qualifying"
        _need(target == resume_to, f"暂停的项目只能恢复到暂停前的阶段“{resume_to}”")
        return
    if target == "closed_won":
        _need(current == "live", "项目上线后才能标记为已交付")
        _need(bool((reason or "").strip()), "完成项目必须填写复盘结论")
        return

    next_stage = {
        "qualifying": {"surveying"},
        "surveying": {"pilot_planned", "validated"},
        "pilot_planned": {"pilot_running"},
        "pilot_running": {"validated"},
        "validated": {"quoting"},
        "quoting": {"contract_review"},
        "contract_review": {"staffing_prep"},
        "staffing_prep": {"launch_ready"},
        "launch_ready": {"live"},
    }
    _need(target in next_stage.get(current, set()), f"不能从“{current}”进入“{target}”")

    qualification = _payload(project, "qualification")
    survey = _payload(project, "survey")
    pilot = _payload(project, "pilot")
    commercial = _payload(project, "commercial")
    legal = _payload(project, "legal")
    staffing = _payload(project, "staffing")
    launch = _payload(project, "launch")

    if target == "surveying":
        _need(qualification.get("fit_decision") in {"proceed", "conditional"}, "初筛需选择继续或有条件继续")
        _need(bool(qualification.get("decision_owner")) and bool(qualification.get("need_summary")), "初筛需记录决策人和客户需求")
        _need(bool(qualification.get("payment_risk")), "初筛需记录付款风险判断")
    elif target == "pilot_planned":
        _need(bool(survey.get("process_steps")) and bool(survey.get("volume_basis")), "勘察需记录作业流程和货量口径")
        _need(bool(survey.get("control_boundary")) and survey.get("safety_checked") is True, "勘察需确认指挥边界和安全条件")
    elif target == "validated":
        if current == "surveying":
            _need(bool((pilot.get("skip_reason") or "").strip()), "跳过试跑必须填写原因")
            _need(survey.get("customer_confirmed") is True, "跳过试跑需客户确认勘察数据")
        else:
            _need(bool(pilot.get("result_summary")), "试跑需记录结果")
            _need(pilot.get("actual_hours") is not None and pilot.get("actual_output") is not None, "试跑需填写实际工时和产出")
            _need(pilot.get("customer_confirmed") is True, "试跑结果需经客户确认")
    elif target == "pilot_running":
        _need(bool(pilot.get("scope")) and bool(pilot.get("success_metrics")), "试跑需定义范围和成功指标")
        _need(bool(pilot.get("charge_method")) and bool(pilot.get("owner")), "试跑需明确费用口径和负责人")
    elif target == "quoting":
        for key in ("low_volume", "base_volume", "peak_volume", "break_even_volume"):
            _need(commercial.get(key) is not None, f"报价测算缺少 {key}")
        _need(project.quotation_id is not None, "请先关联工程报价单")
    elif target == "contract_review":
        quote = db.get(Quotation, project.quotation_id) if project.quotation_id else None
        _need(quote is not None and quote.status in {"sent", "negotiating", "accepted"}, "关联报价需已发送或进入谈判")
        if project.warehouse_code:
            _need(quote.warehouse_code == project.warehouse_code, "报价仓库需与项目仓库一致")
            require_warehouse_scope(db, user, quote.warehouse_code)
    elif target == "staffing_prep":
        _need(legal.get("review_status") == "approved", "合同/交付模式审核未通过")
        _need(project.delivery_model in {"aueg", "werkvertrag", "dienstvertrag"}, "交付模式尚未确认")
        contract = db.get(CustomerContract, project.customer_contract_id) if project.customer_contract_id else None
        _need(contract is not None and contract.status == "active", "请先关联已生效的客户合同")
    elif target == "launch_ready":
        _need(bool(staffing.get("planned_headcount")) and bool(staffing.get("team_leader")), "需确认计划人数和现场组长")
        _need(staffing.get("training_complete") is True, "人员培训未确认完成")
        package = db.get(WorkPackage, project.work_package_id) if project.work_package_id else None
        _need(package is not None and package.status == "active", "请先关联已生效的仓库工作包")
    elif target == "live":
        required = ("sop_confirmed", "safety_confirmed", "equipment_ready", "attendance_ready", "scan_ready", "billing_ready")
        _need(all(launch.get(key) is True for key in required), "上线检查表尚未全部通过")
        _need(project.customer_contract_id is not None and project.work_package_id is not None, "上线必须关联客户合同和工作包")


def _save_project(db: Session, project: CustomerProject, user: User, event_type: str, detail: dict) -> None:
    _event(db, user, project, event_type, detail)
    db.commit()
    db.refresh(project)


@router.get("")
def list_projects(
    stage: Optional[str] = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _authorize(user)
    stmt = select(CustomerProject).order_by(CustomerProject.updated_at.desc(), CustomerProject.id.desc())
    if stage:
        stmt = stmt.where(CustomerProject.stage == stage)
    visible = _visible_codes(db, user)
    if visible is not None:
        stmt = stmt.where(CustomerProject.warehouse_code.in_(visible) if visible else CustomerProject.id == -1)
    return {"items": [_project_dict(p) for p in db.scalars(stmt.limit(500)).all()], "stages": list(STAGES)}


@router.post("", status_code=201)
def create_project(body: ProjectCreate, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _authorize(user, write=True)
    warehouse_code = _validate_warehouse(db, user, body.warehouse_code)
    if body.customer_id and db.get(Customer, body.customer_id) is None:
        raise HTTPException(404, "Customer not found")
    if body.lead_id and db.get(Lead, body.lead_id) is None:
        raise HTTPException(404, "Lead not found")
    project = CustomerProject(
        project_no=next_sequence_no(db, CustomerProject, CustomerProject.project_no, make_prefix("CP")),
        title=body.title.strip(), client_name=body.client_name.strip(), lead_id=body.lead_id,
        customer_id=body.customer_id, site_name=(body.site_name or "").strip() or None,
        warehouse_code=warehouse_code, service_line=(body.service_line or "").strip() or None,
        target_start_date=body.target_start_date, stage="qualifying",
        created_by_user_id=user.id, owner_user_id=user.id,
    )
    db.add(project)
    db.flush()
    _event(db, user, project, "created", {"stage": "qualifying", "source": "manual"})
    db.commit()
    db.refresh(project)
    return _project_dict(project)


@router.post("/from-lead/{lead_id}")
def create_from_lead(lead_id: int, body: Optional[ProjectFromLead] = None, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _authorize(user, write=True)
    lead = db.get(Lead, lead_id)
    if lead is None:
        raise HTTPException(404, "Lead not found")
    warehouse_code = _validate_warehouse(db, user, body.warehouse_code if body else None)
    existing = db.scalar(select(CustomerProject).where(CustomerProject.lead_id == lead.id).limit(1))
    if existing:
        _scope_project(db, user, existing)
        return _project_dict(existing)
    project = CustomerProject(
        project_no=next_sequence_no(db, CustomerProject, CustomerProject.project_no, make_prefix("CP")),
        title=f"{lead.company} · {(lead.location or '客户项目')}"[:180],
        lead_id=lead.id, quotation_id=lead.quotation_id if not warehouse_code else None, warehouse_code=warehouse_code,
        client_name=lead.company, site_name=lead.location,
        service_line=lead.services, target_start_date=lead.start_date,
        stage="qualifying", owner_user_id=user.id, created_by_user_id=user.id,
    )
    db.add(project)
    db.flush()
    _event(db, user, project, "created_from_lead", {"lead_no": lead.lead_no, "stage": "qualifying"})
    db.commit()
    db.refresh(project)
    _scope_project(db, user, project)
    return _project_dict(project)


@router.get("/{project_id}")
def get_project(project_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _authorize(user)
    project = _find_project(db, user, project_id)
    result = _project_dict(project)
    result["events"] = _stage_events(db, project.id)
    return result


@router.put("/{project_id}")
def update_project(project_id: int, body: ProjectUpdate, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _authorize(user, write=True)
    project = _find_project(db, user, project_id)
    values = body.model_dump(exclude_unset=True)
    if "warehouse_code" in values:
        values["warehouse_code"] = _validate_warehouse(db, user, values["warehouse_code"])
    if values.get("customer_id") and db.get(Customer, values["customer_id"]) is None:
        raise HTTPException(404, "Customer not found")
    for required in ("title", "client_name"):
        if required in values and (not isinstance(values[required], str) or not values[required].strip()):
            raise HTTPException(422, f"{required} cannot be blank")
    if project.stage in {"live", "closed_won", "closed_lost"} and any(k in values for k in ("client_name", "site_name", "warehouse_code", "service_line")):
        raise HTTPException(409, "Live or closed project identity is locked")
    for key, value in values.items():
        if isinstance(value, str):
            value = value.strip() or None
        setattr(project, key, value)
    _save_project(db, project, user, "project_updated", {"fields": list(values)})
    return _project_dict(project)


@router.put("/{project_id}/sections/{section}")
def update_section(project_id: int, section: str, body: SectionUpdate, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _authorize(user, write=True)
    project = _find_project(db, user, project_id)
    if section not in SECTIONS:
        raise HTTPException(404, "Unknown project section")
    if project.stage in {"closed_won", "closed_lost"}:
        raise HTTPException(409, "Closed projects cannot be edited")
    if project.stage == "live" and section != "review":
        raise HTTPException(409, "Live projects only allow review updates")
    setattr(project, SECTIONS[section], json.dumps(body.data, ensure_ascii=False, default=str))
    _save_project(db, project, user, "section_updated", {"section": section})
    return _project_dict(project)


@router.put("/{project_id}/links")
def update_links(project_id: int, body: LinkUpdate, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _authorize(user, write=True)
    project = _find_project(db, user, project_id)
    values = body.model_dump(exclude_unset=True)
    if "quotation_id" in values and values["quotation_id"] is not None:
        quote = db.get(Quotation, values["quotation_id"])
        if quote is None:
            raise HTTPException(404, "Quotation not found")
        if project.warehouse_code and quote.warehouse_code != project.warehouse_code:
            raise HTTPException(422, "Quotation must be assigned to the project warehouse")
        if quote.warehouse_code:
            require_warehouse_scope(db, user, quote.warehouse_code)
        project.quotation_id = quote.id
    if "customer_contract_id" in values and values["customer_contract_id"] is not None:
        contract = db.get(CustomerContract, values["customer_contract_id"])
        if contract is None:
            raise HTTPException(404, "Customer contract not found")
        if project.customer_id and contract.customer_id != project.customer_id:
            raise HTTPException(422, "Contract customer does not match the project")
        if project.warehouse_code and not db.scalar(select(CustomerWarehouseLink.id).where(
            CustomerWarehouseLink.customer_id == contract.customer_id,
            CustomerWarehouseLink.warehouse_code == project.warehouse_code,
        )):
            raise HTTPException(422, "Contract customer is not linked to the project warehouse")
        project.customer_contract_id = contract.id
        project.customer_id = project.customer_id or contract.customer_id
        project.delivery_model = contract.delivery_model
    if "work_package_id" in values and values["work_package_id"] is not None:
        package = db.get(WorkPackage, values["work_package_id"])
        if package is None:
            raise HTTPException(404, "Work package not found")
        if project.customer_id and package.customer_id != project.customer_id:
            raise HTTPException(422, "Work package customer does not match the project")
        if project.warehouse_code and package.warehouse_code != project.warehouse_code:
            raise HTTPException(422, "Work package warehouse does not match the project")
        require_warehouse_scope(db, user, package.warehouse_code)
        project.work_package_id = package.id
        project.customer_id = project.customer_id or package.customer_id
        project.warehouse_code = project.warehouse_code or package.warehouse_code
        project.delivery_model = package.delivery_model
    _save_project(db, project, user, "links_updated", values)
    return _project_dict(project)


@router.post("/{project_id}/transition")
def transition_project(project_id: int, body: TransitionIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _authorize(user, write=True)
    project = _find_project(db, user, project_id)
    _validate_transition(db, user, project, body.to_stage, body.reason)
    previous = project.stage
    project.stage = body.to_stage
    _event(db, user, project, "stage_transition", {"reason": body.reason or ""}, previous, body.to_stage)
    db.commit()
    db.refresh(project)
    return _project_dict(project)
