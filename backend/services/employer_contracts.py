"""集团内一人一天一个雇主（实施总计划 0.4；B§3.4、H32）和换公司清单。

一份新的劳动合同的雇主和日期重叠的现有合同不同 → 409：「要在另一家公司干活走 Rental 579 集团内派遣；要换公司请确认」。
请求带 ``employer_change: true`` 才按原来的做法让原合同在新合同开始前一天（D−1）结束，并生成换公司清单（员工档案的入职 /
事项清单 employee_onboarding_tasks，类别 employer_change，HR 在「人事 › 入职清单」里逐项办完）。同一家公司的后续合同
（定期转无限期、改工时）照旧。雇主按 contract_coverage 判断：合同写的雇主公司，合同没写时按员工档案上的公司。
另一家公司的合同如果已经结束或已被修订（status ended / amended），新合同倒签进它覆盖的日期时，确认换公司也一并更正它（F-P5，
以前是 409「先更正旧合同的结束日」，而已经结束的合同在别处改不了）：从新合同开始前就开始的，结束日改成 D−1；从 D 当天或更晚
才开始的作废（cancelled，从来不算生效）。和新合同在同一个已发工资月份保护（paid_months_unchanged）里：会改动已发工资月份的
雇主或计薪方式 → 409，什么都不改。每份被更正的合同写一条审计，换公司清单照样生成。
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models.employee import Employee

EMPLOYER_CHANGE_HINT = "要在另一家公司干活走 Rental 579 集团内派遣；要换公司请确认"


def other_employer_overlaps(db: Session, emp: Employee, employer_id: Optional[int], start: date,
                            end: Optional[date]) -> list[dict]:
    """The contracts of the person covering a day of [start, end] whose employer is another company than ``employer_id``
    (drafts and cancelled versions never cover a day). Empty while either side names no company."""
    from backend.services.contract_coverage import coverage
    if not employer_id:
        return []
    out = []
    for x in coverage(db, emp.id, start, end):
        other = x.contract.employer_entity_id or emp.entity_id
        if other and other != employer_id:
            out.append({"contract_id": x.contract.id, "contract_no": x.contract.contract_no, "employer_entity_id": other,
                        "start": x.start, "end": x.end, "status": x.contract.status})
    return out


STALE_STATE = {"ended": "已经结束", "amended": "已被修订"}


def _stale_action(o: dict, start: date) -> str:
    """What confirming the employer change does to an overlapping contract of another company: 'cancel' when it starts on
    or after the new start (it never takes effect), else 'end' (its last day becomes D−1)."""
    return "cancel" if o["start"] >= start else "end"


def correct_stale_other_employer(db: Session, stale: list[dict], contract, user) -> list[dict]:
    """F-P5: the ended / revised contracts of another company (``stale``: other_employer_overlaps rows whose status is not
    active) that cover a day of the new ``contract``: end on D−1, or cancelled when they start on or after D. Call inside
    paid_months_unchanged (a paid month that would change → 409 and nothing kept). One AuditLog row per contract.
    Returns what was changed, for the response and the event."""
    from backend.models.audit_log import AuditLog
    from backend.models.personnel import EmployeeContract
    cut = contract.start_date - timedelta(days=1)
    out = []
    for o in stale:
        old = db.get(EmployeeContract, o["contract_id"])
        if old is None:
            continue
        before_status, before_end = old.status, old.end_date
        if _stale_action(o, contract.start_date) == "cancel":
            old.status, old.pay_switch_pending = "cancelled", False
            text = f"{old.contract_no} 作废（{old.start_date:%d.%m.%Y} 才开始，不早于新合同的 {contract.start_date:%d.%m.%Y}）"
        else:
            old.end_date = cut
            text = (f"{old.contract_no} 的结束日从 {before_end.strftime('%d.%m.%Y') if before_end else '长期'} 改成 "
                    f"{cut:%d.%m.%Y}")
        db.add(AuditLog(
            username=getattr(user, "username", None) or "system", user_display=getattr(user, "display_name", None),
            action="personnel.contract.employer_change_correction", target_table="employee_contracts", target_id=str(old.id),
            detail=f"换公司确认（新合同 {contract.contract_no}，{contract.start_date:%d.%m.%Y} 起）：另一家公司"
                   f"{STALE_STATE.get(before_status, before_status)}的合同 {text}；原状态 {before_status}，原结束日 "
                   f"{before_end.isoformat() if before_end else '无'}"))
        out.append({"contract_id": old.id, "contract_no": old.contract_no, "previous_status": before_status,
                    "previous_end": before_end.isoformat() if before_end else None, "status": old.status,
                    "end": old.end_date.isoformat() if old.end_date else None, "text": text})
    db.flush()
    return out


def employer_change_detail(db: Session, overlaps: list[dict], new_employer_id: int, start: date,
                           placements: Optional[dict] = None) -> dict:
    from backend.models.group import LegalEntity

    def label(eid):
        e = db.get(LegalEntity, eid) if eid else None
        return (e.short_name or e.name) if e else "—"
    cut = start - timedelta(days=1)
    parts = [f"{label(o['employer_entity_id'])} 的合同 {o['contract_no']}（"
             + (f"{STALE_STATE[o['status']]}，" if o.get("status") in STALE_STATE else "")
             + f"{o['start']:%d.%m.%Y} – {o['end'].strftime('%d.%m.%Y') if o['end'] else '长期'}）" for o in overlaps]
    if any(o.get("status") in STALE_STATE for o in overlaps):
        # F-P5: an ended / revised contract is corrected too — what happens to each one
        what = "、".join(f"{o['contract_no']} 作废（{o['start']:%d.%m.%Y} 才开始）" if _stale_action(o, start) == "cancel"
                        else f"{o['contract_no']} 在 {cut:%d.%m.%Y} 结束" for o in overlaps)
        after = f"确认后 {what}（已经结束 / 已被修订的合同也一并更正，写入审计；会改动已发工资月份的不能改），并生成换公司清单"
    else:
        after = f"确认后原合同在 {cut:%d.%m.%Y} 结束，并生成换公司清单"
    message = (f"集团内一人一天只有一个雇主：新合同（{label(new_employer_id)}，{start:%d.%m.%Y} 起）和 {'、'.join(parts)} 日期重叠。"
               f"{EMPLOYER_CHANGE_HINT}（{after}）")
    detail = {"code": "employer_change_required", "message": message, "new_employer_entity_id": new_employer_id,
              "contracts": [{**o, "start": o["start"].isoformat(), "end": o["end"].isoformat() if o["end"] else None,
                             "employer": label(o["employer_entity_id"]),
                             "on_confirm": _stale_action(o, start) if o.get("status") in STALE_STATE
                             else ("cancel" if o["start"] > start else "end")} for o in overlaps]}
    if placements:
        detail["message"] += "。另外，" + placements["message"]
        detail["placements"] = placements
    return detail


def employer_change_checklist(db: Session, emp: Employee, contract, old_employer_id: Optional[int],
                              actor: Optional[str] = None) -> list[dict]:
    """The employer-change checklist (B§3.4) as tasks on the person's checklist, once per new contract: deregistration with
    the old company, registration with the new one, PNR, work permit, AÜG status, § 14 Abs. 2 TzBfG, leave / Zeitkonto
    settlement, seniority. Returns the tasks (title, due date) for the response."""
    from backend.models.group import LegalEntity
    from backend.models.hr_management import EmployeeOnboardingTask
    from backend.services.group import roles_of

    def label(eid):
        e = db.get(LegalEntity, eid) if eid else None
        return (e.short_name or e.name) if e else "—"
    old, new, start = label(old_employer_id), label(contract.employer_entity_id), contract.start_date
    new_entity = db.get(LegalEntity, contract.employer_entity_id) if contract.employer_entity_id else None
    items = [
        ("abmeldung", f"{old}：办离职申报（Abmeldung，§ 28a SGB IV，DEÜV 期限需确认）", start + timedelta(days=14)),
        ("anmeldung", f"{new}：办入职申报（Anmeldung）；属于 § 28a Abs. 4 SGB IV 行业的，开工前做即时申报（Sofortmeldung）", start - timedelta(days=1)),
        ("pnr", f"{new}：在新公司的工资账套里定 DATEV 人员编号（PNR）", start - timedelta(days=1)),
        ("work_permit", "工作许可绑定雇主的，按新雇主重新核验（§ 4a Abs. 5 AufenthG）；不绑定的写明「不适用」", start - timedelta(days=1)),
        ("placements", f"核对驻场：{old} 的工作包上进行中 / 计划中的驻场要结束或改派（雇主必须等于工作包的合同公司）", start - timedelta(days=1)),
        ("leave_zeitkonto", f"{old}：出 Urlaubsbescheinigung（§ 6 Abs. 2 BUrlG），没休的年假和 Zeitkonto 结清——书面转移协议约定由 {new} 接管的除外（需确认）",
         start + timedelta(days=30)),
        ("seniority", f"等待期和工龄是否连续计算（§ 1 KSchG、§ 622 BGB），换公司前后的定期合同是否构成滥用：请律师确认（需确认）", start + timedelta(days=30)),
    ]
    if new_entity is not None and "aueg" in roles_of(new_entity):
        items.append(("aueg_status", f"{new} 是派遣公司：按派遣合同模板走（劳资协议引用、§ 11 说明书、点名书），告知「你是派遣工」",
                      start - timedelta(days=1)))
    if contract.contract_type == "befristet":
        items.append(("tzbfg", f"{new} 签的是定期合同：查这个人以前有没有在 {new} 干过（§ 14 Abs. 2 TzBfG，按法律主体算）", start - timedelta(days=1)))
    have = set(db.scalars(select(EmployeeOnboardingTask.task_code).where(EmployeeOnboardingTask.employee_id == emp.id)).all())
    out = []
    for key, title, due in items:
        code = f"ec{contract.id}_{key}"[:50]
        if code not in have:
            db.add(EmployeeOnboardingTask(employee_id=emp.id, task_code=code, title=title[:180], category="employer_change",
                                          required=True, status="pending", due_date=due,
                                          notes=f"换公司 {old} → {new}（合同 {contract.contract_no}，{start:%d.%m.%Y} 起）"
                                                + (f"；{actor} 确认" if actor else "")))
        out.append({"task_code": code, "title": title[:180], "due_date": due.isoformat()})
    db.flush()
    return out
