"""甲方那一侧：一条记录按哪种交付模式走、属于哪个甲方、甲方账号能不能看到（阶段 0.8 / 0.9 / 0.7）。

· 交付模式（K16）：派遣（aueg）甲方逐人逐天确认工时，保留甲方那一侧；承揽（werkvertrag）/ 服务（dienstvertrag）不给甲方建
  逐人核验（甲方那一侧记成 not_applicable），甲方看不到是谁干的、干了多久。
  一条记录的模式：自己挂的工作包 → 驻场（WorkAssignment）的工作包 → 卸柜记录的工作包 → 作业日这个仓所有生效工作包的模式
  （只有一种时用它；都没有工作包时看这个仓各甲方在作业日生效的合同）。一个工作包的模式以它的合同为准。
  · None = 这个仓没有任何工作包和合同（旧数据）：按今天的做法保留甲方那一侧；
  · "mixed" = 没挂工作包、现场同一天有不同模式：不建甲方那一侧（宁可让派遣行等挂上工作包，也不把承揽工人的名字给甲方）。
· 甲方 ∩ 仓库（K27）：甲方账号只看 client_warehouses 里的仓，并且只看属于自己甲方的记录。账号属于哪个甲方登记在
  client_account_customers；没有登记时，只在只有一个甲方的仓里按那个甲方看，共享仓什么都看不到。
"""
from __future__ import annotations

from datetime import date
from typing import Iterable, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

AUEG, WERK, DIENST, MIXED = "aueg", "werkvertrag", "dienstvertrag", "mixed"
CLIENT_NOT_APPLICABLE = "not_applicable"
MODEL_LABELS = {AUEG: "派遣", WERK: "承揽", DIENST: "服务", MIXED: "多种模式", None: "未配置工作包"}
# work packages that decide a record's model (a cancelled package never does)
_MODEL_PACKAGE_STATUSES = ("draft", "active", "paused", "completed")
_CONTRACT_STATUSES = ("draft", "active", "expired")


def client_side_applies(model: Optional[str]) -> bool:
    """Whether the client gets a per-person side (confirms hours / quantities of named workers): only AÜG, and records of
    a site without any package or contract (legacy data, today's behaviour)."""
    return model in (None, AUEG)


def hides_labour_input(model: Optional[str]) -> bool:
    """Werk / Dienst (and an unresolved mix): the client never sees hours, start / end, headcount, efficiency, absence."""
    return model not in (None, AUEG)


def _covers(row, day: Optional[date]) -> bool:
    if day is None:
        return True
    return row.effective_from <= day and (row.effective_until is None or row.effective_until >= day)


def client_warehouses(user) -> list[str]:
    return [c.strip().upper() for c in (getattr(user, "client_warehouses", None) or "").split(",") if c.strip()]


