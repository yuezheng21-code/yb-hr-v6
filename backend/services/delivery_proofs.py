"""交付证明（SLA 月报 / Leistungsnachweis）和「视为认可」：阶段 0.8 计费闸门过渡规则的依据。

规则（K12 / A§3.4）：
· 从甲方指定签认人收到的第二天起数 N 个 Werktage（周一到周六，不含现场所在州的法定节假日），N = 合同字段
  deemed_acceptance_werktage（默认 5），登记时抄到交付证明上；第 N 天结束时没有异议，第二天起视为认可。
  州节假日按系统设置的州（labor_law.public_holidays）；按现场的州在 4.1 做。
· 甲方明确认可 → 认可日当天起可开票（认可日期不能是将来）；登记了异议 → 不开票，直到发出更正后的交付证明（新的一条）。
· 哪条证明说了算：同一范围（工作包 / 仓库 / 整份合同）以最新一条为准；有更窄范围的证明时按最窄的；更宽范围的新证明
  不能盖过更窄范围的异议，更宽范围的异议比说了算的那条新时也停住（开票永远不越过异议）。
· 以上「N 个 Werktage 无异议 / 异议挡开票」只适用于承揽（werkvertrag，§ 640 Abs. 2 BGB 的视为验收）。服务（dienstvertrag）
  没有验收：服务证明（Leistungsnachweis / 交付证明）登记为已发出，当天就能开票，不等期限；甲方的异议照样登记，
  按更正（发更正版、改下一张账单）或贷记单（Gutschrift）处理，不挡开票，也不倒回去挡下一张草稿。合同的 N 在服务合同
  上是异议期（证明上写明到哪天）。（议题 4，主会话的决定）
· 只影响开票和 B2B 口径（供应商对账 / 结算、项目收入和供应商成本，ClientAcceptance），永远不影响工资（Y7）。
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


WERK_MODEL, DIENST_MODEL = "werkvertrag", "dienstvertrag"


def deadline_until(received: date, werktage: int, holidays_for: Callable[[int], set[date]] = _holidays) -> date:
    """The last day of the period (Werk: the Abnahme deadline, Dienst: the objection period): the day before
    deemed_acceptance_date — always a Werktag."""
    return deemed_acceptance_date(received, werktage, holidays_for) - timedelta(days=1)


def proof_model(db: Session, proof) -> Optional[str]:
    """The delivery model of the contract a proof is recorded under."""
    from backend.models.domain import CustomerContract
    contract = db.get(CustomerContract, proof.customer_contract_id) if proof is not None else None
    return contract.delivery_model if contract is not None else None


def proof_state(proof, as_of: date, model: Optional[str] = None) -> dict:
    """{state, deemed_on, billable, text}: accepted (explicitly) / deemed (no objection in time) / waiting / objected /
    withdrawn. An acceptance counts from its date on (money-9): on a day before ``accepted_on`` the proof is judged as
    if it were still only sent (deemed or waiting).

    ``model`` = the contract's delivery model. Dienstvertrag (topic 4): no acceptance to wait for — the proof is
    billable from its sending day ('sent'); an objection is recorded (state 'objected') but stays billable, to be
    handled by a correction or a credit note. Werkvertrag (and an unknown model) keep the deemed-acceptance rule."""
    received = proof.received_on or proof.sent_on
    deemed_on = deemed_acceptance_date(received, proof.deemed_werktage)
    if proof.status == "withdrawn":
        return {"state": "withdrawn", "deemed_on": deemed_on, "billable": False, "text": "已作废"}
    if model == DIENST_MODEL:
        until = deemed_on - timedelta(days=1)
        if proof.sent_on > as_of:
            return {"state": "waiting", "deemed_on": deemed_on, "billable": False,
                    "text": f"{proof.sent_on} 才发出：服务证明发出当天起可开票"}
        if proof.status == "objected":
            return {"state": "objected", "deemed_on": deemed_on, "billable": True,
                    "text": f"甲方 {proof.objected_on or '—'} 提了异议：服务合同照常开票，异议成立的走更正或贷记单（Gutschrift）"}
        if proof.status == "accepted" and (proof.accepted_on is None or proof.accepted_on <= as_of):
            return {"state": "accepted", "deemed_on": deemed_on, "billable": True,
                    "text": f"甲方 {proof.accepted_on or '—'} 明确认可"}
        return {"state": "sent", "deemed_on": deemed_on, "billable": True,
                "text": f"{proof.sent_on} 发出，服务证明发出即可开票；异议期 {proof.deemed_werktage} 个 Werktage，到 {until}"}
    if proof.status == "objected":
        return {"state": "objected", "deemed_on": deemed_on, "billable": False,
                "text": f"甲方 {proof.objected_on or '—'} 提了异议：先处理异议、发更正后的交付证明再开票"}
    if proof.status == "accepted" and (proof.accepted_on is None or proof.accepted_on <= as_of):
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
    model = contract.delivery_model if contract else None
    state = proof_state(proof, as_of, model)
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
        # the last day of the contract's period: Werk = Abnahme deadline (deemed accepted the day after), Dienst = end of
        # the objection period (billable from sending already)
        "deadline_until": state["deemed_on"] - timedelta(days=1),
        "deadline_kind": "objection" if model == DIENST_MODEL else "acceptance",
    }


PACKAGE_SCOPE, WAREHOUSE_SCOPE, CONTRACT_SCOPE = 2, 1, 0


def proof_scope(proof) -> int:
    """How narrow a proof is: one work package (2), one site of the contract (1), the whole contract (0)."""
    if proof.work_package_id is not None:
        return PACKAGE_SCOPE
    return WAREHOUSE_SCOPE if proof.warehouse_code is not None else CONTRACT_SCOPE


class ProofIndex:
    """The delivery proofs a draft reads, withdrawn ones ignored. ``contract_ids`` None = every contract (the B2B rule).

    Which proof decides a record (money-10): per scope (work package / site / whole contract) the newest covering proof
    replaces the earlier ones of the same scope (a re-sent, corrected proof); the narrowest scope that has a proof
    decides; a broader proof never lifts a narrower objection (withdraw the objected one, or send a corrected proof of
    the same scope). A broader proof the client objected to that is newer than the deciding one blocks the record too —
    billing never goes over an objection."""

    def __init__(self, db: Session, contract_ids: Optional[Iterable[int]], start: date, end: date):
        from backend.models.domain import DeliveryProof
        stmt = select(DeliveryProof).where(
            DeliveryProof.status != "withdrawn", DeliveryProof.period_from <= end, DeliveryProof.period_to >= start,
        ).order_by(DeliveryProof.sent_on, DeliveryProof.id)
        if contract_ids is None:
            self.rows = db.scalars(stmt).all()
            return
        ids = sorted({int(c) for c in contract_ids if c})
        self.rows = db.scalars(stmt.where(DeliveryProof.customer_contract_id.in_(ids))).all() if ids else []

    def covering(self, contract_ids: Iterable[int], *, warehouse_code: Optional[str], package_id: Optional[int],
                 work_date: date, model: Optional[str] = None):
        """``model`` dienstvertrag: an objection never blocks (topic 4), so a broader newer objection does not override
        the deciding proof either."""
        wanted = set(contract_ids)
        found = [p for p in self.rows if p.customer_contract_id in wanted and p.period_from <= work_date <= p.period_to
                 and (p.warehouse_code is None or p.warehouse_code == warehouse_code)
                 and (p.work_package_id is None or package_id is None or p.work_package_id == package_id)]
        if not found:
            return None
        newest: dict[int, object] = {}
        for p in found:   # ordered by (sent_on, id): the last one of a scope is its newest
            newest[proof_scope(p)] = p
        deciding = newest[max(newest)]
        if model == DIENST_MODEL:
            return deciding
        key = lambda p: (p.sent_on, p.id)   # noqa: E731
        broader_objections = [p for scope, p in newest.items() if scope < proof_scope(deciding)
                              and p.status == "objected" and key(p) > key(deciding)]
        return max(broader_objections, key=key) if broader_objections else deciding


def contracts_for(resolver, package, model: str, warehouse_code: Optional[str], day: date,
                  customer_id: Optional[int] = None) -> list[int]:
    """The contracts a record's delivery proof is recorded under: its package's contract, else the contracts of the
    record's model running that day of the invoiced customer (``customer_id``) or of every customer of the site."""
    if package is not None:
        return [package.customer_contract_id]
    customers = {customer_id} if customer_id is not None else resolver.site_customers(warehouse_code)
    return [c.id for cid in customers for c in resolver.customer_contracts(cid)
            if c.delivery_model == model and c.effective_from <= day and (c.effective_until is None or c.effective_until >= day)]


