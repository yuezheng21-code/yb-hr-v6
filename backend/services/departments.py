"""部门主数据 (docs/组织架构与权限分级决策.md 4): the tree, effective heads, and the rules that follow the tree.

- An employee's primary department is one of these names (require_department); a value set before the table existed
  stays on its record until it is merged into a department (merge_legacy).
- 直属上级: in the same department, in a department above it, or the head / co-head of the department or one above it
  (may_lead).
- 部门负责人的临时授权: the director's own department and every department below it, plus every department they head
  and the ones below (delegation_scope).
- 有效负责人: the department's own head / co-head; without one, the first department above it that has one."""
from __future__ import annotations

import json
from typing import Iterable, Optional

from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from backend.models.org_structure import Department

# Who may maintain the table (decision 2026-11-14): 管理员、董事长、CEO、人事.
EDITOR_ROLES = frozenset({"admin", "chair", "ceo", "hr"})
# Accounts that can lead or head a department: internal, not a worker, not outside the company.
NOT_LEADERS = frozenset({"client", "sup", "worker"})

# The structure the owner decided on 2026-11-14 (name, parent, sort).
SEED = (
    ("管理层", None, 0),
    ("财务行政", "管理层", 10), ("财务", "财务行政", 11), ("行政", "财务行政", 12),
    ("人事商务", "管理层", 20), ("人事", "人事商务", 21), ("商务", "人事商务", 22),
    ("运营 IT", "管理层", 30), ("运营", "运营 IT", 31), ("IT", "运营 IT", 32),
)
# Heads filled at seeding only where the role names a single position and exactly one active account holds it;
# 财务总监 and 人事经理 share their role with clerks, so those heads are left for the department settings.
SEED_HEADS = (("管理层", "head_user_id", "chair"), ("管理层", "co_head_user_id", "ceo"),
              ("运营 IT", "head_user_id", "operations_director"))
MAX_DEPARTMENTS = 60


def ensure_seed(db: Session) -> bool:
    """An empty table gets the decided structure. Returns True when it seeded."""
    if db.scalar(select(func.count(Department.id))):
        return False
    from backend.models.user import User
    by_name: dict[str, Department] = {}
    for name, parent, sort in SEED:
        row = Department(name=name, parent_id=by_name[parent].id if parent else None, sort_order=sort)
        db.add(row)
        db.flush()
        by_name[name] = row
    for name, field, role in SEED_HEADS:
        ids = db.scalars(select(User.id).where(User.role == role, User.is_active == True)).all()  # noqa: E712
        if len(ids) == 1:
            setattr(by_name[name], field, ids[0])
    db.flush()
    return True


# ── reading the tree ──

def _all(db: Session) -> list[Department]:
    return list(db.scalars(select(Department)).all())


def ordered(db: Session, rows: Optional[list[Department]] = None) -> list[tuple[Department, int]]:
    """Depth-first, siblings by sort order then name: [(department, depth)]."""
    rows = _all(db) if rows is None else rows
    ids = {row.id for row in rows}
    children: dict[Optional[int], list[Department]] = {}
    for row in rows:
        children.setdefault(row.parent_id if row.parent_id in ids else None, []).append(row)
    out: list[tuple[Department, int]] = []
    seen: set[int] = set()

    def walk(parent: Optional[int], depth: int) -> None:
        for row in sorted(children.get(parent, []), key=lambda r: (r.sort_order or 0, r.name)):
            if row.id in seen:
                continue
            seen.add(row.id)
            out.append((row, depth))
            walk(row.id, depth + 1)
    walk(None, 0)
    return out


def names(db: Session) -> list[str]:
    return [row.name for row, _ in ordered(db)]


def _index(db: Session) -> tuple[dict[str, Department], dict[int, Department]]:
    rows = _all(db)
    return {row.name: row for row in rows}, {row.id: row for row in rows}


def chain(db: Session, name: Optional[str]) -> list[Department]:
    """The department and every department above it, nearest first ([] for a name not in the table)."""
    by_name, by_id = _index(db)
    row = by_name.get((name or "").strip())
    out: list[Department] = []
    while row is not None and row not in out:
        out.append(row)
        row = by_id.get(row.parent_id) if row.parent_id else None
    return out


def subtree(db: Session, name: Optional[str]) -> set[str]:
    """The department's name and every name below it; a name not in the table is its own (legacy) scope."""
    name = (name or "").strip()
    if not name:
        return set()
    by_name, _ = _index(db)
    root = by_name.get(name)
    if root is None:
        return {name}
    rows = list(by_name.values())
    out, queue = {root.name}, [root.id]
    while queue:
        parent = queue.pop()
        for row in rows:
            if row.parent_id == parent and row.name not in out:
                out.add(row.name)
                queue.append(row.id)
    return out


def effective_heads(db: Session, name: Optional[str]) -> list[int]:
    """Head and co-head of the first department, from this one upwards, that has either."""
    for row in chain(db, name):
        heads = [uid for uid in (row.head_user_id, row.co_head_user_id) if uid]
        if heads:
            return heads
    return []


def headed(db: Session, user_id: int) -> list[str]:
    return [row.name for row, _ in ordered(db)
            if user_id and user_id in (row.head_user_id, row.co_head_user_id)]


# ── rules ──

