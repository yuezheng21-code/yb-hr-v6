"""Jobs pushed by our WMS (P0-3, docs/WMS作业中枢与仓库方系统对接方案.md 3.3–3.5 / 七 P0): the work package by its code,
the operation type by its code and the SOP revision frozen on the job — so the dispatch gate (skills, certificates,
SOP acknowledgement) applies to these jobs exactly as to jobs created in HR.

Data rule (wms/EU_CROSS_BORDER_OPERATING_MODEL.md): the payload only carries work-package / operation codes, quantities
and the SOP reference — never SKUs, serial numbers or end-customer data; nothing here stores more.

Everything the source sends that HR cannot take over is not guessed: the job stays unlinked (package) or keeps the
reference only (SOP), and a Chinese note says why (WorkJob.ingest_note, the ingest response)."""
from __future__ import annotations

import json
from datetime import date
from typing import Any, Iterable, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.models.operation import OperationType
from backend.models.work_job import WorkJob

PACKAGE_STATES = ("active", "paused")   # a draft counts for no SLA month; a finished one takes no new jobs
DELIVERY_MODEL_LABELS = {"aueg": "派遣（AÜG）", "werkvertrag": "承揽（Werkvertrag）", "dienstvertrag": "服务合同（Dienstvertrag）"}
# package work under a contract for work / services: run only by the people placed on the package (no leased workers)
PACKAGE_MODELS = ("werkvertrag", "dienstvertrag")
# Fail closed: a job the source sends as package work (a package code, or a Werkvertrag / Dienstvertrag model) that HR
# cannot link would be self-pick work without the placement check (AÜG separation). It goes out through the site manager
# only until 更正 links the package. WorkJob.held_self_pick marks the jobs HR holds back so and keeps the source's own
# self_pick (a later push keeps them held, 更正 gives the source's value back); the note only tells the site manager why
# (always the first note). Without a package nobody's placement can be checked, so nobody is assigned to a held job or
# starts it (also people put on it before) until 更正 links the package (HELD_REFUSAL, routers.work_jobs._refuse_held).
# The note keeps its first words: the backfill of databases from before held_self_pick looks for them.
DISPATCH_ONLY_NOTE = ("任务没有挂上工作包：只能由驻仓经理分配，先在「现场派工 › 更正」挂上工作包才能派工、开工"
                      "（员工不能自己接，挂上后派驻在这个工作包的人才可以自己接）")   # no "；": notes are joined by it
HELD_REFUSAL = "这个任务是工作包作业（承揽/服务合同），先在「现场派工 › 更正」挂上工作包再派工"
# notes that are about the package link: dropped when the link changes by hand (更正); the dispatcher-only note by its
# first words, so a note stored with an earlier wording goes too
PACKAGE_NOTE_PREFIXES = ("工作包 ", "WMS 映射的合同模式", "WMS 要求 ", "任务没有挂上工作包：")


def _int(v: Any) -> Optional[int]:
    try:
        return int(str(v).strip()) if v not in (None, "") and not isinstance(v, bool) else None
    except (TypeError, ValueError):
        return None


def sop_ref_in(raw: Any) -> Optional[dict]:
    """The source's SOP reference, normalised to {id, code, no, sha256} (WMS work orders send {id, sop_code, version,
    hash}; HR's own shape is {revision_id, sop_code, revision_no, content_sha256}). None when nothing usable was sent."""
    if not isinstance(raw, dict):
        return None
    ref = {"id": _int(raw.get("id", raw.get("revision_id"))),
           "code": str(raw.get("code") or raw.get("sop_code") or "").strip()[:40] or None,
           "no": _int(raw.get("no", raw.get("revision_no", raw.get("version")))),
           "sha256": str(raw.get("sha256") or raw.get("content_sha256") or raw.get("hash") or "").strip().lower()[:64] or None}
    return ref if any(ref.values()) else None


