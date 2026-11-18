"""职位表 (docs/花名册主数据与出入口.md, decision A 2026-11-15): a personnel record's position is picked from this list.

Each position names the account role it gives (role_of; "" = 工人, never 管理员) and its 组织层级. A position written
before the list existed stays on its record until it is merged into a listed one (merge_legacy), like departments.
Names and the tree of positions: 管理员 / 董事长 / CEO / 人事; the role a position gives: 管理员 / 董事长 / CEO only (it
decides permissions — 人事 maintains the roster and must not hand out 财务 or 总监 rights through it)."""
from __future__ import annotations

import json
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from backend.models.org_structure import Position

EDITOR_ROLES = frozenset({"admin", "chair", "ceo", "hr"})
ROLE_SETTERS = frozenset({"admin", "chair", "ceo"})
TIERS = ("office", "region", "site")
# Roles a position may give: every internal role except 管理员 (full system rights are never given by a position).
POSITION_ROLES = ("", "chair", "ceo", "operations_director", "regional_manager", "mgr", "fin", "hr", "office_admin",
                  "warehouse_manager", "team_leader", "worker")

# The first list (name, role, tier); the owner extends it in 组织架构图 › 职位设置.
SEED = (
    ("董事长", "chair", "office"), ("CEO", "ceo", "office"), ("运营总监", "operations_director", "office"),
    ("财务总监", "fin", "office"), ("财务专员", "fin", "office"), ("会计", "fin", "office"),
    ("人事经理", "hr", "office"), ("人事专员", "hr", "office"), ("行政专员", "office_admin", "office"),
    ("商务专员", "", "office"), ("IT 管理员", "", "office"),
    ("区域经理", "regional_manager", "region"),
    ("驻仓经理", "warehouse_manager", "site"), ("驻仓组长", "team_leader", "site"),
    ("仓库工人", "worker", "site"), ("叉车工", "worker", "site"), ("装卸工", "worker", "site"),
)


# German job titles (Tätigkeit) printed in contracts, payslips and documents
SEED_DE = {
    "董事长": "Vorsitzender der Geschäftsführung", "CEO": "Geschäftsführer", "运营总监": "Betriebsleiter",
    "财务总监": "Leiter Finanzen", "财务专员": "Sachbearbeiter Finanzen", "会计": "Buchhalter",
    "人事经理": "Personalleiter", "人事专员": "Personalsachbearbeiter", "行政专员": "Verwaltungsangestellter",
    "商务专员": "Vertriebsmitarbeiter", "IT 管理员": "IT-Administrator", "区域经理": "Regionalleiter",
    "驻仓经理": "Lagerleiter", "驻仓组长": "Teamleiter Lager", "仓库工人": "Lagerhelfer", "叉车工": "Staplerfahrer",
    "装卸工": "Be- und Entlader",
}


def ensure_seed(db: Session) -> bool:
    if db.scalar(select(func.count(Position.id))):
        return False
    for n, (name, role, tier) in enumerate(SEED):
        db.add(Position(name=name, name_de=SEED_DE.get(name), role=role, tier=tier, sort_order=n * 10))
    db.flush()
    return True


def backfill_titles(db: Session) -> int:
    """Seeded positions made before the German title existed get theirs (once: a cleared title stays "")."""
    rows = db.scalars(select(Position).where(Position.name_de.is_(None))).all()
    for row in rows:
        row.name_de = SEED_DE.get(row.name, "")
    db.flush()
    return len(rows)


def title_de(db: Optional[Session], name: Optional[str]) -> Optional[str]:
    """The German title of a listed position for documents; any other value as it is."""
    if db is None or not (name or "").strip():
        return name
    row = by_name(db, name)
    return (row.name_de or row.name) if row is not None else name


def ordered(db: Session) -> list[Position]:
    tier_order = {t: i for i, t in enumerate(TIERS)}
    return sorted(db.scalars(select(Position)).all(), key=lambda p: (tier_order.get(p.tier, 9), p.sort_order or 0, p.name))


def by_name(db: Session, name: Optional[str]) -> Optional[Position]:
    name = (name or "").strip()
    return db.scalar(select(Position).where(Position.name == name)) if name else None


def role_of(db: Session, name: Optional[str]) -> Optional[str]:
    """The role a listed position gives (None for "" / unlisted)."""
    row = by_name(db, name)
    return (row.role or None) if row is not None else None


