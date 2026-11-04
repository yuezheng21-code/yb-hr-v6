"""Qualification gate (P0-4, HR side): skill catalogue, employee assessments, requirements per operation type / work
package, the dispatch check and the snapshot a warehouse's WMS checks at the badge scan.

Rules (docs/WMS作业中枢与仓库方系统对接方案.md 3.5, docs/逆向处理与售后维修专项方案.md 5.1–5.3):
· a job needs every skill required by its operation type and by its work package (the higher minimum level wins);
· an assessment counts on a day when it is active, valid that day, at the required level, and — for a skill that
  requires a certificate — has the certificate / written appointment on file;
· everyone dispatched must have acknowledged the current revision of every SOP bound to the package / operation
  type (minor revisions keep earlier acknowledgements valid; major / safety ones do not) — own account, or a paper
  acknowledgement a team leader recorded;
· an assessment expiring within 30 days does not block: the dispatcher gets a warning and HR one message per
  assessment and expiry date.
The gate is applied in backend/routers/work_jobs.py (create / assign / crew start + record / start incl. self-pick).
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Callable, Iterable, Optional

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from backend.models.employee import Employee
from backend.models.qualification import EmployeeSkill, Skill, SkillRequirement
from backend.services import sop_revisions

EXPIRY_WARN_DAYS = 30

SKILL_FAMILY_LABELS = {"returns": "退货收货与处置", "grading": "分级", "testing": "测试与翻新", "repair": "维修",
                       "data": "数据擦除与保密", "forklift": "叉车", "esd": "ESD", "battery": "锂电池",
                       "electrical": "电气", "safety": "安全指导", "other": "其他"}
LEVEL_LABELS = {0: "L0 没培训", 1: "L1 在训", 2: "L2 合格", 3: "L3 熟练 / 带教 / 放行"}

# Starter catalogue from docs/逆向处理与售后维修专项方案.md 5.1 / 5.2 / 3.3: names and the sources the plan itself names;
# no rule here is a legal opinion (the plan marks what needs confirming). (code, name, name_de, family, max_level,
# requires_certificate, validity_months, legal_note, description)
# Repair depth (owner decision 2026-11, docs/逆向处理默认标准.md 一): module swap only. The skills for component-level
# repair / electronic fault diagnosis are seeded INACTIVE (STARTER_INACTIVE): kept in the catalogue, never deleted, so HR
# can switch them on once a written HWK / IHK statement allows the work.
REPAIR_DEPTH_NOTE = "当前只做换模块维修；元件级维修、焊接、电子故障诊断（R05b）不做，要做须先取得 HWK/IHK 书面定性"
STARTER_CATALOGUE = [
    ("RET_RECEIVE", "退货收货 / 初检", "Retourenannahme / Erstprüfung", "returns", 3, False, None, None,
     "R01 收货、R02 无主件、R03 初检、R04 拍照、R07 换标重包、放隔离位；L2 条件：入职培训、熟悉 SOP"),
    ("RET_GRADING", "外观分级", "Zustandsbewertung", "grading", 3, False, None, None,
     "R03、R06；L2 条件：通过标准样件校准，评级一致率达到客户约定的目标"),
    ("FUNC_TEST", "功能测试", "Funktionstest", "testing", 3, False, None, None,
     "R05a、R07、R08、R11；L2 条件：会用诊断软件、查锁"),
    ("DATA_WIPE", "数据擦除", "Datenlöschung", "data", 3, True, None, "擦除培训 + 保密承诺（方案 5.1 引 Art. 28 Abs. 3 lit. b、Art. 29 DSGVO）",
     "认证擦除；证书 = 擦除培训记录"),
    ("DATA_CONFIDENTIALITY", "数据保密承诺", "Verpflichtung auf Vertraulichkeit", "data", 1, True, None,
     "法定角色：书面承诺（方案 5.1 引 Art. 28 Abs. 3 lit. b、Art. 29 DSGVO）", "签字的保密承诺书"),
    ("REPAIR_MODULE", "换模块维修", "Modultausch", "repair", 3, False, None, "需要 ESD 培训；接市电的设备至少是 EuP，在 EFK 监督下做（方案 5.1）",
     "R09（换模块）；L2 条件：实操评估"),
    ("REPAIR_BOARD", "元件级维修 / 焊接", "Reparatur auf Bauteilebene / Löten", "repair", 3, False, None,
     REPAIR_DEPTH_NOTE, "R05b 电子故障诊断、R09 元件级（焊接、板级）。默认停用（2026-11 决定），代码保留不删"),
    ("IPC_7711", "IPC-7711/7721 返修认证", "IPC-7711/7721 Zertifikat", "repair", 1, True, 24,
     f"{REPAIR_DEPTH_NOTE}；CIS 证书 24 个月有效（方案 5.1）", "只用于元件级返修 / 焊接。默认停用（2026-11 决定），代码保留不删"),
    ("ESD", "ESD 培训", "ESD-Schulung", "esd", 1, True, None, None, "静电防护培训记录"),
    ("SOLDER_FUME", "焊接烟尘安全指导", "Unterweisung Lötrauch", "safety", 1, True, None, f"{REPAIR_DEPTH_NOTE}；TRGS 528（方案 5.1）",
     "只用于焊接工位。默认停用（2026-11 决定），代码保留不删"),
    ("BATTERY", "锂电池处理", "Umgang mit Lithiumbatterien", "battery", 1, True, None, "ADR 1.3 培训，定期复训（方案 5.1 / 5.2；周期需确认）",
     "锂电池判定、隔离、危险品包装"),
    ("FORKLIFT", "叉车驾驶", "Flurförderzeug / Fahrauftrag", "forklift", 1, True, 12, "书面驾驶委托（Fahrauftrag）；每年安全指导（方案 5.2）", None),
    ("EUP", "Elektrotechnisch unterwiesene Person（EuP）", "Elektrotechnisch unterwiesene Person", "electrical", 1, True, 12,
     "法定角色：证书 + 书面任命；电气类每年安全指导（方案 5.1 / 5.2）", None),
    ("EFKFFT", "Elektrofachkraft für festgelegte Tätigkeiten（EFKffT）", "Elektrofachkraft für festgelegte Tätigkeiten", "electrical", 1, True, None,
     "法定角色：书面限定范围（方案 5.1）", None),
    ("EFK", "Elektrofachkraft（EFK）", "Elektrofachkraft", "electrical", 1, True, None, "法定角色：证书 + 书面任命；电气安全测试放行 R10（方案 5.1）", None),
    ("SAFETY_BRIEFING", "安全指导（Unterweisung）", "Sicherheitsunterweisung", "safety", 1, True, 12,
     "方案 3.3 引 § 12 ArbSchG、DGUV Vorschrift 1 § 4（至少每年一次并留书面记录）", "书面签字的安全指导记录"),
    ("DISPOSAL", "处置审批与交接", "Entsorgung / Freigabe", "returns", 3, False, None, "销毁要审批人（方案 5.1）", "R12、R13、R14"),
]
# seeded switched off (module swap only): component-level repair and the two skills only soldering needs (IPC-7711/7721
# rework certificate, solder fume briefing); there is no separate R05b skill
STARTER_INACTIVE = frozenset({"REPAIR_BOARD", "IPC_7711", "SOLDER_FUME"})

# Default skill requirement per returns / repair operation code (方案 5.1 / 5.3, docs/逆向处理默认标准.md): suggestions so the
# per-step gate bites out of the box. Created once per code — only while that operation type has no requirement at all,
# never overwriting or re-creating what HR changed or removed (marker DEFAULT_REQUIREMENTS_KEY). (code, skill, min level)
DEFAULT_REQUIREMENTS: tuple[tuple[str, str, int], ...] = (
    ("RET_GRADE", "RET_GRADING", 2),
    ("REP_TEST", "FUNC_TEST", 2),
    ("BATT", "BATTERY", 1),
)
DEFAULT_REQUIREMENTS_KEY = "qualification.default_requirements_seeded"
DEFAULT_REQUIREMENT_NOTE = "系统建议的默认要求（逆向处理默认标准），HR 可以改或删"


def seed_catalogue(db: Session, actor: str = "系统") -> int:
    """Add the starter skills that are missing (by code). Never changes an existing skill. Returns how many were added."""
    have = set(db.scalars(select(Skill.code)).all())
    added = 0
    for i, (code, name, name_de, family, max_level, cert, months, note, desc) in enumerate(STARTER_CATALOGUE):
        if code in have:
            continue
        db.add(Skill(code=code, name=name, name_de=name_de, family=family, max_level=max_level, requires_certificate=cert,
                     validity_months=months, legal_note=note, description=desc, sort_order=10 * (i + 1), created_by=actor,
                     is_active=code not in STARTER_INACTIVE))
        added += 1
    if added:
        db.flush()
    return added


def seed_default_requirements(db: Session, actor: str = "系统") -> int:
    """Add the DEFAULT_REQUIREMENTS (operation type → skill, min level) once per operation code: only where the operation
    type and the skill exist and the operation type has no requirement yet (for any package or none). A code is marked
    done once handled — created, or skipped because HR already set requirements — so a requirement HR changes or deletes
    is never put back. A code whose operation type or skill is missing is tried again on the next start. Concurrent
    startups: the first one holds the marker row, the other one skips. Returns how many were added. Caller commits."""
    import json
    from sqlalchemy.exc import IntegrityError
    from backend.models.operation import OperationType
    from backend.models.system_setting import SystemSetting

    marker = db.scalar(select(SystemSetting).where(SystemSetting.key == DEFAULT_REQUIREMENTS_KEY).with_for_update())
    if marker is None:
        try:
            with db.begin_nested():
                marker = SystemSetting(key=DEFAULT_REQUIREMENTS_KEY, value="[]", updated_by=actor)
                db.add(marker)
                db.flush()
        except IntegrityError:
            return 0   # another process is seeding right now
    try:
        done = set(json.loads(marker.value or "[]"))
    except (TypeError, ValueError):
        done = set()
    added = 0
    for op_code, skill_code, level in DEFAULT_REQUIREMENTS:
        if op_code in done:
            continue
        op_id = db.scalar(select(OperationType.id).where(OperationType.code == op_code))
        skill = db.scalar(select(Skill).where(Skill.code == skill_code))
        if op_id is None or skill is None:
            continue
        done.add(op_code)
        if db.scalar(select(SkillRequirement.id).where(SkillRequirement.operation_type_id == op_id).limit(1)) is not None:
            continue
        db.add(SkillRequirement(skill_id=skill.id, min_level=min(level, skill.max_level), operation_type_id=op_id,
                                work_package_id=None, notes=DEFAULT_REQUIREMENT_NOTE, created_by=actor))
        added += 1
    marker.value = json.dumps(sorted(done), ensure_ascii=False)
    db.flush()
    return added


def add_months(day: date, months: int) -> date:
    y, m = divmod(day.month - 1 + months, 12)
    year, month = day.year + y, m + 1
    import calendar
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def _today() -> date:
    from backend.services.access import business_date
    return business_date()


def _de(d: Optional[date]) -> str:
    return d.strftime("%d.%m.%Y") if d else "—"


# ── requirements and assessments ────────────────────────────────────────────

def requirements_for(db: Session, operation_type_id: Optional[int], work_package_id: Optional[int]) -> list[dict]:
    """Skills a job needs: the union of its operation type's and its work package's requirements (active skills only),
    the higher minimum level winning. [{skill, min_level, sources: ['operation_type' | 'work_package']}]"""
    conds = []
    if operation_type_id:
        conds.append(SkillRequirement.operation_type_id == operation_type_id)
    if work_package_id:
        conds.append(SkillRequirement.work_package_id == work_package_id)
    if not conds:
        return []
    merged: dict[int, dict] = {}
    for req, skill in db.execute(select(SkillRequirement, Skill).join(Skill, Skill.id == SkillRequirement.skill_id)
                                 .where(or_(*conds), Skill.is_active == True)  # noqa: E712
                                 .order_by(Skill.sort_order, Skill.id)).all():
        # a requirement with both set applies only where both match
        if req.operation_type_id and req.operation_type_id != operation_type_id:
            continue
        if req.work_package_id and req.work_package_id != work_package_id:
            continue
        item = merged.setdefault(skill.id, {"skill": skill, "min_level": 0, "sources": []})
        item["min_level"] = max(item["min_level"], min(req.min_level, skill.max_level))
        item["sources"].append("work_package" if req.work_package_id else "operation_type")
    return list(merged.values())


def current_assessment(db: Session, employee_id: int, skill_id: int) -> Optional[EmployeeSkill]:
    return db.scalar(select(EmployeeSkill).where(EmployeeSkill.employee_id == employee_id, EmployeeSkill.skill_id == skill_id,
                                                 EmployeeSkill.status == "active")
                     .order_by(EmployeeSkill.valid_from.desc(), EmployeeSkill.id.desc()).limit(1))


def assessment_state(es: Optional[EmployeeSkill], skill: Skill, day: date) -> str:
    """missing / not_yet_valid / expired / no_certificate / valid (the level is compared separately)."""
    if es is None or es.status != "active":
        return "missing"
    if es.valid_from and es.valid_from > day:
        return "not_yet_valid"
    if es.valid_until and es.valid_until < day:
        return "expired"
    if skill.requires_certificate and not es.evidence_file_id:
        return "no_certificate"
    return "valid"


def _who(e: Employee) -> str:
    return f"{e.name}（{e.emp_no}）"


def check_qualified(db: Session, employees: Iterable, operation_type_id: Optional[int], work_package_id: Optional[int],
                    day: Optional[date] = None, warnings: Optional[list] = None) -> list[dict]:
    """Problems that block dispatching these people to a job of this operation type / work package on `day`:
    missing skill, level too low, not yet valid, expired, certificate missing, bound SOP revision not acknowledged.
    Each problem: {employee_id, emp_no, name, kind, message (Chinese: who, which skill / SOP, why), skill_code,
    skill_name, required_level, level, valid_until, sop_id, sop_code, revision_id, revision_no}. Pass a list as
    `warnings` to collect the non-blocking 30-day expiry warnings ({kind: 'expiring', employee_skill_id, days_left, …})."""
    day = day or _today()
    people = [e if isinstance(e, Employee) else db.get(Employee, int(e)) for e in employees]
    people = [e for e in people if e is not None]
    if not people:
        return []
    needs = requirements_for(db, operation_type_id, work_package_id)
    revisions = sop_revisions.current_revisions_for(db, work_package_id, operation_type_id)
    problems: list[dict] = []
    for e in people:
        base = {"employee_id": e.id, "emp_no": e.emp_no, "name": e.name}
        for need in needs:
            skill, min_level = need["skill"], need["min_level"]
            es = current_assessment(db, e.id, skill.id)
            state = assessment_state(es, skill, day)
            info = {**base, "skill_code": skill.code, "skill_name": skill.name, "required_level": min_level,
                    "level": es.level if es else None, "valid_until": es.valid_until.isoformat() if es and es.valid_until else None}
            if state == "missing":
                problems.append({**info, "kind": "missing_skill",
                                 "message": f"{_who(e)}没有「{skill.name}」的有效评定，这个作业要求至少 L{min_level}"})
            elif state == "not_yet_valid":
                problems.append({**info, "kind": "not_yet_valid",
                                 "message": f"{_who(e)}的「{skill.name}」从 {_de(es.valid_from)} 才生效"})
            elif state == "expired":
                problems.append({**info, "kind": "expired",
                                 "message": f"{_who(e)}的「{skill.name}」已于 {_de(es.valid_until)} 到期，请先复训 / 复评"})
            elif state == "no_certificate":
                problems.append({**info, "kind": "no_certificate",
                                 "message": f"{_who(e)}的「{skill.name}」需要证书或书面任命，还没有上传证书文件"})
            elif es.level < min_level:
                problems.append({**info, "kind": "level_too_low",
                                 "message": f"{_who(e)}的「{skill.name}」是 L{es.level}，这个作业要求至少 L{min_level}"})
            elif warnings is not None and es.valid_until and (es.valid_until - day).days <= EXPIRY_WARN_DAYS:
                left = (es.valid_until - day).days
                warnings.append({**info, "kind": "expiring", "employee_skill_id": es.id, "days_left": left,
                                 "message": f"{_who(e)}的「{skill.name}」将于 {_de(es.valid_until)} 到期（还有 {left} 天），请安排复训"})
        for rev in revisions:
            if sop_revisions.has_acknowledged(db, rev.sop_id, e):
                continue
            baseline = sop_revisions.ack_baseline(db, rev.sop_id)
            how = "请本人在「SOP」里阅读并确认" if e.user_id else "没有系统账号：请组长在「SOP › 确认记录」录入纸面签字"
            problems.append({**base, "kind": "sop_not_acknowledged", "sop_id": rev.sop_id, "sop_code": rev.sop_code,
                             "revision_id": rev.id, "revision_no": rev.revision_no,
                             "required_revision_no": baseline.revision_no if baseline else rev.revision_no,
                             "message": f"{_who(e)}还没有确认 SOP「{rev.title}」第 {rev.revision_no} 版（{rev.sop_code}）：{how}"})
    return problems


def require_qualified(db: Session, employees: Iterable, operation_type_id: Optional[int], work_package_id: Optional[int],
                      day: Optional[date] = None, notify: bool = True) -> list[dict]:
    """check_qualified as a hard gate: 422 {message, problems} when anything blocks; else the expiry warnings (HR is
    told once per assessment and expiry date when notify)."""
    warnings: list[dict] = []
    problems = check_qualified(db, employees, operation_type_id, work_package_id, day, warnings)
    if problems:
        raise HTTPException(422, {"message": "资质检查未通过，不能派工：" + "；".join(p["message"] for p in problems),
                                  "problems": problems})
    if notify and warnings:
        notify_expiring(db, warnings)
    return warnings


def notify_expiring(db: Session, warnings: list[dict]) -> int:
    """One SystemMessage to HR per assessment and expiry date (EmployeeSkill.expiry_notified_until). Returns how many."""
    from backend.models.message import SystemMessage
    sent = 0
    for w in warnings:
        es = db.get(EmployeeSkill, w.get("employee_skill_id")) if w.get("employee_skill_id") else None
        if es is None or es.valid_until is None or es.expiry_notified_until == es.valid_until:
            continue
        db.add(SystemMessage(sender="system", sender_display="资质检查", recipient_role="hr",
                             subject=f"资质即将到期：{w.get('name')} · {w.get('skill_name')}"[:200],
                             body=f"{w.get('message')}\n到「技能与资质」安排复训 / 复评，并更新有效期和证书。到期后派工会被系统拦截。",
                             msg_type="alert", priority="normal"))
        es.expiry_notified_until = es.valid_until
        sent += 1
    if sent:
        db.flush()
    return sent


def expiring(db: Session, day: Optional[date] = None, days: int = EXPIRY_WARN_DAYS, employee_ids: Optional[set[int]] = None,
             include_expired_days: int = 90) -> list[dict]:
    """Active assessments expiring within `days` (and those expired in the last include_expired_days)."""
    day = day or _today()
    stmt = (select(EmployeeSkill, Skill, Employee).join(Skill, Skill.id == EmployeeSkill.skill_id)
            .join(Employee, Employee.id == EmployeeSkill.employee_id)
            .where(EmployeeSkill.status == "active", EmployeeSkill.valid_until.is_not(None),
                   EmployeeSkill.valid_until <= day + timedelta(days=days),
                   EmployeeSkill.valid_until >= day - timedelta(days=include_expired_days), Employee.status == "active")
            .order_by(EmployeeSkill.valid_until, Employee.name))
    out = []
    for es, skill, e in db.execute(stmt).all():
        if employee_ids is not None and e.id not in employee_ids:
            continue
        newer = current_assessment(db, e.id, skill.id)
        if newer is not None and newer.id != es.id:
            continue  # a newer active assessment replaces this one
        left = (es.valid_until - day).days
        out.append({"employee_skill_id": es.id, "employee_id": e.id, "emp_no": e.emp_no, "name": e.name,
                    "skill_id": skill.id, "skill_code": skill.code, "skill_name": skill.name, "level": es.level,
                    "valid_until": es.valid_until.isoformat(), "days_left": left, "expired": left < 0,
                    "notified": es.expiry_notified_until == es.valid_until})
    return out


def notify_all_expiring(db: Session, day: Optional[date] = None) -> int:
    """HR messages for every assessment expiring within 30 days that was not notified yet (idempotent)."""
    rows = [r for r in expiring(db, day, include_expired_days=0) if not r["expired"]]
    return notify_expiring(db, [{**r, "message": f"{r['name']}（{r['emp_no']}）的「{r['skill_name']}」将于 "
                                                 f"{_de(date.fromisoformat(r['valid_until']))} 到期（还有 {r['days_left']} 天），请安排复训"}
                                for r in rows])


# ── snapshot for a warehouse's WMS (served by the downlink) ─────────────────

def snapshot_for_warehouse(db: Session, warehouse_code: str, day: Optional[date] = None) -> dict:
    """{emp_no: {skills: {code: level}, valid_until, allowed_packages: [package_no…], delivery_models: [...],
    skills_valid_until: {code: iso date | None}}} for everyone who may work at this warehouse today — services/sites.sites_on
    (0.6 step 3, K1: with the switch 「只凭驻场进场」 off home / secondary warehouse or a placement there, as before; with it
    on only a placement, or a secondary warehouse at a site without an AÜG package) — or who has a planned / active
    placement on one of its active / paused packages. Only assessments valid today (certificate on file where required) are listed;
    valid_until is the earliest expiry among them (None = none expires). allowed_packages are the active / paused
    work packages at this warehouse the person is placed on today (WorkAssignment planned / active); delivery_models
    the packages' delivery models (aueg / werkvertrag / dienstvertrag). No names, no certificate files (data rule)."""
    from backend.models.domain import WorkAssignment, WorkPackage
    from backend.services.sites import sites_on
    day = day or _today()
    code = (warehouse_code or "").strip().upper()
    placements: dict[int, list[WorkPackage]] = {}
    for wa, pkg in db.execute(select(WorkAssignment, WorkPackage).join(WorkPackage, WorkPackage.id == WorkAssignment.work_package_id)
                              .where(WorkAssignment.status.in_(("planned", "active")), WorkAssignment.effective_from <= day,
                                     or_(WorkAssignment.effective_until.is_(None), WorkAssignment.effective_until >= day))).all():
        if (pkg.warehouse_code or "").strip().upper() == code and pkg.status in ("active", "paused"):
            placements.setdefault(wa.employee_id, []).append(pkg)
    out: dict[str, dict] = {}
    for e in db.scalars(select(Employee).where(Employee.status == "active").order_by(Employee.emp_no)).all():
        if e.id not in placements and code not in sites_on(db, e, day):
            continue
        skills, until = {}, {}
        for es, skill in db.execute(select(EmployeeSkill, Skill).join(Skill, Skill.id == EmployeeSkill.skill_id)
                                    .where(EmployeeSkill.employee_id == e.id, EmployeeSkill.status == "active",
                                           Skill.is_active == True)  # noqa: E712
                                    .order_by(EmployeeSkill.valid_from, EmployeeSkill.id)).all():
            if assessment_state(es, skill, day) != "valid":
                continue
            skills[skill.code] = es.level      # ordered by valid_from: the latest assessment wins
            until[skill.code] = es.valid_until.isoformat() if es.valid_until else None
        dated = [d for d in until.values() if d]
        pkgs = sorted(placements.get(e.id, []), key=lambda p: p.package_no)
        out[e.emp_no] = {"skills": skills, "valid_until": min(dated) if dated else None,
                         "allowed_packages": [p.package_no for p in pkgs],
                         "delivery_models": sorted({p.delivery_model for p in pkgs}),
                         "skills_valid_until": until}
    return out


# ── change listeners (the downlink pushes a fresh snapshot) ─────────────────

QUALIFICATION_LISTENERS: list[Callable[[Session, set[int]], None]] = []


def on_qualification_change(fn: Callable[[Session, set[int]], None]) -> Callable[[Session, set[int]], None]:
    """Register fn(db, employee_ids), called after an assessment / requirement / SOP acknowledgement changed and was
    committed. A failing listener never fails the HR request."""
    if fn not in QUALIFICATION_LISTENERS:
        QUALIFICATION_LISTENERS.append(fn)
    return fn


def qualification_changed(db: Session, employee_ids: Iterable[int]) -> None:
    ids = {int(i) for i in employee_ids if i}
    for fn in list(QUALIFICATION_LISTENERS):
        try:
            fn(db, ids)
        except Exception as exc:  # noqa: BLE001
            print(f"⚠ qualification listener {getattr(fn, '__name__', fn)} failed: {type(exc).__name__}: {exc}")
