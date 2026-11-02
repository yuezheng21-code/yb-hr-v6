"""费用标准与毛利测算 API (docs/逆向处理与售后维修专项方案.md 4.3, contract C3): cost parameters per legal entity, standard
minutes per operation code (both versioned by start day), the cost table with minimum prices, and the check of a work
package's prices against it. Admin, finance and managers only — never workers; prices and wage assumptions stay
internal. Nothing here changes a price, a wage or an invoice."""
from __future__ import annotations

from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.audit_log import AuditLog
from backend.models.cost_model import CostParameterSet, OperationCostStandard
from backend.models.user import User
from backend.services import cost_model as cm
from backend.services.access import business_date, effective_warehouse_codes, require_roles

router = APIRouter(prefix="/api/v1/cost-model", tags=["cost model"])

ROLES = {"admin", "fin", "mgr"}
PACKAGE_STATUSES = ("draft", "active", "paused")


def _authorize(user: User) -> None:
    require_roles(user, ROLES, "费用标准与毛利测算只给管理员、财务和经理看")
    if user.role != "admin" and getattr(user, "bound_supplier_id", None):
        raise HTTPException(403, "供应商账号不能看成本测算")


def _ready(db: Session) -> None:
    """The default parameters and standard minutes exist (created once, never overwritten)."""
    if cm.ensure_defaults(db):
        db.commit()


def _audit(db: Session, user: User, action: str, table: str, target_id: int, detail: str) -> None:
    db.add(AuditLog(username=getattr(user, "username", "") or "", user_display=getattr(user, "display_name", None),
                    action=action, target_table=table, target_id=str(target_id), detail=detail[:1000]))


def _visible_package(db: Session, user: User, package_id: int):
    from backend.models.domain import WorkPackage
    pkg = db.get(WorkPackage, package_id)
    if pkg is None:
        raise HTTPException(404, "工作包不存在")
    codes = effective_warehouse_codes(db, user)
    if codes is not None and (pkg.warehouse_code or "").upper() not in codes:
        raise HTTPException(403, "这个工作包不在你的仓库范围里")
    return pkg


class ParametersIn(BaseModel):
    entity_id: Optional[int] = None
    effective_from: date
    wage_l1: Optional[float] = None
    wage_l2: Optional[float] = None
    wage_l3: Optional[float] = None
    wage_efk: Optional[float] = None
    allowance_l1: Optional[float] = 0
    allowance_l2: Optional[float] = 0
    allowance_l3: Optional[float] = 0
    allowance_efk: Optional[float] = 0
    employer_rate: Optional[float] = None          # 0.23 = 23 %
    non_productive_share: Optional[float] = None   # 0.15 = 15 %
    overhead_per_hour: Optional[float] = None
    target_margin: Optional[float] = None          # 0.25 = 25 %
    note: Optional[str] = None


class StandardIn(BaseModel):
    operation_code: str
    effective_from: date
    basis: str = "unit"
    minutes: Optional[float] = None
    level: str = "L1"
    unit_label: Optional[str] = None
    materials: Optional[float] = 0
    note: Optional[str] = None


