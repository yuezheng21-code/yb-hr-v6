"""集团 /api/v1/group

公司      /entities                三家 GmbH 的抬头、税号、银行、发票前缀、派遣许可、共享服务费
内部结算  /intercompany/{period}   集团内派遣工时 × 成本 × 加成，车辆租金（资产台账），共享服务费；CSV；一键开成正式发票
模板      /templates               集团和客户合同模板（类别 group）：选我方公司、对方（集团公司或客户），生成 DOCX
"""
from __future__ import annotations

import csv
import io
import json
from datetime import date
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.audit_log import AuditLog
from backend.models.domain import CustomerContract
from backend.models.employee import Employee
from backend.models.finance import Customer
from backend.models.group import ROLES, LegalEntity
from backend.models.personnel import DocTemplate
from backend.models.user import User
from backend.services import group as G
from backend.services import settings_store
from backend.services.access import business_date, require_global_roles
from backend.services.doc_render import fields_of, fill, fmt_value, to_docx, to_html, to_pdf
from backend.services.file_store import store_bytes

router = APIRouter(prefix="/api/v1/group", tags=["group"])
READ = {"admin", "fin", "hr", "mgr", "ceo", "chair", "operations_director", "office_admin"}
WRITE = {"admin", "fin", "office_admin"}
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


@router.get("/meta")
def meta(user: User = Depends(get_current_user)):
    require_global_roles(user, READ)
    return {"roles": ROLES, "can_write": user.role in WRITE, "today": business_date(),
            "intercompany_markup": settings_store.get("intercompany_markup"),
            "intercompany_tax_treatment": settings_store.get("intercompany_tax_treatment"),
            # sisters = independent GmbHs under one brand (no parent company) · holding = a holding company owns them
            "group_structure": settings_store.get("group_structure") or "sisters",
            "group_brand": settings_store.get("group_brand") or ""}


@router.get("/entities")
def entities(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    require_global_roles(user, READ)
    out = []
    for e in db.scalars(select(LegalEntity).order_by(LegalEntity.id)).all():
        d = G.entity_dict(e)
        d["employees"] = db.scalar(select(Employee.id).where(Employee.entity_id == e.id).limit(1)) is not None and len(
            db.scalars(select(Employee.id).where(Employee.entity_id == e.id, Employee.status == "active")).all())
        d["contracts"] = len(db.scalars(select(CustomerContract.id).where(CustomerContract.entity_id == e.id,
                                                                          CustomerContract.status.in_(["draft", "active"]))).all())
        if user.role not in WRITE:
            for k in ("iban", "bic", "bank", "tax_number"):
                d[k] = None
        out.append(d)
    return out


class EntityIn(BaseModel):
    code: str = Field(min_length=2, max_length=20, pattern=r"^[A-Za-z0-9_]+$")
    name: str = Field(min_length=2, max_length=200)
    short_name: Optional[str] = Field(None, max_length=60)
    legal_form: Optional[str] = Field("GmbH", max_length=40)
    roles: list[str] = Field(default_factory=list)
    address: Optional[str] = Field(None, max_length=500)
    register_no: Optional[str] = Field(None, max_length=120)  # Handelsregister (API name avoids pydantic's own `register`)
    representative: Optional[str] = Field(None, max_length=120)
    tax_number: Optional[str] = Field(None, max_length=30)
    vat_id: Optional[str] = Field(None, max_length=30)
    email: Optional[str] = Field(None, max_length=120)
    phone: Optional[str] = Field(None, max_length=40)
    bank: Optional[str] = Field(None, max_length=120)
    iban: Optional[str] = Field(None, max_length=40)
    bic: Optional[str] = Field(None, max_length=20)
    invoice_prefix: Optional[str] = Field(None, max_length=10, pattern=r"^[A-Za-z0-9]*$")
    datev_mandant_nr: Optional[str] = Field(None, max_length=10)
    aueg_permit_no: Optional[str] = Field(None, max_length=60)
    aueg_permit_until: Optional[date] = None
    aueg_permit_unlimited: bool = False
    shared_service_fee_monthly: Optional[float] = Field(None, ge=0, le=1_000_000)
    ihk_training_registered: bool = False
    gewerbesteuer_hebesatz: Optional[int] = Field(None, ge=200, le=1000)
    status: str = Field("active", pattern=r"^(active|closed)$")
    notes: Optional[str] = Field(None, max_length=4000)


def _apply(e: LegalEntity, body: EntityIn) -> None:
    bad = [r for r in body.roles if r not in ROLES]
    if bad:
        raise HTTPException(400, f"未知业务角色：{bad}")
    if "aueg" not in body.roles and body.aueg_permit_no:
        raise HTTPException(400, "登记了派遣许可的公司请勾选「派遣（AÜG）」角色")
    for k, v in body.model_dump().items():
        if k == "roles":
            e.roles = json.dumps(v)
        elif k == "code":
            e.code = v.strip().upper()
        elif k == "register_no":
            e.register = (v or "").strip() or None
        elif k == "iban" and v:
            e.iban = v.replace(" ", "").upper()
        else:
            setattr(e, k, v.strip() if isinstance(v, str) else v)


@router.post("/entities", status_code=201)
def create_entity(body: EntityIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    require_global_roles(user, {"admin"})
    if db.scalar(select(LegalEntity.id).where(LegalEntity.code == body.code.strip().upper())):
        raise HTTPException(409, "公司代码已存在")
    e = LegalEntity()
    _apply(e, body)
    db.add(e)
    db.flush()
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="entity_created", target_table="legal_entities",
                    target_id=str(e.id), detail=f"{e.code} {e.name}"))
    db.commit()
    return G.entity_dict(e)


