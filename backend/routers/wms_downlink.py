"""客户仓 WMS · 下发通道 (P0-8) and 工单映射 (design 3.4).

GET /api/v1/wms/downlink — read by the client-warehouse WMS every integration round with its ingest key (X-API-Key, the
same key it pushes work records with; bound to one WmsInstance by the 对接码). Answers the versioned snapshot of that
instance's warehouse (services/wms_downlink.py), with ETag = version; If-None-Match with the current version → 304.

/api/v1/wms/instances/{id}/order-mappings — the mapping table HR keeps per WMS: (external system, document type, owner,
task type) → work package + operation code. Edited by admin / operations director; the WMS gets it with the next pull."""
from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.audit_log import AuditLog
from backend.models.domain import WorkPackage
from backend.models.operation import OperationType
from backend.models.user import User
from backend.models.wms_link import WmsInstance, WmsOrderMapping
from backend.services import wms_downlink as dl

router = APIRouter(prefix="/api/v1/wms", tags=["client warehouse WMS · downlink"])
MAPPING_ROLES = {"admin", "operations_director"}
_SYSTEM_CODE = re.compile(r"^[A-Za-z0-9_.\-]{1,60}$")


# ── the downlink (WMS → HR, key-authenticated) ───────────────────────────────

@router.get("/downlink")
def downlink(x_api_key: Optional[str] = Header(None), if_none_match: Optional[str] = Header(None), db: Session = Depends(get_db)):
    """Snapshot for the WMS this key belongs to: work packages, 工单映射, qualifications (emp_no → skills, allowed packages,
    delivery models), the dispatch lists of open jobs, SOP revisions, HR's own jobs (labour / hub only) and — only while
    the HR setting wms_roster_enabled is on (default off; PUT /api/v1/wms/roster-sync) — the roster with each person's
    emp_no, short name (「Ahmed K.」, or only the emp_no by wms_roster_name_policy) and HR user id. Off: no names at all.
    Never addresses, documents, pay or health; no SKUs, no prices."""
    inst = dl.instance_for_key(db, x_api_key)
    snap = dl.build_snapshot(db, inst)
    dl.record_pull(db, inst, snap["version"])
    db.commit()
    headers = {"ETag": f'"{snap["version"]}"', "Cache-Control": "no-store"}
    if dl.etag_matches(if_none_match, snap["version"]):
        return Response(status_code=304, headers=headers)
    return JSONResponse(snap, headers=headers)


# ── 工单映射 (HR users) ───────────────────────────────────────────────────────

def _editor(user: User) -> None:
    if user.role not in MAPPING_ROLES:
        raise HTTPException(403, "只有管理员和运营总监可以维护工单映射")


def _instance(db: Session, inst_id: int) -> WmsInstance:
    inst = db.get(WmsInstance, inst_id)
    if inst is None:
        raise HTTPException(404, "这个客户仓 WMS 不存在")
    if not inst.warehouse_code:
        raise HTTPException(422, "这个 WMS 还没有对应的本系统仓库：先在「设置」里填仓库代码，映射才知道用哪个仓库的工作包")
    return inst


class EvidenceIn(BaseModel):
    type: str = Field(min_length=1, max_length=30)
    count: int = Field(default=1, ge=1, le=50)


class MappingIn(BaseModel):
    external_system_code: Optional[str] = Field(default=None, max_length=60)
    external_doc_type: str = Field(default="", max_length=30)
    owner_code: Optional[str] = Field(default=None, max_length=100)
    task_type: str = Field(default="", max_length=30)
    work_package_id: int
    operation_type_id: Optional[int] = None
    operation_code: Optional[str] = Field(default=None, max_length=30)
    daily_capacity: int = Field(default=0, ge=0, le=1_000_000)
    capacity_unit: str = "orders"
    release_target: str = "auto"
    required_evidence: list[EvidenceIn] = Field(default_factory=list, max_length=20)
    active: bool = True
    notes: Optional[str] = Field(default=None, max_length=300)


