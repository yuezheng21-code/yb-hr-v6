"""政策变更联动：最低工资（或已配置的集体合同工资底线）上调时，提前算出影响并准备好所有后续动作。

数据来源：minimum_wage_rules（按生效日期；DE_GENERAL 总是适用，其他范围如 GVP_EG1 在系统设置
minimum_wage_scopes 里启用，取最高的那条）。新政策只需要在「最低工资规则」里登记一条，其余全部自动跟随。

影响（impact）：
  · 按小时计薪的员工：时薪或合同时薪低于新底线 → 需要调薪（走现有调薪审批：两人审批，生效日自动执行，
    同步员工时薪、生效合同、薪酬记录）+ 书面通知 / 补充协议（模板 AENDERUNG_MINDESTLOHN，§ 3 NachwG）
  · 固定月薪员工：月薪 < 新底线 × 合同周工时 × 13/3 → 需要调整月薪（在「薪资方式」里改）+ 通知
  · Minijob：合同月工时 × 新时薪 > 新的 Minijob 上限（= 最低工资 × 130 / 3，向上取整）→ 减少工时或转为正式雇佣
  · 计件 / 卸柜结算的员工：单价不变，每月自动补足最低工资差额；提示复核单价
  · 客户价格：仓库对客户的小时价相对新成本价的利润率低于目标 → 需要和客户谈调价
  · 系统设置：报价用的 P1 时薪低于新底线 → 需要更新
提醒：生效前 90 / 60 / 30 / 14 / 7 / 1 天，给人事、财务、管理员发站内消息（每个节点只发一次）。
"""
from __future__ import annotations

import json
import math
from datetime import date, timedelta
from typing import Optional

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from backend.models.employee import Employee
from backend.models.hr_management import MinimumWageRule
from backend.models.personnel import DocTemplate, EmployeeContract, EmployeeDocument, PersonnelApproval
from backend.models.warehouse import Warehouse
from backend.services import settings_store
from backend.services.labor_law import minimum_wage_floor, minimum_wage_scopes

REMIND_DAYS = (90, 60, 30, 14, 7, 1)
TEMPLATE_CODE = "AENDERUNG_MINDESTLOHN"


def minijob_limit(floor: float) -> int:
    """Geringfügigkeitsgrenze (§ 8 Abs. 1a SGB IV): Mindestlohn × 130 / 3, auf volle Euro aufgerundet."""
    return math.ceil(round(floor * 130 / 3, 6))


def _de(v: float) -> str:
    return f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def upcoming_changes(db: Session, today: date, horizon_days: int = 400) -> list[dict]:
    """Dates within the horizon on which the applicable floor rises."""
    scopes = minimum_wage_scopes()
    dates = set(db.scalars(select(MinimumWageRule.effective_from).where(
        MinimumWageRule.scope.in_(scopes), MinimumWageRule.effective_from > today,
        MinimumWageRule.effective_from <= today + timedelta(days=horizon_days))).all())
    out = []
    for d in sorted(dates):
        new, old = minimum_wage_floor(db, d), minimum_wage_floor(db, d - timedelta(days=1))
        if new > old + 0.001:
            rules = db.scalars(select(MinimumWageRule).where(MinimumWageRule.scope.in_(scopes), MinimumWageRule.effective_from == d)).all()
            out.append({"effective_from": d, "old_floor": old, "new_floor": new, "days_left": (d - today).days,
                        "scopes": [r.scope for r in rules], "source_url": next((r.source_url for r in rules if r.source_url), None),
                        "old_minijob_limit": minijob_limit(old), "new_minijob_limit": minijob_limit(new)})
    return out


def _contract(db: Session, emp_id: int) -> Optional[EmployeeContract]:
    return db.scalar(select(EmployeeContract).where(EmployeeContract.employee_id == emp_id, EmployeeContract.status == "active")
                     .order_by(EmployeeContract.start_date.desc(), EmployeeContract.id.desc()))


def _approval(db: Session, emp_id: int, effective: date) -> Optional[PersonnelApproval]:
    for a in db.scalars(select(PersonnelApproval).where(
            PersonnelApproval.employee_id == emp_id, PersonnelApproval.approval_type == "salary",
            PersonnelApproval.status.in_(["pending", "requested", "approved", "scheduled", "executed"]))).all():
        p = json.loads(a.payload or "{}")
        if p.get("effective_date") == effective.isoformat():
            return a
    return None


def _document(db: Session, emp_id: int, effective: date) -> Optional[EmployeeDocument]:
    tpl = db.scalar(select(DocTemplate.id).where(DocTemplate.code == TEMPLATE_CODE))
    if not tpl:
        return None
    for d in db.scalars(select(EmployeeDocument).where(EmployeeDocument.employee_id == emp_id, EmployeeDocument.template_id == tpl,
                                                       EmployeeDocument.is_deleted == False)).all():  # noqa: E712
        if effective.strftime("%d.%m.%Y") in (d.title or ""):
            return d
    return None


