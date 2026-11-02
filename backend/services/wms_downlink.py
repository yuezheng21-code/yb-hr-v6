"""HR → WMS 下发通道 (P0-8 of docs/WMS作业中枢与仓库方系统对接方案.md): the read-only snapshot a client-warehouse WMS
pulls from GET /api/v1/wms/downlink with its ingest key (the X-API-Key it pushes work records with). The key is bound
to exactly one WmsInstance (WmsInstance.ingest_source_id, set by the 对接码), so the snapshot is always that instance's
warehouse and nothing else.

Content (one warehouse, one business day):
· work_packages  — active / paused packages of the warehouse that have not ended: package_no, name, delivery_model,
                   customer (company name), status, valid_from / valid_until, required_skills (package-wide),
                   operation_skills (per operation code: package + operation requirements together), sop (current
                   bound revision of the package).
· mappings       — the instance's 工单映射 (WmsOrderMapping) in the row format of the WMS's apply_hr_mapping_snapshot,
                   plus required_skills for that package + operation.
· qualifications — services.qualification.snapshot_for_warehouse: emp_no → skill codes / levels / expiry, allowed
                   packages, delivery models. No names, no certificate files.
· dispatch       — open HR jobs of the warehouse: job_no, external_ref, work_package_code, status, emp_nos.
· skill_names    — the skill catalogue (code → name) so the WMS can name a missing skill in its refusal message.

Data rule (wms/EU_CROSS_BORDER_OPERATING_MODEL.md, design 四): nothing personal beyond emp_no and skill levels, no SKUs,
no prices. `version` is a SHA-256 over the content (not the generation time): unchanged data → same version, so the
WMS sends If-None-Match and gets 304. The content includes the business day, so validity is re-evaluated daily."""
from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timedelta
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from backend.models.domain import WorkPackage
from backend.models.employee import Employee
from backend.models.finance import Customer
from backend.models.operation import OperationType
from backend.models.qualification import Skill, SkillRequirement
from backend.models.wms_link import WmsInstance, WmsOrderMapping
from backend.models.work_job import WorkJob, WorkJobMember

SCHEMA = 1
# WMS vocabularies (wms/ext/workorders.py TASK_TYPES / CAPACITY_UNITS / RELEASE_TARGETS): the WMS skips rows with others
WMS_TASK_TYPES = {"unload": "卸柜", "receive": "收货", "putaway": "上架", "pick": "拣货", "pack": "打包", "outbound": "出库交运",
                  "return_inspection": "退货鉴定", "repair": "维修", "relabel": "换标", "kitting": "组套", "dekitting": "拆套",
                  "photo": "拍照", "inspection": "质检", "repack": "重新包装", "destruction": "销毁", "count": "盘点",
                  "transfer": "调拨 / 移库", "claims": "售后理赔", "customs": "清关协同", "other": "其他"}
CAPACITY_UNITS = {"orders": "单", "units": "件"}
RELEASE_TARGETS = {"auto": "自动（按作业类型）", "task": "作业任务", "return": "退货单", "vas": "增值单", "inbound": "入库单"}
DELIVERY_MODEL_LABELS = {"werkvertrag": "承揽（Yuan Bo）", "dienstvertrag": "服务合同（CDW）", "aueg": "派遣（Rental 579）"}
PACKAGE_STATUSES = ("active", "paused")
OPEN_JOB_STATUSES = ("open", "in_progress", "paused")
MAX_DISPATCH_JOBS = 2000
PULL_RECORD_SECONDS = 300  # write the instance's "last pulled" at most every 5 minutes unless the version changed


def _today() -> date:
    from backend.services.access import business_date
    return business_date()


# ── authentication ───────────────────────────────────────────────────────────

def instance_for_key(db: Session, x_api_key: Optional[str]) -> WmsInstance:
    """The client-warehouse WMS this ingest key belongs to. 401 for a missing / wrong / disabled key, 403 for a valid
    key that is not a WMS pairing key (e.g. a ybkpi or unloading-app source) or an instance without a warehouse."""
    from backend.routers.operations import authenticate_source
    src = authenticate_source(db, x_api_key, None)
    inst = db.scalar(select(WmsInstance).where(WmsInstance.ingest_source_id == src.id))
    if inst is None:
        raise HTTPException(403, "这把密钥不是客户仓 WMS 的对接密钥：下发通道只给用「生成对接码」配对的 WMS")
    if not inst.active:
        raise HTTPException(403, "这个客户仓 WMS 在 HR 里已停用")
    if not inst.warehouse_code:
        raise HTTPException(403, "这个客户仓 WMS 在 HR 里没有对应的仓库")
    if (src.default_warehouse or "").strip().upper() not in ("", inst.warehouse_code.strip().upper()):
        # the instance's warehouse was changed after pairing: pushes would still land in the old one
        raise HTTPException(409, f"这个 WMS 在 HR 里改成了仓库 {inst.warehouse_code}，但推送密钥还绑定在 {src.default_warehouse}：请在 HR 重新生成对接码并粘贴到 WMS")
    return inst


