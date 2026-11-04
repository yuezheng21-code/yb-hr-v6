"""Scoped management API for customer contracts and warehouse work packages."""
from __future__ import annotations

import json
import math
from contextlib import contextmanager
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Iterator, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.audit_log import AuditLog
from backend.models.domain import CustomerContract, CustomerWarehouseLink, WorkPackage, WorkPackageRate
from backend.models.finance import Customer
from backend.models.warehouse import Warehouse
from backend.models.user import User
from backend.services.access import effective_warehouse_codes, require_roles

router = APIRouter(prefix="/api/v1/delivery", tags=["delivery setup"])

READ_ROLES = {"admin", "hr", "mgr", "fin"}
WRITE_ROLES = {"admin", "hr", "mgr"}
RATE_WRITE_ROLES = WRITE_ROLES | {"fin"}   # prices are commercial: finance also enters and ends them (packages stay WRITE_ROLES)
DELIVERY_MODELS = Literal["aueg", "werkvertrag", "dienstvertrag"]
CONTRACT_STATUSES = Literal["draft", "active", "expired", "cancelled"]
PACKAGE_STATUSES = Literal["draft", "active", "paused", "completed", "cancelled"]
SETTLEMENT_CYCLES = Literal["weekly", "biweekly", "monthly", "custom"]


class CustomerWarehouseLinkIn(BaseModel):
    customer_id: int = Field(gt=0)
    warehouse_code: str = Field(min_length=1, max_length=10)


class ContractIn(BaseModel):
    contract_no: str = Field(min_length=1, max_length=30)
    entity_id: Optional[int] = Field(default=None, gt=0)  # 签约的集团公司
    customer_id: int = Field(gt=0)
    title: str = Field(min_length=2, max_length=160)
    delivery_model: DELIVERY_MODELS
    effective_from: date
    effective_until: Optional[date] = None
    settlement_cycle: SETTLEMENT_CYCLES = "monthly"
    payment_terms_days: Optional[int] = Field(default=None, ge=0, le=365)
    currency: str = Field(default="EUR", min_length=3, max_length=3)
    status: CONTRACT_STATUSES = "draft"
    notes: Optional[str] = Field(default=None, max_length=2000)
    # K12 视为认可 Werktage (1–30): the SLA report's deadline sentence and the billing gate read it; omitted = keep the
    # stored value (a new contract: 5). A delivery proof keeps the value it was recorded with.
    deemed_acceptance_werktage: Optional[int] = Field(default=None, ge=1, le=30)


class SlaTargetsIn(BaseModel):
    """Warehouse-side SLA targets measured with the paired WMS's daily KPIs (empty = not measured)."""
    receiving_accuracy: Optional[float] = Field(default=None, ge=0, le=1)   # 收货准确率, ratio
    same_day_rate: Optional[float] = Field(default=None, ge=0, le=1)        # 当日发出率, ratio
    inventory_accuracy: Optional[float] = Field(default=None, ge=0, le=1)   # 账实相符率, ratio
    damage_per_10k: Optional[float] = Field(default=None, ge=0, le=10000)   # 货损上限，每万件

    @field_validator("receiving_accuracy", "same_day_rate", "inventory_accuracy", "damage_per_10k")
    @classmethod
    def _round(cls, value: Optional[float]) -> Optional[float]:
        # the form sends 99.9 % as 99.9 / 100 = 0.9990000000000001: stored rounded, so exactly-at-target is 达标
        return None if value is None else round(value, 6)


class WorkPackageIn(BaseModel):
    package_no: str = Field(min_length=1, max_length=30)
    customer_contract_id: int = Field(gt=0)
    warehouse_code: str = Field(min_length=1, max_length=10)
    name: str = Field(min_length=2, max_length=160)
    service_line: str = Field(default="warehouse_ops", min_length=1, max_length=40)
    delivery_model: DELIVERY_MODELS
    effective_from: date
    effective_until: Optional[date] = None
    status: PACKAGE_STATUSES = "draft"
    external_project_key: Optional[str] = Field(default=None, max_length=100)
    notes: Optional[str] = Field(default=None, max_length=2000)
    # SLA annex targets (ratios 0–1) and the commercial floor: 最低承诺量 + 取消费
    sla_on_time_target: Optional[float] = Field(default=None, ge=0, le=1)
    sla_error_target: Optional[float] = Field(default=None, ge=0, le=1)
    min_monthly_volume: Optional[float] = Field(default=None, ge=0)
    min_volume_unit: Optional[str] = Field(default=None, max_length=20)
    cancel_notice_days: Optional[int] = Field(default=None, ge=0, le=365)
    cancel_fee_pct: Optional[float] = Field(default=None, ge=0, le=100)
    # WMS-side targets (收货准确率 / 当日发出率 / 账实相符率 / 货损每万件); omitted = keep the stored ones
    sla_targets: Optional[SlaTargetsIn] = None


def _authorize(user: User, *, write: bool = False, roles: Optional[set[str]] = None) -> None:
    require_roles(user, roles or (WRITE_ROLES if write else READ_ROLES))
    if user.role != "admin" and getattr(user, "bound_supplier_id", None):
        raise HTTPException(403, "Supplier-scoped accounts cannot manage client contracts")


def _visible_warehouse_codes(db: Session, user: User) -> Optional[set[str]]:
    return effective_warehouse_codes(db, user)


def _require_warehouse_access(db: Session, user: User, warehouse_code: str) -> Warehouse:
    code = warehouse_code.strip().upper()
    warehouse = db.scalar(select(Warehouse).where(Warehouse.code == code))
    if warehouse is None:
        raise HTTPException(404, "Warehouse not found")
    visible = _visible_warehouse_codes(db, user)
    if visible is not None and code not in visible:
        raise HTTPException(403, "Warehouse scope violation")
    return warehouse


