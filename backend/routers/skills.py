"""技能与资质 /api/v1/skills (P0-4, HR side).

Catalogue (admin, hr), employee assessments (hr; dispatchers and team leaders read the people of their scope),
requirements per operation type / work package (admin, hr, mgr, operations director), the expiring list, a dry-run
of the dispatch gate and the per-warehouse qualification snapshot for the WMS (services.qualification).
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.audit_log import AuditLog
from backend.models.employee import Employee
from backend.models.personnel import EmployeeDocument, FileBlob
from backend.models.qualification import SKILL_FAMILIES, EmployeeSkill, Skill, SkillRequirement
from backend.models.user import User
from backend.services import qualification as q
from backend.services import sop_revisions as sr
from backend.services.access import business_date, require_team_member, site_warehouse_codes, team_leader_scope
from backend.services.file_store import blob_meta, file_response, store_upload

router = APIRouter(prefix="/api/v1/skills", tags=["skills"])

WRITE_ROLES = {"admin", "hr"}
REQUIREMENT_ROLES = {"admin", "hr", "mgr", "operations_director"}
READ_ROLES = WRITE_ROLES | {"mgr", "wh", "sup", "warehouse_manager", "team_leader", "operations_director", "regional_manager"}


def _actor(user: User) -> str:
    return user.display_name or user.username


def _need(user: User, roles: set[str], what: str = "无权操作技能与资质") -> None:
    if user.role not in roles:
        raise HTTPException(403, what)


def _visible_ids(db: Session, user: User) -> Optional[set[int]]:
    """People whose qualifications this account may see: None = everyone (admin / hr / unbound managers); a supplier
    account the supplier's own people; a team leader the people placed on their packages; a site-bound account the
    people of its sites."""
    from backend.routers.clock import employee_site_codes
    if user.role in WRITE_ROLES:
        return None
    if user.role == "sup" or user.bound_supplier_id:
        # A supplier's account: the supplier's own people and nobody else. This branch was missing, so the rule fell
        # through to "everyone" and a supplier login read the name, number, site and qualifications of the whole
        # workforce, other suppliers' people included (patrol 2026-11-20).
        if not user.bound_supplier_id:
            return set()
        return set(db.scalars(select(Employee.id).where(Employee.supplier_id == user.bound_supplier_id)).all())
    scope = team_leader_scope(db, user)
    if scope is not None:
        return set(scope["employee_ids"])
    sites = site_warehouse_codes(db, user)
    if sites is None:
        return None
    return {e.id for e in db.scalars(select(Employee).where(Employee.status == "active")).all()
            if employee_site_codes(db, e) & set(sites)}


def _skill_dict(s: Skill, holders: int = 0) -> dict:
    return {"id": s.id, "code": s.code, "name": s.name, "name_de": s.name_de, "family": s.family,
            "family_label": q.SKILL_FAMILY_LABELS.get(s.family, s.family), "max_level": s.max_level,
            "requires_certificate": s.requires_certificate, "validity_months": s.validity_months, "legal_note": s.legal_note,
            "description": s.description, "is_active": s.is_active, "sort_order": s.sort_order, "holders": holders}


def _es_dict(db: Session, es: EmployeeSkill, skill: Optional[Skill] = None, day: Optional[date] = None) -> dict:
    skill = skill or db.get(Skill, es.skill_id)
    day = day or business_date()
    state = q.assessment_state(es, skill, day) if es.status == "active" else es.status
    left = (es.valid_until - day).days if es.valid_until else None
    return {"id": es.id, "employee_id": es.employee_id, "skill_id": es.skill_id, "skill_code": skill.code if skill else None,
            "skill_name": skill.name if skill else None, "level": es.level, "level_label": q.LEVEL_LABELS.get(es.level),
            "valid_from": es.valid_from.isoformat() if es.valid_from else None,
            "valid_until": es.valid_until.isoformat() if es.valid_until else None, "days_left": left,
            "expiring": state == "valid" and left is not None and left <= q.EXPIRY_WARN_DAYS,
            "assessed_by": es.assessed_by, "assessor_employee_id": es.assessor_employee_id,
            "assessed_on": es.assessed_on.isoformat() if es.assessed_on else None,
            "has_evidence": bool(es.evidence_file_id), "evidence": blob_meta(db.get(FileBlob, es.evidence_file_id)) if es.evidence_file_id else None,
            "sop_revision_id": es.sop_revision_id, "status": es.status, "state": state, "notes": es.notes,
            "recorded_by": es.recorded_by, "revoked_by": es.revoked_by, "revoke_reason": es.revoke_reason,
            "created_at": es.created_at.isoformat() if es.created_at else None}


# ── catalogue ───────────────────────────────────────────────────────────────

def _ensure_catalogue(db: Session, user: User) -> None:
    """Seed the starter catalogue on the first visit if startup has not done it yet. The page loads several lists at
    once, so two requests may seed at the same moment: the loser's insert hits the unique code and is rolled back."""
    if db.scalar(select(func.count(Skill.id))):
        return
    try:
        q.seed_catalogue(db, _actor(user))
        db.commit()
    except IntegrityError:
        db.rollback()