def skills_in(raw: Any) -> list[dict]:
    """[{code, min_level}] from the source's required skills; malformed entries are dropped."""
    out = []
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, str):
            item = {"code": item}
        if not isinstance(item, dict):
            continue
        code = str(item.get("code") or item.get("skill_code") or item.get("skill") or "").strip().upper()[:40]
        level = _int(item.get("min_level", item.get("level"))) or 1
        if code:
            out.append({"code": code, "min_level": max(1, min(3, level))})
    return out[:20]


def package_by_code(db: Session, code: str, warehouse: str, day: Optional[date] = None):
    """(WorkPackage | None, note): the package with this number, only when it belongs to the source's warehouse, is
    active or paused and is valid on `day` (default: today, the push day)."""
    from backend.models.domain import WorkPackage
    no = (code or "").strip()
    if not no:
        return None, ""
    package = db.scalar(select(WorkPackage).where(WorkPackage.package_no == no)) or \
        db.scalar(select(WorkPackage).where(func.upper(WorkPackage.package_no) == no.upper()))
    if package is None:
        return None, f"工作包 {no} 在 HR 里没有：任务没有挂工作包，请核对 WMS 的工单映射，或在「现场派工 › 更正」里挂上"
    if (package.warehouse_code or "").strip().upper() != warehouse:
        return None, f"工作包 {no} 属于仓库 {package.warehouse_code}，不是 {warehouse}：没有挂，请核对 WMS 的工单映射"
    if package.status not in PACKAGE_STATES:
        return None, f"工作包 {no} 现在是「{package.status}」：没有挂（只挂进行中或暂停的工作包）"
    if day is None:
        from backend.services.access import business_date
        day = business_date()
    if package.effective_from > day or (package.effective_until is not None and package.effective_until < day):
        until = f"{package.effective_until:%Y-%m-%d}" if package.effective_until else "长期"
        return None, (f"工作包 {no} 在 {day:%Y-%m-%d} 不在有效期内（有效期 {package.effective_from:%Y-%m-%d} 至 {until}）：没有挂，"
                      "请核对 WMS 的工单映射，或在「现场派工 › 更正」里挂上")
    return package, ""


def needs_package(work_package_code: Optional[str], delivery_model: Optional[str]) -> bool:
    """The source sends the job as package work: it names a package, or a Werkvertrag / Dienstvertrag model."""
    return bool((work_package_code or "").strip()) or (delivery_model or "").strip().lower() in PACKAGE_MODELS


def made_dispatch_only(job: WorkJob) -> bool:
    """HR made this (still unlinked) job dispatcher-only at an earlier push because its package could not be linked."""
    return job.held_self_pick is not None


def held_back(job: WorkJob) -> bool:
    """Package work HR holds back until 更正 links its package: nobody is assigned to it or starts it before (no
    placement to check — AÜG separation). A job sent without a package code and with an AÜG model or none was never
    package work: it is never held."""
    return made_dispatch_only(job) and job.work_package_id is None


def unlinked_note(db: Session, code: str, warehouse: str, day: Optional[date] = None) -> str:
    """Why an existing job the source names a package for is still unlinked (a push never links an existing job)."""
    package, note = package_by_code(db, code, warehouse, day)
    if package is None:
        return note
    return (f"工作包 {package.package_no} 现在在 HR 里能用了，但推送不会改已有任务的挂接：请在「现场派工 › 更正」里挂上")


def drop_package_notes(note: Optional[str]) -> Optional[str]:
    """ingest_note without what is about the package link (更正 changed it by hand); None when nothing is left."""
    parts = [p for p in (note or "").split("；") if p and not p.startswith(PACKAGE_NOTE_PREFIXES)]
    return "；".join(parts)[:500] or None