def _require_customer_access(
    db: Session, user: User, customer_id: int, visible_codes: Optional[set[str]] = None
) -> Customer:
    customer = db.get(Customer, customer_id)
    if customer is None:
        raise HTTPException(404, "Customer not found")
    codes = visible_codes if visible_codes is not None else _visible_warehouse_codes(db, user)
    if codes is not None and not db.scalar(
        select(CustomerWarehouseLink.id).where(
            CustomerWarehouseLink.customer_id == customer_id,
            CustomerWarehouseLink.warehouse_code.in_(codes) if codes else CustomerWarehouseLink.id == -1,
        ).limit(1)
    ):
        raise HTTPException(403, "Customer is outside the account's warehouse scope")
    return customer


def _audit(db: Session, user: User, action: str, table: str, target_id: int, detail: str) -> None:
    db.add(AuditLog(
        username=getattr(user, "username", "") or "",
        user_display=getattr(user, "display_name", None),
        action=action,
        target_table=table,
        target_id=str(target_id),
        detail=detail[:1000],
    ))


def _flush(db: Session) -> None:
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "A unique value or related record conflicts with this change") from exc


@contextmanager
def _placements_unchanged(db: Session, package_ids, message: str) -> Iterator[None]:
    """B2-P3: run a change of client contracts / work packages so that it adds no 0.3 / K2 violation to the planned,
    active or completed placements on ``package_ids`` (services/may_work, the same before / after check as a change of an
    employee's contracts). The change runs in a SAVEPOINT; a new violation rolls it back → 409 placement_conflict naming
    the placements. Violations the placements already had are in the violation report and do not block the change."""
    from backend.services import may_work
    people = may_work.people_on_packages(db, package_ids)
    if not people:
        yield
        return
    before = may_work.problems_of(db, people)
    try:
        with db.begin_nested():
            yield
            added = may_work.added_problems(db, before)   # flushes the change first
            if added:
                raise HTTPException(409, may_work.placements_detail(added, message))
    except IntegrityError as exc:
        # e.g. PostgreSQL: a placement points at the package together with its site (fk_work_assignment_package_warehouse)
        raise HTTPException(409, "这次修改和现有驻场或其他关联记录冲突（例如驻场还挂在这个工作包原来的现场上），没有保存："
                                 "请先结束这些驻场，或者新建一个工作包") from exc


def _commit(db: Session) -> None:
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "A related record or unique value conflicts with this change") from exc


def _validate_dates(start: date, end: Optional[date]) -> None:
    if end is not None and end < start:
        raise HTTPException(422, "End date must be on or after start date")


def _contract_dict(contract: CustomerContract) -> dict:
    return {column.name: getattr(contract, column.name) for column in CustomerContract.__table__.columns}


def _package_dict(package: WorkPackage) -> dict:
    out = {column.name: getattr(package, column.name) for column in WorkPackage.__table__.columns}
    try:
        targets = json.loads(package.sla_targets_json or "{}")
    except (TypeError, ValueError):
        targets = {}
    out["sla_targets"] = targets if isinstance(targets, dict) else {}
    return out