class ScopeResolver:
    """Cached lookups for one request. Never writes."""

    def __init__(self, db: Session):
        self.db = db
        self._packages: dict[int, object] = {}
        self._contracts: dict[int, object] = {}
        self._assignments: dict[int, Optional[int]] = {}
        self._containers: dict[tuple, Optional[int]] = {}
        self._site_packages: dict[str, list] = {}
        self._site_customers: dict[str, set[int]] = {}
        self._customer_contracts: dict[int, list] = {}
        self._customers: dict[int, object] = {}
        self._timesheets: dict[int, object] = {}
        self._account_customers: dict[int, set[int]] = {}

    # ── packages, contracts ─────────────────────────────────────────────────────────────────────────────────────────
    def package(self, package_id: Optional[int]):
        from backend.models.domain import WorkPackage
        if not package_id:
            return None
        if package_id not in self._packages:
            self._packages[package_id] = self.db.get(WorkPackage, package_id)
        return self._packages[package_id]

    def contract(self, contract_id: Optional[int]):
        from backend.models.domain import CustomerContract
        if not contract_id:
            return None
        if contract_id not in self._contracts:
            self._contracts[contract_id] = self.db.get(CustomerContract, contract_id)
        return self._contracts[contract_id]

    def package_model(self, package) -> Optional[str]:
        if package is None:
            return None
        contract = self.contract(package.customer_contract_id)
        return (contract.delivery_model if contract is not None else None) or package.delivery_model

    def assignment_package_id(self, assignment_id: Optional[int]) -> Optional[int]:
        from backend.models.domain import WorkAssignment
        if not assignment_id:
            return None
        if assignment_id not in self._assignments:
            placed = self.db.get(WorkAssignment, assignment_id)
            self._assignments[assignment_id] = placed.work_package_id if placed is not None else None
        return self._assignments[assignment_id]

    def container_package_id(self, *, cn_no: Optional[str] = None, container_no: Optional[str] = None,
                              warehouse_code: Optional[str] = None, work_date: Optional[date] = None) -> Optional[int]:
        """The package of the container record behind a container operation log (external_ref container:{cn_no}:{emp})
        or a container timesheet (container no. + site + day)."""
        from backend.models.container import ContainerRecord
        key = (cn_no, container_no, warehouse_code, work_date)
        if key not in self._containers:
            row = None
            if cn_no:
                row = self.db.scalar(select(ContainerRecord).where(ContainerRecord.cn_no == cn_no).limit(1))
            elif container_no and warehouse_code and work_date:
                row = self.db.scalar(select(ContainerRecord).where(
                    ContainerRecord.container_no == container_no, ContainerRecord.warehouse_code == warehouse_code,
                    ContainerRecord.work_date == work_date).limit(1))
            self._containers[key] = getattr(row, "work_package_id", None) if row is not None else None
        return self._containers[key]

    def site_packages(self, warehouse_code: Optional[str]) -> list:
        from backend.models.domain import WorkPackage
        code = (warehouse_code or "").strip().upper()
        if code not in self._site_packages:
            self._site_packages[code] = self.db.scalars(select(WorkPackage).where(
                WorkPackage.warehouse_code == code, WorkPackage.status.in_(_MODEL_PACKAGE_STATUSES))
                .order_by(WorkPackage.id)).all() if code else []
        return self._site_packages[code]

    def site_customers(self, warehouse_code: Optional[str]) -> set[int]:
        """Every customer of a site: delivery link, finance list (Customer.warehouse_codes) or a package there."""
        from backend.models.domain import CustomerWarehouseLink
        from backend.models.finance import Customer
        code = (warehouse_code or "").strip().upper()
        if code not in self._site_customers:
            found: set[int] = set()
            if code:
                found |= set(self.db.scalars(select(CustomerWarehouseLink.customer_id)
                                             .where(CustomerWarehouseLink.warehouse_code == code)).all())
                for c in self.db.scalars(select(Customer).where(Customer.warehouse_codes.is_not(None))).all():
                    if code in {x.strip().upper() for x in (c.warehouse_codes or "").split(",") if x.strip()}:
                        found.add(c.id)
                found |= {p.customer_id for p in self.site_packages(code)}
            self._site_customers[code] = found
        return self._site_customers[code]

    def customer(self, customer_id: Optional[int]):
        from backend.models.finance import Customer
        if not customer_id:
            return None
        if customer_id not in self._customers:
            self._customers[customer_id] = self.db.get(Customer, customer_id)
        return self._customers[customer_id]

    def customer_contracts(self, customer_id: int) -> list:
        from backend.models.domain import CustomerContract
        if customer_id not in self._customer_contracts:
            self._customer_contracts[customer_id] = self.db.scalars(select(CustomerContract).where(
                CustomerContract.customer_id == customer_id, CustomerContract.status.in_(_CONTRACT_STATUSES))
                .order_by(CustomerContract.id)).all()
        return self._customer_contracts[customer_id]

    def site_model(self, warehouse_code: Optional[str], day: Optional[date]) -> Optional[str]:
        models = {self.package_model(p) for p in self.site_packages(warehouse_code) if _covers(p, day)}
        if not models:
            for cid in sorted(self.site_customers(warehouse_code)):
                models |= {c.delivery_model for c in self.customer_contracts(cid) if _covers(c, day)}
        models.discard(None)
        if not models:
            return None
        return models.pop() if len(models) == 1 else MIXED

    # ── one record ──────────────────────────────────────────────────────────────────────────────────────────────────
    def record_package(self, *, work_package_id: Optional[int] = None, work_assignment_id: Optional[int] = None,
                       container_ref: Optional[str] = None, container_no: Optional[str] = None,
                       warehouse_code: Optional[str] = None, work_date: Optional[date] = None):
        package = self.package(work_package_id)
        if package is None:
            package = self.package(self.assignment_package_id(work_assignment_id))
        if package is None and container_ref and container_ref.startswith("container:"):
            parts = container_ref.split(":")
            package = self.package(self.container_package_id(cn_no=parts[1] if len(parts) > 1 else None))
        if package is None and container_no:
            package = self.package(self.container_package_id(container_no=container_no, warehouse_code=warehouse_code,
                                                             work_date=work_date))
        return package

    def record_model(self, *, warehouse_code: Optional[str], work_date: Optional[date], **links) -> Optional[str]:
        package = self.record_package(warehouse_code=warehouse_code, work_date=work_date, **links)
        if package is not None:
            return self.package_model(package)
        return self.site_model(warehouse_code, work_date)

    def record_customer(self, *, warehouse_code: Optional[str], work_date: Optional[date] = None,
                        client_label: Optional[str] = None, **links) -> Optional[int]:
        """The customer a record belongs to: its package's customer, else the one site customer its client label names,
        else the site's only customer; None when it cannot be told (a shared site and nothing on the record)."""
        package = self.record_package(warehouse_code=warehouse_code, work_date=work_date, **links)
        if package is not None:
            return package.customer_id
        site = self.site_customers(warehouse_code)
        if client_label and client_label.strip():
            from backend.services.sla_report import names_customer
            named = {cid for cid in site if (c := self.customer(cid)) is not None and names_customer(client_label, c.name)}
            if len(named) == 1:
                return named.pop()
        return next(iter(site)) if len(site) == 1 else None

    def _timesheet(self, ts_id: int):
        from backend.models.timesheet import Timesheet
        if ts_id not in self._timesheets:
            self._timesheets[ts_id] = self.db.get(Timesheet, ts_id)
        return self._timesheets[ts_id]

    def _case_links(self, case) -> dict:
        links = {"work_package_id": case.work_package_id, "work_assignment_id": case.work_assignment_id}
        if case.reference_type == "operation":
            links["container_ref"] = case.source_event_id
        elif case.reference_type == "timesheet" and not case.work_package_id and not case.work_assignment_id:
            ts = self._timesheet(case.reference_id)
            if ts is not None and ts.settlement_type == "container":
                links["container_no"] = ts.container_no
        return links

    def case_model(self, case) -> Optional[str]:
        return self.record_model(warehouse_code=case.warehouse_code, work_date=case.work_date, **self._case_links(case))

    def case_customer(self, case) -> Optional[int]:
        return self.record_customer(warehouse_code=case.warehouse_code, work_date=case.work_date,
                                    client_label=case.client_name, **self._case_links(case))

    # ── a client account ────────────────────────────────────────────────────────────────────────────────────────────
    def account_customers(self, user) -> set[int]:
        from backend.models.domain import ClientAccountCustomer
        if user.id not in self._account_customers:
            self._account_customers[user.id] = set(self.db.scalars(select(ClientAccountCustomer.customer_id).where(
                ClientAccountCustomer.user_id == user.id)).all())
        return self._account_customers[user.id]

    def client_customers_at(self, user, warehouse_code: str) -> set[int]:
        """The customers whose records this client account sees at one of its sites (甲方 ∩ 仓库)."""
        if warehouse_code not in client_warehouses(user):
            return set()
        bound = self.account_customers(user)
        site = self.site_customers(warehouse_code)
        if bound:
            return bound & site if site else set(bound)
        return set(site) if len(site) == 1 else set()

    def client_may_see(self, user, *, warehouse_code: Optional[str], customer_id: Optional[int]) -> bool:
        code = (warehouse_code or "").strip().upper()
        if not code or code not in client_warehouses(user):
            return False
        if customer_id is None:
            # a site without any customer recorded can be shared with nobody (legacy setup): the warehouse scope decides
            return not self.site_customers(code) and not self.account_customers(user)
        return customer_id in self.client_customers_at(user, code)

    def client_sees_case(self, user, case) -> bool:
        """A client account sees a verification case only when the client side applies (AÜG / legacy) and the case is
        at one of its sites and belongs to its customer."""
        if case.client_status == CLIENT_NOT_APPLICABLE:
            return False
        if not client_side_applies(self.case_model(case)):
            return False
        return self.client_may_see(user, warehouse_code=case.warehouse_code, customer_id=self.case_customer(case))

    def client_scope_models(self, user, warehouses: Iterable[str], start: date, end: date,
                            customer_ids: Optional[set[int]] = None) -> set[Optional[str]]:
        """The delivery models of the packages a client view covers (its customers at these sites, valid in the period);
        {None} when there is no package (legacy)."""
        models: set[Optional[str]] = set()
        for code in warehouses:
            wanted = customer_ids if customer_ids is not None else self.client_customers_at(user, code)
            for p in self.site_packages(code):
                if p.customer_id in wanted and p.effective_from <= end and (p.effective_until is None or p.effective_until >= start):
                    models.add(self.package_model(p))
            if not any(p.customer_id in wanted for p in self.site_packages(code)):
                for cid in wanted:
                    models |= {c.delivery_model for c in self.customer_contracts(cid)
                               if c.effective_from <= end and (c.effective_until is None or c.effective_until >= start)}
        return models or {None}


def client_side_status(db: Session, *, warehouse_code: Optional[str], work_date: Optional[date],
                       resolver: Optional[ScopeResolver] = None, **links) -> str:
    """The client_status a new verification case starts with: 'pending' (AÜG / legacy) or 'not_applicable'."""
    resolver = resolver or ScopeResolver(db)
    model = resolver.record_model(warehouse_code=warehouse_code, work_date=work_date, **links)
    return "pending" if client_side_applies(model) else CLIENT_NOT_APPLICABLE


def bound_customer_ids(db: Session, user_id: int) -> list[int]:
    from backend.models.domain import ClientAccountCustomer
    return sorted(db.scalars(select(ClientAccountCustomer.customer_id).where(ClientAccountCustomer.user_id == user_id)).all())


__all__ = [
    "AUEG", "WERK", "DIENST", "MIXED", "CLIENT_NOT_APPLICABLE", "MODEL_LABELS", "ScopeResolver", "client_side_applies",
    "hides_labour_input", "client_side_status", "client_warehouses", "bound_customer_ids",
]
