"""现金账规则（Kassenbuch nach GoBD）。

- 流水只增不改：记错了冲销（反向流水），原记录保留并标记被冲销。
- 每个现金箱连续编号；按日期记账，余额在任何一天都不能为负（现金不可能是负数）。
- 日结点钞后，当天及之前的日子关闭，不能再补记，只能在之后冲销。
- 关联财务凭证的现金收付：应付凭证（费用、报销、供应商、退款）付现金 → 凭证标记已付；
  冲销这笔流水 → 凭证回到已登记（未付）。现金收据（客户付现金）→ 流水记现金收入。
"""
from __future__ import annotations

import json
import math
import re
from datetime import date
from typing import Any, Optional

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.models.cash import CashBox, CashCount, CashEntry
from backend.models.finance import FinanceDocument, Payslip
from backend.services.access import business_date

# key: (方向 in/out/None=双向, 中文, 德文)
CATEGORIES: dict[str, tuple[Optional[str], str, str]] = {
    "expense": ("out", "零星费用", "Ausgabe"),
    "advance": ("out", "工资预支", "Vorschuss"),
    "wage_cash": ("out", "现金发工资", "Lohnauszahlung bar"),
    "bank_deposit": ("out", "存入银行", "Bankeinzahlung"),
    "document_payment": ("out", "凭证付款", "Zahlung Beleg"),
    "other_out": ("out", "其他支出", "Sonstige Ausgabe"),
    "bank_withdrawal": ("in", "从银行取现", "Bankabhebung"),
    "advance_return": ("in", "预支归还", "Rückzahlung Vorschuss"),
    "document_receipt": ("in", "收据收款", "Einnahme Quittung"),
    "other_in": ("in", "其他收入", "Sonstige Einnahme"),
    "difference": (None, "点钞差异", "Kassendifferenz"),
}
SYSTEM_CATEGORIES = {"difference"}
NEEDS_RECEIPT = {"expense", "other_out", "other_in"}
NEEDS_EMPLOYEE = {"advance", "wage_cash", "advance_return"}
NEEDS_DOCUMENT = {"document_payment", "document_receipt"}
DENOMINATIONS = ["500", "200", "100", "50", "20", "10", "5", "2", "1", "0.5", "0.2", "0.1", "0.05", "0.02", "0.01"]
ADVANCE_LABEL = "Verrechnung Vorschuss / 预支扣回"


def money(value: Any, what: str = "金额") -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise HTTPException(400, f"{what}必须是数字")
    if not math.isfinite(v) or v <= 0:
        raise HTTPException(400, f"{what}必须大于 0")
    if abs(round(v, 2) - v) > 1e-9:
        raise HTTPException(400, f"{what}最多两位小数")
    if v > 1_000_000:
        raise HTTPException(400, f"{what}过大")
    return round(v, 2)


def signed(e: CashEntry) -> float:
    return e.amount if e.direction == "in" else -e.amount


def entries(db: Session, box: CashBox) -> list[CashEntry]:
    return db.scalars(select(CashEntry).where(CashEntry.box_id == box.id).order_by(CashEntry.entry_date, CashEntry.seq)).all()


def balance(db: Session, box: CashBox, upto: Optional[date] = None) -> float:
    total = float(box.opening_balance or 0)
    for e in entries(db, box):
        if upto is None or e.entry_date <= upto:
            total += signed(e)
    return round(total, 2)


def closed_until(db: Session, box: CashBox) -> Optional[date]:
    return db.scalar(select(func.max(CashCount.count_date)).where(CashCount.box_id == box.id))


def lock_box(db: Session, box_id: int) -> CashBox:
    box = db.scalar(select(CashBox).where(CashBox.id == box_id).with_for_update())
    if box is None:
        raise HTTPException(404, "现金箱不存在")
    return box


def _lowest_after(db: Session, box: CashBox, entry_date: date, delta: float) -> float:
    """Lowest end-of-day balance from entry_date on, with the new movement added that day."""
    days: dict[date, float] = {}
    for e in entries(db, box):
        days[e.entry_date] = days.get(e.entry_date, 0.0) + signed(e)
    days[entry_date] = days.get(entry_date, 0.0) + delta
    running, lowest = float(box.opening_balance or 0), math.inf
    for d in sorted(days):
        running += days[d]
        if d >= entry_date:
            lowest = min(lowest, running)
    return round(lowest, 2)


