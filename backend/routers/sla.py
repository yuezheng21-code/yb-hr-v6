"""SLA 月报 /api/v1/sla — the monthly SLA report (Leistungsnachweis) per customer warehouse: view it, download it
as PDF / Markdown, send it to the customer from a department mailbox with one click (recorded in the outbox against
the customer), and the overview of all warehouses for a month with the 'sent' flag."""
from __future__ import annotations

from datetime import date, timedelta
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.mail import MailAccount
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.models.work_job import WorkJob
from backend.routers import mail as mail_router
from backend.routers.work_jobs import BOARD_ROLES
from backend.services import settings_store
from backend.services import sla_report as S
from backend.services.access import business_date, site_warehouse_codes
from backend.services.file_store import store_bytes

router = APIRouter(prefix="/api/v1/sla", tags=["sla reports"])
ROLES = BOARD_ROLES | {"fin", "admin"}
BILL_ROLES = {"fin", "admin"}   # the shortfall invoice draft (Mindermengenausgleich)


def _allowed(user: User) -> None:
    if user.role not in ROLES:
        raise HTTPException(403, "无权查看 SLA 月报")


def _scope(db: Session, user: User, warehouse_code: str) -> str:
    code = (warehouse_code or "").strip().upper()
    if not code:
        raise HTTPException(400, "请选择仓库")
    if db.scalar(select(Warehouse.code).where(Warehouse.code == code)) is None:
        raise HTTPException(404, "仓库不存在")
    visible = site_warehouse_codes(db, user)
    if visible is not None and code not in visible:
        raise HTTPException(403, "无权查看该仓库")
    return code


def _period(year: Optional[int], month: Optional[int]) -> tuple[int, int]:
    if year is None or month is None:
        return S.previous_month(business_date())
    if not 1 <= month <= 12 or not 2020 <= year <= 2100:
        raise HTTPException(400, "月份无效")
    if date(year, month, 1) > business_date():
        raise HTTPException(400, "还没到这个月")
    return year, month


def _client(client: Optional[str]) -> Optional[str]:
    """Query value → None (whole site), '' (jobs without client) or the client name."""
    if client is None:
        return None
    if client in ("", "__none__"):
        return "" if client == "__none__" else None
    return client.strip() or None


