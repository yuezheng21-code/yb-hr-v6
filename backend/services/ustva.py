"""UStVA (Umsatzsteuer-Voranmeldung, § 18 UStG) calculation and warnings per group company."""
from __future__ import annotations

from collections import defaultdict
from datetime import date
import json
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.models.finance import Customer, FinanceDocument, Invoice
from backend.models.settlement import SupplierSettlement
from backend.models.supplier import Supplier
from backend.models.user import User
from backend.services import settings_store

EU_MEMBER_COUNTRY_CODES = {
    "AT", "BE", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "FR", "DE", "GR", "HU", "IE",
    "IT", "LV", "LT", "LU", "MT", "NL", "PL", "PT", "RO", "SK", "SI", "ES", "SE",
}

# Each GmbH is a taxpayer of its own (Unternehmer, § 2 Abs. 1 UStG) and files its own Umsatzsteuer-Voranmeldung
# (§ 18 Abs. 1 UStG). Exception: an umsatzsteuerliche Organschaft (§ 2 Abs. 2 Nr. 2 UStG, UStAE 2.8): the
# Organgesellschaften are then part of the Organträger's business, the Organträger files one return for the whole
# Organkreis and the supplies between its members are nicht steuerbare Innenumsätze. The setting
# intercompany_tax_treatment = no_vat stands for the Organschaft (it also issues the intercompany invoices without VAT,
# services/group.py). Records without a company are never dropped silently: they are listed with counts and amounts.
USTVA_PICK_ENTITY = "每家公司是独立的纳税人，各自申报增值税预申报（UStVA，§ 18 UStG），请先选择公司"
USTVA_ESTIMATE = "预估值，正式申报以税务师 / ELSTER 为准。"
_USTVA_TAXED = ("81", "86", "35")  # output boxes with a tax amount of their own
_USTVA_INPUT_DOCS = ("supplier_invoice", "expense_voucher", "reimbursement_voucher", "commission_invoice", "commission_statement")
_USTVA_RC_HINT = "按账单上客户 USt-IdNr. 的国家前缀判断（没有时按客户资料的国家），需确认"
_USTVA_STD_HINT = "系统设置里的标准税率估算"
# box → (Kennzahl shown, label, hint); the order is the order of the form
_USTVA_ROWS = (
    ("81", "Kz 81", "应税收入 19 %（§ 12 Abs. 1 UStG）", ""),
    ("86", "Kz 86", "应税收入 7 %（§ 12 Abs. 2 UStG）", ""),
    ("35", "Kz 35 / 36", "其他税率的应税收入（净额 Kz 35，税额 Kz 36）", "账单税率既不是 19 % 也不是 7 %，请核对"),
    ("41", "Kz 41", "欧盟内货物交付，客户有 USt-IdNr.（§ 4 Nr. 1 Buchst. b、§ 6a UStG）", "同时要报 ZM（§ 18a UStG）"),
    ("43", "Kz 43", "有进项抵扣权的免税收入：出口货物（§ 4 Nr. 1 Buchst. a、§ 6 UStG）", ""),
    ("exempt", "Kz 43 / 48", "免税收入（按账单上的免税依据归入 Kz 43 或 Kz 48，需确认）", ""),
    ("21", "Kz 21", "给其他欧盟国家企业的服务，收入地在国外（§ 3a Abs. 2、§ 18b Satz 1 Nr. 2 UStG）",
     "同时要报 ZM（§ 18a UStG）；" + _USTVA_RC_HINT),
    ("45", "Kz 45", "其他不征税收入，收入地不在德国（客户在欧盟以外，§ 3a Abs. 2 UStG）", _USTVA_RC_HINT),
    ("60", "Kz 60", "境内反向征收：税由客户缴（§ 13b Abs. 5 UStG）", _USTVA_RC_HINT),
    ("no_vat", "—", "不征税收入（税务处理 no_vat，不填 UStVA）", "需确认是否真的不征税"),
    ("46", "Kz 46 / 47", "收到的欧盟企业服务，税由本公司缴（§ 13b Abs. 1 UStG；净额 Kz 46，税额 Kz 47）", "同额在 Kz 67 抵扣"),
    ("84", "Kz 84 / 85", "收到的其他 § 13b 服务，税由本公司缴（§ 13b Abs. 2 UStG；净额 Kz 84，税额 Kz 85）", "同额在 Kz 67 抵扣"),
)

