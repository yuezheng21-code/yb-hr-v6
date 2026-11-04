"""现金账 /api/v1/cash

现金箱    /boxes                 财务建箱（保管人、所在仓库、DATEV 现金科目、期初余额）
流水      /boxes/{id}/entries    保管人或财务记收入 / 支出（拍收据）；/entries/{id}/storno 冲销
点钞日结  /boxes/{id}/counts     按面额清点，差额写原因自动记账，当天关闭
预支      /advances              工人预支未结清金额；/advances/{employee_id}/deduct 写进工资条扣回
导出      /boxes/{id}/kassenbuch.csv   给税务师的现金账（含每天余额）
"""
from __future__ import annotations

import csv
import io
import json
from datetime import date, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.audit_log import AuditLog
from backend.models.cash import CashBox, CashCount, CashEntry
from backend.models.employee import Employee
from backend.models.finance import FinanceDocument, Payslip
from backend.models.personnel import FileBlob
from backend.models.user import User
from backend.services import cash as C
from backend.services.access import business_date, require_global_roles
from backend.services.file_store import file_response, store_upload

router = APIRouter(prefix="/api/v1/cash", tags=["cash"])

FIN = {"admin", "fin"}
PAYROLL = {"admin", "fin", "hr"}


def _is_fin(user: User) -> bool:
    try:
        require_global_roles(user, FIN)
        return True
    except HTTPException:
        return False


def _box_for(db: Session, user: User, box_id: int) -> CashBox:
    box = db.get(CashBox, box_id)
    if box is None:
        raise HTTPException(404, "现金箱不存在")
    if not (_is_fin(user) or (box.custodian_username and box.custodian_username == user.username)):
        raise HTTPException(403, "只有财务和这个现金箱的保管人可以查看和记账")
    return box


def _audit(db: Session, user: User, action: str, target: str, detail: str) -> None:
    db.add(AuditLog(username=user.username, user_display=user.display_name, action=action,
                    target_table="cash", target_id=target, detail=detail[:500]))


def _box_dict(db: Session, b: CashBox) -> dict:
    last = db.scalar(select(CashCount).where(CashCount.box_id == b.id).order_by(CashCount.count_date.desc()).limit(1))
    bal = C.balance(db, b)
    custodian = db.scalar(select(User.display_name).where(User.username == b.custodian_username)) if b.custodian_username else None
    return {"id": b.id, "code": b.code, "name": b.name, "warehouse_code": b.warehouse_code, "entity_id": b.entity_id,
            "custodian_username": b.custodian_username, "custodian_name": custodian, "datev_account": b.datev_account,
            "opening_balance": b.opening_balance, "opening_date": b.opening_date, "max_balance": b.max_balance,
            "status": b.status, "balance": bal, "over_limit": bool(b.max_balance and bal > b.max_balance),
            "last_count_date": last.count_date if last else None, "last_difference": last.difference if last else None,
            "today_counted": bool(last and last.count_date == business_date())}


def _entry_dict(e: CashEntry, names: dict[int, str]) -> dict:
    return {"id": e.id, "entry_no": e.entry_no, "seq": e.seq, "entry_date": e.entry_date, "direction": e.direction,
            "amount": e.amount, "signed": C.signed(e), "category": e.category, "category_label": C.CATEGORIES[e.category][1],
            "description": e.description, "counterparty": e.counterparty, "employee_id": e.employee_id,
            "employee_name": names.get(e.employee_id), "finance_document_id": e.finance_document_id,
            "receipt_file_ids": json.loads(e.receipt_file_ids or "[]"), "no_receipt_reason": e.no_receipt_reason,
            "storno_of_id": e.storno_of_id, "cancelled_by_id": e.cancelled_by_id, "storno_reason": e.storno_reason,
            "created_by": e.created_by, "created_at": e.created_at}


@router.get("/meta")
def meta(user: User = Depends(get_current_user)):
    return {"categories": [{"key": k, "direction": d, "label": zh, "label_de": de, "system": k in C.SYSTEM_CATEGORIES,
                            "needs_receipt": k in C.NEEDS_RECEIPT, "needs_employee": k in C.NEEDS_EMPLOYEE,
                            "needs_document": k in C.NEEDS_DOCUMENT}
                           for k, (d, zh, de) in C.CATEGORIES.items()],
            "denominations": C.DENOMINATIONS, "is_fin": _is_fin(user), "today": business_date()}


