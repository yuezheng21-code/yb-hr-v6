"""派遣和雇主的硬规则：may_work 的第一刀（实施总计划 0.3；B§3.8「派遣包的人」「承揽、服务包的人」两行；A:D1 阶段 0 能做的部分）
和驻场重叠规则（0.6 第 2 步，K2）。

一个函数 ``placement_blockers`` 判断「这个人在这段日期能不能上这个工作包」，四个入口都用它：驻场新建、驻场修改
（routers/staffing，计划中 / 进行中 / 已完成的驻场都查，只要改动加了天数）、合同新建、合同修订（routers/personnel，经
``new_problems`` 比较改动前后）；集团内派遣合同和点名的修改、调动审批生成的合同修订（routers/staff_changes）、甲方合同和
工作包的修改（routers/delivery）也经 ``new_problems`` 检查。规则按天判断，日期区间里每一天都要满足；不满足时写明从哪一天起。
有劳动合同记录的人，没有合同的那几天不算任何公司雇用（no_contract_on_day）；一份合同都没有的老档案才按档案上的公司算。

派遣工作包（delivery_model = aueg）：
  · 甲方合同的签约公司 ``entity_id`` 不能为空，而且这家公司是派遣公司（集团公司的业务范围里有 aueg）；
  · 这家公司在驻场期间每一天都有有效的派遣许可（许可号 + 无限期，或到期日不早于这一天）；
  · 每一天 ``employer_on`` = 这家公司（Yuan Bo / CDW 的员工上派遣包 = 连环派遣或无许可派遣）；
  · 不是供应商的人；
  · 合同类型不是培训或实习。
承揽 / 服务工作包：每一天雇主 = 工作包的合同公司；或者雇主是有有效许可的派遣公司（Rental 579），并且有借给合同公司的
有效集团内派遣合同（AÜV，Textform 签署日不晚于这一天）和这个人当天有效的点名。供应商的人只按供应商的规则（B§3.6）。
集团里还没有登记任何公司时（单公司部署），承揽 / 服务包不查雇主；派遣包照样要求合同公司。

驻场重叠（K2）：承揽 / 服务驻场可以重叠（同一天不同现场、不同工作包）；同一个工作包不能有两段重叠的驻场；派遣驻场不能和
同一甲方的其他驻场重叠，也不能和同一现场的承揽 / 服务驻场重叠。甲方法人在 7.1 之前按 HR 的客户（customer_id）近似。

这里只读，不改任何记录；现有违规的驻场由 ``violation_report`` 列出来，HR 逐条处理。没有结束日的「已完成」驻场（旧版本保存的）
只算到最后一个记录日，没有记录就只算开始那天（F-P4，``counted_until``）。

合规提示（不挡任何操作，议题 3）：承揽工作包的客户价按小时 → 「承揽按工时计价：像派遣不像承揽，请律师确认」
（``werk_hourly_warnings``：工作包 / 合同页面和违规清单都显示）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Iterable, Optional

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from backend.models.domain import (CustomerContract, IntraGroupLeasingAgreement, IntraGroupLeasingNomination,
                                   WorkAssignment, WorkPackage)
from backend.models.employee import Employee
from backend.models.group import LegalEntity

# contract types that are training or an internship: never lent to a client (培训目的，§ 14 BBiG；实习同理，需确认)
TRAINING_TYPES = {"ausbildung", "praktikum", "praktikum_pflicht", "praktikum_freiwillig"}
LIVE = ("planned", "active")
# B2-P1: the placements whose days count — a completed one still says who worked where on its days (补驻场 for past days is
# saved as completed, and clock.assign_unassigned attaches 待归属 shifts to it), so the rules and the overlap check cover it
COUNTED = LIVE + ("completed",)
MODEL_LABELS = {"aueg": "派遣", "werkvertrag": "承揽", "dienstvertrag": "服务"}


@dataclass
class Blocker:
    code: str
    text: str
    day: Optional[date] = None
    assignment_id: Optional[int] = None
    extra: dict = field(default_factory=dict)
    # no_contract_on_day: every run of days without a contract inside the placement, (first, last or None = open)
    spans: list = field(default_factory=list, repr=False, compare=False)

    def key(self) -> tuple:
        return (self.assignment_id, self.code, self.day)

    def as_dict(self) -> dict:
        out = {"code": self.code, "text": self.text, "date": self.day.isoformat() if self.day else None}
        if self.assignment_id is not None:
            out["assignment_id"] = self.assignment_id
        out.update(self.extra)
        return out


def _d(day: Optional[date]) -> str:
    return day.strftime("%d.%m.%Y") if day else "—"


def _label(entity: Optional[LegalEntity]) -> str:
    return (entity.short_name or entity.name) if entity is not None else "（没有记录公司）"


def roles(entity: Optional[LegalEntity]) -> list[str]:
    from backend.services.group import roles_of
    return roles_of(entity)


def is_agency(entity: Optional[LegalEntity]) -> bool:
    """A group company that does Arbeitnehmerüberlassung (role aueg — Rental 579)."""
    return entity is not None and "aueg" in roles(entity)


def permit_valid_on(entity: Optional[LegalEntity], day: date) -> bool:
    """The company's AÜG permit is valid on ``day``: a permit number, and unlimited or not expired before that day
    (the same rule as services/group.entity_dict, but for any day, not only today)."""
    if entity is None or not entity.aueg_permit_no:
        return False
    return bool(entity.aueg_permit_unlimited or (entity.aueg_permit_until is not None and entity.aueg_permit_until >= day))


def _in(day: date, start: date, end: Optional[date]) -> bool:
    return start <= day and (end is None or day <= end)


def _points(start: date, end: Optional[date], dates: Iterable[Optional[date]]) -> list[date]:
    """The days in [start, end] on which a per-day rule can change: the start and every boundary inside. Every rule
    below is constant between two of these days, so checking them is checking every day."""
    pts = {start}
    for d in dates:
        if d is not None and _in(d, start, end):
            pts.add(d)
    return sorted(pts)


class _Person:
    """Contracts, employer and intra-group leasing of one employee, loaded once."""

    def __init__(self, db: Session, employee: Employee):
        from backend.services.contract_coverage import coverage
        self.db, self.employee = db, employee
        self.covers = coverage(db, employee.id)
        self.nominations = db.execute(
            select(IntraGroupLeasingNomination, IntraGroupLeasingAgreement)
            .join(IntraGroupLeasingAgreement, IntraGroupLeasingAgreement.id == IntraGroupLeasingNomination.agreement_id)
            .where(IntraGroupLeasingNomination.employee_id == employee.id,
                   IntraGroupLeasingNomination.status == "active",
                   IntraGroupLeasingAgreement.status == "active")).all()
        self._entities: dict[int, Optional[LegalEntity]] = {}

    def entity(self, entity_id: Optional[int]) -> Optional[LegalEntity]:
        if entity_id is None:
            return None
        if entity_id not in self._entities:
            self._entities[entity_id] = self.db.get(LegalEntity, entity_id)
        return self._entities[entity_id]

    def boundaries(self) -> list[date]:
        # every company the person can be employed by or lent from: its permit expiry is a boundary too
        for eid in {x.contract.employer_entity_id for x in self.covers} | {self.employee.entity_id} | {
                a.lender_entity_id for _, a in self.nominations}:
            self.entity(eid)
        out = []
        for x in self.covers:
            out.append(x.start)
            if x.end is not None:
                out.append(x.end + timedelta(days=1))
        for n, a in self.nominations:
            out += [n.valid_from, n.named_on, a.valid_from, a.signed_on]
            out += [d + timedelta(days=1) for d in (n.valid_until, a.valid_until) if d is not None]
        for e in self._entities.values():
            if e is not None and e.aueg_permit_until is not None:
                out.append(e.aueg_permit_until + timedelta(days=1))
        return out

    def contract_on(self, day: date):
        from backend.services.contract_coverage import contract_on
        return contract_on(self.covers, day)

    def without_contract(self, day: date) -> bool:
        """B2-P6: the person has labour contracts on file, but none covers ``day`` (e.g. after a fixed-term contract ended):
        nobody employs them that day, the company on the record does not count. Legacy people without any contract on
        file keep the record fallback (employer_on)."""
        return bool(self.covers) and self.contract_on(day) is None

    def employer_on(self, day: date) -> Optional[int]:
        """contract_coverage.employer_on: the employer of the contract in force, else the company on the record."""
        c = self.contract_on(day)
        if c is not None and c.employer_entity_id:
            return c.employer_entity_id
        return self.employee.entity_id

    def leased_on(self, lender_id: int, borrower_id: int, day: date) -> bool:
        """Lent that day by ``lender_id`` to ``borrower_id`` under a signed intra-group AÜV that names the person."""
        return any(a.lender_entity_id == lender_id and a.borrower_entity_id == borrower_id
                   and _in(day, a.valid_from, a.valid_until) and a.signed_on <= day
                   and _in(day, n.valid_from, n.valid_until) and n.named_on <= day
                   for n, a in self.nominations)


def _is_supplier_person(employee: Employee, employer_type: str = "our_company") -> bool:
    return employer_type == "subcontractor" or employee.source_type == "supplier" or employee.supplier_id is not None


def _uncovered_spans(person: "_Person", start: date, end: Optional[date]) -> list[tuple[date, Optional[date]]]:
    """The runs of days in [start, end] on which no contract of the person is in force (any person: for one without any
    contract on file that is the whole range), each (first day, last day or None = open-ended)."""
    pts = _points(start, end, person.boundaries())
    out: list[list] = []
    for i, d in enumerate(pts):
        last = pts[i + 1] - timedelta(days=1) if i + 1 < len(pts) else end
        if person.contract_on(d) is not None:
            continue
        if out and out[-1][1] is not None and out[-1][1] + timedelta(days=1) == d:
            out[-1][1] = last
        else:
            out.append([d, last])
    return [(s, e) for s, e in out]


def _within(spans: list, cover: list) -> bool:
    """Every run in ``spans`` lies inside one run of ``cover`` (both maximal runs of days without a contract)."""
    return all(any(bs <= s and (be is None or (e is not None and e <= be)) for bs, be in cover) for s, e in spans)


def _no_contract_text(person: "_Person", day: date) -> str:
    """「{日期} 起没有劳动合同：先签续约合同」, with the contract that ended before that day when there is one."""
    who = person.employee.name or person.employee.emp_no
    before = [x for x in person.covers if x.end is not None and x.end < day]
    last = max(before, key=lambda x: x.end) if before else None
    tail = (f"（{who} 的合同 {last.contract.contract_no} 到 {_d(last.end)} 结束，之后没有生效的劳动合同；档案上的公司不算雇用）"
            if last is not None else f"（{who} 这一天还没有生效的劳动合同；档案上的公司不算雇用）")
    return f"{_d(day)} 起没有劳动合同：先签续约合同{tail}"


def placement_blockers(db: Session, *, employee: Employee, package: WorkPackage, start: date, end: Optional[date],
                       employer_type: str = "our_company", assignment_id: Optional[int] = None,
                       person: Optional[_Person] = None) -> list[Blocker]:
    """The hard AÜG / employer rules for placing ``employee`` on ``package`` from ``start`` to ``end`` (None = open):
    every reason it may not, each with the first day it fails. Empty list = allowed (as far as these rules go)."""
    contract = db.get(CustomerContract, package.customer_contract_id) if package.customer_contract_id else None
    person = person or _Person(db, employee)
    company = person.entity(contract.entity_id) if contract is not None and contract.entity_id else None
    who = employee.name or employee.emp_no
    out: list[Blocker] = []

    def add(code: str, text: str, day: Optional[date] = None, **extra) -> None:
        out.append(Blocker(code, text, day, assignment_id, extra))

    supplier_person = _is_supplier_person(employee, employer_type)
    if package.delivery_model == "aueg":
        if company is None:
            add("aueg_contract_company_missing",
                f"派遣工作包 {package.package_no} 的甲方合同{(' ' + contract.contract_no) if contract else ''}没有写签约公司："
                "派遣只能由有派遣许可的集团公司签。请先在「客户合同与工作包」里把签约公司改成 Rental 579", start)
            return out
        if not is_agency(company):
            add("aueg_contract_company_not_agency",
                f"派遣工作包 {package.package_no} 的甲方合同由 {_label(company)} 签，{_label(company)} 不是派遣公司："
                "派遣合同只能由有派遣许可的集团公司（Rental 579）签，否则就是无许可派遣（§ 1 Abs. 1 S. 1、§ 9 Abs. 1 Nr. 1 AÜG）", start)
            return out
        if supplier_person:
            add("aueg_supplier_person",
                f"{who} 是供应商的人，不能上派遣工作包：供应商的人再派给甲方就是连环派遣（§ 1 Abs. 1 S. 3 AÜG）", start)
        # the permit, every day of the placement
        pts = _points(start, end, person.boundaries() + ([company.aueg_permit_until + timedelta(days=1)]
                                                          if company.aueg_permit_until else []))
        bad = next((d for d in pts if not permit_valid_on(company, d)), None)
        if bad is not None:
            if not company.aueg_permit_no:
                text = f"{_label(company)} 没有登记派遣许可：先在「集团 › 公司」登记许可号和有效期"
            elif bad == start and company.aueg_permit_until and company.aueg_permit_until < start:
                text = f"{_label(company)} 的派遣许可 {_d(company.aueg_permit_until)} 已到期，驻场 {_d(start)} 开始时没有有效许可"
            else:
                text = (f"{_label(company)} 的派遣许可 {_d(company.aueg_permit_until)} 到期：驻场 {_d(bad)} 起没有有效许可。"
                        f"请把驻场结束日设在 {_d(company.aueg_permit_until)} 或之前，或者先登记续期后的许可")
            add("aueg_permit", text, bad)
        if not supplier_person:
            gap = next((d for d in pts if person.without_contract(d)), None)
            if gap is not None:
                add("no_contract_on_day", _no_contract_text(person, gap), gap)
                out[-1].spans = _uncovered_spans(person, start, end)
            for d in pts:
                if person.without_contract(d):
                    continue   # reported once above; no employer to compare that day
                employer = person.employer_on(d)
                if employer != company.id:
                    add("aueg_employer",
                        f"{_d(d)} 起 {who} 的雇主是 {_label(person.entity(employer))}，不是 {_label(company)}：派遣工作包只能派 "
                        f"{_label(company)} 雇用的人（Yuan Bo、CDW 的员工上派遣包就是连环派遣或无许可派遣）", d)
                    break
            for d in pts:
                c = person.contract_on(d)
                if c is not None and c.contract_type in TRAINING_TYPES:
                    add("aueg_training",
                        f"{_d(d)} 起 {who} 的合同是培训 / 实习合同（{c.contract_no}）：培训生和实习生不外借给甲方（培训目的，§ 14 BBiG，需确认）", d)
                    break
        return out

    # Werkvertrag / Dienstvertrag
    from backend.services.group import has_entities
    if supplier_person or not has_entities(db):
        return out
    model = MODEL_LABELS.get(package.delivery_model, package.delivery_model)
    if company is None:
        add("contract_company_missing",
            f"{model}工作包 {package.package_no} 的甲方合同{(' ' + contract.contract_no) if contract else ''}没有写签约公司："
            "雇主必须等于工作包的合同公司，没有合同公司就判断不了。请先在「客户合同与工作包」里选签约的集团公司", start)
        return out
    pts = _points(start, end, person.boundaries())
    gap = next((d for d in pts if person.without_contract(d)), None)
    if gap is not None:
        add("no_contract_on_day", _no_contract_text(person, gap), gap)
        out[-1].spans = _uncovered_spans(person, start, end)
    for d in pts:
        if person.without_contract(d):
            continue   # reported once above
        employer_id = person.employer_on(d)
        if employer_id == company.id:
            continue
        employer = person.entity(employer_id)
        if is_agency(employer) and permit_valid_on(employer, d) and person.leased_on(employer_id, company.id, d):
            continue
        if employer is None:
            text = (f"{_d(d)} 起 {who} 没有雇主记录（那天没有劳动合同，档案上也没有公司）：{model}工作包属于 {_label(company)}，"
                    f"只能派 {_label(company)} 雇用的人，或按集团内派遣借来的人")
        elif is_agency(employer) and not permit_valid_on(employer, d):
            text = f"{_d(d)} 起 {_label(employer)} 没有有效的派遣许可，不能按集团内派遣把 {who} 借给 {_label(company)}"
        elif is_agency(employer):
            text = (f"{_d(d)} 起 {who} 由 {_label(employer)} 雇用，这个{model}工作包属于 {_label(company)}：要借人，先登记 "
                    f"{_label(employer)} → {_label(company)} 的集团内派遣合同（AÜV，Textform，在第一天之前签）并点名这个人")
        else:
            text = (f"{_d(d)} 起 {who} 的雇主是 {_label(employer)}，这个{model}工作包属于 {_label(company)}：集团公司之间不能互相上对方的包"
                    "（那就是没有许可的派遣）。要在这家公司干活，走 Rental 579 集团内派遣；要换公司，签新合同")
        add("employer_not_contract_company", text, d)
        break
    return out


def blocker_detail(blockers: list[Blocker], message: str = "不能这样派驻") -> dict:
    return {"code": "may_work", "message": message + "：" + "；".join(b.text for b in blockers),
            "blockers": [b.as_dict() for b in blockers]}


def last_recorded_day(db: Session, assignment_id: int) -> Optional[date]:
    """The last work day a timesheet, clock event or operation record names this placement for (None = none does)."""
    from backend.models.clock import ClockEvent
    from backend.models.operation import OperationLog
    from backend.models.timesheet import Timesheet
    return max([d for d in (
        db.scalar(select(func.max(Timesheet.work_date)).where(Timesheet.work_assignment_id == assignment_id)),
        db.scalar(select(func.max(ClockEvent.work_date)).where(ClockEvent.work_assignment_id == assignment_id)),
        db.scalar(select(func.max(OperationLog.work_date)).where(OperationLog.work_assignment_id == assignment_id)),
    ) if d], default=None)


def counted_until(db: Session, assignment: WorkAssignment) -> Optional[date]:
    """The last day a placement counts for in the rules and the K2 overlap: its end date (None = open-ended). F-P4: a
    completed one saved without an end date (before staffing._closing_day gave every closed placement one; database.
    _close_legacy_ended_placements fixes the rows at start-up) is never open-ended — it ends on its last recorded day,
    else on its first day. A completed placement covers only the days it was worked, not every day after it."""
    if assignment.effective_until is not None or assignment.status != "completed":
        return assignment.effective_until
    last = last_recorded_day(db, assignment.id) if assignment.id else None
    return max(assignment.effective_from, last) if last else assignment.effective_from


def overlap_conflicts(db: Session, *, employee_id: int, package: WorkPackage, start: date, end: Optional[date],
                      exclude_id: Optional[int] = None) -> list[Blocker]:
    """K2: the planned / active / completed placements of the person this placement may not overlap (B2-P1: a completed
    one still covers its days — two placements on one package for the same past days are the same double count; F-P4:
    one without an end date only up to its last recorded day, counted_until)."""
    stmt = (select(WorkAssignment, WorkPackage).join(WorkPackage, WorkPackage.id == WorkAssignment.work_package_id)
            .where(WorkAssignment.employee_id == employee_id, WorkAssignment.status.in_(COUNTED),
                   WorkAssignment.effective_from <= (end or date.max),
                   or_(WorkAssignment.effective_until.is_(None), WorkAssignment.effective_until >= start))
            .order_by(WorkAssignment.effective_from, WorkAssignment.id))
    if exclude_id:
        stmt = stmt.where(WorkAssignment.id != exclude_id)
    out = []
    for other, opkg in db.execute(stmt).all():
        until = counted_until(db, other)
        if until is not None and until < start:
            continue   # F-P4: a legacy completed placement without an end date ended on its last recorded day
        span = f"驻场 #{other.id}（工作包 {opkg.package_no}，{_d(other.effective_from)} – {_d(until) if until else '长期'}）"
        if opkg.id == package.id:
            code, text = "overlap_same_package", f"同一个工作包上已经有一段重叠的驻场：{span}"
        elif "aueg" in (package.delivery_model, opkg.delivery_model) and opkg.customer_id == package.customer_id:
            code, text = "overlap_aueg_same_client", f"派遣驻场不能和同一甲方的其他驻场重叠：{span}"
        elif ("aueg" in (package.delivery_model, opkg.delivery_model) and package.delivery_model != opkg.delivery_model
              and opkg.warehouse_code.upper() == package.warehouse_code.upper()):
            code, text = "overlap_aueg_same_site", f"派遣驻场不能和同一现场的承揽 / 服务驻场重叠：{span}"
        else:
            continue
        out.append(Blocker(code, text, max(start, other.effective_from), exclude_id, {"other_assignment_id": other.id}))
    return out


def overlap_detail(conflicts: list[Blocker]) -> dict:
    return {"code": "placement_overlap", "message": "驻场日期重叠：" + "；".join(b.text for b in conflicts),
            "blockers": [b.as_dict() for b in conflicts]}


def employee_problems(db: Session, employee_id: int) -> dict[tuple, Blocker]:
    """The rule violations of the person's planned, active and completed placements as they stand now (B2-P1: a completed
    one still decides who worked where, and which company bills, on its days), keyed (placement, rule, day): the 0.3 rules
    and the K2 overlaps (a package moved to another contract, client or site can create one, B2-P3)."""
    employee = db.get(Employee, employee_id)
    out = Problems()
    if employee is None:
        return out
    person = _Person(db, employee)
    for a, pkg in db.execute(select(WorkAssignment, WorkPackage)
                             .join(WorkPackage, WorkPackage.id == WorkAssignment.work_package_id)
                             .where(WorkAssignment.employee_id == employee_id, WorkAssignment.status.in_(COUNTED))
                             .order_by(WorkAssignment.id)).all():
        until = counted_until(db, a)   # F-P4: a completed one without an end date is not open-ended
        found = placement_blockers(db, employee=employee, package=pkg, start=a.effective_from, end=until,
                                   employer_type=a.employer_type, assignment_id=a.id, person=person)
        found += overlap_conflicts(db, employee_id=employee_id, package=pkg, start=a.effective_from, end=until,
                                   exclude_id=a.id)
        for b in found:
            b.extra.setdefault("package_no", pkg.package_no)
            out[b.key()] = b
        out.uncovered[a.id] = _uncovered_spans(person, a.effective_from, until)
    return out


class Problems(dict):
    """employee_problems: {(placement, rule, day): Blocker}, plus ``uncovered`` — per placement the runs of its days that
    no contract covers (for a person without any contract on file: all of them), so that new_problems can tell a day
    that lost its contract from one that never had one."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.uncovered: dict[int, list] = {}