# warning kind → (record kind, voucher direction or None, label, tax label). Vouchers are split by direction: a receivable
# commission statement carries output tax, a payable voucher input tax (or the § 13b tax, owed and deducted alike)
_USTVA_UNASSIGNED = {
    "invoice": ("invoice", None, "账单未指定开票公司", "销项税"),
    "document": ("document", "payable", "进项凭证未指定所属公司", "进项税 / § 13b 税"),
    "document_receivable": ("document", "receivable", "应收佣金结算单未指定所属公司", "销项税"),
    "supplier_settlement": ("supplier_settlement", None, "供应商结算单分不出公司", "进项税"),
}


def _r(v) -> float:
    return round(float(v or 0), 2)


def _ustva_country(code: Optional[str]) -> str:
    country = str(code or "DE").strip().upper() or "DE"
    return "GR" if country == "EL" else country


def _ustva_invoice_box(inv: Invoice, customer: Optional[Customer]) -> str:
    """The Kennzahl of an issued invoice, from the tax treatment it was issued with (_tax_setup, _invoice_tax_missing).
    Reverse charge: the customer's country from the USt-IdNr. on the invoice (snapshot at issue), else the master data."""
    treatment = inv.tax_treatment or "domestic_standard"
    if inv.reverse_charge or treatment == "reverse_charge":
        vat_id = "".join((inv.customer_vat_id or "").split()).upper()
        country = _ustva_country(vat_id[:2] if len(vat_id) > 2 and vat_id[:2].isalpha() else (customer.country if customer else None))
        if country == "DE":
            return "60"
        if country in EU_MEMBER_COUNTRY_CODES:
            return "41" if (inv.supply_type or "service") == "goods" else "21"
        return "45"
    if treatment in ("intra_community_zero", "export_zero", "exempt", "no_vat"):
        return {"intra_community_zero": "41", "export_zero": "43"}.get(treatment, treatment)
    rate = float(inv.vat_rate or 0)
    return "81" if abs(rate - 0.19) < 1e-6 else "86" if abs(rate - 0.07) < 1e-6 else "35"


def _ustva_settlement_vouchers(db: Session, settlements: list) -> dict[int, FinanceDocument]:
    """Supplier settlements whose subcontractor invoice is also a recorded voucher (any month): the same original invoice
    number (SupplierSettlement.invoice_no = FinanceDocument.source_doc_no, trimmed, as the duplicate check on recording)
    from the same supplier — vouchers carry no supplier id, so the voucher's party is compared, case-insensitively, with the
    settlement's supplier name and the supplier's current name (the mail inbox fills in the latter)."""
    numbers = {(ss.invoice_no or "").strip() for ss in settlements} - {""}
    if not numbers:
        return {}
    by_no: dict[str, list[FinanceDocument]] = defaultdict(list)
    for doc in db.scalars(select(FinanceDocument).where(
            FinanceDocument.doc_type.in_(_USTVA_INPUT_DOCS), FinanceDocument.direction == "payable",
            FinanceDocument.status.in_(("recorded", "paid")), func.trim(FinanceDocument.source_doc_no).in_(sorted(numbers)))
            .order_by(FinanceDocument.id)).all():
        by_no[doc.source_doc_no.strip()].append(doc)
    out = {}
    for ss in settlements:
        supplier = db.get(Supplier, ss.supplier_id)
        names = {(n or "").strip().casefold() for n in (ss.supplier_name, supplier.name if supplier else None)} - {""}
        doc = next((d for d in by_no.get((ss.invoice_no or "").strip(), []) if (d.party_name or "").strip().casefold() in names), None)
        if doc is not None:
            out[ss.id] = doc
    return out


