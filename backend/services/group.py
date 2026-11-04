"""集团公司：抬头 / 编号 / DATEV 客户号按公司取；集团内派遣识别与月度内部结算。

内部结算（Verrechnung）按独立交易原则（arm's length）：
  集团内派遣  出借方（有派遣许可的公司）→ 借用方：工时 × 小时成本 × (1 + 雇主附加成本率) × (1 + 加价率)
  共享服务    提供行政 / 人事 / 财务 / IT 的公司 → 各公司：固定月费（在公司资料里设置），应有书面协议和成本依据
  车辆租赁    资产的所属公司（通常 Rental 579）→ 使用公司：资产台账里的集团内部月租（市场价），按使用天数折算，和派遣开在同一张发票
两家公司之间的结算单可以一键生成为正式发票（开票公司 = 出借方，客户 = 借用方的客户档案），走正常的编号、PDF、DATEV。
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import date, timedelta
from typing import Optional

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from backend.models.domain import CustomerContract, WorkAssignment, WorkPackage
from backend.models.employee import Employee
from backend.models.finance import Customer, Invoice
from backend.models.group import ROLES, LegalEntity
from backend.models.timesheet import Timesheet
from backend.services import settings_store
from backend.services.cost_calculator import employer_cost_factor
from backend.services.payroll_cycle import month_range

EQUAL_PAY_MONTHS = 9
MAX_LEASING_MONTHS = 18

# the three companies as described; 行政 completes the registry data in 集团 › 公司
SEED = [
    {"code": "YUANBO", "name": "Yuan Bo GmbH", "short_name": "Yuan Bo", "roles": ["werkvertrag", "shared_services"], "invoice_prefix": "YB",
     "notes": "项目承揽（Werkvertrag）：按件 / 按柜交付，由自己的组长指挥。默认也是集团共享服务（行政 / 人事 / 财务 / IT）的提供方，可改。"},
    {"code": "RENTAL579", "name": "Rental 579 GmbH", "short_name": "Rental 579", "roles": ["aueg", "rental"], "invoice_prefix": "R579",
     "notes": "派遣（AÜG，需派遣许可）和租车。集团内所有出借员工都应由这家公司出借。"},
    {"code": "CDW", "name": "CDW Projekt GmbH", "short_name": "CDW", "roles": ["dienstvertrag", "ausbildung"], "invoice_prefix": "CDW",
     "notes": "产品售后维修服务（Dienstvertrag）；计划作为双元制学徒的培训企业（需 IHK 认可）。"},
]


def seed(db: Session) -> int:
    have = set(db.scalars(select(LegalEntity.code)).all())
    n = 0
    for row in SEED:
        if row["code"] in have:
            continue
        db.add(LegalEntity(code=row["code"], name=row["name"], short_name=row["short_name"], roles=json.dumps(row["roles"]),
                           invoice_prefix=row["invoice_prefix"], notes=row["notes"], legal_form="GmbH"))
        n += 1
    return n


def roles_of(e: Optional[LegalEntity]) -> list[str]:
    try:
        return [r for r in json.loads(e.roles or "[]") if r in ROLES] if e else []
    except (TypeError, ValueError):
        return []


def missing_fields(e: LegalEntity) -> list[str]:
    """Registry data a company's letterhead (invoice, payslip, letter) needs and that is not filled in yet.
    With several companies nothing is borrowed from the global settings (company_for), so these stay empty on paper."""
    blank = lambda v: not str(v or "").strip()  # noqa: E731
    miss = [label for value, label in ((e.name, "公司名称"), (e.address, "地址"), (e.register, "商业登记"),
                                       (e.representative, "总经理"))
            if blank(value)]
    if blank(e.tax_number) and blank(e.vat_id):
        miss.append("Steuernummer 或 USt-IdNr.")
    if blank(e.iban):
        miss.append("IBAN")
    return miss


def entity_dict(e: LegalEntity) -> dict:
    d = {c.name: getattr(e, c.name) for c in LegalEntity.__table__.columns}
    d["register_no"] = e.register
    d["roles"] = roles_of(e)
    d["role_labels"] = [ROLES[r] for r in d["roles"]]
    d["aueg_permit_valid"] = bool(e.aueg_permit_no and (e.aueg_permit_unlimited or (e.aueg_permit_until and e.aueg_permit_until >= date.today())))
    d["missing_fields"] = missing_fields(e)
    return d


def active_entities(db: Session) -> list[LegalEntity]:
    return db.scalars(select(LegalEntity).where(LegalEntity.status == "active").order_by(LegalEntity.id)).all()


def has_entities(db: Session) -> bool:
    return db.scalar(select(LegalEntity.id).limit(1)) is not None


def company_for(db: Optional[Session], entity_id: Optional[int]) -> dict:
    """Letterhead / tax data as the finance code expects it (company_* keys): the entity's data where set,
    the global settings for everything else (time zone, DATEV adviser number, wage types …).
    The company's own fields (name, address, tax number, bank …) fall back to the global settings only while there is
    at most one active company (and it is this one) — the global company data is then that company's. With several companies an empty
    field stays empty: never another GmbH's address, tax number or IBAN on this company's payslip, invoice or letter
    (the Group page shows 资料不全 and invoices / receipts refuse to issue until it is filled in)."""
    base = settings_store.get_all()
    if db is None or not entity_id:
        return base
    e = db.get(LegalEntity, entity_id)
    if e is None:
        return base
    out = dict(base)
    actives = active_entities(db)
    # at most one active company and it is this one (a closed GmbH next to the active one does not get its data either)
    borrow = not actives or (len(actives) == 1 and actives[0].id == e.id)
    for key, value in (("company_name", e.name), ("company_address", e.address), ("company_representative", e.representative),
                       ("company_email", e.email), ("company_phone", e.phone), ("company_tax_number", e.tax_number),
                       ("company_vat_id", e.vat_id), ("company_register", e.register), ("company_bank", e.bank),
                       ("company_iban", e.iban), ("company_bic", e.bic), ("datev_mandant_nr", e.datev_mandant_nr)):
        if value:
            out[key] = value
        elif not borrow:
            out[key] = ""
    out["entity_id"], out["entity_code"] = e.id, e.code
    return out


def invoice_prefix(entity: Optional[LegalEntity], d: date, document_type: str) -> str:
    kind = "PF" if document_type == "proforma" else "RE"
    if entity and entity.invoice_prefix:
        return f"{entity.invoice_prefix}-{kind}-{d.year}-"
    return f"{kind}-{d.year}-"


def default_entity_for_customer(db: Session, customer_id: int) -> Optional[int]:
    """The contracting company when the customer's active contracts all name the same one."""
    ids = {x for x in db.scalars(select(CustomerContract.entity_id).where(
        CustomerContract.customer_id == customer_id, CustomerContract.status.in_(["draft", "active"]))).all() if x}
    return ids.pop() if len(ids) == 1 else None