@router.get("/employee-options")
def employee_options(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Who can receive an advance / cash wage: finance sees everyone active; a custodian the people of the box's warehouse."""
    stmt = select(Employee).where(Employee.status == "active").order_by(Employee.name)
    if not _is_fin(user):
        codes = {c for c in db.scalars(select(CashBox.warehouse_code).where(CashBox.custodian_username == user.username)).all() if c}
        if not codes:
            raise HTTPException(403, "只有财务和现金箱保管人可以查看")
        from backend.routers.clock import employee_site_codes
        return [{"id": e.id, "emp_no": e.emp_no, "name": e.name} for e in db.scalars(stmt).all() if employee_site_codes(db, e) & codes]
    return [{"id": e.id, "emp_no": e.emp_no, "name": e.name} for e in db.scalars(stmt).all()]


# ── 现金箱 ────────────────────────────────────────────────────────────────
@router.get("/boxes")
def list_boxes(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    stmt = select(CashBox).order_by(CashBox.status, CashBox.code)
    if not _is_fin(user):
        stmt = stmt.where(CashBox.custodian_username == user.username)
    return [_box_dict(db, b) for b in db.scalars(stmt).all()]


class BoxIn(BaseModel):
    code: str = Field(min_length=1, max_length=20, pattern=r"^[A-Za-z0-9_-]+$")
    entity_id: Optional[int] = None  # 哪家公司的现金
    name: str = Field(min_length=1, max_length=100)
    warehouse_code: Optional[str] = Field(None, max_length=20)
    custodian_username: Optional[str] = Field(None, max_length=100)
    datev_account: Optional[str] = Field(None, pattern=r"^[1-9]\d{0,7}$")
    opening_balance: float = Field(0, ge=0, le=1_000_000)
    opening_date: Optional[date] = None
    max_balance: Optional[float] = Field(None, gt=0, le=1_000_000)


def _check_entity(db: Session, entity_id: Optional[int]):
    """Whose cash this is (its entries go into that company's DATEV Buchungsstapel): an active group company or None."""
    if not entity_id:
        return None
    from backend.models.group import LegalEntity
    entity = db.get(LegalEntity, entity_id)
    if entity is None or entity.status != "active":
        raise HTTPException(404, "所选公司不存在或已停用")
    return entity


def _check_custodian(db: Session, username: Optional[str]) -> Optional[str]:
    username = (username or "").strip() or None
    if username and not db.scalar(select(User.id).where(User.username == username)):
        raise HTTPException(404, f"账号 {username} 不存在")
    return username


@router.post("/boxes", status_code=201)
def create_box(body: BoxIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    require_global_roles(user, FIN)
    code = body.code.strip().upper()
    if db.scalar(select(CashBox.id).where(CashBox.code == code)):
        raise HTTPException(400, f"编号 {code} 已存在")
    entity = _check_entity(db, body.entity_id)
    box = CashBox(code=code, entity_id=entity.id if entity else None, name=body.name.strip(), warehouse_code=(body.warehouse_code or "").strip().upper() or None,
                  custodian_username=_check_custodian(db, body.custodian_username), datev_account=body.datev_account,
                  opening_balance=round(body.opening_balance, 2), opening_date=body.opening_date or business_date(),
                  max_balance=body.max_balance, created_by=user.display_name)
    db.add(box)
    db.flush()
    _audit(db, user, "cash_box_created", str(box.id), f"{code} {box.name} 期初 {box.opening_balance:.2f} €")
    db.commit()
    return _box_dict(db, box)


class BoxUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    entity_id: Optional[int] = None
    warehouse_code: Optional[str] = Field(None, max_length=20)
    custodian_username: Optional[str] = Field(None, max_length=100)
    datev_account: Optional[str] = Field(None, pattern=r"^([1-9]\d{0,7})?$")
    max_balance: Optional[float] = Field(None, ge=0, le=1_000_000)
    status: Optional[str] = Field(None, pattern=r"^(active|closed)$")


@router.put("/boxes/{box_id}")
def update_box(box_id: int, body: BoxUpdate, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Opening balance and opening date never change once the box exists (they are the start of the book)."""
    require_global_roles(user, FIN)
    box = C.lock_box(db, box_id)
    changes = []
    if body.name is not None:
        box.name = body.name.strip()
    if body.warehouse_code is not None:
        box.warehouse_code = body.warehouse_code.strip().upper() or None
    if body.custodian_username is not None:
        new = _check_custodian(db, body.custodian_username)
        if new != box.custodian_username:
            changes.append(f"保管人 {box.custodian_username or '—'} → {new or '—'}（交接时请先点钞）")
            box.custodian_username = new
    if body.datev_account is not None:
        box.datev_account = body.datev_account or None
    if body.entity_id is not None and (body.entity_id or None) != box.entity_id:
        entity = _check_entity(db, body.entity_id)
        if box.entity_id and db.scalar(select(CashEntry.id).where(CashEntry.box_id == box.id).limit(1)):
            # its entries are already in that company's cash book and DATEV export
            raise HTTPException(409, "这个现金箱已经有流水，属于原来那家公司的账，不能改公司；另一家公司的现金请新建一个现金箱")
        from backend.models.group import LegalEntity
        old = db.get(LegalEntity, box.entity_id) if box.entity_id else None
        name = lambda e: (e.short_name or e.name) if e else "未指定"  # noqa: E731
        changes.append(f"公司 {name(old)} → {name(entity)}")
        box.entity_id = entity.id if entity else None
    if body.max_balance is not None:
        box.max_balance = body.max_balance or None
    if body.status and body.status != box.status:
        if body.status == "closed" and abs(C.balance(db, box)) >= 0.005:
            raise HTTPException(400, "停用前请先把余额存入银行或转到别的现金箱，余额为 0 才能停用")
        changes.append(f"状态 {box.status} → {body.status}")
        box.status = body.status
    _audit(db, user, "cash_box_updated", str(box.id), f"{box.code}: " + ("；".join(changes) or "资料更新"))
    db.commit()
    return _box_dict(db, box)


# ── 流水 ──────────────────────────────────────────────────────────────────
@router.get("/boxes/{box_id}/entries")
def list_entries(box_id: int, date_from: Optional[date] = None, date_to: Optional[date] = None,
                 user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    box = _box_for(db, user, box_id)
    date_to = date_to or business_date()
    date_from = date_from or (date_to - timedelta(days=31))
    rows = C.entries(db, box)
    opening = round(float(box.opening_balance or 0) + sum(C.signed(e) for e in rows if e.entry_date < date_from), 2)
    shown = [e for e in rows if date_from <= e.entry_date <= date_to]
    ids = {e.employee_id for e in shown if e.employee_id}
    names = dict(db.execute(select(Employee.id, Employee.name).where(Employee.id.in_(ids))).all()) if ids else {}
    out, running = [], opening
    for e in shown:
        running = round(running + C.signed(e), 2)
        out.append({**_entry_dict(e, names), "balance": running})
    counts = db.scalars(select(CashCount).where(CashCount.box_id == box.id, CashCount.count_date >= date_from,
                                                CashCount.count_date <= date_to).order_by(CashCount.count_date)).all()
    return {"box": _box_dict(db, box), "date_from": date_from, "date_to": date_to, "opening": opening, "closing": running,
            "total_in": round(sum(e.amount for e in shown if e.direction == "in"), 2),
            "total_out": round(sum(e.amount for e in shown if e.direction == "out"), 2),
            "closed_until": C.closed_until(db, box), "entries": out[::-1],
            "counts": [{"count_date": c.count_date, "book_balance": c.book_balance, "counted": c.counted,
                        "difference": c.difference, "note": c.note, "counted_by": c.counted_by,
                        "denominations": json.loads(c.denominations or "{}")} for c in counts][::-1]}


class EntryIn(BaseModel):
    entry_date: Optional[date] = None
    direction: str = Field(pattern=r"^(in|out)$")
    amount: float
    category: str
    description: str = Field(min_length=1, max_length=300)
    counterparty: Optional[str] = Field(None, max_length=150)
    employee_id: Optional[int] = None
    finance_document_id: Optional[int] = None
    receipt_file_ids: list[int] = Field(default_factory=list, max_length=10)
    no_receipt_reason: Optional[str] = Field(None, max_length=300)


@router.post("/receipts", status_code=201)
async def upload_receipt(file: UploadFile = File(...), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Photo of a receipt, before the entry is booked (the entry then lists its id)."""
    if not (_is_fin(user) or db.scalar(select(CashBox.id).where(CashBox.custodian_username == user.username))):
        raise HTTPException(403, "只有财务和现金箱保管人可以上传收据")
    blob = await store_upload(db, file, user.display_name)
    db.commit()
    return {"id": blob.id, "filename": blob.filename}


@router.post("/boxes/{box_id}/entries", status_code=201)
def create_entry(box_id: int, body: EntryIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _box_for(db, user, box_id)
    if body.employee_id and db.get(Employee, body.employee_id) is None:
        raise HTTPException(404, "员工不存在")
    for fid in body.receipt_file_ids:
        blob = db.get(FileBlob, fid)
        if blob is None or blob.uploaded_by != user.display_name:
            raise HTTPException(400, "收据文件无效，请重新上传")
    if body.finance_document_id:
        doc = db.get(FinanceDocument, body.finance_document_id)
        if doc is None:
            raise HTTPException(404, "财务凭证不存在")
        return _pay_document(db, user, box_id, doc, body.entry_date or business_date())
    if body.category in C.NEEDS_DOCUMENT:
        raise HTTPException(400, "凭证收付请选择要关联的财务凭证")
    box = C.lock_box(db, box_id)
    e = C.book(db, box, entry_date=body.entry_date or business_date(), direction=body.direction, amount=body.amount,
               category=body.category, description=body.description, counterparty=body.counterparty,
               employee_id=body.employee_id, receipt_file_ids=body.receipt_file_ids,
               no_receipt_reason=body.no_receipt_reason, user_name=user.display_name)
    _audit(db, user, "cash_entry", str(e.id), f"{e.entry_no} {'+' if e.direction == 'in' else '-'}{e.amount:.2f} € {e.description}")
    db.commit()
    return _entry_dict(e, {})


def _pay_document(db: Session, user: User, box_id: int, doc: FinanceDocument, on: date) -> dict:
    if doc.direction == "payable":
        if doc.status != "recorded":
            raise HTTPException(400, "只有已登记、未付款的应付凭证可以用现金付款")
    elif doc.doc_type != "cash_receipt" or doc.status != "recorded":
        raise HTTPException(400, "只有已登记的现金收据可以记现金收入")
    if doc.payment_method != "cash":
        doc.payment_method = "cash"
    e = C.book_document(db, box_id, doc, on, user.display_name)
    if doc.direction == "payable":
        doc.status, doc.paid_at = "paid", on
    _audit(db, user, "cash_entry", str(e.id), f"{e.entry_no} 凭证 {doc.document_no} {e.amount:.2f} €")
    db.commit()
    return _entry_dict(e, {})


@router.get("/open-documents")
def open_documents(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Vouchers that can be settled in cash now: recorded payables, and cash receipts not yet in a box."""
    require_global_roles(user, FIN)
    docs = db.scalars(select(FinanceDocument).where(FinanceDocument.status == "recorded").order_by(FinanceDocument.document_date.desc()).limit(300)).all()
    out = []
    for d in docs:
        if d.direction == "receivable" and (d.doc_type != "cash_receipt" or d.payment_method != "cash"):
            continue
        if C.live_document_entry(db, d.id):
            continue
        out.append({"id": d.id, "document_no": d.document_no, "doc_type": d.doc_type, "direction": d.direction,
                    "party_name": d.party_name, "gross": d.gross, "document_date": d.document_date, "category": d.category,
                    "payment_method": d.payment_method})
    return out


class StornoIn(BaseModel):
    reason: str = Field(min_length=2, max_length=300)


@router.post("/entries/{entry_id}/storno")
def storno_entry(entry_id: int, body: StornoIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Wrong entry: a reverse entry today, the original stays visible and marked. Nothing is ever deleted."""
    e = db.get(CashEntry, entry_id)
    if e is None:
        raise HTTPException(404, "流水不存在")
    _box_for(db, user, e.box_id)
    rev = C.storno(db, e, body.reason, user.display_name)
    _audit(db, user, "cash_storno", str(e.id), f"{e.entry_no} 冲销 → {rev.entry_no}：{body.reason}")
    db.commit()
    return _entry_dict(rev, {})


@router.get("/entries/{entry_id}/receipts/{file_id}")
def receipt_file(entry_id: int, file_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    e = db.get(CashEntry, entry_id)
    if e is None or file_id not in json.loads(e.receipt_file_ids or "[]"):
        raise HTTPException(404, "收据不存在")
    _box_for(db, user, e.box_id)
    blob = db.get(FileBlob, file_id)
    if blob is None:
        raise HTTPException(404, "收据不存在")
    return file_response(blob, inline=True)


# ── 点钞日结 ──────────────────────────────────────────────────────────────
class CountIn(BaseModel):
    count_date: Optional[date] = None
    counted: Optional[float] = None
    denominations: Optional[dict[str, int]] = None
    note: Optional[str] = Field(None, max_length=300)


@router.post("/boxes/{box_id}/counts", status_code=201)
def create_count(box_id: int, body: CountIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _box_for(db, user, box_id)
    box = C.lock_box(db, box_id)
    row = C.count(db, box, body.count_date or business_date(), body.counted, body.denominations, body.note, user.display_name)
    _audit(db, user, "cash_count", str(box.id), f"{box.code} {row.count_date} 清点 {row.counted:.2f} 账面 {row.book_balance:.2f} 差 {row.difference:+.2f}")
    db.commit()
    return {"count_date": row.count_date, "book_balance": row.book_balance, "counted": row.counted, "difference": row.difference}


# ── 预支 ──────────────────────────────────────────────────────────────────
@router.get("/advances")
def advances(only_open: bool = True, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    require_global_roles(user, PAYROLL)
    totals = C.advance_totals(db)
    emps = {e.id: e for e in db.scalars(select(Employee).where(Employee.id.in_(list(totals)))).all()} if totals else {}
    rows = [{"employee_id": eid, "name": emps[eid].name if eid in emps else str(eid), "emp_no": emps[eid].emp_no if eid in emps else "",
             "status": emps[eid].status if eid in emps else None, **t} for eid, t in totals.items()]
    if only_open:
        rows = [r for r in rows if abs(r["open"]) >= 0.005]
    return sorted(rows, key=lambda r: -r["open"])


class DeductIn(BaseModel):
    period: str = Field(pattern=r"^\d{4}-\d{2}$")
    amount: float
    entity_id: Optional[int] = None   # the company whose advance is recovered; needed only when several have one open


def _choose_company(message: str, options: list[dict]) -> HTTPException:
    """422 asking for entity_id, with the companies to choose from (the cash book page shows them as a select and resends)."""
    return HTTPException(422, {"message": message, "field": "entity_id", "options": options})


@router.post("/advances/{employee_id}/deduct")
def deduct_advance(employee_id: int, body: DeductIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Recover an advance on the month's payslip draft (as an other deduction, marked as advance) — on the payslip of the
    company that paid the advance out (its cash box's company, else the employer on the advance date): in a month with an
    employer change there is one payslip per company, and one GmbH never sets its advance off against another's wages of
    its own former employee. An advance paid out of another group company's box (e.g. Rental 579's box at a shared
    warehouse) to someone that company did not employ on the advance date, in a month without a payslip of that company:
    recovered on the payslip of the employer on the advance date, with a note that the two companies settle it between
    them (Verrechnung); the line keeps the paying company (advance_entity_id) so its open advance is recovered."""
    require_global_roles(user, PAYROLL)
    from backend.models.group import LegalEntity
    from backend.routers.finance import _slip_employer
    from backend.services.contract_coverage import Employers

    def entity_label(_db, entity_id):
        x = _db.get(LegalEntity, entity_id) if entity_id else None
        return (x.short_name or x.name) if x else "未指定公司"
    amount = C.money(body.amount, "扣回金额")
    open_ = C.advance_totals(db, [employee_id]).get(employee_id, {}).get("open", 0.0)
    if amount > open_ + 0.004:
        raise HTTPException(400, f"未结清的预支只有 {open_:.2f} €")
    by_company = C.advance_open_by_employer(db, employee_id)
    if body.entity_id is not None:
        owner = body.entity_id
    else:
        owners = [k for k, v in by_company.items() if v >= 0.005]
        if len(owners) > 1:
            raise _choose_company("这位员工在几家公司都有没结清的预支（"
                                  + "、".join(f"{entity_label(db, k)} {by_company[k]:.2f} €" for k in owners)
                                  + "）：每家公司只能在自己的工资条上扣回自己付的预支，请选公司（entity_id）",
                                  [{"id": k, "name": entity_label(db, k), "open": by_company[k]} for k in owners if k is not None])
        owner = owners[0] if owners else None
    emp = db.get(Employee, employee_id)
    slips = db.scalars(select(Payslip).where(Payslip.employee_id == employee_id, Payslip.period == body.period)
                       .order_by(Payslip.id)).all()
    if not slips:
        raise HTTPException(400, f"{body.period} 还没有工资条草稿，请先在「工资条」生成")
    # the payslip of that company; with no company known on either side (records from before the group companies) the
    # month's only payslip
    mine = [s for s in slips if _slip_employer(s, emp) == owner] or [
        s for s in slips if owner is None or _slip_employer(s, emp) is None]
    if len(mine) > 1:
        companies = list(dict.fromkeys(_slip_employer(s, emp) for s in mine))
        raise _choose_company(f"{body.period} 这位员工有几张工资条，分不出预支是哪家公司付的：请选公司（entity_id）",
                              [{"id": k, "name": entity_label(db, k), "open": by_company.get(k, 0.0)} for k in companies if k is not None])
    who = entity_label(db, owner)
    settle_with = None   # the employer whose payslip recovers another group company's advance
    if not mine and owner is not None:
        employer = Employers(db, [employee_id])
        paid_on = {employer(employee_id, d) for d in db.scalars(select(CashEntry.entry_date).join(CashBox, CashBox.id == CashEntry.box_id).where(
            CashEntry.employee_id == employee_id, CashEntry.category == "advance", CashEntry.direction == "out",
            CashBox.entity_id == owner)).all()}
        if len(paid_on) == 1 and next(iter(paid_on)) not in (None, owner):
            # the box's company never employed them on those days and has no payslip this month: their employer's
            # payslip recovers it, and the employer owes the amount to the company that paid it (Verrechnung)
            settle_with = next(iter(paid_on))
            mine = [s for s in slips if _slip_employer(s, emp) == settle_with]
    if not mine:
        raise HTTPException(400, f"{body.period} 没有 {who} 的工资条：预支是 {who} 付的，只能在 {who} 的工资条上扣回"
                                 "（别家公司的工资条不能用）；已经不在这家公司的，请让员工现金归还，或书面约定后人工处理"
                                 if settle_with is None else
                                 f"{body.period} 没有 {who} 的工资条，也没有 {entity_label(db, settle_with)}（付预支那天的雇主）的工资条："
                                 "请在有工资条的月份扣回，或让员工现金归还")
    slip = mine[0]
    unassigned = False   # an advance without any company known, recovered on the payslip of the company chosen
    if owner is not None and amount > by_company.get(owner, 0.0) + 0.004:
        if body.entity_id is not None and by_company.get(owner, 0.0) < 0.005 and amount <= by_company.get(None, 0.0) + 0.004:
            unassigned = True
        else:
            raise HTTPException(400, f"{who} 未结清的预支只有 {by_company.get(owner, 0.0):.2f} €")
    if slip.status != "draft":
        if settle_with is not None:
            raise HTTPException(400, f"这个月 {entity_label(db, settle_with)} 的工资条已签发，请在下个月扣回"
                                     f"（{who} 付的预支，没有 {who} 的工资条时在付预支那天的雇主的工资条上扣回）")
        raise HTTPException(400, f"这个月{f' {who} ' if owner is not None else ''}的工资条已签发，请在下个月扣回"
                                 "（预支只能在付预支那家公司的工资条上扣回，别家公司的工资条草稿不能用）")
    if amount > float(slip.payout or 0) + 0.004:
        raise HTTPException(400, f"扣回金额超过本月实发 {float(slip.payout or 0):.2f} €，请分月扣回")
    note = None
    line = {"label": C.ADVANCE_LABEL, "amount": amount, "advance": True}
    if settle_with is not None:
        payer = entity_label(db, settle_with)
        line["advance_entity_id"] = owner
        note = (f"{who} 付的预支 {amount:.2f} € 在 {payer} 的工资条 {slip.slip_no} 上扣回：这笔钱 {payer} 扣下了、但是是 {who} 付出去的，"
                f"两家公司之间要结算（Verrechnung，集团内往来：{payer} 欠 {who} {amount:.2f} €），请财务在两家公司的账上各记一笔"
                f"（{payer} 替 {who} 从工资里扣：集团内代扣约定或员工书面同意，需确认）")
    elif unassigned:
        line["advance_entity_id"] = None   # stays with the advance without a company, not with the payslip's company
    other = json.loads(slip.other_deductions or "[]")
    other.append(line)
    slip.other_deductions = json.dumps(other, ensure_ascii=False)
    from backend.routers.finance import _recalc
    _recalc(slip)
    _audit(db, user, "advance_deducted", str(employee_id), f"{slip.slip_no} 扣回预支 {amount:.2f} €" + (f"；{note}" if note else ""))
    db.commit()
    return {"slip_no": slip.slip_no, "payout": slip.payout, "open": round(open_ - amount, 2), "note": note}


# ── 导出 ──────────────────────────────────────────────────────────────────
@router.get("/boxes/{box_id}/kassenbuch.csv")
def kassenbuch_csv(box_id: int, date_from: date, date_to: date, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    box = _box_for(db, user, box_id)
    if date_to < date_from:
        raise HTTPException(400, "日期范围无效")
    rows = C.entries(db, box)
    running = round(float(box.opening_balance or 0) + sum(C.signed(e) for e in rows if e.entry_date < date_from), 2)
    ids = {e.employee_id for e in rows if e.employee_id}
    names = dict(db.execute(select(Employee.id, Employee.name).where(Employee.id.in_(ids))).all()) if ids else {}
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["Kasse", f"{box.code} {box.name}", "Zeitraum", f"{date_from:%d.%m.%Y}–{date_to:%d.%m.%Y}"])
    w.writerow(["Lfd. Nr.", "Datum", "Beleg", "Kategorie", "Text", "Gegenüber / Mitarbeiter", "Einnahme", "Ausgabe", "Bestand",
                "Storno", "Erfasst von", "Erfasst am"])
    w.writerow(["", f"{date_from:%d.%m.%Y}", "", "Anfangsbestand", "", "", "", "", f"{running:.2f}".replace(".", ","), "", "", ""])
    for e in rows:
        if not date_from <= e.entry_date <= date_to:
            continue
        running = round(running + C.signed(e), 2)
        num = lambda v: f"{v:.2f}".replace(".", ",")  # noqa: E731
        storno = f"storniert ({e.storno_reason})" if e.cancelled_by_id else ("Stornobuchung" if e.storno_of_id else "")
        w.writerow([e.seq, f"{e.entry_date:%d.%m.%Y}", e.entry_no, C.CATEGORIES[e.category][2], e.description,
                    e.counterparty or names.get(e.employee_id, ""), num(e.amount) if e.direction == "in" else "",
                    num(e.amount) if e.direction == "out" else "", num(running), storno, e.created_by or "",
                    e.created_at.strftime("%d.%m.%Y %H:%M") if e.created_at else ""])
    data = buf.getvalue().encode("utf-8-sig")
    return Response(data, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="Kassenbuch_{box.code}_{date_from:%Y%m%d}_{date_to:%Y%m%d}.csv"'})
