"""集团内一人一天一个雇主（实施总计划 0.4；B§3.4、H32）和换公司清单。

一份新的劳动合同的雇主和日期重叠的现有合同不同 → 409：「要在另一家公司干活走 Rental 579 集团内派遣；要换公司请确认」。
请求带 ``employer_change: true`` 才按原来的做法让原合同在新合同开始前一天（D−1）结束，并生成换公司清单（员工档案的入职 /
事项清单 employee_onboarding_tasks，类别 employer_change，HR 在「人事 › 入职清单」里逐项办完）。同一家公司的后续合同
（定期转无限期、改工时）照旧。雇主按 contract_coverage 判断：合同写的雇主公司，合同没写时按员工档案上的公司。
另一家公司的合同如果已经结束或已被修订（status ended / amended），确认换公司也不会去改它：新合同倒签进它覆盖的日期 → 409
「先更正旧合同的结束日」（B2-P5），否则同一天会有两个雇主的合同。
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


OLD_CONTRACT_END_HINT = "先更正旧合同的结束日"


def old_contract_overlap_detail(db: Session, overlaps: list[dict], new_employer_id: int, start: date) -> dict:
    """B2-P5: a new contract with another company over the days of a contract that has already ended or was revised
    (status ended / amended): confirming the employer change ends only contracts still in force, so both would cover the
    same days (two employers on one day; records and Abmeldung say the old company). 409 with what to correct."""
    from backend.models.group import LegalEntity

    def label(eid):
        e = db.get(LegalEntity, eid) if eid else None
        return (e.short_name or e.name) if e else "—"
    state = {"ended": "已经结束", "amended": "已被修订"}
    parts, hints = [], []
    for o in overlaps:
        until = o["end"].strftime("%d.%m.%Y") if o["end"] else "长期"
        parts.append(f"{label(o['employer_entity_id'])} 的合同 {o['contract_no']}（{state.get(o['status'], o['status'])}，"
                     f"{o['start']:%d.%m.%Y} – {until}）")
        if o["end"]:
            hints.append(o["end"] + timedelta(days=1))
    message = (f"新合同（{label(new_employer_id)}，{start:%d.%m.%Y} 起）和 {'、'.join(parts)} 日期重叠，集团内一人一天只有一个雇主："
               f"{OLD_CONTRACT_END_HINT}。旧合同确实到那天才结束的，新合同改成从 {max(hints):%d.%m.%Y} 起签"
               if hints else
               f"新合同（{label(new_employer_id)}，{start:%d.%m.%Y} 起）和 {'、'.join(parts)} 日期重叠，集团内一人一天只有一个雇主："
               f"{OLD_CONTRACT_END_HINT}")
    return {"code": "old_contract_overlap", "message": message, "new_employer_entity_id": new_employer_id,
            "contracts": [{**o, "start": o["start"].isoformat(), "end": o["end"].isoformat() if o["end"] else None,
                           "employer": label(o["employer_entity_id"])} for o in overlaps]}


def employer_change_detail(db: Session, overlaps: list[dict], new_employer_id: int, start: date,
                           placements: Optional[dict] = None) -> dict:
    from backend.models.group import LegalEntity

    def label(eid):
        e = db.get(LegalEntity, eid) if eid else None
        return (e.short_name or e.name) if e else "—"
    parts = [f"{label(o['employer_entity_id'])} 的合同 {o['contract_no']}（{o['start']:%d.%m.%Y} – "
             f"{o['end'].strftime('%d.%m.%Y') if o['end'] else '长期'}）" for o in overlaps]
    message = (f"集团内一人一天只有一个雇主：新合同（{label(new_employer_id)}，{start:%d.%m.%Y} 起）和 {'、'.join(parts)} 日期重叠。"
               f"{EMPLOYER_CHANGE_HINT}（确认后原合同在 {start - timedelta(days=1):%d.%m.%Y} 结束，并生成换公司清单）")
    detail = {"code": "employer_change_required", "message": message, "new_employer_entity_id": new_employer_id,
              "contracts": [{**o, "start": o["start"].isoformat(), "end": o["end"].isoformat() if o["end"] else None,
                             "employer": label(o["employer_entity_id"])} for o in overlaps]}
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