def _ustva_entries(db: Session, period: str, start: date, end: date, replaced: Optional[list] = None) -> list[dict]:
    """Every record of the month that goes into a UStVA, with its company (None = none recorded), box, net and tax:
    issued invoices by issue date (as the DATEV export, stornos included with their negative amounts), recorded vouchers
    by document date, supplier settlements (not draft) of the month with the company of their work packages — except a
    settlement whose invoice is recorded as a voucher (the voucher counts, with its real VAT); those pairs go into
    `replaced`."""
    from backend.models.group import LegalEntity
    from backend.routers.finance import _datev_package_entities, _supplier_settlement_entity
    std = float(settings_store.get("vat_rate") or 0.19)
    out: list[dict] = []
    customers: dict[int, Optional[Customer]] = {}
    for inv in db.scalars(select(Invoice).where(Invoice.invoice_no.isnot(None), Invoice.document_type != "proforma",
                                                Invoice.issue_date >= start, Invoice.issue_date <= end)
                          .order_by(Invoice.invoice_no)).all():
        if inv.customer_id not in customers:
            customers[inv.customer_id] = db.get(Customer, inv.customer_id)
        customer = customers[inv.customer_id]
        box = _ustva_invoice_box(inv, customer)
        sister = customer.group_entity_id if customer is not None else None  # a group company as customer (内部结算)
        cancelled = db.get(Invoice, inv.cancels_id) if inv.cancels_id else None  # a storno: the invoice it cancels
        out.append({"kind": "invoice", "entity_id": inv.entity_id, "box": box, "net": float(inv.net or 0),
                    "tax": float(inv.vat or 0) if box in _USTVA_TAXED else 0.0, "no": inv.invoice_no,
                    "ref": f"{inv.invoice_no} {inv.customer_name}", "internal": sister is not None, "to_entity": sister,
                    "cancels_no": cancelled.invoice_no if cancelled else None, "cancelled": inv.status == "cancelled"})
    # a group company as the party of a voucher: an Innenumsatz under an Organschaft
    names, vat_ids = {}, {}
    for e in db.scalars(select(LegalEntity)).all():
        for name in (e.name, e.short_name):
            if name and name.strip():
                names[name.strip().casefold()] = e.id
        if e.vat_id and e.vat_id.strip():
            vat_ids["".join(e.vat_id.split()).upper()] = e.id
    for doc in db.scalars(select(FinanceDocument).where(
            FinanceDocument.doc_type.in_(_USTVA_INPUT_DOCS), FinanceDocument.status.in_(("recorded", "paid")),
            FinanceDocument.document_date >= start, FinanceDocument.document_date <= end)
            .order_by(FinanceDocument.document_date, FinanceDocument.id)).all():
        sister = vat_ids.get("".join((doc.party_vat_id or "").split()).upper()) or names.get((doc.party_name or "").strip().casefold())
        base = {"kind": "document", "entity_id": doc.entity_id, "no": doc.document_no or str(doc.id), "direction": doc.direction,
                "ref": f"{doc.document_no or doc.id} {doc.party_name}", "internal": sister is not None, "to_entity": None}
        net, vat = float(doc.net or 0), float(doc.vat or 0)
        rc = (doc.tax_treatment or "standard") == "reverse_charge"
        if doc.direction == "payable" and rc:
            # § 13b: the company owes the tax (Kz 47 / 85) and deducts the same amount (Kz 67, § 15 Abs. 1 Satz 1 Nr. 4 UStG)
            country = _ustva_country(doc.party_country)
            out.append({**base, "box": "46" if country != "DE" and country in EU_MEMBER_COUNTRY_CODES else "84",
                        "net": net, "tax": vat if vat > 0 else _r(net * std), "estimated": vat <= 0})
        elif doc.direction == "payable":
            out.append({**base, "box": "66", "net": net, "tax": vat})
        elif doc.direction == "receivable" and doc.doc_type == "commission_statement":  # our commission: an output supply
            if rc:
                country = _ustva_country(doc.party_country)
                out.append({**base, "box": "60" if country == "DE" else "21" if country in EU_MEMBER_COUNTRY_CODES else "45",
                            "net": net, "tax": 0.0})
                continue
            try:
                lines = [(float(l.get("vat_rate") or 0), float(l.get("amount") or 0), float(l.get("vat") or 0))
                         for l in json.loads(doc.lines or "[]")]
            except (TypeError, ValueError, AttributeError):
                lines = [(round(vat / net * 100, 2) if net else 0.0, net, vat)]
            grouped: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0])
            for rate, amount, line_vat in lines:
                box = "81" if abs(rate - 19) < 1e-6 else "86" if abs(rate - 7) < 1e-6 else "35" if rate > 0 else "no_vat"
                grouped[box][0] += amount
                grouped[box][1] += line_vat if box in _USTVA_TAXED else 0.0
            out.extend({**base, "box": box, "net": n, "tax": t} for box, (n, t) in grouped.items())
    package_entity = _datev_package_entities(db)
    settlements = db.scalars(select(SupplierSettlement).where(SupplierSettlement.period == period, SupplierSettlement.status != "draft")
                             .order_by(SupplierSettlement.id)).all()
    vouchers = _ustva_settlement_vouchers(db, settlements)
    for ss in settlements:
        net = float(ss.invoice_amount or ss.total_amount or 0)
        entity_id = _supplier_settlement_entity(db, ss, package_entity)
        doc = vouchers.get(ss.id)
        if doc is not None:  # the same subcontractor invoice: Kz 66 once, from the voucher (never also net × standard rate)
            if replaced is not None:
                replaced.append({"invoice_no": ss.invoice_no.strip(), "settlement": f"{ss.settle_no} {ss.supplier_name}",
                                 "settlement_entity_id": entity_id, "settlement_tax_estimate": _r(net * std),
                                 "voucher": f"{doc.document_no or doc.id} {doc.party_name}", "voucher_entity_id": doc.entity_id,
                                 "voucher_date": doc.document_date.isoformat(), "voucher_tax": _r(float(doc.vat or 0))})
            continue
        out.append({"kind": "supplier_settlement", "entity_id": entity_id, "box": "66",
                    "net": net, "tax": _r(net * std), "no": ss.settle_no, "ref": f"{ss.settle_no} {ss.supplier_name}",
                    "internal": False, "to_entity": None})
    return out