def by_title(db: Session, title: Optional[str]) -> Optional[Position]:
    title = (title or "").strip()
    return db.scalar(select(Position).where(Position.name_de == title)) if title else None


def require_position(db: Session, name: Optional[str], current: Optional[str] = None) -> Optional[str]:
    """None / '' → None; a listed position (by its name, or its German title → its name), or the record's own current
    value (written before the list) → kept; anything else → 422 naming where the list is kept. Without any list (a
    deployment that has not set one up) a position is free text as before."""
    name = (name or "").strip()
    if not name:
        return None
    if by_name(db, name) is not None or (current and name == current.strip()):
        return name
    titled = by_title(db, name)
    if titled is not None:
        return titled.name
    if not db.scalar(select(func.count(Position.id))):
        return name
    raise HTTPException(422, f"职位「{name}」不在职位表里：请从列表里选，或先在 组织架构图 › 职位设置 里添加")


def _clean_name(value) -> str:
    name = str(value or "").strip()
    if not name or len(name) > 30:
        raise HTTPException(400, "职位名称不能为空，最多 30 个字")
    return name


def apply(db: Session, row: Optional[Position], body: dict, user) -> Position:
    creating = row is None
    if creating:
        row = Position(name=_clean_name(body.get("name")), role="", tier="site", sort_order=0)
    elif "name" in body:
        row.name = _clean_name(body.get("name"))
    other = by_name(db, row.name)
    if other is not None and other is not row:
        raise HTTPException(400, f"已经有职位叫「{row.name}」")
    if "name_de" in body:
        title = str(body.get("name_de") or "").strip()
        if len(title) > 60:
            raise HTTPException(400, "德语职位名称最多 60 个字符")
        row.name_de = title
    elif creating:
        row.name_de = ""
    if "tier" in body:
        if body.get("tier") not in TIERS:
            raise HTTPException(400, "层级只能是 办公室 / 片区 / 现场")
        row.tier = body["tier"]
    if "role" in body:
        role = str(body.get("role") or "")
        if role not in POSITION_ROLES:
            raise HTTPException(400, "职位对应的角色无效（职位从不给管理员角色）")
        if role != (row.role or "") and user.role not in ROLE_SETTERS:
            raise HTTPException(403, "职位对应的角色只能由管理员、董事长或 CEO 设定")
        row.role = role
    if "sort_order" in body:
        try:
            row.sort_order = max(0, min(9999, int(body.get("sort_order") or 0)))
        except (TypeError, ValueError):
            raise HTTPException(400, "排序须为数字")
    if creating:
        db.add(row)
    db.flush()
    return row


def rename_records(db: Session, old: str, new: str) -> int:
    from backend.models.employee import Employee
    if not old or old == new:
        return 0
    return db.execute(update(Employee).where(Employee.position == old).values(position=new)).rowcount or 0


def members(db: Session, name: str) -> int:
    from backend.models.employee import Employee
    return db.scalar(select(func.count(Employee.id)).where(Employee.position == name, Employee.status == "active")) or 0


def unlisted(db: Session) -> list[dict]:
    """Positions on personnel records that are not in the list (typed before it, or another spelling)."""
    from backend.models.employee import Employee
    listed = {p.name for p in db.scalars(select(Position)).all()}
    rows = db.execute(select(Employee.position, func.count(Employee.id))
                      .where(Employee.position.is_not(None), Employee.position != "")
                      .group_by(Employee.position)).all()
    return sorted(({"name": n, "count": c} for n, c in rows if n not in listed), key=lambda r: (-r["count"], r["name"]))


def audit(db: Session, user, action: str, target_id, detail: dict) -> None:
    from backend.models.audit_log import AuditLog
    db.add(AuditLog(username=getattr(user, "username", "?"), user_display=getattr(user, "display_name", None),
                    action=action, target_table="positions", target_id=str(target_id),
                    detail=json.dumps(detail, ensure_ascii=False)))


def title_of(row) -> Optional[str]:
    """The German title of a record's position (an employee or a contract), read in the record's own session."""
    position = getattr(row, "position", None)
    try:
        from sqlalchemy.orm import object_session
        session = object_session(row)
    except Exception:          # not a mapped record (a plain object): print the position as it is
        session = None
    return title_de(session, position)