@router.get("/catalogue")
def catalogue(include_inactive: bool = False, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The skill catalogue. The first visit seeds the starter catalogue (docs/逆向处理与售后维修专项方案.md 5.1)."""
    _need(user, READ_ROLES)
    _ensure_catalogue(db, user)
    holders = dict(db.execute(select(EmployeeSkill.skill_id, func.count(func.distinct(EmployeeSkill.employee_id)))
                              .where(EmployeeSkill.status == "active").group_by(EmployeeSkill.skill_id)).all())
    stmt = select(Skill).order_by(Skill.sort_order, Skill.code)
    if not include_inactive:
        stmt = stmt.where(Skill.is_active == True)  # noqa: E712
    return [_skill_dict(s, holders.get(s.id, 0)) for s in db.scalars(stmt).all()]


@router.post("/catalogue/seed")
def seed(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Add the starter skills that are missing (existing ones are never changed)."""
    _need(user, WRITE_ROLES)
    added = q.seed_catalogue(db, _actor(user))
    db.commit()
    return {"added": added}


class SkillIn(BaseModel):
    code: str = Field(min_length=2, max_length=40, pattern=r"^[A-Za-z0-9_\-]+$")
    name: str = Field(min_length=1, max_length=120)
    name_de: Optional[str] = Field(default=None, max_length=160)
    family: str = "other"
    max_level: int = Field(default=3, ge=1, le=3)
    requires_certificate: bool = False
    validity_months: Optional[int] = Field(default=None, ge=1, le=240)
    legal_note: Optional[str] = Field(default=None, max_length=500)
    description: Optional[str] = Field(default=None, max_length=1000)
    is_active: bool = True
    sort_order: int = Field(default=100, ge=0, le=100000)


def _apply_skill(s: Skill, body: SkillIn) -> None:
    if body.family not in SKILL_FAMILIES:
        raise HTTPException(400, f"未知技能族：{body.family}")
    s.name, s.name_de, s.family, s.max_level = body.name.strip(), (body.name_de or "").strip() or None, body.family, body.max_level
    s.requires_certificate, s.validity_months, s.is_active, s.sort_order = body.requires_certificate, body.validity_months, body.is_active, body.sort_order
    s.legal_note, s.description = (body.legal_note or "").strip() or None, (body.description or "").strip() or None


@router.post("/catalogue", status_code=201)
def create_skill(body: SkillIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _need(user, WRITE_ROLES)
    code = body.code.strip().upper()
    if db.scalar(select(Skill.id).where(func.upper(Skill.code) == code)):
        raise HTTPException(409, f"技能代码 {code} 已存在")
    s = Skill(code=code, created_by=_actor(user))
    _apply_skill(s, body)
    db.add(s)
    db.commit()
    return _skill_dict(s)


@router.put("/catalogue/{skill_id}")
def update_skill(skill_id: int, body: SkillIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Everything but the code (the WMS snapshot and requirements refer to it). Lowering max_level below an existing
    assessment is refused."""
    _need(user, WRITE_ROLES)
    s = db.get(Skill, skill_id)
    if s is None:
        raise HTTPException(404, "技能不存在")
    if body.code.strip().upper() != s.code:
        raise HTTPException(400, "技能代码不能修改（WMS 快照和作业要求都按代码认）；需要新代码请新建一个技能")
    higher = db.scalar(select(func.max(EmployeeSkill.level)).where(EmployeeSkill.skill_id == s.id, EmployeeSkill.status == "active"))
    if higher and higher > body.max_level:
        raise HTTPException(409, f"已有员工评定到 L{higher}，最高等级不能低于 L{higher}")
    _apply_skill(s, body)
    db.commit()
    return _skill_dict(s)


@router.get("/options")
def options(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Choices for the editors: skill families, levels, operation types, work packages, warehouses."""
    from backend.models.domain import WorkPackage
    from backend.models.operation import OperationType
    from backend.models.warehouse import Warehouse
    _need(user, READ_ROLES)
    sites = site_warehouse_codes(db, user)
    return {"families": [{"key": k, "label": q.SKILL_FAMILY_LABELS.get(k, k)} for k in SKILL_FAMILIES],
            "levels": [{"level": k, "label": v} for k, v in q.LEVEL_LABELS.items()],
            "operation_types": [{"id": o.id, "code": o.code, "name": o.name, "warehouse_code": o.warehouse_code}
                                for o in db.scalars(select(OperationType).where(OperationType.is_active == True)  # noqa: E712
                                                    .order_by(OperationType.code)).all()],
            "work_packages": [{"id": p.id, "package_no": p.package_no, "name": p.name, "warehouse_code": p.warehouse_code,
                               "delivery_model": p.delivery_model, "status": p.status}
                              for p in db.scalars(select(WorkPackage).where(WorkPackage.status.in_(("draft", "active", "paused")))
                                                  .order_by(WorkPackage.package_no)).all()
                              if sites is None or (p.warehouse_code or "").upper() in sites],
            "warehouses": [{"code": w.code, "name": w.name} for w in db.scalars(select(Warehouse).where(Warehouse.status == "active")
                                                                                   .order_by(Warehouse.code)).all()
                           if sites is None or w.code in sites]}


# ── matrix and employee skills ──────────────────────────────────────────────

@router.get("/matrix")
def matrix(warehouse_code: Optional[str] = None, family: Optional[str] = None, search: Optional[str] = None,
           user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Employees × skills: per cell the current assessment (level, state, valid until). Scope-limited."""
    from backend.routers.clock import employee_site_codes
    _need(user, READ_ROLES)
    _ensure_catalogue(db, user)
    day = business_date()
    stmt = select(Skill).where(Skill.is_active == True).order_by(Skill.sort_order, Skill.code)  # noqa: E712
    if family:
        stmt = stmt.where(Skill.family == family)
    skills = db.scalars(stmt).all()
    visible = _visible_ids(db, user)
    code = (warehouse_code or "").strip().upper()
    term = (search or "").strip().lower()
    people = []
    for e in db.scalars(select(Employee).where(Employee.status == "active").order_by(Employee.name)).all():
        if visible is not None and e.id not in visible:
            continue
        if code and code not in employee_site_codes(db, e, day):
            continue
        if term and term not in (e.name or "").lower() and term not in (e.emp_no or "").lower():
            continue
        people.append(e)
    ids = [e.id for e in people]
    current: dict[tuple[int, int], EmployeeSkill] = {}
    for es in db.scalars(select(EmployeeSkill).where(EmployeeSkill.employee_id.in_(ids or [-1]), EmployeeSkill.status == "active")
                         .order_by(EmployeeSkill.valid_from, EmployeeSkill.id)).all():
        current[(es.employee_id, es.skill_id)] = es   # the latest active assessment wins
    by_id = {s.id: s for s in skills}
    rows = []
    for e in people:
        cells = {}
        for s in skills:
            es = current.get((e.id, s.id))
            if es is None:
                continue
            state = q.assessment_state(es, by_id[s.id], day)
            left = (es.valid_until - day).days if es.valid_until else None
            cells[str(s.id)] = {"employee_skill_id": es.id, "level": es.level, "state": state,
                                "valid_until": es.valid_until.isoformat() if es.valid_until else None, "days_left": left,
                                "expiring": state == "valid" and left is not None and left <= q.EXPIRY_WARN_DAYS,
                                "has_evidence": bool(es.evidence_file_id)}
        rows.append({"id": e.id, "emp_no": e.emp_no, "name": e.name, "primary_warehouse": e.primary_warehouse,
                     "source_type": e.source_type, "has_account": bool(e.user_id), "cells": cells})
    return {"day": day.isoformat(), "can_write": user.role in WRITE_ROLES,
            "can_edit_requirements": user.role in REQUIREMENT_ROLES,
            "skills": [_skill_dict(s) for s in skills], "employees": rows}


@router.get("/employees/{employee_id}")
def employee_skills(employee_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """One person's assessments: current ones first, then the history (superseded / revoked)."""
    _need(user, READ_ROLES)
    visible = _visible_ids(db, user)
    e = db.get(Employee, employee_id)
    if e is None or (visible is not None and e.id not in visible):
        raise HTTPException(404, "员工不存在或不在你的范围内")
    rows = db.execute(select(EmployeeSkill, Skill).join(Skill, Skill.id == EmployeeSkill.skill_id)
                      .where(EmployeeSkill.employee_id == e.id)
                      .order_by(EmployeeSkill.status != "active", Skill.sort_order, EmployeeSkill.valid_from.desc(), EmployeeSkill.id.desc())).all()
    day = business_date()
    return {"employee": {"id": e.id, "emp_no": e.emp_no, "name": e.name, "has_account": bool(e.user_id)},
            "can_write": user.role in WRITE_ROLES,
            "skills": [_es_dict(db, es, s, day) for es, s in rows]}


class AssessIn(BaseModel):
    employee_id: int
    skill_id: Optional[int] = None
    skill_code: Optional[str] = Field(default=None, max_length=40)
    level: int = Field(ge=0, le=3)
    valid_from: Optional[date] = None
    valid_until: Optional[date] = None
    assessed_by: Optional[str] = Field(default=None, max_length=100)
    assessor_employee_id: Optional[int] = None
    assessed_on: Optional[date] = None
    sop_revision_id: Optional[int] = None
    notes: Optional[str] = Field(default=None, max_length=1000)


@router.post("/employee-skills", status_code=201)
def assess(body: AssessIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Record an assessment. It replaces the person's current one of that skill (kept as history). valid_until defaults
    to valid_from + the skill's validity; a skill that requires a certificate counts for dispatch only once the
    certificate is uploaded (POST /employee-skills/{id}/evidence)."""
    from backend.models.qualification import SopRevision
    _need(user, WRITE_ROLES, "只有人事和管理员可以评定技能")
    e = db.get(Employee, body.employee_id)
    if e is None or e.status != "active":
        raise HTTPException(404, "员工不存在或已停用")
    skill = db.get(Skill, body.skill_id) if body.skill_id else (
        db.scalar(select(Skill).where(func.upper(Skill.code) == body.skill_code.strip().upper())) if body.skill_code else None)
    if skill is None or not skill.is_active:
        raise HTTPException(404, "技能不存在或已停用")
    if body.level > skill.max_level:
        raise HTTPException(400, f"「{skill.name}」最高只有 L{skill.max_level}")
    day = business_date()
    valid_from = body.valid_from or day
    valid_until = body.valid_until or (q.add_months(valid_from, skill.validity_months) if skill.validity_months else None)
    if valid_until and valid_until < valid_from:
        raise HTTPException(400, "有效期结束不能早于开始")
    assessed_on = body.assessed_on or valid_from
    if body.assessor_employee_id:
        if body.assessor_employee_id == e.id:
            raise HTTPException(400, "评估人不能是本人")
        assessor = db.get(Employee, body.assessor_employee_id)
        if assessor is None:
            raise HTTPException(404, "评估人不存在")
        if skill.max_level == 3:
            own = q.current_assessment(db, assessor.id, skill.id)
            if own is None or q.assessment_state(own, skill, assessed_on) != "valid" or own.level < 3:
                raise HTTPException(400, f"评估人 {assessor.name} 自己的「{skill.name}」要达到 L3 且在有效期内")
    elif e.user_id and e.user_id == user.id:
        raise HTTPException(400, "不能给自己评定技能")
    if body.sop_revision_id:
        rev = db.get(SopRevision, body.sop_revision_id)
        if rev is None:
            raise HTTPException(404, "SOP 版本不存在")
    assessed_by = (body.assessed_by or "").strip() or (db.get(Employee, body.assessor_employee_id).name if body.assessor_employee_id else _actor(user))
    replaced = db.scalars(select(EmployeeSkill).where(EmployeeSkill.employee_id == e.id, EmployeeSkill.skill_id == skill.id,
                                                      EmployeeSkill.status == "active")).all()
    for old in replaced:
        old.status, old.revoked_by, old.revoked_at, old.revoke_reason = "superseded", _actor(user), datetime.utcnow(), "新的评定取代"
    es = EmployeeSkill(employee_id=e.id, skill_id=skill.id, level=body.level, valid_from=valid_from, valid_until=valid_until,
                       assessed_by=assessed_by[:100], assessor_employee_id=body.assessor_employee_id, assessed_on=assessed_on,
                       sop_revision_id=body.sop_revision_id, status="active", notes=(body.notes or "").strip() or None,
                       recorded_by=_actor(user))
    db.add(es)
    db.flush()
    db.add(AuditLog(username=user.username, user_display=_actor(user), action="skill_assessed", target_table="employee_skills",
                    target_id=str(es.id), detail=f"{e.name}（{e.emp_no}）{skill.name} L{body.level}，{valid_from:%d.%m.%Y}–"
                                                 f"{valid_until.strftime('%d.%m.%Y') if valid_until else '不限'}，评估人 {assessed_by}"
                                                 + (f"（取代 {len(replaced)} 条旧评定）" if replaced else "")))
    db.commit()
    q.qualification_changed(db, [e.id])
    out = _es_dict(db, es, skill)
    out["needs_certificate"] = skill.requires_certificate and not es.evidence_file_id
    return out


@router.post("/employee-skills/{es_id}/evidence")
async def upload_evidence(es_id: int, file: UploadFile = File(...), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The certificate / assessment record / written appointment; also filed in the personnel file (证书)."""
    _need(user, WRITE_ROLES, "只有人事和管理员可以上传证书")
    es = db.get(EmployeeSkill, es_id)
    if es is None or es.status != "active":
        raise HTTPException(404, "评定不存在或已失效")
    skill = db.get(Skill, es.skill_id)
    blob = await store_upload(db, file, _actor(user))
    es.evidence_file_id = blob.id
    db.add(EmployeeDocument(employee_id=es.employee_id, category="certificate", title=f"资质证书：{skill.name}"[:200], file_id=blob.id,
                            source="upload", valid_until=es.valid_until, uploaded_by=_actor(user),
                            notes=f"技能评定 #{es.id}（{skill.code} L{es.level}）"))
    db.add(AuditLog(username=user.username, user_display=_actor(user), action="skill_evidence_uploaded", target_table="employee_skills",
                    target_id=str(es.id), detail=f"{skill.code} 证书 {blob.filename}"))
    db.commit()
    q.qualification_changed(db, [es.employee_id])
    return _es_dict(db, es, skill)


@router.get("/employee-skills/{es_id}/evidence")
def get_evidence(es_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _need(user, WRITE_ROLES, "证书文件只有人事可以查看")
    es = db.get(EmployeeSkill, es_id)
    if es is None or not es.evidence_file_id:
        raise HTTPException(404, "证书不存在")
    return file_response(db.get(FileBlob, es.evidence_file_id), inline=True)


class RevokeIn(BaseModel):
    reason: str = Field(min_length=2, max_length=300)


@router.post("/employee-skills/{es_id}/revoke")
def revoke(es_id: int, body: RevokeIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Withdraw an assessment (e.g. a serious quality problem, certificate withdrawn): dispatch is blocked at once."""
    _need(user, WRITE_ROLES, "只有人事和管理员可以撤销评定")
    es = db.get(EmployeeSkill, es_id)
    if es is None or es.status != "active":
        raise HTTPException(404, "评定不存在或已失效")
    es.status, es.revoked_by, es.revoked_at, es.revoke_reason = "revoked", _actor(user), datetime.utcnow(), body.reason.strip()
    skill = db.get(Skill, es.skill_id)
    e = db.get(Employee, es.employee_id)
    db.add(AuditLog(username=user.username, user_display=_actor(user), action="skill_revoked", target_table="employee_skills",
                    target_id=str(es.id), detail=f"{e.name if e else es.employee_id} {skill.name if skill else es.skill_id}：{body.reason.strip()}"))
    db.commit()
    q.qualification_changed(db, [es.employee_id])
    return _es_dict(db, es, skill)


# ── requirements ────────────────────────────────────────────────────────────

def _req_dict(db: Session, r: SkillRequirement) -> dict:
    from backend.models.domain import WorkPackage
    from backend.models.operation import OperationType
    skill = db.get(Skill, r.skill_id)
    op = db.get(OperationType, r.operation_type_id) if r.operation_type_id else None
    pkg = db.get(WorkPackage, r.work_package_id) if r.work_package_id else None
    return {"id": r.id, "skill_id": r.skill_id, "skill_code": skill.code if skill else None, "skill_name": skill.name if skill else None,
            "min_level": r.min_level, "operation_type_id": r.operation_type_id, "operation_code": op.code if op else None,
            "operation_name": op.name if op else None, "work_package_id": r.work_package_id,
            "package_no": pkg.package_no if pkg else None, "package_name": pkg.name if pkg else None,
            "warehouse_code": pkg.warehouse_code if pkg else (op.warehouse_code if op else None),
            "notes": r.notes, "created_by": r.created_by}


@router.get("/requirements")
def list_requirements(operation_type_id: Optional[int] = None, work_package_id: Optional[int] = None,
                      user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _need(user, READ_ROLES)
    stmt = select(SkillRequirement).order_by(SkillRequirement.operation_type_id, SkillRequirement.work_package_id, SkillRequirement.id)
    if operation_type_id:
        stmt = stmt.where(SkillRequirement.operation_type_id == operation_type_id)
    if work_package_id:
        stmt = stmt.where(SkillRequirement.work_package_id == work_package_id)
    return [_req_dict(db, r) for r in db.scalars(stmt).all()]


class RequirementIn(BaseModel):
    skill_id: int
    min_level: int = Field(default=2, ge=1, le=3)
    operation_type_id: Optional[int] = Field(default=None, ge=1)
    work_package_id: Optional[int] = Field(default=None, ge=1)
    notes: Optional[str] = Field(default=None, max_length=500)


def _check_requirement(db: Session, body: RequirementIn, req_id: Optional[int] = None) -> Skill:
    from backend.models.domain import WorkPackage
    from backend.models.operation import OperationType
    skill = db.get(Skill, body.skill_id)
    if skill is None or not skill.is_active:
        raise HTTPException(404, "技能不存在或已停用")
    if not body.operation_type_id and not body.work_package_id:
        raise HTTPException(400, "请选择作业类型或工作包（也可以两个都选：只对这个工作包里的这类作业生效）")
    if body.min_level > skill.max_level:
        raise HTTPException(400, f"「{skill.name}」最高只有 L{skill.max_level}")
    if body.operation_type_id and db.get(OperationType, body.operation_type_id) is None:
        raise HTTPException(404, "作业类型不存在")
    if body.work_package_id and db.get(WorkPackage, body.work_package_id) is None:
        raise HTTPException(404, "工作包不存在")
    dup = db.scalar(select(SkillRequirement.id).where(
        SkillRequirement.skill_id == skill.id,
        SkillRequirement.operation_type_id.is_(None) if not body.operation_type_id else SkillRequirement.operation_type_id == body.operation_type_id,
        SkillRequirement.work_package_id.is_(None) if not body.work_package_id else SkillRequirement.work_package_id == body.work_package_id,
        SkillRequirement.id != (req_id or -1)))
    if dup:
        raise HTTPException(409, "这条要求已经有了，改它的最低等级即可")
    return skill


@router.post("/requirements", status_code=201)
def create_requirement(body: RequirementIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """From now on dispatching to this operation type / work package needs the skill at min_level."""
    _need(user, REQUIREMENT_ROLES, "只有人事、管理人员和运营总监可以设置作业要求")
    skill = _check_requirement(db, body)
    r = SkillRequirement(skill_id=skill.id, min_level=body.min_level, operation_type_id=body.operation_type_id,
                         work_package_id=body.work_package_id, notes=(body.notes or "").strip() or None, created_by=_actor(user))
    db.add(r)
    db.flush()
    out = _req_dict(db, r)
    db.add(AuditLog(username=user.username, user_display=_actor(user), action="skill_requirement_added", target_table="skill_requirements",
                    target_id=str(r.id), detail=f"{out['package_no'] or ''} {out['operation_name'] or ''} 要求 {skill.name} ≥ L{r.min_level}".strip()))
    db.commit()
    return out


@router.put("/requirements/{req_id}")
def update_requirement(req_id: int, body: RequirementIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _need(user, REQUIREMENT_ROLES, "只有人事、管理人员和运营总监可以设置作业要求")
    r = db.get(SkillRequirement, req_id)
    if r is None:
        raise HTTPException(404, "要求不存在")
    skill = _check_requirement(db, body, r.id)
    before = f"{r.min_level}"
    r.skill_id, r.min_level, r.operation_type_id, r.work_package_id = skill.id, body.min_level, body.operation_type_id, body.work_package_id
    r.notes = (body.notes or "").strip() or None
    db.add(AuditLog(username=user.username, user_display=_actor(user), action="skill_requirement_changed", target_table="skill_requirements",
                    target_id=str(r.id), detail=f"{skill.name} L{before} → L{r.min_level}"))
    db.commit()
    return _req_dict(db, r)


@router.delete("/requirements/{req_id}")
def delete_requirement(req_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _need(user, REQUIREMENT_ROLES, "只有人事、管理人员和运营总监可以设置作业要求")
    r = db.get(SkillRequirement, req_id)
    if r is None:
        raise HTTPException(404, "要求不存在")
    out = _req_dict(db, r)
    db.delete(r)
    db.add(AuditLog(username=user.username, user_display=_actor(user), action="skill_requirement_removed", target_table="skill_requirements",
                    target_id=str(req_id), detail=f"{out['package_no'] or ''} {out['operation_name'] or ''} 不再要求 {out['skill_name']}".strip()))
    db.commit()
    return {"ok": True}


# ── expiring, dry-run check, snapshot ───────────────────────────────────────

@router.get("/expiring")
def expiring(days: int = Query(q.EXPIRY_WARN_DAYS, ge=1, le=365), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Assessments expiring within `days` and those expired in the last 90 days (scope-limited)."""
    _need(user, READ_ROLES)
    return q.expiring(db, business_date(), days, _visible_ids(db, user))


@router.post("/expiring/notify")
def notify_expiring(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Send HR one message per assessment expiring within 30 days that has not been announced yet."""
    _need(user, WRITE_ROLES)
    sent = q.notify_all_expiring(db, business_date())
    db.commit()
    return {"sent": sent}


class CheckIn(BaseModel):
    employee_ids: list[int] = Field(min_length=1, max_length=200)
    operation_type_id: Optional[int] = None
    work_package_id: Optional[int] = None
    day: Optional[date] = None


@router.post("/check")
def check(body: CheckIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Dry run of the dispatch gate (nothing is saved, HR is not notified): what would block, what would warn."""
    _need(user, READ_ROLES)
    require_team_member(db, user, body.employee_ids)
    visible = _visible_ids(db, user)
    if visible is not None and set(body.employee_ids) - visible:
        raise HTTPException(403, "有员工不在你的范围内")
    warnings: list[dict] = []
    problems = q.check_qualified(db, body.employee_ids, body.operation_type_id, body.work_package_id, body.day or business_date(), warnings)
    return {"ok": not problems, "problems": problems, "warnings": warnings,
            "requirements": [{"skill_code": n["skill"].code, "skill_name": n["skill"].name, "min_level": n["min_level"], "sources": n["sources"]}
                             for n in q.requirements_for(db, body.operation_type_id, body.work_package_id)],
            "sop_revisions": [sr.revision_dict(r) for r in sr.current_revisions_for(db, body.work_package_id, body.operation_type_id)]}


@router.get("/sop-revision-for")
def sop_revision_for(work_package_id: Optional[int] = None, operation_type_id: Optional[int] = None,
                     user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The SOP revision a job of this package / operation type would freeze (services.sop_revisions.current_revision_for)."""
    _need(user, READ_ROLES)
    found = sr.current_revision_for(db, work_package_id, operation_type_id)
    if found is None:
        return None
    revision_id, code, no, sha = found
    return {"revision_id": revision_id, "sop_code": code, "revision_no": no, "content_sha256": sha}


@router.get("/qualification-snapshot")
def qualification_snapshot(warehouse_code: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """What the warehouse's WMS gets (services.qualification.snapshot_for_warehouse): emp_no → skill codes / levels,
    earliest expiry, allowed work packages and delivery models. No names, no files."""
    from backend.services.access import require_site_scope
    _need(user, WRITE_ROLES | {"mgr", "warehouse_manager", "operations_director", "regional_manager"})
    code = require_site_scope(db, user, warehouse_code)
    return {"warehouse_code": code, "generated_at": datetime.utcnow().isoformat() + "Z", "day": business_date().isoformat(),
            "employees": q.snapshot_for_warehouse(db, code)}