@router.get("/parameters")
def list_parameters(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Every parameter version (default + per legal entity), newest first, with its state today."""
    _authorize(user)
    _ready(db)
    from backend.models.group import LegalEntity

    today = business_date()
    entities = [{"id": e.id, "code": e.code, "name": e.short_name or e.name}
                for e in db.scalars(select(LegalEntity).order_by(LegalEntity.id)).all()]
    names = {e["id"]: e["name"] for e in entities}
    rows = db.scalars(select(CostParameterSet).order_by(CostParameterSet.entity_id, CostParameterSet.effective_from)).all()
    out = []
    for i, row in enumerate(rows):
        nxt = rows[i + 1] if i + 1 < len(rows) and rows[i + 1].entity_id == row.entity_id else None
        d = cm.params_dict(row, names)
        d["state"] = cm.version_state(row.effective_from, nxt.effective_from if nxt else None, today)
        out.append(d)
    out.sort(key=lambda r: (r["entity_id"] is not None, r["entity_name"], r["effective_from"]), reverse=False)
    return {"today": today.isoformat(), "entities": entities, "versions": out,
            "minimum_wage": float(cm.minimum_wage(db, today)), "suggested_label": cm.SUGGESTED,
            "levels": [{"level": k, "label": v} for k, v in cm.LEVEL_LABELS.items()]}


@router.post("/parameters", status_code=201)
def create_parameters(body: ParametersIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """A new parameter version from a start day (today or later, after the latest one): older versions stay unchanged."""
    _authorize(user)
    _ready(db)
    row = cm.add_parameters(db, body.model_dump(), getattr(user, "display_name", None) or user.username, business_date())
    _audit(db, user, "cost_model.parameters.create", "cost_parameter_sets", row.id,
           f"entity={row.entity_id or 'default'}; from={row.effective_from}; L1={row.wage_l1 or 'MiLoG'}; L2={row.wage_l2}; "
           f"L3={row.wage_l3}; EFK={row.wage_efk}; employer={row.employer_rate}; idle={row.non_productive_share}; "
           f"overhead={row.overhead_per_hour}; margin={row.target_margin}")
    db.commit()
    db.refresh(row)
    return cm.params_dict(row, {})


@router.get("/standards")
def list_standards(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Standard minutes per operation code: the version valid today (or the next one) and every earlier version, plus
    the operation codes that can get a standard."""
    _authorize(user)
    _ready(db)
    from backend.models.operation import OperationType

    today = business_date()
    types = {t.code.upper(): t for t in db.scalars(select(OperationType).order_by(OperationType.code)).all()}
    rows = db.scalars(select(OperationCostStandard).order_by(OperationCostStandard.operation_code,
                                                             OperationCostStandard.effective_from)).all()
    versions = []
    for i, row in enumerate(rows):
        nxt = rows[i + 1] if i + 1 < len(rows) and rows[i + 1].operation_code == row.operation_code else None
        d = cm.standard_dict(row)
        d["state"] = cm.version_state(row.effective_from, nxt.effective_from if nxt else None, today)
        t = types.get(row.operation_code)
        d["name"] = t.name if t else None
        versions.append(d)
    return {"today": today.isoformat(), "versions": versions,
            "operation_options": [{"code": t.code, "name": t.name, "unit": t.unit, "active": t.is_active} for t in types.values()],
            "levels": [{"level": k, "label": v} for k, v in cm.LEVEL_LABELS.items()],
            "bases": [{"basis": k, "label": v} for k, v in cm.BASIS_LABELS.items()], "suggested_label": cm.SUGGESTED}


@router.post("/standards", status_code=201)
def create_standard(body: StandardIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """A new standard version for one operation code from a start day (today or later, after the latest one)."""
    _authorize(user)
    _ready(db)
    row = cm.add_standard(db, body.model_dump(), getattr(user, "display_name", None) or user.username, business_date())
    _audit(db, user, "cost_model.standard.create", "operation_cost_standards", row.id,
           f"code={row.operation_code}; from={row.effective_from}; basis={row.basis}; minutes={row.minutes}; "
           f"level={row.level}; materials={row.materials}")
    db.commit()
    db.refresh(row)
    return cm.standard_dict(row)


@router.get("/calc")
def calc(on: Optional[date] = None, entity_id: Optional[int] = None,
         user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Per operation code on day ``on`` (default today) for one legal entity (none = default parameters): loaded hourly
    cost of its level, unit cost, minimum price (per unit and per hour)."""
    _authorize(user)
    _ready(db)
    return cm.calculate(db, on or business_date(), entity_id)


@router.get("/packages")
def list_packages(on: Optional[date] = None, warehouse_code: Optional[str] = None,
                  user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Visible work packages (draft / active / paused) with how many customer prices are below the minimum price and how
    many pay rates need a look."""
    _authorize(user)
    _ready(db)
    from backend.models.domain import WorkPackage

    day = on or business_date()
    stmt = select(WorkPackage).where(WorkPackage.status.in_(PACKAGE_STATUSES)).order_by(WorkPackage.warehouse_code, WorkPackage.package_no)
    codes = effective_warehouse_codes(db, user)
    if codes is not None:
        stmt = stmt.where(WorkPackage.warehouse_code.in_(codes or {"-"}))
    if warehouse_code:
        stmt = stmt.where(WorkPackage.warehouse_code == warehouse_code.strip().upper())
    out = []
    for pkg in db.scalars(stmt).all():
        check = cm.check_package(db, pkg, day)
        out.append({**check["package"], "entity_name": check["entity_name"], "below_minimum": check["below_minimum"],
                    "wage_warnings": check["wage_warnings"], "prices": len(check["rows"]), "summary": check["summary"]})
    return {"as_of": day.isoformat(), "packages": out}


@router.get("/packages/{package_id}")
def package_check(package_id: int, on: Optional[date] = None,
                  user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """One package: each current / upcoming customer price against the minimum price (below → 低于最低报价), each pay rate
    against the level's wage assumption and the minimum wage."""
    _authorize(user)
    _ready(db)
    return cm.check_package(db, _visible_package(db, user, package_id), on or business_date())
