"""
渊博579 HR V7 — 财务中心 /api/v1/finance

工资条      /payslips…        生成（已入账工时）→ 录入/导入法定扣款 → 签发（PDF 存入员工档案）→ 工人自助查看
供应商结算单 /supplier-statements…  每个供应商每月的人员工时明细 + PDF/CSV，供应商账号可下载自己的
甲方账单    /customers…  /invoices…  按工时 / 装卸柜 / 计件作业生成草稿 → 编辑 → 开具（连续编号、PDF 存档、XRechnung）
           → 收款 / 作废（红字发票）
DATEV/税务  /datev/buchungsstapel  /datev/lodas  /datev/lohn-csv  /datev/check  /tax/ustva
"""
from __future__ import annotations
import csv
import io
import json
import math
import os
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
from typing import Optional
from fastapi import APIRouter, Body, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select, func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.user import User
from backend.models.employee import Employee
from backend.models.supplier import Supplier
from backend.models.timesheet import Timesheet
from backend.models.container import ContainerRecord
from backend.models.warehouse import Warehouse
from backend.models.operation import OperationLog, OperationType
from backend.models.settlement import SupplierSettlement
from backend.models.finance import Payslip, Customer, Invoice, FinanceDocument, PayrollPeriod, ZeitkontoMonth
from backend.models.audit_log import AuditLog
from backend.models.personnel import EmployeeDocument, FileBlob
from backend.services.performance import single_quantity_source_condition
from backend.services.emp_no import normalize_emp_no
from backend.services.labor_law import minimum_wage_floor
from backend.services.sfn import split_bonus, summarize as sfn_summarize
from backend.services import payroll_cycle
from backend.services import pay_gate
from backend.services import settings_store
from backend.services.file_store import store_bytes, store_upload, file_response
from backend.services.finance_pdf import payslip_pdf, supplier_statement_pdf, invoice_pdf, finance_document_pdf, STAT_LABELS
from backend.services.finance_exports import (
    datev_buchungsstapel, datev_cash_receipt_booking, datev_finance_mapping, lodas_ascii, validate_datev_finance_mappings,
    xrechnung_xml, xrechnung_missing,
)
from backend.services.sequence import next_sequence_no, make_prefix
from backend.services.access import business_date, require_global_roles
from backend.services.verification_cases import (
    fully_confirmed_reference_ids,
    timesheet_tripartite_verified_condition,
    timesheet_verification_kinds,
)

router = APIRouter(prefix="/api/v1/finance", tags=["finance"])

FIN_ROLES = {"admin", "fin"}
PAYROLL_ROLES = {"admin", "fin", "hr"}
CUSTOMER_READ = {"admin", "fin", "mgr"}
STAT_KEYS = [k for k, _ in STAT_LABELS]
PDF = "application/pdf"


def _need(user: User, roles: set) -> None:
    """Finance endpoints here expose company-wide records; bound accounts need row-scoped APIs."""
    require_global_roles(user, roles)


def _require_supplier_statement_access(user: User) -> None:
    if user.role == "sup":
        if not user.bound_supplier_id:
            raise HTTPException(403, "Supplier account is not bound")
        if user.bound_warehouse or user.bound_zone or user.bound_biz_line:
            raise HTTPException(403, "Supplier statements cannot be safely filtered by warehouse, zone, or business line")
        return
    require_global_roles(user, FIN_ROLES | {"hr", "mgr"})


def _period(period: str) -> tuple[date, date]:
    try:
        y, m = int(period[:4]), int(period[5:7])
        start = date(y, m, 1)
    except (ValueError, IndexError):
        raise HTTPException(400, "period 格式应为 YYYY-MM")
    end = date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1)
    return start, end


