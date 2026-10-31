"""集团公司：抬头 / 编号 / DATEV 客户号按公司取；集团内派遣识别与月度内部结算。

内部结算（Verrechnung）按独立交易原则（arm's length）：
  集团内派遣  出借方（有派遣许可的公司）→ 借用方：工时 × 小时成本 × (1 + 雇主附加成本率) × (1 + 加价率)
  共享服务    提供行政 / 人事 / 财务 / IT 的公司 → 各公司：固定月费（在公司资料里设置），应有书面协议和成本依据
两家公司之间的结算单可以一键生成为正式发票（开票公司 = 出借方，客户 = 借用方的客户档案），走正常的编号、PDF、DATEV。
"""
from __future__ import annotations

import json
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


def entity_dict(e: LegalEntity) -> dict:
    d = {c.name: getattr(e, c.name) for c in LegalEntity.__table__.columns}
    d["register_no"] = e.register
    d["roles"] = roles_of(e)
    d["role_labels"] = [ROLES[r] for r in d["roles"]]
    d["aueg_permit_valid"] = bool(e.aueg_permit_no and (e.aueg_permit_unlimited or (e.aueg_permit_until and e.aueg_permit_until >= date.today())))
    return d


def active_entities(db: Session) -> list[LegalEntity]:
    return db.scalars(select(LegalEntity).where(LegalEntity.status == "active").order_by(LegalEntity.id)).all()


def has_entities(db: Session) -> bool:
    return db.scalar(select(LegalEntity.id).limit(1)) is not None


def company_for(db: Optional[Session], entity_id: Optional[int]) -> dict:
    """Letterhead / tax data as the finance code expects it (company_* keys): the entity's data where set,
    the global settings for everything else (time zone, DATEV adviser number, wage types …)."""
    base = settings_store.get_all()
    if db is None or not entity_id:
        return base
    e = db.get(LegalEntity, entity_id)
    if e is None:
        return base
    out = dict(base)
    for key, value in (("company_name", e.name), ("company_address", e.address), ("company_representative", e.representative),
                       ("company_email", e.email), ("company_phone", e.phone), ("company_tax_number", e.tax_number),
                       ("company_vat_id", e.vat_id), ("company_register", e.register), ("company_bank", e.bank),
                       ("company_iban", e.iban), ("company_bic", e.bic), ("datev_mandant_nr", e.datev_mandant_nr)):
        if value:
            out[key] = value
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


def leasing_since(db: Session, employee_id: int, borrower_entity_id: int, upto: date) -> Optional[date]:
    """First day of the employee's current run of assignments on the borrower's packages (gap ≤ 3 months counts as continuous,
    as the AÜG does for the maximum leasing period)."""
    pe = _package_entity(db)
    rows = sorted((a.effective_from, a.effective_until) for a in db.scalars(select(WorkAssignment).where(
        WorkAssignment.employee_id == employee_id, WorkAssignment.status.in_(["planned", "active", "completed"]),
        WorkAssignment.effective_from <= upto)).all() if pe.get(a.work_package_id) == borrower_entity_id)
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


def statement(db: Session, period: str) -> dict:
    """Intra-group leasing and shared-service fees for the month, per lender → borrower pair."""
    start, end = month_range(period)
    s = settings_store.get_all()
    factor = 1 + float(s.get("social_rate") or 0) + float(s.get("vacation_rate") or 0) + float(s.get("sick_rate") or 0)
    markup = float(s.get("intercompany_markup") or 0.05)
    entities = {e.id: e for e in db.scalars(select(LegalEntity)).all()}
    pe = _package_entity(db)
    emps = {e.id: e for e in db.scalars(select(Employee).where(Employee.entity_id.is_not(None))).all()}
    pairs: dict[tuple[int, int], dict] = {}
    ts = db.scalars(select(Timesheet).where(Timesheet.approval_status == "booked", Timesheet.source_type == "own",
                                            Timesheet.work_date >= start, Timesheet.work_date <= end,
                                            Timesheet.work_package_id.is_not(None))).all()
    for t in ts:
        emp = emps.get(t.employee_id)
        borrower = pe.get(t.work_package_id)
        if emp is None or not borrower or emp.entity_id == borrower:
            continue
        pair = pairs.setdefault((emp.entity_id, borrower), {"lender": entity_dict(entities[emp.entity_id]) if emp.entity_id in entities else None,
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
                    "invoice_id": _existing_invoice(db, lender_id, borrower_id, start, end)})
    providers = [e for e in entities.values() if "shared_services" in roles_of(e) and e.status == "active"]
    fees = []
    if providers:
        provider = providers[0]
        for e in entities.values():
            if e.id != provider.id and e.status == "active" and (e.shared_service_fee_monthly or 0) > 0:
                fees.append({"provider": entity_dict(provider), "payer": entity_dict(e), "fee": round(float(e.shared_service_fee_monthly), 2),
                             "invoice_id": _existing_invoice(db, provider.id, e.id, start, end, shared=True)})
    return {"period": period, "cost_factor": round(factor, 3), "markup": markup, "pairs": sorted(out, key=lambda p: -p["charge"]),
            "shared_services": fees, "tax_treatment": s.get("intercompany_tax_treatment") or "domestic_standard",
            "entities_without_staff": [entity_dict(e) for e in entities.values() if not any(x.entity_id == e.id for x in emps.values())]}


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
            raise ValueError("这两家公司之间这个月没有集团内派遣工时")
        if pair["invoice_id"]:
            raise ValueError("这个月的内部结算已经开过发票")
        lines = [{"description": f"Arbeitnehmerüberlassung {l['name']} ({l['emp_no']}) {period[5:]}/{period[:4]}", "qty": l["hours"],
                  "unit": "Std.", "unit_price": l["rate"] or 0} for l in pair["lines"] if l["hours"]]
        note = f"Konzernüberlassung {period} – Verrechnung zu Vollkosten zzgl. {round(st['markup'] * 100, 1)} % (Konzern-AÜ-Rahmenvertrag)"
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
