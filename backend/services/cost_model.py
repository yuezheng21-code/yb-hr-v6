"""费用标准与毛利测算 (docs/逆向处理与售后维修专项方案.md 4.3, contract C3).

Per operation code (= fee code = WorkPackageRate.operation_code):
    loaded_hourly  = (wage + allowance) × (1 + employer_rate) ÷ (1 − non_productive_share) + overhead_per_hour
    unit_cost      = minutes × loaded_hourly ÷ 60 + materials
    minimum_price  = unit_cost ÷ (1 − target_margin)
Every amount is rounded UP to the cent, step by step, so the chain can be re-done by hand from the shown numbers and a
minimum price is never understated. Within a step every multiplication comes before the division, so an exact result
(10 × 32,22 € ÷ 60 = 5,37 €) is never pushed up a cent by a rounded intermediate quotient. Hourly codes (basis 'hour',
e.g. REP_LABOR in 15-minute blocks) are also given per hour: hourly_cost = loaded_hourly + materials × 60 ÷ minutes,
minimum per hour = hourly_cost ÷ (1 − margin).

Wages: L1 = the statutory minimum wage valid that day (labor_law.minimum_wage_floor: MinimumWageRule DE_GENERAL, 13,90 €
in 2026, 14,60 € from 2027) unless a higher L1 is set; L2 / L3 / EFK as set, but never below the minimum wage of the day.
Parameters come from the version valid that day of the legal entity (Yuan Bo / CDW / Rental 579), else of the default
row. The defaults below are suggestions (建议值，财务按实际改); a seed never overwrites a saved version.

Package check: each customer price (customer_receivable) of a work package is compared with the minimum price (below →
低于最低报价), each employee pay rate (employee_payable) with the wage assumption of the code's level (a package-wide
rate without a code: the highest level among the package's priced / mapped operation codes, named in the text) and with
the minimum wage — warnings only, nothing is blocked or changed, and nothing here touches pay or invoices."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.models.cost_model import COST_BASES, COST_LEVELS, CostParameterSet, OperationCostStandard

CENT = Decimal("0.01")
ZERO = Decimal("0")
SIXTY = Decimal("60")
LEVEL_LABELS = {"L1": "L1 在训 / 基础", "L2": "L2 合格", "L3": "L3 熟练 / 放行", "EFK": "EFK 电气专业人员"}
BASIS_LABELS = {"unit": "按件 / 按单位", "hour": "按小时（时间块）"}
SUGGESTED = "建议值，财务按实际改"
DEFAULT_FROM = date(2026, 1, 1)

# Cost model defaults (C3): wages per level (L1 = minimum wage of the day), allowance 0, employer cost 23 %,
# non-productive share 15 %, overhead 4,00 € per productive hour, target margin 25 %.
DEFAULT_PARAMETERS = {
    "wage_l1": None, "wage_l2": Decimal("15.50"), "wage_l3": Decimal("17.50"), "wage_efk": Decimal("19.50"),
    "allowance_l1": ZERO, "allowance_l2": ZERO, "allowance_l3": ZERO, "allowance_efk": ZERO,
    "employer_rate": Decimal("0.23"), "non_productive_share": Decimal("0.15"),
    "overhead_per_hour": Decimal("4.00"), "target_margin": Decimal("0.25"),
}

# Default standard minutes per code (C3): (code, basis, minutes, level, unit label, note)
DEFAULT_STANDARDS: tuple[tuple[str, str, str, str, str, str], ...] = (
    ("RET_RECEIPT", "unit", "1.5", "L1", "包裹", "到货扫码登记，按包裹"),
    ("RET_UNKNOWN", "unit", "6", "L1", "件", "无主件识别和货主认领"),
    ("RET_INSPECT", "unit", "3", "L1", "件", "开箱、清点配件、判断使用状态"),
    ("RET_GRADE", "unit", "2", "L2", "件", "按客户等级标准判定"),
    ("RET_PHOTO", "unit", "1.5", "L1", "件", "每件一组标准照片"),
    ("RET_VIDEO", "unit", "3", "L1", "段视频", "高价值件开箱视频"),
    ("REP_TEST", "unit", "12", "L2", "件", "R05a 脚本化功能测试 / 分流"),
    ("REP_DIAG", "unit", "20", "L2", "件", "只按 R05a 范围（脚本化测试、分流），不含电子故障诊断"),
    ("REP_LABOR", "hour", "15", "L2", "15 分钟", "只换模块；按 15 分钟一个时间块"),
    ("REP_SAFETY", "unit", "10", "EFK", "件", "维修后电气安全测试，只由 EFK 做；不计件"),
    ("DATA_WIPE", "unit", "6", "L2", "件", "只算操作人时间；擦除软件许可填在材料里"),
    ("MEDIA_DESTROY", "unit", "3", "L2", "件", "存储介质物理销毁"),
    ("RELABEL", "unit", "0.5", "L1", "件", "换标"),
    ("REPACK", "unit", "3", "L1", "件", "重新包装；包装材料填在材料里"),
    ("CLEAN", "unit", "6", "L2", "件", "清洁 / 外观翻新"),
    ("RTV", "unit", "8", "L1", "单", "退回供应商：拣出、装箱、交接"),
    ("LIQ_PREP", "unit", "20", "L1", "托", "清货批次准备"),
    ("DESTROY", "unit", "2", "L2", "件", "销毁处理（有审批、有交接单）；处置费另算"),
    ("BATT", "unit", "10", "L2", "件", "锂电池隔离和危险品包装；不计件"),
)

PARAM_FIELDS = tuple(DEFAULT_PARAMETERS)
WAGE_FIELD = {"L1": "wage_l1", "L2": "wage_l2", "L3": "wage_l3", "EFK": "wage_efk"}
ALLOWANCE_FIELD = {"L1": "allowance_l1", "L2": "allowance_l2", "L3": "allowance_l3", "EFK": "allowance_efk"}


# ── formatting (German numbers: 1.234,56 €) ─────────────────────────────────

def de_number(value, places: int = 2) -> str:
    d = Decimal(str(value)).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
    sign = "-" if d < 0 else ""
    whole, _, frac = f"{abs(d):.{places}f}".partition(".")
    groups = []
    while len(whole) > 3:
        groups.insert(0, whole[-3:])
        whole = whole[:-3]
    groups.insert(0, whole)
    return sign + ".".join(groups) + ("," + frac if places else "")


def eur(value) -> str:
    return f"{de_number(value)} €"


def pct(value) -> str:
    text = de_number(Decimal(str(value)) * 100, 2).rstrip("0").rstrip(",")
    return f"{text} %"


def minutes_text(value) -> str:
    return de_number(value, 2).rstrip("0").rstrip(",")


def ceil_cent(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_CEILING)


def dec(value) -> Decimal:
    return value if isinstance(value, Decimal) else Decimal(str(value))


# ── seed ────────────────────────────────────────────────────────────────────

def ensure_defaults(db: Session, actor: str = "系统默认值") -> int:
    """Create the default parameter row and the default standard of every C3 code once: only where nothing exists yet
    (a code with any saved version is left alone). Returns how many rows were added. Caller commits."""
    added = 0
    if db.scalar(select(CostParameterSet.id).where(CostParameterSet.entity_id.is_(None)).limit(1)) is None:
        db.add(CostParameterSet(entity_id=None, effective_from=DEFAULT_FROM, note=f"默认参数（{SUGGESTED}）",
                                created_by=actor, **DEFAULT_PARAMETERS))
        added += 1
    have = set(db.scalars(select(OperationCostStandard.operation_code)).all())
    for code, basis, minutes, level, unit, note in DEFAULT_STANDARDS:
        if code not in have:
            db.add(OperationCostStandard(operation_code=code, effective_from=DEFAULT_FROM, basis=basis, minutes=Decimal(minutes),
                                         level=level, unit_label=unit, materials=ZERO, note=f"{note}（{SUGGESTED}）",
                                         created_by=actor))
            added += 1
    if added:
        db.flush()
    return added


# ── versions valid on a day ─────────────────────────────────────────────────

def parameters_for(db: Session, entity_id: Optional[int], day: date) -> Optional[CostParameterSet]:
    """The entity's version valid on ``day``, else the default row's (an entity without own parameters that day)."""
    if entity_id is not None:
        row = db.scalar(select(CostParameterSet).where(CostParameterSet.entity_id == entity_id, CostParameterSet.effective_from <= day)
                        .order_by(CostParameterSet.effective_from.desc(), CostParameterSet.id.desc()).limit(1))
        if row is not None:
            return row
    return db.scalar(select(CostParameterSet).where(CostParameterSet.entity_id.is_(None), CostParameterSet.effective_from <= day)
                     .order_by(CostParameterSet.effective_from.desc(), CostParameterSet.id.desc()).limit(1))


def standard_for(db: Session, code: str, day: date) -> Optional[OperationCostStandard]:
    return db.scalar(select(OperationCostStandard).where(OperationCostStandard.operation_code == (code or "").strip().upper(),
                                                         OperationCostStandard.effective_from <= day)
                     .order_by(OperationCostStandard.effective_from.desc(), OperationCostStandard.id.desc()).limit(1))


def minimum_wage(db: Session, day: date) -> Decimal:
    from backend.services.labor_law import minimum_wage_floor
    return dec(minimum_wage_floor(db, day))


# ── the calculation ─────────────────────────────────────────────────────────

@dataclass
class LevelCost:
    level: str
    wage: Decimal
    configured: Optional[Decimal]
    allowance: Decimal
    loaded_hourly: Decimal
    note: Optional[str]
    formula: str


def level_cost(params: CostParameterSet, level: str, legal_minimum: Decimal) -> LevelCost:
    configured = getattr(params, WAGE_FIELD[level])
    configured = None if configured is None else dec(configured)
    note = None
    if configured is None:
        wage = legal_minimum
        note = "L1 按当天法定最低工资" if level == "L1" else f"{level} 没填工资，按当天法定最低工资"
    elif configured < legal_minimum:
        wage = legal_minimum
        note = f"{level} 工资假设 {eur(configured)} 低于当天法定最低工资 {eur(legal_minimum)}，按最低工资算"
    else:
        wage = configured
    allowance = dec(getattr(params, ALLOWANCE_FIELD[level]) or 0)
    rate, idle, overhead = dec(params.employer_rate), dec(params.non_productive_share), dec(params.overhead_per_hour)
    loaded = ceil_cent((wage + allowance) * (1 + rate) / (1 - idle) + overhead)
    formula = (f"({eur(wage)} + 津贴 {eur(allowance)}) × (1 + {pct(rate)}) ÷ (1 − {pct(idle)}) + 管理费 {eur(overhead)}"
               f" = {eur(loaded)} / 生产小时")
    return LevelCost(level, wage, configured, allowance, loaded, note, formula)


def code_cost(std: OperationCostStandard, lc: LevelCost, margin: Decimal) -> dict:
    """Unit cost and minimum price of one standard at one level cost (all steps rounded up to the cent)."""
    minutes, materials = dec(std.minutes), dec(std.materials or 0)
    # multiply before dividing: minutes ÷ 60 first leaves a non-terminating quotient (10 ÷ 60 = 0,1666…) whose last digit
    # the round-up turns into an extra cent (REP_SAFETY 10 × 32,22 ÷ 60 = 5,37 exactly, not 5,38)
    unit_cost = ceil_cent(minutes * lc.loaded_hourly / SIXTY + materials)
    unit_min = ceil_cent(unit_cost / (1 - margin))
    hourly_cost = ceil_cent(lc.loaded_hourly + materials * SIXTY / minutes)
    hourly_min = ceil_cent(hourly_cost / (1 - margin))
    unit = std.unit_label or ("15 分钟" if std.basis == "hour" else "件")
    formula = (f"{minutes_text(minutes)} 分钟 × {eur(lc.loaded_hourly)} ÷ 60 + 材料 {eur(materials)} = {eur(unit_cost)} / {unit}；"
               f"{eur(unit_cost)} ÷ (1 − {pct(margin)}) = 最低报价 {eur(unit_min)} / {unit}")
    if std.basis == "hour":
        formula += f"；每小时 {eur(hourly_cost)} ÷ (1 − {pct(margin)}) = {eur(hourly_min)} / 小时"
    return {"unit_cost": unit_cost, "minimum_price": unit_min, "hourly_cost": hourly_cost,
            "minimum_price_per_hour": hourly_min, "unit": unit, "formula": formula}


def _money(value: Optional[Decimal]) -> Optional[float]:
    return None if value is None else float(value)


def params_dict(params: CostParameterSet, entities: Optional[dict] = None) -> dict:
    out = {"id": params.id, "entity_id": params.entity_id, "effective_from": params.effective_from.isoformat(),
           "note": params.note, "created_by": params.created_by,
           "created_at": params.created_at.isoformat() if params.created_at else None}
    for field in PARAM_FIELDS:
        value = getattr(params, field)
        out[field] = None if value is None else float(value)
    if entities is not None:
        out["entity_name"] = entities.get(params.entity_id, "默认（所有公司）") if params.entity_id else "默认（所有公司）"
    return out


def standard_dict(std: OperationCostStandard) -> dict:
    return {"id": std.id, "operation_code": std.operation_code, "effective_from": std.effective_from.isoformat(),
            "basis": std.basis, "basis_label": BASIS_LABELS.get(std.basis, std.basis), "minutes": float(std.minutes),
            "level": std.level, "level_label": LEVEL_LABELS.get(std.level, std.level), "unit_label": std.unit_label,
            "materials": float(std.materials or 0), "note": std.note, "created_by": std.created_by,
            "created_at": std.created_at.isoformat() if std.created_at else None}


def _entity_names(db: Session) -> dict:
    from backend.models.group import LegalEntity
    return {e.id: e.short_name or e.name for e in db.scalars(select(LegalEntity)).all()}


def _no_params(day: date) -> HTTPException:
    return HTTPException(422, f"{day:%d.%m.%Y} 还没有生效的成本参数：先在「参数」里录一版（生效日不晚于这一天）")


def level_table(db: Session, params: CostParameterSet, day: date) -> dict:
    legal = minimum_wage(db, day)
    return {lv: level_cost(params, lv, legal) for lv in COST_LEVELS}


def calculate(db: Session, day: date, entity_id: Optional[int] = None, codes: Optional[list[str]] = None) -> dict:
    """The cost table of one day for one legal entity (None = default): per level the loaded hourly cost, per code with
    a standard valid that day the unit cost and minimum price (per unit; per hour as well)."""
    from backend.models.operation import OperationType

    params = parameters_for(db, entity_id, day)
    if params is None:
        raise _no_params(day)
    levels = level_table(db, params, day)
    margin = dec(params.target_margin)
    names = {t.code.upper(): t for t in db.scalars(select(OperationType)).all()}
    stds = db.scalars(select(OperationCostStandard).where(OperationCostStandard.effective_from <= day)
                      .order_by(OperationCostStandard.operation_code, OperationCostStandard.effective_from.desc(),
                                OperationCostStandard.id.desc())).all()
    current: dict[str, OperationCostStandard] = {}
    for s in stds:
        current.setdefault(s.operation_code, s)
    wanted = {c.strip().upper() for c in codes} if codes else None
    rows = []
    for code in sorted(current):
        if wanted is not None and code not in wanted:
            continue
        std = current[code]
        lc = levels[std.level]
        cost = code_cost(std, lc, margin)
        t = names.get(code)
        rows.append({"operation_code": code, "name": t.name if t else None, "name_de": t.name_de if t else None,
                     "op_unit": t.unit if t else None, "known_code": t is not None,
                     "standard": standard_dict(std), "level": std.level, "basis": std.basis,
                     "wage": float(lc.wage), "allowance": float(lc.allowance), "loaded_hourly": float(lc.loaded_hourly),
                     "unit": cost["unit"], "unit_cost": float(cost["unit_cost"]), "minimum_price": float(cost["minimum_price"]),
                     "hourly_cost": float(cost["hourly_cost"]), "minimum_price_per_hour": float(cost["minimum_price_per_hour"]),
                     "compare_per": "hour" if std.basis == "hour" else "unit",
                     "formula": f"{lc.formula}；{cost['formula']}",
                     "text": {"loaded_hourly": eur(lc.loaded_hourly), "unit_cost": eur(cost["unit_cost"]),
                              "minimum_price": eur(cost["minimum_price"]), "minimum_price_per_hour": eur(cost["minimum_price_per_hour"])}})
    entities = _entity_names(db)
    legal = minimum_wage(db, day)
    return {"as_of": day.isoformat(), "entity_id": entity_id,
            "entity_name": entities.get(entity_id) if entity_id else "默认（所有公司）",
            "parameters": params_dict(params, entities),
            "parameters_source": "entity" if params.entity_id is not None else "default",
            "parameters_note": (None if entity_id is None or params.entity_id is not None
                                else f"{entities.get(entity_id, entity_id)} 这一天没有自己的参数，按默认参数算"),
            "minimum_wage": float(legal), "minimum_wage_text": eur(legal),
            "levels": [{"level": lv, "label": LEVEL_LABELS[lv], "wage": float(c.wage), "configured_wage": _money(c.configured),
                        "allowance": float(c.allowance), "loaded_hourly": float(c.loaded_hourly), "note": c.note,
                        "formula": c.formula, "text": eur(c.loaded_hourly)} for lv, c in levels.items()],
            "rows": rows, "suggested_label": SUGGESTED,
            "rounding": "所有金额逐步向上取整到分：最低报价只会偏高，不会偏低"}


# ── package check ───────────────────────────────────────────────────────────

RATE_STATES_SHOWN = ("current", "upcoming")


def _rate_state(rate, day: date) -> str:
    if rate.status != "active":
        return rate.status
    if rate.effective_from > day:
        return "upcoming"
    if rate.effective_until is not None and rate.effective_until < day:
        return "ended"
    return "current"


def package_entity_id(db: Session, package) -> Optional[int]:
    from backend.models.domain import CustomerContract
    contract = db.get(CustomerContract, package.customer_contract_id)
    return contract.entity_id if contract else None


def _customer_check(rate, code: Optional[str], std, levels: dict, params, legal: Decimal) -> dict:
    amount, basis = dec(rate.rate_amount), rate.rate_basis
    margin = dec(params.target_margin)
    if (rate.currency or "EUR").upper() != "EUR":
        return {"status": "not_comparable", "text": f"币种是 {rate.currency}，测算按欧元，不能直接比较"}
    if basis not in ("hour", "piece"):
        return {"status": "not_comparable", "text": "按柜 / 班 / 天 / 固定价计费，和标准工时不能逐件比较"}
    if code is None:
        if basis == "piece":
            return {"status": "not_comparable", "text": "通用计件价没有作业代码，不知道是哪种作业：按作业代码录价格才能比较"}
        lc = levels["L1"]
        hourly_min = ceil_cent(lc.loaded_hourly / (1 - margin))
        below = amount < hourly_min
        return {"status": "below_minimum" if below else "ok", "compare_per": "hour", "level": "L1",
                "minimum_price": float(hourly_min), "cost": float(lc.loaded_hourly),
                "margin_pct": float(((amount - lc.loaded_hourly) / amount).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)) if amount else None,
                "text": (f"通用小时价，按最低等级 L1 估算：最低报价 {eur(hourly_min)} / 小时，客户价 {eur(amount)}"
                         + ("，低于最低报价" if below else ""))}
    if std is None:
        return {"status": "no_standard", "text": f"作业 {code} 还没有标准工时：先在「标准工时」里填，才能算最低报价"}
    lc = levels[std.level]
    cost = code_cost(std, lc, margin)
    per = "hour" if basis == "hour" else "unit"
    minimum = cost["minimum_price_per_hour"] if per == "hour" else cost["minimum_price"]
    unit_cost = cost["hourly_cost"] if per == "hour" else cost["unit_cost"]
    unit = "小时" if per == "hour" else cost["unit"]
    below = amount < minimum
    margin_pct = ((amount - unit_cost) / amount).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP) if amount else None
    return {"status": "below_minimum" if below else "ok", "compare_per": per, "level": std.level,
            "minimum_price": float(minimum), "cost": float(unit_cost),
            "margin_pct": None if margin_pct is None else float(margin_pct),
            "text": (f"客户价 {eur(amount)} / {unit}，成本 {eur(unit_cost)}，最低报价 {eur(minimum)}（{std.level}，"
                     f"目标毛利 {pct(margin)}）" + ("：低于最低报价" if below else ""))}


def package_codes(db: Session, package, rates) -> list[str]:
    """The operation codes a work package covers: those of its shown rates (current / upcoming, any kind), of its WMS
    order mappings and of the operation types its SOP / skill bindings name. Upper case, sorted."""
    from backend.models.operation import OperationType
    from backend.models.qualification import SkillRequirement, SopBinding
    from backend.models.wms_link import WmsOrderMapping

    codes = {(r.operation_code or "").strip().upper() for r in rates}
    type_ids: set[int] = set()
    for c, type_id in db.execute(select(WmsOrderMapping.operation_code, WmsOrderMapping.operation_type_id)
                                 .where(WmsOrderMapping.work_package_id == package.id, WmsOrderMapping.active == True)).all():  # noqa: E712
        codes.add((c or "").strip().upper())
        if type_id:
            type_ids.add(type_id)
    for model in (SopBinding, SkillRequirement):
        type_ids |= set(db.scalars(select(model.operation_type_id).where(model.work_package_id == package.id,
                                                                         model.operation_type_id.is_not(None))).all())
    if type_ids:
        codes |= {(c or "").strip().upper() for c in db.scalars(select(OperationType.code).where(OperationType.id.in_(type_ids))).all()}
    codes.discard("")
    return sorted(codes)


def highest_level(db: Session, codes: list[str], levels: dict, day: date) -> Optional[tuple[str, list[str]]]:
    """(level, codes at that level) of the highest wage assumption among the codes' standards valid on ``day``, or None
    when none of them has a standard. Highest = the highest wage of the day; on a tie the later level (L1 < L2 < L3 < EFK)."""
    found: dict[str, list[str]] = {}
    for c in codes:
        std = standard_for(db, c, day)
        if std is not None:
            found.setdefault(std.level, []).append(c)
    if not found:
        return None
    level = max(found, key=lambda lv: (levels[lv].wage, COST_LEVELS.index(lv)))
    return level, found[level]


def _wage_check(rate, code: Optional[str], std, levels: dict, legal: Decimal,
                package_level: Optional[tuple[str, list[str]]] = None) -> dict:
    """package_level: for a package-wide rate (no code) the highest level among the package's codes (highest_level);
    None there = none of them has a standard: L1, said so in the text."""
    amount, basis = dec(rate.rate_amount), rate.rate_basis
    if code is None and package_level is not None:
        level, level_codes = package_level
        what = f"本工作包作业里最高的工资档 {level}（{'、'.join(level_codes)}）的工资假设"
        need = "工作包整体工资要按最高资质的作业核对"
    elif code is None:
        level, level_codes = "L1", []
        what = " L1 工资假设（工作包的作业代码都没有标准工时，只能按最低档估算）"
        need = "这项作业的资质要求不清楚"
    else:
        level, level_codes = (std.level if std is not None else "L1"), []
        what = f" {level} 工资假设"
        need = f"这项作业要 {level} 资质"
    assumed = levels[level].wage
    floor = None if rate.guaranteed_hourly_floor is None else dec(rate.guaranteed_hourly_floor)
    if basis == "hour":
        hourly, how = amount, f"时薪 {eur(amount)}"
    elif basis == "piece" and std is not None and std.basis == "unit":
        # rounded DOWN to the cent: a pay rate is never shown higher than it is
        hourly = (amount * SIXTY / dec(std.minutes)).quantize(CENT, rounding=ROUND_FLOOR)
        how =f"计件 {eur(amount)} / {std.unit_label or '件'}，按标准 {minutes_text(std.minutes)} 分钟折合 {eur(hourly)} / 小时"
    else:
        return {"status": "not_comparable", "level": level,
                "text": "这条工资和标准工时对不上（没有作业代码或标准工时，或不是按小时 / 按件）：工资假设不检查"}
    warnings = []
    status = "ok"
    if hourly < legal and (floor is None or floor < legal):
        status = "below_minimum_wage"
        warnings.append(f"{how}，低于法定最低工资 {eur(legal)} / 小时（MiLoG）"
                        + ("：计件必须有不低于最低工资的保底时薪" if basis == "piece" else ""))
    elif hourly < assumed:
        status = "below_level_wage"
        warnings.append(f"{how}，低于{what} {eur(assumed)} / 小时：{need}，请 HR 核对工资是否合适（成本测算按工资假设算）")
    if floor is not None and floor < legal and status != "below_minimum_wage":
        status = "below_minimum_wage"
        warnings.append(f"保底时薪 {eur(floor)} 低于法定最低工资 {eur(legal)} / 小时（MiLoG）")
    return {"status": status, "level": level, "level_codes": level_codes, "hourly_equivalent": float(hourly),
            "level_wage": float(assumed), "minimum_wage": float(legal),
            "text": "；".join(warnings) if warnings else f"{how}，不低于{what} {eur(assumed)}"}


def check_package(db: Session, package, day: date) -> dict:
    """Every current / upcoming price of the package against the cost model of its legal entity: customer prices against
    the minimum price, employee pay rates against the wage assumption and the minimum wage. An upcoming price is
    checked with the parameters, standards and minimum wage of its own start day."""
    from backend.models.domain import WorkPackageRate

    entity_id = package_entity_id(db, package)
    entities = _entity_names(db)
    rates = db.scalars(select(WorkPackageRate).where(WorkPackageRate.work_package_id == package.id,
                                                     WorkPackageRate.rate_kind.in_(("customer_receivable", "employee_payable")))
                       .order_by(WorkPackageRate.rate_kind, WorkPackageRate.operation_code, WorkPackageRate.effective_from)).all()
    rates = [r for r in rates if _rate_state(r, day) in RATE_STATES_SHOWN]
    codes = package_codes(db, package, rates)
    rows, cache = [], {}
    for rate in rates:
        state = _rate_state(rate, day)
        on = max(day, rate.effective_from)
        if on not in cache:
            params = parameters_for(db, entity_id, on)
            levels_on = level_table(db, params, on) if params else None
            cache[on] = (params, levels_on, minimum_wage(db, on), highest_level(db, codes, levels_on, on) if levels_on else None)
        params, levels, legal, top = cache[on]
        code = (rate.operation_code or "").strip().upper() or None
        base = {"rate_id": rate.id, "rate_kind": rate.rate_kind, "rate_basis": rate.rate_basis, "operation_code": code,
                "unit_code": rate.unit_code, "rate_amount": float(rate.rate_amount), "currency": rate.currency,
                "state": state, "effective_from": rate.effective_from.isoformat(), "checked_on": on.isoformat(),
                "amount_text": eur(rate.rate_amount)}
        if params is None:
            rows.append({**base, "status": "no_parameters", "text": str(_no_params(on).detail)})
            continue
        std = standard_for(db, code, on) if code else None
        if rate.rate_kind == "customer_receivable":
            rows.append({**base, **_customer_check(rate, code, std, levels, params, legal)})
        else:
            rows.append({**base, **_wage_check(rate, code, std, levels, legal, top)})
    params = parameters_for(db, entity_id, day)
    below = sum(1 for r in rows if r["status"] == "below_minimum")
    wage_warn = sum(1 for r in rows if r["status"] in ("below_level_wage", "below_minimum_wage"))
    return {"package": {"id": package.id, "package_no": package.package_no, "name": package.name,
                        "warehouse_code": package.warehouse_code, "delivery_model": package.delivery_model, "status": package.status},
            "as_of": day.isoformat(), "entity_id": entity_id,
            "entity_name": entities.get(entity_id) if entity_id else None,
            "parameters": params_dict(params, entities) if params else None,
            "parameters_note": ("合同没选签约公司：按默认参数算" if entity_id is None else
                                None if params is None or params.entity_id is not None else
                                f"{entities.get(entity_id, entity_id)} 没有自己的参数：按默认参数算"),
            "rows": rows, "below_minimum": below, "wage_warnings": wage_warn,
            "summary": (f"{below} 条客户价低于最低报价" if below else "客户价都不低于最低报价")
                       + (f"；{wage_warn} 条员工工资要核对" if wage_warn else "")}


# ── new versions ────────────────────────────────────────────────────────────

def _later_than_latest(latest_from: Optional[date], start: date, today: date, what: str) -> None:
    if start < today:
        raise HTTPException(422, f"{what}只能从今天（{today:%d.%m.%Y}）或以后生效：过去的测算要保持原样，不能倒签")
    if latest_from is not None and start <= latest_from:
        raise HTTPException(422, f"{what}已经有一版从 {latest_from:%d.%m.%Y} 起生效：新版本的生效日要晚于这一天（历史版本不能改）")


def _amount(value, label: str, *, required: bool = True, lo: Decimal = ZERO, hi: Optional[Decimal] = None) -> Optional[Decimal]:
    if value is None or value == "":
        if required:
            raise HTTPException(422, f"请填{label}")
        return None
    try:
        d = Decimal(str(value).replace(",", "."))
    except Exception:
        raise HTTPException(422, f"{label}要填数字")
    if not d.is_finite() or d < lo or (hi is not None and d >= hi):
        raise HTTPException(422, f"{label}要在 {de_number(lo)} 到 {de_number(hi) if hi is not None else '…'} 之间" + ("（不含上限）" if hi is not None else ""))
    return d


def add_parameters(db: Session, data: dict, actor: str, today: date) -> CostParameterSet:
    """A new parameter version for an entity (None = default) from ``effective_from`` (today or later, after the latest
    version). No level wage below the minimum wage of the start day."""
    from backend.models.group import LegalEntity

    entity_id = data.get("entity_id") or None
    if entity_id is not None and db.get(LegalEntity, int(entity_id)) is None:
        raise HTTPException(404, "集团公司不存在")
    start = data.get("effective_from")
    if not isinstance(start, date):
        raise HTTPException(422, "请填生效日")
    latest = db.scalar(select(CostParameterSet.effective_from).where(
        CostParameterSet.entity_id == entity_id if entity_id is not None else CostParameterSet.entity_id.is_(None))
        .order_by(CostParameterSet.effective_from.desc()).limit(1))
    _later_than_latest(latest, start, today, "这家公司的成本参数" if entity_id else "默认成本参数")
    legal = minimum_wage(db, start)
    values = {"wage_l1": _amount(data.get("wage_l1"), "L1 工资", required=False)}
    for lv, field in (("L2", "wage_l2"), ("L3", "wage_l3"), ("EFK", "wage_efk")):
        values[field] = _amount(data.get(field), f"{lv} 工资")
    for lv, field in WAGE_FIELD.items():
        if values[field] is not None and values[field] < legal:
            raise HTTPException(422, f"{lv} 工资 {eur(values[field])} 低于 {start:%d.%m.%Y} 的法定最低工资 {eur(legal)} / 小时："
                                     "工资假设不能低于最低工资" + ("（L1 可以不填，自动按当天最低工资）" if lv == "L1" else ""))
    for lv, field in ALLOWANCE_FIELD.items():
        values[field] = _amount(data.get(field) or 0, f"{lv} 资质津贴")
    values["employer_rate"] = _amount(data.get("employer_rate"), "雇主附加成本率", hi=Decimal("2"))
    values["non_productive_share"] = _amount(data.get("non_productive_share"), "非生产时间比例", hi=Decimal("0.9"))
    values["overhead_per_hour"] = _amount(data.get("overhead_per_hour"), "每生产小时管理费")
    values["target_margin"] = _amount(data.get("target_margin"), "目标毛利率", hi=Decimal("0.9"))
    row = CostParameterSet(entity_id=entity_id, effective_from=start, note=(data.get("note") or "").strip()[:500] or None,
                           created_by=(actor or "")[:100], **values)
    db.add(row)
    db.flush()
    return row


def add_standard(db: Session, data: dict, actor: str, today: date) -> OperationCostStandard:
    """A new standard version for one operation code (the code must exist as an operation type)."""
    from backend.models.operation import OperationType

    code = str(data.get("operation_code") or "").strip().upper()
    if not code:
        raise HTTPException(422, "请选作业代码")
    if db.scalar(select(OperationType.id).where(func.upper(OperationType.code) == code)) is None:
        raise HTTPException(422, f"作业代码 {code} 不存在：先在「作业记录 › 作业类型」里建这个代码（例如 REP_TEST_PHONE）")
    start = data.get("effective_from")
    if not isinstance(start, date):
        raise HTTPException(422, "请填生效日")
    latest = db.scalar(select(OperationCostStandard.effective_from).where(OperationCostStandard.operation_code == code)
                       .order_by(OperationCostStandard.effective_from.desc()).limit(1))
    _later_than_latest(latest, start, today, f"{code} 的标准工时")
    basis = str(data.get("basis") or "unit").strip()
    if basis not in COST_BASES:
        raise HTTPException(422, "计量方式只能选：按件 / 按小时（时间块）")
    level = str(data.get("level") or "").strip().upper()
    if level not in COST_LEVELS:
        raise HTTPException(422, "资质等级只能选 L1 / L2 / L3 / EFK")
    minutes = _amount(data.get("minutes"), "标准分钟", hi=Decimal("10000"))
    if minutes <= 0:
        raise HTTPException(422, "标准分钟要大于 0")
    unit = (str(data.get("unit_label") or "").strip() or ("15 分钟" if basis == "hour" else "件"))[:20]
    row = OperationCostStandard(operation_code=code, effective_from=start, basis=basis, minutes=minutes, level=level,
                                unit_label=unit, materials=_amount(data.get("materials") or 0, "材料（€）"),
                                note=(data.get("note") or "").strip()[:500] or None, created_by=(actor or "")[:100])
    db.add(row)
    db.flush()
    return row


def version_state(start: date, next_start: Optional[date], day: date) -> str:
    if start > day:
        return "upcoming"
    if next_start is not None and next_start <= day:
        return "past"
    return "current"