def check_contract_model(entity: Optional[LegalEntity], delivery_model: str) -> Optional[str]:
    """Why this company must not sign a contract of this kind (None = fine)."""
    if entity is None:
        return None
    roles = roles_of(entity)
    if not roles:
        return None
    need = {"aueg": "aueg", "werkvertrag": "werkvertrag", "dienstvertrag": "dienstvertrag"}.get(delivery_model)
    if need and need not in roles:
        return f"{entity.name} 的业务范围是「{'、'.join(ROLES[r] for r in roles)}」，不签{ROLES[need]}合同；请选对应的集团公司"
    if delivery_model == "aueg" and not entity_dict(entity)["aueg_permit_valid"]:
        return f"{entity.name} 没有有效的派遣许可（在 集团 › 公司 里登记许可号和有效期）"
    return None


# ── 集团内派遣 ──────────────────────────────────────────────────────────────
def _package_entity(db: Session) -> dict[int, Optional[int]]:
    rows = db.execute(select(WorkPackage.id, CustomerContract.entity_id)
                      .join(CustomerContract, CustomerContract.id == WorkPackage.customer_contract_id)).all()
    return {pid: eid for pid, eid in rows}


def _own_staff_ranges(db: Session, employee_id: int, borrower_entity_id: int) -> list[tuple[date, Optional[date]]]:
    """The days on which the borrower itself employed the worker (contracts naming it as employer): no leasing then."""
    from backend.services.contract_coverage import coverage
    return [(x.start, x.end) for x in coverage(db, employee_id) if x.contract.employer_entity_id == borrower_entity_id]