def book(db: Session, box: CashBox, *, entry_date: date, direction: str, amount: Any, category: str,
         description: str, user_name: str, counterparty: Optional[str] = None, employee_id: Optional[int] = None,
         finance_document_id: Optional[int] = None, vat_rate: float = 0.0, receipt_file_ids: Optional[list[int]] = None,
         no_receipt_reason: Optional[str] = None, storno_of_id: Optional[int] = None, system: bool = False) -> CashEntry:
    """The only way money enters or leaves a cash box. The box must be locked by the caller (lock_box)."""
    if box.status != "active":
        raise HTTPException(400, f"现金箱 {box.name} 已停用")
    if direction not in {"in", "out"}:
        raise HTTPException(400, "方向必须是 in（收入）或 out（支出）")
    if category not in CATEGORIES or (category in SYSTEM_CATEGORIES and not system):
        raise HTTPException(400, "现金类别无效")
    want = CATEGORIES[category][0]
    if want and want != direction and storno_of_id is None:
        raise HTTPException(400, f"「{CATEGORIES[category][1]}」只能是{'收入' if want == 'in' else '支出'}")
    amount = money(amount)
    description = (description or "").strip()
    if not description:
        raise HTTPException(400, "请写明用途 / 摘要")
    if storno_of_id is None:
        if category in NEEDS_EMPLOYEE and not employee_id:
            raise HTTPException(400, f"「{CATEGORIES[category][1]}」必须选择员工")
        if category in NEEDS_DOCUMENT and not finance_document_id:
            raise HTTPException(400, f"「{CATEGORIES[category][1]}」必须关联财务凭证")
        if category in NEEDS_RECEIPT and not receipt_file_ids and not (no_receipt_reason or "").strip():
            raise HTTPException(400, "请拍照上传收据；没有收据时写明原因（作为自制凭证 Eigenbeleg）")
    today = business_date()
    if entry_date > today:
        raise HTTPException(400, "不能预记以后日期的现金流水")
    if entry_date < box.opening_date:
        raise HTTPException(400, f"日期早于现金箱启用日 {box.opening_date:%d.%m.%Y}")
    closed = closed_until(db, box)
    if closed and entry_date <= closed:
        raise HTTPException(400, f"{closed:%d.%m.%Y} 及之前已日结点钞，不能再补记；请记在今天，或冲销后重记")
    delta = amount if direction == "in" else -amount
    if delta < 0:
        lowest = _lowest_after(db, box, entry_date, delta)
        if lowest < -0.004:
            raise HTTPException(400, f"现金不够：这笔支出会让 {box.name} 的余额变成 {lowest:.2f} €。"
                                     "先记收入（如从银行取现），或检查是否漏记")
    seq = int(db.scalar(select(func.max(CashEntry.seq)).where(CashEntry.box_id == box.id)) or 0) + 1
    entry = CashEntry(
        box_id=box.id, seq=seq, entry_no=f"KB-{box.code}-{seq:05d}", entry_date=entry_date, direction=direction,
        amount=amount, category=category, description=description[:300], counterparty=(counterparty or "").strip()[:150] or None,
        employee_id=employee_id, finance_document_id=finance_document_id, vat_rate=float(vat_rate or 0),
        receipt_file_ids=json.dumps(receipt_file_ids or []), no_receipt_reason=(no_receipt_reason or "").strip()[:300] or None,
        storno_of_id=storno_of_id, created_by=user_name,
    )
    db.add(entry)
    db.flush()
    return entry


def live_document_entry(db: Session, doc_id: int) -> Optional[CashEntry]:
    return db.scalar(select(CashEntry).where(CashEntry.finance_document_id == doc_id, CashEntry.storno_of_id.is_(None),
                                             CashEntry.cancelled_by_id.is_(None)))