def _ustva_totals(entries: list[dict], organschaft: bool) -> dict:
    """The Kennzahlen of these records. Organschaft: records between group companies are left out (Innenumsätze)."""
    boxes: dict[str, list] = defaultdict(lambda: [0.0, 0.0, 0])
    internal = {"count": 0, "net": 0.0, "tax": 0.0, "items": []}  # records between group companies
    for e in entries:
        if e["internal"]:
            internal["count"] += 1
            internal["net"] += e["net"]
            internal["tax"] += e["tax"]
            internal["items"].append(e["ref"])
            if organschaft:
                continue
        b = boxes["66ss" if e["kind"] == "supplier_settlement" else e["box"]]
        b[0] += e["net"]
        b[1] += e["tax"]
        b[2] += 1
    net = {k: _r(v[0]) for k, v in boxes.items()}
    tax = {k: _r(v[1]) for k, v in boxes.items()}
    g = lambda d, k: d.get(k, 0.0)  # noqa: E731
    kz66_docs, kz66_ss = g(tax, "66"), g(tax, "66ss")
    kz66, kz67 = _r(kz66_docs + kz66_ss), _r(g(tax, "46") + g(tax, "84"))
    output_tax = _r(g(tax, "81") + g(tax, "86") + g(tax, "35") + g(tax, "46") + g(tax, "84"))
    payable = _r(output_tax - kz66 - kz67)
    count = {k: v[2] for k, v in boxes.items()}
    rows = []
    for key, kz, label, hint in _USTVA_ROWS:  # Kz 81 always, the others when there are records
        if key == "81" or count.get(key):
            rows.append({"kz": kz, "label": label, "net": g(net, key),
                         "tax": g(tax, key) if key in _USTVA_TAXED + ("46", "84") else None, "count": count.get(key, 0),
                         "hint": hint})
    rows.append({"kz": "Kz 66", "label": "进项税：其他企业开给本公司的发票（§ 15 Abs. 1 Satz 1 Nr. 1 UStG）", "net": None, "tax": kz66,
                 "count": count.get("66", 0) + count.get("66ss", 0),
                 "hint": f"已登记凭证 {kz66_docs:.2f} € + 供应商结算 {kz66_ss:.2f} €（结算按{_USTVA_STD_HINT}）"})
    if kz67:
        rows.append({"kz": "Kz 67", "label": "进项税：§ 13b 服务的税（§ 15 Abs. 1 Satz 1 Nr. 4 UStG）", "net": None, "tax": kz67,
                     "count": None, "hint": "和 Kz 47 / 85 同额，净效果为零"})
    rows.append({"kz": "Kz 83", "label": "应缴（正数）/ 退税（负数）", "net": None, "tax": payable, "count": None, "hint": "预估"})
    return {
        # the fields of before (one company or no companies)
        "kz81_net": g(net, "81"), "kz81_tax": g(tax, "81"), "kz60_net": g(net, "60"),
        "other_rates_net": g(net, "35"), "other_rates_tax": g(tax, "35"), "kz66_input_tax": kz66, "payable": payable,
        "kz86_net": g(net, "86"), "kz86_tax": g(tax, "86"), "kz41_net": g(net, "41"), "kz43_net": g(net, "43"),
        "kz21_net": g(net, "21"), "kz45_net": g(net, "45"), "exempt_net": g(net, "exempt"), "no_vat_net": g(net, "no_vat"),
        "kz46_net": g(net, "46"), "kz47_tax": g(tax, "46"), "kz84_net": g(net, "84"), "kz85_tax": g(tax, "84"),
        "kz66_documents": kz66_docs, "kz66_supplier_settlements": kz66_ss, "kz67_input_tax": kz67,
        "output_tax": output_tax, "input_tax": _r(kz66 + kz67), "kennzahlen": rows,
        "counts": {"invoices": sum(1 for e in entries if e["kind"] == "invoice"),
                   "finance_documents": len({e["no"] for e in entries if e["kind"] == "document"}),
                   "supplier_settlements": sum(1 for e in entries if e["kind"] == "supplier_settlement")},
        # Organschaft: left out (nicht steuerbare Innenumsätze); otherwise counted like any other invoice / voucher
        "intercompany": {**internal, "net": _r(internal["net"]), "tax": _r(internal["tax"]), "items": internal["items"][:50],
                         "treatment": "excluded" if organschaft else "counted"},
    }