def proof_acceptance(proofs: ProofIndex, resolver, model: str, *, explicit: bool, as_of: date, warehouse_code: Optional[str],
                     work_date: date, customer_id: Optional[int] = None, **links) -> dict:
    """The client acceptance of one Werk / Dienst record (0.8 transition rule), shared by the billing gate and the B2B
    rule: {basis, proof, state, package}. basis = the proof (accepted explicitly / deemed), 'client_confirmed' (a record
    from before 0.8 the client confirmed row by row, unless the client objected to the month's proof), or None (not
    accepted: no proof, still waiting, objected). Dienstvertrag (topic 4): the proof counts from its sending day, also
    when the client objected (handled by correction / credit note)."""
    package = resolver.record_package(warehouse_code=warehouse_code, work_date=work_date, **links)
    proof = proofs.covering(contracts_for(resolver, package, model, warehouse_code, work_date, customer_id),
                            warehouse_code=warehouse_code, package_id=package.id if package else None, work_date=work_date,
                            model=model)
    state = proof_state(proof, as_of, model) if proof is not None else None
    if state is not None and state["billable"]:
        basis = proof
    elif explicit and (state is None or state["state"] != "objected"):
        basis = "client_confirmed"
    else:
        basis = None
    return {"basis": basis, "proof": proof, "state": state, "package": package}