def _minus(a_from: date, a_until: Optional[date], holes: list[tuple[date, Optional[date]]]) -> list[tuple[date, Optional[date]]]:
    """[a_from, a_until] (None = open) without the hole ranges."""
    parts = [(a_from, a_until)]
    for h_from, h_until in holes:
        out = []
        for p_from, p_until in parts:
            if (p_until is not None and p_until < h_from) or (h_until is not None and h_until < p_from):
                out.append((p_from, p_until))
                continue
            if p_from < h_from:
                out.append((p_from, h_from - timedelta(days=1)))
            if h_until is not None and (p_until is None or h_until < p_until):
                out.append((h_until + timedelta(days=1), p_until))
        parts = out
    return parts


def leasing_since(db: Session, employee_id: int, borrower_entity_id: int, upto: date) -> Optional[date]:
    """First day of the employee's current run of assignments on the borrower's packages (gap ≤ 3 months counts as continuous,
    as the AÜG does for the maximum leasing period, § 1 Abs. 1b AÜG; earlier leasing by another group company counts as
    well). Days on which the borrower itself was the employer (its own employment contract) are not leasing."""
    pe = _package_entity(db)
    own = _own_staff_ranges(db, employee_id, borrower_entity_id)
    rows = sorted((part for a in db.scalars(select(WorkAssignment).where(
        WorkAssignment.employee_id == employee_id, WorkAssignment.status.in_(["planned", "active", "completed"]),
        WorkAssignment.effective_from <= upto)).all() if pe.get(a.work_package_id) == borrower_entity_id
        for part in _minus(a.effective_from, a.effective_until, own) if part[0] <= upto), key=lambda part: part[0])
    start = None
    for a_from, a_until in rows:
        if start is None:
            start, last_end = a_from, a_until or upto
            continue
        if (a_from - last_end).days > 92:
            start, last_end = a_from, a_until or upto
        else:
            last_end = max(last_end, a_until or upto)
    return start


# ── 集团内租车 ──────────────────────────────────────────────────────────────
def _entity_brief(e: Optional[LegalEntity], fallback_id: int) -> dict:
    if e is None:
        return {"id": fallback_id, "code": None, "name": str(fallback_id), "short_name": str(fallback_id)}
    return {"id": e.id, "code": e.code, "name": e.name, "short_name": e.short_name or e.name}


def _plate(asset) -> str:
    """Kennzeichen: details.plate / details.kennzeichen when recorded, else the asset number."""
    try:
        details = json.loads(asset.details_json or "{}")
    except (TypeError, ValueError):
        details = {}
    if not isinstance(details, dict):
        details = {}
    return str(details.get("plate") or details.get("kennzeichen") or asset.asset_code or "").strip()


def vehicle_rentals(db: Session, start: date, end: date, entities: dict[int, LegalEntity]) -> tuple[list[dict], list[str]]:
    """Assets one group company owns (所属公司) and another uses (使用公司), for the days of the month they were in use
    (start_date / end_date), pro rata by calendar days: monthly rent × days ÷ days of the month.
    The rent must be what an outside customer would pay (Fremdvergleich); free or too cheap use between sister GmbHs is a
    verdeckte Gewinnausschüttung risk (§ 8 Abs. 3 Satz 2 KStG). Returns (lines, hints); hints are for people, not a ruling."""
    from backend.models.admin_workspace import AdminManagedAsset
    month_days = (end - start).days + 1
    lines: list[dict] = []
    hints: list[str] = []
    rows = db.scalars(select(AdminManagedAsset).where(
        AdminManagedAsset.owner_entity_id.is_not(None), AdminManagedAsset.user_entity_id.is_not(None),
        AdminManagedAsset.owner_entity_id != AdminManagedAsset.user_entity_id,
    ).order_by(AdminManagedAsset.name, AdminManagedAsset.id)).all()
    for a in rows:
        if a.status == "pending":  # 待启用: not handed over yet
            continue
        if (a.start_date and a.start_date > end) or (a.end_date and a.end_date < start):
            continue
        owner, user = entities.get(a.owner_entity_id), entities.get(a.user_entity_id)
        who = f"{a.name}（{(owner.short_name or owner.name) if owner else a.owner_entity_id} → {(user.short_name or user.name) if user else a.user_entity_id}）"
        if a.status == "ended" and a.end_date is None:
            hints.append(f"{who} 已标为「已结束」但没填结束日期，本月没算租金：请在资产台账补上退租日期")
            continue
        rent = float(a.intercompany_rent_monthly or 0)
        if rent <= 0:
            hints.append(f"{who} 是集团内部用车但没填月租：无偿使用在税务上有隐性利润分配的风险，请按市场价在资产台账填「集团内部月租」")
            continue
        if a.start_date is None:  # no start = no way to know since when: never rent "for every month in history"
            hints.append(f"{who} 填了集团内部月租，但没填「开始使用（起租）」日期，本月没算租金：请在资产台账补上实际起租日期")
            continue
        a_from, a_to = max(start, a.start_date or start), min(end, a.end_date or end)
        days = (a_to - a_from).days + 1
        full = days == month_days
        warnings = []
        if a.monthly_cost and rent < float(a.monthly_cost):
            warnings.append("月租低于这项资产自己的月度成本：按独立交易原则可能偏低，请用外部报价核对")
        if owner is not None and "rental" not in roles_of(owner):
            warnings.append(f"{owner.name} 的业务角色里没有「租车」：出租是否在它的经营范围内，需确认")
        lines.append({"asset_id": a.id, "asset": a.name, "asset_type": a.asset_type, "plate": _plate(a),
                      "owner": _entity_brief(owner, a.owner_entity_id), "user": _entity_brief(user, a.user_entity_id),
                      "from": a_from, "to": a_to, "days": days, "month_days": month_days, "full_month": full,
                      "rent_monthly": round(rent, 2), "amount": round(rent, 2) if full else round(rent * days / month_days, 2),
                      "warnings": warnings})
    return lines, hints