def _ustva_unassigned(entries: list[dict], included: bool, organschaft: bool) -> list[dict]:
    """The records without a company, per kind, with counts and amounts (never dropped silently).
    included: they are in the figures shown (the Organschaft's group total)."""
    out = []
    for kind, (source, direction, label, tax_label) in _USTVA_UNASSIGNED.items():
        rows = [e for e in entries if e["kind"] == source and (direction is None or e.get("direction") == direction)
                and e["entity_id"] is None and not (organschaft and e["internal"])]
        if not rows:
            continue
        items = list(dict.fromkeys(e["ref"] for e in rows))
        if included:
            fix = "已计入集团合计（Organschaft 下 Organträger 为所有公司合并申报），但请补上公司，方便核对和记账。"
        elif organschaft:
            fix = "没有计入这家公司的数字；集团合计（不选公司）里已计入。请补上公司，方便核对和记账。"
        elif kind == "supplier_settlement":
            fix = ("这些结算单的工时没有记在客户合同的工作包上，或同一个月给几家公司干活，系统分不出由哪家公司付款，"
                   "没有计入任何一家公司的预申报。请和税务师确认归属后在那家公司的申报里手工补上（需确认）；以后请把供应商人员的工时记到对应的工作包上。")
        else:
            fix = ("没有计入任何一家公司的预申报。开具 / 登记后不能再改公司（GoBD）：请和税务师确认属于哪家公司，由税务师在那家公司的申报里"
                   "手工补上（需确认）。以后新建时先选公司。")
        out.append({"kind": kind, "label": label, "tax_label": tax_label, "count": len(items),
                    "net": _r(sum(e["net"] for e in rows)), "tax": _r(sum(e["tax"] for e in rows)),
                    "items": items[:50], "included": included, "fix": fix})
    return out


def _ustva_entity_brief(e) -> Optional[dict]:
    return {"id": e.id, "code": e.code, "name": e.name, "short_name": e.short_name or e.name, "status": e.status} if e else None