def people_on_packages(db: Session, package_ids: Iterable[int]) -> list[int]:
    """The employees with a planned, active or completed placement on one of these work packages (B2-P3: whose rules a
    change of the client contract or the package can break)."""
    ids = sorted(set(package_ids))
    if not ids:
        return []
    return sorted(set(db.scalars(select(WorkAssignment.employee_id).where(
        WorkAssignment.work_package_id.in_(ids), WorkAssignment.status.in_(COUNTED))).all()))


def problems_of(db: Session, employee_ids: Iterable[int]) -> dict[int, dict[tuple, Blocker]]:
    """employee_problems of several people: the 'before' of a change that can affect all of them."""
    return {employee_id: employee_problems(db, employee_id) for employee_id in sorted(set(employee_ids))}


def added_problems(db: Session, before: dict[int, dict[tuple, Blocker]]) -> list[Blocker]:
    """new_problems for every person in ``before`` (call after the change is flushed, inside its savepoint)."""
    return [b for employee_id in sorted(before) for b in new_problems(db, employee_id, before[employee_id])]


def new_problems(db: Session, employee_id: int, before: dict[tuple, Blocker]) -> list[Blocker]:
    """Violations a change (a contract, a revision, an AÜV, a client contract or work package) would add to the person's
    planned / active / completed placements:
    the ones that were not there before. A violation that existed already is in the report (violation_report) and does
    not block an unrelated change. Call after the change is flushed, inside the savepoint that undoes it.
    Days without a contract (no_contract_on_day) count as new only when a contract covered them before: a renewal that
    closes part of a gap, or the first contract recorded for a legacy person, adds no such day (the placement stays in
    the violation report)."""
    db.flush()
    uncovered = getattr(before, "uncovered", {})
    out = []
    for k, b in employee_problems(db, employee_id).items():
        if k in before:
            continue
        if b.code == "no_contract_on_day" and b.spans and b.assignment_id in uncovered \
                and _within(b.spans, uncovered[b.assignment_id]):
            continue
        out.append(b)
    return out