class ClientAcceptance:
    """B2B / analysis rule (supplier statements, supplier settlements, project revenue and supplier cost) until the owner
    decides 0.17 / 6.11 — money-12. Pay never reads it (wages = worker + employer, Y7).

    A record counts only when the client accepted it, by delivery model:
    · AÜG and legacy records (no package / contract at the site), and an unlinked record at a site with several models
      (mixed): the client confirmed this person's row explicitly in the verification ledger (client_status
      'confirmed' on every required latest case). A not-applicable client side is never a client confirmation.
    · Werk / Dienst: the same acceptance the billing gate uses (proof_acceptance): a covering delivery proof the client
      accepted (from its date on) or that counts as accepted after N Werktage without objection; a record the client
      confirmed row by row before 0.8 counts unless the client objected to the month's proof.
    A per-row client objection ('disputed') never counts. The worker / employer side is checked by the SQL conditions
    of verification_cases; this class decides only the client side."""

    def __init__(self, db: Session, start: date, end: date, as_of: Optional[date] = None):
        from backend.services.access import business_date
        from backend.services.client_scope import ScopeResolver
        self.resolver = ScopeResolver(db)
        self.as_of = as_of or business_date()
        self.proofs = ProofIndex(db, None, start, end)

    def accepts(self, cases: list, *, warehouse_code: Optional[str], work_date: date, **links) -> bool:
        from backend.services.client_scope import DIENST, WERK
        if not cases or any(c is None for c in cases):
            return False
        if any(c.client_status == "disputed" for c in cases):
            return False
        explicit = all(c.client_status == "confirmed" for c in cases)
        model = self.resolver.record_model(warehouse_code=warehouse_code, work_date=work_date, **links)
        if model not in (WERK, DIENST):
            return explicit
        return proof_acceptance(self.proofs, self.resolver, model, explicit=explicit, as_of=self.as_of,
                                warehouse_code=warehouse_code, work_date=work_date, **links)["basis"] is not None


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


def report_deadlines(db: Session, report: dict, sent_on: date) -> dict:
    """Topic 4: the deadline sentence(s) an SLA report / Leistungsnachweis states, per delivery model of the contracts it
    proves delivery for, if the document goes out on ``sent_on`` (receipt = sending day, as the billing gate counts a
    proof mailed from the system): {model: {"werktage": N, "until": last day}}. werkvertrag = 「Abnahme verlangt — Frist
    bis」 (the contract's Werktage for the deemed acceptance), dienstvertrag = the objection period (billing does not wait
    for it). N = the longest of the model's contracts (never a shorter deadline than a contract gives). Empty = no Werk /
    Dienst contract (AÜG, legacy): the report keeps the general sentence."""
    out: dict[str, dict] = {}
    for contract in contracts_of_report(db, report):
        if contract.delivery_model not in (WERK_MODEL, DIENST_MODEL):
            continue
        n = max(contract_werktage(contract), out.get(contract.delivery_model, {}).get("werktage", 0))
        out[contract.delivery_model] = {"werktage": n, "until": deadline_until(sent_on, n)}
    return out