@router.get("/meta")
def meta(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """What the page needs: warehouses in scope, known clients, mailboxes this user may send from."""
    _allowed(user)
    visible = site_warehouse_codes(db, user)
    warehouses = [{"code": w.code, "name": w.name} for w in db.scalars(select(Warehouse).where(Warehouse.status == "active").order_by(Warehouse.code)).all()
                  if visible is None or w.code in visible]
    # client names only from the warehouses this user may see (a scoped user without a site sees none)
    stmt = select(WorkJob.client).distinct()
    if visible is not None:
        stmt = stmt.where(WorkJob.warehouse_code.in_(visible)) if visible else None
    clients = sorted({(c or "").strip() for c in db.scalars(stmt).all()} - {""}) if stmt is not None else []
    can_send = user.role in mail_router.SEND_ROLES
    accounts = [{"id": a.id, "name": a.name, "address": a.address, "is_default": a.is_default, "owner_dept": a.owner_dept}
                for a in (mail_router._visible_accounts(db, user) if can_send else [])]
    y, m = S.previous_month(business_date())
    return {"warehouses": warehouses, "clients": clients, "can_send": can_send, "accounts": accounts,
            "can_bill": user.role in BILL_ROLES and not getattr(user, "bound_supplier_id", None),
            "default_period": S.period_str(y, m), "auto_notice": bool(settings_store.get("sla_report_auto"))}


@router.get("/overview")
def overview(year: Optional[int] = None, month: Optional[int] = None, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _allowed(user)
    y, m = _period(year, month)
    visible = site_warehouse_codes(db, user)
    return S.overview(db, y, m, None if visible is None else set(visible))


@router.get("/reports")
def report(year: Optional[int] = None, month: Optional[int] = None, warehouse_code: str = Query(...), client: Optional[str] = None,
           user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _allowed(user)
    y, m = _period(year, month)
    code = _scope(db, user, warehouse_code)
    r = S.build(db, y, m, code, _client(client))
    sent = S.sent_mail(db, r)
    r["sent"] = {"id": sent.id, "to": sent.to, "sent_at": sent.sent_at, "sent_by": sent.sent_by_display or sent.sent_by, "subject": sent.subject} if sent else None
    r["markdown"] = S.to_markdown(r)
    return r


def _filename(r: dict, ext: str) -> str:
    who = (r.get("client") or "").replace(" ", "_")
    return f"SLA_Report_{r['period']}_{r['warehouse']['code']}{('_' + who) if who else ''}.{ext}"


def _disposition(kind: str, name: str) -> str:
    """RFC 5987 form: a client name with Chinese characters or quotes must not break the header (latin-1 only)."""
    return f"{kind}; filename*=UTF-8''{quote(name)}"


@router.get("/reports/pdf")
def report_pdf(year: Optional[int] = None, month: Optional[int] = None, warehouse_code: str = Query(...), client: Optional[str] = None,
               inline: bool = False, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _allowed(user)
    y, m = _period(year, month)
    code = _scope(db, user, warehouse_code)
    r = S.build(db, y, m, code, _client(client))
    data = S.to_pdf(r)
    disp = "inline" if inline else "attachment"
    return Response(data, media_type="application/pdf",
                    headers={"Content-Disposition": _disposition(disp, _filename(r, "pdf")), "Cache-Control": "private, no-store",
                             "X-Content-Type-Options": "nosniff"})


@router.get("/reports/markdown")
def report_markdown(year: Optional[int] = None, month: Optional[int] = None, warehouse_code: str = Query(...), client: Optional[str] = None,
                    user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _allowed(user)
    y, m = _period(year, month)
    code = _scope(db, user, warehouse_code)
    r = S.build(db, y, m, code, _client(client))
    return Response(S.to_markdown(r), media_type="text/markdown; charset=utf-8",
                    headers={"Content-Disposition": _disposition("attachment", _filename(r, "md")), "Cache-Control": "private, no-store"})


class SendReportIn(BaseModel):
    year: int = Field(..., ge=2020, le=2100)
    month: int = Field(..., ge=1, le=12)
    warehouse_code: str = Field(..., min_length=1, max_length=10)
    client: Optional[str] = Field(None, max_length=100)
    to: list[str] = Field(default_factory=list, max_length=20)   # empty = the customer's e-mail
    cc: list[str] = Field(default_factory=list, max_length=20)
    account_id: Optional[int] = None                              # empty = default / ops / fin mailbox
    note: Optional[str] = Field(None, max_length=4000)


def _pick_account(db: Session, user: User, account_id: Optional[int]) -> MailAccount:
    accounts = mail_router._visible_accounts(db, user)
    if account_id:
        a = next((a for a in accounts if a.id == account_id), None)
        if a is None:
            raise HTTPException(403, "这个邮箱不能用或不属于你的部门")
        return a
    for pick in (lambda a: a.is_default, lambda a: a.owner_dept == "ops", lambda a: a.owner_dept == "fin", lambda a: True):
        a = next((a for a in accounts if pick(a)), None)
        if a:
            return a
    raise HTTPException(400, "还没有可用的部门邮箱：请管理员在「邮件与信函 › 邮箱账号」登记运营或财务邮箱")


def _cover_letter(r: dict, note: Optional[str]) -> str:
    """The mail text: the KPI lines come from the customer's copy (S.cover_kpi_lines_de — the same filtered model as the
    PDF / Markdown), never from the internal verdict: a Werk / Dienst copy states no hours (0.7, issue #128)."""
    who = r["customer"]["name"] if r.get("customer") else (r.get("client_label") or "")
    lines = [f"Sehr geehrte Damen und Herren,", "",
             f"anbei erhalten Sie den SLA-Report / Leistungsnachweis für {r['period']} am Standort {r['warehouse']['code']} {r['warehouse']['name']}"
             + (f" ({who})" if who else "") + ".", "", "Kennzahlen des Monats:"]
    lines += S.cover_kpi_lines_de(r)
    lines += ["", S.deemed_text_de(r) + ".", ""]
    if note and note.strip():
        lines += [note.strip(), ""]
    lines += ["Mit freundlichen Grüßen", "", "——", f"SLA 月报 {r['period']} · {r['warehouse']['code']} {r['warehouse']['name']}，详见附件 PDF。"]
    return "\n".join(lines)


@router.post("/reports/send")
def send_report(body: SendReportIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """One click 发给甲方: build the PDF, store it as a file, send it from a department mailbox, record it in the outbox
    against the customer. Returns the outbox record (status sent / failed with the reason)."""
    _allowed(user)
    mail_router._can_send(user)
    y, m = _period(body.year, body.month)
    code = _scope(db, user, body.warehouse_code)
    r = S.build(db, y, m, code, _client(body.client))
    # R3-M9: the mailed copy (PDF and mail text) prints the last day of the period — its delivery proof is recorded with
    # today's date below (_record_sent_report), the same day the deadlines were counted from; downloads print none
    r["deadline_dated"] = r.get("deadline_sent_on") == business_date().isoformat()
    if not r.get("customer"):
        raise HTTPException(400, "没有找到这个仓库的甲方：先在「客户合同与工作包」把客户和仓库关联（或建工作包），再发")
    to = [x for x in body.to if x and x.strip()] or ([r["customer"]["email"]] if r["customer"].get("email") else [])
    if not to:
        raise HTTPException(400, f"{r['customer']['name']} 没有登记邮箱：在「财务中心 › 客户」填邮箱，或在这里直接填收件人")
    account = _pick_account(db, user, body.account_id)
    blob = store_bytes(db, S.to_pdf(r), _filename(r, "pdf"), "application/pdf", user.display_name or user.username)
    db.flush()
    row = mail_router.send(mail_router.SendIn(account_id=account.id, to=to, cc=body.cc, subject=S.mail_subject(r), body=_cover_letter(r, body.note),
                                              attachments=[f"file:{blob.id}"], related_type="customer", related_id=r["customer"]["id"],
                                              related_label=r["customer"]["name"]), user, db)
    row["file_id"] = blob.id
    if row.get("status") == "sent":
        row["delivery_proofs"] = _record_sent_report(db, user, r, to, row.get("id"), blob.id)
    return row


def _record_sent_report(db: Session, user: User, r: dict, to: list[str], mail_id: Optional[int], file_id: int) -> list[int]:
    """0.8: a report mailed from here is the month's delivery proof — record its sending date per contract (the billing
    gate counts the contract's Werktage from the day after). Returns the new proof ids."""
    from backend.models.domain import DeliveryProof
    from backend.services.delivery_proofs import contract_werktage, contracts_of_report
    ids = []
    for contract in contracts_of_report(db, r):
        proof = DeliveryProof(customer_contract_id=contract.id, customer_id=contract.customer_id,
                              work_package_id=(r.get("package") or {}).get("id"), warehouse_code=r["warehouse"]["code"],
                              period_from=date.fromisoformat(r["date_from"]), period_to=date.fromisoformat(r["date_to"]),
                              kind="sla_report", document_ref=f"{S.mail_subject(r)} · file {file_id}"[:200],
                              recipient=", ".join(to)[:200], sent_on=business_date(),
                              deemed_werktage=contract_werktage(contract), status="sent", source="sla_mail",
                              outbound_mail_id=mail_id, recorded_by_user_id=user.id)
        db.add(proof)
        db.flush()
        ids.append(proof.id)
    if ids:
        db.commit()
    return ids


# ── 交付证明（0.8 计费闸门过渡规则）：财务手工登记发送日期、甲方认可、甲方异议；4.2 ClientStatement 之后由确认单取代 ──
class DeliveryProofIn(BaseModel):
    customer_contract_id: int
    work_package_id: Optional[int] = None
    warehouse_code: Optional[str] = Field(None, max_length=10)
    period_from: date
    period_to: date
    kind: str = Field("leistungsnachweis", pattern="^(sla_report|leistungsnachweis|abnahmeprotokoll|service_proof)$")
    document_ref: Optional[str] = Field(None, max_length=200)
    recipient: Optional[str] = Field(None, max_length=200)
    sent_on: date
    received_on: Optional[date] = None
    notes: Optional[str] = Field(None, max_length=2000)


class ProofDecisionIn(BaseModel):
    decision: str = Field(..., pattern="^(accept|object|withdraw)$")
    on: Optional[date] = None
    note: Optional[str] = Field(None, max_length=2000)


class ContractWerktageIn(BaseModel):
    deemed_acceptance_werktage: int = Field(..., ge=1, le=30)


def _bill_role(user: User) -> None:
    if user.role not in BILL_ROLES or getattr(user, "bound_supplier_id", None):
        raise HTTPException(403, "只有财务或管理员可以登记交付证明和视为认可期限")


@router.get("/delivery-proofs")
def list_delivery_proofs(date_from: Optional[date] = None, date_to: Optional[date] = None, customer_id: Optional[int] = None,
                         user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The delivery proofs of a period with their state (等待 / 视为认可 / 已认可 / 有异议) and the Werk / Dienst contracts
    they can be recorded for (with the contract's Werktage)."""
    _allowed(user)
    from backend.models.domain import CustomerContract, DeliveryProof
    from backend.models.finance import Customer
    from backend.services.delivery_proofs import contract_werktage, proof_dict
    today = business_date()
    first = date_from or (today.replace(day=1) - timedelta(days=1)).replace(day=1)   # default: last month + this month
    last = date_to or today
    stmt = select(DeliveryProof).where(DeliveryProof.period_from <= last, DeliveryProof.period_to >= first)
    if customer_id:
        stmt = stmt.where(DeliveryProof.customer_id == customer_id)
    visible = site_warehouse_codes(db, user)
    proofs = [p for p in db.scalars(stmt.order_by(DeliveryProof.sent_on.desc(), DeliveryProof.id.desc())).all()
              if visible is None or p.warehouse_code is None or p.warehouse_code in visible]
    contracts = db.scalars(select(CustomerContract).where(CustomerContract.status.in_(["draft", "active", "expired"]))
                           .order_by(CustomerContract.contract_no)).all()
    names = {c.id: c.name for c in db.scalars(select(Customer)).all()}
    return {"date_from": first, "date_to": last, "items": [proof_dict(db, p, today) for p in proofs],
            "contracts": [{"id": c.id, "contract_no": c.contract_no, "title": c.title, "customer_id": c.customer_id,
                           "customer_name": names.get(c.customer_id), "delivery_model": c.delivery_model,
                           "deemed_acceptance_werktage": contract_werktage(c)} for c in contracts],
            "can_record": user.role in BILL_ROLES and not getattr(user, "bound_supplier_id", None)}


@router.post("/delivery-proofs", status_code=201)
def record_delivery_proof(body: DeliveryProofIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """财务手工登记：交付证明 / SLA 月报 / 验收记录 / 服务证明哪天发给了甲方（指定签认人哪天收到）。"""
    _bill_role(user)
    from backend.models.audit_log import AuditLog
    from backend.models.domain import CustomerContract, DeliveryProof, WorkPackage
    from backend.services.delivery_proofs import contract_werktage, proof_dict
    contract = db.get(CustomerContract, body.customer_contract_id)
    if contract is None:
        raise HTTPException(404, "合同不存在")
    if body.period_to < body.period_from:
        raise HTTPException(422, "期间结束早于开始")
    if body.received_on and body.received_on < body.sent_on:
        raise HTTPException(422, "收到日期不能早于发送日期")
    if body.sent_on > business_date():
        raise HTTPException(422, "发送日期不能是将来的日期")
    code = (body.warehouse_code or "").strip().upper() or None
    if body.work_package_id:
        package = db.get(WorkPackage, body.work_package_id)
        if package is None or package.customer_contract_id != contract.id:
            raise HTTPException(422, "工作包不属于这份合同")
        code = code or package.warehouse_code
    proof = DeliveryProof(customer_contract_id=contract.id, customer_id=contract.customer_id, work_package_id=body.work_package_id,
                          warehouse_code=code, period_from=body.period_from, period_to=body.period_to, kind=body.kind,
                          document_ref=body.document_ref, recipient=body.recipient, sent_on=body.sent_on,
                          received_on=body.received_on, deemed_werktage=contract_werktage(contract), status="sent",
                          source="manual", notes=body.notes, recorded_by_user_id=user.id)
    db.add(proof)
    db.flush()
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="delivery_proof.record",
                    target_table="delivery_proofs", target_id=str(proof.id),
                    detail=f"contract={contract.contract_no} {body.period_from}..{body.period_to} sent={body.sent_on} kind={body.kind}"[:1000]))
    db.commit()
    return proof_dict(db, proof, business_date())


@router.post("/delivery-proofs/{proof_id}/decision")
def decide_delivery_proof(proof_id: int, body: ProofDecisionIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """甲方认可（accept）、甲方异议（object，必须写明内容）、作废（withdraw，发错了或被更正版取代）。"""
    _bill_role(user)
    from backend.models.audit_log import AuditLog
    from backend.models.domain import DeliveryProof
    from backend.services.delivery_proofs import proof_dict
    proof = db.get(DeliveryProof, proof_id)
    if proof is None:
        raise HTTPException(404, "交付证明不存在")
    if proof.status == "withdrawn":
        raise HTTPException(409, "已作废的交付证明不能再处理：请登记一条新的")
    on = body.on or business_date()
    if on < proof.sent_on:
        raise HTTPException(422, "日期不能早于发送日期")
    if on > business_date():
        # money-9: an acceptance dated in the future would bill before the client accepted (proof_state also counts an
        # acceptance only from its date on)
        raise HTTPException(422, "日期不能是将来的日期：请在甲方实际认可 / 提异议的那天或之后登记")
    note = (body.note or "").strip() or None
    if body.decision == "accept":
        proof.status, proof.accepted_on = "accepted", on
    elif body.decision == "object":
        if not note:
            raise HTTPException(422, "甲方异议请写明内容")
        proof.status, proof.objected_on, proof.objection_note = "objected", on, note
    else:
        proof.status = "withdrawn"
        proof.notes = ((proof.notes or "") + f"\n作废 {on}：{note or ''}").strip()[:2000]
    db.add(AuditLog(username=user.username, user_display=user.display_name, action=f"delivery_proof.{body.decision}",
                    target_table="delivery_proofs", target_id=str(proof.id), detail=f"on={on} {note or ''}"[:1000]))
    db.commit()
    return proof_dict(db, proof, business_date())


@router.put("/contracts/{contract_id}/deemed-werktage")
def set_contract_werktage(contract_id: int, body: ContractWerktageIn, user: User = Depends(get_current_user),
                          db: Session = Depends(get_db)):
    """合同的「视为认可 Werktage」（K12，默认 5）：SLA 月报的期限句和计费闸门都读它；已登记的交付证明保留登记时的值。"""
    _bill_role(user)
    from backend.models.audit_log import AuditLog
    from backend.models.domain import CustomerContract
    contract = db.get(CustomerContract, contract_id)
    if contract is None:
        raise HTTPException(404, "合同不存在")
    before = contract.deemed_acceptance_werktage
    contract.deemed_acceptance_werktage = body.deemed_acceptance_werktage
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="contract.deemed_werktage",
                    target_table="customer_contracts", target_id=str(contract.id),
                    detail=f"{before} → {body.deemed_acceptance_werktage}"))
    db.commit()
    return {"id": contract.id, "contract_no": contract.contract_no, "deemed_acceptance_werktage": contract.deemed_acceptance_werktage}


class ShortfallInvoiceIn(BaseModel):
    year: int = Field(..., ge=2020, le=2100)
    month: int = Field(..., ge=1, le=12)
    warehouse_code: str = Field(..., min_length=1, max_length=10)
    client: Optional[str] = Field(None, max_length=100)


@router.post("/reports/shortfall-invoice", status_code=201)
def shortfall_invoice(body: ShortfallInvoiceIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """生成补差账单草稿 (Mindermengenausgleich): the month's shortfall against the package's minimum volume × the
    package's customer rate, as an invoice DRAFT made by the finance draft endpoint (same numbering, tax and entity
    rules). Finance reviews and issues it in 财务中心 › 甲方账单; nothing is sent or charged automatically."""
    if user.role not in BILL_ROLES:
        raise HTTPException(403, "只有财务或管理员可以生成补差账单")
    y, m = _period(body.year, body.month)
    code = _scope(db, user, body.warehouse_code)
    r = S.build(db, y, m, code, _client(body.client))
    if not r["month_complete"]:
        raise HTTPException(400, "这个月还没结束：月底之后再生成补差账单")
    if not r.get("customer"):
        raise HTTPException(400, "没有找到这个仓库的甲方：先在「客户合同与工作包」把客户和仓库关联（或建工作包），再生成")
    s = r["shortfall"]
    if s["state"] in ("none", "ok"):
        raise HTTPException(400, f"不需要补差：{s['text']}")
    if s["state"] == "no_volume":   # the volume is not measurable in the package unit: never billed on a guess
        raise HTTPException(400, f"不能计算补差：{s['text']}")
    if s["state"] == "no_price" or s["price"] is None:
        raise HTTPException(400, f"缺单价：{s['text']}")
    if s.get("invoice"):
        inv = s["invoice"]
        raise HTTPException(409, f"这个月的补差账单已经有了（{inv['invoice_no'] or '草稿 #%d' % inv['id']}）：到「财务中心 › 甲方账单」查看")
    from backend.models.audit_log import AuditLog
    from backend.routers import finance as F
    first, last = date.fromisoformat(r["date_from"]), date.fromisoformat(r["date_to"])
    draft = F.create_draft(F.DraftIn(customer_id=r["customer"]["id"], entity_id=s.get("entity_id"), period_from=first, period_to=last,
                                     include={"hours": False, "containers": False, "operations": False}, service_date=last), user, db)
    if S.hours_shortfall_hidden(r):
        # 0.7 (issue #128): a Werk / Dienst invoice never states hours — the shortfall as one lump sum, no actual hours
        line = {"description": S.shortfall_line_description(r), "qty": 1, "unit": "pauschal", "unit_price": s["amount"],
                "source": S.SHORTFALL_SOURCE, "warehouse": code}
        note = f"Mindermengenausgleich gemäß Mindestabnahme des Leistungspakets {r['package']['package_no']} (Vertrag)."
    else:
        line = {"description": S.shortfall_line_description(r), "qty": s["shortfall"], "unit": s["unit"] or "", "unit_price": s["price"],
                "source": S.SHORTFALL_SOURCE, "warehouse": code}
        note = (f"Mindermengenausgleich gemäß Mindestabnahme des Leistungspakets {r['package']['package_no']} "
                f"({S._qty(s['min'])} {s['unit']} / Monat; erbracht {S._qty(s['actual'])} {s['unit']}).")
    try:
        inv = F.update_invoice(draft["id"], F.InvoiceUpdate(lines=[line], notes=note), user, db)
    except Exception:
        F.delete_draft(draft["id"], user, db)  # never leave an empty draft behind
        raise
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="sla.shortfall_invoice", target_table="invoices",
                    target_id=str(inv["id"]), detail=f"{r['period']} {code} package={r['package']['package_no']} "
                                                     f"shortfall={s['shortfall']} {s['unit']} price={s['price']} net={inv['net']}"[:1000]))
    db.commit()
    warnings = [w for w in draft.get("warnings") or [] if "客户未关联仓库" not in w]
    return {"id": inv["id"], "net": inv["net"], "gross": inv["gross"], "status": inv["status"], "lines": inv["lines"],
            "customer_id": inv["customer_id"], "entity_id": inv["entity_id"], "warnings": warnings + s.get("notes", [])}
