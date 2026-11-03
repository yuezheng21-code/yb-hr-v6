"""交付证明（SLA 月报 / Leistungsnachweis）和「视为认可」：阶段 0.8 计费闸门过渡规则的依据。

规则（K12 / A§3.4）：
· 从甲方指定签认人收到的第二天起数 N 个 Werktage（周一到周六，不含现场所在州的法定节假日），N = 合同字段
  deemed_acceptance_werktage（默认 5），登记时抄到交付证明上；第 N 天结束时没有异议，第二天起视为认可。
  州节假日按系统设置的州（labor_law.public_holidays）；按现场的州在 4.1 做。
· 甲方明确认可 → 当天起可开票；登记了异议 → 不开票，直到发出更正后的交付证明（新的一条）。
· 只影响开票，永远不影响工资（Y7）。
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Callable, Iterable, Optional

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

KIND_LABELS = {"sla_report": "SLA 月报", "leistungsnachweis": "Leistungsnachweis（交付证明）",
               "abnahmeprotokoll": "Abnahmeprotokoll（验收记录）", "service_proof": "服务证明（Leistungsbestätigung）"}
STATUS_LABELS = {"sent": "已发出", "accepted": "甲方已认可", "objected": "甲方有异议", "withdrawn": "已作废"}
DEFAULT_WERKTAGE = 5


def _holidays(year: int) -> set[date]:
    from backend.services.labor_law import public_holidays
    try:
        return public_holidays(year)
    except Exception:   # settings not loaded (a bare script): nationwide holidays of the default state
        return public_holidays(year, "NW")


def is_werktag(day: date, holidays_for: Callable[[int], set[date]] = _holidays) -> bool:
    """Monday to Saturday, not a public holiday."""
    return day.weekday() != 6 and day not in holidays_for(day.year)


def deemed_acceptance_date(received: date, werktage: int,
                           holidays_for: Callable[[int], set[date]] = _holidays) -> date:
    """The first day the document counts as accepted: count `werktage` Werktage from the day after receipt; the day
    after the last one. (K12: a last day on a Sunday or holiday moves to the next Werktag — with Werktage counted this
    way the last day is always a Werktag.)"""
    n = max(int(werktage or DEFAULT_WERKTAGE), 1)
    day, counted = received, 0
    while counted < n:
        day += timedelta(days=1)
        if is_werktag(day, holidays_for):
            counted += 1
    return day + timedelta(days=1)


def contract_werktage(contract) -> int:
    value = getattr(contract, "deemed_acceptance_werktage", None) if contract is not None else None
    try:
        value = int(value)
    except (TypeError, ValueError):
        return DEFAULT_WERKTAGE
    return value if 1 <= value <= 30 else DEFAULT_WERKTAGE


def proof_state(proof, as_of: date) -> dict:
    """{state, deemed_on, billable, text}: accepted (explicitly) / deemed (no objection in time) / waiting / objected /
    withdrawn."""
    received = proof.received_on or proof.sent_on
    deemed_on = deemed_acceptance_date(received, proof.deemed_werktage)
    if proof.status == "withdrawn":
        return {"state": "withdrawn", "deemed_on": deemed_on, "billable": False, "text": "已作废"}
    if proof.status == "objected":
        return {"state": "objected", "deemed_on": deemed_on, "billable": False,
                "text": f"甲方 {proof.objected_on or '—'} 提了异议：先处理异议、发更正后的交付证明再开票"}
    if proof.status == "accepted":
        return {"state": "accepted", "deemed_on": deemed_on, "billable": True,
                "text": f"甲方 {proof.accepted_on or '—'} 明确认可"}
    if as_of >= deemed_on:
        return {"state": "deemed", "deemed_on": deemed_on, "billable": True,
                "text": f"{received} 收到，{proof.deemed_werktage} 个 Werktage 内无异议，{deemed_on} 起视为认可"}
    return {"state": "waiting", "deemed_on": deemed_on, "billable": False,
            "text": f"{received} 收到，等甲方 {proof.deemed_werktage} 个 Werktage（{deemed_on} 起视为认可）"}


def proof_dict(db: Session, proof, as_of: date) -> dict:
    from backend.models.domain import CustomerContract, WorkPackage
    from backend.models.finance import Customer
    contract = db.get(CustomerContract, proof.customer_contract_id)
    customer = db.get(Customer, proof.customer_id)
    package = db.get(WorkPackage, proof.work_package_id) if proof.work_package_id else None
    state = proof_state(proof, as_of)
    return {
        "id": proof.id, "customer_contract_id": proof.customer_contract_id,
        "contract_no": contract.contract_no if contract else None,
        "delivery_model": contract.delivery_model if contract else None,
        "customer_id": proof.customer_id, "customer_name": customer.name if customer else None,
        "work_package_id": proof.work_package_id, "package_no": package.package_no if package else None,
        "warehouse_code": proof.warehouse_code, "period_from": proof.period_from, "period_to": proof.period_to,
        "kind": proof.kind, "kind_label": KIND_LABELS.get(proof.kind, proof.kind), "document_ref": proof.document_ref,
        "recipient": proof.recipient, "sent_on": proof.sent_on, "received_on": proof.received_on,
        "deemed_werktage": proof.deemed_werktage, "status": proof.status, "status_label": STATUS_LABELS.get(proof.status),
        "accepted_on": proof.accepted_on, "objected_on": proof.objected_on, "objection_note": proof.objection_note,
        "source": proof.source, "notes": proof.notes, "deemed_on": state["deemed_on"], "state": state["state"],
        "billable": state["billable"], "state_text": state["text"], "created_at": proof.created_at,
    }


class ProofIndex:
    """The delivery proofs a draft reads: per contract, the newest proof covering a work date (a re-sent, corrected proof
    replaces the earlier one), withdrawn ones ignored."""

    def __init__(self, db: Session, contract_ids: Iterable[int], start: date, end: date):
        from backend.models.domain import DeliveryProof
        ids = sorted({int(c) for c in contract_ids if c})
        self.rows = db.scalars(select(DeliveryProof).where(
            DeliveryProof.customer_contract_id.in_(ids or [-1]), DeliveryProof.status != "withdrawn",
            DeliveryProof.period_from <= end, DeliveryProof.period_to >= start,
        ).order_by(DeliveryProof.sent_on, DeliveryProof.id)).all() if ids else []

    def covering(self, contract_ids: Iterable[int], *, warehouse_code: Optional[str], package_id: Optional[int],
                 work_date: date):
        wanted = set(contract_ids)
        found = [p for p in self.rows if p.customer_contract_id in wanted and p.period_from <= work_date <= p.period_to
                 and (p.warehouse_code is None or p.warehouse_code == warehouse_code)
                 and (p.work_package_id is None or package_id is None or p.work_package_id == package_id)]
        return found[-1] if found else None


def proofs_for_contracts(db: Session, contract_ids: list[int], start: date, end: date) -> list:
    from backend.models.domain import DeliveryProof
    if not contract_ids:
        return []
    return db.scalars(select(DeliveryProof).where(
        DeliveryProof.customer_contract_id.in_(contract_ids), DeliveryProof.period_from <= end,
        DeliveryProof.period_to >= start).order_by(DeliveryProof.sent_on.desc(), DeliveryProof.id.desc())).all()


def contracts_of_report(db: Session, report: dict) -> list:
    """The contracts an SLA report proves delivery for: its package's contract, else the customer's Werk / Dienst
    contracts running in the month (at the report's site when a package of the contract is there)."""
    from backend.models.domain import CustomerContract, WorkPackage
    pkg = report.get("package") or {}
    if pkg.get("id"):
        package = db.get(WorkPackage, pkg["id"])
        contract = db.get(CustomerContract, package.customer_contract_id) if package is not None else None
        return [contract] if contract is not None else []
    customer = report.get("customer") or {}
    if not customer.get("id"):
        return []
    first, last = date.fromisoformat(report["date_from"]), date.fromisoformat(report["date_to"])
    return db.scalars(select(CustomerContract).where(
        CustomerContract.customer_id == customer["id"], CustomerContract.status.in_(["active", "expired", "draft"]),
        CustomerContract.delivery_model.in_(["werkvertrag", "dienstvertrag"]),
        CustomerContract.effective_from <= last,
        or_(CustomerContract.effective_until.is_(None), CustomerContract.effective_until >= first),
    ).order_by(CustomerContract.id)).all()


def report_werktage(db: Session, report: dict) -> int:
    """N of the SLA report's deadline sentence: the contract's field; several contracts with different N → the longest
    (the report never states a shorter deadline than a contract gives); no contract → the default 5."""
    values = {contract_werktage(c) for c in contracts_of_report(db, report)}
    if not values:
        from backend.models.domain import CustomerContract
        customer = report.get("customer") or {}
        if customer.get("id"):
            values = {contract_werktage(c) for c in db.scalars(select(CustomerContract).where(
                CustomerContract.customer_id == customer["id"],
                CustomerContract.status.in_(["active", "expired", "draft"]))).all()}
    return max(values) if values else DEFAULT_WERKTAGE