def _rent_head(v: dict) -> str:
    return " ".join(x for x in ("Kfz-Miete" if v["asset_type"] == "vehicle" else "Miete", v["asset"], v["plate"]) if x)


def _rent_label(v: dict, period: str) -> str:
    """How an asset's rent line on the invoice starts: 'Kfz-Miete <name> <plate> MM/YYYY' for a full month, with the row's own
    days for a pro-rata one ('Kfz-Miete <name> <plate> 01.–14.09.2026'), so in a handover month the line of one row never reads
    as the other row's of the same van (_billed_rent)."""
    when = f"{period[5:]}/{period[:4]}" if v["full_month"] else f"{v['from']:%d.}–{v['to']:%d.%m.%Y}"
    return f"{_rent_head(v)} {when}"


def _rent_invoice_line(v: dict, period: str) -> dict:
    """One invoice line per asset: 'Kfz-Miete <name> <plate> MM/YYYY', or '… 01.–14.09.2026 (anteilig 14/30 Tage)' for a pro-rata
    month. asset_id stays on the line, so the statement knows which asset-month is billed whatever the asset register says later."""
    desc = _rent_label(v, period)
    if v["full_month"]:
        return {"description": desc, "qty": 1, "unit": "Monat", "unit_price": v["amount"], "asset_id": v["asset_id"]}
    return {"description": f"{desc} (anteilig {v['days']}/{v['month_days']} Tage)",
            "qty": 1, "unit": "pauschal", "unit_price": v["amount"], "asset_id": v["asset_id"]}


_TYPED_DAY_DASH = re.compile(r"(?<=\d\.)\s*[-–]\s*(?=\d)")


def _rent_text_matches(desc: str, v: dict, period: str) -> bool:
    """A rent line without asset_id counts for this row only if its text names exactly the row's days: the _rent_label, or the
    older pro-rata form '… MM/YYYY (anteilig d/n Tage, dd.mm.–dd.mm.yyyy)' with the row's own from–to. A full-month label never
    covers a pro-rata row and a pro-rata line never covers a full month or the other part of the month. Typed by hand, the day
    range may use '-' or '–' with spaces around it ('15.-30.09.2026', '15. – 30.09.2026'); only the text after the asset's own
    name and plate is read that way, so a hyphen in the plate stays as it is."""
    head = _rent_head(v)
    if desc.startswith(head + " "):
        desc = f"{head} {_TYPED_DAY_DASH.sub('–', desc[len(head) + 1:])}"
    label = _rent_label(v, period)
    if desc == label or desc.startswith(label + " "):
        return not (v["full_month"] and desc[len(label):].lstrip().startswith("(anteilig"))
    if v["full_month"]:
        return False
    return (desc.startswith(f"{_rent_head(v)} {period[5:]}/{period[:4]} (anteilig ")
            and f"{v['from']:%d.%m.}–{v['to']:%d.%m.%Y})" in desc)