def compute_ustva(period: str, entity_id: Optional[int], user: User, db: Session) -> dict:
    """增值税预申报预估（UStVA），按公司：每家 GmbH 单独申报（§ 2 Abs. 1、§ 18 UStG），集团内部发票和其他账单一样计税。
    已成立增值税 Organschaft（§ 2 Abs. 2 Nr. 2 UStG；设置 intercompany_tax_treatment = no_vat）时可以不选公司：
    集团合计 = Organträger 的申报，集团公司之间的内部发票（Innenumsätze）不计入。没有公司的记录列在 warnings 里。"""
    from backend.routers.finance import FIN_ROLES, _datev_owns, _datev_scope, _need, _period
    from backend.services.group import active_entities, roles_of
    _need(user, FIN_ROLES)
    start, end = _period(period)
    organschaft = (settings_store.get("intercompany_tax_treatment") or "domestic_standard") == "no_vat"
    actives = active_entities(db)
    multi = len(actives) > 1
    if entity_id is None and multi and not organschaft:
        raise HTTPException(400, USTVA_PICK_ENTITY)
    group_total = entity_id is None and multi  # only with an Organschaft
    scope = None if group_total else _datev_scope(db, entity_id)
    entity = scope["entity"] if scope else None
    replaced: list[dict] = []  # supplier settlements whose invoice is recorded as a voucher: counted once, from the voucher
    entries = _ustva_entries(db, period, start, end, replaced)
    owned = entries if group_total else [e for e in entries if _datev_owns(scope, e["entity_id"])]
    out = {"period": period, "scope": "group" if group_total else "entity" if entity else "all",
           "entity": _ustva_entity_brief(entity), "multi_entity": multi, "organschaft": organschaft,
           **_ustva_totals(owned, organschaft)}
    pairs = [p for p in replaced if group_total or _datev_owns(scope, p["settlement_entity_id"])
             or _datev_owns(scope, p["voucher_entity_id"])]
    out["supplier_settlement_vouchers"] = pairs[:50]
    if pairs:
        kz66 = next(r for r in out["kennzahlen"] if r["kz"] == "Kz 66")
        kz66["hint"] += f"；{len(pairs)} 张供应商结算单的发票已登记为凭证，只按凭证计一次（见下方说明）"
    holdings = [e for e in actives if "holding" in roles_of(e)]
    organtraeger = holdings[0] if len(holdings) == 1 else None
    out["organtraeger"] = _ustva_entity_brief(organtraeger) if organschaft else None
    warnings = _ustva_unassigned(entries, group_total, organschaft) if multi else []
    if organschaft and (settings_store.get("group_structure") or "sisters") == "sisters":
        warnings.append({"kind": "organschaft_sisters", "label": "Organschaft 和集团结构不一致", "count": 0, "items": [],
                         "fix": "系统设置里集团结构是「姐妹公司」（没有控股公司）。增值税 Organschaft 要求 Organträger 在财务上控制"
                                "（持有多数表决权）、在经济和组织上融入其他公司（§ 2 Abs. 2 Nr. 2 UStG、UStAE 2.8），姐妹 GmbH 之间一般不成立。"
                                "请和税务师确认；确认前每家公司应单独申报，intercompany_tax_treatment 应为 domestic_standard（需确认）。"})
    estimated = [e["ref"] for e in owned if e.get("estimated") and not (organschaft and e["internal"])]
    if estimated:
        warnings.append({"kind": "rc_estimated", "label": "§ 13b 进项凭证上没有税额", "count": len(estimated), "items": estimated[:50],
                         "fix": f"这些凭证的税务处理是反向征收（税由本公司缴），凭证上税额为 0，系统按{_USTVA_STD_HINT}了 Kz 47 / 85 和 Kz 67。"
                                "两边同额，不影响应缴金额；税率请和税务师核对（需确认）。"})
    if entity is not None and not organschaft:
        # invoices of a sister company to this one: their VAT is this company's input tax once the invoice is recorded as a
        # voucher (§ 15 Abs. 1 Satz 1 Nr. 1 UStG) — never counted twice, so not before it is recorded
        received = [e for e in entries if e["kind"] == "invoice" and e["to_entity"] == entity.id and e["entity_id"] != entity.id
                    and abs(e["tax"]) > 0.005]
        recorded: dict[str, FinanceDocument] = {}  # original invoice no → this company's (first) voucher of it
        for doc in db.scalars(select(FinanceDocument).where(
                FinanceDocument.entity_id == entity.id, FinanceDocument.doc_type.in_(("supplier_invoice", "commission_invoice")),
                FinanceDocument.status.in_(("recorded", "paid"))).order_by(FinanceDocument.id)).all():
            recorded.setdefault((doc.source_doc_no or "").strip(), doc)
        # an invoice cancelled by a storno and never recorded here needs nothing (not to be recorded any more)
        missing = [e for e in received if not e["cancels_no"] and not e["cancelled"] and e["no"] not in recorded]
        if missing:
            warnings.append({"kind": "intercompany_unrecorded", "label": "姐妹公司开来的内部发票还没登记进项", "count": len(missing),
                             "net": _r(sum(e["net"] for e in missing)), "tax": _r(sum(e["tax"] for e in missing)),
                             "items": [e["ref"] for e in missing][:50],
                             "fix": "这些内部发票的增值税是本公司的进项税，但只有在本公司登记了「供应商进项账单」凭证（原始发票号 = 内部发票号）"
                                    "之后才计入 Kz 66（系统不自动计入，以免重复抵扣）。请在「财务中心 › 费用与票据」新建供应商进项账单并登记。"})
        # a storno of an invoice this company recorded as a voucher: the voucher is corrected (更正凭证, linked to it) — a
        # negative voucher cannot be recorded. Nothing to do when the original was never recorded here
        stornos = [(e, recorded[e["cancels_no"]]) for e in received if e["cancels_no"] and e["cancels_no"] in recorded]
        corrected = set(db.scalars(select(FinanceDocument.corrects_document_id).where(
            FinanceDocument.corrects_document_id.in_(sorted({doc.id for _, doc in stornos})),
            FinanceDocument.status != "cancelled")).all()) if stornos else set()
        stornos = [(e, doc) for e, doc in stornos if doc.id not in corrected]
        if stornos:
            warnings.append({"kind": "intercompany_storno", "label": "姐妹公司冲销了内部发票，本公司的进项凭证要更正",
                             "count": len(stornos), "net": _r(-sum(e["net"] for e, _ in stornos)),
                             "tax": _r(-sum(e["tax"] for e, _ in stornos)), "tax_label": "原凭证里要冲减的进项税",
                             "items": [f"{e['ref']}（冲销 {e['cancels_no']}）→ 凭证 {doc.document_no or doc.id}" for e, doc in stornos][:50],
                             "fix": "开票的姐妹公司已用红字发票（Stornorechnung）冲销了这些内部发票，但本公司已把原发票登记为进项凭证，"
                                    "Kz 66 里仍含原发票的进项税。不要新建负数凭证（凭证不能录负数）：请在「财务中心 › 费用与票据」打开箭头后的"
                                    "原凭证，点「新建更正凭证」，备注写明红字发票号；有了更正凭证，这条提示就不再显示。凭证不能录负数，"
                                    "要从 Kz 66 冲减的进项税请和税务师确认后在申报里手工减掉（需确认）。"})
    out["warnings"] = warnings
    who = (entity.short_name or entity.name) if entity else None
    if group_total:
        ot = f"Organträger「{organtraeger.short_name or organtraeger.name}」" if organtraeger else "Organträger（集团 › 公司 里没有唯一标为「控股」的公司，是哪家需确认）"
        scope_note = (f"已设置增值税 Organschaft（§ 2 Abs. 2 Nr. 2 UStG，系统设置 intercompany_tax_treatment = no_vat）：这里的集团合计就是{ot}"
                      "的预申报，Organgesellschaften 不单独申报；集团公司之间的内部发票是不征税的内部交易（Innenumsätze），不计入。")
    elif organschaft and multi:
        scope_note = (f"已设置增值税 Organschaft：「{who or '本公司'}」的数字只供内部核对，内部发票不计入；"
                      "要申报的是不选公司时的集团合计（Organträger 的申报）。")
    elif who and multi:
        scope_note = f"这是「{who}」自己的预申报（每家 GmbH 是独立的纳税人，§ 2 Abs. 1、§ 18 UStG）；集团内部发票和其他账单一样计税。"
    else:
        scope_note = ""
    out["note"] = (USTVA_ESTIMATE + scope_note + "只含本系统开具的账单（按开票日期）、已登记的凭证（按凭证日期）和已开票的供应商结算，"
                   "不含其他收入与费用。")
    if pairs:
        listed = "；".join(f"结算单 {p['settlement']} = 凭证 {p['voucher']}（原始发票号 {p['invoice_no']}"
                          + ("" if p["voucher_date"][:7] == period else f"，凭证日期 {p['voucher_date']}，在 {p['voucher_date'][:7]} 计入")
                          + "）" for p in pairs[:10])
        out["note"] += (f"同一张分包发票既在供应商结算单上、又登记成了凭证时，Kz 66 只按凭证（实际税额）计一次，结算单不再按标准税率估算：{listed}"
                        + (f" 等 {len(pairs)} 张。" if len(pairs) > 10 else "。"))
    return out
