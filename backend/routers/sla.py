"""SLA 月报 /api/v1/sla — the monthly SLA report (Leistungsnachweis) per customer warehouse: view it, download it
as PDF / Markdown, send it to the customer from a department mailbox with one click (recorded in the outbox against
the customer), and the overview of all warehouses for a month with the 'sent' flag."""
from __future__ import annotations

from datetime import date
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
    who = r["customer"]["name"] if r.get("customer") else (r.get("client_label") or "")
    lines = [f"Sehr geehrte Damen und Herren,", "",
             f"anbei erhalten Sie den SLA-Report / Leistungsnachweis für {r['period']} am Standort {r['warehouse']['code']} {r['warehouse']['name']}"
             + (f" ({who})" if who else "") + ".", "", "Kennzahlen des Monats:"]
    for v in r["verdict"]:
        if v["kpi"] in ("on_time_rate", "error_rate", "volume") or (v["kpi"].startswith("wms_") and v["actual"] is not None):
            lines.append(f"- {v['label_de']}: {v['text']}")
    lines += ["", "Einwände bitte innerhalb von 10 Tagen nach Zugang; danach gilt der Nachweis als anerkannt.", ""]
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
    return row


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