def require_department(db: Session, name: Optional[str], current: Optional[str] = None) -> Optional[str]:
    """None / '' → None; a department of the table, or the record's own current value (set before the table) → kept;
    anything else → 422 naming the departments: one spelling per department, or the scopes split ("财务" / "财务部")."""
    name = (name or "").strip()
    if not name:
        return None
    listed = names(db)
    if name in listed or (current and name == current.strip()):
        return name
    raise HTTPException(422, f"部门只能选：{'、'.join(listed)}（在 组织架构图 › 部门设置 里维护）")


def may_lead(db: Session, manager_id: int, manager_department: Optional[str], department: Optional[str]) -> bool:
    """May this account be the direct manager of someone in `department`?"""
    department = (department or "").strip()
    if not department:
        return False
    above = chain(db, department)
    if not above:                         # a legacy name: only the same spelling, as before the table
        return (manager_department or "").strip() == department
    if (manager_department or "").strip() in {row.name for row in above}:
        return True
    return any(manager_id in (row.head_user_id, row.co_head_user_id) for row in above)


def delegation_scope(db: Session, user_id: int, own_department: Optional[str]) -> set[str]:
    scope = set(subtree(db, own_department))
    for name in headed(db, user_id):
        scope |= subtree(db, name)
    return scope


# ── changing the tree ──

def _check_leader(db: Session, user_id, label: str) -> Optional[int]:
    if user_id in (None, "", 0):
        return None
    from backend.models.user import User
    try:
        user_id = int(user_id)
    except (TypeError, ValueError):
        raise HTTPException(400, f"{label}无效")
    account = db.get(User, user_id)
    if account is None or not account.is_active or account.role in NOT_LEADERS:
        raise HTTPException(400, f"{label}必须是启用的内部管理账号")
    return user_id


def _clean_name(value) -> str:
    name = str(value or "").strip()
    if not name or len(name) > 30:
        raise HTTPException(400, "部门名称不能为空，最多 30 个字")
    if any(ch in name for ch in "、,，/\\"):
        raise HTTPException(400, "部门名称不能含有「、」「,」或斜杠")
    return name


def apply(db: Session, row: Optional[Department], body: dict) -> Department:
    """Create (row None) or change a department from the request body; checks name, parent (no cycle) and heads."""
    by_name, by_id = _index(db)
    creating = row is None
    if creating:
        if len(by_id) >= MAX_DEPARTMENTS:
            raise HTTPException(400, f"最多 {MAX_DEPARTMENTS} 个部门")
        row = Department(name=_clean_name(body.get("name")), sort_order=0)
    elif "name" in body:
        row.name = _clean_name(body.get("name"))
    other = by_name.get(row.name)
    if other is not None and other is not row:
        raise HTTPException(400, f"已经有部门叫「{row.name}」")
    if "parent_id" in body or creating:
        parent_id = body.get("parent_id") or None
        if parent_id is not None:
            try:
                parent_id = int(parent_id)
            except (TypeError, ValueError):
                raise HTTPException(400, "上级部门无效")
            if parent_id not in by_id:
                raise HTTPException(400, "上级部门不存在")
            walk, seen = by_id.get(parent_id), set()
            while walk is not None and walk.id not in seen:
                if row.id is not None and walk.id == row.id:
                    raise HTTPException(400, "上级部门不能是它自己或它的下级部门")
                seen.add(walk.id)
                walk = by_id.get(walk.parent_id) if walk.parent_id else None
        row.parent_id = parent_id
    for field, label in (("head_user_id", "负责人"), ("co_head_user_id", "共同负责人")):
        by_username = field.replace("_user_id", "_username")
        if by_username in body:                     # the page picks accounts by username (directory)
            value = str(body.get(by_username) or "").strip()
            if value:
                from backend.models.user import User
                account = db.scalar(select(User).where(User.username == value))
                if account is None:
                    raise HTTPException(400, f"{label}账号不存在")
                setattr(row, field, _check_leader(db, account.id, label))
            else:
                setattr(row, field, None)
        elif field in body or creating:
            setattr(row, field, _check_leader(db, body.get(field), label))
    if row.head_user_id and row.head_user_id == row.co_head_user_id:
        raise HTTPException(400, "负责人和共同负责人不能是同一个账号")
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
    """Employees carrying the old name get the new one. Returns how many."""
    from backend.models.employee import Employee
    if not old or old == new:
        return 0
    result = db.execute(update(Employee).where(Employee.department == old).values(department=new))
    return result.rowcount or 0


def active_members(db: Session, names_: Iterable[str]) -> int:
    from backend.models.employee import Employee
    names_ = list(names_)
    if not names_:
        return 0
    return db.scalar(select(func.count(Employee.id)).where(Employee.department.in_(names_), Employee.status == "active")) or 0


def unlisted(db: Session) -> list[dict]:
    """Department values on employee records that are not in the table (written before it, or another spelling)."""
    from backend.models.employee import Employee
    listed = set(names(db))
    rows = db.execute(select(Employee.department, func.count(Employee.id))
                      .where(Employee.department.is_not(None), Employee.department != "")
                      .group_by(Employee.department)).all()
    return sorted(({"name": name, "count": count} for name, count in rows if name not in listed),
                  key=lambda r: (-r["count"], r["name"]))


def audit(db: Session, user, action: str, target_id, detail: dict) -> None:
    from backend.models.audit_log import AuditLog
    db.add(AuditLog(username=getattr(user, "username", "?"), user_display=getattr(user, "display_name", None),
                    action=action, target_table="departments", target_id=str(target_id),
                    detail=json.dumps(detail, ensure_ascii=False)))
