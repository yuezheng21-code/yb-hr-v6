"""组织层级 metadata for the pages (services/org.py): the regions, the tiers and which role belongs to which tier; and the
部门主数据 (services/departments.py): the department tree, kept by 管理员 / 董事长 / CEO / 人事."""
from __future__ import annotations

from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.org_structure import Department
from backend.models.user import User
from backend.services import departments as dept
from backend.services import org

router = APIRouter(prefix="/api/v1/org", tags=["organisation"])
EXTERNAL_ROLES = {"client", "sup"}


def _tree(db: Session) -> list[dict]:
    """Every department in tree order with its heads, its effective heads and its active members (own / below)."""
    rows = dept.ordered(db)
    user_ids = {uid for row, _ in rows for uid in (row.head_user_id, row.co_head_user_id) if uid}
    accounts = {u.id: u for u in db.scalars(select(User).where(User.id.in_(user_ids))).all()} if user_ids else {}
    label = lambda uid: ({"id": uid, "username": accounts[uid].username, "name": accounts[uid].display_name,
                          "role": accounts[uid].role}
                         if uid in accounts else None)
    out = []
    for row, depth in rows:
        out.append({
            "id": row.id, "name": row.name, "parent_id": row.parent_id, "depth": depth, "sort_order": row.sort_order,
            "head_user_id": row.head_user_id, "co_head_user_id": row.co_head_user_id,
            "head": label(row.head_user_id), "co_head": label(row.co_head_user_id),
            "effective_head_ids": dept.effective_heads(db, row.name),
            "members": dept.active_members(db, [row.name]),
            "members_total": dept.active_members(db, dept.subtree(db, row.name)),
        })
    return out


@router.get("/meta")
def meta(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Any signed-in account: names only, nothing about people."""
    return {"regions": org.regions(), "departments": dept.names(db),
            "department_tree": [{"id": r.id, "name": r.name, "parent_id": r.parent_id, "depth": depth,
                                 "head_user_id": r.head_user_id, "co_head_user_id": r.co_head_user_id}
                                for r, depth in dept.ordered(db)],
            "tiers": {t: org.TIER_LABELS[t] for t in org.TIERS},
            "role_tiers": org.ROLE_TIER, "site_types": org.SITE_TYPES, "places": org.PLACE_LABELS,
            "exempt_roles": sorted(org.EXEMPT_ROLES), "my_tier": org.tier_of_role(user.role)}


def _editor(user: User) -> None:
    if user.role not in dept.EDITOR_ROLES:
        raise HTTPException(403, "只有管理员、董事长、CEO 和人事可以维护部门")


@router.get("/departments")
def list_departments(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The organisation chart is company-internal public (decision doc 6): every internal account may read it."""
    if user.role in EXTERNAL_ROLES:
        raise HTTPException(403, "Forbidden")
    can_edit = user.role in dept.EDITOR_ROLES
    return {"departments": _tree(db), "can_edit": can_edit,
            "unlisted": dept.unlisted(db) if can_edit else []}


@router.post("/departments")
def create_department(body: dict = Body(...), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _editor(user)
    row = dept.apply(db, None, body)
    dept.audit(db, user, "department.create", row.id, {"name": row.name, "parent_id": row.parent_id,
                                                        "head_user_id": row.head_user_id, "co_head_user_id": row.co_head_user_id})
    db.commit()
    return {"id": row.id, "name": row.name}


@router.put("/departments/{department_id}")
def update_department(department_id: int, body: dict = Body(...), user: User = Depends(get_current_user),
                      db: Session = Depends(get_db)):
    """A new name is written onto every employee record carrying the old one (the name is the key)."""
    _editor(user)
    row = db.scalar(select(Department).where(Department.id == department_id).with_for_update())
    if row is None:
        raise HTTPException(404, "部门不存在")
    before = {"name": row.name, "parent_id": row.parent_id, "head_user_id": row.head_user_id,
              "co_head_user_id": row.co_head_user_id, "sort_order": row.sort_order}
    dept.apply(db, row, body)
    moved = dept.rename_records(db, before["name"], row.name)
    after = {"name": row.name, "parent_id": row.parent_id, "head_user_id": row.head_user_id,
             "co_head_user_id": row.co_head_user_id, "sort_order": row.sort_order}
    changes = {k: [before[k], after[k]] for k in before if before[k] != after[k]}
    if changes:
        dept.audit(db, user, "department.update", row.id, {"changes": changes, "employees_renamed": moved})
    db.commit()
    return {"id": row.id, "name": row.name, "employees_renamed": moved}


@router.delete("/departments/{department_id}")
def delete_department(department_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Only an empty department: no department below it and no active employee in it."""
    _editor(user)
    row = db.get(Department, department_id)
    if row is None:
        raise HTTPException(404, "部门不存在")
    if db.scalar(select(Department.id).where(Department.parent_id == row.id).limit(1)):
        raise HTTPException(400, "先删除或移走它下面的部门")
    members = dept.active_members(db, [row.name])
    if members:
        raise HTTPException(400, f"部门里还有 {members} 名在职员工，先把他们调到别的部门")
    dept.audit(db, user, "department.delete", row.id, {"name": row.name, "parent_id": row.parent_id})
    db.delete(row)
    db.commit()
    return {"deleted": department_id}


@router.post("/departments/merge")
def merge_unlisted(body: dict = Body(...), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """A department value written before the table (or another spelling) → a department of the table, on every
    record that carries it."""
    _editor(user)
    source = str(body.get("from") or "").strip()
    target = db.get(Department, body.get("to_id")) if body.get("to_id") else None
    if not source or target is None:
        raise HTTPException(400, "请选择要归并的旧写法和目标部门")
    if source in dept.names(db):
        raise HTTPException(400, f"「{source}」是部门表里的部门，请用改名或删除")
    moved = dept.rename_records(db, source, target.name)
    if not moved:
        raise HTTPException(404, f"没有员工的部门写的是「{source}」")
    dept.audit(db, user, "department.merge", target.id, {"from": source, "to": target.name, "employees": moved})
    db.commit()
    return {"to": target.name, "employees": moved}
