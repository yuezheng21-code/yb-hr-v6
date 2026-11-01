"""Scoped management API for customer contracts and warehouse work packages."""
from __future__ import annotations

import json
from datetime import date
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.audit_log import AuditLog
from backend.models.domain import CustomerContract, CustomerWarehouseLink, WorkPackage
from backend.models.finance import Customer
from backend.models.warehouse import Warehouse
from backend.models.user import User
from backend.services.access import effective_warehouse_codes, require_roles

router = APIRouter(prefix="/api/v1/delivery", tags=["delivery setup"])

READ_ROLES = {"admin", "hr", "mgr", "fin"}
WRITE_ROLES = {"admin", "hr", "mgr"}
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


class SlaTargetsIn(BaseModel):
    """Warehouse-side SLA targets measured with the paired WMS's daily KPIs (empty = not measured)."""
    receiving_accuracy: Optional[float] = Field(default=None, ge=0, le=1)   # 收货准确率, ratio
    same_day_rate: Optional[float] = Field(default=None, ge=0, le=1)        # 当日发出率, ratio
    inventory_accuracy: Optional[float] = Field(default=None, ge=0, le=1)   # 账实相符率, ratio
    damage_per_10k: Optional[float] = Field(default=None, ge=0, le=10000)   # 货损上限，每万件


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


def _authorize(user: User, *, write: bool = False) -> None:
    require_roles(user, WRITE_ROLES if write else READ_ROLES)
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
        "contracts": [_contract_dict(contract) for contract in contracts],
        "work_packages": [_package_dict(package) for package in packages],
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
    _apply_package(db, user, package, body)
    _audit(db, user, "delivery.package.update", "work_packages", package.id,
           f"package_no={body.package_no.strip().upper()}; status={body.status}")
    _commit(db)
    db.refresh(package)
    return _package_dict(package)