def placements_detail(problems: list[Blocker], message: str) -> dict:
    ids = sorted({b.assignment_id for b in problems if b.assignment_id})
    return {"code": "placement_conflict",
            "message": message + "：" + "；".join(f"驻场 #{b.assignment_id}（{b.extra.get('package_no', '')}）：{b.text}" for b in problems),
            "assignment_ids": ids, "blockers": [b.as_dict() for b in problems]}


WERK_HOURLY_TEXT = "承揽按工时计价：像派遣不像承揽，请律师确认"


def werk_hourly_warnings(db: Session, package_ids: Optional[Iterable[int]] = None, on: Optional[date] = None,
                         warehouse_codes: Optional[set[str]] = None) -> dict[int, dict]:
    """Topic 3 (2.15 合同价 compliance check): a Werkvertrag work package whose customer price (customer_receivable) is per
    hour — billed by the hour, a Werkvertrag looks like labour leasing (verdeckte Arbeitnehmerüberlassung), not like a
    contract for a result. Read-only, never blocks: a warning on the package / contract view and in the placement
    violation report, for the lawyer. Counts the active price versions not ended before ``on`` (default today); drafts and
    ended versions do not count. {package id: {code, text, work_package_id, package_no, customer_contract_id, rates}}."""
    from backend.models.domain import WorkPackageRate
    from backend.services.access import business_date
    day = on or business_date()
    stmt = (select(WorkPackageRate, WorkPackage).join(WorkPackage, WorkPackage.id == WorkPackageRate.work_package_id)
            .where(WorkPackage.delivery_model == "werkvertrag", WorkPackageRate.rate_kind == "customer_receivable",
                   WorkPackageRate.rate_basis == "hour", WorkPackageRate.status == "active",
                   or_(WorkPackageRate.effective_until.is_(None), WorkPackageRate.effective_until >= day))
            .order_by(WorkPackage.id, WorkPackageRate.effective_from, WorkPackageRate.id))
    if package_ids is not None:
        ids = sorted(set(package_ids))
        if not ids:
            return {}
        stmt = stmt.where(WorkPackage.id.in_(ids))
    if warehouse_codes is not None:
        stmt = stmt.where(WorkPackage.warehouse_code.in_(warehouse_codes) if warehouse_codes else WorkPackage.id == -1)
    out: dict[int, dict] = {}
    for rate, pkg in db.execute(stmt).all():
        w = out.setdefault(pkg.id, {"code": "werk_hourly_rate", "work_package_id": pkg.id, "package_no": pkg.package_no,
                                    "customer_contract_id": pkg.customer_contract_id, "rates": []})
        w["rates"].append({"rate_id": rate.id, "amount": float(rate.rate_amount), "currency": rate.currency or "EUR",
                           "operation_code": rate.operation_code, "effective_from": rate.effective_from.isoformat(),
                           "effective_until": rate.effective_until.isoformat() if rate.effective_until else None})
    for w in out.values():
        prices = "、".join(f"{r['amount']:.2f} {r['currency']} / 小时" + (f"（作业 {r['operation_code']}）" if r["operation_code"] else "")
                          + f"，{_d(date.fromisoformat(r['effective_from']))} 起" for r in w["rates"])
        w["text"] = (f"{WERK_HOURLY_TEXT}（工作包 {w['package_no']} 是承揽合同，客户价按小时：{prices}。承揽应按结果计价，例如每件、每柜；"
                     "只是提示，不挡任何操作）")
    return out