def impact(db: Session, effective: date) -> dict:
    new, old = minimum_wage_floor(db, effective), minimum_wage_floor(db, effective - timedelta(days=1))
    s = settings_store.get_all()
    employees = db.scalars(select(Employee).where(Employee.status == "active", Employee.source_type == "own",
                                                  or_(Employee.leave_date.is_(None), Employee.leave_date >= effective))
                           .order_by(Employee.name)).all()
    hourly, salaried, minijob, piece = [], [], [], []
    for e in employees:
        c = _contract(db, e.id)
        base = {"employee_id": e.id, "name": e.name, "emp_no": e.emp_no, "contract_no": c.contract_no if c else None}
        if (e.pay_type or "hourly") == "salary" and e.monthly_salary:
            weekly = float(c.weekly_hours) if c and c.weekly_hours else float(e.weekly_hours or 40)
            minimum = round(new * weekly * 13 / 3, 2)
            if float(e.monthly_salary) < minimum - 0.004:
                salaried.append({**base, "monthly_salary": e.monthly_salary, "weekly_hours": weekly, "minimum_salary": minimum,
                                 "document_id": (d.id if (d := _document(db, e.id, effective)) else None)})
            continue
        rate = float(e.hourly_rate or 0)
        crate = float(c.hourly_rate or 0) if c else 0.0
        if (e.settlement_type or "hourly") in {"piece", "container"}:
            piece.append({**base, "settlement_type": e.settlement_type})
        if rate < new - 0.004 or (c and crate and crate < new - 0.004):
            a = _approval(db, e.id, effective)
            d = _document(db, e.id, effective)
            hourly.append({**base, "hourly_rate": rate or None, "contract_rate": crate or None, "new_rate": new,
                           "approval_id": a.id if a else None, "approval_status": a.status if a else None,
                           "document_id": d.id if d else None})
        if c and c.contract_type == "minijob":
            hours_month = float(c.weekly_hours or 0) * 13 / 3
            pay = round(hours_month * max(rate, crate, new), 2)
            limit = minijob_limit(new)
            if pay > limit:
                minijob.append({**base, "monthly_hours": round(hours_month, 2), "monthly_pay": pay, "limit": limit,
                                "max_hours": math.floor(limit / new * 100) / 100})
    factor = 1 + float(s.get("social_rate") or 0) + float(s.get("vacation_rate") or 0) + float(s.get("sick_rate") or 0)
    cost = round(new * factor, 2)
    target = float(s.get("default_margin") or 0.2)
    prices = []
    for w in db.scalars(select(Warehouse).where(Warehouse.status == "active", Warehouse.rate_hourly.is_not(None))).all():
        price = float(w.rate_hourly or 0)
        margin = (price - cost) / price if price else -1
        if margin < target - 0.0001:
            prices.append({"warehouse_code": w.code, "name": w.name, "price": price, "cost": cost,
                           "margin": round(margin, 3), "suggested_price": round(cost / (1 - target), 2)})
    settings_issues = []
    if float(s.get("p1_hourly_rate") or 0) < new:
        settings_issues.append({"key": "p1_hourly_rate", "value": s.get("p1_hourly_rate"), "required": new,
                                "label": "报价计算用的 P1 时薪低于新最低工资"})
    return {
        "effective_from": effective, "old_floor": old, "new_floor": new, "cost_per_hour": cost, "cost_factor": round(factor, 3),
        "target_margin": target, "old_minijob_limit": minijob_limit(old), "new_minijob_limit": minijob_limit(new),
        "hourly": hourly, "salaried": salaried, "minijob": minijob, "piece": piece, "prices": prices, "settings": settings_issues,
        "open": {"approvals": sum(1 for h in hourly if not h["approval_id"]),
                 "documents": sum(1 for h in hourly + salaried if not h["document_id"]),
                 "minijob": len(minijob), "prices": len(prices), "settings": len(settings_issues)},
    }