def book_document(db: Session, box_id: int, doc: FinanceDocument, entry_date: date, user_name: str) -> CashEntry:
    """Cash side of a finance document: paying a payable voucher, or the cash of a receipt."""
    if doc.payment_method != "cash":
        raise HTTPException(400, "这张凭证的付款方式不是现金")
    if live_document_entry(db, doc.id):
        raise HTTPException(400, "这张凭证已经记过现金账")
    box = lock_box(db, box_id)
    # each company's cash book holds only its own payments (§ 238 Abs. 1 HGB, § 146 Abs. 1 AO): the DATEV entry follows
    # the box's company, so a box of another company would book this voucher into the wrong Mandant
    if (box.entity_id or None) != (doc.entity_id or None):
        from backend.models.group import LegalEntity
        from backend.services.group import active_entities
        if (box.entity_id and doc.entity_id) or len(active_entities(db)) > 1:
            def name(eid: Optional[int]) -> str:
                e = db.get(LegalEntity, eid) if eid else None
                return (e.short_name or e.name) if e else (f"#{eid}" if eid else "未指定公司")
            # a voucher recorded before vouchers had a company can no longer get one: say how it can still be paid.
            # A new box only pays it when it opens on or before the payment date and holds the cash (book())
            new_box = (f"新建时「启用日期」要填收付日期 {entry_date:%d.%m.%Y} 当天或更早，否则会提示日期早于启用日" +
                       ("" if doc.direction == "receivable" else
                        "；付款前先把现金记进去（「期初余额」填箱里实有的现金，或先记一笔收入，如从银行取现），否则会提示现金不够"))
            way_out = (f"请选这家公司的现金箱；还没有的话，到「现金账」给这家公司建一个现金箱（{new_box}），或改用银行转账" if doc.entity_id else
                       "草稿请先在凭证里选公司；已登记的凭证（多半是凭证还不分公司时登记的）不能再改公司，只能从不选公司的现金箱收付："
                       f"到「现金账」新建一个不选公司的现金箱（{new_box}）。这张凭证和这笔现金在 DATEV 检查里都列在「未指定公司」，"
                       "请交给税务师手工记到对的公司")
            raise HTTPException(400, f"现金箱「{box.name}」属于「{name(box.entity_id)}」，这张凭证属于「{name(doc.entity_id)}」："
                                     f"每家公司的现金账只能记自己的收付，否则 DATEV 会记到别的公司。{way_out}")
    if doc.direction == "receivable":
        return book(db, box, entry_date=entry_date, direction="in", amount=doc.gross, category="document_receipt",
                    description=f"{doc.document_no or ''} {doc.party_name}".strip(), counterparty=doc.party_name,
                    finance_document_id=doc.id, employee_id=doc.employee_id, user_name=user_name)
    return book(db, box, entry_date=entry_date, direction="out", amount=doc.gross, category="document_payment",
                description=f"{doc.document_no or ''} {doc.category or ''} {doc.party_name}".strip(), counterparty=doc.party_name,
                finance_document_id=doc.id, employee_id=doc.employee_id, user_name=user_name)


def storno(db: Session, entry: CashEntry, reason: str, user_name: str) -> CashEntry:
    reason = (reason or "").strip()
    if len(reason) < 2:
        raise HTTPException(400, "请写明冲销原因")
    if entry.storno_of_id:
        raise HTTPException(400, "这是一笔冲销记录，不能再冲销；如需要请重新记一笔")
    if entry.cancelled_by_id:
        raise HTTPException(400, "这笔已经冲销过了")
    if entry.category in SYSTEM_CATEGORIES:
        raise HTTPException(400, "点钞差异不能冲销；下次点钞时会重新对账")
    box = lock_box(db, entry.box_id)
    reverse = book(db, box, entry_date=business_date(), direction="out" if entry.direction == "in" else "in",
                   amount=entry.amount, category=entry.category, description=f"Storno {entry.entry_no}: {reason}",
                   counterparty=entry.counterparty, employee_id=entry.employee_id, finance_document_id=entry.finance_document_id,
                   vat_rate=entry.vat_rate, storno_of_id=entry.id, user_name=user_name)
    entry.cancelled_by_id = reverse.id
    entry.storno_reason = reason[:300]
    if entry.finance_document_id:
        doc = db.get(FinanceDocument, entry.finance_document_id)
        if doc is not None and doc.direction == "payable" and doc.status == "paid":
            doc.status, doc.paid_at = "recorded", None
    return reverse