def operation_by_code(db: Session, code: str, warehouse: str):
    """(OperationType | None, note): an active operation type with this code, global or of the source's warehouse."""
    c = (code or "").strip().upper()
    if not c:
        return None, ""
    op = db.scalar(select(OperationType).where(OperationType.code == c))
    if op is None:
        return None, f"作业代码 {c} 在 HR 里没有：先在「作业类型」里建好，或核对 WMS 的工单映射"
    if not op.is_active:
        return None, f"作业代码 {c} 已停用"
    if op.warehouse_code and op.warehouse_code.strip().upper() != warehouse:
        return None, f"作业代码 {c} 只属于仓库 {op.warehouse_code}"
    return op, ""


def delivery_model_note(sent: Optional[str], package) -> str:
    model = (sent or "").strip().lower()
    if not model or package is None or model == package.delivery_model:
        return ""
    return (f"WMS 映射的合同模式是{DELIVERY_MODEL_LABELS.get(model, model)}，工作包 {package.package_no} 是"
            f"{DELIVERY_MODEL_LABELS.get(package.delivery_model, package.delivery_model)}：以 HR 为准，请核对映射")


def skills_note(db: Session, skills: list[dict], operation_type_id: Optional[int], package_id: Optional[int]) -> str:
    """The source's required skills are an echo of HR's requirements (mapping snapshot): HR's requirements decide at
    dispatch. Report codes HR does not know and requirements HR does not have (an outdated snapshot)."""
    if not skills:
        return ""
    from backend.models.qualification import Skill
    from backend.services.qualification import requirements_for
    known = {s.code for s in db.scalars(select(Skill).where(Skill.code.in_([x["code"] for x in skills]))).all()}
    have = {r["skill"].code: r["min_level"] for r in requirements_for(db, operation_type_id, package_id)}
    unknown = [x["code"] for x in skills if x["code"] not in known]
    missing = [f"{x['code']} L{x['min_level']}" for x in skills if x["code"] in known and have.get(x["code"], 0) < x["min_level"]]
    parts = []
    if unknown:
        parts.append(f"技能 {'、'.join(unknown)} 在 HR 技能目录里没有")
    if missing:
        parts.append(f"WMS 要求 {'、'.join(missing)}，HR 的作业要求里没有这么高：派工按 HR 的要求检查，请核对映射")
    return "；".join(parts)


def _ref_dict(rev, source: str) -> dict:
    return {"id": rev.id, "code": rev.sop_code, "no": rev.revision_no, "sha256": rev.content_sha256, "source": source, "matched": True}


def match_revision(db: Session, ref: dict):
    """(SopRevision | None, note): HR's revision for the source's reference — by id, else by SOP code + revision
    number — and only when code, number and content hash (where sent) all agree."""
    from backend.models.qualification import SopRevision
    rev = db.get(SopRevision, ref["id"]) if ref.get("id") else None
    if rev is None and ref.get("code") and ref.get("no"):
        rev = db.scalar(select(SopRevision).where(SopRevision.sop_code == ref["code"], SopRevision.revision_no == ref["no"]))
    label = f"{ref.get('code') or 'SOP'} 第 {ref.get('no') or '?'} 版"
    if rev is None:
        return None, f"SOP 修订 {label} 在 HR 里找不到：只记下了 WMS 发来的引用，派工按 HR 绑定的 SOP 检查"
    if (ref.get("sha256") and ref["sha256"] != rev.content_sha256) or (ref.get("code") and ref["code"] != rev.sop_code) \
            or (ref.get("no") and ref["no"] != rev.revision_no):
        return None, (f"SOP 修订 {label} 和 HR 的 {rev.sop_code} 第 {rev.revision_no} 版不一致（代码 / 版本 / 内容哈希）：只记下了 WMS 发来的"
                      "引用，请核对 WMS 的工单映射")
    return rev, ""