def _billed_rent(db: Session, start: date, end: date, period: str, rentals: list[dict]) -> dict[int, dict]:
    """asset_id → the non-cancelled invoice for exactly this month that already carries the asset's rent line, whoever issued it
    and whoever it went to: by the line's asset_id, or — only for a line without one (typed in by hand in 甲方账单) — by its text,
    which must name exactly this row's days (_rent_text_matches); each such line counts for one row.
    {invoice_id, lender_id, borrower_id (group company of the customer), customer_name}."""
    rows = db.execute(select(Invoice.id, Invoice.entity_id, Invoice.customer_id, Invoice.customer_name, Invoice.lines).where(
        Invoice.kind == "invoice", Invoice.status != "cancelled", or_(Invoice.document_type.is_(None), Invoice.document_type != "proforma"),
        Invoice.period_from == start, Invoice.period_to == end).order_by(Invoice.id)).all()
    if not rows or not rentals:
        return {}
    group_of = dict(db.execute(select(Customer.id, Customer.group_entity_id).where(Customer.id.in_({r[2] for r in rows}))).all())
    by_asset: dict[int, dict] = {}
    by_text: list[tuple[str, dict]] = []
    for inv_id, lender_id, customer_id, customer_name, raw in rows:
        try:
            lines = json.loads(raw or "[]")
        except (TypeError, ValueError):
            continue
        info = {"invoice_id": inv_id, "lender_id": lender_id, "borrower_id": group_of.get(customer_id), "customer_name": customer_name}
        for line in lines if isinstance(lines, list) else []:
            if not isinstance(line, dict):
                continue
            if line.get("asset_id") is not None:   # the line names its asset: never read as another row's by its text
                if isinstance(line["asset_id"], int) and not isinstance(line["asset_id"], bool):
                    by_asset.setdefault(line["asset_id"], info)
            elif str(line.get("description") or "").startswith(("Kfz-Miete", "Miete ")):
                by_text.append((str(line["description"]).strip(), info))
    out: dict[int, dict] = {}
    taken: set[int] = set()
    for v in rentals:
        hit = by_asset.get(v["asset_id"])
        if hit is None:
            i = next((i for i, (desc, _) in enumerate(by_text) if i not in taken and _rent_text_matches(desc, v, period)), None)
            if i is not None:
                taken.add(i)
                hit = by_text[i][1]
        if hit:
            out[v["asset_id"]] = hit
    return out


def asset_invoice_id(db: Session, asset_id: int) -> Optional[int]:
    """The first non-cancelled invoice (any month) with a rent line of this asset (asset_id on the line), else None."""
    rows = db.execute(select(Invoice.id, Invoice.lines).where(
        Invoice.kind == "invoice", Invoice.status != "cancelled", or_(Invoice.document_type.is_(None), Invoice.document_type != "proforma"),
        Invoice.lines.like(f'%"asset_id": {int(asset_id)}%')).order_by(Invoice.id)).all()
    for inv_id, raw in rows:
        try:
            lines = json.loads(raw or "[]")
        except (TypeError, ValueError):
            continue
        if any(isinstance(line, dict) and line.get("asset_id") == asset_id for line in (lines if isinstance(lines, list) else [])):
            return inv_id
    return None


def asset_billed_months(db: Session, asset_id: int) -> list[tuple[int, date, date]]:
    """(invoice_id, first day, last day) of every month whose rent of this asset is on a non-cancelled invoice: a line with its
    asset_id, or a line without one that the statement reads as this row's (_billed_rent, the register as it is now)."""
    rows = db.execute(select(Invoice.id, Invoice.period_from, Invoice.period_to, Invoice.lines).where(
        Invoice.kind == "invoice", Invoice.status != "cancelled", or_(Invoice.document_type.is_(None), Invoice.document_type != "proforma"),
        Invoice.period_from.is_not(None), Invoice.period_to.is_not(None), Invoice.lines.like("%Miete%")).order_by(Invoice.id)).all()
    out: dict[tuple[date, date], int] = {}
    text_months: set[tuple[date, date]] = set()
    for inv_id, first, last, raw in rows:
        try:
            lines = json.loads(raw or "[]")
        except (TypeError, ValueError):
            continue
        for line in lines if isinstance(lines, list) else []:
            if not isinstance(line, dict):
                continue
            if line.get("asset_id") == asset_id:
                out.setdefault((first, last), inv_id)
            elif line.get("asset_id") is None and str(line.get("description") or "").startswith(("Kfz-Miete", "Miete ")):
                text_months.add((first, last))
    entities = None
    for first, last in sorted(text_months - set(out)):
        if month_range(f"{first:%Y-%m}") != (first, last):   # rent is billed per calendar month only
            continue
        entities = entities if entities is not None else {e.id: e for e in db.scalars(select(LegalEntity)).all()}
        rentals, _ = vehicle_rentals(db, first, last, entities)
        hit = _billed_rent(db, first, last, f"{first:%Y-%m}", rentals).get(asset_id)
        if hit:
            out[(first, last)] = hit["invoice_id"]
    return sorted(((inv_id, first, last) for (first, last), inv_id in out.items()), key=lambda x: x[1])