def _r(v) -> float:
    """Kaufmännisch runden (half up, symmetrisch für negative Beträge — Storno = exakt −Original)."""
    return float(Decimal(str(float(v or 0))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _company(db: Optional[Session] = None, entity_id: Optional[int] = None) -> dict:
    """Letterhead and tax data of the issuing group company (falls back to the global settings)."""
    from backend.services.group import company_for
    return company_for(db, entity_id)


def _pdf_response(data: bytes, filename: str, inline: bool = True) -> Response:
    disp = "inline" if inline else "attachment"
    return Response(data, media_type=PDF, headers={"Content-Disposition": f'{disp}; filename="{filename}"',
                                                    "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


def _file(data: bytes, filename: str, media: str) -> Response:
    return Response(data, media_type=media, headers={"Content-Disposition": f'attachment; filename="{filename}"',
                                                      "Cache-Control": "private, no-store"})


# ═════════════════════════════════════════════════════════════════════
#  工资条
# ═════════════════════════════════════════════════════════════════════
def _slip_dict(s: Payslip, emp: Optional[Employee] = None) -> dict:
    d = {c.name: getattr(s, c.name) for c in Payslip.__table__.columns}
    for k in ("earnings", "statutory", "other_deductions"):
        d[k] = json.loads(d[k]) if d[k] else ([] if k != "statutory" else {})
    if emp is not None:
        iban = (emp.iban or "").replace(" ", "")
        d["warehouse_code"] = emp.primary_warehouse
        d["employee"] = {"id": emp.id, "name": emp.name, "emp_no": emp.emp_no, "datev_pnr": emp.datev_pnr,
                         "iban_tail": iban[-4:] if iban else None, "address": emp.address, "status": emp.status}
    return d


def _recalc(s: Payslip) -> None:
    earnings = json.loads(s.earnings or "[]")
    stat = json.loads(s.statutory or "{}")
    other = json.loads(s.other_deductions or "[]")
    s.gross = _r(sum(float(e.get("amount") or 0) for e in earnings))
    s.statutory_total = _r(sum(float(stat.get(k) or 0) for k in STAT_KEYS))
    s.net = _r(s.gross - s.statutory_total)
    s.payout = _r(s.net - sum(float(o.get("amount") or 0) for o in other))


def _minimum_wage_top_up(db: Session, rows: list[Timesheet]) -> float:
    """Shortfall against the statutory minimum for the month (§§ 1, 2 MiLoG).
    Piece, container and KPI pay count towards the minimum; night/Sunday/holiday surcharges do not."""
    floor_cache: dict = {}
    owed = paid = 0.0
    for t in rows:
        hours = float(t.hours or 0)
        if hours <= 0:
            continue
        key = (t.work_date, t.employee_id)  # GVP grades only on AÜG assignment days
        if key not in floor_cache:
            floor_cache[key] = minimum_wage_floor(db, t.work_date, t.employee_id)
        owed += hours * floor_cache[key]
        paid += float(t.amount_hourly or 0) + float(t.amount_piece or 0) + float(t.amount_kpi or 0)
    return _r(owed - paid) if owed - paid >= 0.01 else 0.0


def _earnings_from_timesheets(rows: list[Timesheet], salaried: bool = False) -> tuple[list, list, float, int]:
    """salaried: the fixed salary already pays the hours (and the container shift) — only piece, KPI and
    shift bonuses are paid on top."""
    groups: dict[tuple, dict] = {}
    deduction = 0.0
    for t in rows:
        if salaried and t.settlement_type == "container":
            pass
        elif t.settlement_type == "container":
            g = groups.setdefault(("container", t.warehouse_code, None), {"label": f"Container-Akkord {t.warehouse_code}",
                                                                          "qty": 0, "unit": "Einsätze", "rate": None, "amount": 0})
            g["qty"] += 1
            g["amount"] += float(t.amount_hourly or 0) + float(t.amount_piece or 0)
        else:
            if t.amount_hourly and not salaried:
                g = groups.setdefault(("hourly", t.warehouse_code, round(t.base_rate or 0, 2)),
                                      {"label": f"Grundlohn {t.warehouse_code}", "qty": 0, "unit": "Std.",
                                       "rate": round(t.base_rate or 0, 2), "amount": 0})
                g["qty"] += float(t.hours or 0)
                g["amount"] += float(t.amount_hourly)
            if t.amount_piece:
                g = groups.setdefault(("piece", t.warehouse_code, round(t.piece_rate or 0, 4)),
                                      {"label": f"Stücklohn {t.warehouse_code}", "qty": 0, "unit": "Stk.",
                                       "rate": round(t.piece_rate or 0, 4), "amount": 0})
                g["qty"] += float(t.pieces or 0)
                g["amount"] += float(t.amount_piece)
        if t.amount_kpi:
            g = groups.setdefault(("kpi",), {"label": "Leistungsprämie (KPI)", "qty": None, "unit": "", "rate": None, "amount": 0})
            g["amount"] += float(t.amount_kpi)
        if t.amount_bonus:
            # § 3b EStG: the part of the shift bonus for Sunday/holiday/night work is tax-free (and up to a 25 € base
            # also contribution-free); the rest (Saturday, above the caps, no proven times) stays taxable.
            part = split_bonus(t)
            if part["tax_free"]:
                g = groups.setdefault(("sfn",), {"label": "SFN-Zuschläge § 3b EStG (steuerfrei)", "qty": None, "unit": "",
                                                 "rate": None, "amount": 0, "tax_free": 0, "sv_free": 0})
                g["amount"] += part["tax_free"]
                g["tax_free"] += part["tax_free"]
                g["sv_free"] += part["sv_free"]
            if part["taxable"]:
                g = groups.setdefault(("bonus",), {"label": "Schichtzulage (steuerpflichtig)", "qty": None, "unit": "", "rate": None, "amount": 0})
                g["amount"] += part["taxable"]
        deduction += float(t.amount_deduction or 0)
    earnings = []
    for g in groups.values():
        g["amount"] = _r(g["amount"])
        for k in ("tax_free", "sv_free"):
            if k in g:
                g[k] = _r(g[k])
        if g["qty"] is not None:
            g["qty"] = round(g["qty"], 2)
        if g["amount"]:
            earnings.append(g)
    other = [{"label": "Abzüge laut Arbeitszeitnachweis", "amount": _r(deduction), "auto": True}] if round(deduction, 2) else []
    return earnings, other, round(sum(float(t.hours or 0) for t in rows), 2), len({t.work_date for t in rows})


# ═════════════════════════════════════════════════════════════════════
#  打包下载（ZIP：每张单据一个 PDF）
# ═════════════════════════════════════════════════════════════════════
MAX_ZIP = 500


def _zip(files: list[tuple[str, bytes]], name: str) -> Response:
    import zipfile
    from urllib.parse import quote
    if not files:
        raise HTTPException(404, "筛选范围内没有可打包的单据")
    buf = io.BytesIO()
    seen: set[str] = set()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for fname, data in files:
            base, i = fname, 1
            while fname in seen:
                i += 1
                fname = base.replace(".pdf", f"_{i}.pdf")
            seen.add(fname)
            z.writestr(fname, data)
    return Response(buf.getvalue(), media_type="application/zip", headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}", "Cache-Control": "private, no-store"})


def _safe(s: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in (s or ""))[:60]


@router.get("/payslips/zip")
def payslips_zip(period: str = Query(...), warehouse: Optional[str] = None, status: Optional[str] = None,
                 ids: Optional[str] = Query(None, description="逗号分隔的工资条 ID（可选）"),
                 user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _need(user, PAYROLL_ROLES)
    _period(period)
    stmt = select(Payslip).where(Payslip.period == period).order_by(Payslip.emp_no)
    if status:
        stmt = stmt.where(Payslip.status == status)
    if ids:
        stmt = stmt.where(Payslip.id.in_([int(x) for x in ids.split(",") if x.strip().isdigit()]))
    slips = db.scalars(stmt).all()
    if warehouse:
        wh = {e.id for e in db.scalars(select(Employee).where(Employee.primary_warehouse == warehouse.upper())).all()}
        slips = [s for s in slips if s.employee_id in wh]
    if len(slips) > MAX_ZIP:
        raise HTTPException(413, f"单次最多打包 {MAX_ZIP} 张")
    return _zip([(f"{_safe(s.emp_no)}_{_safe(s.emp_name)}_{s.period}.pdf", _render_slip(db, s)) for s in slips],
                f"Entgeltabrechnungen_{period}{'_' + warehouse.upper() if warehouse else ''}.zip")


@router.get("/supplier-statements/zip")
def supplier_statements_zip(period: str = Query(...), supplier_id: Optional[int] = None, user: User = Depends(get_current_user),
                            db: Session = Depends(get_db)):
    _require_supplier_statement_access(user)
    stmt = select(SupplierSettlement).where(SupplierSettlement.period == period)
    if user.role == "sup":
        stmt = stmt.where(SupplierSettlement.supplier_id == user.bound_supplier_id)
    elif supplier_id:
        stmt = stmt.where(SupplierSettlement.supplier_id == supplier_id)
    vat = float(settings_store.get("vat_rate") or 0)
    files = [(f"{_safe(ss.settle_no)}_{_safe(ss.supplier_name)}.pdf",
              supplier_statement_pdf(_company(), ss, db.get(Supplier, ss.supplier_id), _supplier_workers(db, ss, user), vat))
             for ss in db.scalars(stmt).all()]
    return _zip(files, f"Leistungsabrechnungen_{period}.zip")


@router.get("/invoices/zip")
def invoices_zip(date_from: Optional[date] = None, date_to: Optional[date] = None, customer_id: Optional[int] = None,
                 status: Optional[str] = None, ids: Optional[str] = None, user: User = Depends(get_current_user),
                 db: Session = Depends(get_db)):
    """已开具账单的存档 PDF（按开票日期 / 客户 / 状态筛选，或指定 ids）。"""
    _need(user, CUSTOMER_READ)
    stmt = select(Invoice).where(Invoice.invoice_no.isnot(None)).order_by(Invoice.invoice_no)
    if date_from:
        stmt = stmt.where(Invoice.issue_date >= date_from)
    if date_to:
        stmt = stmt.where(Invoice.issue_date <= date_to)
    if customer_id:
        stmt = stmt.where(Invoice.customer_id == customer_id)
    if status:
        stmt = stmt.where(Invoice.status == status)
    if ids:
        stmt = stmt.where(Invoice.id.in_([int(x) for x in ids.split(",") if x.strip().isdigit()]))
    invs = db.scalars(stmt).all()
    if len(invs) > MAX_ZIP:
        raise HTTPException(413, f"单次最多打包 {MAX_ZIP} 张")
    files = []
    for i in invs:
        data = db.get(FileBlob, i.file_id).data if i.file_id else invoice_pdf(_company(db, i.entity_id), i, json.loads(i.lines or "[]"), db.get(Customer, i.customer_id))
        files.append((f"{i.invoice_no}_{_safe(i.customer_name)}.pdf", data))
    span = f"_{date_from}_{date_to}" if (date_from or date_to) else ""
    return _zip(files, f"Rechnungen{span}_{business_date():%Y%m%d}.zip")


@router.get("/payslips")
def list_payslips(period: str = Query(...), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _need(user, PAYROLL_ROLES)
    _period(period)
    slips = db.scalars(select(Payslip).where(Payslip.period == period).order_by(Payslip.emp_no)).all()
    emps = {e.id: e for e in db.scalars(select(Employee).where(Employee.id.in_([s.employee_id for s in slips] or [0]))).all()}
    return [_slip_dict(s, emps.get(s.employee_id)) for s in slips]


def _payroll_timesheet_filter(start, end) -> tuple:
    """Own-employee hours that payroll may use: worker + employer confirmation, never the client's (pay_gate: booked own
    rows; a quantity row also needs our quantity confirmation). Same rule as employee settlements."""
    return (*pay_gate.pay_filter(), Timesheet.work_date >= start, Timesheet.work_date <= end)


def _unverified_payroll_count(db: Session, start, end, entity_id: Optional[int] = None) -> int:
    """Booked own-staff rows of the month that payroll cannot pay yet: quantity rows (piece / container) without our
    quantity confirmation (the client's confirmation is never waited for, 0.1). entity_id: only
    the rows whose work date belongs to that group company's employment relationship (contract_coverage.employer_on, the
    same routing as _payroll_rows / LODAS, DATEV per Mandant)."""
    cond = (pay_gate.quantity_pending_condition(), Timesheet.work_date >= start, Timesheet.work_date <= end)
    if entity_id is None:
        return int(db.scalar(select(func.count(Timesheet.id)).where(*cond)) or 0)
    from backend.services.contract_coverage import Employers
    rows = db.execute(select(Timesheet.employee_id, Timesheet.work_date).where(*cond)).all()
    employer = Employers(db, {emp_id for emp_id, _ in rows})
    return sum(1 for emp_id, day in rows if employer(emp_id, day) == entity_id)


def _prefix(items: list[dict], text: str) -> list[dict]:
    return [{**g, "label": f"{text}: {g['label']}"} for g in items]


def _part_lines(period: str, floor: list[dict], excess: list[dict]) -> list[dict]:
    """0.1b: the payslip lines of the floor parts (quantity not confirmed yet: clocked hours × the floor rate, one line per
    site, rate and work month) and of the excess parts (quantity confirmed: the rest of the row's amount above the floor
    paid earlier, its own line per site and work month). Earlier work months carry 「Nachberechnung MM/JJJJ」. An excess
    of 0 (piece total below the floor) gives no line: nothing more, nothing clawed back."""
    groups: dict[tuple, dict] = {}
    for p in floor:
        month = p["work_date"][:7]
        g = groups.setdefault(("floor", month, p["warehouse_code"], p["rate"]), {
            "label": f"Sockellohn {p['warehouse_code']} (Stück-/Containerarbeit, Menge noch nicht bestätigt)",
            "qty": 0.0, "unit": "Std.", "rate": p["rate"], "amount": 0.0, "part": pay_gate.FLOOR, "month": month})
        g["qty"] += float(p["hours"] or 0)
        g["amount"] += float(p["amount"] or 0)
    for p in excess:
        month = p["work_date"][:7]
        # R3-M5: split like a fully paid row (_earnings_from_timesheets): the rest of the piece / container pay, the KPI
        # premium, and the § 3b surcharge on its tax-free / taxable lines
        x = pay_gate.excess_split(p)
        g = groups.setdefault(("excess", month, p["warehouse_code"], None), {
            "label": f"Mehrbetrag Stück-/Containerlohn {p['warehouse_code']} (Menge bestätigt, über dem Sockellohn)",
            "qty": None, "unit": "", "rate": None, "amount": 0.0, "part": pay_gate.EXCESS, "month": month})
        g["amount"] += x["piece"]
        if x["kpi"]:
            g = groups.setdefault(("excess", month, "kpi", None), {
                "label": "Leistungsprämie (KPI)", "qty": None, "unit": "", "rate": None, "amount": 0.0,
                "part": pay_gate.EXCESS, "month": month})
            g["amount"] += x["kpi"]
        if x["tax_free"]:
            g = groups.setdefault(("excess", month, "sfn", None), {
                "label": "SFN-Zuschläge § 3b EStG (steuerfrei)", "qty": None, "unit": "", "rate": None, "amount": 0.0,
                "tax_free": 0.0, "sv_free": 0.0, "part": pay_gate.EXCESS, "month": month})
            g["amount"] += x["tax_free"]
            g["tax_free"] += x["tax_free"]
            g["sv_free"] += x["sv_free"]
        if x["taxable_bonus"]:
            g = groups.setdefault(("excess", month, "bonus", None), {
                "label": "Schichtzulage (steuerpflichtig)", "qty": None, "unit": "", "rate": None, "amount": 0.0,
                "part": pay_gate.EXCESS, "month": month})
            g["amount"] += x["taxable_bonus"]
    out = []
    for g in sorted(groups.values(), key=lambda g: (g["part"] != pay_gate.FLOOR, g["month"], g["label"])):
        g["amount"] = _r(g["amount"])
        for k in ("tax_free", "sv_free"):
            if k in g:
                g[k] = _r(g[k])
        if g["qty"] is not None:
            g["qty"] = round(g["qty"], 2)
        month = g.pop("month")
        if g["amount"]:
            out.append(g if month == period else _prefix([g], f"Nachberechnung {payroll_cycle.label_month(month)}")[0])
    return out


def _slip_lines(db: Session, emp: Employee, period: str, rows: list[Timesheet], only=None) -> tuple[list, list, float, int, list[str]]:
    """Earnings of one payslip. Hourly: this month's rows as usual, earlier months' late rows as Nachberechnung.
    Salaried: the fixed salary, plus the variable pay of earlier months; the hours themselves go to the Zeitkonto.
    Apprentices: the training allowance whatever the pay model says (§ 17 BBiG; 1/30 per training day when training
    starts or ends in the month, § 18 Abs. 1 Satz 2 BBiG), no MiLoG on training days (§ 22 Abs. 3 MiLoG). Every row
    is paid under the contract of its own day: the hours of an Aushilfe before the training start stay hourly
    (Grundlohn + MiLoG), training days never become Grundlohn.
    only(day) → bool: one employment relationship of a month in which the employer changed (rows = its own rows): the
    fixed salary by its share of the month's Soll, the allowance by its training days, MiLoG and the 50 % Zeitkonto cap on
    its own hours — each employer owes the minimum wage for the hours worked for it (§ 1, § 2 MiLoG)."""
    from backend.services.ausbildung import allowance_for_month
    notes: list[str] = []
    pay = payroll_cycle.DayPay(db, emp)
    fixed_by_month: dict[str, list] = defaultdict(list)    # days covered by the salary / allowance
    hourly_by_month: dict[str, list] = defaultdict(list)
    for t in rows:
        (hourly_by_month if pay(t.work_date) == "hourly" else fixed_by_month)[t.work_date.strftime("%Y-%m")].append(t)
    earnings, other = [], []
    fixed = payroll_cycle.is_salaried(emp) or allowance_for_month(db, emp.id, period, only) is not None
    hours = 0.0
    if fixed:
        salary, target = payroll_cycle.salary_for_month(db, emp, period, only)
        if target.get("apprentice"):
            label = "Ausbildungsvergütung"
            if target["allowance_days"] < target["month_days"]:
                label += f" (anteilig {target['allowance_days']}/30 Tage, § 18 BBiG)"
            if target.get("allowance_unpaid"):
                label += " abzgl. unbezahlte Abwesenheit"
            earnings.append({"label": label, "qty": None, "unit": "", "rate": None, "amount": target["allowance"]})
            if target.get("salary_part"):  # the rest of the month under a salaried contract (Übernahme)
                earnings.append({"label": f"Festgehalt (anteilig {target['salary_soll']:.1f}/{target['full']:.1f} Soll-Std.)",
                                 "qty": None, "unit": "", "rate": None, "amount": target["salary_part"]})
        elif only is None or salary:   # a relationship with no day of this month (only late variable pay): no salary line
            label = "Festgehalt" + ("" if abs(salary - target.get("base", float(emp.monthly_salary or 0))) < 0.01 else
                                    f" (anteilig {target['soll']:.1f}/{target['full']:.1f} Soll-Std.)")
            earnings.append({"label": label, "qty": None, "unit": "", "rate": None, "amount": salary})
    # rows of the one-time back pay (0.1: rows that waited for the client) are labelled Nachzahlung on the payslip
    released = pay_gate.released_ids(db, period)
    for month in sorted(fixed_by_month):
        e, o, _, _ = _earnings_from_timesheets(fixed_by_month[month], salaried=True)
        back = "Nachzahlung " if released & {t.id for t in fixed_by_month[month]} else ""
        earnings += _prefix(e, f"{back}Variable Bezüge {payroll_cycle.label_month(month)}")
        other += _prefix(o, payroll_cycle.label_month(month))
    if fixed:
        # per working day's floor: none on training days, so the allowance never triggers or offsets a MiLoG difference
        top_up, info = payroll_cycle.salary_minimum_wage_top_up(db, emp, period, salary, target, only)
        if top_up > 0:
            earnings.append({"label": "Mindestlohn-Differenz (MiLoG)", "qty": None, "unit": "", "rate": None, "amount": top_up})
        if info["over_cap"] > 0:
            notes.append(f"{emp.name}: {info['over_cap']:.1f} h über 50 % der Sollzeit — nicht ins Zeitkonto, Mindestlohn-Prüfung beachtet")
        hours = info["ist"]
    for month in sorted(hourly_by_month):
        e, o, _, _ = _earnings_from_timesheets(hourly_by_month[month])
        top_up = _minimum_wage_top_up(db, hourly_by_month[month])
        if top_up > 0:
            e.append({"label": "Mindestlohn-Differenz (MiLoG)", "qty": None, "unit": "", "rate": None, "amount": top_up})
        if month != period:
            late = "Nachzahlung" if released & {t.id for t in hourly_by_month[month]} else "Nachberechnung"
            e, o = _prefix(e, f"{late} {payroll_cycle.label_month(month)}"), _prefix(o, payroll_cycle.label_month(month))
        earnings += e
        other += o
    current = hourly_by_month.get(period, [])
    hours = round(hours + sum(float(t.hours or 0) for t in current), 2)
    return earnings, other, hours, len({t.work_date for t in (rows if fixed else current)}), notes


@router.post("/payslips/generate")
def generate_payslips(period: str = Body(..., embed=True), user: User = Depends(get_current_user),
                      db: Session = Depends(get_db)):
    """生成本月工资条草稿（可以反复生成，直到锁定）：
    按小时计薪 → 本月已确认工时 + 以前月份迟到的工时（Nachberechnung）；
    固定月薪 → 固定工资 + 上月及以前的变动部分（§3b 补贴、计件、KPI）；工时进 Zeitkonto。
    0.1b 先发保底：数量还没确认的计件 / 卸柜行（按小时计薪的日子）先发保底一行（工时 × max(合同保底时薪, 当天最低工资)），
    这一行不进 timesheet_ids、不算结算；以前发过保底、现在数量确认了的行只发超出部分（单独一行，进 timesheet_ids）。
    两部分记在 Payslip.pay_parts，锁定时写进 pay_items（每行每部分一条）。没有工时的行列在 missing_hours，不估算。
    已签发的不动；草稿保留已录入的法定扣款与手工扣款。"""
    _need(user, PAYROLL_ROLES)
    start, end = _period(period)
    if payroll_cycle.is_closed(db, period):
        raise HTTPException(400, f"{period} 已锁定，不能再重新生成；之后的变化会自动进下个月")
    ts, too_old = payroll_cycle.payroll_timesheets(db, period)
    # 0.1b floor pay first: a quantity row our side has not confirmed yet pays its floor now (not on the timesheet list:
    # the row is not settled); a row whose floor an earlier payroll paid pays only its excess (on the timesheet list)
    split_parts = payroll_cycle.pay_parts(db, period, ts)
    excess_of = {p["id"]: p for p in split_parts["excess"]}
    floor_of: dict[int, list] = defaultdict(list)
    for p in split_parts["floor"]:
        floor_of[p["employee_id"]].append(p)
    by_emp: dict[int, list] = defaultdict(list)
    for t in split_parts["full"] + [t for t in ts if t.id in excess_of]:
        by_emp[t.employee_id].append(t)
    for emp_id in floor_of:
        by_emp.setdefault(emp_id, [])
    # salaried staff get their fixed salary even in a month without variable pay
    for e in db.scalars(select(Employee).where(Employee.pay_type == "salary", Employee.status == "active")).all():
        if payroll_cycle.is_salaried(e) and (not e.join_date or e.join_date <= end):
            by_emp.setdefault(e.id, [])
    # apprentices get their allowance for every training day of the month, whatever the pay model says (§ 17 Abs. 1,
    # § 18 Abs. 1 BBiG) — e.g. before the HR job switched the pay model on the training start
    from backend.services.ausbildung import allowance_for_month, apprentices_in
    for emp_id in apprentices_in(db, start, end):
        if emp_id not in by_emp and allowance_for_month(db, emp_id, period) is not None:
            by_emp.setdefault(emp_id, [])
    # one payslip per employment relationship: the employer is the one of the contract in force on each day
    # (contract_coverage.employer_on) — a row goes to the employer of its work date, the fixed salary / allowance to the
    # employers of the month's days; an employer change during the month gives one payslip from each company
    from backend.models.group import LegalEntity
    from backend.services.contract_coverage import Employers
    employer = Employers(db, by_emp)
    legacy_unique = payroll_cycle.legacy_payslip_unique(db)
    names = {x.id: x.short_name or x.name for x in db.scalars(select(LegalEntity)).all()}
    label = lambda x: names.get(x) or (f"公司 #{x}" if x else "未指定公司")  # noqa: E731
    created = updated = skipped = split = removed = 0
    notes: list[str] = []
    # 0.1b: a draft of this month that carried floor / excess parts while its employee has nothing left in this run (e.g.
    # the floor was paid by the close of an earlier month in the meantime): it would pay a part twice — removed
    for p in db.scalars(select(Payslip).where(Payslip.period == period, Payslip.status == "draft",
                                              Payslip.pay_parts.is_not(None))).all():
        if p.employee_id not in by_emp:
            notes.append(f"{p.emp_name}：工资条草稿 {p.slip_no} 已删除——它的保底 / 超出部分已经在别的工资月发过，本月这个人没有要发的了")
            db.delete(p)
            removed += 1
    for emp_id, rows in by_emp.items():
        emp = db.get(Employee, emp_id)
        if emp is None:
            continue
        fixed_days: list = []
        if payroll_cycle.is_salaried(emp) or allowance_for_month(db, emp_id, period) is not None:
            pay = payroll_cycle.DayPay(db, emp)
            fixed_days = [d for d in payroll_cycle.employed_days(emp, period) if not pay.training or pay(d) != "hourly"]
        floor_days = [date.fromisoformat(p["work_date"]) for p in floor_of.get(emp_id, [])]
        order = employer.over(emp_id, [t.work_date for t in rows] + floor_days + fixed_days) or [employer(emp_id, end)]
        parts = {x: [t for t in rows if employer(emp_id, t.work_date) == x] for x in order}
        floors = {x: [p for p in floor_of.get(emp_id, []) if employer(emp_id, date.fromisoformat(p["work_date"])) == x]
                  for x in order}
        many = len(parts) > 1
        split += many
        existing = db.scalars(select(Payslip).where(Payslip.period == period, Payslip.employee_id == emp_id)
                              .order_by(Payslip.id)).all()
        issued = [p for p in existing if p.status != "draft"]
        if issued:
            # once a payslip of this employee for this month is issued, the month is never re-cut for them: no second
            # slip for another company, no changed draft (a later employer or pay-model change must not pay the fixed
            # salary or the same days twice). Late hours carry into the next open month (Nachberechnung).
            skipped += 1
            drafts = [p for p in existing if p.status == "draft"]
            if many or drafts or any(p.entity_id not in parts for p in issued):
                notes.append(f"{emp.name}：本月已有签发的工资条（{'、'.join(p.slip_no or str(p.id) for p in issued)}），"
                             "不再为这个人生成或改动本月工资条；本月之后录入的工时顺延到下个月补发，确需补发请走工资更正")
            continue
        mine: dict = {x: next((p for p in existing if p.entity_id == x), None) for x in parts}
        for x in parts:   # a payslip from before payslips per employer (no company recorded) is this employer's
            if mine[x] is None and x is not None:
                mine[x] = next((p for p in existing if p.entity_id is None and p not in mine.values()), None)
        for p in existing:   # a company the employee has no day with any more this month (e.g. the contract was corrected)
            if p in mine.values():
                continue
            if p.status == "draft":
                db.delete(p)
                removed += 1
                notes.append(f"{emp.name}：{label(p.entity_id)} 的工资条草稿 {p.slip_no} 已删除——这个月没有属于 {label(p.entity_id)} 的劳动关系了")
            else:
                notes.append(f"{emp.name}：已签发的工资条 {p.slip_no}（{label(p.entity_id)}）和这个月的劳动关系对不上，请撤回后重新生成，或下个月更正")
        db.flush()
        # defence in depth: a timesheet already on an issued payslip (any company, any month) is never paid on a second one,
        # e.g. after an employer change entered for a month that was already issued
        held = {i for p in db.scalars(select(Payslip).where(Payslip.employee_id == emp_id, Payslip.status != "draft")).all()
                for i in json.loads(p.timesheet_ids or "[]")}
        for x, xrows in parts.items():
            s = mine[x]
            if s is not None and s.status != "draft":
                skipped += 1
                continue
            paid = [t for t in xrows if t.id in held]
            if paid:
                xrows = [t for t in xrows if t.id not in held]
                notes.append(f"{emp.name}：{len(paid)} 条工时（{'、'.join(t.ts_no for t in paid[:5])}{' 等' if len(paid) > 5 else ''}）"
                             f"已经在签发的工资条上，{label(x)} 的工资条不再算一次。归属不对的话请撤回那张工资条后重新生成，或按工资更正流程处理")
                if s is None and not xrows and not floors[x] and not any(employer(emp_id, d) == x for d in fixed_days):
                    continue
            if s is None and legacy_unique and db.scalar(select(Payslip.id).where(
                    Payslip.period == period, Payslip.employee_id == emp_id).limit(1)):
                # an older SQLite database keeps one payslip per employee and month in its table definition
                notes.append(f"{emp.name} 本月有两家雇主公司（{'、'.join(label(y) for y in parts)}），但这个数据库是旧的 SQLite 库，"
                             f"工资条表还只允许每人每月一张：{label(x)} 的工资条没有生成，这些天的工资先留着不结算。"
                             "每段劳动关系一张工资条需要 PostgreSQL（生产环境用的就是）；请联系管理员（需确认）")
                continue
            only = (lambda d, x=x: employer(emp_id, d) == x) if many else None
            xfull = [t for t in xrows if t.id not in excess_of]
            xexcess = [excess_of[t.id] for t in xrows if t.id in excess_of]
            xfloor = floors[x]
            earnings, auto_other, hours, days, n = _slip_lines(db, emp, period, xfull, only)
            notes += n
            # 0.1b: the floor and the excess, each its own line (not part of the MiLoG top-up of the other rows: a floor
            # pays at least the minimum of its own hours, an excess comes on top of a floor already paid)
            earnings += _part_lines(period, xfloor, xexcess)
            now_floor = [p for p in xfloor if p["work_date"][:7] == period]
            hours = round(hours + sum(float(p["hours"] or 0) for p in now_floor), 2)
            days += len({p["work_date"] for p in now_floor}
                        - {t.work_date.isoformat() for t in xfull if t.work_date.strftime("%Y-%m") == period})
            if s is None:
                s = Payslip(slip_no=next_sequence_no(db, Payslip, Payslip.slip_no, f"LA-{period.replace('-', '')}-"),
                            period=period, employee_id=emp_id, emp_no=emp.emp_no, emp_name=emp.name, entity_id=x,
                            statutory="{}", statutory_source="none")
                db.add(s)
                db.flush()
                created += 1
                manual = []
            else:
                manual = [o for o in json.loads(s.other_deductions or "[]") if not o.get("auto")]
                updated += 1
            s.entity_id = x
            s.emp_name = emp.name
            s.earnings = json.dumps(earnings, ensure_ascii=False)
            s.other_deductions = json.dumps([{**o, "auto": True} for o in auto_other] + manual, ensure_ascii=False)
            s.total_hours, s.work_days = hours, days
            s.timesheet_ids = json.dumps(sorted(t.id for t in xrows))
            s.pay_parts = (json.dumps({pay_gate.FLOOR: xfloor, pay_gate.EXCESS: xexcess}, ensure_ascii=False)
                           if xfloor or xexcess else None)
            _recalc(s)
        if many:
            notes.append(f"{emp.name} 本月换了雇主公司：{' → '.join(label(y) for y in parts)}，每家公司一张工资条，只算自己的天数"
                         "（固定月薪按各自的应工作时数折算，MiLoG 补差和 Zeitkonto 各自算）")
    db.commit()
    released = pay_gate.released_ids(db, period)
    return {"period": period, "created": created, "updated": updated, "skipped_issued": skipped, "employees": len(by_emp),
            "employer_changes": split, "removed_drafts": removed,
            "late_from_earlier_months": sum(1 for t in ts if t.work_date < start), "too_old_unpaid": too_old, "notes": notes,
            "unverified_timesheets": _unverified_payroll_count(db, start, end),
            # 0.1: rows the worker disputed are paid as the employer recorded them, and listed here
            "worker_disputed": _disputed_in_run(db, ts),
            "backlog_rows": sum(1 for t in ts if t.id in released),
            # 0.1b floor pay first: floors paid now, excesses paid now, rows without clocked hours (nothing estimated)
            "floor_parts": len(split_parts["floor"]), "floor_amount": _r(sum(p["amount"] for p in split_parts["floor"])),
            "excess_parts": len(split_parts["excess"]), "excess_amount": _r(sum(p["amount"] for p in split_parts["excess"])),
            "missing_hours": split_parts["missing_hours"],
            # R3-M1: rows whose floor another row already pays (same work): no floor, listed
            "floor_duplicates": split_parts["floor_duplicates"]}


def _disputed_in_run(db: Session, rows: list[Timesheet]) -> list[dict]:
    """Rows of this payroll run with an open worker dispute: paid as the employer recorded them (pay_gate), listed so the
    difference is settled in a later month (paid on top, or corrected — never deducted on its own)."""
    disputes = pay_gate.worker_disputes(db, [t.id for t in rows])
    return [{"id": t.id, "ts_no": t.ts_no, "employee_id": t.employee_id, "emp_no": t.emp_no, "emp_name": t.emp_name,
             "work_date": t.work_date.isoformat(), "hours": float(t.hours or 0), "pieces": float(t.pieces or 0),
             "amount": _r(t.amount_total), "kinds": disputes[t.id]["kinds"], "comment": disputes[t.id]["comment"],
             "claimed": disputes[t.id]["claimed"], "paid_as": "雇主记录"}
            for t in rows if t.id in disputes]


class SlipUpdate(BaseModel):
    statutory: Optional[dict[str, float]] = None
    other_deductions: Optional[list[dict]] = None
    notes: Optional[str] = Field(None, max_length=1000)


def _get_slip(db: Session, sid: int) -> Payslip:
    s = db.get(Payslip, sid)
    if s is None:
        raise HTTPException(404, "工资条不存在")
    return s


@router.get("/payslips/{sid}")
def get_payslip(sid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _need(user, PAYROLL_ROLES)
    s = _get_slip(db, sid)
    return _slip_dict(s, db.get(Employee, s.employee_id))


@router.put("/payslips/{sid}")
def update_payslip(sid: int, body: SlipUpdate, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _need(user, PAYROLL_ROLES)
    s = _get_slip(db, sid)
    if s.status != "draft":
        raise HTTPException(400, "已签发的工资条不能修改")
    if body.statutory is not None:
        bad = [k for k in body.statutory if k not in STAT_KEYS]
        if bad or any(v < 0 for v in body.statutory.values()):
            raise HTTPException(400, f"法定扣款字段无效：{bad or '金额不能为负'}")
        s.statutory = json.dumps({k: _r(v) for k, v in body.statutory.items() if v}, ensure_ascii=False)
        s.statutory_source = "manual" if any(body.statutory.values()) else "none"
    if body.other_deductions is not None:
        # an advance line keeps the company whose advance it recovers (cash.deduct_advance: another group company's box
        # paid it, the two settle it between them) — only as the slip already had it
        settled = {o["advance_entity_id"] for o in json.loads(s.other_deductions or "[]")
                   if o.get("advance") and "advance_entity_id" in o}
        clean = []
        for o in body.other_deductions:
            label = str(o.get("label") or "").strip()[:100]
            amt = float(o.get("amount") or 0)
            if label and amt:
                keep = (o.get("advance") and isinstance(o.get("advance_entity_id", ""), (int, type(None)))
                        and o.get("advance_entity_id", "") in settled)
                clean.append({"label": label, "amount": _r(amt), **({"auto": True} if o.get("auto") else {}),
                              **({"advance": True} if o.get("advance") else {}),
                              **({"advance_entity_id": o["advance_entity_id"]} if keep else {})})
        s.other_deductions = json.dumps(clean, ensure_ascii=False)
    if body.notes is not None:
        s.notes = body.notes.strip() or None
    _recalc(s)
    db.commit()
    return _slip_dict(s, db.get(Employee, s.employee_id))


def _de_float(v) -> float:
    """'1.234,56' / '1234.56' / '' → float"""
    v = (v or "").strip().replace("€", "").replace(" ", "")
    if "," in v:
        v = v.replace(".", "").replace(",", ".")
    try:
        return float(v or 0)
    except ValueError:
        return 0.0


def _employee_by_number(db: Session, raw: Optional[str], where: tuple, spellings: dict) -> Optional[Employee]:
    """The employee with this number, found as ops_ingest.Matcher._by_number finds it (0.12): the number exactly as
    written, then the normalised number (normalize_emp_no), then the one employee whose stored number normalises to it
    (employees.emp_no not cleaned up yet; two such people → nobody). where: extra conditions (the company's scope).
    spellings: a dict the caller keeps for one import; filled from the employees table on first use."""
    raw = (raw or "").strip()
    number = normalize_emp_no(raw)
    if not number:
        return None
    for value in dict.fromkeys((raw, number)):
        emp = db.scalar(select(Employee).where(Employee.emp_no == value, *where))
        if emp is not None:
            return emp
    if not spellings:
        spellings[""] = []   # read
        for emp_id, stored in db.execute(select(Employee.id, Employee.emp_no)).all():
            normalized = normalize_emp_no(stored)
            if normalized and normalized != stored:
                spellings.setdefault(normalized, []).append(emp_id)
    ids = spellings.get(number, [])
    if len(ids) != 1:
        return None
    return db.scalar(select(Employee).where(Employee.id == ids[0], *where))


@router.post("/payslips/import-statutory")
async def import_statutory(period: str = Query(...), file: UploadFile = File(...),
                           entity_id: Optional[int] = Query(None, description="集团公司（多家公司时必填：DATEV 人员编号只在一家公司内唯一）"),
                           user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """导入工资核算结果（CSV，分号或逗号分隔）：列 pnr 或 emp_no，lst, soli, kist, kv, rv, av, pv。
    Each GmbH is its own DATEV Mandant, so the same PNR can exist in every company: with several companies the file is
    imported for one company (entity_id, same scope as its LODAS export) and only its employees are matched. A PNR that
    still maps to more than one employee is reported as ambiguous and never applied (emp_no is unique and always safe).
    An emp_no of another company's employee is unmatched (and listed in other_company), never resolved through the PNR;
    a PNR whose employee has a different emp_no than the row is ambiguous."""
    _need(user, PAYROLL_ROLES)
    _period(period)
    scope = _datev_scope(db, entity_id)
    in_scope = _datev_where(scope, Employee.entity_id)
    if in_scope:
        # the company's people this month: those it employs now and those it pays a payslip of this month to (an employee
        # who changed employer during the month is in both companies' files, each for that company's own payslip)
        paid_here = select(Payslip.employee_id).where(Payslip.period == period, Payslip.entity_id == scope["entity_id"])
        in_scope = (or_(in_scope[0], Employee.id.in_(paid_here)),)
    raw = (await file.read(2 * 1024 * 1024)).decode("utf-8-sig", errors="replace")
    delim = ";" if raw.count(";") >= raw.count(",") else ","
    reader = csv.DictReader(io.StringIO(raw), delimiter=delim)
    alias = {"lohnsteuer": "lst", "solidaritätszuschlag": "soli", "kirchensteuer": "kist", "krankenversicherung": "kv",
             "rentenversicherung": "rv", "arbeitslosenversicherung": "av", "pflegeversicherung": "pv",
             "personalnummer": "pnr", "pers.-nr.": "pnr", "工号": "emp_no"}
    matched, unmatched, ambiguous, locked = 0, [], [], 0
    other_company: list[str] = []  # emp_no of another company's employee (also in unmatched): wrong company chosen?
    spellings: dict[str, list[int]] = {}   # _employee_by_number: stored numbers not normalised yet, read once
    for row in reader:
        r = {alias.get((k or "").strip().lower(), (k or "").strip().lower()): (v or "").strip() for k, v in row.items()}
        key = r.get("emp_no") or r.get("pnr")
        emp = None
        if r.get("emp_no"):
            # 0.12 (B2-I5): the number as the advisor's file writes it (lower case, full-width, spaces) finds its person
            # the way the ingest does (ops_ingest.Matcher._by_number)
            emp = _employee_by_number(db, r["emp_no"], in_scope, spellings)
            if emp is None and _employee_by_number(db, r["emp_no"], (), spellings) is not None:
                # the person is employed by another company: never fall back to the PNR (it repeats between the Mandanten)
                unmatched.append(key)
                other_company.append(r["emp_no"])
                continue
        if emp is None and r.get("pnr"):
            hits = db.scalars(select(Employee).where(Employee.datev_pnr == r["pnr"], *in_scope).limit(2)).all()
            if len(hits) > 1:  # the same PNR twice in this company (or across companies without one chosen): never guess
                ambiguous.append(r["pnr"])
                continue
            emp = hits[0] if hits else None
            if emp is not None and r.get("emp_no") and normalize_emp_no(emp.emp_no) != normalize_emp_no(r["emp_no"]):
                # PNR and emp_no name two people
                ambiguous.append(f"{r['pnr']}（CSV 工号 {r['emp_no']}，系统里这个 PNR 是 {emp.emp_no}）")
                continue
        # the payslip of the selected company (a month with two employers has one payslip per company; a payslip from
        # before payslips per employer belongs to the employer recorded on the employee, as its letterhead)
        s = next((p for p in db.scalars(select(Payslip).where(Payslip.period == period, Payslip.employee_id == emp.id)
                                         .order_by(Payslip.entity_id.is_(None), Payslip.id)).all()
                  if _datev_owns(scope, _slip_employer(p, emp))), None) if emp else None
        if s is None:
            unmatched.append(key)
            continue
        if s.status != "draft":
            locked += 1
            continue
        stat = {}
        for k in STAT_KEYS:
            v = _de_float(r.get(k))
            if v:
                stat[k] = _r(abs(v))
        s.statutory = json.dumps(stat)
        s.statutory_source = "import"
        _recalc(s)
        matched += 1
    db.commit()
    return {"matched": matched, "unmatched": unmatched, "ambiguous": ambiguous, "other_company": other_company,
            "skipped_issued": locked, "entity_id": scope["entity_id"], "entity_code": scope["code"]}


@router.get("/payslips/{sid}/pdf")
def payslip_file(sid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _need(user, PAYROLL_ROLES)
    s = _get_slip(db, sid)
    return _pdf_response(_render_slip(db, s), f"Entgeltabrechnung_{s.emp_no}_{s.period}.pdf")


def _render_slip(db: Session, s: Payslip) -> bytes:
    if s.status == "issued" and s.document_id:
        d = db.get(EmployeeDocument, s.document_id)
        if d is not None:
            return db.get(FileBlob, d.file_id).data
    emp = db.get(Employee, s.employee_id)
    return payslip_pdf(_company(db, _slip_employer(s, emp)), s, emp, json.loads(s.earnings or "[]"),
                       json.loads(s.statutory or "{}"), json.loads(s.other_deductions or "[]"))


def _slip_employer(s: Payslip, emp: Optional[Employee]) -> Optional[int]:
    """The company whose letterhead a payslip carries: the employer of its employment relationship (Payslip.entity_id), for
    a payslip from before that the employer recorded on the employee."""
    return s.entity_id if s.entity_id is not None else (emp.entity_id if emp is not None else None)


@router.post("/payslips/issue")
def issue_payslips(ids: list[int] = Body(..., embed=True), user: User = Depends(get_current_user),
                   db: Session = Depends(get_db)):
    """签发：锁定、生成 PDF 存入员工档案（薪资类），工人可在「我的工资条」查看。"""
    _need(user, PAYROLL_ROLES)
    issued = 0
    for sid in ids:
        s = db.get(Payslip, sid)
        if s is None or s.status != "draft":
            continue
        s.status, s.issued_by, s.issued_at = "issued", user.display_name, datetime.utcnow()
        emp = db.get(Employee, s.employee_id)
        data = payslip_pdf(_company(db, _slip_employer(s, emp)), s, emp, json.loads(s.earnings or "[]"), json.loads(s.statutory or "{}"),
                           json.loads(s.other_deductions or "[]"))
        blob = store_bytes(db, data, f"Entgeltabrechnung_{s.emp_no}_{s.period}.pdf", PDF, user.display_name)
        doc = EmployeeDocument(employee_id=s.employee_id, category="salary", title=f"Entgeltabrechnung {s.period}",
                               file_id=blob.id, source="generated", uploaded_by=user.display_name, notes=s.slip_no)
        db.add(doc)
        db.flush()
        s.document_id = doc.id
        issued += 1
    db.commit()
    return {"issued": issued}


@router.post("/payslips/{sid}/revoke")
def revoke_payslip(sid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """撤回签发（仅管理员）：档案中的 PDF 软删除，工资条回到草稿。"""
    _need(user, {"admin"})
    s = _get_slip(db, sid)
    if s.status != "issued":
        raise HTTPException(400, "只有已签发的工资条可以撤回")
    if s.document_id and (d := db.get(EmployeeDocument, s.document_id)):
        d.is_deleted, d.deleted_by, d.deleted_at = True, user.display_name, datetime.utcnow()
    s.status, s.document_id, s.issued_at, s.issued_by = "draft", None, None, None
    db.commit()
    return _slip_dict(s)


def _my_employee(user: User, db: Session) -> Employee:
    emp = db.scalar(select(Employee).where(Employee.user_id == user.id))
    if emp is None and user.role == "worker" and user.display_name:
        # Legacy fallback for unlinked worker accounts only; never for sup/wh/fin/... accounts
        # that merely share a display name with an employee.
        matches = db.scalars(select(Employee).where(Employee.name == user.display_name,
                                                    Employee.user_id.is_(None)).limit(2)).all()
        emp = matches[0] if len(matches) == 1 else None
    if emp is None:
        raise HTTPException(404, "账号未关联员工档案")
    return emp


@router.get("/my/payslips")
def my_payslips(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if user.role == "client":
        raise HTTPException(403, "Forbidden")
    emp = _my_employee(user, db)
    slips = db.scalars(select(Payslip).where(Payslip.employee_id == emp.id, Payslip.status == "issued")
                       .order_by(Payslip.period.desc())).all()
    return [{"id": s.id, "period": s.period, "gross": s.gross, "net": s.net, "payout": s.payout,
             "total_hours": s.total_hours, "work_days": s.work_days, "issued_at": s.issued_at,
             "has_statutory": s.statutory_source in ("manual", "import")} for s in slips]


@router.get("/my/payslips/{sid}/pdf")
def my_payslip_pdf(sid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if user.role == "client":
        raise HTTPException(403, "Forbidden")
    emp = _my_employee(user, db)
    s = db.get(Payslip, sid)
    if s is None or s.employee_id != emp.id or s.status != "issued":
        raise HTTPException(404, "工资条不存在")
    return _pdf_response(_render_slip(db, s), f"Entgeltabrechnung_{s.period}.pdf")


# ═════════════════════════════════════════════════════════════════════
#  供应商结算单
# ═════════════════════════════════════════════════════════════════════
def _supplier_scope(user: User, ss: SupplierSettlement) -> None:
    if user.role == "sup":
        _require_supplier_statement_access(user)
        if ss.supplier_id != user.bound_supplier_id:
            raise HTTPException(404, "结算单不存在")
    else:
        require_global_roles(user, FIN_ROLES | {"hr", "mgr"})


def _supplier_statement_timesheets(ss: SupplierSettlement):
    """Timesheets behind one supplier settlement — same filter/grouping as settlements.generate (supplier + biz_line).
    B2B rule (money-12, until the owner decides 0.17 / 6.11): worker + employer confirmed and the client accepted the row
    — AÜG / legacy: the client confirmed this person's row; Werk / Dienst: the delivery proof the billing gate uses
    (verification_cases.b2b_client_accepted_condition)."""
    from sqlalchemy.orm import object_session
    from backend.services.verification_cases import b2b_client_accepted_condition
    start, end = _period(ss.period)
    where = [Timesheet.approval_status == "booked", Timesheet.source_type == "supplier",
             Timesheet.supplier_id == ss.supplier_id, Timesheet.work_date >= start, Timesheet.work_date <= end,
             Timesheet.biz_line.is_(None) if ss.biz_line is None else Timesheet.biz_line == ss.biz_line]
    return select(Timesheet).where(*where, timesheet_tripartite_verified_condition(),
                                   b2b_client_accepted_condition(object_session(ss), *where))


def _supplier_workers(db: Session, ss: SupplierSettlement, user: User) -> list[dict]:
    rows = db.scalars(_supplier_statement_timesheets(ss)).all()
    agg: dict[int, dict] = {}
    for t in rows:
        a = agg.setdefault(t.employee_id, {"emp_no": t.emp_no, "name": t.emp_name, "dates": set(), "hours": 0.0, "amount": 0.0})
        a["dates"].add(t.work_date)
        a["hours"] += float(t.hours or 0)
        a["amount"] += float(t.amount_total or 0)
    return sorted([{"emp_no": a["emp_no"], "name": a["name"], "days": len(a["dates"]), "hours": round(a["hours"], 2),
                    "amount": _r(a["amount"])} for a in agg.values()], key=lambda x: x["name"])


@router.get("/supplier-statements")
def list_supplier_statements(period: str = Query(...), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require_supplier_statement_access(user)
    stmt = select(SupplierSettlement).where(SupplierSettlement.period == period).order_by(SupplierSettlement.supplier_name)
    if user.role == "sup":
        stmt = stmt.where(SupplierSettlement.supplier_id == user.bound_supplier_id)
    vat = float(settings_store.get("vat_rate") or 0)
    return [{"id": s.id, "settle_no": s.settle_no, "period": s.period, "supplier_id": s.supplier_id,
             "supplier_name": s.supplier_name, "employee_count": s.employee_count, "total_hours": s.total_hours,
             "net": s.total_amount, "vat": _r(s.total_amount * vat), "gross": _r(s.total_amount * (1 + vat)),
             "status": s.status, "invoice_no": s.invoice_no, "invoice_date": s.invoice_date}
            for s in db.scalars(stmt).all()]


@router.get("/supplier-statements/{settle_id}")
def supplier_statement(settle_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    ss = db.get(SupplierSettlement, settle_id)
    if ss is None:
        raise HTTPException(404, "结算单不存在")
    _supplier_scope(user, ss)
    return {"settle_no": ss.settle_no, "period": ss.period, "supplier_name": ss.supplier_name,
            "total_amount": ss.total_amount, "total_hours": ss.total_hours, "workers": _supplier_workers(db, ss, user)}


@router.get("/supplier-statements/{settle_id}/pdf")
def supplier_statement_file(settle_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    ss = db.get(SupplierSettlement, settle_id)
    if ss is None:
        raise HTTPException(404, "结算单不存在")
    _supplier_scope(user, ss)
    data = supplier_statement_pdf(_company(), ss, db.get(Supplier, ss.supplier_id), _supplier_workers(db, ss, user),
                                  float(settings_store.get("vat_rate") or 0))
    return _pdf_response(data, f"Leistungsabrechnung_{ss.settle_no}.pdf")


@router.get("/supplier-statements/{settle_id}/csv")
def supplier_statement_csv(settle_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    ss = db.get(SupplierSettlement, settle_id)
    if ss is None:
        raise HTTPException(404, "结算单不存在")
    _supplier_scope(user, ss)
    stmt = _supplier_statement_timesheets(ss)
    rows = db.scalars(stmt.order_by(Timesheet.work_date, Timesheet.emp_name)).all()
    buf = io.StringIO()
    buf.write("﻿")
    w = csv.writer(buf, delimiter=";")
    w.writerow(["Datum", "Pers.-Nr.", "Name", "Lager", "Beginn", "Ende", "Stunden", "Betrag"])
    for t in rows:
        w.writerow([t.work_date.strftime("%d.%m.%Y"), t.emp_no, t.emp_name, t.warehouse_code, t.start_time or "",
                    t.end_time or "", f"{t.hours:.2f}".replace(".", ","), f"{t.amount_total:.2f}".replace(".", ",")])
    return _file(buf.getvalue().encode("utf-8"), f"Leistungsnachweis_{ss.settle_no}.csv", "text/csv; charset=utf-8")


# ═════════════════════════════════════════════════════════════════════
#  甲方客户
# ═════════════════════════════════════════════════════════════════════
class CustomerIn(BaseModel):
    name: str = Field(..., min_length=2, max_length=150)
    address: Optional[str] = Field(None, max_length=500)
    country: str = Field("DE", min_length=2, max_length=2)
    vat_id: Optional[str] = Field(None, max_length=30)
    email: Optional[str] = Field(None, max_length=120)
    contact: Optional[str] = Field(None, max_length=100)
    phone: Optional[str] = Field(None, max_length=30)
    payment_days: Optional[int] = Field(None, ge=0, le=365)
    reverse_charge: bool = False
    buyer_reference: Optional[str] = Field(None, max_length=100)
    warehouse_codes: list[str] = []
    datev_account: Optional[str] = Field(None, max_length=10)
    is_active: bool = True
    notes: Optional[str] = None
    company_number: Optional[str] = Field(None, max_length=80)
    legal_form: Optional[str] = Field(None, max_length=80)
    registry_source: Optional[str] = Field(None, max_length=80)


def _cust_dict(c: Customer) -> dict:
    d = {col.name: getattr(c, col.name) for col in Customer.__table__.columns}
    d["warehouse_codes"] = [x for x in (c.warehouse_codes or "").split(",") if x]
    d["debitor"] = c.datev_account or str(int(settings_store.get("datev_debitor_start") or 10000) + c.id)
    return d


@router.get("/customers")
def list_customers(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _need(user, CUSTOMER_READ)
    return [_cust_dict(c) for c in db.scalars(select(Customer).order_by(Customer.is_active.desc(), Customer.name)).all()]


@router.get("/customers/lookup")
def lookup_customers(q: str = Query(..., min_length=2, max_length=120),
                     user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Qonto-style client chooser: saved customers first; optional company-register enrichment when configured."""
    _need(user, CUSTOMER_READ)
    term = q.strip()
    pattern = f"%{term}%"
    local = db.scalars(select(Customer).where(or_(
        Customer.name.ilike(pattern), Customer.vat_id.ilike(pattern),
        Customer.company_number.ilike(pattern),
    )).order_by(Customer.is_active.desc(), Customer.name).limit(10)).all()
    registry, warning = [], None
    api_token = os.environ.get("OPENCORPORATES_API_TOKEN", "").strip()
    if api_token and len(term) >= 3:
        try:
            query = urlencode({"q": term, "jurisdiction_code": "de", "per_page": 8})
            req = Request(f"https://api.opencorporates.com/v0.4/companies/search?{query}",
                          headers={"X-API-TOKEN": api_token, "Accept": "application/json"})
            with urlopen(req, timeout=6) as response:
                payload = json.loads(response.read(1_000_000).decode("utf-8"))
            for item in (payload.get("results", {}).get("companies") or []):
                company = item.get("company") or {}
                registry.append({
                    "name": company.get("name") or "",
                    "address": company.get("registered_address_in_full") or "",
                    "country": "DE",
                    "company_number": company.get("company_number"),
                    "legal_form": company.get("company_type"),
                    "registry_source": "OpenCorporates",
                    "registry_status": company.get("current_status"),
                    "registry_url": company.get("opencorporates_url") or company.get("registry_url"),
                })
        except Exception:
            warning = "企业登记搜索暂不可用，可继续手动填写。"
    return {"customers": [_cust_dict(c) for c in local], "registry": registry,
            "registry_configured": bool(api_token), "warning": warning}


def _apply_customer(c: Customer, body: CustomerIn) -> None:
    data = body.model_dump()
    data["warehouse_codes"] = ",".join(sorted({w.strip().upper() for w in body.warehouse_codes if w.strip()})) or None
    data["country"] = body.country.upper()
    for k, v in data.items():
        setattr(c, k, v.strip() if isinstance(v, str) else v)


@router.post("/customers", status_code=201)
def create_customer(body: CustomerIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _need(user, FIN_ROLES)
    c = Customer()
    _apply_customer(c, body)
    db.add(c)
    db.commit()
    return _cust_dict(c)


@router.put("/customers/{cid}")
def update_customer(cid: int, body: CustomerIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _need(user, FIN_ROLES)
    c = db.get(Customer, cid)
    if c is None:
        raise HTTPException(404, "客户不存在")
    _apply_customer(c, body)
    db.commit()
    return _cust_dict(c)


# ═════════════════════════════════════════════════════════════════════
#  甲方账单
# ═════════════════════════════════════════════════════════════════════
def _inv_dict(i: Invoice) -> dict:
    d = {c.name: getattr(i, c.name) for c in Invoice.__table__.columns}
    d["lines"] = json.loads(i.lines or "[]")
    line_warnings = [l["warning"] for l in d["lines"] if isinstance(l, dict) and l.get("warning")]
    if line_warnings:  # e.g. a deducted advance invoice from before invoices had a company (_apply_advance_deductions)
        d["warnings"] = line_warnings
    return d


class InvoiceEntityIn(BaseModel):
    entity_id: int


@router.put("/invoices/{iid}/entity")
def set_invoice_entity(iid: int, body: InvoiceEntityIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Draft only: which group company issues this invoice (letterhead, VAT ID, number series)."""
    _need(user, FIN_ROLES)
    from backend.models.group import LegalEntity
    inv = _get_inv(db, iid)
    if inv.status != "draft":
        raise HTTPException(400, "已开具的账单不能改开票公司")
    # an intercompany draft (services/group.py create_intercompany_invoice: group customer, note "Konzernüberlassung…" /
    # "Konzernumlage…"): the statement finds it by its issuer, the lender (_existing_invoice); under another issuer the
    # same hours or fee would be invoiced again
    cust = db.get(Customer, inv.customer_id) if inv.customer_id else None
    if (body.entity_id != inv.entity_id and cust is not None and cust.group_entity_id is not None
            and (inv.kind or "invoice") == "invoice" and (inv.notes or "").startswith(("Konzernüberlassung", "Konzernumlage"))):
        raise HTTPException(409, "集团内部发票的开票公司由内部结算决定，不能改")
    if db.get(LegalEntity, body.entity_id) is None:
        raise HTTPException(404, "公司不存在")
    inv.entity_id = body.entity_id
    if inv.document_type == "final_invoice":  # the deductions depend on the issuer: keep the draft equal to what issuing gives
        _totals(inv, _apply_advance_deductions(db, inv, json.loads(inv.lines or "[]")))
    db.commit()
    return _inv_dict(inv)


def _apply_advance_deductions(db: Session, inv: Invoice, lines: list[dict]) -> list[dict]:
    """A final invoice (Schlussrechnung) must deduct the advance invoices already issued for the same
    customer and service period, showing their net amounts and VAT (§ 14 Abs. 5 UStG).
    Deduction lines are always rebuilt here; client-supplied ones are discarded."""
    lines = [l for l in lines if l.get("source") != "advance_deduction"]
    # kind is None on a new, not yet flushed draft (create_draft): the column default only applies on INSERT
    if inv.document_type != "final_invoice" or (getattr(inv, "kind", None) or "invoice") != "invoice":
        return lines
    cancelled = select(Invoice.cancels_id).where(Invoice.cancels_id.is_not(None))
    # only the issuer's own advance payments (§ 14 Abs. 5 Satz 2 UStG): never another group company's advance invoice.
    # An advance without a company was issued before invoices had one (a single issuer then): it counts for every issuer,
    # else nobody deducts it and the customer pays the prepayment twice.
    same_issuer = (or_(Invoice.entity_id == inv.entity_id, Invoice.entity_id.is_(None)) if inv.entity_id is not None
                   else Invoice.entity_id.is_(None))
    advances = db.scalars(select(Invoice).where(
        Invoice.customer_id == inv.customer_id, Invoice.document_type == "advance_invoice", Invoice.kind == "invoice",
        Invoice.invoice_no.is_not(None), Invoice.status.in_(["issued", "paid"]), Invoice.id.not_in(cancelled),
        Invoice.period_from <= inv.period_to, Invoice.period_to >= inv.period_from, same_issuer,
    ).order_by(Invoice.issue_date, Invoice.id)).all()
    if not advances:
        return lines
    used = _advance_users(db, inv)
    several = None
    for adv in advances:
        if _advance_used(adv, used.get(adv.id)):
            continue
        issued = f" vom {adv.issue_date:%d.%m.%Y}" if adv.issue_date else ""
        line = {"description": f"abzüglich Abschlagsrechnung {adv.invoice_no}{issued} "
                               f"(netto {adv.net:.2f} €, USt {adv.vat:.2f} €)",
                "qty": -1, "unit": "", "unit_price": float(adv.net or 0), "source": "advance_deduction",
                "advance_invoice_id": adv.id, "warehouse": None}
        if adv.entity_id is None:
            if several is None:
                from backend.services.group import active_entities
                several = len(active_entities(db)) > 1
            if several:  # internal hint for finance (shown as a warning of the invoice, never printed on it)
                line["warning"] = (f"预付款发票 {adv.invoice_no} 是发票还没有开票公司时开的，已按同一客户同一期间的预付款扣除："
                                   "请确认这笔预付款确实是本账单的开票公司收的（§ 14 Abs. 5 UStG 只能扣自己的预付款）；"
                                   "如果是集团里另一家公司收的，请先把本账单的开票公司改成那家公司再开具")
        lines.append(line)
    return lines


def _advance_users(db: Session, inv: Invoice) -> dict[int, list[tuple]]:
    """advance invoice id → [(issuer entity_id, invoice_no)] of the other final invoices of this customer that deducted it.
    Only issued or paid, not cancelled ones: a draft may hold a deduction (create_draft, a saved draft) but must not use the
    advance up, else a final invoice issued meanwhile bills the full amount and the advance is deducted by nobody."""
    cancelled = select(Invoice.cancels_id).where(Invoice.cancels_id.is_not(None))
    used: dict[int, list[tuple]] = defaultdict(list)
    for other in db.scalars(select(Invoice).where(
            Invoice.document_type == "final_invoice", Invoice.kind == "invoice", Invoice.id != inv.id,
            Invoice.customer_id == inv.customer_id, Invoice.status.in_(["issued", "paid"]),
            Invoice.id.not_in(cancelled)).order_by(Invoice.issue_date, Invoice.id)).all():
        for l in json.loads(other.lines or "[]"):
            if l.get("source") == "advance_deduction":
                used[l.get("advance_invoice_id")].append((other.entity_id, other.invoice_no))
    return used


def _advance_used(adv: Invoice, users: Optional[list[tuple]]) -> list[str]:
    """The numbers of the final invoices that already deducted this advance (an advance invoice is deducted once): of the
    same issuer for a company's own advance, of any issuer for one without a company (a final invoice without a company
    counts for all)."""
    return [no for eid, no in users or () if adv.entity_id is None or eid in (adv.entity_id, None)]


def _consumed_deduction_warnings(db: Session, inv: Invoice) -> list[str]:
    """A draft final invoice still showing a deduction that an invoice issued since has used up: issuing it recomputes the
    deductions and bills that advance's amount (the customer pays the advance once, deducted on the other invoice)."""
    if inv.status != "draft" or inv.document_type != "final_invoice" or (inv.kind or "invoice") != "invoice":
        return []
    held = [l.get("advance_invoice_id") for l in json.loads(inv.lines or "[]")
            if isinstance(l, dict) and l.get("source") == "advance_deduction"]
    if not held:
        return []
    used, out = _advance_users(db, inv), []
    for adv_id in held:
        adv = db.get(Invoice, adv_id) if type(adv_id) is int else None
        by = _advance_used(adv, used.get(adv_id)) if adv is not None else []
        if by:
            out.append(f"预付款发票 {adv.invoice_no} 已在已开具的结算账单 {'、'.join(by)} 中扣除：本草稿显示的这笔扣除已失效，"
                       f"保存或开具时会去掉（净额增加 {float(adv.net or 0):.2f} €）。请核对本草稿是否重复开票，不需要就删除")
    return out


def _totals(inv: Invoice, lines: list[dict]) -> None:
    is_storno = getattr(inv, "kind", "invoice") == "storno"
    for index, line in enumerate(lines, 1):
        if not isinstance(line, dict):
            raise HTTPException(400, f"第 {index} 条明细格式无效")
        try:
            qty_raw = float(line.get("qty") or 0)
            price_raw = float(line.get("unit_price") or 0)
        except (TypeError, ValueError):
            raise HTTPException(400, f"第 {index} 条明细的数量或单价无效")
        if not math.isfinite(qty_raw) or not math.isfinite(price_raw) or price_raw < 0:
            raise HTTPException(400, f"第 {index} 条明细不能包含非有限数值或负单价")
        advance_deduction = line.get("source") == "advance_deduction"  # server-generated, see _apply_advance_deductions
        # a storno reverses an advance deduction with a positive quantity (_storno_lines)
        if (not is_storno and qty_raw < 0 and not advance_deduction) or (is_storno and qty_raw > 0 and not advance_deduction):
            raise HTTPException(400, f"第 {index} 条明细的数量正负与票据方向不符")
        desc = str(line.get("description") or "").strip()[:300]
        if not desc:
            raise HTTPException(400, f"第 {index} 条明细缺少服务/商品说明")
        qty, unit_price = round(qty_raw, 4), round(price_raw, 4)
        # the exact decimal product, rounded half up to cents (10.7 × 28.35 = 303.345 → 303.35; the float product
        # 303.34499999999997 would give 303.34 and the shortfall invoice would differ from the SLA report)
        exact = Decimal(str(qty)) * Decimal(str(unit_price))
        amount = float(exact)
        if not math.isfinite(amount) or abs(amount) > 1_000_000_000_000:
            raise HTTPException(400, f"第 {index} 条明细金额超出可处理范围")
        line["description"] = desc
        line["qty"] = qty
        line["unit_price"] = unit_price
        line["amount"] = float(exact.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    inv.lines = json.dumps(lines, ensure_ascii=False)
    net = sum(l["amount"] for l in lines)
    if not math.isfinite(net) or abs(net) > 1_000_000_000_000:
        raise HTTPException(400, "账单净额超出可处理范围")
    inv.net = _r(net)
    try:
        rate = float(inv.vat_rate or 0)
    except (TypeError, ValueError):
        raise HTTPException(400, "账单 VAT 税率无效")
    if not math.isfinite(rate) or not 0 <= rate <= 0.5:
        raise HTTPException(400, "账单 VAT 税率超出允许范围")
    vat = 0.0 if inv.reverse_charge else inv.net * rate
    if not math.isfinite(vat):
        raise HTTPException(400, "账单 VAT 金额超出可处理范围")
    inv.vat = _r(vat)
    inv.gross = _r(inv.net + inv.vat)


_CN_RATE = {("20GP", "load"): "rate_load_20gp", ("20GP", "unload"): "rate_unload_20gp",
            ("40GP", "load"): "rate_load_40gp", ("40GP", "unload"): "rate_unload_40gp",
            ("40HC", "load"): "rate_load_40gp", ("40HC", "unload"): "rate_unload_40gp",
            ("45HC", "load"): "rate_45hc", ("45HC", "unload"): "rate_45hc"}


# ── 账单行：价格只认一个来源——工作包价格 (P0-7) ─────────────────────────────────────────────────────────
# Every timesheet row / container / operation log is priced with the customer_receivable WorkPackageRate of its work package
# valid on its work date (hours → basis hour, containers → basis container, operation logs → basis piece with the
# operation's code or a package-wide piece price in the operation's unit, or basis hour with the operation's code).
# A line keeps work_package_id + rate_id; the old sources (Warehouse.rate_hourly, the container price, OperationType.client_rate)
# are used only when no package price exists, each such line with a warning. Line wording follows the contract's delivery
# model: only Arbeitnehmerüberlassung (aueg) lines speak of Überlassung / Personaldienstleistung. Lines never name a worker.
_BILLED_PACKAGE_STATUSES = ("active", "paused", "completed")
_SOURCE_RANK = {"hours": 0, "containers": 1, "operations": 2}
_BASIS_LABELS = {"hour": "每小时", "piece": "每件", "container": "每柜"}


def _container_rate_code(container_type: Optional[str], load_type: Optional[str]) -> str:
    """The operation code of a container (same rule as the container → operation log split: CNT_U40, CNT_L20 …)."""
    size = {"20GP": "20", "40GP": "40", "40HC": "40", "45HC": "45", "LKW": "LKW"}.get(container_type or "", container_type or "")
    return f"CNT_{'L' if load_type == 'load' else 'U'}{size}"


def _row_minutes(hours) -> Decimal:
    """The recorded minutes of a timesheet row / job, to the hundredth (7,3333 h → 440,00 Min.)."""
    return (Decimal(str(float(hours or 0))) * 60).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def billed_minutes(minutes: Decimal, increment: Optional[int]) -> Decimal:
    """计费取整: every started increment counts (437 Min. at 15 → 450 Min.); without an increment the exact minutes."""
    if not increment or minutes <= 0:
        return minutes
    return Decimal(math.ceil(minutes / Decimal(increment)) * int(increment))


def _minutes_text(value) -> str:
    v = float(value or 0)
    s = f"{v:,.0f}" if v == int(v) else f"{v:,.2f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


def _op_key(rate) -> str:
    return (rate.operation_code or "").strip().lower()


def _newest(rows: list):
    return max(rows, key=lambda r: (r.effective_from, r.id)) if rows else None


class InvoicePrices:
    """Work package and customer price of an invoice row (P0-7). ``resolve`` returns (package, rate, problem):
    the row's own package link; an unlinked row is never attached to a package any more (0.14, G05: 'unlinked' where the
    customer has a package at the row's site that day — listed for manual assignment, left out of the draft); problem is
    '' (priced), 'unlinked', 'other_customer' (linked to another customer's package, or
    an unlinked row at a site where another customer's package runs that day and not only this customer's package prices
    it: never billed here, so a shared site's row is not billed to two customers), 'shared_site' / 'owned_by_other' (an
    unlinked row at a site in several customers' finance lists where nobody's package runs that day: billed only to the
    customer the record names, see ``owner_of``), 'no_package', 'ambiguous' or 'no_rate' (then the caller falls back to
    the old price source). Which sites a customer's own draft reads is its finance list (Customer.warehouse_codes, split as
    create_draft splits it), not its delivery links / packages."""

    def __init__(self, db: Session, codes: list[str], start: date, end: date, customer_id: Optional[int] = None):
        from backend.models.domain import WorkPackage
        self.db, self.customer_id, self.start, self.end = db, customer_id, start, end
        stmt = select(WorkPackage).where(
            WorkPackage.warehouse_code.in_(codes), WorkPackage.status.in_(_BILLED_PACKAGE_STATUSES),
            WorkPackage.effective_from <= end, or_(WorkPackage.effective_until.is_(None), WorkPackage.effective_until >= start))
        everyone = db.scalars(stmt.order_by(WorkPackage.id)).all()
        # the other customers whose own draft reads each site (``listing``). A current customer's draft leaves out a former
        # customer (inactive, and neither a contract nor a package of it runs in the period: ``inactive``, the builder asks
        # to remove the site from its list): a site only former customers share stays this customer's, except a record that
        # names another customer (resolve asks ``owner`` there too). A former customer's own draft still shares the site with
        # every other customer, so both drafts ask the same owner and no row is billed twice.
        self.listing: dict[str, list] = defaultdict(list)
        self.inactive: dict[str, list] = defaultdict(list)
        if customer_id is not None:
            from backend.models.domain import CustomerContract
            listed = [(c, sorted({x for x in (c.warehouse_codes or "").split(",") if x} & set(codes)))
                      for c in db.scalars(select(Customer).where(Customer.id != customer_id).order_by(Customer.id)).all()]
            former = {c.id for c, sites in listed if sites and c.is_active is False}
            me = db.get(Customer, customer_id)
            if me is not None and me.is_active is False:
                former.add(customer_id)
            if former:
                former -= set(db.scalars(select(CustomerContract.customer_id).where(
                    CustomerContract.customer_id.in_(former), CustomerContract.status.in_(["draft", "active", "expired"]),
                    CustomerContract.effective_from <= end,
                    or_(CustomerContract.effective_until.is_(None), CustomerContract.effective_until >= start))).all())
                former -= set(db.scalars(select(WorkPackage.customer_id).where(
                    WorkPackage.customer_id.in_(former), WorkPackage.status.in_(_BILLED_PACKAGE_STATUSES),
                    WorkPackage.effective_from <= end,
                    or_(WorkPackage.effective_until.is_(None), WorkPackage.effective_until >= start))).all())
            if customer_id in former:
                former = set()
            for c, sites in listed:
                for code in sites:
                    (self.inactive if c.id in former else self.listing)[code].append(c)
        # the invoiced customer's packages; the other customers' packages at the same sites (the same statuses their own
        # invoice bills from) only decide whether an unlinked row belongs to them — and only where that customer's draft
        # reads the site. A package of a customer whose finance list lacks its site leaves the row here as before
        # (``unlisted``; the builder warns about that customer's list for every package a row met: ``unlisted_seen``)
        self.site = [p for p in everyone if customer_id is None or p.customer_id == customer_id]
        others = [p for p in everyone if customer_id is not None and p.customer_id != customer_id]
        self.others = [p for p in others if self.reads(p.customer_id, p.warehouse_code)]
        self.unlisted = [p for p in others if not self.reads(p.customer_id, p.warehouse_code)]
        self.unlisted_seen: dict[tuple[int, str], None] = {}   # (package id, site) in the order met
        self.packages = {p.id: p for p in everyone}
        self._rates: dict[int, list] = {}
        self._models: dict[int, str] = {}
        self._assignment_owner: dict[int, Optional[int]] = {}

    def reads(self, customer_id: int, warehouse_code: str) -> bool:
        """Whether another customer's own draft reads this site (its finance list has it)."""
        return any(c.id == customer_id for c in self.listing.get(warehouse_code, []))

    def owner_of(self, warehouse_code: str, assignment_id: Optional[int] = None, client: Optional[str] = None) -> Optional[int]:
        """The customer a record names at a site in several finance lists: its placement's work package's customer
        (WorkAssignment → WorkPackage, any status or date), else the one customer of the site (this one or one whose finance
        list has it, a former one included) its client label names (the SLA report's name rule; a job's client is copied
        onto its operation logs). None: the record names nobody, or several."""
        from backend.models.domain import WorkAssignment
        from backend.services.sla_report import names_customer
        if assignment_id:
            if assignment_id not in self._assignment_owner:
                placed = self.db.get(WorkAssignment, assignment_id)
                package = self.package(placed.work_package_id) if placed is not None else None
                self._assignment_owner[assignment_id] = package.customer_id if package is not None else None
            if self._assignment_owner[assignment_id] is not None:
                return self._assignment_owner[assignment_id]
        if not (client or "").strip():
            return None
        site = [self.db.get(Customer, self.customer_id), *self.listing.get(warehouse_code, []),
                *self.inactive.get(warehouse_code, [])]
        named = {c.id for c in site if c is not None and names_customer(client, c.name)}
        return named.pop() if len(named) == 1 else None

    def package(self, package_id: Optional[int]):
        from backend.models.domain import WorkPackage
        if package_id and package_id not in self.packages:
            self.packages[package_id] = self.db.get(WorkPackage, package_id)
        return self.packages.get(package_id) if package_id else None

    def model(self, package) -> str:
        """The delivery model of the package's contract (a package always has its contract's model; the package's own
        value only for a package whose contract is gone)."""
        from backend.models.domain import CustomerContract
        if package.id not in self._models:
            contract = self.db.get(CustomerContract, package.customer_contract_id)
            self._models[package.id] = (contract.delivery_model if contract is not None else None) or package.delivery_model
        return self._models[package.id]

    def fallback_models(self) -> set[str]:
        """The delivery models of the customer's contracts running in the period (wording of a line without a package price).
        A draft contract counts too: the invoicing company is already taken from it (group.default_entity_for_customer), so a
        Dienstvertrag company must not word its invoice as staffing while the contract is still a draft."""
        from backend.models.domain import CustomerContract
        models = {self.model(p) for p in self.site}
        if self.customer_id is not None:
            models |= set(self.db.scalars(select(CustomerContract.delivery_model).where(
                CustomerContract.customer_id == self.customer_id,
                CustomerContract.status.in_(["draft", "active", "expired"]),
                CustomerContract.effective_from <= self.end,
                or_(CustomerContract.effective_until.is_(None), CustomerContract.effective_until >= self.start))).all())
        return models

    def _valid(self, package, day: date, basis: str) -> list:
        from backend.models.domain import WorkPackageRate
        if package.id not in self._rates:
            self._rates[package.id] = self.db.scalars(select(WorkPackageRate).where(
                WorkPackageRate.work_package_id == package.id, WorkPackageRate.rate_kind == "customer_receivable",
                WorkPackageRate.status == "active")).all()
        return [r for r in self._rates[package.id] if r.rate_basis == basis and r.effective_from <= day
                and (r.effective_until is None or r.effective_until >= day) and (r.currency or "EUR").upper() == "EUR"]

    def hour_rate(self, package, day: date):
        """A timesheet row: the package-wide hourly price (a price for one operation never prices a whole shift)."""
        return _newest([r for r in self._valid(package, day, "hour") if not _op_key(r)])

    def container_rate(self, package, day: date, code: str):
        """A container: the container price of its operation code (CNT_U40 …), else the package-wide container price."""
        rows = self._valid(package, day, "container")
        return _newest([r for r in rows if _op_key(r) == code.lower()]) or _newest([r for r in rows if not _op_key(r)])

    def operation_rate(self, package, day: date, code: Optional[str], unit: Optional[str]):
        """An operation log: the piece price of its operation code (in the operation's unit when there are several), else the
        hourly price of its operation code (e.g. REP_LABOR), else the package-wide piece price in the operation's unit."""
        from backend.services.sla_report import unit_key
        key, ukey = (code or "").strip().lower(), unit_key(unit)
        pieces = self._valid(package, day, "piece")
        own = [r for r in pieces if key and _op_key(r) == key]
        if own:
            same = [r for r in own if unit_key(r.unit_code) == ukey]
            return _newest(same) or (_newest(own) if len({unit_key(r.unit_code) for r in own}) == 1 else None)
        hourly = _newest([r for r in self._valid(package, day, "hour") if key and _op_key(r) == key])
        return hourly or _newest([r for r in pieces if not _op_key(r) and unit_key(r.unit_code) == ukey])

    @staticmethod
    def _covering(packages: list, warehouse_code: str, day: date) -> list:
        return [p for p in packages if p.warehouse_code == warehouse_code and p.effective_from <= day
                and (p.effective_until is None or p.effective_until >= day)]

    def others_at(self, warehouse_code: str, day: date) -> list:
        """The other customers' packages running at this site on this day."""
        return self._covering(self.others, warehouse_code, day)

    def resolve(self, linked_id: Optional[int], warehouse_code: str, day: date, pick, owner=None) -> tuple:
        """``owner``: a callable giving the customer the record names (owner_of), asked only at a site in several finance
        lists (a former customer's list included) where nobody's package runs that day, and where an unlisted package of
        another customer would claim the row had that customer's finance list the site."""
        linked = self.package(linked_id)
        if linked is not None:
            if self.customer_id is not None and linked.customer_id != self.customer_id:
                if not self.reads(linked.customer_id, warehouse_code) and not any(
                        c.id == linked.customer_id for c in self.inactive.get(warehouse_code, [])):
                    self.unlisted_seen[(linked.id, warehouse_code)] = None
                return linked, None, "other_customer"
            rate = pick(linked, day)
            return linked, rate, "" if rate is not None else "no_rate"
        unlisted = self._covering(self.unlisted, warehouse_code, day)
        for p in unlisted:
            self.unlisted_seen[(p.id, warehouse_code)] = None
        pool = self._covering(self.site, warehouse_code, day)
        others = self.others_at(warehouse_code, day)
        if others:
            # a shared site: the unlinked row stays on this invoice only when this customer's package prices it and no other
            # customer's package does; otherwise the other customer's invoice bills it (or nobody until it is linked)
            claimed = [p for p in others if pick(p, day) is not None]
            if claimed or not any(pick(p, day) is not None for p in pool):
                return (claimed or others)[0], None, "other_customer"
        if unlisted and owner is not None and (any(pick(p, day) is not None for p in unlisted)
                                               or not any(pick(p, day) is not None for p in pool)):
            # kept here only because the other customer's finance list lacks the site: not when the record itself names
            # another customer (placement, client label)
            who = owner()
            if who is not None and who != self.customer_id:
                return None, None, "owned_by_other"
        if not pool and (self.listing.get(warehouse_code) or self.inactive.get(warehouse_code)):
            # every customer whose finance list has the site would bill the row on its old price source: only the customer
            # the record names bills it, a record naming nobody is billed by nobody (warned on every such draft). A site
            # only a former customer's list shares stays this customer's, unless the record names another customer
            who = owner() if owner is not None else None
            if who is not None and who != self.customer_id:
                return None, None, "owned_by_other"
            if who is None and self.listing.get(warehouse_code):
                return None, None, "shared_site"
        if not pool:
            return None, None, "no_package"
        # 0.14 (G05): a record without its own package link is never attached to a package of the customer at the site any
        # more (before: the customer's only package there, or the only one with a price — so AÜG work could be billed as
        # Werkleistung and the other way round). It stays out of the draft and is listed for manual assignment (待归属清单,
        # services/record_gaps.unassigned_records); once linked, the next draft bills it at its package price.
        return None, None, "unlinked"

    @staticmethod
    def reason(problem: str, package, basis: str) -> str:
        if problem == "no_package":
            return "作业日没有本客户在这个仓库生效的工作包"
        if problem == "ambiguous":
            return "作业日本客户在这个仓库有多个工作包、记录没有挂工作包，分不清用哪个价格"
        return f"工作包 {package.package_no} 在作业日没有生效的「客户单价（应收）· {_BASIS_LABELS.get(basis, basis)}」"


def _package_text(source: str, model: str, package, what: str, warehouse: str, increment: Optional[int] = None,
                  count: int = 0) -> str:
    """Line wording by delivery model: Überlassung only for aueg; Werkleistung gem. Auftrag (werkvertrag);
    Reparatur-/Serviceleistung Auftrag … (dienstvertrag). Never 'Personaldienstleistung' on a Werk- / Dienstvertrag line."""
    takt = f" (Abrechnung im {increment}-Minuten-Takt)" if increment else ""
    if model == "werkvertrag":
        return f"Werkleistung {what} – Lager {warehouse} gem. Auftrag {package.package_no}{takt}"
    if model == "dienstvertrag":
        return f"Reparatur-/Serviceleistung Auftrag {package.package_no}" + ("" if source == "hours" else f" – {what}") + takt
    if source == "hours":
        return f"Arbeitnehmerüberlassung Lager {what} · Auftrag {package.package_no} ({count} Einsätze){takt}"
    return f"{what} – Lager {warehouse} · Auftrag {package.package_no}{takt}"


def _fallback_hours_text(models: set[str], warehouse_name: str, count: int) -> str:
    """A timesheet line without a package price, worded by the customer's contracts in the period (draft ones included):
    Arbeitnehmerüberlassung only when they are all AÜ; Werk- / Serviceleistung for Werk- / Dienstvertrag; with no contract
    recorded or with mixed models the neutral 'Dienstleistungen' (build_invoice_lines then warns on mixed models)."""
    if models == {"aueg"}:
        return f"Arbeitnehmerüberlassung Lager {warehouse_name} ({count} Einsätze)"
    if models == {"werkvertrag"}:
        return f"Werkleistung Lager {warehouse_name} ({count} Leistungsnachweise)"
    if models == {"dienstvertrag"}:
        return f"Serviceleistung Lager {warehouse_name} ({count} Leistungsnachweise)"
    return f"Dienstleistungen Lager {warehouse_name} ({count} Einsätze)"


_MODEL_LABELS = {"aueg": "Arbeitnehmerüberlassung", "werkvertrag": "Werkvertrag", "dienstvertrag": "Dienstvertrag"}


def _exact_increment(increment: Optional[int]) -> bool:
    """Whether every multiple of the increment is a 4-decimal hour value (6 Min. = 0,1 h; 10 Min. = 0,1666… h is not)."""
    return not increment or (Decimal(int(increment)) * 10000) % 60 == 0


def _billed_hours(minutes: Decimal, price) -> float:
    """The line quantity (hours, 4 decimals as _totals keeps it) for billed minutes: the 4-decimal value nearest to
    minutes / 60 whose qty × price gives the exact amount (minutes × price / 60 to the cent) — always found for a price up
    to 100 € / h — else the value rounded down, so the line is never billed higher than the minutes allow. The amount is
    then qty × price everywhere (_totals, storno, XRechnung, the editor), as for every other line."""
    exact_hours = Decimal(minutes) / 60
    if exact_hours == exact_hours.quantize(Decimal("0.0001")):
        return float(exact_hours)
    cent, step = Decimal("0.01"), Decimal("0.0001")
    unit_price = Decimal(str(round(float(price or 0), 4)))   # the price as _totals multiplies it
    target = (Decimal(minutes) * unit_price / 60).quantize(cent, rounding=ROUND_HALF_UP)
    down = exact_hours.quantize(step, rounding=ROUND_DOWN)
    for qty in (exact_hours.quantize(step, rounding=ROUND_HALF_UP), down, down + step):
        if (qty * unit_price).quantize(cent, rounding=ROUND_HALF_UP) == target:
            return float(qty)
    return float(down)


def _werkvertrag_hourly_warning(package) -> str:
    return (f"工作包 {package.package_no} 是承揽合同（Werkvertrag），却按小时计费：承揽应按结果计价（按件 / 按柜），"
            "按工时结算是隐性派遣的迹象。建议改成按件或按柜的价格（需确认：Rechtsanwalt）")


def _inexact_increment_warning(package, increment: int, billed: Decimal, qty: float, price) -> str:
    """States the line's actual shortfall against the amount of its billed minutes (none up to 100 € / h; above, the
    4-decimal hours rounded down can lose several cents: _billed_hours), computed as _totals computes the line amount."""
    cent = Decimal("0.01")
    unit_price = Decimal(str(round(float(price or 0), 4)))
    exact = (Decimal(billed) * unit_price / 60).quantize(cent, rounding=ROUND_HALF_UP)
    short = exact - (Decimal(str(round(float(qty), 4))) * unit_price).quantize(cent, rounding=ROUND_HALF_UP)
    gap = f"本行金额比按计费分钟算的少 {short:.2f} €" if short > 0 else "本行金额与按计费分钟算的一致"
    return (f"工作包 {package.package_no} 的价格按每 {increment} 分钟取整：{increment} 分钟换算成小时是无限小数，"
            f"本行小时数取 4 位小数，金额不高于按计费分钟算的金额（{gap}）。这种取整已停用，"
            "新价格版本请选 6、12、15、30 或 60 分钟，或不取整（需和客户合同的计费条款一致）")


def _package_line(source: str, package, rate, model: str, description: str, qty: float, unit: str, warehouse: str,
                  detail: list[dict], minutes: Optional[Decimal] = None, billed: Optional[Decimal] = None) -> dict:
    line = {"description": description, "qty": qty, "unit": unit, "unit_price": float(rate.rate_amount), "source": source,
            "warehouse": warehouse, "work_package_id": package.id, "package_no": package.package_no, "rate_id": rate.id,
            "delivery_model": model, "price_source": "work_package_rate",
            "billing_increment_minutes": rate.billing_increment_minutes if rate.rate_basis == "hour" else None}
    if minutes is not None:
        line["minutes"], line["billed_minutes"] = float(minutes), float(billed)
    # the per-line detail (Leistungsnachweis): every hourly line (recorded vs billed minutes) and every Dienstvertrag line;
    # the invoice PDF prints it as an appendix for Dienstvertrag lines (KUNDE_DIENSTVERTRAG_SERVICE § 3 (4))
    if detail and (minutes is not None or model == "dienstvertrag"):
        line["detail"] = detail
        line["appendix"] = model == "dienstvertrag"
    return line


class BillingGate:
    """计费闸门（阶段 0.8，按交付模式）：一条记录能不能进账单草稿。开票只能偏低或停住，永远不能偏高。

    · 派遣（aueg）和没有任何工作包 / 合同的旧数据：最新一版核验里工人、甲方、公司三方都明确确认（甲方逐人逐天确认工时，
      不变；工人逐条确认在 4.8 才从计费闸门去掉）。甲方一侧 not_applicable 永远不算甲方确认。
    · 承揽（werkvertrag）/ 服务（dienstvertrag）：不再有甲方逐人核验。过渡规则 = 雇主已确认（最新一版核验公司一侧已确认或
      已处理）+ 覆盖作业日的交付证明 / SLA 月报已发出（delivery_proofs）+ 承揽：甲方明确认可，或收到后合同的 N 个
      Werktage 内没有异议；服务：发出即可（议题 4：服务合同没有验收，不等期限，甲方异议登记后走更正或贷记单，不挡开票，
      草稿里列出提示）。没有交付证明、承揽还在等期限或甲方有异议 → 不进草稿并列出原因。既不是「n/a 不算确认 → 账单全停」，
      也不是「n/a 算确认 → 不验收就开票」。
    · 没挂工作包、现场同一天有不同模式（mixed）→ 不进草稿，挂上工作包再开。
    · 甲方或公司确认的可计费量 / 工时低于源记录（甲方 accepted_qty / billable_hours，公司 payable_qty / payable_hours /
      billable_hours；承揽 / 服务还看工人确认的 completed_qty / actual_hours）→ 不进草稿（账单不能高于确认的量），先更正源记录。
    ``as_of``：判断「视为认可」的日期（默认今天，柏林时间）。"""

    STRICT_REASON = "unverified"

    def __init__(self, db: Session, prices: "InvoicePrices", start: date, end: date, as_of: Optional[date] = None):
        from backend.models.domain import CustomerContract
        from backend.services.client_scope import ScopeResolver
        from backend.services.delivery_proofs import ProofIndex
        self.db, self.prices, self.start, self.end = db, prices, start, end
        self.as_of = as_of or business_date()
        self.resolver = ScopeResolver(db)
        self.latest: dict[tuple[str, int, str], object] = {}
        self.blocked: dict[tuple[str, str], int] = defaultdict(int)        # (source, reason) → rows left out
        self.blocked_detail: dict[tuple[str, str, str], dict] = {}         # (source, reason, key) → {n, text}
        self.basis: dict[tuple[str, int], object] = {}                     # (source, record id) → proof
        self.basis_model: dict[tuple[str, int], str] = {}                  # (source, record id) → delivery model
        # topic 4: Dienstvertrag rows billed over a recorded client objection, (source, key) → {n, text}
        self.billed_over_objection: dict[tuple[str, str], dict] = {}
        contract_ids = {p.customer_contract_id for p in prices.packages.values() if p is not None}
        if prices.customer_id is not None:
            contract_ids |= set(db.scalars(select(CustomerContract.id).where(
                CustomerContract.customer_id == prices.customer_id)).all())
        self.proofs = ProofIndex(db, contract_ids, start, end)

    def load(self, reference_type: str, required: dict[int, set[str]]) -> None:
        from backend.services.verification_cases import latest_cases
        kinds = set().union(*required.values()) if required else set()
        for (ref_id, kind), case in latest_cases(self.db, reference_type, list(required), kinds).items():
            self.latest[(reference_type, ref_id, kind)] = case

    def _cases(self, reference_type: str, ref_id: int, kinds: set[str]) -> list:
        return [self.latest.get((reference_type, ref_id, kind)) for kind in sorted(kinds)]

    @staticmethod
    def _below_source(case, *, worker_counts: bool = False) -> bool:
        """A value on the case that is lower than the recorded quantity or hours: the client's accepted_qty /
        billable_hours, the employer's payable_qty / payable_hours / billable_hours (money-3: a company-confirmed lower
        figure is the confirmed figure). ``worker_counts`` (Werk / Dienst, no client side): the worker's completed_qty /
        actual_hours too — a case the employer closed over the worker's lower figure does not show the source is right.
        The row then waits for the corrected source record (a new revision); the invoice never bills the source
        figure over a lower confirmed one."""
        snap = case.source_snapshot or {}
        client, employer, worker = case.client_payload or {}, case.employer_payload or {}, case.worker_payload or {}
        if case.kind == "time":
            source = snap.get("reported_hours")
            confirmed = [client.get("billable_hours"), employer.get("billable_hours"), employer.get("payable_hours")]
            if worker_counts:
                confirmed.append(worker.get("actual_hours"))
        else:
            source = snap.get("reported_qty")
            confirmed = [client.get("accepted_qty"), employer.get("payable_qty")]
            if worker_counts:
                confirmed.append(worker.get("completed_qty"))
        values = [float(v) for v in confirmed if isinstance(v, (int, float)) and not isinstance(v, bool)]
        return source is not None and any(v < float(source) - 0.005 for v in values)

    def _block(self, source: str, reason: str, key: str = "", text: str = "") -> bool:
        self.blocked[(source, reason)] += 1
        if key:
            item = self.blocked_detail.setdefault((source, reason, key), {"n": 0, "text": text})
            item["n"] += 1
        return False

    def allows(self, source: str, record_id: int, cases: list[tuple[str, int, set[str]]], *, warehouse_code: str,
               work_date: date, **links) -> bool:
        """``cases``: the (reference type, id, required kinds) whose latest revisions decide this record (a container
        record: one per worker). ``links``: work_package_id / work_assignment_id / container_ref / container_no."""
        from backend.services.client_scope import AUEG, DIENST, MIXED, WERK, MODEL_LABELS
        from backend.services.delivery_proofs import KIND_LABELS, proof_acceptance
        latest = [c for ref_type, ref_id, kinds in cases for c in self._cases(ref_type, ref_id, kinds)]
        model = self.resolver.record_model(warehouse_code=warehouse_code, work_date=work_date, **links)
        # every party confirmed explicitly — the client included (a not-applicable client side never counts)
        explicit = bool(latest) and all(c is not None and case_is_fully_confirmed_for_billing(c) for c in latest)
        if any(c is not None and c.client_status == "disputed" for c in latest):
            return self._block(source, "client_disputed")   # an older per-row client objection is never billed over
        if model in (None, AUEG):
            if not explicit:
                return self._block(source, self.STRICT_REASON)
        elif model == MIXED:
            if not explicit:   # an older case the client confirmed explicitly is still billed as before
                return self._block(source, "mixed")
        elif not latest or any(c is None or c.status != "closed" or c.employer_status not in {"confirmed", "resolved"}
                               for c in latest):
            return self._block(source, "employer")
        if any(self._below_source(c, worker_counts=model in (WERK, DIENST)) for c in latest):
            return self._block(source, "below_source")
        if model not in (WERK, DIENST):
            return True
        # the delivery proof (accepted from its date on / deemed), or — a record from before 0.8 that the client confirmed
        # explicitly, row by row — that confirmation (stronger than a deemed acceptance) unless the client objected to the
        # month's proof; the same rule decides supplier statements and project figures (delivery_proofs.ClientAcceptance)
        found = proof_acceptance(self.proofs, self.resolver, model, explicit=explicit, as_of=self.as_of,
                                 warehouse_code=warehouse_code, work_date=work_date,
                                 customer_id=self.prices.customer_id, **links)
        package, proof, state = found["package"], found["proof"], found["state"]
        label = f"工作包 {package.package_no}" if package is not None else f"Lager {warehouse_code} 没挂工作包的{MODEL_LABELS[model]}记录"
        if found["basis"] is not None:
            self.basis[(source, record_id)] = found["basis"]
            self.basis_model[(source, record_id)] = model
            if model == DIENST and state is not None and state["state"] == "objected":
                # topic 4: a Dienstvertrag objection does not block — billed, and listed so finance corrects / credits
                item = self.billed_over_objection.setdefault(
                    (source, f"{label}·#{proof.id}"),
                    {"n": 0, "text": f"{label}（{MODEL_LABELS[model]}）依据的{KIND_LABELS.get(proof.kind, proof.kind)} #{proof.id}"
                                     f"（{proof.period_from} – {proof.period_to}）甲方 {proof.objected_on or '—'} 提了异议"
                                     + (f"「{proof.objection_note[:80]}」" if proof.objection_note else "")})
                item["n"] += 1
            return True
        if proof is None:
            return self._block(source, "no_proof", f"{label}·{work_date:%Y-%m}",
                               f"{label}（{MODEL_LABELS[model]}）{work_date:%Y-%m} 没有登记交付证明 / SLA 月报的发送日期")
        # a Dienstvertrag proof only waits when it is sent after the draft's date (topic 4: no period to wait for)
        reason = "dienst_not_sent" if model == DIENST and state["state"] == "waiting" else state["state"]
        return self._block(source, reason, f"{label}·#{proof.id}",
                           f"{label}（{MODEL_LABELS[model]}）依据的{KIND_LABELS.get(proof.kind, proof.kind)} #{proof.id}"
                           f"（{proof.period_from} – {proof.period_to}，{proof.sent_on} 发出）：{state['text']}")

    def acceptance(self, source: str, record_ids: list[int]) -> list[dict]:
        """The delivery proofs a line's rows rest on (Werk / Dienst lines): id, kind, sent and deemed dates, state."""
        from backend.services.delivery_proofs import KIND_LABELS, proof_state
        seen: dict = {}
        for rid in record_ids:
            proof = self.basis.get((source, rid))
            if proof == "client_confirmed":
                seen.setdefault("client_confirmed", {"proof_id": None, "kind": "client_confirmed",
                                                     "kind_label": "甲方逐条确认（0.8 之前的核验记录）", "state": "accepted"})
                continue
            if proof is not None and proof.id not in seen:
                state = proof_state(proof, self.as_of, self.basis_model.get((source, rid)))
                seen[proof.id] = {"proof_id": proof.id, "kind": proof.kind, "kind_label": KIND_LABELS.get(proof.kind, proof.kind),
                                  "period_from": proof.period_from.isoformat(), "period_to": proof.period_to.isoformat(),
                                  "sent_on": proof.sent_on.isoformat(),
                                  "received_on": proof.received_on.isoformat() if proof.received_on else None,
                                  "deemed_on": state["deemed_on"].isoformat(), "state": state["state"],
                                  "accepted_on": proof.accepted_on.isoformat() if proof.accepted_on else None}
        return list(seen.values())

    def warnings(self) -> list[str]:
        nouns = {"hours": "条工时", "containers": "个柜", "operations": "条作业记录"}
        out = []
        for (source, reason), n in sorted(self.blocked.items()):
            noun = nouns.get(source, "条记录")
            if reason == "employer":
                out.append(f"另有 {n} {noun}（承揽 / 服务）公司一侧还没确认（核验台账「公司确认」），未计入")
            elif reason == "mixed":
                out.append(f"另有 {n} {noun}没挂工作包，现场同一天有不同交付模式的工作包，分不清按哪种合同开：未计入，请挂工作包后重新生成草稿")
            elif reason == "below_source":
                out.append(f"另有 {n} {noun}甲方、公司或工人确认的量 / 工时低于源记录：未计入（账单不能高于确认的量），请先更正源记录")
            elif reason == "client_disputed":
                out.append(f"另有 {n} {noun}甲方在核验台账里提了异议，未计入：先处理异议")
        for (source, reason, _key), item in self.blocked_detail.items():
            noun = nouns.get(source, "条记录")
            hint = {"no_proof": "请在「SLA 月报」发给甲方，或在「SLA 月报 › 交付证明」手工登记发送日期",
                    "waiting": "期限过了没有异议再生成草稿", "objected": "先处理异议，发更正后的交付证明",
                    "dienst_not_sent": "服务证明发出那天起再生成草稿"}.get(reason, "")
            out.append(f"{item['text']}：{item['n']} {noun}未计入" + (f"。{hint}" if hint else ""))
        for (source, _key), item in self.billed_over_objection.items():
            noun = nouns.get(source, "条记录")
            out.append(f"{item['text']}：{item['n']} {noun}照常计入（服务合同发出服务证明即可开票，异议不挡开票）。"
                       "请核对异议：成立的开票前改这一行，或开票后开贷记单（Gutschrift）；数量有错的先更正源记录")
        return out


def case_is_fully_confirmed_for_billing(case) -> bool:
    """AÜG / legacy billing: worker, client and employer each confirmed explicitly (a not-applicable client side is never a
    client confirmation)."""
    from backend.services.verification_cases import case_is_fully_confirmed
    return case_is_fully_confirmed(case, client_required=True)


def build_invoice_lines(db: Session, codes: list[str], start: date, end: date, include: dict,
                        customer_id: Optional[int] = None, *, as_of: Optional[date] = None) -> tuple[list, list]:
    """The draft's lines from verified timesheets / containers / operation logs, grouped per work package and priced with
    the package's customer price valid on each work date (P0-7). ``customer_id`` = the invoiced customer: rows linked to
    another customer's package are left out; an unlinked row at a site where this customer has a package that day is left
    out too and listed for manual assignment (0.14, G05: never attached to the only / the only priced package); an unlinked row at a
    site where another customer's package runs that day is left out unless only this customer's package prices it (another
    customer's package counts only where that customer's finance list has the site); an unlinked row at a site in several
    customers' finance lists where nobody's package runs that day is billed only to the customer the record names
    (placement, client label), else to nobody. A single-customer site is billed as before."""
    lines, warnings = [], []
    whs = {w.code: w for w in db.scalars(select(Warehouse).where(Warehouse.code.in_(codes))).all()}
    prices = InvoicePrices(db, codes, start, end, customer_id)
    gate = BillingGate(db, prices, start, end, as_of)        # 0.8: per delivery model (AÜG strict / Werk-Dienst proof)
    hour_packages: dict[str, set[str]] = defaultdict(set)   # package_no → {"timesheets", "operations"} billed by the hour
    unclaimed: dict[tuple, int] = defaultdict(int)          # (kind, warehouse, other packages) → unlinked rows left out
    unowned: dict[tuple, int] = defaultdict(int)            # (kind, warehouse, customer named or None) → rows left out
    unlinked: dict[tuple, int] = defaultdict(int)           # 0.14: (kind, warehouse) → unlinked rows at a package site, left out

    def unlinked_row(problem: str, warehouse_code: str, kind: str) -> bool:
        """0.14 (G05): an unlinked row at a site where this customer has a package that day — never attached to one, left
        out and listed for manual assignment (待归属清单): True when it is one."""
        if problem != "unlinked":
            return False
        unlinked[(kind, warehouse_code)] += 1
        return True

    def other_customer_row(linked_id: Optional[int], package, warehouse_code: str, day: date, kind: str) -> bool:
        """An 'other_customer' row: True when it was linked to the other customer's package, else it is counted as an
        unlinked row at another customer's site (warned per site below)."""
        if linked_id and package is not None and package.id == linked_id:
            return True
        unclaimed[(kind, warehouse_code, tuple(p.id for p in prices.others_at(warehouse_code, day)))] += 1
        return False

    def unowned_row(problem: str, warehouse_code: str, kind: str, owner) -> bool:
        """A 'shared_site' / 'owned_by_other' row (left out, warned per site below): True when it is one."""
        if problem not in ("shared_site", "owned_by_other"):
            return False
        unowned[(kind, warehouse_code, owner() if problem == "owned_by_other" else None)] += 1
        return True
    if include.get("hours", True):
        timesheet_rows = db.scalars(select(Timesheet).where(
            Timesheet.warehouse_code.in_(codes), Timesheet.work_date >= start, Timesheet.work_date <= end,
            Timesheet.approval_status.in_(["fin_pending", "booked"]),
            Timesheet.settlement_type != "container",
        ).order_by(Timesheet.work_date, Timesheet.id)).all()
        # 0.6 / 1.8 (A§2.7 (6)): a shift still 待归属 (recorded at a site that was not the person's, HR has not decided) or
        # rejected by HR is paid but not billed — its timesheet waits for HR's assignment (then it carries its package)
        from backend.services import sites as site_rules
        held_shifts = (site_rules.open_unassigned_shifts(db, start, end) | site_rules.rejected_unassigned_shifts(db, start, end))
        held_unassigned = 0
        timesheet_rows_all, timesheet_rows = timesheet_rows, []
        for row in timesheet_rows_all:
            if (row.employee_id, row.work_date, (row.warehouse_code or "").strip().upper()) in held_shifts:
                held_unassigned += 1
            else:
                timesheet_rows.append(row)
        timesheet_kinds = {row.id: timesheet_verification_kinds(row) for row in timesheet_rows}
        gate.load("timesheet", timesheet_kinds)
        priced: dict[tuple, dict] = {}
        totals_by_warehouse: dict[str, dict] = {}
        other_customer = 0
        for row in timesheet_rows:
            if not gate.allows("hours", row.id, [("timesheet", row.id, timesheet_kinds[row.id])],
                               warehouse_code=row.warehouse_code, work_date=row.work_date,
                               work_package_id=row.work_package_id, work_assignment_id=row.work_assignment_id):
                continue
            owner = lambda row=row: prices.owner_of(row.warehouse_code, row.work_assignment_id)   # noqa: E731
            package, rate, problem = prices.resolve(row.work_package_id, row.warehouse_code, row.work_date, prices.hour_rate,
                                                    owner)
            if problem == "other_customer":
                other_customer += other_customer_row(row.work_package_id, package, row.warehouse_code, row.work_date, "hours")
                continue
            if unowned_row(problem, row.warehouse_code, "hours", owner) or unlinked_row(problem, row.warehouse_code, "hours"):
                continue
            if rate is not None:
                g = priced.setdefault((package.id, rate.id), {"package": package, "rate": rate, "rows": []})
                minutes = _row_minutes(row.hours)
                g["rows"].append((row, minutes, billed_minutes(minutes, rate.billing_increment_minutes)))
                continue
            agg = totals_by_warehouse.setdefault(row.warehouse_code, {"hours": 0.0, "count": 0, "reasons": set()})
            agg["hours"] += float(row.hours or 0)
            agg["count"] += 1
            agg["reasons"].add(prices.reason(problem, package, "hour"))
        for g in priced.values():
            package, rate, rows = g["package"], g["rate"], g["rows"]
            model, increment = prices.model(package), rate.billing_increment_minutes
            minutes, billed = sum((m for _, m, _ in rows), Decimal(0)), sum((b for _, _, b in rows), Decimal(0))
            qty = (_billed_hours(billed, rate.rate_amount) if increment
                   else round(sum(float(r.hours or 0) for r, _, _ in rows), 2))
            w = whs.get(package.warehouse_code)
            what = (w.name if w else package.warehouse_code) if model == "aueg" else package.name
            text = _package_text("hours", model, package, what, package.warehouse_code, increment, len(rows))
            if increment:
                text += f" · erfasst {_minutes_text(minutes)} Min., abgerechnet {_minutes_text(billed)} Min."
            detail = [{"ref": r.ts_no, "date": r.work_date.isoformat(), "minutes": float(m), "billed_minutes": float(b)}
                      for r, m, b in rows]
            lines.append(_package_line("hours", package, rate, model, text, qty, "Std.", package.warehouse_code, detail,
                                       minutes, billed))
            if accepted := gate.acceptance("hours", [r.id for r, _, _ in rows]):
                lines[-1]["acceptance"] = accepted
            hour_packages[package.package_no].add("timesheets")
            if model == "werkvertrag":
                warnings.append(_werkvertrag_hourly_warning(package))
            if not _exact_increment(increment):
                warnings.append(_inexact_increment_warning(package, increment, billed, qty, rate.rate_amount))
        models = prices.fallback_models() if totals_by_warehouse else set()
        for code, aggregate in totals_by_warehouse.items():
            w = whs.get(code)
            rate = float(w.rate_hourly or 0) if w else 0.0
            if not rate:
                warnings.append(f"{code} 未配置客户时薪（仓库价格配置）")
            warning = (f"Lager {code} 的 {aggregate['count']} 条工时没有工作包价格（{'；'.join(sorted(aggregate['reasons']))}），"
                       f"这一行按旧价格来源「仓库时薪」计价。请在「交付配置 › 工作包 › 价格」录入「客户单价（应收）· 每小时」后重新生成草稿")
            warnings.append(warning)
            if len(models) > 1:
                # AÜ only when an AÜ contract is among them
                rest = " / ".join(label for m, label in (("werkvertrag", "承揽"), ("dienstvertrag", "服务")) if m in models)
                mix = (f"派遣（AÜ）和{rest or '其他'}合同的工时不能合在一行开" if "aueg" in models
                       else "承揽和服务合同的工时不能合在一行开")
                warnings.append(f"客户本期有不同交付模式的合同（{' / '.join(_MODEL_LABELS.get(m, m) for m in sorted(models))}），"
                                f"Lager {code} 的 {aggregate['count']} 条工时没有工作包价格，分不清按哪种合同开：这一行用了中性说法"
                                f"「Dienstleistungen」。{mix}，请把工时挂到对应的工作包、录入工作包价格后重新生成草稿")
            lines.append({"description": _fallback_hours_text(models, w.name if w else code, aggregate["count"]),
                          "qty": round(aggregate["hours"], 2), "unit": "Std.", "unit_price": rate, "source": "hours",
                          "warehouse": code, "price_source": "warehouse_rate", "warning": warning})
        if other_customer:
            warnings.append(f"另有 {other_customer} 条工时挂在其他客户的工作包上，未计入本账单")
        if held_unassigned:
            warnings.append(f"另有 {held_unassigned} 条工时的班还在待归属（或已被 HR 驳回），未计入：HR 在「进场与待归属」"
                            f"归到工作包后，下一次生成草稿再按工作包价格计。工资照常")
        unverified_timesheets = gate.blocked.get(("hours", BillingGate.STRICT_REASON), 0)
        if unverified_timesheets:
            warnings.append(f"另有 {unverified_timesheets} 条工时（派遣 / 旧数据）未完成工人、甲方、公司三方确认，未计入")
        pending = db.scalar(select(func.count(Timesheet.id)).where(
            Timesheet.warehouse_code.in_(codes), Timesheet.work_date >= start, Timesheet.work_date <= end,
            Timesheet.approval_status.in_(["draft", "wh_pending"])))
        if pending:
            warnings.append(f"另有 {pending} 条工时尚未经仓库审批，未计入")
    if include.get("containers", True):
        groups: dict[tuple, dict] = {}
        priced_containers: dict[tuple, dict] = {}
        container_rows = db.scalars(select(ContainerRecord).where(
            ContainerRecord.warehouse_code.in_(codes), ContainerRecord.work_date >= start, ContainerRecord.work_date <= end,
            ContainerRecord.approval_status.in_(["wh_approved", "fin_approved"]),
        ).order_by(ContainerRecord.work_date, ContainerRecord.id)).all()
        # B2-M7: one container, day and direction entered twice (before containers.create / approve refused it) is billed
        # once — the first record; the others are listed, never billed (billing may be lower, never too high)
        seen_containers: set[tuple] = set()
        first_records = []
        for c in container_rows:
            key = ((c.warehouse_code or "").strip().upper(), (c.container_no or "").strip().upper(), c.work_date,
                   c.load_type or "unload")
            if key not in seen_containers:
                seen_containers.add(key)
                first_records.append(c)
        if len(first_records) < len(container_rows):
            warnings.append(f"{len(container_rows) - len(first_records)} 条柜记录是同一个柜、同一天、同一装卸方向的第二条"
                            "（录重了？），没有计费：请在「卸柜记录」核对重复的柜记录，驳回多余的一条")
        container_rows = first_records
        container_ops = db.scalars(select(OperationLog).where(
            OperationLog.source == "container",
            OperationLog.warehouse_code.in_(codes),
            OperationLog.work_date >= start,
            OperationLog.work_date <= end,
        )).all()
        op_by_external_ref = {log.external_ref: log for log in container_ops if log.external_ref}
        operation_kinds: dict[int, set[str]] = {}
        for log in container_ops:
            required = set()
            if float(log.qty or 0) > 0 or not float(log.hours or 0):
                required.add("piece")
            if float(log.hours or 0) > 0:
                required.add("time")
            operation_kinds[log.id] = required or {"piece"}
        gate.load("operation", operation_kinds)
        unverified_containers, other_customer, revenue_differs = 0, 0, 0
        for c in container_rows:
            try:
                worker_ids = json.loads(c.worker_ids or "[]")
            except (TypeError, json.JSONDecodeError):
                worker_ids = []
            expected_group_size = max(int(c.group_size or 0), 1)
            expected_refs = [f"container:{c.cn_no}:{worker_id}" for worker_id in worker_ids]
            if (not expected_refs or len(expected_refs) != expected_group_size
                    or any(ref not in op_by_external_ref
                           or op_by_external_ref[ref].status != "confirmed" for ref in expected_refs)):
                unverified_containers += 1
                continue
            # 0.8: the container's model decides — AÜG every worker's three-party confirmation, Werk / Dienst the employer's
            # confirmation of every worker's share + the delivery proof (the client never confirms named workers there)
            if not gate.allows("containers", c.id,
                               [("operation", op_by_external_ref[ref].id, operation_kinds[op_by_external_ref[ref].id])
                                for ref in expected_refs],
                               warehouse_code=c.warehouse_code, work_date=c.work_date, work_package_id=c.work_package_id):
                continue
            code = _container_rate_code(c.container_type, c.load_type)
            # a container record names no customer (no client field, no placement): at a site in several finance lists
            # with nobody's package that day it is billed by nobody
            package, rate, problem = prices.resolve(c.work_package_id, c.warehouse_code, c.work_date,
                                                    lambda p, day: prices.container_rate(p, day, code))
            if problem == "other_customer":
                other_customer += other_customer_row(c.work_package_id, package, c.warehouse_code, c.work_date, "containers")
                continue
            if unowned_row(problem, c.warehouse_code, "containers", None) or unlinked_row(problem, c.warehouse_code, "containers"):
                continue
            if rate is not None:
                g = priced_containers.setdefault((package.id, rate.id, c.container_type, c.load_type),
                                                 {"package": package, "rate": rate, "rows": []})
                g["rows"].append(c)
                if float(c.client_revenue or 0) and abs(float(c.client_revenue) - float(rate.rate_amount)) >= 0.005:
                    revenue_differs += 1
                continue
            g = groups.setdefault((c.warehouse_code, c.container_type, c.load_type), {"n": 0, "sum": 0.0, "priced": 0, "reasons": set()})
            w = whs.get(c.warehouse_code)
            price = float(c.client_revenue or 0) or float(getattr(w, _CN_RATE.get((c.container_type, c.load_type), ""), 0) or 0) if w else float(c.client_revenue or 0)
            g["n"] += 1
            g["sum"] += price
            g["priced"] += 1 if price else 0
            g["reasons"].add(prices.reason(problem, package, "container"))
        unverified_containers += gate.blocked.get(("containers", BillingGate.STRICT_REASON), 0)
        if unverified_containers:
            warnings.append(f"另有 {unverified_containers} 个柜的人员映射不完整，或（派遣 / 旧数据）工人、甲方、公司核验未全部完成，未计入")
        if other_customer:
            warnings.append(f"另有 {other_customer} 个柜挂在其他客户的工作包上，未计入本账单")
        if revenue_differs:
            warnings.append(f"{revenue_differs} 个柜记录上填的客户收入和工作包价格不同：账单按工作包价格计（价格只认工作包）")
        for (pid, rid, ctype, ltype), g in priced_containers.items():
            package, rate, rows = g["package"], g["rate"], g["rows"]
            model = prices.model(package)
            what = f"Container {ctype} {'Beladung' if ltype == 'load' else 'Entladung'}"
            detail = [{"ref": c.container_no or c.cn_no, "date": c.work_date.isoformat(), "qty": 1.0} for c in rows]
            lines.append(_package_line("containers", package, rate, model,
                                       _package_text("containers", model, package, what, package.warehouse_code),
                                       len(rows), "Container", package.warehouse_code, detail))
            if accepted := gate.acceptance("containers", [c.id for c in rows]):
                lines[-1]["acceptance"] = accepted
        for (code, ctype, ltype), g in sorted(groups.items()):
            if g["priced"] < g["n"]:
                warnings.append(f"{code} {ctype} {'装柜' if ltype == 'load' else '卸柜'}：{g['n'] - g['priced']} 个柜未配置单价")
            warning = (f"Lager {code} {ctype} {'装柜' if ltype == 'load' else '卸柜'} 的 {g['n']} 个柜没有工作包价格"
                       f"（{'；'.join(sorted(g['reasons']))}），这一行按旧价格来源（柜记录收入 / 仓库柜价）计价。"
                       "请在「交付配置 › 工作包 › 价格」录入「客户单价（应收）· 每柜」后重新生成草稿")
            warnings.append(warning)
            lines.append({"description": f"Container {ctype} {'Beladung' if ltype == 'load' else 'Entladung'} – Lager {code}",
                          "qty": g["n"], "unit": "Container", "unit_price": round(g["sum"] / g["n"], 4) if g["n"] else 0,
                          "source": "containers", "warehouse": code, "price_source": "container_price", "warning": warning})
    if include.get("operations", False):
        from backend.services.ops_ingest import billable_operation_condition
        operation_rows = db.scalars(select(OperationLog).where(
            OperationLog.warehouse_code.in_(codes), OperationLog.work_date >= start,
            OperationLog.work_date <= end, OperationLog.status == "confirmed",
            OperationLog.source != "container", OperationLog.op_type_id.isnot(None),
            single_quantity_source_condition(["confirmed"]),
            # 0.14 receipt → RECV (B2-M2 / B2-I1): a pay-only row is never on the draft, whatever its cases say
            billable_operation_condition(),
        ).order_by(OperationLog.work_date, OperationLog.id)).all()
        operation_kinds: dict[int, set[str]] = {}
        for log in operation_rows:
            required = set()
            if float(log.qty or 0) > 0 or not float(log.hours or 0):
                required.add("piece")
            if float(log.hours or 0) > 0:
                required.add("time")
            operation_kinds[log.id] = required or {"piece"}
        gate.load("operation", operation_kinds)
        totals_by_type: dict[tuple[int, str], dict] = {}
        priced_ops: dict[tuple, dict] = {}
        type_by_id = {item.id: item for item in db.scalars(select(OperationType)).all()}
        other_customer, no_hours = 0, defaultdict(int)
        for log in operation_rows:
            if not gate.allows("operations", log.id, [("operation", log.id, operation_kinds[log.id])],
                               warehouse_code=log.warehouse_code, work_date=log.work_date,
                               work_package_id=log.work_package_id, work_assignment_id=log.work_assignment_id):
                continue
            t = type_by_id.get(log.op_type_id)
            code = (t.code if t else None) or log.op_code
            owner = lambda log=log: prices.owner_of(log.warehouse_code, log.work_assignment_id, log.client)   # noqa: E731
            package, rate, problem = prices.resolve(log.work_package_id, log.warehouse_code, log.work_date,
                                                    lambda p, day: prices.operation_rate(p, day, code, t.unit if t else None),
                                                    owner)
            if problem == "other_customer":
                other_customer += other_customer_row(log.work_package_id, package, log.warehouse_code, log.work_date, "operations")
                continue
            if unowned_row(problem, log.warehouse_code, "operations", owner) or unlinked_row(problem, log.warehouse_code, "operations"):
                continue
            if rate is not None:
                if rate.rate_basis == "hour" and not float(log.hours or 0):
                    no_hours[(package.package_no, code)] += 1
                    continue
                g = priced_ops.setdefault((package.id, rate.id, log.op_type_id), {"package": package, "rate": rate, "type": t, "jobs": {}})
                # one job = one order / reference (the time of a job is rounded once, not per worker record)
                job = g["jobs"].setdefault(log.ref_no or log.op_no, {"date": log.work_date, "qty": 0.0, "minutes": Decimal(0)})
                g.setdefault("ids", []).append(log.id)
                job["qty"] += float(log.qty or 0)
                job["minutes"] += _row_minutes(log.hours)
                continue
            agg = totals_by_type.setdefault((log.op_type_id, log.warehouse_code), {"qty": 0.0, "reasons": set()})
            agg["qty"] += float(log.qty or 0)
            agg["reasons"].add(prices.reason(problem, package, "piece"))
        if other_customer:
            warnings.append(f"另有 {other_customer} 条作业记录挂在其他客户的工作包上，未计入本账单")
        unverified_operations = gate.blocked.get(("operations", BillingGate.STRICT_REASON), 0)
        if unverified_operations:
            warnings.append(f"另有 {unverified_operations} 条计件/工时作业（派遣 / 旧数据）未完成三方确认，未计入")
        for (package_no, code), n in sorted(no_hours.items()):
            warnings.append(f"工作包 {package_no} 的作业 {code} 按小时计价，但有 {n} 条作业记录没有工时，未计入：请在「作业记录」补上开始 / 结束时间")
        for g in priced_ops.values():
            package, rate, t, jobs = g["package"], g["rate"], g["type"], g["jobs"]
            model, name = prices.model(package), (t.name_de or t.name) if t else rate.operation_code
            if rate.rate_basis == "hour":
                increment = rate.billing_increment_minutes
                rows = [(ref, job, billed_minutes(job["minutes"], increment)) for ref, job in jobs.items()]
                minutes, billed = sum((j["minutes"] for _, j, _ in rows), Decimal(0)), sum((b for _, _, b in rows), Decimal(0))
                qty = _billed_hours(billed, rate.rate_amount)
                text = _package_text("operations", model, package, name, package.warehouse_code, increment)
                if increment:
                    text += f" · erfasst {_minutes_text(minutes)} Min., abgerechnet {_minutes_text(billed)} Min."
                detail = [{"ref": ref, "date": job["date"].isoformat(), "qty": round(job["qty"], 2), "minutes": float(job["minutes"]),
                           "billed_minutes": float(b)} for ref, job, b in rows]
                lines.append(_package_line("operations", package, rate, model, text, qty, "Std.", package.warehouse_code,
                                           detail, minutes, billed))
                if accepted := gate.acceptance("operations", g.get("ids", [])):
                    lines[-1]["acceptance"] = accepted
                hour_packages[package.package_no].add("operations")
                if model == "werkvertrag":
                    warnings.append(_werkvertrag_hourly_warning(package))
                if not _exact_increment(increment):
                    warnings.append(_inexact_increment_warning(package, increment, billed, qty, rate.rate_amount))
                continue
            qty = round(sum(job["qty"] for job in jobs.values()), 2)
            if not qty:
                continue
            detail = [{"ref": ref, "date": job["date"].isoformat(), "qty": round(job["qty"], 2)} for ref, job in jobs.items()]
            lines.append(_package_line("operations", package, rate, model,
                                       _package_text("operations", model, package, name, package.warehouse_code),
                                       qty, rate.unit_code or (t.unit if t else "Stk."), package.warehouse_code, detail))
            if accepted := gate.acceptance("operations", g.get("ids", [])):
                lines[-1]["acceptance"] = accepted
        for (tid, code), agg in totals_by_type.items():
            t = type_by_id.get(tid)
            if t is None or not t.client_rate:
                if t is not None and agg["qty"]:
                    warnings.append(f"Lager {code} 作业 {t.code}（{round(agg['qty'], 2)} {t.unit or ''}）既没有工作包价格也没有作业类型单价，未计入")
                continue
            warning = (f"Lager {code} 作业 {t.code} 没有工作包价格（{'；'.join(sorted(agg['reasons']))}），这一行按旧价格来源"
                       "「作业类型客户单价」计价。请在「交付配置 › 工作包 › 价格」录入这个作业代码的「客户单价（应收）· 每件」后重新生成草稿")
            warnings.append(warning)
            lines.append({"description": f"{t.name_de or t.name} – Lager {code}", "qty": round(agg["qty"], 2),
                          "unit": t.unit or "Stk.", "unit_price": float(t.client_rate), "source": "operations", "warehouse": code,
                          "price_source": "operation_type", "warning": warning})
    kinds_text = {"hours": ("这条工时", "条工时"), "containers": ("这个柜", "个柜"), "operations": ("这条作业记录", "条作业记录")}
    for (kind, code, package_ids), n in unclaimed.items():
        site = [prices.package(pid) for pid in package_ids]
        owners = [db.get(Customer, p.customer_id) for p in site]
        names = "、".join(dict.fromkeys(f"客户 {c.name}" for c in owners if c is not None)) or "其他客户"
        one, many = kinds_text[kind]
        # only a work job (its operation logs) can be linked afterwards; a timesheet / container record cannot
        remedy = ("在现场派工 › 更正里给任务挂工作包后重新生成草稿" if kind == "operations"
                  else "核对归属后在草稿里手工加一行，或以后让工人按派工打卡")
        warnings.append(f"Lager {code}：{one if n == 1 else f'{n} {many}'}没挂工作包，在{names} 的工作包现场"
                        f"（{'、'.join(p.package_no for p in site)}），需先确认归属：未计入本账单。是本客户的，请{remedy}")
    for (kind, code, who), n in unowned.items():
        one, many = kinds_text[kind]
        rows = one if n == 1 else f"{n} {many}"
        if who is None:
            sharers = "、".join(f"客户 {c.name}" for c in prices.listing.get(code, []))
            warnings.append(f"{code} 是多个客户共用的现场，{rows}不知道属于哪个客户，没有计入，请核对后手工加行"
                            f"（{sharers} 的「关联仓库」里也有 {code}，作业日各家都没有生效的工作包）")
        else:
            owner = db.get(Customer, who)
            source = "按记录上的派工或客户标记" if kind == "operations" else "按记录上的派工"
            # also at a site no other current customer's list has (another customer's unlisted package, a former customer)
            site =f"{code} 是多个客户共用的现场：" if prices.listing.get(code) else f"Lager {code}："
            warnings.append(f"{site}{rows}{source}属于"
                            f"{f'客户 {owner.name}' if owner is not None else '其他客户'}，未计入本账单")
    for (kind, code), n in sorted(unlinked.items()):
        one, many = kinds_text[kind]
        packages = "、".join(dict.fromkeys(p.package_no for p in prices.site if p.warehouse_code == code))
        warnings.append(f"Lager {code}：{one if n == 1 else f'{n} {many}'}没挂工作包，未计入本账单。系统不再把没挂工作包的记录"
                        f"自动算到本客户在这个仓的工作包（{packages}）上：请在「运营 › 零计件与待归属」的待归属清单里逐条归到正确的工作包"
                        "（现场任务的记录在「现场派工 › 更正」给任务挂工作包），然后重新生成草稿")
    for code, former in prices.inactive.items():
        warnings.extend(f"客户 {c.name} 已停用，但它的「关联仓库」里还有 {code}：请在「财务 › 客户」里去掉" for c in former)
    # another customer's package at a site that customer's finance list lacks: it claims no row here, and that customer's
    # draft never reads the site (rows linked to the package are billed by nobody)
    unlisted: dict[tuple, list] = defaultdict(list)
    for pid, code in prices.unlisted_seen:
        p = prices.package(pid)
        unlisted[(p.customer_id, code)].append(p.package_no)
    for (cid, code), package_nos in unlisted.items():
        other = db.get(Customer, cid)
        name = f"客户 {other.name}" if other is not None else "其他客户"
        warnings.append(f"Lager {code} 有{name} 的工作包（{'、'.join(package_nos)}），但{name} 的「关联仓库」里没有 {code}，"
                        f"它的账单读不到 {code} 的记录：这些工作包不认领 {code} 没挂工作包的记录（按本客户计，"
                        f"记录上写明属于其他客户的除外），挂在这些工作包上的记录哪张账单都没有计入。请在「财务 › 客户」核对{name} 的关联仓库后重新生成草稿")
    warnings.extend(gate.warnings())
    # 0.8: the basis of every Werk / Dienst line (which delivery proof, sent when, accepted / deemed accepted from when)
    for line in lines:
        for a in line.get("acceptance") or []:
            if a["kind"] == "client_confirmed":
                continue   # rows the client confirmed one by one before 0.8: the line's acceptance list says so
            how = (f"甲方 {a['accepted_on']} 认可" if a["state"] == "accepted" else f"{a['deemed_on']} 起视为认可")
            warnings.append(f"工作包 {line.get('package_no')} · {line['description'][:60]}：依据{a['kind_label']} #{a['proof_id']}"
                            f"（{a['period_from']} – {a['period_to']}），{a['sent_on']} 发出，{how}")
    for package_no, kinds in sorted(hour_packages.items()):
        if kinds == {"timesheets", "operations"}:
            warnings.append(f"工作包 {package_no} 同一期间既按工时表、又按作业记录的工时计费：同一段时间可能算了两次，"
                            "请只保留一种（生成草稿时只勾「工时」或只勾「计件作业」）")
    # grouped per work package (its hours, containers, operations; older price versions first), then the lines without one
    lines.sort(key=lambda l: (l.get("package_no") is None, l.get("package_no") or "", _SOURCE_RANK.get(l.get("source"), 9),
                              l.get("warehouse") or ""))
    return lines, list(dict.fromkeys(warnings))


INVOICE_TYPES = {"service_invoice", "standard_invoice", "export_invoice", "proforma", "advance_invoice", "final_invoice"}
TAX_TREATMENTS = {"customer_default", "domestic_standard", "domestic_reduced", "reverse_charge",
                  "intra_community_zero", "export_zero", "exempt", "no_vat"}
SUPPLY_TYPES = {"service", "goods"}
EU_MEMBER_COUNTRY_CODES = {
    "AT", "BE", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "FR", "DE", "GR", "HU", "IE",
    "IT", "LV", "LT", "LU", "MT", "NL", "PL", "PT", "RO", "SK", "SI", "ES", "SE",
}


def _tax_setup(treatment: str, customer: Optional[Customer] = None) -> tuple[str, float, bool]:
    selected = treatment
    if selected == "customer_default":
        selected = "reverse_charge" if customer and customer.reverse_charge else "domestic_standard"
    if selected == "domestic_standard":
        return selected, float(settings_store.get("vat_rate") or 0.19), False
    if selected == "domestic_reduced":
        return selected, 0.07, False
    if selected == "reverse_charge":
        return selected, 0.0, True
    if selected in {"intra_community_zero", "export_zero", "exempt", "no_vat"}:
        return selected, 0.0, False
    raise HTTPException(400, "不支持的税务处理方式")


def _sync_invoice_tax(inv: Invoice, customer: Optional[Customer] = None) -> None:
    """Keep the stored rate and reverse-charge flag derived from the selected tax treatment."""
    if inv.document_type == "proforma":
        inv.tax_treatment, inv.vat_rate, inv.reverse_charge = "no_vat", 0.0, False
        return
    treatment = inv.tax_treatment or ("reverse_charge" if inv.reverse_charge else "domestic_standard")
    inv.tax_treatment, inv.vat_rate, inv.reverse_charge = _tax_setup(treatment, customer)


class DraftIn(BaseModel):
    customer_id: int
    entity_id: Optional[int] = None  # 开票公司；不填时按客户合同推断
    period_from: date
    period_to: date
    include: dict = {"hours": True, "containers": True, "operations": False}
    document_type: str = "service_invoice"
    tax_treatment: str = "customer_default"
    supply_type: str = "service"
    tax_explanation: Optional[str] = Field(None, max_length=1000)
    delivery_country: Optional[str] = Field(None, min_length=2, max_length=2)
    export_reference: Optional[str] = Field(None, max_length=120)
    purchase_order: Optional[str] = Field(None, max_length=120)
    service_date: Optional[date] = None


@router.get("/invoices")
def list_invoices(status: Optional[str] = None, customer_id: Optional[int] = None, user: User = Depends(get_current_user),
                  db: Session = Depends(get_db)):
    _need(user, CUSTOMER_READ)
    stmt = select(Invoice).order_by(Invoice.created_at.desc()).limit(500)
    if status:
        stmt = stmt.where(Invoice.status == status)
    if customer_id:
        stmt = stmt.where(Invoice.customer_id == customer_id)
    today = business_date()
    out = []
    for i in db.scalars(stmt).all():
        d = _inv_dict(i)
        d.pop("lines")
        d["overdue"] = i.status == "issued" and i.kind == "invoice" and i.document_type != "proforma" and bool(i.due_date) and i.due_date < today
        out.append(d)
    return out


@router.post("/invoices/draft", status_code=201)
def create_draft(body: DraftIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _need(user, FIN_ROLES)
    c = db.get(Customer, body.customer_id)
    if c is None:
        raise HTTPException(404, "客户不存在")
    if body.period_to < body.period_from:
        raise HTTPException(400, "结束日期早于开始日期")
    codes = [x for x in (c.warehouse_codes or "").split(",") if x]
    lines, warnings = (build_invoice_lines(db, codes, body.period_from, body.period_to, body.include, customer_id=c.id) if codes
                       else ([], ["客户未关联仓库，请手工添加明细"]))
    if body.document_type not in INVOICE_TYPES:
        raise HTTPException(400, "不支持的账单模板")
    if body.supply_type not in SUPPLY_TYPES:
        raise HTTPException(400, "不支持的交易类型")
    treatment = "no_vat" if body.document_type == "proforma" else body.tax_treatment
    if treatment not in TAX_TREATMENTS:
        raise HTTPException(400, "不支持的税务处理方式")
    treatment, vat_rate, reverse_charge = _tax_setup(treatment, c)
    from backend.services import group as G
    entity_id = body.entity_id or G.default_entity_for_customer(db, c.id)
    if body.entity_id and db.get(G.LegalEntity, body.entity_id) is None:
        raise HTTPException(404, "开票公司不存在")
    if entity_id is None and G.has_entities(db):
        warnings.append("没能推断开票公司（客户有多家集团公司的合同或没有合同）：开具前请选择")
    inv = Invoice(entity_id=entity_id, customer_id=c.id, customer_name=c.name, customer_address=c.address, customer_vat_id=c.vat_id,
                  period_from=body.period_from, period_to=body.period_to, document_type=body.document_type,
                  supply_type=body.supply_type, tax_treatment=treatment, tax_explanation=body.tax_explanation,
                  delivery_country=(body.delivery_country or "").upper() or None,
                  export_reference=body.export_reference, purchase_order=body.purchase_order,
                  service_date=body.service_date, reverse_charge=reverse_charge, vat_rate=vat_rate,
                  status="draft", created_by=user.display_name)
    lines = _apply_advance_deductions(db, inv, lines)
    if any(l.get("source") == "advance_deduction" for l in lines):
        warnings.append("已自动扣除本期已开具的预付款发票（Abschlagsrechnung）")
        # the price-source warnings of the built lines are already in warnings (build_invoice_lines)
        warnings += [l["warning"] for l in lines if l.get("warning") and l.get("source") == "advance_deduction"]
    _totals(inv, lines)
    db.add(inv)
    db.commit()
    return {**_inv_dict(inv), "warnings": warnings}


class InvoiceUpdate(BaseModel):
    lines: Optional[list[dict]] = None
    notes: Optional[str] = Field(None, max_length=2000)
    period_from: Optional[date] = None
    period_to: Optional[date] = None
    vat_rate: Optional[float] = Field(None, ge=0, le=0.5)
    document_type: Optional[str] = None
    supply_type: Optional[str] = None
    tax_treatment: Optional[str] = None
    tax_explanation: Optional[str] = Field(None, max_length=1000)
    delivery_country: Optional[str] = Field(None, min_length=2, max_length=2)
    export_reference: Optional[str] = Field(None, max_length=120)
    purchase_order: Optional[str] = Field(None, max_length=120)
    service_date: Optional[date] = None


def _get_inv(db: Session, iid: int) -> Invoice:
    i = db.get(Invoice, iid)
    if i is None:
        raise HTTPException(404, "账单不存在")
    return i


def _get_inv_for_update(db: Session, iid: int) -> Invoice:
    i = db.scalar(select(Invoice).where(Invoice.id == iid).with_for_update())
    if i is None:
        raise HTTPException(404, "账单不存在")
    return i


@router.get("/invoices/{iid}")
def get_invoice(iid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _need(user, CUSTOMER_READ)
    inv = _get_inv(db, iid)
    d = _inv_dict(inv)
    stale = _consumed_deduction_warnings(db, inv)
    if stale:
        d["warnings"] = d.get("warnings", []) + stale
    return d


# what a built line carries because its quantity / price came from the work package price and the recorded minutes
# (build_invoice_lines); 'warning' = the builder's price-source hint. work_package_id / package_no stay (whose work it is).
_PRICED_LINE_TRACE = ("detail", "appendix", "minutes", "billed_minutes", "rate_id", "billing_increment_minutes", "warning")


def _same_number(a, b) -> bool:
    """The editor sends numbers back as typed ('8', 8, 8.0); _totals keeps 4 decimals."""
    try:
        return round(float(a or 0), 4) == round(float(b or 0), 4)
    except (TypeError, ValueError):
        return False


# whose work a built line is (the contract, so the company that may invoice it, 0.14-f): never dropped by an edit
_LINE_PACKAGE_KEYS = ("work_package_id", "package_no", "delivery_model")


def _match_stored_lines(stored: list[dict], stored_by_asset: dict, body_lines: list[dict], used: set[int]) -> dict[int, dict]:
    """Which stored draft line each edited line (by its index in body_lines) is. First the sure matches: the asset_id the
    client sends back, then the unchanged description (preferring the stored line of the package the client sends back).
    Then, for a reworded line (0.14, B2-M1: rewording the text must not drop work_package_id and with it the company
    check at issue): the work_package_id the client sends back when the draft carries it — for every edited line first —,
    then for a line that sent no keys back the stored package line in the same place, or the one unmatched package line
    with the same quantity and price. F-M3: those two fallbacks never take a stored line whose work_package_id another
    edited line sends back and keeps (R3-M2: a line update_invoice drops claims nothing), nor one whose price_source
    differs from the one the line sends (the builder's fallback hours line comes back with 'warehouse_rate': it is not a
    package line, also when the package line before it was deleted).
    A work_package_id or asset_id the draft never carried is never taken from the client."""
    package_ids = {s["work_package_id"] for s in stored if type(s.get("work_package_id")) is int}
    out: dict[int, dict] = {}
    places: dict[int, int] = {}
    place = 0
    for n, l in enumerate(body_lines):
        if l.get("source") != "advance_deduction":
            places[n], place = place, place + 1

    def take(n: int, prev: Optional[dict]) -> None:
        if prev is not None:
            used.add(id(prev))
            out[n] = prev

    def sent_package(l: dict):
        p = l.get("work_package_id")
        return p if type(p) is int and p in package_ids else None

    def kept_line(l: dict) -> bool:
        """update_invoice keeps only lines with a description; a sent advance_deduction line is dropped (the deductions
        are rebuilt by _apply_advance_deductions). R3-M2: a dropped line matches no stored line and claims no package."""
        return bool(str(l.get("description") or "").strip()) and l.get("source") != "advance_deduction"

    for n, l in enumerate(body_lines):
        desc = str(l.get("description") or "").strip()[:300]
        if not kept_line(l):
            continue
        prev = stored_by_asset.get(l.get("asset_id")) if type(l.get("asset_id")) is int else None
        if prev is None:
            same = [s for s in stored if id(s) not in used and s.get("description") == desc]
            prev = next((s for s in same if sent_package(l) is not None and s.get("work_package_id") == sent_package(l)),
                        same[0] if same else None)
        take(n, prev)
    def open_line(n: int, l: dict) -> bool:
        return n not in out and kept_line(l)

    # the package the client sends back, for every edited line before any fallback (F-M3: a reordered keyless line must
    # not take the place of the package line that comes later in the list)
    for n, l in enumerate(body_lines):
        pkg = sent_package(l)
        if not open_line(n, l) or pkg is None:
            continue
        here = stored[places[n]] if places[n] < len(stored) else None
        mine = [s for s in stored if id(s) not in used and s.get("work_package_id") == pkg]
        take(n, here if any(here is s for s in mine) else (mine[0] if mine else None))
    # packages an edited line names itself and keeps (R3-M2): only a kept line counts (not one with an empty description,
    # not a sent advance_deduction line), and only when it carries that package after the edit — the stored line it is
    # matched to is that package's line, or it is one more line of the package (update_invoice gives it the package's
    # keys). A line that names a package but was matched to another stored line by its description does not carry it.
    claimed = set()
    for n, l in enumerate(body_lines):
        pkg = sent_package(l)
        if pkg is not None and kept_line(l) and (n not in out or out[n].get("work_package_id") == pkg):
            claimed.add(pkg)

    def may_fall_back(l: dict, s: dict) -> bool:
        """A keyless edited line may be the stored package line ``s`` only when no edited line sends that package back
        and the line does not say it was priced otherwise (price_source)."""
        price_source = l.get("price_source")
        return (id(s) not in used and type(s.get("work_package_id")) is int and s["work_package_id"] not in claimed
                and (price_source in (None, "") or price_source == s.get("price_source")))

    for n, l in enumerate(body_lines):
        if not open_line(n, l) or type(l.get("work_package_id")) is int or type(l.get("asset_id")) is int:
            continue
        here = stored[places[n]] if places[n] < len(stored) else None
        if (here is not None and may_fall_back(l, here)
                and (l.get("source") in (None, "") or l.get("source") == here.get("source"))):
            prev = here
        else:
            same_numbers = [s for s in stored if may_fall_back(l, s)
                            and _same_number(l.get("qty"), s.get("qty"))
                            and _same_number(l.get("unit_price"), s.get("unit_price"))]
            prev = same_numbers[0] if len(same_numbers) == 1 else None
        take(n, prev)
    return out


@router.put("/invoices/{iid}")
def update_invoice(iid: int, body: InvoiceUpdate, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _need(user, FIN_ROLES)
    inv = _get_inv_for_update(db, iid)
    if inv.status != "draft":
        raise HTTPException(400, "已开具的账单不能修改，请作废后重开")
    if body.vat_rate is not None:
        raise HTTPException(400, "VAT 税率由所选税务处理和公司设置确定，不能单独覆盖")
    for k in ("notes", "period_from", "period_to", "tax_explanation", "delivery_country",
              "export_reference", "purchase_order", "service_date"):
        if k not in body.model_fields_set:
            continue
        v = getattr(body, k)
        setattr(inv, k, (v.strip().upper() or None) if k == "delivery_country" and isinstance(v, str) else
                (v.strip() or None) if isinstance(v, str) else v)
    if body.document_type is not None:
        if body.document_type not in INVOICE_TYPES:
            raise HTTPException(400, "不支持的账单模板")
        inv.document_type = body.document_type
        if body.document_type == "proforma":
            inv.tax_treatment, inv.vat_rate, inv.reverse_charge = "no_vat", 0.0, False
    if body.supply_type is not None:
        if body.supply_type not in SUPPLY_TYPES:
            raise HTTPException(400, "不支持的交易类型")
        inv.supply_type = body.supply_type
    if body.tax_treatment is not None:
        if body.tax_treatment not in TAX_TREATMENTS:
            raise HTTPException(400, "不支持的税务处理方式")
        if inv.document_type != "proforma":
            inv.tax_treatment = body.tax_treatment
    if inv.period_from and inv.period_to and inv.period_to < inv.period_from:
        raise HTTPException(400, "服务期间结束日期不能早于开始日期")
    _sync_invoice_tax(inv, db.get(Customer, inv.customer_id))
    lines = json.loads(inv.lines or "[]")
    if body.lines is not None:
        # what a stored line carries besides what the editor shows — asset_id (the asset-month a rent line bills, see
        # group._billed_rent), source, warehouse, work_package_id … — stays on it when the client sends its asset_id or
        # work_package_id back, the line keeps its description, or a reworded line stays in its place / keeps its numbers
        # (_match_stored_lines); an asset_id or work_package_id this draft never carried is not taken from the client
        stored = [l for l in lines if isinstance(l, dict) and l.get("source") != "advance_deduction"]
        stored_by_asset = {l["asset_id"]: l for l in stored if type(l.get("asset_id")) is int}
        used: set[int] = set()
        prevs = _match_stored_lines(stored, stored_by_asset, body.lines, used)
        # 0.14 (B2-M1): the keys that say whose contract a line is work under; a line keeps them whenever it is one of the
        # draft's package lines, so the company check at issue (_line_contract_problems) still sees it
        package_keys = {s["work_package_id"]: {k: s[k] for k in _LINE_PACKAGE_KEYS if k in s}
                        for s in stored if type(s.get("work_package_id")) is int}
        lines = []
        for n, l in enumerate(body.lines):
            desc = str(l.get("description") or "").strip()[:300]
            if not desc:
                continue
            prev = prevs.get(n)
            kept = {k: v for k, v in (prev or {}).items() if k not in ("description", "qty", "unit", "unit_price", "amount")}
            sent_package = l.get("work_package_id") if type(l.get("work_package_id")) is int else None
            if prev is None and sent_package in package_keys:
                # one more line of a package this draft carries (its stored lines are all matched): still that package's work
                kept = dict(package_keys[sent_package])
            if prev is not None and not (_same_number(l.get("qty"), prev.get("qty"))
                                         and _same_number(l.get("unit_price"), prev.get("unit_price"))):
                # an edited quantity / price is no longer what the work package price and the recorded minutes gave: the
                # Leistungsnachweis (detail / appendix), the minutes and the price trace would print or claim stale values
                kept = {k: v for k, v in kept.items() if k not in _PRICED_LINE_TRACE}
                if "price_source" in prev:
                    kept["price_source"] = "manual"
                if "Min., abgerechnet" in desc:   # the builder's minutes text (build_invoice_lines) is left in the description
                    kept["warning"] = (f"「{desc[:60]}」改了数量或单价，行文字里的分钟数（erfasst / abgerechnet … Min.）"
                                       "还是原来的：请一并改行文字，或删除草稿重新生成")
            lines.append({**kept, "description": desc, "qty": l.get("qty") or 0, "unit": str(l.get("unit") or "")[:20],
                          "unit_price": l.get("unit_price") or 0, "source": l.get("source") or kept.get("source") or "manual",
                          "warehouse": l.get("warehouse", kept.get("warehouse"))})
    lines = _apply_advance_deductions(db, inv, lines)
    _totals(inv, lines)
    db.commit()
    return _inv_dict(inv)


@router.delete("/invoices/{iid}")
def delete_draft(iid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _need(user, FIN_ROLES)
    inv = _get_inv_for_update(db, iid)
    if inv.status != "draft":
        raise HTTPException(400, "只能删除草稿；已开具的账单请作废")
    db.delete(inv)
    db.commit()
    return {"ok": True}


def _company_missing(company: dict) -> list[str]:
    miss = [label for key, label in (("company_name", "公司名称"), ("company_address", "公司地址"))
            if not (company.get(key) or "").strip()]
    if not (company.get("company_tax_number") or company.get("company_vat_id")):
        miss.append("Steuernummer 或 USt-IdNr.")
    return miss


def _invoice_series_prefix(d: date, document_type: str = "service_invoice", entity=None) -> str:
    """Each group company has its own consecutive series (§ 14 UStG): <prefix>-RE-<year>-."""
    from backend.services.group import invoice_prefix
    return invoice_prefix(entity, d, document_type)


def _next_invoice_no(db: Session, d: date, document_type: str = "service_invoice", entity=None) -> str:
    return next_sequence_no(db, Invoice, Invoice.invoice_no, _invoice_series_prefix(d, document_type, entity), width=5)


INVOICE_NO_ATTEMPTS = 3


def _assign_invoice_no(db: Session, inv: Invoice, issue_date: date) -> None:
    """Assign the next number of the series; numbers must follow the issue-date order (GoBD/§ 14 UStG).

    A concurrent issuer can take the same number between MAX() and INSERT; the unique index then
    rejects ours, so retry inside a savepoint and finally answer 409 instead of a 500.
    """
    from backend.models.group import LegalEntity
    document_type = inv.document_type or "service_invoice"
    entity = db.get(LegalEntity, inv.entity_id) if inv.entity_id else None
    prefix = _invoice_series_prefix(issue_date, document_type, entity)
    latest = db.scalar(select(func.max(Invoice.issue_date)).where(
        Invoice.invoice_no.like(f"{prefix}%"), Invoice.id != inv.id))
    if latest and issue_date < latest:
        raise HTTPException(400, f"开票日期 {issue_date:%d.%m.%Y} 早于该编号序列最近一张发票的日期 "
                                 f"{latest:%d.%m.%Y}；发票编号必须按开票日期连续")
    db.flush()  # persist every other pending change outside the savepoint
    for _ in range(INVOICE_NO_ATTEMPTS):
        try:
            with db.begin_nested():
                inv.invoice_no = _next_invoice_no(db, issue_date, document_type, entity)
                db.flush()
            return
        except IntegrityError:
            continue  # savepoint rolled back; inv is expired and reloads without the number
    raise HTTPException(409, "发票编号分配冲突（并发开票），请重试")


def _issue(db: Session, inv: Invoice, user: User, issue_date: date, customer: Optional[Customer]) -> None:
    _assign_invoice_no(db, inv, issue_date)
    inv.issue_date = issue_date
    days = (customer.payment_days if customer and customer.payment_days is not None
            else int(settings_store.get("invoice_payment_days") or 14))
    inv.due_date = issue_date + timedelta(days=days) if inv.kind == "invoice" and inv.document_type != "proforma" else None
    inv.status = "issued"
    inv.issued_by = user.display_name
    data = invoice_pdf(_company(db, inv.entity_id), inv, json.loads(inv.lines or "[]"), customer)
    inv.file_id = store_bytes(db, data, f"{inv.invoice_no}.pdf", PDF, user.display_name).id


def _invoice_tax_missing(inv: Invoice, customer: Customer) -> list[str]:
    treatment = getattr(inv, "tax_treatment", None) or ("reverse_charge" if inv.reverse_charge else "domestic_standard")
    miss = []
    supply_type = getattr(inv, "supply_type", "service") or "service"
    if treatment in {"intra_community_zero", "export_zero"} and supply_type != "goods":
        miss.append("欧盟/第三国零税率仅用于符合条件的货物交付；仓储、人力等服务应选择经财务核验的服务税务处理")
    if inv.document_type == "export_invoice" and not inv.delivery_country:
        miss.append("出口/交付国家")
    if treatment == "reverse_charge":
        if not customer.vat_id:
            miss.append("客户 USt-IdNr.")
        if not (inv.tax_explanation or "").strip():
            miss.append("§ 13b/反向征收说明")
    elif treatment == "intra_community_zero":
        customer_country = (customer.country or "").strip().upper()
        if customer_country == "EL":
            customer_country = "GR"
        if customer_country == "GERMANY":
            customer_country = "DE"
        if customer_country not in EU_MEMBER_COUNTRY_CODES or customer_country == "DE":
            miss.append("客户国家必须为德国以外的欧盟成员国")
        if not customer.vat_id:
            miss.append("客户 USt-IdNr.")
        if not (inv.tax_explanation or "").strip():
            miss.append("免税/反向征收依据说明")
    elif treatment == "export_zero":
        delivery_country = (inv.delivery_country or "").strip().upper()
        if delivery_country == "EL":
            delivery_country = "GR"
        if delivery_country == "GERMANY":
            delivery_country = "DE"
        if not delivery_country:
            if inv.document_type != "export_invoice":
                miss.append("出口/交付国家")
        elif delivery_country in EU_MEMBER_COUNTRY_CODES:
            miss.append("出口零税率的交付国家必须为欧盟以外国家（请核验特殊税区）")
        if not (inv.export_reference or "").strip():
            miss.append("出口/运输证据参考号")
        if not (inv.tax_explanation or "").strip():
            miss.append("出口免税依据说明")
    elif treatment in {"exempt", "no_vat"} and inv.document_type != "proforma":
        if not (inv.tax_explanation or "").strip():
            miss.append("免税/不征税原因")
    return miss


# F-M6: leasing wording on an invoice line (case-insensitive; 'ue' spellings too): Überlassung, Arbeitnehmerüberlassung,
# AÜG / AUEG (also A.Ü.G.), Personalgestellung; R3-M7: Leiharbeit, Zeitarbeit, Arbeitnehmer- / Personal- /
# Mitarbeiter- / Arbeitskräfteverleih, -leasing and -gestellung, and 「Gestellung / Verleih (von) … Personal / Arbeitskräften
# / Mitarbeitern / Helfern」. A bare 「Verleih」 or 「Gestellung」 (Staplerverleih, Kfz-Gestellung) is equipment, not people.
import re as _re   # noqa: E402 - kept next to its only use (this region of the file)

_AUEG_PEOPLE = r"(?:personal|arbeitskr(?:ä|ae)ft|mitarbeiter|arbeitnehmer|helfer)"
_AUEG_WORDING = _re.compile(
    r"(?:ü|ue)berlassung|\ba\.?(?:ü|ue)\.?g\b|leiharbeit|(?<!teil)(?<!voll)zeitarbeit"   # not Teilzeit- / Vollzeitarbeit
    rf"|{_AUEG_PEOPLE}\w{{0,3}}[\s-]?(?:gestellung|verleih|leasing)"
    rf"|\b(?:gestellung|verleih)\s+(?:(?:von|des|der|die|eines|einer)\s+)?(?:\S+\s+)?\S*{_AUEG_PEOPLE}",
    _re.IGNORECASE)


def _line_contract_problems(db: Session, inv: Invoice, lines: list[dict]) -> list[str]:
    """0.14 (G06 smallest cut; the draft per company is 5.1): every line that carries a work package must be work under a
    contract of the invoicing company (CustomerContract.entity_id == Invoice.entity_id) and of the invoiced customer.
    A Rental 579 (AÜG) line on a Yuan Bo invoice would be written proof of leasing without a permit. With group companies
    recorded, a line whose contract names no company cannot be checked and is refused too (billing may stop, never go
    wrong). Lines without a package (old price sources, hand-written lines) carry no contract; F-M6: on an invoice of a
    company without an AÜG permit such a line must not be worded as leasing (Überlassung / Arbeitnehmerüberlassung / AÜG /
    Personalgestellung; R3-M7 also Leiharbeit / Zeitarbeit / Personal- or Arbeitnehmerverleih / Personalleasing /
    Gestellung von Personal, see _AUEG_WORDING) either — that would still be a written AÜG invoice by a company without a
    permit."""
    from backend.models.domain import CustomerContract, WorkPackage
    from backend.models.group import LegalEntity
    from backend.services import group as G
    if inv.entity_id is None and not G.has_entities(db):
        return []
    entity = db.get(LegalEntity, inv.entity_id) if inv.entity_id else None
    issuer = entity.name if entity is not None else f"#{inv.entity_id}"
    has_permit = entity is not None and bool((entity.aueg_permit_no or "").strip())
    problems: list[str] = []
    for n, line in enumerate(lines, 1):
        package_id = line.get("work_package_id")
        if line.get("source") == "advance_deduction":
            continue
        if not package_id:
            text = str(line.get("description") or "")
            if not has_permit and _AUEG_WORDING.search(text):
                problems.append(f"第 {n} 行（{text[:40]}）写的是派遣（{_AUEG_WORDING.search(text).group(0)}），开票公司 {issuer} "
                                "没有派遣许可：派遣只能由有许可的公司（Rental 579）开票。是派遣的，删掉这一行、到 Rental 579 开；"
                                "不是派遣的，改成承揽 / 服务的写法（Werkleistung / Serviceleistung）")
            continue
        what = f"第 {n} 行（{(line.get('package_no') or line.get('description') or '')[:40]}）"
        package = db.get(WorkPackage, package_id)
        contract = db.get(CustomerContract, package.customer_contract_id) if package is not None else None
        if contract is None:
            problems.append(f"{what}的工作包或合同已不存在，核对不了签约公司")
            continue
        if contract.customer_id != inv.customer_id:
            problems.append(f"{what}属于另一个客户的合同 {contract.contract_no}")
            continue
        if contract.entity_id is None:
            problems.append(f"{what}的合同 {contract.contract_no} 没有登记签约公司（在「客户合同与工作包」里补上）")
        elif contract.entity_id != inv.entity_id:
            signer = db.get(LegalEntity, contract.entity_id)
            problems.append(f"{what}是 {signer.name if signer is not None else f'#{contract.entity_id}'} 的合同 "
                            f"{contract.contract_no}，不是开票公司 {issuer} 的")
    return problems


@router.post("/invoices/{iid}/issue")
def issue_invoice(iid: int, issue_date: Optional[date] = Body(None, embed=True), user: User = Depends(get_current_user),
                  db: Session = Depends(get_db)):
    """正式账单分配 RE 编号；形式发票单独分配 PF 编号，签发后锁定并存档 PDF。"""
    _need(user, FIN_ROLES)
    inv = _get_inv_for_update(db, iid)
    if inv.status != "draft":
        raise HTTPException(400, "账单已开具")
    if inv.kind != "invoice":
        raise HTTPException(400, "只有客户账单或形式发票草稿可以签发")
    lines = json.loads(inv.lines or "[]")
    c = db.get(Customer, inv.customer_id)
    _sync_invoice_tax(inv, c)
    # the issuing company first: a final invoice deducts only that company's own advance invoices
    from backend.services import group as G
    if inv.entity_id is None and G.has_entities(db):
        inv.entity_id = G.default_entity_for_customer(db, inv.customer_id)
        if inv.entity_id is None:
            raise HTTPException(400, "请先选择开票公司（集团里有多家公司，每家有自己的发票编号序列和抬头）")
    _totals(inv, _apply_advance_deductions(db, inv, lines))
    lines = json.loads(inv.lines or "[]")
    if not lines or not inv.net:
        raise HTTPException(400, "账单没有金额，无法开具")
    if inv.net < 0:
        raise HTTPException(400, "预付款扣除后金额为负，请核对预付款发票或改开贷项凭证")
    if any(float(l.get("qty") or 0) <= 0 and l.get("source") != "advance_deduction" for l in lines):
        raise HTTPException(400, "每条账单明细的数量都必须大于 0")
    if any(not l.get("unit_price") for l in lines):
        raise HTTPException(400, "有明细行单价为 0，请补充单价或删除该行")
    if (contract_problems := _line_contract_problems(db, inv, lines)):   # 0.14: contract company = invoicing company
        raise HTTPException(409, "开票被拒：发票上每一行的合同签约公司都必须是开票公司，同一客户的不同公司要分开开票。"
                                 + "；".join(contract_problems) + "。请把这些行删掉、另开这家公司的发票，或改开票公司")
    miss = _company_missing(_company(db, inv.entity_id))
    if miss:
        where = "集团 › 公司" if inv.entity_id else "系统设置 → 公司/财务"
        raise HTTPException(400, f"发票必备信息缺失（{where}）：{'、'.join(miss)}")
    if not (c and c.address):
        raise HTTPException(400, "客户地址缺失（§ 14 UStG 要求完整地址）")
    tax_missing = [] if inv.document_type == "proforma" else _invoice_tax_missing(inv, c)
    if tax_missing:
        raise HTTPException(400, f"所选税务处理还缺少资料：{'、'.join(tax_missing)}；出口/跨境税务请由财务或税务师核验")
    inv.customer_name, inv.customer_address, inv.customer_vat_id = c.name, c.address, c.vat_id
    _issue(db, inv, user, issue_date or business_date(), c)
    db.commit()
    return _inv_dict(inv)


def _storno_lines(original_lines: list[dict]) -> list[dict]:
    """Return exact negative copies of each original line for a full invoice reversal."""
    reversed_lines = []
    for line in original_lines:
        qty = abs(float(line.get("qty") or 0))
        unit_price = float(line.get("unit_price") or 0)
        # a final invoice's advance deduction (qty -1) is reversed to +1: the storno nets exactly the original amount
        sign = 1 if line.get("source") == "advance_deduction" else -1
        kept = {k: v for k, v in line.items() if k != "warning"}  # the original's internal hint is not the storno's
        reversed_lines.append({**kept, "qty": sign * qty, "amount": _r(sign * qty * unit_price)})
    return reversed_lines


def _storno_invoice_values(inv: Invoice, reason: str, created_by: str) -> dict:
    """Copy the original invoice's legal/tax context into its immutable correction document."""
    issue_text = inv.issue_date.strftime("%d.%m.%Y") if inv.issue_date else "unbekannt"
    return {
        "kind": "storno",
        "cancels_id": inv.id,
        # the issuer of the original: its number series, letterhead and Buchungsstapel (§ 14 Abs. 4 UStG, § 31 Abs. 5 UStDV)
        "entity_id": getattr(inv, "entity_id", None),
        "customer_id": inv.customer_id,
        "customer_name": inv.customer_name,
        "customer_address": inv.customer_address,
        "customer_vat_id": inv.customer_vat_id,
        "document_type": getattr(inv, "document_type", None) or "service_invoice",
        "supply_type": getattr(inv, "supply_type", None) or "service",
        "tax_treatment": getattr(inv, "tax_treatment", None) or "domestic_standard",
        "tax_explanation": getattr(inv, "tax_explanation", None),
        "delivery_country": getattr(inv, "delivery_country", None),
        "export_reference": getattr(inv, "export_reference", None),
        "purchase_order": getattr(inv, "purchase_order", None),
        "service_date": getattr(inv, "service_date", None),
        "period_from": inv.period_from,
        "period_to": inv.period_to,
        "vat_rate": inv.vat_rate,
        "reverse_charge": inv.reverse_charge,
        "notes": f"Storno zur Rechnung {inv.invoice_no} vom {issue_text}. Grund: {reason.strip()}",
        "created_by": created_by,
    }


def _invoice_payment_values(inv: Invoice, amount: Optional[float]) -> tuple[float, str]:
    """Apply a payment without losing prior partial receipts or allowing overpayment."""
    gross = _r(inv.gross)
    paid_before = _r(inv.paid_amount or 0)
    remaining = _r(gross - paid_before)
    if remaining <= 0:
        raise HTTPException(400, "该账单没有未收余额")
    if amount is None:
        received = remaining
    else:
        try:
            raw_amount = float(amount)
        except (TypeError, ValueError):
            raise HTTPException(400, "收款金额必须为正数")
        if not math.isfinite(raw_amount) or raw_amount <= 0:
            raise HTTPException(400, "收款金额必须为正数")
        if raw_amount > remaining + 0.009:
            raise HTTPException(400, f"收款金额超过未收余额 {remaining:.2f} EUR")
        received = _r(raw_amount)
        if received <= 0:
            raise HTTPException(400, "收款金额小于最小货币单位")
    if received > remaining + 0.009:
        raise HTTPException(400, f"收款金额超过未收余额 {remaining:.2f} EUR")
    total_paid = min(gross, _r(paid_before + received))
    return total_paid, ("paid" if total_paid + 0.009 >= gross else "issued")


def _customer_refund_remaining(inv: Invoice, already_refunded: float) -> float:
    """Refund capacity is limited to receipts already recorded for a cancelled invoice."""
    if inv.kind != "invoice" or inv.document_type == "proforma" or inv.status != "cancelled":
        raise HTTPException(400, "客户退款凭证必须关联已作废的正式客户账单")
    paid = _r(inv.paid_amount or 0)
    if paid <= 0:
        raise HTTPException(400, "该账单没有已登记收款，可退款金额为 0")
    return max(0.0, _r(paid - _r(already_refunded or 0)))


def _validate_customer_refund(inv: Invoice, already_refunded: float, amount: float) -> float:
    remaining = _customer_refund_remaining(inv, already_refunded)
    try:
        raw_amount = float(amount)
    except (TypeError, ValueError):
        raise HTTPException(400, "退款金额必须为正数")
    if not math.isfinite(raw_amount) or raw_amount <= 0:
        raise HTTPException(400, "退款金额必须为正数")
    if raw_amount > remaining + 0.009:
        raise HTTPException(400, f"退款金额超过剩余可退金额 {remaining:.2f} EUR")
    refund = _r(raw_amount)
    if refund <= 0:
        raise HTTPException(400, "退款金额小于最小货币单位")
    if refund > remaining + 0.009:
        raise HTTPException(400, f"退款金额超过剩余可退金额 {remaining:.2f} EUR")
    return refund


@router.post("/invoices/{iid}/cancel")
def cancel_invoice(iid: int, reason: str = Body(..., embed=True, min_length=2), user: User = Depends(get_current_user),
                   db: Session = Depends(get_db)):
    """作废：生成红字发票（Stornorechnung，金额取负、引用原发票号），原发票标记为已作废。"""
    _need(user, FIN_ROLES)
    inv = _get_inv_for_update(db, iid)
    if inv.document_type == "proforma":
        if inv.status != "issued":
            raise HTTPException(400, "只有已签发的形式发票可以撤销")
        inv.status = "cancelled"
        db.commit()
        return {"cancelled": inv.invoice_no, "storno": None}
    if inv.kind != "invoice" or inv.status not in ("issued", "paid"):
        raise HTTPException(400, "只有已开具的账单可以作废")
    lines = _storno_lines(json.loads(inv.lines or "[]"))
    st = Invoice(**_storno_invoice_values(inv, reason, user.display_name))
    _totals(st, lines)
    db.add(st)
    db.flush()
    _issue(db, st, user, business_date(), db.get(Customer, inv.customer_id))
    inv.status = "cancelled"
    db.commit()
    return {"cancelled": inv.invoice_no, "storno": _inv_dict(st)}


@router.post("/invoices/{iid}/paid")
def mark_paid(iid: int, paid_at: date = Body(..., embed=True), amount: Optional[float] = Body(None, embed=True),
              user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _need(user, FIN_ROLES)
    inv = _get_inv_for_update(db, iid)
    if inv.status != "issued" or inv.kind != "invoice" or inv.document_type == "proforma":
        raise HTTPException(400, "只有正式已开具账单可以登记收款")
    inv.paid_amount, inv.status = _invoice_payment_values(inv, amount)
    inv.paid_at = paid_at
    db.commit()
    return _inv_dict(inv)


@router.get("/invoices/{iid}/pdf")
def invoice_file(iid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _need(user, CUSTOMER_READ)
    inv = _get_inv(db, iid)
    if inv.file_id:
        return _pdf_response(db.get(FileBlob, inv.file_id).data, f"{inv.invoice_no}.pdf")
    data = invoice_pdf(_company(db, inv.entity_id), inv, json.loads(inv.lines or "[]"), db.get(Customer, inv.customer_id))
    return _pdf_response(data, f"Rechnung_Entwurf_{inv.id}.pdf")


@router.get("/invoices/{iid}/xrechnung")
def invoice_xrechnung(iid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _need(user, CUSTOMER_READ)
    inv = _get_inv(db, iid)
    if not inv.invoice_no:
        raise HTTPException(400, "请先开具账单")
    if inv.document_type == "proforma":
        raise HTTPException(400, "形式发票不能导出为 XRechnung 正式电子发票")
    if inv.tax_treatment not in {"domestic_standard", "domestic_reduced", "reverse_charge"}:
        raise HTTPException(400, "当前 XRechnung 模板尚未映射此跨境/免税 VAT 类别；请导出 PDF 并由税务师确认后处理")
    c = db.get(Customer, inv.customer_id)
    miss = xrechnung_missing(_company(db, inv.entity_id), inv, c)
    if miss:
        raise HTTPException(400, f"XRechnung 缺少必填信息：{'、'.join(miss)}")
    orig = db.get(Invoice, inv.cancels_id).invoice_no if inv.cancels_id else None
    return _file(xrechnung_xml(_company(db, inv.entity_id), inv, json.loads(inv.lines or "[]"), c, orig), f"{inv.invoice_no}_xrechnung.xml",
                 "application/xml")



# ═════════════════════════════════════════════════════════════════════
#  收据、费用与佣金凭证（独立于客户应收发票）
# ═════════════════════════════════════════════════════════════════════
FINANCE_DOC_TYPES = {
    "cash_receipt": "Quittung / 现金收据",
    "customer_refund": "Kundenrückzahlung / 客户退款凭证",
    "supplier_invoice": "Eingangsrechnung / 供应商进项账单",
    "expense_voucher": "Ausgabenbeleg / 开支凭证",
    "reimbursement_voucher": "Auslagenerstattung / 报销凭证",
    "commission_invoice": "Provisionsbeleg / 佣金账单",
    "commission_statement": "Provisionsabrechnung / 佣金结算",
}
FINANCE_DOC_PREFIXES = {
    "cash_receipt": "CR", "customer_refund": "RF", "supplier_invoice": "AP", "expense_voucher": "EX",
    "reimbursement_voucher": "RB", "commission_invoice": "CM", "commission_statement": "CS",
}
FINANCE_DOC_PAYABLE = {"supplier_invoice", "expense_voucher", "reimbursement_voucher",
                       "commission_invoice", "commission_statement", "customer_refund"}


class FinanceDocumentIn(BaseModel):
    doc_type: str
    entity_id: Optional[int] = None
    direction: str = "payable"
    party_name: str = Field(..., min_length=2, max_length=150)
    party_address: Optional[str] = Field(None, max_length=500)
    party_country: str = Field("DE", min_length=2, max_length=2)
    party_vat_id: Optional[str] = Field(None, max_length=30)
    party_email: Optional[str] = Field(None, max_length=120)
    employee_id: Optional[int] = None
    related_invoice_id: Optional[int] = None
    corrects_document_id: Optional[int] = None   # 更正凭证: the recorded voucher this one corrects
    source_doc_no: Optional[str] = Field(None, max_length=100)
    document_date: date
    service_from: Optional[date] = None
    service_to: Optional[date] = None
    due_date: Optional[date] = None
    category: Optional[str] = Field(None, max_length=80)
    payment_method: Optional[str] = Field(None, max_length=30)
    tax_treatment: str = Field("standard", max_length=30)
    lines: list[dict] = Field(default_factory=list)
    notes: Optional[str] = Field(None, max_length=2000)
    proof_explanation: Optional[str] = Field(None, max_length=1000)


def _corrected_document(db: Session, doc_id: Optional[int], self_id: Optional[int] = None,
                        correction: Optional[FinanceDocument] = None) -> Optional[FinanceDocument]:
    """The voucher a correction voucher (更正凭证) corrects: a recorded one (recorded vouchers are locked; a draft is just edited).
    With `correction` (the voucher being recorded): it is the same document as the original, so it must be in the original's
    company with the original's party and original number — the duplicate-invoice check lets it through for that reason."""
    if doc_id is None:
        return None
    target = db.get(FinanceDocument, doc_id)
    if target is None:
        raise HTTPException(404, "要更正的凭证不存在")
    if target.id == self_id or target.status not in {"recorded", "paid"}:
        raise HTTPException(400, "更正凭证只能关联另一张已登记的凭证（草稿请直接修改）")
    if correction is not None:
        target_no = target.document_no or "#%d" % target.id
        if correction.entity_id != target.entity_id:
            from backend.models.group import LegalEntity
            entity = db.get(LegalEntity, target.entity_id) if target.entity_id else None
            where = f"「{entity.short_name or entity.name}」" if entity else "“未指定公司”"
            raise HTTPException(409, f"更正凭证必须和原凭证 {target_no} 记在同一家公司：{where}。同一张发票记进两家公司的账，会重复付款、"
                                     f"在两家公司重复抵扣进项税。请把上面「公司」改回{where}，点「保存草稿」后再登记")
        party = lambda d: (d.party_name or "").strip().casefold()  # noqa: E731  (as the duplicate-invoice check compares them)
        if party(correction) != party(target) or (correction.source_doc_no or "").strip() != (target.source_doc_no or "").strip():
            raise HTTPException(409, f"更正凭证必须保留原凭证 {target_no} 的对方「{target.party_name}」和原始发票号"
                                     f"「{(target.source_doc_no or '').strip() or '无'}」。另一张发票请新建普通凭证，不要关联 {target_no}")
    return target


def _finance_doc_entity(db: Session, entity_id: Optional[int]):
    """The group company a voucher is booked for (its DATEV Buchungsstapel): must be an active company; None = not chosen."""
    if entity_id is None:
        return None
    from backend.models.group import LegalEntity
    entity = db.get(LegalEntity, entity_id)
    if entity is None or entity.status != "active":
        raise HTTPException(404, "所选公司不存在或已停用")
    return entity


def _finance_doc_lines(raw_lines: list[dict]) -> tuple[list[dict], float, float, float]:
    if len(raw_lines) > 100:
        raise HTTPException(400, "每张凭证最多 100 行")
    lines, net, tax = [], 0.0, 0.0
    for row in raw_lines:
        description = str(row.get("description") or "").strip()[:300]
        if not description:
            continue
        try:
            qty = float(row.get("qty") or 0)
            unit_price = float(row.get("unit_price") or 0)
            vat_rate = float(row.get("vat_rate") or 0)
        except (TypeError, ValueError):
            raise HTTPException(400, "数量、单价和税率必须为数字")
        if (not all(math.isfinite(value) for value in (qty, unit_price, vat_rate)) or
                qty < 0 or unit_price < 0 or vat_rate < 0 or vat_rate > 27):
            raise HTTPException(400, "数量、单价或 VAT 税率超出允许范围")
        exact = Decimal(str(qty)) * Decimal(str(unit_price))   # exact product, half up to cents (not the float product)
        raw_amount = float(exact)
        if not math.isfinite(raw_amount) or raw_amount > 1_000_000_000_000:
            raise HTTPException(400, "明细金额超出可处理范围")
        amount = float(exact.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
        vat = _r(amount * vat_rate / 100)
        lines.append({"description": description, "qty": round(qty, 4),
                      "unit": str(row.get("unit") or "")[:20], "unit_price": round(unit_price, 4),
                      "vat_rate": round(vat_rate, 2), "amount": amount, "vat": vat})
        net += amount
        tax += vat
    if not math.isfinite(net) or not math.isfinite(tax) or net > 1_000_000_000_000 or tax > 1_000_000_000_000:
        raise HTTPException(400, "凭证金额超出可处理范围")
    net, tax = _r(net), _r(tax)
    return lines, net, tax, _r(net + tax)


def _finance_doc_dict(item: FinanceDocument, db: Session) -> dict:
    result = {col.name: getattr(item, col.name) for col in FinanceDocument.__table__.columns}
    try:
        result["lines"] = json.loads(item.lines or "[]")
        ids = json.loads(item.attachment_ids or "[]")
    except (TypeError, json.JSONDecodeError):
        result["lines"], ids = [], []
    result["attachments"] = []
    for file_id in ids:
        blob = db.get(FileBlob, file_id)
        if blob:
            result["attachments"].append({"id": blob.id, "filename": blob.filename, "size": blob.size})
    result["doc_type_label"] = FINANCE_DOC_TYPES.get(item.doc_type, "Finanzbeleg")
    corrected = db.get(FinanceDocument, item.corrects_document_id) if item.corrects_document_id else None
    result["corrects_document_no"] = (corrected.document_no or f"#{corrected.id}") if corrected else None
    return result


def _recorded_customer_refunds(db: Session, invoice_id: int) -> float:
    total = db.scalar(select(func.coalesce(func.sum(FinanceDocument.gross), 0)).where(
        FinanceDocument.doc_type == "customer_refund",
        FinanceDocument.related_invoice_id == invoice_id,
        FinanceDocument.status.in_(("recorded", "paid")),
    ))
    return _r(total or 0)


def _customer_refund_invoice(db: Session, invoice_id: Optional[int]) -> Invoice:
    if not invoice_id:
        raise HTTPException(400, "客户退款凭证必须关联已作废的正式客户账单")
    invoice = db.get(Invoice, invoice_id)
    if invoice is None:
        raise HTTPException(404, "关联客户账单不存在")
    if _customer_refund_remaining(invoice, _recorded_customer_refunds(db, invoice.id)) <= 0:
        raise HTTPException(400, "该账单没有剩余可退金额")
    return invoice


def _refund_party_values(db: Session, invoice: Invoice) -> dict:
    customer = db.get(Customer, invoice.customer_id)
    return {
        "party_name": invoice.customer_name,
        "party_address": invoice.customer_address,
        "party_country": (customer.country if customer else "DE") or "DE",
        "party_vat_id": invoice.customer_vat_id,
        "party_email": customer.email if customer else None,
        "related_invoice_id": invoice.id,
        "source_doc_no": invoice.invoice_no,
        "direction": "payable",
        "tax_treatment": "no_vat",
    }


@router.get("/employee-options")
def finance_employee_options(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _need(user, FIN_ROLES)
    return [{"id": e.id, "emp_no": e.emp_no, "name": e.name}
            for e in db.scalars(select(Employee).where(Employee.status == "active").order_by(Employee.name)).all()]


@router.get("/documents")
def list_finance_documents(doc_type: Optional[str] = None, status: Optional[str] = None,
                           date_from: Optional[date] = None, date_to: Optional[date] = None,
                           user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _need(user, FIN_ROLES)
    stmt = select(FinanceDocument).order_by(FinanceDocument.document_date.desc(),
                                            FinanceDocument.id.desc()).limit(1000)
    if doc_type:
        stmt = stmt.where(FinanceDocument.doc_type == doc_type)
    if status:
        stmt = stmt.where(FinanceDocument.status == status)
    if date_from:
        stmt = stmt.where(FinanceDocument.document_date >= date_from)
    if date_to:
        stmt = stmt.where(FinanceDocument.document_date <= date_to)
    return [_finance_doc_dict(item, db) for item in db.scalars(stmt).all()]


@router.get("/documents/export.csv")
def export_finance_documents(doc_type: Optional[str] = None, status: Optional[str] = None,
                             date_from: Optional[date] = None, date_to: Optional[date] = None,
                             user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _need(user, FIN_ROLES)
    stmt = select(FinanceDocument).order_by(FinanceDocument.document_date, FinanceDocument.document_no)
    if doc_type:
        stmt = stmt.where(FinanceDocument.doc_type == doc_type)
    if status:
        stmt = stmt.where(FinanceDocument.status == status)
    if date_from:
        stmt = stmt.where(FinanceDocument.document_date >= date_from)
    if date_to:
        stmt = stmt.where(FinanceDocument.document_date <= date_to)
    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf, delimiter=";")
    writer.writerow(["Beleg-Nr.", "Belegtyp", "Status", "Belegdatum", "Partner", "Fremdbeleg-Nr.",
                     "Kategorie", "Netto", "USt/Vorsteuer", "Brutto", "Steuerbehandlung", "Zahlungsart", "Fällig am"])
    for item in db.scalars(stmt).all():
        writer.writerow([item.document_no or "", FINANCE_DOC_TYPES.get(item.doc_type, item.doc_type), item.status,
                         item.document_date.isoformat(), item.party_name, item.source_doc_no or "", item.category or "",
                         f"{item.net:.2f}".replace(".", ","), f"{item.vat:.2f}".replace(".", ","),
                         f"{item.gross:.2f}".replace(".", ","), item.tax_treatment, item.payment_method or "",
                         item.due_date.isoformat() if item.due_date else ""])
    return _file(buf.getvalue().encode("utf-8"), "Finanzbelege.csv", "text/csv; charset=utf-8")


@router.post("/documents", status_code=201)
def create_finance_document(body: FinanceDocumentIn, user: User = Depends(get_current_user),
                            db: Session = Depends(get_db)):
    _need(user, FIN_ROLES)
    if body.doc_type not in FINANCE_DOC_TYPES:
        raise HTTPException(400, "不支持的财务凭证模板")
    if body.direction not in {"payable", "receivable", "internal"}:
        raise HTTPException(400, "收支方向无效")
    if body.doc_type == "cash_receipt":
        direction = "receivable"
    elif body.doc_type == "customer_refund":
        direction = "payable"
    else:
        direction = body.direction if body.doc_type == "commission_statement" else "payable"
    if body.employee_id and db.get(Employee, body.employee_id) is None:
        raise HTTPException(404, "员工不存在")
    if body.doc_type == "reimbursement_voucher" and not body.employee_id:
        raise HTTPException(400, "报销凭证必须关联员工")
    if body.related_invoice_id and db.get(Invoice, body.related_invoice_id) is None:
        raise HTTPException(404, "关联客户账单不存在")
    _finance_doc_entity(db, body.entity_id)
    _corrected_document(db, body.corrects_document_id)
    refund_invoice = _customer_refund_invoice(db, body.related_invoice_id) if body.doc_type == "customer_refund" else None
    lines, net, vat, gross = _finance_doc_lines(body.lines)
    if refund_invoice and vat > 0:
        raise HTTPException(400, "退款凭证只记录退款现金流；VAT 冲正由关联红字发票处理")
    refund_party = _refund_party_values(db, refund_invoice) if refund_invoice else {}
    item = FinanceDocument(
        entity_id=body.entity_id, doc_type=body.doc_type, direction=direction, party_name=(refund_party.get("party_name") or body.party_name).strip(),
        party_address=refund_party.get("party_address", body.party_address),
        party_country=refund_party.get("party_country", body.party_country.upper()),
        party_vat_id=refund_party.get("party_vat_id", body.party_vat_id),
        party_email=refund_party.get("party_email", body.party_email),
        employee_id=body.employee_id, related_invoice_id=body.related_invoice_id, corrects_document_id=body.corrects_document_id,
        source_doc_no=refund_party.get("source_doc_no", body.source_doc_no), document_date=body.document_date,
        service_from=body.service_from, service_to=body.service_to, due_date=body.due_date,
        category=(body.category or "客户退款") if refund_invoice else body.category,
        payment_method=body.payment_method, tax_treatment=refund_party.get("tax_treatment", body.tax_treatment),
        lines=json.dumps(lines, ensure_ascii=False), net=net, vat=vat, gross=gross,
        notes=body.notes, proof_explanation=body.proof_explanation,
        attachment_ids="[]", status="draft", created_by=user.display_name,
    )
    db.add(item)
    db.commit()
    return _finance_doc_dict(item, db)


@router.get("/documents/{doc_id}")
def get_finance_document(doc_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _need(user, FIN_ROLES)
    item = db.get(FinanceDocument, doc_id)
    if item is None:
        raise HTTPException(404, "财务凭证不存在")
    return _finance_doc_dict(item, db)


@router.put("/documents/{doc_id}")
def update_finance_document(doc_id: int, body: FinanceDocumentIn, user: User = Depends(get_current_user),
                            db: Session = Depends(get_db)):
    _need(user, FIN_ROLES)
    item = db.get(FinanceDocument, doc_id)
    if item is None:
        raise HTTPException(404, "财务凭证不存在")
    # entity_id left out of the body (older callers) keeps the company; sent = the company chosen in the form
    entity_change = "entity_id" in body.model_fields_set and body.entity_id != item.entity_id
    if item.status != "draft":
        if entity_change:  # its document number and DATEV booking already belong to this company
            raise HTTPException(409, "已入账的票据不能改公司")
        raise HTTPException(400, "已登记的凭证不能修改，请按更正流程处理")
    new_entity = _finance_doc_entity(db, body.entity_id) if entity_change else None
    if body.doc_type not in FINANCE_DOC_TYPES:
        raise HTTPException(400, "不支持的财务凭证模板")
    if body.doc_type == "reimbursement_voucher" and not body.employee_id:
        raise HTTPException(400, "报销凭证必须关联员工")
    if body.employee_id and db.get(Employee, body.employee_id) is None:
        raise HTTPException(404, "员工不存在")
    if body.related_invoice_id and db.get(Invoice, body.related_invoice_id) is None:
        raise HTTPException(404, "关联客户账单不存在")
    relink = "corrects_document_id" in body.model_fields_set   # left out (older callers) keeps the link
    if relink:
        _corrected_document(db, body.corrects_document_id, item.id)
    refund_invoice = _customer_refund_invoice(db, body.related_invoice_id) if body.doc_type == "customer_refund" else None
    lines, net, vat, gross = _finance_doc_lines(body.lines)
    if refund_invoice and vat > 0:
        raise HTTPException(400, "退款凭证只记录退款现金流；VAT 冲正由关联红字发票处理")
    item.doc_type = body.doc_type
    item.direction = "receivable" if body.doc_type == "cash_receipt" else (
        "payable" if body.doc_type == "customer_refund" else
        body.direction if body.doc_type == "commission_statement" else "payable")
    for key in ("party_name", "party_address", "party_vat_id", "party_email", "employee_id",
                "related_invoice_id", "source_doc_no", "document_date", "service_from", "service_to",
                "due_date", "category", "payment_method", "tax_treatment", "notes", "proof_explanation"):
        setattr(item, key, getattr(body, key))
    item.party_country = body.party_country.upper()
    if relink:
        item.corrects_document_id = body.corrects_document_id
    if refund_invoice:
        for key, value in _refund_party_values(db, refund_invoice).items():
            setattr(item, key, value)
        item.category = body.category or "客户退款"
    item.lines, item.net, item.vat, item.gross = json.dumps(lines, ensure_ascii=False), net, vat, gross
    if entity_change:
        from backend.models.group import LegalEntity
        old = db.get(LegalEntity, item.entity_id) if item.entity_id else None
        name = lambda e: (e.short_name or e.name) if e else "未指定"  # noqa: E731
        db.add(AuditLog(username=user.username, user_display=user.display_name, action="finance_document_entity_changed",
                        target_table="finance_documents", target_id=str(item.id),
                        detail=f"草稿 #{item.id} {item.party_name}：公司 {name(old)} → {name(new_entity)}"[:500]))
        item.entity_id = new_entity.id if new_entity else None
    db.commit()
    return _finance_doc_dict(item, db)


@router.post("/documents/{doc_id}/attachments", status_code=201)
async def upload_finance_document_attachment(doc_id: int, file: UploadFile = File(...),
                                             user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _need(user, FIN_ROLES)
    item = db.get(FinanceDocument, doc_id)
    if item is None:
        raise HTTPException(404, "财务凭证不存在")
    if item.status != "draft":
        raise HTTPException(400, "已登记凭证不能替换附件")
    blob = await store_upload(db, file, user.display_name)
    try:
        ids = json.loads(item.attachment_ids or "[]")
    except (TypeError, json.JSONDecodeError):
        ids = []
    if len(ids) >= 10:
        raise HTTPException(400, "每张凭证最多 10 个附件")
    ids.append(blob.id)
    item.attachment_ids = json.dumps(ids)
    db.commit()
    return _finance_doc_dict(item, db)


@router.get("/documents/{doc_id}/attachments/{file_id}")
def finance_document_attachment(doc_id: int, file_id: int, user: User = Depends(get_current_user),
                                db: Session = Depends(get_db)):
    _need(user, FIN_ROLES)
    item = db.get(FinanceDocument, doc_id)
    if item is None:
        raise HTTPException(404, "财务凭证不存在")
    try:
        ids = json.loads(item.attachment_ids or "[]")
    except (TypeError, json.JSONDecodeError):
        ids = []
    if file_id not in ids:
        raise HTTPException(404, "附件不存在")
    blob = db.get(FileBlob, file_id)
    if blob is None:
        raise HTTPException(404, "附件不存在")
    return file_response(blob, inline=True)


def _cash_box_choice(db: Session, cash_box_id: Optional[int]) -> Optional[int]:
    """Cash moves through a cash box once the company keeps one: refuse a cash payment that names none."""
    from backend.models.cash import CashBox
    if cash_box_id:
        return cash_box_id
    if db.scalar(select(CashBox.id).where(CashBox.status == "active").limit(1)):
        raise HTTPException(400, "现金收付请选择现金箱（会自动记进现金账）")
    return None


@router.post("/documents/{doc_id}/record")
def record_finance_document(doc_id: int, cash_box_id: Optional[int] = Body(None, embed=True),
                            user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _need(user, FIN_ROLES)
    item = db.get(FinanceDocument, doc_id)
    if item is None:
        raise HTTPException(404, "财务凭证不存在")
    if item.status != "draft":
        raise HTTPException(400, "凭证已经登记")
    lines = json.loads(item.lines or "[]")
    if not lines or item.gross <= 0:
        raise HTTPException(400, "凭证必须至少有一条金额大于零的明细")
    if item.doc_type in {"cash_receipt", "supplier_invoice", "commission_invoice"} and not (item.party_name or "").strip():
        raise HTTPException(400, "收据、进项发票和佣金账单必须填写对方名称")
    if item.doc_type == "cash_receipt":  # the letterhead check follows below, once the receipt's company is settled
        if item.payment_method not in {"bank_transfer", "cash", "card", "other"}:
            raise HTTPException(400, "登记现金收据前请选择收款方式")
    if item.doc_type in {"supplier_invoice", "commission_invoice"} and not (item.source_doc_no or "").strip():
        raise HTTPException(400, "进项/佣金账单需要录入对方原始发票号")
    incoming = {"supplier_invoice", "commission_invoice"}
    corrected = _corrected_document(db, item.corrects_document_id, item.id, item) if item.corrects_document_id else None
    if item.doc_type in incoming and not (corrected is not None and corrected.doc_type in incoming):
        # the same incoming invoice recorded twice is paid twice and its input VAT deducted twice. A correction voucher (更正凭证)
        # of a recorded incoming invoice is that invoice (same company, supplier and number: _corrected_document), not another
        # recording of it: it is not checked, also when the invoice was recorded twice before this check existed
        party = (item.party_name or "").strip().casefold()
        dup = next((d for d in db.scalars(select(FinanceDocument).where(
            FinanceDocument.id != item.id, FinanceDocument.doc_type.in_(sorted(incoming)),
            FinanceDocument.status.not_in(["draft", "cancelled"]),
            func.trim(FinanceDocument.source_doc_no) == item.source_doc_no.strip()).order_by(FinanceDocument.id)).all()
            if (d.party_name or "").strip().casefold() == party), None)
        if dup is not None:
            dup_no = dup.document_no or '#%d' % dup.id
            raise HTTPException(409, f"「{dup.party_name}」的原始发票号 {dup.source_doc_no.strip()} 已经登记过：凭证 {dup_no}"
                                     f"（{dup.document_date:%d.%m.%Y}，{float(dup.gross or 0):.2f} EUR）。同一张发票不能登记两次（会重复付款、"
                                     f"重复抵扣进项税）。要更正那张凭证（如补记漏掉的金额），请打开凭证 {dup_no}，点「新建更正凭证」：更正凭证"
                                     "关联原凭证，保留原始发票号，登记时不会被拦下；这张草稿不用了可以不登记。确实是另一张发票请核对原始发票号")
    if item.doc_type == "reimbursement_voucher" and not item.employee_id:
        raise HTTPException(400, "报销凭证必须关联员工")
    if item.doc_type in {"expense_voucher", "reimbursement_voucher"}:
        if not json.loads(item.attachment_ids or "[]") and not (item.proof_explanation or "").strip():
            raise HTTPException(400, "请上传收据/发票，或填写无原始凭证的说明")
    linked_invoice = None
    if item.doc_type == "cash_receipt" and item.related_invoice_id:
        linked_invoice = db.scalar(select(Invoice).where(Invoice.id == item.related_invoice_id).with_for_update())
        if (linked_invoice is None or linked_invoice.kind != "invoice" or
                linked_invoice.status not in {"issued", "paid"} or linked_invoice.document_type == "proforma"):
            raise HTTPException(400, "收据只能关联已正式开具的客户账单")
        remaining = _r(linked_invoice.gross - float(linked_invoice.paid_amount or 0))
        if item.gross > remaining + 0.009:
            raise HTTPException(400, f"收款金额超过未收余额 {remaining:.2f} EUR")
    refund_invoice = None
    if item.doc_type == "customer_refund":
        if item.tax_treatment != "no_vat" or item.vat > 0.009 or any(float(line.get("vat_rate") or 0) != 0 for line in lines):
            raise HTTPException(400, "退款凭证只记录退款现金流；VAT 冲正由关联红字发票处理")
        if item.payment_method not in {"bank_transfer", "cash", "card", "other"}:
            raise HTTPException(400, "客户退款凭证必须选择退款付款方式")
        if not item.related_invoice_id:
            raise HTTPException(400, "客户退款凭证必须关联已作废的正式客户账单")
        refund_invoice = db.scalar(select(Invoice).where(Invoice.id == item.related_invoice_id).with_for_update())
        if refund_invoice is None:
            raise HTTPException(404, "关联客户账单不存在")
        _validate_customer_refund(refund_invoice, _recorded_customer_refunds(db, refund_invoice.id), item.gross)
    # a receipt / refund belongs to the company that issued the invoice it settles: the customer's debtor account, the
    # letterhead and the Buchungsstapel are that company's (§ 238 Abs. 1 HGB, § 146 Abs. 1 AO)
    settled = linked_invoice or refund_invoice
    if settled is not None and settled.entity_id is not None and item.entity_id != settled.entity_id:
        from backend.models.group import LegalEntity
        issuer = db.get(LegalEntity, settled.entity_id)
        issuer_name = (issuer.short_name or issuer.name) if issuer else f"#{settled.entity_id}"
        kind = "收据" if item.doc_type == "cash_receipt" else "退款凭证"
        if item.entity_id is not None:
            raise HTTPException(400, f"这张{kind}对应的账单 {settled.invoice_no} 是「{issuer_name}」开的，{kind}也必须记在「{issuer_name}」"
                                     f"（客户账户和 DATEV 都在这家公司）。请在上面「公司」里改成「{issuer_name}」，点「保存草稿」后再登记")
        item.entity_id = settled.entity_id  # draft without a company: the invoice's issuer
    if item.doc_type == "cash_receipt":
        missing_company = _company_missing(_company(db, item.entity_id))
        if missing_company:
            raise HTTPException(400, "开具收据前需补全公司抬头资料：" + "、".join(missing_company))
    prefix = f"{FINANCE_DOC_PREFIXES[item.doc_type]}-{item.document_date.year}-"
    item.document_no = next_sequence_no(db, FinanceDocument, FinanceDocument.document_no, prefix, width=5)
    item.status, item.recorded_by, item.recorded_at = "recorded", user.display_name, datetime.utcnow()
    if item.doc_type == "cash_receipt":
        item.paid_at = item.document_date
    if linked_invoice:
        linked_invoice.paid_amount = _r(float(linked_invoice.paid_amount or 0) + item.gross)
        if linked_invoice.paid_amount + 0.009 >= linked_invoice.gross:
            linked_invoice.paid_amount = _r(linked_invoice.gross)
            linked_invoice.paid_at = item.document_date
            linked_invoice.status = "paid"
    db.flush()
    try:
        ids = json.loads(item.attachment_ids or "[]")
    except (TypeError, json.JSONDecodeError):
        ids = []
    attachment_names = [blob.filename for fid in ids if (blob := db.get(FileBlob, fid))]
    pdf = finance_document_pdf(_company(db, item.entity_id), item, lines, attachment_names)
    item.file_id = store_bytes(db, pdf, f"{item.document_no}.pdf", PDF, user.display_name).id
    if item.doc_type == "cash_receipt" and item.payment_method == "cash":
        box_id = _cash_box_choice(db, cash_box_id)
        if box_id:
            from backend.services.cash import book_document
            book_document(db, box_id, item, item.document_date, user.display_name)
    db.commit()
    return _finance_doc_dict(item, db)


@router.post("/documents/{doc_id}/paid")
def mark_finance_document_paid(doc_id: int, paid_at: date = Body(..., embed=True),
                               cash_box_id: Optional[int] = Body(None, embed=True),
                               user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _need(user, FIN_ROLES)
    item = db.get(FinanceDocument, doc_id)
    if item is None:
        raise HTTPException(404, "财务凭证不存在")
    if item.status != "recorded" or item.direction != "payable":
        raise HTTPException(400, "只有已登记的应付凭证可以登记付款")
    if item.payment_method == "cash" or cash_box_id:
        box_id = _cash_box_choice(db, cash_box_id)
        if box_id:
            from backend.services.cash import book_document
            item.payment_method = "cash"
            book_document(db, box_id, item, paid_at, user.display_name)
    item.status, item.paid_at = "paid", paid_at
    db.commit()
    return _finance_doc_dict(item, db)


@router.get("/documents/{doc_id}/pdf")
def finance_document_file(doc_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _need(user, FIN_ROLES)
    item = db.get(FinanceDocument, doc_id)
    if item is None:
        raise HTTPException(404, "财务凭证不存在")
    if item.file_id:
        blob = db.get(FileBlob, item.file_id)
        if blob:
            return file_response(blob, inline=True)
    try:
        lines = json.loads(item.lines or "[]")
        ids = json.loads(item.attachment_ids or "[]")
    except (TypeError, json.JSONDecodeError):
        lines, ids = [], []
    names = [blob.filename for fid in ids if (blob := db.get(FileBlob, fid))]
    return Response(finance_document_pdf(_company(db, item.entity_id), item, lines, names), media_type=PDF,
                    headers={"Content-Disposition": f'inline; filename="Finanzbeleg_{item.id}.pdf"',
                             "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


# ═════════════════════════════════════════════════════════════════════
#  工资月：概览 → 生成 → 锁定（Zeitkonto 记账，之后的变化进下个月）
# ═════════════════════════════════════════════════════════════════════
@router.get("/payroll/{period}/overview")
def payroll_overview(period: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _need(user, PAYROLL_ROLES)
    start, end = _period(period)
    p = db.get(PayrollPeriod, period)
    ts, too_old = payroll_cycle.payroll_timesheets(db, period)
    slips = db.scalars(select(Payslip).where(Payslip.period == period)).all()
    salaried = [e for e in db.scalars(select(Employee).where(Employee.pay_type == "salary", Employee.status == "active")).all()
                if payroll_cycle.is_salaried(e)]
    incomplete = [e for e in db.scalars(select(Employee).where(Employee.pay_type == "salary", Employee.status == "active")).all()
                  if not e.monthly_salary]
    pending = int(db.scalar(select(func.count(Timesheet.id)).where(
        Timesheet.source_type == "own", Timesheet.work_date >= start, Timesheet.work_date <= end,
        Timesheet.approval_status.not_in(["booked", "rejected"]))) or 0)
    # pre-close check (warns, never blocks): shifts with a clock-in and no clock-out produce no timesheet until corrected
    from backend.services.open_shifts import open_clock_ins_missing_out
    missing_out = open_clock_ins_missing_out(db, period)
    split_parts = payroll_cycle.pay_parts(db, period, ts)   # 0.1b floor pay first
    return {
        "floor_parts": len(split_parts["floor"]), "floor_amount": _r(sum(p["amount"] for p in split_parts["floor"])),
        "excess_parts": len(split_parts["excess"]), "excess_amount": _r(sum(p["amount"] for p in split_parts["excess"])),
        "missing_hours_count": len(split_parts["missing_hours"]),
        "floor_duplicates_count": len(split_parts["floor_duplicates"]),   # R3-M1: same work, one floor
        "period": period, "status": p.status if p else "open", "closed_by": p.closed_by if p else None,
        "closed_at": p.closed_at if p else None, "previous_closed": payroll_cycle.is_closed(db, payroll_cycle.shift_month(period, -1)),
        "payslips": len(slips), "issued": sum(1 for x in slips if x.status == "issued"),
        "timesheets_in_run": len(ts), "late_from_earlier_months": sum(1 for t in ts if t.work_date < start),
        "too_old_unpaid": too_old, "carryover_months": payroll_cycle.carry_months(),
        "not_yet_booked_this_month": pending, "unverified_timesheets": _unverified_payroll_count(db, start, end),
        "salaried_employees": len(salaried), "salary_missing": [{"id": e.id, "name": e.name, "emp_no": e.emp_no} for e in incomplete],
        # 0.1 pay gate: the client is never waited for; what still needs our side
        "quantity_unconfirmed": len(pay_gate.pending_quantity_rows(db, end)),
        "worker_disputed": len(pay_gate.worker_disputes(db, [t.id for t in ts])),
        "cutoff_review_open": len(pay_gate.review_queue(db)),
        "backlog_released": bool(pay_gate.release_for(db, period)),
        "missing_clock_out_count": len(missing_out), "missing_clock_out": missing_out,
    }


@router.post("/payroll/{period}/close")
def close_payroll(period: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """锁定：工资条结算过的工时标记为已结算（以后不会再算一次），固定工资员工的 Zeitkonto 记账。
    锁定后迟到或更正的工时自动进下一个开放月份。"""
    _need(user, PAYROLL_ROLES)
    _period(period)
    p = db.get(PayrollPeriod, period) or PayrollPeriod(period=period)
    if p.status == "closed":
        raise HTTPException(400, f"{period} 已经锁定")
    prev = payroll_cycle.shift_month(period, -1)
    # months from before this process have no timesheet list on their payslips and never need closing
    if (db.scalar(select(Payslip.id).where(Payslip.period == prev, Payslip.timesheet_ids.is_not(None)).limit(1))
            and not payroll_cycle.is_closed(db, prev)):
        raise HTTPException(400, f"请先锁定上个月 {prev}")
    slips = db.scalars(select(Payslip).where(Payslip.period == period)).all()
    if not slips:
        raise HTTPException(400, "这个月还没有生成工资条")
    ids = [i for x in slips for i in json.loads(x.timesheet_ids or "[]")]
    _check_pay_parts_before_close(db, slips)
    for t in db.scalars(select(Timesheet).where(Timesheet.id.in_(ids))).all() if ids else []:
        if t.paid_period and t.paid_period != period:
            raise HTTPException(409, f"工时 {t.ts_no} 已在 {t.paid_period} 结算过，请重新生成本月工资条")
        t.paid_period = period
    # 0.1b: the floor / excess parts on the payslips become pay records, one per (timesheet, part) — never paid twice
    items = []
    for x in slips:
        try:
            items += pay_gate.record_paid_parts(db, x, user.display_name)
        except ValueError as exc:
            raise HTTPException(409, f"{exc}：请重新生成本月工资条")
    posted = payroll_cycle.post_zeitkonto(db, period, user.display_name)
    p.status, p.closed_by, p.closed_at = "closed", user.display_name, datetime.utcnow()
    p.summary = json.dumps({"payslips": len(slips), "timesheets": len(ids), "zeitkonto": len(posted), "pay_items": len(items)})
    db.merge(p)
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="payroll_closed", target_table="payroll_periods",
                    target_id=period, detail=f"{len(slips)} 张工资条，{len(ids)} 条工时，Zeitkonto {len(posted)} 笔"))
    db.commit()
    return {"period": period, "payslips": len(slips), "timesheets": len(ids), "zeitkonto_postings": posted,
            "pay_items": len(items)}


def _check_pay_parts_before_close(db: Session, slips: list[Payslip]) -> None:
    """0.1b: a payslip computed before another month's close may now pay a part twice — refuse the close (409, regenerate)
    when a row it pays in full or as a floor already has its floor paid, a row it pays as a floor is already settled, or
    the floor of a row it pays as an excess has no pay record (e.g. that month was reopened)."""
    from backend.models.pay_gate import PayItem
    floor_paid = set(db.scalars(select(PayItem.timesheet_id).where(PayItem.part == pay_gate.FLOOR)).all())
    for s in slips:
        parts = pay_gate.load_parts(s.pay_parts)
        excess = {int(x["id"]) for x in parts[pay_gate.EXCESS]}
        full = [i for i in json.loads(s.timesheet_ids or "[]") if i not in excess]
        twice = [i for i in full if i in floor_paid] + [int(x["id"]) for x in parts[pay_gate.FLOOR] if int(x["id"]) in floor_paid]
        settled = [int(x["id"]) for x in parts[pay_gate.FLOOR]
                   if (t := db.get(Timesheet, int(x["id"]))) is not None and t.paid_period]
        orphan = [i for i in excess if i not in floor_paid]
        for bad, why in ((twice, "的保底已经发过"), (settled, "已经结算过"), (orphan, "的保底没有付款记录")):
            if bad:
                nos = "、".join((db.get(Timesheet, i).ts_no if db.get(Timesheet, i) else str(i)) for i in bad[:10])
                raise HTTPException(409, f"工资条 {s.slip_no}：工时 {nos}{why}，这张工资条是之前算的：请重新生成本月工资条")


@router.post("/payroll/{period}/reopen")
def reopen_payroll(period: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Only before anything left the house: no payslip issued, next month not closed."""
    require_global_roles(user, {"admin"})
    p = db.get(PayrollPeriod, period)
    if not p or p.status != "closed":
        raise HTTPException(400, "这个月没有锁定")
    if db.scalar(select(Payslip.id).where(Payslip.period == period, Payslip.status == "issued").limit(1)):
        raise HTTPException(400, "已经有工资条签发，不能解锁；请在下个月更正")
    if payroll_cycle.is_closed(db, payroll_cycle.shift_month(period, 1)):
        raise HTTPException(400, "下个月已经锁定，不能解锁")
    for t in db.scalars(select(Timesheet).where(Timesheet.paid_period == period)).all():
        t.paid_period = None
    # 0.1b: nothing left the house — the month's floor / excess pay records go with its paid_period marks
    from backend.models.pay_gate import PayItem
    for c in db.scalars(select(PayItem).where(PayItem.period == period)).all():
        db.delete(c)
    _, end = _period(period)
    from backend.models.hr_management import TimeAccountEntry
    for x in db.scalars(select(TimeAccountEntry).where(TimeAccountEntry.entry_date == end,
                                                       TimeAccountEntry.entry_type.in_(["monthly", "late_hours"]))).all():
        db.delete(x)
    for zm in db.scalars(select(ZeitkontoMonth).where(ZeitkontoMonth.period == period)).all():
        db.delete(zm)
    p.status = "open"
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="payroll_reopened",
                    target_table="payroll_periods", target_id=period, detail="解锁"))
    db.commit()
    return {"period": period, "status": "open"}


# ── 0.1 工资只看工人 + 雇主：数量确认、截止日确认、积压补发（services/pay_gate）──────────────
SITE_QTY_ROLES = set(pay_gate.SITE_QTY_ROLES)
PAY_GATE_RULE = ("工资 = 工人确认 + 雇主确认，永远不等甲方：已入账的本公司员工工时照发；工人提了异议的行按雇主记录发并列出；"
                 "计件 / 卸柜行要有我方数量确认（现场负责人的现场确认、卸柜记录已审批且没有超出每人分摊、"
                 "核对台账里现场或财务已按这个数量确认，或工资截止日财务对来源完整的行做截止日确认，照发、事后复核）；"
                 "财务不做现场确认，用截止日确认；数量高于作业记录或柜记录分摊的行算来源不完整；"
                 "来源不完整的行列出来，不全额发，也不丢；自己的行不能自己确认或复核（四眼）。甲方的确认、异议、视为认可只影响开票。"
                 "数量还没确认的计件 / 卸柜行先发保底（工时 × 合同保底时薪或当天最低工资），确认后再发超出部分（0.1b）。")


class QuantityConfirmIn(BaseModel):
    timesheet_ids: list[int] = Field(..., min_length=1, max_length=500)
    note: Optional[str] = Field(None, max_length=500)


class CutoffConfirmIn(BaseModel):
    timesheet_ids: Optional[list[int]] = Field(None, max_length=5000)


class CutoffReviewIn(BaseModel):
    result: str = Field(..., pattern="^(ok|difference)$")
    note: Optional[str] = Field(None, max_length=500)


def _own_employee_ids(db: Session, user: User) -> set[int]:
    """The employee records linked to this user account (four-eyes: nobody confirms the quantity of their own row)."""
    return set(db.scalars(select(Employee.id).where(Employee.user_id == user.id)).all()) if user.id else set()


def _site_scope(db: Session, user: User) -> Optional[set[str]]:
    """Warehouses a site account may confirm quantities for (None = every warehouse)."""
    from backend.services.access import effective_warehouse_codes
    if user.role not in SITE_QTY_ROLES | FIN_ROLES:
        raise HTTPException(403, "只有驻仓经理、组长（Vorarbeiter）或财务可以确认数量")
    return effective_warehouse_codes(db, user)


@router.get("/payroll/{period}/pay-gate")
def payroll_pay_gate(period: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """工资闸门清单：还缺我方数量确认的计件 / 卸柜行（来源完整 → 截止日可确认；不完整 → 写明缺什么），
    本月工资里工人提了异议、按雇主记录发的行，等待事后复核的截止日确认。甲方的状态在这里一律不读。"""
    _need(user, PAYROLL_ROLES)
    _, end = _period(period)
    rows = pay_gate.pending_quantity_rows(db, end)
    gaps = pay_gate.source_gaps(db, rows)
    window = payroll_cycle.window_start(period)
    released = pay_gate.released_ids(db, period)
    ts, _ = payroll_cycle.payroll_timesheets(db, period)
    split_parts = payroll_cycle.pay_parts(db, period, ts)
    floor_ids = {p["id"] for p in split_parts["floor"]}
    missing_ids = {r["id"] for r in split_parts["missing_hours"]}
    duplicate_of = {r["id"]: r["duplicate_of"] for r in split_parts["floor_duplicates"]}   # R3-M1
    return {"period": period, "rule": PAY_GATE_RULE,
            "quantity_pending": [{**pay_gate.row_brief(t), "complete": not gaps.get(t.id), "gaps": gaps.get(t.id, []),
                                  "outside_window": t.work_date < window and t.id not in released,
                                  "floor_now": t.id in floor_ids, "missing_hours": t.id in missing_ids,
                                  "floor_duplicate_of": duplicate_of.get(t.id)} for t in rows],
            "worker_disputed": _disputed_in_run(db, ts),
            "cutoff_review": pay_gate.review_queue(db),
            # 0.1b floor pay first: floor parts paid in this month, excess parts paid in this month, rows without hours
            "floor_rule": pay_gate.FLOOR_RULE, "remind_days": pay_gate.MISSING_HOURS_REMIND_DAYS,
            "floor_parts": split_parts["floor"], "excess_parts": split_parts["excess"],
            "missing_hours": split_parts["missing_hours"],
            # R3-M1: candidates whose floor another row already pays: 「与 Tx 是同一份活，保底只发一次」
            "floor_duplicates": split_parts["floor_duplicates"],
            # R3-M4: where the hours of a 工时缺失 row are entered
            "correct_hours_action": pay_gate.CORRECT_HOURS_ACTION}


@router.post("/payroll/{period}/missing-hours/remind")
def remind_missing_hours(period: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """0.1b 工时缺失：现在就提醒现场负责人和 HR 补录这些计件 / 卸柜行的工时（每人每天一条；自动提醒从工资截止日前 5 天起每天一次）。"""
    _need(user, PAYROLL_ROLES)
    _period(period)
    if payroll_cycle.is_closed(db, period):
        raise HTTPException(400, f"{period} 已锁定；之后补录的工时在下一个开放的工资月发保底")
    rows = payroll_cycle.pay_parts(db, period)["missing_hours"]
    sent = pay_gate.remind_missing_hours(db, period=period) if rows else 0
    if sent:
        db.add(AuditLog(username=user.username, user_display=user.display_name, action="payroll_missing_hours_reminded",
                        target_table="timesheets", target_id=period,
                        detail=f"工时缺失提醒 {sent} 条：{'、'.join(r['ts_no'] for r in rows[:20])}"[:500]))
        db.commit()
    return {"period": period, "rows": len(rows), "sent": sent}


@router.post("/payroll/quantity-confirm")
def confirm_pay_quantities(body: QuantityConfirmIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """现场数量确认（我方 Vorarbeiter / 驻仓经理）：确认计件 / 卸柜行的数量，按当前数量和金额记下；之后数量改了要重新确认。
    不能确认自己的行。只管工资，不碰甲方确认。
    只给现场角色（R-M2）：财务用截止日确认（核对来源）。管理员不在现场：数量高于作业记录 / 柜记录分摊、或不在柜记录名单上的行
    不能由管理员确认（工资事后不能扣回），管理员的确认标「事后复核」。"""
    if user.role not in SITE_QTY_ROLES:
        raise HTTPException(403, "现场数量确认只给驻仓经理、组长（Vorarbeiter）等现场负责人；财务请用「截止日确认」（会核对来源）")
    visible = _site_scope(db, user)
    office = user.role in FIN_ROLES   # admin: not on site
    rows = db.scalars(select(Timesheet).where(Timesheet.id.in_(body.timesheet_ids))).all()
    gaps = pay_gate.source_gaps(db, rows) if office and rows else {}
    skipped: list[dict] = []
    ok: list[Timesheet] = []
    for t in rows:
        emp = db.get(Employee, t.employee_id)
        above = pay_gate.above_source(gaps.get(t.id, []))
        if visible is not None and t.warehouse_code not in visible:
            skipped.append({"ts_no": t.ts_no, "reason": "不在你负责的仓库"})
        elif emp is not None and emp.user_id and emp.user_id == user.id:
            skipped.append({"ts_no": t.ts_no, "reason": "不能确认自己的数量（四眼）"})
        elif t.approval_status == "rejected":
            skipped.append({"ts_no": t.ts_no, "reason": "已驳回"})
        elif t.paid_period:
            skipped.append({"ts_no": t.ts_no, "reason": f"已在 {t.paid_period} 结算"})
        elif not pay_gate.is_quantity_row(t):
            skipped.append({"ts_no": t.ts_no, "reason": "不是计件 / 卸柜行，不需要数量确认"})
        elif above:
            skipped.append({"ts_no": t.ts_no, "reason": f"{'；'.join(above)}：要由现场负责人确认，或先更正这条工时（工资事后不能扣回）"})
        else:
            ok.append(t)
    missing = set(body.timesheet_ids) - {t.id for t in rows}
    skipped += [{"id": i, "reason": "找不到这条工时"} for i in sorted(missing)]
    made = pay_gate.confirm_quantities(db, ok, method="site", by=user.display_name, user_id=user.id, note=body.note,
                                       needs_review=True if office else None)
    if made:
        db.add(AuditLog(username=user.username, user_display=user.display_name, action="pay_quantity_confirmed",
                        target_table="pay_quantity_confirmations", target_id=",".join(str(c.id) for c in made)[:50],
                        detail=f"现场数量确认 {len(made)} 条：{'、'.join(t.ts_no for t in ok[:20])}"[:500]))
    db.commit()
    return {"confirmed": [{**pay_gate.row_brief(t), "confirmation_id": c.id} for t, c in zip(ok, made)], "skipped": skipped}


@router.post("/payroll/{period}/cutoff-confirm")
def payroll_cutoff_confirm(period: str, body: Optional[CutoffConfirmIn] = Body(None), user: User = Depends(get_current_user),
                           db: Session = Depends(get_db)):
    """工资截止日确认（财务，一次）：到本月底还没有我方数量确认、但来源完整的计件 / 卸柜行，记为截止日确认（雇主确认），
    照发、标「事后复核」；来源不完整的行列出来（缺什么），不发，也不丢。可以只传部分行（timesheet_ids）。"""
    _need(user, FIN_ROLES)
    _, end = _period(period)
    if payroll_cycle.is_closed(db, period):
        raise HTTPException(400, f"{period} 已锁定；之后的行在下一个开放的工资月做截止日确认")
    out = pay_gate.cutoff_confirm(db, end, by=user.display_name, user_id=user.id, period=period,
                                  timesheet_ids=body.timesheet_ids if body and body.timesheet_ids is not None else None)
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="payroll_cutoff_confirmed",
                    target_table="pay_quantity_confirmations", target_id=period,
                    detail=(f"截止日确认 {len(out['confirmed'])} 条（照发，事后复核）"
                            f"；来源不完整、未发 {len(out['incomplete'])} 条"
                            + (f"：{'、'.join(r['ts_no'] for r in out['incomplete'][:20])}" if out["incomplete"] else "")
                            + (f"；本人的行不由本人确认（四眼）{len(out['own_rows'])} 条" if out["own_rows"] else ""))[:500]))
    db.commit()
    return {"period": period, **out}


@router.post("/payroll/cutoff-confirmations/{cid}/review")
def review_cutoff_confirmation(cid: int, body: CutoffReviewIn, user: User = Depends(get_current_user),
                               db: Session = Depends(get_db)):
    """截止日确认的事后复核：ok = 数量对；difference = 有差额（差额走更正，下个月补发或冲正，绝不从工资里直接扣）。"""
    from backend.models.pay_gate import PayQuantityConfirmation
    visible = _site_scope(db, user)
    c = db.get(PayQuantityConfirmation, cid)
    t = db.get(Timesheet, c.timesheet_id) if c is not None else None
    if c is None or t is None or (visible is not None and t.warehouse_code not in visible):
        raise HTTPException(404, "找不到这条截止日确认")
    if not c.needs_review:
        raise HTTPException(409, "这条已经复核过了")
    if pay_gate.own_row_ids(db, [t], user.id):
        raise HTTPException(403, "这是你自己的工时行，不能由你复核数量（四眼），请另一位财务或现场负责人复核")
    note = (body.note or "").strip()
    if body.result == "difference" and not note:
        raise HTTPException(422, "有差额时请写明差多少、原因")
    c.needs_review = False
    c.reviewed_by, c.reviewed_at = user.display_name, datetime.utcnow()
    c.review_note = (("数量对" if body.result == "ok" else "有差额，走更正（不从工资里扣）") + (f"：{note}" if note else ""))[:500]
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="payroll_cutoff_reviewed",
                    target_table="pay_quantity_confirmations", target_id=str(c.id),
                    detail=f"{t.ts_no} {t.emp_name} {t.work_date}: {c.review_note}"[:500]))
    db.commit()
    return {"id": c.id, "ts_no": t.ts_no, "review_note": c.review_note, "reviewed_by": c.reviewed_by}


@router.get("/payroll/backlog")
def payroll_backlog(period: str = Query(..., description="下一次要发的工资月 YYYY-MM"),
                    user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """积压补发清单（一次性）：以前月份已入账、还没发的本公司员工行，按员工 × 雇主公司汇总；outside_window = 超出补发窗口
    （payroll_carryover_months）、只有这次一次性补发才会发的行。还缺我方数量确认的计件行单列，不在补发里。"""
    from backend.models.pay_gate import PayrollBacklogRelease
    _need(user, PAYROLL_ROLES)
    start, _ = _period(period)
    report = pay_gate.backlog_report(db, start, payroll_cycle.window_start(period))
    # R-M6: the viewer's own rows are never confirmed by the viewer (four-eyes); they do not hold the release
    own = _own_employee_ids(db, user)
    for r in report["quantity_unconfirmed"]:
        r["own"] = r["employee_id"] in own
    report["quantity_unconfirmed_complete"] = sum(1 for r in report["quantity_unconfirmed"] if r["complete"] and not r["own"])
    done = db.scalar(select(PayrollBacklogRelease).order_by(PayrollBacklogRelease.id).limit(1))
    return {"period": period, "carryover_months": payroll_cycle.carry_months(), **report,
            "release": None if done is None else {
                "period": done.period, "rows": done.row_count, "employees": done.employee_count, "amount": done.total_amount,
                "outside_window": done.outside_window, "notified": done.notified,
                "waiting": len(json.loads(done.waiting_ids or "[]")),
                "not_notified": json.loads(done.not_notified or "[]"), "created_by": done.created_by,
                "created_at": done.created_at.isoformat() if done.created_at else None}}


@router.post("/payroll/backlog/release")
def release_payroll_backlog(period: str = Body(..., embed=True), user: User = Depends(get_current_user),
                            db: Session = Depends(get_db)):
    """一次性积压补发：把清单上的行（快照）放进 period 这个工资月，不管补发窗口（只放宽这一次，记审计），工资条上写
    「Nachzahlung MM/JJJJ」；给每个受影响、有账号的工人发站内消息。只能做一次。"""
    from backend.models.pay_gate import PayrollBacklogRelease
    _need(user, FIN_ROLES)
    start, _ = _period(period)
    if payroll_cycle.is_closed(db, period):
        raise HTTPException(400, f"{period} 已锁定；请选下一个开放的工资月")
    done = db.scalar(select(PayrollBacklogRelease).order_by(PayrollBacklogRelease.id).limit(1))
    if done is not None:
        raise HTTPException(409, f"积压补发只做一次，已经在 {done.period} 做过（{done.created_by}）；之后迟到的工时按正常补发窗口进工资")
    window = payroll_cycle.window_start(period)
    report = pay_gate.backlog_report(db, start, window)
    # old quantity rows whose source is complete only miss finance's cutoff confirmation: do it first, so they are part
    # of this one-time back pay instead of staying behind as too old. The releasing user's own complete rows are never
    # confirmed by them (four-eyes, R-M6): they do not hold the release, they wait with it like the incomplete rows and are
    # paid as back pay once another person confirms them
    own = _own_employee_ids(db, user)
    own_ready = [{**r, "reason": pay_gate.OWN_ROW_REASON} for r in report["quantity_unconfirmed"]
                 if r["complete"] and r["employee_id"] in own]
    ready = [r for r in report["quantity_unconfirmed"] if r["complete"] and r["employee_id"] not in own]
    if ready:
        raise HTTPException(409, {
            "code": "cutoff_confirm_first", "rows": ready, "own_rows": own_ready,
            "message": (f"还有 {len(ready)} 条以前月份的计件 / 卸柜行来源完整、只差我方数量确认"
                        f"（{'、'.join(r['ts_no'] for r in ready[:10])}{' 等' if len(ready) > 10 else ''}）："
                        f"请先在本页对 {period} 做「截止日确认」，它们就一起补发；然后再做积压补发"
                        + (f"。另有 {len(own_ready)} 条是你自己的行（{'、'.join(r['ts_no'] for r in own_ready[:10])}），"
                           "不由你确认，也不挡补发：跟着补发等着，由另一位财务做截止日确认或现场负责人确认后补发" if own_ready else ""))})
    ids = sorted(i for g in report["groups"] for i in g["timesheet_ids"])
    if not ids:
        raise HTTPException(400, "没有需要补发的积压工时")
    # a payslip already issued in this month is never re-cut (generate_payslips skips the employee): the back pay of that
    # person would not be on any payslip of this month
    affected = {g["employee_id"] for g in report["groups"]}
    issued = db.scalars(select(Payslip).where(Payslip.period == period, Payslip.employee_id.in_(affected),
                                              Payslip.status != "draft").order_by(Payslip.emp_no, Payslip.id)).all()
    if issued:
        raise HTTPException(409, {
            "code": "payslip_issued", "payslips": [{"id": p.id, "slip_no": p.slip_no, "emp_no": p.emp_no,
                                                    "emp_name": p.emp_name} for p in issued],
            "message": (f"{period} 已经有 {len(issued)} 张受影响员工的工资条签发了"
                        f"（{'、'.join(f'{p.emp_name}（{p.slip_no}）' for p in issued[:10])}{' 等' if len(issued) > 10 else ''}），"
                        f"补发进不了这些工资条：请选下一个开放的工资月做积压补发，或先撤回这些工资条")})
    # quantity rows whose source is still incomplete: not paid now, kept with the release and paid as back pay as soon as
    # our side confirms their quantity (pay_gate.released_ids); the releasing user's own complete rows wait the same way
    waiting = [r for r in report["quantity_unconfirmed"] if not r["complete"]] + own_ready
    waiting_per_emp: dict[int, int] = defaultdict(int)
    own_per_emp: dict[int, int] = defaultdict(int)
    for r in waiting:
        waiting_per_emp[r["employee_id"]] += 1
    for r in own_ready:
        own_per_emp[r["employee_id"]] += 1
    sent, missing = pay_gate.notify_backlog(db, period, report["groups"], waiting=waiting_per_emp, own_waiting=own_per_emp)
    earliest = min(g["earliest"] for g in report["groups"] if g["earliest"])
    rel = PayrollBacklogRelease(period=period, timesheet_ids=json.dumps(ids), row_count=len(ids),
                                waiting_ids=json.dumps(sorted(r["id"] for r in waiting)),
                                employee_count=report["employees"], total_amount=report["amount"],
                                earliest_work_date=date.fromisoformat(earliest), window_start=window,
                                outside_window=report["outside_window"], notified=sent,
                                not_notified=json.dumps(missing, ensure_ascii=False), created_by=user.display_name)
    db.add(rel)
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="payroll_backlog_released",
                    target_table="payroll_backlog_releases", target_id=period,
                    detail=(f"一次性积压补发进 {period}：{len(ids)} 条 / {report['employees']} 人 / € {report['amount']:.2f}，"
                            f"其中 {report['outside_window']} 条超出补发窗口（payroll_carryover_months = {payroll_cycle.carry_months()}，"
                            f"这一次放宽）；{len(waiting)} 条计件 / 卸柜行等我方数量确认后补发"
                            + (f"（其中 {len(own_ready)} 条是本人的行，由另一位财务或现场确认：{'、'.join(r['ts_no'] for r in own_ready[:10])}）"
                               if own_ready else "")
                            + f"；只含 {report['rows_before']} 之前的行；已通知 {sent} 人，{len(missing)} 人没有账号要另行通知")[:500]))
    db.commit()
    return {"period": period, "rows": len(ids), "employees": report["employees"], "amount": report["amount"],
            "outside_window": report["outside_window"], "notified": sent, "not_notified": missing,
            "waiting": waiting, "own_waiting": own_ready, "rows_before": report["rows_before"], "groups": report["groups"]}


@router.get("/pay-models")
def pay_models(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _need(user, PAYROLL_ROLES)
    from backend.models.personnel import EmployeeContract
    today = date.today()
    out = []
    staff = db.scalars(select(Employee).where(Employee.status == "active", Employee.source_type == "own").order_by(Employee.name)).all()
    named: dict[int, list] = defaultdict(list)   # every contract of any status, as update_pay_model checks them
    for emp_id, employer_id in (db.execute(select(EmployeeContract.employee_id, EmployeeContract.employer_entity_id).where(
            EmployeeContract.employee_id.in_([e.id for e in staff]))).all() if staff else []):
        named[emp_id].append(employer_id)
    for e in staff:
        contracts = payroll_cycle.contracts_for(db, e.id, today, today)
        weekly, days = payroll_cycle.hours_on(e, contracts, today)
        out.append({"id": e.id, "emp_no": e.emp_no, "name": e.name, "pay_type": e.pay_type or "hourly", "monthly_salary": e.monthly_salary, "entity_id": e.entity_id,
                    "weekly_hours": weekly, "workdays_per_week": days, "from_contract": bool(contracts), "hourly_rate": e.hourly_rate,
                    "employer_lock": _pay_model_employer_lock(e, named.get(e.id, []), user),
                    "source_type": e.source_type, "join_date": e.join_date, "leave_date": e.leave_date})
    return out


CONTRACT_EMPLOYER_ROLES = {"admin", "hr"}   # may record an employer on employment contracts (as personnel.create_contract)


def _pay_model_employer_lock(e: Employee, contract_employers: list, user: User) -> Optional[str]:
    """Why the pay-model page cannot set the employer of ``e`` (None = it can). An employee with any employment contract
    (also a draft, a future or an ended one) gets the employer through the contract ('contract', 409). Only the first employer
    of an employee whose contracts name none and who has no company yet may be recorded here, and it is written onto those
    contracts — by HR / admin only, as on the contract page ('role', 403). update_pay_model and the page (pay_models) share it."""
    if not contract_employers:
        return None
    if e.entity_id is not None or any(contract_employers):
        return "contract"
    return None if user.role in CONTRACT_EMPLOYER_ROLES else "role"


class PayModelIn(BaseModel):
    pay_type: str = Field(pattern=r"^(hourly|salary)$")
    entity_id: Optional[int] = None  # 雇主公司
    monthly_salary: Optional[float] = Field(None, ge=0, le=100000)
    weekly_hours: Optional[float] = Field(None, gt=0, le=60)
    workdays_per_week: Optional[int] = Field(None, ge=1, le=6)


@router.put("/pay-models/{employee_id}")
def update_pay_model(employee_id: int, body: PayModelIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _need(user, PAYROLL_ROLES)
    e = db.get(Employee, employee_id)
    if e is None:
        raise HTTPException(404, "员工不存在")
    if body.pay_type == "salary" and not body.monthly_salary:
        raise HTTPException(400, "固定月薪员工请填写月薪")
    employer = ""
    fill_contracts = []
    if body.entity_id is not None:
        from backend.models.group import LegalEntity
        from backend.models.personnel import EmployeeContract
        new_employer = db.get(LegalEntity, body.entity_id)
        if new_employer is None:
            raise HTTPException(404, "公司不存在")
        contracts = db.scalars(select(EmployeeContract).where(EmployeeContract.employee_id == e.id)).all()
        if contracts and body.entity_id != e.entity_id:
            lock = _pay_model_employer_lock(e, [c.employer_entity_id for c in contracts], user)
            if lock == "contract":
                # the employer belongs to the employment contract: every payroll day belongs to the employer of the contract
                # in force that day (contract_coverage.employer_on); this field only shows today's (set by the contract)
                raise HTTPException(409, "雇主公司跟着劳动合同走：这位员工有劳动合同，不能在这里改雇主公司。"
                                         "换到另一家公司是新的劳动关系——请到「人事档案 › 合同」签一份新的劳动合同（选新的雇主公司），"
                                         "从新公司开始的那天起；那天之前的天数照旧进原公司的工资条和 LODAS")
            if lock == "role":
                raise HTTPException(403, "这位员工的劳动合同还没写雇主公司：第一次记录雇主公司会写进劳动合同，只有人事 / 管理员可以做"
                                         "（和「人事档案 › 合同」同样的权限）")
            # contracts from before the employer was recorded and no company on the employee yet: the first employer is
            # recorded on those contracts as well (nothing is moved between companies)
            fill_contracts = [c for c in contracts if not c.employer_entity_id]
        if e.entity_id is not None and body.entity_id != e.entity_id:
            # A month's payroll goes into the LODAS of the employer recorded on the employee, and every employer keeps its
            # own Lohnkonto and reports (§ 41, § 41a EStG; § 28a SGB IV): change only once the old employer's months are paid and closed.
            old_employer = db.get(LegalEntity, e.entity_id)
            # Only the timesheets a payroll run can still pay: the payroll's own filter (booked, own staff, verified) and its
            # carry-over window (payroll_cycle.payroll_timesheets) from the next open payroll month on. Older or unverified rows
            # are never paid by a run, so locking months would never clear them. A late row of a closed month is paid by the
            # next open payroll month, so that is the month to lock.
            last_closed = db.scalar(select(func.max(PayrollPeriod.period)).where(PayrollPeriod.status == "closed"))
            next_run = payroll_cycle.shift_month(last_closed, 1) if last_closed else None
            unpaid_q = select(Timesheet.work_date).where(Timesheet.employee_id == e.id, Timesheet.paid_period.is_(None),
                                                         *payroll_cycle._base_filter())
            if next_run:
                unpaid_q = unpaid_q.where(Timesheet.work_date >= _period(payroll_cycle.shift_month(next_run, -payroll_cycle.carry_months()))[0])
            unpaid = db.scalars(unpaid_q).all()
            slip_periods = db.scalars(select(Payslip.period).where(  # payslips from before the payroll cycle never need closing
                Payslip.employee_id == e.id, Payslip.timesheet_ids.is_not(None)).distinct()).all()
            months = sorted({max(d.strftime("%Y-%m"), next_run or "") for d in unpaid if d}
                            | {p for p in slip_periods if not payroll_cycle.is_closed(db, p)})
            if months:
                old_name = (old_employer.short_name or old_employer.name) if old_employer else f"#{e.entity_id}"
                raise HTTPException(409, f"{e.name} 在「{old_name}」还有没锁定的工资月：{'、'.join(months)}（已入账、可以发但还没结算的工时，或未锁定的工资条）。"
                                         f"这些工资要由「{old_name}」发、进「{old_name}」的 LODAS。请先到「财务中心 › 工资月」把这些月份生成工资条并锁定"
                                         "（已锁定月份迟到入账的工时算在下一个开放的工资月里），再改雇主公司。"
                                         f"超过 {payroll_cycle.carry_months()} 个月（系统设置 payroll_carryover_months）还没结算的旧工时不会再自动发，"
                                         "也不挡改雇主：请人工核对后补发或更正。最好在新雇主的第一个工作日之前改好；新雇主那边的工时，等改完雇主公司再入账")
            employer = f"；雇主公司 {old_employer.code if old_employer else e.entity_id} → {new_employer.code}"
    before = f"{e.pay_type or 'hourly'} {e.monthly_salary or ''} {e.weekly_hours or ''}h"
    e.pay_type, e.monthly_salary = body.pay_type, body.monthly_salary if body.pay_type == "salary" else e.monthly_salary
    e.weekly_hours, e.workdays_per_week = body.weekly_hours or e.weekly_hours or 40, body.workdays_per_week or e.workdays_per_week or 5
    if body.entity_id is not None:
        e.entity_id = body.entity_id
        for c in fill_contracts:
            c.employer_entity_id = body.entity_id
        if fill_contracts:
            employer += f"；雇主公司 {new_employer.code}（同时记到 {len(fill_contracts)} 份还没写雇主公司的合同上）"
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="pay_model_changed", target_table="employees",
                    target_id=str(e.id), detail=f"{e.emp_no} {before} → {e.pay_type} {e.monthly_salary or ''} {e.weekly_hours}h{employer}"[:500]))
    db.commit()
    return {"ok": True}


@router.get("/zeitkonto/{period}")
def zeitkonto_month(period: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """固定月薪员工：本月应工作 / 假期抵扣 / 实际 / 记入（锁定前是预估）/ 余额 / 提醒。"""
    _need(user, PAYROLL_ROLES)
    _, end = _period(period)
    out = []
    for e in db.scalars(select(Employee).where(Employee.pay_type == "salary").order_by(Employee.name)).all():
        if not payroll_cycle.is_salaried(e) or (e.join_date and e.join_date > end) or (e.status != "active" and not e.leave_date):
            continue
        zm = db.scalar(select(ZeitkontoMonth).where(ZeitkontoMonth.employee_id == e.id, ZeitkontoMonth.period == period))
        if zm:
            soll, credit, ist, delta, posted = zm.soll, zm.absence_credit, zm.ist_posted, zm.posted_delta, True
        else:
            t = payroll_cycle.target_hours(db, e, period)
            soll, credit, ist, posted = t["soll"], t["credit"], payroll_cycle.worked_hours(db, e.id, period), False
            delta = round(ist + credit - soll, 2)
        bal = payroll_cycle.balance(db, e.id, end) + (0 if posted else delta)
        out.append({"employee_id": e.id, "name": e.name, "emp_no": e.emp_no, "soll": soll, "absence_credit": credit, "ist": ist,
                    "delta": delta, "posted": posted, "balance": round(bal, 2),
                    "warnings": payroll_cycle.zeitkonto_checks(db, e, period, delta, soll)})
    return out


@router.get("/zeitkonto/{employee_id}/statement")
def zeitkonto_statement(employee_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Kontoauszug: every posting with its reason and the running balance."""
    _need(user, PAYROLL_ROLES)
    from backend.models.hr_management import TimeAccountEntry
    rows, run = [], 0.0
    for x in db.scalars(select(TimeAccountEntry).where(TimeAccountEntry.employee_id == employee_id, TimeAccountEntry.status == "approved")
                        .order_by(TimeAccountEntry.entry_date, TimeAccountEntry.id)).all():
        run = round(run + float(x.hours_delta), 2)
        rows.append({"date": x.entry_date, "type": x.entry_type, "hours": x.hours_delta, "reason": x.reason, "balance": run})
    return rows


# ═════════════════════════════════════════════════════════════════════
#  § 3b 夜班 / 周日 / 节假日补贴：免税部分和优化空间
# ═════════════════════════════════════════════════════════════════════
@router.get("/sfn/report")
def sfn_report(period: str = Query(..., pattern=r"^\d{4}-\d{2}$"), employer_sv_rate: float = Query(0.21, ge=0, le=0.5),
               employee_sv_rate: float = Query(0.21, ge=0, le=0.5), tax_rate: float = Query(0.15, ge=0, le=0.6),
               user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Per employee: shift bonus paid, the § 3b tax-free / contribution-free part, and what that saves.
    Rates are estimates for the overview (the payroll office computes the real figures)."""
    _need(user, PAYROLL_ROLES)
    ts, _ = payroll_cycle.payroll_timesheets(db, period)
    # the rows whose surcharge this month's payslips pay (0.1b, R3-M5): paid in full, or paid as an excess (with its § 3b
    # split, as on the payslip). A row whose floor is on this month's payslip pays its surcharge with its excess later; an
    # excess recorded before the split paid it as piece pay; a row on another month's issued payslip is paid there.
    split_parts = payroll_cycle.pay_parts(db, period, ts)
    bonus_of = {t.id: float(t.amount_bonus or 0) for t in ts}

    def surcharge_paid(p: dict) -> bool:
        x = pay_gate.excess_split(p)
        return bool(x["tax_free"] or x["taxable_bonus"] or not bonus_of.get(p["id"]))

    paid_now = {t.id for t in split_parts["full"]} | {p["id"] for p in split_parts["excess"] if surcharge_paid(p)}
    held = set() if payroll_cycle.is_closed(db, period) else _held_on_other_payslips(db, period, {t.employee_id for t in ts})
    ts = [t for t in ts if t.id in paid_now and t.id not in held]
    by_emp: dict[int, list] = defaultdict(list)
    for t in ts:
        by_emp[t.employee_id].append(t)
    rows = []
    for emp_id, items in by_emp.items():
        sm = sfn_summarize(items)
        if not (sm["bonus"] or sm["hours"]["night_unpaid_20_22"]):
            continue
        e = db.get(Employee, emp_id)
        rows.append({"employee_id": emp_id, "name": e.name if e else str(emp_id), "emp_no": e.emp_no if e else "", **sm})
    total = sfn_summarize(ts)
    saved_employer = _r(total["sv_free"] * employer_sv_rate)
    saved_employee = _r(total["sv_free"] * employee_sv_rate + total["tax_free"] * tax_rate)
    s = settings_store.get_all()
    return {
        "period": period, "rows": sorted(rows, key=lambda r: -r["tax_free"]), "total": total,
        "estimate": {"employer_sv_saved": saved_employer, "employee_net_gain": saved_employee,
                     "employer_sv_saved_year": _r(saved_employer * 12), "employee_net_gain_year": _r(saved_employee * 12),
                     "rates": {"employer_sv": employer_sv_rate, "employee_sv": employee_sv_rate, "tax": tax_rate}},
        "lodas_ready": bool(s.get("lodas_la_sfn_free") and s.get("lodas_la_sfn_sv")),
        "hints": _sfn_hints(total, employer_sv_rate),
    }


def _sfn_hints(total: dict, er: float) -> list[str]:
    out = []
    if total["unproven"]:
        out.append(f"有 {total['unproven']:.2f} € 补贴的工时记录没有上下班时间，无法证明是夜间/周日/节假日工作，只能全额计税："
                   "请用打卡记录补全时间。")
    if total["unpaid_20_22_value"] >= 1:
        out.append(f"法律上 20:00 起就算夜班，现在 22:00 才开始发夜班补贴。本月 20–22 点共 {total['hours']['night_unpaid_20_22']:.1f} 小时；"
                   f"如果这段也发 25 %，约多发 {total['unpaid_20_22_value']:.2f} €，全部免税免社保——"
                   f"比同样金额加在基本工资上，公司少付约 {total['unpaid_20_22_value'] * er:.2f} € 社保，工人到手更多。"
                   "适合用在下次调薪。")
    if total["hours"]["saturday"] and total["taxable"]:
        out.append(f"周六补贴（{total['hours']['saturday']:.1f} 小时）不在 § 3b 范围内，要全额交税和社保。"
                   "下次调薪时，可以把预算更多地放在夜班 / 周日补贴上，而不是周六。")
    return out


# ═════════════════════════════════════════════════════════════════════
#  DATEV / 税务
# ═════════════════════════════════════════════════════════════════════
def _range(period: Optional[str], date_from: Optional[date], date_to: Optional[date]) -> tuple[date, date]:
    if period:
        return _period(period)
    if not (date_from and date_to) or date_to < date_from:
        raise HTTPException(400, "请提供 period 或 date_from/date_to")
    return date_from, date_to


# Invoice tax treatment → settings key of its revenue (Erlös) account in the EXTF export.
DATEV_REVENUE_ACCOUNT_KEYS = {
    "domestic_standard": "datev_revenue_account",
    "domestic_reduced": "datev_revenue_reduced_account",
    "reverse_charge": "datev_revenue_rc_account",
    "intra_community_zero": "datev_revenue_ic_account",
    "export_zero": "datev_revenue_export_account",
    "exempt": "datev_revenue_exempt_account",
    "no_vat": "datev_revenue_no_vat_account",
}


def _invoice_revenue_account(inv: Invoice, s: dict) -> Optional[str]:
    treatment = inv.tax_treatment
    if not treatment or treatment == "customer_default":
        treatment = "reverse_charge" if inv.reverse_charge else "domestic_standard"
    key = DATEV_REVENUE_ACCOUNT_KEYS.get(treatment)
    account = str(s.get(key) or "").strip() if key else ""
    return account or None


def _bookings(db: Session, start: date, end: date, strict_mappings: bool = True,
              scope: Optional[dict] = None) -> tuple[list[dict], dict]:
    """scope (from _datev_scope): only the records of that group company (its own DATEV Mandant), see _datev_owns;
    records without a company are left out when there are several companies and listed by /datev/check."""
    s = settings_store.get_all()
    deb0, kred0 = int(s.get("datev_debitor_start") or 10000), int(s.get("datev_kreditor_start") or 70000)
    sach_len = int(s.get("datev_account_length") or len(str(s.get("datev_revenue_account") or "8400")))
    scoped = bool(scope and scope.get("entity_id") is not None)
    out, counts = [], {"invoices": 0, "supplier_settlements": 0, "skipped_supplier_drafts": 0,
                       "finance_documents": 0, "cash_receipts": 0, "skipped_finance_drafts": 0,
                       "missing_finance_mappings": []}
    unmapped_invoices: list[str] = []
    for inv in db.scalars(select(Invoice).where(Invoice.invoice_no.isnot(None), Invoice.document_type != "proforma",
                                                Invoice.issue_date >= start, Invoice.issue_date <= end,
                                                *_datev_where(scope, Invoice.entity_id))
                          .order_by(Invoice.invoice_no)).all():
        revenue_account = _invoice_revenue_account(inv, s)
        if revenue_account is None:
            unmapped_invoices.append(f"{inv.invoice_no}（{inv.tax_treatment or '-'}）")
            continue
        c = db.get(Customer, inv.customer_id)
        out.append({"amount": inv.gross, "konto": (c.datev_account if c and c.datev_account else deb0 + inv.customer_id),
                    "gegenkonto": revenue_account,
                    "bu": "", "belegdatum": inv.issue_date, "beleg1": inv.invoice_no,
                    "beleg2": inv.due_date.strftime("%d%m%y") if inv.due_date else "", "text": inv.customer_name})
        counts["invoices"] += 1
    counts["unmapped_revenue_invoices"] = unmapped_invoices
    if unmapped_invoices and strict_mappings:
        raise HTTPException(400, "DATEV 导出已停止，以下账单的税务处理未配置收入科目（系统设置 → DATEV "
                                 "datev_revenue_*_account）：" + "、".join(unmapped_invoices))
    vat = float(s.get("vat_rate") or 0)
    package_entity = _datev_package_entities(db) if scoped else {}
    for ss in db.scalars(select(SupplierSettlement)).all():
        p_start, p_end = _period(ss.period)
        if not (start <= p_end and p_start <= end):
            continue
        if scoped and not _datev_owns(scope, _supplier_settlement_entity(db, ss, package_entity)):
            continue
        if ss.status == "draft":
            counts["skipped_supplier_drafts"] += 1
            continue
        net = float(ss.invoice_amount or ss.total_amount or 0)
        out.append({"amount": -_r(net * (1 + vat)), "konto": kred0 + ss.supplier_id, "gegenkonto": s["datev_expense_account"],
                    "bu": s.get("datev_expense_bu") or "", "belegdatum": ss.invoice_date or p_end,
                    "beleg1": ss.invoice_no or ss.settle_no, "beleg2": "", "text": f"{ss.supplier_name} {ss.period}"})
        counts["supplier_settlements"] += 1
    doc_scope = _datev_where(scope, FinanceDocument.entity_id)
    docs = db.scalars(select(FinanceDocument).where(
        FinanceDocument.document_date >= start, FinanceDocument.document_date <= end,
        FinanceDocument.status.in_(("recorded", "paid")), *doc_scope,
    ).order_by(FinanceDocument.document_date, FinanceDocument.id)).all()
    counts["skipped_finance_drafts"] = int(db.scalar(select(func.count(FinanceDocument.id)).where(
        FinanceDocument.document_date >= start, FinanceDocument.document_date <= end,
        FinanceDocument.status == "draft", *doc_scope,
    )) or 0)
    try:
        mapping_rows = validate_datev_finance_mappings(s.get("datev_finance_mappings") or [])
    except ValueError as exc:
        raise HTTPException(400, f"DATEV 财务映射设置无效：{exc}")
    missing = []
    for doc in docs:
        if doc.doc_type == "cash_receipt":
            counts["cash_receipts"] += 1
            counts["finance_documents"] += 1
            if not doc.related_invoice_id:
                missing.append(f"{doc.document_no or doc.id}: cash receipt has no linked invoice; direct cash sales need a separately reviewed revenue mapping")
                continue
            source_invoice = db.get(Invoice, doc.related_invoice_id)
            if (source_invoice is None or source_invoice.kind != "invoice" or
                    source_invoice.status not in {"issued", "paid"} or source_invoice.document_type == "proforma"):
                missing.append(f"{doc.document_no or doc.id}: linked formal invoice is missing or not open/paid")
                continue
            if doc.direction != "receivable" or doc.payment_method not in {"bank_transfer", "cash", "card", "other"}:
                missing.append(f"{doc.document_no or doc.id}: invalid receipt direction or payment method")
                continue
            mapping = datev_finance_mapping(mapping_rows, "cash_receipt", "receivable", "no_vat", 0,
                                            payment_method=doc.payment_method)
            if mapping is None:
                missing.append(f"{doc.document_no or doc.id}: cash_receipt|receivable|no_vat|0|{doc.payment_method}")
                continue
            customer = db.get(Customer, source_invoice.customer_id)
            debtor_account = customer.datev_account if customer and customer.datev_account else deb0 + source_invoice.customer_id
            booking = datev_cash_receipt_booking(
                doc.gross, debtor_account, mapping["account"], doc.document_date,
                doc.document_no or str(doc.id), source_invoice.invoice_no or "", doc.party_name or "",
            )
            account_text, counter_text = str(booking["konto"]), str(booking["gegenkonto"])
            if (any(not value.isascii() or not value.isdigit() or not 0 < int(value) <= 999999999
                    for value in (account_text, counter_text)) or len(account_text) > sach_len + 1 or len(counter_text) > sach_len):
                missing.append(f"{doc.document_no or doc.id}: invalid DATEV debtor or payment account number")
                continue
            out.append(booking)
            continue
        if doc.doc_type not in {"customer_refund", "supplier_invoice", "expense_voucher", "reimbursement_voucher",
                                "commission_invoice", "commission_statement"}:
            continue
        if doc.direction not in {"payable", "receivable"}:
            missing.append(f"{doc.document_no or doc.id}: unsupported direction {doc.direction}")
            continue
        try:
            lines = json.loads(doc.lines or "[]")
        except (TypeError, json.JSONDecodeError):
            missing.append(f"{doc.document_no or doc.id}: invalid line data")
            continue
        grouped: dict[float, float] = defaultdict(float)
        for line in lines:
            try:
                rate = float(line.get("vat_rate") or 0)
                amount = _r(float(line.get("amount") or 0) + float(line.get("vat") or 0))
            except (TypeError, ValueError):
                missing.append(f"{doc.document_no or doc.id}: invalid line amount or VAT")
                grouped = defaultdict(float)
                break
            grouped[rate] = _r(grouped[rate] + amount)
        if not grouped:
            missing.append(f"{doc.document_no or doc.id}: no exportable lines")
            continue
        for rate, gross in grouped.items():
            mapping = datev_finance_mapping(mapping_rows, doc.doc_type, doc.direction, doc.tax_treatment,
                                            rate, doc.category or "", doc.payment_method or "")
            if mapping is None:
                context = f"{doc.doc_type}|{doc.direction}|{doc.tax_treatment}|{rate:g}"
                if doc.category:
                    context += f"|{doc.category.strip()}"
                if doc.doc_type == "customer_refund":
                    context += f"|{doc.payment_method or '付款方式未填'}"
                missing.append(f"{doc.document_no or doc.id}: {context}")
                continue
            if doc.doc_type == "customer_refund":
                source_invoice = db.get(Invoice, doc.related_invoice_id) if doc.related_invoice_id else None
                if source_invoice is None or source_invoice.kind != "invoice" or source_invoice.status != "cancelled":
                    missing.append(f"{doc.document_no or doc.id}: linked invoice is missing")
                    continue
                customer = db.get(Customer, source_invoice.customer_id)
                account = customer.datev_account if customer and customer.datev_account else deb0 + source_invoice.customer_id
                counter_account, amount = mapping["account"], gross
            elif doc.direction == "payable":
                account, counter_account, amount = kred0 + doc.id, mapping["account"], -gross
            else:
                account, counter_account, amount = deb0 + doc.id, mapping["account"], gross
            account_text, counter_text = str(account), str(counter_account)
            if (any(not value.isascii() or not value.isdigit() or not 0 < int(value) <= 999999999
                    for value in (account_text, counter_text)) or len(account_text) > sach_len + 1 or len(counter_text) > sach_len):
                missing.append(f"{doc.document_no or doc.id}: invalid DATEV account number")
                continue
            out.append({"amount": amount, "konto": account_text, "gegenkonto": counter_text,
                        "bu": mapping.get("bu") or "", "belegdatum": doc.document_date,
                        "beleg1": doc.document_no or str(doc.id), "beleg2": doc.source_doc_no or "",
                        "text": f"{doc.party_name} {doc.category or doc.doc_type}"})
        counts["finance_documents"] += 1
    from backend.services.cash import datev_cash_bookings
    cash_rows, cash_missing, counts["cash_entries"] = datev_cash_bookings(db, start, end, s.get("datev_cash_accounts") or {}, kred0)
    if scoped:  # only the cash boxes of this company (entry numbers are unique)
        own_entries, counts["cash_entries"] = _datev_cash_entries(db, start, end, scope)
        cash_rows = [r for r in cash_rows if r.get("beleg1") in own_entries]
        cash_missing = [m for m in cash_missing if m.split(": ", 1)[0] in own_entries]
    out.extend(cash_rows)
    missing.extend(cash_missing)
    counts["missing_finance_mappings"] = sorted(set(missing))
    if missing and strict_mappings:
        sample = "；".join(counts["missing_finance_mappings"][:10])
        extra = f"；另有 {len(counts['missing_finance_mappings']) - 10} 项" if len(counts["missing_finance_mappings"]) > 10 else ""
        raise HTTPException(400, "DATEV 导出已停止，以下财务凭证缺少有效科目/税码映射或数据：" + sample + extra)
    return out, counts


# ── DATEV per group company ─────────────────────────────────────────────────
# Each GmbH is its own client (Mandant) at the tax adviser, with its own payroll and books (§ 238 HGB, § 41 EStG
# Lohnkonto per employer). Payroll or bookings of one company must never be imported into another company's Mandant.
DATEV_PICK_ENTITY = "三家公司在 DATEV 是三个独立客户（Mandant），请先选择公司"
DATEV_NEED_MANDANT = "请在 集团 › 公司资料 填写 DATEV Mandantennummer"


def _datev_scope(db: Session, entity_id: Optional[int]) -> dict:
    """Which group company a DATEV export is for, and its Mandant number.
    More than one active company: entity_id is required and only records of that company count (strict); records
    without a company go into no export and are listed by /datev/check. One active company: its records and the
    ones without a company, with the global Mandant as fallback, as before. No company at all: everything."""
    from backend.models.group import LegalEntity
    from backend.services.group import active_entities
    actives = active_entities(db)
    multi = len(actives) > 1
    entity = None
    if entity_id is not None:
        entity = db.get(LegalEntity, entity_id)
        if entity is None:
            raise HTTPException(404, "公司不存在")
    elif multi:
        raise HTTPException(400, DATEV_PICK_ENTITY)
    elif actives:
        entity = actives[0]
    # strict also for an explicitly chosen company that is not the single active one (e.g. a closed GmbH)
    strict = entity is not None and (multi or not actives or entity.id != actives[0].id)
    mandant = str((entity.datev_mandant_nr if entity else None) or "").strip()
    if not mandant and not strict:
        mandant = str(settings_store.get("datev_mandant_nr") or "").strip()
    return {"entity": entity, "entity_id": entity.id if entity else None, "strict": strict, "multi": multi,
            "mandant": mandant, "code": entity.code if entity else ""}


def _datev_owns(scope: Optional[dict], entity_id: Optional[int]) -> bool:
    """Does a record with this company (None = no company recorded) belong into the export of this scope?"""
    if not scope or scope.get("entity_id") is None:
        return True
    return entity_id == scope["entity_id"] or (entity_id is None and not scope["strict"])


def _datev_where(scope: Optional[dict], column) -> tuple:
    """_datev_owns as SQL conditions on an entity_id column."""
    if not scope or scope.get("entity_id") is None:
        return ()
    if scope["strict"]:
        return (column == scope["entity_id"],)
    return (or_(column.is_(None), column == scope["entity_id"]),)


def _datev_settings(scope: dict) -> dict:
    """Global DATEV settings (Beraternummer, SKR, fiscal year start, account length, wage types) + the company's Mandant."""
    return {**settings_store.get_all(), "datev_mandant_nr": scope["mandant"]}


def _datev_require_mandant(scope: dict) -> None:
    if not scope["mandant"]:
        raise HTTPException(400, DATEV_NEED_MANDANT if scope["entity"] else "请先在系统设置中填写 DATEV Mandantennummer")


def _datev_filename(prefix: str, scope: dict, rest: str) -> str:
    return f"{prefix}_{_safe(scope['code'])}_{rest}" if scope["code"] else f"{prefix}_{rest}"


def _datev_package_entities(db: Session) -> dict:
    from backend.services.group import _package_entity
    return _package_entity(db)


def _supplier_settlement_entity(db: Session, ss: SupplierSettlement, package_entity: dict) -> Optional[int]:
    """The group company the supplier's people worked for: the contracting company of the work packages their
    timesheets were booked on. None when no package is linked or the month was split across companies."""
    ids = {package_entity.get(t.work_package_id) for t in db.scalars(_supplier_statement_timesheets(ss)).all()}
    return ids.pop() if len(ids) == 1 else None


def _datev_cash_entries(db: Session, start: date, end: date, scope: Optional[dict]) -> tuple[set, int]:
    """Entry numbers of the cash book entries in the cash boxes of the scope's company, and how many of them
    are exported (receipts of finance documents are booked from the receipt itself)."""
    from backend.models.cash import CashBox, CashEntry
    rows = db.execute(select(CashEntry.entry_no, CashEntry.category).join(CashBox, CashBox.id == CashEntry.box_id).where(
        CashEntry.entry_date >= start, CashEntry.entry_date <= end, *_datev_where(scope, CashBox.entity_id))).all()
    return {no for no, _ in rows}, sum(1 for _, category in rows if category != "document_receipt")


@router.get("/datev/buchungsstapel")
def datev_export(period: Optional[str] = None, date_from: Optional[date] = None, date_to: Optional[date] = None,
                 entity_id: Optional[int] = Query(None, description="集团公司（多家公司时必填：每家公司一个 DATEV Mandant）"),
                 user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """DATEV Buchungsstapel（EXTF）：已开具账单（应收）+ 已开票/已付供应商结算（应付），按公司（Mandant）分别导出。"""
    _need(user, FIN_ROLES)
    start, end = _range(period, date_from, date_to)
    scope = _datev_scope(db, entity_id)
    s = _datev_settings(scope)
    if not s.get("datev_berater_nr"):
        raise HTTPException(400, "请先在系统设置中填写 DATEV Beraternummer")
    _datev_require_mandant(scope)
    bookings, _ = _bookings(db, start, end, scope=scope)
    return _file(datev_buchungsstapel(s, bookings, start, end),
                 _datev_filename("EXTF_Buchungsstapel", scope, f"{start:%Y%m%d}_{end:%Y%m%d}.csv"),
                 "text/csv; charset=windows-1252")


def _payroll_rows(db: Session, period: str, scope: Optional[dict] = None) -> tuple[list[dict], list[dict]]:
    """Wage-type rows for LODAS / Lohnvorerfassung, built from the payslips of the month, so DATEV gets
    exactly what the payslips show (fixed salary stays in the DATEV master data; late hours are included).
    scope: only that group company's rows (_datev_owns); with several companies, rows without an employer company are in
    no company's export (listed by /datev/check).
    The employer of a row is the employer of the contract in force on its work date (contract_coverage.employer_on), not
    the company recorded on the employee today: an employee who changed employer during the month is one row in each
    company's export, with only that company's days (one employment relationship = one Lohnkonto, § 41 EStG).
    A row already paid on a payslip (every payslip of a closed month, an issued one of an open month) stays with that
    payslip's company (Payslip.timesheet_ids, Payslip.entity_id): a closed or issued month never changes on a re-export,
    even after a contract entered later names another employer for its days. A payslip from before payslips per employer
    (entity_id NULL) names no company: its rows go to the employer of their work date as before, never to the company
    recorded on the employee today (that one changes with the next employer change).
    Like the payslip (_slip_lines), every row is paid under the contract of its own day (payroll_cycle.DayPay): days
    covered by the fixed salary / training allowance give only their variable pay, days paid by the hour (e.g. an
    Aushilfe before the training start) their hours, Grundlohn and MiLoG difference.
    Open month (R-M8): a row already on a non-draft payslip of another month (e.g. the issued slip of the previous month,
    still open) is paid there, never in this month's file too — the same 'held' defence generate_payslips has.
    Closed month (0.16, PNR interim rule): every row of a person whose employer that month is not the current file
    employer, or who had two employers that month, carries pnr_check (_pnr_review); its PNR is the one finance confirmed
    for that month and company, and the LODAS / CSV export refuses until each such row is confirmed."""
    from backend.services.contract_coverage import Employers
    ts, _ = payroll_cycle.payroll_timesheets(db, period)
    closed = payroll_cycle.is_closed(db, period)
    # 0.1b floor pay first: the floor parts and the excess parts are separate lines (floor_*, excess_*), never part of the
    # row's normal hours / piece / gross (as on the payslip, _part_lines)
    split_parts = payroll_cycle.pay_parts(db, period, ts)
    excess_of = {p["id"]: p for p in split_parts["excess"]}
    ts = split_parts["full"] + [t for t in ts if t.id in excess_of]
    floor_parts = split_parts["floor"]
    if ts and not closed:
        held = _held_on_other_payslips(db, period, {t.employee_id for t in ts})
        ts = [t for t in ts if t.id not in held]
    agg: dict[tuple, dict] = {}
    emp_ids = {t.employee_id for t in ts} | {p["employee_id"] for p in floor_parts}
    emps = {e.id: e for e in db.scalars(select(Employee).where(Employee.id.in_(emp_ids))).all()} if emp_ids else {}
    employer = Employers(db, emps)
    paid_by: dict[int, Optional[int]] = {}
    slip_entity: dict[int, Optional[int]] = {}
    if emp_ids:
        settled = () if closed else (Payslip.status != "draft",)
        for s in db.scalars(select(Payslip).where(Payslip.period == period, Payslip.timesheet_ids.is_not(None),
                                                  Payslip.entity_id.is_not(None), *settled)).all():
            slip_entity[s.id] = s.entity_id
            for i in json.loads(s.timesheet_ids or "[]"):
                paid_by[i] = s.entity_id

    def bucket(emp_id: int, owner, e) -> dict:
        return agg.setdefault((emp_id, owner), {
            "hours": 0.0, "piece": 0.0, "bonus": 0.0, "sfn_free": 0.0, "sfn_sv": 0.0, "deduction": 0.0,
            "gross": 0.0, "wh": defaultdict(float), "hourly_rows": [], "salaried": bool(e and payroll_cycle.is_salaried(e)),
            "floor": 0.0, "floor_hours": 0.0, "floor_wh": defaultdict(float), "excess": 0.0, "excess_wh": defaultdict(float)})

    for p in floor_parts:
        day = date.fromisoformat(p["work_date"])
        owner = slip_entity[p["payslip_id"]] if p.get("payslip_id") in slip_entity else employer(p["employee_id"], day)
        a = bucket(p["employee_id"], owner, emps.get(p["employee_id"]))
        a["floor"] += float(p["amount"] or 0)
        a["floor_hours"] += float(p["hours"] or 0)
        a["floor_wh"][p["warehouse_code"]] += float(p["hours"] or 0)
    pay: dict[int, payroll_cycle.DayPay] = {}
    for t in ts:
        e = emps.get(t.employee_id)
        owner = paid_by[t.id] if t.id in paid_by else employer(t.employee_id, t.work_date)
        if t.id in excess_of:
            a = bucket(t.employee_id, owner, e)
            # R3-M5: the rest of the piece / container pay on the piece wage type (the excess line); the KPI premium and
            # the § 3b surcharge on the same wage types as a fully paid row (bonus, SFN tax-free / SV-free)
            x = pay_gate.excess_split(excess_of[t.id])
            a["excess"] += x["piece"]
            a["excess_wh"][t.warehouse_code] += x["piece"] or 0.001
            extra = x["kpi"] + x["taxable_bonus"] + x["tax_free"]
            if extra:
                a["bonus"] += x["kpi"] + x["taxable_bonus"]
                a["sfn_free"] += x["sv_free"]
                a["sfn_sv"] += x["tax_free"] - x["sv_free"]
                a["gross"] += extra
                a["wh"][t.warehouse_code] += 0.0
            continue
        if e is not None and e.id not in pay:
            pay[e.id] = payroll_cycle.DayPay(db, e)
        fixed = e is not None and pay[e.id](t.work_date) != "hourly"
        a = bucket(t.employee_id, owner, e)
        part = split_bonus(t)
        if fixed:  # variable pay only; the fixed salary / allowance is in the DATEV master data
            piece = float(t.amount_piece or 0) if t.settlement_type != "container" else 0.0
            a["piece"] += piece
            a["gross"] += piece + part["taxable"] + float(t.amount_kpi or 0) + part["tax_free"] - float(t.amount_deduction or 0)
        else:
            a["hourly_rows"].append(t)
            a["gross"] += float(t.amount_total or 0)
            if t.settlement_type == "container":
                a["piece"] += float(t.amount_hourly or 0) + float(t.amount_piece or 0)
            else:
                a["hours"] += float(t.hours or 0)
                a["piece"] += float(t.amount_piece or 0)
        a["bonus"] += part["taxable"] + float(t.amount_kpi or 0)
        a["sfn_free"] += part["sv_free"]
        a["sfn_sv"] += part["tax_free"] - part["sv_free"]
        a["deduction"] += float(t.amount_deduction or 0)
        a["wh"][t.warehouse_code] += float(t.hours or 0)
    rows, missing = [], []
    review = _pnr_review(db, period, emps, set(agg), employer) if closed and agg else {}
    for (emp_id, entity_id), a in agg.items():
        e = db.get(Employee, emp_id)
        if e is None or not _datev_owns(scope, entity_id):
            continue
        by_month: dict[str, list] = defaultdict(list)
        for t in a["hourly_rows"]:
            by_month[t.work_date.strftime("%Y-%m")].append(t)
        # allowance up to MiLoG, per employment relationship and month (as on its payslip)
        top_up = sum(_minimum_wage_top_up(db, rs) for rs in by_month.values())
        a["bonus"] += top_up
        gross = a["gross"] + top_up
        r = {"pnr": e.datev_pnr, "emp_no": e.emp_no, "name": e.name, "hours": round(a["hours"], 2), "piece": _r(a["piece"]),
             "bonus": _r(a["bonus"]), "sfn_free": _r(a["sfn_free"]), "sfn_sv": _r(a["sfn_sv"]),
             "deduction": _r(a["deduction"]), "gross": _r(gross), "salaried": a["salaried"],
             "kostenstelle": max(a["wh"], key=a["wh"].get) if a["wh"] else "", "entity_id": entity_id,
             "employee_id": emp_id,
             # 0.1b: separate lines — floor (hourly wage type), excess (piece wage type)
             "floor": _r(a["floor"]), "floor_hours": round(a["floor_hours"], 2),
             "floor_kostenstelle": max(a["floor_wh"], key=a["floor_wh"].get) if a["floor_wh"] else "",
             "excess": _r(a["excess"]),
             "excess_kostenstelle": max(a["excess_wh"], key=a["excess_wh"].get) if a["excess_wh"] else ""}
        r["gross_total"] = _r(r["gross"] + r["floor"] + r["excess"])
        check = review.get((emp_id, entity_id))
        if check is not None:   # 0.16: this company's file uses the PNR finance confirmed for the month
            r["pnr_check"] = check
            if check["confirmed"]:
                r["pnr"] = check["confirmed_pnr"]
        (rows if r["pnr"] else missing).append(r)
    return sorted(rows, key=lambda r: (str(r["pnr"]), r["entity_id"] or 0)), missing


def _held_on_other_payslips(db: Session, period: str, employee_ids: set[int]) -> set[int]:
    """Rows listed on a non-draft payslip of another month (R-M8): paid on that payslip."""
    out: set[int] = set()
    if not employee_ids:
        return out
    for raw in db.scalars(select(Payslip.timesheet_ids).where(
            Payslip.period != period, Payslip.status != "draft", Payslip.timesheet_ids.is_not(None),
            Payslip.employee_id.in_(employee_ids))).all():
        try:
            out |= {int(i) for i in json.loads(raw or "[]")}
        except (TypeError, ValueError):
            continue
    return out


PNR_RULE = ("PNR 临时规则（0.16）：每家公司在 DATEV 是单独的 Mandant，档案上只有一个现在的 PNR。重新导出已锁定月份的 LODAS / CSV 时，"
            "当月雇主不是档案上现在的雇主、或者当月有两个雇主的人，要先由财务确认这家公司这个月用的 PNR（留审计），确认前不能导出。")


def _pnr_review(db: Session, period: str, emps: dict, keys: set, employer) -> dict[tuple, dict]:
    """0.16 (B:0.10, H11): the (employee, company) rows of a closed month whose PNR finance must confirm before the month
    is exported again — the employee's employers that month (contract_coverage of the employed days and the companies of
    the month's rows) are not just the employer on file today (Employee.entity_id): two employers, or one that is not the
    current one. Each entry says why and whether / how it was confirmed (PayrollPnrConfirmation)."""
    from backend.models.group import LegalEntity
    from backend.models.pay_gate import PayrollPnrConfirmation
    owners: dict[int, set] = defaultdict(set)
    for emp_id, x in keys:
        if x is not None:
            owners[emp_id].add(x)
    if not owners:
        return {}
    names = {x.id: x.short_name or x.name for x in db.scalars(select(LegalEntity)).all()}
    label = lambda x: names.get(x) or ("未指定公司" if x is None else f"公司 #{x}")  # noqa: E731
    flagged: dict[tuple, dict] = {}
    for emp_id, xs in owners.items():
        e = emps.get(emp_id)
        if e is None:
            continue
        month = [x for x in employer.over(emp_id, payroll_cycle.employed_days(e, period)) if x is not None]
        employers = month + sorted(xs - set(month))
        if len(employers) > 1:
            reason = f"当月有两个雇主（{' → '.join(label(x) for x in employers)}）"
        elif employers and employers[0] != e.entity_id:
            reason = f"当月雇主是 {label(employers[0])}，档案上现在的雇主是 {label(e.entity_id)}"
        else:
            continue
        for x in sorted(xs):
            flagged[(emp_id, x)] = {
                "employee_id": emp_id, "emp_no": e.emp_no, "name": e.name, "entity_id": x, "entity": label(x),
                "file_pnr": e.datev_pnr, "current_employer": label(e.entity_id),
                "month_employers": [label(y) for y in employers], "reason": reason,
                "confirmed": False, "confirmed_pnr": None, "confirmed_by": None, "confirmed_at": None}
    if flagged:
        for c in db.scalars(select(PayrollPnrConfirmation).where(
                PayrollPnrConfirmation.period == period,
                PayrollPnrConfirmation.employee_id.in_({k[0] for k in flagged}))).all():
            f = flagged.get((c.employee_id, c.entity_id))
            if f is not None:
                f.update(confirmed=True, confirmed_pnr=c.pnr, confirmed_by=c.confirmed_by,
                         confirmed_at=c.confirmed_at.isoformat() if c.confirmed_at else None)
    return flagged


def _pnr_unconfirmed(rows: list[dict]) -> list[dict]:
    return [r["pnr_check"] for r in rows if r.get("pnr_check") and not r["pnr_check"]["confirmed"]]


def _refuse_unconfirmed_pnr(period: str, rows: list[dict]) -> None:
    """0.16: a closed month is not exported again while a PNR to confirm is open in this company's file."""
    todo = _pnr_unconfirmed(rows)
    if todo:
        raise HTTPException(409, {
            "code": "pnr_confirm_first", "people": todo,
            "message": (f"{period} 已锁定，重新导出前要先确认 {len(todo)} 人的 DATEV 人员编号（PNR）："
                        + "；".join(f"{x['name']}（{x['emp_no']}）{x['entity']}：{x['reason']}" for x in todo[:10])
                        + (" 等" if len(todo) > 10 else "")
                        + "。请财务在「DATEV / 税务」页逐人确认这家公司这个月用的 PNR（档案上的 PNR 可能是别的公司的），再导出")})


def _entity_brief(e) -> dict:
    return {"id": e.id, "code": e.code, "name": e.name, "short_name": e.short_name or e.name, "status": e.status,
            "datev_mandant_nr": e.datev_mandant_nr}


def _storno_mismatches(db: Session, start: date, end: date, scope: dict) -> list[str]:
    """Stornos of this company issued in the month that are not the exact negative of their original invoice — those of
    final invoices issued before _storno_lines reversed the advance deduction carry it double-negated (e.g. -4000
    instead of -2000), in their stored amounts and in the Buchungsstapel."""
    out = []
    for st in db.scalars(select(Invoice).where(
            Invoice.kind == "storno", Invoice.cancels_id.is_not(None), Invoice.invoice_no.isnot(None),
            Invoice.issue_date >= start, Invoice.issue_date <= end, *_datev_where(scope, Invoice.entity_id))
            .order_by(Invoice.invoice_no)).all():
        orig = db.get(Invoice, st.cancels_id)
        if orig is None:
            continue
        if abs(float(st.net or 0) + float(orig.net or 0)) > 0.005 or abs(float(st.gross or 0) + float(orig.gross or 0)) > 0.005:
            out.append(f"{st.invoice_no}（冲红 {orig.invoice_no}：冲红净额 {float(st.net or 0):.2f} €，原发票净额 {float(orig.net or 0):.2f} €）")
    return out


def _datev_check_block(db: Session, s: dict, scope: dict, period: str, start: date, end: date,
                       rows_all: list[dict], missing_all: list[dict], finance: bool) -> dict:
    """What one company's DATEV exports for the month would contain, and what is still missing for them.
    Invoice numbers and amounts (the storno warning) only for finance, as in _datev_unassigned: HR may not read invoices."""
    strict, eid = scope["strict"], scope["entity_id"]
    rows = [r for r in rows_all if _datev_owns(scope, r["entity_id"])]
    missing = [r for r in missing_all if _datev_owns(scope, r["entity_id"])]
    _, counts = _bookings(db, start, end, strict_mappings=False, scope=scope)
    settings_missing = [k for k, v in (("datev_berater_nr", s.get("datev_berater_nr")), ("datev_mandant_nr", scope["mandant"])) if not v]
    lodas_missing = [k for k in ("lodas_la_hours",) if not s.get(k)]
    if any(r.get("sfn_free") or r.get("sfn_sv") for r in rows):
        lodas_missing += [k for k in ("lodas_la_sfn_free", "lodas_la_sfn_sv") if not s.get(k)]
    if any(r.get("excess") for r in rows) and not s.get("lodas_la_piece"):   # 0.1b: the excess goes on the piece type
        lodas_missing.append("lodas_la_piece")
    seen: dict[str, int] = defaultdict(int)
    for r in rows:
        seen[str(r["pnr"])] += 1
    mismatched = _storno_mismatches(db, start, end, scope) if finance else []
    warnings = [{
        "kind": "storno_mismatch", "label": "冲红金额与原发票不符，请交税务师核对", "items": mismatched,
        "fix": "冲红发票开具后不能修改（GoBD）。多半是旧版本给结算账单（Schlussrechnung）开的冲红：预付款扣除被取反了两次，"
               "冲红金额和原发票对不上，本月的 Buchungsstapel 里也是这个金额。请把冲红发票和原发票一起交给税务师核对，"
               "由税务师决定在 DATEV 里怎么更正（需确认）。"}] if mismatched else []
    return {"entity": _entity_brief(scope["entity"]) if scope["entity"] else None, "mandant": scope["mandant"],
            "warnings": warnings,
            "strict": strict, "payroll_employees": len(rows) + len(missing),
            "missing_pnr": [{"emp_no": m["emp_no"], "name": m["name"]} for m in missing],
            # 0.16: closed month, a person with another / two employers that month — finance confirms the PNR first
            "pnr_confirm": [r["pnr_check"] for r in rows + missing if r.get("pnr_check")],
            # one PNR twice in the same Mandant would merge two people's wage data in LODAS
            "duplicate_pnr": sorted(p for p, n in seen.items() if n > 1),
            "settings_missing": settings_missing, "lodas_missing": lodas_missing, "bookings": counts,
            "unverified_timesheets": _unverified_payroll_count(db, start, end, eid if strict else None),
            "company_missing": _company_missing(_company(db, eid)),
            "files": {"buchungsstapel": _datev_filename("EXTF_Buchungsstapel", scope, f"{start:%Y%m%d}_{end:%Y%m%d}.csv"),
                      "lodas": _datev_filename("LODAS", scope, f"{period}.txt"),
                      "lohn_csv": _datev_filename("Lohnvorerfassung", scope, f"{period}.csv")}}


def _datev_unassigned(db: Session, start: date, end: date, rows_all: list[dict], missing_all: list[dict],
                      finance: bool) -> dict:
    """Records of the month that belong to no group company: they are in none of the per-company exports."""
    from backend.models.cash import CashBox, CashEntry
    emps = sorted((r for r in rows_all + missing_all if not r["entity_id"]), key=lambda r: str(r["emp_no"]))
    out = {"employees": [{"emp_no": r["emp_no"], "name": r["name"]} for r in emps],
           "invoices": [], "finance_documents": [], "cash_entries": [], "supplier_settlements": [], "warnings": []}
    if emps:
        out["warnings"].append({
            "kind": "employees", "label": "未指定雇主公司", "items": [f"{r['name']}（{r['emp_no']}）" for r in emps],
            "fix": "打开「财务中心 › 工资月 / Zeitkonto」，在「薪资方式」表里给这些员工选「雇主公司」并保存，再回到这里点「重新检查」。"
                   "选好之前，他们不会进入任何一家公司的 LODAS / CSV，税务师那边也就不会给他们算工资。"})
    if not finance:
        return out
    invoices = db.scalars(select(Invoice).where(
        Invoice.entity_id.is_(None), Invoice.invoice_no.isnot(None), Invoice.document_type != "proforma",
        Invoice.issue_date >= start, Invoice.issue_date <= end).order_by(Invoice.invoice_no)).all()
    out["invoices"] = [{"id": i.id, "invoice_no": i.invoice_no, "customer_name": i.customer_name} for i in invoices]
    if invoices:
        out["warnings"].append({
            "kind": "invoices", "label": "账单未指定开票公司", "items": [f"{i.invoice_no} {i.customer_name}" for i in invoices],
            "fix": "已开具的账单不能再改开票公司（GoBD：开具后不可修改）。请和税务师确认这些账单属于哪家公司，由税务师在 DATEV 里手工记账（需确认）。"
                   "以后新建账单时在「甲方账单 › 新建账单」里选「开票公司」。"})
    docs = db.scalars(select(FinanceDocument).where(
        FinanceDocument.entity_id.is_(None), FinanceDocument.status.in_(("recorded", "paid")),
        FinanceDocument.document_date >= start, FinanceDocument.document_date <= end)
        .order_by(FinanceDocument.document_date, FinanceDocument.id)).all()
    out["finance_documents"] = [{"id": d.id, "document_no": d.document_no, "party_name": d.party_name} for d in docs]
    if docs:
        out["warnings"].append({
            "kind": "finance_documents", "label": "费用与票据未指定所属公司", "items": [f"{d.document_no or d.id} {d.party_name}" for d in docs],
            "fix": "已登记的凭证不能修改。请和税务师确认这些凭证属于哪家公司，由税务师在 DATEV 里手工记账（需确认）。"})
    cash = db.execute(select(CashEntry.entry_no, CashBox.code).join(CashBox, CashBox.id == CashEntry.box_id).where(
        CashBox.entity_id.is_(None), CashEntry.category != "document_receipt",
        CashEntry.entry_date >= start, CashEntry.entry_date <= end).order_by(CashEntry.entry_no)).all()
    out["cash_entries"] = [{"entry_no": no, "box": box} for no, box in cash]
    if cash:
        boxes = sorted({box for _, box in cash})
        out["warnings"].append({
            "kind": "cash_entries", "label": "现金箱未指定所属公司", "items": [no for no, _ in cash],
            "fix": f"现金箱 {'、'.join(boxes)} 没有设置所属公司，它们的现金账不进任何一家公司的 Buchungsstapel。"
                   "请管理员给现金箱设置所属公司（现金账页面暂时没有这个选项，需补充），本月这些记录请交税务师手工记账（需确认）。"})
    package_entity = _datev_package_entities(db)
    sups = []
    for ss in db.scalars(select(SupplierSettlement).where(SupplierSettlement.status != "draft")).all():
        p_start, p_end = _period(ss.period)
        if start <= p_end and p_start <= end and _supplier_settlement_entity(db, ss, package_entity) is None:
            sups.append(ss)
    out["supplier_settlements"] = [{"id": ss.id, "settle_no": ss.settle_no, "supplier_name": ss.supplier_name} for ss in sups]
    if sups:
        out["warnings"].append({
            "kind": "supplier_settlements", "label": "供应商结算单分不出公司", "items": [f"{ss.settle_no} {ss.supplier_name}" for ss in sups],
            "fix": "这些结算单的工时没有记在客户合同的工作包上，或者同一个月给几家公司干活，系统判断不出由哪家公司付款。"
                   "请和税务师确认归属后手工记账（需确认）；以后请把供应商人员的工时记到对应的工作包上。"})
    return out


@router.get("/datev/check")
def datev_check(period: str = Query(...),
                entity_id: Optional[int] = Query(None, description="只检查一家公司；不填 = 每家公司一块 + 未指定公司的记录"),
                user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _need(user, PAYROLL_ROLES)
    from backend.models.group import LegalEntity
    from backend.services.group import active_entities
    s = settings_store.get_all()
    start, end = _period(period)
    rows_all, missing_all = _payroll_rows(db, period)
    actives = active_entities(db)
    multi = len(actives) > 1
    finance = user.role in FIN_ROLES
    if entity_id is not None or not multi:
        scopes = [_datev_scope(db, entity_id)]
    else:
        scopes = [_datev_scope(db, e.id) for e in actives]
    blocks = [_datev_check_block(db, s, sc, period, start, end, rows_all, missing_all, finance) for sc in scopes]
    if entity_id is None and actives:
        # A closed GmbH still books and runs payroll for its final months (§ 238 HGB, § 41 EStG). Its records are in no
        # active company's export and not in 'unassigned' (they have a company), so it gets its own block (strict scope)
        # for every month in which it has payroll rows or (for finance) bookings. The active companies come first.
        active_ids = [e.id for e in actives]
        for e in db.scalars(select(LegalEntity).where(LegalEntity.id.not_in(active_ids)).order_by(LegalEntity.id)).all():
            b = _datev_check_block(db, s, _datev_scope(db, e.id), period, start, end, rows_all, missing_all, finance)
            booked = any(b["bookings"].get(k) for k in ("invoices", "supplier_settlements", "finance_documents", "cash_entries",
                                                         "unmapped_revenue_invoices", "missing_finance_mappings"))
            if b["payroll_employees"] or (finance and booked):
                blocks.append(b)
    out = {"period": period, "multi_entity": multi,
           "entities": [_entity_brief(e) for e in db.scalars(select(LegalEntity).order_by(LegalEntity.id)).all()],
           "blocks": blocks,
           "unassigned": _datev_unassigned(db, start, end, rows_all, missing_all, finance) if multi else None,
           "unverified_timesheets": _unverified_payroll_count(db, start, end)}
    if entity_id is not None or not multi:  # one company (or none): the same fields as before at the top level
        out.update({k: blocks[0][k] for k in ("payroll_employees", "missing_pnr", "settings_missing", "lodas_missing",
                                              "bookings", "company_missing", "pnr_confirm")})
    out["pnr_rule"] = PNR_RULE
    return out


class PnrConfirmIn(BaseModel):
    period: str = Field(..., pattern=r"^\d{4}-\d{2}$")
    employee_id: int
    entity_id: int
    pnr: str = Field(..., min_length=1, max_length=10, pattern=r"^[0-9A-Za-z]{1,10}$")
    note: Optional[str] = Field(None, max_length=500)


@router.post("/datev/pnr-confirm")
def confirm_datev_pnr(body: PnrConfirmIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """0.16 PNR 临时规则：财务确认一个人在一家公司（Mandant）一个已锁定月份用的 DATEV 人员编号，之后才能重新导出这个月的
    LODAS / CSV。只对就绪检查列出的人（当月雇主不是档案现雇主，或当月有两个雇主）；同一家公司这个月别人已经用的 PNR 不行。
    可以改（再确认一次），每次留审计。正式的按公司 PNR 在 6.5。"""
    from backend.models.pay_gate import PayrollPnrConfirmation
    _need(user, FIN_ROLES)
    _period(body.period)
    if not payroll_cycle.is_closed(db, body.period):
        raise HTTPException(409, f"{body.period} 还没锁定：PNR 确认只用于重新导出已锁定的月份")
    rows_all, missing_all = _payroll_rows(db, body.period)
    mine = next((r for r in rows_all + missing_all if r["employee_id"] == body.employee_id
                 and r["entity_id"] == body.entity_id and r.get("pnr_check")), None)
    if mine is None:
        raise HTTPException(404, "这个人这个月在这家公司不需要确认 PNR（就绪检查里没有列出）")
    pnr = body.pnr.strip()
    clash = sorted({f"{r['name']}（{r['emp_no']}）" for r in rows_all if r["entity_id"] == body.entity_id
                    and r["employee_id"] != body.employee_id and str(r["pnr"] or "") == pnr})
    if clash:
        raise HTTPException(409, f"PNR {pnr} 在这家公司这个月已经是 {'、'.join(clash)} 的：一个 PNR 在一个账套里只属于一个人")
    check = mine["pnr_check"]
    c = db.scalar(select(PayrollPnrConfirmation).where(
        PayrollPnrConfirmation.period == body.period, PayrollPnrConfirmation.employee_id == body.employee_id,
        PayrollPnrConfirmation.entity_id == body.entity_id))
    before = c.pnr if c is not None else None
    if c is None:
        c = PayrollPnrConfirmation(period=body.period, employee_id=body.employee_id, entity_id=body.entity_id,
                                   pnr=pnr, confirmed_by=user.display_name)
        db.add(c)
    c.pnr, c.file_pnr, c.reason = pnr, check["file_pnr"], check["reason"][:300]
    c.note = (body.note or "").strip()[:500] or None
    c.confirmed_by, c.confirmed_by_user_id, c.confirmed_at = user.display_name, user.id, datetime.utcnow()
    db.flush()
    db.add(AuditLog(username=user.username, user_display=user.display_name, action="datev_pnr_confirmed",
                    target_table="payroll_pnr_confirmations", target_id=str(c.id),
                    detail=(f"{body.period} {check['name']}（{check['emp_no']}）{check['entity']}：PNR {pnr}"
                            f"（档案上现在 {check['file_pnr'] or '—'}" + (f"，之前确认 {before}" if before else "")
                            + f"）；{check['reason']}" + (f"；{c.note}" if c.note else ""))[:500]))
    db.commit()
    return {**check, "confirmed": True, "confirmed_pnr": c.pnr, "confirmed_by": c.confirmed_by,
            "confirmed_at": c.confirmed_at.isoformat()}


@router.get("/datev/lodas")
def datev_lodas(period: str = Query(...),
                entity_id: Optional[int] = Query(None, description="集团公司（多家公司时必填：每家公司一个 DATEV Mandant）"),
                user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """DATEV LODAS ASCII 工资录入数据，按雇主公司（Mandant）分别导出（无 DATEV 人员编号的员工不导出，见 /datev/check）。"""
    _need(user, PAYROLL_ROLES)
    scope = _datev_scope(db, entity_id)
    s = _datev_settings(scope)
    if not (s.get("datev_berater_nr") and s.get("lodas_la_hours")):
        raise HTTPException(400, "请先在系统设置中填写 DATEV Beraternummer 与 LODAS Lohnart（至少工时）")
    _datev_require_mandant(scope)
    rows, missing = _payroll_rows(db, period, scope)
    _refuse_unconfirmed_pnr(period, rows + missing)   # 0.16: closed month, PNR of a person with another / two employers
    if any(r.get("excess") for r in rows) and not str(s.get("lodas_la_piece") or "").strip():
        raise HTTPException(400, "这个月有计件 / 卸柜行数量确认后的超出部分（先发保底，0.1b），要用计件的 LODAS Lohnart："
                                 "请先在系统设置里填 lodas_la_piece（和税务师确认），否则这部分工资进不了 LODAS")
    return _file(_lodas_with_parts(s, period, rows), _datev_filename("LODAS", scope, f"{period}.txt"),
                 "text/plain; charset=windows-1252")


FLOOR_CSV_LABEL = "Sockellohn Stück-/Containerarbeit (Menge noch nicht bestätigt)"
EXCESS_CSV_LABEL = "Mehrbetrag Stück-/Containerlohn (Menge bestätigt, über dem Sockellohn)"


def _lodas_with_parts(s: dict, period: str, rows: list[dict]) -> bytes:
    """0.1b: the LODAS file with the floor and the excess of quantity rows as lines of their own, after the normal lines:
    the floor as an amount (Bearbeitungsschlüssel 4) on the hourly wage type (lodas_la_hours), the excess as an amount on
    the piece wage type (lodas_la_piece). Neither is in the person's normal hours / piece lines (no double count). The
    tax adviser confirms the Lohnarten (and whether the hourly one takes an amount)."""
    main = lodas_ascii(s, period, rows)
    floor_rows = [{"pnr": r["pnr"], "piece": r["floor"], "kostenstelle": r.get("floor_kostenstelle") or ""}
                  for r in rows if r.get("floor")]
    excess_rows = [{"pnr": r["pnr"], "piece": r["excess"], "kostenstelle": r.get("excess_kostenstelle") or ""}
                   for r in rows if r.get("excess")]

    def movements(data: bytes) -> list[str]:
        lines = data.decode("cp1252").split("\r\n")
        return [x for x in lines[lines.index("[Bewegungsdaten]") + 1:] if x.strip()] if "[Bewegungsdaten]" in lines else []

    extra: list[str] = []
    if floor_rows:
        extra += movements(lodas_ascii({**s, "lodas_la_piece": s.get("lodas_la_hours")}, period, floor_rows))
    if excess_rows:
        extra += movements(lodas_ascii(s, period, excess_rows))
    if not extra:
        return main
    return main + ("* 0.1b Sockellohn (Lohnart Stunden, Betrag) / Mehrbetrag Stücklohn (Lohnart Stück, Betrag)\r\n"
                   + "\r\n".join(extra) + "\r\n").encode("cp1252", errors="replace")


@router.get("/datev/lohn-csv")
def payroll_csv(period: str = Query(...),
                entity_id: Optional[int] = Query(None, description="集团公司（多家公司时必填）"),
                user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """通用工资录入 CSV（DATEV Lohn und Gehalt / 其他工资软件 / 税务师手工录入），按雇主公司分别导出。"""
    _need(user, PAYROLL_ROLES)
    scope = _datev_scope(db, entity_id)
    rows, missing = _payroll_rows(db, period, scope)
    _refuse_unconfirmed_pnr(period, rows + missing)   # 0.16: the CSV carries the PNR column too
    buf = io.StringIO()
    buf.write("﻿")
    w = csv.writer(buf, delimiter=";")
    w.writerow(["Personalnummer DATEV", "Pers.-Nr.", "Name", "Zeitraum", "Stunden", "Stück-/Containerlohn", "Zulagen/Prämien (stpfl.)",
                "SFN § 3b steuer-/SV-frei", "SFN § 3b steuerfrei, SV-pflichtig",
                "Abzüge", "Brutto lt. Zeiterfassung", "Kostenstelle", "Zeile"])
    num = lambda v: f"{float(v or 0):.2f}".replace(".", ",")  # noqa: E731
    keys = ("hours", "piece", "bonus", "sfn_free", "sfn_sv", "deduction", "gross")
    for r in rows + missing:
        if any(r[k] for k in keys) or not (r.get("floor") or r.get("excess")):
            w.writerow([r["pnr"] or "", r["emp_no"], r["name"], period, *[num(r[k]) for k in keys], r["kostenstelle"], ""])
        # 0.1b: the floor (hours, amount) and the excess (piece amount) of quantity rows, each a line of its own
        if r.get("floor"):
            w.writerow([r["pnr"] or "", r["emp_no"], r["name"], period, num(r["floor_hours"]), num(0), num(0), num(0), num(0),
                        num(0), num(r["floor"]), r.get("floor_kostenstelle") or "", FLOOR_CSV_LABEL])
        if r.get("excess"):
            w.writerow([r["pnr"] or "", r["emp_no"], r["name"], period, num(0), num(r["excess"]), num(0), num(0), num(0),
                        num(0), num(r["excess"]), r.get("excess_kostenstelle") or "", EXCESS_CSV_LABEL])
    return _file(buf.getvalue().encode("utf-8"), _datev_filename("Lohnvorerfassung", scope, f"{period}.csv"), "text/csv; charset=utf-8")


# ── UStVA per group company ─────────────────────────────────────────────────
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


# warning kind → (record kind, voucher direction or None, label, tax label). Vouchers are split by direction: a receivable
# commission statement carries output tax, a payable voucher input tax (or the § 13b tax, owed and deducted alike)
_USTVA_UNASSIGNED = {
    "invoice": ("invoice", None, "账单未指定开票公司", "销项税"),
    "document": ("document", "payable", "进项凭证未指定所属公司", "进项税 / § 13b 税"),
    "document_receivable": ("document", "receivable", "应收佣金结算单未指定所属公司", "销项税"),
    "supplier_settlement": ("supplier_settlement", None, "供应商结算单分不出公司", "进项税"),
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


@router.get("/tax/ustva")
def ustva(period: str = Query(...),
          entity_id: Optional[int] = Query(None, description="集团公司（多家公司且没有增值税 Organschaft 时必填：每家 GmbH 单独申报）"),
          user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """增值税预申报预估（UStVA），按公司：每家 GmbH 单独申报（§ 2 Abs. 1、§ 18 UStG），集团内部发票和其他账单一样计税。
    已成立增值税 Organschaft（§ 2 Abs. 2 Nr. 2 UStG；设置 intercompany_tax_treatment = no_vat）时可以不选公司：
    集团合计 = Organträger 的申报，集团公司之间的内部发票（Innenumsätze）不计入。没有公司的记录列在 warnings 里。"""
    _need(user, FIN_ROLES)
    from backend.services.group import active_entities, roles_of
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