def _clean(db: Session, inst: WmsInstance, body: MappingIn) -> dict:
    """Checked values for a mapping row, with Chinese messages the editor shows as they are."""
    system = (body.external_system_code or "").strip()
    if system and not _SYSTEM_CODE.match(system):
        raise HTTPException(422, "外部系统代码只能用字母、数字和 - _ .（要和 WMS「外部系统」里登记的代码一模一样）")
    doc_type = (body.external_doc_type or "").strip().lower()
    task_type = (body.task_type or "").strip()
    if task_type and task_type not in dl.WMS_TASK_TYPES:
        raise HTTPException(422, f"作业类型 {task_type} 不在 WMS 的作业类型里")
    if not doc_type and not task_type:
        raise HTTPException(422, "单据类型和作业类型至少填一个：否则这一条会把这个 WMS 的所有工单都映射到同一个工作包")
    pkg = db.get(WorkPackage, body.work_package_id)
    problem = dl.package_sendable(pkg, inst.warehouse_code, dl._today()) if pkg is not None else "工作包不存在"
    if pkg is None or (pkg.warehouse_code or "").upper() != inst.warehouse_code.upper():
        raise HTTPException(422, problem or "工作包不存在")
    if pkg.status in ("completed", "cancelled"):
        raise HTTPException(422, f"工作包 {pkg.package_no}：{problem}，不能再映射工单")
    op = None
    if body.operation_type_id:
        op = db.get(OperationType, body.operation_type_id)
    elif (body.operation_code or "").strip():
        op = db.scalar(select(OperationType).where(OperationType.code == body.operation_code.strip().upper()))
        if op is None:
            raise HTTPException(422, f"作业代码 {body.operation_code.strip().upper()} 不存在：先在「作业类型」里建，价格和工资才对得上")
    if body.operation_type_id and op is None:
        raise HTTPException(422, "作业类型不存在")
    if op is not None and op.warehouse_code and op.warehouse_code.upper() != inst.warehouse_code.upper():
        raise HTTPException(422, f"作业代码 {op.code} 只用于仓库 {op.warehouse_code}")
    if body.capacity_unit not in dl.CAPACITY_UNITS:
        raise HTTPException(422, "产能单位只能是 单 或 件")
    if body.release_target not in dl.RELEASE_TARGETS:
        raise HTTPException(422, "放行方式无效")
    return {"external_system_code": system or None, "external_doc_type": doc_type, "owner_code": (body.owner_code or "").strip() or None,
            "task_type": task_type, "work_package_id": pkg.id, "operation_type_id": op.id if op else None,
            "operation_code": op.code if op else None, "daily_capacity": body.daily_capacity, "capacity_unit": body.capacity_unit,
            "release_target": body.release_target,
            "required_evidence_json": json.dumps([e.model_dump() for e in body.required_evidence], ensure_ascii=False) if body.required_evidence else None,
            "active": body.active, "notes": (body.notes or "").strip() or None}


def _key(values: dict) -> tuple:
    return (values["external_system_code"] or "", values["external_doc_type"] or "", values["owner_code"] or "", values["task_type"] or "")


def _duplicate(db: Session, inst: WmsInstance, values: dict, exclude_id: Optional[int] = None) -> Optional[WmsOrderMapping]:
    if not values["active"]:
        return None
    for m in db.scalars(select(WmsOrderMapping).where(WmsOrderMapping.instance_id == inst.id, WmsOrderMapping.active.is_(True))).all():
        if m.id != exclude_id and _key({"external_system_code": m.external_system_code, "external_doc_type": m.external_doc_type,
                                        "owner_code": m.owner_code, "task_type": m.task_type}) == _key(values):
            return m
    return None


def mapping_dict(db: Session, inst: WmsInstance, m: WmsOrderMapping) -> dict:
    pkg = db.get(WorkPackage, m.work_package_id)
    op = db.get(OperationType, m.operation_type_id) if m.operation_type_id else None
    reason = None if not m.active else dl.package_sendable(pkg, inst.warehouse_code, dl._today())
    entry = dl.mapping_entry(db, m, pkg) if pkg is not None else {}
    return {"id": m.id, "instance_id": m.instance_id, "external_system_code": m.external_system_code, "external_doc_type": m.external_doc_type,
            "owner_code": m.owner_code, "task_type": m.task_type, "task_type_label": dl.WMS_TASK_TYPES.get(m.task_type, "任何作业类型") if m.task_type else "任何作业类型",
            "work_package_id": m.work_package_id, "package_no": pkg.package_no if pkg else None, "package_name": pkg.name if pkg else None,
            "package_status": pkg.status if pkg else None,
            "delivery_model": pkg.delivery_model if pkg else None, "delivery_model_label": dl.DELIVERY_MODEL_LABELS.get(pkg.delivery_model) if pkg else None,
            "operation_type_id": m.operation_type_id, "operation_code": m.operation_code, "operation_name": op.name if op else None,
            "daily_capacity": m.daily_capacity, "capacity_unit": m.capacity_unit, "release_target": m.release_target,
            "required_evidence": dl.evidence_list(m.required_evidence_json), "active": m.active, "notes": m.notes,
            "sent": m.active and reason is None, "not_sent_reason": reason if m.active else "已停用",
            "sop_revision": entry.get("sop_revision"), "required_skills": entry.get("required_skills", []),
            "updated_by": m.updated_by or m.created_by, "updated_at": (m.updated_at or m.created_at).isoformat() if (m.updated_at or m.created_at) else None}