def prepare(db: Session, effective: date, user, employee_ids: Optional[list[int]] = None) -> dict:
    """For every affected hourly employee: a salary approval for the effective date (if none yet) and the written
    notice / amendment in the personnel file; for salaried staff the notice. Approval itself stays with a second person."""
    from backend.routers.personnel import _event, _request_approval
    from backend.services.doc_render import build_context, fill, to_docx
    from backend.services.file_store import store_bytes

    data = impact(db, effective)
    tpl = db.scalar(select(DocTemplate).where(DocTemplate.code == TEMPLATE_CODE, DocTemplate.is_active == True))  # noqa: E712
    s = settings_store.get_all()
    made = {"approvals": 0, "documents": 0, "skipped": []}
    anlass = (f"Anpassung des gesetzlichen Mindestlohns bzw. des anwendbaren Mindest-/Tarifentgelts auf "
              f"{_de(data['new_floor'])} EUR brutto je Stunde ab {effective:%d.%m.%Y}")

    def document(emp: Employee, contract, neue: str, bisher: str, approval_id: Optional[int]) -> None:
        if tpl is None or _document(db, emp.id, effective):
            return
        ctx = build_context(emp, contract, s)
        text, missing = fill(tpl.body, ctx, {"anlass": anlass, "gueltig_ab": effective.strftime("%d.%m.%Y"),
                                             "neue_verguetung": neue, "bisherige_verguetung": bisher})
        if missing:
            made["skipped"].append({"employee_id": emp.id, "name": emp.name, "missing": missing})
            return
        title = f"Vergütungsänderung ab {effective:%d.%m.%Y} – {emp.name}"
        blob = store_bytes(db, to_docx(text, title), f"{TEMPLATE_CODE}_{emp.emp_no}_{effective:%Y%m%d}.docx", None, user.display_name)
        db.add(EmployeeDocument(employee_id=emp.id, category="amendment", title=title, file_id=blob.id, source="generated",
                                template_id=tpl.id, approval_id=approval_id, uploaded_by=user.display_name,
                                notes=f"模板 {tpl.code} v{tpl.version}（最低工资联动）"))
        made["documents"] += 1

    wanted = set(employee_ids or [])
    for row in data["hourly"]:
        if wanted and row["employee_id"] not in wanted:
            continue
        emp = db.get(Employee, row["employee_id"])
        contract = _contract(db, emp.id)
        approval = db.get(PersonnelApproval, row["approval_id"]) if row["approval_id"] else None
        if approval is None:
            approval = _request_approval(db, emp, "salary", {
                "new_rate": data["new_floor"], "effective_date": effective.isoformat(),
                "reason": f"最低工资联动：{effective:%d.%m.%Y} 起 {_de(data['new_floor'])} €/h（原 {_de(row['hourly_rate'] or 0)} €/h）",
                "source": "wage_policy"}, user)
            made["approvals"] += 1
        bisher = _de(row["contract_rate"] or row["hourly_rate"] or 0) + " EUR brutto je Stunde"
        document(emp, contract, f"{_de(data['new_floor'])} EUR brutto je Stunde", bisher, approval.id)
    for row in data["salaried"]:
        if wanted and row["employee_id"] not in wanted:
            continue
        emp = db.get(Employee, row["employee_id"])
        document(emp, _contract(db, emp.id), f"{_de(row['minimum_salary'])} EUR brutto monatlich",
                 f"{_de(row['monthly_salary'])} EUR brutto monatlich", None)
    db.commit()
    return made


def remind_due(db: Session) -> int:
    """Hourly job: one message per milestone (90 … 1 days before) with what is still open."""
    from backend.models.message import SystemMessage
    from backend.services.access import business_date
    today = business_date()
    sent = 0
    for ch in upcoming_changes(db, today, horizon_days=max(REMIND_DAYS)):
        milestone = next((m for m in REMIND_DAYS if ch["days_left"] <= m), None)
        if milestone is None:
            continue
        subject = f"最低工资 {ch['effective_from']:%d.%m.%Y} 起 {_de(ch['new_floor'])} €：还剩 {milestone} 天内"
        if db.scalar(select(SystemMessage.id).where(SystemMessage.subject == subject[:200])):
            continue
        data = impact(db, ch["effective_from"])
        o = data["open"]
        if not any(o.values()):
            continue
        body = (f"{ch['effective_from']:%d.%m.%Y} 起最低工资从 {_de(ch['old_floor'])} € 调整为 {_de(ch['new_floor'])} €/小时"
                f"（Minijob 上限 {ch['old_minijob_limit']} → {ch['new_minijob_limit']} €）。还没处理的：\n"
                f"· 需要调薪审批：{o['approvals']} 人\n· 需要书面通知 / 补充协议：{o['documents']} 份\n"
                f"· Minijob 会超过上限：{o['minijob']} 人\n· 客户价格利润率低于目标：{o['prices']} 个仓库\n"
                f"· 系统设置：{o['settings']} 项\n请到「人事 › 政策变更」一键准备。")
        for role in ("hr", "fin", "admin"):
            db.add(SystemMessage(sender="system", sender_display="政策变更", recipient_role=role, subject=subject[:200],
                                 body=body, msg_type="notice", priority="high" if milestone <= 30 else "normal"))
        sent += 1
    if sent:
        db.commit()
    return sent