@router.get("/master-data")
def get_delivery_master_data(
    user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    """Return only client, warehouse, contract, and package records in the caller's scope."""
    _authorize(user)
    visible_codes = _visible_warehouse_codes(db, user)
    warehouse_stmt = select(Warehouse).order_by(Warehouse.name)
    if visible_codes is not None:
        warehouse_stmt = warehouse_stmt.where(
            Warehouse.code.in_(visible_codes) if visible_codes else Warehouse.id == -1
        )
    warehouses = db.scalars(warehouse_stmt).all()
    codes = {warehouse.code.upper() for warehouse in warehouses}

    link_stmt = select(CustomerWarehouseLink).order_by(
        CustomerWarehouseLink.customer_id, CustomerWarehouseLink.warehouse_code
    )
    if visible_codes is not None:
        link_stmt = link_stmt.where(
            CustomerWarehouseLink.warehouse_code.in_(codes) if codes else CustomerWarehouseLink.id == -1
        )
    links = db.scalars(link_stmt).all()
    customer_ids = {link.customer_id for link in links}

    customer_stmt = select(Customer).order_by(Customer.name)
    if visible_codes is not None:
        customer_stmt = customer_stmt.where(
            Customer.id.in_(customer_ids) if customer_ids else Customer.id == -1
        )
    customers = db.scalars(customer_stmt).all()

    package_stmt = select(WorkPackage).order_by(WorkPackage.effective_from.desc(), WorkPackage.id.desc())
    if visible_codes is not None:
        package_stmt = package_stmt.where(
            WorkPackage.warehouse_code.in_(codes) if codes else WorkPackage.id == -1
        )
    packages = db.scalars(package_stmt).all()
    package_customer_ids = {package.customer_id for package in packages}
    customer_ids.update(package_customer_ids)

    contract_stmt = select(CustomerContract).order_by(
        CustomerContract.effective_from.desc(), CustomerContract.id.desc()
    )
    if visible_codes is not None:
        contract_stmt = contract_stmt.where(
            CustomerContract.customer_id.in_(customer_ids) if customer_ids else CustomerContract.id == -1
        )
    contracts = db.scalars(contract_stmt).all()

    # Include a customer's basic display label when an existing package references an
    # inactive or legacy client whose site link is no longer present.
    if package_customer_ids - {customer.id for customer in customers}:
        missing_ids = package_customer_ids - {customer.id for customer in customers}
        customers.extend(db.scalars(select(Customer).where(Customer.id.in_(missing_ids))).all())

    from backend.services.may_work import werk_hourly_warnings
    hourly = werk_hourly_warnings(db, package_ids=[package.id for package in packages])
    return {
        "customers": [
            {"id": customer.id, "name": customer.name, "is_active": customer.is_active}
            for customer in customers
        ],
        "warehouses": [
            {"code": warehouse.code, "name": warehouse.name, "address": warehouse.address}
            for warehouse in warehouses
        ],
        "customer_warehouse_links": [
            {
                "id": link.id,
                "customer_id": link.customer_id,
                "warehouse_code": link.warehouse_code,
                "created_at": link.created_at,
            }
            for link in links
        ],
        # topic 3 (read-only, never blocks): a Werkvertrag package priced by the hour — on the package and on its contract
        "contracts": [{**_contract_dict(contract), "compliance_warnings": [
            w for w in hourly.values() if w["customer_contract_id"] == contract.id]} for contract in contracts],
        "work_packages": [{**_package_dict(package), "compliance_warnings": [hourly[package.id]] if package.id in hourly else []}
                          for package in packages],
    }


@router.post("/customer-warehouse-links", status_code=201)
def create_customer_warehouse_link(
    body: CustomerWarehouseLinkIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _authorize(user, write=True)
    code = body.warehouse_code.strip().upper()
    customer = _require_customer_access(db, user, body.customer_id)
    if not customer.is_active:
        raise HTTPException(422, "Cannot link an inactive customer")
    warehouse = _require_warehouse_access(db, user, code)
    if warehouse.status != "active":
        raise HTTPException(422, "Cannot link an inactive warehouse")
    from backend.services.org import refuse_office
    refuse_office(db, code, "关联甲方")
    existing = db.scalar(select(CustomerWarehouseLink).where(
        CustomerWarehouseLink.customer_id == body.customer_id,
        CustomerWarehouseLink.warehouse_code == code,
    ))
    if existing:
        raise HTTPException(409, "This customer is already linked to the warehouse")
    link = CustomerWarehouseLink(customer_id=body.customer_id, warehouse_code=code)
    db.add(link)
    _flush(db)
    _audit(db, user, "delivery.link.create", "customer_warehouse_links", link.id,
           f"customer_id={body.customer_id}; warehouse_code={code}")
    _commit(db)
    db.refresh(link)
    return {"id": link.id, "customer_id": link.customer_id, "warehouse_code": link.warehouse_code}


@router.delete("/customer-warehouse-links/{link_id}")
def delete_customer_warehouse_link(
    link_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _authorize(user, write=True)
    link = db.get(CustomerWarehouseLink, link_id)
    if link is None:
        raise HTTPException(404, "Client warehouse link not found")
    _require_customer_access(db, user, link.customer_id)
    _require_warehouse_access(db, user, link.warehouse_code)
    package_exists = db.scalar(select(WorkPackage.id).where(
        WorkPackage.customer_id == link.customer_id,
        WorkPackage.warehouse_code == link.warehouse_code,
    ).limit(1))
    if package_exists:
        raise HTTPException(409, "This link is referenced by a work package and must be kept for historical records")
    _audit(db, user, "delivery.link.delete", "customer_warehouse_links", link.id,
           f"customer_id={link.customer_id}; warehouse_code={link.warehouse_code}")
    db.delete(link)
    _commit(db)
    return {"ok": True}


def _apply_contract(db: Session, user: User, contract: CustomerContract, body: ContractIn) -> None:
    _validate_dates(body.effective_from, body.effective_until)
    customer = _require_customer_access(db, user, body.customer_id)
    if not customer.is_active and contract.id is None:
        raise HTTPException(422, "Cannot create a contract for an inactive customer")
    data = body.model_dump()
    from backend.services import group as G
    entity = db.get(G.LegalEntity, body.entity_id) if body.entity_id else None
    if body.entity_id and entity is None:
        raise HTTPException(404, "集团公司不存在")
    if entity is None and G.has_entities(db):
        raise HTTPException(422, "请选择签约的集团公司（派遣合同只能由有派遣许可的公司签，承揽合同由承揽公司签）")
    problem = G.check_contract_model(entity, body.delivery_model)
    if problem:
        raise HTTPException(422, problem)
    data["contract_no"] = body.contract_no.strip().upper()
    data["title"] = body.title.strip()
    data["currency"] = body.currency.upper()
    if body.deemed_acceptance_werktage is None:
        data.pop("deemed_acceptance_werktage")   # keep the stored N (column default 5 on create)
    elif contract.id and contract.deemed_acceptance_werktage != body.deemed_acceptance_werktage:
        _audit(db, user, "contract.deemed_werktage", "customer_contracts", contract.id,
               f"{contract.deemed_acceptance_werktage} → {body.deemed_acceptance_werktage}")
    if contract.id:
        packages = db.scalars(select(WorkPackage).where(
            WorkPackage.customer_contract_id == contract.id
        )).all()
        if packages and contract.customer_id != body.customer_id:
            raise HTTPException(409, "Contract customer cannot change while work packages exist")
        if body.status in {"expired", "cancelled"} and any(p.status == "active" for p in packages):
            raise HTTPException(409, "Complete or pause the contract's active work packages before ending it")
        if any(p.delivery_model != body.delivery_model for p in packages):
            raise HTTPException(409, "Delivery model cannot change while work packages use the current model")
        for package in packages:
            if package.effective_from < body.effective_from:
                raise HTTPException(409, "Contract start date would invalidate an existing work package")
            if body.effective_until and (
                package.effective_until is None or package.effective_until > body.effective_until
            ):
                raise HTTPException(409, "Contract end date would invalidate an existing work package")
    for key, value in data.items():
        setattr(contract, key, value)


@router.post("/contracts", status_code=201)
def create_contract(
    body: ContractIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    _authorize(user, write=True)
    contract = CustomerContract()
    _apply_contract(db, user, contract, body)
    contract.created_by_user_id = user.id
    db.add(contract)
    _flush(db)
    _audit(db, user, "delivery.contract.create", "customer_contracts", contract.id,
           f"contract_no={contract.contract_no}; customer_id={contract.customer_id}")
    _commit(db)
    db.refresh(contract)
    return _contract_dict(contract)


@router.put("/contracts/{contract_id}")
def update_contract(
    contract_id: int,
    body: ContractIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _authorize(user, write=True)
    contract = db.get(CustomerContract, contract_id)
    if contract is None:
        raise HTTPException(404, "Contract not found")
    _require_customer_access(db, user, contract.customer_id)
    # B2-P3: e.g. the signing company changed from Yuan Bo to CDW while Yuan Bo employees are placed on its packages
    # (unlicensed leasing): checked like a contract of an employee (0.3). Only the signing company matters to the rules
    # here (customer and delivery model are locked while packages exist, above); other edits skip the check
    package_ids = db.scalars(select(WorkPackage.id).where(WorkPackage.customer_contract_id == contract.id)).all() \
        if body.entity_id != contract.entity_id else []
    with _placements_unchanged(db, package_ids, "这样改甲方合同会让下面的驻场违反派遣 / 雇主规则，请先结束或改派这些驻场，"
                                                "或者另签一份甲方合同"):
        _apply_contract(db, user, contract, body)
    _audit(db, user, "delivery.contract.update", "customer_contracts", contract.id,
           f"contract_no={body.contract_no.strip().upper()}; customer_id={body.customer_id}")
    _commit(db)
    db.refresh(contract)
    return _contract_dict(contract)


def _apply_package(
    db: Session,
    user: User,
    package: WorkPackage,
    body: WorkPackageIn,
) -> None:
    _validate_dates(body.effective_from, body.effective_until)
    contract = db.get(CustomerContract, body.customer_contract_id)
    if contract is None:
        raise HTTPException(404, "Contract not found")
    customer = _require_customer_access(db, user, contract.customer_id)
    if package.id is None and not customer.is_active:
        raise HTTPException(422, "Cannot create a work package for an inactive customer")
    warehouse = _require_warehouse_access(db, user, body.warehouse_code)
    if warehouse.status != "active":
        raise HTTPException(422, "Cannot assign a work package to an inactive warehouse")
    if contract.status in {"expired", "cancelled"}:
        raise HTTPException(422, "Cannot create or update a package under an expired or cancelled contract")
    if body.delivery_model != contract.delivery_model:
        # A Werkvertrag package staffed like temporary agency work (or vice versa) risks
        # covert labour leasing (verdeckte Arbeitnehmerüberlassung, § 9 AÜG).
        raise HTTPException(422, "Work package delivery model must match the customer contract")
    if body.status == "active" and contract.status != "active":
        raise HTTPException(422, "Activate the customer contract before activating its work package")
    code = warehouse.code.upper()
    linked = db.scalar(select(CustomerWarehouseLink.id).where(
        CustomerWarehouseLink.customer_id == contract.customer_id,
        CustomerWarehouseLink.warehouse_code == code,
    ).limit(1))
    if not linked:
        raise HTTPException(422, "The selected warehouse is not linked to this customer")
    if body.effective_from < contract.effective_from:
        raise HTTPException(422, "Work package starts before the customer contract")
    if contract.effective_until and (
        body.effective_until is None or body.effective_until > contract.effective_until
    ):
        raise HTTPException(422, "Work package must end within the customer contract period")

    if package.id:
        from backend.models.clock import ClockEvent
        from backend.models.container import ContainerRecord
        from backend.models.operation import OperationLog
        from backend.models.timesheet import Timesheet
        from backend.models.verification import VerificationCase

        referenced = any((
            db.scalar(select(Timesheet.id).where(Timesheet.work_package_id == package.id).limit(1)),
            db.scalar(select(ClockEvent.id).where(ClockEvent.work_package_id == package.id).limit(1)),
            db.scalar(select(OperationLog.id).where(OperationLog.work_package_id == package.id).limit(1)),
            db.scalar(select(ContainerRecord.id).where(ContainerRecord.work_package_id == package.id).limit(1)),
            db.scalar(select(VerificationCase.id).where(VerificationCase.work_package_id == package.id).limit(1)),
        ))
        identity_changed = any((
            package.customer_contract_id != body.customer_contract_id,
            package.customer_id != contract.customer_id,
            package.warehouse_code != code,
            package.delivery_model != body.delivery_model,
            package.effective_from != body.effective_from,
            package.effective_until != body.effective_until,
        ))
        if referenced and identity_changed:
            raise HTTPException(409, "Package identity and dates are locked after operational records reference it")

    data = body.model_dump()
    targets = data.pop("sla_targets", None)
    if "sla_targets" in body.model_fields_set:
        targets = {k: v for k, v in (targets or {}).items() if v is not None}
        data["sla_targets_json"] = json.dumps(targets, sort_keys=True) if targets else None
    data["customer_id"] = contract.customer_id
    from backend.services.org import refuse_office
    refuse_office(db, code, "建工作包")
    data["warehouse_code"] = code
    data["package_no"] = body.package_no.strip().upper()
    data["name"] = body.name.strip()
    data["service_line"] = body.service_line.strip()
    for key, value in data.items():
        setattr(package, key, value)


@router.post("/work-packages", status_code=201)
def create_work_package(
    body: WorkPackageIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _authorize(user, write=True)
    package = WorkPackage()
    _apply_package(db, user, package, body)
    db.add(package)
    _flush(db)
    _audit(db, user, "delivery.package.create", "work_packages", package.id,
           f"package_no={package.package_no}; warehouse_code={package.warehouse_code}")
    _commit(db)
    db.refresh(package)
    return _package_dict(package)


@router.put("/work-packages/{package_id}")
def update_work_package(
    package_id: int,
    body: WorkPackageIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _authorize(user, write=True)
    package = db.get(WorkPackage, package_id)
    if package is None:
        raise HTTPException(404, "Work package not found")
    _require_warehouse_access(db, user, package.warehouse_code)
    # B2-P3: a package moved to another client contract (another signing company), client or site under its placements;
    # name, notes, prices and SLA targets change nothing for the rules and skip the check
    moved = (body.customer_contract_id != package.customer_contract_id or body.delivery_model != package.delivery_model
             or body.warehouse_code.strip().upper() != (package.warehouse_code or "").upper())
    with _placements_unchanged(db, [package.id] if moved else [], "这样改工作包会让下面的驻场违反派遣 / 雇主规则或驻场重叠规则，"
                                                                   "请先结束或改派这些驻场"):
        _apply_package(db, user, package, body)
    _audit(db, user, "delivery.package.update", "work_packages", package.id,
           f"package_no={body.package_no.strip().upper()}; status={body.status}")
    _commit(db)
    db.refresh(package)
    return _package_dict(package)


# ── 价格: versioned price components of a work package (WorkPackageRate) ─────────────────────────────
# One price line = kind + basis (+ the counting unit of a 每件 price, + the operation of an operation-only price).
# A new version of a line ends the running one the day before it starts; it must start after the latest version.
# Employee hourly pay is checked against the statutory minimum wage on the start day (MiLoG). Same warehouse scope
# as the work package; prices are commercial, so admin / hr / mgr and also fin enter and end them (RATE_WRITE_ROLES),
# while the package itself stays with admin / hr / mgr.
RATE_KINDS = {
    "customer_receivable": "客户单价（应收）",
    "employee_payable": "员工工资",
    "subcontractor_payable": "分包价",
    "referral_commission": "推荐佣金",
}
RATE_BASES = {"hour": "每小时", "piece": "每件", "container": "每柜", "shift": "每班", "day": "每天", "fixed": "固定"}
RATE_BASIS_UNITS = {"hour": "h", "container": "柜", "shift": "班", "day": "天", "fixed": "固定"}  # 每件 keeps its own unit
WAGE_MODELS = {"hourly": "按小时", "piece": "计件", "guaranteed_piece": "计件 + 保底时薪", "hourly_plus_piece": "小时 + 计件奖励"}
RATE_STATES = {"current": "生效中", "upcoming": "将生效", "ended": "已结束", "draft": "草稿（不生效）"}
_RATE_MAX = Decimal("99999999.9999")   # Numeric(12, 4)
_CENT = Decimal("0.01")


class RateIn(BaseModel):
    """A new price version. Checked in Python (not by pydantic) so every refusal says in Chinese what to fix."""
    rate_kind: str = ""
    rate_basis: str = ""
    rate_amount: Optional[float] = None
    effective_from: date
    effective_until: Optional[date] = None
    unit_code: Optional[str] = None            # 每件 only: the counting unit (箱 / 托 / 件); empty = the package's unit
    operation_code: Optional[str] = None       # optional: a price for one operation only
    currency: Optional[str] = "EUR"
    wage_model: Optional[str] = None           # 员工工资 only
    guaranteed_hourly_floor: Optional[float] = None   # 员工工资 only: guaranteed hourly pay of a piece wage
    # 计费取整（分钟）, 每小时 prices except 员工工资: each timesheet row / job is rounded up to it before pricing (15 =
    # Abrechnung im 15-Minuten-Takt); a divisor of 60; empty = exact hours. A float so a refusal is in Chinese (_clean_rate).
    billing_increment_minutes: Optional[float] = None


class RateEndIn(BaseModel):
    effective_until: date   # the last day the price is valid


def _eur(value) -> str:
    return f"{float(value):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".") + " €"


def _money(value, what: str) -> Optional[Decimal]:
    if value is None:
        return None
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise HTTPException(422, f"{what}要填数字")
    if not amount.is_finite():
        raise HTTPException(422, f"{what}要填数字")
    if amount < 0:
        raise HTTPException(422, f"{what}不能是负数")
    if amount > _RATE_MAX:
        raise HTTPException(422, f"{what}太大了，请检查是不是多输了几个 0")
    return amount.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def _rate_package(db: Session, user: User, package_id: int, *, write: bool = False) -> WorkPackage:
    _authorize(user, roles=RATE_WRITE_ROLES if write else READ_ROLES)
    package = db.get(WorkPackage, package_id)
    if package is None:
        raise HTTPException(404, "工作包不存在")
    _require_warehouse_access(db, user, package.warehouse_code)
    return package


def _rate_line(kind: str, basis: str, unit_code: Optional[str], operation_code: Optional[str]) -> tuple:
    from backend.services.sla_report import unit_key
    return kind, basis, unit_key(unit_code) if basis == "piece" else "", (operation_code or "").strip().lower()


def _line_of(rate: WorkPackageRate) -> tuple:
    return _rate_line(rate.rate_kind, rate.rate_basis, rate.unit_code, rate.operation_code)


def _line_versions(db: Session, package_id: int, line: tuple) -> list[WorkPackageRate]:
    """The active versions of one price line (drafts never count)."""
    rows = db.scalars(select(WorkPackageRate).where(
        WorkPackageRate.work_package_id == package_id, WorkPackageRate.status == "active",
        WorkPackageRate.rate_kind == line[0], WorkPackageRate.rate_basis == line[1])).all()
    return [row for row in rows if _line_of(row) == line]


def _rate_state(rate: WorkPackageRate, on: date) -> str:
    if rate.status != "active":
        return "draft" if rate.status == "draft" else rate.status
    if rate.effective_from > on:
        return "upcoming"
    if rate.effective_until is not None and rate.effective_until < on:
        return "ended"
    return "current"


def _hourly_pay(kind: str, basis: str, amount, floor) -> Optional[Decimal]:
    """The hourly pay an employee wage promises: the hourly rate, or the guaranteed floor of a piece wage."""
    if kind != "employee_payable":
        return None
    value = amount if basis == "hour" else floor
    return None if value is None else Decimal(str(value))


def _minimum_wage_hint(db: Session, hourly: Optional[Decimal], start: date, until: Optional[date]) -> Optional[str]:
    """Non-blocking: the first day (from ``start`` while the price is valid) the minimum wage is above the hourly pay."""
    if hourly is None:
        return None
    from backend.models.hr_management import MinimumWageRule
    from backend.services.labor_law import minimum_wage_floor

    end = until or date(start.year + 2, 12, 31)
    days = {start} | {date(year, 1, 1) for year in range(start.year + 1, end.year + 1)}
    days |= set(db.scalars(select(MinimumWageRule.effective_from).where(
        MinimumWageRule.effective_from > start, MinimumWageRule.effective_from <= end)).all())
    for day in sorted(days):
        legal = Decimal(str(minimum_wage_floor(db, day)))
        if legal > hourly:
            return (f"{day.isoformat()} 起法定最低工资是 {_eur(legal)} / 小时（MiLoG），比这条工资高："
                    f"请录一条从 {day.isoformat()} 起的新价格")
    return None


def _rate_dict(db: Session, rate: WorkPackageRate, on: date, names: dict) -> dict:
    out = {column.name: getattr(rate, column.name) for column in WorkPackageRate.__table__.columns}
    out["rate_amount"] = float(rate.rate_amount)
    out["guaranteed_hourly_floor"] = None if rate.guaranteed_hourly_floor is None else float(rate.guaranteed_hourly_floor)
    state = _rate_state(rate, on)
    warning = None
    if state in ("current", "upcoming"):
        warning = _minimum_wage_hint(db, _hourly_pay(rate.rate_kind, rate.rate_basis, rate.rate_amount, rate.guaranteed_hourly_floor),
                                     max(rate.effective_from, on), rate.effective_until)
    out.update(kind_label=RATE_KINDS.get(rate.rate_kind, rate.rate_kind), basis_label=RATE_BASES.get(rate.rate_basis, rate.rate_basis),
               wage_model_label=WAGE_MODELS.get(rate.wage_model) if rate.wage_model else None, state=state,
               state_label=RATE_STATES.get(state, state), created_by=names.get(rate.created_by_user_id), warning=warning,
               increment_label=f"每 {rate.billing_increment_minutes} 分钟取整（向上）" if rate.billing_increment_minutes else None)
    return out


def _werk_hourly(db: Session, package: WorkPackage, on: date) -> dict:
    """Topic 3 (2.15 合同价): services/may_work.werk_hourly_warnings for one package — read-only, never blocks."""
    from backend.services.may_work import werk_hourly_warnings
    return werk_hourly_warnings(db, package_ids=[package.id], on=on)


def _hourly_margin(rates: list[WorkPackageRate], on: date, factor: float) -> dict:
    """客户价 − 员工时薪 × 雇主成本系数 = 毛利 / 小时, from the hourly rates valid on ``on``."""
    def pick(kind: str) -> Optional[WorkPackageRate]:
        rows = [r for r in rates if r.rate_kind == kind and r.rate_basis == "hour" and _rate_state(r, on) == "current"]
        # a package-wide price (no operation) wins over an operation-only one, then the newest version
        return max(rows, key=lambda r: (not (r.operation_code or "").strip(), r.effective_from, r.id)) if rows else None

    customer, wage = pick("customer_receivable"), pick("employee_payable")
    missing = [label for row, label in ((customer, "客户单价（应收）· 每小时"), (wage, "员工工资 · 每小时")) if row is None]
    if missing:
        return {"available": False, "text": "算每小时毛利还缺今天生效的：" + "、".join(missing)}
    if (customer.currency or "EUR") != (wage.currency or "EUR"):
        return {"available": False, "text": "客户价和员工工资的币种不同，不能直接相减"}
    price = Decimal(str(customer.rate_amount)).quantize(_CENT, rounding=ROUND_HALF_UP)
    hourly = Decimal(str(wage.rate_amount))
    cost = (hourly * Decimal(str(factor))).quantize(_CENT, rounding=ROUND_HALF_UP)
    margin = price - cost
    factor_text = f"{factor:.4f}".rstrip("0").rstrip(".").replace(".", ",")
    return {"available": True, "currency": customer.currency or "EUR",
            "customer_rate": float(price), "customer_rate_id": customer.id,
            "hourly_wage": float(hourly), "employee_rate_id": wage.id,
            "employer_cost_factor": factor, "employer_cost": float(cost), "margin_per_hour": float(margin),
            "margin_pct": float((margin / price).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)) if price else None,
            "loss": margin <= 0,
            "text": f"{_eur(price)} − {_eur(hourly)} × {factor_text} = {_eur(margin)} 毛利 / 小时"}


def _clean_rate(db: Session, package: WorkPackage, body: RateIn) -> dict:
    """The model's check constraints (plus MiLoG) in Python, so a refusal says in Chinese what to fix."""
    kind, basis = (body.rate_kind or "").strip(), (body.rate_basis or "").strip()
    if kind not in RATE_KINDS:
        raise HTTPException(422, "价格类型不对：只能选 " + " / ".join(RATE_KINDS.values()))
    if basis not in RATE_BASES:
        raise HTTPException(422, "计价方式不对：只能选 " + " / ".join(RATE_BASES.values()))
    amount = _money(body.rate_amount, "金额")
    if amount is None:
        raise HTTPException(422, "请填金额（数字，例如 28.50）")
    floor = _money(body.guaranteed_hourly_floor, "保底时薪")
    currency = (body.currency or "EUR").strip().upper()
    if len(currency) != 3 or not currency.isalpha():
        raise HTTPException(422, "币种填 3 个英文字母，例如 EUR")
    start, until = body.effective_from, body.effective_until
    if until is not None and until < start:
        raise HTTPException(422, f"结束日 {until} 不能早于开始日 {start}")
    if start < package.effective_from:
        raise HTTPException(422, f"工作包 {package.effective_from} 才开始，价格不能比这一天更早生效")
    if package.effective_until is not None and start > package.effective_until:
        raise HTTPException(422, f"工作包 {package.effective_until} 就结束了，价格不能在这之后才生效")
    unit = RATE_BASIS_UNITS.get(basis) or (body.unit_code or "").strip() or (package.min_volume_unit or "").strip() or "件"
    if len(unit) > 20:
        raise HTTPException(422, "计件单位最多 20 个字")
    operation = (body.operation_code or "").strip() or None
    if operation and len(operation) > 50:
        raise HTTPException(422, "作业代码最多 50 个字")
    wage_model = (body.wage_model or "").strip() or None
    if kind != "employee_payable":
        if wage_model or floor is not None:
            raise HTTPException(422, "只有「员工工资」才填工资方式和保底时薪")
    else:
        wage_model = wage_model or ("hourly" if basis == "hour" else "piece" if basis in ("piece", "container") else None)
        if wage_model is not None and wage_model not in WAGE_MODELS:
            raise HTTPException(422, "工资方式不对：只能选 " + " / ".join(WAGE_MODELS.values()))
        if wage_model == "hourly" and basis != "hour":
            raise HTTPException(422, "工资方式「按小时」的计价方式要选「每小时」")
        if wage_model in ("piece", "guaranteed_piece") and basis not in ("piece", "container"):
            raise HTTPException(422, "计件工资的计价方式要选「每件」或「每柜」")
        if wage_model == "guaranteed_piece" and floor is None:
            raise HTTPException(422, "「计件 + 保底时薪」要填保底时薪（每小时至少拿多少）")
        from backend.services.labor_law import minimum_wage_floor

        legal = Decimal(str(minimum_wage_floor(db, start)))
        if basis == "hour" and amount < legal:
            raise HTTPException(422, f"员工时薪 {_eur(amount)} 低于 {start} 当天的法定最低工资 {_eur(legal)} / 小时"
                                     f"（MiLoG § 1 Mindestlohngesetz）：不能保存，时薪至少填 {_eur(legal)}")
        if floor is not None and floor < legal:
            raise HTTPException(422, f"保底时薪 {_eur(floor)} 低于 {start} 当天的法定最低工资 {_eur(legal)} / 小时"
                                     f"（MiLoG § 1 Mindestlohngesetz）：计件也要保证每小时至少 {_eur(legal)}")
    increment = _billing_increment(kind, basis, body.billing_increment_minutes)
    return {"rate_kind": kind, "rate_basis": basis, "unit_code": unit, "operation_code": operation, "rate_amount": amount,
            "currency": currency, "wage_model": wage_model, "guaranteed_hourly_floor": floor,
            "billing_increment_minutes": increment, "effective_from": start, "effective_until": until}


def _billing_increment(kind: str, basis: str, value) -> Optional[int]:
    """计费取整（分钟）: only for an hourly price that is billed (never 员工工资: pay follows the exact hours); 6, 12, 15, 30 or
    60 minutes — the increments whose every multiple is a finite hour value (6 → 0,1 h; 15 → 0,25 h), so the invoice line's
    hours × price is the exact amount of the billed minutes. 5 / 10 / 20 are refused: 10 Min. = 0,1666… h, and the 4-decimal
    hours 0,1667 × 95 € gave 15,84 € instead of 15,83 €. A price saved earlier with such an increment still bills, never
    higher than its minutes (finance._billed_hours), with a warning on the draft."""
    if value is None or value == "" or value == 0:
        return None
    try:
        minutes = float(value)
    except (TypeError, ValueError):
        raise HTTPException(422, "计费取整（分钟）要填整数，例如 15")
    if not math.isfinite(minutes) or minutes != int(minutes):
        raise HTTPException(422, "计费取整（分钟）要填整数，例如 15")
    minutes = int(minutes)
    if basis != "hour":
        raise HTTPException(422, "计费取整只用于「每小时」的价格：按件 / 按柜 / 按班 / 按天的价格不取整，请清空「计费取整（分钟）」")
    if kind == "employee_payable":
        raise HTTPException(422, "员工工资不能取整：工资按实际工时算。计费取整只填在客户单价（应收）或分包价上")
    if minutes not in (6, 12, 15, 30, 60):
        hours = f"{math.floor(minutes * 10000 / 60) / 10000:.4f}".replace(".", ",")
        hint = (f"{minutes} 分钟换算成小时是无限小数（{minutes} 分钟 = {hours}… 小时），账单金额可能差 1 分。"
                if 1 <= minutes <= 60 and (minutes * 10000) % 60 else "")
        raise HTTPException(422, "计费取整（分钟）只能选 6、12、15、30 或 60（15 = 每开始的 15 分钟计一次）：账单按小时数 × 时薪计算，"
                                 f"这几种换算成小时正好是有限小数（6 分钟 = 0,1 小时）。{hint}"
                                 "客户合同约定的是 5、10 或 20 分钟取整的，请先和客户改成上面一种，或者不填（按实际分钟计，不会多收）")
    return minutes


def _user_names(db: Session, rates) -> dict:
    ids = {rate.created_by_user_id for rate in rates if rate.created_by_user_id}
    if not ids:
        return {}
    return {u.id: u.display_name or u.username for u in db.scalars(select(User).where(User.id.in_(ids))).all()}


@router.get("/packages/{package_id}/rates")
def list_package_rates(
    package_id: int,
    on: Optional[date] = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Every price version of the work package (newest first) with its state on ``on`` (default today), the
    employer cost factor, the hourly margin and which customer price the SLA shortfall billing uses."""
    package = _rate_package(db, user, package_id)
    from backend.services import cost_calculator, sla_report
    from backend.services.access import business_date
    from backend.services.labor_law import minimum_wage_floor

    day = on or business_date()
    rates = db.scalars(select(WorkPackageRate).where(WorkPackageRate.work_package_id == package.id)
                       .order_by(WorkPackageRate.effective_from.desc(), WorkPackageRate.id.desc())).all()
    names = _user_names(db, rates)
    factor = cost_calculator.employer_cost_factor()
    try:
        _authorize(user, roles=RATE_WRITE_ROLES)
        can_write = True
    except HTTPException:
        can_write = False
    shortfall = None
    if package.min_monthly_volume:
        unit = (package.min_volume_unit or "").strip()
        basis = sla_report.rate_basis_for_unit(unit)
        found = sla_report.customer_rate(db, package, day, day) if unit else None
        label = "客户单价（应收）· " + RATE_BASES[basis] + (f" · 单位「{unit}」" if basis == "piece" else "") + " · 不限作业"
        text = (f"月报的最低承诺量补差用：{label}" + ("" if found else "——现在没有生效的这种价格，月报会显示「缺单价」")
                if unit else "工作包填了最低承诺量但没填承诺量单位：先在上面填「承诺量单位」，月报才知道用哪种价格")
        shortfall = {"basis": basis, "basis_label": RATE_BASES[basis], "unit": unit, "rate_id": found.id if found else None, "text": text}
    from backend.models.operation import OperationType
    # 作业代码 choices for an operation-only price (the code the invoice matches operation logs / containers by)
    operation_options = [{"code": t.code, "name": t.name, "unit": t.unit} for t in db.scalars(
        select(OperationType).where(OperationType.is_active.is_(True)).order_by(OperationType.code)).all()
        if not t.warehouse_code or t.warehouse_code == package.warehouse_code]
    return {
        "package": {"id": package.id, "package_no": package.package_no, "name": package.name,
                    "warehouse_code": package.warehouse_code, "delivery_model": package.delivery_model,
                    "effective_from": package.effective_from, "effective_until": package.effective_until,
                    "min_monthly_volume": package.min_monthly_volume, "min_volume_unit": package.min_volume_unit},
        "as_of": day,
        "rates": [_rate_dict(db, rate, day, names) for rate in rates],
        "employer_cost_factor": factor,
        "minimum_wage": minimum_wage_floor(db, day),
        "margin": _hourly_margin(rates, day, factor),
        "shortfall_price": shortfall,
        "operation_options": operation_options,
        "can_write": can_write,
        # topic 3 (read-only): a Werkvertrag package with an hourly customer price
        "compliance_warnings": list(_werk_hourly(db, package, day).values()),
    }


@router.post("/packages/{package_id}/rates", status_code=201)
def create_package_rate(
    package_id: int,
    body: RateIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """A new price version from a start day; the running version of the same price line ends the day before."""
    package = _rate_package(db, user, package_id, write=True)
    data = _clean_rate(db, package, body)
    versions = _line_versions(db, package.id, _rate_line(data["rate_kind"], data["rate_basis"], data["unit_code"], data["operation_code"]))
    label = f"{RATE_KINDS[data['rate_kind']]} · {RATE_BASES[data['rate_basis']]}" + (
        f" · {data['unit_code']}" if data["rate_basis"] == "piece" else "") + (f" · 作业 {data['operation_code']}" if data["operation_code"] else "")
    if versions:
        latest = max(versions, key=lambda r: (r.effective_from, r.id))
        if data["effective_from"] <= latest.effective_from:
            raise HTTPException(422, f"「{label}」已经有一版从 {latest.effective_from} 起的价格：新价格的开始日必须晚于 "
                                     f"{latest.effective_from}（同一天或更早都不行，历史价格不能改写）")
    cut = data["effective_from"] - timedelta(days=1)
    closed = []
    for row in versions:
        if row.effective_until is None or row.effective_until >= data["effective_from"]:
            closed.append({"id": row.id, "effective_from": row.effective_from, "previous_until": row.effective_until, "effective_until": cut})
            row.effective_until = cut
    rate = WorkPackageRate(work_package_id=package.id, status="active", created_by_user_id=user.id, **data)
    db.add(rate)
    _flush(db)
    closed_text = ", ".join(f"#{c['id']} until {c['effective_until']}" for c in closed) or "-"
    _audit(db, user, "delivery.rate.create", "work_package_rates", rate.id,
           f"package_no={package.package_no}; kind={rate.rate_kind}; basis={rate.rate_basis}; unit={rate.unit_code}; "
           f"operation={rate.operation_code or '-'}; increment_min={rate.billing_increment_minutes or '-'}; "
           f"amount={rate.rate_amount} {rate.currency}; from={rate.effective_from}; until={rate.effective_until or '-'}; closed={closed_text}")
    _commit(db)
    db.refresh(rate)
    from backend.services.access import business_date

    hint = _minimum_wage_hint(db, _hourly_pay(rate.rate_kind, rate.rate_basis, rate.rate_amount, rate.guaranteed_hourly_floor),
                              rate.effective_from, rate.effective_until)
    warnings = [hint] if hint else []
    if rate.rate_kind == "customer_receivable" and rate.rate_basis == "hour":
        # topic 3: saved all the same (read-only warning, never blocks)
        warnings += [w["text"] for w in _werk_hourly(db, package, business_date()).values()]
    return {"rate": _rate_dict(db, rate, business_date(), _user_names(db, [rate])), "closed": closed,
            "warnings": warnings}


@router.post("/rates/{rate_id}/end")
def end_package_rate(
    rate_id: int,
    body: RateEndIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Let a price version end on a day (its last valid day); it stays in the history."""
    _authorize(user, roles=RATE_WRITE_ROLES)
    rate = db.get(WorkPackageRate, rate_id)
    if rate is None:
        raise HTTPException(404, "价格不存在")
    package = _rate_package(db, user, rate.work_package_id, write=True)
    if rate.status != "active":
        raise HTTPException(422, "这条价格不是生效状态，不需要结束")
    until = body.effective_until
    if until < rate.effective_from:
        raise HTTPException(422, f"结束日 {until} 不能早于这条价格的开始日 {rate.effective_from}（结束日是最后有效的一天）")
    later = sorted((r for r in _line_versions(db, package.id, _line_of(rate))
                    if r.id != rate.id and r.effective_from > rate.effective_from), key=lambda r: r.effective_from)
    if later and until >= later[0].effective_from:
        raise HTTPException(422, f"{later[0].effective_from} 起已经有新一版价格，这一版最晚只能到 "
                                 f"{later[0].effective_from - timedelta(days=1)}")
    previous = rate.effective_until
    rate.effective_until = until
    _audit(db, user, "delivery.rate.end", "work_package_rates", rate.id,
           f"package_no={package.package_no}; kind={rate.rate_kind}; basis={rate.rate_basis}; amount={rate.rate_amount} {rate.currency}; "
           f"from={rate.effective_from}; until {previous or '-'} -> {until}")
    _commit(db)
    db.refresh(rate)
    from backend.services.access import business_date

    return _rate_dict(db, rate, business_date(), _user_names(db, [rate]))