def statement(db: Session, period: str) -> dict:
    """Intra-group leasing, vehicle rent and shared-service fees for the month, per lender → borrower pair."""
    start, end = month_range(period)
    s = settings_store.get_all()
    factor = employer_cost_factor()
    markup = float(s.get("intercompany_markup") or 0.05)
    entities = {e.id: e for e in db.scalars(select(LegalEntity)).all()}
    pe = _package_entity(db)
    rentals, rental_hints = vehicle_rentals(db, start, end, entities)
    billed = _billed_rent(db, start, end, period, rentals)
    rent_by_pair: dict[tuple[int, int], list[dict]] = defaultdict(list)
    for v in rentals:
        b = billed.get(v["asset_id"])
        v["invoice_id"] = b["invoice_id"] if b else None
        if b and (b["lender_id"], b["borrower_id"]) != (v["owner"]["id"], v["user"]["id"]):
            # billed for this month already, to another pair (the register's 所属 / 使用公司 changed afterwards): never twice
            lender = entities.get(b["lender_id"])
            v["warnings"].append(f"这个月的租金已经开在发票 #{b['invoice_id']}（{(lender.short_name or lender.name) if lender else b['lender_id']} → "
                                 f"{b['customer_name'] or '—'}）里，不再计入 {v['owner']['short_name']} → {v['user']['short_name']} 的结算。"
                                 "资产台账在开票后改过所属 / 使用公司：以后交接请给原记录填「结束（退租）」日期，再新建一条")
            continue
        rent_by_pair[(v["owner"]["id"], v["user"]["id"])].append(v)
    pairs: dict[tuple[int, int], dict] = {}
    ts = db.scalars(select(Timesheet).where(Timesheet.approval_status == "booked", Timesheet.source_type == "own",
                                            Timesheet.work_date >= start, Timesheet.work_date <= end,
                                            Timesheet.work_package_id.is_not(None))).all()
    # the lender of an hour is the employer of the contract in force on its work date (contract_coverage.employer_on), not
    # the company recorded on the employee today: a worker who moved to the borrower is its own staff from that day on
    from backend.services.contract_coverage import Employers
    emps = {e.id: e for e in db.scalars(select(Employee).where(Employee.id.in_({t.employee_id for t in ts}))).all()} if ts else {}
    employer = Employers(db, emps)
    for t in ts:
        emp = emps.get(t.employee_id)
        borrower = pe.get(t.work_package_id)
        lender = employer(t.employee_id, t.work_date) if emp is not None else None
        if emp is None or not borrower or not lender or lender == borrower:
            continue
        pair = pairs.setdefault((lender, borrower), {"lender": entity_dict(entities[lender]) if lender in entities else None,
                                                     "borrower": entity_dict(entities[borrower]) if borrower in entities else None,
                                                     "lines": {}, "warnings": []})
        line = pair["lines"].setdefault(emp.id, {"employee_id": emp.id, "name": emp.name, "emp_no": emp.emp_no, "hours": 0.0, "wage": 0.0})
        line["hours"] += float(t.hours or 0)
        line["wage"] += float(t.amount_total or 0)
    out = []
    for (lender_id, borrower_id), pair in pairs.items():
        lender = entities.get(lender_id)
        if lender is None or not entity_dict(lender)["aueg_permit_valid"]:
            pair["warnings"].append(f"{lender.name if lender else lender_id} 没有有效的派遣许可：把员工借给集团其他公司也是派遣，"
                                    "只有「不是为了出借而雇用」的员工才适用集团内例外（§ 1 Abs. 3 Nr. 2 AÜG）。请通过有许可的公司出借，或登记许可")
        lines = []
        for line in pair["lines"].values():
            since = leasing_since(db, line["employee_id"], borrower_id, end)
            months = ((end.year - since.year) * 12 + end.month - since.month) if since else 0
            cost = round(line["wage"] * factor, 2)
            charge = round(cost * (1 + markup), 2)
            lines.append({**line, "hours": round(line["hours"], 2), "wage": round(line["wage"], 2), "cost": cost, "charge": charge,
                          "rate": round(charge / line["hours"], 2) if line["hours"] else None, "since": since, "months": months,
                          "equal_pay_due": months >= EQUAL_PAY_MONTHS, "max_duration_due": months >= MAX_LEASING_MONTHS})
            if months >= MAX_LEASING_MONTHS:
                pair["warnings"].append(f"{line['name']} 已在 {pair['borrower']['short_name'] if pair['borrower'] else borrower_id} 派驻 {months} 个月，"
                                        "超过 18 个月上限：必须换公司或转为借用方直接雇用")
            elif months >= EQUAL_PAY_MONTHS:
                pair["warnings"].append(f"{line['name']} 已派驻 {months} 个月：第 9 个月起要按借用方可比员工的工资（Equal Pay），工时单价请核对")
        out.append({**pair, "lines": sorted(lines, key=lambda x: -x["charge"]), "hours": round(sum(x["hours"] for x in lines), 2),
                    "wage": round(sum(x["wage"] for x in lines), 2), "cost": round(sum(x["cost"] for x in lines), 2),
                    "charge": round(sum(x["charge"] for x in lines), 2),
                    "vehicle_lines": rent_by_pair.pop((lender_id, borrower_id), []),
                    "invoice_id": _existing_invoice(db, lender_id, borrower_id, start, end)})
    # owner → user pairs that only have vehicle rent: same pair key, same invoice (and the same duplicate check) as leasing
    for (owner_id, user_id), vlines in rent_by_pair.items():
        out.append({"lender": entity_dict(entities[owner_id]) if owner_id in entities else None,
                    "borrower": entity_dict(entities[user_id]) if user_id in entities else None,
                    "lines": [], "warnings": [], "hours": 0.0, "wage": 0.0, "cost": 0.0, "charge": 0.0, "vehicle_lines": vlines,
                    "invoice_id": _existing_invoice(db, owner_id, user_id, start, end)})
    for p in out:
        p["rent"] = round(sum(v["amount"] for v in p["vehicle_lines"]), 2)
        p["total"] = round(p["charge"] + p["rent"], 2)  # charge = leasing only; total = what the pair's invoice carries
        missing = [v for v in p["vehicle_lines"] if not v.get("invoice_id")]   # per asset: one van billed does not cover the next
        if p["invoice_id"] and missing:
            p["warnings"].append(f"这个月的内部发票 #{p['invoice_id']} 开的时候还没有车辆租金："
                                 + "、".join(f"「{_rent_label(v, period)}」€{v['amount']:.2f}" for v in missing)
                                 + "。草稿就在「财务中心 › 甲方账单」打开，照这个写法补一行；已开具的另开一张 Kfz-Miete 发票"
                                 "（服务期间填这个月，明细照这个写法），系统据此认出已开票")
    staffed = set(db.scalars(select(Employee.entity_id).where(Employee.entity_id.is_not(None)).distinct()).all())
    providers = [e for e in entities.values() if "shared_services" in roles_of(e) and e.status == "active"]
    fees = []
    if providers:
        provider = providers[0]
        for e in entities.values():
            if e.id != provider.id and e.status == "active" and (e.shared_service_fee_monthly or 0) > 0:
                fees.append({"provider": entity_dict(provider), "payer": entity_dict(e), "fee": round(float(e.shared_service_fee_monthly), 2),
                             "invoice_id": _existing_invoice(db, provider.id, e.id, start, end, shared=True)})
    return {"period": period, "cost_factor": round(factor, 3), "markup": markup, "pairs": sorted(out, key=lambda p: -p["total"]),
            "vehicle_rentals": rentals, "vehicle_hints": rental_hints,
            "shared_services": fees, "tax_treatment": s.get("intercompany_tax_treatment") or "domestic_standard",
            "entities_without_staff": [entity_dict(e) for e in entities.values() if e.id not in staffed]}