# ── pieces ───────────────────────────────────────────────────────────────────

def _req_list(reqs: list[dict]) -> list[dict]:
    return sorted(({"code": r["skill"].code, "min_level": int(r["min_level"])} for r in reqs if r["min_level"] > 0),
                  key=lambda x: x["code"])


def _packages(db: Session, warehouse_code: str, day: date) -> list[WorkPackage]:
    return db.scalars(select(WorkPackage).where(
        WorkPackage.warehouse_code == warehouse_code, WorkPackage.status.in_(PACKAGE_STATUSES),
        or_(WorkPackage.effective_until.is_(None), WorkPackage.effective_until >= day)).order_by(WorkPackage.package_no)).all()


def package_sendable(pkg: Optional[WorkPackage], warehouse_code: str, day: date) -> Optional[str]:
    """Why a mapping to this package is not sent today (Chinese), or None when it is."""
    if pkg is None:
        return "工作包不存在"
    if (pkg.warehouse_code or "").upper() != (warehouse_code or "").upper():
        return f"工作包属于仓库 {pkg.warehouse_code}，不是这个 WMS 的仓库 {warehouse_code}"
    if pkg.status not in PACKAGE_STATUSES:
        return {"draft": "工作包还是草稿（未生效）", "completed": "工作包已结束", "cancelled": "工作包已取消"}.get(pkg.status, f"工作包状态 {pkg.status}")
    if pkg.effective_until and pkg.effective_until < day:
        return f"工作包 {pkg.effective_until:%d.%m.%Y} 已到期"
    return None


def _sop(db: Session, work_package_id: Optional[int], operation_type_id: Optional[int]) -> Optional[tuple]:
    from backend.services.sop_revisions import current_revision_for
    return current_revision_for(db, work_package_id, operation_type_id)


def _operation_skills(db: Session, pkg: WorkPackage) -> dict[str, list[dict]]:
    """{operation_code: [{code, min_level}]} for every operation type with a requirement that applies in this package
    (operation-wide, or operation + this package); the package-wide ones are included (requirements_for adds them)."""
    from backend.services.qualification import requirements_for
    op_ids = set(db.scalars(select(SkillRequirement.operation_type_id).where(
        SkillRequirement.operation_type_id.is_not(None),
        or_(SkillRequirement.work_package_id.is_(None), SkillRequirement.work_package_id == pkg.id))).all())
    out = {}
    for op in db.scalars(select(OperationType).where(OperationType.id.in_(op_ids or [-1])).order_by(OperationType.code)).all():
        reqs = _req_list(requirements_for(db, op.id, pkg.id))
        if reqs:
            out[op.code] = reqs
    return out


def package_entry(db: Session, pkg: WorkPackage) -> dict:
    from backend.services.qualification import requirements_for
    customer = db.get(Customer, pkg.customer_id)
    sop = _sop(db, pkg.id, None)
    return {"package_no": pkg.package_no, "name": pkg.name, "delivery_model": pkg.delivery_model,
            "customer": customer.name if customer else None, "status": pkg.status,
            "valid_from": pkg.effective_from.isoformat() if pkg.effective_from else None,
            "valid_until": pkg.effective_until.isoformat() if pkg.effective_until else None,
            "required_skills": _req_list(requirements_for(db, None, pkg.id)),
            "operation_skills": _operation_skills(db, pkg),
            "sop": {"revision_id": sop[0], "code": sop[1], "revision_no": sop[2], "sha256": sop[3]} if sop else None}


def evidence_list(raw: Optional[str]) -> list[dict]:
    try:
        data = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return [{"type": str(x.get("type", ""))[:30], "count": int(x.get("count") or 1)} for x in data
            if isinstance(x, dict) and x.get("type")][:20] if isinstance(data, list) else []