def _people_of_entity(db: Session, eid: int) -> list[int]:
    """F-P2: whose placements a change of this company (AÜG permit, roles) can break — the planned / active / completed
    placements on packages under the company's client contracts, and the placed people the company employs (record or
    labour contract) or lends under an intra-group AÜV (Rental 579's permit decides intra-group leasing too)."""
    from backend.models.domain import (IntraGroupLeasingAgreement, IntraGroupLeasingNomination, WorkAssignment,
                                       WorkPackage)
    from backend.models.personnel import EmployeeContract
    from backend.services import may_work
    package_ids = db.scalars(select(WorkPackage.id).join(CustomerContract, CustomerContract.id == WorkPackage.customer_contract_id)
                             .where(CustomerContract.entity_id == eid)).all()
    people = set(may_work.people_on_packages(db, package_ids))
    placed = set(db.scalars(select(WorkAssignment.employee_id).where(WorkAssignment.status.in_(may_work.COUNTED))).all())
    if placed - people:
        tied = set(db.scalars(select(Employee.id).where(Employee.entity_id == eid)).all())
        tied |= set(db.scalars(select(EmployeeContract.employee_id).where(EmployeeContract.employer_entity_id == eid)).all())
        tied |= set(db.scalars(select(IntraGroupLeasingNomination.employee_id)
                               .join(IntraGroupLeasingAgreement, IntraGroupLeasingAgreement.id == IntraGroupLeasingNomination.agreement_id)
                               .where(IntraGroupLeasingAgreement.lender_entity_id == eid)).all())
        people |= placed & tied
    return sorted(people)


def _apply_checked(db: Session, e: LegalEntity, body: EntityIn) -> None:
    """F-P2: apply a company change so that it adds no 0.3 / K2 violation to existing placements — the same before /
    after check as a change of client contracts (delivery._placements_unchanged): e.g. shortening Rental 579's AÜG
    permit under an open AÜG placement, or dropping its aueg role. The change runs in a SAVEPOINT; a new violation rolls
    it back → 409 placement_conflict naming the placements. Violations that existed before do not block."""
    from backend.services import may_work
    people = _people_of_entity(db, e.id)
    if not people:
        _apply(e, body)
        return
    before = may_work.problems_of(db, people)
    with db.begin_nested():
        _apply(e, body)
        added = may_work.added_problems(db, before)   # flushes the change first
        if added:
            raise HTTPException(409, may_work.placements_detail(
                added, f"这样改 {e.name} 会让下面的驻场违反派遣 / 雇主规则（例如驻场期间没有有效的派遣许可），没有保存。"
                       "请先把这些驻场的结束日设在许可到期日或之前、改派或结束驻场，或者登记续期后的许可"))