def violation_report(db: Session, *, include_completed: bool = False, warehouse_codes: Optional[set[str]] = None) -> dict:
    """上线前的现有驻场违规清单（只读）：每段计划中 / 进行中（可选：已完成）的驻场按上面的规则判断，每行写明原因。
    另列：派遣规则里最长派遣月数超过 18、却没有存劳资协议或企业协议文件的甲方合同（0.17(b)）。不改任何记录。"""
    from backend.models.finance import Customer
    from backend.models.hr_management import AuegComplianceRule
    statuses = LIVE + (("completed",) if include_completed else ())
    stmt = (select(WorkAssignment, WorkPackage, Employee)
            .join(WorkPackage, WorkPackage.id == WorkAssignment.work_package_id)
            .join(Employee, Employee.id == WorkAssignment.employee_id)
            .where(WorkAssignment.status.in_(statuses))
            .order_by(WorkAssignment.employee_id, WorkAssignment.effective_from, WorkAssignment.id))
    if warehouse_codes is not None:
        stmt = stmt.where(WorkPackage.warehouse_code.in_(warehouse_codes) if warehouse_codes else WorkPackage.id == -1)
    rows = db.execute(stmt).all()
    people: dict[int, _Person] = {}
    customers = {c.id: c.name for c in db.scalars(select(Customer)).all()}
    out = []
    for a, pkg, emp in rows:
        person = people.setdefault(emp.id, _Person(db, emp))
        until = counted_until(db, a)   # F-P4
        reasons = placement_blockers(db, employee=emp, package=pkg, start=a.effective_from, end=until,
                                     employer_type=a.employer_type, assignment_id=a.id, person=person)
        # completed placements count in the overlap too (B2-P1); they are listed only with include_completed
        reasons += overlap_conflicts(db, employee_id=emp.id, package=pkg, start=a.effective_from,
                                     end=until, exclude_id=a.id)
        if not reasons:
            continue
        out.append({
            "assignment_id": a.id, "employee_id": emp.id, "emp_no": emp.emp_no, "employee_name": emp.name,
            "work_package_id": pkg.id, "package_no": pkg.package_no, "package_name": pkg.name,
            "delivery_model": pkg.delivery_model, "customer_id": pkg.customer_id, "customer_name": customers.get(pkg.customer_id),
            "warehouse_code": pkg.warehouse_code, "status": a.status,
            "effective_from": a.effective_from.isoformat(), "effective_until": a.effective_until.isoformat() if a.effective_until else None,
            "reasons": [r.as_dict() for r in reasons],
        })
    rules = []
    for rule, contract in db.execute(select(AuegComplianceRule, CustomerContract)
                                     .join(CustomerContract, CustomerContract.id == AuegComplianceRule.customer_contract_id)
                                     .where(AuegComplianceRule.max_assignment_months > 18)).all():
        if rule.extension_document_id is None:
            rules.append({"rule_id": rule.id, "customer_contract_id": contract.id, "contract_no": contract.contract_no,
                          "max_assignment_months": rule.max_assignment_months,
                          "text": f"合同 {contract.contract_no} 的最长派遣月数是 {rule.max_assignment_months}，但没有存甲方行业的劳资协议或企业协议文件："
                                  "按 18 个月算，请上传文件或改回 18"})
    # topic 3: Werkvertrag packages priced by the hour (a warning for the lawyer, not a violation of a placement)
    hourly = werk_hourly_warnings(db, warehouse_codes=warehouse_codes)
    werk_hourly = []
    for pkg in (db.scalars(select(WorkPackage).where(WorkPackage.id.in_(sorted(hourly))).order_by(WorkPackage.package_no)).all()
                if hourly else []):
        if pkg.status == "cancelled" or (pkg.status == "completed" and not include_completed):
            continue
        placed = db.scalar(select(func.count(WorkAssignment.id)).where(WorkAssignment.work_package_id == pkg.id,
                                                                      WorkAssignment.status.in_(statuses))) or 0
        werk_hourly.append({**hourly[pkg.id], "package_name": pkg.name, "warehouse_code": pkg.warehouse_code,
                            "customer_id": pkg.customer_id, "customer_name": customers.get(pkg.customer_id),
                            "package_status": pkg.status, "placements": placed})
    return {"placements": out, "aueg_rules_without_document": rules, "werk_hourly_packages": werk_hourly, "checked": len(rows),
            "note": "只读清单：现有记录不会被自动修改，请逐条处理（结束或改派驻场、补签集团内派遣合同和点名、改合同公司）"}