def count(db: Session, box: CashBox, count_date: date, counted: Optional[float], denominations: Optional[dict],
          note: Optional[str], user_name: str) -> CashCount:
    """Kassensturz: count the cash, compare with the book, book any difference, close the day."""
    if count_date > business_date():
        raise HTTPException(400, "不能给以后的日期点钞")
    closed = closed_until(db, box)
    if closed and count_date <= closed:
        raise HTTPException(400, f"{closed:%d.%m.%Y} 已经点过钞；每天日结一次")
    last = db.scalar(select(func.max(CashEntry.entry_date)).where(CashEntry.box_id == box.id))
    if last and count_date < last:
        raise HTTPException(400, f"{last:%d.%m.%Y} 还有流水，点钞日期不能早于最后一笔流水")
    clean: dict[str, int] = {}
    if denominations:
        for k, v in denominations.items():
            key = str(k).strip().replace(",", ".")
            key = key.rstrip("0").rstrip(".") if "." in key else key
            key = "0" + key if key.startswith(".") else key
            if key not in DENOMINATIONS:
                raise HTTPException(400, f"面额 {k} 无效")
            try:
                n = int(v or 0)
            except (TypeError, ValueError):
                raise HTTPException(400, f"面额 {k} 的张数必须是整数")
            if n < 0 or n > 100000:
                raise HTTPException(400, f"面额 {k} 的张数无效")
            if n:
                clean[key] = n
        total = round(sum(float(k) * n for k, n in clean.items()), 2)
        if counted is not None and abs(float(counted) - total) > 0.004:
            raise HTTPException(400, f"按面额合计是 {total:.2f} €，与填写的 {float(counted):.2f} € 不一致")
        counted = total
    if counted is None:
        raise HTTPException(400, "请填写清点金额或各面额张数")
    counted = round(float(counted), 2)
    if not math.isfinite(counted) or counted < 0:
        raise HTTPException(400, "清点金额不能为负")
    book_balance = balance(db, box, count_date)
    diff = round(counted - book_balance, 2)
    note = (note or "").strip()
    if abs(diff) >= 0.005 and len(note) < 2:
        raise HTTPException(400, f"清点 {counted:.2f} €，账面 {book_balance:.2f} €，差 {diff:+.2f} €：请写明差异原因")
    row = CashCount(box_id=box.id, count_date=count_date, book_balance=book_balance, counted=counted, difference=diff,
                    denominations=json.dumps(clean) if clean else None, note=note[:300] or None, counted_by=user_name)
    if abs(diff) >= 0.005:
        e = book(db, box, entry_date=count_date, direction="in" if diff > 0 else "out", amount=abs(diff), category="difference",
                 description=f"Kassendifferenz {count_date:%d.%m.%Y}: {note}", user_name=user_name, system=True)
        row.difference_entry_id = e.id
    db.add(row)
    db.flush()
    return row


# ── 工人预支 ───────────────────────────────────────────────────────────────
def advance_totals(db: Session, employee_ids: Optional[list[int]] = None) -> dict[int, dict]:
    """Per employee: paid out as advance, paid back in cash, recovered on payslips, still open."""
    out: dict[int, dict] = {}
    stmt = select(CashEntry).where(CashEntry.category.in_(["advance", "advance_return"]), CashEntry.employee_id.is_not(None))
    if employee_ids is not None:
        stmt = stmt.where(CashEntry.employee_id.in_(employee_ids))
    for e in db.scalars(stmt).all():
        row = out.setdefault(e.employee_id, {"given": 0.0, "returned": 0.0, "deducted": 0.0, "deductions": []})
        if e.category == "advance":
            row["given"] += e.amount if e.direction == "out" else -e.amount
        else:
            row["returned"] += e.amount if e.direction == "in" else -e.amount
    stmt = select(Payslip)
    if employee_ids is not None:
        stmt = stmt.where(Payslip.employee_id.in_(employee_ids))
    elif out:
        stmt = stmt.where(Payslip.employee_id.in_(list(out)))
    else:
        return out
    for s in db.scalars(stmt).all():
        for o in json.loads(s.other_deductions or "[]"):
            if o.get("advance"):
                row = out.setdefault(s.employee_id, {"given": 0.0, "returned": 0.0, "deducted": 0.0, "deductions": []})
                row["deducted"] += float(o.get("amount") or 0)
                row["deductions"].append({"period": s.period, "slip_no": s.slip_no, "amount": round(float(o.get("amount") or 0), 2),
                                          "status": s.status})
    for row in out.values():
        for k in ("given", "returned", "deducted"):
            row[k] = round(row[k], 2)
        row["open"] = round(row["given"] - row["returned"] - row["deducted"], 2)
    return out