def _audit(db: Session, user: User, inst: WmsInstance, m: WmsOrderMapping, action: str) -> None:
    pkg = db.get(WorkPackage, m.work_package_id)
    db.add(AuditLog(username=user.username, user_display=user.display_name, action=f"wms_order_mapping_{action}",
                    target_table="wms_order_mappings", target_id=str(m.id),
                    detail=(f"{inst.name}: {m.external_system_code or '任何系统'} · {m.external_doc_type or '任何单据'} · {m.owner_code or '任何货主'} · "
                            f"{m.task_type or '任何作业类型'} → {pkg.package_no if pkg else m.work_package_id} {m.operation_code or ''}"
                            f"{'' if m.active else '（停用）'}")[:1000]))


@router.get("/instances/{inst_id}/order-mappings")
def list_mappings(inst_id: int, include_inactive: bool = False, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The mapping rows of this WMS plus the choices for the editor and the downlink status."""
    _editor(user)
    inst = _instance(db, inst_id)
    stmt = select(WmsOrderMapping).where(WmsOrderMapping.instance_id == inst.id)
    if not include_inactive:
        stmt = stmt.where(WmsOrderMapping.active.is_(True))
    rows = [mapping_dict(db, inst, m) for m in db.scalars(stmt.order_by(WmsOrderMapping.active.desc(), WmsOrderMapping.id)).all()]
    day = dl._today()
    packages = db.scalars(select(WorkPackage).where(WorkPackage.warehouse_code == inst.warehouse_code,
                                                    WorkPackage.status.in_(("draft", "active", "paused"))).order_by(WorkPackage.package_no)).all()
    ops = db.scalars(select(OperationType).where(OperationType.is_active.is_(True)).order_by(OperationType.code)).all()
    return {"instance": {"id": inst.id, "name": inst.name, "warehouse_code": inst.warehouse_code,
                         "paired": bool(inst.ingest_source_id), "downlink_pulled_at": inst.downlink_pulled_at.isoformat() + "Z" if inst.downlink_pulled_at else None,
                         "downlink_version": inst.downlink_version},
            "rows": rows,
            "options": {"task_types": [{"code": k, "label": v} for k, v in dl.WMS_TASK_TYPES.items()],
                        "capacity_units": [{"code": k, "label": v} for k, v in dl.CAPACITY_UNITS.items()],
                        "release_targets": [{"code": k, "label": v} for k, v in dl.RELEASE_TARGETS.items()],
                        "delivery_models": dl.DELIVERY_MODEL_LABELS,
                        "work_packages": [{"id": p.id, "package_no": p.package_no, "name": p.name, "delivery_model": p.delivery_model,
                                           "status": p.status, "sendable": dl.package_sendable(p, inst.warehouse_code, day) is None,
                                           "problem": dl.package_sendable(p, inst.warehouse_code, day)} for p in packages],
                        "operation_types": [{"id": o.id, "code": o.code, "name": o.name, "unit": o.unit} for o in ops
                                            if not o.warehouse_code or o.warehouse_code.upper() == inst.warehouse_code.upper()]}}


@router.post("/instances/{inst_id}/order-mappings", status_code=201)
def create_mapping(inst_id: int, body: MappingIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _editor(user)
    inst = _instance(db, inst_id)
    values = _clean(db, inst, body)
    dup = _duplicate(db, inst, values)
    if dup is not None:
        raise HTTPException(409, f"已经有一条同样条件的映射（#{dup.id}）：直接改那一条")
    who = user.display_name or user.username
    m = WmsOrderMapping(instance_id=inst.id, created_by=who, updated_by=who, **values)
    db.add(m)
    db.flush()
    _audit(db, user, inst, m, "create")
    db.commit()
    return mapping_dict(db, inst, m)


@router.put("/instances/{inst_id}/order-mappings/{mapping_id}")
def update_mapping(inst_id: int, mapping_id: int, body: MappingIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _editor(user)
    inst = _instance(db, inst_id)
    m = db.get(WmsOrderMapping, mapping_id)
    if m is None or m.instance_id != inst.id:
        raise HTTPException(404, "映射不存在")
    values = _clean(db, inst, body)
    dup = _duplicate(db, inst, values, exclude_id=m.id)
    if dup is not None:
        raise HTTPException(409, f"已经有一条同样条件的映射（#{dup.id}）：直接改那一条")
    for k, v in values.items():
        setattr(m, k, v)
    m.updated_by, m.updated_at = user.display_name or user.username, datetime.utcnow()
    _audit(db, user, inst, m, "update")
    db.commit()
    return mapping_dict(db, inst, m)


@router.delete("/instances/{inst_id}/order-mappings/{mapping_id}")
def deactivate_mapping(inst_id: int, mapping_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """停用 (kept for the audit trail). The WMS deactivates its copy with the next pull; its open orders go back to 待映射."""
    _editor(user)
    inst = _instance(db, inst_id)
    m = db.get(WmsOrderMapping, mapping_id)
    if m is None or m.instance_id != inst.id:
        raise HTTPException(404, "映射不存在")
    m.active, m.updated_by, m.updated_at = False, user.display_name or user.username, datetime.utcnow()
    _audit(db, user, inst, m, "deactivate")
    db.commit()
    return mapping_dict(db, inst, m)


@router.get("/instances/{inst_id}/downlink-preview")
def downlink_preview(inst_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """What this WMS gets with its next pull (same builder as /downlink), plus the counts."""
    _editor(user)
    inst = _instance(db, inst_id)
    snap = dl.build_snapshot(db, inst)
    return {"summary": dl.summary(snap), "last_pulled_at": inst.downlink_pulled_at.isoformat() + "Z" if inst.downlink_pulled_at else None,
            "last_pulled_version": inst.downlink_version, "up_to_date": inst.downlink_version == snap["version"], "snapshot": snap}


# ── 人员名单的显示名 (phase 2, contract R1; docs/HR与WMS仓库打通方案.md 1.4 第 5 条) ─────────

class RosterNamePolicyIn(BaseModel):
    policy: str = Field(pattern=r"^(short|emp_no)$")


def _policy_view(db: Session) -> dict:
    from backend.models.system_setting import SystemSetting
    row = db.get(SystemSetting, dl.ROSTER_NAME_POLICY_KEY)
    return {"policy": dl.roster_name_policy(db), "default": dl.ROSTER_NAME_POLICY_DEFAULT,
            "options": [{"code": k, "label": v} for k, v in dl.ROSTER_NAME_POLICIES.items()],
            "updated_by": row.updated_by if row is not None else None,
            "updated_at": row.updated_at.isoformat() + "Z" if row is not None and row.updated_at else None,
            "note": "名单和单点登录都按这个设置把名字带进 WMS；客户门户和甲方账号永远看不到工人姓名。改了以后，WMS 下一轮同步（约 1 分钟）生效。"}


@router.get("/roster-name-policy")
def get_roster_name_policy(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """What name the roster and single sign-on carry into the WMS (admin and operations director may read it)."""
    _editor(user)
    return _policy_view(db)


@router.put("/roster-name-policy")
def set_roster_name_policy(body: RosterNamePolicyIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Admin only. Stored as the system setting wms_roster_name_policy (the same one 系统设置 edits), audited."""
    if user.role != "admin":
        raise HTTPException(403, "只有管理员可以改人员名单带不带姓名")
    from backend.services import settings_store
    old = dl.roster_name_policy(db)
    settings_store.load(db)   # compare against the database, not this process's cache (another worker may have saved)
    try:
        settings_store.save(db, {dl.ROSTER_NAME_POLICY_KEY: body.policy}, user.display_name or user.username)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    if old != body.policy:
        db.add(AuditLog(username=user.username, user_display=user.display_name, action="wms_roster_name_policy",
                        target_table="system_settings", target_id=dl.ROSTER_NAME_POLICY_KEY,
                        detail=f"WMS 人员名单显示名：{dl.ROSTER_NAME_POLICIES.get(old, old)} → {dl.ROSTER_NAME_POLICIES[body.policy]}"))
    db.commit()
    settings_store.load(db)
    return _policy_view(db)
