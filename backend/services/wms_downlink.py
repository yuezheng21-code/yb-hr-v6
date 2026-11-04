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
                   packages, delivery models. No names (names travel only in the roster, below), no certificate files.
· dispatch       — open HR jobs of the warehouse: job_no, external_ref, work_package_code, status, emp_nos.
· skill_names    — the skill catalogue (code → name) so the WMS can name a missing skill in its refusal message.
· wms_mode       — (0.10) the warehouse's WMS mode in HR (none / labour / hub / stock); the WMS uses it only when its own
                   mode is empty. The roster / hr_jobs rules below are unchanged.
· sop_revisions  — (contract C2) the CURRENT published revision of every active SOP bound (SopBinding) to a work package
                   sent here, or to an operation type used at this warehouse (in a sent mapping, a price of a sent
                   package, a skill requirement of a sent package, or an open job):
                   {id, sop_code, revision_no, version_label, title, sha256, change_class, steps: [{key, title, how,
                   checks: [str], evidence: [str]}], summary}. Steps come from the shenyisop-v1 structure of the revision
                   text; any other text gives steps [] and summary = its first 1500 characters as plain text. No
                   publisher, no files or images, no acknowledgements. A WMS that does not know the key ignores it.
· roster         — (phase 2, contract R1; docs/HR与WMS仓库打通方案.md 4.1) ONLY while the HR setting wms_roster_enabled is
                   on (default off; an admin turns it on with PUT /api/v1/wms/roster-sync after confirming that the
                   record of processing activities (VVT) is updated and the employees are informed, 6.6). Off → the key
                   is absent and the WMS keeps its phase-1 behaviour (accounts made at single sign-on, nobody switched
                   off by a roster). On → who may work at the warehouse today, by the rule of the qualification snapshot
                   (services/sites.sites_on: home + secondary warehouses + an active placement covering today; with the
                   switch 「只凭驻场进场」 on only the placement — 0.6), plus the team
                   leaders whose site scope includes the warehouse (role supervisor): [{emp_no, display_name, hr_user_id,
                   role}] sorted by emp_no. display_name follows the HR setting wms_roster_name_policy: short (default,
                   「Ahmed K.」) or emp_no. Nothing else about the person.
· hr_jobs        — (phase 2, contract R2; 4.5) ONLY for a warehouse in WMS mode labour or hub (any other mode: the key is
                   absent, so after a mode change the WMS leaves its tasks alone): the open jobs HR created there (never
                   the ones this WMS pushed: source wms or external_ref wms:…): [{ref: hr:{job_no}, job_no, title,
                   status, work_package_code, operation_code, emp_nos, due_at}]. No customer of the client.