def frozen_sop_note(db: Session, job: WorkJob) -> str:
    """The note for a job whose frozen SOP reference from the source HR could not match: it stays unmatched (frozen
    once), so every later push reports it again."""
    ref = sop_ref_view(job)
    if not ref or ref.get("matched") is not False:
        return ""
    _, note = match_revision(db, {k: ref.get(k) for k in ("id", "code", "no", "sha256")})
    return note or (f"SOP 修订 {ref.get('code') or 'SOP'} 第 {ref.get('no') or '?'} 版在任务下发时和 HR 的版本对不上：只记下了 WMS 发来的引用，"
                    "派工按 HR 绑定的 SOP 检查")


def freeze_sop(db: Session, job: WorkJob, sent: Optional[dict] = None) -> str:
    """Freeze the SOP revision on the job once (an already frozen job never changes). With a reference from the source:
    HR's matching revision, else only the reference is kept (note). Without one: the current revision of the most
    specific SOP bound to the job's package / operation type (services.sop_revisions.current_revision_for), if any.
    Already frozen: the note of a reference HR could not match (frozen_sop_note), else nothing."""
    if job.sop_revision_id or job.sop_ref:
        return frozen_sop_note(db, job)
    if sent:
        rev, note = match_revision(db, sent)
        job.sop_revision_id = rev.id if rev else None
        job.sop_ref = json.dumps(_ref_dict(rev, "wms") if rev else {**sent, "source": "wms", "matched": False}, ensure_ascii=False)
        return note
    from backend.services.sop_revisions import current_revision_for
    hit = current_revision_for(db, job.work_package_id, job.operation_type_id)
    if hit:
        job.sop_revision_id = hit[0]
        job.sop_ref = json.dumps({"id": hit[0], "code": hit[1], "no": hit[2], "sha256": hit[3], "source": "hr", "matched": True},
                                 ensure_ascii=False)
    return ""


def sop_ref_view(job: WorkJob) -> Optional[dict]:
    if not job.sop_ref:
        return None
    try:
        ref = json.loads(job.sop_ref)
    except (TypeError, ValueError):
        return None
    return ref if isinstance(ref, dict) else None


def frozen_sop_problems(db: Session, people: Iterable, sop_revision_id: Optional[int], operation_type_id: Optional[int],
                        package_id: Optional[int]) -> list[dict]:
    """The dispatch gate for the SOP frozen on a job when it is not one of the SOPs bound to the job's package /
    operation type (those the qualification gate checks already): everyone must have acknowledged it (own account or
    paper acknowledgement; minor revisions keep earlier acknowledgements valid). Same problem shape as
    services.qualification.check_qualified (kind 'sop_not_acknowledged')."""
    if not sop_revision_id:
        return []
    from backend.models.employee import Employee
    from backend.models.personnel import SopDocument
    from backend.models.qualification import SopRevision
    from backend.services import sop_revisions
    rev = db.get(SopRevision, sop_revision_id)
    sop = db.get(SopDocument, rev.sop_id) if rev else None
    if rev is None or sop is None or not sop.is_active:
        return []
    if rev.sop_id in {r.sop_id for r in sop_revisions.current_revisions_for(db, package_id, operation_type_id)}:
        return []
    baseline = sop_revisions.ack_baseline(db, rev.sop_id)
    out = []
    for e in people:
        e = e if isinstance(e, Employee) else db.get(Employee, int(e))
        if e is None or sop_revisions.has_acknowledged(db, rev.sop_id, e):
            continue
        how = "请本人在「SOP」里阅读并确认" if e.user_id else "没有系统账号：请组长在「SOP › 确认记录」录入纸面签字"
        out.append({"employee_id": e.id, "emp_no": e.emp_no, "name": e.name, "kind": "sop_not_acknowledged",
                    "sop_id": rev.sop_id, "sop_code": rev.sop_code, "revision_id": rev.id, "revision_no": rev.revision_no,
                    "required_revision_no": baseline.revision_no if baseline else rev.revision_no,
                    "message": f"{e.name}（{e.emp_no}）还没有确认这个任务冻结的 SOP「{rev.title}」第 {rev.revision_no} 版（{rev.sop_code}）：{how}"})
    return out