def mapping_entry(db: Session, m: WmsOrderMapping, pkg: WorkPackage) -> dict:
    """One row in the format of the WMS's apply_hr_mapping_snapshot (wms/ext/workorders.py)."""
    from backend.services.qualification import requirements_for
    sop = _sop(db, pkg.id, m.operation_type_id)
    return {"external_system_code": m.external_system_code or "", "external_doc_type": m.external_doc_type or "",
            "owner_code": m.owner_code or None, "task_type": m.task_type or "",
            "work_package_code": pkg.package_no, "operation_code": m.operation_code or "", "delivery_model": pkg.delivery_model,
            "daily_capacity": int(m.daily_capacity or 0), "capacity_unit": m.capacity_unit or "orders",
            "release_target": m.release_target or "auto",
            "sop_revision": {"id": sop[0], "sop_code": sop[1], "version": sop[2], "hash": sop[3]} if sop else None,
            "required_evidence": evidence_list(m.required_evidence_json),
            "required_skills": _req_list(requirements_for(db, m.operation_type_id, pkg.id))}


def _mappings(db: Session, inst: WmsInstance, day: date) -> list[dict]:
    rows = []
    for m, pkg in db.execute(select(WmsOrderMapping, WorkPackage).join(WorkPackage, WorkPackage.id == WmsOrderMapping.work_package_id)
                             .where(WmsOrderMapping.instance_id == inst.id, WmsOrderMapping.active.is_(True))
                             .order_by(WmsOrderMapping.id)).all():
        if package_sendable(pkg, inst.warehouse_code, day) is None:
            rows.append(mapping_entry(db, m, pkg))
    return rows


def _dispatch(db: Session, warehouse_code: str) -> list[dict]:
    jobs = db.scalars(select(WorkJob).where(WorkJob.warehouse_code == warehouse_code, WorkJob.status.in_(OPEN_JOB_STATUSES))
                      .order_by(WorkJob.id.desc()).limit(MAX_DISPATCH_JOBS)).all()
    if not jobs:
        return []
    members: dict[int, set[str]] = {}
    for job_id, emp_no in db.execute(select(WorkJobMember.job_id, Employee.emp_no).join(Employee, Employee.id == WorkJobMember.employee_id)
                                     .where(WorkJobMember.job_id.in_([j.id for j in jobs]))).all():
        if emp_no:
            members.setdefault(job_id, set()).add(emp_no)
    packages = {p.id: p.package_no for p in db.scalars(select(WorkPackage).where(
        WorkPackage.id.in_({j.work_package_id for j in jobs if j.work_package_id} or {-1}))).all()}
    return [{"job_no": j.job_no, "external_ref": j.external_ref or None, "work_package_code": packages.get(j.work_package_id),
             "status": j.status, "emp_nos": sorted(members.get(j.id, set()))}
            for j in sorted(jobs, key=lambda x: x.job_no)]


# ── the snapshot ─────────────────────────────────────────────────────────────

def snapshot_version(content: dict) -> str:
    raw = json.dumps(content, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def build_snapshot(db: Session, inst: WmsInstance, day: Optional[date] = None) -> dict:
    """{version, generated_at, schema, warehouse_code, day, work_packages, mappings, qualifications, dispatch, skill_names}."""
    from backend.services.qualification import snapshot_for_warehouse
    day = day or _today()
    code = (inst.warehouse_code or "").strip().upper()
    content = {"schema": SCHEMA, "warehouse_code": code, "day": day.isoformat(),
               "work_packages": [package_entry(db, p) for p in _packages(db, code, day)],
               "mappings": _mappings(db, inst, day),
               "qualifications": snapshot_for_warehouse(db, code, day),
               "dispatch": _dispatch(db, code),
               "skill_names": {s.code: s.name for s in db.scalars(select(Skill).where(Skill.is_active.is_(True)).order_by(Skill.code)).all()}}
    return {"version": snapshot_version(content), "generated_at": datetime.utcnow().replace(microsecond=0).isoformat() + "Z", **content}


def summary(snap: dict) -> dict:
    return {"version": snap["version"], "day": snap["day"], "work_packages": len(snap["work_packages"]),
            "mappings": len(snap["mappings"]), "employees": len(snap["qualifications"]),
            "dispatch_jobs": len(snap["dispatch"])}


def record_pull(db: Session, inst: WmsInstance, version: str, now: Optional[datetime] = None) -> None:
    """Remember that the WMS pulled (shown in HR as 「WMS 最近拉取」). Throttled: a write only when the version changed or
    the last record is older than PULL_RECORD_SECONDS. Caller commits."""
    now = now or datetime.utcnow()
    if inst.downlink_version != version or not inst.downlink_pulled_at or now - inst.downlink_pulled_at > timedelta(seconds=PULL_RECORD_SECONDS):
        inst.downlink_pulled_at, inst.downlink_version = now, version[:40]


def etag_matches(if_none_match: Optional[str], version: str) -> bool:
    if not if_none_match:
        return False
    tags = [t.strip().removeprefix("W/").strip('"') for t in if_none_match.split(",")]
    return version in tags or "*" in tags