@router.put("/entities/{eid}")
def update_entity(eid: int, body: EntityIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    require_global_roles(user, {"admin"})
    e = db.get(LegalEntity, eid)
    if e is None:
        raise HTTPException(404, "公司不存在")
    if body.code.strip().upper() != e.code and db.scalar(select(LegalEntity.id).where(LegalEntity.code == body.code.strip().upper())):
        raise HTTPException(409, "公司代码已存在")
    _apply_checked(db, e, body)
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="entity_updated", target_table="legal_entities",
                    target_id=str(e.id), detail=f"{e.code} {e.name} roles={e.roles}"))
    db.commit()
    return G.entity_dict(e)


# ── 内部结算 ───────────────────────────────────────────────────────────────
@router.get("/intercompany/{period}")
def intercompany(period: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    require_global_roles(user, READ)
    if len(period) != 7 or period[4] != "-":
        raise HTTPException(400, "period 格式 YYYY-MM")
    return G.statement(db, period)


@router.get("/intercompany/{period}/csv")
def intercompany_csv(period: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    require_global_roles(user, READ)
    st = G.statement(db, period)
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    num = lambda v: f"{float(v or 0):.2f}".replace(".", ",")  # noqa: E731
    w.writerow(["Monat", "Verleiher", "Entleiher", "Mitarbeiter", "Pers.-Nr.", "Stunden", "Lohn", "Vollkosten", "Verrechnung", "Satz/Std.",
                "Überlassen seit", "Monate", "Equal Pay fällig"])
    for p in st["pairs"]:
        for line in p["lines"]:
            w.writerow([period, p["lender"]["name"] if p["lender"] else "", p["borrower"]["name"] if p["borrower"] else "", line["name"], line["emp_no"],
                        num(line["hours"]), num(line["wage"]), num(line["cost"]), num(line["charge"]), num(line["rate"]),
                        fmt_value(line["since"]), line["months"], "ja" if line["equal_pay_due"] else "nein"])
    for v in st.get("vehicle_rentals", []):
        w.writerow([period, v["owner"]["name"], v["user"]["name"], " ".join(x for x in ("Kfz-Miete" if v["asset_type"] == "vehicle" else "Miete", v["asset"], v["plate"]) if x),
                    "", "", "", "", num(v["amount"]), "", fmt_value(v["from"]), "", ""])
    for f in st["shared_services"]:
        w.writerow([period, f["provider"]["name"], f["payer"]["name"], "Konzernumlage Shared Services", "", "", "", "", num(f["fee"]), "", "", "", ""])
    return Response(buf.getvalue().encode("utf-8-sig"), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="Konzernverrechnung_{period}.csv"'})


class IcInvoiceIn(BaseModel):
    lender_id: int
    borrower_id: int
    shared: bool = False


@router.post("/intercompany/{period}/invoice", status_code=201)
def intercompany_invoice(period: str, body: IcInvoiceIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """A draft invoice (lender → borrower) from the statement; issue it in 财务中心 › 甲方账单 like any other."""
    require_global_roles(user, WRITE)
    try:
        inv = G.create_intercompany_invoice(db, period, body.lender_id, body.borrower_id, user, body.shared)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="intercompany_invoice", target_table="invoices",
                    target_id=str(inv.id), detail=f"{period} {body.lender_id}→{body.borrower_id} {'Umlage' if body.shared else 'AÜ'} {inv.gross:.2f}"))
    db.commit()
    return {"invoice_id": inv.id, "gross": inv.gross, "net": inv.net}


# ── 模板 ───────────────────────────────────────────────────────────────────
def _entity_ctx(prefix: str, e: Optional[LegalEntity]) -> dict:
    if e is None:
        return {}
    permit = ""
    if e.aueg_permit_no:
        permit = f"Erlaubnis Nr. {e.aueg_permit_no}" + (" (unbefristet)" if e.aueg_permit_unlimited else
                                                         (f", gültig bis {e.aueg_permit_until:%d.%m.%Y}" if e.aueg_permit_until else ""))
    return {f"{prefix}.name": e.name, f"{prefix}.address": (e.address or "").replace("\n", ", "), f"{prefix}.register": e.register or "",
            f"{prefix}.representative": e.representative or "", f"{prefix}.vat_id": e.vat_id or "", f"{prefix}.aueg_permit": permit,
            f"{prefix}.iban": e.iban or "", f"{prefix}.bic": e.bic or "", f"{prefix}.bank": e.bank or "",
            f"{prefix}.tax_number": e.tax_number or ""}


def _customer_ctx(c: Optional[Customer]) -> dict:
    if c is None:
        return {}
    return {"counterparty.name": c.name, "counterparty.address": (c.address or "").replace("\n", ", "),
            "counterparty.register": c.company_number or "", "counterparty.representative": c.contact or "",
            "counterparty.vat_id": c.vat_id or ""}


@router.get("/templates")
def templates(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    require_global_roles(user, READ)
    rows = db.scalars(select(DocTemplate).where(DocTemplate.category == "group", DocTemplate.is_active == True)  # noqa: E712
                      .order_by(DocTemplate.name)).all()
    return [{"id": t.id, "code": t.code, "name": t.name, "description": t.description, "version": t.version,
             "fields": [f for f in fields_of(t.body) if not f["auto"]],
             "counterparty": _counterparty_kind(t.code)} for t in rows]


def _counterparty_kind(code: str) -> str:
    """KONZERN_* → another group company; KUNDE_* → a customer; internal rules and letters to authorities → none."""
    if code in ("KONZERN_RICHTLINIE",) or code.startswith("FINANZAMT_"):
        return "none"
    return "entity" if code.startswith("KONZERN_") else "customer"


class RenderIn(BaseModel):
    entity_id: int
    counterparty_entity_id: Optional[int] = None
    customer_id: Optional[int] = None
    values: dict = Field(default_factory=dict)
    mode: str = Field("preview", pattern=r"^(preview|docx|pdf|save_pdf)$")  # pdf: download · save_pdf: store as a file for mail / letters


@router.post("/templates/{code}/render")
def render(code: str, body: RenderIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    require_global_roles(user, READ)
    t = db.scalar(select(DocTemplate).where(DocTemplate.code == code.upper(), DocTemplate.category == "group"))
    if t is None:
        raise HTTPException(404, "模板不存在")
    e = db.get(LegalEntity, body.entity_id)
    if e is None:
        raise HTTPException(404, "我方公司不存在")
    ctx = {"today": fmt_value(business_date()), **_entity_ctx("entity", e)}
    counterparty = None  # LegalEntity | Customer | None — who receives the document
    if body.counterparty_entity_id:
        other = db.get(LegalEntity, body.counterparty_entity_id)
        if other is None or other.id == e.id:
            raise HTTPException(400, "对方公司无效")
        ctx.update(_entity_ctx("counterparty", other))
        counterparty = other
    elif body.customer_id:
        counterparty = db.get(Customer, body.customer_id)
        ctx.update(_customer_ctx(counterparty))
    s = settings_store.get_all()
    ctx.setdefault("company.name", s.get("company_name", ""))
    values = {k: str(v) for k, v in (body.values or {}).items() if v not in (None, "")}
    text, missing = fill(t.body, ctx, values)
    title = f"{t.name.split('（')[0]} – {e.short_name or e.name}"
    if body.mode == "preview":
        return {"html": to_html(text), "missing": missing, "title": title,
                "fields": [{**f, "value": values.get(f["key"]) or ctx.get(f["key"], "")} for f in fields_of(t.body)]}
    if missing:
        raise HTTPException(400, f"还有未填写的字段：{', '.join(missing)}")
    as_pdf = body.mode in ("pdf", "save_pdf")
    if as_pdf:
        data = to_pdf(text, title, letterhead={"name": e.name, "address": e.address, "register": e.register, "vat_id": e.vat_id})
        mime = "application/pdf"
    else:
        data, mime = to_docx(text, title), DOCX_MIME
    fname = f"{t.code}_{e.code}_{business_date():%Y%m%d}.{'pdf' if as_pdf else 'docx'}"
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="group_template_rendered", target_table="doc_templates",
                    target_id=str(t.id), detail=f"{t.code} {e.code} → {body.counterparty_entity_id or body.customer_id or '-'} ({fname[-4:]})"))
    if body.mode == "save_pdf":
        # no document archive for group letters: keep the PDF as a file blob the mail / letter page attaches as file:<id>
        blob = store_bytes(db, data, fname, mime, user.display_name or user.username)
        db.commit()
        return {"file_id": blob.id, "filename": blob.filename, "title": title,
                "counterparty_name": counterparty.name if counterparty is not None else None,
                "counterparty_address": (counterparty.address or None) if counterparty is not None else None,
                "counterparty_email": (counterparty.email or None) if counterparty is not None else None}
    db.commit()
    return Response(content=data, media_type=mime,
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}", "Cache-Control": "private, no-store"})