def advance_open_by_employer(db: Session, employee_id: int) -> dict[Optional[int], float]:
    """The employee's open advance per group company (legal_entities.id, None = no company known). An advance and its cash
    repayment belong to the company of the cash box that booked them, for a box without a company to the employer on the
    advance date (contract_coverage.employer_on); a recovery on a payslip to that payslip's company (its entity_id, for a
    payslip from before that the company recorded on the employee), unless the line names the company whose advance it
    recovers (advance_entity_id: another group company's box paid it and the two settle it between them — Verrechnung,
    cash.deduct_advance; None = an advance without any company). Each employer recovers its own advances on its own
    payslip, also from a former employee who now works for another GmbH; only an advance another company's box paid to
    someone it never employed is recovered on the employer's payslip, and stays that company's advance here."""
    from backend.models.employee import Employee
    from backend.services.contract_coverage import Employers
    employer = Employers(db, [employee_id])
    out: dict[Optional[int], float] = {}
    for e, box_entity in db.execute(select(CashEntry, CashBox.entity_id).join(CashBox, CashBox.id == CashEntry.box_id).where(
            CashEntry.employee_id == employee_id, CashEntry.category.in_(["advance", "advance_return"]))).all():
        company = box_entity if box_entity is not None else employer(employee_id, e.entry_date)
        paid_out = (e.direction == "out") if e.category == "advance" else (e.direction != "in")
        out[company] = out.get(company, 0.0) + (e.amount if paid_out else -e.amount)
    emp = db.get(Employee, employee_id)
    for s in db.scalars(select(Payslip).where(Payslip.employee_id == employee_id)).all():
        slip_company = s.entity_id if s.entity_id is not None else (emp.entity_id if emp is not None else None)
        for o in json.loads(s.other_deductions or "[]"):
            if o.get("advance") and float(o.get("amount") or 0):
                company = o["advance_entity_id"] if "advance_entity_id" in o else slip_company
                out[company] = out.get(company, 0.0) - float(o.get("amount") or 0)
    return {k: round(v, 2) for k, v in out.items()}


# ── DATEV ─────────────────────────────────────────────────────────────────
def validate_cash_accounts(value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        raise ValueError("datev_cash_accounts 必须是 {类别: 科目号}")
    clean = {}
    for k, v in value.items():
        if k not in CATEGORIES or k in NEEDS_DOCUMENT:
            raise ValueError(f"现金类别 {k} 不需要（或不支持）单独科目")
        account = str(v or "").strip()
        if not account:
            continue
        if not re.fullmatch(r"[1-9]\d{0,7}", account):
            raise ValueError(f"现金类别 {k} 的科目号无效")
        clean[k] = account
    return clean


def datev_cash_bookings(db: Session, start: date, end: date, accounts: dict, kreditor_start: int) -> tuple[list[dict], list[str], int]:
    """Bookings for the cash book. Receipts are already booked from the receipt itself (debit cash, credit debtor);
    a paid payable voucher is booked here as debit creditor, credit cash; everything else against its category account."""
    out, missing, n = [], [], 0
    boxes = {b.id: b for b in db.scalars(select(CashBox)).all()}
    for e in db.scalars(select(CashEntry).where(CashEntry.entry_date >= start, CashEntry.entry_date <= end)
                        .order_by(CashEntry.entry_date, CashEntry.id)).all():
        if e.category == "document_receipt":
            continue
        n += 1
        box = boxes.get(e.box_id)
        if not box or not box.datev_account:
            missing.append(f"{e.entry_no}: 现金箱 {box.code if box else e.box_id} 没有设置 DATEV 现金科目")
            continue
        if e.category == "document_payment":
            out.append({"amount": e.amount if e.direction == "out" else -e.amount, "konto": str(kreditor_start + e.finance_document_id),
                        "gegenkonto": box.datev_account, "bu": "", "belegdatum": e.entry_date, "beleg1": e.entry_no,
                        "beleg2": "", "text": e.description[:60]})
            continue
        account = (accounts or {}).get(e.category)
        if not account:
            missing.append(f"{e.entry_no}: 现金类别 {e.category}（{CATEGORIES[e.category][1]}）没有设置科目 datev_cash_accounts")
            continue
        out.append({"amount": e.amount if e.direction == "in" else -e.amount, "konto": box.datev_account, "gegenkonto": account,
                    "bu": "", "belegdatum": e.entry_date, "beleg1": e.entry_no, "beleg2": "", "text": e.description[:60]})
    return out, missing, n