Data rule (wms/EU_CROSS_BORDER_OPERATING_MODEL.md, design 四; docs/HR与WMS仓库打通方案.md 2.6): nothing personal beyond
emp_no and skill levels — plus, only while the roster is switched on, the roster's short display name (or only the
emp_no, by the setting) and HR user id —; never addresses, documents, pay or health, no SKUs, no prices. `version` is a
SHA-256 over the content (not the generation time): unchanged data → same version, so the WMS sends If-None-Match and
gets 304. The content includes the business day, so validity is re-evaluated daily; switching the roster on or off, a
change of the roster or of the name setting changes the version."""
from __future__ import annotations

import hashlib
import html
import json
import re
from datetime import date, datetime, timedelta
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import func, or_, select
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
# SOP steps sent to the WMS (C2): limits keep one snapshot small enough for the PDA
SOP_SUMMARY_CHARS = 1500
SOP_MAX_STEPS = 60
SOP_MAX_ITEMS = 30          # checks / evidence per step
SOP_TEXT_CHARS = 4000       # one step's how-to
SOP_ITEM_CHARS = 300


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


# ── SOP steps (contract C2) ──────────────────────────────────────────────────

_TAG = re.compile(r"<[^>]+>")
_ITEM_SPLIT = re.compile(r"[\r\n；;]+")


def _plain(text: Optional[str]) -> str:
    """Text without HTML tags and with runs of blank space collapsed (line breaks kept)."""
    s = html.unescape(_TAG.sub(" ", str(text or "")))
    lines = [" ".join(line.split()) for line in s.splitlines()]
    return "\n".join(line for line in lines if line).strip()


def _items(value) -> list[str]:
    """A step's checks / evidence as a list of short strings: a list as it is, a text split at line breaks and
    semicolons; bullet marks removed."""
    raw = value if isinstance(value, list) else _ITEM_SPLIT.split(str(value or ""))
    out = []
    for item in raw:
        s = _plain(item if isinstance(item, str) else str(item or "")).lstrip("-•·*· ").strip()
        if s:
            out.append(s[:SOP_ITEM_CHARS])
    return out[:SOP_MAX_ITEMS]


def sop_steps(content: Optional[str], description: Optional[str] = None) -> tuple[list[dict], str]:
    """(steps, summary) of a revision's text. shenyisop-v1 ({format, intro, steps: [{key, title, instruction, check,
    evidence}]}, frontend/src/pages/Sop.jsx; 'how' / 'checks' / lists are read too) → one entry per step, summary =
    the intro. Anything else (plain text, Markdown, HTML) → no steps, summary = the first 1500 characters as plain text.
    Flowchart, audience and images are not sent."""
    body = None
    try:
        parsed = json.loads(content or "")
        if isinstance(parsed, dict) and parsed.get("format") == "shenyisop-v1":
            body = parsed
    except (TypeError, ValueError):
        pass
    if body is None:
        return [], (_plain(content) or _plain(description))[:SOP_SUMMARY_CHARS]
    steps = []
    for i, step in enumerate(s for s in (body.get("steps") or []) if isinstance(s, dict)):
        if len(steps) >= SOP_MAX_STEPS:
            break
        steps.append({"key": str(step.get("key") or f"step-{i + 1}")[:60],
                      "title": _plain(step.get("title"))[:200],
                      "how": _plain(step.get("how") if step.get("how") is not None else step.get("instruction"))[:SOP_TEXT_CHARS],
                      "checks": _items(step.get("checks") if step.get("checks") is not None else step.get("check")),
                      "evidence": _items(step.get("evidence"))})
    return steps, (_plain(body.get("intro")) or _plain(description))[:SOP_SUMMARY_CHARS]


def _used_operation_type_ids(db: Session, inst: WmsInstance, code: str, day: date, packages: list[WorkPackage]) -> set[int]:
    """Operation types in use at the warehouse: in a sent mapping, a price of a sent package, a skill requirement of a
    sent package, or an open job (cheap lookups: the WMS pulls every minute)."""
    from backend.models.domain import WorkPackageRate

    pkg_ids = [p.id for p in packages] or [-1]
    ids: set[int] = set()
    codes: set[str] = set()
    for op_id, op_code, pkg in db.execute(select(WmsOrderMapping.operation_type_id, WmsOrderMapping.operation_code, WorkPackage)
                                          .join(WorkPackage, WorkPackage.id == WmsOrderMapping.work_package_id)
                                          .where(WmsOrderMapping.instance_id == inst.id, WmsOrderMapping.active.is_(True))).all():
        if package_sendable(pkg, code, day) is None:
            if op_id:
                ids.add(op_id)
            elif op_code:
                codes.add(op_code.strip().upper())
    codes |= {c.strip().upper() for c in db.scalars(select(WorkPackageRate.operation_code).where(
        WorkPackageRate.work_package_id.in_(pkg_ids), WorkPackageRate.status == "active",
        WorkPackageRate.operation_code.is_not(None))).all() if c and c.strip()}
    ids |= set(db.scalars(select(SkillRequirement.operation_type_id).where(
        SkillRequirement.operation_type_id.is_not(None), SkillRequirement.work_package_id.in_(pkg_ids))).all())
    ids |= {i for i in db.scalars(select(WorkJob.operation_type_id).where(
        WorkJob.warehouse_code == code, WorkJob.status.in_(OPEN_JOB_STATUSES), WorkJob.operation_type_id.is_not(None))).all()}
    if codes:
        ids |= set(db.scalars(select(OperationType.id).where(func.upper(OperationType.code).in_(codes))).all())
    return {i for i in ids if i}


def sop_revision_entry(rev) -> dict:
    """One revision as the WMS gets it: identity, hash and the parsed steps — never the publisher, files, images or
    acknowledgements."""
    steps, summary = sop_steps(rev.content, rev.description)
    return {"id": rev.id, "sop_code": rev.sop_code, "revision_no": rev.revision_no, "version_label": rev.version_label,
            "title": rev.title, "sha256": rev.content_sha256, "change_class": rev.change_class,
            "steps": steps, "summary": summary}


def _sop_revisions(db: Session, inst: WmsInstance, code: str, day: date, packages: list[WorkPackage]) -> list[dict]:
    """C2: the current revision of every active SOP bound to a sent package (alone, or together with an operation type),
    or to an operation type used here (without a package), once per SOP, by SOP code."""
    from backend.models.personnel import SopDocument
    from backend.models.qualification import SopBinding
    from backend.services.sop_revisions import current_revision

    pkg_ids = {p.id for p in packages}
    op_ids = _used_operation_type_ids(db, inst, code, day, packages)
    sop_ids: set[int] = set()
    for b in db.scalars(select(SopBinding).join(SopDocument, SopDocument.id == SopBinding.sop_id)
                        .where(SopDocument.is_active.is_(True))).all():
        if b.work_package_id is not None:
            if b.work_package_id in pkg_ids:
                sop_ids.add(b.sop_id)
        elif b.operation_type_id in op_ids:
            sop_ids.add(b.sop_id)
    out = []
    for sop_id in sorted(sop_ids):
        rev = current_revision(db, sop_id)
        if rev is not None:
            out.append(sop_revision_entry(rev))
    return sorted(out, key=lambda r: (r["sop_code"], r["id"]))


# ── people: the roster (phase 2, contract R1) ────────────────────────────────

ROSTER_NAME_POLICY_KEY = "wms_roster_name_policy"      # SystemSetting key (JSON string), also in settings_store.DEFAULTS
ROSTER_NAME_POLICIES = {"short": "名 + 姓的首字母（如「Ahmed K.」）", "emp_no": "只带工号"}
ROSTER_NAME_POLICY_DEFAULT = "short"
SHORT_NAME_CHARS = 40
_CJK = re.compile(r"[㐀-䶿一-鿿豈-﫿]")


def roster_name_policy(db: Session) -> str:
    """The HR setting wms_roster_name_policy, read from the database on every call (the WMS pulls every minute; a
    process-local cache would let two HR workers send two different names). Anything unknown → short."""
    from backend.models.system_setting import SystemSetting
    row = db.get(SystemSetting, ROSTER_NAME_POLICY_KEY)
    value = None
    if row is not None and row.value:
        try:
            value = json.loads(row.value)
        except (TypeError, ValueError):
            value = row.value.strip()
    return value if value in ROSTER_NAME_POLICIES else ROSTER_NAME_POLICY_DEFAULT


ROSTER_ENABLED_KEY = "wms_roster_enabled"              # SystemSetting key (JSON bool), in settings_store.DEFAULTS (False)
ROSTER_CONFIRMATION_KEY = "wms_roster_confirmation"    # SystemSetting key (JSON): the confirmations of the last switch-on
ROSTER_CONFIRMATIONS = {"vvt_updated": "处理活动记录（VVT）已写进这条人员名单数据流",
                        "employees_informed": "员工已被告知（工号和短名会下发到客户仓 WMS）"}


def _setting_json(db: Session, key: str):
    from backend.models.system_setting import SystemSetting
    row = db.get(SystemSetting, key)
    if row is None or not row.value:
        return None, row
    try:
        return json.loads(row.value), row
    except (TypeError, ValueError):
        return None, row


def roster_enabled(db: Session) -> bool:
    """The HR setting wms_roster_enabled (docs 6.6 / 6.7: the roster data flow is off until an admin confirms the record
    of processing activities and the employees' information), read from the database on every call (two HR workers must
    never send different snapshots). Only a stored JSON true is on; anything else, or no row → off."""
    value, _ = _setting_json(db, ROSTER_ENABLED_KEY)
    return value is True


def roster_sync_state(db: Session) -> dict:
    """For the UI: is the roster sent, who switched it last and when, and who confirmed what for the switch-on."""
    enabled = roster_enabled(db)
    _, row = _setting_json(db, ROSTER_ENABLED_KEY)
    confirmation, _ = _setting_json(db, ROSTER_CONFIRMATION_KEY)
    confirmation = confirmation if isinstance(confirmation, dict) else {}
    return {"enabled": enabled, "default": False,
            "changed_by": row.updated_by if row is not None else None,
            "changed_at": row.updated_at.isoformat() + "Z" if row is not None and row.updated_at else None,
            "confirmed_by": confirmation.get("confirmed_by"), "confirmed_at": confirmation.get("confirmed_at"),
            "confirmations": {k: confirmation.get(k) is True for k in ROSTER_CONFIRMATIONS},
            "required_confirmations": [{"code": k, "label": v} for k, v in ROSTER_CONFIRMATIONS.items()],
            "note": ("已打开：WMS 每轮同步（约 1 分钟）按名单建号、停号；名单只带工号和短名（或只带工号）。" if enabled else
                     "没打开：下发给 WMS 的快照里没有人员名单，WMS 照阶段 1 的做法在单点登录时建号。打开前请确认处理活动记录已更新、员工已告知。")}


def short_name(full_name: Optional[str]) -> str:
    """First name + the first letter of the surname + '.': 「Ahmed Ali Khan」 → 「Ahmed K.」, 「Khan, Ahmed」 → 「Ahmed K.」,
    「王小明」 → 「小明 王.」. A single name without a surname stays as it is (it is all HR has)."""
    raw = " ".join(str(full_name or "").split())
    if not raw:
        return ""
    if "," in raw:
        surname, _, given = raw.partition(",")
        first, last = (given.split() or [""])[0], (surname.split() or [""])[-1]
    else:
        parts = raw.split(" ")
        if len(parts) > 1:
            first, last = parts[0], parts[-1]
        elif _CJK.match(raw) and len(raw) >= 2:
            first, last = raw[1:], raw[0]          # Chinese order: surname first
        else:
            return raw[:SHORT_NAME_CHARS]
    if not first:
        return f"{last[:1].upper()}." if last else ""
    return (f"{first} {last[:1].upper()}." if last else first)[:SHORT_NAME_CHARS]


def roster_display_name(employee: Employee, policy: str) -> str:
    """The name the WMS shows for this person (roster and single sign-on use the same one)."""
    if policy == "emp_no":
        return employee.emp_no
    return short_name(employee.name) or employee.emp_no


def sso_account_ref(user) -> str:
    """How an HR account without an employee record is named in a WMS: hr{user id} — never the HR login name."""
    return f"hr{user.id}"


def sso_display_name(db: Session, user, employee: Optional[Employee]) -> str:
    """The `name` HR signs into a WMS sign-on token (docs 2.6: by the same setting as the roster, so the WMS account's
    name does not flip between the roster's and the full HR name). short_name applies to a person's name only
    (Employee.name). An account without an employee record: a 「First Last」 display name (a manager's own name) is
    shortened the same way; a single token such as 「系统管理员」 stays as it is; hr{id} under the emp_no setting (or when
    it has no display name)."""
    policy = roster_name_policy(db)
    if employee is not None:
        return roster_display_name(employee, policy)
    if policy == "emp_no":
        return sso_account_ref(user)
    shown = " ".join(str(user.display_name or "").split())
    if len(shown.split(" ")) >= 2:
        # a person's 「First Last」 name on an office account (manager, director): shortened like a worker's
        return short_name(shown)[:SHORT_NAME_CHARS]
    return shown[:SHORT_NAME_CHARS] or sso_account_ref(user)  # one token, e.g. 「系统管理员」: not a person's name, as it is


def _roster(db: Session, code: str, emp_nos, policy: str) -> list[dict]:
    """[{emp_no, display_name, hr_user_id, role}] sorted by emp_no: the people of the qualification snapshot (same rule:
    services/sites.sites_on or a placement on the site's packages — who is on the site is decided there, 0.6) as worker,
    and the team leaders whose site scope includes the warehouse (site_warehouse_codes, the rule of single
    sign-on) as supervisor. hr_user_id only for an active HR account. Only active employee records."""
    from backend.models.user import User
    from backend.services.access import site_warehouse_codes
    emp_nos = sorted({e for e in emp_nos if e})
    workers = list(db.scalars(select(Employee).where(Employee.emp_no.in_(emp_nos), Employee.status == "active")).all()) if emp_nos else []
    lead_ids = []
    for lead in db.scalars(select(User).where(User.role == "team_leader", User.is_active.is_(True)).order_by(User.id)).all():
        sites = site_warehouse_codes(db, lead)
        if sites is None or code in {s.strip().upper() for s in sites}:
            lead_ids.append(lead.id)
    leads = list(db.scalars(select(Employee).where(Employee.user_id.in_(lead_ids), Employee.status == "active")).all()) if lead_ids else []
    account_ids = {e.user_id for e in workers + leads if e.user_id}
    active_accounts = set(db.scalars(select(User.id).where(User.id.in_(account_ids), User.is_active.is_(True))).all()) if account_ids else set()
    entries: dict[str, dict] = {}
    for employee, role in [(e, "worker") for e in workers] + [(e, "supervisor") for e in leads]:
        entries[employee.emp_no] = {"emp_no": employee.emp_no, "display_name": roster_display_name(employee, policy),
                                    "hr_user_id": employee.user_id if employee.user_id in active_accounts else None, "role": role}
    return [entries[k] for k in sorted(entries)]


# ── HR jobs → WMS tasks (phase 2, contract R2; only labour / hub) ───────────

HR_JOB_MODES = ("labour", "hub")
HR_REF_PREFIX = "hr:"


def hr_job_ref(job_no: str) -> str:
    return f"{HR_REF_PREFIX}{job_no}"


def from_wms(job: WorkJob) -> bool:
    """A job a WMS pushed (it already exists there): never sent back as an HR job."""
    return job.source == "wms" or (job.external_ref or "").startswith("wms:")


def warehouse_wms_mode(db: Session, code: str, inst: Optional[WmsInstance] = None) -> str:
    """The warehouse's WMS mode (HR master data); an instance whose code has no HR warehouse: the mode last sent."""
    from backend.models.warehouse import Warehouse
    wh = db.scalar(select(Warehouse).where(func.upper(Warehouse.code) == (code or "").strip().upper()))
    return ((wh.wms_mode if wh is not None else (inst.wms_mode if inst is not None else None)) or "none").strip().lower()


def sends_hr_jobs(db: Session, code: str, inst: Optional[WmsInstance] = None) -> bool:
    """R2 / R4: HR's own jobs go to this warehouse's WMS (and may come back with hr: refs) only in mode labour or hub."""
    return warehouse_wms_mode(db, code, inst) in HR_JOB_MODES


def _hr_jobs(db: Session, inst: WmsInstance, code: str) -> list[dict]:
    if not sends_hr_jobs(db, code, inst):
        return []
    jobs = [j for j in db.scalars(select(WorkJob).where(
        WorkJob.warehouse_code == code, WorkJob.status.in_(OPEN_JOB_STATUSES), WorkJob.source != "wms",
        or_(WorkJob.external_ref.is_(None), ~WorkJob.external_ref.like("wms:%"))).order_by(WorkJob.job_no).limit(MAX_DISPATCH_JOBS)).all()
        if not from_wms(j)]
    if not jobs:
        return []
    members: dict[int, set[str]] = {}
    for job_id, emp_no in db.execute(select(WorkJobMember.job_id, Employee.emp_no).join(Employee, Employee.id == WorkJobMember.employee_id)
                                     .where(WorkJobMember.job_id.in_([j.id for j in jobs]))).all():
        if emp_no:
            members.setdefault(job_id, set()).add(emp_no)
    packages = {p.id: p.package_no for p in db.scalars(select(WorkPackage).where(
        WorkPackage.id.in_({j.work_package_id for j in jobs if j.work_package_id} or {-1}))).all()}
    operations = {o.id: o.code for o in db.scalars(select(OperationType).where(
        OperationType.id.in_({j.operation_type_id for j in jobs if j.operation_type_id} or {-1}))).all()}
    return [{"ref": hr_job_ref(j.job_no), "job_no": j.job_no, "title": j.title, "status": j.status,
             "work_package_code": packages.get(j.work_package_id), "operation_code": operations.get(j.operation_type_id),
             "emp_nos": sorted(members.get(j.id, set())), "due_at": j.due_at.isoformat() + "Z" if j.due_at else None}
            for j in jobs]


# ── the snapshot ─────────────────────────────────────────────────────────────

def snapshot_version(content: dict) -> str:
    raw = json.dumps(content, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def build_snapshot(db: Session, inst: WmsInstance, day: Optional[date] = None) -> dict:
    """{version, generated_at, schema, warehouse_code, day, work_packages, mappings, qualifications, dispatch, skill_names,
    sop_revisions, wms_mode[, roster][, hr_jobs]}. roster only while wms_roster_enabled is on; hr_jobs only in mode labour / hub —
    otherwise the key is absent (not an empty list: the WMS would act on an empty one). The version is a hash over all
    of it, so a new SOP revision, the roster switch, a change of the roster or of the name setting gives a new version."""
    from backend.services.qualification import snapshot_for_warehouse
    day = day or _today()
    code = (inst.warehouse_code or "").strip().upper()
    packages = _packages(db, code, day)
    qualifications = snapshot_for_warehouse(db, code, day)
    content = {"schema": SCHEMA, "warehouse_code": code, "day": day.isoformat(),
               "work_packages": [package_entry(db, p) for p in packages],
               "mappings": _mappings(db, inst, day),
               "qualifications": qualifications,
               "dispatch": _dispatch(db, code),
               "skill_names": {s.code: s.name for s in db.scalars(select(Skill).where(Skill.is_active.is_(True)).order_by(Skill.code)).all()},
               "sop_revisions": _sop_revisions(db, inst, code, day, packages),
               # 0.10 (docs/实施总计划_打卡人员与WMS.md): the warehouse's mode, so a WMS warehouse with an empty mode (set up
               # by hand before modes existed) runs as HR says (tenant_mode) instead of as a seller-billing stock warehouse
               "wms_mode": warehouse_wms_mode(db, code, inst)}
    if roster_enabled(db):                                 # 6.6: no roster data flow before the switch-on
        content["roster"] = _roster(db, code, qualifications.keys(), roster_name_policy(db))
    if sends_hr_jobs(db, code, inst):                      # absent in other modes: the WMS then leaves its tasks alone
        content["hr_jobs"] = _hr_jobs(db, inst, code)
    return {"version": snapshot_version(content), "generated_at": datetime.utcnow().replace(microsecond=0).isoformat() + "Z", **content}


def summary(snap: dict) -> dict:
    return {"version": snap["version"], "day": snap["day"], "work_packages": len(snap["work_packages"]),
            "mappings": len(snap["mappings"]), "employees": len(snap["qualifications"]),
            "dispatch_jobs": len(snap["dispatch"]), "sop_revisions": len(snap.get("sop_revisions") or []),
            "roster": len(snap.get("roster") or []), "supervisors": sum(1 for r in snap.get("roster") or [] if r.get("role") == "supervisor"),
            "roster_sent": "roster" in snap, "hr_jobs": len(snap.get("hr_jobs") or []), "hr_jobs_sent": "hr_jobs" in snap}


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