def _existing_invoice(db: Session, lender_id: int, borrower_id: int, start: date, end: date, shared: bool = False) -> Optional[int]:
    cust = db.scalar(select(Customer.id).where(Customer.group_entity_id == borrower_id))
    if not cust:
        return None
    tag = "Konzernumlage" if shared else "Konzernüberlassung"
    return db.scalar(select(Invoice.id).where(Invoice.entity_id == lender_id, Invoice.customer_id == cust, Invoice.kind == "invoice",
                                              Invoice.status != "cancelled", Invoice.period_from == start, Invoice.period_to == end,
                                              Invoice.notes.like(f"{tag}%")).limit(1))


def group_customer(db: Session, entity: LegalEntity, created_by: str) -> Customer:
    """The customer record a group company uses when another group company invoices it."""
    c = db.scalar(select(Customer).where(Customer.group_entity_id == entity.id))
    if c is None:
        c = Customer(name=entity.name, address=entity.address, country="DE", vat_id=entity.vat_id, legal_form=entity.legal_form,
                     group_entity_id=entity.id, payment_days=14, is_active=True, notes="集团内部公司（自动创建，用于内部结算）")
        db.add(c)
        db.flush()
    return c


def create_intercompany_invoice(db: Session, period: str, lender_id: int, borrower_id: int, user, shared: bool = False) -> Invoice:
    """A real draft invoice from the statement: lender issues, borrower is the customer. Issued like any invoice."""
    from backend.routers.finance import _totals
    st = statement(db, period)
    start, end = month_range(period)
    lender, borrower = db.get(LegalEntity, lender_id), db.get(LegalEntity, borrower_id)
    if lender is None or borrower is None:
        raise ValueError("公司不存在")
    if shared:
        fee = next((f for f in st["shared_services"] if f["provider"]["id"] == lender_id and f["payer"]["id"] == borrower_id), None)
        if fee is None:
            raise ValueError("这两家公司之间没有共享服务费")
        if fee["invoice_id"]:
            raise ValueError("这个月的共享服务费已经开过发票")
        lines = [{"description": f"Konzernumlage Verwaltungs-, Personal-, Finanz- und IT-Dienstleistungen {period[5:]}/{period[:4]} "
                                 "(Konzerndienstleistungsvertrag)", "qty": 1, "unit": "pauschal", "unit_price": fee["fee"]}]
        note = f"Konzernumlage {period}"
    else:
        pair = next((p for p in st["pairs"] if p["lender"] and p["lender"]["id"] == lender_id and p["borrower"] and p["borrower"]["id"] == borrower_id), None)
        if pair is None:
            raise ValueError("这两家公司之间这个月没有集团内派遣工时，也没有集团内租车")
        if pair["invoice_id"]:
            raise ValueError("这个月的内部结算已经开过发票")
        lines = [{"description": f"Arbeitnehmerüberlassung {l['name']} ({l['emp_no']}) {period[5:]}/{period[:4]}", "qty": l["hours"],
                  "unit": "Std.", "unit_price": l["rate"] or 0} for l in pair["lines"] if l["hours"]]
        rent_lines = [_rent_invoice_line(v, period) for v in pair.get("vehicle_lines", []) if not v.get("invoice_id")]
        if not lines and not rent_lines:
            raise ValueError("这两家公司之间这个月没有可开票的工时或租金")
        # one invoice per pair and month; the note always starts with "Konzernüberlassung" so _existing_invoice finds it
        parts = ([f"Verrechnung zu Vollkosten zzgl. {round(st['markup'] * 100, 1)} % (Konzern-AÜ-Rahmenvertrag)"] if lines else []) + \
                (["Kfz-Miete zum Marktpreis (Rahmenmietvertrag Fahrzeuge)"] if rent_lines else [])
        lines += rent_lines
        note = f"Konzernüberlassung {period} – " + "; ".join(parts)
    customer = group_customer(db, borrower, user.display_name)
    organschaft = st["tax_treatment"] == "no_vat"
    inv = Invoice(entity_id=lender.id, customer_id=customer.id, customer_name=customer.name, customer_address=customer.address,
                  customer_vat_id=customer.vat_id, period_from=start, period_to=end, document_type="service_invoice", supply_type="service",
                  tax_treatment="no_vat" if organschaft else "domestic_standard", vat_rate=0.0 if organschaft else float(settings_store.get("vat_rate") or 0.19),
                  reverse_charge=False, status="draft", created_by=user.display_name, notes=note,
                  tax_explanation="Nicht steuerbarer Innenumsatz (umsatzsteuerliche Organschaft)" if organschaft else None)
    _totals(inv, lines)
    db.add(inv)
    db.flush()
    return inv
