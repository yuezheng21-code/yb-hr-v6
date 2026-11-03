"""政策变更联动：最低工资（或已配置的集体合同工资底线）上调时，提前算出影响并准备好所有后续动作。

数据来源：minimum_wage_rules（按生效日期；DE_GENERAL 总是适用，其他「所有人」范围在系统设置 minimum_wage_scopes
里启用，取最高的那条；「仅派遣」的规则只给 Rental 579 的派遣员工、受雇期间每天适用：派遣工资下限 DE_AUEG_LPUG 每个
派遣员工都适用，GVP 工资等级 GVP_<等级> 只适用于本人等级相同的人；职级没有对应 GVP 规则的派遣员工按最低的 GVP 等级
（入门等级）算，并在影响清单里列为「职级未对应 GVP 等级」，见 labor_law.minimum_wage_floor）。
新政策只需要在「最低工资规则」里登记一条，其余全部自动跟随。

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
from backend.models.domain import WorkPackage
from backend.models.warehouse import Warehouse
from backend.services import settings_store
from backend.services.cost_calculator import employer_cost_factor
from backend.services.labor_law import gvp_grade_unmatched, minimum_wage_floor, minimum_wage_scopes

REMIND_DAYS = (90, 60, 30, 14, 7, 1)
TEMPLATE_CODE = "AENDERUNG_MINDESTLOHN"


def minijob_limit(floor: float) -> int:
    """Geringfügigkeitsgrenze (§ 8 Abs. 1a SGB IV): Mindestlohn × 130 / 3, auf volle Euro aufgerundet."""
    return math.ceil(round(floor * 130 / 3, 6))


def _de(v: float) -> str:
    return f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _relevant(scopes):
    """Rules that matter: general ones in an enabled scope, and every AÜG-only rule."""
    return or_(MinimumWageRule.applies_to == "aueg",
               (MinimumWageRule.scope.in_(scopes)) & or_(MinimumWageRule.applies_to.is_(None), MinimumWageRule.applies_to == "all"))


def aueg_floor(db: Session, on: date) -> float:
    """The highest floor any agency worker of Rental 579 can have that day: the general floor or a higher AÜG-only rule
    (the Lohnuntergrenze, or the highest GVP grade). Only for spotting a rise and for the cost check of AÜG sites — the
    floor of one person is labor_law.minimum_wage_floor (Lohnuntergrenze for all, a GVP grade only for that grade)."""
    rates = db.scalars(select(MinimumWageRule.hourly_rate).where(
        MinimumWageRule.applies_to == "aueg", MinimumWageRule.effective_from <= on,
        or_(MinimumWageRule.effective_until.is_(None), MinimumWageRule.effective_until >= on))).all()
    return max([minimum_wage_floor(db, on), *rates])


def _aueg_rises(db: Session, d: date) -> list[tuple[str, float, float]]:
    """(scope, rate the day before, new rate) of every AÜG-only rule starting on d that raises its own scope (a new scope:
    against the general floor of the day before). Per scope, because since people-7 each scope has its own people: the
    Lohnuntergrenze rising under an unchanged higher GVP grade still affects everyone below it."""
    prev = d - timedelta(days=1)
    out = []
    for r in db.scalars(select(MinimumWageRule).where(MinimumWageRule.applies_to == "aueg",
                                                      MinimumWageRule.effective_from == d)).all():
        before = db.scalar(select(MinimumWageRule.hourly_rate).where(
            MinimumWageRule.applies_to == "aueg", MinimumWageRule.scope == r.scope, MinimumWageRule.effective_from <= prev,
            or_(MinimumWageRule.effective_until.is_(None), MinimumWageRule.effective_until >= prev))
            .order_by(MinimumWageRule.effective_from.desc()).limit(1))
        before = float(before) if before is not None else minimum_wage_floor(db, prev)
        if float(r.hourly_rate) > before + 0.001:
            out.append((r.scope, before, float(r.hourly_rate)))
    return out


def upcoming_changes(db: Session, today: date, horizon_days: int = 400) -> list[dict]:
    """Dates within the horizon on which the statutory floor (everyone) or an AÜG-only floor (Rental 579's agency workers:
    the Lohnuntergrenze, a GVP grade) rises."""
    scopes = minimum_wage_scopes()
    dates = set(db.scalars(select(MinimumWageRule.effective_from).where(
        _relevant(scopes), MinimumWageRule.effective_from > today,
        MinimumWageRule.effective_from <= today + timedelta(days=horizon_days))).all())
    out = []
    for d in sorted(dates):
        prev = d - timedelta(days=1)
        new, old = minimum_wage_floor(db, d), minimum_wage_floor(db, prev)
        rises = _aueg_rises(db, d)
        if rises:   # the highest rising one is named (subject, page); every rising scope is listed
            _, a_old, a_new = max(rises, key=lambda x: x[2])
        else:
            a_new, a_old = aueg_floor(db, d), aueg_floor(db, prev)
        aueg_change = bool(rises) or a_new > a_old + 0.001
        if new > old + 0.001 or aueg_change:
            rules = db.scalars(select(MinimumWageRule).where(_relevant(scopes), MinimumWageRule.effective_from == d)).all()
            out.append({"effective_from": d, "old_floor": old, "new_floor": new, "aueg_old_floor": a_old, "aueg_new_floor": a_new,
                        "aueg_rises": [{"scope": sc, "old": o, "new": n} for sc, o, n in rises],
                        "general_change": new > old + 0.001, "aueg_change": aueg_change, "days_left": (d - today).days,
                        "scopes": [f"{r.scope}{' (nur AÜ)' if r.applies_to == 'aueg' else ''}" for r in rules],
                        "source_url": next((r.source_url for r in rules if r.source_url), None),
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
    a_new = aueg_floor(db, effective)
    s = settings_store.get_all()
    employees = db.scalars(select(Employee).where(Employee.status == "active", Employee.source_type == "own",
                                                  or_(Employee.leave_date.is_(None), Employee.leave_date >= effective))
                           .order_by(Employee.name)).all()
    hourly, salaried, minijob, piece, grade_unmatched = [], [], [], [], []
    for e in employees:
        c = _contract(db, e.id)
        floor = minimum_wage_floor(db, effective, e.id)  # Rental 579: Lohnuntergrenze every day, GVP the own grade
        basis = "GVP/Tarif (AÜ)" if floor > new + 0.001 else "MiLoG"
        # R-P4: an agency worker whose grade has no GVP_<grade> rule gets the entry grade (lowest GVP rule) as floor —
        # listed so HR sets the person's EG grade (a higher real grade would otherwise be paid at the entry grade)
        unmatched = gvp_grade_unmatched(db, effective, e.id)
        if unmatched:
            basis = f"{basis} · 职级未对应 GVP 等级"
            grade_unmatched.append({"employee_id": e.id, "name": e.name, "emp_no": e.emp_no, "grade": e.grade,
                                    "floor": floor, "label": "职级未对应 GVP 等级",
                                    "hint": "按 GVP 入门等级算底线；请在员工档案里把职级改成对应的 EG 等级"})
        base = {"employee_id": e.id, "name": e.name, "emp_no": e.emp_no, "contract_no": c.contract_no if c else None, "basis": basis}
        if (e.pay_type or "hourly") == "salary" and e.monthly_salary:
            weekly = float(c.weekly_hours) if c and c.weekly_hours else float(e.weekly_hours or 40)
            minimum = round(floor * weekly * 13 / 3, 2)
            if float(e.monthly_salary) < minimum - 0.004:
                salaried.append({**base, "monthly_salary": e.monthly_salary, "weekly_hours": weekly, "minimum_salary": minimum,
                                 "document_id": (d.id if (d := _document(db, e.id, effective)) else None)})
            continue
        rate = float(e.hourly_rate or 0)
        crate = float(c.hourly_rate or 0) if c else 0.0
        if (e.settlement_type or "hourly") in {"piece", "container"}:
            piece.append({**base, "settlement_type": e.settlement_type})
        if rate < floor - 0.004 or (c and crate and crate < floor - 0.004):
            a = _approval(db, e.id, effective)
            d = _document(db, e.id, effective)
            hourly.append({**base, "hourly_rate": rate or None, "contract_rate": crate or None, "new_rate": floor,
                           "approval_id": a.id if a else None, "approval_status": a.status if a else None,
                           "document_id": d.id if d else None})
        if c and c.contract_type == "minijob":
            hours_month = float(c.weekly_hours or 0) * 13 / 3
            pay_rate = max(rate, crate, floor)
            pay = round(hours_month * pay_rate, 2)
            limit = minijob_limit(new)  # the Minijob limit follows the statutory minimum wage only
            if pay > limit:
                minijob.append({**base, "monthly_hours": round(hours_month, 2), "monthly_pay": pay, "limit": limit,
                                "max_hours": math.floor(limit / pay_rate * 100) / 100})
    factor = employer_cost_factor()
    cost = round(new * factor, 2)
    target = float(s.get("default_margin") or 0.2)
    aueg_sites = set(db.scalars(select(WorkPackage.warehouse_code).where(
        WorkPackage.delivery_model == "aueg", WorkPackage.status.in_(["draft", "active", "paused"]),
        WorkPackage.effective_from <= effective,
        or_(WorkPackage.effective_until.is_(None), WorkPackage.effective_until >= effective))).all())
    prices = []
    for w in db.scalars(select(Warehouse).where(Warehouse.status == "active", Warehouse.rate_hourly.is_not(None))).all():
        # sites with AÜG work: the agency workers' tariff floor is the wage cost; Werkvertrag sites: MiLoG
        site_floor = a_new if w.code in aueg_sites else new
        site_cost = round(site_floor * factor, 2)
        price = float(w.rate_hourly or 0)
        margin = (price - site_cost) / price if price else -1
        if margin < target - 0.0001:
            prices.append({"warehouse_code": w.code, "name": w.name, "price": price, "cost": site_cost,
                           "basis": "GVP/Tarif (AÜ)" if w.code in aueg_sites and a_new > new + 0.001 else "MiLoG",
                           "margin": round(margin, 3), "suggested_price": round(site_cost / (1 - target), 2)})
    settings_issues = []
    if float(s.get("p1_hourly_rate") or 0) < new:
        settings_issues.append({"key": "p1_hourly_rate", "value": s.get("p1_hourly_rate"), "required": new,
                                "label": "报价计算用的 P1 时薪低于新最低工资"})
    return {
        "effective_from": effective, "old_floor": old, "new_floor": new, "aueg_new_floor": a_new,
        "cost_per_hour": cost, "cost_factor": round(factor, 3),
        "target_margin": target, "old_minijob_limit": minijob_limit(old), "new_minijob_limit": minijob_limit(new),
        "hourly": hourly, "salaried": salaried, "minijob": minijob, "piece": piece, "prices": prices, "settings": settings_issues,
        "grade_unmatched": grade_unmatched,
        "open": {"approvals": sum(1 for h in hourly if not h["approval_id"]),
                 "documents": sum(1 for h in hourly + salaried if not h["document_id"]),
                 "minijob": len(minijob), "prices": len(prices), "settings": len(settings_issues),
                 "grade_unmatched": len(grade_unmatched)},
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
    def anlass(basis: str, rate: float) -> str:
        what = ("Anpassung des Tarifentgelts nach den Tarifverträgen der Zeitarbeit (GVP–DGB) für die Zeit der Überlassung"
                if basis.startswith("GVP") else "Anpassung des gesetzlichen Mindestlohns (Mindestlohnanpassungsverordnung)")
        return f"{what} auf {_de(rate)} EUR brutto je Stunde ab {effective:%d.%m.%Y}"

    def document(emp: Employee, contract, neue: str, bisher: str, approval_id: Optional[int], basis: str, rate: float) -> None:
        if tpl is None or _document(db, emp.id, effective):
            return
        ctx = build_context(emp, contract, s)
        text, missing = fill(tpl.body, ctx, {"anlass": anlass(basis, rate), "gueltig_ab": effective.strftime("%d.%m.%Y"),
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
            label = "GVP 集体合同工资（派遣）" if row["basis"].startswith("GVP") else "最低工资"
            approval = _request_approval(db, emp, "salary", {
                "new_rate": row["new_rate"], "effective_date": effective.isoformat(),
                "reason": f"{label}联动：{effective:%d.%m.%Y} 起 {_de(row['new_rate'])} €/h（原 {_de(row['hourly_rate'] or 0)} €/h）",
                "source": "wage_policy"}, user)
            made["approvals"] += 1
        bisher = _de(row["contract_rate"] or row["hourly_rate"] or 0) + " EUR brutto je Stunde"
        document(emp, contract, f"{_de(row['new_rate'])} EUR brutto je Stunde", bisher, approval.id, row["basis"], row["new_rate"])
    for row in data["salaried"]:
        if wanted and row["employee_id"] not in wanted:
            continue
        emp = db.get(Employee, row["employee_id"])
        document(emp, _contract(db, emp.id), f"{_de(row['minimum_salary'])} EUR brutto monatlich",
                 f"{_de(row['monthly_salary'])} EUR brutto monatlich", None, row["basis"], data["new_floor"])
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
        what = (f"最低工资 {_de(ch['new_floor'])} €" if ch["general_change"] else "") + \
               (("、" if ch["general_change"] else "") + f"派遣工资底线 {_de(ch['aueg_new_floor'])} €" if ch["aueg_change"] else "")
        subject = f"工资底线 {ch['effective_from']:%d.%m.%Y} 起 {what}：还剩 {milestone} 天内"
        if db.scalar(select(SystemMessage.id).where(SystemMessage.subject == subject[:200])):
            continue
        data = impact(db, ch["effective_from"])
        o = data["open"]
        if not any(o.values()):
            continue
        rises = "、".join(f"{r['scope']} {_de(r['old'])} → {_de(r['new'])} €/小时" for r in ch.get("aueg_rises") or []) or (
            f"{_de(ch['aueg_old_floor'])} → {_de(ch['aueg_new_floor'])} €/小时" if ch["aueg_change"] else "")
        body = (f"{ch['effective_from']:%d.%m.%Y} 起：法定最低工资 {_de(ch['old_floor'])} → {_de(ch['new_floor'])} €/小时"
                f"（Minijob 上限 {ch['old_minijob_limit']} → {ch['new_minijob_limit']} €）；Rental 579 的派遣员工工资底线："
                f"{rises or '不变'}（受雇期间每天适用，不论当天在 AÜG、承揽还是服务"
                f"工作包，也包括没有派工的日子；派遣工资下限每个派遣员工都适用，GVP 工资等级只适用于本人的等级，职级没有对应 GVP 等级的按入门等级）。"
                f"其他公司（Yuan Bo / CDW）的员工只适用法定最低工资。还没处理的：\n"
                f"· 需要调薪审批：{o['approvals']} 人\n· 需要书面通知 / 补充协议：{o['documents']} 份\n"
                f"· Minijob 会超过上限：{o['minijob']} 人\n· 客户价格利润率低于目标：{o['prices']} 个仓库\n"
                f"· 系统设置：{o['settings']} 项\n· 职级未对应 GVP 等级（按入门等级算，请改成对应的 EG 等级）：{o.get('grade_unmatched', 0)} 人\n"
                f"请到「人事 › 政策变更」一键准备。")
        for role in ("hr", "fin", "admin"):
            db.add(SystemMessage(sender="system", sender_display="政策变更", recipient_role=role, subject=subject[:200],
                                 body=body, msg_type="notice", priority="high" if milestone <= 30 else "normal"))
        sent += 1
    if sent:
        db.commit()
    return sent
